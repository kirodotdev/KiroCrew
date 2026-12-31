"""The registry of running cron children, and how a cancel kills one mid-run.

A script or command cron runs as a blocking subprocess in the cron thread executor,
so cancelling its asyncio task cannot stop it. Each child is registered here by job
id while it is spawned and while it runs, so ``kill_running_process`` can kill its
whole process group, and a cancel that arrives during the spawn is kept until the
spawn settles. A run whose child exited while a process it started still holds the
output pipes at the timeout is judged by that exit, and those pipes are read and dropped
until that process closes them (``_output_of_an_exited_child``). When a script child
has finished, ``_log_run_timings`` logs how long each part of its run took. A run, or
the command shell probe's child, whose launch a config save refused under the sandbox
pin starts once more.

Part of :mod:`kiro_crew.cron_script`, the import path callers, tests and docs use: it
reaches every name here, and a patch through it reaches this module too
(:mod:`kiro_crew._facade_mirror`). Logs under the ``kiro_crew.cron_script`` logger.
"""

from __future__ import annotations

import codecs
import functools
import logging
import os
import selectors
import signal
import subprocess
import threading
import time
from typing import Any, Callable, ParamSpec

from kiro_crew import platform_compat
from kiro_crew.sandbox import (
    cgroup_scope_argv,
    launch_refused_pipe,
    published_config_files,
    refused_by_config_save,
    run_limited,
    wrap_argv,
)

logger = logging.getLogger("kiro_crew.cron_script")

_P = ParamSpec("_P")


# ── Running-subprocess registry (user-initiated cancellation) ──
#
# Script/command crons run as blocking ``subprocess`` calls inside the cron
# thread executor — cancelling the owning asyncio task cannot interrupt them.
# Each sandboxed child is registered here (keyed by job id) so that
# ``CronService.cancel()`` can SIGTERM the whole process group mid-run.
_PROCS_LOCK = threading.Lock()

_RUNNING_PROCS: dict[str, subprocess.Popen] = {}

_CANCELLED_PROC_JOBS: set[str] = set()

#: Jobs whose sandboxed child is being SPAWNED right now but is not yet in
#: ``_RUNNING_PROCS``. Without this, ``kill_running_process`` sees no registered
#: child, returns False and records NOTHING -- so a cancel arriving inside
#: ``popen_limited``'s interpreter-ENOENT backoff is discarded rather than
#: delayed, and the retry then runs work the user cancelled while the run still
#: reports ``ok``. Membership makes that window cancellable.
_SPAWNING_JOBS: set[str] = set()

_KILL_ESCALATION_GRACE_SECS = 5.0

#: How long a child may take to end on SIGTERM when the cron service stops. Shorter than
#: a cancel's: the stop of a planned restart is cut after ``cron._RESTART_STOP_SECS``.
_CHILD_STOP_GRACE_SECS = 2.0
_CHILD_STOP_POLL_SECS = 0.05


def _begin_spawn(job_id: str | None) -> bool:
    """Claim the spawn slot for *job_id*. False means REFUSED, do not proceed.

    Refused when this job is already spawning or already registered, because
    every cancellation surface here is keyed on the job id ALONE:
    ``kill_running_process`` takes only a job id, and ``_RUNNING_PROCS`` holds one
    child per job. Two concurrent runs of one job therefore make "cancel this
    job" ambiguous by construction, and the flag is consumed by whichever run
    finishes its spawn first -- so a cancel aimed at a run still in its ENOENT
    backoff could be eaten by a rerun that was never cancelled. That rerun then
    kills its own child and reports cancelled, while the run the user actually
    cancelled sees no flag and executes.

    Refusing the overlap makes the per-job cancellation contract well defined.
    It also closes a standing hazard: a second concurrent run would overwrite
    the ``_RUNNING_PROCS`` entry, orphaning the first child from cancellation
    entirely.

    An unidentified run (``job_id is None``) is never registered or cancellable,
    so it is always allowed and claims nothing.
    """
    if job_id is None:
        return True
    with _PROCS_LOCK:
        if job_id in _SPAWNING_JOBS or job_id in _RUNNING_PROCS:
            return False
        _SPAWNING_JOBS.add(job_id)
        return True


