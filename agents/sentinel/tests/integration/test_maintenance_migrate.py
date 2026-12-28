"""Migration preflight must fail before touching a mismatched database."""

import uuid
from collections.abc import Iterator

import psycopg
import pytest
from alembic import command
from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from sentinel.maintenance.migrate import MigrationPreflightError, upgrade_checked
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.conftest import alembic_config

pytestmark = pytest.mark.integration


@pytest.fixture
def clean_postgres_url(postgres_url: str) -> Iterator[str]:
    name = f"tenant_test_{uuid.uuid4().hex}"
    raw_url = postgres_url.replace("+psycopg", "")
    with psycopg.connect(raw_url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield make_url(postgres_url).set(database=name).render_as_string(hide_password=False)
    finally:
        with psycopg.connect(raw_url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def _migration_state(url: str) -> tuple[list[str], list[str] | None]:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            tables = list(
                conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")
                ).scalars()
            )
            versions = (
                list(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())
                if "alembic_version" in tables
                else None
            )
            return tables, versions
    finally:
        engine.dispose()


def test_rejects_different_databases_before_migration(postgres_url: str) -> None:
    other_db = f"sentinel_test_{uuid.uuid4().hex}"
    raw_url = postgres_url.replace("+psycopg", "")
    with psycopg.connect(raw_url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(other_db)))
    other_url = make_url(postgres_url).set(database=other_db).render_as_string(hide_password=False)
    try:
        states_before = [_migration_state(url) for url in (postgres_url, other_url)]
        with pytest.raises(MigrationPreflightError, match="different Postgres databases"):
            upgrade_checked(migration_url=postgres_url, runtime_url=other_url)
        assert [_migration_state(url) for url in (postgres_url, other_url)] == states_before
    finally:
        with psycopg.connect(raw_url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(other_db)))


def test_rejects_superuser_runtime_before_migration(postgres_url: str) -> None:
    state_before = _migration_state(postgres_url)
    with pytest.raises(MigrationPreflightError, match="runtime role"):
        upgrade_checked(migration_url=postgres_url, runtime_url=postgres_url)
    assert _migration_state(postgres_url) == state_before


def test_fresh_custom_tenant_is_bound_and_cannot_be_changed(clean_postgres_url: str) -> None:
    postgres_url = clean_postgres_url
    role = f"runtime_{uuid.uuid4().hex}"
    password = uuid.uuid4().hex
    raw_url = postgres_url.replace("+psycopg", "")
    with psycopg.connect(raw_url, autocommit=True) as conn:
        conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
    runtime_url = (
        make_url(postgres_url)
        .set(username=role, password=password)
        .render_as_string(hide_password=False)
    )
    tenant_id = uuid.uuid4()
    try:
        with psycopg.connect(raw_url, autocommit=True) as conn:
            conn.execute("CREATE TABLE leftover_state (id INTEGER)")
        before_leftover = _migration_state(postgres_url)
        with pytest.raises(MigrationPreflightError, match="schema must contain no tables"):
            upgrade_checked(
                migration_url=postgres_url,
                runtime_url=runtime_url,
                tenant_id=tenant_id,
                tenant_name="customer-one",
            )
        assert _migration_state(postgres_url) == before_leftover
        with psycopg.connect(raw_url, autocommit=True) as conn:
            conn.execute("DROP TABLE leftover_state")
        before = _migration_state(postgres_url)
        with pytest.raises(MigrationPreflightError, match="require a custom tenant ID"):
            upgrade_checked(
                migration_url=postgres_url,
                runtime_url=runtime_url,
                require_custom_for_fresh=True,
            )
        assert _migration_state(postgres_url) == before
        upgrade_checked(
            migration_url=postgres_url,
            runtime_url=runtime_url,
            tenant_id=tenant_id,
            tenant_name="customer-one",
        )
        upgrade_checked(
            migration_url=postgres_url,
            runtime_url=runtime_url,
            tenant_id=tenant_id,
            tenant_name="customer-one",
        )
        with pytest.raises(MigrationPreflightError, match="tenant identity"):
            upgrade_checked(
                migration_url=postgres_url,
                runtime_url=runtime_url,
                tenant_id=DEFAULT_TENANT_ID,
                tenant_name="default",
            )
        with psycopg.connect(raw_url) as conn:
            row = conn.execute("SELECT tenant_id, tenant_name FROM deployment_identity").fetchone()
            assert row == (tenant_id, "customer-one")
            assert conn.execute(
                "SELECT name FROM tenants WHERE id = %s", (tenant_id,)
            ).fetchone() == ("customer-one",)
    finally:
        command.downgrade(alembic_config(postgres_url), "base")
        with psycopg.connect(raw_url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_legacy_database_cannot_be_reassigned(clean_postgres_url: str) -> None:
    postgres_url = clean_postgres_url
    role = f"runtime_{uuid.uuid4().hex}"
    password = uuid.uuid4().hex
    raw_url = postgres_url.replace("+psycopg", "")
    with psycopg.connect(raw_url, autocommit=True) as conn:
        conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
    runtime_url = (
        make_url(postgres_url)
        .set(username=role, password=password)
        .render_as_string(hide_password=False)
    )
    config = alembic_config(postgres_url)
    try:
        command.upgrade(config, "0011_leadership_epoch")
        before = _migration_state(postgres_url)
        with pytest.raises(MigrationPreflightError, match="tenant identity"):
            upgrade_checked(
                migration_url=postgres_url,
                runtime_url=runtime_url,
                tenant_id=uuid.uuid4(),
                tenant_name="another-customer",
            )
        assert _migration_state(postgres_url) == before
        upgrade_checked(migration_url=postgres_url, runtime_url=runtime_url)
        with psycopg.connect(raw_url) as conn:
            assert conn.execute(
                "SELECT tenant_id, tenant_name FROM deployment_identity"
            ).fetchone() == (DEFAULT_TENANT_ID, "default")
    finally:
        command.downgrade(config, "base")
        with psycopg.connect(raw_url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_legacy_database_with_multiple_tenants_is_not_rebound(clean_postgres_url: str) -> None:
    postgres_url = clean_postgres_url
    raw_url = postgres_url.replace("+psycopg", "")
    role = f"runtime_{uuid.uuid4().hex}"
    password = uuid.uuid4().hex
    with psycopg.connect(raw_url, autocommit=True) as conn:
        conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
    runtime_url = (
        make_url(postgres_url)
        .set(username=role, password=password)
        .render_as_string(hide_password=False)
    )
    config = alembic_config(postgres_url)
    other_tenant = uuid.uuid4()
    try:
        command.upgrade(config, "0011_leadership_epoch")
        with psycopg.connect(raw_url, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO tenants (id, name) VALUES (%s, %s)", (other_tenant, "another")
            )
        before = _migration_state(postgres_url)
        with pytest.raises(MigrationPreflightError, match="ambiguous tenant identity"):
            upgrade_checked(migration_url=postgres_url, runtime_url=runtime_url)
        assert _migration_state(postgres_url) == before
        with psycopg.connect(raw_url) as conn:
            assert conn.execute(
                "SELECT name FROM tenants WHERE id = %s", (other_tenant,)
            ).fetchone() == ("another",)
    finally:
        command.downgrade(config, "base")
        with psycopg.connect(raw_url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
