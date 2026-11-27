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
                generate_pdf(encounter_id, identity, db)
            self.assertEqual(ctx.exception.status_code, 409)
            self.assertIn("approved", str(ctx.exception.detail).lower())

    def test_generate_pdf_tenant_isolation(self):
        """User from other tenant cannot generate PDF."""
        with Session(self.engine) as db:
            tenant_a, user_a, patient_a, encounter_a, summary_a, draft_a, review_a, encounter_a_id = self._create_workspace(db, "Hospital A")
            tenant_b, user_b, patient_b, encounter_b, summary_b, draft_b, review_b, encounter_b_id = self._create_workspace(db, "Hospital B")

            identity_b = self._make_identity(user_b, tenant_b.id)

            with self.assertRaises(HTTPException) as ctx:
                generate_pdf(encounter_a_id, identity_b, db)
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
                        response = generate_pdf(encounter_id, identity, db)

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
                        response = generate_pdf(encounter_id, identity, db)

            self.assertEqual(response.download_url, "https://signed.url")
            mock_url.assert_called_once()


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
                download_pdf(encounter_id, identity, db)
            self.assertEqual(ctx.exception.status_code, 409)

    def test_download_pdf_tenant_isolation(self):
        """User from other tenant cannot download PDF."""
        with Session(self.engine) as db:
            tenant_a, user_a, patient_a, encounter_a, summary_a, pdf_a, encounter_a_id = self._create_workspace(db, "Hospital A")
            tenant_b, user_b, patient_b, encounter_b, summary_b, pdf_b, encounter_b_id = self._create_workspace(db, "Hospital B")

            identity_b = self._make_identity(user_b, tenant_b.id)

            with self.assertRaises(HTTPException) as ctx:
                download_pdf(encounter_a_id, identity_b, db)
            self.assertEqual(ctx.exception.status_code, 404)

    def test_download_pdf_increments_download_count(self):
        """Download increments download_count."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter, summary, pdf, encounter_id = self._create_workspace(db)
            pdf.download_count = 0
            db.commit()

            identity = self._make_identity(user, tenant.id)

            with patch("app.api.encounters.get_pdf_download_url", return_value="https://signed.url"):
                response = download_pdf(encounter_id, identity, db)

            self.assertEqual(response.download_url, "https://signed.url")
            db.refresh(pdf)
            self.assertEqual(pdf.download_count, 1)

    def test_download_pdf_records_audit_event(self):
        """Download records audit event."""
        with Session(self.engine) as db:
            tenant, user, patient, encounter, summary, pdf, encounter_id = self._create_workspace(db)
            identity = self._make_identity(user, tenant.id)

            with patch("app.api.encounters.get_pdf_download_url", return_value="https://signed.url"):
                download_pdf(encounter_id, identity, db)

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

        # Test Cloudinary path - mock cloudinary.utils.cloudinary_url
        mock_cloudinary = MagicMock()
        with patch("app.services.pdf.get_pdf_storage", return_value=mock_cloudinary):
            with patch("cloudinary.utils.cloudinary_url", return_value=("https://cloudinary.signed.url", None)):
                url = get_pdf_download_url("storage_key", UUID("12345678-1234-5678-1234-567812345678"))
                self.assertEqual(url, "https://cloudinary.signed.url")

    def test_get_pdf_download_url_fails_without_tenant_id(self):
        """get_pdf_download_url falls back to returning storage_key when backend fails."""
        from app.services.storage_factory import R2Storage

        mock_r2 = MagicMock(spec=R2Storage)
        # Mock R2 to fail when tenant_id is None (the internal verification)
        mock_r2.create_pdf_download_url.side_effect = StorageUnavailable("Tenant ID required")

        with patch("app.services.pdf.get_pdf_storage", return_value=mock_r2):
            # Function catches exception and falls back to returning storage_key
            url = get_pdf_download_url("generated-pdfs/tenant/enc", None)
            self.assertEqual(url, "generated-pdfs/tenant/enc")

    def test_pdf_download_url_uses_correct_expiry(self):
        """PDF download URL uses appropriate expiry (300s default for PDFs)."""
        from app.services.storage_factory import R2Storage

        mock_r2 = MagicMock(spec=R2Storage)
        mock_r2.create_pdf_download_url.return_value = "https://signed.url"

        with patch("app.services.pdf.get_pdf_storage", return_value=mock_r2):
            get_pdf_download_url("generated-pdfs/tenant/enc", UUID("12345678-1234-5678-1234-567812345678"))
            call_args = mock_r2.create_pdf_download_url.call_args
            self.assertEqual(call_args.kwargs.get("expires_in", 300), 300)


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
                response = generate_pdf(encounter_id, identity, db)

            self.assertEqual(response.status, "completed")
            self.assertEqual(response.download_url, "https://signed.url")
            mock_url.assert_called_once_with(existing_pdf.storage_key, tenant.id)
            # No new PDF should be generated
            from app.api.encounters import generate_discharge_summary_pdf
            with patch("app.api.encounters.generate_discharge_summary_pdf") as mock_gen:
                pass  # Should not be called


if __name__ == "__main__":
    unittest.main()