from uuid import uuid4

import pytest
from app.modules.workflows.lifecycle_schemas import DraftDocument, ExportResult
from app.modules.workflows.lifecycle_service import checked_draft, diff_graphs, make_portable
from fastapi import HTTPException
from pydantic import ValidationError
from test_workflow_compiler import entry, node


@pytest.mark.parametrize(
    "value",
    ["secret://tenant/path", "https://example.com/?key=raw", "\x00", "\ud800", float("nan")],
)
def test_draft_storage_rejects_unsafe_values(value):
    graph = entry()
    graph["nodes"].append(node("value", "data.constant", value=value))
    with pytest.raises(HTTPException) as caught:
        checked_draft(DraftDocument.model_validate(graph), uuid4())
    assert caught.value.status_code == 422


def test_portability_strips_credential_like_keys_and_values():
    graph = entry()
    graph["nodes"].append(
        node(
            "value",
            "data.constant",
            value={
                "APIKey": "opaque",
                "nested": [
                    "embedded https://user:secret@example.net/a",
                    "secret://managed",
                    "safe",
                ],
                "ghp_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa": "opaque",
            },
        )
    )
    safe, count = make_portable(DraftDocument.model_validate(graph))
    assert safe.workflow_id is None
    assert safe.nodes[1].config == {"value": {"nested": [None, None, "safe"]}}
    assert count == 4


@pytest.mark.parametrize("version", [True, "1", 2])
def test_portable_format_version_is_strict(version):
    with pytest.raises(ValidationError):
        ExportResult.model_validate({"format_version": version, "draft": entry()})


def test_diff_distinguishes_json_types_and_escapes_pointers():
    changes, truncated = diff_graphs(
        {"a/~": {"values": [True, 2]}}, {"a/~": {"values": [1, 2, "private"]}}
    )
    found = {(item.operation, item.path) for item in changes}
    assert found == {("replace", "/a~1~0/values/0"), ("add", "/a~1~0/values/2")}
    assert not truncated and "private" not in str(changes)


def test_diff_bounds_output():
    changes, truncated = diff_graphs({}, {f"key{i}": i for i in range(300)})
    assert len(changes) == 256 and truncated
