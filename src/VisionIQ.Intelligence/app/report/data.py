"""RPT-01 (S14-01, S14-02, S14-08, S14-10): the report's data, from stored runs only.

Every number here is a count or a value of rows VisionIQ stored while it worked: runs, briefs,
fix results, test executions, model calls. No model writes any of it, nothing is estimated, and
each figure carries the run ids it was counted from. A check that failed, was not run or has no
stored result is reported as exactly that.

``fetch`` reads the rows (read only); ``build`` is a pure function of them, so the report can
be tested without a database.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row

SCHEMA_VERSION = 1
Row = Mapping[str, Any]

RUNS_SQL = """
SELECT run_id::text, project_id, ticket_id, ticket_revision, analysis_mode, status,
       trigger_source, ticket_kind, trace_id, requested_at, completed_at
FROM workflow.analysis_runs
ORDER BY requested_at
"""
BRIEFS_SQL = """
SELECT run_id::text, state, reason_codes, risk_band, retrieval_ms, generation_ms, total_ms,
       created_at, document
FROM knowledge.briefs
"""
PUBLICATIONS_SQL = """
SELECT run_id::text, result_state, status, mode, comment_id, reason, published_at,
       time_to_brief_ms
FROM workflow.brief_publications
"""
FIXES_SQL = """
SELECT run_id::text, fix_id::text, state, verdict, reason_codes, reproducibility,
       gates_overall, total_ms, created_at, document
FROM knowledge.fix_runs
"""
PULL_REQUESTS_SQL = """
SELECT run_id::text, status, mode, repository_id, pull_request_id, source_branch, reason,
       published_at
FROM workflow.fix_pull_requests
"""
CALLS_SQL = """
SELECT run_id::text, task, provider, model_id, status, error_code, input_tokens, output_tokens
FROM knowledge.llm_calls
"""
FEEDBACK_SQL = """
SELECT DISTINCT ON (result_id, advice_id) run_id::text, advice_id, disposition
FROM workflow.advice_feedback
ORDER BY result_id, advice_id, rated_at DESC
"""
# One ticket's report reads that ticket's rows only (and never another project's same id).
RUNS_OF_TICKET = " WHERE project_id = %s AND ticket_id = %s"
OF_RUNS = " WHERE run_id = ANY(%s::uuid[])"
STATES_SQL = """
SELECT i.external_id AS ticket_id, r.source_updated_at AS at, r.redacted_payload->>'state' AS state
FROM evidence.source_items i
JOIN evidence.source_revisions r USING (item_key)
WHERE i.kind = 'work_item' AND i.external_id = ANY(%s)
ORDER BY r.source_updated_at
"""
LINKS_SQL = """
SELECT ticket_id, pull_request_id, commit_sha
FROM evidence.ticket_fix_links
WHERE ticket_id = ANY(%s) AND retracted_at IS NULL
"""
# The files each merged pull request changed, as the sync stored them: the engineer's real fix.
CHANGE_SETS_SQL = """
SELECT fix_id AS pull_request_id, paths
FROM evidence.fix_change_sets
WHERE fix_kind = 'pull_request' AND fix_id = ANY(%s)
"""
PULL_REQUEST_ITEMS_SQL = """
SELECT i.external_id AS pull_request_id, r.source_updated_at AS at,
       r.redacted_payload->>'status' AS status
