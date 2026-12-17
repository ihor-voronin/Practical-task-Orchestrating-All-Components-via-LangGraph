from datetime import datetime

import httpx
from langchain_core.messages import AIMessage

from conftest import ADMIN_KEY, APPROVED_AT, NOW, verdict
from parking_bot.approval import AdminAgent
from parking_bot.approval.application.agent import CLARIFICATION
from parking_bot.approval.infrastructure import RestAdminChannel


def test_request_text_comes_from_the_model_with_the_facts_attached(
    admin_agent, admin_model, reservation
):
    admin_model.responses = [AIMessage("Please approve Olena Koval, AA1234BB.")]

    message, facts = admin_agent.compose_request(reservation)

    assert message == "Please approve Olena Koval, AA1234BB."
    assert facts["customer"] == "Olena Koval"
    assert facts["car_number"] == "AA1234BB"
    assert facts["space"].endswith("(standard)")
    assert facts["period"] == "2030-05-06 10:00 - 2030-05-06 18:00"
    # 50 standard spaces, one of them taken by this reservation
    assert (facts["free"], facts["total"]) == ("49", "50")
    prompt = " ".join(str(m.content) for m in admin_model.calls[-1])
    assert "AA1234BB" in prompt and "49 of 50" in prompt


def test_request_is_still_written_when_the_model_fails(admin_agent, reservation):
    # no scripted response: the model call raises

    message, _ = admin_agent.compose_request(reservation)

    assert "reservation no. 1" in message
    assert "Olena Koval" in message and "AA1234BB" in message


def test_submit_sends_the_request_and_remembers_its_id(
    admin_agent, admin_model, channel, repo, reservation
):
    admin_model.responses = [AIMessage("Please approve.")]

    request_id = admin_agent.submit(reservation)

    assert repo.get_reservation(reservation.id).approval_request_id == request_id
    assert channel.fetch(request_id).message == "Please approve."


def test_sync_keeps_waiting_while_the_administrator_is_silent(
    admin_agent, admin_model, repo, reservation
):
    admin_model.responses = [AIMessage("Please approve.")]
    admin_agent.submit(reservation)

    outcome = admin_agent.sync(reservation.id)

    assert (outcome.status, outcome.changed) == ("pending", False)
    assert repo.get_reservation(reservation.id).status == "pending"


def test_plain_approval_confirms_the_reservation(
    admin_agent, admin_model, channel, repo, reservation
):
    admin_model.responses = [AIMessage("Please approve.")]
    request_id = admin_agent.submit(reservation)
    channel.decide(request_id, "approved", "See you")

    outcome = admin_agent.sync(reservation.id)

    assert (outcome.status, outcome.comment, outcome.changed) == ("confirmed", "See you", True)
    stored = repo.get_reservation(reservation.id)
    assert (stored.status, stored.admin_comment) == ("confirmed", "See you")
    # a plain decision needs no model call
    assert len(admin_model.calls) == 1


def test_plain_refusal_rejects_the_reservation_and_frees_the_space(
    admin_agent, admin_model, channel, repo, reservation
):
    admin_model.responses = [AIMessage("Please approve.")]
    request_id = admin_agent.submit(reservation)
    channel.decide(request_id, "refused", "Level closed for cleaning")

    outcome = admin_agent.sync(reservation.id)

    assert (outcome.status, outcome.changed) == ("rejected", True)
    assert repo.count_available(reservation.start_at, reservation.end_at)["standard"] == 50


def test_free_text_reply_is_read_by_the_model(admin_agent, admin_model, channel, repo, reservation):
    admin_model.responses = [
        AIMessage("Please approve."),
        verdict("refused", "The level is closed for cleaning that day."),
    ]
    request_id = admin_agent.submit(reservation)
    channel.reply(request_id, "nope, L1 is being cleaned, tell Viktor to call me")

    outcome = admin_agent.sync(reservation.id)

    assert outcome.status == "rejected"
    assert outcome.comment == "The level is closed for cleaning that day."
    resolved = channel.fetch(request_id)
    assert (resolved.status, resolved.decided_by) == ("refused", "agent")
    assert "Viktor" in str(admin_model.calls[-1][-1].content)


def test_unclear_reply_goes_back_to_the_administrator(
    admin_agent, admin_model, channel, repo, reservation
):
    admin_model.responses = [AIMessage("Please approve."), verdict("unclear")]
    request_id = admin_agent.submit(reservation)
    channel.reply(request_id, "which car is that?")

    outcome = admin_agent.sync(reservation.id)

    assert (outcome.status, outcome.changed) == ("pending", False)
    request = channel.fetch(request_id)
    assert (request.status, request.agent_note) == ("pending", CLARIFICATION)
    assert repo.get_reservation(reservation.id).status == "pending"


