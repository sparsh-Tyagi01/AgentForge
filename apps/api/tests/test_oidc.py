from datetime import timedelta
from urllib.parse import urlencode

import pytest
from app.modules.identity.models import LoginTransaction, Membership, User, UserSession
from app.security.identity import FLOW_COOKIE, SESSION_COOKIE, digest, now
from sqlalchemy import func, select
from sqlalchemy.orm import Session


def complete(h, state):
    return h.client.get(
        "/api/v1/auth/callback?" + urlencode({"state": state, "code": "provider-code"})
    )


def test_signed_provider_login_cookie_session_and_replay(identity):
    h = identity
    h.client.cookies.clear()
    state = h.flow()
    assert h.parameters["response_type"] == "code"
    assert h.parameters["code_challenge_method"] == "S256"
    assert len(h.parameters["code_challenge"]) == 43
    with Session(h.engine) as db:
        assert db.get(LoginTransaction, digest(state)) is not None
        assert db.get(LoginTransaction, state) is None
    response = complete(h, state)
    assert response.status_code == 302, response.text
    cookies = response.headers.get_list("set-cookie")
    session_cookie = next(cookie for cookie in cookies if cookie.startswith(SESSION_COOKIE + "="))
    for flag in ["Secure", "HttpOnly", "SameSite=lax", "Path=/"]:
        assert flag in session_cookie
    assert "Domain=" not in session_cookie
    me = h.client.get("/api/v1/auth/me")
    assert me.status_code == 200, me.text
    assert me.json()["user"]["email"] == "person@example.test"
    assert h.client.get("/api/v1/organizations").json() == []
    assert complete(h, state).status_code == 401
    assert "never-persist-this" not in str(h.app.state)
    with Session(h.engine) as db:
        session = db.scalar(
            select(UserSession).join(User).where(User.oidc_subject == "new-provider-subject")
        )
        assert session.token_hash != h.client.cookies.get(SESSION_COOKIE)


@pytest.mark.parametrize(
    "mode",
    [
        "issuer",
        "duplicate-key",
        "weak-key",
        "critical-header",
        "audience",
        "nonce",
        "expired",
        "future",
        "azp",
        "array-aud",
        "huge-exp",
        "bool-exp",
        "bad-sub",
        "missing-nonce",
        "unknown-key",
        "bad-signature",
        "hmac",
        "malformed",
        "oversized",
    ],
)
def test_invalid_provider_tokens_never_create_identity(identity, mode, capsys):
    h = identity
    state = h.flow()
    h.mode = mode
    response = complete(h, state)
    assert response.status_code == 401, response.text
    assert "provider-secret" not in response.text + capsys.readouterr().err
    with Session(h.engine) as db:
        assert db.scalar(select(User).where(User.oidc_subject == "new-provider-subject")) is None
        assert db.get(LoginTransaction, digest(state)).consumed
    assert complete(h, state).status_code == 401


@pytest.mark.parametrize("mode", ["timeout", "jwks-outage"])
def test_provider_unavailable_fails_closed_and_consumes_flow(identity, mode):
    state = identity.flow()
    identity.mode = mode
    assert complete(identity, state).status_code == 503
    identity.mode = None
    assert complete(identity, state).status_code == 401


def test_callback_requires_browser_binding(identity):
    h = identity
    state = h.flow()
    h.client.cookies.delete(FLOW_COOKIE)
    assert complete(h, state).status_code == 401
    assert not h.calls


def test_expired_and_denied_flow(identity):
    h = identity
    state = h.flow()
    with Session(h.engine) as db:
        db.get(LoginTransaction, digest(state)).expires_at = now() - timedelta(seconds=1)
        db.commit()
    assert complete(h, state).status_code == 401
    state = h.flow()
    assert (
        h.client.get(
            "/api/v1/auth/callback", params={"state": state, "error": "access_denied"}
        ).status_code
        == 401
    )
    assert complete(h, state).status_code == 401
    assert not h.calls


def test_claimed_roles_are_not_grants_and_unverified_email_not_used(identity):
    h = identity
    state = h.flow()
    h.mode = "role-claims"
    assert complete(h, state).status_code == 302
    assert h.client.get(f"/api/v1/organizations/{h.foreign_org}").status_code == 404
    with Session(h.engine) as db:
        user = db.scalar(select(User).where(User.oidc_subject == "new-provider-subject"))
        assert (
            db.scalar(
                select(func.count()).select_from(Membership).where(Membership.user_id == user.id)
            )
            == 0
        )
    state = h.flow()
    h.mode = "unverified-email"
    assert complete(h, state).status_code == 302
    assert h.client.get("/api/v1/auth/me").json()["user"]["email"] is None


def test_session_rotation_and_logout_all(identity):
    h = identity
    old_token = h.token
    state = h.flow()
    assert complete(h, state).status_code == 302
    with Session(h.engine) as db:
        assert (
            db.scalar(
                select(UserSession).where(UserSession.token_hash == digest(old_token))
            ).revoked_at
            is not None
        )
    csrf = h.client.get("/api/v1/auth/me").json()["csrf_token"]
    assert (
        h.client.post(
            "/api/v1/auth/logout-all",
            headers={"Origin": "https://testserver", "X-CSRF-Token": csrf},
        ).status_code
        == 200
    )
    assert h.client.get("/api/v1/auth/me").status_code == 401


def test_provider_id_token_not_an_application_bearer(identity):
    identity.client.cookies.clear()
    assert (
        identity.client.get(
            "/api/v1/organizations", headers={"Authorization": "Bearer not-an-application-key"}
        ).status_code
        == 401
    )


def test_disabled_oidc_fails_closed_without_provider_calls(identity):
    h = identity
    h.app.state.identity_settings = h.settings.model_copy(update={"oidc_enabled": False})
    assert h.client.get("/api/v1/auth/login").status_code == 503
    assert not h.calls


def test_client_secret_basic_form_encodes_special_characters(identity):
    import base64

    from pydantic import SecretStr

    h = identity
    settings = h.settings.model_copy(
        update={"oidc_client_id": "client:+", "oidc_client_secret": SecretStr("secret+ :")}
    )
    h.app.state.identity_settings = settings
    h.provider.settings = settings
    state = h.flow()
    assert complete(h, state).status_code == 302
    token_request = next(call for call in h.calls if call.url.path == "/token")
    assert (
        base64.b64decode(token_request.headers["authorization"].split(" ")[1]).decode()
        == "client%3A%2B:secret%2B+%3A"
    )


def test_verified_email_does_not_link_to_existing_identity(identity):
    h = identity
    with Session(h.engine) as db:
        db.get(User, h.owner).email = "person@example.test"
        db.commit()
    state = h.flow()
    assert complete(h, state).status_code == 302
    response = h.client.get("/api/v1/auth/me")
    assert response.json()["user"]["email"] == "person@example.test"
    assert response.json()["user"]["id"] != str(h.owner)
    assert h.client.get(f"/api/v1/organizations/{h.org}").status_code == 404
