import json
from copy import deepcopy

import pytest
from app.modules.generation.engine import EXAMPLE, make_prompt, review, sanitize_goal


def proposal(node_type="llm.summarize", config=None):
    output = deepcopy(EXAMPLE)
    output["nodes"].append(
        {
            "id": "result",
            "type": node_type,
            "version": "1",
            "config_json": json.dumps(config if config is not None else {"model": "text-v1"}),
        }
    )
    output["edges"].append(
        {"source": "text", "source_port": "output", "target": "result", "target_port": "input"}
    )
    return output


@pytest.mark.parametrize(
    ("goal", "output", "capabilities"),
    [
        ("Read the text field of the manual event.", EXAMPLE, []),
        (
            "Summarize the text in a manual event.",
            proposal(),
            ["llm.inference"],
        ),
        (
            "Classify event text as paid or unpaid.",
            proposal("llm.classify", {"model": "text-v1", "keys": ["paid", "unpaid"]}),
            ["llm.inference"],
        ),
    ],
)
def test_golden_gateway_outputs_compile(goal, output, capabilities):
    prompt = make_prompt(goal, "text-v1", [])
    assert prompt.estimated_tokens() < 8192
    assert json.loads(prompt.source)["goal"] == goal
    assert all(
        item["type"] not in {"http.request", "github.read_pr"}
        for item in json.loads(prompt.source)["catalog"]
    )
    result = review(json.dumps(output), "text-v1")
    assert result.draft and result.capabilities == capabilities and not result.issues


@pytest.mark.parametrize(
    ("proposal_value", "code", "path"),
    [
        (
            proposal("http.request", {"url": "https://example.org"}),
            "node_not_allowed",
            "/nodes/2/type",
        ),
        (proposal("unknown.magic"), "node_not_allowed", "/nodes/2/type"),
        (proposal(config={"model": "foreign"}), "model_not_allowed", "/nodes/2/config/model"),
        (proposal(config={"api_key": "value"}), "invalid_config", "/nodes/2/config"),
        (
            proposal(config={"model": "text-v1", "arg": "private@example.org"}),
            "invalid_config",
            "/nodes/2/config",
        ),
        (dict(EXAMPLE, schema_version=True), "invalid_proposal", "/schema_version"),
        (dict(EXAMPLE, nodes=[]), "invalid_graph", ""),
        (dict(EXAMPLE, missing=["destination"]), "incomplete_proposal", "/missing"),
        (dict(EXAMPLE, edges=[]), "missing_input", "/nodes/1"),
        (dict(EXAMPLE, nodes=EXAMPLE["nodes"] * 7), "invalid_proposal", "/nodes"),
    ],
)
def test_rejects_untrusted_graph(proposal_value, code, path):
    result = review(json.dumps(proposal_value), "text-v1")
    assert result.draft is None and (result.issues[0].code, result.issues[0].path) == (code, path)


def test_missing_and_redacted_references():
    result = review(
        json.dumps(
            dict(EXAMPLE, nodes=[], edges=[], missing=["destination", "external_connection"])
        ),
        "text-v1",
    )
    assert not result.issues and not result.draft
    assert result.missing == ["destination", "external_connection"]
    assert sanitize_goal("Send to x@example.org, using https://example.org") == (
        "Send to [redacted reference], using [redacted reference]"
    )
    with pytest.raises(ValueError):
        sanitize_goal("key AQ." + "X" * 45)
    assert review('{"name":"A","name":"B"}', "text-v1").issues[0].code == "invalid_proposal"
