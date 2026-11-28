"""Authenticated document acquisition, retrieval and private thread memory."""

from datetime import timedelta
from typing import Annotated, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, Body, HTTPException, Query, Request, Response
from sqlalchemy import cast as sql_cast
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement

from app.core.config import Settings
from app.core.contracts import ErrorResponse
from app.modules.agents.contracts import Checkpoint
from app.modules.identity.models import Membership, User
from app.modules.identity.routes import IdempotencyKey, audit
from app.modules.knowledge.adapters import (
    Dependencies,
    DependencyUnavailable,
    ObjectConflict,
    Rejected,
    checksum,
    object_key,
    production,
)
from app.modules.knowledge.contracts import (
    ACL,
    MAX_BYTES,
    Citation,
    CreateDocument,
    Document,
    GroundedAnswer,
    Hit,
    Search,
    Thread,
    ThreadWrite,
)
from app.modules.knowledge.jobs import purge_index
from app.modules.knowledge.service import accessible, parse_text, retrieve
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import (
    AgentCheckpoint,
    KnowledgeAnswer,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeThread,
)
from app.modules.persistence.validation import validate_credential_free
from app.modules.runs.orchestrator import database_now
from app.modules.workflows.lifecycle_routes import (
    MUTATION,
    Access,
    Editor,
    Reader,
    WorkflowJSONRoute,
    lookup_key,
    operation,
    save_key,
)
from app.modules.workflows.lifecycle_service import contains_secret_markers, digest_payload
from app.security.guardrails import model_text
from app.security.identity import DB, auth_settings
from app.security.quota import admit_rate

router = APIRouter(
    prefix="/organizations/{organization_id}/knowledge",
    tags=["knowledge"],
    route_class=WorkflowJSONRoute,
    max_body_size=MAX_BYTES,
)
THREAD_TTL = timedelta(days=30)


def capabilities(request: Request, org: UUID) -> tuple[Settings, Dependencies]:
    settings = auth_settings(request)
    if org not in settings.knowledge_keys:
        raise HTTPException(503)
    deps = cast(Dependencies | None, request.app.state.knowledge_dependencies)
    if deps is None:
        deps = production(settings)
        request.app.state.knowledge_dependencies = deps
    return settings, deps


def acl_filter(actor: UUID) -> ColumnElement[bool]:
    return or_(
        KnowledgeDocument.owner_id == actor,
        KnowledgeDocument.visibility == "organization",
        sql_cast(KnowledgeDocument.readers, JSONB).has_key(str(actor)),
    )


def check_acl(db: Session, org: UUID, acl: ACL) -> None:
    if not acl.readers:
        return
    count = db.scalar(
        select(func.count())
        .select_from(Membership)
        .join(User)
        .where(
            Membership.organization_id == org,
            Membership.user_id.in_(acl.readers),
            User.active,
        )
    )
    if count != len(acl.readers):
        raise HTTPException(422)


def protected(value: str) -> None:
    try:
        validate_credential_free(value)
        if contains_secret_markers({"value": value}) or "\x00" in value:
            raise ValueError
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422) from exc


def view(row: KnowledgeDocument, *, expose_acl: bool = True) -> Document:
    payload = {key: getattr(row, key) for key in Document.model_fields}
    if not expose_acl:
        payload["readers"] = []
    return Document.model_validate(payload)


def load_document(
    db: Session, access: Access, doc: UUID, *, mutate: bool = False
) -> KnowledgeDocument:
    scope = KnowledgeDocument.owner_id == access.actor.id if mutate else acl_filter(access.actor.id)
    query = select(KnowledgeDocument).where(
        KnowledgeDocument.organization_id == access.organization_id,
        KnowledgeDocument.id == doc,
        scope,
    )
    row = db.scalar(query.with_for_update() if mutate else query)
    if row is None or row.status.startswith("DELET") and row.owner_id != access.actor.id:
        raise HTTPException(404)
    return row


