"""A long-lived sandboxed child an app's own code starts (App Kit seam level 29).

``start_sandboxed_child`` is the spawned-backend spelling, for the app the gateway
named in ``KIROCREW_APP_NAME``; ``ctx.start_sandboxed_child`` is the in-process one,
for the context's own name. Both are :func:`start_child`, which runs the program in
the same sandbox chokepoint as ``run_sandboxed_async`` and hands back a
:class:`SandboxedChild`: a handle to a child that keeps running while the app reads its
output a line at a time, until it exits, its timeout passes or the app stops it.

What the handle can do, and nothing else (the restricted handle the long-lived-child
ruling allows):

* **Same sandbox.** The ``standard`` or ``strict`` tier, or the install's own tier
  for ``INSTALL_SANDBOX_MODE`` (seam level 69), through
  ``sandbox.sandboxed_spawn_argv``, with ``extra_hidden_dirs``,
  ``hide_data_home_secrets``, ``hide_data_home`` (seam level 71) and ``hide_kiro_home``
  (seam level 94) checked as ``run_sandboxed_async`` checks them, and no option that
  lifts a mask. With ``hide_data_home`` the child starts in its resolved ``cwd``, the one
  directory of the data home it keeps when that sits strictly inside this app's own
  ``data_dir``. The environment defaults to ``minimal_env()``, never this process's whole
  one.
* **Fixed resource ceiling.** The rlimit profile the app's own backend gets
  (``builtin_host_grants.build_rlimit_apps``), applied after ``exec``; on Linux the
  chokepoint's cgroup scope, on Windows a Job object with the operator's process and
  memory ceilings. The app chooses none of it.
* **Bounded, redacted output.** Each pipe is read in 64 KiB steps through the
  streaming credential redactor (``security.StreamRedactor`` over
  ``platform.redact_via_context``, so a companion's patterns apply), cut into lines of
  at most ``max_line_chars``, and queued up to ``max_buffered_lines``. A full queue
  stops the reads, so the pipe's own flow control holds the child back; memory never
  grows with the output. Past ``max_output_bytes`` in all, the child is stopped.
* **A stop that ends only its own tree.** On Linux the child runs under the
  process-group supervisor (``_process_group_supervisor``), which leads a group of its
  own and holds the read end of a control pipe whose write end only this handle has.
  Closing it, or this process exiting for any reason, makes the supervisor end every
  member of its group, each pinned by a ``pidfd`` before it is signalled (SIGTERM,
  ``stop_grace``, SIGKILL), and once the command exits it ends what the command left
  in the group. On Windows the child starts suspended in a Job with
  ``KILL_ON_JOB_CLOSE`` that only this handle holds: a stop terminates the Job, and
  this process exiting closes it. Where neither holds (macOS, or a Linux host that
  refuses ``pidfd_open``), the start is refused with ``unsupported_host``.
* **No pid and no port.** The handle exposes no process id, no signal, no listening
  port and no port forward; nothing here reads or kills a process by number.

A descendant that leaves the child's process group with ``setsid()`` is outside the
group, as it is for ``run_sandboxed_async``: it is not ended by a stop, and while it
holds the output open the handle waits ``_EXIT_DRAIN_SECS`` after the child exits and
then closes its end of the pipes.
"""

from __future__ import annotations

import asyncio
import codecs
import collections
import contextlib
import logging
import os
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew import _process_group_supervisor, platform_compat, sandbox, supervised_tree
from kiro_crew.apps import sandboxed_child_host as host
from kiro_crew.apps.backend_sdk import _platform, spawn
from kiro_crew.apps.backend_sdk.audit import APP_NAME_ENV, spawned_app_name

if TYPE_CHECKING:
    from kiro_crew.apps.context import AppContext

__all__ = ["SandboxedChild", "SandboxedChildRefused", "start_sandboxed_child"]

logger = logging.getLogger(__name__)

#: Raised when the grant, the owner's enable or the host refuses a start.
SandboxedChildRefused = host.SandboxedChildRefused

#: Bytes one read of a pipe takes, so one allocation is bounded.
_PIPE_CHUNK_BYTES = 64 * 1024

DEFAULT_MAX_LINE_CHARS = 64 * 1024
MAX_LINE_CHARS = 1024 * 1024
DEFAULT_MAX_BUFFERED_LINES = 256
MAX_BUFFERED_LINES = 4096
#: ``max_line_chars * max_buffered_lines`` may not exceed this, so the queue is bounded.
MAX_BUFFERED_CHARS = 16 * 1024 * 1024
DEFAULT_MAX_OUTPUT_BYTES = 64 * 1024 * 1024
MAX_OUTPUT_BYTES = 1024 * 1024 * 1024
DEFAULT_STOP_GRACE = 5.0
MAX_STOP_GRACE = _process_group_supervisor._MAX_STOP_GRACE_SECONDS

