"""Conservative point-in-time eligibility for archived evidence.

The baseline date is not proof of Git ancestry. Until ancestry and derived
provenance are available, omit code, PRs, lessons, and graph-derived facts.
A work-item revision's ChangedDate does not date its comments: only fields of
the exact indexed revision are eligible; discussion is intentionally excluded.
"""

from __future__ import annotations

from datetime import datetime

# The current access revision is checked separately from the exact indexed
# content revision. Hash equality matters because some providers reuse IDs.
# No SQL here depends on the branch name or ingestion date alone.
ELIGIBLE_CHUNK_SQL = """
    c.kind IN ('work_item_current', 'design_page')
    AND c.source_updated_at <= %(history_cutoff)s
    AND (c.kind <> 'work_item_current'
         OR c.section IN ('Description', 'Repro steps', 'Acceptance criteria'))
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
    )
"""

HISTORICAL_LIMITATION = (
    "Historical retrieval excludes PRs, commits, discussions, lessons and graph-derived "
    "facts until their baseline eligibility can be established. The retained index may "
    "not contain the historical revision of every source."
)


def validate_cutoff(cutoff: datetime) -> datetime:
    """Reject ambiguous or naive cutoff values rather than using local time."""
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValueError("history cutoff must include a timezone")
    return cutoff
