"""Attachment registration must commit with its operator event."""

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.api.auth import Principal, Role
from sentinel.api.routes.incidents import create_attachment
from sentinel.api.schemas import AttachmentRequest
from sentinel.config import Settings
from sentinel.db.models import Event, ManualReportAttachment
from sentinel.db.repository import tenant_scoped
from sentinel.tenancy import DEFAULT_TENANT_ID
from sentinel.tests.integration.test_durable_approval_integration import _approval, _runtime

pytestmark = pytest.mark.integration


async def test_attachment_registration_event_and_failure_rollback(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    incident_id, approval_id = await _approval(session_factory)
    runtime, _ = _runtime(session_factory, approval_id)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (_, repo):
        await repo.add_manual_report(
            incident_id=incident_id,
            description="test",
            severity="sev3",
            suspected_service=None,
            suspected_namespace=None,
            tags=[],
        )
    settings = Settings(database_url="postgresql+psycopg://localhost/db", s3_bucket="test")
    operator = Principal(sub="operator", email=None, groups=[], role=Role.operator)
    body = AttachmentRequest(filename="evidence.txt", content_type="text/plain", size_bytes=5)
    monkeypatch.setattr("sentinel.api.routes.incidents.presigned_put_url", lambda **_: "signed-url")
    result = await create_attachment(incident_id, body, runtime, settings, operator)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        event = (
            await session.execute(
                select(Event).where(
                    Event.event_type == "AttachmentRegistered",
                    Event.aggregate_id == result.attachment_id,
                )
            )
        ).scalar_one()
        assert event.event_metadata["actor"] == "operator"
        assert event.payload["incident_id"] == str(incident_id)
        assert "signed-url" not in str(event.payload)
    monkeypatch.setattr(
        "sentinel.api.routes.incidents.emit", AsyncMock(side_effect=RuntimeError("audit failure"))
    )
    with pytest.raises(RuntimeError, match="audit failure"):
        await create_attachment(incident_id, body, runtime, settings, operator)
    async with tenant_scoped(session_factory, DEFAULT_TENANT_ID) as (session, _):
        rows = (await session.execute(select(ManualReportAttachment))).scalars().all()
        assert [row.id for row in rows] == [result.attachment_id]
