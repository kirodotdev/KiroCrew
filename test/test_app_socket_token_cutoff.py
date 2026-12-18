"""An app socket or stream opened before a disable or an uninstall outlives no cutoff.

A socket and an SSE stream are never re-authenticated, while an HTTP request with
the same app credential is refused once the app's ``appTokensNotBefore`` passes its
issue time (``test_app_token_disabled_app.py``). These tests open them with a real
app token through the real ``token_auth_middleware`` and the real handlers, against
a real ``installed.json`` record, then turn the app off and bring it back (enabled
again, or uninstalled and installed again), and pin that:

* while the app is off, the old socket narrows to Tier 0 and stays open;
* once it is back, the old socket gets no frame, Tier 0 included, and is closed
  with 1008, while a socket opened after it streams the app's own chat;
* the old ``GET /api/stream`` and ``GET /api/logs`` readers end without the new
  content a fresh reader receives;
* a comeback that lands while one send yields stops the next (a queued note, the
  status frame being built, the next replayed log entry or subagent card), and an idle old log
  reader ends at its next keepalive.

One injected clock drives the token mint and the record write, so "minted" and
"disabled" are ordered by the test, never by timer resolution.
"""

from __future__ import annotations

import asyncio
import collections
import json
import logging
import time
import types
from types import SimpleNamespace

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.apps import protected_app_state
from kiro_crew.apps.manager import is_app_enabled
from kiro_crew.apps.manager_records import InstalledApp, _write_installed
from kiro_crew.apps.manager_uninstall import uninstall_app
from kiro_crew.dashboard import handlers, revocation_gen, status_counts, token_auth
from kiro_crew.dashboard import ws as ws_mod
from kiro_crew.dashboard import ws_event_scope, ws_subagent_send
from kiro_crew.dashboard.handlers import updates
from kiro_crew.dashboard.handlers.updates_streams import _QueueLogHandler
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.testing.wait import DEFAULT_INTERVAL_SECS, async_wait_until, finished

_APP = "socket-cutoff-app"
_SLOT = "socket-cutoff-own-slot"
_MARK = "socket-cutoff-after-the-comeback"
_REPLAYED = "socket-cutoff-replayed-entry"


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def module(self) -> types.ModuleType:
        fake = types.ModuleType("fake_time")
        fake.__dict__.update(time.__dict__)
        fake.time = lambda: self.now  # type: ignore[attr-defined]
        fake.monotonic = lambda: self.now  # type: ignore[attr-defined]
        return fake

    def tick(self) -> None:
        self.now += 1.0


