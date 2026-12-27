"""Tests for ``kiro_crew.testing.harness`` — gateway-spawning context manager.

Most tests exercise the harness's internal helpers in isolation with a
stand-in for ``subprocess.Popen``. Spawning a real gateway takes 5–15s
and pulls in the full MCP probe / config init / dashboard bind path, so
the end-to-end test is gated behind ``KIROCREW_HARNESS_INTEGRATION``.

This file runs on Windows too. A wholesale collect-ignore of it is what
hid the READY-wait and orchestration tests -- the majority of it, and all of the
platform-neutral part -- from the only shards that could have caught the
selectors-on-a-pipe break. What is genuinely POSIX-only is the ``terminate_pgid``
family plus the SIGKILL return-code assertions, and those carry
``_POSIX_ONLY`` per test. Nothing else is skipped: see
``docs/system-specs/common/testing-conventions.md`` on why a whole-file skip is
the expensive kind of green.
"""

from __future__ import annotations

import contextlib
import errno
import io
import os
import queue
import signal
import subprocess
import sys
import time
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Optional
from unittest.mock import patch

import pytest

from kiro_crew import _process_group_supervisor, platform_compat
from kiro_crew.testing import harness
from kiro_crew.testing.harness import (
    DEFAULT_READY_TIMEOUT,
    READY_PREFIX,
    GatewayHandle,
    GatewaySpawnError,
    _drain_stderr,
    _end_escaped_descendants,
    _resolve_workspace_src,
    _StdoutPump,
    _terminate_process_group,
    _wait_for_ready_line,
    crash_dump_diagnostic,
    harness_environment,
    harness_workspace_root,
    parse_ready_line,
    spawn_feature_gateway,
    terminate_pgid,
)

# Process groups, ``setsid``, ``killpg`` and negative SIGKILL return codes are
# POSIX concepts with no Windows equivalent -- ``_terminate_process_group``
# routes Windows through ``platform_compat.kill_process_tree`` instead, whose
# ``taskkill /F`` exit is not a negative signal number. Per test, never
# per file.
_POSIX_ONLY = pytest.mark.skipif(
    platform_compat.IS_WINDOWS,
    reason="POSIX process-group semantics (setsid/killpg, -SIGKILL return codes)",
)


def _end_descendant_pinned(pid: int, token: str) -> None:
    """Teardown for a raw descendant pid: SIGKILL it only while it is still ours.

    The tests below publish a grandchild's pid through a pipe and hold nothing
    else on it -- no ``Popen``, so nothing keeps the number as a zombie once it
    exits. After the body has proven that pid dead the kernel is free to hand the
    number to any other process, so a bare ``os.kill(pid, SIGKILL)`` in a
    ``finally`` would go out on every PASSING run at whatever now holds it. The
    start-time token captured at spawn is the identity: it reads ``None`` once the
    process is gone and never matches a different process, so a mismatch means
    there is nothing of ours left to signal.
    """
    if platform_compat.process_start_time(pid) != token:
        return
    with contextlib.suppress(OSError):
        platform_compat.kill_pid_pinned(pid, token, platform_compat.SIGKILL)


class FakePopen:
    """Minimal ``subprocess.Popen`` stand-in for ``_wait_for_ready_line``.

    Exposes just the surface the harness touches: ``poll``, ``stdout``,
    ``returncode``, ``pid``. ``stdout`` is backed by an OS pipe (not a
    BytesIO) so ``selectors.register`` can poll it the same way it polls
    a real subprocess. Pre-populate via ``stdout_lines``; the bytes are
    written to the pipe at construction and the write end is closed so
    ``select`` reports EOF after the buffered bytes are consumed.
    """

    def __init__(self, stdout_lines: list[bytes]) -> None:
        read_fd, write_fd = os.pipe()
        if stdout_lines:
            os.write(write_fd, b"".join(stdout_lines))
        os.close(write_fd)  # EOF on read side once buffered bytes are drained
        # Default buffering wraps the underlying FileIO in a BufferedReader,
        # which exposes ``read1()`` — same shape ``subprocess.Popen.stdout``
        # has when ``stdout=PIPE``.
        self.stdout = os.fdopen(read_fd, "rb")
        self.stderr: Optional[io.BytesIO] = None
        self.returncode: Optional[int] = None
        self.pid = 99999  # unused — _wait_for_ready_line never signals

    def poll(self) -> Optional[int]:
        return self.returncode


# ── _wait_for_ready_line ────────────────────────────────────────────────


def test_ready_line_parses_valid_payload() -> None:
    payload = '{"port": 52093, "token": "abc", "pid": 1234, "home": "/tmp/x"}'
    fake = FakePopen([f"{READY_PREFIX}{payload}\n".encode()])

    result = _wait_for_ready_line(fake, timeout=5.0, stderr_buffer=[])  # type: ignore[arg-type]

    assert result["port"] == 52093
    assert result["token"] == "abc"
    assert result["pid"] == 1234


def test_ready_line_skips_lines_before_ready() -> None:
    """Pre-READY chatter (e.g. ``Created default config``) must not break parsing."""
    fake = FakePopen(
        [
            b"Some startup log\n",
            b"Another line\n",
            f'{READY_PREFIX}{{"port": 1, "token": "t", "pid": 1, "home": "/h"}}\n'.encode(),
        ]
    )

    result = _wait_for_ready_line(fake, timeout=5.0, stderr_buffer=[])  # type: ignore[arg-type]

    assert result["port"] == 1


def test_ready_line_raises_on_early_exit_with_stderr() -> None:
    """Subprocess exits before READY → exception includes stderr tail."""
    # Prime the proc as already-exited so the harness's poll() check fires
    # on the next iteration after consuming whatever output we provided.
    fake = FakePopen([b"some output\n"])
    fake.returncode = 2  # simulate already-exited subprocess
    stderr = [b"FATAL: missing config\n", b"Traceback (most recent call last):\n"]

    with pytest.raises(GatewaySpawnError) as exc:
        _wait_for_ready_line(fake, timeout=5.0, stderr_buffer=stderr)  # type: ignore[arg-type]

    assert "exited with code 2" in str(exc.value)
    assert "FATAL: missing config" in str(exc.value)


def test_ready_line_raises_on_timeout_with_stderr() -> None:
    """No READY line within timeout → exception includes stderr tail.

    Pins the contract under test: even with stdout fully drained (EOF at
    once) but proc.poll() reporting alive forever, the deadline must
    still fire because the selector poll is bounded.
    """
    fake = FakePopen([b"line1\n", b"line2\n"])  # never emits READY
    # FakePopen's pipe writer was already closed in __init__ — the read
    # side will see EOF, but proc.poll() returns None (alive). The
    # selector keeps reporting EOF readiness; the harness keeps looping
    # until the deadline fires.
    stderr = [b"WARNING something\n"]

    with pytest.raises(GatewaySpawnError) as exc:
        _wait_for_ready_line(fake, timeout=0.3, stderr_buffer=stderr)  # type: ignore[arg-type]

    assert "did not emit" in str(exc.value)
    assert "WARNING something" in str(exc.value)
    assert "KIROCREW_HARNESS_READY_TIMEOUT" in str(exc.value)


def test_ready_line_timeout_fires_when_subprocess_silent_but_alive() -> None:
    """Deadline must fire even when stdout never produces data.

    Pins the contract introduced by the selectors-based loop: a subprocess
    that's alive but never writes to stdout must hit the timeout, not
    block forever in a stdout read.
    """
    # Empty pipe + proc.poll() returning None forever simulates a hung
    # subprocess that's silent on stdout. Without the selector-based
    # bounded poll, this would hang the harness indefinitely.
    fake = FakePopen([])  # no output
    fake.returncode = None  # explicitly alive

    with pytest.raises(GatewaySpawnError) as exc:
        _wait_for_ready_line(fake, timeout=0.4, stderr_buffer=[])  # type: ignore[arg-type]

    assert "did not emit" in str(exc.value)


@pytest.mark.parametrize(
    "bad_payload",
    [
        "not-json",  # invalid JSON
        "[1, 2, 3]",  # valid JSON but not a dict
        '"just-a-string"',  # valid JSON, scalar
        '{"foo": 1}',  # dict, missing both required keys
        '{"port": 1}',  # dict, missing token
        '{"token": "t", "pid": 1}',  # dict, missing port
    ],
)
def test_ready_line_raises_on_malformed_payload(bad_payload: str) -> None:
    fake = FakePopen([f"{READY_PREFIX}{bad_payload}\n".encode()])

    with pytest.raises(GatewaySpawnError) as exc:
        _wait_for_ready_line(fake, timeout=1.0, stderr_buffer=[])  # type: ignore[arg-type]

    msg = str(exc.value)
    assert "malformed" in msg or "expected dict" in msg or "missing required key" in msg


# ── _wait_for_ready_line — improved timeout diagnostics ──────────────────


def test_ready_line_no_output_timeout_includes_cold_import_hint() -> None:
    """Timeout with zero stdout/stderr output includes a cold-import hint."""
    fake = FakePopen([])
    fake.returncode = None

    with pytest.raises(GatewaySpawnError) as exc:
        _wait_for_ready_line(
            fake,  # type: ignore[arg-type]
            timeout=0.05,
            stderr_buffer=[],
        )

    msg = str(exc.value)
    assert "cold import phase" in msg
    assert "KIROCREW_HARNESS_READY_TIMEOUT" in msg


