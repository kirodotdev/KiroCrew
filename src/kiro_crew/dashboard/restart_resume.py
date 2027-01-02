"""Resume the chats a planned restart cut off; remember the ones a stop cut.

The dashboard's ``_restart_gateway`` behind ``POST /api/restart`` and Slack's
``/kirocrew restart`` call :func:`record_running_slots` to record chats with a
running turn just before ``close_all()`` cuts them. The next gateway start,
with or without a dashboard, takes that record once, deleting it before it
acts (:func:`take_intent`), and attempts to resume those chats through the
Resume-all run (``chat_resume_all.start_resume_all``), so its bound on
concurrent turns and every refusal it makes still apply. A Bot thread resumes
with them, though the Resume-all button counts only the chat page's sessions.
No resumed turn counts as one the person sent, so an operation only a person's
turn may run refuses inside it, as in a loop wake. A chat whose cut turn had not
handed the person's message to the agent yet resumes with that message
(:mod:`kiro_crew.dashboard.restart_unsent`), with the same rights. A crash writes no record:
with a dashboard its chats keep the Resume button and wait for the owner.
Without a valid record, this startup recovery path resumes no chats.

The gateway's graceful shutdown records the chats it cuts to a separate
last-stop record (``stop=True``), with the build that wrote it
(:func:`running_build`). An update reaches its new code through such a stop (the
desktop app's install, a service restart after ``kirocrew update``, the
boot-time apply), so the first boot after a stop decides once
(:func:`take_stop_cut_by_update`): when that boot runs another build than the
stop, it resumes the stop's chats the same way. A stop and start on the same
build resumes nothing; ``kirocrew resume`` (``kiro_crew.cli_resume``) still acts
on the record either way, and a boot that resumes none of the stop's chats logs
how many it names and that ``kirocrew resume`` resumes them
(:func:`log_last_stop`).

A stop can come before this start has resumed the chats its own records name: in the
seconds the saved chats come back, or while the resume waits for the boot's MCP apply.
Each chat is then judged by what cut *it*. The ones this start owed go back into the
planned restart's record with the time they were cut (:func:`_carry_over`), so the next
start resumes them on any build; the ones this stop cuts are in the last-stop record,
with this build.

:func:`record_running_slots` also records the sub-agent runs it cuts, by the
same kind and build, for :mod:`kiro_crew.subagent_restart_resume`.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import time
from collections.abc import Callable, Collection
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew import remote_turn
from kiro_crew.atomic_write import atomic_write
from kiro_crew.bounded_read import bounded_read
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard import owed_tabs, restart_unsent

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

INTENT_NAME = "resume-after-restart.json"
LAST_STOP_NAME = "resume-after-stop.json"
_INTENT_MAX_BYTES = 256 * 1024
#: A record older than this is not this boot's: a planned restart that never
#: happened left it, and a later crash boot must not resume those chats.
_INTENT_MAX_AGE_SECS = 30 * 60


#: Set on the dashboard state once this start has taken its records
#: (:func:`resume_after_restart`).
_TAKEN_ATTR = "_boot_records_taken"
#: When the chats in ``_boot_resume_held`` were cut, the earliest of them.
_SINCE_ATTR = "_boot_resume_since"

#: The name ``POST /v1/responses`` gives the session of one request
#: (``crew_api_responses``); a test holds the two spellings together.
ONE_REQUEST_API_PREFIX = "resp-"


def _one_request_api_turn(name: str, slot: object) -> bool:
    """Whether *slot* is the Crew API's session for one ``/v1/responses`` request.

    Its caller is gone once the gateway restarts, so resuming the turn would run
    tools nobody waits for. Both marks are needed: a person's own chat can carry
    the prefix, and other one-request sessions carry only the card mark.
    """
    return name.startswith(ONE_REQUEST_API_PREFIX) and (
        getattr(slot, "_dashboard_card_exempt", False) is True
    )


def intent_path() -> Path:
    return config_dir() / INTENT_NAME


def last_stop_path() -> Path:
    return config_dir() / LAST_STOP_NAME


def _write(path: Path, names: list[str]) -> None:
    if names:
        atomic_write(path, json.dumps(names), restrict_to_owner=True)
    else:
        path.unlink(missing_ok=True)


def write_intent(names: list[str]) -> None:
    """Write *names*, or remove an earlier record when no chat is running."""
    _write(intent_path(), names)


#: This process's build, read once (:func:`running_build`).
_running_build: str | None = None


def _read_build() -> str:
    """``__version__``, plus the commit on a source checkout, where a pull keeps the version."""
    import kiro_crew

    package_dir = os.path.dirname(kiro_crew.__file__ or "")
    if not kiro_crew._runs_from_source_checkout(package_dir):
        return kiro_crew.__version__
    from kiro_crew.platform.update_governance import _git

    head = _git(os.path.dirname(os.path.dirname(os.path.abspath(package_dir))), "rev-parse", "HEAD")
    return f"{kiro_crew.__version__}+{head}" if head else kiro_crew.__version__


def running_build() -> str:
    """The build this process runs, read the first time it is asked.

    The boot's resume step asks first, before any later pull can move the tree;
    a process that never ran it reads at its stop, where a pull that already
    landed only makes the next boot read as the same build, never another one.
    """
    global _running_build
    if _running_build is None:
        _running_build = _read_build()
    return _running_build


def write_last_stop(names: list[str], *, woken: frozenset[str] = frozenset()) -> None:
    """Write *names* with this build, or remove an earlier record when no chat is running.

    *woken*: the chats among them whose cut turn the next start gives again with its
    interrupted jobs (``interrupted_job_turns.saved_cut_wakes``). An update's resume
    leaves them out; ``kirocrew resume`` still names them.
    """
    if names:
        record: dict[str, object] = {"names": names, "build": running_build()}
        if left_to_wake := [name for name in names if name in woken]:
            record["woken"] = left_to_wake
        atomic_write(last_stop_path(), json.dumps(record), restrict_to_owner=True)
    else:
        last_stop_path().unlink(missing_ok=True)


def _resume_order(item: tuple[str, object]) -> tuple[int, float, str]:
    """The order a cut chat resumes in: running turns by when their run started, then the rest.

    The rest are resumes a resume-all run still held behind its bound; they keep
    their name order. The record is written in this order and the next start
    dispatches in it (``resume_after_restart``).
    """
    name, slot = item
    started = getattr(slot, "_run_started_at", None)
    if isinstance(started, (int, float)) and not isinstance(started, bool):
        return (0, float(started), name)
    return (1, 0.0, name)


def cut_slots(
    state: DashboardState | None,
) -> tuple[list[tuple[str, Any]], list[tuple[str, Any]]]:
    """``(resumed, lost)``: the chat slots a restart now would cut, by whether it resumes them.

    The one predicate :func:`record_running_slots` records by, so the overnight
    restart's count of work nothing resumes reads the same answer. A slot is cut
    when it carries the turn-in-flight marker, when a resume-all run still holds
    it behind its bound (``chat_resume_all.waiting_names``), or when its turn task
    runs before it set the marker (it still waits on memory preparation, say).
    *resumed* is the marked or held slots the next start can resume
    (``chat_resume_all.restart_can_resume``), in resume order, less the
    one-request ``/v1/responses`` turns, whose caller is gone after the restart;
    every other cut slot is *lost*. Reads on the loop; raises what the reads raise.
    """
    from kiro_crew.dashboard.chat_resume_all import restart_can_resume, waiting_names

    # A resume still held behind its run's bound has no turn marker yet,
    # and this restart cuts it as surely as a running one.
    waiting = waiting_names(state)
    resumed: list[tuple[str, Any]] = []
    lost: list[tuple[str, Any]] = []
    for name, slot in list(getattr(state, "_slots", {}).items()):
        if getattr(slot, "_turn_in_flight_generation", 0) > 0 or name in waiting:
            back = restart_can_resume(slot) and not _one_request_api_turn(name, slot)
            (resumed if back else lost).append((name, slot))
        elif _task_running(slot):
            lost.append((name, slot))
    return sorted(resumed, key=_resume_order), lost


def removed_install_slots(state: DashboardState | None, skip: set[str]) -> list[str]:
    """The idle chats an update cut earlier by removing the install this process runs from.

    No agent could start since, so the restart (or the stop) about to run is
    what lets their turns run again: they resume with the turns it cuts itself.
    The chats in *skip* (already recorded) are left out. Same predicate as the
    next start's resume (``chat_resume_all.restart_can_resume``). Only a card
    this process wrote counts: one from an earlier process already had its
    restart, so its chat is left to the person.
    """
    from kiro_crew.dashboard.chat_resume_all import restart_can_resume

    since = getattr(state, "start_time", None)
    if not isinstance(since, (int, float)):
        return []
    return [
        name
        for name, slot in list(getattr(state, "_slots", {}).items())
        if name not in skip
        and restart_can_resume(slot)
        and cut_by_removed_install(slot, since=since)
    ]


def cut_by_removed_install(slot: Any, *, since: float | None = None) -> bool:
    """Whether *slot*'s last turn ended on the "install removed" card, unanswered.

    With *since*, the card must also be stamped at or after that epoch time; a
    card whose stamp cannot be read does not count.

    The card a turn gets when an update removed the folder this gateway runs
    from (``acp.install_removed``, ``GATEWAY_NOTICE_INSTALL_REMOVED``): the
    transcript shows an interrupted turn and its newest error row carries that
    token. Reads the rows the sidebar reads, so nothing is loaded from disk.
    """
    from kiro_crew.dashboard import gateway_notice as gn
    from kiro_crew.dashboard.slot_projection import summary_rows
    from kiro_crew.dashboard.state import is_turn_interrupted
    from kiro_crew.dashboard.system_notices import is_gateway_subagent_card
    from kiro_crew.history_schema import transcript_sort_key

    try:
        rows = summary_rows(slot)
    except AttributeError:
        # A slot with no transcript (a duck-typed one) shows no such card.
        return False
    if not isinstance(rows, list) or not rows or not is_turn_interrupted(rows):
        return False
    for row in reversed(rows):
        if not isinstance(row, dict):
            continue
        if row.get("role") == "error":
            meta = row.get("meta")
            if not (
                isinstance(meta, dict)
                and meta.get(gn.GATEWAY_NOTICE_META_KEY) == gn.GATEWAY_NOTICE_INSTALL_REMOVED
            ):
                return False
            if since is None:
                return True
            bucket, at = transcript_sort_key(str(row.get("ts") or ""))
            return bucket == 0 and at >= since
        if is_gateway_subagent_card(row):
            continue
        if row.get("role") in ("user", "assistant"):
            return False
    return False


def _task_running(slot: Any) -> bool:
    task = getattr(slot, "task", None)
    return task is not None and not task.done()


async def record_running_slots(state: DashboardState | None, *, stop: bool = False) -> None:
    """Record the chats a restart or stop is about to cut. Call right before ``close_all()``.

    A slot counts when it carries the turn-in-flight marker, which is what the
    next boot's reconcile turns into the interruption row this record resumes,
    or when a resume-all run still holds it behind its bound
    (``chat_resume_all.waiting_names``): it is interrupted already.
    Names are read on the loop, the file is written off it with a 5 s bound,
    and a failure is logged: the restart goes on without the record. *stop*
    writes the last-stop record instead of the one the next boot resumes, and
    skips the approval-write wait: the stop runs its own after the closes.

    A restart or stop that comes before this start has acted on its own records
    (:func:`resume_after_restart`), or before the resume it began has taken the chats,
    keeps what the records owe (:func:`_write_over_owed`, :func:`_write_stop`).

    With no *state* this process has shown no chat: it cuts none, and has acted on no
    record, so the ones on disk are the next start's.
    """
    if state is not None:
        await _count_cut(state)
        await _record_cut_work(state, stop=stop)
    if stop:
        return
    # The other record a planned restart must not cut short: an approval answered
    # just now is still being written. Imported here: that module imports handlers.
    from kiro_crew.dashboard.crew_api_approvals import finish_writes_before_restart

    await finish_writes_before_restart(state)


async def _count_cut(state: DashboardState) -> None:
    """Put the turns this cuts on the list of a Bot whose remote credential ended, in bounded
    time. A failure is logged: the stop goes on."""
    from kiro_crew.dashboard import remote_woken

    try:
        cut = frozenset(name for names in cut_slots(state) for name, _slot in names)
        await asyncio.wait_for(remote_woken.count_cut(state, cut), 5.0)
    except Exception:
        logger.warning("The cut turns of a stopped Bot were not counted", exc_info=True)


async def _record_cut_work(state: DashboardState, *, stop: bool) -> None:
    """The chats' and the sub-agent runs' records of :func:`record_running_slots`."""
    try:
        slots = list(getattr(state, "_slots", {}).items())
        from kiro_crew.dashboard import interrupted_job_turns  # it imports this module

        names = [n for n, _s in cut_slots(state)[0]]
        # Read on the loop, before the close: the turns run until ``close_all()``.
        unsent = restart_unsent.cut_before_handoff(state, names)
        names += removed_install_slots(state, set(names))
        # Chats this boot took from the records and has not handed to a resume run
        # yet (held for the boot's MCP apply, or refused by a run already going).
        held = [n for n in getattr(state, "_boot_resume_held", ()) if n not in set(names)]
        owed = _records_owed(state)
        # A cut turn that names a chat's interrupted jobs is started again by the next
        # start, from the record the stop saved before this: the automatic resume's text
        # would name none of them. Only that resume leaves them out.
        woken = await interrupted_job_turns.saved_cut_wakes(state)
        write: Callable[[], None]
        if stop:
            since = getattr(state, _SINCE_ATTR, None)
            write = functools.partial(
                _write_stop,
                names,
                held=held,
                since=since if isinstance(since, float) else time.time(),
                owed=owed,
                woken=woken,
            )
        else:
            names += held
            resumed = [n for n in names if n not in woken]
            write = functools.partial(_write_over_owed if owed else write_intent, resumed)
        await asyncio.wait_for(asyncio.to_thread(write), 5.0)
        keep = restart_unsent.carried(state, frozenset(held))
        save = functools.partial(restart_unsent.save, unsent, keep=keep, owed=owed)
        await asyncio.wait_for(asyncio.to_thread(save), 5.0)
    except Exception:
        logger.warning("Resume record (%s) failed", "stop" if stop else "restart", exc_info=True)
    try:
        # The sub-agent runs it cuts, by the same kind and build, for the next
        # start's orphan reconciliation (``kiro_crew.subagent_restart_resume``).
        from kiro_crew import subagent_restart_resume
        from kiro_crew.dashboard.chat_utils import effective_session_key

        cut = set(names)
        cut_chats = frozenset(effective_session_key(s) for n, s in slots if n in cut)
        run_ids = subagent_restart_resume.running_ids(getattr(state, "subagents", None), cut_chats)
        write_runs = functools.partial(
            subagent_restart_resume.write_record, run_ids, stop=stop, build=running_build()
        )
        if owed_tabs.expected(state) and not state.startup_tabs_rebuilt.is_set():
            # The sweep that takes the record waits for the tabs its runs report to.
            write_runs = functools.partial(write_runs, owed=True)
        await asyncio.wait_for(asyncio.to_thread(write_runs), 5.0)
    except Exception:
        logger.warning("Sub-agent resume record failed", exc_info=True)


def _records_owed(state: DashboardState | None) -> bool:
    """Whether *state*'s start has records it has not acted on yet."""
    return owed_tabs.expected(state) and getattr(state, _TAKEN_ATTR, False) is not True


