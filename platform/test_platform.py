"""End-to-end tests for the Unified QA Agent Platform."""

from __future__ import annotations

import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app as platform_app

client = TestClient(platform_app.app)

_real_scan = platform_app.run_security_checks


@pytest.fixture(autouse=True)
def _scanners_installed(monkeypatch):
    def scan(*args, **kwargs):
        report = _real_scan(*args, **kwargs)
        report.checks_run.update(secrets_gitleaks="pass", sast="ran", dependencies="ran")
        return report
    monkeypatch.setattr(platform_app, "run_security_checks", scan)


@pytest.fixture(autouse=True)
def _clean_emergency_stop():
    client.post("/api/emergency-clear")
    yield
    client.post("/api/emergency-clear")


def _wait_for_run(run_id: str, timeout_s: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/api/runs/{run_id}")
        assert r.status_code == 200
        data = r.json()
        if data["status"] in ("awaiting_approval", "failed", "stopped", "approved", "rejected"):
            return data
        time.sleep(0.1)
    raise AssertionError(f"Run {run_id} did not finish within {timeout_s}s")


def test_dashboard_and_agents_list():
    r = client.get("/")
    assert r.status_code == 200
    assert "Unified QA Agent Platform" in r.text

    agents = client.get("/api/agents").json()["agents"]
    ids = {a["id"] for a in agents}
    assert {"requirement_design", "test_data", "security", "api_agent", "ui_agent", "defect_triage", "orchestrator"} == ids


def test_full_automated_pipeline_and_human_release_approval():
    client.post("/api/emergency-clear")
    res = client.post("/api/runs", json={
        "requirement_text": "Users register and place orders with masked PII.",
        "record_count": 3,
        "run_test_data": True,
        "run_security": True,
        "run_api_agent": True,
        "run_ui_agent": False,
    })
    assert res.status_code == 200
    run_id = res.json()["run_id"]

    data = _wait_for_run(run_id)
    assert data["status"] == "awaiting_approval"
    assert data["artifacts"]["gate"]["result"] == "PASS"
    assert data["artifacts"]["test_data"]["status"] == "completed"
    assert data["artifacts"]["api_agent"]["summary"]["all_passed"] is True
    assert len(data["artifacts"]["audit_log"]) >= 4

    approve = client.post(f"/api/runs/{run_id}/approve-release")
    assert approve.status_code == 200
    assert approve.json()["status"] == "approved"


def test_simulated_failure_triggers_defect_triage_and_blocks_gate():
    client.post("/api/emergency-clear")
    res = client.post("/api/runs", json={
        "run_test_data": False,
        "run_security": False,
        "run_api_agent": False,
        "run_ui_agent": False,
        "simulate_failure": True,
    })
    run_id = res.json()["run_id"]
    data = _wait_for_run(run_id)
    assert data["status"] == "failed"
    assert data["artifacts"]["gate"]["result"] == "FAIL"
    assert len(data["artifacts"]["defect_triage"]["items"]) == 1
    assert data["artifacts"]["defect_triage"]["items"][0]["suggested_owner"] == "Environment"
    ps = data["artifacts"]["plain_summary"]
    assert ps["verdict"] == "DO NOT RELEASE"
    assert len(ps["problems"]) == 1
    assert ps["problems"][0]["owner"] == "Environment"


def test_emergency_stop_halts_run():
    client.post("/api/emergency-stop")
    try:
        res = client.post("/api/runs", json={"run_test_data": True})
        run_id = res.json()["run_id"]
        data = _wait_for_run(run_id)
        assert data["status"] == "stopped"
    finally:
        client.post("/api/emergency-clear")


def test_upload_zip_project_and_run_pipeline():
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("sample_app/requirements.txt", "fastapi\n")
        zf.writestr("sample_app/app.py", "def add(a, b):\n    return a + b\n")
        zf.writestr("sample_app/test_sample.py", "from app import add\ndef test_add():\n    assert add(1, 2) == 3\n")
    buf.seek(0)

    up = client.post("/api/projects/upload", files={"file": ("sample_app.zip", buf, "application/zip")})
    assert up.status_code == 200
    up_data = up.json()
    assert "python" in up_data["project_info"]["detected_modes"]
    assert up_data["project_info"]["has_pytest"] is True

    res = client.post("/api/runs", json={
        "project_mode": "upload_zip",
        "project_id": up_data["project_id"],
        "run_test_data": True,
        "run_security": True,
        "run_api_agent": False,
        "run_ui_agent": False,
        "run_project_tests": True,
    })
    assert res.status_code == 200
    data = _wait_for_run(res.json()["run_id"])
    assert data["status"] == "awaiting_approval"
    assert data["artifacts"]["project_tests"]["passed"] is True


def test_inspect_local_path(tmp_path):
    (tmp_path / "package.json").write_text('{"name": "demo"}', encoding="utf-8")
    (tmp_path / "openapi.yaml").write_text("openapi: 3.0.3\ninfo:\n  title: x\n  version: 1.0\npaths: {}\n", encoding="utf-8")
    res = client.post("/api/projects/inspect-path", json={"project_path": str(tmp_path)})
    assert res.status_code == 200
    modes = res.json()["project_info"]["detected_modes"]
    assert "nodejs" in modes
    assert "openapi" in modes


def test_upload_folder_project_and_run_pipeline():
    files = [
        ("files", ("requirements.txt", b"fastapi\n", "text/plain")),
        ("files", ("calc.py", b"def mul(a, b):\n    return a * b\n", "text/x-python")),
        ("files", ("test_calc.py", b"from calc import mul\ndef test_mul():\n    assert mul(3, 4) == 12\n", "text/x-python")),
        ("files", ("junk.js", b"console.log(1)\n", "application/javascript")),
    ]
    data = {
        "relative_paths": [
            "my_folder/requirements.txt",
            "my_folder/calc.py",
            "my_folder/tests/test_calc.py",
            "my_folder/node_modules/pkg/junk.js",
        ]
    }
    up = client.post("/api/projects/upload-folder", files=files, data=data)
    assert up.status_code == 200
    up_data = up.json()
    assert up_data["file_count"] == 3  # node_modules file skipped
    assert "python" in up_data["project_info"]["detected_modes"]
    assert up_data["project_info"]["has_pytest"] is True

    res = client.post("/api/runs", json={
        "project_mode": "upload_folder",
        "project_id": up_data["project_id"],
        "run_test_data": True,
        "run_security": True,
        "run_api_agent": False,
        "run_ui_agent": False,
        "run_project_tests": True,
    })
    assert res.status_code == 200
    run_data = _wait_for_run(res.json()["run_id"])
    assert run_data["status"] == "awaiting_approval"
    assert run_data["artifacts"]["project_tests"]["passed"] is True


def test_upload_folder_rejects_path_traversal():
    files = [("files", ("evil.txt", b"nope", "text/plain"))]
    data = {"relative_paths": ["../../evil.txt"]}
    res = client.post("/api/projects/upload-folder", files=files, data=data)
    assert res.status_code == 400


def _run(**body):
    return _wait_for_run(client.post("/api/runs", json=body).json()["run_id"], 60)


def _leaky(folder):
    key = "AKIA" + "ABCDEFGHIJKLMNOP"
    (folder / "config.py").write_text(f'aws = "{key}"\n', encoding="utf-8")


def test_leaked_key_blocks_uploaded_zip(tmp_path):
    import zipfile
    _leaky(tmp_path)
    archive = tmp_path / "p.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.write(tmp_path / "config.py", "config.py")
    with archive.open("rb") as fh:
        up = client.post("/api/projects/upload", files={"file": ("p.zip", fh)}).json()
    data = _run(project_mode="upload_zip", project_id=up["project_id"])
    assert data["artifacts"]["security"]["critical_count"] >= 1
    assert data["status"] == "failed"


def test_missing_scanner_is_a_warning_not_a_blocker(monkeypatch):
    monkeypatch.setattr(platform_app, "run_security_checks", _real_scan)
    monkeypatch.setattr("shutil.which", lambda name: None)
    data = _run(run_api_agent=True)
    assert data["stages"]["security"]["status"] == "not_checked"
    gate = data["artifacts"]["gate"]
    assert any("optional security tools" in w for w in gate["warnings"])
    assert not any("security tools" in b for b in gate["blockers"])
    assert data["status"] == "awaiting_approval"


def test_clone_private_repo_error_is_friendly(monkeypatch):
    import subprocess
    monkeypatch.setattr(
        platform_app.subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 128, "", "remote: Repository not found. fatal: repository 'https://github.com/a/b.git/' not found"),
    )
    with pytest.raises(ValueError, match="not found or private"):
        platform_app._clone_repo_to_store("https://github.com/a/b")


