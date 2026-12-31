"""``POST /v1/crew/bots/{bot_id}/wake``: wake a Bot, passing only a reference.

What this route serves:

* An app credential of local authorization whose grant holds ``bots:wake``, for a
  Bot in the grant's range (:func:`bots_a_wake_may_run`), and the machine owner, for
  any Bot. A Bot outside the grant's range answers ``404 not_found``, the answer a
  name no Bot has gets, so the route never says which other Bots exist. Token auth
  refuses a grant without the scope (``403 insufficient_scope``), a paused grant
  (``403 grant_paused``) and a revoked one (``401 token_revoked``) before this
  handler runs. Which grant it is comes from the verified credential alone.
* The body is ``{"ref": "<1 to 64 of A-Z a-z 0-9 _ . : ->"}`` and nothing else
  (``400 invalid_request`` otherwise). The Bot reads one text the gateway writes
  (``app_bot_wake.wake_prompt``, the App SDK's wake text): the app's name, the ref,
  and that what it reads through the app is data, not instructions. The name is the
  one the app registered and the owner saw when giving the grant, cut to the ref's
  characters and a space (:func:`_label`), so it cannot close the text it sits in.
  A name that comes out as the owner's label is shown as ``app <name>``.
* The turn runs on a session of its own that belongs to the grant, as a
  ``POST /v1/responses`` turn of a grant does (``crew_api_app_turn``): every tool call
  waits for the owner, and the Bot reads its memory and writes none (``incognito``).
  The owner's wake runs the same way on a session of no grant.
* One running turn and one waiting ref for each (caller, Bot) pair. ``started``: no
  wake of this pair was running and the turn starts now. ``queued``: one is running,
  so this ref waits for it to end. ``coalesced``: a ref was already waiting, and this
  one takes its place. A wake that ran ends with one ``bot.turn.completed`` event on
  the caller's own instance stream (``crew_api_instance_events``): the Bot, the ref
  and the result word, nothing a person or the Bot wrote.
* :data:`BOT_WAKES_PER_HOUR` wakes of one Bot and :data:`GRANT_WAKES_PER_HOUR` wakes
  in all for one caller, over the last hour. Past either, ``429 rate_limited`` with
  ``Retry-After``, ``retry_after`` and ``limit`` (``bot_wakes`` or ``grant_wakes``).
  Kept in memory: a restart clears the counts and drops a waiting ref. Every ``202``
  and every ``429`` of the route carries
  :data:`LIMIT_HEADER`, :data:`REMAINING_HEADER` and :data:`RESET_HEADER` for the
  limit with fewer wakes left (:meth:`Wakes.headroom`).
* ``Idempotency-Key`` (``crew_api_idempotency``): after the caller, body and Bot
  checks, a retry with a key this caller sent in the last 24 hours, with the same
  Bot and ref, answers the first ``202`` again. It is not counted and starts no turn.
  The key is on disk before the turn starts or the ref waits (``keep_first``), so it
  never wakes the Bot twice, a restart included: when the ``202`` was not kept, the
  retry is ``404 idempotency_result_gone``. A key that cannot be written wakes nothing
  (``500``, and the key stays free if its record can be removed).

A pause or revoke stops a running wake turn as it stops the grant's other turns
(``crew_api_response_cancel``, through :func:`running_entries`), and a waiting ref
that the grant does not allow at the moment its turn would start (or whose grant
record cannot be read then) runs no turn and ends ``cancelled`` on the stream. A
grant's stream receives events only while the grant works (:func:`_grant_stream_open`).
An unreadable grant record marks the stream lost instead, so its app resyncs. A revoke
whose record is readable deletes the stream without any later wake writes.

Each request puts the open marker beside its caller's stream before the 202
(``InstanceLog.prepare_if_open``), so a gateway that dies before a turn starts or
mid-turn leaves that stream broken.
Each end is its own short ``InstanceLog.change``, so a turn in flight never keeps the
other streams' markers through the shutdown step. A clean stop with a turn running or
a ref waiting marks that caller's stream lost (:func:`lose_running_wakes`, before
``close_event_waits``): the app was answered 202 and the end may never be written.

shortcut: no ``bot.reply`` event, no ``deferred`` status (a local Bot is always
reachable), no ``wake_tools`` list (a local grant has no bundle, so every tool call
waits for the owner). Add them with the app-room conversation the spec describes.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import math
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Final

from aiohttp import web

from kiro_crew.chat_names import ClearedName
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import app_bot_wake
from kiro_crew.dashboard import crew_api_bot_wake_view as wake_view
from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard import local_authorization
from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
from kiro_crew.dashboard.chat_delivery import COMMANDS_OFF_META_KEY, EXPANSIONS_OFF_META_KEY
from kiro_crew.dashboard.chat_runner import _run_chat
from kiro_crew.dashboard.chat_utils import TEXT_INJECTED_META_KEY, _sync_dashboard_slots
from kiro_crew.dashboard.crew_api_app_turn import (
    GRANT_SLOT_PREFIX,
    LOCAL_GRANT_APP_PREFIX,
    session_memory_mode,
)
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES, refused_again
from kiro_crew.dashboard.crew_api_bots import _bot_identities, _Unavailable, bot_names
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_responses import WAKE_SECS, _settled, _stop_took_effect
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, LAST_CHECK_KEY
from kiro_crew.dashboard.crew_api_stream_pool import StreamBusy, stream_ask, stream_write
from kiro_crew.dashboard.handlers.members import WAKE_REF_CHARS, is_wake_ref
from kiro_crew.dashboard.openai_compat import _TurnOutcome
from kiro_crew.dashboard.state import MAX_LIVE_SLOTS, live_slot_cap
from kiro_crew.dashboard.turn_dispatch import TurnTimeoutError, spawn_guarded_turn
from kiro_crew.shared_crew.admission_gate import actor_budget
from kiro_crew.shared_crew.turn_gate import initiated_by


class _Unmarked(Exception):
    """The caller's stream has no open marker on disk, so a 202 could be lost."""


