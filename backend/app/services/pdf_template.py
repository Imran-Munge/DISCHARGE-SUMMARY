"""Exact-layout PDF template renderer for the hospital discharge summary.

Reproduces the 3-page reference PDF from The Millennium Multispeciality Hospital
& Diagnostic Center with precise measurements, positioning, and styling.
"""

from __future__ import annotations

from io import BytesIO
from typing import Any
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm, cm
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.enums import TA_LEFT, TA_CENTER, TA_RIGHT, TA_JUSTIFY
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
    PageBreak, HRFlowable, KeepTogether, Flowable
)
from reportlab.pdfgen import canvas

from app.services.ai.extraction_schema import PDFTemplateData


# Page dimensions (A4: 595.28 x 841.89 points)
PAGE_WIDTH, PAGE_HEIGHT = A4
MARGIN_LEFT = 20 * mm
MARGIN_RIGHT = 20 * mm
MARGIN_TOP = 15 * mm
MARGIN_BOTTOM = 15 * mm

# Column widths for medication table (in points)
MED_COL_WIDTHS = [
    30,   # S.No
    135,  # Medicine
    45,   # Route
    35,   # M-Qty
    35,   # A-Qty
    35,   # E-Qty
    35,   # N-Qty
    40,   # AF/BF
    50,   # Duration
    90,   # Instructions
]


class HeaderFooterCanvas(canvas.Canvas):
    """Canvas that draws headers/footers per page and adds page numbers."""

    def __init__(self, *args, **kwargs):
        self.total_pages = 3
        self.current_page = 0
        super().__init__(*args, **kwargs)

    def showPage(self):
        self.current_page += 1
        self._draw_header_footer()
        super().showPage()

    def _draw_header_footer(self):
        page_num = self._pageNumber

        if page_num == 1:
            self._draw_page1_header()
        elif page_num == 2:
            self._draw_page2_header()
        elif page_num == 3:
            self._draw_page3_header()

        # Draw page number
        self.setFont("Helvetica", 8)
        self.drawCentredString(PAGE_WIDTH / 2, 10 * mm, f"Page {page_num} of {self.total_pages}")

    def _draw_page1_header(self):
        """Draw header for page 1."""
        self.saveState()
        # Hospital logo placeholder (left)
        self.setStrokeColor(colors.grey)
        self.setLineWidth(0.5)
        self.rect(MARGIN_LEFT, PAGE_HEIGHT - MARGIN_TOP - 30*mm, 40*mm, 25*mm)
        self.setFont("Helvetica", 7)
        self.drawCentredString(MARGIN_LEFT + 20*mm, PAGE_HEIGHT - MARGIN_TOP - 18*mm, "LOGO")

        # Hospital name and details (center-left)
        self.setFont("Helvetica-Bold", 11)
        self.drawString(MARGIN_LEFT + 45*mm, PAGE_HEIGHT - MARGIN_TOP - 8*mm, "The Millennium Multispeciality Hospital")
        self.setFont("Helvetica-Bold", 10)
        self.drawString(MARGIN_LEFT + 45*mm, PAGE_HEIGHT - MARGIN_TOP - 14*mm, "& Diagnostic Center")

        self.setFont("Helvetica", 7)
        self.drawString(MARGIN_LEFT + 45*mm, PAGE_HEIGHT - MARGIN_TOP - 20*mm, "9, Ulwe, Navi Mumbai, Maharashtra - 410206")
        self.drawString(MARGIN_LEFT + 45*mm, PAGE_HEIGHT - MARGIN_TOP - 25*mm, "Mob: 9004070463")

        # Right logo placeholder
        self.rect(PAGE_WIDTH - MARGIN_RIGHT - 35*mm, PAGE_HEIGHT - MARGIN_TOP - 25*mm, 30*mm, 20*mm)
        self.setFont("Helvetica", 6)
        self.drawCentredString(PAGE_WIDTH - MARGIN_RIGHT - 20*mm, PAGE_HEIGHT - MARGIN_TOP - 15*mm, "HOSPITAL\nEMBLEM")

        # Horizontal line
        self.setLineWidth(1)
        self.line(MARGIN_LEFT, PAGE_HEIGHT - MARGIN_TOP - 32*mm, PAGE_WIDTH - MARGIN_RIGHT, PAGE_HEIGHT - MARGIN_TOP - 32*mm)

        # Title
        self.setFont("Helvetica-Bold", 16)
        self.drawCentredString(PAGE_WIDTH / 2, PAGE_HEIGHT - MARGIN_TOP - 38*mm, "DISCHARGE SUMMARY")
        # Underline
        title_width = self.stringWidth("DISCHARGE SUMMARY", "Helvetica-Bold", 16)
        self.line(
            (PAGE_WIDTH - title_width) / 2, PAGE_HEIGHT - MARGIN_TOP - 40*mm,
            (PAGE_WIDTH + title_width) / 2, PAGE_HEIGHT - MARGIN_TOP - 40*mm
        )

        self.restoreState()

    def _draw_page2_header(self):
        """Draw header for page 2 (simplified)."""
        self.saveState()
        self.setFont("Helvetica-Bold", 9)
        self.drawString(MARGIN_LEFT, PAGE_HEIGHT - MARGIN_TOP - 5*mm, "The Millennium Multispeciality Hospital & Diagnostic Center")
        self.setLineWidth(0.5)
        self.line(MARGIN_LEFT, PAGE_HEIGHT - MARGIN_TOP - 7*mm, PAGE_WIDTH - MARGIN_RIGHT, PAGE_HEIGHT - MARGIN_TOP - 7*mm)
        self.restoreState()

    def _draw_page3_header(self):
        """Draw header for page 3 (minimal)."""
        self.saveState()
        self.setFont("Helvetica", 8)
        self.drawString(MARGIN_LEFT, PAGE_HEIGHT - MARGIN_TOP - 5*mm, "The Millennium Multispeciality Hospital & Diagnostic Center")
        self.setLineWidth(0.3)
        self.line(MARGIN_LEFT, PAGE_HEIGHT - MARGIN_TOP - 7*mm, PAGE_WIDTH - MARGIN_RIGHT, PAGE_HEIGHT - MARGIN_TOP - 7*mm)
        self.restoreState()


