from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from app.modules.identity.routes import IdempotencyKey, audit
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import Trigger
from app.modules.runs.admission import execution_plan, validate_event
from app.modules.runs.orchestrator import database_now
from app.modules.triggers.contracts import (
    ManualEvent,
    TriggerCreate,
    TriggerEnabled,
    TriggerOutput,
    TriggerReceipt,
)
from app.modules.triggers.service import (
    accept,
    find_trigger,
    hash_key,
    lock_organization,
    next_fire,
    receipt,
    run_as,
    trigger_query,
    webhook_key,
)
from app.modules.triggers.signatures import MAX_WEBHOOK_BYTES, verify
from app.modules.workflows.lifecycle_routes import (
    LIMIT,
    MUTATION,
    OFFSET,
    Editor,
    Publisher,
    Reader,
    WorkflowJSONRoute,
    load_version,
    load_workflow,
    lookup_key,
    operation,
    save_key,
)
from app.modules.workflows.lifecycle_service import digest_payload
from app.modules.workflows.schemas import MAX_BODY_BYTES
from app.security.egress import decode_json
from app.security.identity import DB, auth_settings

router = APIRouter(tags=["triggers"], route_class=WorkflowJSONRoute, max_body_size=MAX_BODY_BYTES)
WORKFLOW_TRIGGERS = "/organizations/{organization_id}/workflows/{workflow_id}/triggers"
TRIGGERS = "/organizations/{organization_id}/triggers"


def output(row: Trigger) -> TriggerOutput:
    return TriggerOutput.model_validate(
        {
            **{name: getattr(row, name) for name in TriggerOutput.model_fields if name != "key_id"},
            "key_id": row.webhook_key_id,
        }
    )


@router.get(
    WORKFLOW_TRIGGERS, response_model=tuple[TriggerOutput, ...], operation_id="listTriggers"
)
def list_triggers(
    workflow_id: UUID, access: Reader, db: DB, limit: LIMIT = 50, offset: OFFSET = 0
) -> tuple[TriggerOutput, ...]:
    load_workflow(db, access, workflow_id)
    return tuple(
        output(row)
        for row in db.scalars(
            trigger_query(access.organization_id)
            .where(Trigger.workflow_id == workflow_id)
            .order_by(Trigger.created_at, Trigger.id)
            .limit(limit)
            .offset(offset)
        )
    )


@router.post(
    WORKFLOW_TRIGGERS,
    response_model=TriggerOutput,
    status_code=201,
    operation_id="createTrigger",
    dependencies=MUTATION,
)
def create(
    workflow_id: UUID,
    body: TriggerCreate,
    key: IdempotencyKey,
    access: Publisher,
    db: DB,
    request: Request,
) -> TriggerOutput:
    workflow = load_workflow(db, access, workflow_id, lock=True)
    scope = operation("trigger", access, workflow_id)
    digest = digest_payload(body.model_dump(mode="json"))
    existing = lookup_key(db, access, scope, key, digest)
    if existing is not None:
        saved = find_trigger(db, access.organization_id, existing)
        if saved is None or saved.workflow_id != workflow_id:
            raise HTTPException(404)
        return output(saved)
    if workflow.archived_at is not None:
        raise HTTPException(409)
    version = load_version(db, access, workflow_id, body.version_id)
    settings = auth_settings(request)
    execution_plan(db, access, settings, version, f"{body.type}.trigger")
    if (
        body.key_id is not None
        and db.scalar(
            trigger_query(access.organization_id).where(Trigger.webhook_key_id == body.key_id)
        )
        is not None
    ):
        raise HTTPException(409)
    row = Trigger(
        organization_id=access.organization_id,
        workflow_id=workflow_id,
        version_id=version.id,
        configured_by=access.actor.id,
        webhook_key_id=body.key_id,
        **body.model_dump(exclude={"version_id", "key_id"}),
    )
    if row.type == "webhook" and webhook_key(settings, row) is None:
        raise HTTPException(422)
    if row.type == "cron":
        try:
            due = next_fire(row, database_now(db))
        except ValueError as exc:
            raise HTTPException(422) from exc
        row.next_fire_at = due if row.enabled else None
    db.add(row)
    db.flush()
    save_key(db, access, scope, key, digest, row.id)
    audit(db, access.actor, "trigger.created", row.id, access.organization_id, {"kind": row.type})
    return output(row)


