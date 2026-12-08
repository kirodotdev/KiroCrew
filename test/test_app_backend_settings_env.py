"""The gateway settings forwarded to a spawned app backend for its SDK controls.

A spawned backend starts with ``minimal_env()``. What is pinned: every environment
override the sensitive-path list anchors on, and the executable check's strict mode and
roots, reach that environment with the gateway's value; a relative path keeps the
gateway's meaning; and a child started with them refuses a relocated credential home
through the prefix read, as the gateway does.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from kiro_crew import constants, github_runner, provider_check_settings, security
from kiro_crew.apps.backend_settings_env import backend_settings_env
from kiro_crew.apps.registry import minimal_env
from kiro_crew.security import paths_targets
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_SRC = Path(__file__).resolve().parents[1] / "src"


def _sensitive_root_names() -> set[str]:
    names = {env for _field, env in paths_targets._OVERRIDE_ROOT_ENVS}
    return (names | set(paths_targets._ADAPTER_ROOT_ENVS)) - {"KIROCREW_HOME"}


def _spawned_env(**extra: str) -> dict[str, str]:
    """The environment ``apps.backend`` builds for a spawned backend, its settings part."""
    return minimal_env(KIROCREW_HOME=os.environ["KIROCREW_HOME"], **backend_settings_env(), **extra)


def test_every_root_the_sensitive_list_reads_reaches_a_spawned_backend(
    monkeypatch, tmp_path
) -> None:
    names = _sensitive_root_names()
    assert {"KIRO_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"} <= names
    for name in names:
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    env = _spawned_env()
    for name in names:
        assert env.get(name) == str(tmp_path / name.lower()), name


def test_the_executable_check_settings_reach_a_spawned_backend(monkeypatch, tmp_path) -> None:
    from kiro_crew.config.loader import workspace_root

    monkeypatch.setenv(github_runner.STRICT_PROVIDER_BIN_ENV, "on")
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path / "checkout"))
    env = _spawned_env()
    assert env[github_runner.STRICT_PROVIDER_BIN_ENV] == "1"
    assert env["KIROCREW_WORKSPACE"] == str(workspace_root())
    assert env["KIROCREW_PROJECT_DIR"] == str(tmp_path / "checkout")


def test_an_unset_root_is_not_invented_and_the_data_home_is_left_to_the_spawn(
    monkeypatch,
) -> None:
    for name in _sensitive_root_names():
        monkeypatch.delenv(name, raising=False)
    forwarded = backend_settings_env()
    assert not set(forwarded) & _sensitive_root_names()
    assert "KIROCREW_HOME" not in forwarded


def test_every_root_reaches_a_spawned_backend_fully_qualified(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    names = _sensitive_root_names()
    # Relative spellings, those minimal_env() already passes (XDG_CONFIG_HOME, APPDATA)
    # included: each must reach the backend as this directory reads it.
    for name in names:
        monkeypatch.setenv(name, name.lower())
    env = _spawned_env()
    for name in names:
        assert env.get(name) == os.path.join(os.getcwd(), name.lower()), name
        assert provider_check_settings.is_fully_qualified(env[name]), name


def test_a_relative_root_keeps_the_gateways_meaning(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEX_HOME", "codex-home")
    monkeypatch.setenv("KIRO_HOME", "~/kiro-home")
    forwarded = backend_settings_env()
    assert forwarded["CODEX_HOME"] == os.path.join(os.getcwd(), "codex-home")
    assert forwarded["KIRO_HOME"] == os.path.expanduser("~/kiro-home")


def test_a_child_started_with_them_refuses_a_relocated_credential_home(
    monkeypatch, tmp_path
) -> None:
    claude_home = tmp_path / "claude-home"
    claude_home.mkdir()
    credentials = claude_home / ".credentials.json"
    credentials.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_home))
    assert security.is_sensitive_path(str(credentials)), "precondition: the gateway refuses it"
    probe = (
        "import os, sys\n"
        "from kiro_crew.apps import backend_sdk as sdk\n"
        "print(sdk.read_prefix_nofollow(sys.argv[1], 4))\n"
        f"print(os.environ.get({github_runner.STRICT_PROVIDER_BIN_ENV!r}))\n"
    )
    env = _spawned_env(
        PYTHONPATH=str(_SRC),
        # minimal_env() drops the run's bytecode redirect; keep the child's .pyc out of src/.
        PYTHONDONTWRITEBYTECODE="1",
        KIROCREW_APP_NAME="probe-app",
        **{constants.KIROCREW_SPAWNED_ENV: constants.KIROCREW_SPAWNED_VALUE},
    )
    done = subprocess.run(
        [sys.executable, "-c", probe, str(credentials)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    read, strict = done.stdout.split("\n")[:2]
    assert read == "None"
    assert strict in ("0", "1")
