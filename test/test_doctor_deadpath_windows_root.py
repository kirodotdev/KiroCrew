"""Doctor's dead-path walk reads a drive-less rooted value as a switch on Windows.

``{"command": "cmd", "args": ["/c", "npx", "-y", "x"]}`` is the usual way to start
an MCP server on Windows. Up to Python 3.12 ``ntpath.isabs("/c")`` is True, so the
walk stat-ed ``/c`` as ``C:\\c``, called it dead and doctor exited 1 on a healthy
install; 3.13 answers False for the same value. A Windows value is probed only
when it has a drive or a UNC root, so both versions give one answer, and a
missing ``C:\\...`` or ``\\\\server\\share\\...`` path is still reported.

The Windows host is simulated: ``platform_compat.IS_WINDOWS`` is patched True and
``os.path.isabs`` is replaced with the 3.12 ``ntpath`` rule (rooted, or a drive
followed by a separator), so the test reads the same on every runner and every
Python version.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from kiro_crew import doctor_deadpath as dp
from kiro_crew import platform_compat


def _ntpath_isabs_312(value: str) -> bool:
    """``ntpath.isabs`` as Python 3.12 answers it: a rooted value counts with no drive."""
    head = os.fspath(value)[:3].replace("/", "\\")
    return head.startswith("\\") or head.startswith(":\\", 1)


@pytest.fixture
def windows_312(monkeypatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(os.path, "isabs", _ntpath_isabs_312)


@pytest.fixture
def agents_dir(monkeypatch, tmp_path: Path) -> Path:
    d = tmp_path / "agents"
    d.mkdir()
    monkeypatch.setattr(dp, "KIRO_AGENTS_DIR", d)
    return d


def _probed(entry: dict) -> list[tuple[str, str]]:
    return [(where, path) for where, path, _shown in dp._server_path_candidates(entry)]


class TestWindowsDrivelessRootIsNotAPath:
    @pytest.mark.parametrize("value", ["/c", "/k", "/S", "/d", "/v:on", "\\x", "/foo/bar"])
    def test_rooted_value_without_a_drive_is_not_probed(self, windows_312, value: str) -> None:
        assert dp._looks_like_single_absolute_path(value) is False

    def test_cmd_switches_are_not_probed(self, windows_312) -> None:
        assert _probed({"command": "cmd", "args": ["/c", "npx", "-y", "x"]}) == []
        assert _probed({"command": "cmd.exe", "args": ["/d", "/S", "/c", "npx -y x"]}) == []

    def test_driveless_rooted_command_and_env_are_not_probed(self, windows_312) -> None:
        assert _probed({"command": "\\tools\\x.exe", "env": {"HOME_DIR": "/c"}}) == []

    def test_drive_relative_value_is_not_probed(self, windows_312) -> None:
        assert dp._looks_like_single_absolute_path("C:relative") is False

    @pytest.mark.parametrize(
        "value", [r"C:\missing\x.exe", "C:/missing/x.exe", r"\\server\share\x"]
    )
    def test_value_with_a_drive_or_unc_root_is_still_probed(self, windows_312, value: str) -> None:
        assert dp._looks_like_single_absolute_path(value) is True
        assert _probed({"command": value, "args": [value]}) == [
            ("command", value),
            ("args[0]", value),
        ]

    def test_cmd_server_is_clean_and_a_missing_drive_path_is_reported(
        self, windows_312, agents_dir: Path
    ) -> None:
        missing = r"C:\does\not\exist\server.exe"
        servers = {
            "winmcp": {"command": "cmd", "args": ["/c", "npx", "-y", "x"]},
            "gone": {"command": missing},
        }
        (agents_dir / "winmcp.json").write_text(
            json.dumps({"name": "winmcp", "mcpServers": servers}), encoding="utf-8"
        )

        report = dp.check_dead_paths(repair=lambda: None)

        result = next(r for r in report.results if r.spec == "winmcp.json")
        assert [(d.server, d.where, d.path) for d in result.dead] == [("gone", "command", missing)]


class TestPosixAnswerIsUnchanged:
    def test_posix_rooted_value_is_still_probed(self, monkeypatch) -> None:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        monkeypatch.setattr(os.path, "isabs", lambda v: str(v).startswith("/"))
        assert dp._looks_like_single_absolute_path("/usr/bin/x") is True
        assert dp._looks_like_single_absolute_path("/c") is True
        assert _probed({"command": "/usr/bin/x", "args": ["/c"]}) == [
            ("command", "/usr/bin/x"),
            ("args[0]", "/c"),
        ]
