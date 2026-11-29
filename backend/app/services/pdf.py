"""PDF generation service for approved discharge summary drafts.

Generates professional clinical PDF documents from approved draft versions
and stores them securely in private R2 storage.
"""

from __future__ import annotations

from datetime import datetime, timezone
import re
from uuid import UUID
from xml.sax.saxutils import escape

from app.models.identity import (
    DoctorReview, DraftVersion, Encounter, GeneratedPDF, HospitalProfile, Patient,
    TenantMembership, User, ValidationResult,
)
from app.services.ai.extraction_schema import PDFTemplateData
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
            or draft_version.status != "approved"
            or draft_version.approved_by_user_id is None
            or draft_version.approved_at is None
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
        if (
            validation is None
            or approval_review is None
            or (blocking_findings and not acknowledged_findings(approval_review))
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

        patient_section = _section_text(sections, "patient_and_encounter_details")
        admission_section = _section_text(sections, "admission_details")
        follow_up_section = _section_text(sections, "follow_up_instructions")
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
            uhid=_escape(_label_value(patient_section, "Medical Record Number") or patient.patient_code),
            ipd_number=_escape(encounter.encounter_number),
            patient_name=_escape(patient.name),
            gender=_escape(_label_value(patient_section, "Gender")),
            treating_consultant=_escape(approval_user or ""),
            admission_date=_escape(_format_date(encounter.admission_date) or _label_value(admission_section, "Admission Date")),
            admission_time=_escape(_format_time(encounter.admission_date)),
            discharge_date=_escape(_format_date(encounter.discharge_date) or _label_value(admission_section, "Discharge Date")),
            discharge_time=_escape(_format_time(encounter.discharge_date)),
            clinical_history=_escape(_section_text(sections, "clinical_history")),
            examination_findings=_escape(_section_text(sections, "examination_findings")),
            condition_at_discharge=_escape(encounter.discharge_condition or ""),
            diagnosis=_escape(_section_text(sections, "final_diagnosis")),
            investigation=_escape(_section_text(sections, "investigations")),
            procedures_and_treatment=_escape(_section_text(sections, "procedures_and_treatment")),
            treatment_advised=_medication_rows(_section_text(sections, "discharge_medications")),
            follow_up_date=_escape(_follow_up_dates(follow_up_section)),
            advice_on_follow_up=_escape(follow_up_section),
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


def _section_text(sections: dict, key: str) -> str:
    section = sections.get(key)
    return section.get("text", "") if isinstance(section, dict) and isinstance(section.get("text", ""), str) else ""


def _label_value(text: str, label: str) -> str:
    for part in re.split(r"\s*\|\s*", text):
        key, separator, value = part.partition(":")
        if separator and key.strip().casefold() == label.casefold():
            return value.strip()
    return ""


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
            if normalized == "dosage":
                fields["instructions"] = value.strip()
            elif normalized == "route":
                fields["route"] = value.strip()
            elif normalized == "frequency":
                fields["instructions"] = "; ".join(filter(None, (fields["instructions"], value.strip())))
            elif normalized == "duration":
                fields["duration"] = value.strip()
        if fields["medicine"]:
            rows.append({key: _escape(value) for key, value in fields.items()})
    return rows


def _follow_up_dates(text: str) -> str:
    dates = re.findall(r"\(Due:\s*([^)]*)\)", text, flags=re.IGNORECASE)
    return "; ".join(value.strip() for value in dates if value.strip())


def _escape(value: str) -> str:
    return escape(value, {"'": "&#x27;"}) if value else ""


def get_pdf_download_url(storage_key: str, tenant_id: UUID) -> str:
    """Generate a signed download URL for a stored PDF.

    Uses the configured storage backend (R2) to generate
    a temporary signed URL with 60s expiry.
    """
    try:
        storage = get_pdf_storage()
        if isinstance(storage, R2Storage):
            return storage.create_pdf_download_url(storage_key, tenant_id)
        else:
            # This branch should never be reached since R2 is the only backend
            raise StorageUnavailable("Unexpected storage backend: expected R2Storage")
    except StorageUnavailable:
        raise
    except Exception as exc:
        raise StorageUnavailable("Could not prepare private PDF download") from exc
