"""Command-line interface for the AI QA Test Design Agent.

Examples:
    python main.py generate --text "Users should be able to upload a driver's license..."
    python main.py generate --file requirements/PROJ-1234.docx
    python main.py generate --jira PROJ-1234
    python main.py generate --confluence https://yoursite.atlassian.net/wiki/spaces/QA/pages/12345/Spec
    python main.py generate --link https://example.com/requirements.pdf
    python main.py generate --jira PROJ-1234 --file notes.docx --text "Also consider SSO users."
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional

import typer
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn

from app.export.excel_exporter import export_excel
from app.export.markdown_exporter import export_markdown
from app.export.docx_exporter import export_requirements_docx
from app.export.pdf_exporter import export_requirements_pdf
from app.export.traceability_exporter import export_deliverable_json, export_traceability_json
from app.ingestion.jira_client import write_back_test_cases
from app.ingestion.requirement_builder import NoRequirementSourceError, build_combined_requirement
from app.llm.usage_tracker import record_run, start_run
from app.pipeline.orchestrator import run_pipeline
from app.config import settings

app = typer.Typer(help="AI QA Test Design Agent — enterprise test case generation.")
console = Console()


@app.command()
def config():
    """Show which integrations are currently configured."""
    console.print(f"LLM configured: {settings.llm_configured} (model: {settings.openai_model})")
    console.print(f"Jira configured: {settings.jira_configured}")
    console.print(f"Confluence configured: {settings.confluence_configured}")


@app.command()
def generate(
    text: Optional[str] = typer.Option(None, help="Raw requirement text (can be combined with other sources)."),
    file: List[Path] = typer.Option(
        [], "--file", help="Path to a requirement document (docx/pdf/xlsx/txt/image). Repeatable for multiple files."
    ),
    jira: Optional[str] = typer.Option(None, help="Jira issue key, e.g. PROJ-1234. Optional."),
    confluence: Optional[str] = typer.Option(
        None, help="Confluence page URL or bare page ID. Optional."
    ),
    link: Optional[str] = typer.Option(
        None, help="Generic URL to a document or webpage to use as requirement context. Optional."
    ),
    jira_attachments: bool = typer.Option(
        False, "--jira-attachments", help="Also read PDF/DOC file(s) attached to the Jira issue. Off by default."
    ),
    confluence_attachments: bool = typer.Option(
        False, "--confluence-attachments", help="Also read PDF/DOC file(s) attached to the Confluence page. Off by default."
    ),
    title: Optional[str] = typer.Option(None, help="Optional report title override."),
    output_dir: Path = typer.Option(Path("output"), help="Directory to write report artifacts into."),
    run_id: Optional[str] = typer.Option(
        None, help="Override the checkpoint run ID (default: derived from the requirement content)."
    ),
    fresh: bool = typer.Option(
        False, "--fresh", help="Ignore any existing checkpoints for this run and start over."
    ),
    jira_writeback_project: Optional[str] = typer.Option(
        None, help="Jira project key to create one issue per generated test case in (e.g. QA)."
    ),
    jira_writeback_parent: Optional[str] = typer.Option(
        None, help="Optional Jira issue key to link each created test case issue to."
    ),
    jira_writeback_issue_type: str = typer.Option(
        "Task", help="Jira issue type name to create for each test case (e.g. 'Test' if Xray/Zephyr is installed)."
    ),
    jira_max_siblings: Optional[int] = typer.Option(
        None, help="Cap on sibling issues (under the same parent/epic) to pull for context. Default: JIRA_MAX_SIBLINGS env var (20)."
    ),
    yes: bool = typer.Option(False, "--yes", help="Skip the Jira write-back confirmation prompt."),
):
    """Analyze a requirement and generate the full QA deliverable set.

    Jira, Confluence, file(s), a link, and free text are all optional and can be combined —
    provide any one of them, or any mix, as long as at least one is given.
    """
    try:
        requirement = build_combined_requirement(
            text=text,
            file_paths=file,
            jira_key=jira,
            confluence_page=confluence,
            link=link,
            title=title,
            jira_max_siblings=jira_max_siblings,
            include_jira_attachments=jira_attachments,
            include_confluence_attachments=confluence_attachments,
            on_progress=lambda message: console.print(f"[cyan]{message}[/cyan]"),
        )
    except NoRequirementSourceError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)

    if not requirement.text or not requirement.text.strip():
        console.print("[red]No usable requirement text was extracted.[/red]")
        raise typer.Exit(code=1)

    output_dir.mkdir(parents=True, exist_ok=True)

    run_started = start_run()
    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task("Starting pipeline...", total=None)

        def on_stage(message: str) -> None:
            progress.update(task, description=message)

        deliverable = run_pipeline(requirement, on_stage=on_stage, run_id=run_id, fresh=fresh)

    record_run(
        run_started,
        title=deliverable.title,
        source_type=deliverable.source_type,
        model=settings.openai_model,
        test_scenarios=len(deliverable.test_scenarios),
        test_cases=len(deliverable.test_cases),
        duplicates_skipped=len(deliverable.duplicate_test_cases_skipped),
    )

    report_path = output_dir / "qa_report.md"
    excel_path = output_dir / "test_cases.xlsx"
    json_path = output_dir / "deliverable.json"
    traceability_path = output_dir / "traceability.json"
    requirements_docx_path = output_dir / "requirements_and_gaps.docx"
    requirements_pdf_path = output_dir / "requirements_and_gaps.pdf"

    report_path.write_text(export_markdown(deliverable), encoding="utf-8")
    excel_path.write_bytes(export_excel(deliverable))
    json_path.write_text(export_deliverable_json(deliverable), encoding="utf-8")
    traceability_path.write_text(export_traceability_json(deliverable), encoding="utf-8")
    requirements_docx_path.write_bytes(export_requirements_docx(deliverable))
    requirements_pdf_path.write_bytes(export_requirements_pdf(deliverable))

    console.print(f"[green]Done.[/green] {len(deliverable.test_scenarios)} scenarios, {len(deliverable.test_cases)} test cases generated.")
    if deliverable.duplicate_test_cases_skipped:
        console.print(f"[yellow]Skipped {len(deliverable.duplicate_test_cases_skipped)} duplicate(s) already covered by existing test cases.[/yellow]")
    console.print(f"  Report:                {report_path}")
    console.print(f"  Excel:                 {excel_path}")
    console.print(f"  JSON:                  {json_path}")
    console.print(f"  Traceability:          {traceability_path}")
    console.print(f"  Requirements & Gaps (Word): {requirements_docx_path}")
    console.print(f"  Requirements & Gaps (PDF):  {requirements_pdf_path}")

    if jira_writeback_project:
        if not yes:
            confirmed = typer.confirm(
                f"This will create {len(deliverable.test_cases)} new '{jira_writeback_issue_type}' issue(s) in "
                f"Jira project '{jira_writeback_project}'"
                + (f", linked to {jira_writeback_parent}" if jira_writeback_parent else "")
                + ". Continue?"
            )
            if not confirmed:
                console.print("[yellow]Skipped Jira write-back.[/yellow]")
                raise typer.Exit(code=0)

        console.print(f"[cyan]Creating Jira issues in project {jira_writeback_project}...[/cyan]")
        created, errors = write_back_test_cases(
            jira_writeback_project,
            deliverable.test_cases,
            issue_type_name=jira_writeback_issue_type,
            parent_issue_key=jira_writeback_parent,
        )
        for link in deliverable.traceability_matrix:
            if link.test_case_ref in created:
                link.jira_test_issue_ref = created[link.test_case_ref]
        traceability_path.write_text(export_traceability_json(deliverable), encoding="utf-8")

        console.print(f"[green]Created {len(created)}/{len(deliverable.test_cases)} Jira issue(s).[/green]")
        if errors:
            console.print(f"[red]{len(errors)} failed:[/red]")
            for err in errors:
                console.print(f"  - {err}")


if __name__ == "__main__":
    app()
