"""Run a short-lived harness child whose time limit starts when the child does.

A version or read-back child of a harness behind the Windows harness mask is started
through the mask's launcher, which labels every hidden path before it starts the
child. That labelling can outlast the child's own short limit on a large data home,
so here the child's limit starts at the launcher's ``STARTED_LINE``, and the
labelling gets its own bound (``WINDOWS_MASK_PREPARE_TIMEOUT_SECS``). Any other argv
runs exactly as ``platform_compat.run_killing_tree_on_timeout`` runs it.
"""

from __future__ import annotations

import subprocess
import threading
import time
from collections import deque
from collections.abc import Sequence
from typing import IO, Any

from kiro_crew import platform_compat, sandbox_windows
from kiro_crew.sandbox_windows_launcher import STARTED_LINE

#: How long the launcher may label its hidden paths before it starts the child. The
#: walk opens every entry below every hidden folder, which takes minutes on a large
#: data home.
WINDOWS_MASK_PREPARE_TIMEOUT_SECS = 600.0
#: How often the wait for the launcher's line also checks that the launcher is alive.
_STARTED_POLL_SECS = 0.05
#: Bound on collecting the output once the child has exited or its tree was killed.
_DRAIN_SECS = 5.0
_STDOUT_MAX_CHARS = 1024 * 1024
_STDERR_TAIL_CHARS = 64 * 1024
_READ_CHARS = 64 * 1024
STDERR_DISCARDED = f"stderr withheld: the child wrote more than {_STDERR_TAIL_CHARS} characters"


class ChildOutputRefused(subprocess.SubprocessError):
    pass


def run_harness_child(
    argv: Sequence[str], *, timeout: float, **kwargs: Any
) -> subprocess.CompletedProcess[str]:
    """Run *argv* to completion with its output captured as text.

    *timeout* bounds the child itself. Behind the mask's launcher it is counted from
    the launcher's started line, plus as long as the labelling before that line took,
    and the labelling is bounded on its own; a launcher that exits first (a refusal)
    returns its exit code and stderr. Raises
    ``subprocess.TimeoutExpired`` after killing the whole tree when either bound runs
    out. A child whose stdout passes ``_STDOUT_MAX_CHARS`` raises
    ``ChildOutputRefused``, and a stderr longer than ``_STDERR_TAIL_CHARS`` comes back
    as ``STDERR_DISCARDED``. *kwargs*
    go to ``subprocess.Popen`` and must not set the output streams.
    """
    if not sandbox_windows.launches_mask(argv):
        return platform_compat.run_killing_tree_on_timeout(
            list(argv), capture_output=True, timeout=timeout, **kwargs
        )
    proc = subprocess.Popen(list(argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
    stdout: list[str] = []
    stderr: deque[str] = deque()
    started = threading.Event()
    overflow = threading.Event()
    discarded = threading.Event()
    readers = [
        threading.Thread(target=_read_all, args=(proc.stdout, stdout, overflow), daemon=True),
        threading.Thread(
            target=_read_stderr, args=(proc.stderr, stderr, started, discarded), daemon=True
        ),
    ]
    bound = WINDOWS_MASK_PREPARE_TIMEOUT_SECS
    try:
        for reader in readers:
            reader.start()
        spawned = time.monotonic()
        while not started.wait(_STARTED_POLL_SECS) and proc.poll() is None:
            if time.monotonic() - spawned >= bound:
                raise subprocess.TimeoutExpired(list(argv), bound)
        # The launcher notices the child's exit only between keeper ticks, and a tick
        # can walk the hidden trees again, so the child also gets as long as the walk
        # before the start took.
        bound = timeout + (time.monotonic() - spawned)
        proc.wait(timeout=bound)
    except subprocess.TimeoutExpired:
        platform_compat.kill_popen_tree(proc)
        _drain(proc, readers)
        raise subprocess.TimeoutExpired(
            list(argv),
            round(bound, 1),
            output="".join(stdout),
            stderr=_stderr_text(stderr, discarded),
        ) from None
    except BaseException:
        platform_compat.kill_popen_tree(proc)
        _drain(proc, readers)
        raise
    _drain(proc, readers)
    if any(reader.is_alive() for reader in readers):
        raise ChildOutputRefused("the child's output did not close after it exited")
    if overflow.is_set():
        raise ChildOutputRefused(
            f"the child wrote more than {_STDOUT_MAX_CHARS} characters to stdout"
        )
    return subprocess.CompletedProcess(
        list(argv), proc.returncode, "".join(stdout), _stderr_text(stderr, discarded)
    )


def _stderr_text(stderr: deque[str], discarded: threading.Event) -> str:
    text = "".join(stderr)
    return STDERR_DISCARDED if discarded.is_set() else text


def _read_all(stream: IO[str] | None, into: list[str], overflow: threading.Event) -> None:
    if stream is None:
        return
    kept = 0
    while chunk := stream.read(_READ_CHARS):
        kept += len(chunk)
        if kept > _STDOUT_MAX_CHARS:
            overflow.set()
            into.clear()
        else:
            into.append(chunk)


def _read_stderr(
    stream: IO[str] | None,
    into: deque[str],
    started: threading.Event,
    discarded: threading.Event,
) -> None:
    if stream is None:
        return
    kept = 0
    while line := stream.readline(_STDERR_TAIL_CHARS):
        if not started.is_set() and line.rstrip("\r\n") == STARTED_LINE:
            started.set()
            continue
        into.append(line)
        kept += len(line)
        while kept > _STDERR_TAIL_CHARS:
            discarded.set()
            kept -= len(into.popleft())


def _drain(proc: subprocess.Popen[str], readers: list[threading.Thread]) -> None:
    deadline = time.monotonic() + _DRAIN_SECS
    for reader in readers:
        if reader.ident is not None:
            reader.join(max(0.0, deadline - time.monotonic()))
    try:
        proc.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        pass
    if any(reader.is_alive() for reader in readers):
        return
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            stream.close()
