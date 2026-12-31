"""The Polly ``--text`` value for a Windows ``.cmd`` / ``.bat`` AWS CLI launcher.

``cmd.exe`` re-parses a batch launcher's command line, so for one the SSML goes
in a temp file the CLI loads through ``file://``; on POSIX the text goes in one
too, off the argv. Other Windows launchers keep main's argv. The file is removed on
every exit of ``_synthesize_polly``, and the child env is main's.
"""

from __future__ import annotations

import asyncio
import builtins
import json
import os
import sys
import tempfile
import threading
import types
from concurrent.futures import Future, ThreadPoolExecutor
from unittest.mock import AsyncMock, patch

import pytest
from voice_reply_helpers import _no_argv_prefixers  # noqa: F401
from voice_reply_helpers import _polly_consented_fixture  # noqa: F401
from voice_reply_helpers import _mock_subprocess

from kiro_crew import platform_compat, voice_reply_polly_text
from kiro_crew.platform_compat_runtime import _UTF8_PROCESS_ENV
from kiro_crew.sandbox import scrub_agent_denied_env, without_python_env
from kiro_crew.testing.wait import await_until, default_timeout
from kiro_crew.voice_reply import _synthesize_polly, text_to_ssml
from kiro_crew.voice_reply_polly_text import polly_text_args

_MOD = "kiro_crew.voice_reply_polly_text"
_SSML = '<speak><prosody rate="100%">He said "ready &amp; waiting | 50% ^ up.</prosody></speak>'
# SynthesizeSpeech refuses a request text over 6,000 characters.
_POLLY_MAX_REQUEST_CHARS = 6000


def _read_file_arg(args: list[str]) -> str:
    assert args[0] == "--text" and args[1].startswith("file://")
    with open(args[1][len("file://") :], encoding="utf-8") as f:
        return f.read()


def _unlink(path: str | None) -> None:
    if path:
        os.unlink(path)


def _recording_mkstemp(created: list[str]):
    real_mkstemp = tempfile.mkstemp

    def recording(*a, **k):
        fd, p = real_mkstemp(*a, **k)
        created.append(p)
        return fd, p

    return recording


def _break(m, site: str, fault: type[BaseException]) -> None:
    """Make the text file's ``mkstemp`` or its ``open`` raise ``fault``."""
    real_mkstemp = tempfile.mkstemp

    def refuse(*a, **k):
        if site == "mkstemp" and k.get("suffix") != ".ssml":
            return real_mkstemp(*a, **k)
        raise fault(28, "injected") if fault is OSError else fault.__new__(fault)

    if site == "mkstemp":
        m.setattr(voice_reply_polly_text.tempfile, "mkstemp", refuse)
    else:
        m.setattr(voice_reply_polly_text, "open", refuse, raising=False)


# Every builtin exception class that is not an OSError (groups need members, so not them).
_NOT_OS_ERRORS = sorted(
    (
        c
        for c in vars(builtins).values()
        if isinstance(c, type)
        and issubclass(c, BaseException)
        and not issubclass(c, (OSError, BaseExceptionGroup))
    ),
    key=lambda c: c.__name__,
)
_MARKER = "PRIVATE-REPLY-MARKER"
# (the locale variables the child sees, whether the text goes to the file)
_POSIX_CELLS = [
    ("", True),
    ("LANG=C", True),
    ("LC_ALL=POSIX LANG=en_US.ISO-8859-1", True),
    ("LANG=en_US.UTF-8", True),
    ("LC_CTYPE=UTF-8", True),
    ("LANG=de_DE.utf8@euro", True),
    ("LANG=C.UTF-8 AWS_CLI_FILE_ENCODING=utf8", True),
    ("LANG=en_US.ISO-8859-1", False),
    ("LANG=en_US", False),
    ("LC_ALL=zh_CN.GBK LANG=en_US.UTF-8", False),
    ("LC_CTYPE=ja_JP.eucJP LANG=C", False),
    ("LANG=C.UTF-8 AWS_CLI_FILE_ENCODING=cp1252", False),
    ("LANG=C.UTF-8 AWS_CLI_FILE_ENCODING=no-such-codec", False),
    # Python's codec lookup drops these characters; a child's may not.
    ("LC_ALL=C AWS_CLI_FILE_ENCODING=utf\u00ad8", False),
    ("LANG=C.UTF-8 AWS_CLI_FILE_ENCODING=utf-8\u00a0", False),
    ("LC_ALL=ja_JP.eucJP LC_CTYPE=en_US.UTF-8", False),
    ("LC_ALL=en_US.UTF-8 LC_CTYPE=ja_JP.eucJP", True),
]
_TEXTS = [
    f"<speak>{_MARKER} caf\u00e9 \u4f60\u597d \U0001f600</speak>",
    f"{_MARKER} plain text",
    "file:///etc/hostname",
    "https://example.com/x",
]


def _utf8_fsencode(text: str) -> bytes:
    return text.encode("utf-8", "surrogateescape")


def _temp_dir(m, real, name: str = "/clean") -> None:
    """Make the text file in ``real``; the module reads the temp folder's name as ``name``.

    A ``$`` or ``%`` in that name is the module's cue to keep the argv, and a pytest
    base path may hold either. Only the module's own ``tempfile`` name is replaced.
    """
    real_mkstemp = tempfile.mkstemp
    stand_in = types.SimpleNamespace(
        gettempdir=lambda: name,
        mkstemp=lambda suffix="": real_mkstemp(suffix=suffix, dir=str(real)),
    )
    m.setattr(voice_reply_polly_text, "tempfile", stand_in)


def _posix(monkeypatch, spec: str = "LANG=en_US.UTF-8") -> None:
    """A POSIX host whose child sees exactly ``spec`` of the locale variables.

    Its own filesystem encoding is UTF-8, whatever the pytest worker's is.
    """
    monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", False)
    monkeypatch.setattr(os, "fsencode", _utf8_fsencode)
    for name in ("LC_ALL", "LC_CTYPE", "LANG", "AWS_CLI_FILE_ENCODING"):
        monkeypatch.delenv(name, raising=False)
    for pair in filter(None, spec.split(" ")):
        name, value = pair.split("=")
        # The value's UTF-8 bytes, as this worker's own encoding reads an environment.
        monkeypatch.setenv(name, os.fsdecode(value.encode("utf-8")))


