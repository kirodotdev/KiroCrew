"""``ctx.mcp_inventory``: the operator's MCP server and tool names, and a consent-checked probe.

An app that lets the person choose which of their MCP servers its agents may use has to
show those servers and their tools. The operator's ruling on that reach (D7, option A,
"declare, then grant by scope") is: read only the server names and tool names, never the
commands or environment variables; a probe needs the operator's consent; both shown at
install. So this seam (App Kit level 25):

* is a declared capability: ``permissions.mcpInventory`` as the literal ``true``, shown at
  the trust prompt and in the CLI's install summary. ``ctx.mcp_inventory`` is ``None``
  without it.
* is checked by the host on every call, never only when the context was built: the live
  manifest must still declare it, and the owner's enable must stand, read from the
  sandbox-sealed marker (``host_exec_grants.host_exec_granted``), not from
  ``installed.json``.
* answers :meth:`McpInventorySDK.servers` with names only. Each row is the server's name
  and the tool names the gateway's probe cache holds for it, built field by field from
  ``mcp_discovery.list_servers``; the command, arguments, environment, URL and headers
  are never read into the answer, so nothing in them can leak.
* runs :meth:`McpInventorySDK.probe` only under the consent the operator already gave
  that server. The server must be in the inventory, must not be switched off on its row,
  and must not be switched off in ANY MCP scope file, read strictly: a scope that is there
  but cannot be read or parsed, or holds a malformed server map, leaves the consent
  unknown, and the probe is refused. A refused probe starts nothing. An allowed one is
  the gateway's own ``mcp_discovery.probe_server``, held to one probe per process
  identity (``same_process_lock``) and one per server name, and answers the tool names
  and the probe's status, never the server's error text, which is the server's own
  output and can carry a credential.

Every call, allowed or refused, writes one Security Event Log row with the app as the
caller (``app:<name>``) and source ``app_context``, so a refusal is always a denial row.
Nothing here names an app, and nothing holds per-caller state: the one module set is the
server names being probed right now, the same for every caller, as core's own
whole-inventory probe keeps one.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: The manifest key under ``permissions`` that declares this capability.
PERMISSION = "mcpInventory"

#: ``refused`` when the live manifest does not declare ``permissions.mcpInventory``.
NOT_DECLARED = "not_declared"
#: ``refused`` when the owner's enable marker is absent, or the grant cannot be read.
NOT_ENABLED = "not_enabled"
#: ``refused`` when the gateway could not read its own MCP inventory.
INVENTORY_UNREADABLE = "inventory_unreadable"
#: ``refused`` for a probe name that is not a short non-empty string.
INVALID_NAME = "invalid_name"
#: ``refused`` when no server of the inventory has the name.
SERVER_NOT_FOUND = "server_not_found"
#: ``refused`` when the server is switched off on its row or in any MCP scope.
SERVER_DISABLED = "server_disabled"
#: ``refused`` when a scope that may switch the server off cannot be read.
CONSENT_UNKNOWN = "consent_unknown"
#: ``refused`` while a probe of the same server name is running.
PROBE_IN_PROGRESS = "probe_in_progress"
#: ``refused`` when the server's launch changed while the probe waited for its turn.
SERVER_CHANGED = "server_changed"

#: The longest server name a probe accepts.
MAX_SERVER_NAME_CHARS = 256

#: Server names being probed through this seam right now. Caller-agnostic, keyed by the
#: server, event-loop only.
_PROBING: set[str] = set()


@dataclass(frozen=True)
class McpServerNames:
    """One MCP server of the operator's inventory: its name and its tools' names."""

    name: str
    tools: tuple[str, ...] = ()


@dataclass(frozen=True)
class McpInventory:
    """What :meth:`McpInventorySDK.servers` answered; ``refused`` is ``""`` when it read."""

    servers: tuple[McpServerNames, ...] = ()
    refused: str = ""


@dataclass(frozen=True)
class McpProbe:
    """What :meth:`McpInventorySDK.probe` answered; ``refused`` is ``""`` when it ran.

    ``status`` is the probe's own word (``ok``, ``error``, ``needs_auth`` and the
    rest of ``mcp_discovery``'s statuses), never the server's error text.
    """

    name: str = ""
    tools: tuple[str, ...] = ()
    status: str = ""
    refused: str = ""


def _tool_names(tools: Any) -> tuple[str, ...]:
    """The non-empty string names in *tools*, as a server or the probe cache holds them."""
    if not isinstance(tools, Iterable) or isinstance(tools, (str, bytes)):
        return ()
    return tuple(t for t in tools if isinstance(t, str) and t)


def _audit(app_name: str, operation: str, outcome: str, *, resources: str, error: str) -> None:
    """One row for one decision, the app as the caller. Best effort, as admission's is."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"app:{app_name}",
            operation=operation,
            outcome=outcome,
            source="app_context",
            resources=resources,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the decision stands whether or not it is logged
        logger.debug("mcp inventory audit failed", exc_info=True)