def _suspended_creation_flag() -> int:
    """``CREATE_SUSPENDED`` exactly when ``_finish_spawn`` will contain and resume the child.

    Both read ``platform_compat.IS_WINDOWS``, so a child is never left suspended
    with no step to resume it. 0 off Windows.
    """
    return platform_compat.CREATE_SUSPENDED if platform_compat.IS_WINDOWS else 0


def _contain_suspended_child(proc: subprocess.Popen, *, resume: bool = True) -> bool:
    """Put a suspended Windows cron child in the agent job, then resume it, or kill it.

    With *resume* false it stays suspended for ``platform_compat.start_in_tree_job``.
    ``False`` when it did not join: the caller must not resume it, even when the kill
    failed, so it stays suspended until the run's timeout ends it."""
    from kiro_crew import windows_agent_job

    if not windows_agent_job.may_be_running(proc.pid):
        # Already gone: nothing can run outside the job, and the run reports
        # the child's exit as it would without this step.
        return True
    if windows_agent_job.join(proc.pid) and (
        not resume or platform_compat.resume_process_main_thread(proc.pid)
    ):
        return True
    logger.warning("cron child pid %d could not join the agent job or resume; killing it", proc.pid)
    try:
        proc.kill()
    except OSError:
        logger.debug("kill of cron child pid %d failed", proc.pid, exc_info=True)
    return False


def _finish_spawn(job_id: str | None, proc: subprocess.Popen, *, contain: bool = True) -> bool:
    """Atomically move *job_id* from spawning to registered.

    Both mutations happen under a single hold of ``_PROCS_LOCK``, so
    ``kill_running_process`` -- which takes the same lock -- can never observe a
    moment where the job is NEITHER spawning nor registered. Doing this as two
    separate calls left exactly that gap, and a cancel landing in it was dropped.

    Returns True when a cancel was recorded while the spawn was in flight. The
    child launched regardless (the cancel raced the successful ``Popen``), so
    nothing else will ever signal it and the caller MUST kill it. The flag is
    CONSUMED here: leaving it set would make ``_unregister_proc`` attribute this
    cancellation to a later run of the same job.

    On Windows the child was created suspended. It joins the agent job
    (``windows_agent_job``) before it runs a single instruction, because a cron
    body is agent-writable and the owner-token check treats it as an agent. A
    child that cannot join is killed without ever running; the run then ends
    as a failure. *contain* false: the caller already did that (the script path,
    before its tree Job resumes the child).
    """
    if platform_compat.IS_WINDOWS and contain:
        _contain_suspended_child(proc)
    if job_id is None:
        return False
    with _PROCS_LOCK:
        _SPAWNING_JOBS.discard(job_id)
        if job_id in _CANCELLED_PROC_JOBS:
            _CANCELLED_PROC_JOBS.discard(job_id)
            return True
        _RUNNING_PROCS[job_id] = proc
        return False


def _abandon_spawn(job_id: str | None) -> bool:
    """Clear spawn state after a spawn that produced NO child.

    Returns True when a cancel had been recorded, so the caller reports the run
    cancelled instead of raising. Either way the cancellation flag is cleared:
    there is no child for it to signal, and leaving it set would make the NEXT
    run of the same job report itself cancelled.
    """
    if job_id is None:
        return False
    with _PROCS_LOCK:
        _SPAWNING_JOBS.discard(job_id)
        cancelled = job_id in _CANCELLED_PROC_JOBS
        _CANCELLED_PROC_JOBS.discard(job_id)
        return cancelled


def _spawn_cancelled(job_id: str | None) -> bool:
    """True when a cancel landed while this job's spawn was in flight.

    A PEEK, not a take, because this is the ``abort_retry`` hook: it may be
    consulted several times across the backoff. The flag is consumed by
    :func:`_finish_spawn` or :func:`_abandon_spawn`, whichever ends the spawn.
    """
    if job_id is None:
        return False
    with _PROCS_LOCK:
        return job_id in _CANCELLED_PROC_JOBS