class TestPosixTextArgs:
    @pytest.mark.parametrize("spec,to_file", _POSIX_CELLS)
    @pytest.mark.parametrize("text", _TEXTS)
    def test_the_text_is_in_an_owner_only_file_or_on_main_s_argv(
        self, monkeypatch, tmp_path, spec, to_file, text
    ) -> None:
        _posix(monkeypatch, spec)
        with monkeypatch.context() as m:
            _temp_dir(m, tmp_path)
            args, path = polly_text_args("/usr/bin/aws", text)
        if not to_file:
            assert (args, path) == (["--text", text], None)
            assert list(tmp_path.iterdir()) == []
            return
        assert path is not None and args == ["--text", f"file://{path}"]
        assert os.path.dirname(path) == str(tmp_path)
        assert text not in args[1] and _MARKER not in args[1]
        with open(path, "rb") as f:
            assert f.read() == _utf8_fsencode(text), "the bytes the argv would have carried"
        assert os.name != "posix" or os.stat(path).st_mode & 0o777 == 0o600

    @pytest.mark.parametrize("marker,kept", [("$", True), ("%", False)])
    def test_only_a_dollar_in_the_temp_dir_keeps_the_argv(
        self, monkeypatch, tmp_path, marker, kept
    ) -> None:
        _posix(monkeypatch)
        with monkeypatch.context() as m:
            _temp_dir(m, tmp_path, name=f"/shared/a{marker}b")
            args, path = polly_text_args("/usr/bin/aws", _SSML)
        if kept:
            assert (args, path) == (["--text", _SSML], None)
            assert list(tmp_path.iterdir()) == []
        else:
            assert path is not None and args == ["--text", f"file://{path}"]
            assert [str(p) for p in tmp_path.iterdir()] == [path]

    @pytest.mark.parametrize(
        "text,raised",
        [
            (f"<speak>{_MARKER} plain ascii</speak>", False),
            (f"<speak>{_MARKER} caf\u00e9</speak>", True),
        ],
    )
    def test_a_parent_whose_own_encoding_is_ascii(
        self, monkeypatch, tmp_path, text, raised
    ) -> None:
        """Text the parent cannot encode raises here; main's spawn raises on the same text."""
        _posix(monkeypatch)
        with monkeypatch.context() as m:
            m.setattr(os, "fsencode", lambda value: value.encode("ascii", "surrogateescape"))
            _temp_dir(m, tmp_path)
            if raised:
                with pytest.raises(UnicodeEncodeError):
                    polly_text_args("/usr/bin/aws", text)
                assert list(tmp_path.iterdir()) == []
            else:
                args, path = polly_text_args("/usr/bin/aws", text)
                assert path is not None and args == ["--text", f"file://{path}"]

    @pytest.mark.skipif(sys.platform == "win32", reason="unlinks a file whose descriptor is open")
    def test_the_text_goes_through_the_descriptor_mkstemp_returned(
        self, monkeypatch, tmp_path
    ) -> None:
        """Another account swaps the entry after ``mkstemp``: its file gets no reply text."""
        _posix(monkeypatch)
        real_mkstemp, real_close = tempfile.mkstemp, os.close
        made: list[tuple[int, str]] = []
        closed: list[int] = []

        def swapping(suffix=""):
            fd, path = real_mkstemp(suffix=suffix, dir=str(tmp_path))
            os.unlink(path)
            with open(path, "wb"):
                pass  # the other account's file, under the same name
            os.chmod(path, 0o644)
            made.append((fd, path))
            return fd, path

        def recording(fd):
            closed.append(fd)
            return real_close(fd)

        with monkeypatch.context() as m:
            _temp_dir(m, tmp_path)
            m.setattr(voice_reply_polly_text.tempfile, "mkstemp", swapping)
            m.setattr(os, "close", recording)
            args, path = polly_text_args("/usr/bin/aws", _SSML)
        assert [path] == [entry for _fd, entry in made]
        assert args == ["--text", f"file://{path}"]
        assert closed.count(made[0][0]) == 1, "the descriptor is closed once"
        with open(path, "rb") as f:
            assert f.read() == b"", "the swapped-in file holds no reply text"

    @pytest.mark.parametrize("fault", [OSError, ValueError])
    def test_a_failed_write_closes_the_descriptor_once(self, monkeypatch, tmp_path, fault) -> None:
        _posix(monkeypatch)
        real_mkstemp, real_close = tempfile.mkstemp, os.close
        made: list[int] = []
        closed: list[int] = []

        def noting(suffix=""):
            fd, path = real_mkstemp(suffix=suffix, dir=str(tmp_path))
            made.append(fd)
            return fd, path

        def recording(fd):
            closed.append(fd)
            return real_close(fd)

        with monkeypatch.context() as m:
            _temp_dir(m, tmp_path)
            m.setattr(voice_reply_polly_text.tempfile, "mkstemp", noting)
            _break(m, "open", fault)
            m.setattr(os, "close", recording)
            if fault is OSError:
                assert polly_text_args("/usr/bin/aws", _SSML) == (["--text", _SSML], None)
            else:
                with pytest.raises(fault):
                    polly_text_args("/usr/bin/aws", _SSML)
        assert len(made) == 1 and closed.count(made[0]) == 1
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.skipif(sys.platform == "win32", reason="the POSIX argv encoding")
    def test_a_lone_surrogate_ends_as_it_did_on_the_argv(self, monkeypatch, tmp_path) -> None:
        _posix(monkeypatch)
        escaped = "<speak>\udc80</speak>"  # the argv carries this one as a raw byte
        with monkeypatch.context() as m:
            _temp_dir(m, tmp_path)
            assert polly_text_args("/usr/bin/aws", escaped) == (["--text", escaped], None)
            with pytest.raises(UnicodeEncodeError):
                polly_text_args("/usr/bin/aws", "<speak>lone \ud800 one</speak>")
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("site", ["mkstemp", "open"])
    @pytest.mark.parametrize("fault", [OSError, *_NOT_OS_ERRORS])
    def test_a_fault_making_the_file_keeps_the_argv_or_is_raised_and_leaves_nothing(
        self, monkeypatch, tmp_path, site, fault
    ) -> None:
        # OSError: main's answer. Main makes no file on POSIX and speaks from the argv.
        # Any other Exception (ValueError, MemoryError, ...): NOT main's answer. This is
        # the named row "POSIX, a fault in the text-file step that is not an OSError":
        # main still speaks from the argv, this code raises and the sentence is not
        # spoken. Reached by injection only.
        # KeyboardInterrupt and its kind: an interrupt is raised, never swallowed.
        _posix(monkeypatch)
        with monkeypatch.context() as m:
            _temp_dir(m, tmp_path)
            _break(m, site, fault)
            if fault is OSError:
                assert polly_text_args("/usr/bin/aws", _SSML) == (["--text", _SSML], None)
            else:
                with pytest.raises(fault):
                    polly_text_args("/usr/bin/aws", _SSML)
        assert list(tmp_path.iterdir()) == []


