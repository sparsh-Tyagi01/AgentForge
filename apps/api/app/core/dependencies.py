from dataclasses import dataclass
from typing import Protocol

from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from sqlalchemy import Engine, create_engine, text

from app.core.config import Settings
from app.core.database import postgres_connect_args


class DependencyProbe(Protocol):
    def postgres(self) -> None: ...
    def redis(self) -> None: ...
    def close(self) -> None: ...


@dataclass
class InfrastructureProbe:
    engine: Engine
    redis_client: Redis

    @classmethod
    def from_settings(cls, settings: Settings) -> "InfrastructureProbe":
        timeout = settings.dependency_timeout_seconds
        engine = create_engine(
            settings.database_url.get_secret_value(),
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=0,
            pool_timeout=timeout,
            connect_args=postgres_connect_args(
                settings.database_url.get_secret_value(),
                connect_timeout=timeout,
                statement_timeout=timeout,
                lock_timeout=timeout,
            ),
        )
        client = Redis.from_url(
            settings.redis_url.get_secret_value(),
            socket_connect_timeout=timeout,
            socket_timeout=timeout,
            retry_on_timeout=False,
            retry=Retry(NoBackoff(), 0),
        )
        return cls(engine, client)

    def postgres(self) -> None:
        with self.engine.connect() as connection:
            connection.execute(text("SELECT 1"))

    def redis(self) -> None:
        self.redis_client.ping()

    def close(self) -> None:
        self.engine.dispose()
        self.redis_client.close()
