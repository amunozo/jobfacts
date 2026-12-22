"""One collection run: read every active board, store what was read."""

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import httpx
import psycopg

from jobfacts import private as private_places
from jobfacts.collect import store
from jobfacts.collect.boards import BOARDS, workday
from jobfacts.collect.http import make_client
from jobfacts.collect.posting import BoardRead

MAX_WORKERS = 6


@dataclass
class RunSummary:
    run_id: int = 0
    boards_ok: int = 0
    boards_failed: int = 0
    counts: store.Counts = field(default_factory=store.Counts)
    failures: list[tuple[str, str]] = field(default_factory=list)
    notes: list[tuple[str, str]] = field(default_factory=list)
    seconds: float = 0.0


def collect(
    conn: psycopg.Connection, only: str | None = None, fetchers=None, employers_file=None
) -> RunSummary:
    """`fetchers` maps ats name to a fetch function; tests pass fakes, nothing else does.

    With JOBFACTS_PRIVATE_CONFIG set, the private employers are collected too and keep only
    the postings whose location names one of the private places. An unreadable or invalid file
    raises here, before anything is changed."""
    fetchers = fetchers or BOARDS
    started = time.monotonic()
    private_config = private_places.from_env()
    closed_removed = store.load_employers(
        conn, employers_file or store.EMPLOYERS_FILE, private_config
    )
    sql = "SELECT id, name, ats, board_id, extra FROM employers WHERE active"
    employers = conn.execute(sql).fetchall()
    employers = [
        e for e in employers if e[2] in fetchers and (only is None or only in (e[1], e[2]))
    ]
    # A private employer is read only with the file loaded (it is inactive without it anyway).
    employers = [
        e
        for e in employers
        if private_config is not None or not private_places.is_private_employer(e[4])
    ]
    summary = RunSummary(run_id=store.start_run(conn))
    summary.counts.closed += closed_removed  # postings of employers removed from the file
    # Employers that merge several Workday sites key postings by requisition without the
    # `-N` site suffix; stored ids from before the merge are rewritten (rows keep their id).
    for e in employers:
        if e[2] == "workday" and (e[4] or {}).get("extra_sites"):
            store.rekey_source_ids(conn, e[0], workday.requisition_key)
    # Incremental fetchers (Workday) get what is already stored, so they read only the new.
    known = {
        e[0]: store.known_versions(conn, e[0])
        for e in employers
        if getattr(fetchers[e[2]], "incremental", False)
    }

    # Fetchers that verify postings missing from a capped list get the stored URLs too.
    urls = {
        e[0]: store.known_urls(conn, e[0])
        for e in employers
        if getattr(fetchers[e[2]], "checks_gone", False)
    }

    def read(employer):
        employer_id, _, ats, board_id, extra = employer
        extra = extra or {}
        if private_places.is_private_employer(extra):
            # Not stored: a runtime option for fetchers that can skip pages before reading them.
            extra = {**extra, "place_filter": private_config.matches}
        try:
            with make_client() as client:
                if employer_id in urls:
                    result = fetchers[ats](
                        client,
                        board_id,
                        extra,
                        known[employer_id],
                        known_urls=urls[employer_id],
                    )
                elif employer_id in known:
                    result = fetchers[ats](client, board_id, extra, known[employer_id])
                else:
                    result = fetchers[ats](client, board_id, extra)
                if not isinstance(result, BoardRead):
                    result = BoardRead(postings=result)
                return employer, result, None, result.rate_limited
        except httpx.HTTPStatusError as error:
            return (
                employer,
                None,
                f"{type(error).__name__}: {error}",
                error.response.status_code == 429,
            )
        except Exception as error:  # noqa: BLE001 - any failure means "board not read"
            return employer, None, f"{type(error).__name__}: {error}", False

    def record(employer, result, error):
        employer_id, name = employer[0], employer[1]
        is_private = private_places.is_private_employer(employer[4])
        if error is None and not result.postings and not result.seen_ids and not result.listed:
            open_now = store.open_count(conn, employer_id)
            if open_now:
                # An empty answer from a board that had open postings is more
                # likely a glitch than every role closing at once.
                error = f"empty response while {open_now} postings were open; nothing closed"
        if error is None:
            # After the empty-answer check: a board that answered but has no posting in the
            # places is a normal result and closes what is stored; a silent board is not.
            if is_private:
                result = private_places.filter_read(result, private_config)
            c = store.record_success(
                conn,
                summary.run_id,
                employer_id,
                result.postings,
                result.seen_ids,
                result.close_missing,
                result.close_ids,
                private=is_private,
            )
            if result.notes:
                summary.notes.append((name, result.notes))
            summary.boards_ok += 1
            summary.counts.new += c.new
            summary.counts.updated += c.updated
            summary.counts.closed += c.closed
        else:
            store.record_failure(conn, summary.run_id, employer_id, error)
            summary.boards_failed += 1
            summary.failures.append((name, error))

    parallel = [e for e in employers if not getattr(fetchers[e[2]], "serial", False)]
    serial = [e for e in employers if getattr(fetchers[e[2]], "serial", False)]

    # Parallel boards share the pool; serial boards (Workday) run one by one after so they
    # keep one shared pace and stop at the first HTTP 429. All database writes stay here.
    if parallel:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            for employer, result, error, _ in pool.map(read, parallel):
                record(employer, result, error)

    stopped_ats: set[str] = set()
    for employer in serial:
        ats = employer[2]
        if ats in stopped_ats:
            record(
                employer,
                None,
                f"skipped: {ats} rate-limited (HTTP 429) earlier in this run",
            )
            continue
        employer, result, error, rate_limited = read(employer)
        record(employer, result, error)
        if rate_limited:
            stopped_ats.add(ats)
    store.finish_run(conn, summary.run_id, summary.boards_ok, summary.boards_failed, summary.counts)
    summary.seconds = time.monotonic() - started
    return summary
