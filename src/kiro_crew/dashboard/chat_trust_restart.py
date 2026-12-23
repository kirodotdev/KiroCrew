"""A chat's approval mode kept across a gateway exit the user did not choose.

An owner's Trust, Trust reads and Approve for me on a chat (``_ChatSlot._trust`` /
``._trust_reads`` / ``approve_for_me.approve_for_me_keys``), whether a Trust is the
owner's own (``_trust_owner_set``, which lets it answer override cards), and whether
the chat's mode is its own pick rather than the All chats default
(``_mode_own_pick``, recorded for a Normal pick too) stay on across every exit the
user did not choose: the in-place re-exec behind the
dashboard Restart button and an applied update, ``kirocrew restart``, a supervisor
relaunch after a crash or kill, and a host reboot. A stop the user chose ends them
(``kept_grants.boot_verdict``). A chat that comes back without its mode is told why,
because a loop or a long task left running in it would otherwise wait on an approval
prompt nobody is watching. A chat that kept its mode is told nothing: its tools run as
they did before the exit, so there is nothing to act on.

* :func:`record` writes the open chats that hold a mode or a clean wake mark to the signed
  ``kept_grants.CHATS_RECORD``. The periodic flush and the shutdown save call it off
  the event loop, and so does a write :func:`note_trust_changed` schedules right
  after any slot's mode changes (:func:`start_prompt_writer`), so a mode turned off
  just before a crash does not come back.
* :func:`arm` runs at boot before the restore: it takes the previous process's record
  and only then lets this process write.
* :func:`restore_or_report` runs after the restore. A kept chat gets its mode back
  (Approve for me goes back into the keys and its idle session is started again, so
  the engine switch is set when it next starts)
  through the picker's own writes, audited as ``mode_change:<mode>``, and its workers
  follow it the way a picker pick makes them. No note and no row says so. The chats
  that came back without their mode are reported off the boot path, in a task
  (:func:`_report_lost`): each gets the turned-off row with its button, and the bell
  gets one note per mode, which names the chat when only one lost it and the count
  when more did. The session list therefore never waits on a chat's window read.

Each entry also says whether the chat's job wakes were clean (``wake_clean``: nobody
but the owner and the chat's verified creator wrote in it), written by every record
write. A chat that holds no mode (one a gateway grant covers) is recorded for a clean
mark alone, with an empty mode. On the session recorded, the restore gives a clean
mark back with a kept mode it gives back, and to an entry it does not keep, which
gets no mode back; never when someone else wrote in the chat since the boot read it.
The session file never clears the mark.

Which chats are kept: an owner's chat whose mode is its own. Not kept, and reported
as today: an app-owned chat (``_app``, never recorded, because the app sets its mode
again), a worker whose posture its creator handed it (``_posture_inherited``, which
follows its creator again), a crewmate chat its Profile seeded (``_member_approval
_seeded``, seeded again at its next turn), and a Crew Mode card's crew-member trust
(``_trust_card_scoped``). A restore also needs the chat to address the same session
it did, and the ceiling in force to permit the mode (``session_mode_permitted``).

At report time a chat is skipped when a live auto-approve grant reaches it (a declared
one boot armed again before the restore), and a crewmate's conductor chat or worker
when its Profile (``agents.<name>.approval_mode``) seeds the recorded mode back at its
next turn (``crewmate_approval.seed_for_turn``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import threading
import weakref
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from kiro_crew import kept_grants
from kiro_crew.config.loader import config_dir
from kiro_crew.dashboard.system_notices import TRUST_KEPT_NOTICE_KIND, TRUST_RESET_NOTICE_KIND

logger = logging.getLogger(__name__)

#: The unsigned record an earlier release wrote at the data-home root. Read once, for
#: the turned-off notice only, and deleted.
LEGACY_RECORD_FILE = "chat_trust_held.json"

_RECORD_KIND = "chats"

#: A legacy record is far below this. The bound keeps a file this module did not write
#: from turning the boot read into an unbounded one.
_MAX_RECORD_BYTES = 256 * 1024

#: The per-state writer :func:`arm` attaches; its absence is what keeps
#: :func:`record` from writing before the previous record was taken.
_WRITER_ATTR = "_chat_trust_record"
#: Set by the booting gateway before it serves (:func:`expect_record`): until
#: :func:`arm` attaches the writer, a widening pick cannot be saved and is refused.
_EXPECTED_ATTR = "_chat_trust_expected"
#: The sessions an explicit pick touched since boot (:func:`note_mode_pick`).
_PICKS_ATTR = "_chat_trust_picks"
_ALL_SESSIONS = "*"
#: Set once this boot's restore has run (:func:`restore_or_report`).
_RESTORED_ATTR = "_chat_trust_restored"
#: The report task this boot's restore started (:func:`report_task`).
_REPORT_ATTR = "_chat_trust_report"

#: The turned-off chat row's ``meta["kind"]``, a wire value the dashboard keys its
#: localized card on (``TrustResetNoticeCard.tsx``). The card's one button sends the
#: row's ``meta["approval_mode"]`` through the picker's own route, so the person, not
#: this module, turns the mode back on. The row text stays the fallback for
#: readers that cannot localize.
ROW_KIND = TRUST_RESET_NOTICE_KIND
#: The ``meta["kind"]`` of the kept-mode row an earlier build wrote into a chat. This
#: module writes none; a transcript can still hold one, and the sidebar counts it as
#: neither activity nor unread (``system_notices.is_restart_notice``).
KEPT_ROW_KIND = TRUST_KEPT_NOTICE_KIND

#: The modes a chat can hold, with the name the chat's approval picker shows.
_MODE_LABELS = {"trust": "Trust", "trust_reads": "Read"}
#: Modes no row or note ever names, kept or lost: Approve for me, and a Normal the
#: owner picked on the chat itself (so All chats does not move it).
_QUIET_MODES = ("approve_for_me", "normal")
_RECORDED_MODES = (*_MODE_LABELS, *_QUIET_MODES)

#: How long a burst of mode changes settles before one record write.
_PROMPT_WRITE_SETTLE_S = 0.05


@dataclass
class _PromptTarget:
    """The booted state whose changes :func:`note_trust_changed` records, and its loop."""

    state: "weakref.ReferenceType[Any]"
    loop: asyncio.AbstractEventLoop
    scheduled: bool = False


_prompt_target: _PromptTarget | None = None


@dataclass(frozen=True, order=True)
class HeldMode:
    """One open chat that held an approval mode.

    *session* is the session the chat addressed and *keep* whether the mode is the
    owner's own and comes back after an exit the user did not choose. *wake_clean*
    says nobody but the owner and the chat's verified creator wrote in it
    (``_wake_foreign_wrote`` False), so its job wakes take its mode or a gateway
    grant again (``background_tasks.wake_follows_chat_mode``). An empty *mode*
    records that clean mark alone.
    """

    key: str
    mode: str
    session: str = ""
    keep: bool = False
    owner_set: bool = False
    own_pick: bool = False
    wake_clean: bool = False


@dataclass
class _Writer:
    # Serializes the writers, which run off the loop; held across the file write.
    lock: threading.Lock = field(default_factory=threading.Lock)
    # Orders a write's commit against a mode change. Held for a look at memory and
    # one rename or unlink, never across a write, so the loop may take it.
    commit: threading.Lock = field(default_factory=threading.Lock)
    # Bumped by every mode change; a write commits only while it is unchanged.
    gen: int = 0
    # What the record on disk holds: at arm, the verified record this boot took, so
    # the first sample that differs rewrites or removes it, even when nothing changes.
    written: frozenset[HeldMode] = frozenset()
    # The verified entries the boot restore has not resolved yet. Until it has, they
    # count as held, so a flush or a mode change in the boot window cannot drop a
    # grant a crash would then lose. An explicit pick or the restore's end clears it.
    pending: frozenset[HeldMode] = frozenset()
    # A widening pick's entries, saved before the pick takes effect (:func:`propose`)
    # and held in every write until it took effect or was refused.
    proposed: dict[str, HeldMode] = field(default_factory=dict)
    # Counts the record's renames and unlinks; ``synced`` is the count a directory sync
    # has made durable. Until they match, a power loss could bring an older record back.
    moves: int = 0
    synced: int = 0


def _held_mode(slot: Any) -> str:
    if getattr(slot, "_trust", False) is True:
        return "trust"
    if getattr(slot, "_trust_reads", False) is True:
        return "trust_reads"
    return ""


def _recorded_mode(state: Any, slot: Any) -> str:
    """What the record keeps for *slot*: its held mode, Approve for me, or an own Normal."""
    mode = _held_mode(slot)
    if mode:
        return mode
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys

    if _session_of(slot) in approve_for_me_keys(state):
        return "approve_for_me"
    return "normal" if getattr(slot, "_mode_own_pick", False) is True else ""


def _keepable(slot: Any) -> bool:
    """Whether *slot*'s mode is the owner's own pick on it (see the module docstring)."""
    return not (
        getattr(slot, "_posture_inherited", False)
        or getattr(slot, "_member_approval_seeded", False)
        or getattr(slot, "_trust_card_scoped", False)
    )


def _wake_clean(slot: Any) -> bool:
    """Whether *slot*'s wake mark is clean now (see :class:`HeldMode`), kept mode or not."""
    return getattr(slot, "_wake_foreign_wrote", True) is False


