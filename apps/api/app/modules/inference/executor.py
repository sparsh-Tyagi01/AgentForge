"""Execute a single reserved inference and settle accounting before returning output."""

import asyncio
from datetime import datetime

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.contracts import Contract
from app.modules.inference.accounting import Permit, settle
from app.modules.inference.client import LiteLLMProxy, Meter, content_of
from app.modules.inference.contracts import InferenceConfig, Outcome
from app.modules.inference.prompts import parse
from app.modules.lifecycle.service import tenant_context
from app.modules.nodes.contracts import Completed, NodeContext, NodeFault

REQUEST_TIMEOUT_SECONDS = 8


class InferenceExecutor:
    def __init__(self, engine: Engine, settings: Settings, permit: Permit) -> None:
        self.engine = engine
        self.settings = settings
        self.permit = permit
        self.used = False

    async def record(self, outcome: Outcome, usage: Meter | None = None) -> None:
        permit = self.permit

        def transaction() -> bool:
            with Session(self.engine) as db, db.begin():
                tenant_context(db, permit.organization_id)
                return settle(db, permit, outcome, usage)

        if not await asyncio.to_thread(transaction):
            raise NodeFault("INTERNAL_ERROR", reason_code="LLM_SETTLEMENT_REJECTED")

    async def execute(self, config: Contract, ctx: NodeContext, now: datetime) -> Completed:
        permit = self.permit
        if (
            self.used
            or permit.task == "agent"
            or not isinstance(config, InferenceConfig)
            or (permit.organization_id, permit.attempt_id, permit.model_id, permit.prompt_version)
            != (ctx.organization_id, ctx.attempt_id, config.model, config.prompt_version)
        ):
            raise NodeFault("UNAUTHORIZED")
        self.used = True
        try:
            async with asyncio.timeout(
                min(REQUEST_TIMEOUT_SECONDS, (ctx.deadline - now).total_seconds())
            ):
                result = await LiteLLMProxy(self.settings.litellm_origin).complete(
                    permit.model,
                    permit.prompt,
                    self.settings.litellm_keys[ctx.organization_id],
                )
        except TimeoutError:
            await self.record("TIMEOUT")
            raise NodeFault("TIMEOUT", retryable=True, reason_code="LLM_TIMEOUT") from None
        except NodeFault as error:
            failure: Outcome = "UNAVAILABLE"
            if error.error.code == "TIMEOUT":
                failure = "TIMEOUT"
            elif error.error.code == "HTTP_REJECTED":
                failure = "REJECTED"
            await self.record(failure)
            raise
        meter = result.usage
        if (
            meter.prompt_tokens > permit.model.max_input_tokens
            or meter.completion_tokens > permit.model.max_output_tokens
        ):
            await self.record("OVERRUN", meter)
            raise NodeFault("INVALID_OUTPUT", reason_code="LLM_METER_OVERRUN")
        try:
            output = parse(permit.task, permit.prompt, content_of(result))
        except (ValueError, RecursionError):
            await self.record("INVALID_OUTPUT", meter)
            raise NodeFault("INVALID_OUTPUT", reason_code="LLM_INVALID_JSON") from None
        await self.record("OK", meter)
        return Completed(outputs={"output": output})
