"""Reading the kernel's OOM kills (``kernel_oom_log``).

A ``/dev/kmsg`` record names the victim; the log is read from its end, so kills
before the gateway started are never reported; ``/proc/vmstat`` ``oom_kill`` counts
the kills the log could not name; an unreadable log or count fails open. Both files
are stand-ins under ``tmp_path``.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from kiro_crew import kernel_oom_log
from kiro_crew.kernel_oom_log import KernelOomLog, OomKill, parse_record

HOST_KILL = (
    b"3,12345,99887766,-;Out of memory: Killed process 15550 (kas-rs) "
    b"total-vm:269285064kB, anon-rss:151996228kB, file-rss:0kB, shmem-rss:0kB, UID:1 "
    b"pgtables:297892kB oom_score_adj:1000\n"
)
MEMCG_KILL = (
    b"3,12346,99887767,-;Memory cgroup out of memory: Killed process 77 (python3) "
    b"total-vm:100kB, anon-rss:2097152kB, file-rss:0kB\n"
)


def test_parse_a_host_and_a_memcg_kill() -> None:
    assert parse_record(HOST_KILL) == OomKill(15550, "kas-rs", 148433)
    assert parse_record(MEMCG_KILL) == OomKill(77, "python3", 2048, memcg=True)
    assert parse_record(b"6,1,2,-;oom_reaper: reaped process 15550 (kas-rs)\n") is None


@pytest.fixture
def linux() -> None:
    # The reader opens with Linux-only flags (``os.O_NONBLOCK``).
    if not sys.platform.startswith("linux"):
        pytest.skip("the kernel log reader is Linux only")
    assert kernel_oom_log.platform_compat.IS_LINUX


def _vmstat(path: Path, count: int) -> None:
    path.write_text(f"pgfault 1\noom_kill {count}\n", encoding="ascii")


def test_only_kills_after_the_open_are_read(tmp_path: Path, linux: None) -> None:
    kmsg, vmstat = tmp_path / "kmsg", tmp_path / "vmstat"
    kmsg.write_bytes(HOST_KILL)  # before the gateway started
    _vmstat(vmstat, 3)
    log = KernelOomLog(kmsg_path=str(kmsg), vmstat_path=str(vmstat))
    assert log.read_new() == ([], 0)
    assert log.names_victims
    with kmsg.open("ab") as handle:
        handle.write(MEMCG_KILL)
    _vmstat(vmstat, 4)
    assert log.read_new() == ([OomKill(77, "python3", 2048, memcg=True)], 0)


def test_a_readable_log_never_hands_on_an_unnamed_count(tmp_path: Path, linux: None) -> None:
    kmsg, vmstat = tmp_path / "kmsg", tmp_path / "vmstat"
    kmsg.write_bytes(b"")
    _vmstat(vmstat, 3)
    log = KernelOomLog(kmsg_path=str(kmsg), vmstat_path=str(vmstat))
    assert log.read_new() == ([], 0)
    _vmstat(vmstat, 4)  # counted before the kernel printed its record
    assert log.read_new() == ([], 0)
    with kmsg.open("ab") as handle:
        handle.write(HOST_KILL)
    assert log.read_new() == ([OomKill(15550, "kas-rs", 148433)], 0)


def test_an_unreadable_log_hands_on_the_count(tmp_path: Path, linux: None) -> None:
    vmstat = tmp_path / "vmstat"
    _vmstat(vmstat, 3)
    log = KernelOomLog(kmsg_path=str(tmp_path / "missing"), vmstat_path=str(vmstat))
    assert log.read_new() == ([], 0)
    assert not log.names_victims
    _vmstat(vmstat, 5)
    assert log.read_new() == ([], 2)
    assert log.read_new() == ([], 0)


def test_no_count_and_no_log_read_nothing(tmp_path: Path, linux: None) -> None:
    log = KernelOomLog(kmsg_path=str(tmp_path / "a"), vmstat_path=str(tmp_path / "b"))
    assert log.read_new() == ([], 0)
    assert log.read_new() == ([], 0)
