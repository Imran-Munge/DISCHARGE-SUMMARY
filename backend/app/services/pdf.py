"""PDF generation service for approved discharge summary drafts.

Generates professional clinical PDF documents from approved draft versions
and stores them securely in private R2 storage.
"""

from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
import io
import os
import re
from uuid import UUID
from xml.sax.saxutils import escape

from app.models.identity import (
    DoctorReview, DraftVersion, Encounter, GeneratedPDF, HospitalProfile, Patient,
    TenantMembership, User, ValidationResult,
)
from app.core.performance import measure_operation
from app.services.ai.extraction_schema import PDFTemplateData
from app.services.ai.section_keys import (
    ADMISSION_DETAILS,
    CANONICAL_DRAFT_SECTION_KEYS,
    CHIEF_COMPLAINTS,
    CLINICAL_HISTORY,
    DISCHARGE_MEDICATIONS,
    EXAMINATION_FINDINGS,
    FINAL_DIAGNOSIS,
    FOLLOW_UP_INSTRUCTIONS,
    INVESTIGATIONS,
    PATIENT_AND_ENCOUNTER_DETAILS,
    PROCEDURES_AND_TREATMENT,
)
from app.services.pdf_template import create_pdf_template
from app.services.storage import StorageUnavailable
from app.services.storage_factory import get_pdf_storage
from app.services.r2_storage import R2Storage
from app.services.validation_acknowledgment import (
    acknowledged_findings,
    blocking_validation_findings,
    validation_findings,
)
from sqlalchemy import select


@lru_cache(maxsize=1)
def _load_hospital_branding_assets() -> tuple[bytes | None, bytes | None]:
    """Read immutable hospital branding images once per worker process."""
    module_dir = os.path.dirname(os.path.abspath(__file__))
    backend_dir = os.path.dirname(os.path.dirname(module_dir))
    repo_dir = os.path.dirname(backend_dir)
    images_dir = os.path.join(backend_dir, "app", "static", "images")
    reference_dir = os.path.join(repo_dir, "docs", "reference")

    def read_asset(primary_name: str, fallback_name: str) -> bytes | None:
        for path in (
            os.path.join(images_dir, primary_name),
            os.path.join(reference_dir, fallback_name),
        ):
            try:
                with open(path, "rb") as asset_file:
                    return asset_file.read()
            except FileNotFoundError:
                continue
        return None

    return read_asset("hospital_logo.png", "logo.png"), read_asset("hospital_emblem.png", "emblem.png")


class PDFGenerationError(Exception):
    """Raised when PDF generation fails."""


@measure_operation("document_generation.pdf_total")
def generate_discharge_summary_pdf(
    *,
    db_session,
    encounter: Encounter,
    draft_version: DraftVersion,
    generated_pdf: GeneratedPDF,
) -> None:
    """Generate a PDF from an approved draft version and store it securely.

    Updates generated_pdfs in place with storage_key, status, generation_date,
    and failure_reason. The endpoint owns the durable attempt counter.
    """
    try:
        content = draft_version.content if isinstance(draft_version.content, dict) else {}
        sections = content.get("sections")
        if (
            encounter.tenant_id != draft_version.tenant_id
            or encounter.id != draft_version.encounter_id
            or generated_pdf.tenant_id != encounter.tenant_id
            or generated_pdf.encounter_id != encounter.id
            or generated_pdf.draft_version_id != draft_version.id
            or draft_version.status not in ("approved", "finalized")
            or (
                draft_version.status == "approved"
                and (draft_version.approved_by_user_id is None or draft_version.approved_at is None)
            )
            or (
                draft_version.status == "finalized"
                and (draft_version.finalized_by_user_id is None or draft_version.finalized_at is None)
            )
            or content.get("status") != "draft"
            or content.get("requires_clinician_review") is not True
            or not isinstance(sections, dict)
            or not any(
                isinstance(section, dict) and str(section.get("text", "")).strip()
                for section in sections.values()
            )
        ):
            raise PDFGenerationError("Only the matching approved draft can generate a final PDF")

        validation = db_session.scalar(select(ValidationResult).where(
            ValidationResult.tenant_id == encounter.tenant_id,
            ValidationResult.encounter_id == encounter.id,
            ValidationResult.generation_run_id == draft_version.generation_id,
        ))
        approval_review = db_session.scalar(select(DoctorReview).where(
            DoctorReview.tenant_id == encounter.tenant_id,
            DoctorReview.encounter_id == encounter.id,
            DoctorReview.draft_version_id == draft_version.id,
            DoctorReview.reviewer_user_id == draft_version.approved_by_user_id,
            DoctorReview.decision == "approved",
        ))
        findings = validation_findings(db_session, validation) if validation is not None else []
        blocking_findings = blocking_validation_findings(findings)
        if draft_version.status == "approved":
            if (
                validation is None
                or approval_review is None
                or (blocking_findings and not acknowledged_findings(approval_review))
            ):
                raise PDFGenerationError("Draft approval or clinical acknowledgment could not be verified")
        elif draft_version.status == "finalized":
            if (
                validation is None
                or draft_version.finalized_by_user_id is None
                or draft_version.finalized_at is None
            ):
                raise PDFGenerationError("Draft approval or clinical acknowledgment could not be verified")

        patient = db_session.scalar(select(Patient).where(
            Patient.id == encounter.patient_id,
            Patient.tenant_id == encounter.tenant_id,
        ))
        if patient is None:
            raise PDFGenerationError("Patient not found for this encounter")

        hospital_name = "The Millennium Multispeciality Hospital & Diagnostic Center"
        hospital_address = "9, Ulwe, Navi Mumbai, Maharashtra - 410206"
        hospital_phone = "9004070463"
        hospital_profile = db_session.scalar(select(HospitalProfile).where(
            HospitalProfile.tenant_id == encounter.tenant_id
        ))
        if hospital_profile and isinstance(hospital_profile.settings, dict):
            hospital_name = hospital_profile.settings.get("hospital_name") or hospital_name
            hospital_address = hospital_profile.settings.get("hospital_address") or hospital_address
            hospital_phone = hospital_profile.settings.get("hospital_phone") or hospital_phone

        _hospital_logo, _hospital_emblem = _load_hospital_branding_assets()

        document_sections = _document_section_texts(sections)
        patient_section = document_sections[PATIENT_AND_ENCOUNTER_DETAILS]
        admission_section = document_sections[ADMISSION_DETAILS]
        follow_up_section = document_sections[FOLLOW_UP_INSTRUCTIONS]
        approval_user = db_session.scalar(
            select(User.username)
            .join(TenantMembership, TenantMembership.user_id == User.id)
            .where(
                User.id == draft_version.approved_by_user_id,
                TenantMembership.tenant_id == encounter.tenant_id,
                TenantMembership.status == "active",
                TenantMembership.role == "doctor",
            )
        )
        template_data = PDFTemplateData(
            hospital_name=hospital_name,
            hospital_address=hospital_address,
            hospital_phone=hospital_phone,
            hospital_logo=_hospital_logo,
            hospital_emblem=_hospital_emblem,
            uhid=_escape(
                _label_value_or_fallback(patient_section, "Medical Record Number", patient.patient_code)
            ),
            ipd_number=_escape(
                _label_value_or_fallback(patient_section, "IPD Number", encounter.encounter_number)
            ),
            patient_name=_escape(
                _label_value_or_fallback(patient_section, "Patient Name", patient.name)
            ),
            date_of_birth=_escape(_label_value(patient_section, "Date of Birth") or ""),
            age=_escape(_label_value(patient_section, "Age") or ""),
            gender=_escape(_label_value(patient_section, "Gender") or ""),
            address=_escape(_label_value(patient_section, "Address") or ""),
            treating_consultant=_escape(approval_user or ""),
            admission_date=_escape(
                _label_value_or_fallback(
                    admission_section, "Admission Date", _format_date(encounter.admission_date)
                )
            ),
            admission_time=_escape(
                _label_value_or_fallback(
                    admission_section, "Admission Time", _format_time(encounter.admission_date)
                )
            ),
            discharge_date=_escape(
                _label_value_or_fallback(
                    admission_section, "Discharge Date", _format_date(encounter.discharge_date)
                )
            ),
            discharge_time=_escape(
                _label_value_or_fallback(
                    admission_section, "Discharge Time", _format_time(encounter.discharge_date)
                )
            ),
            patient_and_encounter_details_note=_escape(
                patient_section
                if _section_needs_raw_display(
                    patient_section,
                    {
                        "patient name",
                        "address",
                        "date of birth",
                        "gender",
                        "medical record number",
                        "age",
                        "ipd number",
                    },
                )
                else ""
            ),
            admission_details_note=_escape(
                admission_section
                if _section_needs_raw_display(
                    admission_section,
                    {"admission date", "discharge date", "admission time", "discharge time"},
                )
                else ""
            ),
            chief_complaints=_escape(document_sections[CHIEF_COMPLAINTS]),
            clinical_history=_escape(document_sections[CLINICAL_HISTORY]),
            examination_findings=_escape(document_sections[EXAMINATION_FINDINGS]),
            condition_at_discharge=_escape(document_sections["condition_at_discharge"]),
            diagnosis=_escape(document_sections[FINAL_DIAGNOSIS]),
            investigation=_escape(document_sections[INVESTIGATIONS]),
            procedures_and_treatment=_escape(document_sections[PROCEDURES_AND_TREATMENT]),
            treatment_advised=_medication_rows(document_sections[DISCHARGE_MEDICATIONS]),
            follow_up_date=_escape(_follow_up_dates(follow_up_section)),
            advice_on_follow_up=_escape(follow_up_section),
            investigation_advised_on_fu=_escape(document_sections["investigation_advised_on_fu"]),
            advice_at_discharge=_escape(document_sections["advice_at_discharge"]),
            emergency_instructions=_escape(document_sections["emergency_instructions"]),
            emergency_contact=_escape(document_sections["emergency_contact"]),
            discharge_summary_finalized_by=_escape(approval_user or ""),
        )
        pdf_bytes = create_pdf_template(template_data)

        storage = get_pdf_storage()
        if not isinstance(storage, R2Storage):
            raise StorageUnavailable("Unexpected storage backend: expected R2Storage")
        key = storage.store_pdf(
            encounter.tenant_id, encounter.id, pdf_bytes,
            draft_version_id=draft_version.id,
        )
        generated_pdf.storage_key = key
        generated_pdf.status = "completed"
        generated_pdf.generation_date = datetime.now(timezone.utc)
        generated_pdf.failure_reason = None

    except PDFGenerationError as exc:
        generated_pdf.status = "failed"
        generated_pdf.failure_reason = str(exc)
        raise
    except Exception as exc:
        generated_pdf.status = "failed"
        generated_pdf.failure_reason = str(exc)
        raise PDFGenerationError(str(exc)) from exc


