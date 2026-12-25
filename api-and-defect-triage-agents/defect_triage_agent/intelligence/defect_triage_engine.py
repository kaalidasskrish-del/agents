from __future__ import annotations

import json

from agents.defect_triage import (
    DefectTriageInput,
    DefectTriageItem,
    DefectTriageOutput,
    TriageFindingInput,
    TriageTicketDraft,
)

_SEVERITY_TO_PRIORITY = {
    "critical": "urgent",
    "high": "high",
    "medium": "medium",
    "low": "low",
    "informational": "low",
}

_CATEGORY_TO_OWNER = {
    "automation_defect": "Test automation",
    "flaky_behaviour": "Test automation",
    "environment_failure": "Environment",
    "configuration_failure": "Environment",
    "dependency_failure": "Environment",
    "timeout": "Environment",
    "security_issue": "Security",
    "authentication_failure": "Security",
    "accessibility_issue": "Frontend",
    "visual_issue": "Frontend",
    "ui_failure": "Frontend",
    "test_data_failure": "Test data",
    "application_defect": "Application team",
    "business_logic": "Application team",
    "integration_failure": "Application team",
    "unknown": "Application team",
    "insufficient_evidence": "Application team",
}

_CANDIDATE_DEFECT_CATEGORIES = {
    "application_defect",
    "business_logic",
    "integration_failure",
    "security_issue",
    "authentication_failure",
    "accessibility_issue",
    "visual_issue",
    "ui_failure",
}

_UNRESOLVED_CATEGORIES = {"unknown", "insufficient_evidence"}

_CATEGORY_LABELS = {
    "application_defect": "Application defect",
    "automation_defect": "Automation defect",
    "environment_failure": "Environment failure",
    "dependency_failure": "Dependency failure",
    "configuration_failure": "Configuration failure",
    "authentication_failure": "Authentication failure",
    "timeout": "Timeout failure",
    "flaky_behaviour": "Flaky behaviour",
    "test_data_failure": "Test data failure",
    "ui_failure": "UI failure",
    "accessibility_issue": "Accessibility issue",
    "visual_issue": "Visual issue",
    "security_issue": "Security issue",
    "business_logic": "Business logic failure",
    "integration_failure": "Integration failure",
    "insufficient_evidence": "Insufficient evidence",
    "unknown": "Unclassified failure",
}


def priority_for_severity(severity: str) -> str:
    return _SEVERITY_TO_PRIORITY.get(severity.strip().lower(), "medium")


def owner_for_category(category: str) -> str:
    return _CATEGORY_TO_OWNER.get(category.strip().lower(), "Application team")


def category_label(category: str) -> str:
    key = category.strip().lower()
    return _CATEGORY_LABELS.get(key, key.replace("_", " ").title() or "Failure")


def _review_decision(
    finding: TriageFindingInput,
    *,
    priority: str,
) -> tuple[bool, str]:
    category = finding.failure_category.strip().lower()
    reasons: list[str] = []
    if category in _CANDIDATE_DEFECT_CATEGORIES:
        reasons.append("Suspected application-side defect needs human confirmation before filing.")
    if category in _UNRESOLVED_CATEGORIES:
        reasons.append("Evidence is insufficient for autonomous triage.")
    if finding.confidence_score < 0.7:
        reasons.append("Confidence is below 0.70; a person must verify the diagnosis.")
    if priority in {"urgent", "high"}:
        reasons.append("High-impact severity requires human review.")
    if reasons:
        return True, " ".join(reasons)
    if finding.is_confirmed_defect:
        return False, "Confirmed by deterministic failure-analysis rules; ticket draft is ready."
    return False, "Deterministic diagnosis is clear enough to route without human review."


def _format_evidence_ref(ref: object) -> str:
    if isinstance(ref, str):
        return ref
    if isinstance(ref, dict):
        parts = [
            str(ref[key])
            for key in ("evidence_type", "kind", "label", "artifact_id", "silo_key")
            if ref.get(key)
        ]
        return " · ".join(parts) if parts else json.dumps(ref, sort_keys=True, default=str)
    return str(ref)


