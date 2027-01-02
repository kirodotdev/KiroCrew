"""The lazy launcher's copy of the shim's Windows command lookup answers as main's does.

``kas_mcp_lazy`` runs as a file with ``-I -S`` and imports nothing of the package, and
main's ``kas_env_shim`` must not import that fabric-only module, so each holds its own
``windows_child_resolution``, and the launcher prints main's resolved-program line from
its own copy of ``program_resolution``. Each input here is answered by both, and the
line the launcher prints is compared with the one main's ``_spawn_child`` prints.
"""

from __future__ import annotations

import inspect
import os
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import kas_env_shim, kas_mcp_lazy
from kiro_crew.program_resolution import resolution_record


def _tool(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    bin0, bin1, outside = home / "bin0", home / "bin1", tmp_path / "opt"
    given = _tool(outside, "given-tool")
    _tool(bin0, "first")
    _tool(bin1, "second")
    _tool(bin1, "first")  # shadowed: index 0 answers first
    _tool(outside, "outside")
    # A cwd-relative PATH entry that really holds the tool: both lookups skip it.
    monkeypatch.chdir(tmp_path)
    _tool(tmp_path / "rel", "reltool")
    path = os.pathsep.join([str(bin0), "relative-entry", str(bin1), str(outside)])
    return {
        "home": str(home),
        "inputs": [
            ("first", {"PATH": path}),
            ("second", {"PATH": path}),
            ("outside", {"PATH": path}),
            ("missing", {"PATH": path}),
            ("first", {"PATH": "relative-entry"}),
            ("first", {}),
            ("first", {"PATH": ""}),
            (str(given), {"PATH": path}),
            (str(home / "bin0" / "first"), {}),
            (str(tmp_path / "nowhere" / "tool"), {"PATH": path}),
            ("second", {"PATH": path, "PATHEXT": ".EXE;.CMD"}),
            ("missing", {"PATH": path, "PATHEXT": ".EXE"}),
            ("outside", {"PATH": os.pathsep.join(["", str(outside)])}),
            ("reltool", {"PATH": os.pathsep.join(["rel", str(bin0)])}),
        ],
    }


def test_the_two_lookups_answer_the_same_file_and_via(tree: dict[str, Any]) -> None:
    for command, env in tree["inputs"]:
        ours = kas_mcp_lazy.windows_child_resolution(command, dict(env))
        assert ours == kas_env_shim.windows_child_resolution(command, dict(env)), command
        assert kas_mcp_lazy.windows_child_command(command, dict(env)) == ours[0]
    assert kas_mcp_lazy.windows_child_resolution("reltool", {"PATH": "rel"}) == (None, "not_found")


class _Stop(Exception):
    pass


def test_the_launcher_prints_mains_resolved_program_line(
    tree: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _no_start(*_args: Any, **_kwargs: Any) -> None:
        raise _Stop

    monkeypatch.setattr(subprocess, "Popen", _no_start)
    monkeypatch.setattr(kas_mcp_lazy.os, "name", "nt")
    for command, env in tree["inputs"]:
        found, via = kas_env_shim.windows_child_resolution(command, dict(env))
        # The launcher reads its own environment: PATH from the input, HOME for the ~.
        monkeypatch.setattr(kas_mcp_lazy.os, "environ", {"HOME": tree["home"], **env})
        with pytest.raises((_Stop, FileNotFoundError)):
            kas_mcp_lazy._Backend([command, "--stdio"])
        printed = capsys.readouterr().err
        assert printed == f"kirocrew: MCP server {resolution_record(command, found, via)}\n"


def test_main_shim_does_not_load_the_lazy_launcher() -> None:
    source = inspect.getsource(kas_env_shim)
    assert "kas_mcp_lazy" not in source
