"""A chat's approval mode kept across a gateway exit the user did not choose.

An owner's Trust, Trust reads and Approve for me on a chat (``_ChatSlot._trust`` /
``._trust_reads`` / ``approve_for_me.approve_for_me_keys``), whether a Trust is the
owner's own (``_trust_owner_set``, who set it: every Trust answers alike), and whether
the chat's mode is its own pick rather than the All chats default
(``_mode_own_pick``, recorded for a Normal pick too) stay on across every exit the
user did not choose: the in-place re-exec behind the
dashboard Restart button and an applied update, ``kirocrew restart``, a supervisor
relaunch after a crash or kill, and a host reboot. A stop the user chose ends them
(``kept_grants.boot_verdict``). A chat that comes back without its mode is told why,
because a loop or a long task left running in it would otherwise wait on an approval
prompt nobody is watching. A chat that kept its mode is told nothing: its tools run as
they did before the exit, so there is nothing to act on.

* :func:`record` writes the open chats that hold a mode to the signed
  ``kept_grants.CHATS_RECORD``. The periodic flush and the shutdown save call it off
  the event loop, and so does a write :func:`note_trust_changed` schedules right
  after any slot's mode changes (:func:`start_prompt_writer`), so a mode turned off
  just before a crash does not come back.
* :func:`arm` runs at boot before the restore: it takes the previous process's record
  and only then lets this process write.
* :func:`give_back` runs in the loop step that puts a restored chat in the list, so
  nobody sees or reaches the chat before it has its mode. A kept chat gets its mode back
  (Approve for me goes back into the keys and its idle session is started again, so
  the engine switch is set when it next starts)
  through the picker's own writes, audited as ``mode_change:<mode>``, and its workers
  follow it the way a picker pick makes them. No note and no row says so.
* :func:`restore_or_report` runs after the restore. The chats that came back without their mode are reported off the boot path, in a task
  (:func:`_report_lost`): each gets the turned-off row with its button, and the bell
  gets one note per mode, which names the chat when only one lost it and the count
  when more did. The session list therefore never waits on a chat's window read.

A kept chat's entry also says whether its job wakes were clean (``wake_clean``: nobody
but the owner and the chat's verified creator wrote in it), written with the mode by
every record write. A restore that gives the mode back gives a clean mark back too,
unless someone else wrote in the chat since the boot read it. The session file never
clears the mark.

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
import concurrent.futures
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
#: Done once :func:`arm` has read the record, or this boot's restore ended without it.
_READ_ATTR = "_chat_trust_read"
#: The record this boot took (:func:`arm`), for the picks made before it is restored.
_HELD_ATTR = "_chat_trust_held"
#: What this boot gave back so far (:func:`give_back`).
_BACK_ATTR = "_chat_trust_back"
#: The All chats mode pressed while the chats come back (:func:`note_all_chats_press`).
_PRESS_ATTR = "_chat_trust_press"
#: Stands in the picks for that press: it is no pick in one chat, and no session's name.
_PRESSED = "all-chats-press"
#: Set once this boot's restore has run (:func:`restore_or_report`).
_RESTORED_ATTR = "_chat_trust_restored"
#: Set once this boot's session restore is through, failed or stopped (:func:`end_restore`).
_ENDED_ATTR = "_chat_trust_restore_ended"
#: The record removal a pick before the restore started (:func:`overridden_record_removed`).
_REMOVAL_ATTR = "_chat_trust_removal"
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
    (``_wake_foreign_wrote`` False), so its job wakes take its kept mode again
    (``background_tasks.wake_withholds_grants``).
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
    # The ``written`` record a pick overrode, while its removal runs off the loop
    # (:func:`_remove_overridden`).
    removing: frozenset[HeldMode] | None = None


@dataclass
class _Back:
    """What the boot restore gave back, by slot key."""

    # Each chat that had its turn, whether or not it got a mode (:func:`give_back`).
    seen: set[str] = field(default_factory=set)
    given: dict[str, HeldMode] = field(default_factory=dict)
    # The Approve for me chats whose session had already started without it.
    restart: set[str] = field(default_factory=set)
    # The workers whose creator had nothing to hand them yet.
    waiting: set[str] = field(default_factory=set)
    # The chats that came back after an All chats press, until it reached them.
    late: set[str] = field(default_factory=set)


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
    """Whether a kept *slot*'s wake mark is clean now (see :class:`HeldMode`)."""
    return _keepable(slot) and getattr(slot, "_wake_foreign_wrote", True) is False


