"""Automated unit and API integration tests for Smart EV Battery Monitoring System."""

from __future__ import annotations

import os
import tempfile
import unittest

from app import create_app
from backend.anomaly import BatteryAnomalyDetector
from backend.battery_model import BatterySimulator, HybridSOCEstimator, ocv_to_soc, soc_to_ocv
from backend.database import TelemetryDatabase
from backend.safety import SafetyEngine


class TestBatteryModel(unittest.TestCase):
    def test_ocv_soc_roundtrip(self):
        for soc in (0.0, 20.0, 50.0, 80.0, 100.0):
            ocv = soc_to_ocv(soc)
            recovered = ocv_to_soc(ocv)
            self.assertAlmostEqual(soc, recovered, delta=0.5)

    def test_hybrid_soc_discharge_and_charge(self):
        est = HybridSOCEstimator(initial_soc=80.0)
        res_disch = est.update(voltage_v=11.75, current_a=2.5, dt_sec=36.0)
        self.assertLess(res_disch["soc_pct"], 80.0)

        prev = res_disch["soc_pct"]
        res_chg = est.update(voltage_v=12.15, current_a=-2.0, dt_sec=36.0)
        self.assertGreater(res_chg["soc_pct"], prev)

    def test_simulator_cutoff_zeros_current(self):
        sim = BatterySimulator(initial_soc=75.0)
        sim.inject_fault("overcurrent")
        reading_closed = sim.step(dt_sec=1.0, relay_closed=True)
        self.assertGreater(reading_closed.current_a, 4.5)

        reading_open = sim.step(dt_sec=1.0, relay_closed=False)
        self.assertEqual(reading_open.current_a, 0.0)


class TestSafetyAndAnomaly(unittest.TestCase):
    def test_safety_cutoff_and_safe_reset(self):
        safety = SafetyEngine()
        normal = safety.evaluate(11.5, 1.2, 30.0)
        self.assertEqual(normal["status"], "NORMAL")
        self.assertTrue(normal["relay_closed"])

        crit = safety.evaluate(11.2, 5.2, 32.0)
        self.assertEqual(crit["status"], "CRITICAL")
        self.assertFalse(crit["relay_closed"])
        self.assertTrue(crit["newly_tripped"])

        # Cannot reset while overheat/overcurrent persists
        blocked = safety.reset_relay(11.2, 5.2, 32.0)
        self.assertFalse(blocked["ok"])

        # Can reset once readings are safe
        allowed = safety.reset_relay(11.5, 0.0, 32.0)
        self.assertTrue(allowed["ok"])
        self.assertTrue(safety.relay_closed)

    def test_anomaly_detector_flags_spike(self):
        detector = BatteryAnomalyDetector()
        for _ in range(15):
            r = detector.score(11.6, 1.3, 29.0)
            self.assertFalse(r["is_anomaly"])

        spike = detector.score(9.1, 5.5, 48.0)
        self.assertTrue(spike["is_anomaly"])
        self.assertGreaterEqual(spike["anomaly_score"], 50.0)


class TestFlaskAPIAndDB(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_bms.db")
        self.app = create_app(start_background=False, db_path=self.db_path)
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_dashboard_and_state_endpoints(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)

        state = self.client.get("/api/state").get_json()
        self.assertIn("latest", state)
        self.assertIn("history", state)
        self.assertGreaterEqual(len(state["history"]), 1)

    def test_external_telemetry_triggers_cutoff_and_recovers(self):
        # Send critical overcurrent telemetry (simulating ESP32 payload)
        resp = self.client.post(
            "/api/telemetry",
            json={"voltage_v": 11.2, "current_a": 5.4, "temperature_c": 33.0, "source": "esp32"},
        )
        self.assertEqual(resp.status_code, 201)
        sample = resp.get_json()["sample"]
        self.assertEqual(sample["status"], "CRITICAL")
        self.assertFalse(sample["relay_closed"])

        # Relay reset should fail while latest reading is still in critical current
        bad_reset = self.client.post("/api/safety/reset_relay")
        self.assertEqual(bad_reset.status_code, 409)

        # Send safe idle reading, then reset relay
        self.client.post(
            "/api/telemetry",
            json={"voltage_v": 11.6, "current_a": 0.0, "temperature_c": 31.0, "source": "esp32"},
        )
        ok_reset = self.client.post("/api/safety/reset_relay")
        self.assertEqual(ok_reset.status_code, 200)
        self.assertTrue(ok_reset.get_json()["ok"])

    def test_sim_controls_analytics_and_csv_export(self):
        r1 = self.client.post("/api/sim/control", json={"action": "set_mode", "mode": "highway_accel"})
        self.assertEqual(r1.status_code, 200)

        r2 = self.client.post("/api/sim/control", json={"action": "step"})
        self.assertEqual(r2.status_code, 200)

        analytics = self.client.get("/api/analytics").get_json()
        self.assertGreaterEqual(analytics["analysis"]["total_samples"], 2)

        csv_resp = self.client.get("/api/export.csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("voltage_v,current_a", csv_resp.get_data(as_text=True))

        clr = self.client.post("/api/data/clear")
        self.assertEqual(clr.status_code, 200)

    def test_database_persistence(self):
        db = TelemetryDatabase(self.db_path)
        stats = db.get_summary_stats()
        self.assertGreaterEqual(stats["total_readings"], 1)


if __name__ == "__main__":
    unittest.main()