def _session_of(slot: Any) -> str:
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    try:
        return effective_session_key(slot)
    except Exception:
        return ""


def _held_now(state: Any) -> frozenset[HeldMode]:
    """The open chats that hold a mode or a clean wake mark now, among those a restart restores.

    A chat that holds no mode (one a gateway grant covers) is recorded for its clean
    mark alone, with an empty mode that is never kept.
    """
    building = getattr(state, "_slots_under_construction", ())
    held: set[HeldMode] = set()
    for key, slot in list(getattr(state, "_slots", {}).items()):
        # The same set ``open_slots.json`` keeps: an incognito or temporary chat
        # does not come back, so there is no chat to keep or tell.
        if getattr(slot, "memory_mode", "persistent") != "persistent" or key in building:
            continue
        # An app sets its own chat's mode again after a restart.
        if getattr(slot, "_app", ""):
            continue
        mode = _recorded_mode(state, slot)
        clean = _wake_clean(slot)
        # One entry per clean open chat; :func:`_chats_body` keeps the ones with no
        # mode inside the record's read bound.
        if mode or clean:
            held.add(
                HeldMode(
                    key,
                    mode,
                    _session_of(slot),
                    bool(mode) and _keepable(slot),
                    owner_set=mode == "trust" and getattr(slot, "_trust_owner_set", False) is True,
                    own_pick=getattr(slot, "_mode_own_pick", False) is True,
                    wake_clean=clean,
                )
            )
    return frozenset(held)


def _held_or_pending(state: Any, writer: _Writer) -> frozenset[HeldMode]:
    """What the record must hold: the live modes, each saved pick, each unresolved kept entry.

    Call with ``writer.commit`` held. A chat that holds a mode now is recorded as it
    is, unless a pick saved before it took effect (:func:`propose`) replaces it; a
    pending entry fills in only for a chat that holds none yet.
    """
    held = _held_now(state)
    if writer.proposed:
        held = frozenset(h for h in held if h.key not in writer.proposed) | frozenset(
            _live_mark(state, p) for p in writer.proposed.values()
        )
    if not writer.pending:
        return held
    pending = {p.key for p in writer.pending}
    # An entry with no mode (a clean mark alone) yields to the chat's pending one.
    held = frozenset(h for h in held if h.mode or h.key not in pending)
    keys = {h.key for h in held}
    return held | frozenset(_live_mark(state, p) for p in writer.pending if p.key not in keys)


def _live_mark(state: Any, entry: HeldMode) -> HeldMode:
    """*entry* with the wake mark its open chat holds now.

    A saved pick or a pending entry keeps its mode, never a stale mark: a write since
    it was saved marks it. A chat that is closed, or still waits on the boot restore
    (``_wake_mark_restored``), keeps the entry's own mark.
    """
    slot = getattr(state, "_slots", {}).get(entry.key)
    if slot is None or getattr(slot, "_wake_mark_restored", False) is True:
        return entry
    clean = _wake_clean(slot)
    return entry if entry.wake_clean is clean else replace(entry, wake_clean=clean)


def note_trust_changed() -> None:
    """Called by a slot's mode setter on every change. Safe on any thread.

    Does no file write: a change that takes a mode away unlinks the record at once
    (:func:`_drop_record_if_narrowed`), and the rewrite runs in the loop's executor.

    Schedules one record write on the booted gateway's loop (:func:`start_prompt_writer`),
    run in its executor after the burst settles, so a mode turned off moments before a
    crash is not restored by the next boot.
    """
    target = _prompt_target
    if target is None:
        return
    _drop_record_if_narrowed(target)
    try:
        target.loop.call_soon_threadsafe(_schedule_prompt_write, target)
    except RuntimeError:
        pass  # the loop is closed: the gateway is going, and its shutdown save records


def note_wake_mark_changed() -> None:
    """Schedule a record write for a changed wake mark. Safe on any thread.

    A chat the record holds clean that is now marked narrows it: the record goes first,
    as for a mode turned off (:func:`_drop_record_if_narrowed`), so a crash before the
    scheduled write cannot bring the clean mark back. The write records it, off the loop.
    """
    target = _prompt_target
    if target is None:
        return
    _drop_record_if_narrowed(target)
    try:
        target.loop.call_soon_threadsafe(_schedule_prompt_write, target)
    except RuntimeError:
        pass  # the loop is closed: the gateway is going, and its shutdown save records


