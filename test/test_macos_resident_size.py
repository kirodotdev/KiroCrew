"""macOS per-pid resident size and owner uid read through ``proc_pidinfo``.

Every libproc call is faked, so these run on any host, except
``TestTheRealDarwinUid``, which reads the real libproc on a Mac.
"""

from __future__ import annotations

import os
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

from kiro_crew import cli_doctor
from kiro_crew import platform_compat as pc
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_MIB = 1024 * 1024


def _taskinfo_lib(resident: int, *, filled: int | None = None, calls: list | None = None):
    """A fake ``libproc`` whose ``proc_pidinfo`` fills a ``proc_taskinfo``.

    ``pti_resident_size`` is written at its pinned offset; ``filled`` overrides
    the returned fill size to simulate a layout mismatch.
    """

    class _FakeLib:
        @staticmethod
        def proc_pidinfo(pid, flavor, arg, buf, size):
            if calls is not None:
                calls.append((pid, flavor, arg, size))
            raw = bytearray(size)
            off = pc._DARWIN_PTI_RESIDENT_SIZE_OFFSET
            raw[off : off + 8] = resident.to_bytes(8, "little")
            buf.raw = bytes(raw)
            return size if filled is None else filled

    return _FakeLib()


class TestDarwinResidentBytes:
    def test_reads_pti_resident_size(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls: list = []
        monkeypatch.setattr(pc, "IS_MACOS", True)
        monkeypatch.setattr(
            pc, "_darwin_libproc_handle", lambda: _taskinfo_lib(412 * _MIB, calls=calls)
        )
        assert pc.darwin_resident_bytes_for_pid(4242) == 412 * _MIB
        assert calls == [(4242, pc._DARWIN_PROC_PIDTASKINFO, 0, pc._DARWIN_PROC_TASKINFO_SIZE)]

    def test_a_short_fill_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pc, "IS_MACOS", True)
        monkeypatch.setattr(pc, "_darwin_libproc_handle", lambda: _taskinfo_lib(4096, filled=0))
        assert pc.darwin_resident_bytes_for_pid(4242) is None

    def test_without_libproc_is_unknown(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pc, "IS_MACOS", True)
        monkeypatch.setattr(pc, "_darwin_libproc_handle", lambda: None)
        assert pc.darwin_resident_bytes_for_pid(4242) is None

    def test_is_macos_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pc, "IS_MACOS", False)
        monkeypatch.setattr(pc, "_darwin_libproc_handle", lambda: _taskinfo_lib(4096))
        assert pc.darwin_resident_bytes_for_pid(4242) is None


def _shortbsdinfo_lib(uid: int, *, pid: int | None = None, filled: int | None = None):
    """A fake ``libproc`` whose ``proc_pidinfo`` fills a ``proc_bsdshortinfo``.

    ``pbsi_pid`` is the pid asked for unless *pid* overrides it; ``filled``
    overrides the returned fill size to simulate a layout mismatch.
    """

    class _FakeLib:
        @staticmethod
        def proc_pidinfo(asked, flavor, arg, buf, size):
            assert (flavor, arg, size) == (
                pc._DARWIN_PROC_PIDT_SHORTBSDINFO,
                0,
                pc._DARWIN_PROC_BSDSHORTINFO_SIZE,
            )
            raw = bytearray(size)
            raw[0:4] = (asked if pid is None else pid).to_bytes(4, "little")
            off = pc._DARWIN_PBSI_UID_OFFSET
            raw[off : off + 4] = uid.to_bytes(4, "little")
            buf.raw = bytes(raw)
            return size if filled is None else filled

    return _FakeLib()


class TestDarwinUid:
    def test_reads_pbsi_uid(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pc, "IS_MACOS", True)
        monkeypatch.setattr(pc, "_darwin_libproc_handle", lambda: _shortbsdinfo_lib(501))
        assert pc.darwin_uid_for_pid(4242) == 501

    def test_a_short_fill_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pc, "IS_MACOS", True)
        monkeypatch.setattr(pc, "_darwin_libproc_handle", lambda: _shortbsdinfo_lib(501, filled=0))
        assert pc.darwin_uid_for_pid(4242) is None

    def test_an_answer_for_another_pid_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pc, "IS_MACOS", True)
        monkeypatch.setattr(pc, "_darwin_libproc_handle", lambda: _shortbsdinfo_lib(501, pid=7))
        assert pc.darwin_uid_for_pid(4242) is None

    def test_without_libproc_is_unknown(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pc, "IS_MACOS", True)
        monkeypatch.setattr(pc, "_darwin_libproc_handle", lambda: None)
        assert pc.darwin_uid_for_pid(4242) is None

    def test_is_macos_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pc, "IS_MACOS", False)
        monkeypatch.setattr(pc, "_darwin_libproc_handle", lambda: _shortbsdinfo_lib(501))
        assert pc.darwin_uid_for_pid(4242) is None


