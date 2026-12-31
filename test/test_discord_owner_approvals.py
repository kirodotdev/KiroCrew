"""Discord's approvals, grants and inbound ties belong to the channel owner.

The owner is ``discord.owner_id`` while it is allow-listed, else the only allowed
user id (``messaging.commands.is_channel_owner``). Another allow-listed sender
runs their own turns, but their Approve press reads as a Deny, their turn gets no
approval prompt and no auto-approve grant, and a dashboard tie to their DM or to a
shared thread is outbound only. Telegram and Teams resume use the same owner.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from discord_helpers import FakeProvider, _dispatcher, _inbound, _prime_live

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, AcpEvent
from kiro_crew.discord import session_resume as discord_session_resume
from kiro_crew.discord.client import DiscordInteraction
from kiro_crew.discord.renderer import DiscordApprovalDecider
from kiro_crew.discord.transport import DiscordTransport
from kiro_crew.messaging.session_resume import InboundResolution, RoutingDecision
from kiro_crew.teams import session_resume as teams_session_resume
from kiro_crew.telegram import session_resume as telegram_session_resume

OWNER = "111"
GUEST = "222"
THREAD = "t1"


def _recording_sel(denied: list[dict[str, Any]]) -> Any:
    """A ``sel`` stand-in that records each denied audit and forwards to the real one."""
    from kiro_crew.sel import sel

    class _Recording:
        def __getattr__(self, name: str) -> Any:
            return getattr(sel(), name)

        def log_api_access(self, **kwargs: Any) -> Any:
            if kwargs.get("outcome") == "denied":
                denied.append(kwargs)
            return sel().log_api_access(**kwargs)

    return _Recording


def _owned_dispatcher(**kw: Any) -> Any:
    """Two allowed users, the first named the owner in the live config."""
    d, cli, sess = _dispatcher({OWNER, GUEST}, **kw)
    d.cfg.discord.owner_id = OWNER
    _prime_live(d.cfg)
    # What the config watcher's reload hands the dispatcher.
    d.reconfigure(
        SimpleNamespace(
            allowed_user_ids=[OWNER, GUEST],
            allowed_thread_ids=sorted(kw.get("allowed_threads") or ()),
            owner_id=OWNER,
        )
    )
    return d, cli, sess


def _itx(custom_id: str, user: str, channel: str, guild: str = "") -> DiscordInteraction:
    return DiscordInteraction(
        interaction_id="i1",
        interaction_token="tok",
        channel_id=channel,
        user_id=user,
        message_id="m1",
        custom_id=custom_id,
        label="",
        guild_id=guild,
    )


async def _press_approve(d: Any, key: str, user: str, channel: str, guild: str = "") -> bool:
    """Press Approve on the prompt waiting under *key*; the verdict it resolved."""
    fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    DiscordApprovalDecider._REGISTRY[key] = fut
    nonce = DiscordApprovalDecider.register_nonce(key)
    try:
        await d.on_interaction(_itx(f"a:r1:{nonce}:1", user, channel, guild))
        assert fut.done(), "the press must resolve the waiting prompt"
        return fut.result()
    finally:
        DiscordApprovalDecider._REGISTRY.pop(key, None)
        DiscordApprovalDecider._NONCES.pop(key, None)


class TestOnlyTheOwnerApproves:
    @pytest.mark.asyncio
    async def test_a_guest_approve_in_a_shared_thread_is_a_deny(self) -> None:
        d, cli, _ = _owned_dispatcher(allowed_threads={THREAD})
        cli.thread_channels.add(THREAD)
        key = DiscordApprovalDecider.key(d._session_key(OWNER, THREAD), "r1")
        assert await _press_approve(d, key, GUEST, THREAD, guild="g1") is False

    @pytest.mark.asyncio
    async def test_a_guest_approve_on_the_owners_tied_chat_is_a_deny(self, monkeypatch) -> None:
        d, cli, _ = _owned_dispatcher(allowed_threads={THREAD})
        cli.thread_channels.add(THREAD)
        monkeypatch.setattr(
            d._session_resume,
            "resumed_session",
            lambda channel_id: "dashboard:owner-chat" if channel_id == THREAD else None,
        )
        key = DiscordApprovalDecider.key("dashboard:owner-chat", "r1")
        assert await _press_approve(d, key, GUEST, THREAD, guild="g1") is False

    @pytest.mark.asyncio
    async def test_the_owner_approve_still_approves(self) -> None:
        d, cli, _ = _owned_dispatcher(allowed_threads={THREAD})
        cli.thread_channels.add(THREAD)
        key = DiscordApprovalDecider.key(d._session_key(OWNER, THREAD), "r1")
        assert await _press_approve(d, key, OWNER, THREAD, guild="g1") is True

    @pytest.mark.asyncio
    async def test_two_allowed_users_and_no_owner_setting_name_nobody(self) -> None:
        d, cli, _ = _dispatcher({OWNER, GUEST})
        key = DiscordApprovalDecider.key(d._session_key(OWNER), "r1")
        assert await _press_approve(d, key, OWNER, "c1") is False


class TestTheGrantsAreTheOwners:
    """With YOLO on and ``interactive``, only the owner's tool call is auto-approved;
    a guest's turn gets no prompt and its tool call is denied at once."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("sender", "expected", "prompted"),
        [(OWNER, "approve", False), (GUEST, "reject", False)],
    )
    async def test_yolo_approves_only_the_owners_tool_calls(
        self, monkeypatch, sender: str, expected: str, prompted: bool
    ) -> None:
        from kiro_crew.safety_override import safety_override

        answered: list[str] = []
        asked: list[str] = []

        async def _stream(self: Any, message: str) -> Any:
            yield AcpEvent(
                kind=EVENT_PERMISSION_REQUEST,
                request_id="r1",
                title="Run a tool",
                options=[{"optionId": "allow", "name": "Allow"}],
            )
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

        async def _approve(self: Any, request_id: Any) -> None:
            answered.append("approve")

        async def _reject(self: Any, request_id: Any) -> None:
            answered.append("reject")

        async def _buttons(self: Any, event: Any) -> bool:
            asked.append(event.request_id)
            return True  # a prompt that reached anyone would approve

        monkeypatch.setattr(FakeProvider, "stream", _stream)
        monkeypatch.setattr(FakeProvider, "approve_tool", _approve)
        monkeypatch.setattr(FakeProvider, "reject_tool", _reject)
        monkeypatch.setattr(DiscordApprovalDecider, "__call__", _buttons)
        assert safety_override().activate("dashboard").active
        d, _cli, _sess = _owned_dispatcher()
        d.approval_mode = "interactive"

        await d.handle_message(_inbound("run it", user_id=sender, conversation_id=f"dm-{sender}"))

        assert answered == [expected]
        assert bool(asked) is prompted


