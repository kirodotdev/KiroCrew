"""Read the kernel's OOM kills as they happen, for the memory guard's notices.

When the kernel's out-of-memory killer ends a tool process, the agent sees its
command die with SIGKILL and nothing tells the chat or the conductor why
(rfc-host-memory-guard.md §4.4, kernel kills). Two sources, best first:

* ``/dev/kmsg``, opened non-blocking and moved to its end on open, so only kills
  after the gateway started are read. Each ``Killed process <pid> (<comm>)`` record
  names the victim (a host-wide kill and a memory-cgroup kill print the same
  record). Readable only where ``kernel.dmesg_restrict`` is 0 or the user may read
  the kernel log.
* ``/proc/vmstat`` ``oom_kill``, the kernel's count of OOM kills (Linux 4.13+),
  readable by anyone. It names no victim, so a rise is handed on as a count.

Linux only; every read fails open to "no kills seen". Blocking reads of a few
procfs records: call it from a worker thread, never the loop.
"""

from __future__ import annotations

import errno
import logging
import os
import re
from dataclasses import dataclass

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

KMSG_PATH = "/dev/kmsg"
VMSTAT_PATH = "/proc/vmstat"
#: Records read per call at most, so a log flood cannot hold the probe thread.
MAX_RECORDS_PER_READ = 512
_RECORD_BYTES = 8192

_KILLED = re.compile(rb"Killed process (\d+) \(([^)]{0,64})\).*?anon-rss:(\d+)kB")


@dataclass(frozen=True)
class OomKill:
    """One victim the kernel log names."""

    pid: int
    #: The victim's ``comm``: its executable's name, cut by the kernel to 15 bytes.
    comm: str
    anon_rss_mb: int
    #: A memory cgroup's limit was reached, not the host's memory.
    memcg: bool = False


def parse_record(record: bytes) -> OomKill | None:
    """The victim one ``/dev/kmsg`` record names, or None."""
    _prefix, sep, message = record.partition(b";")
    match = _KILLED.search(message if sep else record)
    if match is None:
        return None
    comm = match.group(2).decode("ascii", errors="replace")
    memcg = (message if sep else record).lstrip().startswith(b"Memory cgroup out of memory")
    return OomKill(int(match.group(1)), comm, int(match.group(3)) // 1024, memcg)


def read_vmstat_oom_kills(path: str = VMSTAT_PATH) -> int | None:
    """The kernel's ``oom_kill`` count, or None when it cannot be read."""
    try:
        with open(path, encoding="ascii") as handle:
            for line in handle:
                if line.startswith("oom_kill "):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


class KernelOomLog:
    """Kills since the last :meth:`read_new`; the first call sets the baselines."""

    def __init__(self, *, kmsg_path: str = KMSG_PATH, vmstat_path: str = VMSTAT_PATH) -> None:
        self._kmsg_path = kmsg_path
        self._vmstat_path = vmstat_path
        self._fd: int | None = None
        self._opened = False
        self._count: int | None = None

    def _open(self) -> None:
        self._opened = True
        if not platform_compat.IS_LINUX:
            return
        try:
            fd = os.open(self._kmsg_path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError:
            return
        try:
            os.lseek(fd, 0, os.SEEK_END)
        except OSError:
            os.close(fd)
            return
        self._fd = fd

    def _read_kmsg(self) -> list[OomKill]:
        kills: list[OomKill] = []
        fd = self._fd
        if fd is None:
            return kills
        for _ in range(MAX_RECORDS_PER_READ):
            try:
                record = os.read(fd, _RECORD_BYTES)
            except BlockingIOError:
                break
            except OSError as exc:
                if exc.errno == errno.EPIPE:
                    continue  # older records were overwritten; reading goes on
                logger.debug("kernel log read failed; falling back to the kill count")
                os.close(fd)
                self._fd = None
                break
            if not record:
                break
            kill = parse_record(record)
            if kill is not None:
                kills.append(kill)
        return kills

    def read_new(self) -> tuple[list[OomKill], int]:
        """``(named victims, kills the log could not name)`` since the last call."""
        if not self._opened:
            self._open()
        kills = self._read_kmsg()
        count = read_vmstat_oom_kills(self._vmstat_path)
        previous, self._count = self._count, count
        # While the log is read, it is the only source: the count rises before the
        # kernel prints its record, and a long task dump can push the record past one
        # read's cap, so a rise it does not explain yet is named on a later read.
        if self._fd is not None:
            return kills, 0
        if count is None or previous is None or count <= previous:
            return kills, 0
        return kills, count - previous

    @property
    def names_victims(self) -> bool:
        """Whether the kernel log is being read (victims are named)."""
        return self._fd is not None
