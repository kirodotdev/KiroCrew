"""goose behind the Windows harness mask: its state folder and its hidden key.

goose's state is Kiro Crew's ``kirocrew-data`` folder, reached through the session
home's ``data`` link, and its ``secrets.yaml`` sits outside it. These tests pin where
the state resolves and that every masked plan, goose's included, hides that key and
none exposes it.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from kiro_crew import platform_compat, sandbox, sandbox_windows
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew import security
from kiro_crew.acp import launch as launch_mod
from kiro_crew.acp.harness import goose
from kiro_crew.agent_sdk import tool_gate as gate
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX, ACP_BACKEND_GOOSE
from kiro_crew.testing.links import make_dir_link

MASKED = sorted(gate.WINDOWS_MASK_STATE_FOLDERS)


def _host(monkeypatch: pytest.MonkeyPatch, *, windows: bool, verdict: str | None) -> None:
    """A host with no sandbox backend, and the Windows mask answering *verdict*."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(sandbox, "detect_backend", lambda **_: "none")
    monkeypatch.setattr(sandbox, "_inside_kirocrew_sandbox", lambda: False)
    monkeypatch.setattr(sandbox, "_allow_unsandboxed_exec", lambda: False)
    monkeypatch.setattr(sandbox_windows, "mask_refusal", lambda mode: verdict)


def test_goose_state_is_crew_s_folder_named_directly_not_through_the_home(tmp_path) -> None:
    """The launcher labels the folder the gateway names, whatever the session home's
    ``data`` link in Low-writable scratch points at by then."""
    home = tmp_path / "home"
    data = home / "AppData" / "Roaming" / "Block" / "goose" / "kirocrew-data"
    data.mkdir(parents=True)
    elsewhere = tmp_path / "user-folder"
    elsewhere.mkdir()
    root = tmp_path / "scratch" / "goose-session-root"
    root.mkdir(parents=True)
    make_dir_link(root / "data", elsewhere)
    recipes = gate.WINDOWS_MASK_STATE_FOLDERS[ACP_BACKEND_GOOSE]
    environ = {"GOOSE_PATH_ROOT": str(root), "KIROCREW_GOOSE_STATE_DIR": str(data)}
    assert launcher.state_folders(recipes, environ, str(home)) == [os.path.realpath(data)]
    assert launcher.state_folders(recipes, {"GOOSE_PATH_ROOT": str(root)}, str(home)) == []


_KEY = "AppData/Roaming/Block/goose/config/secrets.yaml"


def _state_of(backend: str, home: Path) -> list[str]:
    """*backend*'s state folders under *home*."""
    environ = {"USERPROFILE": str(home)}
    if backend == ACP_BACKEND_GOOSE:
        store = home / "AppData" / "Roaming" / "Block" / "goose" / "kirocrew-data"
        store.mkdir(parents=True)
        environ["KIROCREW_GOOSE_STATE_DIR"] = str(store)
    recipes = list(gate.WINDOWS_MASK_STATE_FOLDERS[backend])
    state = launcher.state_folders(recipes, environ, str(home))
    assert state, backend
    return state


def test_an_own_leaf_outside_the_state_folders_is_hidden_by_its_own_plan(tmp_path) -> None:
    assert gate.WINDOWS_MASK_HIDDEN_OWN_LEAVES == {ACP_BACKEND_GOOSE}
    for backend in MASKED:
        home = tmp_path / backend
        state = _state_of(backend, home)
        for leaf in gate.ADAPTER_OWN_CREDENTIAL_LEAVES.get(backend, ()):
            path = os.path.realpath(home.joinpath(*leaf.split("/")))
            in_state = any(launcher.is_under(path, folder) for folder in state)
            assert in_state != (backend in gate.WINDOWS_MASK_HIDDEN_OWN_LEAVES), (backend, leaf)


def _plans(monkeypatch) -> dict:
    seen: dict = {}

    def mask_argv(argv, **options):
        seen[argv[0]] = options
        return ["launcher", *argv], "plan.json"

    monkeypatch.setattr(sandbox_windows, "mask_argv", mask_argv)
    monkeypatch.setattr(launch_mod, "_sandbox_preflight", lambda b, _m: _floor(b))
    for backend in MASKED:
        hidden = (
            goose._goose_preflight(backend, "auto")
            if backend == ACP_BACKEND_GOOSE
            else gate.adapter_hidden_credential_dirs(backend)
        )
        launch_mod._windows_mask_argv(backend, [backend], "auto", hidden, (), (), (), "")
    return seen


def _floor(backend: str) -> tuple:
    return gate.adapter_hidden_credential_dirs(backend)


def test_wrapping_goose_resolves_no_credential_root(monkeypatch, tmp_path) -> None:
    _host(monkeypatch, windows=True, verdict="")
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setattr(sandbox_windows, "mask_argv", lambda argv, **_: (argv, "plan.json"))
    hidden = gate.adapter_hidden_credential_dirs(ACP_BACKEND_GOOSE)

    def stalled(*_args):
        raise AssertionError("the credential roots were resolved after the preflight")

    monkeypatch.setattr(security, "sandbox_credential_targets", stalled)
    launch_mod._windows_mask_argv(ACP_BACKEND_GOOSE, ["goose"], "auto", hidden, (), (), (), "")


