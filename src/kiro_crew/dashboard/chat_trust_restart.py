"""A chat's approval mode kept across a gateway exit the user did not choose.

An owner's Trust, Trust reads and Approve for me on a chat (``_ChatSlot._trust`` /
``._trust_reads`` / ``approve_for_me.approve_for_me_keys``), whether a Trust is the
owner's own (``_trust_owner_set``, who set it: every Trust answers alike), and whether
the chat's mode is its own pick rather than the All chats default
(``_mode_own_pick``, recorded for a Normal pick too) stay on across every exit the
user did not choose: the in-place re-exec behind the
dashboard Restart button and an applied update, ``kirocrew restart``, a supervisor
relaunch after a crash or kill, and a host reboot. A stop the user chose ends them
(``kept_grants.boot_verdict``), but for one case: an Ask Kiro Crew chat in Approve for me,
given as it was made or picked in it, goes on after the desktop app's Quit (:func:`_going_on`).
A chat that comes back without its mode is told why, because a loop or a long task left running
in it would otherwise wait on an approval prompt nobody is watching. A chat that kept its mode
is told nothing: its tools run as they did before the exit, so there is nothing to act on.

* :func:`record` writes the open chats that hold a mode to the signed
  ``kept_grants.CHATS_RECORD``. The periodic flush and the shutdown save call it off
  the event loop, and so does a write :func:`note_trust_changed` schedules right
  after any slot's mode changes (:func:`start_prompt_writer`), so a mode turned off
  just before a crash does not come back.
* :func:`arm` runs at boot before the restore: it takes the previous process's record
  and only then lets this process write.
* A kept entry belongs to one chat and waits for that chat. Until the chat has taken its
  mode the entry is pending, while the restore runs and for as long as the chat's file
  cannot be read: every write of the record holds it, and only what would also end the
  mode of a chat that is open ends or narrows it, on disk before that is answered: a pick
  in that chat (:func:`note_mode_pick`), a mode for every chat, an All chats press
  (:func:`narrow_kept`), a Bot's new Profile mode (``pending_modes.end_for_bot``), a policy,
  or, for Approve for me, YOLO for the whole gateway (:func:`end_in_missing_chats`).
* :func:`restore_chat` runs for each chat as the restore rebuilds it, so a chat that
  the session list already shows holds its mode before a person writes in it.
* :func:`restore_or_report` runs after the restore. A kept chat gets its mode back
  (Approve for me goes back into the keys and its idle session is started again, so
  the engine switch is set when it next starts)
  through the picker's own writes, audited as ``mode_change:<mode>``, and its workers
  follow it the way a picker pick makes them. No note and no row says so. The chats
  that came back without their mode are reported off the boot path, in a task
  (:func:`_report_lost`): each gets the turned-off row with its button, and the bell
  gets one note per mode, which names the chat when only one lost it and the count
  when more did. The session list therefore never waits on a chat's window read. The
  entry of a chat whose file could not be read stays pending, and the chat takes its
  mode when it is opened later (:func:`chat_opened_late`).

A kept chat's entry also says whether its job wakes were clean (``wake_clean``: nobody
but the owner and the chat's verified creator wrote in it), written with the mode by
every record write. A restore that gives the mode back gives a clean mark back too,
unless someone else wrote in the chat since the boot read it. The session file never
clears the mark.

Which chats are kept: an owner's chat whose mode is its own. Not kept, and reported
as today: an app-owned chat (``_app``, never recorded, because the app sets its mode
again), a worker whose posture its creator handed it (``_posture_inherited``, which
follows its creator again), a crewmate chat on the mode its Profile seeded
(``_member_approval_seeded``, seeded again at its next turn), and a Crew Mode card's
crew-member trust (``_trust_card_scoped``). A crewmate chat on the mode the owner picked in
it (``_own_mode``) is kept, and takes that back while its Profile still names the mode it
named then (``HeldMode.over``). A restore also needs the chat to address the same session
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
from collections.abc import Collection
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
#: The entries :func:`restore_chat` gave back while the restore still ran.
_EARLY_ATTR = "_chat_trust_restored_early"
#: The report task this boot's restore started (:func:`report_task`).
_REPORT_ATTR = "_chat_trust_report"
#: The modes that ended in every chat since the boot, and when (:func:`end_in_missing_chats`).
_ENDED_ATTR = "_chat_trust_ended"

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
    (``background_tasks.wake_withholds_grants``). *over* is the Profile mode the owner
    picked *mode* over in the chat (:func:`_picked_over`), ``""`` when it is no such pick.
    *panel* says an Ask Kiro Crew chat is in Approve for me, given as it was made or picked in
    it; *from_panel* that it is one at all (``_panel_mode``).
    """

    key: str
    mode: str
    session: str = ""
    keep: bool = False
    owner_set: bool = False
    own_pick: bool = False
    wake_clean: bool = False
    over: str = ""
    panel: bool = False
    from_panel: bool = False

    def ended(self) -> "HeldMode | None":
        """What is left once the mode ended: of an Ask Kiro Crew chat, whose chat it is, for a
        later pick in it."""
        if not self.from_panel:
            return None
        return HeldMode(self.key, "normal", self.session, keep=True, from_panel=True)

    @property
    def holds_nothing(self) -> bool:
        """Whether it says whose chat it is and no more."""
        return self.mode == "normal" and not self.own_pick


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
    # The verified entries whose chat is not back yet. Until it is, they count as held,
    # so a flush or a mode change in the boot window cannot drop a grant a crash would
    # then lose. Changed under *commit* (:func:`_change_pending`).
    pending: frozenset[HeldMode] = frozenset()
    # What became of a recorded entry before its chat was back: the entry that stands
    # for it now, or None when a newer choice of the owner's ended it.
    changed: dict[HeldMode, HeldMode | None] = field(default_factory=dict)
    # A widening pick's entries, saved before the pick takes effect (:func:`propose`)
    # and held in every write until it took effect or was refused.
    proposed: dict[str, HeldMode] = field(default_factory=dict)
    # The mark of the desktop app's Quit that this process heard of (:func:`note_app_quit`),
    # and the one the record on disk names.
    app_quit: str = ""
    noted_quit: str = ""

    def standing(self, entry: HeldMode) -> HeldMode | None:
        """What recorded *entry* may still give its chat, None for nothing."""
        return self.changed.get(entry, entry)