def grant_refusal(app_name: str) -> str:
    """Why *app_name* may not use the inventory now, or ``""``. Blocking; fails closed.

    The live manifest first, then the owner's sealed enable marker, the order and the
    source ``ctx.refresh_agents`` reads.
    """
    try:
        from kiro_crew.apps import host_exec_grants
        from kiro_crew.apps.manager import get_app_manifest

        manifest = get_app_manifest(app_name)
        if manifest is None or getattr(manifest.permissions, PERMISSION, False) is not True:
            return NOT_DECLARED
        return "" if host_exec_grants.host_exec_granted(app_name) else NOT_ENABLED
    except Exception:  # noqa: BLE001 - an unreadable grant is no grant
        logger.warning("app %s: the MCP inventory grant could not be read", app_name)
        return NOT_ENABLED


def _inventory() -> list[Any]:
    """The gateway's own server rows. Blocking: it reads every MCP scope file."""
    from kiro_crew.mcp_discovery import list_servers

    return list(list_servers())


def _scope_server_maps() -> list[dict[str, Any]]:
    """Every MCP scope file's ``mcpServers`` map, or raise if any of them is unusable.

    The files discovery scans (``_mcp_json_paths`` and the edition's scopes), each read
    through the gateway's sensitive-path gate as discovery reads it. Unlike discovery,
    which skips a file it cannot read, a file that is there and cannot be read, does not
    parse as an object, or holds an ``mcpServers`` that is not an object raises: that file
    may hold the switch that turns the server off. An absent file and an absent
    ``mcpServers`` switch nothing off.
    """
    from kiro_crew import mcp_discovery
    from kiro_crew.hooks import safe_read_file
    from kiro_crew.user_json import loads_user_jsonc

    paths = [
        *mcp_discovery._mcp_json_paths(),
        *(p for p, _ in mcp_discovery._extra_scope_sources()),
    ]
    maps: list[dict[str, Any]] = []
    for path in paths:
        if not path.is_file():
            if path.exists() or path.is_symlink():
                raise OSError(f"{path.name} is not a regular file")
            continue
        data = loads_user_jsonc(safe_read_file(str(path), canonical_gate=True))
        if not isinstance(data, dict):
            raise ValueError(f"{path.name}: not a JSON object")
        servers = data.get("mcpServers")
        if servers is None:
            continue
        if not isinstance(servers, dict):
            raise ValueError(f"{path.name}: mcpServers is not an object")
        maps.append(servers)
    return maps


def consent_refusal(name: str, row: Any) -> str:
    """Why the operator's consent does not cover probing *row*, or ``""``. Blocking.

    The row's own switch first, then a switch in any scope file, matched by the raw key
    or by the slash-free alias discovery reports the row under, read with the gateway's
    fail-closed mute predicate. A scope that cannot be read, and an entry for the server
    that is not an object, are :data:`CONSENT_UNKNOWN`.
    """
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted
    from kiro_crew.mcp_utils import mcp_server_alias

    if getattr(row, "disabled", False):
        return SERVER_DISABLED
    try:
        maps = _scope_server_maps()
    except Exception as exc:  # noqa: BLE001 - unknown consent is no consent
        logger.warning(
            "MCP scope unreadable while checking %r for a probe: %s", name, type(exc).__name__
        )
        return CONSENT_UNKNOWN
    target = mcp_server_alias(name)
    for servers in maps:
        for key, spec in servers.items():
            if not isinstance(key, str) or (key != name and mcp_server_alias(key) != target):
                continue
            if not isinstance(spec, dict):
                return CONSENT_UNKNOWN
            if mcp_entry_is_muted(spec):
                return SERVER_DISABLED
    return ""


def _probe_plan(app_name: str, name: str) -> tuple[str, Any]:
    """The refusal for probing *name*, or ``("", row)``. Blocking."""
    refused = grant_refusal(app_name)
    if refused:
        return refused, None
    try:
        rows = _inventory()
    except Exception:  # noqa: BLE001 - an unreadable inventory names no server
        logger.warning("app %s: the MCP inventory could not be read", app_name, exc_info=True)
        return INVENTORY_UNREADABLE, None
    row = next((r for r in rows if getattr(r, "name", None) == name), None)
    if row is None:
        return SERVER_NOT_FOUND, None
    refused = consent_refusal(name, row)
    return (refused, None) if refused else ("", row)