def test_ready_line_timeout_message_includes_stdout_and_process_state() -> None:
    """Exit error carries stdout content.

    Deterministic (D7/D8): ``_MockPump`` sets ``fake.returncode`` after
    all chunks are delivered; the harness exit check fires immediately on
    the next iteration — no wall-clock dependence.  ``timeout=30`` is only
    a safety net.
    """
    fake = FakePopen([])  # stdout pipe not used; mock_pump owns delivery
    fake.returncode = None
    chunks: list = [b"Starting up...\n", b"still going\n"]
    mock_pump = _MockPump(chunks, proc=fake, exit_code=1)

    with pytest.raises(GatewaySpawnError) as exc:
        _wait_for_ready_line(
            fake,  # type: ignore[arg-type]
            timeout=30,  # safety net — process exit fires the error
            stderr_buffer=[b"WARNING: config missing\n"],
            pump=mock_pump,  # type: ignore[arg-type]
        )

    msg = str(exc.value)
    assert "before emitting" in msg
    # Stdout content in the early-exit error message.
    assert "Starting up" in msg
    # Stderr still present.
    assert "WARNING: config missing" in msg


class _MockPump:
    """Pump stand-in that yields one chunk per get() call, without read1 batching.

    FakePopen-based tests cannot overflow the deque reliably because
    ``_StdoutPump._run`` calls ``read1(4096)`` which batches small chunks
    into a single queue entry.  This mock feeds entries one at a time, giving
    exact control over how many queue items ``_wait_for_ready_line`` processes.

    If ``proc`` is supplied, its ``returncode`` is set to ``exit_code`` once
    all items have been delivered.  The harness ``proc.poll()`` check then
    returns non-None on the next iteration, triggering the exit path
    deterministically — no wall-clock dependence (D7/D8).
    """

    def __init__(self, items: list, proc: object = None, exit_code: int = 1) -> None:
        self._items = list(items)
        self._i = 0
        self._proc = proc
        self._exit_code = exit_code

    def start(self) -> None:
        pass  # no background thread needed

    def get(self, timeout: float) -> object:
        if self._i < len(self._items):
            item = self._items[self._i]
            self._i += 1
            if self._i >= len(self._items) and self._proc is not None:
                # All items delivered — signal process exit so the harness
                # exit check fires on the next loop iteration.
                self._proc.returncode = self._exit_code
            return item
        raise queue.Empty

    def drain_until_eof(self, timeout: float) -> bytes:
        return b""

    def handoff(self) -> None:
        pass


def test_ready_line_stdout_received_is_bounded() -> None:
    """stdout_received uses a bounded deque; exit error still shows the tail.

    The GPT BLOCK (a-bound-bounds-every-field-it-retains) pinned that
    ``stdout_received.append(chunk)`` with an unbounded list let >4 MiB of
    startup stdout accumulate before the timeout, all retained for a join+decode
    that only displays 2 000 characters.  The fix uses
    ``deque(maxlen=_StdoutPump.TAIL_CHUNKS)`` with a count of dropped entries.

    Deterministic (D7/D8): ``_MockPump`` sets ``fake.returncode`` after
    TAIL_CHUNKS + 1 entries are delivered; the harness exit check fires on
    the next iteration — no wall-clock dependence.  ``timeout=30`` is a safety net.
    """
    cap = _StdoutPump.TAIL_CHUNKS
    fake = FakePopen([])  # stdout pipe not used; mock_pump owns delivery
    fake.returncode = None
    chunks: list = [f"line-{i}\n".encode() for i in range(cap + 1)]
    mock_pump = _MockPump(chunks, proc=fake, exit_code=1)

    with pytest.raises(GatewaySpawnError) as exc:
        _wait_for_ready_line(
            fake,  # type: ignore[arg-type]
            timeout=30,  # safety net — process exit fires the error
            stderr_buffer=[],
            pump=mock_pump,  # type: ignore[arg-type]
        )

    msg = str(exc.value)
    assert "before emitting" in msg
    # The truncation note must appear (the 257th chunk evicted the first).
    assert "chunk(s) dropped" in msg, "expected truncation note in error message"
    # The LAST line must still be present in the tail (deque retains the tail).
    last_line = f"line-{cap}"
    assert last_line in msg, f"expected last line {last_line!r} in stdout tail"


# ── parse_ready_line ────────────────────────────────────────────────────


def test_parse_ready_line_valid() -> None:
    payload = parse_ready_line(
        f'{READY_PREFIX}{{"port": 42, "token": "tok", "pid": 7, "home": "/h"}}'
    )
    assert payload == {"port": 42, "token": "tok", "pid": 7, "home": "/h"}


@pytest.mark.parametrize(
    "bad_payload",
    [
        "not-json",  # invalid JSON
        "[1, 2, 3]",  # valid JSON, not a dict
        '"scalar"',  # valid JSON, scalar
        '{"foo": 1}',  # dict, missing both required keys
        '{"port": 1}',  # dict, missing token
        '{"token": "t"}',  # dict, missing port
    ],
)
def test_parse_ready_line_rejects_bad_payload(bad_payload: str) -> None:
    with pytest.raises(GatewaySpawnError) as exc:
        parse_ready_line(f"{READY_PREFIX}{bad_payload}")
    msg = str(exc.value)
    assert "malformed" in msg or "expected dict" in msg or "missing required key" in msg


@pytest.mark.parametrize(
    "non_matching_line",
    [
        "Some unrelated log line",
        '{"port": 1, "token": "t"}',  # payload without prefix
        f"  {READY_PREFIX}" + '{"port": 1, "token": "t"}',  # prefix not at col 0
        "",
    ],
)
def test_parse_ready_line_rejects_missing_prefix(non_matching_line: str) -> None:
    """The primitive owns the prefix check — a non-matching line raises
    ``GatewaySpawnError`` instead of json-decoding a blind slice (which would
    misattribute the failure to protocol drift, or in the pathological case
    silently accept a wrong payload)."""
    with pytest.raises(GatewaySpawnError) as exc:
        parse_ready_line(non_matching_line)
    assert "does not start with" in str(exc.value)


# ── _terminate_process_group ────────────────────────────────────────────


def test_terminate_handles_already_exited_proc() -> None:
    """Already-exited proc → no-op, no exception.

    Runs on Windows too. An exited ROOT is not a gone TREE, so both platforms
    reach their kill primitive even for a process that has already exited —
    what this pins is that doing so raises nothing when there is genuinely
    nothing left to sweep.
    """
    proc = subprocess.Popen(
        [sys.executable, "-c", "pass"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=platform_compat.IS_POSIX,
        creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
    )
    # 30s: generous for `python -c pass`, but the package-builder fleet can
    # stall a fresh child process >5s under load (two consecutive Dry Run
    # failures on with TimeoutExpired at timeout=5).
    proc.wait(timeout=30)
    assert proc.poll() is not None  # already exited

    # Should not raise even though the process is gone.
    _terminate_process_group(proc)


def test_created_after_cannot_attribute_a_darwin_style_token() -> None:
    """The creation-identity guard is NUMERIC, and macOS tokens are not numbers.

    ``created_after`` compares ``int(child) > int(parent)``. On Linux the token is
    ``/proc/<pid>/stat``'s start time in clock ticks, so that works; on macOS it is
    ``ps -o lstart=`` -- ``"Thu Sep 10 22:30:00 2026"`` -- where ``int()`` raises and
    the guard answers False for EVERY pair, however far apart the two were born.

    Pinned because a caller that filters candidates through this guard on macOS
    filters out all of them, which is silent: nothing raises, the set is simply
    empty. ``_terminate_process_group`` therefore applies it on Windows only, where
    the stale parent map it compensates for actually exists.

    Runs everywhere: the tokens are literals, so no platform has to produce them.
    """
    earlier = "Thu Sep 10 22:30:00 2026"
    later = "Thu Sep 10 22:30:01 2026"
    assert platform_compat.created_after(later, earlier) is False, (
        "a non-numeric token pair cannot be ordered by this guard, so a caller must "
        "not read False as 'not a child'"
    )
    # The numeric form it IS for, as the contrast that makes the point.
    assert platform_compat.created_after("200", "100") is True
    assert platform_compat.created_after("100", "100") is False


@_POSIX_ONLY
def test_terminate_ends_a_descendant_that_left_the_process_group() -> None:
    """A child the gateway spawned with ``start_new_session=True`` is outside the
    group the harness kills (the MCP tool probes are the standing example). It
    is snapshotted before the kill, ended pinned after the group is gone, and
    the answer is True only once it too has exited -- otherwise the rmtree that
    follows races a live writer into the HOME."""
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import subprocess, sys, time\n"
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
            " start_new_session=True)\n"
            "print(c.pid, flush=True)\n"
            "time.sleep(60)",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    assert proc.stdout is not None
    escaped_pid = int(proc.stdout.readline().strip())
    escaped_token = platform_compat.process_start_time(escaped_pid)
    assert escaped_token is not None
    assert os.getpgid(escaped_pid) != proc.pid, "the child must be outside the group"
    try:
        assert _terminate_process_group(proc) is True
        assert proc.poll() is not None
        assert not platform_compat.pid_exists(escaped_pid), "the escaped child outlived teardown"
    finally:
        _end_descendant_pinned(escaped_pid, escaped_token)
        with contextlib.suppress(OSError):
            proc.kill()
        proc.wait(timeout=10)


@_POSIX_ONLY
def test_a_reaped_leader_still_resolves_to_its_group(monkeypatch) -> None:
    """A dead LEADER is not a dead GROUP, and the GROUP is what gets torn down.

    ``os.getpgid`` cannot name a group whose leader has been reaped. Reading that
    lookup failure as "already gone" signals nothing at all while the children
    left in the group keep running — the POSIX twin of trusting an exited root on
    Windows. A leader's group id IS its pid, so that number still names it.

    POSIX-only like its siblings: ``os.getpgid`` does not exist on Windows, which
    is the deliberate loud failure for a caller using the wrong primitive there.
    """

    def _getpgid(pid: int) -> int:
        raise ProcessLookupError(3, "No such process")

    monkeypatch.setattr(platform_compat.os, "getpgid", _getpgid, raising=False)

    assert platform_compat.pgroup_of_leader(4242) == 4242, (
        "a reaped leader must still resolve to its own group; nothing else will "
        "reach the children left in it"
    )


@_POSIX_ONLY
def test_an_unsignalable_group_resolves_to_nothing(monkeypatch) -> None:
    """Denied is not empty: the caller must not go on to signal a group it cannot see."""

    def _getpgid(pid: int) -> int:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(platform_compat.os, "getpgid", _getpgid, raising=False)

    assert platform_compat.pgroup_of_leader(4242) is None


@_POSIX_ONLY
def test_an_explicit_group_is_signalled_without_consulting_the_leader(monkeypatch) -> None:
    """A caller that spawned with ``start_new_session=True`` already knows the group.

    Passing it makes teardown independent of the leader's liveness, so the group
    resolver must not be consulted at all — patched here to fail the test if it is.
    """
    signalled: list[tuple[int, int]] = []

    def _boom(pid: int) -> int:
        raise AssertionError("the group must not be re-resolved when it is given")

    monkeypatch.setattr(platform_compat, "pgroup_of_leader", _boom)
    monkeypatch.setattr(
        os, "killpg", lambda pgid, sig: signalled.append((pgid, sig)), raising=False
    )

    terminate_pgid(4242, grace=0.01, pgid=9001)

    assert signalled, "the given group must actually be signalled"
    assert {p for p, _ in signalled} == {9001}, "only the group the caller named"


@_POSIX_ONLY
def test_terminate_falls_back_to_sigkill() -> None:
    """Process that ignores SIGTERM gets SIGKILL after the grace period.

    The child Python process registers ``SIG_IGN`` for SIGTERM, then
    prints ``READY`` to stdout. The parent reads that line before
    triggering the terminate — guaranteeing the handler is in place
    before SIGTERM lands, regardless of how slow the build host is at
    starting Python. Without that handshake the test races on cold
    sandboxes where Python startup exceeds an arbitrary sleep, lets
    SIGTERM reach the default disposition, and the child exits -15
    instead of being killed -9.
    """
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import signal, sys, time;"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
            "print('READY', flush=True);"
            "time.sleep(60)",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        # Block until the child confirms the SIG_IGN handler is registered.
        assert proc.stdout is not None
        ready_line = proc.stdout.readline()
        assert ready_line == b"READY\n", f"child did not signal ready: {ready_line!r}"

        with patch("kiro_crew.testing.harness.TERMINATE_GRACE_SECONDS", 0.5):
            _terminate_process_group(proc)
        assert proc.poll() is not None
        # On POSIX, SIGKILL is signal 9; returncode is -9 when killed.
        assert proc.returncode == -signal.SIGKILL
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)


