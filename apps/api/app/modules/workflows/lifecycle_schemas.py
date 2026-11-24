from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, field_validator

from app.core.contracts import Contract
from app.modules.persistence.models import JsonObject
from app.modules.workflows.schemas import (
    MAX_EDGES,
    MAX_NODES,
    CompilationResult,
    EdgeV1,
    Identifier,
    NodeV1,
    SettingsV1,
    WorkflowV1,
)

Revision = Annotated[int, Field(ge=1, le=2147483647)]


class DraftDocument(Contract):
    schema_version: Literal[1]
    workflow_id: Identifier | None = None
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    nodes: tuple[NodeV1, ...] = Field(max_length=MAX_NODES, strict=False)
    edges: tuple[EdgeV1, ...] = Field(max_length=MAX_EDGES, strict=False)
    settings: SettingsV1 = Field(default_factory=SettingsV1)

    @field_validator("schema_version", mode="before")
    @classmethod
    def integer_version(cls, value: object) -> object:
        return WorkflowV1.integer_version(value)


class RevisionRequest(Contract):
    expected_revision: Revision


class UpdateDraft(RevisionRequest):
    draft: DraftDocument


class ArchiveRequest(RevisionRequest):
    archived: bool


class RollbackRequest(RevisionRequest):
    version_id: Annotated[UUID, Field(strict=False)]


class WorkflowSummary(Contract):
    id: UUID
    name: str
    draft_revision: Revision
    created_at: datetime
    archived_at: datetime | None


class WorkflowDetail(WorkflowSummary):
    draft: DraftDocument


class WorkflowPage(Contract):
    items: tuple[WorkflowSummary, ...]
    next_offset: int | None


class VersionSummary(Contract):
    id: UUID
    workflow_id: UUID
    version_number: int
    schema_version: Literal[1]
    graph_hash: str
    published_at: datetime


class VersionDetail(VersionSummary):
    graph: JsonObject


class VersionPage(Contract):
    items: tuple[VersionSummary, ...]
    next_offset: int | None


class PortableDocument(Contract):
    format_version: Literal[1]
    draft: DraftDocument

    @field_validator("format_version", mode="before")
    @classmethod
    def integer_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("Format version must be an integer")
        return value


class ExportResult(PortableDocument):
    stripped_count: int = Field(default=0, ge=0)


class ImportResult(WorkflowDetail):
    stripped_count: int


class PublishRejected(Contract):
    validation: CompilationResult


class Change(Contract):
    operation: Literal["add", "remove", "replace"]
    path: str


class VersionDiff(Contract):
    from_version_id: UUID
    to_version_id: UUID
    changes: tuple[Change, ...]
    truncated: bool
