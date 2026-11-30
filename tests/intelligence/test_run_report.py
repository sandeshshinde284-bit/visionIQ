"""RPT-01 / RPT-02: the run report is built from stored rows only, and says what is missing."""

# ruff: noqa: E501  (fixture rows are easier to read on one line each)

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from app.report import data
from app.report.cli import parse_pair
from app.report.data import build
from app.report.render import duration, render

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "Kiosk"
T0 = datetime(2026, 11, 19, 5, 54, 42, tzinfo=UTC)


def at(minutes: float) -> datetime:
    return datetime.fromtimestamp(T0.timestamp() + minutes * 60, tz=UTC)


def run(run_id: str, mode: str, minutes: float, trace: str = "t1", status: str = "completed"):
    return {
        "run_id": run_id,
        "project_id": PROJECT,
        "ticket_id": "117162",
        "ticket_revision": 3,
        "analysis_mode": mode,
        "status": status,
        "trigger_source": "ado_sweep",
        "ticket_kind": "defect",
        "trace_id": trace,
        "requested_at": at(minutes),
        "completed_at": at(minutes + 12) if status == "completed" else None,
    }


TICKET = {"id": "117162", "title": "Task 117162: wrong <b>message</b> on the map"}
GATES = [
    {"name": "reproduction", "status": "PASS", "required": True, "execution_ids": ["X3", "X4"]},
    {"name": "candidate_test", "status": "PASS", "required": True, "execution_ids": ["X5"]},
    {
        "name": "historical_regression",
        "status": "PASS",
        "required": True,
        "execution_ids": ["X6", "X6"],
    },
    {"name": "touched_suite", "status": "NOT_RUN", "required": False, "execution_ids": []},
    {"name": "native_ci", "status": "NOT_RUN", "required": True, "execution_ids": []},
    {"name": "human_review", "status": "REVIEW_REQUIRED", "required": True, "execution_ids": []},
]
VERIFIED = {
    "ticket": TICKET,
    "gates": GATES,
    "gate_summary": {"overall": "NOT_GREEN", "blocking": ["native_ci", "human_review"]},
    "base_sha": "1e80ea28",
    "reproduction": {
        "test": {"path": "src/Modal.test.ts", "test_id": "Modal > no stale text", "content": "x"},
        "evidence": {"failure_signature": "AssertionError expected 'a' not to contain 'a'"},
    },
    "patch": {
        "policy_status": "PASS",
        "cause": "labels were kept",
        "summary": "reset labels",
        "diff": "+  labels.value = {}",
        "files": [{"path": "src/Modal.vue", "change": "modified", "added_lines": 2, "removed_lines": 0}],
    },
    "executions": [
        {"execution_id": "X3", "purpose": "reproduction", "code": "baseline",
         "outcome": "FAIL_TARGET_SIGNATURE", "duration_ms": 42000},
        {"execution_id": "X5", "purpose": "candidate", "code": "candidate",
         "outcome": "PASS", "duration_ms": 30000},
        {"execution_id": "X6", "purpose": "regression", "code": "candidate",
         "outcome": "PASS", "duration_ms": 51000},
    ],
    "regression": {"status": "PASS", "tests": [{"test_path": "a"}, {"test_path": "b"}]},
    "timings": {"total_ms": 682221},
}  # fmt: skip


