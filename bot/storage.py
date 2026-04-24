from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional


SCHEMA = """
CREATE TABLE IF NOT EXISTS poll_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    status TEXT NOT NULL,
    found_dates TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    date TEXT NOT NULL,
    time TEXT,
    status TEXT NOT NULL,
    reference TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class Storage:
    def __init__(self, path: str | Path = "state/bot.db"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self.path)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        finally:
            con.close()

    def log_poll(self, status: str, found_dates: Optional[str] = None, error: Optional[str] = None) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO poll_log (ts, status, found_dates, error) VALUES (?, ?, ?, ?)",
                (datetime.now(timezone.utc).isoformat(), status, found_dates, error),
            )

    def log_booking(
        self,
        date: str,
        time: Optional[str],
        status: str,
        reference: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO bookings (ts, date, time, status, reference, error) VALUES (?, ?, ?, ?, ?, ?)",
                (datetime.now(timezone.utc).isoformat(), date, time, status, reference, error),
            )

    def has_successful_booking(self) -> bool:
        with self._conn() as c:
            row = c.execute("SELECT 1 FROM bookings WHERE status = 'success' LIMIT 1").fetchone()
            return row is not None

    def kv_get(self, key: str) -> Optional[str]:
        with self._conn() as c:
            row = c.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else None

    def kv_set(self, key: str, value: str) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO kv (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, value, datetime.now(timezone.utc).isoformat()),
            )