def get_styles():
    """Get paragraph styles for the document."""
    styles = getSampleStyleSheet()

    styles.add(ParagraphStyle(
        'SectionTitle', parent=styles['Heading2'],
        fontName='Helvetica-Bold', fontSize=10, leading=13,
        textColor=colors.black, spaceBefore=6, spaceAfter=3,
    ))

    styles.add(ParagraphStyle(
        'FieldLabel', parent=styles['Normal'],
        fontName='Helvetica-Bold', fontSize=8, leading=10,
    ))

    styles.add(ParagraphStyle(
        'FieldValue', parent=styles['Normal'],
        fontName='Helvetica', fontSize=8, leading=10,
    ))

    styles.add(ParagraphStyle(
        'TableHeader', parent=styles['Normal'],
        fontName='Helvetica-Bold', fontSize=7, leading=9,
        alignment=TA_CENTER,
    ))

    styles.add(ParagraphStyle(
        'TableCell', parent=styles['Normal'],
        fontName='Helvetica', fontSize=7, leading=9,
        alignment=TA_LEFT,
    ))

    styles.add(ParagraphStyle(
        'TableCellCenter', parent=styles['Normal'],
        fontName='Helvetica', fontSize=7, leading=9,
        alignment=TA_CENTER,
    ))

    styles.add(ParagraphStyle(
        'Legend', parent=styles['Normal'],
        fontName='Helvetica', fontSize=6.5, leading=8,
    ))

    styles.add(ParagraphStyle(
        'BodyText2', parent=styles['Normal'],
        fontName='Helvetica', fontSize=8, leading=10,
        alignment=TA_JUSTIFY,
    ))

    styles.add(ParagraphStyle(
        'SmallBold', parent=styles['Normal'],
        fontName='Helvetica-Bold', fontSize=8, leading=10,
    ))

    styles.add(ParagraphStyle(
        'FooterNote', parent=styles['Normal'],
        fontName='Helvetica', fontSize=7, leading=9,
    ))

    return styles


