"""All three services for real: the graph, the admin service and the MCP records server
talk over HTTP on local ports. Only the language model is scripted."""

from datetime import datetime

import httpx
import pytest
from langchain_core.messages import AIMessage

from conftest import ADMIN_KEY, APPROVED_AT, NOW, RECORDS_KEY, verdict
from parking_bot.approval import AdminAgent
from parking_bot.approval.infrastructure import RestAdminChannel
from parking_bot.approval.infrastructure.rest_api import create_app as create_admin_app
from parking_bot.chatbot import ChatBot
from parking_bot.graph import build_graph, build_sync_graph
from parking_bot.loadtest.servers import serve
from parking_bot.records import ReservationFile, ReservationRecorder
from parking_bot.records.mcp_client import McpRecordsClient
from parking_bot.records.mcp_server import create_app as create_records_app
from parking_bot.reservation import ReservationExtraction

FULL = ReservationExtraction(
    first_name="Olena",
    last_name="Koval",
    car_number="AA 1234 BB",
    start_at="2030-05-06T10:00",
    end_at="2030-05-06T18:00",
)


@pytest.fixture
def system(deps, repo, admin_repo, admin_model, tmp_path):
    """The chatbot wired to both services; yields (bot, administrator's client, file)."""
    file = tmp_path / "confirmed_reservations.txt"
    admin_app = create_admin_app(admin_repo, ADMIN_KEY, lambda: APPROVED_AT)
    records_app = create_records_app(ReservationFile(file), RECORDS_KEY)
    with serve(admin_app) as admin_url, serve(records_app) as records_url:
        channel = RestAdminChannel(admin_url, ADMIN_KEY)
        deps.admin_agent = AdminAgent(admin_model, channel, repo, lambda: NOW)
        deps.recorder = ReservationRecorder(
            repo, McpRecordsClient(f"{records_url}/mcp", RECORDS_KEY), lambda: NOW
        )
        administrator = httpx.Client(base_url=admin_url, headers={"X-API-Key": ADMIN_KEY})
        yield ChatBot(build_graph(deps)), administrator, file
        administrator.close()


def book(bot, assistant, admin_model) -> int:
    assistant.extractions = [FULL]
    admin_model.responses.append(AIMessage("Please approve the reservation of Olena Koval."))
    bot.ask("I want to reserve a space", "t")
    return bot.ask("yes", "t").reservation_id


def test_booking_approval_and_file_over_real_http(system, assistant, admin_model):
    bot, administrator, file = system

    reservation_id = book(bot, assistant, admin_model)
    request = administrator.get("/requests", params={"status": "pending"}).json()[0]
    administrator.post(
        f"/requests/{request['id']}/decision", json={"decision": "approved", "comment": "Welcome"}
    ).raise_for_status()
    turn = bot.ask("what is the status of my reservation", "t")

    assert request["reservation_id"] == reservation_id
    assert "is confirmed" in turn.answer and "Welcome" in turn.answer
    assert file.read_text(encoding="utf-8") == (
        "Olena Koval | AA1234BB | 2030-05-06 10:00 - 2030-05-06 18:00 | 2030-05-01 14:42\n"
    )


def test_free_text_answer_is_read_and_the_reservation_is_written(system, assistant, admin_model):
    bot, administrator, file = system

    book(bot, assistant, admin_model)
    request = administrator.get("/requests", params={"status": "pending"}).json()[0]
    administrator.post(
        f"/requests/{request['id']}/reply", json={"message": "sure, let her park"}
    ).raise_for_status()
    admin_model.responses.append(verdict("approved"))
    turn = bot.ask("what is the status of my reservation", "t")

    assert "is confirmed" in turn.answer
    assert file.read_text(encoding="utf-8").startswith("Olena Koval | AA1234BB | ")


def test_refusal_leaves_the_file_untouched(system, assistant, admin_model):
    bot, administrator, file = system

    book(bot, assistant, admin_model)
    request = administrator.get("/requests", params={"status": "pending"}).json()[0]
    administrator.post(
        f"/requests/{request['id']}/decision", json={"decision": "refused", "comment": "Full"}
    ).raise_for_status()
    turn = bot.ask("what is the status of my reservation", "t")

    assert "declined" in turn.answer
    assert not file.exists() or file.read_text(encoding="utf-8") == ""


def test_scheduled_run_finishes_what_the_chat_left(system, assistant, admin_model, deps, repo):
    bot, administrator, file = system

    reservation_id = book(bot, assistant, admin_model)
    request = administrator.get("/requests", params={"status": "pending"}).json()[0]
    administrator.post(
        f"/requests/{request['id']}/decision", json={"decision": "approved", "comment": ""}
    ).raise_for_status()
    # the customer never comes back, the scheduled run picks it up
    state = build_sync_graph(deps.admin_agent, deps.recorder, repo).invoke({"outcomes": []})

    assert state["recorded"] == [reservation_id]
    assert repo.get_reservation(reservation_id).recorded_at == datetime.isoformat(
        NOW, timespec="minutes"
    )
    assert len(file.read_text(encoding="utf-8").splitlines()) == 1
