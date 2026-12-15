"""Which grant entries an app update still holds for the owner, and which it approves.

An installed app already runs its page in the dashboard with the owner's session, so
most of what a new version adds (a WebSocket event, a link it previews, an action on
a message, its own agent tools) gives it nothing it could not reach before. Such an
entry is approved when the update installs it, with no "Approve new permissions" step
(``docs/request-for-change/rfc-app-update-held-grants.md``).

An entry that reaches past that stays held until the owner approves it on the app's
page: code that runs outside the agent sandbox, the owner's credentials or sign-ins,
security settings, approvals, the owner's other bots and their memory, every
Crew API entitlement, and ``harnessRequirements``, which can move a run onto
another harness and its sign-in. :func:`held_on_update` is that one reading.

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
#: - ``events``: dashboard WebSocket events the page could already read.
#: - ``linkPreviewHosts`` / ``linkPreviewTextPatterns`` / ``linkPreviewFullUrl``,
#:   ``linkOpenHosts`` / ``linkOpenFullUrl``, ``messageActions``, ``composerActions``,
#:   ``selectionActions``: chat text the page is shown or offered.
#: - ``frameSources``: origins the app's own page may frame.
#: - ``browser``: view, read and act on the tabs of the app's OWN slots.
#: - ``browserRecipes`` / ``browserRecipeWatch``: fixed clicks, only on sites the
#:   owner approved (``browserSites`` stays held).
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
        "browserRecipeWatch",
        "members",
        "reachableByUserSessions",
        "workflows",
        "agentTools",
    }
)

#: The families whose entries are judged one by one (:func:`held_on_update`).
API_FAMILY: Final = "api"
CREW_API_FAMILY: Final = "crewApi"

#: ``permissions.crewApi`` scopes an update approves at once. ``github:run`` holds the
#: ``github.run`` entitlement and every ``turns.unattended:<tool>`` entry the
#: ``turns.unattended`` one, so both stay held, as do ``bots:chat`` and ``bots:read``,
#: which reach the owner's other bots (``apps.crew_api_grant.INSTALLED_SCOPES``).
ROUTINE_CREW_API_SCOPES: Final[frozenset[str]] = frozenset(
    {
        "responses:write",
        "conversations:read",
        "instance:read",
        "artifacts:read",
        "artifacts:write",
    }
)

#: ``permissions.api`` areas whose entries stay held. An entry is held when it covers
#: any path of one of these, or one of these covers it, so ``/``, ``/api`` and a
#: wildcard over them are held too.
HELD_API_PREFIXES: Final[tuple[str, ...]] = (
    # The owner's credentials and sign-ins.
    "/api/auth",
    "/api/kas-login",
    "/api/kas-bundle",
    "/api/sso-login",
    "/api/sso-ttl",
    "/api/token",
    "/api/logout",
    "/api/aws",
    "/api/aws-access",
    "/api/secrets",
    "/api/mediated-secret-request",
    "/api/mediated-secret-capability",
    "/api/connections",
    "/api/connection-proxy",
    "/api/ssh-agent",
    "/api/mobile-connect",
    "/api/source",
    # Messaging channels, which post under the owner's sign-ins.
    "/api/slack",
    "/api/slack-history",
    "/api/slack-profile",
    "/api/channels",
    "/api/channel",
    "/api/messaging",
    "/api/send-message",
    "/api/outbox",
    "/api/telegram",
    "/api/discord",
    "/api/feishu",
    "/api/wecom",
    "/api/webex",
    "/api/whatsapp",
    "/api/weixin",
    "/api/imessage",
    # Security settings and the gateway's own configuration.
    "/api/security",
    "/api/governance",
    "/api/redaction",
    "/api/session-tool-policy",
    "/api/sel",
    "/api/hooks",
    "/api/kiro-hooks",
    "/api/project-hooks",
    "/api/config",
    "/api/mcp",
    "/api/mcp-gateway",
    "/api/mcp-apps",
    "/api/agents",
    "/api/agent-plugins",
    "/api/apps",
    "/api/app-store",
    "/api/admin",
    "/api/update",
    "/api/restart",
    "/api/shutdown",
    "/api/gateway",
    "/api/system",
    "/api/debug",
    "/api/logs",
    "/api/portability",
    "/api/kiro-prerequisite",
    # Approvals.
    "/api/approvals",
    "/api/session-control",
    "/api/agent-ask",
    "/api/ask-question",
    "/api/decisions",
    # Code or reach outside the agent sandbox.
    "/api/terminal",
    "/api/pods",
    "/api/remote-control",
    "/api/tunnel",
    "/api/tailnet",
    "/api/computer-use",
    "/api/screenshot",
    "/api/browser",
    "/api/file-write",
    "/api/deploy",
    "/api/managed-environments",
    "/api/session-environments",
    "/api/connected-computers",
    "/api/instances",
    "/api/cloud",
    "/api/shared-crew",
    "/api/teams",
    "/api/relay-viewer",
    # The owner's bots and their memory, and the areas of the Crew API entitlements
    # (``memory.read``, ``knowledge.read``, ``notifications.send``,
    # ``schedules.manage``, ``workflows.run``, ``bots.create``).
    "/api/memory",
    "/api/pinned-memory",
    "/api/lessons",
    "/api/members",
    "/api/member",
    "/api/member-records",
    "/api/knowledge",
    "/api/notifications",
    "/api/crons",
    "/api/cron-folders",
    "/api/workflows",
    # The Crew API, whose scopes and entitlements have their own consent.
    "/v1",
)

_EXACT_MARK = "="


def _api_entry_held(entry: str) -> bool:
    """Whether a ``permissions.api`` *entry* covers, or lies inside, a held area.

    An entry under ``/api/apps`` is held, the app's own namespace included: the app
    reaches that namespace with no entry, so an entry there is one a built-in's
    host-grants row can hold for the owner (``apps.builtin_owner_held``).
    """
    pattern = entry.strip()
    exact = pattern.startswith(_EXACT_MARK)
    if exact:
        pattern = pattern[len(_EXACT_MARK) :]
    if not pattern.startswith("/"):
        return True  # not a path this reading understands: held
    star = -1 if exact else pattern.find("*")
    if star >= 0:
        # A wildcard reaches anything that starts with the text before it.
        stem = pattern[:star]
        return any(p.startswith(stem) or stem.startswith(p + "/") for p in HELD_API_PREFIXES)
    path = pattern.rstrip("/")
    if path == "":
        return True  # "/" covers every path
    return any(
        path == p or path.startswith(p + "/") or (not exact and p.startswith(path + "/"))
        for p in HELD_API_PREFIXES
    )


def held_on_update(family: str, entry: str) -> bool:
    """Whether an update that adds *entry* to *family* holds it for the owner."""
    if family == API_FAMILY:
        return _api_entry_held(entry)
    if family == CREW_API_FAMILY:
        return entry not in ROUTINE_CREW_API_SCOPES
    return family not in ROUTINE_FAMILIES


__all__ = [
    "API_FAMILY",
    "CREW_API_FAMILY",
    "HELD_API_PREFIXES",
    "ROUTINE_CREW_API_SCOPES",
    "ROUTINE_FAMILIES",
    "held_on_update",
]
