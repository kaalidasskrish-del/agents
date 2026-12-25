"""Planner and autonomous refiner for the API Testing Agent."""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

from api_agent.models import (
    ApiFlowStep,
    ApiTestCase,
    AuthConfig,
    ParsedOpenAPISpec,
    ParsedOperation,
    TestCaseResult,
    TestGoals,
)
from api_agent.openapi_parser import (
    synthesize_example_from_schema,
    synthesize_invalid_payload,
)

_PATH_PARAM_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")


def _matches_filters(path: str, goals: TestGoals) -> bool:
    if goals.include_paths and not any(pattern in path for pattern in goals.include_paths):
        return False
    return not (goals.exclude_paths and any(pattern in path for pattern in goals.exclude_paths))


def _expected_success_statuses(op: ParsedOperation) -> tuple[list[int], dict[str, Any] | None]:
    success_codes: list[int] = []
    primary_schema: dict[str, Any] | None = None
    for code_str, resp in op.responses.items():
        if code_str.isdigit() and 200 <= int(code_str) < 300:
            code = int(code_str)
            success_codes.append(code)
            if primary_schema is None and isinstance(resp.get("schema"), dict):
                primary_schema = resp["schema"]
        elif code_str == "2XX" and not success_codes:
            success_codes.extend([200, 201, 204])
    if not success_codes:
        default = [201, 200] if op.method == "POST" else [200, 204] if op.method == "DELETE" else [200]
        return default, primary_schema
    return sorted(set(success_codes)), primary_schema


def _build_default_params(op: ParsedOperation) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    path_params: dict[str, Any] = {}
    query_params: dict[str, Any] = {}
    headers: dict[str, str] = {}

    for param in op.parameters:
        name = str(param.get("name") or "")
        location = str(param.get("in") or "")
        if not name:
            continue
        schema = param.get("schema") if isinstance(param.get("schema"), dict) else {}
        if "example" in param:
            val: Any = param["example"]
        else:
            val = synthesize_example_from_schema(schema, name)

        if location == "path":
            path_params[name] = val if val is not None else "1"
        elif location == "query" and param.get("required"):
            query_params[name] = val
        elif location == "header" and param.get("required"):
            headers[name] = str(val)

    for match in _PATH_PARAM_RE.finditer(op.path):
        pname = match.group(1)
        path_params.setdefault(pname, "1")

    return path_params, query_params, headers


def _build_valid_body(op: ParsedOperation) -> Any:
    if op.method not in {"POST", "PUT", "PATCH"}:
        return None
    if op.request_body_example is not None:
        return deepcopy(op.request_body_example)
    if op.request_body_schema:
        return synthesize_example_from_schema(op.request_body_schema)
    return None


def _detect_id_field(schema: dict[str, Any] | None) -> str:
    if isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
        for candidate in ("id", "uuid", "key", "slug", "item_id", "user_id"):
            if candidate in schema["properties"]:
                return candidate
    return "id"


