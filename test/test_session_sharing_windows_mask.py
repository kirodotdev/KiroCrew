"""Sub-agent placement under the Windows harness mask.

A masked host process writes only in the folders it was spawned with, so a run
whose cwd lies outside them takes a process of its own.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from test_session_sharing import _cfg_patch, _mock_ctx_builder_auto, _mock_sessions

from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX, ACP_BACKEND_KIRO
from kiro_crew.subagent import SubagentInfo, SubagentManager

pytestmark = pytest.mark.usefixtures("healthy_host_memory")


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers) -> None:
    """Every manager built here opens tasks.db; close it at teardown, not at GC."""


class TestWindowsMaskedHostCwd:
    """On Windows a masked host writes only in the folders it was spawned with.

    The mask labels its spawn project and scratch writable once, at spawn, so a
    sub-agent whose cwd lies outside them (an ``isolate`` worktree beside the
    repository, another project) takes a process of its own, whose spawn labels it.
    """

    REPO = os.path.abspath(os.path.join(os.sep, "work", "repo"))
    SCRATCH = os.path.abspath(os.path.join(os.sep, "scratch", "s1"))

    def _manager(self, *, backend=ACP_BACKEND_CODEX, wrapped=True, host=True):
        sessions = _mock_sessions(sharing_eligible=True)
        runtime = sessions.get_subagent_runtime.return_value
        runtime.acp_backend = backend
        runtime.subagent_departed = False
        runtime._sandbox_wrapped_by_crew = wrapped
        runtime._spawn_write_dirs = (self.REPO, self.SCRATCH)
        if host:
            parent_client = MagicMock(spec=AcpSessionProvider)
            parent_client._runtime = runtime
            sessions.get_provider.return_value = MagicMock(client=parent_client)
        else:
            # No started host: the run would open a companion on bg-runtime.
            sessions._subagent_runtimes = {}
            sessions.get_provider.return_value = MagicMock(client=MagicMock(backend=backend))
        return SubagentManager(
            sessions=sessions, ctx_builder=_mock_ctx_builder_auto(), is_yolo=lambda: True
        )

    def _decide(self, manager, monkeypatch, *, windows=True, **fields):
        from kiro_crew import platform_compat

        monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
        info = SubagentInfo(id="wt", task="t", parent_session_key="dashboard:slot1", **fields)
        with _cfg_patch(session_sharing=True):
            return manager._should_use_session_sharing(info), info._placement_reason

    @pytest.mark.parametrize(
        "cwd",
        [
            os.path.join(os.sep, "work", "repo-wt-run1"),
            os.path.join(os.sep, "work", "other"),
            os.path.join(os.sep, "work", "repo2"),
        ],
    )
    def test_a_cwd_outside_the_spawn_folders_takes_its_own_process(self, cwd, monkeypatch):
        shared, reason = self._decide(self._manager(), monkeypatch, cwd=os.path.abspath(cwd))
        assert shared is False
        assert reason == "a cwd the parent's masked Windows process cannot write"

    @pytest.mark.parametrize("made", [False, True])
    def test_an_isolate_run_takes_its_own_process_before_and_after_its_worktree(
        self, made, monkeypatch
    ):
        # Admission prices the run before the worktree exists; the start must agree,
        # even when the worktree lands inside a spawn folder.
        worktree = SimpleNamespace(cwd=os.path.join(self.REPO, "wt")) if made else None
        cwd = worktree.cwd if worktree else self.REPO
        shared, reason = self._decide(
            self._manager(), monkeypatch, cwd=cwd, isolate="worktree", worktree=worktree
        )
        assert shared is False
        # The log names isolation, not a write denial, for a worktree that may be writable.
        assert reason == "an isolate run under a masked Windows parent"

    def test_no_started_host_on_a_masked_harness_takes_its_own_process(self, monkeypatch):
        shared, _ = self._decide(self._manager(host=False), monkeypatch, cwd=self.REPO)
        assert shared is False

    @pytest.mark.parametrize("host", [True, False])
    def test_a_run_with_no_cwd_of_its_own_keeps_its_placement(self, host, monkeypatch):
        # A dedicated start would move it out of the pool workspace it shares in.
        shared, _ = self._decide(self._manager(host=host), monkeypatch)
        assert shared is True

    @pytest.mark.parametrize(
        "cwd", [REPO, os.path.join(REPO, "src"), os.path.join(SCRATCH, "brief")]
    )
    def test_a_cwd_inside_the_spawn_folders_still_shares(self, cwd, monkeypatch):
        shared, _ = self._decide(self._manager(), monkeypatch, cwd=cwd)
        assert shared is True

    @pytest.mark.parametrize(
        ("windows", "backend", "wrapped"),
        [
            (False, ACP_BACKEND_CODEX, True),
            (True, ACP_BACKEND_KIRO, True),
            (True, ACP_BACKEND_CODEX, False),
        ],
    )
    def test_an_unmasked_host_still_shares_any_cwd(self, windows, backend, wrapped, monkeypatch):
        manager = self._manager(backend=backend, wrapped=wrapped)
        other = os.path.abspath(os.path.join(os.sep, "work", "repo-wt-run1"))
        shared, _ = self._decide(manager, monkeypatch, windows=windows, cwd=other)
        assert shared is True
