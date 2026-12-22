"""Antigravity's own "trust this folder's hooks?" question is answered by a person only.

Antigravity 1.5.2 asks it as an ordinary ``session/request_permission`` whose
one-call allow is ``trust`` (``acp.antigravity_hooks_trust``). A ``trust`` answer
is stored for the folder, so no approval mode may give it: Trust and YOLO show the
card, and a surface with nobody to ask answers ``deny``. Every other request keeps
its path, which each test pairs with the held one.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import (
    _complete,
    _drive,
    _permission,
    _runner_state,
    _set_stream,
    _slot,
)

from kiro_crew import person_ask
from kiro_crew.acp._dispatch_parts.permission_requests import build_permission_event
from kiro_crew.acp.antigravity_hooks_trust import is_hooks_trust_ask
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.acp_backends import ACP_BACKEND_ANTIGRAVITY, ACP_BACKEND_KIRO
from kiro_crew.dashboard import chat_runner
from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission
from kiro_crew.providers.acp_turns import _to_llm_event
from kiro_crew.providers.base import LLMEvent

_QUESTION = "Do you trust the authors of this workspace to execute automated agent hooks?"
_TRUST_OPTIONS = [
    {"optionId": "trust", "name": "Trust", "kind": "allow_once"},
    {"optionId": "deny", "name": "Don't Trust", "kind": "reject_once"},
]
_TOOL_OPTIONS = [
    {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
    {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
]


def _frame(options: list[dict], tool_call: dict | None = None) -> JsonRpcMessage:
    return JsonRpcMessage(
        id=7,
        method="session/request_permission",
        params={
            "sessionId": "antigravity-session-1",
            "toolCall": tool_call or {"toolCallId": "interaction_9f1c"},
            "options": options,
        },
    )


# ── detection ────────────────────────────────────────────────────────────────


def test_the_question_frame_is_told_apart_and_answers_deny_when_refused() -> None:
    event, recorded = build_permission_event(
        _frame(_TRUST_OPTIONS), harness_backend=ACP_BACKEND_ANTIGRAVITY
    )
    assert event is not None and event.antigravity_hooks_trust is True
    # Refusing it answers Antigravity's own "Don't Trust".
    assert recorded is not None and recorded["reject"] == "deny"
    # The provider keeps the mark on the way to every approval ladder.
    assert _to_llm_event(event).antigravity_hooks_trust is True


@pytest.mark.parametrize(
    ("backend", "options", "tool_call"),
    [
        # An ordinary tool request whose title reads like the question.
        (
            ACP_BACKEND_ANTIGRAVITY,
            _TOOL_OPTIONS,
            {"toolCallId": "interaction_9f1c", "title": _QUESTION, "kind": "execute"},
        ),
        # A ``trust`` option beside an allow-always is no hooks-trust question.
        (
            ACP_BACKEND_ANTIGRAVITY,
            [*_TRUST_OPTIONS, {"optionId": "a", "name": "Always", "kind": "allow_always"}],
            None,
        ),
        # An MCP call is the tool's own.
        (
            ACP_BACKEND_ANTIGRAVITY,
            _TRUST_OPTIONS,
            {"toolCallId": "c1", "_meta": {"mcp": {"server": "s", "tool": "t"}}},
        ),
        # Another harness's ``trust`` option.
        (ACP_BACKEND_KIRO, _TRUST_OPTIONS, None),
    ],
    ids=["look-alike-title", "with-allow-always", "mcp", "other-backend"],
)
def test_a_look_alike_request_is_not_the_question(backend, options, tool_call) -> None:
    event, _ = build_permission_event(_frame(options, tool_call), harness_backend=backend)
    assert event is not None and event.antigravity_hooks_trust is False
    assert not is_hooks_trust_ask(backend, _frame(options, tool_call).params)


def test_an_option_with_an_unhashable_id_is_skipped_not_raised() -> None:
    options = [{"optionId": ["x"], "kind": "allow_once"}, *_TRUST_OPTIONS]
    assert is_hooks_trust_ask(ACP_BACKEND_ANTIGRAVITY, _frame(options).params)


@pytest.mark.asyncio
async def test_person_ask_holds_it_past_every_approval_mode() -> None:
    held = LLMEvent(kind="permission_request", title=_QUESTION, antigravity_hooks_trust=True)
    assert await person_ask.needs_person(held) == person_ask.HOOKS_TRUST_TERM
    phrases = await person_ask.held_phrases(held)
    assert phrases == [person_ask.HOOKS_TRUST_HELD_PHRASE]
    # Trust, YOLO and ``auto`` modes leave it to a person (channel, Slack, cron paths).
    assert person_ask.held_past_trust(phrases) == phrases
    assert person_ask.term_past_trust(person_ask.HOOKS_TRUST_TERM) == person_ask.HOOKS_TRUST_TERM
    assert person_ask.headless_reason(phrases) == "antigravity_hooks_trust_headless"
    assert person_ask.decline_audit(person_ask.HOOKS_TRUST_TERM)[1] == "antigravity_hooks_trust"
    meta = {"trust_grantable": "1"}
    person_ask.strip_standing_grants(person_ask.HOOKS_TRUST_TERM, meta)
    assert meta == {}
    ordinary = LLMEvent(kind="permission_request", title="Run grep_search?")
    assert await person_ask.needs_person(ordinary) == ""
    assert await person_ask.held_phrases(ordinary) == []


# ── a surface with nobody to ask (cron, task runner, headless) ───────────────


class _Provider:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.supports_steer = True
        self.supports_refusal_steer = True

    async def steer(self, message: str, *, origin: str = "user") -> bool:
        self.calls.append("steer")
        return True

    async def approve_tool(self, request_id) -> None:
        self.calls.append("approve")

    async def reject_tool(self, request_id) -> None:
        self.calls.append("reject")


@pytest.mark.asyncio
async def test_an_auto_approve_surface_with_nobody_to_ask_answers_dont_trust(monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.permission_floor.refusal_for", lambda *a, **k: None, raising=False
    )
    ordinary = _Provider()
    request = LLMEvent(
        kind="permission_request", title="Read README.md", request_id="r1", tool_kind="read"
    )
    assert await _resolve_permission(ordinary, request, ToolApprovalPolicy.AUTO_APPROVE, None)
    assert ordinary.calls == ["approve"]

    provider = _Provider()
    question = LLMEvent(
        kind="permission_request",
        title=_QUESTION,
        request_id="r1",
        options=_TRUST_OPTIONS,
        antigravity_hooks_trust=True,
    )
    assert (
        await _resolve_permission(provider, question, ToolApprovalPolicy.AUTO_APPROVE, None)
        is False
    )
    assert provider.calls == ["steer", "reject"]


# ── the dashboard chat ───────────────────────────────────────────────────────


def _question() -> LLMEvent:
    event = _permission(title=_QUESTION, tool_input="{}", tool_kind="", is_shell=False)
    event.antigravity_hooks_trust = True
    event.options = _TRUST_OPTIONS
    event.offered_allow = {"once": "trust"}
    return event


def _ordinary() -> LLMEvent:
    return _permission(title="Run grep_search?", tool_input="{}", tool_kind="", is_shell=False)


@pytest.fixture(autouse=True)
def _no_program_lookup():
    with patch.object(
        chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=None)
    ):
        yield


def _grant(state, slot, grant: str) -> None:
    if grant == "trust":
        slot._trust = True
    else:
        state.is_yolo_active = MagicMock(return_value=True)
        state.yolo_reaches = MagicMock(return_value=True)


def _card_answers(slot, outcome: str):
    """Answer each card the turn raises with *outcome*; returns one entry per card."""
    shown: list[str] = []

    def _answer():
        future = slot._approval_futures.get("req-cov-1")
        if future is not None and not future.done():
            shown.append("card")
            future.set_result(outcome)

    return shown, _answer


@pytest.mark.parametrize("grant", ["trust", "yolo"])
@pytest.mark.asyncio
async def test_trust_or_yolo_shows_the_card_instead_of_answering_trust(tmp_path, grant):
    state, client = _runner_state(tmp_path)
    slot = _slot()
    _grant(state, slot, grant)
    _set_stream(client, [_question(), _complete()])
    shown, answer = _card_answers(slot, "rejected")
    state.push_slots_update.side_effect = answer
    await _drive(state, slot)
    assert shown == ["card"]
    client.approve_tool.assert_not_awaited()
    client.reject_tool.assert_awaited()


@pytest.mark.parametrize("grant", ["trust", "yolo"])
@pytest.mark.asyncio
async def test_trust_or_yolo_still_answers_an_ordinary_request(tmp_path, grant):
    state, client = _runner_state(tmp_path)
    slot = _slot()
    _grant(state, slot, grant)
    _set_stream(client, [_ordinary(), _complete()])
    shown, answer = _card_answers(slot, "rejected")
    state.push_slots_update.side_effect = answer
    await _drive(state, slot)
    assert shown == []
    client.approve_tool.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_normal_chat_still_shows_the_card_and_the_person_may_trust(tmp_path):
    state, client = _runner_state(tmp_path)
    slot = _slot()
    _set_stream(client, [_question(), _complete()])
    shown, answer = _card_answers(slot, "approved")
    state.push_slots_update.side_effect = answer
    await _drive(state, slot)
    assert shown == ["card"]
    client.approve_tool.assert_awaited_once()
    assert client.approve_tool.await_args.args[0] == "req-cov-1"
