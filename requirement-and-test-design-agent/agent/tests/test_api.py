import time

import pytest
from fastapi.testclient import TestClient

from app import api as api_module
from tests.factories import build_sample_deliverable


@pytest.fixture(autouse=True)
def _no_oauth(monkeypatch):
    """These tests exercise the single-tenant (no Google OAuth configured) code
    path, which is still the default when an admin hasn't set up org login."""
    monkeypatch.setattr(api_module.app_settings, "google_client_id", "")


def test_generate_start_and_result_flow(monkeypatch):
    fake_deliverable = build_sample_deliverable()

    def fake_run_pipeline(requirement, on_stage=None, run_id=None, fresh=False, client=None):
        if on_stage:
            on_stage("Analyzing requirement understanding...")
            on_stage("Generating detailed test cases...")
        return fake_deliverable

    monkeypatch.setattr(api_module, "run_pipeline", fake_run_pipeline)

    client = TestClient(api_module.app)

    start_resp = client.post("/api/generate/start", data={"text": "Users should upload a license."})
    assert start_resp.status_code == 200
    job_id = start_resp.json()["job_id"]

    result_resp = None
    for _ in range(50):
        result_resp = client.get(f"/api/jobs/{job_id}/result")
        if result_resp.status_code == 200:
            break
        time.sleep(0.05)
    assert result_resp is not None and result_resp.status_code == 200

    data = result_resp.json()
    assert data["title"] == fake_deliverable.title
    assert data["counts"]["test_cases"] == len(fake_deliverable.test_cases)
    assert "report_markdown" in data
    assert set(data["downloads"].keys()) == {
        "report_md", "test_cases_xlsx", "deliverable_json", "traceability_json",
        "requirements_docx", "requirements_pdf",
    }


def test_generate_start_requires_a_source():
    client = TestClient(api_module.app)
    resp = client.post("/api/generate/start", data={})
    assert resp.status_code == 400


def test_job_result_and_download_survive_losing_the_in_memory_job(monkeypatch):
    """Simulates a server restart (or a different worker process handling this
    request): the in-memory Job is gone, but status/messages persisted to the DB
    and the deliverable persisted to disk must still be enough to serve the
    result/events/download endpoints correctly."""
    fake_deliverable = build_sample_deliverable()

    def fake_run_pipeline(requirement, on_stage=None, run_id=None, fresh=False, client=None):
        if on_stage:
            on_stage("Analyzing requirement understanding...")
        return fake_deliverable

    monkeypatch.setattr(api_module, "run_pipeline", fake_run_pipeline)

    client = TestClient(api_module.app)
    start_resp = client.post("/api/generate/start", data={"text": "Users should upload a license."})
    job_id = start_resp.json()["job_id"]

    for _ in range(50):
        if api_module.JOBS[job_id].status != "running":
            break
        time.sleep(0.05)
    assert api_module.JOBS[job_id].status == "done"

    # Simulate the restart: drop the in-memory entry entirely.
    del api_module.JOBS[job_id]

    result_resp = client.get(f"/api/jobs/{job_id}/result")
    assert result_resp.status_code == 200
    data = result_resp.json()
    assert data["title"] == fake_deliverable.title
    assert data["job_id"] == job_id

    download_resp = client.get(f"/api/jobs/{job_id}/deliverable.json")
    assert download_resp.status_code == 200


def test_job_events_replays_from_db_after_losing_the_in_memory_job(monkeypatch):
    fake_deliverable = build_sample_deliverable()

    def fake_run_pipeline(requirement, on_stage=None, run_id=None, fresh=False, client=None):
        if on_stage:
            on_stage("Analyzing requirement understanding...")
        return fake_deliverable

    monkeypatch.setattr(api_module, "run_pipeline", fake_run_pipeline)

    client = TestClient(api_module.app)
    start_resp = client.post("/api/generate/start", data={"text": "Users should upload a license."})
    job_id = start_resp.json()["job_id"]

    for _ in range(50):
        if api_module.JOBS[job_id].status != "running":
            break
        time.sleep(0.05)

    del api_module.JOBS[job_id]

    with client.stream("GET", f"/api/jobs/{job_id}/events") as resp:
        body = "".join(resp.iter_text())
    assert "event: stage" in body
    assert "Analyzing requirement understanding" in body
    assert "event: done" in body


def test_unknown_job_id_returns_404():
    client = TestClient(api_module.app)
    resp = client.get("/api/jobs/does-not-exist/result")
    assert resp.status_code == 404


def test_download_unknown_job_returns_404():
    client = TestClient(api_module.app)
    resp = client.get("/api/jobs/does-not-exist/report.md")
    assert resp.status_code == 404


def test_index_page_loads():
    client = TestClient(api_module.app)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "AI QA Test Design Agent" in resp.text


def test_generate_start_combines_text_and_uploaded_file(monkeypatch):
    fake_deliverable = build_sample_deliverable()
    captured = {}

    def fake_run_pipeline(requirement, on_stage=None, run_id=None, fresh=False, client=None):
        captured["requirement"] = requirement
        return fake_deliverable

    monkeypatch.setattr(api_module, "run_pipeline", fake_run_pipeline)

    client = TestClient(api_module.app)
    start_resp = client.post(
        "/api/generate/start",
        data={"text": "Also consider SSO users."},
        files={"files": ("notes.txt", b"Upload a driver license.", "text/plain")},
    )
    assert start_resp.status_code == 200
    job_id = start_resp.json()["job_id"]

    for _ in range(50):
        result_resp = client.get(f"/api/jobs/{job_id}/result")
        if result_resp.status_code == 200:
            break
        time.sleep(0.05)

    requirement = captured["requirement"]
    assert "Upload a driver license." in requirement.text
    assert "Also consider SSO users." in requirement.text
    assert requirement.source_type == "Combined (Document (notes.txt) + Text)"
