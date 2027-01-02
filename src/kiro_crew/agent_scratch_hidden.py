"""Live processes the scratch sweep cannot read, and the trees one of them may use.

``agent_scratch_users.scratch_users`` names a tree's user from its working directory,
open descriptors and environment. A process that is not dumpable
(``prctl(PR_SET_DUMPABLE, 0)``, file capabilities, a setuid program) refuses all three,
so which tree it uses cannot be told. Apart from that module because only the sweep needs
this, and every chat's helper server loads that one. Linux only.

A ``/proc`` mounted with ``hidepid=2`` or ``hidepid=ptraceable`` leaves such a process
out of the listing altogether. :func:`leaves_ours_out` tells when it does that to this
user's own processes, and :data:`UNLISTED` then stands for the one it may leave out.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Iterable
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.agent_scratch import OWNER_FILENAME
from kiro_crew.platform_compat_ancestry import process_ancestry
from kiro_crew.platform_compat_identity import _maps_every_uid

#: The pid that stands for a process ``/proc`` does not list: no process has it.
UNLISTED = 0
#: ``CAP_SYS_PTRACE``, as a bit of ``CapEff`` in ``/proc/self/status``.
_CAP_SYS_PTRACE = 1 << 19

#: How far the wall clock may have been stepped between a tree's creation and a
#: process's start before :func:`possible_user` would order the two wrongly. A day
#: covers a hardware clock kept in local time.
_CLOCK_SLACK_SECONDS = 24 * 3600.0
#: How much older than pid 1 an owner record from an earlier boot is at least. Shorter, so
#: that a machine switched off overnight still tells yesterday's trees from today's.
_BOOT_SLACK_SECONDS = 3600.0
#: The extended attribute of an owner record that says which boot it was written in.
_BOOT_ATTRIBUTE = "user.kirocrew.boot"


def leaves_ours_out(proc_root: Path) -> bool:
    """Whether the ``/proc`` at *proc_root* leaves out this user's not dumpable processes.

    The kernel's own rule (``has_pid_permissions`` in ``fs/proc/base.c``): with ``hidepid=2``
    a process is listed for a member of the mount's ``gid=`` group (group 0 when it names
    none) and for whoever may ptrace it, and with ``hidepid=ptraceable`` only for the
    latter. ``CAP_SYS_PTRACE``, which root has, may ptrace a process that is not dumpable;
    this user alone may not. No other mount option leaves a process out. What cannot be
    read counts as leaving them out. So does a user namespace: its capabilities do not reach
    a process left outside it, and the mount names the group by its number on the host.
    """
    own = proc_root / "self"
    try:
        hidepid, group = _hidepid(os.fsdecode((own / "mountinfo").read_bytes()), str(proc_root))
        if hidepid not in ("2", "invisible", "4", "ptraceable"):
            return False
        if not _maps_every_uid((own / "gid_map").read_bytes()):
            return True
        status = (own / "status").read_bytes().split(b"\n")
        held = next(line for line in status if line.startswith(b"CapEff:"))
        if int(held.split()[1], 16) & _CAP_SYS_PTRACE:
            return False
    except (OSError, ValueError, StopIteration):
        return True
    return hidepid in ("4", "ptraceable") or group not in {os.getegid(), *os.getgroups()}


def _hidepid(mountinfo: str, mount_point: str) -> tuple[str, int]:
    """The ``hidepid=`` and ``gid=`` of the ``proc`` mount on top at *mount_point*.

    Raises ValueError when the table names no such mount: what it hides is then unknown.
    """
    mount_point = mount_point.replace(" ", r"\040")  # as the table spells a space
    found: tuple[str, int] | None = None
    for line in mountinfo.split("\n"):
        fields, _sep, tail = line.partition(" - ")
        place, source = fields.split(" "), tail.split(" ")
        if len(place) < 5 or place[4] != mount_point or len(source) < 3 or source[0] != "proc":
            continue
        options = dict(option.partition("=")[::2] for option in source[2].split(","))
        found = options.get("hidepid", "0"), int(options.get("gid", "0"))
    if found is None:
        raise ValueError(f"no proc mount at {mount_point}")
    return found


def possible_user(hidden: Iterable[tuple[int, float | None]], tree: Path) -> int | None:
    """The oldest of *hidden* that can have been started in *tree*, or None.

    One that started before *tree* was created, like an ``ssh-agent`` from login,
    was not. None was when the owner record, which each start in *tree* writes, is from
    another boot (:func:`_from_an_earlier_boot`): nothing outlives a reboot. A date that
    cannot be read rules nothing out.

    shortcut: a process older than *tree* that moved into it by itself is not
    named; upgrade if the kernel ever lets this user read where it is.
    """
    if _from_an_earlier_boot(tree / OWNER_FILENAME):
        return None
    try:
        created = platform_compat.birth_time(os.lstat(tree), path=str(tree))
    except OSError:
        created = None
    for pid, started in sorted(hidden, key=lambda item: (item[1] or 0.0, item[0])):
        if created is None or started is None or started + _CLOCK_SLACK_SECONDS >= created:
            return pid
    return None


def note_boot(record: Path) -> None:
    """Note on the owner record *record*, just written, which boot this is.

    An attribute, since a reader of the record takes each word in it for a pid. It goes
    with the file, so no later record keeps it. Best effort: a record without one is
    from an unknown boot.
    """
    if sys.platform == "linux" and (boot := platform_compat.process_incarnation_id(1)):
        try:
            os.setxattr(record, _BOOT_ATTRIBUTE, boot.encode(), follow_symlinks=False)
        except OSError:
            pass  # a filesystem that stores none


def _from_an_earlier_boot(record: Path) -> bool:
    """Whether the processes of when *record* was written are all gone.

    They are when it notes another boot, or another pid 1 as in a container that was
    started again, and is over an hour older than this pid 1. The note rules out a clock
    that was set forward since; the age, a container that runs beside this one and wrote
    it lately. What cannot be read, as on a record from before :func:`note_boot`, says no.
    """
    if sys.platform != "linux":
        return False
    boot, booted = platform_compat.process_incarnation_id(1), started_at(1, Path("/proc"))
    if boot is None or booted is None:
        return False
    try:
        noted = os.getxattr(record, _BOOT_ATTRIBUTE, follow_symlinks=False)
        written = os.lstat(record).st_mtime
    except OSError:
        return False
    return noted != boot.encode() and written + _BOOT_SLACK_SECONDS < booted


def still_hidden(pid: int, started: str | None) -> bool:
    """Whether *pid* is still the process with start id *started*, and cannot be read.

    For :data:`UNLISTED`, whether there may still be such a process."""
    if pid == UNLISTED:
        return leaves_ours_out(Path("/proc"))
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

    The init of another pid namespace adopts too. A process above this one only may, and
    so may one named in :func:`_is_named_adopter`: it did when the two are in different
    sessions, since a runtime leads a session of its own, while a shell shares its session
    with what it runs. Any other parent did when the process is in a session that neither
    of them leads or shares: a process is born in its parent's, and can only leave it for
    one of its own.

    shortcut: a process that leads its own session under any other live parent is taken as
    started by it; upgrade if ``/proc`` ever shows which processes are subreapers.
    """
    known, above = adopting
    if pid in above:
        return False  # it runs this process, so no dead runtime started it
    seen = {pid}
    while True:
        stat = platform_compat.read_proc_stat(pid, proc_root=proc_root)
        if stat is None or not stat.ppid or stat.ppid in known or stat.ppid in seen:
            return True
        child, pid = pid, stat.ppid
        seen.add(pid)
        parent = platform_compat.read_proc_stat(pid, proc_root=proc_root)
        if parent is None or _is_namespace_init(pid, proc_root):
            return True
        apart = parent.session != stat.session
        if pid in above:
            return apart
        if apart and _is_named_adopter(pid, proc_root):
            return True
        if apart and None not in (parent.session, stat.session) and stat.session != child:
            return True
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


def _is_named_adopter(pid: int, proc_root: Path) -> bool:
    """Whether *pid* is ``tini``, or the relay that WSL runs each session under.

    Both may have asked to adopt orphans, and ``/proc`` does not show who did."""
    try:
        comm = (proc_root / str(pid) / "comm").read_bytes().strip()
    except OSError:
        return False
    return comm == b"tini" or comm.startswith(b"Relay(")


def started_at(pid: int, proc_root: Path) -> float | None:
    """When *pid* started, on the wall clock, or None when that cannot be read."""
    stat = platform_compat.read_proc_stat(pid, proc_root=proc_root)
    if stat is None or stat.start_ticks is None:
        return None
    age = platform_compat.process_age_secs(stat.start_ticks)
    return None if age is None else time.time() - age
