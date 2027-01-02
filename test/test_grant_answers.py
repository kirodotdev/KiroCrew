"""A live YOLO or the chat's Trust answering the asks past Crew's own gate.

``dashboard/grant_answers.py`` decides; this pins both halves it feeds:

* a deny-rules override card is answered Allow once with no person, the call is
  judged again with only that key waived; Trust shows one card for a kind of rule and
  a yes to it lasts for the session, and a rule held for a person waits under both;
* a confirm-only MCP elicitation is accepted with empty content, while a form that
  asks for values still waits.

Every case is in-process: the gate is a scripted ``on_tool_call``, SEL writes are
patched out, and no file outside ``tmp_path`` is touched.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from dashboard_approval_helpers import _answer_approval, _complete_event
from dashboard_approval_helpers import _make_slot as _make_helper_slot
from dashboard_approval_helpers import _make_state, _patch_stats, _set_stream

from kiro_crew.dashboard import deferred_approvals
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.deny_override import DENY_OVERRIDE_META_KEY, DENY_OVERRIDE_ONCE
from kiro_crew.dashboard.grant_answers import (
    ANSWERED_BY_SESSION,
    ANSWERED_BY_TRUST,
    ANSWERED_BY_YOLO,
    TRUST_ANSWERS_META_KEY,
    YOLO_ANSWERS_META_KEY,
    YOLO_SWEPT_META_KEY,
    elicitation_answered_by,
    grant_answering,
    held_for_a_person,
    is_confirm_only,
    note_grant_approved_call,
    note_yolo_swept,
    override_answered_by,
    trust_would_answer,
    yolo_would_answer,
)
from kiro_crew.hooks import ToolHookResult
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.security.denied_rules import DENY_REASON_PREFIX
from kiro_crew.security.deny_scope import default_stop
from kiro_crew.security.deny_waiver import _UNVERIFIABLE_PUSH_KEY
from kiro_crew.testing.wait import async_wait_until, finished

_RM_ROOT = "rm -rf /.*"
_CHMOD_777 = "chmod 777.*"
_DROP_TABLE = "sql-drop-table"
#: A stop below Trust, so Trust answers the card too.
_BELOW_TRUST = "approve_for_me"


@pytest.fixture(autouse=True)
def _gateway_yolo_follows_the_state(_floor_monkeypatch):
    """The mode resolver reads a gateway YOLO through ``state.is_yolo_active`` and
    ``yolo_reaches`` while a grant is held: the fakes here say whether it is live."""
    _floor_monkeypatch.setattr(
        "kiro_crew.safety_override.SafetyOverride.has_grant", lambda _self: True
    )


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


# ── which rules every mode leaves to a person ──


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


#: A turn the owner did not send that follows the chat's mode: a loop, a job's wake, a
#: conductor's send, a cron delivery.
_FOLLOWS = {"_turn_owner_sent": False, "_turn_mode_opener": True}
#: The agent's own call, on a backend whose transport marks a sub-agent's.
_OWN_CALL = SimpleNamespace(child_calls_marked=True, sub_session_id="", native_child_call=False)


def test_yolo_answers_first_then_the_chats_own_trust():
    owners_trust = {"_trust": True, "_trust_owner_set": True}
    assert grant_answering(_State(True), _owner_slot(**owners_trust), _turn()) == ANSWERED_BY_YOLO
    assert grant_answering(_State(False), _owner_slot(**owners_trust), _turn()) == ANSWERED_BY_TRUST
    assert grant_answering(_State(False), _owner_slot(), _turn()) == ""


@pytest.mark.parametrize(
    "slot_attrs",
    [
        _FOLLOWS,
        {"_slack_linked": True},
        {"_origin": "cron"},
    ],
    ids=["background_turn", "mirrored_to_slack", "cron_tab"],
)
def test_a_grant_answers_every_turn_of_the_owners_crew(slot_attrs):
    slot = _owner_slot(**slot_attrs)
    assert grant_answering(_State(True), slot, _turn()) == ANSWERED_BY_YOLO
    slot._trust = True
    assert grant_answering(_State(False), slot, _turn()) == ANSWERED_BY_TRUST


@pytest.mark.parametrize(
    ("slot_attrs", "turn_attrs", "state"),
    [
        # A YOLO that does not reach the chat (a gateway --approval yolo grant on a
        # chat a channel drives) answers nothing there.
        ({}, {}, _State(True, reaches=False)),
        ({}, {"_directive_channel_origin": True}, _State(True)),
        # A card's own turn, a call an organisation's web ask holds.
        ({}, {"_card_origin": True}, _State(True)),
        ({}, {"_no_auto_approve": True}, _State(True)),
        # A turn that does not follow the chat's mode: a card's, an app's, or, under
        # the Shared Crew preview, a teammate's; one a channel or an app steered.
        ({"_turn_owner_sent": False}, {}, _State(True)),
        ({"_turn_channel_narrowed": True}, {}, _State(True)),
        ({**_FOLLOWS, "_turn_foreign_steered": True}, {}, _State(True)),
        # An app's slot, or a worker an app runs with nobody at it.
        ({"_app": "some-app"}, {}, _State(True)),
        ({"unattended": True}, {}, _State(True)),
        # An app's scoped grant is not the chat's own Trust.
        ({"_trust_scope": "app:x"}, {}, _State(False)),
    ],
)
def test_no_grant_answers_off_a_turn_that_follows_the_chats_mode(slot_attrs, turn_attrs, state):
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
    assert override_answered_by(state, slot, turn, _CHMOD_777, _OWN_CALL, stop=_BELOW_TRUST) == ""
    assert elicitation_answered_by(state, slot, turn, _CONFIRM, "tool-1") == ""


@pytest.mark.parametrize(("state", "trust", "answer"), _GRANTS)
def test_the_same_turn_without_the_mark_is_still_answered(state, trust, answer):
    slot = _owner_slot(_turn_run_from_channel=False, **trust)
    turn = _turn(_grant_approved_calls={"tool-1"})
    assert (
        override_answered_by(state, slot, turn, _CHMOD_777, _OWN_CALL, stop=_BELOW_TRUST) == answer
    )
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


@pytest.mark.parametrize("key", [_CHMOD_777, _DROP_TABLE, "my-own-rule"])
def test_at_the_default_stop_only_yolo_answers(key):
    """A rule turned on with no stop of its own stops at Trust: Normal, Approve for me
    and Trust show its card, and a live YOLO answers it."""
    stop = default_stop(key)
    assert stop == "trust"
    owners_trust = _owner_slot(_trust=True, _trust_owner_set=True)

    def _by(state, slot):
        return override_answered_by(state, slot, _turn(), key, _OWN_CALL, stop=stop)

    assert _by(_State(True), _owner_slot()) == ANSWERED_BY_YOLO
    assert _by(_State(True), owners_trust) == ANSWERED_BY_YOLO
    assert _by(_State(False), owners_trust) == ""
    # A YOLO that does not reach the chat leaves it to the chat's Trust, which shows the card.
    assert _by(_State(True, reaches=False), owners_trust) == ""


@pytest.mark.parametrize("key", [_RM_ROOT, "git-publish-push-protected-branch-name"])
def test_a_rule_held_for_a_person_is_answered_by_nothing(key):
    """Its stop is YOLO, so no mode is above it, and no yes to it is remembered."""
    from kiro_crew.dashboard import session_approvals

    stop = default_stop(key)
    assert stop == "yolo"
    trusted = _owner_slot(_trust=True, _trust_owner_set=True)
    for slot in (_owner_slot(), trusted):
        session_approvals.remember(
            slot, [session_approvals.deny_kind(key), "deny:wipe", "deny:git_publish"]
        )
        for state in (_State(True), _State(False)):
            assert override_answered_by(state, slot, _turn(), key, _OWN_CALL, stop=stop) == ""


@pytest.mark.parametrize("named", ["local-destructive-chmod-777", "*"])
def test_a_yes_to_the_family_never_answers_a_rule_the_policy_holds_at_yolo(monkeypatch, named):
    """The organisation's minimum stop makes that rule a kind of its own: a yes to
    another rule of its family leaves its card, and a yes to the rule itself holds."""
    from kiro_crew.dashboard import session_approvals
    from kiro_crew.platform import context as platform_context

    family = session_approvals.deny_kind(_CHMOD_777)
    assert family.startswith("deny:")
    ceiling = SimpleNamespace(deny_rule_min_stop={named: "yolo"})
    monkeypatch.setattr(
        platform_context, "current_context", lambda: SimpleNamespace(governance=ceiling)
    )
    trusted = _owner_slot(_trust=True)
    session_approvals.remember(trusted, [family])

    def _by() -> str:
        # Under YOLO too, whose reach the policy's stop ends.
        return override_answered_by(
            _State(True), trusted, _turn(), _CHMOD_777, _OWN_CALL, stop="yolo"
        )

    assert _by() == ""
    kind = session_approvals.deny_kind(_CHMOD_777)
    assert kind == "deny-rule:local-destructive-chmod-777"
    session_approvals.remember(trusted, [kind])
    assert _by() == ANSWERED_BY_SESSION


def test_an_earlier_yes_answers_the_same_kind_of_rule_for_the_session():
    """One yes under Trust covers the rule's family, a sub-agent's call included, and
    no other family; it answers nothing on a turn that follows no mode."""
    from kiro_crew.dashboard import session_approvals

    trusted = _owner_slot(_trust=True)
    session_approvals.remember(trusted, [session_approvals.deny_kind(_CHMOD_777)])

    def _by(key, slot=trusted, event=_OWN_CALL, **turn_attrs):
        turn = _turn(**turn_attrs)
        return override_answered_by(_State(False), slot, turn, key, event, stop="trust")

    child = SimpleNamespace(child_calls_marked=True, sub_session_id="c1", native_child_call=False)
    assert _by(_CHMOD_777) == ANSWERED_BY_SESSION
    assert _by("local-destructive-chmod-777") == ANSWERED_BY_SESSION
    assert _by(_CHMOD_777, event=child) == ANSWERED_BY_SESSION
    assert _by(_DROP_TABLE) == ""
    assert _by(_CHMOD_777, _card_origin=True) == ""
    # The call is also one only a person may approve: its one card asks for both.
    assert _by(_CHMOD_777, _no_auto_approve=True) == ""


_AFM_SESSION = "dashboard:afm-chat"


class _AfmState(_State):
    def __init__(self, yolo: bool = False) -> None:
        super().__init__(yolo)
        self._approve_for_me_keys = {_AFM_SESSION}


def _afm_slot(**attrs):
    slot = _owner_slot(**attrs)
    slot.session_key = _AFM_SESSION
    slot._session_key = _AFM_SESSION
    return slot


def _afm_live(monkeypatch, live: bool = True) -> None:
    """Approve for me held live (``approve_for_me.owner_allows``) on the AFM chat only."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils.effective_session_key",
        lambda slot: getattr(slot, "session_key", "dashboard:other"),
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.approve_for_me.reads_on",
        lambda state, key: live and isinstance(state, _AfmState) and key == _AFM_SESSION,
    )