def _ticket_draft(
    finding: TriageFindingInput,
    *,
    priority: str,
    suggested_owner: str,
    cluster_size: int,
    cluster_summary: str,
) -> TriageTicketDraft:
    label = category_label(finding.failure_category)
    title_suffix = (
        f" ({cluster_size} related failures)" if cluster_size > 1 else ""
    )
    title = f"[{priority.upper()}] {label} in {finding.test_name}{title_suffix}"[:250]

    evidence_lines = [
        f"- {_format_evidence_ref(ref)}" for ref in finding.evidence_refs[:12]
    ] or ["- No structured evidence references attached."]

    description = "\n".join(
        [
            "Defect triage draft for human review",
            "",
            f"Test: {finding.test_name}",
            f"Finding: {finding.failure_finding_stable_id}",
            f"Category: {label} ({finding.failure_category})",
            f"Severity: {finding.severity}",
            f"Priority: {priority}",
            f"Suggested owner: {suggested_owner}",
            f"Confidence: {round(finding.confidence_score * 100)}%",
            f"Related failures: {cluster_size} - {cluster_summary}",
            "",
            "Root-cause hypothesis",
            finding.root_cause_hypothesis or "No hypothesis recorded.",
            "",
            "Explanation",
            finding.explanation or "No explanation recorded.",
            "",
            "Recommended action",
            finding.recommended_action or "Investigate and confirm before filing.",
            "",
            "Evidence references",
            *evidence_lines,
        ]
    )
    labels = list(
        dict.fromkeys(
            [
                "defect-triage",
                finding.failure_category.strip().lower() or "unknown",
                priority,
            ]
        )
    )
    return TriageTicketDraft(title=title, description=description[:8000], labels=labels)


def build_defect_triage(input_data: DefectTriageInput) -> DefectTriageOutput:
    groups: dict[str, list[TriageFindingInput]] = {}
    for finding in input_data.findings:
        key = (finding.duplicate_group_key or "").strip()
        if key:
            groups.setdefault(key, []).append(finding)

    clusters = [
        {
            "group_key": key,
            "finding_stable_ids": [
                finding.failure_finding_stable_id for finding in members
            ],
            "size": len(members),
            "summary": f"{len(members)} related failures share this signature.",
        }
        for key, members in groups.items()
        if len(members) > 1
    ]

    items: list[DefectTriageItem] = []
    for finding in input_data.findings:
        key = (finding.duplicate_group_key or "").strip() or None
        members = groups.get(key, []) if key else []
        cluster_size = max(1, len(members))
        if cluster_size > 1:
            cluster_summary = (
                f"{cluster_size} related failures share signature {key[:12]}."
                if key
                else f"{cluster_size} related failures share this signature."
            )
        else:
            cluster_summary = "No other failure shares this signature."

        priority = priority_for_severity(finding.severity)
        owner = owner_for_category(finding.failure_category)
        requires_review, review_reason = _review_decision(finding, priority=priority)
        ticket = _ticket_draft(
            finding,
            priority=priority,
            suggested_owner=owner,
            cluster_size=cluster_size,
            cluster_summary=cluster_summary,
        )
        items.append(
            DefectTriageItem(
                failure_finding_stable_id=finding.failure_finding_stable_id,
                test_name=finding.test_name,
                failure_category=finding.failure_category,
                severity=finding.severity,
                priority=priority,
                suggested_owner=owner,
                duplicate_group_key=key,
                cluster_size=cluster_size,
                cluster_summary=cluster_summary,
                ticket=ticket,
                requires_human_review=requires_review,
                review_reason=review_reason,
                confidence_score=finding.confidence_score,
            )
        )

    notes = (
        f"Prepared {len(items)} triage item(s) across {len(clusters)} duplicate cluster(s). "
        "Ticket drafts are proposals and are never filed automatically."
        if items
        else "No failed checks were available for defect triage."
    )
    return DefectTriageOutput(items=items, clusters=clusters, notes=notes)