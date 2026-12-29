"""In-flight markers for cron runs -- the record a hard exit leaves behind.

A cron run writes its ``last_run_ts``, its history row and its status in the
``finally`` of the run task. A gateway that the loop-stall watchdog hard-exits
(``os._exit`` from faulthandler's thread) runs no ``finally``: the store shows
the job as never having fired, so on the next boot it is due again, fires
again, and stalls again. Nothing on disk said WHICH job was running when the
process died, so ``kirocrew doctor`` could show the stack but not the job, and
nothing could break the loop.

This module is that record. ``write_marker`` drops one small JSON file per
running job under ``<cron dir>/cron-running/`` when the run starts executing,
named by the job id AND a per-run token, and ``clear_marker`` removes that
run's file when the run ends by any path that runs ``finally``. A run that
waits out jitter first writes the same file with ``phase: "jitter"`` before the
wait, so a hard exit in the wait still leaves the claimed run on disk. A run
``stop()`` cut rewrites its file with a :class:`CutRunNotice` before a result
merge that may delete its one-shot, so a next start can still file and tell the
run when the process ended before the row was written. The token is
what keeps a run's teardown from touching a newer run's evidence: a cancelled
run's finalizer can arrive after a replacement run of the same job has been
accepted and has written its own marker, and a clear by job id alone would
take the replacement's marker with it. A marker that is still there for a PID
that is not alive is therefore exactly "this job was in flight when that
gateway died", with no inference from timestamps or schedules. The stall
attribution (:mod:`kiro_crew.stall_attribution`) joins it to the crash dump by
PID and keeps one marker per job -- the newest start, the run actually in
flight when a stale finalizer's file is still beside it; the cron service's
boot-time breaker pauses the job it names; ``doctor`` prints it.

Every function here but :func:`running_note` is synchronous filesystem I/O and
is called off the event loop (``asyncio.to_thread`` from the run task and a
channel's ``cron list``, a worker from ``start()``, the ``cron_list`` tool's
gateway worker, the CLI). Writes are best-effort: a marker failure must never
fail a run.

**These files are evidence the breaker acts on, so this module owns every byte
that reaches them and refuses anything it did not write.** The directory is on
``security._SENSITIVE_HOME_DIRS`` beside ``crons.json`` and ``cron-history``, so
an agent's file tools and shell cannot forge or edit a marker. Under that fence
the I/O here is still written for a hostile filesystem, because a leaf that was
planted BEFORE the fence existed must not be followed either: reads open
``O_NOFOLLOW`` and refuse anything that is not a single-linked regular file
(a symlink read lands wherever it points, and a ``read_text`` on a FIFO blocks
for ever -- on the worker the cron service awaits during ``start()``, which
would hang the scheduler instead of arming it), and writes go through
``atomic_write(restrict_to_owner=True)``, whose ``mkstemp`` temp name cannot be
pre-planted and whose linked-parent refusal stops a redirected write from
landing the payload on a keystone file.
"""

from __future__ import annotations

import json
import logging
import math
import os
import stat as _stat
import time
import uuid
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write
from kiro_crew.bounded_read import bounded_read
from kiro_crew.dashboard.crash_dump_store import current_process_identity, pid_identity_alive
from kiro_crew.platform_compat import is_link_or_junction

logger = logging.getLogger(__name__)

#: Directory (under the cron store's base directory) holding one file per
#: running job.
RUNNING_DIR_NAME = "cron-running"
#: The ``phase`` of a marker written before the run's jitter wait. The run has
#: executed nothing yet; the marker is rewritten as ``"running"`` once it does.
JITTER_PHASE = "jitter"
_MARKER_SUFFIX = ".json"
#: A marker is never read past this size: it is written by this module and
#: holds a handful of short fields, so anything larger is not a marker.
_MARKER_MAX_BYTES = 4096
#: A run token is a hex nonce (``uuid4().hex``, 32 chars); the bound keeps a
#: forged name from growing the marker directory's file names without limit.
_RUN_TOKEN_MAX_CHARS = 64

