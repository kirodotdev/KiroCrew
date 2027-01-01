"""Which KAS chats may share an engine: those its list of up-front tools is right for.

KAS reads ``toolSearch`` once per process, at ``initialize``: a later ``initialize`` and a
session's own settings change nothing (run on 0.66.179). ``neverDefer`` there only decides
which of a session's granted tools are described up front: every other granted one is in
that session's catalogue, which holds its own agent's tools alone, and costs a request to
load. So one engine can serve agents that would each send another list, when its list
describes to each of them what its own would: no tool less, and none more.

A chat's :class:`Surface` is what its engine would be sent for it alone and what its agent
reaches. A list **fits** it when it holds all of its own and nothing else its agent, or an
agent its sub-agent tool starts here, reaches: the prompt is then the one its own engine
would have built. :func:`groups` splits the installed agents by that rule into sets whose
joined lists fit every member.

A chat's key holds the settings its engine is sent, in place of its agent and spec.
:func:`deferral_surface` picks them before the placement; :func:`list_to_send` sends
them; :func:`surface_of` answers what an engine was in fact sent. Every one of them asks the
fit again on the spec as it stands, so a group list is only ever a choice among lists that
are right. Only the engine that may still hold a chat's session takes that chat with a list
that is not: no other can serve it (:func:`same_but_the_list`). An installed, edited or
removed agent makes another joined list: the next start its old engine does not fit founds
one, and the engines there are serve on. Fabric-only.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
from collections.abc import Callable, Collection, Hashable, Iterable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import lru_cache, partial
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final, TypeVar, cast

from kiro_crew import runtime_ownership
from kiro_crew.acp import chat_runtime_sharing_fabric, kas_engine_loader
from kiro_crew.acp.kas_engine_subagents import DEFAULT_AGENT
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.tool_search import (
    JOB_TOOLS,
    _kas_pattern_matches,
    _session_mounted_spec,
    custom_agent_never_defer_ids,
    job_tool_ids,
    kas_client_meta_settings,
    kas_engine_loader_survives,
    loaderless_never_defer_ids,
    session_server_job_ids,
    spec_grants_tool_search,
)

if TYPE_CHECKING:
    from kiro_crew.agent_sdk.tool_search import ToolSearchSettings
    from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

SURFACE_PREFIX: Final = "tool-search:"
#: The three answers an engine's start gives a spec (``_handshake_client_capabilities``).
#: One that names the ``tool_search`` loader has its job tools up front and the rest behind
#: it. Of one that names none, all MCP tools wait behind the engine's own loader
#: (``acp.kas_engine_loader``), or all are up front, as every spec's are with Tool Search
#: turned off. An engine is one of the three: a deferring one hosts no sub-agent.
LOADER: Final = "loader"
DEFERS: Final = "defers"
DIRECT: Final = "direct"
_EVERYTHING: Final = ("*",)
#: A conductor that a session may have given an item looks with the first, so it is up front
#: in each of its chats. In a chat a session opened it reports on the item with the second.
_READS_ITEM: Final = "kirocrew-work::work_brief"
_REPORTS_ITEM: Final = "kirocrew-work::work_report"


@dataclass(frozen=True)
class Surface:
    """What one agent's own engine is sent, and what its sessions there reach."""

    kind: str
    own: frozenset[str]
    reach: tuple[str, ...]

    def fits(self, listed: Collection[str]) -> bool:
        """Whether an engine sent *listed* describes to these sessions what their own would."""
        return self.own.issubset(listed) and not self.grows_by(listed)

    def grows_by(self, listed: Iterable[str]) -> list[str]:
        """The tools of *listed* these sessions would see up front and their own engine's not."""
        return reached(self.reach, [i for i in listed if i not in self.own])


def reached(patterns: Iterable[str], tool_ids: Iterable[str]) -> list[str]:
    """The MCP tools of *tool_ids* a KAS ``tools`` list of *patterns* may grant.

    The engine matches an entry against the tool's own id and its tags. The id is the
    engine's to make, so a pattern over it, or a plain name that could be one, counts.
    """
    names = set(patterns)
    loose = [p for p in names if "*" in p or "?" in p or not p.startswith("@")]
    return [i for i in tool_ids if _reached(names, loose, i)]


