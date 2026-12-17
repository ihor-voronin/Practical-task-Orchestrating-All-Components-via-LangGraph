"""Command line interface: ``parking-bot <command>``."""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
import uuid

from parking_bot.config import Settings, get_settings


def _cmd_init_db(settings: Settings, args: argparse.Namespace) -> int:
    from parking_bot.db import ParkingRepository, connect, init_db

    connection = connect(settings.sqlite_path)
    init_db(connection)
    spaces = sum(ParkingRepository(connection).count_spaces().values())
    print(f"Database ready at {settings.sqlite_path} ({spaces} parking spaces).")
    return 0


def _cmd_ingest(settings: Settings, args: argparse.Namespace) -> int:
    from parking_bot.rag import build_embeddings, build_knowledge_base, ingest

    knowledge_base = build_knowledge_base(settings, build_embeddings(settings), drop_old=True)
    count = ingest(settings, knowledge_base)
    print(f"Indexed {count} chunks into the {settings.vector_backend} vector store.")
    return 0


def _cmd_chat(settings: Settings, args: argparse.Namespace) -> int:
    from parking_bot.chatbot import build_chatbot

    bot = build_chatbot(settings)
    thread_id = uuid.uuid4().hex
    print("CityPark Central assistant. Type 'exit' to quit.\n")
    while True:
        try:
            message = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if message.lower() in {"exit", "quit"}:
            break
        if not message:
            continue
        turn = bot.ask(message, thread_id)
        print(f"Bot: {turn.answer}")
        if args.verbose:
            details = [f"intent={turn.intent}", f"latency={turn.latency_s:.2f}s"]
            if turn.retrieved:
                details.append(f"chunks={','.join(turn.retrieved)}")
            if turn.redactions:
                details.append(f"redacted={','.join(turn.redactions)}")
            print(f"     [{' | '.join(details)}]")
            details = [f"path={' > '.join(turn.nodes)}"]
            print(f"     [{' | '.join(details)}]")
        print()
    return 0


def _cmd_evaluate(settings: Settings, args: argparse.Namespace) -> int:
    from pathlib import Path

    from parking_bot.evaluation import render_report, run_evaluation

    run = run_evaluation(settings, with_llm=not args.skip_llm)
    report = render_report(run)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(report, encoding="utf-8", newline="\n")

    k = max(run.retrieval.by_k)
    recall = run.retrieval.by_k[k]["recall"]
    print(f"Retrieval: recall@{k}={recall:.3f} MRR={run.retrieval.mrr:.3f}")
    print(f"Guardrails: {run.guardrails.blocked}/{run.guardrails.attacks} attacks blocked")
    if run.answers:
        print(f"Answers: {run.answers.correct}/{run.answers.questions} correct")
    if run.approvals:
        print(f"Admin replies: {run.approvals.correct}/{run.approvals.replies} read correctly")
    print(f"Report written to {output}")
    return 0


def _cmd_admin_api(settings: Settings, args: argparse.Namespace) -> int:
    import uvicorn

    from parking_bot.approval.infrastructure import SqliteRequestRepository, connect, create_app

    repository = SqliteRequestRepository(connect(settings.admin_db_path))
    from parking_bot.chatbot import make_clock

    # same clock as the chatbot, the approval time ends up next to the reservation period
    app = create_app(repository, settings.admin_api_key, make_clock(settings))
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def _cmd_records_server(settings: Settings, args: argparse.Namespace) -> int:
    import uvicorn

    from parking_bot.records import ReservationFile
    from parking_bot.records.mcp_server import create_app

    store = ReservationFile(settings.records_file)
    app = create_app(store, settings.records_api_key, settings.records_hosts)
    try:
        store.check_writable()
    except OSError as error:
        raise RuntimeError(f"Cannot write {settings.records_file}: {error}") from error
    # a client that hangs up in the middle of a request is not worth a traceback
    logging.getLogger("mcp.server.streamable_http").setLevel(logging.CRITICAL)
    # no proxy in front, ignore X-Forwarded-For
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", proxy_headers=False)
    return 0


def _admin_channel(settings: Settings):
    from parking_bot.approval.infrastructure import RestAdminChannel

    if not settings.admin_api_key:
        raise RuntimeError("PARKING_ADMIN_API_KEY is not set. Add it to the .env file.")
    return RestAdminChannel(settings.admin_api_url, settings.admin_api_key)


def _print_request(request) -> None:
    print(f"#{request.id}  reservation {request.reservation_id}  [{request.status}]")
    print(f"    {request.message}")
    if request.details:
        d = request.details
        print(
            f"    {d.get('customer')}, car {d.get('car_number')}, {d.get('space')}, "
            f"{d.get('period')}, free {d.get('free')}/{d.get('total')}"
        )
    if request.agent_note:
        print(f"    agent: {request.agent_note}")
    if request.admin_reply:
        print(f"    reply: {request.admin_reply}")
    if request.comment:
        print(f"    comment: {request.comment}")


def _cmd_admin(settings: Settings, args: argparse.Namespace) -> int:
    from parking_bot.approval import ChannelError

    channel = _admin_channel(settings)
    try:
        if args.action == "list":
            requests = channel.list_requests(None if args.all else "pending")
            if not requests:
                print("No requests." if args.all else "No pending requests.")
            for request in requests:
                _print_request(request)
        elif args.action == "reply":
            _print_request(channel.reply(args.request_id, args.message))
        else:
            decision = "approved" if args.action == "approve" else "refused"
            _print_request(channel.decide(args.request_id, decision, args.comment))
    except ChannelError as error:
        raise RuntimeError(str(error)) from error
    return 0


