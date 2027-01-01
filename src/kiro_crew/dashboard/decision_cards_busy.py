"""A decision card's answer sent while its Bot's chat is busy: steered or queued, never refused.

The owner presses an answer in the decision tray while the Bot is still at work. The
answer takes the owner's own composer path in ``chat_api/chat_send``: the same busy
branch, the same steer call (``chat_delivery.steer_into_running_turn``) and the same
queue (``chat_delivery.queue_for_next_turn`` or the held-queue append), under the
owner's own busy-send choice, which the tray sends as the body's ``steer`` flag
(``website/src/components/chat-input/busySend.tsx``, ``slotBusySteer``). This module
holds only what differs for an answer:

* it steers only when nothing open on the thread could take it for an answer (no tool
  approval, permission prompt or question), no stop is under way, nothing waits in the
  queue and no sub-agent runs (:func:`may_steer`). Otherwise it queues for the next
  turn. On an idle chat whose sub-agents still run it is held until their wave ends,
  as an automated send is, even though the composer's own send is not;
* the row it becomes, on every arm, carries the card it answers and a card's origin
  (:func:`row_marks`): the steered row, the entry a turn's end requeues it as, the
  queued entry and the row the drain writes for it. The card stays ``sending`` until
  such a row is on disk (``decision_cards.settle_sending``), so an answer is settled
  once, by the row that delivered it, wherever it went;
* a turn of its own (queued, or requeued from a steer the turn never took) runs as an
  idle answer's turn does: a card's turn, with neither the person's nor the owner's
  directive mark (:func:`answer_meta`, ``chat_turn/steer_queue``). A steer into the
  running turn carries the owner's composer identity and nothing more, so it neither
  widens nor narrows what that turn may do. Its words are the Bot's, so its row is not
  marked as typed by a person, and it does not count as the person coming back: a
  loop's approvals held for the person stay held;
* the answer is on disk before it is steered, queued or held (:func:`save_answer`), as
  the queue entry a restart hands back, with the whole meta it is then delivered with
  (:func:`answer_meta`), so the room it was given is the room it takes. It is saved on its
  card's own record, so the chat's file is not written for it (``decision_cards_kept``,
  which names the chats that still use their file). One the saved queue has no room for, or
  whose save fails, is refused (``checkpoint_failed``) and its card opens again. It stays
  saved until its row takes its place: a steer the turn has not read yet is saved too
  (:func:`saved_ahead`), and an entry once taken is not pushed out by a later one
  (``slot_queue_repository.durable_queue_entries``). An answer that was read is taken off
  at once (``decision_cards_kept.answer_read``, :func:`persist_change`);
* a card opens again only once its old answer is known to be out of the chat's file,
  since a restart would hand that answer back beside the owner's next one. Until then
  the card stays ``sending`` and the settle timer tries again, slower each time
  (:func:`_open_when_clear`, :func:`clear_waiting`); after a few failed tries the chat
  says so once. A file that cannot be read says nothing about what it holds. The card's
  own record says first that it is to open again (``DecisionCardStore.mark_dropped``), so
  a restart meanwhile goes on with it. Nothing else tells that after a restart: an answer
  a turn may have read can leave neither a row nor a queue entry either;
* the answer counts as received (``decision_cards_gate.note_committed``) only once it
  was steered, requeued or queued (:func:`commit`); a refusal before that opens the
  card again (:func:`open_refused`);
* a hard stop that discards a queued or unconsumed answer, and every other path
  that drops a queued one unread (a queue Cancel, a rewind, an edit, the drain's
  containment, parked-work and app-replay sweeps, a revoked recovery replay), open
  its card again
  (:func:`reopen_discarded`), so the owner can answer it once more; an answer whose
  steer may have reached the turn is not opened again.

A Dashboard page's card (``card_send``, origin ``dashboard_card``) gets none of this:
its busy send is still refused (``card_send.busy_refusal``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import decision_cards_kept
from kiro_crew.dashboard.chat_utils_injected_rows import (
    DECISION_CARD_ID_META_KEY,
    DECISION_CARD_OPEN_META_KEY,
    REQUEUED_STEER_ROW_MID_META,
    STEER_POSSIBLY_DELIVERED_META,
)
from kiro_crew.dashboard.decision_cards_gate import (
    ANSWER_COMMITTED_KEY,
    ANSWER_OPEN_KEY,
    ANSWER_REQUEST_KEY,
    ANSWER_UNWRITTEN_KEY,
    enabled,
    mark_row,
    note_committed,
)

logger = logging.getLogger(__name__)

_open_of = decision_cards_kept.open_of

#: Request key: ``(slot, entry)`` of the answer :func:`save_answer` holds in the saved queue.
_SAVED_KEY = "kirocrew_decision_answer_saved"
#: Request key: the last save :func:`save_answer` started, which may outlive its wait.
_LATE_SAVE_KEY = "kirocrew_decision_answer_late_save"
#: How long an answer waits for its queue entry to reach disk, and the pause between tries.
ANSWER_SAVE_SECS = 2.0
_ANSWER_SAVE_RETRY_SECS = 0.1
#: Failed tries to take an old answer out of the chat's file before the chat says so.
_CLEAR_TRIES_BEFORE_NOTICE = 3

#: The reopen tasks a hard stop started, kept until they finish.
_keep: set[asyncio.Task[None]] = set()


def is_answer(request: web.Request) -> bool:
    """Whether this send is a decision card's answer the gate admitted (its card reserved)."""
    return bool(request.get(ANSWER_REQUEST_KEY))


