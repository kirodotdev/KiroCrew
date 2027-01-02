"""The macOS arm of the ``KIROCREW_SPAWNED`` identity oracle.

The marked-MCP-launcher sweep needs positive identity before it signals
anything, because the cmdlines it matches (``npx @playwright/mcp``,
``<launcher> mcp start-server <name>``) are ones a user's own shell can
reproduce exactly. That identity is the exec-time environment, and until now
only Linux could read it -- so on macOS the launcher markers matched and the
sweep still declined, so the reaper is inert on that platform.

``sysctl KERN_PROCARGS2`` is the macOS oracle: the same record ``ps -E`` prints,
readable for a same-uid process with no entitlement and no elevated privilege,
and already read in this codebase for argv. These tests pin the environ parse
and all three platform arms with a fake ``libc``, so they hold on every host;
the real-kernel proof is ``TestDarwinEnvironIsReadableSameUid`` below, which the
macOS suite runs.
"""

from __future__ import annotations

import ctypes
import os
import struct
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew import platform_compat as pc
from kiro_crew import session_pid as sp
from kiro_crew.acp import liveness_proc
from kiro_crew.constants import KIROCREW_SPAWNED_ENV, KIROCREW_SPAWNED_VALUE
from kiro_crew.testing.wait import wait_until

_MARKER = f"{KIROCREW_SPAWNED_ENV}={KIROCREW_SPAWNED_VALUE}".encode()


def _procargs(
    argv: list[bytes],
    environ: list[bytes],
    *,
    exe: bytes = b"/usr/bin/npx",
    argc: int | None = None,
) -> bytes:
    """One ``KERN_PROCARGS2`` answer: argc, exec path, NUL padding, argv, environ.

    The exec path's NUL is padded out to the next 8-byte boundary from the
    path's start, as xnu's ``exec_extract_strings`` pads it. *argc* overrides
    the count the kernel reports, which is how a record whose argv runs past
    the strings actually present gets built.
    """
    count = len(argv) if argc is None else argc
    body = exe + b"\0" * (8 - len(exe) % 8)
    for entry in argv + environ:
        body += entry + b"\0"
    return struct.pack("<i", count) + body


class _FakeLibc:
    """``sysctl(CTL_KERN, KERN_PROCARGS2, pid)`` over a canned record table.

    A missing pid is the kernel's refusal (-1), matching what it answers for
    another user's process and for one that has exited.
    """

    def __init__(self, table: dict[int, bytes]) -> None:
        self.table = table
        self.calls: list[int] = []

    def sysctl(self, mib, namelen, buf, size_ref, _newp, _newlen) -> int:  # noqa: ANN001
        assert namelen == 3
        assert mib[0] == pc._DARWIN_CTL_KERN and mib[1] == pc._DARWIN_KERN_PROCARGS2
        self.calls.append(mib[2])
        data = self.table.get(mib[2])
        if data is None:
            return -1
        size = size_ref._obj
        data = data[: size.value]  # the kernel truncates to the buffer, never fails
        ctypes.memmove(buf, data, len(data))
        size.value = len(data)
        return 0


@pytest.fixture
def libc(monkeypatch: pytest.MonkeyPatch):
    def _install(table: dict[int, bytes]) -> _FakeLibc:
        fake = _FakeLibc(table)
        monkeypatch.setattr(pc, "_darwin_sysctl_handle", lambda: fake)
        return fake

    return _install