def _unregister_proc(job_id: str, proc: subprocess.Popen) -> bool:
    """Remove the registry entry; return True if this run was cancelled."""
    with _PROCS_LOCK:
        if _RUNNING_PROCS.get(job_id) is proc:
            _RUNNING_PROCS.pop(job_id, None)
        cancelled = job_id in _CANCELLED_PROC_JOBS
        _CANCELLED_PROC_JOBS.discard(job_id)
        return cancelled


def _resolve_safe_pgid(proc: subprocess.Popen) -> int | None:
    """Resolve *proc*'s process group id with broadcast protection.

    Returns None (caller must fall back to the direct Popen handle) unless
    every check passes:

    - ``proc.pid`` must be a real ``int`` > 1. A ``MagicMock`` pid coerces to
      1 via ``__index__``, and ``os.killpg(1, sig)`` is ``kill(-1, sig)`` in
      libc — a signal broadcast to EVERY process this uid can reach, which
      SIGKILLed the whole login session (systemd --user manager included).
    - The resolved pgid must be > 1 (same ``kill(-1)`` footgun) and must not
      be our own process group (suicide / killing the gateway tree).
    """
    if not platform_compat.IS_POSIX:
        # Windows has no process groups (os.getpgid/os.killpg don't exist);
        # callers fall back to platform_compat.kill_process_tree (taskkill /T).
        return None
    pid = getattr(proc, "pid", None)
    if type(pid) is not int or pid <= 1:
        logger.error("kill guard: refusing non-int/reserved pid %r", pid)
        return None
    try:
        pgid = os.getpgid(pid)
    except ProcessLookupError:
        if proc.returncode is not None:
            return None
        # macOS answers this for a child that has ended and is not collected yet.
        # Both runners start their child with start_new_session=True, so its group's
        # id is its pid, which cannot be reused until the child is collected.
        pgid = pid
    except OSError:
        return None
    if pgid <= 1 or pgid == os.getpgid(0):
        logger.error("kill guard: refusing broadcast/self pgid %d for pid %d", pgid, pid)
        return None
    return pgid


