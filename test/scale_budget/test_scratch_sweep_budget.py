"""Scratch sweep budget: walks of a held tree, and tries of a refused delete, per wake.

The hourly sweep (``agent_scratch.sweep_dead_scratch``) judges a dead-owner tree from a
full walk of it. A tree a chat binding names is kept a week (``_UNOWNED_IDLE_SECONDS``)
with no write, so a sweep that walks every held tree on every wake walks it 168 times
before it can go; a tree whose delete the filesystem refuses would be tried again in
full, with its WARNING lines, on every wake. ``agent_scratch_sweep_memo`` keeps what a
walk found and when a delete was refused, and a memo hit only ever keeps a tree: no
delete or quarantine without a full walk in the same wake.

The clock is the ``now=`` each sweep takes and the mtimes ``os.utime`` stamps; nothing
sleeps. What a sweep writes and a refused delete's retry key read the real clock, so the
fixture's ``now=`` runs a minute behind it. A walk is counted as the ``os.scandir`` calls
on folders inside the trees, and a
delete is refused through ``os.unlink``; both are faked for the test's own thread only.
Delete tries (``platform_compat.rmtree_force``) and log lines are counted on that thread
too, so another test's worker thread adds none. The live-user scan is stubbed out, so no
``/proc`` read runs or counts.
"""

from __future__ import annotations

import errno
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from own_thread_patch_helpers import patch_on_this_thread

from kiro_crew import agent_scratch as sc
from kiro_crew import agent_scratch_sweep_memo as sweep_memo
from kiro_crew import agent_scratch_trees, platform_compat
from kiro_crew.testing.links import make_dir_link

pytestmark = pytest.mark.scale_budget

_HOUR = 3600.0
_DAY = 24 * _HOUR
#: No process has this pid, so every owner reads dead.
_DEAD = 2**22 - 1
#: Held trees in the walk budget: the scale a busy host's week of chats reaches.
_HELD_TREES = 1000


@pytest.fixture
def sweep_home(monkeypatch, tmp_path: Path) -> SimpleNamespace:
    """A scratch root with every owner dead, no live user, and chat bindings the test sets."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(sc, "config_dir", lambda: home)
    monkeypatch.delenv("KIROCREW_SCRATCH_ROOT", raising=False)
    monkeypatch.setattr(sc, "_pgroup_alive", lambda pid: False)
    monkeypatch.setattr(sc.agent_scratch_users, "scratch_users", lambda *_args, **_kw: {})
    bound: set[str] = set()
    monkeypatch.setattr(agent_scratch_trees, "bound_tree_names", lambda: frozenset(bound))
    root = sc.scratch_root()
    root.mkdir()
    # The sweeps' clock runs a minute behind the real one, so what a sweep writes (a
    # partial delete, the owner marker it puts back) is newer than the clock it was given,
    # as in a sweep that took a while to reach the tree.
    return SimpleNamespace(root=root, bound=bound, t=time.time() - 60)


@pytest.fixture
def tree_scandirs(sweep_home: SimpleNamespace) -> Iterator[dict[str, int]]:
    """Counts ``os.scandir`` calls on folders inside the scratch root (not on the root)."""
    real = os.scandir
    inside = str(sweep_home.root) + os.sep
    counted = {"calls": 0}

    def counting(path=".", *args, **kwargs):
        if not isinstance(path, int) and os.fspath(path).startswith(inside):
            counted["calls"] += 1
        return real(path, *args, **kwargs)

    with patch_on_this_thread("os.scandir", side_effect=counting):
        yield counted


@contextmanager
def _refusing_stuck_files() -> Iterator[dict[str, bool]]:
    """``os.unlink`` refuses every file named ``stuck-*`` while the yielded flag is on, as
    for a file another process holds open."""
    real = os.unlink
    refusing = {"on": True}

    def unlink(path, *args, **kwargs):
        if refusing["on"] and os.path.basename(os.fspath(path)).startswith("stuck-"):
            raise PermissionError(errno.EACCES, "held open", os.fspath(path))
        return real(path, *args, **kwargs)

    with patch_on_this_thread("os.unlink", side_effect=unlink):
        yield refusing


@contextmanager
def _deletes(delete: Callable[..., bool] | None = None) -> Iterator[MagicMock]:
    """Records the test's own thread's ``platform_compat.rmtree_force`` calls, each run by
    *delete* (the real one by default)."""
    with patch_on_this_thread(
        "kiro_crew.platform_compat.rmtree_force",
        side_effect=delete or platform_compat.rmtree_force,
    ) as calls:
        yield calls


def _tree(parent: Path, name: str, at: float, files=("notes.txt",), owner: bool = True) -> Path:
    """A tree last written at *at*: files one folder down, and a dead owner's marker."""
    tree = parent / name
    (tree / "work").mkdir(parents=True)
    paths = [tree / "work" / file for file in files]
    for path in paths:
        path.write_text("x", encoding="utf-8")
    if owner:
        (tree / sc.OWNER_FILENAME).write_text(f"{_DEAD}\n", encoding="utf-8")
        paths.append(tree / sc.OWNER_FILENAME)
    for path in [*paths, tree / "work", tree]:
        os.utime(path, (at, at))
    return tree


