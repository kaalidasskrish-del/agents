"""Unified Pipeline Connectors: wires Test Data, API, UI/Visual/A11y, Defect Triage, and Requirement agents."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
from pathlib import Path
from typing import Any


def _find_repo_root(start: Path) -> Path:
    for candidate in (start, start.parent, Path(__file__).resolve().parent.parent):
        if (candidate / "test-data-agent").is_dir() or (candidate / "api-and-defect-triage-agents").is_dir():
            return candidate
    return start


def run_test_data_stage(
    out_dir: Path,
    *,
    workspace_root: Path | None = None,
    schema: dict[str, Any] | None = None,
    record_count: int = 5,
    seed: int = 42,
) -> dict[str, Any]:
    """Run SyntheticDataAgent from test-data-agent and save test_data.json."""
    root = _find_repo_root(workspace_root or Path.cwd())
    engine_dir = root / "test-data-agent"
    if not engine_dir.is_dir():
        return {"status": "skipped", "reason": "test-data-agent not found"}

    if str(engine_dir) not in sys.path:
        sys.path.insert(0, str(engine_dir))

    mod = importlib.import_module("agents.synthetic_data_agent")
    SyntheticDataAgent = mod.SyntheticDataAgent

    default_schema = schema or {
        "users": {
            "fields": {
                "user_id": {"type": "string", "primary_key": True, "prefix": "U", "nullable": False},
                "name": {"type": "string", "max_length": 100, "pii": "name"},
                "email": {"type": "string", "format": "email", "pii": "email"},
                "role": {"type": "string", "enum": ["admin", "user"]},
                "isActive": {"type": "boolean"},
            }
        },
        "orders": {
            "fields": {
                "order_id": {"type": "string", "primary_key": True, "prefix": "O", "nullable": False},
                "user_id": {"type": "string", "foreign_key": "users.user_id", "nullable": False},
                "amount": {"type": "float", "min": 1.0, "max": 5000.0},
            }
        },
    }

    res = SyntheticDataAgent(seed=seed).run({
        "schema": default_schema,
        "record_count": record_count,
        "mask_pii": True,
        "seed": seed,
    })
    payload = res.to_dict()
    (out_dir / "test_data.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def run_api_agent_stage(
    out_dir: Path,
    *,
    workspace_root: Path | None = None,
    openapi_spec: str | None = None,
    base_url: str | None = None,
    transport: Any = None,
) -> dict[str, Any] | None:
    """Run ApiTestingAgent from api-and-defect-triage-agents/api_test_agent when spec and base_url are provided."""
    if not openapi_spec or not base_url:
        return None

    root = _find_repo_root(workspace_root or Path.cwd())
    api_dir = root / "api-and-defect-triage-agents" / "api_test_agent"
    if not api_dir.is_dir():
        return None

    if str(api_dir) not in sys.path:
        sys.path.insert(0, str(api_dir))

    agent_mod = importlib.import_module("api_agent.agent")
    models_mod = importlib.import_module("api_agent.models")

    req = models_mod.ApiAgentRunRequest(
        openapi_spec=openapi_spec,
        environment=models_mod.EnvironmentConfig(name="ci", base_url=base_url),
    )
    agent = agent_mod.ApiTestingAgent(transport=transport)
    report = asyncio.run(agent.run(req))
    report_dict = report.model_dump(mode="json")
    (out_dir / "api_agent_report.json").write_text(json.dumps(report_dict, indent=2), encoding="utf-8")
    return report_dict


def run_defect_triage_stage(
    out_dir: Path,
    failures: list[dict[str, Any]],
    *,
    workspace_root: Path | None = None,
    build_id: str = "local",
) -> dict[str, Any]:
    """Run Defect Triage Agent from api-and-defect-triage-agents/defect_triage_agent on collected failures."""
    root = _find_repo_root(workspace_root or Path.cwd())
    triage_dir = root / "api-and-defect-triage-agents" / "defect_triage_agent"
    if not triage_dir.is_dir():
        return {"status": "skipped", "reason": "defect_triage_agent not found"}

    if str(triage_dir) not in sys.path:
        sys.path.insert(0, str(triage_dir))

    import importlib.util

    def _load_file(mod_name: str, file_path: Path):
        spec = importlib.util.spec_from_file_location(mod_name, file_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        return mod

    models_mod = _load_file("agents.defect_triage", triage_dir / "agents" / "defect_triage.py")
    engine_mod = _load_file("intelligence.defect_triage_engine", triage_dir / "intelligence" / "defect_triage_engine.py")

    findings = [
        models_mod.TriageFindingInput(
            failure_finding_stable_id=f.get("id", f"F-{idx + 1}"),
            test_name=f.get("name", "unknown"),
            failure_category=f.get("category", "unknown"),
            severity=f.get("severity", "high"),
            root_cause_hypothesis=f.get("hypothesis", ""),
            confidence_score=float(f.get("confidence", 0.8)),
            explanation=f.get("explanation", ""),
            recommended_action=f.get("recommended_action", "Investigate failure logs."),
            duplicate_group_key=f.get("group_key"),
            evidence_refs=f.get("evidence_refs", []),
        )
        for idx, f in enumerate(failures)
    ]

    triage_input = models_mod.DefectTriageInput(
        execution_run_id=f"run-{build_id}",
        project_id="unified-qa-pipeline",
        correlation_id=f"corr-{build_id}",
        findings=findings,
    )
    output = engine_mod.build_defect_triage(triage_input).model_dump(mode="json")
    (out_dir / "defect_triage.json").write_text(json.dumps(output, indent=2), encoding="utf-8")
    return output