class McpInventorySDK:
    """``ctx.mcp_inventory`` for one app, whose name the gateway gave its context."""

    def __init__(self, app_name: str) -> None:
        self._app = app_name

    def _servers_now(self) -> McpInventory:
        refused = grant_refusal(self._app)
        if not refused:
            try:
                rows = _inventory()
            except Exception:  # noqa: BLE001 - nothing read is nothing answered
                logger.warning("app %s: the MCP inventory could not be read", self._app)
                refused = INVENTORY_UNREADABLE
        if refused:
            _audit(self._app, "mcp_inventory_read", "denied", resources="", error=refused)
            return McpInventory(refused=refused)
        servers = tuple(
            McpServerNames(name=row.name, tools=_tool_names(getattr(row, "tools", ())))
            for row in rows
            if isinstance(getattr(row, "name", None), str) and row.name
        )
        _audit(
            self._app,
            "mcp_inventory_read",
            "allowed",
            resources=f"servers={len(servers)}",
            error="",
        )
        return McpInventory(servers=servers)

    async def servers(self) -> McpInventory:
        """Every MCP server the operator configured, as names and tool names only.

        The tool names are the ones the gateway's last probe of each server found; a
        server never probed answers none. ``refused`` is :data:`NOT_DECLARED`,
        :data:`NOT_ENABLED` or :data:`INVENTORY_UNREADABLE`, with no servers, when the
        read did not run. Reads every MCP scope file off the event loop.
        """
        return await asyncio.to_thread(self._servers_now)

    async def probe(self, name: str) -> McpProbe:
        """Start the server *name* the operator turned on and list its tools.

        Refused, starting nothing, when the app may not use the inventory now, when
        *name* is not a server of the inventory, when the server is switched off on its
        row or in any MCP scope file, when a scope file cannot be read
        (:data:`CONSENT_UNKNOWN`), or while a probe of the same name runs. Every check is
        made again once the probe holds ``same_process_lock``, so a grant or a consent
        withdrawn while it waited for another probe of the same launch refuses too, and
        a launch that changed meanwhile is :data:`SERVER_CHANGED`. An allowed probe is
        the gateway's own, so its answer also refreshes the tool names :meth:`servers`
        reports. Must be awaited on the gateway's event loop.
        """
        operation = "mcp_inventory_probe"
        if not isinstance(name, str) or not name.strip() or len(name) > MAX_SERVER_NAME_CHARS:
            _audit(self._app, operation, "denied", resources="", error=INVALID_NAME)
            return McpProbe(refused=INVALID_NAME)
        resources = f"server={name!r}"
        if name in _PROBING:
            _audit(self._app, operation, "denied", resources=resources, error=PROBE_IN_PROGRESS)
            return McpProbe(name=name, refused=PROBE_IN_PROGRESS)
        _PROBING.add(name)
        try:
            refused, row = await asyncio.to_thread(_probe_plan, self._app, name)
            if refused:
                _audit(self._app, operation, "denied", resources=resources, error=refused)
                return McpProbe(name=name, refused=refused)
            from kiro_crew import mcp_discovery

            try:
                async with mcp_discovery.same_process_lock(row):
                    # The wait for the lock can be as long as another probe of the
                    # same launch, and the grant or the consent may be withdrawn
                    # meanwhile, so both are read again, and the row with them,
                    # before anything starts.
                    refused, fresh = await asyncio.to_thread(_probe_plan, self._app, name)
                    if not refused and mcp_discovery._spawn_fingerprint(
                        fresh
                    ) != mcp_discovery._spawn_fingerprint(row):
                        refused = SERVER_CHANGED
                    if refused:
                        _audit(self._app, operation, "denied", resources=resources, error=refused)
                        return McpProbe(name=name, refused=refused)
                    probed = await mcp_discovery.probe_server(fresh)
            except Exception as exc:  # noqa: BLE001 - a failed probe answers, it does not raise
                logger.warning("app %s: probing %r failed: %s", self._app, name, type(exc).__name__)
                _audit(self._app, operation, "failed", resources=resources, error="probe_failed")
                return McpProbe(name=name, status="error")
        finally:
            _PROBING.discard(name)
        status = probed.status if isinstance(probed.status, str) else ""
        _audit(self._app, operation, "allowed", resources=f"{resources} status={status}", error="")
        return McpProbe(name=name, tools=_tool_names(probed.tools), status=status)


__all__ = [
    "CONSENT_UNKNOWN",
    "INVALID_NAME",
    "INVENTORY_UNREADABLE",
    "MAX_SERVER_NAME_CHARS",
    "NOT_DECLARED",
    "NOT_ENABLED",
    "PERMISSION",
    "PROBE_IN_PROGRESS",
    "SERVER_CHANGED",
    "SERVER_DISABLED",
    "SERVER_NOT_FOUND",
    "McpInventory",
    "McpInventorySDK",
    "McpProbe",
    "McpServerNames",
    "consent_refusal",
    "grant_refusal",
]
