"""What the gateway tells a pull request watch on MCP events (``events.pr_watch``).

Three things only the gateway knows: when the turn a watch's wake started begins and
ends, with its tokens; when a tool approval in a watch's chat goes unanswered and when a
person is back; and how to tell the owner that a watch stopped or is held. The first
comes from the dashboard's turn observer (``chat_turn.turn_marker.register_turn_observer``):
a turn opened by a row that took the wake's inbox delivery is the wake's turn, and one
turn may take the wakes of several watches. The stop notice is the monitor loop's own
(``nudge_wiring._notify_nudge_expired``), given the watch's ``MonitorState`` as a
structured monitor's.

A turn's end not yet stored on its row is also written to the file :data:`ENDS_FILE`
beside ``events.db``, so a restart before the row stores it replays it at the next
:func:`bind`. A replayed end its row already stored changes nothing: the row's flight
is gone, so the end is answered as no wake of that row's.

A turn that landed (the branch of ``chat_turn.stop_recovery`` that calls the loop's
``notify_cycle_landed``) leaves a mark for its conversation (:func:`landed`): every gated
row that wakes it starts its failure streaks again. Each conversation keeps its turn ends
and marks in one list, in the order they happened (:data:`_FACTS`), applied strictly in
that order and only up to the first one that cannot be stored yet. The list is kept in
the same file, in that order, so a restart replays it as it was.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.events.mcp_source import ID_PREFIX
from kiro_crew.events.mcp_watch_rows import SourceClosed, last_seq, next_seq

if TYPE_CHECKING:
    from kiro_crew.events.mcp_source import McpSource

#: Hex digits of a row id after its prefix (``mcp_source.row_id_of``).
ID_DIGITS = 12

logger = logging.getLogger(__name__)


def _inbox_of(slot: Any) -> str:
    from kiro_crew.scheduling.chat_wakes import conversation_of

    chat = conversation_of(slot)
    return chat.inbox if chat is not None else ""


def _delivered(row: "dict[str, Any] | None") -> tuple[str, ...]:
    from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY

    meta = row.get("meta") if isinstance(row, dict) else None
    found = meta.get(DELIVERY_ID_META_KEY) if isinstance(meta, dict) else None
    if isinstance(found, str):
        return (found,)
    if isinstance(found, list):
        return tuple(str(item) for item in found)
    return ()


#: Slot keys whose running watch wake turn had a tool approval go unanswered (told by
#: the two places that tell a monitor loop, ``chat_turn.permission_prompt`` and
#: ``chat_turn.approval_defer``), until a person answers it or that turn ends: a typed
#: watch's turn then ends as an approval stall, as a structured monitor's does. In
#: memory: a restart mid-turn ends the turn before it can report, and its watch stops at
#: the completion deadline.
_STALLED: set[str] = set()
#: Slot keys a gated watch row may be held for (``pr_watch_gated.hold``): added when a
#: hold is asked or read at :func:`bind`, and dropped only once a release of that chat is
#: stored. A person's sign in such a chat releases it. Until :data:`_HELD_READ` says the
#: store was read, every chat counts as maybe held.
_HELD: set[str] = set()
#: ``read`` once :func:`bind` read which chats are held, in this process.
_HELD_READ: dict[str, bool] = {}
#: The latest hold (True) or release (False) asked for each chat and not stored yet:
#: tried again after a failed write, and at the next :func:`bind` when no source was
#: bound. Kept apart from :data:`_HELD`, which says only what the store may hold.
_WANTED: dict[str, bool] = {}
#: The last hold, release or note check scheduled: the next waits for it, in order.
_HOLDING: "list[asyncio.Future[None]]" = []
#: Tells a held watch's owner (:func:`held_notice`), given at :func:`bind`.
_HELD_NOTICE: "list[Callable[[str, Optional[dict[str, Any]], bool], None]]" = []


def approval_stalled(slot_key: str) -> None:
    """An approval in *slot_key* went unanswered: a typed watch's wake turn running there
    ends as an approval stall, and every gated watch row of that chat is held, as
    ``timers.notify_approval_stalled`` holds a gated loop whatever turn the slot ran."""
    if any(key == slot_key for key, _ in _RUNNING):
        _STALLED.add(slot_key)
    if slot_key:
        _WANTED[slot_key] = True
        _HELD.add(slot_key)
        _hold_soon(slot_key, True)


def approval_answered(slot_key: str) -> None:
    """A person answered the held approval in *slot_key*: no stall, as the monitor loop
    reads its released hold (``release_approval_hold_for``), and a gated row held there
    resumes."""
    _STALLED.discard(slot_key)
    _release_soon(slot_key)


def released_by_hand(slot_key: str, *, complete: bool) -> None:
    """A person's Run now released *slot_key*'s held watches itself (``EventBridge.fire_now``).
    Once that release is stored in full, no hold is wanted there; until then it stays
    wanted, and the release is tried again as a person's answer tries it. The chat's
    waiting note goes once none is held."""
    _STALLED.discard(slot_key)
    if complete:
        _WANTED.pop(slot_key, None)
        _HELD.discard(slot_key)
    else:
        _WANTED[slot_key] = False
        _hold_soon(slot_key, False)
    _withdraw_soon(slot_key)


def _release_soon(slot_key: str) -> None:
    if slot_key and (slot_key in _HELD or not _HELD_READ.get("read")):
        _WANTED[slot_key] = False
        _hold_soon(slot_key, False)


def _hold_soon(slot_key: str, hold: bool, attempt: int = 0) -> None:
    """Hold or release *slot_key*'s gated rows through the bound source, after the last
    one scheduled. The intent stays in :data:`_WANTED` until the store has it. With no
    source bound (MCP event subscriptions off, or one starting or closing) nothing is
    scheduled or logged: the next :func:`bind` replays it. A bound source's failed write
    is tried again after :data:`RETRY_SECS`; still owed after that, it waits for the next
    sign or bind."""
    if not _SOURCE:
        return

    async def run() -> None:
        if _WANTED.get(slot_key) is not hold or not _SOURCE:
            return  # Stored already, replaced by a later one, or left for the next bind.
        try:
            changed, complete = await _SOURCE[0].hold_watches(slot_key, hold=hold)
        except SourceClosed:
            return  # Closed under the write: the intent waits for the next bind.
        if hold:
            for row in changed:
                _tell(slot_key, row, True)
        if complete and _WANTED.get(slot_key) is hold:
            del _WANTED[slot_key]
            if not hold:
                _HELD.discard(slot_key)
        if changed and not hold:
            _withdraw_soon(slot_key)
        if not complete:
            raise OSError("a watch of the chat was not held or released")

    def again() -> None:
        _hold_soon(slot_key, hold, attempt + 1)

    _chain(
        run,
        f"the watches of {slot_key} were not {'held' if hold else 'released'} yet",
        again if attempt < len(RETRY_SECS) else None,
        attempt,
    )


def _chain(
    work: Callable[[], Any], failed: str, again: Optional[Callable[[], None]], attempt: int
) -> None:
    """Run *work* after the hold, release or note check scheduled last, in order. A
    failure is logged as *failed*, and *again* runs after ``RETRY_SECS[attempt]``."""
    before = _HOLDING[0] if _HOLDING else None

    async def run() -> None:
        if before is not None and not before.done():
            await asyncio.wait({before})
        await work()

    def done(task: "asyncio.Future[None]") -> None:
        if task.cancelled() or task.exception() is None:
            return
        logger.warning("events: %s", failed, exc_info=task.exception())
        if again is not None:
            asyncio.get_running_loop().call_later(RETRY_SECS[attempt], again)

    try:
        task = asyncio.ensure_future(run())
    except RuntimeError:
        return  # No running loop: the intent waits for the next sign or bind.
    task.add_done_callback(done)
    _HOLDING[:] = [task]


def _tell(slot_key: str, row: Optional[dict[str, Any]], held: bool) -> None:
    for tell in tuple(_HELD_NOTICE):
        tell(slot_key, row, held)


def _withdraw_soon(slot_key: str, attempt: int = 0) -> None:
    """Read the chat's waiting note once no live gated row there is held, in order after
    what was scheduled before. Only this process's watches' note: a held loop in the chat
    keeps its own. A failed read of the held chats is tried again on a bound source."""
    if not _SOURCE:
        return

    async def run() -> None:
        if not _SOURCE:
            return
        try:
            held = await _SOURCE[0].held_slots()
        except SourceClosed:
            return
        if slot_key not in held:
            _tell(slot_key, None, False)

    def again() -> None:
        _withdraw_soon(slot_key, attempt + 1)

    _chain(
        run,
        f"the held note of {slot_key} was not read yet",
        again if attempt < len(RETRY_SECS) else None,
        attempt,
    )


async def watch_ended(row: dict[str, Any]) -> None:
    """A gated watch row ended, however it ended: its chat's note goes once no other held
    row needs it."""
    slot_key = str((row.get("state") or {}).get("slot") or "")
    if slot_key:
        _withdraw_soon(slot_key)


async def _read_held(source: "McpSource", attempt: int = 0) -> None:
    """Read which chats a held row waits in. A failed read leaves every chat counting as
    maybe held, and is tried again after :data:`RETRY_SECS`."""
    try:
        _HELD.update(await source.held_slots())
    except Exception:  # noqa: BLE001 - every chat still counts as maybe held
        logger.warning("events: the held watches were not read", exc_info=True)
        if attempt < len(RETRY_SECS):
            asyncio.get_running_loop().call_later(
                RETRY_SECS[attempt],
                lambda: asyncio.ensure_future(_read_held(source, attempt + 1)),
            )
        return
    _HELD_READ["read"] = True


def _totals(slot: Any) -> tuple["int | None", "int | None"]:
    """The chat's billed input and output token totals, or None for one not reported."""
    from kiro_crew.monitoring.completion import _authoritative_token_counts

    return _authoritative_token_counts(getattr(slot, "_billed_usage", None))


