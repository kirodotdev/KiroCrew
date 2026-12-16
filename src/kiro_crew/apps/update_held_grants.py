"""Which grant entries an app update still holds for the owner, and which it approves.

An installed app's page already runs in the dashboard with the owner's session, so
some of what a new version adds (a WebSocket event, a link it previews, an action on
a message, its own agent tools) gives it nothing it could not reach before. Such an
entry is approved when the update installs it, with no "Approve new permissions" step
(``docs/request-for-change/rfc-app-update-held-grants.md``).

Everything else stays held until the owner approves it on the app's page. That
includes every ``permissions.api`` entry the app could not already reach: an app
token is deny-by-default (``dashboard.token_auth_app_scope``), so a new path is new
reach. An added ``api`` entry is approved only when an entry the owner already
approved covers every path it names. The held families are code that runs outside
the agent sandbox, the owner's credentials or sign-ins, approvals, the owner's other
bots, every ``crewApi`` entry (it reaches the Crew API, which has its own consent)
and ``harnessRequirements``. :func:`held_on_update` is that one reading.

It is fail-closed: a family not named in :data:`ROUTINE_FAMILIES` is held, so a new
grant family waits for the owner until someone decides otherwise here, and an
``api`` entry no approved entry covers is held, so a route added later is too.

Pure, and it imports nothing of Kiro Crew: the MCP listing walks the grant registry
under an import budget.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

#: The families whose new entries an update approves at once. Each gives the app
#: nothing beyond its own page, its own sessions or its own tools:
#:
#: - ``events``: dashboard WebSocket events the page could already read.
#: - ``linkPreviewHosts`` / ``linkPreviewTextPatterns`` / ``linkPreviewFullUrl``,
#:   ``linkOpenHosts`` / ``linkOpenFullUrl``, ``messageActions``, ``composerActions``,
#:   ``selectionActions``: chat text the page is shown or offered.
#: - ``frameSources``: origins the app's own page may frame.
#: - ``browser``: view, read and act on the tabs of the app's OWN slots.
#: - ``browserRecipes``: fixed clicks the app's agent runs, only on sites the owner
#:   approved (``browserSites`` stays held). ``browserRecipeWatch``, the yes that a
#:   recipe runs by itself, is an approval and stays held.
#: - ``members``: bots the app creates and runs for itself.
#: - ``reachableByUserSessions``: the owner's chats may read and message the app's
#:   sessions.
#: - ``workflows``: the app's own declared workflows, each start through the usual
#:   approval.
#: - ``agentTools``: a third-party app's own MCP tools (a tool the owner turned off
#:   stays off; the caller checks that).
ROUTINE_FAMILIES: Final[frozenset[str]] = frozenset(
    {
        "events",
        "linkPreviewHosts",
        "linkPreviewTextPatterns",
        "linkPreviewFullUrl",
        "linkOpenHosts",
        "linkOpenFullUrl",
        "messageActions",
        "composerActions",
        "selectionActions",
        "frameSources",
        "browser",
        "browserRecipes",
        "members",
        "reachableByUserSessions",
        "workflows",
        "agentTools",
    }
)

#: The family whose entries are judged against what the app could already reach.
API_FAMILY: Final = "api"

_EXACT_MARK = "="


def _prefix_base(entry: str) -> str | None:
    """The base path an approved entry admits with all its children, or ``None``.

    A bare prefix (``/api/x``) and a trailing ``/*`` (``/api/x/*``) admit the base and
    every path under it (``token_auth_app_scope._api_pattern_matches``). Any other
    shape (an exact entry, an inner ``*``, a trailing ``*`` with no ``/``) gives no
    base: it covers only itself.
    """
    pattern = entry.strip()
    if pattern.startswith(_EXACT_MARK) or not pattern.startswith("/"):
        return None
    if pattern.endswith("/*"):
        pattern = pattern[:-2]
    if "*" in pattern:
        return None
    return pattern


def _api_entry_covered(entry: str, reach: Iterable[str]) -> bool:
    """Whether every path *entry* names is a path an entry in *reach* admits.

    shortcut: only a plain path or an exact path is judged; a wildcard entry is
    covered only by the same entry. Widen when an app's update needs it.
    """
    entry = entry.strip()
    reach = [r.strip() for r in reach]
    if entry in reach:
        return True
    exact = entry.startswith(_EXACT_MARK)
    path = entry[len(_EXACT_MARK) :] if exact else entry
    if not path.startswith("/") or "*" in path:
        return False
    for approved in reach:
        if approved.startswith(_EXACT_MARK) and exact:
            if approved[len(_EXACT_MARK) :] == path:
                return True
            continue
        base = _prefix_base(approved)
        if base and (path == base or path.startswith(base + "/")):
            return True
    return False


def held_on_update(family: str, entry: str, api_reach: Iterable[str] = ()) -> bool:
    """Whether an update that adds *entry* to *family* holds it for the owner.

    *api_reach* is the ``api`` entries the app could already reach: the ones the
    owner approved that the replaced manifest declared.
    """
    if family == API_FAMILY:
        return not _api_entry_covered(entry, api_reach)
    return family not in ROUTINE_FAMILIES


__all__ = [
    "API_FAMILY",
    "ROUTINE_FAMILIES",
    "held_on_update",
]
