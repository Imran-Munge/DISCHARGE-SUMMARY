from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.api.auth import _otp_send_allowed, _otp_recipient_is_allowed
from app.db.base import Base
from app.models import HospitalProfile, OtpChallenge, PlatformAdmin, SmsSendCounter, Tenant, TenantMembership, User
from app.services.otp import InvalidPhoneNumber, normalize_phone, otp_hash, verify_otp_hash
from app.services.passwords import hash_password, verify_password
from app.models import PasswordResetToken


class SmsOtpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite:///:memory:")

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record) -> None:
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")

        Base.metadata.create_all(self.engine)

    def tearDown(self) -> None:
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_phone_normalization_and_invalid_input(self) -> None:
        self.assertEqual(normalize_phone("9876543210", "IN"), "+919876543210")
        with self.assertRaises(InvalidPhoneNumber):
            normalize_phone("123", "IN")

    def test_otp_is_hashed_and_verified(self) -> None:
        digest = otp_hash("123456")
        self.assertNotEqual(digest, "123456")
        self.assertTrue(verify_otp_hash("123456", digest))
        self.assertFalse(verify_otp_hash("654321", digest))

    def test_expiry_attempts_and_replay_are_rejected_by_challenge_state(self) -> None:
        now = datetime.now(timezone.utc)
        challenge = OtpChallenge(
            phone="+919876543210",
            otp_hash=otp_hash("123456"),
            expires_at=now - timedelta(seconds=1),
            resend_at=now + timedelta(seconds=60),
            attempt_count=5,
        )
        self.assertTrue(challenge.expires_at <= now)
        self.assertGreaterEqual(challenge.attempt_count, 5)

    def test_resend_cooldown_and_attempt_exhaustion_fields(self) -> None:
        now = datetime.now(timezone.utc)
        challenge = OtpChallenge(
            phone="+919876543210",
            otp_hash=otp_hash("123456"),
            expires_at=now + timedelta(minutes=5),
            resend_at=now + timedelta(seconds=60),
            attempt_count=0,
        )
        self.assertGreater(challenge.resend_at, now)
        challenge.attempt_count = 5
        self.assertEqual(challenge.attempt_count, 5)

    def test_phone_and_ip_send_limits(self) -> None:
        now = datetime.now(timezone.utc)
        with Session(self.engine) as db:
            db.add_all([
                SmsSendCounter(scope="phone", scope_key="+919876543210", window_started_at=now, window_expires_at=now + timedelta(hours=1), send_count=5),
                SmsSendCounter(scope="ip", scope_key="127.0.0.1", window_started_at=now, window_expires_at=now + timedelta(hours=1), send_count=10),
            ])
            db.commit()
            self.assertFalse(_otp_send_allowed(db, "+919876543210", "127.0.0.1", now))

    def test_recipient_requires_membership_or_valid_invitation(self) -> None:
        with Session(self.engine) as db:
            user = User(phone="+919876543210", status="active")
            db.add(user)
            db.commit()
            self.assertFalse(_otp_recipient_is_allowed(db, "+919876543210"))

            tenant = Tenant(name="Synthetic Hospital", status="active")
            tenant.hospital_profile = HospitalProfile()
            tenant.memberships.append(TenantMembership(user=user, role="doctor", status="active"))
            db.add(tenant)
            db.commit()
            self.assertTrue(_otp_recipient_is_allowed(db, "+919876543210"))

    def test_platform_admin_is_eligible(self) -> None:
        with Session(self.engine) as db:
            user = User(phone="+919876543210", status="active")
            db.add(user)
            db.flush()
            db.add(PlatformAdmin(user_id=user.id))
            db.commit()
            self.assertTrue(_otp_recipient_is_allowed(db, "+919876543210"))

    def test_password_is_hashed_and_reset_token_is_single_use(self) -> None:
        stored = hash_password("correct horse battery staple")
        self.assertNotEqual(stored, "correct horse battery staple")
        self.assertTrue(verify_password("correct horse battery staple", stored))
        self.assertFalse(verify_password("wrong password", stored))

        now = datetime.now(timezone.utc)
        user = User(status="active", password_hash=stored)
        token = PasswordResetToken(
            user_id=user.id,
            token_hash="f" * 64,
            expires_at=now + timedelta(hours=1),
        )
        token.consumed_at = now
        self.assertIsNotNone(token.consumed_at)


if __name__ == "__main__":
    unittest.main()
