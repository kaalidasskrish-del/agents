# Shift-Left Test Data Engine (`test-data-agent`)

An AI-powered multi-agent system for automated test data provisioning, masking, and synthetic test data generation. Built for **Ab Initio ETL / Teradata** schemas locally via SQLite, with an optional enterprise mode for remote execution and AWS Bedrock/S3 integration.

## Highlights

- **4-agent provisioning pipeline** — sequentially executes `Profiling` → `Subsetting` → `Masking` → `Provisioning` through a single `OrchestratorEngine`.
- **Synthetic test data generation** — `SyntheticDataAgent` generates **valid**, **invalid**, **boundary**, and **combinational** datasets with topological foreign-key ordering and deterministic seeding.
- **Format-preserving PII masking** — detects PII fields and masks them consistently using hash-keyed caching and `Faker`.
- **Dual-mode execution** — works offline with rule-based pattern matching; optional LLM enrichment via **Anthropic Claude** or **AWS Bedrock**.
- **Schema parsing** — parses Ab Initio DML files and Teradata DDL files out of the box.
- **Resilience & persistence** — retries transient failures (up to 3 attempts with linear backoff), enforces skip-flag dependencies, and persists job state in SQLite.
- **REST API & container ready** — FastAPI service with Docker, Kubernetes, and ArgoCD manifests.

## Architecture

Agents never call each other directly. `OrchestratorEngine` passes a shared `context` dictionary through the pipeline, and each agent returns a standardized `AgentResult` (status, timing, payload, warnings, errors, and summary).

```mermaid
flowchart LR
    REQ["HTTP / CLI Request"] --> API["FastAPI<br/>api/main.py"]
    API --> ENG["OrchestratorEngine<br/>orchestrator/engine.py"]
    ENG --> P["1. ProfilingAgent"]
    P --> S["2. SubsettingAgent"]
    S --> M["3. MaskingAgent"]
    M --> V["4. ProvisioningAgent"]
    V --> DB[("Target DB + JSON Report")]
    ENG -.-> SYN["SyntheticDataAgent<br/>/api/v1/generate"]
```

| Agent | Responsibility | Key Output |
|---|---|---|
| **ProfilingAgent** (`agents/profiling_agent.py`) | Parses DML/DDL files, classifies columns (`PII`, `Control`, `SCD-2`, `Key`, `Business`), and infers relationships. Uses Claude/Bedrock when configured. | `profile_report`, `pii_summary` |
| **SubsettingAgent** (`agents/subsetting_agent.py`) | Extracts referentially-intact subsets using an anchor-table strategy with `IN`-subquery joins and FK integrity checks. | `extracted_data` (CSVs) |
| **MaskingAgent** (`agents/masking_agent.py`) | Consistently anonymizes PII (same input → same output) with type-aware `Faker` values (names, addresses, phones, emails, SSNs). | `masked_data` + samples |
| **ProvisioningAgent** (`agents/provisioning_agent.py`) | Loads masked data into the target DB transactionally (with rollback on error) and validates row counts, columns, and `NOT NULL` constraints. | `load_summary`, `validation` |
| **SyntheticDataAgent** (`agents/synthetic_data_agent.py`) | Generates valid, invalid, boundary, and combinational rows from a JSON/dict schema or `profile_report`, keeping cross-table FKs intact. | Generated datasets |

## Quick Start

### Windows (PowerShell)

```powershell
cd test-data-agent

# 1. Create virtual environment and install dependencies
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt --prefer-binary

# 2. (Optional) Configure environment variables
Copy-Item .env.example .env

# 3. Initialize source & target SQLite databases with sample Faker data
python -m utils.db_setup

# 4. Run the end-to-end pipeline demo
python -m orchestrator.demo

# 5. Start the REST API server
uvicorn api.main:app --reload --port 8000
```

### Docker Compose

```bash
docker compose up --build
```

## REST API

