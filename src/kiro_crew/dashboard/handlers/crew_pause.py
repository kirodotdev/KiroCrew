"""Conductor mode "Pause all" / "Resume all" for one root and its whole crew.

A root is a conductor mode chat or a Bot's own thread (``ROOT_KIND_MATE``): a
Bot's Pause on its Profile card is this same pause, with Bot wording on the
notice row (``meta["bot"]``) and, on Resume, the Bot's waiting wakes flushed.

``POST /api/chat/slots/{slot}/crew-workers/pause`` stops the root's turn and every
running crew member's turn at every depth with the Stop button's own mechanism
(``stop_slot_turn``), and the commands they run in the background
(``dashboard.crew_pause_jobs``), leaves a member that waits on the person (a tool
approval or an open question card) as it is, and records the pause (``kiro_crew.crew_pause``):
while it stands the root and the stopped members start no turn (their queued
messages stay queued, the root's patrol wakes are refused as busy) and no one in
the crew may open a new session. The root's chat gets one notice row.

``POST /api/chat/slots/{slot}/crew-workers/resume`` drops the record and hands
each member the pause stopped back with the Continue button's own mechanism
(``continue_slot_turn``), or drains what queued for it meanwhile. Only what the
pause stopped is continued.

Both take the gate every other crew-workers route takes: app tokens are answered
404 and the caller must be the dashboard owner. Neither reaches a session outside
the named root's own tree.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from functools import partial
from typing import Any, NamedTuple

from aiohttp import web

from kiro_crew import crew_mode, crew_pause
from kiro_crew.dashboard import crew_pause_jobs, pause_cut_note, remote_ended, remote_woken
from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread, run_to_completion
from kiro_crew.dashboard.handlers.crew_workers import (
    ROOT_KIND_CREW,
    ROOT_KIND_MATE,
    _bad,
    _gate,
    _live_root,
    _not_root,
    _stamped_rows,
    _tree_workers,
)
from kiro_crew.dashboard.handlers.office_slides import _KeyedLocks

logger = logging.getLogger(__name__)

#: The ``meta["kind"]`` of the root's "You paused the crew" row. A wire value the
#: dashboard keys its localized card on (``CrewPausedNoticeCard.tsx``).
CREW_PAUSED_NOTICE_KIND = "crew_paused_notice"

#: Fallback text for readers that cannot localize (channel mirrors, SSE).
_NOTICE_TEXT = "You paused the crew. {n} workers stopped. Resume from the Board."
#: The same row on a Bot's thread (``meta["bot"]``): a Bot resumes from its profile.
_BOT_NOTICE_TEXT = "You paused this bot. {n} workers stopped. Resume from its profile."

#: The same row when the end of a remote credential paused the Bot (``meta["credential_ended"]``).
_CREDENTIAL_NOTICE_TEXT = (
    "The remote credential that woke this bot ended, so it is paused. {n} workers stopped. "
    "Resume from its profile."
)
#: And what of its work Resume does not continue (``meta["dropped"]``, named in ``meta["items"]``).
_DROPPED_NOTICE_TEXT = (
    "The remote credential that woke this bot ended, so its unfinished work was dropped: {n} in "
    "all. Tell the bot again if you still want it."
)
#: And what came in after that, at Resume (``meta["at_resume"]``).
_DROPPED_LATE_NOTICE_TEXT = (
    "What came in while this bot was paused, and you did not type, was dropped: {n} in all. Tell "
    "the bot again if you still want it."
)

#: The roots Pause all and Resume all answer: a conductor mode chat and a Bot's thread.
_PAUSABLE_KINDS = frozenset({ROOT_KIND_CREW, ROOT_KIND_MATE})


#: ``stop_slot_turn`` answers that mean the turn did NOT stop: nothing ran, or the
#: session's automatic compaction declined the cooperative cancel. A turn still
#: being prepared answers ``{"ok": true}``: the press ends that runner before it
#: reaches the provider, so Resume all owes it its Continue. "no active turn" is
#: not among them: the slot still read running when the press came.
_NOT_STOPPED = frozenset({"not running", "compacting"})


async def _stop(state: Any, key: str) -> bool:
    """Stop *key*'s turn as a first Stop press would. True only when a turn stopped."""
    from kiro_crew.dashboard import chat_handlers

    slot = state.get_slot(key)
    if slot is None:
        return False
    try:
        # Never a hard kill: a pause pressed twice is not a second decision, and a
        # hard kill would discard the queue the pause promises to keep.
        out = await chat_handlers.stop_slot_turn(
            state, slot, source="dashboard:crew_pause", escalate=False
        )
    except Exception:
        logger.warning("crew pause: stop failed for %s", key, exc_info=True)
        return False
    # A refused stop (``ok: False``, such as a cron run the pause may not cancel)
    # stopped nothing, so Resume all owes it no Continue.
    return out.get("ok") is not False and out.get("info") not in _NOT_STOPPED


