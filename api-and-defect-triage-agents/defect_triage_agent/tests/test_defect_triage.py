import uuid

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.api.test_task002_identity import register
from tests.conftest import unique_email

from softwaretestpilot_api.domain.automation_enums import AutomationProjectStatus
from softwaretestpilot_api.domain.execution_enums import ExecutionRunStatus
from softwaretestpilot_api.domain.import_enums import ImportSourceType, ImportStatus
from softwaretestpilot_api.domain.intelligence_enums import (
    FailureCategory,
    FindingSeverity,
    IntelligenceRunStatus,
    TriagePriority,
    TriageReviewStatus,
)
from softwaretestpilot_api.domain.workflow_enums import (
    AgentExecutionStatus,
    WorkflowRunStatus,
    WorkflowType,
)
from softwaretestpilot_api.infrastructure.models.automation_entities import AutomationProject
from softwaretestpilot_api.infrastructure.models.execution_entities import ExecutionRun
from softwaretestpilot_api.infrastructure.models.import_entities import (
    ProjectImport,
    ProjectVersion,
)
from softwaretestpilot_api.infrastructure.models.intelligence_entities import (
    DefectTriageItemRecord,
)
from softwaretestpilot_api.infrastructure.models.workflow_entities import (
    WorkflowRun,
)


async def _workspace_project(client: AsyncClient) -> tuple[dict, dict]:
    workspace = (
        await client.post("/api/v1/workspaces", json={"name": "Triage workspace"})
    ).json()
    project = (
        await client.post(
            f"/api/v1/workspaces/{workspace['id']}/projects",
            json={"name": "Triage project"},
        )
    ).json()
    return workspace, project


async def _seed_triage(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    workspace_id: uuid.UUID,
    project_id: uuid.UUID,
) -> tuple[uuid.UUID, uuid.UUID]:

    version_id = uuid.uuid4()
    import_id = uuid.uuid4()
    exec_wf_id = uuid.uuid4()
    intel_wf_id = uuid.uuid4()
    agent_id = uuid.uuid4()
    auto_id = uuid.uuid4()
    exec_id = uuid.uuid4()
    analysis_id = uuid.uuid4()
    finding_id = uuid.uuid4()
    triage_id = uuid.uuid4()

    async with session_factory() as session:
        session.add(
            ProjectImport(
                id=import_id,
                workspace_id=workspace_id,
                project_id=project_id,
                source_type=ImportSourceType.zip,
                source_reference="seed.zip",
                status=ImportStatus.completed,
            )
        )
        session.add(
            ProjectVersion(
                id=version_id,
                workspace_id=workspace_id,
                project_id=project_id,
                import_id=import_id,
                version_number=1,
                label="v1",
            )
        )
        await session.flush()
        session.add(
            WorkflowRun(
                id=exec_wf_id,
                workspace_id=workspace_id,
                project_id=project_id,
                project_version_id=version_id,
                workflow_type=WorkflowType.test_execution,
                status=WorkflowRunStatus.completed,
                correlation_id="exec-corr",
            )
        )
        session.add(
            WorkflowRun(
                id=intel_wf_id,
                workspace_id=workspace_id,
                project_id=project_id,
                project_version_id=version_id,
                workflow_type=WorkflowType.post_execution_intelligence,
                status=WorkflowRunStatus.completed,
                correlation_id="corr",
            )
        )
        session.add(
            type("AgentExecution", (), {"id": agent_id, "workspace_id": workspace_id, "project_id": project_id, "workflow_run_id": exec_wf_id, "agent_id": "api_automation", "agent_version": "1.0.0", "status": AgentExecutionStatus.completed, "correlation_id": "agent"})(
                __init__=lambda self, **kw: None
            )
        )
        await session.flush()
        session.add(
            AutomationProject(
                id=auto_id,
                workspace_id=workspace_id,
                project_id=project_id,
                project_version_id=version_id,
                workflow_run_id=exec_wf_id,
                agent_execution_id=agent_id,
                target_frameworks=["pytest"],
                status=AutomationProjectStatus.approved,
            )
        )
        await session.flush()
        session.add(
            ExecutionRun(
                id=exec_id,
                workspace_id=workspace_id,
                project_id=project_id,
                project_version_id=version_id,
                automation_project_id=auto_id,
                workflow_run_id=exec_wf_id,
                correlation_id="exec-corr",
                idempotency_key="triage-k1",
                target_base_url="http://127.0.0.1:1",
                status=ExecutionRunStatus.failed,
                runner_mode="docker",
            )
        )
        await session.flush()
        session.add(
            type("FailureAnalysisRun", (), {"id": analysis_id, "workspace_id": workspace_id, "project_id": project_id, "execution_run_id": exec_id, "workflow_run_id": intel_wf_id, "correlation_id": "corr", "status": IntelligenceRunStatus.completed})(
                __init__=lambda self, **kw: None
            )
        )
        await session.flush()
        session.add(
            type("FailureFinding", (), {"id": finding_id, "finding_stable_id": "FA-TRIAGE-001", "failure_analysis_run_id": analysis_id, "workspace_id": workspace_id, "project_id": project_id, "execution_run_id": exec_id, "test_name": "test_orders::test_zero_quantity", "failure_category": FailureCategory.application_defect, "severity": FindingSeverity.high, "root_cause_hypothesis": "Zero quantity is accepted.", "confidence_score": 0.82, "explanation": "The order endpoint accepted invalid input.", "recommended_action": "Reject zero quantity with HTTP 400.", "analysis_status": type("FindingAnalysisStatus", (), {"completed": "completed"})(), "review_status": "open", "duplicate_group_key": "dup-1", "is_confirmed_defect": False, "metadata_json": {"nodeid": "test_orders::test_zero_quantity"}})(
                __init__=lambda self, **kw: None
            )
        )
        await session.flush()
        session.add(
            DefectTriageItemRecord(
                id=triage_id,
                triage_stable_id="TRG-TRIAGE-001",
                failure_analysis_run_id=analysis_id,
                failure_finding_id=finding_id,
                workspace_id=workspace_id,
                project_id=project_id,
                execution_run_id=exec_id,
                test_name="test_orders::test_zero_quantity",
                failure_category=FailureCategory.application_defect,
                severity=FindingSeverity.high,
                priority=TriagePriority.high,
                suggested_owner="Application team",
                duplicate_group_key="dup-1",
                cluster_size=2,
                cluster_summary="2 related failures share signature dup-1.",
                ticket_title="[HIGH] Application defect in test_orders::test_zero_quantity",
                ticket_description="Draft ticket description.",
                ticket_labels=["defect-triage", "application_defect", "high"],
                requires_human_review=True,
                review_status=TriageReviewStatus.pending,
                review_reason="Suspected application-side defect needs human confirmation.",
                confidence_score=0.82,
                metadata_json={"finding_stable_id": "FA-TRIAGE-001"},
            )
        )
        await session.commit()
    return analysis_id, triage_id