@measure_operation("document_generation.docx")
def generate_discharge_summary_docx(
    *,
    db_session,
    encounter,
    draft_version,
) -> bytes:
    """Generate a Word (.docx) discharge summary from an approved draft version.

    Closely reproduces the PDF's visual layout: A4 page, 20mm side margins,
    15mm top/bottom margins, hospital branding header on page 1 (name, address,
    title, divider line), patient details table, clinical sections, medication
    tables, follow-up sections, signature blocks, and centered page numbers.

    Returns the .docx file as bytes.
    """
    from docx import Document
    from docx.shared import Pt, Mm, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    from io import BytesIO

    content = draft_version.content if isinstance(draft_version.content, dict) else {}
    sections = content.get("sections", {}) if isinstance(content, dict) else {}

    patient = db_session.scalar(
        select(Patient).where(
            Patient.id == encounter.patient_id,
            Patient.tenant_id == encounter.tenant_id,
        )
    )
    if patient is None:
        raise PDFGenerationError("Patient not found for this encounter")

    hospital_name = "The Millennium Multispeciality Hospital & Diagnostic Center"
    hospital_address = "9, Ulwe, Navi Mumbai, Maharashtra - 410206"
    hospital_phone = "9004070463"
    hospital_profile = db_session.scalar(select(HospitalProfile).where(
        HospitalProfile.tenant_id == encounter.tenant_id
    ))
    if hospital_profile and isinstance(hospital_profile.settings, dict):
        hospital_name = hospital_profile.settings.get("hospital_name") or hospital_name
        hospital_address = hospital_profile.settings.get("hospital_address") or hospital_address
        hospital_phone = hospital_profile.settings.get("hospital_phone") or hospital_phone

    document_sections = _document_section_texts(sections)
    patient_section = document_sections[PATIENT_AND_ENCOUNTER_DETAILS]
    admission_section = document_sections[ADMISSION_DETAILS]
    follow_up_section = document_sections[FOLLOW_UP_INSTRUCTIONS]

    _hospital_logo, _hospital_emblem = _load_hospital_branding_assets()

    approval_user = db_session.scalar(
        select(User.username)
        .join(TenantMembership, TenantMembership.user_id == User.id)
        .where(
            User.id == draft_version.approved_by_user_id,
            TenantMembership.tenant_id == encounter.tenant_id,
            TenantMembership.status == "active",
            TenantMembership.role == "doctor",
        )
    )

    # For finalized drafts, look up the finalizing user's username
    finalized_user = None
    if draft_version.status == "finalized" and draft_version.finalized_by_user_id:
        finalized_user = db_session.scalar(
            select(User.username)
            .join(TenantMembership, TenantMembership.user_id == User.id)
            .where(
                User.id == draft_version.finalized_by_user_id,
                TenantMembership.tenant_id == encounter.tenant_id,
                TenantMembership.status == "active",
            )
        )

    doc = Document()

    # ---------- Page setup: A4, margins matching the PDF ----------
    section = doc.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.left_margin = Mm(20)
    section.right_margin = Mm(20)
    section.top_margin = Mm(15)
    section.bottom_margin = Mm(15)

    # Different first page header/footer so branding appears only on page 1
    section.different_first_page_header_footer = True

    # ---------- Default header (pages 2+) — empty ----------
    default_header = section.header
    default_header.is_linked_to_previous = False
    for p in list(default_header.paragraphs):
        p._element.getparent().remove(p._element)

    # ---------- Default footer (all pages) — centered page number ----------
    default_footer = section.footer
    default_footer.is_linked_to_previous = False
    for p in list(default_footer.paragraphs):
        p._element.getparent().remove(p._element)
    _add_centered_page_number(default_footer)

    # ---------- First page header — full branding ----------
    first_page_header = section.first_page_header
    first_page_header.is_linked_to_previous = False
    for p in list(first_page_header.paragraphs):
        p._element.getparent().remove(p._element)

    _build_docx_header(first_page_header, hospital_name, hospital_address,
                       _hospital_logo, _hospital_emblem)

    # ---------- First page footer — centered page number ----------
    first_page_footer = section.first_page_footer
    first_page_footer.is_linked_to_previous = False
    for p in list(first_page_footer.paragraphs):
        p._element.getparent().remove(p._element)
    _add_centered_page_number(first_page_footer)

    # ---------- Base style ----------
    style = doc.styles["Normal"]
    style.font.name = "Helvetica"
    style.font.size = Pt(8)
    style.element.rPr.rFonts.set(qn("w:eastAsia"), "Helvetica")

    # ---------- Helpers ----------
    def set_cell_bg(cell, hex_color):
        tc_pr = cell._element.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), hex_color)
        tc_pr.append(shd)

    def set_cell_borders(cell, edges=("bottom",), sz=4, color="000000"):
        tc_pr = cell._element.get_or_add_tcPr()
        borders = OxmlElement("w:tcBorders")
        for edge in edges:
            el = OxmlElement(f"w:{edge}")
            el.set(qn("w:val"), "single")
            el.set(qn("w:sz"), str(sz))
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), color)
            borders.append(el)
        tc_pr.append(borders)

    def add_paragraph(text="", bold=False, size=8, align=None, space_before=0,
                      space_after=0, italic=False, justify=False):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(space_before)
        p.paragraph_format.space_after = Pt(space_after)
        if align is not None:
            p.alignment = align
        elif justify:
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        run = p.add_run(text)
        run.bold = bold
        run.italic = italic
        run.font.size = Pt(size)
        run.font.name = "Helvetica"
        return p

    def add_section_title(text, space_before=6, space_after=3):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(space_before)
        p.paragraph_format.space_after = Pt(space_after)
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        run = p.add_run(text)
        run.bold = True
        run.font.size = Pt(10)
        run.font.name = "Helvetica"
        return p

    def add_body_text(text, space_after=2):
        p = add_paragraph(text, size=8, justify=True, space_after=space_after)
        return p

    # ---------- Spacer below header (matches PDF's 42mm spacer) ----------
    add_paragraph("", space_before=0, space_after=0)
    # Use a spacer paragraph with small font to approximate 42mm gap
    spacer = doc.paragraphs[-1]
    spacer.paragraph_format.space_after = Pt(0)
    spacer.paragraph_format.space_before = Pt(0)
    run = spacer.add_run("")
    run.font.size = Pt(1)
    # Add empty paragraphs to push content down (approx 42mm)
    for _ in range(12):
        sp = doc.add_paragraph()
        sp.paragraph_format.space_before = Pt(0)
        sp.paragraph_format.space_after = Pt(0)
        r = sp.add_run("")
        r.font.size = Pt(1)

    # ---------- Patient details table (4 columns, 8 rows) ----------
    patient_table = doc.add_table(rows=0, cols=4)
    patient_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    patient_table.autofit = False
    # Set fixed column widths matching PDF: [35mm, 55mm, 30mm, 55mm]
    col_widths = [Mm(35), Mm(55), Mm(30), Mm(55)]

    def add_patient_row(label, value):
        row = patient_table.add_row()
        row.cells[0].text = ""
        row.cells[1].text = ""
        row.cells[2].text = ""
        row.cells[3].text = ""
        # Label cell (bold)
        p0 = row.cells[0].paragraphs[0]
        p0.alignment = WD_ALIGN_PARAGRAPH.LEFT
        r0 = p0.add_run(label)
        r0.bold = True
        r0.font.size = Pt(8)
        r0.font.name = "Helvetica"
        # Value cell
        p1 = row.cells[1].paragraphs[0]
        p1.alignment = WD_ALIGN_PARAGRAPH.LEFT
        r1 = p1.add_run(value or "—")
        r1.font.size = Pt(8)
        r1.font.name = "Helvetica"
        # Label 2 cell (bold)
        p2 = row.cells[2].paragraphs[0]
        p2.alignment = WD_ALIGN_PARAGRAPH.LEFT
        r2 = p2.add_run("")
        r2.bold = True
        r2.font.size = Pt(8)
        r2.font.name = "Helvetica"
        # Value 2 cell
        p3 = row.cells[3].paragraphs[0]
        p3.alignment = WD_ALIGN_PARAGRAPH.LEFT
        r3 = p3.add_run("")
        r3.font.size = Pt(8)
        r3.font.name = "Helvetica"

        # Set column widths
        for i, cell in enumerate(row.cells):
            cell.width = col_widths[i]

        # Bottom border for all but last row
        return row

    # Build patient rows (matching PDF order)
    rows_data = [
        ("UHID No.:", _escape(
            _label_value_or_fallback(patient_section, "Medical Record Number", patient.patient_code)
        ),
         "IPD No.:", _escape(
            _label_value_or_fallback(patient_section, "IPD Number", encounter.encounter_number)
        )),
        ("Name of Patient:", _escape(
            _label_value_or_fallback(patient_section, "Patient Name", patient.name)
        ),
         "Age:", _escape(_label_value(patient_section, "Age") or "")),
        ("Date of Birth:", _escape(_label_value(patient_section, "Date of Birth") or ""),
         "Gender:", _escape(_label_value(patient_section, "Gender") or "")),
        ("Address:", _escape(_label_value(patient_section, "Address") or ""),
         "", ""),
        ("Treating Consultant:", _escape(approval_user or ""),
         "Ref. By:", ""),
        ("TPA:", "",
         "Insurance:", ""),
        ("Date of Admission:", _escape(
            _label_value_or_fallback(
                admission_section, "Admission Date", _format_date(encounter.admission_date)
            )
        ),
         "Time:", _escape(
            _label_value_or_fallback(
                admission_section, "Admission Time", _format_time(encounter.admission_date)
            )
        )),
        ("Date of Discharge:", _escape(
            _label_value_or_fallback(
                admission_section, "Discharge Date", _format_date(encounter.discharge_date)
            )
        ),
         "Time:", _escape(
            _label_value_or_fallback(
                admission_section, "Discharge Time", _format_time(encounter.discharge_date)
            )
        )),
    ]
    for label1, val1, label2, val2 in rows_data:
        row = add_patient_row(label1, val1)
        # Set second label/value
        row.cells[2].paragraphs[0].runs[0].text = label2
        row.cells[3].paragraphs[0].runs[0].text = val2 or "—"
        # Add bottom border (grey, thin) to all but last row
        if row._element is not patient_table.rows[-1]._element:
            for cell in row.cells:
                set_cell_borders(cell, edges=("bottom",), sz=4, color="808080")

    if _section_needs_raw_display(
        patient_section,
        {"patient name", "address", "date of birth", "gender", "medical record number", "age", "ipd number"},
    ):
        add_section_title("PATIENT AND ENCOUNTER DETAILS", space_before=6, space_after=2)
        add_body_text(patient_section)
    if _section_needs_raw_display(
        admission_section,
        {"admission date", "discharge date", "admission time", "discharge time"},
    ):
        add_section_title("ADMISSION DETAILS", space_before=6, space_after=2)
        add_body_text(admission_section)

    # Set column widths on all rows
    for row in patient_table.rows:
        for i, cell in enumerate(row.cells):
            cell.width = col_widths[i]
    _set_table_cell_margins(patient_table)

    # Add table borders (grid)
    tbl = patient_table._element
    tbl_pr = tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "808080")
        borders.append(el)
    tbl_pr.append(borders)
    _set_table_cell_margins(patient_table)

    # Fixed layout and explicit grid for patient_table
    tbl_layout = OxmlElement("w:tblLayout")
    tbl_layout.set(qn("w:type"), "fixed")
    tbl_pr.append(tbl_layout)
    tbl_grid = OxmlElement("w:tblGrid")
    for w in col_widths:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(int(w.twips)))
        tbl_grid.append(gc)
    tbl_pr.addnext(tbl_grid)

    add_paragraph("", space_after=2)

    # ---------- Clinical sections ----------
    section_titles = [
        ("CHIEF COMPLAINTS", CHIEF_COMPLAINTS),
        ("CLINICAL HISTORY", CLINICAL_HISTORY),
        ("EXAMINATION FINDINGS", EXAMINATION_FINDINGS),
        ("CONDITION AT THE TIME OF DISCHARGE", "condition_at_discharge"),
        ("DIAGNOSIS", FINAL_DIAGNOSIS),
        ("INVESTIGATION", INVESTIGATIONS),
    ]

    for title_text, section_key in section_titles:
        add_section_title(title_text, space_before=6, space_after=2)
        section_text_value = document_sections[section_key]
        add_body_text(section_text_value or "—")

    # ---------- Treatment Given ----------
    add_section_title("TREATMENT GIVEN", space_before=6, space_after=2)

    # Legend
    add_paragraph("Notes: M: Morning, A: Afternoon, E: Evening, N: Night, AF: After Food, BF: Before Food",
                  size=6.5, space_after=2)

    treatment_given_rows = _medication_rows(document_sections[DISCHARGE_MEDICATIONS])
    treatment_advised_rows = treatment_given_rows
    if treatment_given_rows:
        med_table = doc.add_table(rows=1, cols=10)
        med_table.alignment = WD_TABLE_ALIGNMENT.CENTER
        med_table.autofit = False
        med_col_widths = [Mm(10.6), Mm(47.6), Mm(15.9), Mm(12.4), Mm(12.4), Mm(12.4), Mm(12.4), Mm(14.1), Mm(17.6), Mm(31.8)]
        # Header row
        header_cells = med_table.rows[0].cells
        headers = ["S.No", "MEDICINE", "ROUTE", "M-Qty", "A-Qty", "E-Qty", "N-Qty", "AF/BF", "DURATION", "INSTRUCTIONS"]
        for i, h in enumerate(headers):
            header_cells[i].text = ""
            p = header_cells[i].paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            r = p.add_run(h)
            r.bold = True
            r.font.size = Pt(7)
            r.font.name = "Helvetica"
            header_cells[i].width = med_col_widths[i]
            set_cell_bg(header_cells[i], "e8e8e8")
            set_cell_borders(header_cells[i], edges=("bottom",), sz=8, color="000000")

        for i, row in enumerate(treatment_given_rows, 1):
            row_cells = med_table.add_row().cells
            values = [
                str(i),
                row.get("medicine", ""),
                row.get("route", ""),
                row.get("m_qty", ""),
                row.get("a_qty", ""),
                row.get("e_qty", ""),
                row.get("n_qty", ""),
                row.get("af_bf", ""),
                row.get("duration", ""),
                row.get("instructions", ""),
            ]
            for j, v in enumerate(values):
                row_cells[j].text = ""
                p = row_cells[j].paragraphs[0]
                if j == 0 or j in (2, 3, 4, 5, 6, 7, 8):
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                else:
                    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
                r = p.add_run(v)
                r.font.size = Pt(7)
                r.font.name = "Helvetica"
                row_cells[j].width = med_col_widths[j]
                if i % 2 == 0:
                    set_cell_bg(row_cells[j], "f9f9f9")
                set_cell_borders(row_cells[j], edges=("bottom",), sz=4, color="000000")

        # Table grid borders
        tbl = med_table._element
        tbl_pr = tbl.tblPr
        borders = OxmlElement("w:tblBorders")
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            el = OxmlElement(f"w:{edge}")
            el.set(qn("w:val"), "single")
            el.set(qn("w:sz"), "4")
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), "000000")
            borders.append(el)
        tbl_pr.append(borders)

        _set_table_cell_margins(med_table)

        # Fixed layout and explicit grid for med_table
        tbl = med_table._element
        tbl_pr = tbl.tblPr
        tbl_layout = OxmlElement("w:tblLayout")
        tbl_layout.set(qn("w:type"), "fixed")
        tbl_pr.append(tbl_layout)
        tbl_grid = OxmlElement("w:tblGrid")
        for w in med_col_widths:
            gc = OxmlElement("w:gridCol")
            gc.set(qn("w:w"), str(int(w.twips)))
            tbl_grid.append(gc)
        tbl_pr.addnext(tbl_grid)

        # Procedures and treatment
    else:
        add_body_text("—")

    procedures = document_sections[PROCEDURES_AND_TREATMENT]
    if procedures:
        add_paragraph("", space_after=2)
        add_section_title("PROCEDURES AND TREATMENT", space_before=6, space_after=2)
        add_body_text(procedures)

    # ---------- Page break ----------
    doc.add_page_break()

    # ---------- Page 2 content ----------
    add_paragraph("", space_before=0, space_after=0)
    spacer2 = doc.paragraphs[-1]
    for _ in range(4):
        sp = doc.add_paragraph()
        sp.paragraph_format.space_before = Pt(0)
        sp.paragraph_format.space_after = Pt(0)
        r = sp.add_run("")
        r.font.size = Pt(1)

    # Treatment Advised
    add_section_title("TREATMENT ADVISED", space_before=6, space_after=2)
    add_paragraph("Notes: M: Morning, A: Afternoon, E: Evening, N: Night, AF: After Food, BF: Before Food",
                  size=6.5, space_after=2)

    if treatment_advised_rows:
        med_table2 = doc.add_table(rows=1, cols=10)
        med_table2.alignment = WD_TABLE_ALIGNMENT.CENTER
        med_table2.autofit = False
        header_cells2 = med_table2.rows[0].cells
        for i, h in enumerate(headers):
            header_cells2[i].text = ""
            p = header_cells2[i].paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            r = p.add_run(h)
            r.bold = True
            r.font.size = Pt(7)
            r.font.name = "Helvetica"
            header_cells2[i].width = med_col_widths[i]
            set_cell_bg(header_cells2[i], "e8e8e8")
            set_cell_borders(header_cells2[i], edges=("bottom",), sz=8, color="000000")
        for i, row in enumerate(treatment_advised_rows, 1):
            row_cells = med_table2.add_row().cells
            values = [
                str(i),
                row.get("medicine", ""),
                row.get("route", ""),
                row.get("m_qty", ""),
                row.get("a_qty", ""),
                row.get("e_qty", ""),
                row.get("n_qty", ""),
                row.get("af_bf", ""),
                row.get("duration", ""),
                row.get("instructions", ""),
            ]
            for j, v in enumerate(values):
                row_cells[j].text = ""
                p = row_cells[j].paragraphs[0]
                if j == 0 or j in (2, 3, 4, 5, 6, 7, 8):
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                else:
                    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
                r = p.add_run(v)
                r.font.size = Pt(7)
                r.font.name = "Helvetica"
                row_cells[j].width = med_col_widths[j]
                if i % 2 == 0:
                    set_cell_bg(row_cells[j], "f9f9f9")
                set_cell_borders(row_cells[j], edges=("bottom",), sz=4, color="000000")
        tbl2 = med_table2._element
        tbl_pr2 = tbl2.tblPr
        borders2 = OxmlElement("w:tblBorders")
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            el = OxmlElement(f"w:{edge}")
            el.set(qn("w:val"), "single")
            el.set(qn("w:sz"), "4")
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), "000000")
            borders2.append(el)
        tbl_pr2.append(borders2)
        _set_table_cell_margins(med_table2)

        # Fixed layout and explicit grid for med_table2
        tbl2 = med_table2._element
        tbl_pr2 = tbl2.tblPr
        tbl_layout2 = OxmlElement("w:tblLayout")
        tbl_layout2.set(qn("w:type"), "fixed")
        tbl_pr2.append(tbl_layout2)
        tbl_grid2 = OxmlElement("w:tblGrid")
        for w in med_col_widths:
            gc = OxmlElement("w:gridCol")
            gc.set(qn("w:w"), str(int(w.twips)))
            tbl_grid2.append(gc)
        tbl_pr2.addnext(tbl_grid2)
    add_paragraph("", space_after=2)

    # Follow Up Date
    add_section_title("FOLLOW UP DATE", space_before=6, space_after=2)
    add_body_text(_follow_up_dates(follow_up_section) or "—")

    # Advice On Follow Up
    add_section_title("ADVICE ON FOLLOW UP", space_before=6, space_after=2)
    add_body_text(follow_up_section or "—")

    # Warning Signs and Return Precautions
    warning_text = follow_up_section
    if "Return precautions:" in warning_text:
        add_section_title("WARNING SIGNS AND RETURN PRECAUTIONS", space_before=6, space_after=2)
        add_body_text(warning_text)
    else:
        # Also check if return precautions are embedded in the text without the prefix
        import re
        precaution_match = re.search(r"Return precautions[.:]\s*(.+)", warning_text, re.IGNORECASE)
        if precaution_match:
            add_section_title("WARNING SIGNS AND RETURN PRECAUTIONS", space_before=6, space_after=2)
            add_body_text(precaution_match.group(1).strip())
        else:
            add_section_title("WARNING SIGNS AND RETURN PRECAUTIONS", space_before=6, space_after=2)
            add_body_text("—")

    # Investigation Advised On F/U
    add_section_title("INVESTIGATION ADVISED ON F/U", space_before=6, space_after=2)
    add_body_text(document_sections["investigation_advised_on_fu"] or "—")

    # Advice at Discharge
    add_section_title("ADVICE AT DISCHARGE", space_before=6, space_after=2)
    add_body_text(document_sections["advice_at_discharge"] or "—")

    # Discharge Summary Finalized By
    add_section_title("DISCHARGE SUMMARY FINALIZED BY", space_before=6, space_after=2)
    finalized_by_name = finalized_user if draft_version.status == "finalized" else approval_user
    add_body_text(finalized_by_name or "—")

    # Emergency instructions
    emergency = document_sections["emergency_instructions"]
    if emergency:
        add_section_title("EMERGENCY MEDICAL ATTENTION", space_before=6, space_after=2)
        add_body_text(emergency)

    emergency_contact = document_sections["emergency_contact"]
    if emergency_contact:
        add_section_title("EMERGENCY CONTACT", space_before=6, space_after=2)
        add_body_text(emergency_contact)

    # ---------- Page break ----------
    doc.add_page_break()

    # ---------- Page 3 content ----------
    add_paragraph("", space_before=0, space_after=0)
    for _ in range(4):
        sp = doc.add_paragraph()
        sp.paragraph_format.space_before = Pt(0)
        sp.paragraph_format.space_after = Pt(0)
        r = sp.add_run("")
        r.font.size = Pt(1)

    # END OF REPORT
    end_p = doc.add_paragraph()
    end_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    end_p.paragraph_format.space_before = Pt(0)
    end_p.paragraph_format.space_after = Pt(8)
    end_run = end_p.add_run("END OF REPORT")
    end_run.bold = True
    end_run.font.size = Pt(14)
    end_run.font.name = "Helvetica"

    # Patient / Relative acknowledgement
    add_section_title("PATIENT / RELATIVE ACKNOWLEDGEMENT", space_before=6, space_after=2)
    ack_text = ("I have received the discharge summary and understood the contents. "
                "I have been advised regarding follow-up, medication, and emergency contact.")
    add_body_text(ack_text)

    # Signature lines table
    sig_table = doc.add_table(rows=2, cols=5)
    sig_table.autofit = False
    sig_col_widths = [Mm(60), Mm(30), Mm(20), Mm(15), Mm(50)]
    # Row 0
    sig_row0 = sig_table.rows[0].cells
    sig_row0[0].text = ""
    p = sig_row0[0].paragraphs[0]
    r = p.add_run("Signature of Patient / Relative:")
    r.bold = True
    r.font.size = Pt(8)
    r.font.name = "Helvetica"
    sig_row0[1].text = ""
    sig_row0[2].text = ""
    sig_row0[3].text = ""
    p = sig_row0[3].paragraphs[0]
    r = p.add_run("Date:")
    r.bold = True
    r.font.size = Pt(8)
    r.font.name = "Helvetica"
    sig_row0[4].text = ""
    # Row 1 - empty spacer
    sig_row1 = sig_table.rows[1].cells
    for cell in sig_row1:
        cell.text = ""

    for row in sig_table.rows:
        for i, cell in enumerate(row.cells):
            cell.width = sig_col_widths[i]

    # Bottom borders for signature lines
    set_cell_borders(sig_row0[1], edges=("bottom",), sz=4, color="000000")
    set_cell_borders(sig_row0[2], edges=("bottom",), sz=4, color="000000")
    set_cell_borders(sig_row0[4], edges=("bottom",), sz=4, color="000000")

    tbl = sig_table._element
    tbl_pr = tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "none")
        el.set(qn("w:sz"), "0")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "auto")
        borders.append(el)
    tbl_pr.append(borders)
    _set_table_cell_margins(sig_table)

    # Fixed layout and explicit grid for sig_table
    tbl_layout = OxmlElement("w:tblLayout")
    tbl_layout.set(qn("w:type"), "fixed")
    tbl_pr.append(tbl_layout)
    tbl_grid = OxmlElement("w:tblGrid")
    for w in sig_col_widths:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(int(w.twips)))
        tbl_grid.append(gc)
    tbl_pr.addnext(tbl_grid)

    add_paragraph("", space_after=6)

    # Discharge Card Received By
    add_section_title("DISCHARGE CARD RECEIVED BY", space_before=6, space_after=2)
    received_table = doc.add_table(rows=2, cols=4)
    received_table.autofit = False
    received_col_widths = [Mm(20), Mm(60), Mm(20), Mm(60)]
    recv_row0 = received_table.rows[0].cells
    recv_row0[0].text = ""
    p = recv_row0[0].paragraphs[0]
    r = p.add_run("Name:")
    r.bold = True
    r.font.size = Pt(8)
    r.font.name = "Helvetica"
    recv_row0[1].text = ""
    recv_row0[2].text = ""
    p = recv_row0[2].paragraphs[0]
    r = p.add_run("Relation:")
    r.bold = True
    r.font.size = Pt(8)
    r.font.name = "Helvetica"
    recv_row0[3].text = ""
    recv_row1 = received_table.rows[1].cells
    recv_row1[0].text = ""
    p = recv_row1[0].paragraphs[0]
    r = p.add_run("Signature:")
    r.bold = True
    r.font.size = Pt(8)
    r.font.name = "Helvetica"
    recv_row1[1].text = ""
    recv_row1[2].text = ""
    p = recv_row1[2].paragraphs[0]
    r = p.add_run("Date:")
    r.bold = True
    r.font.size = Pt(8)
    r.font.name = "Helvetica"
    recv_row1[3].text = ""

    for row in received_table.rows:
        for i, cell in enumerate(row.cells):
            cell.width = received_col_widths[i]

    set_cell_borders(recv_row0[1], edges=("bottom",), sz=4, color="000000")
    set_cell_borders(recv_row0[3], edges=("bottom",), sz=4, color="000000")
    set_cell_borders(recv_row1[1], edges=("bottom",), sz=4, color="000000")
    set_cell_borders(recv_row1[3], edges=("bottom",), sz=4, color="000000")

    tbl = received_table._element
    tbl_pr = tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "none")
        el.set(qn("w:sz"), "0")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "auto")
        borders.append(el)
    tbl_pr.append(borders)
    _set_table_cell_margins(received_table)

    # Fixed layout and explicit grid for received_table
    tbl_layout = OxmlElement("w:tblLayout")
    tbl_layout.set(qn("w:type"), "fixed")
    tbl_pr.append(tbl_layout)
    tbl_grid = OxmlElement("w:tblGrid")
    for w in received_col_widths:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(int(w.twips)))
        tbl_grid.append(gc)
    tbl_pr.addnext(tbl_grid)

    add_paragraph("", space_after=6)

    # Medical Officer
    add_section_title("MEDICAL OFFICER", space_before=6, space_after=2)
    mo_table = doc.add_table(rows=2, cols=4)
    mo_table.autofit = False
    mo_col_widths = [Mm(20), Mm(60), Mm(20), Mm(60)]
    mo_row0 = mo_table.rows[0].cells
    mo_row0[0].text = ""
    p = mo_row0[0].paragraphs[0]
    r = p.add_run("Name:")
    r.bold = True
    r.font.size = Pt(8)
    r.font.name = "Helvetica"
    mo_row0[1].text = ""
    mo_row0[2].text = ""
    p = mo_row0[2].paragraphs[0]
    r = p.add_run("Reg. No.:")
    r.bold = True
    r.font.size = Pt(8)
    r.font.name = "Helvetica"
    mo_row0[3].text = ""
    mo_row1 = mo_table.rows[1].cells
    mo_row1[0].text = ""
    p = mo_row1[0].paragraphs[0]
    r = p.add_run("Signature:")
    r.bold = True
    r.font.size = Pt(8)
    r.font.name = "Helvetica"
    mo_row1[1].text = ""
    mo_row1[2].text = ""
    p = mo_row1[2].paragraphs[0]
    r = p.add_run("Date:")
    r.bold = True
    r.font.size = Pt(8)
    r.font.name = "Helvetica"
    mo_row1[3].text = ""

    for row in mo_table.rows:
        for i, cell in enumerate(row.cells):
            cell.width = mo_col_widths[i]

    set_cell_borders(mo_row0[1], edges=("bottom",), sz=4, color="000000")
    set_cell_borders(mo_row0[3], edges=("bottom",), sz=4, color="000000")
    set_cell_borders(mo_row1[1], edges=("bottom",), sz=4, color="000000")
    set_cell_borders(mo_row1[3], edges=("bottom",), sz=4, color="000000")

    tbl = mo_table._element
    tbl_pr = tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "none")
        el.set(qn("w:sz"), "0")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "auto")
        borders.append(el)
    tbl_pr.append(borders)
    _set_table_cell_margins(mo_table)

    # Fixed layout and explicit grid for mo_table
    tbl_layout = OxmlElement("w:tblLayout")
    tbl_layout.set(qn("w:type"), "fixed")
    tbl_pr.append(tbl_layout)
    tbl_grid = OxmlElement("w:tblGrid")
    for w in mo_col_widths:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(int(w.twips)))
        tbl_grid.append(gc)
    tbl_pr.addnext(tbl_grid)

    add_paragraph("", space_after=6)

    # Treating Doctor
    add_section_title("TREATING DOCTOR", space_before=6, space_after=2)
    td_table = doc.add_table(rows=2, cols=4)
    td_table.autofit = False
    td_col_widths = [Mm(20), Mm(60), Mm(20), Mm(60)]
    td_row0 = td_table.rows[0].cells
    td_row0[0].text = ""
    p = td_row0[0].paragraphs[0]
    r = p.add_run("Name:")
    r.bold = True
    r.font.size = Pt(8)
    r.font.name = "Helvetica"
    td_row0[1].text = ""
    td_row0[2].text = ""
    p = td_row0[2].paragraphs[0]
    r = p.add_run("Reg. No.:")
    r.bold = True
    r.font.size = Pt(8)
    r.font.name = "Helvetica"
    td_row0[3].text = ""
    td_row1 = td_table.rows[1].cells
    td_row1[0].text = ""
    p = td_row1[0].paragraphs[0]
    r = p.add_run("Signature:")
    r.bold = True
    r.font.size = Pt(8)
    r.font.name = "Helvetica"
    td_row1[1].text = ""
    td_row1[2].text = ""
    p = td_row1[2].paragraphs[0]
    r = p.add_run("Date:")
    r.bold = True
    r.font.size = Pt(8)
    r.font.name = "Helvetica"
    td_row1[3].text = ""

    for row in td_table.rows:
        for i, cell in enumerate(row.cells):
            cell.width = td_col_widths[i]

    set_cell_borders(td_row0[1], edges=("bottom",), sz=4, color="000000")
    set_cell_borders(td_row0[3], edges=("bottom",), sz=4, color="000000")
    set_cell_borders(td_row1[1], edges=("bottom",), sz=4, color="000000")
    set_cell_borders(td_row1[3], edges=("bottom",), sz=4, color="000000")

    tbl = td_table._element
    tbl_pr = tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "none")
        el.set(qn("w:sz"), "0")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "auto")
        borders.append(el)
    tbl_pr.append(borders)
    _set_table_cell_margins(td_table)

    # Fixed layout and explicit grid for td_table
    tbl_layout = OxmlElement("w:tblLayout")
    tbl_layout.set(qn("w:type"), "fixed")
    tbl_pr.append(tbl_layout)
    tbl_grid = OxmlElement("w:tblGrid")
    for w in td_col_widths:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(int(w.twips)))
        tbl_grid.append(gc)
    tbl_pr.addnext(tbl_grid)

    add_paragraph("", space_after=15)

    # Hospital stamp area
    stamp_title = doc.add_paragraph()
    stamp_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    stamp_title.paragraph_format.space_before = Pt(0)
    stamp_title.paragraph_format.space_after = Pt(3)
    stamp_run = stamp_title.add_run("HOSPITAL STAMP / AUTHORIZATION")
    stamp_run.bold = True
    stamp_run.font.size = Pt(10)
    stamp_run.font.name = "Helvetica"

    stamp_table = doc.add_table(rows=1, cols=1)
    stamp_table.autofit = False
    stamp_cell = stamp_table.rows[0].cells[0]
    stamp_cell.width = Mm(60)
    # Set height via paragraph
    p = stamp_cell.paragraphs[0]
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    # Add border box
    set_cell_borders(stamp_cell, edges=("top", "left", "bottom", "right"), sz=8, color="808080")

    tbl = stamp_table._element
    tbl_pr = tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "8")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "808080")
        borders.append(el)
    tbl_pr.append(borders)
    _set_table_cell_margins(stamp_table)

    # Fixed layout and explicit grid for stamp_table
    tbl_layout = OxmlElement("w:tblLayout")
    tbl_layout.set(qn("w:type"), "fixed")
    tbl_pr.append(tbl_layout)
    tbl_grid = OxmlElement("w:tblGrid")
    gc = OxmlElement("w:gridCol")
    gc.set(qn("w:w"), str(int(Mm(60).twips)))
    tbl_grid.append(gc)
    tbl_pr.addnext(tbl_grid)

    # Save to bytes
    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def _build_docx_header(header, hospital_name, hospital_address,
                       hospital_logo=None, hospital_emblem=None):
    """Build the first-page header with hospital branding."""
    from docx.shared import Pt, Mm, Inches
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    from io import BytesIO

    # Use a 3-column table: logo | centered text | emblem
    # Total width matches page content width (210mm - 40mm margins = 170mm)
    header_table = header.add_table(rows=1, cols=3, width=Mm(170))
    header_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    header_table.autofit = False
    # Column widths: logo 24mm, center 122mm, emblem 24mm = 170mm
    col_widths = [Mm(24), Mm(122), Mm(24)]

    # Set fixed table layout
    tbl = header_table._element
    tbl_pr = tbl.tblPr
    tbl_layout = OxmlElement("w:tblLayout")
    tbl_layout.set(qn("w:type"), "fixed")
    tbl_pr.append(tbl_layout)

    # Set explicit grid columns
    tbl_grid = OxmlElement("w:tblGrid")
    for w in col_widths:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(int(w.twips)))  # mm to dxa/twips
        tbl_grid.append(gc)
    tbl_pr.addnext(tbl_grid)

    def set_cell_margins(cell, top=0, bottom=0, left=1, right=1):
        """Reduce cell margins to prevent wrapping."""
        tc_pr = cell._element.get_or_add_tcPr()
        mar = OxmlElement("w:tcMar")
        for tag, val in (("top", top), ("bottom", bottom), ("start", left), ("end", right),
                         ("left", left), ("right", right)):
            el = OxmlElement(f"w:{tag}")
            el.set(qn("w:w"), str(val))
            el.set(qn("w:type"), "dxa")
            mar.append(el)
        tc_pr.append(mar)

    def remove_table_borders(table):
        tbl = table._element
        tbl_pr = tbl.tblPr
        borders = OxmlElement("w:tblBorders")
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            el = OxmlElement(f"w:{edge}")
            el.set(qn("w:val"), "none")
            el.set(qn("w:sz"), "0")
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), "auto")
            borders.append(el)
        tbl_pr.append(borders)

    # Left cell: logo
    logo_cell = header_table.rows[0].cells[0]
    logo_cell.width = col_widths[0]
    set_cell_margins(logo_cell)
    p = logo_cell.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    if hospital_logo:
        run = p.add_run()
        run.add_picture(BytesIO(hospital_logo), width=Mm(20), height=Mm(22))

    # Center cell: name, address, title, divider
    center_cell = header_table.rows[0].cells[1]
    center_cell.width = col_widths[1]
    set_cell_margins(center_cell)
    center_cell.paragraphs[0]._element.getparent().remove(center_cell.paragraphs[0]._element)

    # Hospital name
    name_p = center_cell.add_paragraph()
    name_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    name_p.paragraph_format.space_before = Pt(0)
    name_p.paragraph_format.space_after = Pt(0)
    name_run = name_p.add_run(hospital_name)
    name_run.bold = True
    name_run.font.size = Pt(11)
    name_run.font.name = "Helvetica"

    # Hospital address
    addr_p = center_cell.add_paragraph()
    addr_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    addr_p.paragraph_format.space_before = Pt(0)
    addr_p.paragraph_format.space_after = Pt(0)
    addr_run = addr_p.add_run(hospital_address)
    addr_run.font.size = Pt(11)
    addr_run.font.name = "Helvetica"

    # Spacer
    spacer_p = center_cell.add_paragraph()
    spacer_p.paragraph_format.space_before = Pt(0)
    spacer_p.paragraph_format.space_after = Pt(0)
    spacer_run = spacer_p.add_run("")
    spacer_run.font.size = Pt(6)

    # DISCHARGE SUMMARY title centered, underlined
    title_p = center_cell.add_paragraph()
    title_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title_p.paragraph_format.space_before = Pt(0)
    title_p.paragraph_format.space_after = Pt(0)
    title_run = title_p.add_run("DISCHARGE SUMMARY")
    title_run.bold = True
    title_run.font.size = Pt(16)
    title_run.font.name = "Helvetica"
    title_run.underline = True

    # Horizontal divider line below title
    divider_p = center_cell.add_paragraph()
    divider_p.paragraph_format.space_before = Pt(0)
    divider_p.paragraph_format.space_after = Pt(0)
    _add_bottom_border(divider_p)

    # Right cell: emblem
    emblem_cell = header_table.rows[0].cells[2]
    emblem_cell.width = col_widths[2]
    set_cell_margins(emblem_cell)
    p = emblem_cell.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    if hospital_emblem:
        run = p.add_run()
        run.add_picture(BytesIO(hospital_emblem), width=Mm(20), height=Mm(17))

    # Set column widths on all rows
    for row in header_table.rows:
        for i, cell in enumerate(row.cells):
            cell.width = col_widths[i]

    remove_table_borders(header_table)