#: The row a turn refused by :func:`foreign_write_saved` leaves in its chat (its notice
#: token is ``gateway_notice.GATEWAY_NOTICE_FOREIGN_WRITE_SAVE_FAILED``).
FOREIGN_WRITE_SAVE_FAILED_ROW = "Send this message again in a moment. The agent did not get it."


async def foreign_write_saved(state: Any, slot: Any) -> bool:
    """Whether no chats record on disk still holds marked *slot* clean, durably. Never raises.

    Read after someone else's input marked the chat (``deny_override.mark_wake_foreign``)
    and before that input reaches it. While the record still holds the chat clean (its
    unlink refused and its rewrite failed), or a rename or unlink of it is not durable
    yet, the next boot could clear the mark again, so the input waits. Each call tries
    the unlink and the rewrite again, then syncs the record's directory
    (``kept_grants.settle``) while a change to it is not durable. False on an error.
    """
    try:
        writer = getattr(state, _WRITER_ATTR, None)
        if not isinstance(writer, _Writer):
            return True  # not armed: this process wrote no record
        key = getattr(slot, "key", None)

        def held_clean() -> bool:
            with writer.commit:
                return any(h.key == key and h.wake_clean for h in writer.written)

        if held_clean():
            note_wake_mark_changed()
            if held_clean():
                return False
        with writer.commit:
            moves = writer.moves
            if moves <= writer.synced:
                return True
        if not await kept_grants.settle():
            return False
        with writer.commit:
            writer.synced = max(writer.synced, moves)
        return True
    except Exception:
        logger.warning("Could not check the chats record for a marked chat", exc_info=True)
        return False


def _drop_record_if_narrowed(target: _PromptTarget) -> None:
    """Delete the chats record now when a chat it holds has lost that mode.

    A mode turned off must not come back after a crash in the moment before the
    scheduled rewrite lands, so the record that would restore it goes on the
    changing thread, before the change is acknowledged; the rewrite then records
    the chats still holding a mode. Every change also bumps the writer's generation,
    so a write sampled before it is never put in place after it. Takes only the
    writer's commit lock, which no file write holds. Never raises.
    """
    try:
        state = target.state()
        writer = getattr(state, _WRITER_ATTR, None) if state is not None else None
        if not isinstance(writer, _Writer):
            return
        with writer.commit:
            writer.gen += 1
            held = list(_held_or_pending(state, writer))
            now = {(h.key, h.mode) for h in held}
            # Losing the owner's marker narrows too: a kept owner Trust answers
            # cards a Trust someone else set does not.
            owned = {(h.key, h.mode) for h in held if h.owner_set}
            # So does a clean mark lost: a boot would clear the chat's mark again.
            clean = {h.key for h in held if h.wake_clean}
            # Only an entry a boot would give back (``keep``) can bring a mode back
            # after a crash; dropping a report-only one takes nothing away, so the
            # rewrite alone replaces it and the other chats stay on disk meanwhile.
            # A chat with no open slot holds nothing a live change could take away
            # (a recorded chat whose tab did not come back), so it narrows nothing;
            # the next rewrite leaves it out.
            slots = getattr(state, "_slots", None)
            live = set(slots) if isinstance(slots, dict) else None
            if any(
                (
                    h.keep
                    and (
                        (h.key, h.mode) not in now or (h.owner_set and (h.key, h.mode) not in owned)
                    )
                )
                or (h.wake_clean and h.key not in clean)
                for h in writer.written
                if live is None or h.key in live
            ):
                # A refused unlink keeps what is on disk known, so the next
                # write tries again and an acknowledged change says not saved.
                if kept_grants.remove_record(kept_grants.CHATS_RECORD):
                    writer.written = frozenset()
                    writer.moves += 1
    except Exception:
        logger.debug("Could not drop the chats record after a mode change", exc_info=True)


def _schedule_prompt_write(target: _PromptTarget) -> None:
    if target.scheduled or target is not _prompt_target:
        return
    target.scheduled = True
    target.loop.call_later(_PROMPT_WRITE_SETTLE_S, _launch_prompt_write, target)


def _launch_prompt_write(target: _PromptTarget) -> None:
    target.scheduled = False
    state = target.state()
    if state is None or target is not _prompt_target:
        return
    target.loop.run_in_executor(None, record, state)


def record_acknowledged(state: Any) -> bool:
    """:func:`record` for a change about to be answered. Returns whether it is on disk.

    A write sampled before a newer mode change is refused at commit; it is tried
    again with a fresh sample for as long as each refusal follows a newer change,
    so the answered change is on disk before the answer. Each retry needs another
    mode change during the write, and mode changes are finite, so it ends. A write
    that fails with no newer change (no signing key, a full disk) returns False:
    trying again would fail the same way. Before :func:`arm` ran there is no record
    to keep yet, which is True. Never raises.
    """
    writer = getattr(state, _WRITER_ATTR, None)
    if not isinstance(writer, _Writer):
        return True
    while True:
        with writer.commit:
            gen = writer.gen
        if record(state):
            return True
        with writer.commit:
            if writer.gen == gen:
                logger.warning("Could not record the chats holding an approval mode")
                return False


def record(state: Any) -> bool:
    """Write which open chats hold an approval mode, when that set changed.

    Writes nothing before :func:`arm` ran on *state*, so this process cannot
    overwrite the previous process's record before it is read. Returns whether
    the record on disk now holds this sample (False: refused, failed or not
    armed). Never raises.
    """
    writer = getattr(state, _WRITER_ATTR, None)
    if not isinstance(writer, _Writer):
        return False
    try:
        # The flush thread, the shutdown thread and the prompt writer take turns, and
        # each commits only while no mode changed since its sample, so an older
        # sample never lands after a newer change.
        with writer.lock:
            with writer.commit:
                gen = writer.gen
                every = _held_or_pending(state, writer)
                # Only what fits is written, so ``written`` names only what is on disk.
                held = _fit(every)
                if held == writer.written:
                    return True

            # What the writer knows is on disk changes under the same lock as the
            # file, so a mode change that follows sees the record it must remove.
            moved = 0

            def _committed() -> None:
                nonlocal moved
                writer.written = held
                writer.moves += 1
                moved = writer.moves

            outcome = kept_grants.commit_then_publish(
                kept_grants.CHATS_RECORD,
                _RECORD_KIND,
                lambda: _chats_body(held),
                lock=writer.commit,
                still=lambda: writer.gen == gen,
                on_rename=_committed,
            )
            if outcome is True:
                # The directory sync after the rename made it and every earlier move durable.
                with writer.commit:
                    writer.synced = max(writer.synced, moved)
            if outcome is True and len(every) > len(held):
                # Once per record saved: those chats come back marked and ask.
                logger.warning(
                    "Kept chats record: left out %d clean wake marks to stay inside its size bound",
                    len(every) - len(held),
                )
            if outcome is False:
                with writer.commit:
                    if writer.written is held:
                        # Renamed, then its sync failed and the record was removed:
                        # nothing is on disk, so the next write writes again.
                        writer.written = frozenset()
            return outcome is True
    except Exception:
        logger.debug("Could not record the chats holding an approval mode", exc_info=True)
        return False