def raw() -> dict:
    """Three fix runs of one ticket: one stopped, one verified, one with no stored result."""
    return {
        "runs": [
            run("brief-1", "brief", 0),
            run("fix-blocked", "deep", -600, trace="t0"),
            run("fix-verified", "deep", 1),
            run("fix-lost", "deep", 30, trace="t2", status="requested"),
            run("brief-lost", "brief", 29, trace="t2", status="requested"),
        ],
        "briefs": [
            {
                "run_id": "brief-1",
                "state": "PARTIAL",
                "reason_codes": ["weak_evidence"],
                "risk_band": "INSUFFICIENT_DATA",
                "total_ms": 65000,
                "document": {
                    "ticket": TICKET,
                    "advice": [],
                    "evidence": [{}, {}],
                    "predicted_scope": [{"path": "/src/Modal.vue"}],
                    "limitations": ["vector search unavailable (VertexEmbeddingError)"],
                },
            }
        ],
        "publications": [
            {"run_id": "brief-1", "status": "published", "mode": "ado", "comment_id": "21847163",
             "published_at": at(1.1), "time_to_brief_ms": 67673, "reason": None}
        ],
        "fixes": [
            {"run_id": "fix-blocked", "fix_id": "f0", "state": "BLOCKED", "verdict": "BLOCKED",
             "reason_codes": ["reproduction_unavailable"], "reproducibility": "UNAVAILABLE",
             "gates_overall": "NOT_GREEN", "total_ms": 100000, "document": {"ticket": TICKET}},
            {"run_id": "fix-verified", "fix_id": "f1", "state": "PUBLISHED", "verdict": "VERIFIED",
             "reason_codes": [], "reproducibility": "REPRODUCED", "gates_overall": "NOT_GREEN",
             "total_ms": 682221, "document": VERIFIED},
        ],
        "pull_requests": [
            {"run_id": "fix-verified", "status": "failed", "mode": "ado", "pull_request_id": None,
             "source_branch": None, "reason": "ado_request_rejected", "published_at": None}
        ],
        "calls": [
            {"run_id": "fix-verified", "provider": "claude", "model_id": "claude-haiku-5-5",
             "status": "OK", "input_tokens": 100, "output_tokens": 10},
            {"run_id": "fix-verified", "provider": "gemini", "model_id": "gemini-2.5-flash",
             "status": "ERROR", "input_tokens": 0, "output_tokens": 0},
        ],
        "feedback": [],
        "original_states": [
            {"ticket_id": "115838", "at": datetime(2026, 10, 13, 5, 21, tzinfo=UTC), "state": "New"},
            {"ticket_id": "115838", "at": datetime(2026, 10, 13, 7, 0, tzinfo=UTC), "state": "New"},
            {"ticket_id": "115838", "at": datetime(2026, 10, 15, 6, 9, tzinfo=UTC), "state": "Active"},
            {"ticket_id": "115838", "at": datetime(2026, 10, 21, 9, 24, tzinfo=UTC), "state": "Resolved"},
        ],
        "original_links": [
            {"ticket_id": "115838", "pull_request_id": "38279", "commit_sha": "7f9626f3"},
        ],
        "original_pull_requests": [
            {"pull_request_id": "38279", "at": datetime(2026, 10, 21, 9, 24, tzinfo=UTC),
             "status": "completed"}
        ],
    }  # fmt: skip


def report(**kwargs) -> dict:
    return build(raw(), generated_at=T0, source={"database": "test"}, **kwargs)


# ---- Every number comes from stored rows, and says which ----------------------------------


def test_every_count_names_the_runs_it_was_counted_from() -> None:
    card = report()["scorecard"]

    assert card["fix_runs"] == {
        "value": 3,
        "run_ids": ["fix-blocked", "fix-verified", "fix-lost"],
    }
    assert [(s["step"], s["value"], s["run_ids"]) for s in card["funnel"]] == [
        ("Fix runs started", 3, ["fix-blocked", "fix-verified", "fix-lost"]),
        ("Defect reproduced by a test", 1, ["fix-verified"]),
        ("Fix verified by that test", 1, ["fix-verified"]),
        ("Verified fix opened as a pull request", 0, []),  # the push was refused: not counted
    ]
    assert card["pull_requests_opened"] == {"value": 0, "run_ids": []}
    assert card["fix_stop_reasons"] == {
        "reproduction_unavailable": {"value": 1, "run_ids": ["fix-blocked"]}
    }
    assert card["briefs_with_search_down"]["run_ids"] == ["brief-1"]
    assert card["time_to_brief_ms"] == {"runs": 1, "median": 67673.0, "max": 67673.0}
    assert card["models"]["gemini:gemini-2.5-flash"]["failed_calls"] == 1


