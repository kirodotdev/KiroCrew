"""A Conductor chat links to Slack only through a new thread in the owner's DM.

Session control refuses a mirrored caller unless its Slack link is a new anchor the
gateway posted in the owner's own DM (``owner_dm_mark``). A Conductor linked to a
channel or to an existing thread could not start, read or manage its workers.
``slack-link`` refuses that link before it posts or writes anything and names the
owner-DM link as the way to connect. This check applies to no other chat.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from real_session_manager import real_sessions

CHANNEL = "C0OPEN"
THREAD = "1700.42"
CONDUCTOR = "kirocrew-conductor"


@pytest.fixture(autouse=True)
def _no_execution_record(_floor_monkeypatch):
    """No session in these tests has an execution record."""
    _floor_monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution", lambda *_a, **_k: None
    )


def _app(state):
    from kiro_crew.dashboard.chat_slack import api_chat_slot_slack_link

    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/slack-link", api_chat_slot_slack_link)
    return app


def _state(tmp_path, monkeypatch, agent: str = "", agent_kind: str = ""):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot.agent = agent
    slot.agent_kind = agent_kind
    state.slack_client = MagicMock()
    state.slack_client.open_dm = AsyncMock(return_value="D0OWNER")
    state.slack_client.post_message = AsyncMock(return_value="newts")
    state.owner_id = "U123"
    state.sessions = real_sessions()
    state.push_slots_update = MagicMock()
    return state


async def _link(state, body):
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post("/api/chat/slots/s1/slack-link", json=body)
        return resp.status, await resp.json()


def _capture_api_access(monkeypatch):
    """SEL api_access rows written by this link attempt."""
    events = []

    class _Recording:
        def log_api_access(self, **fields):
            events.append(fields)

    monkeypatch.setattr("kiro_crew.dashboard.chat_slack.sel", lambda: _Recording())
    return events


class _SwitchGate:
    """Let the early lock wait through, then block the final check."""

    def __init__(self):
        self.entries = 0
        self.opened = asyncio.Event()

    async def __aenter__(self):
        self.entries += 1
        if self.entries == 2:
            await self.opened.wait()

    async def __aexit__(self, *_exc):
        return False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [{"channel": CHANNEL}, {"channel": CHANNEL, "thread_ts": THREAD}, {"thread_ts": THREAD}],
    ids=["named-channel", "existing-thread", "existing-thread-in-dm"],
)
async def test_a_conductor_link_off_the_owner_dm_is_refused_before_any_write(
    tmp_path, monkeypatch, body
):
    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    events = _capture_api_access(monkeypatch)
    status, data = await _link(state, body)
    assert status == 409
    assert data["code"] == "conductor_needs_owner_dm"
    assert "Direct Message" in data["error"]
    assert state.sessions.get_slack_link("dashboard:s1") == (None, None)
    assert state.slack_client.post_message.await_count == 0
    assert state.slack_client.open_dm.await_count == 0
    denied = [e for e in events if e["outcome"] == "denied"]
    assert len(denied) == 1
    assert denied[0]["operation"] == "chat.slack_link"
    assert denied[0]["source"] == "conductor_needs_owner_dm"
    assert denied[0]["resources"] == "session=dashboard:s1"


@pytest.mark.asyncio
async def test_a_chat_stamped_into_a_custom_conductor_is_refused_too(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch, agent="my-conductor")
    state.get_slot("s1").crew_mode_agent = "my-conductor"
    status, data = await _link(state, {"channel": CHANNEL})
    assert status == 409 and data["code"] == "conductor_needs_owner_dm"
    assert state.slack_client.post_message.await_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"channel": "dm"}], ids=["default", "dm"])
async def test_a_conductor_still_links_a_new_marked_thread_in_the_owners_dm(
    tmp_path, monkeypatch, body
):
    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    status, data = await _link(state, body)
    assert status == 200 and data["ok"] is True
    assert state.sessions.get_slack_link("dashboard:s1") == ("newts", "D0OWNER")
    assert state.sessions.slack_owner_dm_mark("dashboard:s1")


@pytest.mark.asyncio
async def test_a_conductor_already_linked_to_its_owner_dm_stays_linked(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    status, data = await _link(state, {})
    assert status == 200 and data["ok"] is True
    status, data = await _link(state, {})
    assert status == 200 and data["already_linked"] is True
    assert data["channel"] == "D0OWNER"


@pytest.mark.asyncio
async def test_a_named_channel_request_does_not_reuse_an_owner_dm_link(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    status, data = await _link(state, {})
    assert status == 200 and data["ok"] is True
    posts = state.slack_client.post_message.await_count
    opens = state.slack_client.open_dm.await_count

    events = _capture_api_access(monkeypatch)

    status, data = await _link(state, {"channel": CHANNEL})

    # The existing link IS the verified owner DM: its own code, so the UI does
    # not tell the user to unlink the one link that keeps worker control.
    assert status == 409 and data["code"] == "conductor_already_on_owner_dm"
    assert state.slack_client.post_message.await_count == posts
    assert state.slack_client.open_dm.await_count == opens
    assert state.sessions.slack_owner_dm_mark("dashboard:s1")
    denied = [e for e in events if e["outcome"] == "denied"]
    assert len(denied) == 1 and denied[0]["source"] == "conductor_already_on_owner_dm"


@pytest.mark.asyncio
async def test_a_channel_born_conductor_cannot_take_a_fresh_slack_link(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    state.get_slot("s1").channel_origin = True
    events = _capture_api_access(monkeypatch)
    status, data = await _link(state, {})
    assert status == 409 and data["code"] == "conductor_already_mirrored"
    assert state.slack_client.post_message.await_count == 0
    assert state.slack_client.open_dm.await_count == 0
    denied = [e for e in events if e["outcome"] == "denied"]
    assert len(denied) == 1 and denied[0]["source"] == "conductor_already_mirrored"


@pytest.mark.asyncio
async def test_a_conductor_mirrored_to_another_surface_cannot_take_a_slack_link(
    tmp_path, monkeypatch
):
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.messaging.link import ChannelLink

    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    slot = state.get_slot("s1")
    state.sessions.set_mirror_link(slot_history_key(slot), ChannelLink("discord", channel_id="D1"))
    events = _capture_api_access(monkeypatch)
    status, data = await _link(state, {})
    assert status == 409 and data["code"] == "conductor_already_mirrored"
    assert state.slack_client.post_message.await_count == 0
    assert state.slack_client.open_dm.await_count == 0
    denied = [e for e in events if e["outcome"] == "denied"]
    assert len(denied) == 1
    assert denied[0]["source"] == "conductor_already_mirrored"
    assert denied[0]["error"] == "a Conductor chat already lives on another surface"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "agent,agent_kind",
    [("", ""), ("kirocrew-worker", ""), (CONDUCTOR, "member")],
    ids=["default-agent", "worker", "crewmate-named-like-a-conductor"],
)
@pytest.mark.parametrize(
    "body,expected",
    [
        ({"channel": CHANNEL}, ("newts", CHANNEL)),
        ({"channel": CHANNEL, "thread_ts": THREAD}, (THREAD, CHANNEL)),
    ],
    ids=["named-channel", "existing-thread"],
)
async def test_every_other_chat_links_to_a_channel_as_before(
    tmp_path, monkeypatch, agent, agent_kind, body, expected
):
    state = _state(tmp_path, monkeypatch, agent=agent, agent_kind=agent_kind)
    status, data = await _link(state, body)
    assert status == 200 and data["ok"] is True
    assert state.sessions.get_slack_link("dashboard:s1") == expected


@pytest.mark.asyncio
async def test_a_switch_into_conductor_mode_during_the_post_is_refused(tmp_path, monkeypatch):
    """The slot turns Crew Mode on while the channel anchor is being posted."""
    state = _state(tmp_path, monkeypatch)
    slot = state.get_slot("s1")
    events = _capture_api_access(monkeypatch)

    async def post_then_switch(*_a, **_k):
        slot.agent = CONDUCTOR
        return "newts"

    state.slack_client.post_message = AsyncMock(side_effect=post_then_switch)
    status, data = await _link(state, {"channel": CHANNEL})
    assert status == 409 and data["code"] == "conductor_needs_owner_dm"
    assert state.sessions.get_slack_link("dashboard:s1") == (None, None)
    # The anchor the gateway posted is told it was not linked, in its own thread.
    note = state.slack_client.post_message.await_args_list[-1]
    assert note.args[0] == CHANNEL and note.args[2] == "newts"
    assert "Not linked" in note.args[1]
    denied = [e for e in events if e["outcome"] == "denied"]
    assert len(denied) == 1 and denied[0]["source"] == "conductor_needs_owner_dm"


@pytest.mark.asyncio
async def test_a_cancelled_courtesy_note_still_leaves_the_denial_audit(tmp_path, monkeypatch):
    """Cancellation during the late courtesy note must not drop the SEL denial."""
    from kiro_crew.dashboard.chat_slack import link_slot_to_slack

    state = _state(tmp_path, monkeypatch)
    slot = state.get_slot("s1")
    events = _capture_api_access(monkeypatch)
    posts = 0

    async def post_switch_then_cancel(*_a, **_k):
        nonlocal posts
        posts += 1
        if posts == 1:
            slot.agent = CONDUCTOR
            return "newts"
        raise asyncio.CancelledError

    state.slack_client.post_message = AsyncMock(side_effect=post_switch_then_cancel)
    with pytest.raises(asyncio.CancelledError):
        await link_slot_to_slack(state, slot, channel=CHANNEL)
    assert posts == 2
    denied = [e for e in events if e["outcome"] == "denied"]
    assert len(denied) == 1 and denied[0]["source"] == "conductor_needs_owner_dm"


@pytest.mark.asyncio
async def test_a_link_waits_for_an_in_flight_agent_switch_to_settle(tmp_path, monkeypatch):
    """A switch holds slot._lock across its provisional commit and rollback."""
    from kiro_crew.dashboard.chat_slack import SlackLinkError, link_slot_to_slack

    state = _state(tmp_path, monkeypatch)
    slot = state.get_slot("s1")
    events = _capture_api_access(monkeypatch)
    posted = asyncio.Event()

    async def post_then_signal(*_a, **_k):
        posted.set()
        return "newts"

    state.slack_client.post_message = AsyncMock(side_effect=post_then_signal)
    gate = _SwitchGate()
    slot._lock = gate
    task = asyncio.create_task(link_slot_to_slack(state, slot, channel=CHANNEL))
    await asyncio.wait_for(posted.wait(), timeout=30)
    slot.agent = CONDUCTOR
    gate.opened.set()
    with pytest.raises(SlackLinkError) as caught:
        await asyncio.wait_for(task, timeout=30)
    assert caught.value.code == "conductor_needs_owner_dm"
    assert state.sessions.get_slack_link("dashboard:s1") == (None, None)
    denied = [e for e in events if e["outcome"] == "denied"]
    assert len(denied) == 1 and denied[0]["source"] == "conductor_needs_owner_dm"


@pytest.mark.asyncio
async def test_a_slot_closed_while_waiting_for_the_switch_lock_is_not_linked(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat_slack import SlackLinkError, link_slot_to_slack

    state = _state(tmp_path, monkeypatch)
    slot = state.get_slot("s1")
    posted = asyncio.Event()

    async def post_then_signal(*_a, **_k):
        posted.set()
        return "newts"

    state.slack_client.post_message = AsyncMock(side_effect=post_then_signal)
    gate = _SwitchGate()
    slot._lock = gate
    task = asyncio.create_task(link_slot_to_slack(state, slot, channel=CHANNEL))
    await asyncio.wait_for(posted.wait(), timeout=30)
    state._slots.pop("s1", None)
    gate.opened.set()
    with pytest.raises(SlackLinkError) as caught:
        await asyncio.wait_for(task, timeout=30)
    assert caught.value.code == "slot_closed"
    assert state.sessions.get_slack_link("dashboard:s1") == (None, None)


@pytest.mark.asyncio
async def test_a_slot_closed_during_the_final_refusal_check_is_not_linked(tmp_path, monkeypatch):
    """The refusal check runs in a thread; the close can land while it waits."""
    from kiro_crew.dashboard.chat_slack import SlackLinkError, link_slot_to_slack

    state = _state(tmp_path, monkeypatch)
    slot = state.get_slot("s1")
    events = _capture_api_access(monkeypatch)

    def close_during_the_refusal_hop(*_args):
        calls["n"] += 1
        if calls["n"] == 2:
            state._slots.pop("s1", None)
        return ""

    calls = {"n": 0}
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_slack._conductor_link_refusal",
        close_during_the_refusal_hop,
    )
    with pytest.raises(SlackLinkError) as caught:
        await asyncio.wait_for(
            link_slot_to_slack(state, slot, channel=CHANNEL, backfill=False),
            timeout=30,
        )
    assert caught.value.code == "slot_closed"
    assert state.sessions.get_slack_link("dashboard:s1") == (None, None)
    assert [e for e in events if e["outcome"] == "success"] == []


@pytest.mark.asyncio
async def test_the_link_check_and_commit_are_serialized_with_an_alias_switch(tmp_path, monkeypatch):
    """An alias switch must not commit between the Conductor check and the write.

    Alias tabs share one TranscriptBinding, so a switch on tab A changes what
    tab B's link check reads. The final check runs in a thread, and the write
    callback only rejects a second audience, so B can persist a named-channel
    link for a Conductor A just switched to. The session switch lock orders
    them: B checks and writes while holding it.
    """
    from kiro_crew.dashboard import chat_slack
    from kiro_crew.dashboard.chat_slack import link_slot_to_slack
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock

    state = _state(tmp_path, monkeypatch)
    slot = state.get_slot("s1")
    alias = state.get_or_create_slot("s2", linked_session_key=slot_history_key(slot))
    assert alias._binding is slot._binding
    switch_lock = slot_switch_session_lock("dashboard:s1")

    real_refusal = chat_slack._conductor_link_refusal
    calls = {"n": 0}

    def checked_refusal(*args):
        calls["n"] += 1
        assert switch_lock.locked(), "a Conductor check ran outside the switch lock"
        return real_refusal(*args)

    real_link_slack = state.link_slack

    def checked_link(*args, **kwargs):
        assert switch_lock.locked(), "the link committed outside the switch lock"
        return real_link_slack(*args, **kwargs)

    monkeypatch.setattr("kiro_crew.dashboard.chat_slack._conductor_link_refusal", checked_refusal)
    monkeypatch.setattr(state, "link_slack", checked_link)

    result = await link_slot_to_slack(state, slot, channel=CHANNEL, backfill=False)
    assert result["ok"] is True
    assert calls["n"] == 2
    assert state.sessions.get_slack_link("dashboard:s1")[0] == "newts"


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_type", ["telegram", "discord"])
async def test_a_slack_link_then_a_mirror_cannot_both_persist(tmp_path, monkeypatch, channel_type):
    from chat_mirror_helpers import _fake_transport, _make_mirror_app

    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    transport = _fake_transport(channel_type)
    state.register_channel_transport(transport)
    status, data = await _link(state, {})
    assert status == 200 and data["ok"] is True
    events = []

    class _Recording:
        def log_api_access(self, **fields):
            events.append(fields)

    monkeypatch.setattr("kiro_crew.dashboard.chat_mirror.sel", lambda: _Recording())
    async with TestClient(TestServer(_make_mirror_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/s1/mirror-link",
            json={"channel_type": channel_type, "target_id": "user:123"},
        )
        assert resp.status == 409
        assert (await resp.json())["code"] == "conductor_already_mirrored"
    denied = [e for e in events if e["outcome"] == "denied"]
    assert len(denied) == 1
    assert denied[0]["operation"] == "chat.mirror_link"
    assert denied[0]["source"] == "conductor_already_mirrored"
    transport.resolve_configured_target.assert_not_awaited()
    transport.send_message.assert_not_awaited()
    mirror = state.sessions.get_mirror_link("dashboard:s1")
    assert mirror is not None and mirror.channel_type == "slack"


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_type", ["telegram", "discord"])
async def test_a_mirror_then_a_slack_link_cannot_both_persist(tmp_path, monkeypatch, channel_type):
    from chat_mirror_helpers import _fake_transport, _make_mirror_app

    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    transport = _fake_transport(channel_type)
    transport.direct_peer_of = lambda _conversation_id: "123"
    state.register_channel_transport(transport)
    async with TestClient(TestServer(_make_mirror_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/s1/mirror-link",
            json={"channel_type": channel_type, "target_id": "user:123"},
        )
        assert resp.status == 200
    mirror = state.sessions.get_mirror_link("dashboard:s1")
    assert mirror is not None and mirror.channel_type == channel_type
    status, data = await _link(state, {})
    assert status == 409 and data["code"] == "conductor_already_mirrored"
    assert state.sessions.get_slack_link("dashboard:s1") == (None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_type", ["telegram", "discord"])
async def test_concurrent_slack_and_mirror_commits_leave_one_audience(
    tmp_path, monkeypatch, channel_type
):
    from chat_mirror_helpers import _fake_transport, _make_mirror_app

    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    transport = _fake_transport(channel_type)
    transport.direct_peer_of = lambda _conversation_id: "123"
    state.register_channel_transport(transport)
    async with (
        TestClient(TestServer(_app(state))) as slack_client,
        TestClient(TestServer(_make_mirror_app(state))) as mirror_client,
    ):
        slack_resp, mirror_resp = await asyncio.wait_for(
            asyncio.gather(
                slack_client.post("/api/chat/slots/s1/slack-link", json={}),
                mirror_client.post(
                    "/api/chat/slots/s1/mirror-link",
                    json={"channel_type": channel_type, "target_id": "user:123"},
                ),
            ),
            timeout=30,
        )
    assert sorted([slack_resp.status, mirror_resp.status]) == [200, 409]
    slack_thread = state.sessions.get_slack_link("dashboard:s1")[0]
    mirror = state.sessions.get_mirror_link("dashboard:s1")
    assert bool(slack_thread) != (mirror is not None and mirror.channel_type != "slack")


@pytest.mark.asyncio
async def test_a_channel_born_conductor_cannot_be_mirrored_to_another_surface(
    tmp_path, monkeypatch
):
    from chat_mirror_helpers import _fake_transport, _make_mirror_app

    from kiro_crew.messaging.link import ChannelLink

    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    state.get_slot("s1").channel_origin = True
    state.sessions.set_origin_link("dashboard:s1", ChannelLink("telegram", channel_id="999"))
    transport = _fake_transport("telegram")
    # The pre-resolution audience check must use the side-effect-free seam: the
    # real resolver can open a remote conversation (a Discord DM), and a refused
    # link must not leave one behind.
    transport.resolve_configured_target_without_side_effects = AsyncMock(return_value=("123", None))
    state.register_channel_transport(transport)
    async with TestClient(TestServer(_make_mirror_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/s1/mirror-link",
            json={"channel_type": "telegram", "target_id": "user:123"},
        )
        assert resp.status == 409
        assert (await resp.json())["code"] == "conductor_already_mirrored"
    transport.resolve_configured_target_without_side_effects.assert_awaited_once_with("user:123")
    transport.resolve_configured_target.assert_not_awaited()
    transport.send_message.assert_not_awaited()
    assert state.sessions.get_mirror_link("dashboard:s1") is None


@pytest.mark.asyncio
async def test_a_channel_born_conductor_may_relink_its_own_origin(tmp_path, monkeypatch):
    from chat_mirror_helpers import _fake_transport, _make_mirror_app

    from kiro_crew.messaging.link import ChannelLink

    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    state.get_slot("s1").channel_origin = True
    state.sessions.set_origin_link("dashboard:s1", ChannelLink("telegram", channel_id="123"))
    transport = _fake_transport("telegram")
    transport.resolve_configured_target_without_side_effects = AsyncMock(return_value=("123", None))
    state.register_channel_transport(transport)
    async with TestClient(TestServer(_make_mirror_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/s1/mirror-link",
            json={"channel_type": "telegram", "target_id": "user:123"},
        )
        assert resp.status == 200
    # The audience check passes on the side-effect-free read; the real
    # resolution then runs and binds the same conversation.
    transport.resolve_configured_target_without_side_effects.assert_awaited_once_with("user:123")
    transport.resolve_configured_target.assert_awaited_once_with("user:123")
    mirror = state.sessions.get_mirror_link("dashboard:s1")
    assert mirror is not None and mirror.channel_id == "123"


@pytest.mark.asyncio
async def test_a_cancelled_courtesy_note_after_an_atomic_refusal_is_audited(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat_slack import link_slot_to_slack

    state = _state(tmp_path, monkeypatch)
    slot = state.get_slot("s1")
    events = _capture_api_access(monkeypatch)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_slack.conductor_second_audience",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_slack._post_unlinked_note",
        AsyncMock(side_effect=asyncio.CancelledError),
    )
    with pytest.raises(asyncio.CancelledError):
        await link_slot_to_slack(state, slot, channel=CHANNEL)
    denied = [e for e in events if e["outcome"] == "denied"]
    assert len(denied) == 1 and denied[0]["source"] == "conductor_already_mirrored"


@pytest.mark.asyncio
async def test_an_atomic_second_audience_refusal_gets_its_own_note(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_slack.conductor_second_audience",
        lambda *_a, **_k: True,
    )
    status, data = await _link(state, {})
    assert status == 409 and data["code"] == "conductor_already_mirrored"
    note = state.slack_client.post_message.await_args_list[-1].args[1]
    assert "another surface" in note


@pytest.mark.asyncio
async def test_a_cancellation_during_control_expiry_keeps_the_success_audit(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat_slack import link_slot_to_slack
    from kiro_crew.dashboard.chat_utils import set_options_records
    from kiro_crew.slack.outbound import PostedOptions

    state = _state(tmp_path, monkeypatch)
    events = _capture_api_access(monkeypatch)
    set_options_records(
        state,
        "dashboard:earlier",
        (PostedOptions(channel=CHANNEL, ts="111.1", choices=("a",), blocks=()),),
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_slack.slack_options_owner_keys_snapshot",
        lambda *_a, **_k: ["dashboard:earlier"],
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_slack.expire_slack_options",
        AsyncMock(side_effect=asyncio.CancelledError),
    )
    with pytest.raises(asyncio.CancelledError):
        await link_slot_to_slack(
            state,
            state.get_slot("s1"),
            channel=CHANNEL,
            existing_thread=THREAD,
        )
    assert any(e["outcome"] == "success" for e in events)


@pytest.mark.asyncio
async def test_a_switch_while_reading_an_existing_thread_spends_no_earlier_control(
    tmp_path, monkeypatch
):
    """An existing thread's earlier owner keeps its control when the link is refused."""
    state = _state(tmp_path, monkeypatch)
    slot = state.get_slot("s1")
    expired = AsyncMock()
    events = _capture_api_access(monkeypatch)
    monkeypatch.setattr("kiro_crew.dashboard.chat_slack.expire_slack_options", expired)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_slack.slack_options_owner_keys_snapshot",
        lambda *_a, **_k: ["dashboard:earlier"],
    )
    from kiro_crew.slack.handler import read_link_record

    async def read_then_switch(key):
        slot.agent = CONDUCTOR
        return await read_link_record(key)

    monkeypatch.setattr("kiro_crew.slack.handler.read_link_record", read_then_switch)
    status, data = await _link(state, {"channel": CHANNEL, "thread_ts": THREAD})
    assert status == 409 and data["code"] == "conductor_needs_owner_dm"
    expired.assert_not_awaited()
    assert state.slack_client.post_message.await_count == 0
    assert state.sessions.get_slack_link("dashboard:s1") == (None, None)
    denied = [e for e in events if e["outcome"] == "denied"]
    assert len(denied) == 1 and denied[0]["source"] == "conductor_needs_owner_dm"


