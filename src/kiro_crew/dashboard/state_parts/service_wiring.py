"""The gateway's services on ``DashboardState``, and the hooks each one asks the state through.

:func:`attach_services` binds them and wires what they read back from the state: the memory
mode and steering of a session, its project scope, the notices of its tab. The constructor
calls it with the services it is given. A staged start builds the state before there are any,
with :class:`SessionsToCome` for the session manager, and attaches the real ones to that same
state once they exist (``dashboard/first_stage_chat.py``).

``DashboardState`` fields written here: ``sessions``, ``crons``, ``lessons``, ``subagents``,
``context_builder``, ``consolidator``, ``task_runner``, ``slack_client``; read: ``_slots``.
"""

from __future__ import annotations

import logging
import weakref
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew.dashboard.state_parts.slot_directory import _hydrate_slack_link
from kiro_crew.keepalive_route import serve_keepalive_route

if TYPE_CHECKING:
    from kiro_crew.dashboard._types import (
        ContextBuilder,
        CronService,
        HistoryConsolidator,
        LessonStore,
        SessionManager,
        SubagentManager,
        TaskRunner,
    )
    from kiro_crew.dashboard.state_parts.dashboard_state import DashboardState

logger = logging.getLogger("kiro_crew.dashboard.state")


class SessionsToCome:
    """The session manager of a state whose gateway has none yet: no session runs.

    It answers what building a saved chat and reading one ask of the real one, and nothing
    else, so a caller that needs a session fails instead of being told there is none.
    """

    def get_provider(self, _key: str) -> None:
        return None

    def session_keys(self) -> list[str]:
        return []

    def get_slack_link(self, _key: str) -> tuple[None, None]:
        """Unknown yet: :func:`attach_services` reads it for every chat built before it."""
        return None, None

    def set_autocompact_pct(self, _key: str, _pct: float | None) -> None:
        """Told to the real one by :func:`attach_services`."""

    def add_active_dashboard_slot(self, _key: str) -> None:
        """Told to the real one by :func:`attach_services`."""

    def set_active_dashboard_slots(self, _keys: Iterable[str]) -> None:
        """Told to the real one by :func:`attach_services`."""


def _while_alive(owner: Any, call: Callable[..., Any], gone: Callable[..., Any]):
    """A hook for a process-global seam that does not keep *owner* alive.

    ``DashboardState`` wires a few module globals that live for the process
    (``set_share_tree_placement_reader``, ``set_parent_project_resolver``,
    ``impl_llm.set_runner_factory``). A closure over the state there pins the state, and
    everything it holds, until the next state replaces it. The gateway keeps its state for
    the process, so this answers exactly as before; once *owner* is gone the hook returns
    ``gone(*args)``, which each call site chooses to equal that seam's "not wired" answer.
    An *owner* that cannot be weakly referenced is held strongly, as it always was.
    """
    try:
        ref = weakref.ref(owner)
    except TypeError:
        return lambda *args: call(owner, *args)

    def hook(*args: Any) -> Any:
        live = ref()
        return gone(*args) if live is None else call(live, *args)

    return hook


def _no_runner_after_close(model: str) -> Callable[[str], Any]:
    """The decisions runner once its session manager is gone: every ask raises.

    The lane treats a raising ``ask`` as a provider failure and fires the tick ungated,
    which is what it does with no runner registered at all.
    """

    async def runner(_prompt: str) -> str:
        raise RuntimeError(f"decisions runner for {model!r}: the session manager is gone")

    return runner


