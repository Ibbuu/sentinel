"""Slack egress adapter (ADR 0005 §Egress, ADR 0006 §Consequences, ADR 0007).

Phase 1 Slack is **notification-only**: it subscribes to ``ApprovalRequested``
and posts a message to an incoming webhook whose body links back to
``sentinel approvals show <id>`` — the CLI is the actionable surface, Slack is
just the nudge. Interactive approvals (buttons, slash commands via a Slack MCP
server) are Phase 5.5.

The adapter satisfies :class:`~sentinel.egress.base.EgressAdapter`: the relay
calls :meth:`on_event` per delivery, and a raised exception is how a failed
POST becomes an attempts++ / backoff on that subscriber's delivery row —
without touching any other subscriber. The HTTP call is injected
(:data:`SlackTransport`) so the whole adapter is testable without a network.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from sentinel.events.catalog import ApprovalRequestedPayload, EventType
from sentinel.events.envelope import Event

#: ``(webhook_url, json_body) -> HTTP status code``. Injected so tests supply
#: a fake; production uses :func:`httpx_transport`.
SlackTransport = Callable[[str, dict[str, Any]], Awaitable[int]]

#: Registration identity for the subscriber registry.
SUBSCRIBER_NAME = "slack"
EVENT_TYPES = frozenset({EventType.APPROVAL_REQUESTED.value})


class SlackDeliveryError(RuntimeError):
    """The webhook POST returned a non-2xx status. Raised so the relay retries."""


async def httpx_transport(url: str, body: dict[str, Any]) -> int:
    """Default transport: POST the JSON body to the webhook, return the status."""
    import httpx

    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.post(url, json=body)
        return response.status_code


class SlackEgressAdapter:
    def __init__(self, webhook_url: str, *, transport: SlackTransport | None = None) -> None:
        self._webhook_url = webhook_url
        self._transport = transport or httpx_transport

    async def on_event(self, event: Event) -> None:
        # The registry only delivers the declared types, but guard anyway so a
        # misconfiguration is inert rather than a crash loop.
        if event.event_type != EventType.APPROVAL_REQUESTED.value:
            return
        payload = ApprovalRequestedPayload.model_validate(event.payload)
        status = await self._transport(self._webhook_url, _message(payload))
        if status >= 400:
            raise SlackDeliveryError(f"slack webhook returned HTTP {status}")


def _message(payload: ApprovalRequestedPayload) -> dict[str, Any]:
    text = (
        f":rotating_light: *Approval requested* — incident `{payload.incident_id}` "
        f"(risk {payload.risk_score:.2f}).\n"
        f"Review and decide: `sentinel approvals show {payload.approval_id}`"
    )
    return {"text": text}