def test_approve_for_me_a_policy_revoked_answers_nothing(monkeypatch):
    """A chat whose Approve for me a policy or profile does not allow reads as
    Normal: a rule at the Normal stop shows its card."""
    _afm_live(monkeypatch, live=False)
    assert (
        override_answered_by(
            _AfmState(), _afm_slot(), _turn(), _CHMOD_777, _OWN_CALL, stop="normal"
        )
        == ""
    )


def _modes():
    """One owner chat per mode, Reads included: ``(mode, state, slot)``."""
    return [
        ("normal", _State(False), _owner_slot()),
        ("trust_reads", _State(False), _owner_slot(_trust_reads=True)),
        ("approve_for_me", _AfmState(), _afm_slot()),
        ("trust", _State(False), _owner_slot(_trust=True, _trust_owner_set=True)),
        ("yolo", _State(True), _owner_slot()),
    ]


@pytest.mark.parametrize("stop", ["normal", "approve_for_me", "trust", "yolo"])
def test_a_rule_applies_from_normal_up_to_its_stop_and_is_skipped_above(stop, monkeypatch):
    """Each stop by each mode: at or below the stop the card shows (no mode
    answers); above it the mode answers. Reads ranks with Normal."""
    _afm_live(monkeypatch)
    ranks = {"normal": 1, "trust_reads": 1, "approve_for_me": 2, "trust": 3, "yolo": 4}
    for mode, state, slot in _modes():
        got = override_answered_by(state, slot, _turn(), _CHMOD_777, _OWN_CALL, stop=stop)
        expected = mode if ranks[mode] > ranks[stop] else ""
        assert got == expected, (mode, stop)


