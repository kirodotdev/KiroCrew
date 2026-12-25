"""``worker_capabilities``: what a worker this caller dispatches could reach, read first.

``GET /api/session-control/worker-capabilities[?agent=&query=]`` answers, for the
calling session, the MCP server names of the worker its next ``session_create`` /
``work_dispatch`` would open (:func:`kiro_crew.mate_capability_catalog.lookup`),
or, with a ``query``, whether that worker has a matching server, tool or skill. So
a conductor checks before it hands work off, or before it tells the user something
is not available, instead of learning it from the dispatch result.

A conductor's own skill scope is its mapping, so a skill only its worker reaches is
one it cannot see. For a ``query`` the answer therefore names the matching skill
keys in the worker's scope and the installed ones outside it
(:func:`_worker_skill_keys`, :func:`kiro_crew.mate_capability_catalog.lookup_skills`):
keys only, and no skill is loaded into the caller.

Which worker is the one ``session_create`` would open for the same ``agent``:

* a Bot's own chat, or its worker holding the conducting kit, hands off to the
  Bot's worker whatever agent it names (``session_create._hands_off_to_own_worker``),
  so the answer is that worker's projected spec (``mate_worker.member_worker_spec``);
* any other caller gets the spec the session MCP translation reads for *agent*
  (the caller's own agent when none is named, resolved as ``session_create``
  resolves it) in the caller's project, as a session on the worker's backend
  reads it (``agent_sdk.worker_session_spec``).

With the Runtime Fabric on, either way the names are ``worker_mcp_selection.offer``'s
over that spec, the list the caller's dispatch checks ``mcp_servers`` against (its own
narrowing applied, a scope-switched-off server left out), plus the servers every
worker keeps. Off, every server the spec lets its worker call, as on main.

A read: it changes nothing and leads to no card. The caller passes the gates a
targetless session-control verb passes (``session_status``'s): the internal secret
(``_require_internal``), then ``refuse_caller_identity`` and ``refuse_caller_surface``
(session control on or a dispatch bypass, no unattended, incognito, temporary,
app-scoped or channel-linked caller), so a channel-mirrored chat cannot post the
user's server or skill names into a shared thread. The answer is about its own
next worker only.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING, Any, NamedTuple

from aiohttp import web

from kiro_crew.dashboard.handlers.session_control import _counted, _refusal, _require_internal
from kiro_crew.edition_locks import runtime_fabric_on

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: Longest ``agent`` taken. A name, never a path: the spec lookup refuses a
#: path-shaped one too (``agent_parts.spec_lookup``), this only answers it plainly.
_AGENT_MAX = 128
_NOT_A_NAME = re.compile(r"[/\\\x00-\x1f\x7f]")
_BACKEND_MAX = 64


def _bad_request(code: str, error: str) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=400)


def loads_through_a_worker(session_key: str, fallback_agent: str, provider: Any) -> bool:
    """Whether this chat hands skill work to a worker whose skill scope is not its own.

    A Bot's own chat and the goal conductors: the chats that mount
    ``worker_capabilities`` and read the rule to ask it for a skill they cannot
    load. The template is resolved as ``session_skill_globs`` resolves the scope
    the caller searched. A Bot's chat gets that tool only from the session-control
    mount, so its live *provider* must have taken it; the goal conductors' specs
    carry it. Blocking.
    """
    from kiro_crew.dashboard.session_control_parts.caller_access import CONDUCTOR_AGENTS
    from kiro_crew.execution_context import read_session_execution
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT

    execution = read_session_execution(session_key) if session_key else None
    template = execution.template_id if execution and execution.template_id else fallback_agent
    if template == MATE_CONDUCTOR_AGENT:
        return getattr(provider, "member_dispatch_mounted", None) is True
    return template in CONDUCTOR_AGENTS


def _own_worker_member(slot: Any, agent: str, kit: bool) -> str:
    """The Bot whose worker this caller's dispatch of *agent* opens, else ``""``.

    *kit* is :func:`mate_worker_conducts.holds_conducting_kit` for the caller, as
    ``session_create`` reads it. Blocking.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.crewmate_approval import crewmate_name_for
    from kiro_crew.dashboard.session_control_parts.session_create import (
        _hands_off_to_own_worker,
    )
    from kiro_crew.execution_context import read_session_execution

    execution = read_session_execution(slot_history_key(slot))
    if not _hands_off_to_own_worker(execution, agent, "", kit):
        return ""
    return crewmate_name_for(KiroCrewConfig.load(), execution)


