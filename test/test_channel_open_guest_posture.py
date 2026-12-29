"""A sender admitted only by an open DM policy chats as a guest, with no tools.

Weixin ``dm_policy="open"`` and WeCom ``allow_all_users`` let anyone (on Weixin)
or any org member (on WeCom) DM the bot. Such a sender gets the shared guest
posture: tool-less, INTERACTIVE with no decider, no YOLO grant, no operator
context. A sender on the allow-list keeps the configured posture.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_wecom_dispatch import FakeClient as WeComFakeClient
from test_wecom_dispatch import FakeCtx, FakeProvider, FakeSessions, _dispatcher, _inbound
from test_weixin_dispatch import _make, _msg

from kiro_crew.messaging.dispatch import TOOLLESS_TURN_AGENT
from kiro_crew.messaging.driver import APPROVAL_AUTO, APPROVAL_INTERACTIVE
from kiro_crew.messaging.transport import InboundMessage
from kiro_crew.wecom.transport import WeComTransport
from kiro_crew.weixin.transport import WeixinTransport


def _assert_guest(turn: Any) -> None:
    assert turn.deny_all_tools is True
    assert turn.minimal_context is True
    assert turn.approval_mode == APPROVAL_INTERACTIVE
    assert turn.decider is None
    assert turn.auto_approve_session is None
    # Its own per-peer bucket under the tool-less agent, never the operator's.
    assert TOOLLESS_TURN_AGENT in turn.session_key
    assert not turn.session_key.startswith("unified")


def _assert_operator(turn: Any, mode: str) -> None:
    assert turn.deny_all_tools is False
    assert turn.minimal_context is False
    assert turn.approval_mode == mode
    assert callable(turn.auto_approve_session)
    assert TOOLLESS_TURN_AGENT not in turn.session_key


# ── Weixin ────────────────────────────────────────────────────────────────────


def _weixin(tmp_path, monkeypatch, *, dm_policy: str, allowed: list[str]):
    import kiro_crew.weixin.transport_dispatch as td

    seen: list[Any] = []

    async def fake_drive_turn(turn, **_kw):
        seen.append(turn)

    monkeypatch.setattr(td, "drive_turn", fake_drive_turn)
    d, client, _sessions = _make(tmp_path)
    d.transport = WeixinTransport(
        client,
        account_id="acct1",
        ctx_store=d.ctx_store,
        allowed_user_ids=allowed,
        dm_policy=dm_policy,
    )
    return d, seen


def _weixin_msg(user: str) -> InboundMessage:
    return _msg("hello", user=user)


def test_weixin_open_stranger_gets_the_guest_posture(tmp_path, monkeypatch):
    d, seen = _weixin(tmp_path, monkeypatch, dm_policy="open", allowed=["owner-1"])
    assert d.transport.authorize(_weixin_msg("stranger-1"))
    asyncio.run(d.handle_message(_weixin_msg("stranger-1")))
    [turn] = seen
    _assert_guest(turn)


def test_weixin_open_stranger_never_shares_the_unified_bucket(tmp_path, monkeypatch):
    d, seen = _weixin(tmp_path, monkeypatch, dm_policy="open", allowed=["owner-1"])
    monkeypatch.setattr(d.cfg.messaging, "dm_scope", "unified")
    asyncio.run(d.handle_message(_weixin_msg("stranger-1")))
    asyncio.run(d.handle_message(_weixin_msg("owner-1")))
    guest, owner = seen
    _assert_guest(guest)
    assert owner.session_key.startswith("unified")


def test_weixin_open_allowlisted_sender_keeps_tools(tmp_path, monkeypatch):
    d, seen = _weixin(tmp_path, monkeypatch, dm_policy="open", allowed=["owner-1"])
    asyncio.run(d.handle_message(_weixin_msg("owner-1")))
    [turn] = seen
    _assert_operator(turn, APPROVAL_AUTO)


def test_weixin_allowlist_policy_is_unchanged(tmp_path, monkeypatch):
    d, seen = _weixin(tmp_path, monkeypatch, dm_policy="allowlist", allowed=["owner-1"])
    assert not d.transport.authorize(_weixin_msg("stranger-1"))
    asyncio.run(d.handle_message(_weixin_msg("owner-1")))
    [turn] = seen
    _assert_operator(turn, APPROVAL_AUTO)


def test_weixin_reloaded_allowlist_promotes_the_sender(tmp_path, monkeypatch):
    from types import SimpleNamespace

    d, seen = _weixin(tmp_path, monkeypatch, dm_policy="open", allowed=[])
    asyncio.run(d.handle_message(_weixin_msg("owner-1")))
    d.transport.reconfigure(SimpleNamespace(allowed_user_ids=["owner-1"], dm_policy="open"))
    asyncio.run(d.handle_message(_weixin_msg("owner-1")))
    first, second = seen
    _assert_guest(first)
    _assert_operator(second, APPROVAL_AUTO)


def test_weixin_policy_closed_mid_ingestion_keeps_the_guest_posture(tmp_path, monkeypatch):
    from types import SimpleNamespace

    d, seen = _weixin(tmp_path, monkeypatch, dm_policy="open", allowed=["owner-1"])
    monkeypatch.setattr(d.cfg.messaging, "dm_scope", "unified")

    async def ingest_then_close(inbound, _user_id, text):
        # The owner closes open admission while this message is being ingested.
        d.transport.reconfigure(
            SimpleNamespace(allowed_user_ids=["owner-1"], dm_policy="allowlist")
        )
        inbound.attachments = []
        return text, [], []

    monkeypatch.setattr(d, "_ingest_or_refuse", ingest_then_close)
    msg = _msg("see this", user="stranger-1")
    msg.attachments = [{"type": 2, "image_item": {"media": {"encrypt_query_param": "p1"}}}]
    asyncio.run(d.handle_message(msg))
    [turn] = seen
    _assert_guest(turn)


def test_weixin_open_stranger_gets_no_dashboard_link(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import kiro_crew.dashboard.token_auth as token_auth
    import kiro_crew.weixin.transport_dispatch as td

    d, _seen = _weixin(tmp_path, monkeypatch, dm_policy="open", allowed=["owner-1"])
    d.cfg.dashboard = SimpleNamespace(url="http://localhost:8765")
    real = token_auth.generate_token
    minted: list[int] = []

    def mint(subject, *, ttl_seconds, **kw):
        minted.append(ttl_seconds)
        return real(subject, ttl_seconds=ttl_seconds, **kw)

    audited: list[dict] = []
    recorder = SimpleNamespace(log_api_access=lambda **kw: audited.append(kw))
    monkeypatch.setattr(token_auth, "generate_token", mint)
    # raising=False: with the command's code reverted (prove.py) there is no
    # ``sel`` here, and the assertions below, not this patch, must catch that.
    monkeypatch.setattr(td, "sel", lambda: recorder, raising=False)
    asyncio.run(d.handle_message(_msg("/dashboard", user="stranger-1")))
    # Nothing is minted, and the refusal itself is audited as denied.
    assert minted == []
    assert [(a["operation"], a["outcome"], a["caller"]) for a in audited] == [
        ("weixin.dashboard_token", "denied", "weixin:stranger-1")
    ]
    # The stranger is answered, without a link.
    assert d.client.sent and "?token=" not in d.client.sent[-1]["text"]

    # A listed sender on the same open policy gets a link for a one-hour session,
    # audited, and the reply names the shorter window to open it in.
    asyncio.run(d.handle_message(_msg("/dashboard", user="owner-1")))
    assert minted == [3600]
    assert [(a["operation"], a["outcome"], a["resources"]) for a in audited[1:]] == [
        ("weixin.dashboard_token", "ok", "ttl=3600")
    ]
    assert "?token=" in d.client.sent[-1]["text"]
    from kiro_crew.messaging.commands import format_ttl

    # Only the text before the token: a random token could spell "5m" itself.
    head = d.client.sent[-1]["text"].split("?token=")[0]
    assert format_ttl(token_auth.LINK_WINDOW_SECS) in head and format_ttl(3600) in head


# ── WeCom ─────────────────────────────────────────────────────────────────────


def _wecom(monkeypatch, *, allow_all: bool, allowed: list[str], mode: str = "auto"):
    import kiro_crew.wecom.transport_dispatch as td

    seen: list[Any] = []

    async def fake_drive_turn(turn, **_kw):
        seen.append(turn)

    monkeypatch.setattr(td, "drive_turn", fake_drive_turn)
    client = WeComFakeClient()
    d = _dispatcher(FakeSessions(FakeProvider([])), FakeCtx(), client)
    d.approval_mode = mode
    d.transport = WeComTransport(client, allowed_users=allowed, allow_all=allow_all, owner_id="Wei")
    return d, seen


def _wecom_msg(userid: str) -> InboundMessage:
    return InboundMessage(channel_type="wecom", user_id=userid, conversation_id=userid, text="hi")


@pytest.mark.asyncio
async def test_wecom_allow_all_stranger_gets_the_guest_posture(monkeypatch):
    d, seen = _wecom(monkeypatch, allow_all=True, allowed=["alice"])
    assert d.transport.authorize(_wecom_msg("mallory"))
    await d.handle_message(_inbound(userid="mallory"))
    [turn] = seen
    _assert_guest(turn)


@pytest.mark.asyncio
@pytest.mark.parametrize("userid", ["Wei", "alice"])
async def test_wecom_allow_all_owner_and_listed_keep_tools(monkeypatch, userid):
    d, seen = _wecom(monkeypatch, allow_all=True, allowed=["alice"])
    await d.handle_message(_inbound(userid=userid))
    [turn] = seen
    _assert_operator(turn, "auto")


@pytest.mark.asyncio
async def test_wecom_allow_all_stranger_never_shares_the_unified_bucket(monkeypatch):
    d, seen = _wecom(monkeypatch, allow_all=True, allowed=[])
    d.cfg.messaging.dm_scope = "unified"
    await d.handle_message(_inbound(userid="mallory"))
    await d.handle_message(_inbound(userid="Wei"))
    guest, owner = seen
    _assert_guest(guest)
    assert owner.session_key.startswith("unified")


@pytest.mark.asyncio
async def test_wecom_allow_all_closed_mid_ingestion_keeps_the_guest_posture(monkeypatch):
    from types import SimpleNamespace

    d, seen = _wecom(monkeypatch, allow_all=True, allowed=["alice"])
    d.cfg.messaging.dm_scope = "unified"
    real_ingest = d._ingest_media

    async def ingest_then_close(inbound, text, userid):
        # The owner turns allow-all off while this message is being ingested.
        d.transport.reconfigure(
            SimpleNamespace(allowed_users=[{"userid": "alice"}], allow_all_users=False)
        )
        return await real_ingest(inbound, text, userid)

    monkeypatch.setattr(d, "_ingest_media", ingest_then_close)
    await d.handle_message(_inbound(userid="mallory"))
    [turn] = seen
    _assert_guest(turn)


@pytest.mark.asyncio
async def test_wecom_default_allowlist_is_unchanged(monkeypatch):
    d, seen = _wecom(monkeypatch, allow_all=False, allowed=["alice"])
    assert not d.transport.authorize(_wecom_msg("mallory"))
    await d.handle_message(_inbound(userid="alice"))
    [turn] = seen
    _assert_operator(turn, "auto")


# ── Persisted identity: the transcript and its dashboard slot name the guest agent ──


def _persist_and_surface(tmp_path, monkeypatch, d, turn):
    """Run the turn's own persist callback, then surface the slot a restart builds."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import channel_slots
    from kiro_crew.history import ConversationLog

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    d.conv_log = ConversationLog(tmp_path / "log")
    result = turn.persist("hello", "hello back", True)
    if asyncio.iscoroutine(result):
        asyncio.run(result)
    meta = d.conv_log.get_metadata(turn.session_key)
    state = _make_state(tmp_path)
    slot = channel_slots.surface_channel_session(
        state, {"key": turn.session_key, "modified": 0.0}, meta, [], session_key=turn.session_key
    )
    return meta, slot


