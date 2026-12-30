"""How many agent model turns the account carries at once, learned from its throttles.

The model account has a per-account rate limit Kiro Crew cannot read: no answer
names it, it changes, and another client on the same account takes part of it.
What Kiro Crew does see is the per-account rate throttle itself
(``AcpError.user_rate_limit``). So the agent budget (:mod:`kiro_crew.agent_budget`)
learns a cap on the agent turns it runs at once from those throttles, and agent
work waits in its line at that cap instead of bouncing off the limit.

The rules are the adaptive controller's (:mod:`kiro_crew.adaptive.policy`), applied
to this one count rather than a second controller of its own:

* **No throttle, no cap.** Until the first per-account throttle the cap is ``None``
  and admission is exactly what it was.
* **Decrease** on a per-account throttle: the cap (or, with no cap yet, the agent
  turns in flight) times the policy's ``DEFAULT_DECREASE_FACTOR``, even when that is
  below the turns still running. The limit is on how fast the account's requests
  arrive, and an
  agent turn past it waits inside the engine instead of failing, so a cut to the
  turns running would only stop the next one from starting. A cut takes effect as
  running turns end: inside the policy's decrease cooldown, or while more agent
  turns run than the cap (the last cut has not taken effect yet), a further
  throttle moves nothing, so the burst a fleet meets at once is one cut.
* **Level.** The cap an agent-side throttle set is the level. A person's throttle
  cuts the cap by one below the agent turns running and leaves the level alone.
* **Increase** ``+1`` per clean window (``DEFAULT_INCREASE_CLEAN_SECS``) once a full
  wave of the current cap has ended (``min(DEFAULT_INCREASE_SUCCESSES, cap)`` agent
  turns) with agent work waiting on the cap: the policy's congestion-avoidance rule,
  and only back up to the level, never past it.
* **Probe.** At the level, with agent work waiting and no throttle for
  :data:`PROBE_SECS`, the level rises by :data:`PROBE_STEP`. Agent work runs one
  below the cap, so a probe of two puts agents one past a limit that did not move:
  an agent meets that throttle, the free place stays free. That is how the cap
  follows a limit that went up while a fleet never drains. The step never grows:
  the engine retries most throttles inside the call and Crew hears only the ones
  it gave up on, so a quiet stretch does not mean the account had room.
* **Lift**: no throttle and no agent work waiting on the cap for the policy's
  ``DEFAULT_IDLE_RECOVERY_SECS``, and the cap is gone; the next burst learns again.
* **One per account.** The budget keeps one cap per sign-in and harness
  (``fabric_engine_capacity.ThrottleKey``); a throttle naming another account than the
  one a cap was learned under starts that cap over.

A person's turns and a conductor's own are never counted against it and never
wait for it; the budget decides that (:meth:`AgentBudget._held_back`). A person's
turn still opens a model stream on the same account, so agent work runs one place
below the cap at all times, which keeps a place free for a person, and a person's
throttled turn cuts the cap to one below the agent turns running, past the cooldown.

Every path an agent turn meets a throttle on teaches it through
:func:`teach_from_throttle`. While Kiro's request limit gate is on
(``acp.request_limit_gate``) it paces those throttles, and this cap learns nothing.

It counts only agent turns that may have a model call in flight: a turn asleep
before its own retry, or parked in tool calls for ``agent_budget.PARK_SECS``
(``acp.turn_park``), keeps its slot and stops counting.

What it cannot see: it counts turns. An engine can run several model streams
inside one turn (its own sub-agents, a workflow inside the engine), and a turn
that waits out a retry inside itself still counts while it waits. A tool that
itself calls the model on the same account leaves the count with its turn.

A parked turn coming back is held on KAS only. That engine waits for its
client's ``postToolUse`` hooks list after every tool call, before the next model
request. An engine no person waits on is told hooks are on while this cap is on
(``acp.runtime_spawn_launch``). Kiro Crew answers every list empty and holds that
answer for an agent turn back from a park while agent turns are at the cap, or
with no cap at :class:`StartWidth`. The hold is first in, first out and bounded
(:meth:`AgentBudget.takes_return`). Elsewhere the engine sends the next request
as soon as the result is in. Many parked turns coming back at once then all
count again past the cap, and only new agent work waits. A call whose terminal
frame never comes, and a model step that sends Crew no frame, leave a turn off
the count until its next frame.
"""

from __future__ import annotations

import logging
import math
from collections import deque
from typing import Any