_MODE_ON = [
    pytest.param(_State(True), {}, "yolo", id="yolo"),
    pytest.param(_State(False), {"_trust": True}, "trust", id="trust"),
]


@pytest.mark.parametrize(
    "slot_attrs",
    [
        {"_app": "some-app"},
        {"unattended": True},
        # A card's, an app's or a teammate's turn on the owner's chat.
        {"_turn_owner_sent": False, "_turn_mode_opener": False},
        {**_FOLLOWS, "_turn_foreign_steered": True},
        {**_FOLLOWS, "_turn_channel_narrowed": True},
        {**_FOLLOWS, "_app": "some-app"},
    ],
)
@pytest.mark.parametrize("stop", ["normal", "approve_for_me", "trust"])
@pytest.mark.parametrize(("state", "trust", "_mode"), _MODE_ON)
def test_an_apps_and_other_peoples_turns_keep_refusing_in_every_scope(
    slot_attrs, stop, state, trust, _mode
):
    """An app's slot, or a turn that does not follow the chat's mode, is answered by no
    mode, whatever the rule's stop: the stop only moves the owner's own crew."""
    slot = _owner_slot(**trust, **slot_attrs)
    assert override_answered_by(state, slot, _turn(), _CHMOD_777, _OWN_CALL, stop=stop) == ""


@pytest.mark.parametrize(
    "slot_attrs",
    [
        {},
        _FOLLOWS,
        {"_slack_linked": True},
        # A cron's or a channel conversation's tab: no card shows there, and a mode
        # above the rule's stop passes it (``test_no_card_shows_in_a_cron_tab``).
        {"_origin": "cron"},
        {"channel_origin": True},
        {"linked_session_key": "slack:C1"},
    ],
    ids=["owner", "background", "mirrored", "cron_tab", "channel_chat", "linked"],
)
@pytest.mark.parametrize(
    "event",
    [
        _OWN_CALL,
        SimpleNamespace(child_calls_marked=True, sub_session_id="child-1", native_child_call=False),
        SimpleNamespace(child_calls_marked=True, sub_session_id="", native_child_call=True),
        # codex, or any backend whose transport cannot tell a child's call apart.
        SimpleNamespace(child_calls_marked=False, sub_session_id="", native_child_call=False),
    ],
    ids=["own_call", "acp_sub_session", "native_child", "unmarked_backend"],
)
@pytest.mark.parametrize(("state", "trust", "mode"), _MODE_ON)
def test_a_mode_above_the_stop_answers_every_call_of_the_owners_crew(
    slot_attrs, event, state, trust, mode
):
    """Trust from any source, and a live YOLO: the agent's own call and a sub-agent's."""
    slot = _owner_slot(**trust, **slot_attrs)
    got = override_answered_by(state, slot, _turn(), _CHMOD_777, event, stop=_BELOW_TRUST)
    assert got == mode


@pytest.mark.parametrize(
    ("slot_attrs", "event", "answered"),
    [
        ({}, _OWN_CALL, "approve_for_me"),
        ({}, SimpleNamespace(child_calls_marked=True, sub_session_id="child-1"), ""),
        ({}, SimpleNamespace(child_calls_marked=False, sub_session_id=""), ""),
        (_FOLLOWS, _OWN_CALL, ""),
    ],
    ids=["own_call", "sub_agent", "unmarked_backend", "background_turn"],
)
def test_approve_for_me_answers_only_the_agents_own_call_on_the_owners_turn(
    monkeypatch, slot_attrs, event, answered
):
    _afm_live(monkeypatch)
    got = override_answered_by(
        _AfmState(), _afm_slot(**slot_attrs), _turn(), _CHMOD_777, event, stop="normal"
    )
    assert got == answered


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
        # A sub-agent's call, on a backend that marks it or one that cannot.
        ({"sub_session_id": "child-1"}, True),
        ({"native_child_call": True}, True),
        ({"child_calls_marked": False}, True),
        ({"tool_call_id": ""}, False),
    ],
)
def test_every_call_a_grant_approved_is_recorded(attrs, recorded):
    turn = _turn(_grant_approved_calls=set())
    note_grant_approved_call(turn, _call(**attrs))
    assert (turn._grant_approved_calls == {"tool-1"}) is recorded
    # So the grant accepts the confirm-only ask that call raises.
    answer = elicitation_answered_by(_State(True), _owner_slot(), turn, _CONFIRM, "tool-1")
    assert answer == (ANSWERED_BY_YOLO if recorded else "")


# ── the override card on a real dashboard turn ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "owner_set"),
    # A Trust the chat's creator, a Bot's Profile or an app set answers as the owner's.
    [("yolo", False), ("trust", True), ("trust", False)],
)
async def test_the_grant_allows_once_with_no_card(tmp_path, monkeypatch, mode, owner_set):
    """No card is drawn and nothing waits: the call is approved with only its key
    waived, nothing is kept for the session, no program is pinned as a person's
    choice, the transcript says the rule stepped aside, and the audit row names the
    grant."""
    _no_pins(monkeypatch)
    # A stop below Trust, so both modes are above it.
    monkeypatch.setattr("kiro_crew.security.deny_scope.rule_stop", lambda _key: _BELOW_TRUST)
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
    slot._trust_owner_set = owner_set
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
@pytest.mark.parametrize("owner_set", [True, False], ids=["owners", "creators"])
async def test_trust_asks_once_for_a_kind_of_rule_then_remembers_it(
    tmp_path, monkeypatch, owner_set
):
    """Trust, whoever turned it on: the first refused call shows a card that offers the
    session answer alone; a yes covers the rule's kind, so the next call of it, here the
    same rule under its other name, shows none and leaves the override's line once."""
    _no_pins(monkeypatch)
    records: list[dict] = []
    fake_sel = MagicMock()
    fake_sel.log_tool_invocation.side_effect = lambda **kw: records.append(kw)
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.sel", lambda: fake_sel)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
    slot = _make_helper_slot(trust=True)
    slot._trust_owner_set = owner_set
    _set_stream(client, _stream("chmod 777 ./build"))

    answer = asyncio.create_task(_answer_approval(slot, "req-1", "deny_override_session"))
    await _run_owner_turn(state, slot)
    await finished(answer, "the card being answered")

    [card] = _cards(slot)
    assert card[DENY_OVERRIDE_META_KEY] == _CHMOD_777
    assert card["deny_override_session_only"] == "1"
    client.approve_tool.assert_called_once_with("req-1", deny_waivers=frozenset({_CHMOD_777}))

    other = "local-destructive-chmod-777"
    client.approve_tool.reset_mock()
    state.context_builder = _scripted_gate([other])
    second, *rest = _stream("chmod 777 ./dist")
    _set_stream(client, [dataclasses.replace(second, request_id="req-2"), *rest])
    await _run_owner_turn(state, slot)

    assert len(_cards(slot)) == 1
    [call] = client.approve_tool.call_args_list
    assert call.args == ("req-2",)
    assert other in call.kwargs["deny_waivers"]
    [approved] = [r for r in records if r.get("outcome") == "auto_approved"]
    assert approved["metadata"]["answered_by"] == ANSWERED_BY_SESSION
    notes = [m["content"] for m in slot.messages if "overridden" in (m.get("content") or "")]
    assert len(notes) == 1 and notes[0].endswith("for the rest of this session.")


