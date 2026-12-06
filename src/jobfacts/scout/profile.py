"""The scout's private profile: a TOML file with a free-text summary, hard filters and limits.

The file is never stored in the database or printed; error messages name keys, never values.
"""

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from jobfacts import search

ENV_VAR = "JOBFACTS_SCOUT_PROFILE"
MAX_SUMMARY_CHARS = 8000
DEFAULT_NEW_DAYS = 7
DEFAULT_MAX_POSTINGS = 20
DEFAULT_MAX_TOKENS = 300_000

_TOP_KEYS = {"summary", "filters", "run", "explore"}
_LISTS = ("cantons", "work_modes", "seniority")
_BOOLS = ("remote", "remote_unclear", "show_unclear_language", "no_fixed_term")
_STRINGS = ("german_max", "french_max")
_RUN_KEYS = {"new_days", "max_postings", "max_tokens"}
_EXPLORE_KEYS = {
    "max_steps",
    "max_tokens",
    "max_searches",
    "max_probes",
    "max_new_boards",
    "every_days",
    "max_minutes",
}


class ProfileError(ValueError):
    """The profile file is missing, unreadable or not valid. The message never holds its text."""


@dataclass(frozen=True)
class ExploreLimits:
    """Limits of one exploration (step 4); the code enforces each of them."""

    max_steps: int = 25
    max_tokens: int = 200_000
    max_searches: int = 15
    max_probes: int = 40
    max_new_boards: int = 5
    every_days: int = 7
    max_minutes: int = 20  # wall-clock time of one exploration


@dataclass(frozen=True)
class Profile:
    summary: str
    filters: search.Filters
    new_days: int
    max_postings: int
    max_tokens: int
    explore: ExploreLimits = ExploreLimits()


def _table(data: Mapping, key: str) -> dict:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ProfileError(f"[{key}] must be a table")
    return value


def _integer(
    run: dict, key: str, default: int, low: int, high: int | None, table: str = "run"
) -> int:
    value = run.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProfileError(f"{table}.{key} must be a whole number")
    if value < low or (high is not None and value > high):
        bound = f"between {low} and {high}" if high is not None else f"at least {low}"
        raise ProfileError(f"{table}.{key} must be {bound}")
    return value


def _explore(table: dict) -> ExploreLimits:
    for key in table:
        if key not in _EXPLORE_KEYS:
            raise ProfileError(f"unknown key explore.{key}")
    d = ExploreLimits()

    def number(key: str, default: int, low: int, high: int | None) -> int:
        return _integer(table, key, default, low, high, "explore")

    return ExploreLimits(
        max_steps=number("max_steps", d.max_steps, 1, 60),
        max_tokens=number("max_tokens", d.max_tokens, 1000, None),
        max_searches=number("max_searches", d.max_searches, 0, 50),
        max_probes=number("max_probes", d.max_probes, 1, 100),
        max_new_boards=number("max_new_boards", d.max_new_boards, 0, 20),
        every_days=number("every_days", d.every_days, 1, 90),
        max_minutes=number("max_minutes", d.max_minutes, 1, 120),
    )


def _filters(table: dict) -> dict:
    out: dict = {}
    for key, value in table.items():
        if key in _LISTS:
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ProfileError(f"filters.{key} must be a list of strings")
        elif key in _BOOLS:
            if not isinstance(value, bool):
                raise ProfileError(f"filters.{key} must be true or false")
        elif key in _STRINGS:
            if not isinstance(value, str):
                raise ProfileError(f"filters.{key} must be a string")
        else:
            raise ProfileError(f"unknown key filters.{key}")
        out[key] = value
    if "cantons" in out:
        out["cantons"] = search.canton_codes(out["cantons"])
    return out


def parse(text: str) -> Profile:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        # The parser's message can quote a key; keep the file's text out of every message.
        raise ProfileError("the profile is not valid TOML") from error
    for key in data:
        if key not in _TOP_KEYS:
            raise ProfileError(f"unknown key {key}")
    summary = data.get("summary")
    if not isinstance(summary, str):
        raise ProfileError("summary is required and must be a string")
    summary = summary.strip()
    if not summary:
        raise ProfileError("summary must not be empty")
    if len(summary) > MAX_SUMMARY_CHARS:
        raise ProfileError(f"summary must be at most {MAX_SUMMARY_CHARS} characters")
    run = _table(data, "run")
    for key in run:
        if key not in _RUN_KEYS:
            raise ProfileError(f"unknown key run.{key}")
    new_days = _integer(run, "new_days", DEFAULT_NEW_DAYS, 1, 365)
    max_postings = _integer(run, "max_postings", DEFAULT_MAX_POSTINGS, 1, 100)
    max_tokens = _integer(run, "max_tokens", DEFAULT_MAX_TOKENS, 1000, None)
    filters = search.Filters(
        mode="words",
        sort="newest",
        new_days=new_days,
        limit=max_postings,
        **_filters(_table(data, "filters")),
    )
    try:
        filters.validate()
    except search.SearchError as error:
        raise ProfileError(f"filters: {error}") from error
    explore = _explore(_table(data, "explore"))
    return Profile(summary, filters, new_days, max_postings, max_tokens, explore)


def load(path) -> Profile:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ProfileError(
            f"cannot read the profile file {path} ({type(error).__name__})"
        ) from error
    return parse(text)


def path_from_env(env: Mapping[str, str] | None = None) -> Path | None:
    """The profile file named by JOBFACTS_SCOUT_PROFILE. Without `env`, the real environment
    is used, after reading a local `.env` file like the API keys are (a variable that is
    already set wins over the file)."""
    if env is None:
        load_dotenv()
        env = os.environ
    value = (env.get(ENV_VAR) or "").strip()
    return Path(value) if value else None
