"""Exercise the leader using separate migration and application roles."""

import asyncio
import secrets
from contextlib import AsyncExitStack
from unittest.mock import patch
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from sentinel.api.app import create_app
from sentinel.config import Settings
from sentinel.db.repository import tenant_scoped
from sentinel.maintenance.migrate import MigrationPreflightError, upgrade_checked
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.conftest import FakeArchiver, FakeToolCallingModel

pytestmark = pytest.mark.rls


async def test_custom_tenant_starts_with_restricted_runtime_role() -> None:
    from testcontainers.postgres import PostgresContainer

    with PostgresContainer("postgres:16", driver="psycopg") as postgres:
        admin_url = postgres.get_connection_url()
        raw_url = admin_url.replace("+psycopg", "")
        password = secrets.token_hex(24)
        tenant_id = uuid4()
        with psycopg.connect(raw_url, autocommit=True) as admin:
            admin.execute(
                sql.SQL(
                    "CREATE ROLE sentinel_runtime LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD {}"
                ).format(sql.Literal(password))
            )
            admin.execute("GRANT USAGE, CREATE ON SCHEMA public TO sentinel_runtime")
        runtime_url = (
            make_url(admin_url)
            .set(username="sentinel_runtime", password=password)
            .render_as_string(hide_password=False)
        )
        upgrade_checked(
            migration_url=admin_url,
            runtime_url=runtime_url,
            tenant_id=tenant_id,
            tenant_name="customer-one",
            require_custom_for_fresh=True,
        )
        with psycopg.connect(raw_url, autocommit=True) as admin:
            admin.execute(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public "
                "TO sentinel_runtime"
            )
            admin.execute(
                "REVOKE INSERT, UPDATE, DELETE ON deployment_identity FROM sentinel_runtime"
            )
            admin.execute(
                "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO sentinel_runtime"
            )
        settings = Settings(
            database_url=runtime_url,
            s3_bucket="test",
            tenant_id=tenant_id,
            tenant_name="customer-one",
        )  # type: ignore[call-arg]
        with (
            patch("sentinel.llm.build_chat_model", return_value=FakeToolCallingModel(responses=[])),
            patch("sentinel.events.retention.S3Archiver", return_value=FakeArchiver()),
        ):
            app = create_app(settings=settings)
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):

                async def wait_ready() -> None:
                    while (await client.get("/readyz")).status_code != 200:
                        await asyncio.sleep(0.1)

                await asyncio.wait_for(wait_ready(), timeout=20)
                async with tenant_scoped(app.state.runtime.session_factory, tenant_id) as (
                    _session,
                    repo,
                ):
                    gate = await repo.read_write_gate()
                    assert gate is not None and gate.paused


