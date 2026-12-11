"""Feishu dispatcher: a mid-turn message under ``dm_scope = "unified"``.

Under ``unified`` two people's p2p chats share one session key, so the turn running on
it can be answering someone else's chat. A message from another chat must not be folded
into that turn and acknowledged: its sender would get no answer of their own.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_feishu_dispatch import (
    FakeClient,
    FakeCtx,
    FakeProvider,
    FakeSessions,
    _cfg,
    _dispatcher,
    _inbound,
)

from kiro_crew.feishu.client import LarkInbound
from kiro_crew.messaging.link import DM_SCOPE_PER_CHANNEL_PEER, DM_SCOPE_UNIFIED
from kiro_crew.testing.wait import await_until

_A = "ou_alice"
_B = "ou_bob"
_RESEND = "⏳ 正在处理上一条，请稍后重发"
_FOLDED = "⏳ 已合并到当前回复"


async def _run(
    monkeypatch: Any, scope: str, first: LarkInbound, others: list[LarkInbound]
) -> tuple[FakeProvider, FakeClient]:
    """``first``'s turn holds the session; each of ``others`` arrives while it runs."""
    started = asyncio.Event()
    finish = asyncio.Event()
    provider = FakeProvider([])
    sessions = FakeSessions(provider)
    client = FakeClient()

    async def _fake_drive(turn: Any, **_kw: Any) -> None:
        turn.bind_provider(provider)
        started.set()
        await await_until(finish, what="the first turn released")

    monkeypatch.setattr("kiro_crew.feishu.transport_dispatch.drive_turn", _fake_drive)
    d = _dispatcher(sessions, FakeCtx(), client, cfg=_cfg(dm_scope=scope))
    turn = asyncio.ensure_future(d.handle_message(first))
    await await_until(started, what="the first turn running")
    sessions._busy = True
    try:
        for inbound in others:
            await d.handle_message(inbound)
    finally:
        finish.set()
        await await_until(turn, what="the first turn ending")
    return provider, client


class TestMidTurnSharedKey:
    @pytest.mark.asyncio
    async def test_another_chats_message_is_not_steered(self, monkeypatch: Any) -> None:
        provider, client = await _run(
            monkeypatch,
            DM_SCOPE_UNIFIED,
            _inbound("long job", open_id=_A, message_id="mA1"),
            [
                _inbound("hello from bob", open_id=_B, message_id="mB1"),
                _inbound("and from alice", open_id=_A, message_id="mA2"),
            ],
        )

        assert provider.steered == ["and from alice"]
        # Bob is told to resend; only Alice's message is acknowledged as folded in.
        assert client.replies == [("mB1", _RESEND), ("mA2", _FOLDED)]

    @pytest.mark.asyncio
    async def test_a_unified_turn_feishu_did_not_start_is_not_steered_into(self) -> None:
        # Another channel's or a dashboard turn holds the shared key: Feishu has no
        # record of whose it is, so even a chat Feishu served before gets the resend.
        provider = FakeProvider([])
        sessions = FakeSessions(provider)
        sessions._busy = True
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client, cfg=_cfg(dm_scope=DM_SCOPE_UNIFIED))

        await d.handle_message(_inbound("later", open_id=_A, message_id="mA1"))

        assert provider.steered == []
        assert client.replies == [("mA1", _RESEND)]

    @pytest.mark.asyncio
    async def test_a_per_peer_key_still_steers_into_its_own_turn(self, monkeypatch: Any) -> None:
        provider, client = await _run(
            monkeypatch,
            DM_SCOPE_PER_CHANNEL_PEER,
            _inbound("long job", open_id=_A, message_id="mA1"),
            [_inbound("and from alice", open_id=_A, message_id="mA2")],
        )

        assert provider.steered == ["and from alice"]
        assert client.replies == [("mA2", _FOLDED)]

    @pytest.mark.asyncio
    async def test_a_group_member_is_still_steered_into_the_groups_turn(
        self, monkeypatch: Any
    ) -> None:
        # A group is one shared conversation by design: its members' messages steer.
        provider, client = await _run(
            monkeypatch,
            DM_SCOPE_UNIFIED,
            _inbound("long job", open_id=_A, message_id="mA1", chat_type="group", chat_id="oc_g"),
            [_inbound("me too", open_id=_B, message_id="mB1", chat_type="group", chat_id="oc_g")],
        )

        assert provider.steered == ["me too"]
        assert client.replies == [("mB1", _FOLDED)]