# ── READY emitted in the same breath as the exit ─────────────────────────


def test_ready_line_returned_when_child_exits_immediately_after_printing() -> None:
    """A child that prints READY and exits at once still yields its payload.

    The child-exit check runs before the read, so a gateway whose exit lands in
    that window would be reported as "exited before READY" even though the
    line was already in the pipe. That is a wall-clock race (flake class 2), not
    a verdict, so the exit path drains what the reader captured first.
    """
    fake = FakePopen([f'{READY_PREFIX}{{"port": 7, "token": "t"}}\n'.encode()])
    fake.returncode = 0  # already exited, as a fast gateway would be

    result = _wait_for_ready_line(fake, timeout=5.0, stderr_buffer=[])  # type: ignore[arg-type]

    assert result["port"] == 7


# ── terminate_pgid ──────────────────────────────────────────────────────


@_POSIX_ONLY
def test_terminate_pgid_noop_when_pid_gone() -> None:
    """A pid with no live process is a clean no-op (no exception)."""
    proc = subprocess.Popen(
        [sys.executable, "-c", "pass"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    # 30s: generous for `python -c pass`, but the package-builder fleet can
    # stall a fresh child process >5s under load (two consecutive Dry Run
    # failures on with TimeoutExpired at timeout=5).
    proc.wait(timeout=30)
    # Reaped: the group is empty, which counts as carried through teardown.
    assert terminate_pgid(proc.pid) is True


@_POSIX_ONLY
def test_terminate_pgid_sigkills_after_grace() -> None:
    """A process ignoring SIGTERM is SIGKILLed after the grace window.

    Mirrors ``test_terminate_falls_back_to_sigkill`` but exercises the
    pid-based primitive directly (the path an out-of-process supervisor
    takes). Handshakes on a READY line so the SIG_IGN handler is provably
    installed before the signal lands, avoiding a cold-host race.
    """
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import signal, sys, time;"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
            "print('READY', flush=True);"
            "time.sleep(60)",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        assert proc.stdout is not None
        ready_line = proc.stdout.readline()
        assert ready_line == b"READY\n", f"child did not signal ready: {ready_line!r}"

        terminate_pgid(proc.pid, grace=0.5)
        # terminate_pgid does not reap; the owning Popen does.
        proc.wait(timeout=2)
        assert proc.returncode == -signal.SIGKILL
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)


def _record_killpg(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, str]]:
    """Record every ``os.killpg`` the TEST thread makes: (signal, outcome).

    Other threads keep the real call untouched; the outcome is ``"ok"`` or the
    name of the exception the real call raised (and re-raises).
    """
    import threading

    caller = threading.get_ident()
    real_killpg = os.killpg
    sent: list[tuple[int, str]] = []

    def _killpg(pgid: int, sig: int) -> None:
        if threading.get_ident() != caller:
            return real_killpg(pgid, sig)
        try:
            real_killpg(pgid, sig)
        except OSError as exc:
            sent.append((sig, type(exc).__name__))
            raise
        sent.append((sig, "ok"))

    monkeypatch.setattr(os, "killpg", _killpg)
    return sent


@_POSIX_ONLY
def test_terminate_pgid_graceful_exit_returns_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    """A group that exits promptly on SIGTERM returns without burning ``grace``.

    Pins the in-loop group-liveness early-return (the graceful path): the poll
    sees the group gone and returns, so the grace window never runs out and no
    SIGKILL is sent.
    """
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    # Reap concurrently so the child doesn't linger as a zombie (a zombie's
    # GROUP still reads alive to killpg(pgid, 0) until reaped) — models the
    # out-of-process case where init reaps the reparented child promptly.
    import threading

    reaper = threading.Thread(target=proc.wait, daemon=True)
    reaper.start()
    sent = _record_killpg(monkeypatch)
    try:
        returned = terminate_pgid(proc.pid, grace=5.0)
        # SIGTERM, liveness probes, and the last probe found the group gone: the
        # early return ended the wait, never the grace deadline's SIGKILL.
        assert sent[0] == (signal.SIGTERM, "ok"), sent
        if sys.platform == "darwin" and sent[-1] == (0, "PermissionError"):
            # macOS answers EPERM for a group whose leader is an unreaped zombie;
            # the poll reads that as a group it may not signal and reports it unswept.
            assert returned is False, sent
        else:
            assert returned is True, sent
            assert sent[-1] == (0, "ProcessLookupError"), sent
        assert all(sig == 0 for sig, _ in sent[1:]), f"escalated past the grace poll: {sent}"
        reaper.join(timeout=2)
        assert proc.returncode == -signal.SIGTERM
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)


@_POSIX_ONLY
def test_terminate_pgid_grace_default_resolved_at_call_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Patching ``TERMINATE_GRACE_SECONDS`` affects the default grace.

    The default is a ``None`` sentinel resolved inside the call, so tests
    (and out-of-process callers) that patch the module constant are honored —
    matching the behavior documented on ``_terminate_process_group``.
    """
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import signal, sys, time;"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
            "print('READY', flush=True);"
            "time.sleep(60)",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline() == b"READY\n"
        # The test thread's clock moves only by the poll's own sleeps, so the time the
        # grace poll ran is the grace the call resolved, whatever the host's speed.
        import threading
        import types

        from kiro_crew.testing import harness as harness_mod

        caller = threading.get_ident()
        virtual = [0.0]

        def _monotonic() -> float:
            return virtual[0] if threading.get_ident() == caller else time.monotonic()

        def _sleep(seconds: float) -> None:
            if threading.get_ident() != caller:
                return time.sleep(seconds)
            virtual[0] += seconds

        monkeypatch.setattr(
            harness_mod, "time", types.SimpleNamespace(monotonic=_monotonic, sleep=_sleep)
        )
        with patch("kiro_crew.testing.harness.TERMINATE_GRACE_SECONDS", 0.5):
            terminate_pgid(proc.pid)  # default grace — must pick up the patch
        assert 0.5 <= virtual[0] < 0.5 + 0.1, f"grace poll ran {virtual[0]:.2f}s, not 0.5s"
        proc.wait(timeout=2)
        assert proc.returncode == -signal.SIGKILL
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)


@_POSIX_ONLY
def test_terminate_pgid_wait_hook_used_for_exit_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A supplied ``wait`` hook replaces the pid poll for exit detection.

    The Popen-owning caller passes ``proc.wait`` so a graceful exit is seen
    immediately (even as an unreaped zombie). The hook returning without
    ``TimeoutExpired`` must mean no SIGKILL is sent to the (gone) group.
    """
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    calls: list[float] = []

    def hook(timeout: float) -> None:
        calls.append(timeout)
        proc.wait(timeout=timeout)  # real handle-based wait — reaps too

    sent = _record_killpg(monkeypatch)
    try:
        terminate_pgid(proc.pid, grace=5.0, wait=hook)
        assert calls == [5.0], "wait hook not invoked with the grace window"
        # The hook returned on the exit, so the teardown neither polled out the grace
        # window nor escalated: SIGTERM, then at most the one group probe.
        assert sent[0] == (signal.SIGTERM, "ok"), sent
        assert all(sig == 0 for sig, _ in sent[1:]) and len(sent) <= 2, sent
        assert proc.returncode == -signal.SIGTERM  # graceful, not SIGKILL
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)


