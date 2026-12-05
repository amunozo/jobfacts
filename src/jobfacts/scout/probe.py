"""Read a candidate board with the existing collectors, safely.

Board ids come from a model and go into URLs, so they are validated before any request.
"""

import re
from dataclasses import dataclass, field

import httpx

from jobfacts.collect.boards import BOARDS
from jobfacts.collect.http import make_client
from jobfacts.collect.posting import BoardRead
from jobfacts.collect.store import COUNTRY_FILTER_ATS
from jobfacts.locations import mentions_switzerland

# Workday is left out on purpose: it is opt-in per employer after a terms check, and it is
# bot-protected, so a model must not point the collector at one.
PROBE_ATS = tuple(name for name in BOARDS if name != "workday")

# Where the board id goes in the URL: in the host name (subdomain) or in the path.
HOST_ATS = ("recruitee", "personio", "teamtailor")
_HOST_ID = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_PATH_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,62}$")

MAX_BOARD_POSTINGS = 2000
MAX_SAMPLE = 8
SAMPLE_CHARS = 160


def board_extra(ats: str) -> dict:
    """The options a board found by the scout is read with, in the probe and by the collector:
    where the job system can filter by country, only the Swiss postings. Besides keeping the
    data small, this bounds the probe: SmartRecruiters needs one request per posting, and a
    large employer has thousands of them worldwide."""
    return {"country": "CH"} if ats in COUNTRY_FILTER_ATS else {}


def valid_board_id(ats: str, board_id: str) -> bool:
    if ats not in PROBE_ATS or not isinstance(board_id, str):
        return False
    pattern = _HOST_ID if ats in HOST_ATS else _PATH_ID
    return pattern.fullmatch(board_id) is not None


@dataclass
class Probe:
    ats: str
    board_id: str
    ok: bool
    postings: int = 0
    swiss: int = 0
    sample: list[str] = field(default_factory=list)
    error: str | None = None


def probe(ats: str, board_id: str, fetchers=None, client_factory=None) -> Probe:
    """Read the board once and count its postings. Never raises."""
    fetchers = BOARDS if fetchers is None else fetchers
    if ats not in PROBE_ATS or ats not in fetchers:
        return Probe(ats, board_id, False, error=f"unknown ats {ats!r}")
    if not valid_board_id(ats, board_id):
        return Probe(ats, board_id, False, error="invalid board id for this ats")
    try:
        with (client_factory or make_client)() as client:
            result = fetchers[ats](client, board_id, board_extra(ats))
    except httpx.HTTPStatusError as error:
        return Probe(ats, board_id, False, error=f"HTTP {error.response.status_code}")
    except Exception as error:  # noqa: BLE001 - any failure means "board not read"
        return Probe(ats, board_id, False, error=type(error).__name__)
    postings = result.postings if isinstance(result, BoardRead) else list(result)
    # With the country filter every posting returned is Swiss, however its location is written.
    filtered = bool(board_extra(ats))
    flags = [
        filtered or mentions_switzerland(p.location_raw, location_field=True) for p in postings
    ]
    order = sorted(range(len(postings)), key=lambda i: not flags[i])  # stable: Swiss first
    sample = [f"{postings[i].title} | {postings[i].location_raw}"[:SAMPLE_CHARS] for i in order]
    return Probe(ats, board_id, True, len(postings), sum(flags), sample[:MAX_SAMPLE])
