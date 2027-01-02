"""Read-only execution choices, distinct from the configured member registry.

``GET /api/agents/catalog`` answers from two kept layers (``dashboard.prepared_view``),
because the page asks again for every chat it opens. :func:`_build_choices` makes the rows,
the same for every chat of one project: it reads the agent files, the config, the sidecar
of private copies and the records of crewmates on the shared store, and masks the texts.
:func:`_build_catalog` adds what one chat changes, all of it from memory. Both stand while
nothing they read has changed. Each request still looks for a changed or removed agent file,
so an agent that was removed outside the gateway is noticed by the next fetch.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple

from aiohttp import web

from kiro_crew import agent_state, crew_mode, hooks, member_goals
from kiro_crew import members as members_mod
from kiro_crew.acp_backends import (
    ACP_BACKENDS_KNOWN,
    ACP_BACKENDS_MARKDOWN_AGENT_SPECS,
    Routing,
    backend_to_stored,
    routing_for,
)
from kiro_crew.agent_discovery import AgentInfo, list_agents, spec_cache_generation
from kiro_crew.agent_files import (
    AGENT_FILENAME,
    DASHBOARD_MANAGER_AGENT_FILENAME,
    GUEST_AGENT_FILENAME,
    LITE_AGENT_FILENAME,
    MATE_CONDUCTOR_AGENT_FILENAME,
    MATE_WORKER_AGENT_FILENAME,
)
from kiro_crew.config.loader import (
    KiroCrewConfig,
    default_template,
    dispatch_kiro_agent,
    materialized_snapshot_complete,
    refresh_materialized_agents,
    reset_dangling_default_agent,
)
from kiro_crew.config.paths import data_home
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.dashboard.chat_folders_paths import _resolve_project_dir, _share_as_drive
from kiro_crew.dashboard.conditional_get import conditional_json_response
from kiro_crew.dashboard.handlers._shared import _read_session_key, requesting_slot_project
from kiro_crew.dashboard.handlers.agents import (
    _agent_roster_row,
    _name_would_be_masked,
    _roster_mask,
)
from kiro_crew.dashboard.handlers.source_providers import (
    is_owner_dashboard_request,
    owner_view_for_request,
)
from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane
from kiro_crew.dashboard.prepared_view import JsonBody, PreparedView
from kiro_crew.dashboard.read_facts import ReadFacts
from kiro_crew.dashboard.slot_ownership import deny_app_slot_access, slot_not_found
from kiro_crew.dashboard.view_facts import note_file, note_redaction, noted_config
from kiro_crew.executors import discovery_executor
from kiro_crew.member_records import MEMBER_RECORDS_LEAF
from kiro_crew.members import (
    BRIEFING_FILE_NAME,
    MEMBERS_DIR_NAME,
    RULES_DIR_NAME,
    is_crewmate_worker_session,
    is_member_session_key,
    session_backend_pick,
)
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE
from kiro_crew.platform import current_context, safe_context_call
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

# The managed specs that are not a sensible thing to run a chat AS. The bare
# cheap agent behind auto-titles and compaction (no prompt, no tools) is here,
# reached by the runtime itself and never picked by a person; so is the guest
# agent, which is a trust boundary. The primary ``kirocrew`` spec is deliberately
# NOT here: a chat session is a template choice, and the main managed agent is the
# default one. The other owned specs (conductor, worker, research, ...) are
# ordinary choices; hiding every owned file would drop them from a fresh install.
#
# The dashboard manager is here because of what it CANNOT do rather than what it
# is for. It holds the panel server and ``fs_read`` and nothing else: no shell, no
# file write, no session tools. A person who picked it for a chat would get an
# agent that can change one page and cannot answer anything, which reads as the
# product being broken rather than as a narrow agent doing its job. It is reached
# by a crewmate handing it page work, which is what the member base prompt's item
# 7 routes.
#
# The mate conductor is here because it is not a deliberate pick either: it is
# the default template under its own filename (rfc-mate-owned-agent-config.md,
# migration step 1), reached only through a crewmate's own ``kiro_agent``
# binding. Offering it as a "Built from" choice would read as a second,
# unexplained default beside the primary ``kirocrew`` spec it is byte-identical
# to today. The mate worker is here for the same reason: it is reached only
# through a crewmate's own ``session_create``, never picked.
_BACKGROUND_ONLY_FILES = frozenset(
    {
        LITE_AGENT_FILENAME,
        GUEST_AGENT_FILENAME,
        DASHBOARD_MANAGER_AGENT_FILENAME,
        MATE_CONDUCTOR_AGENT_FILENAME,
        MATE_WORKER_AGENT_FILENAME,
    }
)


def _is_background_only(agent: AgentInfo) -> bool:
    """A runtime-owned spec that exists for a background job, not a chat.

    Matched on the owned FILE, not the display name: a project checkout may
    declare its own ``kirocrew-lite.json`` under ``.kiro/agents`` and that is
    the user's file, an ordinary choice like any other project template.
    """
    return agent.kirocrew_owned and agent.filename in _BACKGROUND_ONLY_FILES


def _agent_runtime_policy(name: str, engine_identity: str) -> dict[str, Any] | None:
    """Return companion-owned UI policy without making it an enforcement boundary."""
    policy = safe_context_call(
        lambda: current_context().providers.agent_runtime_policy(engine_identity),
        fallback=None,
        log_message=f"Failed to read runtime policy for crew {name}",
    )
    return policy if isinstance(policy, dict) else None


def _refresh_for_catalog(*, owner: bool) -> None:
    """The catalog fetch's snapshot refresh, then the owner's heal.

    The refresh skips its scan while nothing it reads has moved
    (:func:`refresh_materialized_agents` keeps the memo for every caller). The
    heal runs on every owner fetch over a complete snapshot, because it also
    reads inputs the memo does not cover (``config.local.json``, the edition's
    agents, the alias workspace's ``.kiro/agents``). Its first step is an
    in-memory read of the snapshot, so a fetch with nothing removed does no I/O
    there.
    """
    refresh_materialized_agents(heal_default=False)
    if owner and materialized_snapshot_complete():
        reset_dangling_default_agent()


def _templates(project_dir: Path | None) -> list[AgentInfo]:
    """Discover shared templates without enrolling members or allocating memory."""
    return _choosable_templates(list_agents(project_dir=project_dir))


def _choosable_templates(discovered: list[AgentInfo]) -> list[AgentInfo]:
    """The template choices out of one discovery scan (see :func:`_templates`)."""
    # Discovery's display enrichment can omit unreadable lineage. A selectable
    # catalog cannot interpret that omission as proof a private copy is shared.
    forks = agent_state.all_fork_info()
    # Narrower than the sync route's ``source != "kirocrew"``: that route decides
    # which specs become ENROLLED crew members, and the runtime's own files are
    # rightly not members. A chat session, by contrast, is a template choice, so
    # the primary ``kirocrew`` spec must be offered; only the background-only
    # managed spec is withheld here.
    chosen = [
        agent
        for agent in discovered
        if not agent.private_to
        and agent.name not in forks
        and Path(agent.filename).stem not in forks
        and not _is_background_only(agent)
        and not _name_would_be_masked(agent.name)
    ]
    # The primary managed agent leads the list; discovery's stem order is kept
    # for everything else (``sorted`` is stable), so nothing else moves.
    return sorted(chosen, key=lambda agent: agent.filename != AGENT_FILENAME)


def _template_row(agent: AgentInfo) -> dict[str, object]:
    """Only execution-choice metadata leaves the discovery boundary."""
    return {
        "name": agent.name,
        "selection_kind": "template",
        "scope": agent.scope,
        "kiro_agent": agent.name,
        "description": _roster_mask(agent.description),
        "source": _roster_mask(agent.source),
        # A bool discovery computed, not record content, so it is not masked.
        "markdown_only": agent.markdown_only,
    }


def _is_set(value: object) -> bool:
    """A config text field holds a value; a non-string or blank one holds none."""
    return isinstance(value, str) and bool(value.strip())


def _own_setup(
    name: str, member: KiroCrewAgentConfig, config: KiroCrewConfig, facts: ReadFacts
) -> bool:
    """Whether a crewmate has setup of its own that its catalog row does not carry.

    The chat picker withholds a crewmate on the shared store whose template is
    listed only when it has nothing of its own (``withoutCoveredCrewmates`` in
    ``website/src/hooks/useAgents.ts``). The row's own fields (workspace, model,
    effort, label, description, triggers) are judged there. This answers for the
    rest: a harness, worker model or effort, approval mode
    chosen for this crewmate, and its permanent rules, goals or briefing on disk.
    A record that cannot be read counts as setup, so the crewmate stays offered:
    an extra row is the only way this can err. Blocking file IO, noted in *facts*.
    """
    if (
        _is_set(member.acp_backend)
        or _is_set(member.worker_model)
        or _is_set(member.worker_reasoning_effort)
        or _is_set(member.approval_mode)
    ):
        return True
    try:
        slug = members_mod.member_slug(name, config)
        home = data_home()
        for kind in (RULES_DIR_NAME, member_goals.GOALS_DIR_NAME):
            note_file(facts, home, MEMBER_RECORDS_LEAF, kind, f"{slug}.json")
        briefing = note_file(facts, home, MEMBERS_DIR_NAME, slug, BRIEFING_FILE_NAME)
        return bool(
            members_mod.read_member_rules(slug, name).strip()
            or member_goals.has_goal(member_goals.read_goals(slug, name))
            or _has_briefing(slug, briefing, facts)
        )
    except Exception:
        # It may be unreadable for a reason no file's stamp shows, so it is asked again.
        facts.unprovable()
        logger.debug("crewmate %r records unreadable; counted as own setup", name, exc_info=True)
        return True


def _has_briefing(slug: str, path: str, facts: ReadFacts) -> bool:
    """Whether the crewmate at *slug* has a briefing; *path*, its file, is noted in *facts*.

    Its reader answers "none" for a file it may not follow and for one it cannot open just
    now alike, and the file's stamp does not move when that ends. So where a file is there and
    reads as none, the reader is asked again at each check.
    """
    found = bool(members_mod.read_member_briefing_bounded(slug)[0])
    if not found and facts.was_there(path) and members_mod.member_briefing_supported():
        facts.value(lambda: bool(members_mod.read_member_briefing_bounded(slug)[0]), found)
    return found


def _own_setup_by_name(config: KiroCrewConfig, facts: ReadFacts) -> dict[str, bool]:
    """:func:`_own_setup` for each crewmate on the shared store, keyed by name.

    Only those rows: a crewmate with memory of its own is never withheld, so its
    records are not read. Blocking file IO: run it off the loop.
    """
    return {
        name: _own_setup(name, member, config, facts)
        for name, member in config.agents.items()
        if member.memory_store == DEFAULT_MEMORY_STORE
    }


def _session_backend(config: KiroCrewConfig, session_key: str) -> str:
    """The harness a session on *session_key* runs, in the config-file spelling.

    The same split the provider factory's selection makes
    (``members.select_provider_backend``): a session created on a harness
    (``members.session_backend_pick``) runs on it, judged by the gate's own
    selectable set, so a pick since denied reads as the floor. A crewmate's
    DM and its worker sessions run on ``agent.member_acp_backend``, every other
    chat and a picker with no chat on ``agent.acp_backend``. Both fields are
    already resolved runtime ids after ``KiroCrewConfig.load``, so this reads
    them rather than calling that gate, which logs every member routing.
    Display-only: no spawn reads this. A crewmate's own harness pin outranks the
    member route, read as the harness it runs on (a stored ``kiro`` may run on
    KAS, and a pin to a harness Bots cannot run on lands where the gate's
    pre-check sends it: ``crewmate_harness.bot_fallback_backend``). Known pins that cannot start are
    shown as stored; unknown text is replaced by a placeholder.
    """
    from kiro_crew.agent_sdk.backends import (
        fallback_backend,
        requested_kiro_pick,
        selectable_backends,
    )
    from kiro_crew.crewmate_harness import (
        CrewmateHarnessUnavailable,
        bot_fallback_backend,
        bots_cannot_run_on,
        crewmate_stored_pin,
    )

    def _runs(backend: str) -> str:
        # The removed Kiro CLI id, left in a pick or a field, runs on KAS.
        return requested_kiro_pick(backend, ()) or backend

    # The gate's first tier, ahead of any pin. A pick since denied reads as the
    # floor the gate degrades it to, without the gate's warning: every catalog
    # fetch reads this.
    pick = session_backend_pick(session_key)
    if pick is not None:
        pick = _runs(pick)
        return backend_to_stored(pick if pick in selectable_backends() else fallback_backend())
    pin = crewmate_stored_pin(config, session_key)
    if pin is not None:
        try:
            runtime = pin.resolve()
        except CrewmateHarnessUnavailable:
            return pin.display_stored
        if bots_cannot_run_on(runtime):
            # Where ``CrewBackendPin.checked`` lands it (``bot_fallback_backend``),
            # without its log and bell notice, which belong to a start, not to a
            # catalog read. No harness here carries a Bot: the pin refuses, so it
            # is shown as stored.
            landed = bot_fallback_backend()
            if landed is None:
                return pin.display_stored
            runtime = landed
        return backend_to_stored(runtime)
    if is_member_session_key(session_key) or is_crewmate_worker_session(session_key):
        return backend_to_stored(_runs(config.agent.member_acp_backend))
    return backend_to_stored(config.agent.acp_backend)


def _markdown_refused_backends() -> list[str]:
    """The hosts that refuse a markdown-only agent, in the config-file spelling.

    A host refuses one when its spawn names an agent (``Routing.AGENT_SPEC``, the
    routing table's answer to "this host has an agent to activate", which the
    runtime's activation guard confirms) and it cannot load the markdown form
    (``ACP_BACKENDS_MARKDOWN_AGENT_SPECS``). Every other host starts the session
    without the agent's spec either way, so a "won't start" badge there would be
    false.
    """
    return sorted(
        backend_to_stored(backend)
        for backend in ACP_BACKENDS_KNOWN
        if routing_for(backend) is Routing.AGENT_SPEC
        and backend not in ACP_BACKENDS_MARKDOWN_AGENT_SPECS
    )


async def api_agent_catalog(request: web.Request) -> web.Response:
    """GET /api/agents/catalog — members and templates in separate namespaces.

    The member-management endpoint remains unchanged. No name-based deduplication
    crosses namespaces: a shared template and a member can have the same name.

    ``?project_path=`` is the owner's way to ask for a directory no chat runs in
    yet (the folder settings modal). It is read only when the request names no
    chat, screened by ``hooks.validate_file_path`` (an untrusted UNC share is
    refused before anything resolves it), then checked by the folder
    ``project_dir`` validator (absolute, not sensitive, an existing directory);
    a path that fails lists the global templates only.
    """
    state = request.app.get("state")
    session_key = _read_session_key(request)
    # The browser sends this placeholder when a page has no chat slot to name.
    # It is a transport identity, not a conversation whose project can be scoped.
    if session_key == "dashboard:ui":
        session_key = ""
    project_dir = None
    # The chat's agent, its kind and its project exactly as the slot holds them,
    # read in the same no-await step as the scope below, so an answer and the
    # binding it lists templates for are one set.
    session_source: dict[str, str] = {}
    if state is not None and session_key:
        slot_name = session_key.split(":", 1)[-1]
        slot = state._slots.get(slot_name)
        # One body for a missing slot and a refused one, so an app cannot tell them apart.
        if slot is None:
            return slot_not_found()
        denied = deny_app_slot_access(request.get("app", ""), slot, slot_name, "agents.catalog")
        if denied is not None:
            return denied
        # No single-project fallback: an unscoped chat must not acquire choices
        # that only a different conversation's working directory can resolve.
        project_dir = requesting_slot_project(state, session_key)
        session_source = {
            field: value if isinstance(value := getattr(slot, field, ""), str) else ""
            for field in ("agent", "agent_kind", "project")
        }

    # The reset below writes the owner's config, so only the owner's own fetch
    # may run it; anyone else's still gets a freshly scanned template list.
    owner = state is not None and is_owner_dashboard_request(request)
    named_project = (
        request.rel_url.query.get("project_path", "") if owner and not session_key else ""
    )
    scope = project_dir
    if named_project:
        # Screened here, once per request, so a refused path is audited for every
        # caller that named it, not only for the one whose build a burst shared.
        scope = await asyncio.get_running_loop().run_in_executor(
            discovery_executor(), _named_project_scope, named_project
        )
    # Unmasked values are the machine owner's alone: a Shared Crew teammate clears
    # the owner gate above but reads masked, as every redaction seam treats them.
    redact = not (owner and owner_view_for_request(request))
    # Reads that arrive together share one round (``dashboard.prepared_view``), and a kept
    # answer goes out again only while everything it was built from reads the same, so a read
    # sees every change made before it. The key holds what the answer depends on besides the
    # config and the disk: the chat (its harness pin), the directory its project agents come
    # from, and who is reading. Every check above ran before this lookup.
    # Whoever passes the owner gate gets the binding, a Shared Crew teammate included:
    # GET /api/chat/slots already answers them all three. A relayed pane gets none.
    echoed = session_source if session_key and owner and not relayed_by_pane(request) else None
    prepared = await _catalog_bodies.get(
        state,
        repr((session_key, str(scope or ""), echoed, owner, redact)),
        partial(_build_catalog, state, session_key, scope, owner, redact, echoed),
    )
    answer = prepared.answer
    if answer.status != 200:
        return web.Response(body=answer.body, status=answer.status, content_type="application/json")
    return await conditional_json_response(request, answer.body, prepared.forms)


def _named_project_scope(named_project: str) -> Path | None:
    """The directory a ``?project_path=`` names, or ``None`` when it may not be read.

    The shared screen runs first: on Windows `realpath` on a UNC path IS the
    outbound SMB probe, so the folder validator only ever sees the screened,
    already local, canonical path.
    """
    screened = hooks.validate_file_path(_share_as_drive(named_project))
    resolved = ""
    if not screened:
        # The screen fences sensitive paths itself, so this is where
        # a sensitive request is refused: audit it here.
        sel().log_api_access(
            caller="dashboard",
            operation="agents.catalog",
            outcome="denied",
            resources=named_project,
            error="refused by path screen",
        )
    elif os.path.isabs(os.path.expanduser(named_project)):
        resolved, _error = _resolve_project_dir(screened)
    return Path(resolved) if resolved else None


class _Choices(NamedTuple):
    """The catalog as every chat of one project reads it."""

    #: The whole answer, with no chat's harness in it yet.
    payload: dict[str, Any]
    config: KiroCrewConfig | None
    status: int = 200


#: What each of the two layers keeps at most. An answer takes about 800 bytes an agent, so
#: this is the last hundred chats of a person with fifty agents.
_KEPT_BYTES = 4 * 1024 * 1024

_catalog_choices: PreparedView[_Choices] = PreparedView("agents.choices", max_bytes=_KEPT_BYTES)
_catalog_bodies: PreparedView[JsonBody] = PreparedView("agents.catalog", max_bytes=_KEPT_BYTES)

_UNAVAILABLE = _Choices(
    {
        "error": "Agent choices could not be loaded. Retry the catalog.",
        "code": "agent_catalog_unavailable",
    },
    None,
    status=503,
)


async def _build_catalog(
    state: Any,
    session_key: str,
    scope: Path | None,
    owner: bool,
    redact: bool,
    session_source: dict[str, str] | None,
    facts: ReadFacts,
) -> JsonBody:
    """One build of the catalog answer: the project's choices and what this chat adds.

    Takes plain values, never the request: the build is shared and outlives the
    caller that started it. *session_source*, when not ``None``, is the chat's
    ``agent``, ``agent_kind`` and ``project`` as its slot held them when *scope*
    was read, and is answered as ``session_source`` so a caller can pair each
    template's ``scope`` with the agent and the directory it was listed for.
    """
    prepared = await _catalog_choices.get(
        state,
        repr((str(scope or ""), owner, redact)),
        partial(_build_choices, scope, owner, redact),
    )
    choices = prepared.answer
    if choices.config is None:
        return JsonBody(json.dumps(choices.payload).encode("utf-8"), status=choices.status)
    facts.include(prepared.facts)
    ask = partial(_session_backend, choices.config, session_key)
    backend = ask()
    facts.live(ask, backend)
    payload = {**choices.payload, "session_backend": backend}
    if session_source is not None:
        payload["session_source"] = session_source
    facts.seal()
    return JsonBody(json.dumps(payload).encode("utf-8"))


async def _build_choices(
    scope: Path | None, owner: bool, redact: bool, facts: ReadFacts
) -> _Choices:
    """One build of the rows and of every field no chat changes.

    The file reads and the masks run in one hop. What only the event loop writes (the
    harness registry, Crew Mode, the edition's policies) is read here, on the loop, and
    noted as the values the answer shows.
    """
    read = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), _read_choices, scope, owner, redact, facts
    )
    if read is None:
        return _UNAVAILABLE
    config, rows, engines = read
    if not redact:
        # The companion keys its policy on the agent that runs.
        policies = await _runtime_policies(engines)
        facts.awaited(partial(_runtime_policies, engines), policies)
        # The crewmates' rows come first, in the order of the config.
        for row, policy in zip(rows, policies.values()):
            if policy is not None:
                row["runtime_policy"] = policy
    # The default the picker marks is the default for NEW SESSIONS: the template
    # a session created without a crewmate runs (`default_template`), not the
    # roster's default crewmate alias. The picker's "default for new sessions"
    # row reads and writes this one.
    template = _note_live(facts, partial(default_template, config))
    # Asked by the name it configures: `crew_mode_agent(config)` also records the config it
    # is given, which a later check of a kept answer must not do with an old one.
    _note_live(
        facts,
        partial(crew_mode.conductor_in_force, crew_mode.configured_crew_mode_agent(config)),
    )
    conductor = crew_mode.crew_mode_agent(config)
    conductors = sorted(crew_mode.conductor_agents(config))
    payload: dict[str, Any] = {
        "agents": rows,
        "default_agent": _roster_mask(template) if redact else template,
        # What a picker needs to badge a ``markdown_only`` row it cannot run:
        # the harness this chat (or, with no chat, a new session) runs, the
        # harnesses that refuse such an agent (the badge's condition), and
        # the ones that load it (the badge's remedy). None names a backend
        # here; all come from the registry and harness facts.
        "session_backend": "",
        "markdown_refused_backends": _note_live(facts, _markdown_refused_backends),
        "markdown_spec_backends": sorted(
            backend_to_stored(b) for b in ACP_BACKENDS_MARKDOWN_AGENT_SPECS
        ),
        # Crew Mode: the conductor a chat switches to when it is turned on
        # (`agent.crew_mode_agent`), and the whole conductor family, which a
        # normal chat's agent picker leaves out so Crew Mode is the way in.
        "crew_mode_agent": _roster_mask(conductor) if redact else conductor,
        "conductor_agents": [_roster_mask(a) if redact else a for a in conductors],
    }
    facts.seal()
    return _Choices(payload, config)


def _note_live(facts: ReadFacts, ask: Callable[[], Any]) -> Any:
    """What *ask* answers from memory now, noted."""
    seen = ask()
    facts.live(ask, seen)
    return seen


def _running_agents(config: KiroCrewConfig) -> dict[str, str]:
    """Each crewmate's agent that RUNS, which for a row that recorded a file name is the
    agent that file declares."""
    return {
        name: dispatch_kiro_agent(member.kiro_agent) or name
        for name, member in config.agents.items()
    }


async def _runtime_policies(engines: dict[str, str]) -> dict[str, dict[str, Any] | None]:
    """The edition's policy for each crewmate, a copy the edition cannot change afterwards."""
    return {
        name: copy.deepcopy(_agent_runtime_policy(name, engine)) for name, engine in engines.items()
    }


def _refreshed_agents(scope: Path | None, owner: bool) -> list[AgentInfo]:
    """The agents of the user's folder and of *scope*, with the gateway's own record of them
    brought up to date first.

    The picker's fetch is the one moment, after boot, that an agent removed OUTSIDE the
    gateway (a package uninstall, a hand-deleted file) is certain to be noticed. So every
    fetch runs this, also one whose kept answer then goes out: the scan's landed result
    resets a default agent whose template is gone, and the config is read after it, so the
    answer names the default the user will actually get. The refresh skips its scan while
    nothing it reads has moved (:func:`refresh_materialized_agents`).
    """
    _refresh_for_catalog(owner=owner)
    return list_agents(project_dir=scope)


def _read_choices(
    scope: Path | None, owner: bool, redact: bool, facts: ReadFacts
) -> tuple[KiroCrewConfig, list[dict[str, object]], dict[str, str]] | None:
    """The config, the rows and each crewmate's running agent; ``None`` when a read failed.

    Blocking. Notes each input before it reads it; the config is asked about after the
    agents, because the refresh may write it.
    """
    facts.live(spec_cache_generation, spec_cache_generation())
    facts.live(agent_state.state_writes, agent_state.state_writes())
    try:
        sidecar = agent_state._state_path()
        note_file(facts, sidecar.parent, sidecar.name)
        discover = partial(_refreshed_agents, scope, owner)
        discovered = discover()
        facts.value(discover, discovered)
        note_redaction(facts)
        templates = _choosable_templates(discovered)
        config = noted_config(facts, KiroCrewConfig.load)
        own_setup = _own_setup_by_name(config, facts)
    except Exception:
        logger.warning("Agent execution catalog could not be loaded", exc_info=True)
        return None
    # From the WHOLE scan, not the template choices: a crewmate may be bound to an agent the
    # template list withholds.
    markdown_only = {agent.name for agent in discovered if agent.markdown_only}
    engines = _note_live(facts, partial(_running_agents, config))
    rows: list[dict[str, object]] = []
    for name, member in config.agents.items():
        row = _agent_roster_row(name, "global", member, redact=redact)
        row["selection_kind"] = "member"
        row["markdown_only"] = engines[name] in markdown_only
        # A bool computed here, not record content, so it is not masked. Only a
        # crewmate on the shared store carries it: the picker withholds no other.
        if name in own_setup:
            row["own_setup"] = own_setup[name]
        rows.append(row)
    rows.extend(_template_row(agent) for agent in templates)
    return config, rows, engines
