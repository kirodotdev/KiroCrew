"""An answer that waits for its turn, kept on its card's own record.

A busy Bot's chat holds an answer in its queue, or as a steer no turn has read yet. The
chat's file has its queue on the first line, so putting the answer there writes the whole
file again. The card's record is already on disk, one short line per change
(``decision_cards_log``), and stays until the answer's row is in the chat's file. So the
answer is saved there (:func:`save_to_record`): the queue entry a restart hands back, without
the card's page, which the record has.

**One place answers for a waiting answer at any moment:** its card's record, the chat's first
line, or its row in the chat. A move writes the new place first and then clears the old one.
A gateway killed in between finds the answer in both and knows it by its open id: the chat's
file wins and the record is cleared (:func:`settle_places`). ``slot._answers_kept`` says which:
the card store while the record answers for it, ``None`` from the moment the chat does.

* While the record does, the answer is left out of the chat's first line (:func:`line_entries`),
  so it joins and leaves the queue without a write of the chat. It takes the same room among the
  saved entries as before, so the same answers and messages are refused. The record follows the
  queue's order and the entry's meta (:func:`queue_changed`).
* The chat does once a turn has had the answer (:func:`answer_read`), also when it is put back
  in the queue after that; when the chat was built with it on its first line
  (:func:`built_with`); when a turn may have read it; at a planned stop and a close
  (:func:`hand_to_line`), so an older gateway finds it there; and when its card leaves first, by
  a withdrawal or the expiry (:func:`hand_over`).
* A restart gives an answer only the record has back to the queue (:func:`give_back`), as an
  entry that waits for the owner, as every restored entry does. After a kill an older gateway
  does not hand it back; this one still does.
* A dropped answer leaves the record in the same write that says its card is to open again. One
  a turn read, or may have read, is taken off (:func:`answer_read`, :func:`forget`).
* A chat that is not kept for memory (incognito, temporary) saves its answers on the first
  line as before, and so does an answer the store has no room for.
* With the preview turned off no answer is given back, but one that leaves still leaves the
  record on disk (``decision_cards.publish``), so turning it on again brings back none of them.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from typing import Any

from kiro_crew.dashboard.chat_utils_injected_rows import (
    DECISION_CARD_ID_META_KEY,
    DECISION_CARD_OPEN_META_KEY,
    REQUEUED_STEER_ROW_MID_META,
    STEER_POSSIBLY_DELIVERED_META,
)

logger = logging.getLogger(__name__)

#: On a card's record: ``{"entry", "behind", "at"}``, the answer as a saved queue entry, the
#: entries it waits behind (:func:`name_of`) and when it was given.
KEPT_KEY = "waiting_answer"

_keep: set[asyncio.Task[None]] = set()


def open_of(entry: Any) -> tuple[str, Any] | None:
    """The card and the open of it that *entry* answers, or ``None``."""
    meta = entry.get("meta") if isinstance(entry, dict) else None
    if not isinstance(meta, dict):
        return None
    card_id = meta.get(DECISION_CARD_ID_META_KEY)
    if not (isinstance(card_id, str) and card_id):
        return None
    return card_id, meta.get(DECISION_CARD_OPEN_META_KEY)


def name_of(entry: dict[str, Any]) -> str:
    """What names *entry* before and after a restart: an answer's queue id changes."""
    answer = open_of(entry)
    return str((answer and answer[1]) or entry.get("id") or "")


def comes_back(state: Any, slot: Any, entry: dict[str, Any]) -> bool:
    """Whether *entry* is an answer its card's record gives to the chat built after *slot*.

    Not one with a row a turn had, which :func:`give_back` takes as read. While the preview is
    off the record keeps it, and gives it back once that is on.
    """
    answer, store = open_of(entry), getattr(state, "_decision_card_store", None)
    if answer is None or store is None or not store.keeps(*answer):
        return False
    return not _has_row(slot, answer)