def _transport(owner_id: str = OWNER, pairing: dict[str, str] | None = None) -> DiscordTransport:
    paired = dict(pairing or {})
    client = SimpleNamespace(cached_dm_recipient=paired.get)
    return DiscordTransport(
        client,  # type: ignore[arg-type]
        allowed_user_ids=[OWNER, GUEST],
        allowed_thread_ids=[THREAD],
        owner_id=owner_id,
    )


class TestOnlyTheOwnersDmTiesInbound:
    def test_the_owners_own_dm_resumes(self) -> None:
        t = _transport(pairing={"dm-owner": OWNER, "dm-guest": GUEST})
        assert t.may_resume_from("dm-owner") is True

    def test_a_guests_dm_is_outbound_only(self) -> None:
        t = _transport(pairing={"dm-owner": OWNER, "dm-guest": GUEST})
        assert t.may_resume_from("dm-guest") is False

    def test_a_shared_thread_is_outbound_only(self) -> None:
        # ``resolve_configured_target("thread:t1")`` answers ``(t1, None)``.
        t = _transport(pairing={"dm-owner": OWNER})
        assert t.may_resume_from(THREAD) is False
        assert t.may_resume_from("dm-owner", THREAD) is False

    def test_no_owner_ties_nothing_inbound(self) -> None:
        t = _transport(owner_id="", pairing={"dm-owner": OWNER})
        assert t.may_resume_from("dm-owner") is False


