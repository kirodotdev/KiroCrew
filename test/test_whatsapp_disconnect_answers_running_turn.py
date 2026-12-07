"""A WhatsApp turn running when the channel closes still answers the person.

WhatsApp sends a reply's first bubble only once it has something worth reading, then
edits it on a throttle, so a person whose turn a gateway stop or a channel reload cuts
sees nothing (or the last throttled edit) unless the turn's own teardown can still send.
Both paths close the channel through ``registry.shutdown_tasks``, which calls the
handle's ``close()``; the handle is the ``WhatsAppClient``. It must not stop and drop the
SDK client while the turns the SDK delivered are still running. The fake SDK client here
records every message it is asked to send; the turn is the real dispatcher, transport
and renderer.
"""

from __future__ import annotations

import asyncio
import inspect
import sys
from types import SimpleNamespace
from typing import Any

import pytest
from test_whatsapp_client import (
    MessageEv,
    _FakeNewAClient,
    _install_fake_enum,
    _install_fake_jid,
    _install_fake_neonize,
)
from test_whatsapp_dispatch import FakeCfg, FakeCtxBuilder, FakeEvent, FakeProvider, FakeSessions
from test_whatsapp_gateway import FakeState, _orch
from test_whatsapp_transport import OWN_JID, OWN_LID, event

import kiro_crew.whatsapp.client as wac
import kiro_crew.whatsapp.gateway as wa_gateway
from kiro_crew.acp.types import EVENT_TEXT_CHUNK
from kiro_crew.messaging import registry
from kiro_crew.messaging.driver import APPROVAL_AUTO
from kiro_crew.messaging.transport import InboundMessage
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until
from kiro_crew.whatsapp.client import WhatsAppClient
from kiro_crew.whatsapp.jids import OwnIdentity
from kiro_crew.whatsapp.transport import WhatsAppTransport
from kiro_crew.whatsapp.transport_dispatch import WhatsAppDispatcher
from kiro_crew.whatsapp.turn_renderer import _ERROR_TEXT


class _SendingAClient(_FakeNewAClient):
    """The SDK client: records each message it is asked to send, and can be stopped.

    A send after ``stop()`` raises, as a stopped client's does, so a reply only counts
    as delivered when it went out before the client stopped. ``hold`` makes each send
    wait for ``release`` first, so a test can close the channel while a reply is
    being sent.
    """

    hold = False

    def __init__(self, db_path: str) -> None:
        super().__init__(db_path)
        self.sent: list[str] = []
        self.stopped = False
        self.sending = asyncio.Event()
        self.release = asyncio.Event()

    async def send_message(self, jid: Any, message: Any) -> Any:
        if self.hold:
            self.sending.set()
            await self.release.wait()
        if self.stopped:
            raise RuntimeError("the SDK client is stopped")
        self.sent.append(str(getattr(message, "conversation", message)))
        return SimpleNamespace(ID=f"id-{len(self.sent)}")

    async def send_chat_presence(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def stop(self) -> None:
        self.stopped = True


class _HoldingSendAClient(_SendingAClient):
    hold = True


class _HangingStopAClient(_SendingAClient):
    """An SDK client whose ``stop()`` never returns, as a wedged one's does."""

    def __init__(self, db_path: str) -> None:
        super().__init__(db_path)
        self.stopping = asyncio.Event()

    async def stop(self) -> None:
        self.stopping.set()
        await asyncio.Event().wait()


class _CutProvider(FakeProvider):
    """Streams one chunk, then holds the turn open until ``close()`` cancels it.

    Setting ``session_closed`` first ends the turn on its own, with an agent error.
    """

    def __init__(self) -> None:
        super().__init__()
        self.streaming = asyncio.Event()
        self.session_closed = asyncio.Event()

    async def stream(self, message: str):  # type: ignore[override]
        yield FakeEvent(EVENT_TEXT_CHUNK, "partial answer")
        self.streaming.set()
        await self.session_closed.wait()
        raise RuntimeError("agent process died")


class _SilentCutProvider(_CutProvider):
    """Holds the turn open before any text."""

    async def stream(self, message: str):  # type: ignore[override]
        self.streaming.set()
        await self.session_closed.wait()
        raise RuntimeError("agent process died")
        yield  # an async generator, like the real stream


@pytest.fixture
def fake_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wac, "neonize_available", lambda: True)
    _install_fake_neonize(monkeypatch)
    _install_fake_jid(monkeypatch)
    _install_fake_enum(monkeypatch)
    monkeypatch.setattr(sys.modules["neonize.aioze.client"], "NewAClient", _SendingAClient)
    # A grace no test reaches: each test's own bound is what fails a hung drain.
    # Not raising, so on a client without the drain the tests fail on what the
    # person got; the grace's own existence is pinned below.
    monkeypatch.setattr(wac, "_DISCONNECT_DRAIN_GRACE_S", FALLBACK_TIMEOUT_SECS, raising=False)


