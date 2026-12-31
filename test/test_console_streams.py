"""``print()`` in a running gateway never waits on a terminal or pipe nobody reads."""

from __future__ import annotations

import contextlib
import io
import os
import queue
import sys
import threading
from collections.abc import Callable, Iterator
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import console_streams
from kiro_crew._bootstrap import _reader_gone
from kiro_crew.cli import main
from kiro_crew.cli_logging import _stop_log_queue_listener, flush_log_queue_before_exec
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

#: More than any pipe holds, so writing it blocks until somebody reads.
_FILLER = "x" * 500_000


class _Pipe:
    """A pipe standing in for one console stream; nobody reads it before ``next_line``."""

    def __init__(self) -> None:
        reader, writer = os.pipe()
        self.reader = open(reader, encoding="utf-8")
        self.stream = open(writer, "w", buffering=1, encoding="utf-8")
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.pump = threading.Thread(target=self._pump, daemon=True)

    def _pump(self) -> None:
        for line in self.reader:
            self.lines.put(line.rstrip("\n"))
        self.lines.put(None)

    def next_line(self, awaited: str = "a line") -> str | None:
        if self.pump.ident is None:
            self.pump.start()
        try:
            return self.lines.get(timeout=FALLBACK_TIMEOUT_SECS)
        except queue.Empty:
            pytest.fail(f"still waiting for {awaited} from the pipe")

    def read_all(self) -> list[str | None]:
        self.stream.close()
        return list(iter(lambda: self.next_line("the end of the output"), None))


@contextlib.contextmanager
def _console(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[_Pipe, _Pipe]]:
    """Both console streams on pipes. Not a fixture: pytest's capture would undo its setup."""
    pipes = out, err = _Pipe(), _Pipe()
    with monkeypatch.context() as patched:
        patched.setattr(sys, "stdout", out.stream)
        patched.setattr(sys, "stderr", err.stream)
        try:
            yield out, err
        finally:
            for pipe in pipes:
                if pipe.pump.ident is None:
                    pipe.reader.close()  # a write still stuck on it now fails
            console_streams.restore_console(FALLBACK_TIMEOUT_SECS)
            for pipe in pipes:
                with contextlib.suppress(OSError):
                    pipe.stream.close()
                if pipe.pump.ident is not None:
                    pipe.pump.join(FALLBACK_TIMEOUT_SECS)
                    assert not pipe.pump.is_alive(), "the pipe never reached its end"
                    pipe.reader.close()


def _returns(call: Callable[[], object]) -> bool:
    """Whether *call* comes back; one that blocks is let go when ``_console`` closes the pipe."""
    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    thread.join(FALLBACK_TIMEOUT_SECS)
    return not thread.is_alive()


def test_lines_arrive_in_order_and_the_streams_come_back(monkeypatch):
    with _console(monkeypatch) as (out, err):
        console_streams.move_console_off_loop()
        held = sys.stdout
        assert held is not out.stream and sys.stderr is not err.stream
        assert held.fileno() == out.stream.fileno()  # all but writing is the stream's own
        console_streams.drain_console(FALLBACK_TIMEOUT_SECS)
        assert held._thread is None  # boot pays for no thread before the first text
        with patch.object(threading.Thread, "start", side_effect=RuntimeError):
            print("no thread")
            with pytest.raises(OSError, match="no thread"):
                sys.stdout.written().result(FALLBACK_TIMEOUT_SECS)
        assert held._thread is None  # it did not raise; the next write tries again
        sys.stdout.writelines(["two\n", "three\n"])
        print("problem", file=sys.stderr)
        console_streams.restore_console(FALLBACK_TIMEOUT_SECS)
        assert sys.stdout is out.stream and sys.stderr is err.stream
        print("kept handle", file=held)
        assert out.read_all() == ["no thread", "two", "three", "kept handle"]
        assert err.read_all() == ["problem"]


def test_a_line_goes_out_whole_and_a_flush_sends_part_of_one(monkeypatch):
    with _console(monkeypatch) as (out, _err):
        console_streams.move_console_off_loop()
        print("part", end="", flush=True)
        assert _returns(lambda: os.read(out.reader.fileno(), 4))
        sys.stdout.write("ready")  # print() writes a line and its newline apart
        wait_until(lambda: sys.stdout._pending == 0)
        os.write(out.stream.fileno(), b"log record\n")  # another writer on the same pipe (2>&1)
        print()
        assert [out.next_line(), out.next_line()] == ["log record", "ready"]


def test_neither_a_print_nor_the_exit_waits_on_an_unread_pipe(monkeypatch):
    with _console(monkeypatch) as (out, _err):
        console_streams.move_console_off_loop()
        assert _returns(lambda: print(f"{_FILLER}\ngateway running", flush=True))
        assert _returns(lambda: [sys.stdout.flush() for _ in range(99)])
        assert sys.stdout._items.qsize() <= 3  # the text, its newline and one flush
        assert _returns(lambda: console_streams.drain_console(0.01))
        assert _returns(lambda: console_streams.restore_console(0.01))
        assert [out.next_line(), out.next_line()] == [_FILLER, "gateway running"]  # late, but there


