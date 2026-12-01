import json
import logging
from datetime import UTC, datetime
from uuid import UUID

from opentelemetry.trace import get_current_span

EVENTS = frozenset(
    {
        "database_unavailable",
        "debugger_stream_database_unavailable",
        "dependency_unavailable",
        "guardrail_rate_denied",
        "guardrail_text_redacted",
        "knowledge_database_unavailable",
        "knowledge_job_finished",
        "knowledge_job_superseded",
        "knowledge_job_transaction_failed",
        "node_execution_failed",
        "request_completed",
        "retention_failed",
        "sre_snapshot_failed",
        "schedule_suspended",
        "schedule_transaction_failed",
        "scheduler_unavailable",
        "unhandled_error",
        "workflow_attempt_claimed",
        "workflow_attempt_result_recorded",
        "workflow_delivery_invalid",
        "workflow_dispatch_failed",
        "workflow_heartbeat_unavailable",
        "workflow_orchestration_transaction_failed",
        "workflow_orchestration_unavailable",
        "workflow_task_failed",
    }
)
DEPENDENCIES = frozenset(
    {
        "postgres",
        "redis",
        "knowledge_search",
        "generation",
        "tool_dispatch",
        "ai.agent",
        "http.request",
        "llm.summarize",
        "llm.classify",
        "llm.extract",
    }
)


def safe_label(value: object, allowed: frozenset[str]) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def safe_request_id(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(UUID(value))
    except ValueError:
        return None


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Never serialize request bodies, URLs, exception text, or arbitrary extras.
        context = get_current_span().get_span_context()
        fallback = (
            "telemetry_export_message"
            if record.name.startswith("opentelemetry.")
            else "unstructured_event"
        )
        return json.dumps(
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "level": record.levelname,
                "event": (safe_label(record.msg, EVENTS) or fallback)
                if not record.args
                else fallback,
                "trace_id": f"{context.trace_id:032x}" if context.is_valid else None,
                "span_id": f"{context.span_id:016x}" if context.is_valid else None,
                "request_id": safe_request_id(getattr(record, "request_id", None)),
                "status_code": status
                if type(status := getattr(record, "status_code", None)) is int
                and 100 <= status <= 599
                else None,
                "dependency": safe_label(getattr(record, "dependency", None), DEPENDENCIES),
                **{
                    field: str(value)
                    for field in (
                        "correlation_id",
                        "organization_id",
                        "run_id",
                        "workflow_version_id",
                        "node_run_id",
                        "attempt_id",
                        "document_id",
                    )
                    if isinstance(value := getattr(record, field, None), UUID)
                },
            }
        )


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("agentforge")
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for name in ("opentelemetry", "celery", "kombu", "uvicorn.error"):
        dependency = logging.getLogger(name)
        dependency.handlers = [handler]
        dependency.setLevel(logging.WARNING)
        dependency.propagate = False
