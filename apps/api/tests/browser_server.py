"""Test-only live API with real PostgreSQL and pre-issued browser sessions."""

import json
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

import uvicorn
from app.core.config import Settings
from app.core.dependencies import InfrastructureProbe
from app.main import create_app
from app.modules.generation.engine import EXAMPLE
from app.modules.identity.models import Membership, Organization, User, UserSession
from app.modules.inference.client import Completion, Meter
from app.modules.inference.contracts import Model
from app.modules.inference.prompts import Prompt
from app.security.identity import digest, now, random_token
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session


class BrowserGenerationProvider:
    async def complete(self, model: Model, prompt: Prompt, key: SecretStr) -> Completion:
        assert key.get_secret_value() == "browser-test-generation-key"
        goal = json.loads(prompt.source)["goal"]
        result = dict(EXAMPLE, name="Generated text workflow")
        if goal.startswith("Send"):
            result.update(nodes=[], edges=[], missing=["destination", "external_connection"])
        return Completion(
            model=model.response_model,
            usage=Meter(prompt_tokens=80, completion_tokens=40, total_tokens=120),
            choices=[
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": json.dumps(result)},
                }
            ],
        )


def main() -> None:
    settings = Settings()
    if settings.environment != "test" or not os.environ.get("AGENTFORGE_BROWSER_SEED_FILE"):
        raise RuntimeError("Browser fixtures require the isolated test environment")
    origin = "http://127.0.0.1:3011"
    schema = "af_browser_test_" + uuid4().hex
    root = Path(__file__).resolve().parents[3]
    base = settings.database_url.get_secret_value()
    admin = create_engine(base)
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    scoped = make_url(base).update_query_dict({"options": "-csearch_path=" + schema})
    engine = create_engine(scoped, hide_parameters=True)
    seed = Path(os.environ["AGENTFORGE_BROWSER_SEED_FILE"])
    try:
        subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "apps/api/alembic.ini", "upgrade", "head"],
            cwd=root,
            env={
                **os.environ,
                "AGENTFORGE_DATABASE_URL": scoped.render_as_string(hide_password=False),
            },
            check=True,
            timeout=60,
        )
        with Session(engine) as db, db.begin():
            org = Organization(id=uuid4(), name="Workflow QA")
            db.add(org)
            organization_id = org.id
            fixture = {"organization": str(organization_id)}
            for role in ("owner", "viewer"):
                person = User(
                    id=uuid4(),
                    oidc_issuer="https://provider.invalid",
                    oidc_subject=role,
                )
                db.add(person)
                db.flush()
                session_token = random_token()
                db.add(Membership(organization_id=org.id, user_id=person.id, role=role))
                db.add(
                    UserSession(
                        user_id=person.id,
                        token_hash=digest(session_token),
                        expires_at=now() + timedelta(hours=1),
                    )
                )
                fixture[role] = session_token
        with NamedTemporaryFile(mode="w", dir=seed.parent, delete=False) as handle:
            json.dump(fixture, handle)
        Path(handle.name).replace(seed)
        # Playwright stays on loopback. No production setting or cookie path is changed.
        test_settings = Settings.model_validate(
            {
                **settings.model_dump(),
                "auth_secret": SecretStr(random_token()),
                "litellm_origin": "https://models.example.net",
                "litellm_models": {
                    "browser-text": {
                        "proxy_alias": "browser-text",
                        "response_model": "browser-model",
                        "max_input_tokens": 8192,
                        "max_output_tokens": 512,
                        "input_microusd_per_million": 1000,
                        "output_microusd_per_million": 1000,
                    }
                },
                "inference_tenants": {organization_id: {"models": ["browser-text"]}},
                "generation_keys": {organization_id: "browser-test-generation-key"},
            }
        )
        test_settings = test_settings.model_copy(update={"public_origin": origin})
        probe = InfrastructureProbe.from_settings(settings)
        app = create_app(
            probe,
            identity_settings=test_settings,
            identity_engine=engine,
            generation_provider=BrowserGenerationProvider(),
        )
        uvicorn.run(app, host="127.0.0.1", port=8011, access_log=False)
    finally:
        seed.unlink(missing_ok=True)
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


if __name__ == "__main__":
    main()
