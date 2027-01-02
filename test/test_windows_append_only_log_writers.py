"""On Windows, the logs several processes append to at once open with append-only access.

The Windows C runtime emulates ``O_APPEND`` and ``open(path, "a")`` with a seek
then a write, so two writers that reach the end of a file together write over
each other and a line is lost. Each writer here opens its file through
``owner_only_files.open_append_only_fd`` there first, which is
``platform_compat.win_open_no_reparse(..., append=True)``: its append-only
handle has the filesystem place every write at end-of-file. A failed
append-only open falls back to the writer's own open, and macOS and Linux never
call it.

Only ``owner_only_files`` is shown the Windows branch, through a stand-in for
its ``platform_compat``; the rest of each writer runs on this host as it is.
Off Windows the append-only open is stood in for by a POSIX ``O_APPEND`` open.
The tests marked ``windows_only`` run the real opens and prove them append-only.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import subprocess
import sys
import threading
import types
from collections.abc import Callable
from pathlib import Path

import pytest
from tmpdir_helpers import SHORT_TMP_PREFIX, short_tmp_base

from kiro_crew import (
    cli_log_files,
    cli_logging,
    cli_server,
    cli_server_restart,
    desktop_stdio,
    owner_only_files,
    platform_compat,
    shell_audit_log,
    shell_audit_record,
)
from kiro_crew.mcp_gateway import backend_routing, stub_fallback
from kiro_crew.mcp_gateway.manager import GatewayManager, GatewaySpec
from kiro_crew.service import gateway_backends
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import default_timeout

_APPEND_KWARGS = {"directory": False, "links_only": True, "append": True, "share_delete": False}
#: ``gateway.log`` is rotated by rename, so each handle on it also shares delete.
_SHARE_DELETE_KWARGS = {**_APPEND_KWARGS, "share_delete": True}

windows_only = pytest.mark.skipif(
    not platform_compat.IS_WINDOWS, reason="the real append-only open is Windows only"
)


def _lf(data: bytes) -> bytes:
    """*data* with CRLF read as LF.

    Some of these writers open a text-mode C runtime descriptor, as on main, and
    on Windows that writes ``\\r\\n``; these tests pin where a record lands.
    """
    return data.replace(b"\r\n", b"\n")


class _PlatformStandIn:
    """``platform_compat`` as ``owner_only_files`` sees it, with the Windows test overridden."""

    def __init__(self, *, windows: bool, fail: bool = False) -> None:
        self.IS_WINDOWS = windows
        self.fail = fail
        self.opened: list[tuple[Path, dict]] = []

    def win_open_no_reparse(self, path, **kwargs) -> int:
        self.opened.append((Path(path), kwargs))
        if self.fail:
            raise OSError(5, "access denied")
        if platform_compat.IS_WINDOWS:
            return platform_compat.win_open_no_reparse(path, **kwargs)
        # Stand in for the Windows open with the kernel append it gives.
        return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)

    def __getattr__(self, name: str):
        return getattr(platform_compat, name)


def _platform(monkeypatch: pytest.MonkeyPatch, **kwargs) -> _PlatformStandIn:
    stand_in = _PlatformStandIn(**kwargs)
    monkeypatch.setattr(owner_only_files, "platform_compat", stand_in)
    return stand_in


def test_off_windows_the_helper_opens_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    stand_in = _platform(monkeypatch, windows=False)
    assert owner_only_files.open_append_only_fd(tmp_path / "log") is None
    assert stand_in.opened == []
    assert not (tmp_path / "log").exists()


def test_a_refused_append_only_open_answers_none(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    stand_in = _platform(monkeypatch, windows=True, fail=True)
    assert owner_only_files.open_append_only_fd(tmp_path / "log") is None
    assert stand_in.opened == [(tmp_path / "log", _APPEND_KWARGS)]


def test_a_directory_at_the_name_answers_none_and_is_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    stand_in = _platform(monkeypatch, windows=True)
    real_open = stand_in.win_open_no_reparse
    opened: list[int] = []

    def open_directory(path, **kwargs) -> int:
        # The Windows open takes a directory; os.open takes one read-only.
        fd = real_open(path, **kwargs) if platform_compat.IS_WINDOWS else os.open(path, os.O_RDONLY)
        opened.append(fd)
        return fd

    monkeypatch.setattr(stand_in, "win_open_no_reparse", open_directory)
    assert owner_only_files.open_append_only_fd(tmp_path) is None
    for fd in opened:
        with pytest.raises(OSError):
            os.fstat(fd)


def test_a_failed_wrap_closes_the_descriptor_and_answers_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _platform(monkeypatch, windows=True)
    opened: list[int] = []
    real_open_fd = owner_only_files.open_append_only_fd

    def open_fd(path, **kwargs) -> int | None:
        fd = real_open_fd(path, **kwargs)
        assert fd is not None
        opened.append(fd)
        return fd

    monkeypatch.setattr(owner_only_files, "open_append_only_fd", open_fd)

    def refuse(path, mode: str, **kwargs) -> None:
        raise ValueError("refused")

    assert owner_only_files.open_append_only(tmp_path / "log", "a", open_func=refuse) is None
    (fd,) = opened
    with pytest.raises(OSError):
        os.fstat(fd)


def test_a_wrap_that_fails_after_taking_the_descriptor_closes_it_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _platform(monkeypatch, windows=True)
    closed: list[int] = []
    opened: list[int] = []
    real_close = os.close
    real_open_fd = owner_only_files.open_append_only_fd
    me = threading.get_ident()

    def open_fd(path, **kwargs) -> int | None:
        fd = real_open_fd(path, **kwargs)
        assert fd is not None
        opened.append(fd)
        return fd

    def record_close(fd: int) -> None:
        # ``os`` is shared: count only this thread's close of the descriptor it opened.
        if threading.get_ident() == me and fd in opened:
            closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(owner_only_files, "open_append_only_fd", open_fd)
    monkeypatch.setattr(owner_only_files.os, "close", record_close)
    # io.open takes the descriptor from the opener, then refuses the encoding and
    # closes it itself; the helper must not close that number a second time.
    assert (
        owner_only_files.open_append_only(tmp_path / "log", "a", encoding="no-such-codec") is None
    )
    assert len(opened) == 1
    assert closed == []


def test_a_debug_logger_on_a_failing_append_only_open_writes_one_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    # The helper runs inside gateway.log's own handler, so a record it logged would
    # reach that handler again, fail the same open, and log again without end.
    _platform(monkeypatch, windows=True, fail=True)
    path = tmp_path / "gateway.log"
    handler = cli_log_files._AppendOnlyLogFileHandler(path)
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler.setLevel(logging.DEBUG)
    root = logging.getLogger("kiro_crew")
    level = root.level
    root.setLevel(logging.DEBUG)
    root.addHandler(handler)
    try:
        logging.getLogger("kiro_crew.test_append_only").warning("hello")
    finally:
        root.removeHandler(handler)
        root.setLevel(level)
        handler.close()
    assert _lf(path.read_bytes()) == b"hello\n"


# Each writer: run it once against tmp_path, return the file it appended to and the
# bytes it is expected to have appended there.
_Writer = Callable[[Path, pytest.MonkeyPatch], tuple[Path, bytes]]


def _append_only_handler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, bytes]:
    path = tmp_path / "gateway.log"
    handler = cli_log_files._AppendOnlyLogFileHandler(path)
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler.emit(logging.makeLogRecord({"msg": "child record"}))
    handler.close()
    return path, b"child record" + os.linesep.encode()


def _rotating_handler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, bytes]:
    path = tmp_path / "gateway.log"
    handler = cli_log_files._OwnerOnlyRotatingFileHandler(
        path, maxBytes=0, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler.emit(logging.makeLogRecord({"msg": "gateway record"}))
    handler.close()
    return path, b"gateway record" + os.linesep.encode()


def _redirected_fds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, bytes]:
    path = tmp_path / "gateway.log"
    fd = os.open(os.devnull, os.O_WRONLY)
    try:
        cli_logging._redirect_fds_to(path, fds=(fd,))
        os.write(fd, b"raw stderr\n")
    finally:
        os.close(fd)
    return path, b"raw stderr\n"


def _respawned_gateway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, bytes]:
    def fake_popen(argv, *, stdout, **_kwargs):
        stdout.write("respawned gateway\n")
        stdout.close()
        return types.SimpleNamespace(pid=UNALLOCATABLE_PID)

    monkeypatch.setattr(cli_server, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(cli_server_restart, "_own_console_script", lambda: "kirocrew")
    monkeypatch.setattr(cli_server_restart, "_launcher_in_current_tree", lambda path: path)
    monkeypatch.setattr(cli_server_restart.subprocess, "Popen", fake_popen)
    cli_server_restart._spawn_detached_gateway()
    return tmp_path / "gateway.log", b"respawned gateway" + os.linesep.encode()


def _detached_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, bytes]:
    def fake_popen(argv, *, stdout, **_kwargs):
        stdout.write("detached restart\n")
        stdout.flush()
        return types.SimpleNamespace(pid=UNALLOCATABLE_PID)

    monkeypatch.setattr(gateway_backends, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(gateway_backends.subprocess, "Popen", fake_popen)
    gateway_backends.default_detached_spawn(["kirocrew", "restart"])
    return tmp_path / "gateway.log", b"detached restart" + os.linesep.encode()


class _SpawnCaptured(RuntimeError):
    """Raised from the fake daemon spawn once it has written to its stdout."""


def _gatewayd_spawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, bytes]:
    log_path = tmp_path / "logs" / "mcp-gatewayd.stdout"

    async def fake_spawn(*_argv, stdout=None, **_kwargs):
        stdout.write(b"gatewayd line\n")
        raise _SpawnCaptured

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    monkeypatch.setattr(platform_compat, "restrict_to_owner", lambda path: None)
    # Under the short root, so the path fits sun_path however long tmp_path is. Never
    # created: the fake spawn raises before anything would bind it.
    socket_path = Path(short_tmp_base() or tmp_path) / f"{SHORT_TMP_PREFIX}unbound.sock"
    manager = GatewayManager(GatewaySpec(socket_path=socket_path))
    monkeypatch.setattr(manager, "_gatewayd_log_path", lambda: log_path)
    monkeypatch.setattr(manager, "_credential_watch_paths", lambda: [])
    with pytest.raises(_SpawnCaptured):
        asyncio.run(manager._spawn_once())
    return log_path, b"gatewayd line\n"


def _stub_fallback_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, bytes]:
    import argparse

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    args = argparse.Namespace(
        server="srv-a", agent="agent-a", channel_id="", target_command="/usr/bin/srv-a"
    )
    stub_fallback.log_fallback("reason-x", "uuid-1", "agent-a:srv-a", args)
    path = stub_fallback._fallback_log_path()
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["reason"] == "reason-x"
    return path, path.read_bytes()


def _gateway_audit_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, bytes]:
    shell_audit_record.append_shell_audit_record({"KIROCREW_HOME": str(tmp_path)}, b'{"a":1}')
    path = Path(shell_audit_record.shell_audit_record_path({"KIROCREW_HOME": str(tmp_path)}))
    assert path.read_bytes().endswith(b' BASH: {"a":1}\n')
    return path, path.read_bytes()


def _call_metric(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, bytes]:
    path = tmp_path / "call-metrics.jsonl"
    monkeypatch.setattr(backend_routing, "_METRICS_PATH", str(path))
    backend_routing._write_metric_line({"method": "tools/call", "ok": True})
    return path, b'{"method":"tools/call","ok":true}' + os.linesep.encode()


_WRITERS: dict[str, _Writer] = {
    "gateway-log-append-handler": _append_only_handler,
    "gateway-log-rotating-handler": _rotating_handler,
    "gateway-log-fd-redirect": _redirected_fds,
    "gateway-log-respawn-stdout": _respawned_gateway,
    "gateway-log-restart-stdout": _detached_restart,
    "gatewayd-stdout": _gatewayd_spawn,
    "stub-fallback-log": _stub_fallback_record,
    "audit-log-gateway-append": _gateway_audit_record,
    "call-metrics": _call_metric,
}

#: The open each writer asks for: every handle on ``gateway.log`` shares delete.
_KWARGS: dict[_Writer, dict] = {
    write: _SHARE_DELETE_KWARGS if name.startswith("gateway-log-") else _APPEND_KWARGS
    for name, write in _WRITERS.items()
}


@pytest.mark.parametrize("write", list(_WRITERS.values()), ids=list(_WRITERS))
def test_on_windows_each_writer_appends_through_an_append_only_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write: _Writer
) -> None:
    stand_in = _platform(monkeypatch, windows=True)

    path, expected = write(tmp_path, monkeypatch)

    # The append-only handler opens once at setup and again for each record.
    assert stand_in.opened
    assert all(opened == (path, _KWARGS[write]) for opened in stand_in.opened)
    assert _lf(path.read_bytes()) == _lf(expected)


@pytest.mark.parametrize("write", list(_WRITERS.values()), ids=list(_WRITERS))
def test_a_refused_append_only_open_falls_back_to_the_writers_own_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write: _Writer
) -> None:
    stand_in = _platform(monkeypatch, windows=True, fail=True)

    path, expected = write(tmp_path, monkeypatch)

    assert (path, _KWARGS[write]) in stand_in.opened
    assert _lf(path.read_bytes()) == _lf(expected)


@pytest.mark.parametrize("write", list(_WRITERS.values()), ids=list(_WRITERS))
def test_off_windows_each_writer_keeps_its_own_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write: _Writer
) -> None:
    stand_in = _platform(monkeypatch, windows=False)

    path, expected = write(tmp_path, monkeypatch)

    assert stand_in.opened == []
    assert _lf(path.read_bytes()) == _lf(expected)


# ``desktop_stdio`` imports the standard library only, so it carries its own
# append-only open and its own Windows test.


def _desktop_redirect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, windows: bool, append_only: bool
) -> list[str]:
    log = tmp_path / "gateway-launch.log"
    log.write_bytes(b"shell line\n")
    opened: list[str] = []

    def fake_append_only_fd(path: str) -> int | None:
        opened.append(path)
        if not append_only:
            return None
        # Binary, as the real open and the os.open after it are.
        return os.open(path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_BINARY", 0))

    monkeypatch.setattr(desktop_stdio, "_IS_WINDOWS", windows)
    monkeypatch.setattr(desktop_stdio, "_win_append_only_fd", fake_append_only_fd)
    monkeypatch.setenv(desktop_stdio.DESKTOP_STDIO_LOG_ENV, str(log))
    fd = os.open(os.devnull, os.O_WRONLY)
    try:
        desktop_stdio.redirect_desktop_stdio((fd,))
        os.write(fd, b"gateway line\n")
    finally:
        os.close(fd)
    assert log.read_bytes() == b"shell line\ngateway line\n"
    return opened


@pytest.mark.parametrize("append_only", [True, False], ids=["append-only", "fallback"])
def test_on_windows_the_desktop_log_opens_append_only_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, append_only: bool
) -> None:
    opened = _desktop_redirect(tmp_path, monkeypatch, windows=True, append_only=append_only)
    assert opened == [str(tmp_path / "gateway-launch.log")]


def test_off_windows_the_desktop_log_keeps_its_own_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _desktop_redirect(tmp_path, monkeypatch, windows=False, append_only=True) == []


# The bundled Windows shell hook runs as ``python -I -S -c <source>`` and cannot
# import the package, so its source spells out the append-only open. Run that
# source here with stand-ins for ``ctypes`` and ``msvcrt`` and its Windows test
# forced on.


class _FakeCreateFileW:
    def __init__(self, result) -> None:
        self.result = result
        self.calls: list[tuple] = []

    def __call__(self, *args):
        self.calls.append(args)
        return self.result


class _FakeVoidP:
    def __init__(self, value: int) -> None:
        self.value = "INVALID_HANDLE_VALUE" if value == -1 else value


def _run_windows_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, handle
) -> tuple[_FakeCreateFileW, list[int]]:
    create = _FakeCreateFileW(handle)
    handle_flags: list[int] = []
    log = str(tmp_path / "audit.log")

    def open_osfhandle(native, flags):
        handle_flags.append(flags)
        return os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)

    fake_ctypes = types.SimpleNamespace(
        c_uint32="u32",
        c_void_p=_FakeVoidP,
        c_wchar_p="wstr",
        windll=types.SimpleNamespace(kernel32=types.SimpleNamespace(CreateFileW=create)),
    )
    source = shell_audit_log._WINDOWS_AUDIT_HOOK_SOURCE
    assert source.count("os.name=='nt'") == 1
    with monkeypatch.context() as patched:
        patched.setitem(sys.modules, "ctypes", fake_ctypes)
        patched.setitem(sys.modules, "msvcrt", types.SimpleNamespace(open_osfhandle=open_osfhandle))
        patched.setattr(os, "O_BINARY", 0, raising=False)
        patched.setattr(sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(b'{"a":\n1}')))
        patched.setenv("KIROCREW_HOME", str(tmp_path))
        # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
        exec(source.replace("os.name=='nt'", "True"), {"__name__": "__main__"})  # noqa: S102
    assert _lf((tmp_path / "audit.log").read_bytes()).endswith(b' BASH: {"a":1}\n')
    return create, handle_flags


def test_the_windows_hook_appends_through_an_append_only_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create, handle_flags = _run_windows_hook(tmp_path, monkeypatch, handle=7)

    # FILE_APPEND_DATA | FILE_READ_ATTRIBUTES | SYNCHRONIZE, share read/write,
    # OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL.
    assert create.calls == [(str(tmp_path / "audit.log"), 0x100084, 3, None, 4, 0x80, None)]
    assert handle_flags == [os.O_WRONLY | os.O_APPEND]


def test_the_windows_hook_falls_back_when_the_append_only_open_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create, handle_flags = _run_windows_hook(tmp_path, monkeypatch, handle="INVALID_HANDLE_VALUE")

    assert len(create.calls) == 1
    assert handle_flags == []


def _write_at_offset_zero(fd: int, data: bytes) -> None:
    """``WriteFile`` on *fd*'s handle at an explicit offset 0.

    A handle with write-data access writes over the start of the file there; an
    append-only one still writes at end-of-file.
    """
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class _Overlapped(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    kernel.WriteFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_char_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(_Overlapped),
    ]
    kernel.WriteFile.restype = wintypes.BOOL
    handle = msvcrt.get_osfhandle(fd)  # type: ignore[attr-defined,unused-ignore]
    written = wintypes.DWORD()
    if not kernel.WriteFile(
        handle, data, len(data), ctypes.byref(written), ctypes.byref(_Overlapped())
    ):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined,unused-ignore]


def _desktop_append_only_fd(path: Path) -> int | None:
    return desktop_stdio._win_append_only_fd(str(path))


@windows_only
@pytest.mark.parametrize(
    "open_append_only_fd",
    [owner_only_files.open_append_only_fd, _desktop_append_only_fd],
    ids=["package-helper", "desktop-stdio"],
)
def test_on_windows_the_real_open_writes_at_end_of_file_whatever_the_offset(
    tmp_path: Path, open_append_only_fd: Callable[[Path], int | None]
) -> None:
    path = tmp_path / "gateway.log"
    path.write_bytes(b"existing line\n")
    fd = open_append_only_fd(path)
    assert isinstance(fd, int)
    try:
        _write_at_offset_zero(fd, b"new\n")
    finally:
        os.close(fd)
    assert path.read_bytes() == b"existing line\nnew\n"


@windows_only
@pytest.mark.parametrize("text, written", [(False, b"line\n"), (True, b"line\r\n")])
def test_on_windows_text_gives_the_c_runtimes_text_mode(
    tmp_path: Path, text: bool, written: bytes
) -> None:
    path = tmp_path / "gateway.log"
    fd = owner_only_files.open_append_only_fd(path, text=text)
    assert isinstance(fd, int)
    try:
        os.write(fd, b"line\n")
    finally:
        os.close(fd)
    assert path.read_bytes() == written


def test_share_delete_is_refused_for_a_directory(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="share_delete"):
        platform_compat.win_open_no_reparse(tmp_path, directory=True, share_delete=True)


@windows_only
@pytest.mark.parametrize("share_delete", [True, False], ids=["share-delete", "pinned"])
def test_on_windows_a_held_handle_blocks_a_rename_only_without_share_delete(
    tmp_path: Path, share_delete: bool
) -> None:
    path = tmp_path / "gateway.log"
    rotated = tmp_path / "gateway.log.1"
    fd = owner_only_files.open_append_only_fd(path, share_delete=share_delete)
    assert isinstance(fd, int)
    try:
        os.write(fd, b"before\n")
        if share_delete:
            os.rename(path, rotated)  # rename-ok: the stdlib rollover's one bare rename
            os.write(fd, b"after\n")
        else:
            with pytest.raises(PermissionError):
                os.rename(path, rotated)  # rename-ok: the stdlib rollover's one bare rename
    finally:
        os.close(fd)
    if share_delete:
        assert rotated.read_bytes() == b"before\nafter\n"
        assert not path.exists()
    else:
        assert path.read_bytes() == b"before\n"


@windows_only
def test_on_windows_a_detached_gateway_rotates_its_log_past_its_own_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "gateway.log"
    # The detached spawn's handle: the child holds a duplicate of it as its stdout
    # and stderr, and the spawning CLI closes its own copy when it exits.
    spawn_handle = owner_only_files.open_append_only(path, "a", encoding="utf-8", share_delete=True)
    assert spawn_handle is not None
    stdout_fd = os.dup(spawn_handle.fileno())
    spawn_handle.close()
    real_redirect = cli_logging._redirect_fds_to
    # Each rollover re-points fds 1 and 2 at the new file: here the stand-in fd only.
    monkeypatch.setattr(
        cli_logging,
        "_redirect_fds_to",
        lambda target, fds=(1, 2): real_redirect(target, fds=(stdout_fd,)),
    )
    handler = cli_logging._FdTrackingRotatingFileHandler(
        path, maxBytes=512, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    log = logging.getLogger("test.windows.detached_rotation")
    log.propagate = False
    log.handlers = [handler]
    log.setLevel(logging.INFO)
    try:
        for i in range(30):
            log.warning("record %03d %s", i, "x" * 40)
            os.write(stdout_fd, b"raw line\n")
    finally:
        log.handlers = []
        handler.close()
        os.close(stdout_fd)

    # Every rename works while the stand-in fd holds the file: the first one and each later one.
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "gateway.log",
        "gateway.log.1",
        "gateway.log.2",
    ]
    assert not any("log rollover of" in p.read_text(encoding="utf-8") for p in tmp_path.iterdir())
    assert path.stat().st_size < 2 * 512


def _volume_keeps_acls(path: Path) -> bool:
    """Whether the volume holding *path* stores access lists (``FILE_PERSISTENT_ACLS``)."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    root = ctypes.create_unicode_buffer(261)
    if not kernel32.GetVolumePathNameW(str(path), root, len(root)):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined,unused-ignore]
    flags = wintypes.DWORD(0)
    if not kernel32.GetVolumeInformationW(
        root.value, None, 0, None, None, ctypes.byref(flags), None, 0
    ):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined,unused-ignore]
    return bool(flags.value & 0x00000008)