def test_weixin_guest_transcript_and_slot_name_the_toolless_agent(tmp_path, monkeypatch):
    d, seen = _weixin(tmp_path, monkeypatch, dm_policy="open", allowed=["owner-1"])
    asyncio.run(d.handle_message(_weixin_msg("stranger-1")))
    [turn] = seen
    assert turn.agent == TOOLLESS_TURN_AGENT
    meta, slot = _persist_and_surface(tmp_path, monkeypatch, d, turn)
    assert meta.get("agent") == TOOLLESS_TURN_AGENT
    assert slot is not None and slot.agent == TOOLLESS_TURN_AGENT


def test_weixin_listed_transcript_keeps_the_operator_agent(tmp_path, monkeypatch):
    d, seen = _weixin(tmp_path, monkeypatch, dm_policy="open", allowed=["owner-1"])
    asyncio.run(d.handle_message(_weixin_msg("owner-1")))
    [turn] = seen
    meta, _slot = _persist_and_surface(tmp_path, monkeypatch, d, turn)
    assert meta.get("agent") == "kirocrew"


def _wecom_turn(monkeypatch, userid: str):
    d, seen = _wecom(monkeypatch, allow_all=True, allowed=["alice"])
    asyncio.run(d.handle_message(_inbound(userid=userid)))
    [turn] = seen
    return d, turn