@pytest.mark.asyncio
async def test_no_card_shows_in_a_cron_tab(tmp_path, monkeypatch):
    """A cron's tab has nobody to answer: under Trust a rule at its default stop is
    refused with no card, and a live YOLO passes it."""
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
    slot = _make_helper_slot(trust=True)
    slot._origin = "cron"
    _set_stream(client, _stream("chmod 777 ./build"))

    await _run_owner_turn(state, slot)

    assert _cards(slot) == []
    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called_once()

    state.enable_yolo()
    _set_stream(client, _stream("chmod 777 ./build"))
    await _run_owner_turn(state, slot)

    assert _cards(slot) == []
    client.approve_tool.assert_called_once_with("req-1", deny_waivers=frozenset({_CHMOD_777}))


@pytest.mark.asyncio
async def test_without_a_grant_the_card_still_waits_for_a_person(tmp_path, monkeypatch):
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
    state.approval_timeout_for = MagicMock(return_value=0.05)
    # Only a card its turn waits out expires; one the turn goes on from stays open.
    monkeypatch.setattr(deferred_approvals, "deferral_key", lambda *_a: "")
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
    assert "turn on YOLO in Settings" in notice


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["yolo", "trust"])
async def test_a_held_rule_shows_its_card_on_every_call_under_every_mode(
    tmp_path, monkeypatch, mode
):
    """A rule held for a person asks on every call: its card offers one call only, and
    even a stale client's "Allow for this session" is kept for nothing."""
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_RM_ROOT]))
    slot = _make_helper_slot(trust=(mode == "trust"))
    slot._trust_owner_set = mode == "trust"
    if mode == "yolo":
        state.enable_yolo()
    first, *rest = _stream("rm -rf /")
    second = dataclasses.replace(first, request_id="req-2")
    _set_stream(client, [first, second, *rest])

    answers = [
        asyncio.create_task(_answer_approval(slot, "req-1", "deny_override_session")),
        asyncio.create_task(_answer_approval(slot, "req-2", "rejected")),
    ]
    await _run_owner_turn(state, slot)
    for answer in answers:
        await finished(answer, "a card being answered")

    cards = _cards(slot)
    assert [card[DENY_OVERRIDE_META_KEY] for card in cards] == [_RM_ROOT, _RM_ROOT]
    assert [card["deny_override_once_only"] for card in cards] == ["1", "1"]
    assert not any("deny_override_session_only" in card for card in cards)
    client.approve_tool.assert_called_once_with("req-1", deny_waivers=frozenset({_RM_ROOT}))
    client.reject_tool.assert_called_once()
    assert slot._deny_waivers == set()
    assert slot._session_approvals == set()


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
async def test_yolo_passes_every_ordinary_rule_a_command_breaks(tmp_path, monkeypatch):
    """The gate names one rule at a time: each second judgement waives one more key, so
    a command that breaks two rules meets no card, and nothing is kept."""
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777, _DROP_TABLE]))
    slot = _make_helper_slot()
    state.enable_yolo()
    _set_stream(client, _stream("chmod 777 ./build && drop table t"))

    await _run_owner_turn(state, slot)

    assert _cards(slot) == []
    client.approve_tool.assert_called_once_with(
        "req-1", deny_waivers=frozenset({_CHMOD_777, _DROP_TABLE})
    )
    client.reject_tool.assert_not_called()
    assert slot._deny_waivers == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["deny_override_once", "rejected"])
async def test_a_second_rule_held_for_a_person_still_asks_under_yolo(tmp_path, monkeypatch, answer):
    """YOLO passes the first rule; the second is held for a person, so its card shows,
    and only a yes to it runs the call, with both keys waived."""
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777, _RM_ROOT]))
    slot = _make_helper_slot()
    state.enable_yolo()
    _set_stream(client, _stream("chmod 777 ./build && rm -rf /"))

    task = asyncio.create_task(_answer_approval(slot, "req-1", answer))
    await _run_owner_turn(state, slot)
    await finished(task, "the held rule's card being answered")

    [card] = _cards(slot)
    assert card[DENY_OVERRIDE_META_KEY] == _RM_ROOT
    if answer == "rejected":
        client.approve_tool.assert_not_called()
        client.reject_tool.assert_called_once()
    else:
        client.approve_tool.assert_called_once_with(
            "req-1", deny_waivers=frozenset({_CHMOD_777, _RM_ROOT})
        )
    assert slot._deny_waivers == set()


