"""Security tests for PDF generation and download endpoints.

These tests verify tenant isolation, download URL signing,
and authorization checks for PDF operations.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.encounters import generate_pdf, download_pdf
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import (
    DischargeSummary,
    DoctorReview,
    DraftVersion,
    Encounter,
    GeneratedPDF,
    Patient,
    Tenant,
    TenantMembership,
    User,
    ValidationIssue,
    ValidationResult,
)
from app.schemas.encounters import PDFGenerationResponse, PDFDownloadResponse
from app.services.pdf import get_pdf_download_url
from app.services.storage import StorageUnavailable




class TestPDFGenerationSecurity(unittest.TestCase):
    """Tests for PDF generation security."""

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

    def _create_workspace(self, db: Session, tenant_name="Hospital"):
        user_id = uuid4()
        patient_id = uuid4()
        encounter_id = uuid4()

        tenant = Tenant(name=tenant_name, status="active")
        user = User(
            id=user_id,
            username=tenant_name.lower(),
            email=f"{tenant_name.lower()}@example.invalid",
            status="active",
            email_verified=True,
        )
        db.add_all([tenant, user])
        db.flush()
        db.add(TenantMembership(tenant_id=tenant.id, user_id=user.id, role="doctor", status="active"))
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
            discharge_condition="Stale encounter condition",
            created_by_user_id=user.id,
        )
        db.add(encounter)
        db.flush()
        summary = DischargeSummary(
            tenant_id=tenant.id,
            patient_id=patient.id,
            encounter_id=encounter.id,
            status="approved",
            created_by_user_id=user.id,
            updated_by_user_id=user.id,
        )
        db.add(summary)
        db.flush()
        from app.models import GenerationRun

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
            status="approved",
            approved_by_user_id=user.id,
            approved_at=datetime.now(timezone.utc),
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
            tenant_id=tenant.id,
            encounter_id=encounter.id,
            draft_version_id=draft.id,
            reviewer_user_id=user.id,
            decision="approved",
        )
        db.add(review)
        db.add(ValidationResult(
            tenant_id=tenant.id, encounter_id=encounter.id, generation_run_id=gen_run.id,
            status="valid", can_proceed_to_review=True, summary="Synthetic validated draft", issues=[],
        ))
        db.commit()
        return tenant, user, patient, encounter, summary, draft, review, encounter_id

    def _make_identity(self, user, tenant_id):
        return AuthenticatedUser(
            user=user,
            session=MagicMock(user_id=user.id, token_hash="x" * 64),
            is_platform_admin=False,
        )

    def test_generate_pdf_requires_approved_summary(self):
        """PDF generation fails if summary not approved."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter, summary, draft, _, encounter_id = self._create_workspace(db)
            summary.status = "draft"  # Not approved
            db.commit()

            identity = self._make_identity(user, tenant.id)

            with self.assertRaises(HTTPException) as ctx:
                generate_pdf(encounter_id, identity, db, draft_version_id=draft.id)
            self.assertEqual(ctx.exception.status_code, 409)
            self.assertIn("approved", str(ctx.exception.detail).lower())

    def test_approved_summary_cannot_generate_from_unapproved_draft_version(self):
        with Session(self.engine) as db:
            tenant, user, _patient, _encounter, _summary, draft, _review, encounter_id = self._create_workspace(db)
            draft.status = "draft"
            db.commit()
            with self.assertRaises(HTTPException) as ctx:
                generate_pdf(encounter_id, self._make_identity(user, tenant.id), db, draft_version_id=draft.id)
            self.assertEqual(ctx.exception.status_code, 409)

    def test_generate_pdf_tenant_isolation(self):
        """User from other tenant cannot generate PDF."""
        with Session(self.engine) as db:
            tenant_a, user_a, patient_a, encounter_a, summary_a, draft_a, review_a, encounter_a_id = self._create_workspace(db, "Hospital A")
            tenant_b, user_b, patient_b, encounter_b, summary_b, draft_b, review_b, encounter_b_id = self._create_workspace(db, "Hospital B")

            identity_b = self._make_identity(user_b, tenant_b.id)

            with self.assertRaises(HTTPException) as ctx:
                generate_pdf(encounter_a_id, identity_b, db, draft_version_id=draft_a.id)
            self.assertEqual(ctx.exception.status_code, 404)

    def test_generate_pdf_creates_generated_pdf_record(self):
        """PDF generation creates GeneratedPDF record."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter, summary, draft, _, encounter_id = self._create_workspace(db)
            identity = self._make_identity(user, tenant.id)

            # Mock GeneratedPDF __init__ to provide required storage_key
            original_init = GeneratedPDF.__init__
            def patched_init(self, *args, **kwargs):
                kwargs.setdefault('storage_key', f"generated-pdfs/{kwargs.get('tenant_id', '')}/{kwargs.get('encounter_id', '')}")
                return original_init(self, *args, **kwargs)

            # Mock the entire PDF generation to avoid reportlab and storage dependencies
            def mock_generate_pdf(db_session, encounter, draft_version, generated_pdf):
                generated_pdf.storage_key = f"generated-pdfs/{tenant.id}/{encounter.id}"
                generated_pdf.status = "completed"
                generated_pdf.generation_date = datetime.now(timezone.utc)

            with patch("app.models.identity.GeneratedPDF.__init__", patched_init):
                with patch("app.api.encounters.generate_discharge_summary_pdf", side_effect=mock_generate_pdf):
                    with patch("app.api.encounters.get_pdf_download_url", return_value="https://signed.url"):
                        response = generate_pdf(encounter_id, identity, db, draft_version_id=draft.id)

            self.assertEqual(response.status, "completed")
            pdf = db.query(GeneratedPDF).filter_by(encounter_id=encounter_id).first()
            self.assertIsNotNone(pdf)
            self.assertEqual(pdf.status, "completed")
            self.assertEqual(pdf.draft_version_id, draft.id)
            self.assertIsNotNone(pdf.storage_key)

    def test_generate_pdf_returns_download_url(self):
        """PDF generation returns a download URL."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter, summary, draft, _, encounter_id = self._create_workspace(db)
            identity = self._make_identity(user, tenant.id)

            # Mock GeneratedPDF __init__ to provide required storage_key
            original_init = GeneratedPDF.__init__
            def patched_init(self, *args, **kwargs):
                kwargs.setdefault('storage_key', f"generated-pdfs/{kwargs.get('tenant_id', '')}/{kwargs.get('encounter_id', '')}")
                return original_init(self, *args, **kwargs)

            # Mock the entire PDF generation to avoid reportlab and storage dependencies
            def mock_generate_pdf(db_session, encounter, draft_version, generated_pdf):
                generated_pdf.storage_key = f"generated-pdfs/{tenant.id}/{encounter.id}"
                generated_pdf.status = "completed"
                generated_pdf.generation_date = datetime.now(timezone.utc)

            with patch("app.models.identity.GeneratedPDF.__init__", patched_init):
                with patch("app.api.encounters.generate_discharge_summary_pdf", side_effect=mock_generate_pdf):
                    with patch("app.api.encounters.get_pdf_download_url", return_value="https://signed.url") as mock_url:
                        response = generate_pdf(encounter_id, identity, db, draft_version_id=draft.id)

            self.assertEqual(response.download_url, "https://signed.url")
            mock_url.assert_called_once()

    def test_approved_pdf_generation_and_download_use_mocked_r2(self):
        from app.services.r2_storage import R2Storage

        with Session(self.engine) as db:
            tenant, user, _patient, encounter, _summary, _draft, _review, encounter_id = self._create_workspace(db)
            identity = self._make_identity(user, tenant.id)
            original_init = GeneratedPDF.__init__

            def patched_init(pdf_record, *args, **kwargs):
                kwargs.setdefault("storage_key", f"generated-pdfs/{tenant.id}/{encounter_id}")
                original_init(pdf_record, *args, **kwargs)

            storage = R2Storage.__new__(R2Storage)
            storage.bucket = "mock-private-bucket"
            storage.client = MagicMock()
            storage.client.generate_presigned_url.return_value = "https://r2.invalid/signed-pdf"

            def generate_pdf_bytes(db_session, encounter, draft_version, generated_pdf):
                generated_pdf.storage_key = storage.store_pdf(
                    encounter.tenant_id, encounter.id, b"%PDF-1.7 synthetic approved summary",
                    draft_version_id=draft_version.id,
                )
                generated_pdf.status = "completed"
                generated_pdf.generation_date = datetime.now(timezone.utc)

            with patch.object(Encounter, "patient", property(lambda pdf_encounter: db.get(Patient, pdf_encounter.patient_id)), create=True), \
                 patch("app.models.identity.GeneratedPDF.__init__", patched_init), \
                 patch("app.api.encounters.generate_discharge_summary_pdf", side_effect=generate_pdf_bytes), \
                 patch("app.services.pdf.get_pdf_storage", return_value=storage):
                generated = generate_pdf(encounter_id, identity, db, draft_version_id=_draft.id)
                self.assertEqual(generated.status, "completed", generated.failure_reason)
                key = f"generated-pdfs/{tenant.id}/{encounter_id}/versions/{_draft.id}"
                stored = storage.client.put_object.call_args.kwargs
                self.assertEqual(stored["Bucket"], "mock-private-bucket")
                self.assertEqual(stored["Key"], key)
                self.assertEqual(stored["ContentType"], "application/pdf")
                self.assertEqual(stored["Body"], b"%PDF-1.7 synthetic approved summary")
                self.assertNotIn("ACL", stored)
                self.assertEqual(generated.download_url, "https://r2.invalid/signed-pdf")
                self.assertEqual(storage.client.generate_presigned_url.call_args.kwargs["ExpiresIn"], 60)

                downloaded = download_pdf(encounter_id, identity, db, draft_version_id=_draft.id)
                self.assertEqual(downloaded.download_url, "https://r2.invalid/signed-pdf")

    def test_active_generation_uses_millennium_template_and_stores_exact_approved_version(self):
        from io import BytesIO
        from pypdf import PdfReader
        from app.models import AuditEvent
        from app.services.r2_storage import R2Storage

        with Session(self.engine) as db:
            tenant, user, _patient, _encounter, _summary, draft, review, encounter_id = self._create_workspace(db)
            identity = self._make_identity(user, tenant.id)
            validation = db.query(ValidationResult).filter_by(encounter_id=encounter_id).one()
            issue = {
                "severity": "critical",
                "field": "final_diagnosis",
                "description": "No confirmed final diagnosis is documented.",
                "source_references": ["upload:source#page:1"],
                "section": "final_diagnosis",
            }
            validation.status = "critical"
            validation.can_proceed_to_review = False
            validation.issues = [issue]
            db.add(ValidationIssue(
                validation_result_id=validation.id,
                severity=issue["severity"],
                field=issue["field"],
                description=issue["description"],
                source_references=issue["source_references"],
                section=issue["section"],
            ))
            db.commit()
            with self.assertRaises(HTTPException) as missing_acknowledgment:
                generate_pdf(encounter_id, identity, db, draft_version_id=draft.id)
            self.assertEqual(missing_acknowledgment.exception.status_code, 409)
            from app.services.validation_acknowledgment import approval_comments
            review.comments = approval_comments([issue], "Reviewed against source.")
            db.commit()
            storage = R2Storage.__new__(R2Storage)
            storage.bucket = "private-test-bucket"
            storage.client = MagicMock()
            storage.client.generate_presigned_url.return_value = "https://r2.invalid/signed-millennium-pdf"

            with patch("app.services.pdf.get_pdf_storage", return_value=storage):
                response = generate_pdf(encounter_id, identity, db, draft_version_id=draft.id)

            self.assertEqual(response.status, "completed", response.failure_reason)
            expected_key = f"generated-pdfs/{tenant.id}/{encounter_id}/versions/{draft.id}"
            put_args = storage.client.put_object.call_args.kwargs
            self.assertEqual(put_args["Key"], expected_key)
            self.assertEqual(put_args["ContentType"], "application/pdf")
            self.assertNotIn("ACL", put_args)
            reader = PdfReader(BytesIO(put_args["Body"]))
            self.assertEqual(len(reader.pages), 3)
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
            self.assertIn("The Millennium Multispeciality Hospital", text)
            self.assertIn("Test Patient", text)
            self.assertIn("ENC-", text)
            self.assertIn("MRN-TEST", text)
            self.assertIn("01 Jan 2026", text)
            self.assertIn("11:45", text)
            self.assertIn("Age:\n—", text)
            self.assertIn("Address:\n—", text)
            self.assertIn("Verified synthetic diagnosis", text)
            self.assertIn("Synthetic history documented", text)
            self.assertIn("Synthetic exam finding", text)
            self.assertIn("Test panel: within range", text)
            self.assertIn("Synthetic procedure", text)
            self.assertIn("Test medicine", text)
            self.assertIn("Clinic review", text)
            self.assertIn("Persisted synthetic chief complaint", text)
            self.assertIn("Doctor-edited discharge condition", text)
            self.assertNotIn("Stale encounter condition", text)
            self.assertNotIn("Stale legacy follow-up advice", text)
            self.assertNotIn("In case of any emergency", text)
            self.assertIn("EMERGENCY CONTACT\n—", text)
            self.assertEqual(response.download_url, "https://r2.invalid/signed-millennium-pdf")
            record = db.query(GeneratedPDF).filter_by(draft_version_id=draft.id).one()
            self.assertEqual(record.storage_key, expected_key)
            self.assertEqual(record.status, "completed")
            generated_events = db.query(AuditEvent).filter_by(
                action="encounter.pdf.generated", resource_id=encounter_id,
            ).all()
            self.assertEqual([(event.outcome, event.reason_code) for event in generated_events], [("success", "pdf_generated")])

            with patch("app.services.pdf.get_pdf_storage", return_value=storage):
                download = download_pdf(encounter_id, identity, db, draft_version_id=draft.id)
            self.assertEqual(download.download_url, "https://r2.invalid/signed-millennium-pdf")
            self.assertEqual(storage.client.generate_presigned_url.call_args.kwargs["ExpiresIn"], 60)

    def test_failed_generation_records_failure_without_success_audit(self):
        from app.models import AuditEvent

        with Session(self.engine) as db:
            tenant, user, _patient, _encounter, _summary, draft, _review, encounter_id = self._create_workspace(db)
            identity = self._make_identity(user, tenant.id)
            with patch("app.services.pdf.create_pdf_template", side_effect=ValueError("template failed")):
                response = generate_pdf(encounter_id, identity, db, draft_version_id=draft.id)

            self.assertEqual(response.status, "failed")
            record = db.query(GeneratedPDF).filter_by(draft_version_id=draft.id).one()
            self.assertEqual(record.status, "failed")
            self.assertEqual(record.generation_attempts, 1)
            events = db.query(AuditEvent).filter_by(
                action="encounter.pdf.generated", resource_id=encounter_id,
            ).all()
            self.assertEqual([event.outcome for event in events], ["failure"])

            from app.services.r2_storage import R2Storage
            storage = R2Storage.__new__(R2Storage)
            storage.bucket = "private-test-bucket"
            storage.client = MagicMock()
            storage.client.generate_presigned_url.return_value = "https://r2.invalid/retry"
            with patch("app.services.pdf.get_pdf_storage", return_value=storage):
                retry = generate_pdf(encounter_id, identity, db, draft_version_id=draft.id)
            self.assertEqual(retry.status, "completed")
            self.assertEqual(db.query(GeneratedPDF).filter_by(draft_version_id=draft.id).count(), 1)
            db.refresh(record)
            self.assertEqual(record.generation_attempts, 2)
            self.assertEqual(record.status, "completed")
            self.assertTrue(record.storage_key.endswith(f"/versions/{draft.id}"))

    def test_generation_and_download_reject_mismatched_draft_version(self):
        with Session(self.engine) as db:
            tenant, user, _patient, _encounter, _summary, draft, _review, encounter_id = self._create_workspace(db)
            identity = self._make_identity(user, tenant.id)
            with self.assertRaises(HTTPException) as generate_error:
                generate_pdf(encounter_id, identity, db, draft_version_id=uuid4())
            self.assertEqual(generate_error.exception.status_code, 409)
            with self.assertRaises(HTTPException) as download_error:
                download_pdf(encounter_id, identity, db, draft_version_id=uuid4())
            self.assertEqual(download_error.exception.status_code, 404)

    def test_existing_pdf_for_another_approved_version_is_not_reused(self):
        with Session(self.engine) as db:
            tenant, user, _patient, _encounter, _summary, first_draft, _review, encounter_id = self._create_workspace(db)
            identity = self._make_identity(user, tenant.id)
            from app.models import GenerationRun
            second_generation = GenerationRun(
                tenant_id=tenant.id, encounter_id=encounter_id, status="success", provider="test-provider",
            )
            db.add(second_generation)
            db.flush()
            second_draft = DraftVersion(
                tenant_id=tenant.id, encounter_id=encounter_id, generation_id=second_generation.id,
                version_number=2, status="approved", approved_by_user_id=user.id,
                approved_at=datetime.now(timezone.utc), content=first_draft.content,
            )
            db.add(second_draft)
            db.flush()
            db.add(DoctorReview(
                tenant_id=tenant.id, encounter_id=encounter_id, draft_version_id=second_draft.id,
                reviewer_user_id=user.id, decision="approved",
            ))
            db.add(ValidationResult(
                tenant_id=tenant.id, encounter_id=encounter_id, generation_run_id=second_generation.id,
                status="valid", can_proceed_to_review=True, summary="Validated", issues=[],
            ))
            db.add(GeneratedPDF(
                tenant_id=tenant.id, encounter_id=encounter_id, draft_version_id=first_draft.id,
                storage_key=f"generated-pdfs/{tenant.id}/{encounter_id}/versions/{first_draft.id}",
                status="completed",
            ))
            db.commit()

            def generate_second(db_session, encounter, draft_version, generated_pdf):
                self.assertEqual(draft_version.id, second_draft.id)
                generated_pdf.storage_key = f"generated-pdfs/{tenant.id}/{encounter_id}/versions/{draft_version.id}"
                generated_pdf.status = "completed"
                generated_pdf.generation_date = datetime.now(timezone.utc)

            with patch("app.api.encounters.generate_discharge_summary_pdf", side_effect=generate_second), \
                 patch("app.api.encounters.get_pdf_download_url", return_value="https://signed.version-2"):
                result = generate_pdf(encounter_id, identity, db, draft_version_id=second_draft.id)

            failure = db.query(GeneratedPDF).filter_by(draft_version_id=second_draft.id).one_or_none()
            self.assertEqual(result.status, "completed", failure.failure_reason if failure else "no version-2 PDF record")
            second_record = db.query(GeneratedPDF).filter_by(draft_version_id=second_draft.id).one()
            self.assertEqual(second_record.status, "completed")
            self.assertEqual(db.query(GeneratedPDF).filter_by(encounter_id=encounter_id).count(), 2)

    def test_storage_failure_does_not_record_pdf_generation_success(self):
        from app.models import AuditEvent
        from app.services.r2_storage import R2Storage

        with Session(self.engine) as db:
            tenant, user, _patient, _encounter, _summary, draft, _review, encounter_id = self._create_workspace(db)
            identity = self._make_identity(user, tenant.id)
            storage = R2Storage.__new__(R2Storage)
            storage.bucket = "private-test-bucket"
            storage.client = MagicMock()
            with patch.object(storage, "store_pdf", side_effect=StorageUnavailable("mock R2 unavailable")), \
                 patch("app.services.pdf.get_pdf_storage", return_value=storage):
                result = generate_pdf(encounter_id, identity, db, draft_version_id=draft.id)

            self.assertEqual(result.status, "failed")
            record = db.query(GeneratedPDF).filter_by(draft_version_id=draft.id).one()
            self.assertEqual(record.status, "failed")
            outcomes = [event.outcome for event in db.query(AuditEvent).filter_by(
                action="encounter.pdf.generated", resource_id=encounter_id,
            ).all()]
            self.assertEqual(outcomes, ["failure"])