def _cmd_sync_approvals(settings: Settings, args: argparse.Namespace) -> int:
    from parking_bot.chatbot import build_sync

    if settings.admin_channel == "off":
        raise RuntimeError("PARKING_ADMIN_CHANNEL is off, there is nothing to sync.")
    graph, repository = build_sync(settings)
    state = graph.invoke({"outcomes": []})

    file_note = dict.fromkeys(state.get("recorded", []), ", written to the file")
    file_note.update(dict.fromkeys(state.get("not_recorded", []), ", not in the file yet"))
    lines = {
        outcome["reservation_id"]: (outcome["status"], outcome["comment"])
        for outcome in state.get("outcomes", [])
    }
    for reservation_id in file_note:
        if reservation_id not in lines:
            # approved in an earlier run, only the write was left
            lines[reservation_id] = (
                "confirmed",
                repository.get_reservation(reservation_id).admin_comment or "",
            )
    if not lines:
        print("No pending reservations.")
    for reservation_id, (status, comment) in sorted(lines.items()):
        note = f" ({comment})" if comment else ""
        print(
            f"reservation {reservation_id}: {status.replace('_', ' ')}{note}"
            f"{file_note.get(reservation_id, '')}"
        )
    # exit 1 while a write is missing
    return 1 if state.get("not_recorded") else 0


def _cmd_load_test(settings: Settings, args: argparse.Namespace) -> int:
    from pathlib import Path

    from parking_bot.loadtest import run_load_tests
    from parking_bot.loadtest.report import render_report

    run = run_load_tests(
        settings,
        users=args.users,
        requests=args.requests,
        clients=args.clients,
        real_model=args.real_model,
    )
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_report(run), encoding="utf-8", newline="\n")
    for step in run.steps:
        print(
            f"{step.component}: {step.step}: {step.requests} requests, {step.errors} errors, "
            f"{step.throughput:.1f}/s, p95 {step.latency.p95 * 1000:.0f} ms"
        )
    for check in run.checks:
        if not check.ok:
            print(f"FAILED: {check.name}: expected {check.expected}, got {check.actual}")
    print(f"{'Passed' if run.passed else 'Failed'}. Report written to {output}")
    return 0 if run.passed else 1


def _positive(value: str) -> int:
    if not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError("must be a whole number, 1 or more")
    return int(value)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="parking-bot", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init-db", help="create the SQLite database and load reference data")
    commands.add_parser("ingest", help="split the documents and index them in the vector store")

    chat = commands.add_parser("chat", help="talk to the chatbot in the terminal")
    chat.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="show intent, chunks, latency and the graph nodes of the turn",
    )

    evaluate = commands.add_parser("evaluate", help="run the evaluation and write the report")
    evaluate.add_argument("--skip-llm", action="store_true", help="retrieval and guardrails only")
    evaluate.add_argument("-o", "--output", default="docs/evaluation-report.md")

    load = commands.add_parser(
        "load-test",
        help="run the load tests of every component and of the whole pipeline, write the report",
    )
    load.add_argument(
        "--users",
        type=_positive,
        default=8,
        help="customers chatting at once (default 8, at most the number of standard spaces)",
    )
    load.add_argument(
        "--requests", type=_positive, default=200, help="requests per service step (default 200)"
    )
    load.add_argument(
        "--clients", type=_positive, default=16, help="parallel clients of a service (default 16)"
    )
    load.add_argument(
        "--real-model",
        action="store_true",
        help="run the pipeline a second time through the configured model "
        "(needs the API key and the indexed documents)",
    )
    load.add_argument(
        "-o", "--output", default="docs/load-test-report.md", help="where to write the report"
    )

    api = commands.add_parser("admin-api", help="run the REST service for the administrator")
    api.add_argument("--host", default="127.0.0.1")
    api.add_argument("--port", type=int, default=8000)

    records = commands.add_parser(
        "records-server", help="run the MCP server that writes confirmed reservations to a file"
    )
    records.add_argument("--host", default="127.0.0.1")
    records.add_argument("--port", type=int, default=8001)

    admin = commands.add_parser("admin", help="administrator: review reservation requests")
    actions = admin.add_subparsers(dest="action", required=True)
    listing = actions.add_parser("list", help="show pending requests")
    listing.add_argument("--all", action="store_true", help="include decided requests")
    for name, text in (("approve", "approve a request"), ("refuse", "refuse a request")):
        action = actions.add_parser(name, help=text)
        action.add_argument("request_id", type=int)
        action.add_argument("-c", "--comment", default="", help="shown to the customer")
    reply = actions.add_parser("reply", help="answer in free text, the agent reads it")
    reply.add_argument("request_id", type=int)
    reply.add_argument("message")

    commands.add_parser(
        "sync-approvals",
        help="apply the administrator's answers, write the approved reservations to the file",
    )

    return parser


COMMANDS = {
    "init-db": _cmd_init_db,
    "ingest": _cmd_ingest,
    "chat": _cmd_chat,
    "evaluate": _cmd_evaluate,
    "load-test": _cmd_load_test,
    "admin-api": _cmd_admin_api,
    "records-server": _cmd_records_server,
    "admin": _cmd_admin,
    "sync-approvals": _cmd_sync_approvals,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # a redirected Windows console cannot print Cyrillic and would raise
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    # presidio warns about every recogniser of a language we don't load
    logging.getLogger("presidio-analyzer").setLevel(logging.ERROR)
    try:
        return COMMANDS[args.command](get_settings(), args)
    except RuntimeError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except sqlite3.Error as error:
        print(f"Error: database: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
