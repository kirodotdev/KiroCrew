"""Daemon mise discovery never depends on the test host's installed tools."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from kiro_crew import env, env_mise, platform_compat
from kiro_crew.subprocess_utf8 import UTF8_TEXT


@pytest.fixture
def denied():
    """Candidates whose ``stat`` is refused, as ``Path.is_file`` raises on 3.12."""
    return set()


@pytest.fixture
def mise_host(monkeypatch, tmp_path, denied):
    """Model only the lookup filesystem; never run a host mise binary."""
    env._mise_bin.cache_clear()
    # A home with no mise shims dir: the host's own mise must not add pins.
    monkeypatch.setenv("HOME", str(tmp_path))
    local = tmp_path / ".local" / "bin" / "mise"
    arm = Path("/opt/homebrew/bin/mise")
    intel = Path("/usr/local/bin/mise")
    files: set[Path] = set()
    executable: set[Path] = set()
    probes: list[Path] = []
    which = Mock(return_value=None)

    class LookupPath(type(tmp_path)):
        @classmethod
        def home(cls):
            return cls(tmp_path)

        def is_file(self):
            probes.append(self)
            if self in denied:
                raise PermissionError(13, "Permission denied", str(self))
            return self in files

    real_access = os.access

    def access(path, mode, **kwargs):
        if isinstance(path, LookupPath):
            assert mode == os.X_OK
            return path in executable
        return real_access(path, mode, **kwargs)

    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin", "/usr/sbin", "/sbin"]))
    monkeypatch.setattr(env_mise.shutil, "which", which)
    monkeypatch.setattr(env_mise.sys, "platform", "darwin")
    monkeypatch.setattr(env_mise, "Path", LookupPath)
    monkeypatch.setattr(env_mise.os, "access", access)
    try:
        yield local, arm, intel, files, executable, probes, which
    finally:
        env._mise_bin.cache_clear()


def test_path_choice_wins_without_fallback_probes(mise_host):
    local, arm, intel, files, executable, probes, which = mise_host
    which.return_value = "/chosen/bin/mise"
    files.update([local, arm, intel])
    executable.update(files)
    assert env._mise_bin() == "/chosen/bin/mise"
    which.assert_called_once_with("mise")
    assert probes == []


@pytest.mark.parametrize("choice", ["local", "arm", "intel", "absent"])
def test_fallback_order(mise_host, choice):
    local, arm, intel, files, executable, probes, _ = mise_host
    candidates = [local, arm, intel]
    index = ["local", "arm", "intel", "absent"].index(choice)
    files.update(candidates[index:])
    executable.update(files)
    expected = str(candidates[index]) if index < len(candidates) else None
    assert env._mise_bin() == expected
    assert probes == candidates[: min(index + 1, len(candidates))]


@pytest.mark.parametrize("rejected", ["not_file", "not_executable"])
def test_unusable_fallback_does_not_hide_next_candidate(mise_host, rejected):
    local, arm, intel, files, executable, probes, _ = mise_host
    files.add(intel)
    executable.add(intel)
    # A directory can pass X_OK, but must not be selected as a binary.
    if rejected == "not_file":
        executable.update([local, arm])
    else:
        files.update([local, arm])
    assert env._mise_bin() == str(intel)
    assert probes == [local, arm, intel]


def test_denied_candidate_is_skipped_not_raised(mise_host, denied):
    local, arm, intel, files, executable, probes, _ = mise_host
    denied.update([local, arm])
    files.add(intel)
    executable.add(intel)
    assert env._mise_bin() == str(intel)
    assert probes == [local, arm, intel]


def test_activation_is_a_noop_when_every_candidate_is_denied(monkeypatch, mise_host, denied):
    local, arm, intel, _, _, probes, _ = mise_host
    denied.update([local, arm, intel])
    run = Mock()
    monkeypatch.setattr(env.subprocess, "run", run)
    target = {"PATH": os.environ["PATH"]}
    assert env.activate_mise(target) == []
    assert probes == [local, arm, intel]
    run.assert_not_called()
    assert target == {"PATH": os.environ["PATH"]}


@pytest.mark.parametrize("platform", ["linux", "win32"])
@pytest.mark.parametrize("local_present", [False, True])
def test_other_platforms_keep_existing_lookup(monkeypatch, mise_host, platform, local_present):
    local, arm, intel, files, executable, probes, _ = mise_host
    monkeypatch.setattr(env_mise.sys, "platform", platform)
    files.update([arm, intel])
    if local_present:
        files.add(local)
    executable.update(files)
    assert env._mise_bin() == (str(local) if local_present else None)
    assert probes == [local]


@pytest.mark.parametrize("install", ["arm", "intel"])
def test_activation_uses_homebrew_binary_from_bare_path(monkeypatch, mise_host, install):
    _, arm, intel, files, executable, _, _ = mise_host
    binary = arm if install == "arm" else intel
    files.add(binary)
    executable.add(binary)
    original_path = os.environ["PATH"]
    resolved_path = os.pathsep.join(["/configured/tools", original_path])
    target = {"PATH": original_path, "KEEP": "unchanged"}
    run = Mock(
        return_value=subprocess.CompletedProcess(
            [], 0, stdout=json.dumps({"PATH": resolved_path, "TOOL_ENV": "ready"}), stderr=""
        )
    )
    monkeypatch.setattr(env.subprocess, "run", run)
    assert env.activate_mise(target) == ["PATH", "TOOL_ENV"]
    run.assert_called_once_with(
        [str(binary), "env", "--json"],
        capture_output=True,
        **UTF8_TEXT,
        timeout=10,
        env={"PATH": original_path, "KEEP": "unchanged"},
        cwd=str(env.Path.home()),
    )
    assert target == {"PATH": resolved_path, "KEEP": "unchanged", "TOOL_ENV": "ready"}
    assert os.environ["PATH"] == original_path


@pytest.fixture
def shim_home(monkeypatch, tmp_path):
    """A POSIX home whose default mise data dir holds a ``shims`` folder.

    ``Path.home()`` returns it on every OS: Windows reads USERPROFILE, not HOME.
    """
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / ".local" / "share" / "mise" / "shims").mkdir(parents=True)
    return tmp_path


def _defaults(home):
    return {
        "MISE_DATA_DIR": os.path.join(str(home), ".local", "share", "mise"),
        "MISE_CONFIG_DIR": os.path.join(str(home), ".config", "mise"),
        "MISE_STATE_DIR": os.path.join(str(home), ".local", "state", "mise"),
    }


def test_activation_pins_mise_dirs_a_changed_home_cannot_move(monkeypatch, shim_home):
    """A child that changes HOME keeps mise's real dirs, so its shims cannot loop."""
    monkeypatch.setattr(env, "_mise_bin", lambda: "/m")
    run = Mock(return_value=subprocess.CompletedProcess([], 0, stdout="{}", stderr=""))
    monkeypatch.setattr(env.subprocess, "run", run)
    target = {"PATH": "/usr/bin"}
    assert env.activate_mise(target) == sorted(_defaults(shim_home))
    assert target == {"PATH": "/usr/bin", **_defaults(shim_home)}
    # mise env itself runs with the pinned dirs.
    assert run.call_args.kwargs["env"] == target