#: After the grace, how long a stop waits for the tree to be gone before it reports
#: the stop unconfirmed.
_STOP_MARGIN_SECS = platform_compat.REAP_TIMEOUT_SECS
#: How often the handle looks at whether its child has exited while output is open.
_EXIT_POLL_SECS = 0.25
#: After the child exits, how long a descendant still holding the output keeps it. Time
#: the readers spend waiting for the app to take a queued line does not count.
_EXIT_DRAIN_SECS = 5.0

#: :attr:`SandboxedChild.stop_reason` values.
STOPPED = "stopped"
TIMED_OUT = "timeout"
OUTPUT_LIMIT = "output_limit"
REDACTION_FAILED = "redaction_failed"
TEARDOWN = host.TEARDOWN

try:
    # Captured once, at import, and run as ``python -I -S -c``: loading it from the
    # package path at spawn time would let a same-user process rewrite it in between.
    _SUPERVISOR_CODE = Path(_process_group_supervisor.__file__).read_text(encoding="utf-8")
except OSError:  # pragma: no cover - only if the install is truncated
    _SUPERVISOR_CODE = ""


@dataclass(frozen=True)
class ChildLine:
    """One line of a child's output, redacted, without its line break.

    ``stream`` is ``"stdout"`` or ``"stderr"`` (``"stdout"`` for both when the start
    merged them). ``truncated`` is ``True`` when the line was longer than the handle's
    ``max_line_chars`` and the rest of it was dropped.
    """

    stream: str
    text: str
    truncated: bool = False


class _LineBuffer:
    """The bounded queue between the pipe readers and the app.

    A put waits while the queue is full, which stops that pipe's reads, until the app
    takes a line or the child is stopped; once stopping, a put that finds the queue
    full drops the line instead, so the pipes keep draining to their end.
    """

    def __init__(self, capacity: int) -> None:
        self._lines: collections.deque[ChildLine] = collections.deque()
        self._capacity = capacity
        self._space = asyncio.Event()
        self._ready = asyncio.Event()
        self._closed = False
        self._dropping = False
        self.dropped = 0
        #: Readers waiting for the app to take a line.
        self.waiting = 0

    async def put(self, line: ChildLine) -> None:
        while len(self._lines) >= self._capacity and not self._dropping:
            self._space.clear()
            self.waiting += 1
            try:
                await self._space.wait()
            finally:
                self.waiting -= 1
        if len(self._lines) >= self._capacity:
            self.dropped += 1
            return
        self._lines.append(line)
        self._ready.set()

    async def get(self) -> ChildLine | None:
        while not self._lines:
            if self._closed:
                return None
            self._ready.clear()
            await self._ready.wait()
        line = self._lines.popleft()
        self._space.set()
        return line

    def stop_blocking(self) -> None:
        self._dropping = True
        self._space.set()

    def close(self) -> None:
        self._closed = True
        self._ready.set()


class _LineCutter:
    """Cuts redacted text into lines of at most *limit* characters."""

    def __init__(self, stream: str, limit: int) -> None:
        self._stream = stream
        self._limit = limit
        self._parts: list[str] = []
        self._size = 0
        self._cut = False
        # A CR at the end of what has been read is held outside the count: a line feed
        # next makes it half of a CRLF break and it is dropped, anything else counts
        # it as ordinary text. So the lines never depend on where the reads split.
        self._held_cr = False

    def feed(self, text: str) -> list[ChildLine]:
        lines: list[ChildLine] = []
        while text:
            head, newline, text = text.partition("\n")
            self._keep(head)
            if newline:
                lines.append(self._take())
        return lines

    def flush(self) -> list[ChildLine]:
        # No line feed came, so the held CR is text: it counts, and is then dropped.
        if self._held_cr and self._size >= self._limit:
            self._cut = True
        return [self._take()] if self._parts or self._cut or self._held_cr else []

    def _keep(self, piece: str) -> None:
        if not piece:
            return
        if self._held_cr:
            piece = "\r" + piece
        self._held_cr = piece.endswith("\r")
        if self._held_cr:
            piece = piece[:-1]
        room = self._limit - self._size
        if len(piece) > room:
            piece, self._cut = piece[:room], True
        if piece:
            self._parts.append(piece)
            self._size += len(piece)

    def _take(self) -> ChildLine:
        text = "".join(self._parts)
        if self._cut and text.endswith("\r"):
            text = text[:-1]
        line = ChildLine(self._stream, text, self._cut)
        self._parts, self._size, self._cut, self._held_cr = [], 0, False, False
        return line


