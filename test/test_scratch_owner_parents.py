"""An owner row written for a binding the index could not take keeps its spawn parent.

A dedicated subagent shares its parent's scratch directory. When the index refuses
the subagent's binding, the owner file records it instead; once its run record is
pruned and the gateway restarts, the parent's resume places the subagent by the
parent that row carries, so the parent's own directory is not quarantined.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from named_cases_helpers import named_cases
from test_subagent_scratch_tree_index import isolated_tree_bindings  # noqa: F401
from test_subagent_scratch_tree_index import scratch_root_fixture  # noqa: F401
from test_subagent_scratch_tree_ownership import (
    TestAResumeNeverRemountsAnotherTreesDirectory as _Ownership,
)

from kiro_crew import agent_scratch_trees as trees

CHAT, WORKER = "dashboard:chat-1-1790000000", "subagent:worker"
_real_reader = _Ownership._real_reader


def _restart(monkeypatch) -> None:
    """A gateway restart: every process-local binding and guard starts empty."""
    for name, empty in (
        ("_TREE_INDEX_LIVE", {}),
        ("_TREE_INDEX_LIVE_PARENTS", {}),
        ("_TREE_INDEX_TICKETS", {}),
        ("_TREE_INDEX_UNPERSISTED", set()),
        ("_TREE_INDEX_RETIRED_TICKET", -1),
        ("_TREE_INDEX_DISK_SNAPSHOT", None),
    ):
        monkeypatch.setattr(trees, name, empty, raising=False)


def _owner() -> SimpleNamespace:
    return SimpleNamespace(_deps=SimpleNamespace(logger=MagicMock()))


async def _subagent_refused_by_the_index(scratch_root: Path, monkeypatch, records: dict) -> Path:
    """CHAT owns D in the index; WORKER joins D for CHAT while the index is at its cap."""
    from kiro_crew import subagent_persistence
    from kiro_crew.session_allocation_parts import get_or_create

    _real_reader(None, monkeypatch, {"chat-1-1790000000": ""})
    monkeypatch.setattr(subagent_persistence, "read_state", records.get)
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    (tree / "staged.txt").write_text("chat-1's file")
    assert trees.record_tree(CHAT, tree)
    monkeypatch.setattr(trees, "_TREE_INDEX_MAX_ENTRIES", 1)  # the index is at its cap
    result = await get_or_create._record_scratch_tree(_owner(), WORKER, tree, CHAT)
    assert result == "retire" and WORKER in trees.keys_on_tree(tree)
    monkeypatch.setattr(trees, "_TREE_INDEX_MAX_ENTRIES", 4096)
    return tree


@pytest.mark.asyncio
async def test_a_parent_keeps_its_directory_after_its_capped_subagents_record_is_pruned(
    scratch_root: Path, monkeypatch
) -> None:
    from kiro_crew.session_allocation_parts import scratch_ownership

    tree = await _subagent_refused_by_the_index(scratch_root, monkeypatch, {})  # pruned
    _restart(monkeypatch)
    found = await scratch_ownership._recorded_tree_of_own_session_tree(CHAT, MagicMock())
    assert trees.quarantined_keys(tree) is None
    assert found == tree
    assert trees.recorded_parent(WORKER) == CHAT
    assert (tree / "staged.txt").read_text() == "chat-1's file"


@pytest.mark.asyncio
async def test_a_backfill_writes_the_parent_to_the_owner_row(
    scratch_root: Path, monkeypatch
) -> None:
    """An owner row written with no parent gets the one the live run record names."""
    from kiro_crew.session_allocation_parts import scratch_ownership

    records = {"worker": {"parent_session": CHAT}}
    tree = await _subagent_refused_by_the_index(scratch_root, monkeypatch, records)
    path = scratch_root / trees.OWNERS_FILENAME
    doc = json.loads(path.read_text())
    doc.pop("parents", None)  # as this PR's earlier head wrote it
    path.write_text(json.dumps(doc))
    assert trees.recorded_parent(WORKER) is None
    _restart(monkeypatch)
    assert await scratch_ownership._recorded_tree_of_own_session_tree(CHAT, MagicMock()) == tree
    assert trees.recorded_parent(WORKER) == CHAT  # backfilled while the record existed
    records.clear()  # the run record is pruned
    _restart(monkeypatch)
    assert await scratch_ownership._recorded_tree_of_own_session_tree(CHAT, MagicMock()) == tree
    assert trees.quarantined_keys(tree) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "store, case",
    [(None, "no task store is open"), ({}, "the task store has no row")],
    ids=["no_store", "no_row"],
)
async def test_an_owner_row_without_a_parent_still_reads_as_before(
    scratch_root: Path, monkeypatch, store, case: str
) -> None:
    """A file with no ``parents`` section names the same owners and no parent, so
    a pruned subagent with no parent still quarantines, as on the earlier head."""
    from kiro_crew.session_allocation_parts import scratch_ownership
    from kiro_crew.taskq import dependency

    held = None if store is None else SimpleNamespace(_store=SimpleNamespace(get=store.get))
    monkeypatch.setattr(dependency, "_current", held)
    tree = await _subagent_refused_by_the_index(scratch_root, monkeypatch, {})
    path = scratch_root / trees.OWNERS_FILENAME
    doc = json.loads(path.read_text())
    doc.pop("parents", None)
    path.write_text(json.dumps(doc))
    assert trees._read_owners(scratch_root)["owner"][tree.name] == frozenset({WORKER})
    assert trees.recorded_parent(WORKER) is None
    _restart(monkeypatch)
    log = MagicMock()
    assert await scratch_ownership._recorded_tree_of_own_session_tree(CHAT, log) is None
    assert trees.quarantined_keys(tree) is not None
    # The one-time fresh start says which owner nothing places, and where the files are.
    named = [c.args for c in log.warning.call_args_list if "task row" in c.args[0]]
    assert named and named[0][2] == tree and named[0][3] == WORKER
    assert named[0][4].startswith(case)  # which of the two left it unplaced


def _legacy_binding(scratch_root: Path, monkeypatch, task_session: str) -> Path:
    """CHAT and WORKER bound to D by a build before parent rows were written: no
    parent row, the run record pruned, and the task store's row for the run
    accepted under *task_session*."""
    from kiro_crew import subagent_persistence
    from kiro_crew.taskq import dependency

    _real_reader(None, monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
    monkeypatch.setattr(subagent_persistence, "read_state", {}.get)
    rows = {"worker": SimpleNamespace(session_key=task_session, kind="subagent")}
    store = SimpleNamespace(get=rows.get)
    monkeypatch.setattr(dependency, "_current", SimpleNamespace(_store=store))
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    (tree / "staged.txt").write_text("chat-1's file")
    assert trees.record_tree(CHAT, tree) and trees.record_tree(WORKER, tree)
    assert trees.recorded_parent(WORKER) is None
    _restart(monkeypatch)
    return tree


@pytest.mark.asyncio
async def test_a_legacy_binding_is_placed_by_its_task_row(scratch_root: Path, monkeypatch) -> None:
    """An upgrade keeps CHAT's directory: the task row names CHAT as WORKER's spawner."""
    from kiro_crew.session_allocation_parts import scratch_ownership

    tree = _legacy_binding(scratch_root, monkeypatch, CHAT)
    assert await scratch_ownership._recorded_tree_of_own_session_tree(CHAT, MagicMock()) == tree
    assert trees.quarantined_keys(tree) is None
    assert (tree / "staged.txt").read_text() == "chat-1's file"


@pytest.mark.asyncio
async def test_a_legacy_binding_whose_task_row_names_another_tree_still_quarantines(
    scratch_root: Path, monkeypatch
) -> None:
    """The task row is a claim: one naming another chat does not place WORKER with CHAT."""
    from kiro_crew.session_allocation_parts import scratch_ownership

    tree = _legacy_binding(scratch_root, monkeypatch, "dashboard:chat-2-1790000000")
    assert await scratch_ownership._recorded_tree_of_own_session_tree(CHAT, MagicMock()) is None
    assert trees.quarantined_keys(tree) is not None


@pytest.mark.asyncio
async def test_a_task_row_of_another_kind_places_nothing(scratch_root: Path, monkeypatch) -> None:
    """Only a subagent row names a spawner: a row of another kind under the run's id
    does not place WORKER with CHAT."""
    from kiro_crew.session_allocation_parts import scratch_ownership

    tree = _legacy_binding(scratch_root, monkeypatch, CHAT)
    from kiro_crew.taskq import dependency

    dependency._current._store.get("worker").kind = "app"
    assert await scratch_ownership._recorded_tree_of_own_session_tree(CHAT, MagicMock()) is None
    assert trees.quarantined_keys(tree) is not None


def test_the_prune_backfills_the_record_read_under_its_locks(
    scratch_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """A parent written between the prune's first read and its locked read is the one kept."""
    import time

    from kiro_crew import subagent_persistence as sp

    monkeypatch.setattr(sp, "_SUBAGENTS_DIR", tmp_path / "subagents")
    (tmp_path / "subagents").mkdir()
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    assert trees.record_tree(CHAT, tree) and trees.record_tree(WORKER, tree)
    sp.create_agent_folder("worker", task="t")  # no parent yet
    sp.mark_delivered("worker")
    ts_path = tmp_path / "subagents" / "worker" / "tombstone.json"
    ts = json.loads(ts_path.read_text(encoding="utf-8"))
    ts["died"] = time.time() - 7200
    ts_path.write_text(json.dumps(ts))
    real_read, reads = sp.read_state, []

    def read_state(agent_id):
        reads.append(agent_id)
        record = real_read(agent_id)
        if len(reads) > 1 and isinstance(record, dict):
            return {**record, "parent_session": CHAT}  # written before the locks
        return record

    monkeypatch.setattr(sp, "read_state", read_state)
    sp.prune_stale_tombstones()  # its default delivered TTL is an hour
    assert not (tmp_path / "subagents" / "worker").exists()
    assert trees.recorded_parent(WORKER) == CHAT


