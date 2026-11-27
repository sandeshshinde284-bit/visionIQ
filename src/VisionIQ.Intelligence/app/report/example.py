"""Made-up rows for an example report: no database, no real ticket, no real code.

``python -m app.report.cli --example --out <folder>`` renders them, so the report's layout can
be shown and reviewed without access to any stored run. Every id, title, path and time here is
invented. The shape is the shape ``app.report.data.fetch`` returns.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

EXAMPLE_NOTE = (
    "EXAMPLE DATA. Every ticket, run, file and time on this page is invented to show the "
    "layout. Nothing here was read from a database."
)
EXAMPLE_PAIRS = [("4711", "4502")]
EXAMPLE_COMMIT_DATES = {"a1b2c3d4e5f60718293a4b5c6d7e8f9012345678": "2026-03-03T14:20:00+00:00"}
_START = datetime(2026, 3, 9, 8, 0, tzinfo=UTC)
_PROJECT = "Example Shop"
_TICKET = {"id": "4711", "title": "Bug 4711: customer charged twice after a slow receipt printer"}


def _at(minutes: float) -> datetime:
    return _START + timedelta(minutes=minutes)


def _run(run_id: str, mode: str, minutes: float, trace: str, status: str = "completed") -> dict:
    return {
        "run_id": run_id,
        "project_id": _PROJECT,
        "ticket_id": "4711",
        "ticket_revision": 4,
        "analysis_mode": mode,
        "status": status,
        "trigger_source": "ado_webhook",
        "ticket_kind": "defect",
        "trace_id": trace,
        "requested_at": _at(minutes),
        "completed_at": _at(minutes + 9) if status == "completed" else None,
    }


def _gate(name: str, status: str, required: bool = True, *executions: str) -> dict:
    return {"name": name, "status": status, "required": required, "execution_ids": list(executions)}


def _execution(identifier: str, purpose: str, code: str, outcome: str, seconds: int) -> dict:
    return {
        "execution_id": identifier,
        "purpose": purpose,
        "code": code,
        "outcome": outcome,
        "duration_ms": seconds * 1000,
    }


_VERIFIED = {
    "ticket": _TICKET,
    "base_sha": "0f1e2d3c4b5a69788796a5b4c3d2e1f001234567",
    "gates": [
        _gate("reproduction", "PASS", True, "X1", "X2"),
        _gate("candidate_test", "PASS", True, "X3"),
        _gate("historical_regression", "PASS", True, "X4"),
        _gate("touched_suite", "NOT_RUN", False),
        _gate("performance", "NOT_APPLICABLE", False),
        _gate("patch_policy", "PASS"),
        _gate("native_ci", "NOT_RUN"),
        _gate("human_review", "REVIEW_REQUIRED"),
    ],
    "gate_summary": {"overall": "NOT_GREEN", "blocking": ["native_ci", "human_review"]},
    "reproduction": {
        "test": {
            "path": "tests/test_retry_policy.py",
            "test_id": "test_captured_payment_is_not_retried",
        },
        "evidence": {"failure_signature": "AssertionError: captured payment was retried"},
    },
    "patch": {
        "policy_status": "PASS",
        "candidate_sha": "9a8b7c6d5e4f30211203f4e5d6c7b8a990abcdef",
        "cause": "should_retry ignored that the payment was already captured.",
        "summary": "Return False for a captured payment; retries of failed payments unchanged.",
        "diff": "-        return self.attempts < self.max_attempts\n"
        "+        return not captured and self.attempts < self.max_attempts",
        "files": [
            {
                "path": "src/shop/retry_policy.py",
                "change": "modified",
                "added_lines": 1,
                "removed_lines": 1,
            }
        ],
    },
    "executions": [
        _execution("X1", "reproduction", "baseline", "FAIL_TARGET_SIGNATURE", 18),
        _execution("X2", "reproduction", "baseline", "FAIL_TARGET_SIGNATURE", 17),
        _execution("X3", "candidate", "candidate", "PASS", 16),
        _execution("X4", "regression", "candidate", "PASS", 41),
    ],
    "regression": {"status": "PASS", "tests": [{"test_path": "tests/test_receipt.py"}] * 6},
    "timings": {"reproduction_ms": 210000, "fix_ms": 95000, "total_ms": 540000},
}
_STOPPED = {
    "ticket": _TICKET,
    "gates": [
        _gate("reproduction", "UNAVAILABLE"),
        _gate("candidate_test", "NOT_RUN"),
        _gate("historical_regression", "NOT_RUN"),
        _gate("patch_policy", "NOT_RUN"),
        _gate("native_ci", "NOT_RUN"),
        _gate("human_review", "REVIEW_REQUIRED"),
    ],
    "gate_summary": {"overall": "NOT_GREEN", "blocking": ["reproduction"]},
    "limitations": ["The defect could not be reproduced from the files shown."],
}


def example_raw() -> dict[str, list[dict]]:
    """Two briefs and three fix runs of one invented ticket, and the ticket it copies."""
    return {
        "runs": [
            _run("11111111-0000-4000-8000-000000000001", "brief", -1500, "trace-a"),
            _run("11111111-0000-4000-8000-000000000002", "deep", -1498, "trace-a"),
            _run("11111111-0000-4000-8000-000000000003", "brief", 0, "trace-b"),
            _run("11111111-0000-4000-8000-000000000004", "deep", 2, "trace-b"),
            _run("11111111-0000-4000-8000-000000000005", "deep", 60, "trace-c", "requested"),
        ],
        "briefs": [
            {
                "run_id": "11111111-0000-4000-8000-000000000001",
                "state": "PARTIAL",
                "reason_codes": ["weak_evidence"],
                "risk_band": "INSUFFICIENT_DATA",
                "total_ms": 61000,
                "document": {
                    "ticket": _TICKET,
                    "advice": [],
                    "evidence": [{}] * 5,
                    "predicted_scope": [],
                    "limitations": ["vector search unavailable (ExampleError)"],
                },
            },
            {
                "run_id": "11111111-0000-4000-8000-000000000003",
                "state": "PUBLISHED",
                "reason_codes": [],
                "risk_band": "MODERATE",
                "total_ms": 48000,
                "document": {
                    "ticket": _TICKET,
                    "advice": [{}] * 3,
                    "evidence": [{}] * 8,
                    "predicted_scope": [{"path": "/src/shop/retry_policy.py"}],
                    "limitations": [],
                },
            },
        ],
        "publications": [
            {
                "run_id": "11111111-0000-4000-8000-000000000001",
                "status": "published",
                "mode": "ado",
                "comment_id": "50001",
                "published_at": _at(-1499),
                "time_to_brief_ms": 63000,
                "reason": None,
            },
            {
                "run_id": "11111111-0000-4000-8000-000000000003",
                "status": "published",
                "mode": "ado",
                "comment_id": "50002",
                "published_at": _at(0.9),
                "time_to_brief_ms": 52000,
                "reason": None,
            },
        ],
        "fixes": [
            {
                "run_id": "11111111-0000-4000-8000-000000000002",
                "fix_id": "22222222-0000-4000-8000-000000000002",
                "state": "BLOCKED",
                "verdict": "BLOCKED",
                "reason_codes": ["reproduction_unavailable"],
                "reproducibility": "UNAVAILABLE",
                "gates_overall": "NOT_GREEN",
                "total_ms": 96000,
                "document": _STOPPED,
            },
            {
                "run_id": "11111111-0000-4000-8000-000000000004",
                "fix_id": "22222222-0000-4000-8000-000000000004",
                "state": "PUBLISHED",
                "verdict": "VERIFIED",
                "reason_codes": [],
                "reproducibility": "REPRODUCED",
                "gates_overall": "NOT_GREEN",
                "total_ms": 540000,
                "document": _VERIFIED,
            },
        ],
        "pull_requests": [
            {
                "run_id": "11111111-0000-4000-8000-000000000004",
                "status": "published",
                "mode": "ado",
                "pull_request_id": "912",
                "source_branch": "visioniq/fix/4711-11111111",
                "reason": None,
                "published_at": _at(12),
            }
        ],
        "calls": [
            {
                "run_id": "11111111-0000-4000-8000-000000000004",
                "provider": "example",
                "model_id": "example-model-large",
                "status": "OK",
                "input_tokens": 182000,
                "output_tokens": 6400,
            },
            {
                "run_id": "11111111-0000-4000-8000-000000000003",
                "provider": "example",
                "model_id": "example-model-small",
                "status": "OK",
                "input_tokens": 3100,
                "output_tokens": 620,
            },
            {
                "run_id": "11111111-0000-4000-8000-000000000001",
                "provider": "example",
                "model_id": "example-model-small",
                "status": "ERROR",
                "input_tokens": 0,
                "output_tokens": 0,
            },
        ],
        "feedback": [
            {
                "run_id": "11111111-0000-4000-8000-000000000003",
                "advice_id": "ADV-001",
                "disposition": "ACCEPTED",
            }
        ],
        "original_states": [
            {"ticket_id": "4502", "at": datetime(2026, 3, 2, 9, 0, tzinfo=UTC), "state": "New"},
            {"ticket_id": "4502", "at": datetime(2026, 3, 3, 8, 30, tzinfo=UTC), "state": "Active"},
            {
                "ticket_id": "4502",
                "at": datetime(2026, 3, 5, 15, 0, tzinfo=UTC),
                "state": "Resolved",
            },
            {"ticket_id": "4502", "at": datetime(2026, 3, 6, 10, 0, tzinfo=UTC), "state": "Closed"},
        ],
        "original_links": [
            {
                "ticket_id": "4502",
                "pull_request_id": "880",
                "commit_sha": "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
            }
        ],
        "original_pull_requests": [
            {
                "pull_request_id": "880",
                "at": datetime(2026, 3, 5, 15, 0, tzinfo=UTC),
                "status": "completed",
            }
        ],
        "original_change_sets": [
            {
                "pull_request_id": "880",
                "paths": ["/src/shop/retry_policy.py", "/src/shop/receipt_printer.py"],
            }
        ],
    }
