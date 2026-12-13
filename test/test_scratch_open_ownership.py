"""A mount weighs every binding owner, an unreadable index is never rewritten, and the
per-test floor forgets the spawn parents of live bindings.

A dashboard chat and its worker can share a scratch directory with no former-owner or
retained row; when the worker is released into a tree of its own, only the ownership
resolver can tell, so a mount of a directory with two or more binding owners asks it.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from conftest_resets_scratch import _forget_unpersisted_scratch_refusals
from test_subagent_scratch_tree_index import isolated_tree_bindings  # noqa: F401
from test_subagent_scratch_tree_index import scratch_root_fixture  # noqa: F401
from test_subagent_scratch_tree_ownership import (
    TestAResumeNeverRemountsAnotherTreesDirectory as _Ownership,
)

from kiro_crew import agent_scratch_trees as trees

A, B = "dashboard:chat-1-1790000000", "dashboard:chat-2-1790000000"
_real_reader = _Ownership._real_reader


def _directory(scratch_root: Path) -> Path:
    scratch_root.mkdir(parents=True, exist_ok=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    (tree / "staged.txt").write_text("B's file")
    return tree


@pytest.mark.asyncio
@pytest.mark.parametrize("released", [True, False])
async def test_a_worker_released_into_its_own_tree_refuses_the_unmarked_directory(
    scratch_root: Path, monkeypatch, released: bool
) -> None:
    """A and its worker B record D with no row of any kind; B's session_release moves
    it to a tree of its own. Every mount seam's check then refuses D; while B stays in
    A's tree, D still mounts."""
    from kiro_crew.session_allocation_parts import companions, scratch_ownership

    assert scratch_ownership  # installs the resolver the mount seams call
    _real_reader(
        None, monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": "chat-1-1790000000"}
    )
    tree = _directory(scratch_root)
    for key in (A, B):
        assert trees.record_tree(key, tree)
    assert trees.former_owners(tree) is None and not trees._retained_owners(tree)
    if released:  # session_release: B's tree changes, the scratch rows do not
        _real_reader(None, monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
    mounts = await trees.resolve_open_ownership(tree)
    assert mounts is not released
    assert (await companions.admit_shared_scratch(tree) == tree) is not released
    assert trees.refused_across_trees(tree) is released
    assert (tree / "staged.txt").read_text() == "B's file"


@pytest.mark.asyncio
async def test_a_single_owner_mount_never_asks_the_resolver(
    scratch_root: Path, monkeypatch
) -> None:
    tree = _directory(scratch_root)
    assert trees.record_tree(A, tree)

    async def resolver(path: Path) -> bool:
        raise AssertionError("a single-owner directory has no open question")

    monkeypatch.setattr(trees, "_OWNERSHIP_RESOLVER", resolver)
    assert await trees.resolve_open_ownership(tree)


@pytest.mark.asyncio
async def test_a_malformed_index_is_left_byte_identical_and_the_binding_refused(
    scratch_root: Path,
) -> None:
    """D was quarantined, then the index stopped parsing. A fresh chat's binding must
    not rewrite it from the lenient read, which would erase D's mark."""
    from kiro_crew.session_allocation_parts import get_or_create

    tree = _directory(scratch_root)
    for key in (A, B):
        assert trees.record_tree(key, tree)
    assert trees.quarantine_tree(tree, frozenset({A, B}))
    index = scratch_root / trees.TREE_INDEX_FILENAME
    # Truncated: it does not parse, and the mark is still in it.
    index.write_bytes(index.read_bytes()[:-1])
    before = index.read_bytes()
    fresh = scratch_root / "dashboard-chat-3-abcdef03"
    fresh.mkdir()
    assert not trees.record_tree("dashboard:chat-3-1790000000", fresh)
    trees._TREE_INDEX_LIVE.clear()
    # The allocation takes the path an index write failure takes: a sole owner
    # keeps its in-memory binding, persisted nowhere, with the warning logged.
    owner = SimpleNamespace(_deps=SimpleNamespace(logger=MagicMock()))
    d = "dashboard:chat-4-1790000000"
    assert await get_or_create._record_scratch_tree(owner, d, fresh) == "kept"
    owner._deps.logger.warning.assert_called()
    assert index.read_bytes() == before
    assert b"quarantine" in before


def test_the_per_test_floor_forgets_live_spawn_parents() -> None:
    """A parent one test recorded never reaches the next test's owner file."""
    trees._TREE_INDEX_LIVE_PARENTS["subagent:worker"] = A
    guard = _forget_unpersisted_scratch_refusals()
    next(guard)
    assert trees._TREE_INDEX_LIVE_PARENTS == {}
    trees._TREE_INDEX_LIVE_PARENTS["subagent:worker"] = A
    with pytest.raises(StopIteration):
        next(guard)
    assert trees._TREE_INDEX_LIVE_PARENTS == {}


def test_a_retirement_marks_an_owner_recorded_after_the_resolver_read(scratch_root: Path) -> None:
    """The resolver read A and B; while it awaited the lineage, C joined D and a key
    E had left a former-owner row. The retirement marks C and E too, so neither loses
    the evidence of what it staged in D."""
    tree = _directory(scratch_root)
    for key in (A, B):
        assert trees.record_tree(key, tree)
    snapshot = trees.keys_on_tree(tree)  # the resolver's read: {A, B}
    c, e = "dashboard:chat-3-1790000000", "dashboard:chat-5-1790000000"
    assert trees.record_tree(c, tree)  # recorded during the lineage wait
    with trees._TREE_INDEX_LOCK:
        former = {**trees._read_former(scratch_root), tree.name: frozenset({e})}
        assert trees._write_marks(scratch_root, trees._marks_locked(scratch_root), former=former)
    assert trees.former_owners(tree) == frozenset({e})
    assert trees.abandon_tree_all(tree, snapshot)
    assert {A, B, c, e} <= trees.quarantined_keys(tree)
    assert trees.former_owners(tree) is None


def test_a_retirement_that_cannot_be_written_holds_every_owner(
    scratch_root: Path, monkeypatch
) -> None:
    tree = _directory(scratch_root)
    for key in (A, B):
        assert trees.record_tree(key, tree)
    snapshot = trees.keys_on_tree(tree)
    c = "dashboard:chat-3-1790000000"
    assert trees.record_tree(c, tree)
    real_payload = trees._index_payload

    def too_big(*args, **kwargs):
        return real_payload(*args, **kwargs) + " " * trees._TREE_INDEX_MAX_BYTES

    monkeypatch.setattr(trees, "_index_payload", too_big)
    assert not trees.abandon_tree_all(tree, snapshot)
    assert c in trees.held_refusal(tree)
    assert c in trees._read_owners(scratch_root)["refused"][tree.name]


def test_a_quarantine_after_a_failed_retirement_keeps_the_held_owner(
    scratch_root: Path, monkeypatch
) -> None:
    """A and B are recorded on D and C is bound only in memory. The retirement cannot
    be written (the mark with C does not fit, and the owner file takes no row), so
    C is held in this process; the fallback quarantine of the resolver's {A, B} then
    writes a mark that carries C too before it lets the held refusal go."""
    tree = _directory(scratch_root)
    for key in (A, B):
        assert trees.record_tree(key, tree)
    c = "dashboard:chat-3-1790000000"
    trees._TREE_INDEX_LIVE[c] = tree  # its index write failed
    real_payload = trees._index_payload

    def too_big_with_c(root, rows, marks=None, **kwargs):
        payload = real_payload(root, rows, marks, **kwargs)
        if marks is not None and c in marks.get(tree.name, frozenset()):
            return payload + " " * trees._TREE_INDEX_MAX_BYTES
        return payload

    monkeypatch.setattr(trees, "_index_payload", too_big_with_c)
    monkeypatch.setattr(trees, "_write_owner_row", lambda *args, **kwargs: False)
    assert not trees.abandon_tree_all(tree, frozenset({A, B}))
    assert c in trees.held_refusal(tree)
    monkeypatch.setattr(trees, "_index_payload", real_payload)
    assert trees.quarantine_tree(tree, frozenset({A, B}))
    assert c in trees.quarantined_keys(tree)
