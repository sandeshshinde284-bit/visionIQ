"""The database reads behind a fix run: the ticket, the brief's scope and the area's past fixes.

Everything goes through the run's access scopes, exactly as the brief does. The pipeline talks to
:class:`FixSources`, so the unit tests run it with in-memory fakes.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

import psycopg

from app.brief import risk as risk_rules
from app.brief.history import _FIX_JOIN, BriefSources, TicketText
from app.defect import outcomes
from app.events.envelope import AnalysisRequestedV1
from app.knowledge.retrieval import extract_signals

MAX_HISTORICAL_FIXES = 50


@dataclass(frozen=True)
class HistoricalFix:
    """A past fix in the same files, with every path it changed (its tests among them)."""

    ticket_id: str
    fix_reference: str
    paths: tuple[str, ...]
    # How the ticket-to-fix link itself was established (LRN-04).
    link: Literal["explicit", "inferred"] = "explicit"
    # Commits known to carry the fix (merge commit included), to check it is in the base.
    commits: tuple[str, ...] = ()


class FixSources(Protocol):
    def load_ticket(self, project_id: str, ticket_id: str) -> TicketText | None: ...

    def brief_scope(self, project_id: str, ticket_id: str) -> tuple[str, ...]:
        """The files the ticket's latest brief predicted (BRF-03); empty when there is none."""
        ...

    def historical_scope(self, ticket: TicketText) -> tuple[str, ...]:
        """Citable, authorized historical fix paths when no saved source scope resolves."""
        ...

    def brief_risk_band(self, project_id: str, ticket_id: str) -> str | None:
        """The risk band of the ticket's latest brief (LOW, MODERATE, HIGH, INSUFFICIENT_DATA);
        None when there is none. Only read when models are selected by complexity."""
        ...

    def historical_fixes(self, ticket: TicketText, paths: Sequence[str]) -> list[HistoricalFix]:
        """Past fixes that changed one of ``paths`` (full repository paths, not file names)."""
        ...

    def past_outcomes(
        self, project_id: str, ticket_id: str, paths: Sequence[str]
    ) -> tuple[str, ...]:
        """Lessons from what people did with VisionIQ's earlier fixes of this ticket or of
        ``paths``, and with the advice of its brief (app/defect/outcomes.py)."""
        ...

    def brief_document(self, project_id: str, ticket_id: str) -> dict | None:
        """The ticket's latest brief as stored (advice, risk, evidence, limitations); None when
        there is none. A fix task carries it to the developer's machine."""
        ...


# Pin the parent to the same immutable execution context; no latest-brief fallback.
HISTORICAL_PARENT_SQL = """
SELECT b.document
FROM knowledge.briefs AS b
JOIN knowledge.analysis_requests AS q ON q.run_id = b.run_id AND q.result_id = b.brief_id
WHERE b.run_id = %(parent)s AND b.tenant_id = %(tenant)s AND q.tenant_id = %(tenant)s
  AND b.project_id = %(project)s AND b.ticket_id = %(ticket)s
  AND b.ticket_revision = %(revision)s
  AND q.project_id = %(project)s AND q.ticket_id = %(ticket)s
  AND q.ticket_revision = %(revision)s AND q.repository_id = %(repository)s
  AND q.base_commit_sha = %(base)s AND q.security_scope_id = %(scope)s
  AND q.analysis_mode = 'brief' AND q.status = 'completed'
  AND q.result_state = b.state AND b.state <> 'BLOCKED'
  AND (q.request_event -> 'data' ->> 'history_cutoff')::timestamptz = %(cutoff)s
  AND (q.request_event -> 'data' ->> 'target_branch') IS NOT DISTINCT FROM %(branch)s
"""

BRIEF_RISK_BAND_SQL = """
SELECT risk_band
FROM knowledge.briefs
WHERE project_id = %(project)s AND ticket_id = %(ticket)s AND state <> 'BLOCKED'
ORDER BY created_at DESC
LIMIT 1
"""

