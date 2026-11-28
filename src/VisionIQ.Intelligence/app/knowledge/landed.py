"""Which recorded changes count as landed code, for every reader of fix history.

A pull request counts once completed. A commit counts unless it is VisionIQ's own fix commit or
belongs to a pull request linked to a ticket (that pull request is counted instead). Status is
read when the query runs, so a reactivated pull request counts once completed.
"""

from __future__ import annotations

# ``cs`` is evidence.fix_change_sets.
LANDED_CHANGE = """(
    (cs.fix_kind = 'pull_request' AND EXISTS (
        SELECT 1
        FROM evidence.source_items AS landed_pr
        JOIN evidence.source_revisions AS landed_rev
          ON landed_rev.item_key = landed_pr.item_key
         AND landed_rev.provider_revision_id = landed_pr.latest_revision_id
        WHERE landed_pr.item_key = cs.provenance_item_key
          AND landed_pr.kind = 'pull_request'
          AND landed_rev.redacted_payload ->> 'status' = 'completed'))
    OR (cs.fix_kind = 'commit'
        AND NOT EXISTS (
            SELECT 1 FROM workflow.fix_pull_requests AS own
            WHERE lower(own.verified_head_sha) = cs.fix_id)
        AND NOT EXISTS (
            SELECT 1 FROM evidence.ticket_fix_links AS via_pr
            WHERE via_pr.source_instance = cs.source_instance
              AND via_pr.project_id = cs.project_id
              AND via_pr.repository_id = cs.repository_id
              AND via_pr.pull_request_id IS NOT NULL
              AND lower(via_pr.commit_sha) = cs.fix_id))
)"""
