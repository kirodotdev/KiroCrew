"""Everything outside :mod:`kiro_crew.dashboard.decision_cards` touches before loading it.

The decision-card store is an optional, preview-gated subsystem, so the gateway's boot
and every ordinary chat send must not import it while the ``decision_cards`` Feature
Preview is off. This module holds what those callers need without it: the preview
check, the request keys and origin a ``POST /api/chat`` answer is told by, and the
small steps of the send path that only read them. Each step imports the store module
only when the request is a decision-card answer, or the preview is on.

Callers of each import of the store module outside its own package, and why it cannot
load with the switch off:

| Caller | When it runs | Guard |
|---|---|---|
| ``chat_api/chat_send.py`` (:func:`card_gate`, :func:`settle_after`, :func:`mark_row`, :func:`note_committed`) | every chat send | only an ``origin: "decision_card"`` body or a request that reserved a card |
| ``handlers/decision_cards.py`` | a decision-card route, bound through ``_deferred`` | the preview check before the store module loads |
| ``server_runtime/session_restore.py`` | startup | :func:`enabled` |
| ``member_slot_retry.py`` | a deferred thread built after boot | a store already attached to the state |
| ``server_runtime/config_watch.py`` (:func:`on_preview_change`) | a ``dashboard.feature_previews`` change | the preview turned on |
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.chat_utils_injected_rows import (
    DECISION_CARD_FACE_META_KEY,
    DECISION_CARD_ID_META_KEY,
    DECISION_CARD_OPEN_META_KEY,
)

logger = logging.getLogger(__name__)

#: The Feature Preview (Settings > Developer > Feature previews) the whole feature sits
#: behind, under ``dashboard.feature_previews``.
PREVIEW = "decision_cards"
CODE_PREVIEW_OFF = "decision_cards_preview_off"
#: An answer that is not a person's send (an agent-origin or script send).
CODE_ANSWER_NOT_PERSON = "decision_answer_not_person"
#: An answer sent with an ``Idempotency-Key``: the card is its own once-only guard.
CODE_ANSWER_IDEMPOTENCY_KEY = "decision_answer_idempotency_key"
#: The ``origin`` a ``POST /api/chat`` body names to answer a decision card.
ANSWER_ORIGIN = "decision_card"
#: The answer id of a reply the owner typed on the card: the body's ``message`` is the
#: answer. No Bot's answer can have it (``decision_cards._ANSWER_ID_RE``).
TYPED_ANSWER_ID = "_typed"
#: The answer id of a card the owner will not answer. No Bot's answer can have it either.
DECLINED_ANSWER_ID = "_declined"
#: First words of a refused answer's audit tag, before a card's title is known.
DECISION_TURN_PREFIX = "[Decision card] "
#: Request key: the id of the card this ``POST /api/chat`` answers, once reserved.
ANSWER_REQUEST_KEY = "kirocrew_decision_answer"
#: Request key: set just before the answer's user row is appended (:func:`note_committed`).
ANSWER_COMMITTED_KEY = "kirocrew_decision_answer_committed"
#: The ``open_id`` of the card the answer reserved, stamped on its row beside its id.
ANSWER_OPEN_KEY = "kirocrew_decision_answer_open"
#: Request key: the reserved answer is the owner's own typed words.
ANSWER_TYPED_KEY = "kirocrew_decision_answer_typed"
#: Request key: the person was not asked once more, so an answer marked ``final`` is refused.
ANSWER_UNCONFIRMED_KEY = "kirocrew_decision_answer_unconfirmed"
CODE_FINAL_UNCONFIRMED = "decision_final_unconfirmed"
FINAL_UNCONFIRMED = (
    "this answer cannot be taken back: ask the person once more, then send it with confirm_final"
)
#: Request key: the answered card as its row keeps it (``decision_cards.answered_face``).
ANSWER_FACE_KEY = "kirocrew_decision_answer_face"
#: Request key: the transcript the answered card belongs to (``""`` when it names none).
ANSWER_TRANSCRIPT_KEY = "kirocrew_decision_answer_transcript"
#: Request key: the answer's row never reached disk (:func:`write_answer_row`).
ANSWER_UNWRITTEN_KEY = "kirocrew_decision_answer_unwritten"
#: The parts of a card's record that are long and never change while it is open: its page,
#: and its backdrop and pictures. No list, log line or saved queue carries them.
LONG_PARTS = ("body_html", "media")


def page_reply(card: dict[str, Any]) -> dict[str, Any]:
    """The :data:`LONG_PARTS` of *card* as its page's routes answer: ``{html, art, pictures}``,
    each only when the card has it."""
    media = card.get("media")
    parts = {**(media if isinstance(media, dict) else {}), "html": card.get("body_html")}
    return {k: v for k in ("html", "art", "pictures") if (v := parts.get(k))}


def enabled(cfg: Any = None) -> bool:
    """Whether the preview is on. ``False`` on any read failure and in an LTS build."""
    from kiro_crew.edition_locks import preview_on

    return preview_on(PREVIEW, cfg)


def preview_off() -> web.Response:
    """The refusal every decision-card route answers while the preview is off."""
    return web.json_response(
        {
            "error": "Turn on Decision cards in Settings > Developer > Feature previews.",
            "code": CODE_PREVIEW_OFF,
        },
        status=404,
    )


def claims_answer(body: dict) -> bool:
    """Whether a ``POST /api/chat`` body answers a decision card."""
    return body.get("origin") == ANSWER_ORIGIN


def caller_refusal(request: web.Request, body: dict) -> web.Response | None:
    """For a body that answers a decision card, the refusal of a caller that may not.

    The send runs it first, before it names, loads or reads the body's thread, so a
    caller it refuses learns nothing about the card or the chat: the answer is the
    same whether either exists. ``None`` for any other body and for a caller that may.
    """
    if not claims_answer(body):
        return None
    from kiro_crew.dashboard import card_send

    refused = card_send.caller_refusal(request)
    if refused is not None:
        card_send._audit(request, None, refused, source=ANSWER_ORIGIN)
    return refused


async def card_gate(
    request: web.Request,
    state: Any,
    slot: Any,
    body: dict,
    message: str,
    *,
    person: bool = True,
) -> tuple[bool, str, str | web.Response]:
    """``(card_origin, tag, text or refusal)`` for one ``POST /api/chat`` body.

    A Dashboard card's send is checked by ``card_send``; a decision card's answer is
    looked up on the card (``decision_cards.answer_gate``); any other send passes
    through with its own *message*, and the store module is not loaded for it.
    *person*: whether a person sent it. An answer is a person's press: one marked as
    an agent's or a script's send is refused, since only a person's send takes the
    path that writes the answer's row to disk before anything is told of it.
    """
    from kiro_crew.dashboard import card_send

    if claims_answer(body) and not person:
        refused = web.json_response(
            {
                "error": "a decision card is answered by a person, not an agent's send",
                "code": CODE_ANSWER_NOT_PERSON,
            },
            status=403,
        )
        card_send._audit(request, slot, refused, source=ANSWER_ORIGIN)
        return True, DECISION_TURN_PREFIX, refused
    if claims_answer(body) and _has_idempotency_key(request):
        # A retry under a key replays the first send's record, and a refused answer
        # leaves one too: the retry would answer success with nothing sent. The card
        # already refuses a second answer (``decision_card_answering``/``answered``).
        refused = web.json_response(
            {
                "error": "a decision card's answer is sent without an Idempotency-Key",
                "code": CODE_ANSWER_IDEMPOTENCY_KEY,
            },
            status=400,
        )
        card_send._audit(request, slot, refused, source=ANSWER_ORIGIN)
        return True, DECISION_TURN_PREFIX, refused
    if claims_answer(body):
        # The caller was checked at the top of the send (:func:`caller_refusal`).
        if not await asyncio.to_thread(enabled):
            off = preview_off()
            card_send._audit(request, slot, off, source=ANSWER_ORIGIN)
            return True, DECISION_TURN_PREFIX, off
        from kiro_crew.dashboard import decision_cards

        return await decision_cards.answer_gate(request, state, slot, body)
    if not card_send.claims_card_origin(body):
        return False, "", message
    refusal = await card_send.card_send_refusal(request, state, slot, message)
    return True, card_send.CARD_TURN_PREFIX, refusal if refusal is not None else message


async def answer_send_refusal(
    request: web.Request, state: Any, slot: Any, text: str, *, typed: bool = False
) -> web.Response | None:
    """A card send's checks for an answer, logged as one, without the page opt-in.

    *typed*: the owner's own words, so the text rules for a card's words do not apply.

    A decision card's buttons are drawn by the host from the card's own answers, not
    by a Bot's page, so the crewmate's ``dashboard_card_send`` switch does not apply.
    Nor is a busy thread refused: the answer is steered into its turn or queued for
    the next one, as the owner's composer send is (``decision_cards_busy``).
    """
    from kiro_crew.dashboard import card_send

    return await card_send.card_send_refusal(
        request,
        state,
        slot,
        text,
        require_opt_in=False,
        source=ANSWER_ORIGIN,
        busy_ok=True,
        typed=typed,
    )


def turn_text(request: web.Request, text: str, tag: str) -> str:
    """What a card send's turn carries: *tag*, then the card's cleaned words, or the
    owner's own typed reply exactly as typed, as the composer sends it."""
    from kiro_crew.dashboard import card_send

    return tag + text if request.get(ANSWER_TYPED_KEY) else card_send.card_turn_text(text, tag)


