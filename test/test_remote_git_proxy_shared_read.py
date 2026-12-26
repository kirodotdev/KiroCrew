from __future__ import annotations

import builtins
import ctypes
import os
import socket
import sys
import time
import types
from pathlib import Path
from typing import Any, Iterator

import pytest

from kiro_crew.remote_session import workspace_tools

_HOSTS = ("github.com", "gitlab.com")
_WIN_GENERIC_READ = 0x80000000
_WIN_DELETE = 0x00010000
_WIN_SHARE_ALL = 0x7
_WIN_OPEN_EXISTING = 3


@pytest.fixture
def listening_port() -> Iterator[int]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        yield listener.getsockname()[1]


def _write_proxy_files(tmp_path: Path, port: int) -> tuple[Path, Path]:
    port_file = tmp_path / "git-proxy.port"
    lend = Path(str(port_file) + workspace_tools.GIT_PROXY_LEND_SUFFIX)
    port_file.write_text(f"{port}\n", encoding="ascii")
    lend.write_text(f"{port} {' '.join(_HOSTS)}\n", encoding="ascii")
    return port_file, lend


class _Overlay:
    def __init__(self, module: Any, **overrides: Any) -> None:
        self._module = module
        self.__dict__.update(overrides)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._module, name)


def _kernel32(shares: list[tuple[int, int, int]]) -> Any:
    def create(
        path: str, access: int, share: int, _security: Any, disposition: int, *_rest: Any
    ) -> int:
        shares.append((access, share, disposition))
        return os.open(path, os.O_RDONLY)

    def close(handle: int) -> None:
        os.close(handle)

    return types.SimpleNamespace(CreateFileW=create, CloseHandle=close)


def test_the_proxy_files_read_beside_a_holder_with_delete_access_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listening_port: int
) -> None:
    port_file, lend = _write_proxy_files(tmp_path, listening_port)
    held = {str(port_file), str(lend)}

    def crt_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(file, str) and file in held:
            raise PermissionError(13, "Permission denied", file)
        return builtins.open(file, *args, **kwargs)

    shares: list[tuple[int, int, int]] = []
    monkeypatch.setattr(workspace_tools, "sys", _Overlay(sys, platform="win32"))
    monkeypatch.setattr(workspace_tools, "open", crt_open, raising=False)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: _kernel32(shares), raising=False)
    monkeypatch.setitem(
        sys.modules, "msvcrt", type("msvcrt", (), {"open_osfhandle": staticmethod(lambda h, _f: h)})
    )

    assert workspace_tools._proxy_port(str(port_file)) == listening_port
    assert workspace_tools._lendable_hosts(str(port_file), listening_port) == (
        frozenset(_HOSTS),
        True,
    )
    opened = (_WIN_GENERIC_READ, _WIN_SHARE_ALL, _WIN_OPEN_EXISTING)
    assert shares == [opened, opened]


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS share modes exist only on Windows")
def test_a_real_delete_access_holder_does_not_stop_the_read(
    tmp_path: Path, listening_port: int
) -> None:
    from ctypes import wintypes

    port_file, lend = _write_proxy_files(tmp_path, listening_port)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handles = [
        kernel32.CreateFileW(
            str(path),
            _WIN_GENERIC_READ | _WIN_DELETE,
            _WIN_SHARE_ALL,
            None,
            _WIN_OPEN_EXISTING,
            0,
            None,
        )
        for path in (port_file, lend)
    ]
    try:
        assert all(h not in (None, wintypes.HANDLE(-1).value) for h in handles)
        with pytest.raises(PermissionError):
            open(lend, encoding="ascii").close()
        assert workspace_tools._proxy_port(str(port_file)) == listening_port
        assert workspace_tools._lendable_hosts(str(port_file), listening_port) == (
            frozenset(_HOSTS),
            True,
        )
    finally:
        for handle in handles:
            kernel32.CloseHandle(handle)


@pytest.mark.skipif(sys.platform != "win32", reason="the CreateFileW open runs only on Windows")
def test_a_missing_proxy_file_still_reads_as_not_answered_yet_on_windows(tmp_path: Path) -> None:
    absent = str(tmp_path / "absent.port")
    assert workspace_tools._proxy_port(absent) is None
    assert workspace_tools._lendable_hosts(absent, 1) == (None, False)


def test_a_port_file_replace_blocked_by_a_reader_is_retried_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.remote_session import git_proxy

    replace = os.replace
    refusals = [PermissionError(13, "Permission denied")]

    def held_once(src: str, dst: str) -> None:
        if refusals:
            raise refusals.pop()
        replace(src, dst)

    monkeypatch.setattr(git_proxy, "sys", _Overlay(sys, platform="win32"))
    monkeypatch.setattr(git_proxy, "os", _Overlay(os, replace=held_once))
    monkeypatch.setattr(git_proxy, "time", _Overlay(time, sleep=lambda _secs: None))
    port_file = tmp_path / "git-proxy.port"

    raised: list[PermissionError] = []
    try:
        git_proxy._write_port(4321, str(port_file))
    except PermissionError as error:
        raised.append(error)

    assert raised == []
    assert port_file.read_text(encoding="ascii") == "4321\n"
    assert refusals == []
