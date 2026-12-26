"""A chat turn and a queue drain read their two settings from the config memo.

Every chat turn's slash gate reads ``agent.provider`` on the event loop, and every
queued message the drain starts reads ``dashboard.merge_queued_messages`` there.
Both go through ``load_memo.memoized``, so a repeat with the config files
unchanged rebuilds no settings tree from either site, and an edit to the config
reaches the next turn or drain. Rebuilds are counted by the file that asked for
them (``KiroCrewConfig._load_resolved``), so a load made by another module does not
move these counts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_runner_coverage_helpers import _slot, _state
from chat_test_helpers import _make_app, _make_state

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import load_memo, paths
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import chat_runner

_GATE = str(Path("chat_turn", "slash_commands.py"))
_DRAIN = str(Path("chat_turn", "queue_drain.py"))


@pytest.fixture
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: home)
    load_memo.forget()
    yield home
    load_memo.forget()


def _write_config(home: Path, section: str, field: str, value: object) -> None:
    config = home / "config.json"
    data = json.loads(config.read_text()) if config.exists() else {}
    data.setdefault(section, {})[field] = value
    staged = home / "config.json.tmp"
    staged.write_text(json.dumps(data))
    replace_with_retry(staged, config)


def _rebuilds_from(monkeypatch: pytest.MonkeyPatch, site: str) -> list[str]:
    """Record each full config rebuild requested from a frame in the file *site*,
    leaving the real ``load`` bound (the memo answers only for the real loader)."""
    callers: list[str] = []
    real = KiroCrewConfig._load_resolved.__func__

    def counting(cls):
        frame = sys._getframe(1)
        while frame is not None:
            if frame.f_code.co_filename.endswith(site):
                callers.append(frame.f_code.co_filename)
                break
            frame = frame.f_back
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    return callers


# ── the turn's slash gate ──


class _Turn:
    """One warm dashboard chat turn through ``POST /api/chat`` with a stub backend."""

    def __init__(self, tmp_path: Path) -> None:
        self.state = _make_state(tmp_path)
        self.state.broadcast_ws = MagicMock()
        self.state.push_slots_update = MagicMock()
        self.state.push_refresh = MagicMock()
        self.state.context_builder = None
        self.state.consolidator = None
        self.state._hook_store = None
        self.state._yolo = False
        self.state.slack_client = None
        self.streamed: list[str] = []

        async def _stream(message):
            self.streamed.append(message)
            yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="made-up reply")
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

        async def _stream_command(message):
            yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="made-up reply")
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

        client = MagicMock()
        client.stream = _stream
        client.stream_command = _stream_command
        client.context_usage_pct = MagicMock(return_value=1.0)
        client.client = None
        self.state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
        self.slot = self.state.get_or_create_slot("s1")
        self.slot._titled = True

    async def send(self, http: TestClient, message: str) -> None:
        resp = await http.post("/api/chat", json={"slot": "s1", "message": message})
        await asyncio.wait_for(resp.read(), timeout=30)
        resp.close()
        for _ in range(200):
            tasks = [t for t in self.state._background_tasks if not t.done()]
            if not tasks:
                break
            await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_warm_turn_rebuilds_no_config_from_the_slash_gate(
    data_home, tmp_path, monkeypatch
) -> None:
    turn = _Turn(tmp_path)
    async with TestClient(TestServer(_make_app(turn.state))) as http:
        await turn.send(http, "made-up first message")
        gate_loads = _rebuilds_from(monkeypatch, _GATE)
        await turn.send(http, "made-up second message")
    assert len(turn.streamed) == 2
    assert gate_loads == []


@pytest.mark.asyncio
async def test_a_config_edit_is_read_again_by_the_next_turns_slash_gate(
    data_home, tmp_path, monkeypatch
) -> None:
    turn = _Turn(tmp_path)
    async with TestClient(TestServer(_make_app(turn.state))) as http:
        await turn.send(http, "made-up first message")
        gate_loads = _rebuilds_from(monkeypatch, _GATE)
        await asyncio.to_thread(_write_config, data_home, "agent", "chat_turn_timeout_secs", 1234)
        await turn.send(http, "made-up second message")
    assert len(turn.streamed) == 2
    assert len(gate_loads) == 1


@pytest.mark.asyncio
async def test_a_replaced_loader_is_asked_on_every_turn(data_home, tmp_path) -> None:
    turn = _Turn(tmp_path)
    asked_by_gate: list[str] = []
    config = KiroCrewConfig()

    def loader() -> KiroCrewConfig:
        frame = sys._getframe(1)
        while frame is not None:
            if frame.f_code.co_filename.endswith(_GATE):
                asked_by_gate.append("asked")
                break
            frame = frame.f_back
        return config

    with patch.object(KiroCrewConfig, "load", loader):
        async with TestClient(TestServer(_make_app(turn.state))) as http:
            await turn.send(http, "made-up first message")
            await turn.send(http, "made-up second message")
            await turn.send(http, "made-up third message")
    assert len(asked_by_gate) == 3


@pytest.mark.asyncio
async def test_a_load_that_raises_is_asked_again_by_the_next_turn(
    data_home, tmp_path, monkeypatch
) -> None:
    turn = _Turn(tmp_path)
    asked_by_gate: list[str] = []

    def failing(cls):
        frame = sys._getframe(1)
        while frame is not None:
            if frame.f_code.co_filename.endswith(_GATE):
                asked_by_gate.append("asked")
                break
            frame = frame.f_back
        raise RuntimeError("made-up load failure")

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(failing))
    async with TestClient(TestServer(_make_app(turn.state))) as http:
        for _ in range(2):
            await turn.send(http, "made-up message")
    assert turn.streamed == []
    assert len(asked_by_gate) == 2


# ── the queue drain ──


async def _drain(tmp_path: Path, texts: list[str]) -> str:
    """Drain a slot holding *texts*; the message the started turn was handed."""
    state, slot = _state(tmp_path), _slot()
    for text in texts:
        slot.queue_append(text)
    state.subagents = None
    with (
        patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
        patch.object(chat_runner, "_run_chat", new=MagicMock(return_value=MagicMock())) as run,
    ):
        assert await chat_runner._start_next_queued_turn(state, slot) is True
    return run.call_args.args[2]


@pytest.mark.asyncio
async def test_a_warm_drain_rebuilds_no_config_from_the_queue_drain(
    data_home, tmp_path, monkeypatch
) -> None:
    await _drain(tmp_path, ["one", "two"])
    drain_loads = _rebuilds_from(monkeypatch, _DRAIN)
    await _drain(tmp_path, ["three", "four"])
    await _drain(tmp_path, ["five", "six"])
    assert drain_loads == []


@pytest.mark.asyncio
async def test_a_config_edit_reaches_the_next_drain(data_home, tmp_path) -> None:
    await asyncio.to_thread(_write_config, data_home, "dashboard", "merge_queued_messages", False)
    assert await _drain(tmp_path, ["one", "two"]) == "one"
    await asyncio.to_thread(_write_config, data_home, "dashboard", "merge_queued_messages", True)
    assert await _drain(tmp_path, ["one", "two"]) == "[2 queued messages merged]\n\none\n\ntwo"


@pytest.mark.asyncio
async def test_a_replaced_loader_is_asked_on_every_drain(data_home, tmp_path) -> None:
    loader = MagicMock()
    loader.return_value.dashboard.merge_queued_messages = False
    with patch.object(KiroCrewConfig, "load", loader):
        assert await _drain(tmp_path, ["one", "two"]) == "one"
        loader.return_value.dashboard.merge_queued_messages = True
        assert await _drain(tmp_path, ["one", "two"]) == "[2 queued messages merged]\n\none\n\ntwo"
    assert loader.call_count == 2


@pytest.mark.asyncio
async def test_a_load_that_raises_warns_and_drains_one_message_every_time(
    data_home, tmp_path, monkeypatch, caplog
) -> None:
    def failing(cls):
        raise RuntimeError("made-up load failure")

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(failing))
    with caplog.at_level(logging.WARNING):
        assert await _drain(tmp_path, ["one", "two"]) == "one"
        assert await _drain(tmp_path, ["one", "two"]) == "one"
    warned = [r for r in caplog.records if "falling back to sequential dequeue" in r.getMessage()]
    assert len(warned) == 2
