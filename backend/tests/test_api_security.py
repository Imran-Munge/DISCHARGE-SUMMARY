import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.provider_auth import ProviderConfigurationError
from app.main import app


class ApiSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)

    def test_protected_tenant_route_requires_a_session(self):
        response = self.client.get("/v1/tenants/00000000-0000-0000-0000-000000000001")
        self.assertEqual(response.status_code, 401)

    def test_patient_archive_routes_require_a_session(self):
        archived = self.client.get("/v1/patients/archived")
        archive = self.client.post(
            "/v1/patients/00000000-0000-0000-0000-000000000001/archive",
            headers={"Origin": "http://localhost:3000"},
        )
        self.assertEqual(archived.status_code, 401)
        self.assertEqual(archive.status_code, 401)

    def test_missing_google_configuration_fails_closed(self):
        with patch(
            "app.api.auth.provider_token_verifier.audiences",
            side_effect=ProviderConfigurationError("missing test configuration"),
        ):
            response = self.client.post(
                "/v1/auth/challenges/google",
                headers={"Origin": "http://localhost:3000"},
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "Sign-in provider is not configured"})

    def test_missing_apple_configuration_fails_closed(self):
        with patch(
            "app.api.auth.provider_token_verifier.audiences",
            side_effect=ProviderConfigurationError("missing test configuration"),
        ):
            response = self.client.post(
                "/v1/auth/challenges/apple",
                headers={"Origin": "http://localhost:3000"},
            )
        self.assertEqual(response.status_code, 503)


if __name__ == "__main__":
    unittest.main()
