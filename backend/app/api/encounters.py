from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.orm import Session, joinedload

from app.core.authz import (
    AuthenticatedUser,
    get_authenticated_user,
    get_tenant_db,
    get_tenant_id_from_db,
)
from app.models import (
    DischargeSummary, DoctorReview, DraftVersion, Encounter, GeneratedPDF,
    Patient, UploadObject, ValidationResult,
)
from app.schemas.ai_pipeline import PipelineResponse, map_pipeline_result
from app.schemas.encounters import (
    DraftDetailsResponse, DraftSectionEditRequest, DraftSectionEditResponse,
    DoctorReviewDecisionRequest, EncounterCreate, EncounterResponse, EncounterUpdate, PDFDownloadResponse,
    PDFGenerationResponse, SummaryResponse,
)
from app.services.ai.dependencies import get_pipeline_orchestrator
from app.services.ai.pipeline import PipelineOrchestrator
from app.services.audit import record_event
from app.services.pdf import generate_discharge_summary_pdf, get_pdf_download_url

router = APIRouter(prefix="/v1", tags=["encounters"])


def _response(encounter: Encounter, patient: Patient | None = None) -> EncounterResponse:
    patient = patient or encounter_patient(encounter, db=None)
    summary = encounter.summary
    return EncounterResponse(
        id=encounter.id, tenant_id=encounter.tenant_id,
        patient={"id": patient.id, "patient_code": patient.patient_code, "name": patient.name},
        encounter_number=encounter.encounter_number,
        admission_date=encounter.admission_date, discharge_date=encounter.discharge_date,
        department=encounter.department, ward=encounter.ward, bed_number=encounter.bed_number,
        attending_doctor_id=encounter.attending_doctor_id, discharge_type=encounter.discharge_type,
        discharge_condition=encounter.discharge_condition, status=encounter.status,
        created_by_user_id=encounter.created_by_user_id, created_at=encounter.created_at,
        updated_at=encounter.updated_at,
        summary=SummaryResponse(
            id=summary.id, template_type=summary.template_type, clinical_notes=summary.clinical_notes,
            status=summary.status, created_at=summary.created_at, updated_at=summary.updated_at,
        ) if summary else None,
    )


def encounter_patient(_encounter: Encounter, db: Session | None = None) -> Patient:
    raise RuntimeError("Encounter patient must be loaded by the caller")


def _get(db: Session, encounter_id: UUID, tenant_id: UUID | None = None) -> Encounter:
    query = select(Encounter).where(Encounter.id == encounter_id)
    if tenant_id is not None:
        query = query.where(Encounter.tenant_id == tenant_id)
    encounter = db.scalar(query)
    if encounter is None:
        raise HTTPException(status_code=404, detail="Encounter not found")
    return encounter


def _generate_number(db: Session) -> str:
    year = datetime.now(timezone.utc).year
    prefix = f"ENC-{year}-"
    while True:
        candidate = prefix + uuid4().hex[:8].upper()
        exists = db.scalar(select(Encounter.id).where(Encounter.encounter_number == candidate))
        if not exists:
            return candidate


