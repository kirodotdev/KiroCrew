"""An unbound chat goes on by itself after a provider throttle or 5xx.

A chat with no work item (not an app's) whose turn reached the error card on a
throttle or a non-connection 5xx after the in-turn ladder resumes on
``worker_recovery``'s schedule, cap and switch, through ``continue_slot_turn``. The
streak is the pending rows each wait appends (``TRY_META_KEY``), read through one row
predicate (:func:`_turn_row`); a person's act wins (:func:`_why_not`), and every way a
wait ends without a dispatch settles it, on disk before it says so (:func:`_settle`). Spec:
learn-cron-dashboard.md, "An unbound chat resumes by itself".
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import weakref
from collections.abc import Iterator
from typing import Any, NamedTuple

from kiro_crew.dashboard import chat_utils as cu
from kiro_crew.dashboard.state import _is_turn_inject, is_stop_event_row
from kiro_crew.dashboard.system_notices import is_system_notice
from kiro_crew.history_schema import CHANNEL_ORIGIN_META_KEY, HUMAN_TURN_META_KEY

logger = logging.getLogger(__name__)
REASON, VIA, TRY_META_KEY = "transient", "transient_resume", "auto_resume"
THROTTLE, SERVER_ERROR, MOVED_ON = "throttle", "server_error", "transient_resume_moved_on"
#: On the pending row: a person's message opened the streak (it then goes first).
PERSON_META_KEY = "auto_resume_person"
#: On the pending row: a channel's message opened the turn (:func:`_channel_marks`), so
#: the resumed one meets the agent check that turn met.
CHANNEL_META_KEY, SOURCES_META_KEY = "auto_resume_channel", "auto_resume_source_channels"
#: On the pending row: its wait is over, and why ("held" or "unattended"). Saved before the
#: give-up row is shown, so no start resumes a chat that was told it gave up.
END_META_KEY = "auto_resume_end"
#: (throttled, give_up) -> the in-turn ladder's own row: no new string.
_ROWS = {
    (True, False): (cu.TRANSIENT_NOTICE_THROTTLE_RETRYING, cu.TRANSIENT_THROTTLE_RETRYING_TEXT),
    (False, False): (cu.TRANSIENT_NOTICE_RETRYING, cu.TRANSIENT_RETRYING_TEXT),
    (True, True): (cu.TRANSIENT_NOTICE_THROTTLE_GIVE_UP, cu.TRANSIENT_THROTTLE_GIVE_UP_TEXT),
    (False, True): (cu.TRANSIENT_NOTICE_GIVE_UP, cu.TRANSIENT_GIVE_UP_TEXT),
}
#: Inject kinds that continue the turn above (a Resume, a replay) rather than open one.
_CONTINUES = frozenset({"recovery", "user_replay"})
_GIVE_UPS = frozenset({cu.TRANSIENT_NOTICE_THROTTLE_GIVE_UP, cu.TRANSIENT_NOTICE_GIVE_UP})
#: The keys of a row's meta that the walks here look up in a set.
_KIND_KEYS = ("kind", "injectKind", cu.TRANSIENT_NOTICE_META_KEY)
#: Refusals a person's act explains (a running or queued turn, an approval, a Stop):
#: the give-up row, no bell. Any other refusal or a raise rings it too.
_PERSON_REFUSALS = frozenset(
    {"slot_running", "slot_queue_pending", "slot_approval_pending", "slot_stopping"}
)


class Wait(NamedTuple):
    slot: weakref.ref[Any]
    tries: int
    turns: int
    stop_generation: int
    throttled: bool
    person: bool
    session_stops: int = 0


def ended_on_transient(turn: Any, exc: BaseException, row_meta: Any) -> str:
    """THROTTLE / SERVER_ERROR for an outer runner turn on a plain error row, else ""."""
    from kiro_crew.llm_helpers import acp_error_resume_cause

    # The throttle's name alone (``error_kind``) still leaves the card a plain one.
    plain = row_meta == {cu.ERROR_KIND_META_KEY: cu.THROTTLE_ERROR_KIND}
    if turn._prompt_depth or turn._agent_started or (row_meta and not plain):
        return ""
    return acp_error_resume_cause(exc)  # THROTTLE or SERVER_ERROR, the same words


def _meta(row: dict) -> dict:
    """*row*'s meta, without a kind that is a list or a dict. A hand-edited transcript may
    hold any type there, and a set lookup of one that cannot be hashed raises."""
    meta = row.get("meta")
    if not isinstance(meta, dict):
        return {}
    odd = [key for key in _KIND_KEYS if isinstance(meta.get(key), (list, dict))]
    return {key: value for key, value in meta.items() if key not in odd} if odd else meta


def _try_of(row: dict) -> int:
    value = _meta(row).get(TRY_META_KEY)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _turn_row(row: dict) -> str:
    """The one row predicate: "open" (it opens a turn), "answer" (a reply), or "" (it
    only shows something: a display inject, the file-changes anchor, a notice, Trust or
    system row, an error card)."""
    role, meta = row.get("role"), _meta(row)
    if not row.get("content"):
        return ""
    if role in ("user", "nudge", "subagent") or (role == "inject" and _is_turn_inject(meta)):
        return "open"
    return "answer" if role == "assistant" and not is_system_notice(role, meta) else ""


def _pending_row(messages: list[dict], *, over: bool = False) -> dict | None:
    """The pending row the transcript still waits on: the newest one, unless a turn
    row or a settling row (a give-up row, a Stop) came after it. One whose wait is over
    (``END_META_KEY``) only with *over*: it still owes its give-up row."""
    for row in reversed(messages):
        if _try_of(row):
            return row if over or not _meta(row).get(END_META_KEY) else None
        if _turn_row(row) or _meta(row).get(cu.TRANSIENT_NOTICE_META_KEY) in _GIVE_UPS:
            return None
        if is_stop_event_row(row):
            return None
    return None


def streak(messages: list[dict]) -> tuple[int, bool]:
    """(tries spent, a person started it) for the interruption the transcript ends on.

    The newest pending row says both. Before one, a row that opens new work starts a
    new streak: a person's message (person when it carries the human mark), or a
    nudge, sub-agent or new-work inject (automation's, never a person's); so does a
    reply no error followed. A Resume or replay inject continues the turn above, even a
    completed one: the walk goes on to its opener for the person, with a new count. A
    walk that finds neither in the window is a first throttle: a new count."""
    errored = continued = completed = False
    for row in reversed(messages):
        kind, meta = _turn_row(row), _meta(row)
        if _try_of(row):
            return (0 if completed else _try_of(row)), meta.get(PERSON_META_KEY) is True
        if kind == "open" and row.get("role") == "user":
            return 0, meta.get(HUMAN_TURN_META_KEY) is True
        if kind == "open" and meta.get("injectKind") not in _CONTINUES:
            return 0, False  # a nudge, a sub-agent or a new-work inject: automation's
        if kind == "answer" and not errored:
            if not continued:
                return 0, False
            completed = True
        continued = continued or kind == "open"
        errored = row.get("role") == "error" or (errored and kind != "open")
    return 0, False  # no boundary in the window: a new count, never the bell


def _channel_marks(turn: Any) -> dict[str, Any]:
    """The pending row's marks of a channel's turn: what an in-turn recovery entry carries
    (``turn_ledgers``), that a channel's message opened it and the channels stamped on it."""
    from kiro_crew.dashboard.slot_queue_repository import SOURCE_CHANNELS_KEY, source_channels_of

    marks: dict[str, Any] = {}
    if getattr(turn, "_directive_channel_origin", False) is True:
        marks[CHANNEL_META_KEY] = True
    stamped = getattr(turn, "_directive_source_channels", ())
    if sources := source_channels_of({SOURCE_CHANNELS_KEY: stamped}):
        marks[SOURCES_META_KEY] = list(sources)
    return marks