def cut_known(state: DashboardState) -> bool:
    """Whether :func:`still_to_resume` can name the chats whose turn the last stop cut."""
    return getattr(state, "_boot_resume_settled", False) is True or not _records_owed(state)


def still_to_resume(state: DashboardState) -> frozenset[str]:
    """The chats whose cut turn a resume holds and has not started."""
    from kiro_crew.dashboard.chat_resume_all import waiting_names

    return waiting_names(state) | {*(getattr(state, "_boot_resume_held", None) or ())}


def let_go(state: DashboardState, names: Collection[str]) -> None:
    """Take *names* from every resume that has not started their turn: none starts it later."""
    from kiro_crew.dashboard import chat_resume_all

    state._boot_resume_held = [n for n in getattr(state, "_boot_resume_held", ()) if n not in names]
    (getattr(state, chat_resume_all._WAITING_ATTR, None) or set()).difference_update(names)
    chat_resume_all.push_held_rows(state)


def resume_comes_first(state: DashboardState, name: str) -> bool:
    """Whether this start may still resume a turn a restart cut in chat *name*.

    True until it has read its records, then for the chats they name until a resume run
    has started or refused their turn. A new message that ran first would leave the cut
    turn behind it, where the resume does not look.
    """
    from kiro_crew.dashboard.chat_resume_all import waiting_names

    if name in waiting_names(state):
        return True
    held = name in (getattr(state, "_boot_resume_held", None) or ())
    if getattr(state, "_boot_resume_settled", False) is True:
        from kiro_crew.dashboard import remote_woken

        return held and remote_woken.unsettled(state, name)
    return _records_owed(state) or held