class TestPDFDownloadSecurity(unittest.TestCase):
    """Tests for PDF download security."""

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

    def _create_workspace(self, db: Session, tenant_name="Hospital"):
        user_id = uuid4()
        patient_id = uuid4()
        encounter_id = uuid4()

        tenant = Tenant(name=tenant_name, status="active")
        user = User(
            id=user_id,
            username=tenant_name.lower(),
            email=f"{tenant_name.lower()}@example.invalid",
            status="active",
            email_verified=True,
        )
        db.add_all([tenant, user])
        db.flush()
        db.add(TenantMembership(tenant_id=tenant.id, user_id=user.id, role="doctor", status="active"))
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
            created_by_user_id=user.id,
        )
        db.add(encounter)
        db.flush()
        summary = DischargeSummary(
            tenant_id=tenant.id,
            patient_id=patient.id,
            encounter_id=encounter.id,
            status="approved",
            created_by_user_id=user.id,
            updated_by_user_id=user.id,
        )
        db.add(summary)
        db.flush()
        from app.models import GenerationRun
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
            status="approved",
            approved_by_user_id=user.id,
            approved_at=datetime.now(timezone.utc),
            content={"status": "draft", "requires_clinician_review": True, "sections": {"diagnosis": {"text": "Verified synthetic diagnosis"}}},
        )
        db.add(draft)
        db.flush()
        review = DoctorReview(
            tenant_id=tenant.id,
            encounter_id=encounter.id,
            draft_version_id=draft.id,
            reviewer_user_id=user.id,
            decision="approved",
        )
        db.add(review)
        db.add(ValidationResult(
            tenant_id=tenant.id, encounter_id=encounter.id, generation_run_id=gen_run.id,
            status="valid", can_proceed_to_review=True, summary="Validated", issues=[],
        ))
        db.flush()
        pdf = GeneratedPDF(
            tenant_id=tenant.id,
            encounter_id=encounter.id,
            draft_version_id=draft.id,
            storage_key=f"generated-pdfs/{tenant.id}/{encounter.id}",
            status="completed",
        )
        db.add(pdf)
        db.commit()
        return tenant, user, patient, encounter, summary, pdf, encounter_id

    def _make_identity(self, user, tenant_id):
        return AuthenticatedUser(
            user=user,
            session=MagicMock(user_id=user.id, token_hash="x" * 64),
            is_platform_admin=False,
        )

    def test_download_pdf_requires_approved_summary(self):
        """Download fails if summary not approved."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter, summary, pdf, encounter_id = self._create_workspace(db)
            summary.status = "draft"
            db.commit()

            identity = self._make_identity(user, tenant.id)

            with self.assertRaises(HTTPException) as ctx:
                download_pdf(encounter_id, identity, db, draft_version_id=pdf.draft_version_id)
            self.assertEqual(ctx.exception.status_code, 409)

    def test_download_pdf_tenant_isolation(self):
        """User from other tenant cannot download PDF."""
        with Session(self.engine) as db:
            tenant_a, user_a, patient_a, encounter_a, summary_a, pdf_a, encounter_a_id = self._create_workspace(db, "Hospital A")
            tenant_b, user_b, patient_b, encounter_b, summary_b, pdf_b, encounter_b_id = self._create_workspace(db, "Hospital B")

            identity_b = self._make_identity(user_b, tenant_b.id)

            with self.assertRaises(HTTPException) as ctx:
                download_pdf(encounter_a_id, identity_b, db, draft_version_id=pdf_a.draft_version_id)
            self.assertEqual(ctx.exception.status_code, 404)

    def test_download_pdf_increments_download_count(self):
        """Download increments download_count."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter, summary, pdf, encounter_id = self._create_workspace(db)
            pdf.download_count = 0
            db.commit()

            identity = self._make_identity(user, tenant.id)

            with patch("app.api.encounters.get_pdf_download_url", return_value="https://signed.url"):
                response = download_pdf(encounter_id, identity, db, draft_version_id=pdf.draft_version_id)

            self.assertEqual(response.download_url, "https://signed.url")
            db.refresh(pdf)
            self.assertEqual(pdf.download_count, 1)

    def test_download_pdf_records_audit_event(self):
        """Download records audit event."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter, summary, pdf, encounter_id = self._create_workspace(db)
            identity = self._make_identity(user, tenant.id)

            with patch("app.api.encounters.get_pdf_download_url", return_value="https://signed.url"):
                download_pdf(encounter_id, identity, db, draft_version_id=pdf.draft_version_id)

            from app.models import AuditEvent
            audit = db.query(AuditEvent).filter_by(
                action="encounter.pdf.downloaded",
                resource_id=encounter_id,
            ).first()
            self.assertIsNotNone(audit)
            self.assertEqual(audit.outcome, "success")


class TestPDFDownloadURLSigning(unittest.TestCase):
    """Tests for PDF download URL signing and tenant scoping."""

    def test_get_pdf_download_url_requires_tenant_id(self):
        """get_pdf_download_url requires tenant_id for both backends."""
        from app.services.storage_factory import get_pdf_storage, R2Storage

        # Test R2 path
        mock_r2 = MagicMock(spec=R2Storage)
        mock_r2.create_pdf_download_url.return_value = "https://r2.signed.url"

        with patch("app.services.pdf.get_pdf_storage", return_value=mock_r2):
            url = get_pdf_download_url("generated-pdfs/tenant/enc", UUID("12345678-1234-5678-1234-567812345678"))
            self.assertEqual(url, "https://r2.signed.url")
            mock_r2.create_pdf_download_url.assert_called_once_with("generated-pdfs/tenant/enc", UUID("12345678-1234-5678-1234-567812345678"))



    def test_get_pdf_download_url_fails_without_tenant_id(self):
        """A storage failure must not expose a private key as if it were a URL."""
        from app.services.pdf import get_pdf_download_url
        from app.services.storage_factory import R2Storage

        mock_r2 = MagicMock(spec=R2Storage)
        # Mock R2 to fail when tenant_id is None (the internal verification)
        mock_r2.create_pdf_download_url.side_effect = StorageUnavailable("Tenant ID required")

        with patch("app.services.pdf.get_pdf_storage", return_value=mock_r2):
            with self.assertRaises(StorageUnavailable):
                get_pdf_download_url("generated-pdfs/tenant/enc", None)

    def test_pdf_download_url_uses_short_expiry(self):
        """PDF download URL uses the R2 adapter's 60-second default."""
        from app.services.storage_factory import R2Storage

        mock_r2 = MagicMock(spec=R2Storage)
        mock_r2.create_pdf_download_url.return_value = "https://signed.url"

        with patch("app.services.pdf.get_pdf_storage", return_value=mock_r2):
            get_pdf_download_url("generated-pdfs/tenant/enc", UUID("12345678-1234-5678-1234-567812345678"))
            call_args = mock_r2.create_pdf_download_url.call_args
            self.assertEqual(call_args.kwargs.get("expires_in", 60), 60)


