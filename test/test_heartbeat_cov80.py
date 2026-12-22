"""``heartbeat`` — the loop/tick scaffolding the behavioural suites never enter.

The existing ``test_heartbeat_*`` files all drive ``_process_heartbeat_file``
directly, so everything around it is unexercised. What that leaves uncovered is
exactly the part that decides *whether* maintenance ever runs:

* ``start`` seeding HEARTBEAT.md and publishing the loop task, and ``stop``
  cancelling it (a leaked task keeps ticking after shutdown);
* ``_loop``'s two exits — the shutdown wait returning (clean stop) vs. timing
  out (normal wake-up) — and its swallow-everything guard, since a raise there
  would kill the heartbeat subsystem for the life of the process;
* ``_beat``'s tick arithmetic: FTS rebuild only on the 15th tick, history
  prune only on the 1440th, and the SEL prune whose failure must stay
  best-effort;
* the early ``return`` when HEARTBEAT.md does not exist, and the header-seeding
  branch in ``append_heartbeat_task``;
* ``_extract_tasks``'s multi-line HTML comment state machine, which silently
  turns comment prose into agent tasks if it regresses.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from scheduler_pins import scheduler_off  # noqa: F401 -- pins the off path

import kiro_crew.memory as memory_mod
from kiro_crew.heartbeat import (
    _HEADER,
    _PRUNE_OFFSET,
    _PRUNE_TICKS,
    HeartbeatService,
    _extract_tasks,
    append_heartbeat_task,
    heartbeat_lock_path,
    heartbeat_path,
    is_keep_response,
    strip_keep_sentinel,
)
from kiro_crew.memory import MemoryStore
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import await_until, finished


@pytest.fixture()
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect ``heartbeat_path()`` at a tmp workspace."""
    monkeypatch.setattr("kiro_crew.heartbeat.workspace_dir", lambda: tmp_path / "ws")
    return tmp_path / "ws"


def _memory() -> Any:
    """A MemoryStore stub whose maintenance calls are all observable."""
    mem = MagicMock()
    mem.rebuild_index.return_value = 7
    return mem


class _ImmediateExecutor:
    """Runs ``run_in_executor`` work inline so no thread pool is needed."""

    def submit(self, fn, *args, **kwargs):  # pragma: no cover - unused shape
        raise AssertionError("submit should not be called")