def _intent_owed() -> tuple[float, list[str]] | None:
    """The planned restart's record while a start still resumes it. BLOCKING.

    ``None`` too for one that cannot be read, as for :func:`_stop_owed`: what is written now
    must not be lost to it.
    """
    try:
        found = _read(intent_path())
    except OSError:
        logger.warning("Could not read the planned restart's record", exc_info=True)
        return None
    if found is None or not record_resumes(found[0]):
        return None
    return found[0], _names(found[1])


def _stop_owed() -> tuple[float, list[str], frozenset[str]] | None:
    """The last stop's record while this start resumes its chats: when it was, its chats, and
    the ones among them whose cut turn the wake gives again (:func:`_woken_of`). BLOCKING."""
    try:
        stopped = _stop_record()
    except OSError:
        logger.warning("Could not read the last stop's record", exc_info=True)
        return None
    if stopped is None or not _stop_resumes(*stopped, build=running_build()):
        return None
    return stopped[0], _names_of(stopped[1]), _woken_of(stopped[1])


def _write_over_owed(names: list[str]) -> None:
    """Write what a planned restart cuts, and keep what its record still owes. BLOCKING.

    What a stop's record owes stays there for the next start.
    """
    owed = _intent_owed()
    write_intent(list(dict.fromkeys([*(owed[1] if owed is not None else ()), *names])))