def kept_steer(request: web.Request, body: dict) -> dict[str, Any]:
    """The owner's busy-send choice an admitted answer keeps: ``{"steer": ...}`` or nothing.

    The tray sends what the composer's default Send would do on the card's chat right
    now: ``true`` (steer), ``"auto"`` (the decision model picks), or no flag (queue).
    Any other value is no flag, so the answer queues.
    """
    from kiro_crew.dashboard.chat_handlers import steer_is_auto

    steer = body.get("steer")
    if is_answer(request) and (steer is True or steer_is_auto(steer)):
        return {"steer": steer}
    return {}


def row_marks(request: web.Request) -> dict[str, Any]:
    """The meta an answer's row carries on every arm: its card and a card's origin.

    The text is the card's, not typed, so it goes out as injected context as an idle
    answer's turn does.
    """
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
    from kiro_crew.dashboard.chat_utils_injected_rows import TEXT_INJECTED_META_KEY

    marks: dict[str, Any] = {CARD_ORIGIN_META_KEY: True, TEXT_INJECTED_META_KEY: True}
    mark_row(request, marks)
    return marks


def may_steer(state: Any, slot: Any) -> bool:
    """Whether a busy answer may go into the running turn rather than the queue.

    Not while an approval, a permission prompt or a question is open (a steer there
    could be read as its answer, and a typed steer rejects an approval card), nor while
    a stop is under way, messages wait in the queue (the answer goes after them), or
    sub-agents run (it waits for their wave, as a held send does).
    """
    from kiro_crew.dashboard.card_send import has_open_decision
    from kiro_crew.dashboard.chat_handlers import (
        effective_session_key,
        subagents_hold_user_messages,
    )

    return (
        getattr(slot, "_stop_state", "idle") == "idle"
        and not slot._queue
        and not has_open_decision(state, slot)
        and not subagents_hold_user_messages(state, effective_session_key(slot))
    )


def answer_meta(
    request: web.Request,
    state: Any,
    slot: Any,
    user_meta: dict[str, Any] | None,
    *,
    strip: dict[str, Any] | None = None,
    work: Any = None,
    steer: bool = False,
) -> dict[str, Any]:
    """The whole meta an answer is saved with and delivered with, whichever way it goes.

    The row marks, the containment that holds now, the send's author and id, the receipt
    of the decision that chose the way (*strip*), its parked *work*, and for a *steer* the
    delivery id it registers under. The queue's entry starts from it (:func:`saved_meta`),
    so the drained row carries the marks, its turn is a card's, and the entry is the size
    the saved queue found room for.
    """
    from kiro_crew.dashboard.chat_delivery import normalize_send_id
    from kiro_crew.dashboard.session_control import containment_meta
    from kiro_crew.shared_crew.admission_entry import QUEUED_WORK_META_KEY
    from kiro_crew.shared_crew.attribution import author_meta
    from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY
    from kiro_crew.shared_crew.identity import actor_of

    meta: dict[str, Any] = {**row_marks(request), **containment_meta(state, slot)}
    meta[MESSAGE_AUTHOR_META_KEY] = author_meta(actor_of(request))
    send_id = normalize_send_id((user_meta or {}).get("sendId"))
    if send_id:
        meta["sendId"] = send_id
    if strip:
        meta["decisions_strip"] = strip
    if work is not None and not work.passthrough and work.work is not None:
        meta[QUEUED_WORK_META_KEY] = work.work.work_id
    if steer:
        meta["steer_delivery_id"] = uuid.uuid4().hex
    return meta