@pytest.mark.asyncio
async def test_an_earlier_owners_control_is_spent_only_after_the_link_is_saved(
    tmp_path, monkeypatch
):
    from kiro_crew.dashboard.chat_utils import set_options_records
    from kiro_crew.slack.outbound import PostedOptions

    state = _state(tmp_path, monkeypatch)
    set_options_records(
        state,
        "dashboard:earlier",
        (PostedOptions(channel=CHANNEL, ts="111.1", choices=("a",), blocks=()),),
    )
    seen = []

    async def spend(*_a, **_k):
        seen.append(state.sessions.get_slack_link("dashboard:s1"))

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_slack.expire_slack_options", AsyncMock(side_effect=spend)
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_slack.slack_options_owner_keys_snapshot",
        lambda *_a, **_k: ["dashboard:earlier"],
    )
    status, _ = await _link(state, {"channel": CHANNEL, "thread_ts": THREAD})
    assert status == 200
    assert seen == [(THREAD, CHANNEL)]


@pytest.mark.asyncio
async def test_only_controls_present_before_the_handoff_are_expired(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat_utils import set_options_records
    from kiro_crew.slack.outbound import PostedOptions

    state = _state(tmp_path, monkeypatch)
    old = PostedOptions(channel=CHANNEL, ts="111.1", choices=("a",), blocks=())
    fresh = PostedOptions(channel=CHANNEL, ts="222.2", choices=("b",), blocks=())
    set_options_records(state, "dashboard:earlier", (old,))
    expired = []

    async def record_expiry(_state, key, ts=None):
        expired.append((key, ts))

    async def record_a_fresh_control():
        set_options_records(state, "dashboard:earlier", (old, fresh))

    monkeypatch.setattr("kiro_crew.dashboard.chat_slack.expire_slack_options", record_expiry)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_slack.slack_options_owner_keys_snapshot",
        lambda *_a, **_k: ["dashboard:earlier"],
    )
    state.sessions.aflush = record_a_fresh_control
    status, _ = await _link(state, {"channel": CHANNEL, "thread_ts": THREAD})
    assert status == 200
    assert expired == [("dashboard:earlier", "111.1")]