@router.post(
    "/documents", status_code=201, dependencies=MUTATION, operation_id="reserveKnowledgeDocument"
)
def reserve_file(
    body: CreateDocument, access: Editor, db: DB, request: Request, key: IdempotencyKey
) -> Document:
    org = access.organization_id
    if org not in auth_settings(request).knowledge_keys:
        raise HTTPException(503)
    protected(body.title)
    check_acl(db, org, body)
    digest = digest_payload(body.model_dump(mode="json"))
    existing = db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.organization_id == org,
            KnowledgeDocument.owner_id == access.actor.id,
            KnowledgeDocument.request_key == key,
        )
    )
    if existing is not None:
        if digest != existing.request_digest:
            raise HTTPException(409)
        return view(existing)
    count = db.scalar(
        select(func.count())
        .select_from(KnowledgeDocument)
        .where(
            KnowledgeDocument.organization_id == org,
            KnowledgeDocument.status != "DELETED",
        )
    )
    if count is not None and count >= 250:
        raise HTTPException(429)
    row = KnowledgeDocument(
        id=uuid4(),
        organization_id=org,
        owner_id=access.actor.id,
        request_key=key,
        request_digest=digest,
        title=body.title,
        size=body.size,
        sha256=body.sha256,
        media_type=body.media_type,
        visibility=body.visibility,
        readers=[str(user) for user in body.readers],
        revision=1,
        attempts=0,
        status="AWAITING_UPLOAD",
        due_at=database_now(db) + timedelta(hours=24),
    )
    db.add(row)
    db.flush()
    audit(db, access.actor, "knowledge.document_reserved", row.id, org)
    return view(row)


@router.put(
    "/documents/{document_id}/content",
    status_code=202,
    dependencies=MUTATION,
    operation_id="uploadKnowledgeOriginal",
    responses={413: {"model": ErrorResponse}, 415: {"model": ErrorResponse}},
)
def upload(
    document_id: UUID,
    body: Annotated[bytes, Body(media_type="application/octet-stream")],
    access: Editor,
    db: DB,
    request: Request,
) -> Document:
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/octet-stream":
        raise HTTPException(415)
    row = load_document(db, access, document_id, mutate=True)
    if len(body) != row.size or checksum(body) != row.sha256:
        raise HTTPException(422)
    if row.status != "AWAITING_UPLOAD":
        if row.object_version is not None and row.status in {
            "QUEUED",
            "INDEXING",
            "READY",
            "REJECTED",
            "FAILED",
        }:
            return view(row)
        raise HTTPException(409)
    if row.due_at is None or row.due_at <= database_now(db):
        raise HTTPException(409)
    try:
        parse_text(body)
    except Rejected as exc:
        raise HTTPException(422) from exc
    _, deps = capabilities(request, row.organization_id)
    try:
        row.object_version = deps.store.put(
            object_key(row.organization_id, row.id), body, row.sha256
        )
    except DependencyUnavailable as exc:
        raise HTTPException(503) from exc
    except ObjectConflict as exc:
        raise HTTPException(409) from exc
    row.status, row.due_at = "QUEUED", database_now(db)
    audit(db, access.actor, "knowledge.document_uploaded", row.id, row.organization_id)
    return view(row)


@router.get("/documents", operation_id="listKnowledgeDocuments")
def documents(
    access: Reader, db: DB, limit: Annotated[int, Query(ge=1, le=100)] = 30
) -> list[Document]:
    return [
        view(row, expose_acl=row.owner_id == access.actor.id)
        for row in db.scalars(
            select(KnowledgeDocument)
            .where(
                KnowledgeDocument.organization_id == access.organization_id,
                KnowledgeDocument.status != "DELETED",
                or_(
                    KnowledgeDocument.owner_id == access.actor.id,
                    ~KnowledgeDocument.status.startswith("DELET"),
                ),
                acl_filter(access.actor.id),
            )
            .order_by(KnowledgeDocument.created_at.desc(), KnowledgeDocument.id)
            .limit(limit)
        )
    ]


@router.get("/documents/{document_id}", operation_id="readKnowledgeDocument")
def read_document(document_id: UUID, access: Reader, db: DB) -> Document:
    row = load_document(db, access, document_id)
    return view(row, expose_acl=row.owner_id == access.actor.id)


@router.get(
    "/documents/{document_id}/citations/{revision}/{ordinal}",
    operation_id="readKnowledgeCitation",
)
def citation(document_id: UUID, revision: int, ordinal: int, access: Reader, db: DB) -> Hit:
    doc = load_document(db, access, document_id)
    if doc.status != "READY" or doc.revision != revision or not 0 <= ordinal < 64:
        raise HTTPException(404)
    row = db.scalar(
        select(KnowledgeChunk).where(
            KnowledgeChunk.organization_id == doc.organization_id,
            KnowledgeChunk.document_id == doc.id,
            KnowledgeChunk.revision == revision,
            KnowledgeChunk.ordinal == ordinal,
        )
    )
    if row is None:
        raise HTTPException(404)
    return Hit(
        text=row.content,
        citation=Citation(
            document_id=doc.id,
            title=doc.title,
            index_revision=revision,
            chunk=ordinal,
            start=row.start_offset,
            end=row.end_offset,
            sha256=doc.sha256,
        ),
    )