def _add_bottom_border(paragraph):
    """Add a bottom border line to a paragraph."""
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    pPr = paragraph._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "8")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "000000")
    pBdr.append(bottom)
    pPr.append(pBdr)


def _set_table_cell_margins(table, left_dxa=30, right_dxa=30, top_dxa=0, bottom_dxa=0):
    """Reduce cell margins on all cells of a table to prevent wrapping."""
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    for row in table.rows:
        for cell in row.cells:
            tc_pr = cell._element.get_or_add_tcPr()
            mar = OxmlElement("w:tcMar")
            for tag, val in (("top", top_dxa), ("bottom", bottom_dxa),
                             ("start", left_dxa), ("end", right_dxa),
                             ("left", left_dxa), ("right", right_dxa)):
                el = OxmlElement(f"w:{tag}")
                el.set(qn("w:w"), str(val))
                el.set(qn("w:type"), "dxa")
                mar.append(el)
            tc_pr.append(mar)


def _add_centered_page_number(footer):
    """Add a centered 'Page X of Y' field to a footer."""
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    # Ensure there's at least one paragraph
    if not footer.paragraphs:
        p = footer.add_paragraph()
    else:
        p = footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)

    run = p.add_run("Page ")
    run.font.size = Pt(8)
    run.font.name = "Helvetica"

    # PAGE field
    fldChar1 = OxmlElement("w:fldChar")
    fldChar1.set(qn("w:fldCharType"), "begin")
    instrText = OxmlElement("w:instrText")
    instrText.set(qn("xml:space"), "preserve")
    instrText.text = "PAGE"
    fldChar2 = OxmlElement("w:fldChar")
    fldChar2.set(qn("w:fldCharType"), "end")
    run._r.append(fldChar1)
    run._r.append(instrText)
    run._r.append(fldChar2)

    run2 = p.add_run(" of ")
    run2.font.size = Pt(8)
    run2.font.name = "Helvetica"

    # NUMPAGES field
    fldChar3 = OxmlElement("w:fldChar")
    fldChar3.set(qn("w:fldCharType"), "begin")
    instrText2 = OxmlElement("w:instrText")
    instrText2.set(qn("xml:space"), "preserve")
    instrText2.text = "NUMPAGES"
    fldChar4 = OxmlElement("w:fldChar")
    fldChar4.set(qn("w:fldCharType"), "end")
    run2._r.append(fldChar3)
    run2._r.append(instrText2)
    run2._r.append(fldChar4)