class _PipeText:
    """Decodes, redacts and cuts one pipe. Runs its CPU work off the event loop."""

    def __init__(self, stream: str, limit: int) -> None:
        from kiro_crew.platform import redact_via_context
        from kiro_crew.security import StreamRedactor
        from kiro_crew.security.redaction_switch import always_scan

        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._redactor = StreamRedactor(redact_via_context)
        self._cutter = _LineCutter(stream, limit)
        # An app is never the owner alone, so no owner view or seam the start was
        # called from may stand the credential pass down for this output.
        self._full_pass = always_scan

    def feed(self, chunk: bytes) -> list[ChildLine]:
        with self._full_pass():
            return self._cutter.feed(self._redactor.feed(self._decoder.decode(chunk)))

    def finish(self) -> list[ChildLine]:
        with self._full_pass():
            tail = self._redactor.feed(self._decoder.decode(b"", final=True))
            tail += self._redactor.flush()
        return self._cutter.feed(tail) + self._cutter.flush()


class SandboxedChild:
    """A running sandboxed child this process started. No pid, no signal, no port.

    Read its output with :meth:`read_line` (or ``async for line in child``), wait for
    it with :meth:`wait`, and end it with :meth:`stop`. A child whose output is not
    read is held back by its pipe once ``max_buffered_lines`` are queued, so read
    while it runs, or stop it.
    """

    __slots__ = (
        "_app",
        "_buffer",
        "_cleanup",
        "_control",
        "_feeder",
        "_finished",
        "_job",
        "_limit_bytes",
        "_loop",
        "_proc",
        "_readers",
        "_read_bytes",
        "_reason",
        "_stop_grace",
        "_timer",
        "_unconfirmed",
        "_watcher",
    )

    def __init__(
        self,
        app_name: str,
        proc: asyncio.subprocess.Process,
        *,
        control: int | None,
        job: int | None,
        cleanup: str | None,
        buffer: _LineBuffer,
        max_output_bytes: int,
        stop_grace: float,
    ) -> None:
        self._app = app_name
        self._proc = proc
        self._control = control
        self._job = job
        self._cleanup = cleanup
        self._buffer = buffer
        self._limit_bytes = max_output_bytes
        self._stop_grace = stop_grace
        self._read_bytes = 0
        self._reason = ""
        self._unconfirmed = False
        self._loop = asyncio.get_running_loop()
        self._timer: asyncio.TimerHandle | None = None
        self._readers: list[asyncio.Task[None]] = []
        self._feeder: asyncio.Task[None] | None = None
        self._watcher: asyncio.Task[None] | None = None
        self._finished: asyncio.Future[int | None] = self._loop.create_future()

    # ── what the app reads ──────────────────────────────────────────────────

    @property
    def returncode(self) -> int | None:
        """The child's exit code once it has exited, else ``None``.

        On Linux it is the supervised command's code, ``128 + n`` when signal *n*
        ended it. A stop makes it non-zero.
        """
        return self._proc.returncode

    @property
    def stop_reason(self) -> str:
        """Why the handle ended the child: ``""`` (it exited on its own),
        ``"stopped"``, ``"timeout"``, ``"output_limit"``, ``"teardown"``, or
        ``"redaction_failed"`` when its output could not be redacted and was dropped."""
        return self._reason

    @property
    def dropped_lines(self) -> int:
        """Lines dropped because the queue was full while the child was being stopped."""
        return self._buffer.dropped

    async def read_line(self) -> ChildLine | None:
        """The next line of output, or ``None`` once every pipe has ended."""
        return await self._buffer.get()

    def __aiter__(self) -> AsyncIterator[ChildLine]:
        return self._lines()

    async def _lines(self) -> AsyncIterator[ChildLine]:
        while (line := await self._buffer.get()) is not None:
            yield line

    async def wait(self) -> int | None:
        """Wait until the child has exited and its output has ended; its exit code."""
        return await asyncio.shield(self._finished)

    async def stop(self) -> int | None:
        """End the child's whole tree and wait for it; the exit code.

        On Linux every member of the child's process group gets SIGTERM, then SIGKILL
        after the start's ``stop_grace``; on Windows the child's Job is terminated.
        Returns ``None`` when the tree did not confirm it was gone within the grace and
        the reap margin. Lines already queued stay readable. Safe to call again, and
        after the child exited.
        """
        self._request_stop(STOPPED)
        if not await self._until_stopped():
            return None
        return self._finished.result()

    # ── the host's side ─────────────────────────────────────────────────────

    async def _until_stopped(self) -> bool:
        """Whether the tree was gone within the stop grace and the reap margin."""
        return await self._until_finished(self._stop_grace + _STOP_MARGIN_SECS)

    def _request_stop(self, reason: str) -> None:
        """Ask the tree to end now. Synchronous, and a no-op once it has finished."""
        if self._finished.done():
            return
        if not self._reason:
            self._reason = reason
        self._buffer.stop_blocking()
        if platform_compat.IS_WINDOWS:
            self._terminate_job()
        else:
            self._close_control()

    async def _until_finished(self, timeout: float) -> bool:
        try:
            await asyncio.wait_for(asyncio.shield(self._finished), timeout)
        except asyncio.TimeoutError:
            self._unconfirmed = True
            logger.warning("app %s: a sandboxed child did not confirm its stop", self._app)
            return False
        return True

    def _close_control(self) -> None:
        if self._control is not None:
            fd, self._control = self._control, None
            with contextlib.suppress(OSError):
                os.close(fd)

    def _terminate_job(self) -> None:
        if self._job is None:
            return
        try:
            platform_compat._terminate_windows_tree_job(self._job)
        except OSError:
            # Closing the only handle ends a KILL_ON_JOB_CLOSE Job as well.
            logger.warning("app %s: TerminateJobObject failed; closing the Job", self._app)
            self._close_job()

    def _close_job(self) -> None:
        if self._job is not None:
            job, self._job = self._job, None
            platform_compat.close_process_handle(job)

    def _start(
        self,
        *,
        merge_stderr: bool,
        input: bytes | None,
        line_limit: int,
        timeout: float | None,
        stop_state: host.StopState,
    ) -> None:
        streams = [("stdout", self._proc.stdout)]
        if not merge_stderr:
            streams.append(("stderr", self._proc.stderr))
        self._readers = [
            asyncio.ensure_future(self._read(name, reader, line_limit))
            for name, reader in streams
            if reader is not None
        ]
        if input is not None:
            self._feeder = asyncio.ensure_future(self._feed(input))
        if timeout is not None:
            self._timer = self._loop.call_later(timeout, self._request_stop, TIMED_OUT)
        if not host.register(self._app, self, stop_state):
            # Something began to stop the app while this child was being started: it
            # stays in the live set while it stops, so a teardown's retry waits for it.
            host.keep_until_stopped(self._app, self)
            self._request_stop(TEARDOWN)
        self._watcher = asyncio.ensure_future(self._watch())

    async def _feed(self, data: bytes) -> None:
        stdin = self._proc.stdin
        if stdin is None:
            return
        try:
            stdin.write(data)
            await stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the child stopped reading its input; its output is still read
        finally:
            stdin.close()

    async def _read(self, name: str, reader: asyncio.StreamReader, line_limit: int) -> None:
        """Read one pipe to its end, handing the app redacted lines.

        Output that cannot be redacted never reaches the app: the child is stopped
        (``redaction_failed``) and the rest of the pipe is read and dropped. Any other
        failure of the read stops the child too, so a handle never reports a child
        finished while it runs with a pipe nobody reads.
        """
        cutter = _PipeText(name, line_limit)
        delivering = True
        try:
            while chunk := await reader.read(_PIPE_CHUNK_BYTES):
                self._read_bytes += len(chunk)
                if self._read_bytes > self._limit_bytes:
                    self._request_stop(OUTPUT_LIMIT)
                    delivering = False
                if not delivering or self._reason in (OUTPUT_LIMIT, REDACTION_FAILED):
                    continue  # drained and dropped, so the pipe reaches its end
                try:
                    lines = await asyncio.to_thread(cutter.feed, chunk)
                except Exception as exc:  # noqa: BLE001 - unredacted output must not pass
                    # The type only: the message may quote the text being redacted.
                    logger.warning(
                        "app %s: a sandboxed child's output could not be redacted (%s)",
                        self._app,
                        type(exc).__name__,
                    )
                    self._request_stop(REDACTION_FAILED)
                    delivering = False
                    continue
                for line in lines:
                    await self._buffer.put(line)
            if delivering:
                for line in await asyncio.to_thread(cutter.finish):
                    await self._buffer.put(line)
        except Exception:  # noqa: BLE001 - the child must not outlive a dead reader
            logger.warning(
                "app %s: reading a sandboxed child's output failed", self._app, exc_info=True
            )
            self._request_stop(REDACTION_FAILED)
            raise

    async def _watch(self) -> None:
        """Wait for the output to end and the child to exit, then release everything.

        A child that exits while a process outside its group still holds its output
        gets ``_EXIT_DRAIN_SECS`` for that output to end, not counting time the
        readers wait for the app to take a line. On Windows the Job is terminated
        when the child exits, so nothing it started outlives it.
        """
        readers = asyncio.gather(*self._readers, return_exceptions=True)
        drained = 0.0
        exited = False
        try:
            while not readers.done():
                if self._proc.returncode is not None:
                    if not exited and platform_compat.IS_WINDOWS:
                        self._terminate_job()
                    exited = True
                    if drained >= _EXIT_DRAIN_SECS:
                        break
                    if not self._buffer.waiting:
                        drained += _EXIT_POLL_SECS
                await asyncio.wait({readers}, timeout=_EXIT_POLL_SECS)
            if not readers.done():
                logger.warning(
                    "app %s: a process outside a sandboxed child's group still holds its "
                    "output; the handle stopped reading it",
                    self._app,
                )
                readers.cancel()
                transport = getattr(self._proc, "_transport", None)
                if transport is not None:
                    transport.close()
            if self._reason or exited:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._proc.wait(), _STOP_MARGIN_SECS)
            else:
                # The output ended but the child runs on (it closed its pipes, or
                # writes a file now): it is waited for, as long as it runs, and only a
                # stop or this process going away ends it.
                await self._proc.wait()
        finally:
            self._release()

    def _release(self) -> None:
        transport = getattr(self._proc, "_transport", None)
        if transport is not None and self._proc.returncode is not None:
            # A pipe left unread (a reader that failed) keeps the transport open.
            transport.close()
        if self._timer is not None:
            self._timer.cancel()
        self._close_control()
        self._close_job()
        spawn._remove_cleanup(self._cleanup)
        self._buffer.close()
        host.unregister(self._app, self)
        if not self._finished.done():
            self._finished.set_result(self._proc.returncode)


