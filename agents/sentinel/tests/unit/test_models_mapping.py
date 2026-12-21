"""Unit tests proving the ORM mirrors the ADR 0004 table set.

These are structural (they inspect ``Base.metadata``), so they need no DB.
The integration tier proves the models actually agree with the migration
against a real Postgres.
"""

from sentinel.db.models import ALL_TABLES, Base, Event


def test_all_adr0004_tables_are_mapped() -> None:
    mapped = set(Base.metadata.tables.keys())
    for table in ALL_TABLES:
        assert table in mapped, f"{table} is not mapped"
    # 11 from 0001, plus event_deliveries, write_gates and leadership_epochs.
    assert len(ALL_TABLES) == 14
    assert "event_deliveries" in ALL_TABLES


def test_tenant_id_present_on_every_table_except_tenants() -> None:
    for name, table in Base.metadata.tables.items():
        if name == "tenants":
            assert "tenant_id" not in table.columns
        else:
            assert "tenant_id" in table.columns, f"{name} is missing tenant_id"


def test_event_metadata_maps_to_reserved_metadata_column() -> None:
    columns = {c.name for c in Base.metadata.tables["events"].columns}
    # The DB column is literally "metadata"; the attribute is renamed because
    # "metadata" is reserved on the declarative base.
    assert "metadata" in columns
    assert Event.event_metadata.property.columns[0].name == "metadata"


def test_events_primary_key_is_bigint() -> None:
    id_col = Base.metadata.tables["events"].columns["id"]
    assert id_col.primary_key
    assert "BIGINT" in id_col.type.compile().upper()