def test_the_report_matches_its_schema_and_carries_its_provenance() -> None:
    built = report(pairs=[("117162", "115838")])
    schema = json.loads(
        (ROOT / "contracts/reports/run-report.v1.schema.json").read_text(encoding="utf-8")
    )

    assert list(Draft202012Validator(schema).iter_errors(json.loads(json.dumps(built)))) == []
    provenance = built["provenance"]
    assert provenance["rows_read"]["runs"] == 5 and provenance["source"] == {"database": "test"}
    assert provenance["declared_pairs"] == [{"benchmark": "117162", "original": "115838"}]
    assert "no model" in provenance["written_by"]
    # The fingerprint is of the data: the same rows give the same one, other rows another.
    assert (
        provenance["content_sha256"]
        == report(pairs=[("117162", "115838")])["provenance"]["content_sha256"]
    )
    assert provenance["content_sha256"] != report()["provenance"]["content_sha256"]


# ---- Failed, skipped and unknown are shown as such -----------------------------------------


def test_a_run_without_a_stored_result_is_reported_as_exactly_that() -> None:
    built = report()
    ticket = built["tickets"][0]
    lost_fix = next(f for f in ticket["fix_runs"] if f["run_id"] == "fix-lost")
    lost_brief = next(b for b in ticket["brief_runs"] if b["run_id"] == "brief-lost")

    assert (lost_fix["result"], lost_fix["verdict"], lost_fix["gates"]) == (
        "NO_RESULT_STORED",
        None,
        [],
    )
    assert (lost_brief["result"], lost_brief["state"], lost_brief["advice_items"]) == (
        "NO_RESULT_STORED",
        None,
        None,
    )
    # It is counted as unknown, never as passed or failed.
    assert built["scorecard"]["fixes_by_verdict"]["NO_RESULT_STORED"]["run_ids"] == ["fix-lost"]
    page = render(built)
    assert "no result stored" in page and "Nothing can be said about its outcome" in page


def test_gates_keep_their_stored_status_and_no_ratings_is_said() -> None:
    built = report()
    verified = next(f for f in built["tickets"][0]["fix_runs"] if f["run_id"] == "fix-verified")

    assert [(g["name"], g["status"]) for g in verified["gates"]] == [
        ("reproduction", "PASS"),
        ("candidate_test", "PASS"),
        ("historical_regression", "PASS"),
        ("touched_suite", "NOT_RUN"),
        ("native_ci", "NOT_RUN"),
        ("human_review", "REVIEW_REQUIRED"),
    ]
    assert verified["gates"][2]["execution_ids"] == ["X6"]  # one execution, named once
    assert verified["gates_blocking"] == ["native_ci", "human_review"]
    assert verified["pull_request"]["status"] == "failed"
    page = render(built)
    for words in (
        "not run",
        "needs review",
        "ado_request_rejected",
        "none recorded",
        "search down",
    ):
        assert words in page
    assert "X3, X4" in page  # a check is traced to its test executions


def test_the_change_is_left_out_unless_asked_for_and_text_is_escaped() -> None:
    plain, with_diff = render(report()), render(report(include_diff=True))

    assert "labels.value = {}" not in plain and "labels.value = {}" in with_diff
    assert "wrong &lt;b&gt;message&lt;/b&gt;" in plain and "<b>message</b>" not in plain
    assert "<script" not in plain  # a static page


# ---- The timeline beside an engineer's ------------------------------------------------------


