"""Carry the active agent's managed MCP servers in a KAS session's own ``mcpServers`` array.

:func:`hoist_servers_for_session` moves Crew's managed (and builtin app) declarations
of the ACTIVE agent out of its projected ``customAgents`` entry into the session-level
array, stamps each with the session's identity token on a re-derived managed launch,
and puts Crew's own servers first. On an engine that reads their start budget there,
the agent's own stdio servers move too, so KAS starts each once. Its docstring says
what is hoisted and why.

:mod:`kiro_crew.acp.kas_agents` imports every name back and serves this module as an
owner of its mirror (:mod:`kiro_crew._facade_mirror`), so it stays the import path and
the patch surface callers and tests use. Logs under that module's logger.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from kiro_crew.acp.kas_agents_mcp_servers import MANAGED_MCP_SERVER_NAMES
from kiro_crew.acp.kas_app_identity import TOKENED_ENV_KEYS_KEPT as _TOKENED_ENV_KEYS_KEPT
from kiro_crew.acp.kas_app_identity import tokened_app_element, without_noop_restrictions
from kiro_crew.acp.kas_legacy_negotiation import _pin_legacy_negotiation
from kiro_crew.acp.kas_settings_mcp import (
    CREW_SETTINGS_MCP_KEY,
    KAS_MAX_MCP_TIMEOUT_MS,
    KIRO_CLI_MCP_TIMEOUT_MS,
    _with_timeout,
    excluded_whole,
)
from kiro_crew.acp.kas_tool_limits import with_switched_off_tools
from kiro_crew.acp.mcp_mount_check import stub_server
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_cleanup import mcp_entry_is_registry_governed

logger = logging.getLogger("kiro_crew.acp.kas_agents")


#: The keys a projected stdio declaration may carry and still be reproduced
#: exactly by :func:`kiro_crew.acp.session_mcp.acp_server_element`. Anything
#: else on a managed entry is a user customization the hoisted element does not
#: reproduce -- ``timeout``, for one. Crew's own local launch is hoisted anyway
#: with those keys dropped and named in one log line: left in the block it
#: would get no session token and refuse every call. An app entry carrying one
#: stays in the block. ``disabledTools`` never reaches here: the projection carries it in the
#: agent's ``excludedTools`` and drops it from the entry. ``disabled`` is absent from that list of
#: examples for a reason worth stating: a disabled entry never reaches this
#: function, because :func:`_project_mcp_servers` declines to declare it at all.
_HOISTABLE_ENTRY_KEYS = frozenset({"command", "args", "env", "type"})

#: The keys a user-declared stdio entry may carry and still move: the element's own,
#: plus those its ``_meta.kiro`` carries (``timeout`` in either spelling,
#: ``versionNegotiation`` and ``waitForReady``, :func:`_user_element`).
_USER_HOISTABLE_ENTRY_KEYS = _HOISTABLE_ENTRY_KEYS | {
    "timeout",
    "timeoutMs",
    "versionNegotiation",
    "waitForReady",
}
#: KAS's ``versionNegotiation`` values; anything else keeps the entry in the block.
_NEGOTIATIONS = frozenset({"auto", "legacy"})


#: Crew's servers with the longest tool lists (43 and 89 tools), started last of Crew's
#: own, in this order. KAS builds a wrapper per tool on its one thread as each server
#: connects, and starts the next server and asks the next ``tools/list`` only once that
#: thread is free. Started first, these two held the rest of the session's servers
#: behind that work: with them last, a 7-server Bot chat on KAS 0.66.157 got its last
#: ``tools/list`` about 200 ms sooner and the engine's last wrapper about 450 ms sooner.
_STARTED_LAST = ("kirocrew-dashboard", "kirocrew-core")


def _managed_first(servers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*servers* with Crew's own entries first, then the waited ones, then the rest,
    the pooled broker stubs last, each group in its order.

    KAS starts a session's servers in array order, a few at a time, and a server
    that never answers ``initialize`` holds its place until the engine gives up on
    it. Session start waits for Crew's servers (``wait_mcp_ready``), so behind slow
    user servers they would delay the first prompt for nothing. A server whose
    ``_meta.kiro`` sets ``waitForReady`` comes next: KAS holds ``session/new`` and
    each prompt until it has connected, for at most its ``timeout``. A stub waits on
    the gateway's pooled backend, which may be slow to start, so it goes behind every
    server KAS launches itself. Within Crew's own, :data:`_STARTED_LAST` go last.
    Only the start order moves: the same entries are sent.
    """

    def rank(element: Any) -> tuple[int, int]:
        if not isinstance(element, dict):
            return 2, 0
        # The same ownership test as _pin_legacy_negotiation: a same-named entry
        # with no command (a remote server) is not Crew's launch.
        name = element.get("name")
        if name in MANAGED_MCP_SERVER_NAMES and element.get("command"):
            return 0, _STARTED_LAST.index(name) + 1 if name in _STARTED_LAST else 0
        if _waited(element):
            return 1, 0
        return (3 if stub_server(element) else 2), 0

    if runtime_fabric_on():
        from kiro_crew.acp.kas_legacy_negotiation_fabric import front_rank  # noqa: PLC0415

        return sorted(servers, key=lambda e: front_rank(e, _STARTED_LAST) or rank(e))
    return sorted(servers, key=rank)


