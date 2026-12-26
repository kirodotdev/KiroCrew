"""Every DM channel but Discord: the idle reset counts from when a turn ENDED.

``ConversationState.maybe_rotate`` stamps the conversation when a turn starts.
Each channel also records the turn's end, so a turn longer than
``messaging.idle_reset_minutes`` does not leave its conversation idle the moment
it answers. Each case drives the channel's real ``handle_message`` with a manual
clock that the stubbed turn moves forward by 90 minutes, then asks whether a
message two minutes later would rotate a 60-minute idle window. Discord has its
own end-to-end cases in ``test_discord_idle_reset_turn_end.py``.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any, Awaitable, Callable

import pytest
from discord_helpers import _drop_live_config_snapshot  # noqa: F401

from kiro_crew.messaging import dispatch as messaging_dispatch
from kiro_crew.messaging import pre_turn
from kiro_crew.testing.clock import ManualClock

IDLE_MINUTES = 60
LONG_TURN_SECS = 90 * 60

Turn = Callable[..., Awaitable[Any]]
#: Builds the channel's dispatcher with *turn* standing in for the turn itself,
#: and returns it with the call that sends one ordinary message.
Builder = Callable[[pytest.MonkeyPatch, Path, Turn], tuple[Any, Callable[[], Awaitable[Any]]]]


def _stub_drive_turn(monkeypatch: pytest.MonkeyPatch, channel: str, turn: Turn) -> None:
    monkeypatch.setattr(f"kiro_crew.{channel}.transport_dispatch.drive_turn", turn)


def _feishu(monkeypatch: pytest.MonkeyPatch, _tmp: Path, turn: Turn) -> tuple[Any, Any]:
    from test_feishu_dispatch import (
        FakeClient,
        FakeCtx,
        FakeProvider,
        FakeSessions,
        _dispatcher,
        _inbound,
    )

    _stub_drive_turn(monkeypatch, "feishu", turn)
    d = _dispatcher(FakeSessions(FakeProvider([]), ctx_pct=10.0), FakeCtx(), FakeClient())
    return d, lambda: d.handle_message(_inbound("hello"))


def _imessage(monkeypatch: pytest.MonkeyPatch, _tmp: Path, turn: Turn) -> tuple[Any, Any]:
    from test_imessage_dispatch import _dispatcher, _inbound

    _stub_drive_turn(monkeypatch, "imessage", turn)
    d, _client, _sessions = _dispatcher()
    return d, lambda: d.handle_message(_inbound("hello"))


def _teams(monkeypatch: pytest.MonkeyPatch, _tmp: Path, turn: Turn) -> tuple[Any, Any]:
    from test_teams_midturn import _Client, _dispatcher, _inbound, _Provider, _Sessions

    _stub_drive_turn(monkeypatch, "teams", turn)
    d = _dispatcher(_Sessions(_Provider(), busy=False), _Client())
    return d, lambda: d.handle_message(_inbound("hello"))


def _telegram(monkeypatch: pytest.MonkeyPatch, _tmp: Path, turn: Turn) -> tuple[Any, Any]:
    from telegram_helpers import _dispatcher, _dm

    d, _client, _sessions = _dispatcher({7})
    monkeypatch.setattr(d, "_run_turn", turn)
    return d, lambda: d.handle_message(_dm("hello"))


def _webex(monkeypatch: pytest.MonkeyPatch, _tmp: Path, turn: Turn) -> tuple[Any, Any]:
    from webex_dispatch_helpers import (
        FakeClient,
        FakeCtx,
        FakeProvider,
        FakeSessions,
        _dispatcher,
        _inbound,
    )

    _stub_drive_turn(monkeypatch, "webex", turn)
    d = _dispatcher(FakeSessions(FakeProvider([])), FakeCtx(), FakeClient())
    return d, lambda: d.handle_message(_inbound("hello"))


def _wecom(monkeypatch: pytest.MonkeyPatch, _tmp: Path, turn: Turn) -> tuple[Any, Any]:
    from test_wecom_commands_and_ingest import FakeClient, FakeSessions, _dispatcher, _inbound

    _stub_drive_turn(monkeypatch, "wecom", turn)
    d = _dispatcher(FakeSessions(), FakeClient())
    return d, lambda: d.handle_message(_inbound("hello"))


def _weixin(monkeypatch: pytest.MonkeyPatch, tmp: Path, turn: Turn) -> tuple[Any, Any]:
    from test_weixin_dispatch import _make, _msg

    _stub_drive_turn(monkeypatch, "weixin", turn)
    d, _client, _sessions = _make(tmp)
    return d, lambda: d.handle_message(_msg("hello"))


def _whatsapp(monkeypatch: pytest.MonkeyPatch, _tmp: Path, turn: Turn) -> tuple[Any, Any]:
    from test_whatsapp_dispatch import _make, _msg

    _stub_drive_turn(monkeypatch, "whatsapp", turn)
    d, _client, _sessions, _transport = _make()
    return d, lambda: d.handle_message(_msg("hello"))


_CHANNELS: dict[str, Builder] = {
    "feishu": _feishu,
    "imessage": _imessage,
    "teams": _teams,
    "telegram": _telegram,
    "webex": _webex,
    "wecom": _wecom,
    "weixin": _weixin,
    "whatsapp": _whatsapp,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", sorted(_CHANNELS))
async def test_the_idle_window_counts_from_the_end_of_a_long_turn(
    channel: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = importlib.import_module(f"kiro_crew.{channel}.transport_dispatch")
    clock = ManualClock()
    clock.install(monkeypatch, module)
    # Feishu, iMessage and Webex stamp the turn start through the shared pre-turn step.
    clock.install(monkeypatch, pre_turn)

    async def _permit(*_a: Any, **_kw: Any) -> bool:
        return True

    monkeypatch.setattr(messaging_dispatch, "inbound_permitted", _permit)
    if hasattr(module, "inbound_permitted"):
        monkeypatch.setattr(module, "inbound_permitted", _permit)

    turns: list[float] = []

    async def _long_turn(*_a: Any, **_kw: Any) -> bool:
        turns.append(clock.time())
        clock.advance(LONG_TURN_SECS)
        return False

    d, send = _CHANNELS[channel](monkeypatch, tmp_path, _long_turn)
    await send()

    assert len(turns) == 1, f"{channel}: the message did not reach its turn"
    (key,) = d._conv._state
    assert d._conv.last_active(key) == turns[0], "the turn start is the last message"
    gen = d._conv.current_gen(key)
    assert (
        d._conv.maybe_rotate(key, clock.time() + 2 * 60, idle_minutes=IDLE_MINUTES) is False
    ), f"{channel}: a reply two minutes after a 90-minute turn answered rotated"
    assert d._conv.current_gen(key) == gen