@pytest.mark.asyncio
async def test_a_scheduled_conductor_cannot_use_the_owner_dm_exception(tmp_path, monkeypatch):
    """A cron tab is unattended: even a marked owner-DM link would not dispatch."""
    from kiro_crew.dashboard.chat_slack import SlackLinkError, link_slot_to_slack

    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    slot = state.get_slot("s1")
    slot.key = "cron-job1"
    slot.linked_session_key = "cron:job1"
    events = _capture_api_access(monkeypatch)

    with pytest.raises(SlackLinkError) as caught:
        await link_slot_to_slack(state, slot)

    assert caught.value.code == "conductor_unattended"
    assert "started by a schedule or workflow" in caught.value.message
    assert "own dashboard tab" not in caught.value.message
    assert "owner-DM" not in caught.value.message
    assert state.slack_client.open_dm.await_count == 0
    assert state.slack_client.post_message.await_count == 0
    assert state.sessions.get_slack_link("cron:job1") == (None, None)
    denied = [e for e in events if e["outcome"] == "denied"]
    assert len(denied) == 1 and denied[0]["source"] == "conductor_unattended"


@pytest.mark.asyncio
async def test_a_legacy_channel_link_is_not_an_owner_dm_success(tmp_path, monkeypatch):
    """A pre-upgrade channel binding must be unlinked, not reported as continuing."""
    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    state.sessions.set_slack_link("dashboard:s1", "old-ts", CHANNEL)
    events = _capture_api_access(monkeypatch)

    status, data = await _link(state, {})

    assert status == 409 and data["code"] == "conductor_already_mirrored"
    assert state.slack_client.post_message.await_count == 0
    assert state.slack_client.open_dm.await_count == 0
    assert state.sessions.get_slack_link("dashboard:s1") == ("old-ts", CHANNEL)
    denied = [e for e in events if e["outcome"] == "denied"]
    assert len(denied) == 1 and denied[0]["source"] == "conductor_already_mirrored"


