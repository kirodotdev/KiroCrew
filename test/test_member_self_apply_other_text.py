"""Other text reaching a Bot's check-in ends it as a check-in (``slot._turn_goal_checkin``).

A self-apply list skips the owner's card only in one of the Bot's own check-ins
that no other text reached (``handlers.member_self_apply``). A steer is covered in
``test_member_self_apply.py``; these are the other ways text reaches the turn:
context put in front of the prompt, an answer to the Bot's question card, and a
typed form answer. Each clears the mark through
``slack.turn_requester.forget_turn_requester``; the control case of each keeps it.
A notice that names the call (a refusal, a repeat-loop warning) carries text from
outside Crew, the tool's own arguments, so it clears the mark through
``end_goal_checkin``, leaving who asked unchanged; a refusal steered from below the
dashboard (the ACP permission floor, the batch write guard) finds the turn's slot
bound for its task. A linked Slack thread's parent message, added to the prompt, is
Slack text and ends it too. Lessons and pinned memory are content the turn's own prompt
carried, so they leave it, as a tool's result does.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import source_corpus


async def _run_checkin(state, slot) -> None:
    """Run *slot*'s turn as one of the Bot's own check-ins, bounded."""
    from kiro_crew.dashboard.chat import _run_chat

    async def _turn() -> None:
        slot.task = asyncio.current_task()
        await _run_chat(state, slot, "[Heartbeat] review your goals", _goal_checkin=True)

    runner = asyncio.ensure_future(_turn())
    try:
        # Bounded below the suite timeout: a turn that never ends fails here.
        await asyncio.wait_for(asyncio.shield(runner), timeout=60)
    finally:
        if not runner.done():
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("notice", [True, False], ids=["sub-agent-notice", "nothing-in-front"])
async def test_context_put_in_front_of_a_check_in_ends_it(tmp_path, notice: bool) -> None:
    from dashboard_approval_helpers import (
        _async_iter,
        _complete_event,
        _context_builder,
        _make_slot,
        _make_state,
        _patch_stats,
    )

    state, client = _make_state(tmp_path, context_builder=_context_builder())
    slot = _make_slot()
    if notice:
        # A sub-agent's notice is drained into the prompt of the Bot's next turn.
        slot._pending_subagent_failures.append("A sub-agent result is waiting on disk.")
    seen: dict[str, bool] = {}

    def _stream(*_a, **_k):
        # The engine is called once the prompt is built: the mark as it stands then.
        seen["checkin"] = slot._turn_goal_checkin
        return _async_iter([_complete_event()])

    client.stream = MagicMock(side_effect=_stream)
    with _patch_stats():
        await _run_checkin(state, slot)
    assert seen == {"checkin": not notice}


@pytest.mark.asyncio
@pytest.mark.parametrize("status, kept", [("answered", False), ("dismissed", True)])
async def test_an_answer_to_the_bots_question_ends_the_check_in(
    monkeypatch, status: str, kept: bool
) -> None:
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard.handlers import ask_question as ask_routes

    slot = MagicMock(key="chat-1")
    slot.task = asyncio.get_running_loop().create_future()
    slot._turn_goal_checkin = True
    state = MagicMock(_slots={"chat-1": slot}, _agent_asks={})
    state.get_slot = state._slots.get
    state.wait_agent_ask = AsyncMock(return_value={"status": status, "answers": {}})
    monkeypatch.setattr(ask_routes, "_attested_session", AsyncMock(return_value="dashboard:chat-1"))
    app = web.Application()
    app["state"] = state
    request = make_mocked_request(
        "POST", "/api/agent-ask/a1/wait", app=app, match_info={"ask_id": "a1"}
    )
    response = await ask_routes.api_agent_ask_wait(request)
    assert response.status == 200
    assert slot._turn_goal_checkin is kept


@pytest.mark.asyncio
@pytest.mark.parametrize("action, kept", [("accept", False), ("decline", True)])
async def test_a_typed_form_answer_ends_the_check_in(tmp_path, action: str, kept: bool) -> None:
    from dashboard_approval_helpers import (
        _complete_event,
        _context_builder,
        _make_slot,
        _make_state,
        _patch_stats,
        _set_stream,
    )

    from kiro_crew.providers.base import LLMEvent

    state, client = _make_state(tmp_path, context_builder=_context_builder())
    slot = _make_slot()
    asked = LLMEvent(kind="elicitation_request", request_id="el-1", title="Pick")
    asked.elicitation = {
        "mode": "form",
        "message": "Pick",
        "fields": [{"name": "confirm", "kind": "boolean", "required": True}],
    }
    _set_stream(client, [asked, _complete_event()])
    seen: dict[str, bool] = {}

    async def _answered(*_a, **_k):
        seen["checkin"] = slot._turn_goal_checkin

    client.answer_elicitation = AsyncMock(side_effect=_answered)
    register = type(slot).register_approval

    def _register_and_answer(self, request_id, fut, row):
        register(self, request_id, fut, row)

        def _answer() -> None:
            # What the dashboard's answer route writes, then the resolve.
            if action == "accept":
                meta = json.loads(row["cls"])
                row["cls"] = json.dumps({**meta, "answer": {"confirm": True}})
            fut.set_result(action)

        asyncio.get_running_loop().call_soon(_answer)

    with _patch_stats(), patch.object(type(slot), "register_approval", _register_and_answer):
        await _run_checkin(state, slot)
    assert seen == {"checkin": kept}


class _SteerClient:
    supports_refusal_steer = True

    def __init__(self, accepts: bool = True) -> None:
        self.sent: list[str] = []
        self.accepts = accepts

    async def steer(self, text: str, **_k) -> bool:
        self.sent.append(text)
        return self.accepts


@pytest.mark.asyncio
@pytest.mark.parametrize("helper", ["policy", "policy-withheld-slot", "repeat-loop"])
@pytest.mark.parametrize("steers", [True, False], ids=["steered", "cannot-steer"])
async def test_a_host_notice_steered_into_a_check_in_ends_it(helper: str, steers: bool) -> None:
    from kiro_crew.dashboard.chat_turn import deny_chokepoints as dc

    slot = MagicMock()
    slot._turn_goal_checkin = True
    client = _SteerClient()
    if not steers:
        client.supports_refusal_steer = False
    if helper == "policy":
        await dc._steer_policy_notice(client, "Bash", "blocked", [], slot, hook_name="guard")
    elif helper == "policy-withheld-slot":
        await dc._steer_policy_notice(
            client, "Bash", "blocked", [], hook_name="guard", checkin_slot=slot
        )
    else:
        await dc._steer_repeat_loop_notice(client, "You ran this call three times.", slot)
    assert bool(client.sent) is steers
    assert slot._turn_goal_checkin is (not steers)


def test_only_the_notices_that_name_the_call_end_a_check_in() -> None:
    # A refusal names the call, so every caller of the refusal helper names the
    # turn's slot. Of the host-notice helper's callers, the repeat-loop warning and
    # the shell parse hint name the call and a PreToolUse hook note is hook-authored
    # text, so all three pass it; lessons and pinned memory are content the prompt
    # carried.
    import ast

    policy_calls = 0
    host_callers: dict[str, set[bool]] = {}
    for path, _text, tree in source_corpus.parsed_candidates(
        require_any=("_steer_policy_notice", "_steer_repeat_loop_notice"),
        skip_syntax_errors=False,
    ):
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            kw = {k.arg for k in node.keywords}
            if name == "_steer_policy_notice":
                policy_calls += 1
                assert len(node.args) >= 5 or kw & {"slot", "checkin_slot"}, (path, node.lineno)
            elif name == "_steer_repeat_loop_notice":
                host_callers.setdefault(path.name, set()).add(len(node.args) >= 3 or "slot" in kw)
    assert policy_calls >= 6
    assert host_callers == {
        "tool_results.py": {True},
        "session_events.py": {False},
        "pre_tool_gate.py": {True, False},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("steers", [True, False], ids=["refusal-steered", "cannot-steer"])
async def test_a_refusal_steered_from_below_the_dashboard_ends_the_check_in(
    tmp_path, steers: bool
) -> None:
    # The permission floor and the batch write guard steer their refusal through
    # ``deny_notice.steer_notice_into_refused_turn`` from inside the turn's own task.
    from dashboard_approval_helpers import (
        _complete_event,
        _context_builder,
        _make_slot,
        _make_state,
        _patch_stats,
    )

    from kiro_crew import deny_notice

    state, client = _make_state(tmp_path, context_builder=_context_builder())
    slot = _make_slot()
    transport = _SteerClient()
    transport.supports_refusal_steer = steers
    seen: dict[str, bool] = {}

    async def _events():
        notice = deny_notice.build_refusal_steer_notice("Bash: rm -rf build", "blocked")
        await deny_notice.steer_notice_into_refused_turn(transport, notice)
        seen["checkin"] = slot._turn_goal_checkin
        yield _complete_event()

    client.stream = MagicMock(side_effect=lambda *_a, **_k: _events())
    with _patch_stats():
        await _run_checkin(state, slot)
    assert bool(transport.sent) is steers
    assert seen == {"checkin": not steers}


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [True, False], ids=["parent-included", "other-thread"])
async def test_a_slack_thread_parent_put_in_a_check_in_ends_it(tmp_path, linked: bool) -> None:
    # A newly linked thread's parent message is Slack text added to the next prompt.
    from dashboard_approval_helpers import (
        _async_iter,
        _complete_event,
        _context_builder,
        _make_slot,
        _make_state,
        _patch_stats,
    )

    state, client = _make_state(tmp_path, context_builder=_context_builder())
    slot = _make_slot()
    slot._slack_linked = True
    slot._slack_channel = "C1"
    slot._slack_thread_ts = "1.2"
    slot._pending_thread_parent = ("C1", "1.2" if linked else "9.9", "Please change the goal")
    seen: dict[str, bool] = {}

    def _stream(*_a, **_k):
        seen["checkin"] = slot._turn_goal_checkin
        return _async_iter([_complete_event()])

    client.stream = MagicMock(side_effect=_stream)
    with _patch_stats():
        await _run_checkin(state, slot)
    assert seen == {"checkin": not linked}
