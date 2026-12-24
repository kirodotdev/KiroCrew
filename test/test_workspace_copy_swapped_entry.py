"""Creating a workspace from a copied folder whose entry changes after its screen.

The copy opens each file without following a link, judges the file it opened and copies
from that descriptor; a refused entry fails the create. Other copies match ``copy2``.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import unittest.mock
from pathlib import Path

import pytest
from test_workspace_copy_looping_link import (
    _create_with_cli,
    _create_with_dashboard,
    _no_staging_left,
    _source,
)

from conftest import requires_symlinks

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Windows keeps copy2 (no pinned walk)")


@pytest.fixture(autouse=True)
def _mock_sel():
    with unittest.mock.patch("kiro_crew.sel.sel"):
        yield


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> unittest.mock.MagicMock:
    """The security event log both creates write to."""
    log = unittest.mock.MagicMock()
    monkeypatch.setattr("kiro_crew.cli_commands.sel", lambda: log)
    monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: log)
    return log.log_api_access


def _denied(audit: unittest.mock.MagicMock, refused: str) -> None:
    event = audit.call_args.kwargs
    assert event["outcome"] == "denied" and event["error"].startswith(f"copy refused: {refused}")
    assert "outside" not in event["error"] and "names-only" not in event["error"]


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """A data home with a source workspace and two folders outside it."""
    _source(tmp_path)
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "data.txt").write_text("FAKE-KEY-MARKER-0042", encoding="utf-8")
    # No regular file in this one: only a name and a link to carry over.
    (tmp_path / "names-only" / "Secret-Name").mkdir(parents=True)
    os.symlink("anywhere", tmp_path / "names-only" / "link")
    return tmp_path


#: case -> (entry replaced by a link, where the link points, refused path; "" = any entry).
_CASES = {
    "file": ("notes.md", "outside/data.txt", "notes.md"),
    "folder": ("sub", "outside", "sub"),
    "folder of names": ("sub", "names-only", "sub"),
    "source while screened": ("", "outside", ""),
    "source before the copy": ("", "outside", "."),
    "linked source before the copy": ("", "outside", "."),
    "file judged protected once opened": (None, None, "notes.md"),
}


def _arrange(monkeypatch: pytest.MonkeyPatch, home: Path, case: str) -> str:
    """Make one entry stop being what its screen passed; return the path the copy refuses."""
    name, target, refused = _CASES[case]
    if name is None:
        gate = "kiro_crew.security.is_sensitive_canonical_path"
        monkeypatch.setattr(gate, lambda path: Path(path).name == "notes.md")
        return refused
    victim = home / "workspace-staging" / name
    if case.startswith("linked"):
        victim.rename(home / "real-source")
        os.symlink("real-source", victim)
    done: list[str] = []

    def swap() -> None:
        if not done:
            done.append(case)
            (
                shutil.rmtree(victim)
                if not victim.is_symlink() and victim.is_dir()
                else victim.unlink()
            )
            os.symlink(home / target, victim)

    def screen(path: str, *args: object, **kwargs: object) -> bool:
        if Path(path).name == (name or "notes.md"):
            swap()
        return False

    from kiro_crew.cli_commands_workspace import _workspace_copy_guards as real

    for facade in ("kiro_crew.cli_commands", "kiro_crew.dashboard.handlers.files"):
        if case.endswith("before the copy"):
            guards = f"{facade}._workspace_copy_guards"
            monkeypatch.setattr(guards, lambda *args: (swap(), real(*args))[1])
        else:
            monkeypatch.setattr(f"{facade}.is_sensitive_path", screen)
    return refused


def _nothing_was_made(home: Path) -> None:
    assert not os.path.lexists(home / "workspace-copied")
    _no_staging_left(home)
    doc = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert sorted(doc["workspaces"]) == ["default", "staging"]


@requires_symlinks
@pytest.mark.parametrize("case", list(_CASES))
class TestAnEntryThatChangedAfterItsScreenFailsTheCreate:
    def test_cli_exits_non_zero_and_names_the_entry(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, capsys, audit, case: str
    ) -> None:
        refused = _arrange(monkeypatch, home, case)
        assert _create_with_cli(home)[0] == "exit 1; registered=False"
        err = capsys.readouterr().err
        assert f"refused to copy '{refused}" in err and "nothing was copied" in err
        assert "outside" not in err and "names-only" not in err, "the link's target was printed"
        _denied(audit, refused)
        _nothing_was_made(home)

    @pytest.mark.asyncio
    async def test_dashboard_raises_and_installs_nothing(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, audit, case: str
    ) -> None:
        refused = _arrange(monkeypatch, home, case)
        with pytest.raises(OSError) as failed:
            await _create_with_dashboard(home)
        assert "refusing to copy " + (repr(refused) if refused else "'") in str(failed.value)
        for target in ("outside", "names-only"):
            assert str(home / target) not in str(failed.value), "the link's target was printed"
        _denied(audit, refused)
        _nothing_was_made(home)


def test_cli_goes_on_empty_past_a_named_pipe_as_before(home: Path, capsys) -> None:
    # copy2 refuses a named pipe too: the copy fails and the create goes on empty.
    os.mkfifo(home / "workspace-staging" / "pipe")
    ended, copied = _create_with_cli(home)
    assert ended == "returned; registered=True"
    err = capsys.readouterr().err
    assert "nothing was copied" in err and "refused to copy" not in err
    assert list(copied.iterdir()) == []


def test_without_a_pinned_walk_the_copy_is_the_screen_and_copy2(tmp_path: Path) -> None:
    from kiro_crew.cli_commands_workspace import _workspace_copy_guards

    with unittest.mock.patch("kiro_crew.pinned_fs.supports_pinned_walk", return_value=False):
        assert _workspace_copy_guards(tmp_path, tmp_path, print, []) == (print, shutil.copy2)


def _entry_facts(root: Path) -> dict[str, tuple]:
    """What ``copy2`` carries for every entry under *root*, keyed by relative path."""
    facts: dict[str, tuple] = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            fact: tuple = ("link", os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            fact = ("dir", stat.S_IMODE(info.st_mode), info.st_mtime_ns)
        else:
            names = os.listxattr(path) if hasattr(os, "listxattr") else []
            xattrs = {name: os.getxattr(path, name) for name in names}
            mode = stat.S_IMODE(info.st_mode)
            fact = ("file", path.read_bytes(), mode, info.st_mtime_ns, info.st_nlink, xattrs)
        facts[path.relative_to(root).as_posix()] = fact
    return facts


@requires_symlinks
def test_the_copied_tree_is_the_tree_copy2_made(tmp_path: Path) -> None:
    from kiro_crew.cli_commands_workspace import _workspace_copy_guards

    src = _source(tmp_path, dangling=True)
    (src / "empty").mkdir()
    (src / "sub" / "deeper" / "still").mkdir(parents=True)
    (src / "sub" / "deeper" / "still" / "leaf.txt").write_text("leaf\n", encoding="utf-8")
    (src / "zero").write_bytes(b"")
    (src / "sub" / "blob.bin").write_bytes(os.urandom(200_000))
    os.chmod(src / "notes.md", 0o750)
    os.chmod(src / "secret.txt", 0o440)
    # A hardlink inside the folder, one to a file outside it, and links kept as links.
    os.link(src / "notes.md", src / "sub" / "twin.md")
    (tmp_path / "elsewhere.txt").write_text("elsewhere\n", encoding="utf-8")
    os.link(tmp_path / "elsewhere.txt", src / "linked-in.txt")
    os.symlink("notes.md", src / "to-notes")
    os.symlink("sub", src / "to-sub")
    try:
        os.setxattr(src / "notes.md", "user.kc_test", b"tagged")
    except (AttributeError, OSError):
        pass  # no user xattrs on this filesystem or platform
    for index, path in enumerate(sorted(src.rglob("*"))):
        if not path.is_symlink():
            os.utime(path, ns=(1_600_000_000_123_456_789 + index, 1_500_000_000_987_654_321))

    refused: list[str] = []
    ignore, copy_entry = _workspace_copy_guards(src, src.resolve(), lambda *_: set(), refused)
    shutil.copytree(src, tmp_path / "by-copy2", symlinks=True)
    shutil.copytree(
        src,
        tmp_path / "by-descriptor",
        symlinks=True,
        ignore=ignore,
        copy_function=copy_entry,
    )
    assert refused == []
    # Access times first, before anything below reads a file: a read can move one.
    for path in src.rglob("*"):
        # One name only: reading a second name of a hardlinked file can move its time.
        if path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1:
            copied = tmp_path / "by-descriptor" / path.relative_to(src)
            assert copied.stat().st_atime_ns == path.stat().st_atime_ns, path
    assert _entry_facts(tmp_path / "by-descriptor") == _entry_facts(tmp_path / "by-copy2")
