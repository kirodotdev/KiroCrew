"""Tests for v1d -- SlackTransport (Slack as the first MessagingTransport).

Focus on the security-critical inbound path (deny-by-default owner-only
authorization + bot-drop) and faithful Tier-1 delegation to the underlying
``SlackClientOps`` client. The transport is additive: no gateway wiring is
exercised here (the real dispatch callback is injected/faked).
"""

from __future__ import annotations

import pytest

# ``enterprise_mod`` is imported as a module, not a symbol: the trusted-bot
# admission rule (and its self-bot-id read) lives in ONE place now, shared by
# this transport and the Socket Mode event gate, so the self-id stub belongs on
# the module that owns the rule.
import kiro_crew.slack.enterprise as enterprise_mod
from kiro_crew.messaging.transport import InboundMessage, MessagingTransport
from kiro_crew.slack.format import SLACK_MSG_LIMIT
from kiro_crew.slack.transport import SlackTransport


class FakeClient:
    """Minimal duck-typed SlackClientOps for the methods the transport uses."""

    def __init__(self) -> None:
        self.posted: list[tuple] = []
        self.dms: list[str] = []
        self.replies: list[dict] = []
        self.ensured: list[str] = []

    async def ensure_channel_team(self, channel):
        self.ensured.append(channel)

    async def post_message(self, channel, text, thread_ts=None, **kw):
        self.posted.append((channel, text, thread_ts))
        return "1700.0001"

    async def open_dm(self, user_id):
        self.dms.append(user_id)
        return f"D-{user_id}"

    async def fetch_thread_replies(self, channel, thread_ts, limit=200, warn_on_pagination=True):
        return self.replies


def _t(**kw) -> SlackTransport:
    return SlackTransport(FakeClient(), **kw)


class TestContract:
    def test_is_messaging_transport(self):
        assert isinstance(_t(), MessagingTransport)

    def test_channel_type(self):
        assert _t().channel_type == "slack"

    def test_capabilities_reflect_slack(self):
        cap = _t().capabilities
        assert cap.streaming and cap.rich_blocks and cap.threads and cap.reactions
        assert cap.max_message_chars == SLACK_MSG_LIMIT

    def test_client_is_exposed(self):
        c = FakeClient()
        assert SlackTransport(c).client is c  # G2


class TestAuthorize:
    def test_deny_by_default_empty_allowlist(self):
        t = _t()  # no allowed_users
        assert t.authorize(InboundMessage("slack", "U_OWNER", "C1", "hi")) is False

    @pytest.mark.parametrize(
        ("user_id", "allowed"),
        [
            pytest.param("U_OWNER", True, id="test_owner_allowed"),
            pytest.param("U_OTHER", False, id="test_non_owner_denied"),
            pytest.param("", False, id="test_empty_user_denied"),
        ],
    )
    def test_authorize_against_owner_allowlist(self, user_id, allowed):
        t = _t(allowed_users={"U_OWNER"})
        assert t.authorize(InboundMessage("slack", user_id, "C1", "hi")) is allowed

    def test_denial_audited_even_with_empty_user(self, monkeypatch):
        # Deny-by-default must be observable: SEL audit fires for ALL denials,
        # including empty/missing user_id (caller falls back to "unknown").
        from unittest.mock import MagicMock

        import kiro_crew.slack.transport as transport_mod

        rec = MagicMock()
        monkeypatch.setattr(transport_mod, "sel", lambda: rec)
        t = _t(allowed_users={"U_OWNER"})

        assert t.authorize(InboundMessage("slack", "", "C1", "hi")) is False
        rec.log_api_access.assert_called_once()
        kwargs = rec.log_api_access.call_args.kwargs
        assert kwargs["caller"] == "unknown"
        assert kwargs["outcome"] == "denied"
        assert kwargs["operation"] == "slack_transport.authorize"

    def test_allowlist_is_frozen_snapshot(self):
        live = {"U_OWNER"}
        t = SlackTransport(FakeClient(), allowed_users=live)
        live.add("U_INTRUDER")  # mutate the source set after construction
        assert t.authorize(InboundMessage("slack", "U_INTRUDER", "C1", "x")) is False