class TestPollyTextArgs:
    @pytest.mark.parametrize("aws_bin", ["C:\\aws\\aws.exe", "C:\\aws\\aws.EXE", "aws"])
    def test_an_exe_keeps_the_argv(self, monkeypatch, aws_bin) -> None:
        monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", True)
        assert polly_text_args(aws_bin, _SSML) == (["--text", _SSML], None)

    def test_plain_text_keeps_the_argv(self, monkeypatch) -> None:
        monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", True)
        assert polly_text_args("C:\\aws\\aws.cmd", "hi") == (["--text", "hi"], None)

    @pytest.mark.parametrize("aws_bin", ["C:\\aws\\aws.cmd", "C:\\aws\\AWS.BAT"])
    def test_a_batch_launcher_reads_the_ssml_from_a_file(self, monkeypatch, aws_bin) -> None:
        monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", True)
        args, path = polly_text_args(aws_bin, _SSML)
        try:
            assert path is not None and args == ["--text", f"file://{path}"]
            assert _read_file_arg(args) == _SSML
        finally:
            _unlink(path)

    def test_non_ascii_is_written_as_utf8(self, monkeypatch) -> None:
        monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", True)
        ssml = "<speak>caf\u00e9 \u4f60\u597d</speak>"
        _args, path = polly_text_args("C:\\aws\\aws.cmd", ssml)
        try:
            with open(path, "rb") as f:
                assert f.read() == ssml.encode("utf-8")
        finally:
            _unlink(path)

    def test_a_long_cjk_reply_stays_within_the_polly_request_limit(self, monkeypatch) -> None:
        monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", True)
        ssml = text_to_ssml("\u4f60" * 2900, engine="generative")
        args, path = polly_text_args("C:\\aws\\aws.cmd", ssml)
        try:
            sent = _read_file_arg(args)
            assert sent == ssml
            assert len(sent) <= _POLLY_MAX_REQUEST_CHARS
        finally:
            _unlink(path)

    @pytest.mark.parametrize("marker", ["$", "%"])
    def test_a_temp_dir_the_cli_would_expand_keeps_the_argv(
        self, monkeypatch, tmp_path, marker
    ) -> None:
        monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", True)
        odd = tmp_path / f"a{marker}b"
        odd.mkdir()
        with monkeypatch.context() as m:
            m.setattr(voice_reply_polly_text.tempfile, "tempdir", str(odd))
            got = polly_text_args("C:\\aws\\aws.cmd", _SSML)
        assert got == (["--text", _SSML], None)
        assert list(odd.iterdir()) == []

    def test_a_failed_write_removes_the_file(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", True)

        def refuse(*_a, **_kw):
            raise OSError("disk full")

        # The module's own ``open`` name only; ``tempfile.tempdir`` is a module
        # global, so it is undone before tmp_path's teardown.
        monkeypatch.setattr(voice_reply_polly_text, "open", refuse, raising=False)
        with monkeypatch.context() as m:
            m.setattr(voice_reply_polly_text.tempfile, "tempdir", str(tmp_path))
            with pytest.raises(OSError):
                polly_text_args("C:\\aws\\aws.cmd", _SSML)
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("site", ["mkstemp", "open"])
    @pytest.mark.parametrize("fault", [OSError, *_NOT_OS_ERRORS])
    def test_any_fault_making_the_file_is_raised_and_leaves_nothing(
        self, monkeypatch, tmp_path, site, fault
    ) -> None:
        # Main's answer for a batch launcher, measured on main for each site and fault.
        monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", True)
        with monkeypatch.context() as m:
            _temp_dir(m, tmp_path)
            _break(m, site, fault)
            with pytest.raises(fault):
                polly_text_args("C:\\aws\\aws.cmd", _SSML)
        assert list(tmp_path.iterdir()) == []

    def test_a_batch_launcher_s_descriptor_is_closed_once(self, monkeypatch, tmp_path) -> None:
        # Main's answer for a batch launcher: the path is written, the descriptor closed.
        monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", True)
        real_mkstemp, real_close = tempfile.mkstemp, os.close
        made: list[int] = []
        closed: list[int] = []

        def noting(suffix=""):
            fd, path = real_mkstemp(suffix=suffix, dir=str(tmp_path))
            made.append(fd)
            return fd, path

        def recording(fd):
            closed.append(fd)
            return real_close(fd)

        with monkeypatch.context() as m:
            _temp_dir(m, tmp_path)
            m.setattr(voice_reply_polly_text.tempfile, "mkstemp", noting)
            m.setattr(os, "close", recording)
            args, _path = polly_text_args("C:\\aws\\aws.cmd", _SSML)
        assert len(made) == 1 and closed.count(made[0]) == 1
        assert _read_file_arg(args) == _SSML

    def test_a_failed_removal_still_raises_the_write_s_error(self, monkeypatch, tmp_path) -> None:
        # Main's answer for a batch launcher, measured on main.
        monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", True)
        real_unlink = os.unlink

        def locked(path, *a, **k):
            if str(path).endswith(".ssml"):
                raise PermissionError(13, "the file is locked")
            return real_unlink(path, *a, **k)

        with monkeypatch.context() as m:
            _temp_dir(m, tmp_path)
            _break(m, "open", OSError)
            m.setattr(voice_reply_polly_text.os, "unlink", locked)
            with pytest.raises(OSError) as raised:
                polly_text_args("C:\\aws\\aws.cmd", _SSML)
        assert raised.value.errno == 28


class TestSynthesizePollyBatchLauncher:
    @pytest.fixture(autouse=True)
    def _batch_launcher(self, _floor_monkeypatch, _polly_consented):
        _floor_monkeypatch.setattr(
            "kiro_crew.voice_reply.wrap_argv", lambda argv, **k: (list(argv), None)
        )
        _floor_monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", True)
        _floor_monkeypatch.setattr(
            "kiro_crew.voice_reply.resolve_polly_cli", lambda: "C:\\aws\\aws.cmd"
        )

    @staticmethod
    def _exec(seen: dict, proc, *, size: int = 200):
        async def fake_exec(*cmd, **kwargs):
            text = cmd[cmd.index("--text") + 1]
            seen["text_arg"] = text
            seen["text_path"] = text[len("file://") :]
            seen["env"] = kwargs.get("env")
            with open(seen["text_path"], encoding="utf-8") as f:
                seen["content"] = f.read()
            with open(cmd[-1], "wb") as f:
                f.write(b"x" * size)
            return proc

        return fake_exec

    @pytest.mark.asyncio
    async def test_success_passes_the_ssml_unchanged_and_removes_the_file(self) -> None:
        ssml = text_to_ssml('He said "ready & waiting | 50% ^ up.', engine="generative")
        seen: dict = {}
        with patch(
            "asyncio.create_subprocess_exec", side_effect=self._exec(seen, _mock_subprocess())
        ):
            result = await _synthesize_polly(ssml)
        assert result is not None
        os.unlink(result)
        assert seen["text_arg"].startswith("file://")
        assert seen["content"] == ssml
        assert "ready &amp; waiting" in seen["content"]
        assert not os.path.exists(seen["text_path"])

    @pytest.mark.asyncio
    async def test_the_child_keeps_the_gateway_s_utf8_mode_and_main_s_env(
        self, monkeypatch
    ) -> None:
        # Set the env the way every entrypoint's ensure_utf8_console does. The
        # CLI decodes the file in UTF-8 only because it inherits PYTHONUTF8=1.
        for name, value in _UTF8_PROCESS_ENV.items():
            monkeypatch.setenv(name, value)
        ssml = text_to_ssml("caf\u00e9 \u4f60\u597d", engine="generative")
        seen: dict = {}
        with patch(
            "asyncio.create_subprocess_exec", side_effect=self._exec(seen, _mock_subprocess())
        ):
            result = await _synthesize_polly(ssml)
        assert result is not None
        os.unlink(result)
        assert seen["content"] == ssml
        assert seen["env"]["PYTHONUTF8"] == "1"
        expected = scrub_agent_denied_env(without_python_env())
        assert seen["env"] == expected, "this change adds or removes no variable"
        assert not os.path.exists(seen["text_path"])

    @pytest.mark.asyncio
    async def test_failure_removes_the_file(self) -> None:
        seen: dict = {}
        proc = _mock_subprocess(returncode=1, stderr=b"denied")
        with patch("asyncio.create_subprocess_exec", side_effect=self._exec(seen, proc)):
            assert await _synthesize_polly(_SSML) is None
        assert seen["content"] == _SSML
        assert not os.path.exists(seen["text_path"])

    @pytest.mark.asyncio
    async def test_too_small_output_removes_the_file(self) -> None:
        seen: dict = {}
        proc = _mock_subprocess()
        with patch("asyncio.create_subprocess_exec", side_effect=self._exec(seen, proc, size=50)):
            assert await _synthesize_polly(_SSML) is None
        assert not os.path.exists(seen["text_path"])

    @pytest.mark.asyncio
    async def test_timeout_removes_the_file(self) -> None:
        seen: dict = {}
        proc = _mock_subprocess()
        # The first communicate is the bounded wait timing out; the second is the reap.
        proc.communicate = AsyncMock(side_effect=[asyncio.TimeoutError, (b"", b"")])
        with patch("asyncio.create_subprocess_exec", side_effect=self._exec(seen, proc)):
            assert await _synthesize_polly(_SSML) is None
        proc.kill.assert_called_once()
        assert not os.path.exists(seen["text_path"])

    @pytest.mark.asyncio
    async def test_cancellation_removes_the_file(self) -> None:
        seen: dict = {}
        proc = _mock_subprocess()
        proc.communicate = AsyncMock(side_effect=asyncio.CancelledError)
        with patch("asyncio.create_subprocess_exec", side_effect=self._exec(seen, proc)):
            with pytest.raises(asyncio.CancelledError):
                await _synthesize_polly(_SSML)
        assert not os.path.exists(seen["text_path"])

    @pytest.mark.asyncio
    async def test_a_sandbox_refusal_removes_the_file(self, monkeypatch) -> None:
        from kiro_crew.sandbox import SandboxUnavailableError

        created: list[str] = []

        def refuse(cmd, mode):
            raise SandboxUnavailableError("no backend", "no_backend", "test")

        monkeypatch.setattr("kiro_crew.voice_reply.wrap_argv", refuse)
        # ``tempfile.mkstemp`` is a module global, so it is undone before teardown.
        with monkeypatch.context() as m:
            m.setattr(voice_reply_polly_text.tempfile, "mkstemp", _recording_mkstemp(created))
            with pytest.raises(SandboxUnavailableError):
                await _synthesize_polly(_SSML)
        ssml_files = [p for p in created if p.endswith(".ssml")]
        assert len(ssml_files) == 1
        assert not os.path.exists(ssml_files[0])

    @pytest.mark.asyncio
    async def test_a_failed_write_runs_no_cli_and_leaves_nothing(self, monkeypatch) -> None:
        created: list[str] = []
        spawned = AsyncMock()

        def refuse(*_a, **_kw):
            raise OSError("disk full")

        monkeypatch.setattr(voice_reply_polly_text, "open", refuse, raising=False)
        # ``tempfile.mkstemp`` is a module global, so it is undone before teardown.
        with monkeypatch.context() as m:
            m.setattr(voice_reply_polly_text.tempfile, "mkstemp", _recording_mkstemp(created))
            with patch("asyncio.create_subprocess_exec", spawned):
                assert await _synthesize_polly(_SSML) is None
        spawned.assert_not_called()
        assert created, "both the mp3 and the ssml file come from mkstemp"
        assert [p for p in created if os.path.exists(p)] == []


class TestSynthesizePollyPosix(TestSynthesizePollyBatchLauncher):
    """Every exit of the batch-launcher class again, on a POSIX host."""

    @pytest.fixture(autouse=True)
    def _posix_host(self, _batch_launcher, _floor_monkeypatch):
        _posix(_floor_monkeypatch)  # the launcher's name plays no part off Windows

    test_a_failed_write_runs_no_cli_and_leaves_nothing = None  # the batch launcher's end

    @pytest.mark.parametrize("broken", ["mkstemp", "open"])
    @pytest.mark.asyncio
    async def test_a_failed_write_speaks_from_main_s_argv_and_leaves_nothing(
        self, monkeypatch, tmp_path, broken
    ) -> None:
        real_mkstemp = tempfile.mkstemp
        seen: dict = {}

        def refuse(*a, **k):
            if broken == "mkstemp" and k.get("suffix") != ".ssml":
                return real_mkstemp(*a, **k)
            raise OSError(28, "No space left on device")

        async def fake_exec(*cmd, **kwargs):
            seen["text"] = cmd[cmd.index("--text") + 1]
            with open(cmd[-1], "wb") as f:
                f.write(b"x" * 200)
            return _mock_subprocess()

        with monkeypatch.context() as m:
            m.setattr(voice_reply_polly_text.tempfile, "tempdir", str(tmp_path))
            _temp_dir(m, tmp_path)
            if broken == "mkstemp":
                m.setattr(voice_reply_polly_text.tempfile, "mkstemp", refuse)
            else:
                m.setattr(voice_reply_polly_text, "open", refuse, raising=False)
            with patch("asyncio.create_subprocess_exec", side_effect=fake_exec):
                _unlink(await _synthesize_polly(_SSML))
        assert seen["text"] == _SSML
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_no_reply_text_is_on_the_argv(self) -> None:
        ssml = text_to_ssml(f"{_MARKER} the diagnosis is in this sentence.", engine="generative")
        seen: dict = {}
        read = self._exec(seen, _mock_subprocess())

        async def recording(*cmd, **kwargs):
            seen["argv"] = cmd
            return await read(*cmd, **kwargs)

        with patch("asyncio.create_subprocess_exec", side_effect=recording):
            _unlink(await _synthesize_polly(ssml))
        assert seen["content"] == ssml and _MARKER in ssml
        assert not [arg for arg in seen["argv"] if _MARKER in arg or "<speak" in arg]
        assert not os.path.exists(seen["text_path"])


def _removal_threads_ended() -> None:
    """A cancelled call does not wait for the thread that removes its file: a test does."""
    for thread in threading.enumerate():
        if thread.name == "polly-text-remove":
            thread.join(default_timeout())


class TestPreparedOffTheLoop:
    @pytest.fixture(autouse=True)
    def _batch_launcher(self, _floor_monkeypatch, _polly_consented):
        _floor_monkeypatch.setattr(
            "kiro_crew.voice_reply.wrap_argv", lambda argv, **k: (list(argv), None)
        )
        _floor_monkeypatch.setattr(f"{_MOD}.IS_WINDOWS", True)
        _floor_monkeypatch.setattr(
            "kiro_crew.voice_reply.resolve_polly_cli", lambda: "C:\\aws\\aws.cmd"
        )

    @pytest.mark.asyncio
    async def test_the_file_is_written_off_the_event_loop(self, monkeypatch) -> None:
        loop_thread = threading.get_ident()
        seen: dict = {}
        real = voice_reply_polly_text.polly_text_args

        def recording(aws_bin, text):
            seen["thread"] = threading.get_ident()
            return real(aws_bin, text)

        monkeypatch.setattr(voice_reply_polly_text, "polly_text_args", recording)
        proc = _mock_subprocess(returncode=1, stderr=b"denied")
        with patch("asyncio.create_subprocess_exec", return_value=proc):
            result = await asyncio.wait_for(_synthesize_polly(_SSML), default_timeout())
        assert result is None
        assert seen["thread"] != loop_thread

    @pytest.mark.asyncio
    async def test_cancel_while_writing_removes_the_file(self, monkeypatch) -> None:
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()
        made: list[str] = []
        real = voice_reply_polly_text.polly_text_args
        spawned = AsyncMock()

        def held(aws_bin, text):
            args, path = real(aws_bin, text)
            made.append(path)
            loop.call_soon_threadsafe(entered.set)
            # Bounded so a broken test cannot strand the worker thread.
            release.wait(default_timeout())
            return args, path

        monkeypatch.setattr(voice_reply_polly_text, "polly_text_args", held)
        with patch("asyncio.create_subprocess_exec", spawned):
            task = asyncio.ensure_future(_synthesize_polly(_SSML))
            await await_until(entered, what="the worker writing the ssml file")
            # cancel() lands on the shielded wait at once, while the worker is held.
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, default_timeout())
        spawned.assert_not_called()
        assert len(made) == 1 and made[0]
        _removal_threads_ended()
        assert not os.path.exists(made[0])

    @staticmethod
    def _gates(monkeypatch, tmp_path, *, hold: str):
        """Hold the worker ``before`` it makes the file or ``after`` it has made it.

        Nothing inside the text-file step is patched. ``returned`` is set once the
        worker's whole ``prepare`` has run, hand-over included.
        """
        loop = asyncio.get_running_loop()
        gates = {
            "entered": asyncio.Event(),
            "release": threading.Event(),
            "returned": threading.Event(),
            "made": [],
            "loop_thread": threading.get_ident(),
            "unlinked_on": [],  # the thread of each unlink of the text file
            "removed": threading.Event(),
        }
        real_args = voice_reply_polly_text.polly_text_args
        real_hop = voice_reply_polly_text.shielded_prepare_off_loop
        real_unlink = os.unlink

        def noting(path, *a, **k):
            if os.fspath(path).endswith(".ssml"):
                gates["unlinked_on"].append(threading.get_ident())
            try:
                return real_unlink(path, *a, **k)
            finally:
                if os.fspath(path).endswith(".ssml"):
                    gates["removed"].set()

        def held(aws_bin, text):
            if hold == "before":
                loop.call_soon_threadsafe(gates["entered"].set)
                # Bounded so a broken test cannot strand the worker thread.
                gates["release"].wait(default_timeout())
            args, path = real_args(aws_bin, text)
            gates["made"].append(path)
            if hold == "after":
                loop.call_soon_threadsafe(gates["entered"].set)
                gates["release"].wait(default_timeout())
            return args, path

        async def hop(prepare, **kwargs):
            def watched():
                try:
                    return prepare()
                finally:
                    gates["returned"].set()

            return await real_hop(watched, **kwargs)

        monkeypatch.setattr(voice_reply_polly_text.tempfile, "tempdir", str(tmp_path))
        _temp_dir(monkeypatch, tmp_path)
        monkeypatch.setattr(os, "unlink", noting)
        monkeypatch.setattr(voice_reply_polly_text, "polly_text_args", held)
        monkeypatch.setattr(voice_reply_polly_text, "shielded_prepare_off_loop", hop)
        return gates

    @staticmethod
    def _one_unlink_off_the_loop(gates) -> None:
        """One owner, one unlink of the text file, and never on the event loop's thread."""
        _removal_threads_ended()
        assert len(gates["unlinked_on"]) == 1
        assert gates["loop_thread"] not in gates["unlinked_on"]

    @staticmethod
    async def _cancel_every_task() -> list:
        """What ``asyncio.run`` does when its loop ends: cancel every task, wait for all."""
        me = asyncio.current_task()
        victims = [t for t in asyncio.all_tasks() if t is not me]
        for victim in victims:
            victim.cancel()
        return await asyncio.wait_for(
            asyncio.gather(*victims, return_exceptions=True), default_timeout()
        )

    @pytest.mark.asyncio
    async def test_every_task_cancelled_while_the_worker_holds_the_file_leaves_nothing(
        self, monkeypatch, tmp_path
    ) -> None:
        gates = self._gates(monkeypatch, tmp_path, hold="after")
        with patch("asyncio.create_subprocess_exec", AsyncMock()) as spawned:
            task = asyncio.ensure_future(_synthesize_polly(_SSML))
            await await_until(gates["entered"], what="the worker having made the ssml file")
            ended = await self._cancel_every_task()
            # The call has ended; the worker returns only now, to nobody.
            gates["release"].set()
            assert gates["returned"].wait(default_timeout())
        assert task.cancelled() and len(ended) >= 2
        spawned.assert_not_called()
        self._one_unlink_off_the_loop(gates)
        assert len(gates["made"]) == 1 and gates["made"][0]
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_every_task_cancelled_once_the_worker_has_returned_leaves_nothing(
        self, monkeypatch, tmp_path
    ) -> None:
        gates = self._gates(monkeypatch, tmp_path, hold="before")
        with patch("asyncio.create_subprocess_exec", AsyncMock()) as spawned:
            task = asyncio.ensure_future(_synthesize_polly(_SSML))
            await await_until(gates["entered"], what="the worker about to make the ssml file")
            gates["release"].set()
            # No await between the worker's return and the cancel: the loop has
            # not handed the result to the call yet.
            assert gates["returned"].wait(default_timeout())
            await self._cancel_every_task()
        assert task.cancelled()
        spawned.assert_not_called()
        self._one_unlink_off_the_loop(gates)
        assert len(gates["made"]) == 1 and gates["made"][0]
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_a_call_closed_while_the_worker_holds_the_file_leaves_nothing(
        self, monkeypatch, tmp_path
    ) -> None:
        gates = self._gates(monkeypatch, tmp_path, hold="after")
        with patch("asyncio.create_subprocess_exec", AsyncMock()) as spawned:
            call = _synthesize_polly(_SSML)
            task = asyncio.ensure_future(call)
            await await_until(gates["entered"], what="the worker having made the ssml file")
            call.close()  # a dropped loop: the call ends on GeneratorExit, not a cancel
            gates["release"].set()
            assert gates["returned"].wait(default_timeout())
            await self._cancel_every_task()
        assert task.done()
        spawned.assert_not_called()
        self._one_unlink_off_the_loop(gates)
        assert len(gates["made"]) == 1 and gates["made"][0]
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_a_call_closed_once_the_worker_has_returned_leaves_nothing(
        self, monkeypatch, tmp_path
    ) -> None:
        gates = self._gates(monkeypatch, tmp_path, hold="before")
        with patch("asyncio.create_subprocess_exec", AsyncMock()) as spawned:
            call = _synthesize_polly(_SSML)
            task = asyncio.ensure_future(call)
            await await_until(gates["entered"], what="the worker about to make the ssml file")
            gates["release"].set()
            # No await between the worker's return and the close: the call holds no path yet.
            assert gates["returned"].wait(default_timeout())
            call.close()  # nothing can be awaited at this end: removed where it stands
            left = list(tmp_path.iterdir())
            await self._cancel_every_task()
        assert left == [], "gone before the close returned"
        assert task.done()
        spawned.assert_not_called()
        # One unlink, on the thread that closed the call: no hand-off at this end.
        assert gates["unlinked_on"] == [gates["loop_thread"]]
        assert len(gates["made"]) == 1 and gates["made"][0]
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_an_end_during_the_hand_over_waits_for_the_worker(
        self, monkeypatch, tmp_path
    ) -> None:
        """The call ends while the worker is handing the file over: the end waits its turn."""
        loop_thread = threading.get_ident()
        in_hand_over = asyncio.Event()
        loop = asyncio.get_running_loop()
        finish = threading.Event()
        end_waited = threading.Event()

        class Gate:
            def __init__(self) -> None:
                self._lock = threading.Lock()

            def __enter__(self) -> None:
                if threading.get_ident() == loop_thread:
                    end_waited.set()
                    self._lock.acquire()
                    return
                self._lock.acquire()
                loop.call_soon_threadsafe(in_hand_over.set)
                finish.wait(default_timeout())

            def __exit__(self, *exc) -> None:
                self._lock.release()

        class Threading:
            Lock = Gate
            Thread = threading.Thread

        def let_the_worker_finish() -> None:
            end_waited.wait(default_timeout())
            finish.set()

        gates = self._gates(monkeypatch, tmp_path, hold="none")
        monkeypatch.setattr(voice_reply_polly_text, "threading", Threading, raising=False)
        releaser = threading.Thread(target=let_the_worker_finish, daemon=True)
        with patch("asyncio.create_subprocess_exec", AsyncMock()) as spawned:
            task = asyncio.ensure_future(_synthesize_polly(_SSML))
            try:
                await await_until(in_hand_over, what="the worker inside the hand-over")
                releaser.start()
                await self._cancel_every_task()
                waited = end_waited.is_set()
            finally:
                end_waited.set()
                finish.set()
            assert gates["returned"].wait(default_timeout())
        assert waited and task.cancelled()
        spawned.assert_not_called()
        self._one_unlink_off_the_loop(gates)
        assert len(gates["made"]) == 1 and gates["made"][0]
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_cancel_while_writing_unlinks_the_file_once(self, monkeypatch, tmp_path) -> None:
        gates = self._gates(monkeypatch, tmp_path, hold="after")
        with patch("asyncio.create_subprocess_exec", AsyncMock()):
            task = asyncio.ensure_future(_synthesize_polly(_SSML))
            await await_until(gates["entered"], what="the worker having made the ssml file")
            task.cancel()
            gates["release"].set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, default_timeout())
        self._one_unlink_off_the_loop(gates)
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("first", ["a cancel", "a deadline"])
    @pytest.mark.asyncio
    async def test_a_cancelled_call_does_not_wait_for_its_removal(
        self, monkeypatch, tmp_path, first
    ) -> None:
        """Nothing is awaited between the claim of the file and the caller's answer.

        So no second event (a cancel after a deadline, a deadline after a cancel)
        can land in between and change that answer.
        """
        gates = self._gates(monkeypatch, tmp_path, hold="after")
        loop = asyncio.get_running_loop()
        finish = threading.Event()
        unlink = os.unlink
        deadline = asyncio.timeout(None)
        daemon: list = []

        def held(path, *a, **k):
            off_loop = threading.get_ident() != gates["loop_thread"]
            if os.fspath(path).endswith(".ssml") and off_loop:
                # Bounded so a broken test cannot strand the removal's thread.
                finish.wait(default_timeout())
            return unlink(path, *a, **k)

        class Noted(threading.Thread):
            def __init__(self, *args, **kwargs) -> None:
                daemon.append(kwargs["daemon"])
                super().__init__(*args, **kwargs)

        class Threading:
            Lock = threading.Lock
            Thread = Noted

        async def call():
            async with deadline:
                return await _synthesize_polly(_SSML)

        monkeypatch.setattr(os, "unlink", held)
        monkeypatch.setattr(voice_reply_polly_text, "threading", Threading, raising=False)
        with patch("asyncio.create_subprocess_exec", AsyncMock()):
            task = asyncio.ensure_future(call())
            await await_until(gates["entered"], what="the worker having made the ssml file")
            if first == "a deadline":
                deadline.reschedule(loop.time())  # due now: it cancels the call next turn
                await asyncio.sleep(0)
                assert deadline.expired()
            else:
                task.cancel()
            gates["release"].set()
            try:
                ended, _pending = await asyncio.wait({task}, timeout=default_timeout())
                there = os.path.exists(gates["made"][0])
                late = task.cancel()  # a second event: the call has ended, it changes nothing
            finally:
                finish.set()
        assert ended, "the call waited for the removal of its file"
        assert there, "the removal was not on a thread of its own"
        assert late is False
        if first == "a deadline":
            assert isinstance(task.exception(), TimeoutError)
        else:
            assert task.cancelled()
        # Not a daemon, whatever thread runs the loop: the interpreter waits for it.
        assert daemon == [False]
        self._one_unlink_off_the_loop(gates)
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_a_cancelled_call_s_removal_does_not_queue_in_a_busy_pool(
        self, monkeypatch, tmp_path
    ) -> None:
        """Once the pool is told it is busy, the cancelled call gives it no job."""
        gates = self._gates(monkeypatch, tmp_path, hold="after")
        loop = asyncio.get_running_loop()

        class BusyOnceTold(ThreadPoolExecutor):
            """With ``busy`` set, ``submit`` counts a job and returns a ``Future`` unrun."""

            busy = False
            queued = 0

            def submit(self, fn, /, *args, **kwargs):
                if self.busy:
                    self.queued += 1
                    return Future()  # counted, not run: no thread is parked for it
                return super().submit(fn, *args, **kwargs)

        pool = BusyOnceTold(max_workers=1)
        loop.set_default_executor(pool)
        try:
            with patch("asyncio.create_subprocess_exec", AsyncMock()):
                task = asyncio.ensure_future(_synthesize_polly(_SSML))
                await await_until(gates["entered"], what="the worker having made the ssml file")
                pool.busy = True
                task.cancel()
                gates["release"].set()
                assert gates["returned"].wait(default_timeout())
                await self._cancel_every_task()
            assert task.cancelled()
            assert pool.queued == 0, "the removal was given to the busy pool"
            self._one_unlink_off_the_loop(gates)
            assert list(tmp_path.iterdir()) == []
        finally:
            pool.shutdown(wait=True)

    @pytest.mark.asyncio
    async def test_a_cancel_while_the_pool_shuts_down_still_raises_the_cancel(
        self, monkeypatch, tmp_path
    ) -> None:
        gates = self._gates(monkeypatch, tmp_path, hold="after")
        loop = asyncio.get_running_loop()
        with patch("asyncio.create_subprocess_exec", AsyncMock()):
            task = asyncio.ensure_future(_synthesize_polly(_SSML))
            await await_until(gates["entered"], what="the worker having made the ssml file")
            closing = asyncio.ensure_future(loop.shutdown_default_executor())
            await asyncio.sleep(0)  # one turn: the shut-down has begun
            with pytest.raises(RuntimeError):
                loop.run_in_executor(None, int)  # the pool takes no new job
            task.cancel()
            gates["release"].set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, default_timeout())
            await asyncio.wait_for(closing, default_timeout())
        assert task.cancelled()
        self._one_unlink_off_the_loop(gates)
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("turns", range(8))
    @pytest.mark.asyncio
    async def test_every_task_cancelled_some_turns_after_a_cancel_leaves_nothing(
        self, monkeypatch, tmp_path, turns
    ) -> None:
        gates = self._gates(monkeypatch, tmp_path, hold="after")
        with patch("asyncio.create_subprocess_exec", AsyncMock()):
            task = asyncio.ensure_future(_synthesize_polly(_SSML))
            await await_until(gates["entered"], what="the worker having made the ssml file")
            task.cancel()
            gates["release"].set()
            assert gates["returned"].wait(default_timeout())
            for _turn in range(turns):  # turns of the loop, not time
                await asyncio.sleep(0)
            await self._cancel_every_task()
        assert task.cancelled()
        self._one_unlink_off_the_loop(gates)
        assert list(tmp_path.iterdir()) == []

    @staticmethod
    def _no_thread_to_be_had(monkeypatch) -> None:
        """Make ``Thread.start`` raise in the module, with the error a thread limit gives."""

        class NoThread:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def start(self) -> None:
                raise RuntimeError("can't start new thread")

        class Threading:
            Lock = threading.Lock
            Thread = NoThread

        monkeypatch.setattr(voice_reply_polly_text, "threading", Threading, raising=False)

    @pytest.mark.asyncio
    async def test_a_cancelled_call_with_no_thread_to_be_had_gives_the_removal_to_the_pool(
        self, monkeypatch, tmp_path
    ) -> None:
        gates = self._gates(monkeypatch, tmp_path, hold="after")
        self._no_thread_to_be_had(monkeypatch)
        with patch("asyncio.create_subprocess_exec", AsyncMock()):
            task = asyncio.ensure_future(_synthesize_polly(_SSML))
            await await_until(gates["entered"], what="the worker having made the ssml file")
            task.cancel()
            gates["release"].set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, default_timeout())
        # The module keeps no future of the pool's job, so the test waits for the unlink.
        assert gates["removed"].wait(default_timeout())
        self._one_unlink_off_the_loop(gates)
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_a_cancelled_call_never_unlinks_on_the_loop_when_the_pool_refuses_too(
        self, monkeypatch, tmp_path
    ) -> None:
        """No thread to be had and the default executor shutting down: no unlink, the file stays."""
        gates = self._gates(monkeypatch, tmp_path, hold="after")
        self._no_thread_to_be_had(monkeypatch)
        loop = asyncio.get_running_loop()
        with patch("asyncio.create_subprocess_exec", AsyncMock()):
            task = asyncio.ensure_future(_synthesize_polly(_SSML))
            await await_until(gates["entered"], what="the worker having made the ssml file")
            closing = asyncio.ensure_future(loop.shutdown_default_executor())
            await asyncio.sleep(0)  # one turn: the shut-down has begun
            with pytest.raises(RuntimeError):
                loop.run_in_executor(None, int)  # the pool takes no new job
            task.cancel()
            gates["release"].set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, default_timeout())
            await asyncio.wait_for(closing, default_timeout())
        assert task.cancelled()
        assert gates["unlinked_on"] == []
        assert [p.name for p in tmp_path.iterdir()] == [os.path.basename(gates["made"][0])]

    @pytest.mark.parametrize("fault", [PermissionError(13, "injected"), ValueError("injected")])
    @pytest.mark.asyncio
    async def test_a_failed_removal_at_a_cancelled_end_still_raises_the_cancel(
        self, monkeypatch, tmp_path, fault
    ) -> None:
        gates = self._gates(monkeypatch, tmp_path, hold="after")
        real_unlink = os.unlink

        def locked(path, *a, **k):
            if os.fspath(path).endswith(".ssml"):
                raise fault
            return real_unlink(path, *a, **k)

        with monkeypatch.context() as m:
            m.setattr(os, "unlink", locked)
            with patch("asyncio.create_subprocess_exec", AsyncMock()):
                task = asyncio.ensure_future(_synthesize_polly(_SSML))
                await await_until(gates["entered"], what="the worker having made the ssml file")
                task.cancel()
                gates["release"].set()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, default_timeout())
            _removal_threads_ended()  # before the fault is taken away again
        assert [p.name for p in tmp_path.iterdir()] == [os.path.basename(gates["made"][0])]