def attach_services(
    self: DashboardState,
    *,
    sessions: SessionManager,
    crons: CronService,
    lessons: LessonStore,
    subagents: SubagentManager | None = None,
    context_builder: ContextBuilder | None = None,
    consolidator: HistoryConsolidator | None = None,
    task_runner: TaskRunner | None = None,
    slack_client: Any = None,
) -> None:
    """Give the state the services its handlers run on. On the loop that serves it."""
    self.sessions = sessions
    # ``/api/session-keepalive`` looks a session up in this registry, so the
    # providers it publishes are the ones a Kiro Crew tool's heartbeat reaches.
    serve_keepalive_route(sessions)
    # The decisions seam's LLM lane needs ONE callable that runs a prompt on a
    # tool-less background session, and ``decisions/`` deliberately imports
    # nothing above itself -- so the wiring happens here, where the session
    # manager first exists. Here rather than in ``server.py`` because both the
    # gateway and the standalone dashboard attach their services here, and a lane
    # wired on only one of those paths is a lane that answers on one boot and
    # refuses on the other. Guarded: a lane that cannot be wired must not stop
    # the dashboard from booting, and an unwired lane already has a defined
    # behaviour -- every judged tick fires exactly as the ungated timer does.
    try:
        from kiro_crew.decisions import impl_llm

        impl_llm.set_runner_factory(
            _while_alive(
                sessions,
                lambda live, model: impl_llm.build_session_runner(live, model=model),
                _no_runner_after_close,
            )
        )
    except Exception:
        logger.debug("decisions: LLM lane runner not registered", exc_info=True)
    self.crons = crons
    self.lessons = lessons
    self.subagents = subagents
    self.consolidator = consolidator
    self.task_runner = task_runner
    self.slack_client = slack_client
    self.context_builder = context_builder
    if subagents is not None:
        _wire_subagents(self, subagents)
    if context_builder is not None:
        _wire_context_builder(self, context_builder)
    if self._slots:
        # Built before the session manager was there to say which thread each is linked to,
        # and to be told that they are open and at which fill each compacts.
        from kiro_crew.dashboard.chat_utils import _sync_dashboard_slots, effective_session_key

        for slot in list(self._slots.values()):
            _hydrate_slack_link(self, slot)
            if slot.autocompact_pct is not None:
                sessions.set_autocompact_pct(effective_session_key(slot), slot.autocompact_pct)
        _sync_dashboard_slots(self)


def _wire_subagents(state: DashboardState, subagents: SubagentManager) -> None:
    from kiro_crew.dashboard.external_turns import spawned_memory_mode
    from kiro_crew.dashboard.handlers._shared import (
        require_live_session_memory_mode,
        session_folder_steering_dirs,
        session_project_for_spawn_gate,
    )
    from kiro_crew.subagent import set_parent_project_resolver

    # Runtime services share the gateway's policy, never a model-supplied mode.
    subagents._memory_mode_for_session = lambda key: spawned_memory_mode(
        state, key, require_live_session_memory_mode(state, key)
    )
    # The spawn gate resolves a parent's project-scope agent spec in the
    # directory that parent's kiro-cli runs in.
    set_parent_project_resolver(
        _while_alive(state, session_project_for_spawn_gate, lambda _key: ())
    )
    # A child's prompt carries the folder steering its parent receives.
    subagents._parent_steering_dirs = lambda key: session_folder_steering_dirs(state, key)
    # A queued run a restart left reads its chat here (``_take_spawn_senders``).
    subagents.spawn_dashboard_state = state
    # Sub-agent runs wait out a branch switch on their repository the
    # same way turns do at ``_run_chat``'s entry.
    from kiro_crew.dashboard import repo_checkout_guard

    async def _checkout_gate(info: Any) -> None:
        await repo_checkout_guard.wait_for_subagent_checkout(state, info)

    subagents.pre_run_gate = _checkout_gate


def _wire_context_builder(state: DashboardState, context_builder: ContextBuilder) -> None:
    from kiro_crew.dashboard.chat_runner import read_tab_notices
    from kiro_crew.dashboard.external_turns import spawned_memory_mode
    from kiro_crew.dashboard.handlers._shared import (
        live_session_memory_mode,
        resolve_session_memory_mode,
    )

    context_builder.live_memory_mode_for_session = lambda key: live_session_memory_mode(state, key)
    context_builder.child_memory_mode_for_session = lambda key: spawned_memory_mode(
        state, key, live_session_memory_mode(state, key)
    )
    context_builder.memory_mode_for_session = lambda key: resolve_session_memory_mode(state, key)
    # A channel turn's build reads the sub-agent notices queued on its tab.
    context_builder.tab_notices_for_session = lambda key: read_tab_notices(state, key)
    # A Bot's `[DASHBOARD]` block reads its page's session folds from the unit
    # this state's live session serves, the one its Dashboard tab draws.
    context_builder.dashboard_state = state