#: A connection's two ends as its client socket names them: ``getsockname()`` and
#: ``getpeername()``.
_CLIENT_END, _SERVER_END = ("127.0.0.1", 50123), ("127.0.0.1", 6776)


@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX branch reads os.geteuid")
class TestThePeerOwnerOnMacos:
    """``loopback_peer_is_this_users`` off Linux reads the uid of the process holding
    the connection's server end through libproc, so a sandbox whose setuid ``ps``
    cannot run still answers."""

    def _macos(self, monkeypatch: pytest.MonkeyPatch, uid: int | None) -> None:
        monkeypatch.setattr(pc, "IS_WINDOWS", False)
        monkeypatch.setattr(pc, "IS_LINUX", False)
        monkeypatch.setattr(pc, "IS_POSIX", True)

        def holder(local: tuple[str, int], remote: tuple[str, int]) -> int:
            assert (local, remote) == (_CLIENT_END, _SERVER_END)
            return os.getpid()

        monkeypatch.setattr(pc, "get_tcp_peer_pid", holder)
        monkeypatch.setattr(pc, "darwin_uid_for_pid", lambda pid: uid)

    def test_libproc_answers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._macos(monkeypatch, os.geteuid())
        assert pc.loopback_peer_is_this_users(_CLIENT_END, _SERVER_END) is True

    def test_another_user_s_uid_is_not_this_user_s(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._macos(monkeypatch, os.geteuid() + 1)
        assert pc.loopback_peer_is_this_users(_CLIENT_END, _SERVER_END) is False

    def test_no_answer_from_libproc_is_unknown(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def ps(pid: int) -> int | None:
            raise AssertionError("ps is not asked in libproc's place")

        self._macos(monkeypatch, None)
        monkeypatch.setattr(pc, "process_owner_uid", ps)
        assert pc.loopback_peer_is_this_users(_CLIENT_END, _SERVER_END) is None


@pytest.mark.skipif(sys.platform != "darwin", reason="reads the real libproc, which only a Mac has")
class TestTheRealDarwinUid:
    """The live canary: the reader against the real ``proc_bsdshortinfo``."""

    def test_this_process_and_a_started_child_read_as_this_user(self) -> None:
        assert pc.darwin_uid_for_pid(os.getpid()) == os.geteuid()
        child = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE
        )
        try:
            assert pc.darwin_uid_for_pid(child.pid) == os.geteuid()
        finally:
            assert child.stdin is not None
            child.stdin.close()
            child.wait(timeout=FALLBACK_TIMEOUT_SECS)
        assert pc.darwin_uid_for_pid(child.pid) is None  # reaped: no such process

    def test_a_pid_that_does_not_exist_is_unknown(self) -> None:
        assert pc.darwin_uid_for_pid(UNALLOCATABLE_PID) is None


class TestDoctorGatewayRss:
    def test_macos_reads_the_gateway_rss_without_ps(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A sandboxed doctor whose setuid ``ps`` cannot run still reports the
        gateway RSS on macOS."""

        def _no_ps(*_a, **_k):
            raise AssertionError("ps must not run when libproc answers")

        cfg = MagicMock()
        cfg.session.watchdog_rss_max_mb = 1536
        monkeypatch.setattr(cli_doctor.KiroCrewConfig, "load", lambda: cfg)
        monkeypatch.setattr(cli_doctor, "_read_gateway_pid", lambda: 4242)
        monkeypatch.setattr(pc, "IS_WINDOWS", False)
        monkeypatch.setattr(pc, "IS_MACOS", True)
        monkeypatch.setattr(pc, "proc_rss_bytes_for_pid", lambda pid: None)
        monkeypatch.setattr(pc, "_darwin_libproc_handle", lambda: _taskinfo_lib(412 * _MIB))
        monkeypatch.setattr(pc, "trusted_system_bin", _no_ps)
        monkeypatch.setattr(cli_doctor.subprocess, "check_output", _no_ps)
        _ceiling, rss = cli_doctor._gateway_memory_lines()
        assert "412 MiB" in rss and "4242" in rss
        assert "unreadable" not in rss

    def test_ps_stays_the_last_resort(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """When libproc does not answer, the doctor still asks ``ps`` (KiB)."""
        monkeypatch.setattr(pc, "IS_WINDOWS", False)
        monkeypatch.setattr(pc, "IS_MACOS", True)
        monkeypatch.setattr(pc, "proc_rss_bytes_for_pid", lambda pid: None)
        monkeypatch.setattr(pc, "_darwin_libproc_handle", lambda: None)
        monkeypatch.setattr(pc, "trusted_system_bin", lambda name: "/bin/ps")
        monkeypatch.setattr(cli_doctor.subprocess, "check_output", lambda argv, timeout: b" 1024\n")
        assert cli_doctor._gateway_rss_bytes(4242) == 1024 * 1024
