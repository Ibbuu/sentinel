"""Incident ingesters (ADR 0005, 0007): raw payload → normalized trigger."""

from sentinel.ingesters.alertmanager import AlertmanagerIngester
from sentinel.ingesters.base import IncidentTrigger, Ingester, ManualReportData
from sentinel.ingesters.manual import ManualIngester

__all__ = [
    "AlertmanagerIngester",
    "IncidentTrigger",
    "Ingester",
    "ManualIngester",
    "ManualReportData",
]
