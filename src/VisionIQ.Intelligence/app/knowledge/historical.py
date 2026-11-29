"""Conservative point-in-time eligibility for archived evidence.

Commit SHA ancestry is stronger than a timestamp. Mutable PR descriptions are
eligible only when the exact archived revision was observed by the cutoff.
Never date discussion, lessons or graph aggregates using the parent record's date.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class HistoricalCodeScope:
    """Ancestry of one authorized repository and exact baseline, obtained from Git."""

    repository_url: str
    ancestors: tuple[str, ...]


def code_parameters(scope: HistoricalCodeScope | None) -> dict:
    return {
        "history_repo_url": scope.repository_url.rstrip("/") if scope else "",
        "history_ancestors": list(scope.ancestors) if scope else [],
    }


# Current access is checked separately from the exact indexed revision. Hash
# equality matters because providers can reuse IDs. The cutoff is a bound, not
# proof that a mutable object has not changed since then.
ELIGIBLE_CHUNK_SQL = """
    c.kind IN ('work_item_current', 'design_page', 'commit', 'pull_request')
    AND c.source_updated_at <= %(history_cutoff)s
    AND EXISTS (
        SELECT 1 FROM evidence.source_items AS i
        JOIN evidence.source_revisions AS r
          ON r.item_key = i.item_key AND r.provider_revision_id = c.provider_revision_id
        JOIN evidence.source_revisions AS current_acl
          ON current_acl.item_key = i.item_key
         AND current_acl.provider_revision_id = i.latest_revision_id
        JOIN knowledge.index_entries AS entry
          ON entry.entry_key = c.entry_key AND entry.item_key = i.item_key
         AND entry.provider_revision_id = r.provider_revision_id
         AND entry.source_content_sha256 = r.content_sha256
        WHERE i.item_key = c.item_key AND i.deleted_at IS NULL
          AND i.kind = c.kind
          AND r.source_updated_at <= %(history_cutoff)s
          AND r.acl_verified AND current_acl.acl_verified
          AND r.acl_principals ?| %(scopes)s
          AND current_acl.acl_principals ?| %(scopes)s
          AND (
              (i.kind = 'work_item_current'
               AND c.section IN ('Description', 'Repro steps', 'Acceptance criteria'))
              OR i.kind = 'design_page'
              OR (
                  i.provider = 'azure_devops'
                  AND %(history_repo_url)s <> ''
                  AND lower(left(r.source_url, length(%(history_repo_url)s) + 1))
                        = lower(%(history_repo_url)s || '/')
                  AND (
                      (i.kind = 'commit'
                       AND lower(i.external_id) = ANY(%(history_ancestors)s::text[]))
                      OR (i.kind = 'pull_request'
                          AND c.section = 'Description'
                          AND r.redacted_payload ->> 'status' = 'completed'
                          AND (r.redacted_payload ->> 'closedDate')::timestamptz
                              <= %(history_cutoff)s
                          AND lower(r.redacted_payload ->> 'mergeCommitId')
                              = ANY(%(history_ancestors)s::text[])
                          AND r.observed_at <= %(history_cutoff)s)
                  )
              )
          )
    )
"""

HISTORICAL_LIMITATION = (
    "Historical retrieval includes eligible indexed fields, pages and verified ancestor "
    "commits; completed PR text also requires a pre-cutoff archive observation. "
    "Discussions, lessons and graph-derived facts without historical provenance are omitted. "
    "The retained index may not contain every historical revision."
)


def validate_cutoff(cutoff: datetime) -> datetime:
    """Reject ambiguous or naive cutoff values rather than using local time."""
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValueError("history cutoff must include a timezone")
    return cutoff
