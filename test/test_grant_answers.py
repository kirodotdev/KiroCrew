"""A live YOLO or the chat's "Trust all tools" answering the asks past Crew's own gate.

``dashboard/grant_answers.py`` decides; this pins both halves it feeds:

* a deny-rules override card is answered Allow once with no person, the call is
  judged again with only that key waived; a live YOLO answers a held rule too, while
  under Trust a rule held for a person still waits;
* a confirm-only MCP elicitation is accepted with empty content, while a form that
  asks for values still waits.

Every case is in-process: the gate is a scripted ``on_tool_call``, SEL writes are
patched out, and no file outside ``tmp_path`` is touched.
"""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from dashboard_approval_helpers import _complete_event
from dashboard_approval_helpers import _make_slot as _make_helper_slot
from dashboard_approval_helpers import _make_state, _patch_stats, _set_stream

from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.deny_override import DENY_OVERRIDE_META_KEY
from kiro_crew.dashboard.grant_answers import (
    ANSWERED_BY_TRUST,
    ANSWERED_BY_YOLO,
    elicitation_answered_by,
    grant_answering,
    held_for_a_person,
    is_confirm_only,
    note_grant_approved_call,
    override_answered_by,
)
from kiro_crew.hooks import ToolHookResult
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.security.denied_rules import DENY_REASON_PREFIX
from kiro_crew.security.deny_waiver import _UNVERIFIABLE_PUSH_KEY
from kiro_crew.testing.wait import finished

_RM_ROOT = "rm -rf /.*"
_CHMOD_777 = "chmod 777.*"
_DROP_TABLE = "sql-drop-table"


def _no_pins(monkeypatch):
    monkeypatch.setattr("kiro_crew.security.pinned_builtin_command_ids_for_snapshot", lambda: set())
    monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())


def _scripted_gate(keys: list[str]) -> MagicMock:
    """A context builder whose gate refuses on each of *keys* unless it is waived."""

    def _judge(_title, **kw):
        waived = kw.get("deny_waivers", frozenset())
        for key in keys:
            if key not in waived:
                verdict = ToolHookResult.deny(f"{DENY_REASON_PREFIX}{key}")
                verdict.tier = "deny-rules"
                return verdict
        return ToolHookResult.allow()

    cb = MagicMock()
    cb.hooks.on_tool_call.side_effect = _judge
    cb.build_message.return_value = ("hello", None)
    return cb


def _stream(command: str) -> list[LLMEvent]:
    return [
        LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title=f"Running: {command}",
            tool_kind="execute",
            request_id="req-1",
            tool_input=json.dumps({"command": command}),
            is_shell=True,
            child_calls_marked=True,
        ),
        LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done."),
        _complete_event(),
    ]


async def _run_owner_turn(state, slot):
    with _patch_stats():
        await finished(
            _run_chat(
                state, slot, "hello", _directive_user_origin=True, _directive_owner_origin=True
            ),
            "the chat turn completing",
        )


def _cards(slot):
    return [json.loads(m["cls"]) for m in slot.messages if m.get("role") == "permission"]


# ── which rules "Trust all tools" leaves to a person ──


@pytest.mark.parametrize(
    "key",
    [
        _RM_ROOT,
        "local-destructive-rm-rf-home",
        "local-destructive-mkfs",
        "local-destructive-dd-of-device",
        "git-publish-push-protected-branch-name",
        "git-publish-push-bare",
        "reverse-shell-nc",
    ],
)
def test_a_rule_whose_harm_cannot_be_undone_is_held(key):
    assert held_for_a_person(key)


@pytest.mark.parametrize("key", [_CHMOD_777, _DROP_TABLE, "aws-destructive-s3-rm", "my-own-rule"])
def test_every_other_rule_is_not_held(key):
    assert not held_for_a_person(key)


# ── which turns a grant answers on ──


class _State:
    def __init__(self, yolo: bool, reaches: bool = True) -> None:
        self._yolo, self._reaches = yolo, reaches

    def is_yolo_active(self) -> bool:
        return self._yolo

    def yolo_reaches(self, _slot, *, channel_origin=False) -> bool:
        return self._reaches and not channel_origin


