"""A resume's ownership check across a moving lineage, held refusals and the index cap.

The rest of the ownership-resume scenarios of the scratch tree index, split out of
``test_subagent_scratch_tree_ownership.py`` for size; the harness (the settled lineage
fixture, the session manager builder and the gateway reader) is that module's.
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


class TestAResumeAcrossAMovingLineageAndHeldRefusals:
    settled_lineage = _Ownership.settled_lineage
    _manager = _Ownership._manager
    _real_reader = _Ownership._real_reader
    _persisted_lineage = _Ownership._persisted_lineage
    _shared_with_two_owners = _Ownership._shared_with_two_owners

    # -- one walk, one generation ---------------------------------------------------------

    def _moving_lineage(
        self, monkeypatch, before: dict[str, str], after: dict[str, str], keep_moving=False
    ):
        """A seeded tree holding *before*, which a crew-log writer moves to *after* just
        after a reader snapshots it (every time with *keep_moving*): the commit lands
        between the snapshot and the decision."""
        from kiro_crew.crew_log.session_tree import TreeNode

        tree = self._persisted_lineage(monkeypatch, before)
        moved = []

        def commit() -> None:
            if not moved or keep_moving:
                moved.append(True)
                tree._nodes = {c: TreeNode(c, p, False) for c, p in after.items()}

        # Every locked read the lineage offers commits the writer right after it, so
        # the same injection reaches a walk that reads once and one that reads per hop.
        for name in ("edge_snapshot", "persisted_edge"):
            real = getattr(type(tree), name, None)
            if real is None:
                continue

            def read_then_commit(self, *args, _real=real):
                result = _real(self, *args)
                commit()
                return result

            monkeypatch.setattr(type(tree), name, read_then_commit)
        return tree, commit

    def test_a_walk_never_combines_edges_from_two_generations(self, monkeypatch) -> None:
        """B->A in one generation, A->C in the next: neither placed B under C, so the
        walk must never return C verified."""
        from types import SimpleNamespace

        from kiro_crew import crew_mode

        a, b, c = "chat-a-1790000000", "chat-b-1790000000", "chat-c-1790000000"
        self._moving_lineage(monkeypatch, {b: a}, {a: c})
        slots = {c: SimpleNamespace(key=c, _created_by="", _saved_created_by="", agent="x")}
        assert crew_mode.share_tree_placement(slots, b) != (c, True)

    @pytest.mark.asyncio
    async def test_owners_placed_while_the_lineage_moves_are_unknown_ownership(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """The lineage moves after every reading the resume takes: no reading is ever
        current, so no root is trusted and the resume quarantines the directory."""
        from kiro_crew.session_allocation_parts import scratch_ownership

        lead, worker = "chat-1-1790000000", "chat-2-1790000000"
        self._real_reader(monkeypatch, {lead: "", worker: lead})
        self._moving_lineage(monkeypatch, {worker: lead}, {worker: lead}, keep_moving=True)
        tree, _fresh, a, b = self._shared_with_two_owners(scratch_root)
        trees._TREE_INDEX_LIVE.clear()
        assert await scratch_ownership._recorded_tree_of_own_session_tree(a, MagicMock()) is None
        assert trees.quarantined_keys(tree) == frozenset({a, b})

    @pytest.mark.asyncio
    async def test_a_lineage_that_moved_once_is_decided_on_a_settled_reading(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """One commit during the first reading: that reading counts for nothing, and the
        reload's own, current reading places both owners in one tree."""
        from kiro_crew.session_allocation_parts import scratch_ownership

        lead, worker = "chat-1-1790000000", "chat-2-1790000000"
        self._real_reader(monkeypatch, {lead: "", worker: lead})
        self._moving_lineage(monkeypatch, {worker: lead}, {worker: lead})
        tree, _fresh, a, _b = self._shared_with_two_owners(scratch_root)
        trees._TREE_INDEX_LIVE.clear()
        assert await scratch_ownership._recorded_tree_of_own_session_tree(a, MagicMock()) == tree

    def test_a_dedicated_subagent_names_its_parent_whatever_the_parents_scratch(self) -> None:
        """The spawn parent goes with the binding even when the parent's directory is
        unavailable or refused, or a later resume could not place the subagent."""
        import ast
        import inspect

        from kiro_crew.subagent_manager import turn_session

        tree = ast.parse(inspect.getsource(turn_session.start_kwargs))
        nested = []
        for node in ast.walk(tree):
            if isinstance(node, ast.If) and "shared_scratch is not None" in ast.unparse(node.test):
                nested += [
                    n
                    for n in ast.walk(node)
                    if isinstance(n, ast.Subscript) and "scratch_parent" in ast.unparse(n)
                ]
        assigned = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Assign) and "'scratch_parent'" in ast.unparse(n.targets[0])
        ]
        assert assigned and not nested

    # -- a refusal held in this process settles like a mark --------------------------------

    @staticmethod
    def _unpersisted_admission(monkeypatch, tree: Path):
        """A record_tree whose index write fails after it bound *tree* live."""
        real = trees.record_tree

        def failing_record(key, path, **kwargs):
            trees._TREE_INDEX_LIVE[key] = path
            return False

        monkeypatch.setattr(trees, "record_tree", failing_record)
        return real

    @pytest.mark.asyncio
    async def test_an_unpersisted_co_owner_survives_a_restart_and_refuses_the_remount(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """B's binding to A's directory never reached the index; after a restart A
        must still see B as an owner and never remount the directory alone."""
        from types import SimpleNamespace

        from kiro_crew.session_allocation_parts import get_or_create, scratch_ownership

        self._real_reader(monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
        scratch_root.mkdir(parents=True)
        d = scratch_root / "dashboard-chat-1-abcdef01"
        d.mkdir()
        a, b = "dashboard:chat-1-1790000000", "dashboard:chat-2-1790000000"
        assert trees.record_tree(a, d)
        real = self._unpersisted_admission(monkeypatch, d)
        owner = SimpleNamespace(_deps=SimpleNamespace(logger=MagicMock()))
        assert await get_or_create._record_scratch_tree(owner, b, d) == "kept"  # B admitted
        monkeypatch.setattr(trees, "record_tree", real)
        trees._TREE_INDEX_LIVE.clear()  # a gateway restart: B's live binding is gone
        trees._REFUSED_UNPERSISTED.clear()
        assert await scratch_ownership._recorded_tree_of_own_session_tree(a, MagicMock()) is None

    @pytest.mark.asyncio
    async def test_a_binding_whose_owner_record_cannot_be_written_is_not_admitted(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """B joins A's directory, but neither the index nor a marker can record it:
        the binding is refused, so B starts fresh."""
        from types import SimpleNamespace

        from kiro_crew.session_allocation_parts import get_or_create

        scratch_root.mkdir(parents=True)
        d = scratch_root / "dashboard-chat-1-abcdef01"
        d.mkdir()
        assert trees.record_tree("dashboard:chat-1-1790000000", d)  # A owns D
        self._unpersisted_admission(monkeypatch, d)
        monkeypatch.setattr(trees, "_write_owner_row", lambda *args, **kwargs: False, raising=False)
        owner = SimpleNamespace(_deps=SimpleNamespace(logger=MagicMock()))
        result = await get_or_create._record_scratch_tree(owner, "dashboard:chat-2-1790000000", d)
        assert result == "unrecorded"

    @pytest.mark.asyncio
    async def test_a_retirement_at_the_cap_still_refuses_after_a_restart(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """The retirement's mark does not fit the index; a sentinel inside the
        directory refuses it after a restart until its owners settle."""
        from kiro_crew.session_allocation_parts import scratch_ownership

        self._real_reader(monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
        scratch_root.mkdir(parents=True)
        d = scratch_root / "dashboard-chat-1-abcdef01"
        d.mkdir()
        a, b = "dashboard:chat-1-1790000000", "dashboard:chat-2-1790000000"
        assert trees.record_tree(a, d)
        assert trees.record_tree(b, d)
        monkeypatch.setattr(trees, "_TREE_INDEX_MAX_BYTES", 10)
        assert not trees.abandon_tree_all(d, frozenset({a, b}))
        monkeypatch.setattr(trees, "_TREE_INDEX_MAX_BYTES", 1 << 20)
        trees._TREE_INDEX_LIVE.clear()  # a gateway restart
        trees._REFUSED_UNPERSISTED.clear()
        assert trees.refused_across_trees(d)
        assert trees.quarantined_keys(d) == frozenset({a, b})
        assert await scratch_ownership._recorded_tree_of_own_session_tree(a, MagicMock()) is None
        assert trees.clear_quarantine(d, frozenset({a, b}))
        assert not trees.refused_across_trees(d)

    @pytest.mark.asyncio
    async def test_a_key_leaving_a_directory_held_only_in_memory_keeps_its_owners(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """A retirement's mark did not fit, so A and B are held only in memory. A's
        row then leaves D: the held owners count, so D keeps its former owners and
        a chat bound later is never D's sole owner after a restart."""
        from kiro_crew.session_allocation_parts import scratch_ownership

        self._real_reader(
            monkeypatch,
            {"chat-1-1790000000": "", "chat-2-1790000000": "", "chat-3-1790000000": ""},
        )
        scratch_root.mkdir(parents=True)
        d = scratch_root / "dashboard-chat-1-abcdef01"
        fresh = scratch_root / "dashboard-chat-1-abcdef0f"
        d.mkdir()
        fresh.mkdir()
        (d / "staged.txt").write_text("B's file")
        a, b, c = (f"dashboard:chat-{n}-1790000000" for n in (1, 2, 3))
        assert trees.record_tree(a, d)
        trees._TREE_INDEX_LIVE[b] = d  # B is bound live only
        real_write = trees.atomic_write

        def failing_write(path, payload):
            raise OSError("the index is at its cap")

        monkeypatch.setattr(trees, "atomic_write", failing_write)
        assert not scratch_ownership._retire_or_mark(d, frozenset({a, b}))
        monkeypatch.setattr(trees, "atomic_write", real_write)
        assert trees.held_refusal(d) == frozenset({a, b})
        trees._TREE_INDEX_LIVE[a] = fresh  # A's persist of its fresh directory failed
        trees.drop_other_row(a, fresh)
        assert trees._read_tree_index(scratch_root).get(a) == d.name or trees.former_owners(d)
        trees._TREE_INDEX_LIVE.clear()  # a gateway restart
        trees._REFUSED_UNPERSISTED.clear()
        assert trees.record_tree(c, d)
        trees._TREE_INDEX_LIVE.clear()
        assert await scratch_ownership._recorded_tree_of_own_session_tree(c, MagicMock()) is None

    async def _resume_while_overflowed(self, scratch_root: Path, monkeypatch) -> tuple[str, Path]:
        """One chat's directory, resumed while the held refusals have overflowed."""
        from kiro_crew.session_allocation_parts import scratch_ownership

        chat = "dashboard:chat-1-1790000000"
        self._real_reader(monkeypatch, {"chat-1-1790000000": ""})
        scratch_root.mkdir(parents=True)
        tree = scratch_root / "dashboard-chat-1-abcdef01"
        tree.mkdir()
        assert trees.record_tree(chat, tree)
        monkeypatch.setattr(trees, "_REFUSALS_OVERFLOWED", True)
        trees._TREE_INDEX_LIVE.clear()
        assert await scratch_ownership._recorded_tree_of_own_session_tree(chat, MagicMock()) is None
        return chat, tree

    @pytest.mark.asyncio
    async def test_an_overflow_refuses_in_process_and_writes_no_overflow_owner(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """The overflow refuses the mount in this process; its owner never reaches disk."""
        _chat, tree = await self._resume_while_overflowed(scratch_root, monkeypatch)
        assert trees.refused_across_trees(tree)
        marked = trees.quarantined_keys(tree) or frozenset()
        assert not any("\x00" in key for key in marked)

    @pytest.mark.asyncio
    async def test_an_overflow_tells_the_log_the_files_are_untouched(
        self, scratch_root: Path, monkeypatch, caplog
    ) -> None:
        """Tripping the overflow and each resume it sends to fresh scratch log a
        warning naming the directory and saying its staged files are untouched."""
        import logging

        from kiro_crew.session_allocation_parts import scratch_ownership

        chat = "dashboard:chat-1-1790000000"
        self._real_reader(monkeypatch, {"chat-1-1790000000": ""})
        scratch_root.mkdir(parents=True)
        tree = scratch_root / "dashboard-chat-1-abcdef01"
        tree.mkdir()
        assert trees.record_tree(chat, tree)
        monkeypatch.setattr(trees, "_REFUSED_MAX_ENTRIES", 0)
        monkeypatch.setattr(trees, "_write_marks", lambda root, marks, former=None: False)
        with caplog.at_level(logging.WARNING, logger="kiro_crew.agent_scratch_trees"):
            trees.quarantine_tree(scratch_root / "dashboard-chat-9-abcdef09", frozenset({"k"}))
        assert trees._REFUSALS_OVERFLOWED
        assert any("untouched on disk" in r.getMessage() for r in caplog.records)
        trees._TREE_INDEX_LIVE.clear()
        log = MagicMock()
        assert await scratch_ownership._recorded_tree_of_own_session_tree(chat, log) is None
        warned = [c.args for c in log.warning.call_args_list]
        assert any("untouched on disk" in a[0] and tree.name in a for a in warned)

    @pytest.mark.asyncio
    async def test_after_the_overflow_is_gone_the_sole_owner_settles(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """A restart drops the overflow, and the directory settles for its one owner."""
        from kiro_crew.session_allocation_parts import scratch_ownership

        chat, tree = await self._resume_while_overflowed(scratch_root, monkeypatch)
        monkeypatch.setattr(trees, "_REFUSALS_OVERFLOWED", False)  # a restart
        trees._REFUSED_UNPERSISTED.clear()
        trees._TREE_INDEX_LIVE.clear()
        assert await scratch_ownership._recorded_tree_of_own_session_tree(chat, MagicMock()) == tree

    @pytest.mark.asyncio
    async def test_a_held_refusal_clears_once_its_owners_settle_to_one_tree(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """The mark could not be written, so only this process refuses D. When the
        lineage settles to one tree, the next resume clears the refusal and rejoins D."""
        from kiro_crew.session_allocation_parts import scratch_ownership

        self._real_reader(
            monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": "chat-1-1790000000"}
        )
        tree, _fresh, a, b = self._shared_with_two_owners(scratch_root)
        real_write = trees._write_marks
        monkeypatch.setattr(trees, "_write_marks", lambda root, marks, former=None: False)
        assert not trees.quarantine_tree(tree, frozenset({a, b}))
        assert trees.refused_across_trees(tree)
        monkeypatch.setattr(trees, "_write_marks", real_write)
        trees._TREE_INDEX_LIVE.clear()
        assert await scratch_ownership._recorded_tree_of_own_session_tree(a, MagicMock()) == tree
        assert not trees.refused_across_trees(tree)

    @pytest.mark.asyncio
    async def test_a_held_refusal_with_an_owner_nobody_checked_stays(
        self, scratch_root: Path, monkeypatch
    ) -> None:

        self._real_reader(
            monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": "chat-1-1790000000"}
        )
        tree, _fresh, a, b = self._shared_with_two_owners(scratch_root)
        real_write = trees._write_marks
        monkeypatch.setattr(trees, "_write_marks", lambda root, marks, former=None: False)
        assert not trees.quarantine_tree(tree, frozenset({a, b}))
        monkeypatch.setattr(trees, "_write_marks", real_write)
        assert not trees.clear_quarantine(tree, frozenset({a}))  # b was never checked
        assert trees.refused_across_trees(tree)

    # -- the mount seams answer an open ownership question ------------------------------

    async def _respawn_check(self, tree: Path) -> bool:
        """What launch() does for a respawn: resolve, then read the refusal. Without
        a resolver the seam reads the refusal alone, as it did before one existed."""
        resolve = getattr(trees, "resolve_open_ownership", None)
        if resolve is not None:
            await resolve(tree)
        return trees.refused_across_trees(tree)

    @pytest.mark.asyncio
    async def test_a_cross_tree_former_owner_refuses_a_respawn_before_any_resume(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        from kiro_crew.session_allocation_parts import companions

        self._real_reader(monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
        tree, fresh, a, b = self._shared_with_two_owners(scratch_root)
        assert trees.record_tree(b, fresh)  # B leaves; only the former row records it
        assert await self._respawn_check(tree)  # A's respawn
        assert await companions.admit_shared_scratch(tree) is None  # A's next subagent
        assert trees.quarantined_keys(tree) is not None

    @pytest.mark.asyncio
    async def test_a_same_tree_former_owner_lets_the_respawn_mount_and_clears_the_row(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        self._real_reader(
            monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": "chat-1-1790000000"}
        )
        tree, fresh, a, b = self._shared_with_two_owners(scratch_root)
        assert trees.record_tree(b, fresh)
        assert trees.former_owners(tree) is not None
        assert not await self._respawn_check(tree)
        assert trees.former_owners(tree) is None  # the resolver settled it

    @pytest.mark.asyncio
    async def test_a_key_leaving_a_live_tree_its_disk_row_does_not_name_marks_that_tree(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """B's write moving it to A's D2 failed, so B's disk row still names D1 while
        B is live on D2. Retiring B must leave D2 its former owners, so A, of
        another tree, never resumes into D2 as its sole owner."""
        from kiro_crew.session_allocation_parts import scratch_ownership

        self._real_reader(monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
        scratch_root.mkdir(parents=True)
        d1 = scratch_root / "dashboard-chat-2-abcdef02"
        d2 = scratch_root / "dashboard-chat-1-abcdef01"
        d1.mkdir()
        d2.mkdir()
        a, b = "dashboard:chat-1-1790000000", "dashboard:chat-2-1790000000"
        assert trees.record_tree(a, d2)
        assert trees.record_tree(b, d1)
        trees._TREE_INDEX_LIVE[b] = d2  # B -> D2 bound live; its index write failed
        trees.abandon_tree(b)
        assert trees.former_owners(d2) == frozenset({a, b}) or trees.held_refusal(d2)
        trees._TREE_INDEX_LIVE.clear()  # A's next resume
        assert await scratch_ownership._recorded_tree_of_own_session_tree(a, MagicMock()) is None

    @pytest.mark.asyncio
    async def test_a_former_owner_recorded_during_the_settlement_refuses_both_seams(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """A key from another tree leaves the directory after the resolver read the
        owners: the clear refuses, writes no mark, and neither seam mounts it."""
        from kiro_crew.session_allocation_parts import companions

        self._real_reader(
            monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": "chat-1-1790000000"}
        )
        tree, fresh, a, b = self._shared_with_two_owners(scratch_root)
        assert trees.record_tree(b, fresh)  # B leaves: one tree, so the row would clear
        late = "dashboard:chat-9-1790000000"
        other = scratch_root / "dashboard-chat-9-abcdef09"
        other.mkdir()
        real_clear = trees.clear_quarantine

        def clear_after_a_late_departure(tree_arg, checked):
            assert trees.record_tree(late, tree_arg) and trees.record_tree(late, other)
            monkeypatch.setattr(trees, "clear_quarantine", real_clear)
            return real_clear(tree_arg, checked)

        monkeypatch.setattr(trees, "clear_quarantine", clear_after_a_late_departure)
        assert not await trees.resolve_open_ownership(tree)  # A's respawn
        assert trees.refused_across_trees(tree)
        assert await companions.admit_shared_scratch(tree) is None  # A's next subagent

    @pytest.mark.asyncio
    async def test_an_unreadable_former_row_refuses_the_respawn(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        tree, fresh, a, b = self._shared_with_two_owners(scratch_root)
        assert trees.record_tree(b, fresh)

        def unreadable(root):
            raise OSError("the former row does not parse")

        monkeypatch.setattr(trees, "_read_former", unreadable)
        assert await self._respawn_check(tree)

    @pytest.mark.asyncio
    async def test_a_lineage_write_during_the_disk_reads_never_quarantines_one_tree(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """A chat and its own dedicated subagent share T. An unrelated chat's
        ``session/opened`` lands while the subagent's run record is read off the loop:
        the disk reads happen before the lineage snapshot, so the resume still mounts T."""
        from kiro_crew import subagent_persistence
        from kiro_crew.crew_log.session_tree import TreeNode
        from kiro_crew.session_allocation_parts import scratch_ownership

        lead = "chat-1-1790000000"
        self._real_reader(monkeypatch, {lead: ""})
        tree_state = self._persisted_lineage(monkeypatch, {})
        a, sub = f"dashboard:{lead}", "subagent:run1"

        def read_state_while_a_write_lands(run_id):
            # The crew-log writer commits an unrelated chat's session/opened now.
            tree_state._nodes = {"chat-x-1790000000": TreeNode("chat-x-1790000000", None, False)}
            return {"parent_session": a} if run_id == "run1" else None

        monkeypatch.setattr(subagent_persistence, "read_state", read_state_while_a_write_lands)
        scratch_root.mkdir(parents=True)
        tree = scratch_root / "dashboard-chat-1-abcdef01"
        tree.mkdir()
        for key in (a, sub):
            trees.record_tree(key, tree)
        trees._TREE_INDEX_LIVE.clear()
        assert await scratch_ownership._recorded_tree_of_own_session_tree(a, MagicMock()) == tree
        assert trees.quarantined_keys(tree) is None

    # -- an owner known only in memory counts when it leaves ---------------------------

    @pytest.mark.asyncio
    async def test_a_live_only_owner_leaving_is_recorded_as_a_former_owner(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """B's binding to D never reached the index. B cold-starts into a fresh tree:
        D's former-owners row still names A and B, so A's resume weighs B and never
        remounts D as its sole owner."""
        from kiro_crew.session_allocation_parts import scratch_ownership

        self._real_reader(monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
        scratch_root.mkdir(parents=True)
        tree = scratch_root / "dashboard-chat-1-abcdef01"
        fresh = scratch_root / "dashboard-chat-2-fresh002"
        tree.mkdir()
        fresh.mkdir()
        a, b = "dashboard:chat-1-1790000000", "dashboard:chat-2-1790000000"
        assert trees.record_tree(a, tree)
        real_write = trees.atomic_write

        def index_write_fails(path, *args, **kwargs):
            if Path(path).name == trees.TREE_INDEX_FILENAME:
                raise OSError("disk full")
            return real_write(path, *args, **kwargs)

        monkeypatch.setattr(trees, "atomic_write", index_write_fails)
        assert not trees.record_tree(b, tree)  # B is bound to D in memory only
        monkeypatch.setattr(trees, "atomic_write", real_write)
        assert trees.holds_live_tree(b, tree)
        assert trees.record_tree(b, fresh)  # B cold-starts into a fresh tree
        assert trees.former_owners(tree) >= {a, b}
        assert await scratch_ownership._recorded_tree_of_own_session_tree(a, MagicMock()) is None

    def test_a_persisted_owner_leaving_still_marks_as_before(self, scratch_root: Path) -> None:
        tree, fresh, a, b = self._shared_with_two_owners(scratch_root)
        trees._TREE_INDEX_LIVE.clear()  # only the disk rows know them
        assert trees.record_tree(b, fresh)
        assert trees.former_owners(tree) >= {a, b}

    # -- a mark that does not land drops the live binding and is held here ------------

    def _cap_index(self, scratch_root: Path, monkeypatch) -> tuple[Path, Path, str, str]:
        tree, fresh, k, s = self._shared_with_two_owners(scratch_root)
        index = scratch_root / trees.TREE_INDEX_FILENAME
        monkeypatch.setattr(trees, "_TREE_INDEX_MAX_BYTES", len(index.read_bytes()) + 10)
        return tree, fresh, k, s

    @pytest.mark.asyncio
    async def test_a_key_that_left_while_its_mark_failed_never_resumes_into_the_old_tree(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        from kiro_crew.session_allocation_parts import scratch_ownership

        self._real_reader(monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
        tree, fresh, k, s = self._cap_index(scratch_root, monkeypatch)
        assert not trees.record_tree(k, fresh)  # K starts W; the mark does not fit
        assert trees.recorded_tree(k) != tree
        assert await scratch_ownership._recorded_tree_of_own_session_tree(k, MagicMock()) != tree

    @pytest.mark.asyncio
    async def test_the_co_owner_left_never_remounts_the_tree_as_its_sole_owner(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        from kiro_crew.session_allocation_parts import scratch_ownership

        self._real_reader(monkeypatch, {"chat-1-1790000000": "", "chat-2-1790000000": ""})
        tree, fresh, k, s = self._cap_index(scratch_root, monkeypatch)
        assert not trees.record_tree(k, fresh)
        assert await scratch_ownership._recorded_tree_of_own_session_tree(s, MagicMock()) is None
        assert trees.refused_across_trees(tree)

    # -- a departure counts the owners a cleared mark left as provenance ------------------

    @pytest.mark.asyncio
    async def test_a_departure_counts_owners_a_cleared_mark_kept_as_provenance(
        self, scratch_root: Path, monkeypatch
    ) -> None:
        """A and B's bindings to D are retired under a mark. Once B is adopted into
        A's tree, a mount check clears the mark, and A and B stay on D only as
        provenance. C joins D, is released into its own tree, and resets: its fresh
        binding must leave D a former-owner row naming C, or A's next respawn reads D
        as one tree's and mounts the files C staged there."""
        unrelated = {"chat-1-1790000000": "", "chat-2-1790000000": "", "chat-3-1790000000": ""}
        adopted = {**unrelated, "chat-2-1790000000": "chat-1-1790000000"}
        self._real_reader(monkeypatch, unrelated)
        tree, fresh, a, b = self._shared_with_two_owners(scratch_root)
        assert trees.abandon_tree_all(tree, frozenset({a, b}))  # retired under a mark
        self._real_reader(monkeypatch, adopted)  # B adopted into A's tree
        # The surviving runtime's mount check settles the owners to one tree and
        # clears the mark; A and B stay as provenance.
        assert trees.clear_quarantine(tree, frozenset({a, b}))
        assert trees.quarantined_keys(tree) is None
        assert {a, b} <= trees.keys_on_tree(tree)  # kept only as provenance
        c = "dashboard:chat-3-1790000000"
        self._real_reader(monkeypatch, {**adopted, "chat-3-1790000000": "chat-1-1790000000"})
        assert trees.record_tree(c, tree)  # C joins A's runtime on D
        self._real_reader(monkeypatch, adopted)  # C released into its own tree
        c_fresh = scratch_root / "dashboard-chat-3-fresh003"
        c_fresh.mkdir()
        assert trees.record_tree(c, c_fresh)  # C's reset: a fresh allocation
        former = trees.former_owners(tree)
        assert former is not None and c in former
        assert await self._respawn_check(tree)  # A's respawn refuses D
