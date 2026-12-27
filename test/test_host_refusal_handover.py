"""A refusal the session handle makes itself reaches the model and the person.

The handle refuses some permission requests before any consumer sees them (a
reused call id, a zero-tool spec, an unreadable MCP identity). It steers its
notice into the turn first, but codex has no refusal steer: codex reads the
reject as a user's denial and ends the turn ``cancelled``. The handle records
such a refusal for the turn, the provider reads it through, and the dashboard
chat and the sub-agent run hand the reason over with the refusal recovery they
already have, a bounded number of times.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from dashboard_approval_helpers import _async_iter, _make_slot, _make_state, _patch_stats

from kiro_crew.acp import batch_guard, session_handle_turn
from kiro_crew.acp._dispatch_parts import permission_requests
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import ACP_BACKEND_KAS, JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX
from kiro_crew.constants import DENY_CAUSE_REUSED_CALL_ID, DENY_CAUSE_SURFACE_POLICY
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.state import (
    HOOK_CONTINUATION_RECOVERY_PREFIX,
    REFUSAL_RECOVERY_PREFIX,
    build_refusal_recovery_prompt,
)
from kiro_crew.deny_notice import POLICY_REROUTE_TEXT, REFUSED_TURN_RESUME_MAX
from kiro_crew.hooks import TOOL_ALLOW, ToolHookResult
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent, LLMProvider

_WRAPPED = "/bin/zsh -lc 'cat first.test; cat second.test'"
_TITLE = "cat first.test; cat second.test"
_REFUSAL = (
    "Tool request 8",
    "the backend reported this call with other arguments than its permission request",
    DENY_CAUSE_REUSED_CALL_ID,
)


def _handle(backend: str) -> tuple[AcpSessionHandle, list[tuple]]:
    rt = MagicMock()
    rt.acp_backend = backend
    rt.pid = None
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    rt.supports_image_prompt = False
    sent: list[tuple] = []

    async def _send_response(request_id, payload):
        sent.append((request_id, payload))

    async def _send_request(method, params, **_kw):
        sent.append((method, params))
        return 1

    rt.send_response = _send_response
    rt.send_request = _send_request
    return AcpSessionHandle("s-1", asyncio.Queue(), rt), sent


def _reused_request(handle: AcpSessionHandle, *, approval=None):
    """A reused id: the start carries the wrapped command, the approval another script."""
    handle._handle_update(
        JsonRpcMessage(
            method="session/update",
            params={
                "sessionId": "s-1",
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "call_x",
                    "title": _TITLE,
                    "kind": "execute",
                    "rawInput": {"command": _WRAPPED, "cwd": "/w"},
                },
            },
        )
    )
    return handle._build_permission_event(
        JsonRpcMessage(
            id=8,
            method="session/request_permission",
            params={
                "sessionId": "s-1",
                "toolCall": {
                    "toolCallId": "call_x",
                    "title": _TITLE,
                    "rawInput": approval or {"command": "cat other.test", "cwd": "/w"},
                },
                "options": [
                    {"optionId": "approved", "name": "Yes", "kind": "allow_once"},
                    {"optionId": "cancel", "name": "No", "kind": "reject_once"},
                ],
            },
        )
    )


class TestTheHandleRecordsWhatNoSteerDelivered:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("approval", "category"),
        [
            ({"command": "cat other.test", "cwd": "/w"}, "command"),
            ({"command": _TITLE, "cwd": "/different"}, "cwd"),
        ],
    )
    async def test_first_request_conflict_logs_only_category(self, approval, category, caplog):
        handle, sent = _handle(ACP_BACKEND_CODEX)
        event = _reused_request(handle, approval=approval)
        assert await handle._refuse_reused_call_id(event)
        assert len(sent) == 1
        assert f"conflict={category}" in caplog.text
        assert "the id is reused" not in caplog.text
        for fragment in (_TITLE, "other.test", "/different"):
            assert fragment not in caplog.text
            assert fragment not in str(handle.undelivered_host_refusals)

    @pytest.mark.parametrize(
        ("own", "cached", "category"),
        [
            ({"path": "/a", "token_file": "x"}, {"path": "/a", "token_file": "y"}, "other"),
            (["cat a"], {"command": "cat a"}, "non-dict"),
            ({"command": "cat a", "cwd": "/b"}, {"command": "cat a", "cwd": "/b", "n": "1"}, ""),
        ],
    )
    def test_the_category_never_names_the_argument(self, own, cached, category):
        assert permission_requests._argument_conflict(own, cached) == category

    @pytest.mark.asyncio
    async def test_matching_script_remains_eligible_for_normal_checks(self):
        handle, sent = _handle(ACP_BACKEND_CODEX)
        event = _reused_request(handle, approval={"command": _TITLE, "cwd": "/w"})
        assert not await handle._refuse_reused_call_id(event)
        assert not sent and not handle.undelivered_host_refusals

    @pytest.mark.asyncio
    async def test_a_codex_refusal_is_recorded_for_the_turn(self):
        handle, sent = _handle(ACP_BACKEND_CODEX)
        event = _reused_request(handle)
        assert await handle._refuse_reused_call_id(event) is True
        assert sent == [(8, {"outcome": {"outcome": "selected", "optionId": "cancel"}})]
        assert handle.undelivered_host_refusals == [_REFUSAL]

    @pytest.mark.asyncio
    async def test_a_steered_refusal_is_not_recorded(self):
        handle, sent = _handle(ACP_BACKEND_KAS)
        assert await handle._refuse_reused_call_id(_reused_request(handle)) is True
        assert [entry[0] for entry in sent] == ["_session/steer", 8]
        assert handle.undelivered_host_refusals == []

    @pytest.mark.asyncio
    async def test_a_childs_refusal_is_not_the_parent_turns(self):
        handle, _sent = _handle(ACP_BACKEND_CODEX)
        event = _reused_request(handle)
        event.sub_session_id = "child-1"
        assert await handle._refuse_reused_call_id(event) is True
        assert handle.undelivered_host_refusals == []

    @pytest.mark.asyncio
    async def test_the_record_keeps_the_floor_stores_bounds(self):
        handle, _sent = _handle(ACP_BACKEND_CODEX)
        event = _reused_request(handle)
        long_reason = "x" * 10_000
        for _ in range(batch_guard.MAX_KEPT_REFUSALS + 3):
            await handle._reject_with_host_notice(
                event, long_reason, cause=DENY_CAUSE_REUSED_CALL_ID
            )
        refusals = handle.undelivered_host_refusals
        assert len(refusals) == batch_guard.MAX_KEPT_REFUSALS
        assert len(refusals[0][1]) < len(long_reason)
        # The overflow is counted and said once, in the last slot.
        assert refusals[-1][1] == "4 more refused calls in this turn are not listed"
        assert sum("not listed" in reason for _title, reason, _cause in refusals) == 1

    @pytest.mark.asyncio
    async def test_a_zero_tool_refusal_is_recorded_too(self):
        handle, sent = _handle(ACP_BACKEND_CODEX)
        handle.spec_zero_tools = True
        event = _reused_request(handle)
        assert await handle._deny_zero_tools(event) is True
        assert sent == [(8, {"outcome": {"outcome": "selected", "optionId": "cancel"}})]
        [(title, reason, cause)] = handle.undelivered_host_refusals
        assert title == _TITLE and '"tools": []' in reason and cause == DENY_CAUSE_SURFACE_POLICY

    def test_every_turn_starts_with_none(self):
        assert "self.undelivered_host_refusals = []" in inspect.getsource(
            session_handle_turn._run_turn
        )

    @pytest.mark.asyncio
    async def test_a_stream_that_starts_no_turn_hands_over_none(self):
        # The consumer reads the record after every stream: one that ends before
        # the turn's reset must not show the previous turn's refusals again.
        handle, sent = _handle(ACP_BACKEND_CODEX)
        handle.undelivered_host_refusals.append(_REFUSAL)
        handle._host_refusals_dropped = 2
        handle._agent_turn_start = None
        events = [e async for e in handle._run_turn(AsyncMock(), 5.0, agent_started=True)]
        assert events == [] and sent == []
        assert handle.undelivered_host_refusals == []
        assert handle._host_refusals_dropped == 0

    @pytest.mark.asyncio
    async def test_a_running_turn_keeps_its_record(self):
        handle, _sent = _handle(ACP_BACKEND_CODEX)
        handle.undelivered_host_refusals.append(_REFUSAL)
        handle._agent_turn_start = None
        handle._turn_done.clear()
        events = [e async for e in handle._run_turn(AsyncMock(), 5.0, agent_started=True)]
        assert events == []
        assert handle.undelivered_host_refusals == [_REFUSAL]

    @pytest.mark.asyncio
    async def test_a_compaction_the_build_does_not_offer_hands_over_none(self):
        handle, sent = _handle(ACP_BACKEND_KAS)
        handle.undelivered_host_refusals.append(_REFUSAL)
        handle._kas_compact_request = lambda _message: True
        handle._kas_compact_advertised = lambda: False
        events = [e async for e in handle.prompt("/compact")]
        assert [e.kind for e in events][-1] == EVENT_COMPLETE and sent == []
        assert handle.undelivered_host_refusals == []


class _BareProvider(LLMProvider):
    async def start(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    async def stream(self, message: str):
        yield LLMEvent(kind=EVENT_COMPLETE)

    async def approve_tool(self, request_id, *, always: bool = False) -> None:
        return None

    async def reject_tool(self, request_id) -> None:
        return None

    def context_usage_pct(self) -> float:
        return 0.0


class TestTheProvidersReadItThrough:
    def test_both_wrappers_read_the_handles_record(self):
        handle, _sent = _handle(ACP_BACKEND_CODEX)
        handle.undelivered_host_refusals.append(_REFUSAL)
        inner = AcpSessionProvider(handle, handle._runtime)
        outer = object.__new__(AcpProvider)
        outer._client = inner
        assert inner.undelivered_host_refusals == (_REFUSAL,)
        assert outer.undelivered_host_refusals == (_REFUSAL,)
        handle.undelivered_host_refusals = []
        assert outer.undelivered_host_refusals == ()

    def test_others_report_none(self):
        outer = object.__new__(AcpProvider)
        outer._client = MagicMock(spec=AcpClient)
        assert outer.undelivered_host_refusals == ()
        assert _BareProvider().undelivered_host_refusals == ()


async def _drive(
    state,
    slot,
    client,
    *,
    refused_turns: int,
    refusal: tuple = (_REFUSAL,),
    stop_reason: str = "cancelled",
    message: str = "check the print records",
    synthetic: bool = False,
) -> list[str]:
    """Run a turn whose first *refused_turns* prompts end on *stop_reason*, each on *refusal*.

    A refused prompt writes no text. Every later prompt answers, so no
    empty-response retry follows.
    """
    client.context_usage_pct = MagicMock(return_value=0.0)
    client._client = client
    client.last_prompt_stats = None
    prompts: list[str] = []

    def _stream(message, *a, **kw):
        prompts.append(str(message))
        if len(prompts) <= refused_turns:
            client.undelivered_host_refusals = refusal
            return _async_iter([LLMEvent(kind=EVENT_COMPLETE, stop_reason=stop_reason)])
        client.undelivered_host_refusals = ()
        return _async_iter(
            [
                LLMEvent(kind=EVENT_TEXT_CHUNK, text="done"),
                LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )

    client.stream = MagicMock(side_effect=_stream)
    with _patch_stats():
        await _run_chat(state, slot, message, _synthetic_payload=synthetic)
        for _ in range(REFUSED_TURN_RESUME_MAX + 3):
            task = slot.task
            if task is None or task.done():
                break
            await task
    return prompts


def _refused_rows(slot) -> list[str]:
    return [
        m.get("content", "")
        for m in slot.messages
        if m.get("role") == "tool" and _REFUSAL[0] in m.get("content", "")
    ]


class TestTheDashboardChatHandsItOver:
    @pytest.mark.asyncio
    async def test_the_reason_reaches_the_person_and_the_model(self, tmp_path):
        state, client = _make_state(tmp_path)
        slot = _make_slot()
        prompts = await _drive(state, slot, client, refused_turns=1)
        rows = _refused_rows(slot)
        assert len(rows) == 1 and "other arguments than its permission request" in rows[0]
        assert len(prompts) == 2, prompts
        assert prompts[1].startswith(REFUSAL_RECOVERY_PREFIX)
        assert "other arguments than its permission request" in prompts[1]
        assert "aborted" in prompts[1]
        # No claim of an earlier call, and the command is not handed back to rerun.
        assert "earlier call" not in prompts[1]
        assert _TITLE not in prompts[1]
        # The gateway's cause, not a policy verdict: reissue the call, do not route around it.
        assert "refused by the Kiro Crew gateway, not judged by a safety policy" in prompts[1]
        assert "Reissue it as a new call" in prompts[1]
        assert POLICY_REROUTE_TEXT not in prompts[1]

    def test_a_policy_refusal_keeps_the_policy_wording_beside_a_gateway_one(self):
        policy = ("git push", "Blocked by security policy: git push")
        prompt = build_refusal_recovery_prompt(
            [policy, _REFUSAL[:2]], causes={_REFUSAL[:2]: DENY_CAUSE_REUSED_CALL_ID}
        )
        assert "blocked by a Kiro Crew safety policy" in prompt
        assert POLICY_REROUTE_TEXT in prompt
        assert "Reissue it as a new call" in prompt
        # Each instruction names the kind of refusal it is for.
        assert "for a call a safety policy blocked, " + POLICY_REROUTE_TEXT in prompt
        assert "For a call the gateway refused without judging it, follow its note" in prompt

    @pytest.mark.parametrize(
        "cause, note",
        [
            (DENY_CAUSE_REUSED_CALL_ID, "Reissue it as a new call"),
            (DENY_CAUSE_SURFACE_POLICY, "do not look for a sanctioned form of it here"),
        ],
    )
    def test_a_turn_that_showed_text_is_not_sent_to_an_alternative(self, cause, note):
        refusal = (_TITLE, "refused by the session handle")
        prompt = build_refusal_recovery_prompt([refusal], answered=True, causes={refusal: cause})
        assert note in prompt
        assert "allowed alternative" not in prompt
        assert "follow the note for each refused call below" in prompt

    def test_a_turn_that_showed_text_scopes_the_reroute_to_the_policy_block(self):
        policy = ("git push", "Blocked by security policy: git push")
        prompt = build_refusal_recovery_prompt(
            [policy, _REFUSAL[:2]],
            answered=True,
            causes={_REFUSAL[:2]: DENY_CAUSE_REUSED_CALL_ID},
        )
        assert "continue from there: for a call a safety policy blocked, use an allowed" in prompt
        assert "For a call the gateway refused without judging it, follow its note" in prompt
        assert "Reissue it as a new call" in prompt

    def test_a_policy_block_alone_keeps_its_wording(self):
        policy = ("git push", "Blocked by security policy: git push")
        prompt = build_refusal_recovery_prompt([policy], answered=True)
        assert "continue from there: use an allowed alternative" in prompt
        assert "and say what it changed. Only if the task IS finished" in prompt
        assert "without judging" not in prompt

    @pytest.mark.asyncio
    async def test_the_recoveries_are_bounded(self, tmp_path, caplog):
        state, client = _make_state(tmp_path)
        slot = _make_slot()
        with caplog.at_level(logging.INFO):
            prompts = await _drive(state, slot, client, refused_turns=REFUSED_TURN_RESUME_MAX + 5)
        assert len(prompts) == REFUSED_TURN_RESUME_MAX + 1, prompts
        # Every refusal is still shown, the last one too.
        assert len(_refused_rows(slot)) == REFUSED_TURN_RESUME_MAX + 1
        # The capped turn is logged as the refusal it was, not as a user's Stop.
        messages = [record.getMessage() for record in caplog.records]
        assert not any(m.startswith("Turn cancelled by user") for m in messages)
        assert sum("no recovery is owed" in m for m in messages) == 1

    @pytest.mark.asyncio
    async def test_a_capped_turn_that_ended_silently_is_not_retried(self, tmp_path):
        # A backend that ends a refused turn with end_turn and no text (OpenCode)
        # leaves the capped turn looking empty. It is a refused turn, so the
        # empty-response ladder must not replay it or queue a continuation, which
        # would start the refusal count again.
        state, client = _make_state(tmp_path)
        slot = _make_slot()
        prompts = await _drive(
            state, slot, client, refused_turns=REFUSED_TURN_RESUME_MAX + 5, stop_reason="end_turn"
        )
        assert len(prompts) == REFUSED_TURN_RESUME_MAX + 1, prompts
        assert all(p.startswith(REFUSAL_RECOVERY_PREFIX) for p in prompts[1:]), prompts
        assert len(_refused_rows(slot)) == REFUSED_TURN_RESUME_MAX + 1
        assert slot._empty_response_retries == 0

    @pytest.mark.asyncio
    async def test_a_hook_continuation_does_not_restart_the_count(self, tmp_path):
        # A hook continuation resets the hook depth. If it reset the refusal
        # count too, a hook that blocks and a handle that refuses on every turn
        # would reset each other's count, and neither cap would hold.
        state, client = _make_state(tmp_path)
        slot = _make_slot()
        slot._refusal_recovery_depth = REFUSED_TURN_RESUME_MAX
        client.context_usage_pct = MagicMock(return_value=0.0)
        client._client = client
        client.last_prompt_stats = None
        prompts: list[str] = []

        def _stream(message, *a, **kw):
            prompts.append(str(message))
            client.undelivered_host_refusals = (_REFUSAL,)
            return _async_iter([LLMEvent(kind=EVENT_COMPLETE, stop_reason="cancelled")])

        client.stream = MagicMock(side_effect=_stream)
        with _patch_stats():
            await _run_chat(
                state,
                slot,
                f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\ngo on",
                _synthetic_payload=True,
            )
            for _ in range(3):
                task = slot.task
                if task is None or task.done():
                    break
                await task
        assert len(prompts) == 1, prompts
        assert slot._refusal_recovery_depth == REFUSED_TURN_RESUME_MAX
        assert len(_refused_rows(slot)) == 1

    @pytest.mark.asyncio
    async def test_a_person_s_message_restarts_the_count(self, tmp_path):
        state, client = _make_state(tmp_path)
        slot = _make_slot()
        slot._refusal_recovery_depth = REFUSED_TURN_RESUME_MAX
        prompts = await _drive(state, slot, client, refused_turns=1)
        assert len(prompts) == 2, prompts
        assert prompts[1].startswith(REFUSAL_RECOVERY_PREFIX)

    @pytest.mark.asyncio
    async def test_a_gateway_turn_restarts_the_count(self, tmp_path):
        # A slot that only the gateway drives, with heartbeats or workflow
        # follow-ups, has no person to restart the count. A capped run from one
        # incident must not leave the next incident without its recovery.
        state, client = _make_state(tmp_path)
        slot = _make_slot()
        slot._refusal_recovery_depth = REFUSED_TURN_RESUME_MAX
        prompts = await _drive(
            state,
            slot,
            client,
            refused_turns=1,
            message="[Cron notification from heartbeat] check the print records",
            synthetic=True,
        )
        assert len(prompts) == 2, prompts
        assert prompts[1].startswith(REFUSAL_RECOVERY_PREFIX)

    @pytest.mark.asyncio
    async def test_a_cancelled_turn_with_no_refusal_is_left_alone(self, tmp_path):
        state, client = _make_state(tmp_path)
        slot = _make_slot()
        prompts = await _drive(state, slot, client, refused_turns=1, refusal=())
        assert len(prompts) == 1, prompts
        assert _refused_rows(slot) == []


@pytest.mark.usefixtures("close_subagent_managers")
class TestTheSubagentRunResumes:
    @pytest.mark.asyncio
    async def test_a_handle_refusal_resumes_with_the_reason(self):
        from test_subagent_refused_turn_resume import _Provider, _run

        class _HandleRefusing(_Provider):
            @property
            def undelivered_host_refusals(self):
                return (_REFUSAL,) if len(self.prompts) <= self._cancel_turns else ()

        provider = _HandleRefusing(cancel_turns=1)
        provider.ask = 0
        info = await _run(provider, ToolHookResult(action=TOOL_ALLOW))
        assert len(provider.prompts) == 2, provider.prompts
        assert "other arguments than its permission request" in provider.prompts[1]
        assert "done after rephrasing" in (info.result or "")

    @pytest.mark.asyncio
    async def test_the_resumes_are_bounded(self):
        from test_subagent_refused_turn_resume import _Provider, _run

        class _HandleRefusing(_Provider):
            @property
            def undelivered_host_refusals(self):
                return (_REFUSAL,) if len(self.prompts) <= self._cancel_turns else ()

        provider = _HandleRefusing(cancel_turns=REFUSED_TURN_RESUME_MAX + 5)
        provider.ask = 0
        await _run(provider, ToolHookResult(action=TOOL_ALLOW))
        assert len(provider.prompts) == REFUSED_TURN_RESUME_MAX + 1
