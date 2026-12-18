"""The one-line title a source chip shows on hover.

GitHub and GitLab answer through one title-sized CLI read that stays outside the
full-read capacity pool, and every other provider, a registered one included,
through its full read, one hover at a time so a hover never takes the panel's
second pool slot. Titles are held in this process's memory only: a bounded TTL
cache, never written to disk and never logged.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any
from urllib.parse import quote

from kiro_crew.dashboard.source_providers import cache, hosts, links, runner, sanitize
from kiro_crew.dashboard.source_providers.contract import SourceCapacityError, SourceRef
from kiro_crew.loop_lock import LoopBoundLock

#: The client keeps a title for the page's life, so this bounds how long a
#: renamed change keeps its old title on a newly loaded page.
_TITLE_TTL_SECS = 10 * 60
#: An empty answer (no title) is a miss the provider may fix
#: soon, such as a sign-in, so it is remembered only long enough to absorb
#: repeated hovers.
_EMPTY_TITLE_TTL_SECS = 60
#: Entries, not bytes: each title is cut to `_MAX_TITLE_LENGTH` characters.
_TITLE_CACHE_MAX = 512
#: A hover bubble shows one line; a longer title is cut rather than refused.
_MAX_TITLE_LENGTH = 300
#: Distinct title reads waiting or running at once. A hover of a new URL past it
#: is refused at once (the client shows the URL), so reads for chips the owner has
#: left cannot queue up and hold later hovers and panels behind them.
_MAX_PENDING_TITLE_READS = 8

_TITLE_CACHE: dict[str, tuple[float, str]] = {}
_INFLIGHT: dict[str, asyncio.Task[str]] = {}
#: Each full read reserves half the shared capacity pool, so hovers take one
#: slot at most and a panel the user opened always finds the other.
_FULL_READ_LOCK = LoopBoundLock()

_WHITESPACE_RE = re.compile(r"\s+")


def _one_line(value: Any) -> str:
    """*value* as one redacted, bounded line, or ``""`` when it is not a string."""
    if not isinstance(value, str):
        return ""
    text = _WHITESPACE_RE.sub(" ", sanitize._redact_provider_data(value)).strip()
    return text[:_MAX_TITLE_LENGTH]


def _ttl(title: str) -> float:
    return _TITLE_TTL_SECS if title else _EMPTY_TITLE_TTL_SECS


async def _read_light(ref: SourceRef) -> Any:
    """One title-sized read for a GitHub or GitLab ref."""
    if ref.provider == "github":
        verb = "pr" if ref.kind == "change" else "issue"
        data = await runner._run_json("gh", verb, "view", ref.url, "--json", "title", host=ref.host)
    else:
        kind = "merge_requests" if ref.kind == "change" else "issues"
        project = quote(ref.project, safe="")
        data = await runner._run_json(
            "glab", "api", f"projects/{project}/{kind}/{ref.number}", host=ref.host
        )
    return data.get("title") if isinstance(data, dict) else ""


async def _read_title(ref: SourceRef) -> Any:
    if ref.provider in {"github", "gitlab"}:
        return await _read_light(ref)
    async with _FULL_READ_LOCK:
        if ref.kind == "change":
            payload = await cache.fetch_pull_request(ref.url)
        else:
            payload = await cache.fetch_issue(ref.url)
    return payload.get("title")


def _store(url: str, title: str) -> None:
    now = time.monotonic()
    for key in [k for k, (at, kept) in _TITLE_CACHE.items() if now - at >= _ttl(kept)]:
        del _TITLE_CACHE[key]
    _TITLE_CACHE[url] = (now, title)
    while len(_TITLE_CACHE) > _TITLE_CACHE_MAX:
        del _TITLE_CACHE[min(_TITLE_CACHE, key=lambda key: _TITLE_CACHE[key][0])]


async def _read_and_store(ref: SourceRef) -> str:
    title = _one_line(await _read_title(ref))
    _store(ref.url, title)
    return title


async def fetch_title(raw_url: str) -> str:
    """The title of the change or issue *raw_url* names, ``""`` when it has none.

    Raises ``ValueError`` for a URL no provider accepts and
    ``SourceProviderError`` for a failed read. A failure is not cached.
    """
    # Refresh the self-managed GitLab allowlist off the event loop before any
    # URL validation reads the cached snapshot.
    await hosts.ensure_gitlab_hosts_loaded()
    ref = links.parse_source_url(raw_url)
    cached = _TITLE_CACHE.get(ref.url)
    if cached is not None and time.monotonic() - cached[0] < _ttl(cached[1]):
        return cached[1]
    loop = asyncio.get_running_loop()
    task = _INFLIGHT.get(ref.url)
    if task is None or task.get_loop() is not loop:
        # Matching URLs join above; only a new distinct read counts against the cap.
        pending = sum(1 for read in _INFLIGHT.values() if not read.done())
        if pending >= _MAX_PENDING_TITLE_READS:
            raise SourceCapacityError("Too many title reads are pending; retry shortly.")
        task = loop.create_task(_read_and_store(ref))
        _INFLIGHT[ref.url] = task
        task.add_done_callback(lambda done: cache._finish_inflight(_INFLIGHT, ref.url, done))
    # Shielded so one closed browser tab cannot cancel a read another hover awaits.
    return await asyncio.shield(task)