def _reached(names: set[str], loose: list[str], tool_id: str) -> bool:
    tool, tags = _tags(tool_id)
    return not names.isdisjoint(tags) or any(
        (
            _kas_pattern_matches(p, "", tags)
            if p.startswith("@")
            else "*" in p or "?" in p or p == tool or p.endswith(f"_{tool}")
        )
        for p in loose
    )


@lru_cache(maxsize=4096)
def _tags(tool_id: str) -> tuple[str, tuple[str, ...]]:
    server, _, tool = tool_id.partition("::")
    return tool, ("@mcp", f"@{server}", f"@{server}/{tool}")


def deferral_surface(
    tool_search: "ToolSearchSettings | None",
    agent: str,
    work_dir: str | Path | None,
    session_key: str,
    live: Collection[str] = (),
) -> str:
    """The key value of a KAS chat of *agent*, or ``""`` to keep its agent and spec keyed.

    *live* are the values running engines hold: the group's own list when an engine has it,
    then any that fits, then the group's list for a new engine. Blocking.
    """
    try:
        mine = _surface(tool_search, agent, work_dir, session_key)
        if mine is None or tool_search is None:
            return ""
        group = _text(tool_search, mine.kind, _group_list(tool_search, agent, mine, session_key))
        for text in sorted(live, key=lambda text: (text != group, text)):
            if _but_the_list(text) == _but_the_list(group) and mine.fits(_listed(text)):
                return text
        return group
    except Exception:  # noqa: BLE001 - unreadable: keyed by its own agent, as before
        logger.debug("deferral surface unreadable for %s", agent, exc_info=True)
        return ""


#: The settings the engine being founded is keyed by, for its handshake (:func:`founding`).
_FOUNDING: ContextVar[str] = ContextVar("kas_founding_surface", default="")


@contextlib.contextmanager
def founding(keyed: str) -> Iterator[None]:
    """Start the engine inside under the key value *keyed*, ``""`` for one that has none.
    Its handshake reads it on this task or one started from it (:func:`list_to_send`)."""
    token = _FOUNDING.set(keyed)
    try:
        yield
    finally:
        _FOUNDING.reset(token)


def list_to_send(runtime: Any, spec: dict[str, Any] | None, own: list[str]) -> list[str]:
    """The ``neverDefer`` *runtime*'s handshake sends: the list it is founded under when that
    still fits *spec*, else *own*, which closes the engine to joins. Blocking."""
    keyed, session_key = _FOUNDING.get(), runtime._founder_session_key or ""
    if not spec:
        return own
    patterns = reach = _patterns(runtime._agent, spec)
    kind = _kind(runtime._tool_search, spec, runtime.defers_mcp_tools)
    joinable = keyed.startswith(f"{SURFACE_PREFIX}{kind}:")
    if joinable:
        targets = _targets(runtime._agent, spec, _Reads(runtime._work_dir, session_key))
        reach = (*patterns, *targets)
    own = own or _app_tools(runtime._agent, reach)
    own = [*own, *_report_tool(own, patterns, session_key)]
    listed = _listed(keyed)
    fits = joinable and Surface(kind, frozenset(own), reach).fits(listed)
    return sorted(listed) if fits else own


def surface_of(runtime: Any) -> str:
    """The key value for what *runtime* was sent at its handshake, ``""`` when no Tool
    Search setting went out."""
    wire = getattr(runtime, "_tool_search_wire", None)
    if not isinstance(wire, dict) or "toolSearch" not in wire:
        return ""
    if wire["toolSearch"]["enabled"]:
        return _keyed(LOADER, wire)
    return _keyed(DEFERS if getattr(runtime, "defers_mcp_tools", False) is True else DIRECT, wire)


def child_outgrows(
    runtime: Any,
    parent: tuple[str, str | Path | None, str],
    child: tuple[str, str | Path | None, str],
) -> bool:
    """Whether a sub-agent or step on its chat's engine would see more tools up front than
    both its own engine and its chat's own would show it. *parent* and *child* are each an
    agent, a folder and a session key. An unreadable one would. On a loader's engine none
    does: its list is a few job tools, and an engine of the child's own costs more. Blocking."""
    sent = surface_of(runtime)
    listed = _listed(sent)
    if not listed or sent.startswith(f"{SURFACE_PREFIX}{LOADER}:"):
        return False
    try:
        agent, work_dir, session_key = child
        spec, added = _spec(agent, work_dir)
        kind = _kind(runtime._tool_search, spec, False)
        mine = _made(agent, spec, added, kind, (), _Reads(work_dir, session_key))
        grown = mine.grows_by(listed)
        if not grown:
            return False
        chat = _surface(runtime._tool_search, *parent)
        return chat is None or not chat.own.issuperset(grown)
    except Exception:  # noqa: BLE001 - unreadable: an engine of its own
        logger.debug("what %s would see up front is unreadable", child[0], exc_info=True)
        return True