#: Room the envelope (version, kind, MAC) and JSON spacing take beside the entries.
_ENVELOPE_ROOM = 1024
#: The body's ``version`` for rows written under this release's rule: an entry that
#: is not kept carries its own clean wake mark. An older body's row that is not kept
#: is report-only, and its ``wake_clean`` is never read (:func:`_parse_chats`).
_CHATS_VERSION = 2


def _row(h: HeldMode) -> dict[str, Any]:
    return {
        "key": h.key,
        "mode": h.mode,
        "session": h.session,
        "keep": h.keep,
        "owner_set": h.owner_set,
        "own_pick": h.own_pick,
        "wake_clean": h.wake_clean,
    }


def _fit(held: frozenset[HeldMode]) -> frozenset[HeldMode]:
    """*held* without the entries with no mode that would push the record past its bound.

    The boot rejects a record over ``kept_grants._MAX_RECORD_BYTES``, and every mode
    in it, so a clean mark alone goes in only while it fits; an entry with a mode
    always does. A chat left out comes back marked.
    """
    # The record's own serialization (``kept_grants``), plus a separator per row.
    sizes = {h: len(json.dumps(_row(h), sort_keys=True)) + 2 for h in held}
    room = kept_grants._MAX_RECORD_BYTES - _ENVELOPE_ROOM
    room -= sum(size for h, size in sizes.items() if h.mode)
    kept: set[HeldMode] = set()
    for h in sorted(held):
        if not h.mode:
            if sizes[h] > room:
                continue
            room -= sizes[h]
        kept.add(h)
    return frozenset(kept)


def _chats_body(held: frozenset[HeldMode]) -> dict[str, Any] | None:
    """The record body for *held*; ``None`` (no record) when no chat is recorded."""
    if not held:
        return None
    return {"version": _CHATS_VERSION, "chats": [_row(h) for h in sorted(held)]}


def expect_record(state: Any) -> None:
    """Mark *state* as one whose boot keeps the chats record. Call before it serves."""
    setattr(state, _EXPECTED_ATTR, True)


class SavedPick:
    """The release :func:`propose` returns for a saved pick, naming the entries it saved."""

    def __init__(self, release: Callable[[], None], entries: tuple[HeldMode, ...]) -> None:
        self._release = release
        self.entries = entries

    def __call__(self) -> None:
        self._release()


def drop_proposals(
    state: Any,
    session: str,
    keep: tuple[HeldMode, ...] = (),
    still: Callable[[], bool] | None = None,
) -> None:
    """A newer pick began in chat *session*: an older pick's saved entries for it go.

    Called by ``mode_scope.begin_pick`` before the newer pick writes anything, and
    by an All chats press as it claims a chat (keeping the entries it saved itself,
    *keep*), so the newer write (a Normal included) never keeps an older Trust it
    overtook. The older pick is refused at its own apply (``still_live``). *still*,
    when given, is asked under the record lock: False drops nothing, so a press
    whose drop waited for the lock never removes a newer pick's entries. Never
    raises.
    """
    writer = getattr(state, _WRITER_ATTR, None)
    if not isinstance(writer, _Writer):
        return
    try:
        keys = {
            key
            for key, slot in list(getattr(state, "_slots", {}).items())
            if _session_of(slot) == session
        }
        # Always under the lock, even with nothing proposed yet: a save that read its
        # fence just before this pick moved the count is then ordered against it.
        with writer.commit:
            if still is not None and not still():
                return
            for key in keys & set(writer.proposed):
                if not any(writer.proposed[key] is entry for entry in keep):
                    del writer.proposed[key]
            writer.gen += 1
    except Exception:
        logger.debug("Could not drop an overtaken pick's saved entries", exc_info=True)


def propose(
    state: Any,
    slots: list[Any],
    mode: str,
    *,
    owner_set: bool,
    own_pick: bool | None = None,
    still: Callable[[], bool] | None = None,
) -> Callable[[], None] | None:
    """Save a pick that widens a chat's mode before it takes effect.

    *slots* are about to take *mode* (Trust, Trust reads or Approve for me), with
    *own_pick* the own-pick bit each will hold (``None``: the owner's pick is the
    chat's own, any other keeps the chat's bit; All chats passes False). *still*,
    asked under the writer's lock before the entries go in and after the write,
    says no newer pick began in those chats since the caller read them
    (``mode_scope.begin_pick`` moves the count before it drops older entries). Their
    entries go into the chats record first, durably (:func:`record_acknowledged`,
    through ``kept_grants.commit_then_publish``), and stay in every later write until
    the returned release runs, once the pick took effect or was refused. Returns
    ``None`` when the record could not be saved (no signing key, a full disk, a boot
    that has not run :func:`arm` yet): the caller then refuses the pick with a
    retryable error and changes nothing. A state no boot keeps a record for (no
    :func:`expect_record`) has nothing to save first.
    MAY BLOCK (one write and two syncs): call it off the event loop.
    """
    writer = getattr(state, _WRITER_ATTR, None)
    building = getattr(state, "_slots_under_construction", ())
    entries = {
        slot.key: HeldMode(
            slot.key,
            mode,
            _session_of(slot),
            _keepable(slot),
            owner_set=mode == "trust" and owner_set,
            own_pick=(
                (owner_set or getattr(slot, "_mode_own_pick", False) is True)
                if own_pick is None
                else own_pick
            ),
            wake_clean=_wake_clean(slot),
        )
        for slot in slots
        if getattr(slot, "memory_mode", "persistent") == "persistent"
        and slot.key not in building
        and not getattr(slot, "_app", "")
    }
    if not entries:
        return lambda: None
    if not isinstance(writer, _Writer):
        # Before the boot's arm nothing can be saved yet; a state no boot runs for
        # keeps no record at all.
        return None if getattr(state, _EXPECTED_ATTR, False) is True else (lambda: None)

    def _release() -> None:
        with writer.commit:
            for key, entry in entries.items():
                if writer.proposed.get(key) is entry:
                    del writer.proposed[key]
            writer.gen += 1
        note_trust_changed()

    with writer.commit:
        if still is not None and not still():
            # A newer pick began in one of these chats since the caller read them:
            # nothing of this pick is put in the record over it.
            return None
        if not getattr(state, _RESTORED_ATTR, False):
            # A pick drops the kept entries the boot has not applied yet, as
            # :func:`note_mode_pick` does, here before the record that holds this
            # pick is written, so that drop never removes it again.
            writer.pending = frozenset()
        writer.proposed.update(entries)
        writer.gen += 1
    if record_acknowledged(state):
        with writer.commit:
            # A newer pick of the same chat replaced an entry while this one wrote:
            # its write is not this pick's, so this pick is refused.
            ours = all(writer.proposed.get(key) is entry for key, entry in entries.items())
            ours = ours and (still is None or still())
        if ours:
            return SavedPick(_release, tuple(entries.values()))
    _release()
    return None


