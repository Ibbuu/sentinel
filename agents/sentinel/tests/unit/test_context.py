"""Unit tests for incident-context extraction (ADR 0011)."""

from sentinel.graph.context import incident_focus, incident_namespace
from sentinel.graph.state import TriggerRef


def test_alert_focus_from_nested_labels() -> None:
    trigger = TriggerRef(
        kind="alert",
        payload={"labels": {"alertname": "PodCrash", "namespace": "boutique", "pod": "cart"}},
    )
    focus = incident_focus(trigger)
    assert "alertname=PodCrash" in focus
    assert "namespace=boutique" in focus
    assert "pod=cart" in focus
    assert incident_namespace(trigger) == "boutique"


def test_alert_focus_from_flat_labels() -> None:
    trigger = TriggerRef(kind="alert", payload={"alertname": "PodCrash", "namespace": "boutique"})
    assert "alertname=PodCrash" in incident_focus(trigger)
    assert incident_namespace(trigger) == "boutique"


def test_alert_with_no_labels() -> None:
    trigger = TriggerRef(kind="alert", payload={})
    assert "no identifying labels" in incident_focus(trigger)
    assert incident_namespace(trigger) is None


def test_manual_focus() -> None:
    trigger = TriggerRef(
        kind="manual",
        payload={
            "suspected_service": "cartservice",
            "suspected_namespace": "boutique",
            "description": "checkout failing",
        },
    )
    focus = incident_focus(trigger)
    assert "service=cartservice" in focus
    assert "checkout failing" in focus
    assert incident_namespace(trigger) == "boutique"