@pytest.mark.asyncio
@pytest.mark.parametrize("past_window", [False, True], ids=["held", "pruned_past_the_window"])
async def test_a_prune_whose_parent_write_fails_keeps_the_run_folder(
    scratch_root: Path, tmp_path: Path, monkeypatch, caplog, past_window: bool
) -> None:
    """With the task queue off, the record is the parent's only source: a prune that
    cannot record the parent keeps the folder, and the next resume places WORKER.
    Past the retry window the folder goes, and the log names the binding's key."""
    import time

    from kiro_crew import subagent_persistence as sp
    from kiro_crew.session_allocation_parts import scratch_ownership
    from kiro_crew.taskq import dependency

    monkeypatch.setattr(dependency, "_current", None)  # the task queue is off
    monkeypatch.setattr(sp, "_SUBAGENTS_DIR", tmp_path / "subagents")
    (tmp_path / "subagents").mkdir()
    _real_reader(None, monkeypatch, {"chat-1-1790000000": ""})
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    assert trees.record_tree(CHAT, tree) and trees.record_tree(WORKER, tree)
    sp.create_agent_folder("worker", task="t", parent_session=CHAT)
    sp.mark_delivered("worker")
    ts_path = tmp_path / "subagents" / "worker" / "tombstone.json"
    ts = json.loads(ts_path.read_text(encoding="utf-8"))
    ts["died"] = time.time() - 7200 - (sp._UNRECLAIMABLE_LOOKUP_MAX_AGE_SECS if past_window else 0)
    ts_path.write_text(json.dumps(ts))
    real_write = trees.atomic_write

    def failing_write(path, payload):
        raise OSError("index unwritable")

    monkeypatch.setattr(trees, "atomic_write", failing_write)
    sp.prune_stale_tombstones()  # its default delivered TTL is an hour
    if past_window:
        assert not (tmp_path / "subagents" / "worker").exists()
        assert any(
            "past its retry window" in r.message and "worker" in r.message for r in caplog.records
        )
        return
    assert (tmp_path / "subagents" / "worker").exists()  # kept: the parent is only here
    monkeypatch.setattr(trees, "atomic_write", real_write)
    _restart(monkeypatch)
    assert await scratch_ownership._recorded_tree_of_own_session_tree(CHAT, MagicMock()) == tree
    assert trees.quarantined_keys(tree) is None


