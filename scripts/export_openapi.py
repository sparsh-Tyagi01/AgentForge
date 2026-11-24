"""Generate the public API contract without connecting to infrastructure."""

import json
from pathlib import Path

from app.main import create_app
from app.modules.workflows.schemas import WorkflowV1

root = Path(__file__).resolve().parents[1]
(root / "docs/api/openapi.json").write_text(
    json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n"
)

(root / "packages/workflow-schemas/workflow-v1.schema.json").write_text(
    json.dumps(WorkflowV1.model_json_schema(), indent=2, sort_keys=True) + "\n"
)