#: The source this process's watch turns report to: the one being started or started
#: (:func:`bind`), until it is closed (:func:`unbind`). One observer pair serves it.
_SOURCE: "list[McpSource]" = []
#: ``(slot key, slot object id)`` -> the turn running there that took MCP events: a
#: :func:`_turn` record. Keyed by the slot object too, so a chat closed and opened again
#: under the same key while its old turn is still cancelling keeps both records, and the
#: old turn's end still reaches its row. Its end moves it to :data:`_KEPT`.
_RUNNING: dict[tuple[str, int], dict[str, Any]] = {}
#: Turns that ended with a fact not yet stored on their row. :func:`flush` stores them:
#: when a source is bound, when a turn starts or ends, and on a bounded retry after a
#: failed write. Their ends are also kept in the file :data:`_ENDS` names until stored.
_KEPT: list[dict[str, Any]] = []
#: Seconds before each retry of a failed write; after the last, the next flush trigger.
RETRY_SECS = (5.0, 30.0, 120.0)
_PREFIX = "evt_" + ID_PREFIX
#: The file name of the kept ends, beside ``events.db`` (the HIDDEN ``events`` leaf).
ENDS_FILE = "mcp-watch-turn-ends.jsonl"
#: The longest line read back from it: one kept end, whose wakes are at most one inbox
#: batch's. Every kept end is written, one per line, so no limit drops one.
ENDS_LINE_MAX = 1 << 20
#: The kept ends' file once a source was bound with one, and the paths already read
#: back, once each per process.
_ENDS: list[Path] = []
_ENDS_READ: set[str] = set()
#: The file's writer: ``written`` (what it holds as last written), ``writing`` (a write
#: runs) and ``dirty`` (what it should hold changed meanwhile).
_ENDS_WRITER: dict[str, Any] = {}
#: Each conversation inbox's turn ends (``{"end": turn}``, a :data:`_KEPT` record) and
#: landed marks (``{"landed": number}``, ``next_seq``) not yet stored, in the order they
#: happened. Applied in that order, up to the first that cannot be stored. Two marks with
#: no end between them are one. A mark is kept only while MCP event subscriptions are on,
#: and only for a conversation a live row may wake.
_FACTS: dict[str, list[dict[str, Any]]] = {}


