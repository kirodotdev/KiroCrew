"""The grant families every contribution point contributes, and the manifest's full grant source.

What an app may do is not only ``permissions.api`` / ``permissions.events``: each
contribution point that discloses something to an app (a hovered link, a clicked
message) stores what the owner approved as its own entry families in the app's
``approved-grants.json``, held back on a widening update exactly like a new API
path (``manager_records``). Each point registers here:

``register_point_grants(families, entries)``
    ``families`` are the family names the point stores, in order; ``entries`` maps
    a manifest's ``contributes`` (a parsed ``Contributes`` or a raw dict) to
    ``{family: [entry, ...]}`` for those families. An entry is a string; a
    widening must produce an entry the older manifest did not, and a narrowing
    must only drop entries.

:func:`grant_source` is the one reader every install, update and approval path
uses: ``api``, ``events`` and every registered family a manifest declares.
:func:`point_grant_families` lists the registered families, in registration order.
The points shipped in this package register at the bottom of this module, so the
registry is complete once it is imported.

``register_permission_grants(families, entries, *, explicit_only=False)``
    The same, for a grant a manifest declares in ``permissions`` rather than in
    ``contributes`` (``permissions.workerAutoApprove``,
    ``permissions.reachableByUserSessions``, ``permissions.desktopCapabilities``):
    ``entries`` maps the manifest's ``permissions`` (parsed or a raw dict). Its
    families are staged and approved exactly like a point's, and
    :func:`point_grant_families` lists them too.
    ``explicit_only`` families are approved only by entries a stored set names: a
    stored set that lacks one approves nothing in it, where it would otherwise
    approve what the manifest declares (:func:`explicit_only_grant_families`).

``register_ui_grants(families, entries, *, explicit_only=False)``
    The same again, for a grant a manifest declares in ``ui`` (``ui.frameSources``):
    ``entries`` maps the manifest's ``ui`` (parsed or a raw dict).

``register_manifest_grants(families, entries, *, explicit_only=False)``
    The same again, for a grant a manifest declares in a top-level block of its own
    (``agentTools``): ``entries`` maps the whole manifest (parsed or a raw dict).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

#: ``contributes`` -> ``{family: entries}`` for one point's families.
EntriesFn = Callable[[Any], dict[str, list[str]]]

_REGISTRY: list[tuple[tuple[str, ...], EntriesFn]] = []
#: ``permissions`` -> ``{family: entries}`` for one permission's families.
_PERMISSION_REGISTRY: list[tuple[tuple[str, ...], EntriesFn]] = []
#: ``ui`` -> ``{family: entries}`` for one ui field's families.
_UI_REGISTRY: list[tuple[tuple[str, ...], EntriesFn]] = []
#: The whole manifest -> ``{family: entries}`` for one top-level block's families.
_MANIFEST_REGISTRY: list[tuple[tuple[str, ...], EntriesFn]] = []
#: Families a stored set approves only by naming their entries.
_EXPLICIT_ONLY: list[str] = []


def _refuse_clash(families: tuple[str, ...]) -> None:
    taken = set(point_grant_families())
    clash = [f for f in families if f in taken or f in ("api", "events")]
    if clash:
        raise ValueError(f"grant families already registered: {clash}")


def register_point_grants(families: tuple[str, ...], entries: EntriesFn) -> None:
    """Register one point's grant families and how a manifest declares them."""
    _refuse_clash(families)
    _REGISTRY.append((tuple(families), entries))


def register_permission_grants(
    families: tuple[str, ...], entries: EntriesFn, *, explicit_only: bool = False
) -> None:
    """Register one permission's grant families, read from the manifest's ``permissions``.

    ``explicit_only`` suits a permission that a manifest could declare before this
    host knew the key: the owner was never shown it, so a stored set written then
    must not approve it.
    """
    _refuse_clash(families)
    _PERMISSION_REGISTRY.append((tuple(families), entries))
    if explicit_only:
        _EXPLICIT_ONLY.extend(families)