from kiro_crew.adaptive.policy import (
    DEFAULT_DECREASE_COOLDOWN_SECS,
    DEFAULT_DECREASE_FACTOR,
    DEFAULT_IDLE_RECOVERY_SECS,
    DEFAULT_INCREASE_CLEAN_SECS,
    DEFAULT_INCREASE_SUCCESSES,
)
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_LEARNED_THROTTLE_CAP
from kiro_crew.fabric_engine_capacity import ThrottleKey

logger = logging.getLogger(__name__)

#: The fewest agent turns the cap ever lets run.
FLOOR = 1
#: A quiet stretch at the level before a probe past it: five clean windows.
PROBE_SECS = 5 * DEFAULT_INCREASE_CLEAN_SECS
#: A probe's step. Two, because agent work runs one below the cap.
PROBE_STEP = 2
#: Clean windows whose peak :class:`StartWidth` keeps. A window rolls only when a count
#: is noted, so 60 windows can span far more than 30 minutes.
_WIDTH_WINDOWS = 60
#: The most :class:`StartWidth` ever gives, so a burst of returns before the first
#: throttle cannot double past it. The learned cap is not bound by it.
START_WIDTH_CEILING = 336
#: Cap changes kept for status reads.
_HISTORY = 8
_NEVER = float("-inf")


def enabled_now() -> bool:
    """Whether the runtime fabric is on and the gateway runs a harness in
    :data:`ACP_BACKENDS_LEARNED_THROTTLE_CAP`: the cap has no setting of its own. Reads
    the adopted config snapshot, never the file; with no snapshot (no watcher: the CLI,
    a test) the default backend decides. Off while the runtime fabric is off: main has no cap."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return False
    try:
        from kiro_crew.config import live

        agent = getattr(live.snapshot(), "agent", None)
    except Exception:  # noqa: BLE001 - an unreadable config keeps the defaults
        agent = None
    if agent is None:
        from kiro_crew.acp_backends import DEFAULT_ACP_BACKEND

        return DEFAULT_ACP_BACKEND in ACP_BACKENDS_LEARNED_THROTTLE_CAP
    return getattr(agent, "acp_backend", None) in ACP_BACKENDS_LEARNED_THROTTLE_CAP


def throttle_teaches_cap(exc: BaseException, signal: Any) -> bool:
    """Whether a throttle moves the cap: a rate throttle the engine tagged as the
    per-account limit (``AcpError.user_rate_limit``) that names no retry-after.

    A throttle with a retry-after (a shared-capacity one) is waited out, never
    learned from; a spent quota or credit allowance is no rate throttle at all. Nor
    is one that Kiro's request limit gate paces (``agent.request_limit_gate``): the
    gate learns its own cap from the same throttle and holds every prompt to it, so
    a second cap would cut twice. *signal* is the throttle's ``taskq.dependency`` signal.
    """
    from kiro_crew.agent_sdk.request_limit import paces
    from kiro_crew.taskq.dependency import KIND_RATE_LIMITED

    return (
        getattr(signal, "kind", None) == KIND_RATE_LIMITED
        and getattr(signal, "retry_at", None) is None
        and getattr(exc, "user_rate_limit", False) is True
        and not paces(exc)
    )


def teach_from_throttle(
    exc: BaseException, *, key: str = "", account: str = "", signal: Any = None
) -> bool:
    """The one call every path makes when a turn meets a provider throttle: a chat
    turn's recovery, ``stream_and_collect`` (workflow steps, cron, background and
    task turns), a Crew sub-agent's turn.

    Teaches the agent budget's cap from a throttle :func:`throttle_teaches_cap`
    accepts, while the cap is on; anything else is left to the caller. *signal* is
    the throttle's ``taskq.dependency`` signal when the caller already classified
    it. Whether the cap was taught. Never raises.
    """
    try:
        if signal is None:
            from kiro_crew.taskq.dependency import classify_exception

            signal = classify_exception(exc)
        if signal is None or not throttle_teaches_cap(exc, signal):
            return False
        from kiro_crew.agent_budget import AGENT_BUDGET

        if not AGENT_BUDGET.learns_cap():
            return False
        AGENT_BUDGET.note_throttle(key=key, per_account=True, account=account)
        return True
    except Exception:  # noqa: BLE001 - observing a throttle must never fail the turn
        logger.debug("learned throttle cap: teaching failed", exc_info=True)
        return False


#: Where :func:`note_process_account` keeps a sign-in on the process that loaded it. Not
#: ``spawn_identity``: the account sweep reads that one to end sessions.
_PROCESS_ACCOUNT = "_throttle_account"


def _process_of(provider: Any) -> Any:
    """The shared process a provider's session runs on, or ``None``."""
    for holder in (provider, getattr(provider, "client", None), getattr(provider, "_client", None)):
        runtime = getattr(holder, "_runtime", None)
        if runtime is not None:
            return runtime
    return None


