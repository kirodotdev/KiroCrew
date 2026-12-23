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
turn may run refuses inside it, as in a loop wake. A crash writes no record:
with a dashboard its chats keep the Resume button and wait for the owner.
Without a valid record, this startup recovery path resumes no chats.

The gateway's graceful shutdown records the chats it cuts to a separate
last-stop record (``stop=True``), with the build that wrote it
(:func:`running_build`). An update reaches its new code through such a stop (the
desktop app's install, a service restart after ``kirocrew update``, the
boot-time apply), so the first boot after a stop decides once
(:func:`take_stop_cut_by_update`): when that boot runs another build than the
stop, it resumes the stop's chats the same way. So it does on the same build when
the stop left no user-stop mark (``kept_grants.boot_verdict``): a service
manager's stop or restart, a host reboot, a bare SIGTERM, which the user did not
choose. A stop the user chose (``kirocrew stop``, the desktop Quit, Ctrl+C,
``POST /api/shutdown`` with ``user_stop``) and a start on the same build resumes
nothing, so that stop still ends runaway turns; ``kirocrew resume``
(``kiro_crew.cli_resume``) still acts on the record either way, and a boot that
resumes none of the stop's chats logs how many it names and that ``kirocrew
resume`` resumes them (:func:`log_last_stop`). A turn whose own command stops or
restarts the gateway would loop that way, so a chat resumed after a stop with no
mark, that the next stop cuts again before its resumed turn ends, is held: that
stop records it as ``held``, and a boot on the same build after it logs it and
leaves it for ``kirocrew resume`` (:func:`_held_by_loop_guard`).

:func:`record_running_slots` also records the sub-agent runs it cuts, by the
same kind and build, for :mod:`kiro_crew.subagent_restart_resume`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.atomic_write import atomic_write
from kiro_crew.bounded_read import bounded_read
from kiro_crew.config.paths import config_dir

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

INTENT_NAME = "resume-after-restart.json"
LAST_STOP_NAME = "resume-after-stop.json"
_INTENT_MAX_BYTES = 256 * 1024
#: A record older than this is not this boot's: a planned restart that never
#: happened left it, and a later crash boot must not resume those chats.
_INTENT_MAX_AGE_SECS = 30 * 60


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


def stop_user_marked() -> bool:
    """Whether the stop now running left a user-stop mark (``kept_grants.user_stop_marked``).

    Written into the stop's records, so a later boot holds them back even when the
    boot that consumed the mark (``kept_grants.boot_verdict``) died before it
    decided on them.
    """
    from kiro_crew import kept_grants

    return kept_grants.user_stop_marked()


def write_last_stop(names: list[str], held: list[str] | None = None) -> None:
    """Write *names* with this build, or remove an earlier record when no chat is running.

    A stop that left a user-stop mark says so in the record (``user_stop``).
    *held* are the names the loop guard keeps for ``kirocrew resume`` only
    (:func:`_held_by_loop_guard`); they stay in *names*.
    """
    if names:
        record: dict[str, object] = {"names": names, "build": running_build()}
        if stop_user_marked():
            record["user_stop"] = True
        if held:
            record["held"] = held
        atomic_write(last_stop_path(), json.dumps(record), restrict_to_owner=True)
    else:
        last_stop_path().unlink(missing_ok=True)


#: The chats this process resumed from a stop that left no user-stop mark: for each
#: name, its slot, the task of its resumed turn, the slot's turn count
#: (``_turns_started``) read before the resume run dispatched anything, and the
#: generation that started the resumed turn (:func:`_turn_of`).
_resumed_after_stop: dict[str, tuple[weakref.ref[Any], weakref.ref[Any], int, int | None]] = {}
#: The chats this boot's take of the stop's record held back (the loop guard), so
#: the boot logs them once, with the reason, not also as "cut by the last stop".
_held_this_boot: list[str] = []