#: This process image's id, written on every marker. An in-app restart execs in
#: place, which keeps the pid and its start identity, so only this tells a marker
#: the previous image left from one this image wrote.
_IMAGE = uuid.uuid4().hex
#: Name of the file recording the newest dump the loop-stall breaker has already
#: reached a verdict on, so one crash pauses its job once: a dump stays on disk
#: for a week and a job the operator resumed must not be re-paused on the next
#: boot.
BREAKER_CLAIM_FILE = ".loop-stall-breaker"
#: The claim file holds one dump filename; anything longer is not a claim.
_CLAIM_MAX_BYTES = 512
#: The verdict the boot-time breaker reached from the abandoned markers, kept
#: beside them after they are swept: the doctor and the restart notification run
#: AFTER that sweep and read the same evidence, so without this record the
#: ambiguous cases (several runs in flight) would be reported to nobody. No
#: ``.json`` suffix, so :func:`read_markers` never mistakes it for a marker.
ATTRIBUTION_RECORD_NAME = ".loop-stall-attribution"
_RECORD_MAX_BYTES = 256 * 1024
#: Names in the record are display text; a bound keeps ~1 000 in-flight runs
#: inside ``_RECORD_MAX_BYTES``.
_RECORD_NAME_MAX_CHARS = 128

#: Absent on Windows, where ``getattr`` yields 0 and the flag is a no-op. The
#: ``S_ISREG`` + ``st_nlink`` check on the OPENED descriptor is what carries the
#: refusal there, and it is pinned to the inode actually read rather than to a
#: name that could be swapped after the check.
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
#: Opening a FIFO for reading blocks until a writer arrives; ``O_NONBLOCK``
#: makes that open return instead, so the type check below gets to refuse it.
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)


def _read_own_file(path: Path, max_bytes: int) -> str | None:
    """Read *path* only if it is a plain file this module could have written.

    ``None`` for anything else -- a symlink, a FIFO, a device, a hardlinked
    inode, an over-long file, an unreadable one. The type check runs on the
    descriptor that is then read (``fstat``, not ``lstat`` + open by name), so
    there is no window in which the name is swapped between check and use.
    """
    try:
        # ``O_NOFOLLOW`` is the race-free refusal, but Windows has no such flag
        # (it opens as 0), so the name is also checked first: a link at the
        # leaf is refused everywhere, and on POSIX the flag closes the window
        # between this check and the open.
        if is_link_or_junction(path):
            return None
        fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not _stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
            return None
        if st.st_size > max_bytes:
            return None
        with os.fdopen(fd, "rb") as fh:
            fd = -1  # fdopen owns it now
            return bounded_read(fh, max_bytes + 1).decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


@dataclass(frozen=True)
class CutRunNotice:
    """What the history row and the interrupt notice of a cut run read from its job.

    A run ``stop()`` cut writes this onto its marker before its result merge
    consumes a ``delete_after_run`` one-shot. Once that merge has run, the store
    holds no row to read them from, so a next start that finds the marker files
    and tells the run from these fields (``CronService._file_cut_run``). The
    note itself is not stored: ``dispatched`` rebuilds it
    (``interruption_note``), so the marker carries no free text into a notice.
    """

    dispatched: bool
    silent: bool = False
    channel: str = ""
    channel_type: str = ""
    target_id: str = ""
    session_key: str = ""
    created_by: str = ""


#: The statuses a :class:`RunOutcome` may carry (``CronRunRecord.status``).
_OUTCOME_STATUSES = ("success", "failure", "timeout", "cancelled")
#: The longest summary a :class:`RunOutcome` keeps, so the marker stays under its cap
#: (``_MARKER_MAX_BYTES``) even escaped, beside a notice.
OUTCOME_SUMMARY_MAX_CHARS = 300


@dataclass(frozen=True)
class RunOutcome:
    """How a run that ENDED came out, kept on its marker until its history row lands.

    Written when a consumed one-shot's merge deleted its job (and with it the run's
    delivery claim) and the row's append then failed: the marker is the only record
    left. The next start files this row as it is (``_file_cut_run``): the run is not
    interrupted, so nothing is parked and no interrupt notice goes out.
    """

    status: str
    trigger: str = ""
    finished_at: float = 0.0
    summary: str = ""
    #: The schedule the run fired for (``schedule.schedule_identity``): a next start
    #: finishes the one-shot's consume only while the job still has it, as the merge
    #: keeps a one-shot moved since its fire. "" on a marker written before the field.
    schedule: str = ""


