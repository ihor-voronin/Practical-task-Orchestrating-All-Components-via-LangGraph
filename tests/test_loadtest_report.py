from dataclasses import replace
from datetime import datetime

import pytest

from parking_bot.config import Settings
from parking_bot.evaluation.metrics import LatencyStats
from parking_bot.loadtest import Check, LoadTestRun, StepResult, run_load_tests
from parking_bot.loadtest.report import render_report


def _run(errors=0, ok=True) -> LoadTestRun:
    step = StepResult(
        "MCP records server",
        "record_reservation",
        4,
        20,
        errors,
        2.0,
        LatencyStats.from_samples([0.010, 0.020, 0.250]),
    )
    return LoadTestRun(
        started_at=datetime(2030, 5, 1, 12, 0),
        model="",
        users=2,
        requests=20,
        clients=4,
        steps=[step, replace(step, component="Chatbot", step="greeting")],
        checks=[Check("lines added to the file", 20, 20 if ok else 19)],
    )


def test_report_has_the_timings_and_the_checks():
    report = render_report(_run())

    assert "**passed** (0 failed requests)" in report
    assert "| MCP records server | record_reservation | 4 | 20 | 0 | 10.0 | 20 |" in report
    assert "| lines added to the file | 20 | 20 | ok |" in report


def test_failed_check_or_request_fails_the_run():
    assert not _run(ok=False).passed
    assert not _run(errors=1).passed
    assert "FAILED" in render_report(_run(ok=False))


def test_whole_load_test_runs_offline():
    offline_settings = Settings(_env_file=None, openai_api_key="test-key")
    run = run_load_tests(offline_settings, users=2, requests=6, clients=3)

    assert run.passed, [check for check in run.checks if not check.ok]
    assert {step.component for step in run.steps} == {
        "MCP records server",
        "Admin service",
        "Chatbot",
        "Administrator",
        "Whole pipeline",
    }


def test_more_customers_than_spaces_is_refused_before_anything_runs():
    settings = Settings(_env_file=None, openai_api_key="test-key")

    with pytest.raises(RuntimeError, match="standard spaces"):
        run_load_tests(settings, users=1000, requests=1, clients=1)


def test_zero_requests_is_refused():
    settings = Settings(_env_file=None, openai_api_key="test-key")

    with pytest.raises(ValueError, match="at least 1"):
        run_load_tests(settings, users=1, requests=0, clients=1)


def test_failed_run_has_no_comment_on_the_numbers():
    assert "## Reading the numbers" in render_report(_run())
    assert "## Reading the numbers" not in render_report(_run(ok=False))


def test_timeout_is_mentioned_only_when_a_turn_was_longer_than_it():
    def run(slowest):
        result = _run()
        result.model, result.model_timeout = "gpt-4o-mini", 12.0
        result.steps.append(
            replace(
                result.steps[0],
                component="Chatbot (gpt-4o-mini)",
                latency=LatencyStats.from_samples([1.0, slowest]),
            )
        )
        return render_report(result)

    assert "PARKING_MODEL_TIMEOUT" in run(14.0)
    assert "PARKING_MODEL_TIMEOUT" not in run(3.0)
