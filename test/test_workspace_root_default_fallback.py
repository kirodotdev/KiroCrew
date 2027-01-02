"""A default workspace root that cannot be created does not stop the start.

With no ``KIROCREW_WORKSPACE`` and no saved ``workspace_dir`` nobody chose a root,
so a default that cannot be made (``~/workplace`` a link to a volume that is
gone, a file in the way, no permission, a read-only filesystem) is replaced by
``<data home>-workspace`` with one warning. The switch holds for the process, so
every caller sees one root. A root someone chose keeps its error. Nothing is
saved, so the next start uses the default again once it can be made.
"""

from __future__ import annotations

import errno
import logging
import os
import sys
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew.config import loader, loader_locations

_LOGGER = "kiro_crew.config.loader"


@pytest.fixture
def no_choice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No override and no saved path; the data home is ``<tmp>/home``. Returns it."""
    monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(loader, "config_dir", lambda: home)
    monkeypatch.setattr(loader, "_workspace_dir_file", lambda: home / "workspace_dir")
    monkeypatch.setattr(loader_locations, "_fallen_back", None)
    return home


def _fallback(home: Path) -> Path:
    return Path(os.path.realpath(home.with_name(f"{home.name}-workspace")))


def _dead_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the default base at a link to a volume that is not there; return the link."""
    link = tmp_path / "workplace"
    link.symlink_to(tmp_path / "gone", target_is_directory=True)
    monkeypatch.setattr(loader, "_default_workspace_base", lambda: link)
    return link


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if r.name == _LOGGER and r.levelno == logging.WARNING
    ]


@requires_symlinks
def test_a_dead_home_workplace_link_falls_back_on_this_platform(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_choice: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The reported case, through the real ``_default_workspace_base()`` of this OS.

    On macOS that is ``~/workplace`` whenever ``/Volumes/workplace`` is missing,
    which is exactly when a link into that volume is dead.
    """
    # The volume is gone in the reported case, whatever this host has mounted.
    real_is_dir = Path.is_dir
    monkeypatch.setattr(
        Path,
        "is_dir",
        lambda self, *a, **k: False if str(self) == "/Volumes/workplace" else real_is_dir(self),
    )
    user_home = tmp_path / "user"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("USERPROFILE", str(user_home))
    (user_home / "workplace").symlink_to(
        tmp_path / "gone-volume" / "workplace", target_is_directory=True
    )

    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        root = loader.workspace_root()

    assert root == _fallback(no_choice)
    assert root.is_dir()
    assert not os.path.lexists(tmp_path / "gone-volume")
    [line] = _warnings(caplog)
    assert str(user_home / "workplace" / loader._WORKSPACE_DIR_NAME) in line
    assert str(root) in line
    assert not (no_choice / "workspace_dir").exists()


def test_a_default_that_cannot_even_be_chosen_falls_back(
    monkeypatch: pytest.MonkeyPatch, no_choice: Path
) -> None:
    """The macOS probe of ``/Volumes/workplace`` raises when ``/Volumes`` cannot be searched."""

    def probe() -> Path:
        raise PermissionError(errno.EACCES, "Permission denied", "/Volumes/workplace")

    monkeypatch.setattr(loader, "_default_workspace_base", probe)

    with pytest.raises(PermissionError):
        loader.workspace_root(create=False)
    assert not os.path.lexists(_fallback(no_choice))
    assert loader.workspace_root() == _fallback(no_choice)


def test_an_override_home_runs_file_is_named_when_the_default_cannot_be_chosen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task runner's registry name probes the default base again; it must not raise."""
    from kiro_crew.config import paths
    from kiro_crew.taskrunner_parts.run_registry import _home_runs_file

    def probe() -> Path:
        raise PermissionError(errno.EACCES, "Permission denied", "/Volumes/workplace")

    monkeypatch.setattr(paths, "_default_workspace_base", probe)
    user_home = tmp_path / "user"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("USERPROFILE", str(user_home))
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "override-home"))
    work_dir = tmp_path / "override-home-workspace" / "taskrunner_main"

    assert _home_runs_file(work_dir, "runs.json") == "runs.json"
    shared = user_home / "workplace" / loader._WORKSPACE_DIR_NAME / "taskrunner_main"
    assert _home_runs_file(shared, "runs.json") != "runs.json"