def opener(messages: list[dict]) -> dict:
    """The row that opened the turn the transcript ends on, past the Resumes and replays
    that went on with it; empty when the window lacks it."""
    for row in reversed(messages):
        if _turn_row(row) == "open" and _meta(row).get("injectKind") not in _CONTINUES:
            return row
    return {}


def channel_opened(slot: Any) -> bool:
    """Whether a channel's message opened the turn *slot*'s transcript ends on, for a
    resume with no pending row (a bound worker's); False when the window lacks it."""
    return _meta(opener(slot.messages)).get(CHANNEL_ORIGIN_META_KEY) is True


@contextlib.contextmanager
def _source_channels(slot: Any, row: dict | None) -> Iterator[None]:
    """``continue_slot_turn``'s ``dispatch_guard``: the entry inserted inside it carries the
    channels *row* names, so admission judges it as it judged the turn that died."""
    from kiro_crew.dashboard.slot_queue_repository import stamp_source_channels

    before = {item.get("id") for item in slot._queue}
    yield
    named = _meta(row or {}).get(SOURCES_META_KEY)
    head = slot._queue[0].get("id") if slot._queue else None
    if isinstance(named, list) and head and head not in before:
        stamp_source_channels(slot, head, tuple(named))


def _row(
    slot: Any,
    throttled: bool,
    give_up: bool,
    tries: int = 0,
    person: bool = False,
    marks: dict[str, Any] | None = None,
) -> None:
    notice, text = _ROWS[(throttled, give_up)]
    meta: dict[str, Any] = {cu.TRANSIENT_NOTICE_META_KEY: notice}
    if not give_up:
        meta |= {"kind": cu.TRANSIENT_RETRY_KIND, TRY_META_KEY: tries, PERSON_META_KEY: person}
        meta |= marks or {}
    slot.append("error", text, "msg msg-err", meta=meta)


