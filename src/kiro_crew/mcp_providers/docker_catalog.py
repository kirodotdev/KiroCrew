"""Docker's MCP catalog: one published YAML file, read whole and searched here.

Docker serves no search API. It publishes the catalog Docker Desktop reads as a single
file of about 0.6 MB, so one bounded download answers every search until it is an hour
old. An entry is a container image (run with ``docker run -i --rm``) or a hosted server
(its URL).

An image that needs a folder of this computer, or an argument only Docker Desktop's own
settings can fill, is left out: Kiro Crew could list it but not start it.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import aiohttp

from kiro_crew.http_proxy import resolve_proxy
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.mcp_providers.base import (
    McpInstallPlan,
    McpSearchResult,
    McpServerDetail,
    ProviderUnavailableError,
)
from kiro_crew.mcp_providers.official import (
    _ENV_NAME,
    _HTTP_TIMEOUT_SECS,
    _USER_AGENT,
    _s,
    read_capped,
)

_CATALOG_BASE = "https://desktop.docker.com/mcp/catalog/v3"
_CACHE_SECS = 3600.0
_IMAGE = re.compile(r"[a-z0-9][\w./:@-]*", re.IGNORECASE)


async def _fetch_catalog(url: str) -> bytes:
    """The catalog file. Raises :class:`ProviderUnavailableError`."""
    timeout = aiohttp.ClientTimeout(total=_HTTP_TIMEOUT_SECS)
    try:
        # Off the loop: Windows answers this from its own settings.
        proxy = await asyncio.to_thread(resolve_proxy, url)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, headers={"User-Agent": _USER_AGENT}, proxy=proxy) as resp:
                if resp.status != 200:
                    raise ProviderUnavailableError(f"catalog returned HTTP {resp.status}")
                return await read_capped(resp)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        raise ProviderUnavailableError(str(exc)) from exc


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _env_of(entry: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    """``(env, names to fill in)`` of an image: its secrets, and each setting it reads."""
    env: dict[str, str] = {}
    fill: list[str] = []
    for secret in _dicts(entry.get("secrets")):
        name = _s(secret.get("env"))
        if _ENV_NAME.fullmatch(name) and name not in env:
            env[name] = ""
            fill.append(name)
    for setting in _dicts(entry.get("env")):
        name, value = _s(setting.get("name")), setting.get("value")
        if not _ENV_NAME.fullmatch(name) or name in env:
            continue
        text = value if isinstance(value, str) else "" if value is None else str(value)
        # ``{{name.setting}}`` is filled in by Docker Desktop; here the person fills it in.
        # The rest is the publisher's text, never a way to name a value kept here.
        if "{{" in text or "secret://" in text or "${" in text:
            text = ""
            fill.append(name)
        env[name] = text
    return env, fill


def _untagged(image: str) -> str:
    """*image* without its digest and tag; a colon before the last ``/`` is a port."""
    name = image.split("@", 1)[0]
    head, _colon, tag = name.rpartition(":")
    return head if head and "/" not in tag else name


def _plan_of(entry: dict[str, Any]) -> tuple[McpInstallPlan | None, list[str]]:
    """``(install plan, env names to fill in)`` of one catalog entry, or ``(None, [])``."""
    if entry.get("type") == "remote":
        remote = entry.get("remote")
        url = _s(remote.get("url")) if isinstance(remote, dict) else ""
        if url.lower().startswith("https://") and "{" not in url:
            return McpInstallPlan(method="url", spec={"url": url}), []
        return None, []
    image = _s(entry.get("image"))
    command = entry.get("command") or []
    if (
        entry.get("type") != "server"
        or not _IMAGE.fullmatch(image)
        or not isinstance(command, list)
        or entry.get("volumes")
        or entry.get("user")
        or any(not isinstance(word, str) or "{{" in word for word in command)
    ):
        return None, []
    env, fill = _env_of(entry)
    # ``-e NAME`` hands the entry's own env value to the container; docker passes none by
    # itself. Nothing else the catalog names reaches docker's options.
    names = [word for name in env for word in ("-e", name)]
    spec: dict[str, Any] = {
        "command": "docker",
        "args": ["run", "-i", "--rm", *names, image, *command],
    }
    if env:
        spec["env"] = env
    return McpInstallPlan(method="docker", spec=spec), fill


def _pulls(entry: dict[str, Any]) -> int:
    metadata = entry.get("metadata")
    pulls = metadata.get("pulls") if isinstance(metadata, dict) else 0
    return pulls if isinstance(pulls, int) else 0


def _parse(body: bytes) -> dict[str, dict[str, Any]]:
    """The catalog's installable entries by name, most used first. Blocking."""
    import yaml  # type: ignore[import-untyped]

    try:
        doc = yaml.safe_load(body)
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise ProviderUnavailableError("the catalog is not readable") from exc
    registry = doc.get("registry") if isinstance(doc, dict) else None
    if not isinstance(registry, dict):
        raise ProviderUnavailableError("the catalog is not readable")
    entries = {
        name: entry
        for name, entry in registry.items()
        if isinstance(name, str) and isinstance(entry, dict) and _plan_of(entry)[0] is not None
    }
    return dict(sorted(entries.items(), key=lambda item: -_pulls(item[1])))


