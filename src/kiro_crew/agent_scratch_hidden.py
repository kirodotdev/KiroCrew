"""Live processes the scratch sweep cannot read, and the trees one of them may use.

``agent_scratch_users.scratch_users`` names a tree's user from its working directory,
open descriptors and environment. A process that is not dumpable
(``prctl(PR_SET_DUMPABLE, 0)``, file capabilities, a setuid program) refuses all three,
so which tree it uses cannot be told. Apart from that module because only the sweep needs
this, and every chat's helper server loads that one. Linux only.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterable
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.agent_scratch import OWNER_FILENAME
from kiro_crew.platform_compat_ancestry import process_ancestry

#: How far the wall clock may have been stepped between a tree's creation and a
#: process's start before :func:`possible_user` would order the two wrongly. A day
#: covers a hardware clock kept in local time.
_CLOCK_SLACK_SECONDS = 24 * 3600.0
#: The same between an owner record and a boot: shorter, so that a machine switched off
#: overnight still tells yesterday's trees from today's.
_BOOT_SLACK_SECONDS = 3600.0


def possible_user(hidden: Iterable[tuple[int, float | None]], tree: Path) -> int | None:
    """The oldest of *hidden* that can have been started in *tree*, or None.

    One that started before *tree* was created, like an ``ssh-agent`` from login,
    was not. None was when the owner record, which each start in *tree* writes, is older
    than pid 1: nothing outlives a reboot. A date that cannot be read rules nothing out.

    shortcut: a process older than *tree* that moved into it by itself is not
    named; upgrade if the kernel ever lets this user read where it is.
    """
    global _booted
    booted = started_at(1, Path("/proc"))  # None, when it cannot be read now, rules out nothing
    if booted is not None:
        _booted = booted = min(booted, booted if _booted is None else _booted)
    try:
        recorded = os.lstat(tree / OWNER_FILENAME).st_mtime
        if booted is not None and recorded + _BOOT_SLACK_SECONDS < booted:
            return None
    except OSError:
        pass  # no record to date: only the process's own start can rule it out
    try:
        created = platform_compat.birth_time(os.lstat(tree), path=str(tree))
    except OSError:
        created = None
    for pid, started in sorted(hidden, key=lambda item: (item[1] or 0.0, item[0])):
        if created is None or started is None or started + _CLOCK_SLACK_SECONDS >= created:
            return pid
    return None


def still_hidden(pid: int, started: str | None) -> bool:
    """Whether *pid* is still the process with start id *started*, and cannot be read."""
    return (
        started is not None
        and platform_compat.get_process_start_id(pid) == started
        and platform_compat.IS_LINUX
        and refuses_reads(f"/proc/{pid}", pid, Path("/proc"))
    )


def refuses_reads(entry: str, pid: int, proc_root: Path) -> bool:
    """Whether the links of the live process *pid* at *entry* cannot be read."""
    try:
        os.readlink(os.path.join(entry, "cwd"))
        return False
    except OSError as exc:
        denied = isinstance(exc, PermissionError)
    # The links go with the main thread, which can end before the others: only a count
    # of one says that none is left.
    if platform_compat.read_proc_status_int(pid, "Threads", proc_root=proc_root) != 1:
        return True
    stat = platform_compat.read_proc_stat(pid, proc_root=proc_root)
    exited = stat is not None and stat.state in platform_compat._LINUX_EXITED_STATES
    return denied and not exited


def is_ours(pid: int, proc_root: Path) -> bool:
    """Whether *pid* runs as this user, or was started by it through a setuid program."""
    try:
        effective = os.stat(proc_root / str(pid)).st_uid
    except OSError:
        return False  # it has exited
    real = platform_compat.read_proc_status_int(pid, "Uid", proc_root=proc_root)
    return platform_compat.effective_uid() in (effective, real)


def adopters() -> tuple[frozenset[int], frozenset[int]]:
    """The processes that adopt orphans, and those above this one, which may have asked to.

    The first are pid 1 and this user's ``systemd``. This process is in neither: it does
    not ask, so its children are the servers it started."""
    from kiro_crew.session_pid_orphan_scan import _accepted_subreaper_pids

    try:
        above = process_ancestry(os.getpid())[1:]
    except OSError:
        above = []  # a parent ended while it was read
    return frozenset(_accepted_subreaper_pids()), frozenset(above)


def is_orphan(pid: int, adopting: tuple[frozenset[int], frozenset[int]], proc_root: Path) -> bool:
    """Whether the hidden process *pid* has outlived what started it (:func:`adopters`).

    Its parent, past hidden ones of this user, is then gone or a process that adopts
    orphans. Any other parent is alive and answers for it: an ``sshd`` connection, a
    running agent, a shell with ``sudo`` in it. One that works in a tree is its user.

    The init of another pid namespace adopts too. A process above this one only may: it
    did when the two are in different sessions, since a runtime leads a session of its
    own, while a shell shares its session with what it runs.
    """
    known, above = adopting
    if pid in above:
        return False  # it runs this process, so no dead runtime started it
    seen = {pid}
    while True:
        stat = platform_compat.read_proc_stat(pid, proc_root=proc_root)
        if stat is None or not stat.ppid or stat.ppid in known or stat.ppid in seen:
            return True
        pid = stat.ppid
        seen.add(pid)
        parent = platform_compat.read_proc_stat(pid, proc_root=proc_root)
        if parent is None or _is_namespace_init(pid, proc_root):
            return True
        if pid in above:
            return parent.session != stat.session
        if not (
            refuses_reads(str(proc_root / str(pid)), pid, proc_root) and is_ours(pid, proc_root)
        ):
            return platform_compat.read_proc_stat(pid, proc_root=proc_root) is None


def _is_namespace_init(pid: int, proc_root: Path) -> bool:
    """Whether *pid* is pid 1 in its own pid namespace, which adopts that one's orphans."""
    try:
        lines = (proc_root / str(pid) / "status").read_bytes().split(b"\n")
    except OSError:
        return False
    return any(line.startswith(b"NSpid:") and line.split()[-1] == b"1" for line in lines)


def started_at(pid: int, proc_root: Path) -> float | None:
    """When *pid* started, on the wall clock, or None when that cannot be read."""
    stat = platform_compat.read_proc_stat(pid, proc_root=proc_root)
    if stat is None or stat.start_ticks is None:
        return None
    age = platform_compat.process_age_secs(stat.start_ticks)
    return None if age is None else time.time() - age


#: The earliest boot time read since this process's first sweep, which imports this. A
#: paused virtual machine, or a clock set forward, makes a later reading too late.
_booted = started_at(1, Path("/proc"))