@pytest.mark.asyncio
async def test_a_second_rule_with_no_card_still_refuses_under_yolo(tmp_path, monkeypatch):
    """The second rule is a self-guard: no mode and no card passes it."""
    _no_pins(monkeypatch)
    gate = _scripted_gate([_CHMOD_777, _UNVERIFIABLE_PUSH_KEY])
    state, client = _make_state(tmp_path, context_builder=gate)
    slot = _make_helper_slot()
    state.enable_yolo()
    _set_stream(client, _stream("chmod 777 ./build && git push origin $(git branch)"))

    await _run_owner_turn(state, slot)

    assert _cards(slot) == []
    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called_once()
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
@pytest.mark.parametrize("stored", ["auto", ""], ids=["trust", "switched-off"])
async def test_a_routines_confirm_only_ask_reads_the_job_from_the_store(
    tmp_path, monkeypatch, audited, stored
):
    """The CLI can end the routine's Trust between the call and the ask it makes."""
    from test_browser_card_cron_trust import _Scheduler

    from kiro_crew.cron_service import run_mode
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn.elicitation_prompt import _on_elicitation_request

    state, _client = _make_state(tmp_path)
    slot = _make_helper_slot()
    slot._turn_user_sent = slot._turn_owner_sent = True
    turn = _runner_turn(state, slot, AsyncMock())
    turn.session_key = f"dashboard:{slot.key}"
    card = AsyncMock()
    monkeypatch.setattr(chat_runner, "_put_elicitation", card)
    scheduler = _Scheduler()
    mode = run_mode.JobMode(scheduler, scheduler.job, lambda of: getattr(of, "approval_mode", ""))
    with run_mode.lent_to_chat(slot.key, scheduler.job.id, mode):
        scheduler.stored = stored
        await finished(_on_elicitation_request(turn, _ask([])), "the ask being answered")
    accepted = turn.client.answer_elicitation.await_count
    assert (accepted, card.await_count) == ((1, 0) if stored else (0, 1))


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
async def test_trust_shows_the_card_for_a_rule_at_its_default_stop(tmp_path, monkeypatch):
    """A rule the owner turned on with no stop of its own stops at Trust: the
    owner's own Trust chat shows its override card instead of answering it."""
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
    slot = _make_helper_slot(trust=True)
    slot._trust_owner_set = True
    _set_stream(client, _stream("chmod 777 ./build"))

    answer = asyncio.create_task(_answer_approval(slot, "req-1", "rejected"))
    await _run_owner_turn(state, slot)
    await finished(answer, "the card being answered")

    [card] = _cards(slot)
    assert card[DENY_OVERRIDE_META_KEY] == _CHMOD_777
    client.approve_tool.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("stop_now", "runs"), [("trust", True), ("yolo", False)])
async def test_a_card_yolo_answered_is_refused_once_its_rule_is_at_the_yolo_stop(
    tmp_path, monkeypatch, stop_now, runs
):
    """The card was drawn at Trust (YOLO would have answered it). An organisation's
    policy then raised the rule to the YOLO stop, and turning YOLO on answered the
    card: the stop read now wins, so the call is refused, not run."""
    _no_pins(monkeypatch)
    stops = iter(["trust"])
    monkeypatch.setattr(
        "kiro_crew.security.deny_scope.rule_stop", lambda _key: next(stops, stop_now)
    )
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([_CHMOD_777]))
    slot = _make_helper_slot()
    _set_stream(client, _stream("chmod 777 ./build"))

    answer = asyncio.create_task(
        _answer_approval(
            slot,
            "req-1",
            DENY_OVERRIDE_ONCE,
            before_answer=lambda: note_yolo_swept(slot.messages, "req-1"),
        )
    )
    await _run_owner_turn(state, slot)
    await finished(answer, "the card being answered")

    if runs:
        client.approve_tool.assert_called_once_with("req-1", deny_waivers=frozenset({_CHMOD_777}))
    else:
        client.approve_tool.assert_not_called()
        client.reject_tool.assert_called_once()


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


# ── Trust from any source answers ──


@pytest.mark.parametrize("owner_set", [True, False], ids=["owners", "someone_elses"])
def test_trust_answers_whoever_set_it(owner_set):
    """The owner's press, the chat's creator, a Bot's Profile, a restart restore."""
    slot = _owner_slot(_trust=True, _trust_owner_set=owner_set)
    assert grant_answering(_State(False), slot, _turn()) == ANSWERED_BY_TRUST
    assert (
        override_answered_by(_State(False), slot, _turn(), _CHMOD_777, _OWN_CALL, stop=_BELOW_TRUST)
        == ANSWERED_BY_TRUST
    )
    turn = _turn(_grant_approved_calls={"tool-1"})
    answer = elicitation_answered_by(_State(False), slot, turn, _CONFIRM, "tool-1")
    assert answer == ANSWERED_BY_TRUST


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
    or a restart could bring back as the owner's a Trust an app or automation set."""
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


# ── turning YOLO on answers an open card YOLO would not have drawn ──


@pytest.mark.parametrize(
    ("turn_attrs", "expected"),
    [
        # A dangerous cloud command's card, a first-use AWS card, a held Bot limit's.
        ({"_web_ask": "soft_confirm"}, True),
        ({"_web_ask": "aws_first_use"}, True),
        ({"_web_ask": "", "_bot_limit_held": True}, True),
        ({"_web_ask": "soft_confirm", "_bot_limit_held": True}, True),
        # A card's own turn and an organisation's web ask keep their card under YOLO.
        ({"_web_ask": "soft_confirm", "_card_origin": True}, False),
        ({"_web_ask": "web_fetch"}, False),
    ],
)
def test_yolo_would_answer_a_card_held_for_a_person(turn_attrs, expected):
    turn = _turn(**{"_bot_limit_held": False, "_no_auto_approve": True, **turn_attrs})
    assert yolo_would_answer(_owner_slot(), turn, override_card=False) is expected


@pytest.mark.parametrize(
    ("slot_attrs", "turn_attrs", "expected"),
    [
        ({}, {"_web_ask": "aws_first_use"}, True),
        # Trust shows a card for each of these: a dangerous cloud command, a held Bot
        # limit; and an organisation's web ask, a card's turn, an app's slot keep theirs.
        ({}, {"_web_ask": "soft_confirm"}, False),
        ({}, {"_web_ask": "aws_first_use", "_bot_limit_held": True}, False),
        ({}, {"_web_ask": "web_fetch"}, False),
        ({}, {"_web_ask": "aws_first_use", "_card_origin": True}, False),
        ({"_app": "some-app"}, {"_web_ask": "aws_first_use"}, False),
        ({"unattended": True}, {"_web_ask": "aws_first_use"}, False),
    ],
)
def test_trust_would_answer_only_a_first_use_aws_card(slot_attrs, turn_attrs, expected):
    turn = _turn(**{"_bot_limit_held": False, "_no_auto_approve": True, **turn_attrs})
    assert trust_would_answer(_owner_slot(**slot_attrs), turn) is expected