def start_prompt_writer(state: Any) -> None:
    """Record *state*'s mode changes as they happen, on the running loop.

    Called once by the booting gateway, on its loop, after :func:`arm`. Holds *state*
    weakly. The periodic flush and the shutdown save keep recording as well.
    """
    global _prompt_target
    _prompt_target = _PromptTarget(state=weakref.ref(state), loop=asyncio.get_running_loop())


def _reset_for_tests() -> None:
    """Stop recording changes as they happen."""
    global _prompt_target
    _prompt_target = None


def _read_legacy(path: Path) -> str | None:
    """The legacy record's text, or ``None`` when there is no regular file to read.

    Opened by descriptor, non-blocking and without following a link, and read only
    when ``fstat`` says it is a regular file under the bound.
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        if path.is_symlink():
            return None
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_RECORD_BYTES:
            return None
        return os.read(fd, _MAX_RECORD_BYTES).decode("utf-8", errors="replace")
    finally:
        os.close(fd)


def _parse_chats(chats: Any, *, signed: bool, versioned: bool = False) -> tuple[HeldMode, ...]:
    """The entries of a record's ``chats`` list. Only a *signed* record can keep a mode.

    *versioned*: the body carries :data:`_CHATS_VERSION`, so a row that is not kept
    may carry a clean mark. In an older body only a kept row does.
    """
    if not isinstance(chats, list):
        return ()
    held: dict[HeldMode, None] = {}
    for chat in chats:
        if not isinstance(chat, dict):
            continue
        key, mode = chat.get("key"), chat.get("mode")
        raw_session = chat.get("session") if signed else ""
        session = raw_session if isinstance(raw_session, str) else ""
        keep = signed and bool(mode) and chat.get("keep") is True and bool(session)
        # A record written before wake marks were kept has no ``wake_clean`` at all: the
        # owner's kept chat comes back clean, and an entry that is not kept needs the key.
        # A Bot's wake takes no Trust whatever its mark says (``wake_follows_chat_mode``).
        clean = signed and bool(session) and chat.get("wake_clean", keep) is True
        clean = clean and (keep or versioned)
        # An unsigned legacy record only ever names Trust or Reads. An empty mode is
        # a signed entry kept for its clean wake mark alone.
        modes = _RECORDED_MODES if signed else _MODE_LABELS
        if not (isinstance(key, str) and key and (mode in modes or (mode == "" and clean))):
            continue
        held[
            HeldMode(
                key,
                str(mode),
                session if keep or clean else "",
                keep,
                owner_set=keep and mode == "trust" and chat.get("owner_set") is True,
                own_pick=keep and chat.get("own_pick") is True,
                wake_clean=clean,
            )
        ] = None
    return tuple(held)


def _take_legacy() -> tuple[HeldMode, ...]:
    path = config_dir() / LEGACY_RECORD_FILE
    try:
        text = _read_legacy(path)
        if text is None:
            return ()
        try:
            data = json.loads(text)
        except ValueError:
            return ()
        if not isinstance(data, dict) or data.get("version") != 1:
            return ()
        return _parse_chats(data.get("chats"), signed=False)
    finally:
        path.unlink(missing_ok=True)


def _audit(operation: str, outcome: str, resources: str) -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="dashboard:kept_after_restart",
            operation=operation,
            outcome=outcome,
            resources=resources,
        )
    except Exception:
        logger.warning("SEL audit failed for %s", operation, exc_info=True)


def arm(state: Any) -> tuple[HeldMode, ...]:
    """Take the previous process's record, then let this process write its own.

    Run once per boot, off the event loop, before the open-tab restore. After a stop
    the user chose, the record was already cleared (``kept_grants.boot_verdict``):
    each chat it held is audited as turned off and nothing is returned, since the
    user ended the modes on purpose. Never raises.
    """
    held: tuple[HeldMode, ...] = ()
    signed: tuple[HeldMode, ...] = ()
    try:
        legacy = _take_legacy()
        if kept_grants.boot_verdict() == kept_grants.VERDICT_KEPT:
            body = kept_grants.read_record(kept_grants.CHATS_RECORD, _RECORD_KIND)
            signed = (
                _parse_chats(
                    body.get("chats"), signed=True, versioned=body.get("version") == _CHATS_VERSION
                )
                if body
                else ()
            )
            # The signed record is this release's; a legacy one only adds notices.
            known = {entry.key for entry in signed}
            held = signed + tuple(entry for entry in legacy if entry.key not in known)
        else:
            cleared = kept_grants.cleared_record(kept_grants.CHATS_RECORD)
            for entry in _parse_chats((cleared or {}).get("chats"), signed=True):
                if entry.mode:  # an entry with no mode held no mode to end
                    _audit("mode_change:normal", "disabled", f"{entry.key}, cleared_by_user_stop")
    except Exception:
        logger.debug("Could not take the previous chat approval-mode record", exc_info=True)
    setattr(state, _WRITER_ATTR, _Writer(written=frozenset(signed), pending=frozenset(signed)))
    return held


def note_mode_pick(state: Any, slot: Any) -> None:
    """Record an explicit approval-mode pick on *slot* (every chat when ``None``).

    Called by ``apply_approval_mode``, the one path every mode pick takes, before it
    writes anything. A kept mode the boot restore has not applied yet to that session
    is then not applied: the owner's newer choice wins, even a Normal picked on a chat
    that is still Normal. Never raises.
    """
    try:
        picked = getattr(state, _PICKS_ATTR, None)
        if not isinstance(picked, set):
            picked = set()
            setattr(state, _PICKS_ATTR, picked)
        picked.add(_session_of(slot) if slot is not None else _ALL_SESSIONS)
        if not getattr(state, _RESTORED_ATTR, False):
            # Durable before it is acknowledged: the record the boot has not applied
            # yet goes, so a crash cannot bring back what this pick overrode. Fewer
            # kept chats after such a crash, never more.
            writer = getattr(state, _WRITER_ATTR, None)
            if isinstance(writer, _Writer):
                with writer.commit:
                    writer.gen += 1
                    # Once the unapplied entries are gone no later write holds them
                    # (each is fenced by the bump above), so only the first pick, or a
                    # widening pick's save (:func:`propose`), drops the record.
                    if writer.pending:
                        writer.pending = frozenset()
                        if kept_grants.remove_record(kept_grants.CHATS_RECORD):
                            writer.written = frozenset()
                            writer.moves += 1
            else:
                kept_grants.remove_record(kept_grants.CHATS_RECORD)
        else:
            # A chat still waiting on its turned-off report is in the record only
            # until the report is done; a pick that reaches it now replaces it.
            writer = getattr(state, _WRITER_ATTR, None)
            if isinstance(writer, _Writer) and writer.pending:
                session = None if slot is None else _session_of(slot)
                with writer.commit:
                    left = frozenset(
                        p for p in writer.pending if session is not None and p.session != session
                    )
                    if left != writer.pending:
                        writer.pending = left
                        writer.gen += 1
    except Exception:
        logger.debug("Could not record an approval-mode pick", exc_info=True)


def note_title(mode: str) -> str:
    """The bell note's title for a chat whose *mode* a restart ended."""
    return f"{_MODE_LABELS[mode]} mode was turned off by a restart"