def audit_source(request: web.Request) -> str:
    """The SEL ``source`` of a card send: a decision card's when the gate admitted an answer."""
    from kiro_crew.dashboard import card_send

    return ANSWER_ORIGIN if request.get(ANSWER_REQUEST_KEY) else card_send.CARD_ORIGIN


def _has_idempotency_key(request: web.Request) -> bool:
    from kiro_crew.shared_crew.admission_gate import IDEMPOTENCY_HEADER

    headers = getattr(request, "headers", None)
    return bool(headers is not None and str(headers.get(IDEMPOTENCY_HEADER, "")).strip())


def answer_send_id(request: web.Request, client_id: str | None) -> str | None:
    """The send id an answer's row carries: minted by the gateway, one per press.

    A restart's recovery of accepted work tells the answer's row by this id. The
    client's own id is not used: a retry of a refused answer under the same id would
    match the first press's row, if that one landed, and the retry would be dropped.
    The tray draws the answer from its echo, which needs an id but not its own.
    """
    if not request.get(ANSWER_REQUEST_KEY):
        return client_id
    import uuid

    return f"dc-{uuid.uuid4().hex}"


async def settle_after(
    request: web.Request, send: Callable[[web.Request], Awaitable[web.StreamResponse]]
) -> web.StreamResponse:
    """Run *send*, then settle the decision card it reserved, if it reserved one."""
    try:
        resp = await send(request)
    except BaseException:
        if request.get(ANSWER_REQUEST_KEY) is not None:
            from kiro_crew.dashboard import decision_cards

            await decision_cards.after_chat_send(request, None)
        raise
    if request.get(ANSWER_REQUEST_KEY) is not None:
        from kiro_crew.dashboard import decision_cards

        await decision_cards.after_chat_send(request, resp)
    return resp