def _plan_crud_flows(operations: list[ParsedOperation]) -> list[ApiTestCase]:
    """Automatically detect CRUD lifecycles like POST /users -> GET /users/{id} -> PUT -> GET -> DELETE."""
    by_method_path = {(op.method, op.path): op for op in operations}
    flows: list[ApiTestCase] = []
    flow_idx = 1

    for (method, path), post_op in by_method_path.items():
        if method != "POST" or "{" in path:
            continue
        base = path.rstrip("/")
        # Find matching item path: /resource/{id}
        item_path: str | None = None
        param_name: str | None = None
        for _, candidate_path in by_method_path:
            if candidate_path.startswith(base + "/{") and candidate_path.endswith("}"):
                inner = candidate_path[len(base) + 2 : -1]
                if "/" not in inner and "{" not in inner:
                    item_path = candidate_path
                    param_name = inner
                    break
        if not item_path or not param_name:
            continue

        get_op = by_method_path.get(("GET", item_path))
        update_op = by_method_path.get(("PUT", item_path)) or by_method_path.get(("PATCH", item_path))
        delete_op = by_method_path.get(("DELETE", item_path))

        # Only build a chain when at least one follow-up operation exists.
        if not (get_op or update_op or delete_op):
            continue

        steps: list[ApiFlowStep] = []
        post_statuses, post_schema = _expected_success_statuses(post_op)
        id_field = _detect_id_field(post_schema)
        create_body = _build_valid_body(post_op)
        steps.append(
            ApiFlowStep(
                step_id=f"crud_{flow_idx}_create",
                name=f"Create via POST {path}",
                method="POST",
                path=path,
                body=create_body,
                expected_statuses=post_statuses,
                response_schema=post_schema,
                extract={param_name: id_field},
            )
        )

        if get_op:
            get_statuses, get_schema = _expected_success_statuses(get_op)
            steps.append(
                ApiFlowStep(
                    step_id=f"crud_{flow_idx}_get",
                    name=f"Read created resource via GET {item_path}",
                    method="GET",
                    path=item_path,
                    expected_statuses=get_statuses,
                    response_schema=get_schema,
                )
            )

        if update_op:
            upd_statuses, upd_schema = _expected_success_statuses(update_op)
            upd_body = _build_valid_body(update_op)
            if isinstance(upd_body, dict):
                # Mutate a string field so update visibly changes state.
                for key, val in upd_body.items():
                    if isinstance(val, str) and "email" not in key.lower() and key != id_field:
                        upd_body[key] = f"{val} (updated)"
                        break
            steps.append(
                ApiFlowStep(
                    step_id=f"crud_{flow_idx}_update",
                    name=f"Update via {update_op.method} {item_path}",
                    method=update_op.method,
                    path=item_path,
                    body=upd_body,
                    expected_statuses=upd_statuses,
                    response_schema=upd_schema,
                )
            )
            if get_op:
                get_statuses, get_schema = _expected_success_statuses(get_op)
                steps.append(
                    ApiFlowStep(
                        step_id=f"crud_{flow_idx}_get_after_update",
                        name=f"Verify update via GET {item_path}",
                        method="GET",
                        path=item_path,
                        expected_statuses=get_statuses,
                        response_schema=get_schema,
                    )
                )

        if delete_op:
            del_statuses, del_schema = _expected_success_statuses(delete_op)
            steps.append(
                ApiFlowStep(
                    step_id=f"crud_{flow_idx}_delete",
                    name=f"Delete via DELETE {item_path}",
                    method="DELETE",
                    path=item_path,
                    expected_statuses=del_statuses,
                    response_schema=del_schema,
                )
            )

        flows.append(
            ApiTestCase(
                case_id=f"FLOW-{flow_idx:03d}",
                title=f"CRUD flow for {base}",
                test_type="crud_flow",
                description="Auto-detected end-to-end chained API flow validating state at every step.",
                steps=steps,
                tags=["crud_flow", base.strip("/") or "root"],
            )
        )
        flow_idx += 1

    return flows