def test_the_comparison_uses_recorded_times_only() -> None:
    (comparison,) = report(
        pairs=[("117162", "115838")], commit_dates={"7f9626f3": "2026-10-16T11:44:42+00:00"}
    )["comparisons"]
    original, own = comparison["original"], comparison["visioniq"]

    assert [step["state"] for step in original["transitions"]] == ["New", "Active", "Resolved"]
    assert own["verified_run_id"] == "fix-verified" and own["brief_run_id"] == "brief-1"
    assert own["fix_runs_before_the_verified_one"]["run_ids"] == ["fix-blocked"]
    candidate, merged, waiting = comparison["measures"]
    # Active 15 Oct 06:09 to the first linked commit 16 Oct 11:44:42.
    assert candidate["original_ms"] == (29 * 3600 + 35 * 60 + 42) * 1000
    # The brief run requested, to the fix run that followed it completed: 13 minutes.
    assert candidate["visioniq_ms"] == 13 * 60 * 1000
    assert (
        merged["visioniq_ms"] is None and "no pull request was opened" in merged["visioniq_basis"]
    )
    assert waiting["visioniq_ms"] == 67673
    notes = " ".join(comparison["notes"])
    assert "not effort" in notes and "1 earlier fix run" in notes and "declared" in notes
    page = render(report(pairs=[("117162", "115838")]))
    assert "not reached" in page and "What this comparison does not show" in page


def test_a_time_that_is_not_stored_is_not_invented() -> None:
    (comparison,) = report(pairs=[("117162", "115838")])["comparisons"]  # no commit dates given

    assert comparison["original"]["first_commit_at"] is None
    assert comparison["measures"][0]["original_ms"] is None
    assert any("--repo" in note for note in comparison["notes"])


def test_a_pair_with_nothing_stored_says_so() -> None:
    (comparison,) = report(pairs=[("999", "888")])["comparisons"]

    assert not comparison["original"]["found"] and not comparison["visioniq"]["found"]
    assert all(
        m["original_ms"] is None and m["visioniq_ms"] is None for m in comparison["measures"]
    )
    page = render(report(pairs=[("999", "888")]))
    assert "No history of ticket 888 is stored" in page and "cannot be measured" in page


def test_a_ticket_filter_limits_runs_and_model_calls() -> None:
    assert report(tickets=["nope"])["scorecard"] == {
        **report(tickets=["nope"])["scorecard"],
        "tickets": 0,
        "models": {},
    }
    assert report(tickets=["117162"])["scorecard"]["tickets"] == 1


@pytest.mark.parametrize(
    ("milliseconds", "text"),
    [
        (None, "not recorded"),
        (400, "400 ms"),
        (67673, "1 min 8 s"),
        (770000, "12 min 50 s"),
        (106484000, "1 d 5 h"),
        (7200000, "2 h 0 min"),
    ],
)
def test_durations_read_naturally(milliseconds, text: str) -> None:
    assert duration(milliseconds) == text


def test_a_pair_is_written_copy_equals_original() -> None:
    assert parse_pair(" 117162=115838 ") == ("117162", "115838")
    with pytest.raises(argparse.ArgumentTypeError):
        parse_pair("117162")


# ---- An example anyone can render, and the report written to a bucket ----------------------


def test_the_example_needs_no_database_and_is_marked_as_invented(tmp_path: Path) -> None:
    from app.report.cli import main

    assert main(["--example", "--out", str(tmp_path)]) == 0
    page = (tmp_path / "report.html").read_text(encoding="utf-8")
    data = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    schema = json.loads(
        (ROOT / "contracts/reports/run-report.v1.schema.json").read_text(encoding="utf-8")
    )

    assert "EXAMPLE DATA" in page and "invented" in page
    assert list(Draft202012Validator(schema).iter_errors(data)) == []
    # It shows each kind of outcome: verified, stopped, and a run with no stored result.
    assert set(data["scorecard"]["fixes_by_verdict"]) == {"BLOCKED", "NO_RESULT_STORED", "VERIFIED"}
    assert data["comparisons"][0]["measures"][0]["original_ms"] is not None
    # Rendering it twice gives the same file: the committed example does not drift.
    assert main(["--example", "--out", str(tmp_path / "again")]) == 0
    assert (tmp_path / "again" / "report.json").read_bytes() == (
        tmp_path / "report.json"
    ).read_bytes()


