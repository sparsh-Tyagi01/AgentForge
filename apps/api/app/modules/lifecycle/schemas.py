from datetime import datetime
from typing import Literal

from pydantic import Field

from app.core.contracts import Contract


class RetentionValues(Contract):
    enabled: bool = False
    legal_hold: bool = False
    run_days: int = Field(default=30, ge=1, le=3650)
    evaluation_days: int = Field(default=90, ge=1, le=3650)
    usage_days: int = Field(default=365, ge=1, le=3650)
    audit_days: int = Field(default=365, ge=30, le=3650)
    outbox_days: int = Field(default=7, ge=1, le=365)


class RetentionInput(RetentionValues):
    expected_version: int = Field(ge=0)


class RetentionOutput(RetentionValues):
    version: int = Field(ge=0)


class RetentionCounts(Contract):
    runs: int = 0
    evaluation_runs: int = 0
    usage_events: int = 0
    published_outbox: int = 0
    expired_idempotency: int = 0
    audit_events: int = 0
    blocked_external_artifacts: int = 0
    collaboration_invitations: int = Field(default=0, exclude_if=lambda count: count == 0)
    collaboration_assets: int = Field(default=0, exclude_if=lambda count: count == 0)
    collaboration_keys: int = Field(default=0, exclude_if=lambda count: count == 0)


class RetentionPreview(Contract):
    policy_version: int
    enabled: bool
    legal_hold: bool
    batch_size: int
    calculated_at: datetime
    eligible_up_to_batch: RetentionCounts
    mode: Literal["preview", "applied"] = "preview"
