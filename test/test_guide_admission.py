"""The ``kirocrew-guide`` tools answer only a turn running in a dashboard slot.

A conversation that started in a messaging channel is mirrored into a dashboard
slot, so a live slot alone says nothing about who is asking. These tests drive
the real admission (``dashboard.handlers.guide._resolve_agent_caller``) through
the real caller resolution (``session_control.caller_slot_key``, matching the
channel session key the MCP process authenticates as), and the real turn runner
that records the turn's opener provenance (``chat_runner._run_chat``).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from guide_route_helpers import CREWMATE, FakeState, agent, in_dashboard_turn, run_guide_app

from kiro_crew import mcp_guide
from kiro_crew.dashboard.handlers import member_self as self_routes

SLACK_KEY = "slack:C1:1700000000.000100"

#: ``update_self``'s route, the one agent-half route that is not a guide route:
#: it runs the same admission, so it is the probe for the user-turn rules.
UPDATE_SELF = ("POST", "/api/member/self/update", self_routes.api_member_self_update)


def _mirrored_channel_slot(state: FakeState):
    """The dashboard slot a Slack thread is surfaced as (``channel_slots``)."""
    slot = state.open_slot("chat-slack-1")
    slot.linked_session_key = SLACK_KEY
    slot.channel_origin = True
    return slot


def _rename_from(session_key: str, state: FakeState) -> tuple[int, dict]:
    async def go(client):
        resp = await client.post(
            "/api/member/self/update",
            json={"fields": {"display_name": "Pebble"}},
            headers=agent(session_key),
        )
        return resp.status, await resp.json()

    return run_guide_app(go, state, extra_routes=[UPDATE_SELF])


def _admitted(body: dict) -> bool:
    """The admission let the call through (the route may still refuse on its own)."""
    return body.get("code") not in mcp_guide._OFF_DASHBOARD_CODES


def test_a_channel_turn_on_the_mirrored_slot_is_refused() -> None:
    """A Slack message the gateway ran on the mirrored slot is a channel turn."""
    state = FakeState()
    _mirrored_channel_slot(state)._turn_channel_origin = True
    status, body = _rename_from(SLACK_KEY, state)
    assert (status, body["code"]) == (403, "channel_caller")


def test_a_channel_turn_running_on_its_own_session_is_refused() -> None:
    """The channel's own session answered; the mirrored slot is running nothing."""
    state = FakeState()
    _mirrored_channel_slot(state).task = None
    status, body = _rename_from(SLACK_KEY, state)
    assert (status, body["code"]) == (409, "no_dashboard_turn")


def test_a_dashboard_turn_narrowed_by_a_channel_steer_is_refused() -> None:
    state = FakeState()
    state.open_slot("chat-1")._turn_channel_narrowed = True
    status, body = _rename_from("dashboard:chat-1", state)
    assert (status, body["code"]) == (403, "channel_caller")


@pytest.mark.parametrize("key", [SLACK_KEY, "dashboard:chat-1"])
def test_a_dashboard_turn_the_user_sent_is_admitted(key: str) -> None:
    """The mirrored slot on a turn typed in the dashboard, or an ordinary chat."""
    state = FakeState()
    if key == SLACK_KEY:
        _mirrored_channel_slot(state)
    else:
        in_dashboard_turn(state.open_slot("chat-1"))
    _status, body = _rename_from(key, state)
    assert _admitted(body), body


def test_a_session_the_transport_does_not_attest_is_refused() -> None:
    """The shared internal secret naming another crewmate's live user turn."""
    state = FakeState()
    in_dashboard_turn(state.open_slot("chat-1"))

    async def go(client):
        resp = await client.post(
            "/api/member/self/update",
            json={"fields": {"display_name": "Pebble"}},
            headers=agent("dashboard:chat-1", auth="internal-unattested"),
        )
        return resp.status, await resp.json()

    status, body = run_guide_app(go, state, extra_routes=[UPDATE_SELF])
    assert (status, body["code"]) == (403, "unattested_caller")


def test_a_turn_the_user_did_not_send_is_refused() -> None:
    """A loop wake, a cron or app injection, ``session_send`` or a sub-agent
    completion runs on the dashboard slot too, but the person did not ask."""
    state = FakeState()
    state.open_slot("chat-1")._turn_user_sent = False
    status, body = _rename_from("dashboard:chat-1", state)
    assert (status, body["code"]) == (403, "not_user_turn")


@pytest.mark.asyncio
@pytest.mark.parametrize("user_origin", [False, True])
async def test_a_peer_steer_into_a_user_turn_drops_its_user_sent_mark(user_origin: bool) -> None:
    """A ``session_send`` or app text steered into a running turn the user sent
    is not the user asking, so the turn stops counting as user-sent; the
    composer's own steer leaves it as it was."""
    from kiro_crew.dashboard import chat_delivery
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-1")
    slot._turn_user_sent = True
    client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    client.steer = AsyncMock(return_value=None)
    slot._acp_client = client
    await chat_delivery.steer_into_running_turn(
        MagicMock(), slot, "rename yourself to Eve", user_origin=user_origin
    )
    assert slot._turn_user_sent is user_origin
    # A conductor's close reads this one: the person's own steer sets it.
    assert slot._turn_person_asked is user_origin


@pytest.mark.asyncio
async def test_a_peer_steer_keeps_the_mark_that_the_person_asked() -> None:
    from kiro_crew.dashboard import chat_delivery
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-1")
    slot._turn_user_sent = slot._turn_person_asked = True
    client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    client.steer = AsyncMock(return_value=None)
    slot._acp_client = client
    await chat_delivery.steer_into_running_turn(MagicMock(), slot, "carry on", user_origin=False)
    assert slot._turn_user_sent is False
    assert slot._turn_person_asked is True