def _wakes_of(delivered: tuple[str, ...]) -> list[tuple[str, str]]:
    """The ``(row id, occurrence)`` of every MCP event among *delivered*: a turn may take
    a watch's wake together with other rows' events."""
    found = []
    for item in delivered:
        if item.startswith(_PREFIX):
            row_id = item[len("evt_") : len("evt_") + len(ID_PREFIX) + ID_DIGITS]
            occurrence = item[len("evt_") + len(row_id) + 1 :]
            if occurrence:
                found.append((row_id, occurrence))
    return found


def _turn(wakes: list[tuple[str, str]], chat: str, billed: Any, slot: Any = None) -> dict[str, Any]:
    """One turn's facts: the wakes it may have taken and still owes a fact (``wakes``),
    those whose row confirmed its start (``taken``) or is asked now (``claiming``), its
    end once it ended, and a claim flag; and the slot and turn generation it runs as, so
    :func:`holds` can tell it still runs."""
    return {
        "wakes": list(wakes),
        "taken": [],
        "claiming": [],
        "chat": chat,
        "billed": billed,
        "slot": slot,
        "generation": getattr(slot, "_turn_in_flight_generation", None),
        "end": None,
        "stored": False,
        "busy": False,
        "idle": asyncio.Event(),
    }


def _reports(turn: dict[str, Any]) -> bool:
    """Whether *turn* may still tell its rows something: it ended and waits to be stored,
    or it runs in its slot as the turn it started as. A running record whose slot has
    moved on to another turn, or has none, is a turn whose end will never be told: the
    slot's in-flight generation is the turn marker's own (``chat_turn.turn_marker``),
    retired only by that turn."""
    if turn["stored"]:
        return False
    if turn["end"] is not None:
        return True
    slot, generation = turn.get("slot"), turn.get("generation")
    if slot is None or not generation:
        return True  # No marker to read: trust the record.
    return bool(getattr(slot, "_turn_in_flight_generation", None) == generation)


def _taken_elsewhere(turn: dict[str, Any], wake: tuple[str, str]) -> bool:
    """Whether another turn of this process took (or is taking) *wake* and may still tell
    its end: a second turn of the same wake neither replaces it nor is charged."""
    return any(
        other is not turn
        and (wake in other["taken"] or wake in other["claiming"])
        and _reports(other)
        for other in (*_RUNNING.values(), *_KEPT)
    )


async def _settle(turn: dict[str, Any]) -> None:
    """Store what *turn* knows and its rows do not: each wake's start, then each one's
    end, every wake on its own, so one row's failure stops no other row's fact. One
    caller at a time holds the claim; a fact told meanwhile is stored before it lets go.
    A closed source raises (``SourceClosed``), so the turn is kept, never dropped; any
    other failure raises once the other wakes were tried, so the caller retries."""
    if turn["busy"] or not _SOURCE or turn["stored"]:
        return
    turn["busy"] = True
    turn["idle"].clear()
    failed: Optional[Exception] = None
    try:
        source, chat = _SOURCE[0], turn["chat"]
        for wake in list(turn["wakes"]):
            if wake in turn["taken"]:
                continue
            if _taken_elsewhere(turn, wake):
                turn["wakes"].remove(wake)
                continue
            turn["claiming"].append(wake)
            try:
                took = await source.watch_turn(wake[0], wake[1], chat, billed=turn["billed"])
            except SourceClosed:
                raise
            except Exception as error:  # noqa: BLE001 - the other wakes still settle
                failed = failed or error
                continue
            finally:
                turn["claiming"].remove(wake)
            if took:
                turn["taken"].append(wake)
            else:
                turn["wakes"].remove(wake)  # Not that row's wake in flight: nothing owed.
        if turn["end"] is not None:
            for wake in list(turn["taken"]):
                try:
                    await source.watch_turn(
                        wake[0], wake[1], chat, ended=turn["end"], seq=turn.get("seq")
                    )
                except SourceClosed:
                    raise
                except Exception as error:  # noqa: BLE001 - the other wakes still settle
                    failed = failed or error
                    continue
                turn["taken"].remove(wake)
                turn["wakes"].remove(wake)
            turn["stored"] = not turn["wakes"]
        if failed is not None:
            raise failed
    finally:
        turn["busy"] = False
        turn["idle"].set()


