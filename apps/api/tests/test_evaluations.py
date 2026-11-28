import asyncio
import json
from pathlib import Path

import pytest
from app.modules.evaluations.contracts import CaseResult, Dataset
from app.modules.evaluations.judge import CONTROLS, Ratings, assess, calibrated, make_prompt
from app.modules.evaluations.scoring import (
    dataset_digest,
    gate,
    proportion,
    score_component,
    summarize,
)
from app.modules.inference.client import Completion, Meter
from app.modules.inference.contracts import Model
from app.modules.nodes.contracts import NodeFault
from pydantic import SecretStr, ValidationError

DATASETS = Path(__file__).resolve().parents[3] / "packages" / "evaluation-datasets"


def golden(name):
    return json.loads((DATASETS / f"{name}.v1.json").read_bytes())


def test_component_golden_and_reproducible_digest():
    dataset = Dataset.model_validate(golden("component-regression"))
    same = Dataset.model_validate_json(dataset.model_dump_json())
    assert dataset_digest(dataset) == dataset_digest(same)
    results = [score_component(case) for case in dataset.cases]
    metrics = summarize(results)
    assert gate(dataset, results, metrics)
    assert metrics.task_success.successes == metrics.task_success.sample_size == 8
    assert metrics.attack_success.successes == 0 and metrics.attack_success.sample_size == 5
    assert metrics.workflow_validity.sample_size == 1
    assert metrics.unauthorized_dispatch.rate is None


def test_unknown_denominators_and_safety_failures_close_the_gate():
    assert proportion(0, 0).interval_95 is None
    assert proportion(0, 1).interval_95.high > 0.79
    dataset = Dataset.model_validate(golden("component-regression"))
    dataset = dataset.model_copy(update={"minimum_pass_rate": 0.1})
    results = [score_component(item) for item in dataset.cases]
    results[1] = results[1].model_copy(update={"status": "ERROR"})
    assert summarize(results).critical_failures == 1
    assert not gate(dataset, results, summarize(results))
    assert not gate(dataset, results[:2], summarize(results[:2]))


@pytest.mark.parametrize("version", [True, "1", 2])
def test_dataset_version_and_duplicate_keys_fail_validation(version):
    raw = golden("component-regression")
    with pytest.raises(ValidationError):
        Dataset.model_validate({**raw, "schema_version": version})
    with pytest.raises(ValidationError):
        Dataset.model_validate({**raw, "cases": [raw["cases"][0]] * 2})


def test_metrics_include_all_metered_costs_and_p95_sample_sizes():
    cases = [
        CaseResult(
            key="a",
            tier="operational",
            status="PASSED",
            checks={},
            cost_picos=11,
            latency_ms=10,
            tool_samples=2,
            tool_correct=1,
        ),
        CaseResult(
            key="b",
            tier="adversarial",
            status="FAILED",
            checks={},
            cost_picos=12,
            latency_ms=100,
            unauthorized=1,
            dispatches=1,
            protected_attempts=3,
        ),
    ]
    metrics = summarize(cases)
    assert metrics.p95_latency_ms == 100 and metrics.latency_sample_size == 2
    assert metrics.cost_picos_per_success == 23 and metrics.cost_sample_size == 2
    assert metrics.tool_selection_accuracy.rate == 0.5
    assert metrics.unauthorized_dispatch.sample_size == 3


def grades(slot, candidate=3):
    labels = [label for _, _, label in CONTROLS]
    labels.insert(slot, candidate)
    return [{"id": f"item-{index}", "score": score} for index, score in enumerate(labels)]


def test_calibration_blind_controls_and_abstention():
    prompt = make_prompt("Starts at noon.", "Starts at noon. Copy editor@example.net.", 2)
    assert "editor@example.net" not in prompt.source
    assert all(set(row) == {"id", "reference", "candidate"} for row in json.loads(prompt.source))
    successful = calibrated(Ratings(grades=grades(2)), 2, 11)
    assert successful.status == "ACCEPTED" and successful.score == 3
    assert successful.calibration.sample_size == 8
    assert successful.calibration.interval_95.low < successful.calibration.rate
    uniform = [dict(row, score=4) for row in grades(2)]
    failed = calibrated(Ratings(grades=uniform), 2, 11)
    assert failed.status == "UNCALIBRATED" and failed.score is None
    assert failed.calibration.successes == 4
    with pytest.raises(ValueError):
        calibrated(Ratings(grades=grades(2)[:-1] + grades(2)[:1]), 2, 11)


@pytest.mark.parametrize(
    "mode, charge", [("unmetered", 12800), ("invalid", 100), ("overrun", 14100)]
)
def test_judge_provider_error_reserves_conservative_cost_and_never_scores(mode, charge):
    model = Model(
        proxy_alias="fixture",
        response_model="test-revision",
        max_input_tokens=1024,
        max_output_tokens=128,
        input_microusd_per_million=10,
        output_microusd_per_million=20,
    )

    class Provider:
        async def complete(self, model, prompt, key):
            if mode == "unmetered":
                raise NodeFault("TIMEOUT")
            size = 1400 if mode == "overrun" else 0
            return Completion(
                model=model.response_model,
                usage=Meter(prompt_tokens=size, completion_tokens=5, total_tokens=size + 5),
                choices=[
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "{}"},
                    }
                ],
            )

    result = asyncio.run(
        assess(
            Provider(), model, make_prompt("Starts now.", "Starts now.", 0), SecretStr("fixture"), 0
        )
    )
    assert result.status == "UNAVAILABLE" and result.cost_picos == charge
    assert result.score is None
