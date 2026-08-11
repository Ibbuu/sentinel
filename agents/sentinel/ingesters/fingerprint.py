"""Dedup fingerprints (ADR 0007 §Decision 1).

A fingerprint is a SHA-256 hex digest over a stable, self-describing identity
string. Two rules keep it stable across re-sends of the *same* logical alert:

- keys are sorted, so label/dict ordering never changes the digest;
- values are taken as ``key=value`` pairs, so a missing label keeps its slot
  rather than shifting the meaning of the next one.

We deliberately do **not** use Alertmanager's own ``fingerprint`` — it hashes
the full label set including ``startsAt``, so every re-send differs and dedup
never fires.
"""

import hashlib

# Always part of the Alertmanager identity, even if an operator drops them
# from SENTINEL_ALERT_IDENTITY_LABELS.
_ALWAYS: frozenset[str] = frozenset({"alertname", "namespace"})

# Unit Separator: unambiguous join char that will not appear in label values.
_SEP = "\x1f"


def _digest(parts: list[str]) -> str:
    return hashlib.sha256(_SEP.join(parts).encode("utf-8")).hexdigest()


def alertmanager_fingerprint(labels: dict[str, str], identity_labels: list[str]) -> str:
    """Digest over ``alertname`` + ``namespace`` + the configured identity
    labels' values. Sorted keys → order-independent; missing labels → empty
    value in a stable slot."""
    keys = sorted(_ALWAYS | set(identity_labels))
    return _digest([f"{key}={labels.get(key, '')}" for key in keys])


def manual_fingerprint(description: str, suspected_service: str | None) -> str:
    """Digest over the manual report's ``description`` + ``suspected_service``
    — a double-submit of the same report dedups; two different reports do
    not collide."""
    return _digest([f"description={description}", f"suspected_service={suspected_service or ''}"])
