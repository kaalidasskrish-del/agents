"""Exports the Requirement Understanding + Gap Analysis (+ open questions for
the Product Owner) as a Word document — a focused "requirements and gaps"
deliverable, separate from the full Markdown report and the Excel test-asset
workbook.
"""
from __future__ import annotations

from io import BytesIO

from docx import Document
from docx.shared import Pt

from app.models.schemas import QADeliverable


def _add_bullets(doc: Document, items, empty_text: str = "None identified.") -> None:
    if not items:
        doc.add_paragraph(empty_text)
        return
    for item in items:
        doc.add_paragraph(item, style="List Bullet")


def export_requirements_docx(deliverable: QADeliverable) -> bytes:
    """Returns a .docx file (as bytes) covering the executive summary, requirement
    understanding, gap analysis, and open questions for the Product Owner."""
    d = deliverable
    doc = Document()

    doc.add_heading(f"Requirements & Gap Analysis — {d.title}", level=0)
    doc.add_paragraph(f"Source: {d.source_type} | Generated: {d.generated_at.isoformat()}Z")

    doc.add_heading("Executive Summary", level=1)
    doc.add_paragraph(d.executive_summary or "Not generated.")

    ru = d.requirement_understanding
    doc.add_heading("Requirement Understanding", level=1)
    doc.add_paragraph(ru.summary or "Not generated.")

    doc.add_heading("Business Goal", level=2)
    doc.add_paragraph(ru.business_goal or "-")
    doc.add_heading("User Goal", level=2)
    doc.add_paragraph(ru.user_goal or "-")

    for label, items in [
        ("Functional Requirements", ru.functional_requirements),
        ("Non-Functional Requirements", ru.non_functional_requirements),
        ("Dependencies", ru.dependencies),
        ("Integrations", ru.integrations),
        ("Constraints", ru.constraints),
        ("Assumptions", ru.assumptions),
    ]:
        doc.add_heading(label, level=2)
        _add_bullets(doc, items)

    doc.add_heading("Gap Analysis", level=1)
    if not d.gap_analysis.items:
        doc.add_paragraph("No gaps identified.")
    else:
        table = doc.add_table(rows=1, cols=3)
        table.style = "Light Grid Accent 1"
        header = table.rows[0].cells
        header[0].text, header[1].text, header[2].text = "Category", "Description", "Question for Product Owner"
        for item in d.gap_analysis.items:
            row = table.add_row().cells
            row[0].text = item.category
            row[1].text = item.description
            row[2].text = item.question_for_product_owner or "-"

    doc.add_heading("Open Questions for Product Owner", level=1)
    if not d.questions_for_product_owner:
        doc.add_paragraph("None.")
    else:
        for q in d.questions_for_product_owner:
            doc.add_paragraph(q.question, style="List Bullet")
            if q.context:
                p = doc.add_paragraph(q.context)
                p.paragraph_format.left_indent = Pt(18)

    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()