class TestDarwinProcessEnviron:
    """The parse: environ entries only, counted off argv rather than guessed."""

    def test_reads_the_environment_after_argv(self, libc) -> None:
        libc({77: _procargs([b"npx", b"@playwright/mcp"], [b"PATH=/usr/bin", _MARKER])})
        assert pc.darwin_process_environ(77) == [b"PATH=/usr/bin", _MARKER]

    def test_argv_shaped_like_an_environment_entry_is_not_returned(self, libc) -> None:
        """The forgery the count-based skip exists to refuse.

        A user's own shell can put anything in argv, so a record whose ARGUMENT
        reads ``KIROCREW_SPAWNED=1`` must not answer for the environment -- that
        would hand an unprivileged process the marker the sweep kills on.
        """
        libc({77: _procargs([b"npx", _MARKER], [b"PATH=/usr/bin"])})
        assert pc.darwin_process_environ(77) == [b"PATH=/usr/bin"]

    def test_empty_argv_entry_still_counts(self, libc) -> None:
        """An empty argument is a real argv slot; miscounting it shifts the split."""
        libc({77: _procargs([b"npx", b"", b"--headless"], [_MARKER])})
        assert pc.darwin_process_environ(77) == [_MARKER]

    @pytest.mark.parametrize("leading", [1, 2])
    def test_leading_empty_argv_entries_are_not_read_as_padding(self, libc, leading: int) -> None:
        """An empty argv[0] is a bare NUL, like the padding before it."""
        argv = [b""] * leading + [b"server.js"]
        libc({77: _procargs(argv, [_MARKER, b"PATH=/bin"], exe=b"/usr/local/bin/node")})
        assert pc.darwin_process_environ(77) == [_MARKER, b"PATH=/bin"]
        assert pc.darwin_process_argv(77) == [""] * leading + ["server.js"]

    @pytest.mark.parametrize("exe", [b"/a", b"/bin/zs", b"/bin/zsh", b"/usr/bin/npx"])
    def test_padding_of_every_length_is_skipped(self, libc, exe: bytes) -> None:
        """No padding (a path filling its 8 bytes) through seven NULs of it."""
        libc({77: _procargs([b"", b"x"], [_MARKER], exe=exe)})
        assert pc.darwin_process_argv(77) == ["", "x"]
        assert pc.darwin_process_environ(77) == [_MARKER]

    def test_a_record_padded_short_of_the_boundary_still_parses(self, libc) -> None:
        """The skip stops at the first non-NUL byte, so argv[0] is never cut."""
        record = struct.pack("<i", 2) + b"/usr/bin/npx\0" + b"npx\0x\0" + _MARKER + b"\0"
        libc({77: record})
        assert pc.darwin_process_argv(77) == ["npx", "x"]
        assert pc.darwin_process_environ(77) == [_MARKER]

    def test_empty_middle_argument_is_kept_in_argv(self, libc) -> None:
        libc({77: _procargs([b"npx", b"", b"--headless"], [_MARKER])})
        assert pc.darwin_process_argv(77) == ["npx", "", "--headless"]

    @pytest.mark.parametrize("count", [1, 2])
    def test_an_argv_of_only_empty_strings_falls_back_to_the_executable_path(
        self, libc, monkeypatch: pytest.MonkeyPatch, count: int
    ) -> None:
        """No program named: None, so the libproc row uses the image path instead."""
        libc({77: _procargs([b""] * count, [_MARKER], exe=b"/usr/local/bin/node")})
        assert pc.darwin_process_argv(77) is None
        assert pc.darwin_process_environ(77) == [_MARKER]
        live = SimpleNamespace(zombie=False, start_secs=10.0)
        monkeypatch.setattr(pc, "darwin_process_facts", {77: live}.get)
        monkeypatch.setattr(pc, "darwin_process_path", {77: "/usr/local/bin/node"}.get)
        row = liveness_proc.LibprocBackend().row(77)
        assert row is not None
        assert row.cmdline == "/usr/local/bin/node"

    def test_record_without_an_environment_is_unreadable(self, libc) -> None:
        """argv alone filling the record is not evidence of an empty environment."""
        libc({77: _procargs([b"npx", b"@playwright/mcp"], [])})
        assert pc.darwin_process_environ(77) is None

    def test_argc_past_the_strings_present_is_refused(self, libc) -> None:
        libc({77: _procargs([b"npx"], [_MARKER], argc=9)})
        assert pc.darwin_process_environ(77) is None

    @pytest.mark.parametrize("argc", [0, -1])
    def test_implausible_argc_is_refused(self, libc, argc: int) -> None:
        libc({77: _procargs([b"npx"], [_MARKER], argc=argc)})
        assert pc.darwin_process_environ(77) is None

    def test_truncated_record_is_refused(self, libc) -> None:
        libc({77: b"\x01\x00"})
        assert pc.darwin_process_environ(77) is None

    def test_unreadable_pid_is_none(self, libc) -> None:
        libc({})
        assert pc.darwin_process_environ(999999) is None

    def test_missing_libc_is_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pc, "_darwin_sysctl_handle", lambda: None)
        assert pc.darwin_process_environ(77) is None

    def test_buffer_is_sized_for_argv_plus_environment(self) -> None:
        """The environment sits after argv in one record.

        A long argv must not push the environment out of the read, because the
        launcher shape this gate identifies appends to its own argv on every
        generation. The bound is the kernel's own ``ARG_MAX`` ceiling on the
        pair, so the argv probe's smaller bound is not reusable here.
        """
        assert pc._DARWIN_PROCARGS_ENV_BUFSIZE >= 1024 * 1024
        assert pc._DARWIN_PROCARGS_ENV_BUFSIZE > pc._DARWIN_PROCARGS_BUFSIZE

    def test_a_long_argv_does_not_hide_the_environment(self, libc) -> None:
        """A launcher that self-appends: argv past the argv bound, marker behind it."""
        argv = [b"mcp-launcher", b"mcp", b"start-server", b"npm:@playwright/mcp"]
        argv += [b"/opt/node_modules/@playwright/mcp/cli.js"] * 4000
        libc({77: _procargs(argv, [_MARKER])})
        assert len(_procargs(argv, [_MARKER])) > pc._DARWIN_PROCARGS_BUFSIZE
        assert pc.darwin_process_environ(77) == [_MARKER]