@pytest.fixture
def scene(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.apps.manager_records.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(token_auth, "_get_secret", lambda: b"socket-cutoff-test-key")
    monkeypatch.setattr(token_auth, "_state", token_auth.TokenStateManager())
    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    monkeypatch.setattr(token_auth, "_revoked_store_singleton", None)
    monkeypatch.setattr(revocation_gen, "_gen", 0)
    for name in ("_declared_cache", "_exposeto_cache", "_sel_last_audit"):
        monkeypatch.setattr(ws_event_scope, name, {})
    for name in ("_declared_refreshing", "_exposeto_refreshing"):
        monkeypatch.setattr(ws_event_scope, name, set())
    manifest = SimpleNamespace(
        permissions=SimpleNamespace(
            api=["/api/stream", "/api/logs"],
            events=["log"],
            sessionApproval=False,
            memberThreads=False,
        )
    )
    monkeypatch.setattr("kiro_crew.apps.manager.get_app_manifest", lambda _n: manifest)
    monkeypatch.setattr(ws_event_scope, "get_app_manifest", lambda _n: manifest)
    # The sealed owner-enable marker the HTTP door reads, kept by the real enable,
    # follows the record here.
    monkeypatch.setattr("kiro_crew.apps.host_exec_grants.host_exec_granted", is_app_enabled)
    stopped = asyncio.Event()
    monkeypatch.setattr(updates, "shutdown_event", stopped)
    ring = collections.deque([json.dumps({"msg": _REPLAYED})], maxlen=10)
    monkeypatch.setattr(updates, "_log_ring", ring)
    monkeypatch.setattr(status_counts, "_counts_cache", (0, 0))
    monkeypatch.setattr(status_counts, "_counts_cache_ts", time.monotonic())
    monkeypatch.setattr(status_counts, "_counts_cache_failures", 0)
    monkeypatch.setattr(status_counts, "_counts_refresh_inflight", False)
    clock = _Clock()
    fake = clock.module()
    monkeypatch.setattr("kiro_crew.dashboard.token_auth.time", fake)
    monkeypatch.setattr("kiro_crew.apps.manager_records.time", fake)
    state = _make_state(tmp_path)
    state.get_or_create_slot(_SLOT, app=_APP, origin=SlotOrigin.APP)
    monkeypatch.setattr(state, "status_snapshot", lambda **_kwargs: {"branch": "cutoff-b"})
    yield state, clock
    stopped.set()


def _set_enabled(clock: _Clock, enabled: bool) -> None:
    clock.tick()
    if enabled:
        protected_app_state.set_owner_disabled(_APP, False)
    _write_installed(_APP, InstalledApp(name=_APP, version="1.0.0", enabled=enabled))
    clock.tick()
    # The refresh the 30 s declaration cache runs, landed now.
    ws_event_scope.load_declared_events_checked(_APP)


def _bring_back(clock: _Clock, comeback: str) -> None:
    if comeback == "reinstall":
        assert uninstall_app(_APP).ok
    _set_enabled(clock, True)


def _mint(clock: _Clock) -> str:
    clock.tick()
    return token_auth.generate_token(_APP, app=_APP)


def _client(state) -> TestClient:
    app = _make_app(state)
    app.middlewares.insert(0, token_auth.token_auth_middleware())
    app["allowed_origins"] = set()
    app.router.add_get("/api/ws", ws_mod.api_ws)
    app.router.add_get("/api/stream", updates.api_stream)
    app.router.add_get("/api/logs", updates.api_logs)
    return TestClient(TestServer(app, host="127.0.0.1", port=0))


def _gets(state, ws, msg_type: str) -> bool:
    return state._ws_client_allowed(ws, msg_type, {"slot": _SLOT, "content": _MARK})


async def _ws_connect(client, token: str):
    origin = str(client.make_url("/")).rstrip("/")
    client.app["allowed_origins"].add(origin)
    client.session.headers["Origin"] = origin
    return await client.ws_connect("/api/ws", params={"token": token})


async def _past_status_frame(ws) -> None:
    """Read *ws* past its first ``dashboard`` frame, so its status tick is asleep."""
    while json.loads((await ws.receive()).data).get("type") != "dashboard":
        pass


async def _ws_until_close_or(ws, leak: str) -> str:
    """What *ws* gets until it closes, or only until *leak* shows up (so a leak fails fast)."""
    seen = ""
    while (msg := await ws.receive()).type not in (WSMsgType.CLOSE, WSMsgType.CLOSED):
        seen += str(msg.data)
        if leak in seen:
            break
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize("comeback", ["reenable", "reinstall"])
async def test_a_socket_from_before_a_disable_gets_nothing_once_the_app_is_back(
    scene, comeback, monkeypatch
) -> None:
    state, clock = scene
    # One status tick: the old socket's own message is what meets the cutoff here.
    monkeypatch.setattr(ws_mod, "_WS_STATUS_INTERVAL", 3600)
    _set_enabled(clock, True)
    old_token = _mint(clock)
    async with _client(state) as client:
        old = await _ws_connect(client, old_token)
        await finished(_past_status_frame(old), "old socket's first status frame")
        (old_ws,) = state._ws_clients

        _set_enabled(clock, False)
        assert _gets(state, old_ws, "dashboard"), "an app that is off still gets Tier 0"
        assert not _gets(state, old_ws, "chat_chunk")
        assert not old.closed

        _bring_back(clock, comeback)
        assert not _gets(state, old_ws, "chat_chunk"), "the old socket got the chat back"
        assert not _gets(state, old_ws, "dashboard")
        new = await _ws_connect(client, _mint(clock))
        await finished(new.receive(), "new socket's first frame")
        (new_ws,) = [ws for ws in state._ws_clients if ws is not old_ws]
        assert _gets(state, new_ws, "chat_chunk"), "a socket opened after the comeback streams"

        await old.send_str(json.dumps({"type": "unsubscribe_logs"}))
        while (msg := await finished(old.receive(), "old socket's close")).type not in (
            WSMsgType.CLOSE,
            WSMsgType.CLOSED,
        ):
            assert _MARK not in str(msg.data)
        assert old.close_code == 1008
        closed_audit = (_APP, "ws", "app_token_revoked")
        assert closed_audit in ws_event_scope._sel_last_audit, "the close left no audit record"
        assert not new.closed
        await new.close()


def _live_log_readers() -> int:
    return sum(isinstance(h, _QueueLogHandler) for h in logging.getLogger("kiro_crew").handlers)


async def _open(client, path: str, token: str):
    """A reader past its first frame and, for the log, listening for live lines."""
    listening = _live_log_readers() + 1
    stream = await client.get(path, params={"token": token, "lines": "1"})
    assert stream.status == 200, await stream.text()
    first = await finished(stream.content.readuntil(b"\n\n"), f"{path} first frame")
    if path == "/api/stream":
        assert first.startswith(b"event: dashboard")
    else:
        assert _REPLAYED.encode() in first
        await async_wait_until(lambda: _live_log_readers() == listening)
    return stream


async def _until_end_or_mark(stream) -> bytes:
    """Read to the end, or only until the new content shows up (so a leak fails fast)."""
    body = b""
    while chunk := await stream.content.readany():
        body += chunk
        if _MARK.encode() in body:
            break
    return body


def _publish(state, path: str) -> None:
    if path == "/api/stream":
        state._broadcast({"_type": "slot_title", "key": _SLOT, "title": _MARK})
    else:
        logging.getLogger("kiro_crew").warning(_MARK)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/stream", "/api/logs"])
async def test_an_app_stream_from_before_a_disable_ends_once_the_app_is_back(scene, path) -> None:
    state, clock = scene
    _set_enabled(clock, True)
    async with _client(state) as client:
        old = await _open(client, path, _mint(clock))
        _set_enabled(clock, False)
        _set_enabled(clock, True)
        new = await _open(client, path, _mint(clock))

        _publish(state, path)
        await finished(new.content.readuntil(_MARK.encode()), "the fresh reader's copy")
        rest = await finished(_until_end_or_mark(old), "the old reader's end")
        assert _MARK.encode() not in rest, "the old reader got content after the comeback"
        new.close()


@pytest.mark.asyncio
async def test_an_idle_log_reader_from_before_a_disable_ends_at_its_keepalive(
    scene, monkeypatch
) -> None:
    state, clock = scene
    monkeypatch.setattr(updates, "_LOG_KEEPALIVE_SECS", DEFAULT_INTERVAL_SECS)
    _set_enabled(clock, True)
    async with _client(state) as client:
        old = await _open(client, "/api/logs", _mint(clock))
        _set_enabled(clock, False)
        _set_enabled(clock, True)

        rest = await finished(_until_end_or_mark(old), "the idle log reader's end")
        assert rest.replace(b": keepalive\n\n", b"") == b"", "a log line reached the reader"
        assert (_APP, "log", "app_token_revoked") in ws_event_scope._sel_last_audit


@pytest.mark.asyncio
async def test_a_stream_note_queued_behind_the_comeback_never_reaches_the_old_reader(
    scene, monkeypatch
) -> None:
    state, clock = scene
    scope_note = updates.scope_note_for_app
    comebacks: list[str] = []

    def come_back_while_the_first_note_is_scoped(note, **kwargs):
        if not comebacks:
            comebacks.append(note["title"])
            _set_enabled(clock, False)
            _set_enabled(clock, True)
        return scope_note(note, **kwargs)

    monkeypatch.setattr(updates, "scope_note_for_app", come_back_while_the_first_note_is_scoped)
    _set_enabled(clock, True)
    async with _client(state) as client:
        old = await _open(client, "/api/stream", _mint(clock))
        state._broadcast({"_type": "slot_title", "key": _SLOT, "title": "before"})
        state._broadcast({"_type": "slot_title", "key": _SLOT, "title": _MARK})

        rest = await finished(_until_end_or_mark(old), "the old reader's end")
        assert comebacks == ["before"], "the app never came back while a note was scoped"
        assert _MARK.encode() not in rest, "the old reader got a note queued after the comeback"
        assert (_APP, "stream", "app_token_revoked") in ws_event_scope._sel_last_audit


@pytest.mark.asyncio
async def test_a_status_frame_built_across_the_comeback_never_reaches_the_old_socket(
    scene, monkeypatch
) -> None:
    state, clock = scene
    status_frame = ws_mod._status_frame
    comebacks: list[bool] = []

    async def come_back_while_the_frame_is_built(*args, **kwargs):
        frame = await status_frame(*args, **kwargs)
        if not comebacks:
            comebacks.append(True)
            _set_enabled(clock, False)
            _set_enabled(clock, True)
        return frame

    monkeypatch.setattr(ws_mod, "_status_frame", come_back_while_the_frame_is_built)
    _set_enabled(clock, True)
    async with _client(state) as client:
        old = await _ws_connect(client, _mint(clock))

        seen = await finished(_ws_until_close_or(old, '"type": "dashboard"'), "old socket's close")
        assert comebacks == [True], "the app never came back while the status frame was built"
        assert '"type": "dashboard"' not in seen, "the old socket got a status frame"
        assert old.close_code == 1008


@pytest.mark.asyncio
async def test_a_log_replay_across_the_comeback_never_sends_the_next_entry(
    scene, monkeypatch
) -> None:
    state, clock = scene
    ring = collections.deque([json.dumps({"msg": _REPLAYED}), json.dumps({"msg": _MARK})])
    monkeypatch.setattr(handlers, "_log_ring", ring)
    _set_enabled(clock, True)
    async with _client(state) as client:
        old = await _ws_connect(client, _mint(clock))
        await finished(_past_status_frame(old), "old socket's first status frame")
        (old_ws,) = state._ws_clients
        send_json = old_ws.send_json
        comebacks: list[bool] = []

        async def come_back_while_the_first_entry_is_sent(data, *args, **kwargs):
            if data.get("type") == "log" and not comebacks:
                comebacks.append(True)
                _set_enabled(clock, False)
                _set_enabled(clock, True)
            return await send_json(data, *args, **kwargs)

        monkeypatch.setattr(old_ws, "send_json", come_back_while_the_first_entry_is_sent)
        await old.send_str(json.dumps({"type": "subscribe_logs"}))

        seen = await finished(_ws_until_close_or(old, _MARK), "old socket's close")
        assert comebacks == [True], "the app never came back while the replay was sent"
        assert _REPLAYED in seen, "the replay never started"
        assert _MARK not in seen, "the old socket got a replayed entry after the comeback"
        assert old.close_code == 1008


@pytest.mark.asyncio
async def test_a_subagent_replay_across_the_comeback_never_sends_the_next_card(
    scene, monkeypatch
) -> None:
    state, clock = scene
    _set_enabled(clock, True)
    async with _client(state) as client:
        old = await _ws_connect(client, _mint(clock))
        await finished(_past_status_frame(old), "old socket's first status frame")
        (old_ws,) = state._ws_clients
        frames = [
            {"type": "subagent_snapshot", "data": {"slot": _SLOT, "id": "first", "task": "first"}},
            {"type": "subagent_snapshot", "data": {"slot": _SLOT, "id": "next", "task": _MARK}},
        ]
        send_frame = ws_subagent_send._send_frame
        sent: list[dict] = []

        async def come_back_while_the_first_card_is_sent(ws, st, frame) -> None:
            sent.append(frame)
            if len(sent) == 1:
                _set_enabled(clock, False)
                _set_enabled(clock, True)
            await send_frame(ws, st, frame)

        monkeypatch.setattr(ws_subagent_send, "_send_frame", come_back_while_the_first_card_is_sent)
        await ws_subagent_send._send_subagent_replay(old_ws, state, frames)

        seen = await finished(_ws_until_close_or(old, _MARK), "old socket's close")
        assert sent == frames[:1], "the old socket got a replayed card after the comeback"
        assert '"first"' in seen, "the replay never started"
        assert _MARK not in seen
        assert old.close_code == 1008
