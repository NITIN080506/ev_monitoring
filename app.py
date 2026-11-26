"""Main Flask application and BMS runtime controller for Smart EV Battery Monitoring."""

from __future__ import annotations

from datetime import datetime, timezone
import threading
import time
from typing import Dict, Optional

from flask import Flask, Response, jsonify, render_template, request

from backend.anomaly import BatteryAnomalyDetector
from backend.battery_model import BatterySimulator, HybridSOCEstimator
from backend.config import DEFAULT_THRESHOLDS, DB_PATH, PACK_CONFIG, SAMPLE_INTERVAL_SEC, SafetyThresholds
from backend.database import TelemetryDatabase
from backend.safety import SafetyEngine


class BMSController:
    """Coordinates simulation/external telemetry, SOC estimation, safety cutoff, anomaly analysis, and logging."""

    def __init__(self, db_path: str = DB_PATH) -> None:
        self.pack = PACK_CONFIG
        self.thresholds = SafetyThresholds(**DEFAULT_THRESHOLDS.to_dict())
        self.simulator = BatterySimulator(pack=self.pack, initial_soc=82.0)
        self.soc_estimator = HybridSOCEstimator(pack=self.pack, initial_soc=82.0)
        self.safety = SafetyEngine(thresholds=self.thresholds)
        self.detector = BatteryAnomalyDetector()
        self.db = TelemetryDatabase(db_path=db_path)

        self.sim_running: bool = True
        self.latest_sample: Optional[Dict] = None
        self._lock = threading.Lock()
        self._last_event_codes: set[str] = set()

        # Generate initial reading immediately so dashboard is never blank on first load
        self.step_simulation(dt_sec=SAMPLE_INTERVAL_SEC)

    def _process_reading(
        self,
        voltage_v: float,
        current_a: float,
        temperature_c: float,
        dt_sec: float,
        mode: str,
        source: str,
        active_fault: Optional[str] = None,
        true_soc_pct: Optional[float] = None,
    ) -> Dict:
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

        soc_info = self.soc_estimator.update(voltage_v, current_a, dt_sec)
        safety_info = self.safety.evaluate(voltage_v, current_a, temperature_c, dt_sec)
        anomaly_info = self.detector.score(voltage_v, current_a, temperature_c)

        sample = {
            "timestamp": timestamp,
            "voltage_v": round(float(voltage_v), 3),
            "per_cell_avg_v": round(float(voltage_v) / self.pack.cells_in_series, 3),
            "current_a": round(float(current_a), 3),
            "power_w": round(float(voltage_v) * float(current_a), 2),
            "temperature_c": round(float(temperature_c), 2),
            "soc_pct": soc_info["soc_pct"],
            "ocv_est_v": soc_info["ocv_est_v"],
            "true_soc_pct": true_soc_pct,
            "status": safety_info["status"],
            "alerts": safety_info["alerts"],
            "relay_closed": safety_info["relay_closed"],
            "cutoff_reason": safety_info["cutoff_reason"],
            "buzzer_active": safety_info["buzzer_active"],
            "buzzer_muted": safety_info["buzzer_muted"],
            "temp_rate_c_per_s": safety_info["temp_rate_c_per_s"],
            "anomaly_score": anomaly_info["anomaly_score"],
            "is_anomaly": anomaly_info["is_anomaly"],
            "anomaly_reasons": anomaly_info["reasons"],
            "mode": mode,
            "source": source,
            "active_fault": active_fault,
        }

        self.db.log_telemetry(sample)

        # Log newly triggered alerts / cutoffs / anomalies without spamming duplicate steady-state warnings
        current_codes = {a["code"] for a in safety_info["alerts"]}
        for alert in safety_info["alerts"]:
            if alert["code"] not in self._last_event_codes:
                self.db.log_event(
                    timestamp=timestamp,
                    event_type=alert["severity"],
                    code=alert["code"],
                    message=alert["message"],
                    voltage_v=sample["voltage_v"],
                    current_a=sample["current_a"],
                    temperature_c=sample["temperature_c"],
                )
        self._last_event_codes = current_codes

        if safety_info["newly_tripped"]:
            self.db.log_event(
                timestamp=timestamp,
                event_type="CUTOFF",
                code="LOAD_DISCONNECTED",
                message=f"Auto load cutoff triggered: {safety_info['cutoff_reason']}",
                voltage_v=sample["voltage_v"],
                current_a=sample["current_a"],
                temperature_c=sample["temperature_c"],
            )

        if anomaly_info["is_anomaly"] and anomaly_info["reasons"]:
            self.db.log_event(
                timestamp=timestamp,
                event_type="ANOMALY",
                code="ML_ANOMALY",
                message="; ".join(anomaly_info["reasons"]),
                voltage_v=sample["voltage_v"],
                current_a=sample["current_a"],
                temperature_c=sample["temperature_c"],
            )

        self.latest_sample = sample
        return sample

    def step_simulation(self, dt_sec: float = SAMPLE_INTERVAL_SEC) -> Dict:
        with self._lock:
            reading = self.simulator.step(dt_sec=dt_sec, relay_closed=self.safety.relay_closed)
            return self._process_reading(
                voltage_v=reading.voltage_v,
                current_a=reading.current_a,
                temperature_c=reading.temperature_c,
                dt_sec=dt_sec,
                mode=reading.mode,
                source="simulator",
                active_fault=reading.active_fault,
                true_soc_pct=reading.true_soc_pct,
            )

    def ingest_external(self, voltage_v: float, current_a: float, temperature_c: float, source: str = "esp32") -> Dict:
        with self._lock:
            return self._process_reading(
                voltage_v=voltage_v,
                current_a=current_a,
                temperature_c=temperature_c,
                dt_sec=SAMPLE_INTERVAL_SEC,
                mode="hardware_live",
                source=source,
                active_fault=None,
                true_soc_pct=None,
            )

    def get_dashboard_state(self, history_limit: int = 60) -> Dict:
        with self._lock:
            return {
                "latest": self.latest_sample,
                "pack": {
                    "name": self.pack.name,
                    "cells_in_series": self.pack.cells_in_series,
                    "nominal_voltage": self.pack.nominal_voltage,
                    "min_voltage": self.pack.min_voltage,
                    "max_voltage": self.pack.max_voltage,
                    "capacity_ah": self.pack.capacity_ah,
                },
                "thresholds": self.thresholds.to_dict(),
                "simulator": {
                    "running": self.sim_running,
                    "mode": self.simulator.mode,
                    "active_fault": self.simulator.active_fault,
                    "manual_override": self.simulator.manual_override,
                },
                "history": self.db.get_recent_telemetry(limit=history_limit),
                "events": self.db.get_recent_events(limit=25),
                "stats": self.db.get_summary_stats(),
            }


