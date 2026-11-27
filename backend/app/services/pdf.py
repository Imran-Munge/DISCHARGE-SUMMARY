"""PDF generation service for approved discharge summary drafts.

Generates professional clinical PDF documents from approved draft versions
and stores them securely in private storage.
"""

from __future__ import annotations

from io import BytesIO
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib.enums import TA_LEFT, TA_CENTER, TA_JUSTIFY
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
    HRFlowable,
)

from app.models.identity import GeneratedPDF, DraftVersion, Encounter, HospitalProfile
from app.services.storage import StorageUnavailable
from app.services.storage_factory import store_pdf, create_pdf_download_url, get_pdf_storage
from app.services.r2_storage import R2Storage
from sqlalchemy import select


class PDFGenerationError(Exception):
    """Raised when PDF generation fails."""


def generate_discharge_summary_pdf(
    *,
    db_session,
    encounter: Encounter,
    draft_version: DraftVersion,
    generated_pdf: GeneratedPDF,
) -> None:
    """Generate a PDF from an approved draft version and store it securely.

    Updates generated_pdfs in place with storage_key, status, generation_date,
    generation_attempts, and failure_reason.
    """
    generated_pdf.generation_attempts = (generated_pdf.generation_attempts or 0) + 1

    try:
        buffer = BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=letter,
            leftMargin=0.9 * inch,
            rightMargin=0.9 * inch,
            topMargin=0.9 * inch,
            bottomMargin=0.9 * inch,
            title="Discharge Summary",
            author="Discharge Summary System",
        )

        styles = _build_styles()
        story: list[Any] = []

        # Header with hospital branding
        hospital_name = None
        try:
            hospital_profile = db_session.scalar(
                select(HospitalProfile).where(HospitalProfile.tenant_id == encounter.tenant_id)
            )
            if hospital_profile and hospital_profile.settings:
                hospital_name = hospital_profile.settings.get("hospital_name")
        except Exception:
            hospital_profile = None

        header_text = f"{hospital_name} — DISCHARGE SUMMARY" if hospital_name else "DISCHARGE SUMMARY"
        story.append(Paragraph(header_text, styles["title"]))
        story.append(Spacer(1, 0.15 * inch))
        story.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#1a5f7a")))
        story.append(Spacer(1, 0.2 * inch))

        # Patient / Encounter info table
        patient = encounter.patient
        info_data = [
            ["Patient Name:", patient.name or "—"],
            ["Patient Code:", patient.patient_code or "—"],
            ["Encounter Number:", encounter.encounter_number or "—"],
            ["Admission Date:",
             encounter.admission_date.strftime("%d %b %Y") if encounter.admission_date else "—"],
            ["Discharge Date:",
             encounter.discharge_date.strftime("%d %b %Y") if encounter.discharge_date else "—"],
            ["Department:", encounter.department or "—"],
            ["Ward:", encounter.ward or "—"],
            ["Attending Doctor ID:",
             str(encounter.attending_doctor_id) if encounter.attending_doctor_id else "—"],
        ]
        info_table = Table(info_data, colWidths=[1.7 * inch, 4.8 * inch])
        info_table.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
            ("FONTNAME", (1, 0), (1, -1), "Helvetica"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("LINEBELOW", (0, 0), (-1, -2), 0.5, colors.HexColor("#e0e0e0")),
        ]))
        story.append(info_table)
        story.append(Spacer(1, 0.25 * inch))

        # Draft sections
        content = draft_version.content or {}
        sections = content.get("sections", {}) if isinstance(content, dict) else {}

        for section_key, section_data in sections.items():
            if isinstance(section_data, dict):
                section_title = section_key.replace("_", " ").title()
                story.append(Paragraph(section_title, styles["section"]))
                story.append(Spacer(1, 0.08 * inch))

                section_text = section_data.get("text", "")
                if section_text:
                    story.append(Paragraph(section_text, styles["body"]))
                    story.append(Spacer(1, 0.06 * inch))

                missing = section_data.get("missing_information", [])
                if missing and isinstance(missing, list):
                    story.append(Paragraph(
                        f"Missing Information: {', '.join(missing)}",
                        styles["missing"],
                    ))
                    story.append(Spacer(1, 0.04 * inch))

                conflicts = section_data.get("conflicts", [])
                if conflicts and isinstance(conflicts, list):
                    story.append(Paragraph(
                        f"Conflicts: {', '.join(conflicts)}",
                        styles["conflicts"],
                    ))
                    story.append(Spacer(1, 0.06 * inch))

        story.append(Spacer(1, 0.3 * inch))

        # Approval info
        draft_version_ref = draft_version.version_number if hasattr(draft_version, 'version_number') else None

        approval_data = [
            ["Draft Version:", str(draft_version_ref) if draft_version_ref else "—"],
            ["Generated On:",
             datetime.now(timezone.utc).strftime("%d %b %Y %H:%M UTC")],
            ["Status:", "Approved"],
            ["Review Required: No (clinician approved)"],
        ]
        approval_table = Table(approval_data, colWidths=[1.7 * inch, 4.8 * inch])
        approval_table.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
            ("FONTNAME", (1, 0), (1, -1), "Helvetica"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("LINEABOVE", (0, 0), (-1, 0), 0.5, colors.HexColor("#e0e0e0")),
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f4f8fa")),
        ]))
        story.append(approval_table)

        doc.build(buffer)
        buffer.seek(0)
        pdf_bytes = buffer.read()

        # Store in private storage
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
                    expected_checksum="",  # Cloudinary computes its own
                    body=pdf_bytes,
                )
        except StorageUnavailable as exc:
            generated_pdf.status = "failed"
            generated_pdf.failure_reason = f"Storage unavailable: {exc}"
            raise PDFGenerationError(str(exc)) from exc

        generated_pdf.storage_key = key
        generated_pdf.status = "completed"
        generated_pdf.generation_date = datetime.now(timezone.utc)

    except PDFGenerationError:
        raise
    except Exception as exc:
        generated_pdf.status = "failed"
        generated_pdf.failure_reason = str(exc)
        raise PDFGenerationError(str(exc)) from exc


