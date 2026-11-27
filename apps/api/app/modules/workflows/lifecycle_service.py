"""Snapshot, portability and bounded diff helpers for the workflow lifecycle."""

import hashlib
import json
import re
from typing import cast
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException
from pydantic import JsonValue

from app.modules.persistence.models import JsonObject, Workflow, WorkflowVersion
from app.modules.persistence.validation import (
    CREDENTIAL_PATTERN,
    SENSITIVE_KEYS,
    validate_credential_free,
)
from app.modules.workflows.lifecycle_schemas import (
    Change,
    DraftDocument,
    VersionDetail,
    VersionSummary,
    WorkflowDetail,
    WorkflowSummary,
)
from app.modules.workflows.schemas import MAX_BODY_BYTES

_PRIVATE_KEYS = SENSITIVE_KEYS | {
    "connection_id",
    "knowledge_documents",
    "credential_ref",
    "secret_ref",
    "credentials",
    "secrets",
    "cookie",
    "set_cookie",
    "token",
    "webhook_secret",
}


def normalized_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


PORTABLE_EXCLUDED = frozenset(map(normalized_key, _PRIVATE_KEYS))
DRAFT_EXCLUDED = PORTABLE_EXCLUDED - {"connectionid", "knowledgedocuments"}
HTTP_URL = re.compile(r"""https?://[^\s<>"']+""", re.I)
SECRET_REFERENCE = re.compile(r"secret://|arn:[^:]+:secretsmanager:|artifact://", re.I)


def safe_json(value: JsonObject) -> str:
    """Validate persisted JSON without depending on PostgreSQL encoding errors."""
    validate_credential_free(value)
    pending: list[JsonValue] = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item)
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, str) and "\x00" in item:
            raise ValueError("JSON contains a null character")
    encoded = json.dumps(
        value, allow_nan=False, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    if len(encoded.encode("utf-8")) > MAX_BODY_BYTES:
        raise ValueError("Workflow document exceeds the storage limit")
    return encoded


def checked_draft(draft: DraftDocument, workflow_id: UUID) -> JsonObject:
    graph = draft.model_dump(mode="json")
    graph["workflow_id"] = "wf_" + workflow_id.hex
    try:
        safe_json(graph)
        # Export/import remove these bindings, while authenticated draft writes may
        # retain connection UUIDs and ordinary HTTPS destinations.
        if contains_secret_markers(graph):
            raise ValueError("Workflow contains a credential or credential reference")
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422) from exc
    return graph


def read_draft(workflow: Workflow) -> DraftDocument:
    # Stage 03 reserved empty drafts and partial envelopes. Normalize only on read.
    fields: JsonObject = {
        "schema_version": 1,
        "nodes": [],
        "edges": [],
        **workflow.draft_jsonb,
        "workflow_id": "wf_" + workflow.id.hex,
        "name": workflow.name,
    }
    try:
        safe_json(fields)
        return DraftDocument.model_validate(fields)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(409) from exc


def workflow_summary(workflow: Workflow) -> WorkflowSummary:
    return WorkflowSummary(
        id=workflow.id,
        name=workflow.name,
        draft_revision=workflow.draft_revision,
        created_at=workflow.created_at,
        archived_at=workflow.archived_at,
    )


def workflow_detail(workflow: Workflow) -> WorkflowDetail:
    return WorkflowDetail(**workflow_summary(workflow).model_dump(), draft=read_draft(workflow))


def version_summary(version: WorkflowVersion) -> VersionSummary:
    return VersionSummary(
        id=version.id,
        workflow_id=version.workflow_id,
        version_number=version.version_number,
        schema_version=1,
        graph_hash=version.graph_hash,
        published_at=version.published_at,
    )


def version_detail(version: WorkflowVersion) -> VersionDetail:
    return VersionDetail(**version_summary(version).model_dump(), graph=version.graph_jsonb)