def kill_running_process(job_id: str) -> bool:
    """SIGTERM the sandboxed subprocess group for a running script/command cron.

    Escalates to SIGKILL after a grace period from a daemon thread so the
    caller (the async cancel path) never blocks. Returns True when a running
    subprocess was found and signalled. On POSIX a child that has ended counts as
    running until its run collects it, and a process it left in its group is
    SIGKILLed at once; on Windows a registered child that has already exited still
    has its tree ended, and False is returned.
    """
    with _PROCS_LOCK:
        maybe_proc = _RUNNING_PROCS.get(job_id)
        # Not poll() on POSIX: it collects an ended child, and with it goes the id
        # of the group that a process the child started may still run in.
        if (
            maybe_proc is None
            or (maybe_proc.returncode if platform_compat.IS_POSIX else maybe_proc.poll())
            is not None
        ):
            # No live child to signal. If a spawn is in flight the cancellation
            # must still be RECORDED, or it is lost: the spawn's retry backoff
            # would finish, launch the command, and the run would report ok
            # having done the work the caller cancelled. The spawner consults
            # this flag before spawning and the run is reported cancelled.
            if job_id in _SPAWNING_JOBS:
                _CANCELLED_PROC_JOBS.add(job_id)
                return True
            if maybe_proc is None or platform_compat.IS_POSIX:
                return False
            exited = True
        else:
            exited = False
            _CANCELLED_PROC_JOBS.add(job_id)
        proc: subprocess.Popen = maybe_proc
    pgid = _resolve_safe_pgid(proc)
    if pgid is not None and platform_compat.pid_is_zombie(proc.pid) is True:
        # A leader that has ended pins the group's id only until the run collects it,
        # which it does as soon as the output pipes close. A process that outlives a
        # SIGTERM without holding them could then not be found again: no grace here.
        _kill_proc_group(proc, pgid=pgid)
        logger.info("Cancel: killed the group that cron %s's ended child left", job_id)
        return True
    if pgid is not None:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pgid = None
    if pgid is None:
        # Already gone (or unsignallable) on POSIX; on Windows there are no
        # process groups, so reap the whole tree via taskkill /T
        # (platform_compat) before falling back to a single-process terminate.
        killed_tree = False
        if not platform_compat.IS_POSIX:
            try:
                platform_compat.kill_process_tree(proc.pid, platform_compat.SIGTERM)
                killed_tree = True
            except (OSError, ProcessLookupError):
                killed_tree = False
        if exited:
            # Windows only (exited is never set on POSIX). The registered Popen
            # still holds the exited root's process object, so its pid names that
            # process, and the tree kill above ends its tree Job, which may still
            # hold a process whose parent exited first, keeping the run's output
            # open. Nothing is left to terminate or escalate.
            return False
        if not killed_tree:
            try:
                proc.terminate()
            except Exception:
                # Signal never delivered: clear the cancelled flag so a natural
                # completion is not misreported as a cancellation.
                with _PROCS_LOCK:
                    _CANCELLED_PROC_JOBS.discard(job_id)
                return False

    def _escalate() -> None:
        time.sleep(_KILL_ESCALATION_GRACE_SECS)
        # Not whether the leader is alive: a leader that died of the SIGTERM
        # can leave a process it started running in its group, holding the
        # output pipes open so communicate() waits out the run's own timeout.
        # Until the run reaps the leader, its pid keeps the group's id from
        # being reused, so the group is SIGKILLed by the id taken above.
        if proc.returncode is None:
            _kill_proc_group(proc, pgid=pgid)

    threading.Thread(target=_escalate, name=f"cron-cancel-{job_id}", daemon=True).start()
    logger.info("Cancel: sent SIGTERM to subprocess group of cron %s (pid %d)", job_id, proc.pid)
    return True


def end_children(job_ids: list[str], grace: float = _CHILD_STOP_GRACE_SECS) -> None:
    """End the children of *job_ids*' runs, before the gateway that started them exits.

    Each runs in a session (and, under systemd, a scope) of its own, so it outlives the
    gateway unless it is ended here. SIGTERM to each group as a cancel sends it, then
    SIGKILL to what still runs after *grace* seconds: ``kill_running_process``'s own
    escalation comes later than a gateway exit. For the same reason a child that a cancel
    has already signalled is ended here too, although its run holds no claim any more.
    A group counts as ended when it is empty, not when its first process is: a worker that
    ignores SIGTERM can outlive the shell that started it. Blocks until every group ended
    or that SIGKILL was sent, so call it off the loop.
    """
    deadline = time.monotonic() + grace
    asked: set[str] = set()
    groups: dict[int, subprocess.Popen] = {}
    while True:
        with _PROCS_LOCK:
            wanted = {*job_ids, *_CANCELLED_PROC_JOBS}
            running = {j: proc for j, proc in _RUNNING_PROCS.items() if j in wanted}
            live = {*running, *(_SPAWNING_JOBS & wanted)}
        for job_id in live - asked:
            asked.add(job_id)
            pgid = _resolve_safe_pgid(running[job_id]) if job_id in running else None
            if pgid is not None:
                groups[pgid] = running[job_id]
            kill_running_process(job_id)
        groups = {g: proc for g, proc in groups.items() if platform_compat.pgroup_exists(g)}
        if not live and not groups:
            return
        if time.monotonic() >= deadline:
            for proc in running.values():
                if proc.returncode is None and proc not in groups.values():
                    _kill_proc_group(proc)
            for group, proc in groups.items():
                _kill_proc_group(proc, pgid=group)
            return
        time.sleep(_CHILD_STOP_POLL_SECS)