def test_the_drain_grace_fits_inside_the_registry_close_bound() -> None:
    bound = inspect.signature(registry.shutdown_tasks).parameters["timeout"].default
    grace = getattr(wac, "_DISCONNECT_DRAIN_GRACE_S", None)
    assert grace is not None, "disconnect() waits for its turns for a bounded grace"
    assert 0 < grace < bound, "the drain leaves the SDK stop room inside the close bound"


async def _channel(db_path: str, provider: Any) -> tuple[WhatsAppClient, Any, FakeSessions]:
    client = WhatsAppClient(db_path)
    sessions = FakeSessions(provider=provider)
    dispatcher = WhatsAppDispatcher(
        FakeCfg(), sessions, FakeCtxBuilder(), approval_mode=APPROVAL_AUTO
    )

    async def _dispatch(msg: InboundMessage) -> None:
        await dispatcher.handle_message(msg)

    transport = WhatsAppTransport(client, _dispatch)
    dispatcher.client = client
    dispatcher.transport = transport
    await client.connect()
    client.me = OwnIdentity(jid=OWN_JID, lid=OWN_LID)
    client.connected_at = 1_000_000.0
    client.on_message = transport.receive
    return client, client._client, sessions


def _deliver(sdk: Any, text: str = "hello") -> asyncio.Future[Any]:
    handler = sdk.handlers[MessageEv]
    return asyncio.ensure_future(
        handler(None, event(chat=OWN_JID, sender=OWN_JID, from_me=True, text=text))
    )


async def _close_channel(client: WhatsAppClient) -> None:
    """What gateway stop and channel reload run for the channel's handle."""
    closing = registry.shutdown_tasks({"whatsapp": client}, timeout=FALLBACK_TIMEOUT_SECS)
    assert len(closing) == 1, "the whatsapp handle has a close() the registry runs"
    await closing[0]


async def _cut_turn(tmp_path: Any, provider: _CutProvider) -> tuple[Any, FakeSessions]:
    client, sdk, sessions = await _channel(str(tmp_path / "session.db"), provider)
    turn = _deliver(sdk)
    await asyncio.wait_for(provider.streaming.wait(), FALLBACK_TIMEOUT_SECS)

    await _close_channel(client)
    provider.session_closed.set()
    await asyncio.wait_for(asyncio.gather(turn, return_exceptions=True), FALLBACK_TIMEOUT_SECS)

    assert sessions.released == 1
    assert sdk.stopped, "the SDK client is stopped once the turn has answered"
    assert client._client is None
    return sdk, sessions


@pytest.mark.asyncio
async def test_a_turn_cut_by_close_still_answers_the_person(fake_sdk: None, tmp_path: Any) -> None:
    sdk, _ = await _cut_turn(tmp_path, _CutProvider())

    assert len(sdk.sent) == 1, f"the person got {len(sdk.sent)} message(s) for a cut turn"
    assert "partial" in sdk.sent[0]


@pytest.mark.asyncio
async def test_a_turn_cut_by_close_before_any_text_sends_the_error_line(
    fake_sdk: None, tmp_path: Any
) -> None:
    sdk, _ = await _cut_turn(tmp_path, _SilentCutProvider())

    assert sdk.sent == [_ERROR_TEXT], "the renderer's own error line is delivered"


@pytest.mark.asyncio
async def test_a_reply_being_sent_at_close_is_not_cut(
    fake_sdk: None, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.modules["neonize.aioze.client"], "NewAClient", _HoldingSendAClient)
    client, sdk, sessions = await _channel(str(tmp_path / "session.db"), FakeProvider())
    turn = _deliver(sdk)
    await asyncio.wait_for(sdk.sending.wait(), FALLBACK_TIMEOUT_SECS)

    closing = asyncio.ensure_future(_close_channel(client))
    await async_wait_until(
        lambda: turn.cancelling() > 0, describe=lambda: "close() never cancelled the turn"
    )
    sdk.release.set()
    await asyncio.wait_for(closing, FALLBACK_TIMEOUT_SECS)
    await asyncio.wait_for(asyncio.gather(turn, return_exceptions=True), FALLBACK_TIMEOUT_SECS)

    assert sdk.sent == ["hello from the agent"], "the reply finishes instead of being dropped"
    assert sdk.stopped