@router.post("/encounters", response_model=EncounterResponse, status_code=status.HTTP_201_CREATED)
def create_encounter(
    payload: EncounterCreate,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    patient = _patient(db, payload.patient_id, tenant_id, active_only=True, lock=True)
    encounter = Encounter(
        tenant_id=tenant_id, patient_id=patient.id, encounter_number=_generate_number(db),
        admission_date=payload.admission_date, discharge_date=payload.discharge_date,
        department=payload.department, ward=payload.ward, bed_number=payload.bed_number,
        attending_doctor_id=payload.attending_doctor_id, discharge_type=payload.discharge_type,
        discharge_condition=payload.discharge_condition, status="draft", created_by_user_id=identity.user.id,
    )
    db.add(encounter)
    db.flush()
    summary = DischargeSummary(
        tenant_id=tenant_id, patient_id=patient.id, encounter_id=encounter.id,
        template_type=payload.template_type, clinical_notes=payload.clinical_notes,
        status="draft", created_by_user_id=identity.user.id, updated_by_user_id=identity.user.id,
    )
    encounter.summary = summary
    db.add(summary)
    record_event(db, action="encounter.create", resource_type="encounter", outcome="success",
                 actor_user_id=identity.user.id, actor_type="user", tenant_id=tenant_id, resource_id=encounter.id)
    db.commit()
    db.refresh(encounter)
    db.refresh(summary)
    return _response(encounter, patient)


def _patient(
    db: Session, patient_id: UUID, tenant_id: UUID, *, active_only: bool = False, lock: bool = False
) -> Patient:
    query = select(Patient).where(Patient.id == patient_id, Patient.tenant_id == tenant_id)
    if active_only:
        query = query.where(Patient.archived_at.is_(None))
    if lock:
        query = query.with_for_update()
    patient = db.scalar(query)
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    return patient


@router.get("/patients/{patient_id}/encounters", response_model=list[EncounterResponse])
def list_patient_encounters(
    patient_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    patient = _patient(db, patient_id, tenant_id)
    encounters = db.scalars(select(Encounter).where(
        Encounter.patient_id == patient.id, Encounter.tenant_id == tenant_id
    ).order_by(Encounter.created_at.desc())).all()
    return [_response(encounter, patient) for encounter in encounters]


@router.get("/encounters/drafts", response_model=list[EncounterResponse])
def list_drafts(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    rows = db.execute(
        select(Encounter, Patient)
        .join(
            DischargeSummary,
            (DischargeSummary.encounter_id == Encounter.id)
            & (DischargeSummary.tenant_id == tenant_id),
        )
        .join(Patient, (Patient.id == Encounter.patient_id) & (Patient.tenant_id == tenant_id))
        .options(joinedload(Encounter.summary))
        .where(
            Encounter.tenant_id == tenant_id,
            DischargeSummary.status.in_(("draft", "in_review")),
        )
        .order_by(Encounter.updated_at.desc())
    ).all()
    return [_response(encounter, patient) for encounter, patient in rows]


@router.get("/encounters/{encounter_id}", response_model=EncounterResponse)
def get_encounter(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)
    return _response(encounter, db.get(Patient, encounter.patient_id))


@router.post(
    "/encounters/{encounter_id}/ai-summary",
    response_model=PipelineResponse,
    status_code=status.HTTP_200_OK,
    tags=["encounters"],
)
def generate_ai_summary(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
    orchestrator: PipelineOrchestrator = Depends(get_pipeline_orchestrator),
) -> PipelineResponse:
    """Generate an AI draft discharge summary for an encounter.

    Runs the document extraction, clinical normalization, draft generation,
    and clinical validation pipeline. The generated summary always remains
    in ``draft`` status and requires clinician review before approval.

    This endpoint never auto-approves a summary and never modifies an
    already-approved summary.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)
    patient = db.scalar(
        select(Patient)
        .where(Patient.id == encounter.patient_id, Patient.tenant_id == tenant_id)
        .with_for_update()
    )
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    if patient.archived_at is not None:
        raise HTTPException(status_code=409, detail="Archived patients cannot start new AI processing")

    # Never allow pipeline processing to overwrite an approved summary.
    if encounter.summary and encounter.summary.status == "approved":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An approved summary cannot be regenerated",
        )

    # Record that AI summary processing has been initiated
    record_event(
        db,
        action="encounter.ai_summary.processing.initiated",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code="processing_initiated",
    )

    # Run the AI pipeline with job lifecycle management.
    # process_encounter_with_job creates/claims a processing job, runs the
    # pipeline, and updates the job status based on the result.
    try:
        result = orchestrator.process_encounter_with_job(
            db=db,
            tenant_id=tenant_id,
            encounter_id=encounter_id,
        )
    except Exception as exc:
        record_event(
            db,
            action="encounter.ai_summary.generate",
            resource_type="encounter",
            outcome="failure",
            actor_user_id=identity.user.id,
            actor_type="user",
            tenant_id=tenant_id,
            resource_id=encounter_id,
            reason_code="unexpected_error",
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="AI pipeline processing failed",
        ) from exc

    record_event(
        db,
        action="encounter.ai_summary.generate",
        resource_type="encounter",
        outcome="success" if result.status != "error" else "failure",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code=result.status,
    )
    db.commit()

    return map_pipeline_result(result)


@router.post(
    "/encounters/{encounter_id}/doctor-review",
    response_model=EncounterResponse,
    tags=["encounters"],
)
def initiate_doctor_review(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> EncounterResponse:
    """Initiate doctor review for an encounter's discharge summary.

    Sets the summary status to 'in_review' and creates a pending doctor
    review record. Only draft summaries can be sent to review.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)

    summary = encounter.summary
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )
    if summary.status not in ("draft", "in_review"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only draft summaries can be sent to doctor review",
        )

    # Find the latest draft version for this encounter
    latest_version = db.scalar(
        select(DraftVersion)
        .where(DraftVersion.encounter_id == encounter_id)
        .order_by(DraftVersion.version_number.desc())
        .limit(1)
    )
    if latest_version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No draft version found for this encounter",
        )

    # Create doctor review record
    review = DoctorReview(
        tenant_id=tenant_id,
        encounter_id=encounter_id,
        draft_version_id=latest_version.id,
        reviewer_user_id=identity.user.id,
        decision="requested_changes",  # Initial state: review requested
        comments=None,
    )
    db.add(review)

    # Update summary status to in_review
    summary.status = "in_review"
    summary.updated_by_user_id = identity.user.id

    record_event(
        db,
        action="encounter.doctor_review.initiated",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code="review_initiated",
    )
    db.commit()
    db.refresh(encounter)
    return _response(encounter, db.get(Patient, encounter.patient_id))