def register_ui_grants(
    families: tuple[str, ...], entries: EntriesFn, *, explicit_only: bool = False
) -> None:
    """Register one ``ui`` field's grant families, read from the manifest's ``ui``."""
    _refuse_clash(families)
    _UI_REGISTRY.append((tuple(families), entries))
    if explicit_only:
        _EXPLICIT_ONLY.extend(families)


def register_manifest_grants(
    families: tuple[str, ...], entries: EntriesFn, *, explicit_only: bool = False
) -> None:
    """Register one top-level block's grant families, read from the whole manifest."""
    _refuse_clash(families)
    _MANIFEST_REGISTRY.append((tuple(families), entries))
    if explicit_only:
        _EXPLICIT_ONLY.extend(families)


def point_grant_families() -> tuple[str, ...]:
    """Every registered point family, then every permission, ui and manifest family, in order."""
    return tuple(
        f
        for families, _ in (*_REGISTRY, *_PERMISSION_REGISTRY, *_UI_REGISTRY, *_MANIFEST_REGISTRY)
        for f in families
    )


def explicit_only_grant_families() -> tuple[str, ...]:
    """The registered families a stored set that lacks them approves nothing in."""
    return tuple(_EXPLICIT_ONLY)


def grant_source(manifest: Any) -> dict[str, list[str]] | None:
    """Every staged grant family a manifest declares, as one mapping.

    Accepts a parsed ``AppManifest`` or a raw manifest dict, and returns ``None``
    for ``None``, so a caller that has no manifest keeps passing ``None``.
    """
    if manifest is None:
        return None
    if isinstance(manifest, dict):
        perms = manifest.get("permissions")
        contributes = manifest.get("contributes")
        ui_view: Any = manifest.get("ui")
        perms = perms if isinstance(perms, dict) else {}
        api = perms.get("api")
        events = perms.get("events")
        permissions_view: Any = perms
    else:
        perms_obj = getattr(manifest, "permissions", None)
        contributes = getattr(manifest, "contributes", None)
        ui_view = getattr(manifest, "ui", None)
        api = getattr(perms_obj, "api", None)
        events = getattr(perms_obj, "events", None)
        permissions_view = perms_obj
    out: dict[str, list[str]] = {
        "api": [e for e in api if isinstance(e, str) and e] if isinstance(api, list) else [],
        "events": (
            [e for e in events if isinstance(e, str) and e] if isinstance(events, list) else []
        ),
    }
    for families, entries in _REGISTRY:
        declared = entries(contributes)
        for family in families:
            out[family] = list(declared.get(family, []))
    for families, entries in _PERMISSION_REGISTRY:
        declared = entries(permissions_view)
        for family in families:
            out[family] = list(declared.get(family, []))
    for families, entries in _UI_REGISTRY:
        declared = entries(ui_view)
        for family in families:
            out[family] = list(declared.get(family, []))
    for families, entries in _MANIFEST_REGISTRY:
        declared = entries(manifest)
        for family in families:
            out[family] = list(declared.get(family, []))
    return out


# Registered points. A new point that stores grants adds its line here.
from kiro_crew.apps.link_preview_grants import (  # noqa: E402
    LINK_PREVIEW_GRANT_FAMILIES,
    link_preview_grant_entries,
)
from kiro_crew.apps.message_action_grants import (  # noqa: E402
    MESSAGE_ACTION_GRANT_FAMILIES,
    message_action_grant_entries,
)

register_point_grants(LINK_PREVIEW_GRANT_FAMILIES, link_preview_grant_entries)
register_point_grants(MESSAGE_ACTION_GRANT_FAMILIES, message_action_grant_entries)

from kiro_crew.apps.link_open_grants import (  # noqa: E402
    LINK_OPEN_GRANT_FAMILIES,
    link_open_grant_entries,
)

register_point_grants(LINK_OPEN_GRANT_FAMILIES, link_open_grant_entries)
from kiro_crew.apps.composer_action_grants import (  # noqa: E402
    COMPOSER_ACTION_GRANT_FAMILIES,
    composer_action_grant_entries,
)

register_point_grants(COMPOSER_ACTION_GRANT_FAMILIES, composer_action_grant_entries)

