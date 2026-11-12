import hashlib
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.provider_auth import InvalidProviderToken, ProviderConfigurationError, ProviderTokenVerifier


class FakeSigningKey:
    def __init__(self, key):
        self.key = key


class FakeJwksClient:
    def __init__(self, key):
        self.key = FakeSigningKey(key)

    def get_signing_key_from_jwt(self, _token):
        return self.key


class ProviderTokenTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.public_key = cls.private_key.public_key()

    def setUp(self) -> None:
        self.verifier = ProviderTokenVerifier()
        self.verifier._jwks_clients = {
            "google": FakeJwksClient(self.public_key),
            "apple": FakeJwksClient(self.public_key),
        }
        self.config = SimpleNamespace(
            google_client_ids=("google-web-client",),
            apple_client_ids=("apple-service-id",),
            APPLE_TEAM_ID="TEAM123456",
            APPLE_KEY_ID="KEY1234567",
            APPLE_WEB_CLIENT_ID="apple-service-id",
            APPLE_PRIVATE_KEY_PATH="/synthetic/test/key.p8",
        )
        self.config.apple_client_ids = ("apple-service-id",)
        self.nonce = "synthetic-provider-nonce"
        self.expected_hash = hashlib.sha256(self.nonce.encode()).hexdigest()
        self.verifier._apple_exchange_configured = lambda: True

    def make_token(self, provider="google", **overrides):
        issuer = "https://accounts.google.com" if provider == "google" else "https://appleid.apple.com"
        audience = "google-web-client" if provider == "google" else "apple-service-id"
        claims = {
            "iss": issuer,
            "sub": "synthetic-subject-123",
            "aud": audience,
            "exp": int(time.time()) + 300,
            "iat": int(time.time()),
            "nonce": self.nonce,
            "email": "clinician@example.invalid",
            "email_verified": True,
        }
        claims.update(overrides)
        return jwt.encode(claims, self.private_key, algorithm="RS256", headers={"kid": "synthetic-kid"})

    async def test_google_id_token_validates_and_uses_subject(self):
        with patch("app.core.provider_auth.settings", self.config):
            identity = await self.verifier.verify("google", self.make_token(), self.expected_hash)
        self.assertEqual(identity.provider, "google")
        self.assertEqual(identity.subject, "synthetic-subject-123")
        self.assertEqual(identity.email, "clinician@example.invalid")
        self.assertTrue(identity.email_verified)

    async def test_apple_id_token_validates_with_apple_issuer_and_audience(self):
        with patch("app.core.provider_auth.settings", self.config):
            identity = await self.verifier.verify("apple", self.make_token("apple"), self.expected_hash)
        self.assertEqual(identity.provider, "apple")
        self.assertEqual(identity.subject, "synthetic-subject-123")

    async def test_wrong_issuer_audience_nonce_and_expiry_are_rejected(self):
        cases = (
            {"iss": "https://attacker.invalid"},
            {"aud": "another-client"},
            {"nonce": "different-nonce"},
            {"exp": int(time.time()) - 60},
        )
        with patch("app.core.provider_auth.settings", self.config):
            for claims in cases:
                with self.subTest(claims=claims):
                    with self.assertRaises(InvalidProviderToken):
                        await self.verifier.verify("google", self.make_token(**claims), self.expected_hash)

    async def test_signature_from_another_key_is_rejected(self):
        token = jwt.encode(
            {"iss": "https://accounts.google.com", "sub": "subject", "aud": "google-web-client",
             "exp": int(time.time()) + 300, "iat": int(time.time()), "nonce": self.nonce},
            self.other_key,
            algorithm="RS256",
            headers={"kid": "synthetic-kid"},
        )
        with patch("app.core.provider_auth.settings", self.config):
            with self.assertRaises(InvalidProviderToken):
                await self.verifier.verify("google", token, self.expected_hash)

    async def test_missing_provider_configuration_fails_closed(self):
        with patch("app.core.provider_auth.settings", SimpleNamespace(google_client_ids=(), apple_client_ids=())):
            with self.assertRaises(ProviderConfigurationError):
                await self.verifier.verify("google", "synthetic-token", self.expected_hash)


if __name__ == "__main__":
    unittest.main()
