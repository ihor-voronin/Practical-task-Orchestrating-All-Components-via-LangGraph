"""Load tests: every component on its own and the whole pipeline together.

Everything runs on this machine against temporary databases and a temporary
reservations file, so real data is never touched.
"""

from __future__ import annotations

import contextlib
import tempfile
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

from parking_bot.approval import AdminAgent
from parking_bot.approval.infrastructure import (
    RestAdminChannel,
    SqliteRequestRepository,
    create_app,
)
from parking_bot.approval.infrastructure import connect as connect_admin
from parking_bot.assistant import build_chat_model
from parking_bot.chatbot import ChatBot, build_dependencies, make_clock
from parking_bot.config import Settings
from parking_bot.graph import build_graph
from parking_bot.loadtest.scenarios import (
    Check,
    ScenarioResult,
    StepResult,
    load_admin_service,
    load_pipeline,
    load_records_server,
)
from parking_bot.loadtest.servers import serve
from parking_bot.loadtest.stubs import CannedChatModel, KeywordAssistant
from parking_bot.records import ReservationFile, ReservationRecorder
from parking_bot.records.mcp_client import McpRecordsClient
from parking_bot.records.mcp_server import create_app as create_records_app

__all__ = ["Check", "LoadTestRun", "StepResult", "run_load_tests"]

ADMIN_KEY = "load-test-admin-key-0123456789"
RECORDS_KEY = "load-test-records-key-0123456789"


@dataclass
class LoadTestRun:
    started_at: datetime
    model: str
    users: int
    requests: int
    clients: int
    model_timeout: float = 0.0
    steps: list[StepResult] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)

    @property
    def errors(self) -> int:
        return sum(step.errors for step in self.steps)

    @property
    def passed(self) -> bool:
        return self.errors == 0 and all(check.ok for check in self.checks)

    def add(self, result: ScenarioResult) -> None:
        self.steps += result.steps
        self.checks += result.checks


def run_load_tests(
    settings: Settings,
    *,
    users: int = 8,
    requests: int = 200,
    clients: int = 16,
    real_model: bool = False,
) -> LoadTestRun:
    """Start both services on free ports and run the scenarios against them.

    The pipeline is first run with a keyword stub in place of the language model, which
    shows the system alone. With real_model it is run a second time through the
    configured model and vector store.
    """
    if min(users, requests, clients) < 1:
        raise ValueError("users, requests and clients must be at least 1")
    clock = make_clock(settings)
    run = LoadTestRun(
        started_at=clock(),
        model=settings.chat_model if real_model else "",
        users=users,
        requests=requests,
        clients=clients,
        model_timeout=settings.model_timeout,
    )
    with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as cleanup:
        work = Path(folder)
        file = work / "confirmed_reservations.txt"
        local = settings.model_copy(
            update={
                "sqlite_path": work / "parking.db",
                "admin_channel": "off",
                "records_channel": "off",
            }
        )
        offline = local.model_copy(
            update={
                "embedding_provider": "fake",
                "vector_backend": "memory",
                "openai_api_key": local.openai_api_key or "not-used",
            }
        )
        # built before anything is measured: a missing key or an empty collection should
        # stop the run at once, not after the first scenarios
        stubbed = replace(build_dependencies(offline), assistant=KeywordAssistant())
        cleanup.callback(stubbed.repository.close)
        spaces = stubbed.repository.count_spaces().get("standard", 0)
        if users > spaces:
            raise RuntimeError(
                f"The car park has {spaces} standard spaces and every customer books the "
                f"same hours, so at most {spaces} customers can be simulated."
            )
        real = None
        if real_model:
            real = build_dependencies(local)
            cleanup.callback(real.repository.close)

        admin_connection = connect_admin(work / "admin.db")
        cleanup.callback(admin_connection.close)
        admin_app = create_app(SqliteRequestRepository(admin_connection), ADMIN_KEY, clock)
        records_app = create_records_app(ReservationFile(file), RECORDS_KEY)
        with serve(admin_app) as admin_url, serve(records_app) as records_url:
            channel = RestAdminChannel(admin_url, ADMIN_KEY)
            mcp_url = f"{records_url}/mcp"

            run.add(
                load_records_server(McpRecordsClient(mcp_url, RECORDS_KEY), file, requests, clients)
            )
            run.add(load_admin_service(channel, requests, clients))

            day = (clock() + timedelta(days=2)).replace(hour=0, minute=0)

            def pipeline(deps, model, day, label=""):
                deps = replace(
                    deps,
                    admin_agent=AdminAgent(model, channel, deps.repository, clock),
                    recorder=ReservationRecorder(
                        deps.repository, McpRecordsClient(mcp_url, RECORDS_KEY), clock
                    ),
                )
                bot = ChatBot(build_graph(deps))
                run.add(load_pipeline(bot, channel, deps.repository, file, users, day, label))

            # first the system alone, a keyword stub answers in place of the model
            pipeline(stubbed, CannedChatModel(), day)
            if real is not None:
                # same database, another day, so the two passes do not book the same cars
                pipeline(
                    real, build_chat_model(local), day + timedelta(days=1), settings.chat_model
                )
    return run
