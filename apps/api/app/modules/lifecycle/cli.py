"""Privileged operator command. Defaults to preview; no HTTP purge endpoint exists."""

import argparse
import logging
from uuid import UUID

from sqlalchemy import create_engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import postgres_connect_args
from app.core.logging import configure_logging
from app.modules.identity.models import Organization
from app.modules.lifecycle.service import (
    apply_retention,
    maintenance_actor,
    preview,
    tenant_context,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization-id", type=UUID, required=True)
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--execute", action="store_true", help="Apply one bounded retention batch")
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 1000:
        parser.error("batch size must be between 1 and 1000")
    configure_logging()
    settings = get_settings()
    engine = create_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        connect_args=postgres_connect_args(
            settings.database_url.get_secret_value(),
            connect_timeout=3,
            statement_timeout=15,
            lock_timeout=3,
        ),
    )
    try:
        with Session(engine) as db, db.begin():
            maintenance_actor(db)
            if (
                db.scalar(select(Organization.id).where(Organization.id == args.organization_id))
                is None
            ):
                raise ValueError("Organization does not exist")
            tenant_context(db, args.organization_id)
            result = (
                apply_retention(db, args.organization_id, args.batch_size)
                if args.execute
                else preview(db, args.organization_id, args.batch_size)
            )
        # Print only after commit; errors never claim a purge succeeded.
        print(result.model_dump_json())
        return 0
    except (SQLAlchemyError, PermissionError, ValueError):
        logging.getLogger("agentforge").error("retention_failed")
        return 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
