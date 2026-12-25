"""FastAPI web app exposing the QA Test Design Agent over HTTP with a minimal
built-in UI. Generation runs in a background thread per job so the browser can
watch live per-stage progress over Server-Sent Events (SSE) instead of
blocking on one long request.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from app.export.excel_exporter import export_excel
from app.export.markdown_exporter import export_markdown
from app.export.docx_exporter import export_requirements_docx
from app.export.pdf_exporter import export_requirements_pdf
from app.export.traceability_exporter import export_deliverable_json, export_traceability_json
from app.ingestion.confluence_client import ConfluenceNotConfiguredError, ConfluenceRequestError
from app.ingestion.file_parser import UnsupportedFileTypeError
from app.ingestion.jira_client import JiraNotConfiguredError, JiraRequestError
from app.ingestion.link_fetcher import LinkFetchError
from app.ingestion.requirement_builder import NoRequirementSourceError, build_combined_requirement
from app.llm.llm_client import LLMClient, LLMNotConfiguredError
from app.models.schemas import QADeliverable
from app.pipeline.context import RequirementInput
from app.pipeline.orchestrator import run_pipeline
from app.config import mask_secret, settings_snapshot, update_settings
from app.config import settings as app_settings
from app.llm.usage_tracker import RunStarted, get_dashboard_summary, record_run
from app.db.database import get_session, init_db, session_scope
from app.db import repository as db_repo
from app.db.models import ApiKey, User
from app.auth.oauth import get_current_user_optional
from app.auth.oauth import router as auth_router
from app.billing.routes import router as billing_router
from app.request_context import OrgCredentials, use_org_credentials

APP_DIR = Path(__file__).resolve().parent
OUTPUT_ROOT = Path("output") / "jobs"
OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)

init_db()

app = FastAPI(title="AI QA Test Design Agent")
if app_settings.session_secret_key:
    app.add_middleware(SessionMiddleware, secret_key=app_settings.session_secret_key)
app.include_router(auth_router)
app.include_router(billing_router)
app.mount("/static", StaticFiles(directory=str(APP_DIR / "web" / "static")), name="static")


@dataclass
class Job:
    id: str
    status: str = "running"  # running | done | error
    messages: List[str] = field(default_factory=list)
    deliverable: Optional[QADeliverable] = None
    error: Optional[str] = None
    org_id: Optional[int] = None
    user_id: Optional[int] = None
    lock: threading.Lock = field(default_factory=threading.Lock)


JOBS: Dict[str, Job] = {}
_FILE_MAP = {
    "report.md": "qa_report.md",
    "test_cases.xlsx": "test_cases.xlsx",
    "deliverable.json": "deliverable.json",
    "traceability.json": "traceability.json",
    "requirements_and_gaps.docx": "requirements_and_gaps.docx",
    "requirements_and_gaps.pdf": "requirements_and_gaps.pdf",
}


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    html_path = APP_DIR / "web" / "static" / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


def _require_login(current_user: Optional[User]) -> User:
    if current_user is None:
        raise HTTPException(401, "Login required. Sign in at /auth/google/login.")
    return current_user


def _org_settings_snapshot(org_settings) -> dict:
    """Same shape as the global settings_snapshot(), but for one organization's
    DB-backed OrgSettings row."""
    return {
        "openai_base_url": org_settings.openai_base_url,
        "openai_model": org_settings.openai_model,
        "openai_api_key": mask_secret(org_settings.openai_api_key),
        "jira_base_url": org_settings.jira_base_url,
        "jira_email": org_settings.jira_email,
        "jira_api_token": mask_secret(org_settings.jira_api_token),
        "confluence_base_url": org_settings.confluence_base_url,
        "confluence_email": org_settings.confluence_email,
        "confluence_api_token": mask_secret(org_settings.confluence_api_token),
        "llm_configured": bool(org_settings.openai_api_key),
        "jira_configured": bool(org_settings.jira_base_url and org_settings.jira_email and org_settings.jira_api_token),
        "confluence_configured": bool(
            org_settings.confluence_base_url and org_settings.confluence_email and org_settings.confluence_api_token
        ),
    }


@app.get("/api/settings")
def get_settings(
    current_user: Optional[User] = Depends(get_current_user_optional),
    session: Session = Depends(get_session),
):
    """Current LLM/Jira/Confluence configuration. Secrets are masked, never returned
    in full, so this is safe to call from the browser. Org-scoped once Google OAuth
    login is configured; falls back to the single shared server config otherwise."""
    if app_settings.google_oauth_configured:
        user = _require_login(current_user)
        return JSONResponse(_org_settings_snapshot(db_repo.get_org_settings(session, user.org_id)))
    return JSONResponse(settings_snapshot())


@app.get("/api/dashboard")
def get_dashboard(
    range: str = "all",
    current_user: Optional[User] = Depends(get_current_user_optional),
    session: Session = Depends(get_session),
):
    """Audit overview for the Dashboard: totals/averages, per-model breakdown, and
    the most recent generation runs, optionally restricted to a time window
    ("day" | "month" | "6months" | "year" | "all"). Org-scoped once Google OAuth
    login is configured; falls back to the shared server-wide log otherwise."""
    if app_settings.google_oauth_configured:
        user = _require_login(current_user)
        return JSONResponse(db_repo.get_dashboard_summary(session, user.org_id, range_key=range))
    return JSONResponse(get_dashboard_summary(range_key=range))


@app.post("/api/settings")
async def save_settings(
    openai_api_key: Optional[str] = Form(None),
    openai_base_url: Optional[str] = Form(None),
    openai_model: Optional[str] = Form(None),
    jira_base_url: Optional[str] = Form(None),
    jira_email: Optional[str] = Form(None),
    jira_api_token: Optional[str] = Form(None),
    confluence_base_url: Optional[str] = Form(None),
    confluence_email: Optional[str] = Form(None),
    confluence_api_token: Optional[str] = Form(None),
    current_user: Optional[User] = Depends(get_current_user_optional),
    session: Session = Depends(get_session),
):
    """Saves whichever fields are provided (blank fields are left unchanged) and
    applies them immediately — no server restart needed."""
    if app_settings.google_oauth_configured:
        user = _require_login(current_user)
        db_repo.update_org_settings(
            session, user.org_id,
            openai_api_key=openai_api_key, openai_base_url=openai_base_url, openai_model=openai_model,
            jira_base_url=jira_base_url, jira_email=jira_email, jira_api_token=jira_api_token,
            confluence_base_url=confluence_base_url, confluence_email=confluence_email,
            confluence_api_token=confluence_api_token,
        )
        return JSONResponse(_org_settings_snapshot(db_repo.get_org_settings(session, user.org_id)))

    update_settings(
        openai_api_key=openai_api_key,
        openai_base_url=openai_base_url,
        openai_model=openai_model,
        jira_base_url=jira_base_url,
        jira_email=jira_email,
        jira_api_token=jira_api_token,
        confluence_base_url=confluence_base_url,
        confluence_email=confluence_email,
        confluence_api_token=confluence_api_token,
    )
    return JSONResponse(settings_snapshot())


@app.get("/api/settings/api-keys")
def list_api_keys(
    current_user: Optional[User] = Depends(get_current_user_optional),
    session: Session = Depends(get_session),
):
    """Org-scoped API keys for programmatic/external access (e.g. a future Jira
    Forge app's thin backend) — never returns raw key values, only metadata."""
    user = _require_login(current_user)
    keys = session.scalars(
        select(ApiKey).where(ApiKey.org_id == user.org_id).order_by(ApiKey.created_at.desc())
    ).all()
    return JSONResponse(
        [
            {
                "id": k.id, "name": k.name, "prefix": k.prefix,
                "created_at": k.created_at.isoformat(),
                "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
                "revoked": k.revoked_at is not None,
            }
            for k in keys
        ]
    )


@app.post("/api/settings/api-keys")
def create_api_key_endpoint(
    name: str = Form(...),
    current_user: Optional[User] = Depends(get_current_user_optional),
    session: Session = Depends(get_session),
):
    user = _require_login(current_user)
    raw_key, record = db_repo.create_api_key(session, user.org_id, user.id, name)
    # The raw key is only ever shown here, once — store its hash from this point on.
    return JSONResponse({"id": record.id, "name": record.name, "prefix": record.prefix, "api_key": raw_key})


@app.delete("/api/settings/api-keys/{key_id}")
def revoke_api_key_endpoint(
    key_id: int,
    current_user: Optional[User] = Depends(get_current_user_optional),
    session: Session = Depends(get_session),
):
    user = _require_login(current_user)
    key = session.get(ApiKey, key_id)
    if key is None or key.org_id != user.org_id:
        raise HTTPException(404, "Unknown API key.")
    key.revoked_at = datetime.now(timezone.utc)
    return JSONResponse({"revoked": True})


def _build_requirement(
    text: Optional[str],
    jira_key: Optional[str],
    confluence: Optional[str],
    link: Optional[str],
    title: Optional[str],
    files: List[UploadFile],
    jira_attachments: bool = False,
    confluence_attachments: bool = False,
) -> RequirementInput:
    tmp_dir: Optional[Path] = None
    file_paths: List[Path] = []
    try:
        real_files = [f for f in files if f and f.filename]
        if real_files:
            tmp_dir = Path(tempfile.mkdtemp())
            for upload in real_files:
                dest = tmp_dir / Path(upload.filename).name
                with open(dest, "wb") as out:
                    shutil.copyfileobj(upload.file, out)
                file_paths.append(dest)

        return build_combined_requirement(
            text=text,
            file_paths=file_paths,
            jira_key=jira_key,
            confluence_page=confluence,
            link=link,
            title=title,
            include_jira_attachments=jira_attachments,
            include_confluence_attachments=confluence_attachments,
        )
    except NoRequirementSourceError as exc:
        raise HTTPException(400, str(exc)) from exc
    except UnsupportedFileTypeError as exc:
        raise HTTPException(400, str(exc)) from exc
    except JiraNotConfiguredError as exc:
        raise HTTPException(400, str(exc)) from exc
    except JiraRequestError as exc:
        raise HTTPException(502, str(exc)) from exc
    except ConfluenceNotConfiguredError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ConfluenceRequestError as exc:
        raise HTTPException(502, str(exc)) from exc
    except LinkFetchError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def _record_run_result(
    *, started_at: datetime, org_id: Optional[int], user_id: Optional[int], title: str, source_type: str, model: str,
    test_scenarios: int, test_cases: int, duplicates_skipped: int, status: str = "done", error: Optional[str] = None,
) -> None:
    """Routes run recording to the org-scoped DB (multi-tenant) or the shared JSONL
    log (single-tenant, no OAuth configured), depending on whether org_id is set."""
    if org_id is not None:
        with session_scope() as session:
            db_repo.record_run(
                session, org_id, user_id, started_at=started_at, title=title, source_type=source_type, model=model,
                test_scenarios=test_scenarios, test_cases=test_cases, duplicates_skipped=duplicates_skipped,
                status=status, error=error,
            )
    else:
        record_run(
            RunStarted(started_at=started_at.isoformat()), title=title, source_type=source_type, model=model,
            test_scenarios=test_scenarios, test_cases=test_cases, duplicates_skipped=duplicates_skipped,
            status=status, error=error,
        )


def _run_job(
    job: Job,
    requirement: RequirementInput,
    llm_client: Optional[LLMClient] = None,
    model_name: Optional[str] = None,
    org_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> None:
    def on_stage(message: str) -> None:
        with job.lock:
            job.messages.append(message)
        with session_scope() as db_session:
            db_repo.append_generation_job_message(db_session, job.id, message)

    started_at = datetime.now(timezone.utc)
    resolved_model = model_name or app_settings.openai_model
    try:
        deliverable = run_pipeline(requirement, on_stage=on_stage, client=llm_client)
        job_dir = OUTPUT_ROOT / job.id
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / "qa_report.md").write_text(export_markdown(deliverable), encoding="utf-8")
        (job_dir / "test_cases.xlsx").write_bytes(export_excel(deliverable))
        (job_dir / "deliverable.json").write_text(export_deliverable_json(deliverable), encoding="utf-8")
        (job_dir / "traceability.json").write_text(export_traceability_json(deliverable), encoding="utf-8")
        (job_dir / "requirements_and_gaps.docx").write_bytes(export_requirements_docx(deliverable))
        (job_dir / "requirements_and_gaps.pdf").write_bytes(export_requirements_pdf(deliverable))
        _record_run_result(
            started_at=started_at, org_id=org_id, user_id=user_id, title=deliverable.title,
            source_type=deliverable.source_type, model=resolved_model,
            test_scenarios=len(deliverable.test_scenarios), test_cases=len(deliverable.test_cases),
            duplicates_skipped=len(deliverable.duplicate_test_cases_skipped),
        )
        with job.lock:
            job.deliverable = deliverable
            job.status = "done"
        with session_scope() as db_session:
            db_repo.finish_generation_job(db_session, job.id, status="done")
    except LLMNotConfiguredError as exc:
        _record_run_result(
            started_at=started_at, org_id=org_id, user_id=user_id, title=requirement.title or "(untitled)",
            source_type=requirement.source_type, model=resolved_model, test_scenarios=0, test_cases=0,
            duplicates_skipped=0, status="error", error=str(exc),
        )
        with job.lock:
            job.error = str(exc)
            job.status = "error"
        with session_scope() as db_session:
            db_repo.finish_generation_job(db_session, job.id, status="error", error=str(exc))
    except Exception as exc:  # noqa: BLE001 - surface any failure to the client instead of hanging
        _record_run_result(
            started_at=started_at, org_id=org_id, user_id=user_id, title=requirement.title or "(untitled)",
            source_type=requirement.source_type, model=resolved_model, test_scenarios=0, test_cases=0,
            duplicates_skipped=0, status="error", error=f"{type(exc).__name__}: {exc}",
        )
        with job.lock:
            job.error = f"{type(exc).__name__}: {exc}"
            job.status = "error"
        with session_scope() as db_session:
            db_repo.finish_generation_job(db_session, job.id, status="error", error=f"{type(exc).__name__}: {exc}")
            job.status = "error"


@app.post("/api/generate/start")
async def start_generate(
    text: Optional[str] = Form(None),
    jira_key: Optional[str] = Form(None),
    confluence: Optional[str] = Form(None),
    link: Optional[str] = Form(None),
    title: Optional[str] = Form(None),
    files: List[UploadFile] = File(default=[]),
    jira_attachments: bool = Form(False),
    confluence_attachments: bool = Form(False),
    current_user: Optional[User] = Depends(get_current_user_optional),
    session: Session = Depends(get_session),
):
    org_llm_client: Optional[LLMClient] = None
    model_name: Optional[str] = None
    org_id: Optional[int] = None
    user_id: Optional[int] = None

    if app_settings.google_oauth_configured:
        user = _require_login(current_user)
        org_id, user_id = user.org_id, user.id
        org_settings = db_repo.get_org_settings(session, org_id)
        creds = OrgCredentials(
            jira_base_url=org_settings.jira_base_url, jira_email=org_settings.jira_email,
            jira_api_token=org_settings.jira_api_token, confluence_base_url=org_settings.confluence_base_url,
            confluence_email=org_settings.confluence_email, confluence_api_token=org_settings.confluence_api_token,
        )
        with use_org_credentials(creds):
            requirement = _build_requirement(
                text, jira_key, confluence, link, title, files, jira_attachments, confluence_attachments
            )
        org_llm_client = LLMClient(
            api_key=org_settings.openai_api_key, base_url=org_settings.openai_base_url,
            model=org_settings.openai_model, org_id=org_id,
        )
        model_name = org_settings.openai_model
    else:
        requirement = _build_requirement(text, jira_key, confluence, link, title, files, jira_attachments, confluence_attachments)
    if not requirement.text.strip():
        raise HTTPException(400, "No usable requirement text was extracted.")

    job_id = uuid.uuid4().hex[:12]
    job = Job(id=job_id, org_id=org_id, user_id=user_id)
    JOBS[job_id] = job
    # Committed synchronously (not via the request-scoped `session`, which only commits
    # after this handler returns) so the background thread's own DB session can see the
    # row immediately instead of racing it.
    with session_scope() as db_session:
        db_repo.create_generation_job(db_session, job_id, org_id, user_id)
    threading.Thread(
        target=_run_job, args=(job, requirement, org_llm_client, model_name, org_id, user_id), daemon=True
    ).start()
    return JSONResponse({"job_id": job_id})


def _job_summary(job_id: str, deliverable: QADeliverable) -> dict:
    return {
        "job_id": job_id,
        "title": deliverable.title,
        "executive_summary": deliverable.executive_summary,
        "counts": {
            "test_scenarios": len(deliverable.test_scenarios),
            "test_cases": len(deliverable.test_cases),
            "risks": len(deliverable.risks),
            "gaps": len(deliverable.gap_analysis.items),
            "open_questions": len(deliverable.questions_for_product_owner),
            "duplicates_skipped": len(deliverable.duplicate_test_cases_skipped),
        },
        "report_markdown": export_markdown(deliverable),
        "downloads": {
            "report_md": f"/api/jobs/{job_id}/report.md",
            "test_cases_xlsx": f"/api/jobs/{job_id}/test_cases.xlsx",
            "deliverable_json": f"/api/jobs/{job_id}/deliverable.json",
            "traceability_json": f"/api/jobs/{job_id}/traceability.json",
            "requirements_docx": f"/api/jobs/{job_id}/requirements_and_gaps.docx",
            "requirements_pdf": f"/api/jobs/{job_id}/requirements_and_gaps.pdf",
        },
    }


def _load_deliverable_from_disk(job_id: str) -> Optional[QADeliverable]:
    """Reconstructs a finished job's deliverable from its persisted artifact file —
    used when the in-memory Job is gone (server restarted, or a different worker
    process than the one that ran the job is serving this request)."""
    path = OUTPUT_ROOT / job_id / "deliverable.json"
    if not path.exists():
        return None
    return QADeliverable.model_validate_json(path.read_text(encoding="utf-8"))


class _JobView:
    """Common shape both the live in-memory Job and a DB/disk-reconstructed job
    expose to the endpoints below, so they don't need two separate code paths."""

    def __init__(self, job_id: str, org_id: Optional[int], status: str, messages: List[str], error: Optional[str]):
        self.id = job_id
        self.org_id = org_id
        self.status = status
        self.messages = messages
        self.error = error


def _resolve_job(job_id: str, session: Session) -> Optional[_JobView]:
    """Fast path: the job is still tracked in this process's memory. Fallback: load
    its durable status/messages from the DB (works after a restart or when a
    different worker process handled the original request)."""
    job = JOBS.get(job_id)
    if job is not None:
        with job.lock:
            return _JobView(job.id, job.org_id, job.status, list(job.messages), job.error)
    db_job = db_repo.get_generation_job(session, job_id)
    if db_job is None:
        return None
    return _JobView(db_job.id, db_job.org_id, db_job.status, db_repo.generation_job_messages(db_job), db_job.error)


def _check_job_access(job_org_id: Optional[int], current_user: Optional[User]) -> None:
    """Ensures a logged-in user can only access their own organization's jobs, once
    Google OAuth is configured (no-op in single-tenant/no-OAuth mode)."""
    if not app_settings.google_oauth_configured:
        return
    user = _require_login(current_user)
    if job_org_id != user.org_id:
        raise HTTPException(404, "Unknown job.")


@app.get("/api/jobs/{job_id}/events")
async def job_events(
    job_id: str,
    current_user: Optional[User] = Depends(get_current_user_optional),
    session: Session = Depends(get_session),
):
    view = _resolve_job(job_id, session)
    if view is None:
        raise HTTPException(404, "Unknown job.")
    _check_job_access(view.org_id, current_user)
    live_job = JOBS.get(job_id)

    async def event_stream():
        # Fallback path (no live in-memory job, e.g. after a restart): the job already
        # finished or failed in a prior process — replay its stored messages once and
        # emit the final event immediately instead of polling a thread that no longer exists.
        if live_job is None:
            for message in view.messages:
                yield f"event: stage\ndata: {json.dumps({'message': message})}\n\n"
            if view.status == "done":
                deliverable = _load_deliverable_from_disk(job_id)
                if deliverable is not None:
                    yield f"event: done\ndata: {json.dumps(_job_summary(job_id, deliverable))}\n\n"
                    return
                yield f"event: error\ndata: {json.dumps({'detail': 'Job finished but its result could not be found.'})}\n\n"
                return
            yield f"event: error\ndata: {json.dumps({'detail': view.error or 'Job is no longer running (server restarted).'})}\n\n"
            return

        sent = 0
        while True:
            with live_job.lock:
                pending = live_job.messages[sent:]
                sent = len(live_job.messages)
                status = live_job.status
                error = live_job.error
                deliverable = live_job.deliverable
            for message in pending:
                yield f"event: stage\ndata: {json.dumps({'message': message})}\n\n"
            if status == "done":
                yield f"event: done\ndata: {json.dumps(_job_summary(job_id, deliverable))}\n\n"
                return
            if status == "error":
                yield f"event: error\ndata: {json.dumps({'detail': error})}\n\n"
                return
            await asyncio.sleep(0.3)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/api/jobs/{job_id}/result")
def job_result(
    job_id: str,
    current_user: Optional[User] = Depends(get_current_user_optional),
    session: Session = Depends(get_session),
):
    view = _resolve_job(job_id, session)
    if view is None:
        raise HTTPException(404, "Unknown job.")
    _check_job_access(view.org_id, current_user)
    if view.status == "running":
        raise HTTPException(409, "Job still running.")
    if view.status == "error":
        raise HTTPException(500, view.error or "Job failed.")
    live_job = JOBS.get(job_id)
    deliverable = live_job.deliverable if live_job is not None else _load_deliverable_from_disk(job_id)
    if deliverable is None:
        raise HTTPException(404, "Job result not found.")
    return JSONResponse(_job_summary(job_id, deliverable))


@app.get("/api/jobs/{job_id}/{artifact}")
def download(
    job_id: str,
    artifact: str,
    current_user: Optional[User] = Depends(get_current_user_optional),
    session: Session = Depends(get_session),
):
    view = _resolve_job(job_id, session)
    if view is not None:
        _check_job_access(view.org_id, current_user)
    filename = _FILE_MAP.get(artifact)
    if not filename:
        raise HTTPException(404, "Unknown artifact.")
    path = OUTPUT_ROOT / job_id / filename
    if not path.exists():
        raise HTTPException(404, "Job or artifact not found.")
    return FileResponse(path, filename=filename)
