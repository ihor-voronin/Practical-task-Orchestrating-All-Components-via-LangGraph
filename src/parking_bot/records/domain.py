"""One line of the confirmed reservations file."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

SEPARATOR = " | "
TIME_FORMAT = "%Y-%m-%d %H:%M"
MAX_NAME = 120
MAX_CAR_NUMBER = 12


class RecordError(Exception):
    """The record cannot be written (bad value or the server refused it)."""


class RecordsUnavailableError(RecordError):
    """The records server did not answer or did not let us in."""


def _clean(value: str, what: str, limit: int) -> str:
    # line breaks and tabs become single spaces here
    value = " ".join(value.split())
    if not value:
        raise RecordError(f"{what} is empty")
    if len(value) > limit:
        raise RecordError(f"{what} is longer than {limit} characters")
    # a "|" would read as one more column
    if "|" in value or not value.isprintable():
        raise RecordError(f"{what} contains characters that are not allowed")
    return value


@dataclass(frozen=True)
class ReservationRecord:
    name: str
    car_number: str
    start_at: datetime
    end_at: datetime
    approved_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _clean(self.name, "Name", MAX_NAME))
        object.__setattr__(
            self, "car_number", _clean(self.car_number, "Car number", MAX_CAR_NUMBER)
        )
        for moment in (self.start_at, self.end_at, self.approved_at):
            if moment.tzinfo is not None:
                # the file has no place for an offset, 10:00+05:00 would read as 10:00
                raise RecordError("Times must be local, without a UTC offset")
        if self.end_at <= self.start_at:
            raise RecordError("The reservation ends before it starts")

    def line(self) -> str:
        """Name | Car Number | Reservation Period | Approval Time"""
        period = f"{self.start_at:{TIME_FORMAT}} - {self.end_at:{TIME_FORMAT}}"
        return SEPARATOR.join(
            [self.name, self.car_number, period, f"{self.approved_at:{TIME_FORMAT}}"]
        )
