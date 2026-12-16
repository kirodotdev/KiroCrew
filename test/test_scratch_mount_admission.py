"""A shared work directory admitted to a spawn cannot be kept once a refusal lands.

Each test drives ``AcpRuntime.spawn`` through the real launch tail with a fake process
(the ``test_acp_spawn_offload`` prelude, as ``test_subagent_shared_scratch.py`` uses it)
and the real tree index, and writes a refusal or a lineage move at one exact point of
the spawn: before the admission, after the check once the child exists, before a
suspended Windows child is resumed, or after the spawn is recorded.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

# Pytest fixtures register in the module that imports them.
from test_subagent_scratch_tree_index import isolated_tree_bindings  # noqa: F401
from test_subagent_scratch_tree_index import scratch_root_fixture  # noqa: F401
from test_subagent_scratch_tree_ownership import (
    TestAResumeNeverRemountsAnotherTreesDirectory as _Owners,
)

from kiro_crew import agent_scratch_trees as trees
from kiro_crew.acp.transport_errors import AcpError

pytestmark = [
    pytest.mark.usefixtures("healthy_host_memory"),
    pytest.mark.skipif(
        sys.platform == "win32",
        reason="the fake-process spawn prelude is posix-shaped; Windows ordering is "
        "driven below with the resume seam's platform checks patched",
    ),
]

_A = "dashboard:chat-1-1790000000"
_B = "dashboard:chat-2-1790000000"
_ONE_TREE = {"chat-1-1790000000": "", "chat-2-1790000000": "chat-1-1790000000"}
_TWO_TREES = {"chat-1-1790000000": "", "chat-2-1790000000": ""}


def _mark(writer: str, tree: Path) -> None:
    """Another tree's resume refuses *tree*, through one of the three refusal writers."""
    if writer == "quarantine":
        assert trees.quarantine_tree(tree, frozenset({_B}))
    elif writer == "abandon_all":
        assert trees.abandon_tree_all(tree, frozenset({_A, _B}))
    else:  # a refusal held in this process, as a failed ownership check holds one
        trees._hold_unsettled(tree, frozenset({_B}))
    assert trees.refused_across_trees(tree)


