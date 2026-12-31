"""Unified QA Agent Platform — single-application backend orchestrating all 8 QA agents."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, Header, HTTPException, Response, UploadFile
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auth

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
FILES_DIR = WORKSPACE_ROOT / "cicd-orchestrator-security-agent"
PLATFORM_DIR = Path(__file__).resolve().parent
RUNS_DIR = WORKSPACE_ROOT / "evidence" / "platform_runs"
PROJECTS_DIR = WORKSPACE_ROOT / "evidence" / "uploaded_projects"

for p in (FILES_DIR,):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

sys.path.insert(0, str(PLATFORM_DIR))
import ai  # noqa: E402
import store  # noqa: E402
import orchestrator as ci_orch  # noqa: E402
from security_agent import run_security_checks  # noqa: E402
from unified_pipeline import (  # noqa: E402
    run_api_agent_stage,
    run_defect_triage_stage,
    run_test_data_stage,
)

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")

app = FastAPI(title="Unified QA Agent Platform", version="1.0.0")

_RUNS: dict[str, dict[str, Any]] = {}
_EVENTS: dict[str, list[dict[str, Any]]] = {}
_LOCK = threading.Lock()
HISTORY_DB = RUNS_DIR / "history.db"
_RUNS.update(store.load(HISTORY_DB))
for _run in _RUNS.values():
    if _run.get("status") == "running":  # the server stopped mid-run
        _run["status"] = "failed"


def _save(run_id: str) -> None:
    with _LOCK:
        store.save(HISTORY_DB, _RUNS[run_id])


def _check_reviewer(key: str | None) -> None:
    expected = os.getenv("QA_APPROVAL_KEY")
    if expected and not hmac.compare_digest((key or "").encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="A valid approval key is required")

DEMO_OPENAPI_SPEC = """
openapi: 3.0.3
info:
  title: Platform Self-Check API
  version: 1.0.0
paths:
  /api/health:
    get:
      responses:
        "200":
          description: Healthy
