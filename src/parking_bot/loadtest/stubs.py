"""Stand-ins for the language model.

With them the load test measures the system itself (graph, databases, HTTP between the
services) and costs nothing.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from parking_bot.assistant import Intent
from parking_bot.rag import RetrievedChunk
from parking_bot.reservation import ReservationDraft, ReservationExtraction

_BOOKING = re.compile(
    r"for (?P<first>\w+) (?P<last>\w+), car (?P<car>[\w ]+?), "
    r"on (?P<day>\d{4}-\d{2}-\d{2}) from (?P<start>\d{2}:\d{2}) until (?P<end>\d{2}:\d{2})"
)


class KeywordAssistant:
    """Routes by keywords and reads the booking sentence the load test sends."""

    def classify(
        self, message: str, history: list[AnyMessage], *, reservation_active: bool
    ) -> Intent:
        text = message.lower()
        if "status" in text:
            return "status"
        if reservation_active or "book" in text or "reserve" in text:
            return "reservation"
        if text.strip(" !.") in ("hi", "hello"):
            return "smalltalk"
        return "info"

    def extract_reservation(
        self, message: str, draft: ReservationDraft, *, now: datetime, pending: str | None
    ) -> ReservationExtraction:
        found = _BOOKING.search(message)
        if not found:
            return ReservationExtraction()
        day = found["day"]
        return ReservationExtraction(
            first_name=found["first"],
            last_name=found["last"],
            car_number=found["car"],
            start_at=f"{day}T{found['start']}",
            end_at=f"{day}T{found['end']}",
        )

    def answer(
        self,
        question: str,
        chunks: list[RetrievedChunk],
        history: list[AnyMessage],
        *,
        now: datetime,
    ) -> str:
        return chunks[0].text[:200] if chunks else "I do not have that information."


class CannedChatModel(BaseChatModel):
    """Chat model that always gives the same short text (the request to the administrator)."""

    text: str = "Please approve or refuse this reservation."

    @property
    def _llm_type(self) -> str:
        return "canned"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(self.text))])

    def bind_tools(self, tools, **kwargs: Any):
        return self
