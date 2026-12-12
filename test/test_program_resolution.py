"""The record each launcher writes of the file its PATH lookup started.

``program_resolution`` formats it; the KAS launcher's own line is pinned in
``test_kas_env_shim.py``. These tests pin the shared shape and the three other
writers: the pooled-server fallback, the ssh client and the registry's git.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from kiro_crew import program_resolution


@pytest.fixture(autouse=True)
def _known_pathext(_floor_monkeypatch):
    """A Windows lookup of a bare name tries ``.EXE``, the fixtures' suffix, whatever the host sets."""
    _floor_monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")


def _tool(folder: Path, name: str) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (name + ".EXE" if os.name == "nt" else name)
    target.write_text("")
    target.chmod(0o755)
    return str(target)


def test_the_home_folder_is_collapsed_at_a_separator_only(monkeypatch, tmp_path):
    home = tmp_path / "home" / "someone"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    collapse = program_resolution.home_collapsed
    assert collapse(str(home / "bin" / "npx")) == "~" + os.sep + os.path.join("bin", "npx")
    assert collapse(str(home)) == "~"
    assert collapse(str(home) + "-other" + os.sep + "npx") == str(home) + "-other" + os.sep + "npx"
    assert collapse(os.path.join(os.sep, "opt", "npx")) == os.path.join(os.sep, "opt", "npx")


def test_the_record_names_command_file_and_via(monkeypatch, tmp_path):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    found = str(home / "nodejs" / "npx")
    record = program_resolution.resolution_record("npx", found, "path[3]")
    assert record == f"resolved program: command=npx path=~{os.sep}nodejs{os.sep}npx via=path[3]"
    assert program_resolution.resolution_record("npx", None, "not_found") == (
        "resolved program: command=npx path=- via=not_found"
    )


def test_path_via_names_the_entry_that_matched(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    found = _tool(second, "zztool")
    path = os.pathsep.join(["", str(first), str(second)])
    via = program_resolution.path_via
    assert via("zztool", found, path) == "path[2]"
    assert via(os.path.join("x", "zztool"), found, path) == "given"
    assert via("zztool", None, path) == "not_found"
    assert via("zztool", found, str(first)) == "path"


@pytest.mark.parametrize(
    ("os_name", "needs_curdir", "entries", "expected"),
    [
        ("nt", True, ["", "other"], "cwd"),
        ("nt", False, ["other", "work"], "path[1]"),
        ("posix", True, ["", "other"], "path[0]"),
    ],
)
def test_a_hit_in_the_current_directory_names_how_which_found_it(
    monkeypatch, tmp_path, os_name, needs_curdir, entries, expected
):
    """``cwd`` only when Windows searched it before PATH; otherwise the matching entry.

    An empty entry names the current directory too, and a suppressed preliminary
    search (``NoDefaultCurrentDirectoryInExePath``) leaves the explicit entry's index.
    """
    tmp_path = tmp_path.resolve()  # the cwd a macOS chdir reports is the resolved one
    (tmp_path / "other").mkdir()
    found = _tool(tmp_path / "work", "zztool")
    monkeypatch.chdir(tmp_path / "work")
    path = os.pathsep.join(str(tmp_path / e) if e else "" for e in entries)
    monkeypatch.setattr(
        program_resolution.shutil,
        "_win_path_needs_curdir",
        lambda cmd, mode: needs_curdir,
        raising=False,
    )
    monkeypatch.setattr(program_resolution.os, "name", os_name)
    assert program_resolution.path_via("zztool", found, path) == expected


def test_the_pooled_server_fallback_logs_the_file_it_starts(monkeypatch, tmp_path, caplog):
    from kiro_crew.mcp_gateway import stub_fallback

    tools = tmp_path / "tools"
    real = _tool(tools, "zzsrv")
    monkeypatch.setattr(stub_fallback, "windows_bind_children_to_self", lambda: None)
    monkeypatch.setattr(stub_fallback.subprocess, "Popen", lambda argv, **_k: _Proc())
    monkeypatch.setattr(stub_fallback.os, "_exit", _exit_raises)
    caplog.set_level(logging.INFO, logger=stub_fallback.logger.name)
    with pytest.raises(SystemExit):
        stub_fallback._fallback_spawn_child(["zzsrv", "--flag"], {"PATH": str(tools)})
    with pytest.raises(FileNotFoundError):
        stub_fallback._fallback_spawn_child(["zzsrv"], {"PATH": str(tmp_path)})
    lines = [r.getMessage() for r in caplog.records if "resolved program" in r.getMessage()]
    assert lines == [
        "fallback: " + program_resolution.resolution_record("zzsrv", real, "path[0]"),
        "fallback: resolved program: command=zzsrv path=- via=not_found",
    ]


def test_the_ssh_client_is_logged_once_per_distinct_answer(monkeypatch, tmp_path, caplog):
    from kiro_crew.instances import token_mint

    bin_dir = tmp_path / "bin"
    real = _tool(bin_dir, "ssh")
    caplog.set_level(logging.INFO, logger=token_mint.logger.name)
    monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path / "none"), str(bin_dir)]))
    assert token_mint.resolve_ssh_bin() == real
    assert token_mint.resolve_ssh_bin() == real
    monkeypatch.setenv("PATH", str(tmp_path / "none"))
    assert token_mint.resolve_ssh_bin() == "ssh"
    lines = [r.getMessage() for r in caplog.records if "resolved program" in r.getMessage()]
    assert lines == [
        "ssh client " + program_resolution.resolution_record("ssh", real, "path[1]"),
        "ssh client resolved program: command=ssh path=- via=not_found",
    ]