def test_goose_s_plan_hides_the_key_in_the_roaming_folder_the_shell_names(
    monkeypatch, tmp_path
) -> None:
    _host(monkeypatch, windows=True, verdict="")
    home, roaming = tmp_path / "home", tmp_path / "redirected" / "Roaming"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.delenv("GOOSE_PATH_ROOT", raising=False)
    monkeypatch.setattr(platform_compat, "windows_known_folder", lambda *_a, **_k: str(roaming))
    key = str(roaming / "Block" / "goose" / "config" / "secrets.yaml")
    assert key not in security.sandbox_credential_targets()
    seen = _plans(monkeypatch)
    assert key in seen[ACP_BACKEND_GOOSE]["hidden"]
    assert key not in seen[ACP_BACKEND_GOOSE]["expose"]


class _Session:
    def __init__(self, agent_env: dict, extra_env: dict, scratch: Path) -> None:
        self._side_read_only = False
        self._scratch_dir = scratch
        self._agent_env = agent_env
        self._extra_env = extra_env

    def _agent_env_for_spawn(self) -> dict:
        return self._agent_env

    async def _prepare_session_mcp(self) -> None:
        return None


@pytest.mark.parametrize("layer", ["agent_env", "extra_env", "both"])
def test_goose_s_plan_hides_the_key_under_a_goose_root_only_the_session_sets(
    monkeypatch, tmp_path, layer
) -> None:
    from kiro_crew.acp.harness.base import SpawnContext

    _host(monkeypatch, windows=True, verdict="")
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("GOOSE_PATH_ROOT", raising=False)
    root = tmp_path / "session-goose"
    key = str(root / "config" / "secrets.yaml")
    monkeypatch.setattr(launch_mod, "_sandbox_preflight", lambda b, _m: _floor(b))

    async def resolved(_backend):
        return "goose", ["goose", "acp"], "goose acp", "goose"

    async def bounded(preflight, backend, mode):
        return preflight(backend, mode)

    monkeypatch.setattr(launch_mod, "resolve_self_served_launch", resolved)
    monkeypatch.setattr(launch_mod, "_run_preflight_bounded", bounded)
    overlay = {"GOOSE_PATH_ROOT": str(root)}
    layers = {
        "agent_env": (overlay, {}),
        "extra_env": ({}, overlay),
        "both": ({"GOOSE_PATH_ROOT": str(tmp_path / "agent-goose")}, overlay),
    }[layer]
    session = _Session(*layers, tmp_path / "scratch")
    built: list[dict] = []

    def build(env, parent):
        built.append(dict(env))
        return parent / "goose-session-root"

    monkeypatch.setattr(goose, "build_session_goose_root", build)
    ctx = SpawnContext.__new__(SpawnContext)
    object.__setattr__(ctx, "session", session)
    object.__setattr__(ctx, "sandbox_mode", "auto")
    adapter = goose.GooseLaunch()
    plan = asyncio.run(adapter.resolve_spawn(ctx))

    async def to_thread(fn, *args):
        return fn(*args)

    spawn_env = {**os.environ, **session._agent_env, **session._extra_env}
    asyncio.run(adapter.prepare_spawn_env(spawn_env, to_thread=to_thread))
    assert [str(goose.goose_config_dir(env) / "secrets.yaml") for env in built] == [key]
    assert key in plan.extra_hidden_dirs
    assert key not in plan.extra_expose_files


@pytest.mark.parametrize("appdata", ["set", "unset", "relative"])
def test_every_masked_plan_hides_goose_s_key_and_none_exposes_it(
    monkeypatch, tmp_path, appdata
) -> None:
    _host(monkeypatch, windows=True, verdict="")
    home, xdg = tmp_path / "home", tmp_path / "xdg"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    keys = {
        str(home.joinpath(*_KEY.split("/"))),
        str(home / ".config" / "goose" / "secrets.yaml"),
        str(xdg / "goose" / "secrets.yaml"),
        str(xdg / "Block" / "goose" / "config" / "secrets.yaml"),
    }
    if appdata == "set":
        root = tmp_path / "appdata"
        monkeypatch.setenv("APPDATA", str(root))
        keys |= {
            str(root / "Block" / "goose" / "config" / "secrets.yaml"),
            str(root / "goose" / "secrets.yaml"),
        }
    elif appdata == "unset":
        monkeypatch.delenv("APPDATA", raising=False)
    else:
        monkeypatch.setenv("APPDATA", "relative-appdata")
    assert keys <= set(security.sandbox_credential_targets())
    seen = _plans(monkeypatch)
    for backend in MASKED:
        assert keys <= set(seen[backend]["hidden"]), backend
        assert not keys & set(seen[backend]["expose"]), backend


@pytest.mark.parametrize("spelling", ["absolute", "relative"])
def test_every_masked_plan_hides_the_key_under_a_custom_goose_root(
    monkeypatch, tmp_path, spelling
) -> None:
    _host(monkeypatch, windows=True, verdict="")
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    root = tmp_path / "custom-goose"
    monkeypatch.setenv("GOOSE_PATH_ROOT", str(root) if spelling == "absolute" else "custom-goose")
    key = str(root / "config" / "secrets.yaml")
    seen = _plans(monkeypatch)
    for backend in MASKED:
        assert (key in seen[backend]["hidden"]) == (spelling == "absolute"), backend
        assert key not in seen[backend]["expose"], backend


def test_the_other_masked_plans_keep_their_own_sign_in_leaves_visible(
    monkeypatch, tmp_path
) -> None:
    _host(monkeypatch, windows=True, verdict="")
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    seen = _plans(monkeypatch)
    codex_auth = str(home / ".codex" / "auth.json")
    assert codex_auth not in seen[ACP_BACKEND_CODEX]["hidden"]
    assert codex_auth in seen[ACP_BACKEND_GOOSE]["hidden"]