def warm(tool_search: "ToolSearchSettings") -> None:
    """Make the groups of dashboard chats before the first one starts. Blocking."""
    _groups(tool_search, "dashboard:chat-0-1000000000", lambda held: False)


def groups(surfaces: dict[str, Surface]) -> dict[str, frozenset[str]]:
    """The list each agent's engine is sent: its group's joined one.

    The rule is pairwise, so the joined list fits every member when each two members' lists
    fit each other. Greedy and in a fixed order, the most refused first, so every gateway
    start and every folder make the same groups. The default agent comes before them: who
    fits its list and another too lands with the ordinary chats.
    """
    universe = {
        kind: sorted({i for s in surfaces.values() if s.kind == kind for i in s.own})
        for kind in (LOADER, DEFERS, DIRECT)
    }
    # Each agent's list, and what it would see too much, as bits: every pair is asked.
    bit = {kind: {i: 1 << n for n, i in enumerate(ids)} for kind, ids in universe.items()}
    owns = {a: sum(bit[s.kind][i] for i in s.own) for a, s in surfaces.items()}
    refuses = {
        a: sum(bit[s.kind][i] for i in s.grows_by(universe[s.kind])) for a, s in surfaces.items()
    }

    def apart(a: str, b: str) -> bool:
        return surfaces[a].kind != surfaces[b].kind or bool(
            refuses[a] & owns[b] or refuses[b] & owns[a]
        )

    degree = {a: sum(apart(a, b) for b in surfaces) for a in surfaces}
    sets: list[list[str]] = []
    for name in sorted(surfaces, key=lambda n: (n != DEFAULT_AGENT, -degree[n], n)):
        home = next((m for m in sets if not any(apart(name, other) for other in m)), None)
        if home is None:
            sets.append([name])
        else:
            home.append(name)
    joined = [(m, frozenset(i for n in m for i in surfaces[n].own)) for m in sets]
    return {name: listed for members, listed in joined for name in members}


@dataclass(frozen=True)
class _Groups:
    """One read of the installed agents' files: their surfaces and the lists made of them.
    *others* are the agents a start asked for that are not among them as it runs them."""

    surfaces: dict[str, Surface]
    lists: dict[str, frozenset[str]]
    others: frozenset[tuple[str, Surface]] = frozenset()


#: The last read, per settings and kind of chat. Read again when an agent starts with a
#: surface that neither it nor its ``others`` holds; the lock has the chats that start
#: together wait for one read. Every caller is on a worker thread.
_GROUPS: dict[tuple[Any, bool], _Groups] = {}
_GROUPS_LOCK = threading.Lock()
_MAX_OTHERS: Final = 256
#: The reads kept: both kinds of chat under the settings in use and the ones before them.
_MAX_GROUPS: Final = 4


def _groups(
    tool_search: "ToolSearchSettings",
    session_key: str,
    outdated: Callable[[_Groups], bool],
    asks: tuple[str, Surface] | None = None,
) -> _Groups:
    """The groups held for this kind of chat, made again when *outdated* says so. *asks* is
    the agent a start runs, noted among the others when the read does not hold it."""
    key = (tool_search, kas_engine_loader._is_dashboard_chat(session_key))
    with _GROUPS_LOCK:
        held = _GROUPS.get(key)
        if held is None or outdated(held):
            surfaces = _installed(tool_search, session_key)
            others = held.others if held and len(held.others) < _MAX_OTHERS else frozenset()
            if asks is not None and surfaces.get(asks[0]) != asks[1]:
                others |= {asks}
            _GROUPS.pop(key, None)
            held = _GROUPS[key] = _Groups(surfaces, groups(surfaces), others)
            while len(_GROUPS) > _MAX_GROUPS:
                del _GROUPS[next(iter(_GROUPS))]
        return held


