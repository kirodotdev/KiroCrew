"""A pin only the service manager holds reaches ``pod up`` and ``pod exec``."""

from __future__ import annotations

import plistlib
from pathlib import Path

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cp,
    _fake_node_toolchain,
    _isolate_pod_host_state,
    _ready_worktree,
    _systemd_backend,
)

from kiro_crew.constants import BUNDLED_KAS_DIR_ENV
from kiro_crew.pod import env_overrides, launchd
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig
from kiro_crew.pod.manager_env import service_env

NAMES = ("KIROCREW_KAS_VERSION", BUNDLED_KAS_DIR_ENV)
# Taken at import, before ``_systemd_backend`` stubs it for each test.
_REAL = service_env


@pytest.fixture(autouse=True)
def _real_reader(request: pytest.FixtureRequest, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.delenv("KIROCREW_POD_KAS_ENGINE_DIR", raising=False)
    request.getfixturevalue("_systemd_backend")
    _floor_monkeypatch.setattr("kiro_crew.pod.manager_env.service_env", _REAL)
    _floor_monkeypatch.setattr(rt.detached, "selected", lambda: False)


def _systemd(monkeypatch: pytest.MonkeyPatch, manager: str, unit: str) -> None:
    def systemctl(*args: str, timeout: int = 15):
        if args == ("show-environment",):
            return _cp(stdout=manager)
        return _cp(
            stdout="\n".join(
                line for line in unit.splitlines() if f"--property={line.partition('=')[0]}" in args
            )
        )

    monkeypatch.setattr(rt, "systemctl", systemctl)


def test_pod_engine_env_takes_the_managers_pin_over_the_callers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _systemd(monkeypatch, f"KIROCREW_KAS_VERSION=manager\n{BUNDLED_KAS_DIR_ENV}=/manager\n", "")
    env = env_overrides.pod_engine_env(PodConfig.load(), "x", {"KIROCREW_KAS_VERSION": "shell"})
    assert env["KIROCREW_KAS_VERSION"] == "manager"
    assert env[BUNDLED_KAS_DIR_ENV] == "/manager"


def test_the_units_environment_wins_and_quoted_values_are_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _systemd(
        monkeypatch,
        f"KIROCREW_KAS_VERSION=manager\n{BUNDLED_KAS_DIR_ENV}=$'/a dir/it\\'s'\nTOKEN=x\n",
        'Environment=OTHER=1 "KIROCREW_KAS_VERSION=drop in"\nUnsetEnvironment=\n',
    )
    assert _REAL(PodConfig.load(), "x", NAMES, {}) == {
        "KIROCREW_KAS_VERSION": "drop in",
        BUNDLED_KAS_DIR_ENV: "/a dir/it's",
    }


def test_the_unit_beats_the_plane_and_its_removals_apply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _systemd(
        monkeypatch,
        "KIROCREW_KAS_VERSION=manager\n",
        f"Environment={BUNDLED_KAS_DIR_ENV}=/unit\nUnsetEnvironment=KIROCREW_KAS_VERSION\n",
    )
    plane = {BUNDLED_KAS_DIR_ENV: "/plane", "PATH": "/bin"}
    assert _REAL(PodConfig.load(), "x", NAMES, plane) == {
        BUNDLED_KAS_DIR_ENV: "/unit",
        "PATH": "/bin",
    }


def test_up_reloads_a_stale_unit_before_asking_and_exec_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def systemctl(*args: str, timeout: int = 15):
        calls.append(args[0])
        if args[0] != "show":
            return _cp()
        pin = "new" if "daemon-reload" in calls else "old\\$x"
        stale = "no" if "daemon-reload" in calls else "yes"
        return _cp(f'NeedDaemonReload={stale}\nEnvironment="KIROCREW_KAS_VERSION={pin}"\n')

    monkeypatch.setattr(rt, "systemctl", systemctl)
    cfg = PodConfig.load()
    assert _REAL(cfg, "x", NAMES, {}, installed=True) == {"KIROCREW_KAS_VERSION": "old$x"}
    assert "daemon-reload" not in calls
    assert _REAL(cfg, "x", NAMES, {}) == {"KIROCREW_KAS_VERSION": "new"}


def test_exec_uses_manager_root_when_loaded_unit_clears_plane_root(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_POD_KAS_ENGINE_DIR", str(tmp_path / "plane"))
    _systemd(monkeypatch, f"{BUNDLED_KAS_DIR_ENV}=/manager\n", "LoadState=loaded\nEnvironment=\n")
    cfg = PodConfig.load()
    checkout = _ready_worktree(tmp_path, "demo")
    rt.write_env_file(cfg, "x", {"CHECKOUT": str(checkout)})
    _, env = rt.pod_context(cfg, "x")
    assert env[BUNDLED_KAS_DIR_ENV] == "/manager"


def test_exec_uses_installed_plist_root_in_a_fresh_shell(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(launchd, "launchctl", lambda verb, key: _cp())
    cfg = PodConfig.load()
    checkout = _ready_worktree(tmp_path, "demo")
    rt.write_env_file(cfg, "x", {"CHECKOUT": str(checkout)})
    launchd.plist_path(cfg, "x").write_bytes(
        plistlib.dumps({"EnvironmentVariables": {BUNDLED_KAS_DIR_ENV: "/at-up"}})
    )
    _, env = rt.pod_context(cfg, "x")
    assert env[BUNDLED_KAS_DIR_ENV] == "/at-up"


def test_launchd_is_asked_per_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rt, "IS_MACOS", True)
    held = {"KIROCREW_KAS_VERSION": "manager\n"}
    monkeypatch.setattr(launchd, "launchctl", lambda verb, key: _cp(stdout=held.get(key, "")))
    assert _REAL(PodConfig.load(), "x", NAMES, {}) == {"KIROCREW_KAS_VERSION": "manager"}


def test_a_manager_that_cannot_be_asked_names_no_pin(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: str, timeout: int = 15):
        raise rt.PodError("no bus")

    monkeypatch.setattr(rt, "systemctl", refuse)
    assert _REAL(PodConfig.load(), "x", NAMES, {}) == {}


def test_pod_exec_refuses_a_root_the_managers_pin_rejects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    monkeypatch.setenv("KIROCREW_POD_WORKTREES_ROOT", str(tmp_path / "wts"))
    seen: list[str] = []
    monkeypatch.setattr(
        env_overrides,
        "engine_root_refusal",
        lambda root, checkout, home, env: seen.append(env["KIROCREW_KAS_VERSION"]) or "no",
    )
    _systemd(monkeypatch, "KIROCREW_KAS_VERSION=0.0.1-manager\n", "")
    checkout = _ready_worktree(tmp_path / "wts", "demo")
    cfg = PodConfig.load()
    rt.write_env_file(cfg, "x", {"CHECKOUT": str(checkout), BUNDLED_KAS_DIR_ENV: str(tmp_path)})
    with pytest.raises(rt.PodError):
        rt.pod_context(cfg, "x")
    assert seen == ["0.0.1-manager"]
