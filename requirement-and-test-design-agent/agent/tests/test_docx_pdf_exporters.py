from __future__ import annotations

from io import BytesIO

import docx
import openpyxl

from app.export.docx_exporter import export_requirements_docx
from app.export.excel_exporter import export_excel
from app.export.pdf_exporter import export_requirements_pdf
from tests.factories import build_sample_deliverable


def test_export_requirements_docx_contains_key_sections():
    deliverable = build_sample_deliverable()

    data = export_requirements_docx(deliverable)
    document = docx.Document(BytesIO(data))

    full_text = "\n".join(p.text for p in document.paragraphs)
    headings = [p.text for p in document.paragraphs if p.style.name.startswith("Heading")]

    assert "Requirement Understanding" in headings
    assert "Gap Analysis" in headings
    assert "Open Questions for Product Owner" in headings
    assert "Reduce fraud during onboarding." in full_text
    assert len(document.tables) == 1  # gap analysis table
    gap_table = document.tables[0]
    assert gap_table.rows[1].cells[0].text == "Missing Error Handling"


def test_export_requirements_pdf_produces_valid_pdf_bytes():
    deliverable = build_sample_deliverable()

    data = export_requirements_pdf(deliverable)

    assert data.startswith(b"%PDF-")
    assert len(data) > 500


def test_export_requirements_pdf_handles_empty_gaps_and_questions():
    deliverable = build_sample_deliverable()
    deliverable.gap_analysis.items = []
    deliverable.questions_for_product_owner = []

    data = export_requirements_pdf(deliverable)

    assert data.startswith(b"%PDF-")


def test_excel_export_includes_test_strategy_sheet():
    deliverable = build_sample_deliverable()

    data = export_excel(deliverable)
    workbook = openpyxl.load_workbook(BytesIO(data))

    assert "Test Strategy" in workbook.sheetnames
    sheet = workbook["Test Strategy"]
    values = [cell.value for row in sheet.iter_rows() for cell in row]
    assert "Scope" in values
    assert "KYC document upload flow" in values
