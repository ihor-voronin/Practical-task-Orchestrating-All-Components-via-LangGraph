"""Wires the components together and exposes ChatBot.ask()."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime

from langchain_core.messages import HumanMessage
from langgraph.graph.state import CompiledStateGraph

from parking_bot.approval import AdminAgent
from parking_bot.approval.infrastructure import RestAdminChannel
from parking_bot.assistant import LLMAssistant, build_chat_model
from parking_bot.config import Settings
from parking_bot.db import ParkingRepository, connect, init_db
from parking_bot.graph import Dependencies, build_graph, build_sync_graph
from parking_bot.graph.nodes import TECHNICAL_ERROR
from parking_bot.guardrails import PiiRedactor
from parking_bot.rag import KnowledgeBase, build_embeddings, build_knowledge_base, ingest
from parking_bot.records import ReservationRecorder
from parking_bot.records.mcp_client import McpRecordsClient
from parking_bot.tools import build_sql_tools

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChatTurn:
    answer: str
    intent: str
    blocked: bool
    retrieved: list[str] = field(default_factory=list)
    redactions: list[str] = field(default_factory=list)
    reservation_id: int | None = None
    latency_s: float = 0.0
    error: bool = False
    # top-level nodes of the graph the turn went through
    nodes: list[str] = field(default_factory=list)


class ChatBot:
    """Thin wrapper over the compiled graph."""

    def __init__(self, graph: CompiledStateGraph) -> None:
        self._graph = graph

    @property
    def graph(self) -> CompiledStateGraph:
        return self._graph

    def ask(self, message: str, thread_id: str = "default") -> ChatTurn:
        started = time.perf_counter()
        config = {"configurable": {"thread_id": thread_id}}
        try:
            steps = self._graph.stream(
                {"messages": [HumanMessage(message)]}, config=config, stream_mode="updates"
            )
            nodes = [name for step in steps for name in step]
            state = self._graph.get_state(config).values
        except Exception:
            # model timeout, rate limit, vector store down... the chat must survive it
            logger.exception("Turn failed")
            return ChatTurn(
                answer=TECHNICAL_ERROR,
                intent="error",
                blocked=False,
                error=True,
                latency_s=time.perf_counter() - started,
            )
        return ChatTurn(
            answer=state["answer"],
            intent=state.get("intent") or "",
            blocked=bool(state.get("blocked")),
            retrieved=list(state.get("retrieved") or []),
            redactions=list(state.get("redactions") or []),
            reservation_id=state.get("reservation_id"),
            latency_s=time.perf_counter() - started,
            nodes=nodes,
        )


def make_clock(settings: Settings):
    def clock() -> datetime:
        return datetime.now(settings.tz).replace(tzinfo=None, second=0, microsecond=0)

    return clock


def build_admin_agent(settings: Settings, chat_model, repository, clock) -> AdminAgent | None:
    if settings.admin_channel == "off":
        return None
    if not settings.admin_api_key:
        raise RuntimeError(
            "PARKING_ADMIN_API_KEY is not set. Add it to the .env file "
            "or set PARKING_ADMIN_CHANNEL=off to run without the administrator."
        )
    channel = RestAdminChannel(settings.admin_api_url, settings.admin_api_key)
    return AdminAgent(chat_model, channel, repository, clock)


def build_recorder(settings: Settings, repository, clock) -> ReservationRecorder | None:
    # nothing gets confirmed without the administrator, so there is nothing to write
    if settings.records_channel == "off" or settings.admin_channel == "off":
        return None
    if not settings.records_api_key:
        raise RuntimeError(
            "PARKING_RECORDS_API_KEY is not set. Add it to the .env file "
            "or set PARKING_RECORDS_CHANNEL=off to keep reservations in the database only."
        )
    if settings.records_api_key == settings.admin_api_key:
        raise RuntimeError(
            "PARKING_RECORDS_API_KEY must differ from PARKING_ADMIN_API_KEY: "
            "the administrator's key should not open the reservations file."
        )
    client = McpRecordsClient(settings.records_mcp_url, settings.records_api_key)
    return ReservationRecorder(repository, client, clock)


def build_dependencies(
    settings: Settings, *, knowledge_base: KnowledgeBase | None = None
) -> Dependencies:
    """Build the real dependencies from settings.

    Pass knowledge_base to reuse an already indexed one.
    """
    connection = connect(settings.sqlite_path)
    init_db(connection)
    repository = ParkingRepository(connection)
    try:
        return _dependencies(settings, repository, knowledge_base)
    except BaseException:
        # nobody else holds the connection yet
        connection.close()
        raise


def _dependencies(
    settings: Settings, repository: ParkingRepository, knowledge_base: KnowledgeBase | None
) -> Dependencies:
    clock = make_clock(settings)

    if knowledge_base is None:
        knowledge_base = build_knowledge_base(settings, build_embeddings(settings))
        if settings.vector_backend == "memory":
            # memory store is empty on start, index right away
            ingest(settings, knowledge_base)
        elif knowledge_base.is_empty():
            raise RuntimeError(
                f"The '{settings.milvus_collection}' collection is empty. "
                "Run 'parking-bot ingest' first."
            )

    chat_model = build_chat_model(settings)
    return Dependencies(
        assistant=LLMAssistant(chat_model, build_sql_tools(repository, clock)),
        admin_agent=build_admin_agent(settings, chat_model, repository, clock),
        recorder=build_recorder(settings, repository, clock),
        knowledge_base=knowledge_base,
        repository=repository,
        redactor=PiiRedactor.from_public_docs(settings.public_docs_dir),
        clock=clock,
        top_k=settings.top_k,
        max_reservation_days=settings.max_reservation_days,
    )


def build_sync(settings: Settings) -> tuple[CompiledStateGraph, ParkingRepository]:
    """The graph of the scheduled run and the repository it works on.

    Needs neither the vector store nor the documents.
    """
    connection = connect(settings.sqlite_path)
    init_db(connection)
    repository = ParkingRepository(connection)
    clock = make_clock(settings)
    graph = build_sync_graph(
        build_admin_agent(settings, build_chat_model(settings), repository, clock),
        build_recorder(settings, repository, clock),
        repository,
    )
    return graph, repository


def build_chatbot(settings: Settings) -> ChatBot:
    return ChatBot(build_graph(build_dependencies(settings)))