class TestSpoolEgress:
    def test_current_owner_authorizes_original_thread_route(self):
        t = _t(allowed_users={"U_OWNER"})

        assert t.may_send_to("C1", "1700.0", principal="U_OWNER") is True

    @pytest.mark.parametrize("principal", ["", "U_REVOKED"])
    def test_missing_or_revoked_sender_fails_closed(self, principal):
        t = _t(allowed_users={"U_OWNER"})

        assert t.may_send_to("C1", "1700.0", principal=principal) is False


class TestTier1:
    @pytest.mark.asyncio
    async def test_send_message_delegates(self):
        c = FakeClient()
        ts = await SlackTransport(c).send_message("C1", "hello", "1700.0")
        assert ts == "1700.0001"
        assert c.ensured == ["C1"]
        assert c.posted == [("C1", "hello", "1700.0")]

    @pytest.mark.asyncio
    async def test_resolve_conversation_delegates(self):
        c = FakeClient()
        ch = await SlackTransport(c).resolve_conversation("U1")
        assert ch == "D-U1"

    @pytest.mark.asyncio
    async def test_fetch_history_normalizes(self):
        c = FakeClient()
        c.replies = [
            {"user": "U1", "text": "first"},
            {"bot_id": "B1", "text": "from bot"},
        ]
        msgs = await SlackTransport(c).fetch_history("C1", "1700.0")
        assert [(m.user_id, m.text) for m in msgs] == [("U1", "first"), ("B1", "from bot")]
        assert all(m.channel_type == "slack" and m.thread_id == "1700.0" for m in msgs)

    @pytest.mark.asyncio
    async def test_fetch_history_no_thread_is_empty(self):
        assert await _t().fetch_history("C1", None) == []


class TestReceive:
    @pytest.mark.asyncio
    async def test_authorized_message_dispatched(self):
        seen: list[InboundMessage] = []

        async def dispatch(m):
            seen.append(m)

        t = SlackTransport(FakeClient(), allowed_users={"U_OWNER"}, dispatch=dispatch)
        await t.receive({"event": {"user": "U_OWNER", "channel": "C1", "text": "hi", "ts": "9.9"}})
        assert len(seen) == 1
        assert seen[0].user_id == "U_OWNER" and seen[0].thread_id == "9.9"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "event",
        [
            pytest.param(
                {"bot_id": "B1", "channel": "C1", "text": "spam"}, id="test_bot_message_dropped"
            ),
            pytest.param(
                {"user": "U_OTHER", "channel": "C1", "text": "hi"},
                id="test_unauthorized_user_dropped",
            ),
        ],
    )
    async def test_message_dropped(self, event):
        seen = []

        async def dispatch(m):
            seen.append(m)

        t = SlackTransport(FakeClient(), allowed_users={"U_OWNER"}, dispatch=dispatch)
        await t.receive({"event": event})
        assert seen == []

    @pytest.mark.asyncio
    async def test_no_dispatch_is_safe(self):
        t = SlackTransport(FakeClient(), allowed_users={"U_OWNER"})  # dispatch=None
        verdicts: list[tuple[str, bool]] = []
        real_authorize = t.authorize

        def spy(msg):
            verdict = real_authorize(msg)
            verdicts.append((msg.user_id, verdict))
            return verdict

        t.authorize = spy
        # An authorized message reaches the dispatch step, which is skipped without raising.
        await t.receive({"event": {"user": "U_OWNER", "channel": "C1", "text": "hi"}})
        assert verdicts == [("U_OWNER", True)]


