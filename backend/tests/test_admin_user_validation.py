import unittest
from uuid import uuid4

from pydantic import ValidationError

from app.schemas.auth import AdminUserCreateRequest


class AdminUserCreateValidationTests(unittest.TestCase):
    def valid_payload(self):
        return {
            "tenant_id": str(uuid4()),
            "username": "dr.rahul",
            "password": "safe-temporary-password",
            "email": "doctor@example.com",
            "phone": "+919876543210",
            "role": "doctor",
        }

    def test_accepts_valid_admin_user_payload(self):
        payload = AdminUserCreateRequest(**self.valid_payload())
        self.assertEqual(payload.username, "dr.rahul")
        self.assertEqual(payload.role, "doctor")
        self.assertEqual(str(payload.email), "doctor@example.com")

    def test_rejects_each_invalid_or_missing_required_field(self):
        invalid_cases = [
            ("username", {"username": "ab"}),
            ("username", {"username": "bad name"}),
            ("password", {"password": "short"}),
            ("password", {"password": "p" * 73}),
            ("email", {"email": "not-an-email"}),
            ("phone", {"phone": "123"}),
            ("role", {"role": "superuser"}),
        ]
        for field, replacement in invalid_cases:
            with self.subTest(field=field, value=repr(replacement)):
                payload = self.valid_payload()
                payload.update(replacement)
                with self.assertRaises(ValidationError) as caught:
                    AdminUserCreateRequest(**payload)
                self.assertIn(field, {str(error["loc"][0]) for error in caught.exception.errors()})

    def test_rejects_missing_required_fields(self):
        for field in ("tenant_id", "username", "password", "email", "phone"):
            with self.subTest(field=field):
                payload = self.valid_payload()
                payload.pop(field)
                with self.assertRaises(ValidationError) as caught:
                    AdminUserCreateRequest(**payload)
                self.assertIn(field, {str(error["loc"][0]) for error in caught.exception.errors()})


if __name__ == "__main__":
    unittest.main()
