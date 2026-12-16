"""Tests: crash_guard crash-log path pinning.

asyncio reports unretrieved task exceptions at GC time, which can be long after
the owning process (or test) tore its environment down. If the crash-log path
were resolved lazily at write time, such a record could land in whichever
``KIROCREW_HOME`` happened to be in effect then — including a developer's live
data home while the suite runs. ``install_loop_handler`` therefore pins the path
to the config dir that was active when the handler was installed.
"""

from __future__ import annotations

import ast
import asyncio
import atexit
import builtins
import faulthandler
import gc
import logging
import sys
from pathlib import Path

import pytest

from kiro_crew import crash_guard, platform_compat
from kiro_crew.testing.wait import finished


@pytest.fixture(autouse=True)
def _restore_crash_log():
    """Keep the module-level pinned path from leaking between tests."""
    saved = crash_guard._CRASH_LOG
    yield
    crash_guard._CRASH_LOG = saved


class TestInstallLoopHandler:
    def test_pins_crash_log_to_current_config_dir(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home_a"))
        crash_guard._CRASH_LOG = None
        loop = asyncio.new_event_loop()
        try:
            crash_guard.install_loop_handler(loop)
            assert loop.get_exception_handler() is crash_guard._asyncio_exception_handler
        finally:
            loop.close()

        assert crash_guard._CRASH_LOG == tmp_path / "home_a" / "logs" / "crash.log"

    def test_write_uses_pinned_path_after_home_changes(self, tmp_path, monkeypatch):
        """A late (GC-time) write must not follow a since-changed home."""
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home_a"))
        crash_guard._CRASH_LOG = None
        loop = asyncio.new_event_loop()
        try:
            crash_guard.install_loop_handler(loop)
        finally:
            loop.close()

        # Simulate the environment being restored (monkeypatch teardown, home
        # switch) before the deferred write happens.
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home_b"))
        crash_guard._write_crash("ASYNCIO UNHANDLED: late report")

        pinned = tmp_path / "home_a" / "logs" / "crash.log"
        assert "late report" in pinned.read_text()
        assert not (tmp_path / "home_b" / "logs" / "crash.log").exists()

    def test_path_resolution_failure_still_installs_handler(self, monkeypatch):
        """Path resolution is best-effort — it must never block the handler."""
        monkeypatch.setattr(
            crash_guard, "_crash_log_path", lambda: (_ for _ in ()).throw(OSError("nope"))
        )
        crash_guard._CRASH_LOG = None
        loop = asyncio.new_event_loop()
        try:
            crash_guard.install_loop_handler(loop)
            assert loop.get_exception_handler() is crash_guard._asyncio_exception_handler
        finally:
            loop.close()
        assert crash_guard._CRASH_LOG is None


class TestUnclosedConnectionDowngrade:
    """Unclosed-connection GC noise is downgraded to WARNING, not ERROR."""

    def test_unclosed_connection_logged_at_warning(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        crash_guard._CRASH_LOG = None
        loop = asyncio.new_event_loop()
        try:
            crash_guard.install_loop_handler(loop)
        finally:
            loop.close()

        import logging

        with caplog.at_level(logging.WARNING, logger="kiro_crew.crash_guard"):
            crash_guard._asyncio_exception_handler(loop, {"message": "Unclosed connection"})

        assert any("noise" in r.message for r in caplog.records)
        assert all(r.levelno <= logging.WARNING for r in caplog.records)
        # Must NOT write to crash.log
        crash_log = tmp_path / "home" / "logs" / "crash.log"
        assert not crash_log.exists()

    def test_unclosed_client_session_also_downgraded(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        crash_guard._CRASH_LOG = None
        loop = asyncio.new_event_loop()
        try:
            crash_guard.install_loop_handler(loop)
        finally:
            loop.close()

        import logging

        with caplog.at_level(logging.WARNING, logger="kiro_crew.crash_guard"):
            crash_guard._asyncio_exception_handler(loop, {"message": "Unclosed client session"})

        assert any("noise" in r.message for r in caplog.records)
        assert all(r.levelno <= logging.WARNING for r in caplog.records)

    def test_non_unclosed_message_still_errors(self, tmp_path, monkeypatch, caplog):
        """Other no-exception messages must still go to ERROR + crash.log."""
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        crash_guard._CRASH_LOG = None
        loop = asyncio.new_event_loop()
        try:
            crash_guard.install_loop_handler(loop)
        finally:
            loop.close()

        import logging

        with caplog.at_level(logging.ERROR, logger="kiro_crew.crash_guard"):
            crash_guard._asyncio_exception_handler(loop, {"message": "Some other problem"})

        assert any(r.levelno == logging.ERROR for r in caplog.records)
        crash_log = tmp_path / "home" / "logs" / "crash.log"
        assert crash_log.exists()
        assert "Some other problem" in crash_log.read_text()


class TestWindowsProactorShutdownDowngrade:
    """A reset repeated by Proactor's close callback is disconnect noise."""

    def test_connection_lost_callback_reset_is_warning_only(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        crash_guard._CRASH_LOG = None
        loop = asyncio.new_event_loop()
        try:
            crash_guard.install_loop_handler(loop)
        finally:
            loop.close()

        import logging

        with caplog.at_level(logging.WARNING, logger="kiro_crew.crash_guard"):
            crash_guard._asyncio_exception_handler(
                loop,
                {
                    "message": (
                        "Exception in callback "
                        "_ProactorBasePipeTransport._call_connection_lost(None)"
                    ),
                    "exception": ConnectionResetError(10054, "peer reset"),
                },
            )

        assert any("noise" in record.message for record in caplog.records)
        assert all(record.levelno <= logging.WARNING for record in caplog.records)
        assert not (tmp_path / "home" / "logs" / "crash.log").exists()

    def test_other_connection_reset_stays_an_error(self, tmp_path, monkeypatch, caplog):
        """A task-level reset may be a real defect and must retain crash evidence."""
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        crash_guard._CRASH_LOG = None
        loop = asyncio.new_event_loop()
        try:
            crash_guard.install_loop_handler(loop)
        finally:
            loop.close()

        import logging

        with caplog.at_level(logging.ERROR, logger="kiro_crew.crash_guard"):
            crash_guard._asyncio_exception_handler(
                loop,
                {
                    "message": "Task exception was never retrieved",
                    "exception": ConnectionResetError(10054, "peer reset"),
                },
            )

        assert any(record.levelno == logging.ERROR for record in caplog.records)
        crash_log = tmp_path / "home" / "logs" / "crash.log"
        assert "Task exception was never retrieved" in crash_log.read_text()


class TestUnretrievedTaskAttribution:
    """A record for an unretrieved task names the task and its async generator."""

    @staticmethod
    def _handled_loop(tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        loop = asyncio.new_event_loop()
        crash_guard.install_loop_handler(loop)
        crash_guard._CRASH_LOG = tmp_path / "crash.log"
        return loop

    @pytest.mark.parametrize(
        ("start", "error"),
        [
            pytest.param(
                lambda agen: agen.aclose(),
                "aclose(): asynchronous generator is already running",
                id="aclose",
            ),
            pytest.param(
                lambda agen: agen.asend(None),
                "anext(): asynchronous generator is already running",
                id="asend",
            ),
        ],
    )
    def test_bare_generator_task_names_the_suspended_generator(
        self, tmp_path, monkeypatch, caplog, start, error
    ):
        """The loop's async-generator finalizer runs ``create_task(agen.aclose())``.

        On a generator suspended in an ``await`` that task raises frameless from C.
        """

        suspended = asyncio.Event()
        crash_log = tmp_path / "crash.log"

        async def suspended_ticker():
            while True:
                suspended.set()
                await asyncio.get_running_loop().create_future()  # never resolved
                yield 1

        async def consume(agen):
            async for _ in agen:
                pass

        async def drop_bare_generator_task():
            loop = asyncio.get_running_loop()
            agen = suspended_ticker()
            holder = loop.create_task(consume(agen))
            await suspended.wait()  # the generator is suspended in its await
            task = loop.create_task(start(agen))
            await asyncio.wait({task})  # raises at once: the generator is running
            del task  # dropped unretrieved: the handler writes the record
            holder.cancel()
            await asyncio.wait({holder})

        loop = self._handled_loop(tmp_path, monkeypatch)
        try:
            with caplog.at_level(logging.ERROR, logger="kiro_crew.crash_guard"):
                loop.run_until_complete(
                    finished(drop_bare_generator_task(), "the bare generator task")
                )
        finally:
            loop.close()

        code = suspended_ticker.__code__
        generator_line = (
            f"Async generator: {suspended_ticker.__qualname__} "
            f"({code.co_filename}:{code.co_firstlineno})"
        )
        text = crash_log.read_text(encoding="utf-8")
        (record,) = [r for r in text.split("=" * 72) if error in r]
        assert generator_line in record
        assert "(no traceback: the exception carries no Python frames)" in record
        (message,) = [r.getMessage() for r in caplog.records if error in r.getMessage()]
        assert "\nTask: <Task finished" in message
        assert generator_line in message

    def test_named_task_keeps_its_traceback_and_names_the_task(self, tmp_path, monkeypatch):
        async def failing_step():
            raise ValueError("step failed")

        async def leave_unretrieved():
            task = asyncio.get_running_loop().create_task(
                failing_step(), name="crash-guard-named-task"
            )
            await asyncio.wait({task})  # finishes without retrieving it
            del task
            gc.collect()

        loop = self._handled_loop(tmp_path, monkeypatch)
        try:
            loop.run_until_complete(finished(leave_unretrieved(), "the named task"))
        finally:
            loop.close()

        text = (tmp_path / "crash.log").read_text(encoding="utf-8")
        # Only this task's record: a neighbour's task collected meanwhile may add its own.
        (record,) = [r for r in text.split("=" * 72) if "name='crash-guard-named-task'" in r]
        task_line = next(line for line in record.splitlines() if line.startswith("Task: "))
        assert failing_step.__qualname__ in task_line
        assert "Traceback (most recent call last)" in record
        assert 'raise ValueError("step failed")' in record
        assert "Async generator:" not in record
        assert "no traceback" not in record


class TestInstallIdempotent:
    """``install()`` is documented "Idempotent." — pin the early-return contract.

    Without these tests, the ``if _INSTALLED: return`` arc in ``install()`` runs
    only when two tests calling ``install()`` land in the same pytest-xdist worker,
    so its line coverage is a scheduling coin flip that flips the per-file
    coverage floor on unrelated PRs. These tests exercise that arc
    unconditionally and deterministically: one sets the flag explicitly, the
    other forces the flag off so the first call is the real installation and
    the second call takes the early return.

    Both tests monkeypatch ``atexit.register`` (to a recorder) and
    ``faulthandler.enable`` (to a no-op) BEFORE calling ``install()``, so no
    real registration and no faulthandler re-targeting ever happens: pytest's
    own faulthandler plugin binds the dump fd to the real stderr, and a bare
    ``faulthandler.enable()`` inside a test would silently re-point fatal-signal
    dumps at the captured ``sys.stderr`` for the rest of the worker process.
    """

    @pytest.fixture(autouse=True)
    def _restore_install_state(self, tmp_path, monkeypatch):
        """Save/restore the module globals the tests mutate.

        ``_CRASH_LOG`` is restored by the module-level autouse fixture. The
        atexit and faulthandler side effects need no rollback because both are
        monkeypatched away before any ``install()`` call in this class.
        """
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        saved_installed = crash_guard._INSTALLED
        saved_hook = sys.excepthook
        yield
        crash_guard._INSTALLED = saved_installed
        sys.excepthook = saved_hook

    @staticmethod
    def _neutralize_globals(monkeypatch) -> list[object]:
        """Spy ``atexit.register`` and no-op ``faulthandler.enable``."""
        registrations: list[object] = []
        monkeypatch.setattr(atexit, "register", lambda fn, *a, **kw: registrations.append(fn))
        monkeypatch.setattr(faulthandler, "enable", lambda *a, **kw: None)
        return registrations

    def test_early_return_when_flag_already_set(self, monkeypatch):
        """The early-return arc, exercised regardless of prior worker state."""
        crash_guard._INSTALLED = True
        registrations = self._neutralize_globals(monkeypatch)
        hook_before = sys.excepthook
        crash_log_before = crash_guard._CRASH_LOG

        crash_guard.install()

        assert sys.excepthook is hook_before
        assert registrations == []
        assert crash_guard._CRASH_LOG is crash_log_before

    def test_second_install_is_a_noop(self, monkeypatch):
        """A real install followed by a second call that must change nothing."""
        crash_guard._INSTALLED = False  # deterministic: first call really installs
        registrations = self._neutralize_globals(monkeypatch)

        crash_guard.install()

        assert crash_guard._INSTALLED is True
        assert registrations == [crash_guard._atexit_handler]
        assert sys.excepthook is crash_guard._excepthook
        crash_log_after_first = crash_guard._CRASH_LOG
        assert crash_log_after_first is not None

        crash_guard.install()

        assert sys.excepthook is crash_guard._excepthook
        assert registrations == [crash_guard._atexit_handler]
        assert crash_guard._CRASH_LOG is crash_log_after_first


class TestFaulthandlerThreadScope:
    """On Windows the fatal-error dump covers the calling thread only.

    faulthandler's Windows handler also runs for an exception that the OS raises
    and handles inside a call: a UI Automation hit test on a WinForms window
    raises one on every call. An all-thread dump then reads frames that other
    threads can be changing and can fault inside the call. The tests spy
    ``faulthandler.enable`` and never call the real one, for the reason
    ``TestInstallIdempotent`` gives, and choose the platform through
    ``platform_compat.IS_WINDOWS``, the flag ``crash_guard`` reads when it runs.
    """

    @staticmethod
    def _install(monkeypatch, tmp_path, *, windows: bool) -> list:
        """Run a first ``install()`` with ``IS_WINDOWS`` set; the ``enable`` calls it made."""
        calls: list[tuple[tuple, dict]] = []
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        monkeypatch.setattr(crash_guard, "_INSTALLED", False)
        monkeypatch.setattr(sys, "excepthook", sys.excepthook)
        monkeypatch.setattr(atexit, "register", lambda fn, *a, **kw: None)
        monkeypatch.setattr(faulthandler, "enable", lambda *a, **kw: calls.append((a, kw)))
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
        crash_guard.install()
        return calls

    def test_windows_dumps_the_current_thread_only(self, monkeypatch, tmp_path):
        calls = self._install(monkeypatch, tmp_path, windows=True)

        assert calls == [((), {"all_threads": False})]

    def test_linux_and_macos_keep_the_all_thread_dump(self, monkeypatch, tmp_path):
        """Off Windows the call takes no arguments, so ``all_threads`` keeps its default."""
        calls = self._install(monkeypatch, tmp_path, windows=False)

        assert calls == [((), {})]

    def test_enable_faulthandler_is_the_only_place_that_turns_it_on(self):
        """No other module turns faulthandler on, for itself or for a child.

        The last ``faulthandler.enable`` call sets the thread scope for the
        process, so a second call site, or a child started with
        ``PYTHONFAULTHANDLER``, would choose the all-thread dump on Windows again.
        """
        own_file = Path(crash_guard.__file__)
        package = own_file.parent
        helper = next(
            (
                node
                for node in ast.walk(ast.parse(own_file.read_text(encoding="utf-8")))
                if isinstance(node, ast.FunctionDef) and node.name == "enable_faulthandler"
            ),
            None,
        )
        helper_lines = (
            range(helper.lineno, (helper.end_lineno or helper.lineno) + 1) if helper else range(0)
        )
        outside: list[str] = []
        inside = 0
        for path in sorted(package.rglob("*.py")):
            text = path.read_text(encoding="utf-8", errors="replace")
            if "faulthandler" not in text and "FAULTHANDLER" not in text:
                continue
            for node in ast.walk(ast.parse(text)):
                called = (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "enable"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "faulthandler"
                )
                imported = (
                    isinstance(node, ast.ImportFrom)
                    and node.module == "faulthandler"
                    and any(alias.name == "enable" for alias in node.names)
                )
                env = isinstance(node, ast.Constant) and node.value == "PYTHONFAULTHANDLER"
                if not (called or imported or env):
                    continue
                if path == own_file and node.lineno in helper_lines:
                    inside += 1
                else:
                    outside.append(f"{path.relative_to(package)}:{node.lineno}")

        assert outside == []
        assert inside == 2


class TestNonAsciiCrashRecord:
    """crash.log is written as utf-8, so a non-ASCII crash still lands whole.

    The writer is the last-resort diagnostic sink and its body sits inside
    ``except Exception: pass``. With a locale-encoded ``open()`` a cp1252 host
    raises ``UnicodeEncodeError`` on the first non-ASCII byte -- from the
    exception message, or from a source line echoed by
    ``traceback.print_exception`` -- and the swallow turns that into a missing
    or half-written record, as reported from a native Windows install. These
    tests force an ASCII default so the locale-encoded variant reproduces that
    loss here, on any host.
    """

    # ``open()`` parameters after ``mode``, in positional order — the fixture
    # normalizes positionals into keywords so it still sees an ``encoding``
    # passed as ``open(path, "a", -1, "utf-8")``. Without that, a caller using
    # positional form would silently escape the forced ASCII default and these
    # tests would pass without exercising the guard at all.
    _OPEN_PARAMS = ("buffering", "encoding", "errors", "newline", "closefd", "opener")

    @pytest.fixture
    def ascii_default_open(self, monkeypatch):
        """Make an ``open()`` that names no ``encoding=`` behave like cp1252/ascii.

        This is the host condition the ticket reports, expressed without
        depending on the test machine's locale or on ``PYTHONUTF8``.
        """
        real_open = builtins.open
        params = self._OPEN_PARAMS

        def _open(file, mode="r", *args, **kwargs):
            kwargs.update(zip(params, args))
            if "b" not in mode and kwargs.get("encoding") is None:
                kwargs["encoding"] = "ascii"
            return real_open(file, mode, **kwargs)

        monkeypatch.setattr(builtins, "open", _open)

    @pytest.mark.parametrize("positional", [False, True])
    def test_fixture_really_forces_an_ascii_default(self, tmp_path, ascii_default_open, positional):
        """Pin the fixture itself: unless a call names utf-8, ASCII is enforced.

        The two tests below only prove anything while this holds, and it is the
        half a later refactor can silently break — by passing ``encoding``
        positionally, which would leave the default untouched.
        """
        target = tmp_path / "probe.txt"
        with pytest.raises(UnicodeEncodeError):
            with open(target, "w") as f:
                f.write("café")

        # A call that DOES name utf-8, keyword or positional, is left alone.
        if positional:
            handle = open(target, "w", -1, "utf-8")
        else:
            handle = open(target, "w", encoding="utf-8")
        with handle as f:
            f.write("café")
        assert target.read_text(encoding="utf-8") == "café"

    @staticmethod
    def _raise_non_ascii() -> tuple:
        """Raise with a non-ASCII message from a non-ASCII source line."""
        try:
            raise RuntimeError("🐾 gateway startup failed — café")  # noqa: RUF001
        except RuntimeError:
            return sys.exc_info()

    def test_full_record_survives_an_ascii_default_encoding(self, tmp_path, ascii_default_open):
        crash_log = tmp_path / "crash.log"
        crash_guard._CRASH_LOG = crash_log
        exc_info = self._raise_non_ascii()

        crash_guard._write_crash(
            f"UNHANDLED EXCEPTION: {exc_info[0].__name__}: {exc_info[1]}", exc_info
        )

        text = crash_log.read_text(encoding="utf-8")
        # The header glyph and the accented word both reach the file...
        assert "🐾" in text
        assert "café" in text
        # ...and the record is whole: traceback, the echoed source line that
        # carries the non-ASCII literal, and the closing separator.
        assert "Traceback (most recent call last)" in text
        assert "_raise_non_ascii" in text
        assert 'raise RuntimeError("🐾 gateway startup failed — café")' in text
        assert text.rstrip().endswith("=" * 72)

    def test_unencodable_surrogate_does_not_lose_the_record(self, tmp_path, ascii_default_open):
        """``errors="backslashreplace"`` keeps even a lone surrogate writable.

        A surrogate reaches the writer from any string built out of undecodable
        OS bytes (``surrogateescape``), and utf-8 alone cannot encode it -- so
        without the error handler the record is swallowed like before.
        """
        crash_log = tmp_path / "crash.log"
        crash_guard._CRASH_LOG = crash_log

        crash_guard._write_crash("UNHANDLED EXCEPTION: OSError: bad path \ud800 tail")

        text = crash_log.read_text(encoding="utf-8")
        assert "bad path" in text
        assert "tail" in text
        assert text.rstrip().endswith("=" * 72)


class TestRecordNamesItsBuild:
    """A record names the version and install folder that wrote it."""

    def test_record_carries_version_and_install_after_pid(self, tmp_path):
        from pathlib import Path

        import kiro_crew

        crash_log = tmp_path / "crash.log"
        crash_guard._CRASH_LOG = crash_log

        crash_guard._write_crash("UNHANDLED EXCEPTION: probe")

        lines = crash_log.read_text(encoding="utf-8").splitlines()
        assert lines[1:3] == ["=" * 72, "UNHANDLED EXCEPTION: probe"]
        assert lines[3].startswith("Time: ")
        assert lines[4].startswith("PID:  ")
        install = str(Path(kiro_crew.__file__).resolve().parent)
        version_line = f"Version: {kiro_crew.__version__}"
        assert lines[5:8] == [version_line, f"Install: {install}", "-" * 72]

    def test_unreadable_version_writes_unknown(self, tmp_path, monkeypatch):
        import kiro_crew
        from kiro_crew import install_liveness

        monkeypatch.delattr(kiro_crew, "__version__")
        identity = install_liveness._read_build_identity()
        assert identity[0] == "unknown"
        monkeypatch.setattr(install_liveness, "BUILD_IDENTITY", identity)
        crash_log = tmp_path / "crash.log"
        crash_guard._CRASH_LOG = crash_log

        crash_guard._write_crash("UNHANDLED EXCEPTION: probe")

        text = crash_log.read_text(encoding="utf-8")
        assert "Version: unknown\n" in text
        assert text.rstrip().endswith("=" * 72)

    def test_line_break_in_a_value_stays_on_one_line(self):
        from kiro_crew import install_liveness

        assert install_liveness._one_line("/a\nb\r\nc") == "/a b c"
        assert install_liveness._one_line("") == "unknown"