@windows_only
def test_on_windows_the_hook_command_appends_where_a_plain_open_is_refused(
    tmp_path: Path,
) -> None:
    if not _volume_keeps_acls(tmp_path):
        pytest.skip("the temp volume keeps no access lists, so icacls cannot deny one")
    log = tmp_path / "audit.log"
    log.write_bytes(b"")
    # Deny write-data, not append-data, to everyone: the C runtime's own open asks
    # for both and is refused; the hook's append-only open asks for append only.
    subprocess.run(
        ["icacls", str(log), "/deny", "*S-1-1-0:(WD)"],
        check=True,
        capture_output=True,
        timeout=default_timeout(),
    )
    with pytest.raises(PermissionError):
        os.close(os.open(log, os.O_WRONLY | os.O_APPEND))
    # A string reaches CreateProcess verbatim: the ``cmd.exe /c "<command>"`` line
    # the hook runner's ``create_subprocess_shell`` spawns.
    subprocess.run(
        f'cmd.exe /c "{shell_audit_log.windows_audit_hook_command(sys.executable)}"',
        input=b'{"a":1}',
        env={**os.environ, "KIROCREW_HOME": str(tmp_path)},
        cwd=tmp_path,
        check=True,
        timeout=default_timeout(),
    )
    assert log.read_bytes().endswith(b' BASH: {"a":1}\n')