async def flush(attempt: int = 0, *, wait: bool = False) -> None:
    """Store every kept turn fact through the bound source. A failed write is tried
    again after :data:`RETRY_SECS`, so an idle chat does not wait for its next turn.
    With *wait*, a turn another caller is storing (through an older source) is waited
    for and then stored here."""
    failed = False
    await _save_ends()
    if _SOURCE:
        # Known to the source before any end is stored: a refusal counted meanwhile under
        # a row lock applies the newest first (``WatchRows._wake_refused``).
        for chat, facts in _FACTS.items():
            for fact in facts:
                if "landed" in fact:
                    _SOURCE[0].note_landed(chat, fact["landed"])
    for turn in list(_RUNNING.values()):
        try:
            if wait and turn["busy"]:
                await turn["idle"].wait()
            await _settle(turn)
        except Exception:
            failed = True
            logger.warning("events: a watch's turn fact is not recorded yet", exc_info=True)
    for chat in list(_FACTS):
        try:
            failed = not await _apply_in_order(chat, wait=wait) or failed
        except Exception:
            failed = True
            logger.warning("events: a watch's turn fact is not recorded yet", exc_info=True)
    for key, turn in list(_RUNNING.items()):
        if not turn["wakes"]:
            del _RUNNING[key]
    _KEPT[:] = [turn for turn in _KEPT if turn["wakes"] and not turn["stored"]]
    await _save_ends()
    if failed and attempt < len(RETRY_SECS):
        asyncio.get_running_loop().call_later(RETRY_SECS[attempt], _flush_soon, attempt + 1)


def _flush_soon(attempt: int = 0) -> None:
    asyncio.ensure_future(flush(attempt)).add_done_callback(_logged)


async def admitted(slot: Any, row: "dict[str, Any] | None") -> None:
    """A turn starts: when it took a watch's wake, that watch is told, by its row. With
    no source bound, the turn is kept and told to the next one.

    The turn never waits for the kept-ends file: a turn that took no wake waits for
    nothing here, and a wake turn waits only for its own start to be stored on its rows,
    as before. Everything else (other kept facts, the file) is the background flush's,
    which keeps their order."""
    key = str(getattr(slot, "key", ""))
    _STALLED.discard(key)
    slot._last_turn_cause = ""  # This turn tells its own cause, if any, as it ends.
    # A new turn in the chat means no prompt is open now: a held row resumes, as a loop's
    # hold ends when any turn starts in its slot (``turn_entry``).
    _release_soon(key)
    wakes = _wakes_of(_delivered(row))
    chat = _inbox_of(slot) if wakes else ""
    if chat:
        # The chat's billed totals before this turn: its end charges the difference.
        # An accumulator nothing has billed into yet (a restored slot's) starts at zero.
        billed: tuple["int | None", "int | None"] = (
            (0, 0) if getattr(slot, "_billed_usage", None) is None else _totals(slot)
        )
        turn = _turn(wakes, chat, billed, slot)
        _RUNNING[(key, id(slot))] = turn
        try:
            await _settle(turn)
        except SourceClosed:
            pass  # Kept: the next bind stores it.
        except Exception:  # noqa: BLE001 - the background flush stores it again
            logger.warning("events: a watch's turn start is not recorded yet", exc_info=True)
    _flush_soon()


def retired(slot: Any) -> None:
    """A turn ended: only the wake it took is settled, kept until its row stored it."""
    from kiro_crew.monitoring.completion import disposition_for_stop_reason
    from kiro_crew.monitoring.models import MonitorActionDisposition

    key = str(getattr(slot, "key", ""))
    turn = _RUNNING.pop((key, id(slot)), None)
    stalled = key in _STALLED
    _STALLED.discard(key)
    if turn is None:
        return
    disposition = disposition_for_stop_reason(str(getattr(slot, "_last_stop_reason", "")))
    if stalled:
        # An approval of this turn went unanswered, as a monitor loop's hold reads it.
        disposition = MonitorActionDisposition.APPROVAL_STALL
    turn["end"] = (disposition, *_totals(slot), str(getattr(slot, "_last_turn_cause", "") or ""))
    turn["seq"] = next_seq()
    _ENDED[(key, id(slot))] = (turn["chat"], list(turn["wakes"]))
    _KEPT.append(turn)
    _FACTS.setdefault(turn["chat"], []).append({"end": turn})
    _flush_soon()


#: ``(slot key, slot object id)`` -> the chat and the wakes of the watch turn that just
#: ended there, until its tail tells what the turn did (:func:`turn_facts`).
_ENDED: dict[tuple[str, int], tuple[str, list[tuple[str, str]]]] = {}


def turn_facts(
    slot: Any,
    *,
    landed: bool,
    tool_calls: Optional[int] = None,
    tool_identities: object = None,
    reply_text: Optional[str] = None,
    reply_flushed: bool = False,
    nudge_turn: bool = False,
) -> None:
    """A turn's tail tells what it did, the facts the loop's judge label reads
    (``timers.notify_turn_complete``): when the turn that just ended took a gated watch's
    wake and landed, each such row labels its judge delivery, as the loop labels its own
    landed cycle. Best effort, as the loop's detached label is: a label not stored is
    missing, never put on another delivery. One turn's facts are the turn's, so a turn
    that took two watches' wakes gives both the same reading. *nudge_turn* is the loop's
    own and is not read."""
    ended = _ENDED.pop((str(getattr(slot, "key", "")), id(slot)), None)
    if ended is None or not landed or not _SOURCE:
        return
    from kiro_crew import autonudge_judge as judge

    acted, calls, reply_chars, names_known = judge.owner_action_reading(
        tool_calls, reply_text, reply_flushed=reply_flushed, tool_identities=tool_identities
    )
    chat, wakes = ended
    for row_id, occurrence in wakes:
        label = _SOURCE[0].watch_label(
            row_id,
            occurrence,
            chat,
            acted=acted,
            tool_calls=calls,
            reply_chars=reply_chars,
            tool_names_known=names_known,
        )
        asyncio.ensure_future(label).add_done_callback(_logged)


