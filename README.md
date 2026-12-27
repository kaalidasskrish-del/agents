# Unified QA Agent Platform

A **local-first, multi-agent QA platform** that brings your entire software testing workflow into **one web dashboard and one pipeline**.

Instead of juggling separate tools for test planning, test data, security scanning, API testing, UI testing, and bug triage, you point this platform at a project once and run every stage together—with real reports, artifacts, and a final quality gate saved for every run.

---

## What It Does (In Simple Terms)

You give the platform a project (a **ZIP**, **folder**, **local path**, **Git URL**, or the **built-in demo**), describe what changed, and start a run. It then runs **7 stages in order**:

1. **Requirement & Test Design** — Reads your requirement text and turns it into clear test scenarios.
2. **Test Data** — Generates realistic test data (valid, invalid, boundary, and combined cases) and masks sensitive fields (PII).
3. **Security** — Scans code, dependencies, and secrets (Semgrep, pip-audit, Gitleaks) plus optional live header checks.
4. **API Testing** — Reads your OpenAPI/Swagger spec and runs contract and flow tests against your API.
5. **UI, Visual & Accessibility** — Runs Playwright browser tests, visual screenshot diffs, and axe-core accessibility checks.
6. **Defect Triage** — Groups similar failures together, separates facts from guesses, and drafts triage summaries.
7. **Quality Gate & Approval** — Checks all pass/fail rules and waits for a human to approve or reject release.

> **Honest reporting:** If a scanner (like Gitleaks or Semgrep) is missing or a check is skipped, the platform clearly marks it as **Not checked** or **Skipped** instead of pretending it passed.

---

## System Architecture

### High-Level View

The platform has three simple layers:

- **Web UI (`index.html`)** — A single-page dashboard where you start runs, watch live stage progress, inspect results, and manage settings.
- **Platform Backend (`platform/`)** — A FastAPI server that handles project uploads, orchestrates runs, streams live events, stores history under `evidence/`, and optionally connects to an LLM.
- **Specialized Agents (6 modules)** — Independent agents that perform each QA stage and return structured results back to the platform.

```mermaid
flowchart TD
    USER["You (Web Browser)"] --> UI["Web Dashboard (index.html)"]
    UI --> API["Platform Backend (platform/app.py - FastAPI)"]

    API --> STORE["Evidence & Run History (evidence/)"]
    API -.-> LLM["Optional AI (Ollama / OpenAI-compatible)"]

    subgraph PIPELINE["7-Stage QA Pipeline"]
        direction LR
        S1["1. Req & Design"] --> S2["2. Test Data"]
        S2 --> S3["3. Security"]
        S3 --> S4["4. API Testing"]
        S4 --> S5["5. UI & A11y"]
        S5 --> S6["6. Defect Triage"]
        S6 --> S7["7. Quality Gate"]
    end

    API --> PIPELINE
    PIPELINE --> STORE
```

### How Data Flows During a Run

```mermaid
sequenceDiagram
    participant U as User / Browser
    participant P as Platform API (platform/app.py)
    participant A as Stage Agents
    participant E as Evidence Store (evidence/)

    U->>P: Upload project / choose source + click "New run"
    P->>E: Create run folder & record initial config
    loop For each stage (1 to 6)
        P->>A: Run stage with project path & settings
        A-->>P: Return status, findings, logs, and artifacts
        P->>E: Save stage report & outputs
        P-->>U: Stream live updates via /api/runs/{id}/events
    end
    P->>P: Evaluate Quality Gate rules
    P-->>U: Show PASS (awaiting approval) or FAIL + blockers
    U->>P: Approve or Reject release
    P->>E: Save final decision & audit trail
```

---

## The Agents & Modules

Every folder at the root of this repository is a self-contained part of the platform:

