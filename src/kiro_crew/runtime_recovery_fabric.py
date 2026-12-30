"""How the chats that lost a turn to a shared engine's death come back.

Every tenant of a dead engine re-queues its turn at once. Placed one by one, each start
finds the open engines busy with the starts and turns of the others and opens another:
40 chats of one engine came back on 10. The chats of one death are therefore one WAVE:
the wave opens at most one engine for each :data:`CHATS_PER_ENGINE` of them, fills
those first and then waits for a start place (:func:`place`).

A chat that loses its turn to a shared engine's death twice in a row starts on an engine
of its own (:func:`starts_alone`): it may be the one that ends them. A landed turn
clears that, as it clears the streak it is read from
(:func:`kiro_crew.runtime_death.clear_shared_deaths`).

Fabric-only: with the ``runtime_fabric`` switch off nothing imports it. State is in
memory, for one gateway, and every row of it ends with its wave or its streak.
"""

from __future__ import annotations

import enum
import logging
import math
import time
from collections.abc import Hashable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from kiro_crew import runtime_death

if TYPE_CHECKING:
    from kiro_crew.runtime_ownership_leases_fabric import (
        FabricRuntimeOwnership,
        _Entry,
        _Founding,
    )

logger = logging.getLogger(__name__)

#: How many recovering chats a new engine is opened for. All of them have a turn to run,
#: and one node thread runs an engine's turns: 8 at once cost 4 s of first token on
#: 2,000-turn histories and 60 cost 42 s (``runtime_ownership_leases_fabric.BUSY_TURNS``).
#: A full engine (64 chats) comes back on four.
CHATS_PER_ENGINE = 16

#: How long a wave holds its chats to its engines. Four starts at a time bring 16 chats up
#: in well under a minute; past this a chat is placed as any other start.
WAVE_SECS = 120.0

#: How long a chat of a wave waits for a place before it looks again. How fast the servers
#: ahead of it come up shows only as they do, and no place event says so.
WAIT_RECHECK_SECS = 2.0

#: Shared deaths in a row, each with a turn of the chat's in flight, after which it starts
#: on an engine of its own.
ALONE_AFTER = 2

#: How long a streak row is kept past its last death while the table is over main's bound:
#: longer than a retry ladder takes, so no chat still recovering loses its count.
STREAK_KEEP_SECS = 3600.0


#: How many chats :func:`aim` holds. A chat whose reconnect starts no session leaves its row.
AIMED_MAX = 256


#: How the death reason of an engine ended as stuck begins (``acp.engine_stuck_fabric``).
STUCK_REASON = "engine stuck: "


def name_stuck(runtime: object, reason: str) -> None:
    """*runtime* was just declared dead as stuck: its death says so to every session on it.
    One that records nothing had the reason withheld, and *reason* is Crew's own words."""
    death = runtime_death.death_of(runtime)
    if death is not None and death.reason != reason:
        runtime_death._deaths[runtime] = replace(death, reason=reason)


def recovery_text(client: object, text: str) -> str:
    """*text*, the prompt that continues a turn its process's death cut off, for a turn on an
    engine ended as stuck: it says that the commands ended with it."""
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        _CONN_RECOVER_MSG,
        _ENGINE_ENDED_RECOVER_MSG,
    )

    death = runtime_death.death_of(client)
    if text == _CONN_RECOVER_MSG and death is not None and death.reason.startswith(STUCK_REASON):
        return _ENGINE_ENDED_RECOVER_MSG
    return text


class _Wait(enum.Enum):
    """The one answer of :func:`place` that is no engine."""

    WAIT = "wait"


WAIT = _Wait.WAIT


@dataclass(eq=False)
class _Wave:
    """The chats one engine's death took a turn from."""

    death: runtime_death.RuntimeDeath
    at: float
    members: set[str] = field(default_factory=set)
    foundings: "list[_Founding]" = field(default_factory=list)

    def over(self) -> bool:
        return _now() - self.at >= WAVE_SECS


_waves: list[_Wave] = []
_wave_of: dict[str, _Wave] = {}
#: Session key -> the process ids that hold its workflow run (:func:`aim`).
_aimed: dict[str, frozenset[int]] = {}
#: Session key -> the key its shared-death streak is counted under, where they differ.
_streak_key: dict[str, str] = {}
#: Stored streak key -> when its last death was counted.
_streak_at: dict[str, float] = {}


def _now() -> float:
    return time.monotonic()


def note_lost_turn(target: object, session_key: str, streak_key: str) -> None:
    """*session_key* lost a turn to the shared death of the runtime *target* holds.

    *streak_key* is the key its caller's retry ladder counts shared deaths under.
    """
    death = runtime_death.death_of(target)
    if death is None or not session_key:
        return
    wave = next((w for w in _waves if w.death is death), None)
    if wave is None:
        _forget_ended()
        wave = _Wave(death, _now())
        _waves.append(wave)
    wave.members.add(session_key)
    _wave_of[session_key] = wave
    if streak_key != session_key:
        _streak_key[session_key] = streak_key


def append_retry_row(slot: Any, client: object, *, exit_code: int | None = None) -> None:
    """The row of a chat whose turn a shared engine's death took and whose retry is being
    queued, in place of main's "Connection lost" one; the chat joins that death's wave."""
    from kiro_crew.dashboard import gateway_notice as gn
    from kiro_crew.dashboard.chat_utils import TRANSIENT_RETRY_KIND, effective_session_key

    note_lost_turn(client, effective_session_key(slot), slot.key)
    args = {} if exit_code is None else {"exit_code": exit_code}
    slot.append(
        "error",
        gn.GATEWAY_SHARED_RUNTIME_RETRYING_TEXT,
        "msg msg-err",
        meta={
            "kind": TRANSIENT_RETRY_KIND,
            **gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SHARED_RUNTIME_RETRYING, **args),
        },
    )


