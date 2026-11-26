"""3S Li-ion battery physics simulator and hybrid SOC estimator."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Dict, Optional

from backend.config import BatteryPackConfig, PACK_CONFIG


# Piecewise OCV lookup table for a 3S NMC/18650 Li-ion pack (SOC% -> OCV in Volts)
_OCV_TABLE = [
    (0.0, 9.00),
    (5.0, 9.90),
    (10.0, 10.35),
    (20.0, 10.80),
    (30.0, 11.04),
    (40.0, 11.25),
    (50.0, 11.40),
    (60.0, 11.58),
    (70.0, 11.79),
    (80.0, 12.02),
    (90.0, 12.30),
    (95.0, 12.45),
    (100.0, 12.60),
]


def soc_to_ocv(soc_pct: float) -> float:
    """Interpolate open-circuit voltage (V) from State of Charge (%)."""
    soc = max(0.0, min(100.0, soc_pct))
    for i in range(len(_OCV_TABLE) - 1):
        s0, v0 = _OCV_TABLE[i]
        s1, v1 = _OCV_TABLE[i + 1]
        if s0 <= soc <= s1:
            ratio = (soc - s0) / (s1 - s0)
            return v0 + ratio * (v1 - v0)
    return _OCV_TABLE[-1][1]


def ocv_to_soc(ocv_v: float) -> float:
    """Estimate State of Charge (%) from open-circuit voltage (V)."""
    if ocv_v <= _OCV_TABLE[0][1]:
        return 0.0
    if ocv_v >= _OCV_TABLE[-1][1]:
        return 100.0
    for i in range(len(_OCV_TABLE) - 1):
        s0, v0 = _OCV_TABLE[i]
        s1, v1 = _OCV_TABLE[i + 1]
        if v0 <= ocv_v <= v1:
            ratio = (ocv_v - v0) / (v1 - v0)
            return s0 + ratio * (s1 - s0)
    return 100.0


class HybridSOCEstimator:
    """Combines Coulomb counting with IR-compensated OCV correction."""

    def __init__(self, pack: BatteryPackConfig = PACK_CONFIG, initial_soc: float = 82.0) -> None:
        self.pack = pack
        self.soc_pct = max(0.0, min(100.0, initial_soc))

    def reset(self, voltage_v: float, current_a: float = 0.0) -> float:
        """Re-initialize SOC estimate from an IR-compensated OCV reading."""
        ocv_est = voltage_v + current_a * self.pack.internal_resistance_ohm
        self.soc_pct = ocv_to_soc(ocv_est)
        return self.soc_pct

    def update(self, voltage_v: float, current_a: float, dt_sec: float) -> Dict[str, float]:
        """Update SOC estimate from measured terminal voltage, current, and timestep."""
        # 1. Coulomb counting step (positive current = discharge)
        delta_ah = (current_a * max(0.0, dt_sec)) / 3600.0
        coulomb_soc = self.soc_pct - (delta_ah / self.pack.capacity_ah) * 100.0
        coulomb_soc = max(0.0, min(100.0, coulomb_soc))

        # 2. IR-compensated OCV estimate
        ocv_est = voltage_v + current_a * self.pack.internal_resistance_ohm
        ocv_soc = ocv_to_soc(ocv_est)

        # 3. Complementary fusion: trust OCV more at low current / rest, trust Coulomb counting under load
        abs_i = abs(current_a)
        ocv_weight = 0.25 if abs_i < 0.2 else (0.08 if abs_i < 1.5 else 0.03)
        self.soc_pct = max(0.0, min(100.0, (1.0 - ocv_weight) * coulomb_soc + ocv_weight * ocv_soc))

        return {
            "soc_pct": round(self.soc_pct, 2),
            "ocv_est_v": round(ocv_est, 3),
            "ocv_soc_pct": round(ocv_soc, 2),
        }


@dataclass
class SimulationReading:
    voltage_v: float
    current_a: float
    temperature_c: float
    power_w: float
    true_soc_pct: float
    mode: str
    active_fault: Optional[str]


class BatterySimulator:
    """Physics-inspired 3S EV battery simulator with driving profiles and fault injection."""

    VALID_MODES = ("idle", "city_drive", "highway_accel", "regen_charge")
    VALID_FAULTS = ("overheat", "overcurrent", "overvoltage", "undervoltage", "sensor_glitch")

    def __init__(self, pack: BatteryPackConfig = PACK_CONFIG, initial_soc: float = 82.0) -> None:
        self.pack = pack
        self.true_soc_pct = initial_soc
        self.temperature_c = pack.ambient_temp_c + 2.5
        self.mode = "city_drive"
        self.active_fault: Optional[str] = None
        self.manual_override: Optional[Dict[str, float]] = None
        self._tick = 0
        self._rng = random.Random(42)

    def set_mode(self, mode: str) -> str:
        if mode not in self.VALID_MODES:
            raise ValueError(f"Unsupported mode '{mode}'. Choose from {self.VALID_MODES}.")
        self.mode = mode
        return self.mode

    def inject_fault(self, fault: Optional[str]) -> Optional[str]:
        if fault is not None and fault not in self.VALID_FAULTS:
            raise ValueError(f"Unsupported fault '{fault}'. Choose from {self.VALID_FAULTS}.")
        self.active_fault = fault
        return self.active_fault

    def set_manual_override(
        self,
        voltage_v: Optional[float] = None,
        current_a: Optional[float] = None,
        temperature_c: Optional[float] = None,
    ) -> Optional[Dict[str, float]]:
        if voltage_v is None and current_a is None and temperature_c is None:
            self.manual_override = None
        else:
            self.manual_override = {
                "voltage_v": float(voltage_v) if voltage_v is not None else soc_to_ocv(self.true_soc_pct),
                "current_a": float(current_a) if current_a is not None else 1.2,
                "temperature_c": float(temperature_c) if temperature_c is not None else self.temperature_c,
            }
        return self.manual_override

    def reset_pack(self, soc_pct: float = 82.0) -> None:
        self.true_soc_pct = max(0.0, min(100.0, soc_pct))
        self.temperature_c = self.pack.ambient_temp_c + 2.5
        self.active_fault = None
        self.manual_override = None

    def _profile_current(self) -> float:
        t = self._tick
        if self.mode == "idle":
            return 0.08 + self._rng.uniform(-0.02, 0.02)
        if self.mode == "city_drive":
            # Stop-and-go city cycle with brief mild regen dips
            wave = 1.45 + 0.75 * math.sin(t * 0.28) + 0.35 * math.cos(t * 0.7)
            return max(-0.4, wave + self._rng.uniform(-0.08, 0.08))
        if self.mode == "highway_accel":
            wave = 2.85 + 0.65 * math.sin(t * 0.2)
            return max(1.8, wave + self._rng.uniform(-0.1, 0.1))
        if self.mode == "regen_charge":
            # CC/CV taper near full charge
            if self.true_soc_pct >= 99.5:
                return -0.08
            if self.true_soc_pct > 90.0:
                return -0.65 + self._rng.uniform(-0.05, 0.05)
            return -1.65 + self._rng.uniform(-0.06, 0.06)
        return 0.5

    def step(self, dt_sec: float = 1.0, relay_closed: bool = True) -> SimulationReading:
        """Advance physical simulation by dt_sec and return sensor reading."""
        self._tick += 1

        if self.manual_override is not None:
            current_a = self.manual_override["current_a"] if relay_closed else 0.0
            voltage_v = self.manual_override["voltage_v"]
            temperature_c = self.manual_override["temperature_c"]
            self.temperature_c = temperature_c
            return SimulationReading(
                voltage_v=round(voltage_v, 3),
                current_a=round(current_a, 3),
                temperature_c=round(temperature_c, 2),
                power_w=round(voltage_v * current_a, 2),
                true_soc_pct=round(self.true_soc_pct, 2),
                mode="manual_override",
                active_fault=self.active_fault,
            )

        # Base load current from selected EV profile
        current_a = self._profile_current()

        # Apply fault injection behaviors
        voltage_offset = 0.0
        ambient_heat_boost = 0.0

        if self.active_fault == "overcurrent":
            current_a = 5.45 + self._rng.uniform(-0.15, 0.15)
        elif self.active_fault == "overheat":
            ambient_heat_boost = 2.6  # rapid thermal climb simulating cooling loss
        elif self.active_fault == "overvoltage":
            current_a = -2.1
            voltage_offset = 1.65
        elif self.active_fault == "undervoltage":
            current_a = 2.4
            voltage_offset = -2.45
        elif self.active_fault == "sensor_glitch":
            # Sharp transient spike every tick while active
            current_a += self._rng.choice([-2.2, 2.6])
            voltage_offset = self._rng.choice([-0.85, 0.95])

        # Load cutoff protection forces physical current to 0A when contactor opens
        if not relay_closed:
            current_a = 0.0

        # Update true SOC via Coulomb integration
        delta_ah = (current_a * dt_sec) / 3600.0
        self.true_soc_pct = max(0.0, min(100.0, self.true_soc_pct - (delta_ah / self.pack.capacity_ah) * 100.0))

        # Auto-loop SOC gently during long demos so city/highway doesn't hit 0% and stall unless testing fault
        if self.active_fault is None:
            if self.mode in ("city_drive", "highway_accel") and self.true_soc_pct < 12.0:
                self.true_soc_pct = 88.0
            elif self.mode == "regen_charge" and self.true_soc_pct > 99.0:
                self.true_soc_pct = 35.0

        # Lumped thermal dynamics: Joule heating I^2*R + cooling to ambient
        joule_heat_rate = (current_a ** 2) * self.pack.internal_resistance_ohm * 0.28
        cooling_rate = (self.temperature_c - self.pack.ambient_temp_c) * 0.045
        dtemp = (joule_heat_rate + ambient_heat_boost - cooling_rate) * dt_sec
        self.temperature_c = max(0.0, self.temperature_c + dtemp + self._rng.uniform(-0.04, 0.04))

        # Terminal voltage = OCV(SOC) - I*R_int + fault offset + sensor noise
        r_effective = self.pack.internal_resistance_ohm * (1.0 + max(0.0, (25.0 - self.temperature_c) * 0.015))
        ocv = soc_to_ocv(self.true_soc_pct)
        terminal_v = ocv - current_a * r_effective + voltage_offset + self._rng.uniform(-0.012, 0.012)
        terminal_v = max(0.0, terminal_v)

        return SimulationReading(
            voltage_v=round(terminal_v, 3),
            current_a=round(current_a, 3),
            temperature_c=round(self.temperature_c, 2),
            power_w=round(terminal_v * current_a, 2),
            true_soc_pct=round(self.true_soc_pct, 2),
            mode=self.mode,
            active_fault=self.active_fault,
        )
