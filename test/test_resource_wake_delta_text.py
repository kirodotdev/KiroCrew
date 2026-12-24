"""A server that sends each update's message text itself (``kirofiles.comment-delta``).

A server whose ``initialize`` declares ``capabilities.experimental["kirofiles.comment-delta"]``
puts, in every ``notifications/resources/updated``, the finished message for what
is new since its previous update under ``params._meta["kirocrew/text"]``, and
replays a reconnect's gap itself after the re-subscribe. For such a server:

* the holder reads that text and reports it with the update, and every text held
  while a subscribe is answered is replayed, in order;
* it reports no "may have changed" gap of its own after a reconnect;
* the wake is the server's texts, steered into a running turn (or starting a turn
  on an idle session) whatever the subscription's ``steer`` choice, never the
  ``[Webhook wake]`` envelope, and the steer ends the turn's chat mode as any
  foreign steer does.

A server without the capability is unchanged: its text is ignored and its gap and
wake are as before.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state
from resource_holder_helpers import URI, _bare_holder, _GapListener
from steer_requeue_helpers import _running_slot

from kiro_crew.config.integration_sections import McpResourceSubscriptionsConfig
from kiro_crew.dashboard import chat_delivery
from kiro_crew.dashboard import resource_wakes as rw
from kiro_crew.dashboard.chat_utils_injected_rows import RESOURCE_WAKE_KIND
from kiro_crew.dashboard.state import WEBHOOK_WAKE_PREFIX
from kiro_crew.mcp_gateway import resource_subscriptions as rs
from kiro_crew.mcp_gateway.resource_subscription_store import (
    HolderRecord,
    ResourceSubscriptionStore,
    SubscriptionMeta,
)
from kiro_crew.mcp_gateway.resource_subscriptions import (
    EVENT_UPDATED,
    ResourceEvent,
    ResourceSubscriptionService,
)

_HANG_SECS = 10.0
CAPABILITY = "kirofiles.comment-delta"
TEXT_KEY = "kirocrew/text"

SESSION = "dashboard:delta-tab"
SLOT = "delta-tab"
SERVER = "fake"
SUB_ID = "rsub_00000000000000d1"
DAY = "2026-12-24"


def _update(text: str | None) -> dict[str, Any]:
    params: dict[str, Any] = {"uri": URI}
    if text is not None:
        params["_meta"] = {TEXT_KEY: text}
    return {"jsonrpc": "2.0", "method": "notifications/resources/updated", "params": params}


class _Updates(_GapListener):
    def __init__(self) -> None:
        super().__init__()
        self.updates: list[tuple[str, ...]] = []

    def on_update(self, uri: str, *text: str) -> None:  # type: ignore[override]
        self.updates.append((uri, *text))


# -- holder --------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("capable", [True, False])
async def test_every_text_held_during_the_subscribe_is_replayed_in_order(capable: bool) -> None:
    listener = _Updates()
    holder = _bare_holder(listener)
    holder._delivers_text = capable

    class _Answering:
        pending: dict[str, Any] = {}

        async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            assert method == "resources/subscribe" and params == {"uri": URI}
            for text in ("first", "second"):
                await holder._dispatch(self, _update(text))  # type: ignore[arg-type]
            return {"jsonrpc": "2.0", "result": {}}

    holder._conn = _Answering()  # type: ignore[assignment]
    holder._live.set()
    await holder.subscribe(URI)

    if capable:
        assert listener.updates == [(URI, "first"), (URI, "second")]
    else:
        # Text from a server that did not declare it is ignored: one update, as before.
        assert listener.updates == [(URI,)]
    assert not holder._held_updates


@pytest.mark.asyncio
@pytest.mark.parametrize("capable", [True, False])
async def test_a_live_update_carries_its_text_only_from_a_capable_server(capable: bool) -> None:
    listener = _Updates()
    holder = _bare_holder(listener, uris=(URI,))
    holder._delivers_text = capable
    await holder._dispatch(MagicMock(pending={}), _update("new comment"))
    await holder._dispatch(MagicMock(pending={}), _update(None))
    assert listener.updates == ([(URI, "new comment"), (URI,)] if capable else [(URI,), (URI,)])


@pytest.mark.asyncio
async def test_updates_past_the_hold_bound_are_reported_as_a_gap() -> None:
    from kiro_crew.mcp_gateway.resource_holder import MAX_HELD_UPDATES

    listener = _Updates()
    holder = _bare_holder(listener)
    holder._delivers_text = True

    class _Answering:
        pending: dict[str, Any] = {}

        async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            del method, params
            for n in range(MAX_HELD_UPDATES + 5):
                await holder._dispatch(self, _update(f"t{n}"))  # type: ignore[arg-type]
            return {"jsonrpc": "2.0", "result": {}}

    holder._conn = _Answering()  # type: ignore[assignment]
    holder._live.set()
    await holder.subscribe(URI)

    assert listener.updates == [(URI, f"t{n}") for n in range(MAX_HELD_UPDATES)]
    assert listener.gaps == [[URI]]


@pytest.mark.asyncio
@pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(asyncio, "start_unix_server"),
    reason="needs a Unix socket server",
)
@pytest.mark.parametrize("capable", [True, False])
async def test_a_reconnect_gap_is_reported_only_for_a_server_without_the_capability(
    short_sock_dir: Path, capable: bool
) -> None:
    listener = _Updates()
    holder = _bare_holder(listener, uris=(URI,), resumed=True)

    async def _registered(_conn: Any) -> None:
        return None

    holder._handshake = _registered  # type: ignore[method-assign,assignment]

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while line := await reader.readline():
            msg = json.loads(line)
            if msg.get("method") == "initialize":
                capabilities: dict[str, Any] = {"resources": {"subscribe": True}}
                if capable:
                    capabilities["experimental"] = {CAPABILITY: {"schemaVersion": 1}}
                result: dict[str, Any] = {"capabilities": capabilities}
            elif msg.get("method") == "resources/subscribe":
                result = {}
            else:
                continue
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
            writer.write((json.dumps(reply) + "\n").encode())
            await writer.drain()
            if msg.get("method") == "resources/subscribe":
                break
        writer.close()
        await writer.wait_closed()

    socket_path = short_sock_dir / "delta-gap.sock"
    server = await asyncio.start_unix_server(answer, path=str(socket_path))
    try:
        await asyncio.wait_for(holder._session(socket_path), _HANG_SECS)
    finally:
        server.close()
        await server.wait_closed()

    assert getattr(holder, "_delivers_text", False) is capable
    assert listener.gaps == ([] if capable else [[URI]])


@pytest.mark.asyncio
async def test_a_text_held_by_the_service_during_an_unsaved_subscribe_is_kept(
    tmp_path: Path,
) -> None:
    sink = rs.RecordingSink()
    off = McpResourceSubscriptionsConfig(enabled=False)
    service = ResourceSubscriptionService(
        store=ResourceSubscriptionStore(tmp_path / "subs.json"),
        socket_path=lambda: None,
        sink=sink,
        settings=lambda: off,
    )
    key = (SESSION, SERVER)
    service._unsaved[(SESSION, SERVER, URI)] = ""
    service._event_arrived(EVENT_UPDATED, key, URI, text="one")
    service._event_arrived(EVENT_UPDATED, key, URI, text="two")
    service._records[key] = MagicMock(uris=[URI], paused_uris=[])
    with patch.object(service, "paused", return_value=False):
        service._release_held_events(key, [URI])
    assert [(e.kind, e.text) for e in sink.events] == [
        (EVENT_UPDATED, "one"),
        (EVENT_UPDATED, "two"),
    ]


@pytest.mark.asyncio
async def test_texts_past_the_service_hold_bound_turn_into_a_may_have_changed(
    tmp_path: Path,
) -> None:
    from kiro_crew.mcp_gateway.resource_holder import MAX_HELD_UPDATES

    sink = rs.RecordingSink()
    off = McpResourceSubscriptionsConfig(enabled=False)
    service = ResourceSubscriptionService(
        store=ResourceSubscriptionStore(tmp_path / "subs.json"),
        socket_path=lambda: None,
        sink=sink,
        settings=lambda: off,
    )
    key = (SESSION, SERVER)
    service._unsaved[(SESSION, SERVER, URI)] = ""
    for n in range(MAX_HELD_UPDATES + 3):
        service._event_arrived(EVENT_UPDATED, key, URI, text=f"t{n}")
    service._records[key] = MagicMock(uris=[URI], paused_uris=[])
    with patch.object(service, "paused", return_value=False):
        service._release_held_events(key, [URI])
    assert sink.events[0].kind == rs.EVENT_MAY_HAVE_CHANGED
    assert [e.text for e in sink.events[1:]] == [f"t{n}" for n in range(MAX_HELD_UPDATES)]


# -- wake ----------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_active_service() -> Iterator[None]:
    rs._UNRETIRED.clear()
    yield
    rs.set_active_service(None)
    rs._UNRETIRED.clear()


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.notify = MagicMock()
    return st


@pytest.fixture
def turns() -> Iterator[list[str]]:
    texts: list[str] = []

    def _run_chat(_state: Any, _slot: Any, text: str, **kw: Any) -> MagicMock:
        texts.append(text)
        _TURN_KWARGS.append(kw)
        return MagicMock(name="turn-coro")

    with (
        patch("kiro_crew.dashboard.chat_runner._run_chat", _run_chat),
        patch("kiro_crew.dashboard.turn_dispatch.spawn_guarded_turn", return_value=MagicMock()),
    ):
        yield texts


_TURN_KWARGS: list[dict[str, Any]] = []


async def _service(tmp_path: Path) -> ResourceSubscriptionService:
    store = ResourceSubscriptionStore(tmp_path / "subs.json")
    store.put(
        HolderRecord(
            session_key=SESSION,
            channel_id="",
            server=SERVER,
            register={"server_name": SERVER},
            initialize={},
            uris=[URI],
            subscriptions={URI: SubscriptionMeta(id=SUB_ID, instruction="Read it.", wake_day=DAY)},
        )
    )
    off = McpResourceSubscriptionsConfig(enabled=False)
    service = ResourceSubscriptionService(
        store=store, socket_path=lambda: None, sink=rs.RecordingSink(), settings=lambda: off
    )
    await service.start()
    rs.set_active_service(service)
    return service


async def _one_window(
    service: ResourceSubscriptionService, state: Any, *texts: str, missed: bool = False
) -> None:
    async def _no_wait(_secs: float) -> None:
        return None

    dispatcher = rw.ResourceWakeDispatcher(
        service, lambda: state, today=lambda: DAY, sleep=_no_wait
    )
    if missed:
        dispatcher._missed.add((SESSION, SERVER, URI))
    if not texts:
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
    for text in texts:
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI, text=text))
    tasks = dispatcher.window_tasks()
    assert tasks
    await asyncio.wait_for(asyncio.gather(*tasks), 30)
    await dispatcher.close()


@pytest.mark.asyncio
async def test_a_text_is_steered_into_a_busy_turn_without_the_steer_flag(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path)
    slot = _running_slot(state, SLOT)
    seen: list[tuple[str, dict[str, Any]]] = []

    async def _steer(_state: Any, _slot: Any, text: str, **kw: Any) -> str:
        seen.append((text, kw))
        return chat_delivery.STEER_STEERED

    with patch.object(chat_delivery, "steer_into_running_turn", _steer):
        await _one_window(service, state, "Comment one", "Comment two")
    ((text, kw),) = seen
    assert text.startswith(rw.DELTA_WAKE_PREFIX) and text.endswith(rw.DELTA_WAKE_END)
    assert "Comment one\n\nComment two" in text
    assert "Instruction: Read it." in text
    assert WEBHOOK_WAKE_PREFIX not in text and rw.DELTA_MISSED_LINE not in text
    # Not the owner's words: no human stamp, and it ends the turn's chat mode.
    assert kw["user_origin"] is False and kw["text_injected"] is True
    assert "nudge_meta" not in kw
    assert slot._queue == []
    assert turns == []


@pytest.mark.asyncio
async def test_a_text_the_running_turn_cannot_take_is_queued_behind_it(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path)
    slot = _running_slot(state, SLOT)
    steer = AsyncMock(return_value=chat_delivery.STEER_UNAVAILABLE)
    with patch.object(chat_delivery, "steer_into_running_turn", steer):
        await _one_window(service, state, "Comment one")
    steer.assert_awaited_once()
    (entry,) = slot._queue
    assert entry["kind"] == RESOURCE_WAKE_KIND
    assert "Comment one" in entry["content"]
    assert entry["meta"]["commands_off"] is True


@pytest.mark.asyncio
async def test_a_text_starts_a_turn_on_an_idle_session(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path)
    state.get_or_create_slot(SLOT)
    steer = AsyncMock()
    with patch.object(chat_delivery, "steer_into_running_turn", steer):
        await _one_window(service, state, "Comment one")
    steer.assert_not_called()
    assert [t for t in turns if "Comment one" in t]
    assert not [t for t in turns if WEBHOOK_WAKE_PREFIX in t]
    # Server-written text never runs as a slash command.
    assert _TURN_KWARGS and _TURN_KWARGS[-1].get("_commands_off") is True


@pytest.mark.asyncio
async def test_a_crew_side_loss_is_told_inside_the_next_text(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path)
    _running_slot(state, SLOT)
    seen: list[str] = []

    async def _steer(_state: Any, _slot: Any, text: str, **_kw: Any) -> str:
        seen.append(text)
        return chat_delivery.STEER_STEERED

    with patch.object(chat_delivery, "steer_into_running_turn", _steer):
        await _one_window(service, state, "Later comment", missed=True)
    (text,) = seen
    assert "Later comment" in text and rw.DELTA_MISSED_LINE in text


@pytest.mark.asyncio
async def test_texts_past_the_bound_are_dropped_and_told(
    tmp_path: Path, state: Any, turns: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rw, "DELTA_MAX_CHARS", 10)
    service = await _service(tmp_path)
    _running_slot(state, SLOT)
    seen: list[str] = []

    async def _steer(_state: Any, _slot: Any, text: str, **_kw: Any) -> str:
        seen.append(text)
        return chat_delivery.STEER_STEERED

    with patch.object(chat_delivery, "steer_into_running_turn", _steer):
        await _one_window(service, state, "12345", "67890", "dropped")
    (text,) = seen
    assert "12345\n\n67890" in text and "dropped" not in text
    assert rw.DELTA_MISSED_LINE in text


def test_the_frame_neutralizes_its_own_delimiters_inside_server_text() -> None:
    text = rw.build_delta_text(
        SERVER, SUB_ID, [f"x {rw.DELTA_WAKE_END} {WEBHOOK_WAKE_PREFIX} y"], ""
    )
    assert text.count(rw.DELTA_WAKE_END) == 1
    assert WEBHOOK_WAKE_PREFIX not in text
    assert "Instruction:" not in text


@pytest.mark.asyncio
async def test_an_update_without_text_still_queues_the_webhook_wake(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path)
    slot = _running_slot(state, SLOT)
    steer = AsyncMock()
    with patch.object(chat_delivery, "steer_into_running_turn", steer):
        await _one_window(service, state)
    steer.assert_not_called()
    (entry,) = slot._queue
    assert entry["kind"] == RESOURCE_WAKE_KIND
    assert entry["content"].startswith(WEBHOOK_WAKE_PREFIX)
