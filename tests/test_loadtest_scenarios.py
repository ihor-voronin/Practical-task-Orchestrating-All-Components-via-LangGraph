import threading
from datetime import datetime

import pytest

from conftest import ADMIN_KEY, APPROVED_AT, NOW, RECORDS_KEY
from parking_bot.approval import AdminAgent
from parking_bot.approval.infrastructure import RestAdminChannel
from parking_bot.approval.infrastructure.rest_api import create_app as create_admin_app
from parking_bot.chatbot import ChatBot
from parking_bot.graph import build_graph
from parking_bot.loadtest.scenarios import (
    Check,
    load_admin_service,
    load_pipeline,
    load_records_server,
    run_concurrently,
)
from parking_bot.loadtest.servers import serve
from parking_bot.loadtest.stubs import CannedChatModel, KeywordAssistant
from parking_bot.records import ReservationFile, ReservationRecorder
from parking_bot.records.mcp_client import McpRecordsClient
from parking_bot.records.mcp_server import create_app as create_records_app


def test_run_concurrently_counts_requests_and_errors():
    def fails():
        raise RuntimeError("boom")

    result = run_concurrently("x", "step", [lambda: None, fails, lambda: None], clients=2)

    assert (result.requests, result.errors, result.clients) == (3, 1, 2)
    assert result.latency.count == 2 and result.throughput > 0


def test_run_concurrently_really_runs_in_parallel():
    # four calls can pass the barrier only if they are inside it at the same time
    barrier = threading.Barrier(4, timeout=5)

    result = run_concurrently("x", "step", [barrier.wait] * 4, clients=4)

    assert result.errors == 0


def test_answer_marked_as_error_counts_as_a_failure():
    class Turn:
        error = True

    assert run_concurrently("x", "step", [Turn], clients=1).errors == 1


def test_check_compares_expected_and_actual():
    assert Check("lines", 3, 3).ok
    assert not Check("lines", 3, 2).ok


@pytest.fixture
def records_url(tmp_path):
    file = tmp_path / "reservations.txt"
    with serve(create_records_app(ReservationFile(file), RECORDS_KEY)) as url:
        yield f"{url}/mcp", file


@pytest.fixture
def admin_url(admin_repo):
    with serve(create_admin_app(admin_repo, ADMIN_KEY, lambda: APPROVED_AT)) as url:
        yield url


def test_records_server_keeps_every_line_under_parallel_writes(records_url):
    url, file = records_url

    result = load_records_server(McpRecordsClient(url, RECORDS_KEY), file, 24, 8)

    assert [step.errors for step in result.steps] == [0, 0]
    assert all(check.ok for check in result.checks), result.checks
    # the second round wrote nothing new
    assert len(file.read_text(encoding="utf-8").splitlines()) == 24


def test_records_scenario_reports_a_server_that_refuses_the_key(records_url):
    url, file = records_url

    result = load_records_server(McpRecordsClient(url, "wrong-key-0123456789"), file, 3, 2)

    assert result.steps[0].errors == 3
    assert not result.checks[0].ok


def test_admin_service_handles_parallel_requests(admin_url):
    result = load_admin_service(RestAdminChannel(admin_url, ADMIN_KEY), 20, 8)

    assert [step.errors for step in result.steps] == [0, 0, 0]
    assert all(check.ok for check in result.checks), result.checks


def test_pipeline_under_parallel_customers_loses_nothing(deps, repo, records_url, admin_url):
    url, file = records_url
    channel = RestAdminChannel(admin_url, ADMIN_KEY)
    deps.assistant = KeywordAssistant()
    deps.admin_agent = AdminAgent(CannedChatModel(), channel, repo, lambda: NOW)
    deps.recorder = ReservationRecorder(repo, McpRecordsClient(url, RECORDS_KEY), lambda: NOW)

    result = load_pipeline(ChatBot(build_graph(deps)), channel, repo, file, 6, datetime(2030, 5, 6))

    assert sum(step.errors for step in result.steps) == 0
    assert all(check.ok for check in result.checks), result.checks


def test_doubled_line_fails_the_records_check(records_url, monkeypatch):
    url, file = records_url
    from parking_bot.records import file_store

    # a store that forgets what it wrote, so the second round adds every line again
    monkeypatch.setattr(file_store.ReservationFile, "_read", lambda self: "")

    result = load_records_server(McpRecordsClient(url, RECORDS_KEY), file, 4, 2)

    assert not all(check.ok for check in result.checks)


def test_wrong_answer_counts_as_an_error_in_the_pipeline(deps, repo, records_url, admin_url):
    url, file = records_url
    channel = RestAdminChannel(admin_url, ADMIN_KEY)

    class Deaf(KeywordAssistant):
        def extract_reservation(self, message, draft, *, now, pending):
            return super().extract_reservation("", draft, now=now, pending=pending)

    deps.assistant = Deaf()
    deps.admin_agent = AdminAgent(CannedChatModel(), channel, repo, lambda: NOW)
    deps.recorder = ReservationRecorder(repo, McpRecordsClient(url, RECORDS_KEY), lambda: NOW)

    result = load_pipeline(ChatBot(build_graph(deps)), channel, repo, file, 2, datetime(2030, 5, 6))

    by_step = {step.step: step.errors for step in result.steps}
    assert by_step["reservation details"] == 2
    assert not all(check.ok for check in result.checks)