def _write_stop(
    names: list[str], *, held: list[str], since: float, owed: bool, woken: frozenset[str]
) -> None:
    """Write what a stop cuts, and carry over what this start still had to resume. BLOCKING.

    *held* are the chats it took from its records *since* that time and no resume run has
    yet; with *owed* it has not taken them, and the last stop's record still says which an
    update cut. They are in the new last-stop record too, for ``kirocrew resume``. A chat
    whose cut turn the next start's wake gives again (*woken*, and the ones the last stop's
    record names) is not carried over: that wake is still owed
    (``interrupted_job_turns.record_stop``).
    """
    if owed and (stopped := _stop_owed()) is not None:
        since, left, left_to_wake = stopped
        held = [name for name in left if name not in set(names)]
        woken |= left_to_wake.intersection(held)
    if resumed := [name for name in held if name not in woken]:
        _carry_over(resumed, since)
    write_last_stop(names + held, woken=woken)


def _carry_over(names: list[str], since: float) -> None:
    """Put *names*, cut at *since*, into the planned restart's record. BLOCKING.

    That record resumes on any build, which is what this start had decided about them. Its
    age counts from the earliest cut in it, so a chat is never resumed later than its own
    record allowed.
    """
    path = intent_path()
    owed = _intent_owed()
    if owed is not None:
        names = [*owed[1], *names]
        since = min(since, owed[0])
    atomic_write(path, json.dumps(list(dict.fromkeys(names))), restrict_to_owner=True)
    os.utime(path, (since, since))