from kiro_crew.apps.selection_action_grants import (  # noqa: E402
    SELECTION_ACTION_GRANT_FAMILIES,
    selection_action_grant_entries,
)

register_point_grants(SELECTION_ACTION_GRANT_FAMILIES, selection_action_grant_entries)

from kiro_crew.apps.worker_auto_approve import (  # noqa: E402
    WORKER_AUTO_APPROVE_GRANT_FAMILIES,
    worker_auto_approve_grant_entries,
)

register_permission_grants(WORKER_AUTO_APPROVE_GRANT_FAMILIES, worker_auto_approve_grant_entries)

from kiro_crew.apps.user_session_reach import (  # noqa: E402
    USER_SESSION_REACH_GRANT_FAMILIES,
    user_session_reach_grant_entries,
)

register_permission_grants(
    USER_SESSION_REACH_GRANT_FAMILIES, user_session_reach_grant_entries, explicit_only=True
)

from kiro_crew.apps.desktop_capabilities import (  # noqa: E402
    DESKTOP_CAPABILITY_GRANT_FAMILIES,
    desktop_capability_grant_entries,
)

register_permission_grants(
    DESKTOP_CAPABILITY_GRANT_FAMILIES, desktop_capability_grant_entries, explicit_only=True
)
# ``permissions.bots`` (``apps.bot_grants``): the Bot scopes an app holds. Explicit-only,
# so a stored set that never named a scope approves none, whatever the manifest declares.
from kiro_crew.apps.manifest_sections import (  # noqa: E402
    BOT_GRANT_FAMILIES,
    bot_grant_entries,
)

register_permission_grants(BOT_GRANT_FAMILIES, bot_grant_entries, explicit_only=True)


def _browser_site_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``frame_sources`` below: off the MCP server's pre-list budget.
    from kiro_crew.apps.browser_sites import browser_site_grant_entries  # noqa: PLC0415

    return browser_site_grant_entries(permissions)


#: ``browser_sites.GRANT_FAMILY``, named here so registering it imports nothing.
register_permission_grants(("browserSites",), _browser_site_grant_entries, explicit_only=True)


def _browser_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``browser_sites`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.browser_sdk import browser_grant_entries  # noqa: PLC0415

    return browser_grant_entries(permissions)


#: ``browser_sdk.GRANT_FAMILY`` (``permissions.browser``), named here so registering it
#: imports nothing.
register_permission_grants(("browser",), _browser_grant_entries, explicit_only=True)


def _kiro_operation_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``browser_sites`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.kiro_operations import kiro_operation_grant_entries  # noqa: PLC0415

    return kiro_operation_grant_entries(permissions)


#: ``kiro_operations.GRANT_FAMILY`` (``permissions.kiroOperations``), named here so
#: registering it imports nothing.
register_permission_grants(("kiroOperations",), _kiro_operation_grant_entries, explicit_only=True)


def _connection_call_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like the Kiro operations above: off the MCP server's pre-list budget.
    from kiro_crew.apps.connection_call_grants import (  # noqa: PLC0415
        connection_call_grant_entries,
    )

    return connection_call_grant_entries(permissions)


#: ``connection_call_grants.GRANT_FAMILY`` (``permissions.connectionCalls``), named here
#: so registering it imports nothing. One entry is ``<slug>/<tool>``.
register_permission_grants(("connectionCalls",), _connection_call_grant_entries, explicit_only=True)


def _aws_cli_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``browser_sites`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.aws_cli_operations import aws_cli_grant_entries  # noqa: PLC0415

    return aws_cli_grant_entries(permissions)


#: ``aws_cli_operations.GRANT_KEY`` (``permissions.awsCli``), named here so registering it
#: imports nothing. Explicit-only, so a stored set that never named an operation approves
#: none, and an update that adds one holds it for the owner.
register_permission_grants(("awsCli",), _aws_cli_grant_entries, explicit_only=True)


def _members_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``browser_sites`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.members_grant import members_grant_entries  # noqa: PLC0415

    return members_grant_entries(permissions)


