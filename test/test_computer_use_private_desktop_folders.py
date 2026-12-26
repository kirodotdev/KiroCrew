"""The private desktop's folders: its leaf, each start's own folder, leftovers and locks.

The owner runs against the fake world of ``computer_use_private_desktop_helpers``, with its
real generation folders under ``tmp_path``. Each row shows one rule: the leaf keeps its
inode and refuses every start once it is replaced or a link; each start gets a new folder
and holds its lock until the folder is removed or the owner shuts down; a leftover is
removed at the next start only when its lock can be taken; a read-only folder inside one
never stops its removal, one that cannot be removed is left while the start runs, and a
link inside one never reaches what it names.
"""

from __future__ import annotations

import logging
import os
import select
import sys
from pathlib import Path

import pytest
from computer_use_private_desktop_helpers import (  # noqa: F401 -- fixtures are requested by name
    _running,
    _start,
    _stop,
    _wait,
    owner_fixture,
    world_fixture,
)

from kiro_crew import platform_compat
from kiro_crew.computer_use import private_desktop as pd
from kiro_crew.computer_use import private_desktop_host as host
from kiro_crew.computer_use import private_desktop_spawn as spawn

pytestmark = pytest.mark.skipif(
    not hasattr(select, "poll") or sys.platform == "win32", reason="the owner polls pipes"
)


# Folders.


def test_a_leaf_replaced_after_registration_refuses_every_start(world, owner) -> None:
    os.rename(world.leaf, world.leaf.with_name("moved"))
    world.leaf.mkdir(mode=0o700)
    answer = _start(owner)
    assert answer.state == pd.STATE_FAILED and str(world.leaf) in answer.reason
    assert world.spawned == [] and list(world.leaf.iterdir()) == []


def test_a_leaf_that_changed_between_its_check_and_its_open_is_not_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host, "read_leaf_identity", lambda _path: (0, 0))
    assert pd._open_leaf(tmp_path / "leaf") == (-1, None)