@pytest.mark.asyncio
async def test_a_conflicting_audience_is_named_before_the_destination(tmp_path, monkeypatch):
    """A Conductor on Discord must not be told to choose a DM it cannot use."""
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.messaging.link import ChannelLink

    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    slot = state.get_slot("s1")
    state.sessions.set_mirror_link(slot_history_key(slot), ChannelLink("discord", channel_id="D1"))

    status, data = await _link(state, {"channel": CHANNEL})

    assert status == 409 and data["code"] == "conductor_already_mirrored"
    assert state.slack_client.open_dm.await_count == 0
    assert state.slack_client.post_message.await_count == 0


@pytest.mark.asyncio
async def test_the_owner_dm_probe_runs_off_the_event_loop(tmp_path, monkeypatch):
    """The mark read can wait on the SessionMap lock; it must not stall the loop."""
    import threading

    from kiro_crew.dashboard.chat_slack import SlackLinkError, link_slot_to_slack

    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    slot = state.get_slot("s1")
    main_thread = threading.get_ident()
    seen: list[int] = []

    def refuse(*_args):
        seen.append(threading.get_ident())
        return "conductor_unattended"

    monkeypatch.setattr("kiro_crew.dashboard.chat_slack._conductor_link_refusal", refuse)
    with pytest.raises(SlackLinkError):
        await link_slot_to_slack(state, slot)
    assert seen and seen[0] != main_thread