def test_a_removal_swallows_an_error_and_lets_an_interrupt_travel(monkeypatch, tmp_path) -> None:
    """The removal the async wrapper runs when a call ends with no result."""
    target = tmp_path / "reply.ssml"
    seen: list[str] = []

    def refuse(fault):
        def unlink(path, *a, **k):
            seen.append(os.fspath(path))
            raise fault

        return unlink

    voice_reply_polly_text._remove(None)
    for fault in (PermissionError(13, "injected"), ValueError("injected")):
        with monkeypatch.context() as m:
            m.setattr(os, "unlink", refuse(fault))
            voice_reply_polly_text._remove(str(target))
    with monkeypatch.context() as m:
        m.setattr(os, "unlink", refuse(KeyboardInterrupt()))
        with pytest.raises(KeyboardInterrupt):
            voice_reply_polly_text._remove(str(target))
    assert seen == [str(target)] * 3


class TestPreparedOffTheLoopPosix(TestPreparedOffTheLoop):
    """Every end of the off-loop hop again, on a POSIX host."""

    @pytest.fixture(autouse=True)
    def _posix_host(self, _batch_launcher, _floor_monkeypatch):
        _posix(_floor_monkeypatch)  # the launcher's name plays no part off Windows


_DUMPER = """import json, locale, os, sys
argv = sys.argv[2:]
text = argv[argv.index("--text") + 1]
body = None
if text.startswith("file://"):
    # The decoding AWS CLI v1's compat_open uses for a file:// parameter.
    with open(text[len("file://"):], encoding=locale.getpreferredencoding()) as f:
        body = f.read()
with open(sys.argv[1], "w", encoding="utf-8") as f:
    json.dump({"text": text, "body": body}, f)
with open(argv[-1], "wb") as f:
    f.write(b"x" * 200)
"""

