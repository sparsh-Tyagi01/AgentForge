"""Pull-based SSE over committed PostgreSQL events with bounded connection use."""

import asyncio
import logging
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from uuid import UUID

from sqlalchemy import Engine, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse, StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from app.core.contracts import ErrorDetail, ErrorResponse
from app.modules.debugger.contracts import StreamError
from app.modules.debugger.service import EventPage, find_run, page
from app.modules.identity.models import Membership, User, UserSession
from app.modules.lifecycle.service import tenant_context

BATCH = 32
POLL_SECONDS = 1.0
HEARTBEAT_SECONDS = 10.0
STREAM_SECONDS = 60.0
SEND_TIMEOUT_SECONDS = 5.0
log = logging.getLogger("agentforge")


@dataclass(frozen=True)
class Subscription:
    organization_id: UUID
    run_id: UUID
    user_id: UUID
    session_id: UUID


class StreamBudget:
    """Local API-process cap. Spillover is handled by clients reconnecting."""

    def __init__(self, total: int = 64, per_org: int = 4, per_user: int = 2) -> None:
        self.limits = (total, per_org, per_user)
        self.active: dict[Subscription, int] = {}
        self.lock = Lock()

    def acquire(self, subscription: Subscription) -> bool:
        with self.lock:
            total = organization = user = 0
            for key, count in self.active.items():
                total += count
                if key.organization_id == subscription.organization_id:
                    organization += count
                    if key.user_id == subscription.user_id:
                        user += count
            if any(
                used >= limit
                for used, limit in zip((total, organization, user), self.limits, strict=True)
            ):
                return False
            self.active[subscription] = self.active.get(subscription, 0) + 1
            return True

    def release(self, subscription: Subscription) -> None:
        with self.lock:
            count = self.active[subscription]
            if count == 1:
                del self.active[subscription]
            else:
                self.active[subscription] = count - 1


def fetch(engine: Engine, subscription: Subscription, after: int) -> EventPage | StreamError:
    with Session(engine) as db:
        permitted = db.scalar(
            select(UserSession.id)
            .join(User, User.id == UserSession.user_id)
            .join(Membership, Membership.user_id == User.id)
            .where(
                UserSession.id == subscription.session_id,
                UserSession.user_id == subscription.user_id,
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > func.now(),
                User.active.is_(True),
                Membership.organization_id == subscription.organization_id,
            )
        )
        if permitted is None:
            return StreamError(code="ACCESS_REVOKED")
        tenant_context(db, subscription.organization_id)
        run = find_run(db, subscription.organization_id, subscription.run_id)
        if run is None:
            return StreamError(code="RUN_UNAVAILABLE")
        return page(db, run, after, BATCH)


async def events(
    engine: Engine, subscription: Subscription, after: int
) -> AsyncGenerator[str, None]:
    started = last_sent = monotonic()
    yield "retry: 1500\n\n"
    while monotonic() - started < STREAM_SECONDS:
        try:
            result = await run_in_threadpool(fetch, engine, subscription, after)
        except SQLAlchemyError:
            log.warning(
                "debugger_stream_database_unavailable", extra={"run_id": subscription.run_id}
            )
            result = StreamError(code="TEMPORARILY_UNAVAILABLE")
        if isinstance(result, StreamError):
            yield f"event: stream.error\ndata: {result.model_dump_json()}\n\n"
            return
        for event in result.data.events:
            yield f"id: {event.id}\nevent: {event.kind}\ndata: {event.model_dump_json()}\n\n"
            last_sent = monotonic()
            if last_sent - started >= STREAM_SECONDS:
                return
        after = result.last_sequence
        if result.data.has_more:
            continue
        if result.data.terminal:
            yield 'event: stream.end\ndata: {"reason":"TERMINAL"}\n\n'
            return
        if monotonic() - last_sent >= HEARTBEAT_SECONDS:
            yield ": heartbeat\n\n"
            last_sent = monotonic()
        await asyncio.sleep(POLL_SECONDS)


class BudgetedStream(StreamingResponse):
    def __init__(
        self,
        generator: AsyncGenerator[str, None],
        budget: StreamBudget,
        subscription: Subscription,
        request_id: str,
    ) -> None:
        super().__init__(
            generator,
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store, no-transform"},
        )
        self.generator = generator
        self.budget = budget
        self.subscription = subscription
        self.request_id = request_id

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self.budget.acquire(self.subscription):
            detail = ErrorDetail(
                code="http_error",
                message="Execution stream capacity reached",
                request_id=self.request_id,
            )
            await JSONResponse(
                ErrorResponse(error=detail).model_dump(),
                status_code=429,
                headers={"Retry-After": "5"},
            )(scope, receive, send)
            return

        async def bounded_send(message: Message) -> None:
            try:
                await asyncio.wait_for(send(message), timeout=SEND_TIMEOUT_SECONDS)
            except TimeoutError:
                raise ClientDisconnect from None

        try:
            await super().__call__(scope, receive, bounded_send)
        finally:
            self.budget.release(self.subscription)
            await self.generator.aclose()
