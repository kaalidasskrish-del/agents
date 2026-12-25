from agents.defect_triage import DefectTriageInput, TriageFindingInput
from intelligence.defect_triage_engine import (
    build_defect_triage,
    owner_for_category,
    priority_for_severity,
)


def test_priority_and_owner_mappings() -> None:
    assert priority_for_severity("critical") == "urgent"
    assert priority_for_severity("high") == "high"
    assert priority_for_severity("informational") == "low"
    assert priority_for_severity("unexpected") == "medium"

    assert owner_for_category("automation_defect") == "Test automation"
    assert owner_for_category("environment_failure") == "Environment"
    assert owner_for_category("timeout") == "Environment"
    assert owner_for_category("security_issue") == "Security"
    assert owner_for_category("accessibility_issue") == "Frontend"
    assert owner_for_category("application_defect") == "Application team"
    assert owner_for_category("something_new") == "Application team"


def test_triage_clusters_duplicates_and_drafts_tickets() -> None:
    payload = DefectTriageInput(
        execution_run_id="exec-1",
        project_id="project-1",
        correlation_id="corr-1",
        findings=[
            TriageFindingInput(
                failure_finding_stable_id="FA-001",
                test_name="tests.test_orders::test_timeout_one",
                failure_category="timeout",
                severity="high",
                root_cause_hypothesis="The checkout API stopped responding.",
                confidence_score=0.78,
                explanation="Timed out waiting for the order response.",
                recommended_action="Check target responsiveness before retrying.",
                duplicate_group_key="dup-key-1",
                evidence_refs=[{"evidence_type": "screenshot", "artifact_id": "a1"}],
            ),
            TriageFindingInput(
                failure_finding_stable_id="FA-002",
                test_name="tests.test_orders::test_timeout_two",
                failure_category="timeout",
                severity="high",
                root_cause_hypothesis="The checkout API stopped responding.",
                confidence_score=0.78,
                explanation="Timed out waiting for the order response.",
                recommended_action="Check target responsiveness before retrying.",
                duplicate_group_key="dup-key-1",
            ),
            TriageFindingInput(
                failure_finding_stable_id="FA-003",
                test_name="tests.test_orders::test_import",
                failure_category="automation_defect",
                severity="medium",
                root_cause_hypothesis="The generated test imports a missing module.",
                confidence_score=0.75,
                explanation="ModuleNotFoundError in the automation script.",
                recommended_action="Fix the generated automation import.",
                duplicate_group_key="solo-key",
            ),
            TriageFindingInput(
                failure_finding_stable_id="FA-004",
                test_name="tests.test_orders::test_zero_quantity",
                failure_category="application_defect",
                severity="medium",
                root_cause_hypothesis="Order validation accepts zero quantity.",
                confidence_score=0.6,
                explanation="A low-confidence assertion mismatch needs confirmation.",
                recommended_action="Review the order validation rule.",
            ),
        ],
    )

    output = build_defect_triage(payload)

    assert len(output.items) == 4
    assert len(output.clusters) == 1
    assert output.clusters[0]["group_key"] == "dup-key-1"
    assert output.clusters[0]["size"] == 2

    first = output.items[0]
    assert first.priority == "high"
    assert first.suggested_owner == "Environment"
    assert first.cluster_size == 2
    assert first.duplicate_group_key == "dup-key-1"
    assert first.requires_human_review is True
    assert "High-impact severity" in first.review_reason
    assert first.ticket.title.startswith("[HIGH] Timeout failure")
    assert "2 related failures" in first.ticket.title
    assert "Root-cause hypothesis" in first.ticket.description
    assert "Check target responsiveness" in first.ticket.description
    assert "screenshot" in first.ticket.description
    assert "defect-triage" in first.ticket.labels

    automation = output.items[2]
    assert automation.priority == "medium"
    assert automation.suggested_owner == "Test automation"
    assert automation.cluster_size == 1
    assert automation.requires_human_review is False
    assert automation.ticket.labels == ["defect-triage", "automation_defect", "medium"]

    application = output.items[3]
    assert application.suggested_owner == "Application team"
    assert application.requires_human_review is True
    assert "below 0.70" in application.review_reason
    assert "Suspected application-side defect" in application.review_reason
    assert application.cluster_summary == "No other failure shares this signature."


def test_empty_triage_input_produces_explanation() -> None:
    output = build_defect_triage(
        DefectTriageInput(
            execution_run_id="exec-1",
            project_id="project-1",
            correlation_id="corr-1",
            findings=[],
        )
    )
    assert output.items == []
    assert output.clusters == []
    assert "No failed checks" in output.notes