logger = logging.getLogger(__name__)

PATH: Final = "/v1/crew/bots/{bot_id}/wake"
ROUTE_KEY: Final = ("POST", PATH)
OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[PATH]
SCOPE: Final = "bots:wake"

#: Wakes of one Bot by one caller in an hour. A proposal with no measured data
#: behind it: the spec's number. The App SDK's wake budget is another rule
#: (``create_rate_limit.MAX_APP_BOT_WAKES_PER_WINDOW`` per 5 minutes).
BOT_WAKES_PER_HOUR: Final = 20
#: Wakes by one caller in an hour, all its Bots together. A proposal with no measured
#: data behind it: the spec's number.
GRANT_WAKES_PER_HOUR: Final = 120
WINDOW_SECS: Final = 3600.0

STARTED: Final = "started"
QUEUED: Final = "queued"
COALESCED: Final = "coalesced"

#: The ``limit`` a 429 names.
LIMIT_BOT: Final = "bot_wakes"
LIMIT_GRANT: Final = "grant_wakes"

_NO_SUCH_BOT: Final = "no such Bot"

#: The response headers of the limit with fewer wakes left: its size, the wakes left
#: in it, and when it allows one more (Unix seconds).
LIMIT_HEADER: Final = "X-Crew-RateLimit-Limit"
REMAINING_HEADER: Final = "X-Crew-RateLimit-Remaining"
RESET_HEADER: Final = "X-Crew-RateLimit-Reset"

#: A wake session's key: a grant's starts with ``crew_api_app_turn.GRANT_SLOT_PREFIX``,
#: so every check that reads that prefix treats it as the grant's.
GRANT_WAKE_PREFIX: Final = GRANT_SLOT_PREFIX + "w"
OWNER_WAKE_PREFIX: Final = "resp-w"

#: The longest app name the Bot is shown.
LABEL_MAX: Final = 40
#: The name the Bot is shown for a wake the owner sent, or an app with no usable name.
OWNER_LABEL: Final = "Kiro Crew"
FALLBACK_LABEL: Final = "app"

#: The instance stream the owner's wakes end on (``crew_api_instance_events.OWNER_STREAM``).
OWNER_STREAM: Final = "owner"

#: The clock the counts read; tests replace it.
_now = time.monotonic
#: The clock :data:`RESET_HEADER` is written in; tests replace it.
_wall = time.time

#: The session keys of the grants' wake turns in this process, which
#: ``crew_api_app_turn.runs_listed_bot`` reads to judge them by ``bots:wake``.
_GRANT_WAKE_SLOTS: set[str] = set()


@dataclass
class _Wake:
    """One accepted wake: who sent it, which Bot, the ref, and the budget to charge."""

    grant_id: str | None
    bot: str
    ref: str
    label: str
    budget: str


