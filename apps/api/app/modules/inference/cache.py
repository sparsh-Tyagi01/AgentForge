"""Exact classification cache for side-effect-free manual workflows."""

import hashlib
import hmac
import json
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.inference.contracts import INFERENCE_CAPABILITY, Model, Optimization
from app.modules.inference.prompts import Prompt
from app.modules.persistence.models import InferenceCache, NodeAttempt, NodeRun, WorkflowRun


def key_for(
    settings: Settings,
    options: Optimization,
    run: WorkflowRun,
    node_id: str,
    role: str,
    alias: str,
    model: Model,
    prompt: Prompt,
    prompt_version: int,
    source: str,
) -> str | None:
    secret = settings.litellm_keys.get(run.organization_id)
    plan = run.plan_jsonb or {}
    # A cache hit cannot cross executions involving live resources or arbitrary egress.
    if (
        not options.exact_classification_ttl_seconds
        or secret is None
        or run.workflow_version_id not in options.exact_classification_workflow_versions
        or settings.inference_cache_secret is None
        or run.trigger_id is not None
        or run.requested_by is None
        or role not in {"owner", "admin"}
        or plan.get("capabilities") != [INFERENCE_CAPABILITY]
    ):
        return None
    message = json.dumps(
        [
            "agentforge.classification.exact.v1",
            str(run.organization_id),
            str(run.requested_by),
            role,
            str(run.workflow_version_id),
            node_id,
            options.cache_epoch,
            alias,
            settings.litellm_origin,
            model.model_dump(mode="json"),
            prompt_version,
            prompt.system,
            prompt.schema,
            prompt.source,
            source,
        ],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode()
    scope_key = hmac.digest(
        settings.inference_cache_secret.get_secret_value().encode(),
        ("agentforge.exact-cache:" + secret.get_secret_value()).encode(),
        hashlib.sha256,
    )
    return hmac.new(scope_key, message, hashlib.sha256).hexdigest()


def lookup(
    db: Session,
    org: UUID,
    key: str,
    at: datetime,
    ttl: int,
    labels: tuple[str, ...],
) -> str | None:
    label = db.scalar(
        select(InferenceCache.label).where(
            InferenceCache.organization_id == org,
            InferenceCache.key == key,
            InferenceCache.expires_at > at,
            InferenceCache.created_at > at - timedelta(seconds=ttl),
        )
    )
    return label if label in labels else None


def store(
    db: Session,
    org: UUID,
    attempt: UUID,
    key: str,
    at: datetime,
    ttl: int,
    label: str,
) -> None:
    # A stale, expired or superseded reservation cannot seed future runs.
    active = db.scalar(
        select(NodeAttempt.id)
        .join(
            NodeRun,
            (NodeRun.organization_id == NodeAttempt.organization_id)
            & (NodeRun.id == NodeAttempt.node_run_id)
            & (NodeRun.current_attempt_id == NodeAttempt.id),
        )
        .join(
            WorkflowRun,
            (WorkflowRun.organization_id == NodeAttempt.organization_id)
            & (WorkflowRun.id == NodeAttempt.run_id),
        )
        .where(
            WorkflowRun.cancel_requested_at.is_(None),
            WorkflowRun.ended_at.is_(None),
            NodeAttempt.organization_id == org,
            NodeAttempt.id == attempt,
            NodeAttempt.status == "RUNNING",
            NodeAttempt.lease_expires_at > at,
        )
        .with_for_update(of=WorkflowRun, read=True)
    )
    if active is None:
        return
    excess = (
        select(InferenceCache.key)
        .where(InferenceCache.organization_id == org)
        .order_by(
            InferenceCache.created_at.desc(),
            InferenceCache.key,
        )
        .offset(511)
    )
    db.execute(
        delete(InferenceCache).where(
            InferenceCache.organization_id == org,
            (InferenceCache.expires_at <= at) | InferenceCache.key.in_(excess),
        )
    )
    statement = insert(InferenceCache).values(
        organization_id=org,
        key=key,
        created_at=at,
        expires_at=at + timedelta(seconds=ttl),
        label=label,
    )
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[InferenceCache.organization_id, InferenceCache.key],
            set_={"label": label, "created_at": at, "expires_at": at + timedelta(seconds=ttl)},
        )
    )