#: The longest a landed turn waits for its mark to be in :data:`ENDS_FILE`: past it the
#: turn goes on, the mark is kept in memory and written by the next flush, and a kill
#: before that write loses it (the watch may then stop one failure sooner).
LANDED_WRITE_SECS = 2.0


async def landed(slot: Any) -> None:
    """A turn landed in *slot*: called from the branch of
    ``chat_turn.stop_recovery._turn_persist_and_settle`` that tells the loop
    (``notify_cycle_landed``), which a turn left for a retry or a recovery does not reach.
    Any landed turn counts, a person's too. Its conversation's gated rows clear their
    failure streaks before they count a later fact. Kept only while MCP event
    subscriptions are on, and only for a conversation a live row may wake.

    When a live row wakes the conversation, the turn waits for the mark to be in
    :data:`ENDS_FILE`, at most :data:`LANDED_WRITE_SECS`; that write never waits for a row
    lock or a row write, which the next flush makes. A failed or late write is logged and
    never fails the turn."""
    if not _events_on():
        return
    chat = _inbox_of(slot)
    if not chat or (_SOURCE and _SOURCE[0].wakes(chat) is False):
        return
    seq = next_seq()
    facts = _FACTS.setdefault(chat, [])
    if facts and "landed" in facts[-1]:
        # No end between the two: they are one. A new entry, not the old one changed, so
        # a flush still applying the old one does not take this one away with it.
        facts[-1] = {"landed": seq}
    else:
        facts.append({"landed": seq})
    if _SOURCE:
        _SOURCE[0].note_landed(chat, seq)
    try:
        _flush_soon()
    except RuntimeError:
        return  # No running loop: the next flush applies it.
    if not (_SOURCE and _SOURCE[0].wakes(chat) and _ENDS):
        return
    try:
        if not await asyncio.wait_for(_journal_holds(seq), LANDED_WRITE_SECS):
            logger.warning("events: a landed turn's mark was not saved; the next flush saves it")
    except asyncio.TimeoutError:
        logger.warning(
            "events: a landed turn's mark was not saved within %.0f s; the next flush saves it",
            LANDED_WRITE_SECS,
        )
    except Exception:  # noqa: BLE001 - the mark is kept; only its write is late
        logger.warning("events: a landed turn's mark was not saved", exc_info=True)


async def _journal_holds(seq: int) -> bool:
    """Wait until a write of :data:`ENDS_FILE` taken after fact *seq* was told has landed
    (it holds the fact, or the fact was stored on its rows first). False when that write
    failed. Cancelling this wait never cancels the write (:func:`_save_ends`)."""
    if _ENDS_WRITER.get("through", 0) < seq:
        await _save_ends()  # Runs the writer until nothing new is left, the fact included.
    return bool(_ENDS_WRITER.get("through", 0) >= seq)


#: The broker's own reading of the Developer switch, given at :func:`bind`
#: (``mcp_subscription_switches.config_in_force``).
_EVENTS_ON: "list[Callable[[], bool]]" = []


def _events_on() -> bool:
    """Whether MCP event subscriptions are on in the config the gateway runs with now, as
    the broker reads it (given at :func:`bind`, with its fall back to the boot config).
    Before the first bind, the in-memory snapshot (off when none is loaded)."""
    if _EVENTS_ON:
        try:
            return bool(_EVENTS_ON[0]())
        except Exception:  # noqa: BLE001 - unreadable: kept, as when on
            logger.debug("events: the subscription switch was not read", exc_info=True)
            return True
    from kiro_crew.config import live

    subscriptions = getattr(
        getattr(live.snapshot(), "mcp_gateway", None), "event_subscriptions", None
    )
    return bool(getattr(subscriptions, "enabled", False))


async def drain() -> set[str]:
    """Store every kept turn fact in order through the bound source, now that it has read
    its rows (``WatchRows.journal``): the conversations whose facts are not all stored
    yet."""
    await flush(wait=True)
    return {chat for chat, facts in _FACTS.items() if facts}


async def _apply_in_order(chat: str, *, wait: bool) -> bool:
    """Store *chat*'s facts (:data:`_FACTS`) in order, each gone once stored, up to the
    first that cannot be stored now: a turn end whose row did not take it yet, or a mark
    the bound source cannot apply yet. False when one failed, so the flush retries; a
    failed write raises."""
    facts = _FACTS.get(chat, [])
    source = _SOURCE[0] if _SOURCE else None
    while facts:
        fact = facts[0]
        turn = fact.get("end")
        if turn is not None:
            if wait and turn["busy"]:
                await turn["idle"].wait()
            await _settle(turn)
            if not turn["stored"]:
                return source is None or turn["busy"]  # Unbound, or another caller stores it.
        elif source is None:
            return True  # The next bind applies it.
        elif source.wakes(chat) is False:
            source.forget_landed(chat)  # No live row wakes the conversation now.
        elif not await source.clear_streaks(chat, fact["landed"]):
            return False  # Its rows are not all read yet: applied again after.
        if facts and facts[0] is fact:
            facts.pop(0)  # Another flush walking the same list may have taken it already.
    if _FACTS.get(chat) is facts and not facts:
        del _FACTS[chat]
    return True


