"""Which KAS chats whose agent names no ``tool_search`` may share an engine.

KAS reads ``toolSearch`` once per process, at ``initialize``: a later ``initialize`` and a
session's own settings change nothing (run on 0.66.179). ``neverDefer`` there only decides
which of a session's granted tools are described up front: every other granted one is in
that session's catalogue, which holds its own agent's tools alone. So one engine can serve
agents that would each send another list, when its list describes no more to any of them.

A chat's :class:`Surface` is what its engine would be sent for it alone and what its agent
reaches. A list **fits** it when it holds all of its own and nothing else its agent, or an
agent its sub-agent tool starts here, reaches: the prompt is then the one its own engine
would have built. :func:`groups` splits the installed agents, by that rule and no name, into
sets whose joined lists fit every member.

The key of such a chat holds the settings its engine is sent, in place of its agent and
spec. :func:`deferral_surface` picks them before the placement; :func:`list_to_send` sends
them; :func:`surface_of` answers what an engine was in fact sent. Every one of them asks the
fit again on the spec as it stands, so a group list is only ever a choice among lists that
are right. An installed, edited or removed agent makes another joined list: the next start
its old engine does not fit founds one, and the engines there are serve on. Fabric-only.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
from collections.abc import Collection, Iterable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final

from kiro_crew.acp import chat_runtime_sharing_fabric, kas_engine_loader
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.tool_search import (
    _kas_pattern_matches,
    custom_agent_never_defer_ids,
    job_tool_ids,
    kas_client_meta_settings,
    loaderless_never_defer_ids,
    spec_grants_tool_search,
)

if TYPE_CHECKING:
    from kiro_crew.agent_sdk.tool_search import ToolSearchSettings

logger = logging.getLogger(__name__)

SURFACE_PREFIX: Final = "tool-search:"
#: The two answers a spec that names no loader gets (``acp.kas_engine_loader``): its MCP
#: tools wait behind the engine's loader, or are all described up front. An engine is one
#: or the other: a deferring one hosts no sub-agent.
DEFERS: Final = "defers"
DIRECT: Final = "direct"
_EVERYTHING: Final = ("*",)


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
    server, _, tool = tool_id.partition("::")
    tags = ("@mcp", f"@{server}", f"@{server}/{tool}")
    return not names.isdisjoint(tags) or any(
        (
            _kas_pattern_matches(p, "", tags)
            if p.startswith("@")
            else "*" in p or "?" in p or p == tool or p.endswith(f"_{tool}")
        )
        for p in loose
    )


def deferral_surface(
    tool_search: "ToolSearchSettings | None",
    agent: str,
    work_dir: str | Path | None,
    session_key: str,
    live: Collection[str] = (),
) -> str:
    """The key value of a KAS chat of *agent*, or ``""`` to keep its agent and spec keyed.

    *live* are the values running engines hold. The group's own list comes first when an
    engine has it, then any live one that fits, then the group's list for a new engine.
    Blocking.
    """
    try:
        mine = _surface(tool_search, agent, work_dir, session_key)
        if mine is None or tool_search is None:
            return ""
        group = _text(tool_search, mine.kind, _group_list(tool_search, agent, mine, session_key))
        if group in live:
            return group
        # Only the list may differ: the kind and the thresholds are this chat's.
        for text in sorted(live):
            listed = _listed(text)
            if _text(tool_search, mine.kind, listed) == text and mine.fits(listed):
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
    keyed = _FOUNDING.get()
    listed = _listed(keyed)
    kind = DEFERS if runtime.defers_mcp_tools else DIRECT
    if not spec or not keyed.startswith(f"{SURFACE_PREFIX}{kind}:"):
        return own
    reach = _reach(runtime._agent, spec, runtime._work_dir)
    return sorted(listed) if Surface(kind, frozenset(own), reach).fits(listed) else own


def surface_of(runtime: Any) -> str:
    """The key value for what *runtime* was sent at its handshake, ``""`` when its founder's
    spec names the loader or no Tool Search setting went out."""
    wire = getattr(runtime, "_tool_search_wire", None)
    if not isinstance(wire, dict) or wire.get("toolSearch", {}).get("enabled", True):
        return ""
    return _keyed(DEFERS if getattr(runtime, "defers_mcp_tools", False) is True else DIRECT, wire)


def child_outgrows(
    runtime: Any,
    parent: tuple[str, str | Path | None, str],
    child: tuple[str, str | Path | None, str],
) -> bool:
    """Whether a sub-agent or step on its chat's engine would see more tools up front than
    both its own engine and its chat's own would show it. *parent* and *child* are each an
    agent, a folder and a session key. An unreadable one would. Blocking."""
    listed = _listed(surface_of(runtime))
    if not listed:
        return False
    try:
        agent, work_dir, session_key = child
        spec, added = _spec(agent, work_dir)
        own = (
            job_tool_ids(agent, spec, custom=bool(added))
            if spec_grants_tool_search(spec)
            else _own_list(agent, spec, added, defers=False)
        )
        grown = Surface(DIRECT, frozenset(own), _patterns(spec)).grows_by(listed)
        if not grown:
            return False
        chat = _surface(runtime._tool_search, *parent)
        return chat is None or not chat.own.issuperset(grown)
    except Exception:  # noqa: BLE001 - unreadable: an engine of its own
        logger.debug("what %s would see up front is unreadable", child[0], exc_info=True)
        return True


def groups(surfaces: dict[str, Surface]) -> dict[str, frozenset[str]]:
    """The list each agent's engine is sent: its group's joined one.

    The rule is pairwise, so the joined list fits every member when each two members' lists
    fit each other. Greedy and in a fixed order, the most refused first, so every gateway
    start and every folder make the same groups.
    """
    universe = {
        kind: sorted({i for s in surfaces.values() if s.kind == kind for i in s.own})
        for kind in (DEFERS, DIRECT)
    }
    refuses = {name: set(s.grows_by(universe[s.kind])) for name, s in surfaces.items()}

    def apart(a: str, b: str) -> bool:
        return (
            surfaces[a].kind != surfaces[b].kind
            or not refuses[a].isdisjoint(surfaces[b].own)
            or not refuses[b].isdisjoint(surfaces[a].own)
        )

    degree = {a: sum(apart(a, b) for b in surfaces) for a in surfaces}
    sets: list[list[str]] = []
    for name in sorted(surfaces, key=lambda n: (-degree[n], n)):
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


def _group_list(
    tool_search: "ToolSearchSettings", agent: str, mine: Surface, session_key: str
) -> frozenset[str]:
    key = (tool_search, kas_engine_loader._is_dashboard_chat(session_key))
    with _GROUPS_LOCK:
        held = _GROUPS.get(key)
        if held is None or (held.surfaces.get(agent) != mine and (agent, mine) not in held.others):
            surfaces = _installed(tool_search, session_key)
            others = held.others if held and len(held.others) < _MAX_OTHERS else frozenset()
            if surfaces.get(agent) != mine:
                others |= {(agent, mine)}
            held = _GROUPS[key] = _Groups(surfaces, groups(surfaces), others)
    if held.surfaces.get(agent) == mine:
        return held.lists[agent]
    # Its folder's own file, not an installed one: any group whose list fits, else alone.
    fitting = (g for g in sorted(set(held.lists.values()), key=sorted) if mine.fits(g))
    return next(fitting, mine.own)


def _installed(tool_search: "ToolSearchSettings", session_key: str) -> dict[str, Surface]:
    """The surface of every agent of the user's own folder that has one."""
    from kiro_crew.agent_discovery import list_agents
    from kiro_crew.build_reuse import in_one_build
    from kiro_crew.config.paths import kiro_agents_dir

    def read() -> dict[str, Surface]:
        found: dict[str, Surface] = {}
        for agent in list_agents(kiro_agents_dir()):
            try:
                surface = _surface(tool_search, agent.name, None, session_key)
            except Exception:  # noqa: BLE001 - one unreadable file keeps its own engine
                continue
            if surface is not None:
                found[agent.name] = surface
        return found

    return in_one_build(read)