def mark_row(request: web.Request, row_meta: dict[str, Any]) -> None:
    """Stamp the user row of a decision answer with the card it answers."""
    card_id = request.get(ANSWER_REQUEST_KEY)
    if card_id:
        row_meta[DECISION_CARD_ID_META_KEY] = card_id
        open_id = request.get(ANSWER_OPEN_KEY)
        if open_id:
            row_meta[DECISION_CARD_OPEN_META_KEY] = open_id
        face = request.get(ANSWER_FACE_KEY)
        if face:
            row_meta[DECISION_CARD_FACE_META_KEY] = face


def note_committed(request: web.Request) -> None:
    """Mark that the answer's user row is being written into its thread.

    Called just before the append, past every refusal of chat admission. An error
    after this mark keeps the card ``sending``: only its row on disk finishes it.
    """
    if request.get(ANSWER_REQUEST_KEY):
        request[ANSWER_COMMITTED_KEY] = True


def is_answer(request: web.Request) -> bool:
    """Whether this send's user row answers a decision card (:func:`note_committed` ran)."""
    return bool(request.get(ANSWER_COMMITTED_KEY))


def answer_row(slot: Any, content: str, cls: str, meta: dict[str, Any]) -> dict[str, Any]:
    """An answer's user row as ``slot.append`` would make it, without appending it.

    The row is written to disk first (:func:`write_answer_row`) and appended with the
    same ``ts`` and ``mid`` once it is there, so nothing reads or tells it before.
    """
    from kiro_crew.history import mint_row_mid
    from kiro_crew.shared_crew.attribution import with_request_author

    meta = {**(with_request_author(meta) or {}), "mid": mint_row_mid()}
    row = {"role": "user", "content": content, "cls": cls, "ts": "", "meta": meta}
    _stamp(row, slot.messages, slot)
    return row


def _stamp(row: dict[str, Any], window: list[dict], slot: Any) -> None:
    """Give *row* the ``ts`` an append after *window* would: after its tail and the disk's."""
    from datetime import datetime, timezone

    from kiro_crew.history import latest_transcript_ts, monotonic_transcript_ts

    last = window[-1].get("ts") if window else None
    row["ts"] = monotonic_transcript_ts(
        latest_transcript_ts(last, slot._disk_tail_ts), datetime.now(timezone.utc)
    )


