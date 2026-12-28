"""Structured logging (design §10 — structlog from day one).

JSON output in production, key-value pairs on every line. Call
:func:`configure_logging` once at process startup; library/module code just
calls :func:`get_logger`. Not calling ``configure_logging`` is safe —
structlog falls back to sane defaults.
"""

import logging
import sys

import structlog


def configure_logging(level: str = "INFO", *, json_output: bool = True) -> None:
    """Configure structlog once at startup."""

    level_name = level.upper()
    levels = {
        "TRACE": logging.DEBUG,
        "DEBUG": logging.DEBUG,
        "INFO": logging.INFO,
        "WARNING": logging.WARNING,
        "ERROR": logging.ERROR,
        "CRITICAL": logging.CRITICAL,
    }
    if level_name not in levels:
        raise ValueError(f"invalid logging level: {level!r}")
    log_level = levels[level_name]
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=log_level)
    renderer: structlog.types.Processor = (
        structlog.processors.JSONRenderer() if json_output else structlog.dev.ConsoleRenderer()
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """A bound logger. Attach context as keyword arguments to each call, e.g.
    ``log.error("event.dead_lettered", event_id=..., subscriber=...)``."""

    return structlog.get_logger(name)
