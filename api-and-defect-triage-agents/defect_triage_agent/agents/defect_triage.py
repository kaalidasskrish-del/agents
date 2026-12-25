from __future__ import annotations

from pydantic import BaseModel, Field


class TriageFindingInput(BaseModel):
    failure_finding_stable_id: str
    test_name: str
    failure_category: str
    severity: str
    root_cause_hypothesis: str = ""
    confidence_score: float = Field(ge=0, le=1)
    explanation: str = ""
    recommended_action: str = ""
    duplicate_group_key: str | None = None
    is_confirmed_defect: bool = False
    evidence_refs: list = Field(default_factory=list)


class DefectTriageInput(BaseModel):
    execution_run_id: str
    project_id: str
    correlation_id: str
    findings: list[TriageFindingInput] = Field(default_factory=list)


class TriageTicketDraft(BaseModel):
    title: str
    description: str
    labels: list[str] = Field(default_factory=list)


class DefectTriageItem(BaseModel):
    failure_finding_stable_id: str
    test_name: str
    failure_category: str
    severity: str
    priority: str
    suggested_owner: str
    duplicate_group_key: str | None = None
    cluster_size: int = Field(default=1, ge=1)
    cluster_summary: str
    ticket: TriageTicketDraft
    requires_human_review: bool
    review_reason: str
    confidence_score: float = Field(ge=0, le=1)


class DefectTriageOutput(BaseModel):
    items: list[DefectTriageItem] = Field(default_factory=list)
    clusters: list[dict] = Field(default_factory=list)
    notes: str = ""