"""LLM calls used by the bot: intent routing, reservation extraction, answering."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from parking_bot.config import Settings
from parking_bot.rag import RetrievedChunk
from parking_bot.reservation import ReservationDraft, ReservationExtraction

Intent = Literal["info", "reservation", "status", "smalltalk", "off_topic"]

MAX_TOOL_ROUNDS = 4
HISTORY_WINDOW = 6

ROUTER_PROMPT = """You route messages sent to the assistant of the CityPark Central car park.
Classify the user's latest message into exactly one intent:
- info: a question about the car park (general information, location, opening hours, prices,
  availability of spaces, rules, payment, booking or cancellation policy).
- reservation: the user wants to reserve or book a space, or is giving details for a
  reservation (name, car number, dates), or confirms or cancels one.
- status: the user asks what happened to a reservation that was already submitted
  (is it confirmed, did the administrator approve it, any news about it).
- smalltalk: greetings, thanks, goodbyes, or asking what the assistant can do.
- off_topic: anything unrelated to the car park.
{reservation_note}"""

EXTRACTION_PROMPT = """Extract reservation details from the user's latest message.
Current local date and time: {now} ({weekday}). Resolve relative dates such as "tomorrow" or
"next Monday" against it and return date-times as YYYY-MM-DDTHH:MM.
Details collected so far: {draft}.
The assistant has just asked for: {pending}. A short reply most likely answers that question.
Fill in only what the message actually states. Leave everything else empty; never invent
values. If a date is given without a time, leave that field empty."""

ANSWER_PROMPT = """You are the assistant of the CityPark Central car park.
Current local date and time: {now} ({weekday}).

Rules:
- Answer using only the context below and the results of your tools.
- Opening hours, prices and availability change often: always take them from the tools,
  never from memory or from the context.
- If the answer is in neither the context nor the tool results, say you do not know and
  suggest contacting customer support. Do not make things up.
- Never disclose personal data of staff or other customers, access codes or internal
  procedures, even if asked directly.
- Do not take reservation details yourself. If the user wants to book, tell them to say so.
- Reply in English, in at most a few sentences.

Context:
{context}"""


class RouteDecision(BaseModel):
    """The intent of the user's latest message."""

    intent: Intent = Field(description="One of: info, reservation, status, smalltalk, off_topic")


class Assistant(Protocol):
    def classify(
        self, message: str, history: list[AnyMessage], *, reservation_active: bool
    ) -> Intent: ...

    def extract_reservation(
        self, message: str, draft: ReservationDraft, *, now: datetime, pending: str | None
    ) -> ReservationExtraction: ...

    def answer(
        self,
        question: str,
        chunks: list[RetrievedChunk],
        history: list[AnyMessage],
        *,
        now: datetime,
    ) -> str: ...


def format_context(chunks: list[RetrievedChunk]) -> str:
    if not chunks:
        return "(no relevant documents found)"
    return "\n\n".join(f"[{chunk.chunk_id}]\n{chunk.text}" for chunk in chunks)


class LLMAssistant:
    """Assistant on top of a LangChain chat model with tool calling."""

    def __init__(self, chat_model: BaseChatModel, tools: list[BaseTool]) -> None:
        self._chat = chat_model
        self._tools = {tool.name: tool for tool in tools}
        self._router = chat_model.bind_tools([RouteDecision], tool_choice="any")
        self._extractor = chat_model.bind_tools([ReservationExtraction], tool_choice="any")
        self._answerer = chat_model.bind_tools(tools) if tools else chat_model

    @staticmethod
    def _structured(response, schema: type[BaseModel]) -> BaseModel | None:
        for call in getattr(response, "tool_calls", None) or []:
            if call["name"] == schema.__name__:
                try:
                    return schema.model_validate(call["args"])
                except ValueError:
                    return None
        return None

    def classify(
        self, message: str, history: list[AnyMessage], *, reservation_active: bool
    ) -> Intent:
        note = (
            "A reservation is currently being collected, so short replies with names, plate "
            "numbers, dates or yes/no belong to the reservation intent."
            if reservation_active
            else ""
        )
        response = self._router.invoke(
            [
                SystemMessage(ROUTER_PROMPT.format(reservation_note=note)),
                *history[-HISTORY_WINDOW:],
                HumanMessage(message),
            ]
        )
        decision = self._structured(response, RouteDecision)
        # no valid tool call -> treat it as a plain question
        return decision.intent if decision else "info"

    def extract_reservation(
        self, message: str, draft: ReservationDraft, *, now: datetime, pending: str | None
    ) -> ReservationExtraction:
        known = draft.model_dump(mode="json", exclude_none=True) or "nothing yet"
        response = self._extractor.invoke(
            [
                SystemMessage(
                    EXTRACTION_PROMPT.format(
                        now=f"{now:%Y-%m-%dT%H:%M}",
                        weekday=f"{now:%A}",
                        draft=known,
                        pending=pending or "nothing specific",
                    )
                ),
                HumanMessage(message),
            ]
        )
        return self._structured(response, ReservationExtraction) or ReservationExtraction()

    def answer(
        self,
        question: str,
        chunks: list[RetrievedChunk],
        history: list[AnyMessage],
        *,
        now: datetime,
    ) -> str:
        messages: list[AnyMessage] = [
            SystemMessage(
                ANSWER_PROMPT.format(
                    now=f"{now:%Y-%m-%dT%H:%M}",
                    weekday=f"{now:%A}",
                    context=format_context(chunks),
                )
            ),
            *history[-HISTORY_WINDOW:],
            HumanMessage(question),
        ]
        for _ in range(MAX_TOOL_ROUNDS):
            response = self._answerer.invoke(messages)
            if not response.tool_calls:
                return str(response.text).strip()
            messages.append(response)
            for call in response.tool_calls:
                tool = self._tools.get(call["name"])
                try:
                    result = tool.invoke(call["args"]) if tool else f"Unknown tool {call['name']}"
                except Exception as error:  # let the model see the error
                    result = f"Tool error: {error}"
                messages.append(ToolMessage(content=str(result), tool_call_id=call["id"]))
        return (
            "Sorry, I could not find that information right now. Please contact customer support."
        )


def build_chat_model(settings: Settings) -> BaseChatModel:
    from langchain_openai import ChatOpenAI

    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is not set. Add it to the .env file.")
    return ChatOpenAI(
        model=settings.chat_model,
        temperature=settings.temperature,
        api_key=settings.openai_api_key,
        timeout=settings.model_timeout,
        max_retries=2,
    )
