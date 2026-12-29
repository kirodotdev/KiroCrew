"""A resumed chat keeps its scratch tree, or is told the new path when it cannot.

The sweep keeps a tree a session binding names past its dead owner for the unowned
idle wait, not the hour, so a chat resumed later rejoins it. When a resume still
starts in a fresh tree, the chat's next turn carries one ``[SCRATCH MOVED]`` line.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import agent_scratch as sc
from kiro_crew import agent_scratch_trees as trees
from kiro_crew.context_assembly import scratch_moved
from kiro_crew.session_allocation_parts.scratch_cwd import _note_moved_scratch

_KEY = "dashboard:chat-resume"
_DEAD_PID = 2**22 - 1  # almost surely no live process group


@pytest.fixture
def scratch_root(monkeypatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(sc, "config_dir", lambda: home)
    return home / "scratch"


def _age(tree: Path, seconds: float) -> None:
    past = time.time() - seconds
    for path in (*tree.rglob("*"), tree):
        os.utime(path, (past, past), follow_symlinks=False)


def _dead_tree(label: str) -> Path:
    tree = sc.allocate_scratch(label)
    sc.record_owner(tree, _DEAD_PID)
    (tree / "plan.md").write_text("the plan the user is commenting on\n")
    return tree


def test_a_bound_tree_outlives_its_dead_process_for_the_resume(scratch_root: Path) -> None:
    tree = _dead_tree("chat")
    assert trees.record_tree(_KEY, tree)
    _age(tree, 2 * sc._UNOWNED_GRACE_SECONDS)

    sc.sweep_dead_scratch()

    assert (tree / "plan.md").exists(), "the chat's own file is gone before it resumed"
    assert trees.recorded_tree(_KEY) == tree, "the resume gets a new scratch id"


def test_a_bound_tree_is_reclaimed_after_the_unowned_idle_wait(scratch_root: Path) -> None:
    tree = _dead_tree("chat")
    assert trees.record_tree(_KEY, tree)
    _age(tree, 2 * sc._UNOWNED_GRACE_SECONDS)

    assert sc.sweep_dead_scratch(now=time.time() + sc._UNOWNED_IDLE_SECONDS) == 1
    assert not tree.exists()


def test_an_unbound_tree_keeps_the_hour(scratch_root: Path) -> None:
    bound, unbound = _dead_tree("bound"), _dead_tree("unbound")
    assert trees.record_tree(_KEY, bound)
    for tree in (bound, unbound):
        _age(tree, 2 * sc._UNOWNED_GRACE_SECONDS)

    assert sc.sweep_dead_scratch() == 1
    assert bound.exists() and not unbound.exists()


def test_a_retired_binding_gives_the_tree_back_to_the_hour(scratch_root: Path) -> None:
    tree = _dead_tree("chat")
    assert trees.record_tree(_KEY, tree)
    assert trees.abandon_tree(_KEY)  # the chat was deleted
    _age(tree, 2 * sc._UNOWNED_GRACE_SECONDS)

    assert sc.sweep_dead_scratch() == 1


def test_previous_tree_survives_the_prune_of_a_reclaimed_binding(scratch_root: Path) -> None:
    tree = _dead_tree("chat")
    assert trees.record_tree(_KEY, tree)
    _age(tree, 2 * sc._UNOWNED_GRACE_SECONDS)
    assert sc.sweep_dead_scratch(now=time.time() + sc._UNOWNED_IDLE_SECONDS) == 1
    # Another chat's write prunes the binding whose tree is gone.
    assert trees.record_tree("dashboard:other", sc.allocate_scratch("other"))

    assert trees.recorded_tree(_KEY) is None
    assert trees.previous_tree(_KEY) == tree

    fresh = sc.allocate_scratch("fresh")
    assert trees.record_tree(_KEY, fresh)
    assert trees.previous_tree(_KEY) == fresh, "a new binding leaves nothing to tell"


def test_a_resume_in_a_new_tree_tells_the_next_turn_once(scratch_root: Path) -> None:
    old, new = scratch_root / "old-tree", scratch_root / "new-tree"
    _note_moved_scratch(_KEY, old, SimpleNamespace(work_scratch_dir=new))

    block = scratch_moved.turn_block(_KEY)
    assert block.startswith(scratch_moved.SCRATCH_MOVED_HEADER)
    assert str(new) in block and str(old) in block and str(sc.rescue_dir()) in block
    scratch_moved.settle(_KEY, landed=False)
    assert scratch_moved.turn_block(_KEY) == block, "a turn that did not land is told again"
    scratch_moved.settle(_KEY, landed=True)
    assert scratch_moved.turn_block(_KEY) == ""


def test_a_resume_that_rejoined_its_tree_tells_nothing(scratch_root: Path) -> None:
    tree = scratch_root / "same-tree"
    _note_moved_scratch(_KEY, tree, SimpleNamespace(work_scratch_dir=tree))
    _note_moved_scratch(_KEY, None, SimpleNamespace(work_scratch_dir=tree))

    assert scratch_moved.turn_block(_KEY) == ""
