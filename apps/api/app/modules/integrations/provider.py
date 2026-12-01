"""Gmail's offline OAuth grant and profile probe through fixed, TLS-only endpoints."""

import json
from datetime import timedelta
from time import monotonic
from typing import Annotated, Literal
from urllib.parse import urlencode

import httpx
from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
)

from app.core.config import GmailClientSettings
from app.core.observability.instrumentation import sync_dependency
from app.modules.identity.oidc import challenge
from app.modules.integrations.contracts import ProviderManifest
from app.security.identity import now

CALLBACK_ROUTE = "/connections/oauth/callback"
CALLBACK_PATH = "/api/v1" + CALLBACK_ROUTE
AUTHORIZATION_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
GMAIL = ProviderManifest(
    provider="gmail",
    display_name="Gmail",
    scopes=("https://www.googleapis.com/auth/gmail.metadata",),
)
MANIFESTS = {GMAIL.provider: GMAIL}


def validate_token(value: object) -> object:
    raw = value.get_secret_value() if isinstance(value, SecretStr) else value
    if (
        not isinstance(raw, str)
        or not 1 <= len(raw) <= 8192
        or any(not 33 <= ord(character) <= 126 for character in raw)
    ):
        raise ValueError("Invalid OAuth credential")
    return value


Token = Annotated[SecretStr, BeforeValidator(validate_token)]


class ProviderUnavailable(Exception):
    """Upstream or malformed response. Details must stay outside logs and API errors."""


class GrantRejected(Exception):
    """Provider definitively rejected the supplied OAuth grant or access token."""


class Credential(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)

    access_token: Token
    refresh_token: Token
    expires_at: AwareDatetime
    scope: Literal["https://www.googleapis.com/auth/gmail.metadata"]

    def to_secret_string(self) -> str:
        return json.dumps(
            {
                "access_token": self.access_token.get_secret_value(),
                "refresh_token": self.refresh_token.get_secret_value(),
                "expires_at": self.expires_at.isoformat(),
                "scope": self.scope,
            },
            separators=(",", ":"),
        )


class TokenResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore", hide_input_in_errors=True)

    access_token: Token
    refresh_token: Token | None = None
    token_type: Annotated[str, Field(pattern=r"^(?i:bearer)$")]
    expires_in: int = Field(ge=1, le=86400)
    scope: Literal["https://www.googleapis.com/auth/gmail.metadata"] | None = None


class GmailProfile(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore", hide_input_in_errors=True)

    emailAddress: str = Field(max_length=320, pattern=r"^[!-~]+@[!-~]+$")


class GmailOAuth:
    def __init__(
        self,
        settings: GmailClientSettings,
        public_origin: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.redirect_uri = public_origin + CALLBACK_PATH
        self.transport = transport

    def authorization_url(self, state: str, verifier: str) -> str:
        return (
            AUTHORIZATION_URL
            + "?"
            + urlencode(
                {
                    "client_id": self.settings.client_id,
                    "redirect_uri": self.redirect_uri,
                    "response_type": "code",
                    "scope": " ".join(GMAIL.scopes),
                    "state": state,
                    "code_challenge": challenge(verifier),
                    "code_challenge_method": "S256",
                    "access_type": "offline",
                    "prompt": "consent",
                }
            )
        )

    def exchange(self, code: str, verifier: str) -> Credential:
        return self._token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": self.redirect_uri,
            }
        )

    @sync_dependency("integration.refresh")
    def refresh(self, old: Credential) -> Credential:
        return self._token(
            {"grant_type": "refresh_token", "refresh_token": old.refresh_token.get_secret_value()},
            old=old,
        )

    def _token(self, params: dict[str, str], *, old: Credential | None = None) -> Credential:
        issued_at = now()
        status, body = self._request(
            "POST",
            TOKEN_URL,
            data={
                **params,
                "client_id": self.settings.client_id,
                "client_secret": self.settings.client_secret.get_secret_value(),
            },
        )
        if status == 400 and body.get("error") == "invalid_grant":
            raise GrantRejected
        if status != 200:
            raise ProviderUnavailable
        try:
            result = TokenResponse.model_validate(body)
            refresh_token = result.refresh_token or (old.refresh_token if old else None)
            scope = result.scope or (old.scope if old else None)
            if (
                refresh_token is None
                or scope is None
                or ("scope" in result.model_fields_set and result.scope is None)
                or ("refresh_token" in result.model_fields_set and result.refresh_token is None)
            ):
                raise ProviderUnavailable
            return Credential(
                access_token=result.access_token,
                refresh_token=refresh_token,
                scope=scope,
                expires_at=issued_at + timedelta(seconds=result.expires_in),
            )
        except ValidationError:
            raise ProviderUnavailable from None

    def account(self, credentials: Credential) -> str:
        status, body = self._request(
            "GET",
            PROFILE_URL,
            access_token=credentials.access_token,
            params={"fields": "emailAddress"},
        )
        if status == 401:
            raise GrantRejected
        if status != 200:
            raise ProviderUnavailable
        try:
            return GmailProfile.model_validate(body).emailAddress.lower()
        except ValidationError:
            raise ProviderUnavailable from None

    def revoke(self, credentials: Credential) -> None:
        status, body = self._request(
            "POST", REVOKE_URL, data={"token": credentials.refresh_token.get_secret_value()}
        )
        if status != 200 and not (status == 400 and body.get("error") == "invalid_token"):
            raise ProviderUnavailable

    def _request(
        self,
        method: str,
        url: str,
        *,
        data: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        access_token: SecretStr | None = None,
    ) -> tuple[int, dict[str, object]]:
        headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
        if access_token is not None:
            headers["Authorization"] = "Bearer " + access_token.get_secret_value()
        deadline = monotonic() + 8
        try:
            with (
                httpx.Client(
                    timeout=3,
                    follow_redirects=False,
                    trust_env=False,
                    transport=self.transport,
                ) as client,
                client.stream(method, url, headers=headers, data=data, params=params) as response,
            ):
                if url == REVOKE_URL and response.status_code == 200:
                    return 200, {}
                if url == PROFILE_URL and response.status_code == 401:
                    return 401, {}
                if response.status_code not in {200, 400, 401}:
                    raise ProviderUnavailable
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ProviderUnavailable
                content = bytearray()
                for chunk in response.iter_bytes():
                    if len(content) + len(chunk) > 32768 or monotonic() > deadline:
                        raise ProviderUnavailable
                    content.extend(chunk)
                payload: object = json.loads(content)
                if not isinstance(payload, dict):
                    raise ProviderUnavailable
                return response.status_code, payload
        except (httpx.HTTPError, ValueError, RecursionError):
            raise ProviderUnavailable from None