class TestPlatformArms:
    """One arm per platform, and the two that were already correct stay so."""

    _CMDLINE = b"mcp-launcher\x00mcp start-server\x00npm:@playwright/mcp"

    def test_linux_reads_proc_and_never_the_darwin_oracle(self, tmp_path) -> None:
        """BEFORE and AFTER are the same read: ``/proc/<pid>/environ``."""
        proc = tmp_path / "101"
        proc.mkdir()
        (proc / "environ").write_bytes(b"PATH=/usr/bin\x00" + _MARKER + b"\x00")

        with (
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch.object(pc, "darwin_process_environ") as mock_darwin,
        ):
            mock_sys.platform = "linux"
            assert sp._read_env_has_kirocrew_marker(101, tmp_path) is True
            assert sp._env_has_kirocrew_marker(101, tmp_path) is True
        mock_darwin.assert_not_called()

    def test_linux_without_the_marker_is_false(self, tmp_path) -> None:
        proc = tmp_path / "102"
        proc.mkdir()
        (proc / "environ").write_bytes(b"PATH=/usr/bin\x00")

        with patch("kiro_crew.session_pid.sys") as mock_sys:
            mock_sys.platform = "linux"
            assert sp._read_env_has_kirocrew_marker(102, tmp_path) is False

    def test_windows_stays_unproven_and_never_reads_the_darwin_oracle(self) -> None:
        """Windows has no same-uid environ oracle; the gate must keep refusing."""
        with (
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch.object(pc, "darwin_process_environ") as mock_darwin,
        ):
            mock_sys.platform = "win32"
            assert sp._read_env_has_kirocrew_marker(103) is None
            assert sp._env_has_kirocrew_marker(103) is False
            assert sp._is_sweepable_orphan_mcp(103, self._CMDLINE) is False
        mock_darwin.assert_not_called()

    def test_darwin_marker_present_is_proven(self) -> None:
        with (
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch.object(pc, "darwin_process_environ", return_value=[b"PATH=/bin", _MARKER]),
        ):
            mock_sys.platform = "darwin"
            assert sp._read_env_has_kirocrew_marker(104) is True
            assert sp._is_sweepable_orphan_mcp(104, self._CMDLINE) is True

    def test_darwin_marker_absent_is_a_refusal_not_an_unknown(self) -> None:
        with (
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch.object(pc, "darwin_process_environ", return_value=[b"PATH=/bin"]),
        ):
            mock_sys.platform = "darwin"
            assert sp._read_env_has_kirocrew_marker(105) is False
            assert sp._is_sweepable_orphan_mcp(105, self._CMDLINE) is False

    def test_darwin_unreadable_fails_closed(self) -> None:
        """An unreadable environment is unproven identity, never a licence."""
        with (
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch.object(pc, "darwin_process_environ", return_value=None),
        ):
            mock_sys.platform = "darwin"
            assert sp._read_env_has_kirocrew_marker(106) is None
            assert sp._env_has_kirocrew_marker(106) is False
            assert sp._is_sweepable_orphan_mcp(106, self._CMDLINE) is False

    def test_darwin_does_not_relax_the_cmdline_gate(self) -> None:
        """A readable marker is not identity on its own: the shape still rules."""
        with (
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch.object(pc, "darwin_process_environ", return_value=[_MARKER]),
        ):
            mock_sys.platform = "darwin"
            assert sp._is_sweepable_orphan_mcp(107, b"vim\x00notes-about-mcp.md") is False

    def test_a_fixture_process_table_outranks_the_host(self, tmp_path) -> None:
        """A supplied *proc_root* must decide on every host, macOS included.

        Otherwise a fixture-driven test would read the machine it happens to run
        on instead of the table it was handed.
        """
        proc = tmp_path / "108"
        proc.mkdir()
        (proc / "environ").write_bytes(_MARKER + b"\x00")

        with (
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch.object(pc, "darwin_process_environ") as mock_darwin,
        ):
            mock_sys.platform = "darwin"
            assert sp._read_env_has_kirocrew_marker(108, tmp_path) is True
        mock_darwin.assert_not_called()