def _held_mode(slot: Any) -> str:
    if getattr(slot, "_trust", False) is True:
        return "trust"
    if getattr(slot, "_trust_reads", False) is True:
        return "trust_reads"
    return ""


def _recorded_mode(state: Any, slot: Any) -> str:
    """What the record keeps for *slot*: its held mode, Approve for me, or an own Normal. An Ask
    Kiro Crew chat's Normal too: its entry says whose chat it is (:attr:`HeldMode.from_panel`)."""
    mode = _held_mode(slot)
    if mode:
        return mode
    from kiro_crew.dashboard.approve_for_me import approve_for_me_keys

    if _session_of(slot) in approve_for_me_keys(state):
        return "approve_for_me"
    own = getattr(slot, "_mode_own_pick", False) is True
    return "normal" if own or _from_panel(slot) else ""


def _from_panel(slot: Any) -> bool:
    """Whether the Ask Kiro Crew panel made *slot*'s chat: by what the gateway noted then, never
    by the origin its transcript names."""
    return getattr(slot, "_panel_mode", None) is not None


#: :attr:`HeldMode.over` for a Profile that names no mode.
NO_PROFILE_MODE = "unset"
#: :attr:`HeldMode.over` for a Profile whose settings could not be read at the pick.
UNREAD_PROFILE_MODE = "unread"


def _picked_over(slot: Any, mode: str) -> str:
    """The Profile mode the owner's pick of *mode*, which *slot* holds, stands over; ``""``: it
    is no such pick."""
    owners = mode != "trust" or getattr(slot, "_trust_owner_set", False) is True
    return _stands_over(slot) if getattr(slot, "_own_mode", "") == mode and owners else ""


def _stands_over(slot: Any) -> str:
    """The Profile mode a pick in *slot* stands over, the one last compared with the chat;
    ``""``: not a Bot's chat."""
    return (slot._member_approval_from or NO_PROFILE_MODE) if _is_bots(slot) else ""


def _is_bots(slot: Any) -> bool:
    """Whether a Bot's Profile seeds *slot*: it did, or its settings could not be read yet."""
    if getattr(slot, "_member_approval_seeded", False):
        return True
    return getattr(slot, "_member_approval_from", None) == UNREAD_PROFILE_MODE


def clear_own_mode(slot: Any, flag: str, on: bool) -> None:
    """Called by a slot's setters on every write of a mode *flag*: the owner's kept pick ends.

    Turning off the flag the pick does not rest on (Reads under a Trust) ends nothing.
    """
    own = getattr(slot, "_own_mode", "")
    if on or own == flag or own not in _MODE_LABELS:
        slot._own_mode = ""


def _keepable(slot: Any, own_mode: bool = False) -> bool:
    """Whether *slot*'s mode is the owner's own pick on it (see the module docstring)."""
    return not (
        getattr(slot, "_posture_inherited", False)
        or (_is_bots(slot) and not own_mode)
        or (getattr(slot, "_trust_card_scoped", False) and slot._trust)
    )