class TestAMountAdmissionHoldsAgainstARefusal:
    """One test per interleaving of a refusal, or a lineage move, with a spawn."""

    settled_lineage = _Owners.settled_lineage
    _real_reader = _Owners._real_reader
    _shared_with_two_owners = _Owners._shared_with_two_owners

    def _spawner(self, monkeypatch, tmp_path: Path, tree: Path) -> Any:
        """A runtime that mounts *tree*; ``spawned`` turns True once its child exists."""
        from test_subagent_shared_scratch import TestAnInheritingRuntimeJoinsTheMarkerOnceLive

        runtime, calls, kill, stop = TestAnInheritingRuntimeJoinsTheMarkerOnceLive._drive(
            monkeypatch, tmp_path, tree, "recorded"
        )
        state = SimpleNamespace(
            runtime=runtime, calls=calls, kill=kill, stop=stop, spawned=False, injected=False
        )

        async def fake_spawn(*_a, **_kw):
            state.spawned = True
            return kill.process

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
        return state

    async def _outcome(self, state: Any) -> BaseException:
        try:
            await state.runtime.spawn()
        except Exception as exc:  # noqa: BLE001 - the test asserts on what it was
            return exc
        raise AssertionError("the harness ends every spawn at the handshake")

    def _assert_stopped(self, state: Any, tree: Path, outcome: BaseException) -> None:
        """The child was stopped before the spawn recorded it, and the spawn fails
        transiently so the next one starts in a fresh directory."""
        assert (
            "adopt",
            tree,
            state.kill.process.pid,
        ) not in state.calls, "the child kept the refused directory mounted"
        assert isinstance(outcome, AcpError) and outcome.transient, outcome
        state.kill.process.kill.assert_called()
        assert state.runtime._shared_scratch is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("writer", ["quarantine", "abandon_all", "held"])
    async def test_i1_a_refusal_before_the_admission_never_mounts(
        self, scratch_root: Path, monkeypatch, tmp_path: Path, writer: str
    ) -> None:
        """B's resume found the directory's owners in two trees before this spawn."""
        self._real_reader(monkeypatch, _TWO_TREES)
        tree, _fresh, _a, _b = self._shared_with_two_owners(scratch_root)
        state = self._spawner(monkeypatch, tmp_path, tree)
        _mark(writer, tree)
        outcome = await self._outcome(state)
        assert isinstance(outcome, state.stop), outcome  # the spawn went ahead, unmounted
        assert ("adopt", tree, state.kill.process.pid) not in state.calls
        assert state.runtime._shared_scratch is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("writer", ["quarantine", "abandon_all", "held"])
    async def test_i2_a_refusal_after_the_post_spawn_check_stops_the_child(
        self, scratch_root: Path, monkeypatch, tmp_path: Path, writer: str
    ) -> None:
        """Another tree's resume marks the directory right after the check made once
        the child exists (its refusal read and its ownership weighing) returned clear,
        before the spawn is recorded."""
        self._real_reader(monkeypatch, _ONE_TREE)
        tree, _fresh, _a, _b = self._shared_with_two_owners(scratch_root)
        state = self._spawner(monkeypatch, tmp_path, tree)
        real = trees.resolve_open_ownership

        async def resolved_then_marked(path: Path) -> bool:
            answer = await real(path)
            if state.spawned and not state.injected and answer:
                state.injected = True
                self._real_reader(monkeypatch, _TWO_TREES)  # what that resume read
                _mark(writer, tree)
            return answer

        monkeypatch.setattr(trees, "resolve_open_ownership", resolved_then_marked)
        outcome = await self._outcome(state)
        assert state.injected
        self._assert_stopped(state, tree, outcome)

    @pytest.mark.asyncio
    async def test_i3_a_refusal_after_the_spawn_is_recorded_carries_its_key(
        self, scratch_root: Path, monkeypatch, tmp_path: Path
    ) -> None:
        """The boundary: a mark written once the spawn is recorded finds a running,
        recorded owner. The mark names it, and another tree's next spawn never mounts."""
        self._real_reader(monkeypatch, _ONE_TREE)
        tree, _fresh, _a, _b = self._shared_with_two_owners(scratch_root)
        state = self._spawner(monkeypatch, tmp_path, tree)
        outcome = await self._outcome(state)
        assert isinstance(outcome, state.stop), outcome
        assert ("adopt", tree, state.kill.process.pid) in state.calls
        child = "dashboard:chat-1-1790000000:subagent:run-1"
        assert trees.record_tree(child, tree)  # the allocation records the spawn
        assert trees.abandon_tree_all(tree, frozenset({_B}))
        assert child in (trees.quarantined_keys(tree) or frozenset())
        second = self._spawner(monkeypatch, tmp_path, tree)
        outcome = await self._outcome(second)
        assert isinstance(outcome, second.stop), outcome
        assert ("adopt", tree, second.kill.process.pid) not in second.calls
        assert second.runtime._shared_scratch is None

    @pytest.mark.asyncio
    async def test_i4_a_lineage_move_after_the_post_spawn_check_stops_the_child(
        self, scratch_root: Path, monkeypatch, tmp_path: Path
    ) -> None:
        """B is released into a tree of its own right after the ownership check made
        once the child exists: the directory's owners now span two trees."""
        from kiro_crew.crew_log import emit_tree, session_tree_projection

        self._real_reader(monkeypatch, _ONE_TREE)
        tree, _fresh, _a, _b = self._shared_with_two_owners(scratch_root)
        state = self._spawner(monkeypatch, tmp_path, tree)
        # The release's fold into the persisted lineage is not this test's subject.
        monkeypatch.setattr(session_tree_projection, "record_released", lambda *a, **k: None)
        real = trees.resolve_open_ownership

        async def resolved_then_released(path: Path) -> bool:
            answer = await real(path)
            if state.spawned and not state.injected and answer:
                state.injected = True
                self._real_reader(monkeypatch, _TWO_TREES)
                emit_tree._record_session_tree_decision(
                    "sid-chat-2", "chat-2-1790000000", SimpleNamespace(time=1, seq=1), None
                )
            return answer

        monkeypatch.setattr(trees, "resolve_open_ownership", resolved_then_released)
        outcome = await self._outcome(state)
        assert state.injected
        self._assert_stopped(state, tree, outcome)

    @pytest.mark.asyncio
    async def test_a_lineage_that_keeps_moving_stops_the_child_and_keeps_the_directory(
        self, scratch_root: Path, monkeypatch, tmp_path: Path
    ) -> None:
        """A lineage move lands after every ownership weighing made once the child
        exists, while the owners stay one tree: the child is stopped, and the directory,
        which nothing refused, is kept for the next spawn to check."""
        self._real_reader(monkeypatch, _ONE_TREE)
        tree, _fresh, _a, _b = self._shared_with_two_owners(scratch_root)
        state = self._spawner(monkeypatch, tmp_path, tree)
        real = trees.resolve_open_ownership
        moves: list[Path] = []

        async def resolved_then_moved(path: Path) -> bool:
            answer = await real(path)
            if state.spawned and answer:
                moves.append(path)
                trees.lineage_moved()
            return answer

        monkeypatch.setattr(trees, "resolve_open_ownership", resolved_then_moved)
        outcome = await self._outcome(state)
        assert moves
        assert ("adopt", tree, state.kill.process.pid) not in state.calls
        assert isinstance(outcome, AcpError) and outcome.transient, outcome
        state.kill.process.kill.assert_called()
        assert state.runtime._shared_scratch == tree
        assert not trees.refused_across_trees(tree)

    def _windows_resume(self, monkeypatch, tree: Path, injected: list[bool]) -> Any:
        """The resume step as it runs on Windows, writing a mark while the suspended
        child's resource ceiling is applied; ``.resumed`` lists the pids it resumed.

        Windows is read only where the spawn already branches on it for this step:
        the resume itself, and the check after the spawn that keeps the admission
        pending until it."""
        from kiro_crew import platform_compat
        from kiro_crew.acp import client as acp_client
        from kiro_crew.acp import client_spawn_env
        from kiro_crew.acp import launch as acp_launch

        resumed: list[int] = []

        async def drain(proc) -> bool:
            proc.kill()
            return True

        windows = SimpleNamespace(**{**vars(platform_compat), "IS_WINDOWS": True})
        windows.terminate_windows_asyncio_tree = drain
        windows.get_ppid = lambda pid: os.getpid()
        windows.pid_exists = lambda pid: True
        windows.resume_process_main_thread = lambda pid: resumed.append(pid) or True
        monkeypatch.setattr(acp_launch, "platform_compat", windows)

        def ceiling_while_marked(pid: int, **_kw) -> bool:
            injected.append(True)
            self._real_reader(monkeypatch, _TWO_TREES)
            _mark("quarantine", tree)
            return True

        monkeypatch.setattr(acp_client, "apply_windows_resource_ceiling", ceiling_while_marked)
        real = client_spawn_env.finish_suspended_spawn

        def finish_on_windows(*args: Any, **kwargs: Any) -> Any:
            # The client's launch tools read the family's binding too, so it is
            # swapped for the resume step alone (the launch has returned by now).
            acp_client.platform_compat = windows
            try:
                return real(*args, **kwargs)
            finally:
                acp_client.platform_compat = platform_compat

        finish_on_windows.resumed = resumed  # type: ignore[attr-defined]
        return finish_on_windows

    @pytest.mark.asyncio
    async def test_i5_a_refusal_before_the_windows_resume_never_resumes_the_child(
        self, scratch_root: Path, monkeypatch, tmp_path: Path
    ) -> None:
        """On Windows the child is created suspended and resumed after its resource
        ceiling. A mark written after the check once the child exists, while the
        ceiling is applied, leaves the child never resumed with the directory."""
        from kiro_crew.acp import runtime as runtime_mod

        self._real_reader(monkeypatch, _ONE_TREE)
        tree, _fresh, _a, _b = self._shared_with_two_owners(scratch_root)
        state = self._spawner(monkeypatch, tmp_path, tree)
        injected: list[bool] = []
        finish = self._windows_resume(monkeypatch, tree, injected)
        resumed = finish.resumed
        monkeypatch.setattr(runtime_mod, "finish_suspended_spawn", finish)
        outcome = await self._outcome(state)
        assert injected
        assert resumed == [], "the suspended child was resumed with a refused directory"
        assert isinstance(outcome, AcpError) and outcome.transient, outcome
        state.kill.process.kill.assert_called()
        assert ("adopt", tree, state.kill.process.pid) not in state.calls

    @pytest.mark.asyncio
    async def test_i5_the_client_spawn_never_resumes_a_child_refused_before_its_resume(
        self, scratch_root: Path, monkeypatch, tmp_path: Path
    ) -> None:
        """The session client's spawn, the other caller of the resume, the same way."""
        from unittest.mock import AsyncMock, MagicMock

        import kiro_crew.acp.client as client_mod
        from kiro_crew.acp import runtime_process_tree
        from kiro_crew.acp.client import AcpClient
        from kiro_crew.testing.ids import UNALLOCATABLE_PID

        self._real_reader(monkeypatch, _ONE_TREE)
        tree, _fresh, _a, _b = self._shared_with_two_owners(scratch_root)
        injected: list[bool] = []
        finish = self._windows_resume(monkeypatch, tree, injected)
        resumed = finish.resumed
        monkeypatch.setattr(client_mod, "finish_suspended_spawn", finish)
        monkeypatch.setattr(runtime_process_tree, "walk_observes_descendants", lambda: True)
        process = MagicMock(pid=UNALLOCATABLE_PID, returncode=None, stderr=None)
        process.wait = AsyncMock(return_value=-9)
        spawn = AsyncMock(return_value=process)
        monkeypatch.setattr(client_mod, "_resolve_kiro_bin", lambda *a, **k: "/usr/bin/kiro-cli")
        monkeypatch.setattr(client_mod, "ensure_agent_materialized", lambda *a, **k: None)
        monkeypatch.setattr(
            client_mod, "wrap_argv", lambda *a, **k: (["/usr/bin/kiro-cli", "acp"], None)
        )
        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        monkeypatch.setattr("kiro_crew.platform_compat.get_process_start_id", lambda pid: 1.0)
        monkeypatch.setattr("kiro_crew.session._track_pid", lambda *a, **k: None)
        monkeypatch.setattr("kiro_crew.session._track_session_pid", lambda *a, **k: None)
        monkeypatch.setattr(client_mod, "_get_child_pids", lambda *a, **k: [])
        client = AcpClient(work_dir=tmp_path / "workspace", session_key=_A, shared_scratch=tree)
        killed = AsyncMock()
        monkeypatch.setattr(client, "_kill_process", killed)
        try:
            await client._spawn()
        except Exception as exc:  # noqa: BLE001 - the test asserts on what it was
            outcome: BaseException | None = exc
        else:
            outcome = None
        finally:
            task = getattr(client, "_stderr_task", None)
            if task is not None:
                task.cancel()
        assert spawn.await_count == 1, repr(outcome)
        assert injected
        assert resumed == [], "the suspended child was resumed with a refused directory"
        assert isinstance(outcome, AcpError) and outcome.transient, outcome
        process.kill.assert_called()

    @pytest.mark.asyncio
    async def test_a_spawn_with_no_concurrent_refusal_mounts_as_before(
        self, scratch_root: Path, monkeypatch, tmp_path: Path
    ) -> None:
        self._real_reader(monkeypatch, _ONE_TREE)
        tree, _fresh, _a, _b = self._shared_with_two_owners(scratch_root)
        state = self._spawner(monkeypatch, tmp_path, tree)
        outcome = await self._outcome(state)
        assert isinstance(outcome, state.stop), outcome
        assert ("adopt", tree, state.kill.process.pid) in state.calls
        assert state.runtime._shared_scratch == tree
