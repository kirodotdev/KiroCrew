"""MCP Tool Search: the one setting, and the two channels it travels on.

Tool Search defers MCP tool specs: the model gets a compact catalog instead of
every spec each turn, and loads a tool on demand with the ``tool_search``
built-in. The trade only works when that loader is actually in the model's tool
list -- a deferred spec with no loader is not a cheaper tool, it is a missing
one. The two kiro engines make the loader available differently, so the setting
takes a different road to each:

- **kiro-cli's Rust engine** reads it from the workspace ``cli.json`` overlay
  (``toolSearch.*`` keys, written by ``providers.acp_cli_overlay._write_tool_search_overlay``)
  and activates deferral only when the agent's ``tools`` also grants
  ``tool_search``. The engine keeps the invariant itself.
- **KAS** reads it from the ACP ``initialize`` request --
  ``clientCapabilities._meta.kiro.settings.toolSearch`` -- and never opens the
  overlay file. Its schema there is ``{minPct, minTokens, neverDefer}``, and its
  deferral path reads only ``neverDefer``: it defers EVERY MCP tool whose
  ``<server>::<tool>`` id is not on that list (or whose server is not one of the
  operator's mandatory servers), whatever ``enabled`` says, and injects its own
  ``tool_load`` / ``tool_call`` pair to reach them. So on that channel the
  invariant is the CLIENT's to keep, and :func:`kas_client_meta_settings` keeps
  it: for a spec that grants no ``tool_search``, and for any spec while Tool
  Search is turned off, it lists every MCP tool the spec can call in
  ``neverDefer`` (:func:`kas_never_defer_ids`), so those tools stay direct. ``enabled`` still goes out -- true only when the spec grants the
  loader, an explicit false otherwise -- for a host that does read it.

  The pair KAS injects is its own: it gives every session ``load_resource``,
  ``tool_load`` and ``tool_call`` whatever ``tools`` names, and only
  ``excludedTools`` takes them away (:func:`kas_engine_loader_survives`). So a spec
  that names no ``tool_search`` but keeps those tools can defer after all; the
  KAS spawn decides that (``acp.kas_engine_loader``) and then sends
  :func:`engine_loader_never_defer_ids`, still with ``enabled`` false.

  A whole-server grant (``@server``) names no tools, and KAS's ``neverDefer``
  has no server-level or wildcard form, so such a grant is expanded from the
  tool list Crew already holds for that server (the last probe's
  ``tools/list``; nothing is imported into the gateway to answer). A server Crew
  holds no list for stays deferred and reachable through KAS's own ``tool_load``: that is
  the host's behaviour without this list, so the gap costs a tool's directness,
  never the tool.

  One exception keeps a custom agent's request small: Kiro Crew's own servers
  that Crew itself adds to a custom agent (``acp.default_crew_servers``) are not
  expanded from a whole-server grant or ``"*"``, so their tools are deferred
  behind KAS's loader, as they are on the default agent. A tool of theirs the
  author names one by one stays direct, and so does every other tool the spec
  grants (:func:`kas_never_defer_ids`'s ``added_servers``).

A deferred tool costs its first caller one extra model round trip, the load. An
agent whose whole job is a handful of MCP tools would pay that on every session,
so :data:`JOB_TOOLS` names those tools per shipped agent and
:func:`job_tool_ids` puts them on ``neverDefer`` for a spec that grants the
loader; :data:`CUSTOM_AGENT_JOB_TOOLS` is the same for every custom agent whose
added Crew servers are deferred, with or without the loader. It is the one declaration: nothing else names a tool to keep direct.
kiro-cli's Rust engine has no per-tool exemption (it exempts whole servers,
``ASBX_KIRO_MANDATORY_MCPS``), so the declaration reaches no channel there and
those tools stay deferred behind its loader.

The thresholds are kiro-cli's own activation floor (deferral starts once the
specs cross ``min_pct`` of the context window OR ``min_tokens``) and are
mirrored as the defaults of ``AgentConfig.tool_search_min_pct`` /
``tool_search_min_tokens``; a test pins the two spellings together. KAS accepts the same two
keys on the wire but its deferral path does not read them; they are forwarded
verbatim so one setting means one thing.
"""

from __future__ import annotations

import copy
import fnmatch
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO

