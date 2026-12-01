from uuid import uuid4

import pytest
from app.core.config import Settings
from app.modules.inference.accounting import cost
from app.modules.inference.cache import key_for
from app.modules.inference.contracts import (
    INFERENCE_CAPABILITY,
    Model,
    Optimization,
    SelectionConfig,
)
from app.modules.inference.prompts import prepare
from app.modules.knowledge.adapters import Rejected
from app.modules.knowledge.contracts import Citation, Hit
from app.modules.knowledge.jobs import embedding_batches
from app.modules.knowledge.service import Chunk, distinct_evidence, evidence
from app.modules.persistence.models import WorkflowRun
from pydantic import SecretStr, ValidationError


def model():
    return Model(
        proxy_alias="fixture",
        response_model="fixture-version",
        max_input_tokens=1024,
        max_output_tokens=256,
        input_microusd_per_million=100,
        output_microusd_per_million=400,
        cached_input_microusd_per_million=10,
        provider_fee_picos=1000,
    )


def test_conservative_reservation_and_discounted_settlement():
    assert cost(model(), 100, 25) == 21000
    assert cost(model(), 100, 25, cached=60) == 15600
    with pytest.raises(ValidationError):
        Model.model_validate({**model().model_dump(), "cached_input_microusd_per_million": 101})


def test_embedding_batches_apply_bytes_after_redaction_and_preserve_order():
    chunks = [Chunk("éé", 0, 2), Chunk("XYZ", 2, 5), Chunk("Z", 6, 7)]
    assert list(embedding_batches(chunks, 2, 5)) == [
        ([chunks[0]], ["éé"]),
        (chunks[1:], ["XYZ", "Z"]),
    ]
    source = Chunk("Sample user@example.org", 0, 23)
    assert list(embedding_batches([source], 16, 64))[0][1] == ["Sample [redacted:email]"]
    with pytest.raises(Rejected):
        list(embedding_batches([source], 16, 3))


def test_context_compression_preserves_ranked_citation_and_does_not_merge_similar_text():
    def hit(value):
        return Hit(
            text=value,
            citation=Citation(
                document_id=uuid4(),
                title="Fixture",
                index_revision=1,
                chunk=0,
                start=0,
                end=len(value),
                sha256="a" * 64,
            ),
        )

    ranked = [hit("open"), hit("open"), hit("closed"), hit("Open")]
    unique = distinct_evidence(ranked)
    assert unique == [ranked[0], ranked[2], ranked[3]]
    assert [item["id"] for item in evidence(unique)] == ["K1", "K2", "K3"]


def test_cache_key_never_aliases_redacted_inputs_and_ineligible_versions():
    tenant, person, version = uuid4(), uuid4(), uuid4()
    settings = Settings.model_construct(
        inference_cache_secret=SecretStr("a" * 32),
        litellm_keys={tenant: SecretStr("tenant-test-key")},
        litellm_origin="https://fixture.test",
    )
    run = WorkflowRun(
        organization_id=tenant,
        requested_by=person,
        workflow_version_id=version,
        plan_jsonb={"capabilities": [INFERENCE_CAPABILITY]},
    )
    options = Optimization(
        exact_classification_ttl_seconds=100,
        exact_classification_workflow_versions=[version],
    )
    config = SelectionConfig(model="fixture", keys=["open", "closed"])

    def cache(source, role="owner"):
        return key_for(
            settings,
            options,
            run,
            "classifier",
            role,
            "fixture",
            model(),
            prepare("classify", config, source),
            1,
            source,
        )

    one = cache("a@example.org")
    assert one and one != cache("b@example.org") and one != cache("a@example.org", "admin")
    run.workflow_version_id = uuid4()
    assert cache("a@example.org") is None
    run.workflow_version_id = version
    run.plan_jsonb["capabilities"].append("http.request.read")
    assert cache("a@example.org") is None