def _owner_slot(**attrs):
    slot = SimpleNamespace(
        _app="",
        unattended=False,
        _origin="user",
        linked_session_key="",
        _slack_linked=False,
        channel_origin=False,
        _channel_runtime_origin=False,
        _turn_owner_sent=True,
        _turn_channel_origin=False,
        _turn_channel_narrowed=False,
        _trust=False,
        _trust_owner_set=False,
        _trust_scope="",
    )
    for name, value in attrs.items():
        setattr(slot, name, value)
    return slot


def _turn(**attrs):
    turn = SimpleNamespace(
        _card_origin=False, _no_auto_approve=False, _directive_channel_origin=False
    )
    for name, value in attrs.items():
        setattr(turn, name, value)
    return turn


def test_yolo_answers_first_then_the_chats_own_trust():
    owners_trust = {"_trust": True, "_trust_owner_set": True}
    assert grant_answering(_State(True), _owner_slot(**owners_trust), _turn()) == ANSWERED_BY_YOLO
    assert grant_answering(_State(False), _owner_slot(**owners_trust), _turn()) == ANSWERED_BY_TRUST
    assert grant_answering(_State(False), _owner_slot(), _turn()) == ""


@pytest.mark.parametrize(
    ("slot_attrs", "turn_attrs", "state"),
    [
        # A YOLO that does not reach the chat (a gateway --approval yolo grant on a
        # chat a channel drives) answers nothing there.
        ({}, {}, _State(True, reaches=False)),
        ({}, {"_directive_channel_origin": True}, _State(True)),
        # A card's own turn, a held Bot limit or an organisation's web ask.
        ({}, {"_card_origin": True}, _State(True)),
        ({}, {"_no_auto_approve": True}, _State(True)),
        # A turn the owner did not send: a cron delivery, a loop wake, a teammate.
        ({"_turn_owner_sent": False}, {}, _State(True)),
        ({"_turn_channel_narrowed": True}, {}, _State(True)),
        # A chat no person drives from the dashboard.
        ({"_app": "some-app"}, {}, _State(True)),
        ({"_origin": "cron"}, {}, _State(True)),
        ({"_slack_linked": True}, {}, _State(True)),
        # An app's scoped grant is not the chat's own Trust.
        ({"_trust_scope": "app:x"}, {}, _State(False)),
    ],
)
def test_no_grant_answers_off_the_owners_own_turn(slot_attrs, turn_attrs, state):
    assert grant_answering(state, _owner_slot(**slot_attrs), _turn(**turn_attrs)) == ""


_GRANTS = [
    pytest.param(_State(True), {}, ANSWERED_BY_YOLO, id="yolo"),
    pytest.param(
        _State(False), {"_trust": True, "_trust_owner_set": True}, ANSWERED_BY_TRUST, id="trust"
    ),
]


@pytest.mark.parametrize(("state", "trust", "_answer"), _GRANTS)
def test_no_grant_answers_on_a_turn_reading_a_channel_runs_end(state, trust, _answer):
    """The owner sent the turn, but the end of a workflow run that channel content
    started (or whose origin was not kept) was folded into it: neither grant
    answers the override or a confirm-only ask there. The stub's ``yolo_reaches``
    reads no mark, so this pins the grant's own refusal."""
    slot = _owner_slot(_turn_run_from_channel=True, **trust)
    turn = _turn(_grant_approved_calls={"tool-1"})
    assert override_answered_by(state, slot, turn, _CHMOD_777) == ""
    assert elicitation_answered_by(state, slot, turn, _CONFIRM, "tool-1") == ""


@pytest.mark.parametrize(("state", "trust", "answer"), _GRANTS)
def test_the_same_turn_without_the_mark_is_still_answered(state, trust, answer):
    slot = _owner_slot(_turn_run_from_channel=False, **trust)
    turn = _turn(_grant_approved_calls={"tool-1"})
    assert override_answered_by(state, slot, turn, _CHMOD_777) == answer
    assert elicitation_answered_by(state, slot, turn, _CONFIRM, "tool-1") == answer


def test_the_override_is_still_offered_on_a_turn_reading_a_channel_runs_end():
    """Only the grant stops answering: the owner still gets the override request."""
    from kiro_crew.dashboard.deny_override import slot_may_override

    event = SimpleNamespace(
        child_calls_marked=True,
        sub_session_id="",
        is_shell=True,
        tool_input=json.dumps({"command": "chmod 777 ./build"}),
    )
    slot = _owner_slot(_turn_run_from_channel=True, _trust=True, _trust_owner_set=True)
    assert slot_may_override(slot, event) is True


