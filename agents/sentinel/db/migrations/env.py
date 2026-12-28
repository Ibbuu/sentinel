"""Alembic environment for Project Sentinel.

Resolves the database URL from (in order) the Alembic config's
``sqlalchemy.url``, then ``SENTINEL_DATABASE_URL``, then ``DATABASE_URL`` —
so migrations run without pulling in the full application ``Settings``
(which would demand unrelated env like the S3 bucket and API key). Supports
both offline (SQL generation, design §10) and online modes. Uses the
psycopg v3 dialect, the one driver this project standardises on.
"""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from sentinel.db.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    url = config.get_main_option("sqlalchemy.url")
    if url:
        return url
    env_url = os.getenv("SENTINEL_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not env_url:
        raise RuntimeError(
            "No database URL: set sqlalchemy.url in the Alembic config, or the "
            "SENTINEL_DATABASE_URL / DATABASE_URL environment variable."
        )
    return env_url


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    supplied = config.attributes.get("connection")
    if supplied is not None:
        context.configure(connection=supplied, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
        return
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = _database_url()
    connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