def test_text_goes_through_an_adapter_over_the_stream_and_its_error_policy(monkeypatch):
    class _Adapter:  # what respells status symbols for a captured Windows stream
        def __init__(self, stream):
            self._stream = stream

        def write(self, text):
            return self._stream.write(text.replace("❌", "X"))

        def __getattr__(self, name):
            return getattr(self._stream, name)

    with _console(monkeypatch) as (out, _err):
        out.stream.reconfigure(encoding="ascii", errors="replace")
        with contextlib.redirect_stdout(_Adapter(out.stream)):
            console_streams.move_console_off_loop()
            print("❌ failed…")
            console_streams.restore_console(FALLBACK_TIMEOUT_SECS)
        assert out.next_line() == "X failed?"


def test_text_follows_a_log_rollover_that_repoints_the_descriptor(monkeypatch):
    with _console(monkeypatch) as (out, err):
        console_streams.move_console_off_loop()
        print("before")
        assert out.next_line() == "before"
        os.dup2(err.stream.fileno(), out.stream.fileno(), inheritable=False)
        print("after")
        assert err.next_line() == "after"


def test_text_past_the_size_limit_is_dropped_and_reported(monkeypatch):
    with _console(monkeypatch) as (out, _err):
        monkeypatch.setattr(console_streams, "_QUEUE_CHARS", len(_FILLER) + 11)
        console_streams.move_console_off_loop()
        assert _returns(lambda: sys.stdout.write(_FILLER + "\n"))
        for _ in range(50):
            sys.stdout.write("line 1\n")  # ten of these 350 characters fit
        written = sys.stdout.written()
        assert len(out.next_line()) == len(_FILLER)
        assert [out.next_line(), out.next_line()] == ["line 1", "lin"]
        assert out.next_line().startswith("[340 characters dropped")
        print("reading again")
        assert out.next_line() == "reading again"
        for late in (written, sys.stdout.written()):  # also once the gap has been reported
            with pytest.raises(OSError, match="dropped"):
                late.result(FALLBACK_TIMEOUT_SECS)


@pytest.mark.parametrize("unbuffered", [False, True])  # True: PYTHONUNBUFFERED
def test_a_reader_that_left_raises_only_where_the_write_is_waited_for(monkeypatch, unbuffered):
    with _console(monkeypatch) as (out, _err):
        if unbuffered:
            raw = open(out.stream.fileno(), "wb", buffering=0, closefd=False)
            sys.stdout = io.TextIOWrapper(raw, write_through=True)
        stream = sys.stdout
        console_streams.move_console_off_loop()
        out.reader.close()
        print("to nobody", flush=True)
        with pytest.raises(OSError) as left:  # what the ready line's wait gives run_cli
            sys.stdout.written().result(FALLBACK_TIMEOUT_SECS)
        assert _reader_gone(left.value)
        console_streams.drain_console(FALLBACK_TIMEOUT_SECS)
        console_streams.restore_console(FALLBACK_TIMEOUT_SECS)
        assert sys.stdout is stream


def test_a_missing_stream_and_one_with_no_descriptor_are_left_alone(monkeypatch):
    with monkeypatch.context() as patched:
        patched.setattr(sys, "stdout", text := io.StringIO())
        patched.setattr(sys, "stderr", None)
        console_streams.move_console_off_loop()
        assert (sys.stdout, sys.stderr) == (text, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["exit", "bounded exit", "exec"])
async def test_an_exit_or_exec_writes_the_queued_text_first(monkeypatch, path):
    drain = MagicMock(wraps=console_streams.drain_console)
    monkeypatch.setattr(console_streams, "drain_console", drain)
    with _console(monkeypatch) as (out, _err):
        console_streams.move_console_off_loop()
        print("Goodbye!")
        if path == "exec":
            await flush_log_queue_before_exec(FALLBACK_TIMEOUT_SECS)
        else:
            _stop_log_queue_listener(None if path == "exit" else FALLBACK_TIMEOUT_SECS)
        assert drain.call_count == 1 and drain.call_args.args[0] > 0
        assert out.next_line() == "Goodbye!"
        print("the exec failed")  # queuing goes on
        assert out.next_line() == "the exec failed"


def test_the_gateway_command_runs_its_loop_with_the_console_moved(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["kirocrew", "gateway"])
    with _console(monkeypatch) as (out, err):

        def _run(*_args, **_kwargs):
            assert sys.stdout is not out.stream and sys.stderr is not err.stream
            print("gateway running")

        with (
            patch("kiro_crew.cli_server._gateway", MagicMock(return_value=object())),
            patch("kiro_crew.cli.asyncio.run", side_effect=_run),
            # Both point the process-wide fault handler at stderr, here a pipe about to close.
            patch("kiro_crew.cli.enable_faulthandler"),
            patch("kiro_crew.cli._install_crash_guard"),
        ):
            main()
        assert sys.stdout is out.stream and sys.stderr is err.stream
        assert "gateway running" in out.read_all()