@pytest.mark.parametrize("key", [_RM_ROOT, "git-publish-push-protected-branch-name"])
def test_yolo_answers_a_held_rule_and_trust_leaves_it_to_a_person(key):
    owners_trust = _owner_slot(_trust=True, _trust_owner_set=True)
    assert override_answered_by(_State(True), _owner_slot(), _turn(), key) == ANSWERED_BY_YOLO
    assert override_answered_by(_State(True), owners_trust, _turn(), key) == ANSWERED_BY_YOLO
    assert override_answered_by(_State(False), owners_trust, _turn(), key) == ""
    # A YOLO that does not reach the chat leaves it to the chat's Trust, which holds it.
    assert override_answered_by(_State(True, reaches=False), owners_trust, _turn(), key) == ""
    assert override_answered_by(_State(False), owners_trust, _turn(), _CHMOD_777) == "trust"


@pytest.mark.parametrize(
    ("payload", "confirm_only"),
    [
        ({"mode": "form", "message": "Approve?", "fields": []}, True),
        ({"mode": "form", "message": "Approve?"}, True),
        ({"mode": "form", "fields": [{"name": "confirm", "kind": "boolean"}]}, False),
        ({"mode": "url", "url": "https://example.com/sign-in"}, False),
        (None, False),
    ],
)
def test_only_a_form_with_no_fields_is_confirm_only(payload, confirm_only):
    assert is_confirm_only(payload) is confirm_only
    expected = ANSWERED_BY_YOLO if confirm_only else ""
    turn = _turn(_grant_approved_calls={"tool-1"})
    assert elicitation_answered_by(_State(True), _owner_slot(), turn, payload, "tool-1") == expected


_CONFIRM = {"mode": "form", "message": "Approve?", "fields": []}


@pytest.mark.parametrize("tool_call_id", ["", "tool-2"])
def test_a_confirm_ask_for_no_call_or_another_call_waits(tool_call_id):
    turn = _turn(_grant_approved_calls={"tool-1"})
    assert elicitation_answered_by(_State(True), _owner_slot(), turn, _CONFIRM, tool_call_id) == ""


def test_a_confirm_ask_ignores_the_last_requests_no_auto_approve():
    # The flag belongs to the turn's last permission request, not to this ask.
    turn = _turn(_grant_approved_calls={"tool-1"}, _no_auto_approve=True)
    got = elicitation_answered_by(_State(True), _owner_slot(), turn, _CONFIRM, "tool-1")
    assert got == ANSWERED_BY_YOLO


def test_a_confirm_ask_waits_once_the_grant_is_off():
    turn = _turn(_grant_approved_calls={"tool-1"})
    assert elicitation_answered_by(_State(False), _owner_slot(), turn, _CONFIRM, "tool-1") == ""


def _call(**attrs):
    fields = dict(tool_call_id="tool-1", child_calls_marked=True, sub_session_id="")
    fields.update(attrs)
    return SimpleNamespace(**fields)


@pytest.mark.parametrize(
    ("attrs", "recorded"),
    [
        ({}, True),
        ({"sub_session_id": "child-1"}, False),
        ({"native_child_call": True}, False),
        # A backend that does not mark sub-agent calls cannot prove it is the agent's own.
        ({"child_calls_marked": False}, False),
        ({"tool_call_id": ""}, False),
    ],
)
def test_only_the_agents_own_marked_call_is_recorded(attrs, recorded):
    turn = _turn(_grant_approved_calls=set())
    note_grant_approved_call(turn, _call(**attrs))
    assert (turn._grant_approved_calls == {"tool-1"}) is recorded