class TestReceiveTrustedBots:
    """The trusted_bot_ids second allow-list, mirroring the events.py gate."""

    @staticmethod
    def _collector():
        seen: list[InboundMessage] = []

        async def dispatch(m):
            seen.append(m)

        return seen, dispatch

    @pytest.mark.asyncio
    async def test_trusted_bot_admitted(self, monkeypatch):
        monkeypatch.setattr(enterprise_mod, "validated_self_slack_bot_id", lambda: "B_SELF")
        seen, dispatch = self._collector()
        t = SlackTransport(
            FakeClient(),
            allowed_users={"U_OWNER"},
            trusted_bot_ids={"B_PEER"},
            dispatch=dispatch,
        )
        # A trusted bot's message commonly carries subtype == "bot_message";
        # the trust decision must run first so the subtype gate does not eat it.
        await t.receive(
            {
                "event": {
                    "bot_id": "B_PEER",
                    "subtype": "bot_message",
                    "channel": "C1",
                    "text": "ping",
                    "ts": "1.1",
                }
            }
        )
        assert len(seen) == 1
        # The bot_id stands in as the sender id, as on the events.py path.
        assert seen[0].user_id == "B_PEER"

    @pytest.mark.asyncio
    async def test_untrusted_bot_still_dropped(self, monkeypatch):
        monkeypatch.setattr(enterprise_mod, "validated_self_slack_bot_id", lambda: "B_SELF")
        seen, dispatch = self._collector()
        t = SlackTransport(
            FakeClient(),
            allowed_users={"U_OWNER"},
            trusted_bot_ids={"B_PEER"},
            dispatch=dispatch,
        )
        await t.receive({"event": {"bot_id": "B_EVIL", "channel": "C1", "text": "spam"}})
        assert seen == []

    @pytest.mark.asyncio
    async def test_untrusted_bot_denial_is_audited(self, monkeypatch):
        from unittest.mock import MagicMock

        import kiro_crew.slack.transport as transport_mod

        monkeypatch.setattr(enterprise_mod, "validated_self_slack_bot_id", lambda: "B_SELF")
        rec = MagicMock()
        monkeypatch.setattr(transport_mod, "sel", lambda: rec)
        t = SlackTransport(FakeClient(), trusted_bot_ids={"B_PEER"})
        await t.receive({"event": {"bot_id": "B_EVIL", "channel": "C1", "text": "spam"}})
        kwargs = rec.log_api_access.call_args.kwargs
        assert kwargs["caller"] == "B_EVIL"
        assert kwargs["outcome"] == "denied"
        assert kwargs["operation"] == "slack_transport.receive"
        assert kwargs["error"] == "untrusted_bot"

    @pytest.mark.asyncio
    async def test_trusted_admission_is_audited(self, monkeypatch):
        from unittest.mock import MagicMock

        import kiro_crew.slack.transport as transport_mod

        monkeypatch.setattr(enterprise_mod, "validated_self_slack_bot_id", lambda: "B_SELF")
        rec = MagicMock()
        monkeypatch.setattr(transport_mod, "sel", lambda: rec)
        seen, dispatch = self._collector()
        t = SlackTransport(FakeClient(), trusted_bot_ids={"B_PEER"}, dispatch=dispatch)
        await t.receive({"event": {"bot_id": "B_PEER", "channel": "C1", "text": "ping"}})
        assert len(seen) == 1
        kwargs = rec.log_api_access.call_args.kwargs
        assert kwargs["outcome"] == "allowed"
        assert kwargs["resources"] == "trusted_bot"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("self_id", "bot_id"),
        [
            pytest.param("B_SELF", "B_SELF", id="test_own_bot_never_trusted_even_when_listed"),
            pytest.param("", "B_PEER", id="test_unverified_self_id_fails_closed"),
        ],
    )
    async def test_listed_bot_refused(self, monkeypatch, self_id, bot_id):
        monkeypatch.setattr(enterprise_mod, "validated_self_slack_bot_id", lambda: self_id)
        seen, dispatch = self._collector()
        t = SlackTransport(FakeClient(), trusted_bot_ids={bot_id}, dispatch=dispatch)
        await t.receive({"event": {"bot_id": bot_id, "channel": "C1", "text": "ping"}})
        assert seen == []

    @pytest.mark.asyncio
    async def test_trusted_set_is_frozen_snapshot(self, monkeypatch):
        monkeypatch.setattr(enterprise_mod, "validated_self_slack_bot_id", lambda: "B_SELF")
        seen, dispatch = self._collector()
        live = {"B_PEER"}
        t = SlackTransport(FakeClient(), trusted_bot_ids=live, dispatch=dispatch)
        live.add("B_INTRUDER")  # mutate the source set after construction
        await t.receive({"event": {"bot_id": "B_INTRUDER", "channel": "C1", "text": "x"}})
        assert seen == []
