"""Manual incident-report ingester (ADR 0005, 0007).

Parses an operator-submitted report (validated against the catalog's
``IncidentReportedManuallyPayload``) into a trigger. The fingerprint is over
``description`` + ``suspected_service`` so a double-submit dedups.
"""

from typing import Any
from uuid import uuid4

from sentinel.events.catalog import EventType, IncidentReportedManuallyPayload
from sentinel.ingesters.base import IncidentTrigger, ManualReportData
from sentinel.ingesters.fingerprint import manual_fingerprint


class ManualIngester:
    source = "manual"

    def parse(self, raw: dict[str, Any]) -> IncidentTrigger:
        report = IncidentReportedManuallyPayload.model_validate(raw)
        return IncidentTrigger(
            alert_source=self.source,
            fingerprint=manual_fingerprint(report.description, report.suspected_service),
            correlation_id=uuid4(),
            alert_payload=raw,
            reported_by=report.reported_by,
            receipt_event_type=EventType.INCIDENT_REPORTED_MANUALLY,
            receipt_payload=report.model_dump(),
            manual_report=ManualReportData(
                description=report.description,
                severity=report.severity,
                suspected_service=report.suspected_service,
                suspected_namespace=report.suspected_namespace,
                tags=report.tags,
            ),
        )
