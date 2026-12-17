"""Markdown report of a load test run."""

from __future__ import annotations

from parking_bot.loadtest import LoadTestRun


def _ms(seconds: float) -> str:
    return f"{seconds * 1000:.0f}"


REAL = ("Chatbot (", "Whole pipeline (")


def render_report(run: LoadTestRun) -> str:
    lines = [
        "# Load test report",
        "",
        f"Run on {run.started_at:%Y-%m-%d %H:%M}. Result: "
        f"**{'passed' if run.passed else 'FAILED'}** ({run.errors} failed requests).",
        "",
        "Everything ran on one machine and in one process: the admin service and the MCP "
        "records server were started on local ports as threads next to the clients, with "
        "temporary databases and a temporary reservations file. Run as "
        "separate processes, the services would be at least this fast.",
        "",
        "The pipeline is run with a keyword stub in place of the language model, fake "
        "embeddings and the in-process vector store, so these rows show the application "
        "code without Milvus and without the provider"
        + (
            f". The rows marked ({run.model}) repeat the dialogue through the real model, "
            "the real embeddings and Milvus."
            if run.model
            else "."
        ),
        "",
        f"- Customers chatting at the same time: {run.users}",
        f"- Requests per step for the two services: {run.requests}, sent by {run.clients} "
        "clients at once",
        "",
        "One warm-up turn runs first, because the first turn of a process loads the "
        "guardrail models and would dominate the timings. A chat step is one request per "
        "customer, so with a few customers its p95 is close to the slowest request. Every "
        "write to the records server opens its own MCP session (connect, initialize, call), "
        "which is most of its time. The administrator's decisions are plain approvals "
        "through the REST service; a free-text answer, which the agent reads with the "
        "model, is not part of the load.",
        "",
        "## Timings",
        "",
        "| Component | Step | Clients | Requests | Errors | Requests/s | p50 ms | p95 ms "
        "| max ms |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for step in run.steps:
        lines.append(
            f"| {step.component} | {step.step} | {step.clients} | {step.requests} | "
            f"{step.errors} | {step.throughput:.1f} | {_ms(step.latency.p50)} | "
            f"{_ms(step.latency.p95)} | {_ms(step.latency.max)} |"
        )
    lines += [
        "",
        "## Checks after the load",
        "",
        "| Check | Expected | Got | |",
        "| --- | ---: | ---: | --- |",
    ]
    for check in run.checks:
        lines.append(
            f"| {check.name} | {check.expected} | {check.actual} | "
            f"{'ok' if check.ok else 'FAILED'} |"
        )
    failed = [step for step in run.steps if step.failure]
    if failed:
        lines += ["", "## First failure of each step", ""]
        lines += [f"- {step.component}, {step.step}: {step.failure}" for step in failed]
    stub = [step for step in run.steps if step.component in ("Chatbot", "Whole pipeline")]
    real = [step for step in run.steps if step.component.startswith(REAL)]
    if run.passed and stub:
        lines += [
            "",
            "## Reading the numbers",
            "",
            f"- Without the language model the median chat turn takes {_span(stub)} ms, "
            "depending on the step. A status question does the most work in one turn: it "
            "asks the admin service, stores the decision and calls the MCP tool.",
        ]
        if real:
            lines += [
                f"- With {run.model} the median turn takes {_span(real)} ms, so nearly all "
                "of it is the wait for the model and the embeddings.",
            ]
            if run.model_timeout and max(s.latency.max for s in real) > run.model_timeout:
                lines += [
                    f"- The slowest turns are longer than the {run.model_timeout:g} s the "
                    "client waits for one call (PARKING_MODEL_TIMEOUT), which usually means "
                    "that a call got no answer in that time and was repeated.",
                ]
    lines.append("")
    return "\n".join(lines)


def _span(steps) -> str:
    medians = [step.latency.p50 for step in steps]
    return f"{_ms(min(medians))}-{_ms(max(medians))}"
