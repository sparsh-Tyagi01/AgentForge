import json
import logging
from datetime import UTC, datetime


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Never serialize request bodies, URLs, exception text, or arbitrary extras.
        return json.dumps(
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "level": record.levelname,
                "event": record.getMessage(),
                "request_id": getattr(record, "request_id", None),
                "status_code": getattr(record, "status_code", None),
                "dependency": getattr(record, "dependency", None),
            }
        )


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("agentforge")
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
