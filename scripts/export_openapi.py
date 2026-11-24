"""Generate the public API contract without connecting to infrastructure."""

import json
from pathlib import Path

from app.main import create_app
from app.modules.nodes.contracts import NodeContext, NodeResult
from app.modules.workflows.schemas import WorkflowV1
from pydantic import TypeAdapter

root = Path(__file__).resolve().parents[1]
(root / "docs/api/openapi.json").write_text(
    json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n"
)

(root / "packages/workflow-schemas/workflow-v1.schema.json").write_text(
    json.dumps(WorkflowV1.model_json_schema(), indent=2, sort_keys=True) + "\n"
)

node_refs, node_definitions = TypeAdapter.json_schemas(
    [
        ("context", "validation", TypeAdapter(NodeContext)),
        ("result", "serialization", TypeAdapter(NodeResult)),
    ]
)
(root / "packages/workflow-schemas/node-sdk-v1.schema.json").write_text(
    json.dumps(
        {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "additionalProperties": False,
            "required": ["context", "result"],
            "properties": {label: schema for (label, _mode), schema in node_refs.items()},
            **node_definitions,
        },
        indent=2,
        sort_keys=True,
    )
    + "\n"
)
