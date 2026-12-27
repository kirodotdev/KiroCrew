"""What a detached host job leaves in its process group, and how the job and a stop end it.

One of the host job's files (``host_pod_scripts.JOB_FILES``), so it imports only the
standard library. Its functions take the job module (``host_pod_job``) as ``j``, as
``host_pod_job_probe`` does. :func:`down_pod` is the job's ``down``.

A detached job leads a session and a process group of its own (``launch``), and every
command it starts inherits :data:`MARK_ENV`, a value ``launch`` draws and keeps in the
job's record. A command can outlive the job: a timeout ends only the command it ran, not
the children that command started, and a job killed outright cleans nothing up. The
job ends what is left of its group when it exits (:func:`end_own_group`). A stop of a job
whose leader is gone ends what is still in its group (:func:`left_over`), but only when
a member carries the job's mark. POSIX never gives a group's id to a new process while
the group has a member, but once the group is empty the id can go to another program.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from typing import Any

#: The variable every process of a detached job carries, valued as the job's record says.
MARK_ENV = "KCHP_JOB"
#: The lock of the launches of one pod's answer jobs (:func:`answers_lock`).
ANSWERS_LEAF = "pod-%s.answers.lock"


def answers_lock(j: Any, name: str, deadline: float, verb: str) -> Any:
    """Hold the launch of pod *name*'s answer jobs, waiting until *deadline* (else
    ``<verb>_failed``): two reads never launch one port's job at once, and a ``down``
    holds it while it stops them and removes the pod's folder."""
    return j.file_lock(ANSWERS_LEAF % name, lambda: j._until(deadline, verb))


def members(j: Any, pgid: int) -> "list | None":
    """The pids of process group *pgid*, zombies left out, or ``None`` when they cannot be listed."""
    if os.path.isdir("/proc/self"):
        found = []
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                with open("/proc/%s/stat" % entry, encoding="ascii", errors="replace") as fh:
                    fields = fh.read().rsplit(")", 1)[1].split()
            except (OSError, IndexError):
                continue  # it ended while the list was read
            if len(fields) > 2 and fields[2] == str(pgid) and fields[0] not in ("Z", "X"):
                found.append(int(entry))
        return found
    done = _ps(j, ["-A", "-o", "pid=", "-o", "pgid=", "-o", "stat="])
    if done is None:
        return None
    rows = [line.split() for line in done.splitlines()]
    return [
        int(row[0]) for row in rows if len(row) > 2 and row[1] == str(pgid) and row[2][:1] != "Z"
    ]


def carries(j: Any, pid: int, mark: str) -> "bool | None":
    """Whether process *pid* runs with the job's *mark*; ``None`` when that cannot be read."""
    want = "%s=%s" % (MARK_ENV, mark)
    if os.path.isdir("/proc/self"):
        try:
            with open("/proc/%d/environ" % pid, "rb") as fh:
                return want.encode("ascii") in fh.read().split(b"\0")
        except FileNotFoundError:
            return False
        except OSError:
            return None
    done = _ps(j, ["-E", "-ww", "-o", "command=", "-p", str(int(pid))])
    return None if done is None else want in done.split()