def note_body(mode: str, chat_title: str) -> str:
    """The bell note's body: what ended, what it means for running work, the remedy."""
    label = _MODE_LABELS[mode]
    return (
        f'Kiro Crew restarted and "{chat_title}" came back out of {label} mode, so its '
        f"tools ask for approval again. A loop or task left running in it waits for that "
        f"approval. Turn {label} mode back on in the chat if you still want it."
    )


def row_text(mode: str) -> str:
    """The system row shown in the chat itself."""
    label = _MODE_LABELS[mode]
    return (
        f"{label} mode was turned off because Kiro Crew restarted, so tools ask for "
        f"approval again. Turn {label} mode back on if you still want it."
    )


def chats_note_body(mode: str, count: int) -> str:
    """The bell note's body when *count* chats (two or more) lost *mode* together."""
    label = _MODE_LABELS[mode]
    button = "Turn Trust back on" if mode == "trust" else "Turn Reads back on"
    return (
        f"Kiro Crew restarted and {count} chats came back out of {label} mode. Their "
        f"tools ask for approval again. Use {button} in each chat where it is offered."
    )


def note_copy(mode: str, chat_title: str) -> dict[str, Any]:
    """The bell note's dashboard copy for one chat, shown in the reader's language.

    One id per mode, filled with the chat's title, naming the same words as
    :func:`note_title` and :func:`note_body`.
    """
    name = "trust" if mode == "trust" else "reads"
    return {"id": f"{name}_turned_off_by_restart", "params": {"chat": chat_title}}


def chats_note_copy(mode: str, count: int) -> dict[str, Any]:
    """The bell note's dashboard copy for *count* chats, naming :func:`chats_note_body`.

    Its title is :func:`note_title`'s, under the one-chat note's own catalog entry.
    """
    name = "trust" if mode == "trust" else "reads"
    return {"id": f"{name}_turned_off_in_chats", "params": {"count": count}}


def _covers(granted: str, mode: str) -> bool:
    """Whether a chat holding *granted* still has *mode*: Trust covers Read."""
    return granted == mode or (granted == "trust" and mode in _MODE_LABELS)


def _auto_approved(state: Any, slot: Any) -> bool:
    """Whether a live auto-approve grant reaches a dashboard turn in *slot*.

    The same test the tool gate makes (``chat_turn.tool_approval``). Boot arms a
    declared grant (``agent.dangerously_skip_permissions``, ``gateway --approval
    yolo``) again before the restore, so a chat it reaches asks for nothing. The
    note would then be false, and its remedy harmful: Trust picked on one chat
    ends a declared grant for every other chat (``chat_api.slot_approval``).
    Never raises; an unanswerable check counts as no grant, so the note is posted.
    """
    try:
        return state.is_yolo_active() is True and state.yolo_reaches(slot) is True
    except Exception:
        logger.debug("Could not read the auto-approve grant for a restored chat", exc_info=True)
        return False


def _owed(state: Any, slot: Any, mode: str) -> bool:
    """Whether restored *slot* asks for approval where its recorded *mode* did not."""
    return not _covers(_held_mode(slot), mode) and not _auto_approved(state, slot)


def _profile_modes(slots: list[Any]) -> dict[str, str]:
    """The mode each crewmate chat in *slots* takes from its Profile, by slot key.

    The mode ``crewmate_approval.seed_for_turn`` gives a crewmate's conductor chat
    or worker at its next turn: ``agents.<name>.approval_mode``, an unset one read
    as ``MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE``, clamped to what the policy allows.
    A chat no crewmate owns is absent. MAY BLOCK (the config, each session's
    record, a policy install): call it off the event loop. Never raises.
    """
    modes: dict[str, str] = {}
    try:
        from kiro_crew.approval_mode_policy import clamp_session_mode, ensure_resolved
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.config.sections import MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE
        from kiro_crew.dashboard.chat_utils import slot_history_key
        from kiro_crew.dashboard.crewmate_approval import crewmate_name_for
        from kiro_crew.execution_context import read_session_execution

        config = KiroCrewConfig.load()
        for slot in slots:
            try:
                execution = read_session_execution(slot_history_key(slot))
                name = crewmate_name_for(config, execution)
            except Exception:  # noqa: BLE001 - an unreadable record is no crewmate's
                continue
            if not name:
                continue
            if not modes:
                # A final policy answer before the clamp, as the seed waits for one.
                ensure_resolved()
            mode = getattr(config.agents.get(name), "approval_mode", "") or ""
            modes[slot.key] = clamp_session_mode(mode or MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE)
    except Exception:
        logger.debug("Could not read the crewmate Profile modes of restored chats", exc_info=True)
    return modes


def _undo_restore(
    state: Any, slot: Any, sharing: list[Any], entry: HeldMode, *, policy_written: bool
) -> None:
    """Take back a refused restore: its flags, and the session policy it wrote.

    A ceiling that changed under the restore refused the mode. The policy is cleared
    unless a live YOLO grant reaches the chat, which keeps it as the deny hook does.
    """
    for other in sharing:
        other._trust = False
        other._trust_reads = False
    if policy_written:
        try:
            from kiro_crew.safety_override import safety_override

            keep = safety_override().has_grant() and state.yolo_reaches(slot) is True
        except Exception:
            keep = False
        if not keep:
            state.sessions.set_approval_policy(entry.session, "")
    _audit(f"mode_change:{entry.mode}", "denied", f"{entry.key}, reason:refused")


