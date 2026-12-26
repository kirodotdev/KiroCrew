"""The quarantine pass skips the strip walk of a tree unchanged since a complete strip.

The invariant (``agent_scratch._strip_unless_unchanged``): a young quarantined tree
is walked in full at least once per ``_STRIP_RECHECK_SECONDS`` of sweep time, and on
the first sweep after its top folder changes or after a strip that was not complete.
So a change below the top folder is stripped within that period, never missed.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from kiro_crew import agent_scratch as sc
from kiro_crew import platform_compat

HOUR = 3600.0
#: The recheck period the invariant promises (``agent_scratch._STRIP_RECHECK_SECONDS``).
DAY = 24 * HOUR


@pytest.fixture
def holding(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(sc, "config_dir", lambda: home)
    sc.quarantine_dir().mkdir(parents=True)
    return sc.quarantine_dir()


@pytest.fixture
def walks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The trees each pass walked, in order."""
    walked: list[str] = []
    real = sc._strip_regenerable

    def counting(tree: Path) -> bool:
        walked.append(tree.name)
        return real(tree)

    monkeypatch.setattr(sc, "_strip_regenerable", counting)
    return walked


@pytest.fixture
def settled(monkeypatch: pytest.MonkeyPatch) -> None:
    # The trees are made by the test a moment before the pass; with no settle
    # window the pass marks them. Their top mtime is set an hour back, so a later
    # change at the top gives a different mtime whatever the clock's granularity.
    monkeypatch.setattr(  # flake-ok: compared with folder times, never waited for
        sc, "_STRIP_MARK_SETTLE_SECONDS", float("-inf"), raising=False
    )


def _tree(holding: Path, name: str, now: float) -> Path:
    tree = holding / f"{time.strftime(sc._QUARANTINE_STAMP, time.gmtime(now))}-{name}"
    (tree / "clone" / ".git" / "objects").mkdir(parents=True)
    (tree / "clone" / ".git" / "refs").mkdir()
    (tree / "clone" / "src").mkdir()
    (tree / "clone" / "src" / "work.py").write_text("work\n")
    _age_top(tree)
    return tree


def _age_top(tree: Path) -> None:
    old = time.time() - HOUR
    os.utime(tree, (old, old))


def _rebuildable(at: Path) -> Path:
    (at / "node_modules" / "dep").mkdir(parents=True)
    (at / "node_modules" / "dep" / "index.js").write_text("rebuilt\n")
    return at / "node_modules"


@pytest.mark.usefixtures("settled")
def test_an_unchanged_tree_is_walked_once_a_day_not_every_sweep(
    holding: Path, walks: list[str]
) -> None:
    now = time.time()
    tree = _tree(holding, "aaaa0001", now)
    for hour in range(24):
        sc._expire_quarantine(now + hour * HOUR)
    assert walks == [tree.name]
    sc._expire_quarantine(now + 24 * HOUR)
    assert walks == [tree.name, tree.name]


@pytest.mark.usefixtures("settled")
def test_a_nested_change_is_stripped_within_the_recheck_period(
    holding: Path, walks: list[str]
) -> None:
    now = time.time()
    tree = _tree(holding, "aaaa0002", now)
    sc._expire_quarantine(now)
    installed = _rebuildable(tree / "clone" / "src")  # moves only clone/src's times

    sc._expire_quarantine(now + HOUR)
    assert installed.exists()  # the top folder is unchanged, so this sweep skips it
    sc._expire_quarantine(now + DAY)
    assert not installed.exists()
    assert (tree / "clone" / "src" / "work.py").read_text() == "work\n"
    assert len(walks) == 2


@pytest.mark.usefixtures("settled")
def test_a_change_at_the_top_is_stripped_on_the_next_sweep(holding: Path, walks: list[str]) -> None:
    now = time.time()
    tree = _tree(holding, "aaaa0003", now)
    sc._expire_quarantine(now)
    installed = _rebuildable(tree)

    sc._expire_quarantine(now + HOUR)
    assert not installed.exists()
    assert len(walks) == 2