@router.patch(
    "/encounters/{encounter_id}/doctor-review",
    response_model=EncounterResponse,
    tags=["encounters"],
)
def decide_doctor_review(
    encounter_id: UUID,
    payload: DoctorReviewDecisionRequest,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> EncounterResponse:
    """Record a doctor's review decision for an encounter's discharge summary.

    Decision must be one of: 'approved', 'rejected', 'requested_changes'.
    Approved summaries cannot be regenerated or edited.
    """
    decision = payload.decision
    comments = payload.comments
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)

    summary = encounter.summary
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )
    if summary.status != "in_review":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Summary is not in review state",
        )

    if decision not in ("approved", "rejected", "requested_changes"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Decision must be 'approved', 'rejected', or 'requested_changes'",
        )

    # Find the latest doctor review for this encounter
    review = db.scalar(
        select(DoctorReview)
        .where(DoctorReview.encounter_id == encounter_id)
        .order_by(DoctorReview.reviewed_at.desc())
        .limit(1)
    )
    if review is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No doctor review found for this encounter",
        )

    # Update review decision
    review.decision = decision
    review.comments = comments

    # Update summary status based on decision
    if decision == "approved":
        summary.status = "approved"
    elif decision == "rejected":
        summary.status = "rejected"
    else:
        summary.status = "draft"
    summary.updated_by_user_id = identity.user.id

    record_event(
        db,
        action=f"encounter.doctor_review.{decision}",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code=decision,
        previous_status="in_review",
        new_status=summary.status,
    )
    db.commit()
    db.refresh(encounter)
    return _response(encounter, db.get(Patient, encounter.patient_id))


@router.get(
    "/encounters/{encounter_id}/draft",
    response_model=DraftDetailsResponse,
    tags=["encounters"],
)
def get_draft_details(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> DraftDetailsResponse:
    """Retrieve draft details for doctor review.

    Returns draft sections, validation issues, missing information and
    source references for the latest draft version of an encounter.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)

    summary = encounter.summary
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )

    # Find the latest draft version for this encounter
    latest_version = db.scalar(
        select(DraftVersion)
        .where(DraftVersion.encounter_id == encounter_id)
        .order_by(DraftVersion.version_number.desc())
        .limit(1)
    )
    if latest_version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No draft version found for this encounter",
        )

    # Find the latest validation result
    validation_result = db.scalar(
        select(ValidationResult)
        .where(ValidationResult.encounter_id == encounter_id)
        .order_by(ValidationResult.created_at.desc())
        .limit(1)
    )

    # Build sections from draft version content
    content = latest_version.content or {}
    sections = content.get("sections", {}) if isinstance(content, dict) else {}

    section_responses = {}
    for key, section_data in sections.items():
        if isinstance(section_data, dict):
            section_responses[key] = DraftSectionEditResponse(
                section_key=key,
                text=section_data.get("text", ""),
                source_references=list(section_data.get("source_references", [])),
                missing_information=list(section_data.get("missing_information", [])),
                conflicts=list(section_data.get("conflicts", [])),
            )

    validation_issues = []
    if validation_result is not None:
        for issue in validation_result.issues_detail:
            validation_issues.append({
                "severity": issue.severity,
                "field": issue.field,
                "description": issue.description,
                "source_references": list(issue.source_references),
                "section": issue.section,
            })

    return DraftDetailsResponse(
        encounter_id=encounter_id,
        summary_status=summary.status,
        version_number=latest_version.version_number,
        sections=section_responses,
        validation_issues=validation_issues,
        missing_information=list(content.get("missing_information", [])) if isinstance(content, dict) else [],
        conflicts=list(content.get("conflicts", [])) if isinstance(content, dict) else [],
        requires_clinician_review=True,
    )


@router.patch(
    "/encounters/{encounter_id}/draft/sections/{section_key}",
    response_model=DraftSectionEditResponse,
    tags=["encounters"],
)
def edit_draft_section(
    encounter_id: UUID,
    section_key: str,
    payload: DraftSectionEditRequest,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> DraftSectionEditResponse:
    """Edit a single draft section's text.

    Only drafts in 'draft' or 'in_review' status can be edited.
    Approved summaries are immutable.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)

    summary = encounter.summary
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )
    if summary.status not in ("draft", "in_review"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only draft or in_review summaries can be edited",
        )

    # Find the latest draft version
    latest_version = db.scalar(
        select(DraftVersion)
        .where(DraftVersion.encounter_id == encounter_id)
        .order_by(DraftVersion.version_number.desc())
        .limit(1)
    )
    if latest_version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No draft version found for this encounter",
        )

    # Update the section content
    content = latest_version.content or {}
    sections = content.get("sections", {}) if isinstance(content, dict) else {}

    if section_key not in sections:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Section '{section_key}' not found in draft",
        )

    # Update the section
    sections[section_key]["text"] = payload.text

    # Update the draft version content
    latest_version.content = content
    db.add(latest_version)

    record_event(
        db,
        action="encounter.doctor_review.draft.edited",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code="section_edited",
        previous_status=summary.status,
        new_status=summary.status,
    )
    db.commit()
    db.refresh(latest_version)

    updated_section = sections[section_key]
    return DraftSectionEditResponse(
        section_key=section_key,
        text=updated_section.get("text", ""),
        source_references=list(updated_section.get("source_references", [])),
        missing_information=list(updated_section.get("missing_information", [])),
        conflicts=list(updated_section.get("conflicts", [])),
    )