def _restore_kept(state: Any, slot: Any, entry: HeldMode) -> bool:
    """Give restored *slot* back its kept mode, as the picker writes it. Returns success.

    Refused, with the denial audited, when the slot addresses another session than
    the one recorded, belongs to an app, or the ceiling in force does not permit
    the mode. The writes are the picker's for one chat (``apply_approval_mode``):
    every slot sharing the session takes the flags, the session's stored policy
    follows, the chat becomes the person's own pick, and its inheriting workers take
    its posture through the same walk a pick runs.
    """
    from kiro_crew.approval_mode_policy import session_mode_permitted
    from kiro_crew.dashboard.chat_handlers import _apply_inherited_postures
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    if getattr(slot, "_app", "") or effective_session_key(slot) != entry.session:
        _audit(f"mode_change:{entry.mode}", "denied", f"{entry.key}, reason:session_changed")
        return False
    if entry.mode != "normal" and not session_mode_permitted(entry.mode):
        _audit(f"mode_change:{entry.mode}", "denied", f"{entry.key}, reason:policy")
        return False
    picked: set[str] = getattr(state, _PICKS_ATTR, set())
    if _ALL_SESSIONS in picked or entry.session in picked:
        _audit(f"mode_change:{entry.mode}", "denied", f"{entry.key}, reason:picked_since_boot")
        return False
    sharing = [s for s in list(state._slots.values()) if effective_session_key(s) == entry.session]
    _restore_wake_mark(slot, entry)
    if entry.mode in _QUIET_MODES:
        # A Normal holds nothing; Approve for me lives in the keys, which a slot's
        # creation cleared (``slot_directory``), so it goes back after the restore.
        if entry.mode == "approve_for_me":
            from kiro_crew.dashboard.approve_for_me import approve_for_me_keys

            approve_for_me_keys(state).add(entry.session)
        for other in sharing:
            other._mode_own_pick = entry.own_pick
        _audit(f"mode_change:{entry.mode}", "enabled", f"{entry.key}, kept_after_restart")
        return True
    for other in sharing:
        other._mode_own_pick = entry.own_pick
        if entry.mode == "trust":
            # The owner's own Trust stays theirs: a kept one answers the same
            # override cards it answered before the exit. Set before ``_trust``,
            # whose change reports the chat: reported without its marker, an owner's
            # kept Trust would read as narrowed and the whole record would go.
            other._trust_owner_set = entry.owner_set
            other._trust_card_scoped = False
            other._trust = True
        else:
            other._trust = False
            other._trust_reads = True
            other._trust_scope = ""
    if _held_mode(slot) != entry.mode:
        _undo_restore(state, slot, sharing, entry, policy_written=False)
        return False
    state.sessions.set_approval_policy(entry.session, "auto" if entry.mode == "trust" else "")
    # Checked again after the write, as a pick is: a ceiling that denied the mode in
    # between already cleared the policy, and this write must not stand over it.
    if _held_mode(slot) != entry.mode:
        _undo_restore(state, slot, sharing, entry, policy_written=True)
        return False
    _audit(f"mode_change:{entry.mode}", "enabled", f"{entry.key}, kept_after_restart")
    try:
        _apply_inherited_postures(
            state, slot, may_raise=True, audit_caller=lambda _c: "dashboard:kept_after_restart"
        )
    except Exception:
        logger.warning("Could not hand a kept mode to the workers of %s", entry.key, exc_info=True)
    return True


def _restore_wake_mark(slot: Any, entry: HeldMode) -> None:
    """Give a kept chat back the clean wake mark its signed record holds.

    Only a mark the restore set (``_wake_mark_restored``): a write that marked the
    chat since the boot read it stands. The session file never clears it.
    """
    if entry.wake_clean and getattr(slot, "_wake_mark_restored", False) is True:
        slot._wake_foreign_wrote = False
    slot._wake_mark_restored = False


def _restore_unkept_wake_mark(slot: Any, entry: HeldMode) -> None:
    """Give a chat whose mode is not kept (or that holds none) its clean mark; no mode.

    Only on the session recorded and never in an app's chat, as :func:`_restore_kept`
    checks.
    """
    same = (
        bool(entry.session) and not getattr(slot, "_app", "") and _session_of(slot) == entry.session
    )
    _restore_wake_mark(slot, entry if same else replace(entry, wake_clean=False))


async def _append_row(state: Any, slot: Any, entry: HeldMode) -> bool:
    """The turned-off row in *slot*, whose card carries the button that turns it back on.

    Returns whether the row was written: not when the chat closed, or got the mode
    back, while its window was read.
    """
    from kiro_crew.dashboard.state import load_window_off_loop

    # A restored chat's window may still be on disk; appending reads it, so the read
    # happens off the loop first.
    await load_window_off_loop(slot)
    if state.get_slot(entry.key) is not slot or not _owed(state, slot, entry.mode):
        return False
    meta = {"kind": ROW_KIND, "approval_mode": entry.mode}
    slot.append("system", row_text(entry.mode), "msg msg-info", meta=meta)
    return True


def _notify_lost(state: Any, mode: str, chats: list[tuple[HeldMode, Any]]) -> None:
    """One bell note for every chat in *chats*, which all lost *mode* and got its row.

    One chat is named; more are counted. The note opens the first chat, whose row
    holds the button.
    """
    first = chats[0][1]
    if len(chats) == 1:
        body = note_body(mode, first.display_title)
        copy = note_copy(mode, first.display_title)
    else:
        body = chats_note_body(mode, len(chats))
        copy = chats_note_copy(mode, len(chats))
    state.notify(
        "agent",
        note_title(mode),
        body,
        meta={"slot": first.key, "approval_mode": mode},
        i18n=copy,
    )


async def restore_or_report(state: Any, held: tuple[HeldMode, ...]) -> None:
    """Give each kept chat its mode back, then report the ones that lost it in a task.

    A kept entry whose chat is open and may still hold the mode gets it back, with no
    note and no row. Every other recorded chat that came back without its mode is
    reported by :func:`_report_lost`, started here and not awaited, so the boot that
    calls this does not wait on a chat's window read. Never raises: boot must not fail
    over this.
    """
    lost: list[tuple[HeldMode, Any]] = []
    try:
        lost = await _restore(state, held)
    except Exception:
        logger.warning("Could not restore the kept chat approval modes", exc_info=True)
    finally:
        # Resolved: from here the live modes are what the record holds, plus each
        # chat that lost its mode until its report is done, so a restart during the
        # report leaves the next boot that chat to report again.
        # Report-only (``keep`` off): the restore already refused to give these
        # chats their mode back, so a later boot reports them and restores none.
        # No clean mark either: a chat this boot left marked must not come back clean.
        _set_pending(
            state, frozenset(replace(entry, keep=False, wake_clean=False) for entry, _ in lost)
        )
        setattr(state, _RESTORED_ATTR, True)
    if not lost:
        return
    try:
        task = asyncio.get_running_loop().create_task(
            _report_lost(state, lost), name="trust-restart-report"
        )
        tasks = getattr(state, "_background_tasks", None)
        if isinstance(tasks, set):
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        setattr(state, _REPORT_ATTR, task)
    except Exception:
        _set_pending(state, frozenset())
        logger.warning("Could not start the restart-ended approval mode report", exc_info=True)


