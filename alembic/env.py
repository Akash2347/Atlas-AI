"""Alembic environment loading DATABASE_URL dynamically from .env / environment."""
from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

import os
import config as atlas_config  # noqa: F401 - loads .env
from db.engine import resolve_database_url
from db.models import METADATA

alembic_cfg = context.config
if alembic_cfg.config_file_name is not None:
    fileConfig(alembic_cfg.config_file_name, disable_existing_loggers=False)

target_metadata = METADATA


def _get_url() -> str:
    override = alembic_cfg.get_main_option("sqlalchemy.url")
    if override and not override.startswith("driver://"):
        return override
    # Prefer dedicated migration role URL (atlas_migrator) when configured
    mig_url = (os.getenv("ALEMBIC_DATABASE_URL") or os.getenv("MIGRATION_DATABASE_URL") or "").strip()
    if mig_url:
        return resolve_database_url(mig_url)
    return resolve_database_url()


def run_migrations_offline() -> None:
    context.configure(
        url=_get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = alembic_cfg.get_section(alembic_cfg.config_ini_section, {})
    section["sqlalchemy.url"] = _get_url()
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
