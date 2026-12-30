from pathlib import Path

import yaml


def test_p3_synthetic_service_is_stdlib_only() -> None:
    source = (Path(__file__).resolve().parents[2] / "p3" / "docker_service.py").read_text()
    assert "http.server" in source
    assert "fastapi" not in source


def test_p3_compose_is_loopback_only() -> None:
    root = Path(__file__).resolve().parents[4]
    compose = yaml.safe_load((root / "docker-compose.p3.yml").read_text())
    service = compose["services"]["p3-synthetic"]
    assert service["ports"] == ["127.0.0.1:8003:8003"]
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]


def test_p3_dockerfile_is_nonroot_and_no_mutating_binary() -> None:
    root = Path(__file__).resolve().parents[4]
    dockerfile = (root / "agents" / "Dockerfile.p3").read_text()
    assert "USER 10004:10004" in dockerfile
    assert "terraform" not in dockerfile.lower()
    assert "psql" not in dockerfile.lower()
