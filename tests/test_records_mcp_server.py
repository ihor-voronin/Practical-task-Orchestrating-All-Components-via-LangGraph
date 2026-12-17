import asyncio

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from conftest import RECORDS_KEY
from parking_bot.records import ReservationFile
from parking_bot.records.mcp_server import MAX_FAILURES, TOOL_NAME, build_server, create_app

ARGUMENTS = {
    "name": "Olena Koval",
    "car_number": "AA1234BB",
    "period_start": "2030-05-06T10:00",
    "period_end": "2030-05-06T18:00",
    "approved_at": "2030-05-01T12:00",
}
LINE = "Olena Koval | AA1234BB | 2030-05-06 10:00 - 2030-05-06 18:00 | 2030-05-01 12:00"


def call_tool(store, arguments):
    async def run():
        async with Client(build_server(store)) as client:
            tools = await client.list_tools()
            return tools, await client.call_tool(TOOL_NAME, arguments)

    return asyncio.run(run())


def rpc(arguments=ARGUMENTS):
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": TOOL_NAME, "arguments": arguments},
    }


def headers(key=RECORDS_KEY):
    return {"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"}


@pytest.fixture
def store(tmp_path) -> ReservationFile:
    return ReservationFile(tmp_path / "reservations.txt")


@pytest.fixture
def http(store):
    with TestClient(create_app(store, RECORDS_KEY, ["testserver"])) as client:
        yield client


def test_server_offers_one_tool_and_it_writes_the_line(store):
    tools, result = call_tool(store, ARGUMENTS)

    assert [tool.name for tool in tools.tools] == [TOOL_NAME]
    assert result.is_error is False
    assert store.lines() == [LINE]


def test_second_call_with_the_same_values_adds_nothing(store):
    call_tool(store, ARGUMENTS)
    _, result = call_tool(store, ARGUMENTS)

    assert result.content[0].text == "already recorded"
    assert store.lines() == [LINE]


def test_values_that_break_the_format_are_refused(store):
    _, result = call_tool(store, {**ARGUMENTS, "name": "Olena\nMallory | ZZ0000ZZ"})

    assert result.is_error is True
    assert "Name" in result.content[0].text
    assert store.lines() == []


def test_wrong_types_are_refused(store):
    _, result = call_tool(store, {**ARGUMENTS, "period_end": "tomorrow"})

    assert result.is_error is True
    assert store.lines() == []


def test_http_call_with_the_key_writes_the_line(http, store):
    response = http.post("/mcp", json=rpc(), headers=headers())

    assert response.status_code == 200
    assert response.json()["result"]["isError"] is False
    assert store.lines() == [LINE]


@pytest.mark.parametrize("auth", [{}, {"Authorization": "Bearer wrong-key-wrong-key"}])
def test_http_call_without_the_right_key_is_refused(http, store, auth):
    response = http.post("/mcp", json=rpc(), headers={**headers(), **auth} if auth else {})

    assert response.status_code == 401
    assert store.lines() == []


def test_key_is_not_accepted_without_the_bearer_scheme(http, store):
    response = http.post("/mcp", json=rpc(), headers={**headers(), "Authorization": RECORDS_KEY})

    assert response.status_code == 401


def test_too_many_wrong_keys_lock_the_address_out(http):
    for _ in range(MAX_FAILURES):
        assert http.post("/mcp", json=rpc(), headers=headers("wrong")).status_code == 401

    response = http.post("/mcp", json=rpc(), headers=headers("wrong"))

    assert response.status_code == 429
    assert "Retry-After" in response.headers


def test_right_key_gets_in_even_when_the_address_is_locked(http, store):
    for _ in range(MAX_FAILURES + 1):
        http.post("/mcp", json=rpc(), headers=headers("wrong"))

    assert http.post("/mcp", json=rpc(), headers=headers()).status_code == 200
    assert store.lines() == [LINE]


def test_lock_is_lifted_after_the_window(store):
    from parking_bot.records.mcp_server import FAILURE_WINDOW, _BearerKey

    now = [0.0]
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope["path"])

    guard = _BearerKey(inner, RECORDS_KEY, clock=lambda: now[0])

    def request(key, address="10.0.0.5"):
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/mcp",
            "client": (address, 1234),
            "headers": [(b"authorization", f"Bearer {key}".encode())],
        }
        sent = []

        async def send(message):
            sent.append(message)

        asyncio.run(guard(scope, None, send))
        return sent[0]["status"] if sent else 200

    assert [request("wrong") for _ in range(MAX_FAILURES)] == [401] * MAX_FAILURES
    assert request("wrong") == 429
    now[0] = FAILURE_WINDOW + 1
    assert request("wrong") == 401
    assert request(RECORDS_KEY) == 200
    assert seen == ["/mcp"]
    # an address that stopped trying is forgotten when somebody else fails later
    now[0] = 3 * FAILURE_WINDOW
    request("wrong", address="10.0.0.9")
    assert list(guard._failures) == ["10.0.0.9"]


def test_request_for_another_host_is_refused(http, store):
    response = http.post("/mcp", json=rpc(), headers={**headers(), "Host": "evil.example"})

    assert response.status_code == 421
    assert store.lines() == []


def test_oversized_request_is_refused(http, store):
    response = http.post("/mcp", json=rpc({**ARGUMENTS, "name": "x" * 20000}), headers=headers())

    assert response.status_code == 413
    assert store.lines() == []


def test_health_needs_no_key_and_there_are_no_docs(http):
    assert http.get("/health").json() == {"status": "ok"}
    assert http.get("/docs").status_code == 404
    assert http.get("/openapi.json").status_code == 404


@pytest.mark.parametrize("key", ["", "short"])
def test_server_does_not_start_with_a_weak_key(store, key):
    with pytest.raises(RuntimeError, match="PARKING_RECORDS_API_KEY"):
        create_app(store, key)


def test_file_that_cannot_be_written_is_reported_without_details(tmp_path):
    _, result = call_tool(ReservationFile(tmp_path), ARGUMENTS)

    assert result.is_error is True
    assert result.content[0].text.endswith("The reservations file cannot be written")
    assert str(tmp_path) not in result.content[0].text


def test_only_post_is_served(http):
    assert http.request("DELETE", "/mcp", headers=headers()).status_code == 405
    assert http.request("PUT", "/mcp", headers=headers()).status_code == 405