# ── starting one ────────────────────────────────────────────────────────────


def _checked_positive(name: str, value: Any, ceiling: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= ceiling:
        raise ValueError(f"{name} must be an int from 1 to {ceiling}, not {value!r}")
    return value


def _checked_seconds(name: str, value: Any, ceiling: float | None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number of seconds, not {value!r}")
    seconds = float(value)
    if not seconds >= 0 or (ceiling is not None and seconds > ceiling) or seconds == float("inf"):
        bound = f"from 0 to {ceiling:g}" if ceiling is not None else "of 0 or more"
        raise ValueError(f"{name} must be a finite number {bound}, not {value!r}")
    return seconds


def _checked_argv(argv: Any) -> list[str]:
    if isinstance(argv, (str, bytes)) or not isinstance(argv, (list, tuple)) or not argv:
        raise TypeError("argv must be a non-empty list of strings")
    if not all(isinstance(arg, str) and "\x00" not in arg for arg in argv) or not argv[0]:
        raise ValueError("every argv entry must be a str without NUL, and argv[0] non-empty")
    return list(argv)


def _checked_env(env: Any) -> dict[str, str] | None:
    """*env* as given, or the refusal the spawn would raise only after the grant."""
    if env is None:
        return None
    if not (
        isinstance(env, dict)
        and all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())
    ):
        raise TypeError("env must be a dict of str to str, or None")
    for key, value in env.items():
        if not key or "=" in key or "\x00" in key or "\x00" in value:
            raise ValueError(
                "an env name must be non-empty with no '=' or NUL, and a value has no NUL"
            )
    return env


def _checked_cwd(cwd: Any) -> str | None:
    if cwd is None:
        return None
    work_dir = os.fspath(cwd)
    if not isinstance(work_dir, str):
        raise TypeError("cwd must be a str or os.PathLike[str] path, or None")
    if "\x00" in work_dir:
        raise ValueError("cwd may not hold NUL")
    return work_dir


def _has_separator(program: str) -> bool:
    return os.sep in program or bool(os.altsep and os.altsep in program)


def _this_directory(program: str) -> str:
    """This process's working directory, or the refusal of the *program* it resolves."""
    try:
        return os.getcwd()
    except OSError as exc:
        raise FileNotFoundError(
            f"{program!r} is relative and this process's working directory is gone"
        ) from exc


def _checked_resolvable(program: str, cwd: str | None) -> None:
    """Refuse, before the grant, a relative path no directory is left to resolve.

    A path with a separator (``./build.sh``) is joined to an absolute ``cwd``, else to
    this process's directory (``_supervised_program``); when that is gone the start
    could only fail later, where the supervisor's way to fail is exit 127 with no
    output. A bare name needs no directory unless its ``PATH`` hit is relative, which
    only the lookup at launch can tell; that raises the same error there.
    """
    if os.path.isabs(program) or not _has_separator(program):
        return
    if cwd is None or not os.path.isabs(cwd):
        _this_directory(program)


def _can_stop_a_tree() -> bool:
    """Whether the supervisor is here and can pin a member before it signals one (POSIX)."""
    return bool(_SUPERVISOR_CODE) and _process_group_supervisor.can_reap()


def _rlimit_profile(app_name: str) -> str:
    """The rlimit profile the app's own backend spawns with; ``tool`` when unreadable."""
    try:
        from kiro_crew.apps import builtin_host_grants

        if app_name in builtin_host_grants.build_rlimit_apps():
            return str(sandbox.RLIMIT_PROFILE_BUILD)
    except Exception:  # noqa: BLE001 - the tighter profile when the grants cannot be read
        logger.warning("could not read the host grants; %s gets the tool profile", app_name)
    return str(sandbox.RLIMIT_PROFILE_TOOL)


def _supervised_program(argv: list[str], env: dict[str, str], cwd: str | None) -> str:
    """``argv[0]`` as the absolute path the child's exec would reach. Blocking.

    The supervisor execs only an absolute path, so a relative one is made absolute
    here, where it would otherwise exit 127 with no output. A bare name is looked up on
    the child's ``PATH`` as the spawn shim's own resolution does it, which answers
    relative to this process's directory; a path with a separator (``./build.sh``) is
    exec's to resolve against the child's working directory, so it is joined to that.
    Joined, never normalized, so a ``..`` after a symlink means what it means to exec.
    A directory that is gone raises ``FileNotFoundError``, as the spawn would.
    """
    name = argv[0]
    if os.path.isabs(name):
        return name
    if not _has_separator(name):
        found = sandbox._resolve_spawn_target(argv, env, cwd)
        return found if os.path.isabs(found) else os.path.join(_this_directory(found), found)
    if cwd is not None and os.path.isabs(cwd):
        return os.path.join(cwd, name)
    return os.path.join(_this_directory(name), cwd or "", name)


async def _launch(
    app_name: str,
    argv: list[str],
    *,
    mode: str,
    env: dict[str, str],
    strip_python_env: bool,
    cwd: str | None,
    masks: spawn.SpawnMasks,
    merge_stderr: bool,
    has_input: bool,
    stop_grace: float,
    source: str,
) -> tuple[asyncio.subprocess.Process, int | None, int | None, str | None]:
    """Prepare and spawn the child; ``(process, control fd, job, cleanup path)``.

    A working directory *masks* resolved replaces *cwd*, and is confirmed unchanged
    after the preparation and before the child starts.
    """
    profile = await asyncio.to_thread(_rlimit_profile, app_name)
    if masks.cwd is not None:
        cwd = masks.cwd
    with spawn._prepare_refusals(masks):
        wrapped, scrubbed, cleanup = await sandbox.sandboxed_spawn_argv_async(
            argv, mode, env=env, strip_python_env=strip_python_env, **masks.options()
        )
    stdio: dict[str, Any] = {
        "stdin": asyncio.subprocess.PIPE if has_input else asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.STDOUT if merge_stderr else asyncio.subprocess.PIPE,
        "env": scrubbed,
        "cwd": cwd,
    }
    try:
        await masks.confirm_cwd_off_loop()
        if platform_compat.IS_WINDOWS:
            proc = await sandbox.create_subprocess_limited(
                *wrapped,
                profile=profile,
                creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP
                | platform_compat._SUBPROCESS_NO_WINDOW
                | platform_compat.CREATE_SUSPENDED,
                **stdio,
            )
            job = await _hold_in_job(app_name, proc, source)
            return proc, None, job, cleanup
        if not os.path.isabs(wrapped[0]):
            # Unwrapped (a backend already inside its sandbox, or an operator's
            # unsandboxed-exec opt-in): the supervisor execs only an absolute path.
            program = await asyncio.to_thread(_supervised_program, wrapped, scrubbed, cwd)
            wrapped = [program, *wrapped[1:]]
        read_end, write_end = os.pipe()
        try:
            proc = await sandbox.create_subprocess_limited(
                *supervised_tree.supervisor_interpreter_prefix(),
                "-I",
                "-S",
                "-c",
                _SUPERVISOR_CODE,
                "--reap-survivors",
                f"--control-fd={read_end}",
                f"--stop-grace={stop_grace:g}",
                *wrapped,
                profile=profile,
                start_new_session=True,
                pass_fds=(read_end,),
                **stdio,
            )
        except BaseException:
            os.close(write_end)
            raise
        finally:
            os.close(read_end)
        return proc, write_end, None, cleanup
    except BaseException:
        spawn._remove_cleanup(cleanup)
        raise


async def _hold_in_job(app_name: str, proc: asyncio.subprocess.Process, source: str) -> int:
    """Put the suspended Windows child in its Job and resume it, or end it and refuse."""
    max_procs, max_mem_mb, _weight, _quota = await asyncio.to_thread(
        sandbox._cgroup_limits_from_config
    )
    job = await asyncio.to_thread(
        platform_compat.open_kill_on_close_job,
        proc.pid,
        max_procs=max_procs,
        max_memory_bytes=max_mem_mb * 1024 * 1024,
    )
    resumed = job is not None and await asyncio.to_thread(
        platform_compat.resume_process_main_thread, proc.pid
    )
    if job is not None and resumed:
        return job
    if job is not None:
        with contextlib.suppress(OSError):
            platform_compat._terminate_windows_tree_job(job)
        platform_compat.close_process_handle(job)
    with contextlib.suppress(ProcessLookupError):
        proc.kill()  # the suspended child's own process handle, never a pid
    with contextlib.suppress(Exception):
        await asyncio.wait_for(platform_compat._discard_output_until_exit(proc), _STOP_MARGIN_SECS)
    raise host.launch_refusal(app_name, host.UNSUPPORTED_HOST, source=source)


class _PendingStart:
    """A start past the grant whose child does not exist yet, which a teardown waits for.

    Registered before the launch, so a teardown that runs meanwhile asks it to stop; it
    hands that request to the child once the launch settles.
    """

    __slots__ = ("_child", "_reason", "_settled")

    def __init__(self) -> None:
        self._child: SandboxedChild | None = None
        self._reason = ""
        self._settled = asyncio.Event()

    def _request_stop(self, reason: str) -> None:
        self._reason = self._reason or reason
        if self._child is not None:
            self._child._request_stop(reason)

    async def _until_stopped(self) -> bool:
        try:
            await asyncio.wait_for(self._settled.wait(), _STOP_MARGIN_SECS)
        except asyncio.TimeoutError:
            return False
        return True if self._child is None else await self._child._until_stopped()

    def _settle(self, child: SandboxedChild | None) -> None:
        self._child = child
        if child is not None and self._reason:
            child._request_stop(self._reason)
        self._settled.set()


async def start_child(
    app_name: str,
    argv: list[str],
    *,
    source: str,
    mode: str = "standard",
    env: dict[str, str] | None = None,
    strip_python_env: bool = False,
    cwd: str | os.PathLike[str] | None = None,
    input: bytes | None = None,
    merge_stderr: bool = False,
    timeout: float | None = None,
    stop_grace: float = DEFAULT_STOP_GRACE,
    max_line_chars: int = DEFAULT_MAX_LINE_CHARS,
    max_buffered_lines: int = DEFAULT_MAX_BUFFERED_LINES,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    extra_hidden_dirs: Iterable[str | os.PathLike[str]] = (),
    hide_data_home_secrets: bool = False,
    hide_data_home: bool | AppContext = False,
    hide_kiro_home: bool = False,
) -> SandboxedChild:
    """Start *argv* as a long-lived sandboxed child of *app_name*; the shared body.

    Every argument is checked before anything else, the hidden paths included, then
    the app's stop fence, the grant and the host (each refusal one denial row, an
    admitted start one allowed row), then the sandbox prepares the spawn. A start
    cancelled once the child exists stops that child before the cancellation
    propagates. *hide_data_home* judges the working directory for *app_name*: a
    context passed as it must be that app's own.
    """
    args = _checked_argv(argv)
    checked_mode = spawn._checked_mode(mode)
    line_limit = _checked_positive("max_line_chars", max_line_chars, MAX_LINE_CHARS)
    queue_size = _checked_positive("max_buffered_lines", max_buffered_lines, MAX_BUFFERED_LINES)
    if line_limit * queue_size > MAX_BUFFERED_CHARS:
        raise ValueError(
            f"max_line_chars * max_buffered_lines may not exceed {MAX_BUFFERED_CHARS} characters"
        )
    byte_limit = _checked_positive("max_output_bytes", max_output_bytes, MAX_OUTPUT_BYTES)
    grace = _checked_seconds("stop_grace", stop_grace, MAX_STOP_GRACE)
    deadline = None if timeout is None else _checked_seconds("timeout", timeout, None)
    if input is not None and not isinstance(input, bytes):
        raise TypeError("input must be bytes or None")
    checked_env = _checked_env(env)
    if not isinstance(merge_stderr, bool) or not isinstance(strip_python_env, bool):
        raise TypeError("merge_stderr and strip_python_env must be bools")
    work_dir = _checked_cwd(cwd)
    _checked_resolvable(args[0], work_dir)
    # The hidden paths are arguments too: a ceiling among them is refused here, as a
    # host that cannot hide them is, before any grant is read or row written, and so is
    # a working directory ``hide_data_home`` will not open.
    await _platform.ensure_context_off_loop()
    tier = await spawn._resolved_mode_off_loop(checked_mode)
    masks = await spawn._masks_off_loop(
        extra_hidden_dirs,
        tier,
        hide_data_home_secrets,
        hide_data_home,
        work_dir,
        app_name=app_name,
        hide_kiro_home=hide_kiro_home,
    )

    # A disable, uninstall or trust revoke holds the app's stop fence from before its
    # teardown until the stopped state is on disk: a start refuses while it is held,
    # and registers only if none opened since this read, so the teardown, which reads
    # the live set inside the fence, either sees the start or the start is refused.
    stop_state = host.stop_state(app_name)
    if stop_state.stopping:
        raise host.refusal(app_name, host.NOT_ENABLED, source=source)
    cause = await asyncio.to_thread(host.denial_cause, app_name)
    if cause is not None:
        raise host.refusal(app_name, cause, source=source)
    if platform_compat.IS_POSIX and not await asyncio.to_thread(_can_stop_a_tree):
        raise host.refusal(app_name, host.UNSUPPORTED_HOST, source=source)
    pending = _PendingStart()
    if not host.register(app_name, pending, stop_state):
        raise host.refusal(app_name, host.NOT_ENABLED, source=source)
    host.admitted(app_name, source=source)
    child: SandboxedChild | None = None
    try:
        launch = asyncio.ensure_future(
            _launch(
                app_name,
                args,
                mode=tier,
                env=dict(checked_env) if checked_env is not None else spawn.minimal_env(),
                strip_python_env=strip_python_env,
                cwd=work_dir,
                masks=masks,
                merge_stderr=merge_stderr,
                has_input=input is not None,
                stop_grace=grace,
                source=source,
            )
        )
        cancelled = await _settled(launch)
        if cancelled and (launch.cancelled() or launch.exception() is not None):
            raise asyncio.CancelledError
        proc, control, job, cleanup = launch.result()
        child = SandboxedChild(
            app_name,
            proc,
            control=control,
            job=job,
            cleanup=cleanup,
            buffer=_LineBuffer(queue_size),
            max_output_bytes=byte_limit,
            stop_grace=grace,
        )
        child._start(
            merge_stderr=merge_stderr,
            input=input,
            line_limit=line_limit,
            timeout=deadline,
            stop_state=stop_state,
        )
    finally:
        host.unregister(app_name, pending)
        pending._settle(child)
    if child is None:  # pragma: no cover - the launch either raised or produced a child
        raise RuntimeError("the sandboxed child launch produced no child")
    if cancelled:
        child._request_stop(STOPPED)
        raise asyncio.CancelledError
    return child


async def _settled(task: asyncio.Future[Any]) -> bool:
    """Wait for *task* to finish whatever happens to the caller; whether it was cancelled.

    The spawn is never abandoned half-way: a child it created is handed back to be
    stopped rather than left running with no handle.
    """
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
        except BaseException:  # noqa: BLE001 - read from the task below
            pass
    return cancelled


async def start_sandboxed_child(
    argv: list[str],
    *,
    mode: str = "standard",
    env: dict[str, str] | None = None,
    strip_python_env: bool = False,
    cwd: str | os.PathLike[str] | None = None,
    input: bytes | None = None,
    merge_stderr: bool = False,
    timeout: float | None = None,
    stop_grace: float = DEFAULT_STOP_GRACE,
    max_line_chars: int = DEFAULT_MAX_LINE_CHARS,
    max_buffered_lines: int = DEFAULT_MAX_BUFFERED_LINES,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    extra_hidden_dirs: Iterable[str | os.PathLike[str]] = (),
    hide_data_home_secrets: bool = False,
    hide_data_home: bool = False,
    hide_kiro_home: bool = False,
) -> SandboxedChild:
    """Start *argv* as a long-lived sandboxed child of this spawned backend's app.

    The same call as ``ctx.start_sandboxed_child``, for the app named by the
    ``KIROCREW_APP_NAME`` the gateway set when it spawned this process. It takes no
    app name. The manifest must declare ``permissions.sandboxedChildren`` (shown at
    install) and the owner's enable must stand, both read on every start; a refusal
    raises :class:`SandboxedChildRefused` after writing one denial row.

    *mode* is ``"standard"``, ``"strict"`` or ``INSTALL_SANDBOX_MODE`` (seam level 69:
    the install's own tier, resolved by the gateway as for ``sandboxed_argv``); *env* is
    the base environment the sandbox scrubs (``minimal_env()`` when ``None``); *input*
    is written to stdin, which is then closed (stdin is empty without it);
    *merge_stderr* sends stderr into stdout; *timeout* is the seconds after which the
    handle stops the child (``None``: never); *stop_grace* is the seconds from SIGTERM
    to SIGKILL on Linux, at most 30; *max_line_chars*, *max_buffered_lines* and
    *max_output_bytes* bound the output;
    *extra_hidden_dirs*, *hide_data_home_secrets*, *hide_data_home* (seam level 71,
    a bool here: the app is the one the variable names) and *hide_kiro_home* (seam
    level 94) are checked as for ``run_sandboxed_async``. Raises ``LookupError`` when
    :func:`spawned_app_name` is empty or not an app name (an in-process backend uses
    ``ctx.start_sandboxed_child``),
    ``ValueError`` or ``TypeError`` for a refused argument, and
    ``SandboxUnavailableError`` when the host will not sandbox the child.
    """
    from kiro_crew.apps.execution import APP_NAME_RE

    name = spawned_app_name()
    if not APP_NAME_RE.fullmatch(name):
        raise LookupError(
            f"no app name: call this from a backend the gateway spawned (it sets "
            f"{APP_NAME_ENV}), or use ctx.start_sandboxed_child in-process"
        )
    return await start_child(
        name,
        argv,
        source="app_backend",
        mode=mode,
        env=env,
        strip_python_env=strip_python_env,
        cwd=cwd,
        input=input,
        merge_stderr=merge_stderr,
        timeout=timeout,
        stop_grace=stop_grace,
        max_line_chars=max_line_chars,
        max_buffered_lines=max_buffered_lines,
        max_output_bytes=max_output_bytes,
        extra_hidden_dirs=extra_hidden_dirs,
        hide_data_home_secrets=hide_data_home_secrets,
        hide_data_home=hide_data_home,
        hide_kiro_home=hide_kiro_home,
    )