@pytest.mark.parametrize(
    ("slot_attrs", "turn_attrs", "expected"),
    [
        ({}, {}, True),
        # A second hold on the same call that YOLO answers too.
        ({}, {"_web_ask": "soft_confirm"}, True),
        ({}, {"_web_ask": "aws_first_use"}, True),
        ({}, {"_bot_limit_held": True}, True),
        (_FOLLOWS, {}, True),
        ({"_slack_linked": True}, {}, True),
        # An organisation's web ask on the same call, a card's turn, a turn that does
        # not follow the chat's mode, an app's slot, a cron's tab: YOLO would have drawn
        # the card there too, or no card shows there.
        ({}, {"_web_ask": "web_fetch"}, False),
        ({}, {"_card_origin": True}, False),
        ({"_turn_owner_sent": False}, {}, False),
        ({"_app": "some-app"}, {}, False),
        ({"_origin": "cron"}, {}, False),
    ],
)
def test_yolo_would_answer_an_override_card(slot_attrs, turn_attrs, expected):
    turn = _turn(**{"_bot_limit_held": False, "_web_ask": "", **turn_attrs})
    slot = _owner_slot(**slot_attrs)
    # The rule's stop is not read here: the sweep reads it as saved when YOLO is on.
    assert yolo_would_answer(slot, turn, override_card=True) is expected


def _sweep(
    monkeypatch,
    mode: str,
    cards: dict[str, dict[str, str]],
    *,
    reaches=True,
    owner_sent=True,
    follows=False,
    live=True,
    run_from_channel=False,
    stop_of=lambda key, shown=False: default_stop(key),
):
    """Run *mode*'s sweep over open *cards* (request id -> card meta); the futures.

    *stop_of* is each rule's stop as saved now (its class's default unless a test says).
    *follows* is the running turn's opener: whether a turn the owner did not send
    (*owner_sent* False) follows the chat's mode.
    """
    import asyncio

    from kiro_crew.dashboard import chat_handlers

    monkeypatch.setattr(chat_handlers, "_mark_permission_resolved", lambda *a: False)
    monkeypatch.setattr(chat_handlers, "native_resolution_target", lambda _m: {})
    monkeypatch.setattr(chat_handlers, "sel", MagicMock())
    loop = asyncio.new_event_loop()
    try:
        slot = _make_helper_slot()
        slot._turn_owner_sent = owner_sent
        slot._turn_mode_opener = follows
        slot._turn_run_from_channel = run_from_channel
        for rid, meta in cards.items():
            slot.messages.append(
                {
                    "role": "permission",
                    "content": "x",
                    "cls": json.dumps({"request_id": rid, **meta}),
                }
            )
            slot._approval_futures[rid] = loop.create_future()
        state = MagicMock()
        state.yolo_reaches.return_value = reaches
        state.is_yolo_active.return_value = live
        chat_handlers._sweep_pending_approvals(state, slot, mode, lambda c: c, stop_of)
        swept = {
            json.loads(m["cls"])["request_id"]
            for m in slot.messages
            if json.loads(m["cls"]).get(YOLO_SWEPT_META_KEY) == "1"
        }
        return {
            rid: ((f.result(), rid in swept) if f.done() else None)
            for rid, f in slot._approval_futures.items()
        }
    finally:
        loop.close()


_YOLO_CARDS = {
    "soft": {"web_ask_rule": "1", "soft_confirm": "aws-s3-rm-rb", YOLO_ANSWERS_META_KEY: "1"},
    "override": {DENY_OVERRIDE_META_KEY: _CHMOD_777, YOLO_ANSWERS_META_KEY: "1"},
    # A first-use AWS confirmation, which Trust would not have drawn either.
    "aws": {
        "web_ask_rule": "1",
        "aws_first_use": "1",
        "tool_call_id": "tc-aws",
        YOLO_ANSWERS_META_KEY: "1",
        TRUST_ANSWERS_META_KEY: "1",
    },
    # Cards YOLO would have drawn too: a rule held for a person (by its own stop), an
    # override card on a turn no mode answers, an organisation's web ask.
    "held-override": {DENY_OVERRIDE_META_KEY: _RM_ROOT, YOLO_ANSWERS_META_KEY: "1"},
    "unmarked-override": {DENY_OVERRIDE_META_KEY: _CHMOD_777},
    "web-ask": {"web_ask_rule": "1"},
}
#: What turning YOLO on answers of :data:`_YOLO_CARDS`; every other card waits. Each
#: answered card is marked as YOLO's, so its path pins nothing, and an override card is
#: answered Allow once (re-judged).
_YOLO_ANSWERED = {
    **dict.fromkeys(_YOLO_CARDS),
    "soft": ("approved", True),
    "override": (DENY_OVERRIDE_ONCE, True),
    "aws": ("approved", True),
}


@pytest.mark.parametrize(
    "turn",
    [{}, {"owner_sent": False, "follows": True}],
    ids=["owners_turn", "a_turn_that_follows"],
)
def test_turning_yolo_on_answers_only_the_cards_yolo_would_not_have_drawn(monkeypatch, turn):
    noted: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "kiro_crew.aws_vend.state.note_answered_by", lambda call, mode: noted.append((call, mode))
    )
    assert _sweep(monkeypatch, "yolo", _YOLO_CARDS, **turn) == _YOLO_ANSWERED
    # The identity is confirmed by the mode, so for this session alone.
    assert noted == [("tc-aws", "yolo")]


def test_an_override_card_waits_once_the_turn_no_longer_follows_the_chats_mode(monkeypatch):
    # An app's or a teammate's steer after the card was drawn: no mode answers an override.
    answered = _sweep(monkeypatch, "yolo", _YOLO_CARDS, owner_sent=False)
    assert answered == {**_YOLO_ANSWERED, "override": None}


def test_turning_yolo_on_leaves_an_override_on_a_turn_reading_a_channel_runs_end(monkeypatch):
    # The card is drawn with YOLO off on the owner's turn that reads the end of a
    # run channel content started: it is not marked, so the sweep leaves it to the owner.
    slot = _owner_slot(_turn_run_from_channel=True)
    turn = _turn(_bot_limit_held=False, _web_ask="")
    marked = yolo_would_answer(slot, turn, override_card=True)
    card = {DENY_OVERRIDE_META_KEY: _CHMOD_777, **({YOLO_ANSWERS_META_KEY: "1"} if marked else {})}
    assert _sweep(monkeypatch, "yolo", {"override": card}) == {"override": None}


def test_an_override_marked_before_a_channel_runs_end_folded_in_waits(monkeypatch):
    # Given: an override permission request marked with YOLO off, then the end of a
    # run channel content started folded into the owner's turn
    # When: YOLO is turned on
    answered = _sweep(monkeypatch, "yolo", _YOLO_CARDS, run_from_channel=True)
    # Then: the override is left to the owner; the other marked requests are answered
    assert answered == {**_YOLO_ANSWERED, "override": None}