class _Connection:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def test_a_tickets_report_is_uploaded_as_html_and_json(monkeypatch) -> None:
    import app.report.publish as publish

    monkeypatch.setattr(publish, "fetch", lambda connection, ticket=None: raw())
    uploaded: dict[str, tuple[bytes, str]] = {}
    publisher = publish.ReportPublisher(
        _Connection, lambda name, content, kind: uploaded.update({name: (content, kind)}), "bucket"
    )

    written = publisher.publish("Genoa Kiosk", "117162")

    assert written == "reports/Genoa-Kiosk/117162/report.html"
    assert sorted(uploaded) == [
        "reports/Genoa-Kiosk/117162/report.html",
        "reports/Genoa-Kiosk/117162/report.json",
    ]
    page, kind = uploaded[written]
    assert kind == "text/html; charset=utf-8" and b"Ticket 117162" in page
    assert b"not yet recorded" in page  # the page says what a run-time report cannot know yet
    data = json.loads(uploaded["reports/Genoa-Kiosk/117162/report.json"][0])
    assert [ticket["ticket_id"] for ticket in data["tickets"]] == ["117162"]


def test_a_report_that_cannot_be_written_never_fails_the_run(monkeypatch) -> None:
    import structlog

    import app.report.publish as publish

    monkeypatch.setattr(publish, "fetch", lambda connection, ticket=None: raw())

    def refuse(name: str, content: bytes, kind: str) -> None:
        raise PermissionError("403 denied for gs://bucket with token=secret")

    with structlog.testing.capture_logs() as logs:
        written = publish.ReportPublisher(_Connection, refuse, "bucket").publish("p", "117162")

    assert written is None
    assert [(e["event"], e["error_type"]) for e in logs] == [
        ("report_publish_failed", "PermissionError")
    ]
    assert "secret" not in str(logs)  # the type only, never the message


def test_bucket_paths_are_plain_and_a_bucket_is_a_name() -> None:
    from app.report.publish import gcs_upload, object_prefix

    assert object_prefix("reports/", "Genoa Kiosk", "117162") == "reports/Genoa-Kiosk/117162"
    assert object_prefix("reports", "../../etc", "a/b") == "reports/etc/a-b"
    for wrong in ("", "gs://bucket", "bucket/folder"):
        with pytest.raises(ValueError, match="bucket name"):
            gcs_upload(wrong)


def test_no_bucket_means_nothing_is_published() -> None:
    from app.config import Settings
    from app.main import build_report_publisher

    assert build_report_publisher(Settings(_env_file=None)) is None
    assert callable(build_report_publisher(Settings(_env_file=None, report_bucket="some-bucket")))


def test_both_workers_share_one_publisher_and_a_bad_bucket_only_turns_reports_off() -> None:
    from app.config import Settings
    from app.main import build_report_publisher

    settings = Settings(_env_file=None, report_bucket="shared-bucket")
    assert build_report_publisher(settings) is build_report_publisher(settings)
    # A path instead of a bucket name: reports are off, the service still starts.
    assert build_report_publisher(Settings(_env_file=None, report_bucket="gs://b/x")) is None