def _build_styles() -> dict[str, ParagraphStyle]:
    """Build paragraph styles for the PDF."""
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle(
            "Title", parent=base["Title"],
            fontName="Helvetica-Bold", fontSize=18,
            textColor=colors.HexColor("#1a5f7a"),
            alignment=TA_CENTER, spaceAfter=6,
        ),
        "section": ParagraphStyle(
            "Section", parent=base["Heading2"],
            fontName="Helvetica-Bold", fontSize=12,
            textColor=colors.HexColor("#1a5f7a"),
            spaceBefore=10, spaceAfter=4,
        ),
        "body": ParagraphStyle(
            "Body", parent=base["BodyText"],
            fontName="Helvetica", fontSize=9.5, leading=13,
            alignment=TA_JUSTIFY, spaceAfter=6,
        ),
        "missing": ParagraphStyle(
            "Missing", parent=base["BodyText"],
            fontName="Helvetica-Oblique", fontSize=8.5, leading=11,
            textColor=colors.HexColor("#b35900"), spaceBefore=2, spaceAfter=6,
        ),
        "conflicts": ParagraphStyle(
            "Conflicts", parent=base["BodyText"],
            fontName="Helvetica-Oblique", fontSize=8.5, leading=11,
            textColor=colors.HexColor("#b00020"), spaceBefore=2, spaceAfter=6,
        ),
    }


def get_pdf_download_url(storage_key: str, tenant_id: UUID) -> str:
    """Generate a signed download URL for a stored PDF.

    Uses the configured storage backend (R2 or Cloudinary) to generate
    a temporary signed URL.
    """
    try:
        storage = get_pdf_storage()
        if isinstance(storage, R2Storage):
            return storage.create_pdf_download_url(storage_key, tenant_id)
        else:
            # Cloudinary fallback
            import cloudinary.utils
            url, _ = cloudinary.utils.cloudinary_url(
                storage_key,
                resource_type="raw",
                type="authenticated",
                sign_url=True,
                expires_in=300,  # 5 minutes (legacy)
            )
            return url
    except Exception:
        # Fallback: return the storage key as-is (caller should handle)
        return storage_key
