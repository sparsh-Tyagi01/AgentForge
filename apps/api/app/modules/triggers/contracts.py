from datetime import datetime
from functools import lru_cache
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import available_timezones

from pydantic import Field, StringConstraints, model_validator

from app.core.contracts import Contract
from app.modules.persistence.models import JsonObject
from app.modules.triggers.cron import Cron, DSTPolicy, MisfirePolicy

TriggerKind = Literal["manual", "webhook", "cron"]
KeyID = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]


@lru_cache(maxsize=1)
def iana_zones() -> frozenset[str]:
    return frozenset(available_timezones())


class TriggerCreate(Contract):
    type: TriggerKind
    version_id: Annotated[UUID, Field(strict=False)]
    enabled: bool = False
    max_active_runs: int = Field(default=1, ge=1, le=8)
    rate_limit_per_minute: int = Field(default=60, ge=1, le=600)
    key_id: KeyID | None = None
    cron_expression: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None
    time_zone: Annotated[str, StringConstraints(min_length=1, max_length=100)] | None = None
    dst_policy: DSTPolicy = "SKIP"
    misfire_policy: MisfirePolicy = "SKIP"
    max_catch_up: int = Field(default=1, ge=1, le=100)

    @model_validator(mode="after")
    def compatible_config(self) -> "TriggerCreate":
        if (self.key_id is not None) != (self.type == "webhook"):
            raise ValueError("Webhook triggers require a signing key reference")
        if self.type == "cron":
            if self.cron_expression is None or self.time_zone is None:
                raise ValueError("Schedules require a cron expression and IANA time zone")
            if self.time_zone not in iana_zones():
                raise ValueError("Unknown IANA time zone")
            Cron.parse(self.cron_expression)
        elif (
            self.cron_expression is not None
            or self.time_zone is not None
            or self.dst_policy != "SKIP"
            or self.misfire_policy != "SKIP"
            or self.max_catch_up != 1
        ):
            raise ValueError("Scheduling options require a cron trigger")
        return self


class TriggerEnabled(Contract):
    enabled: bool


class TriggerOutput(TriggerCreate):
    id: UUID
    workflow_id: UUID
    next_fire_at: datetime | None


class ManualEvent(Contract):
    event: JsonObject = Field(default_factory=dict)


class TriggerReceipt(Contract):
    id: UUID
    run_id: UUID
