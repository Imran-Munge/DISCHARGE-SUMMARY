import unittest
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from app.api.encounters import create_encounter, get_encounter, list_patient_encounters, update_encounter
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import AuthSession, DischargeSummary, Encounter, Patient, Tenant, TenantMembership, User
from app.schemas.encounters import EncounterCreate, EncounterUpdate


class EncounterWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite:///:memory:")

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record) -> None:
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)

    def tearDown(self) -> None:
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def workspace(self, db: Session, name: str = "Hospital"):
        tenant = Tenant(name=name, status="active")
        user = User(username=name.lower(), email=f"{name.lower()}@example.invalid", status="active", email_verified=True)
        db.add_all([tenant, user])
        db.flush()
        db.add(TenantMembership(tenant_id=tenant.id, user_id=user.id, role="doctor", status="active"))
        patient = Patient(
            tenant_id=tenant.id, owner_user_id=user.id, patient_code=f"PT-{uuid4().hex[:10].upper()}",
            name="Synthetic Patient", phone="+919876543210",
        )
        db.add(patient)
        db.commit()
        return tenant, user, patient, AuthenticatedUser(user, AuthSession(user_id=user.id, token_hash="x" * 64), False)

    def test_create_two_encounters_and_resume_updated_draft(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            payload = EncounterCreate(
                patient_id=patient.id, template_type="medicine",
                clinical_notes=None, department="Cardiology",
            )
            first = create_encounter(payload, identity, db)
            second = create_encounter(payload, identity, db)

            self.assertNotEqual(first.id, second.id)
            self.assertEqual(first.patient.id, patient.id)
            self.assertIsNotNone(first.summary)
            self.assertEqual(len(list_patient_encounters(patient.id, identity, db)), 2)

            update = update_encounter(
                first.id,
                EncounterUpdate(template_type="surgical", clinical_notes="Updated notes"),
                identity, db,
            )
            self.assertEqual(update.summary.template_type, "surgical")
            self.assertEqual(update.summary.clinical_notes, "Updated notes")
            reopened = get_encounter(first.id, identity, db)
            self.assertEqual(reopened.summary.clinical_notes, "Updated notes")

    def test_one_summary_per_encounter_and_tenant_isolation(self) -> None:
        with Session(self.engine) as db:
            tenant, user, patient, identity = self.workspace(db)
            encounter = Encounter(
                tenant_id=tenant.id, patient_id=patient.id, encounter_number="ENC-TEST-1",
                created_by_user_id=user.id,
            )
            summary = DischargeSummary(
                tenant_id=tenant.id, patient_id=patient.id, encounter_id=encounter.id,
                template_type="standard", created_by_user_id=user.id, updated_by_user_id=user.id,
            )
            encounter.summary = summary
            db.add(encounter)
            db.commit()

            self.assertEqual(db.scalar(select(DischargeSummary).where(DischargeSummary.encounter_id == encounter.id)).id, summary.id)
            outsider_tenant, outsider_user, outsider_patient, outsider_identity = self.workspace(db, "Other Hospital")
            with self.assertRaises(HTTPException) as caught:
                get_encounter(encounter.id, outsider_identity, db)
            self.assertEqual(caught.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
