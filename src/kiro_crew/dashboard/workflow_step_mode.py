"""Which approval mode answers a dynamic workflow step's tool calls: its run's chat's.

A step (``workflows.agent_exec``, ``workflows.agent_pool``) runs with automatic approval
and nobody to ask, so a call that policy leaves to a person is refused. A run that a
chat's turn started follows that chat, by the rule its sub-agents follow
(``deny_override.spawned_child_follows_chat_mode``, ``deny_override.run_mode``):

* the chat's YOLO, its own or the whole gateway's, passes every unlocked deny rule but
  one held for a person, and answers a first use of an AWS account and role and a held
  Bot limit;
* its Trust answers the first AWS use, and passes a denied command or a held limit of a
  kind the owner already allowed in that chat (``session_approvals``). Any other is
  refused, and the run's result says so.

A run that a card's, an app's, a channel's or a teammate's turn started follows nothing.
A run no chat started (a cron job's, the Workflows page's) is answered by the gateway's
YOLO alone (``llm_helpers_parts.tool_approval``).

Whether a run follows is read once, when it starts, and kept in memory with it
(:class:`RunLaunches`), so a run started again after a gateway restart follows nothing.
The mode is read on each call. Spec: ``docs/system-specs/modules/workflows.md``.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, TypeVar

_T = TypeVar("_T")

#: The ``opts`` key a step's call carries its run's launch under.
LAUNCH_OPT = "_launch"
#: The key the dashboard's own pages send; it names no chat.
_DASHBOARD_PAGE_KEY = "dashboard:ui"
#: Runs whose launch is kept for a rerun or a run their steps start; the oldest goes first.
_MAX_LAUNCHES = 256


@dataclass(frozen=True)
class RunLaunch:
    """The session that started a workflow run, and whether its steps follow that chat."""

    state: Any
    #: The starting session, or the session a sub-agent's spawn tree started from.
    session_key: str
    #: The name ``deny_override.run_mode`` reads a sub-agent's own flag by.
    _deny_follows_chat_mode: bool = False

    @property
    def from_chat(self) -> bool:
        """Whether a chat's turn, a sub-agent or another run's step started the run."""
        from kiro_crew.apps.app_workflows import STEP_SESSION_PREFIXES

        return self.session_key.startswith(("dashboard:", "subagent:", *STEP_SESSION_PREFIXES))

    @property
    def from_channel(self) -> bool:
        """Whether a messaging channel's conversation started the run: no mode answers it."""
        from kiro_crew.messaging.link import is_channel_session_key

        return is_channel_session_key(self.session_key)

    def mode(self) -> str:
        """The followed chat's mode now: ``"yolo"``, ``"trust"`` or ``""``. A memory read."""
        from kiro_crew.dashboard.deny_override import run_mode

        if not self._deny_follows_chat_mode:
            return ""
        return run_mode(self.session_key, self, inherits_auto=False, state=self.state)

    def waivers(self) -> frozenset[str]:
        """The deny-rule keys the owner allowed in the chat's session, by kind or by rule.

        Never one held for a person, and none YOLO itself leaves to a card
        (``deny_override.yolo_waiver_keys``). Blocking: it reads config and the keystone.
        """
        from kiro_crew.dashboard.deny_override import root_chat, yolo_waiver_keys
        from kiro_crew.dashboard.session_approvals import covers, deny_kind, kinds_of

        slot = root_chat(self.session_key, self.state)[1]
        allowed = frozenset(getattr(slot, "_deny_waivers", None) or ())
        if not allowed and not kinds_of(slot):
            return frozenset()
        return frozenset(
            key for key in yolo_waiver_keys() if key in allowed or covers(slot, deny_kind(key))
        )

    def limits_left(self, held: list[str]) -> list[str]:
        """The held Bot limits *held* without those the owner allowed in the chat's session."""
        from kiro_crew.dashboard.deny_override import root_chat
        from kiro_crew.dashboard.session_approvals import covers, limit_kind

        slot = root_chat(self.session_key, self.state)[1]
        return [limit for limit in held if not covers(slot, limit_kind(limit))]


#: The launch of the run whose step's turn is streaming in this context.
_STEP_LAUNCH: ContextVar[RunLaunch | None] = ContextVar("workflow_step_launch", default=None)


def current_launch() -> RunLaunch | None:
    """The launch of the run whose step asks now, or ``None`` outside a step's turn."""
    return _STEP_LAUNCH.get()