def line_entries(slot: Any, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*entries* without the answers whose cards keep them, or are being written with them."""
    kept = slot._answers_kept
    if not kept:
        return entries
    saving = {open_of(entry) for entry in list(slot._answers_saving)}

    def on_card(entry: dict[str, Any]) -> bool:
        answer = open_of(entry)
        store = kept.get(answer) if answer is not None else None
        return (
            answer is not None and store is not None and (answer in saving or store.keeps(*answer))
        )

    return [entry for entry in entries if not on_card(entry)]


def chat_answers_for(slot: Any, answers: Iterable[tuple[str, Any]]) -> None:
    """From now on *slot*'s next save has *answers*, on the first line or as rows."""
    slot._answers_kept = {**slot._answers_kept, **dict.fromkeys(answers)}


def built_with(slot: Any) -> None:
    """*slot* was read from its file: the answers on its first line are the chat's."""
    if on_line := [answer for entry in slot._queue if (answer := open_of(entry)) is not None]:
        chat_answers_for(slot, on_line)


def hand_to_line(slot: Any) -> None:
    """From now on *slot*'s next save writes its waiting answers on the chat's first line."""
    chat_answers_for(slot, slot._answers_kept)


async def keep_on_record(store: Any, answer: tuple[str, Any], kept: dict[str, Any]) -> bool | None:
    """Put the waiting answer *kept* on its ``sending`` card, on disk before it returns.

    False when the card is not being answered (any more), ``None`` when the store has no
    room for it. Raises ``CardError`` when the write fails.
    """
    from kiro_crew.dashboard import decision_cards

    card_id, open_id = answer
    async with store.changing():
        rec = store._cards.get(card_id)
        if rec is None or not store.is_sending(card_id) or rec.get("open_id") != open_id:
            return False
        before = (dict(rec), store._changed.get(card_id, 0))
        rec[KEPT_KEY] = kept
        try:
            size = store._size_with_room(store._cards.values())
        except UnicodeEncodeError:  # a lone surrogate, which this file cannot hold
            size = decision_cards.STORE_FILE_MAX + 1
        if size > decision_cards.STORE_FILE_MAX:
            del rec[KEPT_KEY]
            return None
        store._change(card_id)
        await store._save(card_id, lambda: store._put_back(card_id, *before))
        return True


def _renew(
    store: Any, card_id: str, entry: dict[str, Any], ahead: list[str], after: list[str]
) -> None:
    """The answer *card_id* keeps is *entry* in the queue now, behind *ahead* and before *after*.

    No change while its record says so already, or when the store has no room for it.
    """
    from kiro_crew.dashboard import decision_cards

    rec = store._cards[card_id]
    kept = rec[KEPT_KEY]
    now = {**kept, "entry": {**entry, "id": kept["entry"]["id"]}}
    said = set(kept.get("behind") or ())
    if not (said.issuperset(ahead) and said.isdisjoint(after)):
        now["behind"] = ahead
    if now == kept:
        return
    rec[KEPT_KEY] = now
    if store._size_with_room(store._cards.values()) > decision_cards.STORE_FILE_MAX:
        rec[KEPT_KEY] = kept
        return
    store._change(card_id)


def owes_the_file(store: Any) -> bool:
    """Whether the cards' file still keeps a waiting answer that its card has let go."""
    return any(
        (store._shown_cards.get(cid) or {}).get(KEPT_KEY)
        and not (store._cards.get(cid) or {}).get(KEPT_KEY)
        for cid in store._changed
    )


async def save_to_record(
    state: Any, slot: Any, entry: dict[str, Any], timeout: float
) -> bool | None:
    """Put *entry* on its card's record: True once it is on disk, False when that failed.

    ``None`` when a record is not the place for it: the chat's file has to hold it.
    """
    from kiro_crew.dashboard import decision_cards
    from kiro_crew.dashboard.slot_queue_repository import durable_queue_entries

    answer = open_of(entry)
    if answer is None or slot.memory_mode != "persistent":
        return None
    store = decision_cards.store_for(state)
    filed = durable_queue_entries([{k: v for k, v in entry.items() if k != "_room"}])
    if not filed:
        return None
    # All of them: a message ahead may leave the queue, or find no room in the chat's file.
    ahead = [
        name_of(e) for e in durable_queue_entries(slot.durable_source()) if open_of(e) != answer
    ]
    kept = {"entry": filed[0], "behind": ahead, "at": store._clock()}
    # The ones whose cards are gone are done with.
    known = {a: s for a, s in slot._answers_kept.items() if store.get(a[0]) is not None}
    slot._answers_kept = {**known, answer: store}
    # Not cancelled when the wait ends: the write may still land. The refusal that follows
    # takes the answer off the record again, after this write (``open_lock``).
    writing = asyncio.ensure_future(keep_on_record(store, answer, kept))
    writing.add_done_callback(_read_failure)
    done, _ = await asyncio.wait({writing}, timeout=timeout)
    if not done or writing.exception() is not None:
        return False
    if writing.result() is None:
        chat_answers_for(slot, [answer])
    return writing.result()


def _read_failure(writing: asyncio.Future[Any]) -> None:
    if not writing.cancelled() and writing.exception() is not None:
        logger.warning("a decision card's answer was not saved", exc_info=writing.exception())


def _spawn(work: Any) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        work.close()
        return
    task = loop.create_task(work)
    _keep.add(task)
    task.add_done_callback(_keep.discard)


def answer_read(state: Any, slot: Any, entries: Iterable[Any], *, steered: bool) -> None:
    """A turn has these answers now: write their rows, then take them off their records.

    *entries* are what the turn got, each with the meta that names its card. A *steered* one
    the engine said it read, so it leaves the record even when its row cannot be written. One
    that opens a turn leaves once its row is saved: until then a restart gives it back.
    """
    kept = slot._answers_kept
    read = [answer for e in entries if (answer := open_of(e)) is not None and answer in kept]
    if read:
        chat_answers_for(slot, read)
        _spawn(_settle_read(state, slot, read, steered))


async def _settle_read(state: Any, slot: Any, read: list[tuple[str, Any]], steered: bool) -> None:
    from kiro_crew.dashboard import decision_cards

    try:
        saved = bool(await asyncio.to_thread(state.flush_slot_now, slot))
    except Exception:
        saved = False
        logger.warning("slot %s: a read answer's row was not saved", slot.key, exc_info=True)
    if saved or steered:
        await _forget(state, read)
    try:
        await decision_cards.settle_sending(state)
    except Exception:
        logger.warning(
            "slot %s: a read answer was not settled; will retry", slot.key, exc_info=True
        )
    decision_cards.schedule_settle(state)


def forget(state: Any, answers: Iterable[tuple[str, Any]]) -> None:
    """Take *answers* off their records: they left the chat, and a turn may have read them."""
    if listed := list(answers):
        _spawn(_forget(state, listed))


async def _forget(state: Any, answers: list[tuple[str, Any]]) -> None:
    try:
        await take_off(state, answers)
    except Exception:
        logger.warning("decision cards: a dropped answer is still on its record", exc_info=True)


async def take_off(state: Any, answers: list[tuple[str, Any]]) -> None:
    """Take *answers* off their records, on disk too, whether or not the preview is on."""
    from kiro_crew.dashboard import decision_cards

    store = await decision_cards.ready(state)

    def drop() -> None:
        for answer in answers:
            store.drop_kept(*answer)

    if any(store.keeps(*answer) for answer in answers):
        await decision_cards.publish(state, drop)


async def _renew_records(state: Any, slot: Any) -> None:
    from kiro_crew.dashboard import decision_cards
    from kiro_crew.dashboard.slot_queue_repository import durable_queue_entries

    try:
        store = decision_cards.store_for(state)
        async with store.changing():
            entries = durable_queue_entries(slot.durable_source())
            names = [name_of(entry) for entry in entries]
            for at, entry in enumerate(entries):
                answer = open_of(entry)
                if answer and slot._answers_kept.get(answer) and store.keeps(*answer):
                    _renew(store, answer[0], entry, names[:at], names[at + 1 :])
            written = await store.flush()
        if not written:
            decision_cards._retry_flush(state)
    except Exception:
        logger.warning("slot %s: the waiting answers were not updated", slot.key, exc_info=True)


def queue_changed(state: Any, slot: Any) -> None:
    """*slot*'s waiting answers stand elsewhere in its queue, or carry another meta, now."""
    if not slot._answers_kept:
        return
    maybe_read = [
        answer
        for entry in slot._queue
        if (answer := open_of(entry)) in slot._answers_kept
        and entry["meta"].get(STEER_POSSIBLY_DELIVERED_META)
    ]
    chat_answers_for(slot, [answer for answer in maybe_read if answer is not None])
    _spawn(_renew_records(state, slot))


def waits_in_chat(state: Any, rec: dict[str, Any]) -> bool:
    """Whether *rec*'s answer is in its chat's queue, or a steer no turn has read, now."""
    slot = state._slots.get(rec["slot"])
    answer = (rec["card_id"], rec.get("open_id"))
    return slot is not None and any(open_of(entry) == answer for entry in slot.durable_source())


def _has_row(slot: Any, answer: tuple[str, Any]) -> bool:
    from kiro_crew.dashboard.decision_cards_delivery import _reached_the_turn

    return any(
        open_of(row) == answer and _reached_the_turn(row["meta"])
        for row in slot.loaded_messages()
        if row.get("role") == "user"
    )


def _in_chat(slot: Any, answer: tuple[str, Any]) -> bool:
    waits = any(open_of(entry) == answer for entry in slot.durable_source())
    return waits or _has_row(slot, answer)


async def hand_over(state: Any, rec: dict[str, Any], *, leaves: bool = True) -> bool:
    """Whether *rec*'s waiting answer may leave its record: the chat's file has it now.

    True too when the chat is gone, its name taken by another or not: nobody is to get the
    answer. With *leaves* the card is to go, so an answer its record answers for moves to the
    chat first. False while only the record has it, or when the chat was not saved.
    """
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.decision_cards_busy import _on_file
    from kiro_crew.dashboard.decision_cards_transcript import transcript_of

    answer = (rec["card_id"], rec.get("open_id"))
    slot = state.get_slot(rec["slot"])
    if slot is not None and slot._answers_kept.get(answer) and not leaves:
        return False
    key = slot_history_key(slot) if slot is not None else str(rec.get("session_key") or "")
    now = await transcript_of(state, key)
    if now is None:
        return False
    if rec.get("transcript") and now != rec["transcript"]:
        return True
    if slot is None:  # closed: its last save put the answer there
        held = await asyncio.to_thread(_on_file, state, key)
        return held is not None and answer in held
    if slot.key in getattr(state, "_slots_under_construction", ()):
        return False
    if answer not in slot._answers_kept and not _in_chat(slot, answer):
        return False  # a restart has not given it back yet: only the record has it
    chat_answers_for(slot, [answer])
    try:
        saved = await asyncio.to_thread(state.flush_slot_now, slot)
    except Exception:  # this chat's trouble only: the other cards still settle
        logger.warning("slot %s: a card's waiting answer was not saved", slot.key, exc_info=True)
        return False
    return bool(saved) and not slot.queue_persist_pending


async def settle_places(state: Any, store: Any) -> None:
    """Clear the records of the waiting answers that their chats' files have.

    Those are the ones a turn has had, the ones a planned stop or a close left in both, and the
    ones whose cards have expired.
    """
    now = store._clock()
    for rec in [r for r in store.sending() if r.get(KEPT_KEY)]:
        if store.may_settle(rec) and await hand_over(state, rec, leaves=rec["expires"] <= now):
            async with store.changing():
                store.drop_kept(rec["card_id"], rec.get("open_id"))


def _may_have(state: Any, store: Any, rec: dict[str, Any]) -> Any:
    """The chat that is to get *rec*'s answer back, or ``None`` when there is none now."""
    from kiro_crew.dashboard.chat_slack import slot_is_live

    slot = state._slots.get(rec["slot"])
    answer = (rec["card_id"], rec.get("open_id"))
    if (
        slot is None
        or not slot_is_live(state, slot)
        or slot.key in getattr(state, "_slots_under_construction", ())
        or not store.keeps(*answer)
        or not store.may_settle(rec)
        # Given in this process, or given back already: the chat has it, or had it.
        or answer in slot._answers_kept
        or _in_chat(slot, answer)
    ):
        return None
    return slot


async def give_back(state: Any, store: Any) -> None:
    """Put the answers a stopped gateway's cards still keep back in their chats' queues.

    One whose row is in its chat was read. One whose chat is not built, or cannot be read
    now, is tried again by the settle timer.
    """
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.decision_cards_delivery import _landed
    from kiro_crew.dashboard.decision_cards_transcript import transcript_of
    from kiro_crew.dashboard.state import load_window_off_loop

    waiting = [rec for rec in store.sending() if rec.get(KEPT_KEY)]
    steered: set[str] = set()
    for rec in sorted(waiting, key=lambda r: r[KEPT_KEY].get("at") or 0):
        slot = _may_have(state, store, rec)
        if slot is None:
            continue
        now = await transcript_of(state, slot_history_key(slot)) if rec.get("transcript") else None
        if now != rec.get("transcript") or await _landed(state, rec) is not False:
            continue
        await load_window_off_loop(slot)
        # Asked again after the reads; from here to the insert nothing suspends.
        if _may_have(state, store, rec) is slot:
            _put(state, store, slot, rec, steered)


def _put(state: Any, store: Any, slot: Any, rec: dict[str, Any], steered: set[str]) -> None:
    from kiro_crew.dashboard.slot_queue_repository import sanitize_restored_queue

    kept = rec[KEPT_KEY]
    restored = sanitize_restored_queue([kept.get("entry")])
    if not restored or open_of(restored[0]) != (rec["card_id"], rec.get("open_id")):
        logger.warning("slot %s: a card's waiting answer could not be read", slot.key)
        return
    entry = restored[0]
    ahead = set(kept.get("behind") or ())
    if _take_over_steer_row(state, slot, entry):
        # Before the queue, where the turn's end puts a steer it did not read.
        ahead = set(steered)
        steered.add(name_of(entry))
    at = max((n for n, item in enumerate(slot._queue, 1) if name_of(item) in ahead), default=0)
    slot._queue.insert(at, entry)
    slot._answers_kept = {**slot._answers_kept, (rec["card_id"], rec.get("open_id")): store}
    logger.info("slot %s: a decision card's waiting answer is back in the queue", slot.key)
    _tell_tabs(state, slot, entry)


def _take_over_steer_row(state: Any, slot: Any, entry: dict[str, Any]) -> bool:
    """The row a steer was drawn as before the stop: it waits in the queue now, drawn once.

    False when there is none: it was not a steer.
    """
    from kiro_crew.dashboard.chat_delivery import STEER_STATE_REQUEUED, STEER_STATE_WRITTEN

    answer = open_of(entry)
    for row in reversed(slot.messages):
        meta = row.get("meta")
        if (
            row.get("role") == "user"
            and open_of(row) == answer
            and meta.get("steerState") in (STEER_STATE_WRITTEN, STEER_STATE_REQUEUED)
            and isinstance(meta.get("mid"), str)
        ):
            now = {**meta, "steerState": STEER_STATE_REQUEUED}
            ts = str(row.get("ts") or "")
            if slot.update_message(ts, meta=now, mid=meta["mid"]) is not None:
                entry["meta"][REQUEUED_STEER_ROW_MID_META] = meta["mid"]
                state.broadcast_ws(
                    "chat_message_update",
                    {"slot": slot.key, "ts": ts, "mid": meta["mid"], "meta": now},
                )
            return True
    return False


def _tell_tabs(state: Any, slot: Any, entry: dict[str, Any]) -> None:
    """A tab that read the chat before the answer was back draws it now."""
    from datetime import datetime, timezone

    from kiro_crew.dashboard.chat_delivery import queue_author_meta, queued_text_for_display
    from kiro_crew.dashboard.decision_card_face import frame_card_meta

    state.broadcast_ws(
        "queue_push",
        {
            "slot": slot.key,
            "content": queued_text_for_display(entry["content"], user_origin=False),
            "ts": datetime.now(timezone.utc).isoformat(),
            "queue_id": entry["id"],
            "meta": {**queue_author_meta(entry["meta"]), **frame_card_meta(entry["meta"])},
        },
    )
    state.broadcast_ws(
        "queue_reorder", {"slot": slot.key, "order": [item["id"] for item in slot._queue]}
    )
    state.push_slots_update()


async def give_back_now(state: Any) -> None:
    """:func:`give_back` before the restored parked sends run, so an answer is among them."""
    from kiro_crew.dashboard import decision_cards

    try:
        await give_back(state, await decision_cards.ready(state))
    except decision_cards.CardError:
        pass  # logged by the store; the settle timer tries again
    except Exception:
        logger.warning("decision cards: the waiting answers were not given back", exc_info=True)


async def chat_deleted(state: Any, keys: Iterable[str]) -> None:
    """The owner deleted the chats *keys*: no line of the cards' log keeps an answer to them."""
    from kiro_crew.dashboard import decision_cards

    try:
        if getattr(state, "_decision_card_store", None) is None:
            # Not read in this run (the preview is off): only an earlier one's file.
            if not await asyncio.to_thread(decision_cards.store_path().exists):
                return
        store = decision_cards.store_for(state)
        if await asyncio.to_thread(store._files.names_an_answer):
            await store.warm()  # what was not read is never written over
            deleted = set(keys)
            gone = [r for r in store.sending() if r.get(KEPT_KEY) and r["slot"] in deleted]
            await take_off(state, [(r["card_id"], r.get("open_id")) for r in gone])
            async with store.changing():
                store._files.lost()
                await store.flush(fold=True)
    except Exception:  # the chat is deleted already: its caller has the rest to tidy
        logger.warning("decision cards: the log still has a deleted chat's answers", exc_info=True)
