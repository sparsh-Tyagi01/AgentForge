"""Shared SQLAlchemy registry; feature modules register models explicitly."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def postgres_connect_args(
    url: str,
    *,
    connect_timeout: float,
    statement_timeout: float,
    lock_timeout: float,
) -> dict[str, str | int]:
    """Preserve operator schema/options while appending mandatory bounded timeouts."""
    from math import ceil

    from sqlalchemy.engine import make_url

    options = make_url(url).query.get("options", "")
    if not isinstance(options, str):
        raise ValueError("PostgreSQL options must be a single value")
    return {
        "connect_timeout": max(1, ceil(connect_timeout)),
        "options": f"{options} -c statement_timeout={int(statement_timeout * 1000)} "
        f"-c lock_timeout={int(lock_timeout * 1000)}",
    }