# ── _resolve_workspace_src / GatewayHandle / _drain_stderr ──────────────


def test_resolve_workspace_src_finds_package() -> None:
    """When run from inside the package, returns ``<pkg>/src``."""
    src = _resolve_workspace_src()
    assert (src / "kiro_crew" / "__init__.py").exists()


def test_gateway_handle_is_frozen() -> None:
    handle = GatewayHandle(
        url="http://localhost:1/?token=t",
        port=1,
        token="t",
        home=Path("/tmp/x"),
        proc=None,  # type: ignore[arg-type]
    )
    with pytest.raises(FrozenInstanceError):
        handle.port = 2  # type: ignore[misc]


def test_drain_stderr_accumulates() -> None:
    """``_drain_stderr`` reads from a stream into the buffer until EOF."""
    stream = io.BytesIO(b"first chunk\nsecond chunk\n")
    # ``_drain_stderr`` calls ``stream.read1(4096)``; ``BytesIO`` lacks
    # read1, so wire it manually for the test.
    stream.read1 = lambda n: stream.read(n)  # type: ignore[attr-defined,assignment]

    buffer: list[bytes] = []
    _drain_stderr(stream, buffer)

    assert b"".join(buffer) == b"first chunk\nsecond chunk\n"


# ── crash_dump_diagnostic: the loop-stall stack reaches the failure text ──

_DUMP_HEADER = (
    "# loop-stall crash dump — opened 20261010T034911Z\n"
    "# PID: 2407 @ runner/pid:[1] start=1\n"
    "# If thread stacks appear below, the event loop wedged and faulthandler fired.\n"
    "\n"
)


def _write_dump(home: Path, name: str, body: str) -> Path:
    dumps = home / "logs" / "crash-dumps"
    dumps.mkdir(parents=True, exist_ok=True)
    path = dumps / name
    path.write_text(_DUMP_HEADER + body, encoding="utf-8")
    return path


def test_crash_dump_diagnostic_is_empty_without_a_stalled_gateway(tmp_path: Path) -> None:
    """No dump directory, and the header-only sentinel every boot opens, both say
    nothing: the diagnostic must not invent a stall."""
    assert crash_dump_diagnostic(tmp_path) == ""
    _write_dump(tmp_path, "loopstall-20261010T034911Z.txt", "")
    assert crash_dump_diagnostic(tmp_path) == ""


def test_crash_dump_diagnostic_carries_the_newest_stack(tmp_path: Path) -> None:
    """A dump with thread stacks is folded in whole, newest first, under a header
    that names the file -- the frame the alarm caught is what a reader needs."""
    _write_dump(
        tmp_path,
        "loopstall-20261010T030000Z.txt",
        'Thread 0x01 (most recent call first):\n  File "old.py", line 1 in older\n',
    )
    older = tmp_path / "logs" / "crash-dumps" / "loopstall-20261010T030000Z.txt"
    os.utime(older, (1_000_000, 1_000_000))
    _write_dump(
        tmp_path,
        "loopstall-20261010T034911Z.txt",
        "Thread 0x7f (most recent call first):\n" '  File "memory.py", line 42 in wedged_frame\n',
    )
    text = crash_dump_diagnostic(tmp_path)
    assert text.startswith("\n--- loop-stall crash dump (loopstall-20261010T034911Z.txt) ---\n")
    assert "wedged_frame" in text
    assert "older" not in text


