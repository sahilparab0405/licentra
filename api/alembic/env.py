import os
from logging.config import fileConfig

from sqlalchemy import create_engine, pool

from alembic import context
from app.core import idempotency as _idempotency  # noqa: F401
from app.core import limits as _limits  # noqa: F401
from app.core.db import Base
from app.jobs import models as _jobs_models  # noqa: F401
from app.modules.agreements import models as _agreements_models  # noqa: F401
from app.modules.audit import models as _audit_models  # noqa: F401
from app.modules.catalog import models as _catalog_models  # noqa: F401
from app.modules.identity import models as _identity_models  # noqa: F401
from app.modules.rights import models as _rights_models  # noqa: F401

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _get_migration_url() -> str:
    url = os.environ.get("MIGRATION_DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError(
            "MIGRATION_DATABASE_URL must be set to run Alembic migrations. "
            "Never fall back to the runtime DATABASE_URL."
        )
    if not url.startswith("postgresql+psycopg://"):
        raise RuntimeError("MIGRATION_DATABASE_URL must use the postgresql+psycopg:// scheme.")
    return url


def run_migrations_offline() -> None:
    url = _get_migration_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_get_migration_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
