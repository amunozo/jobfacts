"""Plain SQL for the scout's tables."""

import psycopg.rows
from psycopg.types.json import Jsonb

from jobfacts import search


def _clean(value):
    """Make strings at any depth storable: drop NUL characters, which PostgreSQL text and jsonb
    cannot hold, and replace half characters (lone surrogates, which JSON can carry and UTF-8
    cannot) with "?". Model replies and board contents can hold either; they must not abort a
    write."""
    if isinstance(value, str):
        return value.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, Jsonb):
        return Jsonb(_clean(value.obj))
    if isinstance(value, list | tuple):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {_clean(k): _clean(v) for k, v in value.items()}
    return value


def _write(conn, sql: str, params: tuple):
    """Every INSERT and UPDATE of this module goes through here, so no write can forget the
    cleaning."""
    return conn.execute(sql, tuple(_clean(p) for p in params))


def start_run(conn, provider: str, model: str) -> int:
    run_id = _write(
        conn,
        "INSERT INTO scout_runs (provider, model) VALUES (%s, %s) RETURNING id",
        (provider, model),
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
    _write(
        conn,
        "UPDATE scout_runs SET finished_at = now(), status = %s, candidates = %s, triaged = %s, "
        "errors = %s, input_tokens = %s, output_tokens = %s, note = %s WHERE id = %s",
        (status, candidates, triaged, errors, input_tokens, output_tokens, note, run_id),
    )
    conn.commit()


def save_item(conn, run_id: int, candidate, key: str, verdict) -> None:
    """Store one verdict (the caller commits). A verdict for the same text and key is kept."""
    _write(
        conn,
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
    cur = _write(
        conn,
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


ITEM_COLUMNS = (
    "SELECT i.id, i.fit, i.summary, i.quotes, i.decision, i.created_at, i.posting_id, "
    "p.title, p.url, emp.name AS employer, p.location_raw, "
    f"({search.POSTED})::date AS posted, "
    "(p.closed_at IS NOT NULL) AS closed, (p.content_hash <> i.content_hash) AS stale "
    "FROM scout_items i JOIN postings p ON p.id = i.posting_id "
    "JOIN employers emp ON emp.id = p.employer_id "
)
# A scout_boards row `b` whose board is a private employer's (private.py).
IS_PRIVATE_BOARD = (
    "EXISTS (SELECT 1 FROM employers e WHERE e.ats = b.ats "
    "AND lower(e.board_id) = lower(b.board_id) AND e.extra @> '{\"private\": true}')"
)
# Verdicts on private postings (private.py) are never listed, whatever their age.
NOT_PRIVATE = "NOT p.private"


def list_items(conn, limit: int = 200) -> list[dict]:
    """The newest items first, with what the page shows about each posting."""
    sql = ITEM_COLUMNS + f"WHERE {NOT_PRIVATE} ORDER BY i.created_at DESC, i.id DESC LIMIT %s"
    with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        cur.execute(sql, (limit,))
        return cur.fetchall()


def list_items_to_show(conn, limit: int = 200) -> list[dict]:
    """Every item still to decide, plus the newest `limit` of the others (answered, or not a
    fit), newest first. Undecided items are never capped, so none falls off the page unseen.
    "To decide" is the page's group: no answer yet and a fit other than "no"."""
    sql = ITEM_COLUMNS + (
        f"WHERE {NOT_PRIVATE} AND ((i.decision IS NULL AND i.fit <> 'no') OR i.id IN ("
        "  SELECT i2.id FROM scout_items i2 JOIN postings p2 ON p2.id = i2.posting_id "
        "  WHERE (i2.decision IS NOT NULL OR i2.fit = 'no') AND NOT p2.private "
        "  ORDER BY i2.created_at DESC, i2.id DESC LIMIT %s)) "
        "ORDER BY i.created_at DESC, i.id DESC"
    )
    with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        cur.execute(sql, (limit,))
        return cur.fetchall()


# ---------- explorer (step 4) ----------


def start_exploration(conn, provider: str, model: str) -> int:
    run_id = _write(
        conn,
        "INSERT INTO scout_explorations (provider, model) VALUES (%s, %s) RETURNING id",
        (provider, model),
    ).fetchone()[0]
    conn.commit()
    return run_id


def finish_exploration(
    conn,
    run_id: int,
    *,
    status: str,
    steps: int,
    searches: int,
    probes: int,
    added: int,
    input_tokens: int,
    output_tokens: int,
    note: str | None,
    report: str | None,
) -> None:
    _write(
        conn,
        "UPDATE scout_explorations SET finished_at = now(), status = %s, steps = %s, "
        "searches = %s, probes = %s, added = %s, input_tokens = %s, output_tokens = %s, "
        "note = %s, report = %s WHERE id = %s",
        (
            status,
            steps,
            searches,
            probes,
            added,
            input_tokens,
            output_tokens,
            note,
            report,
            run_id,
        ),
    )
    conn.commit()


def last_exploration(conn) -> dict | None:
    with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        cur.execute("SELECT * FROM scout_explorations ORDER BY started_at DESC, id DESC LIMIT 1")
        return cur.fetchone()


def last_ok_exploration_at(conn):
    """When the newest successful exploration started, or None."""
    row = conn.execute(
        "SELECT max(started_at) FROM scout_explorations WHERE status = 'ok'"
    ).fetchone()
    return row[0] if row else None


def add_board(
    conn,
    exploration_id: int,
    *,
    name: str,
    ats: str,
    board_id: str,
    extra: dict,
    reason: str,
    postings_seen: int,
    swiss_seen: int,
    sample_titles: list[str],
) -> None:
    """Insert one board the scout found, and commit at once."""
    _write(
        conn,
        "INSERT INTO scout_boards (exploration_id, name, ats, board_id, extra, reason, "
        "postings_seen, swiss_seen, sample_titles) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            exploration_id,
            name,
            ats,
            board_id,
            Jsonb(extra),
            reason,
            postings_seen,
            swiss_seen,
            sample_titles,
        ),
    )
    conn.commit()


def list_boards(conn) -> list[dict]:
    """Every board the scout found, newest first, whatever its status, except a board that is
    (compared without case) a private employer's."""
    with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        cur.execute(
            f"SELECT * FROM scout_boards b WHERE NOT {IS_PRIVATE_BOARD} "
            "ORDER BY added_at DESC, id DESC"
        )
        return cur.fetchall()


def board_state(conn, ats: str, board_id: str) -> str | None:
    """The status ('added' or 'removed') of a scout board, compared without case; else None."""
    row = conn.execute(
        "SELECT status FROM scout_boards WHERE ats = %s AND lower(board_id) = lower(%s)",
        (ats, board_id),
    ).fetchone()
    return row[0] if row else None


def set_board_status(conn, board_id: int, status: str) -> bool:
    """'removed' or 'added' (the owner's remove / restore). False if there is no such board."""
    if status not in ("added", "removed"):
        raise ValueError(f"unknown board status {status!r}")
    cur = _write(
        conn,
        "UPDATE scout_boards SET status = %s, "
        "removed_at = CASE WHEN %s = 'removed' THEN now() ELSE NULL END WHERE id = %s",
        (status, status, board_id),
    )
    conn.commit()
    return cur.rowcount > 0


def active_board_count(conn) -> int:
    return conn.execute("SELECT count(*) FROM scout_boards WHERE status = 'added'").fetchone()[0]