@router.post(
    "/encounters/{encounter_id}/pdf/generate",
    response_model=PDFGenerationResponse,
    tags=["encounters"],
)
def generate_pdf(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> PDFGenerationResponse:
    """Generate a PDF from an approved draft version.

    Only approved summaries can generate a PDF.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)

    summary = encounter.summary
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )
    if summary.status != "approved":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only approved summaries can generate a PDF",
        )

    # Find the latest draft version
    latest_version = db.scalar(
        select(DraftVersion)
        .where(DraftVersion.encounter_id == encounter_id)
        .order_by(DraftVersion.version_number.desc())
        .limit(1)
    )
    if latest_version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No draft version found for this encounter",
        )

    # Check if a completed PDF already exists
    existing_pdf = db.scalar(
        select(GeneratedPDF)
        .where(GeneratedPDF.encounter_id == encounter_id)
        .where(GeneratedPDF.status == "completed")
        .order_by(GeneratedPDF.created_at.desc())
        .limit(1)
    )
    if existing_pdf is not None:
        return PDFGenerationResponse(
            encounter_id=encounter_id,
            status="completed",
            generation_date=existing_pdf.generation_date,
            download_url=get_pdf_download_url(existing_pdf.storage_key),
        )

    # Create a new PDF record
    pdf_record = GeneratedPDF(
        tenant_id=tenant_id,
        encounter_id=encounter_id,
        draft_version_id=latest_version.id,
        status="pending",
    )
    db.add(pdf_record)
    db.flush()

    record_event(
        db,
        action="encounter.pdf.generated",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code="generation_initiated",
    )
    db.commit()

    try:
        generate_discharge_summary_pdf(
            db_session=db,
            encounter=encounter,
            draft_version=latest_version,
            generated_pdf=pdf_record,
        )
        db.commit()
        db.refresh(pdf_record)
    except Exception as exc:
        pdf_record.status = "failed"
        pdf_record.failure_reason = str(exc)
        db.commit()
        return PDFGenerationResponse(
            encounter_id=encounter_id,
            status="failed",
            failure_reason=str(exc),
        )

    return PDFGenerationResponse(
        encounter_id=encounter_id,
        status="completed",
        generation_date=pdf_record.generation_date,
        download_url=get_pdf_download_url(pdf_record.storage_key),
    )


@router.get(
    "/encounters/{encounter_id}/pdf/download",
    response_model=PDFDownloadResponse,
    tags=["encounters"],
)
def download_pdf(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
) -> PDFDownloadResponse:
    """Get a secure download URL for the approved PDF.

    Only approved summaries with a completed PDF can be downloaded.
    """
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)

    summary = encounter.summary
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No discharge summary found for this encounter",
        )
    if summary.status != "approved":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only approved summaries have a PDF available",
        )

    pdf_record = db.scalar(
        select(GeneratedPDF)
        .where(GeneratedPDF.encounter_id == encounter_id)
        .where(GeneratedPDF.status == "completed")
        .order_by(GeneratedPDF.created_at.desc())
        .limit(1)
    )
    if pdf_record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No completed PDF found for this encounter",
        )

    record_event(
        db,
        action="encounter.pdf.downloaded",
        resource_type="encounter",
        outcome="success",
        actor_user_id=identity.user.id,
        actor_type="user",
        tenant_id=tenant_id,
        resource_id=encounter_id,
        reason_code="pdf_downloaded",
    )
    db.commit()

    # Increment download count
    pdf_record.download_count = (pdf_record.download_count or 0) + 1
    db.commit()

    return PDFDownloadResponse(
        download_url=get_pdf_download_url(pdf_record.storage_key),
    )


@router.patch("/encounters/{encounter_id}", response_model=EncounterResponse)
def update_encounter(
    encounter_id: UUID,
    payload: EncounterUpdate,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    encounter = _get(db, encounter_id)
    patient = db.get(Patient, encounter.patient_id)
    summary = encounter.summary
    if summary and summary.status == "approved":
        raise HTTPException(status_code=409, detail="An approved summary cannot be edited")
    fields = payload.model_fields_set
    for field in ("admission_date", "discharge_date", "department", "ward", "bed_number",
                  "attending_doctor_id", "discharge_type", "discharge_condition", "status"):
        if field in fields:
            setattr(encounter, field, getattr(payload, field))
    existing_admission = encounter.admission_date
    existing_discharge = encounter.discharge_date
    if existing_admission and existing_discharge and existing_discharge < existing_admission:
        raise HTTPException(status_code=422, detail="Discharge date cannot be before admission date.")
    if summary:
        if "template_type" in fields: summary.template_type = payload.template_type
        if "clinical_notes" in fields: summary.clinical_notes = payload.clinical_notes
        summary.updated_by_user_id = identity.user.id
    record_event(db, action="encounter.update", resource_type="encounter", outcome="success",
                 actor_user_id=identity.user.id, actor_type="user", tenant_id=encounter.tenant_id, resource_id=encounter.id)
    db.commit()
    db.refresh(encounter)
    if summary: db.refresh(summary)
    return _response(encounter, patient)


@router.delete("/encounters/{encounter_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_encounter(
    encounter_id: UUID,
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    """Delete a draft encounter and its associated summary/uploads. Only drafts can be deleted."""
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    encounter = _get(db, encounter_id, tenant_id)
    summary = encounter.summary
    if summary and summary.status not in ("draft", "in_review"):
        raise HTTPException(status_code=409, detail="Only draft summaries can be deleted")
    # Delete associated uploads for this encounter in this tenant
    uploads = db.scalars(
        select(UploadObject).where(
            UploadObject.encounter_id == encounter_id
        )
    ).all()
    for upload in uploads:
        db.delete(upload)
    # Delete the summary (cascades via relationship)
    if summary:
        db.delete(summary)
    # Delete the encounter
    db.delete(encounter)
    record_event(db, action="encounter.delete", resource_type="encounter", outcome="success",
                 actor_user_id=identity.user.id, actor_type="user", tenant_id=encounter.tenant_id, resource_id=encounter_id)
    db.commit()


@router.delete("/encounters/drafts", status_code=status.HTTP_200_OK)
def delete_all_drafts(
    identity: AuthenticatedUser = Depends(get_authenticated_user),
    db: Session = Depends(get_tenant_db),
):
    """Delete all draft encounters for the current tenant. Returns count of deleted drafts."""
    tenant_id = db.info.get("tenant_id") or get_tenant_id_from_db(db, identity.user.id)
    # Find all draft encounters for this tenant
    draft_encounters = db.scalars(select(Encounter).join(DischargeSummary).where(
        DischargeSummary.status.in_(("draft", "in_review")),
        Encounter.tenant_id == tenant_id,
    )).all()
    deleted_count = 0
    for encounter in draft_encounters:
        # Delete associated uploads
        uploads = db.scalars(
            select(UploadObject).where(
                UploadObject.encounter_id == encounter.id
            )
        ).all()
        for upload in uploads:
            db.delete(upload)
        # Delete summary
        summary = encounter.summary
        if summary:
            db.delete(summary)
        # Delete encounter
        db.delete(encounter)
        deleted_count += 1
    if deleted_count > 0:
        record_event(db, action="encounter.delete_all_drafts", resource_type="encounter", outcome="success",
                     actor_user_id=identity.user.id, actor_type="user", tenant_id=encounter.tenant_id)
    db.commit()
    return {"deleted_count": deleted_count}