def test_a_yolo_sweep_leaves_an_override_whose_rule_moved_to_the_yolo_stop(monkeypatch):
    # Given: an override card drawn while its rule was below YOLO, then an organisation's
    # policy raised it to the YOLO stop (https://github.com/kirodotdev/KiroCrew/issues/55136)
    seen: list[str] = []

    def _at_yolo(key: str, shown: bool = False) -> str:
        seen.append(key)
        return "yolo"

    # When: YOLO is turned on
    answered = _sweep(monkeypatch, "yolo", _YOLO_CARDS, stop_of=_at_yolo)
    # Then: the override card stays open for a person; the other marked cards are answered
    assert answered == {**_YOLO_ANSWERED, "override": None}
    assert seen == [_CHMOD_777, _RM_ROOT]


def test_a_yolo_sweep_answers_an_override_whose_rule_moved_below_the_yolo_stop(monkeypatch):
    # Given: an override card drawn while its rule was at the YOLO stop: the mark
    # does not read the stop, so the card carries it
    slot = _owner_slot()
    turn = _turn(_bot_limit_held=False, _web_ask="")
    assert yolo_would_answer(slot, turn, override_card=True)
    card = {DENY_OVERRIDE_META_KEY: _CHMOD_777, YOLO_ANSWERS_META_KEY: "1"}
    # When: the rule is now at Trust and YOLO is turned on
    answered = _sweep(
        monkeypatch, "yolo", {"override": card}, stop_of=lambda _key, shown=False: "trust"
    )
    # Then: the card is answered Allow once, judged again by the call's own re-check
    assert answered == {"override": (DENY_OVERRIDE_ONCE, True)}


@pytest.mark.parametrize(("real_stop", "answered"), [("trust", True), ("yolo", False)])
def test_a_yolo_sweep_reads_a_redacted_cards_stop_by_its_real_rule(
    monkeypatch, real_stop, answered
):
    from kiro_crew.dashboard.deny_override import DENY_OVERRIDE_KEY_SHOWN_AS

    asked: list[tuple[str, bool]] = []

    def _stops(key: str, shown: bool = False) -> str:
        asked.append((key, shown))
        return real_stop

    card = {
        DENY_OVERRIDE_META_KEY: "x",
        YOLO_ANSWERS_META_KEY: "1",
        DENY_OVERRIDE_KEY_SHOWN_AS: "1",
    }
    got = _sweep(monkeypatch, "yolo", {"override": card}, stop_of=_stops)
    assert got == {"override": (DENY_OVERRIDE_ONCE, True) if answered else None}
    assert asked == [("x", True)]


def test_the_saved_stops_map_a_redacted_custom_rule_back_to_its_rule(home_for_stops):
    from kiro_crew.dashboard.chat_turn.override_card import _deny_override_card_meta
    from kiro_crew.dashboard.deny_override import DenyOverrideOffer
    from kiro_crew.security import deny_scope
    from kiro_crew.testing.synthetic_credentials import github_classic

    pattern = f"curl -H {github_classic()}"
    home_for_stops(
        {
            "user_added": [{"id": "u1", "pattern": pattern, "enabled": True}],
            "scope": {"u1": "approve_for_me"},
        }
    )
    meta: dict[str, str] = {}
    _deny_override_card_meta(meta, DenyOverrideOffer(key=pattern, reason="denied", detail=""), {})
    shown = meta[DENY_OVERRIDE_META_KEY]
    assert shown != pattern
    lookup = deny_scope.rule_stops_now()
    assert lookup(pattern) == "approve_for_me"
    assert lookup(shown, shown=True) == "approve_for_me"
    # A shown key no rule is shown as reads as YOLO: the card waits for a person.
    assert lookup("[REDACTED] nothing", shown=True) == "yolo"


def test_an_override_card_marks_a_key_its_redaction_changed():
    from kiro_crew.dashboard.chat_turn.override_card import _deny_override_card_meta
    from kiro_crew.dashboard.deny_override import (
        DENY_OVERRIDE_KEY_SHOWN_AS,
        DenyOverrideOffer,
        deny_override_key_fields,
    )
    from kiro_crew.testing.synthetic_credentials import github_classic

    assert deny_override_key_fields(_RM_ROOT, _RM_ROOT) == {DENY_OVERRIDE_META_KEY: _RM_ROOT}
    assert deny_override_key_fields("", "")[DENY_OVERRIDE_KEY_SHOWN_AS] == "1"
    secret = f"echo {github_classic()}"
    meta: dict[str, str] = {}
    _deny_override_card_meta(meta, DenyOverrideOffer(key=secret, reason="denied", detail=""), {})
    assert meta[DENY_OVERRIDE_META_KEY] != secret
    assert meta[DENY_OVERRIDE_KEY_SHOWN_AS] == "1"


@pytest.mark.asyncio
@pytest.mark.parametrize(("drawn_by", "answered"), [(0, True), (1, False)], ids=["trust", "yolo"])
async def test_turning_yolo_on_reads_a_card_by_the_rule_that_drew_it(
    tmp_path, monkeypatch, home_for_stops, drawn_by, answered
):
    """Two custom rules that differ only by a redacted value show one key, one at
    Trust and one an organisation's policy holds at YOLO. Turning YOLO on answers the
    Trust rule's card Allow once, judged again with its own key waived, and leaves the
    YOLO rule's card waiting; the card never carries the exact key."""
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import _redact_display_text
    from kiro_crew.security import deny_scope
    from kiro_crew.testing.synthetic_credentials import github_classic

    keys = [f"curl -H {github_classic(seed=seed)}" for seed in (1, 2)]
    assert _redact_display_text(keys[0]) == _redact_display_text(keys[1])
    rules = [{"id": "u1", "pattern": keys[0]}, {"id": "u2", "pattern": keys[1]}]
    home_for_stops({"user_added": rules})
    monkeypatch.setattr(
        deny_scope, "policy_min_stop", lambda rule: "yolo" if rule == "u2" else "normal"
    )
    _no_pins(monkeypatch)
    monkeypatch.setattr(chat_handlers, "sel", MagicMock())
    key = keys[drawn_by]
    state, client = _make_state(tmp_path, context_builder=_scripted_gate([key]))
    slot = _make_helper_slot()
    _set_stream(client, _stream("curl https://example.com"))
    swept: list[bool] = []

    async def _turn_yolo_on() -> None:
        await async_wait_until(
            lambda: "req-1" in slot._approval_futures, describe=lambda: "no card was drawn"
        )
        fut = slot._approval_futures["req-1"]
        state.enable_yolo()
        stops = deny_scope.rule_stops_now()
        chat_handlers._sweep_pending_approvals(state, slot, "yolo", lambda c: c, stops)
        swept.append(fut.done())
        if not fut.done():
            fut.set_result("rejected")

    yolo_on = asyncio.create_task(_turn_yolo_on())
    await _run_owner_turn(state, slot)
    await finished(yolo_on, "YOLO being turned on")

    [card] = _cards(slot)
    assert key not in json.dumps(card)
    assert swept == [answered]
    if answered:
        client.approve_tool.assert_called_once_with("req-1", deny_waivers=frozenset({key}))
    else:
        client.approve_tool.assert_not_called()