def saved_meta(request: web.Request) -> dict[str, Any] | None:
    """The meta :func:`save_answer` holds this answer with; ``None`` for any other send."""
    held = request.get(_SAVED_KEY)
    return held[1]["meta"] if held else None


def _entry(message: str, meta: dict[str, Any]) -> dict[str, Any]:
    """The queue entry a save writes for an answer that is not in the queue itself."""
    answer = meta.get(DECISION_CARD_OPEN_META_KEY) or meta[DECISION_CARD_ID_META_KEY]
    entry: dict[str, Any] = {"id": f"dc-{answer}", "content": message, "kind": "", "meta": meta}
    if "steer_delivery_id" in meta:
        entry["_room"] = _steer_growth()
    return entry


def _steer_growth() -> int:
    """The bytes a steer's entry may still gain on its way to the queue.

    A turn that ends first adds the row the steer was written under and how far it got
    (``steer_queue._requeue_unconsumed_steers``); a steer that did not go out gains its
    parked work. Counted from the start, so that growth pushes no typed message out.
    """
    from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY
    from kiro_crew.shared_crew.admission_entry import QUEUED_WORK_META_KEY

    gains = {
        REQUEUED_STEER_ROW_MID_META: "0" * 36,
        STEER_POSSIBLY_DELIVERED_META: True,
        OUTSIDE_TEXT_META_KEY: True,
        QUEUED_WORK_META_KEY: "0" * 36,
    }
    return len(json.dumps(gains))


def saved_ahead(slot: Any) -> list[dict[str, Any]]:
    """The steered answers no turn has read yet, as entries a save writes before the queue.

    A turn that ends first moves such a steer to the head of the queue; a gateway that
    stops first would lose it, with its card ``sending`` and nothing left to settle it.
    The meta is what that move gives the entry, from the same records.
    """
    from kiro_crew.dashboard.slot_queue_repository import LIVE_SENDER_KEY

    out: list[dict[str, Any]] = []
    for message in list(slot._pending_steers):
        held = slot._steer_attachment_meta.get(message)
        if not (isinstance(held, dict) and held.get(DECISION_CARD_ID_META_KEY)):
            continue
        meta = dict(slot._steer_admissions.get(message) or {})
        for key, value in (
            ("steer_delivery_id", slot._steer_delivery_ids.get(message)),
            ("sendId", slot._steer_send_ids.get(message)),
            ("decisions_strip", slot._steer_decision_strips.get(message)),
        ):
            if value:
                meta[key] = value
        # A live sender is this process's own and never reaches the file.
        meta.update({key: value for key, value in held.items() if key != LIVE_SENDER_KEY})
        out.append({**_entry(message, meta), "_room": _steer_growth()})
    return out