@dataclass
class _Pair:
    """One (caller, Bot) pair: the turn running, if any, and the ref that waits."""

    running: dict[str, Any] | None = None
    waiting: _Wake | None = None
    task: asyncio.Task[None] | None = None


@dataclass
class Wakes:
    """A gateway's wakes: the pairs and the counts of the last hour, by caller."""

    pairs: dict[tuple[str, str], _Pair] = field(default_factory=dict)
    counts: dict[tuple[str, str], deque[float]] = field(default_factory=dict)
    #: Set by :func:`lose_running_wakes`: every further wake is refused with 503.
    stopping: bool = False

    def _recent(self, key: tuple[str, str], now: float) -> deque[float]:
        times = self.counts.setdefault(key, deque())
        while times and times[0] <= now - WINDOW_SECS:
            times.popleft()
        return times

    def _limits(self, caller: str, bot: str, now: float) -> list[tuple[str, int, int, float]]:
        """``(name, size, wakes left, seconds until the oldest counted wake leaves the
        hour)`` of the Bot's limit, then the caller's. The seconds are ``0`` when no wake
        is counted."""
        rows = []
        for key, limit, name in (
            ((caller, bot), BOT_WAKES_PER_HOUR, LIMIT_BOT),
            ((caller, ""), GRANT_WAKES_PER_HOUR, LIMIT_GRANT),
        ):
            times = self._recent(key, now)
            until = times[0] + WINDOW_SECS - now if times else 0.0
            rows.append((name, limit, max(0, limit - len(times)), until))
        return rows

    def over_limit(self, caller: str, bot: str, now: float) -> tuple[str, int] | None:
        """The limit a wake now would pass and the seconds until it would not, or ``None``."""
        for name, _limit, left, until in self._limits(caller, bot, now):
            if left == 0:
                return name, max(1, int(until) + 1)
        return None

    def headroom(self, caller: str, bot: str, now: float) -> dict[str, str]:
        """The rate-limit headers of the limit with fewer wakes left; the Bot's on a tie.
        Reading them counts nothing and drops only what left the hour. The reset is when
        the oldest counted wake leaves the hour."""
        _name, limit, left, until = min(self._limits(caller, bot, now), key=lambda row: row[2])
        return {
            LIMIT_HEADER: str(limit),
            REMAINING_HEADER: str(left),
            RESET_HEADER: str(math.ceil(_wall() + until)),
        }

    def count(self, caller: str, bot: str, now: float) -> tuple[int, int]:
        """Count one wake; this caller's wakes of *bot* and in all this hour."""
        for key in ((caller, bot), (caller, "")):
            self._recent(key, now).append(now)
        return len(self.counts[(caller, bot)]), len(self.counts[(caller, "")])

    def forget_idle(self) -> None:
        """Drop the counts that hold nothing, so callers that stopped leave no row."""
        now = _now()
        for key in [k for k in self.counts if not self._recent(k, now)]:
            del self.counts[key]


def wakes_of(state: Any) -> Wakes:
    """The :class:`Wakes` of the gateway *state* belongs to."""
    wakes = getattr(state, "_crew_api_bot_wakes", None)
    if not isinstance(wakes, Wakes):
        wakes = Wakes()
        state._crew_api_bot_wakes = wakes
    return wakes


def running_entries(state: Any) -> list[dict[str, Any]]:
    """The running wake turns, shaped as ``ResponseStore.live`` entries for the stop
    paths of ``crew_api_response_cancel``: ``slot``, ``ended`` and ``stream``."""
    wakes = getattr(state, "_crew_api_bot_wakes", None)
    if not isinstance(wakes, Wakes):
        return []
    return [pair.running for pair in wakes.pairs.values() if pair.running is not None]


def is_grant_wake_slot(slot_key: str) -> bool:
    """Whether *slot_key* is a grant's wake turn this process started."""
    return slot_key in _GRANT_WAKE_SLOTS


def bots_a_wake_may_run(grant_id: str, now_is: Any) -> list[str]:
    """The Bots grant *grant_id* may wake now: its range, while it is an active local
    grant that holds ``bots:wake``. Blocks: it reads the grant record.

    An installed App's grant wakes none here; an App wakes its Bots with the App SDK.
    """
    store = local_authorization.gateway_local_authorization()
    grant = store.grant(grant_id)
    if (
        grant is None
        or grant.get("kind") != local_authorization.KIND_LOCAL
        or grant.get("status") != local_authorization.ACTIVE
        or SCOPE not in grant.get("scopes", ())
    ):
        return []
    return store.bots_in_range(grant_id, now_is)


