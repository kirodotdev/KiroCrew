"""Creating a workspace from a copied folder whose entry changes after its screen.

The copy screens each entry by name and then copied it by name, so an entry replaced
by a link between the two was copied as the link target's bytes. The copy now opens
each file without following a link, judges the file it opened, and copies from that
descriptor; an entry it refuses fails the whole create. Every other copy gives the
tree ``copy2`` gave.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import unittest.mock
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from body_stream_helpers import BodyStreamPayload
from dashboard_owner_helpers import NoConfiguredOwner

from conftest import requires_symlinks
from kiro_crew import cli_commands  # noqa: F401
from kiro_crew.cli import main
from kiro_crew.config.loader import KiroCrewConfig, WorkspaceConfig
from kiro_crew.dashboard.handlers import api_workspaces_create

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Windows keeps copy2 (no pinned walk)")

_MARKER = "FAKE-KEY-MARKER-0042"
_CONFIG = {
    "workspaces": {"default": {"dir": "workspace"}, "staging": {"dir": "workspace-staging"}},
    "default_workspace": "default",
    "agents": {
        "default": {"kiro_agent": "kirocrew", "workspace": "default", "memory_store": "default"}
    },
    "default_agent": "default",
    "memory_stores": {"default": {}},
}


@pytest.fixture(autouse=True)
def _mock_sel():
    with unittest.mock.patch("kiro_crew.sel.sel"):
        yield


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """A data home with a source workspace, a decoy outside it, and a config naming both."""
    src = tmp_path / "workspace-staging"
    (src / "sub").mkdir(parents=True)
    (src / "notes.md").write_text("notes\n", encoding="utf-8")
    (src / "sub" / "data.txt").write_text("data\n", encoding="utf-8")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "data.txt").write_text(_MARKER, encoding="utf-8")
    (tmp_path / "config.json").write_text(json.dumps(_CONFIG), encoding="utf-8")
    return tmp_path


def _gate(monkeypatch: pytest.MonkeyPatch, gate) -> None:
    """Install *gate* as the sensitive-path check of both creates, each through its facade."""
    monkeypatch.setattr("kiro_crew.cli_commands.is_sensitive_path", gate)
    monkeypatch.setattr("kiro_crew.dashboard.handlers.files.is_sensitive_path", gate)


def _swap_after_verdict(monkeypatch: pytest.MonkeyPatch, victim: Path, target: Path) -> list[str]:
    """Replace *victim* with a link to *target* right after the screen passes its name."""
    fired: list[str] = []

    def gate(path: str, *args: object, **kwargs: object) -> bool:
        if Path(path).name == victim.name and not fired:
            fired.append(path)
            if victim.is_dir():
                shutil.rmtree(victim)
            else:
                victim.unlink()
            os.symlink(target, victim)
        return False

    _gate(monkeypatch, gate)
    return fired


def _create_with_cli(home: Path) -> str:
    argv = ["kirocrew", "workspace", "create", "--name", "copied", "--copy-from", "staging"]
    with (
        unittest.mock.patch(
            "kiro_crew.config.loader.config_path", return_value=home / "config.json"
        ),
        unittest.mock.patch("kiro_crew.config.loader.config_dir", return_value=home),
        unittest.mock.patch("kiro_crew.cli_commands.config_dir", return_value=home),
        unittest.mock.patch("sys.argv", argv),
    ):
        try:
            main()
        except SystemExit as exc:
            return f"exit {exc.code}"
    return "returned"


async def _create_with_dashboard(home: Path) -> int:
    raw = json.dumps({"name": "copied", "copy_from": "staging"}).encode()
    app = web.Application()
    app["state"] = NoConfiguredOwner()
    request = make_mocked_request(
        "POST",
        "/api/workspaces",
        match_info={},
        headers={"Content-Length": str(len(raw)), "Content-Type": "application/json"},
        payload=BodyStreamPayload(raw),
        app=app,
    )
    request["user"] = "local-app"
    request["app"] = ""
    cfg = KiroCrewConfig(
        workspaces={
            "default": WorkspaceConfig(dir="workspace"),
            "staging": WorkspaceConfig(dir="workspace-staging"),
        },
        default_workspace="default",
        agents={},
    )
    with (
        unittest.mock.patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=cfg),
        unittest.mock.patch("kiro_crew.config.loader.config_dir", return_value=home),
        unittest.mock.patch("kiro_crew.dashboard.handlers.files.data_home", return_value=home),
    ):
        return (await api_workspaces_create(request)).status


def _nothing_was_made(home: Path) -> None:
    """No destination, no staging folder, and the workspace list as it was."""
    assert not os.path.lexists(home / "workspace-copied")
    assert [p.name for p in home.iterdir() if ".staging-" in p.name] == []
    assert json.loads((home / "config.json").read_text(encoding="utf-8")) == _CONFIG


def _swaps(home: Path) -> dict[str, tuple[Path, Path]]:
    src = home / "workspace-staging"
    return {
        # A file replaced by a link to a file outside the source.
        "file": (src / "notes.md", home / "outside" / "data.txt"),
        # A folder replaced by a link: its files are then reached through the link.
        "folder": (src / "sub", home / "outside"),
    }


@requires_symlinks
class TestEntrySwappedForALinkAfterItsScreen:
    @pytest.mark.parametrize("what", ["file", "folder"])
    def test_cli_refuses_the_create_and_names_the_entry(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, capsys, what: str
    ) -> None:
        victim, target = _swaps(home)[what]
        fired = _swap_after_verdict(monkeypatch, victim, target)
        assert _create_with_cli(home) == "exit 1"
        assert fired, "the swap never ran, so nothing was judged"
        err = capsys.readouterr().err
        entry = "notes.md" if what == "file" else os.path.join("sub", "data.txt")
        assert f"refused to copy '{entry}'" in err and "nothing was copied" in err
        # The link's target is never printed.
        assert "outside" not in err
        _nothing_was_made(home)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("what", ["file", "folder"])
    async def test_dashboard_fails_the_create_and_installs_nothing(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, what: str
    ) -> None:
        victim, target = _swaps(home)[what]
        fired = _swap_after_verdict(monkeypatch, victim, target)
        with pytest.raises(shutil.Error) as failed:
            await _create_with_dashboard(home)
        assert fired, "the swap never ran, so nothing was judged"
        entry = "notes.md" if what == "file" else os.path.join("sub", "data.txt")
        assert f"refusing to copy {entry!r}" in str(failed.value)
        assert str(home / "outside") not in str(failed.value)
        _nothing_was_made(home)


class TestEntryWhoseOpenedPathIsSensitive:
    """The screen passed the name; the file the copy opened is judged again."""

    @staticmethod
    def _sensitive_on_second_look(monkeypatch: pytest.MonkeyPatch) -> None:
        seen: list[str] = []

        def gate(path: str, *args: object, **kwargs: object) -> bool:
            if Path(path).name != "notes.md":
                return False
            seen.append(path)
            return len(seen) > 1

        _gate(monkeypatch, gate)

    def test_cli_refuses_the_create(self, home: Path, monkeypatch, capsys) -> None:
        self._sensitive_on_second_look(monkeypatch)
        assert _create_with_cli(home) == "exit 1"
        assert "refused to copy 'notes.md'" in capsys.readouterr().err
        _nothing_was_made(home)

    @pytest.mark.asyncio
    async def test_dashboard_fails_the_create(self, home: Path, monkeypatch) -> None:
        self._sensitive_on_second_look(monkeypatch)
        with pytest.raises(shutil.Error, match="refusing to copy 'notes.md'"):
            await _create_with_dashboard(home)
        _nothing_was_made(home)


class TestCopiesThatWorkedStillWork:
    def test_cli_and_dashboard_copy_an_unchanged_folder(self, home: Path) -> None:
        assert _create_with_cli(home) == "returned"
        copied = home / "workspace-copied"
        assert (copied / "notes.md").read_text(encoding="utf-8") == "notes\n"
        assert (copied / "sub" / "data.txt").read_text(encoding="utf-8") == "data\n"

    @pytest.mark.asyncio
    async def test_dashboard_copies_an_unchanged_folder(self, home: Path) -> None:
        assert await _create_with_dashboard(home) == 200
        assert (home / "workspace-copied" / "sub" / "data.txt").read_text() == "data\n"

    def test_cli_goes_on_empty_past_a_named_pipe_as_before(self, home: Path, capsys) -> None:
        # copy2 refuses a named pipe too: the copy fails, the create goes on empty.
        os.mkfifo(home / "workspace-staging" / "pipe")
        assert _create_with_cli(home) == "returned"
        err = capsys.readouterr().err
        assert "nothing was copied" in err and "refused to copy" not in err
        assert list((home / "workspace-copied").iterdir()) == []

    def test_without_a_pinned_walk_the_copy_is_copy2(self, tmp_path: Path) -> None:
        from kiro_crew.cli_commands_workspace import _workspace_copy_function

        with unittest.mock.patch("kiro_crew.pinned_fs.supports_pinned_walk", return_value=False):
            assert _workspace_copy_function(tmp_path, lambda _p: False, []) is shutil.copy2


def _entry_facts(root: Path) -> dict[str, tuple]:
    """What ``copy2`` carries for every entry under *root*, keyed by relative path."""
    facts: dict[str, tuple] = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        rel = path.relative_to(root).as_posix()
        if stat.S_ISLNK(info.st_mode):
            facts[rel] = ("link", os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            facts[rel] = ("dir", stat.S_IMODE(info.st_mode), info.st_mtime_ns)
        else:
            xattrs = (
                {name: os.getxattr(path, name) for name in os.listxattr(path)}
                if hasattr(os, "listxattr")
                else {}
            )
            facts[rel] = (
                "file",
                path.read_bytes(),
                stat.S_IMODE(info.st_mode),
                info.st_mtime_ns,
                info.st_nlink,
                xattrs,
            )
    return facts


@requires_symlinks
def test_the_copied_tree_is_the_tree_copy2_made(tmp_path: Path) -> None:
    from kiro_crew.cli_commands_workspace import _workspace_copy_function

    src = tmp_path / "src"
    (src / "deep" / "er").mkdir(parents=True)
    (src / "empty").mkdir()
    (src / "plain.txt").write_text("plain\n", encoding="utf-8")
    (src / "run.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    os.chmod(src / "run.sh", 0o750)
    (src / "readonly.txt").write_text("ro\n", encoding="utf-8")
    os.chmod(src / "readonly.txt", 0o440)
    (src / "deep" / "er" / "blob.bin").write_bytes(os.urandom(200_000))
    (src / "zero").write_bytes(b"")
    # A hardlink inside the folder, and one to a file outside it.
    os.link(src / "plain.txt", src / "deep" / "twin.txt")
    (tmp_path / "elsewhere.txt").write_text("elsewhere\n", encoding="utf-8")
    os.link(tmp_path / "elsewhere.txt", src / "linked-in.txt")
    os.symlink("plain.txt", src / "to-plain")
    os.symlink("missing", src / "dangling")
    os.symlink("deep", src / "to-deep")
    try:
        os.setxattr(src / "plain.txt", "user.kc_test", b"tagged")
    except (AttributeError, OSError):
        pass  # no user xattrs on this filesystem or platform
    for index, path in enumerate(sorted(src.rglob("*"))):
        if not path.is_symlink():
            os.utime(
                path, ns=(1_600_000_000_123_456_789 + index, 1_500_000_000_987_654_321 + index)
            )

    refused: list[str] = []
    shutil.copytree(src, tmp_path / "by-copy2", symlinks=True)
    shutil.copytree(
        src,
        tmp_path / "by-descriptor",
        symlinks=True,
        copy_function=_workspace_copy_function(src, lambda _p: False, refused),
    )
    assert refused == []
    # Access times first, before anything below reads a file: a read can move one.
    for path in src.rglob("*"):
        if path.is_file() and not path.is_symlink():
            copied = tmp_path / "by-descriptor" / path.relative_to(src)
            assert copied.stat().st_atime_ns == path.stat().st_atime_ns, path
    assert _entry_facts(tmp_path / "by-descriptor") == _entry_facts(tmp_path / "by-copy2")