def test_crash_dump_diagnostic_replays_every_thread_uncapped(tmp_path: Path) -> None:
    """``faulthandler`` writes threads newest-first, so hundreds of idle workers
    sit between the top of the file and the one thread that matters. The
    diagnostic replays the wedged thread first and then EVERY other thread with
    the journal's 120-line / 8 KiB cap lifted: a loop thread caught at a syscall
    boundary is waiting for the GIL some OTHER thread holds, and that thread can
    be anywhere in the file."""
    workers = "".join(
        f"Thread 0x{n:04x} (most recent call first):\n"
        '  File "/usr/lib/python3.12/queue.py", line 171 in get\n'
        '  File "/usr/lib/python3.12/concurrent/futures/thread.py", line 90 in _worker\n'
        '  File "/usr/lib/python3.12/threading.py", line 1032 in _bootstrap\n'
        for n in range(400)
    )
    body = (
        "Timeout (0:00:25)!\n"
        + workers[: len(workers) // 2]
        + "Thread 0xbeef (most recent call first):\n"
        '  File "/usr/lib/python3.12/ctypes/__init__.py", line 379 in __init__\n'
        '  File "/home/u/src/kiro_crew/embeddings.py", line 700 in gil_holder\n'
        + workers[len(workers) // 2 :]
        + "Current thread 0xffff (most recent call first):\n"
        '  File "/usr/lib/python3.12/selectors.py", line 468 in select\n'
        '  File "/usr/lib/python3.12/asyncio/base_events.py", line 1961 in _run_once\n'
    )
    _write_dump(tmp_path, "loopstall-20261010T034911Z.txt", body)
    text = crash_dump_diagnostic(tmp_path)
    assert "truncated" not in text
    # Wedged thread first, and the holder buried mid-file is still there.
    assert text.index("in select") < text.index("gil_holder")
    # Nothing is dropped: 400 workers + the holder + the wedged thread.
    assert text.count("(most recent call first)") == 402
    assert len(text) > 8192 + 120


def test_gateway_diagnostics_include_the_crash_dump() -> None:
    """``GatewayHandle.diagnostics()`` on a spawned gateway reports the dump its
    watchdog left behind, next to the stderr and stdout tails."""
    fake_proc = _make_fake_proc_with_ready(
        '{"port": 51234, "token": "t-abc", "pid": 9876, "home": "/tmp/x"}'
    )
    with (
        patch("kiro_crew.testing.harness.subprocess.Popen", return_value=fake_proc),
        patch("kiro_crew.testing.harness._terminate_process_group", return_value=True),
        patch(
            "kiro_crew.testing.harness.platform_compat.process_descendants",
            return_value=[],
        ),
    ):
        with spawn_feature_gateway(fixture="empty") as handle:
            assert "loop-stall crash dump" not in handle.diagnostics()
            _write_dump(
                handle.home,
                "loopstall-20261010T034911Z.txt",
                "Thread 0x7f (most recent call first):\n"
                '  File "memory.py", line 42 in wedged_frame\n',
            )
            text = handle.diagnostics()
    assert "--- stderr (last) ---" in text
    assert "--- loop-stall crash dump (loopstall-20261010T034911Z.txt) ---" in text
    assert "wedged_frame" in text


# ── spawn_feature_gateway: orchestration with mocked Popen ──────────────


def _make_fake_proc_with_ready(payload: str) -> FakePopen:
    """Build a FakePopen that emits a READY line and has a working stderr."""
    proc = FakePopen([f"{READY_PREFIX}{payload}\n".encode()])
    proc.stderr = io.BytesIO(b"")
    proc.stderr.read1 = lambda n: proc.stderr.read(n)  # type: ignore[attr-defined,assignment]
    return proc


@pytest.mark.parametrize("body_fails", [False, True])
def test_spawn_feature_gateway_happy_path(body_fails: bool) -> None:
    """End-to-end with mocked subprocess: spawn → READY → teardown.

    Doesn't spin a real gateway (covered by the gated integration test);
    instead patches ``subprocess.Popen`` so the orchestration logic in
    ``spawn_feature_gateway`` runs end-to-end with controlled output.
    """
    fake_proc = _make_fake_proc_with_ready(
        '{"port": 51234, "token": "t-abc", "pid": 9876, "home": "/tmp/x"}'
    )

    terminated: dict[str, bool] = {"called": False}

    def fake_terminate(_proc: object, _known: object) -> bool:
        terminated["called"] = True
        return True  # the child exited, so the HOME may go

    captured_cmd: list[list[str]] = []
    captured_env: dict[str, str] = {}

    def fake_popen(cmd: list[str], **kwargs: object) -> FakePopen:
        captured_cmd.append(cmd)
        env = kwargs["env"]
        assert isinstance(env, dict)
        captured_env.update(env)
        return fake_proc

    with (
        patch("kiro_crew.testing.harness.subprocess.Popen", side_effect=fake_popen),
        patch(
            "kiro_crew.testing.harness._terminate_process_group",
            side_effect=fake_terminate,
        ),
        patch(
            "kiro_crew.testing.harness.platform_compat.process_descendants",
            return_value=[],
        ),
    ):
        with (
            pytest.raises(RuntimeError, match="body failed")
            if body_fails
            else contextlib.nullcontext()
        ):
            with spawn_feature_gateway(fixture="empty") as handle:
                assert handle.port == 51234
                assert handle.token == "t-abc"
                assert handle.url == "http://localhost:51234/?token=t-abc"
                assert handle.home.exists()  # tmp dir created by harness
                assert handle.teardown_confirmed is False
                captured_home = handle.home
                if body_fails:
                    raise RuntimeError("body failed")

    assert handle.teardown_confirmed is True
    assert terminated["called"] is True
    # Tmp home is cleaned up on context exit.
    assert not captured_home.exists()

    # Spawn invokes ``kirocrew gateway --test-mode --seed <fixture>`` —
    # seeding is atomic with gateway startup (no separate seed pass).
    assert captured_cmd, "Popen was not called"
    cmd_str = " ".join(captured_cmd[0])
    assert "gateway" in cmd_str
    assert "--test-mode" in cmd_str
    assert "--seed empty" in cmd_str
    assert "--approval reads" in cmd_str
    assert captured_env["KIROCREW_FAKE_ACP_TEST_MODE"] == "1"
    # ``crons`` defaults to False so the safe ``--no-crons`` flag is
    # included — a stray cron firing during an unrelated test is the
    # exact flake the default guards against.
    assert "--no-crons" in captured_cmd[0]


def test_spawn_feature_gateway_keeps_the_home_when_the_gateway_will_not_die() -> None:
    """A tree kill that did not end the gateway must not be followed by deleting
    the HOME it is still writing into. The harness logs the path and leaves it."""

    fake_proc = _make_fake_proc_with_ready(
        '{"port": 51234, "token": "t-abc", "pid": 9876, "home": "/tmp/x"}'
    )

    with (
        patch("kiro_crew.testing.harness.subprocess.Popen", return_value=fake_proc),
        patch(
            "kiro_crew.testing.harness._terminate_process_group",
            return_value=False,
        ),
        patch(
            "kiro_crew.testing.harness.platform_compat.process_descendants",
            return_value=[],
        ),
    ):
        with spawn_feature_gateway(fixture="empty") as handle:
            captured_home = handle.home

    try:
        assert handle.teardown_confirmed is False
        assert captured_home.exists(), "HOME was deleted under a gateway that did not exit"
    finally:
        import shutil

        from kiro_crew.testing.harness import harness_fake_kas_engine_dir, harness_workspace_root

        # The kept HOME's siblings are kept with it; this test removes all three.
        shutil.rmtree(captured_home, ignore_errors=True)
        shutil.rmtree(harness_workspace_root(captured_home), ignore_errors=True)
        shutil.rmtree(harness_fake_kas_engine_dir(captured_home), ignore_errors=True)


def test_spawn_feature_gateway_isolates_the_agent_spec_home() -> None:
    """The spawned gateway must write its agent specs under its OWN throwaway home.

    The gateway boot runs ``rebuild_agent_config``,
    which writes the managed MCP specs into ``kiro_agents_dir()``. With only
    ``KIROCREW_HOME`` isolated (the data home) and ``KIRO_HOME`` left at the default,
    that resolver names the operator's real machine-wide ``~/.kiro/agents`` -- and the
    spawned gateway is an ordinary (non-worktree) install, so ``agent.py``'s write
    guard takes the "writing its own shared home" branch and does NOT decline. It would
    then poison the real install's specs with this checkout's venv + a per-test data
    home, 403-ing every managed MCP call on the machine.

    The harness pins ``KIRO_HOME`` to ``<home>/kiro`` so ``kiro_agents_dir()`` resolves
    to exactly ``isolated_agents_dir(<home>)`` -- the dedicated dir the write guard's
    private-target exemption already lets an isolated instance own -- and the whole tree
    is removed with ``home`` on teardown.
    """
    from kiro_crew.config.paths import isolated_agents_dir

    fake_proc = _make_fake_proc_with_ready(
        '{"port": 51234, "token": "t-abc", "pid": 9876, "home": "/tmp/x"}'
    )
    captured_env: dict[str, str] = {}

    def fake_popen(cmd: list[str], **kwargs: object) -> FakePopen:
        env = kwargs["env"]
        assert isinstance(env, dict)
        captured_env.update(env)
        return fake_proc

    with (
        patch("kiro_crew.testing.harness.subprocess.Popen", side_effect=fake_popen),
        patch("kiro_crew.testing.harness._terminate_process_group"),
        patch(
            "kiro_crew.testing.harness.platform_compat.process_descendants",
            return_value=[],
        ),
    ):
        with spawn_feature_gateway(fixture="empty") as handle:
            data_home = handle.home

            # KIRO_HOME is set, points UNDER the gateway's throwaway data home, and is
            # NOT the operator's real kiro-cli home.
            assert "KIRO_HOME" in captured_env, "spawned gateway did not isolate KIRO_HOME"
            kiro_home = Path(captured_env["KIRO_HOME"])
            assert kiro_home == data_home / "kiro"
            real_home = Path.home() / ".kiro"
            assert kiro_home.resolve() != real_home.resolve()

            # The agents dir the gateway will write to (``<KIRO_HOME>/agents``) is
            # EXACTLY the write guard's private-target exemption for this instance's
            # own data home -- so the boot-time ``rebuild_agent_config`` is allowed to
            # write, but only into a directory this test rig owns and tears down.
            assert kiro_home / "agents" == isolated_agents_dir(data_home)

            # And the data home stays isolated too (unchanged by this fix).
            assert captured_env["KIROCREW_HOME"] == str(data_home)


def test_spawn_feature_gateway_explicit_host_inputs_are_child_scoped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import agent

    launcher_dir = tmp_path / "installed-bin"
    launcher_dir.mkdir()
    launcher = launcher_dir / ("kirocrew.exe" if platform_compat.IS_WINDOWS else "kirocrew")
    launcher.write_bytes(b"synthetic launcher, never executed")
    launcher.chmod(0o755)
    monkeypatch.setattr(agent, "_resolve_kirocrew_bin", lambda: str(launcher))
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))
    parent_path = os.environ["PATH"]
    fake_proc = _make_fake_proc_with_ready(
        '{"port": 51234, "token": "t-abc", "pid": 9876, "home": "/tmp/x"}'
    )
    captured: dict[str, object] = {}
    preflight: dict[str, object] = {}

    def fake_popen(cmd: list[str], **kwargs: object) -> FakePopen:
        captured.update(kwargs)
        return fake_proc

    def before_spawn(env: dict[str, str], cwd: Path) -> None:
        preflight["env"] = dict(env)
        preflight["cwd"] = cwd
        assert not captured, "preflight must precede gateway Popen"
        assert env["PATH"] == str(launcher_dir) + os.pathsep + parent_path
        # Model a durable POSIX install, even on Windows. The installer itself
        # must take the already-reachable branch, not create a host shim.
        with monkeypatch.context() as child:
            child.setenv("PATH", env["PATH"])
            child.setattr(platform_compat, "IS_WINDOWS", False)
            child.setattr(agent, "_in_linked_git_worktree", lambda _path: False)
            child.setattr(agent, "_in_ephemeral_tree", lambda _path: False)
            assert agent.ensure_kirocrew_on_path(tmp_path / "host-local-bin") is None
        assert not (tmp_path / "host-local-bin").exists()
        env["KIRO_HOME"] = "mutated-copy"

    binary = Path("/host/bin/kiro-cli")
    with (
        patch(
            "kiro_crew.testing.harness.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ),
        patch("kiro_crew.testing.harness.subprocess.Popen", side_effect=fake_popen),
        patch("kiro_crew.testing.harness._terminate_process_group"),
        patch(
            "kiro_crew.testing.harness.platform_compat.process_descendants",
            return_value=[],
        ),
    ):
        with spawn_feature_gateway(
            fixture="empty",
            kiro_bin=binary,
            before_spawn=before_spawn,
        ) as handle:
            data_home = handle.home

    env = captured["env"]
    assert isinstance(env, dict)
    assert env["KIRO_HOME"] == str(data_home / "kiro")
    assert env["KIROCREW_KIRO_BIN"] == str(binary)
    assert env["KIROCREW_HOME"] == str(data_home)
    assert env["KIRO_HOME"] == str(data_home / "kiro")
    assert Path(captured["cwd"]) == data_home.parent
    assert preflight["env"]["KIRO_HOME"] == str(data_home / "kiro")
    assert preflight["env"]["KIROCREW_KIRO_BIN"] == str(binary)
    assert preflight["cwd"] == data_home.parent
    assert Path(captured["cwd"]) == preflight["cwd"]
    assert Path(captured["cwd"]) != _resolve_workspace_src().parent
    assert env["PATH"] == preflight["env"]["PATH"]
    assert os.environ["PATH"] == parent_path


@pytest.mark.parametrize("candidate", ["kirocrew", "missing/kirocrew", "other-name"])
def test_explicit_binary_refuses_without_reachable_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, candidate: str
) -> None:
    from kiro_crew import agent

    launcher = "kirocrew" if candidate == "kirocrew" else str(tmp_path / candidate)
    if candidate == "other-name":
        Path(launcher).write_bytes(b"synthetic launcher, never executed")
        Path(launcher).chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))
    monkeypatch.setattr(agent, "_resolve_kirocrew_bin", lambda: launcher)
    with patch("kiro_crew.testing.harness.subprocess.Popen") as popen:
        with pytest.raises(GatewaySpawnError, match="kirocrew launcher"):
            with spawn_feature_gateway(kiro_bin="native-cli"):
                pytest.fail("unreachable launcher must prevent boot")
    popen.assert_not_called()


def test_spawn_feature_gateway_host_inputs_default_to_isolation() -> None:
    fake_proc = _make_fake_proc_with_ready(
        '{"port": 51234, "token": "t-abc", "pid": 9876, "home": "/tmp/x"}'
    )
    captured_env: dict[str, str] = {}

    def fake_popen(cmd: list[str], **kwargs: object) -> FakePopen:
        env = kwargs["env"]
        assert isinstance(env, dict)
        captured_env.update(env)
        return fake_proc

    with (
        patch("kiro_crew.testing.harness.subprocess.Popen", side_effect=fake_popen),
        patch("kiro_crew.testing.harness._terminate_process_group"),
        patch(
            "kiro_crew.testing.harness.platform_compat.process_descendants",
            return_value=[],
        ),
    ):
        with spawn_feature_gateway(fixture="empty") as handle:
            assert captured_env["KIRO_HOME"] == str(handle.home / "kiro")