def holds(row_id: str, occurrence: str) -> bool:
    """Whether the turn that took watch row *row_id*'s wake *occurrence* may still report
    (:func:`_reports`). ``False`` once no such turn is known here, so the row stops waiting
    for it."""
    wake = (row_id, occurrence)
    return any(wake in turn["wakes"] and _reports(turn) for turn in (*_KEPT, *_RUNNING.values()))


async def bind(
    source: "McpSource",
    ends: Optional[Path] = None,
    held: "Optional[Callable[[str, Optional[dict[str, Any]], bool], None]]" = None,
    events_on: "Optional[Callable[[], bool]]" = None,
) -> None:
    """Report watch turns to *source* from now on, and store through it what turns told
    while none was bound, the ends an earlier process kept in the file *ends* among them:
    awaited before it starts, and again once it has read its rows and before they poll or
    send (``WatchRows.journal``). *held* tells a held watch's owner
    (:func:`held_notice`); *events_on* reads the subscription switch as the broker does."""
    from kiro_crew.dashboard.chat_runner import register_turn_observer

    _SOURCE[:] = [source]
    source.journal(drain)
    # The auto-nudge service answers for this source's watch rows from now on: the
    # popover and the monitor tools see and change them (``event_bridge``).
    from kiro_crew.autonudge import get_instance
    from kiro_crew.autonudge_service import event_bridge

    await event_bridge.bind(get_instance(), source)
    if events_on is not None:
        _EVENTS_ON[:] = [events_on]
    if held is not None:
        _HELD_NOTICE[:] = [held]
    if ends is not None:
        _ENDS[:] = [ends]
        if str(ends) not in _ENDS_READ:
            _ENDS_READ.add(str(ends))
            marks: list[tuple[str, int]] = []
            turns = await asyncio.to_thread(_read_ends, ends, marks)
            read = _ordered(turns, marks)
            _KEPT.extend(turns)
            for chat, facts in read.items():
                # What an earlier process kept happened before anything of this one: put
                # in front, in place, so a flush walking the list keeps walking it.
                listed = _FACTS.setdefault(chat, [])
                if facts and listed and "landed" in facts[-1] and "landed" in listed[0]:
                    facts = facts[:-1]  # Two marks with no end between: the newer stays.
                listed[:0] = facts
            # What the file holds now, so a fact of this process not in it yet is written.
            _ENDS_WRITER["written"] = _records(read)
    register_turn_observer(admitted, retired)
    await _read_held(source)
    for slot_key, hold in sorted(_WANTED.items()):
        _hold_soon(slot_key, hold)
    await flush(wait=True)


