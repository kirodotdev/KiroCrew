"""The lazy MCP launcher never starts Windows' ``taskkill`` by a bare name.

``CreateProcess`` looks a bare name up in the current directory before ``PATH``,
so a ``taskkill.exe`` planted in the server's working directory would run in its
place. The launch module resolves the full path from the system directory and
passes it as ``--taskkill``; the launcher starts only that path. These tests check
the argv built and run on any platform: no program is started.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew import kas_mcp_lazy, platform_compat
from kiro_crew.acp import kas_mcp_lazy_launch as launch
from kiro_crew.testing.ids import UNALLOCATABLE_PID

_TASKKILL = r"C:\Windows\System32\taskkill.exe"


def _backend(taskkill: str | None) -> tuple[kas_mcp_lazy._Backend, list[str]]:
    killed: list[str] = []
    backend = object.__new__(kas_mcp_lazy._Backend)
    backend.taskkill = taskkill
    backend.proc = SimpleNamespace(pid=UNALLOCATABLE_PID, kill=lambda: killed.append("kill"))
    return backend, killed


def _windows_stop(
    monkeypatch: pytest.MonkeyPatch, backend: kas_mcp_lazy._Backend
) -> list[list[str]]:
    runs: list[list[str]] = []
    with monkeypatch.context() as m:
        m.setattr(kas_mcp_lazy.subprocess, "run", lambda argv, **_kw: runs.append(list(argv)))
        m.setattr(kas_mcp_lazy.os, "name", "nt")
        backend._signal_group(kill=True)
    return runs


def test_a_windows_stop_starts_taskkill_by_the_full_path_it_was_given(monkeypatch):
    backend, killed = _backend(_TASKKILL)
    assert _windows_stop(monkeypatch, backend) == [
        [_TASKKILL, "/T", "/F", "/PID", str(UNALLOCATABLE_PID)]
    ]
    assert killed == []


@pytest.mark.parametrize("given", [None, ""])
def test_a_windows_stop_with_no_full_path_starts_no_program(monkeypatch, given):
    backend, killed = _backend(given)
    assert _windows_stop(monkeypatch, backend) == []
    assert killed == ["kill"]


def test_the_launcher_takes_the_taskkill_option_into_each_server_run():
    _idle, opts, command = kas_mcp_lazy._parse(["--taskkill", _TASKKILL, "--", "srv"])
    assert opts["taskkill"] == _TASKKILL and command == ["srv"]


def test_the_launch_module_passes_the_system_taskkill_on_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(launch, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    seen: list[str] = []

    def _trusted(name: str) -> str:
        seen.append(name)
        return _TASKKILL

    monkeypatch.setattr(platform_compat, "trusted_system_bin", _trusted)
    args = launch.wrapped({"command": "srv", "args": []}, "session")["args"]
    head = args[: args.index("--")]
    assert seen == ["taskkill"]
    assert head[head.index("--taskkill") + 1] == _TASKKILL


def test_the_launch_module_passes_no_taskkill_where_none_is_trusted(monkeypatch, tmp_path):
    monkeypatch.setattr(launch, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "trusted_system_bin", lambda _name: None)
    args = launch.wrapped({"command": "srv", "args": []}, "session")["args"]
    assert "--taskkill" not in args


def test_the_launch_module_passes_no_taskkill_off_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(launch, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    args = launch.wrapped({"command": "srv", "args": []}, "session")["args"]
    assert "--taskkill" not in args


def test_main_hands_the_taskkill_path_to_the_server(monkeypatch):
    """Losing it on the way drops only the Windows tree kill, so nothing else notices."""
    seen: dict = {}

    class _Server:
        def __init__(self, *_args, **kwargs):
            seen.update(kwargs)
            self.exit_code = 0

        def run(self, _stdin):
            return 0

    monkeypatch.setattr(kas_mcp_lazy, "LazyServer", _Server)
    monkeypatch.setattr(kas_mcp_lazy.signal, "signal", lambda *_a: None)
    assert kas_mcp_lazy.main(["--taskkill", _TASKKILL, "--", "srv"]) == 0
    assert seen["taskkill"] == _TASKKILL


def test_each_server_run_gets_the_taskkill_path(monkeypatch):
    import io

    seen: list = []

    class _Stop(Exception):
        pass

    def _backend(argv, slot=None, taskkill=None):
        seen.append(taskkill)
        raise _Stop

    monkeypatch.setattr(kas_mcp_lazy, "_Backend", _backend)
    server = kas_mcp_lazy.LazyServer(["srv"], 20.0, io.BytesIO(), taskkill=_TASKKILL)
    with pytest.raises(_Stop):
        server._start()
    assert seen == [_TASKKILL]