def _section_text(sections: dict, key: str) -> str:
    section = sections.get(key)
    return section.get("text", "") if isinstance(section, dict) and isinstance(section.get("text", ""), str) else ""


def _document_section_texts(sections: dict) -> dict[str, str]:
    values = {key: _section_text(sections, key) for key in CANONICAL_DRAFT_SECTION_KEYS}
    optional_keys = (
        CHIEF_COMPLAINTS,
        "condition_at_discharge",
        "investigation_advised_on_fu",
        "advice_at_discharge",
        "emergency_instructions",
        "emergency_contact",
    )
    values.update({key: _section_text(sections, key) for key in optional_keys})
    if FINAL_DIAGNOSIS not in sections:
        values[FINAL_DIAGNOSIS] = _section_text(sections, "diagnosis")
    if FOLLOW_UP_INSTRUCTIONS not in sections:
        values[FOLLOW_UP_INSTRUCTIONS] = _section_text(sections, "advice_on_follow_up")
    return values


def _section_needs_raw_display(text: str, recognized_labels: set[str]) -> bool:
    if not text.strip():
        return False
    labels = {label.casefold() for label in recognized_labels}
    seen: set[str] = set()
    for part in re.split(r"\s*\|\s*", text):
        key, separator, _ = part.partition(":")
        normalized = key.strip().casefold()
        if not separator or normalized not in labels or normalized in seen:
            return True
        seen.add(normalized)
    return False


