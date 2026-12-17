from datetime import datetime

import pytest

from parking_bot.records import RecordError, ReservationRecord

START = datetime(2030, 5, 6, 10, 0)
END = datetime(2030, 5, 6, 18, 0)
APPROVED = datetime(2030, 5, 1, 12, 5)


def test_line_has_name_car_period_and_approval_time():
    record = ReservationRecord("Olena Koval", "AA1234BB", START, END, APPROVED)

    assert record.line() == (
        "Olena Koval | AA1234BB | 2030-05-06 10:00 - 2030-05-06 18:00 | 2030-05-01 12:05"
    )


def test_extra_spaces_in_the_name_are_collapsed():
    record = ReservationRecord("  Olena   Koval ", "AA1234BB", START, END, APPROVED)

    assert record.name == "Olena Koval"


@pytest.mark.parametrize(
    "name",
    ["", "   ", "Olena | Koval", "Olena\nKoval | ZZ0000ZZ", "Olena\x00Koval", "x" * 121],
)
def test_name_that_would_break_the_file_is_refused(name):
    with pytest.raises(RecordError, match="Name"):
        ReservationRecord(name, "AA1234BB", START, END, APPROVED)


def test_line_break_in_a_name_cannot_start_a_new_line():
    record = ReservationRecord("Olena\nKoval\tX", "AA1234BB", START, END, APPROVED)

    assert record.line().startswith("Olena Koval X | ")


def test_car_number_is_checked_too():
    with pytest.raises(RecordError, match="Car number"):
        ReservationRecord("Olena Koval", "AA1234BB|x", START, END, APPROVED)


def test_period_must_end_after_it_starts():
    with pytest.raises(RecordError, match="ends before"):
        ReservationRecord("Olena Koval", "AA1234BB", END, START, APPROVED)


def test_time_with_an_offset_is_refused():
    from datetime import UTC

    with pytest.raises(RecordError, match="offset"):
        ReservationRecord("Olena Koval", "AA1234BB", START.replace(tzinfo=UTC), END, APPROVED)