@router.put(
    TRIGGERS + "/{trigger_id}/enabled",
    response_model=TriggerOutput,
    dependencies=MUTATION,
    operation_id="setTriggerEnabled",
)
def enabled(
    trigger_id: UUID,
    body: TriggerEnabled,
    access: Publisher,
    db: DB,
    request: Request,
) -> TriggerOutput:
    row = find_trigger(db, access.organization_id, trigger_id, lock=True)
    if row is None:
        raise HTTPException(404)
    if row.enabled != body.enabled:
        if body.enabled:
            if load_workflow(db, access, row.workflow_id).archived_at is not None:
                raise HTTPException(409)
            if row.type in {"webhook", "cron"}:
                run_as(db, row)
            if row.type == "webhook" and webhook_key(auth_settings(request), row) is None:
                raise HTTPException(422)
        row.enabled = body.enabled
        row.next_fire_at = (
            next_fire(row, database_now(db)) if body.enabled and row.type == "cron" else None
        )
        row.cursor_jsonb = {}
        audit(
            db,
            access.actor,
            "trigger.enabled" if body.enabled else "trigger.disabled",
            row.id,
            access.organization_id,
        )
    return output(row)


@router.post(
    TRIGGERS + "/{trigger_id}/fire",
    status_code=202,
    response_model=TriggerReceipt,
    dependencies=MUTATION,
    operation_id="fireManualTrigger",
)
def fire_manual(
    trigger_id: UUID,
    body: ManualEvent,
    key: IdempotencyKey,
    access: Editor,
    db: DB,
    request: Request,
) -> TriggerReceipt:
    trigger = find_trigger(db, access.organization_id, trigger_id, lock=True)
    if trigger is None or trigger.type != "manual":
        raise HTTPException(404)
    validate_event(db, body.event)
    return receipt(
        accept(
            db,
            auth_settings(request),
            trigger,
            body.event,
            hash_key(f"manual:{access.actor.id}:{key}"),
            digest_payload(body.event),
            database_now(db),
            actor=access,
        )
    )


async def raw_body(request: Request) -> bytes:
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/json"
    ):
        raise HTTPException(415)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_WEBHOOK_BYTES:
            raise HTTPException(413)
        body.extend(chunk)
    return bytes(body)


HOOK_HEADERS = ("X-AgentForge-Timestamp", "X-AgentForge-Event-ID", "X-AgentForge-Signature")


@router.post(
    "/hooks/{organization_id}/{trigger_id}",
    status_code=202,
    response_model=TriggerReceipt,
    operation_id="acceptSignedWebhook",
    openapi_extra={
        "parameters": [
            {"name": name, "in": "header", "required": True, "schema": {"type": "string"}}
            for name in HOOK_HEADERS
        ],
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {"type": "object"}}},
        },
    },
)
def webhook(
    organization_id: UUID,
    trigger_id: UUID,
    request: Request,
    db: DB,
    raw: Annotated[bytes, Depends(raw_body)],
) -> TriggerReceipt:
    values = [request.headers.getlist(name) for name in HOOK_HEADERS]
    if any(len(items) != 1 for items in values):
        raise HTTPException(401)
    timestamp, event_id, signature = (items[0] for items in values)
    tenant_context(db, organization_id)
    trigger = find_trigger(db, organization_id, trigger_id)
    settings = auth_settings(request)
    if trigger is None or trigger.type != "webhook":
        raise HTTPException(401)
    key = webhook_key(settings, trigger)
    if key is None or not verify(
        key, organization_id, trigger_id, timestamp, event_id, signature, raw, database_now(db)
    ):
        raise HTTPException(401)
    try:
        event = decode_json(raw)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422) from exc
    if not isinstance(event, dict):
        raise HTTPException(422)
    validate_event(db, event)
    if not lock_organization(db, organization_id):
        raise HTTPException(401)
    trigger = find_trigger(db, organization_id, trigger_id, lock=True)
    at = database_now(db)
    if trigger is None or not verify(
        key, organization_id, trigger_id, timestamp, event_id, signature, raw, at
    ):
        raise HTTPException(401)
    return receipt(
        accept(db, settings, trigger, event, hash_key(event_id), sha256(raw).hexdigest(), at)
    )
