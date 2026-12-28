"""Production logging initialization and filtering."""

import json
import os
import subprocess
import sys

import pytest


def test_structured_logging_respects_level() -> None:
    script = """
from sentinel.log import configure_logging, get_logger
configure_logging("WARNING")
log = get_logger("test")
log.info("not-visible", detail="hidden")
log.warning("visible", count=3)
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    lines = result.stdout.splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["event"] == "visible"
    assert record["level"] == "warning"
    assert record["count"] == 3
    assert "timestamp" in record


def test_invalid_logging_level_fails_explicitly() -> None:
    from sentinel.log import configure_logging

    with pytest.raises(ValueError, match="logging level"):
        configure_logging("not-a-level")


def test_uvicorn_trace_level_allows_structured_debug() -> None:
    script = """
from sentinel.log import configure_logging, get_logger
configure_logging("TRACE")
get_logger("test").debug("visible")
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert json.loads(result.stdout)["event"] == "visible"


def test_production_entrypoint_configures_logging_before_server() -> None:
    script = """
from unittest.mock import patch
with (
    patch("sentinel.log.configure_logging") as configure,
    patch("uvicorn.run") as run,
):
    from sentinel.api import main
    main.main()
    configure.assert_called_once_with("WARNING")
    run.assert_called_once()
    assert run.call_args.kwargs["log_level"] == "warning"
"""
    env = os.environ | {
        "SENTINEL_DATABASE_URL": "postgresql+psycopg://user:pass@localhost/db",
        "SENTINEL_S3_BUCKET": "test",
        "SENTINEL_LOG_LEVEL": "WARNING",
    }
    subprocess.run(
        [sys.executable, "-c", script], env=env, check=True, capture_output=True, text=True
    )


def test_asgi_import_configures_structured_logging() -> None:
    script = """
import sentinel.api.main
from sentinel.log import get_logger
get_logger("test").warning("startup-logging-ready", count=1)
"""
    env = os.environ | {
        "SENTINEL_DATABASE_URL": "postgresql+psycopg://user:pass@localhost/db",
        "SENTINEL_S3_BUCKET": "test",
        "SENTINEL_LOG_LEVEL": "WARNING",
    }
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, check=True, capture_output=True, text=True
    )
    record = json.loads(result.stdout)
    assert record["event"] == "startup-logging-ready"
    assert record["count"] == 1