def test_wecom_guest_transcript_and_slot_name_the_toolless_agent(tmp_path, monkeypatch):
    d, turn = _wecom_turn(monkeypatch, "mallory")
    assert turn.agent == TOOLLESS_TURN_AGENT
    meta, slot = _persist_and_surface(tmp_path, monkeypatch, d, turn)
    assert meta.get("agent") == TOOLLESS_TURN_AGENT
    assert slot is not None and slot.agent == TOOLLESS_TURN_AGENT


def test_wecom_listed_transcript_keeps_the_operator_agent(tmp_path, monkeypatch):
    d, turn = _wecom_turn(monkeypatch, "alice")
    meta, _slot = _persist_and_surface(tmp_path, monkeypatch, d, turn)
    assert meta.get("agent") == "kirocrew"


# ── The key alone says a guest's session is one: a dashboard turn starts it by its key ──


def _keys(channel: str, tmp_path, monkeypatch) -> tuple[str, str]:
    """The session keys *channel* builds for a guest and for a listed sender."""
    if channel == "whatsapp":
        from test_whatsapp_dispatch import _make as _whatsapp

        d, scope = _whatsapp()[0], "447711111111@s.whatsapp.net"
        return d._session_key(scope, is_operator=False), d._session_key(scope)
    if channel == "weixin":
        d = _weixin(tmp_path, monkeypatch, dm_policy="open", allowed=["owner-1"])[0]
        return d._session_key("stranger-1"), d._session_key("owner-1")
    d = _wecom(monkeypatch, allow_all=True, allowed=["alice"])[0]
    return d._session_key("mallory"), d._session_key("alice")


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["weixin", "wecom", "whatsapp"])
async def test_a_dashboard_start_knows_a_guests_session_by_its_key(channel, tmp_path, monkeypatch):
    from kiro_crew.messaging.dispatch import guest_allocation_kwargs, is_guest_session_key
    from kiro_crew.messaging.dispatch_tools import _toolless_turn_work_dir

    guest, listed = _keys(channel, tmp_path, monkeypatch)
    assert (is_guest_session_key(guest), is_guest_session_key(listed)) == (True, False)
    as_the_channel = {"crew_agent": "", "cwd": str(_toolless_turn_work_dir(guest))}
    assert await guest_allocation_kwargs(guest, TOOLLESS_TURN_AGENT) == as_the_channel
    # A guest's tab on another agent, and a listed sender's tab on this one: neither is a
    # start the channel makes.
    assert await guest_allocation_kwargs(guest, "shop-helper") == {}
    assert await guest_allocation_kwargs(listed, TOOLLESS_TURN_AGENT) == {}