def create_pdf_template(data: PDFTemplateData) -> bytes:
    """Generate the exact 3-page discharge summary PDF.

    Args:
        data: Validated template data from extraction

    Returns:
        PDF bytes
    """
    buffer = BytesIO()

    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=MARGIN_LEFT,
        rightMargin=MARGIN_RIGHT,
        topMargin=MARGIN_TOP,
        bottomMargin=MARGIN_BOTTOM + 15*mm,  # Extra space for page number
        title="Discharge Summary",
        author="The Millennium Multispeciality Hospital",
    )

    # Build story
    story = []

    # Page 1 content
    story.extend(build_page1_content(data))
    story.append(PageBreak())

    # Page 2 content
    story.extend(build_page2_content(data))
    story.append(PageBreak())

    # Page 3 content
    story.extend(build_page3_content(data))

    doc.build(story, canvasmaker=HeaderFooterCanvas)
    buffer.seek(0)
    return buffer.read()


def build_page1_content(data: PDFTemplateData) -> list:
    """Build page 1 story content."""
    styles = get_styles()
    story = []

    # Spacer to push content below header (header takes ~45mm)
    story.append(Spacer(1, 42*mm))

    # Patient details table - more compact
    patient_data = [
        [Paragraph("UHID No.:", styles['FieldLabel']), Paragraph(data.uhid or "—", styles['FieldValue']),
         Paragraph("IPD No.:", styles['FieldLabel']), Paragraph(data.ipd_number or "—", styles['FieldValue'])],
        [Paragraph("Name of Patient:", styles['FieldLabel']), Paragraph(data.patient_name or "—", styles['FieldValue']),
         Paragraph("Age:", styles['FieldLabel']), Paragraph(data.age or "—", styles['FieldValue'])],
        [Paragraph("Address:", styles['FieldLabel']), Paragraph(data.address or "—", styles['FieldValue']),
         Paragraph("Gender:", styles['FieldLabel']), Paragraph(data.gender or "—", styles['FieldValue'])],
        [Paragraph("Treating Consultant:", styles['FieldLabel']), Paragraph(data.treating_consultant or "—", styles['FieldValue']),
         Paragraph("Ref. By:", styles['FieldLabel']), Paragraph(data.referring_doctor or "—", styles['FieldValue'])],
        [Paragraph("TPA:", styles['FieldLabel']), Paragraph(data.tpa or "—", styles['FieldValue']),
         Paragraph("Insurance:", styles['FieldLabel']), Paragraph(data.insurance or "—", styles['FieldValue'])],
        [Paragraph("Date of Admission:", styles['FieldLabel']), Paragraph(data.admission_date or "—", styles['FieldValue']),
         Paragraph("Time:", styles['FieldLabel']), Paragraph(data.admission_time or "—", styles['FieldValue'])],
        [Paragraph("Date of Discharge:", styles['FieldLabel']), Paragraph(data.discharge_date or "—", styles['FieldValue']),
         Paragraph("Time:", styles['FieldLabel']), Paragraph(data.discharge_time or "—", styles['FieldValue'])],
    ]

    patient_table = Table(patient_data, colWidths=[35*mm, 55*mm, 30*mm, 55*mm])
    patient_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 1),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 1),
        ('LEFTPADDING', (0, 0), (-1, -1), 2),
        ('RIGHTPADDING', (0, 0), (-1, -1), 2),
        ('LINEBELOW', (0, 0), (-1, -2), 0.3, colors.grey),
    ]))
    story.append(patient_table)
    story.append(Spacer(1, 2*mm))

    # Clinical sections - more compact
    sections = [
        ("CHIEF COMPLAINTS", data.chief_complaints),
        ("CONDITION AT THE TIME OF DISCHARGE", data.condition_at_discharge),
        ("DIAGNOSIS", data.diagnosis),
        ("INVESTIGATION", data.investigation),
    ]

    for title, content in sections:
        story.append(Paragraph(title, styles['SectionTitle']))
        story.append(Spacer(1, 0.5*mm))
        story.append(Paragraph(content or "—", styles['BodyText2']))
        story.append(Spacer(1, 2*mm))

    # Treatment Given section
    story.append(Paragraph("TREATMENT GIVEN", styles['SectionTitle']))
    story.append(Spacer(1, 0.5*mm))

    # Legend
    legend_text = "Notes: M: Morning, A: Afternoon, E: Evening, N: Night, AF: After Food, BF: Before Food"
    story.append(Paragraph(legend_text, styles['Legend']))
    story.append(Spacer(1, 1*mm))

    # Treatment Given table
    treatment_given_rows = data.treatment_given if isinstance(data.treatment_given, list) else []
    med_table_data = build_medication_table_data(treatment_given_rows, include_header=True)
    med_table = Table(med_table_data, colWidths=MED_COL_WIDTHS, repeatRows=1)
    med_table.setStyle(get_medication_table_style())
    story.append(med_table)

    return story