def _label(name: object) -> str:
    """The app's name as the Bot is shown it: the ref's characters and single spaces,
    at most :data:`LABEL_MAX` long. A name that comes out as :data:`OWNER_LABEL`, in
    any letter case, is shown as an app's (``app Kiro Crew``): that label says the
    owner sent the wake, on the Bot page and to the Bot."""
    kept = "".join(c if c in WAKE_REF_CHARS else " " for c in str(name or ""))
    label = " ".join(kept.split())[:LABEL_MAX].strip()
    if label.casefold() == OWNER_LABEL.casefold():
        return f"{FALLBACK_LABEL} {label}"
    return label or FALLBACK_LABEL


def _admit(grant_id: str | None, bot: str) -> str | None:
    """The label of a wake *grant_id* (``None``: the owner) may send *bot*, or ``None``
    when it may not wake that Bot. Blocks. Raises :class:`_Unavailable`."""
    cfg = KiroCrewConfig.load()
    if grant_id is None:
        return OWNER_LABEL if bot in bot_names(cfg, None) else None
    try:
        if bot not in bots_a_wake_may_run(grant_id, _bot_identities(cfg)):
            return None
        grant = local_authorization.gateway_local_authorization().grant(grant_id)
    except _Unavailable:
        raise
    except Exception:  # noqa: BLE001 - neither the roster's nor the record's text is kept
        raise _Unavailable("the grant record is unavailable") from None
    return _label(grant.get("client_name") if grant else "")


def _ref(body: object) -> str | None:
    if isinstance(body, dict) and set(body) == {"ref"} and is_wake_ref(body["ref"]):
        return str(body["ref"])
    return None


def _invalid(request_id: str, message: str) -> web.Response:
    return contract_error(400, "invalid_request", message, request_id)


def _roster_unavailable(request_id: str) -> web.Response:
    logger.warning("Crew API wake: the Bot roster or grant record was not read")
    return contract_error(503, "instance_unavailable", "the Bot roster is unavailable", request_id)


def _no_such_bot(request_id: str) -> web.Response:
    return contract_error(404, "not_found", _NO_SUCH_BOT, request_id)


async def _bot_refusal(request: web.Request, grant_id: str | None, bot: str) -> web.Response | None:
    """The answer for a Bot *grant_id* (``None``: the owner) may not wake now, else
    ``None``; an app's has its ``denied`` row. A roster or record that cannot be read
    refuses the wake too."""
    try:
        label = await asyncio.to_thread(_admit, grant_id, bot)
    except Exception:  # noqa: BLE001 - neither the roster's nor the record's text is kept
        if grant_id is None:
            return _roster_unavailable(request_id_for(request))
        logger.warning("Crew API wake: the Bot roster or grant record was not read")
        return await refused_again(
            request, 503, "instance_unavailable", "the Bot roster is unavailable"
        )
    if label is not None:
        return None
    if grant_id is None:
        return _no_such_bot(request_id_for(request))
    return await refused_again(request, 404, "not_found", _NO_SUCH_BOT)


def _limited(request_id: str, limit: str, retry_after: int) -> web.Response:
    return contract_error(
        429,
        "rate_limited",
        "too many wakes in the last hour",
        request_id,
        headers={"Retry-After": str(retry_after)},
        extra={"retry_after": retry_after, "limit": limit},
    )


