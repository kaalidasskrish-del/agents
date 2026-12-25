"""Orchestrator: reads changed files, spawns agents with scoped permissions & timeouts, enforces quality gate."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from security_agent import run_security_checks
from unified_pipeline import (
    run_api_agent_stage,
    run_defect_triage_stage,
    run_test_data_stage,
)

GATE_VERSION = "1.0"
MIN_PASS_RATE = 80
MIN_COVERAGE = 70
TIMEOUT = int(os.getenv("AGENT_TIMEOUT_SECONDS", "600"))
MAX_TOTAL_SECONDS = int(os.getenv("PIPELINE_BUDGET_SECONDS", "1800"))
SAFE_ENV_KEYS = ("PATH", "HOME", "LANG", "SYSTEMROOT", "TEMP", "TMP", "VIRTUAL_ENV")
OUT = Path("evidence") / os.getenv("BUILD_ID", "local")


def scoped_env() -> dict[str, str]:
    """Least-privilege environment for child agents: strips tokens, API keys, and DB secrets."""
    return {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}


def is_emergency_stopped(out_dir: Path = OUT) -> bool:
    """Check emergency stop kill-switch (env var or STOP sentinel file)."""
    if os.getenv("ORCHESTRATOR_STOP", "").strip().lower() in ("1", "true", "yes"):
        return True
    return (out_dir.parent / "STOP").exists() or (out_dir / "STOP").exists()


def write_audit_event(
    out_dir: Path,
    *,
    action: str,
    status: str,
    scope: str = "pipeline",
    duration_ms: int = 0,
    details: dict[str, Any] | None = None,
) -> None:
    """Append one structured JSONL audit event to evidence/<BUILD_ID>/audit_log.jsonl."""
    event = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "action": action,
        "scope": scope,
        "status": status,
        "duration_ms": duration_ms,
        "details": details or {},
    }
    with (out_dir / "audit_log.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event) + "\n")


def changed_files() -> list[str] | None:
    base = os.getenv("BASE_SHA") or "HEAD~1"
    r = subprocess.run(["git", "diff", "--name-only", base, "HEAD"], capture_output=True, text=True)
    return r.stdout.split() if r.returncode == 0 else None  # None = unknown, run everything


def _has_playwright_agent() -> bool:
    return Path("ui-visual-accessibility-agent/bin/aiagent.js").is_file() or Path(
        "ui-visual-accessibility-agent/agentic-ai/bin/aiagent.js"
    ).is_file()


def plan(files: list[str] | None) -> list[str]:
    """Determine which specialized test agents to spawn from changed files."""
    suites: list[str] = []
    if Path("tests", "api").is_dir():
        suites.append("api")
    if Path("tests", "ui").is_dir() or _has_playwright_agent():
        suites.append("ui")

    if files is None or not all(f.startswith(("api/", "ui/", "tests/api/", "tests/ui/", "docs/")) for f in files):
        return suites  # shared or unknown change: run all
    return [s for s in suites if any(f.startswith((s + "/", f"tests/{s}/")) for f in files)]


def run(name: str, cmd: list[str], out_dir: Path = OUT) -> int:
    """Execute a subprocess agent with scoped permissions and a strict timeout."""
    t0 = time.monotonic()
    env = scoped_env()
    if not shutil.which(cmd[0]):
        code, log = 127, f"{cmd[0]} is not installed"
    else:
        try:
            r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=TIMEOUT)
            code, log = r.returncode, r.stdout + r.stderr
        except subprocess.TimeoutExpired:
            code, log = 124, f"timed out after {TIMEOUT}s"
    duration_ms = int((time.monotonic() - t0) * 1000)
    (out_dir / f"{name}.log").write_text(log, encoding="utf-8")
    write_audit_event(
        out_dir,
        action=f"agent:{name}",
        status="PASS" if code == 0 else "FAIL",
        scope=name,
        duration_ms=duration_ms,
        details={"exit_code": code, "cmd": cmd[0]},
    )
    print(f"{'PASS' if code == 0 else 'FAIL'}  {name}")
    return code


def test_counts(xml: Path) -> tuple[int, int]:
    total = passed = 0
    for case in ET.parse(xml).iter("testcase"):
        if case.find("skipped") is None:
            total += 1
            passed += case.find("failure") is None and case.find("error") is None
    return total, passed


def _run_ui_playwright_agent(out_dir: Path) -> tuple[int, int, int]:
    """Run Node Playwright UI Agent if present; returns (exit_code, total, passed)."""
    candidates = [
        Path("ui-visual-accessibility-agent/bin/aiagent.js"),
        Path("ui-visual-accessibility-agent/agentic-ai/bin/aiagent.js"),
    ]
    cli = next((p for p in candidates if p.is_file()), None)
    if cli is None or not shutil.which("node"):
        return 127, 0, 0

    report_dir = out_dir / "ui-playwright-report"
    examples_dir = cli.parent.parent / "examples" / "saucedemo"
    code = run(
        "ui-playwright",
        ["node", str(cli), "run", str(examples_dir), "--no-ai", "--exclude-tag", "ai", "--report-dir", str(report_dir)],
        out_dir=out_dir,
    )
    summary_file = report_dir / "results.json"
    if summary_file.exists():
        data = json.loads(summary_file.read_text(encoding="utf-8"))
        tests = data.get("tests", [])
        total = len(tests)
        passed = sum(1 for t in tests if t.get("status") == "passed")
        return code, total, passed
    return code, 0, 0


def main() -> None:
    pipeline_start = time.monotonic()
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.iterdir():
        if old.is_file():
            old.unlink()

    write_audit_event(OUT, action="pipeline:start", status="RUNNING", details={"build_id": os.getenv("BUILD_ID", "local")})

    if is_emergency_stopped(OUT):
        write_audit_event(OUT, action="pipeline:emergency_stop", status="STOPPED")
        gate = {"gate_version": GATE_VERSION, "result": "FAIL", "blockers": ["emergency stop triggered"]}
        (OUT / "gate.json").write_text(json.dumps(gate, indent=2), encoding="utf-8")
        print(json.dumps(gate, indent=2))
        sys.exit(1)

    files = changed_files()
    suites = plan(files)
    print("Changed:", files, "\nTest suites:", suites)

    blockers: list[str] = []
    collected_failures: list[dict[str, Any]] = []

    # 0. Test Data Agent (synthetic valid/invalid/boundary/combinational + PII masking)
    if os.getenv("ENABLE_TEST_DATA_AGENT", "1") == "1":
        td_t0 = time.monotonic()
        td_result = run_test_data_stage(OUT)
        write_audit_event(
            OUT,
            action="agent:test_data",
            status=str(td_result.get("status", "unknown")).upper(),
            scope="test_data",
            duration_ms=int((time.monotonic() - td_t0) * 1000),
            details={"summary": td_result.get("summary", "")},
        )

    # 1. Security Agent (SAST, DAST, Dependencies, Secrets & Config)
    sec_t0 = time.monotonic()
    sec_report = run_security_checks(".", env=scoped_env(), timeout=TIMEOUT)
    (OUT / "security_report.json").write_text(json.dumps(sec_report.to_dict(), indent=2), encoding="utf-8")
    write_audit_event(
        OUT,
        action="agent:security",
        status=sec_report.status,
        scope="security",
        duration_ms=int((time.monotonic() - sec_t0) * 1000),
        details={"critical": sec_report.critical_count, "high": sec_report.high_count, "checks": sec_report.checks_run},
    )
    if sec_report.status != "PASS":
        blockers.append(f"security: {sec_report.critical_count} critical finding(s)")
        for f in sec_report.findings:
            if f.get("severity") == "critical":
                collected_failures.append({
                    "id": f"SEC-{len(collected_failures) + 1}",
                    "name": f"{f.get('tool')}:{f.get('location') or f.get('category')}",
                    "category": "security_issue",
                    "severity": "critical",
                    "explanation": f.get("message", ""),
                    "group_key": f"sec-{f.get('category')}",
                })

    # 1b. Optional live OpenAPI API Testing Agent
    api_spec = os.getenv("API_OPENAPI_SPEC")
    api_base = os.getenv("API_BASE_URL")
    if api_spec and api_base:
        api_rep = run_api_agent_stage(OUT, openapi_spec=api_spec, base_url=api_base)
        if api_rep and not api_rep.get("summary", {}).get("all_passed", False):
            blockers.append("broken API tests/contracts")
            collected_failures.append({
                "id": "API-AGENT-1",
                "name": f"api_agent:{api_rep.get('spec_title', 'openapi')}",
                "category": "integration_failure",
                "severity": "high",
                "explanation": "OpenAPI contract/flow checks failed.",
                "group_key": "api-agent-failure",
            })

    # 2. UI & API Test Agents
    total = passed = 0
    for s in suites:
        if is_emergency_stopped(OUT):
            blockers.append("emergency stop triggered")
            break
        if time.monotonic() - pipeline_start > MAX_TOTAL_SECONDS:
            blockers.append(f"pipeline budget exceeded ({MAX_TOTAL_SECONDS}s)")
            break

        if s == "ui" and not Path("tests", "ui").is_dir() and _has_playwright_agent():
            code, t, p = _run_ui_playwright_agent(OUT)
            if code not in (0, 1) or t == 0:
                blockers.append("ui tests did not complete")
            total, passed = total + t, passed + p
            continue

        xml = OUT / f"{s}.xml"
        code = run(
            f"{s}-tests",
            [
                sys.executable, "-m", "pytest", f"tests/{s}",
                f"--junitxml={xml}", "--cov=.", "--cov-append",
                f"--cov-report=json:{OUT}/coverage.json",
            ],
        )
        if code not in (0, 1) or not xml.exists():
            blockers.append(f"{s} tests did not complete")
            continue
        t, p = test_counts(xml)
        total, passed = total + t, passed + p
        if s == "api" and p < t:
            blockers.append("broken API tests/contracts")
            collected_failures.append({
                "id": "API-1",
                "name": "tests/api",
                "category": "application_defect",
                "severity": "high",
                "explanation": f"{t - p} of {t} API tests failed.",
                "group_key": "api-suite-failure",
            })

    # 2b. Defect Triage Agent (clusters failures, routes owners, drafts tickets)
    triage_t0 = time.monotonic()
    triage_out = run_defect_triage_stage(OUT, collected_failures, build_id=os.getenv("BUILD_ID", "local"))
    write_audit_event(
        OUT,
        action="agent:defect_triage",
        status="COMPLETED",
        scope="triage",
        duration_ms=int((time.monotonic() - triage_t0) * 1000),
        details={"items": len(triage_out.get("items", []))},
    )

    # 3. Deterministic Quality Gate
    rate = 0.0
    cov = 0.0
    if suites:
        rate = 100 * passed / total if total else 0.0
        cov_file = OUT / "coverage.json"
        cov = json.loads(cov_file.read_text(encoding="utf-8"))["totals"]["percent_covered"] if cov_file.exists() else 0.0
        if rate < MIN_PASS_RATE:
            blockers.append(f"pass rate {rate:.0f}% < {MIN_PASS_RATE}%")
        if cov < MIN_COVERAGE:
            blockers.append(f"coverage {cov:.0f}% < {MIN_COVERAGE}%")
    elif files is None or any(not f.startswith("docs/") for f in files):
        blockers.append("code changed but no tests were run")

    result = {
        "gate_version": GATE_VERSION,
        "result": "FAIL" if blockers else "PASS",
        "blockers": blockers,
        "metrics": {
            "pass_rate": round(rate, 2),
            "coverage": round(cov, 2),
            "critical_vulnerabilities": sec_report.critical_count,
            "high_vulnerabilities": sec_report.high_count,
        },
        "changed_files": files,
        "suites": suites,
    }
    (OUT / "gate.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    write_audit_event(
        OUT,
        action="pipeline:gate",
        status=result["result"],
        duration_ms=int((time.monotonic() - pipeline_start) * 1000),
        details={"blockers": blockers},
    )
    print(json.dumps(result, indent=2))
    sys.exit(1 if blockers else 0)


if __name__ == "__main__":
    main()