FROM evidence.source_items i
JOIN evidence.source_revisions r USING (item_key)
WHERE i.kind = 'pull_request' AND i.external_id = ANY(%s)
ORDER BY r.source_updated_at
"""


def _scoped(sql: str, clause: str) -> str:
    """``sql`` with ``clause`` before its ORDER BY (or at its end)."""
    head, order, tail = sql.partition("ORDER BY")
    return f"{head.rstrip()}{clause}\n{order}{tail}" if order else f"{sql.rstrip()}{clause}\n"


def fetch(
    connection: psycopg.Connection,
    originals: Sequence[str] = (),
    ticket: tuple[str, str] | None = None,
) -> dict[str, list[dict]]:
    """Every stored row the report is built from. ``originals`` are the tickets a comparison
    names: their recorded history is read from the evidence store. ``ticket`` (project id,
    ticket id) limits every table to that ticket's runs: a one-ticket report reads only them."""
    with connection.cursor(row_factory=dict_row) as cursor:

        def rows(sql: str, *parameters: Any) -> list[dict]:
            return list(cursor.execute(sql, parameters or None).fetchall())

        if ticket is None:
            runs = rows(RUNS_SQL)

            def of_runs(sql: str) -> list[dict]:
                return rows(sql)
        else:
            runs = rows(_scoped(RUNS_SQL, RUNS_OF_TICKET), *ticket)
            run_ids = [run["run_id"] for run in runs]

            def of_runs(sql: str) -> list[dict]:
                return rows(_scoped(sql, OF_RUNS), run_ids) if run_ids else []

        raw = {
            "runs": runs,
            "briefs": of_runs(BRIEFS_SQL),
            "publications": of_runs(PUBLICATIONS_SQL),
            "fixes": of_runs(FIXES_SQL),
            "pull_requests": of_runs(PULL_REQUESTS_SQL),
            "calls": of_runs(CALLS_SQL),
            "feedback": of_runs(FEEDBACK_SQL),
            "original_states": [],
            "original_links": [],
            "original_pull_requests": [],
            "original_change_sets": [],
        }
        if originals:
            wanted = list(originals)
            raw["original_states"] = rows(STATES_SQL, wanted)
            raw["original_links"] = rows(LINKS_SQL, wanted)
            linked = sorted(
                {r["pull_request_id"] for r in raw["original_links"] if r["pull_request_id"]}
            )
            if linked:
                raw["original_pull_requests"] = rows(PULL_REQUEST_ITEMS_SQL, linked)
                raw["original_change_sets"] = rows(CHANGE_SETS_SQL, [str(pr) for pr in linked])
    return raw


# ---- Small helpers -----------------------------------------------------------------------