def _stop_resumes(mtime: float, record: dict[str, object], *, build: str) -> bool:
    """Whether a start on *build* resumes the chats the stop *record* names."""
    if record.get("boot_seen") is True or not _names_of(record):
        return False
    stop_build = record.get("build")
    return record_resumes(
        mtime, stop_build=stop_build if isinstance(stop_build, str) else "", build=build
    )


def _read(path: Path) -> tuple[float, bytes] | None:
    """``(mtime, raw)`` of a record, ``None`` when there is none."""
    try:
        with open(path, "rb") as fh:
            mtime = os.fstat(fh.fileno()).st_mtime
            return mtime, bounded_read(fh, _INTENT_MAX_BYTES + 1)
    except FileNotFoundError:
        return None


def _load(raw: bytes) -> object:
    try:
        return json.loads(raw) if len(raw) <= _INTENT_MAX_BYTES else None
    except (ValueError, RecursionError):
        return None


def _names_of(record: object) -> list[str]:
    """The names of a bare list (the intent, an older stop record) or a stop record."""
    names = record.get("names") if isinstance(record, dict) else record
    if not isinstance(names, list):
        return []
    return [name for name in names if isinstance(name, str)]


def _woken_of(record: dict[str, object]) -> frozenset[str]:
    """The chats of a stop *record* the next start's wake gives their cut turn again
    (:func:`write_last_stop`)."""
    return frozenset(_names_of({"names": record.get("woken")}))


def _names(raw: bytes) -> list[str]:
    return _names_of(_load(raw))


def _rewrite_last_stop(record: dict[str, object], mtime: float) -> None:
    """Rewrite the stop record keeping its mtime: the age bound counts from the stop."""
    path = last_stop_path()
    atomic_write(path, json.dumps(record), restrict_to_owner=True)
    os.utime(path, (mtime, mtime))