def saved_behind(slot: Any, taken: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The answers :func:`save_answer` holds, last, unless *taken* has them already."""
    have = {_open_of(entry) for entry in taken}
    return [entry for entry in list(slot._answers_saving) if _open_of(entry) not in have]


def saved_only_ids(slot: Any) -> set[str]:
    """The ids of the entries a save writes for answers that are not queue cards."""
    return {entry["id"] for entry in saved_ahead(slot) + list(slot._answers_saving)}


async def save_answer(
    request: web.Request, state: Any, slot: Any, message: str, meta: dict[str, Any]
) -> web.Response | None:
    """Put the answer in the saved queue before anything takes it; the refusal if it is not.

    *meta* is what it is delivered with (:func:`answer_meta`). The entry is in the file
    only, never in the queue: no drain, tab or log sees an answer that is then refused. The
    caller steers or queues it with no await in between, then calls :func:`drop_saved`.
    Refused when the saved queue has no room for it behind what waits already, and when the
    save did not land within :data:`ANSWER_SAVE_SECS`; the refused entry is taken out again
    by :func:`open_refused`.

    A steer that did not go out calls this again on its way to the queue, with the queue's
    *meta*: the answer is in the file with its room already, so nothing is asked of either
    a second time.
    """
    held = request.get(_SAVED_KEY)
    if held is None:
        entry = {**_entry(message, meta), "_saving": True}
        held = request[_SAVED_KEY] = (slot, entry)
        slot._answers_saving.append(entry)
        if await _on_disk(request, state, slot, entry):
            # On disk: from here it keeps its room as any answer taken does.
            entry.pop("_saving")
    else:
        held[1]["meta"] = meta
    if "_saving" not in held[1]:
        return None
    logger.warning("slot %s: a decision card's answer was not saved; refused", slot.key)
    return web.json_response(
        {"error": "the answer could not be saved", "code": "checkpoint_failed"}, status=503
    )


def drop_saved(request: web.Request, state: Any) -> None:
    """The answer is in the turn or the queue: a save stops adding it itself."""
    held = request.get(_SAVED_KEY)
    if held:
        slot, entry = held
        _let_go(slot, entry)
        request[_SAVED_KEY] = None
        persist_change(state, slot)
        # One that was to be a steer may wait in the queue now, with more on its meta.
        decision_cards_kept.queue_changed(state, slot)


def _let_go(slot: Any, entry: dict[str, Any]) -> None:
    slot._answers_saving[:] = [e for e in slot._answers_saving if e is not entry]


def persist_change(state: Any, slot: Any) -> None:
    """An answer left the chat's saved queue: write the file now, not at the next save.

    Until then a restart would hand back an answer that was read already.
    """
    from kiro_crew.dashboard.chat_delivery import start_queue_persist

    if slot.queue_persist_pending:
        start_queue_persist(state, slot)


@dataclass
class _Clearing:
    """A card that stays ``sending`` until its old answer is out of the chat's file."""

    slot_key: str
    history_key: str
    #: The card and the open of it that the old answer was for.
    answer: tuple[str, Any]
    #: The answer's own save, when it outlived its wait: it may yet put the answer there.
    late: asyncio.Future[Any] | None = None
    #: The last try's save, when it outlived its wait: the next try takes its outcome.
    saving: asyncio.Future[Any] | None = None
    tries: int = 0
    #: A try is under way, so the settle timer starts no second one.
    busy: bool = True
    #: The chat has said that this card is not back yet.
    told: bool = False


async def open_refused(request: web.Request, state: Any, store: Any) -> None:
    """A refused answer's card opens again, once its saved copy is out of the file."""
    from kiro_crew.dashboard import decision_cards

    card_id, open_id = request.get(ANSWER_REQUEST_KEY, ""), request.get(ANSWER_OPEN_KEY)
    held = request.get(_SAVED_KEY)
    if not held:
        # It never joined the saved queue: there is nothing to take out.
        renew = bool(request.get(ANSWER_UNWRITTEN_KEY))
        await decision_cards.publish(state, lambda: store.release(card_id, open_id, renew=renew))
        return
    slot, entry = held
    _let_go(slot, entry)
    request[_SAVED_KEY] = None
    late = request.get(_LATE_SAVE_KEY)
    waiting = _Clearing(slot.key, _file_of(slot), (card_id, open_id), late=late)
    await _open_when_clear(state, store, waiting)


def _file_of(slot: Any) -> str:
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    return slot_history_key(slot)


def _on_file(state: Any, history_key: str) -> set[tuple[str, Any] | None] | None:
    """The answers a chat's file holds as queue entries; ``None`` when it cannot be read.

    Reads the file: off the loop.
    """
    if state.conversation_log is None:
        return set()
    meta, readable = state.conversation_log.get_metadata_status(history_key)
    if not readable:
        return None
    return {_open_of(entry) for entry in meta.get("queued_prompts") or ()}


async def _open_when_clear(state: Any, store: Any, waiting: _Clearing) -> None:
    """Open *waiting*'s card once its chat's file is read back without the old answer.

    Tried here for :data:`ANSWER_SAVE_SECS`, then left to the settle timer
    (:func:`clear_waiting`). The card is in ``store.clearing`` from the start, so no row of
    the old answer settles it meanwhile, and its record says it is to open again before
    this takes the answer out of the file.
    """
    from kiro_crew.dashboard import decision_cards

    store.clearing[waiting.answer] = waiting
    loop = asyncio.get_running_loop()
    key = waiting.history_key
    try:
        await decision_cards.publish(state, lambda: store.mark_dropped(*waiting.answer, key))
        deadline = loop.time() + ANSWER_SAVE_SECS
        clear = await _try_clear(state, store, waiting, deadline)
        while clear is False and loop.time() < deadline:
            await asyncio.sleep(_ANSWER_SAVE_RETRY_SECS)
            clear = await _try_clear(state, store, waiting, deadline)
        await _after_try(state, store, waiting, clear)
    finally:
        waiting.busy = False
        if waiting.answer in store.clearing:
            decision_cards.schedule_settle(state)


async def clear_waiting(state: Any, store: Any) -> None:
    """One more try for every card that waits to open again. Called by the settle timer.

    A card whose record says so and that no try in this process has, was left by a gateway
    that stopped first: it joins the others here.
    """
    from kiro_crew.dashboard.mate_welcome import app_is_stopping

    if app_is_stopping(state):
        return
    for rec in store.sending():
        answer = (rec["card_id"], rec.get("open_id"))
        if rec.get("reopen") and answer not in store.clearing:
            left = _Clearing(rec["slot"], rec["reopen"], answer, busy=False)
            store.clearing[answer] = left
    deadline = asyncio.get_running_loop().time() + ANSWER_SAVE_SECS

    async def once(waiting: _Clearing) -> None:
        waiting.busy = True
        try:
            clear = await _try_clear(state, store, waiting, deadline)
            await _after_try(state, store, waiting, clear)
        finally:
            waiting.busy = False

    await asyncio.gather(*(once(w) for w in list(store.clearing.values()) if not w.busy))


async def _try_clear(state: Any, store: Any, waiting: _Clearing, deadline: float) -> bool | None:
    """Save the chat and read its file back: True when the old answer is out of it.

    ``None`` when the chat's queue holds the answer again, as one built again from its
    file while this waited does, or a turn has read it from there since. Its row or its
    Cancel settles the card then.
    """
    from kiro_crew.dashboard.chat_slack import slot_is_live

    loop = asyncio.get_running_loop()

    async def ended(save: asyncio.Future[Any]) -> bool:
        await asyncio.wait({save}, timeout=max(0.0, deadline - loop.time()))
        return save.done()

    if waiting.late is not None and not await ended(waiting.late):
        return False
    slot = state._slots.get(waiting.slot_key)
    live = slot is not None and slot_is_live(state, slot)
    if live and any(_open_of(entry) == waiting.answer for entry in slot.durable_source()):
        return None
    if live:
        # Its card's record has let it go: the chat's file is what may still have it.
        decision_cards_kept.chat_answers_for(slot, [waiting.answer])
    if store.unsaved(waiting.answer[0]):
        # The card's record goes first: once the file is clear only it knows.
        return False

    def out() -> bool:
        held = _on_file(state, waiting.history_key)
        return held is not None and waiting.answer not in held

    def save() -> bool:
        return out() or bool(live and state.flush_slot_now(slot) and out())

    # One save at a time: a slow disk collects no threads, and a try that ends after its
    # wait still counts.
    if waiting.saving is None:
        waiting.saving = loop.run_in_executor(None, save)
        waiting.saving.add_done_callback(_read_failure)
    saving = waiting.saving
    if not await ended(saving):
        return False
    waiting.saving = None
    if saving.exception() is not None or not saving.result():
        return False
    return await _still_unread(state, store, waiting)


async def _still_unread(state: Any, store: Any, waiting: _Clearing) -> bool | None:
    """Whether no turn read the old answer; False when its chat cannot be read now."""
    from kiro_crew.dashboard.decision_cards_delivery import _landed, _reached_the_turn

    rec = store.get(waiting.answer[0])
    landed = await _landed(state, rec) if rec is not None else True
    if landed is None:
        return False
    slot = state._slots.get(waiting.slot_key)
    rows = [row for row in (slot.messages if slot is not None else ()) if row["role"] == "user"]
    if landed or any(
        _open_of(row) == waiting.answer and _reached_the_turn(row["meta"]) for row in rows
    ):
        return None
    return True


async def _after_try(state: Any, store: Any, waiting: _Clearing, clear: bool | None) -> None:
    from kiro_crew.dashboard import decision_cards

    card_id, open_id = waiting.answer
    rec = store.get(card_id)
    if rec is None or rec.get("open_id") != open_id:
        store.clearing.pop(waiting.answer, None)
    elif clear is None:
        # Its answer waits in the queue again, or was read from there.
        store.clearing.pop(waiting.answer, None)
        await decision_cards.publish(state, lambda: store.mark_dropped(card_id, open_id, ""))
    elif clear:

        def change() -> None:
            store.clearing.pop(waiting.answer, None)
            # A new ``open_id``, which a row of the old answer cannot settle.
            store.release(card_id, open_id, renew=True)

        await decision_cards.publish(state, change)
    else:
        waiting.tries += 1
        if waiting.tries >= _CLEAR_TRIES_BEFORE_NOTICE and not waiting.told:
            _say_not_back(state, waiting, str(rec["title"]))


def _say_not_back(state: Any, waiting: _Clearing, title: str) -> None:
    """Say once in the chat why the card asking *title* is not back, and what to do."""
    from kiro_crew.dashboard import gateway_notice as gn
    from kiro_crew.dashboard.chat_slack import slot_is_live

    slot = state._slots.get(waiting.slot_key)
    if slot is None or not slot_is_live(state, slot):
        return
    waiting.told = True
    logger.warning(
        "slot %s: a decision card's old answer is still in the chat's file; the card waits",
        slot.key,
    )
    # An error row: a Bot's chat draws no notice row.
    slot.append(
        "error",
        gn.GATEWAY_DECISION_CARD_SAVE_FAILED_TEXT.format(title=title),
        "msg msg-err",
        meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_DECISION_CARD_SAVE_FAILED, title=title),
    )


