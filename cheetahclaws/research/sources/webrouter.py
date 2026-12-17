"""WebRouter: keyless web search with provider fallback.

Opt-in. Runs only when WEBROUTER_ENABLED=1 or config `webrouter_enabled: true`,
and when the optional extra is installed (`pip install 'cheetahclaws[webrouter]'`,
Python 3.11+). Otherwise it skips itself, like the other optional sources.

WebRouter (https://github.com/Nimbleway/webrouter) is an open source library
that tries several keyless search providers in turn (Nimble, then Tavily,
You.com, Exa, Parallel and Keenable), so one provider being down or rate
limited does not empty the `web` domain. The router is built with
`use_environment=False`: it reads no API key from the environment or from
.env files, so keys set for the other sources (TAVILY_API_KEY and so on) are
never sent or billed through it.

Data: the query goes to whichever keyless provider answers, under that
provider's terms for anonymous use. `time_range` is not forwarded, which the
registry allows (best-effort).
"""
from __future__ import annotations

import os
import threading

from ..types import Result
from . import SourceSkipped, SourceSpec, register

_TRUTHY = {"1", "true", "yes", "on"}
# Total time one search may take across the providers WebRouter tries in turn.
_TIMEOUT_S = 20.0

_router = None
_router_lock = threading.Lock()


def _opted_in(config: dict) -> bool:
    flag = config.get("webrouter_enabled")
    if flag is None:
        flag = os.environ.get("WEBROUTER_ENABLED", "")
    return str(flag).strip().lower() in _TRUTHY


def _get_router():
    global _router
    with _router_lock:
        if _router is None:
            from web_router import WebRouter

            _router = WebRouter(use_environment=False)
        return _router


def search(query: str, limit: int = 20, config: dict | None = None,
           time_range=None) -> list[Result]:
    config = config or {}
    if not _opted_in(config):
        raise SourceSkipped("WEBROUTER_ENABLED not set")
    try:
        router = _get_router()
    except ImportError as e:
        raise SourceSkipped("webrouter not installed (pip install 'cheetahclaws[webrouter]')") from e

    response = router.search(query, max_results=min(limit, 20),
                             timeout=_TIMEOUT_S, data_apis=False)

    out: list[Result] = []
    for item in response.results:
        title = (item.title or "").strip()
        link = (item.url or "").strip()
        if not title or not link:
            continue
        snippet = (item.description or item.content or "")[:500]
        out.append(Result(
            source="webrouter",
            title=title,
            url=link,
            snippet=snippet,
            domain="web",
        ))
    return out


register(SourceSpec(
    name="webrouter",
    domains=["web"],
    tier="optional",
    search=search,
    requires_env=["WEBROUTER_ENABLED=1"],
    description="WebRouter keyless web search with provider fallback (optional, WEBROUTER_ENABLED=1)",
))
