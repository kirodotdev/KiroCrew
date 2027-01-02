"""Removing a directory on a Windows drive that WSL 2 mounts (``/mnt/c``).

There a directory that is renamed while a descriptor is open on it cannot be looked up
until that descriptor is closed: ``stat`` of the new name and ``fstat`` of the descriptor
both answer ``ENOENT``. ``wsl_drive`` gives ``tmp_path`` that behaviour on any POSIX disk.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from kiro_crew import pinned_fs, session_storage
from kiro_crew import skills as sk
from kiro_crew.apps import manager

pytestmark = pytest.mark.skipif(
    not pinned_fs.supports_pinned_tree_walk(),
    reason="the pinned removal needs openat/O_NOFOLLOW",
)

_RETIRED = Path(__file__).parent / "fixtures" / "retired_conductor_skill" / "select-crew-v2.md"

_ROW = "90 80 {dev} / /mnt/c rw,noatime - {tail}\n"
_DRIVE = "9p C:\\134 rw,aname=drvfs;path=C:\\;uid=1000,trans=fd"


def _id(info: os.stat_result) -> tuple[int, int]:
    return (info.st_dev, info.st_ino)


def _mount(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tail: str) -> None:
    dev = tmp_path.stat().st_dev
    table = tmp_path / "mountinfo"
    table.write_text(_ROW.format(dev=f"{os.major(dev)}:{os.minor(dev)}", tail=tail))
    monkeypatch.setattr(pinned_fs, "_MOUNTINFO", str(table), raising=False)


@pytest.fixture
def wsl_drive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A directory on a disk that loses a renamed directory until it is closed."""
    _mount(monkeypatch, tmp_path, _DRIVE)
    stat, fstat, rename = os.stat, os.fstat, os.rename
    lost: set[tuple[int, int]] = set()

    def is_open(ident: tuple[int, int]) -> bool:
        for name in os.listdir("/dev/fd"):
            try:
                if _id(fstat(int(name))) == ident:
                    return True
            except OSError:
                continue  # the listing's own descriptor, closed by now
        return False

    def answer(info: os.stat_result) -> os.stat_result:
        if _id(info) in lost:
            if is_open(_id(info)):
                raise FileNotFoundError(errno.ENOENT, "No such file or directory")
            lost.discard(_id(info))
        return info

    def fake_rename(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
        info = stat(src, dir_fd=src_dir_fd, follow_symlinks=False)
        rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
        if is_open(_id(info)):
            lost.add(_id(info))

    monkeypatch.setattr(os, "stat", lambda path, **kw: answer(stat(path, **kw)))
    monkeypatch.setattr(os, "fstat", lambda fd: answer(fstat(fd)))
    monkeypatch.setattr(os, "rename", fake_rename)
    # The probes look these up by identity, so the stand-ins hide the support.
    monkeypatch.setattr(pinned_fs, "supports_pinned_walk", lambda: True)
    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: True)
    drive = tmp_path / "drive"
    drive.mkdir()
    return drive


def _remove_open(parent: Path, name: str) -> tuple[pinned_fs.StagedRemoval, os.stat_result | None]:
    """Remove *name* while it is held open; also what the held descriptor is afterwards."""
    parent_fd = os.open(parent, pinned_fs.dir_flags())
    held_fd = os.open(name, pinned_fs.dir_flags(), dir_fd=parent_fd)
    try:
        outcome = pinned_fs.remove_dir_verified(
            parent_fd, name, expect=_id(os.fstat(held_fd)), held_fd=held_fd
        )
        try:
            return outcome, os.fstat(held_fd)
        except FileNotFoundError:
            return outcome, None
    finally:
        pinned_fs.close_all((held_fd, parent_fd))


def _tree(root: Path) -> Path:
    (root / "x" / "y").mkdir(parents=True)
    (root / "x" / "y" / "z.txt").write_text("z")
    (root / "w").mkdir()
    return root


@pytest.mark.parametrize("last", [None, "manifest"])
def test_a_whole_tree_goes_and_leaves_no_hidden_folder(wsl_drive: Path, last: str | None) -> None:
    root = _tree(wsl_drive / "p").resolve()
    (root / "manifest").write_text("m")

    outcome = pinned_fs.remove_tree_pinned(
        str(root), what="tree", approve=lambda _fd, _tree: None, keep_until_empty=last
    )

    assert outcome == pinned_fs.TreeRemoval(removed=True)
    assert os.listdir(wsl_drive) == []


def test_a_leftover_of_an_older_version_goes_too(wsl_drive: Path) -> None:
    (wsl_drive / "p" / ".y.removing-0123abcd").mkdir(parents=True)

    outcome = pinned_fs.remove_tree_pinned(
        str((wsl_drive / "p").resolve()), what="tree", approve=lambda _fd, _tree: None
    )

    assert outcome.removed is True
    assert os.listdir(wsl_drive) == []