def takes_dead_turn(turn: Any, note: str) -> bool:
    """Schedule an unbound chat's resume; False keeps the bell (cap, switch off, app)."""
    from kiro_crew.dashboard import worker_recovery as wr

    slot, cause = turn.slot, getattr(turn, "ended_on_transient", "")
    if note != "chat_stopped_error" or not cause or bool(getattr(slot, "_app", None)):
        return False
    tries, person = streak(slot.messages)
    if not wr.auto_resume_on() or tries >= wr.max_tries():
        return False
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    _row(slot, cause == THROTTLE, False, tries + 1, person, _channel_marks(turn))
    stops = getattr(turn, "_session_stop_gen_at_entry", None)
    _schedule(wr.recovery(turn.state), slot, tries + 1, cause == THROTTLE, person, stops)
    return True


def stopping(state: Any) -> bool:
    """Whether the gateway is going away, by a signal or an in-app restart: the queue drain
    then starts nothing, so a resume sent now is lost and its try spent."""
    from kiro_crew.session_parts.claims import process_shutdown_requested

    return process_shutdown_requested(getattr(state, "sessions", None))


def hold_inserted(rec: Any, slot: Any, stand_in: Any, delay: float) -> bool:
    """A worker's continue raised. Whether its resume is queued all the same: it is then held
    for *delay* and its drain tried again, since another resume would be refused over it. A
    Stop until then drops it, as it drops any held retry; *stand_in* is the handler the
    continue left."""
    from kiro_crew.dashboard import worker_recovery as wr

    if cu.SYNTHETIC_RECOVERY_KIND not in [entry.get("kind") for entry in slot._queue]:
        return False
    if rec.held_stops.get(slot.key) in (None, stand_in):
        before = wr.session_stops(rec.state, slot)
        rec.held_stops[slot.key] = lambda came: came or (wr.session_stops(rec.state, slot) > before)
    rec.hold(slot.key, wr.time.monotonic() + delay)
    return True


def _schedule(
    rec: Any, slot: Any, tries: int, throttled: bool, person: bool, session_stops: Any = None
) -> None:
    """*session_stops*: the session's Stop count when the dead turn began (now if None)."""
    from kiro_crew.dashboard import worker_recovery as wr

    rec.due.pop(slot.key, None)  # a newer death replaces an older wait
    turns, stops = getattr(slot, "_turns_started", 0), getattr(slot, "_stop_generation", 0)
    if not isinstance(session_stops, int):
        session_stops = wr.session_stops(rec.state, slot)
    rec.chat_waits[slot.key] = Wait(
        weakref.ref(slot), tries, turns, stops, throttled, person, session_stops
    )
    rec.schedule(slot.key, REASON, "", wr.backoff_secs(tries - 1))