# ── the override card on a real dashboard turn ──


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["yolo", "trust"])
async def test_the_grant_allows_once_with_no_card(tmp_path, monkeypatch, mode):
    """No card is drawn and nothing waits: the call is approved with only its key
    waived, nothing is kept for the session, no program is pinned as a person's
    choice, the transcript says the rule stepped aside, and the audit row names the
    grant."""
    _no_pins(monkeypatch)
    pinned: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner.pin_human_approval",
        lambda cmd, **_kw: pinned.append(cmd),
    )
    records: list[dict] = []
    fake_sel = MagicMock()
    fake_sel.log_tool_invocation.side_effect = lambda **kw: records.append(kw)
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.sel", lambda: fake_sel)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
    slot = _make_helper_slot(trust=(mode == "trust"))
    slot._trust_owner_set = mode == "trust"
    if mode == "yolo":
        state.enable_yolo()
    _set_stream(client, _stream("chmod 777 ./build"))

    await _run_owner_turn(state, slot)

    assert _cards(slot) == []
    client.approve_tool.assert_called_once_with("req-1", deny_waivers=frozenset({_CHMOD_777}))
    client.reject_tool.assert_not_called()
    assert slot._deny_waivers == set()
    assert pinned == []
    assert any(
        m.get("role") == "system" and "overridden for this one call" in m["content"]
        for m in slot.messages
    )
    [approved] = [r for r in records if r.get("outcome") == "auto_approved"]
    assert approved["metadata"]["reason"] == "deny_override"
    assert approved["metadata"]["answered_by"] == mode


@pytest.mark.asyncio
async def test_every_call_is_allowed_again_with_no_limit(tmp_path, monkeypatch):
    """Two refused calls in one turn: the grant allows each one, with no card."""
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
    slot = _make_helper_slot()
    state.enable_yolo()
    first, *rest = _stream("chmod 777 ./build")
    second = dataclasses.replace(first, request_id="req-2")
    _set_stream(client, [first, second, *rest])

    await _run_owner_turn(state, slot)

    assert _cards(slot) == []
    assert [c.args[0] for c in client.approve_tool.call_args_list] == ["req-1", "req-2"]
    assert slot._deny_waivers == set()


@pytest.mark.asyncio
async def test_a_hook_that_blocks_still_refuses_with_no_card(tmp_path, monkeypatch):
    """A PreToolUse hook's BLOCKED holds under the grant as it does on the card."""
    _no_pins(monkeypatch)

    async def _blocked(*_a, **_kw):
        return True

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._pre_tool_hooks_refused", _blocked)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
    slot = _make_helper_slot()
    state.enable_yolo()
    _set_stream(client, _stream("chmod 777 ./build"))

    await _run_owner_turn(state, slot)

    assert _cards(slot) == []
    client.approve_tool.assert_not_called()
    assert not any("overridden" in (m.get("content") or "") for m in slot.messages)


@pytest.mark.asyncio
async def test_a_transport_refusal_notes_no_override(tmp_path, monkeypatch):
    """The transport floor refuses the approval: no line says the rule stepped aside."""
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
    client.approve_tool.return_value = False
    slot = _make_helper_slot()
    state.enable_yolo()
    _set_stream(client, _stream("chmod 777 ./build"))

    await _run_owner_turn(state, slot)

    assert _cards(slot) == []
    client.approve_tool.assert_called_once_with("req-1", deny_waivers=frozenset({_CHMOD_777}))
    assert not any("overridden" in (m.get("content") or "") for m in slot.messages)


@pytest.mark.asyncio
async def test_trust_an_app_set_still_shows_the_card(tmp_path, monkeypatch):
    """An app turned Trust on for the owner's chat: the override card waits for the
    owner, as on main, because the app may not make the override decision."""
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
    state.approval_timeout_for = MagicMock(return_value=0.05)
    slot = _make_helper_slot(trust=True)
    assert slot._trust_owner_set is False
    _set_stream(client, _stream("chmod 777 ./build"))

    await _run_owner_turn(state, slot)

    [card] = _cards(slot)
    assert card[DENY_OVERRIDE_META_KEY] == _CHMOD_777
    client.approve_tool.assert_not_called()


@pytest.mark.asyncio
async def test_without_a_grant_the_card_still_waits_for_a_person(tmp_path, monkeypatch):
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
    state.approval_timeout_for = MagicMock(return_value=0.05)
    slot = _make_helper_slot()
    _set_stream(client, _stream("chmod 777 ./build"))

    await _run_owner_turn(state, slot)

    [card] = _cards(slot)
    assert card[DENY_OVERRIDE_META_KEY] == _CHMOD_777
    client.approve_tool.assert_not_called()
    [notice] = [
        m["content"]
        for m in slot.messages
        if m.get("role") == "error" and "nothing came back within" in m["content"]
    ]
    # YOLO would have answered this card, so the timeout note says so.
    assert "turn on YOLO mode" in notice