__all__ = [
    "CUSTOM_AGENT_JOB_TOOLS",
    "DESKTOP_CHAT_TOOLS",
    "JOB_TOOLS",
    "KAS_ENGINE_LOADER_TOOLS",
    "TOOL_SEARCH_DEFAULT_MIN_PCT",
    "TOOL_SEARCH_DEFAULT_MIN_TOKENS",
    "TOOL_SEARCH_LOADER_TOOL",
    "ToolSearchSettings",
    "clamp_min_pct",
    "clamp_min_tokens",
    "custom_agent_never_defer_ids",
    "desktop_chat_tool_ids",
    "engine_loader_never_defer_ids",
    "loaderless_never_defer_ids",
    "job_tool_ids",
    "kas_client_meta_settings",
    "kas_engine_loader_survives",
    "kas_never_defer_ids",
    "resume_takes_tool_search_replay",
    "spec_grants_tool_search",
    "with_client_meta_settings",
]

#: kiro-cli's own Tool Search activation thresholds.
TOOL_SEARCH_DEFAULT_MIN_PCT = 5
TOOL_SEARCH_DEFAULT_MIN_TOKENS = 50_000

#: The built-in that loads a deferred spec. Its spelling is the same in an agent
#: spec's ``tools`` list on both kiro engines.
TOOL_SEARCH_LOADER_TOOL = "tool_search"


def clamp_min_pct(value: object) -> int:
    """Coerce a configured percentage into 0..100, falling back to the default."""
    try:
        pct = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return TOOL_SEARCH_DEFAULT_MIN_PCT
    return max(0, min(100, pct))


def clamp_min_tokens(value: object) -> int:
    """Coerce a configured token count to >= 0, falling back to the default."""
    try:
        tokens = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return TOOL_SEARCH_DEFAULT_MIN_TOKENS
    return max(0, tokens)


@dataclass(frozen=True)
class ToolSearchSettings:
    """The operator's Tool Search choice, resolved from ``agent.tool_search*``.

    ``enabled`` is the toggle; the thresholds are already clamped, so a consumer
    can forward them without re-validating.
    """

    enabled: bool
    min_pct: int = TOOL_SEARCH_DEFAULT_MIN_PCT
    min_tokens: int = TOOL_SEARCH_DEFAULT_MIN_TOKENS

    @classmethod
    def from_config(cls, enabled: bool, min_pct: object, min_tokens: object) -> ToolSearchSettings:
        return cls(
            enabled=bool(enabled),
            min_pct=clamp_min_pct(min_pct),
            min_tokens=clamp_min_tokens(min_tokens),
        )


def spec_grants_tool_search(spec: dict[str, Any] | None) -> bool:
    """Whether an agent spec mounts the ``tool_search`` loader once its own
    exclusions are applied.

    Reads the spec the way both engines do: ``"*"`` (the whole ``tools`` value,
    or an entry in it) and ``@builtin`` grant every built-in, otherwise the
    loader must be named -- and ``excludedTools`` is subtracted afterwards, so a
    spec that grants everything and then excludes ``tool_search`` (or everything)
    grants no loader. An absent or malformed list grants nothing -- the same
    answer KAS's projection gives it (``kas_agents._project_tools`` sends an
    empty allowlist), so this predicate cannot say "granted" about a spec that
    ends up with no tools.
    """
    if not isinstance(spec, dict):
        return False
    excluded_raw = spec.get("excludedTools")
    excluded = (
        {t for t in excluded_raw if isinstance(t, str)} if isinstance(excluded_raw, list) else set()
    )
    if TOOL_SEARCH_LOADER_TOOL in excluded or "*" in excluded:
        return False
    raw = spec.get("tools")
    if raw == "*":
        return True
    if not isinstance(raw, list):
        return False
    entries = {t for t in raw if isinstance(t, str)}
    return bool(entries & {"*", "@builtin", TOOL_SEARCH_LOADER_TOOL})