def _stop_record() -> tuple[float, dict[str, object]] | None:
    """``(mtime, record)`` with a bare list read as a record with no build."""
    found = _read(last_stop_path())
    if found is None:
        return None
    mtime, raw = found
    data = _load(raw)
    record = dict(data) if isinstance(data, dict) else {}
    record["names"] = _names_of(data)
    return mtime, record


def record_resumes(
    mtime: float, *, stop_build: str | None = None, build: str = "", now: float | None = None
) -> bool:
    """Whether a record written at *mtime* is this start's to resume.

    A planned restart's record (*stop_build* None) resumes while it is fresh; a
    stop's only when this start runs another *build* than *stop_build*. The one
    rule the chats' records and the sub-agent record are read by.
    """
    current = time.time() if now is None else now
    if current - mtime > _INTENT_MAX_AGE_SECS:
        return False
    return stop_build is None or stop_build != build


def recorded_slot_names() -> frozenset[str]:
    """The chats this start's records would resume, read without consuming them. BLOCKING.

    The open-tab restore builds these past its budget: a recorded chat it left in
    History would be dropped by the resume, which acts only on built tabs. Same
    freshness rules as the takes; an unreadable record names nothing and does not
    hide the other one's chats.
    """
    names: list[str] = []
    try:
        found = _read(intent_path())
        if found is not None and record_resumes(found[0]):
            names += _names(found[1])
    except OSError:
        logger.warning("Could not read the restart's record for the restore", exc_info=True)
    try:
        stop = _stop_record()
        if stop is not None and _stop_resumes(*stop, build=running_build()):
            names += _names_of(stop[1])
    except OSError:
        logger.warning("Could not read the last stop's record for the restore", exc_info=True)
    return frozenset(names)


def take_stop_cut_by_update() -> frozenset[str]:
    """:func:`take_stop_cut_by_update_ordered` as a set."""
    return frozenset(take_stop_cut_by_update_ordered())


def take_stop_cut_by_update_ordered() -> list[str]:
    """The chats the last stop cut when this boot runs another build, once per stop, in the
    order the stop recorded them (running turns by when their run started).

    The first boot that reads the record marks it ``boot_seen`` before acting,
    whatever it decides, so no later boot (a crash mid-resume, a later update)
    re-runs those chats. A mark that cannot be written resumes nothing. A bare
    list was written before this record carried a build, so it reads as another
    build.
    """
    try:
        build = running_build()
        found = _stop_record()
    except OSError:
        logger.warning("Could not read the last stop's record", exc_info=True)
        return []
    if found is None:
        return []
    mtime, record = found
    woken = _woken_of(record)
    names = [name for name in _names_of(record) if name not in woken]
    if record.get("boot_seen") is True or not names:
        return []
    resume = _stop_resumes(mtime, record, build=build)
    record["boot_seen"] = True
    try:
        _rewrite_last_stop(record, mtime)
    except OSError:
        logger.warning("Could not mark the last stop's record; resuming none of it", exc_info=True)
        return []
    return list(dict.fromkeys(names)) if resume else []


def take_intent_ordered() -> list[str]:
    """Read and delete the record, in the order it was written. The delete comes first, so a boot tries once.

    A record too old to resume is still deleted; when it names chats, a warning gives how many,
    its age and the limit. A record that cannot be read or deleted (Windows refuses the delete
    while another program holds the file open) resumes nothing.
    """
    path = intent_path()
    try:
        record = _read(path)
        if record is None:
            return []
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning(
            "Could not take the restart's record %s; resuming none of it", path, exc_info=True
        )
        return []
    mtime, raw = record
    names = list(dict.fromkeys(_names(raw)))
    now = time.time()
    if not record_resumes(mtime, now=now):
        if names:
            logger.warning(
                "Resume after restart: %d chat(s) not resumed: the restart's record is "
                "%d min old, over the %d min limit",
                len(names),
                (now - mtime) // 60,
                _INTENT_MAX_AGE_SECS // 60,
            )
        return []
    return names


def take_intent() -> frozenset[str]:
    """:func:`take_intent_ordered` as a set."""
    return frozenset(take_intent_ordered())


def last_stop_record() -> tuple[float, list[str]] | None:
    """``(mtime, names)`` of the last stop's record, ``None`` when there is none."""
    found = _stop_record()
    return None if found is None else (found[0], _names_of(found[1]))


