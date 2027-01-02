"""Which agent an app-owned dashboard slot runs as: whether the app's binding applies, whether
the turn's backend may run the app's own agent, retiring and recovering the app agent's
session, the except arm for an app agent that is not loaded
(``_on_app_agent_not_loaded``), and the refusal of an app's session that would run as a
Bot (``app_session_selects_bot``, ``_refuse_app_bot_turn``)."""

from __future__ import annotations

import asyncio
import functools
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.chat_utils import APP_AGENT_REFUSED_KIND
from kiro_crew.dashboard.crew_api_app_turn import grant_of
from kiro_crew.dashboard.slot_ownership import (
    BOT_IDENTITY_DENIED,
    _record_isolation_denial,
    selects_bot_identity,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        DashboardState,
        KiroCrewConfig,
        ResolvedBindings,
        _ChatSlot,
        _MemoryUnavailable,
        effective_session_key,
        logger,
        resolve_agent_bindings,
        resolve_session_agent_bindings,
        subprocess_executor,
    )
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn

#: The row a turn ends on when an app's session would run as a Bot.
APP_BOT_TURN_REFUSAL = (
    "This session belongs to an app, and an app's session cannot run as a Bot. "
    "Start a new session on one of the app's own agents; a template that shares a "
    'Bot\'s name is picked with agent_kind "template".'
)
#: The row a grant's turn ends on when it cannot run as a currently allowed Bot.
LOCAL_GRANT_TURN_REFUSAL = (
    "This session belongs to a local grant and can only run as a Bot that grant "
    "currently allows. The selected agent is not an allowed Bot."
)


def app_session_selects_bot(slot: "_ChatSlot", bindings: "ResolvedBindings | None") -> bool:
    """Whether a turn on app-owned *slot* would run as a Bot.

    The owner approves the paths an app may call (``permissions.api``), never a
    Bot: owning a session gives an app no claim on a Bot's memory store or on
    its chat, with the Permissions that chat takes. So an app's session never
    runs on what is a Bot's own (``slot_ownership.selects_bot_identity``),
    whether the Bot's name is only stamped on the slot (no execution record yet)
    or an execution record already names the Bot or runs on its store. The same
    rule ``apps.cron_sdk`` and ``apps.spawn_sdk`` hold: an app does not reach a
    Bot by naming it. A session that is not an app's is never judged here.
    """
    return bool(getattr(slot, "_app", "")) and selects_bot_identity(bindings)


def _refuse_app_bot_turn(
    slot: "_ChatSlot", bindings: "ResolvedBindings | None", *, granted: bool = False
) -> bool:
    """End an app-owned turn whose resolved selection is not allowed; True when refused.

    The caller returns before it attaches a memory store or writes an execution
    record. A local grant's session requires *granted*, which says the grant may
    run this Bot now (``crew_api_app_turn.runs_listed_bot``). Other apps' sessions
    must not select a Bot's identity.
    """
    local_grant = bool(grant_of(slot))
    if granted or (not local_grant and not app_session_selects_bot(slot, bindings)):
        return False
    if local_grant:
        logger.warning(
            "refusing the turn on slot %s: its agent %r does not select a Bot its local "
            "grant may run",
            slot.key,
            slot.agent,
        )
        from kiro_crew.dashboard import crew_api_app_chats

        refusal = crew_api_app_chats.refusal(slot) or LOCAL_GRANT_TURN_REFUSAL
    else:
        # The owner's own switch on an installed app's tab ends here too.
        logger.warning(
            "refusing the turn on slot %s: the session belongs to app %r and its agent %r "
            "selects a Bot's own memory store or chat (%s); an app's session never runs as "
            "a Bot, whoever picked the agent",
            slot.key,
            slot._app,
            slot.agent,
            (
                "the session's execution record names it"
                if getattr(bindings, "execution_context", None) is not None
                else "the name is stamped on the slot, with no execution record yet"
            ),
        )
        refusal = APP_BOT_TURN_REFUSAL
    _record_isolation_denial(
        slot._app, "chat_runner.turn_admission", f"slot={slot.key}", BOT_IDENTITY_DENIED
    )
    # shortcut: English only; add gateway-notice tokens when these rows are localized.
    slot.append("error", refusal, "msg msg-err", meta={"kind": APP_AGENT_REFUSED_KIND})
    return True


def app_agent_binding_applies(slot: "_ChatSlot") -> bool:
    """Whether *slot*'s app-agent binding still names the agent it runs as.

    The binding is bound to the agent name (``<app>/<agent>``): a session
    switched to another agent keeps the field, and both the per-turn check in
    ``_run_chat`` and the eager-spawn opt-out apply only while the session runs
    as the bound agent. One predicate for both, so they cannot drift.
    """
    owner_app, _, owner_agent = (slot.app_agent_owner or "").partition("/")
    return bool(owner_app and owner_agent and slot.agent == owner_agent)


async def _retire_app_agent_session(
    state: "DashboardState", slot: "_ChatSlot", session_key: str
) -> None:
    """Cancel *slot*'s pending eager start and remove any session it registered.

    Called when an app-owned turn is refused: whatever is registered under
    *session_key* was resolved without the ownership check and must not serve a
    later turn. A start no turn prompted also loses its resume pointer
    (``forget_unused_start``), so that later turn starts fresh instead of
    resuming an empty session.
    """
    eager = getattr(slot, "_eager_spawn_task", None)
    if eager is not None and not eager.done():
        eager.cancel()
        await asyncio.gather(eager, return_exceptions=True)
    sessions = getattr(state, "sessions", None)
    if sessions is not None and sessions.has_session(session_key):
        await sessions.remove(session_key, forget_unused_start=True)


