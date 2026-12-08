"""A fork-path ``kirocrew restart`` after an update starts the version now current.

An agent's shell runs ``kirocrew`` through ``<data home>/kirocrew-bin/kirocrew``, a link to
the launcher of the tree its gateway runs, and a remote crew's update runs it through the
launcher the run marker names. After an update promotes a new tree, a ``kirocrew restart``
spawned the detached gateway through that launcher, so the replacement came back on the
superseded tree (the installer's fixed ``crew-venv`` on a first update, a versioned tree on
later ones).
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from conftest import requires_symlinks
from kiro_crew.platform_compat import IS_POSIX
from kiro_crew.testing.ids import UNALLOCATABLE_PID

# The managed venv layout is POSIX-only (cli.sh installs it, and the swap answers
# the launcher unchanged elsewhere), so a Windows host that can make symlinks
# still has nothing here to test.
pytestmark = [
    requires_symlinks,
    pytest.mark.skipif(not IS_POSIX, reason="the managed venv layout is POSIX-only"),
]


def _tree(path: Path, legacy: Path) -> Path:
    (path / "bin").mkdir(parents=True)
    for name in ("kirocrew", "python3"):
        script = path / "bin" / name
        script.write_text("#!/bin/sh\n", encoding="utf-8")
        script.chmod(0o755)
    (path / ".kirocrew-tree").write_text(f"{legacy}\n", encoding="utf-8")
    return path


def _spawned_argv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv0: Path) -> list[str]:
    from kiro_crew.cli_server import _spawn_detached_gateway

    monkeypatch.setattr("kiro_crew.cli_server.config_dir", lambda: tmp_path)
    monkeypatch.setattr(sys, "argv", [str(argv0), "restart"])
    proc = MagicMock(pid=UNALLOCATABLE_PID)
    with patch("kiro_crew.cli_server.subprocess.Popen", return_value=proc) as popen:
        _spawn_detached_gateway()
    # Popen is a stand-in, so no child took the log handle the spawn opened.
    popen.call_args.kwargs["stdout"].close()
    return popen.call_args.args[0]


def _swapped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, running: str) -> dict[str, Path]:
    """A gateway running from the *running* tree, with 0.16.0 promoted behind it."""
    legacy = tmp_path / "crew-venv"
    monkeypatch.setenv("KIROCREW_VENV", str(legacy))
    trees = {
        "installer": _tree(legacy, legacy),
        "old": _tree(tmp_path / "crew-venv-0.15.0", legacy),
        "new": _tree(tmp_path / "crew-venv-0.16.0", legacy),
    }
    (tmp_path / "crew-venv-current").symlink_to(trees["new"])
    monkeypatch.setattr(sys, "executable", str(trees[running] / "bin" / "python3"))
    own = tmp_path / "home" / "kirocrew-bin"
    own.mkdir(parents=True)
    (own / "kirocrew").symlink_to(trees[running] / "bin" / "kirocrew")
    return {**trees, "own": own / "kirocrew"}


def _is_new_tree(argv0: str, trees: dict[str, Path]) -> bool:
    return Path(argv0).resolve() == (trees["new"] / "bin" / "kirocrew").resolve()


@pytest.mark.parametrize("running", ["old", "installer"])
def test_restart_from_the_own_kirocrew_link_starts_the_current_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, running: str
) -> None:
    trees = _swapped(tmp_path, monkeypatch, running=running)
    argv = _spawned_argv(tmp_path, monkeypatch, trees["own"])
    assert _is_new_tree(argv[0], trees)
    assert argv[1:] == ["gateway"]


@pytest.mark.parametrize("running", ["old", "installer"])
def test_restart_from_the_running_trees_own_launcher_starts_the_current_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, running: str
) -> None:
    # The run marker's launcher: the tree is kept (the gateway holds it) and the
    # invocation names that launcher directly.
    trees = _swapped(tmp_path, monkeypatch, running=running)
    argv = _spawned_argv(tmp_path, monkeypatch, trees[running] / "bin" / "kirocrew")
    assert _is_new_tree(argv[0], trees)


def test_a_restart_already_on_the_current_tree_spawns_it_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trees = _swapped(tmp_path, monkeypatch, running="new")
    launcher = trees["new"] / "bin" / "kirocrew"
    assert _spawned_argv(tmp_path, monkeypatch, launcher) == [str(launcher), "gateway"]


def test_a_launcher_outside_any_managed_tree_is_spawned_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _swapped(tmp_path, monkeypatch, running="old")
    plain = tmp_path / "pipx" / "bin" / "kirocrew"
    plain.parent.mkdir(parents=True)
    plain.write_text("#!/bin/sh\n", encoding="utf-8")
    plain.chmod(0o755)
    assert _spawned_argv(tmp_path, monkeypatch, plain) == [str(plain), "gateway"]
