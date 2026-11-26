"""Threshold evaluation, buzzer state, and load-disconnect safety controller."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import List, Optional

from backend.config import SafetyThresholds, DEFAULT_THRESHOLDS


@dataclass
class SafetyAlert:
    code: str
    severity: str  # "WARNING" | "CRITICAL"
    metric: str
    value: float
    threshold: float
    message: str

    def to_dict(self) -> dict:
        return asdict(self)


class SafetyEngine:
    """Evaluates battery telemetry against safety limits and manages load cutoff."""

    def __init__(self, thresholds: SafetyThresholds = DEFAULT_THRESHOLDS) -> None:
        self.thresholds = thresholds
        self.relay_closed: bool = True
        self.cutoff_reason: Optional[str] = None
        self.buzzer_muted: bool = False
        self._prev_temp_c: Optional[float] = None

    def evaluate(
        self,
        voltage_v: float,
        current_a: float,
        temperature_c: float,
        dt_sec: float = 1.0,
    ) -> dict:
        """Assess voltage, current, and temperature and update relay/buzzer state."""
        t = self.thresholds
        alerts: List[SafetyAlert] = []

        # Voltage checks
        if voltage_v >= t.overvoltage_crit:
            alerts.append(
                SafetyAlert(
                    code="OVERVOLTAGE_CRIT",
                    severity="CRITICAL",
                    metric="voltage_v",
                    value=voltage_v,
                    threshold=t.overvoltage_crit,
                    message=f"Critical overvoltage ({voltage_v:.2f}V >= {t.overvoltage_crit:.2f}V)",
                )
            )
        elif voltage_v >= t.overvoltage_warn:
            alerts.append(
                SafetyAlert(
                    code="OVERVOLTAGE_WARN",
                    severity="WARNING",
                    metric="voltage_v",
                    value=voltage_v,
                    threshold=t.overvoltage_warn,
                    message=f"High pack voltage warning ({voltage_v:.2f}V >= {t.overvoltage_warn:.2f}V)",
                )
            )

        if voltage_v <= t.undervoltage_crit:
            alerts.append(
                SafetyAlert(
                    code="UNDERVOLTAGE_CRIT",
                    severity="CRITICAL",
                    metric="voltage_v",
                    value=voltage_v,
                    threshold=t.undervoltage_crit,
                    message=f"Critical undervoltage ({voltage_v:.2f}V <= {t.undervoltage_crit:.2f}V)",
                )
            )
        elif voltage_v <= t.undervoltage_warn:
            alerts.append(
                SafetyAlert(
                    code="UNDERVOLTAGE_WARN",
                    severity="WARNING",
                    metric="voltage_v",
                    value=voltage_v,
                    threshold=t.undervoltage_warn,
                    message=f"Low pack voltage warning ({voltage_v:.2f}V <= {t.undervoltage_warn:.2f}V)",
                )
            )

        # Current checks (positive = discharge, negative = charge)
        if current_a >= t.overcurrent_discharge_crit:
            alerts.append(
                SafetyAlert(
                    code="OVERCURRENT_DISCHARGE_CRIT",
                    severity="CRITICAL",
                    metric="current_a",
                    value=current_a,
                    threshold=t.overcurrent_discharge_crit,
                    message=f"Critical discharge overcurrent ({current_a:.2f}A >= {t.overcurrent_discharge_crit:.2f}A)",
                )
            )
        elif current_a >= t.overcurrent_discharge_warn:
            alerts.append(
                SafetyAlert(
                    code="OVERCURRENT_DISCHARGE_WARN",
                    severity="WARNING",
                    metric="current_a",
                    value=current_a,
                    threshold=t.overcurrent_discharge_warn,
                    message=f"High discharge current ({current_a:.2f}A >= {t.overcurrent_discharge_warn:.2f}A)",
                )
            )

        if current_a <= t.overcurrent_charge_crit:
            alerts.append(
                SafetyAlert(
                    code="OVERCURRENT_CHARGE_CRIT",
                    severity="CRITICAL",
                    metric="current_a",
                    value=current_a,
                    threshold=t.overcurrent_charge_crit,
                    message=f"Critical charge overcurrent ({current_a:.2f}A <= {t.overcurrent_charge_crit:.2f}A)",
                )
            )
        elif current_a <= t.overcurrent_charge_warn:
            alerts.append(
                SafetyAlert(
                    code="OVERCURRENT_CHARGE_WARN",
                    severity="WARNING",
                    metric="current_a",
                    value=current_a,
                    threshold=t.overcurrent_charge_warn,
                    message=f"High charge current ({current_a:.2f}A <= {t.overcurrent_charge_warn:.2f}A)",
                )
            )

        # Temperature checks
        if temperature_c >= t.overtemp_crit:
            alerts.append(
                SafetyAlert(
                    code="OVERTEMP_CRIT",
                    severity="CRITICAL",
                    metric="temperature_c",
                    value=temperature_c,
                    threshold=t.overtemp_crit,
                    message=f"Critical battery overheat ({temperature_c:.1f}°C >= {t.overtemp_crit:.1f}°C)",
                )
            )
        elif temperature_c >= t.overtemp_warn:
            alerts.append(
                SafetyAlert(
                    code="OVERTEMP_WARN",
                    severity="WARNING",
                    metric="temperature_c",
                    value=temperature_c,
                    threshold=t.overtemp_warn,
                    message=f"Elevated battery temperature ({temperature_c:.1f}°C >= {t.overtemp_warn:.1f}°C)",
                )
            )
        elif temperature_c <= t.undertemp_warn:
            alerts.append(
                SafetyAlert(
                    code="UNDERTEMP_WARN",
                    severity="WARNING",
                    metric="temperature_c",
                    value=temperature_c,
                    threshold=t.undertemp_warn,
                    message=f"Low temperature warning ({temperature_c:.1f}°C <= {t.undertemp_warn:.1f}°C)",
                )
            )

        # Rapid thermal rise check
        dt_rate = 0.0
        if self._prev_temp_c is not None and dt_sec > 0:
            dt_rate = (temperature_c - self._prev_temp_c) / dt_sec
            if dt_rate >= t.rapid_temp_rise_warn_c_per_s:
                alerts.append(
                    SafetyAlert(
                        code="RAPID_TEMP_RISE",
                        severity="WARNING",
                        metric="temp_rate_c_per_s",
                        value=round(dt_rate, 2),
                        threshold=t.rapid_temp_rise_warn_c_per_s,
                        message=f"Rapid temperature rise detected (+{dt_rate:.2f}°C/s)",
                    )
                )
        self._prev_temp_c = temperature_c

        critical_alerts = [a for a in alerts if a.severity == "CRITICAL"]
        warning_alerts = [a for a in alerts if a.severity == "WARNING"]

        newly_tripped = False
        if critical_alerts:
            status = "CRITICAL"
            if self.relay_closed:
                self.relay_closed = False
                self.cutoff_reason = critical_alerts[0].message
                newly_tripped = True
        elif not self.relay_closed:
            # Stay in latched cutoff until operator explicitly resets
            status = "CRITICAL"
        elif warning_alerts:
            status = "WARNING"
        else:
            status = "NORMAL"

        buzzer_active = (status in ("WARNING", "CRITICAL")) and not self.buzzer_muted

        return {
            "status": status,
            "alerts": [a.to_dict() for a in alerts],
            "relay_closed": self.relay_closed,
            "newly_tripped": newly_tripped,
            "cutoff_reason": self.cutoff_reason,
            "buzzer_active": buzzer_active,
            "buzzer_muted": self.buzzer_muted,
            "temp_rate_c_per_s": round(dt_rate, 3),
        }

    def reset_relay(self, voltage_v: float, current_a: float, temperature_c: float) -> dict:
        """Attempt to re-close load relay if present readings are outside critical bounds."""
        t = self.thresholds
        blocking = []
        if voltage_v >= t.overvoltage_crit or voltage_v <= t.undervoltage_crit:
            blocking.append(f"Voltage {voltage_v:.2f}V is in critical range")
        if current_a >= t.overcurrent_discharge_crit or current_a <= t.overcurrent_charge_crit:
            blocking.append(f"Current {current_a:.2f}A is in critical range")
        if temperature_c >= t.overtemp_crit:
            blocking.append(f"Temperature {temperature_c:.1f}°C is still above {t.overtemp_crit:.1f}°C")

        if blocking:
            return {"ok": False, "message": "Cannot reconnect load: " + "; ".join(blocking)}

        self.relay_closed = True
        self.cutoff_reason = None
        return {"ok": True, "message": "Load contactor reconnected safely."}
