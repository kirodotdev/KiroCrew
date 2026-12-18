""" "Always use conductor mode" opens a new Slack thread as a Conductor thread.

With ``slack.conductor_mode`` on, the first message of a new thread that would have
started a normal chat starts a Conductor thread instead, as ``!conductor <message>``
sent there does (``conductor_thread.start_by_default``). Everywhere ``!conductor``
would be refused, and in a thread that already has a chat, the message starts or
keeps its normal chat.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import test_slack_channel_handler as _channel
from test_slack_channel_handler import (
    A_TS,
    B_TS,
    CHAN,
    STRANGER,
    _posts,
    _run,
    _TeamSlack,
    _user_rows,
)
from test_slack_thread_bot_switch import _OWNER

from kiro_crew.slack import channel_handler as ch
from kiro_crew.slack import conductor_thread as ct
from kiro_crew.slack import features
from kiro_crew.slack import handler as _handler
from kiro_crew.slack.code_channels import client as cc_client
from kiro_crew.slack.code_channels.models import ChannelInfo

# Assignment exposes the shared fixtures without redefining imported names.
ds = _channel.ds
conductor_on = _channel.conductor_on
run_chat = _channel.run_chat
bots = _channel.bots
audit = _channel.audit
_store = _channel._store

DM = "D0OWNERDM01"
REPLY_TS = "1700000100.000200"


@pytest.fixture()
def always(conductor_on):
    """ "Always use conductor mode" on, beside the Conductor-thread switch."""
    conductor_on.slack.conductor_mode = True
    return conductor_on


def _conductor_of(ts, channel=CHAN):
    return ct.binding_for(channel, ts)


def _normal_turns(sessions):
    """The session keys a normal chat's turn was acquired for."""
    return [session_key for session_key, _kwargs in sessions.calls]


