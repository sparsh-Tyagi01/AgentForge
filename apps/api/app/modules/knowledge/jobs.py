"""Persistent ingestion and deletion queue. External work runs outside transactions."""

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from time import sleep
from uuid import UUID, uuid4

from sqlalchemy import Engine, cast, delete, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.observability import runtime
from app.modules.identity.models import Organization
from app.modules.knowledge.adapters import (
    Dependencies,
    DependencyUnavailable,
    Rejected,
    checksum,
    object_key,
    production,
    vector_literal,
)
from app.modules.knowledge.service import Chunk, chunks
from app.modules.lifecycle.service import tenant_context
from app.modules.persistence.models import (
    KnowledgeAnswer,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeThread,
)
from app.modules.runs.orchestrator import database_now
from app.security.guardrails import model_text

log = logging.getLogger("agentforge")
MAX_ATTEMPTS = 3
LEASE = timedelta(seconds=90)


@dataclass(frozen=True)
class Job:
    id: UUID
    organization: UUID
    lease: UUID
    revision: int
    version: str | None
    sha256: str
    size: int
    deleting: bool


def purge_index(db: Session, org: UUID, document: UUID) -> None:
    db.execute(
        delete(KnowledgeChunk).where(
            KnowledgeChunk.organization_id == org,
            KnowledgeChunk.document_id == document,
        )
    )

    db.execute(
        delete(KnowledgeAnswer).where(
            KnowledgeAnswer.organization_id == org,
            cast(KnowledgeAnswer.sources, JSONB).contains([{"document_id": str(document)}]),
        )
    )