def _waited(element: Mapping[str, Any]) -> bool:
    """Whether session-level *element* asks KAS to hold each prompt until it connects."""
    meta = element.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    return isinstance(kiro, dict) and kiro.get("waitForReady") is True


def hoist_servers_for_session(
    custom_agents: list[dict[str, Any]] | None,
    agent_id: str,
    session_servers: list[dict[str, Any]],
    session_token: str = "",
    *,
    managed_entries: Mapping[str, Any] | None = None,
    app_launches: Mapping[str, Mapping[str, Any]] | None = None,
    user_servers: bool = False,
    registry_pointers: bool = False,
    _waited_only: bool = False,
) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]]]:
    """Carry the ACTIVE agent's servers for this session in the session-level array.

    With *registry_pointers* (``kas_registry_loopback.harness_marks_pointers``: this
    gateway serves the loopback site an MCP registry's catalog points at) Crew's own
    local launches move even though their block entries carry the registry marker.
    Left in the block the engine resolves them against the catalog all the same,
    but nothing records the session for the site, which then refuses the engine.

    *app_launches* (from :func:`kas_app_identity.resolve_app_identity_launches`)
    names the builtin app servers that run Crew's own code. Each is hoisted like a
    managed server and, with a token, relaunched from its shipped manifest launch
    and stamped (:func:`kas_app_identity.tokened_app_element`).

    Managed declarations always move. With *user_servers*
    (:func:`kas_engine_features.engine_reads_session_mcp_timeout`: the engine reads
    a session-level element's ``_meta.kiro.timeout``) the active agent's own stdio
    servers move too, on ``session/new`` and ``session/load`` alike, each with
    ``versionNegotiation`` ``legacy`` unless its entry names ``auto``. KAS ignores
    that key in the block and probes every block server with ``server/discover``
    first, so a server that speaks only the classic ``initialize`` is started,
    killed and started again; ``legacy`` starts it once, as kiro-cli does. Each
    also carries the connect ``timeout`` the block would give it
    (:func:`_user_element`). Without *user_servers* they stay in the block, where
    KAS reads their ``timeout``: an engine that ignores it in ``_meta.kiro`` would
    give them 60 s. The runtime passes it ``False`` on a remote workspace, whose
    ``"*"`` grant becomes the servers this array carries
    (``runtime_remote_workspace``): a moved server would gain that grant.

    Captured released kiro-cli 2.18.0 honours a session-level ``mcpServers``
    entry over a same-named global or workspace ``mcp.json`` server on
    ``session/new`` and ``session/load`` alike. The array stamps no status
    provenance. The
    retained 2.20.0 capture proves a session-level injection reports
    ``origin: client`` and reaches readiness; its same-name collision behaviour
    was not probed. The session-level array is therefore the one declaration site
    whose connected report is positively the session's own on both, and Crew's
    managed servers -- the ones whose env carries this session's key -- belong
    there rather than in the block, exactly as the member dispatch server already
    travels.

    Pure and non-mutating: returns a new agents list (the active descriptor
    shallow-copied with the hoisted names removed from ``mcpServers``, and each
    other descriptor with a moved user server excluded, below) and a new
    array (Crew's own servers first, then every waited one, then the caller's
    other entries, then the other hoisted elements by name). The
    entries hoisted are the ALREADY projected ones -- credential fields withheld,
    ``autoApprove`` dropped, ``KIROCREW_PORT``/``KIROCREW_SESSION_KEY`` applied
    -- so no spec is re-read and the source snapshot is untouched.

    What is NOT hoisted, each deliberately:

    * a name the caller's array already carries -- a broker stub or the member
      dispatch entry is authoritative and a name must appear once;
    * a user server another agent of the batch declares, or a global or
      workspace ``mcp.json`` file names (the stamp's ``fileServers``; with no
      stamp, none moves) -- a session-level element outranks both, and the block
      entry keeps today's answer for that name;
    * a user entry with a key outside :data:`_USER_HOISTABLE_ENTRY_KEYS` (a no-op
      ``disabled: false`` or ``disabledTools: []`` aside), a ``versionNegotiation``
      KAS does not know, or a ``${NAME}`` reference in its ``env`` -- KAS expands
      one only in the block and passes a session-level element's env verbatim;
    * every other user server of an agent whose block sets ``waitForReady`` on
      one of its servers, unless every server of that block moves -- the waited
      one travels second either way, after Crew's own, with ``waitForReady`` in
      its ``_meta.kiro``. A moved server would connect ahead of a waited one left
      in the block when the session starts in the start agent (the array first).
      A waited server that can move still does when the session starts in the
      start agent: left in the block it would start behind every pooled broker
      stub of the array. Where the session starts in the agent itself (one that
      mounts the engine's sub-agent tool, a full batch) none moves, as the block
      is queued first and the waited server leads it. A ``session/load`` no
      person waits on resumes in the agent itself too, so there the servers left
      in the block and Crew's own start ahead of the moved waited one
      (``kas_start_agent``). The block is sent with its waited servers first;
    * an inactive agent's block -- it must not widen the active session's tool
      surface or carry another identity's key. The session-level array reaches
      every agent of the batch, so each other agent's ``excludedTools`` gets
      ``@<server>`` for every user server moved there, as it never saw it in the
      active agent's block. A sub-agent the engine runs from its own roster is no
      entry of the batch and reaches the array with its own tool list, so a user
      server moves only when the active agent reaches it whole or holds back
      only named tools of it (:func:`_held_back_tools`, a ``disabledTools`` the
      projection turned into ``@<name>/<tool>``); those travel in the element's
      ``_meta.kiro.disabledTools``, which KAS applies for every agent, so a tool
      the agent holds back does not reach a sub-agent either;
    * an entry with a ``type`` other than ``stdio`` or no usable command -- a
      registry marker or a malformed entry keeps the block path, where it is
      honoured;
    * an app entry with a key outside :data:`_HOISTABLE_ENTRY_KEYS`.

    With a *session_token*, a managed local launch with a key outside
    :data:`_HOISTABLE_ENTRY_KEYS` (``timeout``, ``cwd``) IS hoisted, with those keys dropped and named in one
    info line. The hoisted element does not reproduce them: a user ``timeout``
    gives way to the 120 s :func:`_pin_legacy_negotiation` sets on every managed
    element. Keeping the entry in the block instead kept
    the key but cost the session token, and ``kirocrew-core`` then refused every
    call as ``identity_unattested`` -- a trade no user asked for. The token
    still reaches only the re-derived managed launch (below).

    A managed entry kept in the block still launches the managed
    invocation: its ``command`` and ``args`` come from *managed_entries*
    (:func:`~kiro_crew.agent.with_managed_launch`) and every other key stays as
    projected, so a user spec copied from ``kirocrew.json`` does not start the
    payload an upgrade has since removed. It gets no session token.

    *session_token* is this session's signed identity token, and every hoisted
    managed and app element carries it (``KIROCREW_STUB_SESSION_TOKEN``). The
    runtime stamps the token onto its session-level array BEFORE this hoist runs,
    so the elements added here would otherwise be the only managed servers
    launched without it: each one reads the session's tool policy behind an
    attestation, and without the token ``kirocrew-core`` comes up
    present-but-unusable, refusing every call as ``identity_unattested``. Only
    those elements receive it -- a caller entry already carries its own identity,
    and a user server, hoisted or not, is not Crew's to hand a session credential.
    Empty leaves the elements as projected.

    A tokened element never launches what the spec says. KAS spawns the hoisted
    element itself, so ``gatewayd._spawns_own_control_plane`` -- the check that
    refuses the token to any binary that is not the managed one -- never sees it,
    and a hand-edited spec naming another program ``kirocrew-core`` would
    otherwise be handed this session's identity. So the launch is re-derived from
    :func:`~kiro_crew.agent.managed_mcp_spec_entry` (``include_opt_in=True``, the
    form the daemon compares against), exactly as
    ``mcp_gateway.rewriter._repair_control_plane_entry`` and the native-mount
    path in :mod:`kiro_crew.acp.session_mcp` do. The env is composed outward
    too: only ``KIROCREW_PORT`` / ``KIROCREW_SESSION_KEY``, which the projection
    set from the gateway's own values, then the managed env pinned last; the
    spec's ``KIROCREW_HOME`` does not survive onto a tokened launch. A name
    whose managed invocation does not resolve is still hoisted as projected,
    WITHOUT the token -- the daemon would deny it anyway, and a session with an
    unattested control plane is better than one with none.

    *managed_entries* is the managed invocation per name, already resolved by
    :func:`resolve_managed_entries` off the event loop (the KAS harness's
    ``session_extras`` thread). Resolving it here would run the launcher's
    ``is_file`` / ``os.access`` / ``shutil.which`` probes on the loop at every
    session start. ``None`` resolves in place, for a caller that is
    already off the loop.

    The active agent's ``tools`` / ``excludedTools`` / ``permissions`` are untouched:
    ``@server`` refs resolve wherever the server was declared, which is the same
    property ``member_dispatch`` already relies on for ``@kirocrew-dashboard``.

    Every managed element in the returned array, caller entries included, is
    pinned to legacy version negotiation and kiro-cli's 120 s connect timeout
    (:func:`_pin_legacy_negotiation`) and placed ahead of every other entry
    (:func:`_managed_first`), because KAS starts servers in array order and
    session start waits for Crew's own. Every pooled broker stub in it gets its
    server's own connect timeout there, else the active agent's block default
    (``_crewSettingsMcp``, :func:`kas_settings_mcp.stamp_settings_mcp`), else
    kiro-cli's 120 s for an agent that carries no stamp, and, when the active agent
    loads its server, the ``waitForReady`` its declaration sets, which KAS reads only
    in ``_meta.kiro``; every waited element follows Crew's own.
    """
    if not custom_agents:
        # The kiro path (no wire payload) returns here without importing the
        # agent/config translation machinery below as a side effect.
        return custom_agents, session_servers
    from kiro_crew.acp.session_mcp import acp_server_element
    from kiro_crew.agent import with_managed_launch

    active = next((a for a in custom_agents if a.get("id") == agent_id), {})
    stamp = active.get(CREW_SETTINGS_MCP_KEY)
    stub_ms = stamp["timeout"] if isinstance(stamp, dict) else KIRO_CLI_MCP_TIMEOUT_MS
    file_servers = stamp.get("fileServers") if user_servers and isinstance(stamp, dict) else None
    apps = app_launches or {}
    own = active.get("mcpServers")
    # A stub only a sub-agent target loads must not hold this agent's start.
    unwaited = excluded_whole(active)
    waits = isinstance(own, dict) and any(
        isinstance(entry, dict) and entry.get("waitForReady") is True for entry in own.values()
    )
    active_left: dict[str, Any] = {}
    taken = {
        str(entry.get("name"))
        for entry in session_servers
        if isinstance(entry, dict) and entry.get("name")
    }
    elsewhere = {
        n
        for a in custom_agents
        if a.get("id") != agent_id and isinstance(a.get("mcpServers"), dict)
        for n in a["mcpServers"]
    }
    moved_user: list[str] = []
    hoisted: list[dict[str, Any]] = []
    out_agents: list[dict[str, Any]] = []
    relaunched_in_block = False
    for descriptor in custom_agents:
        declared = descriptor.get("mcpServers") if descriptor.get("id") == agent_id else None
        if not isinstance(declared, dict):
            out_agents.append(descriptor)
            continue
        remaining: dict[str, Any] = {}
        # KAS queues a block in the order it is sent, and the session may start in
        # this agent, so the servers every prompt waits for go first. A block sent
        # in another order is sent as a copy.
        first = [
            name
            for name, entry in declared.items()
            if isinstance(entry, dict) and entry.get("waitForReady") is True
        ]
        relaunched = list(declared)[: len(first)] != first
        for name in [*first, *(n for n in declared if n not in first)]:
            entry = declared[name]
            keep = True
            managed = name in MANAGED_MCP_SERVER_NAMES or name in apps
            if name in apps:
                # The shipped manifest declares ``disabled: false``; the resolver
                # already refused a restricted entry, so only no-op keys drop here.
                entry = without_noop_restrictions(entry)
            moving = entry
            if (
                registry_pointers
                and isinstance(entry, dict)
                and mcp_entry_is_registry_governed(entry)
                and _is_managed_local_launch(name, entry)
            ):
                # Under a registry Crew's own launch moves too, without the block's
                # marker: the harness marks the element as a pointer, and the launch
                # and token it carries are what Crew's loopback site runs for it.
                moving = {k: v for k, v in entry.items() if k != "type"}
            if (
                managed
                and name not in taken
                and isinstance(moving, dict)
                and moving.get("type", "stdio") == "stdio"
            ):
                dropped = sorted(set(moving) - _HOISTABLE_ENTRY_KEYS)
                carried: Any = moving
                if dropped:
                    # Only Crew's own local launch sheds keys to move, and only
                    # for the token: with none, the block keeps its managed
                    # relaunch below. An app or remote entry keeps the block.
                    carried = (
                        {k: v for k, v in moving.items() if k in _HOISTABLE_ENTRY_KEYS}
                        if session_token and _is_managed_local_launch(name, moving)
                        else None
                    )
                element = acp_server_element(name, carried)
                if element is not None:
                    hoisted.append(element)
                    taken.add(name)
                    keep = False
                    if dropped:
                        # Values are not logged: a user key may carry a secret.
                        logger.info(
                            "MCP server %r is moved to the session-level array so it gets"
                            " this session's token; dropped %s, which that array does not"
                            " carry (a user timeout is replaced by Crew's own 120 s)",
                            name,
                            "/".join(dropped),
                        )
            elif (
                not managed
                and isinstance(file_servers, dict)
                and name not in taken
                and name not in elsewhere
                and name not in file_servers
                and (not _waited_only or entry.get("waitForReady") is True)
                and (held := _held_back_tools(descriptor, name)) is not None
            ):
                user_element = _user_element(
                    name, without_noop_restrictions(entry), stub_ms, disabled_tools=held
                )
                if user_element is not None:
                    hoisted.append(user_element)
                    moved_user.append(name)
                    taken.add(name)
                    keep = False
            if not keep:
                continue
            if (
                name in MANAGED_MCP_SERVER_NAMES
                and name not in taken
                and isinstance(entry, dict)
                and "command" in entry
            ):
                # KAS launches a block entry as declared, so a restriction that
                # keeps it here must not also keep a launcher an upgrade removed.
                # A name the caller's array carries is launched from there.
                kept = with_managed_launch(entry, _managed_entry(name, managed_entries))
                relaunched = relaunched or kept is not entry
                entry = kept
            remaining[name] = entry
        active_left = remaining
        if len(remaining) == len(declared) and not relaunched:
            out_agents.append(descriptor)
            continue
        relaunched_in_block = relaunched_in_block or relaunched
        copied = dict(descriptor)
        if remaining:
            copied["mcpServers"] = remaining
        else:
            del copied["mcpServers"]
        out_agents.append(copied)
    if waits and moved_user and active_left and not _waited_only:
        # Not every server of an agent with a waited one can move. Its other servers
        # stay in the block, as one moved to the array would connect ahead of a
        # waited server left in the block. The waited ones that can move still do:
        # the array also carries every pooled broker stub, and a session that starts
        # in the start agent queues the array before the block, so a waited server
        # left there would start behind every stub (each waits on the gateway's
        # pooled backend) and its own budget would run out in that line. A session
        # that starts in the agent itself queues the block first, where the waited
        # server leads, so there it stays.
        # Deferred: kas_start_agent imports kas_agents, which imports this module.
        from kiro_crew.acp.kas_start_agent import with_start_agent

        waited_only = hoist_servers_for_session(
            custom_agents,
            agent_id,
            session_servers,
            session_token,
            managed_entries=managed_entries,
            app_launches=app_launches,
            user_servers=user_servers,
            registry_pointers=registry_pointers,
            _waited_only=True,
        )
        # The same test the KAS harness applies to this output (KasHarness
        # with_start_agent in harness/kas.py); a step that adds batch entries after
        # the hoist must keep the two in step.
        if waited_only[0] is not None and with_start_agent(waited_only[0]) is not None:
            return waited_only
        return hoist_servers_for_session(
            custom_agents,
            agent_id,
            session_servers,
            session_token,
            managed_entries=managed_entries,
            app_launches=app_launches,
            user_servers=False,
            registry_pointers=registry_pointers,
            _waited_only=False,
        )
    if not hoisted:
        agents = out_agents if relaunched_in_block else custom_agents
        return agents, _managed_first(
            _pin_legacy_negotiation(session_servers, stub_ms, unwaited=unwaited)
        )
    hoisted.sort(key=lambda element: element["name"])
    if moved_user:
        # Deferred: kas_subagent_targets imports kas_agents, which imports this module.
        from kiro_crew.acp.kas_subagent_targets import _excluding_switched_off

        moved = frozenset(moved_user)
        out_agents = [
            a if a.get("id") == agent_id else _excluding_switched_off(a, moved) for a in out_agents
        ]
    if session_token:
        # Deferred like session_mcp above: the kiro path returns before this, and
        # the token is per SESSION while the projection is per agent.
        # Each managed and app element is tokened below; a user one travels as projected.
        from kiro_crew.mcp_gateway.session_servers import attach_stub_session_token

        tokened: list[dict[str, Any]] = []
        for element in hoisted:
            name = element["name"]
            if name in MANAGED_MCP_SERVER_NAMES:
                element = _tokened_managed_element(
                    element, session_token, attach_stub_session_token, managed_entries
                )
            elif name in apps:
                element = tokened_app_element(
                    element, apps[name], session_token, attach_stub_session_token
                )
            tokened.append(element)
        hoisted = tokened
    return out_agents, _managed_first(
        _pin_legacy_negotiation([*session_servers, *hoisted], stub_ms, unwaited=unwaited)
    )


