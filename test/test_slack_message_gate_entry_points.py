"""Five more Slack entry points that start an agent turn ask the edition's message gate first.

``SlackEnterpriseGate.intercept_message`` decides whether inbound Slack input may reach the
agent. A message asks it in ``_route_message``; five other entry points that hand new text to a
turn ask it through ``slack.message_gate.turn_admitted``: ``/kirocrew conductor <goal>``, an
``action::`` button on a card and on the Home tab, an OPTIONS answer (one click and "Choose
several..."), a review-mode revision and the Forward to Agent shortcut. Each scenario drives
the real handler with a stand-in gate installed through the platform context. A gate that
answers ``REDIRECTED`` or ``DROPPED``, or raises, stops the action before anything is posted,
edited, claimed or consumed, with one ``slack.message.intercept`` denied row; the same action
repeated once the gate answers ``PROCESS`` runs. The public default gate leaves every path
running as before, and Stop and a tool approval never ask the gate.
"""

from __future__ import annotations

import dataclasses
import json
import time
from typing import Any, Awaitable, Callable, Iterator
from unittest.mock import AsyncMock, MagicMock

import pytest
from slack_events_coverage_helpers import _fresh_trusted_bot_turn_ledger  # noqa: F401
from slack_events_coverage_helpers import _isolated_home_fixture  # noqa: F401
from slack_events_coverage_helpers import _mock_sel_fixture  # noqa: F401
from slack_events_coverage_helpers import _drain, _make_orch

from kiro_crew.platform import build_default_context, reset_context, set_context
from kiro_crew.platform.interfaces import InterceptDecision
from kiro_crew.slack import conductor_thread
from kiro_crew.slack import events as slack_events
from kiro_crew.slack import events_slash
from kiro_crew.slack import features as slack_features
from kiro_crew.slack import handler as slack_handler
from kiro_crew.slack import interactions as ix
from kiro_crew.slack import slash_context
from kiro_crew.slack.code_channels import binding as cc_binding
from kiro_crew.slack.format import (
    OPTIONS_ACTION_PREFIX,
    OPTIONS_SEVERAL_BLOCK,
    OPTIONS_SEVERAL_INPUT,
)
from kiro_crew.slack.outbound import (
    OptionsSeveralRequest,
    options_answered,
    release_options_answer,
    remember_options_several,
)

try:
    from kiro_crew.slack import message_gate
except ImportError:  # prove.py runs these tests against the base tree, which has no such module
    message_gate = None  # type: ignore[assignment]

_OWNER = "U_OWNER"
_DM = "D1"
_THREAD = "100.0"
_CARD = "90.0"
_POSTED = "91.0"
#: A review draft requested in channel ``C1``, thread ``_THREAD``.
_DRAFT_KEY = f"C1|{_THREAD}|abc"


class _Gate:
    """A composed edition's Slack gate: answers ``decision`` (or raises it) and records each ask."""

    def __init__(self) -> None:
        self.decision: Any = InterceptDecision.PROCESS
        self.calls: list[dict[str, Any]] = []

    def validate_enterprise(self, *args: Any, **kwargs: Any) -> bool:
        return True

    def check_message_origin(self, *args: Any, **kwargs: Any) -> bool:
        return True

    def heartbeat_safe_tools(self) -> frozenset[str]:
        return frozenset()

    def intercept_message(self, orch: Any, **kwargs: Any) -> InterceptDecision:
        self.calls.append(kwargs)
        if isinstance(self.decision, Exception):
            raise self.decision
        return self.decision


