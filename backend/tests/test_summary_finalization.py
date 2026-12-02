"""Tests for the discharge-summary finalization workflow.

These tests verify that an appropriately authorized hospital user can finalize a
draft and trigger PDF generation without a separate doctor account, that no false
doctor approval is recorded, that tenant isolation and clinical acknowledgment
rules are enforced, and that PDF generation from a finalized draft works.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.encounters import finalize_summary, generate_pdf
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import (
    AuditEvent,
    DischargeSummary,
    DoctorReview,
    DraftVersion,
    Encounter,
    GeneratedPDF,
    GenerationRun,
    Patient,
    Tenant,
    TenantMembership,
    User,
    ValidationIssue,
    ValidationResult,
)
from app.schemas.encounters import FinalizeRequest
from app.services.pdf import get_pdf_download_url
from app.services.storage import StorageUnavailable


def make_workspace(db: Session, tenant_name="Hospital", role="doctor"):
    """Build a tenant + user + encounter + draft in the given open session."""
    tenant = Tenant(name=tenant_name, status="active")
    user = User(
        id=uuid4(),
        username=tenant_name.lower(),
        email=f"{tenant_name.lower()}@example.invalid",
        status="active",
        email_verified=True,
    )
    patient_id = uuid4()
    encounter_id = uuid4()
    db.add_all([tenant, user])
    db.flush()
    db.add(TenantMembership(tenant_id=tenant.id, user_id=user.id, role=role, status="active"))
    patient = Patient(
        id=patient_id,
        tenant_id=tenant.id,
        owner_user_id=user.id,
        patient_code=f"PT-{uuid4().hex[:10].upper()}",
        name="Test Patient",
        phone="+919876543210",
    )
    db.add(patient)
    db.flush()
    encounter = Encounter(
        id=encounter_id,
        tenant_id=tenant.id,
        patient_id=patient.id,
        encounter_number=f"ENC-{uuid4().hex[:8]}",
        admission_date=datetime(2026, 1, 1, 9, 30, tzinfo=timezone.utc),
        discharge_date=datetime(2026, 1, 8, 11, 45, tzinfo=timezone.utc),
        created_by_user_id=user.id,
    )
    db.add(encounter)
    db.flush()
    summary = DischargeSummary(
        tenant_id=tenant.id,
        patient_id=patient.id,
        encounter_id=encounter.id,
        status="draft",
        created_by_user_id=user.id,
        updated_by_user_id=user.id,
    )
    db.add(summary)
    db.flush()
    gen_run = GenerationRun(
        tenant_id=tenant.id,
        encounter_id=encounter.id,
        status="success",
        provider="test-provider",
    )
    db.add(gen_run)
    db.flush()
    draft = DraftVersion(
        tenant_id=tenant.id,
        encounter_id=encounter.id,
        generation_id=gen_run.id,
        version_number=1,
        status="draft",
        content={
            "schema_version": "1.0", "status": "draft", "requires_clinician_review": True,
            "sections": {
                "final_diagnosis": {"text": "Diagnosis: Verified synthetic diagnosis (Code: N/A)"},
            },
            "global_warnings": [], "missing_information": [], "conflicts": [],
        },
    )
    db.add(draft)
    db.flush()
    db.add(ValidationResult(
        tenant_id=tenant.id, encounter_id=encounter.id, generation_run_id=gen_run.id,
        status="valid", can_proceed_to_review=True, summary="Synthetic validated draft", issues=[],
    ))
    db.commit()
    identity = AuthenticatedUser(
        user=user,
        session=MagicMock(user_id=user.id, token_hash="x" * 64),
        is_platform_admin=False,
    )
    return tenant, user, patient, encounter, summary, draft, identity, encounter_id


def finalize_request(draft: DraftVersion, acknowledge: bool = False) -> FinalizeRequest:
    return FinalizeRequest(
        draft_version_id=draft.id,
        expected_content_revision=draft.content_revision,
        acknowledge_unresolved_findings=acknowledge,
    )


class TestFinalizeAuthorization(unittest.TestCase):
    """Authorization policy for finalization."""

    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        event.listen(self.engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
        Base.metadata.create_all(self.engine)

    def tearDown(self):
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_doctor_can_finalize(self):
        with Session(self.engine) as db:
            (_t, _u, _p, encounter, _s, draft, identity, eid) = make_workspace(db, "Hospital", "doctor")
            response = finalize_summary(eid, finalize_request(draft), identity, db)
            self.assertEqual(response.summary.status, "finalized")
            self.assertEqual(response.draft_version_id, draft.id)
            draft = db.get(DraftVersion, draft.id)
            self.assertEqual(draft.status, "finalized")
            self.assertEqual(draft.finalized_by_user_id, _u.id)
            self.assertIsNotNone(draft.finalized_at)
            # No doctor approval record is created.
            review = db.scalar(select(DoctorReview).where(DoctorReview.encounter_id == eid))
            self.assertIsNone(review)

    def test_medical_staff_can_finalize(self):
        with Session(self.engine) as db:
            (_t, _u, _p, encounter, _s, draft, identity, eid) = make_workspace(db, "Hospital", "medical_staff")
            response = finalize_summary(eid, finalize_request(draft), identity, db)
            self.assertEqual(response.summary.status, "finalized")

    def test_hospital_admin_can_finalize(self):
        with Session(self.engine) as db:
            (_t, _u, _p, encounter, _s, draft, identity, eid) = make_workspace(db, "Hospital", "hospital_admin")
            response = finalize_summary(eid, finalize_request(draft), identity, db)
            self.assertEqual(response.summary.status, "finalized")

    def test_finalize_requires_explicit_acknowledgment_for_blocking_findings(self):
        with Session(self.engine) as db:
            (_t, _u, _p, encounter, _s, _d, identity, eid) = make_workspace(db, "Hospital", "doctor")
            validation = db.scalar(select(ValidationResult).where(
                ValidationResult.encounter_id == eid,
            ))
            validation.status = "critical"
            validation.can_proceed_to_review = False
            validation.issues = [{
                "severity": "critical",
                "field": "final_diagnosis",
                "description": "No confirmed final diagnosis is documented.",
                "source_references": ["upload:source#page:1"],
                "section": "final_diagnosis",
            }]
            db.add(ValidationIssue(
                validation_result_id=validation.id,
                severity="critical",
                field="final_diagnosis",
                description="No confirmed final diagnosis is documented.",
                source_references=["upload:source#page:1"],
                section="final_diagnosis",
            ))
            db.commit()
            # Without explicit acknowledgment, finalization is rejected.
            with self.assertRaises(HTTPException) as ctx:
                finalize_summary(eid, finalize_request(_d), identity, db)
            self.assertEqual(ctx.exception.status_code, 409)
            self.assertIn("acknowledge", str(ctx.exception.detail).lower())
            # Summary remains a draft (not finalized, not doctor-approved).
            self.assertEqual(db.get(DischargeSummary, _s.id).status, "draft")
            # With explicit acknowledgment, finalization succeeds.
            response = finalize_summary(
                eid, finalize_request(_d, acknowledge=True), identity, db,
            )
            self.assertEqual(response.summary.status, "finalized")
            # No false doctor approval is recorded.
            review = db.scalar(select(DoctorReview).where(DoctorReview.encounter_id == eid))
            self.assertIsNone(review)

    def test_finalize_is_idempotent(self):
        with Session(self.engine) as db:
            (_t, _u, _p, encounter, _s, _d, identity, eid) = make_workspace(db, "Hospital", "doctor")
            first = finalize_summary(eid, finalize_request(_d), identity, db)
            second = finalize_summary(eid, finalize_request(_d), identity, db)
            self.assertEqual(first.summary.status, "finalized")
            self.assertEqual(second.summary.status, "finalized")
            events = db.query(AuditEvent).filter_by(
                action="encounter.summary.finalized", resource_id=eid,
            ).all()
            self.assertEqual(len(events), 1)

    def test_finalize_rejects_stale_reviewed_revision(self):
        with Session(self.engine) as db:
            (_t, _u, _p, _encounter, summary, draft, identity, eid) = make_workspace(
                db, "Hospital", "doctor"
            )
            stale_request = finalize_request(draft)
            draft.content_revision += 1
            db.commit()
            with self.assertRaises(HTTPException) as ctx:
                finalize_summary(eid, stale_request, identity, db)
            self.assertEqual(ctx.exception.status_code, 409)
            self.assertEqual(db.get(DischargeSummary, summary.id).status, "draft")

    def test_cross_tenant_user_cannot_finalize(self):
        with Session(self.engine) as db:
            (_ta, _ua, _pa, encounter_a, _sa, draft_a, _ia, eid_a) = make_workspace(db, "Hospital A", "doctor")
            (_tb, _ub, _pb, encounter_b, _sb, _db_, identity_b, _eid_b) = make_workspace(db, "Hospital B", "doctor")
            with self.assertRaises(HTTPException) as ctx:
                finalize_summary(eid_a, finalize_request(draft_a), identity_b, db)
            self.assertEqual(ctx.exception.status_code, 404)


class TestFinalizeToPDF(unittest.TestCase):
    """PDF generation from a finalized draft."""

    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        event.listen(self.engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
        Base.metadata.create_all(self.engine)

    def tearDown(self):
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_generate_pdf_from_finalized_draft(self):
        with Session(self.engine) as db:
            (_t, _u, _p, encounter, _s, _d, identity, eid) = make_workspace(db, "Hospital", "medical_staff")
            finalize_summary(
                eid,
                finalize_request(_d, acknowledge=True),
                identity,
                db,
            )
            # Mock PDF rendering and signed URL.
            def mock_generate_pdf(*, db_session, encounter, draft_version, generated_pdf):
                generated_pdf.storage_key = f"generated-pdfs/{_t.id}/{eid}/versions/{draft_version.id}"
                generated_pdf.status = "completed"
                generated_pdf.generation_date = datetime.now(timezone.utc)

            with patch("app.api.encounters.generate_discharge_summary_pdf", side_effect=mock_generate_pdf), \
                 patch("app.api.encounters.get_pdf_download_url", return_value="https://signed.url"):
                response = generate_pdf(eid, identity, db, draft_version_id=_d.id)

            self.assertEqual(response.status, "completed", response.failure_reason)
            self.assertEqual(response.download_url, "https://signed.url")
            pdf = db.query(GeneratedPDF).filter_by(encounter_id=eid).first()
            self.assertIsNotNone(pdf)
            self.assertEqual(pdf.status, "completed")
            # Download uses the authorized endpoint (short-lived signed URL, no public R2).
            from app.api.encounters import download_pdf
            with patch("app.api.encounters.get_pdf_download_url", return_value="https://signed.url"):
                downloaded = download_pdf(eid, identity, db, draft_version_id=_d.id)
            self.assertEqual(downloaded.download_url, "https://signed.url")
            self.assertEqual(downloaded.draft_version_id, _d.id)
            self.assertEqual(downloaded.encounter_id, eid)
            self.assertNotIn("r2.cloudflarestorage.com", downloaded.download_url)

    def test_generate_pdf_rejects_unfinalized_draft(self):
        with Session(self.engine) as db:
            (_t, _u, _p, encounter, _s, _d, identity, eid) = make_workspace(db, "Hospital", "doctor")
            # Draft is still "draft", never finalized.
            with self.assertRaises(HTTPException) as ctx:
                generate_pdf(eid, identity, db, draft_version_id=_d.id)
            self.assertEqual(ctx.exception.status_code, 409)