def _set_pending(state: Any, entries: frozenset[HeldMode]) -> None:
    """Make *entries* the record's unresolved kept entries, and write it. Never raises."""
    writer = getattr(state, _WRITER_ATTR, None)
    if not isinstance(writer, _Writer):
        return
    with writer.commit:
        if writer.pending == entries:
            return
        writer.pending = entries
        # A write that sampled the old entries must not commit over the new ones.
        writer.gen += 1
    # Only the rewrite: no unresolved entry is a mode a chat holds, so dropping one
    # takes nothing live away, and the record keeps every other chat until the
    # rewrite replaces it in one rename (:func:`_drop_record_if_narrowed` is for a
    # live mode turned off).
    target = _prompt_target
    if target is not None:
        try:
            target.loop.call_soon_threadsafe(_schedule_prompt_write, target)
        except RuntimeError:
            pass  # the loop is closed: the shutdown save records


def report_task(state: Any) -> "asyncio.Task[None] | None":
    """The report :func:`restore_or_report` started on *state*, if any."""
    task = getattr(state, _REPORT_ATTR, None)
    return task if isinstance(task, asyncio.Task) else None


async def _restart_for_approve_for_me(state: Any, slot: Any, entry: HeldMode) -> None:
    """Start a kept Approve for me chat's session again, so the engine switch is set.

    A restored session that already started read the keys before they were back.
    Its slot is idle at boot; one that is not keeps the key, and the owner check
    holds the option off until its next start. Never raises.
    """
    try:
        from kiro_crew.dashboard.chat_handlers import _restart_for_approve_for_me as restart

        await restart(state, slot, entry.session)
    except Exception:
        logger.warning(
            "Could not restart the Approve for me session of %s", entry.key, exc_info=True
        )


def _drop_approve_for_me(state: Any, entry: HeldMode) -> None:
    """Take back the key :func:`_restore_kept` put back when its restart then failed."""
    if entry.mode != "approve_for_me" or not entry.session:
        return
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys

    approve_for_me_keys(state).discard(entry.session)


async def _restore(state: Any, held: tuple[HeldMode, ...]) -> list[tuple[HeldMode, Any]]:
    """Give each kept chat its mode back. Returns the recorded chats owed a report."""
    lost: list[tuple[HeldMode, Any]] = []
    for entry in held:
        slot = state.get_slot(entry.key)
        if slot is None:
            continue
        kept = False
        try:
            kept = entry.keep and _restore_kept(state, slot, entry)
            if kept:
                if entry.mode == "approve_for_me":
                    await _restart_for_approve_for_me(state, slot, entry)
                continue
            if not entry.keep:
                _restore_unkept_wake_mark(slot, entry)
        except Exception:
            logger.warning("Could not keep the approval mode of chat %s", entry.key, exc_info=True)
            if kept:
                # Only the key this restore put back: one a newer pick added stays.
                _drop_approve_for_me(state, entry)
        if not entry.mode or entry.mode in _QUIET_MODES:
            continue
        if _owed(state, slot, entry.mode):
            lost.append((entry, slot))
    return lost


async def _report_lost(state: Any, lost: list[tuple[HeldMode, Any]]) -> None:
    """Report *lost*, then drop it from the record's unresolved entries.

    A stop that cancels the report leaves the entries in, so the record the stop
    saves still holds them and the next boot reports those chats.
    """
    try:
        # The record on disk still holds these chats as the last process saved them,
        # restorable; it holds them report-only before the report can end, so their
        # drop at its end is no narrowing and unlinks nothing.
        await asyncio.to_thread(record, state)
        await _write_reports(state, lost)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("Could not report the restart-ended approval modes", exc_info=True)
    _set_pending(state, frozenset())
    # Written now, not only scheduled, so a crash right after the report does not
    # leave the next boot the same chats to report again.
    await asyncio.to_thread(record, state)


async def _write_reports(state: Any, lost: list[tuple[HeldMode, Any]]) -> None:
    """Tell the owner which chats a restart turned out of their mode. Never raises.

    A chat is still owed when it is the same live slot, does not hold the mode again,
    no auto-approve grant reaches it, and no crewmate Profile seeds the mode back at
    its next turn, and again when its row is written: a pick made meanwhile, or an old
    YOLO's move to Trust on all chats (``yolo_migration.apply_pending``, which the boot
    runs while this task may still wait), leaves the chat owed nothing. Each owed chat
    gets its row; each mode then gets one bell note counting the chats whose row was
    written and that still lack the mode.
    """
    try:
        profile_modes = await asyncio.to_thread(_profile_modes, [slot for _, slot in lost])
    except Exception:
        profile_modes = {}
    owed: dict[str, list[tuple[HeldMode, Any]]] = {}
    for entry, slot in lost:
        try:
            if state.get_slot(entry.key) is not slot or not _owed(state, slot, entry.mode):
                continue
            # The seed runs once per live slot, so only an unseeded chat gets it back.
            if not getattr(slot, "_member_approval_seeded", True) and _covers(
                profile_modes.get(slot.key, ""), entry.mode
            ):
                continue
            owed.setdefault(entry.mode, []).append((entry, slot))
        except Exception:
            logger.warning(
                "Could not check the restart-ended approval mode of chat %s",
                entry.key,
                exc_info=True,
            )
    for mode, chats in owed.items():
        landed: list[tuple[HeldMode, Any]] = []
        for entry, slot in chats:
            try:
                if await _append_row(state, slot, entry):
                    landed.append((entry, slot))
            except Exception:
                logger.warning(
                    "Could not report the restart-ended approval mode of chat %s",
                    entry.key,
                    exc_info=True,
                )
        try:
            # A chat whose row landed can get its mode back while a later window
            # loads, so the note counts and opens only the chats still owed.
            landed = [
                (entry, slot)
                for entry, slot in landed
                if state.get_slot(entry.key) is slot and _owed(state, slot, entry.mode)
            ]
            if not landed:
                continue
            _notify_lost(state, mode, landed)
        except Exception:
            logger.warning("Could not post the restart-ended %s note", mode, exc_info=True)