@pytest.mark.asyncio
async def test_resolution_and_claim_hold_the_slot_lock(tmp_path, monkeypatch):
    from chat_mirror_helpers import _fake_transport, _make_mirror_app, _prep

    state = _prep(tmp_path, monkeypatch)
    transport = _fake_transport("telegram")
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _slow_resolve(target_id):
        entered.set()
        await release.wait()
        return ("123", None)

    transport.resolve_configured_target = _slow_resolve
    state.register_channel_transport(transport)
    slot = state.get_slot("s1")
    async with TestClient(TestServer(_make_mirror_app(state))) as client:
        task = asyncio.create_task(
            client.post(
                "/api/chat/slots/s1/mirror-link",
                json={"channel_type": "telegram", "target_id": "user:123"},
            )
        )
        try:
            await asyncio.wait_for(entered.wait(), timeout=30)
            # A resolution that can open a remote conversation runs under the
            # slot lock, so an agent switch cannot turn the slot Conductor
            # between the conductor check and the claim.
            assert slot._lock.locked()
            release.set()
            resp = await asyncio.wait_for(task, timeout=30)
        finally:
            release.set()
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        assert resp.status == 200, await resp.text()
    assert state.sessions.get_mirror_link("dashboard:s1") is not None


@pytest.mark.asyncio
async def test_the_side_effect_free_resolver_opens_no_dm():
    from test_chat_mirror import _FakeDiscordClient

    from kiro_crew.discord.transport import DiscordTransport

    transport = DiscordTransport(
        _FakeDiscordClient(), allowed_user_ids=["42", "55"], allowed_thread_ids=["thr-1"]
    )
    # No pairing yet: the side-effect-free read cannot place the DM and must
    # not POST to create it.
    assert await transport.resolve_configured_target_without_side_effects("user:42") is None
    assert transport.client._dm_recipients == {}
    # The real resolver opens (or returns) the DM and records the pairing; the
    # side-effect-free read then places it from that record alone.
    assert await transport.resolve_configured_target("user:42") == ("dm-chan-9", None)
    assert await transport.resolve_configured_target_without_side_effects("user:42") == (
        "dm-chan-9",
        None,
    )


