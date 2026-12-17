"""Graph nodes.

External stuff (LLM, vector store, DB, redactor, clock) comes in via Dependencies.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, RemoveMessage

from parking_bot.approval import AdminAgent, ChannelError
from parking_bot.assistant import Assistant
from parking_bot.db import (
    DuplicateReservationError,
    NoSpaceAvailableError,
    ParkingRepository,
    Reservation,
)
from parking_bot.graph.state import ChatState
from parking_bot.guardrails import REFUSAL_MESSAGE, PiiRedactor, check_input
from parking_bot.rag import KnowledgeBase
from parking_bot.records import ReservationRecorder
from parking_bot.reservation import (
    ReservationDraft,
    apply_extraction,
    format_period,
    is_affirmative,
    is_cancel,
    is_negative,
    next_question,
    summarise,
)
from parking_bot.reservation.validation import (
    EXAMPLE_CAR_NUMBER,
    FieldError,
    normalise_car_number,
    validate_period,
)

logger = logging.getLogger(__name__)

GREETING = (
    "Hello! I'm the CityPark Central assistant. I can tell you about the car park - location, "
    "opening hours, prices, free spaces, rules - and reserve a space for you. "
    "How can I help?"
)
OFF_TOPIC = (
    "I can only help with questions about the CityPark Central car park and with reserving "
    "a parking space."
)
TECHNICAL_ERROR = "Sorry, something went wrong on our side. Please try again in a moment."

CONFIRM_PROMPT = "Please answer yes to submit the reservation or no to cancel it."
# cancelling or changing a reservation that is already submitted is not something the bot does
_EXISTING_RESERVATION = re.compile(
    r"\b(?:cancel|change|modify|move|reschedule)\b.{0,30}\b(?:reservation|booking)\b",
    re.IGNORECASE,
)
EXISTING_RESERVATION_REPLY = (
    "I can't cancel or change a submitted reservation in this chat - please contact customer "
    "support. I can tell you about the cancellation policy or make a new reservation."
)

ESCALATED = "It has been sent to the administrator, you can ask me for the status later."
ESCALATION_DELAYED = (
    "The administrator is not reachable at the moment. "
    "Ask me for the status later and I will send it again."
)
NO_ADMINISTRATOR = "The administrator will review it shortly."
STATUS_HELP = (
    "I need the reservation number and the car number, "
    f"e.g. reservation 12, car {EXAMPLE_CAR_NUMBER}."
)
STATUS_NOT_FOUND = (
    "I could not find a reservation with that number and car number. "
    f"Please send just the two, e.g. reservation 12, car {EXAMPLE_CAR_NUMBER}."
)
ADMIN_UNREACHABLE = "(could not check with the administrator, this may be outdated)"

_RESERVATION_NUMBER = re.compile(
    r"(?:\bno\.?|[#№]|\b(?:reservation|booking|number)(?:\s+(?:number|no\.?|id))?(?:\s+is)?)"
    r"\s*[:#№]?\s*(\d{1,9})\b"
    # not a time, a date or a count
    r"(?!\s*(?::\d|[./-]\d|(?:spaces?|days?|hours?|"
    r"jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b))",
    re.I,
)
_PLATE_CANDIDATE = re.compile(
    r"\b[A-ZА-ЯІЇЄҐ]{2}[ -]?\d{4}[ -]?[A-ZА-ЯІЇЄҐ]{2}\b|\b[A-ZА-ЯІЇЄҐ0-9]{4,10}\b"
)

_FIELD_LABELS = {
    "first_name": "first name",
    "last_name": "last name",
    "car_number": "car licence plate number",
    "start_at": "start date and time",
    "end_at": "end date and time",
}


@dataclass
class Dependencies:
    assistant: Assistant
    knowledge_base: KnowledgeBase
    repository: ParkingRepository
    redactor: PiiRedactor
    clock: Callable[[], datetime]
    top_k: int = 4
    max_reservation_days: int = 30
    # admin agent, None when PARKING_ADMIN_CHANNEL=off
    admin_agent: AdminAgent | None = None
    # writes confirmed reservations to the file, None when PARKING_RECORDS_CHANNEL=off
    recorder: ReservationRecorder | None = None


def _last_user_message(state: ChatState) -> str:
    return str(state["messages"][-1].text)


def _history(state: ChatState) -> list[AnyMessage]:
    return list(state["messages"][:-1])


def _draft(state: ChatState) -> ReservationDraft:
    return ReservationDraft.model_validate(state.get("draft") or {})


def describe_status(reservation: Reservation) -> str:
    head = (
        f"Reservation no. {reservation.id} (car {reservation.car_number}, "
        f"{format_period(reservation.start_at, reservation.end_at)})"
    )
    comment = reservation.admin_comment
    if reservation.status == "confirmed":
        note = f" Note from the administrator: {comment}" if comment else ""
        return f"{head} is confirmed. Your space is {reservation.space_label}.{note}"
    if reservation.status == "rejected":
        reason = f" Reason: {comment}" if comment else ""
        return f"{head} was declined by the administrator.{reason}"
    if reservation.status == "cancelled":
        return f"{head} is cancelled."
    return f"{head} is still waiting for the administrator's decision."


def _own_values(reservation: Reservation) -> list[str]:
    return [reservation.first_name, reservation.last_name, reservation.car_number]


def find_reservation_in_message(message: str, repository: ParkingRepository) -> Reservation | None:
    """Look a reservation up by number, but only if the car number matches too.

    The number alone is easy to guess, so it is not enough to see someone's booking.
    """
    number = _RESERVATION_NUMBER.search(message)
    if not number:
        return None
    reservation = repository.get_reservation(int(number.group(1)))
    if reservation is None:
        return None
    plates = set()
    for candidate in _PLATE_CANDIDATE.findall(message.upper()):
        try:
            plates.add(normalise_car_number(candidate))
        except FieldError:
            continue
    # one plate only, a list of guesses does not count
    if plates == {reservation.car_number}:
        return reservation
    return None


def _resume_note(state: ChatState) -> str:
    draft = _draft(state)
    if state.get("stage", "idle") == "collecting" and (pending := next_question(draft)):
        return f"\n\nBack to your reservation: {pending}"
    if state.get("stage") == "confirming":
        return "\n\nYour reservation is still waiting for your confirmation (yes / no)."
    return ""


def make_chat_nodes(deps: Dependencies) -> dict[str, Callable[[ChatState], dict[str, Any]]]:
    def input_guard(state: ChatState) -> dict[str, Any]:
        verdict = check_input(_last_user_message(state))
        update: dict[str, Any] = {
            "blocked": not verdict.allowed,
            "guard_category": verdict.category,
            "intent": "blocked" if not verdict.allowed else "",
            "answer": "",
            "allow": [],
            "retrieved": [],
            "redactions": [],
            "reservation_id": None,
            "status_ids": [],
            "escalation": None,
            "decided": [],
            "admin_reachable": True,
            "to_record": [],
            "recorded": [],
            "not_recorded": [],
        }
        if not verdict.allowed:
            logger.info("Input blocked: %s", verdict.category)
            update["answer"] = REFUSAL_MESSAGE
        return update

    def router(state: ChatState) -> dict[str, Any]:
        active = state.get("stage", "idle") != "idle"
        intent = deps.assistant.classify(
            _last_user_message(state), _history(state), reservation_active=active
        )
        # mid-reservation: only a real question leaves the reservation branch
        if active and intent not in ("info", "status"):
            intent = "reservation"
        return {"intent": intent}

    def info(state: ChatState) -> dict[str, Any]:
        question = _last_user_message(state)
        chunks = deps.knowledge_base.search(question, k=deps.top_k)
        answer = deps.assistant.answer(question, chunks, _history(state), now=deps.clock())
        draft = _draft(state)
        return {
            "answer": answer + _resume_note(state),
            "retrieved": [chunk.chunk_id for chunk in chunks],
            "allow": [*draft.own_values(), *state.get("own_values", [])],
        }

    def reservation(state: ChatState) -> dict[str, Any]:
        message = _last_user_message(state)
        stage = state.get("stage", "idle")
        draft = _draft(state)
        now = deps.clock()

        def reply(text: str, new_stage: str, new_draft: ReservationDraft, **extra: Any):
            return {
                "answer": text,
                "stage": new_stage,
                "draft": new_draft.model_dump(mode="json"),
                # don't mask the user's own data or the sample plate from the hint
                "allow": [
                    *draft.own_values(),
                    *new_draft.own_values(),
                    *state.get("own_values", []),
                    EXAMPLE_CAR_NUMBER,
                ],
                **extra,
            }

        if stage == "idle" and _EXISTING_RESERVATION.search(message):
            return reply(EXISTING_RESERVATION_REPLY, "idle", draft)

        if stage != "idle" and (
            is_cancel(message) or (stage == "confirming" and is_negative(message))
        ):
            return reply("The reservation has been cancelled.", "idle", ReservationDraft())

        if stage == "confirming" and is_affirmative(message):
            try:
                # the summary may have been sitting there for a while
                validate_period(
                    draft.start_at,
                    draft.end_at,
                    now=now,
                    hours_for=deps.repository.get_hours_for,
                    max_days=deps.max_reservation_days,
                )
            except FieldError as error:
                kept = draft.model_copy(update={"start_at": None, "end_at": None})
                return reply(f"{error} {next_question(kept)}", "collecting", kept)
            try:
                created = deps.repository.create_reservation(
                    first_name=draft.first_name,
                    last_name=draft.last_name,
                    car_number=draft.car_number,
                    start_at=draft.start_at,
                    end_at=draft.end_at,
                    space_type=draft.space_type,
                    created_at=now,
                )
            except NoSpaceAvailableError:
                kept = draft.model_copy(update={"start_at": None, "end_at": None})
                return reply(
                    f"Sorry, there is no free {draft.space_type} space left for that period. "
                    "Please give another start date and time.",
                    "collecting",
                    kept,
                )
            except DuplicateReservationError:
                kept = draft.model_copy(update={"start_at": None, "end_at": None})
                return reply(
                    f"Car {draft.car_number} already has a reservation that overlaps this "
                    "period. Please give another start date and time.",
                    "collecting",
                    kept,
                )
            except sqlite3.Error:
                logger.exception("Could not store the reservation")
                return reply(TECHNICAL_ERROR, "confirming", draft)
            return reply(
                f"Thank you, {created.first_name}! Your reservation request no. {created.id} "
                f"for car {created.car_number}, {format_period(created.start_at, created.end_at)}"
                f", has been registered with the status 'pending'."
                + ("" if deps.admin_agent else f" {NO_ADMINISTRATOR}"),
                "idle",
                ReservationDraft(),
                reservation_id=created.id,
                own_values=[*state.get("own_values", []), *draft.own_values()],
                submitted=[*state.get("submitted", []), created.id],
            )

        missing = draft.missing()
        pending = _FIELD_LABELS[missing[0]] if missing and stage == "collecting" else None
        extraction = deps.assistant.extract_reservation(message, draft, now=now, pending=pending)
        updated, errors = apply_extraction(
            draft,
            extraction,
            now=now,
            hours_for=deps.repository.get_hours_for,
            max_days=deps.max_reservation_days,
        )

        if updated.complete:
            free = deps.repository.count_available(updated.start_at, updated.end_at)
            if free.get(updated.space_type, 0) == 0:
                errors.append(
                    f"There is no free {updated.space_type} space for that period. "
                    "Please choose another one."
                )
                updated = updated.model_copy(update={"start_at": None, "end_at": None})

        if stage == "confirming" and not errors and updated == draft:
            # neither a clear yes/no nor a correction
            return reply(CONFIRM_PROMPT, "confirming", draft)

        parts = list(errors)
        if updated.complete:
            parts.append(summarise(updated))
            return reply("\n".join(parts), "confirming", updated)

        if stage == "idle" and not errors:
            parts.append("Sure, I can reserve a space for you.")
        parts.append(next_question(updated))
        return reply(" ".join(parts), "collecting", updated)

    def status(state: ChatState) -> dict[str, Any]:
        """Work out which reservations the user asks about."""
        message = _last_user_message(state)
        ids = list(state.get("submitted", []))
        looked_up = find_reservation_in_message(message, deps.repository)
        number = _RESERVATION_NUMBER.search(message)
        if looked_up is not None:
            ids = [looked_up.id]
        elif number and int(number.group(1)) in ids:
            # one of this chat's own reservations, no plate needed
            ids = [int(number.group(1))]
        elif number or not ids:
            return {
                "answer": (STATUS_NOT_FOUND if number else STATUS_HELP) + _resume_note(state),
                # the hint shows a sample plate
                "allow": [EXAMPLE_CAR_NUMBER, *_draft(state).own_values()],
            }
        # the answer is written by respond, after the administrator was asked for news
        return {"status_ids": ids}

    def smalltalk(state: ChatState) -> dict[str, Any]:
        return {"answer": GREETING}

    def off_topic(state: ChatState) -> dict[str, Any]:
        return {"answer": OFF_TOPIC}

    return {
        "input_guard": input_guard,
        "router": router,
        "info": info,
        "reservation": reservation,
        "status": status,
        "smalltalk": smalltalk,
        "off_topic": off_topic,
    }


def make_pipeline_nodes(
    admin_agent: AdminAgent | None,
    recorder: ReservationRecorder | None,
    repository: ParkingRepository,
) -> dict[str, Callable[[ChatState], dict[str, Any]]]:
    """The two steps after the conversation: the administrator, then the file."""

    def _unrecorded(reservation_ids: list[int]) -> list[int]:
        if recorder is None:
            return []
        found = []
        for reservation_id in reservation_ids:
            reservation = repository.get_reservation(reservation_id)
            if reservation and reservation.status == "confirmed" and not reservation.recorded_at:
                found.append(reservation_id)
        return found

    def _is_recorded(reservation_id: int) -> bool:
        reservation = repository.get_reservation(reservation_id)
        return bool(reservation and reservation.recorded_at)

    def sync_approvals(state: ChatState) -> dict[str, Any]:
        """The same step without a customer: every reservation that waits."""
        if admin_agent is None:
            return {}
        outcomes = [asdict(outcome) for outcome in admin_agent.sync_all()]
        # also the ones a previous run could not write
        waiting = [r.id for r in repository.list_unrecorded()] if recorder else []
        return {"outcomes": outcomes, "to_record": waiting}

    def administrator_approval(state: ChatState) -> dict[str, Any]:
        if admin_agent is None:
            return {}
        awaiting = list(state.get("awaiting", []))
        if new_id := state.get("reservation_id"):
            # stored in this turn, hand it over
            try:
                admin_agent.submit(repository.get_reservation(new_id))
                escalation = "sent"
            except ChannelError as error:
                # the reservation is stored, a later turn sends it again
                logger.warning("Reservation %s not escalated: %s", new_id, error)
                escalation = "delayed"
            except Exception:
                # it is already stored, the user must still get the number
                logger.exception("Reservation %s not escalated", new_id)
                escalation = "delayed"
            return {"escalation": escalation, "awaiting": [*awaiting, new_id]}

        decided, reachable = [], True
        # the ones asked about first, then everything else this chat waits for
        for reservation_id in dict.fromkeys([*state.get("status_ids", []), *awaiting]):
            try:
                outcome = admin_agent.sync(reservation_id)
            except ChannelError as error:
                logger.warning("Reservation %s not synced: %s", reservation_id, error)
                reachable = False
                continue
            except Exception:
                # one bad answer must not cost the customer the whole turn
                logger.exception("Reservation %s not synced", reservation_id)
                reachable = False
                continue
            if outcome and outcome.status not in ("pending", "not_sent"):
                decided.append(reservation_id)
        return {
            "decided": decided,
            "admin_reachable": reachable,
            "to_record": _unrecorded(decided),
        }

    def data_recording(state: ChatState) -> dict[str, Any]:
        if recorder is None:
            return {}
        waiting = list(state.get("to_record", []))
        try:
            results = recorder.record_all(waiting)
        except Exception:
            # the approval is stored and the customer must hear about it; the write is
            # repeated on the next status question or sync
            logger.exception("Could not write reservations %s", waiting)
            # some of them may have been written before it broke
            results = {rid: _is_recorded(rid) for rid in waiting}
        return {
            "recorded": [rid for rid, written in results.items() if written],
            "not_recorded": [rid for rid, written in results.items() if not written],
        }

    return {
        "administrator_approval": administrator_approval,
        "sync_approvals": sync_approvals,
        "data_recording": data_recording,
    }


def make_respond(deps: Dependencies) -> Callable[[ChatState], dict[str, Any]]:
    """Last node of a chat turn: adds the news from the administrator, masks, stores."""

    def news(reservation_ids: list[int]) -> str:
        lines = [describe_status(deps.repository.get_reservation(rid)) for rid in reservation_ids]
        return "\n\nUpdate: " + "\n".join(lines) if lines else ""

    def respond(state: ChatState) -> dict[str, Any]:
        answer = state.get("answer", "")
        allow = list(state.get("allow", []))
        if state.get("blocked"):
            pass
        elif ids := state.get("status_ids"):
            lines, waiting = [], False
            allow += state.get("own_values", [])
            for reservation_id in ids:
                reservation = deps.repository.get_reservation(reservation_id)
                lines.append(describe_status(reservation))
                allow += _own_values(reservation)
                waiting = waiting or reservation.status == "pending"
            if waiting and not state.get("admin_reachable", True):
                # a final answer cannot be outdated, only a pending one
                lines.append(ADMIN_UNREACHABLE)
            others = [rid for rid in state.get("decided", []) if rid not in ids]
            answer = "\n".join(lines) + news(others) + _resume_note(state)
        elif escalation := state.get("escalation"):
            answer = f"{answer} {ESCALATED if escalation == 'sent' else ESCALATION_DELAYED}"
        elif decided := state.get("decided"):
            answer += news(decided)
            allow += state.get("own_values", [])

        result = deps.redactor.redact(answer, allow=allow)
        if result.redacted:
            logger.warning("Output redacted: %s", ", ".join(result.entities))
        update: dict[str, Any] = {"answer": result.text, "redactions": result.entities}
        if state.get("blocked"):
            # keep the blocked text out of the history, later turns would send it to the model
            update["messages"] = [RemoveMessage(id=state["messages"][-1].id)]
        else:
            update["messages"] = [AIMessage(result.text)]
        if decided := state.get("decided"):
            # dropped only now, together with the reply that tells the customer
            update["awaiting"] = [rid for rid in state.get("awaiting", []) if rid not in decided]
        return update

    return respond