class TestTheArmLicensesNothingElse:
    """Seven predicates read this marker; exactly one gains a macOS verdict.

    The oracle is shared, so making it answer on macOS could in principle hand
    kill authority to every other sweep class at once. It does not: each of the
    others is blocked by a *different* Linux-only read it ALSO requires, and
    these tests force the marker to its most permissive answer to prove the
    block is the other read rather than the marker.
    """

    # macOS cmdlines arrive from ``ps -o command=``: space-joined, no NULs.
    _PYTEST_PS = b"/opt/venv/bin/pytest test/test_thing.py"

    @pytest.fixture
    def darwin_with_marker(self, monkeypatch: pytest.MonkeyPatch):
        """macOS, and every environ read answers "marked"."""
        monkeypatch.setattr(pc, "darwin_process_environ", lambda _pid: [_MARKER])
        with patch("kiro_crew.session_pid.sys") as mock_sys:
            mock_sys.platform = "darwin"
            assert sp._env_has_kirocrew_marker(4242) is True, "fixture must be permissive"
            yield

    def test_the_work_class_still_declines(self, darwin_with_marker) -> None:
        """Its session-leader test reads ``/proc`` and fails closed to "alive"."""
        assert sp._is_sweepable_orphan_work(4242, self._PYTEST_PS, 86_400.0) is False

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="the reap reads the caller's process group, which Windows has no notion of",
    )
    def test_the_descendant_reap_still_signals_nothing(self, darwin_with_marker) -> None:
        """Per-member argv is ``/proc``-only, so each member fails closed unread.

        Windows is excluded because the reap asks ``os.getpgrp()`` for the
        caller's own group before it looks at any member -- the whole sweep is a
        documented no-op there, so there is no verdict to assert.
        """
        with patch.object(pc, "kill_pid") as mock_kill:
            killed = sp._kill_orphan_mcp_descendants([(4242, "tok-4242")], root=1, budget=5)
        assert killed == 0
        mock_kill.assert_not_called()

    def test_the_launcher_class_is_the_one_that_gains(self, darwin_with_marker) -> None:
        """The whole point of the change, stated next to what it did not change."""
        cmdline = b"mcp-launcher mcp start-server npm:@playwright/mcp /opt/mcp/cli.js"
        assert sp._is_sweepable_orphan_mcp(4242, cmdline) is True


