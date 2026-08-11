"""Unit tests for the ingesters + dedup fingerprints (ADR 0007)."""

from sentinel.events.catalog import EventType
from sentinel.ingesters import AlertmanagerIngester, ManualIngester
from sentinel.ingesters.fingerprint import alertmanager_fingerprint, manual_fingerprint

_IDENTITY = ["alertname", "namespace", "pod"]


def _alert(**labels: str) -> dict[str, object]:
    return {"labels": labels, "annotations": {"summary": "x"}, "status": "firing"}


# --- fingerprint stability -------------------------------------------------


def test_alertmanager_fingerprint_is_label_order_independent() -> None:
    a = alertmanager_fingerprint(
        {"alertname": "PodCrash", "namespace": "boutique", "pod": "cart-1"}, _IDENTITY
    )
    b = alertmanager_fingerprint(
        {"pod": "cart-1", "namespace": "boutique", "alertname": "PodCrash"}, _IDENTITY
    )
    assert a == b


def test_alertmanager_fingerprint_ignores_non_identity_labels() -> None:
    base = {"alertname": "PodCrash", "namespace": "boutique", "pod": "cart-1"}
    assert alertmanager_fingerprint(base, _IDENTITY) == alertmanager_fingerprint(
        {**base, "severity": "critical", "job": "kubelet"}, _IDENTITY
    )


def test_alertmanager_fingerprint_changes_with_identity_value() -> None:
    a = alertmanager_fingerprint(
        {"alertname": "PodCrash", "namespace": "b", "pod": "cart-1"}, _IDENTITY
    )
    b = alertmanager_fingerprint(
        {"alertname": "PodCrash", "namespace": "b", "pod": "cart-2"}, _IDENTITY
    )
    assert a != b


def test_alertmanager_identity_labels_config_matters() -> None:
    labels = {"alertname": "PodCrash", "namespace": "b", "pod": "cart-1"}
    # Dropping "pod" from the identity set makes two different pods dedup together.
    assert alertmanager_fingerprint(labels, ["alertname", "namespace"]) == alertmanager_fingerprint(
        {**labels, "pod": "cart-2"}, ["alertname", "namespace"]
    )


def test_manual_fingerprint_distinguishes_reports() -> None:
    assert manual_fingerprint("db is down", "cartservice") == manual_fingerprint(
        "db is down", "cartservice"
    )
    assert manual_fingerprint("db is down", "cartservice") != manual_fingerprint(
        "db is down", "checkoutservice"
    )


# --- ingester parse --------------------------------------------------------


def test_alertmanager_ingester_parses_to_trigger() -> None:
    trigger = AlertmanagerIngester(_IDENTITY).parse(
        _alert(alertname="PodCrash", namespace="boutique", pod="cart-1")
    )
    assert trigger.alert_source == "alertmanager"
    assert trigger.receipt_event_type is EventType.ALERT_RECEIVED
    assert trigger.receipt_payload["alertname"] == "PodCrash"
    assert trigger.manual_report is None
    assert trigger.fingerprint == alertmanager_fingerprint(
        {"alertname": "PodCrash", "namespace": "boutique", "pod": "cart-1"}, _IDENTITY
    )


def test_manual_ingester_parses_to_trigger_with_report() -> None:
    trigger = ManualIngester().parse(
        {
            "description": "checkout latency spiking",
            "severity": "sev2",
            "suspected_service": "checkoutservice",
            "reported_by": "ibrahim",
            "tags": ["latency"],
        }
    )
    assert trigger.alert_source == "manual"
    assert trigger.receipt_event_type is EventType.INCIDENT_REPORTED_MANUALLY
    assert trigger.reported_by == "ibrahim"
    assert trigger.manual_report is not None
    assert trigger.manual_report.suspected_service == "checkoutservice"
    assert trigger.fingerprint == manual_fingerprint("checkout latency spiking", "checkoutservice")
