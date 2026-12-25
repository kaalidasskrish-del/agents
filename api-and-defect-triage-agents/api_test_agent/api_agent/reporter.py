"""Human-readable Markdown and summary builder for API Testing Agent reports."""

from __future__ import annotations

from api_agent.models import ApiAgentReport, ApiAgentSummary


def compute_summary(report: ApiAgentReport, *, duration_ms: int) -> ApiAgentSummary:
    total_cases = len(report.results)
    passed_cases = sum(1 for r in report.results if r.passed)
    failed_cases = total_cases - passed_cases

    total_steps = 0
    passed_steps = 0
    total_assertions = 0
    passed_assertions = 0

    for case_res in report.results:
        for step_res in case_res.step_results:
            total_steps += 1
            if step_res.passed:
                passed_steps += 1
            for assertion in step_res.assertions:
                if assertion.severity == "error":
                    total_assertions += 1
                    if assertion.passed:
                        passed_assertions += 1

    pass_rate = round((passed_cases / total_cases) * 100.0, 2) if total_cases else 100.0
    return ApiAgentSummary(
        total_cases=total_cases,
        passed_cases=passed_cases,
        failed_cases=failed_cases,
        total_steps=total_steps,
        passed_steps=passed_steps,
        failed_steps=total_steps - passed_steps,
        total_assertions=total_assertions,
        passed_assertions=passed_assertions,
        failed_assertions=total_assertions - passed_assertions,
        pass_rate=pass_rate,
        iterations_run=len(report.iterations),
        all_passed=(failed_cases == 0 and total_cases > 0),
        duration_ms=duration_ms,
    )


def render_markdown_report(report: ApiAgentReport) -> str:
    """Render a concise human-readable Markdown evidence report."""
    s = report.summary
    status_badge = "PASS" if s.all_passed else "FAIL"
    lines: list[str] = [
        f"# API Testing Agent Report — {status_badge}",
        "",
        f"- **Run ID:** `{report.run_id}`",
        f"- **Spec:** {report.spec_title} (`{report.spec_version}`)",
        f"- **Environment:** `{report.environment_name}` (`{report.target_base_url}`)",
        f"- **Auth Type:** `{report.auth_type}`",
        f"- **Planner Mode:** `{report.planner_mode}`",
        f"- **Tool Loop Iterations:** {s.iterations_run}",
        f"- **Duration:** {s.duration_ms} ms",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| Test Cases | {s.passed_cases}/{s.total_cases} passed ({s.pass_rate}%) |",
        f"| API Steps | {s.passed_steps}/{s.total_steps} passed |",
        f"| Assertions | {s.passed_assertions}/{s.total_assertions} passed |",
        "",
        "## Test Loop History",
        "",
    ]
    for it in report.iterations:
        lines.append(
            f"- **Iteration {it.iteration}:** {it.passed_cases}/{it.total_cases} passed"
            + (f" — refined: {', '.join(it.refined_case_ids)}" if it.refined_case_ids else "")
        )
    lines.extend(["", "## Test Cases", ""])
    for res in report.results:
        icon = "PASS" if res.passed else "FAIL"
        lines.append(f"### [{icon}] {res.case_id} — {res.title} (`{res.test_type}`)")
        if res.error:
            lines.append(f"- **Error:** {res.error}")
        for note in res.refinement_notes:
            lines.append(f"- **Refinement:** {note}")
        for step in res.step_results:
            step_icon = "PASS" if step.passed else "FAIL"
            status_code = step.response.status_code if step.response else "ERR"
            lines.append(
                f"- `{step_icon}` **{step.request.method} {step.request.url}** → `{status_code}` ({step.name})"
            )
            for assertion in step.assertions:
                if not assertion.passed:
                    lines.append(
                        f"  - [{assertion.severity.upper()}] `{assertion.category}/{assertion.name}`: {assertion.message}"
                    )
        lines.append("")

    if report.warnings:
        lines.extend(["## Warnings", ""])
        for warning in report.warnings:
            lines.append(f"- {warning}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"