def _outcome_from(raw: object) -> RunOutcome | None:
    """The outcome a marker payload carries, or ``None`` for none or a bad shape."""
    if not isinstance(raw, dict) or raw.get("status") not in _OUTCOME_STATUSES:
        return None
    trigger, summary, finished, schedule = (
        raw.get("trigger", ""),
        raw.get("summary", ""),
        raw.get("finished_at", 0.0),
        raw.get("schedule", ""),
    )
    if not all(isinstance(v, str) for v in (trigger, summary, schedule)):
        return None
    if (
        isinstance(finished, bool)
        or not isinstance(finished, (int, float))
        or not math.isfinite(finished)
    ):
        return None
    return RunOutcome(
        str(raw["status"]),
        trigger,
        float(finished),
        summary[:OUTCOME_SUMMARY_MAX_CHARS],
        schedule[:_SCHEDULE_MAX_CHARS],
    )


def _notice_from(raw: object) -> CutRunNotice | None:
    """The notice a marker payload carries, or ``None`` for none or a shape this
    module never writes; a bad notice never makes the marker itself unreadable."""
    if not isinstance(raw, dict):
        return None
    texts = ("channel", "channel_type", "target_id", "session_key", "created_by")
    if not all(isinstance(raw.get(k, ""), str) for k in texts):
        return None
    if not all(isinstance(raw.get(k, False), bool) for k in ("dispatched", "silent")):
        return None
    return CutRunNotice(
        dispatched=raw.get("dispatched", False),
        silent=raw.get("silent", False),
        **{k: raw.get(k, "") for k in texts},
    )


@dataclass(frozen=True)
class RunningMarker:
    """One in-flight (or abandoned) cron run."""

    job_id: str
    name: str
    started_at: float
    pid: int
    path: Path
    #: The PID domain (host + PID namespace) and process start id recorded
    #: beside the PID, the same identity the crash dump header carries. A PID
    #: number alone is ambiguous across a container restart (the replacement is
    #: PID 1 like the one that died) and across PID reuse on one host. Every
    #: marker carries its domain -- one without it was not written by this
    #: module and is not read; ``pid_start`` is ``None`` where no start
    #: identity is readable.
    pid_domain: str
    pid_start: str | None = None
    #: ``"running"``, or :data:`JITTER_PHASE` for a run still in its jitter
    #: wait. A marker without the field was written while the run executed.
    phase: str = "running"
    #: Set by a run ``stop()`` cut whose merge may consume its one-shot (see
    #: :class:`CutRunNotice`); ``None`` on every other marker.
    notice: CutRunNotice | None = None
    #: The writing image's id (:data:`_IMAGE`); ``None`` on a marker an older
    #: build wrote.
    image: str | None = None
    #: How the run was started (the history row's ``trigger``), which the row a
    #: next start files for a cut run copies. ``"scheduled"`` on a marker an
    #: older build wrote, as the row read before the field existed.
    trigger: str = "scheduled"
    #: Set on the kept marker of a run that ended but whose row did not land (see
    #: :class:`RunOutcome`); ``None`` on every other marker.
    outcome: RunOutcome | None = None
    #: The cron occurrence the timer fired this run for (``CronJob.last_fired_occurrence``),
    #: 0.0 for none: a next start that files the cut run raises the job's to it, so a
    #: delivery of that occurrence after a switch to ``delivery`` is decided.
    fired_occurrence: float = 0.0
    #: The schedule that fire was for (``CronJob.last_fired_schedule``), "" for none.
    fired_schedule: str = ""
    #: There is no run-token field: the token that keys a marker to its run is
    #: carried by the file NAME alone (see :func:`marker_path`), which is where
    #: :func:`clear_marker` needs it and :attr:`run_token` reads it.

    @property
    def run_token(self) -> str | None:
        """The token of the run that wrote this marker, from its file name.

        Every history row of the run carries it as ``run_id``, so the breaker
        finds a run already filed by identity.
        ``None`` for a token-less ``<job id>.json`` and any name this module
        never writes.
        """
        prefix = f"{self.job_id}."
        name = self.path.name
        if not name.startswith(prefix) or not name.endswith(_MARKER_SUFFIX):
            return None
        run = name[len(prefix) : -len(_MARKER_SUFFIX)]
        return run if _is_run_token(run) else None

    def owner_alive(self) -> bool | None:
        """``True`` when the writing process is confirmed live here, ``False``
        when it is confirmed gone, ``None`` when its PID belongs to a domain this
        process cannot probe (the crash dump's own identity settles that case).

        A marker this process's previous image wrote is ``False``: no run
        survives the exec of an in-app restart, which kept the pid. That holds
        for one with no image id too: this image stamps every marker it writes,
        so such a marker comes from an older build that ran before the exec."""
        alive = pid_identity_alive(self.pid, self.pid_domain, self.pid_start)
        if alive and self.pid == os.getpid() and self.image != _IMAGE:
            return False
        return alive

    def same_process(self, pid: int, pid_domain: str | None, start_id: str | None) -> bool:
        """Was this marker written by the process ``(pid, pid_domain, start_id)``
        names -- a dump header's owner? PID and PID domain must both match (a
        marker always carries its domain; a dump header without one predates
        it and joins nothing); the start id is compared when both sides
        recorded it."""
        if self.pid != pid or pid_domain is None or self.pid_domain != pid_domain:
            return False
        if self.pid_start is not None and start_id is not None and self.pid_start != start_id:
            return False
        return True


