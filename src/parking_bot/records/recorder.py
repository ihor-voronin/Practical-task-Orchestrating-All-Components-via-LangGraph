"""Takes confirmed reservations from the database and puts them in the file."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Protocol

from parking_bot.db import ParkingRepository
from parking_bot.records.domain import RecordError, RecordsUnavailableError, ReservationRecord

logger = logging.getLogger(__name__)


class RecordSink(Protocol):
    """Where confirmed reservations are written (the MCP records server)."""

    def record(self, record: ReservationRecord) -> object: ...


class ReservationRecorder:
    def __init__(
        self,
        repository: ParkingRepository,
        records: RecordSink,
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._repository = repository
        self._records = records
        self._clock = clock

    def record(self, reservation_id: int) -> bool | None:
        """Write one reservation.

        True: it is in the file. False: it could not be written. None: there is nothing
        to write (unknown, not confirmed). Raises RecordsUnavailableError when the
        server cannot be reached.
        """
        reservation = self._repository.get_reservation(reservation_id)
        if reservation is None or reservation.status != "confirmed" or not reservation.decided_at:
            return None
        if reservation.recorded_at:
            return True
        try:
            self._records.record(
                ReservationRecord(
                    name=f"{reservation.first_name} {reservation.last_name}".strip(),
                    car_number=reservation.car_number,
                    start_at=reservation.start_at,
                    end_at=reservation.end_at,
                    approved_at=datetime.fromisoformat(reservation.decided_at),
                )
            )
        except RecordsUnavailableError:
            # a kind of RecordError, but this one the caller has to see
            raise
        except RecordError as error:
            # a value the file cannot hold, or the server answered and said no
            logger.error("Reservation %s could not be written: %s", reservation.id, error)
            return False
        self._repository.mark_recorded(reservation.id, self._clock())
        return True

    def record_all(self, reservation_ids: Iterable[int]) -> dict[int, bool]:
        """Write several reservations, the ones with nothing to write are left out."""
        results: dict[int, bool] = {}
        reachable = True
        for reservation_id in reservation_ids:
            if not reachable:
                results[reservation_id] = False
                continue
            try:
                written = self.record(reservation_id)
            except RecordsUnavailableError as error:
                # no point in waiting for the same dead server once per reservation
                logger.warning("Reservation %s is not in the file yet: %s", reservation_id, error)
                reachable = False
                written = False
            if written is not None:
                results[reservation_id] = written
        return results