def plan_test_cases(
    spec: ParsedOpenAPISpec,
    goals: TestGoals,
    auth: AuthConfig,
    custom_flows: list[ApiTestCase] | None = None,
) -> list[ApiTestCase]:
    """Generate a structured API test plan from a parsed OpenAPI spec and goals."""
    cases: list[ApiTestCase] = list(custom_flows or [])
    operations = [op for op in spec.operations if _matches_filters(op.path, goals)]
    focus = set(goals.focus_areas)

    # 1. Auto-detected CRUD flow chains (POST -> GET -> PUT -> GET -> DELETE)
    if "crud_flows" in focus:
        cases.extend(_plan_crud_flows(operations))

    case_num = 1
    for op in operations:
        if len(cases) >= goals.max_cases:
            break
        has_path_params = bool(_PATH_PARAM_RE.search(op.path))
        path_params, query_params, headers = _build_default_params(op)
        statuses, resp_schema = _expected_success_statuses(op)
        valid_body = _build_valid_body(op)

        # 2. Critical-path positive test (skip parameterized GET/PUT/DELETE without known ID when covered by CRUD)
        if "critical_paths" in focus and not (has_path_params and op.method in {"GET", "PUT", "PATCH", "DELETE"}):
            cases.append(
                ApiTestCase(
                    case_id=f"API-{case_num:03d}",
                    title=f"{op.method} {op.path} returns expected response",
                    test_type="positive",
                    description=op.summary or f"Validate {op.method} {op.path} contract.",
                    steps=[
                        ApiFlowStep(
                            step_id=f"step_{case_num}",
                            name=f"{op.method} {op.path}",
                            method=op.method,
                            path=op.path,
                            path_params=path_params,
                            query_params=query_params,
                            headers=headers,
                            body=valid_body,
                            expected_statuses=statuses,
                            response_schema=resp_schema,
                            test_type="positive",
                        )
                    ],
                    tags=list(op.tags) + ["positive"],
                )
            )
            case_num += 1

        # 3. Negative / error handling tests
        if "negative_tests" in focus and len(cases) < goals.max_cases:
            if op.method in {"POST", "PUT", "PATCH"} and op.request_body_schema and not has_path_params:
                invalid_body = synthesize_invalid_payload(op.request_body_schema)
                cases.append(
                    ApiTestCase(
                        case_id=f"NEG-{case_num:03d}",
                        title=f"{op.method} {op.path} rejects invalid payload",
                        test_type="negative",
                        description="Verify client error (400/422) without leaking internal details.",
                        steps=[
                            ApiFlowStep(
                                step_id=f"neg_step_{case_num}",
                                name=f"Invalid {op.method} {op.path}",
                                method=op.method,
                                path=op.path,
                                path_params=path_params,
                                query_params=query_params,
                                headers=headers,
                                body=invalid_body,
                                expected_statuses=[400, 422],
                                test_type="negative",
                            )
                        ],
                        tags=list(op.tags) + ["negative"],
                    )
                )
                case_num += 1
            elif has_path_params and op.method in {"GET", "DELETE"}:
                missing_params = {k: "nonexistent-stp-id-999999" for k in path_params}
                cases.append(
                    ApiTestCase(
                        case_id=f"NEG-{case_num:03d}",
                        title=f"{op.method} {op.path} returns 404 for unknown ID",
                        test_type="negative",
                        description="Verify missing resource returns 404 without leaking stack trace.",
                        steps=[
                            ApiFlowStep(
                                step_id=f"neg_step_{case_num}",
                                name=f"Missing resource {op.method} {op.path}",
                                method=op.method,
                                path=op.path,
                                path_params=missing_params,
                                expected_statuses=[404, 400, 422],
                                test_type="negative",
                            )
                        ],
                        tags=list(op.tags) + ["negative"],
                    )
                )
                case_num += 1

        # 4. Boundary / edge-case test when request schema has minLength/minimum
        if (
            "edge_cases" in focus
            and len(cases) < goals.max_cases
            and op.method in {"POST", "PUT", "PATCH"}
            and not has_path_params
            and isinstance(op.request_body_schema, dict)
            and isinstance(op.request_body_schema.get("properties"), dict)
            and isinstance(valid_body, dict)
        ):
            edge_body: dict[str, Any] | None = None
            for pname, pschema in op.request_body_schema["properties"].items():
                if not isinstance(pschema, dict):
                    continue
                if "minLength" in pschema and isinstance(pschema["minLength"], int) and pschema["minLength"] > 0:
                    edge_body = deepcopy(valid_body)
                    edge_body[pname] = "a" * pschema["minLength"]
                    break
                if "minimum" in pschema and isinstance(pschema["minimum"], (int, float)):
                    edge_body = deepcopy(valid_body)
                    edge_body[pname] = pschema["minimum"] + (1 if pschema.get("exclusiveMinimum") is True else 0)
                    break
            if edge_body is not None:
                cases.append(
                    ApiTestCase(
                        case_id=f"EDGE-{case_num:03d}",
                        title=f"{op.method} {op.path} accepts boundary values",
                        test_type="boundary",
                        description="Validate lower-bound schema constraints.",
                        steps=[
                            ApiFlowStep(
                                step_id=f"edge_step_{case_num}",
                                name=f"Boundary {op.method} {op.path}",
                                method=op.method,
                                path=op.path,
                                path_params=path_params,
                                body=edge_body,
                                expected_statuses=statuses,
                                response_schema=resp_schema,
                                test_type="boundary",
                            )
                        ],
                        tags=list(op.tags) + ["edge_case"],
                    )
                )
                case_num += 1

        # 5. Auth check (unauthenticated request against protected endpoint)
        if (
            "auth" in focus
            and len(cases) < goals.max_cases
            and op.security
            and auth.auth_type != "none"
            and not has_path_params
        ):
            cases.append(
                ApiTestCase(
                    case_id=f"AUTH-{case_num:03d}",
                    title=f"{op.method} {op.path} rejects unauthenticated request",
                    test_type="auth",
                    description="Protected operation must reject callers without credentials.",
                    steps=[
                        ApiFlowStep(
                            step_id=f"auth_step_{case_num}",
                            name=f"Unauthenticated {op.method} {op.path}",
                            method=op.method,
                            path=op.path,
                            body=valid_body,
                            expected_statuses=[401, 403],
                            skip_auth=True,
                            test_type="auth",
                        )
                    ],
                    tags=list(op.tags) + ["auth"],
                )
            )
            case_num += 1

    return cases[: goals.max_cases]