@pytest.fixture()
def inline_executor(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make ``loop.run_in_executor`` synchronous by handing back the real loop's default."""
    monkeypatch.setattr("kiro_crew.heartbeat.maintenance_executor", lambda: None)


class TestStartStop:
    @pytest.mark.asyncio
    @pytest.mark.usefixtures("scheduler_off")  # asserts the off-path timer task
    async def test_start_seeds_file_and_publishes_task(self, workspace: Path) -> None:
        svc = HeartbeatService(_memory(), interval=3600)
        await svc.start()
        try:
            assert heartbeat_path().read_text(encoding="utf-8") == _HEADER
            assert svc._task is not None
            assert not svc._task.done()
        finally:
            svc.stop()

    @pytest.mark.asyncio
    async def test_start_keeps_existing_file_contents(self, workspace: Path) -> None:
        workspace.mkdir(parents=True)
        heartbeat_path().write_text("# Heartbeat Tasks\n\n- [ ] zibble\n", encoding="utf-8")
        svc = HeartbeatService(_memory(), interval=3600)
        await svc.start()
        try:
            assert "zibble" in heartbeat_path().read_text(encoding="utf-8")
        finally:
            svc.stop()

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("scheduler_off")  # asserts the off-path timer task
    async def test_stop_cancels_and_clears_the_task(self, workspace: Path) -> None:
        svc = HeartbeatService(_memory(), interval=3600)
        await svc.start()
        task = svc._task
        svc.stop()
        assert svc._task is None
        assert task is not None
        with pytest.raises(asyncio.CancelledError):
            await task

    def test_stop_without_start_is_a_no_op(self) -> None:
        svc = HeartbeatService(_memory())
        svc.stop()  # must not raise
        assert svc._task is None


class TestLoop:
    @pytest.mark.asyncio
    async def test_loop_returns_when_shutdown_is_already_set(
        self, workspace: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A set shutdown event ends the loop without ever beating."""
        event = asyncio.Event()
        event.set()
        monkeypatch.setattr("kiro_crew.heartbeat.shutdown_event", event)
        svc = HeartbeatService(_memory(), interval=3600)
        beats: list[int] = []
        monkeypatch.setattr(svc, "_beat", lambda: beats.append(1))  # never awaited
        await svc._loop()
        assert beats == []

    @pytest.mark.asyncio
    async def test_loop_returns_when_shutdown_fires_during_the_wait(
        self, workspace: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Shutdown arriving mid-wait exits immediately — it does not wait out the interval."""
        event = asyncio.Event()
        monkeypatch.setattr("kiro_crew.heartbeat.shutdown_event", event)
        svc = HeartbeatService(_memory(), interval=3600)
        beats: list[int] = []
        monkeypatch.setattr(svc, "_beat", lambda: beats.append(1))  # never awaited

        loop_task = asyncio.create_task(svc._loop())
        await asyncio.sleep(0)  # let the loop reach the shutdown wait
        event.set()
        await await_until(loop_task, what="the loop exiting on shutdown")
        assert beats == []
        assert svc._tick == 0

    @pytest.mark.asyncio
    async def test_loop_beats_on_wakeup_then_exits_on_shutdown(
        self, workspace: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The wait timing out is the normal wake-up: tick increments, _beat runs."""
        event = asyncio.Event()
        monkeypatch.setattr("kiro_crew.heartbeat.shutdown_event", event)
        svc = HeartbeatService(_memory(), interval=0.001)  # type: ignore[arg-type]
        beats: list[int] = []

        async def _beat() -> None:
            beats.append(svc._tick)
            event.set()

        monkeypatch.setattr(svc, "_beat", _beat)
        await finished(svc._loop(), "the heartbeat loop exiting")
        assert beats == [1]

    @pytest.mark.asyncio
    async def test_loop_swallows_a_failing_beat(
        self, workspace: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A raising _beat must not kill the loop — it keeps ticking."""
        event = asyncio.Event()
        monkeypatch.setattr("kiro_crew.heartbeat.shutdown_event", event)
        svc = HeartbeatService(_memory(), interval=0.001)  # type: ignore[arg-type]
        calls: list[int] = []

        async def _beat() -> None:
            calls.append(svc._tick)
            if len(calls) >= 2:
                event.set()
            raise RuntimeError("zibble")

        monkeypatch.setattr(svc, "_beat", _beat)
        await finished(svc._loop(), "the heartbeat loop exiting")
        assert calls == [1, 2]


class TestBeat:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tick", "rebuilds"),
        [
            pytest.param(1, 0, id="test_ordinary_tick_only_processes_the_file"),
            pytest.param(15, 1, id="test_fifteenth_tick_rebuilds_the_fts_index"),
        ],
    )
    async def test_tick_runs_the_file_and_its_due_maintenance(
        self,
        workspace: Path,
        inline_executor: None,
        monkeypatch: pytest.MonkeyPatch,
        tick: int,
        rebuilds: int,
    ) -> None:
        mem = _memory()
        svc = HeartbeatService(mem)
        processed: list[int] = []
        real_process = svc._process_heartbeat_file

        async def _counting_process() -> None:
            processed.append(svc._tick)
            await real_process()

        monkeypatch.setattr(svc, "_process_heartbeat_file", _counting_process)
        svc._tick = tick
        await svc._beat()
        assert svc._process_task is not None
        await await_until(svc._process_task, what="the tick's file pass")
        assert processed == [tick]
        assert mem.rebuild_index.call_count == rebuilds
        mem.prune_history.assert_not_called()

    @pytest.mark.asyncio
    async def test_daily_tick_prunes_history_with_configured_retention(
        self,
        workspace: Path,
        inline_executor: None,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        cfg = MagicMock()
        cfg.memory.history_max_days = 11
        monkeypatch.setattr("kiro_crew.heartbeat.KiroCrewConfig.load", staticmethod(lambda: cfg))
        sel_obj = MagicMock()
        monkeypatch.setattr("kiro_crew.heartbeat.sel", lambda: sel_obj)

        clock = ManualClock()
        clock.install(monkeypatch, memory_mod, time=False, datetime=True)
        mem = MemoryStore(workspace=tmp_path / "store")
        mem.init()
        history = tmp_path / "store" / "memory" / "history"
        today = datetime.fromtimestamp(clock.time()).date()
        stale = history / f"{(today - timedelta(days=20)).strftime('%Y-%m-%d')}.md"
        kept = history / f"{(today - timedelta(days=5)).strftime('%Y-%m-%d')}.md"
        for f in (stale, kept):
            f.write_text("# x\n", encoding="utf-8")

        svc = HeartbeatService(mem)
        svc._tick = _PRUNE_TICKS + _PRUNE_OFFSET  # a daily prune tick
        await svc._beat()

        assert not stale.exists()
        assert kept.exists()
        sel_obj.prune.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_sel_prune_failure_is_best_effort(
        self,
        workspace: Path,
        inline_executor: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A raising SEL prune must not abort the beat, so consolidation still runs."""
        cfg = MagicMock()
        cfg.memory.history_max_days = 3
        monkeypatch.setattr("kiro_crew.heartbeat.KiroCrewConfig.load", staticmethod(lambda: cfg))
        sel_obj = MagicMock()
        sel_obj.prune.side_effect = RuntimeError("zibble")
        monkeypatch.setattr("kiro_crew.heartbeat.sel", lambda: sel_obj)

        consolidator = MagicMock()
        svc = HeartbeatService(_memory(), consolidator=consolidator)
        svc._tick = _PRUNE_TICKS + _PRUNE_OFFSET  # a daily prune tick
        await svc._beat()

        assert consolidator.check_idle_sessions.call_count == 1

    @pytest.mark.asyncio
    async def test_beat_skips_file_processing_while_already_processing(
        self, workspace: Path, inline_executor: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        svc = HeartbeatService(_memory())
        svc._processing = True
        calls: list[int] = []

        async def _process() -> None:
            calls.append(1)

        monkeypatch.setattr(svc, "_process_heartbeat_file", _process)
        svc._tick = 1
        await svc._beat()
        assert svc._process_task is None
        assert calls == []


class TestProcessFileGuards:
    @pytest.mark.asyncio
    async def test_missing_file_returns_without_calling_back(self, workspace: Path) -> None:
        called: list[str] = []

        async def _on_task(text: str, deliver: str) -> str | None:
            called.append(text)
            return None

        svc = HeartbeatService(_memory(), on_task=_on_task)
        await svc._process_heartbeat_file()
        assert called == []
        assert not heartbeat_path().exists()


class TestAppendHeartbeatTask:
    def test_seeds_the_header_when_the_file_is_absent(self, tmp_path: Path) -> None:
        target = tmp_path / "nested" / "HEARTBEAT.md"
        append_heartbeat_task("- [ ] zibble", path=target)
        text = target.read_text(encoding="utf-8")
        assert text.startswith(_HEADER)
        assert text.endswith("- [ ] zibble\n")
        assert heartbeat_lock_path(target).exists()

    def test_appends_to_an_existing_file_without_reseeding(self, tmp_path: Path) -> None:
        target = tmp_path / "HEARTBEAT.md"
        target.write_text(_HEADER + "- [ ] first\n", encoding="utf-8")
        append_heartbeat_task("- [ ] second\n\n", path=target)
        assert target.read_text(encoding="utf-8").count(_HEADER) == 1
        assert _extract_tasks(target.read_text(encoding="utf-8")) == [
            ("first", ""),
            ("second", ""),
        ]


class TestExtractTasks:
    def test_multiline_comment_block_is_not_a_task(self) -> None:
        content = (
            "# Heartbeat Tasks\n"
            "<!-- opening line\n"
            "   still inside the comment\n"
            "-->\n"
            "- [ ] real task  <!-- deliver:slack -->\n"
            "<!-- one-line comment -->\n"
            "\n"
            "-\n"
            "* starred task\n"
        )
        assert _extract_tasks(content) == [
            ("real task", "slack"),
            ("starred task", ""),
        ]

    def test_closed_comment_hides_only_its_own_contents(self) -> None:
        content = "- check CI <!-- note\n- second\n--> - after\n- third"
        assert _extract_tasks(content) == [
            ("check CI", ""),
            ("after", ""),
            ("third", ""),
        ]

    def test_unclosed_comment_hides_only_the_rest_of_its_line(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        content = "- first\n- check CI <!-- note\n- second\n- third  <!-- deliver:slack -->"
        with caplog.at_level("WARNING", logger="kiro_crew.heartbeat"):
            tasks = _extract_tasks(content)
        assert tasks == [
            ("first", ""),
            ("check CI", ""),
            ("second", ""),
            ("third", "slack"),
        ]
        warnings = [
            r.getMessage()
            for r in caplog.records
            if r.name == "kiro_crew.heartbeat" and r.levelname == "WARNING"
        ]
        assert len(warnings) == 1
        assert "line 2" in warnings[0]

    def test_comment_around_a_task_hides_its_deliver_tag_too(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        content = (
            "<!--\n- deploy prod  <!-- deliver:slack -->\n-->\n- kept  <!-- deliver:dashboard -->"
        )
        with caplog.at_level("WARNING", logger="kiro_crew.heartbeat"):
            assert _extract_tasks(content) == [("kept", "dashboard")]
        assert not [
            r
            for r in caplog.records
            if r.name == "kiro_crew.heartbeat" and r.levelname == "WARNING"
        ]

    def test_comment_closed_by_the_bang_closer_is_closed(self) -> None:
        content = "<!-- note\n- hidden\n--!>\n- kept"
        assert _extract_tasks(content) == [("kept", "")]

    def test_multiline_comment_shaped_like_a_deliver_tag_is_not_a_task(self) -> None:
        content = "<!--\ndeliver:silent\n-->\n- kept"
        assert _extract_tasks(content) == [("kept", "")]

    def test_comment_inside_a_task_line_is_dropped(self, caplog: pytest.LogCaptureFixture) -> None:
        content = "- run <!-- why --> tests  <!-- deliver:dashboard -->\n<!-- deliver:slack -->"
        with caplog.at_level("WARNING", logger="kiro_crew.heartbeat"):
            assert _extract_tasks(content) == [("run  tests", "dashboard")]
        assert not [
            r
            for r in caplog.records
            if r.name == "kiro_crew.heartbeat" and r.levelname == "WARNING"
        ]

    def test_keep_sentinel_helpers(self) -> None:
        assert is_keep_response("all done heartbeat_keep") is True
        assert is_keep_response("all done") is False
        assert is_keep_response(None) is False
        assert strip_keep_sentinel("  work left HEARTBEAT_KEEP ") == "work left"