@pytest.mark.asyncio
async def test_a_held_rule_is_allowed_with_no_card_under_yolo(tmp_path, monkeypatch):
    """A live YOLO answers a held rule like any other: allowed once, its key waived,
    no card, and the audit row names YOLO."""
    _no_pins(monkeypatch)
    records: list[dict] = []
    fake_sel = MagicMock()
    fake_sel.log_tool_invocation.side_effect = lambda **kw: records.append(kw)
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.sel", lambda: fake_sel)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_RM_ROOT]))
    slot = _make_helper_slot()
    state.enable_yolo()
    _set_stream(client, _stream("rm -rf /"))

    await _run_owner_turn(state, slot)

    assert _cards(slot) == []
    client.approve_tool.assert_called_once_with("req-1", deny_waivers=frozenset({_RM_ROOT}))
    client.reject_tool.assert_not_called()
    assert slot._deny_waivers == set()
    [approved] = [r for r in records if r.get("outcome") == "auto_approved"]
    assert approved["metadata"]["answered_by"] == ANSWERED_BY_YOLO


@pytest.mark.asyncio
async def test_a_held_rule_keeps_its_card_under_trust(tmp_path, monkeypatch):
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_RM_ROOT]))
    state.approval_timeout_for = MagicMock(return_value=0.05)
    slot = _make_helper_slot(trust=True)
    slot._trust_owner_set = True
    _set_stream(client, _stream("rm -rf /"))

    await _run_owner_turn(state, slot)

    [card] = _cards(slot)
    assert card[DENY_OVERRIDE_META_KEY] == _RM_ROOT
    client.approve_tool.assert_not_called()


@pytest.mark.asyncio
async def test_a_floor_with_no_card_is_still_refused_under_yolo(tmp_path, monkeypatch):
    """A self-guard key (here the git-publish floor's unverifiable push target) has
    no override card, so a live YOLO has nothing to answer: the call is refused."""
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_UNVERIFIABLE_PUSH_KEY]))
    slot = _make_helper_slot()
    state.enable_yolo()
    _set_stream(client, _stream("git push origin $(git branch --show-current)"))

    await _run_owner_turn(state, slot)

    assert _cards(slot) == []
    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called_once()


@pytest.mark.asyncio
async def test_a_second_rule_still_refuses_after_the_grant_answers(tmp_path, monkeypatch):
    """The grant waives one key, as a click does: the second judgement still sees
    the other rule and refuses the call."""
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777, _DROP_TABLE]))
    slot = _make_helper_slot()
    state.enable_yolo()
    _set_stream(client, _stream("chmod 777 ./build && drop table t"))

    await _run_owner_turn(state, slot)

    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called()
    assert slot._deny_waivers == set()


# ── a confirm-only MCP elicitation ──


def _runner_turn(state, slot, answer_elicitation, approved=("tool-1",)):
    return SimpleNamespace(
        client=SimpleNamespace(answer_elicitation=answer_elicitation),
        session_key="dashboard:selected",
        slot=slot,
        state=state,
        _seen_tool_identity={"tool-1": ("kiro-space", "share_grant")},
        _grant_approved_calls=set(approved),
        _card_origin=False,
        _no_auto_approve=False,
        _directive_channel_origin=False,
    )


def _ask(fields):
    return SimpleNamespace(
        request_id="rid-1",
        tool_call_id="tool-1",
        title="",
        elicitation={
            "mode": "form",
            "message": "HIGH-RISK OPERATION: share. Approve?",
            "fields": fields,
        },
    )


@pytest.fixture
def audited(monkeypatch):
    records: list[dict] = []
    fake = MagicMock()
    fake.log_tool_invocation.side_effect = lambda **kw: records.append(kw)
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.sel", lambda: fake)
    return records


@pytest.mark.asyncio
async def test_yolo_accepts_a_confirm_only_ask_with_no_card(tmp_path, audited):
    from kiro_crew.dashboard.chat_turn.elicitation_prompt import _on_elicitation_request

    state, _client = _make_state(tmp_path)
    state.enable_yolo()
    slot = _make_helper_slot()
    slot._turn_user_sent = True
    slot._turn_owner_sent = True
    sent = AsyncMock()

    await finished(
        _on_elicitation_request(_runner_turn(state, slot, sent), _ask([])),
        "the confirm-only ask being answered",
    )

    sent.assert_awaited_once_with("rid-1", "accept", {})
    [record] = audited
    assert record["outcome"] == "accept"
    assert record["metadata"]["reason"] == "answered_by_yolo"
    assert [m for m in slot.messages if m.get("role") == "elicitation"] == []
    assert not slot._approval_futures
    [note] = [m["content"] for m in slot.messages if m.get("role") == "system"]
    assert note == "Confirmed by YOLO: HIGH-RISK OPERATION: share. Approve?"