def last_stop_was_another_build() -> bool:
    """Whether another build than this process's wrote the last stop's record.

    ``kirocrew restart`` asks it after an update: the gateway it started then resumes the
    stop's chats by itself (:func:`take_stop_cut_by_update`). Read by the build alone,
    because that start may have marked the record already.
    """
    found = _stop_record()
    return found is not None and found[1].get("build") != running_build()


def read_last_stop() -> list[str]:
    """The chats the last stop cut."""
    record = last_stop_record()
    return [] if record is None else record[1]


def _cut_since() -> float:
    """When the chats this start's records would resume were cut, the earliest. BLOCKING."""
    owed = (_intent_owed(), _stop_owed())
    return min([time.time(), *(record[0] for record in owed if record is not None)])


def log_last_stop(resumed: Collection[str] = ()) -> None:
    """Log how many chats the last stop's record names and how to resume them, without the
    ones this start resumes anyway (*resumed*).

    Never resumes and never raises: it runs after the planned restart's record is
    deleted, so a failure must not spend that record's one attempt. A warning, so
    the default ``agent.log_level`` keeps it. The line carries the stop's time:
    ``kirocrew resume`` leaves the record and only the next graceful stop
    replaces its names, so a boot after a crash or an in-app restart finds an older stop's.
    """
    try:
        record = last_stop_record()
        left = [] if record is None else [name for name in record[1] if name not in resumed]
        if record is None or not left:
            return
        logger.warning(
            "%d chat(s) were cut by the last stop (%s). To resume them, run: kirocrew resume",
            len(left),
            time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(record[0])),
        )
    except Exception:
        logger.warning("Could not log the last stop's record", exc_info=True)


async def resume_after_restart(state: DashboardState) -> None:
    """Resume the recorded chats. Logs every failure and never raises.

    The planned restart's chats and, when an update ran since the last stop,
    that stop's chats, in one run. When it resumes none of the stop's chats, it
    logs them instead (:func:`log_last_stop`).
    """
    try:
        # A Bot whose remote credential may have ended meanwhile is held back below.
        from kiro_crew.dashboard import remote_woken

        await remote_woken.first_look(state)
        # Held from the moment a record is gone: a restart or stop records these chats as
        # cut (``record_running_slots``) for as long as they have not resumed.
        setattr(state, _SINCE_ATTR, await asyncio.to_thread(_cut_since))
        await _restore_owner_action_notes(state)
        from kiro_crew.dashboard import approval_news  # the boot path loads this module

        await approval_news.take_after_start(state)
        ordered = await asyncio.to_thread(take_intent_ordered)
        state._boot_resume_held = list(ordered)
        cut_by_update = await asyncio.to_thread(take_stop_cut_by_update_ordered)
        unsent = await asyncio.to_thread(restart_unsent.take)
        from kiro_crew.dashboard import crash_marks  # taken: no later start acts on them

        crash_marks.restore_step_ended("chats")
        # Each record in the order it was written (running turns by when their run
        # started): the planned restart's chats, then the stop's (the desktop app's
        # overnight install stops the gateway, which writes that one).
        ordered += [name for name in cut_by_update if name not in set(ordered)]
        # Never recorded (:func:`cut_slots`), but sandboxed code can write the record: a
        # remote credential's turn starts by a request alone, which checks the credential.
        ordered = [name for name in ordered if not remote_turn.is_turn(name)]
        state._boot_resume_held = list(ordered)
        # The messages the cut turns had not handed over, sent again by their resume.
        restart_unsent.hold(state, unsent, frozenset(ordered))
        setattr(state, _TAKEN_ATTR, True)
        if not cut_by_update:
            await asyncio.to_thread(log_last_stop, frozenset(ordered))
        names = frozenset(ordered)
        # Before they resume: each chat that asked for a restart card gets a turn with its
        # note, a chat resumed here once its resumed turn is over.
        from kiro_crew.dashboard.pending_restart import continue_after_restart

        await continue_after_restart(state, names)
        if not names:
            return
        from kiro_crew import shutdown_event
        from kiro_crew.mcp_gateway.live_manager import wait_for_boot_apply

        # A chat that starts before the boot's MCP apply lands runs its own copy of
        # every routed server until it is reset, so the resume waits for it (bounded,
        # then they start anyway). A restart or stop that began during the wait leaves
        # them to the next start.
        await wait_for_boot_apply("the resume after restart")
        if shutdown_event.is_set():
            return
        if doubt := [name for name in ordered if remote_woken.unsettled(state, name)]:
            task = asyncio.create_task(_resume_settled(state, doubt), name="resume-settled-bots")
            state._background_tasks.add(task)
            task.add_done_callback(state._background_tasks.discard)
        await _start_resume(state, [name for name in ordered if name not in doubt])
    except Exception:
        logger.warning("Resume after restart failed", exc_info=True)
    finally:
        # The chats still held stay recorded as cut, but no run will start them now,
        # so their rows stop saying they wait (``slots_frame._resume_waiting``).
        # Nor does a message for any chat wait on this (:func:`resume_comes_first`).
        state._boot_resume_settled = True
        if getattr(state, "_boot_resume_held", None):
            from kiro_crew.dashboard.chat_resume_all import push_held_rows as _push

            _push(state)


