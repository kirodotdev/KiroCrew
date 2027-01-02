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

from kiro_crew import change_card_asks, mcp_guide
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


def _propose_from(
    state: FakeState, session_key: str = "dashboard:chat-1", auth: str = "internal"
) -> tuple[int, dict]:
    from kiro_crew.dashboard.handlers import change_cards as card_routes

    async def go(client):
        resp = await client.post(
            "/api/cards/agent/propose",
            json={"kind": "chat.rename", "params": {"title": "x"}},
            headers=agent(session_key, auth),
        )
        return resp.status, await resp.json()

    propose = ("POST", "/api/cards/agent/propose", card_routes.api_cards_agent_propose)
    return run_guide_app(go, state, extra_routes=[propose])


def test_a_turn_the_user_did_not_send_cannot_propose_a_card() -> None:
    state = FakeState()
    state.open_slot("chat-1")._turn_user_sent = False
    status, body = _propose_from(state)
    assert (status, body["code"]) == (403, "not_user_turn")


# ── who may ask for a change card: never automation (rfc-agent-self-change) ──


def _hidden_turn(state: FakeState, key: str = "chat-1", **marks: object):
    """A turn running in *key* that the person did not send, with the marks its opener left."""
    slot = state.open_slot(key)
    slot._turn_user_sent = False
    for name, value in marks.items():
        setattr(slot, name, value)
    return slot


def _a_cron_run(state: FakeState) -> tuple[str, str]:
    state.open_slot("cron-job-1")
    return "dashboard:cron-job-1", "internal"


def _a_workflow_step(state: FakeState) -> tuple[str, str]:
    state.open_slot("workflow-run-1")
    return "dashboard:workflow-run-1", "internal"


def _a_job_wake(state: FakeState) -> tuple[str, str]:
    _hidden_turn(state, _turn_job_wake=True)
    return "dashboard:chat-1", "internal"


def _a_loop_or_nudge_wake(state: FakeState) -> tuple[str, str]:
    _hidden_turn(state, _turn_row={"role": "nudge", "meta": {"nudge": {"kind": "loop"}}})
    return "dashboard:chat-1", "internal"


def _a_sub_agent(state: FakeState) -> tuple[str, str]:
    state.open_slot("chat-1")
    return "subagent:abc123", "internal"


def _a_conductors_worker(state: FakeState) -> tuple[str, str]:
    # The conductor's ``session_send`` opened this turn in its worker's chat.
    relay = {"relay": {"from": "dashboard:chat-root"}}
    _hidden_turn(state, "chat-worker", _turn_row={"role": "user", "meta": relay})
    return "dashboard:chat-worker", "internal"


def _a_bot_check_in(state: FakeState) -> tuple[str, str]:
    from kiro_crew import members as members_mod

    slot = _hidden_turn(state, "member-scout", _turn_goal_checkin=True)
    slot.mode = members_mod.DM_SLOT_MODE
    slot.agent = "scout"
    return "dashboard:member-scout", "internal"


def _an_mcp_event_wake(state: FakeState) -> tuple[str, str]:
    _hidden_turn(state, _turn_row={"role": "inject", "meta": {"injectKind": "resource"}})
    return "dashboard:chat-1", "internal"


def _a_webhook_wake(state: FakeState) -> tuple[str, str]:
    _hidden_turn(state, _turn_row={"role": "inject", "meta": {"injectKind": "webhook"}})
    return "dashboard:chat-1", "internal"


def _a_dashboard_cards_reply(state: FakeState) -> tuple[str, str]:
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY

    _hidden_turn(state, _turn_row={"role": "user", "meta": {CARD_ORIGIN_META_KEY: True}})
    return "dashboard:chat-1", "internal"


def _an_app(state: FakeState) -> tuple[str, str]:
    state.open_slot("chat-1")
    return "dashboard:chat-1", "internal-app"


@pytest.mark.parametrize(
    ("make", "code"),
    [
        (_a_cron_run, "unattended_caller"),
        (_a_workflow_step, "unattended_caller"),
        (_a_job_wake, "not_user_turn"),
        (_a_loop_or_nudge_wake, "not_user_turn"),
        (_a_sub_agent, "subagent_caller"),
        (_a_conductors_worker, "not_user_turn"),
        (_a_bot_check_in, "not_user_turn"),
        (_an_mcp_event_wake, "not_user_turn"),
        (_a_webhook_wake, "not_user_turn"),
        (_a_dashboard_cards_reply, "not_user_turn"),
        (_an_app, "app_caller"),
    ],
)
def test_every_automation_turn_is_refused_a_card_with_its_code(make, code: str) -> None:
    state = FakeState()
    session_key, auth = make(state)
    status, body = _propose_from(state, session_key, auth)
    assert (status, body["code"]) == (403, code)