def _why_not(rec: Any, name: str, slot: Any, wait: Wait) -> str:
    """ "" to go on; "moved" (a Stop took the wait, a person's turn or a reply came, the
    chat closed or the gateway stops: say nothing), "held" (Stop, Pause, relay archive
    or question: the give-up row) or "unattended" (switch off, past the cap: the
    give-up row and the bell)."""
    from kiro_crew import crew_pause
    from kiro_crew.dashboard import worker_recovery as wr
    from kiro_crew.dashboard.goal_reminder import gateway_stopping
    from kiro_crew.dashboard.handlers.ask_question import pending_question_cards
    from kiro_crew.dashboard.relay_archive import is_relay_archive
    from kiro_crew.shared_crew.admission_entry import queued_work_ids

    row = _pending_row(slot.messages)
    if rec.chat_waits.get(name) is not wait or rec.state._slots.get(name) is not slot:
        return "moved"
    if gateway_stopping() or row is None or _try_of(row) != wait.tries:
        return "moved"  # a stop's start reschedules from the row
    if getattr(slot, "_turns_started", 0) != wait.turns:
        return "moved"
    if slot.is_closing:  # the close's point of no return settles it; a refused one lets it fire
        return "again"
    if not wr.auto_resume_on() or wait.tries > wr.max_tries():
        return "unattended"
    # The drain awaits a queued Shared Crew card's record: a Stop could land after the insert.
    if queued_work_ids(list(slot._queue)):
        return "unattended"
    try:
        asked = bool(pending_question_cards(rec.state, name))
    except Exception:  # noqa: BLE001 - unreadable reads as a question waiting
        asked = True
    # A Stop from a linked channel moves only the session's count.
    stopped = (
        getattr(slot, "_stop_generation", 0) != wait.stop_generation
        or wr.session_stops(rec.state, slot) > wait.session_stops
    )
    return (
        "held" if stopped or asked or crew_pause.holds_slot(slot) or is_relay_archive(slot) else ""
    )


def _settle(rec: Any, name: str, slot: Any, wait: Wait, why: str) -> asyncio.Task[bool] | None:
    """End a wait that does not dispatch: the give-up row unless a person's turn or a
    Stop already ended it, and the bell when no person acted.

    The end is saved on the pending row first (:func:`_save_end`, the task returned), and
    the wait stays registered until it is."""
    row = _pending_row(slot.messages, over=True)  # this wait's, or a person's turn replaced it
    ours = row is not None and _try_of(row) == wait.tries
    if row is None or not ours or (why == "moved" and not _meta(row).get(END_META_KEY)):
        if rec.chat_waits.get(name) is wait:
            del rec.chat_waits[name]
        return None
    if why != "moved":  # else its end is on the row already, and may not be saved yet
        row["meta"][END_META_KEY] = why
        slot._dirty = True  # an edited row: a clean slot's save skips it
    saving = rec.chat_ends.get(name)
    if saving is not None and saving[0] is wait:
        return saving[1]
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # a sync caller: the next flush writes it
        del rec.chat_waits[name]
        _tell_end(rec.state, slot, row)
        return None
    from kiro_crew.dashboard import worker_recovery as wr

    task = loop.create_task(_save_end(rec, name, slot, wait, row))
    rec.chat_ends[name] = (wait, task)
    wr._track(rec.state, task)
    return task


async def _save_end(rec: Any, name: str, slot: Any, wait: Wait, row: dict) -> bool:
    """Save the end :func:`_settle` marked, then say it; whether it landed. One that did
    not is saved again later: only the save, since a marked row starts nothing."""
    from kiro_crew.dashboard import worker_recovery as wr

    try:
        landed = await wr.save_now(rec.state, slot)
    finally:
        rec.chat_ends.pop(name, None)
    if rec.chat_waits.get(name) is not wait:
        return landed  # a newer death's wait, or the chat closed: said there
    if not landed:
        rec.schedule(name, REASON, "", wr.backoff_secs(0))
        return False
    del rec.chat_waits[name]
    _tell_end(rec.state, slot, row)
    return True


