"""Alertmanager webhook ingester (ADR 0005, 0007).

Alertmanager posts ``{"alerts": [{labels, annotations, status, startsAt},
...]}``. This ingester parses **one** firing alert into a trigger; the route
is responsible for iterating ``alerts`` and skipping ``status == "resolved"``.
The fingerprint is computed from the configured identity labels (ADR 0007),
never from Alertmanager's own volatile ``fingerprint``.
"""

from typing import Any
from uuid import uuid4

from sentinel.events.catalog import AlertReceivedPayload, EventType
from sentinel.ingesters.base import IncidentTrigger
from sentinel.ingesters.fingerprint import alertmanager_fingerprint


class AlertmanagerIngester:
    source = "alertmanager"

    def __init__(self, identity_labels: list[str]) -> None:
        self._identity_labels = identity_labels

    def parse(self, raw: dict[str, Any]) -> IncidentTrigger:
        labels: dict[str, str] = raw.get("labels", {})
        annotations: dict[str, str] = raw.get("annotations", {})
        alertname = labels.get("alertname", "unknown")
        return IncidentTrigger(
            alert_source=self.source,
            fingerprint=alertmanager_fingerprint(labels, self._identity_labels),
            correlation_id=uuid4(),
            alert_payload=raw,
            receipt_event_type=EventType.ALERT_RECEIVED,
            receipt_payload=AlertReceivedPayload(
                alertname=alertname, labels=labels, annotations=annotations
            ).model_dump(),
        )
