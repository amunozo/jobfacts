"""Which postings the scout should judge: new, passing the hard filters, not judged before."""

from dataclasses import dataclass, replace

from jobfacts import search
from jobfacts.extract.posting import PostingText
from jobfacts.scout.profile import Profile

# Jobs read from the search before the already-judged ones are dropped. Without this margin a
# run would stop at the newest `max_postings` jobs, all judged yesterday, and never reach the rest.
SCAN_LIMIT = 500


@dataclass
class Candidate:
    hit: search.Hit
    content_hash: str
    text: PostingText


def gather(conn, profile: Profile, verdict_key: str, limit: int | None = None) -> list[Candidate]:
    """The newest jobs that pass the profile's filters and have no verdict for `verdict_key`.

    A job counts as judged when its posting has a verdict for the current text, or when a
    duplicate of it (the same job at another location) has a verdict for any text: the owner
    has seen that job already.
    """
    hits, _ = search.search(conn, replace(profile.filters, limit=SCAN_LIMIT))
    if not hits:
        return []
    all_ids = [i for h in hits for i in (h.id, *(d["id"] for d in h.duplicates))]
    current = dict(
        conn.execute("SELECT id, content_hash FROM postings WHERE id = ANY(%s)", (all_ids,))
    )
    judged = {
        (posting_id, content_hash)
        for posting_id, content_hash in conn.execute(
            "SELECT posting_id, content_hash FROM scout_items "
            "WHERE verdict_key = %s AND posting_id = ANY(%s)",
            (verdict_key, all_ids),
        )
    }
    judged_ids = {posting_id for posting_id, _ in judged}
    fresh = [
        h
        for h in hits
        if (h.id, current[h.id]) not in judged
        and not any(d["id"] in judged_ids for d in h.duplicates)
    ]
    kept = fresh[: limit or profile.max_postings]
    if not kept:
        return []
    rows = {
        r[0]: r[1:]
        for r in conn.execute(
            "SELECT id, content_hash, title, location_raw, description_text FROM postings "
            "WHERE id = ANY(%s)",
            ([h.id for h in kept],),
        )
    }
    return [
        Candidate(
            h,
            rows[h.id][0],
            PostingText.build(h.id, rows[h.id][1], rows[h.id][2] or "", rows[h.id][3] or ""),
        )
        for h in kept
    ]
