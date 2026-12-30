"""A chat whose load is cut by its engine's end loads its record on the next engine.

Two shared engines can stop answering together. A chat that left the first is placed on
the second before that one is found stuck, and its load ends with it. Started fresh there,
the chat is told its conversation without the tool calls, so the model runs again what it
had already started.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from test_kas_hung_start import _Engine

from kiro_crew.providers import chat_share_fabric
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.wait import await_until

pytestmark = [pytest.mark.usefixtures("runtime_fabric_on"), pytest.mark.asyncio]


class _Share:
    """A placement that seats the chat on *engines* one after another."""

    joined = True
    leases_on_runtime = 2

    def __init__(self, engines: list[_Engine]) -> None:
        self._engines = iter(engines)
        self.lease: str | None = None

    async def place(self, _spawn: object, _scratch: object = None) -> _Engine:
        self.lease = "lease"
        return next(self._engines)

    async def replace_dead(self, spawn: object, scratch: object = None) -> _Engine:
        return await self.place(spawn, scratch)


async def _resume(engines: list[_Engine], tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Resume ``sess-1`` over *engines*: the provider, the loads asked and the new sessions."""
    loads: list[_Engine] = []

    async def load(_self: object, runtime: _Engine, _file: str, sid: str, *_a, **kw):
        assert sid == "sess-1" and kw["require_replay"] is True
        loads.append(runtime)
        if runtime.handle is None and not runtime.answers:
            runtime.ended.set()
        return runtime.handle

    async def placed(*_a: object, **_kw: object) -> _Share:
        return _Share(engines)

    monkeypatch.setattr("kiro_crew.providers.chat_share.resolve_chat_share", placed)
    monkeypatch.setattr(chat_share_fabric, "mark_started", lambda *_a: None)
    monkeypatch.setattr(AcpProvider, "_load_session_with_retry", load)
    provider = AcpProvider(acp_backend="kas")
    provider._client._work_dir = str(tmp_path)
    provider._client._resume_session_id = "sess-1"
    seated = lambda h, r, **_kw: SimpleNamespace(_handle=h, _runtime=r, resumed=False)  # noqa: E731
    with patch("kiro_crew.providers.acp.AcpSessionProvider", side_effect=seated):
        start = asyncio.ensure_future(provider._start_kiro_runtime())
        await await_until(start, what="a resume over the engines given")
    return provider, loads


def _stuck() -> _Engine:
    return _Engine(answers=False)


def _well(name: str) -> _Engine:
    return _Engine(answers=True, handle=_handle(name))


def _handle(name: str) -> object:
    from test_kas_hung_start import _handle as handle

    made = handle()
    made.session_id = name
    return made


@pytest.mark.parametrize("stuck", [1, 2])
async def test_the_chat_keeps_its_session(stuck, tmp_path, monkeypatch):
    engines = [*(_stuck() for _ in range(stuck)), _well("sess-1")]
    provider, loads = await _resume(engines, tmp_path, monkeypatch)
    assert loads == engines
    assert provider._client._runtime is engines[-1]
    assert not provider._history_replay_needed
    assert not engines[-1].started.is_set(), "a new session was started"
    assert all(e.kills for e in engines[:-1]) and not engines[-1].kills


async def test_it_starts_fresh_once_every_try_met_a_dying_engine(tmp_path, monkeypatch):
    engines = [*(_stuck() for _ in range(chat_share_fabric.LOAD_ENGINES)), _well("new")]
    provider, loads = await _resume(engines, tmp_path, monkeypatch)
    assert loads == engines[:-1]
    assert provider._history_replay_needed and engines[-1].started.is_set()


async def test_a_record_the_engine_refuses_is_not_loaded_again(tmp_path, monkeypatch):
    """The engine is well and says no: another would say the same."""
    refusing = _Engine(answers=True)
    refusing.handle = None

    async def create_session(**_kw: object) -> object:
        refusing.started.set()
        return _handle("new")

    monkeypatch.setattr(refusing, "create_session", create_session, raising=False)
    provider, loads = await _resume([refusing], tmp_path, monkeypatch)
    assert loads == [refusing] and refusing.started.is_set()
    assert provider._history_replay_needed
