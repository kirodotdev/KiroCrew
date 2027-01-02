"""The desktop app's cookie jar is fenced on every platform layout.

The desktop app keeps the dashboard session cookie (``mc_token_<port>``) in Chromium's
``Network`` folder under its ``userData``, named after the npm package name of each
channel. The read gate, the credential mask of an enforced harness's child and every OS
sandbox tier cover that folder, and the cookie store directly in a Linux or macOS
``userData``, where Chromium has it until the app's launch moves it; the sibling ``logs``
folder stays readable. Where the real app puts the store is checked by
``website/electron/test/real-electron/network-folder.test.js``.
"""

from __future__ import annotations

import errno
import os
import threading
from pathlib import Path
from typing import Any

import pytest
from sandbox_governance_mask_helpers import _no_host_ssh_probe  # noqa: F401
from sandbox_governance_mask_helpers import _POSIX_ONLY

from kiro_crew import cli_desktop, sandbox, sandbox_plan, sandbox_run_later
from kiro_crew.acp_backends import ACP_BACKEND_CODEX
from kiro_crew.agent_sdk.tool_gate import adapter_hidden_credential_dirs
from kiro_crew.crew_packaging.pipeline.sensitive import _looks_sensitive_standalone
from kiro_crew.security import is_sensitive_path, paths_lists

_PARENTS = (
    (".config",),
    ("Library", "Application Support"),
    ("AppData", "Roaming"),
)


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A throwaway home (``USERPROFILE`` too, for Windows)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


def test_the_fenced_names_are_the_desktop_package_names() -> None:
    assert paths_lists._DESKTOP_PACKAGE_NAMES == cli_desktop.PACKAGE_NAMES


@pytest.mark.parametrize("parent", _PARENTS, ids=lambda p: "/".join(p))
@pytest.mark.parametrize("name", cli_desktop.PACKAGE_NAMES)
def test_the_desktop_cookie_jar_is_fenced(home: Path, parent: tuple[str, ...], name: str) -> None:
    user_data = home.joinpath(*parent, name)
    network = user_data / "Network"
    windows = parent[0] == "AppData"
    in_profile = () if windows else (user_data / "Cookies", user_data / "Cookies-journal")
    for target in (network, network / "Cookies", network / "Cookies-journal", *in_profile):
        assert is_sensitive_path(str(target)) is True, target
        assert windows or _looks_sensitive_standalone(target.as_posix()), target
    assert is_sensitive_path(str(user_data / "logs" / "main.log")) is False
    hidden = set(adapter_hidden_credential_dirs(ACP_BACKEND_CODEX))
    assert {str(network), *map(str, in_profile)} <= hidden


@_POSIX_ONLY
@pytest.mark.parametrize("mode", ("standard", "cc", "strict"))
def test_every_sandbox_tier_hides_the_desktop_cookie_jar(mode: str) -> None:
    """A spawned command cannot read the jar, nor, on macOS, rename it or a file in it out."""
    home = os.path.expanduser("~")
    masked = set(sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, mode).sensitive_dirs)
    profile = sandbox._build_seatbelt_profile(mode)
    for rel in paths_lists._DESKTOP_COOKIE_DIRS + paths_lists._DESKTOP_PROFILE_COOKIE_FILES:
        target = os.path.join(home, rel)
        assert target in masked, target
        for operation in ("file-read*", "file-write*", "file-link"):
            for shape in ("subpath", "literal"):
                assert f'(deny {operation} ({shape} "{target}"))' in profile, target
    for parent in paths_lists._DESKTOP_USER_DATA_PARENTS:
        for name in cli_desktop.PACKAGE_NAMES:
            user_data = os.path.join(home, f"{parent}/{name}")
            logs = os.path.join(user_data, "logs")
            assert not any(logs == d or logs.startswith(d + os.sep) for d in masked), logs
            assert f'"{logs}"' not in profile, logs
            assert f'(deny file-write* (subpath "{user_data}"))' not in profile, user_data


