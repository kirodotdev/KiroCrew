"""A crewmate worker session's spec on the mirrored hosts' session MCP projection.

Split out of :mod:`kiro_crew.acp.session_mcp`, which imports it back under the
same name: a crewmate's worker runs a spec built per session from its crewmate's
file, and this is where the array-backed hosts read it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _crewmate_worker_spec(
    agent: str | None,
    spec: dict[str, Any] | None,
    session_key: str,
    *,
    tool_limits_honoured: bool = False,
    spec_policy_honoured: bool = False,
    mcp_tool_limits_honoured: bool = False,
    native_tool_limits_honoured: bool = False,
    mounted: bool | None = None,
    side_turn_confined: bool = False,
) -> dict[str, Any] | None:
    """*spec*, or for a crewmate's worker session the worker spec it runs on.

    The on-disk ``kirocrew-mate-worker`` is the base every crewmate's worker shares;
    the session's own worker is that base plus its crewmate's file
    (``mate_worker.worker_session_spec``, read from the session's execution record,
    the seam KAS's projection reads too). Every later read below is of THIS spec, so
    the array, the withhold set and the per-tool restrictions are the worker's own.
    Any other agent, or no session key, keeps *spec*. A worker session whose base
    is absent or unreadable raises :class:`~kiro_crew.mate_worker.WorkerKitUnreadable`
    (fail closed, as KAS's projection does) rather than run without its kit. On a
    host that does not honour single-tool limits (*tool_limits_honoured* False, the
    default), a crewmate file that sets any refuses with
    ``capability_tool_limits_unsupported``, judged on the read this spec is built from;
    one that honours the MCP half (*mcp_tool_limits_honoured*) refuses only a limit
    no MCP deny carries (``mate_worker.uncarried_tool_limits_of``), and one that also
    honours native-tool excludes (*native_tool_limits_honoured*) refuses only a native
    entry its built-in table does not cover.
    On a host that applies no ``hooks``, ``permissions`` or ``toolsSettings``
    (*spec_policy_honoured* False, the default), a crewmate file that sets any
    refuses the worker, naming them.
    *mounted* is whether this session's start mounts session control, handed down
    to the seam so the conducting kit follows that start; ``None`` reads the switch.
    A side or thread turn on a worker chat (``mate_worker._side_turn_parent_key``)
    takes its parent's kit here only with *side_turn_confined*: its launch holds it to
    the read built-ins with no MCP server (a claude Side Chat, ``side_read_only``). Any
    other launch is refused, because the array built here would mount the Bot's
    servers on a session whose gate is ``REJECT_ALL``, and codex runs a third-party
    server's ``readOnlyHint`` tools without asking that gate.
    """
    from kiro_crew.mate_worker import (
        MATE_WORKER_AGENT,
        WorkerKitUnreadable,
        _side_turn_parent_key,
        worker_session_spec,
    )

    if agent != MATE_WORKER_AGENT or not session_key:
        return spec
    if not isinstance(spec, dict):
        raise WorkerKitUnreadable(
            f"worker session {session_key}: the worker base spec {MATE_WORKER_AGENT!r} is "
            f"missing or unreadable, so the worker would run without its kit"
        )
    if not side_turn_confined and _side_turn_parent_key(session_key):
        raise WorkerKitUnreadable(
            f"worker session {session_key}: a side or thread turn whose launch does not "
            f"confine it to reads gets no Bot kit, so its parent's servers stay unmounted"
        )
    return worker_session_spec(
        dict(spec),
        session_key,
        refuse_tool_limits=not tool_limits_honoured,
        refuse_spec_policy=not spec_policy_honoured,
        mcp_tool_limits_carried=mcp_tool_limits_honoured,
        native_tool_limits_carried=native_tool_limits_honoured,
        mounted=mounted,
    )


def crewmate_worker_switch_off_spec(
    agent: str | None, spec: dict[str, Any] | None, session_key: str
) -> dict[str, Any] | None:
    """*spec*, or for a crewmate's worker session the spec built for it, read for switch-offs.

    :func:`_crewmate_worker_spec` builds the worker base plus its Bot's file, which is
    the spec that session's composition reads a whole-server ``disabled`` from, so a
    server the Bot's file switches off reads as off here too. Built with no limit
    refused and no conducting kit (``mounted=False``): neither changes a switch-off.
    Any other agent or no key keeps *spec*, and so does a worker whose spec cannot be
    built: its start is refused where that spec is projected, and an unreadable
    source switches nothing off. Blocking.
    """
    if not session_key:
        return spec
    try:
        return _crewmate_worker_spec(
            agent,
            spec,
            session_key,
            tool_limits_honoured=True,
            spec_policy_honoured=True,
            mounted=False,
        )
    except Exception:  # noqa: BLE001 - an unreadable source switches nothing off
        return spec


def _crewmate_conductor_spec(
    agent: str | None, spec: dict[str, Any] | None, session_key: str
) -> dict[str, Any] | None:
    """*spec*, or for a Bot's own chat the conductor spec built for that session.

    The sibling of :func:`_crewmate_worker_spec`: the on-disk
    ``kirocrew-mate-conductor`` is the base every Bot's chat shares, and the session's
    own chat is that base plus the app servers its owner turned on for THIS Bot
    (``bot_chat_app_tools.conductor_session_spec``; nothing with its preview off) and
    the channel servers granted to it (``channel_host.bot_grant``). A Bot's own chat
    on any other agent but the worker's gets its channel servers alone
    (``bot_grant.granted_chat_spec``), since the app servers' decision covers the
    conductor only. No session key or no spec keeps *spec*. Never narrows.
    """
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT

    if agent == MATE_WORKER_AGENT or not session_key or not isinstance(spec, dict):
        return spec
    from kiro_crew.channel_host.bot_grant import bot_chat_spec, granted_chat_spec

    if agent == MATE_CONDUCTOR_AGENT:
        return bot_chat_spec(spec, session_key)
    return granted_chat_spec(spec, session_key)


def crewmate_worker_deny_rules(
    agent: str | None,
    *,
    work_dir: str | Path | None,
    session_key: str,
    backend: str,
    side_turn_confined: bool = False,
) -> list[str] | None:
    """The ``permissions.deny`` rules a crewmate worker's claude settings carry.

    ``None`` for any session but a crewmate's worker, which keeps
    :func:`~kiro_crew.acp.session_mcp.session_mcp_deny_rules`, the spec read by name.
    A worker's limits live in the spec built for its session, not in the base on
    disk, so its rules come from :func:`~kiro_crew.acp.session_mcp.session_mcp_projection`
    keyed by *session_key*, the read the session's array is built from (see
    :func:`worker_deny_rules`). A worker whose limits *backend* cannot carry is
    refused there (``capability_tool_limits_unsupported``), and an unreadable kit
    raises :class:`~kiro_crew.mate_worker.WorkerKitUnreadable`, so the seed never
    writes a worker's settings without its limits. *side_turn_confined* is the
    session's ``side_read_only`` (:func:`_crewmate_worker_spec`). Blocking.
    """
    from kiro_crew.acp import session_mcp
    from kiro_crew.agent_sdk.backends import (
        ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS,
        ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS,
        ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS,
    )
    from kiro_crew.bot_chat_app_tools import carries_app_tools
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT

    # A Bot's own chat too: its spec is the shared conductor plus the app servers
    # mounted for THIS session (``bot_chat_app_tools``), whose switched-off tools the
    # base on disk does not name.
    if agent not in (MATE_WORKER_AGENT, MATE_CONDUCTOR_AGENT) or not session_key:
        return None
    projection = session_mcp.session_mcp_projection(
        agent,
        work_dir=work_dir,
        session_key=session_key,
        worker_tool_limits_honoured=backend in ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS,
        worker_mcp_tool_limits_honoured=backend in ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS,
        worker_native_tool_limits_honoured=backend in ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS,
        bot_app_tools_carried=carries_app_tools(agent, session_key, backend),
        side_turn_confined=side_turn_confined,
    )
    return worker_deny_rules(projection.disabled_tools, projection.agent_spec)


def worker_deny_rules(
    disabled_tools: frozenset[tuple[str, str]], spec: dict[str, Any] | None
) -> list[str]:
    """Claude deny rules for a worker spec's MCP limits, sorted and de-duplicated.

    Each ``(server, tool)`` its entries and the global settings switch off
    (*disabled_tools*), plus each ``@server/tool`` in its ``excludedTools`` (where
    the merge writes the crewmate file's limits and the dashboard's switches,
    ``mate_worker.merge_worker_spec``) and each whole ``@server``. Spelled as Claude
    Code names the tool (``claude_mcp_names``). A native or wildcard entry is not a
    rule: the session's ``tools`` list withholds a native tool
    (``claude_worker_tools.claude_worker_builtin_tools``), and a worker whose crewmate
    file sets any other is refused before this is read.
    """
    from kiro_crew.acp.claude_mcp_names import claude_mcp_server_rule, claude_mcp_tool_name
    from kiro_crew.mate_worker import uncarried_tool_limits_of

    rules = {claude_mcp_tool_name(server, tool) for server, tool in disabled_tools}
    excluded = spec.get("excludedTools") if isinstance(spec, dict) else None
    uncarried = set(uncarried_tool_limits_of(spec)) if isinstance(spec, dict) else set()
    for raw in excluded if isinstance(excluded, list) else []:
        # Trimmed exactly as ``uncarried_tool_limits_of`` trims it, so an entry it
        # counts as carried is always the rule written here.
        ref = raw.strip() if isinstance(raw, str) else ""
        if not ref.startswith("@") or ref in uncarried:
            continue
        server, _, tool = (part.strip() for part in ref[1:].partition("/"))
        rules.add(claude_mcp_tool_name(server, tool) if tool else claude_mcp_server_rule(server))
    return sorted(rules)


def worker_array_outruns_seed(in_force: Any, spec: dict[str, Any] | None) -> bool:
    """Whether a worker's array spec *spec* needs a deny rule its settings lack.

    The seed and the array each read the worker's spec, one after the other, so a
    crewmate file narrowed between the two reads, or a re-seed that was declined,
    would mount a server whose deny is not in what the session ships. *in_force* is
    those settings as Claude Code will read them (the inline settings, or the
    ``settings.local.json`` on disk); every rule *spec* asks for must be in its
    ``permissions.deny``. A wider spec needs nothing new and passes.
    """
    from kiro_crew.acp.session_mcp import session_mcp_disabled_tools

    if not isinstance(spec, dict):
        return False
    perms = in_force.get("permissions") if isinstance(in_force, dict) else None
    deny = perms.get("deny") if isinstance(perms, dict) else None
    shipped = {rule for rule in deny if isinstance(rule, str)} if isinstance(deny, list) else set()
    wanted = worker_deny_rules(session_mcp_disabled_tools(None, spec=spec), spec)
    return not set(wanted) <= shipped