@pytest.mark.parametrize("code", sorted(change_card_asks.NO_PERSON_ASKED_CODES))
def test_the_agent_reads_that_a_person_has_to_ask(
    monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    """The four automation refusals are said as one sentence by each card tool."""
    from kiro_crew import mcp_mate

    reply = {"error": "only a message the user sent in the dashboard can start this", "code": code}
    for module in (mcp_guide, mcp_mate):
        monkeypatch.setattr(module, "_strict_session_key", lambda: ("dashboard:c", ""))
        monkeypatch.setattr(module, "_post", lambda *a, **k: dict(reply))
    out = mcp_guide._call_tool_inner("propose_change", {"kind": "setting.change", "params": {}})
    assert out.startswith("Error: " + change_card_asks.NO_PERSON_ASKED), out
    out = mcp_mate._call_tool_inner("set_model", {"model": "auto"})
    assert out.startswith("Error: " + change_card_asks.NO_PERSON_ASKED), out


def test_the_server_and_hook_cards_say_the_same_sentence() -> None:
    from kiro_crew.dashboard.handlers import request_hook, template_server_request

    for table in (template_server_request._CALLER_REFUSALS, request_hook._CALLER_REFUSALS):
        for code in change_card_asks.NO_PERSON_ASKED_CODES:
            assert table[code] == change_card_asks.NO_PERSON_ASKED


# ── the turn that continues a person's card request ──


def _continuing(state: FakeState, store, *card_ids: str, key: str = "chat-1", **marks: object):
    """*key* runs the gateway's turn after a press of *card_ids* (``card_continuation``)."""
    from kiro_crew.dashboard.chat_utils_injected_rows import CARD_IDS_META_KEY

    state._change_card_store = store
    row = {"role": "inject", "meta": {"injectKind": "card_result", CARD_IDS_META_KEY: card_ids}}
    return _hidden_turn(state, key, _turn_row=row, **marks)


def _card_store(*, raised_on_person_turn: bool, slot_key: str = "chat-1"):
    from change_cards_helpers import Clock, _propose

    from kiro_crew.dashboard.change_cards import CardStore

    store = CardStore(None, clock=Clock())
    rec = _propose(store, slot_key=slot_key, raised_on_person_turn=raised_on_person_turn)
    return store, rec["id"]


def test_a_card_result_turn_may_raise_the_next_card() -> None:
    state = FakeState()
    store, card_id = _card_store(raised_on_person_turn=True)
    _continuing(state, store, card_id)
    _status, body = _propose_from(state)
    assert _admitted(body), body


@pytest.mark.parametrize(
    "case", ["no person asked", "another chat's card", "no such card", "no card named"]
)
def test_a_card_result_turn_of_a_card_no_person_asked_for_is_refused(case: str) -> None:
    state = FakeState()
    store, card_id = _card_store(
        raised_on_person_turn=case != "no person asked",
        slot_key="chat-2" if case == "another chat's card" else "chat-1",
    )
    ids = {"no such card": ("cc_unknown12345",), "no card named": ()}.get(case, (card_id,))
    _continuing(state, store, *ids)
    status, body = _propose_from(state)
    assert (status, body["code"]) == (403, "not_user_turn")


def test_a_continuation_another_voice_steered_into_is_refused() -> None:
    """A peer's ``session_send`` or an app's text steered into the turn."""
    state = FakeState()
    store, card_id = _card_store(raised_on_person_turn=True)
    _continuing(state, store, card_id, _turn_foreign_steered=True)
    status, body = _propose_from(state)
    assert (status, body["code"]) == (403, "not_user_turn")


def test_the_continuation_still_runs_no_other_operation_only_a_person_may() -> None:
    """It may raise the next card; renaming the Bot, as any person-only call, stays refused."""
    state = FakeState()
    store, card_id = _card_store(raised_on_person_turn=True)
    _continuing(state, store, card_id)
    status, body = _rename_from("dashboard:chat-1", state)
    assert (status, body["code"]) == (403, "not_user_turn")


@pytest.mark.parametrize("chat", ["plain", "conductor", "bot"])
@pytest.mark.parametrize("turn", ["person", "continuation", "hidden"])
def test_a_conductor_chat_and_a_bot_thread_ask_the_same_way_as_a_plain_chat(
    chat: str, turn: str
) -> None:
    from kiro_crew import crew_mode
    from kiro_crew import members as members_mod

    key = {"plain": "chat-1", "conductor": "chat-root", "bot": "member-scout"}[chat]
    state = FakeState()
    store, card_id = _card_store(raised_on_person_turn=True, slot_key=key)
    if turn == "continuation":
        slot = _continuing(state, store, card_id, key=key)
    elif turn == "hidden":
        slot = _hidden_turn(state, key)
    else:
        slot = state.open_slot(key)
    if chat == "conductor":
        slot.agent = "conductor"
        setattr(slot, crew_mode.STAMP_FIELD, "conductor")
    elif chat == "bot":
        slot.mode = members_mod.DM_SLOT_MODE
        slot.agent = "scout"
    status, body = _propose_from(state, f"dashboard:{key}")
    if turn == "hidden":
        assert (status, body["code"]) == (403, "not_user_turn")
    else:
        assert _admitted(body), body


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
