"""Postgres data layer: ORM models, async engine, repository functions.

Two structural rules from the design (§2) hold here:

* Every DB access goes through a repository function in
  :mod:`sentinel.db.repository`; nothing else builds queries directly.
* Raw SQL lives only in the migration (:mod:`sentinel.db.migrations`). The
  ORM models mirror the schema for *querying*; they do not own the DDL
  (indexes, CHECK constraints, seed data) — the migration does.
"""