def _surface(
    tool_search: "ToolSearchSettings | None",
    agent: str,
    work_dir: str | Path | None,
    session_key: str,
) -> Surface | None:
    """*agent*'s own surface, or ``None`` when its spec does not decide one: it names the
    loader, mounts no tool, or is not the file a session of it runs."""
    from kiro_crew.agent_discovery import spec_is_toolless
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    if tool_search is None or not tool_search.enabled or agent == MATE_WORKER_AGENT:
        return None
    spec, added = _spec(agent, work_dir)
    if (
        spec_grants_tool_search(spec)
        or spec_is_toolless(spec)
        or kas_engine_loader._has_app(session_key, agent)
    ):
        return None
    engine = SimpleNamespace(
        bundle_engine_version=chat_runtime_sharing_fabric._bundle_engine_version() or ""
    )
    # The gate is the handshake's (``runtime_spawn_launch._handshake_client_capabilities``),
    # asked for this chat, so a chat that joins passed every row its founder passed.
    defers = kas_engine_loader.defers_behind_engine_loader(
        engine, agent, spec, session_key, ACP_BACKEND_KAS, str(work_dir) if work_dir else None
    )
    own = _own_list(agent, spec, added, defers=defers)
    return Surface(DEFERS if defers else DIRECT, frozenset(own), _reach(agent, spec, work_dir))


