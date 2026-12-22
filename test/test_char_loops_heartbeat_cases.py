"""Characterization: HEARTBEAT.md cases the event-routing matrix found unpinned.

Event-routing plan, Phase 0 (matrix ``loops.md``, section HB). Each test pins TODAY's
behaviour of one ``MISSING`` row; its docstring starts with the row id. Passes are
driven at the real ``HeartbeatService._process_heartbeat_file`` over a file in
``tmp_path`` with a fake clock, as ``test_heartbeat_keep_backoff.py`` does.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from crew_pause_store import isolate_pause_store
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row

import kiro_crew.heartbeat as hb_mod
import kiro_crew.slack.gateway as gw_mod
from kiro_crew.heartbeat import _HEADER, _KEEP_SENTINEL, HeartbeatService
from kiro_crew.session import HEARTBEAT_KEY

TICK = 60


def _service(mp: pytest.MonkeyPatch, path: Path, on_task, *, backoff: bool) -> HeartbeatService:
    cfg = SimpleNamespace(heartbeat=SimpleNamespace(keep_backoff=backoff))
    mp.setattr(hb_mod.KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))
    mp.setattr(hb_mod, "heartbeat_path", lambda: path)
    return HeartbeatService(memory=SimpleNamespace(), on_task=on_task, interval=TICK)


@pytest.mark.asyncio
async def test_a_restart_starts_the_keep_ladder_again(tmp_path: Path, monkeypatch) -> None:
    """HB-13: the keep-backoff table lives in memory only. A task kept twice waits out
    its 120 s rung on the old service; a fresh service (a restart) runs it at once."""
    path = tmp_path / "HEARTBEAT.md"
    path.write_text(_HEADER + "- watch the build\n", encoding="utf-8")
    now = [0]
    ran: list[tuple[str, int]] = []

    def on_task_for(name: str):
        async def on_task(text: str, _deliver: str) -> str:
            ran.append((name, now[0]))
            return "still open " + _KEEP_SENTINEL

        return on_task

    old = _service(monkeypatch, path, on_task_for("old"), backoff=True)
    old._clock = lambda: now[0]
    for _ in range(3):  # runs at 0 and 60; at 120 it waits for 60 + 120
        await old._process_heartbeat_file()
        now[0] += TICK
    assert ran == [("old", 0), ("old", 60)]

    now[0] = 120
    fresh = _service(monkeypatch, path, on_task_for("fresh"), backoff=True)
    fresh._clock = lambda: now[0]
    await fresh._process_heartbeat_file()
    assert ran[-1] == ("fresh", 120)
    assert "watch the build" in path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_a_running_tasks_line_edited_mid_tick_survives_its_finish(
    tmp_path: Path, monkeypatch
) -> None:
    """HB-22: the operator edits the line of a task while its turn runs, and the turn
    finishes. The rewrite drops only lines whose text matches the finished task, so the
    edited line stays (and runs as a new task next tick); the other lines are kept."""
    path = tmp_path / "HEARTBEAT.md"
    path.write_text(_HEADER + "- fix the docs\n- other task\n", encoding="utf-8")
    seen: list[str] = []

    async def on_task(text: str, _deliver: str) -> str:
        seen.append(text)
        if text == "fix the docs":
            body = path.read_text(encoding="utf-8")
            path.write_text(body.replace("- fix the docs\n", "- fix the docs v2\n"), "utf-8")
            return "done"
        return "still open " + _KEEP_SENTINEL

    svc = _service(monkeypatch, path, on_task, backoff=False)
    await svc._process_heartbeat_file()
    assert sorted(seen) == ["fix the docs", "other task"]
    body = path.read_text(encoding="utf-8")
    assert "- fix the docs v2\n" in body and "- other task\n" in body
    assert hb_mod._extract_tasks(body) == [("fix the docs v2", ""), ("other task", "")]


@pytest.mark.asyncio
async def test_a_file_deleted_mid_tick_is_reseeded_with_only_the_kept_tasks(
    tmp_path: Path, monkeypatch
) -> None:
    """HB-25: HEARTBEAT.md removed while a pass runs. The rewrite finds no file and
    writes the header plus the kept task (deliver tag included); the finished task and
    every note the deleted file held are gone."""
    path = tmp_path / "HEARTBEAT.md"
    path.write_text(
        _HEADER + "## notes\n- done soon\n- keep me  <!-- deliver:dashboard -->\n",
        encoding="utf-8",
    )

    async def on_task(text: str, _deliver: str) -> str:
        if path.exists():
            path.unlink()
        return "still open " + _KEEP_SENTINEL if text == "keep me" else "finished"

    svc = _service(monkeypatch, path, on_task, backoff=False)
    await svc._process_heartbeat_file()
    assert path.read_text(encoding="utf-8") == (_HEADER + "- keep me  <!-- deliver:dashboard -->\n")


@pytest.mark.asyncio
async def test_a_paused_heartbeat_key_does_not_stop_a_task_turn(tmp_path: Path, monkeypatch):
    """HB-27: HEARTBEAT.md tasks are the operator's queue under ``_hb``, bound to no
    Bot, and the task path reads no pause record: with a pause recorded on the
    heartbeat key, the task still runs its turn and its reply is delivered.

    Finding: a Bot or crew Pause has no effect on HEARTBEAT.md tasks today; a router
    that applied the Bot pause gate to every source would change this."""
    from kiro_crew import crew_pause

    isolate_pause_store(monkeypatch, tmp_path / "crew-pause.json")
    crew_pause.pause(HEARTBEAT_KEY, [], [])
    assert crew_pause.root_paused(HEARTBEAT_KEY)

    orch = gw_mod.GatewayOrchestrator.__new__(gw_mod.GatewayOrchestrator)
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(MagicMock(), False, False))
    sessions.release = MagicMock()
    orch.sessions = sessions
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("full message", None))
    ctx.conversation_log = None
    orch.ctx_builder = ctx
    orch.consolidator = None
    orch._heartbeat_approval = AsyncMock(return_value=True)
    orch._deliver_result = AsyncMock()
    turns: list[str] = []

    async def stream(_client, message, **_kw) -> str:
        turns.append(message)
        return "all clear"

    monkeypatch.setattr(gw_mod, "stream_and_collect", stream)
    captured = {}

    async def fake_start(self) -> None:
        captured["on_task"] = self._on_task

    monkeypatch.setattr(gw_mod.HeartbeatService, "start", fake_start)
    await orch._init_heartbeat()
    result = await captured["on_task"]("check the queue", "")
    assert turns == ["full message"]
    assert hb_mod._should_keep(result) is False
    orch._deliver_result.assert_awaited_once()