def test_pins_survive_a_failed_mise_env(monkeypatch, shim_home):
    monkeypatch.setattr(env, "_mise_bin", lambda: "/m")
    monkeypatch.setattr(env.subprocess, "run", Mock(side_effect=OSError("exec failed")))
    target: dict[str, str] = {}
    assert env.activate_mise(target) == sorted(_defaults(shim_home))
    assert target == _defaults(shim_home)


def test_pin_keeps_every_value_the_user_set(shim_home):
    target = {
        "MISE_CONFIG_DIR": "/user/config",
        "MISE_STATE_DIR": "/user/state",
    }
    assert env_mise._pin_mise_dirs(target, str(shim_home)) == ["MISE_DATA_DIR"]
    assert target["MISE_CONFIG_DIR"] == "/user/config"
    assert target["MISE_STATE_DIR"] == "/user/state"


def test_pin_follows_absolute_xdg_dirs_and_ignores_relative_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    data = tmp_path / "xdg-data"
    (data / "mise" / "shims").mkdir(parents=True)
    target = {
        "XDG_DATA_HOME": str(data),
        "XDG_CONFIG_HOME": str(tmp_path / "xdg-config"),
        "XDG_STATE_HOME": "relative/state",
    }
    env_mise._pin_mise_dirs(target, str(tmp_path / "home"))
    assert target["MISE_DATA_DIR"] == os.path.join(str(data), "mise")
    assert target["MISE_CONFIG_DIR"] == os.path.join(str(tmp_path / "xdg-config"), "mise")
    assert target["MISE_STATE_DIR"] == os.path.join(
        str(tmp_path / "home"), ".local", "state", "mise"
    )


def test_pin_uses_a_user_data_dir_to_find_the_shims(tmp_path, monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    (tmp_path / "moved" / "shims").mkdir(parents=True)
    target = {"MISE_DATA_DIR": str(tmp_path / "moved")}
    assert env_mise._pin_mise_dirs(target, str(tmp_path / "home")) == [
        "MISE_CONFIG_DIR",
        "MISE_STATE_DIR",
    ]
    assert target["MISE_DATA_DIR"] == str(tmp_path / "moved")


def test_no_pin_without_a_shims_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    target: dict[str, str] = {}
    assert env_mise._pin_mise_dirs(target, str(tmp_path)) == []
    assert target == {}


def test_no_pin_on_windows(shim_home, monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    target: dict[str, str] = {}
    assert env_mise._pin_mise_dirs(target, str(shim_home)) == []
    assert target == {}
