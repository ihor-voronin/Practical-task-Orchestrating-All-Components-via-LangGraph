"""The graphs.

The main one runs a chat turn through the whole pipeline:

    user_interaction -> administrator_approval -> data_recording -> respond

user_interaction is a graph of its own (guard, router and the branches). The sync graph
is the middle of the pipeline without a user, for the scheduled run.
"""

from __future__ import annotations

from collections.abc import Callable

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from parking_bot.approval import AdminAgent
from parking_bot.db import ParkingRepository
from parking_bot.graph.nodes import (
    Dependencies,
    make_chat_nodes,
    make_pipeline_nodes,
    make_respond,
)
from parking_bot.graph.state import ChatState
from parking_bot.records import ReservationRecorder

BRANCHES = ("info", "reservation", "status", "smalltalk", "off_topic")


def _after_guard(state: ChatState) -> str:
    return END if state.get("blocked") else "router"


def _after_router(state: ChatState) -> str:
    intent = state.get("intent")
    return intent if intent in BRANCHES else "info"


def build_user_interaction(deps: Dependencies) -> CompiledStateGraph:
    """The conversation with the customer: questions, the reservation form, status."""
    graph = StateGraph(ChatState)
    for name, node in make_chat_nodes(deps).items():
        graph.add_node(name, node)
    graph.add_edge(START, "input_guard")
    graph.add_conditional_edges("input_guard", _after_guard, ["router", END])
    graph.add_conditional_edges("router", _after_router, list(BRANCHES))
    for branch in BRANCHES:
        graph.add_edge(branch, END)
    return graph.compile()


def _after_user_interaction(state: ChatState) -> str:
    # a refused message goes nowhere near the administrator
    return "respond" if state.get("blocked") else "administrator_approval"


def _after_approval(otherwise: str) -> Callable[[ChatState], str]:
    # the records server is called only when there is something to write
    return lambda state: "data_recording" if state.get("to_record") else otherwise


def build_graph(
    deps: Dependencies, checkpointer: BaseCheckpointSaver | None = None
) -> CompiledStateGraph:
    graph = StateGraph(ChatState)
    graph.add_node("user_interaction", build_user_interaction(deps))
    nodes = make_pipeline_nodes(deps.admin_agent, deps.recorder, deps.repository)
    graph.add_node("administrator_approval", nodes["administrator_approval"])
    graph.add_node("data_recording", nodes["data_recording"])
    graph.add_node("respond", make_respond(deps))

    graph.add_edge(START, "user_interaction")
    graph.add_conditional_edges(
        "user_interaction", _after_user_interaction, ["administrator_approval", "respond"]
    )
    graph.add_conditional_edges(
        "administrator_approval",
        _after_approval("respond"),
        ["data_recording", "respond"],
    )
    graph.add_edge("data_recording", "respond")
    graph.add_edge("respond", END)
    return graph.compile(checkpointer=checkpointer or InMemorySaver())


def build_sync_graph(
    admin_agent: AdminAgent | None,
    recorder: ReservationRecorder | None,
    repository: ParkingRepository,
) -> CompiledStateGraph:
    """administrator_approval -> data_recording for every reservation that waits."""
    graph = StateGraph(ChatState)
    nodes = make_pipeline_nodes(admin_agent, recorder, repository)
    graph.add_node("administrator_approval", nodes["sync_approvals"])
    graph.add_node("data_recording", nodes["data_recording"])
    graph.add_edge(START, "administrator_approval")
    graph.add_conditional_edges(
        "administrator_approval",
        _after_approval(END),
        ["data_recording", END],
    )
    graph.add_edge("data_recording", END)
    return graph.compile()
