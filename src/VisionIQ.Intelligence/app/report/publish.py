"""RPT-02: write a ticket's report to a bucket when one of its runs is answered.

Not a schedule: the report of a ticket is rewritten each time a brief or a fix of that ticket
completes, so it is as fresh as the last run. It is best effort. A report that cannot be
built or uploaded is logged and never fails the run it follows.

The API records the posted comment and the pull request after Intelligence has answered, so
the report written at that moment cannot show them. ``publish_and_follow`` therefore watches
the ticket's publication records for a short while and writes the report once more when the
API has recorded them. If nothing is recorded in that time, the first report stands.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import psycopg
import structlog
from psycopg.rows import tuple_row

from app.report.data import build, fetch
from app.report.render import render

Upload = Callable[[str, bytes, str], None]
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
TICKET_NOTE = (
    "This page is the report of one ticket, written when its latest run was answered and again "
    "once the comment on the ticket and the pull request were recorded. If the latest run "
    "shows them as not yet recorded, that second writing has not happened yet."
)
# What the API has recorded for a ticket: one row per comment and per pull request record.
RECORDED_SQL = """
SELECT 'comment', p.run_id::text, p.status
FROM workflow.brief_publications p JOIN workflow.analysis_runs r ON r.run_id = p.run_id
WHERE r.project_id = %(project)s AND r.ticket_id = %(ticket)s
UNION ALL
SELECT 'pull_request', p.run_id::text, p.status
FROM workflow.fix_pull_requests p JOIN workflow.analysis_runs r ON r.run_id = p.run_id
WHERE r.project_id = %(project)s AND r.ticket_id = %(ticket)s
"""
Recorded = frozenset[tuple[str, str, str]]


def recorded(connection: psycopg.Connection, project_id: str, ticket_id: str) -> Recorded:
    """The comment and pull request records of a ticket, with their status."""
    with connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute(RECORDED_SQL, {"project": project_id, "ticket": ticket_id})
        return frozenset(tuple(row) for row in cursor.fetchall())


def _in_background(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="report-follow-up", daemon=True).start()


def object_prefix(prefix: str, project_id: str, ticket_id: str) -> str:
    """Where a ticket's report lives in the bucket. Ids become plain path segments."""
    parts = [prefix.strip("/"), _UNSAFE.sub("-", project_id), _UNSAFE.sub("-", ticket_id)]
    return "/".join(part.strip("-.") or "unknown" for part in parts if part != "")


def gcs_upload(bucket: str) -> Upload:
    """An upload to a private bucket that already exists, under the service's own identity."""
    if not bucket or "/" in bucket:
        raise ValueError("REPORT_BUCKET is a bucket name, without gs:// and without a path")
    client = None

    def upload(name: str, content: bytes, content_type: str) -> None:
        nonlocal client
        from google.cloud import storage

        if client is None:
            client = storage.Client()
        blob = client.bucket(bucket).blob(name)
        # The object is replaced on every run: a cached copy would show an old result.
        blob.cache_control = "no-store"
        blob.upload_from_string(content, content_type=content_type)

    return upload


@dataclass(frozen=True)
class ReportPublisher:
    """Builds one ticket's report from stored rows and uploads it as HTML and JSON."""

    connect: Callable[[], psycopg.Connection]
    upload: Upload
    bucket: str
    prefix: str = "reports"
    # How long to wait for the API to record the comment and the pull request. 0: do not wait.
    follow_up_seconds: float = 0
    poll_seconds: float = 3
    sleep: Callable[[float], None] = time.sleep
    spawn: Callable[[Callable[[], None]], None] = _in_background
    _following: set[tuple[str, str]] = field(default_factory=set, compare=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, compare=False, repr=False)

    def publish_and_follow(self, project_id: str, ticket_id: str) -> None:
        """Write the report now, and once more when the API has recorded what it published."""
        key = (project_id, ticket_id)
        before: Recorded | None = None
        with self._lock:
            follow = self.follow_up_seconds > 0 and key not in self._following
            if follow:
                self._following.add(key)
        if follow:
            before = self._recorded(project_id, ticket_id)
        self.publish(project_id, ticket_id)
        if not follow:
            return
        if before is None:
            self._done(key)
            return
        try:
            self.spawn(lambda: self._follow(project_id, ticket_id, before))
        except Exception as error:
            self._done(key)
            structlog.get_logger().warning(
                "report_follow_up_failed", error_type=type(error).__name__
            )

    def _done(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._following.discard(key)

    def _recorded(self, project_id: str, ticket_id: str) -> Recorded | None:
        try:
            with self.connect() as connection:
                return recorded(connection, project_id, ticket_id)
        except Exception as error:
            structlog.get_logger().warning(
                "report_follow_up_failed", error_type=type(error).__name__
            )
            return None

    def _follow(self, project_id: str, ticket_id: str, before: Recorded) -> None:
        """Wait until the records changed and none is still pending, then write once more."""
        log = structlog.get_logger()
        try:
            waited = 0.0
            while waited < self.follow_up_seconds:
                self.sleep(self.poll_seconds)
                waited += self.poll_seconds
                now = self._recorded(project_id, ticket_id)
                if now is None:
                    return
                if now != before and all(status != "pending" for _, _, status in now):
                    self.publish(project_id, ticket_id)
                    return
            log.info("report_follow_up_nothing_recorded", waited_seconds=round(waited))
        finally:
            self._done((project_id, ticket_id))

    def publish(self, project_id: str, ticket_id: str) -> str | None:
        """The object path of the HTML report, or None when it could not be written."""
        log = structlog.get_logger()
        try:
            with self.connect() as connection:
                raw = fetch(connection, ticket=(project_id, ticket_id))
            report = build(
                raw,
                tickets=[ticket_id],
                source={"bucket": self.bucket, "scope": f"ticket {ticket_id}"},
            )
            base = object_prefix(self.prefix, project_id, ticket_id)
            data = json.dumps(report, indent=2, sort_keys=True, default=str).encode("utf-8")
            self.upload(f"{base}/report.json", data, "application/json")
            page = render(report, TICKET_NOTE).encode("utf-8")
            self.upload(f"{base}/report.html", page, "text/html; charset=utf-8")
        except Exception as error:
            # Type only, as everywhere: a database or storage message can carry details.
            log.warning("report_publish_failed", error_type=type(error).__name__)
            return None
        log.info(
            "report_published",
            object=f"{base}/report.html",
            brief_runs=report["scorecard"]["brief_runs"]["value"],
            fix_runs=report["scorecard"]["fix_runs"]["value"],
        )
        return f"{base}/report.html"