def running_dir(base_dir: Path) -> Path:
    return base_dir / RUNNING_DIR_NAME


def _readable_running_dir(base_dir: Path) -> Path | None:
    """The marker directory, or ``None`` when it is missing or is a LINK.

    Reads open each child ``O_NOFOLLOW``, but that guards the leaf only: a
    symlink or junction AT ``cron-running`` (planted before the directory was
    fenced, say) would make every child open resolve inside whatever it points
    at, and a marker forged there would name a job the breaker then pauses.
    Writers are already refused by ``atomic_write``'s linked-parent check; this
    is the readers' half of the same rule.
    """
    d = running_dir(base_dir)
    try:
        if is_link_or_junction(d) or not d.is_dir():
            return None
    except OSError:
        return None
    return d


def _is_run_token(run: str) -> bool:
    return bool(run) and run.isalnum() and len(run) <= _RUN_TOKEN_MAX_CHARS


def marker_path(base_dir: Path, job_id: str, run: str) -> Path:
    # Job ids are hex tokens minted by the service; a stray separator is
    # rejected rather than resolved into a path outside the marker directory.
    if not job_id or "/" in job_id or "\\" in job_id or job_id in (".", ".."):
        raise ValueError(f"not a cron job id: {job_id!r}")
    # The run token is part of the NAME, so a marker belongs to one run and a
    # ``clear_marker`` can only ever remove its own: a replacement run accepted
    # while the prior run's finalizer is still pending writes a different file,
    # and there is no read-then-unlink window in which the two could be
    # confused. Minted by the run task (a hex nonce); anything else is refused
    # the same way a stray job id is. There is no token-less name: a
    # ``<job id>.json`` on disk predates the token and is only ever read.
    if not _is_run_token(run):
        raise ValueError(f"not a cron run token: {run!r}")
    return running_dir(base_dir) / f"{job_id}.{run}{_MARKER_SUFFIX}"


