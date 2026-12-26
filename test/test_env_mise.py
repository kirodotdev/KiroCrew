"""Daemon mise discovery never depends on the test host's installed tools."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from kiro_crew import env, env_mise, platform_compat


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
    monkeypatch.setattr(env, "_run_mise", run)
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
    run = Mock(return_value=(0, json.dumps({"PATH": resolved_path, "TOOL_ENV": "ready"})))
    monkeypatch.setattr(env, "_run_mise", run)
    assert env.activate_mise(target) == ["PATH", "TOOL_ENV"]
    home = str(env.Path.home())
    run.assert_called_once_with(
        str(binary),
        ["-C", home, "env", "--json"],
        {"PATH": original_path, "KEEP": "unchanged"},
        10,
        warn=True,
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
    run = Mock(return_value=(0, "{}"))
    monkeypatch.setattr(env, "_run_mise", run)
    target = {"PATH": "/usr/bin"}
    assert env.activate_mise(target) == sorted(_defaults(shim_home))
    assert target == {"PATH": "/usr/bin", **_defaults(shim_home)}
    # mise env itself runs with the pinned dirs.
    assert run.call_args.args[2] == target


def test_pins_survive_a_failed_mise_env(monkeypatch, shim_home):
    monkeypatch.setattr(env, "_mise_bin", lambda: "/m")
    monkeypatch.setattr(env, "_run_mise", Mock(return_value=None))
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


def test_activation_drops_variables_mise_must_not_set(monkeypatch, tmp_path):
    """mise prints any ``[env]`` entry; Crew's switches and loader vars never merge."""
    # A home with no mise shims dir: the host's own mise must not add pins.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(env, "_mise_bin", lambda: "/m")
    printed = {
        "PATH": "/tools/bin:/usr/bin",
        "NODE_ENV": "production",
        "KIROCREW_CORS_ORIGINS": "https://elsewhere.invalid",
        "KIROCREW_HOME": "/elsewhere",
        "NODE_OPTIONS": "--require /x.js",
        "LD_PRELOAD": "/x.so",
        "DYLD_INSERT_LIBRARIES": "/x.dylib",
        "PYTHONPATH": "/x",
        "BASH_ENV": "/x.sh",
        "ENV": "/x.sh",
        "GIT_SSH_COMMAND": "/x",
        "HOME": "/elsewhere",
        "NVM_DIR": "/elsewhere/nvm",
        "kirocrew_home": "/lower",
    }
    monkeypatch.setattr(env, "_run_mise", Mock(return_value=(0, json.dumps(printed))))
    target = {"PATH": "/usr/bin", "KIROCREW_HOME": "/mine"}
    assert env.activate_mise(target) == ["NODE_ENV", "PATH"]
    assert target == {
        "PATH": "/tools/bin:/usr/bin",
        "NODE_ENV": "production",
        "KIROCREW_HOME": "/mine",
    }


def test_activation_runs_mise_through_the_sandboxed_runner(monkeypatch, tmp_path):
    """The gateway never runs mise outside the sandbox: a planted one stays inside it."""
    from kiro_crew import kiro_cli
    from kiro_crew.kiro_prerequisite import ProcessResult

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(env, "_mise_bin", lambda: "/planted/mise")
    calls = []

    def probe(binary, args, timeout_secs, *, env=None, first_party=True):
        assert first_party is False
        calls.append((binary, list(args), timeout_secs, dict(env)))
        return ProcessResult(ok=True, returncode=0, output='{"TOOL": "on"}')

    monkeypatch.setattr(kiro_cli, "_sandboxed_probe", probe)
    monkeypatch.setattr(
        env.subprocess, "run", Mock(side_effect=AssertionError("ran outside the sandbox"))
    )
    target = {"PATH": "/usr/bin"}
    assert env.activate_mise(target) == ["TOOL"]
    home = str(env.Path.home())
    assert [c[:3] for c in calls] == [("/planted/mise", ["-C", home, "env", "--json"], 10)]
    assert calls[0][3]["MISE_QUIET"] == "1"
    assert calls[0][3]["PATH"] == "/usr/bin"