def _refused_tree(where: str, sweep_home: SimpleNamespace) -> Path:
    """A dead, idle tree that holds a refused file: in the root, or expired in the quarantine."""
    at = sweep_home.t - 2 * _HOUR
    files = ("stuck-1.png", "notes.txt")
    if where == "root":
        return _tree(sweep_home.root, "0000dead", at, files)
    holding = sweep_home.root / sc.QUARANTINE_DIRNAME
    holding.mkdir()
    moved = sweep_home.t - sc.QUARANTINE_TTL_SECONDS - _DAY
    name = f"{time.strftime(sc._QUARANTINE_STAMP, time.gmtime(moved))}-0000dead"
    return _tree(holding, name, at, files, owner=False)


def _lines_about(caplog, tree: Path, level: int) -> list[str]:
    """The messages at *level* that name *tree*, logged on the test's own thread by any
    logger (``rmtree_force``'s too)."""
    own = threading.get_ident()
    return [
        r.getMessage()
        for r in caplog.records
        if r.thread == own and r.levelno == level and tree.name in r.getMessage()
    ]


def test_a_held_tree_is_walked_once_not_on_every_wake(sweep_home, tree_scandirs) -> None:
    t = sweep_home.t
    trees = [_tree(sweep_home.root, f"{i:08x}", t - 2 * _HOUR) for i in range(_HELD_TREES)]
    sweep_home.bound.update(tree.name for tree in trees)

    walks = []
    for wake in range(3):
        tree_scandirs["calls"] = 0
        assert sc.sweep_dead_scratch(now=t + wake * _HOUR) == 0
        walks.append(tree_scandirs["calls"])
    # Two folders per tree: the first wake lists both, the next two list none.
    assert walks == [2 * _HELD_TREES, 0, 0]
    assert all(tree.is_dir() for tree in trees)

    # Once the week has passed, each tree is walked again and reclaimed, as with no memo.
    assert sc.sweep_dead_scratch(now=t + sc._UNOWNED_IDLE_SECONDS) == _HELD_TREES
    assert not any(tree.exists() for tree in trees)


@pytest.mark.parametrize(
    ("retire", "written", "kept_at", "reclaimed_at"),
    [
        # The chat is deleted, so the hour applies again at the next wake.
        pytest.param(True, 0.5 * _HOUR, _HOUR, 1.5 * _HOUR + 1, id="binding-retired"),
        # The chat stays bound, and the week since the first walk passes.
        pytest.param(False, 6 * _DAY, 7 * _DAY, 13 * _DAY + 1, id="week-passed"),
    ],
)
def test_a_deep_write_with_an_old_mtime_is_not_deleted_early(
    sweep_home, retire: bool, written: float, kept_at: float, reclaimed_at: float
) -> None:
    t = sweep_home.t
    tree = _tree(sweep_home.root, "0000beef", t - 2 * _HOUR)
    sweep_home.bound.add(tree.name)
    assert sc.sweep_dead_scratch(now=t) == 0, "held for its binding; the walk is remembered"

    # Rewritten in place with an old mtime, as cp -p or rsync -t leave it: no folder moves.
    top = os.lstat(tree)
    deep = tree / "work" / "notes.txt"
    deep.write_text("still in use", encoding="utf-8")
    os.utime(deep, (t + written, t + written))
    assert (os.lstat(tree).st_mtime_ns, os.lstat(tree).st_ctime_ns) == (
        top.st_mtime_ns,
        top.st_ctime_ns,
    )
    if retire:
        sweep_home.bound.discard(tree.name)

    assert sc.sweep_dead_scratch(now=t + kept_at) == 0
    assert deep.read_text(encoding="utf-8") == "still in use"
    assert sc.sweep_dead_scratch(now=t + reclaimed_at) == 1, "reclaimed once that write is old"
    assert not tree.exists()


