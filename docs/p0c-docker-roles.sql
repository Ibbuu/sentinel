-- Illustrative non-superuser Postgres roles for Docker validation.
-- Run against a disposable database after migrations. These names are examples;
-- customer deployments must use separately provisioned Secret credentials.

CREATE ROLE sentinel_migrator LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD 'replace-in-secure-test-only';
CREATE ROLE sentinel_runtime LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD 'replace-in-secure-test-only';

GRANT USAGE, CREATE ON SCHEMA public TO sentinel_migrator;

GRANT USAGE ON SCHEMA public TO sentinel_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO sentinel_runtime;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO sentinel_runtime;

-- Audit retention/archival changes should be operator-admin controlled.
-- Runtime role should not receive DELETE on protected audit tables.
REVOKE DELETE ON audit_streams, audit_records, audit_retention, audit_archives
FROM sentinel_runtime;
REVOKE INSERT, UPDATE, DELETE ON deployment_identity FROM sentinel_runtime;
