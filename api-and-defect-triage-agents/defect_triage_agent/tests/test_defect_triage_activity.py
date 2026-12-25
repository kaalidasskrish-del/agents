import uuid
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from softwaretestpilot_api.domain.automation_enums import (
    AutomationApprovalStatus,
    AutomationArtifactType,
    AutomationProjectStatus,
)
from softwaretestpilot_api.domain.execution_enums import (
    ExecutionEvidenceType,
    ExecutionRunStatus,
    ExecutionTaskKind,
    ExecutionTaskStatus,
)
from softwaretestpilot_api.domain.execution_enums import TestResultStatus as ExecutionResultStatus
from softwaretestpilot_api.domain.import_enums import ImportSourceType, ImportStatus
from softwaretestpilot_api.domain.intelligence_enums import (
    FailureCategory,
    IntelligenceRunStatus,
    TriagePriority,
    TriageReviewStatus,
)
from softwaretestpilot_api.domain.workflow_enums import (
    AgentExecutionStatus,
    WorkflowRunStatus,
    WorkflowType,
)
from softwaretestpilot_api.infrastructure.models.automation_entities import (
    AutomationArtifact,
    AutomationProject,
)
from softwaretestpilot_api.infrastructure.models.execution_entities import (
    ExecutionArtifact,
    ExecutionRun,
    ExecutionTask,
    ExecutionTestResult,
)
from softwaretestpilot_api.infrastructure.models.import_entities import (
    ProjectImport,
    ProjectVersion,
)
from softwaretestpilot_api.infrastructure.models.intelligence_entities import (
    DefectTriageItemRecord,
    FailureAnalysisRun,
    FailureFinding,
    IntelligenceEvent,
    QualityAssessmentRun,
)
from softwaretestpilot_api.infrastructure.models.workflow_entities import (
    AgentExecution,
    WorkflowRun,
)
from softwaretestpilot_workers.activities.intelligence import (
    provision_intelligence_pipeline,
    run_intelligence_pipeline,
)
from softwaretestpilot_workers.config import get_worker_settings


