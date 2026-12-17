"""Queries for hours, prices, spaces and reservations."""

from __future__ import annotations

import functools
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

SpaceType = Literal["standard", "ev", "accessible"]

# these statuses hold a space
BLOCKING_STATUSES = ("pending", "confirmed")


class DuplicateReservationError(Exception):
    """The car already has a reservation that overlaps the requested period."""


class NoSpaceAvailableError(Exception):
    """Raised when every matching space is taken for the requested period."""


@dataclass(frozen=True)
class WorkingHours:
    day_of_week: int
    day_name: str
    open_time: str
    close_time: str


@dataclass(frozen=True)
class Price:
    tariff: str
    unit: str
    amount: float
    currency: str
    description: str


@dataclass(frozen=True)
class Reservation:
    id: int
    first_name: str
    last_name: str
    car_number: str
    space_label: str
    start_at: datetime
    end_at: datetime
    status: str
    approval_request_id: int | None = None
    admin_comment: str | None = None
    created_at: str = ""
    decided_at: str | None = None
    recorded_at: str | None = None


_RESERVATION_SELECT = (
    "SELECT r.id, r.first_name, r.last_name, r.car_number, s.label AS space_label, "
    "r.start_at, r.end_at, r.status, r.approval_request_id, r.admin_comment, r.created_at, "
    "r.decided_at, r.recorded_at "
    "FROM reservations AS r JOIN parking_spaces AS s ON s.id = r.space_id "
)


def _reservation(row: sqlite3.Row) -> Reservation:
    data = dict(row)
    data["start_at"] = datetime.fromisoformat(data["start_at"])
    data["end_at"] = datetime.fromisoformat(data["end_at"])
    return Reservation(**data)


def _iso(value: datetime) -> str:
    """Naive local ISO string (sorts correctly as text)."""
    return value.replace(tzinfo=None).isoformat(timespec="minutes")


