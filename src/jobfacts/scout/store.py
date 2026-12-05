"""Plain SQL for the scout's tables."""

import psycopg.rows

from jobfacts import search


def start_run(conn, provider: str, model: str) -> int:
    run_id = conn.execute(
        "INSERT INTO scout_runs (provider, model) VALUES (%s, %s) RETURNING id", (provider, model)
    ).fetchone()[0]
    conn.commit()
    return run_id


def finish_run(
    conn,
    run_id: int,
    *,
    status: str,
    candidates: int,
    triaged: int,
    errors: int,
    input_tokens: int,
    output_tokens: int,
    note: str | None,
) -> None:
    conn.execute(
        "UPDATE scout_runs SET finished_at = now(), status = %s, candidates = %s, triaged = %s, "
        "errors = %s, input_tokens = %s, output_tokens = %s, note = %s WHERE id = %s",
        (status, candidates, triaged, errors, input_tokens, output_tokens, note, run_id),
    )
    conn.commit()


def save_item(conn, run_id: int, candidate, key: str, verdict) -> None:
    """Store one verdict (the caller commits). A verdict for the same text and key is kept."""
    conn.execute(
        "INSERT INTO scout_items (run_id, posting_id, content_hash, verdict_key, fit, summary, "
        "quotes, input_tokens, output_tokens) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (posting_id, content_hash, verdict_key) DO NOTHING",
        (
            run_id,
            candidate.hit.id,
            candidate.content_hash,
            key,
            verdict.fit,
            verdict.summary,
            verdict.quotes,
            verdict.input_tokens,
            verdict.output_tokens,
        ),
    )


def set_decision(conn, item_id: int, decision: str | None) -> bool:
    """The owner's answer ('yes', 'no', or None to undo). False if there is no such item."""
    cur = conn.execute(
        "UPDATE scout_items SET decision = %s, "
        "decided_at = CASE WHEN %s::text IS NULL THEN NULL ELSE now() END WHERE id = %s",
        (decision, decision, item_id),
    )
    conn.commit()
    return cur.rowcount > 0


def last_run(conn) -> dict | None:
    with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        cur.execute("SELECT * FROM scout_runs ORDER BY started_at DESC, id DESC LIMIT 1")
        return cur.fetchone()


def list_items(conn, limit: int = 200) -> list[dict]:
    """The newest items first, with what the page shows about each posting."""
    sql = (
        "SELECT i.id, i.fit, i.summary, i.quotes, i.decision, i.created_at, i.posting_id, "
        "p.title, p.url, emp.name AS employer, p.location_raw, "
        f"({search.POSTED})::date AS posted, "
        "(p.closed_at IS NOT NULL) AS closed, (p.content_hash <> i.content_hash) AS stale "
        "FROM scout_items i JOIN postings p ON p.id = i.posting_id "
        "JOIN employers emp ON emp.id = p.employer_id "
        "ORDER BY i.created_at DESC, i.id DESC LIMIT %s"
    )
    with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        cur.execute(sql, (limit,))
        return cur.fetchall()