# Lost-run ceiling for the whole loop below (three real aws.cmd -> python round
# trips), capped at default_timeout(), half the test's --timeout, so a stall fails
# at this test's own line rather than at the runner's kill, which on Windows takes
# the xdist worker down (Class 6).
# shortcut: not yet measured on a Windows shard. A healthy round trip is one
# cmd.exe plus one interpreter start; once a shard --durations figure exists,
# set this to 10x it and cite the figure here.
_REAL_LAUNCHER_LOST_RUN_SECS = 45.0
# Bound on the reap after a kill: the python child of ``cmd.exe`` holds the pipes.
_REAP_SECS = 10.0


class _TreeKilledProc:
    """A real child whose kill takes its whole tree and whose reap is bounded."""

    def __init__(self, proc) -> None:
        self._proc = proc
        self._killed = False

    def __getattr__(self, name):
        return getattr(self._proc, name)

    async def communicate(self, *a, **k):
        if not self._killed:
            return await self._proc.communicate(*a, **k)
        return await asyncio.wait_for(
            self._proc.communicate(*a, **k),
            _REAP_SECS,  # flake-ok: bounded reap after a tree kill, reached only on a broken run
        )

    def kill(self) -> None:
        self._killed = True
        try:
            platform_compat.kill_process_tree(self._proc.pid)
        except OSError:
            self._proc.kill()


