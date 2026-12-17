import threading
from datetime import datetime, timedelta

from parking_bot.records import ReservationFile, ReservationRecord


def record(name="Olena Koval", day=6) -> ReservationRecord:
    start = datetime(2030, 5, day, 10, 0)
    return ReservationRecord(
        name, "AA1234BB", start, start + timedelta(hours=8), datetime(2030, 5, 1, 12, 0)
    )


def test_missing_file_reads_as_empty(tmp_path):
    assert ReservationFile(tmp_path / "none.txt").lines() == []


def test_append_creates_the_file_and_its_folder(tmp_path):
    store = ReservationFile(tmp_path / "out" / "reservations.txt")

    assert store.append(record()) is True

    assert (tmp_path / "out" / "reservations.txt").read_text(encoding="utf-8") == (
        "Olena Koval | AA1234BB | 2030-05-06 10:00 - 2030-05-06 18:00 | 2030-05-01 12:00\n"
    )


def test_same_record_is_written_once(tmp_path):
    store = ReservationFile(tmp_path / "reservations.txt")

    assert store.append(record()) is True
    assert store.append(record()) is False

    assert len(store.lines()) == 1


def test_records_are_kept_in_the_order_they_came(tmp_path):
    store = ReservationFile(tmp_path / "reservations.txt")

    store.append(record("Olena Koval", 6))
    store.append(record("Петро Іваненко", 7))

    assert [line.split(" | ")[0] for line in store.lines()] == ["Olena Koval", "Петро Іваненко"]


def test_line_cut_off_by_a_crash_does_not_swallow_the_next_one(tmp_path):
    path = tmp_path / "reservations.txt"
    path.write_text("Olena Koval | AA12", encoding="utf-8")

    ReservationFile(path).append(record("Petro Bondar"))

    assert ReservationFile(path).lines()[1].startswith("Petro Bondar | ")


def test_line_cut_off_inside_a_letter_does_not_block_the_file(tmp_path):
    path = tmp_path / "reservations.txt"
    path.write_bytes("Петро Іваненко | AA".encode()[:7])

    assert ReservationFile(path).append(record("Olena Koval")) is True
    assert ReservationFile(path).lines()[1].startswith("Olena Koval | ")


def test_parallel_writers_do_not_lose_or_mix_lines(tmp_path):
    store = ReservationFile(tmp_path / "reservations.txt")
    threads = [
        threading.Thread(target=store.append, args=(record(f"Driver {n}"),)) for n in range(20)
    ]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    names = sorted(line.split(" | ")[0] for line in store.lines())
    assert names == sorted(f"Driver {n}" for n in range(20))


def test_check_passes_for_a_new_file_and_fails_for_a_folder(tmp_path):
    import pytest

    ReservationFile(tmp_path / "new" / "reservations.txt").check_writable()

    with pytest.raises(OSError):
        ReservationFile(tmp_path).check_writable()
