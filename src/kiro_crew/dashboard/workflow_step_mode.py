"""Which approval mode answers a dynamic workflow step's tool calls: its run's chat's.

A step (``workflows.agent_exec``, ``workflows.agent_pool``) runs with automatic approval
and nobody to ask, so a call that policy leaves to a person is refused. A run that a
chat's turn started follows that chat, by the rule its sub-agents follow
(``deny_override.spawned_child_follows_chat_mode``, ``answering_mode``):

* the chat's YOLO, its own or the whole gateway's, passes every unlocked deny rule but
  one held for a person, and answers a first use of an AWS account and role and a held
  Bot limit;
* its Trust answers the first AWS use, and passes a denied command whose rule asks only
  below Trust, and a denied command or a held limit of a kind the owner already allowed in
  that chat (``session_approvals``). Any other is refused, and the run's result says so.

A run that a card's, an app's, a channel's or a teammate's turn started follows nothing,
nor does one a teammate starts from the dashboard. A run no chat started is answered as the
session that started it: a scheduled job's run, or the gateway's YOLO alone for one from the
Workflows page.

Whether a run follows is read once, when it starts, and kept in memory with it
(:class:`RunLaunches`), so a run started again after a gateway restart follows nothing.
The mode is read on each call. Spec: ``docs/system-specs/modules/workflows.md``.
"""

from __future__ import annotations

import functools
import weakref
from collections import deque
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar, cast

if TYPE_CHECKING:
    from kiro_crew.dashboard.answering_mode import Answer

_T = TypeVar("_T")

#: The ``opts`` key a step's call carries its run's launch under.
LAUNCH_OPT = "_launch"
#: The key the dashboard's own pages send; it names no chat.
_DASHBOARD_PAGE_KEY = "dashboard:ui"
#: Ended runs whose launch is kept for a rerun; the oldest goes first. A run going on keeps
#: its own, however many start after it.
_MAX_LAUNCHES = 256


@dataclass(frozen=True)
class RunLaunch:
    """The session that started a workflow run, and whether its steps follow that chat."""

    state: Any
    #: The starting session, or the session a sub-agent's spawn tree started from.
    session_key: str
    #: Whether the chat's turn that started the run follows the chat's mode.
    follows: bool = False
    #: Whether a dashboard user who is not the machine's owner started the run.
    teammates: bool = False
    #: The Shared Crew teammates whose words the starting turn ran
    #: (``deny_override.spawned_child_senders``): the run follows only while they are
    #: admitted (:attr:`follows_now`).
    senders: tuple[str, ...] = ()

    @property
    def follows_now(self) -> bool:
        """:attr:`follows`, while every teammate in :attr:`senders` is still admitted."""
        from kiro_crew.shared_crew.turn_sender import rights_hold

        return self.follows and rights_hold(self.senders)

    @property
    def from_chat(self) -> bool:
        """Whether a chat's turn, a sub-agent or another run's step started the run."""
        from kiro_crew.apps.app_workflows import STEP_SESSION_PREFIXES

        return self.session_key.startswith(("dashboard:", "subagent:", *STEP_SESSION_PREFIXES))

    @property
    def lender(self) -> str | None:
        """The session whose mode answers the run's steps (``answering_mode.of_session``),
        or ``None``: a messaging channel's conversation lends none, nor does a chat whose
        turn did not follow its mode when it started the run, nor anything a teammate's."""
        from kiro_crew.messaging.link import is_channel_session_key

        if (
            self.teammates
            or is_channel_session_key(self.session_key)
            or (self.from_chat and not self.follows_now)
        ):
            return None
        return self.session_key

    def answer(self) -> Answer:
        """What answers for the run's steps now (``answering_mode.of_session``)."""
        from kiro_crew.dashboard import answering_mode

        if self.lender is None:
            return answering_mode.NOTHING
        return answering_mode.of_session(self.state, self.lender, started=self.follows_now)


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


@dataclass
class _Arrival:
    """The start request being served: its caller, and the caller's launch as it read when
    the request arrived (:func:`launch_on_arrival`)."""

    caller: str
    launch: RunLaunch
    #: Set when the request ends. The run it starts copies the request's context and runs
    #: on in it, and so does each turn that run's end starts.
    served: bool = False


_ARRIVED: ContextVar[_Arrival | None] = ContextVar("arrived_launch", default=None)