def _read_failure(saving: asyncio.Future[Any]) -> None:
    """A save that ends after its wait still has its failure read."""
    if not saving.cancelled() and saving.exception() is not None:
        logger.warning("a decision card's answer: a save failed", exc_info=saving.exception())


async def _on_disk(request: web.Request, state: Any, slot: Any, entry: dict[str, Any]) -> bool:
    """Save *entry* on its card's record, or in the chat's file when that cannot hold it.

    False when the saved queue has no room for it, or the save did not land in time.
    """
    from kiro_crew.dashboard.chat_slack import slot_is_live

    answer = _open_of(entry)
    if state.conversation_log is None:
        return True
    history_key = _file_of(slot)

    def fits() -> bool:
        return any(_open_of(e) == answer for e in slot.durable_queue_entries())

    def save() -> bool:
        # A chat that owes no save answers True too: only the file says it holds the answer.
        return bool(state.flush_slot_now(slot)) and answer in (_on_file(state, history_key) or ())

    loop = asyncio.get_running_loop()
    deadline = loop.time() + ANSWER_SAVE_SECS
    if not (slot_is_live(state, slot) and fits()):
        return False
    kept = await decision_cards_kept.save_to_record(state, slot, entry, ANSWER_SAVE_SECS)
    if kept is not None:
        # Asked again: a message that joined the queue meanwhile goes before it.
        return kept and slot_is_live(state, slot) and fits()
    while slot_is_live(state, slot) and fits():
        saving = request[_LATE_SAVE_KEY] = loop.run_in_executor(None, save)
        saving.add_done_callback(_read_failure)
        done, _late = await asyncio.wait({saving}, timeout=max(0.0, deadline - loop.time()))
        if done and saving.exception() is None and saving.result():
            # Asked again: a message that joined the queue meanwhile goes before it.
            return slot_is_live(state, slot) and fits()
        if loop.time() >= deadline:
            break
        await asyncio.sleep(_ANSWER_SAVE_RETRY_SECS)
    return False