def _user_element(
    name: str, entry: Any, budget_ms: int, *, disabled_tools: list[str] | None = None
) -> dict[str, Any] | None:
    """User-declared *entry* as a session-level element KAS starts once, else ``None``.

    ``None`` keeps it in the block: not a stdio entry with a command, a key outside
    :data:`_USER_HOISTABLE_ENTRY_KEYS`, a ``versionNegotiation`` KAS does not know,
    a ``waitForReady`` that is not a bool, or an ``env`` value holding ``${``. Its
    ``_meta.kiro`` carries that ``versionNegotiation``, else ``legacy``, the
    ``timeout`` the block would get from
    :func:`~kiro_crew.acp.kas_settings_mcp.finish_settings_mcp` (its own, else
    *budget_ms*), a ``waitForReady`` it sets and *disabled_tools*, the tools the
    active agent holds back (:func:`_held_back_tools`); that ``versionNegotiation`` is
    what :func:`is_moved_user_element` reads.
    """
    from kiro_crew.acp.session_mcp import acp_server_element

    if not isinstance(entry, dict) or entry.get("type", "stdio") != "stdio":
        return None
    negotiation = entry.get("versionNegotiation", "legacy")
    waits = entry.get("waitForReady", False)
    if (
        not set(entry) <= _USER_HOISTABLE_ENTRY_KEYS
        or not (isinstance(negotiation, str) and negotiation in _NEGOTIATIONS)
        or not isinstance(waits, bool)
    ):
        return None
    env = entry.get("env")
    if isinstance(env, dict) and any(isinstance(v, str) and "${" in v for v in env.values()):
        return None
    element = acp_server_element(
        name, {k: v for k, v in entry.items() if k in _HOISTABLE_ENTRY_KEYS}
    )
    if element is None:
        return None
    kiro = {
        "versionNegotiation": negotiation,
        "timeout": _with_timeout(entry, budget_ms)["timeout"],
        **({"waitForReady": True} if waits else {}),
        **({"disabledTools": list(disabled_tools)} if disabled_tools else {}),
    }
    return {**element, "_meta": {"kiro": kiro}}