Served by FastAPI (`api/main.py`) on port `8000` by default (interactive docs at `http://localhost:8000/docs`).

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/v1/health` | Health check and active LLM mode |
| `GET` | `/api/v1/tables` | List available source tables |
| `POST` | `/api/v1/provision` | Submit and run the full provisioning pipeline synchronously |
| `POST` | `/api/v1/provision/async` | Submit a provisioning job to run in the background |
| `GET` | `/api/v1/status/{request_id}` | Check live job status (in-memory tracker with DB fallback) |
| `GET` | `/api/v1/results/{request_id}` | Retrieve the consolidated report |
| `POST` | `/api/v1/generate` | Generate synthetic test data via `SyntheticDataAgent` |
| `POST` | `/api/v1/cleanup` | Clean up provisioned test data |
| `DELETE` | `/api/v1/cleanup/{request_id}` | Clean up artifacts/data for a specific request |

Example provisioning request:

```bash
curl -X POST http://localhost:8000/api/v1/provision \
  -H "Content-Type: application/json" \
  -d '{
    "scenario": "business_entity_flow",
    "tables": ["stg_business_entity", "business_address_match", "business_credit_score"],
    "record_count": 100,
    "date_range": {"start": "2024-01-01", "end": "2024-12-31"}
  }'
```

## Configuration

Copy `.env.example` to `.env` to override defaults.

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` | `ANTHROPIC` | `ANTHROPIC` or `BEDROCK` |
| `ANTHROPIC_API_KEY` | *(empty)* | Optional Claude API key; falls back to rule-based mode when unset |
| `LLM_MODEL` | `claude-sonnet-4-20250514` | Model identifier |
| `DATABASE_URL` | `sqlite:///./test_data_engine.db` | Source database URL |
| `TARGET_DB_URL` | `sqlite:///./target_test.db` | Target database URL |
| `API_HOST` / `API_PORT` | `0.0.0.0` / `8000` | FastAPI bind host and port |
| `LOG_LEVEL` | `INFO` | Logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |
| `ENTERPRISE_MODE` | `false` | Generate XFR/BTEQ scripts for remote execution instead of running locally |
| `ETL_SSH_HOST` / `ETL_SSH_USER` | *(unset)* | Remote ETL SSH host/user (enterprise mode) |
| `TD_SSH_HOST` / `TD_SSH_USER` | *(unset)* | Remote Teradata SSH host/user (enterprise mode) |
| `MOCK_DATA_DIR`, `KNOWLEDGE_BASE_DIR`, `DML_DIR`, `DDL_DIR` | project subdirs | Override data/schema paths |

## Skip-Flag Rules

Individual pipeline agents can be skipped per request, subject to dependency validation:

- `skip_profiling` — allowed alone.
- `skip_subsetting` — requires `skip_masking=true`.
- `skip_masking` — requires `skip_provisioning=true`.
- `skip_provisioning` — allowed alone.

## Testing

```powershell
python -m pytest tests/ -v
```

Test suites:
- `tests/test_pipeline.py` — end-to-end pipeline, individual agents, validation, edge cases
- `tests/test_api.py` — API endpoints and error handling
- `tests/test_parsers.py` — Ab Initio DML and Teradata DDL parsers
- `tests/test_engine_features.py` — retry logic, skip flags, persistence, enterprise mode, remote execution, Bedrock fallback
- `tests/test_coordinator_status.py` — `AgentCoordinator` and `StatusTracker` lifecycle
- `tests/test_synthetic_data_agent.py` — synthetic valid, invalid, boundary, and combinational generation

## Project Structure

```text
test-data-agent/
├── agents/                 # BaseAgent, Profiling, Subsetting, Masking, Provisioning, SyntheticDataAgent
├── api/                    # FastAPI app (main.py)
├── config/                 # Pattern rules and env-overridable paths (settings.py)
├── docs/                   # WORKFLOW.md, CHANGELOG.md, DEVELOPMENT_NOTES.md
├── k8s/                    # Kubernetes deployment, service, and ingress manifests
├── knowledge_base/         # Generated schema profile reports
├── mock_data/              # Sample Ab Initio DMLs and Teradata DDLs
├── orchestrator/           # OrchestratorEngine, coordinator, status tracker, demo script
├── parsers/                # DML and DDL parsers
├── tests/                  # Pytest suites
├── utils/                  # DB setup, SQLAlchemy helpers, LLM client, S3 storage, remote executor
├── .env.example            # Environment variable template
├── Dockerfile              # Container image definition
├── docker-compose.yml      # Local container setup
├── argocd-application.yaml # GitOps deployment manifest
└── requirements.txt        # Python dependencies
```

## Documentation

- Detailed workflow and diagrams: [docs/WORKFLOW.md](docs/WORKFLOW.md)
- Development notes: [docs/DEVELOPMENT_NOTES.md](docs/DEVELOPMENT_NOTES.md)
- Changelog: [docs/CHANGELOG.md](docs/CHANGELOG.md)
