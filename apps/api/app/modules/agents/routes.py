"""Redacted checkpoint inspection for run operators."""

from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from app.core.contracts import Contract
from app.modules.agents.contracts import Checkpoint, Phase, ToolEvidence
from app.modules.persistence.models import AgentCheckpoint
from app.modules.workflows.lifecycle_routes import Publisher
from app.security.identity import DB

router = APIRouter(prefix="/organizations/{organization_id}/runs", tags=["agents"])


class AgentProgress(Contract):
    node_run_id: UUID
    revision: int
    phase: Phase
    steps: int
    tokens: int
    tool: ToolEvidence | None


@router.get("/{run_id}/agents/{node_run_id}", operation_id="readAgentProgress")
def progress(run_id: UUID, node_run_id: UUID, access: Publisher, db: DB) -> AgentProgress:
    row = db.scalar(
        select(AgentCheckpoint).where(
            AgentCheckpoint.organization_id == access.organization_id,
            AgentCheckpoint.run_id == run_id,
            AgentCheckpoint.id == node_run_id,
        )
    )
    if row is None:
        raise HTTPException(404)
    state = Checkpoint.model_validate(row.state_jsonb)
    return AgentProgress(
        node_run_id=row.id,
        revision=row.revision,
        phase=state.phase,
        steps=state.steps,
        tokens=state.tokens,
        tool=state.evidence,
    )