async def put_pages_back(state: Any, slot: Any) -> bool:
    """Give the answers a restart brought back their cards' pages, before one drains.

    The saved queue leaves a page out (``slot_queue_repository._without_card_page``), and
    the card's record keeps it until the answer's row is on disk. An answer whose record
    is gone is drawn without its page. True when any answer needed it: this may have
    suspended.
    """
    from kiro_crew.dashboard import decision_cards
    from kiro_crew.dashboard.decision_card_face import lacks_page

    if not any(lacks_page(item.get("meta")) for item in slot._queue):
        return False
    try:
        store = await decision_cards.ready(state)
    except decision_cards.CardError:
        logger.warning("slot %s: an answered card's page could not be read", slot.key)
        return True
    for item in slot._queue:
        if lacks_page(item.get("meta")):
            item["meta"] = decision_cards.page_back(store, item["meta"])
    return True


def commit(request: web.Request) -> None:
    """The answer is in the turn or the queue now: its card waits for the row on disk."""
    note_committed(request)


def uncommit(request: web.Request) -> None:
    """A steer that did not go out: until it is queued the answer is not received."""
    if request.get(ANSWER_COMMITTED_KEY):
        request[ANSWER_COMMITTED_KEY] = False


def _discarded_cards(metas: Iterable[Any]) -> list[tuple[str, Any]]:
    found: list[tuple[str, Any]] = []
    for meta in metas:
        if not isinstance(meta, dict) or meta.get(STEER_POSSIBLY_DELIVERED_META):
            # A requeued steer the turn may have read: opened again, a second press
            # could reach the Bot twice. It stays ``sending``, as a hard stop leaves one.
            continue
        card_id = meta.get(DECISION_CARD_ID_META_KEY)
        if isinstance(card_id, str) and card_id:
            found.append((card_id, meta.get(DECISION_CARD_OPEN_META_KEY)))
    return found


