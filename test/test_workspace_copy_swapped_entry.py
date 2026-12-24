"""Creating a workspace from a copied folder whose entry changes after its screen."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import stat
import unittest.mock
from pathlib import Path

import pytest
import test_workspace_copy_looping_link as base

from conftest import requires_symlinks

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Windows keeps copy2 (no pinned walk)")


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> unittest.mock.MagicMock:
    log = unittest.mock.MagicMock()
    monkeypatch.setattr("kiro_crew.cli_commands.sel", lambda: log)
    monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: log)
    return log.log_api_access


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "above" / "home"  # one folder down, so a case can swap that folder
    base._source(home)
    (home / "outside").mkdir()
    (home / "outside" / "data.txt").write_text("FAKE-KEY-MARKER-0042", encoding="utf-8")
    (home / "names-only" / "Secret-Name").mkdir(parents=True)
    os.symlink("anywhere", home / "names-only" / "link")
    return home


#: case -> (entry replaced by a link, link target ("" = a copy of the entry), refused path).
_CASES = {
    "file": ("workspace-staging/notes.md", "outside/data.txt", "notes.md"),
    "folder": ("workspace-staging/sub", "outside", "sub"),
    "folder of names": ("workspace-staging/sub", "names-only", "sub"),
    "source while screened": ("workspace-staging", "outside", ""),
    "source before the copy": ("workspace-staging", "outside", "."),
    "linked source before the copy": ("workspace-staging", "outside", "."),
    "folder above the linked source before the copy": ("nest", "", "."),
    "folder above the data home before the copy": ("..", "", "."),
    "file judged protected once opened": (None, None, "notes.md"),
}


def _arrange(monkeypatch: pytest.MonkeyPatch, home: Path, case: str) -> str:
    """Make one entry stop being what its screen passed; return the path the copy refuses."""
    name, target, refused = _CASES[case]
    if name is None:
        gate = "kiro_crew.security.is_sensitive_canonical_path"
        monkeypatch.setattr(gate, lambda path: Path(path).name == "notes.md")
        return refused
    victim = Path(os.path.normpath(home / name))
    if "linked" in case:
        real = home / ("nest/real" if name == "nest" else "real-source")
        real.parent.mkdir(exist_ok=True)
        (home / "workspace-staging").rename(real)  # rename-ok: POSIX only, no open handle
        os.symlink(real.relative_to(home), home / "workspace-staging")
    done: list[str] = []

    def swap() -> None:
        if not done:
            done.append(case)
            link_to = home / target if target else victim.with_name("mirror")
            if not target:
                shutil.copytree(victim, link_to, symlinks=True)
            if victim.is_symlink():
                victim.unlink()
            else:
                shutil.rmtree(victim) if victim.is_dir() else victim.unlink()
            os.symlink(link_to, victim)

    def screen(path: str, *args: object, **kwargs: object) -> bool:
        if Path(path).name == ("notes.md" if name == "workspace-staging" else Path(name).name):
            swap()
        return False

    from kiro_crew.cli_commands_workspace import _workspace_copy_guards as real_guards

    for facade in ("kiro_crew.cli_commands", "kiro_crew.dashboard.handlers.files"):
        if case.endswith("before the copy"):
            guards = f"{facade}._workspace_copy_guards"
            monkeypatch.setattr(guards, lambda *args: (swap(), real_guards(*args))[1])
        else:
            monkeypatch.setattr(f"{facade}.is_sensitive_path", screen)
    return refused


def _refused_and_nothing_made(home: Path, audit: unittest.mock.MagicMock, refused: str) -> None:
    event = audit.call_args.kwargs
    assert event["outcome"] == "denied" and event["error"].startswith(f"copy refused: {refused}")
    assert "outside" not in event["error"] and "names-only" not in event["error"]
    assert not os.path.lexists(home / "workspace-copied")
    base._no_staging_left(home)
    doc = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert sorted(doc["workspaces"]) == ["default", "staging"]


@requires_symlinks
@pytest.mark.parametrize("case", list(_CASES))
class TestAnEntryThatChangedAfterItsScreenFailsTheCreate:
    def test_cli_exits_non_zero_and_names_the_entry(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, capsys, audit, case: str
    ) -> None:
        refused = _arrange(monkeypatch, home, case)
        assert base._create_with_cli(home)[0] == "exit 1; registered=False"
        err = capsys.readouterr().err
        assert f"refused to copy '{refused}" in err and "nothing was copied" in err
        assert "outside" not in err and "names-only" not in err, "the link's target was printed"
        _refused_and_nothing_made(home, audit, refused)

    @pytest.mark.asyncio
    async def test_dashboard_raises_and_installs_nothing(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, audit, case: str
    ) -> None:
        refused = _arrange(monkeypatch, home, case)
        with pytest.raises(OSError) as failed:
            await base._create_with_dashboard(home)
        assert "refusing to copy " + (repr(refused) if refused else "'") in str(failed.value)
        for target in ("outside", "names-only"):
            assert str(home / target) not in str(failed.value), "the link's target was printed"
        _refused_and_nothing_made(home, audit, refused)


@requires_symlinks
@pytest.mark.skipif(getattr(os, "geteuid", lambda: 0)() == 0, reason="root can list any folder")
@pytest.mark.parametrize("path", ["cli", "dashboard"])
def test_a_source_under_a_folder_that_cannot_be_listed_copies_as_before(home: Path, path) -> None:
    locked = home / "locked"
    locked.mkdir()
    (home / "workspace-staging").rename(locked / "real")  # rename-ok: POSIX only
    os.symlink("locked/real", home / "workspace-staging")
    os.chmod(locked, 0o311)  # may be entered, may not be listed
    try:
        dashboard = asyncio.run(base._create_with_dashboard(home)) if path == "dashboard" else None
        ended, copied = dashboard or base._create_with_cli(home)
    finally:
        os.chmod(locked, 0o755)
    assert ended.endswith("registered=True")
    assert sorted(p.name for p in copied.rglob("*")) == [
        "data.txt",
        "notes.md",
        "secret.txt",
        "sub",
    ]


def test_cli_goes_on_empty_past_a_named_pipe_as_before(home: Path, capsys) -> None:
    os.mkfifo(home / "workspace-staging" / "pipe")
    ended, copied = base._create_with_cli(home)
    assert ended == "returned; registered=True"
    err = capsys.readouterr().err
    assert "nothing was copied" in err and "refused to copy" not in err
    assert list(copied.iterdir()) == []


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

    src = base._source(tmp_path, dangling=True)
    (src / "empty").mkdir()
    (src / "sub" / "deeper" / "still").mkdir(parents=True)
    (src / "sub" / "deeper" / "still" / "leaf.txt").write_text("leaf\n", encoding="utf-8")
    (src / "zero").write_bytes(b"")
    (src / "sub" / "blob.bin").write_bytes(os.urandom(200_000))
    os.chmod(src / "notes.md", 0o750)
    os.chmod(src / "secret.txt", 0o440)
    os.link(src / "notes.md", src / "sub" / "twin.md")
    (tmp_path / "elsewhere.txt").write_text("elsewhere\n", encoding="utf-8")
    os.link(tmp_path / "elsewhere.txt", src / "linked-in.txt")
    os.symlink("notes.md", src / "to-notes")
    os.symlink("sub", src / "to-sub")
    with contextlib.suppress(AttributeError, OSError):  # no user xattrs here
        os.setxattr(src / "notes.md", "user.kc_test", b"tagged")
    for index, path in enumerate(sorted(src.rglob("*"))):
        if not path.is_symlink():
            os.utime(path, ns=(1_600_000_000_123_456_789 + index, 1_500_000_000_987_654_321))

    ignore, copy_entry = _workspace_copy_guards(src, src.resolve(), lambda *_: set(), [])
    shutil.copytree(src, tmp_path / "by-copy2", symlinks=True)
    shutil.copytree(
        src,
        tmp_path / "by-descriptor",
        symlinks=True,
        ignore=ignore,
        copy_function=copy_entry,
    )
    # Access times first, before anything below reads a file: a read can move one.
    for path in src.rglob("*"):
        # One name only: reading a second name of a hardlinked file can move its time.
        if path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1:
            copied = tmp_path / "by-descriptor" / path.relative_to(src)
            assert copied.stat().st_atime_ns == path.stat().st_atime_ns, path
    assert _entry_facts(tmp_path / "by-descriptor") == _entry_facts(tmp_path / "by-copy2")
