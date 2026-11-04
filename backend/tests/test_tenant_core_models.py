import unittest
from uuid import uuid4

from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models import HospitalProfile, Tenant, TenantMembership, User


class TenantCoreModelTests(unittest.TestCase):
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

    def test_tenant_profile_and_membership_relationships(self) -> None:
        with Session(self.engine) as session:
            tenant = Tenant(name="Synthetic Hospital", status="active")
            user = User(email="doctor@example.invalid", auth_provider_id="provider|synthetic-1", status="active")
            tenant.hospital_profile = HospitalProfile(address="Synthetic address")
            tenant.memberships.append(TenantMembership(user=user, role="doctor", status="active"))
            session.add(tenant)
            session.commit()

            loaded = session.get(Tenant, tenant.id)
            self.assertEqual(loaded.hospital_profile.tenant_id, tenant.id)
            self.assertEqual(loaded.memberships[0].user.email, "doctor@example.invalid")

    def test_database_rejects_invalid_membership_role(self) -> None:
        with Session(self.engine) as session:
            tenant = Tenant(name="Synthetic Hospital")
            user = User(email="staff@example.invalid", auth_provider_id="provider|synthetic-2")
            session.add_all([tenant, user])
            session.flush()
            session.add(TenantMembership(tenant_id=tenant.id, user_id=user.id, role="platform_super_admin"))
            with self.assertRaises(IntegrityError):
                session.commit()

    def test_database_rejects_duplicate_membership(self) -> None:
        with Session(self.engine) as session:
            tenant = Tenant(name="Synthetic Hospital")
            user = User(email="staff@example.invalid", auth_provider_id="provider|synthetic-3")
            session.add_all([tenant, user])
            session.flush()
            session.add_all([
                TenantMembership(tenant_id=tenant.id, user_id=user.id, role="medical_staff"),
                TenantMembership(tenant_id=tenant.id, user_id=user.id, role="doctor"),
            ])
            with self.assertRaises(IntegrityError):
                session.commit()

    def test_email_uniqueness_is_case_insensitive(self) -> None:
        with Session(self.engine) as session:
            session.add_all([
                User(email="Doctor@example.invalid", auth_provider_id="provider|synthetic-4"),
                User(email="doctor@example.invalid", auth_provider_id="provider|synthetic-5"),
            ])
            with self.assertRaises(IntegrityError):
                session.commit()

    def test_ids_are_generated_as_uuids(self) -> None:
        with Session(self.engine) as session:
            tenant = Tenant(name="Synthetic Hospital")
            session.add(tenant)
            session.flush()
            self.assertIsInstance(tenant.id, type(uuid4()))


if __name__ == "__main__":
    unittest.main()