@pytest.mark.asyncio
async def test_a_turn_that_finished_before_close_is_answered_once(
    fake_sdk: None, tmp_path: Any
) -> None:
    provider = _CutProvider()
    provider.session_closed.set()
    client, sdk, sessions = await _channel(str(tmp_path / "session.db"), provider)
    turn = _deliver(sdk)
    await asyncio.wait_for(asyncio.gather(turn, return_exceptions=True), FALLBACK_TIMEOUT_SECS)
    await async_wait_until(lambda: sessions.released == 1, describe=lambda: "turn never released")

    await asyncio.wait_for(_close_channel(client), FALLBACK_TIMEOUT_SECS)

    assert len(sdk.sent) == 1
    assert sdk.stopped


@pytest.mark.asyncio
async def test_a_close_with_no_running_turn_stops_the_sdk_client(
    fake_sdk: None, tmp_path: Any
) -> None:
    client, sdk, _ = await _channel(str(tmp_path / "session.db"), FakeProvider())

    await asyncio.wait_for(_close_channel(client), FALLBACK_TIMEOUT_SECS)

    assert sdk.stopped
    assert sdk.sent == []
    assert client._client is None


@pytest.mark.asyncio
async def test_a_reload_closes_the_old_client_and_the_new_one_answers(
    fake_sdk: None, tmp_path: Any
) -> None:
    db_path = str(tmp_path / "session.db")
    old, old_sdk, _ = await _channel(db_path, FakeProvider())

    await asyncio.wait_for(_close_channel(old), FALLBACK_TIMEOUT_SECS)
    new, new_sdk, sessions = await _channel(db_path, FakeProvider())
    await asyncio.wait_for(
        asyncio.gather(_deliver(new_sdk), return_exceptions=True), FALLBACK_TIMEOUT_SECS
    )

    assert old_sdk.stopped, "the reloaded channel's old SDK client is stopped"
    assert new_sdk is not old_sdk and new_sdk.connected and not new_sdk.stopped
    assert new_sdk.sent == ["hello from the agent"]
    assert old_sdk.sent == []
    assert sessions.released == 1
    await asyncio.wait_for(_close_channel(new), FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_a_turn_still_sending_past_the_grace_does_not_hold_the_close(
    fake_sdk: None, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.modules["neonize.aioze.client"], "NewAClient", _HoldingSendAClient)
    monkeypatch.setattr(wac, "_DISCONNECT_DRAIN_GRACE_S", 0)
    client, sdk, sessions = await _channel(str(tmp_path / "session.db"), FakeProvider())
    turn = _deliver(sdk)
    await asyncio.wait_for(sdk.sending.wait(), FALLBACK_TIMEOUT_SECS)

    await asyncio.wait_for(_close_channel(client), FALLBACK_TIMEOUT_SECS)

    assert sdk.stopped and client._client is None, "the grace bounds the close"
    assert not turn.done(), "the turn was still sending when close() returned"
    sdk.release.set()
    await asyncio.wait_for(asyncio.gather(turn, return_exceptions=True), FALLBACK_TIMEOUT_SECS)
    assert sdk.sent == [], "a send after the stop fails instead of landing"
    assert sessions.released == 1, "the late turn still ends and frees its session"


@pytest.mark.asyncio
async def test_turning_a_paired_channel_off_reads_as_not_connected_not_failed(
    fake_sdk: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway's own state observer: a stopped channel is neither up nor broken."""
    monkeypatch.setattr(wa_gateway, "neonize_available", lambda: True)
    state = FakeState()
    client = await wa_gateway.maybe_start_whatsapp(_orch(state=state))
    assert client is not None
    sdk = client._client
    client._set_state(wac.STATE_CONNECTED)
    assert state.whatsapp_connected is True

    await asyncio.wait_for(_close_channel(client), FALLBACK_TIMEOUT_SECS)

    assert sdk.stopped
    assert state.whatsapp_connected is False, "a closed channel does not read as connected"
    assert state.whatsapp_connect_failed is False, "turning it off is not a failed link"
    assert state.whatsapp_connect_error == ""


@pytest.mark.asyncio
async def test_a_close_cut_during_a_wedged_stop_still_reads_as_not_connected(
    fake_sdk: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The registry's timeout cancels a close stuck in ``stop()``; the badge is still right."""
    monkeypatch.setattr(wa_gateway, "neonize_available", lambda: True)
    monkeypatch.setattr(sys.modules["neonize.aioze.client"], "NewAClient", _HangingStopAClient)
    state = FakeState()
    client = await wa_gateway.maybe_start_whatsapp(_orch(state=state))
    assert client is not None
    sdk = client._client
    client._set_state(wac.STATE_CONNECTED)

    closing = asyncio.ensure_future(client.close())
    await asyncio.wait_for(sdk.stopping.wait(), FALLBACK_TIMEOUT_SECS)
    closing.cancel()
    await asyncio.wait_for(asyncio.gather(closing, return_exceptions=True), FALLBACK_TIMEOUT_SECS)

    assert client._client is None
    assert state.whatsapp_connected is False
    assert state.whatsapp_connect_failed is False