@pytest.mark.skipif(sys.platform != "darwin", reason="reads the real Darwin kernel")
@pytest.mark.xdist_group(name="subprocess_spawn")
@pytest.mark.usefixtures("fresh_darwin_libc_handles")
class TestDarwinEnvironIsReadableSameUid:
    """The oracle's proof: a real same-uid child, no elevated privilege.

    An identity oracle that cannot be demonstrated is not usable here, because a
    wrong True is a SIGKILL on somebody else's process. These two tests are that
    demonstration -- ordinary user, ordinary child, real ``sysctl``. The libc
    handle they read through is rebuilt from the real libc for each test
    (``fresh_darwin_libc_handles``): one cached from an earlier test's fake
    ``ctypes.CDLL`` would fail the marker test however long it waited and let
    the refusal test pass on ``None``.
    """

    @staticmethod
    def _child(env: dict[str, str]) -> subprocess.Popen[bytes]:
        # The interpreter running this test, NOT ``sleep``: Apple platform binaries
        # (``/bin/sleep``, ``/usr/bin/env``) answer ``KERN_PROCARGS2`` with an
        # argv-only record to same-uid readers on macOS 26 -- ``ps -E`` shows no
        # environment for them either -- so with ``sleep`` both tests below passed
        # or failed on the HOST's macOS version, never on the oracle (the first
        # was red in all five runs of a hygiene sweep, and the second was
        # vacuous: ``None`` collapses to the ``False`` it asserted). The sweep's
        # real subjects are launchers such as ``node`` and ``python``, which are
        # never platform binaries, and the test interpreter is the one such
        # executable every host has.
        #
        # The child says it is running before anything reads it. ``Popen`` returns
        # once the FIRST exec has happened, and the first exec is not always the
        # last: a framework build's ``bin/python3.x`` is a launcher stub that
        # re-execs ``Python.app`` in place (``posix_spawn`` with
        # ``POSIX_SPAWN_SETEXEC``), so the pid holds two images one after the
        # other. Python code runs only in the last one, so the byte on stdout
        # means the record now read is the final image's, the one a sweep
        # would read.
        return subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys, time; sys.stdout.write('ready\\n'); sys.stdout.flush(); time.sleep(30)",
            ],
            env=env,
            stdout=subprocess.PIPE,
        )

    @staticmethod
    def _await_ready(proc: subprocess.Popen[bytes]) -> None:
        """Wait for the child's ready line. The deadline only turns a hang into a named failure."""
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        os.set_blocking(fd, False)
        seen = bytearray()

        def _ready() -> bool:
            try:
                chunk = os.read(fd, 64)
            except BlockingIOError:
                return False
            if not chunk:
                raise AssertionError(
                    f"the child exited before it reported ready (returncode {proc.poll()})"
                )
            seen.extend(chunk)
            return b"\n" in seen

        wait_until(
            _ready, describe=lambda: f"read so far {bytes(seen)!r}, returncode {proc.poll()}"
        )

    @staticmethod
    def _state(reads: list[list[bytes] | None]) -> str:
        """What the oracle saw, for an assertion message, from the read that gave the verdict."""
        entries = reads[-1] if reads else None
        return (
            f"session_pid.sys.platform={sp.sys.platform!r}, "
            f"environ reads {len(reads)}, "
            f"libc handle {'missing' if pc._darwin_libc_sysctl is None else 'built'}, "
            f"environ {'unreadable' if entries is None else f'{len(entries)} entries'}"
        )

    def _read_settled(self, env: dict[str, str]) -> tuple[bool | None, str]:
        """Spawn a child with *env*, wait until it runs, and read its marker once."""
        proc = self._child(env)
        reads: list[list[bytes] | None] = []
        real_environ = pc.darwin_process_environ

        def _recorded(pid: int) -> list[bytes] | None:
            entries = real_environ(pid)
            reads.append(entries)
            return entries

        try:
            self._await_ready(proc)
            with patch.object(pc, "darwin_process_environ", _recorded):
                verdict = sp._read_env_has_kirocrew_marker(proc.pid)
            return verdict, self._state(reads)
        finally:
            proc.kill()
            proc.wait()
            assert proc.stdout is not None
            proc.stdout.close()

    def test_a_child_spawned_with_the_marker_is_identified(self) -> None:
        verdict, state = self._read_settled(
            {**os.environ, KIROCREW_SPAWNED_ENV: KIROCREW_SPAWNED_VALUE}
        )
        assert verdict is True, state
        assert os.geteuid() != 0, "the read must be proven unprivileged"

    def test_a_child_spawned_without_the_marker_is_refused(self) -> None:
        """Readable AND unmarked: ``None`` here would mean the read never happened."""
        verdict, state = self._read_settled(
            {k: v for k, v in os.environ.items() if k != KIROCREW_SPAWNED_ENV}
        )
        assert verdict is False, state


@pytest.mark.skipif(sys.platform != "darwin", reason="reads the real Darwin kernel")
@pytest.mark.xdist_group(name="subprocess_spawn")
@pytest.mark.usefixtures("fresh_darwin_libc_handles")
class TestDarwinArgvIsReadExactly:
    """The fake-libc padding model checked against the real kernel.

    Exec paths of eight consecutive lengths give every amount of alignment
    padding, zero to seven NULs, and an empty argv[0] sits right after it,
    where the old ``lstrip`` ate it. Each link points at this process's own
    final image (``proc_pidpath``), not at ``sys.executable``: a framework
    build's ``bin/python3.x`` is a stub that re-execs ``Python.app`` with an
    argv of its own, so only the final image keeps the argv given here.
    """

    _SCRIPT = "import sys, time; sys.stdout.write('ready\\n'); sys.stdout.flush(); time.sleep(30)"

    @pytest.mark.parametrize("argv0", ["", "named"])
    @pytest.mark.parametrize("name_len", range(1, 9))
    def test_argv_and_environ_read_back_exactly(self, tmp_path, argv0: str, name_len: int) -> None:
        image = pc.darwin_process_path(os.getpid()) or os.path.realpath(sys.executable)
        link = tmp_path / ("p" * name_len)
        link.symlink_to(image)
        argv = [argv0, "-c", self._SCRIPT]
        env = {"KC_ARGV_PROBE": "x" * name_len, "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        proc = subprocess.Popen(argv, executable=str(link), env=env, stdout=subprocess.PIPE)
        try:
            TestDarwinEnvironIsReadableSameUid._await_ready(proc)
            assert pc.darwin_process_argv(proc.pid) == argv
            environ = pc.darwin_process_environ(proc.pid)
            expected = [f"{k}={v}".encode() for k, v in env.items()]
            # The kernel may append its own strings after envp; ours come first, in order.
            assert environ is not None and environ[: len(expected)] == expected, environ
        finally:
            proc.kill()
            proc.wait()
            assert proc.stdout is not None
            proc.stdout.close()