#: ``members_grant.GRANT_FAMILY`` (``permissions.members``), named here so registering it
#: imports nothing. Explicit-only: a stored set from before this family approves none of
#: it, so an update that adds the grant waits for the owner; an install approves it.
register_permission_grants(("members",), _members_grant_entries, explicit_only=True)


def _unattended_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``browser_sites`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.unattended_grant import unattended_grant_entries  # noqa: PLC0415

    return unattended_grant_entries(permissions)


#: ``unattended_grant.GRANT_FAMILY`` (``permissions.unattended``), explicit-only like
#: ``members`` above: an install approves it, an update that adds it waits for the owner.
register_permission_grants(("unattended",), _unattended_grant_entries, explicit_only=True)


def _slack_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``browser_sites`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.slack_grant import slack_grant_entries  # noqa: PLC0415

    return slack_grant_entries(permissions)


#: ``slack_grant.GRANT_FAMILY`` (``permissions.slack``), explicit-only like ``members``
#: above: an install approves it, an update that adds it waits for the owner.
register_permission_grants(("slack",), _slack_grant_entries, explicit_only=True)


def _pods_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``browser_sites`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.pods_grant import pods_grant_entries  # noqa: PLC0415

    return pods_grant_entries(permissions)


#: ``pods_grant.GRANT_FAMILY`` (``permissions.pods``), explicit-only like ``slack``
#: above: an install approves it, an update that adds it waits for the owner.
register_permission_grants(("pods",), _pods_grant_entries, explicit_only=True)


def _pull_requests_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``browser_sites`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.pull_requests_grant import pull_requests_grant_entries  # noqa: PLC0415

    return pull_requests_grant_entries(permissions)


#: ``pull_requests_grant.GRANT_FAMILY`` (``permissions.pullRequests``), explicit-only like
#: ``pods`` above: an install approves it, an update that adds it waits for the owner.
register_permission_grants(("pullRequests",), _pull_requests_grant_entries, explicit_only=True)


def _hosts_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``pods`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.hosts_grant import hosts_grant_entries  # noqa: PLC0415

    return hosts_grant_entries(permissions)


#: ``hosts_grant.GRANT_FAMILY`` (``permissions.hosts``), explicit-only like ``pods``
#: above: an install approves it, an update that adds it waits for the owner.
register_permission_grants(("hosts",), _hosts_grant_entries, explicit_only=True)


def _webhook_connections_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``pods`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.webhook_connections_grant import (  # noqa: PLC0415
        webhook_connections_grant_entries,
    )

    return webhook_connections_grant_entries(permissions)


#: ``webhook_connections_grant.GRANT_FAMILY`` (``permissions.webhookConnections``),
#: explicit-only like ``pods`` above: an install approves it, an update that adds it waits
#: for the owner.
register_permission_grants(
    ("webhookConnections",), _webhook_connections_grant_entries, explicit_only=True
)


def _host_data_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``aws_cli_operations`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.host_data_grants import host_data_grant_entries  # noqa: PLC0415

    return host_data_grant_entries(permissions)


#: ``host_data_grants.GRANT_KEY`` (``permissions.hostData``), named here so registering it
#: imports nothing. Explicit-only, so a stored set that never named an entry approves none,
#: and an update that adds one holds it for the owner.
register_permission_grants(("hostData",), _host_data_grant_entries, explicit_only=True)


def _harness_requirements_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``host_data_grants`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.harness_requirements import (  # noqa: PLC0415
        harness_requirements_grant_entries,
    )

    return harness_requirements_grant_entries(permissions)


#: ``harness_requirements.GRANT_KEY`` (``permissions.harnessRequirements``), named here so
#: registering it imports nothing. Explicit-only, like ``kiroOperations``: a stored set
#: written before the family existed approves nothing in it.
register_permission_grants(
    ("harnessRequirements",), _harness_requirements_grant_entries, explicit_only=True
)