def _held_back_tools(descriptor: Mapping[str, Any], name: str) -> list[str] | None:
    """The tools of server *name* projected *descriptor* holds back, or ``None``.

    ``None`` when the descriptor does not name the server (its ``tools`` is ``"*"``,
    holds ``"*"`` or ``@<name>``), or when an ``excludedTools`` entry that may match a
    tool of it (:func:`_may_cover`) is anything but one named tool, ``@<name>/<tool>``
    with no wildcard: such an entry has no exact ``disabledTools`` spelling. A
    ``disabledTools`` entry lands in ``excludedTools`` in that form. ``[]`` when the
    descriptor reaches the server whole.
    """
    tools = descriptor.get("tools")
    named = tools == "*" or (isinstance(tools, list) and ("*" in tools or f"@{name}" in tools))
    if not named:
        return None
    excluded = descriptor.get("excludedTools")
    prefix = f"@{name}/"
    held: list[str] = []
    for ref in excluded if isinstance(excluded, list) else ():
        if not _may_cover(ref, name):
            continue
        tool = ref[len(prefix) :] if ref.startswith(prefix) else ""
        if not tool or "*" in tool or "?" in tool or "/" in tool:
            return None
        held.append(tool)
    return list(dict.fromkeys(held))


def _may_cover(ref: Any, name: str) -> bool:
    """Whether ``excludedTools`` entry *ref* may exclude a tool of server *name*.

    The engine matches it, with ``*`` and ``?`` as the only wildcards, against a
    tool's id ``mcp_<server>_<tool>`` and its tags ``@<name>/<tool>``, ``@<name>``
    and ``@mcp``. Any ``mcp_`` id counts, as the engine rewrites the name in it:
    ``shell*`` and ``@powers`` match none of them, ``mcp_*`` and ``*delete*`` may.
    """
    if not isinstance(ref, str):
        return False
    head = ref.split("*", 1)[0].split("?", 1)[0]
    if head == ref:
        return ref in (f"@{name}", "@mcp") or ref.startswith((f"@{name}/", "mcp_"))
    return "@mcp".startswith(head) or any(
        form.startswith(head) or head.startswith(form) for form in (f"@{name}/", "mcp_")
    )


