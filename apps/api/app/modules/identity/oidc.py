import base64
import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote_plus

import httpx
import jwt
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.config import Settings
from app.security.identity import derive


class ProviderClaims(BaseModel):
    # Providers may supply additional claims; none are used as authorization grants.
    model_config = ConfigDict(strict=True, extra="ignore")
    iss: str
    sub: str = Field(min_length=1, max_length=255)
    aud: str
    exp: int = Field(gt=0, le=253402300799)
    iat: int = Field(ge=0, le=253402300799)
    nonce: str
    azp: str | None = None
    email: str | None = Field(default=None, max_length=320)
    email_verified: bool = False
    name: str | None = Field(default=None, max_length=200)


@dataclass(frozen=True)
class VerifiedIdentity:
    issuer: str
    subject: str
    email: str | None
    display_name: str | None
    expires_at: datetime


def verifier(settings: Settings, state: str) -> str:
    return derive(settings, "pkce", state)


def nonce(settings: Settings, state: str) -> str:
    return derive(settings, "nonce", state)


def challenge(value: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(value.encode()).digest()).rstrip(b"=").decode()


class OIDCClient:
    """Configured provider adapter. No URLs, keys or roles come from client tokens."""

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self.transport = transport

    def _json(self, client: httpx.Client, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        # Bound untrusted provider responses as well as connect/read time.
        with client.stream(method, url, **kwargs) as response:
            response.raise_for_status()
            content = bytearray()
            for chunk in response.iter_bytes():
                content.extend(chunk)
                if len(content) > 262144:
                    raise ValueError("provider response limit")
            import json

            value: object = json.loads(content)
            if not isinstance(value, dict):
                raise ValueError("invalid provider response")
            return value

    def exchange(self, code: str, state: str) -> VerifiedIdentity:
        settings = self.settings
        if not settings.oidc_enabled or settings.oidc_client_secret is None:
            raise HTTPException(503)
        try:
            with httpx.Client(
                timeout=5, follow_redirects=False, trust_env=False, transport=self.transport
            ) as client:
                tokens = self._json(
                    client,
                    "POST",
                    settings.oidc_token_endpoint,
                    auth=(
                        quote_plus(settings.oidc_client_id, safe=""),
                        quote_plus(settings.oidc_client_secret.get_secret_value(), safe=""),
                    ),
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": settings.public_origin + "/api/v1/auth/callback",
                        "code_verifier": verifier(settings, state),
                    },
                )
                token = tokens.get("id_token")
                if not isinstance(token, str) or len(token) > 32768:
                    raise ValueError("missing ID token")
                header = jwt.get_unverified_header(token)
                if (
                    header.get("alg") != "RS256"
                    or not isinstance(header.get("kid"), str)
                    or header.get("crit") is not None
                    or header.get("typ", "JWT") != "JWT"
                ):
                    raise ValueError("invalid signing header")
                jwks = self._json(client, "GET", settings.oidc_jwks_uri)
                keys = jwks.get("keys")
                if not isinstance(keys, list) or len(keys) > 100:
                    raise ValueError("invalid JWKS")
                eligible = [
                    key
                    for key in keys
                    if isinstance(key, dict)
                    and key.get("kid") == header["kid"]
                    and key.get("kty") == "RSA"
                    and key.get("use", "sig") == "sig"
                    and key.get("alg", "RS256") == "RS256"
                    and "verify" in key.get("key_ops", ["verify"])
                ]
                if len(eligible) != 1:
                    raise ValueError("unknown or ambiguous signing key")
                key = jwt.PyJWK.from_dict(eligible[0], algorithm="RS256")
                if not 2048 <= getattr(key.key, "key_size", 0) <= 8192:
                    raise ValueError("insufficient RSA key size")
                payload = jwt.decode(
                    token,
                    key.key,
                    algorithms=["RS256"],
                    issuer=settings.oidc_issuer,
                    audience=settings.oidc_client_id,
                    options={
                        "require": ["iss", "sub", "aud", "exp", "iat", "nonce"],
                        "strict_aud": True,
                    },
                )
                claims = ProviderClaims.model_validate(payload)
                if not hmac.compare_digest(
                    claims.nonce, nonce(settings, state)
                ) or claims.azp not in (None, settings.oidc_client_id):
                    raise ValueError("invalid nonce or authorized party")
                return VerifiedIdentity(
                    claims.iss,
                    claims.sub,
                    claims.email if claims.email_verified else None,
                    claims.name,
                    datetime.fromtimestamp(claims.exp, UTC),
                )
        except httpx.HTTPError as error:
            raise HTTPException(503, "Identity provider unavailable") from error
        except (jwt.PyJWTError, ValueError, TypeError, KeyError, ValidationError) as error:
            raise HTTPException(401, "Invalid provider response") from error
