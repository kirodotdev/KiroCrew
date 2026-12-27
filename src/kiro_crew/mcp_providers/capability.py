"""Edition-capability registry provider — wraps the CPP ``CapabilityManager`` seam.

The public core carries no package-manager CLI of its own: an *edition* may
install a ``CapabilityManager`` that owns its registry grammar, output parsing,
and error translation. This provider surfaces that seam inside MCP discovery so
a companion edition's registry shows up next to the official MCP registry with a
provider badge.

The provider is always registered and asks the manager on every search: on the
public build the Default manager reports ``available() → False``, so external
installs only ever search the built-in and added sources, while an edition manager that
becomes available later (its CLI installed after the gateway started) is
searched from the next request.

The manager is injected as a zero-arg factory rather than imported from the
dashboard layer so ``kiro_crew.mcp_providers`` stays importable standalone
(and tests can hand in a fake without patching module globals).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew.mcp_providers.base import (
    McpSearchResult,
    McpServerDetail,
    ProviderUnavailableError,
)
from kiro_crew.mcp_utils import registry_accepts_query

if TYPE_CHECKING:
    from kiro_crew.platform.interfaces import CapabilityManager

logger = logging.getLogger(__name__)

_MAX_DISPLAY_NAME = 40
"""Longest store name shown; it sits on a chip and in one line of the Add dialog."""

_LIST_LIMIT_GUARD = 500
"""Upper bound on registry entries this provider hands on per call — a
misbehaving edition manager can't flood the fan-out with an unbounded list.

It caps MATCHES, not rows scanned: the client-side filter runs before the cap,
and the cap applies to what matched, so a row late in the manager's order stays
searchable. The first entry whose id equals the stripped query, ignoring case,
is always kept, even past the cap.

