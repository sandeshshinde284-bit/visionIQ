"""Learning from outcomes on PostgreSQL: the lesson queries plan against the migrated schema
(the outcome columns of workflow.fix_pull_requests, the ratings and the brief documents)."""

import os
import uuid

import pytest

from app.defect.outcomes import PAST_FIXES_SQL, RATED_ADVICE_SQL

psycopg = pytest.importorskip("psycopg")

pytestmark = pytest.mark.skipif(
    os.environ.get("VISIONIQ_DB_INTEGRATION") != "1",
    reason="Set VISIONIQ_DB_INTEGRATION=1 after bootstrapping PostgreSQL",
)


def _connect():
    return psycopg.connect(
        host=os.environ.get("DB_HOST", "127.0.0.1"),
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=os.environ.get("DB_NAME", "visioniq"),
        user=os.environ["DB_API_USER"],
        password=os.environ["DB_API_PASSWORD"],
    )


@pytest.mark.parametrize("files", [["src/payments/retry.py"], []])
def test_the_lesson_queries_run_on_the_schema(files: list[str]) -> None:
    # A project no other test writes: the database is shared with the other integration tests.
    arguments = {"project": f"outcomes-{uuid.uuid4().hex[:8]}", "ticket": "4711", "files": files}
    with _connect() as connection:
        # nosemgrep: sqlalchemy-execute-raw-query
        assert connection.execute(PAST_FIXES_SQL, arguments).fetchall() == []
        # nosemgrep: sqlalchemy-execute-raw-query
        assert connection.execute(RATED_ADVICE_SQL, arguments).fetchall() == []
