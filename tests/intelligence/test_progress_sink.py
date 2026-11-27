"""Run progress: each stage of a run is written as it is reached, and never at the run's cost."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from defect_support import SAFE_FIX, TEST_ANSWER
from test_defect_pipeline import run

from app import progress
from app.progress.sink import (
    INSERT_SQL,
    MAX_PAYLOAD_BYTES,
    PAUSE_SECONDS,
    PostgresProgressSink,
    safe_payload,
)

RUN = uuid.UUID("11111111-2222-3333-4444-555555555555")


class Recording:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def write(self, run_id, attempt, seq, stage, component, status, payload) -> None:
        self.rows.append(
            {
                "run_id": run_id,
                "attempt": attempt,
                "seq": seq,
                "stage": stage,
                "component": component,
                "status": status,
                "payload": payload,
            }
        )


class Broken:
    def __init__(self) -> None:
        self.calls = 0

    def write(self, *_: object) -> None:
        self.calls += 1
        raise OSError("database is down, host=secret-host")


def test_outside_a_run_nothing_is_recorded() -> None:
    progress.record("fix_started", "intelligence")  # no scope: no error, nothing written


def test_stages_are_numbered_in_order_for_the_run_and_attempt_in_scope() -> None:
    sink = Recording()

    with progress.progress_scope(sink, RUN, attempt=2):
        progress.record("fix_started", "intelligence", ticket_id="4711")
        progress.record("sandbox_run", "sandbox", "started", execution_id="X1")
    progress.record("fix_finished", "intelligence")  # the scope has ended

    assert [(r["seq"], r["stage"], r["status"]) for r in sink.rows] == [
        (1, "fix_started", "done"),
        (2, "sandbox_run", "started"),
    ]
    assert {(r["run_id"], r["attempt"]) for r in sink.rows} == {(RUN, 2)}


def test_without_a_sink_or_a_run_id_the_scope_binds_nothing() -> None:
    sink = Recording()

    with progress.progress_scope(None, RUN, 1):
        progress.record("fix_started", "intelligence")
    with progress.progress_scope(sink, None, 1):
        progress.record("fix_started", "intelligence")

    assert sink.rows == []


def test_a_sink_that_fails_never_fails_the_run_and_is_left_alone_for_a_while(
    capsys, monkeypatch
) -> None:
    sink = Broken()
    now = [1000.0]
    monkeypatch.setattr("app.progress.sink.time.monotonic", lambda: now[0])

    with progress.progress_scope(sink, RUN, 1):
        progress.record("fix_started", "intelligence")
        progress.record("workspace_ready", "intelligence")  # skipped: the database is down
        assert sink.calls == 1
        now[0] += PAUSE_SECONDS + 1
        progress.record("fix_finished", "intelligence")  # tried again: it may be back

    assert sink.calls == 2
    logged = capsys.readouterr().out
    assert logged.count("progress_not_recorded") == 1
    assert "secret-host" not in logged  # the error's type only, never its message


def test_the_payload_keeps_plain_facts_masks_text_and_drops_what_is_too_large() -> None:
    payload = safe_payload(
        {
            "outcome": "FAIL_TARGET_SIGNATURE",
            "duration_ms": 4120,
            "files": ["src/a.vue", "src/b.vue"],
            "failure": "AssertionError: expected inactive, token=ghp_" + "a" * 36,
            "nothing": None,
            "nested": {"deep": {"deeper": 1}, "kept": 2},
        }
    )

    assert payload["outcome"] == "FAIL_TARGET_SIGNATURE" and payload["duration_ms"] == 4120
    assert payload["files"] == ["src/a.vue", "src/b.vue"]
    assert "ghp_" not in json.dumps(payload) and "AssertionError" in payload["failure"]
    assert "nothing" not in payload and payload["nested"] == {"kept": 2}

    long = safe_payload({"failure": "x" * 5000})
    assert len(long["failure"]) <= 500

    huge = safe_payload({f"k{i}": "y" * 400 for i in range(40)})
    assert huge == {"note": "details left out: too large"}
    assert len(json.dumps(huge)) < MAX_PAYLOAD_BYTES


def test_text_is_masked_before_it_is_cut_and_values_jsonb_refuses_are_left_out() -> None:
    secret = "token=ghp_" + "b" * 36
    straddling = "x" * 480 + " " + secret  # the secret crosses the 500 character cut

    payload = safe_payload({"failure": straddling, "ratio": float("nan"), "text": "a\x00b"})

    assert "ghp_" not in payload["failure"] and len(payload["failure"]) <= 500
    assert "ratio" not in payload
    assert payload["text"] == "ab"
    json.dumps(payload, allow_nan=False)


def test_a_stage_is_one_short_transaction_of_its_own() -> None:
    statements: list[tuple[str, Any]] = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_: object) -> None:
            statements.append(("commit", None))

        def execute(self, sql, parameters=None):
            statements.append((sql, parameters))

    PostgresProgressSink(Connection).write(
        RUN, 1, 3, "sandbox_run", "sandbox", "done", {"outcome": "PASS"}
    )

    assert "statement_timeout" in statements[0][0]
    assert statements[1] == (
        INSERT_SQL,
        (RUN, 1, 3, "sandbox_run", "sandbox", "done", '{"outcome": "PASS"}'),
    )
    assert statements[2][0] == "commit"


def test_a_fix_run_records_its_stages_in_the_order_they_happen(tmp_path: Path) -> None:
    sink = Recording()

    with progress.progress_scope(sink, RUN, 1):
        result = run(tmp_path, [TEST_ANSWER, SAFE_FIX])

    assert result.verdict == "VERIFIED"
    done = [r["stage"] for r in sink.rows if r["status"] != "started"]
    order = [
        "fix_started",
        "workspace_ready",
        "test_checked",
        "fix_checked",
        "fix_committed",
        "fix_tested",
        "fix_finished",
    ]
    positions = [done.index(stage) for stage in order]
    assert positions == sorted(positions), done
    assert [r["seq"] for r in sink.rows] == list(range(1, len(sink.rows) + 1))

    # Every sandbox run is announced before it starts and reported when it ends.
    runs = [r for r in sink.rows if r["stage"] == "sandbox_run"]
    started = [r["payload"]["execution_id"] for r in runs if r["status"] == "started"]
    ended = [r["payload"]["execution_id"] for r in runs if r["status"] != "started"]
    assert started == ended and started
    red = next(r for r in runs if r["payload"].get("outcome") == "FAIL_TARGET_SIGNATURE")
    assert red["component"] == "sandbox" and red["payload"]["code"] == "baseline"

    # Which part of the system did the work, and what the model was.
    assert {r["component"] for r in sink.rows} >= {"intelligence", "sandbox", "model"}
    calls = [r for r in sink.rows if r["stage"] == "model_call" and r["status"] == "done"]
    assert calls and all(r["payload"]["model"] for r in calls)

    # Never the code or the change: paths, outcomes and counts only.
    written = json.dumps([r["payload"] for r in sink.rows])
    assert result.patch is not None and result.patch.diff
    assert result.patch.diff[:200] not in written
    assert result.reproduction.test is not None
    assert result.reproduction.test.content[:200] not in written


def test_a_fix_run_gives_the_same_result_whatever_happens_to_its_progress(tmp_path: Path) -> None:
    plain = run(tmp_path / "plain", [TEST_ANSWER, SAFE_FIX])

    with progress.progress_scope(Broken(), RUN, 1):
        unrecorded = run(tmp_path / "unrecorded", [TEST_ANSWER, SAFE_FIX])

    assert (unrecorded.verdict, unrecorded.state, unrecorded.reason_codes) == (
        plain.verdict,
        plain.state,
        plain.reason_codes,
    )
