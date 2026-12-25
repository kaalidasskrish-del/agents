"""Test flow runner executing single or chained multi-step API test cases."""

from __future__ import annotations

import re
import time
from typing import Any

import httpx

from api_agent.assertions import (
    _MISSING,
    extract_path_value,
    validate_step_response,
)
from api_agent.auth import AuthHandler, NoAuthHandler
from api_agent.models import (
    ApiFlowStep,
    ApiTestCase,
    CapturedRequest,
    CapturedResponse,
    EnvironmentConfig,
    StepResult,
    TestCaseResult,
    TestGoals,
)
from execution.redaction import redact_secrets

_DOUBLE_BRACE_RE = re.compile(r"\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}")
_SINGLE_BRACE_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")
_SENSITIVE_HEADER_KEYS = {"authorization", "x-api-key", "api-key", "cookie", "set-cookie"}


def _interpolate_string(value: str, context: dict[str, Any]) -> str:
    def _replace_double(match: re.Match[str]) -> str:
        key = match.group(1)
        return str(context[key]) if key in context else match.group(0)

    def _replace_single(match: re.Match[str]) -> str:
        key = match.group(1)
        return str(context[key]) if key in context else match.group(0)

    rendered = _DOUBLE_BRACE_RE.sub(_replace_double, value)
    return _SINGLE_BRACE_RE.sub(_replace_single, rendered)


def interpolate_value(value: Any, context: dict[str, Any]) -> Any:
    """Recursively substitute `{{var}}` / `{var}` placeholders inside strings, dicts, and lists."""
    if isinstance(value, str):
        # Exact placeholder match preserves non-string types (e.g. int/bool).
        exact = _DOUBLE_BRACE_RE.fullmatch(value.strip())
        if exact and exact.group(1) in context:
            return context[exact.group(1)]
        return _interpolate_string(value, context)
    if isinstance(value, dict):
        return {k: interpolate_value(v, context) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate_value(item, context) for item in value]
    return value


def _redact_headers(headers: dict[str, str]) -> dict[str, str]:
    sanitized: dict[str, str] = {}
    for key, val in headers.items():
        if key.lower() in _SENSITIVE_HEADER_KEYS:
            sanitized[key] = "[REDACTED]"
        else:
            sanitized[key] = redact_secrets(str(val))
    return sanitized


def _render_path(step: ApiFlowStep, context: dict[str, Any]) -> str:
    combined = dict(context)
    combined.update(step.path_params)
    return _interpolate_string(step.path, combined)


async def execute_test_case(
    client: httpx.AsyncClient,
    test_case: ApiTestCase,
    env: EnvironmentConfig,
    auth_handler: AuthHandler,
    goals: TestGoals,
    *,
    iteration: int = 1,
) -> TestCaseResult:
    """Execute every step of `test_case`, chaining extracted variables across steps."""
    started = time.monotonic()
    context: dict[str, Any] = dict(env.variables)
    step_results: list[StepResult] = []
    case_passed = True
    case_error: str | None = None
    base_url = env.base_url.rstrip("/")

    for step in test_case.steps:
        rendered_path = _render_path(step, context)
        url = f"{base_url}{rendered_path if rendered_path.startswith('/') else '/' + rendered_path}"
        headers: dict[str, str] = {"Accept": "application/json"}
        headers.update({k: str(interpolate_value(v, context)) for k, v in env.default_headers.items()})
        headers.update({k: str(interpolate_value(v, context)) for k, v in step.headers.items()})
        query_params: dict[str, Any] = {
            k: interpolate_value(v, context) for k, v in step.query_params.items()
        }
        body = interpolate_value(step.body, context) if step.body is not None else None

        active_auth: AuthHandler = NoAuthHandler() if step.skip_auth else auth_handler
        try:
            await active_auth.apply(client, headers, query_params)
        except Exception as exc:
            captured_req = CapturedRequest(
                method=step.method.upper(),
                url=url,
                headers=_redact_headers(headers),
                query_params=query_params,
                body=body,
            )
            step_results.append(
                StepResult(
                    step_id=step.step_id,
                    name=step.name,
                    passed=False,
                    request=captured_req,
                    error=f"Authentication error: {exc}",
                )
            )
            case_passed = False
            case_error = f"Step '{step.step_id}' authentication failed: {exc}"
            break

        req_started = time.monotonic()
        try:
            response = await client.request(
                step.method.upper(),
                url,
                headers=headers,
                params=query_params or None,
                json=body if body is not None else None,
                timeout=env.timeout_seconds,
            )
            # Automatic token refresh retry once on 401 when using auth.
            if response.status_code == 401 and not step.skip_auth and not isinstance(active_auth, NoAuthHandler):
                await active_auth.apply(client, headers, query_params, force_refresh=True)
                response = await client.request(
                    step.method.upper(),
                    url,
                    headers=headers,
                    params=query_params or None,
                    json=body if body is not None else None,
                    timeout=env.timeout_seconds,
                )
        except httpx.HTTPError as exc:
            captured_req = CapturedRequest(
                method=step.method.upper(),
                url=url,
                headers=_redact_headers(headers),
                query_params=query_params,
                body=body,
            )
            step_results.append(
                StepResult(
                    step_id=step.step_id,
                    name=step.name,
                    passed=False,
                    request=captured_req,
                    error=f"HTTP error: {exc}",
                )
            )
            case_passed = False
            case_error = f"Step '{step.step_id}' transport error: {exc}"
            break

        elapsed_ms = int((time.monotonic() - req_started) * 1000)
        parsed_body: Any = None
        ctype = response.headers.get("content-type", "")
        if "json" in ctype.lower() and response.content:
            try:
                parsed_body = response.json()
            except ValueError:
                parsed_body = None

        captured_req = CapturedRequest(
            method=step.method.upper(),
            url=url,
            headers=_redact_headers(headers),
            query_params=query_params,
            body=body,
        )
        captured_resp = CapturedResponse(
            status_code=response.status_code,
            headers=_redact_headers(dict(response.headers)),
            body=parsed_body,
            body_text_excerpt=redact_secrets(response.text[:1000]),
            elapsed_ms=elapsed_ms,
        )

        assertions = validate_step_response(step, captured_resp, goals, case_id=test_case.case_id)
        step_passed = all(a.passed for a in assertions if a.severity == "error")

        # Extract values for downstream chained steps.
        extracted: dict[str, Any] = {}
        if parsed_body is not None:
            for var_name, path_expr in step.extract.items():
                val = extract_path_value(parsed_body, path_expr)
                if val is not _MISSING:
                    extracted[var_name] = val
                    context[var_name] = val

        step_results.append(
            StepResult(
                step_id=step.step_id,
                name=step.name,
                passed=step_passed,
                request=captured_req,
                response=captured_resp,
                assertions=assertions,
                extracted_vars=extracted,
            )
        )
        if not step_passed:
            case_passed = False
            # Stop chaining downstream steps if a prerequisite step failed.
            if len(test_case.steps) > 1 and step.extract:
                case_error = f"Chain halted at step '{step.step_id}' because prerequisite failed."
                break

    duration_ms = int((time.monotonic() - started) * 1000)
    return TestCaseResult(
        case_id=test_case.case_id,
        title=test_case.title,
        test_type=test_case.test_type,
        passed=case_passed,
        iteration=iteration,
        revision=test_case.revision,
        duration_ms=duration_ms,
        step_results=step_results,
        refinement_notes=list(test_case.refinement_notes),
        error=case_error,
    )