def claim(db: Session, org: UUID) -> Job | None:
    tenant_context(db, org)
    at = database_now(db)
    row = db.scalar(
        select(KnowledgeDocument)
        .where(
            KnowledgeDocument.organization_id == org,
            KnowledgeDocument.due_at <= at,
            KnowledgeDocument.status.in_(
                (
                    "AWAITING_UPLOAD",
                    "QUEUED",
                    "INDEXING",
                    "DELETE_PENDING",
                    "DELETING",
                )
            ),
        )
        .order_by(KnowledgeDocument.due_at, KnowledgeDocument.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if row is None:
        return None
    deleting = row.status in {"AWAITING_UPLOAD", "DELETE_PENDING", "DELETING"}
    if row.attempts >= MAX_ATTEMPTS:
        row.status = "DELETE_FAILED" if deleting else "FAILED"
        row.error_code = "LEASE_EXHAUSTED"
        row.due_at = None
        row.lease = None
        return None
    lease = uuid4()
    row.status = "DELETING" if deleting else "INDEXING"
    row.lease = lease
    row.attempts += 1
    row.due_at = at + LEASE
    return Job(row.id, org, lease, row.revision, row.object_version, row.sha256, row.size, deleting)


def embedding_batches(
    pieces: list[Chunk],
    max_items: int,
    max_bytes: int,
) -> Iterator[tuple[list[Chunk], list[str]]]:
    batch: list[Chunk] = []
    protected: list[str] = []
    size = 0
    for piece in pieces:
        try:
            text = model_text(piece.text)
        except ValueError as exc:
            raise Rejected("PROTECTED_CONTENT") from exc
        length = len(text.encode())
        if not text or len(text) > 2000 or length > max_bytes:
            raise Rejected("PROTECTED_CONTENT")
        if batch and (len(batch) == max_items or size + length > max_bytes):
            yield batch, protected
            batch, protected, size = [], [], 0
        batch.append(piece)
        protected.append(text)
        size += length
    if batch:
        yield batch, protected


def index(
    deps: Dependencies,
    job: Job,
    active: Callable[[], bool],
    *,
    max_items: int = 16,
    max_bytes: int = 64000,
) -> list[tuple[Chunk, str]]:
    if job.version is None:
        raise Rejected("MISSING_ORIGINAL")
    data = deps.store.read(object_key(job.organization, job.id), job.version)
    if len(data) != job.size or checksum(data) != job.sha256:
        raise Rejected("ORIGINAL_MISMATCH")
    if not active():
        raise DependencyUnavailable("Ingestion lease lost")
    deps.scanner.scan(data)
    pieces = chunks(data)
    indexed: list[tuple[Chunk, str]] = []
    for batch, protected in embedding_batches(pieces, max_items, max_bytes):
        if not active():
            raise DependencyUnavailable("Ingestion lease lost")
        unique = list(dict.fromkeys(protected))
        vectors = deps.embedder.embed(job.organization, unique)
        try:
            encoded = {
                item: vector_literal(vector) for item, vector in zip(unique, vectors, strict=True)
            }
            indexed.extend(
                (piece, encoded[item]) for piece, item in zip(batch, protected, strict=True)
            )
        except ValueError as exc:
            raise DependencyUnavailable("Invalid embedding response") from exc
    return indexed


def finish(
    db: Session,
    job: Job,
    model: str,
    indexed: list[tuple[Chunk, str]],
    error: str | None,
    retryable: bool,
) -> bool:
    tenant_context(db, job.organization)
    at = database_now(db)
    row = db.scalar(
        select(KnowledgeDocument)
        .where(
            KnowledgeDocument.organization_id == job.organization,
            KnowledgeDocument.id == job.id,
            KnowledgeDocument.lease == job.lease,
            KnowledgeDocument.revision == job.revision,
            KnowledgeDocument.due_at > at,
            KnowledgeDocument.status == ("DELETING" if job.deleting else "INDEXING"),
        )
        .with_for_update()
    )
    if row is None:
        return False
    row.lease = None
    row.due_at = None
    row.error_code = error
    if error is not None:
        if retryable and row.attempts < MAX_ATTEMPTS:
            row.status = "DELETE_PENDING" if job.deleting else "QUEUED"
            row.due_at = at + timedelta(seconds=10 * 2 ** (row.attempts - 1) + job.id.int % 5)
        else:
            row.status = "DELETE_FAILED" if job.deleting else "FAILED" if retryable else "REJECTED"
        return True
    purge_index(db, job.organization, job.id)
    if job.deleting:
        row.status = "DELETED"
        row.object_version = None
        row.readers = []
        row.title = "Deleted document"
    else:
        db.add_all(
            [
                KnowledgeChunk(
                    organization_id=job.organization,
                    document_id=job.id,
                    revision=job.revision,
                    ordinal=index,
                    start_offset=chunk.start,
                    end_offset=chunk.end,
                    content=chunk.text,
                    model_id=model,
                    embedding=vector,
                )
                for index, (chunk, vector) in enumerate(indexed)
            ]
        )
        row.status = "READY"
    return True


def active_lease(engine: Engine, job: Job) -> bool:
    with Session(engine) as db, db.begin():
        tenant_context(db, job.organization)
        return (
            db.scalar(
                select(KnowledgeDocument.id).where(
                    KnowledgeDocument.organization_id == job.organization,
                    KnowledgeDocument.id == job.id,
                    KnowledgeDocument.lease == job.lease,
                    KnowledgeDocument.due_at > database_now(db),
                )
            )
            is not None
        )


def run_one(
    engine: Engine,
    org: UUID,
    deps: Dependencies,
    model: str,
    *,
    max_items: int = 16,
    max_bytes: int = 64000,
) -> bool:
    with Session(engine) as db, db.begin():
        job = claim(db, org)
    if job is None:
        return False
    error = None
    retry = False
    indexed: list[tuple[Chunk, str]] = []
    try:
        if job.deleting:
            deps.store.delete(object_key(job.organization, job.id), job.version)
        else:
            indexed = index(
                deps,
                job,
                lambda: active_lease(engine, job),
                max_items=max_items,
                max_bytes=max_bytes,
            )
    except Rejected as exc:
        error = str(exc)
    except DependencyUnavailable:
        error, retry = "DEPENDENCY_UNAVAILABLE", True
    with Session(engine) as db, db.begin():
        committed = finish(db, job, model, indexed, error, retry)
    log.info(
        "knowledge_job_finished" if committed else "knowledge_job_superseded",
        extra={
            "organization_id": org,
            "document_id": job.id,
            "error_code": error,
            "committed": committed,
        },
    )
    return True


def purge_expired_threads(db: Session, org: UUID) -> None:
    tenant_context(db, org)
    due = (
        select(KnowledgeThread.id)
        .where(
            KnowledgeThread.organization_id == org,
            KnowledgeThread.expires_at <= database_now(db),
        )
        .order_by(KnowledgeThread.expires_at)
        .limit(100)
        .with_for_update(skip_locked=True)
    )
    db.execute(
        delete(KnowledgeThread).where(
            KnowledgeThread.organization_id == org,
            KnowledgeThread.id.in_(due),
        )
    )


def run_forever(engine: Engine, settings: Settings, deps: Dependencies | None) -> None:
    cursor: UUID | None = None
    while True:
        worked = False
        try:
            with Session(engine) as db:
                query = select(Organization.id).order_by(Organization.id).limit(100)
                if cursor is not None:
                    query = query.where(Organization.id > cursor)
                organizations = list(db.scalars(query))
        except SQLAlchemyError:
            log.error("knowledge_database_unavailable")
            sleep(2)
            continue
        for org in organizations:
            try:
                with Session(engine) as db, db.begin():
                    purge_expired_threads(db, org)
                if deps is not None:
                    worked = (
                        run_one(
                            engine,
                            org,
                            deps,
                            settings.knowledge_embedding_version,
                            max_items=settings.knowledge_embedding_batch_items,
                            max_bytes=settings.knowledge_embedding_batch_bytes,
                        )
                        or worked
                    )
            except SQLAlchemyError:
                log.error("knowledge_job_transaction_failed", extra={"organization_id": org})
        cursor = organizations[-1] if len(organizations) == 100 else None
        if cursor is None:
            sleep(0.1 if worked else 2)


def main() -> None:
    from app.workers.celery_app import workflow_engine

    configure_logging()
    settings = get_settings()
    runtime.configure(settings, "knowledge")
    run_forever(
        workflow_engine(), settings, production(settings) if settings.knowledge_bucket else None
    )


if __name__ == "__main__":
    main()