def note_process_account(provider: Any) -> None:
    """Keep *provider*'s own stamp on its process too: a sub-agent or a step opened on a
    chat's process carries no stamp, and the chat may be gone when it is asked for."""
    stamp, process = getattr(provider, "spawn_identity", None), _process_of(provider)
    if isinstance(stamp, str) and stamp and process is not None and not account_of(process):
        try:
            setattr(process, _PROCESS_ACCOUNT, stamp)
        except Exception:  # noqa: BLE001 - its tenants then stay of unknown account
            logger.debug("learned throttle cap: a process refused its account", exc_info=True)


def account_of(provider: Any) -> str:
    """The sign-in a provider's process loaded, or ``""`` unknown: its own spawn stamp,
    else the one its shared process carries."""
    process = _process_of(provider)
    for holder, name in (
        (provider, "spawn_identity"),
        (provider, _PROCESS_ACCOUNT),
        (process, "spawn_identity"),
        (process, _PROCESS_ACCOUNT),
    ):
        stamp = getattr(holder, name, None)
        if isinstance(stamp, str) and stamp:
            return stamp
    return ""


def throttle_key_of(provider: Any) -> ThrottleKey:
    """Whose rate limit *provider*'s turns run under: its harness, and its sign-in when
    that harness answers through Kiro's service (the stamp names no other harness's)."""
    from kiro_crew.llm_helpers import provider_backend

    backend = provider_backend(provider) or provider_backend(getattr(provider, "client", None))
    kiro = backend in ACP_BACKENDS_LEARNED_THROTTLE_CAP
    return ThrottleKey(account_of(provider) if kiro else "", backend)


