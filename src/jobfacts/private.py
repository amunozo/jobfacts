"""Private places: postings outside the public scope, kept out of every public page.

A TOML file named by JOBFACTS_PRIVATE_CONFIG lists `places` (matched against the location
field of a posting) and, optionally, extra employers (`[[employer]]`, same fields as
config/employers.toml). Postings found through it get `postings.private = true`; every search
leaves them out unless `Filters.include_private` is set (docs/search.md).

Without the variable nothing here does anything. With it set, a missing or invalid file is an
error for the step that needs it, raised before that step changes anything.
"""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from jobfacts.collect.posting import BoardRead
from jobfacts.extract.posting import is_extraction_eligible
from jobfacts.locations import normalize

ENV_VAR = "JOBFACTS_PRIVATE_CONFIG"
MAX_PLACES = 500
_TOP_KEYS = {"places", "employer"}
_WORDS = re.compile(r"\w+")


class PrivateConfigError(ValueError):
    """The private file is missing, unreadable or not valid. The message never holds its text."""


def _pattern(place: str) -> re.Pattern:
    """Whole words, in order, any non-word characters between them; case and accents ignored
    (text is passed through `normalize` first)."""
    words = _WORDS.findall(normalize(place))
    return re.compile(r"(?<!\w)" + r"\W+".join(re.escape(w) for w in words) + r"(?!\w)")


@dataclass(frozen=True)
class PrivateConfig:
    places: tuple[str, ...] = ()
    employers: tuple[dict, ...] = ()
    _patterns: tuple = field(default=(), repr=False, compare=False)

    def matches(self, text: str | None) -> bool:
        """Does the text name one of the places as whole words?"""
        norm = normalize(text or "")
        return any(p.search(norm) for p in self._patterns)


def parse(text: str) -> PrivateConfig:
    import tomllib

    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        # The parser's message can quote the file; keep its text out of every message.
        raise PrivateConfigError("the private config is not valid TOML") from error
    for key in data:
        if key not in _TOP_KEYS:
            raise PrivateConfigError(f"unknown key {key}")
    places = data.get("places", [])
    if not isinstance(places, list) or not all(isinstance(p, str) for p in places):
        raise PrivateConfigError("places must be a list of strings")
    places = [p.strip() for p in places]
    if any(not _WORDS.search(p) for p in places):
        raise PrivateConfigError("places must not hold an empty name")
    if len(places) > MAX_PLACES:
        raise PrivateConfigError(f"places must hold at most {MAX_PLACES} names")
    employers = data.get("employer", [])
    if not isinstance(employers, list) or not all(isinstance(e, dict) for e in employers):
        raise PrivateConfigError("employer must be a list of tables ([[employer]])")
    for entry in employers:
        for key in ("name", "ats", "board_id"):
            if not isinstance(entry.get(key), str) or not entry[key].strip():
                raise PrivateConfigError(f"each employer needs a text value for {key}")
        if "private" in entry:
            raise PrivateConfigError("employer.private is set by the program, not the file")
    if employers and not places:
        raise PrivateConfigError("employers need at least one place: they keep only those")
    return PrivateConfig(
        tuple(places), tuple(employers), tuple(_pattern(p) for p in dict.fromkeys(places))
    )


def load(path) -> PrivateConfig:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise PrivateConfigError(
            f"{ENV_VAR} is set but the file cannot be read ({type(error).__name__})"
        ) from error
    return parse(text)


def path_from_env(env: Mapping[str, str] | None = None) -> Path | None:
    """The file named by JOBFACTS_PRIVATE_CONFIG; without `env`, a local `.env` file is read
    first, like the scout profile's variable (a variable that is already set wins)."""
    if env is None:
        load_dotenv()
        env = os.environ
    value = (env.get(ENV_VAR) or "").strip()
    return Path(value) if value else None


def from_env(env: Mapping[str, str] | None = None) -> PrivateConfig | None:
    """None when the feature is off (variable unset); else the parsed file or an error."""
    path = path_from_env(env)
    return None if path is None else load(path)


def filter_read(read: BoardRead, config: PrivateConfig) -> BoardRead:
    """Keep only the postings of a private employer that name one of the places.

    A posting that was read but does not match is not stored, and it is taken out of
    `seen_ids` and put in `close_ids`, so a stored copy that moved away closes. Postings the
    collector did not read (incremental boards) are untouched."""
    kept = [p for p in read.postings if config.matches(p.location_raw)]
    rejected = {p.source_job_id for p in read.postings} - {p.source_job_id for p in kept}
    return replace(
        read,
        postings=kept,
        seen_ids=set(read.seen_ids) - rejected,
        close_ids=set(read.close_ids) | rejected,
    )


def is_private_employer(extra: Mapping | None) -> bool:
    return (extra or {}).get("private") is True


@dataclass
class Refresh:
    set_private: int = 0
    set_public: int = 0


def refresh_flags(conn: psycopg.Connection, config: PrivateConfig) -> Refresh:
    """Recompute `postings.private` for the open board postings, and for every posting (closed
    too) of a private employer: a closed posting still shows in the scout's old verdicts.

    Becomes true: the employer is private, or the location names a place and the posting is
    not publicly eligible (`is_extraction_eligible`). Fails closed: a true flag turns false only
    when the posting is publicly eligible and its employer is not private; nothing else ever
    clears it (not a removed place, not a changed location)."""
    rows = conn.execute(
        "SELECT p.id, p.title, p.location_raw, p.private, "
        "COALESCE(emp.extra @> '{\"private\": true}'::jsonb, false) "
        "FROM postings p JOIN employers emp ON emp.id = p.employer_id "
        "WHERE p.origin = 'board' AND (p.closed_at IS NULL "
        "OR emp.extra @> '{\"private\": true}'::jsonb)"
    ).fetchall()
    to_true, to_false = [], []
    for post_id, title, place, flag, employer_private in rows:
        eligible = is_extraction_eligible(title, place)
        if employer_private or (not eligible and config.matches(place)):
            if not flag:
                to_true.append(post_id)
        elif flag and eligible:
            to_false.append(post_id)
    for ids, value in ((to_true, True), (to_false, False)):
        for start in range(0, len(ids), 5000):
            conn.execute(
                "UPDATE postings SET private = %s WHERE id = ANY(%s)",
                (value, ids[start : start + 5000]),
            )
    conn.commit()
    return Refresh(len(to_true), len(to_false))


def refresh_from_env(conn: psycopg.Connection) -> Refresh | None:
    """`refresh_flags` with the file named by the environment; None (and no change) when the
    feature is off. An invalid file raises before anything is read or written."""
    config = from_env()
    return None if config is None else refresh_flags(conn, config)