#: One Pause all, Resume all or held member's own Continue at a time per root, so a
#: Resume still waiting on a stopped turn's teardown never interleaves with a newer
#: Pause all, nor a member's refused Continue with the Resume that would drop it.
#: ``_KeyedLocks``: a root's lock lives only while someone holds or waits for it, so
#: a bogus ``{slot}`` that gets a 404 (or any one-off root) leaves no lock behind
#: for the life of the process -- the same self-pruning registry
#: ``work_ledger_recording`` uses.
_ROOT_LOCKS = _KeyedLocks()


async def _each_to_its_end(works: Iterable[Any]) -> list[Any]:
    """``gather`` that, when it is cut, leaves no write of *works* to go on after the lock."""
    ends = await asyncio.gather(*works, return_exceptions=True)
    if failed := [end for end in ends if isinstance(end, BaseException)]:
        raise failed[0]
    return ends


async def api_crew_pause(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/crew-workers/pause -- pause the whole crew."""
    refused = await _gate(request, "crew_mode.pause")
    if refused is not None:
        return refused
    async with _ROOT_LOCKS.hold(request.match_info.get("slot", "")):
        return await _pause(request.app["state"], request.match_info.get("slot", ""))


class _Ended(NamedTuple):
    """The end of a remote credential that a pause is for."""

    #: The chats the Bot has and had: their workers are its crew.
    chats: list[str]
    #: What the notice says of it: ``credential``, ``why`` and ``end``, the end's own id.
    cause: dict[str, str]
    #: Writes down the turns that Resume will not continue, before they are stopped.
    counts: Callable[[list[remote_ended.Dropped]], Awaitable[None]]


async def pause_for_ended_credential(state: Any, root: str, *ended: Any) -> None:
    """Pause the Bot of chat *root* as its profile's Pause does, and say in the chat that a remote
    credential ended (*ended*: :class:`_Ended`'s fields). A closed chat's workers stop too. Raises
    unless the pause and all it owes is on record; asked again, it does what is left."""
    end = _Ended(*ended)
    crew_mode.note_mate_root(root)
    async with _ROOT_LOCKS.hold(root):
        await crew_pause.ensure_loaded()
        before = crew_pause.record(root) or {}
        if not before.get("owner_only"):
            # A turn that an earlier Pause stopped goes too, when Resume still owed it.
            owed = set(before.get("stopped") or []) - set(before.get("ended") or [])
            runs = {k for k in owed if (s := state.get_slot(k)) is not None and s.running}
            lost = sorted(owed - (runs - _not_typed(state, [*runs])))
            await end.counts([await remote_ended.turn_of(state, end.chats, key) for key in lost])
        resp = await _pause(state, root, end)
    if resp.status != 200 or not crew_pause.root_paused(root):
        raise RuntimeError("the Bot is not paused, or not all that Resume owes is stored")


async def _say(state: Any, root: str, role: str, cls: str, text: str, meta: dict[str, Any]) -> None:
    """Write a row in the chat *root*. One of a credential's end is written once, whoever asks
    again, and raises while it is not in the chat's file."""
    from kiro_crew.dashboard.state import append_and_surface

    if (slot := state.get_slot(root)) is None:
        return
    if end := meta.get("end"):
        await remote_ended.read_rows(state, [root])
        told = [row["meta"] for row in slot.messages if (row.get("meta") or {}).get("end") == end]
        if any(("dropped" in one) is ("dropped" in meta) for one in told):
            role = ""
    if role:
        await asyncio.to_thread(append_and_surface, state, slot, role, text, cls, meta=meta)
    if end and not await asyncio.to_thread(state.flush_slot_now, slot):
        raise OSError("the chat's file does not hold the notice yet")


async def say_dropped(
    state: Any, root: str, count: int, items: list[dict[str, str]], cause: Mapping[str, Any]
) -> None:
    """Write in the chat *root* that *count* pieces of its work were dropped, *items* of them by
    name. *cause*: what ended (:class:`_Ended`), or ``at_resume``, and ``end``, the id this notice
    is written once under. A card row, which the Bot's own chat draws and no turn is read from. The
    bell says it while that chat is closed. Raises while neither has it on disk."""
    # With the count: pieces that came in before a retry are not in the notice written already.
    cause = {**cause, "end": f"{cause['end']}:{count}"}
    key = f"dropped-work:{cause['end']}"  # the bell's log holds it only once it is on disk
    if count and key not in [note.get("key") for note in getattr(state, "_notification_log", ())]:
        from kiro_crew import members
        from kiro_crew.dashboard.chat_cards import ROLE_CARD
        from kiro_crew.dashboard.slot_close_handoff import _on_disk, _push
        from kiro_crew.notifications.bus import payload_from_legacy

        meta = {"kind": CREW_PAUSED_NOTICE_KIND, "stopped": 0, "bot": True, "dropped": count}
        meta |= {"items": items, **cause}
        words = _DROPPED_LATE_NOTICE_TEXT if "at_resume" in cause else _DROPPED_NOTICE_TEXT
        words = words.format(n=count)
        await _say(state, root, ROLE_CARD, "msg msg-card", words, meta)
        if state.get_slot(root) is None:
            title = f"Work of the bot {members.slug_from_dm_slot_key(root) or root} was dropped"
            body = "\n".join([words, *(f"- {one['text']}" for one in items)])
            note = payload_from_legacy("agent", title, body)
            note.key = key
            if not await _on_disk(_push(state, note)):
                raise OSError("the bell's file does not hold the notice yet")


def _not_typed(state: Any, keys: list[str]) -> set[str]:
    """Of *keys*, those whose running turn the owner did not type, or nobody can say."""
    return {k for k in keys if not remote_woken.owner_typed(state.get_slot(k))}


def _job_wakes(state: Any, keys: list[str]) -> set[str]:
    """Of *keys*, the Bot slots that may wake: recorded as stopped only once their stop
    shows a typed turn (``background_tasks.may_wake``; any other is recorded first).

    A Bot's job wake (or a turn that read one) is stopped and never continued:
    nobody typed it, and a continuation would ask the owner for its work. Whether a
    turn read a wake is known only when its stop returns, so a Bot slot is recorded
    after it (:func:`_pause`), never recorded first and taken back: a write that
    fails, or a restart, then leaves no Continue for a wake.
    """
    from kiro_crew.dashboard.background_tasks import may_wake

    return {k for k in keys if (slot := state.get_slot(k)) is not None and may_wake(state, slot)}


def _already_stopped(state: Any, keys: list[str], rows: list[dict[str, Any]]) -> set[str]:
    """Of *keys*, those of *rows* whose turn a person's own Stop is ending: held, but owed no Continue.

    On the others a Stop's mark names an earlier turn, so it is dropped before the record.
    Not where only a background job runs: a Stop of its last turn stands, and the record
    keeps it (``crew_pause``'s ``ended``), so Resume all does not continue that session."""
    ended = set()
    turns = {str(row.get("key")) for row in rows if crew_pause_jobs.turn_runs(row)}
    for key in keys:
        if key not in turns or (slot := state.get_slot(key)) is None:
            continue
        if crew_pause.stopping(slot):
            ended.add(key)
        else:
            crew_pause.forget_stop(slot)
    return ended


async def _stop_reading_wake(state: Any, key: str) -> tuple[bool, bool]:
    """:func:`_stop` *key*'s turn, and whether that turn was (or read) a Bot's job wake.

    Read when the stop returns, unless a later turn opened on the slot meanwhile
    (a wake the dispatch gate then cancels): its mark is not the stopped turn's, so
    the reading taken just before the stop stands.
    """
    from kiro_crew.dashboard.background_tasks import slot_asks_nobody

    slot = state.get_slot(key)
    generation = getattr(slot, "_turn_generation", None)
    before = slot is not None and slot_asks_nobody(slot)
    stopped = await _stop(state, key)
    slot = state.get_slot(key)
    if slot is None or getattr(slot, "_turn_generation", None) != generation:
        return stopped, before
    return stopped, slot_asks_nobody(slot)


async def _pause(state: Any, root: str, end: _Ended | None = None) -> web.Response:
    """*end* is given when a remote credential ended. Resume all then continues no turn or job
    that nobody can say the owner typed (*void*: their sessions)."""
    void: set[str] = set()

    def _crew(rows: list[dict[str, Any]]) -> list[Mapping[str, Any]]:
        chats = [root] if end is None else end.chats
        live = {row.get("key"): row for row in rows}
        # A chat the Bot had is held too: a move that was cut in two leaves the Bot in it.
        had = [live.get(chat, {"key": chat}) for chat in chats[1:]]
        return had + [row for chat in chats for row in _tree_workers(rows, chat)]

    rows = await _stamped_rows(state)
    kind, root_row = _live_root(rows, root)
    if end is not None and not kind:
        kind, root_row = ROOT_KIND_MATE, None  # its chat is closed
    elif kind not in _PAUSABLE_KINDS or root_row is None:
        return _not_root()
    bot = kind == ROOT_KIND_MATE
    members = _crew(rows)
    tree = [str(row.get("key")) for row in members]

    def _stops(row: Mapping[str, Any]) -> bool:
        return crew_pause_jobs.pause_stops(state, row, state.get_slot(str(row.get("key"))))

    targets = [str(row.get("key")) for row in members if _stops(row)]
    # The root is held for the whole pause; it is continued on resume only when
    # the pause stopped a turn or a background job of its own.
    # A root waiting on the person (an approval, a question card) is left as it
    # is, like a member in that state: stopping it would cancel the wait.
    own = [root] if root_row is not None and _stops(root_row) else []
    # What an earlier Pause all already owes Resume all: a stop below that finds
    # such a turn gone (it ended during the write) must not erase that obligation.
    await crew_pause.ensure_loaded()
    earlier = set((crew_pause.record(root) or {}).get("stopped") or [])
    # Recorded BEFORE the stops: a stopped turn's own end must already find its
    # queue held, or it would start the next queued message on its way out.
    wakes = _job_wakes(state, own + targets)
    ended = _already_stopped(state, own + targets, rows)
    if end is not None:
        ended |= _not_typed(state, own + targets)
    await asyncio.to_thread(
        crew_pause.pause,
        root,
        tree,
        [k for k in own + targets if k not in wakes | ended],
        ended,
        **({} if end is None else {"owner_only": True}),
    )
    asked = [*own, *targets]
    # Read again now the hold is published: a turn that started during the write
    # (a patrol wake, a send) is stopped too, and a member created meanwhile is held.
    rows = await _stamped_rows(state)
    late_members = _crew(rows)
    _kind, late_root = _live_root(rows, root)
    late = [
        str(row.get("key"))
        for row in [*late_members, *([late_root] if late_root is not None else [])]
        if str(row.get("key")) not in asked and _stops(row)
    ]
    late_tree = [str(row.get("key")) for row in late_members]
    saved = True
    if late or set(late_tree) - set(tree):
        try:
            late_wakes = _job_wakes(state, late)
            ended |= _already_stopped(state, late, rows)
            if end is not None:
                ended |= _not_typed(state, late)
            await asyncio.to_thread(
                crew_pause.pause,
                root,
                late_tree,
                [k for k in late if k not in late_wakes | ended],
                ended & set(late),
            )
            wakes |= late_wakes
        except OSError:
            # Stop only what the first record holds, so it stays true: a late turn
            # stopped but never recorded would not be continued on resume.
            logger.warning("crew pause: could not record the late turns of %s", root, exc_info=True)
            saved = False
        else:
            asked = [*asked, *late]
    settled = True
    #: Typed turns whose early write failed: written again once the stops settled.
    unwritten: list[str] = []

    from kiro_crew.dashboard.chat_runner import _keep_retry_past_pause

    async def _stop_and_record(key: str) -> tuple[bool, bool]:
        """Stop *key*'s turn and jobs: whether Resume all owes it a Continue, and whether
        all of it stopped."""
        slot = state.get_slot(key)
        if end is not None and slot is not None and (slot.running or slot.linked_turn_running):
            if not crew_pause.stopping(slot) and not remote_woken.owner_typed(slot):
                await end.counts([await remote_ended.turn_of(state, end.chats, key)])
        # Read again with no await before the stop: the turn a person's Stop was ending
        # may have made way for a queued one, which that Stop did not name.
        slot = state.get_slot(key)
        named = slot is not None and crew_pause.stopping(slot)
        if slot is not None and not named:
            crew_pause.forget_stop(slot)
            if end is not None and not remote_woken.owner_typed(slot):
                # As if a person had stopped it, whatever the record said of an earlier turn.
                crew_pause.note_stop(slot)
                named = True
                void.add(key)
        ok, wake = await _stop_reading_wake(state, key)
        if key in void:
            await crew_pause.save_stops(slot)
        await _record(key, slot, ok, wake, named)
        refused = not ok and slot is not None and (slot.running or slot.linked_turn_running)
        job_stopped, job_runs = await crew_pause_jobs.stop_jobs(state, slot)
        if job_stopped and not ok:
            ok = True
            await _record(key, slot, ok, wake, named)
        return ok, ok and not job_runs and not refused

    async def _record(key: str, slot: Any, ok: bool, wake: bool, named: bool) -> None:
        stopped_since = (crew_pause.record(root) or {}).get("ended") or []
        if ok and not wake and not named and key in {*wakes, *ended, *stopped_since}:
            # A Bot's typed turn that stopped, and was not a job wake nor read one, or
            # the queued turn above: continued. Recorded as soon as its own stop returns,
            # not after every other stop, and shielded so a cancelled request still
            # writes it.
            # shortcut: a restart before this write still loses its Continue; closing
            # that needs the wake reading (``bt.STORE``, memory only) kept on disk.
            try:
                await drained_to_thread(crew_pause.pause, root, [], [key])
            except OSError:
                # Tried again below, once ``settle_stopped`` may have freed room.
                unwritten.append(key)
        elif ok and wake and not named and not crew_pause.stop_pressed(slot):
            _keep_retry_past_pause(state, slot)

    results = await _each_to_its_end(_stop_and_record(key) for key in asked)
    owed = [key for key, (ok, _all) in zip(asked, results, strict=True) if ok]
    # A job the engine did not stop goes on: its session is not reported as stopped.
    really = [key for key, (_ok, all_of_it) in zip(asked, results, strict=True) if all_of_it]
    # Only what stopped is continued on resume. A turn that kept running (a
    # compaction declined the cancel) stays held when it ends, like the rest.
    if len(owed) != len(asked):
        await asyncio.to_thread(crew_pause.settle_stopped, root, asked, owed, earlier)
    if unwritten:
        try:
            await asyncio.to_thread(crew_pause.pause, root, [], unwritten)
        except OSError:
            # Unrecorded, the typed turn is not continued; nothing a wake read is.
            logger.warning(
                "crew pause: could not record the typed turns of %s", root, exc_info=True
            )
            settled = False
            for key in unwritten if end is not None else ():
                # Owed in memory until a write takes it: this pause is asked for again.
                await asyncio.to_thread(crew_pause.owe_turn, key, owner=True)
    workers_stopped = [key for key in really if key != root]
    text = _BOT_NOTICE_TEXT if bot else _NOTICE_TEXT
    meta = {
        "kind": CREW_PAUSED_NOTICE_KIND,
        "stopped": len(workers_stopped),
        **({"bot": True} if bot else {}),
    }
    if end is not None:
        text = _CREDENTIAL_NOTICE_TEXT
        meta |= {"credential_ended": True, **end.cause}
    for chat in [root] if end is None else end.chats:
        await _say(state, chat, "notice", "msg msg-info", text.format(n=len(workers_stopped)), meta)
    state.push_slots_update()
    # The root too: a Bot's own turn a compaction kept running is still finishing.
    not_stopped = [key for key in [*own, *targets, *late] if key not in really]
    _audit(root, "pause", f"stopped={len(workers_stopped)} not_stopped={len(not_stopped)}")
    if not saved:
        return web.json_response(
            {
                "error": "the crew paused, but its pause file could not be saved again, "
                "so what started or joined meanwhile was not paused",
                "code": "pause_file_unsaved",
                "stopped": workers_stopped,
                "not_stopped": not_stopped,
            },
            status=500,
        )
    if not settled:
        return web.json_response(
            {
                "error": "the crew paused, but its pause file could not be saved, so "
                "Resume all will not continue the bot's stopped turn",
                "code": "pause_file_unsaved",
                "stopped": workers_stopped,
                "not_stopped": not_stopped,
            },
            status=500,
        )
    return web.json_response(
        {"ok": True, "paused": True, "stopped": workers_stopped, "not_stopped": not_stopped}
    )


def _queue_is_restored(slot: Any) -> bool:
    """Whether every queued entry came from disk (a restart during the pause)."""
    from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY

    queue = list(getattr(slot, "_queue", None) or [])
    return bool(queue) and all(entry.get(RESTORED_QUEUE_KEY) for entry in queue)


def _chosen_card(slot: Any) -> dict[str, Any] | None:
    """The first card of *slot* that one marked chosen: a drain sends it past the others."""
    from kiro_crew.dashboard.slot_queue_repository import RESTORED_SEND_CHOSEN_KEY

    return next((entry for entry in slot._queue if entry.get(RESTORED_SEND_CHOSEN_KEY)), None)


def runs_queued(slot: Any, *, stopped: bool, cards_wait: bool) -> bool:
    """Whether what waits in *slot*'s queue runs as its hold is lifted, by Resume all or by its
    own Continue. Of a queue wholly from disk, a member the pause *stopped* sends its first card,
    unless its *cards_wait* (``crew_pause.cards_wait``), and any member one marked chosen."""
    restored = _queue_is_restored(slot) and _chosen_card(slot) is None
    return bool(slot.queue_depth) and ((stopped and not cards_wait) or not restored)


async def memory_ready_for_drain(state: Any) -> bool:
    """Wait a turn's own grace for memory preparation; ``False`` when it is still not ready.

    While memory prepares, the queue drain parks instead of starting a card, and
    the drain that follows can drop that card as stale with no Continue. Resume
    all and a stopped member's own Continue wait here first, while the pause
    record still owes the member its hand-back, and change nothing when memory
    is still not ready; so the card starts or drops while the hand-back can still
    Continue it.
    """
    from kiro_crew.memory_startup import (
        MemoryStartupUnavailable,
        memory_startup_preparing,
        wait_for_memory_preparation,
    )

    task = getattr(state, "memory_startup_task", None)
    if task is None:
        # Startup publishes the task only after the listener is up: until then a
        # preparing startup refuses every turn, so nothing may be handed back yet.
        return not memory_startup_preparing()
    if task.done():
        return True
    try:
        await wait_for_memory_preparation(task)
    except MemoryStartupUnavailable:
        return False
    return True


async def continues_first(state: Any, slot: Any) -> bool:
    """Whether the turn a pause stopped on *slot* is continued before its queue runs.

    A pause that lands while that turn's retry waits for the old session's teardown
    revokes the retry as any Stop does, so the retry is dropped here: left at the head,
    the drain would drop it and start what queued behind it instead of the stopped turn.
    """
    from kiro_crew.dashboard import chat_runner

    await chat_runner._drop_revoked_replays(state, slot)
    return not _queue_is_restored(slot) and crew_pause.only_automatic_queued(slot)


async def drain_held_queue(state: Any, slot: Any, *, send_restored: bool = False) -> str:
    """Start *slot*'s next queued turn under its lock, as an idle drain does.

    Re-checked under the lock: a send or Continue that started a turn while the
    caller awaited must not get a second runner. With *send_restored* (a member
    the pause stopped), a queue wholly restored from disk (a restart during the
    pause) has its first card marked chosen, as a person's "run this next" does:
    the person's Resume is that choice. An idle drain never sends an unchosen
    restored card, and Continue refuses over one, so without this the stopped
    member would never run again. The mark outlives a drain that parks (memory
    still preparing): the drain that follows sends that card.

    Answers ``"drained"`` (a turn started), ``"held"`` (nothing started; the
    queue waits, a chosen card included) or ``"dropped"`` (the chosen card, or
    every entry, was judged stale and is gone, so nothing will send it).
    """
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.slot_queue_repository import RESTORED_SEND_CHOSEN_KEY

    async with slot._lock:
        if (
            state.get_slot(slot.key) is not slot
            or slot.running
            or slot.linked_turn_running
            or slot._turn_admission_reserved
            or slot.is_closing
            or slot._stop_state != "idle"
        ):
            return "running"
        chosen = None
        if send_restored and _queue_is_restored(slot):
            card = _chosen_card(slot) or slot._queue[0]
            chosen = card.get("id")
            card[RESTORED_SEND_CHOSEN_KEY] = True
        slot._turn_admission_reserved = True
        try:
            started = await chat_handlers._start_next_queued_turn(state, slot)
        finally:
            slot._turn_admission_reserved = False
            # The slot list read the reservation as running; a drain that
            # started nothing has no task to publish the idle slot.
            state.push_slots_update()
    if started:
        return "drained"
    if chosen is not None and not any(e.get("id") == chosen for e in slot._queue or []):
        return "dropped"
    if not slot._queue:
        # Every entry was judged stale and dropped: nothing will start on its own.
        return "dropped"
    return "held"


#: ``_hand_back`` answers that leave nothing owed: the session was continued, its
#: queue drained or kept by its own hold, it had no turn to continue, or it is gone.
_HANDED_BACK = frozenset({"continued", "drained", "held", "idle", "closed"})

#: How long a stopped turn is given to finish tearing down before resume.
_SETTLE_TRIES = 25
_SETTLE_STEP_SECS = 0.2


def rearm_withheld_synthesis(state: Any, slot: Any) -> None:
    """Re-ask a sub-agent synthesis the pause withheld, for an idle session.

    While paused the synthesis stays armed, and the recheck that found it held
    is spent; with no turn to end and nothing queued, nothing else fires it.
    """
    if not getattr(slot, "_pending_synthesis", False) or getattr(
        slot, "_synthesis_inflight", False
    ):
        return
    from kiro_crew.dashboard import chat_runner

    slot._synthesis_rechecks = 0
    chat_runner._arm_synthesis_recheck(state, slot)


_STOPPED_CODE = "stopped_by_person"


def _refuse_stopped(slot: Any) -> None:
    """Continue's last check: a Stop pressed while it was prepared wins."""
    from kiro_crew.dashboard.chat_handlers import SlotContinueRefusal

    if crew_pause.stop_pressed(slot):
        raise SlotContinueRefusal("the turn was stopped", _STOPPED_CODE)


async def _hand_back(
    state: Any,
    key: str,
    *,
    stopped: bool = True,
    started: int | None = None,
    again: bool = True,
) -> str:
    """Continue *key* as its own Continue button would; drain its queue if one waits.

    A key the pause did not stop (*stopped* False: the root when it was idle, a
    member that was idle or waiting on the person) only has its held queue
    drained: it gets no Continue it never had a turn for. A queue restored from
    disk is never drained on its own, so a stopped turn is continued over it, as
    the Continue button does. *started* is the slot's ``_turns_started`` read
    before the hold lifted: a turn this slot started since carries the thread
    on, so it gets no Continue and is not held again while it runs. A dispatch
    that ends before its turn starts does not count.

    The stopped turn goes before a queue that holds nothing a person sent; those
    entries follow it. A person's queued words run first and carry the thread on. A
    person's Stop on the session meanwhile ends the obligation, as if the pause had
    not stopped it. *again*: a turn the agent starts after the short wait, which is
    cancelled (``turn_dispatch_gates``), is waited for too, once.
    """
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.state import load_window_off_loop

    slot, cards_wait = state.get_slot(key), crew_pause.cards_wait(key)
    if slot is None:
        return "closed"
    # A stopped turn may still be tearing down: give it a short while to settle,
    # so its continuation is not lost to a "still running" reading.
    for _ in range(_SETTLE_TRIES if stopped else 0):
        if not (slot.running or slot.linked_turn_running):
            break
        await asyncio.sleep(_SETTLE_STEP_SECS)
    if stopped and crew_pause.stop_pressed(slot):
        if slot.running or slot.linked_turn_running:
            return "idle"  # its own end drains the queue
        stopped = False
    if started is not None and slot._turns_started != started:
        return "drained"
    if slot.running or slot.linked_turn_running:
        return "running"
    # A restored tab loads its window off the loop before anything reads it.
    try:
        await load_window_off_loop(slot)
    except Exception:
        logger.warning("crew resume: window of %s could not be loaded", key, exc_info=True)
        return "history_unavailable"
    if state.get_slot(key) is not slot:
        return "closed"
    try:
        continue_first = stopped and await continues_first(state, slot)
        if runs_queued(slot, stopped=stopped, cards_wait=cards_wait) and not continue_first:
            # What the person queued while paused runs first; it carries the thread on.
            outcome = await drain_held_queue(state, slot, send_restored=stopped)
            if outcome == "running" and again and crew_pause.resume_owes(slot):
                return await _hand_back(state, key, started=started, again=False)
            if outcome != "dropped":
                return outcome
            # The restored card was stale and is gone: the stopped turn is
            # still owed, so Continue it (or stay paused when that is refused).
        if not stopped:
            rearm_withheld_synthesis(state, slot)
            return "idle"
        await chat_handlers.continue_slot_turn(
            state,
            slot,
            directive_user_origin=True,
            allow_restored_queue=True,
            past_automatic_queue=True,
            before_dispatch=partial(_refuse_stopped, slot),
        )
        return "continued"
    except chat_handlers.SlotContinueRefusal as exc:
        if exc.code == _STOPPED_CODE:
            return await _hand_back(state, key, stopped=False)
        if exc.code in ("slot_running", "slot_stopping") and again and crew_pause.resume_owes(slot):
            return await _hand_back(state, key, started=started, again=False)
        return exc.code
    except Exception:
        logger.warning("crew resume: continue failed for %s", key, exc_info=True)
        return "error"


async def api_crew_resume(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/crew-workers/resume -- continue what the pause stopped.

    Answers for a paused root whose tab is closed too, so a pause can always be
    lifted: the record is dropped and only what is still open is handed back.
    """
    refused = await _gate(request, "crew_mode.resume")
    if refused is not None:
        return refused
    root = request.match_info.get("slot", "")
    async with _ROOT_LOCKS.hold(root):
        await crew_pause.ensure_loaded()
        held = crew_pause.record(root)
        if held is None:
            return await _resume(request)  # not paused: answered there, marking nothing
        # A Bot's job wake meanwhile is cancelled, as while paused (``turn_dispatch_gates``).
        try:
            with crew_pause.resuming_root(root):
                return await _resume(request)
        finally:
            # After the mark, which holds them, and however the Resume ended.
            _flush_bot_wakes(request.app["state"], root)
            _drain_waiting(request.app["state"], {root, *held["tree"], *held["stopped"]})


async def _resume(request: web.Request) -> web.Response:
    state = request.app["state"]
    root = request.match_info.get("slot", "")
    await crew_pause.ensure_loaded()
    kind, _root_row = _live_root(await _stamped_rows(state), root)
    held = crew_pause.record(root)
    if kind not in _PAUSABLE_KINDS and held is None:
        return _not_root()
    still = "the work of the ended credential is still being stopped; try again in a moment"
    if remote_woken.ending(root):
        return _bad("still_stopping", still, status=503)
    owed = set((held or {}).get("stopped") or []) - set((held or {}).get("ended") or [])
    if owed and not await memory_ready_for_drain(state):
        # An owed member's card would only park: the pause stays as it is.
        return _bad("memory_preparing", "memory is still being prepared; try again", status=503)
    # Read while the hold stands: once it lifts, a stopped turn's own tail may
    # start the next turn before its hand-back looks. Every session the hold
    # covers is read, not just those stopped so far: a held turn reaching the
    # pause gate before the record drops joins ``stopped`` after this read.
    held_keys = {root}.union(*((held or {}).get(f) or [] for f in ("tree", "held", "stopped")))
    started = {
        key: slot._turns_started for key in held_keys if (slot := state.get_slot(key)) is not None
    }
    # A person's queued words will run in place of a stopped turn's Continue: mark them
    # while the hold still stands, so their turn is told what the pause cut.
    for key in owed:
        pause_cut_note.mark(state.get_slot(key))
    if (held or {}).get("owner_only") and not await remote_woken.clear(state, root):
        return _bad("still_stopping", still, status=503)

    async def drop() -> dict[str, Any] | None:
        try:
            return await asyncio.to_thread(crew_pause.resume, root)
        finally:
            if (held or {}).get("owner_only"):  # here, so a route that is cut does it too
                await remote_woken.clear_again(state, root, held or {})

    dropping, cut = asyncio.ensure_future(drop()), False
    try:
        record = await run_to_completion(dropping)
    except asyncio.CancelledError:
        record, cut = dropping.result(), True  # what it owes is held again below
    if record is None:
        return _bad("not_paused", "this crew is not paused", status=409)
    # Every session the record held or stopped that still has a tab, read from
    # the record itself: after a restart with the root's tab closed, or once a
    # member left the tree, the live stamps do not name them, and their held
    # queues must still drain.
    named = set(record.get("stopped") or [])
    stopped = named - set(record.get("ended") or [])  # a person stopped those since
    keys = sorted(
        key
        for key in set(record.get("tree") or []) | named
        if key != root and state.get_slot(key) is not None
    )
    done: set[str] = set()

    async def _hand_back_one(key: str) -> str:
        outcome = await _hand_back(
            state, key, stopped=key in stopped, started=started.get(key) if key in stopped else None
        )
        if outcome in _HANDED_BACK:
            done.add(key)
            if key in stopped:
                # Stored as handed back at once: a restart now does not continue it twice.
                await drained_to_thread(crew_pause.forget_resuming, [key])
        return outcome

    try:
        if cut:
            raise asyncio.CancelledError
        outcomes = await _each_to_its_end(_hand_back_one(key) for key in [root, *keys])
    finally:
        # A stopped turn not handed back (still tearing down after the wait, its
        # Continue refused, or the route unwound first) is held again on its own,
        # in the same write that ends this Resume, so the next Resume all
        # continues it instead of losing it. Shielded: a second cancel must not
        # leave the gate ending these turns with nobody to continue them.
        # Not one whose next turn started meanwhile: that turn carries the thread on.
        slots = {key: slot for key in started if (slot := state.get_slot(key)) is not None}
        ran = {key for key, slot in slots.items() if slot._turns_started != started[key]}
        owing = stopped - done - ran

        async def hold_again() -> bool:
            while True:
                # Every write stores the whole state, so this last one decides what the
                # file holds, whatever the per-member writes above answered.
                stored = await asyncio.to_thread(
                    partial(
                        crew_pause.forget_resuming,
                        sorted(stopped),
                        root=root,
                        pending=[k for k in keys if k in owing],
                        root_pending=root in owing,
                        memory_only=record.get("memory_only") or [],
                    )
                )
                # A turn that passed the gate during that write is not owed: again without it.
                late = {k for k in owing & slots.keys() if slots[k]._turns_started != started[k]}
                if not late:
                    return stored
                try:
                    again = await asyncio.to_thread(crew_pause.resume, root)
                except OSError:
                    return False  # held as written; the next Resume all lifts it
                owing.difference_update(late, (again or {}).get("ended") or [])

        saved = await run_to_completion(hold_again())  # all under the lock: a new pause stands
        root_pending, pending = root in owing, [k for k in keys if k in owing]
    # A refusal is reported as ``failed``.
    failed = [
        k
        for k, o in zip([root, *keys], outcomes, strict=True)
        if o not in _HANDED_BACK and o != "running" and k in owing
    ]
    state.push_slots_update()
    _audit(root, "resume", f"handed_back={len(keys)} pending={len(pending)} saved={saved}")
    if not saved:
        # The crew runs again in memory; the file still owes its stopped members
        # until a later write stores this, so a restart before that holds them
        # again and the next Resume all can continue one a second time.
        return _bad(
            "pause_file_unsaved",
            "the crew resumed, but its pause file could not be saved; the next change retries it",
            status=500,
        )
    return web.json_response(
        {
            "ok": True,
            "paused": bool(pending or root_pending),
            "root": outcomes[0],
            "resumed": dict(zip(keys, outcomes[1:], strict=True)),
            "failed": failed,
        }
    )


def _drain_waiting(state: Any, keys: set[str]) -> None:
    """Start what waited in the queue of *keys* for the Resume that just ended.

    A session whose stopped turn was continued drains at that turn's end. One whose
    turn ended before the Resume did, or was stopped by a person, has no turn end left
    to do it. The drain re-asks every hold, so a session paused again keeps its queue.
    A sub-agent summary that turn's end held back is asked for again too.
    """
    for key in keys:
        slot = state.get_slot(key)
        if slot is None or slot.running or slot.linked_turn_running:
            continue
        task = asyncio.ensure_future(_start_waiting(state, slot))
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)


async def _start_waiting(state: Any, slot: Any) -> None:
    if not _queue_is_restored(slot) and crew_pause.only_automatic_queued(slot):
        if await drain_held_queue(state, slot) == "drained":
            return
    if not crew_pause.holds_slot(slot):
        rearm_withheld_synthesis(state, slot)


def _flush_bot_wakes(state: Any, root: str) -> None:
    """Deliver what waited for a Bot's thread while it was paused or resumed (worker
    reports, app and program wakes).

    A thread the Resume continued delivers them at that turn's end anyway; an
    idle one has no turn end to wait for, so its flush is scheduled here.
    """
    slot = state.get_slot(root)
    if slot is None:
        return
    from kiro_crew.dashboard import mate_limited_reports, mate_thread_wakes

    if mate_thread_wakes.is_crewmate_thread(slot):
        # A person's Resume asks, as a turn end does, for a batch a usage limit held.
        mate_limited_reports.ask_flush(state, root, slot)
        mate_thread_wakes.schedule_flush(state, root)


def pause_view(root: str) -> dict[str, Any] | None:
    """What the worker list says about *root*'s pause, or ``None``.

    ``{stopped, paused_at, root_released}``. ``stopped`` names the workers only:
    the Board counts them, and the main chat's notice counts the same set.
    ``root_released``: the root runs again while the record still holds a worker
    (``crew_pause.root_paused`` is False). BLOCKING: the worker list calls it
    off-loop, so it may read the pause file when the startup preload has not yet.
    """
    crew_pause.load()
    rec = crew_pause.record(root)
    if rec is None:
        return None
    stopped = [k for k in rec.get("stopped") or [] if k != root]
    return {
        "stopped": stopped,
        "paused_at": rec.get("paused_at") or "",
        "root_released": bool(rec.get("root_released")),
    }


def _audit(root: str, action: str, detail: str) -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"dashboard:{root}",
            operation=f"crew_mode.{action}",
            outcome="ok",
            source="dashboard",
            resources=detail,
        )
    except Exception:
        logger.debug("crew %s: audit failed", action, exc_info=True)
