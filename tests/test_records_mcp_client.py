import socket
import threading
import time
from datetime import datetime

import pytest
import uvicorn

from conftest import RECORDS_KEY
from parking_bot.records import RecordError, ReservationFile, ReservationRecord
from parking_bot.records.mcp_client import McpRecordsClient
from parking_bot.records.mcp_server import build_server, create_app

RECORD = ReservationRecord(
    "Olena Koval",
    "AA1234BB",
    datetime(2030, 5, 6, 10, 0),
    datetime(2030, 5, 6, 18, 0),
    datetime(2030, 5, 1, 12, 0),
)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def store(tmp_path) -> ReservationFile:
    return ReservationFile(tmp_path / "reservations.txt")


@pytest.fixture
def served(store):
    """The records server on a real local port."""
    port = free_port()
    config = uvicorn.Config(
        create_app(store, RECORDS_KEY), host="127.0.0.1", port=port, log_level="error"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=5)


def test_record_goes_through_the_tool(store):
    client = McpRecordsClient("memory", RECORDS_KEY, server=build_server(store))

    assert client.record(RECORD) is True
    assert client.record(RECORD) is False
    assert store.lines() == [RECORD.line()]


def test_refused_record_raises_with_the_reason(store):
    broken = ReservationRecord(
        "Olena Koval", "AA1234BB", RECORD.start_at, RECORD.end_at, RECORD.approved_at
    )
    object.__setattr__(broken, "name", "Olena | Koval")
    client = McpRecordsClient("memory", RECORDS_KEY, server=build_server(store))

    with pytest.raises(RecordError, match="Name"):
        client.record(broken)


def test_record_over_http_with_the_key(served, store):
    assert McpRecordsClient(served, RECORDS_KEY).record(RECORD) is True

    assert store.lines() == [RECORD.line()]


def test_wrong_key_is_reported_and_nothing_is_written(served, store):
    with pytest.raises(RecordError, match="did not accept the key"):
        McpRecordsClient(served, "another-key-another-key").record(RECORD)

    assert store.lines() == []


def test_server_that_hangs_is_given_up_on():
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        url = f"http://127.0.0.1:{silent.getsockname()[1]}/mcp"
        started = time.monotonic()

        with pytest.raises(RecordError, match="records-server"):
            McpRecordsClient(url, RECORDS_KEY, timeout=0.5).record(RECORD)

    # without the timeout of our own the SDK waits about 20 s here
    assert time.monotonic() - started < 5


def test_server_that_is_down_is_reported():
    client = McpRecordsClient(f"http://127.0.0.1:{free_port()}/mcp", RECORDS_KEY)

    with pytest.raises(RecordError, match="records-server"):
        client.record(RECORD)
