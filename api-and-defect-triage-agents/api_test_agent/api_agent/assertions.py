"""Assertion engine validating status codes, headers, schemas, business rules, and errors."""

from __future__ import annotations

import re
from typing import Any

from api_agent.models import (
    ApiFlowStep,
    AssertionResult,
    BusinessRule,
    CapturedResponse,
    HeaderRule,
    TestGoals,
)
from api_agent.schema_validator import validate_against_schema

_ERROR_LEAK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"traceback \(most recent call last\)", re.IGNORECASE),
    re.compile(r"\bstack trace\b", re.IGNORECASE),
    re.compile(r"at\s+[A-Za-z0-9_.$]+\([^)]*:\d+:\d+\)"),
    re.compile(r"sql syntax|sqlalchemy\.exc|psycopg", re.IGNORECASE),
)

_MISSING = object()


def extract_path_value(data: Any, path: str) -> Any:
    """Resolve a dot/index path like `'user.id'`, `'items.0.sku'`, or `'$.data.balance'`."""
    cleaned = path.strip()
    if cleaned.startswith("$."):
        cleaned = cleaned[2:]
    elif cleaned == "$":
        return data
    if not cleaned:
        return data

    current: Any = data
    # Normalize bracket indexing like items[0].id -> items.0.id
    normalized = re.sub(r"\[(\d+)\]", r".\1", cleaned)
    for token in normalized.split("."):
        if not token:
            continue
        if isinstance(current, dict):
            if token in current:
                current = current[token]
            else:
                return _MISSING
        elif isinstance(current, list) and token.isdigit():
            idx = int(token)
            if 0 <= idx < len(current):
                current = current[idx]
            else:
                return _MISSING
        else:
            return _MISSING
    return current


def _evaluate_business_rule(body: Any, rule: BusinessRule) -> AssertionResult:
    actual = extract_path_value(body, rule.path)
    op = rule.operator
    expected = rule.expected
    passed = False

    if op == "exists":
        passed = actual is not _MISSING
    elif op == "not_exists":
        passed = actual is _MISSING
    elif actual is _MISSING:
        passed = False
    elif op == "equals":
        passed = actual == expected
    elif op == "not_equals":
        passed = actual != expected
    elif op == "contains":
        if isinstance(actual, (str, list, dict)):
            passed = expected in actual
    elif op == "in":
        if isinstance(expected, (list, tuple, set)):
            passed = actual in expected
    elif op == "matches":
        if isinstance(actual, str) and isinstance(expected, str):
            passed = bool(re.search(expected, actual))
    elif (
        op in {"gt", "gte", "lt", "lte"}
        and isinstance(actual, (int, float))
        and isinstance(expected, (int, float))
    ):
        if op == "gt":
            passed = actual > expected
        elif op == "gte":
            passed = actual >= expected
        elif op == "lt":
            passed = actual < expected
        else:
            passed = actual <= expected

    actual_display = "<missing>" if actual is _MISSING else actual
    return AssertionResult(
        category="business_rule",
        name=rule.name,
        passed=passed,
        expected=f"{rule.path} {op} {expected!r}" if op not in {"exists", "not_exists"} else f"{rule.path} {op}",
        actual=actual_display,
        message=rule.description or (
            f"Business rule '{rule.name}' passed." if passed else f"Business rule '{rule.name}' failed: {rule.path}={actual_display!r}."
        ),
    )


def _evaluate_header_rule(lower_headers: dict[str, str], rule: HeaderRule) -> AssertionResult:
    key = rule.name.lower()
    present = key in lower_headers
    actual = lower_headers.get(key)
    passed = False

    if rule.kind == "present":
        passed = present and bool(actual)
    elif rule.kind == "absent":
        passed = not present
    elif present and actual is not None:
        if rule.kind == "equals":
            passed = actual.lower() == (rule.expected or "").lower()
        elif rule.kind == "contains":
            passed = (rule.expected or "").lower() in actual.lower()
        elif rule.kind == "matches" and rule.expected:
            passed = bool(re.search(rule.expected, actual))

    return AssertionResult(
        category="header",
        name=f"header:{rule.name}",
        passed=passed,
        severity=rule.severity,
        expected=f"{rule.kind}:{rule.expected}" if rule.expected is not None else rule.kind,
        actual=actual,
        message=(
            f"Header '{rule.name}' check ({rule.kind}) passed."
            if passed
            else f"Header '{rule.name}' check ({rule.kind}) failed (actual={actual!r})."
        ),
    )