@router.get(
    "/runs/{run_id}/answers/{node_run_id}",
    operation_id="readGroundedKnowledgeAnswer",
)
def answer(run_id: UUID, node_run_id: UUID, access: Reader, db: DB) -> GroundedAnswer:
    checkpoint = db.scalar(
        select(AgentCheckpoint).where(
            AgentCheckpoint.organization_id == access.organization_id,
            AgentCheckpoint.run_id == run_id,
            AgentCheckpoint.id == node_run_id,
        )
    )
    stored = db.scalar(
        select(KnowledgeAnswer).where(
            KnowledgeAnswer.organization_id == access.organization_id,
            KnowledgeAnswer.run_id == run_id,
            KnowledgeAnswer.id == node_run_id,
        )
    )
    if checkpoint is None or stored is None:
        raise HTTPException(404)
    state = Checkpoint.model_validate(checkpoint.state_jsonb)
    sources = [Citation.model_validate(source) for source in stored.sources]
    if (
        state.phase != "done"
        or not state.grounded
        or not sources
        or any(
            not accessible(
                db,
                access.organization_id,
                access.actor.id,
                source.document_id,
                source.index_revision,
            )
            for source in sources
        )
    ):
        raise HTTPException(404)
    return GroundedAnswer.model_validate(stored.answer_jsonb)


@router.put(
    "/documents/{document_id}/acl", dependencies=MUTATION, operation_id="updateKnowledgeACL"
)
def change_acl(document_id: UUID, body: ACL, access: Editor, db: DB) -> Document:
    row = load_document(db, access, document_id, mutate=True)
    if row.status.startswith("DELET"):
        raise HTTPException(409)
    check_acl(db, row.organization_id, body)
    row.visibility, row.readers = body.visibility, [str(reader) for reader in body.readers]
    audit(db, access.actor, "knowledge.acl_updated", row.id, row.organization_id)
    return view(row)


@router.post(
    "/documents/{document_id}/reindex",
    status_code=202,
    dependencies=MUTATION,
    operation_id="reindexKnowledgeDocument",
)
def reindex(
    document_id: UUID,
    access: Editor,
    db: DB,
    request: Request,
    key: IdempotencyKey,
) -> Document:
    row = load_document(db, access, document_id, mutate=True)
    if row.organization_id not in auth_settings(request).knowledge_keys:
        raise HTTPException(503)
    scope = operation("knowledge.reindex", access, document_id)
    digest = digest_payload({"document_id": str(document_id)})
    if lookup_key(db, access, scope, key, digest) is not None:
        return view(row)
    if row.status in {"QUEUED", "INDEXING"}:
        save_key(db, access, scope, key, digest, row.id)
        return view(row)
    if row.status not in {"READY", "FAILED"} or row.revision >= 2147483647:
        raise HTTPException(409)
    purge_index(db, row.organization_id, row.id)
    row.status, row.due_at = "QUEUED", database_now(db)
    row.revision += 1
    row.attempts, row.error_code = 0, None
    save_key(db, access, scope, key, digest, row.id)
    audit(db, access.actor, "knowledge.reindex_requested", row.id, row.organization_id)
    return view(row)


@router.delete(
    "/documents/{document_id}",
    status_code=202,
    dependencies=MUTATION,
    operation_id="deleteKnowledgeDocument",
)
def remove(document_id: UUID, access: Editor, db: DB) -> Document:
    row = load_document(db, access, document_id, mutate=True)
    if row.status in {"DELETE_PENDING", "DELETING", "DELETED"}:
        return view(row)
    purge_index(db, row.organization_id, row.id)
    row.status, row.due_at = "DELETE_PENDING", database_now(db)
    row.attempts, row.error_code, row.lease = 0, None, None
    audit(db, access.actor, "knowledge.deletion_requested", row.id, row.organization_id)
    return view(row)


