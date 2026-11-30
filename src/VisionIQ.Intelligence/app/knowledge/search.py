"""LRN-08: keyword and vector search over the index, pre-filtered by the caller's access scopes.

These are candidate retrievers: LRN-09 merges them with graph results and re-checks access live
(master design 7.1: scope applies at retrieval and again at hydration/citation time). Query text is
redacted before it is embedded, because people paste logs and the query goes to the model provider.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import psycopg

from app.knowledge.embeddings import Embedder
from app.knowledge.historical import ELIGIBLE_CHUNK_SQL, HistoricalCodeScope, code_parameters, validate_cutoff
from app.knowledge.indexer import _vector
from app.knowledge.redaction import redact

MAX_ANY_WORDS = 64
DEFAULT_QUERY_MAX_CHARS = 4000


def query_max_chars() -> int:
    """Characters of a query sent to the embedding model: EMBEDDING_QUERY_MAX_CHARS when it is a
    positive number, else 4000. The model refuses inputs over 2048 tokens, so a long ticket used
    as the query would otherwise fail the whole vector lane; its start (title first) is kept."""
    try:
        size = int(os.environ.get("EMBEDDING_QUERY_MAX_CHARS", ""))
    except ValueError:
        return DEFAULT_QUERY_MAX_CHARS
    return size if size > 0 else DEFAULT_QUERY_MAX_CHARS


@dataclass(frozen=True)
class Hit:
    chunk_key: str
    item_key: str
    kind: str
    section: str
    content: str
    provider_revision_id: str
    source_url: str | None
    score: float


_COLUMNS = (
    "c.chunk_key, c.item_key, c.kind, c.section, c.content, c.provider_revision_id, c.source_url"
)


# LRN-15: only the published snapshot is searched (never entries still waiting to be checked).
_IN_SNAPSHOT = (
    "JOIN knowledge.snapshot_entries AS se ON se.entry_key = c.entry_key AND se.snapshot_id = %s"
)


def _served(conn: psycopg.Connection, snapshot: str | None) -> str | None:
    if snapshot is not None:
        return snapshot
    row = conn.execute("SELECT snapshot_id FROM knowledge.snapshot_pointer").fetchone()
    return row[0] if row else None


def keyword(
    conn: psycopg.Connection,
    query: str,
    scopes: Sequence[str],
    limit: int = 20,
    match: str = "all",
    snapshot: str | None = None,
    history_cutoff: datetime | None = None,
    historical_code: HistoricalCodeScope | None = None,
) -> list[Hit]:
    """PostgreSQL full-text search, best matches first.

    ``match="all"`` uses web-search syntax (every word must match). ``match="any"`` matches any of
    the words and ranks chunks containing more of them higher: needed for long defect descriptions,
    where no past ticket contains every word.
    """
    snapshot = _served(conn, snapshot)
    if snapshot is None or not scopes or not query.strip():
        return []
    if match == "any":
        # Each word goes through plainto_tsquery (never parsed as operators); capped so a pasted
        # log cannot build an unbounded query.
        words = sorted(set(re.findall(r"[A-Za-z0-9_]{2,}", query)))[:MAX_ANY_WORDS]
        if not words:
            return []
        if history_cutoff is not None:
            # Bind each term as data, not tsquery syntax; apply eligibility before LIMIT.
            any_word = " || ".join(
                f"plainto_tsquery('english', %(word_{n})s)" for n in range(len(words))
            )
            rows = conn.execute(
                f"SELECT {_COLUMNS}, ts_rank_cd(c.tsv, t.q) AS score "
                "FROM knowledge.index_chunks AS c "
                "JOIN knowledge.snapshot_entries AS se "
                "ON se.entry_key = c.entry_key AND se.snapshot_id = %(snapshot)s, "
                f"(SELECT {any_word} AS q) AS t "
                "WHERE c.tsv @@ t.q AND c.acl_principals ?| %(scopes)s "
                f"AND ({ELIGIBLE_CHUNK_SQL}) "
                "ORDER BY score DESC, c.chunk_key LIMIT %(limit)s",
                {
                    "snapshot": snapshot,
                    "scopes": list(scopes),
                    "limit": limit,
                    "history_cutoff": validate_cutoff(history_cutoff),
                    **code_parameters(historical_code),
                    **{f"word_{n}": word for n, word in enumerate(words)},
                },
            ).fetchall()
            return [Hit(*row[:7], float(row[7])) for row in rows]
        any_word = " || ".join(["plainto_tsquery('english', %s)"] * len(words))
        rows = conn.execute(
            f"SELECT {_COLUMNS}, ts_rank_cd(c.tsv, t.q) AS score "
            f"FROM knowledge.index_chunks AS c {_IN_SNAPSHOT}, (SELECT {any_word} AS q) AS t "
            "WHERE c.tsv @@ t.q AND c.acl_principals ?| %s "
            "ORDER BY score DESC, c.chunk_key LIMIT %s",
            [snapshot, *words, list(scopes), limit],
        ).fetchall()
        return [Hit(*row[:7], float(row[7])) for row in rows]
    eligibility = f"AND ({ELIGIBLE_CHUNK_SQL}) " if history_cutoff is not None else ""
    parameters = {"q": query, "scopes": list(scopes), "limit": limit, "snapshot": snapshot}
    if history_cutoff is not None:
        parameters["history_cutoff"] = validate_cutoff(history_cutoff)
        parameters.update(code_parameters(historical_code))
    rows = conn.execute(
        f"SELECT {_COLUMNS}, ts_rank_cd(c.tsv, q) AS score "
        "FROM knowledge.index_chunks AS c "
        "JOIN knowledge.snapshot_entries AS se "
        "  ON se.entry_key = c.entry_key AND se.snapshot_id = %(snapshot)s, "
        "websearch_to_tsquery('english', %(q)s) AS q "
        "WHERE c.tsv @@ q AND c.acl_principals ?| %(scopes)s "
        f"{eligibility}"
        "ORDER BY score DESC, c.chunk_key LIMIT %(limit)s",
        parameters,
    ).fetchall()
    return [Hit(*row[:7], float(row[7])) for row in rows]


def vector(
    conn: psycopg.Connection,
    embedder: Embedder,
    query: str,
    scopes: Sequence[str],
    limit: int = 20,
    snapshot: str | None = None,
    history_cutoff: datetime | None = None,
    historical_code: HistoricalCodeScope | None = None,
) -> list[Hit]:
    """Nearest chunks by cosine similarity, only from the embedder's own model (never mixed)."""
    snapshot = _served(conn, snapshot)
    if snapshot is None or not scopes or not query.strip():
        return []
    eligibility = f"AND ({ELIGIBLE_CHUNK_SQL}) " if history_cutoff is not None else ""
    historical_parameters = (
        {"history_cutoff": validate_cutoff(history_cutoff), **code_parameters(historical_code)}
        if history_cutoff is not None else {}
    )
    embedding = _vector(embedder.embed_query(redact(query).text[: query_max_chars()]))
    with conn.transaction():
        # Filtering by access scopes happens after the approximate index scan, so widen the scan;
        # on pgvector >= 0.8 also keep scanning until enough rows pass the filter.
        conn.execute(
            "SELECT set_config('hnsw.ef_search', %s, true)",
            (str(max(40, min(1000, limit * 10))),),
        )
        try:
            with conn.transaction():
                conn.execute("SET LOCAL hnsw.iterative_scan = 'relaxed_order'")
        except psycopg.errors.Error:
            pass  # older pgvector: the wider ef_search above is the fallback
        rows = conn.execute(
            f"SELECT {_COLUMNS}, 1 - (e.embedding <=> %(v)s::vector) AS score "
            "FROM knowledge.chunk_embeddings AS e "
            "JOIN knowledge.index_chunks AS c USING (chunk_key) "
            "JOIN knowledge.snapshot_entries AS se "
            "  ON se.entry_key = c.entry_key AND se.snapshot_id = %(snapshot)s "
            "WHERE e.model_id = %(model)s AND c.acl_principals ?| %(scopes)s "
            f"{eligibility}"
            "ORDER BY e.embedding <=> %(v)s::vector, c.chunk_key LIMIT %(limit)s",
            {
                "v": embedding,
                "model": embedder.model_id,
                "scopes": list(scopes),
                "limit": limit,
                "snapshot": snapshot,
                **historical_parameters,
            },
        ).fetchall()
    return [Hit(*row[:7], float(row[7])) for row in rows]