def _ps(j: Any, args: list) -> "str | None":
    """``ps``'s output for *args* from :data:`host_pod_job._PS_PATHS`, or ``None`` when it failed."""
    ps = next((path for path in j._PS_PATHS if os.access(path, os.X_OK)), "")
    if not ps:
        return None
    try:
        done = subprocess.run(
            [ps, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            # Outside this job's group, so a listing of the group never counts itself.
            start_new_session=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0 and (done.stdout.strip() or done.stderr.strip()):
        return None
    return done.stdout


def left_over(j: Any, unit_name: str, name: str) -> int:
    """The group id of the detached job *unit_name* while processes of it outlive its
    leader, else 0. Raises ``status_failed`` when the group's members cannot be read."""
    record = j.read_json(j._files(unit_name, name)[0])
    pgid, mark = record.get("pid"), record.get("mark")
    if not isinstance(pgid, int) or pgid <= 1 or not isinstance(mark, str) or not mark:
        return 0  # a record of no job, or of one that started nothing with a mark
    found = members(j, pgid)
    if found is None:
        raise j.JobError("status_failed", "cannot list the processes the job %s left" % unit_name)
    for pid in found:
        ours = carries(j, pid, mark)
        if ours is None:
            raise j.JobError("status_failed", "cannot tell whether process %d is the job's" % pid)
        if ours:
            return pgid
    return 0


def stop_group(j: Any, unit_name: str, name: str, if_active: bool) -> None:
    """``host_pod_job.stop_job`` of the detached job *unit_name*: its whole group.

    The stop waits for the whole group, not the job alone: a command that outlives the job
    gets the group's ``SIGKILL``. The group keeps the job's number while it has a member,
    so no later process is signalled by it, and a group whose leader is gone is signalled
    only while a member carries the job's mark (:func:`left_over`). With *if_active* (a
    ``down``) a group still there after the ``SIGKILL`` wait is ``down_failed``.
    """
    pid = j._detached_pid(unit_name, name) or left_over(j, unit_name, name)
    if not pid:
        return
    for sig, wait in ((signal.SIGTERM, j.STOP_SECS), (signal.SIGKILL, 2)):
        if not j._signal_group(pid, sig):
            return
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            # Gone, or only a zombie the host has yet to reap is left.
            left = members(j, pid)
            if left == [] or (left is None and not j._signal_group(pid, 0)):
                return
            time.sleep(0.2)
    if if_active:
        raise j.JobError("down_failed", "the job %s still runs after SIGKILL" % unit_name)


def answer_units(j: Any, name: str) -> list:
    """The answer jobs of pod *name* its folder records: a read's phase or its job's record."""
    try:
        leaves = os.listdir(j.pod_dir(name))
    except OSError:
        return []
    shape = re.compile(r"(?:kchp-%s\.)?answer-([0-9]{1,5})(?:\.proc)?\.json\Z" % re.escape(name))
    ports = {m.group(1) for m in map(shape.match, leaves) if m}
    return [j.answer_unit(name, port) for port in sorted(ports)]


def _forget_worktree(j: Any, git: str, repo: str, tree: str, deadline: float) -> None:
    """Drop *repo*'s registration of *tree*, whose folder is gone, and no other one.

    Removed by path: git's sweep of every registration would also drop one whose folder
    this process merely cannot see. A clone that never held *tree* says so (the job's git
    runs with ``LC_ALL=C``), and that is done too. ``--force`` twice drops a registration
    that is still locked, as one a killed ``worktree add`` leaves. A folder still at *tree*
    is no worktree of the job's (``down_pod`` moved any that was), so it and whatever names
    it are left alone, as git's own sweep leaves a registration whose folder is there.
    """
    if os.path.lexists(tree):
        return
    argv = [git, "-C", repo, "worktree", "remove", "--force", "--force", tree]
    done = j.run(argv, timeout=j._until(deadline, "down"))
    if done.returncode != 0 and "is not a working tree" not in done.stderr:
        raise j.JobError("down_failed", done.stderr[-j.TAIL :], quoted=True)


def remove(j: Any, path: str, deadline: float) -> None:
    """Remove *path* within a ``down``'s seconds, or ``down_failed`` while it is still there.

    ``rm`` runs as a command of its own, so a tree of many files (a provisioned checkout)
    takes at most the seconds left; a host without ``/bin/rm`` removes it here.
    """
    if not j.absent(path) and os.access("/bin/rm", os.X_OK):
        try:
            argv, quiet = ["/bin/rm", "-rf", "--", path], subprocess.DEVNULL
            subprocess.run(
                argv, stdin=quiet, stdout=quiet, stderr=quiet, timeout=j._until(deadline, "down")
            )
        except subprocess.TimeoutExpired:
            pass  # still there: refused below
    elif not j.absent(path):
        shutil.rmtree(path, ignore_errors=True)
    if not j.absent(path):
        raise j.JobError("down_failed", "%s could not be removed" % os.path.basename(path))


def roll_back(j: Any, name: str) -> None:
    """Stop the pod that a ``pod up`` this job killed may have started.

    A ``pod up`` ended by its timeout or by the job's own stop gets ``SIGKILL``, so its own
    rollback of a pod it started never runs. The pod pinned to this job's worktree is this
    up's: a rebuild stopped the one before it, and ``stop_own`` stops no other.
    """
    bin_ = j.stopping_bin(name)
    if bin_:
        try:
            j.stop_own(bin_, name, 60)
        except j.JobError:
            pass  # the job's own failure is what it reports


def end_own_group(j: Any) -> None:
    """End every other process of this detached job's group as the job exits.

    Run last, once the job's exit is recorded (``_ended``): ``SIGTERM`` to the group, which
    this process ignores, then ``SIGKILL`` to the group, this process included, when a
    member is still there after :data:`host_pod_job.STOP_SECS`. A process that does not
    lead its own group (a ``start``, a test) ends nothing.
    """
    me = os.getpid()
    if not os.environ.get(j.UNIT_ENV) or os.getpgrp() != me:
        return
    if members(j, me) == [me]:
        return
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    j._signal_group(me, signal.SIGTERM)  # the job's one group signal
    deadline = time.monotonic() + j.STOP_SECS
    while time.monotonic() < deadline:
        if members(j, me) == [me]:
            return
        time.sleep(0.2)
    for stream in (sys.stdout, sys.stderr):
        stream.flush()
    j._signal_group(me, signal.SIGKILL)


def down_pod(j: Any, name: str, deadline: float) -> dict:
    """The job's ``down`` with the pod's name held: stop the pod's jobs and the pod, then
    remove its worktree, ref and folder, each step seen done."""
    j.check_owner(name)
    # Recorded before anything stops: a ``start`` sent before this ``down`` and delivered
    # after it is refused, even when this ``down`` fails later.
    j.fence(name)
    for each in (j.unit(name), j.token_unit(name)):
        j.stop_job(each, name, if_active=True)
        j.reset_job(each, name)
    # The checkout-guarded stop runs even when the worktree is gone: the pod CLI then
    # compares the pin with the path, so a pod still pinned to this job's (removed)
    # checkout is stopped, not left running while its name is released. A job whose
    # record says no ``pod up`` ran has no pod to stop (``j.stopping_bin``).
    result = {"outcome": "stopped"}
    try:
        bin_ = j.stopping_bin(name)
    except j.JobError:
        # No driver, and nothing of the name: its ``start`` never came (the connection failed
        # first), or its folder was deleted by hand. The name goes, but no stop is claimed.
        # The record stands for the folder, since a read of the pod makes one, and a
        # ``start`` writes it before it launches. The pod's own pin (its env file) counts too.
        if not j.nothing_of(name):
            raise
        bin_, result = "", {"outcome": j.NOTHING_FOUND}
    stopping = min(300.0, j._until(deadline, "down"))
    if bin_:
        try:
            result = j.stop_own(bin_, name, stopping)
        except j.PinnedElsewhere:
            # The owner's own pod of that name: this job's first ``pod up`` was refused, so
            # nothing of it runs. Its worktree and folder go, and that pod stays.
            result = {"outcome": "stopped"}
    git = j.job_env.which("git", j.ROOT) or "git"
    tree = os.path.join(j.ROOT, "wt", name)
    # Every step has what is left of the down's seconds, and each must be seen done: a
    # down that left the worktree, the pod's ref or its folder keeps the name.
    with j.repo_lock(deadline, "down"), j.answers_lock(name, deadline, "down"):
        for each in answer_units(j, name):  # none starts while this is held
            j.stop_job(each, name, if_active=True)
        # Only a worktree of the job's own clones is removed (``j.job_env.worktree_clone``). It
        # leaves its place in one step: a removal cut short then never leaves a folder there
        # that a later verb cannot tell is the job's.
        leaving = os.path.join(j.pod_dir(name), j.LEAVING_LEAF)
        remove(j, leaving, deadline)
        if os.path.isdir(tree) and j.job_env.worktree_clone(j.ROOT, tree):
            try:
                os.makedirs(j.pod_dir(name), exist_ok=True)
                os.replace(tree, leaving)  # rename-ok: runs on the attached host, stdlib only
            except OSError as exc:
                raise j.JobError("down_failed", "the worktree: %s" % exc.strerror) from None
            remove(j, leaving, deadline)
        for repo in j.job_env.clones(j.ROOT):
            _forget_worktree(j, git, repo, tree, deadline)
            drop = [git, "-C", repo, "update-ref", "-d", j.IN_REF + name]
            j.must(drop, "down_failed", timeout=j._until(deadline, "down"))
        remove(j, j.pod_dir(name), deadline)
    for leaf in (j.LOCK_LEAF, ANSWERS_LEAF):
        with contextlib.suppress(OSError):  # still held: `file_lock` minds one that waits for it
            os.remove(os.path.join(j.ROOT, leaf % name))
    return {"outcome": result.get("outcome", ""), "error": result.get("error", "") or ""}


__all__ = [
    "ANSWERS_LEAF",
    "MARK_ENV",
    "answers_lock",
    "answer_units",
    "carries",
    "down_pod",
    "end_own_group",
    "left_over",
    "members",
    "remove",
    "roll_back",
    "stop_group",
]