def _group_list(
    tool_search: "ToolSearchSettings", agent: str, mine: Surface, session_key: str
) -> frozenset[str]:
    from kiro_crew.agent_files import is_mate_service_agent

    def outdated(held: _Groups) -> bool:
        # A Bot's chat and its worker run files of another folder, never an installed one.
        if is_mate_service_agent(agent):
            return False
        return held.surfaces.get(agent) != mine and (agent, mine) not in held.others

    held = _groups(tool_search, session_key, outdated, (agent, mine))
    if held.surfaces.get(agent) == mine:
        return held.lists[agent]
    # Its folder's own file, not an installed one: the first group of its kind whose list
    # fits, where an installed one like it would be, else alone.
    for name, listed in held.lists.items():
        if held.surfaces[name].kind == mine.kind and mine.fits(listed):
            return listed
    return mine.own


def _installed(tool_search: "ToolSearchSettings", session_key: str) -> dict[str, Surface]:
    """The surface of every agent of the user's own folder that has one. What every agent
    asks alike is read once, and an agent nothing changed for keeps its last answer."""
    from kiro_crew.acp.default_crew_servers import one_pass
    from kiro_crew.agent_discovery import agents_dir_revision_scope, list_agents
    from kiro_crew.config.paths import kiro_agents_dir

    found: dict[str, Surface] = {}
    with one_pass(), agents_dir_revision_scope():
        reads = _Reads(None, session_key)
        names = [agent.name for agent in list_agents(kiro_agents_dir())]
        _scan_once(kiro_agents_dir(), names)
        for name in names:
            try:
                surface = _surface(tool_search, name, None, session_key, reads)
            except Exception:  # noqa: BLE001 - one unreadable file keeps its own engine
                continue
            if surface is not None:
                found[name] = surface
    for gone in [k for k in _LAST if k[0] == reads.kind and k[1] not in names]:
        del _LAST[gone]
    return found


def _scan_once(agents_dir: Path, names: list[str]) -> None:
    """Answer the KAS projection's look-up of every one of *names* from one read of the
    folder. Its memo (``kas_agents._SPEC_SCAN_MEMO``) otherwise reads every file again for
    each name it has not seen: for 87 agents, 7,569 reads."""
    from kiro_crew import agent_discovery, agent_spec_pins
    from kiro_crew.acp import kas_agents

    if not names:
        return
    pins = agent_spec_pins.spec_pins()

    # Labelled as the look-up it answers for (``kas_agents._declared_spec``).
    def one(name: str, rows: Any = None) -> tuple[Path, dict[str, Any]] | None:
        claim = agent_discovery.declared_spec_claim(
            agents_dir,
            name,
            operation="kas_agent_projection",
            source="unknown",
            pins=pins,
            parsed_rows=rows,
        )
        return None if claim is None else (claim.path, claim.spec)

    def every() -> dict[str, tuple[Path, dict[str, Any]] | None]:
        rows = [
            (
                agent_discovery._read_agent_spec(
                    path, operation="kas_agent_projection", source="unknown"
                ),
                path,
            )
            for path in agent_discovery.iter_agent_spec_files(agents_dir)
        ]
        found = {}
        for name in names:
            # A name two files contest is left to its own look-up, which refuses it.
            with contextlib.suppress(agent_discovery.AmbiguousAgentSpecError):
                found[agent_spec_pins.pinned_memo_key(name, pins)] = one(name, rows)
        return found

    first = names[0]
    with contextlib.suppress(OSError, agent_discovery.AmbiguousAgentSpecError):
        kas_agents._SPEC_SCAN_MEMO.get(
            agents_dir,
            agent_spec_pins.pinned_memo_key(first, pins),
            lambda: one(first),
            prefill=every,
        )


#: The last answer per kind of chat and installed agent, with all it was made from. Written
#: and read under :data:`_GROUPS_LOCK`.
_LAST: dict[tuple[bool, str], tuple[Any, Surface]] = {}