def _label_value(text: str, label: str) -> str | None:
    for part in re.split(r"\s*\|\s*", text):
        key, separator, value = part.partition(":")
        if separator and key.strip().casefold() == label.casefold():
            return value.strip()
    return None


def _label_value_or_fallback(text: str, label: str, fallback: str) -> str:
    value = _label_value(text, label)
    return fallback if value is None else value


def _format_date(value) -> str:
    return value.strftime("%d/%m/%Y") if value else ""


def _format_time(value) -> str:
    return value.strftime("%H:%M") if value else ""


def _medication_rows(text: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    matches = list(re.finditer(r"(?:^|\|\s*)Medication:\s*", text))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        chunk = text[match.end():end].strip(" |")
        fields = {"medicine": "", "route": "", "m_qty": "", "a_qty": "", "e_qty": "", "n_qty": "", "af_bf": "", "duration": "", "instructions": ""}
        pieces = re.split(r"\s*\|\s*", chunk)
        if pieces:
            fields["medicine"] = pieces[0].strip()
        for piece in pieces[1:]:
            key, separator, value = piece.partition(":")
            if not separator:
                continue
            normalized = key.strip().casefold()
            if normalized in ("strength", "dosage", "frequency"):
                instruction = f"{key.strip()}: {value.strip()}"
                fields["instructions"] = "; ".join(
                    filter(None, (fields["instructions"], instruction))
                )
            elif normalized == "route":
                fields["route"] = value.strip()
            elif normalized == "duration":
                fields["duration"] = value.strip()
        if fields["medicine"]:
            rows.append({key: _escape(value) for key, value in fields.items()})
    if not rows and text.strip():
        rows.append({
            "medicine": _escape(text.strip()),
            "route": "",
            "m_qty": "",
            "a_qty": "",
            "e_qty": "",
            "n_qty": "",
            "af_bf": "",
            "duration": "",
            "instructions": "",
        })
    return rows


def _follow_up_dates(text: str) -> str:
    dates = re.findall(r"\(Due:\s*([^)]*)\)", text, flags=re.IGNORECASE)
    return "; ".join(value.strip() for value in dates if value.strip())


def _escape(value: str) -> str:
    return escape(value, {"'": "&#x27;"}) if value else ""


def get_pdf_download_url(
    storage_key: str,
    tenant_id: UUID,
    disposition: str = "attachment",
) -> str:
    """Generate a signed URL for a stored PDF.

    Uses the configured storage backend (R2) to generate
    a temporary signed URL with 60s expiry.
    """
    try:
        storage = get_pdf_storage()
        if isinstance(storage, R2Storage):
            if disposition == "inline":
                return storage.create_pdf_download_url(
                    storage_key,
                    tenant_id,
                    disposition="inline",
                )
            return storage.create_pdf_download_url(storage_key, tenant_id)
        else:
            # This branch should never be reached since R2 is the only backend
            raise StorageUnavailable("Unexpected storage backend: expected R2Storage")
    except StorageUnavailable:
        raise
    except Exception as exc:
        raise StorageUnavailable("Could not prepare private PDF download") from exc