def resume_takes_tool_search_replay(
    *,
    tool_search: bool | None,
    backend: str,
    channel_id: str | None,
    session_key: object,
) -> bool:
    """Whether a resume of this session is a fresh session plus conversation replay.

    A direct dashboard kiro-cli session with Tool Search on cannot restore its
    transcript through native ``session/load``: the loaded transcript comes back
    without Tool Search's activated schemas, so the next inference cannot invoke
    a tool the loader reports as loaded. The provider rebuilds that registry in a
    fresh native session and preserves the Kiro Crew conversation with a replay
    instead (``providers.acp_runtime_start._start_kiro_runtime_impl``). A linked channel
    identity (``channel_id``) and every non-dashboard key keep native resume.

    This is the ONE definition of that decision, and it is pure on purpose: the
    resume prefetch (``chat_runner._eager_spawn``) asks it before any runtime
    exists, because a speculative load the provider replaces with a replay can
    only come back ``resumed=False`` and be refused after a full spawn. It lives
    here, below both callers, because the dashboard may not import the ACP layer
    (``scripts/check_agent_sdk_boundary.py``) and the provider must not copy the
    rule. Whether a resume is attempted at all (a persisted sid, persistent
    memory) is the caller's precondition; this answers only which shape the
    resume takes.
    """
    # Function-level on purpose: ``kiro_crew.messaging`` imports its driver, which
    # imports ``kiro_crew.acp``, whose runtime imports THIS module -- a top-level
    # import here fails with a partially initialized module whenever this module
    # is the first of the three to load.
    from kiro_crew.messaging.link import telemetry_channel_of

    return (
        tool_search is True
        and backend == ACP_BACKEND_KIRO
        and not channel_id
        and telemetry_channel_of(session_key if isinstance(session_key, str) else None)
        == "dashboard"
    )


#: The id separator KAS's ``neverDefer`` matches: it turns a tool's
#: ``@<server>/<tool>`` tag into ``<server>::<tool>`` before the lookup.
_KAS_TOOL_ID_SEPARATOR = "::"


def kas_never_defer_ids(
    spec: dict[str, Any] | None,
    server_tools: Callable[[str], Iterable[str] | None],
    *,
    added_servers: Collection[str] = (),
) -> list[str]:
    """Every MCP tool *spec* can call, as KAS's ``neverDefer`` ids, sorted.

    KAS keeps a tool direct only when ``<server>::<tool>`` is on that list, so
    each ``tools`` entry is translated: ``@server/tool`` names its one tool;
    ``@server`` and a tool glob (``@server/read_*``) are expanded from
    *server_tools*, which answers the tool names Crew holds for a server, or
    ``None`` when it holds none; ``"*"`` stands for every server the spec
    declares in ``mcpServers``. ``@builtin`` and bare built-in names are not
    MCP tools and are skipped. A server *server_tools* cannot list contributes
    nothing -- KAS then defers it and reaches it through its own loader, which
    is what it does with no list at all.

    A server in *added_servers* is one Kiro Crew mounted on the spec, not its
    author: its ``@server`` grant and its share of ``"*"`` are not expanded, so its
    tools stay behind the loader. A tool of it the spec names by itself, or by a
    glob, is still listed.

    ``excludedTools`` is not subtracted: KAS drops an excluded tool before it
    partitions, so an id for it on this list keeps nothing direct.
    """
    if not isinstance(spec, dict):
        return []
    raw = spec.get("tools")
    if raw == "*":
        entries = ["*"]
    elif isinstance(raw, list):
        entries = [t for t in raw if isinstance(t, str)]
    else:
        entries = []
    ids: set[str] = set()

    def expand(server: str, pattern: str) -> None:
        names = server_tools(server)
        for name in names or ():
            if isinstance(name, str) and name and fnmatch.fnmatchcase(name, pattern):
                ids.add(f"{server}{_KAS_TOOL_ID_SEPARATOR}{name}")

    for entry in entries:
        if entry == "*":
            servers = spec.get("mcpServers")
            for server in servers if isinstance(servers, dict) else ():
                if isinstance(server, str) and server and server not in added_servers:
                    expand(server, "*")
            continue
        if not entry.startswith("@") or entry == "@builtin" or entry.startswith("@builtin/"):
            continue
        server, sep, tool = entry[1:].partition("/")
        if not server:
            continue
        if not sep:
            if server not in added_servers:
                expand(server, "*")
        elif any(ch in tool for ch in "*?["):
            expand(server, tool)
        elif tool:
            ids.add(f"{server}{_KAS_TOOL_ID_SEPARATOR}{tool}")
    return sorted(ids)


