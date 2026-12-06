"""Read a candidate board with the existing collectors, safely.

Board ids come from a model and go into URLs, so they are validated before any request. The
probe's client follows no redirect (the hosts stay the fixed job-board hosts) and sends at most
MAX_PROBE_REQUESTS requests, whatever the board answers.
"""

import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

from jobfacts.collect.boards import BOARDS, smartrecruiters, teamtailor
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
# A dot is allowed inside a path id (an Ashby board can be "acme.ai"), never two in a row and
# never first or last, so an id can never be the path segment "." or "..". An id may end in
# "-" or "_" as before (real boards do).
_PATH_ID = re.compile(r"^(?!.*\.\.)[A-Za-z0-9]([A-Za-z0-9_.-]{0,61}[A-Za-z0-9_-])?$")

MAX_BOARD_POSTINGS = 2000
# A backstop on top of the per-system bounds. A legitimate probe of a 2,000-posting board needs
# at most 20 requests (20 SmartRecruiters list pages of 100, or 20 Teamtailor feed pages); the
# other systems answer in one. 5 more leave room for a few retries, which count as requests.
MAX_PROBE_REQUESTS = 25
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


# Job-board addresses: host -> ats, for the systems with the board id first in the path.
_PATH_HOSTS = {
    "boards.greenhouse.io": "greenhouse",
    "job-boards.greenhouse.io": "greenhouse",
    "jobs.lever.co": "lever",
    "jobs.ashbyhq.com": "ashby",
    "jobs.smartrecruiters.com": "smartrecruiters",
    "careers.smartrecruiters.com": "smartrecruiters",
    "apply.workable.com": "workable",
}
# Parent domain -> ats, for the systems with the board id as the subdomain.
_HOST_DOMAINS = {
    "recruitee.com": "recruitee",
    "jobs.personio.de": "personio",
    "jobs.personio.com": "personio",
    "teamtailor.com": "teamtailor",
}
# Addresses of the job-board companies themselves, not of an employer's board.
_RESERVED_HOST_IDS = {"www", "app", "api", "career", "careers", "support", "blog", "help"}
_RESERVED_PATH_IDS = {"api", "oneclick-ui"}


def board_from_url(url: str) -> tuple[str, str] | None:
    """(ats, board id) when `url` is an address on a supported job-board system, else None.
    Never raises: the URL comes from a search result."""
    try:
        return _board_from_url(url)
    except Exception:  # noqa: BLE001 - a URL that cannot be read is not a board address
        return None


def _board_from_url(url: str) -> tuple[str, str] | None:
    if not isinstance(url, str):
        return None
    parts = urlsplit(url.strip())
    if parts.scheme.lower() not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower()
    if host in _PATH_HOSTS:
        ats = _PATH_HOSTS[host]
        segments = parts.path.split("/")
        first = unquote(segments[1]) if len(segments) > 1 else ""
        if ats == "greenhouse" and first == "embed":
            if len(segments) < 3 or segments[2] not in ("job_board", "job_app"):
                return None
            first = (parse_qs(parts.query).get("for") or [""])[0]
        if ats == "workable" and first == "j":
            return None  # a short job link without the account
    else:
        label, _, domain = host.partition(".")
        ats = _HOST_DOMAINS.get(domain)
        if ats is None or label in _RESERVED_HOST_IDS:
            return None
        first = label
    if first.lower() in (_RESERVED_HOST_IDS if ats in HOST_ATS else _RESERVED_PATH_IDS):
        return None
    if not first or ats not in PROBE_ATS or not valid_board_id(ats, first):
        return None
    return ats, first


@dataclass
class Probe:
    ats: str
    board_id: str
    ok: bool
    postings: int = 0
    swiss: int = 0
    sample: list[str] = field(default_factory=list)
    error: str | None = None
    too_large: str | None = None  # why the board cannot be added, for the model


class RequestLimit(Exception):
    """The probe would send more than MAX_PROBE_REQUESTS requests."""


class Redirected(Exception):
    def __init__(self, status: int):
        super().__init__(f"HTTP {status}")
        self.status = status


def probe_client(transport=None) -> httpx.Client:
    """The probe's client: no redirects, and the request over the cap is never sent (an httpx
    request hook runs before each send, retries included). `transport` is for tests."""
    sent = 0

    def count(request):
        nonlocal sent
        sent += 1
        if sent > MAX_PROBE_REQUESTS:
            raise RequestLimit

    def no_redirect(response):
        # Whatever the reader does with the answer, a redirect is never followed.
        if response.is_redirect:
            raise Redirected(response.status_code)

    return make_client(
        follow_redirects=False,
        transport=transport,
        event_hooks={"request": [count], "response": [no_redirect]},
    )


def _smartrecruiters_list(client, board_id: str, extra: dict):
    # The list pages only: the collector's fetch adds one detail request per posting.
    return smartrecruiters.list_postings(client, board_id, extra, MAX_BOARD_POSTINGS)


def readers() -> dict:
    """The collector's readers, with a list-only read for SmartRecruiters."""
    return {**BOARDS, "smartrecruiters": _smartrecruiters_list}


def probe(ats: str, board_id: str, fetchers=None, client_factory=None) -> Probe:
    """Read the board once and count its postings. Never raises."""
    fetchers = readers() if fetchers is None else fetchers
    if ats not in PROBE_ATS or ats not in fetchers:
        return Probe(ats, board_id, False, error=f"unknown ats {ats!r}")
    if not valid_board_id(ats, board_id):
        return Probe(ats, board_id, False, error="invalid board id for this ats")
    try:
        with (client_factory or probe_client)() as client:
            result = fetchers[ats](client, board_id, board_extra(ats))
    except smartrecruiters.TooManyPostings as error:
        why = f"the board reports {error.total} postings; the limit is {MAX_BOARD_POSTINGS}"
        return Probe(ats, board_id, True, error.total, too_large=why)
    except RequestLimit:
        error = f"board not read: more than {MAX_PROBE_REQUESTS} requests needed"
        return Probe(ats, board_id, False, error=error)
    except Redirected as error:
        return Probe(ats, board_id, False, error=f"redirected (HTTP {error.status}); not followed")
    except httpx.HTTPStatusError as error:
        return Probe(ats, board_id, False, error=f"HTTP {error.response.status_code}")
    except Exception as error:  # noqa: BLE001 - any failure means "board not read"
        return Probe(ats, board_id, False, error=type(error).__name__)
    postings = result.postings if isinstance(result, BoardRead) else list(result)
    too_large = None
    if ats == "teamtailor" and len(postings) >= teamtailor.MAX_PAGES * teamtailor.PAGE_SIZE:
        # The feed has no total and the reader stops after MAX_PAGES full pages: the board
        # may have more postings than were read.
        too_large = f"the reader stopped at {len(postings)} postings; the board may have more"
    elif len(postings) > MAX_BOARD_POSTINGS:
        too_large = f"the board has {len(postings)} postings; the limit is {MAX_BOARD_POSTINGS}"
    # With the country filter every posting returned is Swiss, however its location is written.
    filtered = bool(board_extra(ats))
    flags = [
        filtered or mentions_switzerland(p.location_raw, location_field=True) for p in postings
    ]
    order = sorted(range(len(postings)), key=lambda i: not flags[i])  # stable: Swiss first
    sample = [f"{postings[i].title} | {postings[i].location_raw}"[:SAMPLE_CHARS] for i in order]
    return Probe(
        ats, board_id, True, len(postings), sum(flags), sample[:MAX_SAMPLE], too_large=too_large
    )