def test_a_clock_set_back_walks_a_held_tree_again(sweep_home) -> None:
    t = sweep_home.t
    tree = _tree(sweep_home.root, "0000c10c", t - 2 * _HOUR)
    deep = tree / "work" / "notes.txt"
    os.utime(deep, (t + 9.5 * _HOUR, t + 9.5 * _HOUR))

    assert sc.sweep_dead_scratch(now=t + 10 * _HOUR) == 0

    top = os.lstat(tree)
    deep.write_text("corrected clock", encoding="utf-8")
    os.utime(deep, (t, t))
    assert (os.lstat(tree).st_mtime_ns, os.lstat(tree).st_ctime_ns) == (
        top.st_mtime_ns,
        top.st_ctime_ns,
    )

    assert sc.sweep_dead_scratch(now=t + 2 * _HOUR) == 1
    assert not tree.exists()


@pytest.mark.parametrize("where", ["root", "quarantine"])
def test_a_refused_delete_is_tried_once_a_day_not_on_every_wake(
    sweep_home, caplog, where: str
) -> None:
    tree = _refused_tree(where, sweep_home)

    tries, warned = [], []
    with _deletes() as deletes, _refusing_stuck_files() as refusing, caplog.at_level(logging.DEBUG):
        for offset in (0, 2 * _HOUR, 23 * _HOUR, _DAY, _DAY + 2 * _HOUR):
            before = deletes.call_count
            caplog.clear()
            assert sc.sweep_dead_scratch(now=sweep_home.t + offset) == 0
            tries.append(deletes.call_count - before)
            warned.append(bool(_lines_about(caplog, tree, logging.WARNING)))
        assert tries == [1, 0, 0, 1, 0]
        assert warned == [True, False, False, True, False], "WARNING lines only with a try"
        assert (tree / "work" / "stuck-1.png").exists()

        refusing["on"] = False  # the file can go now, but nothing the walk reads moved
        assert sc.sweep_dead_scratch(now=sweep_home.t + 2 * _DAY - 1) == 0
        assert sc.sweep_dead_scratch(now=sweep_home.t + 2 * _DAY) == 1
    assert not tree.exists()


@pytest.mark.parametrize("where", ["root", "quarantine"])
def test_a_refused_tree_that_changes_is_tried_at_the_next_wake(
    sweep_home, caplog, where: str
) -> None:
    tree = _refused_tree(where, sweep_home)
    t = sweep_home.t

    with _deletes() as deletes, _refusing_stuck_files(), caplog.at_level(logging.DEBUG):
        assert sc.sweep_dead_scratch(now=t) == 0
        assert _lines_about(caplog, tree, logging.WARNING)
        caplog.clear()
        # Something is written after the refusal's clock reading, so the wake after it
        # has been idle an hour tries again.
        added = tree / "work" / "more.txt"
        added.write_text("x", encoding="utf-8")
        os.utime(added, (t + _HOUR, t + _HOUR))
        assert sc.sweep_dead_scratch(now=t + 3 * _HOUR) == 0
        assert sc.sweep_dead_scratch(now=t + 4 * _HOUR) == 0
    assert deletes.call_count == 2
    # The day's second refusal of the tree logs no WARNING from any logger (rmtree_force's
    # counted line is dropped), and its will-retry line is DEBUG.
    assert _lines_about(caplog, tree, logging.WARNING) == []
    assert any("will retry" in line for line in _lines_about(caplog, tree, logging.DEBUG))


