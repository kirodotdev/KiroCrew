"""A managed MCP server exits on SIGTERM/SIGINT without interpreter finalization.

Tool work runs on a daemon thread, so a normal shutdown finalizes the stdio
streams while that thread may still be using them, and CPython can abort with
``_enter_buffered_busy`` (SIGABRT). ``run_mcp_stdio_loop`` installs the same
hard exit the gateway stub uses, and only on the main thread, because
``signal.signal`` refuses any other.
"""

from __future__ import annotations

import signal
import threading

import pytest

from kiro_crew import mcp_shared
from kiro_crew.testing import wait


class _Stream:
    def __init__(self, name: str, calls: list[str]) -> None:
        self._name = name
        self._calls = calls

    def flush(self) -> None:
        self._calls.append(f"flush:{self._name}")

    def write(self, _text: str) -> int:
        self._calls.append(f"write:{self._name}")
        return 0


class TestHardExitOnSignal:
    def test_drains_logging_flushes_stderr_exits_zero_and_leaves_stdout(self, monkeypatch) -> None:
        calls: list[str] = []
        monkeypatch.setattr(mcp_shared.logging, "shutdown", lambda: calls.append("logging"))
        monkeypatch.setattr(mcp_shared.sys, "stdout", _Stream("out", calls))
        monkeypatch.setattr(mcp_shared.sys, "stderr", _Stream("err", calls))
        monkeypatch.setattr(mcp_shared.os, "_exit", lambda code: calls.append(f"exit:{code}"))

        mcp_shared._hard_exit_on_signal(signal.SIGTERM, None)

        # logging first so its records reach stderr before the flush; stdout is
        # never touched, because another thread may hold its lock.
        assert calls == ["logging", "flush:err", "exit:0"]

    @pytest.mark.parametrize(
        "error",
        [
            ValueError("I/O operation on closed file"),
            # The signal landed while the main thread was inside a stderr write.
            RuntimeError("reentrant call inside <_io.BufferedWriter name='<stderr>'>"),
        ],
    )
    def test_exit_still_fires_when_the_stderr_flush_fails(self, monkeypatch, error) -> None:
        codes: list[int] = []

        class _Closed:
            def flush(self) -> None:
                raise error

        monkeypatch.setattr(mcp_shared.logging, "shutdown", lambda: None)
        monkeypatch.setattr(mcp_shared.sys, "stderr", _Closed())
        monkeypatch.setattr(mcp_shared.os, "_exit", codes.append)

        mcp_shared._hard_exit_on_signal(signal.SIGTERM, None)

        assert codes == [0]

    def test_cleanup_hook_runs_off_the_signal_thread_before_exit(self, monkeypatch) -> None:
        calls: list[str] = []
        hook_threads: list[threading.Thread] = []

        def cleanup() -> None:
            hook_threads.append(threading.current_thread())
            calls.append("cleanup")

        monkeypatch.setattr(mcp_shared.logging, "shutdown", lambda: calls.append("logging"))
        monkeypatch.setattr(mcp_shared.sys, "stderr", _Stream("err", calls))
        monkeypatch.setattr(mcp_shared.os, "_exit", lambda code: calls.append(f"exit:{code}"))

        mcp_shared._hard_exit_after_cleanup(cleanup, threading.Event(), signal.SIGTERM, None)

        assert hook_threads and hook_threads[0] is not threading.current_thread()
        assert calls == ["cleanup", "logging", "flush:err", "exit:0"]

    def test_cleanup_hook_is_bounded_and_exit_still_fires(self, monkeypatch) -> None:
        started = threading.Event()
        release = threading.Event()
        codes: list[int] = []

        def cleanup() -> None:
            started.set()
            release.wait(wait.default_timeout())

        monkeypatch.setattr(mcp_shared, "_HARD_EXIT_CLEANUP_WAIT_SECS", 0.0)
        monkeypatch.setattr(mcp_shared.logging, "shutdown", lambda: None)
        monkeypatch.setattr(mcp_shared.sys, "stderr", _Stream("err", []))
        monkeypatch.setattr(mcp_shared.os, "_exit", codes.append)

        try:
            mcp_shared._hard_exit_after_cleanup(cleanup, threading.Event(), signal.SIGTERM, None)
            assert started.wait(wait.default_timeout()), "the cleanup thread never started"
            assert codes == [0]
        finally:
            release.set()

    def test_a_second_signal_during_cleanup_neither_reruns_it_nor_exits_early(
        self, monkeypatch
    ) -> None:
        runs: list[int] = []
        codes: list[int] = []
        running = threading.Event()
        release = threading.Event()

        def cleanup() -> None:
            runs.append(1)
            running.set()
            release.wait(wait.default_timeout())

        monkeypatch.setattr(mcp_shared, "_HARD_EXIT_CLEANUP_WAIT_SECS", wait.default_timeout())
        monkeypatch.setattr(mcp_shared.logging, "shutdown", lambda: None)
        monkeypatch.setattr(mcp_shared.sys, "stderr", _Stream("err", []))
        monkeypatch.setattr(mcp_shared.os, "_exit", codes.append)
        prior = mcp_shared._install_hard_exit_handlers(cleanup)
        try:
            handler = signal.getsignal(signal.SIGTERM)
            assert callable(handler)
            first = threading.Thread(target=handler, args=(signal.SIGTERM, None))
            first.start()
            assert running.wait(wait.default_timeout()), "the first cleanup never started"

            handler(signal.SIGINT, None)

            assert (runs, codes) == ([1], [])
            release.set()
            first.join(wait.default_timeout())
            assert not first.is_alive()
            assert (runs, codes) == ([1], [0])
        finally:
            release.set()
            for sig, old in prior.items():
                signal.signal(sig, signal.SIG_DFL if old is None else old)


class TestLoopInstallsTheHandler:
    @pytest.fixture
    def seen_during_loop(self, monkeypatch) -> dict:
        seen: dict = {}

        def fake_dispatch(*_args, **_kwargs) -> bool:
            seen["term"] = signal.getsignal(signal.SIGTERM)
            seen["int"] = signal.getsignal(signal.SIGINT)
            return False

        monkeypatch.setattr(mcp_shared, "_run_stdio_dispatch_loop", fake_dispatch)
        monkeypatch.setattr(mcp_shared, "snapshot_stdout_fd", lambda: None)
        monkeypatch.setattr(mcp_shared, "release_stdout_fd", lambda: None)
        return seen

    @staticmethod
    def _run() -> None:
        mcp_shared.run_mcp_stdio_loop("test-server", "0", lambda: [], lambda _n, _a: "")

    def test_installed_while_serving_and_restored_after(self, seen_during_loop) -> None:
        before = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT))

        self._run()

        assert seen_during_loop["term"] is mcp_shared._hard_exit_on_signal
        assert seen_during_loop["int"] is mcp_shared._hard_exit_on_signal
        assert (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)) == before

    def test_off_the_main_thread_it_serves_without_installing(self, seen_during_loop) -> None:
        errors: list[BaseException] = []

        def body() -> None:
            try:
                self._run()
            except BaseException as exc:  # pragma: no cover - reported below
                errors.append(exc)

        worker = threading.Thread(target=body)
        worker.start()
        worker.join(timeout=10)

        assert errors == []
        assert seen_during_loop["term"] is not mcp_shared._hard_exit_on_signal