def _browser_recipe_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``browser_sites`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.browser_recipes import browser_recipe_grant_entries  # noqa: PLC0415

    return browser_recipe_grant_entries(permissions)


#: ``browser_recipes.BROWSER_RECIPE_GRANT_FAMILIES`` (``permissions.browserRecipes``
#: and the separate yes a watch recipe needs), named here so registering imports nothing.
register_permission_grants(
    ("browserRecipes", "browserRecipeWatch"), _browser_recipe_grant_entries, explicit_only=True
)


def _github_cli_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``browser_sites`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.github_cli_commands import github_cli_grant_entries  # noqa: PLC0415

    return github_cli_grant_entries(permissions)


#: ``github_cli_commands.GRANT_FAMILY`` (``permissions.githubCli``), named here so
#: registering it imports nothing. Explicit-only: a set stored before this host knew the
#: key approves no command, because the owner was never shown one.
register_permission_grants(("githubCli",), _github_cli_grant_entries, explicit_only=True)


def _crew_api_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``github_cli_commands`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.crew_api_grant import crew_api_grant_entries  # noqa: PLC0415

    return crew_api_grant_entries(permissions)


#: ``crew_api_grant.GRANT_FAMILY`` (``permissions.crewApi``). Explicit-only: a set stored
#: before this host knew the key approves no scope, because the owner was never shown one.
register_permission_grants(("crewApi",), _crew_api_grant_entries, explicit_only=True)


def _kas_session_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``browser_sites`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.kas_session_grant import kas_session_grant_entries  # noqa: PLC0415

    return kas_session_grant_entries(permissions)


#: ``kas_session_grant.GRANT_FAMILY`` (``permissions.kasSession``), named here so
#: registering it imports nothing. Explicit-only: a set stored before this host knew the
#: key approves no mode or setting, because the owner was never shown one.
register_permission_grants(("kasSession",), _kas_session_grant_entries, explicit_only=True)


def _workflows_grant_entries(permissions: Any) -> dict[str, list[str]]:
    # Deferred, like ``browser_sites`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.app_workflows import workflows_grant_entries  # noqa: PLC0415

    return workflows_grant_entries(permissions)


#: ``app_workflows.GRANT_FAMILY`` (``permissions.workflows``), named here so registering
#: it imports nothing. Explicit-only: a set stored before this host knew the key
#: approves no workflow, because the owner was never shown one.
register_permission_grants(("workflows",), _workflows_grant_entries, explicit_only=True)


def _frame_source_grant_entries(ui: Any) -> dict[str, list[str]]:
    # Deferred: ``frame_sources`` stays off the path an MCP server walks before its
    # tool list, which has a module budget (``test_mcp_listing_import_budget``).
    from kiro_crew.apps.frame_sources import frame_source_grant_entries  # noqa: PLC0415

    return frame_source_grant_entries(ui)


#: ``frame_sources.GRANT_FAMILY``, named here so registering it imports nothing.
register_ui_grants(("frameSources",), _frame_source_grant_entries, explicit_only=True)


def _agent_tool_grant_entries(manifest: Any) -> dict[str, list[str]]:
    # Deferred, like ``frame_sources`` above: off the MCP server's pre-list budget.
    from kiro_crew.apps.agent_tool_grants import agent_tool_grant_entries  # noqa: PLC0415

    return agent_tool_grant_entries(manifest)


#: ``agent_tool_grants.GRANT_FAMILY`` (the top-level ``agentTools`` block), named here
#: so registering it imports nothing.
register_manifest_grants(("agentTools",), _agent_tool_grant_entries, explicit_only=True)


def _owner_action_grant_entries(manifest: Any) -> dict[str, list[str]]:
    # Deferred, like ``agentTools`` above.
    from kiro_crew.apps.owner_actions_manifest import grant_entries  # noqa: PLC0415

    return grant_entries(manifest)


#: ``owner_actions_manifest.GRANT_FAMILY`` (the top-level ``ownerActions`` block). Explicit
#: only: a set stored before this family approves no owner action.
register_manifest_grants(("ownerActions",), _owner_action_grant_entries, explicit_only=True)


__all__ = [
    "EntriesFn",
    "explicit_only_grant_families",
    "grant_source",
    "point_grant_families",
    "register_manifest_grants",
    "register_permission_grants",
    "register_point_grants",
    "register_ui_grants",
]