@pytest.mark.asyncio
async def test_intelligence_pipeline_persists_defect_triage_agent_output(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace_id = uuid.uuid4()
    project_id = uuid.uuid4()
    version_id = uuid.uuid4()
    import_id = uuid.uuid4()
    exec_wf_id = uuid.uuid4()
    agent_id = uuid.uuid4()
    auto_id = uuid.uuid4()
    artifact_id = uuid.uuid4()
    exec_id = uuid.uuid4()
    task_id = uuid.uuid4()
    result_one = uuid.uuid4()
    result_two = uuid.uuid4()

    from softwaretestpilot_api.infrastructure.models.entities import Workspace

    async with session_factory() as session:
        session.add(Workspace(id=workspace_id, name="Triage ws", slug=f"triage-{workspace_id.hex[:8]}"))
        await session.flush()
        session.add(
            type("Project", object.__init__)(id=project_id, workspace_id=workspace_id, name="Triage project", slug=f"triage-proj-{project_id.hex[:8]}")
        )
        await session.flush()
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
        await session.flush()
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
        await session.flush()
        session.add(
            type("AgentExecution", object.__init__)(id=agent_id, workspace_id=workspace_id, project_id=project_id, workflow_run_id=exec_wf_id, agent_id="api_automation", agent_version="1.0.0", status=AgentExecutionStatus.completed, correlation_id="agent")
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
            AutomationArtifact(
                id=artifact_id,
                automation_project_id=auto_id,
                workspace_id=workspace_id,
                project_id=project_id,
                workflow_run_id=exec_wf_id,
                path="tests/api/test_orders.py",
                artifact_type=AutomationArtifactType.api_test,
                language="python",
                content="def test_timeout() -> None:\n    assert False\n",
                version=1,
                approval_status=AutomationApprovalStatus.approved,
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
                idempotency_key="triage-activity-key",
                target_base_url="http://127.0.0.1:8765",
                status=ExecutionRunStatus.failed,
                runner_mode="docker",
            )
        )
        await session.flush()
        session.add(
            ExecutionTask(
                id=task_id,
                execution_run_id=exec_id,
                workspace_id=workspace_id,
                project_id=project_id,
                automation_artifact_id=artifact_id,
                task_kind=ExecutionTaskKind.api_pytest,
                sequence=1,
                artifact_path="tests/api/test_orders.py",
                artifact_version=1,
                status=ExecutionTaskStatus.completed,
            )
        )
        await session.flush()
        session.add(
            ExecutionTestResult(
                id=result_one,
                execution_run_id=exec_id,
                execution_task_id=task_id,
                workspace_id=workspace_id,
                project_id=project_id,
                automation_artifact_id=artifact_id,
                test_name="tests/api/test_orders.py::test_timeout_one",
                status=ExecutionResultStatus.failed,
                failure_message="Timed out 5000ms waiting for locator",
                metadata_json={"nodeid": "tests/api/test_orders.py::test_timeout_one"},
            )
        )
        session.add(
            ExecutionTestResult(
                id=result_two,
                execution_run_id=exec_id,
                execution_task_id=task_id,
                workspace_id=workspace_id,
                project_id=project_id,
                automation_artifact_id=artifact_id,
                test_name="tests/api/test_orders.py::test_timeout_two",
                status=ExecutionResultStatus.failed,
                failure_message="Timed out 9000ms waiting for locator",
                metadata_json={"nodeid": "tests/api/test_orders.py::test_timeout_two"},
            )
        )
        await session.flush()
        session.add(
            ExecutionArtifact(
                execution_run_id=exec_id,
                execution_task_id=task_id,
                test_result_id=result_one,
                workspace_id=workspace_id,
                evidence_type=ExecutionEvidenceType.screenshot,
                silo_key=f"workspaces/{workspace_id}/executions/{exec_id}/shot.png",
                content_type="image/png",
                byte_size=12,
            )
        )
        await session.commit()

    monkeypatch.setenv("STP_AI_PROVIDER", "none")
    get_worker_settings.cache_clear()
    try:
        with patch(
            "softwaretestpilot_workers.activities.intelligence.get_session_factory",
            return_value=session_factory,
        ):
            intel_wf_id = await provision_intelligence_pipeline(str(exec_wf_id))
            assert intel_wf_id
            result = await run_intelligence_pipeline(intel_wf_id)
    finally:
        get_worker_settings.cache_clear()

    assert result == "completed"
    async with session_factory() as session:
        analysis = await session.scalar(select(FailureAnalysisRun))
        quality = await session.scalar(select(QualityAssessmentRun))
        assert analysis is not None
        assert analysis.status == IntelligenceRunStatus.completed
        assert quality is not None
        assert quality.status == IntelligenceRunStatus.completed

        findings = list((await session.scalars(select(FailureFinding))).all())
        assert len(findings) == 2
        assert all(item.failure_category == FailureCategory.timeout for item in findings)
        assert findings[0].duplicate_group_key is not None
        assert findings[0].duplicate_group_key == findings[1].duplicate_group_key

        triage_items = list((await session.scalars(select(DefectTriageItemRecord))).all())
        assert len(triage_items) == 2
        assert all(item.priority == TriagePriority.high for item in triage_items)
        assert all(item.suggested_owner == "Environment" for item in triage_items)
        assert all(item.cluster_size == 2 for item in triage_items)
        assert all(item.requires_human_review for item in triage_items)
        assert all(item.review_status == TriageReviewStatus.pending for item in triage_items)
        assert all(item.ticket_title.startswith("[HIGH] Timeout failure") for item in triage_items)
        assert {item.failure_finding_id for item in triage_items} == {item.id for item in findings}
        assert {item.duplicate_group_key for item in triage_items} == {
            findings[0].duplicate_group_key
        }

        executions = list(
            (
                await session.scalars(
                    select(AgentExecution).where(
                        AgentExecution.workflow_run_id == uuid.UUID(intel_wf_id)
                    )
                )
            ).all()
        )
        by_agent = {item.agent_id: item for item in executions}
        assert set(by_agent) == {
            "failure_analysis",
            "defect_triage",
            "quality_assessment",
        }
        triage_exec = by_agent["defect_triage"]
        assert triage_exec.status == AgentExecutionStatus.completed
        assert triage_exec.provider_name == "rule_based"
        assert triage_exec.model_name == "deterministic-v1"
        assert len(triage_exec.input_payload["findings"]) == 2
        assert len(triage_exec.output_payload["items"]) == 2
        assert triage_exec.output_payload["items"][0]["suggested_owner"] == "Environment"
        assert triage_exec.output_payload["clusters"][0]["size"] == 2

        events = list(
            (
                await session.scalars(
                    select(IntelligenceEvent).where(
                        IntelligenceEvent.event_type == "defect_triage_completed"
                    )
                )
            ).all()
        )
        assert len(events) == 1
        assert events[0].payload["triage_item_count"] == 2