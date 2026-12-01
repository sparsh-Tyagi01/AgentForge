"""Deterministic extraction, tenant ACL filtering and citation assembly."""

import unicodedata
from dataclasses import dataclass
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.knowledge.adapters import Rejected, vector_literal
from app.modules.knowledge.contracts import (
    CHUNK_OVERLAP,
    CHUNK_SIZE,
    MAX_BYTES,
    MAX_CHUNKS,
    Citation,
    Hit,
)
from app.modules.workflows.lifecycle_service import contains_secret_markers
from app.security.guardrails import model_text, reject_credentials


@dataclass(frozen=True)
class Chunk:
    text: str
    start: int
    end: int


def parse_text(data: bytes) -> str:
    if not data or len(data) > MAX_BYTES:
        raise Rejected("DOCUMENT_LIMIT")
    try:
        value = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise Rejected("INVALID_TEXT") from exc
    if any(unicodedata.category(c) == "Cc" and c not in "\r\n\t" for c in value):
        raise Rejected("INVALID_TEXT")
    value = unicodedata.normalize("NFC", value.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not value:
        raise Rejected("INVALID_TEXT")
    return value


def chunks(data: bytes) -> list[Chunk]:
    value = parse_text(data)
    try:
        reject_credentials(value)
        if contains_secret_markers({"text": value}):
            raise ValueError
    except ValueError as exc:
        raise Rejected("PROTECTED_CONTENT") from exc
    result: list[Chunk] = []
    start = 0
    while start < len(value):
        if len(result) >= MAX_CHUNKS:
            raise Rejected("DOCUMENT_LIMIT")
        end = min(len(value), start + CHUNK_SIZE)
        if end < len(value):
            split = value.rfind(" ", start + CHUNK_SIZE // 2, end)
            if split != -1:
                end = split + 1
        result.append(Chunk(value[start:end], start, end))
        if end == len(value):
            break
        start = end - CHUNK_OVERLAP
    return result


# The materialized candidate set is scoped to active members and document ACLs
# before any scoring or LIMIT. Explicit ID filters further restrict the set.
ACCESS = """
    d.organization_id = :org AND d.status = 'READY'
    AND (d.owner_id = :actor OR d.visibility = 'organization'
         OR d.readers ? CAST(:actor AS text))
    AND EXISTS (
        SELECT 1 FROM memberships m JOIN users u ON u.id = m.user_id
        WHERE m.organization_id = :org AND m.user_id = :actor AND u.active
    )
"""
RANK = text(f"""
    WITH visible AS MATERIALIZED (
        SELECT d.id, d.title, d.sha256, c.revision, c.ordinal, c.start_offset, c.end_offset,
               c.content, c.embedding
        FROM knowledge_documents d JOIN knowledge_chunks c
          ON c.organization_id = d.organization_id AND c.document_id = d.id
          AND c.revision = d.revision
        WHERE {ACCESS} AND c.model_id = :model
          AND (NOT :restricted OR d.id = ANY(CAST(:ids AS uuid[])))
    ), ranked AS (
        SELECT visible.*,
          embedding OPERATOR(public.<=>) CAST(:vector AS public.vector) AS distance,
          ts_rank_cd(to_tsvector('simple', content), plainto_tsquery('simple', :query)) AS lexical
        FROM visible
    )
    SELECT id, title, sha256, revision, ordinal, start_offset, end_offset, content
    FROM ranked
    WHERE distance <= 0.7 OR lexical > 0
    ORDER BY distance - 0.25 * lexical, id, ordinal
    LIMIT :limit
""")


def retrieve(
    db: Session,
    organization: UUID,
    actor: UUID,
    model: str,
    query: str,
    embedding: list[float],
    ids: list[UUID],
    limit: int,
) -> list[Hit]:
    rows = db.execute(
        RANK,
        {
            "org": organization,
            "actor": actor,
            "model": model,
            "query": query,
            "vector": vector_literal(embedding),
            "ids": ids,
            "restricted": bool(ids),
            "limit": limit,
        },
    ).mappings()
    return [
        Hit(
            text=row["content"],
            citation=Citation(
                document_id=row["id"],
                title=row["title"],
                index_revision=row["revision"],
                chunk=row["ordinal"],
                start=row["start_offset"],
                end=row["end_offset"],
                sha256=row["sha256"],
            ),
        )
        for row in rows
    ]


def distinct_evidence(hits: list[Hit]) -> list[Hit]:
    # Keep the first ranked citation for each identical redacted excerpt.
    unique: dict[str, Hit] = {}
    for hit in hits:
        unique.setdefault(model_text(hit.text), hit)
    return list(unique.values())


def evidence(hits: list[Hit]) -> list[JsonValue]:
    return [
        {"id": f"K{index}", "text": model_text(hit.text)} for index, hit in enumerate(hits, start=1)
    ]


def accessible(
    db: Session,
    organization: UUID,
    actor: UUID,
    document: UUID,
    revision: int | None = None,
) -> bool:
    return (
        db.scalar(
            text(
                f"SELECT d.id FROM knowledge_documents d WHERE {ACCESS} AND d.id = :document "
                "AND (CAST(:revision AS integer) IS NULL OR d.revision = :revision)"
            ),
            {"org": organization, "actor": actor, "document": document, "revision": revision},
        )
        is not None
    )
