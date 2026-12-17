"""Load scenarios, one per component and one for the whole pipeline."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from parking_bot.approval.infrastructure import RestAdminChannel
from parking_bot.chatbot import ChatBot, ChatTurn
from parking_bot.db import ParkingRepository
from parking_bot.evaluation.metrics import LatencyStats
from parking_bot.records import ReservationRecord
from parking_bot.records.domain import SEPARATOR
from parking_bot.records.mcp_client import McpRecordsClient


@dataclass(frozen=True)
class StepResult:
    """One kind of request under load."""

    component: str
    step: str
    clients: int
    requests: int
    errors: int
    duration_s: float
    latency: LatencyStats
    # the first thing that went wrong, to see why a run failed
    failure: str = ""

    @property
    def throughput(self) -> float:
        return self.requests / self.duration_s if self.duration_s else 0.0


@dataclass(frozen=True)
class Check:
    """Something that must hold after the load, e.g. no line was lost."""

    name: str
    expected: object
    actual: object

    @property
    def ok(self) -> bool:
        return self.expected == self.actual


@dataclass
class ScenarioResult:
    steps: list[StepResult] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)


def run_concurrently(
    component: str, step: str, calls: Sequence[Callable[[], object]], clients: int
) -> StepResult:
    """Run the calls on `clients` threads and time each of them."""

    failures: list[str] = []

    def timed(call: Callable[[], object]) -> float | None:
        started = time.perf_counter()
        try:
            if getattr(call(), "error", False):
                raise RuntimeError("the bot answered with its error message")
        except Exception as error:
            failures.append(f"{type(error).__name__}: {error}"[:300])
            return None
        return time.perf_counter() - started

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=clients) as pool:
        samples = list(pool.map(timed, calls))
    duration = time.perf_counter() - started
    latencies = [sample for sample in samples if sample is not None]
    return StepResult(
        component=component,
        step=step,
        clients=clients,
        requests=len(calls),
        errors=len(calls) - len(latencies),
        duration_s=duration,
        latency=LatencyStats.from_samples(latencies or [0.0]),
        failure=failures[0] if failures else "",
    )


FIRST_NAMES = ("Olena", "Taras", "Iryna", "Andrii", "Oksana", "Dmytro", "Natalia", "Yurii")
LAST_NAMES = ("Koval", "Melnyk", "Shevchenko", "Bondar", "Tkachenko", "Kravets", "Moroz")


def _plate(number: int) -> str:
    return f"AA{1000 + number}BB"


def _name(number: int) -> str:
    first = FIRST_NAMES[number % len(FIRST_NAMES)]
    return f"{first} {LAST_NAMES[number // len(FIRST_NAMES) % len(LAST_NAMES)]}"


def load_records_server(
    client: McpRecordsClient, file: Path, writes: int, clients: int
) -> ScenarioResult:
    """Many threads write different reservations at once, then all of them write again."""
    day = datetime(2031, 3, 3)
    records = [
        ReservationRecord(
            name=_name(n),
            car_number=_plate(n),
            start_at=day.replace(hour=9),
            end_at=day.replace(hour=17),
            approved_at=day - timedelta(days=1),
        )
        for n in range(writes)
    ]
    before = _lines(file)
    calls = [lambda record=record: client.record(record) for record in records]
    first = run_concurrently("MCP records server", "record_reservation", calls, clients)
    repeat = run_concurrently("MCP records server", "the same call again", calls, clients)
    added = _lines(file)[len(before) :]
    return ScenarioResult(
        steps=[first, repeat],
        checks=[
            Check("lines added to the file", writes, len(added)),
            Check("different lines among them", writes, len(set(added))),
            Check("lines with four fields", writes, sum(_well_formed(line) for line in added)),
        ],
    )


def _lines(file: Path) -> list[str]:
    return file.read_text(encoding="utf-8").splitlines() if file.exists() else []


def _well_formed(line: str) -> bool:
    return len(line.split(SEPARATOR)) == 4


def load_admin_service(channel: RestAdminChannel, requests: int, clients: int) -> ScenarioResult:
    """The agent files requests, the administrator decides, the agent reads the answers."""
    # reservation numbers of their own, far from the ones the chat scenario creates
    numbers = range(100_000, 100_000 + requests)
    sent: list[int] = []

    def send(number: int) -> None:
        request = channel.send(number, f"Please approve reservation {number}.", {"n": str(number)})
        sent.append(request.id)

    create = run_concurrently(
        "Admin service", "file a request", [lambda n=n: send(n) for n in numbers], clients
    )
    ids = list(sent)
    decide = run_concurrently(
        "Admin service",
        "administrator decides",
        [
            lambda i=i, n=n: channel.decide(i, "approved" if n % 2 else "refused", "load test")
            for n, i in enumerate(ids)
        ],
        clients,
    )
    answers: list[str] = []
    fetch = run_concurrently(
        "Admin service",
        "agent reads the answer",
        [lambda i=i: answers.append(channel.fetch(i).status) for i in ids],
        clients,
    )
    return ScenarioResult(
        steps=[create, decide, fetch],
        checks=[
            Check("requests filed", requests, len(set(ids))),
            Check("approved", requests // 2, answers.count("approved")),
            Check("refused", requests - requests // 2, answers.count("refused")),
        ],
    )


QUESTIONS = (
    "How much is one hour of parking?",
    "Where is the car park located?",
    "When are you open on Sunday?",
    "Is there a height limit for vehicles?",
)


def load_pipeline(
    bot: ChatBot,
    channel: RestAdminChannel,
    repository: ParkingRepository,
    file: Path,
    users: int,
    day: datetime,
    model: str = "",
) -> ScenarioResult:
    """Every customer talks, books, is approved and asks for the status, all at once."""
    threads = [f"load-{n}-{time.monotonic_ns()}" for n in range(users)]
    suffix = f" ({model})" if model else ""
    before = _lines(file)
    # the first turn of a process loads the language models of the guardrails
    bot.ask("Hi!", "warm-up")

    def turn(
        step: str, message: Callable[[int], str], expected: Callable[[ChatTurn], bool]
    ) -> StepResult:
        def ask(n: int) -> ChatTurn:
            answer = bot.ask(message(n), threads[n])
            if not expected(answer):
                # an answer that came back fast but is the wrong one is a failure too
                raise AssertionError(f"{step}: unexpected answer {answer.answer!r}")
            return answer

        calls = [lambda n=n: ask(n) for n in range(users)]
        return run_concurrently(f"Chatbot{suffix}", step, calls, users)

    booking = (
        "I'd like to book a parking space for {name}, car {plate}, "
        "on {day:%Y-%m-%d} from 10:00 until 18:00"
    )
    steps = [
        turn("greeting", lambda n: "Hi!", lambda t: bool(t.answer) and not t.blocked),
        turn(
            "question (RAG)",
            lambda n: QUESTIONS[n % len(QUESTIONS)],
            lambda t: t.intent == "info" and bool(t.retrieved),
        ),
        turn(
            "reservation details",
            lambda n: booking.format(name=_name(n), plate=_plate(n), day=day),
            lambda t: "Shall I submit it?" in t.answer,
        ),
        turn(
            "confirmation, sent to the administrator",
            lambda n: "yes",
            lambda t: t.reservation_id is not None,
        ),
    ]

    pending = [r for r in channel.list_requests("pending") if r.reservation_id < 100_000]
    steps.append(
        run_concurrently(
            "Administrator" + (", second pass" if model else ""),
            "approves through the REST service",
            [lambda r=r: channel.decide(r.id, "approved", "Welcome") for r in pending],
            users,
        )
    )
    answers: list[str] = []

    def ask_status(n: int):
        result = bot.ask("What is the status of my reservation?", threads[n])
        answers.append(result.answer)
        if "is confirmed" not in result.answer:
            raise AssertionError(f"status: unexpected answer {result.answer!r}")
        return result

    steps.append(
        run_concurrently(
            f"Whole pipeline{suffix}",
            "status question: approval applied, line written",
            [lambda n=n: ask_status(n) for n in range(users)],
            users,
        )
    )
    added = _lines(file)[len(before) :]
    plates = {line.split(SEPARATOR)[1] for line in added if _well_formed(line)}
    return ScenarioResult(
        steps=steps,
        checks=[
            Check(f"requests that reached the administrator{suffix}", users, len(pending)),
            Check(
                f"customers told 'confirmed'{suffix}",
                users,
                sum("is confirmed" in answer for answer in answers),
            ),
            Check(f"lines in the reservations file{suffix}", users, len(added)),
            Check(f"different cars in the file{suffix}", users, len(plates)),
            Check(f"confirmed but not written{suffix}", 0, len(repository.list_unrecorded())),
            Check(f"still pending{suffix}", 0, len(repository.list_pending())),
        ],
    )