class TestOnlyTheOwnerSteersARunningTurn:
    """The running turn may be the owner's, with the owner's grants: a shared thread's,
    or a DM session's driven from a dashboard tab bound to it. Another sender's
    mid-turn message, an explicit ``!steer`` included, is queued as their own turn,
    never steered into it."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("text", "queue_mode"),
        [
            pytest.param("delete the release branch", "steer", id="plain"),
            pytest.param("!steer delete the release branch", "queue", id="bang_steer"),
        ],
    )
    @pytest.mark.parametrize(
        ("sender", "thread", "steers"),
        [
            pytest.param(OWNER, THREAD, True, id="owner_in_thread"),
            pytest.param(GUEST, THREAD, False, id="non_owner_in_thread"),
            pytest.param(OWNER, None, True, id="owner_in_dm"),
            pytest.param(GUEST, None, False, id="non_owner_in_dm"),
        ],
    )
    async def test_only_the_owner_steers_a_running_turn(
        self, sender: str, thread: str | None, steers: bool, text: str, queue_mode: str
    ) -> None:
        from unittest.mock import AsyncMock

        d, cli, sess = _owned_dispatcher(allowed_threads={THREAD})
        cli.thread_channels.add(THREAD)
        d.cfg.messaging.queue_mode = queue_mode
        _prime_live(d.cfg)
        d._drain_queue = AsyncMock()  # type: ignore[method-assign]
        sess._busy = True

        await d.handle_message(
            _inbound(
                text, user_id=sender, conversation_id=thread or f"dm-{sender}", thread_id=thread
            )
        )

        words = "delete the release branch"
        assert sess._gp.steered == ([words] if steers else [])
        assert [t for _ts, t, _kw in sess.queued] == ([] if steers else [words])


class TestATiedConversationRunsOnlyTheOwner:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("bound", [True, False])
    async def test_a_guest_in_a_tied_thread_is_refused(self, monkeypatch, bound: bool) -> None:

        d, _cli, _ = _owned_dispatcher(allowed_threads={THREAD})
        resume = d._session_resume
        denied: list[dict[str, Any]] = []
        monkeypatch.setattr(discord_session_resume, "sel", _recording_sel(denied))
        monkeypatch.setattr(
            resume._binder,
            "resolve_inbound",
            lambda link: InboundResolution(
                key="dashboard:owner-chat" if bound else None, ambiguous=False
            ),
        )

        async def _route(*_a: Any) -> RoutingDecision:
            return RoutingDecision(resumed_key="dashboard:owner-chat")

        monkeypatch.setattr(resume._binder, "route", _route)

        from kiro_crew.discord.session_resume import _ROUTE_OWNER_REFUSAL

        guest = await resume.route(THREAD, GUEST)
        assert guest.resumed_key is None
        assert guest.refusal == _ROUTE_OWNER_REFUSAL
        expected = [
            {
                "caller": GUEST,
                "operation": "discord.session_resume_route",
                "outcome": "denied",
                "source": "discord",
            }
        ]
        assert denied == expected
        owner = await resume.route(THREAD, OWNER)
        assert owner.resumed_key == "dashboard:owner-chat"
        assert denied == expected

    @pytest.mark.asyncio
    async def test_a_guest_gets_no_notice_from_a_detached_record(self, monkeypatch) -> None:
        """No live binding, but the binder would describe a stored one by title."""
        d, _cli, _ = _owned_dispatcher(allowed_threads={THREAD})
        resume = d._session_resume

        async def _route(*_a: Any) -> RoutingDecision:
            return RoutingDecision(refusal="the session 'Launch plan' was unlinked")

        monkeypatch.setattr(resume._binder, "route", _route)

        from kiro_crew.discord.session_resume import _ROUTE_OWNER_REFUSAL

        decision = await resume.route(THREAD, GUEST)
        assert decision.refusal == _ROUTE_OWNER_REFUSAL

    @pytest.mark.asyncio
    async def test_a_guest_with_no_tie_runs_natively(self) -> None:
        d, _cli, _ = _owned_dispatcher(allowed_threads={THREAD})
        decision = await d._session_resume.route(THREAD, GUEST)
        assert decision.refusal is None and decision.resumed_key is None


class TestResumeUsesTheApprovalOwner:
    """``/session`` and ``/sessions`` follow the owner setting, as approvals do."""

    def test_telegram_follows_owner_user_id(self) -> None:
        from kiro_crew.telegram.session_resume import TelegramSessionResume

        resume = TelegramSessionResume(None, None, {1, 2}, owner_user_id=2)  # type: ignore[arg-type]
        assert resume.is_owner(2, 2, "private")
        assert not resume.is_owner(1, 1, "private")
        # The private-chat check stays.
        assert not resume.is_owner(2, -100, "supergroup")
        resume.reconfigure({1, 2}, 0)
        assert not resume.is_owner(2, 2, "private"), "two users and no owner name nobody"
        resume.reconfigure({1}, 3)
        assert not resume.is_owner(1, 1, "private"), "a named owner off the list is nobody"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bound", [True, False])
    @pytest.mark.parametrize("identities", [("", "a@x.com"), ("",)])
    async def test_a_teams_binding_stops_when_its_sender_stops_being_the_owner(
        self, monkeypatch, bound: bool, identities: tuple[str, ...]
    ) -> None:
        from kiro_crew.teams.session_resume import TeamsSessionResume

        denied: list[dict[str, Any]] = []
        monkeypatch.setattr(teams_session_resume, "sel", _recording_sel(denied))

        resume = TeamsSessionResume(
            None, None, {"a@x.com", "b@x.com"}, owner_id="a@x.com"  # type: ignore[arg-type]
        )
        monkeypatch.setattr(
            resume._binder,
            "resolve_inbound",
            lambda link: InboundResolution(
                key="dashboard:owner-chat" if bound else None, ambiguous=False
            ),
        )

        async def _route(*_a: Any) -> RoutingDecision:
            return RoutingDecision(resumed_key="dashboard:owner-chat")

        monkeypatch.setattr(resume._binder, "route", _route)

        assert (await resume.route("conv-a", ("a@x.com",))).resumed_key == "dashboard:owner-chat"
        assert denied == []
        resume.reconfigure({"a@x.com", "b@x.com"}, "b@x.com")
        moved = await resume.route("conv-a", identities)
        assert moved.resumed_key is None and moved.refusal is not None
        assert denied == [
            {
                "caller": "a@x.com" if len(identities) > 1 else "unknown",
                "operation": "teams.session_resume_route",
                "outcome": "denied",
                "source": "teams",
            }
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bound", [True, False])
    async def test_a_telegram_route_refusal_is_audited(self, monkeypatch, bound: bool) -> None:
        resume = telegram_session_resume.TelegramSessionResume(
            None, None, {1, 2}, owner_user_id=2  # type: ignore[arg-type]
        )
        denied: list[dict[str, Any]] = []
        monkeypatch.setattr(telegram_session_resume, "sel", _recording_sel(denied))
        monkeypatch.setattr(
            resume._binder,
            "resolve_inbound",
            lambda link: InboundResolution(
                key="dashboard:owner-chat" if bound else None, ambiguous=False
            ),
        )

        async def _route(*_a: Any) -> RoutingDecision:
            return RoutingDecision(resumed_key="dashboard:owner-chat")

        monkeypatch.setattr(resume._binder, "route", _route)
        assert (await resume.route(2, 2, "private", None)).resumed_key == "dashboard:owner-chat"
        assert denied == []
        guest = await resume.route(1, 1, "private", None)
        assert guest.refusal == telegram_session_resume._ROUTE_OWNER_REFUSAL
        assert guest.resumed_key is None
        assert denied == [
            {
                "caller": "1",
                "operation": "telegram.session_resume_route",
                "outcome": "denied",
                "source": "telegram",
            }
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("read", ["list_sessions", "has_log", "recent"])
    @pytest.mark.parametrize("remove_owner", [False, True])
    async def test_teams_rechecks_owner_after_history_reads(
        self, monkeypatch, read: str, remove_owner: bool
    ) -> None:
        from test_teams_sessions import (
            _OWNER,
            _Client,
            _ConversationLog,
            _dispatcher,
            _inbound,
            _press,
            _rows,
            _Sessions,
        )

        client, sessions = _Client(), _Sessions()
        log = _ConversationLog(
            _rows("Launch plan"),
            {"dashboard:chat-1": [{"role": "assistant", "content": "prior work"}]},
        )
        allowed = {_OWNER, "other@example.com"}
        dispatcher = _dispatcher(sessions, client, log, allowed=allowed)
        resume = dispatcher._session_resume
        resume.reconfigure(allowed, _OWNER)
        if read != "list_sessions":
            await dispatcher.handle_message(_inbound("/sessions"))
        real_read = getattr(log, read)

        def reassign(*args, **kwargs):
            if remove_owner:
                resume.reconfigure({"other@example.com"}, _OWNER)
            else:
                resume.reconfigure(allowed, "other@example.com")
            return real_read(*args, **kwargs)

        monkeypatch.setattr(log, read, reassign)
        if read == "list_sessions":
            await dispatcher.handle_message(_inbound("/sessions"))
            assert client.cards == []
            assert len(resume.pickers) == 0
        else:
            await dispatcher.handle_message(_inbound("", value=_press(client.cards[0], 0)))
        assert not resume.is_owner(_OWNER), "the history read must revoke ownership"
        if read == "recent":
            assert resume.resumed_session("CONV") == "dashboard:chat-1"
        else:
            assert sessions.mirror_links == {}
            assert sessions.inbound_keys == set()
        assert not any("prior work" in text for text in client.sent)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("read", ["list_sessions_indexed", "has_log"])
    async def test_telegram_rechecks_owner_after_history_reads(
        self, tmp_path, monkeypatch, read: str
    ) -> None:
        from telegram_sessions_helpers import _callback, _dispatcher, _picker_button

        dispatcher, client, sessions, log = _dispatcher(tmp_path, allowed={7, 8})
        resume = dispatcher._session_resume
        resume.reconfigure({7, 8}, 7)
        if read == "has_log":
            await resume.show_picker(client, 7, 7, "private", None)
            data, message_id = _picker_button(client)
        real_read = getattr(log, read)

        def reassign(*args, **kwargs):
            resume.reconfigure({7, 8}, 8)
            return real_read(*args, **kwargs)

        monkeypatch.setattr(log, read, reassign)
        if read == "has_log":
            await resume.choose(client, _callback(data, message_id=message_id))
        else:
            await resume.show_picker(client, 7, 7, "private", None)
            assert all(markup is None for _, markup in client.sent)
            assert len(resume.pickers) == 0
        assert not resume.is_owner(7, 7, "private"), "the history read must reassign the owner"
        assert sessions.mirror_links == {}
        assert resume.resumed_session(7, None) is None
        assert not any("prior work" in text for text, _ in client.sent)

    def test_teams_owner_must_remain_allow_listed(self) -> None:
        from kiro_crew.teams.session_resume import TeamsSessionResume

        resume = TeamsSessionResume(
            None, None, {"a@x.com", "b@x.com"}, owner_id="a@x.com"  # type: ignore[arg-type]
        )
        assert resume.is_owner("a@x.com")
        assert resume.is_owner(" A@X.COM ")
        resume.reconfigure({"b@x.com"}, "a@x.com")
        assert not resume.is_owner("a@x.com")
        resume.reconfigure({"aad-b"}, "b@x.com")
        assert resume.is_owner("aad-b", "b@x.com")

    def test_teams_follows_owner_id_on_either_form(self) -> None:
        from kiro_crew.teams.session_resume import TeamsSessionResume

        resume = TeamsSessionResume(
            None, None, {"a@x.com", "b@x.com"}, owner_id="B@x.com"  # type: ignore[arg-type]
        )
        assert resume.is_owner("b@x.com")
        assert not resume.is_owner("a@x.com")
        # The owner named by UPN, the sender authorized on the AAD object id.
        resume.reconfigure({"aad-b"}, "b@x.com")
        assert resume.is_owner("aad-b", "b@x.com")
        resume.reconfigure({"a@x.com", "b@x.com"}, "")
        assert not resume.is_owner("a@x.com")