:meth:`CapabilityProvider.search` also passes the query DOWN to the manager (see
:func:`registry_accepts_query`) so an edition that can filter server-side does
not have to return its whole catalog. That hint is advisory — a manager may
narrow its own truncation, or ignore the query entirely — and the reach of
this provider must not depend on it. Matching before the cap is what makes the
two independent: the hint saves the manager work, the local order fixes reach."""


def _normalize_row(row: Any) -> dict[str, str | bool] | None:
    """Normalize one manager registry row to the fields discovery consumes.

    The seam contract says rows conventionally carry ``id``, ``installed``,
    ``title``, ``description`` and, optionally, ``featured`` (plus edition
    extras we ignore). Defensive: rows without a usable ``id`` are skipped,
    non-string fields coerced, and only a literal ``True`` marks a row featured.
    """
    if not isinstance(row, dict):
        return None
    server_id = row.get("id", "")
    if not isinstance(server_id, str) or not server_id:
        return None
    title = row.get("title", "")
    description = row.get("description", "")
    return {
        "id": server_id,
        "title": title if isinstance(title, str) else "",
        "description": description if isinstance(description, str) else "",
        # The seam's ``installed`` is truthy-string or bool depending on the
        # edition ("yes" / True) — collapse to bool here.
        "installed": bool(row.get("installed")),
        # The Add Server dialog's starting list, which the edition curates.
        "featured": row.get("featured") is True,
    }


def _matches(entry: dict[str, str | bool], needle: str) -> bool:
    """Client-side match for one normalized entry against a lowercased needle.

    The one match :meth:`CapabilityProvider._list_entries` applies, before its
    cap, to every row it hands to :meth:`CapabilityProvider.search`.
    ``fetch_detail`` passes a server id, which is part of the haystack, so the
    row it wants passes this filter — and :meth:`CapabilityProvider._list_entries`
    keeps the first entry whose id equals the needle, ignoring case, even when
    earlier substring matches exhaust its cap.
    """
    return needle in f"{entry['id']} {entry['title']} {entry['description']}".lower()


class CapabilityProvider:
    """Discovery provider backed by the edition's ``CapabilityManager``."""

    def __init__(self, manager_factory: Callable[[], "CapabilityManager"]):
        self._manager_factory = manager_factory

    @property
    def name(self) -> str:
        return "capability"

    @property
    def display_name(self) -> str:
        """What the store is called: the manager's own name for it, else "Packages".

        "Packages" is the edition-neutral word the dashboard's pluginRegistryName
        label uses. A manager whose registry has a name its users know offers the
        optional ``registry_name()``.
        """
        try:
            read = getattr(self._manager_factory(), "registry_name", None)
            name = read() if callable(read) else ""
        except Exception:
            name = ""
        return (name.strip()[:_MAX_DISPLAY_NAME] if isinstance(name, str) else "") or "Packages"

    def is_available(self) -> bool:
        try:
            return bool(self._manager_factory().available())
        except Exception:
            return False

    def unavailable_reason(self) -> str:
        """Why the edition manager cannot be searched right now, or ``""``.

        The manager's optional ``unavailable_reason()`` (see
        ``CapabilityManager.available``), passed through without asking
        ``available()`` again: the registry asks only after :meth:`is_available`
        returned False, and the op reads the state that probe left. The public
        Default has no such op, so a build without an edition package manager says
        nothing here and its search carries no outcome for this provider.
        """
        try:
            read = getattr(self._manager_factory(), "unavailable_reason", None)
            reason = read() if callable(read) else ""
        except Exception:
            return ""
        return reason if isinstance(reason, str) else ""

    async def _list_entries(self, query: str | None = None) -> list[dict[str, str | bool]]:
        """Registry rows, optionally asking the manager to filter first.

        ``query`` is a HINT, not a contract: a manager may filter server-side,
        narrow its own truncation, or ignore it entirely. So the match runs
        here too: with a non-blank query, every entry returned has passed
        :func:`_matches`, whatever the manager did with the hint.

        The guard caps MATCHES rather than rows scanned. The rows are already
        materialized — the manager returned the whole list before this
        coroutine resumed — so rows are normalized and matched in order, and
        only matches count toward the cap. That bounds what this provider
        hands on without narrowing the search window. Once the cap is full the
        scan stops at the next match, unless the query is non-blank and no
        kept entry's id equals the stripped query, ignoring case: then it keeps
        looking, and the first such entry it finds displaces the last capped
        entry so :meth:`fetch_detail` can still resolve it.
        """
        mgr = self._manager_factory()
        if not mgr.available():
            raise ProviderUnavailableError("capability manager not available")
        if query and registry_accepts_query(mgr.registry):
            rows = await mgr.registry(query=query)
        else:
            rows = await mgr.registry()
        if not isinstance(rows, list):
            return []
        needle = query.strip().lower() if query else ""
        entries: list[dict[str, str | bool]] = []
        exact_kept = False
        overflowed = False
        for row in rows:
            entry = _normalize_row(row)
            if entry is None:
                continue
            if needle and not _matches(entry, needle):
                continue
            is_exact = bool(needle) and str(entry["id"]).lower() == needle
            if len(entries) < _LIST_LIMIT_GUARD:
                entries.append(entry)
                exact_kept = exact_kept or is_exact
                continue
            # A match past the guard is dropped — with one exception. An entry
            # whose id IS the needle is the row ``fetch_detail`` resolves after
            # a user clicks a search result; letting substring matches crowd it
            # out would 404 a server that exists. It displaces the last capped
            # match, so the guard's bound holds exactly.
            overflowed = True
            if is_exact and not exact_kept:
                entries[-1] = entry
                exact_kept = True
            if not needle or exact_kept:
                break
        if needle and overflowed:
            # Reachable only when a match exists PAST the guard: results beyond
            # the cap are invisible to search, so say so instead of reporting a
            # silently partial catalog. A catalog whose matches fit the guard
            # exactly is complete coverage and logs nothing.
            logger.info(
                "capability registry matched more than %d rows for query %r; "
                "searching the first %d only",
                _LIST_LIMIT_GUARD,
                query,
                _LIST_LIMIT_GUARD,
            )
        return entries

    async def search(self, query: str, *, limit: int = 20) -> list[McpSearchResult]:
        """List the edition registry, filtered client-side by ``_list_entries``.

        The needle is also passed DOWN to the manager, which may filter
        server-side. ``_list_entries`` matches every row itself before its
        guard, so a manager that ignores the hint is still correct: an ignored
        hint costs the manager a full listing, never reach. An empty query lists the
        first rows: a person browses this one source."""
        needle = query.strip().lower()
        results: list[McpSearchResult] = []
        for entry in await self._list_entries(needle):
            results.append(self._result(entry))
            if len(results) >= limit:
                break
        return results

    async def featured(self, limit: int = 20) -> list[McpSearchResult]:
        """The rows the edition marks ``featured``, for the Add Server dialog's starting list.

        Read from the unfiltered listing, which keeps the first
        :data:`_LIST_LIMIT_GUARD` rows, so a featured row past them is not shown.
        """
        results: list[McpSearchResult] = []
        for entry in await self._list_entries():
            if not entry["featured"]:
                continue
            results.append(self._result(entry))
            if len(results) >= limit:
                break
        return results

    def _result(self, entry: dict[str, str | bool]) -> McpSearchResult:
        return McpSearchResult(
            id=str(entry["id"]),
            name=str(entry["title"]) or str(entry["id"]),
            title=str(entry["title"]),
            description=str(entry["description"]),
            provider=self.name,
            version="",
            repo_url="",
            installed=bool(entry["installed"]),
            methods=["capability"],
            deprecated=False,
        )

    async def fetch_detail(self, server_id: str) -> McpServerDetail | None:
        """Find one registry entry by id. install_plan is always None — the
        edition manager owns the install recipe (``install_mcp``), so there
        is no spec to preview core-side.

        The id doubles as the query hint: on a registry larger than
        :data:`_LIST_LIMIT_GUARD` an unfiltered listing may not contain the row
        the user just clicked in search results, which would 404 a server that
        exists."""
        for entry in await self._list_entries(server_id):
            if entry["id"] == server_id:
                return McpServerDetail(
                    id=str(entry["id"]),
                    name=str(entry["title"]) or str(entry["id"]),
                    title=str(entry["title"]),
                    description=str(entry["description"]),
                    provider=self.name,
                    install_plan=None,
                    required_env=[],
                )
        return None
