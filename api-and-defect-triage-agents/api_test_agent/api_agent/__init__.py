"""Autonomous API Testing Agent package for SoftwareTestPilot."""

from api_agent.agent import ApiTestingAgent
from api_agent.auth import (
    ApiKeyAuthHandler,
    AuthHandlerError,
    BasicAuthHandler,
    BearerAuthHandler,
    NoAuthHandler,
    OAuth2ClientCredentialsHandler,
    build_auth_handler,
)
from api_agent.models import (
    ApiAgentReport,
    ApiAgentRunRequest,
    ApiAgentSummary,
    ApiFlowStep,
    ApiTestCase,
    AssertionResult,
    AuthConfig,
    BusinessRule,
    CapturedRequest,
    CapturedResponse,
    EnvironmentConfig,
    HeaderRule,
    LoopIterationRecord,
    ParsedOpenAPISpec,
    ParsedOperation,
    StepResult,
    TestCaseResult,
    TestGoals,
)
from api_agent.openapi_parser import (
    OpenAPIParseError,
    parse_openapi_spec,
)
from api_agent.planner import plan_test_cases
from api_agent.reporter import render_markdown_report
from api_agent.schema_validator import (
    SchemaValidationError,
    validate_against_schema,
)

__all__ = [
    "ApiAgentReport",
    "ApiAgentRunRequest",
    "ApiAgentSummary",
    "ApiFlowStep",
    "ApiKeyAuthHandler",
    "ApiTestCase",
    "ApiTestingAgent",
    "AssertionResult",
    "AuthConfig",
    "AuthHandlerError",
    "BasicAuthHandler",
    "BearerAuthHandler",
    "BusinessRule",
    "CapturedRequest",
    "CapturedResponse",
    "EnvironmentConfig",
    "HeaderRule",
    "LoopIterationRecord",
    "NoAuthHandler",
    "OAuth2ClientCredentialsHandler",
    "OpenAPIParseError",
    "ParsedOpenAPISpec",
    "ParsedOperation",
    "SchemaValidationError",
    "StepResult",
    "TestCaseResult",
    "TestGoals",
    "build_auth_handler",
    "parse_openapi_spec",
    "plan_test_cases",
    "render_markdown_report",
    "validate_against_schema",
]
