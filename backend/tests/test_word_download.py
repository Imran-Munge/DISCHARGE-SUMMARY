"""Regression tests for Word download endpoint.

Covers the root cause: store_word must be imported and available
for download_word to generate and serve a .docx file.
"""

from __future__ import annotations

import io
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.encounters import download_word
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import (
    AuditEvent,
    DoctorReview,
    DraftVersion,
    DischargeSummary,
    Encounter,
    GenerationRun,
    Patient,
    Tenant,
    TenantMembership,
    User,
    ValidationResult,
)
from app.services.r2_storage import R2Storage
from app.services.storage_factory import store_word


class TestWordDownloadRegression(unittest.TestCase):
    """Tests that download_word works end-to-end including store_word."""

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

    def _create_workspace(self, db: Session, tenant_name="Hospital", status="finalized"):
        tenant = Tenant(name=tenant_name, status="active")
        user = User(
            id=uuid4(), username=tenant_name.lower().replace(" ", ""),
            email=f"{tenant_name.lower().replace(' ', '')}@example.invalid",
            status="active", email_verified=True,
        )
        db.add_all([tenant, user])
        db.flush()
        db.add(TenantMembership(tenant_id=tenant.id, user_id=user.id, role="doctor", status="active"))
        patient = Patient(
            id=uuid4(), tenant_id=tenant.id, owner_user_id=user.id,
            patient_code=f"PT-{uuid4().hex[:8].upper()}", name="Test Patient", phone="+919876543210",
        )
        db.add(patient)
        db.flush()
        encounter_id = uuid4()
        encounter = Encounter(
            id=encounter_id, tenant_id=tenant.id, patient_id=patient.id,
            encounter_number=f"ENC-{uuid4().hex[:8]}",
            admission_date=datetime(2026, 1, 1, 9, 30, tzinfo=timezone.utc),
            discharge_date=datetime(2026, 1, 8, 11, 45, tzinfo=timezone.utc),
            discharge_condition="Stale encounter condition",
            created_by_user_id=user.id,
        )
        db.add(encounter)
        db.flush()
        summary = DischargeSummary(
            tenant_id=tenant.id, patient_id=patient.id, encounter_id=encounter_id,
            status=status, created_by_user_id=user.id, updated_by_user_id=user.id,
        )
        db.add(summary)
        db.flush()
        gen_run = GenerationRun(
            tenant_id=tenant.id, encounter_id=encounter_id, status="success", provider="test-provider",
        )
        db.add(gen_run)
        db.flush()
        draft = DraftVersion(
            tenant_id=tenant.id, encounter_id=encounter_id, generation_id=gen_run.id,
            version_number=1, status=status,
            **({"finalized_by_user_id": user.id, "finalized_at": datetime.now(timezone.utc)} if status == "finalized" else {"approved_by_user_id": user.id, "approved_at": datetime.now(timezone.utc)}),
            content={
                "schema_version": "1.0", "status": "draft", "requires_clinician_review": True,
                "sections": {
                    "patient_and_encounter_details": {"text": "Gender: Female | Medical Record Number: MRN-TEST"},
                    "admission_details": {"text": "Admission Date: 01 Jan 2026"},
                    "final_diagnosis": {"text": "Diagnosis: Verified synthetic diagnosis (Code: N/A)"},
                    "clinical_history": {"text": "Synthetic history documented."},
                    "examination_findings": {"text": "Synthetic exam finding."},
                    "investigations": {"text": "Test panel: within range"},
                    "procedures_and_treatment": {"text": "Procedure: Synthetic procedure (Date: 01 Jan 2026)"},
                    "discharge_medications": {"text": "Medication: Test medicine | Dosage: 1 unit | Route: oral | Frequency: daily"},
                    "follow_up_instructions": {"text": "Follow-up: Clinic review (Due: 08 Jan 2026)"},
                    "advice_on_follow_up": {"text": "Stale legacy follow-up advice"},
                    "chief_complaints": {"text": "Persisted synthetic chief complaint"},
                    "condition_at_discharge": {"text": "Doctor-edited discharge condition"},
                },
                "global_warnings": [], "missing_information": [], "conflicts": [],
            },
        )
        db.add(draft)
        db.flush()
        review = DoctorReview(
            tenant_id=tenant.id, encounter_id=encounter_id, draft_version_id=draft.id,
            reviewer_user_id=user.id, decision="approved",
        )
        db.add(review)
        validation = ValidationResult(
            tenant_id=tenant.id, encounter_id=encounter_id, generation_run_id=gen_run.id,
            status="valid", can_proceed_to_review=True, summary="Validated", issues=[],
        )
        db.add(validation)
        if status == "finalized":
            finalization = AuditEvent(
                tenant_id=tenant.id, resource_type="encounter", resource_id=encounter_id,
                action="encounter.summary.finalized", outcome="success",
                reason_code="clinical_findings_acknowledged", actor_user_id=user.id, actor_type="user",
            )
            db.add(finalization)
        db.commit()
        return tenant, user, patient, encounter, summary, draft, review, encounter_id

    def _make_identity(self, user, tenant_id):
        return AuthenticatedUser(
            user=user, session=MagicMock(user_id=user.id, token_hash="x" * 64),
            is_platform_admin=False,
        )

    def test_download_word_returns_download_url(self):
        """download_word returns a presigned download URL when store_word is available."""
        with Session(self.engine) as db:
            tenant, user, _patient, encounter, _summary, draft, _review, encounter_id = self._create_workspace(db, "finalized")
            identity = self._make_identity(user, tenant.id)

            storage = R2Storage.__new__(R2Storage)
            storage.bucket = "mock-private-bucket"
            storage.client = MagicMock()
            storage.client.generate_presigned_url.return_value = "https://r2.invalid/signed-word"

            with patch.object(Encounter, "patient", property(lambda pdf_encounter: db.get(Patient, pdf_encounter.patient_id)), create=True), \
                 patch("app.api.encounters.generate_discharge_summary_docx", side_effect=lambda db_session, encounter, draft_version: b"PK\x03\x04 synthetic docx"), \
                 patch("app.api.encounters.store_word", return_value=f"generated-words/{tenant.id}/{encounter_id}/versions/{draft.id}"), \
                 patch("app.api.encounters.create_word_download_url", return_value="https://r2.invalid/signed-word"):
                result = download_word(encounter_id, identity, db, draft_version_id=draft.id)

            self.assertIsInstance(result.download_url, str)
            self.assertEqual(result.download_url, "https://r2.invalid/signed-word")

    def test_download_word_requires_approved_summary(self):
        """download_word fails if summary is not approved or finalized."""
        with Session(self.engine) as db:
            tenant, user, _patient, encounter, summary, draft, _review, encounter_id = self._create_workspace(db, "draft")
            summary.status = "draft"
            db.commit()
            identity = self._make_identity(user, tenant.id)

            with self.assertRaises(HTTPException) as ctx:
                download_word(encounter_id, identity, db, draft_version_id=draft.id)
            self.assertEqual(ctx.exception.status_code, 409)

    def test_download_word_tenant_isolation(self):
        """User from other tenant cannot download Word document."""
        with Session(self.engine) as db:
            tenant_a, user_a, _patient_a, encounter_a, _summary_a, draft_a, _review_a, encounter_a_id = self._create_workspace(db, "Hospital A")
            tenant_b, user_b, _patient_b, encounter_b, _summary_b, _draft_b, _review_b, encounter_b_id = self._create_workspace(db, "Hospital B")

            identity_b = self._make_identity(user_b, tenant_b.id)

            with self.assertRaises(HTTPException) as ctx:
                download_word(encounter_a_id, identity_b, db, draft_version_id=draft_a.id)
            self.assertEqual(ctx.exception.status_code, 404)

    def test_store_word_is_importable(self):
        """Regression: store_word must be importable from storage_factory."""
        self.assertIsNotNone(store_word)
        self.assertTrue(callable(store_word))

    def test_download_word_generates_valid_docx_bytes(self):
        """The DOCX generation produces a valid ZIP-based .docx file."""
        from app.services.pdf import generate_discharge_summary_docx

        with Session(self.engine) as db:
            tenant, user, _patient, encounter, _summary, draft, _review, encounter_id = self._create_workspace(db, "finalized")

            with patch.object(Encounter, "patient", property(lambda pdf_encounter: db.get(Patient, pdf_encounter.patient_id)), create=True):
                docx_bytes = generate_discharge_summary_docx(
                    db_session=db, encounter=encounter, draft_version=draft,
                )

        # A .docx file is a ZIP archive starting with PK\x03\x04
        self.assertTrue(docx_bytes.startswith(b"PK\x03\x04"), "DOCX should be a valid ZIP archive")

        # Verify it can be opened as a ZIP and contains document.xml
        import zipfile
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            names = zf.namelist()
            self.assertIn("word/document.xml", names)
            document_xml = zf.read("word/document.xml").decode("utf-8")
            self.assertIn("DISCHARGE SUMMARY", document_xml)
            self.assertIn("Test Patient", document_xml)
            for section_text in (
                "Persisted synthetic chief complaint",
                "Synthetic history documented",
                "Synthetic exam finding",
                "Doctor-edited discharge condition",
                "Verified synthetic diagnosis",
                "Test panel: within range",
                "Synthetic procedure",
                "Test medicine",
                "Clinic review",
            ):
                self.assertIn(section_text, document_xml)
            self.assertNotIn("Stale encounter condition", document_xml)
            self.assertNotIn("Stale legacy follow-up advice", document_xml)


if __name__ == "__main__":
    unittest.main()
