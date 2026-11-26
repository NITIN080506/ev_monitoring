"""Configuration, 3S Li-ion pack parameters, and safety thresholds."""

from dataclasses import dataclass, asdict


@dataclass(frozen=True)
class BatteryPackConfig:
    """Electrical and thermal constants for a protected 3S 18650 Li-ion pack."""

    name: str = "3S1P 18650 Li-ion Pack (Protected)"
    cells_in_series: int = 3
    nominal_voltage: float = 11.1
    min_voltage: float = 9.0
    max_voltage: float = 12.6
    capacity_ah: float = 2.5
    internal_resistance_ohm: float = 0.12
    ambient_temp_c: float = 27.0


@dataclass
class SafetyThresholds:
    """Warning and critical cutoff limits for battery monitoring."""

    overvoltage_warn: float = 12.55
    overvoltage_crit: float = 12.75
    undervoltage_warn: float = 9.60
    undervoltage_crit: float = 9.00

    overcurrent_discharge_warn: float = 3.20
    overcurrent_discharge_crit: float = 4.50
    overcurrent_charge_warn: float = -2.20
    overcurrent_charge_crit: float = -3.00

    overtemp_warn: float = 42.0
    overtemp_crit: float = 50.0
    undertemp_warn: float = 5.0
    rapid_temp_rise_warn_c_per_s: float = 0.8

    def to_dict(self) -> dict:
        return asdict(self)


PACK_CONFIG = BatteryPackConfig()
DEFAULT_THRESHOLDS = SafetyThresholds()
SAMPLE_INTERVAL_SEC = 1.0
DB_PATH = "data/battery_telemetry.db"