def test_nested_project_detection(tmp_path):
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend" / "package.json").write_text('{"name":"x","scripts":{"test":"node --test"}}', encoding="utf-8")
    (tmp_path / "backend" / "tests").mkdir(parents=True)
    (tmp_path / "backend" / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (tmp_path / "backend" / "tests" / "test_x.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    info = platform_app._inspect_project(tmp_path)
    assert info["has_node"] is True and info["node_root"] == "frontend"
    assert info["has_pytest"] is True and info["pytest_root"] == "backend"
    assert "nodejs" in info["detected_modes"] and "python" in info["detected_modes"]


def test_apple_touch_icon_routes():
    assert client.get("/apple-touch-icon.png").status_code == 204
    assert client.get("/apple-touch-icon-precomposed.png").status_code == 204
    r = client.get("/apple-touch-icon.svg")
    assert r.status_code == 200 and "svg" in r.headers["content-type"]


def test_nothing_checked_cannot_be_approved():
    data = _run(run_security=False, run_test_data=False, run_api_agent=False)
    assert data["status"] == "failed"
    assert client.post(f"/api/runs/{data['run_id']}/approve-release").status_code == 400


def test_project_spec_without_address_is_not_tested_against_platform(tmp_path):
    (tmp_path / "openapi.yaml").write_text("openapi: 3.0.3\n", encoding="utf-8")
    data = _run(project_mode="local_path", project_path=str(tmp_path))
    assert data["stages"]["api_agent"]["status"] == "not_checked"
    assert "api_agent" not in data["artifacts"]


def test_decision_is_locked():
    data = _run()
    run_id = data["run_id"]
    assert client.post(f"/api/runs/{run_id}/approve-release").status_code == 200
    assert client.post(f"/api/runs/{run_id}/reject-release").status_code == 400


def test_approval_key_is_enforced(monkeypatch):
    monkeypatch.setenv("QA_APPROVAL_KEY", "s3cret")
    run_id = _run()["run_id"]
    url = f"/api/runs/{run_id}/approve-release"
    assert client.post(url).status_code == 403
    assert client.post(url, headers={"X-Approval-Key": "s3cret"}).status_code == 200
    saved = platform_app.store.load(platform_app.HISTORY_DB)
    assert saved[run_id]["status"] == "approved"


def test_ai_writes_scenarios_and_falls_back(monkeypatch):
    fake = [{"type": "Negative", "title": "Export without invoices shows a message"}]
    monkeypatch.setattr(platform_app.ai, "_ask", lambda *a: fake)
    assert platform_app._run_requirement_analysis("Export invoices")["mode"] == "ai"
    monkeypatch.setattr(platform_app.ai, "_ask", lambda *a: None)
    assert platform_app._run_requirement_analysis("Export invoices")["mode"] == "built_in_template"


def test_git_clone_is_always_fresh(monkeypatch):
    import subprocess
    calls = []
    monkeypatch.setattr(platform_app.subprocess, "run",
                        lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""))
    first, _ = platform_app._clone_repo_to_store("https://github.com/a/b")
    second, _ = platform_app._clone_repo_to_store("https://github.com/a/b")
    assert first != second
    assert [c[1] for c in calls] == ["clone", "clone"]