| Folder | Role | Key Technologies | What It Produces |
|---|---|---|---|
| `platform/` | **Central Backend & Coordinator** — FastAPI server, run manager, live event streaming, optional auth (`auth.py`), and optional LLM helper (`ai.py`) | FastAPI, Uvicorn, Pydantic, SQLite | REST API, run history, live SSE events |
| `requirement-and-test-design-agent/agent/` | **Stage 1: Requirement & Test Design** — Breaks requirement text into structured test scenarios and coverage plans | Python, deterministic analyzer, optional AI | Test scenarios & design summary |
| `test-data-agent/` | **Stage 2: Test Data** — Profiles schemas (DML/DDL), subsets data with intact foreign keys, masks PII, and generates valid/invalid/boundary/combinational rows | Python, FastAPI, Faker, Pandas, SQLAlchemy | Test datasets & masking reports |
| `cicd-orchestrator-security-agent/` | **Stage 3 & 7: Orchestrator & Security** — Runs SAST, dependency audits, secret scans, optional DAST checks, timeouts, emergency stop, and quality gate rules | Semgrep, pip-audit, Gitleaks, Python | Security findings, gate decision, CI workflows |
| `api-and-defect-triage-agents/api_test_agent/` | **Stage 4: API Testing** — Parses OpenAPI/Swagger specs and runs contract and flow checks against your live API | Python, OpenAPI, HTTP client | API pass/fail & contract report |
| `ui-visual-accessibility-agent/agent/` | **Stage 5: UI, Visual & Accessibility** — Runs plain-English browser tests, screenshot comparisons, and accessibility audits | Node.js, Playwright, Pixelmatch, axe-core | Screenshots, visual diffs, a11y report |
| `api-and-defect-triage-agents/defect_triage_agent/` | **Stage 6: Defect Triage** — Clusters duplicate failures, separates verified facts from hypotheses, and drafts triage notes | Python | Clustered defects & triage summary |

---

## Quality Gate Rules

A run passes the Quality Gate only when required checks actually executed and meet these thresholds:

- **Critical vulnerabilities:** `0`
- **Test pass rate:** at least `80%`
- **Code coverage:** at least `70%`
- **Broken API tests / contracts:** `0`

If any required check fails or was **Not checked**, the gate blocks release approval until resolved.

---

## Quick Start

### Option 1: Windows (Easiest)

Double-click **`run.bat`**, wait for packages to install and the server to start, then open:

```text
http://127.0.0.1:8080
```

### Option 2: Manual Setup (PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r platform\requirements.txt -r test-data-agent\requirements.txt
python -m uvicorn app:app --app-dir platform --port 8080
```

Then open `http://127.0.0.1:8080` in your browser.

### Option 3: Docker Compose

```bash
docker compose up -d --build
```

Then open `http://127.0.0.1:8080`. Evidence and run history are persisted in the `qa-data` Docker volume (`/app/evidence`).

### Optional Scanners (for full Security stage checks)

To avoid **Not checked** results in the Security stage, install:

