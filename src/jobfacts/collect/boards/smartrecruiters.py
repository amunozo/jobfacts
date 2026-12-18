"""SmartRecruiters public postings API: a paged list plus one detail request per job."""

from jobfacts.collect.http import get_json
from jobfacts.collect.posting import BoardRead, Posting, parse_time
from jobfacts.text import html_to_text

PAGE_SIZE = 100


class TooManyPostings(Exception):
    """The board lists more postings than the caller's limit; raised before reading past the
    first page, so a check needs one request."""

    def __init__(self, total: int):
        super().__init__(f"{total} postings")
        self.total = total


def parse_list_item(item: dict, board_id: str) -> Posting:
    location = item.get("location") or {}
    place = ", ".join(filter(None, (location.get("city"), (location.get("country") or "").upper())))
    if location.get("remote"):
        place = f"{place} (remote)" if place else "remote"
    return Posting(
        source_job_id=str(item["id"]),
        url=f"https://jobs.smartrecruiters.com/{board_id}/{item['id']}",
        title=item.get("name", ""),
        location_raw=place,
        posted_at=parse_time(item.get("releasedDate")),
    )


def parse_detail_text(detail: dict) -> str:
    sections = (detail.get("jobAd") or {}).get("sections") or {}
    parts = []
    for section in sections.values():
        text = html_to_text(section.get("text"))
        if text:
            title = section.get("title")
            parts.append(f"{title}\n{text}" if title else text)
    return "\n\n".join(parts)


def _base(board_id: str) -> str:
    return f"https://api.smartrecruiters.com/v1/companies/{board_id}/postings"


def list_items(client, board_id: str, extra: dict, max_total: int | None = None) -> list[dict]:
    """Every list page, without the detail requests. With `max_total`, a board whose first page
    reports more postings raises TooManyPostings before the second page."""
    items, offset = [], 0
    # Optional per-employer country: the API filters, on every page.
    country = f"&country={extra['country'].lower()}" if extra.get("country") else ""
    while True:
        data = get_json(client, f"{_base(board_id)}?limit={PAGE_SIZE}&offset={offset}{country}")
        if max_total is not None and offset == 0 and data.get("totalFound", 0) > max_total:
            raise TooManyPostings(data["totalFound"])
        items.extend(data.get("content", []))
        offset += PAGE_SIZE
        if offset >= data.get("totalFound", 0) or not data.get("content"):
            break
    return items


def list_postings(client, board_id: str, extra: dict, max_total: int | None = None):
    """Titles and locations only (no descriptions): what the scout's probe needs."""
    return [
        parse_list_item(item, board_id) for item in list_items(client, board_id, extra, max_total)
    ]


def fetch(client, board_id: str, extra: dict):
    postings = []
    place_filter = extra.get("place_filter")  # private employers: no detail request elsewhere
    items = list_items(client, board_id, extra)
    for item in items:
        posting = parse_list_item(item, board_id)
        if place_filter and not place_filter(posting.location_raw):
            continue
        # A failed detail request raises: the board then counts as failed, nothing closes.
        detail = get_json(client, f"{_base(board_id)}/{item['id']}")
        text = parse_detail_text(detail)
        postings.append(
            Posting(**{**posting.__dict__, "description_text": text}) if text else posting
        )
    if place_filter:  # the guard must see that the board answered, whatever the filter kept
        return BoardRead(postings=postings, listed=len(items))
    return postings
