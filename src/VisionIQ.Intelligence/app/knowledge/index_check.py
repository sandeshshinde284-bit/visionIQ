"""Checks the published search index holds nothing that should not be searchable.

``python -m app.knowledge.index_check`` prints counts as JSON and exits 1 when VisionIQ draft
commits (by VisionIQ's own record) or abandoned pull requests are still searchable, or entries
from an older chunker remain.
"""

from __future__ import annotations

import json
import os
import sys

import psycopg
from psycopg.conninfo import make_conninfo

from app.knowledge.chunking import CHUNKER_VERSION

CHECK_SQL = """
WITH live AS (
    SELECT se.item_key, se.entry_key
    FROM knowledge.snapshot_pointer AS sp
    JOIN knowledge.snapshot_entries AS se ON se.snapshot_id = sp.snapshot_id
)
SELECT
    (SELECT count(DISTINCT c.item_key)
     FROM live JOIN knowledge.index_chunks AS c ON c.entry_key = live.entry_key
     JOIN evidence.source_items AS i ON i.item_key = c.item_key
     WHERE c.kind = 'commit' AND EXISTS (
         SELECT 1 FROM workflow.fix_pull_requests AS own
         WHERE lower(own.verified_head_sha) = lower(i.external_id))) AS draft_commits,
    (SELECT count(DISTINCT c.item_key)
     FROM live JOIN knowledge.index_chunks AS c ON c.entry_key = live.entry_key
     JOIN evidence.source_items AS i ON i.item_key = c.item_key
     JOIN evidence.source_revisions AS r
       ON r.item_key = i.item_key AND r.provider_revision_id = i.latest_revision_id
     WHERE c.kind = 'pull_request' AND r.redacted_payload ->> 'status' = 'abandoned')
        AS abandoned_pull_requests,
    (SELECT count(*)
     FROM live JOIN knowledge.index_entries AS e ON e.entry_key = live.entry_key
     WHERE e.chunker_version <> %(chunker)s) AS older_chunker_entries
"""


def check(conninfo: str) -> dict[str, int]:
    with psycopg.connect(conninfo) as conn:
        row = conn.execute(CHECK_SQL, {"chunker": CHUNKER_VERSION}).fetchone()
    assert row is not None
    return {
        "draft_commits": int(row[0]),
        "abandoned_pull_requests": int(row[1]),
        "older_chunker_entries": int(row[2]),
    }


def main() -> int:
    conninfo = make_conninfo(
        "",
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_INTELLIGENCE_USER"],
        password=os.environ["DB_INTELLIGENCE_PASSWORD"],
        sslmode=os.environ.get("DB_SSL_MODE", "prefer"),
    )
    counts = check(conninfo)
    print(json.dumps(counts))
    return 1 if any(counts.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