def test_a_refused_delete_at_a_kill_is_left_to_the_hourly_sweep(sweep_home) -> None:
    # A Codex kill sweeps its one tree with no idle wait and holds no retry, so the hourly
    # sweep tries the tree once an hour has passed since the owner marker went back.
    tree = _refused_tree("root", sweep_home)
    t = sweep_home.t

    with _deletes() as deletes, _refusing_stuck_files():
        assert sc.sweep_dead_scratch(now=t, only=tree.name) == 0
        assert (tree / sc.OWNER_FILENAME).read_text(encoding="utf-8").split() == [str(_DEAD)]
        assert sc.sweep_dead_scratch(now=t + 2 * _HOUR) == 0
        # That hourly refusal is held for the day.
        assert sc.sweep_dead_scratch(now=t + 3 * _HOUR) == 0
    assert deletes.call_count == 2, "the kill, then the first hourly sweep past the hold"


@pytest.mark.parametrize("where", ["root", "quarantine"])
def test_a_refused_delete_waits_when_the_filesystem_stamps_past_the_clock(
    sweep_home, monkeypatch, where: str
) -> None:
    # FAT rounds a write time up to 2 s, and CPython 3.12 on Windows reads a 15.6 ms tick,
    # so what the refusal wrote can read newer than the clock read after it. Here the
    # memo's clock reads 1.5 s behind the stamps the filesystem gives.
    real = time.time
    monkeypatch.setattr(sweep_memo, "time", SimpleNamespace(time=lambda: real() - 1.5))
    tree = _refused_tree(where, sweep_home)

    with _deletes() as deletes, _refusing_stuck_files():
        assert sc.sweep_dead_scratch(now=sweep_home.t) == 0
        assert sc.sweep_dead_scratch(now=sweep_home.t + 2 * _HOUR) == 0
    assert deletes.call_count == 1, "the refusal waits the day"
    assert tree.is_dir()


@pytest.mark.parametrize("swap", [False, True], ids=["plain", "link"])
@pytest.mark.parametrize("where", ["root", "quarantine"])
def test_no_walk_runs_after_a_refused_delete(
    sweep_home, tmp_path: Path, where: str, swap: bool
) -> None:
    # The retry key is a clock reading, so nothing walks the tree after its delete: not
    # under the sweep lock, and not through a link to a folder outside scratch that a
    # process that outlived the owner swaps in for the remainder.
    tree = _refused_tree(where, sweep_home)
    outside = tmp_path / "outside"
    (outside / "deep").mkdir(parents=True)
    link = tmp_path / "link"
    make_dir_link(link, outside)  # a junction on Windows, which needs no privilege
    real_delete, real_scandir = platform_compat.rmtree_force, os.scandir
    refused, after = [], []

    def delete(path, *args, **kwargs) -> bool:
        done = real_delete(path, *args, **kwargs)
        if not done and Path(path) == tree:
            if swap:
                remainder = tmp_path / "remainder"
                os.rename(tree, remainder)  # rename-ok: stands in for a foreign process
                os.rename(link, tree)  # rename-ok: stands in for a foreign process
            refused.append(path)
        return done

    def scandir(path=".", *args, **kwargs):
        if refused and not isinstance(path, int):
            name = os.fspath(path)
            for top in (str(tree), str(outside)):
                if name == top or name.startswith(top + os.sep):
                    after.append(name)
        return real_scandir(path, *args, **kwargs)

    with (
        _deletes(delete),
        _refusing_stuck_files(),
        patch_on_this_thread("os.scandir", side_effect=scandir),
    ):
        assert sc.sweep_dead_scratch(now=sweep_home.t) == 0
    assert refused, "the delete was refused"
    assert after == []
    if swap:
        assert platform_compat.is_link_or_junction(tree) and (outside / "deep").is_dir()
        assert not (outside / sc.OWNER_FILENAME).exists()