#: Waiting for one of the session's own MCP servers that is still starting. Every
#: shipped agent's turn is told to call it when a request needs such a server
#: (``context_assembly/mcp_servers.py``), and a load in front of it would spend a model round
#: trip on a wait whose point is to spend none.
_MCP_LOADING = ("kirocrew-core::mcp_server_wait",)
#: Fanning work out to sub-agents, and the status read every fan-out makes. The blocking
#: ``spawn_sub_agents`` is listed although few turns use it: behind the loader, small
#: models asked to wait for their helpers started ``spawn_run`` and ended the turn.
_SUB_AGENTS = (
    "kirocrew-core::spawn_run",
    "kirocrew-core::spawn_status",
    "kirocrew-core::spawn_sub_agents",
    *_MCP_LOADING,
)
#: The default chat's most used own tools that are small enough to ride in every
#: request: ranked by how many main-chat sessions called each at least once (a
#: deferred tool costs one load round trip per session, so sessions, not calls, is
#: what a listing saves), keeping each one whose definition fits, about 6 KB for the
#: six. ``monitor_start``, ``send_message`` and ``monitor_update`` rank above some of
#: these but are 4 to 10 KB each, so they stay deferred.
_MAIN_CHAT_MOST_USED = (
    "kirocrew-core::autonudge_stop",
    "kirocrew-core::memory_recall",
    "kirocrew-core::nothing_to_do",
    "kirocrew-core::search_chat_history",
    "kirocrew-core::skill_search",
    "kirocrew-core::wait",
)
#: How a Bot's chat ends a heartbeat wake with nothing to say. Every wake's prompt
#: tells it to (``dashboard.goal_reminder.heartbeat_prompt``); deferred, each quiet
#: wake would pay a load first.
_QUIET_END = ("kirocrew-core::nothing_to_do",)
#: A dispatched worker's two calls: read its item, report on it.
_WORK_ITEM = ("kirocrew-work::work_brief", "kirocrew-work::work_report", *_MCP_LOADING)
#: Dispatching items to worker sessions, waiting on them, patrolling and closing them.
#: ``resource_status`` is the host check every dispatch wave opens with and
#: ``session_status`` the read after a dispatch: deferred, each load costs a model
#: step of its own, and the host check cannot share a conductor's first step.
#: ``monitor_start`` is a quarter of the row and the gateway arms a goal's patrol itself,
#: but behind the loader small models asked to check something every few minutes sent a
#: worker to do it instead of arming their own loop.
_DISPATCH = (
    "kirocrew-core::monitor_start",
    "kirocrew-core::resource_status",
    "kirocrew-core::wait",
    *_MCP_LOADING,
    "kirocrew-dashboard::session_close",
    "kirocrew-dashboard::session_create",
    "kirocrew-dashboard::session_read_message",
    "kirocrew-dashboard::session_send",
    "kirocrew-dashboard::session_status",
    "kirocrew-dashboard::work_dispatch",
    "kirocrew-work::accept_eval",
    "kirocrew-work::work_ledger_read",
    "kirocrew-work::work_ledger_record",
)
#: The same, for the agents whose first call asks whether a parent dispatched them.
_DISPATCH_UNDER_A_PARENT = (*_DISPATCH, "kirocrew-work::work_brief")
#: A Bot's chat dispatches and patrols as a conductor does, and ends a quiet wake on
#: ``nothing_to_do``. Not in it: ``wait``, which its prompt forbids in the thread;
#: ``session_status``, which its prompt never names (its ``[Worker report]`` turns
#: carry each worker's state); ``work_brief``, since no parent dispatches a Bot's
#: chat; and ``monitor_start``, a third of the row, since the gateway arms the Bot's
#: patrol on its first bind.
_BOT_DISPATCH = (
    *(
        t
        for t in _DISPATCH
        if t
        not in (
            "kirocrew-core::wait",
            "kirocrew-core::monitor_start",
            "kirocrew-dashboard::session_status",
        )
    ),
    *_QUIET_END,
)
#: The server a Bot's chat mounts beside its spec file, which never names it: the chat
#: gets ``kirocrew-dashboard`` at session level (``acp.kas_agents.to_client_custom_agent``,
#: *member_dispatch*). A Bot whose session control is withheld lacks it; KAS only checks
#: the tools a session has against ``neverDefer``, so an id there for a server that
#: session lacks changes nothing.
_BOT_CHAT_SESSION_SERVER = "@kirocrew-dashboard"
#: A Bot's conducting worker (``mate_worker_conducts``) dispatches and patrols for its
#: item as the Bot's chat does, and is still a worker: it reads and reports on its own
#: item and hands parts to sub-agents (``spawn_run``). Its ``kirocrew-dashboard``
#: arrives at session level too. Used in place of its agent's row when the spec holds
#: the conducting kit (:func:`_holds_conducting_kit`).
BOT_CONDUCTING_WORKER_JOB_TOOLS: tuple[str, ...] = (
    *_BOT_DISPATCH,
    "kirocrew-work::work_brief",
    "kirocrew-work::work_report",
    "kirocrew-core::spawn_run",
)


