"""Pydantic contracts for the autonomous API Testing Agent."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

AuthType = Literal["none", "api_key", "bearer", "basic", "oauth2_client_credentials"]
FocusArea = Literal[
    "critical_paths",
    "edge_cases",
    "negative_tests",
    "security_headers",
    "crud_flows",
    "schema_validation",
    "business_rules",
    "auth",
]
RuleOperator = Literal[
    "equals",
    "not_equals",
    "exists",
    "not_exists",
    "contains",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "matches",
]
HeaderRuleKind = Literal["present", "equals", "contains", "matches", "absent"]
AssertionCategory = Literal["status_code", "header", "schema", "business_rule", "error_handling"]


class AuthConfig(BaseModel):
    """Authentication configuration for API requests."""

    auth_type: AuthType = "none"
    # API key auth
    api_key: str | None = None
    api_key_name: str = "X-API-Key"
    api_key_in: Literal["header", "query", "cookie"] = "header"
    # Bearer token auth
    bearer_token: str | None = None
    # Basic auth
    username: str | None = None
    password: str | None = None
    # OAuth 2.0 client credentials
    token_url: str | None = None
    client_id: str | None = None
    client_secret: str | None = None
    scope: str | None = None
    audience: str | None = None
    extra_token_params: dict[str, str] = Field(default_factory=dict)


class EnvironmentConfig(BaseModel):
    """Target environment base URL and reusable variables."""

    name: str = "default"
    base_url: str = Field(min_length=1, max_length=2048)
    variables: dict[str, Any] = Field(default_factory=dict)
    default_headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=15.0, gt=0, le=120.0)
    verify_ssl: bool = True


class BusinessRule(BaseModel):
    """Declarative business rule evaluated against JSON response body."""

    name: str
    description: str = ""
    path: str = Field(description="Dot/index path into response JSON, e.g. 'data.balance' or 'items.0.id'")
    operator: RuleOperator = "exists"
    expected: Any = None
    # Optional scoping to specific endpoints
    method: str | None = None
    endpoint_path: str | None = None
    case_id: str | None = None


class HeaderRule(BaseModel):
    """Declarative response header assertion."""

    name: str
    kind: HeaderRuleKind = "present"
    expected: str | None = None
    severity: Literal["error", "warning"] = "error"


class TestGoals(BaseModel):
    """Test focus areas, filtering, and validation toggles."""

    focus_areas: list[FocusArea] = Field(
        default_factory=lambda: [
            "critical_paths",
            "edge_cases",
            "negative_tests",
            "security_headers",
            "crud_flows",
            "schema_validation",
            "business_rules",
        ]
    )
    include_paths: list[str] = Field(default_factory=list)
    exclude_paths: list[str] = Field(default_factory=list)
    required_security_headers: list[str] = Field(
        default_factory=lambda: ["x-content-type-options"]
    )
    check_content_type: bool = True
    check_caching_headers: bool = False
    business_rules: list[BusinessRule] = Field(default_factory=list)
    header_rules: list[HeaderRule] = Field(default_factory=list)
    max_iterations: int = Field(default=3, ge=1, le=10)
    max_cases: int = Field(default=100, ge=1, le=500)


class ApiFlowStep(BaseModel):
    """A single step inside a chained multi-call API flow."""

    step_id: str
    name: str
    method: str
    path: str
    path_params: dict[str, Any] = Field(default_factory=dict)
    query_params: dict[str, Any] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    body: Any = None
    expected_statuses: list[int] = Field(default_factory=lambda: [200])
    response_schema: dict[str, Any] | None = None
    extract: dict[str, str] = Field(
        default_factory=dict,
        description="Mapping of variable_name -> dot path in response JSON (e.g. {'user_id': 'id'}).",
    )
    business_rules: list[BusinessRule] = Field(default_factory=list)
    skip_auth: bool = False
    test_type: Literal["positive", "negative", "boundary", "auth", "error_handling"] = "positive"


class ApiTestCase(BaseModel):
    """Planned API test case (single request or multi-step chain)."""

    case_id: str
    title: str
    test_type: Literal[
        "positive",
        "negative",
        "boundary",
        "auth",
        "error_handling",
        "crud_flow",
        "security",
    ] = "positive"
    description: str = ""
    steps: list[ApiFlowStep] = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)
    revision: int = 1
    refinement_notes: list[str] = Field(default_factory=list)


class ParsedOperation(BaseModel):
    """Normalized endpoint operation parsed from an OpenAPI specification."""

    operation_id: str | None = None
    method: str
    path: str
    summary: str = ""
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    parameters: list[dict[str, Any]] = Field(default_factory=list)
    request_body_schema: dict[str, Any] | None = None
    request_body_required: bool = False
    request_body_example: Any = None
    request_content_type: str = "application/json"
    responses: dict[str, dict[str, Any]] = Field(default_factory=dict)
    security: list[dict[str, list[str]]] = Field(default_factory=list)
    deprecated: bool = False


class ParsedOpenAPISpec(BaseModel):
    """Structured representation of a parsed OpenAPI 3.x or Swagger 2.0 spec."""

    title: str = "Untitled API"
    version: str = "0.0.0"
    spec_version: str = "3.0.0"
    servers: list[str] = Field(default_factory=list)
    security_schemes: dict[str, dict[str, Any]] = Field(default_factory=dict)
    global_security: list[dict[str, list[str]]] = Field(default_factory=list)
    operations: list[ParsedOperation] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class AssertionResult(BaseModel):
    """Outcome of one validation check on an HTTP response."""

    category: AssertionCategory
    name: str
    passed: bool
    severity: Literal["error", "warning"] = "error"
    expected: Any = None
    actual: Any = None
    message: str = ""


class CapturedRequest(BaseModel):
    """Redacted snapshot of an outgoing HTTP request."""

    method: str
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    query_params: dict[str, Any] = Field(default_factory=dict)
    body: Any = None


class CapturedResponse(BaseModel):
    """Redacted snapshot of an incoming HTTP response."""

    status_code: int
    headers: dict[str, str] = Field(default_factory=dict)
    body: Any = None
    body_text_excerpt: str = ""
    elapsed_ms: int = 0


class StepResult(BaseModel):
    """Execution evidence for one API call step."""

    step_id: str
    name: str
    passed: bool
    request: CapturedRequest
    response: CapturedResponse | None = None
    assertions: list[AssertionResult] = Field(default_factory=list)
    extracted_vars: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class TestCaseResult(BaseModel):
    """Execution evidence for a test case (single call or chained flow)."""

    case_id: str
    title: str
    test_type: str
    passed: bool
    iteration: int
    revision: int
    duration_ms: int = 0
    step_results: list[StepResult] = Field(default_factory=list)
    refinement_notes: list[str] = Field(default_factory=list)
    error: str | None = None


class LoopIterationRecord(BaseModel):
    """Audit record for one PLAN -> USE TOOLS -> OBSERVE -> REFINE cycle."""

    iteration: int
    phase_log: list[str] = Field(default_factory=list)
    total_cases: int = 0
    passed_cases: int = 0
    failed_cases: int = 0
    refined_case_ids: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ApiAgentSummary(BaseModel):
    """Aggregate pass/fail summary for the report."""

    total_cases: int = 0
    passed_cases: int = 0
    failed_cases: int = 0
    total_steps: int = 0
    passed_steps: int = 0
    failed_steps: int = 0
    total_assertions: int = 0
    passed_assertions: int = 0
    failed_assertions: int = 0
    pass_rate: float = 0.0
    iterations_run: int = 0
    all_passed: bool = False
    duration_ms: int = 0


class ApiAgentReport(BaseModel):
    """Full machine-readable evidence report produced by the API Testing Agent."""

    run_id: str
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    spec_title: str = ""
    spec_version: str = ""
    environment_name: str = "default"
    target_base_url: str = ""
    auth_type: AuthType = "none"
    planner_mode: Literal["rule_based", "llm_assisted"] = "rule_based"
    summary: ApiAgentSummary = Field(default_factory=ApiAgentSummary)
    results: list[TestCaseResult] = Field(default_factory=list)
    iterations: list[LoopIterationRecord] = Field(default_factory=list)
    logs: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    markdown_report: str = ""


class ApiAgentRunRequest(BaseModel):
    """Top-level input bundle to invoke the API Testing Agent."""

    openapi_spec: dict[str, Any] | str
    environment: EnvironmentConfig
    auth: AuthConfig = Field(default_factory=AuthConfig)
    goals: TestGoals = Field(default_factory=TestGoals)
    custom_flows: list[ApiTestCase] = Field(default_factory=list)
