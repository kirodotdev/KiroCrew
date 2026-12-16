"""A refusal the process cannot hold refuses only its own directory.

``agent_scratch_trees`` holds a refusal in memory when its mark cannot be written,
up to ``_REFUSED_MAX_ENTRIES`` directories of ``_REFUSED_MAX_OWNERS`` owners each.
A held refusal is never dropped or evicted. One that does not fit fails closed for
its own directory: the caller leaves every binding and row of it as it is, in-memory
bindings included, so the next ownership check still sees all its owners.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from test_subagent_scratch_tree_index import isolated_tree_bindings  # noqa: F401
from test_subagent_scratch_tree_index import scratch_root_fixture  # noqa: F401
from test_subagent_scratch_tree_ownership import (
    TestAResumeNeverRemountsAnotherTreesDirectory as _Ownership,
)

from kiro_crew import agent_scratch_trees as trees

A, B = "dashboard:chat-1-1790000000", "dashboard:chat-2-1790000000"


class TestARefusalPastTheBoundFailsClosedForItsDirectoryAlone:
    settled_lineage = _Ownership.settled_lineage
    _real_reader = _Ownership._real_reader

    def _directory(self, scratch_root: Path, n: int = 1) -> Path:
        tree = scratch_root / f"dashboard-chat-{n}-abcdef0{n}"
        tree.mkdir(parents=True)
        return tree

    def _fill_the_held_refusals(self, scratch_root: Path, monkeypatch) -> list[Path]:
        """Two directories whose marks could not be written fill the held refusals."""
        monkeypatch.setattr(trees, "_REFUSED_MAX_ENTRIES", 2)
        real = trees._write_marks
        monkeypatch.setattr(trees, "_write_marks", lambda root, marks, former=None: False)
        held = [self._directory(scratch_root, n) for n in (7, 8)]
        for n, d in enumerate(held):
            trees.quarantine_tree(d, frozenset({f"dashboard:chat-x{n}", f"dashboard:chat-y{n}"}))
        monkeypatch.setattr(trees, "_write_marks", real)
        assert set(trees._REFUSED_UNPERSISTED) == {d.name for d in held}
        return held

    @staticmethod
    def _writes_fail(monkeypatch) -> None:
        def failing_write(path, payload):
            raise OSError("the disk refuses writes")

        monkeypatch.setattr(trees, "atomic_write", failing_write)

    async def _a_is_refused(self, tree: Path) -> None:
        from kiro_crew.session_allocation_parts import companions, scratch_ownership

        assert await companions.admit_shared_scratch(tree) is None
        assert await scratch_ownership._recorded_tree_of_own_session_tree(A, MagicMock()) is None

    @pytest.mark.asyncio
    async def test_an_unrelated_single_owner_directory_stays_mountable(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """The map is full and one more refusal arrives: a chat resuming the directory
        only it owns rejoins it, and a spawn on its behalf mounts it."""
        from kiro_crew.session_allocation_parts import companions, scratch_ownership

        self._real_reader(monkeypatch, {"chat-1-1790000000": ""})
        tree = self._directory(scratch_root)
        assert trees.record_tree(A, tree)
        held = self._fill_the_held_refusals(scratch_root, monkeypatch)
        monkeypatch.setattr(trees, "_write_marks", lambda root, marks, former=None: False)
        one_more = self._directory(scratch_root, 9)
        assert not trees.quarantine_tree(one_more, frozenset({"dashboard:chat-9"}))
        assert one_more.name not in trees._REFUSED_UNPERSISTED
        assert all(trees.refused_across_trees(d) for d in held)  # none evicted
        trees._TREE_INDEX_LIVE.clear()
        assert await scratch_ownership._recorded_tree_of_own_session_tree(A, MagicMock()) == tree
        assert not trees.refused_across_trees(tree)
        assert await companions.admit_shared_scratch(tree) == tree

    @pytest.mark.asyncio
    async def test_a_retirement_that_cannot_hold_keeps_a_co_owner_bound_only_in_memory(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """B is bound to A's directory in memory with no index or owner-file row (a
        join between its hops). A two-tree retirement then fails every write with the
        map full: B stays bound, so A neither mounts nor resumes the directory."""
        self._real_reader(monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
        tree = self._directory(scratch_root)
        assert trees.record_tree(A, tree)
        trees._TREE_INDEX_LIVE[B] = tree
        self._fill_the_held_refusals(scratch_root, monkeypatch)
        self._writes_fail(monkeypatch)
        assert not trees.abandon_tree_all(tree, frozenset({A, B}))
        await self._a_is_refused(tree)
        assert trees._TREE_INDEX_LIVE.get(B) == tree

    @pytest.mark.asyncio
    async def test_a_rolled_back_join_that_cannot_hold_keeps_its_binding(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """B's join to A's directory is rolled back (``abandon_tree``) while every write
        fails and the map is full: B's in-memory binding stays as its only record, so
        A neither mounts nor resumes the directory."""
        self._real_reader(monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
        tree = self._directory(scratch_root)
        assert trees.record_tree(A, tree)
        trees._TREE_INDEX_LIVE[B] = tree
        self._fill_the_held_refusals(scratch_root, monkeypatch)
        self._writes_fail(monkeypatch)
        assert not trees.abandon_tree(B)
        await self._a_is_refused(tree)
        assert trees._TREE_INDEX_LIVE.get(B) == tree

    @pytest.mark.asyncio
    async def test_a_move_that_cannot_hold_keeps_the_binding_it_was_leaving(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """B, bound to A's directory in memory only, moves to a fresh directory while
        every write fails and the map is full: B stays bound to the directory it was
        leaving, so A neither mounts nor resumes it."""
        self._real_reader(monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
        tree = self._directory(scratch_root)
        fresh = self._directory(scratch_root, 2)
        assert trees.record_tree(A, tree)
        trees._TREE_INDEX_LIVE[B] = tree
        self._fill_the_held_refusals(scratch_root, monkeypatch)
        self._writes_fail(monkeypatch)
        assert not trees.record_tree(B, fresh)
        await self._a_is_refused(tree)
        assert trees._TREE_INDEX_LIVE.get(B) == tree

    @pytest.mark.asyncio
    async def test_a_move_that_must_keep_its_binding_says_the_files_are_untouched(
        self, scratch_root: Path, monkeypatch, caplog
    ) -> None:
        """A and B share D on disk; with the map full and the disk refusing writes,
        B's move to a fresh directory keeps B bound to D as D's record, and the log
        says D's staged files are untouched."""
        import logging

        tree = self._directory(scratch_root)
        fresh = self._directory(scratch_root, 2)
        assert trees.record_tree(A, tree)
        assert trees.record_tree(B, tree)
        self._fill_the_held_refusals(scratch_root, monkeypatch)
        monkeypatch.setattr(trees, "_HOLDS_FULL_WARNED", False, raising=False)
        self._writes_fail(monkeypatch)
        with caplog.at_level(logging.WARNING, logger="kiro_crew.agent_scratch_trees"):
            assert not trees.record_tree(B, fresh)
        assert trees._TREE_INDEX_LIVE.get(B) == tree
        assert any("untouched on disk" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_a_join_while_index_reads_fail_is_recorded_or_refused(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """A owns T through the index. B, bound to an older directory in memory only,
        joins T while the map is full and every index read fails: the join either
        records B as an owner of T or fails, so once reads recover T is refused."""
        from types import SimpleNamespace

        from kiro_crew.session_allocation_parts import get_or_create

        self._real_reader(monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
        old = self._directory(scratch_root)
        target = self._directory(scratch_root, 2)
        assert trees.record_tree(A, target)
        trees._TREE_INDEX_LIVE.pop(A)  # a restart: A is recorded on disk only
        trees._TREE_INDEX_LIVE[B] = old
        self._fill_the_held_refusals(scratch_root, monkeypatch)
        real_read = trees._read_tree_index

        def failing_read(root, *args, **kwargs):
            raise OSError("transient read error")

        monkeypatch.setattr(trees, "_read_tree_index", failing_read)
        owner = SimpleNamespace(_deps=SimpleNamespace(logger=MagicMock()))
        result = await get_or_create._record_scratch_tree(owner, B, target)
        monkeypatch.setattr(trees, "_read_tree_index", real_read)
        # "unrecorded" fails the allocation, so B never runs in T.
        assert result == "unrecorded" or B in trees.keys_on_tree(target)
        if result != "unrecorded":
            await self._a_is_refused(target)

    def test_held_refusals_stay_within_their_bounds(self, scratch_root: Path, monkeypatch) -> None:
        """However many refusals fail to persist, the map holds at most the entry bound
        and each entry at most the owner bound."""
        monkeypatch.setattr(trees, "_REFUSED_MAX_ENTRIES", 3)
        monkeypatch.setattr(trees, "_REFUSED_MAX_OWNERS", 2)
        monkeypatch.setattr(trees, "_write_marks", lambda root, marks, former=None: False)
        for n in range(6):
            d = self._directory(scratch_root, n)
            trees.quarantine_tree(d, frozenset({f"dashboard:chat-{n}"}))
            trees.quarantine_tree(d, frozenset({f"dashboard:chat-{n}b", f"dashboard:chat-{n}c"}))
        assert len(trees._REFUSED_UNPERSISTED) == 3
        assert all(len(v) <= 2 for v in trees._REFUSED_UNPERSISTED.values())
