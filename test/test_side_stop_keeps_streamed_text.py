"""A side turn stopped after it streamed text keeps that text, as an interrupted turn does.

``api_side_stop`` cancels the turn and appends ``(side response stopped)``. What
streamed before the stop is stored first and broadcast as its own final frame, so
``GET .../side`` (what a reloaded panel or a second tab restores) holds the turn as
the live panel drew it: the question, what streamed, then the stop row.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from side_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _capture_broadcasts,
    _make_side_app,
    _published_readonly_spec_fixture,
)

from kiro_crew.dashboard.handlers.side import _run_side_turn
from kiro_crew.dashboard.side_state import SideState
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import await_until

_STOPPED = "(side response stopped)"


@web.middleware
async def _as_owner(request: web.Request, handler):
    """Stand in for the token middleware: the local owner is asking."""
    request["user"] = "local-app"
    request["app"] = ""
    return await handler(request)


def _final_frames(events: list[tuple[str, Any]]) -> list[dict[str, Any]]:
    return [d for t, d in events if t == "chat.side_result" and d.get("final")]


def _hanging_stream(monkeypatch, streamed: str) -> asyncio.Event:
    """A provider stream that writes ``streamed`` and then waits for ever."""
    hung = asyncio.Event()

    async def _hangs(provider, message, *, on_chunk=None, **kwargs):
        if streamed:
            on_chunk(streamed)
        hung.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("kiro_crew.dashboard.handlers.side.stream_and_collect", _hangs)
    return hung


def _sessions(state) -> None:
    async def _fake_get_or_create(key, **kwargs):
        return MagicMock(), True, False

    state.sessions.get_or_create = _fake_get_or_create
    state.sessions.release = MagicMock()
    state.sessions.destroy = AsyncMock()
    provider = MagicMock()
    provider.cancel = AsyncMock()
    state.sessions.get_provider = MagicMock(return_value=provider)


async def _stop_after(tmp_path, monkeypatch, streamed: str):
    """Ask a side question whose answer streams ``streamed`` and then hangs, press
    Stop, and read the conversation back as a reloaded panel does."""
    state = _make_state(tmp_path)
    events = _capture_broadcasts(state)
    state.get_or_create_slot("parent").agent = "kirocrew"
    _sessions(state)
    hung = _hanging_stream(monkeypatch, streamed)

    app = _make_side_app(state)
    app.middlewares.append(_as_owner)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat/slots/parent/side/open", json={})).status == 200
        turn = await client.post("/api/chat/slots/parent/side/turn", json={"question": "explain x"})
        assert turn.status == 200
        await await_until(hung)
        stop = await client.post("/api/chat/slots/parent/side/stop", json={})
        assert (await stop.json()) == {"ok": True}
        body = await (await client.get("/api/chat/slots/parent/side")).json()
    return body, _final_frames(events)


def _rows(body: dict[str, Any]) -> list[tuple[str, str, bool]]:
    return [(m["role"], m["content"], m.get("is_error", False)) for m in body["messages"]]


@pytest.mark.asyncio
async def test_a_stop_after_streamed_text_keeps_that_text_above_the_stop_row(tmp_path, monkeypatch):
    body, finals = await _stop_after(tmp_path, monkeypatch, "First half of the answer")

    assert body["running"] is False
    assert _rows(body) == [
        ("user", "explain x", False),
        ("assistant", "First half of the answer", False),
        ("assistant", _STOPPED, True),
    ], "the text the panel showed before Stop is not stored, so a reload drops it"
    partial_row, stop_row = body["messages"][-2:]
    assert [(f["content"], f.get("is_error", False)) for f in finals] == [
        ("First half of the answer", False),
        (_STOPPED, True),
    ]
    assert finals[0]["message_id"] == partial_row["id"]
    assert finals[1]["message_id"] == stop_row["id"]


@pytest.mark.asyncio
async def test_a_stop_before_any_text_stores_only_the_stop_row(tmp_path, monkeypatch):
    body, finals = await _stop_after(tmp_path, monkeypatch, "")

    assert _rows(body) == [("user", "explain x", False), ("assistant", _STOPPED, True)]
    [stop_frame] = finals
    assert stop_frame["is_error"] is True
    assert stop_frame["message_id"] == body["messages"][-1]["id"]


@pytest.mark.asyncio
async def test_the_kept_text_gets_the_credential_pass_a_settled_answer_gets(tmp_path, monkeypatch):
    token = github_classic()
    raw = f"Use the token {token} for the upload, then"
    body, finals = await _stop_after(tmp_path, monkeypatch, raw)

    partial_row = body["messages"][-2]
    assert partial_row["content"] == redact(raw)
    assert token not in partial_row["content"]
    assert [r["rule"] for r in partial_row["redactions"]] == ["github_token"]
    assert finals[0]["content"] == redact(raw)
    assert finals[0]["redactions"] == partial_row["redactions"]


@pytest.mark.asyncio
async def test_a_cancel_slower_than_the_stop_wait_still_keeps_the_text_once(tmp_path, monkeypatch):
    """The stop handler stops waiting for the turn after ``_STOP_CLEANUP_TIMEOUT``.
    What streamed is still stored ahead of the stop row, and the turn's own late
    unwind does not store it a second time."""
    monkeypatch.setattr("kiro_crew.dashboard.handlers.side._STOP_CLEANUP_TIMEOUT", 0.05)
    hung, release = asyncio.Event(), asyncio.Event()

    async def _slow_to_cancel(provider, message, *, on_chunk=None, **kwargs):
        on_chunk("First half of the answer")
        hung.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            raise

    monkeypatch.setattr("kiro_crew.dashboard.handlers.side.stream_and_collect", _slow_to_cancel)
    state = _make_state(tmp_path)
    events = _capture_broadcasts(state)
    state.get_or_create_slot("parent").agent = "kirocrew"
    _sessions(state)

    app = _make_side_app(state)
    app.middlewares.append(_as_owner)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat/slots/parent/side/open", json={})).status == 200
        turn = await client.post("/api/chat/slots/parent/side/turn", json={"question": "explain x"})
        assert turn.status == 200
        await await_until(hung)
        side = state.get_or_create_slot("parent")._side
        task = side.task
        stop = await client.post("/api/chat/slots/parent/side/stop", json={})
        assert (await stop.json()) == {"ok": True}
        assert not task.done(), "the turn unwound inside the wait, so this pins nothing"
        side.keep_streamed()  # the keeper is still the live turn's: a second call stores nothing
        body = await (await client.get("/api/chat/slots/parent/side")).json()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="the slow side turn's unwind")

    assert _rows(body) == [
        ("user", "explain x", False),
        ("assistant", "First half of the answer", False),
        ("assistant", _STOPPED, True),
    ]
    assert [(m["role"], m["content"]) for m in side.messages] == [
        (m["role"], m["content"]) for m in body["messages"]
    ], "the late unwind stored the text again"
    assert [f["content"] for f in _final_frames(events)] == ["First half of the answer", _STOPPED]
    assert side.keep_streamed is None


@pytest.mark.asyncio
async def test_a_cancel_that_is_not_a_stop_stores_nothing(tmp_path, monkeypatch):
    """A cancel the stop handler did not make (a gateway shutdown) stores no row and
    sends no final frame for what streamed."""
    state = _make_state(tmp_path)
    events = _capture_broadcasts(state)
    parent = state.get_or_create_slot("parent")
    parent.agent = "kirocrew"
    parent._side = SideState(open=True, created_at="2026-01-01T00:00:00Z")
    parent._side.append_user("explain x", run_id="run-1")
    parent._side.last_run_id = "run-1"
    parent._side.is_complete = False
    _sessions(state)
    hung = _hanging_stream(monkeypatch, "First half of the answer")

    task = asyncio.create_task(
        _run_side_turn(state, parent, "run-1", "explain x", is_first_turn=True)
    )
    await await_until(hung)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(task, what="the cancelled side turn's unwind")

    assert [(m["role"], m["content"]) for m in parent._side.messages] == [("user", "explain x")]
    assert _final_frames(events) == []