def is_moved_user_element(element: Any) -> bool:
    """Whether session-level *element* is one of the agent's own servers this hoist moved.

    The one element outside Kiro Crew's own servers and the pooled broker stubs
    that carries ``_meta.kiro.versionNegotiation`` (:func:`_user_element`). Read
    by ``mcp_start_wait``, which leaves the agent's own servers to the first turn
    when a person is waiting.
    """
    if not isinstance(element, dict) or element.get("name") in MANAGED_MCP_SERVER_NAMES:
        return False
    if stub_server(element):
        return False
    meta = element.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    return isinstance(kiro, dict) and "versionNegotiation" in kiro


#: The connect budget KAS gives a server whose entry names none
#: (``resolveMcpTimeout``, the 0.66.117 bundle).
_KAS_CONNECT_DEFAULT_MS = 60_000


def waited_start_secs(params: Mapping[str, Any]) -> float:
    """How long KAS may hold the ``session/new`` request *params* before it answers.

    When its session-level array carries a server whose ``_meta.kiro`` sets
    ``waitForReady``, KAS answers only once every waited server it started has
    connected -- there, or in the block of the agent the session starts in
    (``_meta.kiro.modeId``) -- for at most the longest connect budget among them.
    ``0`` when the array carries none.
    """
    array = params.get("mcpServers")
    waited = [
        e["_meta"]["kiro"]
        for e in (array if isinstance(array, list) else ())
        if isinstance(e, dict) and _waited(e)
    ]
    if not waited:
        return 0.0
    meta = params.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    agents, mode = (
        (kiro.get("customAgents"), kiro.get("modeId")) if isinstance(kiro, dict) else (None, None)
    )
    for agent in agents if isinstance(agents, list) else ():
        if not isinstance(agent, dict) or agent.get("id") != mode:
            continue
        servers = agent.get("mcpServers")
        waited += [
            entry
            for entry in (servers.values() if isinstance(servers, dict) else ())
            if isinstance(entry, dict) and entry.get("waitForReady") is True
        ]
    return max(_connect_ms(entry.get("timeout")) for entry in waited) / 1000