def test_reply_without_a_usable_verdict_counts_as_unclear(admin_agent, admin_model):
    admin_model.responses = [AIMessage("I think it is fine")]

    assert admin_agent.interpret_reply("ok").decision == "unclear"


def test_decision_is_applied_only_once(admin_agent, admin_model, channel, reservation):
    admin_model.responses = [AIMessage("Please approve.")]
    request_id = admin_agent.submit(reservation)
    channel.decide(request_id, "approved")

    first = admin_agent.sync(reservation.id)
    second = admin_agent.sync(reservation.id)

    assert first.changed and not second.changed
    assert second.status == "confirmed"


def test_unknown_reservation_gives_none(admin_agent):
    assert admin_agent.sync(999) is None


def test_sync_all_retries_requests_that_were_never_sent(admin_model, channel, repo, reservation):
    def refuse(request):
        raise httpx.ConnectError("connection refused")

    down = RestAdminChannel(
        "http://admin.invalid",
        ADMIN_KEY,
        client=httpx.Client(base_url="http://admin.invalid", transport=httpx.MockTransport(refuse)),
    )
    admin_model.responses = [AIMessage("Please approve."), AIMessage("Please approve.")]

    offline = AdminAgent(admin_model, down, repo, lambda: NOW).sync_all()
    online = AdminAgent(admin_model, channel, repo, lambda: NOW).sync_all()

    assert [o.status for o in offline] == ["not_sent"]
    assert [o.status for o in online] == ["pending"]
    assert repo.get_reservation(reservation.id).approval_request_id is not None


def test_reply_stays_unread_while_the_model_is_down(admin_agent, admin_model, channel, reservation):
    admin_model.responses = [AIMessage("Please approve.")]
    request_id = admin_agent.submit(reservation)
    channel.reply(request_id, "ok fine")

    # nothing scripted, so the model call fails
    assert admin_agent.sync(reservation.id).status == "pending"
    assert channel.fetch(request_id).status == "replied"

    admin_model.responses = [verdict("approved")]
    assert admin_agent.sync(reservation.id).status == "confirmed"


def test_long_reason_is_cut_to_what_the_service_accepts(
    admin_agent, admin_model, channel, reservation
):
    admin_model.responses = [AIMessage("Please approve."), verdict("refused", "x" * 800)]
    request_id = admin_agent.submit(reservation)
    channel.reply(request_id, "no, because ...")

    outcome = admin_agent.sync(reservation.id)

    assert outcome.status == "rejected"
    assert len(channel.fetch(request_id).comment) == 500


def test_old_request_is_not_reused_for_another_customer(admin_agent, admin_model, channel, repo):
    # admin.db survived, parking.db was recreated and numbering started again
    channel.send(1, "old", {"car_number": "KA7777KA"})
    channel.decide(1, "approved", "Welcome")
    admin_model.responses = [AIMessage("Please approve.")]
    reservation = repo.create_reservation(
        first_name="Olena",
        last_name="Koval",
        car_number="AA1234BB",
        start_at=NOW.replace(day=6),
        end_at=NOW.replace(day=7),
        created_at=NOW,
    )

    request_id = admin_agent.submit(reservation)

    request = channel.fetch(request_id)
    assert (request.status, request.details["car_number"]) == ("pending", "AA1234BB")
    assert admin_agent.sync(reservation.id).status == "pending"


def test_decision_made_before_the_bot_knew_the_request_id(
    admin_agent, admin_model, channel, repo, reservation
):
    # the first POST went through but its answer was lost
    _, facts = admin_agent.compose_request(reservation, plain=True)
    sent = channel.send(reservation.id, "Please approve.", facts)
    channel.decide(sent.id, "approved", "Welcome")

    outcome = admin_agent.sync(reservation.id)

    assert (outcome.status, outcome.comment) == ("confirmed", "Welcome")
    assert len(channel.list_requests()) == 1


def approve(admin_agent, admin_model, channel, reservation):
    admin_model.responses = [AIMessage("Please approve.")]
    channel.decide(admin_agent.submit(reservation), "approved", "See you")
    return admin_agent.sync(reservation.id)


def test_approved_reservation_is_written_to_the_file(
    admin_agent, admin_model, channel, repo, records, reservation
):
    outcome = approve(admin_agent, admin_model, channel, reservation)

    assert outcome.recorded is True
    assert [r.line() for r in records.records] == [
        "Olena Koval | AA1234BB | 2030-05-06 10:00 - 2030-05-06 18:00 | 2030-05-01 14:42"
    ]
    assert repo.get_reservation(reservation.id).recorded_at == "2030-05-01T12:00"


