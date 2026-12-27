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
import contextlib
import faulthandler
import gc
import io
import logging
import re
import sys
import threading
from pathlib import Path

import pytest

from kiro_crew import crash_guard, log_redaction, platform_compat, redaction_seams
from kiro_crew.security.redaction import REDACTION_UNAVAILABLE_TAG
from kiro_crew.testing.synthetic_credentials import synth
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
        saved_thread_hook = threading.excepthook
        yield
        crash_guard._INSTALLED = saved_installed
        sys.excepthook = saved_hook
        threading.excepthook = saved_thread_hook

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
        assert threading.excepthook is crash_guard._thread_excepthook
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
        monkeypatch.setattr(threading, "excepthook", threading.excepthook)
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


class TestCrashRecordIsMasked:
    """crash.log and the excepthook's stderr copy mask a credential as gateway.log does.

    When the mask itself fails, both keep the exception's type and frames and
    withhold the text they could not mask.

    Each test uses its own token value, built at run time, so an assertion names the
    one input it covers. The mask's tag differs with what this process has loaded
    (``[REDACTED]`` or ``[REDACTED: credential]``), so it is matched on its prefix.
    """

    @pytest.fixture
    def crash_log(self, tmp_path):
        crash_guard._CRASH_LOG = tmp_path / "crash.log"
        return tmp_path / "crash.log"

    @pytest.fixture
    def installed_literal(self):
        """Install a log filter that knows one literal secret value, for one test."""
        literal = "vault-" + synth(20, seed=21)
        saved = logging.getLogRecordFactory()
        logging.setLogRecordFactory(logging.LogRecord)  # a bare slot: install wraps it afresh
        try:
            log_redaction.install_log_redaction([literal])
            yield literal
        finally:
            logging.setLogRecordFactory(saved)

    def test_excepthook_masks_the_header_and_the_traceback(self, crash_log, capsys):
        """The header carries the outer message; only the traceback carries the cause."""
        outer, inner = synth(32, seed=11), synth(32, seed=12)
        try:
            try:
                raise ConnectionError(f"upstream said: Authorization: Bearer {inner}")
            except ConnectionError as cause:
                raise RuntimeError(f"request failed: Bearer {outer}") from cause
        except RuntimeError:
            crash_guard._excepthook(*sys.exc_info())

        text = crash_log.read_text(encoding="utf-8")
        assert outer not in text
        assert inner not in text
        header = text.splitlines()[2]
        assert header.startswith(
            "UNHANDLED EXCEPTION: RuntimeError: request failed: Bearer [REDACTED"
        )
        # The record is still whole: both tracebacks, their messages, the closing line.
        assert text.count("Traceback (most recent call last)") == 2
        assert "ConnectionError: upstream said: " in text
        assert "RuntimeError: request failed: Bearer [REDACTED" in text
        assert text.rstrip().endswith("=" * 72)
        # The copy on stderr, which is gateway.log for a detached gateway.
        err = capsys.readouterr().err
        assert outer not in err
        assert inner not in err
        assert err.count("Traceback (most recent call last)") == 2
        assert "RuntimeError: request failed: Bearer [REDACTED" in err

    def test_stderr_copy_is_the_default_hook_output_with_the_value_masked(self, crash_log, capsys):
        """Same frames, type and message as the default hook prints: only the value differs."""
        token = synth(32, seed=17)
        try:
            raise RuntimeError(f"request failed: Bearer {token}")
        except RuntimeError:
            exc_info = sys.exc_info()

        sys.__excepthook__(*exc_info)
        default = capsys.readouterr().err
        crash_guard._excepthook(*exc_info)
        masked = capsys.readouterr().err

        assert token in default
        assert token not in masked
        assert re.sub(r"\[REDACTED[^\]]*\]", "<masked>", masked) == default.replace(
            token, "<masked>"
        )

    def test_keyboard_interrupt_still_prints_and_records(self, crash_log, capsys):
        try:
            raise KeyboardInterrupt
        except KeyboardInterrupt:
            crash_guard._excepthook(*sys.exc_info())

        err = capsys.readouterr().err
        assert "Traceback (most recent call last)" in err
        assert err.rstrip().endswith("KeyboardInterrupt")
        assert "UNHANDLED EXCEPTION: KeyboardInterrupt: " in crash_log.read_text(encoding="utf-8")

    def test_no_stderr_prints_nothing_and_still_records(self, crash_log, monkeypatch):
        """``sys.stderr`` is None under pythonw: nothing is printed, as before."""
        calls: list[tuple] = []
        original = io.StringIO()
        monkeypatch.setattr(sys, "__excepthook__", lambda *exc: calls.append(exc))
        monkeypatch.setattr(sys, "stderr", None)
        monkeypatch.setattr(sys, "__stderr__", original)

        crash_guard._excepthook(ValueError, ValueError("gateway startup failed"), None)

        assert calls == []
        assert sys.stderr is None
        assert original.getvalue() == ""
        assert "ValueError: gateway startup failed" in crash_log.read_text(encoding="utf-8")

    def test_refused_stderr_write_never_replays_the_raw_exception(self, crash_log, monkeypatch):
        """A stream that refuses the masked text must not get the unmasked one instead."""
        calls: list[object] = []

        class _Refusing:
            def write(self, text: str) -> int:
                raise OSError("stream refused the write")

        refusing = _Refusing()
        monkeypatch.setattr(sys, "__excepthook__", lambda *exc: calls.append(sys.stderr))
        monkeypatch.setattr(sys, "stderr", refusing)

        crash_guard._excepthook(ValueError, ValueError("gateway startup failed"), None)

        assert calls == []  # the default hook would write the unmasked text
        assert sys.stderr is refusing
        assert "ValueError: gateway startup failed" in crash_log.read_text(encoding="utf-8")

    def test_strict_ascii_stderr_gets_the_masked_text_escaped(self, crash_log, monkeypatch):
        """A stream that cannot encode the text still gets the traceback, masked."""
        token = synth(32, seed=18)
        raw = io.BytesIO()
        monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(raw, encoding="ascii"))
        try:
            raise RuntimeError(f"caf\u00e9 request failed: Bearer {token}")
        except RuntimeError:
            crash_guard._excepthook(*sys.exc_info())

        err = raw.getvalue().decode("ascii")
        assert token not in err
        assert "Traceback (most recent call last)" in err
        assert "RuntimeError: caf\\xe9 request failed: Bearer [REDACTED" in err

    def test_unretrieved_task_masks_the_task_line_and_the_traceback(self, tmp_path, monkeypatch):
        """The asyncio path: the ``Task:`` line holds the task's repr, the traceback its text.

        The token the line is checked for sits in the task's name, ahead of the
        file path in the repr, so the 500-character cut cannot reach it.
        """
        token, name_token = synth(32, seed=13), synth(32, seed=20)

        async def failing_step():
            raise ValueError(f"POST failed: Bearer {token}")

        async def leave_unretrieved():
            task = asyncio.get_running_loop().create_task(
                failing_step(), name=f"crash-guard-masked-task Bearer {name_token}"
            )
            await asyncio.wait({task})  # finishes without retrieving it
            del task
            gc.collect()

        loop = TestUnretrievedTaskAttribution._handled_loop(tmp_path, monkeypatch)
        try:
            loop.run_until_complete(finished(leave_unretrieved(), "the masked task"))
        finally:
            loop.close()

        text = (tmp_path / "crash.log").read_text(encoding="utf-8")
        assert token not in text
        assert name_token not in text
        (record,) = [r for r in text.split("=" * 72) if "name='crash-guard-masked-task" in r]
        task_line = next(line for line in record.splitlines() if line.startswith("Task: "))
        assert "name='crash-guard-masked-task Bearer [REDACTED" in task_line
        assert "Traceback (most recent call last)" in record
        assert "ValueError: POST failed: Bearer [REDACTED" in record

    def test_message_without_an_exception_is_masked(self, crash_log):
        """asyncio's own message is the whole header when it passes no exception."""
        token = synth(32, seed=14)

        crash_guard._asyncio_exception_handler(
            None, {"message": f"Fatal error on transport: Bearer {token}"}
        )

        text = crash_log.read_text(encoding="utf-8")
        assert token not in text
        assert "ASYNCIO UNHANDLED (no exc): Fatal error on transport: Bearer [REDACTED" in text
        assert "Thread stacks at exit:" in text
        assert text.rstrip().endswith("=" * 72)

    def test_task_repr_is_masked_before_it_is_cut(self):
        """A token the 500-character cap cuts short must not keep its first characters."""
        token = synth(40, seed=15)
        kept = 5
        lead = "x" * (crash_guard._TASK_REPR_CAP - len(" Bearer ") - kept)

        class _Task:
            def __repr__(self) -> str:
                return f"{lead} Bearer {token}>"

        (line,) = crash_guard._task_lines({"future": _Task()})

        assert token[:kept] not in line
        assert line.startswith(f"Task: {lead} Bearer [")
        assert len(line) == len("Task: ") + crash_guard._TASK_REPR_CAP

    def test_installed_filter_masks_its_literal_value(self, crash_log, installed_literal):
        """The filter this process installed is the one used, with the values it knows."""
        try:
            raise OSError(f"cannot reach the vault with {installed_literal}")
        except OSError:
            exc_info = sys.exc_info()
        crash_guard._write_crash(f"UNHANDLED EXCEPTION: OSError: {exc_info[1]}", exc_info)

        text = crash_log.read_text(encoding="utf-8")
        assert installed_literal not in text
        assert text.count("cannot reach the vault with [REDACTED]") == 2

    def test_wrapped_log_factory_still_masks_the_literal_value(self, crash_log, installed_literal):
        """Another library's record factory around the redacting one must not hide it."""
        inner = logging.getLogRecordFactory()
        logging.setLogRecordFactory(lambda *args, **kwargs: inner(*args, **kwargs))

        crash_guard._write_crash(f"ATEXIT: cannot reach the vault with {installed_literal}")

        text = crash_log.read_text(encoding="utf-8")
        assert installed_literal not in text
        assert "ATEXIT: cannot reach the vault with [REDACTED]" in text

    def test_factory_requiring_func_and_sinfo_masks_header(self, crash_log, installed_literal):
        inner = logging.getLogRecordFactory()

        def factory(name, level, fn, lno, msg, args, exc_info, func, sinfo, /):
            return inner(name, level, fn, lno, msg, args, exc_info, func, sinfo)

        logging.setLogRecordFactory(factory)
        crash_guard._write_crash(f"ATEXIT: cannot reach the vault with {installed_literal}")

        text = crash_log.read_text(encoding="utf-8")
        assert installed_literal not in text
        assert "(details withheld: masking failed)" not in text
        assert "ATEXIT: cannot reach the vault with [REDACTED]" in text

    def test_owner_setting_off_is_followed_as_in_gateway_log(
        self, crash_log, installed_literal, monkeypatch
    ):
        """Redaction off: the shape pass stands down, a literal value is still masked."""
        token = synth(32, seed=16)
        monkeypatch.setattr(redaction_seams, "published_off", lambda: True)

        crash_guard._write_crash(f"ATEXIT: Bearer {token} and {installed_literal}")

        text = crash_log.read_text(encoding="utf-8")
        assert f"ATEXIT: Bearer {token} and [REDACTED]" in text
        assert installed_literal not in text

    @staticmethod
    def _break_the_mask(monkeypatch) -> None:
        def broken(self, text):
            raise RuntimeError("redaction broke")

        monkeypatch.setattr(log_redaction.SecretRedactionFilter, "redact", broken)

    @staticmethod
    def _chained(outer: str, inner: str) -> tuple:
        try:
            try:
                raise ConnectionError(f"upstream said: Bearer {inner}")
            except ConnectionError as cause:
                raise RuntimeError(f"request failed: Bearer {outer}") from cause
        except RuntimeError:
            return sys.exc_info()

    @pytest.mark.parametrize("failure", ["raises", "fails closed"])
    def test_failing_mask_keeps_type_and_frames_and_withholds_the_message(
        self, crash_log, monkeypatch, capsys, failure
    ):
        """A mask that fails still leaves a record, with no text it could not mask.

        It fails by raising, or as the credential pass does when its detectors
        cannot be read: no error, and one tag in place of the whole text.
        """
        outer, inner = synth(32, seed=22), synth(32, seed=23)
        if failure == "raises":
            self._break_the_mask(monkeypatch)
        else:
            monkeypatch.setattr(
                log_redaction, "redact_log_shapes", lambda text: REDACTION_UNAVAILABLE_TAG
            )
        exc_info = self._chained(outer, inner)
        withheld = "(details withheld: masking failed)"
        frame = f'  File "{__file__}", line {exc_info[2].tb_lineno}, in _chained'

        crash_guard._excepthook(*exc_info)
        (task_line,) = crash_guard._task_lines({"future": f"task holding Bearer {outer}"})

        text = crash_log.read_text(encoding="utf-8")
        err = capsys.readouterr().err
        for kept in (text, err, task_line):
            assert outer not in kept
            assert inner not in kept
            assert "request failed" not in kept  # no message
            assert "raise RuntimeError" not in kept  # no source line
            assert REDACTION_UNAVAILABLE_TAG not in kept  # never a tag-only record
        lines = text.splitlines()
        assert lines[2] == f"RuntimeError: {withheld}"
        assert lines[3].startswith("Time: ")
        assert lines[4].startswith("PID:  ")
        assert lines[5].startswith("Version: ")
        assert lines[8:10] == [f"RuntimeError: {withheld}", frame]
        assert f"direct cause: ConnectionError: {withheld}" in lines
        assert text.rstrip().endswith("=" * 72)
        # stderr gets the same reduced text, and nothing from the default hook.
        assert lines[-2:] == ["=" * 72, ""]
        assert err == "\n".join(lines[8:-2]) + "\n"
        assert task_line == f"Task: {withheld}"

    def test_failing_mask_in_the_log_filter_still_leaves_the_asyncio_record(
        self, crash_log, installed_literal, monkeypatch
    ):
        """With the same filter installed for logging, the log call raises: the record is first."""
        token = synth(32, seed=24)
        self._break_the_mask(monkeypatch)
        try:
            raise ConnectionError(f"POST failed: Bearer {token}")
        except ConnectionError as exc:
            context = {"message": f"Task exception was never retrieved: Bearer {token}"}
            context["exception"] = exc

        with contextlib.suppress(RuntimeError):  # the log call, after the record is written
            crash_guard._asyncio_exception_handler(None, context)

        text = crash_log.read_text(encoding="utf-8")
        assert token not in text
        assert "POST failed" not in text
        lines = text.splitlines()
        assert lines[2] == "ConnectionError: (details withheld: masking failed)"
        assert lines[8] == "ConnectionError: (details withheld: masking failed)"
        assert lines[9].startswith(f'  File "{__file__}", line ')
        assert text.rstrip().endswith("=" * 72)

    def test_reduced_record_that_cannot_be_built_is_one_type_line(
        self, crash_log, monkeypatch, capsys
    ):
        """Masking fails and so does the reduced record: the type name, and nothing else."""
        outer, inner = synth(32, seed=25), synth(32, seed=26)
        self._break_the_mask(monkeypatch)

        def broken(*exc_info):
            raise RuntimeError("frames broke")

        monkeypatch.setattr(crash_guard, "_reduced_traceback", broken)

        crash_guard._excepthook(*self._chained(outer, inner))

        lines = crash_log.read_text(encoding="utf-8").splitlines()
        type_line = "RuntimeError: (details withheld: masking failed)"
        assert lines[2] == type_line
        assert lines[7:] == ["-" * 72, type_line, "=" * 72, ""]
        assert capsys.readouterr().err == f"{type_line}\n"

    def test_render_that_fails_prints_type_and_frames_and_never_the_default_hook(
        self, crash_log, monkeypatch, capsys
    ):
        """The traceback cannot be rendered: the reduced text, not the default hook's."""
        token = synth(32, seed=27)
        calls: list[tuple] = []

        def broken(*exc_info):
            raise RuntimeError("render broke")

        monkeypatch.setattr(sys, "__excepthook__", lambda *exc: calls.append(exc))
        monkeypatch.setattr(crash_guard.traceback, "format_exception", broken)
        try:
            raise RuntimeError(f"request failed: Bearer {token}")
        except RuntimeError:
            exc_info = sys.exc_info()
            crash_guard._excepthook(*exc_info)

        assert calls == []
        frame = f'  File "{__file__}", line {exc_info[2].tb_lineno}, in '
        err = capsys.readouterr().err
        assert err.startswith(f"RuntimeError: (details withheld: masking failed)\n{frame}")
        assert token not in err
        assert token not in crash_log.read_text(encoding="utf-8")


