"""SQLite schema and seed data (hours, prices, spaces, reservations)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS working_hours (
    day_of_week INTEGER PRIMARY KEY CHECK (day_of_week BETWEEN 0 AND 6),
    day_name    TEXT NOT NULL,
    open_time   TEXT NOT NULL,
    close_time  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prices (
    id          INTEGER PRIMARY KEY,
    tariff      TEXT NOT NULL UNIQUE,
    unit        TEXT NOT NULL,
    amount      REAL NOT NULL CHECK (amount >= 0),
    currency    TEXT NOT NULL,
    description TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS parking_spaces (
    id         INTEGER PRIMARY KEY,
    label      TEXT NOT NULL UNIQUE,
    level      INTEGER NOT NULL,
    space_type TEXT NOT NULL CHECK (space_type IN ('standard', 'ev', 'accessible')),
    is_active  INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS reservations (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    first_name TEXT NOT NULL,
    last_name  TEXT NOT NULL,
    car_number TEXT NOT NULL,
    space_id   INTEGER NOT NULL REFERENCES parking_spaces (id),
    start_at   TEXT NOT NULL,
    end_at     TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'pending'
               CHECK (status IN ('pending', 'confirmed', 'rejected', 'cancelled')),
    created_at TEXT NOT NULL,
    -- filled in by the approval flow
    approval_request_id INTEGER,
    admin_comment       TEXT,
    decided_at          TEXT,
    CHECK (start_at < end_at)
);

CREATE INDEX IF NOT EXISTS idx_reservations_period
    ON reservations (space_id, start_at, end_at);
"""

WORKING_HOURS = [
    (0, "Monday", "06:00", "23:00"),
    (1, "Tuesday", "06:00", "23:00"),
    (2, "Wednesday", "06:00", "23:00"),
    (3, "Thursday", "06:00", "23:00"),
    (4, "Friday", "06:00", "23:00"),
    (5, "Saturday", "08:00", "22:00"),
    (6, "Sunday", "08:00", "22:00"),
]

PRICES = [
    ("hourly", "hour", 40.0, "UAH", "Standard space, per started hour"),
    ("daily", "day", 300.0, "UAH", "Standard space, up to 24 hours"),
    ("weekly", "week", 1500.0, "UAH", "Standard space, 7 consecutive days"),
    ("monthly", "month", 4500.0, "UAH", "Standard space, monthly subscription"),
    ("ev_charging", "kWh", 12.0, "UAH", "Electricity at EV charging spaces, on top of parking"),
    ("lost_ticket", "ticket", 500.0, "UAH", "Fee for a lost entry ticket"),
]

# (level, space_type, count) - 60 spaces
SPACE_LAYOUT = [
    (1, "accessible", 4),
    (1, "ev", 6),
    (1, "standard", 10),
    (2, "standard", 20),
    (3, "standard", 20),
]


def connect(path: Path | str) -> sqlite3.Connection:
    """Open the DB.

    The connection is shared between threads, ParkingRepository locks around it.
    """
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# columns an older parking.db may lack
_RESERVATION_COLUMNS = [
    ("approval_request_id", "INTEGER"),
    ("admin_comment", "TEXT"),
    ("decided_at", "TEXT"),
    # when the confirmed reservation was written to the reservations file
    ("recorded_at", "TEXT"),
]


def _migrate(conn: sqlite3.Connection) -> None:
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(reservations)")}
    for name, kind in _RESERVATION_COLUMNS:
        if name not in existing:
            conn.execute(f"ALTER TABLE reservations ADD COLUMN {name} {kind}")


def init_db(conn: sqlite3.Connection, *, seed: bool = True) -> None:
    """Create tables and load the seed data (safe to call twice)."""
    conn.executescript(SCHEMA)
    _migrate(conn)
    if not seed:
        return

    conn.execute("BEGIN")
    try:
        conn.executemany("INSERT OR IGNORE INTO working_hours VALUES (?, ?, ?, ?)", WORKING_HOURS)
        conn.executemany(
            "INSERT OR IGNORE INTO prices (tariff, unit, amount, currency, description) "
            "VALUES (?, ?, ?, ?, ?)",
            PRICES,
        )
        if conn.execute("SELECT COUNT(*) FROM parking_spaces").fetchone()[0] == 0:
            for level, space_type, count in SPACE_LAYOUT:
                prefix = {"standard": "S", "ev": "E", "accessible": "A"}[space_type]
                conn.executemany(
                    "INSERT INTO parking_spaces (label, level, space_type) VALUES (?, ?, ?)",
                    [(f"L{level}-{prefix}{n:02d}", level, space_type) for n in range(1, count + 1)],
                )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