@router.post(
    "/search",
    dependencies=MUTATION,
    operation_id="searchKnowledge",
    responses={429: {"model": ErrorResponse}},
)
def search(body: Search, access: Reader, db: DB, request: Request) -> list[Hit]:
    protected(body.query)
    try:
        query = model_text(body.query)
    except ValueError as exc:
        raise HTTPException(422) from exc
    org = access.organization_id
    settings = auth_settings(request)
    if org not in settings.knowledge_keys:
        raise HTTPException(503)
    if not query.strip():
        raise HTTPException(422)
    if not admit_rate(db, org, "knowledge_search", settings.guardrail_search_per_minute):
        raise HTTPException(429)
    db.commit()
    # Scope and active membership are checked again immediately before scoring.
    tenant_context(db, org)
    _, deps = capabilities(request, org)
    try:
        (vector,) = deps.embedder.embed(org, [query])
        return retrieve(
            db,
            org,
            access.actor.id,
            settings.knowledge_embedding_version,
            query,
            vector,
            body.document_ids,
            body.limit,
        )
    except (DependencyUnavailable, ValueError) as exc:
        raise HTTPException(503) from exc


def thread_view(row: KnowledgeThread) -> Thread:
    return Thread(
        id=row.id, revision=row.revision, messages=row.messages, expires_at=row.expires_at
    )


def load_thread(db: Session, access: Access, thread: UUID, lock: bool = False) -> KnowledgeThread:
    query = select(KnowledgeThread).where(
        KnowledgeThread.organization_id == access.organization_id,
        KnowledgeThread.owner_id == access.actor.id,
        KnowledgeThread.id == thread,
        KnowledgeThread.expires_at > database_now(db),
    )
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404)
    return row


@router.post(
    "/threads", status_code=201, dependencies=MUTATION, operation_id="createKnowledgeThread"
)
def new_thread(body: ThreadWrite, access: Reader, db: DB, key: IdempotencyKey) -> Thread:
    if body.expected_revision != 0:
        raise HTTPException(409)
    # Same lock ordering as identity writes and other tenant quotas.
    from app.modules.inference.accounting import lock_org

    lock_org(db, access.organization_id)
    for message in body.messages:
        protected(message)
    digest = digest_payload(body.model_dump(mode="json"))
    operation_id = operation("knowledge.thread.create", access)
    existing = lookup_key(db, access, operation_id, key, digest)
    if existing is not None:
        return thread_view(load_thread(db, access, existing))
    at = database_now(db)
    count = db.scalar(
        select(func.count())
        .select_from(KnowledgeThread)
        .where(
            KnowledgeThread.organization_id == access.organization_id,
            KnowledgeThread.owner_id == access.actor.id,
            KnowledgeThread.expires_at > at,
        )
    )
    if count is not None and count >= 100:
        raise HTTPException(429)
    row = KnowledgeThread(
        id=uuid4(),
        organization_id=access.organization_id,
        owner_id=access.actor.id,
        revision=1,
        messages=body.messages,
        expires_at=at + THREAD_TTL,
    )
    db.add(row)
    db.flush()
    save_key(db, access, operation_id, key, digest, row.id)
    audit(db, access.actor, "knowledge.thread_created", row.id, access.organization_id)
    return thread_view(row)


@router.get("/threads/{thread_id}", operation_id="readKnowledgeThread")
def read_thread(thread_id: UUID, access: Reader, db: DB) -> Thread:
    return thread_view(load_thread(db, access, thread_id))


@router.put("/threads/{thread_id}", dependencies=MUTATION, operation_id="updateKnowledgeThread")
def update_thread(thread_id: UUID, body: ThreadWrite, access: Reader, db: DB) -> Thread:
    row = load_thread(db, access, thread_id, lock=True)
    if row.revision != body.expected_revision:
        raise HTTPException(409)
    for message in body.messages:
        protected(message)
    row.messages = body.messages
    row.revision += 1
    row.expires_at = database_now(db) + THREAD_TTL
    audit(db, access.actor, "knowledge.thread_updated", row.id, access.organization_id)
    return thread_view(row)


@router.delete(
    "/threads/{thread_id}",
    status_code=204,
    dependencies=MUTATION,
    operation_id="deleteKnowledgeThread",
)
def delete_thread(thread_id: UUID, access: Reader, db: DB) -> Response:
    row = load_thread(db, access, thread_id, lock=True)
    db.delete(row)
    audit(db, access.actor, "knowledge.thread_deleted", row.id, access.organization_id)
    return Response(status_code=204)