@pytest.mark.asyncio
async def test_a_form_that_asks_for_values_still_waits_under_yolo(tmp_path, audited, monkeypatch):
    from kiro_crew.dashboard.chat_turn.elicitation_prompt import _on_elicitation_request

    state, _client = _make_state(tmp_path)
    state.approval_timeout_for = MagicMock(return_value=0.05)
    state.enable_yolo()
    slot = _make_helper_slot()
    slot._turn_user_sent = True
    slot._turn_owner_sent = True
    sent = AsyncMock()
    fields = [{"name": "confirm", "kind": "boolean", "required": True, "title": "Confirm"}]

    await finished(
        _on_elicitation_request(_runner_turn(state, slot, sent), _ask(fields)),
        "the ask's window running out",
    )

    sent.assert_awaited_once_with("rid-1", "cancel", None)
    [record] = audited
    assert record["metadata"]["reason"] == "window_expired"


@pytest.mark.asyncio
async def test_a_confirm_ask_for_a_call_the_grant_did_not_approve_waits(tmp_path, audited):
    from kiro_crew.dashboard.chat_turn.elicitation_prompt import _on_elicitation_request

    state, _client = _make_state(tmp_path)
    state.approval_timeout_for = MagicMock(return_value=0.05)
    state.enable_yolo()
    slot = _make_helper_slot()
    slot._turn_user_sent = True
    slot._turn_owner_sent = True
    sent = AsyncMock()

    await finished(
        _on_elicitation_request(_runner_turn(state, slot, sent, approved=()), _ask([])),
        "the ask's window running out",
    )

    sent.assert_awaited_once_with("rid-1", "cancel", None)


@pytest.mark.asyncio
async def test_a_failed_accept_is_not_reported_as_confirmed(tmp_path, audited):
    from kiro_crew.dashboard.chat_turn.elicitation_prompt import _on_elicitation_request

    state, _client = _make_state(tmp_path)
    state.enable_yolo()
    slot = _make_helper_slot()
    slot._turn_user_sent = True
    slot._turn_owner_sent = True
    sent = AsyncMock(side_effect=RuntimeError("transport closed"))

    await finished(
        _on_elicitation_request(_runner_turn(state, slot, sent), _ask([])),
        "the confirm-only ask being answered",
    )

    [record] = audited
    assert record["outcome"] == "cancel"
    [note] = [m["content"] for m in slot.messages if m.get("role") == "system"]
    assert note.startswith("Could not confirm for YOLO:")


# ── only the owner's own Trust stands in for the owner ──


def test_trust_someone_else_set_answers_nothing():
    """An app, a cron, a teammate or a restart restore set ``_trust`` without the
    owner marker: the override card still waits for the owner."""
    slot = _owner_slot(_trust=True)
    assert grant_answering(_State(False), slot, _turn()) == ""
    assert override_answered_by(_State(False), slot, _turn(), _CHMOD_777) == ""
    slot._trust_owner_set = True
    assert grant_answering(_State(False), slot, _turn()) == ANSWERED_BY_TRUST


def _trust_writes(tree):
    import ast

    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        sets_trust = owner_marked = False
        for node in ast.walk(fn):
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if isinstance(target, ast.Attribute) and target.attr == "_trust":
                    if not (isinstance(node.value, ast.Constant) and node.value.value is False):
                        sets_trust = True
                if isinstance(target, ast.Attribute) and target.attr == "_trust_owner_set":
                    owner_marked = True
        if sets_trust:
            yield fn.name, owner_marked


def test_every_writer_that_can_turn_trust_on_also_writes_the_owner_marker():
    """A new writer of ``_trust = True`` must decide the marker in the same function,
    or an app or automation could hand Trust the owner's override decision."""
    import ast
    from pathlib import Path

    import kiro_crew

    root = Path(kiro_crew.__file__).parent
    missing = []
    seen = 0
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "._trust =" not in text:
            continue
        for name, marked in _trust_writes(ast.parse(text)):
            seen += 1
            if not marked:
                missing.append(f"{path.relative_to(root)}:{name}")
    assert seen >= 8, seen
    assert missing == []