def _tell_end(state: Any, slot: Any, row: dict) -> None:
    """Show the give-up row of the ended wait *row* names, once, and ring for one nobody
    ended. Its own save follows: a start that finds the end with no give-up row says it."""
    from types import SimpleNamespace

    from kiro_crew.dashboard import worker_recovery as wr

    if _pending_row(slot.messages, over=True) is not row:
        return  # a person's turn or a Stop card came during the save
    _row(slot, _meta(row).get(cu.TRANSIENT_NOTICE_META_KEY) == _ROWS[(True, False)][0], True)
    with contextlib.suppress(RuntimeError):  # no loop: the next flush writes it
        wr._track(state, asyncio.get_running_loop().create_task(wr.save_now(state, slot)))
    if _meta(row).get(END_META_KEY) == "unattended":
        bell = SimpleNamespace(state=state, slot=slot, session_key=cu.effective_session_key(slot))
        wr.ring(bell, "chat_stopped_error")
    state.push_slots_update()


def resume_body(attempt: int) -> str:
    from kiro_crew.dashboard import worker_recovery as wr
    from kiro_crew.dashboard.state import POSTTOKEN_RECOVERY_PREFIX

    return (
        f"{POSTTOKEN_RECOVERY_PREFIX}\nThe model provider was rate "
        f"limiting or failing requests. Kiro Crew resumed it automatically (try {attempt} "
        f"of {wr.max_tries()}); nobody pressed Resume. Before you repeat any step with side "
        "effects (a file write, a commit or push, a message), check whether it already "
        "happened: read the conversation above and look at the files. Do not re-run steps "
        "that completed. Then finish the user's most recent request from where it stopped."
    )


def _ended(slot: Any) -> bool:
    row = _pending_row(slot.messages, over=True)
    return row is not None and bool(_meta(row).get(END_META_KEY))


async def fire(rec: Any, name: str) -> None:
    """The wait ended: continue the chat once, unless a person's act came first.

    The wait stays registered until ``continue_slot_turn`` returns, so a Stop during
    its awaits finds it."""
    from kiro_crew.dashboard import worker_recovery as wr

    wait, slot = rec.chat_waits.get(name), rec.state._slots.get(name)
    if wait is None or slot is None or wait.slot() is not slot:
        rec.chat_waits.pop(name, None)
        return
    if _ended(slot):  # its save did not land: saved again, never sent
        if saving := _settle(rec, name, slot, wait, "moved"):
            await saving
        return
    try:
        why = await _continue(rec, name, slot, wait)
    except Exception:
        logger.warning("transient resume: the resume of %s raised", name, exc_info=True)
        why = "unattended"  # fail loud: a bell, even over a resume already queued
    if why == "again":  # its children still work: look again later, no try spent
        rec.schedule(name, REASON, "", wr.backoff_secs(0))
    elif why:
        if saving := _settle(rec, name, slot, wait, why):
            await saving
    elif rec.chat_waits.get(name) is wait:
        del rec.chat_waits[name]


async def _continue(rec: Any, name: str, slot: Any, wait: Wait) -> str:
    """Run the continue; "" once queued, else why not (``_why_not``) or "again"."""
    from kiro_crew.dashboard.chat_delivery import START_BACKGROUND_META_KEY
    from kiro_crew.dashboard.chat_handlers import SlotContinueRefusal, continue_slot_turn
    from kiro_crew.dashboard.state import load_window_off_loop

    await load_window_off_loop(slot)
    if why := _why_not(rec, name, slot, wait):
        return why

    def still_due() -> None:  # under the slot lock, with no await before the insert
        if why := _why_not(rec, name, slot, wait):
            raise SlotContinueRefusal(why, f"{MOVED_ON}:{why}")

    row = _pending_row(slot.messages)
    try:
        await continue_slot_turn(
            rec.state,
            slot,
            directive_user_origin=False,  # nobody pressed Resume: no person's authority
            directive_channel_origin=_meta(row or {}).get(CHANNEL_META_KEY) is True,
            dispatch_guard=lambda: _source_channels(slot, row),
            via=VIA,
            require_interrupted=True,
            allow_restored_queue=True,
            resume_body=resume_body(wait.tries),
            before_dispatch=still_due,
            replaced=lambda: rec.state._slots.get(name) is not slot,
            # Only a chat a person started goes first; a Bot's or a conductor's waits.
            extra_meta=None if wait.person else {START_BACKGROUND_META_KEY: True},
        )
    except SlotContinueRefusal as exc:
        logger.info("transient resume: %s not resumed (%s)", name, exc.code)
        if exc.code.startswith(f"{MOVED_ON}:"):
            return exc.code.split(":", 1)[1]
        if exc.code == "slot_subagents_running":
            return "again"
        if exc.code == "slot_not_found":
            return "moved"
        return "held" if exc.code in _PERSON_REFUSALS else "unattended"
    return ""


