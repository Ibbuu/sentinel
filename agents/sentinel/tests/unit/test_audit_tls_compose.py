from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]


def test_tls_compose_loopback_and_caps() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.audit-tls.yml").read_text())
    collector = compose["services"]["audit-collector"]
    proxy = compose["services"]["audit-tls"]
    assert collector["read_only"] is True
    assert collector["cap_drop"] == ["ALL"]
    assert collector["expose"] == ["8001"]
    assert proxy["ports"] == ["127.0.0.1:8443:8443"]
    assert proxy["volumes"][0].startswith("${AUDIT_TLS_DIR:")
    assert proxy["volumes"][1] == "./nginx-audit-tls.conf:/etc/nginx/conf.d/default.conf:ro"
    assert proxy["security_opt"] == ["no-new-privileges:true"]


def test_tls_nginx_requires_tls12_and_proxy_nonce() -> None:
    config = (ROOT / "nginx-audit-tls.conf").read_text()
    assert "listen 8443 ssl;" in config
    assert "ssl_protocols TLSv1.2 TLSv1.3;" in config
    assert "proxy_set_header Authorization $http_authorization;" in config
    assert "proxy_set_header X-Sentinel-Audit-Nonce $http_x_sentinel_audit_nonce;" in config
    assert "proxy_pass http://audit-collector:8001;" in config


def test_docker_role_example_is_separate_and_no_audit_delete() -> None:
    sql = (ROOT / "docs" / "p0c-docker-roles.sql").read_text()
    assert "CREATE ROLE sentinel_migrator" in sql
    assert "CREATE ROLE sentinel_runtime" in sql
    assert "NOSUPERUSER NOBYPASSRLS" in sql
    assert "REVOKE DELETE ON audit_streams, audit_records, audit_retention, audit_archives" in sql
    assert "REVOKE INSERT, UPDATE, DELETE ON deployment_identity" in sql
