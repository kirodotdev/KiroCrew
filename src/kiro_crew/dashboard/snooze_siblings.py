"""Live tabs on one transcript share one snooze.

Two live tabs can hold the same transcript (a result tab minted next to an origin
tab that is still open). The snooze is stored once, on the transcript's metadata
line, so a change made through one tab has to reach the other live tabs, or a
tab still holding the old due time acts on it. The snooze route and the wake both
write the pair through :func:`write_snooze_pair`, which changes only the pair's two
keys. Only an executor future that returns without an exception applies its pair
in live memory. The caller then calls :func:`sync_snooze_siblings`. If the line
rename lands but the directory sync fails, the callback unstamps every live tab
on that transcript so the hydrate batch reads the line.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard import snooze_values
from kiro_crew.dashboard.chat_utils import slot_history_key, transcripts_share_file
from kiro_crew.dashboard.slot_persistence.write_guards import (
    _same_transcript,
    register_guarded_history_write,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

#: The slot-patch fields that carry the snooze pair.
PAIR_FIELDS = ("snoozed_until", "snooze_woke_at")


async def hydrate_snooze(state: DashboardState, slot: _ChatSlot, history_key: str) -> bool | None:
    """Give *slot* the snooze pair that the line of *history_key* holds, and stamp it.

    The caller holds ``_slot_meta_txn_lock``, so no route or wake commit lands
    between this read and the caller's next step. A live tab's copy of the pair
    is trusted only while ``slot._snooze_key`` equals the slot's current
    transcript, and only this read, a route commit, a wake commit and
    :func:`sync_snooze_siblings` set it. Any binder or seeder can leave a copy that
    differs from the line, so a consumer calls this first and decides from the
    result.

    *history_key* is the transcript the caller captured before this read. The
    answer is ``None`` when the slot was replaced or rebound during the read: the
    caller then does nothing, and the next tick judges the slot against its new
    binding. Otherwise it says whether the pair changed. A read that fails, for
    any reason, leaves the slot unstamped (``False``), whatever stamp it held
    before: the stamp is cleared first, so the caller sees the failure from the
    stamp alone. A transcript with no line yet has no snooze, so the slot takes
    the unset pair and is stamped. A patch goes out only when the pair changed.
    """
    slot._snooze_key = None
    log = state.conversation_log
    if log is None:
        return False
    try:
        meta, readable = await asyncio.to_thread(log.get_metadata_status, history_key)
    except Exception:
        logger.warning("snooze read of slot=%s could not read its line", slot.key, exc_info=True)
        meta, readable = None, False
    # No await between this recheck and the caller's next step.
    if state._slots.get(slot.key) is not slot or slot_history_key(slot) != history_key:
        logger.info("snooze read of slot=%s skipped; it was rebound during the read", slot.key)
        return None
    if not readable:
        return False
    stored = snooze_values.line_pair(meta)
    changed = (slot.snoozed_until, slot.snooze_woke_at) != stored
    slot.snoozed_until, slot.snooze_woke_at = stored
    slot._snooze_key = history_key
    if changed:
        state.push_slot_patch(slot.key, PAIR_FIELDS)
        logger.info("snooze read of slot=%s replaced its copy with its line's pair", slot.key)
    return changed


async def write_snooze_pair(
    state: DashboardState,
    slot: _ChatSlot,
    history_key: str,
    pair: tuple[float | None, float | None],
    *,
    expected: tuple[float | None, float | None] | None = None,
    same_file: set[str] | None = None,
    apply: Callable[[], None],
) -> str | None:
    """Write *pair* as the only change to the line of *history_key*; ``None`` once committed.

    Only ``snoozed_until`` and ``snooze_woke_at`` change, so a mark another live tab
    on the transcript saved (``pinned``, ``muted``, a folder) stays as it is. A
    ``None`` member is written as JSON null, which every reader takes as unset.
    The read, guard and write run off the loop under the transcript lock every
    save takes (``update_metadata_if``), so a concurrent save either commits
    first and is then changed only in these two keys, or commits after and
    carries the new pair (``metadata_line.snooze_fold``). The loop applies the
    live pair from a future callback only when the future returns without an
    exception and *slot* still names the written transcript. If the future
    raises, the callback unstamps every live tab on that transcript because the
    rename can already have published the pair. A shutdown cancel does not split
    the slot from its line: the write is shielded and the callback runs when the
    future settles.

    The write takes the same fence and registry as the turn marker
    (``chat_turn/turn_marker.py``). A close raises ``is_closing``, waits for the
    futures in ``_guarded_history_writes`` and only then pops the name, and Clean
    up defers a tab that has one pending. The fence is read with no suspension
    before the registration, so either the fence comes first and this refuses, or
    the registration comes first and the retraction sees the write.

    Otherwise returns why nothing was written: ``"closing"`` (*slot* is being
    closed; nothing is dispatched and the slot is not marked dirty), ``"no line"``
    (the transcript has no metadata line yet; nothing is created), ``"rebound"``
    (*slot* left the map or its transcript), ``"gone"`` (the line belongs to a
    newer transcript generation), ``"moved"`` (the line holds a pair other than
    *expected*) or ``"not written"`` (a legacy file whose first line is a row).
    Raises ``OSError`` when the line could not be read or the durable write
    failed, so the guard never ran or durability is unconfirmed. A failure after
    the rename can leave the pair on the line; the callback unstamps its live
    tabs so hydration reads that line.
    Called under ``_slot_meta_txn_lock``.
    """
    log = state.conversation_log
    if log is None:
        raise OSError(f"snooze write of slot={slot.key}: no conversation log")
    if getattr(slot, "is_closing", False):
        return "closing"
    observed_key = str(getattr(slot, "_disk_meta_key", "") or history_key)
    known_created = (
        str(getattr(slot, "_disk_meta_created_at", "") or "")
        if _same_transcript(observed_key, history_key)
        else ""
    )
    if same_file is not None:
        same_file.clear()
    spellings = (
        {
            other_history_key
            for other in list(state._slots.values())
            if other is not slot
            and (other_history_key := slot_history_key(other)) != history_key
            and transcripts_share_file(other_history_key, history_key)
        }
        if same_file is not None
        else set()
    )
    outcome: dict[str, Any] = {"ran": False, "reason": None, "committed": False}

    def _guard(meta: dict) -> bool:
        outcome["ran"] = True
        if not meta:
            outcome["reason"] = "no line"
        elif state._slots.get(slot.key) is not slot or slot_history_key(slot) != history_key:
            outcome["reason"] = "rebound"
        elif (
            known_created
            and (created_at := str(meta.get("created_at") or ""))
            and created_at != known_created
        ):
            outcome["reason"] = "gone"
        elif expected is not None and snooze_values.line_pair(meta) != expected:
            outcome["reason"] = "moved"
        if outcome["reason"] is None and same_file is not None and spellings:
            written_path = log._path(history_key)
            same_file.update(key for key in spellings if log._path(key) == written_path)
        return outcome["reason"] is None

    def _commit() -> None:
        outcome["committed"] = True

    def _on_done(write: asyncio.Future[Any]) -> None:
        if write.cancelled():
            return
        if write.exception() is not None:
            affected = {history_key, *(same_file or ())}
            for other in list(state._slots.values()):
                if slot_history_key(other) in affected:
                    other._snooze_key = None
            return
        if (
            outcome["committed"]
            and state._slots.get(slot.key) is slot
            and slot_history_key(slot) == history_key
        ):
            apply()

    fields = {"snoozed_until": pair[0], "snooze_woke_at": pair[1]}
    # A future, not a task: a shutdown that cancels every task does not reach it,
    # so it completes with its thread and leaves the registry only then.
    write = asyncio.get_running_loop().run_in_executor(
        None,
        functools.partial(
            log.update_metadata_if,
            history_key,
            fields,
            _guard,
            require_write=True,
            durable=True,
            after_commit_under_lock=_commit,
        ),
    )
    # Register this before the guarded-write discard callback. A committed pair
    # reaches a still-bound live slot before the registry can look empty.
    write.add_done_callback(_on_done)
    register_guarded_history_write(slot, write)
    await asyncio.shield(write)
    if not outcome["ran"]:
        raise OSError(f"snooze write of slot={slot.key} skipped: {history_key} is unreadable")
    if outcome["committed"]:
        return None
    return outcome["reason"] or "not written"


def sync_snooze_siblings(
    state: DashboardState,
    slot: _ChatSlot,
    history_key: str,
    pair: tuple[float | None, float | None],
    same_file: set[str],
) -> list[str]:
    """Copy the committed *pair* onto every other live slot on the same file.

    *history_key* is the key the caller captured before its write, the one the
    write changed. *same_file* contains the other key spellings that resolved
    under the write lock to that file. A rebind of *slot* after the commit then
    cannot move tabs on another transcript file. Only an exact-key match is
    stamped with *history_key*. A tab under another spelling stays unstamped so
    the hydrate batch reads its own line.

    The caller supplies *pair* because ``seed_adopted_cron_tab`` can replace the
    slot's live copy while the write runs. Returns the keys of the slots that
    changed, so the caller publishes a slot patch for each. Only live memory
    changes, and the line already holds the pair. Call it on the event loop under
    ``_slot_meta_txn_lock``, after the :func:`write_snooze_pair` that committed the pair.
    """
    moved: list[str] = []
    for other in list(state._slots.values()):
        if other is slot:
            continue
        other_history_key = slot_history_key(other)
        if other_history_key != history_key and other_history_key not in same_file:
            continue
        same = (other.snoozed_until, other.snooze_woke_at) == pair
        other.snoozed_until, other.snooze_woke_at = pair
        other._snooze_key = history_key if other_history_key == history_key else None
        if not same:
            moved.append(other.key)
    return moved