class LearnedCap:
    """The learned count. Pure: every call carries its own ``now``."""

    def __init__(self) -> None:
        self.cap: int | None = None
        #: The cap the last agent-side throttle set; ``+1`` climbs back to it only.
        self.level: int | None = None
        self._probe_at = _NEVER
        self._account = ""
        self._cut_at = _NEVER
        self._changed_at = _NEVER
        self._throttle_at = _NEVER
        #: When agent work last waited on the cap.
        self._pressed_at = _NEVER
        #: Whether agent work waited on the cap since its last change.
        self._pressed_since_change = False
        #: Agent turns ended since the cap last changed.
        self._ended = 0
        self._history: list[dict[str, Any]] = []

    def note_throttle(self, *, others: int, own: bool, account: str, now: float) -> None:
        """A per-account throttle. *others*: agent turns in flight besides the throttled
        one; *own*: whether the throttled turn is itself an agent turn in flight."""
        if account and self._account and account != self._account:
            self._set(None, now, "the account changed")
        if account:
            self._account = account
        self._throttle_at = now
        self._ended = 0
        running = others + (1 if own else 0)
        base = self.cap if self.cap is not None else running
        if base <= 0:
            return  # no agent turn ran: nothing of ours to cut
        if self.cap is not None and (
            now - self._cut_at < DEFAULT_DECREASE_COOLDOWN_SECS or running > self.cap
        ):
            self.level = self.cap  # the last cut is still taking effect
            return
        target = max(FLOOR, math.ceil(base * DEFAULT_DECREASE_FACTOR))
        if self.cap is not None and target >= self.cap:
            self.level = self.cap
            return
        self._cut_at = now
        self._set(target, now, f"rate throttle with {running} agent turns in flight")
        self.level = target

    def note_person_throttle(self, *, agents: int, account: str, now: float) -> None:
        """A person's turn was throttled while *agents* agent turns run: one below them
        at once, cooldown or not, so the next agent turn to end frees the person's room."""
        if account and self._account and account != self._account:
            self._set(None, now, "the account changed")
        if account:
            self._account = account
        self._throttle_at = now
        self._ended = 0
        if agents <= 0:
            return  # no agent turn of ours is in the person's way
        if self.level is None:
            self.level = agents
        target = max(FLOOR, min(agents, self.cap if self.cap is not None else agents) - 1)
        if self.cap is not None and target >= self.cap:
            return
        self._set(target, now, f"a person's turn was throttled behind {agents} agent turns")

    def note_pressed(self, now: float, *, admitted: bool = False) -> None:
        """Agent work is waiting on the cap now. An *admitted* turn back from its retry
        sleep may earn a ``+1`` but never holds off the lift: a fan-out admitted all
        at once has nothing but such turns, and new work waiting still holds it."""
        if not admitted:
            self._pressed_at = now
        self._pressed_since_change = True

    def note_ended(self, now: float) -> None:
        """An agent turn ended; may earn a ``+1``."""
        if self.cap is None:
            return
        self._ended += 1
        self.maybe_increase(now)

    def maybe_increase(self, now: float) -> None:
        cap = self.cap
        if cap is None or not self._pressed_since_change:
            return
        if now - max(self._throttle_at, self._changed_at) < DEFAULT_INCREASE_CLEAN_SECS:
            return
        level = self.level if self.level is not None else cap
        if cap < level:
            if self._ended < max(1, min(DEFAULT_INCREASE_SUCCESSES, cap)):
                return
            self._set(cap + 1, now, "a clean window and a full wave ended")
            return
        quiet = max(self._throttle_at, self._probe_at, self._changed_at)
        if now - quiet < PROBE_SECS:
            return
        self._probe_at = now
        self.level = cap + PROBE_STEP
        self._set(
            self.level, now, f"no throttle for {PROBE_SECS:.0f}s at the level: probe +{PROBE_STEP}"
        )

    def maybe_lift(self, now: float) -> bool:
        """Drop the cap after a quiet, idle stretch. Whether it is gone now."""
        if self.cap is None:
            return True
        quiet_since = max(self._throttle_at, self._pressed_at)
        if now - quiet_since >= DEFAULT_IDLE_RECOVERY_SECS:
            self._set(None, now, f"no throttle and no wait for {DEFAULT_IDLE_RECOVERY_SECS:.0f}s")
            return True
        return False

    def state(self, now: float) -> dict[str, Any]:
        """Counts only: never an account."""
        return {
            "cap": self.cap,
            "level": self.level,
            "last_throttle_age_secs": (
                None if self._throttle_at == _NEVER else round(now - self._throttle_at, 1)
            ),
            "changes": [
                {**change, "age_secs": round(now - change["t"], 1)} for change in self._history
            ],
        }

    def _set(self, cap: int | None, now: float, why: str) -> None:
        old, self.cap = self.cap, cap
        self._changed_at = now
        self._ended = 0
        self._pressed_since_change = False
        if cap is None:
            self._cut_at = _NEVER
            self.level = None
        self._history.append({"t": now, "cap": cap, "why": why})
        del self._history[:-_HISTORY]
        logger.info(
            "learned throttle cap: %s -> %s agent turns (%s)",
            "none" if old is None else old,
            "none" if cap is None else cap,
            why,
        )


class StartWidth:
    """How many agent turns a parked turn coming back may join while no cap is learned.

    Twice the highest count of agent turns in flight in a clean window
    (``DEFAULT_INCREASE_CLEAN_SECS``, no throttle in it), over the last
    :data:`_WIDTH_WINDOWS` such windows. A window with no agent turn adds nothing,
    so an idle gateway keeps the last width it learned. ``None`` while no window
    ever had one: no hold. Turns held at the width fill it, and a clean window
    full of them doubles it, up to :data:`START_WIDTH_CEILING`. A throttled window
    is dropped; the learned cap rules from the first throttle on. Pure: every call
    carries its own ``now``.
    """

    def __init__(self) -> None:
        self._start = _NEVER
        self._peak = 0
        self._throttled = False
        self._peaks: deque[int] = deque(maxlen=_WIDTH_WINDOWS)

    def _roll(self, now: float) -> None:
        if now - self._start >= DEFAULT_INCREASE_CLEAN_SECS:
            if self._peak and not self._throttled:
                self._peaks.append(self._peak)
            self._start, self._peak, self._throttled = now, 0, False

    def note(self, in_flight: int, now: float) -> None:
        self._roll(now)
        self._peak = max(self._peak, in_flight)

    def note_throttle(self, now: float) -> None:
        self._roll(now)
        self._throttled = True

    def width(self, in_flight: int, now: float) -> int | None:
        self.note(in_flight, now)
        return min(START_WIDTH_CEILING, 2 * max(self._peaks)) if self._peaks else None
