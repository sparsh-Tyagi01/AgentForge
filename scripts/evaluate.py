"""Run the portable component regression gate and emit a reproducible JSON report."""

import argparse
import json
from pathlib import Path

from app.modules.evaluations.contracts import EVALUATOR_VERSION, Dataset, WorkflowCase
from app.modules.evaluations.scoring import dataset_digest, gate, score_component, summarize

DEFAULT_DATASET = (
    Path(__file__).resolve().parents[1]
    / "packages/evaluation-datasets/component-regression.v1.json"
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    arguments = parser.parse_args()
    dataset = Dataset.model_validate_json(arguments.dataset.read_bytes())
    if any(isinstance(row, WorkflowCase) for row in dataset.cases):
        parser.error("Workflow cases require persisted terminal traces from the evaluator API")
    cases = [score_component(row) for row in dataset.cases if not isinstance(row, WorkflowCase)]
    metrics = summarize(cases)
    passed = gate(dataset, cases, metrics)
    print(
        json.dumps(
            {
                "report_version": 1,
                "dataset": dataset.name,
                "dataset_version": dataset.version,
                "dataset_digest": dataset_digest(dataset),
                "evaluator_version": EVALUATOR_VERSION,
                "graph_compiler_version": 1,
                "inference_prompt_version": 1,
                "provider_mode": "synthetic fixtures",
                "gate_passed": passed,
                "metrics": metrics.model_dump(mode="json"),
                "cases": [case.model_dump(mode="json") for case in cases],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