class TestANewThread:
    def test_the_owners_first_message_opens_a_conductor_thread_with_it_as_the_goal(
        self, ds, run_chat, always
    ):
        slack, sessions = _run(("plan the launch", None, A_TS), slack=_TeamSlack())
        binding = _conductor_of(A_TS)
        assert binding is not None and not binding.channel_wide and binding.opener == ""
        slot = ds._slots[binding.session_key]
        assert ds.get_linked_slot(A_TS) is slot
        assert (ct.STARTED_TEXT, A_TS) in _posts(slack)
        assert _user_rows(slot) == ["plan the launch"]
        assert run_chat.await_args.args[1:3] == (slot, "plan the launch")
        assert _normal_turns(sessions) == []

    def test_in_an_org_shared_public_channel_it_opens_one_that_may_dispatch(
        self, ds, run_chat, always, monkeypatch
    ):
        """A public channel shared only between workspaces of one Enterprise org, with
        public Conductor threads on: the first message starts a Conductor thread, and
        the dispatch exemption's channel clause admits it."""
        from kiro_crew.dashboard.session_control_parts import code_channel_exemption as cce
        from kiro_crew.slack.code_channels import audience
        from kiro_crew.slack.code_channels.store import ROOM_PUBLIC

        raw = {
            "is_private": False,
            "is_shared": True,
            "is_org_shared": True,
            "is_ext_shared": False,
            "is_pending_ext_shared": False,
            "is_archived": False,
            "is_mpim": False,
        }

        async def info(channel):
            return cc_client.parse_channel_info(channel, raw)

        fake = SimpleNamespace(channel_info=info)
        monkeypatch.setattr(
            cc_client.CodeChannelsClient, "from_slack", classmethod(lambda c, s: fake)
        )
        always.slack.thread_conductor_public_channels = True
        audience.clear()
        try:
            _run(("plan the launch", None, A_TS), slack=_TeamSlack())
            binding = _conductor_of(A_TS)
            assert binding is not None and binding.room == ROOM_PUBLIC
            assert cce._channel_state_refusal(binding) == ""
        finally:
            audience.clear()

    def test_two_new_threads_get_a_conductor_each(self, ds, run_chat, always):
        _run(("goal one", None, A_TS), ("goal two", None, B_TS), slack=_TeamSlack())
        first, second = _conductor_of(A_TS), _conductor_of(B_TS)
        assert first is not None and second is not None
        assert first.session_key != second.session_key
        assert _user_rows(ds._slots[first.session_key]) == ["goal one"]
        assert _user_rows(ds._slots[second.session_key]) == ["goal two"]

    def test_a_reply_goes_to_the_threads_conductor(self, ds, run_chat, always):
        _run(("goal one", None, A_TS), ("and more", A_TS, REPLY_TS), slack=_TeamSlack())
        slot = ds._slots[_conductor_of(A_TS).session_key]
        assert _user_rows(slot) == ["goal one", "and more"]

    def test_a_first_mention_inside_a_thread_with_no_chat_opens_one_there(
        self, ds, run_chat, always
    ):
        """As ``!conductor`` sent in that thread: the thread, not the reply, is bound."""
        _run(("<@U0BOT00001> take this on", A_TS, REPLY_TS), slack=_TeamSlack())
        binding = _conductor_of(A_TS)
        assert binding is not None and _conductor_of(REPLY_TS) is None
        assert _user_rows(ds._slots[binding.session_key]) == ["take this on"]

    def test_a_confirmed_shared_users_thread_records_them_as_its_opener(
        self, ds, run_chat, always, monkeypatch
    ):
        monkeypatch.setattr(_handler, "is_shared_listed", lambda user: user == STRANGER)
        monkeypatch.setattr(_handler, "is_shared_user", lambda user: user == STRANGER)
        _run(("plan the launch", None, A_TS, STRANGER), slack=_TeamSlack())
        binding = _conductor_of(A_TS)
        assert binding is not None and binding.opener == STRANGER

    def test_the_owners_dm_thread_opens_one_too(self, ds, run_chat, always):
        """``!conductor`` works in a thread of the owner's DM with the app."""

        async def _dm():
            await _channel._send(slack, sessions, "plan the launch", channel=DM, msg_ts=A_TS)

        slack, sessions = _TeamSlack(), _channel._Sessions()
        asyncio.run(_dm())
        assert _conductor_of(A_TS, DM) is not None and _normal_turns(sessions) == []

    def test_a_voice_memo_keeps_its_spoken_answer(self, ds, run_chat, always):
        """The goal's turn carries the voice flag a normal chat's first turn would."""
        from kiro_crew.slack import transport_dispatch

        asyncio.run(
            transport_dispatch.handle_message_transport(
                slack=_TeamSlack(),
                sessions=_channel._Sessions(),
                channel=CHAN,
                text="plan the launch",
                thread_ts=None,
                msg_ts=A_TS,
                user_id=_OWNER,
                context_builder=None,
                conversation_log=None,
                had_voice_input=True,
            )
        )
        assert _conductor_of(A_TS) is not None
        assert run_chat.await_args.kwargs["_slack_voice"][1:] == (_OWNER, True)

    def test_the_native_path_asks_the_same_step(self, ds, run_chat, always):
        """A review-mode channel and ``messaging.use_transport`` off run ``handle_message``."""
        slack, sessions = _TeamSlack(), _channel._Sessions()
        asyncio.run(
            _handler.handle_message(slack, sessions, CHAN, "plan the launch", None, A_TS, _OWNER)
        )
        binding = _conductor_of(A_TS)
        assert binding is not None
        assert _user_rows(ds._slots[binding.session_key]) == ["plan the launch"]
        assert _normal_turns(sessions) == []


def _starts_a_normal_chat(*messages, slack=None, sessions=None):
    """Send *messages*; assert none opened a Conductor thread and a normal chat ran."""
    slack, sessions = _run(*messages, slack=slack or _TeamSlack(), sessions=sessions)
    for _text, thread_ts, msg_ts, *_user in messages:
        assert _conductor_of(thread_ts or msg_ts) is None
    assert ct.STARTED_TEXT not in [text for text, _ in _posts(slack)]
    assert _normal_turns(sessions), "no normal chat ran"
    return slack, sessions


