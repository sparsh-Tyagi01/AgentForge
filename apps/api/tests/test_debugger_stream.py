import asyncio
import json
import logging
from uuid import uuid4

import pytest
from app.core.logging import JsonFormatter
from app.modules.debugger.service import cursor_for, parse_cursor
from app.modules.debugger.stream import BudgetedStream, StreamBudget, Subscription
from starlette.requests import ClientDisconnect

ASGI_SCOPE = {"type": "http", "asgi": {"spec_version": "2.4"}}


def subscription(*, org=None, user=None):
    return Subscription(org or uuid4(), uuid4(), user or uuid4(), uuid4())


def test_cursor_is_versioned_scoped_and_bounded():
    run = uuid4()
    assert parse_cursor(run, None) == 0
    assert parse_cursor(run, cursor_for(run, 122)) == 122
    for bad in ("", cursor_for(uuid4(), 1), cursor_for(run, 2**63), cursor_for(run, 0)):
        with pytest.raises(ValueError, match="Invalid execution cursor"):
            parse_cursor(run, bad)


def test_stream_connection_budget_is_scoped_and_reusable():
    first = subscription()
    second = subscription(org=first.organization_id, user=first.user_id)
    third = subscription(org=first.organization_id)
    foreign = subscription()
    budget = StreamBudget(total=2, per_org=1, per_user=1)
    assert budget.acquire(first)
    assert not budget.acquire(second)
    assert not budget.acquire(third)
    assert budget.acquire(foreign)
    assert not budget.acquire(subscription())
    budget.release(first)
    assert budget.acquire(second)
    budget.release(second)
    budget.release(foreign)
    assert not budget.active


def test_slow_transport_times_out_and_releases_slot(monkeypatch):
    monkeypatch.setattr("app.modules.debugger.stream.SEND_TIMEOUT_SECONDS", 0.02)
    budget = StreamBudget(total=1)
    sub = subscription()
    closed = []

    async def generator():
        try:
            yield "data: safe\n\n"
            pytest.fail("Slow client should prevent further upstream reads")
        finally:
            closed.append(True)

    async def receive():
        pytest.fail("ASGI 2.4 send loop does not need receive")

    async def slow_send(message):
        if message["type"] == "http.response.body":
            await asyncio.sleep(60)

    response = BudgetedStream(generator(), budget, sub, str(uuid4()))
    with pytest.raises(ClientDisconnect):
        asyncio.run(response(ASGI_SCOPE, receive, slow_send))
    assert closed == [True] and not budget.active


def test_budget_rejection_returns_safe_429_without_polling():
    budget = StreamBudget(total=1)
    sub = subscription()
    assert budget.acquire(sub)
    frames = []

    async def generator():
        pytest.fail("No database events should be loaded at capacity")
        yield ""

    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        frames.append(message)

    response = BudgetedStream(generator(), budget, sub, str(uuid4()))
    asyncio.run(response(ASGI_SCOPE, receive, send))
    budget.release(sub)
    assert frames[0]["status"] == 429
    assert json.loads(frames[1]["body"])["error"]["message"] == "Execution stream capacity reached"


def test_new_log_fields_accept_only_opaque_identifiers():
    run, correlation = uuid4(), uuid4()
    record = logging.LogRecord("agentforge", logging.INFO, "", 0, "attempt", (), None)
    record.run_id = run
    record.correlation_id = correlation
    record.attempt_id = "private@example.test"
    record.provider_response = "password=private"
    text = JsonFormatter().format(record)
    assert str(run) in text and str(correlation) in text
    assert "private" not in text
