"""Web search for the scout's explorer, through the Brave Search API.

The key is never printed or put in an error message: errors name an exception class or a status.
"""

import os
import time
from collections.abc import Mapping
from dataclasses import dataclass

import httpx

KEY_VAR = "BRAVE_API_KEY"
URL = "https://api.search.brave.com/res/v1/web/search"
MAX_RESULTS = 20  # Brave's maximum per request
TITLE_CHARS = 200
DESCRIPTION_CHARS = 300
TIMEOUT = 15.0
# Brave's plan allows one request per second: at least this many seconds between the starts of
# two requests, and the wait before the one retry after HTTP 429.
MIN_INTERVAL = 1.1


class SearchError(Exception):
    """The search failed. The message names an exception class or a status code only."""


@dataclass
class SearchResult:
    title: str
    url: str
    description: str


class BraveSearch:
    """`clock` and `sleep` are injectable so tests never really wait."""

    def __init__(
        self,
        key: str,
        client: httpx.Client | None = None,
        clock=time.monotonic,
        sleep=time.sleep,
    ):
        self._key = key
        self._client = client
        self._clock, self._sleep = clock, sleep
        self._last_start: float | None = None

    def _pace(self) -> None:
        """Wait until MIN_INTERVAL has passed since the start of the previous request."""
        if self._last_start is not None:
            delay = self._last_start + MIN_INTERVAL - self._clock()
            if delay > 0:
                self._sleep(delay)
        self._last_start = self._clock()

    def search(self, query: str) -> list[SearchResult]:
        params = {"q": query, "count": MAX_RESULTS, "text_decorations": "false"}
        headers = {"X-Subscription-Token": self._key, "Accept": "application/json"}
        client = self._client or httpx.Client()
        try:
            try:
                self._pace()
                response = client.get(URL, params=params, headers=headers, timeout=TIMEOUT)
                if response.status_code == 429:  # too fast: wait, then try once more
                    self._sleep(MIN_INTERVAL)
                    self._pace()
                    response = client.get(URL, params=params, headers=headers, timeout=TIMEOUT)
                response.raise_for_status()
                data = response.json()
            finally:
                if self._client is None:
                    client.close()
        except httpx.HTTPStatusError as error:
            raise SearchError(f"HTTP {error.response.status_code}") from None
        except Exception as error:  # transport or JSON problem: the class name is enough
            raise SearchError(type(error).__name__) from None
        return parse(data)


def parse(data) -> list[SearchResult]:
    web = data.get("web") if isinstance(data, dict) else None
    items = web.get("results") if isinstance(web, dict) else None
    out: list[SearchResult] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        title, description = item.get("title"), item.get("description")
        out.append(
            SearchResult(
                title=title[:TITLE_CHARS] if isinstance(title, str) else "",
                url=url,
                description=description[:DESCRIPTION_CHARS] if isinstance(description, str) else "",
            )
        )
        if len(out) == MAX_RESULTS:
            break
    return out


def from_env(env: Mapping[str, str] = os.environ) -> BraveSearch | None:
    """None when the key is not set: the explorer then works from the model's knowledge only."""
    key = (env.get(KEY_VAR) or "").strip()
    return BraveSearch(key) if key else None
