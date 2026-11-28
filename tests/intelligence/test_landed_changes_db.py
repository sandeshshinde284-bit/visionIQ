"""Past fixes on PostgreSQL: only landed changes count, each fix once."""

import hashlib
import os

import pytest

psycopg = pytest.importorskip("psycopg")

from corpus_support import Corpus, conninfo  # noqa: E402

from app.brief.history import FIXES_SQL  # noqa: E402
from app.defect.sources import HISTORICAL_FIXES_SQL  # noqa: E402

pytestmark = pytest.mark.skipif(
    os.environ.get("VISIONIQ_DB_INTEGRATION") != "1",
    reason="Set VISIONIQ_DB_INTEGRATION=1 after bootstrapping PostgreSQL",
)
FILES = ["/src/Railcards/RailcardList.vue", "/src/Railcards/SelectRailcard.vue"]
MERGE_SHA = "b" * 40


def _bug(corpus: Corpus, number: int) -> str:
    return corpus.add(
        "work_item_current",
        {"id": number, "workItemType": "Bug", "title": f"Continue stays disabled {number}"},
    )


def _past_fixes(corpus: Corpus) -> list[tuple[str, str, str]]:
    names = sorted(path.lstrip("/").lower() for path in FILES)
    with psycopg.connect(conninfo("INTELLIGENCE")) as conn:
        rows = conn.execute(
            HISTORICAL_FIXES_SQL, {"scopes": [corpus.scope], "files": names, "self": "x" * 64}
        ).fetchall()
    return sorted((ticket, kind, fix_id) for ticket, kind, fix_id, _, _, _ in rows)


def _risk_fixes(corpus: Corpus) -> list[tuple[str, str, str]]:
    names = sorted(path.rsplit("/", 1)[-1].lower() for path in FILES)
    with psycopg.connect(conninfo("INTELLIGENCE")) as conn:
        rows = conn.execute(
            FIXES_SQL,
            {"scopes": [corpus.scope], "files": names, "self": "x" * 64, "window": 365},
        ).fetchall()
    return sorted((ticket, kind, fix_id) for ticket, _, kind, fix_id, _, _ in rows)


def _link(corpus: Corpus, ticket: str, pr: str | None, sha: str | None, how: str) -> None:
    with psycopg.connect(conninfo("API")) as conn:
        conn.execute(
            "INSERT INTO evidence.ticket_fix_links (association_key, source_instance, "
            "project_id, ticket_id, repository_id, pull_request_id, commit_sha, "
            "source_classification, revert_commit_shas) VALUES (%s, %s, 'Payments', %s, "
            "'repo-1', %s, %s, %s, '[]')",
            (
                hashlib.sha256(f"{corpus.org}|{ticket}|{pr}|{sha}".encode()).hexdigest(),
                corpus.org,
                ticket,
                pr,
                sha,
                how,
            ),
        )


def test_abandoned_and_in_review_pull_requests_are_not_past_fixes() -> None:
    corpus = Corpus()
    for number in (101, 102, 103):
        _bug(corpus, number)
    corpus.fix("101", "201", FILES)
    corpus.fix("102", "202", FILES, status="abandoned")
    corpus.fix("103", "203", FILES, status="active")

    assert _past_fixes(corpus) == [("101", "pull_request", "201")]
    assert _risk_fixes(corpus) == [("101", "pull_request", "201")]

    corpus.pull_request("202", "completed")  # reactivated and completed: counts from now on
    assert _past_fixes(corpus) == [("101", "pull_request", "201"), ("102", "pull_request", "202")]


def test_a_pull_request_counts_once_with_its_commits_and_merge_commit() -> None:
    corpus = Corpus()
    _bug(corpus, 301)
    corpus.fix("301", "401", FILES)
    # The pull request's own claims carry each of its commits, the merge commit among them; the
    # merge commit also reached the commit history with its own change set and an inferred link.
    _link(corpus, "301", "401", "c" * 40, "explicit")
    _link(corpus, "301", "401", MERGE_SHA, "explicit")
    _link(corpus, "301", None, MERGE_SHA, "inferred")
    with psycopg.connect(conninfo("API")) as conn:
        conn.execute(
            "INSERT INTO evidence.fix_change_sets (source_instance, project_id, repository_id, "
            "fix_kind, fix_id, paths, provenance_item_key, observed_at) "
            "VALUES (%s, 'Payments', 'repo-1', 'commit', %s, %s, %s, now())",
            (corpus.org, MERGE_SHA, FILES, corpus.key("commit", MERGE_SHA)),
        )

    assert _past_fixes(corpus) == [("301", "pull_request", "401")]
    assert _risk_fixes(corpus) == [("301", "pull_request", "401")]


def test_a_commit_of_an_abandoned_pull_request_is_not_a_past_fix() -> None:
    corpus = Corpus()
    _bug(corpus, 501)
    corpus.fix("501", "601", FILES, status="abandoned")
    sha = "d" * 40
    _link(corpus, "501", "601", sha, "explicit")
    _link(corpus, "501", None, sha, "inferred")
    with psycopg.connect(conninfo("API")) as conn:
        conn.execute(
            "INSERT INTO evidence.fix_change_sets (source_instance, project_id, repository_id, "
            "fix_kind, fix_id, paths, provenance_item_key, observed_at) "
            "VALUES (%s, 'Payments', 'repo-1', 'commit', %s, %s, %s, now())",
            (corpus.org, sha, FILES, corpus.key("commit", sha)),
        )

    assert _past_fixes(corpus) == []
    assert _risk_fixes(corpus) == []


def test_a_fix_reverted_on_any_of_its_links_is_not_a_past_fix() -> None:
    corpus = Corpus()
    _bug(corpus, 701)
    corpus.fix("701", "801", FILES)
    with psycopg.connect(conninfo("API")) as conn:
        conn.execute(
            "INSERT INTO evidence.ticket_fix_links (association_key, source_instance, "
            "project_id, ticket_id, repository_id, pull_request_id, commit_sha, "
            "source_classification, revert_commit_shas) VALUES (%s, %s, 'Payments', '701', "
            "'repo-1', '801', %s, 'explicit', %s)",
            (
                hashlib.sha256(f"{corpus.org}|701|revert".encode()).hexdigest(),
                corpus.org,
                "e" * 40,
                '["' + "f" * 40 + '"]',
            ),
        )

    assert _past_fixes(corpus) == []


def test_the_index_check_finds_nothing_left_after_indexing() -> None:
    from app.knowledge import snapshots
    from app.knowledge.embeddings import HashingEmbedder
    from app.knowledge.index_check import check

    corpus = Corpus()
    sha = "a1" * 20
    corpus.add("commit", {"id": sha, "commitId": sha, "comment": "[VisionIQ draft] #9 Fix"})
    corpus.add("pull_request", {"id": 9, "title": "t", "description": "d", "status": "abandoned"})
    snapshots.refresh(conninfo("INTELLIGENCE"), corpus.read, HashingEmbedder())

    assert check(conninfo("INTELLIGENCE")) == {
        "draft_commits": 0,
        "abandoned_pull_requests": 0,
        "older_chunker_entries": 0,
    }