@pytest.mark.parametrize("user_added", [5, True, 1.5, "x", None, {}])
def test_a_malformed_custom_rule_list_reads_no_custom_rule(user_added):
    from kiro_crew.security import deny_scope

    assert deny_scope._shown_rule_keys({"user_added": user_added}, (), ()) == {}


def test_a_malformed_custom_pattern_does_not_hold_other_cards(home_for_stops):
    # A hand-edited row whose pattern is a list names no rule; the others still read.
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import _redact_display_text
    from kiro_crew.security import deny_scope
    from kiro_crew.testing.synthetic_credentials import github_classic

    pattern = f"curl -H {github_classic()}"
    rules = [{"id": "bad", "pattern": []}, {"id": "u1", "pattern": pattern}]
    home_for_stops({"user_added": rules, "scope": {"u1": "approve_for_me"}})
    lookup = deny_scope.rule_stops_now()
    assert lookup(_redact_display_text(pattern), shown=True) == "approve_for_me"


@pytest.fixture
def home_for_stops(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))

    def _seed(state: dict) -> None:
        (tmp_path / "denied_commands.json").write_text(json.dumps(state), encoding="utf-8")

    return _seed


def test_a_yolo_sweep_with_no_saved_stops_leaves_every_override(monkeypatch):
    answered = _sweep(monkeypatch, "yolo", _YOLO_CARDS, stop_of=None)
    assert answered["override"] is None
    assert answered["soft"] == ("approved", True)


def test_a_yolo_turned_off_before_the_sweep_answers_nothing(monkeypatch):
    # Normal won the race: the grant is gone by the time the YOLO request sweeps.
    assert _sweep(monkeypatch, "yolo", _YOLO_CARDS, live=False) == dict.fromkeys(_YOLO_CARDS)


def test_a_yolo_that_does_not_reach_the_chat_leaves_them_open(monkeypatch):
    assert _sweep(monkeypatch, "yolo", _YOLO_CARDS, reaches=False) == dict.fromkeys(_YOLO_CARDS)


def test_turning_trust_on_answers_only_the_first_use_aws_card(monkeypatch):
    """Trust shows a card for a dangerous cloud command and a refused one, so theirs
    wait; the AWS access tool's first use it answers, for this session alone."""
    noted: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "kiro_crew.aws_vend.state.note_answered_by", lambda call, mode: noted.append((call, mode))
    )
    answered = _sweep(monkeypatch, "trust", _YOLO_CARDS)
    assert answered == {**dict.fromkeys(_YOLO_CARDS), "aws": ("approved", False)}
    assert noted == [("tc-aws", "trust")]


@pytest.mark.asyncio
async def test_a_soft_confirm_card_is_drawn_with_the_yolo_mark(tmp_path):
    from unittest.mock import patch

    from chat_runner_coverage_helpers import _complete, _permission, _runner_state, _settle, _slot

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.security import soft_confirm

    command = "aws s3 rb s3://bucket --force"
    event = _permission(
        title=command,
        tool_input=json.dumps({"command": command}),
        tool_kind="execute",
        is_shell=True,
    )
    state, client = _runner_state(tmp_path)
    slot = _slot()
    _set_stream(client, [event, _complete()])
    off = soft_confirm.OffState(all_off=False, off_ids=frozenset(), on_ids=frozenset())
    soft_confirm.reset_cache()
    try:
        with (
            patch.object(chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock()),
            patch.object(chat_runner, "_name_grant_refusal_for", new=AsyncMock()),
            patch.object(soft_confirm, "off_state", return_value=off),
            patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
        ):
            slot._empty_response_retries = 2
            await chat_runner._run_chat(state, slot, "hello")
            await _settle(slot)
    finally:
        soft_confirm.reset_cache()
    [card] = [json.loads(m["cls"]) for m in slot.messages if m.get("role") == "permission"]
    assert card.get("soft_confirm") == "aws-s3-rm-rb"
    assert card.get(YOLO_ANSWERS_META_KEY) == "1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("swept", "pinned", "outcome", "reason"),
    [(True, False, "auto_approved", "yolo"), (False, True, "approved", "interactive")],
    ids=["yolo-sweep", "person"],
)
async def test_a_card_yolo_answered_pins_nothing_and_is_audited_as_yolos(
    tmp_path, swept, pinned, outcome, reason
):
    """Only a person's click records the program behind the command as witnessed."""
    from unittest.mock import patch

    from chat_runner_coverage_helpers import _complete, _permission, _runner_state, _settle, _slot

    from kiro_crew.dashboard import chat_runner

    state, client = _runner_state(tmp_path)
    slot = _slot()
    _set_stream(
        client,
        [_permission(title="Running: touch x", tool_input='{"command": "touch x"}'), _complete()],
    )

    def _answer_when_registered():
        future = slot._approval_futures.get("req-cov-1")
        if future is not None and not future.done():
            future.set_result("approved")
            if swept:
                note_yolo_swept(slot.messages, "req-cov-1")

    state.push_slots_update.side_effect = _answer_when_registered
    slot._empty_response_retries = 2
    with (
        patch.object(chat_runner, "pin_human_approval") as pin,
        patch.object(chat_runner, "sel") as sel,
    ):
        await chat_runner._run_chat(state, slot, "hello")
        await _settle(slot)
    client.approve_tool.assert_awaited_once()
    assert pin.called is pinned
    [audit] = [
        c.kwargs
        for c in sel.return_value.log_tool_invocation.call_args_list
        if c.kwargs.get("request_id") == "req-cov-1"
    ]
    assert (audit["outcome"], audit["metadata"]["reason"]) == (outcome, reason)