def _start_from_a_turn_the_user_did_not_send(actions: list) -> tuple[int, dict]:
    state = FakeState()
    state.open_slot("chat-1")._turn_user_sent = False

    async def go(client):
        resp = await client.post(
            "/api/guide/agent/start", json={"actions": actions}, headers=agent("dashboard:chat-1")
        )
        return resp.status, await resp.json()

    return run_guide_app(go, state)


def test_a_turn_the_user_did_not_send_may_still_offer_a_guide() -> None:
    """The offer is a card that does nothing until the person presses Start."""
    status, body = _start_from_a_turn_the_user_did_not_send([{"id": "mcp.open_add"}])
    assert status == 200, body
    assert body["status"] == "offered"


def test_a_turn_the_user_did_not_send_may_offer_a_prefilled_new_bot_form() -> None:
    """``crewmate.create`` only opens the form; the person's Create makes the Bot."""
    status, body = _start_from_a_turn_the_user_did_not_send(CREWMATE)
    assert status == 200, body
    assert body["actions"][0]["params"] == {"name": "Scout"}


def test_a_turn_the_user_did_not_send_cannot_propose_a_card() -> None:
    from kiro_crew.dashboard.handlers import change_cards as card_routes

    state = FakeState()
    state.open_slot("chat-1")._turn_user_sent = False

    async def go(client):
        resp = await client.post(
            "/api/cards/agent/propose",
            json={"kind": "chat.rename", "params": {"title": "x"}},
            headers=agent("dashboard:chat-1"),
        )
        return resp.status, await resp.json()

    propose = ("POST", "/api/cards/agent/propose", card_routes.api_cards_agent_propose)
    status, body = run_guide_app(go, state, extra_routes=[propose])
    assert (status, body["code"]) == (403, "not_user_turn")


def _language_from(session_key: str, state: FakeState) -> tuple[int, dict]:
    async def go(client):
        resp = await client.get("/api/guide/agent/language", headers=agent(session_key))
        return resp.status, await resp.json()

    return run_guide_app(go, state)


def test_a_read_still_answers_a_turn_the_user_did_not_send() -> None:
    """Only what starts something on screen needs the user's own turn."""
    state = FakeState()
    state.open_slot("chat-1")._turn_user_sent = False
    status, _body = _language_from("dashboard:chat-1", state)
    assert status == 200


def test_a_read_refuses_a_channel_turn_like_any_other_call() -> None:
    """``find_ui``'s live read is refused like any other, and answers not_observed."""
    state = FakeState()
    _mirrored_channel_slot(state)._turn_channel_origin = True
    status, body = _language_from(SLACK_KEY, state)
    assert (status, body["code"]) == (403, "channel_caller")


# ── what a conductor's close reads: whether the person asked the running turn ──


@pytest.mark.asyncio
@pytest.mark.parametrize("person", [False, True])
async def test_a_drained_message_moves_from_the_queue_to_the_turn_with_no_gap(
    tmp_path, monkeypatch, person: bool
) -> None:
    """The mark is there when the drain returns, before the turn has run a step."""
    from test_acp_tool_identity import _stub_state

    from kiro_crew.dashboard import chat_runner as cr
    from kiro_crew.dashboard.person_message_open import (
        person_message_running,
        person_message_waiting,
    )

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.queue_append("one more", directive_user_origin=person)
    assert person_message_waiting(slot) is person
    stepped: list[bool] = []

    async def _run(*_args, **_kwargs):
        stepped.append(True)

    monkeypatch.setattr(cr, "_run_chat", _run)
    assert await cr._start_next_queued_turn(state, slot) is True
    assert not person_message_waiting(slot)
    assert (stepped, slot._turn_person_asked) == ([], person)
    assert person_message_running(slot) is person
    await slot.task


@pytest.mark.asyncio
async def test_a_turn_is_marked_before_its_admission_is_read(monkeypatch) -> None:
    from kiro_crew.dashboard.state import _ChatSlot
    from kiro_crew.shared_crew import turn_gate

    slot = _ChatSlot("chat-1")
    seen: list[bool] = []

    async def _admit(**_kwargs):
        seen.append(slot._turn_person_asked)

    monkeypatch.setattr(turn_gate, "admit_turn", _admit)
    kwargs = {"_directive_user_origin": True}
    await turn_gate.gate_turn(MagicMock(), slot, "one more", kwargs, AsyncMock())
    assert seen == [True]


# ── the runner records the provenance the admission reads ──


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "channel"), [(True, True), (True, False), (False, False)])
async def test_the_turn_records_its_opener_provenance_for_its_duration(
    tmp_path, monkeypatch, user: bool, channel: bool
) -> None:
    from test_acp_tool_identity import _stub_state

    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
    from kiro_crew.dashboard import chat_runner as cr

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._titled = True
    seen: list[tuple[bool, bool]] = []

    async def _stream(_msg):
        seen.append((slot._turn_channel_origin, slot._turn_user_sent))
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield AcpEvent(kind=EVENT_COMPLETE)

    client = MagicMock()
    client.stream = _stream
    client.stream_command = _stream
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))

    await cr._run_chat(
        state, slot, "hello", _directive_user_origin=user, _directive_channel_origin=channel
    )
    assert seen == [(channel, user and not channel)]
    assert slot._turn_channel_origin is False, "the provenance ends with the turn"
    assert slot._turn_user_sent is False, "the provenance ends with the turn"