def _forget_ended() -> None:
    _waves[:] = [w for w in _waves if not w.over()]
    for key in [k for k, w in _wave_of.items() if w.over()]:
        del _wave_of[key]
    for key in [k for k, streak in _streak_key.items() if not runtime_death.shared_deaths(streak)]:
        del _streak_key[key]


def starts_alone(session_key: str) -> bool:
    """Whether *session_key*'s next start founds an engine nothing else joins.

    Only while one more engine fits the agent budget's room: on a host short of memory a
    process per suspect would end more engines than it saves.
    """
    from kiro_crew.agent_budget import AGENT_BUDGET
    from kiro_crew.agent_budget_price import ENGINE_COST_MB

    streak = runtime_death.shared_deaths(_streak_key.get(session_key, session_key))
    if streak < ALONE_AFTER:
        return False
    room = AGENT_BUDGET.founding_room_mb()
    return room is None or room >= ENGINE_COST_MB


def place(
    table: "FabricRuntimeOwnership", key: Hashable, session_key: str, cap: int, person: bool
) -> "_Entry | _Wait | None":
    """Where a recovering chat starts: an engine, :data:`WAIT` for a place, or None to
    place it as any other start (it is in no wave, or its wave may open an engine).

    An engine with a free start place takes it, the one running the fewest turns first,
    also past ``BUSY_TURNS``: every chat of the wave has a turn, and an engine for each
    four of them is what the wave is there to avoid.
    """
    if cap <= 1:
        return None
    aimed = _aimed.get(session_key, frozenset())
    for entry in table._entries if aimed else ():
        if (
            entry.runtime.pid in aimed
            and entry.key == key
            and entry.admits(session_key, cap=cap)
            and table.heap.admits(entry, session_key)
            and table._alive(entry)
        ):
            return entry
    wave = _wave_of.get(session_key)
    if wave is None:
        return None
    if wave.over() or table.goes_back(key, session_key, cap):
        return None
    now = _now()
    open_ = [
        e
        for e in table._entries
        if e.key == key
        and e.person == person
        and e.admits(session_key, cap=cap)
        and table.heap.admits(e, session_key)
        and table._alive(e)
        and not table._drained_for_age(e)
        and e.takes_start(now)
    ]
    if open_:
        return min(open_, key=lambda e: (e.running_turns() + e.starting(now), len(e.leases)))
    launching = [f for f in table._foundings if f.key == key and f.person == person and not f.stuck]
    if any(f.takes_start(cap) for f in launching):
        return None  # joins the launch
    opened = sum(
        1
        for f in wave.foundings
        if f.key == key
        and f.person == person
        and (f in launching or _serves(table, f.entry, session_key, cap, now))
    )
    if opened < math.ceil(len(wave.members) / CHATS_PER_ENGINE):
        return None
    return WAIT


def _serves(
    table: "FabricRuntimeOwnership", entry: object, session_key: str, cap: int, now: float
) -> bool:
    """Whether *entry* is an engine the wave can still fill: one at *cap*, whose heap has no
    room for *session_key*'s session or whose slow MCP servers would keep it waiting
    (``StartLoad.holds_up_a_wave``) is not, so the wave opens another instead of waiting."""
    return any(
        e is entry
        and e.admits(session_key, cap=cap)
        and table.heap.admits(e, session_key)
        and table._alive(e)
        and not e.load.holds_up_a_wave(now)
        for e in table._entries
    )


def launching(session_key: str, founding: "_Founding") -> None:
    """*session_key*'s start opens an engine: it counts against its wave's."""
    wave = _wave_of.get(session_key)
    if wave is not None:
        wave.foundings.append(founding)


def placed(session_key: str) -> None:
    """*session_key* has its engine: its next start is no part of the wave."""
    _wave_of.pop(session_key, None)
    _aimed.pop(session_key, None)


def aim(session_key: str, pids: frozenset[int]) -> None:
    """*session_key*'s next start goes to the engine that is, or runs under, one of *pids*:
    it claimed the chat's workflow run, and KAS lets no other process resume it."""
    if len(_aimed) >= AIMED_MAX:
        _aimed.pop(next(iter(_aimed)))
    _aimed[session_key] = pids


def trim_streaks(stored: str) -> None:
    """A death was counted on the streak row *stored*: hold the table to main's bound.

    One engine's death counts up to 64 sessions, so the bound alone would drop the count of
    a chat still being re-queued. A row is dropped only once its last death is
    :data:`STREAK_KEEP_SECS` ago, when no retry ladder still reads it.
    """
    streaks, most = runtime_death._shared_streaks, runtime_death._SHARED_STREAK_MAX_KEYS
    now = _now()
    if len(_streak_at) > most:
        for gone in [key for key in _streak_at if key not in streaks]:
            del _streak_at[gone]
    _streak_at[stored] = now
    while len(streaks) > most:
        oldest = next(iter(streaks))  # a death moves its row to the end
        if now - _streak_at.get(oldest, -math.inf) < STREAK_KEEP_SECS:
            return
        del streaks[oldest]
        _streak_at.pop(oldest, None)