def _locked(method):
    """Run the method under the repo lock."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


class ParkingRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._lock = threading.RLock()

    def close(self) -> None:
        self._conn.close()

    @_locked
    def get_working_hours(self) -> list[WorkingHours]:
        rows = self._conn.execute(
            "SELECT day_of_week, day_name, open_time, close_time "
            "FROM working_hours ORDER BY day_of_week"
        ).fetchall()
        return [WorkingHours(**dict(row)) for row in rows]

    @_locked
    def get_hours_for(self, day_of_week: int) -> WorkingHours | None:
        row = self._conn.execute(
            "SELECT day_of_week, day_name, open_time, close_time "
            "FROM working_hours WHERE day_of_week = ?",
            (day_of_week,),
        ).fetchone()
        return WorkingHours(**dict(row)) if row else None

    @_locked
    def get_prices(self) -> list[Price]:
        rows = self._conn.execute(
            "SELECT tariff, unit, amount, currency, description FROM prices ORDER BY id"
        ).fetchall()
        return [Price(**dict(row)) for row in rows]

    @_locked
    def count_spaces(self) -> dict[str, int]:
        """Total active spaces per type."""
        rows = self._conn.execute(
            "SELECT space_type, COUNT(*) AS total FROM parking_spaces "
            "WHERE is_active = 1 GROUP BY space_type"
        ).fetchall()
        return {row["space_type"]: row["total"] for row in rows}

    @_locked
    def space_type_of(self, label: str) -> str:
        row = self._conn.execute(
            "SELECT space_type FROM parking_spaces WHERE label = ?", (label,)
        ).fetchone()
        return row["space_type"]

    @_locked
    def count_available(self, start_at: datetime, end_at: datetime) -> dict[str, int]:
        """Free spaces per type for the period."""
        if start_at >= end_at:
            raise ValueError("start_at must be before end_at")
        placeholders = ", ".join("?" for _ in BLOCKING_STATUSES)
        rows = self._conn.execute(
            f"""
            SELECT s.space_type, COUNT(*) AS free
            FROM parking_spaces AS s
            WHERE s.is_active = 1
              AND NOT EXISTS (
                  SELECT 1 FROM reservations AS r
                  WHERE r.space_id = s.id
                    AND r.status IN ({placeholders})
                    AND r.start_at < ? AND r.end_at > ?
              )
            GROUP BY s.space_type
            """,
            (*BLOCKING_STATUSES, _iso(end_at), _iso(start_at)),
        ).fetchall()
        free = {space_type: 0 for space_type in self.count_spaces()}
        free.update({row["space_type"]: row["free"] for row in rows})
        return free

    @_locked
    def create_reservation(
        self,
        *,
        first_name: str,
        last_name: str,
        car_number: str,
        start_at: datetime,
        end_at: datetime,
        space_type: SpaceType = "standard",
        created_at: datetime | None = None,
    ) -> Reservation:
        """Book the first free space of the given type.

        Lookup and insert run in one BEGIN IMMEDIATE transaction, otherwise two
        requests could get the same space.
        """
        if start_at >= end_at:
            raise ValueError("start_at must be before end_at")
        placeholders = ", ".join("?" for _ in BLOCKING_STATUSES)
        created = created_at or datetime.now()

        self._conn.execute("BEGIN IMMEDIATE")
        try:
            duplicate = self._conn.execute(
                f"SELECT 1 FROM reservations WHERE car_number = ? "
                f"AND status IN ({placeholders}) AND start_at < ? AND end_at > ? LIMIT 1",
                (car_number, *BLOCKING_STATUSES, _iso(end_at), _iso(start_at)),
            ).fetchone()
            if duplicate is not None:
                raise DuplicateReservationError(
                    f"{car_number} is already booked between {_iso(start_at)} and {_iso(end_at)}"
                )
            space = self._conn.execute(
                f"""
                SELECT s.id, s.label FROM parking_spaces AS s
                WHERE s.is_active = 1 AND s.space_type = ?
                  AND NOT EXISTS (
                      SELECT 1 FROM reservations AS r
                      WHERE r.space_id = s.id
                        AND r.status IN ({placeholders})
                        AND r.start_at < ? AND r.end_at > ?
                  )
                ORDER BY s.id LIMIT 1
                """,
                (space_type, *BLOCKING_STATUSES, _iso(end_at), _iso(start_at)),
            ).fetchone()
            if space is None:
                raise NoSpaceAvailableError(
                    f"No free {space_type} space between {_iso(start_at)} and {_iso(end_at)}"
                )
            cursor = self._conn.execute(
                "INSERT INTO reservations "
                "(first_name, last_name, car_number, space_id, start_at, end_at, status, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)",
                (
                    first_name,
                    last_name,
                    car_number,
                    space["id"],
                    _iso(start_at),
                    _iso(end_at),
                    _iso(created),
                ),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

        return Reservation(
            id=int(cursor.lastrowid),
            first_name=first_name,
            last_name=last_name,
            car_number=car_number,
            space_label=space["label"],
            start_at=start_at.replace(tzinfo=None),
            end_at=end_at.replace(tzinfo=None),
            status="pending",
            created_at=_iso(created),
        )

    @_locked
    def get_reservation(self, reservation_id: int) -> Reservation | None:
        row = self._conn.execute(
            _RESERVATION_SELECT + "WHERE r.id = ?", (reservation_id,)
        ).fetchone()
        return _reservation(row) if row else None

    @_locked
    def list_pending(self) -> list[Reservation]:
        """Reservations still waiting for the administrator, oldest first."""
        rows = self._conn.execute(
            _RESERVATION_SELECT + "WHERE r.status = 'pending' ORDER BY r.id"
        ).fetchall()
        return [_reservation(row) for row in rows]

    @_locked
    def set_approval_request(self, reservation_id: int, request_id: int) -> None:
        self._conn.execute(
            "UPDATE reservations SET approval_request_id = ? WHERE id = ?",
            (request_id, reservation_id),
        )

    @_locked
    def decide(
        self,
        reservation_id: int,
        *,
        approved: bool,
        comment: str = "",
        decided_at: datetime | None = None,
    ) -> bool:
        """Store the administrator's decision.

        Only a pending reservation changes, so a decision that arrives twice is
        applied once. Returns False when nothing was updated.
        """
        cursor = self._conn.execute(
            "UPDATE reservations SET status = ?, admin_comment = ?, decided_at = ? "
            "WHERE id = ? AND status = 'pending'",
            (
                "confirmed" if approved else "rejected",
                comment or None,
                _iso(decided_at or datetime.now()),
                reservation_id,
            ),
        )
        return cursor.rowcount == 1

    @_locked
    def list_unrecorded(self) -> list[Reservation]:
        """Confirmed by the administrator but not yet in the reservations file."""
        rows = self._conn.execute(
            _RESERVATION_SELECT + "WHERE r.status = 'confirmed' AND r.decided_at IS NOT NULL "
            "AND r.recorded_at IS NULL ORDER BY r.id"
        ).fetchall()
        return [_reservation(row) for row in rows]

    @_locked
    def mark_recorded(self, reservation_id: int, recorded_at: datetime) -> None:
        self._conn.execute(
            "UPDATE reservations SET recorded_at = ? WHERE id = ?",
            (_iso(recorded_at), reservation_id),
        )