def _turn_of(slot: object) -> int | None:
    """The generation that started the turn *slot* runs, ``None`` when it numbers none.

    A retry the turn queued for itself (its agent process died, a transient error)
    runs as a new task under a new generation and is still that turn: the slot's
    ``_turn_lineage_generation`` names the first one.
    """
    lineage = getattr(slot, "_turn_lineage_generation", None)
    if not callable(lineage):
        return None
    try:
        return int(lineage())
    except (TypeError, ValueError):
        return None


def _guard_resumed(state: object, names: list[str]) -> Callable[[str], None] | None:
    """The loop guard's note for *names*, about to be resumed from an unmarked stop.

    Each slot's turn count is read on the loop before the resume run dispatches
    anything. A chat is remembered only when the run calls the returned function
    with its name (``start_resume_all``'s *on_resumed*) and the slot then holds a
    live turn task, the one its dispatch started (each queued turn runs as its own
    task). A chat the run skips or refuses (not interrupted, a queued message, an
    approval card still open, running sub-agents, two failed starts, a run already
    in flight), or whose dispatch started no turn, is not. ``None`` when there is
    nothing to remember.
    """
    slots = getattr(state, "_slots", None)
    if not isinstance(slots, dict):
        return None
    pending: dict[str, tuple[weakref.ref[Any], int]] = {}
    for name in names:
        slot = slots.get(name)
        turns = getattr(slot, "_turns_started", 0)
        if slot is None or not isinstance(turns, int):
            continue
        try:
            pending[name] = (weakref.ref(slot), turns)
        except TypeError:
            continue  # a duck-typed slot that takes no weak reference is not guarded
    if not pending:
        return None

    def _resumed(name: str) -> None:
        entry = pending.pop(name, None)
        slot = entry[0]() if entry is not None else None
        task = getattr(slot, "task", None)
        if entry is None or task is None or task.done():
            return
        try:
            _resumed_after_stop[name] = (entry[0], weakref.ref(task), entry[1], _turn_of(slot))
        except TypeError:
            return  # a task that takes no weak reference is not guarded

    return _resumed