def test_registry_git_says_whether_it_came_from_path_or_the_install_folder(
    monkeypatch, tmp_path, caplog
):
    from kiro_crew.apps import registry_git_preflight as preflight

    caplog.set_level(logging.INFO, logger=preflight.logger.name)
    on_path = tmp_path / "on-path"
    found = _tool(on_path, "git")
    monkeypatch.setenv("PATH", str(on_path))
    assert preflight.git_on_path("win32") is True

    cmd = tmp_path / "Git" / "cmd"
    trusted = _tool(cmd, "git")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(preflight, "trusted_git_bin", lambda: trusted)
    assert preflight.git_on_path("win32") is True

    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(preflight, "trusted_git_bin", lambda: None)
    assert preflight.git_on_path("win32") is False
    assert preflight.git_on_path("linux") is False
    missed = "registry git resolved program: command=git path=- via=not_found"
    lines = [r.getMessage() for r in caplog.records if "resolved program" in r.getMessage()]
    assert lines == [
        "registry git " + program_resolution.resolution_record("git", found, "path[0]"),
        "registry git "
        + program_resolution.resolution_record("git", trusted, "trusted_git_bin")
        + f"; added {program_resolution.home_collapsed(str(cmd))} to the front of PATH",
        missed,
        missed,
    ]


def test_registry_git_names_the_trusted_file_that_which_cannot_see(monkeypatch, tmp_path, caplog):
    from kiro_crew.apps import registry_git_preflight as preflight

    caplog.set_level(logging.INFO, logger=preflight.logger.name)
    trusted = str(tmp_path / "Git" / "cmd" / "git.exe")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(preflight.shutil, "which", lambda *a, **k: None)
    monkeypatch.setattr(preflight, "trusted_git_bin", lambda: trusted)
    assert preflight.git_on_path("win32") is True
    assert [r.getMessage() for r in caplog.records if "resolved program" in r.getMessage()] == [
        "registry git "
        + program_resolution.resolution_record("git", trusted, "trusted_git_bin")
        + f"; added {program_resolution.home_collapsed(os.path.dirname(trusted))} to the front of PATH"
    ]


class _Proc:
    def wait(self):
        return 0


def _exit_raises(code):
    raise SystemExit(code)