#: How long an answer waits for its row to reach disk: a write that finds the thread's
#: transcript busy (another save of it in flight) is tried again until then.
ANSWER_ROW_WRITE_SECS = 2.0
#: The pause between two tries of a write that found the transcript busy.
_ANSWER_ROW_RETRY_SECS = 0.1
#: How many times the window is copied again when rows keep arriving while the answer
#: is stamped after it; past that the last copy is written.
_STAMP_TRIES = 20


def _save_answer_snapshot(
    state: Any, slot: Any, row: dict[str, Any], key: str, basis: Any, transcript: str = ""
) -> bool:
    """One try at writing the window plus the answer's *row* as *slot*'s thread.

    In a worker thread. The window is copied under the transcript lock, so every row a
    save of this thread wrote before is in the copy and none is written away; a busy
    transcript is one attempt, never the lock's own wait, so the bound holds.
    ``retired_rows=[]``: the snapshot removes nothing, so a row another writer appended
    is kept, as Regenerate's replace keeps it. The commit publishes itself under the
    lock as a swap that adds the row (``write_guards.publish_swap``): a save that copied
    the window before it re-takes its copy with the row instead of writing it away.
    """
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
    from kiro_crew.dashboard.slot_persistence import write_guards
    from kiro_crew.history_locks import HistoryLockBusy, lock_no_wait

    try:
        with lock_no_wait(), state.conversation_log._locked(key):
            if transcript:
                # Still the transcript the card was opened in: a chat that took its
                # name since is another one, and the answer is not written there.
                meta, readable = state.conversation_log.get_metadata_status(key)
                if not readable or str((meta or {}).get("created_at") or "") != transcript:
                    return False
            # The frozen-prefix count first, then the window, as the periodic save reads
            # them: a front trim between the two moves the count, and the save refuses.
            older = slot._disk_older_count
            # Stamped after the window it follows, so it never sorts before a row in it;
            # copied again when a row arrived between the copy and the stamp.
            for _ in range(_STAMP_TRIES):
                window = list(slot.messages)
                _stamp(row, window, slot)
                live = slot.messages
                if len(live) == len(window) and (not window or live[-1] is window[-1]):
                    break
            snapshot = [*window, row]
            swap = write_guards.AppliedSwap(
                retired=(),
                reply=row,
                swapped=row,
                added=(row,),
                after=window[-1] if window else None,
            )
            return bool(
                _save_slot_to_history(
                    state,
                    slot,
                    snapshot,
                    expected_history_key=key,
                    expected_disk_older_count=older,
                    expected_slot_name=slot.key,
                    retired_rows=[],
                    after_commit_under_lock=lambda: _publish_durable(state, key, slot, swap),
                    takeover_basis=basis,
                )
            )
    except HistoryLockBusy:
        return False


def _publish_durable(state: Any, key: str, slot: Any, swap: Any) -> None:
    """Make the committed answer row survive a power loss, then publish it.

    Runs under the transcript lock after the replace: the save synced the file, and
    the directory entry that names it is synced here, before the row is published and
    the answer acknowledged. Best-effort, because the replace has already committed
    the row; a filesystem that refuses a directory sync must not undo it.
    """
    from kiro_crew.atomic_write import fsync_dir
    from kiro_crew.dashboard.slot_persistence import write_guards

    fsync_dir(state.conversation_log._path(key).parent, best_effort=True)
    write_guards.publish_swap(slot, swap)


def _end_unreported_answer(slot: Any, row: dict[str, Any]) -> None:
    """End the swap a write of *row* published if memory will never append the row."""
    from kiro_crew.dashboard.slot_persistence import write_guards

    applying = slot._window_swap_applying
    if applying is not None and row in getattr(applying, "added", ()):
        write_guards.finish_swap(slot)


