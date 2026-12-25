from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from softwaretestpilot_api.api.deps import get_current_user
from softwaretestpilot_api.infrastructure.models.entities import User
from api_agent import (
    ApiAgentReport,
    ApiAgentRunRequest,
    ApiTestCase,
    ApiTestingAgent,
    AuthConfig,
    OpenAPIParseError,
    ParsedOpenAPISpec,
    TestGoals,
    parse_openapi_spec,
    plan_test_cases,
)

router = APIRouter(prefix="/api-agent", tags=["api-agent"])


class ApiAgentPlanRequest(BaseModel):
    openapi_spec: dict | str
    auth: AuthConfig = Field(default_factory=AuthConfig)
    goals: TestGoals = Field(default_factory=TestGoals)
    custom_flows: list[ApiTestCase] = Field(default_factory=list)


class ApiAgentPlanResponse(BaseModel):
    spec: ParsedOpenAPISpec
    test_cases: list[ApiTestCase]


@router.post("/plan", response_model=ApiAgentPlanResponse)
async def plan_api_tests(
    body: ApiAgentPlanRequest,
    _: User = Depends(get_current_user),
) -> ApiAgentPlanResponse:
    """Parse an OpenAPI JSON/YAML spec and return the planned API test cases and CRUD chains."""
    try:
        spec = parse_openapi_spec(body.openapi_spec)
    except OpenAPIParseError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    cases = plan_test_cases(spec, body.goals, body.auth, custom_flows=body.custom_flows)
    return ApiAgentPlanResponse(spec=spec, test_cases=cases)


@router.post("/run", response_model=ApiAgentReport)
async def run_api_tests(
    body: ApiAgentRunRequest,
    _: User = Depends(get_current_user),
) -> ApiAgentReport:
    """Run the autonomous API Testing Agent loop and return machine + human-readable evidence."""
    agent = ApiTestingAgent()
    try:
        return await agent.run(body)
    except (OpenAPIParseError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
