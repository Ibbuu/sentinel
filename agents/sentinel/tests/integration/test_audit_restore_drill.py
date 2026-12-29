"""Disposable Postgres snapshot drills; no customer backup systems are exercised."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import uuid4

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

from sentinel.audit.collector import AuditCollectorClient
from sentinel.audit.dispatch import dispatch_next_checkpoint, reconcile_collector_head
from sentinel.db.engine import create_session_factory
from sentinel.db.models import LeadershipEpoch
from sentinel.db.repository import AuditLedgerConflict, tenant_scoped
from sentinel.ha.token import LeadershipToken
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.test_audit_ledger import action
from sentinel.tests.unit.audit_collector_reference import ReferenceCollector

pytestmark = pytest.mark.integration
TOKEN = "a" * 32


@dataclass
class SnapshotDatabases:
    source_url: str
    restore_url: str
    admin: sa.Engine
    source_name: str
    restore_name: str
    restore_created: bool = False

    def snapshot(self) -> None:
        with self.admin.connect() as conn:
            conn.execute(
                sa.text(f'CREATE DATABASE "{self.restore_name}" TEMPLATE "{self.source_name}"')
            )
        self.restore_created = True


@pytest.fixture
async def snapshot_databases(
    postgres_url: str, migration_config: Config
) -> AsyncIterator[SnapshotDatabases]:
    source_name = f"sentinel_dr_source_{uuid4().hex}"
    restore_name = f"sentinel_dr_restore_{uuid4().hex}"
    url = sa.make_url(postgres_url)
    admin = sa.create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    source_url = url.set(database=source_name).render_as_string(hide_password=False)
    restore_url = url.set(database=restore_name).render_as_string(hide_password=False)
    databases = SnapshotDatabases(source_url, restore_url, admin, source_name, restore_name)
    source_created = False
    try:
        with admin.connect() as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{source_name}"'))
        source_created = True
        migration_config.set_main_option("sqlalchemy.url", source_url.replace("%", "%%"))
        command.upgrade(migration_config, "head")
        yield databases
    finally:
        try:
            with admin.connect() as conn:
                if databases.restore_created:
                    conn.execute(sa.text(f'DROP DATABASE "{restore_name}"'))
                if source_created:
                    conn.execute(sa.text(f'DROP DATABASE "{source_name}"'))
        finally:
            admin.dispose()


async def test_restored_snapshot_retries_remote_acknowledgement(
    snapshot_databases: SnapshotDatabases,
) -> None:
    source_url, restore_url = snapshot_databases.source_url, snapshot_databases.restore_url
    source_engine = create_async_engine(source_url)
    factory = create_session_factory(source_engine)
    stream_id = uuid4()
    token = LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1)
    try:
        async with tenant_scoped(factory, DEFAULT_TENANT_ID) as (session, repo):
            session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))
            await repo.initialize_audit_stream(stream_id)
            first = (await repo.append_audit_action(action())).checkpoint()
            await repo.append_audit_action(action())
    finally:
        await source_engine.dispose()
    snapshot_databases.snapshot()

    reference = ReferenceCollector(TOKEN, DEFAULT_TENANT_ID)
    reference.enroll(stream_id)
    restore_engine = create_async_engine(restore_url)
    restored = create_session_factory(restore_engine)
    try:
        async with AuditCollectorClient(
            "https://collector.example/checkpoints",
            SecretStr(TOKEN),
            transport=httpx.MockTransport(reference.handle),
        ) as collector:
            await collector.send(first)
            report = await reconcile_collector_head(restored, token, stream_id, collector)
            assert report.external_sequence == 1
            assert report.local_acknowledged_sequence == 0
            assert report.unanchored_records == 1
            assert await dispatch_next_checkpoint(restored, token, collector)
            assert await dispatch_next_checkpoint(restored, token, collector)
            assert not await dispatch_next_checkpoint(restored, token, collector)
            report = await reconcile_collector_head(restored, token, stream_id, collector)
            assert report.external_sequence == report.local_acknowledged_sequence == 2
            assert report.unanchored_records == 0
    finally:
        await restore_engine.dispose()


async def test_restored_snapshot_behind_external_checkpoint_is_rejected(
    snapshot_databases: SnapshotDatabases,
) -> None:
    source_url, restore_url = snapshot_databases.source_url, snapshot_databases.restore_url
    source_engine = create_async_engine(source_url)
    factory = create_session_factory(source_engine)
    stream_id = uuid4()
    token = LeadershipToken(tenant_id=DEFAULT_TENANT_ID, epoch=1)
    try:
        async with tenant_scoped(factory, DEFAULT_TENANT_ID) as (session, repo):
            session.add(LeadershipEpoch(tenant_id=DEFAULT_TENANT_ID, epoch=1))
            await repo.initialize_audit_stream(stream_id)
            first = (await repo.append_audit_action(action())).checkpoint()
    finally:
        await source_engine.dispose()
    snapshot_databases.snapshot()

    source_engine = create_async_engine(source_url)
    try:
        async with tenant_scoped(create_session_factory(source_engine), DEFAULT_TENANT_ID) as (
            _,
            repo,
        ):
            second = (await repo.append_audit_action(action())).checkpoint()
    finally:
        await source_engine.dispose()
    reference = ReferenceCollector(TOKEN, DEFAULT_TENANT_ID)
    reference.enroll(stream_id)
    restore_engine = create_async_engine(restore_url)
    try:
        async with AuditCollectorClient(
            "https://collector.example/checkpoints",
            SecretStr(TOKEN),
            transport=httpx.MockTransport(reference.handle),
        ) as collector:
            await collector.send(first)
            await collector.send(second)
            with pytest.raises(AuditLedgerConflict, match="external checkpoint"):
                await reconcile_collector_head(
                    create_session_factory(restore_engine), token, stream_id, collector
                )
    finally:
        await restore_engine.dispose()