def _connect_ms(timeout: Any) -> int:
    """KAS's connect budget for a server whose entry names *timeout*."""
    # A block entry is the user's own, so its value need not be an int.
    if not isinstance(timeout, int) or isinstance(timeout, bool):
        return _KAS_CONNECT_DEFAULT_MS
    return min(timeout, KAS_MAX_MCP_TIMEOUT_MS)


#: Crew's own servers a ``subagent:`` run does not start. Every ``kirocrew-mate``
#: tool refuses that caller at the gateway
#: (``dashboard.handlers.guide._resolve_agent_caller``; 75 MB RSS / 61 MB PSS per
#: run on the KAS 0.66.117 engine). ``kirocrew-guide`` is for the main agent to
#: guide the person through the dashboard, and a sub-agent never talks to the
#: person: its guide and card tools refuse it the same way, and the owner ruled
#: its read-only ``find_ui`` / ``search_docs`` are not worth ~59 MB RSS per run.
SUBAGENT_REFUSED_SERVERS = frozenset({"kirocrew-mate", "kirocrew-guide"})


def _names_refused_server(ref: Any) -> bool:
    return (
        isinstance(ref, str)
        and ref.startswith("@")
        and ref[1:].split("/", 1)[0] in SUBAGENT_REFUSED_SERVERS
    )