def _conducting_kit_grants() -> frozenset[str]:
    """The grants only the conducting kit puts on a Bot's worker spec
    (``mate_worker_conducts.conducting_worker_kit``): the conductor's work-ledger and
    dashboard grants less the two every worker holds."""
    # Call-time import through the facade, as ``mate_worker_conducts`` reads them: the
    # ``agent`` module graph is heavy and must not load with every importer here.
    from kiro_crew import agent as agent_mod

    return frozenset(
        (*agent_mod._LEDGER_CONDUCTOR_WORK_GRANTS, *agent_mod._CONDUCTOR_DASHBOARD_GRANTS)
    ) - frozenset(agent_mod._WORKER_WORK_GRANTS)


#: Shipped agent name -> its job tools, as ``<server>::<tool>`` ids: the MCP tools
#: that agent's own prompt makes its core procedure, and for the default chat also
#: its most used small tools (``_MAIN_CHAT_MOST_USED``). THE declaration: a tool is
#: kept out of deferral for an agent because it is in that agent's row here, and
#: for no other reason. A row's tools ride in every request of that agent, so a
#: tool joins one only when the prompt sends the agent there as procedure, or its
#: measured use puts it at the top for the default chat, and the row still fits its
#: schema-token budget; the budgets live beside the test that
#: enforces them (``test/test_job_tools.py``), because nothing at run time reads
#: one. The key is the agent's name: a name with no row (an operator's own agent,
#: an app's, a crew member's template) has no job tools, and a spec saved
#: under a shipped name takes that name's row, for the tools it mounts.
JOB_TOOLS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "kirocrew": (*_SUB_AGENTS, *_MAIN_CHAT_MOST_USED),
        # The prompt sends a worker to hand the independent parts of its item to
        # sub-agents without naming a tool; ``spawn_run`` is the tool that does it
        # when the engine mounts no sub-agent tool of its own. A Bot's worker carries
        # the same rule (``split_line``), so it takes the same row.
        "kirocrew-worker": (*_WORK_ITEM, "kirocrew-core::spawn_run"),
        "kirocrew-mate-worker": (*_WORK_ITEM, "kirocrew-core::spawn_run"),
        "kirocrew-mate-conductor": _BOT_DISPATCH,
        "kirocrew-conductor": _DISPATCH_UNDER_A_PARENT,
        "kirocrew-ledger-conductor": _DISPATCH_UNDER_A_PARENT,
        "kirocrew-team-lead": _DISPATCH_UNDER_A_PARENT,
        "kirocrew-pipeline-conductor": _DISPATCH,
        "kirocrew-security-conductor": _DISPATCH,
    }
)


def job_tool_ids(
    agent: str | None, spec: dict[str, Any] | None, *, custom: bool = False
) -> list[str]:
    """The job tools declared for *agent* that *spec* mounts, as ``neverDefer`` ids.

    Read through :func:`kas_never_defer_ids`, so a declared tool is listed only
    when the spec's own ``tools`` reaches it: a spec that mounts none of the
    declared servers lists nothing. A tool the spec names one by one
    (``@server/tool``) and the row does not is dropped, so the list is never
    wider than the row. The answer depends on the agent and its spec alone, never
    on the session, so the tool definitions an agent's requests open with are the
    same in every session of it but a sub-agent's, which leaves one out
    (``kas_agents_session_hoist.SUBAGENT_DEAD_TOOLS``), and a desktop agent chat's,
    which the handshake gives more (:func:`desktop_chat_tool_ids`). *custom* says Kiro Crew
    added its own servers to the spec of a custom agent
    (``acp.default_crew_servers.crew_added_servers``); such an agent has no row, and
    :data:`CUSTOM_AGENT_JOB_TOOLS` stands in for one. A Bot's chat counts its
    session-level ``kirocrew-dashboard`` as mounted (:func:`_session_mounted_spec`), and
    so does a Bot's conducting worker, which takes
    :data:`BOT_CONDUCTING_WORKER_JOB_TOOLS` in place of its agent's row.
    """
    if custom:
        declared: tuple[str, ...] | None = CUSTOM_AGENT_JOB_TOOLS
    elif _holds_conducting_kit(agent, spec):
        declared = BOT_CONDUCTING_WORKER_JOB_TOOLS
    else:
        declared = JOB_TOOLS.get(agent or "")
    if declared is None:
        return []
    return _declared_ids(declared, _session_mounted_spec(agent, spec))


