"""The bindings a dashboard slot's session starts on outside a turn: resolved as the chat's
first turn resolves them (``_resolve_slot_bindings``) and recorded before the start claims
the session (``_slot_session_start``). Read by the eager spawn and the Kiro Workflows
launch route."""

from __future__ import annotations

import asyncio
import functools
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew.agent_sdk.tool_search import resume_takes_tool_search_replay
from kiro_crew.config.loader import normalize_agent_model
from kiro_crew.dashboard.bot_thread_start import (
    seed_posture,
    settled_execution,
    settled_worker_execution,
)
from kiro_crew.dashboard.session_channel import session_channel_id

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        DashboardState,
        KiroCrewConfig,
        ResolvedBindings,
        _ChatSlot,
        logger,
        record_agent_selection,
        refresh_materialized_agents,
        resolve_agent_bindings,
        resolve_session_agent_bindings,
        select_provider_backend,
        subprocess_executor,
    )
    from kiro_crew.dashboard.chat_turn.app_agent_binding import (
        _recover_app_agent_binding,
        app_session_selects_bot,
    )
    from kiro_crew.dashboard.chat_turn.eager_spawn import _slot_binding
    from kiro_crew.dashboard.chat_turn.turn_context import _require_session_memory_assignment


class _SlotSessionStart(NamedTuple):
    """The bindings a chat's own session starts on before any turn claims it.

    ``bound`` is the slot-binding snapshot (``_slot_binding``) the start is checked
    against; ``kiro_agent``, ``crew_alias`` and ``agent_model`` are the resolver's
    agent, canonical crew identity and default model; ``store`` is the memory store
    the session runs on.
    """

    bound: tuple[str, str, str, str, str, str, int]
    kiro_agent: str | None
    crew_alias: str
    agent_model: str
    store: str


class _SlotBindings(NamedTuple):
    """A chat's bindings as a start outside a turn resolves them, before anything is recorded.

    ``bound`` is the slot-binding snapshot (``_slot_binding``) they were resolved
    from, ``cfg`` the ``KiroCrewConfig`` they were read from (typed ``Any``: tests
    rebind that name on the runner, and a class body would hold the one it loaded
    with), ``bindings`` the resolver's answer, and ``kiro_agent``, ``crew_alias``
    and ``agent_model`` its agent, canonical crew identity and default model.
    """

    bound: tuple[str, str, str, str, str, str, int]
    cfg: Any
    bindings: ResolvedBindings
    kiro_agent: str | None
    crew_alias: str
    agent_model: str