def _held_by_loop_guard(state: object, names: list[str]) -> list[str]:
    """The chats in *names* this process resumed from an unmarked stop, still in that turn.

    A turn whose own command stops or restarts the gateway would otherwise be cut,
    resumed and stop it again. A chat counts while its slot still runs its resumed
    turn and that turn was counted (``_turns_started`` rose past the count read
    before the run, as ``limit_continue`` reads it). The slot runs that turn while
    it holds the turn's task, or a retry the turn queued for itself (a new task,
    the same turn: :func:`_turn_of`). A resumed turn that ended before it was
    counted (a failed session start, a Stop during its cold start) is not held, and
    neither is a chat a person sent a turn to since: that turn is a new one.
    """
    slots = getattr(state, "_slots", None)
    if not isinstance(slots, dict):
        return []
    held = []
    for name in names:
        entry = _resumed_after_stop.get(name)
        slot = slots.get(name)
        if entry is None or slot is None or entry[0]() is not slot:
            continue
        task = getattr(slot, "task", None)
        if task is None:
            continue
        retried = entry[3] is not None and _turn_of(slot) == entry[3]
        if entry[1]() is not task and not retried:
            continue
        if getattr(slot, "_turns_started", 0) > entry[2]:
            held.append(name)
    return held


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
    skips the approval-write wait: the stop runs its own after the closes. A stop
    also writes which of its chats the loop guard holds (:func:`_held_by_loop_guard`).
    """
    try:
        slots = list(getattr(state, "_slots", {}).items())
        names = [n for n, _s in cut_slots(state)[0]]
        names += removed_install_slots(state, set(names))
        # Chats this boot took from the records and has not handed to a resume run
        # yet (held for the boot's MCP apply, or refused by a run already going).
        names += [n for n in getattr(state, "_boot_resume_held", ()) if n not in set(names)]
        if stop:
            held = _held_by_loop_guard(state, names)
            await asyncio.wait_for(asyncio.to_thread(write_last_stop, names, held), 5.0)
        else:
            await asyncio.wait_for(asyncio.to_thread(write_intent, names), 5.0)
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

        def _write_runs() -> None:
            subagent_restart_resume.write_record(
                run_ids,
                stop=stop,
                build=running_build(),
                user_stop=stop and bool(run_ids) and stop_user_marked(),
            )

        await asyncio.wait_for(asyncio.to_thread(_write_runs), 5.0)
    except Exception:
        logger.warning("Sub-agent resume record failed", exc_info=True)
    if stop:
        return
    # The other record a planned restart must not cut short: an approval answered
    # just now is still being written. Imported here: that module imports handlers.
    from kiro_crew.dashboard.crew_api_approvals import finish_writes_before_restart

    await finish_writes_before_restart(state)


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


def record_user_stop() -> None:
    """Write into the last stop's records that the user chose it. Raises ``OSError``.

    ``kept_grants.boot_verdict`` calls it before it deletes the user-stop mark. A
    mark can land after the records (a Ctrl+C that forces a stop already under
    way), and the boot that consumes it can die before it reads them: the records
    then carry the mark's answer, so the boot after that one resumes nothing
    either. The chats' record keeps its mtime, as its age counts from the stop.
    """
    from kiro_crew import subagent_restart_resume

    try:
        found = _stop_record()
        if found is not None and found[1]["names"] and found[1].get("user_stop") is not True:
            mtime, record = found
            record["user_stop"] = True
            _rewrite_last_stop(record, mtime)
    finally:
        subagent_restart_resume.record_user_stop()


def _user_stopped() -> bool:
    """Whether this boot follows a stop the user chose (``kept_grants.boot_verdict``)."""
    from kiro_crew import kept_grants

    return kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP


def record_resumes(
    mtime: float,
    *,
    stop_build: str | None = None,
    build: str = "",
    now: float | None = None,
    user_stop: bool | None = None,
) -> bool:
    """Whether a record written at *mtime* is this start's to resume.

    A planned restart's record (*stop_build* None) resumes while it is fresh. So
    does a stop's when this start runs another *build* than *stop_build*, or when
    the stop left no user-stop mark (*user_stop*, read from this boot's
    ``kept_grants.boot_verdict`` when None): a service manager's stop, a host
    reboot. A stop the user chose (``kirocrew stop``, the desktop Quit, Ctrl+C)
    and a start on the same build resume nothing, so that stop still ends runaway
    turns. The one rule the chats' records and the sub-agent record are read by.
    """
    current = time.time() if now is None else now
    if current - mtime > _INTENT_MAX_AGE_SECS:
        return False
    if stop_build is None or stop_build != build:
        return True
    return not (_user_stopped() if user_stop is None else user_stop)


def _stop_resumes(mtime: float, record: dict[str, object], build: str) -> bool:
    """:func:`record_resumes` for the last stop's *record*, by its mark or this boot's."""
    stop_build = record.get("build")
    return record_resumes(
        mtime,
        stop_build=stop_build if isinstance(stop_build, str) else "",
        build=build,
        user_stop=True if record.get("user_stop") is True else None,
    )


def _stop_names_to_resume(
    mtime: float, record: dict[str, object], build: str
) -> tuple[list[str], list[str]]:
    """``(resumed, held)``: the last stop's chats this boot resumes, and those it holds.

    On the same build the stop's chats resume only after a stop that left no
    user-stop mark, and then not the ones that stop cut again in the turn this
    rule had resumed them into (``held``, :func:`_held_by_loop_guard`): those are
    left for ``kirocrew resume``. A boot on another build resumes them all, as an
    update always has.
    """
    names = list(dict.fromkeys(_names_of(record)))
    if not _stop_resumes(mtime, record, build):
        return [], []
    if record.get("build") != build:
        return names, []
    held_names = record.get("held")
    held_set = (
        {name for name in held_names if isinstance(name, str)}
        if isinstance(held_names, list)
        else set()
    )
    held = [name for name in names if name in held_set]
    return [name for name in names if name not in held_set], held


def recorded_slot_names() -> frozenset[str]:
    """The chats this start's records name for the restore, read without consuming them. BLOCKING.

    The open-tab restore builds these past its budget: a recorded chat it left in
    History would be dropped by the resume, which acts only on built tabs. So are
    the chats the loop guard holds (:func:`_stop_names_to_resume`): the boot does
    not resume them, and ``kirocrew resume``, which its warning names for them,
    acts only on built tabs too. Same freshness rules as the takes; an unreadable
    record names nothing.
    """
    names: list[str] = []
    try:
        found = _read(intent_path())
        if found is not None and record_resumes(found[0]):
            names += _names(found[1])
        stop = _stop_record()
        if stop is not None and stop[1].get("boot_seen") is not True:
            resumed, held = _stop_names_to_resume(stop[0], stop[1], running_build())
            names += resumed + held
    except OSError:
        logger.warning("Could not read the restart records for the restore", exc_info=True)
    return frozenset(names)


def take_stop_cut_by_update() -> frozenset[str]:
    """:func:`take_stop_cut_by_update_ordered` as a set."""
    return frozenset(take_stop_cut_by_update_ordered())


def take_stop_cut_by_update_ordered() -> list[str]:
    """The chats the last stop cut when this boot resumes them, once per stop, in the
    order the stop recorded them (running turns by when their run started).

    This boot resumes them when it runs another build, or when the stop left no
    user-stop mark (:func:`record_resumes`). The first boot that reads the record
    marks it ``boot_seen`` before acting, whatever it decides, so no later boot (a
    crash mid-resume, a later update) re-runs those chats. A mark that cannot be
    written resumes nothing. A bare list was written before this record carried a
    build, so it reads as another build. The chats the loop guard holds are left
    out and logged with the ``kirocrew resume`` hint (:func:`_stop_names_to_resume`).
    """
    global _held_this_boot
    _held_this_boot = []
    try:
        build = running_build()
        found = _stop_record()
    except OSError:
        logger.warning("Could not read the last stop's record", exc_info=True)
        return []
    if found is None:
        return []
    mtime, record = found
    if record.get("boot_seen") is True or not _names_of(record):
        return []
    resumed, held = _stop_names_to_resume(mtime, record, build)
    record["boot_seen"] = True
    try:
        _rewrite_last_stop(record, mtime)
    except OSError:
        logger.warning("Could not mark the last stop's record; resuming none of it", exc_info=True)
        return []
    if held:
        _held_this_boot = held
        logger.warning(
            "%d chat(s) were cut by the last stop (%s) before the turn a boot resumed "
            "them into had ended, so they were not resumed again. To resume them, "
            "run: kirocrew resume",
            len(held),
            time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime)),
        )
    return resumed


def take_intent_ordered() -> list[str]:
    """Read and delete the record, in the order it was written. The delete comes first, so a boot tries once.

    A record too old to resume is still deleted; when it names chats, a warning gives how many,
    its age and the limit.
    """
    path = intent_path()
    record = _read(path)
    if record is None:
        return []
    path.unlink(missing_ok=True)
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


def read_last_stop() -> list[str]:
    """The chats the last stop cut."""
    record = last_stop_record()
    return [] if record is None else record[1]


def log_last_stop() -> None:
    """Log how many chats the last stop's record names and how to resume them.

    Never resumes and never raises: it runs after the planned restart's record is
    deleted, so a failure must not spend that record's one attempt. A warning, so
    the default ``agent.log_level`` keeps it. The line carries the stop's time:
    ``kirocrew resume`` leaves the record and only the next graceful stop
    replaces its names, so a boot after a crash or an in-app restart finds an older stop's.
    """
    try:
        record = last_stop_record()
        if record is None or not record[1]:
            return
        logger.warning(
            "%d chat(s) were cut by the last stop (%s). To resume them, run: kirocrew resume",
            len(record[1]),
            time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(record[0])),
        )
    except Exception:
        logger.warning("Could not log the last stop's record", exc_info=True)


async def resume_after_restart(state: DashboardState) -> None:
    """Resume the recorded chats. Logs every failure and never raises.

    The planned restart's chats and, when an update ran since the last stop or
    that stop left no user-stop mark, that stop's chats, in one run. When it
    resumes none of the stop's chats, it logs them instead (:func:`log_last_stop`).
    The stop's chats whose resumed turn the run starts after a stop that left no
    mark are remembered for the loop guard (:func:`_guard_resumed`).
    """
    try:
        ordered = await asyncio.to_thread(take_intent_ordered)
        cut_by_update = await asyncio.to_thread(take_stop_cut_by_update_ordered)
        if not cut_by_update and not _held_this_boot:
            await asyncio.to_thread(log_last_stop)
        guarded: list[str] = []
        if cut_by_update and not await asyncio.to_thread(_user_stopped):
            planned = set(ordered)
            guarded = [name for name in cut_by_update if name not in planned]

        def guard() -> Callable[[str], None] | None:
            # The turn counts are read as each run starts, after the boot-apply wait
            # below, so a turn counted during the wait is not taken for the resumed one.
            return _guard_resumed(state, guarded) if guarded else None

        # Each record in the order it was written (running turns by when their run
        # started): the planned restart's chats, then the stop's (a service
        # manager's stop or restart and a host reboot stop the gateway, which
        # writes that one).
        ordered += [name for name in cut_by_update if name not in set(ordered)]
        names = frozenset(ordered)
        if not names:
            return
        from kiro_crew import shutdown_event
        from kiro_crew.dashboard.chat_resume_all import _RUN_ATTR as RESUME_ALL_RUN_ATTR
        from kiro_crew.dashboard.chat_resume_all import RESTART_RESUME_MODES, start_resume_all
        from kiro_crew.mcp_gateway.live_manager import wait_for_boot_apply

        # A chat that starts before the boot's MCP apply lands runs its own copy of
        # every routed server until it is reset, so the resume waits for it (bounded,
        # then they start anyway). The records are taken already: while it waits, a
        # restart or stop records these chats as cut (``record_running_slots``), and
        # one that began during the wait leaves them to the next start.
        state._boot_resume_held = list(ordered)
        await wait_for_boot_apply("the resume after restart")
        if shutdown_event.is_set():
            return

        # crew_mode off: a Crew Mode worker the restart cut resumes too. The button
        # leaves a listed conductor's worker to its conductor, but nothing wakes a
        # cut worker after a restart, so the gateway's own resume owns it.
        # modes: a Bot thread too, which the button (chat page rows only) never counts.
        # user_origin: the gateway resumes these, not a person. A cut turn may have
        # been a check-in, a cron or a loop wake, and the record is a data-home
        # file that sandboxed code can write.
        while True:
            status, body = start_resume_all(
                state,
                {"app": ""},
                crew_mode=False,
                only=names,
                order=ordered,
                modes=RESTART_RESUME_MODES,
                user_origin=False,
                on_resumed=guard(),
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
            state._boot_resume_held = []
        logger.info(
            "Resume after restart: %d chat(s) recorded, %s started (status %d)",
            len(names),
            body.get("total", 0),
            status,
        )
    except Exception:
        logger.warning("Resume after restart failed", exc_info=True)


def schedule_resume_after_restart(state: DashboardState) -> None:
    """Start :func:`resume_after_restart` off the boot path, held in the background set."""
    task = asyncio.create_task(resume_after_restart(state), name="resume-after-restart")
    background = getattr(state, "_background_tasks", None)
    if background is not None:
        background.add(task)
        task.add_done_callback(background.discard)