def build_page2_content(data: PDFTemplateData) -> list:
    """Build page 2 story content."""
    styles = get_styles()
    story = []

    # Spacer for header (page 2 header takes ~12mm)
    story.append(Spacer(1, 10*mm))

    # Treatment Advised section (continuation)
    story.append(Paragraph("TREATMENT ADVISED", styles['SectionTitle']))
    story.append(Spacer(1, 0.5*mm))
    story.append(Paragraph("Notes: M: Morning, A: Afternoon, E: Evening, N: Night, AF: After Food, BF: Before Food", styles['Legend']))
    story.append(Spacer(1, 1*mm))

    treatment_advised_rows = data.treatment_advised if isinstance(data.treatment_advised, list) else []
    med_table_data = build_medication_table_data(treatment_advised_rows, include_header=True)
    med_table = Table(med_table_data, colWidths=MED_COL_WIDTHS, repeatRows=1)
    med_table.setStyle(get_medication_table_style())
    story.append(med_table)
    story.append(Spacer(1, 2*mm))

    # Follow Up Date
    story.append(Paragraph("FOLLOW UP DATE", styles['SectionTitle']))
    story.append(Spacer(1, 0.5*mm))
    story.append(Paragraph(data.follow_up_date or "—", styles['BodyText2']))
    story.append(Spacer(1, 2*mm))

    # Advice On Follow Up
    story.append(Paragraph("ADVICE ON FOLLOW UP", styles['SectionTitle']))
    story.append(Spacer(1, 0.5*mm))
    story.append(Paragraph(data.advice_on_follow_up or "—", styles['BodyText2']))
    story.append(Spacer(1, 2*mm))

    # Investigation Advised On F/U
    story.append(Paragraph("INVESTIGATION ADVISED ON F/U", styles['SectionTitle']))
    story.append(Spacer(1, 0.5*mm))
    story.append(Paragraph(data.investigation_advised_on_fu or "—", styles['BodyText2']))
    story.append(Spacer(1, 2*mm))

    # Advice at Discharge
    story.append(Paragraph("ADVICE AT DISCHARGE", styles['SectionTitle']))
    story.append(Spacer(1, 0.5*mm))
    story.append(Paragraph(data.advice_at_discharge or "—", styles['BodyText2']))
    story.append(Spacer(1, 2*mm))

    # Discharge Summary Finalized By
    story.append(Paragraph("DISCHARGE SUMMARY FINALIZED BY", styles['SectionTitle']))
    story.append(Spacer(1, 0.5*mm))
    story.append(Paragraph(data.discharge_summary_finalized_by or "—", styles['BodyText2']))
    story.append(Spacer(1, 2*mm))

    # Emergency instructions
    story.append(Paragraph("EMERGENCY MEDICAL ATTENTION", styles['SectionTitle']))
    story.append(Spacer(1, 0.5*mm))
    story.append(Paragraph(data.emergency_instructions or "In case of any emergency, please contact the hospital immediately.", styles['BodyText2']))
    story.append(Spacer(1, 1*mm))

    story.append(Paragraph("EMERGENCY CONTACT", styles['SectionTitle']))
    story.append(Spacer(1, 0.5*mm))
    story.append(Paragraph(data.emergency_contact or "9004070463", styles['BodyText2']))
    story.append(Spacer(1, 2*mm))

    # Hindi instructions
    if data.hindi_instructions:
        story.append(Paragraph("निर्देश (हिंदी में)", styles['SectionTitle']))
        story.append(Spacer(1, 0.5*mm))
        story.append(Paragraph(data.hindi_instructions, styles['BodyText2']))

    return story