def test_a_ticket_report_reads_only_that_tickets_rows() -> None:
    sql: list[tuple[str, tuple]] = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, statement, parameters=None):
            sql.append((statement, parameters))
            return self

        def fetchall(self):
            if "FROM workflow.analysis_runs" in sql[-1][0]:
                return [{"run_id": "r1"}]
            return []

    class Connection:
        def cursor(self, row_factory=None):
            return Cursor()

    data.fetch(Connection(), ticket=("project-a", "4711"))

    runs, *others = sql
    assert "WHERE project_id = %s AND ticket_id = %s" in runs[0]
    assert runs[1] == ("project-a", "4711")
    assert others and all("run_id = ANY(%s::uuid[])" in s and p == (["r1"],) for s, p in others)
    feedback = next(s for s, _ in others if "advice_feedback" in s)
    assert feedback.index("WHERE") < feedback.index("ORDER BY")  # latest rating per advice


def _following(monkeypatch, states: list, **options):
    """A publisher whose follow-up runs when the test says so, over a scripted record history."""
    import app.report.publish as publish

    monkeypatch.setattr(publish, "fetch", lambda connection, ticket=None: raw())
    monkeypatch.setattr(publish, "recorded", lambda connection, project, ticket: states.pop(0))
    uploads: list[str] = []
    spawned: list = []
    publisher = publish.ReportPublisher(
        _Connection,
        lambda name, content, kind: uploads.append(name),
        "bucket",
        follow_up_seconds=options.get("follow_up_seconds", 9),
        sleep=lambda seconds: None,
        spawn=spawned.append,
    )
    return publisher, uploads, spawned


def test_the_report_is_written_again_once_the_comment_is_recorded(monkeypatch) -> None:
    pending = frozenset({("comment", "run-1", "pending")})
    posted = frozenset({("comment", "run-1", "published")})
    # Before the run's own record exists, then pending, then posted.
    publisher, uploads, spawned = _following(monkeypatch, [frozenset(), pending, posted])

    publisher.publish_and_follow("Genoa Kiosk", "117162")
    assert len(uploads) == 2 and len(spawned) == 1  # written at once; the wait is not inline

    spawned[0]()

    assert uploads.count("reports/Genoa-Kiosk/117162/report.html") == 2
    # The ticket can be followed again by its next run.
    assert publisher._following == set()


def test_nothing_recorded_in_time_leaves_the_first_report(monkeypatch) -> None:
    import structlog

    same = frozenset({("comment", "run-0", "published")})
    publisher, uploads, spawned = _following(monkeypatch, [same] * 4)

    publisher.publish_and_follow("Genoa Kiosk", "117162")
    with structlog.testing.capture_logs() as logs:
        spawned[0]()

    assert len(uploads) == 2  # the first writing only
    assert [entry["event"] for entry in logs] == ["report_follow_up_nothing_recorded"]
    assert publisher._following == set()


def test_no_follow_up_when_it_is_switched_off_or_already_running(monkeypatch) -> None:
    publisher, uploads, spawned = _following(monkeypatch, [], follow_up_seconds=0)
    publisher.publish_and_follow("Genoa Kiosk", "117162")
    assert len(uploads) == 2 and spawned == []

    publisher, uploads, spawned = _following(monkeypatch, [frozenset()])
    publisher.publish_and_follow("Genoa Kiosk", "117162")
    publisher.publish_and_follow("Genoa Kiosk", "117162")  # a second run while the first waits
    assert len(uploads) == 4 and len(spawned) == 1


def test_a_follow_up_that_cannot_read_the_records_never_fails_the_run(monkeypatch) -> None:
    import app.report.publish as publish

    publisher, uploads, spawned = _following(monkeypatch, [])

    def broken(connection, project, ticket):
        raise ConnectionError("database gone")

    monkeypatch.setattr(publish, "recorded", broken)

    publisher.publish_and_follow("Genoa Kiosk", "117162")

    assert len(uploads) == 2 and spawned == []
    assert publisher._following == set()


# ---- What VisionIQ proved and where it looked ---------------------------------------------------