def validate_step_response(
    step: ApiFlowStep,
    response: CapturedResponse,
    goals: TestGoals,
    *,
    case_id: str,
) -> list[AssertionResult]:
    """Run all configured validations against a captured HTTP response."""
    results: list[AssertionResult] = []
    lower_headers = {k.lower(): v for k, v in response.headers.items()}

    # 1. Status code validation
    expected_statuses = step.expected_statuses or [200]
    status_ok = response.status_code in expected_statuses
    results.append(
        AssertionResult(
            category="status_code",
            name="expected_status_code",
            passed=status_ok,
            expected=expected_statuses,
            actual=response.status_code,
            message=(
                f"Status {response.status_code} matched expected {expected_statuses}."
                if status_ok
                else f"Expected status in {expected_statuses}, got {response.status_code}."
            ),
        )
    )

    # 2. Header validations
    if goals.check_content_type and response.status_code not in {204, 304}:
        ctype = lower_headers.get("content-type", "")
        results.append(
            AssertionResult(
                category="header",
                name="content_type_present",
                passed=bool(ctype),
                expected="non-empty Content-Type",
                actual=ctype or None,
                message=(
                    f"Content-Type header present: {ctype}."
                    if ctype
                    else "Missing Content-Type response header."
                ),
            )
        )

    if goals.check_caching_headers and step.method.upper() == "GET" and response.status_code == 200:
        has_cache = "cache-control" in lower_headers or "etag" in lower_headers
        results.append(
            AssertionResult(
                category="header",
                name="caching_header_present",
                passed=has_cache,
                severity="warning",
                expected="Cache-Control or ETag",
                actual=lower_headers.get("cache-control") or lower_headers.get("etag"),
                message=(
                    "Caching header present."
                    if has_cache
                    else "Missing Cache-Control or ETag header on GET 200 response."
                ),
            )
        )

    if "security_headers" in goals.focus_areas:
        for sec_header in goals.required_security_headers:
            sec_key = sec_header.lower()
            sec_val = lower_headers.get(sec_key)
            results.append(
                AssertionResult(
                    category="header",
                    name=f"security_header:{sec_header}",
                    passed=bool(sec_val),
                    severity="warning",
                    expected=f"{sec_header} header present",
                    actual=sec_val,
                    message=(
                        f"Security header '{sec_header}' present."
                        if sec_val
                        else f"Recommended security header '{sec_header}' is missing."
                    ),
                )
            )

    for h_rule in goals.header_rules:
        results.append(_evaluate_header_rule(lower_headers, h_rule))

    # 3. Response schema validation (OpenAPI JSON Schema)
    if (
        "schema_validation" in goals.focus_areas
        and step.response_schema
        and response.status_code < 400
        and response.status_code != 204
    ):
        schema_errors = validate_against_schema(response.body, step.response_schema)
        if not schema_errors:
            results.append(
                AssertionResult(
                    category="schema",
                    name="openapi_response_schema",
                    passed=True,
                    expected="matches OpenAPI schema",
                    actual="valid",
                    message="Response body matches the OpenAPI response schema.",
                )
            )
        else:
            first_msgs = "; ".join(f"{e.path}: {e.message}" for e in schema_errors[:5])
            results.append(
                AssertionResult(
                    category="schema",
                    name="openapi_response_schema",
                    passed=False,
                    expected="matches OpenAPI schema",
                    actual=first_msgs,
                    message=f"Schema validation failed ({len(schema_errors)} issue(s)): {first_msgs}",
                )
            )

    # 4. Business rules (step-scoped + globally scoped matching rules)
    if "business_rules" in goals.focus_areas and response.status_code < 400:
        applicable_rules = list(step.business_rules)
        for rule in goals.business_rules:
            if rule.case_id and rule.case_id != case_id:
                continue
            if not rule.case_id and step.test_type in {"negative", "auth", "error_handling"}:
                continue
            if rule.method and rule.method.upper() != step.method.upper():
                continue
            if rule.endpoint_path and rule.endpoint_path != step.path:
                continue
            applicable_rules.append(rule)
        for rule in applicable_rules:
            results.append(_evaluate_business_rule(response.body, rule))

    # 5. Error handling & negative test safety checks
    if response.status_code >= 400 or step.test_type in {"negative", "error_handling", "auth"}:
        body_text = response.body_text_excerpt or ""
        leaked = next((pat.pattern for pat in _ERROR_LEAK_PATTERNS if pat.search(body_text)), None)
        results.append(
            AssertionResult(
                category="error_handling",
                name="no_internal_error_leak",
                passed=leaked is None,
                expected="no stack trace or internal error leak",
                actual=leaked or "clean",
                message=(
                    "Error response does not leak internal details."
                    if leaked is None
                    else f"Error response may leak internal details (matched {leaked!r})."
                ),
            )
        )

    return results