@pytest.fixture(scope="module")
def _scratch_launcher(tmp_path_factory):
    """One scratch ``aws.cmd`` and dumper for the module, like the v1 launcher."""
    root = tmp_path_factory.mktemp("aws-cmd")
    dumper = root / "dumper.py"
    dumper.write_text(_DUMPER, encoding="utf-8")
    log = root / "seen.json"
    launcher = root / "aws.cmd"
    lines = f'@echo off\r\n"{sys.executable}" "{dumper}" "{log}" %*\r\n'
    if not lines.isascii():
        # cmd.exe reads a batch file in the console code page, not UTF-8.
        pytest.skip("a non-ASCII temp or interpreter path")
    launcher.write_text(lines, encoding="ascii")
    return launcher, log


@pytest.mark.xdist_group(name="voice_reply_polly_real_cmd")
@pytest.mark.skipif(sys.platform != "win32", reason="needs a Windows command processor")
class TestRealBatchLauncher:
    @pytest.mark.asyncio
    async def test_the_launcher_receives_the_ssml_unchanged(
        self, _floor_monkeypatch, _polly_consented, _scratch_launcher, monkeypatch
    ) -> None:
        launcher, log = _scratch_launcher
        # The env every entrypoint publishes (ensure_utf8_console).
        for name, value in _UTF8_PROCESS_ENV.items():
            monkeypatch.setenv(name, value)
        _floor_monkeypatch.setattr(
            "kiro_crew.voice_reply.wrap_argv", lambda argv, **k: (list(argv), None)
        )
        _floor_monkeypatch.setattr("kiro_crew.voice_reply.resolve_polly_cli", lambda: str(launcher))

        async def spawn(*argv, **kw):
            return _TreeKilledProc(await asyncio.create_subprocess_exec(*argv, **kw))

        _floor_monkeypatch.setattr("kiro_crew.voice_reply.create_subprocess_limited", spawn)
        replies = [
            'He said "ready & waiting.',
            "pipe | caret ^ percent 50%PATH%",
            "caf\u00e9 \u4f60\u597d",
        ]
        loop = asyncio.get_running_loop()
        start = loop.time()
        deadline = start + min(_REAL_LAUNCHER_LOST_RUN_SECS, default_timeout())
        for reply in replies:
            ssml = text_to_ssml(reply, engine="generative")
            if log.exists():
                log.unlink()
            try:
                result = await asyncio.wait_for(
                    _synthesize_polly(ssml), max(deadline - loop.time(), 0.0)
                )
            except asyncio.TimeoutError:
                pytest.fail(
                    f"aws.cmd round trip lost after {loop.time() - start:.1f}s on {reply!r}; "
                    f"stub log written: {log.exists()}"
                )
            assert result is not None, (
                f"no audio for {reply!r} after {loop.time() - start:.1f}s; "
                f"stub log written: {log.exists()}"
            )
            os.unlink(result)
            seen = json.loads(log.read_text(encoding="utf-8"))
            assert seen["body"] == ssml, reply
            assert not os.path.exists(seen["text"][len("file://") :]), reply
