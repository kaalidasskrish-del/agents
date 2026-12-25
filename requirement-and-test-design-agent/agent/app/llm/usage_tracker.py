"""Lightweight, file-backed usage/audit tracking for the Dashboard: every LLM
call's token usage (exact when the provider reports it, else an approximation)
is appended to a shared JSONL log, and every completed generation run is
summarized into a second JSONL log — both readable across CLI and web server
processes without needing a database.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

_USAGE_LOG_PATH = Path("output/usage_log.jsonl")
_RUNS_LOG_PATH = Path("output/runs_log.jsonl")
_lock = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _append_jsonl(path: Path, record: dict) -> None:
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")


def _read_jsonl(path: Path) -> List[dict]:
    if not path.exists():
        return []
    records = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return records


def record_llm_call(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    estimated: bool = False,
    org_id: Optional[int] = None,
) -> None:
    """Records one LLM API call's token usage. `estimated=True` marks calls where the
    provider didn't report usage and the count was approximated (char-count / 4).

    When `org_id` is given (multi-tenant web usage), the call is recorded in the
    database, scoped to that organization, instead of the shared JSONL log.
    """
    if org_id is not None:
        from app.db.database import session_scope
        from app.db import repository as db_repo

        with session_scope() as session:
            db_repo.record_llm_call(session, org_id, model, prompt_tokens, completion_tokens, total_tokens, estimated)
        return

    _append_jsonl(
        _USAGE_LOG_PATH,
        {
            "timestamp": _now_iso(),
            "model": model,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "estimated": estimated,
        },
    )


def get_usage_between(start_iso: str, end_iso: str) -> dict:
    """Aggregates token usage for calls recorded within [start_iso, end_iso]."""
    total = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated": False}
    for rec in _read_jsonl(_USAGE_LOG_PATH):
        ts = rec.get("timestamp", "")
        if start_iso <= ts <= end_iso:
            total["calls"] += 1
            total["prompt_tokens"] += rec.get("prompt_tokens", 0)
            total["completion_tokens"] += rec.get("completion_tokens", 0)
            total["total_tokens"] += rec.get("total_tokens", 0)
            total["estimated"] = total["estimated"] or rec.get("estimated", False)
    return total


@dataclass
class RunStarted:
    started_at: str


def start_run() -> RunStarted:
    return RunStarted(started_at=_now_iso())


def record_run(
    started: RunStarted,
    *,
    title: str,
    source_type: str,
    model: str,
    test_scenarios: int,
    test_cases: int,
    duplicates_skipped: int,
    status: str = "done",
    error: Optional[str] = None,
) -> None:
    """Records one completed (or failed) generation run for the Dashboard's audit
    trail, with token usage computed from calls logged during the run's time window."""
    finished_at = _now_iso()
    usage = get_usage_between(started.started_at, finished_at)
    _append_jsonl(
        _RUNS_LOG_PATH,
        {
            "started_at": started.started_at,
            "finished_at": finished_at,
            "title": title,
            "source_type": source_type,
            "model": model,
            "test_scenarios": test_scenarios,
            "test_cases": test_cases,
            "duplicates_skipped": duplicates_skipped,
            "status": status,
            "error": error,
            "tokens": usage["total_tokens"],
            "prompt_tokens": usage["prompt_tokens"],
            "completion_tokens": usage["completion_tokens"],
            "tokens_estimated": usage["estimated"],
            "llm_calls": usage["calls"],
        },
    )


_RANGE_WINDOWS = {
    "day": timedelta(days=1),
    "month": timedelta(days=30),
    "6months": timedelta(days=182),
    "year": timedelta(days=365),
    "all": None,
}


def _filter_by_range(runs: List[dict], range_key: str) -> List[dict]:
    window = _RANGE_WINDOWS.get(range_key, None)
    if window is None:
        return runs
    cutoff = (datetime.now(timezone.utc) - window).isoformat()
    return [r for r in runs if r.get("started_at", "") >= cutoff]


def get_dashboard_summary(recent_limit: int = 50, range_key: str = "all") -> dict:
    """Aggregates totals/averages, a per-model breakdown, and the most recent runs
    (newest first) for the Dashboard view, restricted to `range_key`
    ("day" | "month" | "6months" | "year" | "all")."""
    all_runs = _read_jsonl(_RUNS_LOG_PATH)
    runs = _filter_by_range(all_runs, range_key)
    completed = [r for r in runs if r.get("status") == "done"]
    run_count = len(runs) or 1  # avoid division by zero in averages below

    totals = {
        "runs": len(runs),
        "test_scenarios": sum(r.get("test_scenarios", 0) for r in completed),
        "test_cases": sum(r.get("test_cases", 0) for r in completed),
        "duplicates_skipped": sum(r.get("duplicates_skipped", 0) for r in completed),
        "tokens": sum(r.get("tokens", 0) for r in runs),
        "prompt_tokens": sum(r.get("prompt_tokens", 0) for r in runs),
        "completion_tokens": sum(r.get("completion_tokens", 0) for r in runs),
    }
    averages = {
        "avg_test_cases_per_run": round(totals["test_cases"] / run_count, 1),
        "avg_tokens_per_run": round(totals["tokens"] / run_count, 1),
    }

    by_model: Dict[str, dict] = {}
    for r in runs:
        model = r.get("model") or "unknown"
        bucket = by_model.setdefault(model, {"runs": 0, "tokens": 0, "test_cases": 0})
        bucket["runs"] += 1
        bucket["tokens"] += r.get("tokens", 0)
        bucket["test_cases"] += r.get("test_cases", 0)

    recent = list(reversed(runs))[:recent_limit]
    return {"range": range_key, "totals": totals, "averages": averages, "by_model": by_model, "recent_runs": recent}