def test_refused_reservation_is_not_written(
    admin_agent, admin_model, channel, records, reservation
):
    admin_model.responses = [AIMessage("Please approve.")]
    channel.decide(admin_agent.submit(reservation), "refused", "Full")

    outcome = admin_agent.sync(reservation.id)

    assert (outcome.status, outcome.recorded) == ("rejected", None)
    assert records.records == []


def test_approval_holds_when_the_records_server_is_down(
    admin_agent, admin_model, channel, repo, records, reservation
):
    records.down = True

    outcome = approve(admin_agent, admin_model, channel, reservation)

    assert (outcome.status, outcome.recorded) == ("confirmed", False)
    stored = repo.get_reservation(reservation.id)
    assert (stored.status, stored.recorded_at) == ("confirmed", None)


def test_failed_write_is_repeated_on_the_next_sync(
    admin_agent, admin_model, channel, repo, records, reservation
):
    records.down = True
    approve(admin_agent, admin_model, channel, reservation)
    records.down = False

    outcomes = admin_agent.sync_all()

    assert [(o.reservation_id, o.status, o.recorded) for o in outcomes] == [
        (reservation.id, "confirmed", True)
    ]
    assert len(records.records) == 1
    assert repo.list_unrecorded() == []


def test_status_check_also_repeats_the_write(
    admin_agent, admin_model, channel, records, reservation
):
    records.down = True
    approve(admin_agent, admin_model, channel, reservation)
    records.down = False

    outcome = admin_agent.sync(reservation.id)

    assert (outcome.changed, outcome.recorded) == (False, True)
    assert len(records.records) == 1


def test_written_reservation_is_not_sent_again(
    admin_agent, admin_model, channel, records, reservation
):
    approve(admin_agent, admin_model, channel, reservation)
    records.records.clear()

    admin_agent.sync(reservation.id)
    admin_agent.sync_all()

    assert records.records == []


def test_agent_without_a_records_server_only_updates_the_database(
    admin_model, channel, repo, reservation
):
    agent = AdminAgent(admin_model, channel, repo, lambda: NOW)

    outcome = approve(agent, admin_model, channel, reservation)

    assert (outcome.status, outcome.recorded) == ("confirmed", None)
    assert agent.sync_all() == []


def test_approval_time_is_the_administrators_not_the_time_of_the_sync(
    admin_model, channel, repo, records, reservation
):
    later = datetime(2030, 5, 3, 15, 0)
    agent = AdminAgent(admin_model, channel, repo, lambda: later, records)
    admin_model.responses = [AIMessage("Please approve.")]
    channel.decide(agent.submit(reservation), "approved", "")

    agent.sync(reservation.id)

    assert records.records[0].approved_at == APPROVED_AT


def test_value_the_file_cannot_hold_is_reported_not_raised(
    admin_agent, admin_model, channel, repo, records, reservation, conn
):
    approve(admin_agent, admin_model, channel, reservation)
    records.records.clear()
    conn.execute("UPDATE reservations SET recorded_at = NULL, last_name = 'Ko|val'")

    outcomes = admin_agent.sync_all()

    assert [o.recorded for o in outcomes] == [False]
    assert records.records == []


def test_free_text_approval_also_keeps_the_administrators_time(
    admin_model, channel, repo, records, reservation
):
    later = datetime(2031, 1, 1, 9, 0)
    agent = AdminAgent(admin_model, channel, repo, lambda: later, records)
    admin_model.responses = [AIMessage("Please approve."), verdict("approved")]
    channel.reply(agent.submit(reservation), "sure, let her park")

    agent.sync(reservation.id)

    assert records.records[0].approved_at == APPROVED_AT


def test_sync_all_stops_calling_a_records_server_that_is_down(
    admin_agent, admin_model, channel, repo, records
):
    for plate in ("AA1111AA", "AA2222AA", "AA3333AA"):
        booked = repo.create_reservation(
            first_name="Olena",
            last_name="Koval",
            car_number=plate,
            start_at=datetime(2030, 5, 6, 10, 0),
            end_at=datetime(2030, 5, 6, 18, 0),
            created_at=NOW,
        )
        admin_model.responses = [AIMessage("Please approve.")]
        channel.decide(admin_agent.submit(booked), "approved", "")
    admin_agent.sync_all()
    attempts = []
    repo._conn.execute("UPDATE reservations SET recorded_at = NULL")
    records.down = True
    original = records.record
    records.record = lambda record: attempts.append(record) or original(record)

    outcomes = admin_agent.sync_all()

    assert [o.recorded for o in outcomes] == [False, False, False]
    assert len(attempts) == 1