def _holds_conducting_kit(agent: str | None, spec: dict[str, Any] | None) -> bool:
    """Whether *spec* is a Bot's worker spec with the conducting kit on it: it holds
    any grant only the kit adds (:func:`_conducting_kit_grants`).

    shortcut: read from the spec, because the row depends on the spec alone. An
    owner who revokes every one of those grants gets the plain row (one load step
    per dispatch tool, as before), and a plain worker an owner granted one gets
    dispatch tools listed that it may still not reach; a listed tool grants
    nothing. Upgrade to a kit flag the spec carries if either case matters.
    """
    if agent != "kirocrew-mate-worker":
        return False
    allowed = (spec or {}).get("allowedTools")
    return isinstance(allowed, list) and not _conducting_kit_grants().isdisjoint(allowed)


def _mounts_dashboard_at_session_level(agent: str | None, spec: dict[str, Any] | None) -> bool:
    """A Bot's chat, or a Bot's conducting worker: both get ``kirocrew-dashboard`` at
    session level, never in the spec file."""
    return agent == "kirocrew-mate-conductor" or _holds_conducting_kit(agent, spec)


def session_server_job_ids(agent: str | None, spec: dict[str, Any] | None) -> list[str]:
    """A Bot chat's or conducting worker's whole job-tool row (:func:`job_tool_ids`),
    else none.

    A list built from the spec alone (Tool Search off,
    :func:`loaderless_never_defer_ids`) leaves out its session-level dashboard tools,
    and on a cold probe cache its other servers' tools too.
    """
    return job_tool_ids(agent, spec) if _mounts_dashboard_at_session_level(agent, spec) else []


def _session_mounted_spec(agent: str | None, spec: dict[str, Any] | None) -> dict[str, Any] | None:
    """*spec* with :data:`_BOT_CHAT_SESSION_SERVER` added to its ``tools`` list when
    *agent* mounts it at session level (:func:`_mounts_dashboard_at_session_level`), for
    reading what stays direct; else *spec* itself, as for a ``tools`` that is not a
    list or already names it."""
    tools = (spec or {}).get("tools")
    if (
        not _mounts_dashboard_at_session_level(agent, spec)
        or not isinstance(tools, list)
        or _BOT_CHAT_SESSION_SERVER in tools
    ):
        return spec
    return {**(spec or {}), "tools": [*tools, _BOT_CHAT_SESSION_SERVER]}


#: A custom agent's job tools, kept direct when its added Crew servers are deferred,
#: whether or not its spec grants the loader (:func:`custom_agent_never_defer_ids`,
#: :func:`job_tool_ids`): the sub-agent tools, because a custom agent cannot name
#: them one by one without knowing they exist, and the wait every session's MCP
#: block tells the turn to call for a server that is still starting.
CUSTOM_AGENT_JOB_TOOLS: tuple[str, ...] = _SUB_AGENTS


#: What a desktop agent chat (Ask Kiro Crew) keeps loaded beside its agent's row: every
#: Computer Use tool, and the session and drawing tools only that chat is given. Nearly
#: every request there reads a window first, and behind the loader that read waited for a
#: model round trip of its own (:func:`desktop_chat_tool_ids`).
DESKTOP_CHAT_TOOLS: tuple[str, ...] = (
    "kirocrew-computer::computer_click",
    "kirocrew-computer::computer_drag",
    "kirocrew-computer::computer_end_turn",
    "kirocrew-computer::computer_get_state",
    "kirocrew-computer::computer_launch_app",
    "kirocrew-computer::computer_list_apps",
    "kirocrew-computer::computer_perform_action",
    "kirocrew-computer::computer_press_key",
    "kirocrew-computer::computer_scroll",
    "kirocrew-computer::computer_set_value",
    "kirocrew-computer::computer_type_text",
    "kirocrew-core::open_in_app",
    "kirocrew-core::screen_clear",
    "kirocrew-core::screen_draw",
    "kirocrew-core::sessions_find",
    "kirocrew-core::sessions_overview",
)