def test_the_leaf_keeps_its_inode_and_each_start_gets_a_new_folder(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    before = os.stat(world.leaf)
    first = _running(owner)
    assert os.path.isdir(first.home) and os.path.isfile(first.xauthority)
    assert oct(os.stat(first.root).st_mode & 0o777) == oct(0o700)
    _stop(world, owner)
    assert not os.path.exists(first.root)
    assert _start(owner).reason == pd.TEXT_STOPPED
    assert _start(owner).state == pd.STATE_RUNNING
    second = _running(owner)
    after = os.stat(world.leaf)
    assert second.token != first.token
    assert (before.st_dev, before.st_ino) == (after.st_dev, after.st_ino)


def test_a_leftover_folder_is_removed_at_the_next_start(world, owner) -> None:
    leftover = world.leaf / "g00000000"
    (leftover / "home").mkdir(parents=True)
    (leftover / "home" / "profile").write_text("old")
    (world.leaf / "keep").write_text("not a start's")
    assert _start(owner).state == pd.STATE_RUNNING
    assert not leftover.exists() and (world.leaf / "keep").exists()


@pytest.mark.parametrize("how", ["running", "stuck"])
def test_a_start_leaves_the_folder_another_owner_on_the_leaf_keeps(world, owner, how) -> None:
    """Two gateways on one data home: B's start leaves A's folder while A keeps it, and
    removes it at B's next start once A's process is gone and the kernel dropped A's lock."""
    world.stuck = how == "stuck"
    assert _start(owner).state == pd.STATE_RUNNING
    first = _running(owner)
    if how == "stuck":
        world.alive_sessions = {item.proc.pid for item in world.spawned}
        _stop(world, owner)
        assert _wait(owner, lambda s: s.state == pd.STATE_STUCK).reason == pd.TEXT_STUCK
        world.stuck = False
    other = pd.Owner(world.ports())
    other.arm()
    try:
        assert _start(other, pd.TRIGGER_OWNER).state == pd.STATE_RUNNING
        assert _running(other).token != first.token
        assert os.path.isfile(first.xauthority) and os.path.isdir(first.home)
        assert os.path.isfile(os.path.join(first.root, spawn.SESSION_CONF))
        # A's process ends with no stop of its own: the kernel closes what it held.
        os.close(owner._held.pop(os.path.basename(first.root)))
        _stop(world, other)
        assert os.path.isdir(first.root)
        assert _start(other, pd.TRIGGER_OWNER).state == pd.STATE_RUNNING
        assert not os.path.exists(first.root)
    finally:
        other.shutdown()


def test_a_leftover_whose_lock_is_held_is_left_until_its_holder_lets_go(world, owner) -> None:
    leftover = world.leaf / "g00000000"
    (leftover / "home").mkdir(parents=True)
    holder = os.open(leftover, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert platform_compat.try_acquire_lock(holder, exclusive=True)
        assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_RUNNING
        assert (leftover / "home").is_dir()
    finally:
        os.close(holder)
    _stop(world, owner)
    assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_RUNNING
    assert not leftover.exists()


def test_a_folder_a_start_could_not_fill_is_let_go_for_the_next_start(
    world, owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_gen: spawn.Generation) -> str:
        raise ValueError("no config")

    real_conf = spawn.session_conf
    monkeypatch.setattr(spawn, "session_conf", refuse)
    assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_FAILED
    (partial,) = [p for p in world.leaf.iterdir() if p.name.startswith(spawn.GENERATION_PREFIX)]
    monkeypatch.setattr(spawn, "session_conf", real_conf)
    assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_RUNNING
    assert not partial.exists() and owner._held.keys() == {os.path.basename(_running(owner).root)}


def test_a_start_folder_holds_its_lock_until_it_is_removed(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    root = _running(owner).root
    probe = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert not platform_compat.try_acquire_lock(probe, exclusive=True)
        _stop(world, owner)
        assert not os.path.exists(root)
        assert platform_compat.try_acquire_lock(probe, exclusive=True)
    finally:
        os.close(probe)
    assert owner._held == {}


def test_a_folder_a_stuck_stop_keeps_is_let_go_when_its_owner_shuts_down(world, owner) -> None:
    world.stuck = True
    assert _start(owner).state == pd.STATE_RUNNING
    root = _running(owner).root
    world.alive_sessions = {item.proc.pid for item in world.spawned}
    _stop(world, owner)
    assert _wait(owner, lambda s: s.state == pd.STATE_STUCK).reason == pd.TEXT_STUCK
    probe = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert not platform_compat.try_acquire_lock(probe, exclusive=True)
        owner.shutdown()
        assert os.path.isdir(root) and platform_compat.try_acquire_lock(probe, exclusive=True)
    finally:
        os.close(probe)


_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
_needs_modes = pytest.mark.skipif(_ROOT, reason="root ignores folder modes")


def _read_only_folder(top: Path) -> Path:
    """A Go module cache's shape under *top*: a 0555 folder holding a file."""
    cache = top / "home" / "go" / "pkg" / "mod"
    cache.mkdir(parents=True)
    (cache / "module.go").write_text("package m")
    cache.chmod(0o555)
    return cache


@_needs_modes
def test_a_leftover_holding_a_read_only_folder_is_removed_at_the_next_start(world, owner) -> None:
    leftover = world.leaf / "g00000000"
    _read_only_folder(leftover)
    assert _start(owner).state == pd.STATE_RUNNING
    assert not leftover.exists()


@_needs_modes
def test_a_leftover_that_cannot_be_removed_is_left_and_the_start_runs(
    world, owner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    leftover = world.leaf / "g00000000"
    locked = leftover / "home" / "locked"
    locked.mkdir(parents=True)
    (locked / "file").write_text("x")
    locked.chmod(0)
    namesake = tmp_path / "cwd" / "g00000000" / "home"
    namesake.mkdir(parents=True)
    monkeypatch.chdir(tmp_path / "cwd")
    try:
        with caplog.at_level(logging.WARNING, logger=pd.logger.name):
            assert _start(owner).state == pd.STATE_RUNNING
        assert locked.exists() and namesake.exists()
        assert "g00000000" in caplog.text
    finally:
        locked.chmod(0o700)


@_needs_modes
def test_a_stop_removes_a_start_folder_holding_a_read_only_folder(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    gen = _running(owner)
    _read_only_folder(Path(gen.root))
    _stop(world, owner)
    assert not os.path.exists(gen.root)


@_needs_modes
def test_a_link_in_a_read_only_leftover_folder_changes_nothing_it_names(
    world, owner, tmp_path: Path
) -> None:
    outside = _read_only_folder(tmp_path / "outside")
    shelf = world.leaf / "g00000000" / "home" / "shelf"
    shelf.mkdir(parents=True)
    (shelf / "cache").symlink_to(outside)
    shelf.chmod(0o555)
    try:
        assert _start(owner).state == pd.STATE_RUNNING
        assert not (world.leaf / "g00000000").exists()
        assert oct(outside.stat().st_mode & 0o777) == oct(0o555)
        assert (outside / "module.go").exists()
    finally:
        outside.chmod(0o755)
        if shelf.exists():
            shelf.chmod(0o755)


def test_a_leaf_that_is_a_link_refuses_every_start(world, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    world.leaf.symlink_to(elsewhere)
    linked = pd.Owner(world.ports())
    linked.arm()
    try:
        answer = _start(linked)
        assert answer.state == pd.STATE_FAILED
        assert world.spawned == [] and list(elsewhere.iterdir()) == []
    finally:
        linked.shutdown()