class _Reads:
    """What the agents of one pass ask alike, read once: the host's answers to the gate, the
    settings files' server names, the sub-agent preview, each spec."""

    #: The gate's rows (``kas_engine_loader.GATE_ROWS``) no spec decides.
    _HOST_ROWS = frozenset(
        {"founder_is_dashboard_chat", "no_operator_mandatory_mcps", "engine_gives_loader"}
    )

    def __init__(self, work_dir: str | Path | None, session_key: str) -> None:
        self.work_dir = work_dir
        self.session_key = session_key
        self.kind = kas_engine_loader._is_dashboard_chat(session_key)
        self._once: dict[Any, Any] = {}

    def once(self, key: Any, read: Callable[[], _T]) -> _T:
        if key not in self._once:
            self._once[key] = read()
        return cast("_T", self._once[key])

    def spec(self, agent: str) -> tuple[dict[str, Any], tuple[str, ...]]:
        """*agent*'s spec and the servers Kiro Crew added to it."""
        return self.once(("spec", agent), lambda: _spec(agent, self.work_dir))

    def engine_version(self) -> str:
        return self.once(
            "version", lambda: chat_runtime_sharing_fabric._bundle_engine_version() or ""
        )

    def subagents_preview(self) -> bool:
        from kiro_crew.acp.kas_engine_subagents import kas_subagents_preview_on
        from kiro_crew.config import live

        return self.once("preview", lambda: kas_subagents_preview_on(live.adopted()))

    def tools(self, server: str) -> tuple[str, ...] | None:
        from kiro_crew.acp.runtime_spawn_launch import _known_server_tool_names

        def read() -> tuple[str, ...] | None:
            names = _known_server_tool_names(server)
            return None if names is None else tuple(names)

        return self.once(("tools", server), read)

    def defers(self, agent: str, spec: dict[str, Any]) -> bool:
        """``kas_engine_loader.defers_behind_engine_loader`` for *agent*: its own rows, the
        ones that read only the host asked once. A chat's own start asks it for itself."""
        where = str(self.work_dir) if self.work_dir else None
        engine = SimpleNamespace(bundle_engine_version=self.engine_version())
        rows = kas_engine_loader._gate_rows(
            engine, agent, spec, self.session_key, ACP_BACKEND_KAS, where
        )
        if tuple(name for name, _ in rows) != kas_engine_loader.GATE_ROWS:
            return False
        try:
            for name, clear in rows:
                if name in self._HOST_ROWS:
                    clear = partial(self.once, name, clear)
                elif name == "no_server_named_as_a_loader_tag":
                    clear = partial(self._names_no_loader_tag, spec, where)
                if clear() is not True:
                    return False
        except Exception:  # noqa: BLE001 - any doubt keeps every tool loaded, as the gate says
            return False
        return True

    def _names_no_loader_tag(self, spec: dict[str, Any], where: str | None) -> bool:
        named = kas_engine_loader._server_named_as_a_loader_tag
        servers = spec.get("mcpServers")
        return not self.once("files", lambda: named({}, where)) and all(
            kas_engine_loader_survives([f"@{name}"])
            for name in (servers if isinstance(servers, dict) else ())
        )


def _surface(
    tool_search: "ToolSearchSettings | None",
    agent: str,
    work_dir: str | Path | None,
    session_key: str,
    reads: _Reads | None = None,
) -> Surface | None:
    """*agent*'s own surface, or ``None`` when its spec does not decide one: it mounts no
    tool, or names no loader and is not the file a session of it runs. *reads* is a pass
    over the installed agents; without one the spec and the gate are the handshake's own
    (``runtime_spawn_launch._handshake_client_capabilities``), read for this chat, so a
    chat that joins passed every row its founder passed."""
    from kiro_crew.agent_discovery import spec_is_toolless

    if tool_search is None:
        return None
    asked = reads or _Reads(work_dir, session_key)
    spec, added = asked.spec(agent) if reads else _spec(agent, work_dir, session_key)
    loader = spec_grants_tool_search(spec)
    if spec_is_toolless(spec) or (not loader and kas_engine_loader._has_app(session_key, agent)):
        return None
    defers = False
    if tool_search.enabled and not loader:
        if reads is not None:
            defers = reads.defers(agent, spec)
        else:
            engine = SimpleNamespace(bundle_engine_version=asked.engine_version())
            where = str(work_dir) if work_dir else None
            defers = kas_engine_loader.defers_behind_engine_loader(
                engine, agent, spec, session_key, ACP_BACKEND_KAS, where
            )
    kind = _kind(tool_search, spec, defers)
    targets = _targets(agent, spec, asked)
    if reads is None:
        mine = _made(agent, spec, added, kind, targets, asked)
        report = _report_tool(mine.own, _patterns(agent, spec), session_key)
        return replace(mine, own=mine.own.union(report))
    declared = spec.get("mcpServers")
    servers = sorted(declared) if isinstance(declared, dict) else []
    made_from = (
        json.dumps(spec, sort_keys=True, default=str),
        added,
        kind,
        targets,
        tuple((name, asked.tools(name)) for name in servers) if kind == DIRECT else (),
    )
    last = _LAST.get((asked.kind, agent))
    if last is None or last[0] != made_from:
        last = made_from, _made(agent, spec, added, kind, targets, asked)
        _LAST[asked.kind, agent] = last
    return last[1]