def reopen_discarded(state: Any, metas: Iterable[Any]) -> None:
    """Open again the cards whose answers were discarded before any turn read them.

    *metas* are the discarded queue entries' meta (every unread drop of a queued
    entry calls this; ``test_decision_cards_discard_sites.py`` lists the sites) and
    the held meta of the steers a hard stop dropped unconsumed. The caller has taken the
    answer out of memory already; its card opens once it is out of the chat's file too
    (:func:`_open_when_clear`), under a new ``open_id``, so a row of the discarded answer
    (a steer's, written before the stop) cannot settle it.
    Loads nothing unless one of them answers a card.
    """
    metas = list(metas)
    found = _discarded_cards(metas)
    dropped = {answer for meta in metas if (answer := _open_of({"meta": meta}))}
    # Not opened again, since a turn may have read them; nor may a restart send them again.
    decision_cards_kept.forget(state, dropped - set(found))
    if not found:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(_reopen(state, found))
    _keep.add(task)
    task.add_done_callback(_keep.discard)


def drop_unread(state: Any, slot: Any, item: dict) -> None:
    """Take a queued entry that no turn will read off *slot*'s queue, in every open tab too."""
    slot.queue_remove_by_id(item["id"])
    reopen_discarded(state, [item.get("meta")])
    state.broadcast_ws("queue_pop", {"slot": slot.key, "queue_id": item["id"]})


async def _reopen(state: Any, found: list[tuple[str, Any]]) -> None:
    from kiro_crew.dashboard import decision_cards

    try:
        if not await asyncio.to_thread(enabled):
            # No card opens, but a later start gives none of these answers back.
            await decision_cards_kept.take_off(state, found)
            return
        store = await decision_cards.ready(state)
        if expired := [answer for answer in found if store.get(answer[0]) is None]:
            await decision_cards_kept.take_off(state, expired)
        tries = []
        for card_id, open_id in dict.fromkeys(found):
            rec = store.get(card_id)
            if rec is None or (card_id, open_id) in store.clearing:
                continue
            slot = state._slots.get(rec["slot"])
            # A closed chat has only its file left, under the key the card was opened with.
            history_key = _file_of(slot) if slot is not None else str(rec["session_key"])
            waiting = _Clearing(rec["slot"], history_key, (card_id, open_id))
            tries.append(_open_when_clear(state, store, waiting))
        await asyncio.gather(*tries)
    except Exception:
        logger.warning(
            "decision cards: a discarded answer's card was not opened again", exc_info=True
        )