async def under_launch(opts: dict[str, Any], turn: Awaitable[_T]) -> _T:
    """Await a step's model *turn* with its run's launch (:data:`LAUNCH_OPT`) in reach of
    each permission request the turn makes, and of nothing after it."""
    token = _STEP_LAUNCH.set(opts.get(LAUNCH_OPT))
    try:
        return await turn
    finally:
        _STEP_LAUNCH.reset(token)


#: ``(session key, launch)``: the caller of the start request being served, and its launch
#: as it read when the request arrived (:func:`launch_on_arrival`).
_ARRIVED: ContextVar[tuple[str, RunLaunch] | None] = ContextVar("arrived_launch", default=None)


class RunLaunches:
    """The launch of each run this gateway process started, in memory only."""

    def __init__(self, state: Any) -> None:
        self._state = state
        self._by_run: dict[str, RunLaunch] = {}

    def read(self, session_key: str, *, rerun_of: str = "") -> RunLaunch:
        """The launch of a run *session_key* starts now, before the start awaits anything:
        a turn that ends meanwhile cannot lend the next turn's mode.

        A run another run's step starts takes that run's. So does the owner's own rerun
        (*rerun_of*), which is a click and no turn of the chat; one this process did not
        start follows nothing.
        """
        from kiro_crew.apps.app_workflows import _step_run_id, is_step_session_key
        from kiro_crew.dashboard.deny_override import (
            live_run_on,
            spawned_child_follows_chat_mode,
        )

        if session_key == _DASHBOARD_PAGE_KEY:
            session_key = ""
        if rerun_of or is_step_session_key(session_key):
            run_id = rerun_of or _step_run_id(session_key)
            return self._by_run.get(run_id) or RunLaunch(self._state, session_key)
        arrived = _ARRIVED.get()
        if arrived is not None and arrived[0] == session_key:
            return arrived[1]
        root = session_key
        if session_key.startswith("subagent:"):
            run = live_run_on(self._state, session_key)
            root = (
                getattr(run, "root_session_key", "")
                or getattr(run, "parent_session_key", "")
                or session_key
            )
        return RunLaunch(
            self._state, root, spawned_child_follows_chat_mode(self._state, session_key)
        )

    def bind(
        self, run_id: str, launch: RunLaunch, agent_fn: Callable[[str, dict], Any]
    ) -> Callable[[str, dict], Any]:
        """*agent_fn* with *launch* on each of run *run_id*'s calls (:func:`under_launch`)."""
        self._by_run[run_id] = launch
        while len(self._by_run) > _MAX_LAUNCHES:
            self._by_run.pop(next(iter(self._by_run)))

        async def _call(prompt: str, opts: dict) -> Any:
            return await agent_fn(prompt, {**opts, LAUNCH_OPT: launch})

        return _call


def _launches_of(state: Any) -> RunLaunches | None:
    """The launches *state*'s workflow service keeps, or ``None`` with no such service."""
    port = getattr(getattr(state, "workflow_service", None), "_session_port", None)
    launches = getattr(port, "launches", None)
    return launches if isinstance(launches, RunLaunches) else None


def step_launch(session_key: str, state: Any = None) -> RunLaunch | None:
    """The launch of the run whose step *session_key* is, or ``None`` for another key.

    A run this process does not know keeps the step's own key and follows nothing.
    """
    from kiro_crew.apps.app_workflows import is_step_session_key
    from kiro_crew.dashboard.deny_override import live_dashboard_state

    if not is_step_session_key(session_key):
        return None
    launches = _launches_of(live_dashboard_state(state))
    return RunLaunch(state, session_key) if launches is None else launches.read(session_key)


def launch_on_arrival(
    handler: Callable[[Any], Awaitable[_T]],
) -> Callable[[Any], Awaitable[_T]]:
    """*handler*, a route that starts a run, with its caller's launch read when the request
    arrives, before the handler awaits anything (:meth:`RunLaunches.read`)."""

    @functools.wraps(handler)
    async def _handle(request: Any) -> _T:
        launches = _launches_of(request.app["state"])
        key = request.headers.get("X-Session-Key", "")
        token = _ARRIVED.set(None if launches is None else (key, launches.read(key)))
        try:
            return await handler(request)
        finally:
            _ARRIVED.reset(token)

    return _handle