def append_answer_row(slot: Any, row: dict[str, Any]) -> dict[str, Any]:
    """Append the answer's *row*, now on disk, to the window: the same ``ts`` and ``mid``.

    Placed where the write put it, right after the window's last row when the write
    copied it: a row that arrived during the write stays after the answer, in memory
    as on disk, so the order and every ``ts`` are the ones already saved. Ends the
    swap its write published: memory shows the row from here on.
    """
    from kiro_crew.dashboard.slot_persistence import write_guards

    applying = slot._window_swap_applying
    ours = applying is not None and row in applying.added
    mid = row["meta"].get("mid")
    try:
        # A reader that loaded the thread from disk meanwhile (an idle chat's detail
        # imports rows the window lacks) already holds the row: it is not appended twice.
        held = next((m for m in slot.messages if (m.get("meta") or {}).get("mid") == mid), None)
        if held is not None:
            return held  # type: ignore[no-any-return]
        appended = slot.append("user", row["content"], row["cls"], ts=row["ts"], meta=row["meta"])
        window = slot.messages
        # Where the write put it: after the row it followed, or first when it followed none.
        at: int | None = None
        if ours and applying.after is None:
            at = 0
        elif ours:
            at = next(
                (i + 1 for i in range(len(window) - 2, -1, -1) if window[i] is applying.after),
                None,
            )
        if at is None:
            # The row it followed left the window (a front trim): it stays at the end,
            # after any row that arrived meanwhile, and that row is not saved.
            slot._disk_window_len = max(0, slot._disk_window_len - 1)
        elif window[-1] is appended and at < len(window) - 1:
            # One list operation, so a copy sees the row at its tail or in place,
            # never twice; a save that copied it at the tail puts it in place too
            # while the swap is applying (``apply_committed_swap``).
            window[at:] = [appended, *window[at:-1]]
        return appended  # type: ignore[no-any-return]
    finally:
        write_guards.finish_swap(slot)


async def write_answer_row(
    request: web.Request, state: Any, slot: Any, row: dict[str, Any]
) -> bool:
    """Write an answer's user *row* to its thread on disk before it enters the window.

    The card is on disk as ``sending`` already, and only that row settles it, so the
    row is appended, told to the tabs and answered by a turn only once it is durable.
    The write is the window as it stands under the transcript lock plus *row*, the
    private snapshot a rewind writes; a busy transcript is tried again for :data:`ANSWER_ROW_WRITE_SECS`. False
    when it never landed: nothing entered the window, the answer is refused
    (``checkpoint_failed``) and :func:`decision_cards.after_chat_send` opens the card
    again, under a new open (a write that raised after its rename may have landed it).
    True for any other send.
    """
    if not request.get(ANSWER_COMMITTED_KEY):
        return True
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.slot_persistence import write_guards
    from kiro_crew.dashboard.slot_registry import SlotRegistry

    loop = asyncio.get_running_loop()
    deadline = loop.time() + ANSWER_ROW_WRITE_SECS
    key = slot_history_key(slot)
    while True:
        if state._slots.get(slot.key) is not slot or getattr(slot, "is_closing", False):
            break
        basis = SlotRegistry.open_takeover_basis(state, slot.key)
        written = False
        save: asyncio.Future[bool] | None = None
        try:
            save = asyncio.ensure_future(
                asyncio.to_thread(
                    _save_answer_snapshot,
                    state,
                    slot,
                    row,
                    key,
                    basis,
                    str(request.get(ANSWER_TRANSCRIPT_KEY) or ""),
                )
            )
            # A close of this thread waits for the write, as it waits for a rewind's.
            write_guards.register_guarded_history_write(slot, save)
            written = await asyncio.shield(save)
        except Exception:
            logger.warning("decision card answer row: write failed", exc_info=True)
        finally:
            SlotRegistry.close_takeover_basis(state, basis)
            if not written:
                # A write that committed but did not report it (it raised after its
                # rename, or this send was cancelled while it ran): memory never takes
                # the row, so later saves must not add it either.
                if save is None or save.done():
                    _end_unreported_answer(slot, row)
                else:
                    save.add_done_callback(lambda _f: _end_unreported_answer(slot, row))
        if written:
            return True
        if loop.time() >= deadline:
            break
        await asyncio.sleep(_ANSWER_ROW_RETRY_SECS)
    logger.warning("decision card answer row not written; the answer is refused")
    request[ANSWER_COMMITTED_KEY] = False
    request[ANSWER_UNWRITTEN_KEY] = True
    return False


def chat_built(state: Any, slot: Any) -> None:
    """*slot* was read from its file: the answers its cards keep go back to its queue soon.

    Only a store this gateway has read already can say so; startup asks for all of them.
    """
    if any(DECISION_CARD_ID_META_KEY in (e.get("meta") or {}) for e in slot._queue):
        from kiro_crew.dashboard import decision_cards_kept

        decision_cards_kept.built_with(slot)
    store = getattr(state, "_decision_card_store", None)
    if store is not None and any(rec["slot"] == slot.key for rec in store.sending()):
        from kiro_crew.dashboard import decision_cards

        decision_cards.schedule_settle(state, 0.0)


def on_preview_change(state: Any, change: Any) -> None:
    """The ``dashboard.feature_previews`` applier: turned on, settle as startup would."""
    if enabled(change.new) and (change.old is None or not enabled(change.old)):
        from kiro_crew.dashboard import decision_cards

        decision_cards.schedule_settle(state, 0.0)
