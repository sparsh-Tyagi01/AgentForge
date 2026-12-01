import json
import logging
from functools import lru_cache

from celery import Celery
from pydantic import ValidationError
from sqlalchemy import Engine, create_engine

from app.core.config import get_settings
from app.core.contracts import HealthResponse
from app.core.database import postgres_connect_args
from app.core.logging import configure_logging
from app.core.observability import runtime
from app.modules.runs.contracts import TASK_NAME, WORKFLOW_QUEUE, Delivery
from app.modules.runs.worker import TASK_TIME_LIMIT, execute_delivery

settings = get_settings()
configure_logging()
log = logging.getLogger("agentforge")
celery_app = Celery("agentforge", broker=settings.redis_url.get_secret_value())
celery_app.conf.update(
    accept_content=["json"],
    task_serializer="json",
    result_serializer="json",
    task_default_queue="infrastructure",
    task_routes={TASK_NAME: {"queue": WORKFLOW_QUEUE}},
    task_ignore_result=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_cancel_long_running_tasks_on_connection_loss=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    broker_connection_max_retries=5,
    task_time_limit=15,
    task_soft_time_limit=10,
    broker_transport_options={
        "visibility_timeout": 60,
        "socket_connect_timeout": 2,
        "socket_timeout": 2,
        "retry_on_timeout": False,
    },
    worker_hijack_root_logger=False,
)


def health_payload() -> dict[str, str | int]:
    return HealthResponse(service="worker").model_dump()


celery_app.task(name="agentforge.infrastructure.health")(health_payload)


@lru_cache
def workflow_engine() -> Engine:
    url = settings.database_url.get_secret_value()
    return create_engine(
        url,
        pool_pre_ping=True,
        hide_parameters=True,
        pool_timeout=3,
        connect_args=postgres_connect_args(
            url, connect_timeout=3, statement_timeout=5, lock_timeout=3
        ),
    )


def workflow_task(payload: object) -> None:
    try:
        message = Delivery.model_validate_json(json.dumps(payload))
    except (ValidationError, TypeError, ValueError):
        log.warning("workflow_delivery_invalid")
        return
    try:
        runtime.configure(settings, "worker")
        task = celery_app.current_task
        headers = task.request.headers if task is not None else None
        execute_delivery(
            workflow_engine(),
            settings,
            message,
            broker_trace=headers.get("traceparent") if isinstance(headers, dict) else None,
        )
    except Exception:
        log.error("workflow_task_failed")
        raise RuntimeError("Workflow task failed") from None


celery_app.task(name=TASK_NAME, time_limit=TASK_TIME_LIMIT, soft_time_limit=25)(workflow_task)
