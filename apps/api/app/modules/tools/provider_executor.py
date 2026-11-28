"""Bridge an authorized provider permit to a single worker-side vault read and action."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime

from app.core.config import Settings
from app.core.contracts import Contract
from app.modules.integrations.actions.client import ProviderClient
from app.modules.integrations.actions.contracts import SPECS, ActionCredential
from app.modules.integrations.vault import MissingCredential, VaultUnavailable, aws_vault
from app.modules.nodes.contracts import Completed, NodeContext, NodeFault
from app.modules.tools.gateway import ProviderPermit
from app.modules.workflows.registry import GitHubConfig
from app.security.guardrails import model_data


@dataclass(slots=True)
class ProviderExecutor:
    permit: ProviderPermit
    settings: Settings
    used: bool = False

    async def execute(self, config: Contract, ctx: NodeContext, now: datetime) -> Completed:
        permit = self.permit
        if (
            self.used
            or (ctx.organization_id, ctx.attempt_id) != (permit.organization_id, permit.attempt_id)
            or not isinstance(config, GitHubConfig)
            or config.connection_id != str(permit.connection_id)
        ):
            raise NodeFault("UNAUTHORIZED")
        self.used = True
        settings = self.settings
        if not settings.vault_region or not settings.vault_kms_key_arn:
            raise NodeFault("UNAUTHORIZED")
        spec = SPECS[permit.tool]

        def read() -> ActionCredential:
            return aws_vault(
                settings.vault_region, settings.vault_namespace, settings.vault_kms_key_arn
            ).read_action(permit.organization_id, permit.connection_id)

        try:
            credential = await asyncio.to_thread(read)
        except MissingCredential:
            raise NodeFault("UNAUTHORIZED") from None
        except VaultUnavailable:
            raise NodeFault("HTTP_UNAVAILABLE", retryable=not spec.write) from None
        if (
            credential.provider != permit.binding.provider
            or credential.resource != permit.binding.resource
            or credential.recipient_domain != permit.binding.recipient_domain
            or set(credential.scopes) != set(permit.binding.scopes)
            or credential.expires_at <= datetime.now(UTC)
        ):
            raise NodeFault("UNAUTHORIZED")
        result = await ProviderClient().execute(permit.tool, permit.arguments, credential)
        try:
            safe = model_data(result)
        except (ValueError, RecursionError) as exc:
            raise NodeFault("HTTP_INVALID_RESPONSE" if spec.write else "INVALID_OUTPUT") from exc
        return Completed(outputs={"output": safe})