class _Harness:
    """One owner, one DM, the real handlers, and every side effect they make recorded."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.orch = _make_orch()
        self.orch.slack.open_dm = AsyncMock(return_value=_DM)
        self.orch.slack.post_message = AsyncMock(return_value=_POSTED)
        self.orch.slack.update_message = AsyncMock()
        self.orch.slack.post_ephemeral = AsyncMock()
        self.turn = AsyncMock()
        self.audit = MagicMock()
        self.gate = _Gate()
        monkeypatch.setattr(ix, "_orch", self.orch)
        monkeypatch.setattr(ix, "is_allowed_user", lambda uid: uid == _OWNER)
        monkeypatch.setattr(ix, "is_owner", lambda uid: uid == _OWNER)
        monkeypatch.setattr(ix, "sel", lambda: MagicMock())
        monkeypatch.setattr(ix, "channel_inbound_permitted", AsyncMock(return_value=True))
        monkeypatch.setattr(ix, "handle_message", self.turn)
        if message_gate is not None:
            monkeypatch.setattr(message_gate, "sel", lambda: self.audit)
        # ``/kirocrew conductor``: offered and switched on, the room accepted, the start recorded.
        monkeypatch.setattr(slack_events, "is_owner", lambda uid: uid == _OWNER)
        monkeypatch.setattr(slack_features, "conductor_mode_offered", lambda: True)
        monkeypatch.setattr(cc_binding, "live_config", lambda orch=None: MagicMock())
        monkeypatch.setattr(cc_binding, "thread_conductor_on", lambda cfg: True)
        monkeypatch.setattr(conductor_thread, "refusal", AsyncMock(return_value=("", "private")))
        self.conductor_start = AsyncMock(return_value=(True, "Conductor thread started."))
        monkeypatch.setattr(conductor_thread, "start", self.conductor_start)
        self.replies: list[str] = []

    def denied_rows(self) -> list[dict[str, Any]]:
        return [c.kwargs for c in self.audit.log_api_access.call_args_list]

    def started(self) -> bool:
        return self.turn.await_count + self.conductor_start.await_count > 0


@pytest.fixture
def h(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Harness]:
    saved = dict(slack_handler._review_drafts)
    slack_handler._review_drafts.clear()
    harness = _Harness(monkeypatch)
    set_context(dataclasses.replace(build_default_context(None), slack_gate=harness.gate))
    yield harness
    reset_context()
    release_options_answer(_DM, _CARD)
    slack_handler._review_drafts.clear()
    slack_handler._review_drafts.update(saved)


# ── the entry points, each driven through its real handler ──


async def _conductor(h: _Harness) -> None:
    async def respond(text: str) -> None:
        h.replies.append(text)

    slash_context.room.set((_DM, "T1"))
    await events_slash._handle_conductor(h.orch, _OWNER, "ship the release notes", respond)


def _payload(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"user": {"id": _OWNER}, "team": {"id": "T1"}}
    base.update(over)
    return base


async def _card_action(h: _Harness) -> None:
    action = {"action_id": "btn_go", "value": 'action::{"go": 1}', "text": {"text": "Go"}}
    message = {"ts": _CARD, "thread_ts": _THREAD, "blocks": []}
    await ix._handle_options(_payload(message=message), action, _DM, _CARD)


async def _home_tab_action(h: _Harness) -> None:
    action = {
        "action_id": f"{OPTIONS_ACTION_PREFIX}go",
        "value": 'action::{"go": 1}',
        "text": {"type": "plain_text", "text": "Go"},
    }
    await ix._handle_home_tab_action(_payload(view={"type": "home"}), action, _OWNER)


def _options_card() -> list[dict[str, Any]]:
    buttons = [
        {
            "type": "button",
            "action_id": f"{OPTIONS_ACTION_PREFIX}{i}",
            "text": {"type": "plain_text", "text": text},
            "value": text,
        }
        for i, text in enumerate(("A", "B"))
    ]
    return [{"type": "actions", "elements": buttons}]


async def _options_click(h: _Harness) -> None:
    blocks = _options_card()
    message = {"ts": _CARD, "thread_ts": _THREAD, "blocks": blocks}
    await ix._handle_options(_payload(message=message), dict(blocks[0]["elements"][0]), _DM, _CARD)


async def _options_several(h: _Harness) -> None:
    nonce = remember_options_several(
        OptionsSeveralRequest(
            channel=_DM,
            msg_ts=_CARD,
            thread_ts=_THREAD,
            team_id="T1",
            user_id=_OWNER,
            block_id=None,
            blocks=tuple(_options_card()),
            opened=time.monotonic(),
        )
    )
    picked = {"selected_options": [{"value": "0"}, {"value": "1"}]}
    view = {
        "private_metadata": nonce,
        "state": {"values": {OPTIONS_SEVERAL_BLOCK: {OPTIONS_SEVERAL_INPUT: picked}}},
    }
    await ix._handle_options_several_submission(_payload(view=view))


async def _review_revise(h: _Harness) -> None:
    if not slack_handler._review_drafts_get(_DRAFT_KEY)[0]:
        slack_handler._review_drafts_set(_DRAFT_KEY, "the first draft", _OWNER)
    revise = {"mc_review_revise_block": {"mc_review_revise_input": {"value": "shorter"}}}
    view = {"private_metadata": _DRAFT_KEY, "state": {"values": revise}}
    await ix._handle_review_revise_submit(_payload(view=view))


async def _forward(h: _Harness) -> None:
    meta = {"channel": "C9", "ts": "80.0", "user": "U_BOB", "text": "look at this"}
    view = {
        "callback_id": "send_to_kirocrew",
        "private_metadata": json.dumps(meta),
        "state": {"values": {"comment_block": {"comment_input": {"value": "please"}}}},
        "blocks": [],
    }
    await ix._handle_shortcut_submission(_payload(view=view))


def _no_post(h: _Harness) -> None:
    h.orch.slack.post_message.assert_not_awaited()
    h.orch.slack.update_message.assert_not_awaited()


def _card_unanswered(h: _Harness) -> None:
    _no_post(h)
    assert not options_answered(_DM, _CARD), "a refused answer must leave the card answerable"


def _draft_kept(h: _Harness) -> None:
    _no_post(h)
    assert slack_handler._review_drafts_get(_DRAFT_KEY)[0] == "the first draft"


#: ``(drive, the entry its audit row names, the channel and thread the turn would run in,
#: what a refusal must leave untouched)``
_ENTRY_POINTS: dict[
    str, tuple[Callable[[_Harness], Awaitable[None]], str, str, str | None, Callable]
] = {
    "conductor": (_conductor, "conductor", _DM, None, _no_post),
    "card_action": (_card_action, "action", _DM, _THREAD, _no_post),
    "home_tab_action": (_home_tab_action, "action", _DM, None, _no_post),
    "options_click": (_options_click, "options", _DM, _THREAD, _card_unanswered),
    "options_several": (_options_several, "options", _DM, _THREAD, _card_unanswered),
    "review_revise": (_review_revise, "review_revise", "C1", _THREAD, _draft_kept),
    "forward": (_forward, "forward", _DM, None, _no_post),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", sorted(_ENTRY_POINTS))
@pytest.mark.parametrize(
    "refusal",
    [InterceptDecision.REDIRECTED, InterceptDecision.DROPPED, RuntimeError("gate unavailable")],
    ids=["redirected", "dropped", "raising"],
)
async def test_a_refusal_stops_the_turn_before_any_side_effect(
    h: _Harness, entry: str, refusal: Any
) -> None:
    drive, label, channel, thread_ts, untouched = _ENTRY_POINTS[entry]
    h.gate.decision = refusal
    await drive(h)
    await _drain(h.orch)

    assert not h.started(), f"{entry} started a turn the gate refused"
    untouched(h)
    assert h.gate.calls == [
        {
            "channel": channel,
            "sender_id": _OWNER,
            "clean_text": "",
            "thread_ts": thread_ts,
            "msg_ts": "",
        }
    ]
    verdict = "redirected" if refusal is InterceptDecision.REDIRECTED else "dropped"
    assert h.denied_rows() == [
        {
            "caller": _OWNER,
            "operation": "slack.message.intercept",
            "outcome": "denied",
            "source": "slack",
            "resources": channel,
            "error": f"intercept={verdict} entry={label}",
        }
    ]

    # The person passes the edition's step and repeats the action: it runs.
    h.gate.decision = InterceptDecision.PROCESS
    await drive(h)
    await _drain(h.orch)
    assert h.started(), f"{entry} did not run once the gate answered PROCESS"
    assert len(h.denied_rows()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", sorted(_ENTRY_POINTS))
async def test_the_public_default_gate_runs_every_entry_as_before(h: _Harness, entry: str) -> None:
    reset_context()
    await _ENTRY_POINTS[entry][0](h)
    await _drain(h.orch)
    assert h.started()
    assert h.denied_rows() == []


@pytest.mark.asyncio
async def test_stop_and_a_tool_approval_never_ask_the_gate(
    h: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h.gate.decision = InterceptDecision.DROPPED
    interaction = AsyncMock(return_value="approve_tool")
    monkeypatch.setattr(ix, "handle_interaction", interaction)
    payload = _payload(message={"ts": "95.0", "thread_ts": _THREAD})

    await ix._handle_stop_confirm(payload, _DM, "95.0", _OWNER)
    h.orch.slack.update_message.assert_awaited_with(_DM, "95.0", text="Nothing running.")
    await ix._handle_tool_approval(payload, "approve_tool", _DM, "95.0", _OWNER)
    interaction.assert_awaited_once()
    h.orch.slack.update_message.assert_awaited_with(_DM, "95.0", text="✅ Approved")

    assert h.gate.calls == []
    assert h.denied_rows() == []