def close(state: Any, slot: Any) -> None:
    """Closing the chat is a person's act: its pending resume ends now (give-up row, no bell).

    Said at once: the close's own archive save, past which it is closed, holds the row."""
    rec = getattr(state, "_worker_recovery", None)
    wait = rec.chat_waits.pop(slot.key, None) if rec is not None else None
    if rec is None or wait is None:
        return
    rec.due.pop(slot.key, None)
    row = _pending_row(slot.messages, over=True)
    if row is not None and _try_of(row) == wait.tries:
        row["meta"][END_META_KEY] = "held"
        _tell_end(state, slot, row)


def stop(rec: Any, slot: Any) -> asyncio.Task[bool] | bool:
    """A Stop on the idle chat drops its pending resume; whether there was one, or the
    save of the row that ends it."""
    wait = rec.chat_waits.get(slot.key)
    if wait is None:
        return False
    rec.due.pop(slot.key, None)
    return _settle(rec, slot.key, slot, wait, "held") or True


async def read_workers_again(state: Any) -> None:
    """At a gateway start, before the interrupted turns are collected: bring back each
    worker whose chat the restore could not read in time, so its turn goes on like the
    others'. One that still cannot be read is told as an orphan."""
    from kiro_crew.dashboard import owed_tabs
    from kiro_crew.dashboard.chat_utils_slots import session_key_for
    from kiro_crew.dashboard.worker_recovery import bound_or, is_bound

    unread = tuple(getattr(state, "unrestored_slot_keys", None) or ())
    if not unread:
        return
    bound = await asyncio.to_thread(
        lambda: [k for k in unread if bound_or(is_bound, session_key_for(k), False)]
    )
    wait = owed_tabs.WORK_WAIT_SECONDS
    await asyncio.gather(*(owed_tabs.wait_for_tab(state, key, wait) for key in bound))


async def reschedule_after_start(state: Any, names: list[tuple[str, str]]) -> None:
    """At a gateway start an unbound chat (*names* holds only those) still waiting on a
    pending row waits again, its try read from that row, so the restart neither loses
    the wait nor a try. The window is loaded first: the rows read are the ones the live
    path reads."""
    from kiro_crew.dashboard import worker_recovery as wr
    from kiro_crew.dashboard.state import load_window_off_loop

    for name, key in names:
        slot = state._slots.get(name)
        if slot is None or getattr(slot, "_app", None):
            continue
        try:
            await load_window_off_loop(slot)
        except Exception:  # noqa: BLE001 - this one is skipped; the others are read
            logger.warning("transient resume: window of %s unreadable", name, exc_info=True)
            continue
        if _ended(slot):  # the stop came between the end's save and its give-up row
            _tell_end(state, slot, _pending_row(slot.messages, over=True) or {})
        elif (row := _pending_row(slot.messages)) is not None:
            throttled = _meta(row).get(cu.TRANSIENT_NOTICE_META_KEY) == _ROWS[(True, False)][0]
            person = _meta(row).get(PERSON_META_KEY) is True
            _schedule(wr.recovery(state), slot, _try_of(row), throttled, person)
            # A Stop pressed since the start found no wait to drop: it drops this one.
            if wr.notes(slot).stop_turns == getattr(slot, "_turns_started", 0):
                stop(wr.recovery(state), slot)