def _session_of(slot: Any) -> str:
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    try:
        return effective_session_key(slot)
    except Exception:
        return ""


def _held_now(state: Any) -> frozenset[HeldMode]:
    """The open chats that hold a mode now, among those a restart restores."""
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
        if mode:
            held.add(
                HeldMode(
                    key,
                    mode,
                    _session_of(slot),
                    _keepable(slot),
                    owner_set=mode == "trust" and getattr(slot, "_trust_owner_set", False) is True,
                    own_pick=getattr(slot, "_mode_own_pick", False) is True,
                    wake_clean=_wake_clean(slot),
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
            writer.proposed.values()
        )
    if not writer.pending:
        return held
    keys = {h.key for h in held}
    return held | frozenset(p for p in writer.pending if p.key not in keys)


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
    """Schedule a record write for a changed wake mark. Safe on any thread; takes no lock.

    A wake mark is not a mode, so nothing is unlinked (:func:`_drop_record_if_narrowed`);
    the scheduled write records it, off the loop.
    """
    target = _prompt_target
    if target is None:
        return
    try:
        target.loop.call_soon_threadsafe(_schedule_prompt_write, target)
    except RuntimeError:
        pass  # the loop is closed: the gateway is going, and its shutdown save records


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
            if writer.removing is not None and writer.written is writer.removing:
                return  # a pick's removal, awaited before that pick is answered, takes it
            held = list(_held_or_pending(state, writer))
            now = {(h.key, h.mode) for h in held}
            # Losing the owner's marker counts as a narrowing too, so the record never
            # brings back as the owner's own a Trust that someone else has set since.
            owned = {(h.key, h.mode) for h in held if h.owner_set}
            # Only an entry a boot would give back (``keep``) can bring a mode back
            # after a crash; dropping a report-only one takes nothing away, so the
            # rewrite alone replaces it and the other chats stay on disk meanwhile.
            # A chat with no open slot holds nothing a live change could take away
            # (a recorded chat whose tab did not come back), so it narrows nothing;
            # the next rewrite leaves it out.
            slots = getattr(state, "_slots", None)
            live = set(slots) if isinstance(slots, dict) else None
            if any(
                (h.key, h.mode) not in now or (h.owner_set and (h.key, h.mode) not in owned)
                for h in writer.written
                if h.keep and (live is None or h.key in live)
            ):
                # A refused unlink keeps what is on disk known, so the next
                # write tries again and an acknowledged change says not saved.
                if kept_grants.remove_record(kept_grants.CHATS_RECORD):
                    writer.written = frozenset()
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


def wider_record_left(state: Any) -> bool:
    """Whether the record on disk can still bring back a mode no chat holds now."""
    from kiro_crew.dashboard import chat_yolo

    if chat_yolo.revoked_record_left():
        return True
    writer = getattr(state, _WRITER_ATTR, None)
    if not isinstance(writer, _Writer):
        # No record was read, so only the removal a pick started can speak for it.
        removal = getattr(state, _REMOVAL_ATTR, None)
        return isinstance(removal, asyncio.Future) and removal.done() and removal.result() is False
    with writer.commit:
        now = {(h.key, h.mode) for h in _held_or_pending(state, writer)}
        return any(h.keep and (h.key, h.mode) not in now for h in writer.written)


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
                held = _held_or_pending(state, writer)
                if held == writer.written:
                    return True

            # What the writer knows is on disk changes under the same lock as the
            # file, so a mode change that follows sees the record it must remove.
            def _committed() -> None:
                writer.written = held

            outcome = kept_grants.commit_then_publish(
                kept_grants.CHATS_RECORD,
                _RECORD_KIND,
                lambda: _chats_body(held),
                lock=writer.commit,
                still=lambda: writer.gen == gen,
                on_rename=_committed,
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


def _chats_body(held: frozenset[HeldMode]) -> dict[str, Any] | None:
    """The record body for *held*; ``None`` (no record) when no chat holds a mode."""
    if not held:
        return None
    return {
        "chats": [
            {
                "key": h.key,
                "mode": h.mode,
                "session": h.session,
                "keep": h.keep,
                "owner_set": h.owner_set,
                "own_pick": h.own_pick,
                "wake_clean": h.wake_clean,
            }
            for h in sorted(held)
        ]
    }


def expect_record(state: Any) -> None:
    """Mark *state* as one whose boot keeps the chats record. Call before it serves."""
    setattr(state, _EXPECTED_ATTR, True)
    setattr(state, _READ_ATTR, concurrent.futures.Future())


def _read_pending(state: Any) -> bool:
    """Whether this boot has yet to read the record (:func:`arm`), and still may."""
    return (
        getattr(state, _EXPECTED_ATTR, False) is True
        and not hasattr(state, _HELD_ATTR)
        and not getattr(state, _ENDED_ATTR, False)
    )


def _end_read(state: Any) -> None:
    """Let the picks that wait on the record's read go on. Any thread, any number of times."""
    read = getattr(state, _READ_ATTR, None)
    if isinstance(read, concurrent.futures.Future):
        try:
            read.set_result(None)
        except concurrent.futures.InvalidStateError:
            pass


def end_restore(state: Any) -> None:
    """Mark this boot's session restore as over, however it ended.

    One that ended before :func:`arm` read the record leaves its removal to this, when a
    pick waits on it.
    """
    setattr(state, _ENDED_ATTR, True)
    if getattr(state, _WRITER_ATTR, None) is None and getattr(state, _PICKS_ATTR, None):
        _start_removal(state, _remove_unread, state)
    _end_read(state)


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


def _parse_chats(chats: Any, *, signed: bool) -> tuple[HeldMode, ...]:
    """The entries of a record's ``chats`` list. Only a *signed* record can keep a mode."""
    if not isinstance(chats, list):
        return ()
    held: dict[HeldMode, None] = {}
    for chat in chats:
        if not isinstance(chat, dict):
            continue
        key, mode = chat.get("key"), chat.get("mode")
        # An unsigned legacy record only ever names Trust or Reads.
        if not (
            isinstance(key, str) and key and mode in (_RECORDED_MODES if signed else _MODE_LABELS)
        ):
            continue
        raw_session = chat.get("session") if signed else ""
        session = raw_session if isinstance(raw_session, str) else ""
        keep = signed and chat.get("keep") is True and bool(session)
        held[
            HeldMode(
                key,
                str(mode),
                session if keep else "",
                keep,
                owner_set=keep and mode == "trust" and chat.get("owner_set") is True,
                own_pick=keep and chat.get("own_pick") is True,
                wake_clean=keep and _recorded_wake_clean(chat, session),
            )
        ] = None
    return tuple(held)


def _recorded_wake_clean(chat: dict[str, Any], session: str) -> bool:
    """The clean wake mark *chat*'s record entry holds. An older release's entry has no
    such key: an owner's chat comes back clean, and a Bot's, where others write, marked."""
    if "wake_clean" in chat:
        return chat["wake_clean"] is True
    try:
        from kiro_crew.dashboard.background_tasks import is_bot_session

        return not is_bot_session(session)
    except Exception:  # noqa: BLE001 -- unknown: marked
        return False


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
            signed = _parse_chats(body.get("chats"), signed=True) if body else ()
            # The signed record is this release's; a legacy one only adds notices.
            known = {entry.key for entry in signed}
            held = signed + tuple(entry for entry in legacy if entry.key not in known)
        else:
            cleared = kept_grants.cleared_record(kept_grants.CHATS_RECORD)
            for entry in _parse_chats((cleared or {}).get("chats"), signed=True):
                _audit("mode_change:normal", "disabled", f"{entry.key}, cleared_by_user_stop")
    except Exception:
        logger.debug("Could not take the previous chat approval-mode record", exc_info=True)
    writer = _Writer(written=frozenset(signed), pending=frozenset(signed))
    setattr(state, _WRITER_ATTR, writer)
    if getattr(state, _PICKS_ATTR, None):
        # A pick came before the writer did, so this record is one it overrode. The
        # other chats' modes still come back: the restore skips only what was picked.
        with writer.commit:
            writer.pending = frozenset()
            writer.gen += 1
        _remove_overridden(writer, writer.written)
    setattr(state, _HELD_ATTR, held)
    _end_read(state)
    return held


def _remove_overridden(writer: _Writer, record: frozenset[HeldMode]) -> None:
    """Remove *record*, which a pick overrode, unless a newer one is in its place.

    MAY BLOCK: call it off the event loop. Holds the lock record writes take turns on,
    not the one the loop takes. A refused unlink leaves ``written``, so the next write
    tries again and its answer says not saved.
    """
    with writer.lock:
        gone = writer.written is record and kept_grants.remove_record(kept_grants.CHATS_RECORD)
        with writer.commit:
            if gone:
                writer.written = frozenset()
            writer.removing = None


def _remove_unread(state: Any) -> bool:
    """Remove the record a pick overrode when no :func:`arm` read it; else it is arm's.

    False when the disk refused: no writer exists to try again or to say so.
    """
    if getattr(state, _WRITER_ATTR, None) is None:
        return kept_grants.remove_record(kept_grants.CHATS_RECORD)
    return True


def _start_removal(state: Any, remove: Callable[..., Any], *args: Any) -> None:
    """Run *remove* off the loop, for :func:`overridden_record_removed` to wait on."""
    try:
        removal = asyncio.get_running_loop().run_in_executor(None, remove, *args)
    except RuntimeError:  # no loop to hold up, or one that is shutting down
        remove(*args)
        return
    setattr(state, _REMOVAL_ATTR, removal)


async def overridden_record_removed(state: Any) -> None:
    """Wait until the record a pick overrode is off the disk. Await before answering a pick.

    Yields only while a removal runs, or while the boot has yet to read the record a pick
    overrode: it removes it then. A boot that never gets there holds the answer for as long
    as it may hold the session list, at most. Never raises for a failed removal
    (:func:`wider_record_left` says whether one failed).
    """
    read = getattr(state, _READ_ATTR, None)
    waits = _read_pending(state) and bool(getattr(state, _PICKS_ATTR, None))
    if waits and isinstance(read, concurrent.futures.Future):
        from kiro_crew.dashboard.state import _SLOT_LIST_PARTIAL_DEADLINE_S

        done = asyncio.wrap_future(read)
        await asyncio.wait({done}, timeout=_SLOT_LIST_PARTIAL_DEADLINE_S)
        if getattr(state, _WRITER_ATTR, None) is not None:
            await asyncio.wait({done})  # read just now: arm is removing it
        elif _read_pending(state):
            _start_removal(state, _remove_unread, state)
    removal = getattr(state, _REMOVAL_ATTR, None)
    if isinstance(removal, asyncio.Future) and not removal.done():
        await asyncio.wait({removal})


def note_mode_pick(state: Any, slot: Any, *, session: str = "") -> None:
    """Record an explicit approval-mode pick on *slot* (every chat when ``None``).

    Called by ``apply_approval_mode``, the one path every mode pick takes, before it
    writes anything. A kept mode the boot restore has not applied yet to that session
    is then not applied: the owner's newer choice wins, even a Normal picked on a chat
    that is still Normal. Does no file I/O: the record it overrides is removed off the
    loop, and the caller awaits :func:`overridden_record_removed` before it answers.
    *session* names the session of a chat that is not back yet (*slot* is then
    ``None``). Never raises.
    """
    try:
        picked = getattr(state, _PICKS_ATTR, None)
        if not isinstance(picked, set):
            picked = set()
            setattr(state, _PICKS_ATTR, picked)
        picked.add(session or (_session_of(slot) if slot is not None else _ALL_SESSIONS))
        if slot is None and session in ("", _PRESSED):
            # The newest choice for every chat is the one a chat not back yet takes.
            setattr(state, _PRESS_ATTR, "")
        back = getattr(state, _BACK_ATTR, None)
        if slot is not None and isinstance(back, _Back):
            back.late.discard(slot.key)
        if not getattr(state, _RESTORED_ATTR, False):
            # Durable before it is acknowledged: the record the boot has not applied
            # yet goes, so a crash cannot bring back what this pick overrode. Fewer
            # kept chats after such a crash, never more.
            writer = getattr(state, _WRITER_ATTR, None)
            if isinstance(writer, _Writer):
                overridden = None
                with writer.commit:
                    writer.gen += 1
                    # Once the unapplied entries are gone no later write holds them
                    # (each is fenced by the bump above), so only the first pick, or a
                    # widening pick's save (:func:`propose`), drops the record.
                    if writer.pending:
                        writer.pending = frozenset()
                        writer.removing = writer.written
                        overridden = writer.written
                if overridden is not None:
                    _start_removal(state, _remove_overridden, writer, overridden)
            elif not _read_pending(state):
                _start_removal(state, _remove_unread, state)
        else:
            # A chat still waiting on its turned-off report is in the record only
            # until the report is done; a pick that reaches it now replaces it.
            writer = getattr(state, _WRITER_ATTR, None)
            if isinstance(writer, _Writer) and writer.pending:
                with writer.commit:
                    left = frozenset(p for p in writer.pending if not _picked_over(state, p))
                    if left != writer.pending:
                        writer.pending = left
                        writer.gen += 1
    except Exception:
        logger.debug("Could not record an approval-mode pick", exc_info=True)


def _restoring(state: Any) -> bool:
    """Whether this boot is still bringing chats back, or has yet to start."""
    return (
        (isinstance(getattr(state, _HELD_ATTR, None), tuple) or _read_pending(state))
        and getattr(state, _RESTORED_ATTR, False) is not True
        and getattr(state, _ENDED_ATTR, False) is not True
    )


def note_all_chats_press(state: Any, mode: str, planned: set[str]) -> None:
    """An All chats press put every open chat on *mode*. Never raises.

    While the restore runs, a chat that comes back later is an open chat too: it does
    not get its older kept mode, and the press is applied to it (:func:`give_back`).
    The kept modes leave the record as for a pick, so no crash brings one back.
    *planned* names the chats open when the press read its targets: one that came back
    since is late too.
    """
    if not _restoring(state):
        return
    note_mode_pick(state, None, session=_PRESSED)
    setattr(state, _PRESS_ATTR, mode)
    back = getattr(state, _BACK_ATTR, None)
    if isinstance(back, _Back):
        back.late |= back.seen - planned


def pressed_mode(state: Any) -> str:
    """The All chats mode a chat that comes back now still has to take, or ``""``."""
    mode = getattr(state, _PRESS_ATTR, "")
    return mode if isinstance(mode, str) and _restoring(state) else ""


def late_chats(state: Any) -> list[Any]:
    """The chats that came back after the All chats press and did not take it yet."""
    back = getattr(state, _BACK_ATTR, None)
    if not isinstance(back, _Back):
        return []
    # One the owner picked a mode in since keeps that pick (:func:`note_mode_pick`, or
    # an approval card's); a mode this boot gave is its own pick too, and an older one.
    slots = [state.get_slot(key) for key in sorted(back.late)]
    return [s for s in slots if s is not None and (s.key in back.given or not s._mode_own_pick)]


def late_chat_reached(state: Any, slot: Any) -> None:
    """The All chats press was applied to *slot*, which came back after it."""
    getattr(state, _BACK_ATTR).late.discard(slot.key)


def _owed_entries(state: Any) -> list[HeldMode]:
    """The kept modes the boot restore may still give back."""
    if not _restoring(state) or pressed_mode(state):
        return []
    back = getattr(state, _BACK_ATTR, None)
    seen = back.seen if isinstance(back, _Back) else ()
    return [
        e
        for e in getattr(state, _HELD_ATTR, ())
        if e.keep and e.key not in seen and not _picked_since_boot(state, e.session)
    ]


def end_kept_approve_for_me(state: Any, session: str = "") -> None:
    """End the Approve for me of every chat the boot restore has yet to bring back,
    or only *session*'s when it is named.

    For a change that ends Approve for me and nothing else: a kept Trust or Reads
    still comes back. Before the boot has read the record, the mode *session* keeps
    is not known yet, so none comes back for it: fewer kept modes, never more.
    """
    if session and _read_pending(state):
        note_mode_pick(state, None, session=session)
        return
    for entry in _owed_entries(state):
        if entry.mode == "approve_for_me" and session in ("", entry.session):
            note_mode_pick(state, None, session=entry.session)


def kept_trust_owed(state: Any, session: str) -> bool:
    """Whether the boot restore may still give *session* its kept Trust back."""
    return any(e.session == session and e.mode == "trust" for e in _owed_entries(state))


def _picked_since_boot(state: Any, session: str) -> bool:
    """Whether a mode was picked for *session*, or for every chat, since the boot."""
    picked: set[str] = getattr(state, _PICKS_ATTR, set())
    return _ALL_SESSIONS in picked or session in picked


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


def _picked_over(state: Any, entry: HeldMode) -> bool:
    """Whether a mode picked since the boot stands in place of *entry*'s.

    Told by the session its live chat addresses: an inherited mode's entry names none
    (:func:`_parse_chats`). A worker that follows its creator takes a pick made on that
    creator too, unless the creator holds the mode, which the worker then still lacks.
    """
    if entry.session and _picked_since_boot(state, entry.session):
        return True
    slot = state.get_slot(entry.key)
    seen: set[str] = set()
    while slot is not None and slot.key not in seen:
        if _picked_since_boot(state, _session_of(slot)):
            return not seen or not _covers(_held_mode(slot), entry.mode)
        if not getattr(slot, "_posture_inherited", False):
            return False
        seen.add(slot.key)
        slot = state.get_slot(slot._created_by)
    return False


def _owed(state: Any, slot: Any, entry: HeldMode) -> bool:
    """Whether *entry*'s chat is still *slot*, asks where its recorded mode did not, and
    nobody picked another mode for it since the boot."""
    return (
        state.get_slot(entry.key) is slot
        and not _covers(_held_mode(slot), entry.mode)
        and not _auto_approved(state, slot)
        and not _picked_over(state, entry)
    )


def _profile_modes(slots: list[Any]) -> dict[str, str]:
    """The mode each crewmate chat in *slots* takes from its Profile, by slot key.

    The mode ``crewmate_approval.seed_for_turn`` gives a crewmate's conductor chat
    or worker at its next turn: ``agents.<name>.approval_mode``, an unset one read
    as ``MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE``, clamped to what the policy allows.
    A chat no crewmate owns is absent. MAY BLOCK (the config, each session's
    record, a policy install): call it off the event loop. Never raises.
    """
    from kiro_crew.dashboard.chat_utils import slot_history_key

    return profile_modes_of([(slot.key, slot_history_key(slot)) for slot in slots])


def profile_modes_of(chats: list[tuple[str, str]]) -> dict[str, str]:
    """:func:`_profile_modes` for chats named by (slot key, history key), built or not."""
    modes: dict[str, str] = {}
    try:
        from kiro_crew.approval_mode_policy import clamp_session_mode, ensure_resolved
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.config.sections import MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE
        from kiro_crew.dashboard.crewmate_approval import crewmate_name_for
        from kiro_crew.execution_context import read_session_execution

        config = KiroCrewConfig.load()
        for key, history_key in chats:
            try:
                execution = read_session_execution(history_key)
                name = crewmate_name_for(config, execution)
            except Exception:  # noqa: BLE001 - an unreadable record is no crewmate's
                continue
            if not name:
                continue
            if not modes:
                # A final policy answer before the clamp, as the seed waits for one.
                ensure_resolved()
            mode = getattr(config.agents.get(name), "approval_mode", "") or ""
            modes[key] = clamp_session_mode(mode or MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE)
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
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    if getattr(slot, "_app", "") or effective_session_key(slot) != entry.session:
        _audit(f"mode_change:{entry.mode}", "denied", f"{entry.key}, reason:session_changed")
        return False
    if entry.mode != "normal" and not session_mode_permitted(entry.mode):
        _audit(f"mode_change:{entry.mode}", "denied", f"{entry.key}, reason:policy")
        return False
    if _picked_since_boot(state, entry.session):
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
            # The owner's own Trust stays on record as theirs. Set before ``_trust``,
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
    _hand_down(state, slot, entry.key)
    return True


def _hand_down(state: Any, creator: Any, key: str, only: Any = None) -> None:
    """Hand *creator*'s posture to its workers: the walk a pick on it runs.

    It stops at a worker picked since the boot, and at one whose own kept mode is
    still to come, as at a worker whose mode a person set. *only* names the one
    worker of *creator* it may change, with all below that one.
    """
    from kiro_crew.dashboard.chat_handlers import _apply_inherited_postures

    owed = {entry.key for entry in _owed_entries(state)}
    slots = list(state._slots.values())
    follows = [slot for slot in slots if slot._posture_inherited]
    for slot in follows:
        if (
            slot.key in owed
            or _picked_since_boot(state, _session_of(slot))
            or (only is not None and slot._created_by == creator.key and slot is not only)
        ):
            slot._posture_inherited = False
    try:
        _apply_inherited_postures(
            state, creator, may_raise=True, audit_caller=lambda _c: "dashboard:kept_after_restart"
        )
    except Exception:
        logger.warning("Could not hand a kept mode to the workers of %s", key, exc_info=True)
    finally:
        # The walk marks *creator* as a person's pick: true of a kept chat, which
        # :func:`_restore_kept` marked, and not of a worker that follows its own creator.
        for slot in follows:
            slot._posture_inherited = True
            if _held_mode(slot):
                getattr(state, _BACK_ATTR).waiting.discard(slot.key)


def _follow_creator(state: Any, slot: Any) -> None:
    """Give a worker that came back after its creator what that creator hands it.

    Only a mode this boot gave back, down a line of workers nobody picked a mode for
    since: any other mode reaches a worker by the next pick on its creator, as ever.
    """
    back = getattr(state, _BACK_ATTR)
    line = [slot]
    while line[-1]._posture_inherited:
        creator = state.get_slot(line[-1]._created_by)
        if creator is None or creator in line:
            return
        line.append(creator)
    if len(line) == 1 or any(_picked_since_boot(state, _session_of(s)) for s in line):
        return
    entry = back.given.get(line[-1].key)
    if entry is not None and _held_mode(line[-1]) == entry.mode:
        _hand_down(state, line[1], line[1].key, only=slot)


def give_back(state: Any, slot: Any, *, unpressed: bool = False) -> None:
    """Give a chat the boot restore just built its kept mode, once. Never raises.

    Call it in the loop step that put *slot* in the list, with no await between, so
    the chat is never listed, read or sent to in another mode. A chat with no kept
    mode, or whose mode is refused, stays on Normal, which asks. After an All chats
    press the older kept mode is not given: the chat asks until the press reaches it
    (``mode_scope.reach_late_chats``), which passes *unpressed* for a chat All chats
    leaves alone. Does nothing outside the restore.
    """
    held = getattr(state, _HELD_ATTR, None)
    if not isinstance(held, tuple) or not _restoring(state):
        return
    back = getattr(state, _BACK_ATTR, None)
    if not isinstance(back, _Back):
        back = _Back()
        setattr(state, _BACK_ATTR, back)
    if unpressed:
        if slot.key not in back.late:
            return
        back.late.discard(slot.key)
        if slot.key in back.given:
            return
    elif slot.key in back.seen:
        return
    back.seen.add(slot.key)
    entry = next((e for e in held if e.key == slot.key and e.keep), None)
    try:
        if entry is not None and entry.session == _session_of(slot):
            for sharing in list(state._slots.values()):
                # A chat with a mode of its own, Normal too, follows no creator.
                if _session_of(sharing) == entry.session:
                    sharing._posture_inherited = False
        if pressed_mode(state) and not unpressed:
            back.late.add(slot.key)
            return
        started = (
            entry is not None
            and entry.mode == "approve_for_me"
            and state.sessions.get_provider(entry.session) is not None
        )
        if entry is not None and _restore_kept(state, slot, entry):
            back.given[slot.key] = entry
            if started:
                back.restart.add(slot.key)
            _drop_pending(state, slot.key)
        if slot._posture_inherited:
            back.waiting.add(slot.key)
            _follow_creator(state, slot)
    except Exception:
        logger.warning("Could not keep the approval mode of chat %s", slot.key, exc_info=True)
        if entry is not None and slot.key not in back.given:
            _drop_approve_for_me(state, entry)


def _drop_pending(state: Any, key: str) -> None:
    """Take *key* out of the record's unresolved entries: its live mode is recorded now."""
    writer = getattr(state, _WRITER_ATTR, None)
    if isinstance(writer, _Writer) and any(p.key == key for p in writer.pending):
        with writer.commit:
            writer.pending = frozenset(p for p in writer.pending if p.key != key)
            writer.gen += 1


def _restore_wake_mark(slot: Any, entry: HeldMode) -> None:
    """Give a kept chat back the clean wake mark its signed record holds.

    Only a mark the restore set (``_wake_mark_restored``): a write that marked the
    chat since the boot read it stands. The session file never clears it.
    """
    if entry.wake_clean and getattr(slot, "_wake_mark_restored", False) is True:
        slot._wake_foreign_wrote = False
    slot._wake_mark_restored = False


async def _append_row(state: Any, slot: Any, entry: HeldMode) -> bool:
    """The turned-off row in *slot*, whose card carries the button that turns it back on.

    Returns whether the row was written: not when the chat closed, got the mode back
    or was given another one while its window was read.
    """
    from kiro_crew.dashboard.state import load_window_off_loop

    # A restored chat's window may still be on disk; appending reads it, so the read
    # happens off the loop first.
    await load_window_off_loop(slot)
    if not _owed(state, slot, entry):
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
        _set_pending(state, frozenset(replace(entry, keep=False) for entry, _ in lost))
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
    """Take back the key :func:`_restore_kept` put back when a later step failed."""
    if entry.mode != "approve_for_me" or not entry.session:
        return
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys

    approve_for_me_keys(state).discard(entry.session)


async def _restore(state: Any, held: tuple[HeldMode, ...]) -> list[tuple[HeldMode, Any]]:
    """End what :func:`give_back` began. Returns the recorded chats owed a report.

    A chat something else than the restore built gets its mode here, and so does a
    worker whose creator the crew log confirmed since it came back.
    """
    if not isinstance(getattr(state, _HELD_ATTR, None), tuple):
        setattr(state, _HELD_ATTR, held)
    if not isinstance(getattr(state, _BACK_ATTR, None), _Back):
        setattr(state, _BACK_ATTR, _Back())
    back = getattr(state, _BACK_ATTR)
    # A History reopen holds its chat out of the list until it publishes; the restore
    # stays open for it, so it still gets its mode or its report.
    building = getattr(state, "_slots_under_construction", ())
    while any(entry.key in building for entry in held):
        await asyncio.sleep(0.05)
    for entry in held:
        slot = state.get_slot(entry.key)
        if slot is not None:
            give_back(state, slot)
    for key in sorted(back.waiting):
        slot = state.get_slot(key)
        if slot is not None and slot._posture_inherited:
            _follow_creator(state, slot)
    if back.late:
        from kiro_crew.dashboard.mode_scope import reach_late_chats

        await reach_late_chats(state)
    lost: list[tuple[HeldMode, Any]] = []
    for entry in held:
        slot = state.get_slot(entry.key)
        if slot is None:
            continue
        if entry.key in back.given:
            if entry.key in back.restart:
                await _restart_for_approve_for_me(state, slot, entry)
        elif entry.mode not in _QUIET_MODES and _owed(state, slot, entry):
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
            if not _owed(state, slot, entry):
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
            landed = [(entry, slot) for entry, slot in landed if _owed(state, slot, entry)]
            if not landed:
                continue
            _notify_lost(state, mode, landed)
        except Exception:
            logger.warning("Could not post the restart-ended %s note", mode, exc_info=True)