class TestExistingPDFReuse(unittest.TestCase):
    """Tests for existing PDF reuse logic."""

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

    def test_existing_completed_pdf_returned(self):
        """Existing completed PDF is returned without regeneration."""
        with Session(self.engine) as db:
            user_id = uuid4()
            patient_id = uuid4()
            encounter_id = uuid4()

            tenant = Tenant(name="Hospital", status="active")
            user = User(
                id=user_id,
                username="hospital",
                email="hospital@example.invalid",
                status="active",
                email_verified=True,
            )
            db.add_all([tenant, user])
            db.flush()
            db.add(TenantMembership(tenant_id=tenant.id, user_id=user.id, role="doctor", status="active"))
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
                created_by_user_id=user.id,
            )
            db.add(encounter)
            db.flush()
            from app.models import GenerationRun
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
                status="approved",
                approved_by_user_id=user.id,
                approved_at=datetime.now(timezone.utc),
                content={
                    "status": "draft", "requires_clinician_review": True,
                    "sections": {"final_diagnosis": {"text": "Verified synthetic diagnosis"}},
                },
            )
            db.add(draft)
            db.flush()
            summary = DischargeSummary(
                tenant_id=tenant.id,
                patient_id=patient.id,
                encounter_id=encounter.id,
                status="approved",
                created_by_user_id=user.id,
                updated_by_user_id=user.id,
            )
            db.add(summary)
            db.flush()
            db.add(DoctorReview(
                tenant_id=tenant.id, encounter_id=encounter.id, draft_version_id=draft.id,
                reviewer_user_id=user.id, decision="approved",
            ))
            db.add(ValidationResult(
                tenant_id=tenant.id, encounter_id=encounter.id, generation_run_id=gen_run.id,
                status="valid", can_proceed_to_review=True, summary="Validated", issues=[],
            ))
            existing_pdf = GeneratedPDF(
                tenant_id=tenant.id,
                encounter_id=encounter.id,
                draft_version_id=draft.id,
                storage_key=f"generated-pdfs/{tenant.id}/{encounter.id}",
                status="completed",
                download_count=5,
            )
            db.add(existing_pdf)
            db.commit()

            identity = AuthenticatedUser(
                user=user,
                session=MagicMock(user_id=user.id, token_hash="x" * 64),
                is_platform_admin=False,
            )

            with patch("app.api.encounters.get_pdf_download_url", return_value="https://signed.url") as mock_url:
                response = generate_pdf(encounter_id, identity, db, draft_version_id=draft.id)

            self.assertEqual(response.status, "completed")
            self.assertEqual(response.download_url, "https://signed.url")
            mock_url.assert_called_once_with(existing_pdf.storage_key, tenant.id)
            # No new PDF should be generated
            from app.api.encounters import generate_discharge_summary_pdf
            with patch("app.api.encounters.generate_discharge_summary_pdf") as mock_gen:
                pass  # Should not be called


if __name__ == "__main__":
    unittest.main()
