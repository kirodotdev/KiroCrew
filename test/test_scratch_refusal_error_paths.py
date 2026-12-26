"""A binding leaves a directory only once its owners are recorded or held.

B, of another session tree, is bound to A's directory in memory only (a join between
its hops). An error before B's owners are read must not let the directory read as
A's alone: the leaving key's refusal is held, or, when no hold fits, B stays bound.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_scratch_refusal_overflow import (
    TestARefusalPastTheBoundFailsClosedForItsDirectoryAlone as _Bound,
)
from test_subagent_scratch_tree_index import isolated_tree_bindings  # noqa: F401
from test_subagent_scratch_tree_index import scratch_root_fixture  # noqa: F401

from kiro_crew import agent_scratch_trees as trees

A, B = "dashboard:chat-1-1790000000", "dashboard:chat-2-1790000000"


class TestAnErrorBeforeTheOwnersAreReadKeepsThemCounted:
    settled_lineage = _Bound.settled_lineage
    _real_reader = _Bound._real_reader
    _directory = _Bound._directory
    _fill_the_held_refusals = _Bound._fill_the_held_refusals
    _a_is_refused = _Bound._a_is_refused

    @staticmethod
    def _first_read_fails(monkeypatch) -> None:
        real, calls = trees._read_tree_index, []

        def flaky(root):
            calls.append(root)
            if len(calls) == 1:
                raise OSError("a transient read error")
            return real(root)

        monkeypatch.setattr(trees, "_read_tree_index", flaky)

    def _shared(self, scratch_root: Path, monkeypatch) -> Path:
        self._real_reader(monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
        tree = self._directory(scratch_root)
        assert trees.record_tree(A, tree)
        trees._TREE_INDEX_LIVE[B] = tree
        return tree

    @pytest.mark.asyncio
    @pytest.mark.parametrize("full", [False, True], ids=["map-empty", "map-full"])
    async def test_a_move_that_fails_before_reading_keeps_the_directory_refused(
        self, scratch_root: Path, monkeypatch, full: bool
    ) -> None:
        tree = self._shared(scratch_root, monkeypatch)
        fresh = self._directory(scratch_root, 2)
        if full:
            self._fill_the_held_refusals(scratch_root, monkeypatch)
        with monkeypatch.context() as m:
            self._first_read_fails(m)
            assert not trees.record_tree(B, fresh)
        await self._a_is_refused(tree)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("only", [False, True], ids=["any", "only"])
    @pytest.mark.parametrize("full", [False, True], ids=["map-empty", "map-full"])
    async def test_a_retirement_that_fails_before_reading_keeps_the_directory_refused(
        self, scratch_root: Path, monkeypatch, full: bool, only: bool
    ) -> None:
        tree = self._shared(scratch_root, monkeypatch)
        if full:
            self._fill_the_held_refusals(scratch_root, monkeypatch)
        with monkeypatch.context() as m:
            self._first_read_fails(m)
            assert not trees.abandon_tree(B, only=tree if only else None)
        await self._a_is_refused(tree)

    @pytest.mark.asyncio
    async def test_a_move_onto_the_tree_its_row_already_names_marks_the_one_it_leaves(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """B's disk row names *fresh* while it is bound to A's directory in memory."""
        self._real_reader(monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
        tree, fresh = self._directory(scratch_root), self._directory(scratch_root, 2)
        assert trees.record_tree(A, tree)
        assert trees.record_tree(B, fresh)
        trees._TREE_INDEX_LIVE[B] = tree
        trees.record_tree(B, fresh)
        assert trees.former_owners(tree) == {A, B}  # durable, not only held
        await self._a_is_refused(tree)

    def test_a_sole_owner_whose_retirement_fails_is_never_handed_its_tree_back(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        tree = self._directory(scratch_root)
        assert trees.record_tree(B, tree)
        with monkeypatch.context() as m:
            self._first_read_fails(m)
            assert not trees.abandon_tree(B)
        assert trees.recorded_tree(B) is None
        assert len(trees._REFUSED_UNPERSISTED) <= 1  # one held refusal at most


def test_the_mount_check_is_unchanged_for_a_single_owner(scratch_root: Path) -> None:
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir(parents=True)
    assert trees.record_tree(A, tree)
    assert not trees.refused_across_trees(tree)
    assert trees.recorded_tree(A) == tree