class RunLaunches:
    """The launch of each run this gateway process started, in memory only."""

    def __init__(self, state: Any) -> None:
        self._state = state
        #: Weak: a run's calls hold its launch (:meth:`bind`) while it goes on, and
        #: ``_recent`` holds the last ones' after that.
        self._by_run: weakref.WeakValueDictionary[str, RunLaunch] = weakref.WeakValueDictionary()
        self._recent: deque[RunLaunch] = deque(maxlen=_MAX_LAUNCHES)

    def read(self, session_key: str, *, rerun_of: str = "") -> RunLaunch:
        """The launch of a run *session_key* starts now, before the start awaits anything:
        a turn that ends meanwhile cannot lend the next turn's mode.

        A run another run's step starts takes that run's. So does the owner's own rerun
        (*rerun_of*), which is a click and no turn of the chat; one this process did not
        start follows nothing. A teammate's start is theirs, a rerun included, whatever
        session it names.
        """
        from kiro_crew.apps.app_workflows import _step_run_id, is_step_session_key
        from kiro_crew.dashboard.deny_override import (
            live_run_on,
            spawned_child_follows_chat_mode,
            spawned_child_senders,
        )

        if session_key == _DASHBOARD_PAGE_KEY:
            session_key = ""
        arrived = _ARRIVED.get()
        if arrived is not None and not arrived.served:
            if arrived.launch.teammates or (arrived.caller == session_key and not rerun_of):
                return arrived.launch
        if rerun_of or is_step_session_key(session_key):
            return self.of_run(rerun_of or _step_run_id(session_key), session_key)
        root = session_key
        if session_key.startswith("subagent:"):
            run = live_run_on(self._state, session_key)
            root = (
                getattr(run, "root_session_key", "")
                or getattr(run, "parent_session_key", "")
                or session_key
            )
        follows = spawned_child_follows_chat_mode(self._state, session_key)
        senders = spawned_child_senders(self._state, session_key)
        return RunLaunch(self._state, root, follows, senders=senders)

    def of_run(self, run_id: str, session_key: str) -> RunLaunch:
        """Run *run_id*'s launch; for one this process did not start, one that follows
        nothing."""
        return self._by_run.get(run_id) or RunLaunch(self._state, session_key)

    def bind(
        self, run_id: str, launch: RunLaunch, agent_fn: Callable[[str, dict], Any]
    ) -> Callable[[str, dict], Any]:
        """*agent_fn* with *launch* on each of run *run_id*'s calls (:func:`under_launch`)."""
        self._by_run[run_id] = launch
        self._recent.append(launch)

        async def _call(prompt: str, opts: dict) -> Any:
            return await agent_fn(prompt, {**opts, LAUNCH_OPT: launch})

        return _call


def _launches_of(state: Any) -> RunLaunches | None:
    """The launches *state*'s workflow service keeps, or ``None`` with no such service."""
    port = getattr(getattr(state, "workflow_service", None), "_session_port", None)
    launches = getattr(port, "launches", None)
    return launches if isinstance(launches, RunLaunches) else None


def launch_read(state: Any, session_key: str) -> RunLaunch:
    """The launch of a run *session_key* starts now (:meth:`RunLaunches.read`)."""
    return (_launches_of(state) or RunLaunches(state)).read(session_key)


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
    noted: Callable[[Any], str | None] | None = None,
) -> Callable[[Any], Awaitable[_T]]:
    """*handler*, a route that starts a run, with its caller's launch read when the request
    arrives, before the handler awaits anything (:meth:`RunLaunches.read`).

    The session header is believed from an internal caller, whose session the handler
    then checks, and from the machine's owner; a teammate passes the owner gate too.
    A teammate's words are noted in the chat the run's result reaches: the caller's, or
    the one *noted* names for the request (a rerun's prior run's); *noted* answering
    ``None`` names no run at all, so nothing is noted and the handler refuses it.
    """

    @functools.wraps(handler)
    async def _handle(request: Any) -> _T:
        # circular import: the handlers import this module.
        from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

        state = request.app.get("state")
        launches = _launches_of(state)
        key = request.headers.get("X-Session-Key", "")
        key = "" if key == _DASHBOARD_PAGE_KEY else key
        arrived = None
        try:
            trusted = request.get("internal_auth") is True or is_host_owner_dashboard_request(
                request
            )
        except KeyError:  # an app with no dashboard state has no owner
            trusted = False
        if not trusted:
            from kiro_crew.dashboard import deny_override

            # Noted in the chat the run reports to; a run with no chat could be noted
            # nowhere.
            chat = noted(request) if noted is not None else key
            not_noted = (
                None
                if chat is None
                else await deny_override.note_or_refusal(state, request, "", chat)
            )
            if not_noted is not None:
                return cast(_T, not_noted)
            arrived = _Arrival(key, RunLaunch(state, key, teammates=True))
        elif launches is not None:
            arrived = _Arrival(key, launches.read(key))
        token = _ARRIVED.set(arrived)
        try:
            return await handler(request)
        finally:
            if arrived is not None:
                arrived.served = True
            _ARRIVED.reset(token)

    return _handle