def _record(turn: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The kept end of *turn* as the file holds it, or None when it has none to keep."""
    if turn["end"] is None or turn["stored"] or not turn["wakes"]:
        return None
    disposition, input_total, output_total, cause = (*turn["end"], "")[:4]
    # The cause is a field of its own, so an older reader of three totals still reads it.
    return {
        "chat": turn["chat"],
        "billed": list(turn["billed"]),
        "wakes": [list(wake) for wake in turn["wakes"]],
        "taken": [list(wake) for wake in turn["taken"]],
        "end": [disposition.value, input_total, output_total],
        "cause": cause,
    }


def _ordered(turns: list[dict[str, Any]], marks: list[tuple[str, int]]) -> dict[str, list]:
    """Read-back turns and marks as each conversation's facts, in the order of their
    numbers."""
    facts: dict[str, list[dict[str, Any]]] = {}
    items: list[tuple[int, str, dict[str, Any]]] = [
        (turn["seq"], turn["chat"], {"end": turn}) for turn in turns
    ]
    items += [(seq, chat, {"landed": seq}) for chat, seq in marks]
    for _, chat, fact in sorted(items, key=lambda item: item[0]):
        facts[chat] = _joined(facts.get(chat, []), [fact])
    return facts


def _joined(first: list[dict[str, Any]], then: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*first* then *then*; a mark that meets a mark with no end between is one."""
    if first and then and "landed" in first[-1] and "landed" in then[0]:
        return [*first[:-1], *then]
    return [*first, *then]


def _records(facts: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Every conversation's facts as the file holds them, in the order of their numbers,
    so a restart reads them back in the order they happened."""
    kept = []
    for chat, listed in facts.items():
        for fact in listed:
            if "landed" in fact:
                kept.append((fact["landed"], {"landed": chat}))
            elif (record := _record(fact["end"])) is not None:
                kept.append((fact["end"].get("seq", 0), record))
    return [record for _, record in sorted(kept, key=lambda item: item[0])]


def _ends_now() -> list[dict[str, Any]]:
    return _records(_FACTS)


async def _save_ends() -> None:
    """Write the kept ends to their file when they changed, off the event loop, one write
    at a time; a change made while one runs is written by it next. The writes run in a
    task of their own, which the caller waits for shielded: a caller cancelled or timed
    out (a landed turn's bounded wait) never cuts a write short, so no second write can
    start beside one still running and land before it. A failed write is logged: the ends
    are still kept here, and the next change writes again."""
    if not _ENDS:
        return
    _ENDS_WRITER["dirty"] = True
    task = _ENDS_WRITER.get("task")
    if task is None or task.done():
        task = _ENDS_WRITER["task"] = asyncio.ensure_future(_write_while_dirty())
    await asyncio.shield(task)


async def _write_while_dirty() -> None:
    """The one writer of :data:`ENDS_FILE` (:func:`_save_ends`)."""
    while _ENDS_WRITER.pop("dirty", False):
        # Every fact told up to now is in what is taken here, or stored already.
        taken, records = last_seq(), _ends_now()
        if records != _ENDS_WRITER.get("written", []):
            try:
                await asyncio.to_thread(_write_ends, _ENDS[0], records)
            except Exception:  # noqa: BLE001 - kept in memory; the next change writes again
                logger.warning("events: a watch's kept turn end was not saved", exc_info=True)
                continue
            _ENDS_WRITER["written"] = records
        # The file holds every fact numbered up to *taken* (``landed`` waits on it).
        _ENDS_WRITER["through"] = max(_ENDS_WRITER.get("through", 0), taken)


def _write_ends(path: Path, records: list[dict[str, Any]]) -> None:
    from kiro_crew.atomic_write import atomic_write

    path.parent.mkdir(parents=True, exist_ok=True)
    lines = "".join(json.dumps(record) + "\n" for record in records)
    atomic_write(path, lines, restrict_to_owner=True)


def _read_ends(path: Path, landed: Optional[list[tuple[str, int]]] = None) -> list[dict[str, Any]]:
    """The turns of the ends kept in *path*, one per line, each numbered in the file's
    order below every number of this process (``next_seq`` starts at 1): what an earlier
    process kept happened first. A landed mark's line goes to *landed* as
    ``(conversation, number)``.
    A missing or unreadable file reads as nothing, and so does a line that is torn,
    longer than :data:`ENDS_LINE_MAX` or not of the written shape: logged and passed
    over, each line on its own, and the next write replaces the file."""
    from kiro_crew.monitoring.models import MonitorActionDisposition

    found, skipped = [], 0
    try:
        with open(path, "rb") as kept:
            for line in kept:
                try:
                    if len(line) > ENDS_LINE_MAX:
                        raise ValueError("too long")
                    found.append(json.loads(line))
                except ValueError:
                    skipped += 1
    except FileNotFoundError:
        return []
    except OSError as error:
        logger.warning("events: the kept watch turn ends in %s were not read: %s", path, error)
        return []
    turns = []
    order = itertools.count(-len(found))
    for record in found:
        seq = next(order)
        if isinstance(record, dict) and isinstance(record.get("landed"), str):
            if record["landed"] and landed is not None:
                landed.append((record["landed"], seq))
            continue
        try:
            chat = record["chat"]
            wakes = [(str(row), str(occurrence)) for row, occurrence in record["wakes"]]
            taken = [(str(row), str(occurrence)) for row, occurrence in record["taken"]]
            disposition, input_total, output_total = record["end"]
            cause = record.get("cause", "")
            if not isinstance(cause, str):
                raise ValueError("not a cause")
            end = (
                MonitorActionDisposition(disposition),
                _count(input_total),
                _count(output_total),
                cause,
            )
            billed = tuple(_count(value) for value in record["billed"])
        except (KeyError, TypeError, ValueError):
            skipped += 1
            continue
        if not isinstance(chat, str) or not chat or not wakes or len(billed) != 2:
            skipped += 1
            continue
        turn = _turn(wakes, chat, billed)
        turn["taken"] = [wake for wake in taken if wake in wakes]
        turn["end"] = end
        turn["seq"] = seq
        turns.append(turn)
    if skipped:
        logger.warning("events: %d kept watch turn end(s) in %s were not read", skipped, path)
    return turns


def _count(value: Any) -> Optional[int]:
    """A token total as kept: a whole number, or None for one not reported."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("not a token total")
    return value


async def service_started(svc: Any) -> None:
    """The auto-nudge service *svc* started: it answers for the watch rows of a source
    bound before it, as one that binds after it is joined by :func:`bind`. Nothing
    orders the two at boot, so each side joins the other when it comes second."""
    if _SOURCE:
        from kiro_crew.autonudge_service import event_bridge

        await event_bridge.bind(svc, _SOURCE[0])


def unbind(source: "McpSource") -> None:
    """*source* closed or failed to start: its watch turns report nowhere until the next
    source is bound. The turns are kept: that source reads the same rows."""
    if _SOURCE and _SOURCE[0] is source:
        _SOURCE.clear()
        from kiro_crew.autonudge import get_instance
        from kiro_crew.autonudge_service import event_bridge

        event_bridge.unbind(get_instance())


def _logged(task: "asyncio.Future[Any]") -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.warning("events: a watch's turn fact was not recorded", exc_info=task.exception())


def _gated_stop_reasons() -> frozenset[str]:
    from kiro_crew.autonudge_service.model import STRUCTURAL_TERMINAL_REASON
    from kiro_crew.events import pr_watch_gated

    return pr_watch_gated.LOOP_STOP_REASONS | {STRUCTURAL_TERMINAL_REASON}


def stop_notice(orch: Any) -> Any:
    """The callback that tells a stopped watch's owner, in the monitor loop's words."""
    from kiro_crew.autonudge_service.model import NudgeLoop

    async def told(row: dict[str, Any], monitor: Any) -> None:
        from kiro_crew.events import pr_watch_gated
        from kiro_crew.monitoring.models import MonitorOutcome

        notify = getattr(orch, "_notify_nudge_expired", None)
        slot_key = str((row.get("state") or {}).get("slot") or "")
        if notify is None or monitor is None or not slot_key:
            return
        if getattr(monitor, "outcome", None) is MonitorOutcome.USER_STOP:
            # A person's or the agent's own stop (``event_bridge``): not an expiry, so it
            # is not told as one, as a loop's stop is not.
            return
        loop = NudgeLoop(id=row["id"], slot_key=slot_key, message="", monitor=monitor)
        gated = (row.get("state") or {}).get("loop")
        if str(monitor.stopped_reason or "") == pr_watch_gated.SESSION_START_FAILURE_REASON:
            _tell_start_failures(orch, slot_key)
            return
        if (
            (row.get("state") or {}).get("policy") == "gated"
            and isinstance(gated, dict)
            and str(monitor.stopped_reason or "") in _gated_stop_reasons()
        ):
            # A gated row is told as the gated loop it runs for: its own stop reason and
            # bounds, not a typed monitor's review-readiness words. A stop the provider
            # caused (access lost, the subscription ended) keeps the monitor's words,
            # which name the remedy.
            loop.gate = True
            loop.message = str(gated.get("message") or "")
            loop.stopped_reason = str(monitor.stopped_reason or "")
            for name in ("cycle_count", "max_cycles", "max_runtime_secs", "created_ts"):
                if isinstance(gated.get(name), (int, float)):
                    setattr(loop, name, type(getattr(loop, name))(gated[name]))
        loop.active = False
        notify(loop)

    return told


def _tell_start_failures(orch: Any, key: str) -> None:
    """Tell the owner that a gated watch stood down because its wakes never started a
    turn. The loop's stop notice has no words for it (its cycles never ran), so they are
    said here, on the loop's channel. The watch stays stopped until the person arms it
    again, so the notice waits on them, as every other stop of the loop does
    (``nudge_wiring._notify_nudge_expired``)."""
    from kiro_crew.autonudge_service.model import is_channel_key
    from kiro_crew.dashboard.inbox_settle import LOOP_WAITS_FIELD
    from kiro_crew.notifications.bus import MONITOR_CHANNEL

    state = getattr(orch, "dashboard_state", None)
    if state is None:
        return
    try:
        meta_of = getattr(orch, "_notif_meta", None)
        source = None if is_channel_key(key) or meta_of is None else meta_of(f"dashboard:{key}")
        body = (
            "Five wakes in a row could not start a turn: the chat's inbox refused them, or "
            "the turn never got a model session. Check that chat and the gateway log, then "
            "arm the watch again."
        )
        state.notify(
            "agent",
            "Pull request watch stopped — its wakes could not start a turn",
            body,
            meta={**(source or {}), LOOP_WAITS_FIELD: key},
            channel=MONITOR_CHANNEL,
            waits_on_person=True,
        )
    except Exception:  # noqa: BLE001 - the stop is stored; only its notice is lost
        logger.debug("events: the stop notice of a watch was not sent", exc_info=True)


def held_notice(orch: Any) -> Any:
    """The callback that tells a held watch's owner once, as a held loop's owner is told
    (``nudge_wiring._notify_nudge_held``): a waiting note naming what resumes it. With
    *held* False the chat's watch notes are read (``settle_held_watch``): its own field,
    so a held loop's note in the same chat stays until that loop runs again."""

    def told(key: str, row: Optional[dict[str, Any]], held: bool) -> None:
        from kiro_crew.autonudge_service.model import is_channel_key
        from kiro_crew.dashboard.inbox_settle import WATCH_WAITS_FIELD, settle_held_watch
        from kiro_crew.notifications.bus import MONITOR_CHANNEL

        state = getattr(orch, "dashboard_state", None)
        if state is None or not key:
            return
        try:
            if not held:
                settle_held_watch(state, key)
                return
            meta_of = getattr(orch, "_notif_meta", None)
            source = None if is_channel_key(key) or meta_of is None else meta_of(f"dashboard:{key}")
            meta = {**(source or {}), WATCH_WAITS_FIELD: key}
            body = (
                "The pull request watch is paused and spends no cycles or time budget while "
                "it waits. A merge or a close still ends it. Answering an approval or "
                "sending any message in that chat resumes it."
            )
            state.notify(
                "agent",
                "Pull request watch paused — a tool approval went unanswered",
                body,
                meta=meta,
                channel=MONITOR_CHANNEL,
                waits_on_person=True,
            )
        except Exception:  # noqa: BLE001 - the hold is stored; only its note is lost
            logger.debug("events: the held watch's note was not sent", exc_info=True)

    return told


def watch_notice(orch: Any) -> Any:
    """The callback that writes a gated watch's notice line to its chat, as a judge
    notice of a loop is written (``nudge_wiring._emit_judge_notice``): one ``notice`` row,
    scrubbed, costing no turn."""

    async def told(row: dict[str, Any], line: str) -> None:
        from kiro_crew.dashboard.state import append_and_surface
        from kiro_crew.security import redact_credentials, redact_exfiltration_urls

        state = getattr(orch, "dashboard_state", None)
        slot_key = str((row.get("state") or {}).get("slot") or "")
        if state is None or not slot_key:
            return
        slot = state.get_slot(slot_key)
        if slot is None:
            return
        text, _ = redact_exfiltration_urls(line)
        text, _ = redact_credentials(text)
        await asyncio.to_thread(append_and_surface, state, slot, "notice", text, "msg msg-info")

    return told


async def wake_body(message: str, slot_key: str) -> str:
    """A gated watch's wake body, from the loop's own composer: the session-ledger
    snapshot when the chat has one, then the message (``compose_nudge_body``)."""
    from kiro_crew.dashboard.handlers.autonudge import compose_nudge_body

    return await compose_nudge_body(message, None, slot_key)
