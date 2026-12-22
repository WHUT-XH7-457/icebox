"""SQLite 存储层：批量落盘（保护 TF 卡）、历史曲线聚合查询、告警记录与 CSV 导出."""

from __future__ import annotations

import csv
import io
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS samples (
    ts REAL PRIMARY KEY,
    t_box REAL,
    t_cold REAL,
    t_hot REAL,
    t_env REAL,
    door_open INTEGER NOT NULL,
    tec_duty REAL NOT NULL,
    fan_duty REAL NOT NULL,
    pi_duty REAL NOT NULL,
    ff_duty REAL NOT NULL,
    setpoint REAL NOT NULL,
    mode TEXT NOT NULL,
    controller TEXT NOT NULL,
    state TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    level TEXT NOT NULL,
    type TEXT NOT NULL,
    message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
"""


class StorageDB:
    """线程安全 SQLite 封装，支持内存缓冲批量刷盘."""

    def __init__(
        self,
        db_path: Path | str,
        flush_interval_sec: float = 10.0,
        retention_days: int = 90,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.flush_interval_sec = max(1.0, float(flush_interval_sec))
        self.retention_days = max(1, int(retention_days))

        self._lock = threading.RLock()
        self._sample_buf: List[Tuple[Any, ...]] = []
        self._event_buf: List[Tuple[Any, ...]] = []
        self._last_flush = time.monotonic()
        self._last_prune = 0.0

        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def buffer_sample(self, row: Dict[str, Any]) -> None:
        tup = (
            float(row["ts"]),
            row.get("t_box"),
            row.get("t_cold"),
            row.get("t_hot"),
            row.get("t_env"),
            1 if row.get("door_open") else 0,
            float(row.get("tec_duty", 0.0)),
            float(row.get("fan_duty", 0.0)),
            float(row.get("pi_duty", 0.0)),
            float(row.get("ff_duty", 0.0)),
            float(row.get("setpoint", 4.0)),
            str(row.get("mode", "off")),
            str(row.get("controller", "learned")),
            str(row.get("state", "off")),
        )
        with self._lock:
            self._sample_buf.append(tup)
            if (time.monotonic() - self._last_flush) >= self.flush_interval_sec:
                self.flush()

    def record_event(self, level: str, ev_type: str, message: str, ts: float | None = None) -> None:
        ts_val = time.time() if ts is None else float(ts)
        with self._lock:
            self._event_buf.append((ts_val, level, ev_type, message))
        if level in ("WARN", "ERROR"):
            self.flush()

    def flush(self) -> None:
        with self._lock:
            samples = self._sample_buf[:]
            events = self._event_buf[:]
            self._sample_buf.clear()
            self._event_buf.clear()
            self._last_flush = time.monotonic()

        if not samples and not events:
            return

        with self._connect() as conn:
            if samples:
                conn.executemany(
                    """INSERT OR REPLACE INTO samples
                       (ts, t_box, t_cold, t_hot, t_env, door_open, tec_duty, fan_duty,
                        pi_duty, ff_duty, setpoint, mode, controller, state)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    samples,
                )
            if events:
                conn.executemany(
                    "INSERT INTO events (ts, level, type, message) VALUES (?, ?, ?, ?)",
                    events,
                )
            now_wall = time.time()
            if (now_wall - self._last_prune) > 3600.0:
                cutoff = now_wall - self.retention_days * 86400.0
                conn.execute("DELETE FROM samples WHERE ts < ?", (cutoff,))
                conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
                self._last_prune = now_wall

    def query_history(
        self, from_ts: float, to_ts: float, step_sec: int = 10
    ) -> List[Dict[str, Any]]:
        self.flush()
        step_sec = max(1, int(step_sec))
        with self._connect() as conn:
            if step_sec <= 1:
                rows = conn.execute(
                    """SELECT ts, t_box, t_cold, t_hot, t_env, door_open,
                              tec_duty, fan_duty, setpoint, mode, controller, state
                       FROM samples WHERE ts >= ? AND ts <= ? ORDER BY ts ASC LIMIT 3000""",
                    (from_ts, to_ts),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT CAST(ts / ? AS INTEGER) * ? AS bucket_ts,
                              ROUND(AVG(t_box), 3) AS t_box,
                              ROUND(AVG(t_cold), 3) AS t_cold,
                              ROUND(AVG(t_hot), 3) AS t_hot,
                              ROUND(AVG(t_env), 3) AS t_env,
                              MAX(door_open) AS door_open,
                              ROUND(AVG(tec_duty), 4) AS tec_duty,
                              ROUND(AVG(fan_duty), 4) AS fan_duty,
                              ROUND(AVG(setpoint), 3) AS setpoint
                       FROM samples
                       WHERE ts >= ? AND ts <= ?
                       GROUP BY bucket_ts
                       ORDER BY bucket_ts ASC
                       LIMIT 3000""",
                    (step_sec, step_sec, from_ts, to_ts),
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if "bucket_ts" in d:
                d["ts"] = d.pop("bucket_ts")
            out.append(d)
        return out

    def query_events(self, limit: int = 100) -> List[Dict[str, Any]]:
        self.flush()
        limit = max(1, min(500, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, ts, level, type, message FROM events ORDER BY ts DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def export_csv(self, hours: float = 24.0) -> str:
        self.flush()
        from_ts = time.time() - max(0.1, float(hours)) * 3600.0
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT ts, t_box, t_cold, t_hot, t_env, door_open,
                          tec_duty, fan_duty, pi_duty, ff_duty, setpoint, mode, controller, state
                   FROM samples WHERE ts >= ? ORDER BY ts ASC""",
                (from_ts,),
            ).fetchall()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "timestamp",
                "iso_time",
                "t_box_c",
                "t_cold_c",
                "t_hot_c",
                "t_env_c",
                "door_open",
                "tec_duty",
                "fan_duty",
                "pi_baseline_duty",
                "feedforward_duty",
                "setpoint_c",
                "mode",
                "controller",
                "state",
            ]
        )
        for r in rows:
            iso = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"]))
            writer.writerow(
                [
                    f"{r['ts']:.1f}",
                    iso,
                    r["t_box"],
                    r["t_cold"],
                    r["t_hot"],
                    r["t_env"],
                    r["door_open"],
                    r["tec_duty"],
                    r["fan_duty"],
                    r["pi_duty"],
                    r["ff_duty"],
                    r["setpoint"],
                    r["mode"],
                    r["controller"],
                    r["state"],
                ]
            )
        return buf.getvalue()
