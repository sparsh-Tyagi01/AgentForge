"""Typed document, citation, retrieval and private memory contracts."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, field_validator

from app.core.contracts import Contract

MAX_BYTES = 128 * 1024
MAX_CHUNKS = 64
VECTOR_SIZE = 384
CHUNK_SIZE = 1000
CHUNK_OVERLAP = 150
MAX_PROMPT_HITS = 3
Visibility = Literal["private", "organization"]
Media = Literal["text/plain", "text/markdown"]
DocumentStatus = Literal[
    "AWAITING_UPLOAD",
    "QUEUED",
    "INDEXING",
    "READY",
    "REJECTED",
    "FAILED",
    "DELETE_PENDING",
    "DELETING",
    "DELETE_FAILED",
    "DELETED",
]
Id = Annotated[UUID, Field(strict=False)]
Hash = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
SafeText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class ACL(Contract):
    visibility: Visibility = "private"
    readers: list[Id] = Field(default_factory=list, max_length=32)

    @field_validator("readers")
    @classmethod
    def unique(cls, users: list[UUID]) -> list[UUID]:
        if len(set(users)) != len(users):
            raise ValueError("Duplicate readers")
        return users


class CreateDocument(ACL):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    media_type: Media
    size: int = Field(ge=1, le=MAX_BYTES)
    sha256: Hash


class Document(ACL):
    id: UUID
    title: str
    media_type: Media
    size: int
    sha256: Hash
    status: DocumentStatus
    revision: int
    created_at: datetime
    error_code: str | None


class Search(Contract):
    query: SafeText
    limit: int = Field(default=5, ge=1, le=10)
    document_ids: list[Id] = Field(default_factory=list, max_length=16)


class Citation(Contract):
    document_id: Id
    title: str
    source_version: Literal[1] = 1
    index_revision: int
    chunk: int
    start: int
    end: int
    sha256: Hash


class Hit(Contract):
    text: str
    citation: Citation


class GroundedAnswer(Contract):
    summary: str
    citations: list[Citation] = Field(min_length=1, max_length=3)


class ThreadWrite(Contract):
    expected_revision: int = Field(ge=0, le=2147483646)
    messages: list[SafeText] = Field(max_length=16)


class Thread(Contract):
    id: UUID
    revision: int
    messages: list[str]
    expires_at: datetime
