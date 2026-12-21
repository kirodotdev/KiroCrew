"""Which grant entries an app update still holds for the owner, and which it approves.

An installed app's page already runs in the dashboard with the owner's session, so
some of what a new version adds (a WebSocket event, a link it previews, an action on
a message, its own agent tools) gives it nothing it could not reach before. Such an
entry is approved when the update installs it, with no "Approve new permissions" step
(``docs/request-for-change/rfc-app-update-held-grants.md``).

Everything else stays held until the owner approves it on the app's page. That
includes every added ``permissions.api`` entry: an app token is deny-by-default
(``dashboard.token_auth_app_scope``), so a new entry is new reach. The other held
families are code that runs outside
the agent sandbox, the owner's credentials or sign-ins, approvals, the owner's other
bots, every ``crewApi`` entry (it reaches the Crew API, which has its own consent)
and ``harnessRequirements``. An update holds every family an install withholds
(``manager_records._OWNER_APPROVED_FAMILIES``, among them ``browser`` and
``browserRecipes``) except ``agentTools``, the app's own tools, which the owner can
turn off. :func:`held_on_update` is that one reading.

It is fail-closed: a family not named in :data:`ROUTINE_FAMILIES` is held, so a new
grant family waits for the owner until someone decides otherwise here.

Pure, and it imports nothing of Kiro Crew: the MCP listing walks the grant registry
under an import budget.
"""

from __future__ import annotations

from typing import Final

#: The families whose new entries an update approves at once. Each gives the app
#: nothing beyond its own page, its own sessions or its own tools:
#:
#: - ``events``: only the app's own events (:data:`OWN_EVENT_SCOPES`); every other
#:   entry stays held.
#: - ``linkPreviewHosts`` / ``linkPreviewTextPatterns`` / ``linkPreviewFullUrl``,
#:   ``linkOpenHosts`` / ``linkOpenFullUrl``, ``messageActions``, ``composerActions``,
#:   ``selectionActions``: chat text the page is shown or offered.
#: - ``frameSources``: origins the app's own page may frame.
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
        "members",
        "reachableByUserSessions",
        "workflows",
        "agentTools",
    }
)


#: The family whose broad entries are held while its own-scope ones stay routine.
EVENTS_FAMILY: Final = "events"


#: The ``permissions.events`` entries that reach only the app's own events
#: (``dashboard.ws_event_scope``): its own slots, its own slots' subagents and its own
#: notifications (``notification`` also carries the gateway's Do Not Disturb state,
#: ``notification_dnd``: ``{until, manual}``, no note content). Every other entry (``*``, ``log`` and ``log:all``, the ``slots:``,
#: ``subagent:`` and ``notification:`` scopes, and every install-wide event name such as
#: ``sessions``, ``panels`` or ``yolo``) reaches past the app and is held on update.
OWN_EVENT_SCOPES: Final[frozenset[str]] = frozenset({"slots:own", "subagent", "notification"})


def _broad_event_scope(entry: str) -> bool:
    """Whether a ``permissions.events`` *entry* reaches past the app's own events."""
    return entry.strip() not in OWN_EVENT_SCOPES


def held_on_update(family: str, entry: str) -> bool:
    """Whether an update that adds *entry* to *family* holds it for the owner.

    Every added ``api`` entry is held: an app token is deny-by-default, and some host
    gates read a narrower entry than the token allowlist does (a core route's own
    namespace, an exact ``=<path>`` entry), so no broader approved entry stands in
    for it. An added ``events`` entry is held unless it is in :data:`OWN_EVENT_SCOPES`.
    """
    if family == EVENTS_FAMILY and _broad_event_scope(entry):
        return True
    return family not in ROUTINE_FAMILIES


#: How much of the approved entries a SEL row names; the families are always named.
_SEL_ENTRIES_CAP: Final = 400


def approved_by_update(
    before: dict[str, list[str]] | None, after: dict[str, list[str]] | None
) -> str:
    """The entries *after* approves that *before* did not, as SEL ``resources`` text.

    Empty when the update approved nothing itself. An update or a re-registration logs
    it as ``grants_approved`` / ``auto_on_update``, so a grant an update approves
    without the owner is audited as one the owner approves on the app's page is.
    """
    # One set per family: a link-preview provider may list any number of hosts.
    prior = {family: set(entries) for family, entries in (before or {}).items()}
    added = {
        family: [e for e in entries if e not in prior.get(family, set())]
        for family, entries in sorted((after or {}).items())
    }
    added = {family: entries for family, entries in added.items() if entries}
    if not added:
        return ""
    text = "; ".join(f"{family}={entries!r}" for family, entries in added.items())
    if len(text) > _SEL_ENTRIES_CAP:
        text = text[:_SEL_ENTRIES_CAP] + "..."
    return f"families={','.join(added)} {text}"


__all__ = [
    "EVENTS_FAMILY",
    "OWN_EVENT_SCOPES",
    "ROUTINE_FAMILIES",
    "approved_by_update",
    "held_on_update",
]