def test_a_warning_before_the_json_does_not_turn_activation_off(monkeypatch, tmp_path):
    """The runner's output holds stderr too; the object is read where it starts."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(env, "_mise_bin", lambda: "/m")
    output = 'mise WARN deprecated\n{"TOOL": "on"}\n'
    monkeypatch.setattr(env, "_run_mise", Mock(return_value=(0, output)))
    target: dict[str, str] = {}
    assert env.activate_mise(target) == ["TOOL"]


def test_run_mise_answers_none_for_a_run_that_is_not_whole(monkeypatch):
    from kiro_crew import kiro_cli
    from kiro_crew.kiro_prerequisite import ProcessResult

    monkeypatch.setattr(
        kiro_cli,
        "_sandboxed_probe",
        lambda *a, **k: ProcessResult(ok=False, returncode=None, timed_out=True),
    )
    assert env_mise._run_mise("/m", ["which", "node"], {}, 5) is None
    monkeypatch.setattr(kiro_cli, "_sandboxed_probe", lambda *a, **k: None)
    assert env_mise._run_mise("/m", ["which", "node"], {}, 5) is None


def test_run_mise_reports_output_past_the_capture_limit(monkeypatch, caplog):
    """An answer cut at the runner's limit is not read, and the log says why."""
    import logging

    from kiro_crew import kiro_cli
    from kiro_crew.kiro_prerequisite import _MAX_CAPTURED_OUTPUT, ProcessResult

    monkeypatch.setattr(
        kiro_cli,
        "_sandboxed_probe",
        lambda *a, **k: ProcessResult(ok=True, returncode=0, output="x" * _MAX_CAPTURED_OUTPUT),
    )
    with caplog.at_level(logging.WARNING, logger=env_mise.logger.name):
        assert env_mise._run_mise("/m", ["env", "--json"], {}, 10) is None
    assert any("past what is read" in r.getMessage() for r in caplog.records)


def test_mise_gets_no_first_party_carve_out_and_kiro_cli_keeps_it(monkeypatch, tmp_path, caplog):
    """With no sandbox backend, the carve-out runs only the pinned kiro-cli unconfined."""
    import logging

    from kiro_crew import kiro_cli, kiro_prerequisite, platform_compat
    from kiro_crew.kiro_prerequisite import ProcessResult

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.delenv("KIROCREW_NO_MISE", raising=False)
    binary = tmp_path / "tool"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    asked: list[bool] = []

    async def run_process(command, args, *, first_party_fixed_argv=False, **_kwargs):
        asked.append(first_party_fixed_argv)
        if first_party_fixed_argv:
            return ProcessResult(ok=True, returncode=0, output="1.0\n")
        # What the chokepoint answers on a host with no backend.
        return ProcessResult(
            ok=False,
            error="no sandbox",
            sandbox_failure=("no-backend", "No sandbox backend.", "Install bubblewrap."),
        )

    monkeypatch.setattr(kiro_prerequisite, "_run_process", run_process)
    with caplog.at_level(logging.DEBUG, logger=env_mise.logger.name):
        assert env_mise._run_mise(str(binary), ["env", "--json"], {}, 10, warn=True) is None
        assert env_mise._run_mise(str(binary), ["which", "node"], {}, 5) is None
    assert asked == [False, False]
    lines = [(r.levelno, r.getMessage()) for r in caplog.records if "not run" in r.getMessage()]
    assert [level for level, _ in lines] == [logging.WARNING, logging.DEBUG]
    # The sandbox's own reason and remedy, and the opt-out.
    assert "No sandbox backend." in lines[0][1] and "Install bubblewrap." in lines[0][1]
    assert "KIROCREW_NO_MISE" in lines[0][1]
    # The pinned kiro-cli's own probes keep the carve-out.
    result = kiro_cli._sandboxed_probe(str(binary), ["--version"], 5)
    assert result is not None and result.returncode == 0
    assert asked[-1] is True


def test_no_mise_switch_stops_every_mise_run(monkeypatch):
    """``KIROCREW_NO_MISE`` stops the harness lookups too, not only activation."""
    from kiro_crew import kiro_cli

    monkeypatch.setattr(kiro_cli, "_sandboxed_probe", Mock(side_effect=AssertionError("mise ran")))
    assert env_mise._run_mise("/m", ["which", "node"], {"KIROCREW_NO_MISE": "1"}, 5) is None
    monkeypatch.setenv("KIROCREW_NO_MISE", "1")
    assert env_mise._run_mise("/m", ["which", "node"], {}, 5) is None


def test_windows_runs_mise_only_where_unconfined_execution_is_allowed(monkeypatch):
    """The runner applies no sandbox on Windows, so the no-backend policy decides."""
    from kiro_crew import kiro_cli, platform_compat, sandbox_unavailable

    monkeypatch.delenv("KIROCREW_NO_MISE", raising=False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(sandbox_unavailable, "_allow_unsandboxed_exec", lambda: False)
    monkeypatch.setattr(kiro_cli, "_sandboxed_probe", Mock(side_effect=AssertionError("mise ran")))
    assert env_mise._run_mise("/m", ["which", "node"], {}, 5) is None
