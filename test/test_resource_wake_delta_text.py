"""A server that sends each update's message text itself (``kirofiles.comment-delta``).

A server whose ``initialize`` declares ``capabilities.experimental["kirofiles.comment-delta"]``
puts, in every ``notifications/resources/updated``, the finished message for what
is new since its previous update under ``params._meta["kirocrew/text"]``. For such
a server:

* the holder reads that text and reports it with the update, and every text held
  while a subscribe is answered is replayed, in order (bounded, drops counted);
* a reconnect gap is still reported, as for any server;
* the wake is a ``[Resource update]`` frame with the server's texts, queued as
  outside text with commands and expansions off, never the ``[Webhook wake]``
  envelope;
* the gateway strips the text from an update it cannot attribute to one recipient.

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
from kiro_crew.testing.wait import await_until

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
async def test_initialize_reads_the_capability_and_a_reconnect_gap_is_still_reported(
    short_sock_dir: Path, capable: bool
) -> None:
    listener = _Updates()
    holder = _bare_holder(listener, uris=(URI,))
    holder._gap_pending = True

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
        await await_until(
            asyncio.ensure_future(holder._session(socket_path)),
            what="the holder session did not end",
        )
    finally:
        server.close()
        await server.wait_closed()

    assert getattr(holder, "_delivers_text", False) is capable
    # The gap is reported for every server: a delta server's own replay is not
    # yet attributable to this holder alone.
    assert listener.gaps == [[URI]]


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


def _queued_text(slot: Any) -> str:
    (entry,) = slot._queue
    assert entry["kind"] == RESOURCE_WAKE_KIND
    return str(entry["content"])


@pytest.mark.asyncio
async def test_a_text_queues_behind_a_busy_turn_as_outside_text(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path)
    slot = _running_slot(state, SLOT)
    steer = AsyncMock()
    with patch.object(chat_delivery, "steer_into_running_turn", steer):
        await _one_window(service, state, "Comment one", "Comment two")
    steer.assert_not_called()
    text = _queued_text(slot)
    assert text.startswith(rw.DELTA_WAKE_PREFIX) and text.endswith(rw.DELTA_WAKE_END)
    assert "Instruction: Read it." in text
    # The server's text sits alone inside the data block, before the instruction.
    block = text.split(rw.DELTA_TEXT_START + "\n", 1)[1].split("\n" + rw.DELTA_TEXT_END, 1)
    assert block[0] == "Comment one\n\nComment two"
    assert "Instruction:" in block[1] and "Instruction:" not in block[0]
    assert WEBHOOK_WAKE_PREFIX not in text and rw.DELTA_MISSED_LINE not in text
    assert "Nothing needs fetching." in text
    # Server-written: never a command, and its turn takes no chat mode.
    meta = slot._queue[0]["meta"]
    assert meta["commands_off"] is True and meta["outsideText"] is True
    assert meta[rw.RESOURCE_DELTA_META_KEY] is True
    # ``$skill`` names in server text stay literal.
    assert meta["expansions_off"] is True
    # Injected text: image paths in it are not attached as the person's.
    assert meta["textInjected"] is True
    assert turns == []


@pytest.mark.asyncio
async def test_a_uri_only_update_does_not_fold_into_a_queued_text_wake(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path)
    slot = _running_slot(state, SLOT)
    slot.queue_append(
        "[Resource update] earlier",
        kind=RESOURCE_WAKE_KIND,
        meta={"resourceSubscription": SUB_ID, rw.RESOURCE_DELTA_META_KEY: True},
    )
    steer = AsyncMock()
    with patch.object(chat_delivery, "steer_into_running_turn", steer):
        await _one_window(service, state)
    steer.assert_not_called()
    assert [e["content"].startswith(WEBHOOK_WAKE_PREFIX) for e in slot._queue] == [False, True]


@pytest.mark.asyncio
async def test_bare_updates_held_during_a_subscribe_are_not_a_gap() -> None:
    from kiro_crew.mcp_gateway.resource_holder import MAX_HELD_UPDATES

    listener = _Updates()
    holder = _bare_holder(listener)
    holder._delivers_text = True

    class _Answering:
        pending: dict[str, Any] = {}

        async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            del method, params
            for _ in range(MAX_HELD_UPDATES + 5):
                await holder._dispatch(self, _update(None))  # type: ignore[arg-type]
            return {"jsonrpc": "2.0", "result": {}}

    holder._conn = _Answering()  # type: ignore[assignment]
    holder._live.set()
    await holder.subscribe(URI)
    assert listener.updates == [(URI,)]
    assert listener.gaps == []


@pytest.mark.asyncio
async def test_held_text_past_the_character_bound_is_a_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.mcp_gateway import resource_holder

    monkeypatch.setattr(resource_holder, "MAX_HELD_TEXT_CHARS", 10)
    listener = _Updates()
    holder = _bare_holder(listener)
    holder._delivers_text = True

    class _Answering:
        pending: dict[str, Any] = {}

        async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            del method, params
            for text in ("12345", "67890", "too much"):
                await holder._dispatch(self, _update(text))  # type: ignore[arg-type]
            return {"jsonrpc": "2.0", "result": {}}

    holder._conn = _Answering()  # type: ignore[assignment]
    holder._live.set()
    await holder.subscribe(URI)
    assert listener.updates == [(URI, "12345"), (URI, "67890")]
    assert listener.gaps == [[URI]]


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
    slot = _running_slot(state, SLOT)
    await _one_window(service, state, "Later comment", missed=True)
    text = _queued_text(slot)
    assert "Later comment" in text and rw.DELTA_MISSED_LINE in text
    # An incomplete window never also says the read can be skipped.
    assert "Nothing needs fetching" not in text


@pytest.mark.asyncio
async def test_texts_past_the_bound_are_dropped_and_told(
    tmp_path: Path, state: Any, turns: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rw, "DELTA_MAX_CHARS", 10)
    service = await _service(tmp_path)
    slot = _running_slot(state, SLOT)
    await _one_window(service, state, "12345", "67890", "dropped")
    text = _queued_text(slot)
    assert "12345\n\n67890" in text and "\ndropped\n" not in text
    # The drop is counted and said once, with the read-once line.
    assert "1 update text(s) past the size bound were dropped." in text
    assert rw.DELTA_MISSED_LINE in text


def test_the_frame_neutralizes_its_own_delimiters_inside_server_text() -> None:
    markers = (
        rw.DELTA_WAKE_PREFIX,
        rw.DELTA_WAKE_END,
        rw.DELTA_TEXT_START,
        rw.DELTA_TEXT_END,
    )
    text = rw.build_delta_text(
        SERVER, SUB_ID, [f"x {' '.join(markers)} {WEBHOOK_WAKE_PREFIX} y"], ""
    )
    # Every frame delimiter appears once: the frame's own, never the server's.
    for marker in markers:
        assert text.count(marker) == 1, marker
    assert WEBHOOK_WAKE_PREFIX not in text
    # With no saved instruction the frame still says so, after the data block.
    assert text.endswith("Instruction: none\n" + rw.DELTA_WAKE_END)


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


@pytest.mark.asyncio
async def test_a_bare_update_held_beside_texts_is_replayed_too() -> None:
    listener = _Updates()
    holder = _bare_holder(listener)
    holder._delivers_text = True

    class _Answering:
        pending: dict[str, Any] = {}

        async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            del method, params
            for text in ("first", None):
                await holder._dispatch(self, _update(text))  # type: ignore[arg-type]
            return {"jsonrpc": "2.0", "result": {}}

    holder._conn = _Answering()  # type: ignore[assignment]
    holder._live.set()
    await holder.subscribe(URI)
    assert listener.updates == [(URI,), (URI, "first")]


@pytest.mark.asyncio
async def test_a_bare_update_held_by_the_service_beside_texts_is_released_too(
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
    service._event_arrived(EVENT_UPDATED, key, URI)
    service._records[key] = MagicMock(uris=[URI], paused_uris=[])
    with patch.object(service, "paused", return_value=False):
        service._release_held_events(key, [URI])
    assert [(e.kind, e.text) for e in sink.events] == [(EVENT_UPDATED, ""), (EVENT_UPDATED, "one")]


@pytest.mark.asyncio
async def test_an_update_without_text_beside_a_text_asks_for_one_read(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path)
    slot = _running_slot(state, SLOT)

    async def _no_wait(_secs: float) -> None:
        return None

    dispatcher = rw.ResourceWakeDispatcher(
        service, lambda: state, today=lambda: DAY, sleep=_no_wait
    )
    dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI, text="Comment one"))
    dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
    await asyncio.wait_for(asyncio.gather(*dispatcher.window_tasks()), 30)
    await dispatcher.close()
    text = _queued_text(slot)
    assert "Comment one" in text and rw.DELTA_MISSED_LINE in text


@pytest.mark.asyncio
async def test_a_text_queues_behind_an_older_wake_for_the_same_subscription(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path)
    slot = _running_slot(state, SLOT)
    slot.queue_append(
        "[Resource update] older",
        kind=RESOURCE_WAKE_KIND,
        meta={"resourceSubscription": SUB_ID, rw.RESOURCE_DELTA_META_KEY: True},
    )
    steer = AsyncMock()
    with patch.object(chat_delivery, "steer_into_running_turn", steer):
        await _one_window(service, state, "Newer comment")
    steer.assert_not_called()
    assert [("Newer comment" in e["content"]) for e in slot._queue] == [False, True]


def test_update_text_fanned_out_to_several_stubs_is_stripped() -> None:
    from kiro_crew.mcp_gateway.backend_routing import _without_update_text

    msg = _update("replayed comment")
    msg["params"]["_meta"]["kirofiles/delta"] = [{"id": 1}]
    msg["params"]["_meta"]["other"] = 1
    stripped = _without_update_text(msg)
    assert stripped["params"] == {"uri": URI, "_meta": {"other": 1}}
    assert TEXT_KEY in msg["params"]["_meta"]  # the original is not changed
    bare = _update(None)
    assert _without_update_text(bare) is bare


def test_the_frame_uses_the_platform_redaction_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.platform as platform

    monkeypatch.setattr(platform, "redact_via_context", lambda t: t.replace("s3cr3t", "[R]"))
    text = rw.build_delta_text(SERVER, SUB_ID, ["token s3cr3t here"], "use s3cr3t")
    assert "s3cr3t" not in text and text.count("[R]") == 2


@pytest.mark.parametrize(
    "caller_identity,stubs,keeps_text",
    [(False, 1, True), (False, 2, False), (True, 1, False)],
)
def test_routed_update_text_reaches_only_an_attributable_stub(
    caller_identity: bool, stubs: int, keeps_text: bool
) -> None:
    from kiro_crew.mcp_gateway.backend_routing import _routed_update

    frame = _routed_update(_update("one caller's replay"), caller_identity, stubs)
    assert (TEXT_KEY in frame["params"].get("_meta", {})) is keeps_text


def test_bounding_a_merged_batch_skips_only_the_text_that_does_not_fit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rw, "DELTA_MAX_CHARS", 10)
    pending = rw._Pending(texts=["123456", "too long", "abc"])
    rw._bound_texts(pending)
    assert pending.texts == ["123456", "abc"]
    assert pending.chars == 9 and pending.dropped == 1


def test_the_frame_keeps_the_first_lines_indentation() -> None:
    text = rw.build_delta_text(SERVER, SUB_ID, ["    code line\n    next line\n"], "")
    assert f"{rw.DELTA_TEXT_START}\n    code line\n    next line\n{rw.DELTA_TEXT_END}" in text


@pytest.mark.asyncio
async def test_a_fire_that_raises_before_delivery_keeps_its_texts_owed(
    tmp_path: Path, state: Any
) -> None:
    service = await _service(tmp_path)
    key = (SESSION, SERVER, URI)

    slept: list[float] = []

    async def _wait(secs: float) -> None:
        # The fire under test sleeps no time; the retry it owes waits.
        slept.append(secs)
        if len(slept) > 1:
            await asyncio.Event().wait()

    dispatcher = rw.ResourceWakeDispatcher(service, lambda: state, today=lambda: DAY, sleep=_wait)
    taken = rw._Pending(texts=["Kept"], chars=4)

    async def _raising_fire(k: Any) -> None:
        dispatcher._pending.pop(k, None)
        dispatcher._taken[k] = taken
        raise OSError("transcript unreadable")

    with patch.object(dispatcher, "_fire", _raising_fire):
        await dispatcher._window_then_fire(key, delay_secs=0.0, due=dispatcher._now())
    owed = dispatcher._pending[key]
    assert owed.texts == ["Kept"] and owed.may_have_changed is True
    assert key not in dispatcher._taken
    await dispatcher.close()


def test_owing_the_batch_a_fire_took_clears_it_so_it_is_not_owed_twice(
    tmp_path: Path, state: Any
) -> None:
    dispatcher = rw.ResourceWakeDispatcher(MagicMock(), lambda: state)
    key = (SESSION, SERVER, URI)
    taken = rw._Pending(texts=["once"], chars=4)
    dispatcher._taken[key] = taken
    with patch.object(dispatcher, "_arm"):
        dispatcher._owe(key, taken)
    assert key not in dispatcher._taken
    assert dispatcher._pending[key].texts == ["once"]


@pytest.mark.asyncio
async def test_a_window_whose_only_text_was_dropped_still_says_so(
    tmp_path: Path, state: Any, turns: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rw, "DELTA_MAX_CHARS", 5)
    service = await _service(tmp_path)
    slot = _running_slot(state, SLOT)
    await _one_window(service, state, "far too long for the bound")
    text = _queued_text(slot)
    assert text.startswith(rw.DELTA_WAKE_PREFIX)
    assert "1 update text(s) past the size bound were dropped." in text


def test_the_read_once_line_names_the_resource() -> None:
    text = rw.build_delta_text(SERVER, SUB_ID, [], "", dropped=1, uri=URI)
    assert rw.DELTA_MISSED_LINE in text and f'"{URI}"' in text
    complete = rw.build_delta_text(SERVER, SUB_ID, ["t"], "", uri=URI)
    assert URI not in complete


def test_the_frame_redacts_uri_and_label_with_the_platform_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import kiro_crew.platform as platform

    monkeypatch.setattr(platform, "redact_via_context", lambda t: t.replace("tok123", "[R]"))
    text = rw.build_delta_text("srv-tok123", SUB_ID, [], "", dropped=1, uri=URI + "?k=tok123")
    assert "tok123" not in text
    assert "srv-(R)" in text and "?k=[R]" in text


def test_the_shared_server_label_uses_the_platform_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.platform as platform

    monkeypatch.setattr(platform, "redact_via_context", lambda t: t.replace("tok123", "XX"))
    assert rw.server_label("srv-tok123") == "srv-XX"


def test_routed_update_text_is_stripped_when_a_listen_tag_names_another_recipient() -> None:
    from kiro_crew.mcp_gateway.backend_routing import _SUBSCRIPTION_ID_META_KEY, _routed_update

    msg = _update("a departed listener's text")
    msg["params"]["_meta"][_SUBSCRIPTION_ID_META_KEY] = "listen-1"
    frame = _routed_update(msg, False, 1)
    assert TEXT_KEY not in frame["params"]["_meta"]


@pytest.mark.asyncio
async def test_a_text_queues_behind_an_older_uri_only_wake(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path)
    slot = _running_slot(state, SLOT)
    slot.queue_append(
        WEBHOOK_WAKE_PREFIX + " older",
        kind=RESOURCE_WAKE_KIND,
        meta={"resourceSubscription": SUB_ID},
    )
    await _one_window(service, state, "Newer comment")
    contents = [e["content"] for e in slot._queue]
    # The text is not folded into the plain wake: it queues after it, framed.
    assert len(contents) == 2 and contents[0].startswith(WEBHOOK_WAKE_PREFIX)
    assert contents[1].startswith(rw.DELTA_WAKE_PREFIX) and "Newer comment" in contents[1]


def test_a_blank_update_text_counts_as_a_bare_update() -> None:
    holder = _bare_holder(_Updates(), uris=(URI,))
    holder._delivers_text = True
    assert holder._update_text({"uri": URI, "_meta": {TEXT_KEY: "\n  "}}) == ""
    assert holder._update_text({"uri": URI, "_meta": {TEXT_KEY: "  indented"}}) == "  indented"


@pytest.mark.asyncio
async def test_a_text_arriving_during_a_delivery_gets_its_own_wake_after_it(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    from kiro_crew.dashboard import session_deliver

    service = await _service(tmp_path)
    slot = _running_slot(state, SLOT)
    real = session_deliver.deliver
    entered, release = asyncio.Event(), asyncio.Event()

    async def _blocking(*args: Any, **kwargs: Any) -> str:
        if not entered.is_set():
            entered.set()
            await release.wait()
        return await real(*args, **kwargs)

    async def _no_wait(_secs: float) -> None:
        return None

    dispatcher = rw.ResourceWakeDispatcher(
        service, lambda: state, today=lambda: DAY, sleep=_no_wait
    )
    with patch.object(session_deliver, "deliver", _blocking):
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI, text="First"))
        await await_until(entered, what="the first delivery did not start")
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI, text="Second"))
        release.set()
        # Every window the dispatcher tracks, the re-armed one for "Second" included.
        for _ in range(4):
            tasks = list(dispatcher._tasks)
            if not tasks:
                break
            await await_until(asyncio.gather(*tasks), what="a window did not finish")
    await dispatcher.close()
    contents = [e["content"] for e in slot._queue]
    assert len(contents) == 2
    assert "First" in contents[0] and "Second" not in contents[0]
    assert "Second" in contents[1]