@pytest.mark.asyncio
async def test_webex_direct_email_canonicalizes_to_origin_room(tmp_path, monkeypatch):
    """A Webex direct room is addressed by email but recorded by room id.

    The session key carries the email, and its origin link carries the room id,
    so the same person's ``user:<email>`` target is the same audience while a
    different person's email is not.
    """
    from kiro_crew.dashboard.chat_mirror import _channel_origin_target_is_origin
    from kiro_crew.dashboard.conductor_audience import conductor_second_audience
    from kiro_crew.messaging.link import ChannelLink

    state = _state(tmp_path, monkeypatch, agent=CONDUCTOR)
    slot = state.get_slot("s1")
    slot.channel_origin = True
    session_key = "webex:kirocrew-conductor:direct:person@example.com"
    state.sessions.set_origin_link(session_key, ChannelLink("webex", "room-opaque", None))

    class _Transport:
        async def resolve_configured_target_without_side_effects(self, target_id):
            kind, _, value = target_id.partition(":")
            return (value, None) if kind == "user" else None

    assert await _channel_origin_target_is_origin(
        state, _Transport(), session_key, "webex", "user:person@example.com"
    )
    assert not await _channel_origin_target_is_origin(
        state, _Transport(), session_key, "webex", "user:other@example.com"
    )
    assert not conductor_second_audience(
        state,
        slot,
        session_key,
        adding_slack=False,
        candidate=ChannelLink("webex", "person@example.com"),
    )
    assert conductor_second_audience(
        state,
        slot,
        session_key,
        adding_slack=False,
        candidate=ChannelLink("webex", "other@example.com"),
    )


