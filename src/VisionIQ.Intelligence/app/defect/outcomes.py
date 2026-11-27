"""Learn from outcomes: what people did with VisionIQ's earlier fixes and advice.

Two records feed the next fix of a ticket or of the same files:

- how each draft pull request VisionIQ opened ended (``workflow.fix_pull_requests.outcome``,
  recorded by the API): merged as proposed or merged after people changed it (an abandoned one
  carries no reason, so it teaches nothing);
- the engineers' ratings of the brief's advice on the ticket (``workflow.advice_feedback``,
  BRF-06): advice they rejected or modified, with their note.

They become a few short lessons the fixer is shown next to its other facts. A lesson reports what
people decided; it is never proof that a fix or advice was right or wrong (design 8.10), so it
steers the approach and never replaces the tests.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.knowledge.redaction import redact

MAX_LESSONS = 6
MAX_FILES_NAMED = 3
MAX_TEXT = 240

# A JSON array, or an empty one: jsonb_array_elements fails on null and on a scalar, and the
# planner may evaluate it for rows another condition would have excluded (a run with no patch).
_FILES = (
    "CASE WHEN jsonb_typeof(f.document -> 'patch' -> 'files') = 'array' "
    "THEN f.document -> 'patch' -> 'files' ELSE '[]'::jsonb END"
)
_ADVICE = (
    "CASE WHEN jsonb_typeof(b.document -> 'advice') = 'array' "
    "THEN b.document -> 'advice' ELSE '[]'::jsonb END"
)

# The project's VisionIQ pull requests that people completed or abandoned, for this ticket or with
# a changed file in ``files``; the newest first.
PAST_FIXES_SQL = f"""
SELECT r.ticket_id, p.outcome, p.closed_head_sha <> p.verified_head_sha AS changed_by_people,
       ARRAY(SELECT x ->> 'path' FROM jsonb_array_elements({_FILES}) x) AS paths,
       coalesce(f.document -> 'patch' ->> 'cause', '') AS cause
FROM workflow.fix_pull_requests p
JOIN workflow.analysis_runs r ON r.run_id = p.run_id
JOIN knowledge.fix_runs f ON f.fix_id = p.result_id AND f.run_id = p.run_id
WHERE p.status = 'published' AND p.outcome IS NOT NULL AND r.project_id = %(project)s
  AND (r.ticket_id = %(ticket)s
       OR EXISTS (SELECT 1 FROM jsonb_array_elements({_FILES}) x
                  WHERE lower(ltrim(replace(x ->> 'path', chr(92), '/'), '/'))
                        = ANY(%(files)s::text[])))
ORDER BY p.closed_at DESC
LIMIT 20
"""

# The latest rating of each advice item of this ticket's briefs that engineers rejected or
# modified, with the advice text from the brief it belongs to.
RATED_ADVICE_SQL = f"""
SELECT advice_id, disposition, note, statement FROM (
    SELECT DISTINCT ON (a.result_id, a.advice_id)
           a.advice_id, a.disposition, coalesce(a.note, '') AS note, a.rated_at,
           coalesce((SELECT item ->> 'statement'
                     FROM jsonb_array_elements({_ADVICE}) item
                     WHERE item ->> 'advice_id' = a.advice_id LIMIT 1), '') AS statement
    FROM workflow.advice_feedback a
    JOIN workflow.analysis_runs r ON r.run_id = a.run_id
    LEFT JOIN knowledge.briefs b ON b.run_id = a.run_id
    WHERE r.project_id = %(project)s AND r.ticket_id = %(ticket)s
    ORDER BY a.result_id, a.advice_id, a.rated_at DESC
) latest
WHERE disposition IN ('REJECTED', 'MODIFIED')
ORDER BY rated_at DESC
LIMIT 10
"""


@dataclass(frozen=True)
class PastFix:
    """A VisionIQ pull request people ended."""

    ticket_id: str
    outcome: Literal["completed", "abandoned"]
    changed_by_people: bool
    paths: tuple[str, ...]
    cause: str = ""


@dataclass(frozen=True)
class RatedAdvice:
    """Advice on this ticket's brief that an engineer rejected or modified."""

    advice_id: str
    disposition: Literal["REJECTED", "MODIFIED"]
    statement: str
    note: str = ""


def _short(text: str, limit: int = MAX_TEXT) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _files(paths: Sequence[str]) -> str:
    names = [path.replace("\\", "/").rsplit("/", 1)[-1] for path in paths[:MAX_FILES_NAMED]]
    more = len(paths) - len(names)
    return ", ".join(names) + (f" and {more} more" if more > 0 else "")


def _fix_lesson(fix: PastFix, ticket_id: str) -> str:
    which = "this ticket" if fix.ticket_id == ticket_id else f"ticket {fix.ticket_id}"
    where = f" (it changed {_files(fix.paths)})" if fix.paths else ""
    if fix.changed_by_people:
        return (
            f"An earlier VisionIQ fix for {which}{where} was merged only after people changed "
            "it: check the current code of those files rather than assuming the first approach."
        )
    return f"An earlier VisionIQ fix for {which}{where} was merged as proposed."


def _advice_lesson(advice: RatedAdvice) -> str:
    verb = "rejected" if advice.disposition == "REJECTED" else "changed"
    note = f" Their note: {_short(advice.note, 160)}" if advice.note else ""
    statement = _short(advice.statement) or advice.advice_id
    return f'Engineers {verb} this advice on the ticket\'s brief: "{statement}".{note}'


def lessons(
    ticket_id: str, fixes: Sequence[PastFix], advice: Sequence[RatedAdvice]
) -> tuple[str, ...]:
    """At most :data:`MAX_LESSONS` lines: this ticket's own history first, then fixes people
    changed in the same files, then one fix merged as proposed.

    Abandoned pull requests are left out: no reason is recorded, and a draft is also abandoned
    when a test run is cleaned up (seen live, 117024: a fixer was told its correct approach had
    been abandoned)."""
    merged = [fix for fix in fixes if fix.outcome == "completed"]
    own = [fix for fix in merged if fix.ticket_id == ticket_id]
    others = [fix for fix in merged if fix.ticket_id != ticket_id]
    warnings = [fix for fix in others if fix.changed_by_people]
    accepted = [fix for fix in others if fix not in warnings][:1]
    lines = [
        *(_fix_lesson(fix, ticket_id) for fix in own),
        *(_advice_lesson(item) for item in advice),
        *(_fix_lesson(fix, ticket_id) for fix in [*warnings, *accepted]),
    ]
    # Engineers' rating notes and a fix's stated cause reach model prompts and the fix task for a
    # developer's machine: masked like any other text that leaves (found in review: a token in a
    # note came out unchanged).
    unique = list(dict.fromkeys(redact(line).text for line in lines))
    return tuple(unique[:MAX_LESSONS])