def _wake_clean(slot: Any, own_mode: bool = False) -> bool:
    """Whether a kept *slot*'s wake mark is clean now (see :class:`HeldMode`)."""
    return _keepable(slot, own_mode) and getattr(slot, "_wake_foreign_wrote", True) is False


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
            over = _picked_over(slot, mode)
            held.add(
                HeldMode(
                    key,
                    mode,
                    _session_of(slot),
                    _keepable(slot, bool(over)),
                    owner_set=mode == "trust" and getattr(slot, "_trust_owner_set", False) is True,
                    own_pick=getattr(slot, "_mode_own_pick", False) is True,
                    wake_clean=_wake_clean(slot, bool(over)),
                    over=over,
                    panel=getattr(slot, "_panel_mode", None) == mode,
                    from_panel=_from_panel(slot),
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
    keys = {h.key for h in held if not h.holds_nothing}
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
    if getattr(_giving_back, "on", False):
        # The record holds this mode for this chat already: the live chat now says what
        # its pending entry said. Nothing narrowed, and a write another change waits
        # for must not start over for each of a thousand chats that come back.
        _schedule_write()
        return
    _drop_record_if_narrowed(target)
    _schedule_write()


#: ``on`` while :func:`_restore_kept` gives a mode back on this thread.
_giving_back = threading.local()


def note_wake_mark_changed() -> None:
    """Schedule a record write for a changed wake mark. Safe on any thread; takes no lock.

    A wake mark is not a mode, so nothing is unlinked (:func:`_drop_record_if_narrowed`);
    the scheduled write records it, off the loop.
    """
    _schedule_write()


def _schedule_write() -> None:
    """Have the booted gateway's loop write the record soon. Safe on any thread."""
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
            held = list(_held_or_pending(state, writer))
            now = {(h.key, h.mode) for h in held}
            # Losing the owner's marker counts as a narrowing too, so the record never
            # brings back as the owner's own a Trust that someone else has set since.
            owned = {(h.key, h.mode) for h in held if h.owner_set}
            # So does losing the note that it goes on after the app's Quit.
            going_on = {(h.key, h.mode) for h in held if h.panel}
            # Only an entry a boot would give back (``keep``) can bring a mode back
            # after a crash; dropping a report-only one takes nothing away, so the
            # rewrite alone replaces it and the other chats stay on disk meanwhile.
            # A chat with no open slot holds nothing a live change could take away
            # (a recorded chat whose tab did not come back), so it narrows nothing;
            # the next rewrite leaves it out.
            slots = getattr(state, "_slots", None)
            live = set(slots) if isinstance(slots, dict) else None
            if any(
                (h.key, h.mode) not in now
                or (h.owner_set and (h.key, h.mode) not in owned)
                or (h.panel and (h.key, h.mode) not in going_on)
                for h in writer.written
                if h.keep and not h.holds_nothing and (live is None or h.key in live)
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
                held, app_quit = _held_or_pending(state, writer), writer.app_quit
                if held == writer.written and app_quit == writer.noted_quit:
                    return True

            def _body() -> dict[str, Any] | None:
                body = _chats_body(held)
                return {**body, "app_quit": app_quit} if body and app_quit else body

            # What the writer knows is on disk changes under the same lock as the
            # file, so a mode change that follows sees the record it must remove.
            def _committed() -> None:
                writer.written, writer.noted_quit = held, app_quit

            outcome = kept_grants.commit_then_publish(
                kept_grants.CHATS_RECORD,
                _RECORD_KIND,
                _body,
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


def note_app_quit(state: Any, mark: str) -> None:
    """BLOCKING. The desktop app's Quit ends this process, which heard of no other stop: the
    record says so, naming the *mark* it left, for :func:`_going_on` at the next start.

    A stop the user chose since then has put its own mark there, and a Quit no gateway heard is
    named by no record, so after both every mode ends. So does Approve for me in a chat where a
    policy, a governance profile or the engine holds it off by now. Never raises."""
    from kiro_crew.dashboard.approve_for_me import picker_shows

    writer = getattr(state, _WRITER_ATTR, None)
    if not isinstance(writer, _Writer):
        return
    try:
        for slot in list(state._slots.values()):
            if _from_panel(slot) and not picker_shows(state, _session_of(slot)):
                slot._panel_mode = ""
        writer.app_quit = mark
    except Exception:
        logger.warning("Could not tell which chats go on after the Quit", exc_info=True)
    record_acknowledged(state)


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
                # A pick over a Profile is kept by *over*: a release from before that field
                # cannot compare the Profile, so it must not keep the mode.
                "keep": h.keep and not h.over,
                "owner_set": h.owner_set,
                "own_pick": h.own_pick,
                "wake_clean": h.wake_clean,
                "over": h.over if h.keep else "",
                # Only where they say something: a record has a size it can be read back at.
                **({"panel": True} if h.keep and h.panel else {}),
                **({"from_panel": True} if h.from_panel else {}),
            }
            for h in sorted(held)
        ]
    }


def expect_record(state: Any) -> None:
    """Mark *state* as one whose boot keeps the chats record. Call before it serves."""
    from kiro_crew.dashboard import pending_modes

    setattr(state, _EXPECTED_ATTR, True)
    pending_modes.expect(state)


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
    in_chat: bool = True,
    still: Callable[[], bool] | None = None,
    to_come: bool = False,
) -> Callable[[], None] | None:
    """Save a pick that widens a chat's mode before it takes effect.

    *slots* are about to take *mode* (Trust, Trust reads or Approve for me), with
    *own_pick* the own-pick bit each will hold (``None``: the owner's pick is the
    chat's own, any other keeps the chat's bit; All chats passes False). *in_chat* False: the
    pick names no chat, so it is no pick in any. *still*,
    asked under the writer's lock before the entries go in and after the write,
    says no newer pick began in those chats since the caller read them
    (``mode_scope.begin_pick`` moves the count before it drops older entries). Their
    entries go into the chats record first, durably (:func:`record_acknowledged`,
    through ``kept_grants.commit_then_publish``), and stay in every later write until
    the returned release runs, once the pick took effect or was refused. Returns
    ``None`` when the record could not be saved (no signing key, a full disk, a boot
    that has not run :func:`arm` yet): the caller then refuses the pick with a
    retryable error and changes nothing. A state no boot keeps a record for (no
    :func:`expect_record`) has nothing to save first. *to_come* says that *slots* stand for
    Ask Kiro Crew chats about to be made, whose keys the caller holds
    (``begin_slot_construction``).
    MAY BLOCK (one write and two syncs): call it off the event loop.
    """
    writer = getattr(state, _WRITER_ATTR, None)
    building = getattr(state, "_slots_under_construction", ())
    own = owner_set and in_chat and own_pick is not False
    entries = {
        slot.key: HeldMode(
            slot.key,
            mode,
            _session_of(slot),
            _keepable(slot, own),
            owner_set=mode == "trust" and owner_set,
            own_pick=(
                (owner_set or getattr(slot, "_mode_own_pick", False) is True)
                if own_pick is None
                else own_pick
            ),
            wake_clean=_wake_clean(slot, own),
            over=_stands_over(slot) if own else "",
            panel=mode == "approve_for_me" and (to_come or (own and _from_panel(slot))),
            from_panel=to_come or _from_panel(slot),
        )
        for slot in slots
        if getattr(slot, "memory_mode", "persistent") == "persistent"
        and (to_come or slot.key not in building)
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
        # A pick ends its own chats' kept entries, as :func:`note_mode_pick` does, here
        # before the record that holds this pick is written, so that drop never removes
        # it again. The write below replaces the record in one rename.
        sessions = {entry.session for entry in entries.values()}
        _change_pending_locked(writer, _ends_sessions(sessions))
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


def booted_gateway() -> tuple[Any, asyncio.AbstractEventLoop] | None:
    """``(state, loop)`` of the booted gateway, or None. Safe on any thread."""
    target = _prompt_target
    state = target.state() if target is not None else None
    return (state, target.loop) if target is not None and state is not None else None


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
        over = str(chat.get("over") or "")
        if "over" not in chat and mode != "trust" and chat.get("keep") is False:
            # A release from before that field kept no pick in a Bot's chat, and named no
            # Profile mode with it: the stricter of the two holds. A Trust is not taken.
            # It wrote a worker that follows its creator the same way, own-pick mark and
            # all: that mode is not the worker's own, and stays lost.
            older_pick = chat.get("own_pick") is True and _bots_session(session) is True
            over = UNREAD_PROFILE_MODE if older_pick else ""
        keep = signed and (chat.get("keep") is True or bool(over)) and bool(session)
        from_panel = signed and chat.get("from_panel") is True and bool(session)
        held[
            HeldMode(
                key,
                str(mode),
                session if keep or from_panel else "",
                keep,
                owner_set=keep and mode == "trust" and chat.get("owner_set") is True,
                own_pick=keep and chat.get("own_pick") is True,
                wake_clean=keep and _recorded_wake_clean(chat, session),
                over=over if keep else "",
                panel=keep and chat.get("panel") is True,
                from_panel=from_panel,
            )
        ] = None
    return tuple(held)


def _recorded_wake_clean(chat: dict[str, Any], session: str) -> bool:
    """The clean wake mark *chat*'s record entry holds. An older release's entry has no
    such key: an owner's chat comes back clean, and a Bot's, where others write, marked."""
    if "wake_clean" in chat:
        return chat["wake_clean"] is True
    return _bots_session(session) is False


def _bots_session(session: str) -> bool | None:
    """Whether *session* is a Bot's chat or its worker's; ``None``: not known."""
    try:
        from kiro_crew.dashboard.background_tasks import is_bot_session

        return is_bot_session(session) or _vouched_worker(session)
    except Exception:  # noqa: BLE001 -- the callers take the stricter answer
        return None


def _vouched_worker(session: str) -> bool:
    """Whether the gateway recorded *session* as a Bot's worker when it was made. A start
    knows no worker by its key yet, and the session's own record is not proof: this copy
    (``_durable_vouch``) is in a directory no agent reaches. None there: no."""
    from kiro_crew._durable_vouch import read_durable_vouch
    from kiro_crew.execution_context import EXECUTION_CONTEXT_KEY, execution_from_record
    from kiro_crew.mate_worker import is_own_worker_execution

    record = read_durable_vouch(session)
    return record is not None and is_own_worker_execution(
        execution_from_record({EXECUTION_CONTEXT_KEY: record})
    )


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
    each chat it held is audited as turned off and is not returned, since the
    user ended the modes on purpose, but for those that go on (:func:`_going_on`). Never raises.
    """
    held: tuple[HeldMode, ...] = ()
    signed: tuple[HeldMode, ...] = ()
    on_disk: tuple[HeldMode, ...] = ()
    try:
        legacy = _take_legacy()
        if kept_grants.boot_verdict() == kept_grants.VERDICT_KEPT:
            body = kept_grants.read_record(kept_grants.CHATS_RECORD, _RECORD_KIND)
            signed = on_disk = _parse_chats(body.get("chats"), signed=True) if body else ()
            # The signed record is this release's; a legacy one only adds notices.
            known = {entry.key for entry in signed}
            held = signed + tuple(entry for entry in legacy if entry.key not in known)
        else:
            cleared = kept_grants.cleared_record(kept_grants.CHATS_RECORD) or {}
            ended = _parse_chats(cleared.get("chats"), signed=True)
            quit_mark = cleared.get("app_quit")
            held = signed = _going_on(
                ended, app_quit=bool(quit_mark) and quit_mark == kept_grants.stop_mark()
            )
            on = {entry.key for entry in signed if entry.panel}
            for entry in ended:
                if entry.key not in on and not entry.holds_nothing:
                    _audit("mode_change:normal", "disabled", f"{entry.key}, cleared_by_user_stop")
    except Exception:
        logger.debug("Could not take the previous chat approval-mode record", exc_info=True)
    setattr(state, _WRITER_ATTR, _Writer(written=frozenset(on_disk), pending=frozenset(signed)))
    # What came before the record was read counts as if it came now.
    picked: set[str] = getattr(state, _PICKS_ATTR, None) or set()
    if picked:
        _change_pending(state, _ends_sessions(None if _ALL_SESSIONS in picked else picked))
    ended_everywhere = ended_modes(state)
    if ended_everywhere:
        _change_pending(state, _ends_modes(ended_everywhere))
    if signed and not on_disk and not record_acknowledged(state):
        # The stop cleared the record. As a pick that cannot be saved, nothing goes on unsaved.
        _change_pending(state, _ends_sessions(None))
        for entry in signed:
            if not entry.holds_nothing:
                _audit("mode_change:normal", "disabled", f"{entry.key}, kept_record_not_saved")
        held = signed = tuple(left for entry in signed if (left := entry.ended()))
    return held


def _going_on(ended: tuple[HeldMode, ...], *, app_quit: bool) -> tuple[HeldMode, ...]:
    """What a stop the user chose leaves of the modes it *ended*.

    After the desktop app's Quit (*app_quit*, :func:`note_app_quit`), an Ask Kiro Crew chat in
    Approve for me, given as it was made or picked in it, goes on in it as after an update: the
    restore's own checks are what can refuse it. Any other mode of such a chat ends, and after
    any other stop each does: its entry then only says whose chat it is, for a later pick in it.
    """
    left = (
        # The mode alone: what the stop ended of its job wakes stays ended.
        replace(entry, wake_clean=False) if app_quit and entry.panel else entry.ended()
        for entry in ended
    )
    return tuple(entry for entry in left if entry is not None)


#: What becomes of a pending entry: itself, another that stands for it, or None.
_Change = Callable[[HeldMode], "HeldMode | None"]


def _ends_sessions(sessions: set[str] | None) -> _Change:
    """Ends the entries of *sessions*, every entry when ``None``."""
    return lambda entry: None if sessions is None or entry.session in sessions else entry


def _ends_modes(modes: Collection[str]) -> _Change:
    """Refuses the entries that hold one of *modes*: their chats are told, and take none."""
    return lambda entry: (
        replace(entry, keep=False) if entry.keep and entry.mode in modes else entry
    )


@dataclass(frozen=True)
class _Moved:
    """What :func:`_change_pending` did with one pending entry."""

    #: The entry the last process recorded, which the pending one stood for.
    recorded: HeldMode
    after: HeldMode | None


def _change_pending_locked(writer: _Writer, change: _Change) -> dict[HeldMode, _Moved]:
    """:func:`_change_pending` in memory only. Call with ``writer.commit`` held."""
    # By the recorded entry, however often what stands for it has changed.
    origins = {stands: origin for origin, stands in writer.changed.items() if stands is not None}
    moved = {
        entry: _Moved(origins.get(entry, entry), after)
        for entry in writer.pending
        if (after := change(entry) or entry.ended()) != entry
    }
    if not moved:
        return moved
    writer.pending = (writer.pending - moved.keys()) | {
        to.after for to in moved.values() if to.after is not None
    }
    writer.changed.update((to.recorded, to.after) for to in moved.values())
    writer.gen += 1
    return moved


def pending(state: Any) -> frozenset[HeldMode]:
    """The kept entries whose chat has not taken its mode back, and that would give one."""
    writer = getattr(state, _WRITER_ATTR, None)
    if not isinstance(writer, _Writer):
        return frozenset()
    return frozenset(entry for entry in writer.pending if entry.keep)


def change_pending(state: Any, change: _Change) -> bool:
    """:func:`_change_pending` for a change of the owner's that names no slot. Any thread.
    Whether it changed anything."""
    return bool(_change_pending(state, change))


def _change_pending(
    state: Any, change: _Change, *, and_on_disk: Callable[[HeldMode], bool] | None = None
) -> dict[HeldMode, _Moved]:
    """Change the kept entries whose chat is not back yet, here and on disk. Any thread.

    A record that would give back what *change* took, or an entry *and_on_disk* names, is
    gone when this returns, before whatever took it is answered; the entries it leaves are
    written again right after (a caller that answers a request writes them itself,
    ``record_acknowledged``). Fewer kept chats after a crash in between, never more.
    Returns what changed.
    """
    writer = getattr(state, _WRITER_ATTR, None)
    if not isinstance(writer, _Writer):
        return {}
    with writer.commit:
        moved = _change_pending_locked(writer, change)
        # A report-only entry gives nothing back, so dropping one leaves the record.
        # Nor does the entry a widening pick saved for itself (:func:`propose`) go.
        own = writer.proposed.values()
        stale = any(
            entry.keep
            and not entry.holds_nothing
            and (entry in moved or (and_on_disk is not None and and_on_disk(entry)))
            and entry not in own
            for entry in writer.written
        )
        if stale:
            writer.gen += 1
            if kept_grants.remove_record(kept_grants.CHATS_RECORD):
                writer.written = frozenset()
    if moved or stale:
        _schedule_write()
    return moved


def note_mode_pick(state: Any, slot: Any, mode: str = "") -> None:
    """Record an explicit approval-mode pick on *slot* (every chat when ``None``).

    Called by ``apply_approval_mode``, the path a mode pick takes, before it writes
    anything, and by the picks with a path of their own: Trust or Reads on a tool card, and
    Approve for me turned off. A kept mode the boot restore has not applied yet to that session
    is then not applied: the owner's newer choice wins, even a Normal picked on a chat
    that is still Normal. The other chats' kept modes wait for their own chats. YOLO
    for the whole gateway is no pick in any chat: once it is on it ends the kept Approve
    for me (:func:`end_in_missing_chats`) and no other mode. Never raises.
    """
    if slot is None and mode == "yolo":
        return
    try:
        picked = getattr(state, _PICKS_ATTR, None)
        if not isinstance(picked, set):
            picked = set()
            setattr(state, _PICKS_ATTR, picked)
        picked.add(_session_of(slot) if slot is not None else _ALL_SESSIONS)
        if isinstance(getattr(state, _WRITER_ATTR, None), _Writer):
            session = None if slot is None else _session_of(slot)
            _change_pending(
                state,
                _ends_sessions(None if session is None else {session}),
                # A chat that took its mode back in this start: what the record says of it
                # goes before the pick is written, not with it.
                and_on_disk=(
                    None
                    if getattr(state, _RESTORED_ATTR, False)
                    else lambda entry: session is None or entry.session == session
                ),
            )
        else:
            # The record is not read yet (:func:`arm`), so what it holds for the chat is not
            # known: all of it goes, so a crash cannot bring back what this pick overrode. A
            # pick in one chat waits for that read first (``mode_scope.until_kept_is_read``).
            kept_grants.remove_record(kept_grants.CHATS_RECORD)
    except Exception:
        logger.debug("Could not record an approval-mode pick", exc_info=True)


def ended_modes(state: Any) -> dict[str, int]:
    """The modes that ended in every chat since the boot (:func:`end_in_missing_chats`), each
    with its place among the changes of a mode (``late_press.arrive``) when it last did."""
    ended: dict[str, int] = getattr(state, _ENDED_ATTR, {})
    return ended


def end_in_missing_chats(state: Any, modes: frozenset[str]) -> None:
    """The modes *modes* ended in every chat: a policy denied them, or YOLO was turned on
    for the whole gateway, which ends Approve for me. No kept entry gives one back, now or
    later, and no older All chats press or pick that waits for its chat goes on to give one.

    A policy that allows the mode again brings back no grant it ended, on a chat that is
    open or on one that is not back yet. Any thread; never raises.
    """
    # circular import: late_press reads the kept entries here
    from kiro_crew.dashboard import late_press

    try:
        # Noted first: :func:`arm` on another thread reads it after it attached the writer.
        ended = dict.fromkeys(modes, late_press.arrive())
        setattr(state, _ENDED_ATTR, {**ended_modes(state), **ended})
        _change_pending(state, _ends_modes(modes))
    except Exception:
        logger.warning("Could not end a mode in the chats that are not back", exc_info=True)


#: The modes from the one that asks most to the one that asks least.
_WIDTH = {"normal": 0, "trust_reads": 1, "approve_for_me": 2, "trust": 3}


def is_wider(entry: HeldMode, mode: str) -> bool:
    """Whether kept *entry* would let its chat run more than *mode* does."""
    return entry.keep and _WIDTH[entry.mode] > _WIDTH[mode]


def narrow_kept(state: Any, mode: str, reaches: Callable[[HeldMode], bool]) -> Callable[[], None]:
    """An All chats press of *mode*: no kept entry it *reaches* gives back more than that.

    Reads stands in for a wider mode when that is what was pressed; anything else asks
    until the restore ends and the press reaches the chat itself
    (``late_press.finish_late_press``). Returns the undo, for a press that was refused.
    """

    def _narrow(entry: HeldMode) -> HeldMode | None:
        if not is_wider(entry, mode) or not reaches(entry):
            return entry
        if mode == "trust_reads":
            return replace(entry, mode=mode, owner_set=False, own_pick=False, panel=False)
        return None

    moved = _change_pending(state, _narrow)

    def _undo() -> None:
        writer = getattr(state, _WRITER_ATTR, None)
        if not moved or not isinstance(writer, _Writer):
            return
        with writer.commit:
            for entry, to in moved.items():
                if writer.standing(to.recorded) != to.after or (
                    to.after is not None and to.after not in writer.pending
                ):
                    # Its chat is back, or something newer decided it since.
                    continue
                writer.pending = frozenset(p for p in writer.pending if p != to.after) | {entry}
                writer.changed[to.recorded] = entry
            _change_pending_locked(writer, _ends_modes(ended_modes(state)))
            writer.gen += 1
        _schedule_write()

    return _undo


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
    if entry.over:
        for other in sharing:
            # Its next turn seeds the Profile's mode, which the ceiling may permit.
            other._member_approval_seeded, other._member_approval_from = False, None
    _clear_grants(state, slot, sharing, entry, policy=policy_written)
    _audit(f"mode_change:{entry.mode}", "denied", f"{entry.key}, reason:refused")


def _clear_grants(
    state: Any, slot: Any, sharing: list[Any], entry: HeldMode, *, policy: bool
) -> None:
    """End Trust and Reads in *entry*'s chat, and with *policy* what the session stored of it."""
    for other in sharing:
        other._trust = False
        other._trust_reads = False
    if policy:
        try:
            from kiro_crew.safety_override import safety_override

            keep = safety_override().has_grant() and state.yolo_reaches(slot) is True
        except Exception:
            keep = False
        if not keep:
            state.sessions.set_approval_policy(entry.session, "")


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
    from kiro_crew.dashboard.mode_scope import keep_own_mode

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
    # One chat on its session takes what the record says of it, so nothing narrows.
    _giving_back.on = len(sharing) == 1
    try:
        kept = _give_back(state, slot, entry, sharing)
        if kept and entry.over:
            keep_own_mode(state, slot, entry.mode)
        return kept
    finally:
        _giving_back.on = False


def _give_back(state: Any, slot: Any, entry: HeldMode, sharing: list[Any]) -> bool:
    """The writes of :func:`_restore_kept`, once nothing refuses them."""
    from kiro_crew.dashboard.crewmate_approval import note_taken

    for other in sharing:
        # A kept mode is the chat's own, never one its creator handed it: the chat was
        # recorded so, and stops following its creator as it did when it was picked.
        other._posture_inherited = False
        if entry.panel:
            other._panel_mode = entry.mode
        if entry.over:
            # So its next turn does not seed the Profile's mode over it.
            note_taken(other, "" if entry.over == NO_PROFILE_MODE else entry.over)
    _restore_wake_mark(slot, entry)
    if entry.mode in _QUIET_MODES:
        if entry.over and _held_mode(slot):
            # The Profile's mode, seeded as the chat was opened during this restore.
            _clear_grants(state, slot, sharing, entry, policy=True)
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
    return True


def _keep_for_late_sharers(state: Any, slot: Any, entry: HeldMode) -> None:
    """Give *slot*'s kept mode to the chats of its session that were rebuilt after it.

    Only while *slot* still holds it: a policy that denied the mode since took it from the
    live chat, and one that allows it again gives nothing back.
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    if _recorded_mode(state, slot) != entry.mode:
        return
    picked: set[str] = getattr(state, _PICKS_ATTR, set())
    if _ALL_SESSIONS in picked or entry.session in picked:
        return
    holds = (_held_mode(slot), slot._mode_own_pick)
    if any(
        effective_session_key(other) == entry.session
        and (_held_mode(other), other._mode_own_pick) != holds
        for other in list(state._slots.values())
    ):
        _restore_kept(state, slot, entry)


def _hand_to_workers(state: Any, entry: HeldMode) -> None:
    """Hand *entry*'s mode to its chat's inheriting workers, while the chat holds it."""
    from kiro_crew.dashboard.chat_handlers import _apply_inherited_postures

    slot = state.get_slot(entry.key)
    if slot is None or entry.mode in _QUIET_MODES or _held_mode(slot) != entry.mode:
        return
    try:
        _apply_inherited_postures(
            state, slot, may_raise=True, audit_caller=lambda _c: "dashboard:kept_after_restart"
        )
    except Exception:
        logger.warning("Could not hand a kept mode to the workers of %s", entry.key, exc_info=True)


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


async def restore_chat(state: Any, held: tuple[HeldMode, ...], key: str) -> None:
    """Give the chat *key* its kept mode back as soon as the restore rebuilt it.

    A chat that lost its mode is left to :func:`restore_or_report`, which tries once
    more and reports it. Workers take their creator's mode there too: which of them
    share a session is known only once every chat is back. Never raises.
    """
    slot = state.get_slot(key)
    if slot is None:
        return
    early: set[HeldMode] | None = getattr(state, _EARLY_ATTR, None)
    if early is None:  # one set for all: two chats can be here at once
        early = set()
        setattr(state, _EARLY_ATTR, early)
    for recorded in held:
        if recorded.key != key or recorded in early:
            continue
        entry = _standing(state, recorded)
        if entry is None:
            continue
        _note_panel(state, slot, entry)
        if entry.keep and await _keep(state, slot, entry):
            early.add(recorded)
            _resolve(state, entry)


def _standing(state: Any, recorded: HeldMode) -> HeldMode | None:
    """What *recorded* may still give its chat (:meth:`_Writer.standing`)."""
    writer = getattr(state, _WRITER_ATTR, None)
    return writer.standing(recorded) if isinstance(writer, _Writer) else recorded


def _resolve(state: Any, entry: HeldMode) -> None:
    """*entry*'s chat holds its mode: from here the live chat is what the record says of it."""
    writer = getattr(state, _WRITER_ATTR, None)
    if isinstance(writer, _Writer):
        with writer.commit:
            writer.pending = writer.pending - {entry}


async def restore_or_report(state: Any, held: tuple[HeldMode, ...]) -> None:
    """Give each kept chat its mode back, then report the ones that lost it in a task.

    A kept entry whose chat is open and may still hold the mode gets it back, with no
    note and no row. Every other recorded chat that came back without its mode is
    reported by :func:`_report_lost`, started here and not awaited, so the boot that
    calls this does not wait on a chat's window read. A chat whose file could not be read
    keeps its entry. Never raises: boot must not fail over this.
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
        # Plus each chat still to come: one that could not be read is not closed.
        unread = getattr(state, "unrestored_slot_keys", ())

        def _to_come(p: HeldMode) -> bool:
            return p.key in unread and state.get_slot(p.key) is None

        # Of one whose mode ended meanwhile, only whose chat it is.
        _change_pending(state, lambda p: p.ended() if _to_come(p) and not p.keep else p)
        _set_pending(
            state,
            frozenset(replace(entry, keep=False) for entry, _ in lost),
            and_still=lambda p: p.keep and _to_come(p),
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
        _set_pending(state, frozenset(), and_still=lambda p: p.keep)
        logger.warning("Could not start the restart-ended approval mode report", exc_info=True)


async def chat_opened_late(state: Any, key: str) -> None:
    """Give chat *key* its kept mode when it is opened after the restore could not read it.

    Never raises.
    """
    writer = getattr(state, _WRITER_ATTR, None)
    if not isinstance(writer, _Writer) or getattr(state, _RESTORED_ATTR, False) is not True:
        return
    slot = state.get_slot(key)
    if slot is None:
        return
    waited = frozenset(p for p in writer.pending if p.key == key and (p.keep or p.from_panel))
    for entry in waited:
        _note_panel(state, slot, entry)
        if entry.keep and await _keep(state, slot, entry):
            _hand_to_workers(state, entry)
    if waited:
        _set_pending(state, frozenset(), and_still=lambda p: p not in waited)


def _set_pending(
    state: Any,
    entries: frozenset[HeldMode],
    *,
    and_still: Callable[[HeldMode], bool] = lambda _entry: False,
) -> None:
    """Make *entries* the record's unresolved kept entries, and write it. Never raises.

    *and_still* names the ones there now that stay.
    """
    writer = getattr(state, _WRITER_ATTR, None)
    if not isinstance(writer, _Writer):
        return
    with writer.commit:
        entries = entries | frozenset(p for p in writer.pending if and_still(p))
        if writer.pending == entries:
            return
        writer.pending = entries
        # A write that sampled the old entries must not commit over the new ones.
        writer.gen += 1
    # Only the rewrite: no unresolved entry is a mode a chat holds, so dropping one
    # takes nothing live away, and the record keeps every other chat until the
    # rewrite replaces it in one rename (:func:`_drop_record_if_narrowed` is for a
    # live mode turned off).
    _schedule_write()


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


async def _pick_stands(state: Any, slot: Any, entry: HeldMode) -> bool:
    """Whether *slot*'s Profile still names the mode the owner picked *entry*'s over.

    A changed one seeds the chat at its next turn. Where the mode at the pick is not known,
    a stricter Profile ends the pick and no other does. One that cannot be read ends nothing: a
    stricter one lowers the chat once it can (``crewmate_approval.settle_for_turn``).
    """
    if not entry.over:
        return True
    from kiro_crew.dashboard.crewmate_approval import file_mode_of

    now = await asyncio.to_thread(file_mode_of, slot)
    writer = getattr(state, _WRITER_ATTR, None)
    # Gone from there: a pick or a Profile save ended it during the read.
    still = not isinstance(writer, _Writer) or entry in writer.pending
    if not still or now is None:
        return still
    if entry.over == UNREAD_PROFILE_MODE:
        return not is_wider(entry, now or "trust")  # a Bot with no mode named runs on Trust
    return (now or NO_PROFILE_MODE) == entry.over


def _note_panel(state: Any, slot: Any, entry: HeldMode) -> None:
    """Note on *slot*'s chat that it is the panel's own, as its signed *entry* says, whatever
    becomes of the mode."""
    if not entry.from_panel or _session_of(slot) != entry.session:
        return
    for other in list(state._slots.values()):
        if not _from_panel(other) and _session_of(other) == entry.session:
            other._panel_mode = ""


async def _in_force(state: Any, slot: Any, entry: HeldMode) -> bool:
    """Whether Approve for me holds in the Ask Kiro Crew chat *slot* that comes back on it.

    What rules it out at a start (the policy, a governance profile, the engine) ends it for
    good. Held off only, its key would answer again once that is gone, without a new pick.
    """
    from kiro_crew.agent_sdk.kas_approve_for_me import refresh_engine_support
    from kiro_crew.dashboard.mode_scope import approve_for_me_applies

    await asyncio.to_thread(refresh_engine_support)  # nothing may have asked it so early
    if not await approve_for_me_applies(state, slot):
        _audit(f"mode_change:{entry.mode}", "denied", f"{entry.key}, reason:not_in_force")
        return False
    writer = getattr(state, _WRITER_ATTR, None)
    # Not the slot or the entry any more: something newer decided the chat during the reads.
    still = not isinstance(writer, _Writer) or entry in writer.pending
    return still and state.get_slot(entry.key) is slot


async def _keep(state: Any, slot: Any, entry: HeldMode) -> bool:
    """Give *slot* back the mode *entry* keeps for it. Returns success; never raises."""
    kept = False
    if entry.holds_nothing:
        return False
    try:
        if not await _pick_stands(state, slot, entry):
            return False
        if entry.panel and not await _in_force(state, slot, entry):
            return False
        kept = _restore_kept(state, slot, entry)
        if kept and entry.mode == "approve_for_me":
            await _restart_for_approve_for_me(state, slot, entry)
        return kept
    except Exception:
        logger.warning("Could not keep the approval mode of chat %s", entry.key, exc_info=True)
        if kept:
            # Only the key this restore put back: one a newer pick added stays.
            _drop_approve_for_me(state, entry)
        return False


async def _restore(state: Any, held: tuple[HeldMode, ...]) -> list[tuple[HeldMode, Any]]:
    """Give each kept chat its mode back. Returns the recorded chats owed a report."""
    lost: list[tuple[HeldMode, Any]] = []
    early: set[HeldMode] = getattr(state, _EARLY_ATTR, None) or set()
    for recorded in held:
        slot = state.get_slot(recorded.key)
        entry = _standing(state, recorded)
        # None: a newer choice of the owner's ended it before the chat was back, which is
        # no loss to report.
        if slot is None or entry is None:
            continue
        _note_panel(state, slot, entry)
        # An early one was given back as the chat was rebuilt. What the chat holds now is
        # that mode or a newer pick, and neither is a loss to report.
        if recorded in early:
            _keep_for_late_sharers(state, slot, entry)
            _hand_to_workers(state, entry)
            continue
        if entry.keep and await _keep(state, slot, entry):
            _hand_to_workers(state, entry)
            continue
        if entry.mode in _QUIET_MODES:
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
    _set_pending(state, frozenset(), and_still=lambda p: p.keep)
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
