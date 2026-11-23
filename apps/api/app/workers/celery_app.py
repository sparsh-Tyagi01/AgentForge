from celery import Celery

from app.core.config import get_settings
from app.core.contracts import HealthResponse

settings = get_settings()
celery_app = Celery("agentforge", broker=settings.redis_url.get_secret_value())
celery_app.conf.update(
    accept_content=["json"],
    task_serializer="json",
    result_serializer="json",
    task_default_queue="infrastructure",
    task_ignore_result=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    broker_connection_max_retries=5,
    task_time_limit=15,
    task_soft_time_limit=10,
    broker_transport_options={"visibility_timeout": 60},
    worker_hijack_root_logger=False,
)


def health_payload() -> dict[str, str | int]:
    return HealthResponse(service="worker").model_dump()


# Only a side-effect-free infrastructure task is registered in Stage 01.
celery_app.task(name="agentforge.infrastructure.health")(health_payload)
