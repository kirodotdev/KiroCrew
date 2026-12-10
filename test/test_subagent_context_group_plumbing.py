"""Tests for the plumbing that carries context-group flags to the sub-agent.

The parent decides the flags at spawn, and every path that re-materializes a run from stored
fields must carry them: the stagger queue (where most of a large fan-out waits) and the
retry endpoint. ``spawn_continue`` is not in that list: a resumed session skips context
rebuilding, so the flags cannot apply to it.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.subagent import (
    SubagentInfo,
    SubagentManager,
    _context_groups_field,
    _context_groups_of,
)
from kiro_crew.subagent_manager.continuation import ContinuationCoordinator
from kiro_crew.subagent_persistence import create_agent_folder, read_state

# ``SubagentManager.spawn`` refuses -- registering no task -- while the host
# looks short of memory, which is the runner's state, not this test's input.
pytestmark = pytest.mark.usefixtures("healthy_host_memory")


def _mock_sessions() -> MagicMock:
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_approval_policy = MagicMock(return_value="auto")
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    sessions.has_session = MagicMock(return_value=True)
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    return sessions


def _mock_ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.hooks.auto_approve_subagent_spawn = True
    return ctx


def _mgr() -> SubagentManager:
    return SubagentManager(sessions=_mock_sessions(), ctx_builder=_mock_ctx())


class TestDefaults:
    def test_all_groups_on_by_default(self):
        """A caller that says nothing gets the context a normal session gets."""
        info = SubagentInfo(id="a1", task="t")
        assert info.include_memory is True
        assert info.include_lessons is True
        assert info.include_project is True

    @pytest.mark.asyncio
    async def test_spawn_defaults_to_all_on(self):
        mgr = _mgr()
        mgr._run = AsyncMock()  # type: ignore[method-assign]
        info = mgr.spawn("do the thing")
        assert info is not None
        assert (info.include_memory, info.include_lessons, info.include_project) == (
            True,
            True,
            True,
        )


class TestFlagsReachTheRecord:
    @pytest.mark.asyncio
    async def test_spawn_threads_flags_onto_info(self):
        mgr = _mgr()
        mgr._run = AsyncMock()  # type: ignore[method-assign]
        info = mgr.spawn("read these files", include_memory=False, include_project=False)
        assert info is not None
        assert info.include_memory is False
        assert info.include_lessons is True
        assert info.include_project is False


class TestQueueRoundTrip:
    """A queued spawn must start with the scope its caller chose."""

    def test_delegation_evidence_survives_queue_and_dispatch(self):
        mgr = _mgr()
        mgr._should_stagger_queue = MagicMock(return_value=(True, False))
        evidence = {
            "reason": "parent_parallel",
            "details": "parent owns backend",
            "source": "model_claim",
        }
        info = mgr.spawn("child owns docs", delegation=evidence)
        assert info is not None and info.queued
        assert info.delegation == evidence
        assert mgr._queue[0]["delegation"] == evidence
        captured = {}
        mgr.spawn = lambda **kwargs: captured.update(kwargs)
        mgr._max_concurrent = 4
        mgr._running_count = 0
        mgr._spawn_stagger_secs = 0.0
        mgr._drain_queue()
        assert captured["delegation"] == evidence

    @pytest.mark.asyncio
    async def test_started_run_persists_model_declared_evidence(self):
        mgr = _mgr()
        mgr._run = AsyncMock()
        evidence = {
            "reason": "user_requested",
            "details": "Please use one reviewer",
            "source": "model_claim",
        }
        info = mgr.spawn("review", delegation=evidence)
        assert info is not None and not info.queued
        assert info.delegation == evidence
        # ``_run`` is a double here, so nothing else waits for the folder write.
        await mgr._await_spawn_record(info)
        assert (await asyncio.to_thread(read_state, info.id))["delegation"] == evidence

    def test_queue_entry_carries_flags(self):
        mgr = _mgr()
        # Force the stagger gate so the spawn queues instead of starting.
        mgr._should_stagger_queue = MagicMock(return_value=(True, False))  # type: ignore[method-assign]
        info = mgr.spawn("summarize this log", include_memory=False)
        assert info is not None and info.queued is True
        assert len(mgr._queue) == 1
        entry = mgr._queue[0]
        assert entry["include_memory"] is False
        assert entry["include_lessons"] is True
        assert entry["include_project"] is True

    def test_queued_placeholder_reports_the_scope(self):
        """spawn_list shows queued members too, so the record must carry it."""
        mgr = _mgr()
        mgr._should_stagger_queue = MagicMock(return_value=(True, False))  # type: ignore[method-assign]
        info = mgr.spawn("summarize this log", include_lessons=False)
        assert info is not None
        assert info.include_lessons is False

    def test_drained_spawn_receives_the_flags(self):
        """The drain forwards the FULL kwarg set, flags included."""
        mgr = _mgr()
        mgr._should_stagger_queue = MagicMock(return_value=(True, False))  # type: ignore[method-assign]
        mgr.spawn("validate this finding", include_memory=False, include_project=False)
        captured: dict[str, object] = {}

        def _capture(**kwargs: object) -> None:
            captured.update(kwargs)

        mgr.spawn = _capture  # type: ignore[method-assign]
        mgr._max_concurrent = 4
        mgr._running_count = 0
        mgr._spawn_stagger_secs = 0.0
        mgr._drain_queue()
        assert captured["include_memory"] is False
        assert captured["include_lessons"] is True
        assert captured["include_project"] is False


class TestContinuationInheritsScope:
    """A continuation rebuilds session context, so it must inherit the scope.

    ``get_or_create`` returns ``is_new=True`` even after ``session/load``, so
    ``build_message`` runs the full context path; un-inherited, a memoryless run regains it.
    """

    def test_inherits_from_the_live_record(self):
        mgr = _mgr()
        original = SubagentInfo(id="conv1", task="t", include_memory=False, include_project=False)
        mgr._agents["conv1"] = original
        assert mgr._inherited_context_groups("conv1") == (False, True, False)

    @pytest.mark.parametrize(
        ("state", "expected"),
        [
            pytest.param(
                {"context_groups": "lessons,project"},
                (False, True, True),
                id="test_falls_back_to_persisted_scope",
            ),
            # An empty recorded scope means "all withheld", not "unknown".
            pytest.param(
                {"context_groups": ""},
                (False, False, False),
                id="test_all_groups_withheld_is_not_confused_with_a_legacy_run",
            ),
            pytest.param(
                {"id": "old"},
                (True, True, True),
                id="test_run_predating_the_field_defaults_to_all_on",
            ),
        ],
    )
    def test_falls_back_to_the_persisted_record(self, monkeypatch, state, expected):
        mgr = _mgr()
        seen: list[str] = []

        def _read_state(agent_id):
            seen.append(agent_id)
            return state

        monkeypatch.setattr("kiro_crew.subagent.read_state", _read_state)
        assert mgr._inherited_context_groups("gone") == expected
        assert seen == ["gone"]

    def test_continue_conversation_forwards_the_inherited_scope(self, monkeypatch):
        """End-to-end: the flags reach spawn(), not just the helper."""
        mgr = _mgr()
        evidence = {"reason": "specialist", "details": "blind review", "source": "model_claim"}
        mgr._agents["conv2"] = SubagentInfo(
            id="conv2", task="t", include_memory=False, delegation=evidence
        )
        monkeypatch.setattr(mgr, "_conversation_busy", lambda _k: None)
        monkeypatch.setattr(mgr._sessions, "resumable_sid", lambda _k: "sid-1")
        monkeypatch.setattr(mgr, "_promote_conversation", lambda *_a: None)
        captured: dict[str, object] = {}
        monkeypatch.setattr(mgr, "spawn", lambda *_a, **kw: captured.update(kw))
        mgr.continue_conversation("conv2", "follow up")
        assert captured["delegation"] == evidence
        assert captured["include_memory"] is False
        assert captured["include_lessons"] is True
        assert captured["include_project"] is True

    @pytest.mark.parametrize(
        "model", [None, "caller-model"], ids=["inherited-model", "named-model"]
    )
    def test_continue_conversation_keeps_the_live_task_kind(self, monkeypatch, model):
        """The kind still resolves its effort when a caller names a model."""
        mgr = _mgr()
        mgr._agents["conv-kind"] = SubagentInfo(id="conv-kind", task="t", task_kind="coding")
        monkeypatch.setattr(mgr, "_conversation_busy", lambda _k: None)
        monkeypatch.setattr(mgr._sessions, "resumable_sid", lambda _k: "sid-1")
        monkeypatch.setattr(mgr, "_promote_conversation", lambda *_a: None)
        captured: dict[str, object] = {}
        monkeypatch.setattr(mgr, "spawn", lambda *_a, **kw: captured.update(kw))

        mgr.continue_conversation("conv-kind", "follow up", model=model)

        assert captured["task_kind"] == "coding"
        assert captured["model"] == model

    def test_continue_conversation_runs_where_the_run_ran(self, monkeypatch, tmp_path):
        """A continuation must carry the caller's cwd into spawn(), verbatim.

        An empty cwd resolves to the pool project before agent validation, so a
        project-local agent reads "unknown agent" and callers respawn from the digest alone.
        Discovering the cwd here would put a blocking filesystem probe on the event loop.
        """
        mgr = _mgr()
        mgr._agents["conv3"] = SubagentInfo(id="conv3", task="t")
        monkeypatch.setattr(mgr, "_conversation_busy", lambda _k: None)
        monkeypatch.setattr(mgr._sessions, "resumable_sid", lambda _k: "sid-1")
        monkeypatch.setattr(mgr, "_promote_conversation", lambda *_a: None)
        proj = tmp_path / "alpha"
        proj.mkdir()
        captured: dict[str, object] = {}
        monkeypatch.setattr(mgr, "spawn", lambda *_a, **kw: captured.update(kw))

        mgr.continue_conversation("conv3", "follow up", cwd=str(proj))
        assert captured["cwd"] == str(proj)

        # No caller cwd -> nothing invented here; spawn applies its own default.
        # A recorded state.json must NOT be consulted on this path.
        monkeypatch.setattr("kiro_crew.subagent.read_state", lambda _id: {"cwd": str(proj)})
        captured.clear()
        mgr.continue_conversation("conv3", "follow up")
        assert captured["cwd"] == ""

    def test_recorded_cwd_is_resolved_off_loop_not_inside_continue(self, monkeypatch, tmp_path):
        """`continue_conversation` is synchronous and runs on the gateway's event
        loop, so it must NOT probe the recorded path itself -- a stalled network
        mount would freeze the gateway and its heartbeat. The blocking work lives
        in `recorded_cwd`, which async callers hand to `asyncio.to_thread`."""
        mgr = _mgr()
        proj = tmp_path / "alpha"
        proj.mkdir()
        monkeypatch.setattr("kiro_crew.subagent.read_state", lambda _id: {"cwd": str(proj)})
        assert mgr.recorded_cwd("conv9") == str(proj)

        # A project that does not exist is forwarded ANYWAY, so `spawn` refuses
        # it. Filtering this to "" would be unsafe because an empty cwd resolves
        # to the POOL project, so a follow-up naming relative files would then edit
        # an unrelated repository.
        # A loud refusal is recoverable; a silent write to the wrong tree is not.
        gone = tmp_path / "deleted-project"
        monkeypatch.setattr(
            "kiro_crew.subagent.read_state",
            lambda _id: {"cwd": str(gone)},
        )
        assert mgr.recorded_cwd("conv9") == str(gone)
        # Only a run that never recorded a cwd yields "": for it the pool default
        # is right, because there is no project to miss.
        monkeypatch.setattr("kiro_crew.subagent.read_state", lambda _id: {})
        assert mgr.recorded_cwd("conv9") == ""

        # And the synchronous path carries no probe of its own -- the sync entry
        # plus the prelude it shares with the async one, which is where every
        # check and every state read now live. Comments are stripped first: the
        # code explains the hazard by naming the call, and a scan that counted
        # prose would fail on its own documentation.
        src = Path(ContinuationCoordinator.__module__.replace(".", "/") + ".py")
        src = (Path(__file__).parents[1] / "src" / src).read_text(encoding="utf-8")
        bodies = {
            node.name: ast.get_source_segment(src, node) or ""
            for node in ast.walk(ast.parse(src))
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        body = "\n".join(
            bodies[name] for name in ("continue_conversation_impl", "_continue_prelude_impl")
        )
        code = "\n".join(ln for ln in body.splitlines() if not ln.lstrip().startswith("#"))
        assert "is_dir(" not in code, "a blocking probe is back on the event loop"
        assert "read_state(" in code, "premise: the seed read is still there to compare"
        assert (
            "_continue_prelude(" in bodies["continue_conversation_impl"]
        ), "premise: the sync entry still runs the shared prelude"


class TestScopePersistence:
    """The scope must be on disk from folder creation, not a later merge.

    A continuation resolves an evicted run's scope from ``state.json``; if the
    write were deferred to a read-modify-write after the run started, a failed
    update would silently widen the follow-up turn's scope.
    """

    def test_encoding_round_trips_through_the_helper(self):
        info = SubagentInfo(id="r1", task="t", include_memory=False)
        assert _context_groups_field(info) == "lessons,project"
        assert _context_groups_of(info) == frozenset({"lessons", "project"})

    def test_all_withheld_encodes_as_empty_string(self):
        """Distinct from a legacy run, where the key is absent entirely."""
        info = SubagentInfo(
            id="r2",
            task="t",
            include_memory=False,
            include_lessons=False,
            include_project=False,
        )
        assert _context_groups_field(info) == ""

    def test_folder_creation_records_the_scope(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.subagent_persistence._subagents_dir", lambda: tmp_path)
        create_agent_folder("r3", task="t", context_groups="lessons")
        assert (read_state("r3") or {}).get("context_groups") == "lessons"

    def test_scope_survives_to_inheritance_without_the_live_record(self, tmp_path, monkeypatch):
        """The real write -> real read path, not a patched read_state."""
        monkeypatch.setattr("kiro_crew.subagent_persistence._subagents_dir", lambda: tmp_path)
        mgr = _mgr()
        info = SubagentInfo(id="r4", task="t", include_memory=False, include_project=False)
        mgr._log_spawned(info)
        mgr._agents.pop("r4", None)  # simulate eviction of the completed run
        assert mgr._inherited_context_groups("r4") == (False, True, False)