def _iso(value: Any) -> str | None:
    """A stored time as UTC text; None stays None (an unknown time is not invented)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=UTC)
        return moment.astimezone(UTC).isoformat(timespec="seconds")
    return str(value)


def _when(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value:
        moment = datetime.fromisoformat(value)
        return moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    return None


def _elapsed_ms(start: Any, end: Any) -> int | None:
    first, last = _when(start), _when(end)
    if first is None or last is None or last < first:
        return None
    return int((last - first).total_seconds() * 1000)


def _document(row: Row) -> dict:
    document = row.get("document")
    if isinstance(document, str):
        document = json.loads(document)
    return document if isinstance(document, dict) else {}


def _median(values: Sequence[float]) -> float | None:
    ordered = sorted(values)
    if not ordered:
        return None
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def _usage(calls: Iterable[Row]) -> dict:
    """Model calls of one run or one model: how many, how many failed, and the tokens."""
    listed = list(calls)
    return {
        "calls": len(listed),
        "failed_calls": sum(1 for call in listed if call.get("status") != "OK"),
        "input_tokens": sum(int(call.get("input_tokens") or 0) for call in listed),
        "output_tokens": sum(int(call.get("output_tokens") or 0) for call in listed),
    }


# A brief written while part of its search was down says so in its limitations.
_SEARCH_DOWN = "search unavailable"


def _path(value: Any) -> str:
    """One spelling for a repository path: ADO writes "/src/a.ts", the fix "src/a.ts"."""
    return str(value or "").strip().lstrip("/")


def _earlier_attempt_runs(document: dict) -> set[str]:
    """The executions on an earlier attempt's commit, not on the change that was delivered:
    what broke there was repaired, so it says nothing about the final change."""
    final = document.get("candidate_sha")
    return {
        item.get("execution_id")
        for item in document.get("executions", [])
        if isinstance(item, dict)
        and item.get("code") == "candidate"
        and final
        and item.get("commit_sha")
        and item.get("commit_sha") != final
    }


def _proof(executions: Sequence[dict], earlier: Collection[str] = ()) -> dict:
    """Red, then green, then nothing broken: the three stored facts a fix is proven by.

    Red: the new test failed on the unchanged code for the predicted reason. Green: it passed on
    the changed code. Existing tests: the old tests replayed on the changed code. Only executions
    that ran are counted; a check that did not run is not shown as passed. Runs of an earlier
    attempt (``earlier``) are not counted for the changed code.
    """

    def ids(purposes: set[str], code: str, passed: bool | None = None, outcome: str = "") -> list:
        return [
            run["execution_id"]
            for run in executions
            if run["purpose"] in purposes
            and run["code"] == code
            and run["execution_id"] not in earlier
            and (not outcome or run["outcome"] == outcome)
            and (passed is None or (run["outcome"] == "PASS") is passed)
        ]

    red = ids({"reproduction"}, "baseline", outcome="FAIL_TARGET_SIGNATURE")
    green = ids({"candidate"}, "candidate", passed=True)
    kept = ids({"regression", "suite"}, "candidate", passed=True)
    broke = ids({"regression", "suite"}, "candidate", passed=False)
    return {
        "red": red,
        "green": green,
        "existing_passed": kept,
        "existing_not_passed": broke,
        "proven": bool(red and green and not broke),
    }


def _matched(left: Sequence[str], right: Sequence[str]) -> list[str]:
    return sorted(set(left) & set(right))


def _scope_check(ticket: dict) -> dict:
    """Where the brief pointed, beside what the fix changed: did VisionIQ look in the right place?

    The latest stored brief that named files, and the latest fix that changed files (a verified
    one first). Paths only, compared as written in the repository.
    """
    brief = next((b for b in reversed(ticket["brief_runs"]) if b["predicted_files"]), None)
    fixes = [f for f in reversed(ticket["fix_runs"]) if f["patch"] and f["patch"]["files"]]
    fix = next((f for f in fixes if _is_verified(f)), fixes[0] if fixes else None)
    predicted = sorted({_path(p) for p in brief["predicted_files"]}) if brief else []
    changed = sorted({_path(f["path"]) for f in fix["patch"]["files"]}) if fix else []
    return {
        "brief_run_id": brief["run_id"] if brief else None,
        "fix_run_id": fix["run_id"] if fix else None,
        "fix_verdict": fix["verdict"] if fix else None,
        "predicted_files": predicted,
        "changed_files": changed,
        "predicted_and_changed": _matched(predicted, changed),
    }


def _brief(run: Row, brief: Row | None, publication: Row | None, calls: Sequence[Row]) -> dict:
    document = _document(brief) if brief else {}
    limitations = [str(line) for line in document.get("limitations", [])]
    return {
        "run_id": run["run_id"],
        "requested_at": _iso(run.get("requested_at")),
        "run_status": run.get("status"),
        # No stored result is a fact of its own: it is not shown as a failure or a success.
        "result": "STORED" if brief else "NO_RESULT_STORED",
        "state": brief.get("state") if brief else None,
        "risk_band": brief.get("risk_band") if brief else None,
        "reason_codes": list(brief.get("reason_codes") or []) if brief else [],
        "advice_items": len(document.get("advice", [])) if brief else None,
        "evidence_items": len(document.get("evidence", [])) if brief else None,
        "predicted_files": [
            str(item.get("path", "")).lstrip("/")
            for item in document.get("predicted_scope", [])
            if isinstance(item, dict)
        ],
        "search_degraded": [line for line in limitations if _SEARCH_DOWN in line],
        "total_ms": brief.get("total_ms") if brief else None,
        "publication": {
            "status": publication.get("status"),
            "mode": publication.get("mode"),
            "comment_id": publication.get("comment_id"),
            "published_at": _iso(publication.get("published_at")),
            "time_to_brief_ms": publication.get("time_to_brief_ms"),
            "reason": publication.get("reason"),
        }
        if publication
        else None,
        "model": _usage(calls),
    }


def _fix(
    run: Row, fix: Row | None, pull_request: Row | None, calls: Sequence[Row], include_diff: bool
) -> dict:
    document = _document(fix) if fix else {}
    reproduction = document.get("reproduction") or {}
    test = reproduction.get("test") or {}
    patch = document.get("patch") or {}
    regression = document.get("regression") or {}
    summary = document.get("gate_summary") or {}
    executions = [
        {
            "execution_id": item.get("execution_id"),
            "purpose": item.get("purpose"),
            "code": item.get("code"),
            "outcome": item.get("outcome"),
            "duration_ms": item.get("duration_ms"),
            "test_id": item.get("test_id"),
            "failure_signature": item.get("failure_signature"),
        }
        for item in document.get("executions", [])
        if isinstance(item, dict)
    ]
    return {
        "run_id": run["run_id"],
        "fix_id": fix.get("fix_id") if fix else None,
        "trace_id": run.get("trace_id"),
        "requested_at": _iso(run.get("requested_at")),
        "completed_at": _iso(run.get("completed_at")),
        "run_status": run.get("status"),
        "result": "STORED" if fix else "NO_RESULT_STORED",
        "state": fix.get("state") if fix else None,
        "verdict": fix.get("verdict") if fix else None,
        "reason_codes": list(fix.get("reason_codes") or []) if fix else [],
        "reproducibility": fix.get("reproducibility") if fix else None,
        "total_ms": fix.get("total_ms") if fix else None,
        "timings": document.get("timings") or {},
        "base_sha": document.get("base_sha"),
        "candidate_sha": document.get("candidate_sha"),
        # The gates as stored: PASS, FAIL, NOT_RUN, UNAVAILABLE, REVIEW_REQUIRED... unchanged.
        "gates": [
            {
                "name": gate.get("name"),
                "status": gate.get("status"),
                "required": bool(gate.get("required")),
                "detail": gate.get("detail"),
                # Each execution once: a gate over ten tests run together names one id.
                "execution_ids": list(dict.fromkeys(gate.get("execution_ids") or [])),
            }
            for gate in document.get("gates", [])
            if isinstance(gate, dict)
        ],
        "gates_overall": summary.get("overall") or (fix.get("gates_overall") if fix else None),
        "gates_blocking": list(summary.get("blocking") or []),
        "test": {"path": test.get("path"), "test_id": test.get("test_id")} if test else None,
        "failure_signature": (reproduction.get("evidence") or {}).get("failure_signature"),
        "patch": {
            "policy_status": patch.get("policy_status"),
            "cause": patch.get("cause"),
            "summary": patch.get("summary"),
            "files": [
                {
                    "path": item.get("path"),
                    "change": item.get("change"),
                    "added_lines": item.get("added_lines"),
                    "removed_lines": item.get("removed_lines"),
                }
                for item in patch.get("files", [])
                if isinstance(item, dict)
            ],
            "diff": patch.get("diff") if include_diff else None,
        }
        if patch
        else None,
        "executions": executions,
        "proof": _proof(executions, _earlier_attempt_runs(document)),
        "regression": {
            "status": regression.get("status"),
            "tests": len(regression.get("tests") or []),
        }
        if regression
        else None,
        "limitations": [str(line) for line in document.get("limitations", [])],
        "pull_request": {
            "status": pull_request.get("status"),
            "mode": pull_request.get("mode"),
            "pull_request_id": pull_request.get("pull_request_id"),
            "source_branch": pull_request.get("source_branch"),
            "reason": pull_request.get("reason"),
            "published_at": _iso(pull_request.get("published_at")),
        }
        if pull_request
        else None,
        "model": _usage(calls),
    }


def _counted(runs: Iterable[dict]) -> dict:
    """A figure and where it comes from."""
    ids = [run["run_id"] for run in runs]
    return {"value": len(ids), "run_ids": ids}


def _title(tickets_seen: Mapping[str, str], ticket_id: str) -> str | None:
    return tickets_seen.get(ticket_id)


def _is_reproduced(fix: dict) -> bool:
    return fix["reproducibility"] == "REPRODUCED"


def _is_verified(fix: dict) -> bool:
    return fix["verdict"] == "VERIFIED"


# mode 'record' keeps what would have been sent and calls nothing external: only 'ado' reached
# Azure DevOps, so only that counts as posted or opened.
def _pr_opened(fix: dict) -> bool:
    pull_request = fix["pull_request"]
    return bool(
        pull_request and pull_request["status"] == "published" and pull_request["mode"] == "ado"
    )


def _brief_posted(brief: dict) -> bool:
    publication = brief["publication"]
    return bool(
        publication and publication["status"] == "published" and publication["mode"] == "ado"
    )


def _tickets(raw: Mapping[str, Sequence[Row]], include_diff: bool) -> list[dict]:
    briefs = {row["run_id"]: row for row in raw["briefs"]}
    fixes = {row["run_id"]: row for row in raw["fixes"]}
    publications = {row["run_id"]: row for row in raw["publications"]}
    pull_requests = {row["run_id"]: row for row in raw["pull_requests"]}
    calls: dict[str, list[Row]] = {}
    for call in raw["calls"]:
        calls.setdefault(call["run_id"], []).append(call)

    titles: dict[str, str] = {}
    for row in [*raw["briefs"], *raw["fixes"]]:
        ticket = _document(row).get("ticket") or {}
        if ticket.get("id") and ticket.get("title"):
            titles.setdefault(str(ticket["id"]), str(ticket["title"]))

    grouped: dict[tuple[str, str], dict] = {}
    for run in raw["runs"]:
        key = (str(run["project_id"]), str(run["ticket_id"]))
        ticket = grouped.setdefault(
            key,
            {
                "ticket_id": key[1],
                "project_id": key[0],
                "title": _title(titles, key[1]),
                "kind": run.get("ticket_kind"),
                "brief_runs": [],
                "fix_runs": [],
            },
        )
        run_calls = calls.get(run["run_id"], [])
        if run.get("analysis_mode") == "deep":
            ticket["fix_runs"].append(
                _fix(
                    run,
                    fixes.get(run["run_id"]),
                    pull_requests.get(run["run_id"]),
                    run_calls,
                    include_diff,
                )
            )
        else:
            ticket["brief_runs"].append(
                _brief(run, briefs.get(run["run_id"]), publications.get(run["run_id"]), run_calls)
            )
    for ticket in grouped.values():
        ticket["summary"] = {
            "brief_runs": _counted(ticket["brief_runs"]),
            "briefs_posted": _counted(b for b in ticket["brief_runs"] if _brief_posted(b)),
            "fix_runs": _counted(ticket["fix_runs"]),
            "reproduced": _counted(f for f in ticket["fix_runs"] if _is_reproduced(f)),
            "verified": _counted(f for f in ticket["fix_runs"] if _is_verified(f)),
            "pull_requests_opened": _counted(f for f in ticket["fix_runs"] if _pr_opened(f)),
        }
        ticket["scope_check"] = _scope_check(ticket)
    return sorted(grouped.values(), key=lambda t: (t["project_id"], t["ticket_id"]))


def _scorecard(tickets: Sequence[dict], raw: Mapping[str, Sequence[Row]]) -> dict:
    briefs = [brief for ticket in tickets for brief in ticket["brief_runs"]]
    fixes = [fix for ticket in tickets for fix in ticket["fix_runs"]]

    def by(items: Sequence[dict], key: str, missing: str) -> dict[str, dict]:
        grouped: dict[str, list[dict]] = {}
        for item in items:
            grouped.setdefault(str(item[key] or missing), []).append(item)
        return {name: _counted(group) for name, group in sorted(grouped.items())}

    reasons: dict[str, list[dict]] = {}
    for fix in fixes:
        for reason in fix["reason_codes"]:
            reasons.setdefault(reason, []).append(fix)
    posted = [brief for brief in briefs if _brief_posted(brief)]
    times = [
        float(brief["publication"]["time_to_brief_ms"])
        for brief in posted
        if brief["publication"]["time_to_brief_ms"] is not None
    ]
    models: dict[str, list[Row]] = {}
    for call in raw["calls"]:
        models.setdefault(f"{call.get('provider')}:{call.get('model_id')}", []).append(call)
    feedback: dict[str, int] = {}
    for row in raw["feedback"]:
        feedback[str(row.get("disposition"))] = feedback.get(str(row.get("disposition")), 0) + 1
    return {
        "tickets": len(tickets),
        "brief_runs": _counted(briefs),
        "briefs_by_state": by(briefs, "state", "NO_RESULT_STORED"),
        "briefs_posted": _counted(posted),
        "briefs_with_search_down": _counted(b for b in briefs if b["search_degraded"]),
        "time_to_brief_ms": {
            "runs": len(times),
            "median": _median(times),
            "max": max(times) if times else None,
        },
        "fix_runs": _counted(fixes),
        # Red on the old code, green on the fix, no replayed old test broken: from executions.
        "fixes_proven_red_to_green": _counted(f for f in fixes if f["proof"]["proven"]),
        "fixes_by_verdict": by(fixes, "verdict", "NO_RESULT_STORED"),
        "fix_stop_reasons": {name: _counted(group) for name, group in sorted(reasons.items())},
        # The steps of a fix, in order. A later step is never larger than an earlier one.
        "funnel": [
            {"step": "Fix runs started", **_counted(fixes)},
            {
                "step": "Defect reproduced by a test",
                **_counted(f for f in fixes if _is_reproduced(f)),
            },
            {"step": "Fix verified by that test", **_counted(f for f in fixes if _is_verified(f))},
            {
                "step": "Verified fix opened as a pull request",
                **_counted(f for f in fixes if _is_verified(f) and _pr_opened(f)),
            },
        ],
        # Every pull request opened, verified or a draft with its open checks stated.
        "pull_requests_opened": _counted(f for f in fixes if _pr_opened(f)),
        "models": {name: _usage(calls) for name, calls in sorted(models.items())},
        # Zero ratings is reported as zero ratings, not left out.
        "advice_ratings": {"total": len(raw["feedback"]), "by_disposition": feedback},
    }


# ---- Timeline comparison ------------------------------------------------------------------

COMPARISON_NOTES = (
    "Elapsed time, not effort: the engineer's time includes nights, weekends and other work. "
    "No logged working hours are stored, so no saved-hours figure is given.",
    "Not the same deliverable: the engineer's change was reviewed and merged. VisionIQ's is a "
    "candidate that passed its own tests and still needs CI and a human review.",
    "The pairing of the two tickets was declared by the person who generated this report. It is "
    "not a stored fact.",
)


def _first(states: Sequence[Row], name: str) -> Any:
    return next((row["at"] for row in states if row.get("state") == name), None)


def _comparison(
    pair: tuple[str, str],
    tickets: Sequence[dict],
    raw: Mapping[str, Sequence[Row]],
    commit_dates: Mapping[str, str],
) -> dict:
    benchmark_id, original_id = pair
    states = [row for row in raw["original_states"] if str(row["ticket_id"]) == original_id]
    transitions: list[dict] = []
    for row in states:
        if not transitions or transitions[-1]["state"] != row.get("state"):
            transitions.append({"state": row.get("state"), "at": _iso(row["at"])})
    links = [row for row in raw["original_links"] if str(row["ticket_id"]) == original_id]
    shas = sorted({row["commit_sha"] for row in links if row.get("commit_sha")})
    linked_prs = sorted({row["pull_request_id"] for row in links if row.get("pull_request_id")})
    commits = [{"sha": sha, "authored_at": commit_dates.get(sha)} for sha in shas]
    dated = sorted(c["authored_at"] for c in commits if c["authored_at"])
    original = {
        "ticket_id": original_id,
        "found": bool(states),
        "transitions": transitions,
        "created_at": _iso(states[0]["at"]) if states else None,
        "active_at": _iso(_first(states, "Active")),
        "resolved_at": _iso(_first(states, "Resolved")),
        "closed_at": _iso(_first(states, "Closed")),
        "pull_requests": [
            {
                "pull_request_id": row["pull_request_id"],
                "status": row.get("status"),
                "at": _iso(row["at"]),
            }
            for row in raw["original_pull_requests"]
            if row["pull_request_id"] in linked_prs
        ],
        "commits": commits,
        "first_commit_at": dated[0] if dated else None,
        "changed_files": sorted(
            {
                _path(path)
                for row in raw.get("original_change_sets", [])
                if str(row["pull_request_id"]) in {str(pr) for pr in linked_prs}
                for path in row.get("paths") or []
            }
        ),
    }

    ticket = next((t for t in tickets if t["ticket_id"] == benchmark_id), None)
    fixes = ticket["fix_runs"] if ticket else []
    verified = next((f for f in fixes if _is_verified(f)), None)
    brief = None
    if ticket and verified:
        # The brief and the fix it started share a trace: one pickup, followed end to end.
        runs = {run["run_id"]: run for run in raw["runs"]}
        trace = verified["trace_id"]
        brief = next(
            (
                b
                for b in ticket["brief_runs"]
                if trace and runs[b["run_id"]].get("trace_id") == trace
            ),
            None,
        )
    started = brief["requested_at"] if brief else (verified["requested_at"] if verified else None)
    earlier = [
        f
        for f in fixes
        if verified and (f["requested_at"] or "") < (verified["requested_at"] or "")
    ]
    visioniq = {
        "ticket_id": benchmark_id,
        "found": ticket is not None,
        "verified_run_id": verified["run_id"] if verified else None,
        "brief_run_id": brief["run_id"] if brief else None,
        "started_at": started,
        "time_to_brief_ms": brief["publication"]["time_to_brief_ms"]
        if brief and brief["publication"]
        else None,
        "fix_completed_at": verified["completed_at"] if verified else None,
        "fix_total_ms": verified["total_ms"] if verified else None,
        "fix_runs_before_the_verified_one": _counted(earlier),
        "first_fix_run_at": min(
            (f["requested_at"] for f in fixes if f["requested_at"]), default=None
        ),
        "pull_request_opened": bool(verified and _pr_opened(verified)),
        "model": verified["model"] if verified else None,
    }
    measures = [
        {
            "label": "Work started to a tested candidate fix",
            "original_ms": _elapsed_ms(original["active_at"], original["first_commit_at"]),
            "original_basis": "ticket moved to Active, to the first commit linked to the ticket",
            "visioniq_ms": _elapsed_ms(started, visioniq["fix_completed_at"]),
            "visioniq_basis": "brief run requested, to the verified fix run completed",
        },
        {
            "label": "Work started to the fix merged",
            "original_ms": _elapsed_ms(original["active_at"], original["resolved_at"]),
            "original_basis": "ticket moved to Active, to ticket Resolved",
            "visioniq_ms": None,
            "visioniq_basis": "not reached: a draft pull request was opened, not merged"
            if visioniq["pull_request_opened"]
            else "not reached: no pull request was opened",
        },
        {
            "label": "Ticket waiting before analysis",
            "original_ms": _elapsed_ms(original["created_at"], original["active_at"]),
            "original_basis": "ticket created, to ticket moved to Active",
            "visioniq_ms": visioniq["time_to_brief_ms"],
            "visioniq_basis": "ticket picked up, to the brief posted on the ticket",
        },
    ]
    notes = list(COMPARISON_NOTES)
    before = visioniq["fix_runs_before_the_verified_one"]["value"]
    if before:
        notes.insert(
            2,
            f"The verified run was not the first: {before} earlier fix run(s) on this ticket "
            "are stored and did not end verified.",
        )
    if not original["first_commit_at"] and shas:
        notes.append(
            "The dates of the linked commits are not stored; give the report a clone of the "
            "repository (--repo) to read them from its history."
        )
    # Did VisionIQ look where the engineer actually fixed it? Paths only, from stored change sets.
    check = ticket["scope_check"] if ticket else _scope_check({"brief_runs": [], "fix_runs": []})
    engineer = original["changed_files"]
    scope = {
        "engineer_changed_files": engineer,
        "brief_predicted_files": check["predicted_files"],
        "visioniq_changed_files": check["changed_files"],
        "visioniq_fix_run_id": check["fix_run_id"],
        "predicted_and_fixed_by_engineer": _matched(check["predicted_files"], engineer),
        "changed_by_both": _matched(check["changed_files"], engineer),
        "missed_by_visioniq": sorted(set(engineer) - set(check["changed_files"])),
    }
    return {
        "benchmark_ticket": benchmark_id,
        "original_ticket": original_id,
        "original": original,
        "visioniq": visioniq,
        "measures": measures,
        "scope": scope,
        "notes": notes,
    }


def build(
    raw: Mapping[str, Sequence[Row]],
    *,
    pairs: Sequence[tuple[str, str]] = (),
    commit_dates: Mapping[str, str] | None = None,
    include_diff: bool = False,
    tickets: Sequence[str] = (),
    generated_at: datetime | None = None,
    source: Mapping[str, Any] | None = None,
) -> dict:
    """The report. ``tickets`` limits it to those ticket ids; ``pairs`` are (copy, original)."""
    listed = _tickets(raw, include_diff)
    if tickets:
        wanted = set(tickets)
        listed = [ticket for ticket in listed if ticket["ticket_id"] in wanted]
    kept = {
        run["run_id"] for ticket in listed for run in [*ticket["brief_runs"], *ticket["fix_runs"]]
    }
    scoped = {
        **raw,
        "calls": [call for call in raw["calls"] if call["run_id"] in kept],
        "feedback": [row for row in raw["feedback"] if row["run_id"] in kept],
    }
    report = {
        "schema_version": SCHEMA_VERSION,
        "scorecard": _scorecard(listed, scoped),
        "tickets": listed,
        "comparisons": [_comparison(pair, listed, raw, commit_dates or {}) for pair in pairs],
    }
    # S14-10: where the figures came from and a fingerprint of them, so two copies of the
    # report can be told apart and a figure can be checked against the stored rows.
    content = json.dumps(report, sort_keys=True, default=str).encode("utf-8")
    report["provenance"] = {
        "generated_at": _iso(generated_at or datetime.now(UTC)),
        "source": dict(source or {}),
        "rows_read": {name: len(rows) for name, rows in sorted(raw.items())},
        "declared_pairs": [{"benchmark": a, "original": b} for a, b in pairs],
        "content_sha256": hashlib.sha256(content).hexdigest(),
        "written_by": "code only: no model produced or summarised any figure in this report",
    }
    return report