def test_spawn_feature_gateway_crons_opt_in() -> None:
    """``crons=True`` drops ``--no-crons`` so the scheduler thread runs.

    Pins the API contract for cron-exercising tests (follow-up):
    setting ``crons=True`` MUST allow the gateway to start its scheduler;
    the harness has no other lever for tests that need ``cron_add`` /
    ``cron_remove`` to actually fire.
    """
    fake_proc = _make_fake_proc_with_ready(
        '{"port": 51234, "token": "t-abc", "pid": 9876, "home": "/tmp/x"}'
    )
    captured_cmd: list[list[str]] = []

    def fake_popen(cmd: list[str], **_kw: object) -> FakePopen:
        captured_cmd.append(cmd)
        return fake_proc

    with (
        patch("kiro_crew.testing.harness.subprocess.Popen", side_effect=fake_popen),
        patch("kiro_crew.testing.harness._terminate_process_group"),
        patch(
            "kiro_crew.testing.harness.platform_compat.process_descendants",
            return_value=[],
        ),
    ):
        with spawn_feature_gateway(fixture="empty", crons=True):
            pass

    assert captured_cmd, "Popen was not called"
    assert "--no-crons" not in captured_cmd[0]
    # Sanity: rest of the test-mode shape is unchanged
    assert "--test-mode" in captured_cmd[0]
    assert "--seed" in captured_cmd[0]


def test_parallel_spawns_get_distinct_homes_and_ports() -> None:
    """Two concurrent spawns must each get their own tmp home + port.

    Pins the PRD acceptance "parallel invocations don't share
    KIROCREW_HOME or port". Mocks Popen so each call returns a fake
    process emitting a different READY payload; the harness must
    propagate the distinct ports and create separate tmp dirs.
    """
    procs = iter(
        [
            _make_fake_proc_with_ready(
                '{"port": 50001, "token": "t-A", "pid": 1, "home": "/ignored"}'
            ),
            _make_fake_proc_with_ready(
                '{"port": 50002, "token": "t-B", "pid": 2, "home": "/ignored"}'
            ),
        ]
    )

    with (
        patch(
            "kiro_crew.testing.harness.subprocess.Popen",
            side_effect=lambda *a, **kw: next(procs),
        ),
        patch("kiro_crew.testing.harness._terminate_process_group"),
        patch(
            "kiro_crew.testing.harness.platform_compat.process_descendants",
            return_value=[],
        ),
    ):
        with spawn_feature_gateway(fixture="empty") as outer:
            with spawn_feature_gateway(fixture="empty") as inner:
                # Distinct ports propagated from the (different) READY lines.
                assert outer.port != inner.port
                # Each invocation gets its own tmp home directory.
                assert outer.home != inner.home
                assert outer.home.exists()
                assert inner.home.exists()


def test_default_timeout_constant() -> None:
    """Sanity check: default timeout is the documented 60s."""
    assert DEFAULT_READY_TIMEOUT == 60.0


# ── End-to-end (gated) ──────────────────────────────────────────────────


@pytest.mark.skipif(
    not os.environ.get("KIROCREW_HARNESS_INTEGRATION"),
    reason=(
        "Real-gateway integration test. Set KIROCREW_HARNESS_INTEGRATION=1 to run. "
        "Requires the composable-gateway CLI flags (--test-mode + --seed) to be "
        "present on the local feature branch."
    ),
)
def test_spawn_real_gateway_round_trip() -> None:
    """End-to-end: spawn, hit URL, exit, assert process is gone."""
    import urllib.error
    import urllib.request

    with spawn_feature_gateway(fixture="empty") as handle:
        assert handle.port > 0
        assert handle.token
        assert handle.home.exists()
        # Hit the dashboard root. ``urllib.request.urlopen`` follows
        # redirects automatically and raises ``HTTPError`` for any 4xx/5xx,
        # so the success path is just a 200 here. Auth-related rejections
        # surface as ``HTTPError`` and are also acceptable — what we're
        # really testing is that the gateway is reachable, not the
        # specific response policy of an unauthenticated request.
        req = urllib.request.Request(handle.url)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                assert resp.status == 200
        except urllib.error.HTTPError as exc:
            assert exc.code in (401, 403)
        proc = handle.proc

    # Outside the with-block: process is gone, home is removed.
    assert proc.poll() is not None
    assert not handle.home.exists()


# The Windows backend shim. Its whole job is to survive cmd.exe's own parsing,
# and every rule below was added because the naive spelling breaks on a real
# path -- so each one is asserted rather than left to the E2E run, which only
# ever sees the happy path on a runner whose paths are plain ASCII.
def test_the_backend_shim_is_the_module_path_itself_off_windows(tmp_path: Path) -> None:
    """No shim where none is needed: POSIX spawns the module file directly."""
    from kiro_crew.testing import harness as h

    with patch.object(h.platform_compat, "IS_WINDOWS", False):
        produced = h.fake_acp_backend_launcher(tmp_path)

    assert produced.name == "fake_acp_backend.py"
    assert not (tmp_path / "kiro-backend.cmd").exists()


def test_the_backend_shim_is_written_in_the_console_code_page() -> None:
    """The codec choice, pinned on its own because it cannot be exercised elsewhere.

    ``oem`` exists only on Windows, so a test that WRITES the shim can only assert
    the escaping rules (which are platform-independent) and not this. cmd.exe
    decodes a batch file in the console's OEM code page: ``ascii`` raises outright
    on a non-ASCII interpreter path, and ``utf-8`` hands cmd.exe mojibake for one.
    """
    from kiro_crew.testing import harness as h

    assert h.SHIM_ENCODING == "oem"


def test_the_backend_shim_doubles_percent_so_cmd_cannot_expand_the_path(tmp_path: Path) -> None:
    """``%`` is legal in a Windows path and is cmd.exe's variable sigil.

    An interpreter under a directory containing ``%`` would otherwise be
    substituted away and the shim would boot whatever the empty expansion named,
    or nothing at all. Doubling is what makes cmd.exe emit one literal ``%``.

    The codec is redirected because ``oem`` does not exist off Windows, and the
    rule under test is the ESCAPING, which is the same on every platform. The real
    codec is pinned by the test above, so nothing is lost by not using it here.
    """
    from kiro_crew.testing import harness as h

    interpreter = r"C:\tools\100%python\python.exe"
    with patch.object(h, "SHIM_ENCODING", "utf-8"):
        with patch.object(h.platform_compat, "IS_WINDOWS", True):
            with patch.object(h.sys, "executable", interpreter):
                produced = h.fake_acp_backend_launcher(tmp_path)

    assert produced.name == "kiro-backend.cmd"
    raw = produced.read_bytes()
    assert rb"100%%python" in raw, "each % must be doubled for cmd.exe"
    assert b"100%python" not in raw.replace(rb"100%%python", b""), "no bare % may survive"
    # Asserted on the BYTES: a text read applies universal newlines, so it cannot
    # see what cmd.exe actually reads, and CRLF is what cmd.exe needs to not
    # mis-parse the last line.
    assert raw.endswith(b"\r\n")


def test_the_backend_shim_refuses_a_path_cmd_cannot_quote(tmp_path: Path) -> None:
    """Refuse, rather than write a shim that boots a DIFFERENT path.

    A double quote or a newline in the interpreter path cannot be escaped inside
    a batch file, so the alternatives are a loud harness error or a silent boot of
    the wrong executable. The message has to name the path, because the operator
    cannot see the generated file.
    """
    from kiro_crew.testing import harness as h

    for hostile in ('C:\\to"ols\\python.exe', "C:\\tools\\py\nthon.exe"):
        with patch.object(h.platform_compat, "IS_WINDOWS", True):
            with patch.object(h.sys, "executable", hostile):
                with pytest.raises(GatewaySpawnError) as excinfo:
                    h.fake_acp_backend_launcher(tmp_path)

        assert "cannot quote" in str(excinfo.value)
        assert not (
            tmp_path / "kiro-backend.cmd"
        ).exists(), "a refused shim must leave no file behind for a later run to pick up"