"""


class PipelineRunRequest(BaseModel):
    project_mode: str = Field(default="self_demo", description="self_demo | upload_folder | upload_zip | local_path | git_url")
    project_id: str | None = None
    project_path: str | None = None
    git_url: str | None = None
    requirement_text: str = Field(
        default="Users can register, log in, and place orders with validated amounts and masked PII."
    )
    record_count: int = Field(default=5, ge=1, le=500)
    run_security: bool = True
    run_test_data: bool = True
    run_ui_agent: bool = False
    run_api_agent: bool = True
    run_project_tests: bool = True
    dast_url: str | None = None
    openapi_spec: str | None = None
    api_base_url: str | None = None
    approval_level: str = Field(
        default="act_with_approval",
        description="observe_only | recommend | act_in_sandbox | act_with_approval",
    )
    simulate_failure: bool = False


class GitCloneRequest(BaseModel):
    git_url: str


class LocalPathRequest(BaseModel):
    project_path: str


def _inspect_project(project_dir: Path) -> dict[str, Any]:
    """Fast single-pass project stack detector that skips heavy/ignored directories."""
    if not project_dir.is_dir():
        return {"exists": False}

    has_python = False
    has_node = False
    has_pytest = False
    node_roots: list[Path] = []
    pytest_roots: list[Path] = []
    python_roots: list[Path] = []
    openapi_files: list[str] = []
    sql_files: list[str] = []
    file_count = 0

    openapi_names = {"openapi.yaml", "openapi.yml", "openapi.json", "swagger.yaml", "swagger.json"}
    sql_exts = {".sql", ".ddl", ".dml"}

    for root, dirs, files in os.walk(project_dir):
        dirs[:] = [d for d in dirs if d not in _IGNORED_FOLDER_PARTS]
        rel_root = Path(root).relative_to(project_dir)
        for fname in files:
            file_count += 1
            fl = fname.lower()
            if fl in ("requirements.txt", "pyproject.toml") or fl.endswith(".py"):
                has_python = True
                if fl in ("requirements.txt", "pyproject.toml"):
                    python_roots.append(rel_root)
            if fl == "package.json":
                has_node = True
                node_roots.append(rel_root)
            if (fl.startswith("test_") and fl.endswith(".py")) or fl.endswith("_test.py"):
                has_pytest = True
                pytest_roots.append(rel_root)
            if fl in openapi_names and len(openapi_files) < 5:
                openapi_files.append(str(rel_root / fname).replace("\\", "/"))
            if Path(fl).suffix in sql_exts and len(sql_files) < 10:
                sql_files.append(str(rel_root / fname).replace("\\", "/"))

    detected_modes: list[str] = []
    if has_python:
        detected_modes.append("python")
    if has_node:
        detected_modes.append("nodejs")
    if openapi_files:
        detected_modes.append("openapi")
    if sql_files:
        detected_modes.append("sql_etl")

    def _shallowest(roots: list[Path]) -> str | None:
        if not roots:
            return None
        best = min(roots, key=lambda r: (len(r.parts) if str(r) != "." else 0, str(r)))
        return "." if str(best) == "." else str(best).replace("\\", "/")

    return {
        "exists": True,
        "path": str(project_dir),
        "file_count": file_count,
        "detected_modes": detected_modes or ["generic"],
        "has_pytest": has_pytest,
        "has_node": has_node,
        "node_root": _shallowest(node_roots),
        "pytest_root": _shallowest(python_roots) or ("." if has_pytest else None),
        "python_root": _shallowest(python_roots),
        "openapi_files": openapi_files,
        "sql_files": sql_files,
    }


def _normalize_git_url(raw_url: str) -> tuple[str, str | None]:
    """Normalize GitHub/GitLab URLs (handling trailing slashes and /tree/<branch>)."""
    url = raw_url.strip().rstrip("/")
    if not (url.startswith("https://") or url.startswith("http://")):
        raise ValueError("Only http(s) Git URLs are supported")
    branch: str | None = None
    if "github.com/" in url and "/tree/" in url:
        base, branch_part = url.split("/tree/", 1)
        url = base
        branch = branch_part.split("/", 1)[0] or None
    return url, branch


def _clone_repo_to_store(raw_url: str) -> tuple[str, Path]:
    """Fast shallow-clone (with URL cache) into PROJECTS_DIR and return (project_id, dest_path)."""
    url, branch = _normalize_git_url(raw_url)
    cache_key = hashlib.sha1(f"{url}#{branch or ''}".encode("utf-8")).hexdigest()[:10]
    # Always a fresh copy: a cached clone could hide new commits.
    project_id = f"git-{cache_key}-{uuid.uuid4().hex[:6]}"
    dest = (PROJECTS_DIR / project_id).resolve()
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}

    cmd = ["git", "clone", "--depth", "1", "--single-branch"]
    if branch:
        cmd.extend(["--branch", branch])
    cmd.extend([url, str(dest)])
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        shutil.rmtree(dest, ignore_errors=True)
        err = (proc.stderr or proc.stdout or "Unknown git error").strip()
        low = err.lower()
        if "repository not found" in low or "not found" in low or "authentication failed" in low or "could not read username" in low:
            raise ValueError(
                "Git clone failed: repository not found or private. Check the URL is correct; "
                "if the repository is private, make it public or upload a ZIP/folder instead. "
                f"({url})"
            )
        if branch and ("remote branch" in low or "not found in upstream" in low):
            raise ValueError(f"Git clone failed: branch '{branch}' was not found in {url}. Check the branch name.")
        raise ValueError(f"Git clone failed: {err[:400]}")
    return project_id, dest


def _resolve_local_path(raw_path: str) -> Path:
    """Clean quotes/whitespace and resolve a local directory path."""
    cleaned = raw_path.strip().strip('"').strip("'")
    if not cleaned:
        raise ValueError("Local project path is empty")
    p = Path(cleaned).expanduser().resolve()
    if not p.is_dir():
        raise ValueError(f"Local project path not found: {cleaned}")
    return p


def _resolve_project_dir(req: PipelineRunRequest) -> tuple[Path, dict[str, Any]]:
    """Resolve the target project directory from project_mode."""
    if req.project_mode in ("upload_zip", "upload_folder"):
        if not req.project_id:
            # No project uploaded fallback to self_demo mode
            req.project_mode = "self_demo"
        p = (PROJECTS_DIR / req.project_id).resolve() if req.project_id else PLATFORM_DIR
        if req.project_id and p.is_dir() and PROJECTS_DIR.resolve() in p.parents:
            return p, _inspect_project(p)
        # Fall back to self_demo if no valid project dir found
        req.project_mode = "self_demo"

    if req.project_mode == "local_path":
        if not req.project_path:
            raise ValueError("Please enter a local project folder path.")
        p = _resolve_local_path(req.project_path)
        return p, _inspect_project(p)

    if req.project_mode == "git_url":
        if req.git_url:
            _, p = _clone_repo_to_store(req.git_url)
            return p, _inspect_project(p)
        if req.project_id:
            p = (PROJECTS_DIR / req.project_id).resolve()
            if p.is_dir() and PROJECTS_DIR.resolve() in p.parents:
                return p, _inspect_project(p)
        raise ValueError("Please enter a Git repository URL.")

    return PLATFORM_DIR, _inspect_project(PLATFORM_DIR)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _emit(run_id: str, stage: str, status: str, message: str, data: Any = None) -> None:
    event = {
        "timestamp": _now_iso(),
        "stage": stage,
        "status": status,
        "message": message,
        "data": data,
    }
    with _LOCK:
        _EVENTS.setdefault(run_id, []).append(event)
        if run_id in _RUNS:
            _RUNS[run_id]["stages"][stage] = {"status": status, "message": message}
            _RUNS[run_id]["updated_at"] = event["timestamp"]
    if stage == "gate" and run_id in _RUNS:
        _save(run_id)


def _audit(out_dir: Path, action: str, status: str, scope: str, duration_ms: int = 0, details: dict | None = None) -> None:
    ci_orch.write_audit_event(
        out_dir,
        action=action,
        status=status,
        scope=scope,
        duration_ms=duration_ms,
        details=details or {},
    )


def _run_requirement_analysis(requirement_text: str) -> dict[str, Any]:
    """Lightweight deterministic requirement & test-design analysis (works offline without OpenAI key)."""
    words = [w.strip(".,;:!?") for w in requirement_text.split() if len(w.strip(".,;:!?")) > 3]
    keywords = list(dict.fromkeys(w.lower() for w in words))[:8]
    scenarios = [
        {"id": "TS-01", "type": "Happy Path", "title": f"Verify valid flow for: {requirement_text[:80]}"},
        {"id": "TS-02", "type": "Negative", "title": "Reject malformed inputs, missing required fields, and invalid types"},
        {"id": "TS-03", "type": "Boundary", "title": "Verify min/max lengths, numeric edges, and date boundaries"},
        {"id": "TS-04", "type": "Security", "title": "Enforce auth, input sanitization, and PII masking"},
    ]
    ai_scenarios = ai.scenarios(requirement_text)
    scenarios = ai_scenarios or scenarios
    return {
        "mode": "ai" if ai_scenarios else "built_in_template",
        "requirement_summary": requirement_text,
        "extracted_entities": keywords,
        "gaps_and_questions": [
            "Confirm exact rate-limit and lock-out thresholds for invalid attempts.",
            "Confirm retention window before post-test data cleanup.",
        ],
        "scenarios": scenarios,
    }


def _build_plain_summary(status: str, artifacts: dict[str, Any]) -> dict[str, Any]:
    """Translate technical agent outputs into plain-English cards and clear problem descriptions."""
    gate = artifacts.get("gate", {})
    blockers = gate.get("blockers", [])
    req_design = artifacts.get("requirement_design")
    td = artifacts.get("test_data", {}).get("data", {}).get("summary")
    sec = artifacts.get("security")
    api = artifacts.get("api_agent", {}).get("summary") if artifacts.get("api_agent") else None
    ui = artifacts.get("ui_agent")
    proj_tests = artifacts.get("project_tests")
    triage = artifacts.get("defect_triage", {})

    if status == "approved":
        verdict, tone, headline = "APPROVED FOR RELEASE", "ok", "All checks passed and a human reviewer approved this release."
    elif status == "rejected":
        verdict, tone, headline = "RELEASE REJECTED", "err", "A human reviewer rejected this release."
    elif status == "stopped":
        verdict, tone, headline = "STOPPED", "err", "The pipeline was halted by the Emergency Stop switch."
    elif gate.get("result") == "PASS":
        verdict, tone, headline = "READY FOR APPROVAL", "warn", "All automated checks passed. A human reviewer just needs to approve the release."
    else:
        verdict, tone, headline = "DO NOT RELEASE", "err", f"{len(blockers) or 1} issue(s) must be fixed before this can be released."

    cards: list[dict[str, str]] = []
    if req_design:
        cards.append({
            "agent": "Requirement & Test Design",
            "status": "Done",
            "tone": "ok",
            "summary": f"Reviewed your requirement and prepared {len(req_design.get('scenarios', []))} test scenarios (happy path, invalid inputs, edge cases, and security).",
        })
    if td:
        cards.append({
            "agent": "Test Data",
            "status": "Done",
            "tone": "ok",
            "summary": (
                f"Created {td.get('valid_rows', 0)} realistic test records, plus {td.get('invalid_cases', 0)} negative "
                f"and {td.get('boundary_cases', 0)} edge-case tests. Hid {td.get('pii_values_masked', 0)} personal/sensitive values."
            ),
        })
    if sec:
        crit = sec.get("critical_count", 0)
        high = sec.get("high_count", 0)
        med = sec.get("medium_count", 0)
        if crit > 0:
            s_msg = f"Found {crit} critical security issue(s) that block release."
            s_tone, s_stat = "err", "Blocked"
        elif sec.get("not_checked"):
            s_msg = "Not fully checked. Did not run: " + ", ".join(sec["not_checked"])
            s_tone, s_stat = "warn", "Not checked"
        elif high > 0 or med > 0:
            s_msg = f"No critical issues found ({high} high / {med} medium advisory notes)."
            s_tone, s_stat = "warn", "Advisory"
        else:
            s_msg = "No security vulnerabilities, leaked passwords, or unsafe settings were found."
            s_tone, s_stat = "ok", "Passed"
        cards.append({"agent": "Security Check", "status": s_stat, "tone": s_tone, "summary": s_msg})
    if api:
        if api.get("all_passed"):
            a_msg = f"All {api.get('total_cases', 0)} API checks responded correctly with valid data."
            a_tone, a_stat = "ok", "Passed"
        else:
            a_msg = f"{api.get('failed_cases', 0)} of {api.get('total_cases', 0)} API checks failed."
            a_tone, a_stat = "err", "Failed"
        cards.append({"agent": "API Checks", "status": a_stat, "tone": a_tone, "summary": a_msg})
    if ui:
        u_ok = ui.get("exit_code") == 0
        cards.append({
            "agent": "UI, Visual & Accessibility",
            "status": "Passed" if u_ok else "Failed",
            "tone": "ok" if u_ok else "err",
            "summary": "Screens, layouts, keyboard navigation, and accessibility checks all passed." if u_ok else "One or more visual, layout, or accessibility checks failed.",
        })
    if proj_tests:
        p_ok = proj_tests.get("passed")
        cards.append({
            "agent": "Project Test Suite",
            "status": "Passed" if p_ok else "Failed",
            "tone": "ok" if p_ok else "err",
            "summary": "All automated tests inside your uploaded project passed." if p_ok else "Some automated tests inside your uploaded project failed.",
        })

    problems: list[dict[str, str]] = []
    if sec:
        for f in sec.get("findings", []):
            sev = f.get("severity", "medium")
            if sev in ("critical", "high"):
                loc = f.get("location") or "project files"
                cat = f.get("category", "security")
                if cat == "secrets":
                    advice = f"Remove the hardcoded password/key from {loc} and load it from an environment variable instead."
                elif cat == "config":
                    advice = f"Update the unsafe setting in {loc} before deploying."
                elif cat == "dast":
                    advice = f"Fix the live server security issue at {loc}."
                else:
                    advice = f"Review and fix the {cat} finding in {loc}."
                problems.append({
                    "title": f"Security issue in {loc}",
                    "urgency": sev.upper(),
                    "what_happened": f.get("message", "Security check flagged a risk."),
                    "owner": "Security / Engineering",
                    "next_step": advice,
                })

    for item in triage.get("items", []):
        if item.get("failure_category") == "security_issue":
            continue
        problems.append({
            "title": f"Test failed: {item.get('test_name', 'Unknown test')}",
            "urgency": str(item.get("priority", "medium")).upper(),
            "what_happened": item.get("review_reason") or item.get("cluster_summary") or "A test did not pass.",
            "owner": item.get("suggested_owner", "Application team"),
            "next_step": f"Assign to {item.get('suggested_owner', 'Application team')} to investigate and re-run.",
        })

    if not problems and blockers:
        for b in blockers:
            problems.append({
                "title": "Run blocked",
                "urgency": "HIGH",
                "what_happened": b,
                "owner": "Run configuration",
                "next_step": "Fix the source or configuration in New run and try again.",
            })

    return {
        "verdict": verdict,
        "verdict_tone": tone,
        "headline": headline,
        "agent_cards": cards,
        "problems": problems,
    }


def _execute_pipeline(run_id: str, req: PipelineRunRequest) -> None:
    out_dir = RUNS_DIR / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    t_pipeline = time.monotonic()

    _audit(out_dir, "pipeline:start", "RUNNING", "platform", details=req.model_dump())

    if ci_orch.is_emergency_stopped(RUNS_DIR) or ci_orch.is_emergency_stopped(out_dir):
        stop_msg = "Emergency stop is active. Click 'Allow runs again' in the top bar before starting a new run."
        stop_gate = {
            "gate_version": ci_orch.GATE_VERSION,
            "result": "FAIL",
            "blockers": [stop_msg],
            "critical_vulnerabilities": 0,
            "human_release_approval": "blocked",
        }
        stop_artifacts = {
            "gate": stop_gate,
            "plain_summary": _build_plain_summary("stopped", {"gate": stop_gate}),
        }
        _audit(out_dir, "pipeline:emergency_stop", "STOPPED", "platform")
        with _LOCK:
            _RUNS[run_id]["artifacts"] = stop_artifacts
            _RUNS[run_id]["status"] = "stopped"
            _RUNS[run_id]["completed_at"] = _now_iso()
        _emit(run_id, "gate", "failed", stop_msg, stop_gate)
        return

    blockers: list[str] = []
    failures: list[dict[str, Any]] = []
    artifacts: dict[str, Any] = {}

    try:
        _run_pipeline_stages(run_id, req, out_dir, t_pipeline, blockers, failures, artifacts)
    except Exception as exc:
        err_msg = f"Unexpected pipeline error: {exc}"
        err_gate = {
            "gate_version": ci_orch.GATE_VERSION,
            "result": "FAIL",
            "blockers": [err_msg],
            "critical_vulnerabilities": 0,
            "human_release_approval": "blocked",
        }
        artifacts["gate"] = err_gate
        artifacts["plain_summary"] = _build_plain_summary("failed", artifacts)
        _audit(out_dir, "pipeline:error", "FAIL", "platform", int((time.monotonic() - t_pipeline) * 1000), {"error": str(exc)})
        with _LOCK:
            _RUNS[run_id]["artifacts"] = artifacts
            _RUNS[run_id]["status"] = "failed"
            _RUNS[run_id]["completed_at"] = _now_iso()
            _RUNS[run_id]["duration_ms"] = int((time.monotonic() - t_pipeline) * 1000)
        _emit(run_id, "gate", "failed", err_msg, err_gate)


def _run_pipeline_stages(
    run_id: str,
    req: PipelineRunRequest,
    out_dir: Path,
    t_pipeline: float,
    blockers: list[str],
    failures: list[dict[str, Any]],
    artifacts: dict[str, Any],
) -> None:

    try:
        target_dir, project_info = _resolve_project_dir(req)
    except ValueError as exc:
        err_msg = str(exc)
        err_gate = {
            "gate_version": ci_orch.GATE_VERSION,
            "result": "FAIL",
            "blockers": [err_msg],
            "critical_vulnerabilities": 0,
            "human_release_approval": "blocked",
        }
        artifacts["gate"] = err_gate
        artifacts["plain_summary"] = _build_plain_summary("failed", artifacts)
        with _LOCK:
            _RUNS[run_id]["artifacts"] = artifacts
            _RUNS[run_id]["status"] = "failed"
            _RUNS[run_id]["completed_at"] = _now_iso()
        _emit(run_id, "gate", "failed", err_msg, err_gate)
        return
    artifacts["project"] = project_info
    unchecked: list[str] = []  # anything here blocks approval
    warnings: list[str] = []  # optional/skipped checks: reported, never block the gate
    api_not_applicable = False
    ui_not_applicable = False
    own = target_dir != PLATFORM_DIR

    # 1. Requirement Analysis & Test Design Agent
    _emit(run_id, "requirement_design", "running", "Analyzing requirement and designing test scenarios...")
    t0 = time.monotonic()
    req_design = _run_requirement_analysis(req.requirement_text)
    (out_dir / "requirement_design.json").write_text(json.dumps(req_design, indent=2), encoding="utf-8")
    artifacts["requirement_design"] = req_design
    _audit(out_dir, "agent:requirement_design", "PASS", "requirement_design", int((time.monotonic() - t0) * 1000))
    _emit(run_id, "requirement_design", "passed", f"Designed {len(req_design['scenarios'])} test scenarios.", req_design)

    # 2. Test Data Agent
    if req.run_test_data and not ci_orch.is_emergency_stopped(out_dir):
        _emit(run_id, "test_data", "running", "Generating valid, invalid, boundary, and combinational datasets...")
        t0 = time.monotonic()
        td = run_test_data_stage(out_dir, workspace_root=WORKSPACE_ROOT, record_count=req.record_count)
        artifacts["test_data"] = td
        _audit(out_dir, "agent:test_data", str(td.get("status", "completed")).upper(), "test_data", int((time.monotonic() - t0) * 1000))
        td_ok = td.get("status") == "completed"
        if not td_ok:
            unchecked.append(f"test data: {td.get('reason') or td.get('status')}")
        _emit(run_id, "test_data", "passed" if td_ok else "not_checked", td.get("summary") or td.get("reason") or "Test data was not generated.", td.get("data", {}).get("summary"))
    else:
        _emit(run_id, "test_data", "skipped", "Test Data Agent skipped.")

    # 3. Security Agent
    sec_dict: dict[str, Any] = {"status": "PASS", "critical_count": 0, "high_count": 0, "findings": [], "checks_run": {}}
    if req.run_security and not ci_orch.is_emergency_stopped(out_dir):
        _emit(run_id, "security", "running", "Running SAST, DAST, dependency, secret, and config checks...")
        t0 = time.monotonic()
        sec_report = run_security_checks(target_dir, dast_url=req.dast_url, env=ci_orch.scoped_env(), timeout=120)
        sec_dict = sec_report.to_dict()
        (out_dir / "security_report.json").write_text(json.dumps(sec_dict, indent=2), encoding="utf-8")
        artifacts["security"] = sec_dict
        ran = sec_dict["checks_run"]
        missing = []
        if ran.get("secrets_gitleaks") not in ("pass", "fail"):
            missing.append("gitleaks")
        if ran.get("sast") != "ran":
            missing.append("semgrep")
        if ran.get("dependencies") not in ("ran", "skipped_no_requirements"):
            missing.append("pip-audit")
        dast_missing = bool(req.dast_url and ran.get("dast") != "ran")
        if dast_missing:
            missing.append("live site scan")
        sec_dict["not_checked"] = missing
        optional_missing = [m for m in missing if m != "live site scan"]
        if optional_missing:
            warnings.append(
                "optional security tools not installed, built-in checks still ran: "
                + ", ".join(optional_missing)
                + " (install them for deeper scans)"
            )
        if dast_missing:
            unchecked.append("security: live site scan did not run for the URL you provided")
        _audit(out_dir, "agent:security", sec_dict["status"], "security", int((time.monotonic() - t0) * 1000))
        if sec_dict["status"] != "PASS":
            blockers.append(f"security: {sec_dict['critical_count']} critical finding(s)")
            for f in sec_dict["findings"]:
                if f.get("severity") == "critical":
                    failures.append({
                        "id": f"SEC-{len(failures) + 1}",
                        "name": f"{f.get('tool')}:{f.get('location') or 'security'}",
                        "category": "security_issue",
                        "severity": "critical",
                        "explanation": f.get("message", ""),
                        "group_key": f"sec-{f.get('category')}",
                    })
            _emit(run_id, "security", "failed", f"{sec_dict['critical_count']} critical vulnerability(s) found.", sec_dict)
        elif missing:
            _emit(run_id, "security", "not_checked", "Did not run: " + ", ".join(missing), sec_dict)
        else:
            _emit(run_id, "security", "passed", "0 critical vulnerabilities.", sec_dict)
    else:
        warnings.append("security check was skipped (toggle off)")
        _emit(run_id, "security", "skipped", "Security Agent skipped.")

    # 4. API Testing Agent (self-tests against platform ASGI app if no external URL given)
    has_spec = bool(req.openapi_spec or project_info.get("openapi_files"))
    api_needs_url = req.run_api_agent and own and not req.api_base_url
    if api_needs_url:
        if has_spec:
            unchecked.append("API tests: enter the address of your running API")
            _emit(run_id, "api_agent", "not_checked", "Enter the address of your running API.")
        else:
            api_not_applicable = True
            warnings.append("API checks skipped: no OpenAPI file in this project")
            _emit(run_id, "api_agent", "skipped", "No OpenAPI file in this project.")
    elif req.run_api_agent and not ci_orch.is_emergency_stopped(out_dir):
        _emit(run_id, "api_agent", "running", "Executing OpenAPI contract & flow tests...")
        t0 = time.monotonic()
        import httpx
        spec_text = req.openapi_spec
        if not spec_text and project_info.get("openapi_files"):
            spec_text = (target_dir / project_info["openapi_files"][0]).read_text(encoding="utf-8", errors="ignore")
        spec_text = spec_text or DEMO_OPENAPI_SPEC
        base_url = req.api_base_url or "https://platform.local"
        transport = None if req.api_base_url else httpx.ASGITransport(app=app)
        api_rep = run_api_agent_stage(
            out_dir,
            workspace_root=WORKSPACE_ROOT,
            openapi_spec=spec_text,
            base_url=base_url,
            transport=transport,
        )
        artifacts["api_agent"] = api_rep
        passed_api = bool(api_rep and api_rep.get("summary", {}).get("all_passed", False))
        _audit(out_dir, "agent:api", "PASS" if passed_api else "FAIL", "api_agent", int((time.monotonic() - t0) * 1000))
        if not passed_api:
            blockers.append("broken API tests/contracts")
            failures.append({
                "id": "API-1",
                "name": "api_agent:contract_suite",
                "category": "integration_failure",
                "severity": "high",
                "explanation": "API contract or assertion failed.",
                "group_key": "api-contract",
            })
            _emit(run_id, "api_agent", "failed", "API contract checks failed.", api_rep)
        else:
            s = api_rep["summary"]
            _emit(run_id, "api_agent", "passed", f"{s['passed_cases']}/{s['total_cases']} API cases passed.", s)
    else:
        api_not_applicable = True
        _emit(run_id, "api_agent", "skipped", "API Agent skipped.")

    # 5. UI, Visual & Accessibility Agents (Playwright)
    if req.run_ui_agent and own:
        ui_not_applicable = True
        warnings.append("UI checks skipped: the bundled suite does not test uploaded projects yet")
        _emit(run_id, "ui_agent", "not_checked", "The bundled UI suite does not test your project yet.")
    elif req.run_ui_agent and not ci_orch.is_emergency_stopped(out_dir):
        _emit(run_id, "ui_agent", "running", "Running Playwright UI, Visual & Accessibility tests...")
        t0 = time.monotonic()
        pw_dir = WORKSPACE_ROOT / "ui-visual-accessibility-agent" / "agentic-ai"
        if (pw_dir / "test" / "agents.test.js").is_file() and shutil.which("node"):
            proc = subprocess.run(
                ["node", "--test", "test/agents.test.js"],
                cwd=str(pw_dir),
                env=ci_orch.scoped_env(),
                capture_output=True,
                text=True,
                timeout=120,
            )
            ui_ok = proc.returncode == 0
            log = proc.stdout + proc.stderr
            setup_error = not ui_ok and ("ERR_MODULE_NOT_FOUND" in log or "Executable doesn't exist" in log)
            ui_summary = {"exit_code": proc.returncode, "output_tail": (proc.stdout + proc.stderr)[-800:]}
            artifacts["ui_agent"] = ui_summary
            _audit(out_dir, "agent:ui_visual_a11y", "PASS" if ui_ok else "FAIL", "ui_agent", int((time.monotonic() - t0) * 1000))
            if setup_error:
                ui_not_applicable = True
                warnings.append("UI checks skipped: run npm install and npx playwright install to enable them")
                _emit(run_id, "ui_agent", "not_checked", "Setup error: Playwright is not installed.", ui_summary)
            elif not ui_ok:
                blockers.append("UI/Visual/A11y tests failed")
                failures.append({
                    "id": "UI-1",
                    "name": "playwright:ui_visual_a11y",
                    "category": "ui_failure",
                    "severity": "high",
                    "explanation": "Playwright UI/Visual/Accessibility suite failed.",
                    "group_key": "ui-failure",
                })
                _emit(run_id, "ui_agent", "failed", "Playwright UI/Visual/A11y failed.", ui_summary)
            else:
                _emit(run_id, "ui_agent", "passed", "UI, Visual & Accessibility checks passed.", ui_summary)
        else:
            ui_not_applicable = True
            warnings.append("UI checks skipped: Node.js or the Playwright agent is missing")
            _emit(run_id, "ui_agent", "not_checked", "Playwright agent or Node.js not available.")
    else:
        ui_not_applicable = True
        _emit(run_id, "ui_agent", "skipped", "UI/Visual/A11y Agent skipped (toggle on to run Chromium suite).")

    # 5b. Uploaded / Selected Project's Own Test Suite (pytest or Node.js)
    if req.run_project_tests and target_dir != PLATFORM_DIR and (project_info.get("has_pytest") or project_info.get("has_node")) and not ci_orch.is_emergency_stopped(out_dir):
        t0 = time.monotonic()
        if project_info.get("has_pytest"):
            pytest_cwd = target_dir / (project_info.get("pytest_root") or ".")
            proj_env = ci_orch.scoped_env()
            proj_env["PYTHONPATH"] = str(pytest_cwd) + os.pathsep + proj_env.get("PYTHONPATH", "")
            proj_proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-q"],
                cwd=str(pytest_cwd),
                env=proj_env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            proj_ok = proj_proc.returncode == 0
            artifacts["project_tests"] = {
                "runner": "pytest",
                "exit_code": proj_proc.returncode,
                "passed": proj_ok,
                "output": (proj_proc.stdout + proj_proc.stderr)[-1500:],
            }
            _audit(out_dir, "agent:project_tests", "PASS" if proj_ok else "FAIL", "project_tests", int((time.monotonic() - t0) * 1000))
            if proj_proc.returncode not in (0, 1) or "No module named pytest" in proj_proc.stderr:
                unchecked.append(f"project tests could not run (pytest exit code {proj_proc.returncode})")
            elif not proj_ok:
                blockers.append("project pytest suite failed")
                failures.append({
                    "id": "PROJ-TEST-1",
                    "name": f"pytest:{target_dir.name}",
                    "category": "application_defect",
                    "severity": "high",
                    "explanation": artifacts["project_tests"]["output"][-400:],
                    "group_key": "project-pytest",
                })
        elif project_info.get("has_node") and shutil.which("node"):
            node_dir = target_dir / (project_info.get("node_root") or ".")
            has_test_script = False
            try:
                pkg = json.loads((node_dir / "package.json").read_text(encoding="utf-8"))
                has_test_script = bool((pkg.get("scripts") or {}).get("test"))
            except Exception:
                has_test_script = False
            has_tests = has_test_script or (node_dir / "test").is_dir() or (node_dir / "tests").is_dir()
            if not has_tests:
                warnings.append("project tests skipped: no test script or test folder found in the project")
            if has_tests and shutil.which("npm"):
                if not (node_dir / "node_modules").is_dir():
                    subprocess.run(
                        ["npm", "install", "--no-audit", "--no-fund"],
                        cwd=str(node_dir),
                        capture_output=True,
                        text=True,
                        timeout=180,
                        shell=(os.name == "nt"),
                    )
                proj_proc = subprocess.run(
                    ["npm", "test"],
                    cwd=str(node_dir),
                    env=ci_orch.scoped_env(),
                    capture_output=True,
                    text=True,
                    timeout=180,
                    shell=(os.name == "nt"),
                )
                proj_ok = proj_proc.returncode == 0
                artifacts["project_tests"] = {
                    "runner": "npm test",
                    "exit_code": proj_proc.returncode,
                    "passed": proj_ok,
                    "output": (proj_proc.stdout + proj_proc.stderr)[-1500:],
                }
                _audit(out_dir, "agent:project_tests", "PASS" if proj_ok else "FAIL", "project_tests", int((time.monotonic() - t0) * 1000))
                if not proj_ok:
                    blockers.append("project npm test suite failed")
                    failures.append({
                        "id": "PROJ-TEST-1",
                        "name": f"npm_test:{target_dir.name}",
                        "category": "application_defect",
                        "severity": "high",
                        "explanation": artifacts["project_tests"]["output"][-400:],
                        "group_key": "project-npm-test",
                    })

    if req.simulate_failure:
        failures.append({
            "id": "SIM-1",
            "name": "checkout_payment_flow",
            "category": "timeout",
            "severity": "high",
            "hypothesis": "Payment gateway timed out under load.",
            "explanation": "Simulated failure for Defect Triage verification.",
            "group_key": "sim-timeout",
        })
        blockers.append("simulated test failure")

    # 6. Defect Triage Agent (Slide 12: Fact vs. Hypothesis separation)
    _emit(run_id, "defect_triage", "running", "Triaging failures, clustering duplicates, separating Fact vs. Hypothesis...")
    t0 = time.monotonic()
    triage_out = run_defect_triage_stage(out_dir, failures, workspace_root=WORKSPACE_ROOT, build_id=run_id)
    failure_lookup = {f.get("id"): f for f in failures}
    for item in triage_out.get("items", []):
        src = failure_lookup.get(item.get("failure_finding_stable_id"), {})
        item["facts"] = [
            f"Test/Source: {item.get('test_name')}",
            f"Category: {item.get('failure_category')} · Severity: {item.get('severity')}",
            f"Cluster size: {item.get('cluster_size', 1)} related failure(s)",
            f"Evidence: {src.get('explanation') or 'Captured in run logs'}",
        ]
        item["hypothesis"] = (
            src.get("hypothesis")
            or f"Likely {item.get('failure_category', 'unknown').replace('_', ' ')} issue — route to {item.get('suggested_owner')}."
        )
    artifacts["defect_triage"] = triage_out
    _audit(out_dir, "agent:defect_triage", "PASS", "defect_triage", int((time.monotonic() - t0) * 1000))
    _emit(
        run_id,
        "defect_triage",
        "passed",
        triage_out.get("notes", "Triage complete."),
        {"items": len(triage_out.get("items", [])), "clusters": len(triage_out.get("clusters", []))},
    )

    # 7. Quality Gate (Slide 15: deterministic rules) & Human Release Approval (Slide 16)
    api_sum = (artifacts.get("api_agent") or {}).get("summary") or {}
    api_ok = True if (not req.run_api_agent or api_not_applicable) else bool(api_sum.get("all_passed", False))
    ui_info = artifacts.get("ui_agent") or {}
    ui_ok = True if (not req.run_ui_agent or ui_not_applicable) else (ui_info.get("exit_code") == 0)
    proj_tests = artifacts.get("project_tests")
    proj_ok = True if proj_tests is None else bool(proj_tests.get("passed"))

    gate_rules = [
        {
            "name": "Critical vulnerabilities",
            "target": "0",
            "actual": str(sec_dict.get("critical_count", 0)),
            "passed": sec_dict.get("critical_count", 0) == 0,
        },
        {
            "name": "API contracts",
            "target": "No broken contracts",
            "actual": "Skipped (not applicable)" if api_not_applicable else ("Not checked" if "api_agent" not in artifacts else ("Pass" if api_ok else "Failed")),
            "passed": api_ok,
        },
        {
            "name": "UI / Visual & A11y",
            "target": "No blocking issues",
            "actual": "Skipped (not applicable)" if ui_not_applicable else ("Not checked" if "ui_agent" not in artifacts else ("Pass" if ui_ok else "Failed")),
            "passed": ui_ok,
        },
        {
            "name": "Project test suite",
            "target": ">= 80% / Passing",
            "actual": "Not checked" if proj_tests is None else ("Pass" if proj_ok else "Failed"),
            "passed": proj_ok,
        },
    ]

    if own and (project_info.get("has_pytest") or project_info.get("has_node")) and proj_tests is None and req.run_project_tests:
        if not any("project tests skipped" in w for w in warnings):
            warnings.append("project tests were not run")
    checked_anything = bool(
        proj_tests is not None
        or "api_agent" in artifacts
        or "ui_agent" in artifacts
        or (req.run_security and "security" in artifacts)
        or req.run_test_data
    )
    if not checked_anything:
        unchecked.append("no tests were run")
    unchecked = list(dict.fromkeys(unchecked))
    warnings = list(dict.fromkeys(warnings))
    blockers.extend(f"NOT CHECKED: {u}" for u in unchecked)

    gate_pass = len(blockers) == 0
    gate = {
        "gate_version": ci_orch.GATE_VERSION,
        "result": "PASS" if gate_pass else "FAIL",
        "blockers": blockers,
        "warnings": warnings,
        "not_checked": unchecked,
        "approval_level": req.approval_level,
        "rules": gate_rules,
        "critical_vulnerabilities": sec_dict.get("critical_count", 0),
        "human_release_approval": "pending" if gate_pass else "blocked",
    }
    gate["ai_advice"] = ai.advice(blockers) if blockers else []
    (out_dir / "gate.json").write_text(json.dumps(gate, indent=2), encoding="utf-8")
    artifacts["gate"] = gate

    audit_lines = (out_dir / "audit_log.jsonl").read_text(encoding="utf-8").splitlines()
    artifacts["audit_log"] = [json.loads(line) for line in audit_lines if line.strip()]

    final_status = "awaiting_approval" if gate_pass else "failed"
    artifacts["plain_summary"] = _build_plain_summary(final_status, artifacts)

    with _LOCK:
        _RUNS[run_id]["artifacts"] = artifacts
        _RUNS[run_id]["status"] = final_status
        _RUNS[run_id]["completed_at"] = _now_iso()
        _RUNS[run_id]["duration_ms"] = int((time.monotonic() - t_pipeline) * 1000)

    _emit(
        run_id,
        "gate",
        "awaiting_approval" if gate_pass else "failed",
        "Quality Gate PASSED — awaiting human release approval." if gate_pass else f"Quality Gate FAILED: {', '.join(blockers)}",
        gate,
    )


app.middleware("http")(auth.guard)
app.include_router(auth.router)


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    html_file = WORKSPACE_ROOT / "index.html"
    if not html_file.is_file():
        raise HTTPException(status_code=404, detail="index.html not found")
    return HTMLResponse(html_file.read_text(encoding="utf-8"))


@app.get("/api/health")
def api_health() -> dict[str, Any]:
    return {"status": "ok", "service": "Unified QA Agent Platform", "emergency_stop": ci_orch.is_emergency_stopped(RUNS_DIR)}


@app.get("/api/agents")
def list_agents() -> dict[str, Any]:
    return {
        "agents": [
            {"id": "requirement_design", "name": "Requirement & Test Design Agent", "source": "requirement-and-test-design-agent"},
            {"id": "test_data", "name": "Test Data Agent", "source": "test-data-agent"},
            {"id": "security", "name": "Security Agent (SAST/DAST/Secrets/Deps)", "source": "cicd-orchestrator-security-agent/security_agent.py"},
            {"id": "api_agent", "name": "API Testing Agent", "source": "api-and-defect-triage-agents/api_test_agent"},
            {"id": "ui_agent", "name": "UI, Visual & Accessibility Agents", "source": "ui-visual-accessibility-agent"},
            {"id": "defect_triage", "name": "Defect Triage Agent", "source": "api-and-defect-triage-agents/defect_triage_agent"},
            {"id": "orchestrator", "name": "CI/CD Orchestrator & Quality Gate", "source": "cicd-orchestrator-security-agent/orchestrator.py"},
        ]
    }


@app.post("/api/runs")
def start_run(req: PipelineRunRequest) -> dict[str, Any]:
    run_id = uuid.uuid4().hex[:8]
    with _LOCK:
        _RUNS[run_id] = {
            "run_id": run_id,
            "status": "running",
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
            "request": req.model_dump(),
            "stages": {},
            "artifacts": {},
        }
        _EVENTS[run_id] = []

    thread = threading.Thread(target=_execute_pipeline, args=(run_id, req), daemon=True)
    thread.start()
    return {"run_id": run_id, "status": "running"}


@app.get("/api/runs")
def list_runs() -> dict[str, Any]:
    with _LOCK:
        items = [
            {
                "run_id": r["run_id"],
                "status": r["status"],
                "created_at": r["created_at"],
                "stages": r["stages"],
            }
            for r in reversed(list(_RUNS.values()))
        ]
    return {"runs": items}


@app.get("/api/runs/{run_id}")
def get_run(run_id: str) -> dict[str, Any]:
    with _LOCK:
        run = _RUNS.get(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    return run


@app.get("/api/runs/{run_id}/events")
async def stream_events(run_id: str):
    if run_id not in _RUNS:
        raise HTTPException(status_code=404, detail="Run not found")

    async def event_gen():
        cursor = 0
        while True:
            with _LOCK:
                events = _EVENTS.get(run_id, [])
                status = _RUNS.get(run_id, {}).get("status")
                batch = events[cursor:]
                cursor += len(batch)
            for ev in batch:
                yield f"data: {json.dumps(ev)}\n\n"
            if status in ("awaiting_approval", "approved", "rejected", "failed", "stopped") and cursor >= len(_EVENTS.get(run_id, [])):
                yield f"data: {json.dumps({'stage': 'done', 'status': status})}\n\n"
                break
            await asyncio.sleep(0.25)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


@app.post("/api/runs/{run_id}/approve-release")
def approve_release(run_id: str, x_approval_key: str | None = Header(default=None)) -> dict[str, Any]:
    _check_reviewer(x_approval_key)
    with _LOCK:
        run = _RUNS.get(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        if run["status"] != "awaiting_approval":
            raise HTTPException(status_code=400, detail=f"Cannot approve run in status '{run['status']}'")
        run["status"] = "approved"
        run["artifacts"]["gate"]["human_release_approval"] = "approved"
        run["artifacts"]["plain_summary"] = _build_plain_summary("approved", run["artifacts"])
    _audit(RUNS_DIR / run_id, "release:human_approve", "APPROVED", "release")
    _save(run_id)
    return {"run_id": run_id, "status": "approved"}


@app.post("/api/runs/{run_id}/reject-release")
def reject_release(run_id: str, x_approval_key: str | None = Header(default=None)) -> dict[str, Any]:
    _check_reviewer(x_approval_key)
    with _LOCK:
        run = _RUNS.get(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        if run["status"] != "awaiting_approval":
            raise HTTPException(status_code=400, detail=f"Cannot reject run in status '{run['status']}'")
        run["status"] = "rejected"
        if "gate" in run.get("artifacts", {}):
            run["artifacts"]["gate"]["human_release_approval"] = "rejected"
        run["artifacts"]["plain_summary"] = _build_plain_summary("rejected", run.get("artifacts", {}))
    _audit(RUNS_DIR / run_id, "release:human_reject", "REJECTED", "release")
    _save(run_id)
    return {"run_id": run_id, "status": "rejected"}


@app.post("/api/runs/{run_id}/cleanup")
def cleanup_run_data(run_id: str) -> dict[str, Any]:
    """Post-test cleanup (Slide 13/16): removes temporary run data files while keeping the audit log."""
    with _LOCK:
        run = _RUNS.get(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    out_dir = RUNS_DIR / run_id
    removed: list[str] = []
    if out_dir.is_dir():
        for fname in ("test_data.json", "api_agent_report.json", "requirement_design.json", "security_report.json", "defect_triage.json"):
            fpath = out_dir / fname
            if fpath.is_file():
                fpath.unlink()
                removed.append(fname)
    _audit(out_dir, "pipeline:cleanup", "CLEANED", "cleanup", details={"removed_files": removed})
    with _LOCK:
        run["cleaned_up"] = True
        run["cleaned_up_files"] = removed
    return {"run_id": run_id, "cleaned_up": True, "removed_files": removed}


_IGNORED_FOLDER_PARTS = {"node_modules", ".git", "__pycache__", "venv", ".venv", ".pytest_cache", "dist", "build"}


@app.post("/api/projects/upload-folder")
async def upload_project_folder(
    files: list[UploadFile] = File(...),
    relative_paths: list[str] = Form(default=[]),
) -> dict[str, Any]:
    """Upload a project folder preserving directory structure (skips heavy/ignored dirs)."""
    if not files:
        raise HTTPException(status_code=400, detail="No files received from folder upload")

    project_id = f"folder-{uuid.uuid4().hex[:8]}"
    dest = (PROJECTS_DIR / project_id).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    saved_count = 0

    try:
        for idx, upload in enumerate(files):
            raw_rel = relative_paths[idx] if idx < len(relative_paths) and relative_paths[idx] else (upload.filename or "")
            rel = raw_rel.replace("\\", "/").lstrip("/")
            if not rel:
                continue
            parts = [pt for pt in rel.split("/") if pt and pt != "."]
            if not parts or any(pt == ".." for pt in parts):
                raise HTTPException(status_code=400, detail=f"Unsafe relative path: {raw_rel}")
            if any(pt in _IGNORED_FOLDER_PARTS for pt in parts):
                continue

            target = (dest / Path(*parts)).resolve()
            if dest != target and dest not in target.parents:
                raise HTTPException(status_code=400, detail=f"Unsafe path outside project root: {raw_rel}")

            target.parent.mkdir(parents=True, exist_ok=True)
            content = await upload.read()
            target.write_bytes(content)
            saved_count += 1
    except HTTPException:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(dest, ignore_errors=True)
        raise HTTPException(status_code=400, detail=f"Folder upload failed: {exc}") from exc

    if saved_count == 0:
        shutil.rmtree(dest, ignore_errors=True)
        raise HTTPException(status_code=400, detail="No usable files found after filtering ignored directories")

    entries = list(dest.iterdir())
    inspect_root = entries[0] if len(entries) == 1 and entries[0].is_dir() else dest
    info = _inspect_project(inspect_root)
    return {
        "project_id": str(inspect_root.relative_to(PROJECTS_DIR)).replace("\\", "/"),
        "project_info": info,
        "file_count": saved_count,
    }


_ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 180">'
    '<rect width="180" height="180" rx="36" fill="#0f5a4c"/>'
    '<path d="M52 92l26 26 50-56" fill="none" stroke="#fff" stroke-width="16" '
    'stroke-linecap="round" stroke-linejoin="round"/></svg>'
)


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/favicon.svg", include_in_schema=False)
@app.get("/apple-touch-icon.svg", include_in_schema=False)
def icon_svg() -> Response:
    return Response(content=_ICON_SVG, media_type="image/svg+xml")


@app.get("/apple-touch-icon.png", include_in_schema=False)
@app.get("/apple-touch-icon-precomposed.png", include_in_schema=False)
def apple_touch_icon_png() -> Response:
    # Safari auto-requests these paths; the real icon is the SVG linked in <head>.
    return Response(status_code=204)


@app.post("/api/projects/upload")
async def upload_project_zip(file: UploadFile = File(...)) -> dict[str, Any]:
    """Upload a project .zip archive, extract skipping heavy/ignored dirs, and auto-detect stack."""
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Only .zip project archives are supported")

    raw = await file.read()
    project_id = f"proj-{uuid.uuid4().hex[:8]}"
    dest = (PROJECTS_DIR / project_id).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    extracted_count = 0

    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                rel = member.filename.replace("\\", "/").lstrip("/")
                parts = [pt for pt in rel.split("/") if pt and pt != "."]
                if not parts or any(pt == ".." for pt in parts):
                    raise HTTPException(status_code=400, detail="Unsafe path inside zip archive")
                if any(pt in _IGNORED_FOLDER_PARTS for pt in parts):
                    continue
                target = (dest / Path(*parts)).resolve()
                if dest != target and dest not in target.parents:
                    raise HTTPException(status_code=400, detail="Unsafe path inside zip archive")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src_f, target.open("wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f, length=65536)
                extracted_count += 1
    except zipfile.BadZipFile as exc:
        shutil.rmtree(dest, ignore_errors=True)
        raise HTTPException(status_code=400, detail=f"Invalid zip file: {exc}") from exc

    entries = list(dest.iterdir())
    inspect_root = entries[0] if len(entries) == 1 and entries[0].is_dir() else dest
    info = _inspect_project(inspect_root)
    return {
        "project_id": str(inspect_root.relative_to(PROJECTS_DIR)).replace("\\", "/"),
        "project_info": info,
        "file_count": extracted_count,
    }


@app.post("/api/projects/inspect-path")
def inspect_local_project(body: LocalPathRequest) -> dict[str, Any]:
    """Validate and inspect a local project directory."""
    try:
        p = _resolve_local_path(body.project_path)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"project_path": str(p), "project_info": _inspect_project(p)}


@app.post("/api/projects/clone")
def clone_git_project(body: GitCloneRequest) -> dict[str, Any]:
    """Shallow-clone a Git repository URL into uploaded_projects and inspect it."""
    try:
        project_id, dest = _clone_repo_to_store(body.git_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"project_id": project_id, "project_info": _inspect_project(dest)}


@app.post("/api/emergency-stop")
def trigger_emergency_stop() -> dict[str, Any]:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    (RUNS_DIR.parent / "STOP").write_text("STOPPED", encoding="utf-8")
    return {"emergency_stop": True}


@app.post("/api/emergency-clear")
def clear_emergency_stop() -> dict[str, Any]:
    stop_file = RUNS_DIR.parent / "STOP"
    if stop_file.exists():
        stop_file.unlink()
    return {"emergency_stop": False}