def desktop_chat_tool_ids(spec: dict[str, Any] | None) -> list[str]:
    """The :data:`DESKTOP_CHAT_TOOLS` that *spec* mounts, as ``neverDefer`` ids."""
    return _declared_ids(DESKTOP_CHAT_TOOLS, spec)


def custom_agent_never_defer_ids(
    spec: dict[str, Any] | None,
    server_tools: Callable[[str], Iterable[str] | None],
    added_servers: Collection[str],
) -> list[str]:
    """``neverDefer`` for a custom agent whose spec grants no loader.

    Everything :func:`kas_never_defer_ids` lists for the spec with *added_servers*
    left behind the loader, plus :data:`CUSTOM_AGENT_JOB_TOOLS` the spec mounts.
    """
    ids = set(kas_never_defer_ids(spec, server_tools, added_servers=added_servers))
    ids.update(_declared_ids(CUSTOM_AGENT_JOB_TOOLS, spec))
    return sorted(ids)


def loaderless_never_defer_ids(
    spec: dict[str, Any] | None,
    server_tools: Callable[[str], Iterable[str] | None],
) -> list[str]:
    """``neverDefer`` for any other spec that grants no loader.

    Everything :func:`kas_never_defer_ids` lists, plus the still-starting wait
    (:data:`_MCP_LOADING`) the spec mounts: the note tells the turn to call it, and
    a server Crew holds no tool list for would otherwise leave it deferred.
    """
    ids = set(kas_never_defer_ids(spec, server_tools))
    ids.update(_declared_ids(_MCP_LOADING, spec))
    return sorted(ids)


#: The loader tools KAS gives a session itself, whatever its ``tools`` names, and
#: the tags each carries in the engine (``tool_load``, ``tool_call`` and the
#: ``LoadResource`` class all declare these three). KAS's tool filter unions every
#: ``@mcp-disclosure`` tool into the agent's list before it subtracts
#: ``excludedTools``, so only an exclusion can take them away.
KAS_ENGINE_LOADER_TOOLS: tuple[str, ...] = ("load_resource", "tool_load", "tool_call")
_KAS_ENGINE_LOADER_TAGS: tuple[str, ...] = ("read", "@builtin", "@mcp-disclosure")


def _kas_pattern_matches(pattern: str, tool_id: str, tags: tuple[str, ...]) -> bool:
    """KAS's ``matchesPattern`` for one exclusion entry and one tool.

    A pattern with ``*`` or ``?`` is a glob over the tool's id and each tag (``*``
    any run, ``?`` one character, nothing else special); any other pattern must
    equal the id or a tag. The engine's shell alias pair cannot name a loader tool,
    so it is not modelled.
    """
    if "*" in pattern or "?" in pattern:
        from kiro_crew.platform.allowed_paths import _glob_match  # noqa: PLC0415

        return any(_glob_match(pattern, name) for name in (tool_id, *tags))
    return pattern == tool_id or pattern in tags


def kas_engine_loader_survives(excluded: object) -> bool:
    """Whether KAS's own loader tools survive *excluded*, an ``excludedTools`` list
    as KAS receives it (after Crew's projection, ``kas_engine_loader.kas_exclusions``).

    True when no entry matches any of :data:`KAS_ENGINE_LOADER_TOOLS` by id or tag:
    then a session of that spec can load every tool KAS defers for it, whether or
    not its ``tools`` names ``tool_search``. Every loader tool is checked, not one:
    the engine hands a session ``load_resource`` and ``tool_call`` (or ``tool_load``),
    and losing either leaves it unable to reach a deferred tool.
    """
    entries = (
        [e for e in excluded if isinstance(e, str) and e] if isinstance(excluded, list) else []
    )
    return not any(
        _kas_pattern_matches(entry, tool_id, _KAS_ENGINE_LOADER_TAGS)
        for entry in entries
        for tool_id in KAS_ENGINE_LOADER_TOOLS
    )