def write_marker(
    base_dir: Path,
    job_id: str,
    name: str,
    started_at: float | None = None,
    *,
    run: str,
    phase: str = "running",
    notice: CutRunNotice | None = None,
    trigger: str = "scheduled",
    outcome: RunOutcome | None = None,
    fired_occurrence: float = 0.0,
    fired_schedule: str = "",
) -> bool:
    """Record that *job_id* is executing in this process, or with ``phase``
    :data:`JITTER_PHASE` that its claimed run is waiting out jitter. Best-effort:
    returns whether the marker was written, and never raises.

    ``trigger`` is how the run was started, so the row a next start files for
    a cut run says so (:attr:`RunningMarker.trigger`).

    ``outcome`` is a run that ended and whose row did not land (:class:`RunOutcome`).

    ``notice`` is a cut run's :class:`CutRunNotice`. A payload it would take past
    the reader's cap is written without its channel fields, or without it:
    the marker itself is the evidence.

    ``run`` is the run's own token (see :func:`marker_path`): the run task
    mints one per run, so its ``clear_marker`` removes this file and no other
    run's. It lives in the file name only, where the breaker reads it back
    (:attr:`RunningMarker.run_token`). A refusal (a
    redirecting parent link, a filesystem that cannot lock the file to its
    owner) leaves no marker, which is the safe direction: the breaker then
    names no job and pauses nothing.
    """
    try:
        path = marker_path(base_dir, job_id, run)
        path.parent.mkdir(parents=True, exist_ok=True)
        pid_domain, pid_start = current_process_identity()
        payload = {
            "job_id": job_id,
            # Display text only, cut like the attribution record's: an
            # uncut 500-emoji name passes the reader's size cap once escaped.
            "name": name[:_RECORD_NAME_MAX_CHARS],
            "started_at": float(started_at if started_at is not None else time.time()),
            "pid": os.getpid(),
            "pid_domain": pid_domain,
            "pid_start": pid_start,
            "phase": phase,
            "image": _IMAGE,
            "trigger": trigger,
        }
        if fired_occurrence:
            payload["fired_occurrence"] = float(fired_occurrence)
            payload["fired_schedule"] = fired_schedule[:_SCHEDULE_MAX_CHARS]
        if outcome is not None:
            # Fitted in bytes, not characters: an escaped emoji is 12 bytes, so a summary
            # cut by characters alone can take the marker past the reader's cap, and an
            # unreadable marker loses the run's only record. The summary goes first, then
            # the display name; the outcome itself always fits.
            summary = outcome.summary[:OUTCOME_SUMMARY_MAX_CHARS]
            while True:
                payload["outcome"] = asdict(replace(outcome, summary=summary))
                if len(json.dumps(payload).encode("utf-8")) <= _MARKER_MAX_BYTES:
                    break
                if summary:
                    summary = summary[: len(summary) // 2]
                elif payload["name"]:
                    payload["name"] = str(payload["name"])[: len(str(payload["name"])) // 2]
                else:
                    break
        text = json.dumps(payload)
        if notice is not None:
            # Without its channel fields when the whole notice does not fit: the
            # next start's notice still rings the bell and reaches the creator.
            bare = replace(notice, channel="", channel_type="", target_id="", session_key="")
            fitted: CutRunNotice | None = None
            for candidate in (notice, bare):
                with_notice = json.dumps({**payload, "notice": asdict(candidate)})
                if len(with_notice.encode("utf-8")) <= _MARKER_MAX_BYTES:
                    text, fitted = with_notice, candidate
                    break
            if fitted is None:
                logger.warning("cron cut-run notice for %s dropped: too large", job_id)
            elif fitted is not notice:
                logger.warning("cron cut-run notice for %s kept without its channel", job_id)
        atomic_write(path, text, restrict_to_owner=True)
        return True
    except Exception:
        logger.debug("cron in-flight marker not written for %s", job_id, exc_info=True)
        return False


def clear_marker(base_dir: Path, job_id: str, run: str) -> None:
    """Remove the marker *run* of *job_id* wrote. Best-effort; a missing marker is not an error.

    Keyed by the run token, not the job id alone: the finalizer of a cancelled
    run reaches this after an unwind that can take a whole session teardown,
    and a replacement run accepted in the meantime has written ITS marker. A
    clear by job id would take that marker with it, and a hard exit during the
    replacement would then leave the breaker no evidence of the job that
    crashed the loop. Refused when ``cron-running`` is a link: ``unlink``
    follows every component but the last, so the file removed would be the one
    INSIDE the link's target.
    """
    try:
        if _readable_running_dir(base_dir) is None:
            return
        marker_path(base_dir, job_id, run).unlink(missing_ok=True)
    except Exception:
        logger.debug("cron in-flight marker not cleared for %s", job_id, exc_info=True)


def _read_marker(path: Path) -> RunningMarker | None:
    raw = _read_own_file(path, _MARKER_MAX_BYTES)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
        return _marker_from(data, path)
    # OverflowError: ``int()`` of a pid stored as an infinite float (``1e999``).
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return None


def _marker_from(data: dict[str, Any], path: Path) -> RunningMarker:
    """A marker from its JSON. Raises for a shape this module never writes --
    including one without ``pid_domain``, so a file planted before the
    identity fields existed cannot name a job on the upgraded breaker. Keys
    this module does not write (an older build's ``run`` token) are ignored,
    so a marker left on disk across an upgrade still names its job."""
    start = data.get("pid_start")
    return RunningMarker(
        job_id=str(data["job_id"]),
        name=str(data.get("name") or ""),
        started_at=float(data.get("started_at") or 0.0),
        pid=int(data["pid"]),
        path=path,
        pid_domain=str(data["pid_domain"]),
        pid_start=str(start) if start is not None else None,
        phase=str(data.get("phase") or "running"),
        notice=_notice_from(data.get("notice")),
        image=data["image"] if isinstance(data.get("image"), str) else None,
        trigger=_trigger_from(data.get("trigger")),
        outcome=_outcome_from(data.get("outcome")),
        fired_occurrence=_fired_from(data.get("fired_occurrence")),
        fired_schedule=(
            data["fired_schedule"][:_SCHEDULE_MAX_CHARS]
            if isinstance(data.get("fired_schedule"), str)
            else ""
        ),
    )


def _fired_from(raw: object) -> float:
    """The fired occurrence a marker payload names, or 0.0 for none or a bad value."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        return 0.0
    return float(raw)


#: The longest schedule identity an outcome keeps (``schedule.schedule_identity``
#: spells out 256 characters at most and digests a longer one).
_SCHEDULE_MAX_CHARS = 320


def _trigger_from(raw: object) -> str:
    """The trigger a marker payload names, or ``"scheduled"`` for none or a
    shape this module never writes (a short lower-case word); a bad trigger
    never makes the marker itself unreadable."""
    if isinstance(raw, str) and 0 < len(raw) <= 32 and raw.isascii():
        if raw.replace("_", "").isalpha() and raw.islower():
            return raw
    return "scheduled"


def read_markers(base_dir: Path) -> list[RunningMarker]:
    """Every readable marker of a run that is executing, oldest start first.

    A run still in its jitter wait has run nothing, so its marker is left out:
    it cannot have stalled the loop, and neither ``kirocrew cron list`` nor
    ``kirocrew restart`` counts it as running. :func:`abandoned_markers` keeps it.
    """
    return [m for m in _all_markers(base_dir) if m.phase != JITTER_PHASE]


def _all_markers(base_dir: Path) -> list[RunningMarker]:
    """Every readable marker, oldest start first. Unparseable files are skipped."""
    d = _readable_running_dir(base_dir)
    if d is None:
        return []
    out: list[RunningMarker] = []
    for path in sorted(d.iterdir()):
        if path.suffix != _MARKER_SUFFIX or not path.name.endswith(_MARKER_SUFFIX):
            continue
        marker = _read_marker(path)
        if marker is not None:
            out.append(marker)
    out.sort(key=lambda m: m.started_at)
    return out


def abandoned_markers(base_dir: Path) -> list[RunningMarker]:
    """Markers whose owning process is gone: runs cut short by a hard exit,
    executing or still in their jitter wait."""
    return [m for m in _all_markers(base_dir) if m.owner_alive() is False]


def running_since_by_job(base_dir: Path) -> dict[str, float]:
    """Start time of each job whose run is in flight, keyed by job id.

    Only a marker whose writer is confirmed alive here counts, so one a crashed
    gateway left behind marks nothing; for a job with two, the newest start wins. A
    marker that carries its run's outcome marks nothing either: that run ended, and the
    marker stays only until its history row lands.
    """
    since: dict[str, float] = {}
    try:
        markers = read_markers(base_dir)
    except Exception:  # noqa: BLE001 - an unreadable marker dir marks nothing
        return since
    for m in markers:
        if m.outcome is None and m.owner_alive() is True:
            since[m.job_id] = max(m.started_at, since.get(m.job_id, 0.0))
    return since


def running_note(started_at: float) -> str:
    """The ``[running since HH:MM UTC]`` note every cron listing shows for a run in flight."""
    return f"[running since {time.strftime('%H:%M UTC', time.gmtime(started_at))}]"


def claim_path(base_dir: Path) -> Path:
    return running_dir(base_dir) / BREAKER_CLAIM_FILE


def read_claim(base_dir: Path) -> str:
    """The dump name the breaker last reached a verdict on, or ``""``.

    An unreadable or forged-shape claim reads as "no claim", which costs at most
    one repeated pause attempt -- and that attempt is itself a no-op on a job
    that is already paused.
    """
    if _readable_running_dir(base_dir) is None:
        return ""
    raw = _read_own_file(claim_path(base_dir), _CLAIM_MAX_BYTES)
    return "" if raw is None else raw.strip()


def write_claim(base_dir: Path, dump_name: str) -> bool:
    """Record *dump_name* as settled. Returns whether the claim landed.

    Best-effort in that it never raises, but the caller must know: markers are
    swept only behind a written claim, so a boot that could not claim leaves
    them for the next one to try again (see :func:`read_claim`).
    """
    try:
        path = claim_path(base_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, dump_name + "\n", restrict_to_owner=True)
        return True
    except Exception:
        logger.debug("loop-stall breaker claim not written", exc_info=True)
        return False


def _marker_payload(marker: RunningMarker) -> dict[str, object]:
    return {
        "job_id": marker.job_id,
        # A name is display text only; keep the record within what its reader
        # accepts even with many runs in flight.
        "name": marker.name[:_RECORD_NAME_MAX_CHARS],
        "started_at": marker.started_at,
        "pid": marker.pid,
        "pid_domain": marker.pid_domain,
        "pid_start": marker.pid_start,
    }


def record_attribution(
    base_dir: Path,
    dump_name: str,
    candidates: list[RunningMarker],
    unrelated: list[RunningMarker],
) -> bool:
    """Keep what the abandoned markers said about *dump_name* before they go.

    Written by the breaker before it removes the markers, so a
    later reader of the same dump -- ``kirocrew doctor``, the restart
    notification -- sees the candidates the breaker saw instead of an empty
    directory. One record, for the newest dump only: a newer dump replaces it.
    Written like a marker, since the breaker trusts it the same way, and sized
    for its reader: the ``unrelated`` list is trimmed until the serialized
    record fits ``_RECORD_MAX_BYTES`` (candidates are never dropped). Returns
    whether a record the reader will accept is on disk; the caller sweeps only
    when it is.
    """
    try:
        path = running_dir(base_dir) / ATTRIBUTION_RECORD_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "dump": dump_name,
            "candidates": [_marker_payload(m) for m in candidates],
            "unrelated_abandoned": [_marker_payload(m) for m in unrelated],
        }
        text = json.dumps(payload)
        while len(text.encode("utf-8")) > _RECORD_MAX_BYTES and payload["unrelated_abandoned"]:
            payload["unrelated_abandoned"] = payload["unrelated_abandoned"][:-1]
            text = json.dumps(payload)
        if len(text.encode("utf-8")) > _RECORD_MAX_BYTES:
            logger.warning("loop-stall attribution record too large to keep; markers retained")
            return False
        atomic_write(path, text, restrict_to_owner=True)
        return True
    except Exception:
        logger.debug("loop-stall attribution record not written", exc_info=True)
        return False


def read_recorded_attribution(
    base_dir: Path, dump_name: str
) -> tuple[list[RunningMarker], list[RunningMarker]] | None:
    """The recorded (candidates, unrelated) for *dump_name*, or None when the
    record is missing, unreadable, or about a different dump."""
    if _readable_running_dir(base_dir) is None:
        return None
    path = running_dir(base_dir) / ATTRIBUTION_RECORD_NAME
    raw = _read_own_file(path, _RECORD_MAX_BYTES)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
        if data.get("dump") != dump_name:
            return None

        def _markers(key: str) -> list[RunningMarker]:
            out: list[RunningMarker] = []
            for item in data.get(key) or []:
                out.append(_marker_from(item, path))
            return out

        return _markers("candidates"), _markers("unrelated_abandoned")
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return None


def remove_markers(markers: "list[RunningMarker] | tuple[RunningMarker, ...]") -> int:
    """Delete the given markers. Returns how many went."""
    removed = 0
    for marker in markers:
        try:
            marker.path.unlink(missing_ok=True)
            removed += 1
        except OSError:
            logger.debug("abandoned cron marker not removed: %s", marker.path, exc_info=True)
    return removed
