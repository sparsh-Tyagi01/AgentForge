import json
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import jwt
import pytest
from app.core.config import Settings
from app.main import create_app
from app.modules.identity.models import Base, Membership, Organization, User, UserSession
from app.modules.identity.oidc import OIDCClient
from app.security.identity import SESSION_COOKIE, derive, digest, now, random_token
from conftest import Probe
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt.warnings import InsecureKeyLengthWarning
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


class IdentityHarness:
    def __init__(self, engine=None):
        self.engine = engine or create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        if engine is None:
            Base.metadata.create_all(
                self.engine,
                tables=[
                    table
                    for name, table in Base.metadata.tables.items()
                    if name
                    in {
                        "users",
                        "organizations",
                        "organization_quotas",
                        "memberships",
                        "oidc_login_transactions",
                        "user_sessions",
                        "service_accounts",
                        "identity_idempotency",
                        "identity_audit_logs",
                    }
                ],
            )
        self.settings = Settings(
            database_url="postgresql+psycopg://localhost/test",
            redis_url="redis://localhost/0",
            environment="test",
            oidc_enabled=True,
            oidc_issuer="https://provider.test",
            oidc_client_id="client",
            oidc_client_secret="provider-secret",
            auth_secret="a" * 48,
            oidc_authorization_endpoint="https://provider.test/authorize",
            oidc_token_endpoint="https://provider.test/token",
            oidc_jwks_uri="https://provider.test/jwks",
            public_origin="https://testserver",
        )
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.public_key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        self.public_key.update({"kid": "test-key", "alg": "RS256", "use": "sig"})
        self.mode = None
        self.parameters = {}
        self.calls = []
        self.provider = OIDCClient(self.settings, httpx.MockTransport(self.provider_request))
        self.app = create_app(
            Probe(),
            identity_settings=self.settings,
            identity_engine=self.engine,
            oidc_client=self.provider,
        )
        self.client = TestClient(self.app, base_url="https://testserver", follow_redirects=False)
        self.client.__enter__()
        with Session(self.engine) as db:
            self.owner, self.other, self.target = uuid4(), uuid4(), uuid4()
            self.org, self.foreign_org = uuid4(), uuid4()
            for id in [self.owner, self.other, self.target]:
                db.add(User(id=id, oidc_issuer="https://provider.test", oidc_subject=str(id)))
            db.add_all(
                [Organization(id=self.org, name="A"), Organization(id=self.foreign_org, name="B")]
            )
            db.flush()
            db.add_all(
                [
                    Membership(organization_id=self.org, user_id=self.owner, role="owner"),
                    Membership(organization_id=self.foreign_org, user_id=self.other, role="owner"),
                ]
            )
            db.commit()
        self.authenticate(self.owner)

    def close(self):
        self.client.__exit__(None, None, None)
        self.engine.dispose()

    def authenticate(self, user):
        self.client.cookies.clear()
        token = random_token()
        with Session(self.engine) as db:
            session = UserSession(
                user_id=user, token_hash=digest(token), expires_at=now() + timedelta(hours=1)
            )
            db.add(session)
            db.flush()
            self.session_id = session.id
            db.commit()
        self.token = token
        self.client.cookies.set(SESSION_COOKIE, token, domain="testserver.local", path="/")
        self.headers = {
            "Origin": "https://testserver",
            "X-CSRF-Token": derive(self.settings, "csrf", token),
            "Idempotency-Key": str(uuid4()),
        }

    def role(self, role):
        with Session(self.engine) as db:
            if role != "owner":
                db.add(Membership(organization_id=self.org, user_id=self.target, role=role))
                db.commit()
        self.authenticate(self.owner if role == "owner" else self.target)

    def flow(self):
        response = self.client.get("/api/v1/auth/login")
        assert response.status_code == 302, response.text
        self.parameters = {
            k: v[0] for k, v in parse_qs(urlsplit(response.headers["location"]).query).items()
        }
        return self.parameters["state"]

    def provider_request(self, request):
        self.calls.append(request)
        if self.mode == "timeout":
            raise httpx.ReadTimeout("provider-secret", request=request)
        if request.url.path == "/jwks":
            if self.mode == "duplicate-key":
                return httpx.Response(200, json={"keys": [self.public_key, self.public_key]})
            if self.mode == "weak-key":
                return httpx.Response(200, json={"keys": [self.weak_public_key]})
            if self.mode == "jwks-outage":
                return httpx.Response(503)
            return httpx.Response(200, json={"keys": [self.public_key]})
        data = parse_qs(request.content.decode())
        assert data["code_verifier"] == [derive(self.settings, "pkce", self.parameters["state"])]
        assert data["redirect_uri"] == ["https://testserver/api/v1/auth/callback"]
        assert request.headers["authorization"].startswith("Basic ")
        claims = {
            "iss": "https://provider.test",
            "sub": "new-provider-subject",
            "aud": self.provider.settings.oidc_client_id,
            "exp": int(time.time()) + 3600,
            "iat": int(time.time()),
            "nonce": self.parameters["nonce"],
            "email": "person@example.test",
            "email_verified": True,
            "name": "Person",
        }
        changes = {
            "issuer": {"iss": "https://attacker.test"},
            "audience": {"aud": "attacker"},
            "nonce": {"nonce": "wrong"},
            "expired": {"exp": int(time.time()) - 1},
            "future": {"iat": int(time.time()) + 3600},
            "azp": {"azp": "other"},
            "array-aud": {"aud": ["client", "other"]},
            "huge-exp": {"exp": 10**100},
            "bool-exp": {"exp": True},
            "bad-sub": {"sub": ""},
            "unverified-email": {"email_verified": False},
            "role-claims": {"role": "owner", "tenant_id": str(self.foreign_org)},
        }
        claims.update(changes.get(self.mode, {}))
        if self.mode == "missing-nonce":
            del claims["nonce"]
        token = jwt.encode(
            claims,
            self.key,
            algorithm="RS256",
            headers={"kid": "unknown" if self.mode == "unknown-key" else "test-key"},
        )
        if self.mode == "bad-signature":
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test-key"})
        if self.mode == "weak-key":
            weak_key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
            self.weak_public_key = json.loads(
                jwt.algorithms.RSAAlgorithm.to_jwk(weak_key.public_key())
            )
            self.weak_public_key.update({"kid": "test-key", "alg": "RS256"})
            with pytest.warns(InsecureKeyLengthWarning):
                token = jwt.encode(claims, weak_key, algorithm="RS256", headers={"kid": "test-key"})
        if self.mode == "critical-header":
            token = jwt.encode(
                claims,
                self.key,
                algorithm="RS256",
                headers={"kid": "test-key", "crit": ["unrecognized"]},
            )
        if self.mode == "hmac":
            token = jwt.encode(
                claims,
                "attacker-secret-for-testing-only-32chars",
                algorithm="HS256",
                headers={"kid": "test-key"},
            )
        if self.mode == "malformed":
            return httpx.Response(200, content="not-json")
        if self.mode == "oversized":
            return httpx.Response(200, content="x" * 262145)
        return httpx.Response(200, json={"id_token": token, "access_token": "never-persist-this"})