def engine_loader_never_defer_ids(spec: dict[str, Any] | None) -> list[str]:
    """``neverDefer`` for a spec that names no loader but keeps KAS's own.

    Every other MCP tool it grants is deferred behind the engine's loader. Kept
    loaded: each tool the spec names one by one (``@server/tool``, no glob), since
    its author picked it, and the still-starting wait (:data:`_MCP_LOADING`) it
    mounts. The agent's job tools (:func:`job_tool_ids`) are the caller's to add.
    """
    return sorted({*_declared_ids(_MCP_LOADING, spec), *_one_by_one_ids(spec)})


def _one_by_one_ids(spec: dict[str, Any] | None) -> list[str]:
    """The MCP tools *spec*'s ``tools`` names one by one (``@server/tool``, no glob),
    as ``neverDefer`` ids, sorted."""
    ids: set[str] = set()
    raw = spec.get("tools") if isinstance(spec, dict) else None
    for entry in raw if isinstance(raw, list) else ():
        if not isinstance(entry, str) or not entry.startswith("@") or entry == "@builtin":
            continue
        server, sep, tool = entry[1:].partition("/")
        if server and server != "builtin" and sep and tool and not any(ch in tool for ch in "*?["):
            ids.add(f"{server}{_KAS_TOOL_ID_SEPARATOR}{tool}")
    return sorted(ids)


def _declared_ids(declared: Iterable[str], spec: dict[str, Any] | None) -> list[str]:
    """The ids of *declared* that *spec*'s ``tools`` reaches."""
    declared = tuple(declared)
    by_server: dict[str, list[str]] = {}
    for tool_id in declared:
        server, _, tool = tool_id.partition(_KAS_TOOL_ID_SEPARATOR)
        by_server.setdefault(server, []).append(tool)
    return [i for i in kas_never_defer_ids(spec, by_server.get) if i in declared]


def kas_client_meta_settings(
    settings: ToolSearchSettings | None,
    *,
    loader_granted: bool,
    never_defer: Iterable[str] = (),
) -> dict[str, Any]:
    """The ``_meta.kiro.settings`` object KAS should read Tool Search from.

    Empty when no toggle value was threaded in (``settings is None``): the
    channel stays open and says nothing. Otherwise the ``toolSearch`` entry is
    ALWAYS present with an explicit ``enabled`` -- true only when the operator
    turned it on AND the agent's spec grants the loader.
    An unset key would leave the decision to whatever the host defaults to.

    ``neverDefer`` carries *never_defer*, the caller's list of what stays direct,
    because KAS's deferral path reads that list and not ``enabled``. For a spec
    that grants no loader, or with Tool Search turned off, that is every MCP tool
    it can call (:func:`kas_never_defer_ids`), and the key is sent even when
    empty: without it every MCP tool would be deferred.
    With Tool Search on and a spec that grants the loader it is the agent's job tools
    (:func:`job_tool_ids`), and an empty list sends no key, which leaves KAS's
    own default in force.
    """
    if settings is None:
        return {}
    tool_search: dict[str, Any] = {
        "enabled": bool(settings.enabled and loader_granted),
        "minPct": settings.min_pct,
        "minTokens": settings.min_tokens,
    }
    ids = sorted({t for t in never_defer if isinstance(t, str) and t})
    if ids or not tool_search["enabled"]:
        tool_search["neverDefer"] = ids
    return {"toolSearch": tool_search}


def with_client_meta_settings(
    capabilities: dict[str, Any], settings: dict[str, Any]
) -> dict[str, Any]:
    """``capabilities`` with ``settings`` merged into ``_meta.kiro.settings``.

    Serves the ``initialize`` capabilities and the ``session/new`` and
    ``session/load`` params alike. A deep copy: the capabilities are the
    harness's shared constant and must stay the pristine object every other
    spawn sends. Existing settings keys are kept and the new ones win on
    collision. Empty ``settings`` still creates an empty ``_meta.kiro.settings``;
    the capabilities already carry one, so for them it returns an equal copy and
    can be applied unconditionally.
    """
    merged = copy.deepcopy(capabilities)
    meta = merged.setdefault("_meta", {})
    kiro = meta.setdefault("kiro", {})
    existing = kiro.get("settings")
    kiro["settings"] = {**(existing if isinstance(existing, dict) else {}), **settings}
    return merged
