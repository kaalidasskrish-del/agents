"""Autonomous API Testing Agent executing PLAN -> USE TOOLS -> OBSERVE -> REFINE loop."""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime

import httpx

from api_agent.auth import AuthHandlerError, build_auth_handler
from api_agent.flow_runner import execute_test_case
from api_agent.models import (
    ApiAgentReport,
    ApiAgentRunRequest,
    ApiTestCase,
    LoopIterationRecord,
    TestCaseResult,
)
from api_agent.openapi_parser import parse_openapi_spec
from api_agent.planner import plan_test_cases, refine_failed_cases
from api_agent.reporter import compute_summary, render_markdown_report


class ApiTestingAgent:
    """Autonomous agent that reads OpenAPI specs, executes chained API tests, validates, and refines."""

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def run(self, request: ApiAgentRunRequest) -> ApiAgentReport:
        started_monotonic = time.monotonic()
        run_id = f"api-agent-{uuid.uuid4().hex[:12]}"
        logs: list[str] = []

        # Step 1: Read & understand OpenAPI specification
        logs.append("[PLAN] Parsing OpenAPI specification.")
        spec = parse_openapi_spec(request.openapi_spec)
        logs.append(
            f"[PLAN] Parsed '{spec.title}' v{spec.version} ({len(spec.operations)} operations, "
            f"{len(spec.security_schemes)} security schemes)."
        )

        # Build authentication handler
        warnings = list(spec.warnings)
        try:
            auth_handler = build_auth_handler(request.auth)
        except AuthHandlerError as exc:
            raise ValueError(f"Invalid authentication configuration: {exc}") from exc

        # Step 2: Plan test cases (endpoints, schemas, examples, CRUD flows, negative/auth/edge tests)
        planned_cases: list[ApiTestCase] = plan_test_cases(
            spec,
            request.goals,
            request.auth,
            custom_flows=request.custom_flows,
        )
        logs.append(f"[PLAN] Planned {len(planned_cases)} test case(s).")

        latest_results: dict[str, TestCaseResult] = {}
        iterations: list[LoopIterationRecord] = []
        pending_cases = list(planned_cases)

        async with httpx.AsyncClient(
            verify=request.environment.verify_ssl,
            timeout=request.environment.timeout_seconds,
            transport=self._transport,
        ) as client:
            for iteration in range(1, request.goals.max_iterations + 1):
                phase_log = ["PLAN", "USE_TOOLS", "OBSERVE"]
                logs.append(
                    f"[ITER {iteration}] USE_TOOLS: executing {len(pending_cases)} test case(s)."
                )
                iter_results: list[TestCaseResult] = []
                for case in pending_cases:
                    res = await execute_test_case(
                        client,
                        case,
                        request.environment,
                        auth_handler,
                        request.goals,
                        iteration=iteration,
                    )
                    iter_results.append(res)
                    latest_results[case.case_id] = res

                all_current = [latest_results[c.case_id] for c in planned_cases if c.case_id in latest_results]
                passed_count = sum(1 for r in all_current if r.passed)
                failed_count = len(all_current) - passed_count
                logs.append(
                    f"[ITER {iteration}] OBSERVE: {passed_count}/{len(all_current)} passed, {failed_count} failed."
                )

                if failed_count == 0 or iteration == request.goals.max_iterations:
                    iterations.append(
                        LoopIterationRecord(
                            iteration=iteration,
                            phase_log=phase_log,
                            total_cases=len(all_current),
                            passed_cases=passed_count,
                            failed_cases=failed_count,
                        )
                    )
                    break

                # REFINE failed cases for the next iteration
                phase_log.append("REFINE")
                failed_ids = {r.case_id for r in all_current if not r.passed}
                failed_cases_input = [c for c in planned_cases if c.case_id in failed_ids]
                refined_cases, ref_notes = refine_failed_cases(failed_cases_input, iter_results)
                refined_ids = [c.case_id for c in refined_cases if c.refinement_notes and c.revision > 1]
                # Keep refined only if at least one case was meaningfully updated
                if not ref_notes:
                    logs.append(
                        f"[ITER {iteration}] REFINE: no actionable refinements found; stopping loop."
                    )
                    iterations.append(
                        LoopIterationRecord(
                            iteration=iteration,
                            phase_log=phase_log,
                            total_cases=len(all_current),
                            passed_cases=passed_count,
                            failed_cases=failed_count,
                            notes=["No actionable refinements found."],
                        )
                    )
                    break

                refined_map = {c.case_id: c for c in refined_cases}
                planned_cases = [refined_map.get(c.case_id, c) for c in planned_cases]
                pending_cases = [c for c in refined_cases if c.case_id in {r.case_id for r in iter_results if not r.passed}]
                logs.append(f"[ITER {iteration}] REFINE: updated {len(refined_ids)} case(s): {refined_ids}.")
                iterations.append(
                    LoopIterationRecord(
                        iteration=iteration,
                        phase_log=phase_log,
                        total_cases=len(all_current),
                        passed_cases=passed_count,
                        failed_cases=failed_count,
                        refined_case_ids=refined_ids,
                        notes=ref_notes,
                    )
                )

        duration_ms = int((time.monotonic() - started_monotonic) * 1000)
        ordered_results = [latest_results[c.case_id] for c in planned_cases if c.case_id in latest_results]
        report = ApiAgentReport(
            run_id=run_id,
            completed_at=datetime.now(UTC),
            spec_title=spec.title,
            spec_version=spec.version,
            environment_name=request.environment.name,
            target_base_url=request.environment.base_url,
            auth_type=request.auth.auth_type,
            planner_mode="rule_based",
            results=ordered_results,
            iterations=iterations,
            logs=logs,
            warnings=warnings,
        )
        report.summary = compute_summary(report, duration_ms=duration_ms)
        report.markdown_report = render_markdown_report(report)
        return report
