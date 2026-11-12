import unittest
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.api.patients import get_patient, list_patients
from app.core.authz import AuthenticatedUser
from app.db.base import Base
from app.models import AuthSession, HospitalProfile, Patient, Tenant, TenantMembership, User


class SharedHospitalPatientTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)

    def tearDown(self):
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def add_member(self, db, tenant, username):
        user = User(username=username, email=f"{username}@example.invalid", status="active", email_verified=True)
        db.add(user)
        db.flush()
        db.add(TenantMembership(tenant_id=tenant.id, user_id=user.id, role="doctor", status="active"))
        db.flush()
        return user

    def identity(self, user):
        return AuthenticatedUser(user, AuthSession(user_id=user.id, token_hash="x" * 64), False)

    def test_team_members_can_read_patients_created_by_other_team_members(self):
        with Session(self.engine) as db:
            tenant = Tenant(name="Shared Hospital", status="active")
            tenant.hospital_profile = HospitalProfile()
            db.add(tenant)
            db.flush()
            creator = self.add_member(db, tenant, "doctor.one")
            colleague = self.add_member(db, tenant, "doctor.two")
            patient = Patient(
                tenant_id=tenant.id,
                owner_user_id=creator.id,
                patient_code=f"PT-{uuid4().hex[:10].upper()}",
                name="Synthetic Patient",
                phone="+919876543210",
            )
            db.add(patient)
            db.commit()

            # Set tenant context for application-level filtering (mirrors WorkspaceHeader dependency)
            db.info["tenant_id"] = tenant.id

            self.assertEqual([item.id for item in list_patients(self.identity(colleague), db)], [patient.id])
            self.assertEqual(get_patient(patient.id, self.identity(colleague), db).id, patient.id)

    def test_members_of_another_hospital_cannot_read_patient(self):
        with Session(self.engine) as db:
            first = Tenant(name="Hospital One", status="active")
            second = Tenant(name="Hospital Two", status="active")
            db.add_all([first, second])
            db.flush()
            creator = self.add_member(db, first, "doctor.one")
            outsider = self.add_member(db, second, "doctor.two")
            patient = Patient(
                tenant_id=first.id,
                owner_user_id=creator.id,
                patient_code=f"PT-{uuid4().hex[:10].upper()}",
                name="Synthetic Patient",
                phone="+919876543210",
            )
            db.add(patient)
            db.commit()

            # Outsider is in Hospital Two, trying to access Hospital One's patient
            db.info["tenant_id"] = second.id
            self.assertEqual(list_patients(self.identity(outsider), db), [])
            with self.assertRaises(HTTPException) as caught:
                get_patient(patient.id, self.identity(outsider), db)
            self.assertEqual(caught.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
