"""Database reads and writes for the relevance filter and extraction runs."""

import psycopg
from psycopg.types.json import Jsonb

from jobfacts.extract.base import Result
from jobfacts.extract.posting import PostingText
from jobfacts.extract.spec import FIELDS, OFFICE_CANTONS


def load_postings(
    conn: psycopg.Connection,
    ids: list[int] | None = None,
    only_unscored_by: str | None = None,
    relevance_version: str | None = None,
) -> list[PostingText]:
    """Open postings (or the given ids), optionally only those without a relevance row for
    this model (and, if given, this relevance version: older scores count as missing)."""
    sql = "SELECT p.id, p.title, p.location_raw, p.description_text FROM postings p WHERE "
    params: list = []
    if ids:
        sql += "p.id = ANY(%s)"
        params.append(ids)
    else:
        sql += "p.closed_at IS NULL"
    if only_unscored_by:
        sql += (
            " AND NOT EXISTS (SELECT 1 FROM relevance r WHERE r.posting_id = p.id AND r.model = %s)"
        )
        params.append(only_unscored_by)
        if relevance_version:
            sql = sql[:-1] + " AND r.spec_version = %s)"
            params.append(relevance_version)
    rows = conn.execute(sql + " ORDER BY p.id", params).fetchall()
    return [PostingText.build(*row) for row in rows]


def save_relevance(
    conn: psycopg.Connection,
    posting_id: int,
    model: str,
    probability: float,
    threshold: float,
    spec_version: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO relevance (posting_id, model, probability, relevant, spec_version) "
        "VALUES (%s,%s,%s,%s,%s) "
        "ON CONFLICT (posting_id, model) DO UPDATE SET probability = EXCLUDED.probability, "
        "relevant = EXCLUDED.relevant, spec_version = EXCLUDED.spec_version, created_at = now()",
        (posting_id, model, probability, probability >= threshold, spec_version),
    )


def refresh_relevance_flags(conn: psycopg.Connection, model: str, threshold: float) -> int:
    """Set `relevant = probability >= threshold` on the stored scores of this model; returns
    the number of rows whose flag changed. A threshold change then costs no model call."""
    cur = conn.execute(
        "UPDATE relevance SET relevant = (probability >= %s) "
        "WHERE model = %s AND relevant IS DISTINCT FROM (probability >= %s)",
        (threshold, model, threshold),
    )
    return cur.rowcount


def rekey_relevance_version(conn: psycopg.Connection, model: str, old: str, new: str) -> int:
    """Carry stored scores over from one relevance_version hash to another without re-scoring
    (only when the change cannot alter the probabilities). Returns the rows changed."""
    cur = conn.execute(
        "UPDATE relevance SET spec_version = %s WHERE model = %s AND spec_version = %s",
        (new, model, old),
    )
    return cur.rowcount


def relevant_ids(conn: psycopg.Connection, model: str, origin: str = "board") -> list[int]:
    rows = conn.execute(
        "SELECT r.posting_id FROM relevance r JOIN postings p ON p.id = r.posting_id "
        "WHERE r.model = %s AND r.relevant AND p.origin = %s ORDER BY r.posting_id",
        (model, origin),
    )
    return [r[0] for r in rows]


def private_ids(conn: psycopg.Connection, ids: list[int]) -> set[int]:
    """Of these postings, the ones flagged private (kept out of the website, see private.py)."""
    rows = conn.execute("SELECT id FROM postings WHERE id = ANY(%s) AND private", (ids,))
    return {r[0] for r in rows}


def create_run(
    conn: psycopg.Connection,
    extractor: str,
    model: str,
    spec_version: str,
    notes: str = "",
    purpose: str = "experiment",
) -> int:
    row = conn.execute(
        "INSERT INTO extraction_runs (extractor, model, spec_version, notes, purpose) "
        "VALUES (%s,%s,%s,%s,%s) RETURNING id",
        (extractor, model, spec_version, notes, purpose),
    ).fetchone()
    conn.commit()
    return row[0]


def finish_run(conn: psycopg.Connection, run_id: int) -> None:
    conn.execute("UPDATE extraction_runs SET finished_at = now() WHERE id = %s", (run_id,))
    conn.commit()


def pending_search_ids(conn: psycopg.Connection, ids: list[int], spec_version: str) -> list[int]:
    """Of these postings, the open board ones without a successful extraction made in a
    search run, with this spec_version, for their current content_hash (new, changed,
    failed before, or extracted under older rules)."""
    rows = conn.execute(
        "SELECT p.id FROM postings p WHERE p.id = ANY(%s) AND p.closed_at IS NULL "
        "AND p.origin = 'board' AND NOT EXISTS ("
        " SELECT 1 FROM extractions e JOIN extraction_runs r ON r.id = e.run_id"
        " WHERE e.posting_id = p.id AND r.purpose = 'search' AND r.spec_version = %s"
        " AND e.error IS NULL"
        " AND e.content_hash = p.content_hash) ORDER BY p.id",
        (ids, spec_version),
    )
    return [r[0] for r in rows]


def save_extraction(
    conn: psycopg.Connection,
    run_id: int,
    posting_id: int,
    r: Result,
    content_hash: str | None = None,
) -> None:
    columns = ["run_id", "posting_id", "content_hash"]
    values: list = [run_id, posting_id, content_hash]
    if not r.error:
        for name in FIELDS:
            columns += [name, f"{name}_sentences"]
            values += [r.values[name], r.sentences.get(name, [])]
        columns += [
            "office_cantons",
            "office_cantons_sentences",
            "office_places",
            "seniority",
        ]
        values += [
            r.office_cantons,
            r.sentences.get(OFFICE_CANTONS, []),
            r.office_places,
            r.seniority,
        ]
    details = dict(r.details)
    columns += ["details", "tokens_in", "tokens_out", "cost_usd", "latency_ms", "error"]
    values += [Jsonb(details), r.tokens_in, r.tokens_out, r.cost_usd, r.latency_ms, r.error]
    names = ", ".join(columns)
    marks = ", ".join(["%s"] * len(columns))
    conn.execute(
        f"INSERT INTO extractions ({names}) VALUES ({marks}) "
        "ON CONFLICT (run_id, posting_id) DO NOTHING",
        values,
    )
    conn.commit()
