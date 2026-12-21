"""goose behind the Windows harness mask: its state folder and its spared key.

goose's state is Kiro Crew's ``kirocrew-data`` folder, reached through the session
home's ``data`` link, and its ``secrets.yaml`` sits outside it. These tests pin where
the state resolves and that goose's plan, and no other harness's, hides and exposes
that key.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew import platform_compat, sandbox, sandbox_windows
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew import security
from kiro_crew.acp import launch as launch_mod
from kiro_crew.agent_sdk import tool_gate as gate
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX, ACP_BACKEND_GOOSE
from kiro_crew.agent_sdk.host_auth import declaration_for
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


_SPARED = "AppData/Roaming/Block/goose/config/secrets.yaml"
#: Own leaves a masked harness does not read on Windows, so nothing needs to relabel them.
_NOT_READ_ON_WINDOWS = {(ACP_BACKEND_GOOSE, ".config/goose/secrets.yaml")}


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


def test_a_spared_leaf_is_its_harness_s_credential_and_outside_its_state(tmp_path) -> None:
    """Its own launcher labels a spared file readable. Inside a state folder that would
    replace the Low label, and a leaf that is not one of the harness's credential leaves
    would open a file it does not read."""
    for backend, leaves in gate.WINDOWS_MASK_SPARED_LEAVES.items():
        home = tmp_path / backend
        state = _state_of(backend, home)
        for leaf, _variable, _spelling in leaves:
            assert leaf in declaration_for(backend).credential_leaves
            assert leaf not in gate.ADAPTER_OWN_CREDENTIAL_LEAVES.get(backend, ())
            path = os.path.realpath(home.joinpath(*leaf.split("/")))
            assert not any(launcher.is_under(path, folder) for folder in state), leaf


def test_every_own_leaf_of_a_masked_harness_gets_a_readable_label_back(tmp_path) -> None:
    """Another masked session's hide label stays on the floor. A sign-in file in a state
    folder gets the Low label back from its own launcher; any other one must be spared,
    or its harness cannot read it after that session."""
    for backend in MASKED:
        home = tmp_path / backend
        state = _state_of(backend, home)
        spared = {row[0] for row in gate.WINDOWS_MASK_SPARED_LEAVES.get(backend, ())}
        for leaf in gate.ADAPTER_OWN_CREDENTIAL_LEAVES.get(backend, ()):
            path = os.path.realpath(home.joinpath(*leaf.split("/")))
            in_state = any(launcher.is_under(path, folder) for folder in state)
            assert in_state != (leaf in spared) or (backend, leaf) in _NOT_READ_ON_WINDOWS, (
                backend,
                leaf,
            )


def test_a_spared_file_is_hidden_and_exposed_by_its_own_harness_alone(
    monkeypatch, tmp_path
) -> None:
    """goose's plan hides and exposes its key under ``APPDATA``, the one spelling goose
    reads. The floor's copies under the home and under ``XDG_CONFIG_HOME``, which goose
    does not read here, are hidden and not exposed, and every other harness's plan hides the key
    and exposes nothing new."""
    _host(monkeypatch, windows=True, verdict="")
    home, appdata, xdg = tmp_path / "home", tmp_path / "appdata", tmp_path / "xdg"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    under_home = str(home.joinpath(*_SPARED.split("/")))
    under_appdata = str(appdata / "Block" / "goose" / "config" / "secrets.yaml")
    under_xdg = str(xdg / "Block" / "goose" / "config" / "secrets.yaml")
    floor = security.sandbox_credential_targets()
    assert {under_home, under_appdata, under_xdg} <= set(floor)
    assert gate.windows_mask_spared_files(ACP_BACKEND_GOOSE) == (under_appdata,)
    assert gate.windows_mask_spared_files(ACP_BACKEND_CODEX) == ()
    seen: dict = {}

    def mask_argv(argv, **options):
        seen[argv[0]] = options
        return ["launcher", *argv], "plan.json"

    monkeypatch.setattr(sandbox_windows, "mask_argv", mask_argv)
    for backend in MASKED:
        hidden = gate.adapter_hidden_credential_dirs(backend)
        launch_mod._windows_mask_argv(backend, [backend], "auto", hidden, (), (), (), "")
    goose = seen[ACP_BACKEND_GOOSE]
    assert {under_home, under_xdg} <= set(goose["hidden"])
    unread = {
        str(home / ".config" / "goose" / "secrets.yaml"),
        str(xdg / "goose" / "secrets.yaml"),
        str(appdata / "goose" / "secrets.yaml"),
    }
    assert unread <= set(floor)
    assert unread <= set(goose["hidden"])
    assert not unread & set(goose["expose"])
    assert under_appdata in goose["hidden"] and under_appdata in goose["expose"]
    assert under_home not in goose["expose"] and under_xdg not in goose["expose"]
    for backend in MASKED:
        if backend != ACP_BACKEND_GOOSE:
            assert {under_home, under_appdata} <= set(seen[backend]["hidden"]), backend
            assert under_home not in seen[backend]["expose"], backend


@pytest.mark.parametrize("appdata", ["unset", "default", "relative"])
def test_the_spared_key_is_the_one_spelling_goose_reads(monkeypatch, tmp_path, appdata) -> None:
    """goose reads ``APPDATA`` when it is set and the roaming folder under the home when
    it is not. A relative ``APPDATA`` is a spelling the floor does not anchor, so
    nothing is exposed for it."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    under_home = str(home.joinpath(*_SPARED.split("/")))
    if appdata == "unset":
        monkeypatch.delenv("APPDATA", raising=False)
    elif appdata == "default":
        monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    else:
        monkeypatch.setenv("APPDATA", "relative-appdata")
    expected = () if appdata == "relative" else (under_home,)
    assert gate.windows_mask_spared_files(ACP_BACKEND_GOOSE) == expected


def test_goose_s_own_leaf_stays_hidden_when_nothing_is_spared(monkeypatch, tmp_path) -> None:
    """With a relative ``APPDATA`` nothing is exposed, and the copies of goose's
    POSIX leaf are still on its hide list."""
    _host(monkeypatch, windows=True, verdict="")
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", "relative-appdata")
    seen: dict = {}

    def mask_argv(argv, **options):
        seen.update(options)
        return ["launcher", *argv], "plan.json"

    monkeypatch.setattr(sandbox_windows, "mask_argv", mask_argv)
    hidden = gate.adapter_hidden_credential_dirs(ACP_BACKEND_GOOSE)
    launch_mod._windows_mask_argv(ACP_BACKEND_GOOSE, ["goose"], "auto", hidden, (), (), (), "")
    assert gate.windows_mask_spared_files(ACP_BACKEND_GOOSE) == ()
    assert str(home / ".config" / "goose" / "secrets.yaml") in seen["hidden"]