BRIEF_DOCUMENT_SQL = """
SELECT document
FROM knowledge.briefs
WHERE project_id = %(project)s AND ticket_id = %(ticket)s AND state <> 'BLOCKED'
ORDER BY created_at DESC
LIMIT 1
"""

BRIEF_SCOPE_SQL = """
SELECT document -> 'predicted_scope'
FROM knowledge.briefs
WHERE project_id = %(project)s AND ticket_id = %(ticket)s AND state <> 'BLOCKED'
ORDER BY created_at DESC
LIMIT 1
"""

# ENH-02: the enhancement guidance (ENH-01) a starter scaffold is built from. Same ticket
# revision as the starter run: guidance for an older revision of the ticket is not used.
GUIDANCE_SQL = """
SELECT document
FROM knowledge.briefs
WHERE project_id = %(project)s AND ticket_id = %(ticket)s AND ticket_revision = %(revision)s
  AND state <> 'BLOCKED' AND document ->> 'kind' = 'enhancement'
ORDER BY created_at DESC
LIMIT 1
"""

# Fixes of readable tickets that changed a file in scope and were not reverted: the tests such a
# fix added or changed are the area's historical regression tests (design 4.5.1, tier 2).
# The match is on the full path (case and a leading slash aside), not on the file name: a fix in
# another repository that touched a file called utils.py is not history of this area.
_PATH = "lower(ltrim(replace(p.path, chr(92), '/'), '/'))"
# Each fix once (a pull request has a link per commit), most recent first, explicit links preferred;
# a fix reverted on any of its links is left out.
HISTORICAL_FIXES_SQL = f"""
SELECT ticket_id, fix_kind, fix_id, source_classification, paths,
       CASE WHEN fix_kind = 'commit' THEN ARRAY[fix_id] ELSE ARRAY(
           SELECT DISTINCT lower(own.commit_sha) FROM evidence.ticket_fix_links AS own
           WHERE own.source_instance = fixes.source_instance
             AND own.project_id = fixes.project_id
             AND own.repository_id = fixes.repository_id
             AND own.pull_request_id = fixes.fix_id AND own.commit_sha IS NOT NULL
           ORDER BY 1 LIMIT 50) END AS commits
FROM (
    SELECT DISTINCT ON (cs.fix_kind, cs.fix_id)
           l.ticket_id, cs.fix_kind, cs.fix_id, l.source_classification, cs.paths[1:200] AS paths,
           coalesce(t.latest_source_updated_at, l.last_seen_at) AS updated,
           cs.source_instance, cs.project_id, cs.repository_id
    {_FIX_JOIN}
      AND t.item_key <> %(self)s
      AND NOT EXISTS (
          SELECT 1 FROM evidence.ticket_fix_links AS rev
          WHERE rev.source_instance = cs.source_instance AND rev.project_id = cs.project_id
            AND rev.repository_id = cs.repository_id
            AND jsonb_array_length(rev.revert_commit_shas) > 0
            AND ((cs.fix_kind = 'pull_request' AND rev.pull_request_id = cs.fix_id)
              OR (cs.fix_kind = 'commit' AND lower(rev.commit_sha) = cs.fix_id)))
      AND EXISTS (SELECT 1 FROM unnest(cs.paths) AS p(path) WHERE {_PATH} = ANY(%(files)s))
    ORDER BY cs.fix_kind, cs.fix_id, updated DESC, l.source_classification = 'explicit' DESC
) AS fixes
ORDER BY updated DESC, fix_id
LIMIT {MAX_HISTORICAL_FIXES}
"""