def _extract_missing_fields_from_422(body: Any) -> list[str]:
    """Parse FastAPI/Pydantic-style 422 error payloads to find missing required body fields."""
    missing: list[str] = []
    if not isinstance(body, dict):
        return missing
    details = body.get("detail")
    if isinstance(details, list):
        for err in details:
            if not isinstance(err, dict):
                continue
            loc = err.get("loc")
            err_type = str(err.get("type") or "")
            if isinstance(loc, list) and len(loc) >= 2 and loc[0] == "body" and "missing" in err_type:
                missing.append(str(loc[1]))
    return missing


def refine_failed_cases(
    cases: list[ApiTestCase],
    results: list[TestCaseResult],
) -> tuple[list[ApiTestCase], list[str]]:
    """Observe failures and autonomously adjust failing test cases for the next loop iteration."""
    case_map = {c.case_id: c for c in cases}
    refined_ids: list[str] = []
    notes: list[str] = []

    for result in results:
        if result.passed:
            continue
        case = case_map.get(result.case_id)
        if case is None:
            continue
        changed = False
        for step_res in result.step_results:
            if step_res.passed:
                continue
            step = next((s for s in case.steps if s.step_id == step_res.step_id), None)
            if step is None:
                continue

            # Transport failure or 5xx: retry without mutating contract expectations.
            if step_res.response is None or step_res.response.status_code >= 500:
                case.refinement_notes.append(
                    f"Iteration {result.iteration}: retrying '{step.step_id}' after transient failure."
                )
                notes.append(f"{case.case_id}: retry transient failure on {step.step_id}")
                changed = True
                break

            status = step_res.response.status_code
            # Positive case received 422 with missing body field names -> populate missing fields.
            if step.test_type == "positive" and status == 422:
                missing = _extract_missing_fields_from_422(step_res.response.body)
                if missing and isinstance(step.body, dict):
                    for field in missing:
                        if field not in step.body:
                            step.body[field] = f"refined_{field}"
                    case.refinement_notes.append(
                        f"Iteration {result.iteration}: added missing body field(s) {missing} on '{step.step_id}'."
                    )
                    notes.append(f"{case.case_id}: populated missing fields {missing}")
                    changed = True
                    break

            # Positive case got another 2xx status (e.g. 201 instead of 200 or 204 instead of 200) -> broaden 2xx expectation.
            if step.test_type == "positive" and 200 <= status < 300 and status not in step.expected_statuses:
                step.expected_statuses = sorted(set(step.expected_statuses + [status]))
                case.refinement_notes.append(
                    f"Iteration {result.iteration}: accepted observed 2xx status {status} on '{step.step_id}'."
                )
                notes.append(f"{case.case_id}: added observed 2xx status {status}")
                changed = True
                break

        if changed:
            case.revision += 1
            refined_ids.append(case.case_id)

    return list(case_map.values()), notes