async def test_failure_detail_exposes_triage_items(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await register(client, unique_email("triage-detail"))
    workspace, project = await _workspace_project(client)
    analysis_id, triage_id = await _seed_triage(
        session_factory,
        workspace_id=uuid.UUID(workspace["id"]),
        project_id=uuid.UUID(project["id"]),
    )

    response = await client.get(
        f"/api/v1/workspaces/{workspace['id']}/projects/{project['id']}/failure-analyses/{analysis_id}"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["findings"]) == 1
    assert len(body["triage_items"]) == 1
    item = body["triage_items"][0]
    assert item["id"] == str(triage_id)
    assert item["priority"] == "high"
    assert item["suggested_owner"] == "Application team"
    assert item["cluster_size"] == 2
    assert item["requires_human_review"] is True
    assert item["review_status"] == "pending"
    assert item["ticket_title"].startswith("[HIGH]")
    assert item["ticket_labels"] == ["defect-triage", "application_defect", "high"]


async def test_update_triage_review_status(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await register(client, unique_email("triage-review"))
    workspace, project = await _workspace_project(client)
    _, triage_id = await _seed_triage(
        session_factory,
        workspace_id=uuid.UUID(workspace["id"]),
        project_id=uuid.UUID(project["id"]),
    )

    response = await client.patch(
        f"/api/v1/workspaces/{workspace['id']}/projects/{project['id']}/defect-triage-items/{triage_id}",
        json={"review_status": "approved"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["review_status"] == "approved"

    async with session_factory() as session:
        item = await session.get(DefectTriageItemRecord, triage_id)
        assert item is not None
        assert item.review_status == TriageReviewStatus.approved

    invalid = await client.patch(
        f"/api/v1/workspaces/{workspace['id']}/projects/{project['id']}/defect-triage-items/{triage_id}",
        json={"review_status": "bogus"},
    )
    assert invalid.status_code == 422