class PostgresFixSources:
    """:class:`FixSources` over PostgreSQL, bound to one run's access scopes."""

    def __init__(
        self,
        connect: Callable[[], psycopg.Connection],
        brief_sources: BriefSources,
        scopes: Sequence[str],
        historical_parent: dict | None = None,
    ) -> None:
        self._connect = connect
        self._brief_sources = brief_sources
        self._scopes = [scope for scope in scopes if scope]
        self._historical_parent = historical_parent

    def for_historical_run(
        self, request: AnalysisRequestedV1, tenant_id: str
    ) -> PostgresFixSources:
        """Bind FIX to the exact producing BRIEF and to the same evidence cutoff."""
        if request.history_cutoff is None or request.parent_brief_run_id is None:
            raise ValueError("Historical FIX requires the exact parent brief and cutoff")
        if self._scopes != [request.security_scope_id]:
            raise PermissionError("Historical FIX scope mismatch")
        bind = getattr(self._brief_sources, "for_historical_run", None)
        if bind is None:
            raise RuntimeError("Historical source reader unavailable")
        with self._connect() as connection:
            row = connection.execute(
                HISTORICAL_PARENT_SQL,
                {
                    "parent": request.parent_brief_run_id,
                    "tenant": tenant_id,
                    "project": request.project_id,
                    "ticket": request.ticket_id,
                    "revision": request.ticket_revision,
                    "repository": request.repository_id,
                    "base": request.base_commit_sha,
                    "scope": request.security_scope_id,
                    "cutoff": request.history_cutoff,
                    "branch": request.target_branch,
                },
            ).fetchone()
        if row is None or not isinstance(row[0], dict):
            raise ValueError("The historical parent brief is missing or has a different context")
        return PostgresFixSources(
            self._connect,
            bind(
                request.history_cutoff, request.ticket_revision,
                request.repository_id, request.base_commit_sha,
            ),
            self._scopes,
            historical_parent=row[0],
        )

    @property
    def historical_context_bound(self) -> bool:
        return self._historical_parent is not None

    def load_ticket(self, project_id: str, ticket_id: str) -> TicketText | None:
        return self._brief_sources.load_ticket(project_id, ticket_id)

    def brief_scope(self, project_id: str, ticket_id: str) -> tuple[str, ...]:
        if self._historical_parent is not None:
            row = (self._historical_parent.get("predicted_scope"),)
        else:
            with self._connect() as connection:
                row = connection.execute(
                    BRIEF_SCOPE_SQL, {"project": project_id, "ticket": ticket_id}
                ).fetchone()
        if row is None or not isinstance(row[0], list):
            return ()
        return tuple(
            str(item["path"]) for item in row[0] if isinstance(item, dict) and "path" in item
        )

    def brief_risk_band(self, project_id: str, ticket_id: str) -> str | None:
        if self._historical_parent is not None:
            risk = self._historical_parent.get("risk")
            return risk.get("band") if isinstance(risk, dict) else None
        with self._connect() as connection:
            row = connection.execute(
                BRIEF_RISK_BAND_SQL, {"project": project_id, "ticket": ticket_id}
            ).fetchone()
        return str(row[0]) if row is not None and row[0] else None

    def brief_document(self, project_id: str, ticket_id: str) -> dict | None:
        if self._historical_parent is not None:
            return self._historical_parent
        with self._connect() as connection:
            row = connection.execute(
                BRIEF_DOCUMENT_SQL, {"project": project_id, "ticket": ticket_id}
            ).fetchone()
        return row[0] if row is not None and isinstance(row[0], dict) else None

    def historical_scope(self, ticket: TicketText) -> tuple[str, ...]:
        """Find historical candidates using the same independent retrieval anchors as BRIEF.

        Retrieval and fix paths are ACL-filtered by BriefSources. These are *candidate*
        paths, not a claimed root cause; the caller must match them against the pinned
        tree and the repository's path policy before showing them to a model.
        """
        if not self._scopes:
            return ()
        evidence = self._brief_sources.search(
            f"{ticket.title}\n{ticket.text}", exclude=[ticket.item_key], limit=8
        )
        anchors = [
            result
            for result in evidence.results
            if result.lanes.get("code_path")
            or ("keyword" in result.lanes and "vector" in result.lanes)
        ]
        if not anchors:
            return ()
        fix_paths = self._brief_sources.changed_files([result.item_key for result in anchors])
        # Scope inference already limits anchors and caps its number of paths. Supply
        # provenance IDs so we only return paths tied to a readable evidence item.
        evidence_ids = {
            result.item_key: f"E{index}" for index, result in enumerate(evidence.results, start=1)
        }
        inferred = risk_rules.predict_scope(
            extract_signals(f"{ticket.title}\n{ticket.text}"),
            evidence.results,
            fix_paths,
            evidence_ids,
        )
        return tuple(
            item.path
            for item in inferred
            if item.basis == "changed_by_past_fix" and item.evidence_ids
        )

    def guidance(self, project_id: str, ticket_id: str, ticket_revision: int) -> dict | None:
        """The stored enhancement guidance of this ticket revision; None when there is none."""
        if self._historical_parent is not None:
            return self._historical_parent if self._historical_parent.get("kind") == "enhancement" else None
        with self._connect() as connection:
            row = connection.execute(
                GUIDANCE_SQL,
                {"project": project_id, "ticket": ticket_id, "revision": ticket_revision},
            ).fetchone()
        return row[0] if row is not None and isinstance(row[0], dict) else None

    def past_outcomes(
        self, project_id: str, ticket_id: str, paths: Sequence[str]
    ) -> tuple[str, ...]:
        # Later AI feedback and prior benchmark outputs are not historical engineering evidence.
        if self._historical_parent is not None:
            return ()
        names = sorted({path.replace("\\", "/").lstrip("/").lower() for path in paths} - {""})
        arguments = {"project": project_id, "ticket": ticket_id, "files": names}
        with self._connect() as connection:
            fixes = connection.execute(outcomes.PAST_FIXES_SQL, arguments).fetchall()
            rated = connection.execute(outcomes.RATED_ADVICE_SQL, arguments).fetchall()
        return outcomes.lessons(
            ticket_id,
            [
                outcomes.PastFix(
                    str(ticket), outcome, bool(changed), tuple(paths or ()), cause or ""
                )
                for ticket, outcome, changed, paths, cause in fixes
            ],
            [
                outcomes.RatedAdvice(advice_id, disposition, statement or "", note or "")
                for advice_id, disposition, note, statement in rated
            ],
        )

    def historical_fixes(self, ticket: TicketText, paths: Sequence[str]) -> list[HistoricalFix]:
        names = sorted({path.replace("\\", "/").lstrip("/").lower() for path in paths} - {""})
        if not names or not self._scopes:
            return []
        if self._historical_parent is not None:
            read = getattr(self._brief_sources, "historical_fix_rows", None)
            if read is None:
                return []
            rows = read(files=names, self_key=ticket.item_key)
            distinct: dict[tuple[str, str], HistoricalFix] = {}
            for ticket_id, _, kind, fix_id, classification, paths, sha, _ in rows:
                if not sha:
                    continue
                distinct.setdefault(
                    (kind, fix_id),
                    HistoricalFix(
                        ticket_id,
                        f"PR {fix_id}" if kind == "pull_request" else f"commit {fix_id[:12]}",
                        tuple(paths),
                        "inferred" if classification == "inferred" else "explicit",
                        (sha,),
                    ),
                )
            return list(distinct.values())[:MAX_HISTORICAL_FIXES]
        with self._connect() as connection:
            # nosemgrep: sqlalchemy-execute-raw-query
            rows = connection.execute(
                HISTORICAL_FIXES_SQL,
                {"scopes": self._scopes, "files": names, "self": ticket.item_key},
            ).fetchall()
        return [
            HistoricalFix(
                ticket_id,
                f"PR {fix_id}" if kind == "pull_request" else f"commit {fix_id[:12]}",
                tuple(paths),
                "inferred" if classification == "inferred" else "explicit",
                tuple(commits or ()),
            )
            for ticket_id, kind, fix_id, classification, paths, commits in rows
        ]