def _spec(agent: str, work_dir: str | Path | None) -> tuple[dict[str, Any], tuple[str, ...]]:
    from kiro_crew.acp.default_crew_servers import crew_added_servers
    from kiro_crew.acp.harness.kas import resolve_projected_spec
    from kiro_crew.config.paths import kiro_agents_dir

    spec, _ = resolve_projected_spec(kiro_agents_dir(), agent, work_dir)
    return spec, crew_added_servers(agent, spec)


def _own_list(
    agent: str, spec: dict[str, Any], added: tuple[str, ...], *, defers: bool
) -> list[str]:
    """What the handshake would send for *spec* alone."""
    from kiro_crew.acp.runtime_spawn_launch import _known_server_tool_names

    if defers:
        return kas_engine_loader.never_defer_ids(agent, spec, added)
    if added:
        return custom_agent_never_defer_ids(spec, _known_server_tool_names, added)
    return loaderless_never_defer_ids(spec, _known_server_tool_names)


def _patterns(spec: dict[str, Any]) -> tuple[str, ...]:
    """*spec*'s ``tools`` as the projection hands them to the engine."""
    from kiro_crew.platform.tool_names import expand_kiro_cli_tool_names

    tools = spec.get("tools")
    if not isinstance(tools, list) or "*" in tools:
        return _EVERYTHING
    return tuple(expand_kiro_cli_tool_names([t for t in tools if isinstance(t, str) and t]))


def _reach(agent: str, spec: dict[str, Any], work_dir: str | Path | None) -> tuple[str, ...]:
    """What *agent* reaches, and what each agent its sub-agent tool may start here does: a
    native sub-agent runs on this engine, under this list. One whose file is not known may
    reach everything."""
    from kiro_crew.acp.harness.kas import resolve_projected_spec
    from kiro_crew.acp.kas_engine_native import _mounts_a_subagent_tool, _registered
    from kiro_crew.acp.kas_engine_subagents import kas_subagents_preview_on
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.paths import kiro_agents_dir
    from kiro_crew.subagent import spawn_allowlist

    reach = _patterns(spec)
    if kas_subagents_preview_on(KiroCrewConfig.load()):
        return _EVERYTHING
    if not _mounts_a_subagent_tool(spec):
        return tuple(sorted(set(reach)))
    globs = spawn_allowlist(spec)
    if globs is None:
        return _EVERYTHING
    for name in _registered(agent, globs, work_dir):
        try:
            reach += _patterns(resolve_projected_spec(kiro_agents_dir(), name, work_dir)[0])
        except Exception:  # noqa: BLE001 - an agent of the engine's own, or unreadable
            return _EVERYTHING
    return _EVERYTHING if "*" in reach else tuple(sorted(set(reach)))


def _text(tool_search: "ToolSearchSettings", kind: str, listed: Collection[str]) -> str:
    return _keyed(
        kind, kas_client_meta_settings(tool_search, loader_granted=False, never_defer=listed)
    )


def _keyed(kind: str, settings: dict[str, Any]) -> str:
    return f"{SURFACE_PREFIX}{kind}:" + json.dumps(settings, sort_keys=True, separators=(",", ":"))


def _listed(text: str) -> frozenset[str]:
    """The ``neverDefer`` list of a key value."""
    if not text.startswith(SURFACE_PREFIX):
        return frozenset()
    settings = json.loads(text[len(SURFACE_PREFIX) :].partition(":")[2])
    return frozenset(settings["toolSearch"]["neverDefer"])