async def _recover_app_agent_binding(
    cfg: "KiroCrewConfig", slot: "_ChatSlot", *, project: str | None
) -> ResolvedBindings:
    """Re-register an app-owned slot's resources from source, then re-resolve.

    The last recovery rung for an app slot whose agent stayed unresolved after
    the snapshot rescan: the spec was never materialized even though the source
    is intact (a plain gateway restart re-materializes every ENABLED app via
    ``reconcile_enabled_app_resources``, so this is what avoids that restart and
    heals mid-turn). Uses ``register_app`` — not the narrower
    ``refresh_app_agents`` — so the app's MCP servers are registered BEFORE its
    agents; re-materializing only the agent would inline an empty server map and
    recreate an agent whose own tool refs dangle (dispatches, tools never mount).
    Gated on ``is_app_enabled`` held under ``app_lifecycle_lock`` so a concurrent
    disable/uninstall cannot race recovery into reactivating a deregistered
    agent; a disabled app is left to fail loud. A recovery failure only logs —
    the re-resolve below then simply returns the still-cold bindings. Returns the
    freshly resolved bindings; the caller reassigns its own locals from them.
    """
    # Local imports mirror server.py's reconcile import to avoid a top-level
    # apps<->dashboard cycle.
    from kiro_crew.apps.bridges import register_app
    from kiro_crew.apps.manager import app_lifecycle_lock, is_app_enabled

    try:
        loop = asyncio.get_running_loop()
        async with app_lifecycle_lock(slot._app):
            if await loop.run_in_executor(subprocess_executor(), is_app_enabled, slot._app):
                # register_app runs in an executor thread that cannot be
                # cancelled. Shield the await so cancelling THIS coroutine (e.g.
                # an eager-spawn task being cancelled) does NOT release the
                # lifecycle lock while that thread is still writing — a concurrent
                # disable could otherwise acquire the lock, deregister the app,
                # and have the still-running thread republish a now-disabled
                # agent. On cancel, wait for the thread to finish before letting
                # the lock release, then propagate the cancellation.
                fut = loop.run_in_executor(subprocess_executor(), register_app, slot._app)
                try:
                    await asyncio.shield(fut)
                except asyncio.CancelledError:
                    await fut
                    raise
    except Exception:  # noqa: BLE001 — a recovery failure only costs the fail-loud
        logger.warning(
            "Failed to re-register app resources from source for app slot %s",
            slot.key,
            exc_info=True,
        )
    selected_agent = slot.agent
    bindings = await asyncio.to_thread(
        functools.partial(resolve_session_agent_bindings, agent_kind=slot.agent_kind),
        resolve_agent_bindings,
        cfg,
        effective_session_key(slot),
        selected_agent or None,
        project,
    )
    if slot.agent != selected_agent:
        raise _MemoryUnavailable(
            "memory_unavailable: agent changed during recovery; retry the turn"
        )
    return bindings


def _provider_backend(provider: Any) -> str | None:
    """The backend id *provider*'s own capabilities name, or None when it names none.

    ``apps.agent_launch.launch_provider_backend``, the one reading.
    """
    from kiro_crew.apps.agent_launch import launch_provider_backend

    return launch_provider_backend(provider)


def _app_agent_host_allowed(provider: Any) -> bool:
    """Whether *provider*'s backend launches its agent from the agent spec.

    ``apps.agent_launch.app_agent_host_allowed``, the one rule.
    """
    from kiro_crew.apps.agent_launch import app_agent_host_allowed

    return app_agent_host_allowed(provider)


def _runs_app_agent_launch(provider: Any, launch_name: str) -> bool:
    """Whether kiro-cli behind *provider* was asked for *launch_name* and nothing else.

    ``apps.agent_launch.runs_app_agent_launch``, the one check.
    """
    from kiro_crew.apps.agent_launch import runs_app_agent_launch

    return runs_app_agent_launch(provider, launch_name)


async def _app_agent_turn_backend(
    state: "DashboardState", session_key: str, cfg: "KiroCrewConfig | None"
) -> str | None:
    """The backend the turn about to be claimed for *session_key* would run on.

    ``apps.agent_launch.app_agent_turn_backend``, the one read, which an app's agent
    turn asks too.
    """
    from kiro_crew.apps.agent_launch import app_agent_turn_backend

    return await app_agent_turn_backend(state.sessions, session_key, cfg)


async def _on_app_agent_not_loaded(turn: _ChatTurn, exc) -> None:
    """The slot's app agent is not loaded."""
    slot = turn.slot
    # An app-owned slot whose agent never materialized, even after the
    # self-heal warm. Deliberately terminal: running the default agent here is
    # the exact silent substitution this guards against. Surface the naming
    # card through the same ``slot.append("error", ...)`` path as every other
    # terminal turn error, but do NOT record a session failure — nothing
    # failed to run, the agent simply is not loaded yet, and the user's next
    # send (once the warm lands) should start clean.
    logger.warning("App agent not loaded for slot %s: %s", slot.key, exc)
    # Stays English: the row's whole text is the exception's own message, so a
    # token would carry it verbatim and localize nothing of ours.
    slot.append("error", str(exc), "msg msg-err")
    _crew_log_error = type(exc).__name__
    turn._crew_log_error = _crew_log_error
    turn._gave_up = True
