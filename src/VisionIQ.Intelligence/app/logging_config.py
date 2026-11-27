"""Structured (JSON) logging, written to stdout so Docker and Cloud Logging can collect it."""

import logging
import os
import sys

import structlog
from structlog.typing import EventDict, WrappedLogger

# Cloud Logging reads a JSON line's level from "severity" only; without it every line is DEFAULT,
# and a filter or alert on WARNING or ERROR finds nothing.
_SEVERITY = {
    "debug": "DEBUG",
    "info": "INFO",
    "warning": "WARNING",
    "error": "ERROR",
    "exception": "ERROR",
    "critical": "CRITICAL",
}


def add_severity(_: WrappedLogger, __: str, event: EventDict) -> EventDict:
    event["severity"] = _SEVERITY.get(str(event.get("level", "")).lower(), "DEFAULT")
    return event


def configure_logging(level: str = "INFO", fmt: str = "json") -> None:
    """Configure the standard library and structlog: one JSON object per line, or readable text.

    ``fmt="text"`` (LOG_FORMAT=text) renders single readable lines for local runs.
    """
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    text = fmt.lower() == "text"
    renderer = (
        structlog.dev.ConsoleRenderer(colors=False) if text else structlog.processors.JSONRenderer()
    )
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=numeric_level, force=True)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            *([] if text else [add_severity]),
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=False,
    )


def configure_from_environment() -> None:
    """Configure command-line tools from LOG_LEVEL (default INFO) and LOG_FORMAT (json or text)."""
    level = os.environ.get("LOG_LEVEL") or "INFO"
    configure_logging(level, os.environ.get("LOG_FORMAT") or "json")