def _made(
    agent: str,
    spec: dict[str, Any],
    added: tuple[str, ...],
    kind: str,
    targets: tuple[str, ...],
    reads: _Reads,
) -> Surface:
    reach = (*_patterns(agent, spec), *targets)
    own = _own_list(kind, agent, spec, added, reads.tools) or _app_tools(agent, reach)
    return Surface(
        kind,
        frozenset(own),
        _EVERYTHING if "*" in reach else tuple(sorted(set(reach))),
    )


def _kind(tool_search: "ToolSearchSettings", spec: dict[str, Any], defers: bool) -> str:
    """Which of the three *spec* is. *defers*: its own engine keeps its MCP tools behind the
    engine's loader, which only a spec that names none does."""
    if defers:
        return DEFERS
    return LOADER if tool_search.enabled and spec_grants_tool_search(spec) else DIRECT


def _spec(
    agent: str, work_dir: str | Path | None, session_key: str = ""
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """*agent*'s spec as a session of it runs it, and the servers Kiro Crew added to it.
    With the *session_key* of a chat's own start, as its handshake reads it
    (``runtime_spawn_launch._projected_spawn_spec``): a Bot's worker with the Bot's own
    file merged in, a required run's app agent without the loader."""
    from kiro_crew.acp.default_crew_servers import crew_added_servers
    from kiro_crew.acp.harness.kas import (
        MATE_WORKER_AGENT,
        mate_worker_projection,
        resolve_projected_spec,
    )
    from kiro_crew.config.paths import kiro_agents_dir
    from kiro_crew.required_harness import session_pick

    spec, prompt_dir = resolve_projected_spec(
        kiro_agents_dir(), agent, work_dir, app_loader=session_pick(session_key) is None
    )
    if agent == MATE_WORKER_AGENT and session_key:
        spec = mate_worker_projection(spec, prompt_dir, session_key)
    return spec, crew_added_servers(agent, spec)


def _own_list(
    kind: str,
    agent: str,
    spec: dict[str, Any],
    added: tuple[str, ...],
    tools: Callable[[str], Iterable[str] | None],
) -> list[str]:
    """What the handshake would send for *spec* alone. *tools*: the names Crew holds of a server."""
    from kiro_crew.acp.harness._common import operator_mandatory_mcps

    if kind == DEFERS:
        return kas_engine_loader.never_defer_ids(agent, spec, added)
    if kind == LOADER and operator_mandatory_mcps() is not None:
        return []  # the operator's own list decides what stays direct
    if kind == LOADER:
        return job_tool_ids(agent, spec, custom=bool(added))
    if added:
        return custom_agent_never_defer_ids(spec, tools, added)
    return sorted({*loaderless_never_defer_ids(spec, tools), *session_server_job_ids(agent, spec)})


def _app_tools(agent: str, reach: Iterable[str]) -> list[str]:
    """What the engine of an installed app's agent is sent: the default agent's job tools it
    reaches. It has no row of its own, and Kiro Crew gives it the loader so that it shares,
    which alone would hide every tool of it. So it always fits the engine of the ordinary
    chats, and sees the same tools on any other. Told by its file, as the loader is
    (``kas_app_loader.registered_by_app``)."""
    from kiro_crew.acp.harness._common import operator_mandatory_mcps
    from kiro_crew.acp.kas_agents import _declared_spec
    from kiro_crew.acp.kas_app_loader import registered_by_app
    from kiro_crew.config.paths import kiro_agents_dir

    tools = reached(reach, JOB_TOOLS[DEFAULT_AGENT])
    if not tools or operator_mandatory_mcps() is not None:
        return []
    declared = _declared_spec(kiro_agents_dir(), agent)
    return tools if declared and registered_by_app(agent, declared[0]) else []


def _report_tool(own: Collection[str], patterns: Iterable[str], session_key: str) -> list[str]:
    """``work_report``, for the chat of a conductor another session opened: it hands its
    result in with it, and behind the loader the load resends the whole conversation. Any
    other conductor seldom needs it, and its definition is a tenth of their list."""
    if _READS_ITEM not in own or _REPORTS_ITEM in own:
        return []
    leases = cast("FabricRuntimeOwnership", runtime_ownership.table())
    return reached(patterns, [_REPORTS_ITEM]) if leases.is_dispatched_chat(session_key) else []


def _patterns(agent: str, spec: dict[str, Any]) -> tuple[str, ...]:
    """*spec*'s ``tools`` as the projection hands them to the engine, with the server a
    Bot's chat mounts beside its file."""
    from kiro_crew.platform.tool_names import expand_kiro_cli_tool_names

    tools = (_session_mounted_spec(agent, spec) or {}).get("tools")
    if not isinstance(tools, list) or "*" in tools:
        return _EVERYTHING
    return tuple(expand_kiro_cli_tool_names([t for t in tools if isinstance(t, str) and t]))


def _targets(agent: str, spec: dict[str, Any], reads: _Reads) -> tuple[str, ...]:
    """What the agents *agent*'s sub-agent tool may start here reach: a native sub-agent runs
    on this engine, under this list. One whose file is not known may reach everything."""
    from kiro_crew.acp.kas_engine_native import _mounts_a_subagent_tool, _registered
    from kiro_crew.subagent import spawn_allowlist

    if reads.subagents_preview():
        return _EVERYTHING
    if not _mounts_a_subagent_tool(spec):
        return ()
    globs = spawn_allowlist(spec)
    if globs is None:
        return _EVERYTHING
    reach: set[str] = set()
    for name in _registered(agent, globs, reads.work_dir):
        try:
            reach.update(_patterns(name, reads.spec(name)[0]))
        except Exception:  # noqa: BLE001 - an agent of the engine's own, or unreadable
            return _EVERYTHING
    return _EVERYTHING if "*" in reach else tuple(sorted(reach))


def _text(tool_search: "ToolSearchSettings", kind: str, listed: Collection[str]) -> str:
    granted = kind == LOADER
    return _keyed(
        kind, kas_client_meta_settings(tool_search, loader_granted=granted, never_defer=listed)
    )


def _keyed(kind: str, settings: dict[str, Any]) -> str:
    return f"{SURFACE_PREFIX}{kind}:" + json.dumps(settings, sort_keys=True, separators=(",", ":"))


def _settings(text: str) -> tuple[str, dict[str, Any]]:
    """The kind and the ``toolSearch`` settings in a key value, empty in one that holds an
    agent's spec."""
    if not text.startswith(SURFACE_PREFIX):
        return "", {}
    kind, _, settings = text[len(SURFACE_PREFIX) :].partition(":")
    return kind, json.loads(settings)["toolSearch"]


def _listed(text: str) -> frozenset[str]:
    """The ``neverDefer`` list of a key value, empty when a loader's engine is sent none."""
    return frozenset(_settings(text)[1].get("neverDefer", ()))


def _but_the_list(text: str) -> tuple[str, dict[str, Any]]:
    kind, settings = _settings(text)
    return kind, {name: value for name, value in settings.items() if name != "neverDefer"}


def same_but_the_list(one: Hashable, other: Hashable) -> bool:
    """Whether two lease keys are equal or differ in the list of up-front tools alone. An
    engine of the one then serves a chat of the other, which only sees other tools up front."""
    if one == other:
        return True
    kind = chat_runtime_sharing_fabric.ChatRuntimeKey
    if not (isinstance(one, kind) and isinstance(other, kind)):
        return False
    rest = _but_the_list(one.spec_generation)
    return (
        rest[0] != ""
        and rest == _but_the_list(other.spec_generation)
        and replace(one, spec_generation="") == replace(other, spec_generation="")
    )