class TestItStaysANormalChat:
    """Wherever ``!conductor`` would be refused, and in a thread that has a chat."""

    def test_with_the_switch_off_or_never_chosen(self, ds, run_chat, conductor_on):
        for value in (False, None):
            conductor_on.slack.conductor_mode = value
            _starts_a_normal_chat(("plan the launch", None, A_TS))

    def test_the_earlier_code_channel_key_opens_no_thread(self, ds, run_chat, conductor_on):
        """An install that only updates: its code-channel choice never reaches a thread."""
        conductor_on.slack.code_channel_defaults = SimpleNamespace(conductor_mode=True)
        assert features.code_channel_defaults(conductor_on).conductor_mode is True
        _starts_a_normal_chat(("plan the launch", None, A_TS))

    def test_with_conductor_threads_off(self, ds, run_chat, always):
        always.slack.thread_conductor = False
        _starts_a_normal_chat(("plan the launch", None, A_TS))

    def test_where_conductor_mode_is_not_offered(self, ds, run_chat, always, monkeypatch):
        monkeypatch.setattr(features, "conductor_mode_offered", lambda: False)
        _starts_a_normal_chat(("plan the launch", None, A_TS))

    def test_while_config_local_json_cannot_be_read(self, ds, run_chat, always, monkeypatch):
        from kiro_crew.dashboard import slack_code_settings

        monkeypatch.setattr(slack_code_settings, "conductor_overlay_unreadable", lambda: True)
        _starts_a_normal_chat(("plan the launch", None, A_TS))

    def test_for_a_sender_who_could_not_run_the_command(self, ds, run_chat, always):
        """Neither the owner nor a shared user: today's chat, and no denied row for them."""
        _starts_a_normal_chat(("plan the launch", None, A_TS, STRANGER))

    def test_for_a_listed_shared_user_slack_does_not_confirm(
        self, ds, run_chat, always, monkeypatch
    ):
        monkeypatch.setattr(_handler, "is_shared_listed", lambda user: user == STRANGER)
        monkeypatch.setattr(_handler, "is_shared_user", lambda user: False)
        _starts_a_normal_chat(("plan the launch", None, A_TS, STRANGER))

    def test_in_a_public_channel_until_its_flag_is_on(self, ds, run_chat, always, monkeypatch):
        async def info(channel):
            return ChannelInfo(
                channel_id=channel,
                is_code_channel=False,
                is_private=False,
                shared=False,
                archived=False,
                mpim=False,
            )

        fake = SimpleNamespace(channel_info=info)
        monkeypatch.setattr(
            cc_client.CodeChannelsClient, "from_slack", classmethod(lambda c, s: fake)
        )
        _starts_a_normal_chat(("plan the launch", None, A_TS))
        always.slack.thread_conductor_public_channels = True
        _run(("plan the launch", None, B_TS), slack=_TeamSlack())
        assert _conductor_of(B_TS) is not None

    def test_a_refused_start_leaves_no_denied_row(self, ds, run_chat, always, audit):
        always.slack.thread_conductor_public_channels = False
        from kiro_crew.slack.code_channels.store import Binding, store

        # A code channel: ``!conductor`` is refused there.
        store().put_binding(
            Binding(channel_id=CHAN, team_id=_channel.TEAM, session_key="chat-code", anchor_ts="1")
        )
        _starts_a_normal_chat(("plan the launch", None, A_TS))
        denied = [
            call
            for call in audit.log_api_access.call_args_list
            if call.kwargs.get("operation") == ct.OPERATION
        ]
        assert denied == []

    def test_a_reply_in_a_thread_that_has_a_chat(self, ds, run_chat, always):
        sessions = _channel._Sessions()
        sessions.linked_owner = f"slack:{A_TS}"  # the thread's own session
        _starts_a_normal_chat(("and one more thing", A_TS, REPLY_TS), sessions=sessions)

    def test_for_a_message_with_a_file_that_is_not_a_picture(self, ds, run_chat, always):
        """The Conductor's session keeps only pictures; the normal chat reads the file."""
        from kiro_crew.slack import linked_thread_images

        try:
            linked_thread_images.set_inbound_files(["/tmp/kc-in/report.pdf"])
            _starts_a_normal_chat(("summarise this", None, A_TS))
            linked_thread_images.set_inbound_files(["/tmp/kc-in/shot.png"])
            _run(("look at this", None, B_TS), slack=_TeamSlack())
            assert _conductor_of(B_TS) is not None
        finally:
            linked_thread_images.set_inbound_files(())

    def test_a_reply_in_a_thread_that_has_a_conversation_log(self, ds, run_chat, always):
        class _Log:
            def has_log(self, key):
                return key == f"slack:{A_TS}"

        slack, sessions = _TeamSlack(), _channel._Sessions()
        assert not asyncio.run(
            ct.start_by_default(
                slack, sessions, _Log(), CHAN, A_TS, REPLY_TS, _OWNER, "more", f"slack:{A_TS}"
            )
        )
        assert _conductor_of(A_TS) is None

    def test_another_command_as_the_first_message_still_runs(self, ds, run_chat, always):
        slack, sessions = _run(("!title Launch plan", None, A_TS), slack=_TeamSlack())
        assert _conductor_of(A_TS) is None and _normal_turns(sessions) == []
        assert any("Thread title set" in text for text, _ in _posts(slack))

    def test_a_private_first_message_keeps_its_private_chat(self, ds, run_chat, always):
        from kiro_crew.messaging import privacy_mode

        privacy_mode.reset()
        try:
            _starts_a_normal_chat(("!temporary plan the launch", None, A_TS))
            assert _handler._is_slack_restricted(f"slack:{A_TS}")
        finally:
            privacy_mode.reset()

    def test_a_thread_on_its_own_agent(self, ds, run_chat, always, monkeypatch):
        monkeypatch.setitem(_handler._thread_agents, f"slack:{A_TS}", "kirocrew")
        _starts_a_normal_chat(("plan the launch", None, A_TS))

    def test_a_channel_with_its_own_agent(self, ds, run_chat, always, monkeypatch):
        monkeypatch.setattr(_handler, "channel_pinned_agent", lambda channel: "kirocrew")
        _starts_a_normal_chat(("plan the launch", None, A_TS))

    def test_a_channel_in_review_mode(self, ds, run_chat, always, monkeypatch):
        monkeypatch.setattr(ch, "_activation", lambda channel: ch.REVIEW)
        _starts_a_normal_chat(("plan the launch", None, A_TS))

    def test_a_dm_that_runs_as_one_session(self, ds, run_chat, always):
        slack, sessions = _TeamSlack(), _channel._Sessions()

        async def _flat():
            from kiro_crew.slack import transport_dispatch

            await transport_dispatch.handle_message_transport(
                slack=slack,
                sessions=sessions,
                channel=DM,
                text="plan the launch",
                thread_ts=None,
                msg_ts=A_TS,
                user_id=_OWNER,
                context_builder=None,
                conversation_log=None,
                dm_single_session=True,
            )

        asyncio.run(_flat())
        assert _conductor_of(A_TS, DM) is None and _normal_turns(sessions)