- **Semgrep:** `pip install semgrep`
- **pip-audit:** installed automatically with `platform/requirements.txt`
- **Gitleaks (8.19+):** download from [github.com/gitleaks/gitleaks/releases](https://github.com/gitleaks/gitleaks/releases) and add it to your `PATH`

---

## Authentication Note

By default, the platform opens **directly into the main dashboard** with no sign-in screen (local admin access is active automatically via `platform/auth.py`).

If you want to enable login and role-based access (`viewer`, `tester`, `approver`, `admin`), set this environment variable before starting the server:

```powershell
$env:QA_REQUIRE_AUTH = "1"
```

---

## Configuration (Environment Variables)

All settings are optional. The platform works completely offline using built-in deterministic rules.

| Variable | Default | Purpose |
|---|---|---|
| `QA_REQUIRE_AUTH` | `0` | Set to `1` to enable login and role-based access control |
| `QA_LLM_URL` | *(unset)* | OpenAI-compatible base URL (e.g. `http://localhost:11434/v1` for Ollama) |
| `QA_LLM_MODEL` | `llama3.1` | Model name to use with `QA_LLM_URL` |
| `QA_LLM_KEY` | *(unset)* | Bearer token for hosted OpenAI-compatible LLM APIs |
| `QA_APPROVAL_KEY` | *(unset)* | Optional shared secret required for approve/reject API calls |
| `QA_USERS_DB` | `evidence/users.db` | Custom path for the SQLite user/session database |
| `QA_MAX_UPLOAD_MB` | `200` | Maximum allowed project upload size (in MB) |

### Example: Connect Local Ollama AI

```powershell
ollama pull llama3.1
$env:QA_LLM_URL = "http://localhost:11434/v1"
$env:QA_LLM_MODEL = "llama3.1"
python -m uvicorn app:app --app-dir platform --port 8080
```

> AI assistance is advisory only—it **never** overrides real scanner results or Quality Gate decisions.

---

## Platform API Reference

Interactive Swagger docs are also available at `http://127.0.0.1:8080/docs` while the server is running.

### Core & Runs

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Serves the web dashboard (`index.html`) |
| `GET` | `/api/health` | Server health check |
| `GET` | `/api/agents` | Lists registered agents and their status |
| `POST` | `/api/runs` | Starts a new QA pipeline run |
| `GET` | `/api/runs` | Lists all runs |
| `GET` | `/api/runs/{run_id}` | Gets details and stage results for one run |
| `GET` | `/api/runs/{run_id}/events` | Streams live run events |
| `POST` | `/api/runs/{run_id}/approve-release` | Approves release for a passing run |
| `POST` | `/api/runs/{run_id}/reject-release` | Rejects release for a run |
| `POST` | `/api/runs/{run_id}/cleanup` | Cleans up temporary artifacts for a run |

### Project Input

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/api/projects/upload` | Uploads a project ZIP archive |
| `POST` | `/api/projects/upload-folder` | Uploads a project folder |
| `POST` | `/api/projects/inspect-path` | Inspects a local directory path |
| `POST` | `/api/projects/clone` | Clones a Git repository URL |

### Safety Controls

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/api/emergency-stop` | Pauses all new runs immediately |
| `POST` | `/api/emergency-clear` | Clears emergency stop so runs can start again |

---

## Project Structure

```text
.
├── index.html                           # Single-page web dashboard
├── run.bat                              # Windows one-click launcher
├── Dockerfile                           # Container build file
├── compose.yaml                         # Docker Compose configuration
├── platform/                            # FastAPI backend, auth, AI helper, run store & tests
├── requirement-and-test-design-agent/   # Stage 1: requirement analysis & test design
├── test-data-agent/                     # Stage 2: test data engine (see test-data-agent/README.md)
├── cicd-orchestrator-security-agent/    # Stage 3 & 7: security scanners, orchestrator & gate
├── api-and-defect-triage-agents/        # Stage 4 (API testing) & Stage 6 (defect triage)
├── ui-visual-accessibility-agent/       # Stage 5: Playwright UI, visual & accessibility agent
├── evidence/                            # Generated run artifacts, logs & DB (gitignored)
├── SETUP_AND_NEXT.md                    # Extended setup notes and roadmap
└── USER_GUIDE.md                        # Short user guide
```

---

## Safety Notes

- Uploaded or linked project tests execute **unsandboxed** on the machine running this platform. Only load repositories you trust.
- Do not expose the server directly to the public internet without HTTPS and authentication (`QA_REQUIRE_AUTH=1`).

---

## Sub-Project Documentation

- [test-data-agent/README.md](test-data-agent/README.md) — Test Data Engine overview, API, and config
- [test-data-agent/docs/WORKFLOW.md](test-data-agent/docs/WORKFLOW.md) — Detailed 4-agent data provisioning workflow
- [SETUP_AND_NEXT.md](SETUP_AND_NEXT.md) — Additional setup details and next steps
- [USER_GUIDE.md](USER_GUIDE.md) — Quick usage guide