def test_a_file_in_the_way_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_choice: Path
) -> None:
    blocker = tmp_path / "workplace"
    blocker.write_text("")
    monkeypatch.setattr(loader, "_default_workspace_base", lambda: blocker)

    assert loader.workspace_root() == _fallback(no_choice)
    assert blocker.is_file()


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX modes and a user that they bind",
)
def test_a_default_with_no_permission_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_choice: Path
) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    try:
        monkeypatch.setattr(loader, "_default_workspace_base", lambda: locked / "workplace")
        assert loader.workspace_root() == _fallback(no_choice)
    finally:
        locked.chmod(0o755)


def test_a_read_only_default_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_choice: Path
) -> None:
    base = tmp_path / "read-only-volume"
    monkeypatch.setattr(loader, "_default_workspace_base", lambda: base)
    real_mkdir = Path.mkdir

    def mkdir(self: Path, *args: object, **kwargs: object) -> None:
        if self.is_relative_to(base):
            raise OSError(errno.EROFS, "Read-only file system", str(self))
        real_mkdir(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "mkdir", mkdir)

    assert loader.workspace_root() == _fallback(no_choice)


@requires_symlinks
def test_the_switch_holds_for_the_process_and_logs_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_choice: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A volume that mounts later does not move the root under running sessions.

    ``create=False`` callers (run-directory matching, subagent continuation) see the
    same root as the callers that created the folders. The next start, which has no
    switch yet, uses the default again: nothing was saved.
    """
    link = _dead_default(tmp_path, monkeypatch)

    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        assert loader.workspace_root() == _fallback(no_choice)
        (tmp_path / "gone").mkdir()
        assert loader.workspace_root() == _fallback(no_choice)
        assert loader.workspace_root(create=False) == _fallback(no_choice)
    assert len(_warnings(caplog)) == 1
    assert not (no_choice / "workspace_dir").exists()

    # The next start is a new process whose launcher never saw the switch.
    monkeypatch.setattr(loader_locations, "_fallen_back", None)
    monkeypatch.delenv("KIROCREW_WORKSPACE")
    assert loader.workspace_root() == Path(os.path.realpath(link / loader._WORKSPACE_DIR_NAME))


@requires_symlinks
def test_a_child_started_after_the_volume_mounts_uses_the_same_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_choice: Path
) -> None:
    """An MCP backend started after the mount writes to the same outbox as its gateway.

    The child has no switch of its own; it inherits the root through the environment.
    """
    _dead_default(tmp_path, monkeypatch)
    root = loader.workspace_root()
    assert os.environ["KIROCREW_WORKSPACE"] == str(root)
    assert os.environ[loader.WORKSPACE_FALLBACK_ENV] == "1"

    (tmp_path / "gone").mkdir()
    monkeypatch.setattr(loader_locations, "_fallen_back", None)

    assert loader.workspace_root() == root
    assert loader.outbox_dir().parent == root


@requires_symlinks
def test_the_switch_holds_when_the_default_path_itself_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_choice: Path
) -> None:
    """On macOS the default moves to ``/Volumes/workplace`` once that volume mounts.

    The switch is one value for the process, not one per default path, so the
    mounted volume's own default does not take over mid-process either.
    """
    _dead_default(tmp_path, monkeypatch)
    assert loader.workspace_root() == _fallback(no_choice)

    volume = tmp_path / "Volumes" / "workplace"
    volume.mkdir(parents=True)
    monkeypatch.setattr(loader, "_default_workspace_base", lambda: volume)

    assert loader.workspace_root() == _fallback(no_choice)
    assert loader.workspace_root(create=False) == _fallback(no_choice)
    assert not (volume / loader._WORKSPACE_DIR_NAME).exists()


@requires_symlinks
def test_an_in_app_restart_does_not_inherit_the_fallback_as_a_choice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_choice: Path
) -> None:
    """The exec successor reads a root saved since, and waits for one not mounted yet."""
    from kiro_crew import platform_compat_runtime as runtime

    _dead_default(tmp_path, monkeypatch)
    root = loader.workspace_root()
    assert os.environ["KIROCREW_WORKSPACE"] == str(root)

    # An exec that fails keeps this image on its fallback.
    dropped = runtime._drop_workspace_fallback_for_successor()
    assert "KIROCREW_WORKSPACE" not in os.environ
    assert loader.WORKSPACE_FALLBACK_ENV not in os.environ
    runtime._restore_workspace_fallback(dropped)
    assert os.environ["KIROCREW_WORKSPACE"] == str(root)
    assert os.environ[loader.WORKSPACE_FALLBACK_ENV] == "1"

    # `kirocrew setup` saved a root on a volume that is not mounted yet.
    volume = tmp_path / "saved-volume"
    saved_link = tmp_path / "saved"
    saved_link.symlink_to(volume, target_is_directory=True)
    (no_choice / "workspace_dir").write_text(f"{saved_link / 'ws'}\n", encoding="utf-8")
    runtime._drop_workspace_fallback_for_successor()
    monkeypatch.setattr(loader_locations, "_fallen_back", None)  # the successor image

    assert loader.pending_saved_workspace_root() == saved_link / "ws"
    volume.mkdir()
    assert loader.workspace_root() == Path(os.path.realpath(saved_link / "ws"))


def test_a_gateway_started_from_an_agent_shell_drops_the_inherited_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_choice: Path
) -> None:
    """`kirocrew restart` run in a shell the fallen-back gateway started."""
    fallback = no_choice.with_name(f"{no_choice.name}-workspace")
    fallback.mkdir()
    marker = loader.WORKSPACE_FALLBACK_ENV
    env = {"KIROCREW_WORKSPACE": str(fallback), marker: "1", "PATH": "/bin"}

    assert loader.env_without_workspace_fallback(env) == {"PATH": "/bin"}
    chosen = {"KIROCREW_WORKSPACE": str(tmp_path / "chosen"), marker: "1"}
    assert loader.env_without_workspace_fallback(chosen) == {
        "KIROCREW_WORKSPACE": str(tmp_path / "chosen")
    }
    # The person set the same folder the warning names: no marker, so it is kept.
    same = {"KIROCREW_WORKSPACE": str(fallback)}
    assert loader.env_without_workspace_fallback(same) == same


def test_a_value_that_is_not_the_export_survives_an_in_app_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_choice: Path
) -> None:
    from kiro_crew import platform_compat_runtime as runtime

    monkeypatch.setattr(loader_locations, "_fallen_back", tmp_path / "fallback")
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "other"))

    assert runtime._drop_workspace_fallback_for_successor() is None
    assert os.environ["KIROCREW_WORKSPACE"] == str(tmp_path / "other")


def test_a_workspace_the_person_set_survives_an_in_app_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import platform_compat_runtime as runtime

    monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "chosen"))
    monkeypatch.setattr(loader_locations, "_fallen_back", None)

    assert runtime._drop_workspace_fallback_for_successor() is None
    assert os.environ["KIROCREW_WORKSPACE"] == str(tmp_path / "chosen")


@requires_symlinks
def test_the_fallback_is_outside_the_data_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Session folders there keep their project resources (the essential-context guard)."""
    from kiro_crew.member_essential_context import _refuse_managed_source

    monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    user_home = tmp_path / "user"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("USERPROFILE", str(user_home))
    home = tmp_path / "crew-home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(loader_locations, "_fallen_back", None)
    _dead_default(tmp_path, monkeypatch)

    root = loader.workspace_root()

    assert root == _fallback(home)
    assert not root.is_relative_to(home.resolve())
    _refuse_managed_source(root / "cli_chat")