class TestThreadExceptionIsMasked:
    """A thread's uncaught exception reaches stderr masked, and is otherwise the default hook's.

    stderr is gateway.log for a detached gateway; ``sys.excepthook`` never runs for a thread.
    """

    @pytest.fixture
    def default_hook(self, monkeypatch):
        """Count the default hook's calls; it still prints."""
        calls: list[object] = []
        real = threading.__excepthook__
        monkeypatch.setattr(
            threading, "__excepthook__", lambda args: (calls.append(args), real(args))
        )
        return calls

    @staticmethod
    def _args(message: str, exc_type: type[BaseException] = RuntimeError, thread=None):
        try:
            raise exc_type(message)
        except exc_type:
            thread = thread or threading.Thread(name="worker-7")
            return threading.ExceptHookArgs((*sys.exc_info(), thread))

    def test_install_masks_what_a_real_thread_raises(self, tmp_path, monkeypatch, capsys):
        """Through ``install()`` and a real thread: the value is not on stderr."""
        token = synth(32, seed=31)
        TestFaulthandlerThreadScope._install(monkeypatch, tmp_path, windows=False)

        def work() -> None:
            raise RuntimeError(f"upstream said: Authorization: Bearer {token}")

        thread = threading.Thread(target=work, name="worker-7")
        thread.start()
        thread.join()

        err = capsys.readouterr().err
        assert token not in err
        assert err.startswith("Exception in thread worker-7:\nTraceback (most recent call last):")
        assert "RuntimeError: upstream said: Authorization: Bearer [REDACTED" in err
        assert not crash_guard._CRASH_LOG.exists()  # a thread's exception writes no record

    def test_masked_record_is_the_default_hooks_text_with_the_value_masked(
        self, default_hook, capsys
    ):
        token = synth(32, seed=32)
        args = self._args(f"request failed: Bearer {token}")
        threading.__excepthook__(args)
        default = capsys.readouterr().err
        default_hook.clear()

        crash_guard._thread_excepthook(args)

        masked = capsys.readouterr().err
        assert default_hook == []  # the default hook would write the value
        assert token in default and token not in masked
        assert re.sub(r"\[REDACTED[^\]]*\]", "<masked>", masked) == default.replace(
            token, "<masked>"
        )

    def test_record_with_nothing_to_mask_is_printed_by_the_default_hook(self, default_hook, capsys):
        args = self._args("the worker lost its queue")
        threading.__excepthook__(args)
        default = capsys.readouterr().err
        default_hook.clear()

        crash_guard._thread_excepthook(args)

        assert default_hook == [args]
        assert capsys.readouterr().err == default
        assert default.endswith("RuntimeError: the worker lost its queue\n")

    def test_system_exit_prints_nothing(self, default_hook, capsys):
        """As the default hook: a thread that exits is not a crash, whatever its message."""
        crash_guard._thread_excepthook(self._args(f"Bearer {synth(32, seed=33)}", SystemExit))

        assert capsys.readouterr().err == ""
        assert default_hook == []

    def test_failing_mask_prints_type_and_frames_and_never_the_default_hook(
        self, default_hook, monkeypatch, capsys
    ):
        TestCrashRecordIsMasked._break_the_mask(monkeypatch)
        args = self._args(f"request failed: Bearer {synth(32, seed=34)}")

        crash_guard._thread_excepthook(args)

        withheld = "(details withheld: masking failed)"
        frame = f'  File "{__file__}", line {args.exc_traceback.tb_lineno}, in _args'
        expected = f"Exception in thread {withheld}:\nRuntimeError: {withheld}\n{frame}\n"
        assert capsys.readouterr().err == expected
        assert default_hook == []

    def test_no_stderr_uses_the_stream_the_thread_was_created_under(
        self, default_hook, monkeypatch
    ):
        """As the default hook with no ``sys.stderr``; a refused write never falls back to it."""
        token = synth(32, seed=36)
        thread = threading.Thread(name="worker-7")
        thread._stderr = created_under = io.StringIO()
        args = self._args(f"request failed: Bearer {token}", thread=thread)
        monkeypatch.setattr(sys, "stderr", None)

        crash_guard._thread_excepthook(args)
        thread._stderr = None
        crash_guard._thread_excepthook(args)

        text = created_under.getvalue()
        assert token not in text
        assert text.count("RuntimeError: request failed: Bearer [REDACTED") == 1
        monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(io.BytesIO(), encoding="ascii"))
        sys.stderr.close()  # every write is refused
        crash_guard._thread_excepthook(args)
        assert default_hook == []
