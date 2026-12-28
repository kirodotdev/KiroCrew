"""A manual ``/compact`` on a chat channel must not hold the session for hours.

``provider.compact()`` is the prompt turn that sends ``/compact``. Teams,
Feishu, iMessage, WeCom, Weixin and WhatsApp run it through
``messaging.commands.start_compaction``, which bounds it while the session
semaphore is held, and ``wait_for_compaction`` then owns its own deadline. A
backend that streams without ever ending that turn must get a failure reply
within the bound and leave the session free for the next message.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew
from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.testing.wait import finished

_BOUND = 0.05
_SRC = Path(kiro_crew.__file__).resolve().parent
#: The bridges ``_build`` can drive; each one is expected to call ``start_compaction``.
_HARNESSED = ("teams", "feishu", "imessage", "wecom", "weixin", "whatsapp")


def _start_compaction_callers() -> list[str]:
    """The channel dispatchers whose source calls ``start_compaction``."""
    return sorted(
        path.parent.name
        for path in _SRC.glob("*/transport_dispatch.py")
        if "start_compaction(" in path.read_text(encoding="utf-8")
    )


_CASES = [name for name in _start_compaction_callers() if name in _HARNESSED]


def _compact_factory(started: asyncio.Event, *, hang_forever: bool = True):
    """Provider factory whose ``compact()`` never returns, like a stalled stream.

    With ``hang_forever=False`` it returns at once and reports a completed compaction.
    """

    async def compact(*_args, **_kwargs):
        started.set()
        if hang_forever:
            await asyncio.Event().wait()

    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        m = AsyncMock()
        m.start = AsyncMock()
        m.shutdown = AsyncMock()
        m.is_process_alive = lambda: True
        m.context_usage_pct = lambda: 0.0
        m.has_active_turn = lambda: False
        m.compact = AsyncMock(side_effect=compact)
        m.wait_for_compaction = AsyncMock(return_value={"type": "completed", "summary": ""})
        return m

    return factory


async def _live_session(mgr: SessionManager, key: str) -> None:
    await mgr.get_or_create(key)
    mgr.release(key)


def _build(name: str, mgr: SessionManager, cfg: KiroCrewConfig):
    """``(key, call, sent)`` for one bridge.

    *call* runs its ``/compact``; *sent* is the mock its replies go through, with the
    reply text as the last positional argument.
    """
    if name == "teams":
        from kiro_crew.teams.transport_dispatch import TeamsDispatcher

        d = TeamsDispatcher(sessions=mgr, ctx_builder=MagicMock(), cfg=cfg)
        d.client = AsyncMock()
        d._reply = AsyncMock(return_value=True)  # type: ignore[method-assign]
        inbound = MagicMock()
        inbound.sender_email = "u@example.org"
        d._identity = lambda _inbound: "u@example.org"  # type: ignore[method-assign]
        key = d._session_key("u@example.org")
        return key, lambda: d._handle_compact(inbound, None), d._reply
    if name == "feishu":
        from kiro_crew.feishu.transport_dispatch import FeishuDispatcher

        d = FeishuDispatcher(sessions=mgr, ctx_builder=MagicMock(), cfg=cfg)
        d.client = AsyncMock()
        inbound = MagicMock()
        inbound.chat_type = "p2p"
        inbound.chat_id = ""
        inbound.open_id = "ou_1"
        key = d._session_key(d._route(inbound))
        return key, lambda: d._handle_compact(inbound), d.client.send_reply
    if name == "imessage":
        from kiro_crew.imessage.transport_dispatch import IMessageDispatcher

        d = IMessageDispatcher(sessions=mgr, ctx_builder=MagicMock(), cfg=cfg)
        d.client = AsyncMock()
        d._notify = AsyncMock()  # type: ignore[method-assign]
        inbound = MagicMock()
        inbound.handle = "+15550100"
        return d._session_key("+15550100"), lambda: d._handle_compact(inbound), d._notify
    if name == "wecom":
        from kiro_crew.wecom.transport_dispatch import WeComDispatcher

        d = WeComDispatcher(sessions=mgr, ctx_builder=MagicMock(), cfg=cfg)
        d.client = AsyncMock()
        inbound = MagicMock()
        inbound.userid = "u1"
        return d._session_key("u1"), lambda: d._handle_compact(inbound), d.client.say
    if name == "weixin":
        d = _weixin(mgr, cfg)
        return d._session_key("userA"), lambda: d._handle_compact("userA"), d._say
    if name == "whatsapp":
        from kiro_crew.whatsapp.transport_dispatch import WhatsAppDispatcher

        d = WhatsAppDispatcher(cfg, mgr, MagicMock(), approval_mode="interactive")
        d._say = AsyncMock()  # type: ignore[method-assign]
        scope = "15550100@s.whatsapp.net"
        return d._live_session_key(scope), lambda: d._handle_compact(scope), d._say
    raise AssertionError(name)


def _weixin(mgr: SessionManager, cfg: KiroCrewConfig):
    from kiro_crew.messaging.driver import APPROVAL_AUTO
    from kiro_crew.weixin.client import ContextTokenStore, TypingTicketCache
    from kiro_crew.weixin.transport_dispatch import WeixinDispatcher

    d = WeixinDispatcher(
        sessions=mgr,
        ctx_builder=MagicMock(),
        cfg=cfg,
        account_id="acct1",
        ctx_store=ContextTokenStore(os.environ["KIROCREW_HOME"]),
        typing_cache=TypingTicketCache(),
        approval_mode=APPROVAL_AUTO,
    )
    d.client = AsyncMock()
    d._say = AsyncMock()  # type: ignore[method-assign]
    return d


def _bound(monkeypatch) -> None:
    from kiro_crew.messaging import commands

    monkeypatch.setattr(
        commands,
        "COMPACT_PROMPT_TIMEOUT_SECS",
        _BOUND,  # flake-ok: above 0 so the stalled compact() starts before the bound fires
        raising=False,
    )


@pytest.mark.parametrize("bridge", _CASES)
@pytest.mark.asyncio
async def test_manual_compact_on_a_stalled_backend_gives_the_session_back(
    bridge, monkeypatch, tmp_path
):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _bound(monkeypatch)
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 2
    started = asyncio.Event()
    mgr = SessionManager(cfg, provider_factory=_compact_factory(started))
    try:
        key, call, sent = _build(bridge, mgr, cfg)
        await _live_session(mgr, key)

        await finished(call(), f"{bridge} /compact on a backend that never ends the prompt")

        assert started.is_set(), "the stalled compact() was never reached"
        assert sent.await_args is not None, f"{bridge} /compact sent no reply"
        reply = sent.await_args.args[-1]
        assert "compacted" not in reply.lower() and "已压缩" not in reply, reply
        assert await mgr.try_acquire(key), f"{bridge} /compact left the session semaphore held"
        mgr.release(key)
    finally:
        await mgr.close_all()


@pytest.mark.parametrize("bridge", _CASES)
@pytest.mark.asyncio
async def test_manual_compact_that_finishes_in_time_still_completes(bridge, monkeypatch, tmp_path):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 2
    started = asyncio.Event()
    mgr = SessionManager(cfg, provider_factory=_compact_factory(started, hang_forever=False))
    try:
        key, call, sent = _build(bridge, mgr, cfg)
        await _live_session(mgr, key)

        await finished(call(), f"{bridge} /compact on a healthy backend")

        assert started.is_set(), "compact() was never reached"
        provider = mgr.get_provider(key)
        provider.wait_for_compaction.assert_awaited_once()
        assert sent.await_args is not None, f"{bridge} /compact sent no reply"
        reply = sent.await_args.args[-1]
        assert "compacted" in reply.lower() or "已压缩" in reply, reply
        assert await mgr.try_acquire(key)
        mgr.release(key)
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_weixin_hard_threshold_compaction_on_a_stalled_backend_ends(monkeypatch, tmp_path):
    """The forced compaction at the hard threshold is bounded the same way."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _bound(monkeypatch)
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 2
    started = asyncio.Event()
    mgr = SessionManager(cfg, provider_factory=_compact_factory(started))
    try:
        d = _weixin(mgr, cfg)
        key = d._session_key("userA")
        await _live_session(mgr, key)
        provider = mgr.get_provider(key)
        monkeypatch.setattr(mgr, "check_context_usage", lambda _key, _prov: 99.0)

        await finished(
            d._maybe_notice("userA", key, provider, gen=d._conv.current_gen("userA")),
            "weixin hard-threshold compaction on a backend that never ends the prompt",
        )

        assert started.is_set(), "the stalled compact() was never reached"
        provider.wait_for_compaction.assert_not_awaited()
        d._say.assert_not_awaited()
    finally:
        await mgr.close_all()


def test_the_compaction_cases_come_from_the_start_compaction_callers():
    """The cases above are read from source, and every harnessed bridge still calls the bound."""
    assert _CASES, "no channel dispatcher calls start_compaction, so nothing above ran"
    missing = set(_HARNESSED) - set(_start_compaction_callers())
    assert not missing, f"these bridges no longer call start_compaction: {sorted(missing)}"