def test_an_emptied_trash_batch_goes(wsl_drive: Path) -> None:
    batch = _tree(wsl_drive / "batch")
    parent_fd, batch_fd = session_storage._open_absolute_nofollow(batch.resolve())
    cache: dict[tuple[str, ...], int] = {}
    try:
        (batch / "x" / "y" / "z.txt").unlink()
        device = os.fstat(batch_fd).st_dev
        dirs = pinned_fs.scan_tree_pinned(batch_fd, device=device).dirs
        session_storage._remove_scanned_dirs(batch_fd, dirs, device, cache)
        assert os.listdir(batch) == []
        pinned_fs.drain_verified_chain(cache)
        session_storage._remove_pinned_batch(parent_fd, batch_fd, "batch")
    finally:
        pinned_fs.drain_verified_chain(cache)
        pinned_fs.close_all((batch_fd, parent_fd))

    assert os.listdir(wsl_drive) == []


def test_the_tree_of_an_app_update_goes(wsl_drive: Path) -> None:
    """The update holds its own pin on the tree it removes."""
    manager._remove_unpinned_tree(_tree(wsl_drive / "new").resolve())

    assert os.listdir(wsl_drive) == []


def test_a_failed_skill_create_leaves_nothing(
    wsl_drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "disk full")

    loader = sk.SkillsLoader(skills_path=wsl_drive / "skills", install_builtins=False)
    monkeypatch.setattr(pinned_fs, "write_new_file_pinned", full)

    with pytest.raises(OSError, match="disk full"):
        loader.create_skill("demo", "body")

    assert os.listdir(wsl_drive / "skills") == []


def test_the_folder_of_a_retired_skill_goes(
    wsl_drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sk, "skills_dir", lambda: wsl_drive)
    (wsl_drive / "conductor").mkdir()
    (wsl_drive / "conductor" / "SKILL.md").write_bytes(_RETIRED.read_bytes())

    assert sk.remove_retired_conductor_skill() is True
    assert os.listdir(wsl_drive) == []


def test_a_folder_swapped_in_while_the_descriptor_is_let_go_is_kept(
    wsl_drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The moment this fix opens: the identity is checked after it, so the swap is refused."""
    (wsl_drive / "gone").mkdir()
    real_dup2 = os.dup2

    def let_go_then_swap(fd: int, fd2: int, inheritable: bool = True) -> int:
        result = real_dup2(fd, fd2, inheritable)
        [staged] = wsl_drive.iterdir()
        staged.rename(wsl_drive / "approved")  # rename-ok: stands in for a foreign writer
        staged.mkdir()
        return result

    with monkeypatch.context() as patch:  # pytest's own capture uses ``dup2`` too
        patch.setattr(os, "dup2", let_go_then_swap)
        outcome, _held = _remove_open(wsl_drive, "gone")

    assert outcome.removed is False
    assert outcome.reason == pinned_fs.REMOVAL_IDENTITY_CHANGED
    assert sorted(os.listdir(wsl_drive)) == sorted([str(outcome.staged_name), "approved"])


def test_a_folder_that_fills_up_goes_back_and_its_descriptor_works_again(wsl_drive: Path) -> None:
    """A caller puts an entry back through this descriptor when the folder will not go."""
    (wsl_drive / "full").mkdir()
    (wsl_drive / "full" / "late").write_text("x")
    before = _id(os.stat(wsl_drive / "full"))

    outcome, held = _remove_open(wsl_drive, "full")

    assert outcome.reason == pinned_fs.REMOVAL_FAILED
    assert outcome.staged_name is None
    assert (wsl_drive / "full" / "late").read_text() == "x"
    assert held is not None and _id(held) == before


@pytest.mark.parametrize(
    "tail",
    ["ext4 /dev/sdd rw", "9p share rw,trans=virtio", "fuse.sshfs host:/ rw,aname=drvfs"],
)
def test_another_file_system_with_the_same_symptom_is_refused_as_before(
    wsl_drive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tail: str
) -> None:
    _mount(monkeypatch, tmp_path, tail)
    (wsl_drive / "kept").mkdir()
    let_go: list[int] = []

    with monkeypatch.context() as patch:
        patch.setattr(os, "dup2", lambda _fd, fd2, **_kwargs: let_go.append(fd2))
        outcome, _held = _remove_open(wsl_drive, "kept")

    assert let_go == []
    assert outcome.reason == pinned_fs.REMOVAL_UNVERIFIABLE
    assert os.listdir(wsl_drive) == [outcome.staged_name]


def test_a_descriptor_that_still_answers_is_never_let_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A staged name that vanished under a working descriptor was moved by someone else."""
    _mount(monkeypatch, tmp_path, _DRIVE)
    parent = tmp_path / "drive"
    (parent / "kept").mkdir(parents=True)
    before = _id(os.stat(parent / "kept"))
    real_rename = os.rename

    def rename_then_steal(src: str, dst: str, *, src_dir_fd: int, dst_dir_fd: int) -> None:
        real_rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
        real_rename(parent / dst, parent / "stolen")

    monkeypatch.setattr(os, "rename", rename_then_steal)
    outcome, held = _remove_open(parent, "kept")

    assert outcome.reason == pinned_fs.REMOVAL_UNVERIFIABLE
    assert held is not None and _id(held) == before
    assert os.listdir(parent) == ["stolen"]