async def test_separate_nonsuperuser_runtime_role_can_fail_over() -> None:
    from testcontainers.postgres import PostgresContainer

    with PostgresContainer("postgres:16", driver="psycopg") as postgres:
        admin_url = postgres.get_connection_url()
        migration_password = secrets.token_hex(24)
        runtime_password = secrets.token_hex(24)
        with psycopg.connect(admin_url.replace("+psycopg", ""), autocommit=True) as admin:
            for role, password in (
                ("sentinel_migrator", migration_password),
                ("sentinel_runtime", runtime_password),
            ):
                statement = sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD {}"
                ).format(sql.Identifier(role), sql.Literal(password))
                admin.execute(statement)
            admin.execute("GRANT USAGE, CREATE ON SCHEMA public TO sentinel_migrator")
            admin.execute("GRANT USAGE, CREATE ON SCHEMA public TO sentinel_runtime")

        migration_url = (
            make_url(admin_url)
            .set(username="sentinel_migrator", password=migration_password)
            .render_as_string(hide_password=False)
        )
        runtime_url = (
            make_url(admin_url)
            .set(username="sentinel_runtime", password=runtime_password)
            .render_as_string(hide_password=False)
        )
        with pytest.raises(MigrationPreflightError, match="roles must be distinct"):
            upgrade_checked(migration_url=runtime_url, runtime_url=runtime_url)
        with psycopg.connect(admin_url.replace("+psycopg", ""), autocommit=True) as admin:
            admin.execute("CREATE ROLE sentinel_bypass NOLOGIN BYPASSRLS")
            admin.execute("GRANT sentinel_bypass TO sentinel_runtime")
        with pytest.raises(MigrationPreflightError, match="runtime role"):
            upgrade_checked(migration_url=migration_url, runtime_url=runtime_url)
        with psycopg.connect(admin_url.replace("+psycopg", ""), autocommit=True) as admin:
            assert admin.execute("SELECT to_regclass('public.alembic_version')").fetchone() == (
                None,
            )
            admin.execute("REVOKE sentinel_bypass FROM sentinel_runtime")
            admin.execute("CREATE SCHEMA other")
            admin.execute("GRANT USAGE ON SCHEMA other TO sentinel_runtime")
            admin.execute("ALTER ROLE sentinel_runtime SET search_path = public, other")
        with pytest.raises(MigrationPreflightError, match="schema search paths"):
            upgrade_checked(migration_url=migration_url, runtime_url=runtime_url)
        with psycopg.connect(admin_url.replace("+psycopg", ""), autocommit=True) as admin:
            assert admin.execute("SELECT to_regclass('public.alembic_version')").fetchone() == (
                None,
            )
            admin.execute("ALTER ROLE sentinel_runtime RESET search_path")

        def fail_migration(config, _revision) -> None:
            config.attributes["connection"].execute(
                text("CREATE TABLE preflight_rollback (id INT)")
            )
            raise RuntimeError("simulated migration failure")

        with (
            patch("sentinel.maintenance.migrate.command.upgrade", side_effect=fail_migration),
            pytest.raises(RuntimeError, match="simulated migration failure"),
        ):
            upgrade_checked(migration_url=migration_url, runtime_url=runtime_url)
        with psycopg.connect(admin_url.replace("+psycopg", ""), autocommit=True) as admin:
            assert admin.execute("SELECT to_regclass('public.preflight_rollback')").fetchone() == (
                None,
            )
        upgrade_checked(migration_url=migration_url, runtime_url=runtime_url)
        with psycopg.connect(admin_url.replace("+psycopg", ""), autocommit=True) as admin:
            admin.execute(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public "
                "TO sentinel_runtime"
            )
            admin.execute(
                "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO sentinel_runtime"
            )
        upgrade_checked(migration_url=migration_url, runtime_url=runtime_url)

        engine = create_engine(runtime_url)
        try:
            with engine.connect() as conn:
                role = conn.execute(
                    text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
                ).one()
                assert role == (False, False)
                owner = conn.execute(
                    text(
                        "SELECT tableowner FROM pg_tables "
                        "WHERE schemaname = 'public' AND tablename = 'leadership_epochs'"
                    )
                ).scalar_one()
                assert owner == "sentinel_migrator"

            settings = Settings(database_url=runtime_url, s3_bucket="test")  # type: ignore[call-arg]
            with (
                patch(
                    "sentinel.llm.build_chat_model", return_value=FakeToolCallingModel(responses=[])
                ),
                patch("sentinel.events.retention.S3Archiver", return_value=FakeArchiver()),
            ):
                apps = [create_app(settings=settings), create_app(settings=settings)]
                async with AsyncExitStack() as stack:
                    lifespans = []
                    clients = []
                    for app in apps:
                        lifespan = await stack.enter_async_context(AsyncExitStack())
                        await lifespan.enter_async_context(app.router.lifespan_context(app))
                        client = await lifespan.enter_async_context(
                            httpx.AsyncClient(
                                transport=httpx.ASGITransport(app=app), base_url="http://test"
                            )
                        )
                        lifespans.append(lifespan)
                        clients.append(client)

                    async def wait_for_leader() -> int:
                        while True:
                            statuses = [
                                (await client.get("/readyz")).status_code for client in clients
                            ]
                            assert statuses.count(200) <= 1
                            if statuses.count(200) == 1:
                                return statuses.index(200)
                            await asyncio.sleep(0.1)

                    leader = await asyncio.wait_for(wait_for_leader(), timeout=20)
                    standby = 1 - leader
                    async with tenant_scoped(
                        apps[leader].state.runtime.session_factory, DEFAULT_TENANT_ID
                    ) as (_, repo):
                        gate = await repo.read_write_gate()
                        assert gate is not None and gate.paused
                        await repo.unpause_writes(actor="admin", reason="previous executor checked")

                    await lifespans[leader].aclose()

                    async def wait_for_takeover() -> None:
                        while (await clients[standby].get("/readyz")).status_code != 200:
                            await asyncio.sleep(0.1)

                    await asyncio.wait_for(wait_for_takeover(), timeout=20)
                    async with tenant_scoped(
                        apps[standby].state.runtime.session_factory, DEFAULT_TENANT_ID
                    ) as (_, repo):
                        gate = await repo.read_write_gate()
                        assert gate is not None and gate.paused and gate.changed_by == "leadership"
        finally:
            engine.dispose()