def _backend(backend: str) -> str:
    """The runtime id of the backend the worker spawns on: *backend* as a caller
    names it (``kiro`` is the stored spelling of the runtime ``""``), translated as
    ``agent.acp_backend`` is (``agent_sdk.backends.resolve_selected_backend``), else
    the configured ``agent.acp_backend``, already in runtime form.

    shortcut: a per-agent or per-crew backend pin is not read, only the caller's
    explicit backend or the global one; read the pin if a lookup is reported wrong.
    Blocking (a config read).
    """
    from kiro_crew.agent_sdk.backends import backend_from_stored, resolve_selected_backend
    from kiro_crew.config.loader import KiroCrewConfig

    if backend:
        return resolve_selected_backend(backend_from_stored(backend))
    return str(KiroCrewConfig.load().agent.acp_backend or "")


def _spec_agent(name: str, project: str | None) -> str:
    """The kiro agent a session of *name* runs, resolved as ``session_create`` resolves it.

    A crew member's name is its roster key, not a spec file, so it maps to its bound
    agent (``config.loader_agents.resolve_agent_bindings``); the stock worker is a
    template pick, as ``session_create`` reads a bare pick of it. ``""`` when the name
    resolves to no agent. Blocking (a config read).
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.loader_agents import resolve_agent_bindings
    from kiro_crew.dashboard.session_control_parts.session_create import _STOCK_WORKER_AGENT

    # An empty name is the default agent, as ``session_create`` resolves it.
    bindings = resolve_agent_bindings(
        KiroCrewConfig.load(),
        name,
        project,
        validate_memory_files=False,
        selection_kind="template" if name == _STOCK_WORKER_AGENT else "",
    )
    return str(bindings.kiro_agent or "") if bindings.requested_resolved else ""


class _Worker(NamedTuple):
    """The worker a lookup answers for, as :func:`_answer` resolved it."""

    #: The template its session runs.
    agent: str
    #: The ``config.agents`` name of the Bot whose own worker it is, else ``""``.
    member: str
    project: str | None
    #: The runtime id of the backend it starts on; ``None`` is its Bot's own.
    backend: str | None
    spec: dict[str, Any]


def _worker_skill_keys(skills: Any, worker: _Worker) -> tuple[set[str], set[str]] | None:
    """The skill keys *worker* reaches and the keys installed here, else ``None``.

    The worker's scope is read as ``session_create(skills=...)`` reads a child's
    (``worker_trigger_skills.unknown_keys``): ``agent_discovery.child_skill_globs``
    for its template (a Bot's worker on its Bot's own file), then the keys *skills*
    lists under those globs, the ones ``skill_search`` serves that worker. No globs
    is the whole catalog. Two things differ from that check, because this answers
    "can it load the skill" and not "may its trigger fire":

    * the harness is always the one the worker starts on: its ``backend``, the
      caller's pick or the configured one, and for a Bot's worker with no pick its
      Bot's own (``mate_worker.crewmate_worker_backend``);
    * a skill mapped from outside the catalog's own trees counts, and so do the
      skills the worker's harness loads by itself, whatever the worker maps
      (``agent_sdk.harness_skills.self_loaded_skill_names``): on KAS the default
      trees, or for a mapped worker the skills its own ``permissions`` allow by
      name. A harness names a skill by its front matter and the catalog by its
      key, so a catalog skill the harness loads under that name counts as reached
      too, never as one to add.

    ``None`` when the answer would be a guess: the scope or the Bot's backend
    cannot be resolved, or the catalog is still building, where a partial list
    reads a skill the worker has as missing. Blocking.
    """
    # Read at call time from the facade, which is the patch surface tests use.
    from kiro_crew.agent_discovery import child_skill_globs
    from kiro_crew.agent_sdk.drivers.acp import provider_label_for_backend
    from kiro_crew.agent_sdk.harness_skills import self_loaded_skill_names
    from kiro_crew.config import paths

    def rows(only: list[str] | None) -> list[dict[str, Any]]:
        return list(skills.scoped_skills(project_dir=worker.project, only=only))

    try:
        member_id = None
        backend = worker.backend
        agents_dir = paths.kiro_agents_dir()
        if worker.member:
            from kiro_crew.config.loader import KiroCrewConfig
            from kiro_crew.mate_worker import _roster_member_id, crewmate_worker_backend

            member_id = _roster_member_id(worker.member)
            agents_dir = paths.mate_agents_dir()
            if backend is None:
                backend = crewmate_worker_backend(KiroCrewConfig.load(), worker.member)
        label = provider_label_for_backend(backend or "")
        globs = child_skill_globs(
            worker.agent, member_id, project_dir=worker.project, provider_type=label, skills=skills
        )
        catalog = rows(None)
        whole = {row["key"] for row in catalog}
        # The whole-catalog view leaves out skills another installed agent owns;
        # they are still installed here, so a worker that lacks one is told who can add it.
        installed = whole | skills._agent_owned_keys(worker.project)
        reached = set(whole) if globs is None else {row["key"] for row in rows(globs)}
        if skills.catalog_status(worker.project) == "building":
            return None
        own = self_loaded_skill_names(
            label, worker.agent, worker.spec, agents_dir=agents_dir, work_dir=worker.project
        )
        reached |= own | {row["key"] for row in catalog if row.get("name") in own}
    except Exception:  # noqa: BLE001 -- an unreadable scope is said so, never a false "no"
        logger.info(
            "worker_capabilities: skill scope of %s unreadable", worker.agent, exc_info=True
        )
        return None
    return reached, installed


def _skill_answer(skills: Any, worker: _Worker, query: str) -> dict[str, Any]:
    """The skill fields of a *query* answer; see :func:`_worker_skill_keys`.

    ``skills_unread`` when the scope could not be read. With installed skills the
    worker lacks, ``skill_added_by`` says who can add one: ``bot`` (the Bot's own
    Abilities) or ``agent``, with ``skill_agent`` the agent whose mapping the
    worker runs on (the stock worker mirrors the default agent's).
    """
    from kiro_crew import mate_capability_catalog as catalog_mod
    from kiro_crew.agent_files import AGENT_FILENAME
    from kiro_crew.dashboard.session_control_parts.session_create import _STOCK_WORKER_AGENT

    keys = _worker_skill_keys(skills, worker)
    if keys is None:
        return {"skills_unread": True}
    found = catalog_mod.lookup_skills(query, *keys)
    if found.get("gateway_only_skills"):
        if worker.member:
            found["skill_added_by"] = "bot"
        else:
            default = AGENT_FILENAME.removesuffix(".json")
            found["skill_added_by"] = "agent"
            found["skill_agent"] = catalog_mod.clean_name(
                default if worker.agent == _STOCK_WORKER_AGENT else worker.agent
            )
    return found


def _answer(
    slot: Any, agent: str, query: str, kit: bool, backend: str = "", skills: Any = None
) -> dict[str, Any] | None:
    """The lookup for this caller's next worker of *agent*, or ``None`` when none resolves.

    *skills* is the gateway's skills loader; with it and a *query*, the answer also
    carries :func:`_skill_answer`. ``worker_has`` stays the server and tool answer:
    a query that names a server the worker lacks is still a no beside a skill whose
    key holds the same word.
    """
    from kiro_crew import mate_capability_catalog as catalog_mod
    from kiro_crew.mate_worker import MATE_WORKER_AGENT, member_worker_spec

    member = _own_worker_member(slot, agent, kit)
    project = str(getattr(slot, "project", "") or "") or None
    # ``None`` is "the Bot's own backend", which only the skill read resolves.
    runtime: str | None
    if member:
        spec: dict[str, Any] | None = member_worker_spec(member)
        name = MATE_WORKER_AGENT
        runtime = _backend(backend) if backend else None
    else:
        from kiro_crew.agent_sdk.worker_session_spec import worker_session_spec

        name = agent or str(getattr(slot, "agent", "") or "")
        name = _spec_agent(name, project)
        runtime = _backend(backend) if name else ""
        spec = worker_session_spec(name, runtime, project) if name else None
    if spec is None:
        return None
    if runtime_fabric_on():
        from kiro_crew.dashboard.chat_utils import slot_history_key
        from kiro_crew.worker_mcp_selection import offer, starter_scope  # noqa: PLC0415

        # What this caller's dispatch would accept, its own narrowing applied, plus the
        # servers every such worker keeps: the list ``session_create`` checks against.
        servers = offer(spec, *starter_scope(slot_history_key(slot)), keep=True)
        answer: dict[str, Any] = {"agent": name, **catalog_mod.lookup(spec, query, servers)}
    else:
        answer = {"agent": name, **catalog_mod.lookup(spec, query)}
    if skills is not None and query.strip():
        answer.update(_skill_answer(skills, _Worker(name, member, project, runtime, spec), query))
    return answer


@_counted("other")
async def api_session_control_worker_capabilities(request: web.Request) -> web.Response:
    """GET /api/session-control/worker-capabilities — the caller's next worker's servers."""
    from kiro_crew import mate_capability_catalog as catalog_mod
    from kiro_crew.agent import DerivedSpecStale
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.handlers._shared import _get_skills, _read_session_key
    from kiro_crew.mate_worker import WorkerKitUnreadable
    from kiro_crew.mate_worker_conducts import holds_conducting_kit

    refused = await _require_internal(request)
    if refused is not None:
        return refused
    agent = request.query.get("agent", "").strip()
    query = request.query.get("query", "")
    backend = request.query.get("backend", "").strip()
    if len(agent) > _AGENT_MAX or _NOT_A_NAME.search(agent):
        return _bad_request("invalid_agent", "'agent' is an agent name")
    if len(backend) > _BACKEND_MAX or _NOT_A_NAME.search(backend):
        return _bad_request("invalid_backend", "'backend' is a backend name")
    if len(query) > catalog_mod.LOOKUP_QUERY_MAX:
        return _bad_request(
            "invalid_query", f"'query' is text of at most {catalog_mod.LOOKUP_QUERY_MAX} characters"
        )
    state: DashboardState = request.app["state"]
    caller = _read_session_key(request)
    # The last await before the synchronous caller gates, as ``session_status``'s route.
    await sc.prewarm_enabled_check()
    try:
        deny = sc._deny_factory(
            caller_session_key=caller, operation="worker_capabilities", target=""
        )
        caller_key = sc.refuse_caller_identity(state, caller_session_key=caller, deny=deny)
        slot = sc.refuse_caller_surface(state, caller_key=caller_key, deny=deny)
    except sc.SessionControlError as exc:
        return _refusal(exc)
    kit = holds_conducting_kit(state, slot)
    # Only a query reads skills, so a bare call builds no loader.
    skills = _get_skills(state) if query.strip() else None
    try:
        answer = await asyncio.to_thread(_answer, slot, agent, query, kit, backend, skills)
    except DerivedSpecStale:
        # The session's own read refuses a derived spec that predates the default
        # (``kiro_crew.agent.require_fresh_derived_spec``); a spawn
        # would refuse it too, so the lookup says so rather than guess.
        return web.json_response(
            {
                "error": "that worker's agent spec is out of date, so its tools are unknown "
                "until the gateway rewrites it",
                "code": "worker_spec_stale",
            },
            status=409,
        )
    except (ValueError, OSError, WorkerKitUnreadable):
        # An unreadable execution record, config or Bot worker kit, named rather
        # than a 500 (``session_create`` names the first two the same way).
        return web.json_response(
            {"error": "caller execution context is unavailable", "code": "memory_unavailable"},
            status=409,
        )
    if answer is None:
        return web.json_response(
            {"error": f"{agent or 'your agent'!r} has no agent spec", "code": "agent_unresolved"},
            status=404,
        )
    return web.json_response(answer)
