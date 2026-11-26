"""SQLite database persistence for telemetry readings and safety/anomaly events."""

from __future__ import annotations

from contextlib import contextmanager
import csv
import io
import os
import sqlite3
import threading
from typing import Dict, Iterator, List, Optional

from backend.config import DB_PATH


class TelemetryDatabase:
    """Thread-safe SQLite store for EV battery telemetry and alert logs."""

    def __init__(self, db_path: str = DB_PATH) -> None:
        self.db_path = db_path
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self._session() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS telemetry (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    voltage_v REAL NOT NULL,
                    current_a REAL NOT NULL,
                    power_w REAL NOT NULL,
                    temperature_c REAL NOT NULL,
                    soc_pct REAL NOT NULL,
                    status TEXT NOT NULL,
                    relay_closed INTEGER NOT NULL,
                    anomaly_score REAL NOT NULL,
                    is_anomaly INTEGER NOT NULL,
                    mode TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'simulator'
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    code TEXT NOT NULL,
                    message TEXT NOT NULL,
                    voltage_v REAL NOT NULL,
                    current_a REAL NOT NULL,
                    temperature_c REAL NOT NULL
                )
                """
            )
            conn.commit()

    def log_telemetry(self, sample: Dict) -> None:
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO telemetry (
                    timestamp, voltage_v, current_a, power_w, temperature_c,
                    soc_pct, status, relay_closed, anomaly_score, is_anomaly, mode, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sample["timestamp"],
                    sample["voltage_v"],
                    sample["current_a"],
                    sample["power_w"],
                    sample["temperature_c"],
                    sample["soc_pct"],
                    sample["status"],
                    1 if sample["relay_closed"] else 0,
                    sample["anomaly_score"],
                    1 if sample["is_anomaly"] else 0,
                    sample.get("mode", "unknown"),
                    sample.get("source", "simulator"),
                ),
            )
            conn.commit()

    def log_event(
        self,
        timestamp: str,
        event_type: str,
        code: str,
        message: str,
        voltage_v: float,
        current_a: float,
        temperature_c: float,
    ) -> None:
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO events (
                    timestamp, event_type, code, message, voltage_v, current_a, temperature_c
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (timestamp, event_type, code, message, voltage_v, current_a, temperature_c),
            )
            conn.commit()

    def get_recent_telemetry(self, limit: int = 120) -> List[Dict]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM telemetry ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        result = [dict(r) for r in reversed(rows)]
        for r in result:
            r["relay_closed"] = bool(r["relay_closed"])
            r["is_anomaly"] = bool(r["is_anomaly"])
        return result

    def get_recent_events(self, limit: int = 50) -> List[Dict]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_summary_stats(self) -> Dict:
        with self._session() as conn:
            t_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_readings,
                    ROUND(AVG(voltage_v), 3) AS avg_voltage_v,
                    ROUND(MIN(voltage_v), 3) AS min_voltage_v,
                    ROUND(MAX(voltage_v), 3) AS max_voltage_v,
                    ROUND(AVG(current_a), 3) AS avg_current_a,
                    ROUND(MAX(ABS(current_a)), 3) AS peak_current_a,
                    ROUND(AVG(temperature_c), 2) AS avg_temp_c,
                    ROUND(MAX(temperature_c), 2) AS max_temp_c,
                    SUM(CASE WHEN is_anomaly = 1 THEN 1 ELSE 0 END) AS anomaly_count
                FROM telemetry
                """
            ).fetchone()
            e_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_events,
                    SUM(CASE WHEN event_type = 'CRITICAL' OR event_type = 'CUTOFF' THEN 1 ELSE 0 END) AS critical_events
                FROM events
                """
            ).fetchone()

        return {
            "total_readings": t_row["total_readings"] or 0,
            "avg_voltage_v": t_row["avg_voltage_v"] or 0.0,
            "min_voltage_v": t_row["min_voltage_v"] or 0.0,
            "max_voltage_v": t_row["max_voltage_v"] or 0.0,
            "avg_current_a": t_row["avg_current_a"] or 0.0,
            "peak_current_a": t_row["peak_current_a"] or 0.0,
            "avg_temp_c": t_row["avg_temp_c"] or 0.0,
            "max_temp_c": t_row["max_temp_c"] or 0.0,
            "anomaly_count": t_row["anomaly_count"] or 0,
            "total_events": e_row["total_events"] or 0,
            "critical_events": e_row["critical_events"] or 0,
        }

    def export_csv(self, limit: int = 2000) -> str:
        rows = self.get_recent_telemetry(limit=limit)
        output = io.StringIO()
        fieldnames = [
            "id",
            "timestamp",
            "voltage_v",
            "current_a",
            "power_w",
            "temperature_c",
            "soc_pct",
            "status",
            "relay_closed",
            "anomaly_score",
            "is_anomaly",
            "mode",
            "source",
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k) for k in fieldnames})
        return output.getvalue()

    def clear_all(self) -> None:
        with self._session() as conn:
            conn.execute("DELETE FROM telemetry")
            conn.execute("DELETE FROM events")