@pytest.mark.parametrize(
    "key, shared",
    [
        ("webex:kirocrew:forum:space:R1", True),
        ("webex:kirocrew:forum:space:R1:gen2", True),
        ("feishu:shop-helper:forum:oc_1", True),
        ("whatsapp:kirocrew:forum:1-2@g.us", True),
        (f"whatsapp:{TOOLLESS_TURN_AGENT}:forum:1-2@g.us:guest", True),
        (f"wecom:{TOOLLESS_TURN_AGENT}:direct:mallory", True),
        ("webex:kirocrew:direct:ann@example.com", False),
        # The channel's own turns carry the operator's full context in these two.
        ("telegram:kirocrew:forum:-100:5", False),
        ("discord:kirocrew:group:9", False),
        ("unified:kirocrew", False),
        ("dashboard:tab", False),
        ("", False),
    ],
)
def test_the_session_key_says_whether_others_read_the_conversation(key, shared):
    from kiro_crew.messaging.dispatch import is_shared_session_key

    assert is_shared_session_key(key) is shared


# ── Generation seed: the guest bucket counts, so /new after a restart never reuses it ──


def _guest_only_generation(sessions, guest_gen: int) -> None:
    """Answer a stored generation for the tool-less bucket only."""

    def max_generation(bucket, *_a, **_kw):
        return guest_gen if TOOLLESS_TURN_AGENT in bucket else 0

    sessions.max_generation = max_generation


def test_weixin_seed_counts_the_guest_bucket(tmp_path, monkeypatch):
    d, _seen = _weixin(tmp_path, monkeypatch, dm_policy="open", allowed=["owner-1"])
    _guest_only_generation(d.sessions, 4)
    assert d._seed_gen("stranger-1") == 4


def test_wecom_seed_counts_the_guest_bucket(monkeypatch):
    d, _seen = _wecom(monkeypatch, allow_all=True, allowed=["alice"])
    _guest_only_generation(d.sessions, 4)
    assert d._seed_gen("mallory") == 4
