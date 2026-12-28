"""Run migrations on a verified connection during controlled maintenance."""

import os
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.pool import NullPool

from sentinel.tenancy import DEFAULT_TENANT_ID


class MigrationPreflightError(RuntimeError):
    """The migration must not run because a safety precondition failed."""


def _server_identity(connection: Connection) -> tuple[Any, ...]:
    row = connection.execute(
        text(
            "SELECT current_database(), inet_server_addr()::text, inet_server_port(), "
            "pg_postmaster_start_time(), pg_is_in_recovery()"
        )
    ).one()
    if row[1] is None or row[2] is None:
        raise MigrationPreflightError("database connections must use TCP")
    if row[4]:
        raise MigrationPreflightError("database connection points to a recovery standby")
    return tuple(row[:4])


def _runtime_role(connection: Connection) -> str:
    row = connection.execute(
        text(
            "WITH RECURSIVE memberships(oid) AS ("
            " SELECT oid FROM pg_roles WHERE rolname = current_user"
            " UNION SELECT m.roleid FROM pg_auth_members m"
            " JOIN memberships r ON m.member = r.oid"
            ") SELECT current_user, bool_or(r.rolsuper OR r.rolbypassrls)"
            " FROM pg_roles r JOIN memberships m ON m.oid = r.oid"
        )
    ).one()
    if row[1] is not False:
        raise MigrationPreflightError("runtime role is or can assume a role that bypasses RLS")
    return str(row[0])


def upgrade_checked(
    *,
    migration_url: str,
    runtime_url: str,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    tenant_name: str = "default",
    require_custom_for_fresh: bool = False,
) -> None:
    """Check both roles against one primary, then migrate on that same session."""
    if not tenant_name.strip() or tenant_name != tenant_name.strip():
        raise MigrationPreflightError("tenant name must be nonempty without surrounding whitespace")
    for url in (migration_url, runtime_url):
        if make_url(url).drivername != "postgresql+psycopg":
            raise MigrationPreflightError("database URLs must use postgresql+psycopg")
    migration_engine = create_engine(migration_url, poolclass=NullPool, hide_parameters=True)
    runtime_engine = create_engine(runtime_url, poolclass=NullPool, hide_parameters=True)
    try:
        with migration_engine.connect() as migration, runtime_engine.connect() as runtime:
            if _server_identity(migration) != _server_identity(runtime):
                raise MigrationPreflightError("credentials address different Postgres databases")
            schema_query = text("SELECT current_schemas(true), current_schema()")
            migration_schemas = migration.execute(schema_query).one()
            runtime_schemas = runtime.execute(schema_query).one()
            if migration_schemas != runtime_schemas or migration_schemas[1] is None:
                raise MigrationPreflightError(
                    "migration and runtime schema search paths must match and resolve to a schema"
                )
            runtime_user = _runtime_role(runtime)
            migration_user = migration.execute(text("SELECT current_user")).scalar_one()
            if migration_user == runtime_user:
                raise MigrationPreflightError("migration and runtime roles must be distinct")
            has_version_table = (
                migration.execute(text("SELECT to_regclass('alembic_version')")).scalar()
                is not None
            )
            fresh = (
                not has_version_table
                or not migration.execute(
                    text("SELECT EXISTS (SELECT 1 FROM alembic_version)")
                ).scalar_one()
            )
            if fresh:
                other_tables = migration.execute(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = current_schema() "
                        "AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
                        "AND c.relname <> 'alembic_version')"
                    )
                ).scalar_one()
                if other_tables:
                    raise MigrationPreflightError("fresh database schema must contain no tables")
            if fresh and require_custom_for_fresh and tenant_id == DEFAULT_TENANT_ID:
                raise MigrationPreflightError("fresh deployments require a custom tenant ID")
            identity_exists = (
                migration.execute(text("SELECT to_regclass('deployment_identity')")).scalar()
                is not None
            )
            if not fresh and not identity_exists:
                tenants = migration.execute(text("SELECT id, name FROM tenants")).all()
                if [tuple(row) for row in tenants] != [(DEFAULT_TENANT_ID, "default")]:
                    raise MigrationPreflightError(
                        "legacy database has ambiguous tenant identity; manual migration required"
                    )
            config = Config()
            config.set_main_option(
                "script_location", str(Path(__file__).resolve().parents[1] / "db" / "migrations")
            )
            config.attributes["connection"] = migration
            command.upgrade(config, "head")
            if fresh and (tenant_id != DEFAULT_TENANT_ID or tenant_name != "default"):
                if tenant_id == DEFAULT_TENANT_ID:
                    raise MigrationPreflightError("default tenant name cannot be changed")
                migration.execute(
                    text("INSERT INTO tenants (id, name) VALUES (:id, :name)"),
                    {"id": tenant_id, "name": tenant_name},
                )
                migration.execute(
                    text("UPDATE deployment_identity SET tenant_id = :id, tenant_name = :name"),
                    {"id": tenant_id, "name": tenant_name},
                )
            identity = migration.execute(
                text("SELECT tenant_id, tenant_name FROM deployment_identity")
            ).one_or_none()
            if identity is None or tuple(identity) != (tenant_id, tenant_name):
                raise MigrationPreflightError("deployment tenant identity does not match database")
            migration.commit()
            runtime.commit()
    finally:
        runtime_engine.dispose()
        migration_engine.dispose()


def main() -> int:
    migration_url = os.environ.get("SENTINEL_DATABASE_URL")
    runtime_url = os.environ.get("SENTINEL_RUNTIME_DATABASE_URL")
    tenant_id = os.environ.get("SENTINEL_TENANT_ID")
    tenant_name = os.environ.get("SENTINEL_TENANT_NAME")
    if not migration_url or not runtime_url:
        print("Both migration and runtime database URLs are required.", file=sys.stderr)
        return 1
    try:
        if not tenant_id or not tenant_name:
            raise MigrationPreflightError("deployment tenant ID and name are required")
        try:
            parsed_tenant = UUID(tenant_id)
        except ValueError as exc:
            raise MigrationPreflightError("deployment tenant ID must be a UUID") from exc
        upgrade_checked(
            migration_url=migration_url,
            runtime_url=runtime_url,
            tenant_id=parsed_tenant,
            tenant_name=tenant_name,
            require_custom_for_fresh=True,
        )
    except MigrationPreflightError as exc:
        print(f"Migration preflight failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