async def _start_resume(state: DashboardState, ordered: list[str]) -> None:
    """Start the run that resumes the chats *ordered*, after one that runs now."""
    from kiro_crew import shutdown_event
    from kiro_crew.dashboard.chat_resume_all import _RUN_ATTR as RESUME_ALL_RUN_ATTR
    from kiro_crew.dashboard.chat_resume_all import (
        RESTART_RESUME_MODES,
        push_held_rows,
        start_resume_all,
    )

    # crew_mode off: a Crew Mode worker the restart cut resumes too. The button
    # leaves a listed conductor's worker to its conductor, but nothing wakes a
    # cut worker after a restart, so the gateway's own resume owns it.
    # modes: a Bot thread too, which the button (chat page rows only) never counts.
    # user_origin: the gateway resumes these, not a person. A cut turn may have
    # been a check-in, a cron or a loop wake, and the record is a data-home
    # file that sandboxed code can write.
    while True:
        ordered = [name for name in ordered if name in state._boot_resume_held]  # :func:`let_go`
        if not ordered:
            return
        status, body = start_resume_all(
            state,
            {"app": ""},
            crew_mode=False,
            only=frozenset(ordered),
            order=ordered,
            modes=RESTART_RESUME_MODES,
            user_origin=False,
        )
        running = getattr(state, RESUME_ALL_RUN_ATTR, None)
        if status != 409 or running is None:
            break
        # A Resume All the owner started during the wait holds the run: once it
        # ends, the recorded chats it did not take are submitted. Only those
        # still interrupted are collected, so none resumes twice.
        await asyncio.wait({running[0]})
        if shutdown_event.is_set():
            return
    if status < 300:
        # The run holds them from here (``chat_resume_all.waiting_names``).
        state._boot_resume_held = [n for n in state._boot_resume_held if n not in ordered]
        push_held_rows(state)
    logger.info(
        "Resume after restart: %d chat(s) recorded, %s started (status %d)",
        len(ordered),
        body.get("total", 0),
        status,
    )


async def _resume_settled(state: DashboardState, doubt: list[str]) -> None:
    """Resume each chat of *doubt* once its Bot's remote credential is known to work, or its Bot
    is paused for that one's end and so refuses the turn. Until then it stays held, and a stop
    records it as cut."""
    from kiro_crew import shutdown_event
    from kiro_crew.dashboard import remote_woken

    while doubt and not shutdown_event.is_set():
        ready = [name for name in doubt if not remote_woken.unsettled(state, name)]
        doubt = [name for name in doubt if name not in ready]
        try:
            await _start_resume(state, ready)
        except Exception:
            logger.warning("Resume after restart failed", exc_info=True)
        await asyncio.sleep(remote_woken.RETRY_SECS)


async def _restore_owner_action_notes(state: DashboardState) -> None:
    """Queue the lines an owner action kept for the chats its restart cut, before they resume.

    A yes that restarts the gateway (``owner_actions.notes.ENDS_TURN``) keeps the asking
    chat's line on disk, as the in-memory queue does not survive the restart.
    """
    from kiro_crew.owner_actions import notes

    try:
        told = await asyncio.to_thread(notes.take_kept)
        for rec in told:
            notes.queue_kept(state, rec)
    except Exception:  # noqa: BLE001 - a lost line never holds the resume back
        logger.warning("owner action notes not restored", exc_info=True)


def schedule_resume_after_restart(state: DashboardState) -> None:
    """Start :func:`resume_after_restart` off the boot path, held in the background set."""
    task = asyncio.create_task(resume_after_restart(state), name="resume-after-restart")
    background = getattr(state, "_background_tasks", None)
    if background is not None:
        background.add(task)
        task.add_done_callback(background.discard)