def digest_payload(value: JsonObject) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def sensitive_literal(value: str) -> bool:
    if CREDENTIAL_PATTERN.search(value) or SECRET_REFERENCE.search(value):
        return True
    for match in HTTP_URL.finditer(value):
        try:
            url = urlsplit(match.group(0))
        except ValueError:
            return True
        if url.username is not None or url.query or url.fragment:
            return True
    return False


def contains_secret_markers(value: JsonValue) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = normalized_key(key)
            if (
                normalized in DRAFT_EXCLUDED
                or sensitive_literal(key)
                or contains_secret_markers(item)
            ):
                return True
    if isinstance(value, list):
        return any(map(contains_secret_markers, value))
    return isinstance(value, str) and sensitive_literal(value)


def make_portable(draft: DraftDocument) -> tuple[DraftDocument, int]:
    count, visited = 0, 0

    def scrub(value: JsonValue, depth: int = 0) -> JsonValue:
        nonlocal count, visited
        visited += 1
        if depth > 64 or visited > 10000:
            raise ValueError("Portable workflow exceeds structural limits")
        if isinstance(value, dict):
            clean: JsonObject = {}
            for key, item in value.items():
                normalized = normalized_key(key)
                if normalized in PORTABLE_EXCLUDED or sensitive_literal(key):
                    count += 1
                else:
                    clean[key] = scrub(item, depth + 1)
            return clean
        if isinstance(value, list):
            return [scrub(item, depth + 1) for item in value]
        if isinstance(value, str) and sensitive_literal(value):
            count += 1
            return None
        return value

    try:
        data = draft.model_dump(mode="json")
        data.pop("workflow_id", None)
        for node in data["nodes"]:
            # Even a public hostname can disclose infrastructure or encode a tenant binding.
            if node["type"] == "http.request" and "url" in node["config"]:
                node["config"].pop("url")
                count += 1
        sanitized = cast(JsonObject, scrub(data))
        safe_json(sanitized)
        return DraftDocument.model_validate(sanitized), count
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422) from exc


def diff_graphs(before: JsonObject, after: JsonObject) -> tuple[tuple[Change, ...], bool]:
    """Return JSON Pointer changes without copying graph values into a diff response."""
    changes: list[Change] = []
    pending: list[tuple[str, JsonValue, JsonValue]] = [("", before, after)]
    limit = 256

    def pointer(path: str, key: str) -> str:
        return path + "/" + key.replace("~", "~0").replace("/", "~1")

    while pending and len(changes) <= limit:
        path, left, right = pending.pop()
        if isinstance(left, dict) and isinstance(right, dict):
            for key in sorted(left.keys() | right.keys()):
                if len(path) + len(key) > 512 or sensitive_literal(key):
                    if key not in left or key not in right or left.get(key) != right.get(key):
                        changes.append(Change(operation="replace", path=path))
                    if len(changes) > limit:
                        break
                    continue
                child = pointer(path, key)
                if key not in left:
                    changes.append(Change(operation="add", path=child))
                elif key not in right:
                    changes.append(Change(operation="remove", path=child))
                else:
                    pending.append((child, left[key], right[key]))
                if len(changes) > limit:
                    break
        elif isinstance(left, list) and isinstance(right, list):
            count = max(len(left), len(right))
            for index in range(count):
                child = pointer(path, str(index))
                if index >= len(left):
                    changes.append(Change(operation="add", path=child))
                elif index >= len(right):
                    changes.append(Change(operation="remove", path=child))
                else:
                    pending.append((child, left[index], right[index]))
                if len(changes) > limit:
                    break
        elif type(left) is not type(right) or json.dumps(left, sort_keys=True) != json.dumps(
            right, sort_keys=True
        ):
            # Arrays are atomic to preserve declaration order and bound response size.
            changes.append(Change(operation="replace", path=path))
    return tuple(changes[:limit]), len(changes) > limit
