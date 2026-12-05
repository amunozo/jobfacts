"""Web search for the scout's explorer, through the Brave Search API.

The key is never printed or put in an error message: errors name an exception class or a status.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass

import httpx

KEY_VAR = "BRAVE_API_KEY"
URL = "https://api.search.brave.com/res/v1/web/search"
MAX_RESULTS = 8
TITLE_CHARS = 200
DESCRIPTION_CHARS = 300
TIMEOUT = 15.0


class SearchError(Exception):
    """The search failed. The message names an exception class or a status code only."""


@dataclass
class SearchResult:
    title: str
    url: str
    description: str


class BraveSearch:
    def __init__(self, key: str, client: httpx.Client | None = None):
        self._key = key
        self._client = client

    def search(self, query: str) -> list[SearchResult]:
        params = {"q": query, "count": MAX_RESULTS, "text_decorations": "false"}
        headers = {"X-Subscription-Token": self._key, "Accept": "application/json"}
        client = self._client or httpx.Client()
        try:
            try:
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