async def _resolve_slot_bindings(slot: "_ChatSlot", session_key: str) -> _SlotBindings | None:
    """*slot*'s bindings for *session_key*, resolved as the chat's first turn resolves them.

    None where that turn refuses them before it touches the session: an app slot
    that names a Bot or whose agent stays unresolved, an unresolved Bot, and a
    memory assignment the resolver refuses, each logged.
    """
    # Snapshot the bindings the handshake is about to bake in. A
    # switch handler (workspace, model, reasoning effort) that fires
    # mid-handshake resets the session key — but the reset no-ops
    # because nothing is registered yet, so without this check the
    # eager task would register a session carrying the OLD bindings
    # and the first real turn would silently reuse it (e.g. run tools
    # in the wrong workspace). Agent/project changes re-arm through
    # schedule_eager_spawn and cancel this task, but the other
    # switches don't — the snapshot covers them all uniformly.
    _bound = _slot_binding(slot)
    kiro_agent: str | None = None
    # Canonical crew identity for watchdog overrides. Seeded from the
    # slot, replaced by the resolver's alias below. An EMPTY slot runs
    # the default TEMPLATE (resolve_agent_bindings step 2), which is
    # nobody's crew, so "" is its honest alias.
    crew_alias = slot.agent or ""
    agent_model = ""
    resolved_ok = False
    try:
        # Migration writes apply a delta to a fresh document, preserving other settings.
        cfg = await asyncio.to_thread(KiroCrewConfig.load)
        bindings = await asyncio.to_thread(
            functools.partial(resolve_session_agent_bindings, agent_kind=_bound[5]),
            resolve_agent_bindings,
            cfg,
            session_key,
            _bound[0] or None,
            _bound[2] or None,
        )
        kiro_agent = bindings.kiro_agent
        crew_alias = bindings.resolved_alias
        agent_model = normalize_agent_model(bindings.model)
        # SELF-HEAL mirror of the real turn's guard: an app-owned slot
        # whose agent read cold from the materialized snapshot would bake
        # the DEFAULT agent into this speculative session, forcing the
        # first real turn to discard and cold-start it. Recover in two
        # escalating steps — (1) RESCAN the snapshot off the loop (never
        # raises) in case the spec is on disk but cold, re-resolve once;
        # (2) if still unresolved, RE-REGISTER this app's agents FROM
        # SOURCE off the loop (covers "spec never materialized though
        # source intact") and re-resolve again — so the pre-warmed
        # session carries the app's own agent. No fail-loud here — the
        # eager path is best-effort and tears itself down on any miss;
        # the real turn owns the user-facing failure.
        if slot._app and not bindings.requested_resolved:
            try:
                await asyncio.get_running_loop().run_in_executor(
                    subprocess_executor(), refresh_materialized_agents
                )
            except Exception:  # noqa: BLE001 — warm failure only costs a re-resolve miss
                logger.warning(
                    "Eager spawn: failed to warm materialized agents for slot %s",
                    slot.key,
                    exc_info=True,
                )
            bindings = await asyncio.to_thread(
                functools.partial(resolve_session_agent_bindings, agent_kind=_bound[5]),
                resolve_agent_bindings,
                cfg,
                session_key,
                _bound[0] or None,
                _bound[2] or None,
            )
            kiro_agent = bindings.kiro_agent
            crew_alias = bindings.resolved_alias
            agent_model = normalize_agent_model(bindings.model)
            if not bindings.requested_resolved:
                bindings = await _recover_app_agent_binding(cfg, slot, project=None)
                kiro_agent = bindings.kiro_agent
                crew_alias = bindings.resolved_alias
                agent_model = normalize_agent_model(bindings.model)
        if bindings.selection_kind == "template":
            crew_alias = ""
        resolved_ok = bindings.requested_resolved
        if app_session_selects_bot(slot, bindings):
            # The first real turn refuses it, so nothing starts as the Bot.
            logger.info("Eager spawn: app slot %s names a Bot; not started", slot.key)
            return None
        await asyncio.to_thread(
            _require_session_memory_assignment, session_key, bindings.memory_store_name
        )
    except Exception:
        logger.warning(
            "Eager spawn: failed to resolve agent bindings for slot %s",
            slot.key,
            exc_info=True,
        )
        return None
    # Fail-safe mirror of the real turn's guard: if an app-owned slot
    # STILL did not resolve (self-heal missed, or the resolve threw), do
    # NOT register a speculative session — resolve_agent_bindings returns
    # the DEFAULT agent on a cold miss, so registering here would bind the
    # wrong agent and the first real turn could reuse that session instead
    # of hitting its own _AppAgentNotLoaded guard. Bail; the first real
    # turn self-heals and, if still cold, fails loud.
    if slot._app and not resolved_ok:
        logger.info(
            "Eager spawn: app slot %s unresolved after warm; leaving to first turn",
            slot.key,
        )
        return None
    if slot.agent and not resolved_ok:
        # The real turn refuses an unavailable explicit Crew Member.
        # Do not pre-register the resolver's Global fallback first;
        # doing so would leave an unrelated provider behind the error.
        logger.info(
            "Eager spawn: Bot %r is unresolved; leaving to first turn",
            slot.agent,
        )
        return None
    return _SlotBindings(_bound, cfg, bindings, kiro_agent, crew_alias, agent_model)


