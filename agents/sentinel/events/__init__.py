"""Event vocabulary and the transactional outbox (ADR 0004 + amendment).

The envelope (:mod:`sentinel.events.envelope`) and catalog
(:mod:`sentinel.events.catalog`) define *what* an event is. The outbox
(:mod:`sentinel.events.outbox`) writes an event and its per-subscriber
delivery rows in the same transaction as the domain change. The relay
(:mod:`sentinel.events.relay`) delivers each ``(event, subscriber)`` pair
independently, with backoff and dead-lettering. The registry
(:mod:`sentinel.events.registry`) records which subscribers care about which
event types. Retention (:mod:`sentinel.events.retention`) archives aged
events to S3.
"""