@_POSIX_ONLY
def test_a_linux_spawn_creates_the_absent_cookie_jar_folders_it_masks(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session started before the app's first launch has a folder there to mask, and
    a command cannot rename the folder holding it to carry the mask away."""
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setattr(sandbox_run_later, "_DEFAULT_RUN_LATER_HOME", home)
    monkeypatch.setattr(sandbox, "config_dir", lambda: crew)
    try:
        sandbox.namespace_argv(["/bin/true"], "standard")
    except Exception:  # noqa: BLE001 - only what the spawn creates before it plans is under test
        pass
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, "standard")
    masked, pinned = set(plan.sensitive_dirs), set(plan.runtime_ancestor_guards)
    for name in cli_desktop.PACKAGE_NAMES:
        user_data = home / ".config" / name
        for folder in (user_data, user_data / "Network"):
            assert folder.is_dir() and (folder.stat().st_mode & 0o777) == 0o700, folder
        assert str(user_data / "Network") in masked
        assert str(user_data) in pinned, user_data
        assert not (user_data / "logs").exists()
    assert not (home / "Library").exists() and not (home / "AppData").exists()


@_POSIX_ONLY
def test_a_linux_spawn_creates_no_cookie_jar_folder_through_a_config_link_out_of_the_home(
    home: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``~/.config`` linked to a tree outside the home gets no desktop folders there."""
    shared = tmp_path_factory.mktemp("shared-config")
    (home / ".config").symlink_to(shared)
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setattr(sandbox_run_later, "_DEFAULT_RUN_LATER_HOME", home)
    monkeypatch.setattr(sandbox, "config_dir", lambda: crew)
    try:
        sandbox.namespace_argv(["/bin/true"], "standard")
    except Exception:  # noqa: BLE001 - only what the spawn creates before it plans is under test
        pass
    for name in cli_desktop.PACKAGE_NAMES:
        assert not (shared / name).exists(), name


class _MkdirWhereAnotherSpawnMakesTheProfileFirst:
    """``os.mkdir``: each desktop profile folder of *home* appears just before this
    test's own thread makes it, as when a second spawn wins the race. Every other
    call goes straight to the real ``os.mkdir``."""

    def __init__(self, home: Path) -> None:
        self.raced: list[str] = []
        self._mkdir = os.mkdir
        self._thread = threading.get_ident()
        self._profiles = {str(home / ".config" / name) for name in cli_desktop.PACKAGE_NAMES}

    def __call__(self, path: Any, mode: int = 0o777, *args: Any, **kwargs: Any) -> None:
        name = os.fspath(path)
        if threading.get_ident() == self._thread and name in self._profiles:
            if name not in self.raced:
                self.raced.append(name)
                self._mkdir(path, mode)
                raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), name)
        self._mkdir(path, mode, *args, **kwargs)


@_POSIX_ONLY
def test_a_linux_spawn_finishes_a_cookie_jar_folder_chain_another_spawn_started(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Losing the race for a profile folder still leaves a ``Network`` folder to mask."""
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setattr(sandbox_run_later, "_DEFAULT_RUN_LATER_HOME", home)
    monkeypatch.setattr(sandbox, "config_dir", lambda: crew)
    racing_mkdir = _MkdirWhereAnotherSpawnMakesTheProfileFirst(home)
    monkeypatch.setattr(os, "mkdir", racing_mkdir)
    try:
        sandbox.namespace_argv(["/bin/true"], "standard")
    except Exception:  # noqa: BLE001 - only what the spawn creates before it plans is under test
        pass
    masked = set(sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, "standard").sensitive_dirs)
    profiles = [home / ".config" / name for name in cli_desktop.PACKAGE_NAMES]
    assert racing_mkdir.raced == [str(p) for p in profiles]
    for network in (p / "Network" for p in profiles):
        assert network.is_dir() and (network.stat().st_mode & 0o777) == 0o700, network
        assert str(network) in masked