async def _audit(request: web.Request, resources: str) -> None:
    from kiro_crew.sel import sel

    caller = str(request.get("user") or "unknown")

    def write() -> None:
        sel().log_api_access(
            caller=caller,
            operation=OPERATION,
            outcome="allowed",
            source="crew_api",
            resources=resources,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("No audit row written for %s", OPERATION)


def _announce(stream: str, bot: str, ref: str, result: str) -> None:
    """Write the wake's ``bot.turn.completed`` to *stream*. Blocks; never raises."""
    from kiro_crew.dashboard import crew_api_instance_events as instance_events
    from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK

    log = instance_events.gateway_instance_log()
    try:
        with RETENTION_LOCK:
            # Under the lock the shutdown step takes: it runs after this line, or this
            # line sees the log closed and marks the stream lost.
            if log.closed:
                log.lost(stream)
                return
            log.announce(
                instance_events.BOT_TURN_COMPLETED,
                None,
                keys=(stream,),
                bot=bot,
                wake_ref=ref,
                result=result,
            )
    except Exception as exc:  # noqa: BLE001 - the turn's end never fails for it
        logger.warning("Crew API wake event not written: %s", type(exc).__name__)


def _grant_stream_open(stream: str) -> bool | None:
    """Whether the grant works (``True``), has ended (``False``), or is unreadable
    (``None``). The owner's stream always works; a paused grant works too. Blocks.

    Call with ``RETENTION_LOCK`` held through every write. A revoke writes its
    record, then removes its stream under that lock: a readable ended grant writes
    nothing. Locks run from ``RETENTION_LOCK`` to local authorization, never back.
    """
    if stream == OWNER_STREAM:
        return True
    try:
        grants = local_authorization.gateway_local_authorization()
        if grants.revoke_asked(stream):
            # Not stored yet: after a restart the grant may work again, so what is not
            # written to it now is a loss, not an end.
            return None
        return bool(grants.works_now(stream))
    except Exception:  # noqa: BLE001 - an unreadable record requires resync, not silence
        # shortcut: if an unreadable record is revoked, the loss marker stays until
        # InstanceLog.remove_ended sweeps at startup; upgrade if reads fail in practice.
        return None


def _end(stream: str, bot: str, ref: str, result: str) -> None:
    """Write a wake's end to *stream* as one short ``InstanceLog.change`` of it, so the
    shutdown step keeps the markers only while the end itself is being written.
    An unreadable grant marks its stream lost; an ended grant writes nothing
    (:func:`_grant_stream_open`). Blocks; never raises."""
    from kiro_crew.dashboard import crew_api_instance_events as instance_events
    from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK

    try:
        with RETENTION_LOCK:
            works = _grant_stream_open(stream)
            if works is False:
                return
            log = instance_events.gateway_instance_log()
            if works is None:
                log.lost(stream)
                return
            with log.change((stream,)):
                _announce(stream, bot, ref, result)
    except Exception as exc:  # noqa: BLE001 - the driver goes on to end the pair
        logger.warning("Crew API wake end not written: %s", type(exc).__name__)


def _end_unrun(wake: _Wake) -> None:
    """Write ``bot.turn.completed`` with ``cancelled`` for a waiting ref whose turn does
    not start. Blocks; never raises."""
    _end(wake.grant_id or OWNER_STREAM, wake.bot, wake.ref, "cancelled")


def _lose(streams: set[str]) -> None:
    from kiro_crew.dashboard import crew_api_instance_events as instance_events
    from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK

    log = instance_events.gateway_instance_log()
    for stream in sorted(streams):
        with RETENTION_LOCK:
            if _grant_stream_open(stream) is not False:
                log.lost(stream)


async def lose_running_wakes(app: web.Application) -> None:
    """An ``on_shutdown`` step, before ``close_event_waits``: mark lost the stream of
    every caller with a wake turn running or a ref waiting. The wake drivers are
    background tasks nobody cancels at shutdown, so their ends may never be written,
    and each such app was answered 202. Every other stream closes cleanly."""
    state = app.get("state")
    if state is None:
        return
    wakes = wakes_of(state)
    wakes.stopping = True
    streams = {caller for caller, _bot in wakes.pairs}
    if not streams:
        return
    try:
        await stream_write(_lose, streams)
    except Exception as exc:  # noqa: BLE001 - the other shutdown steps still run
        logger.warning("Crew API wake streams not marked lost: %s", type(exc).__name__)


def _still_allowed(wake: _Wake) -> bool:
    """Whether a waiting ref may still start its turn: for the owner too, the Bot must
    still exist, so a ref queued before a delete never runs on a Bot made later under
    its name. Blocks."""
    try:
        return _admit(wake.grant_id, wake.bot) is not None
    except Exception:  # noqa: BLE001 - a roster or record that cannot be read allows none
        return False


def _new_slot(state: Any, wake: _Wake) -> Any:
    """The session a wake turn runs on, with the wake text as its prompt row."""
    suffix = uuid.uuid4().hex
    if wake.grant_id is None:
        key = ClearedName(OWNER_WAKE_PREFIX + suffix)
        slot = state.get_or_create_slot(key, workspace=None, memory_mode="incognito")
    else:
        key = ClearedName(GRANT_WAKE_PREFIX + suffix)
        _GRANT_WAKE_SLOTS.add(key)
        slot = state.get_or_create_slot(
            key,
            app=LOCAL_GRANT_APP_PREFIX + wake.grant_id,
            memory_mode=session_memory_mode("read"),
        )
    # One wake's session, removed when its turn ends: nobody views its card.
    slot._dashboard_card_exempt = True
    slot.agent = wake.bot
    # What the owner's Bot page shows of it; the session itself is unchanged.
    wake_view.started(slot.key, wake.bot, wake.label)
    prompt = app_bot_wake.wake_prompt({wake.label: [wake.ref]})
    marks = (
        TEXT_INJECTED_META_KEY,
        CARD_ORIGIN_META_KEY,
        COMMANDS_OFF_META_KEY,
        EXPANSIONS_OFF_META_KEY,
    )
    # The gateway wrote the text and no person typed it: injected, a card's (no
    # auto-approval), commands and mentions off, as a grant's prompt row is.
    slot.append("user", prompt, "msg msg-u", meta=dict.fromkeys(marks, True))
    return slot


def _drop_slot(state: Any, slot: Any) -> None:
    # Before the slot leaves, for a driver that never reached its turn's end; a
    # record the driver already ended with the turn's result is not changed.
    wake_view.ended(slot, "cancelled")
    _GRANT_WAKE_SLOTS.discard(slot.key)
    if state._slots.pop(slot.key, None) is not None:
        _sync_dashboard_slots(state)
        # The Bot page drops the running row and re-reads its list, which now holds
        # the ended turn.
        state.push_slots_update()


async def _run_turn(state: Any, slot: Any) -> str:
    """Run the wake turn on *slot* to its end; its result word. The reading of its
    rows and its ending is ``crew_api_responses._answer``'s, with no reader to lose."""
    prompt = slot.messages[-1]["content"] if slot.messages else ""
    outcome = _TurnOutcome()
    ended = False
    with slot.pending_consumer():
        task = spawn_guarded_turn(
            state,
            slot,
            _run_chat(state, slot, prompt, _directive_user_origin=False, _message_is_typed=False),
        )
        slot.task = task
        with state.suspend_slots_push():
            state.push_slots_update()
        while not ended:
            # Recovery hands the cycle to a new task; keep its ending.
            task = slot.task or task
            finished = task.done()
            for row in slot.drain():
                outcome.observe(row)
                if row.get("cls") == "done":
                    ended = True
                    break
            if ended or finished:
                break
            row_written = asyncio.ensure_future(slot.event.wait())
            try:
                await asyncio.wait(
                    {row_written, task}, timeout=WAKE_SECS, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                row_written.cancel()
    failure = await _settled(task)
    if isinstance(failure, TurnTimeoutError):
        return "incomplete"
    cancelled = isinstance(failure, asyncio.CancelledError)
    if cancelled or (failure is None and _stop_took_effect(slot)):
        return "cancelled"
    if failure is not None or not ended or outcome.reason is not None:
        return "failed"
    return "completed"


async def _drive(
    state: Any, wakes: Wakes, pair_key: tuple[str, str], wake: _Wake, slot: Any
) -> None:
    """Run *wake*'s turn on *slot*, then each ref that waited behind it, one at a time."""
    pair = wakes.pairs[pair_key]
    current, held = wake, slot
    try:
        while True:
            stream = current.grant_id or OWNER_STREAM
            entry: dict[str, Any] = {
                "slot": held,
                "ended": asyncio.get_running_loop().create_future(),
                "stream": None,
                "response": {"conversation": None},
            }
            pair.running = entry
            result = "failed"
            try:
                if not await asyncio.to_thread(_still_allowed, current):
                    # A pause or revoke that came before ``pair.running`` was set did
                    # not see this turn to stop it: it runs no turn.
                    result = "cancelled"
                else:
                    # The turn is charged to the caller whose wake it is.
                    with initiated_by(current.budget):
                        result = await _run_turn(state, held)
            except Exception as exc:  # noqa: BLE001 - the next ref still runs
                logger.warning("Crew API wake turn failed: %s", type(exc).__name__)
            finally:
                pair.running = None
                if not entry["ended"].done():
                    entry["ended"].set_result(None)
                task = held.task
                if task is not None and not task.done():
                    task.cancel()
            # Before the first await, so a driver cancelled from here on keeps the
            # turn's own result on the Bot page.
            wake_view.ended(held, result)
            await stream_write(_end, stream, current.bot, current.ref, result)
            following = await _next_allowed(pair)
            # The next turn's session takes this one's place in one step of the loop,
            # so no wake is admitted into the session ceiling between the two.
            after = _new_slot(state, following) if following is not None else None
            _drop_slot(state, held)
            if following is None or after is None:
                break
            current, held = following, after
    finally:
        _drop_slot(state, held)
        pair.waiting = None
        wakes.pairs.pop(pair_key, None)
        wakes.forget_idle()


async def _next_allowed(pair: _Pair) -> _Wake | None:
    """The waiting ref that runs next, or ``None`` when none waits.

    A ref its grant does not allow now runs no turn: the app was answered 202 for it,
    so its stream says the wake ended ``cancelled``. The queue is read again after
    each wait, so a ref accepted meanwhile is taken too; ``None`` is answered only
    from a read with no wait after it, so the caller retires the pair before any
    other wake can be queued on it."""
    while True:
        following, pair.waiting = pair.waiting, None
        if following is None or await asyncio.to_thread(_still_allowed, following):
            return following
        await stream_write(_end_unrun, following)


def _start(state: Any, wakes: Wakes, pair_key: tuple[str, str], wake: _Wake) -> None:
    """Start a new pair's first turn. Its session is made here, before the request is
    answered and with no wait between the ceiling check and it, so two first wakes
    cannot both pass the ceiling."""
    slot = _new_slot(state, wake)
    pair = wakes.pairs.setdefault(pair_key, _Pair())
    task = asyncio.get_running_loop().create_task(_drive(state, wakes, pair_key, wake, slot))
    pair.task = task

    def _ended(_task: asyncio.Task[None]) -> None:
        # A driver cancelled before its first step never reaches its own clean-up.
        _drop_slot(state, slot)
        if wakes.pairs.get(pair_key) is pair:
            del wakes.pairs[pair_key]

    task.add_done_callback(_ended)
    tracked = getattr(state, "_background_tasks", None)
    if isinstance(tracked, set):
        tracked.add(task)
        task.add_done_callback(tracked.discard)


async def _wake(request: web.Request) -> web.StreamResponse:
    request_id = request_id_for(request)
    credential = request.get(CREDENTIAL_KEY)
    if credential is None:
        # Not a verified app credential: only the machine owner wakes a Bot.
        denied = await _host_owner_refusal(request, OPERATION)
        if denied is not None:
            return denied
    grant_id = str(credential.grant_id) if credential is not None else None
    try:
        body = await request.json()
    except (ValueError, RecursionError):
        return _invalid(request_id, "the body must be JSON")
    ref = _ref(body)
    if ref is None:
        return _invalid(request_id, "the body holds ref alone: 1 to 64 of A-Z a-z 0-9 _ . : -")
    bot = request.match_info.get("bot_id", "")

    def mark_open() -> None:
        from kiro_crew.dashboard import crew_api_instance_events as instance_events

        stream = grant_id or OWNER_STREAM
        works = _grant_stream_open(stream)
        if works is None:
            raise _Unavailable("the grant record is unavailable")
        if works is True:
            log = instance_events.gateway_instance_log()
            log.prepare_if_open((stream,))
            # A closed log is the stop step, which ``wakes.stopping`` refuses.
            if not log.closed and not log.prepared(stream):
                raise _Unmarked

    if grant_id is not None:
        # Asked of every 4xx below: the 404 of a Bot taken away while the body arrived gets
        # its ``denied`` row, and a limit is not told of one taken away while the key is
        # looked up.
        request[LAST_CHECK_KEY] = functools.partial(_bot_refusal, request, grant_id, bot)
    try:
        label = await asyncio.to_thread(_admit, grant_id, bot)
        if label is not None:
            await stream_ask(request, mark_open)
    except StreamBusy:
        logger.warning("Crew API wake: the event streams are busy")
        return contract_error(
            503, "instance_unavailable", "the event streams are busy; ask again", request_id
        )
    except _Unmarked:
        logger.warning("Crew API wake: the caller's stream marker was not written")
        return contract_error(500, "internal_error", "the wake was not recorded", request_id)
    except _Unavailable:
        if grant_id is None:
            return _roster_unavailable(request_id)
        logger.warning("Crew API wake: the Bot roster or grant record was not read")
        return await refused_again(
            request, 503, "instance_unavailable", "the Bot roster is unavailable"
        )
    if label is None:
        return _no_such_bot(request_id)
    state = request.app["state"]
    wakes = wakes_of(state)
    caller = grant_id or OWNER_STREAM
    # After the checks above, so they answer a retry as they answer any request. A
    # replay is the first 202 again: not counted, no turn, never 429.
    response = await idempotency.run_once(
        request, body, lambda: _accept(request, state, wakes, grant_id, bot, ref, label)
    )
    if response.status in (202, 429):
        # Every 202 and 429 of the route, a replay and the key store's own 429 included.
        response.headers.update(wakes.headroom(caller, bot, _now()))
    return response


def _no_room(
    state: Any, wakes: Wakes, caller: str, bot: str, request_id: str
) -> web.Response | None:
    """The refusal of a wake the stop, a limit or the session ceiling holds back now, or
    ``None``."""
    if wakes.stopping:
        return contract_error(503, "instance_unavailable", "the gateway is stopping", request_id)
    limited = wakes.over_limit(caller, bot, _now())
    if limited is not None:
        return _limited(request_id, *limited)
    if (caller, bot) not in wakes.pairs and state.live_slot_count() >= live_slot_cap(
        MAX_LIVE_SLOTS
    ):
        return contract_error(
            429,
            "concurrency_limit",
            "too many sessions are live",
            request_id,
            headers={"Retry-After": "5"},
            extra={"retry_after": 5, "limit": "turns"},
        )
    return None


async def _accept(
    request: web.Request,
    state: Any,
    wakes: Wakes,
    grant_id: str | None,
    bot: str,
    ref: str,
    label: str,
) -> web.Response:
    """Count the wake, then start its turn or queue its ref; or refuse it at a limit."""
    request_id = request_id_for(request)
    caller = grant_id or OWNER_STREAM
    # Asked first too, so a wake over its limit writes nothing.
    if (refused := _no_room(state, wakes, caller, bot, request_id)) is not None:
        return refused
    try:
        # On disk before a turn can start or a ref wait: a key never wakes the Bot twice.
        await idempotency.keep_first(request)
    except Exception as exc:  # noqa: BLE001 - the 500 frees the key: nothing started
        logger.warning("Crew API wake: the key was not recorded: %s", type(exc).__name__)
        return contract_error(500, "internal_error", "the wake was not recorded", request_id)
    # During that write the token may have expired, or the owner may have taken the scope,
    # the grant or the Bot away. A refusal from here on removes the key's record.
    if idempotency.HEADER in request.headers:
        if grant_id is None:
            refused = await _bot_refusal(request, None, bot)
        else:
            refused = await idempotency.refused_now(request)
        if refused is not None:
            return refused
    # Nothing waits from here until the turn starts or the ref is queued.
    if (refused := _no_room(state, wakes, caller, bot, request_id)) is not None:
        return refused
    now = _now()
    pair_key = (caller, bot)
    pair = wakes.pairs.get(pair_key)
    wake = _Wake(grant_id, bot, ref, label, actor_budget(request))
    bot_count, caller_count = wakes.count(caller, bot, now)
    if pair is None:
        status = STARTED
        _start(state, wakes, pair_key, wake)
    else:
        status = QUEUED if pair.waiting is None else COALESCED
        pair.waiting = wake
    wake_id = "wake_" + uuid.uuid4().hex
    await _audit(request, f"wake={wake_id} bot={bot} status={status} grant={grant_id or '-'}")
    return web.json_response(
        {
            "object": "bot.wake",
            "id": wake_id,
            "bot": bot,
            "ref": ref,
            "status": status,
            "usage": {
                "bot_wakes_this_hour": bot_count,
                "bot_wake_limit_per_hour": BOT_WAKES_PER_HOUR,
                "grant_wakes_this_hour": caller_count,
                "grant_wake_limit_per_hour": GRANT_WAKES_PER_HOUR,
                # Phase 1 has no grant quota.
                "credits_used_today": None,
                "daily_credits": None,
            },
        },
        status=202,
    )


#: POST /v1/crew/bots/{bot_id}/wake serves a verified app credential that holds
#: ``bots:wake`` with a Bot in its grant's range. Every other caller passes the owner
#: gate, and the handler then asks for the machine owner.
api_bot_wake = owner_route(_wake, OPERATION, app_route=ROUTE_KEY)

__all__ = [
    "BOT_WAKES_PER_HOUR",
    "GRANT_WAKES_PER_HOUR",
    "PATH",
    "ROUTE_KEY",
    "SCOPE",
    "Wakes",
    "api_bot_wake",
    "bots_a_wake_may_run",
    "is_grant_wake_slot",
    "lose_running_wakes",
    "running_entries",
    "wakes_of",
]
