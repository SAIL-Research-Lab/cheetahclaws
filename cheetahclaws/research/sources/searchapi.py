"""SearchApi (searchapi.io): Google web results over a JSON API.

Needs SEARCHAPI_API_KEY. Skips itself without a key. SearchApi is a separate
service from SerpApi, Serper and Serply.

One search reads one Google page (up to 10 results). A bounded `time_range`
is sent as `time_period_min` / `time_period_max`.

Google returns some links as `google.com/goto` redirects. They are kept as
returned, with the site name added to the title.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone

from ..http import get
from ..types import Result
from . import SourceSkipped, SourceSpec, register

_ENDPOINT = "https://www.searchapi.io/api/v1/search"
_NO_RESULTS = "Google didn't return any results."
_AGO = re.compile(r"(\d+) (minute|hour|day|week|month|year)s? ago")
_UNIT_DAYS = {"minute": 1 / 1440, "hour": 1 / 24, "day": 1, "week": 7,
              "month": 30, "year": 365}


class SearchApiError(Exception):
    """An HTTP 200 answer that is not a finished search."""


def _text(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def _published(date: str) -> str:
    """'Jan 8, 2024' or '2 days ago' as YYYY-MM-DD, which the ranker reads."""
    ago = _AGO.fullmatch(date)
    try:
        if ago:
            days = int(ago[1]) * _UNIT_DAYS[ago[2]]
            dt = datetime.now(timezone.utc) - timedelta(days=days)
        else:
            dt = datetime.strptime(date, "%b %d, %Y")
    except (ValueError, OverflowError):
        return ""
    return dt.strftime("%Y-%m-%d")


def _rows(data) -> list:
    """The result rows, or [] when Google found nothing. Raises otherwise."""
    data = data if isinstance(data, dict) else {}
    meta = data.get("search_metadata")
    finished = isinstance(meta, dict) and meta.get("status") == "Success"
    error = data.get("error")
    if not finished or (error and error != _NO_RESULTS):
        raise SearchApiError("SearchApi did not complete the search")
    rows = data.get("organic_results")
    if error or rows is None:
        return []
    if not isinstance(rows, list):
        raise SearchApiError("SearchApi returned an unexpected result list")
    return rows


def search(query: str, limit: int = 10, config: dict | None = None,
           time_range=None) -> list[Result]:
    key = _text(
        (config or {}).get("searchapi_api_key")
        or os.environ.get("SEARCHAPI_API_KEY")
    )
    if not key:
        raise SourceSkipped("SEARCHAPI_API_KEY not set")
    # http.client quotes a header value it refuses, key included.
    if not re.fullmatch(r"[!-~]+", key):
        raise SearchApiError("SEARCHAPI_API_KEY has characters a header cannot carry")

    params = {"engine": "google", "q": query}
    if time_range is not None and getattr(time_range, "is_bounded", False):
        if time_range.since:
            params["time_period_min"] = time_range.since.strftime("%m/%d/%Y")
        if time_range.until:
            params["time_period_max"] = time_range.until.strftime("%m/%d/%Y")
    # A search usually takes 2-5 s, and the aggregator gives up at 24 s.
    rows = _rows(get(_ENDPOINT, params=params, timeout=20.0, retries=1,
                     headers={"Authorization": f"Bearer {key}"}))

    out: list[Result] = []
    for item in rows:
        item = item if isinstance(item, dict) else {}
        title = _text(item.get("title"))
        url = _text(item.get("link"))
        if not title or not url.startswith(("http://", "https://")):
            continue
        site = _text(item.get("domain")).removeprefix("www.")
        if site and url.startswith("https://www.google.com/goto?"):
            title = f"{title} ({site})"
        out.append(Result(
            source="searchapi",
            title=title,
            url=url,
            snippet=_text(item.get("snippet"))[:500],
            published=_published(_text(item.get("date"))),
            domain="web",
            engagement_label=site or "web",
        ))
    if rows and not out:
        raise SearchApiError("SearchApi returned no usable result")
    return out[:limit]


register(SourceSpec(
    name="searchapi",
    domains=["web"],
    tier="optional",
    search=search,
    requires_env=["SEARCHAPI_API_KEY"],
    description="Google web results via SearchApi (optional, SEARCHAPI_API_KEY)",
))