@pytest.mark.asyncio
async def test_webex_mirror_link_stores_the_origin_room_id(tmp_path, monkeypatch):
    """The stored binding uses the room id the origin link already records."""
    from chat_mirror_helpers import _fake_transport, _make_mirror_app, _prep

    from kiro_crew.messaging.link import ChannelLink

    state = _prep(tmp_path, monkeypatch)
    session_key = "webex:kirocrew-conductor:direct:person@example.com"
    state.get_or_create_slot(
        "w1", agent=CONDUCTOR, linked_session_key=session_key, channel_origin=True
    )
    state.sessions.set_origin_link(session_key, ChannelLink("webex", "room-opaque", None))

    async def _resolve(target_id):
        kind, _, value = target_id.partition(":")
        return (value, None) if kind == "user" else None

    transport = _fake_transport("webex")
    transport.resolve_configured_target = AsyncMock(side_effect=_resolve)
    transport.resolve_configured_target_without_side_effects = AsyncMock(side_effect=_resolve)
    state.register_channel_transport(transport)

    async with TestClient(TestServer(_make_mirror_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/w1/mirror-link",
            json={"channel_type": "webex", "target_id": "user:person@example.com"},
        )
        assert resp.status == 200, await resp.text()
    assert state.sessions.get_mirror_link(session_key) == ChannelLink("webex", "room-opaque", None)


@pytest.mark.asyncio
async def test_webex_mirror_link_refuses_a_different_room(tmp_path, monkeypatch):
    """A Webex target naming another room is still a second audience."""
    from chat_mirror_helpers import _fake_transport, _make_mirror_app, _prep

    from kiro_crew.messaging.link import ChannelLink

    state = _prep(tmp_path, monkeypatch)
    session_key = "webex:kirocrew-conductor:direct:person@example.com"
    state.get_or_create_slot(
        "w1", agent=CONDUCTOR, linked_session_key=session_key, channel_origin=True
    )
    state.sessions.set_origin_link(session_key, ChannelLink("webex", "room-opaque", None))

    async def _resolve(target_id):
        kind, _, value = target_id.partition(":")
        return (value, None) if kind in {"user", "room"} else None

    transport = _fake_transport("webex")
    transport.resolve_configured_target = AsyncMock(side_effect=_resolve)
    transport.resolve_configured_target_without_side_effects = AsyncMock(side_effect=_resolve)
    state.register_channel_transport(transport)

    async with TestClient(TestServer(_make_mirror_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/w1/mirror-link",
            json={"channel_type": "webex", "target_id": "room:other-room"},
        )
        assert resp.status == 409, await resp.text()
        assert (await resp.json())["code"] == "conductor_already_mirrored"
    assert state.sessions.get_mirror_link(session_key) is None


@pytest.mark.asyncio
async def test_mirror_resolution_and_claim_are_serialized_with_an_alias_switch(
    tmp_path, monkeypatch
):
    """Alias tabs share a TranscriptBinding, not a slot lock.

    A switch on the other alias can publish provisional shared agent state
    while this tab resolves and claims. The session switch lock orders the
    two; a per-slot lock alone does not.
    """
    from chat_mirror_helpers import _fake_transport, _make_mirror_app, _prep

    from kiro_crew.dashboard import chat_mirror
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock

    state = _prep(tmp_path, monkeypatch)
    transport = _fake_transport("telegram")
    state.register_channel_transport(transport)
    slot = state.get_slot("s1")
    alias = state.get_or_create_slot("s2", linked_session_key=slot_history_key(slot))
    assert alias._binding is slot._binding
    switch_lock = slot_switch_session_lock("dashboard:s1")

    real_resolve = transport.resolve_configured_target

    async def checked_resolve(*args, **kwargs):
        assert switch_lock.locked(), "target resolution ran outside the switch lock"
        return await real_resolve(*args, **kwargs)

    transport.resolve_configured_target = checked_resolve
    real_second_audience = chat_mirror.conductor_second_audience

    def checked_second_audience(*args, **kwargs):
        assert switch_lock.locked(), "the mirror claim ran outside the switch lock"
        return real_second_audience(*args, **kwargs)

    monkeypatch.setattr(chat_mirror, "conductor_second_audience", checked_second_audience)

    async with TestClient(TestServer(_make_mirror_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/s1/mirror-link",
            json={"channel_type": "telegram", "target_id": "user:123"},
        )
        assert resp.status == 200
    assert state.sessions.get_mirror_link("dashboard:s1") is not None


@pytest.mark.asyncio
async def test_mirror_governance_is_rechecked_after_the_lock_wait(tmp_path, monkeypatch):
    """A revocation while the request queues for the switch lock is honored.

    Resolving a configured target can open a Discord DM. The governance decision
    must therefore be made after the lock wait, not before it, or a profile edit
    during the wait still lets the remote conversation be created.
    """
    from chat_mirror_helpers import _fake_transport, _make_mirror_app, _prep

    from kiro_crew.dashboard import chat_mirror
    from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock

    state = _prep(tmp_path, monkeypatch)
    transport = _fake_transport("telegram")
    state.register_channel_transport(transport)
    lock = slot_switch_session_lock("dashboard:s1")
    await lock.acquire()
    entered = asyncio.Event()

    class _WrappedLock:
        async def __aenter__(self):
            entered.set()
            return await lock.__aenter__()

        async def __aexit__(self, *exc):
            return await lock.__aexit__(*exc)

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_mirror.slot_switch_session_lock",
        lambda _key: _WrappedLock(),
    )
    allowed = True

    def governed(_state, _session_key, link, *, principal=None, check_recipient=True):
        return (link, transport) if allowed else None

    monkeypatch.setattr(chat_mirror, "_resolve_channel_target", governed)

    async with TestClient(TestServer(_make_mirror_app(state))) as client:
        task = asyncio.create_task(
            client.post(
                "/api/chat/slots/s1/mirror-link",
                json={"channel_type": "telegram", "target_id": "user:123"},
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=30)
        allowed = False
        lock.release()
        resp = await asyncio.wait_for(task, timeout=30)
        assert resp.status == 403
        assert (await resp.json())["code"] == "channel_not_permitted"

    transport.resolve_configured_target.assert_not_awaited()
    transport.send_message.assert_not_awaited()
    assert state.sessions.get_mirror_link("dashboard:s1") is None


def test_the_unattended_unlinked_note_names_the_tab_not_the_dm():
    from kiro_crew.dashboard.conductor_audience import _conductor_unlinked_note

    note = _conductor_unlinked_note("conductor_unattended")
    assert "started by a schedule or workflow" in note
    assert "own dashboard tab" not in note
    assert "only in your Slack DM" not in note


@pytest.mark.asyncio
async def test_a_mirror_request_waiting_on_the_switch_lock_does_not_claim_a_closed_slot(
    tmp_path, monkeypatch
):
    from chat_mirror_helpers import _fake_transport, _make_mirror_app, _prep

    from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock

    state = _prep(tmp_path, monkeypatch)
    transport = _fake_transport("telegram")
    state.register_channel_transport(transport)
    lock = slot_switch_session_lock("dashboard:s1")
    await lock.acquire()
    entered = asyncio.Event()

    class _WrappedLock:
        async def __aenter__(self):
            entered.set()
            return await lock.__aenter__()

        async def __aexit__(self, *exc):
            return await lock.__aexit__(*exc)

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_mirror.slot_switch_session_lock",
        lambda _key: _WrappedLock(),
    )
    async with TestClient(TestServer(_make_mirror_app(state))) as client:
        task = asyncio.create_task(
            client.post(
                "/api/chat/slots/s1/mirror-link",
                json={"channel_type": "telegram", "target_id": "user:123"},
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=30)
        state._slots.pop("s1", None)
        lock.release()
        resp = await asyncio.wait_for(task, timeout=30)

    assert resp.status == 404
    assert state.sessions.get_mirror_link("dashboard:s1") is None
    assert transport.send_message.await_count == 0
