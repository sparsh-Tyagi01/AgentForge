from functools import lru_cache
from re import fullmatch
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.observability.config import valid_origin
from app.modules.inference.contracts import Model, ModelId, Optimization, TenantBudget
from app.security.egress import HOSTNAME, HTTP_READ


class GmailClientSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    client_id: str = Field(
        pattern=r"^[0-9]{1,24}-[A-Za-z0-9_-]{1,128}\.apps\.googleusercontent\.com$"
    )
    client_secret: SecretStr


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENTFORGE_",
        env_ignore_empty=True,
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,
    )

    environment: Literal["local", "test", "staging", "production"] = "local"
    database_url: SecretStr
    redis_url: SecretStr
    dependency_timeout_seconds: float = Field(default=2.0, ge=0.1, le=10.0, allow_inf_nan=False)

    stripe_portal_key: SecretStr | None = None
    stripe_customers: dict[UUID, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def billing_configuration(self) -> "Settings":
        key = self.stripe_portal_key
        customers = list(self.stripe_customers.values())
        if key is None and not customers:
            return self
        if (
            key is None
            or not customers
            or not fullmatch(r"rk_(?:test|live)_[A-Za-z0-9]{12,256}", key.get_secret_value())
            or len(customers) != len(set(customers))
            or any(not fullmatch(r"cus_[A-Za-z0-9]{6,100}", customer) for customer in customers)
        ):
            raise ValueError("Stripe portal needs a restricted key and unique tenant customer IDs")
        return self

    otlp_origin: str = ""
    telemetry_sample_ratio: float = Field(default=1.0, ge=0, le=1, allow_inf_nan=False)
    langfuse_origin: str = ""
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None

    @model_validator(mode="after")
    def telemetry_configuration(self) -> "Settings":
        if self.otlp_origin and not valid_origin(self.otlp_origin, self.environment, tls=False):
            raise ValueError("Invalid OTLP origin")
        keys = self.langfuse_public_key, self.langfuse_secret_key
        if self.langfuse_origin or any(key is not None for key in keys):
            if not valid_origin(self.langfuse_origin, self.environment, tls=True) or any(
                key is None or not fullmatch(r"[A-Za-z0-9_-]{12,128}", key.get_secret_value())
                for key in keys
            ):
                raise ValueError("Invalid Langfuse destination or keys")
        return self

    workflow_heartbeat_seconds: int = Field(default=3, ge=1, le=5)
    workflow_lease_seconds: int = Field(default=12, ge=6, le=20)

    @model_validator(mode="after")
    def workflow_lease_configuration(self) -> "Settings":
        if self.workflow_lease_seconds < self.workflow_heartbeat_seconds + 5:
            raise ValueError("workflow lease must allow heartbeat interval plus five seconds")
        return self

    webhook_keys: dict[UUID, dict[str, SecretStr]] = Field(default_factory=dict)

    @field_validator("webhook_keys")
    @classmethod
    def valid_webhook_keys(
        cls, tenants: dict[UUID, dict[str, SecretStr]]
    ) -> dict[UUID, dict[str, SecretStr]]:
        keys = [
            value.get_secret_value() for mapping in tenants.values() for value in mapping.values()
        ]
        if len(keys) != len(set(keys)) or any(
            not fullmatch(r"[A-Za-z0-9_.-]{1,64}", name)
            or not fullmatch(r"[A-Za-z0-9_-]{43,128}", secret.get_secret_value())
            for mapping in tenants.values()
            for name, secret in mapping.items()
        ):
            raise ValueError("Webhook keys must be distinct URL-safe secrets with valid key IDs")
        return tenants

    http_egress_hosts: dict[UUID, tuple[str, ...]] = Field(default_factory=dict)

    @field_validator("http_egress_hosts")
    @classmethod
    def valid_http_hosts(cls, rules: dict[UUID, tuple[str, ...]]) -> dict[UUID, tuple[str, ...]]:
        if any(
            len(hosts) > 100 or any(not HOSTNAME.fullmatch(host) for host in hosts)
            for hosts in rules.values()
        ):
            raise ValueError("HTTP egress rules require exact lowercase DNS names")
        return rules

    guardrail_search_per_minute: int = Field(default=60, ge=1, le=600)
    guardrail_generation_per_minute: int = Field(default=12, ge=1, le=600)
    guardrail_tool_dispatches_per_minute: int = Field(default=120, ge=1, le=600)
    guardrail_tool_allowlist: dict[UUID, tuple[str, ...]] = Field(default_factory=dict)

    @field_validator("guardrail_tool_allowlist")
    @classmethod
    def known_tools(cls, tenants: dict[UUID, tuple[str, ...]]) -> dict[UUID, tuple[str, ...]]:
        from app.modules.integrations.actions.contracts import ACTIONS

        allowed = {*ACTIONS, HTTP_READ}
        if any(
            len(set(items)) != len(items) or not set(items) <= allowed for items in tenants.values()
        ):
            raise ValueError("Tool allowlists require unique registered actions")
        return tenants

    oidc_enabled: bool = False
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: SecretStr | None = None
    oidc_authorization_endpoint: str = ""
    oidc_token_endpoint: str = ""
    oidc_jwks_uri: str = ""
    public_origin: str = "https://localhost:3000"
    auth_secret: SecretStr | None = None
    session_max_seconds: int = Field(default=28800, ge=60, le=28800)
    gmail_oauth_clients: dict[UUID, GmailClientSettings] = Field(default_factory=dict)
    integration_account_key: SecretStr | None = None
    vault_region: str = Field(default="", pattern=r"^(?:[a-z]{2}(?:-[a-z0-9]+)+-[0-9]+)?$")
    vault_kms_key_arn: str = ""
    vault_namespace: str = Field(default="agentforge", pattern=r"^[a-z][a-z0-9-]{0,62}$")

    litellm_origin: str = ""
    litellm_models: dict[ModelId, Model] = Field(default_factory=dict, max_length=32)
    inference_tenants: dict[UUID, TenantBudget] = Field(default_factory=dict)
    inference_cache_secret: SecretStr | None = None
    inference_optimization: dict[UUID, Optimization] = Field(default_factory=dict)
    knowledge_embedding_batch_items: int = Field(default=16, ge=1, le=16)
    knowledge_embedding_batch_bytes: int = Field(default=64000, ge=8000, le=128000)
    litellm_keys: dict[UUID, SecretStr] = Field(default_factory=dict)

    knowledge_bucket: str = ""
    knowledge_bucket_owner: str = ""
    knowledge_region: str = ""
    knowledge_kms_key: str = ""
    knowledge_scanner_host: str = ""
    knowledge_scanner_port: int = Field(default=3310, ge=1, le=65535)
    knowledge_embedding_model: str = ""
    knowledge_embedding_version: str = ""
    knowledge_embedding_response_model: str = ""
    knowledge_keys: dict[UUID, SecretStr] = Field(default_factory=dict)

    @model_validator(mode="after")
    def knowledge_configuration(self) -> "Settings":
        if self.knowledge_bucket and (
            not fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", self.knowledge_bucket)
            or not fullmatch(r"[0-9]{12}", self.knowledge_bucket_owner)
            or not fullmatch(r"[a-z]{2}(?:-[a-z0-9]+)+-[0-9]+", self.knowledge_region)
            or not fullmatch(
                rf"arn:aws(?:-[a-z]+)?:kms:{self.knowledge_region}:{self.knowledge_bucket_owner}:"
                r"key/(?:[0-9a-f-]{36}|mrk-[0-9a-f]{32})",
                self.knowledge_kms_key,
            )
            or not HOSTNAME.fullmatch(self.knowledge_scanner_host)
            or not self.litellm_origin
            or not fullmatch(r"[a-z][a-z0-9_.-]{0,63}", self.knowledge_embedding_model)
            or not fullmatch(r"[a-z][a-z0-9_.-]{0,63}", self.knowledge_embedding_version)
            or not fullmatch(r"[A-Za-z0-9_./:@-]{1,128}", self.knowledge_embedding_response_model)
        ):
            raise ValueError("Invalid knowledge storage, scanner or embedding configuration")
        keys = [secret.get_secret_value() for secret in self.knowledge_keys.values()]
        if bool(keys) and (
            not self.knowledge_bucket
            or len(set(keys)) != len(keys)
            or any(not fullmatch(r"[!-~]{12,512}", value) for value in keys)
            or set(keys).intersection(
                key.get_secret_value()
                for key in (*self.litellm_keys.values(), *self.generation_keys.values())
            )
        ):
            raise ValueError("Invalid knowledge embedding keys")
        return self

    generation_keys: dict[UUID, SecretStr] = Field(default_factory=dict)
    generation_requests_per_day: int = Field(default=12, ge=1, le=1000)
    generation_spend_microusd_per_day: int = Field(default=100_000, ge=1, le=100_000_000)

    @model_validator(mode="after")
    def generation_configuration(self) -> "Settings":
        values = {key.get_secret_value() for key in self.generation_keys.values()}
        if (
            len(values) != len(self.generation_keys)
            or not self.generation_keys.keys() <= self.inference_tenants.keys()
            or values.intersection(key.get_secret_value() for key in self.litellm_keys.values())
            or any(not fullmatch(r"[!-~]{12,512}", value) for value in values)
        ):
            raise ValueError("Invalid generation key configuration")
        return self

    evaluation_judge_keys: dict[UUID, SecretStr] = Field(default_factory=dict)
    evaluation_judge_requests_per_day: int = Field(default=12, ge=1, le=100)
    evaluation_judge_spend_microusd_per_day: int = Field(default=100_000, ge=1, le=100_000_000)

    @model_validator(mode="after")
    def evaluation_configuration(self) -> "Settings":
        secrets = [key.get_secret_value() for key in self.evaluation_judge_keys.values()]
        other = {
            key.get_secret_value()
            for mapping in (self.generation_keys, self.knowledge_keys, self.litellm_keys)
            for key in mapping.values()
        }
        if (
            len(secrets) != len(set(secrets))
            or not self.evaluation_judge_keys.keys() <= self.inference_tenants.keys()
            or other.intersection(secrets)
            or any(not fullmatch(r"[!-~]{12,512}", key) for key in secrets)
        ):
            raise ValueError("Invalid evaluation judge key configuration")
        return self

    @model_validator(mode="after")
    def inference_configuration(self) -> "Settings":
        if self.litellm_origin:
            origin = urlsplit(self.litellm_origin)
            if (
                origin.scheme != "https"
                or not origin.hostname
                or origin.username
                or origin.password
                or origin.path
                or origin.query
                or origin.fragment
                or not HOSTNAME.fullmatch(origin.hostname)
                or origin.port not in (None, 443)
            ):
                raise ValueError("LiteLLM requires a trusted HTTPS origin without a path")
        model_names = {model.proxy_alias for model in self.litellm_models.values()}
        distinct_keys = {key.get_secret_value() for key in self.litellm_keys.values()}
        if (
            (self.litellm_models or self.inference_tenants or self.litellm_keys)
            and not self.litellm_origin
            or len(model_names) != len(self.litellm_models)
            or len(distinct_keys) != len(self.litellm_keys)
            or any(
                not set(item.models) <= self.litellm_models.keys()
                for item in self.inference_tenants.values()
            )
            or any(
                org not in self.inference_tenants
                or not fullmatch(r"[!-~]{12,512}", key.get_secret_value())
                for org, key in self.litellm_keys.items()
            )
        ):
            raise ValueError("Invalid inference model, tenant or virtual key configuration")
        if self.inference_cache_secret is not None:
            cache_secret = self.inference_cache_secret.get_secret_value()
            if (
                len(cache_secret.encode()) < 32
                or cache_secret in distinct_keys
                or (
                    self.auth_secret is not None
                    and cache_secret == self.auth_secret.get_secret_value()
                )
            ):
                raise ValueError("Use a dedicated, high-entropy inference cache secret")
        for org, optimization in self.inference_optimization.items():
            tenant = self.inference_tenants.get(org)
            if tenant is None:
                raise ValueError("Inference optimization requires a configured tenant")
            for rule in optimization.routes:
                if not {rule.requested, rule.candidate} <= set(tenant.models):
                    raise ValueError("Routing requires two allowed models")
                primary, candidate = (
                    self.litellm_models[rule.requested],
                    self.litellm_models[rule.candidate],
                )
                if (
                    primary.routing_boundary is None
                    or primary.routing_boundary != candidate.routing_boundary
                ):
                    raise ValueError("Routed models require an identical deployment boundary")
        return self

    @model_validator(mode="after")
    def integration_configuration(self) -> "Settings":
        if bool(self.vault_region) != bool(self.vault_kms_key_arn) or (
            self.vault_kms_key_arn
            and not fullmatch(
                rf"arn:aws(?:-[a-z]+)?:kms:{self.vault_region}:[0-9]{{12}}:key/"
                r"(?:[0-9a-f-]{36}|mrk-[0-9a-f]{32})",
                self.vault_kms_key_arn,
            )
        ):
            raise ValueError("Vault requires its AWS region and a matching customer KMS key ARN")
        projects = [
            client.client_id.split("-", 1)[0] for client in self.gmail_oauth_clients.values()
        ]
        if self.gmail_oauth_clients and (
            not self.oidc_enabled
            or not self.vault_region
            or self.integration_account_key is None
            or len(self.integration_account_key.get_secret_value()) < 32
            or len(projects) != len(set(projects))
            or any(
                not 1 <= len(client.client_secret.get_secret_value()) <= 512
                for client in self.gmail_oauth_clients.values()
            )
        ):
            raise ValueError(
                "Gmail OAuth requires OIDC, the vault and a separate project per tenant"
            )
        return self

    @model_validator(mode="after")
    def identity_configuration(self) -> "Settings":
        if self.auth_secret is not None and len(self.auth_secret.get_secret_value()) < 32:
            raise ValueError("authentication secret must have at least 32 characters")
        origin = urlsplit(self.public_origin)
        if (
            origin.scheme != "https"
            or not origin.hostname
            or origin.username
            or origin.password
            or origin.path
            or origin.query
            or origin.fragment
        ):
            raise ValueError("public origin must be an HTTPS origin without a path")
        if self.oidc_enabled:
            if not self.oidc_client_id or not self.oidc_client_secret or not self.auth_secret:
                raise ValueError("OIDC requires client credentials and an authentication secret")
            for url in (
                self.oidc_issuer,
                self.oidc_authorization_endpoint,
                self.oidc_token_endpoint,
                self.oidc_jwks_uri,
            ):
                parsed = urlsplit(url)
                if (
                    parsed.scheme != "https"
                    or not parsed.hostname
                    or parsed.username
                    or parsed.password
                    or parsed.fragment
                    or parsed.query
                ):
                    raise ValueError("OIDC endpoints must be configured HTTPS URLs")
        return self

    @field_validator("database_url")
    @classmethod
    def postgres_only(cls, value: SecretStr) -> SecretStr:
        parsed = urlsplit(value.get_secret_value())
        if (
            parsed.scheme != "postgresql+psycopg"
            or not parsed.hostname
            or not parsed.path.strip("/")
        ):
            raise ValueError("database URL requires postgresql+psycopg, a host and database")
        return value

    @field_validator("redis_url")
    @classmethod
    def redis_only(cls, value: SecretStr) -> SecretStr:
        parsed = urlsplit(value.get_secret_value())
        if parsed.scheme not in {"redis", "rediss"} or not parsed.hostname:
            raise ValueError("Redis URL must use redis or rediss with a host")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
