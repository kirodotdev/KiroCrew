"""Mount ``kirocrew-work`` into a conductor-created chat whose agent lacks it.

The fourth session-level mount, beside a Bot's session control, crew panel and
goal tools (:mod:`kiro_crew.acp.member_goal_mount`): the server is added to ONE
session's servers, so the agent file is untouched and every other session on it
keeps its own tool set (rfc-dispatched-agent-worker-tools.md).

Every site decides from the spec its own start CONSUMED (the projection's parse,
which resolves a project-level and a package-named spec as the harness does) and
records the answer (:func:`kiro_crew.worker_tools.record_mount`). The tool policy,
the ledger routes and the ``[WORK ITEM]`` note read that record, so none of them
reopens a spec file or re-reads the setting.

* Array hosts (:data:`ACP_BACKENDS_MEMBER_PANEL` less KAS): one element from the
  member element writer, so it carries this session's identity. Asked on create
  and on load alike, since ``session/load`` re-initializes the servers.
* KAS: the projected spec declares the managed entry and the granted tool refs,
  and grants them in ``allowedTools`` (:func:`with_worker_tools`).

Nothing is mounted when the spec declares the server in any shape, withholds it
whole, or grants no tools through a ``tools`` list; a worker tool an
``excludedTools`` entry, a ``permissions`` deny or ``managedToolPolicy.exclude``
may reach is left out of the grant; when the server or one of its tools is switched off
(``disabled``, ``disabledTools``); or, on a host whose calls Crew's gate does not
see, when Crew does not own the permission surface. A spec that grants the server
one tool at a time keeps only the tools it names.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Collection

from kiro_crew import worker_tools
from kiro_crew.acp_backends import ACP_BACKEND_KAS, ACP_BACKENDS_MEMBER_PANEL
from kiro_crew.worker_tools import WORK_SERVER, WORKER_TOOLS

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger(__name__)

_CAPABILITY = "the worker tools"


def granted_tools(spec: Any) -> frozenset[str]:
    """The worker tools a spec allows Kiro Crew to inject, or an empty set.

    Asks the spec only (the mount site adds the session and the switch-offs). A spec
    grants tools only through a ``tools`` list naming at least one tool: an absent or
    malformed one, or one with no string entry, grants nothing here, as an explicit
    ``[]`` does (KAS's scalar ``"*"`` is read by :func:`with_worker_tools`). A per-tool deny removes only the
    worker tool it reaches; a deny of a conductor verb leaves both.
    """
    from kiro_crew.acp.default_crew_servers import withheld_whole
    from kiro_crew.agent_sdk.mcp_refs import per_tool_grants

    if not isinstance(spec, dict):
        return frozenset()
    listed = spec.get("tools")
    # A list with no tool name in it is the empty allowlist ``ToolsAllowlist`` reads.
    if not isinstance(listed, list) or not any(isinstance(t, str) and t for t in listed):
        return frozenset()
    servers = spec.get("mcpServers")
    if isinstance(servers, dict) and WORK_SERVER in servers:
        # The author's own entry, muted or not: its tools and grants stand.
        return frozenset()
    if withheld_whole(spec, [WORK_SERVER]):
        return frozenset()
    named = per_tool_grants(listed, WORK_SERVER)
    tools = WORKER_TOOLS if named is None else WORKER_TOOLS & named
    return frozenset(
        t for t in tools if not _managed_excludes(spec, t) and not _spec_denies(spec, t)
    )


def _spec_denies(spec: dict[str, Any], tool: str) -> bool:
    """Whether an ``excludedTools`` entry or a ``permissions`` deny rule of *spec* may
    reach ``@kirocrew-work/<tool>``, read as ``narrowed_per_tool`` reads them but for
    this one tool. A host that cannot refuse one tool of an injected server would run
    it, so a tool any of them may reach is not injected. A malformed list withholds."""
    from fnmatch import fnmatchcase

    ref = f"@{WORK_SERVER}/{tool}"
    excluded = spec.get("excludedTools")
    if excluded is not None and not isinstance(excluded, list):
        return True
    for entry in excluded or ():
        if isinstance(entry, str) and entry[:1] in ("@", "*", "?", "[") and fnmatchcase(ref, entry):
            return True
    permissions = spec.get("permissions")
    rules = permissions.get("rules") if isinstance(permissions, dict) else None
    for rule in rules if isinstance(rules, list) else ():
        if not isinstance(rule, dict) or rule.get("effect") != "deny":
            continue
        if rule.get("capability") not in ("mcp", "all"):
            continue
        match = rule.get("match")
        if not match:
            return True
        patterns = match if isinstance(match, list) else [match]
        if any(not isinstance(p, str) for p in patterns):
            return True
        # A pattern with no tool part names the whole server; one with a tool part
        # is matched against this tool (an ``exclude`` carve-out is not read, so a
        # rule is taken at its widest).
        if any(fnmatchcase(ref[1:] if "/" in p else WORK_SERVER, p) for p in patterns):
            return True
    return False


def _managed_excludes(spec: dict[str, Any], tool: str) -> bool:
    """Whether the spec's ``managedToolPolicy`` withholds *tool* of the server, by the
    dispatcher's own rules (``ToolPolicy.excludes``, ``sessions_parts.tool_policy``).

    A key that is present but of the wrong shape, ``null`` included, withholds every
    tool: the dispatcher refuses such a policy (or calls on its ``exclude``), so what
    the operator meant by it is unknown. So does an ``excludeServers`` naming the
    server, which the dispatcher answers as an empty ``include``.
    """
    from kiro_crew.mcp_shared_policy import ToolPolicy

    # The keys ``sessions_parts.tool_policy`` reads (``HONOUR_TOOL_REFS_KEY``,
    # ``EXCLUDE_SERVERS_KEY``), spelled here so this layer imports no handler module.
    honour_key, exclude_servers_key = "honourToolRefs", "excludeServers"

    if "managedToolPolicy" not in spec:
        return False
    policy = spec["managedToolPolicy"]
    if not isinstance(policy, dict):
        return True
    if honour_key in policy and not isinstance(policy[honour_key], bool):
        return True
    if exclude_servers_key in policy:
        withheld = policy[exclude_servers_key]
        if not isinstance(withheld, list) or not all(isinstance(n, str) and n for n in withheld):
            return True
        if WORK_SERVER in withheld:
            return True
    if "exclude" not in policy:
        return False
    written = policy["exclude"]
    if not isinstance(written, list) or not all(isinstance(e, str) for e in written):
        return True
    return ToolPolicy(frozenset(written), "").excludes(WORK_SERVER, tool)


def _decide(session_key: str | None, spec: Any) -> frozenset[str]:
    """The tools this start mounts: the spec's grant, for a selected session. Blocking."""
    tools = granted_tools(spec)
    if not tools or not worker_tools.selected(session_key):
        return frozenset()
    return tools


def _element(session_key: str, stub_token: str) -> dict[str, Any] | None:
    from kiro_crew.members import worker_tools_session_server

    entry = worker_tools_session_server(session_key, stub_token)
    if entry is None:
        logger.warning(
            "session %s: %s server unresolved -- this worker cannot report this session",
            session_key,
            WORK_SERVER,
        )
    return entry


def _with_entry(servers: list[dict[str, Any]], entry: dict[str, Any]) -> list[dict[str, Any]]:
    # ``_mounted`` has already left a session that carries the server alone.
    return [*servers, entry]


def _mounted(
    session_key: str, servers: list[dict[str, Any]], tools: frozenset[str], stub_token: str
) -> list[dict[str, Any]]:
    if any(e.get("name") == WORK_SERVER for e in servers):
        # The session already reaches the server another way: its own tools stand.
        worker_tools.forget_mount(session_key)
        return servers
    entry = _element(session_key, stub_token)
    if entry is None:
        worker_tools.forget_mount(session_key)
        return servers
    worker_tools.record_mount(session_key, tools)
    return _with_entry(servers, entry)


def append_worker_tools_server(
    client: AcpClient,
    servers: list[dict[str, Any]],
    spec: Any,
    restricted: Collection[str],
    disabled: Collection[str],
    disabled_tools: Collection[tuple[str, str]],
) -> list[dict[str, Any]]:
    """*servers* with ``kirocrew-work`` appended for a conductor-created chat, else *servers*.

    The client-composed sibling of :func:`mount_worker_tools`. *spec* is the agent
    spec the array was projected from. A per-tool restriction on the server
    (*restricted*, or a switched-off tool in *disabled_tools*, the projection's
    pairs) withholds the whole mount here, as it does on the runtime and KAS paths.
    A start on a backend outside the set records no mount. Blocking: it may read a
    binding file.
    """
    key = client._session_key or ""
    if client.backend == ACP_BACKEND_KAS:
        return servers
    if client.backend not in ACP_BACKENDS_MEMBER_PANEL:
        worker_tools.forget_mount(key)
        return servers
    tools = _decide(key, spec)
    if (
        not tools
        or WORK_SERVER in restricted
        or any(server == WORK_SERVER for server, _tool in disabled_tools)
        or client._member_mount_withheld(WORK_SERVER, _CAPABILITY, restricted, disabled)
    ):
        worker_tools.forget_mount(key)
        return servers
    return _mounted(key, servers, tools, client._stub_session_token)


def _resolve_spec(agent_name: str, session_work_dir: Any) -> dict[str, Any] | None:
    """The spec a start of *agent_name* in *session_work_dir* runs, when the composition
    carries none of its own: the session's project folder first, then the user's agents
    directory. Blocking.

    shortcut: by file name only. Every runtime-served host in the set has a mirror,
    whose parse (declared names included) is passed as *spec*; resolve by declared
    name here too if a mirror-less host joins the set.
    """
    from kiro_crew.member_mate_tools import _read_template

    if not agent_name:
        return None
    return _read_template(agent_name, "", session_work_dir or None)


async def mount_worker_tools(
    runtime: AcpRuntime,
    mcp_servers: list[dict[str, Any]],
    *,
    session_key: str,
    agent_name: str,
    session_work_dir: Any,
    stub_token: str,
    spec: Any = None,
    permission_surface_owned: bool = False,
) -> list[dict[str, Any]]:
    """The runtime-composed sibling of :func:`append_worker_tools_server`.

    *spec* is the spec this start consumed (the mirror's parse), read again only when
    the composition carries none. *permission_surface_owned* is the same answer the
    mirror was given: on a host whose calls Crew's gate does not see, a surface Crew
    does not own mounts nothing, as the client path refuses it.
    """
    # A comparison first, so a backend outside the set gains no suspension point.
    if not session_key or runtime.acp_backend == ACP_BACKEND_KAS:
        return mcp_servers
    if runtime.acp_backend not in ACP_BACKENDS_MEMBER_PANEL:
        # This start mounts nothing, so an earlier start's record must not stand.
        worker_tools.forget_mount(session_key)
        return mcp_servers
    from kiro_crew import acp_tool_gate
    from kiro_crew.acp.runtime_session_setup import _disable_check_scope
    from kiro_crew.acp.session_mcp import session_mcp_disabled_tools, session_mcp_server_is_disabled

    if not await asyncio.to_thread(worker_tools.enabled):
        worker_tools.forget_mount(session_key)
        return mcp_servers
    if spec is None:
        spec = await asyncio.to_thread(_resolve_spec, agent_name, session_work_dir)
    tools = await asyncio.to_thread(_decide, session_key, spec)
    if not tools:
        worker_tools.forget_mount(session_key)
        return mcp_servers
    if not acp_tool_gate.is_enforced(runtime.acp_backend) and not permission_surface_owned:
        logger.warning(
            "session %s: permission surface not Crew-owned -- %s are not mounted",
            session_key,
            _CAPABILITY,
        )
        worker_tools.forget_mount(session_key)
        return mcp_servers
    scope = _disable_check_scope(runtime.acp_backend, session_work_dir)
    disabled = await asyncio.to_thread(
        session_mcp_server_is_disabled, WORK_SERVER, agent_name, work_dir=scope
    )
    narrowed = await asyncio.to_thread(session_mcp_disabled_tools, agent_name, work_dir=scope)
    if disabled or any(server == WORK_SERVER for server, _tool in narrowed):
        logger.warning(
            "session %s: %s or one of its tools is switched off, so %s are not mounted",
            session_key,
            WORK_SERVER,
            _CAPABILITY,
        )
        worker_tools.forget_mount(session_key)
        return mcp_servers
    return await asyncio.to_thread(_mounted, session_key, mcp_servers, tools, stub_token)


def _settings_switch_off(work_dir: Any) -> bool:
    """Whether an ``mcp.json`` file KAS reads for *work_dir* (the workspace's included)
    switches ``kirocrew-work`` or one of its tools off. Blocking.

    Fails closed: a file that cannot be read reads as a switch-off, as the mount would
    otherwise replace an entry nobody could check.
    """
    from kiro_crew.acp.kas_settings_mcp import settings_file_servers
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    try:
        servers, complete = settings_file_servers(work_dir)
    except Exception:
        logger.debug("worker tools: mcp.json settings unreadable", exc_info=True)
        return True
    entry = servers.get(WORK_SERVER)
    if not complete:
        return True
    return isinstance(entry, dict) and (
        mcp_entry_is_muted(entry) or bool(entry.get("disabledTools"))
    )


def _permissions_with_grant(permissions: Any, refs: tuple[str, ...]) -> dict[str, Any] | None:
    """*permissions* with an ``allow`` rule for *refs*, or ``None`` when KAS would not
    relay that rule: a block beside a ``policies`` bundle, or one KAS refuses whole
    (which must stay refused, never be repaired into an accepted one). Blocking."""
    from kiro_crew.acp.kas_permissions import projection_accepts, projection_dropped_rules

    if permissions is not None and not isinstance(permissions, dict):
        return None
    block = permissions or {}
    rules = block.get("rules", [])
    if not isinstance(rules, list) or block.get("policies"):
        return None
    if permissions is not None and not projection_accepts(permissions):
        return None
    rule = {"capability": "mcp", "match": [r[1:] for r in refs], "effect": "allow"}
    candidate = {**block, "rules": [*rules, rule]}
    # The parser itself says whether the added rule travels: it names every rule it
    # leaves out alone, so a new way to drop one cannot pass here unseen.
    if not projection_accepts(candidate) or len(rules) in projection_dropped_rules(candidate):
        return None
    return candidate


def _relays_allows(permissions: Any) -> bool:
    """Whether KAS relays *permissions*'s ``allow`` rules: a block it accepts, with no
    ``policies`` bundle beside them. An added ``allowedTools`` list would drop those
    it could derive itself. Blocking."""
    from kiro_crew.acp.kas_permissions import projection_accepts

    return (
        isinstance(permissions, dict)
        and not permissions.get("policies")
        and projection_accepts(permissions)
    )


def with_worker_tools(
    spec: dict[str, Any], agent: str, session_key: str, *, work_dir: Any = None
) -> dict[str, Any]:
    """*spec*, projected for KAS, with ``kirocrew-work`` mounted and granted, or *spec*.

    A new dict: the caller's spec, and the file it came from, are never written. Only
    the granted worker tools are referenced and granted; the session's tool policy
    narrows the server to them as well. A ``disabled`` or ``disabledTools`` switch-off
    on the server, in the spec, the global settings or the ``mcp.json`` files KAS
    reads for *work_dir* (the session's folder), withholds the mount and the grant
    together. Blocking: called from the KAS harness's off-loop build.
    """
    # KAS reads a scalar ``"*"`` as every tool (``kas_subagent_targets``), as the
    # array hosts' list readers read ``["*"]``.
    asked = {**spec, "tools": ["*"]} if spec.get("tools") == "*" else spec
    tools = _decide(session_key, asked)
    if not tools:
        worker_tools.forget_mount(session_key)
        return spec
    from kiro_crew.acp.session_mcp import session_mcp_disabled_tools, session_mcp_server_is_disabled
    from kiro_crew.agent import managed_mcp_spec_entry
    from kiro_crew.mcp_cleanup import mcp_server_muted_in_any_store

    if (
        session_mcp_server_is_disabled(WORK_SERVER, agent)
        or mcp_server_muted_in_any_store(WORK_SERVER)
        or any(server == WORK_SERVER for server, _tool in session_mcp_disabled_tools(agent))
        or _settings_switch_off(work_dir)
    ):
        logger.warning(
            "session %s: %s is switched off, so %s are not mounted",
            session_key,
            WORK_SERVER,
            _CAPABILITY,
        )
        worker_tools.forget_mount(session_key)
        return spec
    entry = managed_mcp_spec_entry(WORK_SERVER, include_opt_in=True)
    if not isinstance(entry, dict):
        worker_tools.forget_mount(session_key)
        return spec
    refs = worker_tools.worker_tool_refs(tools)
    servers = spec.get("mcpServers")
    out = {
        **spec,
        "mcpServers": {**(servers if isinstance(servers, dict) else {}), WORK_SERVER: entry},
    }
    listed = spec.get("tools")
    # KAS reads an absent ``tools`` as no tools and the projection fails closed on one,
    # so only a list is widened; ``"*"`` already covers the server.
    if isinstance(listed, list) and "*" not in listed:
        out["tools"] = [*listed, *(r for r in refs if r not in listed)]
    # The grant (decision 5), through the channel the spec already uses so no
    # authored grant is lost: an ``allowedTools`` list the author wrote is widened;
    # without one, an ``allow`` rule joins a ``permissions`` block that carries it (an
    # added list would make the author's derivable ``permissions`` and ``toolsSettings``
    # allows give way to it). A block that cannot carry it -- one beside a ``policies``
    # bundle, which leaves out every allow next to it, or one KAS refuses whole -- holds
    # no authored allow either, so a list of the refs alone loses nothing unless
    # ``toolsSettings`` grants something; then no grant is added and the tools ask.
    # KAS's permission merge holds every grant under the governance ceiling.
    allowed = spec.get("allowedTools")
    if isinstance(allowed, list):
        out["allowedTools"] = [*allowed, *(g for g in refs if g not in allowed)]
    elif allowed is None:
        permissions = spec.get("permissions")
        carried = _permissions_with_grant(permissions, refs)
        if carried is not None:
            out["permissions"] = carried
        elif not _relays_allows(permissions) and not spec.get("toolsSettings"):
            out["allowedTools"] = list(refs)
        else:
            logger.warning(
                "session %s: %s are mounted without a grant: the spec's permissions "
                "block cannot carry one and an allowedTools list would drop the "
                "spec's other grants",
                session_key,
                _CAPABILITY,
            )
    worker_tools.record_mount(session_key, tools)
    return out