def _kill_proc_group(proc: subprocess.Popen, *, pgid: int | None = None) -> None:
    """Best-effort SIGKILL of a subprocess and its whole process group.

    *pgid* is the group's id as :func:`_resolve_safe_pgid` returned it earlier,
    for a caller whose leader may have exited since; otherwise it is resolved here.
    """
    if pgid is None:
        pgid = _resolve_safe_pgid(proc)
    if pgid is not None:
        try:
            os.killpg(pgid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    # Windows (pgid is always None there): reap the tree via taskkill /T before
    # the single-process fallback so children don't orphan.
    if not platform_compat.IS_POSIX:
        try:
            platform_compat.kill_process_tree(proc.pid, platform_compat.SIGKILL)
            return
        except (OSError, ProcessLookupError):
            pass
    try:
        proc.kill()
    except Exception:
        pass


def _drain_after_kill(proc: subprocess.Popen, job_id: str | None) -> tuple[Any, Any] | None:
    """Reap a SIGKILLed child's pipes without leaking fds or hijacking the result.

    ``communicate(timeout=5)`` can ITSELF raise ``TimeoutExpired``: the child
    outlived the group kill (uninterruptible I/O, or no pgid resolved so only
    ``proc.kill()`` was tried), or another process inherited the write end of
    the pipe and holds it open, so EOF never arrives. Waiting longer cannot help
    once SIGKILL has been sent, and the caller has already decided the outcome —
    so swallow that one exception rather than letting it displace the caller's
    ``raise`` / ``return``. Closing the pipes has to happen either way:
    ``Popen._communicate`` closes them as a side effect of reaching EOF, which
    is exactly the path not taken here, and nothing else ever closes them.

    Returns the ``(stdout, stderr)`` the child wrote before it died, or None
    when the drain itself timed out.
    """
    try:
        return proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        logger.warning(
            "Post-kill drain timed out (5s) for cron %s (pid %s); the child "
            "outlived SIGKILL or another process holds the pipe — closing pipes",
            job_id,
            proc.pid,
        )
    finally:
        _close_pipes(proc.stdout, proc.stderr)
    return None


def _close_pipes(*pipes: Any) -> None:
    for pipe in pipes:
        if pipe is not None:
            try:
                pipe.close()
            except OSError:
                pass


#: The output pipes of each run whose child exited while a process it started held them
#: at the timeout, until it closes them; not the ``Popen``, which keeps all it read.
_HELD_PIPES: set[tuple[Any, ...]] = set()

#: Linux's default ``fs.pipe-max-size``: the most a pipe holds unless that limit is raised.
_MAX_TAIL_READ = 1024 * 1024

#: How many runs may hold their output pipes past the timeout at once: two descriptors
#: and one reader thread each. Cron's own limit; the Task Runner's held git reads have theirs.
MAX_HELD_READS = 16


def _output_of_an_exited_child(
    proc: subprocess.Popen, timed_out: subprocess.TimeoutExpired, job_id: str | None
) -> tuple[Any, Any] | None:
    """What *proc* wrote, when it had exited by the time ``communicate()`` timed out.

    ``communicate()`` reads until both pipes end, so a process the child started that
    keeps them open (``x &`` with its output on them) runs the read into the run's
    timeout after the child itself has exited. That run did not time out: the caller
    reads its result from the output returned here, as after a normal end, and stops
    nothing. That output is what ``communicate()`` read, then what each pipe still
    holds: ``communicate()`` checks its timeout before it reads what is ready, so a
    child that exits at the timeout can leave its last output there. Pipes still open
    after that read are read and dropped until that process closes them, so its next
    write does not fail on a closed pipe; at most ``MAX_HELD_READS`` runs hold theirs at
    once, and past that they are closed.

    Returns None, and the caller times the run out as before, while the child still
    runs; when no output pipe is open, as ``communicate()`` then timed out in its last
    wait, which puts no output on the exception; for a run with a cancel recorded, whose
    group the timeout path still kills (read in the same hold of the lock as ``poll()``,
    which sets ``returncode``: that stands the cancel's escalation down, and after it the
    group cannot be found from *proc*); and on Windows, where ``communicate()`` reads
    from threads of its own and puts no output on the exception.
    """
    pipes = tuple(p for p in (proc.stdout, proc.stderr) if p is not None and not p.closed)
    if not pipes or not platform_compat.IS_POSIX:
        return None
    with _PROCS_LOCK:
        if job_id in _CANCELLED_PROC_JOBS or proc.poll() is None:
            return None
    raw = (
        (timed_out.stdout or b"") + _read_what_it_holds(proc.stdout),
        (timed_out.stderr or b"") + _read_what_it_holds(proc.stderr),
    )
    pipes = tuple(p for p in pipes if not p.closed)
    if proc.stdin is not None:
        # A payload the child left unread; ``communicate()`` closes it only once written.
        try:
            proc.stdin.close()
        except OSError:
            pass
    if not pipes:
        return _read_so_far(proc.stdout, raw[0]), _read_so_far(proc.stderr, raw[1])
    closed = f"closed ({MAX_HELD_READS} runs hold theirs)"
    with _PROCS_LOCK:
        held = len(_HELD_PIPES) < MAX_HELD_READS
        if held:
            _HELD_PIPES.add(pipes)
    if held:
        try:
            threading.Thread(
                target=_drop_until_closed, args=(pipes,), name=f"cron-held-{job_id}", daemon=True
            ).start()
        except RuntimeError:
            # No thread to start (the gateway's thread limit): give the slot back.
            with _PROCS_LOCK:
                _HELD_PIPES.discard(pipes)
            held, closed = False, "closed (no thread could start to read them)"
    if not held:
        _close_pipes(*pipes)
    logger.warning(
        "Cron %s: its child exited, but a process it started still held its output at the "
        "%ss timeout; that process is left running, and its pipes are %s",
        job_id,
        timed_out.timeout,
        "read until it closes them" if held else closed,
    )
    # Decoded once the pipes are handed off, so a decode cannot skip the handoff.
    return _read_so_far(proc.stdout, raw[0]), _read_so_far(proc.stderr, raw[1])


def _read_what_it_holds(pipe: Any) -> bytes:
    """What *pipe* holds, read without waiting; it is closed if its end of file is reached.

    Stops at ``_MAX_TAIL_READ``, so a process writing to it without pause cannot keep
    the run reading. The poll selector opens no descriptor, so a full descriptor table
    cannot fail the read.
    """
    read = bytearray()
    if pipe is None or pipe.closed:
        return bytes(read)
    with selectors.PollSelector() as selector:
        selector.register(pipe, selectors.EVENT_READ)
        while len(read) < _MAX_TAIL_READ and selector.select(0):
            chunk = os.read(pipe.fileno(), 64 * 1024)
            if not chunk:
                selector.unregister(pipe)
                _close_pipes(pipe)
                break
            read += chunk
    return bytes(read)


def _read_so_far(pipe: Any, raw: bytes) -> Any:
    """*raw*, what was read from *pipe* at the timeout, as ``communicate()`` hands output back.

    A text pipe's bytes are decoded and their newlines translated as ``communicate()``
    does at the end; a character cut in two at the end of *raw* is left out. A byte
    the encoding cannot decode reads as U+FFFD, so it cannot lose the run's result.
    """
    encoding = getattr(pipe, "encoding", None)
    if encoding is None:
        return raw
    text = codecs.getincrementaldecoder(encoding)("replace").decode(raw)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _drop_until_closed(pipes: tuple[Any, ...]) -> None:
    """Read and drop *pipes* until whatever holds them closes them, then close them."""
    try:
        with selectors.PollSelector() as selector:
            for pipe in pipes:
                selector.register(pipe, selectors.EVENT_READ)
            while selector.get_map():
                for key, _ in selector.select():
                    if not os.read(key.fd, 64 * 1024):
                        selector.unregister(key.fileobj)
    except (OSError, ValueError):
        pass  # a read that failed, or a pipe closed under it: both are closed below
    finally:
        _close_pipes(*pipes)
        with _PROCS_LOCK:
            _HELD_PIPES.discard(pipes)


#: The script launcher's marks, in the order it takes them (``run_script_sandboxed``).
_RUN_MARKS = ("imports", "boot", "ready", "body")


def _log_run_timings(job_id: str, total: float, marks: Any) -> None:
    """Log how long each part of a script cron's run took.

    ``marks`` is what the launcher sent with its status: the seconds after it
    started its clock at each of ``_RUN_MARKS``. The child wrote it, so anything
    but a float for every mark logs nothing. ``total`` is the parent's own time
    from the spawn until the child's exit was read; what it holds past the last
    mark is the process start (a retried spawn, the cgroup scope and sandbox
    wrappers, the interpreter, the launcher's first stdlib imports) and, after
    the body, the closing persistence probe and the exit.
    """
    if not isinstance(marks, dict) or any(type(marks.get(n)) is not float for n in _RUN_MARKS):
        return
    points = [marks[name] for name in _RUN_MARKS]
    imports, boot, setup, body = (b - a for a, b in zip((0.0, *points), points))
    logger.info(
        "Cron script %s child process ran %.2fs: process start and exit %.2fs, imports %.2fs, "
        "config load and platform boot %.2fs, script setup %.2fs, script body %.2fs",
        job_id,
        total,
        total - points[-1],
        imports,
        boot,
        setup,
        body,
    )


#: The key a run's result carries when its launch was refused by a config save landing
#: under its pin (``sandbox.refused_by_config_save``). :func:`_once_more_after_a_config_save`
#: takes it off before anyone else sees the result.
_CONFIG_SAVE_REFUSED = "_config_save_refused"


def _once_more_after_a_config_save(run: Callable[_P, dict]) -> Callable[_P, dict]:
    """*run*, started over once when its launch was refused by a config save under its pin.

    A ``config.json`` save by another process (``kirocrew config set`` in a terminal)
    that lands between a launch's pre-spawn pass and the launcher's pin refuses that
    launch before anything in it runs. Running *run* again takes a fresh pass and launch,
    which pin whatever the name holds then, exactly as a run started a moment later
    would. A second refusal is the run's answer.
    """

    @functools.wraps(run)
    def _run(*args: _P.args, **kwargs: _P.kwargs) -> dict:
        result = run(*args, **kwargs)
        if result.pop(_CONFIG_SAVE_REFUSED, False):
            logger.info(
                "Cron run's launch was refused by a config save under its sandbox pin; "
                "running it once more"
            )
            result = run(*args, **kwargs)
            result.pop(_CONFIG_SAVE_REFUSED, None)
        return result

    return _run


def _run_sandboxed_once_more_after_a_config_save(
    argv: list[str], mode: str, env: dict[str, str], timeout: float, again: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run the short fixed child *argv* to completion in the sandbox at *mode*.

    Its output is captured as UTF-8 text. It gets a real cron run's fork-bomb / RSS
    ceilings (``cgroup_scope_argv``, and ``run_limited`` after exec). A launch that
    ``sandbox.refused_by_config_save`` says another process's config save refused under
    its pin is built and run once more with its own pass and pin, as
    :func:`_once_more_after_a_config_save` does for a run. With *again* False that
    refusal is the answer.
    """
    seen = published_config_files()
    wrapped, launcher = wrap_argv(argv, mode=mode)
    child_env = dict(env)
    mark: int | None = None
    try:
        mark, fds = launch_refused_pipe(child_env, launcher)
        try:
            proc = run_limited(
                cgroup_scope_argv(wrapped),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=timeout,
                env=child_env,
                pass_fds=fds,
            )
        finally:
            for fd in fds:
                os.close(fd)
        refused = proc.returncode != 0 and refused_by_config_save(proc.stderr, seen, mark)
    finally:
        if mark is not None:
            os.close(mark)
        if launcher:
            try:
                os.unlink(launcher)
            except OSError:
                pass
    if refused and again:
        return _run_sandboxed_once_more_after_a_config_save(argv, mode, env, timeout, False)
    return proc