@pytest.mark.usefixtures("settled")
def test_a_new_tree_is_walked_while_an_unchanged_one_is_skipped(
    holding: Path, walks: list[str]
) -> None:
    now = time.time()
    first = _tree(holding, "aaaa0004", now)
    sc._expire_quarantine(now)
    second = _tree(holding, "aaaa0005", now + HOUR)
    installed = _rebuildable(second / "clone")

    sc._expire_quarantine(now + HOUR)
    assert walks == [first.name, second.name]
    assert not installed.exists()


@pytest.mark.usefixtures("settled")
def test_a_deleted_tree_drops_its_mark_and_a_tree_made_in_its_place_is_walked(
    holding: Path, walks: list[str]
) -> None:
    now = time.time()
    tree = _tree(holding, "aaaa0006", now)
    sc._expire_quarantine(now)
    platform_compat.rmtree_force(tree)

    sc._expire_quarantine(now + HOUR)
    remade = _tree(holding, "aaaa0006", now)
    assert remade == tree
    installed = _rebuildable(remade / "clone" / "src")
    sc._expire_quarantine(now + 2 * HOUR)
    assert not installed.exists()
    assert len(walks) == 2


@pytest.mark.usefixtures("settled")
def test_a_link_added_at_the_top_starts_a_walk_that_keeps_it_unfollowed(
    holding: Path, walks: list[str], tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    _rebuildable(outside)
    now = time.time()
    tree = _tree(holding, "aaaa0007", now)
    sc._expire_quarantine(now)
    try:
        os.symlink(outside / "node_modules", tree / "node_modules", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot make a symlink")

    sc._expire_quarantine(now + HOUR)
    assert len(walks) == 2
    assert os.path.islink(tree / "node_modules")
    assert (outside / "node_modules" / "dep" / "index.js").exists()


@pytest.mark.usefixtures("settled")
def test_a_strip_that_could_not_remove_an_entry_is_walked_again_next_sweep(
    holding: Path, walks: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.time()
    tree = _tree(holding, "aaaa0008", now)
    installed = _rebuildable(tree / "clone" / "src")
    _age_top(tree)
    real = platform_compat.rmtree_force

    def refuse(path, *, failures=None, **kwargs):  # type: ignore[no-untyped-def]
        if failures is not None:
            failures.append(str(path))
        return False

    monkeypatch.setattr(platform_compat, "rmtree_force", refuse)
    sc._expire_quarantine(now)
    assert installed.exists()
    monkeypatch.setattr(platform_compat, "rmtree_force", real)

    sc._expire_quarantine(now + HOUR)
    assert not installed.exists()
    assert len(walks) == 2


@pytest.mark.usefixtures("settled")
def test_a_strip_that_removes_an_entry_is_walked_again_before_it_is_marked(
    holding: Path, walks: list[str]
) -> None:
    now = time.time()
    tree = _tree(holding, "aaaa0010", now)
    installed = _rebuildable(tree / "clone" / "src")
    _age_top(tree)

    sc._expire_quarantine(now)
    assert not installed.exists()
    sc._expire_quarantine(now + HOUR)
    assert walks == [tree.name, tree.name]

    sc._expire_quarantine(now + 2 * HOUR)
    assert walks == [tree.name, tree.name]


def test_a_top_folder_changed_within_the_settle_window_is_not_marked(
    holding: Path, walks: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A window no test run outlasts, so a slow host cannot carry the tree past it.
    monkeypatch.setattr(  # flake-ok: compared with folder times, never waited for
        sc, "_STRIP_MARK_SETTLE_SECONDS", 10 * 365 * DAY, raising=False
    )
    now = time.time()
    tree = _tree(holding, "aaaa0009", now)

    sc._expire_quarantine(now)
    sc._expire_quarantine(now + HOUR)
    assert walks == [tree.name, tree.name]