def create_app(start_background: bool = True, db_path: str = DB_PATH) -> Flask:
    """Create and configure the Flask application."""
    app = Flask(__name__)
    controller = BMSController(db_path=db_path)
    app.config["BMS_CONTROLLER"] = controller

    if start_background:
        def _sim_loop() -> None:
            while True:
                time.sleep(SAMPLE_INTERVAL_SEC)
                if controller.sim_running:
                    try:
                        controller.step_simulation(dt_sec=SAMPLE_INTERVAL_SEC)
                    except Exception:
                        # Keep background loop resilient during long demos
                        pass

        thread = threading.Thread(target=_sim_loop, daemon=True, name="bms-simulator-loop")
        thread.start()

    @app.route("/")
    def index():
        return render_template("index.html")

    @app.route("/api/state", methods=["GET"])
    def api_state():
        limit = request.args.get("limit", default=60, type=int)
        limit = max(10, min(500, limit))
        return jsonify(controller.get_dashboard_state(history_limit=limit))

    @app.route("/api/telemetry", methods=["POST"])
    def api_ingest_telemetry():
        data = request.get_json(silent=True) or {}
        try:
            voltage_v = float(data["voltage_v"])
            current_a = float(data["current_a"])
            temperature_c = float(data["temperature_c"])
        except (KeyError, TypeError, ValueError):
            return jsonify({"error": "JSON body must include numeric voltage_v, current_a, and temperature_c"}), 400

        source = str(data.get("source", "esp32"))[:32]
        sample = controller.ingest_external(voltage_v, current_a, temperature_c, source=source)
        return jsonify({"ok": True, "sample": sample}), 201

    @app.route("/api/sim/control", methods=["POST"])
    def api_sim_control():
        data = request.get_json(silent=True) or {}
        action = data.get("action")

        with controller._lock:
            if action == "set_mode":
                mode = data.get("mode", "city_drive")
                try:
                    controller.simulator.set_mode(mode)
                except ValueError as exc:
                    return jsonify({"error": str(exc)}), 400
                return jsonify({"ok": True, "mode": controller.simulator.mode})

            if action == "inject_fault":
                fault = data.get("fault")
                try:
                    controller.simulator.inject_fault(fault)
                except ValueError as exc:
                    return jsonify({"error": str(exc)}), 400
                return jsonify({"ok": True, "active_fault": controller.simulator.active_fault})

            if action == "pause":
                controller.sim_running = False
                return jsonify({"ok": True, "running": False})

            if action == "resume":
                controller.sim_running = True
                return jsonify({"ok": True, "running": True})

            if action == "step":
                pass  # handled outside lock below

            elif action == "manual_override":
                controller.simulator.set_manual_override(
                    voltage_v=data.get("voltage_v"),
                    current_a=data.get("current_a"),
                    temperature_c=data.get("temperature_c"),
                )
                return jsonify({"ok": True, "manual_override": controller.simulator.manual_override})

            elif action == "clear_override":
                controller.simulator.set_manual_override(None, None, None)
                return jsonify({"ok": True, "manual_override": None})

            elif action == "reset_pack":
                soc = float(data.get("soc_pct", 82.0))
                controller.simulator.reset_pack(soc_pct=soc)
                controller.soc_estimator.soc_pct = max(0.0, min(100.0, soc))
                controller.safety.relay_closed = True
                controller.safety.cutoff_reason = None
                controller.safety.buzzer_muted = False
                controller._last_event_codes.clear()
                return jsonify({"ok": True, "soc_pct": soc})

            else:
                return jsonify({"error": f"Unknown action '{action}'"}), 400

        sample = controller.step_simulation(dt_sec=SAMPLE_INTERVAL_SEC)
        return jsonify({"ok": True, "sample": sample})

    @app.route("/api/safety/reset_relay", methods=["POST"])
    def api_reset_relay():
        with controller._lock:
            latest = controller.latest_sample or {"voltage_v": 11.4, "current_a": 0.0, "temperature_c": 28.0}
            # If simulator fault is still active, remind user unless already cleared
            res = controller.safety.reset_relay(
                voltage_v=latest["voltage_v"],
                current_a=latest["current_a"],
                temperature_c=latest["temperature_c"],
            )
            if res["ok"]:
                ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                controller.db.log_event(
                    timestamp=ts,
                    event_type="RESET",
                    code="RELAY_RECONNECTED",
                    message=res["message"],
                    voltage_v=latest["voltage_v"],
                    current_a=latest["current_a"],
                    temperature_c=latest["temperature_c"],
                )
                controller._last_event_codes.clear()
        status_code = 200 if res["ok"] else 409
        return jsonify(res), status_code

    @app.route("/api/safety/mute_buzzer", methods=["POST"])
    def api_mute_buzzer():
        data = request.get_json(silent=True) or {}
        with controller._lock:
            if "muted" in data:
                controller.safety.buzzer_muted = bool(data["muted"])
            else:
                controller.safety.buzzer_muted = not controller.safety.buzzer_muted
            muted = controller.safety.buzzer_muted
        return jsonify({"ok": True, "buzzer_muted": muted})

    @app.route("/api/analytics", methods=["GET"])
    def api_analytics():
        rows = controller.db.get_recent_telemetry(limit=500)
        analysis = controller.detector.analyze_history(rows)
        stats = controller.db.get_summary_stats()
        return jsonify({"analysis": analysis, "stats": stats})

    @app.route("/api/analytics/retrain", methods=["POST"])
    def api_retrain_anomaly():
        rows = controller.db.get_recent_telemetry(limit=500)
        retrained = controller.detector.retrain_from_records(rows)
        if not retrained:
            return jsonify({
                "ok": False,
                "message": "Need at least 40 NORMAL telemetry samples in history to retrain IsolationForest.",
            }), 400
        return jsonify({"ok": True, "message": "IsolationForest retrained on recorded normal telemetry."})

    @app.route("/api/export.csv", methods=["GET"])
    def api_export_csv():
        csv_data = controller.db.export_csv(limit=5000)
        return Response(
            csv_data,
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=ev_battery_telemetry.csv"},
        )

    @app.route("/api/data/clear", methods=["POST"])
    def api_clear_data():
        with controller._lock:
            controller.db.clear_all()
            controller._last_event_codes.clear()
        controller.step_simulation(dt_sec=SAMPLE_INTERVAL_SEC)
        return jsonify({"ok": True, "message": "Telemetry history and event logs cleared."})

    return app


if __name__ == "__main__":
    flask_app = create_app(start_background=True)
    flask_app.run(host="127.0.0.1", port=5000, debug=False, use_reloader=False)