@requires_symlinks
def test_a_fallback_that_fails_too_names_both_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_choice: Path
) -> None:
    link = _dead_default(tmp_path, monkeypatch)
    blocker = no_choice.with_name(f"{no_choice.name}-workspace")
    blocker.write_text("")

    with pytest.raises(NotADirectoryError) as caught:
        loader.workspace_root()

    assert str(link / loader._WORKSPACE_DIR_NAME) in str(caught.value)
    assert str(blocker) in str(caught.value)
    assert caught.value.filename == str(link)


@requires_symlinks
def test_an_override_that_cannot_be_made_keeps_its_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_choice: Path
) -> None:
    link = tmp_path / "workplace"
    link.symlink_to(tmp_path / "gone", target_is_directory=True)
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(link / "ws"))

    with pytest.raises(NotADirectoryError):
        loader.workspace_root()
    assert not os.path.lexists(_fallback(no_choice))


@requires_symlinks
def test_a_saved_root_and_a_default_that_both_fail_keep_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_choice: Path
) -> None:
    link = _dead_default(tmp_path, monkeypatch)
    (no_choice / "workspace_dir").write_text(f"{link / 'ws'}\n", encoding="utf-8")

    with pytest.raises(NotADirectoryError):
        loader.workspace_root()
    assert not os.path.lexists(_fallback(no_choice))


@requires_symlinks
def test_a_read_only_caller_never_starts_the_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_choice: Path
) -> None:
    """``create=False`` (the doctor) reports the default and creates nothing."""
    link = _dead_default(tmp_path, monkeypatch)

    root = loader.workspace_root(create=False)

    assert root == Path(os.path.realpath(link / loader._WORKSPACE_DIR_NAME))
    assert not os.path.lexists(_fallback(no_choice))
