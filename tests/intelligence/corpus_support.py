"""Shared demo-history builder for LEARN database tests (evidence written as ingestion would)."""

import hashlib
import json
import os
import uuid

import psycopg
from psycopg.conninfo import make_conninfo


def conninfo(prefix: str) -> str:
    return make_conninfo(
        "",
        host=os.environ.get("DB_HOST", "127.0.0.1"),
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=os.environ.get("DB_NAME", "visioniq"),
        user=os.environ[f"DB_{prefix}_USER"],
        password=os.environ[f"DB_{prefix}_PASSWORD"],
    )


# All fixture organisations in one disposable PostgreSQL database share the same
# simulated raw evidence store, just as independent organisations in production
# use the same GCS reader. A per-Corpus archive incorrectly made previously
# inserted evidence unreadable during later full-index passes.
_ARCHIVES_BY_DATABASE: dict[str, dict[str, bytes]] = {}


class Corpus:
    """Isolated source identity and ACL, with a DB-scoped fake raw archive."""

    def __init__(self) -> None:
        self.org = f"https://dev.azure.com/t{uuid.uuid4().hex[:10]}"
        self.scope = f"ado-project:{self.org}/Payments"
        dbname = os.environ.get("DB_NAME", "visioniq")
        self.archive = _ARCHIVES_BY_DATABASE.setdefault(dbname, {})

    def key(self, kind: str, native: str) -> str:
        return hashlib.sha256(f"{self.org}|{kind}|{native}".encode()).hexdigest()

    def add(self, kind, record, *, scope=None, revision="1", deleted=False, verified=True):
        native = str(record.get("id"))
        item = self.key(kind, native)
        body = json.dumps(record).encode()
        uri = f"mem://{item}/{revision}"
        self.archive[uri] = body
        meta = {"kind": kind, "workItemType": record.get("workItemType")}
        if "status" in record:
            meta["status"] = record["status"]
        with psycopg.connect(conninfo("API")) as conn:
            conn.execute(
                "INSERT INTO evidence.source_items (item_key, provider, source_instance, "
                "project_id, kind, external_id, latest_revision_id, latest_source_updated_at, "
                "first_observed_at, last_observed_at, deleted_at, deletion_reason) VALUES "
                "(%s, 'azure_devops', %s, 'Payments', %s, %s, %s, now(), now(), now(), %s, %s) "
                "ON CONFLICT (item_key) DO UPDATE SET "
                "latest_revision_id = EXCLUDED.latest_revision_id, "
                "deleted_at = EXCLUDED.deleted_at, deletion_reason = EXCLUDED.deletion_reason",
                (
                    item,
                    self.org,
                    kind,
                    native,
                    revision,
                    "2026-01-01T00:00:00Z" if deleted else None,
                    "deleted_in_source" if deleted else None,
                ),
            )
            conn.execute(
                "INSERT INTO evidence.source_revisions (item_key, provider_revision_id, "
                "source_updated_at, observed_at, content_sha256, source_url, "
                "retrieved_under_principal, redacted_payload, redaction_version, "
                "normalizer_version, raw_snapshot_uri, archive_status, acl_verified, "
                "acl_principals) VALUES (%s, %s, now(), now(), %s, %s, 't', %s, 'v', 'v', %s, "
                "'ARCHIVED', %s, %s)",
                (
                    item,
                    revision,
                    hashlib.sha256(body).hexdigest(),
                    f"{self.org}/Payments/_workitems/edit/{native}",
                    json.dumps(meta),
                    uri,
                    verified,
                    json.dumps([scope or self.scope]),
                ),
            )
        return item

    def pull_request(self, pr: str, status: str = "completed") -> str:
        """The pull request's evidence item, with the status Azure DevOps reported. Left
        unverified so the search index never reads it: only its status matters to these tests."""
        item = self.key("pull_request", pr)
        with psycopg.connect(conninfo("API")) as conn:
            conn.execute(
                "INSERT INTO evidence.source_items (item_key, provider, source_instance, "
                "project_id, repository_id, kind, external_id, latest_revision_id, "
                "latest_source_updated_at, first_observed_at, last_observed_at) VALUES "
                "(%s, 'azure_devops', %s, 'Payments', 'repo-1', 'pull_request', %s, '1', now(), "
                "now(), now()) ON CONFLICT (item_key) DO NOTHING",
                (item, self.org, pr),
            )
            conn.execute(
                "INSERT INTO evidence.source_revisions (item_key, provider_revision_id, "
                "source_updated_at, observed_at, content_sha256, source_url, "
                "retrieved_under_principal, redacted_payload, redaction_version, "
                "normalizer_version, raw_snapshot_uri, archive_status) VALUES (%s, '1', now(), "
                "now(), repeat('0', 64), 'https://x', 't', %s, 'v', 'v', 'gs://t/x', 'ARCHIVED') "
                "ON CONFLICT (item_key, provider_revision_id) DO UPDATE SET "
                "redacted_payload = EXCLUDED.redacted_payload",
                (item, json.dumps({"kind": "pull_request", "status": status})),
            )
        return item

    def fix(
        self,
        ticket: str,
        pr: str,
        paths: list[str],
        reverted: bool = False,
        status: str = "completed",
    ) -> None:
        """An explicit ticket -> PR fix link and the files that PR changed."""
        provenance = self.pull_request(pr, status)
        with psycopg.connect(conninfo("API")) as conn:
            conn.execute(
                "INSERT INTO evidence.ticket_fix_links (association_key, source_instance, "
                "project_id, ticket_id, repository_id, pull_request_id, source_classification, "
                "revert_commit_shas) VALUES (%s, %s, 'Payments', %s, 'repo-1', %s, 'explicit', %s)",
                (
                    hashlib.sha256(f"{self.org}|{ticket}|{pr}".encode()).hexdigest(),
                    self.org,
                    ticket,
                    pr,
                    json.dumps(["deadbeef"] if reverted else []),
                ),
            )
            conn.execute(
                "INSERT INTO evidence.fix_change_sets (source_instance, project_id, repository_id, "
                "fix_kind, fix_id, paths, provenance_item_key, observed_at) "
                "VALUES (%s, 'Payments', 'repo-1', 'pull_request', %s, %s, %s, now())",
                (self.org, pr, paths, provenance),
            )

    def read(self, uri: str) -> bytes:
        """Test-only GCS stand-in: the reader can access all fixtures in this DB."""
        return self.archive[uri]
