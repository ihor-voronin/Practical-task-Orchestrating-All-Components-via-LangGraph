from datetime import datetime

import pytest

from conftest import APPROVED_AT, NOW
from parking_bot.records import RecordError, RecordsUnavailableError


@pytest.fixture
def confirmed(repo, reservation):
    repo.decide(reservation.id, approved=True, comment="See you", decided_at=APPROVED_AT)
    return reservation


def _book(repo, plate):
    booked = repo.create_reservation(
        first_name="Olena",
        last_name="Koval",
        car_number=plate,
        start_at=datetime(2030, 5, 6, 10, 0),
        end_at=datetime(2030, 5, 6, 18, 0),
        created_at=NOW,
    )
    repo.decide(booked.id, approved=True, comment="", decided_at=APPROVED_AT)
    return booked.id


def test_confirmed_reservation_is_written_with_the_approval_time(
    recorder, records, repo, confirmed
):
    assert recorder.record(confirmed.id) is True

    assert [r.line() for r in records.records] == [
        "Olena Koval | AA1234BB | 2030-05-06 10:00 - 2030-05-06 18:00 | 2030-05-01 14:42"
    ]
    assert repo.get_reservation(confirmed.id).recorded_at == "2030-05-01T12:00"


def test_pending_and_refused_reservations_are_not_written(recorder, records, repo, reservation):
    assert recorder.record(reservation.id) is None
    repo.decide(reservation.id, approved=False, comment="Full", decided_at=APPROVED_AT)

    assert recorder.record(reservation.id) is None
    assert records.records == []


def test_unknown_reservation_is_nothing_to_write(recorder):
    assert recorder.record(999) is None


def test_written_reservation_is_not_sent_again(recorder, records, confirmed):
    recorder.record(confirmed.id)
    records.records.clear()

    assert recorder.record(confirmed.id) is True
    assert records.records == []


def test_server_that_is_down_is_raised_and_nothing_is_marked(recorder, records, repo, confirmed):
    records.down = True

    with pytest.raises(RecordsUnavailableError):
        recorder.record(confirmed.id)
    assert repo.get_reservation(confirmed.id).recorded_at is None


def test_failed_write_goes_through_once_the_server_is_back(recorder, records, repo, confirmed):
    records.down = True
    assert recorder.record_all([confirmed.id]) == {confirmed.id: False}
    records.down = False

    assert recorder.record_all([confirmed.id]) == {confirmed.id: True}
    assert len(records.records) == 1
    assert repo.list_unrecorded() == []


def test_value_the_file_cannot_hold_is_reported_not_raised(recorder, records, confirmed, conn):
    conn.execute("UPDATE reservations SET last_name = 'Ko|val'")

    assert recorder.record(confirmed.id) is False
    assert records.records == []


def test_record_all_leaves_out_what_has_nothing_to_write(recorder, repo, confirmed, records):
    assert recorder.record_all([confirmed.id, 999]) == {confirmed.id: True}


def test_record_all_stops_calling_a_server_that_is_down(recorder, records, repo):
    ids = [_book(repo, plate) for plate in ("AA1111AA", "AA2222AA", "AA3333AA")]
    records.down = True
    attempts = []
    original = records.record
    records.record = lambda record: attempts.append(record) or original(record)

    assert recorder.record_all(ids) == dict.fromkeys(ids, False)
    assert len(attempts) == 1


def test_refusal_by_the_server_is_not_a_reason_to_stop(recorder, records, repo, confirmed):
    def refuse(record):
        raise RecordError("the disk is full")

    records.record = refuse

    assert recorder.record(confirmed.id) is False
    assert repo.get_reservation(confirmed.id).recorded_at is None
