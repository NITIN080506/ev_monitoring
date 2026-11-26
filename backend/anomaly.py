"""Python anomaly analysis module using IsolationForest + statistical Z-score checks."""

from __future__ import annotations

from collections import deque
from typing import Deque, Dict, List, Optional, Tuple
import math

import numpy as np
from sklearn.ensemble import IsolationForest


class BatteryAnomalyDetector:
    """Detects anomalous battery telemetry via IsolationForest and rolling statistics."""

    def __init__(self, window_size: int = 30) -> None:
        self.window_size = window_size
        self._history: Deque[Tuple[float, float, float]] = deque(maxlen=window_size)
        self._prev_v: Optional[float] = None
        self._prev_t: Optional[float] = None
        self._model = IsolationForest(
            n_estimators=80,
            contamination=0.04,
            random_state=42,
        )
        self._train_baseline()

    def _train_baseline(self) -> None:
        """Fit baseline IsolationForest on normal 3S Li-ion EV operating envelope."""
        rng = np.random.default_rng(42)
        n = 450
        # Normal SOC range 15%-98% -> OCV ~10.6V to 12.5V, current -1.8A to +3.1A
        currents = rng.uniform(-1.8, 3.1, size=n)
        ocvs = rng.uniform(10.6, 12.5, size=n)
        voltages = ocvs - currents * 0.12 + rng.normal(0.0, 0.02, size=n)
        temps = 27.0 + (currents ** 2) * 0.9 + rng.normal(0.0, 1.5, size=n)
        dvs = rng.normal(0.0, 0.06, size=n)
        dts = rng.normal(0.0, 0.08, size=n)

        X = np.column_stack([voltages, currents, temps, dvs, dts])
        self._model.fit(X)

    def retrain_from_records(self, rows: List[Dict]) -> bool:
        """Retrain IsolationForest using stored normal telemetry rows if enough exist."""
        normal_rows = [r for r in rows if r.get("status") == "NORMAL"]
        if len(normal_rows) < 40:
            return False

        feats = []
        for idx, r in enumerate(normal_rows):
            dv = 0.0 if idx == 0 else float(r["voltage_v"]) - float(normal_rows[idx - 1]["voltage_v"])
            dt = 0.0 if idx == 0 else float(r["temperature_c"]) - float(normal_rows[idx - 1]["temperature_c"])
            feats.append([
                float(r["voltage_v"]),
                float(r["current_a"]),
                float(r["temperature_c"]),
                dv,
                dt,
            ])

        self._model.fit(np.array(feats, dtype=float))
        return True

    def score(self, voltage_v: float, current_a: float, temperature_c: float) -> Dict:
        """Evaluate a single reading and return anomaly risk score (0-100) and reasons."""
        dv = 0.0 if self._prev_v is None else (voltage_v - self._prev_v)
        dt = 0.0 if self._prev_t is None else (temperature_c - self._prev_t)
        self._prev_v = voltage_v
        self._prev_t = temperature_c

        reasons: List[str] = []
        stat_penalty = 0.0

        # Rolling Z-score checks against recent normal/operating history
        if len(self._history) >= 10:
            arr = np.array(self._history, dtype=float)
            means = arr.mean(axis=0)
            stds = np.maximum(arr.std(axis=0), np.array([0.08, 0.18, 0.4]))

            z_v = abs(voltage_v - means[0]) / stds[0]
            z_i = abs(current_a - means[1]) / stds[1]
            z_t = abs(temperature_c - means[2]) / stds[2]

            if z_v > 3.2:
                stat_penalty += min(35.0, (z_v - 2.5) * 9.0)
                reasons.append(f"Sudden voltage deviation (Z={z_v:.1f})")
            if z_i > 3.2:
                stat_penalty += min(35.0, (z_i - 2.5) * 9.0)
                reasons.append(f"Current spike anomaly (Z={z_i:.1f})")
            if z_t > 3.5:
                stat_penalty += min(30.0, (z_t - 2.5) * 8.0)
                reasons.append(f"Thermal drift anomaly (Z={z_t:.1f})")

        # Sudden step change check
        if abs(dv) >= 0.45:
            stat_penalty += min(35.0, abs(dv) * 35.0)
            reasons.append(f"Abrupt voltage jump ({dv:+.2f}V)")
        if dt >= 0.65:
            stat_penalty += min(30.0, dt * 25.0)
            reasons.append(f"Rapid heating spike ({dt:+.2f}°C/tick)")

        # IsolationForest ML decision score (negative => more anomalous)
        vec = np.array([[voltage_v, current_a, temperature_c, dv, dt]], dtype=float)
        raw_df = float(self._model.decision_function(vec)[0])
        ml_pred = int(self._model.predict(vec)[0])  # -1 = anomaly, 1 = normal

        # Convert decision_function roughly [-0.25, +0.25] into [0, 100] risk score
        ml_risk = 50.0 - (raw_df * 220.0)
        ml_risk = max(0.0, min(100.0, ml_risk))

        if ml_pred == -1 and not reasons:
            reasons.append("Multivariate telemetry outside learned normal operating envelope")

        combined_score = round(min(100.0, max(ml_risk, stat_penalty * 0.6 + ml_risk * 0.5)), 1)
        is_anomaly = bool(ml_pred == -1 or stat_penalty >= 30.0 or combined_score >= 65.0)

        # Keep rolling history clean from extreme glitches so baseline doesn't get poisoned
        if not is_anomaly or len(self._history) < 10:
            self._history.append((voltage_v, current_a, temperature_c))

        return {
            "anomaly_score": combined_score,
            "is_anomaly": is_anomaly,
            "reasons": reasons,
            "dv": round(dv, 3),
            "dt_c": round(dt, 3),
        }

    def analyze_history(self, rows: List[Dict]) -> Dict:
        """Scan stored SQLite telemetry rows and summarize patterns & anomalies."""
        if not rows:
            return {
                "total_samples": 0,
                "anomaly_count": 0,
                "anomaly_rate_pct": 0.0,
                "peak_risk_score": 0.0,
                "summary": "No telemetry samples recorded yet.",
                "flagged_points": [],
            }

        anomalies = [r for r in rows if r.get("is_anomaly")]
        peak_score = max(float(r.get("anomaly_score", 0.0)) for r in rows)
        avg_v = sum(float(r["voltage_v"]) for r in rows) / len(rows)
        avg_i = sum(float(r["current_a"]) for r in rows) / len(rows)
        max_t = max(float(r["temperature_c"]) for r in rows)
        rate = (len(anomalies) / len(rows)) * 100.0

        summary = (
            f"Scanned {len(rows)} samples: avg {avg_v:.2f}V, avg {avg_i:.2f}A, "
            f"peak temp {max_t:.1f}°C. Detected {len(anomalies)} anomalous point(s) ({rate:.1f}%)."
        )

        return {
            "total_samples": len(rows),
            "anomaly_count": len(anomalies),
            "anomaly_rate_pct": round(rate, 2),
            "peak_risk_score": round(peak_score, 1),
            "avg_voltage_v": round(avg_v, 3),
            "avg_current_a": round(avg_i, 3),
            "max_temperature_c": round(max_t, 2),
            "summary": summary,
            "flagged_points": anomalies[-15:][::-1],
        }