class TestBesideAChannelHandler:
    """A channel's Bot or Conductor still answers every thread of its channel."""

    def test_a_channel_bot_keeps_its_channel(self, ds, run_chat, always):
        current = {"bot": "web-frontend"}
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(ch, "channel_bot", lambda channel: current["bot"])
            _run(("first question", None, A_TS), slack=_TeamSlack())
        assert _conductor_of(A_TS) is None
        assert _user_rows(_channel._bot_slot(ds)) == ["first question"]

    def test_a_channel_conductor_keeps_its_channel(self, ds, run_chat, always):
        _slack, binding, slot = _channel._start(ds, B_TS)
        _run(("first question", None, A_TS), slack=_TeamSlack())
        moved = _conductor_of(A_TS)
        assert moved is not None and moved.channel_wide
        assert moved.session_key == binding.session_key
        assert _user_rows(slot) == ["first question"]


def test_a_malformed_value_reads_as_never_chosen():
    for raw in ("yes", 1, None, [True]):
        cfg = SimpleNamespace(slack=SimpleNamespace(conductor_mode=raw))
        assert features.always_conductor(cfg) is None
        assert features.conductor_threads_on(cfg) is False
    cfg = SimpleNamespace(slack=SimpleNamespace(conductor_mode=True))
    assert features.conductor_threads_on(cfg) is True


def test_the_switch_wins_over_the_earlier_key_for_code_channels_once_chosen():
    def cfg(switch, earlier):
        return SimpleNamespace(
            slack=SimpleNamespace(
                conductor_mode=switch,
                code_channel_defaults=SimpleNamespace(conductor_mode=earlier),
            )
        )

    reads = features.code_channel_defaults
    assert reads(cfg(None, True)).conductor_mode is True  # an install that only updates
    assert reads(cfg(None, None)).conductor_mode is False
    assert reads(cfg(False, True)).conductor_mode is False  # an off chosen here wins
    assert reads(cfg(True, None)).conductor_mode is True