def _trip_the_kept_folder_warning(tmp_path: Path, monkeypatch, caplog) -> bool:
    """Prune one bound run whose parent write fails; True when the warning was logged."""
    import logging
    import time

    from kiro_crew import subagent_persistence as sp
    from kiro_crew.taskq import dependency

    monkeypatch.setattr(dependency, "_current", None)
    monkeypatch.setattr(sp, "_SUBAGENTS_DIR", tmp_path / "subagents")
    (tmp_path / "subagents").mkdir()
    root = trees.agent_scratch.scratch_root()
    root.mkdir(parents=True)
    tree = root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    assert trees.record_tree(CHAT, tree) and trees.record_tree(WORKER, tree)
    sp.create_agent_folder("worker", task="t", parent_session=CHAT)
    sp.mark_delivered("worker")
    ts_path = tmp_path / "subagents" / "worker" / "tombstone.json"
    ts = json.loads(ts_path.read_text(encoding="utf-8"))
    ts["died"] = time.time() - 7200
    ts_path.write_text(json.dumps(ts))

    def failing_write(path, payload):
        raise OSError("index unwritable")

    monkeypatch.setattr(trees, "atomic_write", failing_write)
    with caplog.at_level(logging.WARNING, logger=sp.logger.name):
        sp.prune_stale_tombstones()
    return any("kept subagent worker's run folder" in r.message for r in caplog.records)


