from hashlib import sha256
from hmac import compare_digest
from hmac import digest as hmac_digest
from re import fullmatch
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import TypeAdapter, ValidationError

from app.modules.identity.routes import IdempotencyKey, audit
from app.modules.integrations.actions.bindings import active_binding
from app.modules.integrations.actions.contracts import Pull, Repo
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
from app.modules.workflows.registry import GITHUB_INGRESS, GitHubConfig
from app.modules.workflows.schemas import MAX_BODY_BYTES, WorkflowV1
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
    github_connection = None
    selected_entry = f"{body.type}.trigger"
    if body.type == "webhook":
        graph = WorkflowV1.model_validate(version.graph_jsonb)
        github = next(
            (node for node in graph.nodes if (node.type, node.version) == GITHUB_INGRESS), None
        )
        if github is not None:
            github_connection = UUID(GitHubConfig.model_validate(github.config).connection_id)
            selected_entry = GITHUB_INGRESS[0]
    execution_plan(db, access, settings, version, selected_entry)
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
        connection_id=github_connection,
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
    if trigger is None or trigger.type != "webhook" or trigger.connection_id is not None:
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


@router.post(
    "/hooks/github/{organization_id}/{trigger_id}",
    status_code=202,
    response_model=TriggerReceipt,
    operation_id="acceptGitHubPullRequest",
    responses={204: {"description": "Verified GitHub ping"}},
    openapi_extra={
        "parameters": [
            {"name": name, "in": "header", "required": True, "schema": {"type": "string"}}
            for name in ("X-Hub-Signature-256", "X-GitHub-Event", "X-GitHub-Delivery")
        ],
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {"type": "object"},
                }
            },
        },
    },
)
def github_webhook(
    organization_id: UUID,
    trigger_id: UUID,
    request: Request,
    db: DB,
    raw: Annotated[bytes, Depends(raw_body)],
) -> TriggerReceipt | Response:
    values = [
        request.headers.getlist(key)
        for key in ("X-Hub-Signature-256", "X-GitHub-Event", "X-GitHub-Delivery")
    ]
    if any(len(items) != 1 for items in values):
        raise HTTPException(401)
    signature, event_type, delivery = (items[0] for items in values)
    if not fullmatch(r"sha256=[a-f0-9]{64}", signature) or not fullmatch(
        r"[0-9a-fA-F-]{36}", delivery
    ):
        raise HTTPException(401)
    tenant_context(db, organization_id)
    settings = auth_settings(request)
    trigger = find_trigger(db, organization_id, trigger_id)
    if trigger is None or trigger.type != "webhook" or trigger.connection_id is None:
        raise HTTPException(401)
    key = webhook_key(settings, trigger)
    if key is None or not compare_digest(
        signature[7:], hmac_digest(key.encode(), raw, "sha256").hex()
    ):
        raise HTTPException(401)
    if event_type not in {"pull_request", "ping"}:
        raise HTTPException(422)
    try:
        body = decode_json(raw)
        if not isinstance(body, dict):
            raise ValueError
        repository = body.get("repository")
        if not isinstance(repository, dict):
            raise ValueError
        name = repository.get("full_name")
        if not isinstance(name, str):
            raise ValueError
        repo = TypeAdapter(Repo).validate_python(name.lower(), strict=True)
        event = None
        if event_type == "pull_request":
            number, pull = body.get("number"), body.get("pull_request")
            if (
                not isinstance(pull, dict)
                or type(number) is not int
                or type(pull.get("number")) is not int
                or pull.get("number") != number
                or body.get("action")
                not in ("opened", "reopened", "synchronize", "ready_for_review")
            ):
                raise ValueError
            event = Pull(repository=repo, number=number)
    except (ValidationError, ValueError, RecursionError):
        raise HTTPException(422) from None
    if not lock_organization(db, organization_id):
        raise HTTPException(401)
    trigger = find_trigger(db, organization_id, trigger_id, lock=True)
    if trigger is None or trigger.connection_id is None:
        raise HTTPException(401)
    binding = active_binding(
        db,
        organization_id,
        trigger.connection_id,
        ("pull_requests:read",),
        "github",
        settings.vault_namespace,
    )
    if binding is None or binding.resource != repo:
        raise HTTPException(403)
    if event is None:
        return Response(status_code=204)
    body_hash = sha256(raw).hexdigest()
    # GitHub signs the body, not the delivery header. Key replay protection on signed bytes.
    return receipt(
        accept(
            db,
            settings,
            trigger,
            event.model_dump(mode="json"),
            hash_key("github:" + body_hash),
            body_hash,
            database_now(db),
            verified_github=True,
        )
    )