async def _slot_session_start(
    state: "DashboardState",
    slot: "_ChatSlot",
    session_key: str,
    *,
    allow_resume: bool,
    bot=False,
    bot_worker=False,
) -> _SlotSessionStart | None:
    """Resolve and record the bindings *slot*'s session starts on before a turn claims it.

    None leaves the start to the chat's first turn, where that turn refuses the
    bindings or sets something up before its claim: where
    :func:`_resolve_slot_bindings` answers None, a memory binding the resolver
    disagrees with, a member's private context, a resume (*allow_resume*) the
    kiro-cli harness answers with a replay, and a slot that changed or started a
    turn while the bindings were read. Otherwise the agent selection is recorded. *bot*
    lets a Bot's own thread start on the record it has (``bot_thread_start``), and
    *bot_worker* that thread's spare worker on the record its create vouched.
    """
    resolved = await _resolve_slot_bindings(slot, session_key)
    if resolved is None:
        return None
    _bound, cfg, bindings, kiro_agent, crew_alias, agent_model = resolved
    # A restored slot's recorded store is independently authoritative. If it disagrees with
    # today's resolver (deleted/renamed member, stale alias, or an in-flight switch), stand
    # down rather than warming a provider with either identity. The real turn owns the
    # fail-loud explanation. Valid named V1 stores keep the legacy eager path.
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE

    resolved_store = bindings.memory_store_name
    restored_store = slot.memory_store
    if not isinstance(resolved_store, str):
        logger.info(
            "Eager spawn: slot %s has no resolved memory store; leaving to first turn",
            slot.key,
        )
        return None
    if restored_store and (not isinstance(restored_store, str) or restored_store != resolved_store):
        logger.info(
            "Eager spawn: slot %s restored memory binding disagrees with resolver; "
            "leaving to first turn",
            slot.key,
        )
        return None
    selected_store = restored_store or resolved_store or DEFAULT_MEMORY_STORE
    settled = None
    if selected_store != DEFAULT_MEMORY_STORE:
        record = cfg.memory_stores.get(selected_store)
        version = getattr(record, "memory_version", None)
        owner = getattr(record, "owner_member", None)
        if version == 2 and isinstance(owner, str) and owner:
            if bot:
                settled = await asyncio.to_thread(settled_execution, slot, cfg, bindings)
            elif bot_worker:
                creator = state.get_slot(slot._created_by) if slot._created_by else None
                settled = await asyncio.to_thread(
                    settled_worker_execution, slot, creator, session_key, cfg, bindings
                )
            if not settled:
                logger.info("Eager spawn: member context slot %s left to first turn", slot.key)
                return None
        elif version != 1 or owner != "":
            logger.info(
                "Eager spawn: slot %s has an unavailable or inconsistent memory "
                "binding; leaving to first turn",
                slot.key,
            )
            return None
    # A resume the provider answers with a fresh session plus replay (Tool Search on, kiro
    # backend, direct dashboard key) can only come back ``resumed=False`` and be refused --
    # after a whole runtime was spawned and torn down. Ask the provider's own decision before
    # anything exists; the first real turn takes the same fresh-session path it always does.
    # The backend is the factory's own selection for this key.
    from kiro_crew.crewmate_harness import crewmate_backend_pin
    from kiro_crew.members import session_backend_pick

    pick = session_backend_pick(session_key)
    if allow_resume and resume_takes_tool_search_replay(
        tool_search=cfg.agent.tool_search,
        backend=select_provider_backend(
            session_key,
            cfg.agent.member_acp_backend,
            cfg.agent.acp_backend,
            backend_override=pick,
            crew_backend=crewmate_backend_pin(cfg, session_key) if pick is None else None,
            required_pick=None,
        ),
        channel_id=session_channel_id(state.sessions, slot, session_key),
        session_key=session_key,
    ):
        logger.info("Eager spawn: %s left to first turn (tool-search replay)", session_key)
        return None
    # Agent recovery awaits. A real turn or a slot mutation may therefore have landed after the
    # initial gate. Nothing is registered yet, so simply stand down; the current owner will
    # allocate from its current bindings.
    if state.get_slot(slot.key) is not slot or slot.running or _slot_binding(slot) != _bound:
        return None
    if settled:
        seed_posture(state, slot, cfg, settled)
        return _SlotSessionStart(_bound, kiro_agent, crew_alias, agent_model, selected_store)
    await asyncio.to_thread(
        record_agent_selection,
        session_key,
        _bound[0],
        bindings,
        memory_mode=slot.memory_mode,
    )
    if state.get_slot(slot.key) is not slot or slot.running or _slot_binding(slot) != _bound:
        return None
    return _SlotSessionStart(_bound, kiro_agent, crew_alias, agent_model, selected_store)
