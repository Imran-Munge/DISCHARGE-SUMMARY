from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import jwt
from jwt import PyJWKClient
from jwt.exceptions import PyJWKClientConnectionError, PyJWTError

from app.core.config import settings

GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
APPLE_ISSUER = "https://appleid.apple.com"
APPLE_JWKS_URL = "https://appleid.apple.com/auth/keys"
APPLE_TOKEN_URL = "https://appleid.apple.com/auth/token"


class ProviderConfigurationError(Exception):
    pass


class InvalidProviderToken(Exception):
    pass


class ProviderUnavailable(Exception):
    pass


@dataclass(frozen=True)
class VerifiedIdentity:
    provider: str
    subject: str
    email: str | None
    email_verified: bool
    claims: dict[str, Any]


class ProviderTokenVerifier:
    """Verify provider ID tokens locally against pinned provider JWKS endpoints."""

    def __init__(self) -> None:
        self._jwks_clients = {
            "google": PyJWKClient(GOOGLE_JWKS_URL, cache_keys=True, lifespan=3600, timeout=5),
            "apple": PyJWKClient(APPLE_JWKS_URL, cache_keys=True, lifespan=3600, timeout=5),
        }

    def audiences(self, provider: str) -> tuple[str, ...]:
        values = settings.google_client_ids if provider == "google" else settings.apple_client_ids
        if not values:
            raise ProviderConfigurationError(f"{provider} sign-in is not configured")
        return values

    async def verify(self, provider: str, token: str, expected_nonce_hash: str) -> VerifiedIdentity:
        audiences = self.audiences(provider)
        if provider == "apple" and not self._apple_exchange_configured():
            raise ProviderConfigurationError("Apple sign-in is not fully configured")
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not header.get("kid"):
                raise InvalidProviderToken("unsupported token header")
            jwks = self._jwks_clients[provider]
            signing_key = await asyncio.to_thread(jwks.get_signing_key_from_jwt, token)
            issuer: str | list[str] = list(GOOGLE_ISSUERS) if provider == "google" else APPLE_ISSUER
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                audience=list(audiences),
                issuer=issuer,
                options={"require": ["iss", "sub", "aud", "exp", "iat", "nonce"]},
                leeway=30,
            )
            subject = claims.get("sub")
            if not isinstance(subject, str) or not subject or len(subject) > 255:
                raise InvalidProviderToken("invalid subject")
            token_nonce = claims.get("nonce")
            if not isinstance(token_nonce, str) or not hmac.compare_digest(
                hashlib.sha256(token_nonce.encode("utf-8")).hexdigest(), expected_nonce_hash
            ):
                raise InvalidProviderToken("nonce mismatch")
            authorized_party = claims.get("azp")
            token_audiences = claims.get("aud")
            audience_count = len(token_audiences) if isinstance(token_audiences, list) else 1
            if audience_count > 1 and authorized_party is None:
                raise InvalidProviderToken("authorized party is required for multiple audiences")
            if authorized_party is not None and authorized_party not in audiences:
                raise InvalidProviderToken("unauthorized presenter")
            email = claims.get("email")
            if email is not None and not isinstance(email, str):
                email = None
            verified_claim = claims.get("email_verified", False)
            email_verified = verified_claim is True or verified_claim == "true"
            return VerifiedIdentity(provider, subject, email, email_verified, claims)
        except ProviderConfigurationError:
            raise
        except (PyJWKClientConnectionError, httpx.HTTPError) as exc:
            raise ProviderUnavailable("identity provider verification is unavailable") from exc
        except PyJWTError as exc:
            raise InvalidProviderToken("provider token verification failed") from exc
        except Exception as exc:
            raise InvalidProviderToken("provider token verification failed") from exc

    def _apple_exchange_configured(self) -> bool:
        return bool(
            settings.APPLE_TEAM_ID
            and settings.APPLE_KEY_ID
            and settings.APPLE_WEB_CLIENT_ID in settings.apple_client_ids
            and settings.APPLE_REDIRECT_URI.startswith("https://")
            and settings.APPLE_PRIVATE_KEY_PATH
            and Path(settings.APPLE_PRIVATE_KEY_PATH).is_file()
        )

    def create_apple_client_secret(self) -> str:
        if not self._apple_exchange_configured():
            raise ProviderConfigurationError("Apple sign-in is not fully configured")
        try:
            private_key = Path(settings.APPLE_PRIVATE_KEY_PATH).read_text(encoding="utf-8")
        except OSError as exc:
            raise ProviderConfigurationError("Apple sign-in is not fully configured") from exc
        now = int(time.time())
        try:
            return jwt.encode(
                {"iss": settings.APPLE_TEAM_ID, "iat": now, "exp": now + 300, "aud": APPLE_ISSUER, "sub": settings.APPLE_WEB_CLIENT_ID},
                private_key,
                algorithm="ES256",
                headers={"kid": settings.APPLE_KEY_ID},
            )
        except (PyJWTError, ValueError, TypeError) as exc:
            raise ProviderConfigurationError("Apple sign-in is not fully configured") from exc

    async def exchange_apple_code(self, authorization_code: str) -> str:
        self.audiences("apple")
        client_secret = self.create_apple_client_secret()
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                APPLE_TOKEN_URL,
                data={
                    "client_id": settings.APPLE_WEB_CLIENT_ID,
                    "client_secret": client_secret,
                    "code": authorization_code,
                    "grant_type": "authorization_code",
                    "redirect_uri": settings.APPLE_REDIRECT_URI,
                },
                headers={"Accept": "application/json"},
            )
            try:
                if response.status_code in {400, 401}:
                    raise InvalidProviderToken("Apple authorization code was rejected")
                response.raise_for_status()
                payload = response.json()
            except InvalidProviderToken:
                raise
            except (httpx.HTTPError, ValueError) as exc:
                raise ProviderUnavailable("Apple token exchange is unavailable") from exc
        if not isinstance(payload, dict):
            raise InvalidProviderToken("Apple returned an invalid token response")
        id_token = payload.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise InvalidProviderToken("Apple did not return an identity token")
        return id_token


provider_token_verifier = ProviderTokenVerifier()
