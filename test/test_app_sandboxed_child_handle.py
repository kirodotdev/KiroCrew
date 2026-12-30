"""The sandboxed child handle's own logic, against a stand-in process (seam level 29).

Every case here runs on every OS and starts no process: the launch, the grant and the
host's process calls are stood in for in the module under test alone (D11), and the
child is a stand-in whose pipes the test feeds and which exits when told to. So the
handle's queue, caps, redaction refusal, stop, timeout, drain and release, the launch's
two platform branches and the Windows Job hold are all measured where CI runs, including
runners whose seccomp profile refuses ``pidfd_open`` and so skip
``test_app_sandboxed_child.py``, which drives real process trees.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import _process_group_supervisor, platform_compat, sandbox, supervised_tree
from kiro_crew.apps import sandboxed_child_host as host
from kiro_crew.apps.backend_sdk import children, spawn
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

APP = "child-app"


class _Rebound:
    """A stand-in for a module, bound in the module under test alone (D11)."""

    def __init__(self, real: object, **overrides: object) -> None:
        self._real = real
        self.__dict__.update(overrides)

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


class _Stdin:
    def __init__(self, fail: BaseException | None = None) -> None:
        self.written: list[bytes] = []
        self.closed = False
        self._fail = fail

    def write(self, data: bytes) -> None:
        self.written.append(data)

    async def drain(self) -> None:
        if self._fail is not None:
            raise self._fail

    def close(self) -> None:
        self.closed = True


class _Transport:
    def __init__(self) -> None:
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


class _Proc:
    """A stand-in child: the test feeds its pipes, and it exits when told to."""

    def __init__(self, *, stdin: _Stdin | None = None, merged: bool = False) -> None:
        self.stdout: Any = asyncio.StreamReader()
        self.stderr: Any = None if merged else asyncio.StreamReader()
        self.stdin = stdin
        self.returncode: int | None = None
        self.pid = UNALLOCATABLE_PID
        self.killed = 0
        self._transport = _Transport()
        self._exited = asyncio.Event()

    def output(self, stdout: bytes = b"", stderr: bytes = b"") -> None:
        """Write *stdout* and *stderr*, then end both pipes."""
        for reader, data in ((self.stdout, stdout), (self.stderr, stderr)):
            if isinstance(reader, asyncio.StreamReader):
                if data:
                    reader.feed_data(data)
                reader.feed_eof()

    def exit(self, code: int) -> None:
        if self.returncode is None:
            self.returncode = code
        self._exited.set()

    async def wait(self) -> int | None:
        await self._exited.wait()
        return self.returncode

    def kill(self) -> None:
        self.killed += 1
        self.exit(-9)


class _FailingReader:
    async def read(self, _size: int) -> bytes:
        raise OSError("the pipe broke")


@pytest.fixture(autouse=True)
def _granted(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        children,
        "host",
        _Rebound(host, denial_cause=lambda _name: None, admitted=lambda *_a, **_k: None),
    )
    _floor_monkeypatch.setattr(
        children,
        "_process_group_supervisor",
        _Rebound(_process_group_supervisor, can_reap=lambda: True),
    )
    # The POSIX side of the handle, whatever this host is; the Windows cases rebind it.
    _floor_monkeypatch.setattr(
        children, "platform_compat", _Rebound(platform_compat, IS_WINDOWS=False, IS_POSIX=True)
    )
    yield
    assert not host._REGISTRY.live, "a test left a sandboxed child registered"


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=FALLBACK_TIMEOUT_SECS))


async def _start(patch, proc: _Proc, *, control=None, job=None, **options):
    """``start_child`` with its launch stood in by one that hands back *proc*."""

    async def launch(_app, _argv, **_options):
        return proc, control, job, None

    patch.setattr(children, "_launch", launch)
    return await children.start_child(APP, ["tool"], source="app_context", **options)


# ── output ──────────────────────────────────────────────────────────────────


def test_each_pipe_reaches_the_app_redacted_a_line_at_a_time(_floor_monkeypatch) -> None:
    token = github_classic()

    async def scenario():
        proc = _Proc()
        child = await _start(_floor_monkeypatch, proc)
        proc.output(f"hello\nkey={token}\r\nlast".encode(), b"oops\n")
        await asyncio.gather(*child._readers)
        proc.exit(0)
        lines = [line async for line in child]
        code = await child.wait()
        again = await child.stop()  # after the end: no stop, the same code
        return lines, code, again, child.stop_reason, child.returncode, child.dropped_lines

    lines, code, again, reason, returncode, dropped = _run(scenario())
    out = [line.text for line in lines if line.stream == "stdout"]
    assert out[0] == "hello" and out[2] == "last"
    assert token not in out[1] and "REDACTED" in out[1] and not out[1].endswith("\r")
    assert [line.text for line in lines if line.stream == "stderr"] == ["oops"]
    assert (code, again, reason, returncode, dropped) == (0, 0, "", 0, 0)


def test_a_long_line_is_cut_at_the_cap_and_the_next_is_whole(_floor_monkeypatch) -> None:
    async def scenario():
        proc = _Proc(merged=True)
        child = await _start(_floor_monkeypatch, proc, merge_stderr=True, max_line_chars=8)
        proc.output(b"0123456789abc\nshort\n")
        await asyncio.gather(*child._readers)
        proc.exit(0)
        lines = [line async for line in child]
        await child.wait()
        return lines

    lines = _run(scenario())
    assert [(line.stream, line.text, line.truncated) for line in lines] == [
        ("stdout", "01234567", True),
        ("stdout", "short", False),
    ]


_CR, _LF = chr(13), chr(10)


@pytest.mark.parametrize(
    ("chunks", "expected"),
    [
        pytest.param(["abcdefgh" + _LF], [("abcdefgh", False)], id="lf-at-the-limit"),
        pytest.param(["abcdefgh" + _CR + _LF], [("abcdefgh", False)], id="crlf-at-the-limit"),
        pytest.param(["abcdefgh", _CR + _LF], [("abcdefgh", False)], id="crlf-split-before-cr"),
        pytest.param(["abcdefgh" + _CR, _LF], [("abcdefgh", False)], id="crlf-split-at-the-pair"),
        pytest.param(["abcdefg" + _CR + _LF], [("abcdefg", False)], id="crlf-under-the-limit"),
        pytest.param(["abcdefghi" + _CR + _LF], [("abcdefgh", True)], id="crlf-one-over"),
        pytest.param(["abcdefghijk" + _CR + _LF], [("abcdefgh", True)], id="crlf-far-over"),
        pytest.param(["abcdefgh" + _CR, _CR + _LF], [("abcdefgh", True)], id="two-crs-at-the-end"),
        pytest.param(["abcdefg" + _CR + "h" + _LF], [("abcdefg", True)], id="lone-cr-mid-line"),
        pytest.param(
            ["abcdefg" + _CR + "h" + _CR + _LF], [("abcdefg", True)], id="cut-then-cr-one-read"
        ),
        pytest.param(
            ["abcdefg" + _CR + "h", _CR + _LF], [("abcdefg", True)], id="cut-then-cr-split-reads"
        ),
        pytest.param(
            ["abcdefg" + _CR + _CR + "X" + _LF],
            [("abcdefg", True)],
            id="two-crs-then-text-one-read",
        ),
        pytest.param(
            ["abcdefg" + _CR + _CR, "X" + _LF], [("abcdefg", True)], id="two-crs-then-text-split"
        ),
        pytest.param(["abcdefgh" + _CR], [("abcdefgh", True)], id="lone-cr-at-the-end"),
        pytest.param(["abcdefgh", _CR], [("abcdefgh", True)], id="lone-cr-at-the-end-split"),
        pytest.param(["abcdefg" + _CR], [("abcdefg", False)], id="cr-at-the-end-under-the-limit"),
        pytest.param(
            ["abcdefgh" + _CR + _LF + "abcdefgh" + _CR + _LF],
            [("abcdefgh", False), ("abcdefgh", False)],
            id="the-next-line-starts-whole",
        ),
    ],
)
def test_a_crlf_line_of_exactly_the_cap_is_not_flagged_cut(chunks, expected) -> None:
    cutter = children._LineCutter("stdout", 8)
    lines = [line for chunk in chunks for line in cutter.feed(chunk)] + cutter.flush()
    assert [(line.text, line.truncated) for line in lines] == expected


def _reference_lines(text: str, limit: int) -> list[tuple[str, bool]]:
    """What one whole line at a time gives: only the CR right before a line feed is free."""
    *whole, tail = text.split(_LF)
    lines = []
    for raw in whole:
        body = raw[:-1] if raw.endswith(_CR) else raw
        cut = len(body) > limit
        out = body[:limit]
        lines.append((out[:-1] if cut and out.endswith(_CR) else out, cut))
    if tail:
        out = tail[:limit]
        lines.append((out[:-1] if out.endswith(_CR) else out, len(tail) > limit))
    return lines


def test_the_lines_do_not_depend_on_where_the_reads_split() -> None:
    limit = 3
    alphabet = ("a", _CR, _LF)
    texts = {""}
    frontier = {""}
    for _ in range(7):
        frontier = {t + c for t in frontier for c in alphabet}
        texts |= frontier
    for text in sorted(texts):
        expected = _reference_lines(text, limit)
        for first in range(len(text) + 1):
            for second in range(first, len(text) + 1):
                cutter = children._LineCutter("stdout", limit)
                lines = []
                for chunk in (text[:first], text[first:second], text[second:]):
                    lines += cutter.feed(chunk)
                lines += cutter.flush()
                assert [(line.text, line.truncated) for line in lines] == expected, (
                    ascii(text),
                    first,
                    second,
                )


def test_a_full_queue_holds_the_pipe_until_a_stop_drops_instead(_floor_monkeypatch) -> None:
    async def scenario():
        proc = _Proc(merged=True)
        child = await _start(_floor_monkeypatch, proc, merge_stderr=True, max_buffered_lines=1)
        proc.output(b"one\ntwo\nthree\n")
        first = await child.read_line()
        await async_wait_until(lambda: child._buffer.waiting == 1, timeout=FALLBACK_TIMEOUT_SECS)
        stopping = asyncio.ensure_future(child.stop())
        await async_wait_until(lambda: child.dropped_lines == 1, timeout=FALLBACK_TIMEOUT_SECS)
        proc.exit(143)
        code = await stopping
        rest = [line.text async for line in child]
        return first.text, rest, code, child.stop_reason, child.dropped_lines

    assert _run(scenario()) == ("one", ["two"], 143, children.STOPPED, 1)


def test_past_the_output_cap_the_rest_is_dropped_and_the_tree_told_to_end(
    _floor_monkeypatch,
) -> None:
    async def scenario():
        read_end, write_end = os.pipe()
        try:
            proc = _Proc()
            child = await _start(_floor_monkeypatch, proc, control=write_end, max_output_bytes=10)
            proc.output(b"x" * 20 + b"\n", b"late\n")
            await async_wait_until(
                lambda: child.stop_reason == children.OUTPUT_LIMIT, timeout=FALLBACK_TIMEOUT_SECS
            )
            told = child._control is None  # the control pipe's write end is closed
            proc.exit(143)
            lines = [line async for line in child]
            return told, lines, await child.wait()
        finally:
            os.close(read_end)

    told, lines, code = _run(scenario())
    assert told and lines == [] and code == 143


def test_output_that_cannot_be_redacted_never_reaches_the_app(_floor_monkeypatch) -> None:
    class _Unredactable:
        def __init__(self, _stream: str, _limit: int) -> None:
            pass

        def feed(self, _chunk: bytes) -> list[Any]:
            raise ValueError("the pass broke")

        def finish(self) -> list[Any]:
            raise AssertionError("an unredacted tail was flushed")

    _floor_monkeypatch.setattr(children, "_PipeText", _Unredactable)

    async def scenario():
        proc = _Proc()
        child = await _start(_floor_monkeypatch, proc)
        proc.output(b"secret\n", b"more\n")
        await async_wait_until(
            lambda: child.stop_reason == children.REDACTION_FAILED, timeout=FALLBACK_TIMEOUT_SECS
        )
        proc.exit(143)
        return [line async for line in child], await child.wait()

    assert _run(scenario()) == ([], 143)


def test_a_reader_that_fails_stops_the_child_and_releases_its_transport(
    _floor_monkeypatch,
) -> None:
    async def scenario():
        proc = _Proc()
        proc.stdout = _FailingReader()
        child = await _start(_floor_monkeypatch, proc)
        proc.output()
        await async_wait_until(
            lambda: child.stop_reason == children.REDACTION_FAILED, timeout=FALLBACK_TIMEOUT_SECS
        )
        proc.exit(143)
        return await child.wait(), proc._transport.closed

    code, closed = _run(scenario())
    assert code == 143 and closed >= 1


@pytest.mark.parametrize(
    "make_stdin",
    [_Stdin, lambda: _Stdin(fail=BrokenPipeError()), lambda: None],
    ids=["written", "child-stopped-reading", "no-input-pipe"],
)
def test_the_input_is_written_once_and_its_pipe_closed(_floor_monkeypatch, make_stdin) -> None:
    stdin = make_stdin()

    async def scenario():
        proc = _Proc(stdin=stdin)
        child = await _start(_floor_monkeypatch, proc, input=b"data")
        await asyncio.gather(child._feeder)
        proc.output()
        proc.exit(0)
        return await child.wait()

    assert _run(scenario()) == 0
    if stdin is not None:
        assert stdin.written == [b"data"] and stdin.closed


# ── ending it ───────────────────────────────────────────────────────────────


def test_a_timeout_stops_the_child(_floor_monkeypatch) -> None:
    async def scenario():
        proc = _Proc()
        child = await _start(_floor_monkeypatch, proc, timeout=0)
        await async_wait_until(
            lambda: child.stop_reason == children.TIMED_OUT, timeout=FALLBACK_TIMEOUT_SECS
        )
        proc.output()
        proc.exit(143)
        return await child.wait()

    assert _run(scenario()) == 143


def test_a_stop_the_tree_does_not_confirm_answers_none(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(children, "_STOP_MARGIN_SECS", 0)

    async def scenario():
        proc = _Proc()
        child = await _start(_floor_monkeypatch, proc, stop_grace=0)
        unconfirmed = await child.stop()
        flagged = child._unconfirmed
        proc.output()
        proc.exit(137)
        return unconfirmed, flagged, await child.wait(), child.stop_reason

    assert _run(scenario()) == (None, True, 137, children.STOPPED)


def test_a_child_that_exits_while_its_output_is_held_is_released(_floor_monkeypatch) -> None:
    # A process outside the group keeps the pipes open after the child exited: once the
    # drain is spent the handle stops reading and closes its transport.
    _floor_monkeypatch.setattr(children, "_EXIT_DRAIN_SECS", 0)

    async def scenario():
        proc = _Proc()
        child = await _start(_floor_monkeypatch, proc)
        proc.exit(0)
        code = await child.wait()
        return code, proc._transport.closed, child.stop_reason

    code, closed, reason = _run(scenario())
    assert code == 0 and closed >= 1 and reason == ""


def test_a_child_whose_output_ends_while_it_runs_is_waited_for(_floor_monkeypatch) -> None:
    async def scenario():
        proc = _Proc()
        child = await _start(_floor_monkeypatch, proc)
        proc.output(b"done\n")
        first = await child.read_line()
        await asyncio.gather(*child._readers)
        running = child._finished.done(), child.returncode
        proc.exit(4)
        return first.text, running, await child.wait(), child.stop_reason

    assert _run(scenario()) == ("done", (False, None), 4, "")


# ── the Windows side ────────────────────────────────────────────────────────


def _windows(patch, calls: list[tuple[Any, ...]], *, refuse_terminate: bool = False) -> None:
    def terminate(job: int) -> None:
        calls.append(("terminate", job))
        if refuse_terminate:
            raise OSError("TerminateJobObject failed")

    patch.setattr(
        children,
        "platform_compat",
        _Rebound(
            platform_compat,
            IS_WINDOWS=True,
            IS_POSIX=False,
            _terminate_windows_tree_job=terminate,
            close_process_handle=lambda job: calls.append(("close", job)),
        ),
    )


@pytest.mark.parametrize("refuse_terminate", [False, True], ids=["terminated", "closed"])
def test_a_windows_stop_ends_the_job_and_the_release_closes_it(
    _floor_monkeypatch, refuse_terminate
) -> None:
    calls: list[tuple[Any, ...]] = []
    _windows(_floor_monkeypatch, calls, refuse_terminate=refuse_terminate)

    async def scenario():
        proc = _Proc()
        child = await _start(_floor_monkeypatch, proc, job=7)
        stopping = asyncio.ensure_future(child.stop())
        await async_wait_until(lambda: calls, timeout=FALLBACK_TIMEOUT_SECS)
        proc.output()
        proc.exit(1)
        return await stopping

    assert _run(scenario()) == 1
    # A Job TerminateJobObject refused is ended by closing its only handle instead.
    assert calls[0] == ("terminate", 7) and calls.count(("close", 7)) == 1


def test_a_windows_child_that_exits_has_its_job_ended(_floor_monkeypatch) -> None:
    calls: list[tuple[Any, ...]] = []
    _windows(_floor_monkeypatch, calls)

    async def scenario():
        proc = _Proc()
        child = await _start(_floor_monkeypatch, proc, job=7)
        proc.exit(0)
        await async_wait_until(lambda: ("terminate", 7) in calls, timeout=FALLBACK_TIMEOUT_SECS)
        proc.output()
        return await child.wait(), child.stop_reason

    assert _run(scenario()) == (0, "")
    assert calls == [("terminate", 7), ("close", 7)]


# ── the launch ──────────────────────────────────────────────────────────────


def _prepared_as(
    patch, wrapped: list[str], cleanup: str | None, create, *, found: str | None = None
) -> list[Any]:
    """The sandbox stood in: it hands back *wrapped*, and a bare name resolves to
    *found* (else ``/bin/<name>``)."""
    prepared: list[Any] = []

    async def prepare(argv, mode, *, env, strip_python_env, **options):
        prepared.append((list(argv), mode, strip_python_env, options))
        return list(wrapped), {"PATH": "bin"}, cleanup

    patch.setattr(
        children,
        "sandbox",
        _Rebound(
            sandbox,
            sandboxed_spawn_argv_async=prepare,
            create_subprocess_limited=create,
            _resolve_spawn_target=lambda argv, _env, _cwd: found
            or os.path.join(os.sep, "bin", argv[0]),
        ),
    )
    return prepared


def _launch(**options):
    return children._launch(
        APP,
        ["tool", "--flag"],
        mode="strict",
        env={},
        strip_python_env=False,
        cwd=options.pop("cwd", None),
        masks=spawn.SpawnMasks(hidden=options.pop("hidden", ())),
        merge_stderr=options.pop("merge_stderr", False),
        has_input=options.pop("has_input", True),
        stop_grace=0,
        source="app_context",
    )


def test_the_launch_runs_the_supervisor_with_a_control_pipe_only_the_handle_holds(
    _floor_monkeypatch,
) -> None:
    created: list[Any] = []

    async def create(*argv, **kwargs):
        created.append((argv, kwargs))
        return "process"

    prepared = _prepared_as(_floor_monkeypatch, ["tool", "--flag"], None, create)

    async def scenario():
        proc, control, job, cleanup = await _launch(hidden=("hidden-dir",))
        try:
            (argv, kwargs), read_end = created[0], created[0][1]["pass_fds"][0]
            with pytest.raises(OSError):
                os.fstat(read_end)  # the parent kept no read end
            return argv, kwargs, read_end, proc, job, cleanup, os.get_inheritable(control)
        finally:
            os.close(control)

    argv, kwargs, read_end, proc, job, cleanup, inheritable = _run(scenario())
    assert prepared == [
        (["tool", "--flag"], "strict", False, {"extra_hidden_dirs": ("hidden-dir",)})
    ]
    assert argv[:5] == (
        supervised_tree.supervisor_interpreter(),
        "-I",
        "-S",
        "-c",
        children._SUPERVISOR_CODE,
    )
    assert argv[5:] == (
        "--reap-survivors",
        f"--control-fd={read_end}",
        "--stop-grace=0",
        os.path.join(os.sep, "bin", "tool"),
        "--flag",
    )
    assert kwargs["start_new_session"] is True and kwargs["profile"] == sandbox.RLIMIT_PROFILE_TOOL
    assert (
        kwargs["stdin"] == asyncio.subprocess.PIPE and kwargs["stderr"] == asyncio.subprocess.PIPE
    )
    assert (proc, job, cleanup, inheritable) == ("process", None, None, False)


@pytest.mark.parametrize(
    ("wrapped", "found", "cwd", "expected"),
    [
        (["./x", "--flag"], None, "tree", ("tree", "./x")),
        (["./x", "--flag"], None, None, ("", "./x")),
        (["tool", "--flag"], os.path.join("bin", "tool"), None, ("", os.path.join("bin", "tool"))),
    ],
    ids=[
        "relative-path-relative-cwd",
        "relative-path-no-cwd",
        "path-hit",
    ],
)
def test_a_relative_program_reaches_the_supervisor_as_the_path_exec_would_take(
    _floor_monkeypatch, wrapped, found, cwd, expected
) -> None:
    # The passthrough (a backend already inside its sandbox, or the operator's
    # unsandboxed-exec opt-in) leaves argv[0] relative; the supervisor execs only an
    # absolute path and would exit 127 with no output.
    created: list[Any] = []

    async def create(*argv, **kwargs):
        created.append(argv)
        return "process"

    _prepared_as(_floor_monkeypatch, wrapped, None, create, found=found)

    async def scenario():
        _proc, control, _job, _cleanup = await _launch(cwd=cwd)
        os.close(control)
        return created[0][8], os.getcwd()

    program, here = _run(scenario())
    assert os.path.isabs(program)
    assert program == os.path.join(here, *[part for part in expected if part])


def test_a_relative_program_resolves_against_an_absolute_working_directory(
    _floor_monkeypatch, tmp_path
) -> None:
    created: list[Any] = []

    async def create(*argv, **kwargs):
        created.append(argv)
        return "process"

    _prepared_as(_floor_monkeypatch, ["./x"], None, create)

    async def scenario():
        _proc, control, _job, _cleanup = await _launch(cwd=str(tmp_path))
        os.close(control)
        return created[0][8]

    assert _run(scenario()) == os.path.join(str(tmp_path), "./x")


def test_a_relative_path_hit_with_no_directory_left_is_refused_by_name(
    _floor_monkeypatch,
) -> None:
    def gone() -> str:
        raise FileNotFoundError("the working directory was removed")

    _floor_monkeypatch.setattr(children, "os", _Rebound(os, getcwd=gone))
    found: list[str] = [os.path.join("bin", "tool")]
    _floor_monkeypatch.setattr(
        children,
        "sandbox",
        _Rebound(sandbox, _resolve_spawn_target=lambda _argv, _env, _cwd: found[0]),
    )
    with pytest.raises(FileNotFoundError, match="working directory is gone"):
        children._supervised_program(["tool"], {}, None)
    # An absolute PATH hit needs no directory at all.
    found[0] = os.path.join(os.sep, "bin", "tool")
    assert children._supervised_program(["tool"], {}, None) == found[0]


def test_a_launch_that_fails_removes_what_the_sandbox_prepared(_floor_monkeypatch) -> None:
    removed: list[str | None] = []

    async def create(*_argv, **_kwargs):
        raise OSError("no spawn")

    _prepared_as(_floor_monkeypatch, [os.path.join(os.sep, "bin", "tool")], "cleanup-file", create)
    _floor_monkeypatch.setattr(children, "spawn", _Rebound(spawn, _remove_cleanup=removed.append))
    with pytest.raises(OSError, match="no spawn"):
        _run(_launch())
    assert removed == ["cleanup-file"]


def test_a_windows_launch_starts_the_child_suspended_and_holds_it_in_its_job(
    _floor_monkeypatch,
) -> None:
    created: list[Any] = []
    held: list[Any] = []

    async def create(*argv, **kwargs):
        created.append((argv, kwargs))
        return "process"

    async def hold(app, proc, source):
        held.append((app, proc, source))
        return 7

    _prepared_as(_floor_monkeypatch, ["wrapped"], "cleanup-file", create)
    _floor_monkeypatch.setattr(
        children, "platform_compat", _Rebound(platform_compat, IS_WINDOWS=True, IS_POSIX=False)
    )
    _floor_monkeypatch.setattr(children, "_hold_in_job", hold)
    launched = _run(_launch(merge_stderr=True, has_input=False))
    argv, kwargs = created[0]
    assert launched == ("process", None, 7, "cleanup-file") and argv == ("wrapped",)
    assert kwargs["creationflags"] == (
        platform_compat.CREATE_NEW_PROCESS_GROUP
        | platform_compat._SUBPROCESS_NO_WINDOW
        | platform_compat.CREATE_SUSPENDED
    )
    assert kwargs["stdin"] == asyncio.subprocess.DEVNULL
    assert kwargs["stderr"] == asyncio.subprocess.STDOUT
    assert held == [(APP, "process", "app_context")]


@pytest.mark.parametrize(
    ("job", "resumed"), [(None, False), (7, False), (7, True)], ids=["no-job", "no-resume", "held"]
)
def test_a_windows_child_runs_only_once_it_is_in_its_job(_floor_monkeypatch, job, resumed) -> None:
    calls: list[tuple[Any, ...]] = []

    def open_job(pid, *, max_procs, max_memory_bytes):
        calls.append(("open", pid, max_procs, max_memory_bytes))
        return job

    def resume(pid):
        calls.append(("resume", pid))
        return resumed

    async def discard(_proc):
        calls.append(("discard",))

    _floor_monkeypatch.setattr(
        children,
        "platform_compat",
        _Rebound(
            platform_compat,
            IS_WINDOWS=True,
            open_kill_on_close_job=open_job,
            resume_process_main_thread=resume,
            _terminate_windows_tree_job=lambda handle: calls.append(("terminate", handle)),
            close_process_handle=lambda handle: calls.append(("close", handle)),
            _discard_output_until_exit=discard,
        ),
    )
    _floor_monkeypatch.setattr(
        children, "sandbox", _Rebound(sandbox, _cgroup_limits_from_config=lambda: (6, 256, 0, 0))
    )

    async def scenario():
        proc = _Proc()
        if job is not None and resumed:
            return await children._hold_in_job(APP, proc, "app_backend"), proc.killed
        with pytest.raises(children.SandboxedChildRefused) as refused:
            await children._hold_in_job(APP, proc, "app_backend")
        return refused.value.reason, proc.killed

    answer, killed = _run(scenario())
    opened = ("open", UNALLOCATABLE_PID, 6, 256 * 1024 * 1024)
    if job is None:
        assert (answer, killed) == (host.UNSUPPORTED_HOST, 1)
        assert calls == [opened, ("discard",)]
    elif not resumed:
        assert (answer, killed) == (host.UNSUPPORTED_HOST, 1)
        resumed_call = ("resume", UNALLOCATABLE_PID)
        assert calls == [opened, resumed_call, ("terminate", 7), ("close", 7), ("discard",)]
    else:
        assert (answer, killed) == (7, 0)
        assert calls == [opened, ("resume", UNALLOCATABLE_PID)]


def test_a_windows_child_its_job_cannot_hold_is_a_failed_launch_not_a_denial(
    _floor_monkeypatch, monkeypatch
) -> None:
    # Its start was admitted (one allowed row), so the row the refusal writes says the
    # launch failed rather than a second admission decision that contradicts it.
    rows: list[dict[str, Any]] = []

    async def discard(_proc):
        return None

    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **row: rows.append(row))
    )
    _floor_monkeypatch.setattr(
        children,
        "platform_compat",
        _Rebound(
            platform_compat,
            IS_WINDOWS=True,
            open_kill_on_close_job=lambda _pid, **_limits: None,
            _discard_output_until_exit=discard,
        ),
    )
    _floor_monkeypatch.setattr(
        children, "sandbox", _Rebound(sandbox, _cgroup_limits_from_config=lambda: (6, 256, 0, 0))
    )

    async def scenario():
        with pytest.raises(children.SandboxedChildRefused) as refused:
            await children._hold_in_job(APP, _Proc(), "app_backend")
        return refused.value.reason

    assert _run(scenario()) == host.UNSUPPORTED_HOST
    assert [(r["outcome"], r["source"], r["operation"]) for r in rows] == [
        ("failed", "app_backend", "app_execution_admission")
    ]


# ── a start in flight ───────────────────────────────────────────────────────


class _SettledChild:
    def __init__(self) -> None:
        self.reasons: list[str] = []

    def _request_stop(self, reason: str) -> None:
        self.reasons.append(reason)

    async def _until_stopped(self) -> bool:
        return True


def test_a_pending_start_that_never_settles_does_not_confirm_a_stop(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(children, "_STOP_MARGIN_SECS", 0)

    async def scenario():
        return await children._PendingStart()._until_stopped()

    assert _run(scenario()) is False


def test_a_pending_start_hands_a_stop_to_the_child_it_settles_on() -> None:
    async def scenario():
        empty = children._PendingStart()
        empty._settle(None)
        childless = await empty._until_stopped()
        pending, child = children._PendingStart(), _SettledChild()
        pending._request_stop(host.TEARDOWN)
        pending._settle(child)
        pending._request_stop(children.STOPPED)
        return childless, child.reasons, await pending._until_stopped()

    assert _run(scenario()) == (True, [host.TEARDOWN, children.STOPPED], True)


def test_a_child_whose_launch_outlived_a_disable_stays_registered_while_it_stops(
    _floor_monkeypatch,
) -> None:
    # A disable opened and closed its fence during the launch, so the child it produces
    # is refused at registration: it is asked to stop and stays in the live set until
    # its tree is gone, so a teardown's retry still waits for it.
    from kiro_crew.bot_chat_app_tools import app_stop_fence

    async def scenario():
        proc = _Proc()

        async def launch(_app, _argv, **_options):
            async with app_stop_fence(APP):
                pass
            return proc, None, None, None

        _floor_monkeypatch.setattr(children, "_launch", launch)
        child = await children.start_child(APP, ["tool"], source="app_context")
        kept, reason = host.live_children(APP) == (child,), child.stop_reason
        proc.output()
        proc.exit(143)
        return kept, reason, await child.wait(), host.live_children(APP)

    assert _run(scenario()) == (True, children.TEARDOWN, 143, ())


def test_a_start_cancelled_during_its_launch_stops_the_child_it_produced(
    _floor_monkeypatch,
) -> None:
    async def scenario():
        proc = _Proc()
        launched, release = asyncio.Event(), asyncio.Event()

        async def launch(_app, _argv, **_options):
            launched.set()
            await release.wait()
            return proc, None, None, None

        _floor_monkeypatch.setattr(children, "_launch", launch)
        start = asyncio.ensure_future(children.start_child(APP, ["tool"], source="app_context"))
        await launched.wait()
        start.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await start
        (child,) = host.live_children(APP)
        reason = child.stop_reason
        proc.output()
        proc.exit(143)
        return reason, await child.wait()

    assert _run(scenario()) == (children.STOPPED, 143)