def build_page3_content(data: PDFTemplateData) -> list:
    """Build page 3 story content (mostly blank with authorization areas)."""
    styles = get_styles()
    story = []

    # Spacer for header (page 3 header takes ~12mm)
    story.append(Spacer(1, 10*mm))

    # END OF REPORT
    story.append(Paragraph("END OF REPORT", ParagraphStyle(
        'EndReport', parent=styles['SectionTitle'],
        fontSize=14, alignment=TA_CENTER, spaceBefore=15*mm, spaceAfter=8*mm,
    )))
    story.append(Spacer(1, 10*mm))

    # Patient/Relative acknowledgement
    story.append(Paragraph("PATIENT / RELATIVE ACKNOWLEDGEMENT", styles['SectionTitle']))
    story.append(Spacer(1, 2*mm))
    ack_text = ("I have received the discharge summary and understood the contents. "
                "I have been advised regarding follow-up, medication, and emergency contact.")
    story.append(Paragraph(ack_text, styles['BodyText2']))
    story.append(Spacer(1, 6*mm))

    # Signature lines
    sig_data = [
        [Paragraph("Signature of Patient / Relative:", styles['FieldLabel']), "", "", Paragraph("Date:", styles['FieldLabel']), ""],
        ["", "", "", "", ""],
    ]
    sig_table = Table(sig_data, colWidths=[60*mm, 30*mm, 20*mm, 15*mm, 50*mm])
    sig_table.setStyle(TableStyle([
        ('LINEBELOW', (1, 0), (2, 0), 0.5, colors.black),
        ('LINEBELOW', (4, 0), (4, 0), 0.5, colors.black),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
    ]))
    story.append(sig_table)
    story.append(Spacer(1, 10*mm))

    # Discharge Card Received By
    story.append(Paragraph("DISCHARGE CARD RECEIVED BY", styles['SectionTitle']))
    story.append(Spacer(1, 2*mm))
    received_data = [
        [Paragraph("Name:", styles['FieldLabel']), "", Paragraph("Relation:", styles['FieldLabel']), ""],
        [Paragraph("Signature:", styles['FieldLabel']), "", Paragraph("Date:", styles['FieldLabel']), ""],
    ]
    received_table = Table(received_data, colWidths=[20*mm, 60*mm, 20*mm, 60*mm])
    received_table.setStyle(TableStyle([
        ('LINEBELOW', (1, 0), (1, 0), 0.5, colors.black),
        ('LINEBELOW', (3, 0), (3, 0), 0.5, colors.black),
        ('LINEBELOW', (1, 1), (1, 1), 0.5, colors.black),
        ('LINEBELOW', (3, 1), (3, 1), 0.5, colors.black),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
    ]))
    story.append(received_table)
    story.append(Spacer(1, 10*mm))

    # Medical Officer
    story.append(Paragraph("MEDICAL OFFICER", styles['SectionTitle']))
    story.append(Spacer(1, 2*mm))
    mo_data = [
        [Paragraph("Name:", styles['FieldLabel']), "", Paragraph("Reg. No.:", styles['FieldLabel']), ""],
        [Paragraph("Signature:", styles['FieldLabel']), "", Paragraph("Date:", styles['FieldLabel']), ""],
    ]
    mo_table = Table(mo_data, colWidths=[20*mm, 60*mm, 20*mm, 60*mm])
    mo_table.setStyle(TableStyle([
        ('LINEBELOW', (1, 0), (1, 0), 0.5, colors.black),
        ('LINEBELOW', (3, 0), (3, 0), 0.5, colors.black),
        ('LINEBELOW', (1, 1), (1, 1), 0.5, colors.black),
        ('LINEBELOW', (3, 1), (3, 1), 0.5, colors.black),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
    ]))
    story.append(mo_table)
    story.append(Spacer(1, 10*mm))

    # Treating Doctor
    story.append(Paragraph("TREATING DOCTOR", styles['SectionTitle']))
    story.append(Spacer(1, 2*mm))
    td_data = [
        [Paragraph("Name:", styles['FieldLabel']), "", Paragraph("Reg. No.:", styles['FieldLabel']), ""],
        [Paragraph("Signature:", styles['FieldLabel']), "", Paragraph("Date:", styles['FieldLabel']), ""],
    ]
    td_table = Table(td_data, colWidths=[20*mm, 60*mm, 20*mm, 60*mm])
    td_table.setStyle(TableStyle([
        ('LINEBELOW', (1, 0), (1, 0), 0.5, colors.black),
        ('LINEBELOW', (3, 0), (3, 0), 0.5, colors.black),
        ('LINEBELOW', (1, 1), (1, 1), 0.5, colors.black),
        ('LINEBELOW', (3, 1), (3, 1), 0.5, colors.black),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
    ]))
    story.append(td_table)
    story.append(Spacer(1, 15*mm))

    # Hospital stamp area
    story.append(Paragraph("HOSPITAL STAMP / AUTHORIZATION", ParagraphStyle(
        'StampTitle', parent=styles['SectionTitle'], alignment=TA_CENTER,
    )))
    story.append(Spacer(1, 3*mm))
    # Stamp placeholder box
    stamp_data = [[""]]
    stamp_table = Table(stamp_data, colWidths=[60*mm], rowHeights=[25*mm])
    stamp_table.setStyle(TableStyle([
        ('BOX', (0, 0), (-1, -1), 1, colors.grey),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    story.append(stamp_table)

    return story


def build_medication_table_data(rows: list[dict], include_header: bool = True) -> list:
    """Build medication table data for ReportLab Table."""
    data = []

    if include_header:
        headers = ["S.No", "MEDICINE", "ROUTE", "M-Qty", "A-Qty", "E-Qty", "N-Qty", "AF/BF", "DURATION", "INSTRUCTIONS"]
        header_row = [Paragraph(h, get_styles()['TableHeader']) for h in headers]
        data.append(header_row)

    for i, row in enumerate(rows, 1):
        if not row:
            continue
        serial = str(row.get('serial_number', i))
        med_row = [
            Paragraph(serial, get_styles()['TableCellCenter']),
            Paragraph(row.get('medicine', ''), get_styles()['TableCell']),
            Paragraph(row.get('route', ''), get_styles()['TableCellCenter']),
            Paragraph(row.get('m_qty', ''), get_styles()['TableCellCenter']),
            Paragraph(row.get('a_qty', ''), get_styles()['TableCellCenter']),
            Paragraph(row.get('e_qty', ''), get_styles()['TableCellCenter']),
            Paragraph(row.get('n_qty', ''), get_styles()['TableCellCenter']),
            Paragraph(row.get('af_bf', ''), get_styles()['TableCellCenter']),
            Paragraph(row.get('duration', ''), get_styles()['TableCellCenter']),
            Paragraph(row.get('instructions', ''), get_styles()['TableCell']),
        ]
        data.append(med_row)

    # Add empty rows if needed for visual consistency (minimum 6 rows on page 1)
    if include_header and len(data) < 7:  # 1 header + 6 data rows
        for _ in range(7 - len(data)):
            empty_row = [Paragraph("", get_styles()['TableCell']) for _ in range(10)]
            data.append(empty_row)

    return data


def get_medication_table_style() -> TableStyle:
    """Get the exact medication table style matching reference."""
    return TableStyle([
        # Header row
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#e8e8e8")),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 7),
        ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ('LEFTPADDING', (0, 0), (-1, -1), 2),
        ('RIGHTPADDING', (0, 0), (-1, -1), 2),

        # Grid
        ('GRID', (0, 0), (-1, -1), 0.5, colors.black),
        ('LINEBELOW', (0, 0), (-1, 0), 1, colors.black),

        # Data rows
        ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
        ('FONTSIZE', (0, 1), (-1, -1), 7),
        ('ALIGN', (0, 1), (0, -1), 'CENTER'),  # S.No centered
        ('ALIGN', (2, 1), (8, -1), 'CENTER'),  # Route through Duration centered
        ('ALIGN', (1, 1), (1, -1), 'LEFT'),    # Medicine left
        ('ALIGN', (9, 1), (9, -1), 'LEFT'),    # Instructions left

        # Alternate row shading
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor("#f9f9f9")]),
    ])


# Backward compatibility function
def generate_discharge_summary_pdf_new(
    *,
    db_session,
    encounter,
    draft_version,
    generated_pdf,
) -> None:
    """New PDF generation using exact template.

    This replaces the old generate_discharge_summary_pdf function.
    """
    from app.services.ai.extraction_schema import PDFTemplateData
    from app.models.identity import HospitalProfile
    from sqlalchemy import select

    generated_pdf.generation_attempts = (generated_pdf.generation_attempts or 0) + 1

    try:
        # Get hospital profile for branding
        hospital_name = "The Millennium Multispeciality Hospital & Diagnostic Center"
        hospital_address = "9, Ulwe, Navi Mumbai, Maharashtra - 410206"
        hospital_phone = "9004070463"

        try:
            hospital_profile = db_session.scalar(
                select(HospitalProfile).where(HospitalProfile.tenant_id == encounter.tenant_id)
            )
            if hospital_profile and hospital_profile.settings:
                hospital_name = hospital_profile.settings.get("hospital_name", hospital_name)
                hospital_address = hospital_profile.settings.get("hospital_address", hospital_address)
                hospital_phone = hospital_profile.settings.get("hospital_phone", hospital_phone)
        except Exception:
            pass

        # Get draft content
        content = draft_version.content or {}
        sections = content.get("sections", {}) if isinstance(content, dict) else {}

        # Build template data from draft
        template_data = PDFTemplateData(
            hospital_name=hospital_name,
            hospital_address=hospital_address,
            hospital_phone=hospital_phone,
            uhid=sections.get("patient_and_encounter_details", {}).get("text", "").split("UHID:")[-1].split("\n")[0].strip() if "UHID" in sections.get("patient_and_encounter_details", {}).get("text", "") else "",
            ipd_number=sections.get("patient_and_encounter_details", {}).get("text", "").split("IPD:")[-1].split("\n")[0].strip() if "IPD" in sections.get("patient_and_encounter_details", {}).get("text", "") else "",
            patient_name=encounter.patient.name if encounter.patient else "",
            # ... map other fields from sections
        )

        pdf_bytes = create_pdf_template(template_data)

        # Store in private storage
        from app.services.storage_factory import get_pdf_storage
        from app.services.r2_storage import R2Storage
        from app.services.storage import StorageUnavailable

        try:
            storage = get_pdf_storage()
            if isinstance(storage, R2Storage):
                key = storage.store_pdf(encounter.tenant_id, encounter.id, pdf_bytes)
            else:
                from app.services.cloudinary_upload_storage import CloudinaryUploadStorage
                storage = CloudinaryUploadStorage()
                key = storage.store(
                    tenant_id=encounter.tenant_id,
                    upload_id=encounter.id,
                    content_type="application/pdf",
                    expected_size=len(pdf_bytes),
                    expected_checksum="",
                    body=pdf_bytes,
                )
        except StorageUnavailable as exc:
            generated_pdf.status = "failed"
            generated_pdf.failure_reason = f"Storage unavailable: {exc}"
            raise Exception(str(exc)) from exc

        generated_pdf.storage_key = key
        generated_pdf.status = "completed"
        from datetime import datetime, timezone
        generated_pdf.generation_date = datetime.now(timezone.utc)

    except Exception as exc:
        generated_pdf.status = "failed"
        generated_pdf.failure_reason = str(exc)
        raise