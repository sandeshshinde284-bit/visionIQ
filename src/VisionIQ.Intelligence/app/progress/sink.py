"""Progress of a run while it is running.

A run stores its result once, at the end. Until then nothing outside this service can tell what it
is doing, which is why a ticket moved to Active looked like nothing was happening. Each stage is
therefore also written, as it is reached, to ``knowledge.run_progress``: the stage, the part of the
system that did the work, and a few facts (counts, file names, outcomes, durations). The API reads
those rows for the run page; they are not part of the result and nothing is decided from them.

Rules:

* A progress write never fails or slows a run: every error is swallowed and logged once.
* No source code, no diff and no model text. Strings are masked (``redact``) and cut, and a
  payload that is too large is replaced by a note.
* Stages are recorded with ``record(...)`` from anywhere in a run. The worker binds the run with
  ``progress_scope``; outside a scope (command line, tests) ``record`` does nothing.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Literal, Protocol
from uuid import UUID

import structlog

from app.knowledge.redaction import redact

Component = Literal[
    "api", "pubsub", "intelligence", "database", "model", "sandbox", "developer_machine"
]
Status = Literal["started", "done", "failed"]

MAX_TEXT_CHARS = 500
MAX_LIST_ITEMS = 20
MAX_PAYLOAD_BYTES = 6000  # the table refuses 8192; this leaves room for jsonb's own overhead
MASK_WINDOW_CHARS = 4000  # masked before it is cut, so a secret is never cut in half
# After a failed write nothing is written for this long: with the database down, every stage
# would otherwise wait for a connection, and a fix run has more than a hundred stages.
PAUSE_SECONDS = 60.0

INSERT_SQL = """
INSERT INTO knowledge.run_progress (run_id, attempt, seq, stage, component, status, payload)
VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
ON CONFLICT (run_id, attempt, seq) DO NOTHING
"""


class ProgressSink(Protocol):
    def write(
        self,
        run_id: UUID,
        attempt: int,
        seq: int,
        stage: str,
        component: str,
        status: str,
        payload: dict[str, Any],
    ) -> None: ...


class NullProgressSink:
    """Records nothing."""

    def write(self, *_: object, **__: object) -> None:
        return None


class PostgresProgressSink:
    """One short transaction per stage, on a connection of its own, so a stage is visible at
    once and survives the run crashing afterwards."""

    def __init__(self, connect: Callable[[], Any]) -> None:
        self._connect = connect

    def write(
        self,
        run_id: UUID,
        attempt: int,
        seq: int,
        stage: str,
        component: str,
        status: str,
        payload: dict[str, Any],
    ) -> None:
        with self._connect() as connection:
            # A slow database must not hold a run up for a line of progress.
            connection.execute("SET LOCAL statement_timeout = '2s'")
            connection.execute(
                INSERT_SQL,
                (run_id, attempt, seq, stage, component, status, json.dumps(payload)),
            )


class _Recorder:
    def __init__(self, sink: ProgressSink, run_id: UUID, attempt: int) -> None:
        self.sink = sink
        self.run_id = run_id
        self.attempt = attempt
        self.seq = 0
        self.failed = False
        self.paused_until = 0.0


_current: ContextVar[_Recorder | None] = ContextVar("visioniq_progress", default=None)


@contextmanager
def progress_scope(sink: ProgressSink | None, run_id: UUID | None, attempt: int) -> Iterator[None]:
    """Bind the run whose stages ``record`` writes. With no sink or no run id, nothing is bound."""
    if sink is None or run_id is None:
        yield
        return
    token = _current.set(_Recorder(sink, run_id, attempt))
    try:
        yield
    finally:
        _current.reset(token)


def record(stage: str, component: Component, status: Status = "done", **facts: Any) -> None:
    """Write one stage of the bound run. Never raises."""
    recorder = _current.get()
    if recorder is None:
        return
    recorder.seq += 1
    if time.monotonic() < recorder.paused_until:
        return
    try:
        recorder.sink.write(
            recorder.run_id,
            recorder.attempt,
            recorder.seq,
            stage,
            component,
            status,
            safe_payload(facts),
        )
    except Exception as error:  # the run goes on without its progress line
        recorder.paused_until = time.monotonic() + PAUSE_SECONDS
        if not recorder.failed:
            # Once per run: a database that is down would otherwise fill the log.
            recorder.failed = True
            structlog.get_logger().warning(
                "progress_not_recorded", stage=stage, error_type=type(error).__name__
            )


def safe_payload(facts: dict[str, Any]) -> dict[str, Any]:
    """``facts`` as the run page may show them: plain values only, text masked and cut."""
    payload = {
        key: value for key, value in ((k, _safe(v)) for k, v in facts.items()) if value is not None
    }
    if len(json.dumps(payload).encode("utf-8")) > MAX_PAYLOAD_BYTES:
        return {"note": "details left out: too large"}
    return payload


def _safe(value: Any) -> Any:
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None  # jsonb has no NaN
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, list | tuple | set | frozenset):
        items = [_safe(item) for item in list(value)[:MAX_LIST_ITEMS]]
        return [item for item in items if not isinstance(item, dict | list)]
    if isinstance(value, dict):
        return {
            str(key)[:60]: item
            for key, item in ((k, _safe(v)) for k, v in list(value.items())[:MAX_LIST_ITEMS])
            if not isinstance(item, dict | list)
        }
    return _text(str(value))


def _text(value: str) -> str:
    # jsonb refuses a NUL character; one in a test's output must not cost the whole row.
    masked = redact(value[:MASK_WINDOW_CHARS].replace("\x00", "")).text
    return masked[:MAX_TEXT_CHARS]
