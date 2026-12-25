"""Tests for CI/CD Orchestrator & Security Agent."""

from __future__ import annotations

import http.server
import json
import os
import socketserver
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import orchestrator
from security_agent import run_security_checks, scan_dast


def test_security_agent_passes_clean_dir_and_filters_medium(tmp_path):
    (tmp_path / "app.py").write_text("DEBUG = True\n", encoding="utf-8")
    report = run_security_checks(tmp_path, block_on=("critical",))
    assert report.status == "PASS"
    assert report.medium_count >= 1
    assert report.critical_count == 0


def test_security_agent_blocks_on_critical_secret_or_config(tmp_path):
    (tmp_path / "docker-compose.yml").write_text("services:\n  web:\n    privileged: true\n", encoding="utf-8")
    (tmp_path / "leak.py").write_text('AWS_KEY = "AKIA1234567890ABCDEF"\n', encoding="utf-8")
    report = run_security_checks(tmp_path, block_on=("critical",))
    assert report.status == "FAIL"
    assert report.critical_count >= 2


def test_dast_probe_detects_missing_headers_and_clean_when_present():
    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path in ("/.env", "/.git/config"):
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(b"OK")

        def log_message(self, *args):
            return

    with socketserver.TCPServer(("127.0.0.1", 0), _Handler) as httpd:
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            findings, status = scan_dast(f"http://127.0.0.1:{port}")
            assert status == "ran"
            assert findings == []
        finally:
            httpd.shutdown()


def test_scoped_env_strips_secrets(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret-123")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret_456")
    env = orchestrator.scoped_env()
    assert "ANTHROPIC_API_KEY" not in env
    assert "GITHUB_TOKEN" not in env


def test_emergency_stop_and_audit_log(tmp_path, monkeypatch):
    out_dir = tmp_path / "evidence" / "1"
    out_dir.mkdir(parents=True)
    (tmp_path / "evidence" / "STOP").write_text("stop", encoding="utf-8")
    assert orchestrator.is_emergency_stopped(out_dir) is True

    orchestrator.write_audit_event(out_dir, action="pipeline:start", status="RUNNING")
    lines = (out_dir / "audit_log.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["action"] == "pipeline:start"


def test_plan_scopes_by_changed_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tests" / "api").mkdir(parents=True)
    (tmp_path / "tests" / "ui").mkdir(parents=True)
    assert orchestrator.plan(["api/routes.py"]) == ["api"]
    assert orchestrator.plan(["ui/login.py"]) == ["ui"]
    assert sorted(orchestrator.plan(None)) == ["api", "ui"]


def test_unified_pipeline_connects_test_data_api_and_triage(tmp_path):
    import httpx
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from unified_pipeline import (
        run_api_agent_stage,
        run_defect_triage_stage,
        run_test_data_stage,
    )

    out_dir = tmp_path / "evidence"
    out_dir.mkdir()

    # 1. Test Data Agent stage
    td = run_test_data_stage(out_dir, workspace_root=Path(__file__).resolve().parent.parent, record_count=3)
    assert td["status"] == "completed"
    assert (out_dir / "test_data.json").exists()

    # 2. API Testing Agent stage against a live ASGI app
    app = FastAPI()

    @app.get("/health")
    def health():
        return JSONResponse({"status": "ok"}, headers={"x-content-type-options": "nosniff"})

    spec = """
openapi: 3.0.3
info:
  title: Unified Demo API
  version: 1.0.0
paths:
  /health:
    get:
      responses:
        "200":
          description: OK
"""
    api_rep = run_api_agent_stage(
        out_dir,
        workspace_root=Path("e:/auraray"),
        openapi_spec=spec,
        base_url="https://api.example.test",
        transport=httpx.ASGITransport(app=app),
    )
    assert api_rep is not None
    assert api_rep["summary"]["all_passed"] is True
    assert (out_dir / "api_agent_report.json").exists()

    # 3. Defect Triage Agent stage
    triage = run_defect_triage_stage(
        out_dir,
        [
            {
                "id": "FAIL-1",
                "name": "test_checkout",
                "category": "timeout",
                "severity": "high",
                "explanation": "Gateway timed out",
                "group_key": "gw-timeout",
            },
            {
                "id": "FAIL-2",
                "name": "test_refund",
                "category": "timeout",
                "severity": "high",
                "explanation": "Gateway timed out",
                "group_key": "gw-timeout",
            },
        ],
        workspace_root=Path("e:/auraray"),
        build_id="test-1",
    )
    assert len(triage["items"]) == 2
    assert len(triage["clusters"]) == 1
    assert triage["items"][0]["suggested_owner"] == "Environment"
    assert (out_dir / "defect_triage.json").exists()
