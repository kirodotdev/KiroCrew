"""A live YOLO from before the security-modes redesign becomes Trust on all chats.

Before the redesign, YOLO was picked in the chat picker and reached every chat.
It is now set in Settings > Security, where it also approves the deny rules the
owner turned on. A grant the earlier release kept for the next boot (a
``kept_grants.YOLO_RECORD`` with no ``scope`` field: ``kept_yolo``) is not put
back as the new YOLO. Instead:

1. ``kept_yolo`` records the move here (:func:`mark`) and restores no grant;
2. once the chats are back (:func:`apply_pending`), All chats is set to Trust
   (``dashboard.default_approval_mode``) and every open chat the owner drives
   with no pick of its own takes Trust (no press asked for it, so a chat's own
   pick keeps its mode);
3. the dashboard shows a one-time banner (:func:`notice_pending`) until the owner
   closes it (:func:`dismiss`). It says the old YOLO is now Trust on all chats
   with no 6 hour timer, that Trust asks once a session about irreversible cloud
   commands and most deny rules, and that the YOLO in Settings asks about only a
   few deny rules (those held for a person). When the installed policy denies
   ``trust`` (an LTS ``approval_modes`` rule), the chats stay on Normal and the
   banner says so instead (:func:`notice_kept_normal`).

A declared YOLO (``agent.dangerously_skip_permissions``, ``gateway --approval
yolo``) was never recorded, is armed again by every boot, and stays the
whole-gateway YOLO: no move, no banner.

The record is signed and lives in the masked kept-grants folder, so no agent can
write one to turn Trust on. A stop the user chose clears it with the other kept
records (``kept_grants.boot_verdict``): a move not applied before that stop never
runs at a later boot, and its banner is not shown.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from typing import Any

from kiro_crew import kept_grants

logger = logging.getLogger(__name__)

RECORD = kept_grants.MIGRATION_RECORD
_KIND = "yolo_migration"

_lock = threading.Lock()
#: ``None`` until read once; then the body this process holds.
_cached: dict[str, Any] | None = None
#: An All chats press happened in this process: a move marked or applied after it
#: would overwrite the owner's newer pick, so none is (:func:`cancel`).
_pressed = False
#: A cancel whose drop the disk refused: the record may still name the move, so
#: every later cancel tries the drop again instead of reading this process's state.
_drop_unsaved = False
#: Moves on with every change of the record or of :data:`_pressed`: :func:`restore`
#: puts a dropped move back only while nothing changed since its drop.
_generation = 0
#: The source of a boot :func:`mark` that a press turned away, for :func:`restore` to
#: record when that press's write never landed.
_skipped_mark: str | None = None
_STATE_ATTR = "_yolo_migration_lock"


def _read() -> dict[str, Any]:
    with _lock:
        return _read_held()


def _read_held() -> dict[str, Any]:
    """:func:`_read` with :data:`_lock` held."""
    global _cached
    if _cached is None:
        # After a stop the user chose no move runs, whether or not the boot
        # verdict could delete the record (decided once per process).
        stopped = kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP
        body = {} if stopped else (kept_grants.read_record(RECORD, _KIND) or {})
        _cached = {
            "apply": body.get("apply") is True,
            "notice": body.get("notice") is True,
            "normal": body.get("normal") is True,
        }
    return dict(_cached)


def _write(apply: bool, notice: bool, normal: bool = False) -> bool:
    """Make the record hold this state. Returns whether the disk holds it."""
    with _lock:
        return _write_held(apply, notice, normal)


def _write_held(apply: bool, notice: bool, normal: bool = False) -> bool:
    """:func:`_write` with :data:`_lock` held.

    A write the disk refused leaves this process holding what the disk still holds,
    so the caller can report it and a later call can try again. The one exception
    is a move cancelled or done (``apply`` False): this process never runs it
    again, whatever the disk kept, since a run now would overwrite a newer pick.
    Only a restart reads the old record, and the caller says so (not saved).
    """
    global _cached, _drop_unsaved, _generation
    _generation += 1
    previous = _cached
    body = {"apply": apply, "notice": notice, "normal": normal}

    def _publish() -> None:
        global _cached
        _cached = body

    # Persist, then publish (``kept_grants.commit_then_publish``): this process
    # holds the new state only once the disk does, directory sync included.
    saved = (
        kept_grants.commit_then_publish(
            RECORD,
            _KIND,
            lambda: body if (apply or notice) else None,
            lock=contextlib.nullcontext(),
            still=lambda: True,
            publish=_publish,
        )
        is True
    )
    if apply or notice:
        if not saved and not apply:
            # The move is done: an old record left in place would run it again
            # at the next boot, over a mode the owner picked since. Losing the
            # banner is the safe side, and is still reported as not saved.
            logger.warning("Could not record the YOLO move as done; dropping the record")
            if kept_grants.remove_record(RECORD):
                _cached = {"apply": False, "notice": False, "normal": False}
                # The unlink holds across a power loss only once its directory is
                # synced: until then the drop stays unsaved and a later cancel retries.
                try:
                    kept_grants._sync_dir(kept_grants.kept_dir(), best_effort=False)
                    _drop_unsaved = False
                except OSError:
                    logger.warning("Could not sync the YOLO move record's removal", exc_info=True)
                    _drop_unsaved = True
                return False
    if not apply:
        # A drop of the move the disk refused leaves a record that may still name
        # it: every later cancel tries the drop again (:func:`cancel`).
        _drop_unsaved = not saved and (_drop_unsaved or previous is None or previous["apply"])
    if not saved:
        logger.warning("Could not save the YOLO move record")
        if not apply and previous is not None:
            # A banner this write owed is still shown here; one it closed stays
            # owed, so closing it again retries.
            _cached = {
                "apply": False,
                "notice": notice or previous["notice"],
                "normal": normal if notice else previous["normal"],
            }
        else:
            _cached = previous
    return saved


def mark(source: str) -> bool:
    """Record that the previous process's YOLO moves to Trust on all chats. Never raises.

    Not after an All chats press in this process: that press is the newer pick.
    Returns whether the move is on disk: a refused write leaves no move, so the old
    YOLO is not put back and Trust is not set (fewer grants, never more).
    """
    global _skipped_mark
    try:
        with _lock:
            # Checked and written in one step, so a press cannot slip between.
            if _pressed:
                # Kept, so a drop whose write never landed (:func:`restore`) records it.
                _skipped_mark = source
                return False
            # No banner yet: it is shown only with the move's outcome (:func:`apply_pending`).
            if not _write_held(True, False):
                return False
        _audit_mark(source)
    except Exception:
        logger.warning("Could not record the YOLO move to Trust on all chats", exc_info=True)
        return False
    return True


def _audit_mark(source: str) -> None:
    """The audit row of a recorded move. MAY RAISE (the SEL write)."""
    from kiro_crew.safety_override import sel

    sel().log_api_access(
        caller="dashboard:yolo_migration",
        operation="mode_change:yolo",
        outcome="disabled",
        resources=f"migrated_to_trust_all_chats, source:{source}",
    )


def pending() -> bool:
    """Whether a move is recorded and not yet applied. MAY BLOCK on the first read."""
    return _read()["apply"]


def _held_view() -> dict[str, Any] | None:
    """What this process holds, read WITHOUT :data:`_lock`; ``None`` before the first read.

    The status frame reads this on the event loop, where waiting on the lock a
    record write holds across disk I/O would stall every chat. ``_cached`` is only
    ever replaced or filled in under the lock, so a read here sees one state.
    On the loop a cold read reads nothing: the boot's move (:func:`apply_pending`,
    off the loop) reads the record first and the next frame carries it.
    """
    held = _cached
    if held is not None:
        return held
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return _read()
    return None


def notice_pending() -> bool:
    """Whether the banner is still owed. A memory read, never a lock wait on the loop."""
    held = _held_view()
    return bool(held and held.get("notice"))


def notice_kept_normal() -> bool:
    """Whether the owed banner says the chats stayed on Normal (the policy denies Trust)."""
    held = _held_view()
    return bool(held and held.get("notice") and held.get("normal"))


def cancel(undo: list[Any] | None = None) -> bool:
    """The owner pressed All chats or turned YOLO off: no old-YOLO move runs, now or later.

    The press or the Off is newer, so a move recorded and not applied yet is dropped
    with its banner, and one a later boot step would mark is never marked
    (:func:`mark`). Returns False when the drop could not be saved, so the press
    says a restart may bring the move back. Called under the All chats lock. Read,
    marked and dropped in one hold of :data:`_lock`, so a boot :func:`mark` cannot land
    between the read and the drop. *undo*, when given, receives what the drop changed,
    for :func:`restore`. MAY BLOCK (one read, one unlink).
    """
    global _pressed, _generation
    with _lock:
        was_pressed, _pressed = _pressed, True
        _generation += 1
        prior = _read_held()
        attempted = prior["apply"] or _drop_unsaved
        dropped = _write_held(False, False) if attempted else True
        if undo is not None:
            # Kept even when the disk refused the drop: the record may then hold either.
            undo.append((was_pressed, prior if attempted else None, _generation))
        return dropped


def restore(undo: list[Any]) -> bool | None:
    """Put back what :func:`cancel` dropped into *undo*, for a write it was made for that
    did not land: the move, its banner and the unpressed state. Only while nothing
    changed since (a mark, a dismiss, the move run, another drop): a newer change
    stands. Returns True when it is back as it was, None when a newer change stood, and
    False when the disk refused it. Called under the All chats lock. MAY BLOCK (one write)."""
    global _pressed, _generation, _skipped_mark
    if not undo:
        return True
    was_pressed, prior, generation = undo.pop()
    with _lock:
        if _generation != generation:
            return None
        if prior is not None and not _write_held(prior["apply"], prior["notice"], prior["normal"]):
            return False
        _pressed = was_pressed
        _generation += 1
        replay, _skipped_mark = (None if was_pressed else _skipped_mark), None
        if replay is None:
            return True
        # A boot mark the drop turned away while it stood is recorded now.
        if not _write_held(True, False):
            return False
    try:
        _audit_mark(replay)
    except Exception:  # noqa: BLE001 -- the move is recorded; the audit failure is logged
        logger.warning("Could not audit the YOLO move to Trust on all chats", exc_info=True)
    return True


def dismiss() -> bool:
    """The owner closed the banner. Returns whether that is saved. MAY BLOCK (one unlink or write).

    Not saved: the banner stays owed in this process too, so closing it again retries.
    """
    state = _read()
    return _write(state["apply"], False)


async def apply_pending(state: Any) -> bool:
    """Apply a recorded move once the chats are back. Returns whether it ran.

    Runs at most once per record: the first caller after both the YOLO restore
    and the chats restore. Never raises.
    """
    lock = getattr(state, _STATE_ATTR, None)
    if lock is None:
        lock = asyncio.Lock()
        setattr(state, _STATE_ATTR, lock)
    async with lock:
        try:
            if not getattr(state, "_chat_trust_restored", False):
                return False
            if not await asyncio.to_thread(pending):
                return False
            from kiro_crew.approval_mode_policy import session_mode_permitted
            from kiro_crew.dashboard.mode_scope import (
                _all_chats_lock,
                _write_default,
                all_chats_plan,
                apply_all_chats,
                plan_pick,
                save_widening,
            )
            from kiro_crew.safety_override import safety_override

            # A live gateway grant (a declared YOLO this start armed) is the one in
            # force; the Trust writes would end it, so the move is dropped, with
            # no banner about a move that did not happen. So is a move after any
            # off-switch since this process started (``_off_epoch``, which nothing
            # in boot moves): a Slack, Teams or Webex ``/yolo off``, a Normal pick,
            # Settings, all newer than the old YOLO.
            if safety_override().has_grant() or safety_override()._off_epoch != 0:
                if not await asyncio.to_thread(_write, False, False):
                    _not_saved(state)
                return False
            moved = session_mode_permitted("trust")
            if moved:
                # As an All chats press: a press the owner makes meanwhile waits and
                # runs after it, so the owner's newer pick is the one that stands.
                async with _all_chats_lock(state):
                    if not await asyncio.to_thread(pending):
                        return False  # a press before the move cancelled it (:func:`cancel`)
                    # No press asked for it: a chat's own pick keeps its mode.
                    plan = await all_chats_plan(state, own_picks=False)

                    def _no_off_since_start() -> bool:
                        return safety_override()._off_epoch == 0

                    saved = plan_pick(state, plan, also=_no_off_since_start)
                    if not await save_widening(
                        state,
                        [slot for slot, _ in plan],
                        "trust",
                        owner_set=True,
                        pick=saved,
                        own_pick=False,
                    ):
                        if not _no_off_since_start():
                            # An off-switch landed while the move saved: it is newer.
                            await asyncio.to_thread(_write, False, False)
                            return False
                        # Saved before it takes effect: the move stays owed and runs
                        # at the next start, as a refused All chats press would.
                        _not_saved(state)
                        return False
                    try:
                        if not _no_off_since_start():
                            # An off-switch landed while the move saved: it is newer.
                            await asyncio.to_thread(_write, False, False)
                            return False
                        written = await _write_default("trust", still=_no_off_since_start)
                        if written is None:
                            # An off-switch landed while the default waited for the
                            # config lock: it is newer, so the move writes nothing.
                            await asyncio.to_thread(_write, False, False)
                            return False
                        if not written:
                            _not_saved(state)
                        await apply_all_chats(
                            state, "trust", saved=saved, plan=plan, still=_no_off_since_start
                        )
                    finally:
                        saved.release()
            # The banner says what the old YOLO became: Trust on all chats, or
            # Normal when the policy denies Trust.
            if not await asyncio.to_thread(_write, False, True, not moved):
                # The move ran; a restart may run it again over a newer pick.
                _not_saved(state)
            state.push_slots_update()
            return True
        except Exception:
            logger.warning("Could not move the old YOLO to Trust on all chats", exc_info=True)
            return False


def _not_saved(state: Any) -> None:
    """Say the move record may not be saved (the not-saved safety notice). Never raises."""
    try:
        state.notify(
            "safety", "An approval-mode change may not be saved to disk", kept_grants.NOT_SAVED
        )
    except Exception:
        logger.debug("Could not show the not-saved notice", exc_info=True)


def _reset_for_tests() -> None:
    global _cached, _pressed, _drop_unsaved, _generation, _skipped_mark
    with _lock:
        _cached = None
        _pressed = False
        _drop_unsaved = False
        _generation = 0
        _skipped_mark = None
