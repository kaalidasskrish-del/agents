from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.llm import usage_tracker


def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(usage_tracker, "_USAGE_LOG_PATH", tmp_path / "usage_log.jsonl")
    monkeypatch.setattr(usage_tracker, "_RUNS_LOG_PATH", tmp_path / "runs_log.jsonl")


def test_record_llm_call_and_get_usage_between(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)

    started = usage_tracker.start_run()
    usage_tracker.record_llm_call("gpt-4o", 100, 50, 150)
    usage_tracker.record_llm_call("gpt-4o", 200, 80, 280)
    finished = usage_tracker._now_iso()

    usage = usage_tracker.get_usage_between(started.started_at, finished)

    assert usage["calls"] == 2
    assert usage["prompt_tokens"] == 300
    assert usage["completion_tokens"] == 130
    assert usage["total_tokens"] == 430
    assert usage["estimated"] is False


def test_record_run_computes_tokens_from_window(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)

    started = usage_tracker.start_run()
    usage_tracker.record_llm_call("gemini-3.5-flash-lite", 500, 200, 700, estimated=True)
    usage_tracker.record_run(
        started,
        title="Login Spec",
        source_type="Text",
        model="gemini-3.5-flash-lite",
        test_scenarios=5,
        test_cases=12,
        duplicates_skipped=1,
    )

    summary = usage_tracker.get_dashboard_summary()

    assert summary["totals"]["runs"] == 1
    assert summary["totals"]["test_cases"] == 12
    assert summary["totals"]["tokens"] == 700
    assert summary["by_model"]["gemini-3.5-flash-lite"]["runs"] == 1
    assert summary["recent_runs"][0]["title"] == "Login Spec"


def test_failed_runs_count_toward_totals_runs_but_not_test_case_counts(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)

    started = usage_tracker.start_run()
    usage_tracker.record_run(
        started, title="Broken Run", source_type="Text", model="gpt-4o",
        test_scenarios=0, test_cases=0, duplicates_skipped=0,
        status="error", error="LLM not configured",
    )

    summary = usage_tracker.get_dashboard_summary()

    assert summary["totals"]["runs"] == 1
    assert summary["totals"]["test_cases"] == 0
    assert summary["recent_runs"][0]["status"] == "error"
    assert summary["recent_runs"][0]["error"] == "LLM not configured"


def test_dashboard_summary_orders_recent_runs_newest_first(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)

    for title in ["First", "Second", "Third"]:
        started = usage_tracker.start_run()
        usage_tracker.record_run(
            started, title=title, source_type="Text", model="gpt-4o",
            test_scenarios=1, test_cases=1, duplicates_skipped=0,
        )

    summary = usage_tracker.get_dashboard_summary()

    assert [r["title"] for r in summary["recent_runs"]] == ["Third", "Second", "First"]


def test_range_filter_excludes_runs_outside_window(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)

    old_started = usage_tracker.RunStarted(started_at=(datetime.now(timezone.utc) - timedelta(days=400)).isoformat())
    usage_tracker.record_run(
        old_started, title="Old Run", source_type="Text", model="gpt-4o",
        test_scenarios=2, test_cases=4, duplicates_skipped=0,
    )
    recent_started = usage_tracker.start_run()
    usage_tracker.record_run(
        recent_started, title="Recent Run", source_type="Text", model="gpt-4o",
        test_scenarios=1, test_cases=2, duplicates_skipped=0,
    )

    summary_all = usage_tracker.get_dashboard_summary(range_key="all")
    summary_year = usage_tracker.get_dashboard_summary(range_key="year")

    assert summary_all["totals"]["runs"] == 2
    assert summary_year["totals"]["runs"] == 1
    assert summary_year["recent_runs"][0]["title"] == "Recent Run"


def test_averages_computed_per_run(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)

    for test_cases in [10, 20]:
        started = usage_tracker.start_run()
        usage_tracker.record_llm_call("gpt-4o", 100, 100, 200)
        usage_tracker.record_run(
            started, title="Run", source_type="Text", model="gpt-4o",
            test_scenarios=1, test_cases=test_cases, duplicates_skipped=0,
        )

    summary = usage_tracker.get_dashboard_summary()

    assert summary["averages"]["avg_test_cases_per_run"] == 15.0
    assert summary["averages"]["avg_tokens_per_run"] == 200.0