class DockerCatalogProvider:
    """Provider that searches Docker's published MCP catalog."""

    name = "docker"
    display_name = "Docker MCP Catalog"

    def __init__(self, api_base: str = _CATALOG_BASE) -> None:
        self._api_base = api_base
        self._entries: dict[str, dict[str, Any]] = {}
        self._read_at = 0.0
        self._reads = 0
        self._lock = LoopBoundLock()

    @property
    def api_base(self) -> str:
        return self._api_base

    def is_available(self) -> bool:
        return True

    async def check(self) -> None:
        """Download the catalog now, whatever is in memory: whether Docker answers today.

        Raises :class:`ProviderUnavailableError`. A search then reads what this one got.
        """
        await self._catalog(fresh=True)

    async def _catalog(self, *, fresh: bool = False) -> dict[str, dict[str, Any]]:
        """The entries, downloaded again once an hour old. One download at a time, and a
        *fresh* caller takes one that ended while it waited."""
        seen = self._reads
        async with self._lock:
            old = time.monotonic() - self._read_at > _CACHE_SECS
            if not self._entries or old or (fresh and self._reads == seen):
                body = await _fetch_catalog(f"{self._api_base}/catalog.yaml")
                self._entries = await asyncio.to_thread(_parse, body)
                self._read_at = time.monotonic()
                self._reads += 1
            return self._entries

    def _result(self, name: str, entry: dict[str, Any]) -> McpSearchResult:
        plan, _fill = _plan_of(entry)
        assert plan is not None  # ``_parse`` keeps installable entries only
        launch = plan.spec.get("url") or _untagged(_s(entry.get("image")))
        return McpSearchResult(
            id=name,
            name=name,
            title=_s(entry.get("title")),
            description=_s(entry.get("description")),
            provider=self.name,
            repo_url=_s(entry.get("upstream")) or _s(entry.get("source")),
            methods=[plan.method],
            launches=(launch,),
            install_plan=plan,
        )

    async def search(self, query: str, *, limit: int = 20) -> list[McpSearchResult]:
        """The entries whose text holds every word of *query*, a match in the name first."""
        words = query.casefold().split()

        def _rank(name: str, entry: dict[str, Any]) -> int:
            named = f"{name} {_s(entry.get('title'))}".casefold()
            if all(word in named for word in words):
                return 0
            text = f"{named} {_s(entry.get('description')).casefold()}"
            return 1 if all(word in text for word in words) else 2

        entries = await self._catalog()
        ranked = [(_rank(name, entry), name) for name, entry in entries.items()]
        hits = [name for rank, name in sorted(ranked, key=lambda r: r[0]) if rank < 2]
        return [self._result(name, entries[name]) for name in hits[:limit]]

    async def fetch_detail(self, server_id: str) -> McpServerDetail | None:
        entry = (await self._catalog()).get(server_id.strip())
        if entry is None:
            return None
        row = self._result(server_id.strip(), entry)
        return McpServerDetail(
            id=row.id,
            name=row.name,
            title=row.title,
            description=row.description,
            provider=self.name,
            repo_url=row.repo_url,
            install_plan=row.install_plan,
            required_env=_plan_of(entry)[1],
        )