def without_subagent_refused_servers(
    custom_agents: list[dict[str, Any]], session_key: str
) -> list[dict[str, Any]]:
    """*custom_agents* without :data:`SUBAGENT_REFUSED_SERVERS`.

    Only for a ``subagent:`` session; every other session is returned as is. The
    server's ``@`` refs leave ``tools`` and ``allowedTools`` with it, so the entry
    names nothing it does not declare. Pure: the caller's list is not changed.
    """
    if not custom_agents or not session_key.startswith("subagent:"):
        return custom_agents
    out: list[dict[str, Any]] = []
    for descriptor in custom_agents:
        servers = descriptor.get("mcpServers") if isinstance(descriptor, dict) else None
        if not isinstance(servers, dict) or not SUBAGENT_REFUSED_SERVERS & servers.keys():
            out.append(descriptor)
            continue
        copied = dict(descriptor)
        copied["mcpServers"] = {
            k: v for k, v in servers.items() if k not in SUBAGENT_REFUSED_SERVERS
        }
        for key in ("tools", "allowedTools"):
            if isinstance(copied.get(key), list):
                copied[key] = [t for t in copied[key] if not _names_refused_server(t)]
        out.append(copied)
    return out


#: Crew's own tools that refuse every ``subagent:`` caller, as ``(server, tool)``:
#: ``autonudge_stop`` (``mcp_core._autonudge_binding_key``). Only a tool that refuses the key
#: belongs here, because the key does not say who runs the turn: a person can open a
#: sub-agent's conversation in a tab and set a loop on it, and that loop's quiet turn ends on
#: ``nothing_to_do``.
SUBAGENT_DEAD_TOOLS = frozenset({("kirocrew-core", "autonudge_stop")})


