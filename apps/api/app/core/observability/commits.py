"""Publish transition counters only after the authoritative transaction commits."""

from dataclasses import dataclass

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.observability import runtime

KEY = "agentforge_observations"


@dataclass(frozen=True)
class Observation:
    name: str
    attrs: dict[str, str]
    seconds: float | None = None
    amount: int = 1


def after_commit(
    db: Session, name: str, attrs: dict[str, str], *, seconds: float | None = None, amount: int = 1
) -> None:
    if runtime.configured() is not None:
        db.info.setdefault(KEY, []).append(Observation(name, attrs, seconds, amount))


@event.listens_for(Session, "after_commit")
def publish(db: Session) -> None:
    if db.in_nested_transaction():
        return
    for report in db.info.pop(KEY, []):
        if not isinstance(report, Observation):
            continue
        runtime.add(report.name, report.amount, report.attrs)
        if report.seconds is not None and report.name == "run_terminal":
            runtime.record("run_duration_seconds", report.seconds, report.attrs)


@event.listens_for(Session, "after_soft_rollback")
def discard(db: Session, _transaction: object) -> None:
    # On a savepoint rollback, drop pending samples conservatively.
    db.info.pop(KEY, None)