class TestTeardownDoesNotTrustTheRootsExit:
    """An exited root is not a tree that is gone, and teardown must not say it is.

    The caller spends this verdict on whether it may ``rmtree`` the gateway's HOME.
    A gateway that crashes mid-test while a child it spawned keeps running would,
    with a ``proc.poll()`` short-circuit, be reported as fully torn down and the
    directory removed under a live writer.
    """

    class _ExitedProc:
        pid = 4242
        returncode = 1

        def poll(self):
            return 1

        def wait(self, timeout=None):
            return 1

    class _LiveProc:
        pid = 4242
        returncode = None

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

    def test_the_windows_sweep_still_runs_for_an_exited_root(self, monkeypatch) -> None:
        from kiro_crew.testing import harness as h

        swept: list[int] = []
        monkeypatch.setattr(h.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(
            h,
            "_terminate_process_tree_windows",
            lambda p, known=None: swept.append(p.pid) or True,
        )

        verdict = h._terminate_process_group(self._ExitedProc())

        assert swept == [4242], "the descendant sweep must not be skipped for a dead root"
        assert verdict is False, "an exited root cannot certify the HOME as safe to remove"

    def test_an_exited_root_with_no_snapshot_never_calls_killpg(self, monkeypatch) -> None:
        """A recycled root pid cannot be used as a process-group identity."""
        from kiro_crew.testing import harness as h

        calls: list[tuple[int, int]] = []
        monkeypatch.setattr(h.platform_compat, "IS_WINDOWS", False)
        # raising=False: this pins the POSIX path under a pinned IS_WINDOWS=False,
        # and the test also runs on Windows, where ``os`` has no ``killpg`` to
        # replace -- the recorder is installed there rather than swapped in.
        monkeypatch.setattr(
            h.os, "killpg", lambda pgid, sig: calls.append((pgid, sig)), raising=False
        )

        verdict = h._terminate_process_group(self._ExitedProc(), {})

        assert calls == []
        assert verdict is False, "an exited root cannot certify the HOME as safe to remove"

    def test_the_group_teardowns_own_answer_is_the_verdict(self, monkeypatch) -> None:
        """Reaping the leader says nothing about the group, and the group is the verdict.

        The caller spends this answer on whether it may ``rmtree`` the gateway's
        HOME, so a group teardown that could not carry itself out must read as a
        tree that is NOT gone — the same way the Windows sibling above takes its
        verdict from the sweep rather than from the root's exit. The group
        teardown polls the group itself, so its answer is read rather than
        re-probed here.
        """
        from kiro_crew.testing import harness as h

        monkeypatch.setattr(h.platform_compat, "IS_WINDOWS", False)
        monkeypatch.setattr(h.platform_compat, "process_descendants", lambda pid: [])
        monkeypatch.setattr(
            h, "terminate_pgid", lambda pid, grace=None, pgid=None, wait=None: False
        )

        verdict = h._terminate_process_group(self._LiveProc())

        assert verdict is False, (
            "a group teardown that could not certify itself must not be reported as a "
            "torn-down tree; the caller would rmtree the HOME under a live writer"
        )

    def test_a_live_root_names_its_process_group_explicitly(self, monkeypatch) -> None:
        """The group id is passed rather than derived through another pid lookup."""
        from kiro_crew.testing import harness as h

        seen: list[object] = []
        monkeypatch.setattr(h.platform_compat, "IS_WINDOWS", False)
        monkeypatch.setattr(h.platform_compat, "process_descendants", lambda pid: [])
        monkeypatch.setattr(h, "_await_group_gone", lambda pgid: True)
        monkeypatch.setattr(
            h,
            "terminate_pgid",
            lambda pid, grace=None, pgid=None, wait=None: (seen.append(pgid), True)[1],
        )

        h._terminate_process_group(self._LiveProc())

        assert seen == [4242], (
            "the caller spawned with start_new_session=True, so it knows the group id "
            "and must name it rather than leave it to be looked up"
        )

    @pytest.mark.parametrize("escaped_ended", [True, False])
    def test_a_live_roots_verdict_waits_on_its_escaped_descendants(
        self, monkeypatch, escaped_ended: bool
    ) -> None:
        """With the group gone, a saved child outside it still decides the verdict.

        A descendant in another process group is out of the group kill's reach, so
        after the group is gone it is handed to ``_end_escaped_descendants`` with its
        recorded token. One still alive there keeps the HOME, because it can still be
        writing into it.
        """
        from kiro_crew.testing import harness as h

        ended: list[dict[int, str]] = []
        monkeypatch.setattr(h.platform_compat, "IS_WINDOWS", False)
        monkeypatch.setattr(h.platform_compat, "process_descendants", lambda pid: [])
        monkeypatch.setattr(h.platform_compat, "pgroup_of", lambda pid: 7)
        monkeypatch.setattr(h, "terminate_pgid", lambda pid, grace=None, pgid=None, wait=None: True)
        monkeypatch.setattr(h, "_await_group_gone", lambda pgid: True)
        monkeypatch.setattr(
            h,
            "_end_escaped_descendants",
            lambda escaped: (ended.append(dict(escaped)), escaped_ended)[1],
        )

        verdict = h._terminate_process_group(self._LiveProc(), {5151: "token"})

        assert ended == [{5151: "token"}], (
            "the saved child in group 7 must be handed to _end_escaped_descendants "
            "with its recorded token"
        )
        assert verdict is escaped_ended


@_POSIX_ONLY
@pytest.mark.parametrize("host", ["pidfd", "no-wrapper", "no-pidfd"])
def test_escaped_descendant_with_a_different_identity_is_not_killed(
    host: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A saved pid now held by another process is left running.

    The snapshot's token stands in for a descendant that exited and whose pid
    was reissued: the live process at that pid has a different creation time.
    """
    if host == "no-wrapper":
        monkeypatch.delattr(os, "pidfd_open", raising=False)
    if host == "no-pidfd":
        monkeypatch.setattr(harness, "_pidfd_sigkill_if_identity_matches", lambda *_args: False)
    pinned = host != "no-pidfd" and _process_group_supervisor.can_reap()
    sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
    stranger = subprocess.Popen(sleeper, cwd=tmp_path)
    try:
        assert harness._pidfd_sigkill_if_identity_matches(stranger.pid, "no") is pinned
        assert platform_compat.process_start_time(stranger.pid) not in (None, "not-its-token")
        assert _end_escaped_descendants({stranger.pid: "not-its-token"}) is True
        assert stranger.poll() is None, "teardown killed a process it could not identify"
    finally:
        stranger.kill()
        stranger.wait(timeout=10)


@_POSIX_ONLY
def test_a_refused_pidfd_still_kills_a_matching_descendant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A host whose kernel refuses pidfd_open falls back to the re-checked kill."""

    def refused(_pid: int) -> int:
        raise OSError(errno.ENOSYS, "pidfd_open not implemented")

    monkeypatch.setattr(os, "pidfd_open", refused, raising=False)
    # A grandchild, so its parent exits and init reaps it: no zombie of ours
    # keeps its identity readable after the kill.
    parent = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import subprocess, sys\n"
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "print(c.pid, flush=True)\n",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert parent.stdout is not None
    grandchild = int(parent.stdout.readline().strip())
    parent.wait(timeout=10)
    token = platform_compat.process_start_time(grandchild)
    assert token is not None
    try:
        assert _end_escaped_descendants({grandchild: token}) is True
        assert not platform_compat.pid_exists(grandchild), "a refused pidfd skipped the kill"
    finally:
        _end_descendant_pinned(grandchild, token)


@_POSIX_ONLY
def test_dead_root_ends_saved_in_group_child() -> None:
    """A saved in-group child is ended without trusting the dead root's pgid."""
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import subprocess, sys\n"
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "print(c.pid, flush=True)\n",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    assert proc.stdout is not None
    child_pid = int(proc.stdout.readline().strip())
    token = platform_compat.process_start_time(child_pid)
    assert token is not None
    proc.wait(timeout=10)
    try:
        assert _terminate_process_group(proc, {child_pid: token}) is False
        assert not platform_compat.pid_exists(child_pid), "the saved child outlived teardown"
    finally:
        _end_descendant_pinned(child_pid, token)
        with contextlib.suppress(OSError):
            proc.kill()
        proc.wait(timeout=10)


@_POSIX_ONLY
def test_terminate_preserves_home_after_root_exits() -> None:
    """A saved detached child ends, but a crashed root cannot certify cleanup.

    Reparenting removes the child from a teardown-time descendant walk. The
    pinned snapshot still lets teardown end that child, while the fail-closed
    verdict keeps the scratch HOME because later descendants are unknowable.
    """
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import subprocess, sys, time\n"
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
            " start_new_session=True)\n"
            "print(c.pid, flush=True)\n"
            "sys.stdin.readline()",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    assert proc.stdout is not None
    assert proc.stdin is not None
    escaped_pid = int(proc.stdout.readline().strip())
    token = platform_compat.process_start_time(escaped_pid)
    assert token is not None
    assert escaped_pid in platform_compat.process_descendants(proc.pid)
    try:
        proc.stdin.write(b"exit\n")
        proc.stdin.flush()
        proc.wait(timeout=10)
        assert escaped_pid not in platform_compat.process_descendants(proc.pid)

        assert _terminate_process_group(proc, {escaped_pid: token}) is False
        assert not platform_compat.pid_exists(escaped_pid), "the saved child outlived teardown"
    finally:
        _end_descendant_pinned(escaped_pid, token)
        with contextlib.suppress(OSError):
            proc.kill()
        proc.wait(timeout=10)


def test_preflight_runs_after_seed_and_preserves_its_files(
    tmp_path, monkeypatch, nonbundled_python_with_user_site
):
    """A native whoami/config preflight may legitimately populate private state."""
    from kiro_crew.seed import seed

    events = []
    proc = _make_fake_proc_with_ready('{"port": 51234, "token": "synthetic"}')

    def seed_child(argv, **kwargs):
        assert argv[1:3] == ["-s", "-c"]
        assert argv[-1] == "minimal"
        seed_source = argv[argv.index("-c") + 1]
        assert "replace" not in seed_source
        home = Path(kwargs["env"]["KIROCREW_HOME"])
        assert not any(home.iterdir())
        with monkeypatch.context() as child:
            child.setenv("KIROCREW_HOME", str(home))
            seed("minimal")  # Actual seed guard and fixture copy, no replacement.
        events.append("seed")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def preflight(env, cwd):
        home = Path(env["KIROCREW_HOME"])
        assert (home / "fixture.yaml").is_file(), "preflight ran before fixture seeding"
        settings = Path(env["KIRO_HOME"]) / "settings" / "cli.json"
        settings.parent.mkdir(parents=True)
        settings.write_text("{}", encoding="utf-8")
        events.append("preflight")

    def popen(cmd, **kwargs):
        assert "--seed" not in cmd and "--seed-replace" not in cmd
        assert (Path(kwargs["env"]["KIRO_HOME"]) / "settings" / "cli.json").is_file()
        events.append("boot")
        return proc

    with (
        patch("kiro_crew.testing.harness.subprocess.run", side_effect=seed_child),
        patch("kiro_crew.testing.harness.subprocess.Popen", side_effect=popen),
        patch("kiro_crew.testing.harness._terminate_process_group", return_value=True),
        patch("kiro_crew.testing.harness.platform_compat.process_descendants", return_value=[]),
    ):
        with spawn_feature_gateway(fixture="minimal", before_spawn=preflight) as handle:
            home = handle.home
    assert events == ["seed", "preflight", "boot"]
    assert not home.exists()


def test_failed_preflight_seed_never_calls_preflight_or_gateway():
    called = []
    with (
        patch(
            "kiro_crew.testing.harness.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2, "", "seed refused"),
        ),
        patch("kiro_crew.testing.harness.subprocess.Popen") as popen,
        pytest.raises(GatewaySpawnError, match="seed refused"),
    ):
        with spawn_feature_gateway(before_spawn=lambda *_args: called.append(True)):
            pytest.fail("failed seed reached gateway")
    assert called == []
    popen.assert_not_called()


@pytest.mark.parametrize("field", ["command", "argv", "args", "executable"])
def test_gateway_launcher_rejects_command_input(tmp_path, monkeypatch, field):
    from kiro_crew.testing import harness

    with patch.object(harness.subprocess, "Popen") as spawn:
        with pytest.raises(TypeError, match="unexpected keyword"):
            harness._launch_gateway(
                tmp_path,
                {},
                fixture=None,
                approval="reads",
                crons=False,
                **{field: "request-supplied-command"},
            )
        spawn.assert_not_called()


def test_gateway_launcher_fixed_command_and_restart_seed(
    tmp_path, nonbundled_python_with_user_site
):
    from kiro_crew.testing import harness

    env = {"KIROCREW_HOME": str(tmp_path)}
    with patch.object(harness.subprocess, "Popen") as spawn:
        for fixture in ("minimal", None):
            harness._launch_gateway(tmp_path, env, fixture=fixture, approval="reads", crons=False)
            cmd = spawn.call_args.args[0]
            expected = [
                sys.executable,
                "-s",
                "-P",
                "-m",
                "kiro_crew",
                "gateway",
                "--test-mode",
            ]
            if fixture is not None:
                expected += ["--seed", fixture]
            assert cmd == expected + ["--approval", "reads", "--no-crons"]
            assert spawn.call_args.kwargs["cwd"] == tmp_path.parent
            assert spawn.call_args.kwargs["env"] is env
            assert spawn.call_args.kwargs["start_new_session"] == platform_compat.IS_POSIX
            assert (
                spawn.call_args.kwargs["creationflags"] == platform_compat.CREATE_NEW_PROCESS_GROUP
            )


# harness_environment: the one download switch, and the pins that never move.


def test_harness_environment_skips_the_model_download_by_default(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("KIROCREW_SKIP_MODEL_DOWNLOAD", raising=False)
    monkeypatch.delenv("KIROCREW_SKIP_APP_STORE_FETCH", raising=False)
    env = harness_environment(tmp_path, tmp_path / "src")
    assert env["KIROCREW_SKIP_MODEL_DOWNLOAD"] == "1"
    # The app store stays off the network: the browser specs' Discover page
    # must not wait on the live CDN.
    assert env["KIROCREW_SKIP_APP_STORE_FETCH"] == "1"
    # No KAS engine download at each fresh-home boot.
    from kiro_crew.acp.kas_engine_startup import SKIP_ENGINE_INSTALL_ENV

    assert env[SKIP_ENGINE_INSTALL_ENV] == "1"
    # The checkout the gateway imports is no install root, so no update modal.
    from kiro_crew.platform.update_capability import NO_CHECKOUT_ROOT_ENV

    assert env[NO_CHECKOUT_ROOT_ENV] == "1"
    assert env["KIROCREW_HOME"] == str(tmp_path)
    assert env["KIRO_HOME"] == str(tmp_path / "kiro")
    assert env["PYTHONUNBUFFERED"] == "1"
    # The adoption pin table is the test's own, absent and so empty: a harness
    # boot never fetches a shipped pin from GitHub.
    from kiro_crew.apps.builtin_adoption_pins import HARNESS_PINS_ENV

    pins = Path(env[HARNESS_PINS_ENV])
    assert pins.parent == tmp_path and not pins.exists()


def test_harness_environment_pins_the_adoption_table_over_an_inherited_one(
    tmp_path, monkeypatch
) -> None:
    from kiro_crew.apps.builtin_adoption_pins import HARNESS_PINS_ENV

    monkeypatch.setenv(HARNESS_PINS_ENV, "/operator/pins.json")
    env = harness_environment(tmp_path, tmp_path / "src")
    assert env[HARNESS_PINS_ENV] == str(tmp_path / "harness-adoption-pins.json")


def test_harness_environment_can_arm_the_download_path_for_one_gateway(
    tmp_path, monkeypatch
) -> None:
    # An inherited skip must not quietly re-arm itself: the evidence driver that
    # asks for the production download path is the only caller of False.
    monkeypatch.setenv("KIROCREW_SKIP_MODEL_DOWNLOAD", "1")
    monkeypatch.setenv("KIROCREW_EMBED_MODEL_URL", "https://127.0.0.1:9/never-served.gguf")
    env = harness_environment(tmp_path, tmp_path / "src", skip_model_download=False)
    assert "KIROCREW_SKIP_MODEL_DOWNLOAD" not in env
    # Supported production knobs exported by the test process reach the gateway.
    assert env["KIROCREW_EMBED_MODEL_URL"] == "https://127.0.0.1:9/never-served.gguf"
    # The isolation the harness exists for is not negotiable through the switch.
    assert env["KIROCREW_HOME"] == str(tmp_path)
    assert env["KIRO_HOME"] == str(tmp_path / "kiro")
    assert env["KIROCREW_SKIP_APP_STORE_FETCH"] == "1"


def test_harness_environment_pins_home_over_an_inherited_one(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_HOME", "/operator/real/home")
    monkeypatch.setenv("KIRO_HOME", "/operator/real/kiro")
    monkeypatch.setenv("KIROCREW_WORKSPACE", "/operator/real/workspace")
    for skip in (True, False):
        env = harness_environment(tmp_path, tmp_path / "src", skip_model_download=skip)
        assert env["KIROCREW_HOME"] == str(tmp_path)
        assert env["KIRO_HOME"] == str(tmp_path / "kiro")
        assert env["KIROCREW_WORKSPACE"] == str(harness_workspace_root(tmp_path))


def test_harness_environment_puts_the_workspace_root_beside_the_home(tmp_path, monkeypatch) -> None:
    # Outside the suite's floor nothing exports KIROCREW_WORKSPACE, and the fresh
    # home has no saved workspace_dir, so the gateway's workspace_root() would fall
    # back to the platform default under the real HOME. Inside the home, the
    # essential-context guard would refuse every chat folder as managed state.
    monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    os_home = tmp_path / "os-home"
    monkeypatch.setenv("HOME", str(os_home))
    monkeypatch.setenv("USERPROFILE", str(os_home))
    home = tmp_path / "harness-home"
    env = harness_environment(home, tmp_path / "src")
    for name in ("KIROCREW_HOME", "KIROCREW_WORKSPACE"):
        monkeypatch.setenv(name, env[name])
    from kiro_crew.config.loader import workspace_root
    from kiro_crew.member_essential_context import _refuse_managed_source

    root = workspace_root()
    assert root == harness_workspace_root(home).resolve()
    assert not root.is_relative_to(home.resolve())
    _refuse_managed_source(root / "dashboard_chat")
    assert not os_home.exists()


def test_restart_without_a_supervisor_is_refused_with_the_download_switch() -> None:
    handle = GatewayHandle(url="http://localhost:1/?token=t", port=1, token="t", home=Path("."), proc=FakePopen([]))  # type: ignore[arg-type]
    with pytest.raises(GatewaySpawnError):
        handle.restart(skip_model_download=False)


def test_restart_changes_only_download_switch_and_keeps_environment(monkeypatch):
    monkeypatch.setenv("KIROCREW_EMBED_MODEL_URL", "https://127.0.0.1:9/original.gguf")
    launches = []

    def fake_launch(_home, env, **_kwargs):
        launches.append(dict(env))
        return _make_fake_proc_with_ready(
            '{"port": 51234, "token": "fixture-token", "pid": 9876, "home": "/fixture"}'
        )

    with (
        patch("kiro_crew.testing.harness._launch_gateway", side_effect=fake_launch),
        patch("kiro_crew.testing.harness._terminate_process_group", return_value=True),
        patch("kiro_crew.testing.harness.platform_compat.process_descendants", return_value=[]),
    ):
        with spawn_feature_gateway(fixture="empty") as handle:
            monkeypatch.setenv("KIROCREW_EMBED_MODEL_URL", "https://127.0.0.1:9/changed.gguf")
            handle = handle.restart(skip_model_download=False)
            handle = handle.restart()
            handle.restart(skip_model_download=True)
    assert [env.get("KIROCREW_SKIP_MODEL_DOWNLOAD") for env in launches] == ["1", None, None, "1"]
    snapshots = [
        {k: v for k, v in env.items() if k != "KIROCREW_SKIP_MODEL_DOWNLOAD"} for env in launches
    ]
    assert all(env == snapshots[0] for env in snapshots)


def test_restart_tracks_each_tree_teardown_and_keeps_scratch_cwd():
    launches = []

    def fake_popen(cmd, **kwargs):
        launches.append(kwargs)
        return _make_fake_proc_with_ready('{"port": 51234, "token": "fixture-token"}')

    with (
        patch.object(harness.subprocess, "Popen", side_effect=fake_popen),
        patch.object(harness, "_terminate_process_group", return_value=True),
        patch.object(harness.platform_compat, "process_descendants", return_value=[]),
    ):
        with spawn_feature_gateway(fixture="empty") as first:
            second = first.restart()
            assert first.teardown_confirmed
            assert not second.teardown_confirmed
            assert first.home == second.home
            assert all(Path(call["cwd"]) == first.home.parent for call in launches)
            assert all(Path(call["cwd"]) != _resolve_workspace_src().parent for call in launches)
        assert second.teardown_confirmed
    assert not first.home.exists()