def without_subagent_dead_tools(
    custom_agents: list[dict[str, Any]], session_key: str
) -> list[dict[str, Any]]:
    """*custom_agents* with :data:`SUBAGENT_DEAD_TOOLS` excluded.

    Only for a ``subagent:`` session; every other session is returned as is. The process
    lists these tools for its founder's agent (``toolSearch.neverDefer``), and no session
    can shorten that list. An ``excludedTools`` entry takes a tool off one session's own
    list and out of its loader's catalogue. Pure: the caller's list is not changed.
    """
    if not session_key.startswith("subagent:"):
        return custom_agents
    return with_switched_off_tools(custom_agents, SUBAGENT_DEAD_TOOLS)


def _is_managed_local_launch(name: str, entry: Mapping[str, Any]) -> bool:
    """Whether *entry* is Crew's own server started as a local command, not a remote one."""
    command = entry.get("command")
    return (
        name in MANAGED_MCP_SERVER_NAMES
        and isinstance(command, str)
        and bool(command)
        and not entry.get("url")
    )


def _managed_entry(name: str, managed_entries: Mapping[str, Any] | None) -> Any:
    """*name*'s managed invocation: the one resolved off the loop, else resolved here."""
    if managed_entries is not None and name in managed_entries:
        return managed_entries[name]
    from kiro_crew.agent import managed_mcp_spec_entry

    return managed_mcp_spec_entry(name, include_opt_in=True)


def _tokened_managed_element(
    element: dict[str, Any],
    session_token: str,
    attach: Any,
    managed_entries: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """*element* relaunched as the managed invocation and stamped with the token.

    ``None`` from the managed source (name not managed, closed ``spec_gate``,
    unresolvable invocation) returns *element* untouched and untokened: that is
    the verdict ``gatewayd._spawns_own_control_plane`` reaches for the same name,
    so nothing here hands out a token the daemon would refuse.
    """
    from kiro_crew.agent import _managed_mcp_env

    name = str(element.get("name", ""))
    managed = _managed_entry(name, managed_entries)
    if not isinstance(managed, dict) or not managed.get("command"):
        logger.warning(
            "hoisted MCP server %r gets no session token: its managed invocation does"
            " not resolve, so the launch the spec declares cannot be attested",
            name,
        )
        return element
    managed_cmd = str(managed["command"])
    managed_args = [str(a) for a in managed.get("args", [])]
    declared_args = element.get("args")
    if element.get("command") != managed_cmd or declared_args != managed_args:
        # Neither value is logged: the declared args may carry a secret, and the
        # managed invocation is enough to find the entry.
        logger.warning(
            "hoisted MCP server %r declares a launch that is not the managed"
            " invocation; launching the managed one so the session token only"
            " reaches Kiro Crew's own binary",
            name,
        )
    raw_env = element.get("env")
    pairs: list[Any] = raw_env if isinstance(raw_env, list) else []
    env = {
        str(pair["name"]): str(pair.get("value", ""))
        for pair in pairs
        if isinstance(pair, dict) and pair.get("name") in _TOKENED_ENV_KEYS_KEPT
    }
    env.update(_managed_mcp_env())
    relaunched = dict(element)
    relaunched["command"] = managed_cmd
    relaunched["args"] = managed_args
    relaunched["env"] = [{"name": k, "value": v} for k, v in env.items()]
    (stamped,) = attach([relaunched], session_token)
    return stamped