@pytest.mark.xdist_group(name="backfill_held_reset")
class TestTheKeptFolderWarningStartsFreshInEachTest:
    """The warn-once set is process-global: each test sees its own first warning."""

    @pytest.mark.parametrize(
        (),
        [
            *named_cases("test_the_first_test_warns"),
            *named_cases("test_a_later_test_warns_again"),
        ],
    )
    def test_each_test_warns(self, scratch_root: Path, tmp_path: Path, monkeypatch, caplog):
        assert _trip_the_kept_folder_warning(tmp_path, monkeypatch, caplog)


def test_the_prune_backfills_a_continuations_own_binding(
    scratch_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """A continued run binds its scratch under its record's key, not its folder's."""
    import time

    from kiro_crew import subagent_persistence as sp

    original = "subagent:original"
    monkeypatch.setattr(sp, "_SUBAGENTS_DIR", tmp_path / "subagents")
    (tmp_path / "subagents").mkdir()
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    assert trees.record_tree(CHAT, tree) and trees.record_tree(original, tree)
    sp.create_agent_folder("continued", task="t", parent_session=CHAT)
    assert sp.update_state("continued", conversation_key=original)
    sp.mark_delivered("continued")
    ts_path = tmp_path / "subagents" / "continued" / "tombstone.json"
    ts = json.loads(ts_path.read_text(encoding="utf-8"))
    ts["died"] = time.time() - 7200
    ts_path.write_text(json.dumps(ts))
    sp.prune_stale_tombstones()  # its default delivered TTL is an hour
    assert trees.recorded_parent(original) == CHAT


@pytest.mark.parametrize("state_key", [None, "subagent:other"], ids=["missing", "conflicting"])
def test_the_prune_backfills_the_trusted_continuation_key(
    scratch_root: Path, tmp_path: Path, monkeypatch, state_key
) -> None:
    """The binding key comes from the gateway-published identity, not state.json."""
    import time

    from kiro_crew import subagent_persistence as sp

    original = "subagent:original"
    monkeypatch.setattr(sp, "_SUBAGENTS_DIR", tmp_path / "subagents")
    (tmp_path / "subagents").mkdir()
    monkeypatch.setattr(
        sp, "_cleanup_retention_fallback", lambda *a, **k: (None, original, "sid-1")
    )
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    assert trees.record_tree(CHAT, tree) and trees.record_tree(original, tree)
    sp.create_agent_folder("original", task="t", parent_session=CHAT)  # the owner's record
    sp.create_agent_folder("continued", task="t", parent_session=CHAT)
    if state_key:
        assert sp.update_state("continued", conversation_key=state_key)
    sp.mark_delivered("continued")
    ts_path = tmp_path / "subagents" / "continued" / "tombstone.json"
    ts = json.loads(ts_path.read_text(encoding="utf-8"))
    ts["died"] = time.time() - 7200
    ts_path.write_text(json.dumps(ts))
    sp.prune_stale_tombstones()  # its default delivered TTL is an hour
    kept = (tmp_path / "subagents" / "continued").exists()
    # Kept for its owner's arbitration, or deleted only once the parent is recorded.
    assert kept or trees.recorded_parent(original) == CHAT


def test_the_tombstone_prune_keeps_a_bound_subagents_parent(
    scratch_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """The prune carries the record's parent into the parent row before deleting it."""
    import time

    from kiro_crew import subagent_persistence as sp

    monkeypatch.setattr(sp, "_SUBAGENTS_DIR", tmp_path / "subagents")
    (tmp_path / "subagents").mkdir()
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    assert trees.record_tree(CHAT, tree) and trees.record_tree(WORKER, tree)
    sp.create_agent_folder("worker", task="t", parent_session=CHAT)
    sp.mark_delivered("worker")
    ts_path = tmp_path / "subagents" / "worker" / "tombstone.json"
    ts = json.loads(ts_path.read_text(encoding="utf-8"))
    ts["died"] = time.time() - 7200
    ts_path.write_text(json.dumps(ts))
    assert trees.recorded_parent(WORKER) is None
    sp.prune_stale_tombstones()  # its default delivered TTL is an hour
    assert not (tmp_path / "subagents" / "worker").exists()
    assert trees.recorded_parent(WORKER) == CHAT


def test_a_backfill_over_another_recorded_parent_counts_as_recorded(scratch_root: Path) -> None:
    """A row that already names a parent places the key, so a prune need not hold for it."""
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    assert trees.record_tree(WORKER, tree, parent=CHAT)
    assert trees.backfill_parent(WORKER, "dashboard:chat-2-1790000000")
    assert trees.recorded_parent(WORKER) == CHAT


def test_a_linked_owner_file_is_refused_and_a_plain_one_is_read(scratch_root: Path) -> None:
    """The owner file's own path is checked for a link, as the index's is: a platform
    without ``O_NOFOLLOW`` would otherwise read the link's target as ownership. The
    link is a directory link, a junction on Windows, which needs no privilege there."""
    from kiro_crew import agent_scratch
    from kiro_crew.testing.links import make_dir_link

    scratch_root.mkdir(parents=True)
    owners = scratch_root / trees.OWNERS_FILENAME
    owners.write_text(json.dumps({"owner": {"d": [WORKER]}}))
    assert trees._read_owners(scratch_root)["owner"]["d"] == frozenset({WORKER})
    owners.unlink()
    elsewhere = scratch_root.parent / "elsewhere"
    elsewhere.mkdir()
    make_dir_link(owners, elsewhere)
    with pytest.raises(agent_scratch.ScratchBoundaryError):
        trees._read_owners(scratch_root)


@pytest.mark.parametrize("kind", ["provenance", "refused"])
def test_a_key_named_only_in_another_owner_row_keeps_its_parent(
    scratch_root: Path, kind: str
) -> None:
    """A key the owner file still names in any row kind gets its parent written, as
    the owner file's own write keeps a parent for a key any row names."""
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    (scratch_root / trees.OWNERS_FILENAME).write_text(json.dumps({kind: {tree.name: [WORKER]}}))
    assert trees.recorded_parent(WORKER) is None
    assert trees.backfill_parent(WORKER, CHAT)
    assert trees.recorded_parent(WORKER) == CHAT


def test_a_subagent_left_as_a_former_owner_keeps_its_parent(scratch_root: Path) -> None:
    """A key moved off a directory stays in the former-owner row, so its parent stays."""
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    assert trees.record_tree(WORKER, tree, parent=CHAT) and trees.record_tree(CHAT, tree)
    trees.abandon_tree(WORKER)
    assert WORKER in (trees.former_owners(tree) or frozenset())
    assert trees.backfill_parent(WORKER, CHAT)
    assert trees.recorded_parent(WORKER) == CHAT


def test_a_subagent_in_a_retirement_mark_keeps_its_parent(scratch_root: Path) -> None:
    """A retirement's mark names every owner, so a subagent's parent survives it."""
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    other = "dashboard:chat-2-1790000000"
    assert trees.record_tree(WORKER, tree, parent=CHAT) and trees.record_tree(other, tree)
    assert trees.abandon_tree_all(tree, frozenset({WORKER, other}))
    assert WORKER in (trees.quarantined_keys(tree) or frozenset())
    assert trees.backfill_parent(WORKER, CHAT)
    assert trees.recorded_parent(WORKER) == CHAT


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["former_owner", "retirement_mark"])
async def test_a_settled_quarantine_keeps_its_subagents_parent(
    scratch_root: Path, monkeypatch, how: str
) -> None:
    """Clearing a mark moves its owners into the owner file with their parents, so
    once the run record is pruned the parent's resume still places the subagent."""
    from kiro_crew import subagent_persistence
    from kiro_crew.session_allocation_parts import scratch_ownership
    from kiro_crew.taskq import dependency

    monkeypatch.setattr(dependency, "_current", None)  # no task row to fall back on
    _real_reader(None, monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    assert trees.record_tree(WORKER, tree, parent=CHAT) and trees.record_tree(CHAT, tree)
    if how == "former_owner":
        trees.abandon_tree(WORKER)
    else:
        assert trees.abandon_tree_all(tree, frozenset({WORKER, CHAT}))
    assert trees.clear_quarantine(tree, frozenset({WORKER, CHAT}))
    assert trees.recorded_parent(WORKER) == CHAT
    if how == "retirement_mark":
        return  # every binding was retired: no resume of CHAT reaches this directory
    monkeypatch.setattr(subagent_persistence, "read_state", {}.get)  # pruned
    _restart(monkeypatch)
    assert await scratch_ownership._recorded_tree_of_own_session_tree(CHAT, MagicMock()) == tree
    assert trees.quarantined_keys(tree) is None


def test_an_unreadable_mark_row_still_lets_a_bound_key_keep_its_parent(scratch_root: Path) -> None:
    """A mark row this module cannot parse may name the key, so the parent is written."""
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    doc = {WORKER: tree.name, CHAT: tree.name, "\x00quarantine": 5}
    (scratch_root / trees.TREE_INDEX_FILENAME).write_text(json.dumps(doc))
    assert trees.backfill_parent(WORKER, CHAT)
    assert trees.recorded_parent(WORKER) == CHAT


@pytest.mark.parametrize("late", ["binding", "owner_row", "provenance_row"])
def test_a_quarantine_is_not_cleared_past_an_owner_the_caller_never_weighed(
    scratch_root: Path, late: str
) -> None:
    """An owner that joined after the caller read the owners keeps the directory marked."""
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    other = "dashboard:chat-2-1790000000"
    assert trees.record_tree(CHAT, tree) and trees.record_tree(WORKER, tree)
    assert trees.quarantine_tree(tree, frozenset({CHAT, WORKER}))
    if late == "binding":
        assert trees.record_tree(other, tree)
    else:
        kind = "owner" if late == "owner_row" else "provenance"
        assert trees._write_owner_row(scratch_root, kind, tree.name, frozenset({other}))
    assert trees.clear_quarantine(tree, frozenset({CHAT, WORKER})) is False
    assert trees.quarantined_keys(tree) == frozenset({CHAT, WORKER})
    assert trees.refused_across_trees(tree)


def test_a_quarantine_whose_owners_were_all_weighed_clears(scratch_root: Path) -> None:
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    assert trees.record_tree(CHAT, tree) and trees.record_tree(WORKER, tree)
    assert trees.quarantine_tree(tree, frozenset({CHAT, WORKER}))
    assert trees.clear_quarantine(tree, frozenset({CHAT, WORKER}))
    assert trees.quarantined_keys(tree) is None


def test_a_live_only_co_owner_is_recorded_with_its_parent(scratch_root: Path) -> None:
    """A subagent bound only in memory keeps its parent when a later join records it."""
    scratch_root.mkdir(parents=True)
    tree = scratch_root / "dashboard-chat-1-abcdef01"
    tree.mkdir()
    trees._TREE_INDEX_LIVE[WORKER] = tree  # its index write failed
    trees._TREE_INDEX_LIVE_PARENTS[WORKER] = CHAT
    assert trees.record_live_co_owners("dashboard:chat-2-1790000000", tree)
    assert trees._read_owners(scratch_root)["owner"][tree.name] == frozenset({WORKER})
    trees._TREE_INDEX_LIVE.clear()
    trees._TREE_INDEX_LIVE_PARENTS.clear()
    assert trees.recorded_parent(WORKER) == CHAT


@pytest.mark.asyncio
async def test_an_owner_row_parent_in_another_tree_still_quarantines(
    scratch_root: Path, monkeypatch
) -> None:
    """The owner file's parent is a claim like the index's: one naming another tree
    does not place the subagent with CHAT, so CHAT's directory is quarantined."""
    from kiro_crew.session_allocation_parts import scratch_ownership

    other = "dashboard:chat-2-1790000000"
    tree = await _subagent_refused_by_the_index(scratch_root, monkeypatch, {})
    _real_reader(None, monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
    path = scratch_root / trees.OWNERS_FILENAME
    doc = json.loads(path.read_text())
    doc["parents"] = {WORKER: other}
    path.write_text(json.dumps(doc))
    _restart(monkeypatch)
    assert trees.recorded_parent(WORKER) == other
    assert await scratch_ownership._recorded_tree_of_own_session_tree(CHAT, MagicMock()) is None
    assert trees.quarantined_keys(tree) is not None