def test_a_verified_fix_shows_red_then_green_with_its_old_tests() -> None:
    built = report()
    verified = next(f for f in built["tickets"][0]["fix_runs"] if f["run_id"] == "fix-verified")

    assert verified["proof"] == {
        "red": ["X3"],
        "green": ["X5"],
        "existing_passed": ["X6"],
        "existing_not_passed": [],
        "proven": True,
    }
    assert built["scorecard"]["fixes_proven_red_to_green"]["run_ids"] == ["fix-verified"]
    page = render(built)
    assert "verified: red, then green, nothing broken" in page


def test_a_fix_that_broke_an_old_test_is_not_proven() -> None:
    rows = raw()
    broken = {**VERIFIED, "executions": [*VERIFIED["executions"][:2],
              {"execution_id": "X7", "purpose": "regression", "code": "candidate",
               "outcome": "FAIL_DIFFERENT_SIGNATURE", "duration_ms": 1}]}  # fmt: skip
    rows["fixes"][1] = {**rows["fixes"][1], "document": broken}

    fix = build(rows, generated_at=T0)["tickets"][0]["fix_runs"][1]

    assert fix["proof"]["existing_not_passed"] == ["X7"] and fix["proof"]["proven"] is False


def test_the_brief_is_checked_against_the_files_the_fix_changed() -> None:
    check = report()["tickets"][0]["scope_check"]

    assert check["predicted_files"] == ["src/Modal.vue"]  # "/src/Modal.vue" as ADO writes it
    assert check["changed_files"] == ["src/Modal.vue"]
    assert check["predicted_and_changed"] == ["src/Modal.vue"]
    assert (check["brief_run_id"], check["fix_run_id"]) == ("brief-1", "fix-verified")
    assert "Did it look in the right place?" in render(report())


def test_a_comparison_shows_the_engineers_files_beside_visioniqs() -> None:
    rows = raw()
    rows["original_change_sets"] = [
        {"pull_request_id": "38279", "paths": ["/src/Modal.vue", "/src/Map.vue"]},
        {"pull_request_id": "99999", "paths": ["/src/Unrelated.vue"]},  # not linked: ignored
    ]

    built = build(rows, generated_at=T0, pairs=[("117162", "115838")])
    scope = built["comparisons"][0]["scope"]

    assert scope["engineer_changed_files"] == ["src/Map.vue", "src/Modal.vue"]
    assert scope["changed_by_both"] == ["src/Modal.vue"]
    assert scope["predicted_and_fixed_by_engineer"] == ["src/Modal.vue"]
    assert scope["missed_by_visioniq"] == ["src/Map.vue"]
    assert "changed 1 of the engineer's 2 file(s)" in render(built)


def test_without_stored_change_sets_the_comparison_says_so() -> None:
    built = build(raw(), generated_at=T0, pairs=[("117162", "115838")])

    assert built["comparisons"][0]["scope"]["engineer_changed_files"] == []
    assert "The files the engineer changed are not stored" in render(built)


def test_only_the_delivered_change_counts_for_the_proof() -> None:
    # Seen live (ticket 117024): attempts 1 and 2 broke an old test, attempt 3 repaired it, and the
    # card still said "not proven" because it counted the earlier attempts' runs.
    rows = raw()
    final = "f" * 40
    earlier = {
        "execution_id": "X7",
        "purpose": "regression",
        "code": "candidate",
        "commit_sha": "e" * 40,
        "outcome": "FAIL_DIFFERENT_SIGNATURE",
        "duration_ms": 1,
    }
    delivered = {**earlier, "execution_id": "X8", "commit_sha": final, "outcome": "PASS"}  # fmt: skip
    document = {**VERIFIED, "candidate_sha": final,
                "executions": [*VERIFIED["executions"], earlier, delivered]}  # fmt: skip
    rows["fixes"][1] = {**rows["fixes"][1], "document": document}

    proof = build(rows, generated_at=T0)["tickets"][0]["fix_runs"][1]["proof"]

    assert "X7" not in proof["existing_not_passed"] and "X8" in proof["existing_passed"]
    assert proof["proven"] is True
