"""Admin agent: sends reservations for approval and applies the answer."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel, Field

from parking_bot.approval.application.ports import AdminChannel, ChannelError, RequestGoneError
from parking_bot.approval.domain import ApprovalRequest
from parking_bot.approval.domain.request import MAX_COMMENT
from parking_bot.db import ParkingRepository, Reservation

logger = logging.getLogger(__name__)

REQUEST_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "You are the assistant of the CityPark Central car park and you write to its "
            "administrator. Write a short request (three sentences at most) asking to approve "
            "or refuse the reservation below. State the customer, the car, the space and the "
            "period exactly as given, and mention how busy the car park is in that period. "
            "Plain text, no greeting, no signature.",
        ),
        (
            "human",
            "Reservation no. {reservation_id}\n"
            "Customer: {customer}\n"
            "Car: {car_number}\n"
            "Space: {space}\n"
            "Period: {period}\n"
            "Free spaces of this type in that period: {free} of {total}",
        ),
    ]
)

VERDICT_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "The administrator of a car park answered a request to approve a reservation. "
            "Decide what the answer means:\n"
            "- approved: the administrator agrees, in any wording (yes, ok, confirm, sure, go "
            "ahead, no problem, let them park), also when instructions or conditions for the "
            "customer are added.\n"
            "- refused: the administrator declines, in any wording (no, refuse, not possible, "
            "we are full).\n"
            "- unclear: the answer only asks a question, is about something else, or says "
            "both yes and no. Do not guess in that case.\n"
            "In reason put, in one short English sentence the customer can read, the "
            "explanation or the instructions the administrator gave; leave it empty if there "
            "are none. "
            "Leave out names and phone numbers of staff and anything internal.",
        ),
        ("human", "{reply}"),
    ]
)

CLARIFICATION = "Not clear if this is approved or refused, please answer yes or no."


class AdminVerdict(BaseModel):
    """What the administrator decided."""

    decision: Literal["approved", "refused", "unclear"]
    reason: str = Field(default="", description="Reason for the customer, empty if none given")


@dataclass(frozen=True)
class ApprovalOutcome:
    reservation_id: int
    # not_sent: the request has not reached the administrator yet
    status: Literal["not_sent", "pending", "confirmed", "rejected", "cancelled"]
    comment: str = ""
    # True when this call moved the reservation out of pending
    changed: bool = False


class AdminAgent:
    def __init__(
        self,
        chat_model: BaseChatModel,
        channel: AdminChannel,
        repository: ParkingRepository,
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._channel = channel
        self._repository = repository
        self._clock = clock
        self._writer = REQUEST_PROMPT | chat_model | StrOutputParser()
        self._reader = VERDICT_PROMPT | chat_model.bind_tools([AdminVerdict], tool_choice="any")

    def _facts(self, reservation: Reservation) -> dict[str, str]:
        space_type = self._repository.space_type_of(reservation.space_label)
        free = self._repository.count_available(reservation.start_at, reservation.end_at)
        total = self._repository.count_spaces()
        return {
            "reservation_id": str(reservation.id),
            "customer": f"{reservation.first_name} {reservation.last_name}",
            "car_number": reservation.car_number,
            "space": f"{reservation.space_label} ({space_type})",
            "period": f"{reservation.start_at:%Y-%m-%d %H:%M} - "
            f"{reservation.end_at:%Y-%m-%d %H:%M}",
            "free": str(free.get(space_type, 0)),
            "total": str(total.get(space_type, 0)),
            # tells this booking from an older one that had the same number
            "booked_at": reservation.created_at,
        }

    def compose_request(
        self, reservation: Reservation, *, plain: bool = False
    ) -> tuple[str, dict[str, str]]:
        """Returns (message, facts)."""
        facts = self._facts(reservation)
        message = ""
        if not plain:
            try:
                message = self._writer.invoke(facts).strip()
            except Exception:
                # the request must go out even if the model is down
                logger.exception("Could not write the request text, using the plain one")
        if not message:
            message = (
                f"Please approve or refuse reservation no. {facts['reservation_id']}: "
                f"{facts['customer']}, car {facts['car_number']}, space {facts['space']}, "
                f"{facts['period']}."
            )
        return message, facts

    def interpret_reply(self, reply: str) -> AdminVerdict:
        response = self._reader.invoke({"reply": reply})
        for call in response.tool_calls:
            if call["name"] == AdminVerdict.__name__:
                try:
                    return AdminVerdict.model_validate(call["args"])
                except ValueError:
                    break
        return AdminVerdict(decision="unclear")

    def _send(self, reservation: Reservation, *, plain: bool) -> ApprovalRequest:
        message, facts = self.compose_request(reservation, plain=plain)
        request = self._channel.send(reservation.id, message, facts)
        self._repository.set_approval_request(reservation.id, request.id)
        logger.info("Reservation %s sent as request %s", reservation.id, request.id)
        return request

    def submit(self, reservation: Reservation) -> int:
        """Send the reservation to the administrator. Raises ChannelError."""
        return self._send(reservation, plain=False).id

    def _apply(
        self,
        reservation: Reservation,
        *,
        approved: bool,
        comment: str,
        decided_at: datetime | None = None,
    ) -> ApprovalOutcome:
        # the administrator's time when we have it, not the moment we noticed
        changed = self._repository.decide(
            reservation.id,
            approved=approved,
            comment=comment,
            decided_at=decided_at or self._clock(),
        )
        return ApprovalOutcome(
            reservation.id, "confirmed" if approved else "rejected", comment, changed
        )

    def sync(self, reservation_id: int) -> ApprovalOutcome | None:
        """Bring one reservation up to date with the administrator's answer.

        Returns None for an unknown reservation. Raises ChannelError when the
        admin service cannot be reached.
        """
        reservation = self._repository.get_reservation(reservation_id)
        if reservation is None:
            return None
        if reservation.status != "pending":
            return ApprovalOutcome(
                reservation.id, reservation.status, reservation.admin_comment or ""
            )
        if reservation.approval_request_id is None:
            # sending failed earlier; no model call on retries, they can be frequent.
            # The service may already hold the request, even with a decision.
            request = self._send(reservation, plain=True)
        else:
            try:
                request = self._channel.fetch(reservation.approval_request_id)
                if request.reservation_id != reservation.id:
                    # admin.db was recreated, this number now belongs to someone else
                    raise RequestGoneError(f"request {request.id} is for another reservation")
            except RequestGoneError:
                logger.warning("Request for reservation %s is gone, sending again", reservation.id)
                request = self._send(reservation, plain=True)
        if request.final:
            return self._apply(
                reservation,
                approved=request.status == "approved",
                comment=request.comment or "",
                decided_at=request.decided_at,
            )
        if request.status == "replied" and request.admin_reply:
            try:
                verdict = self.interpret_reply(request.admin_reply)
            except Exception as error:
                # model is down, the reply stays where it is and is read next time
                logger.warning("Could not read the reply to request %s: %s", request.id, error)
                return ApprovalOutcome(reservation.id, "pending")
            if verdict.decision == "unclear":
                self._channel.ask_clarification(request.id, CLARIFICATION, request.admin_reply)
                return ApprovalOutcome(reservation.id, "pending")
            reason = verdict.reason[:MAX_COMMENT]
            resolved = self._channel.resolve(request.id, verdict.decision, reason)
            return self._apply(
                reservation,
                approved=verdict.decision == "approved",
                comment=reason,
                decided_at=resolved.decided_at,
            )
        return ApprovalOutcome(reservation.id, "pending")

    def sync_all(self) -> list[ApprovalOutcome]:
        """Sync all pending reservations."""
        outcomes = []
        for reservation in self._repository.list_pending():
            try:
                outcome = self.sync(reservation.id)
            except ChannelError as error:
                logger.warning("Reservation %s not synced: %s", reservation.id, error)
                outcome = ApprovalOutcome(
                    reservation.id,
                    "pending" if reservation.approval_request_id else "not_sent",
                )
            if outcome:
                outcomes.append(outcome)
        return outcomes
