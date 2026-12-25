"""Exports the Requirement Understanding + Gap Analysis (+ open questions for
the Product Owner) as a PDF — same content/scope as the DOCX export, for
reviewers who want a universally viewable, non-editable format.
"""
from __future__ import annotations

from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    ListFlowable,
    ListItem,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.models.schemas import QADeliverable


def _p(text: str, style) -> Paragraph:
    return Paragraph(escape(text or ""), style)


def _bullets(items, style, empty_text="None identified."):
    if not items:
        return [_p(empty_text, style)]
    return [ListFlowable([ListItem(_p(item, style)) for item in items], bulletType="bullet", leftIndent=14)]


def export_requirements_pdf(deliverable: QADeliverable) -> bytes:
    """Returns a PDF (as bytes) covering the executive summary, requirement
    understanding, gap analysis, and open questions for the Product Owner."""
    d = deliverable
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, topMargin=2 * cm, bottomMargin=2 * cm, leftMargin=2 * cm, rightMargin=2 * cm
    )
    styles = getSampleStyleSheet()
    body, h1, h2 = styles["BodyText"], styles["Heading1"], styles["Heading2"]
    story = []

    story.append(_p(f"Requirements & Gap Analysis — {d.title}", styles["Title"]))
    story.append(_p(f"Source: {d.source_type} | Generated: {d.generated_at.isoformat()}Z", styles["Normal"]))
    story.append(Spacer(1, 14))

    story.append(_p("Executive Summary", h1))
    story.append(_p(d.executive_summary or "Not generated.", body))
    story.append(Spacer(1, 10))

    ru = d.requirement_understanding
    story.append(_p("Requirement Understanding", h1))
    story.append(_p(ru.summary or "Not generated.", body))
    story.append(_p("Business Goal", h2))
    story.append(_p(ru.business_goal or "-", body))
    story.append(_p("User Goal", h2))
    story.append(_p(ru.user_goal or "-", body))
    for label, items in [
        ("Functional Requirements", ru.functional_requirements),
        ("Non-Functional Requirements", ru.non_functional_requirements),
        ("Dependencies", ru.dependencies),
        ("Integrations", ru.integrations),
        ("Constraints", ru.constraints),
        ("Assumptions", ru.assumptions),
    ]:
        story.append(_p(label, h2))
        story.extend(_bullets(items, body))
    story.append(Spacer(1, 10))

    story.append(_p("Gap Analysis", h1))
    if not d.gap_analysis.items:
        story.append(_p("No gaps identified.", body))
    else:
        data = [["Category", "Description", "Question for Product Owner"]]
        for item in d.gap_analysis.items:
            data.append(
                [
                    _p(item.category, body),
                    _p(item.description, body),
                    _p(item.question_for_product_owner or "-", body),
                ]
            )
        table = Table(data, colWidths=[3.2 * cm, 7.3 * cm, 6.3 * cm], repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("FONTSIZE", (0, 0), (-1, -1), 8),
                ]
            )
        )
        story.append(table)
    story.append(Spacer(1, 10))

    story.append(_p("Open Questions for Product Owner", h1))
    if not d.questions_for_product_owner:
        story.append(_p("None.", body))
    else:
        items = []
        for q in d.questions_for_product_owner:
            text = q.question + (f" — {q.context}" if q.context else "")
            items.append(ListItem(_p(text, body)))
        story.append(ListFlowable(items, bulletType="bullet", leftIndent=14))

    doc.build(story)
    return buffer.getvalue()
