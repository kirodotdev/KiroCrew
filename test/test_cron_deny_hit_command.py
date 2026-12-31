"""A deny-rule refusal names the command it refused, not the tool call's title.

The owner reads that text on the refusal note and in the job dialog before
allowing the rule, so it must say what an allow lets through.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import patch

import pytest

from kiro_crew import llm_helpers
from kiro_crew.llm_helpers import ToolApprovalPolicy, stream_and_collect
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, LLMEvent

_REASON = "Blocked by security policy: terraform destroy.*"


def _event(params: dict[str, Any], kind: str) -> LLMEvent:
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title="Running a shell command",
        request_id="r1",
        tool_kind=kind,
        tool_input=json.dumps(params),
        raw_tool_params=params,
        raw_params_trusted=True,
    )


class _Provider:
    def __init__(self, event: LLMEvent) -> None:
        self._event = event

    async def approve_tool(self, request_id: str) -> bool:
        return False

    async def reject_tool(self, request_id: str) -> None:
        return None

    async def stream(self, message: str) -> AsyncIterator[LLMEvent]:
        yield self._event
        yield LLMEvent(kind=EVENT_COMPLETE, text="")


async def _hits(event: LLMEvent) -> list[str]:
    async def _refuse(*_a: Any, on_decision: Any = None, **_kw: Any) -> bool:
        on_decision("denied", "always_deny", _REASON, "")
        return False

    seen: list[str] = []
    with patch.object(llm_helpers, "_resolve_permission", _refuse):
        await stream_and_collect(
            _Provider(event),  # type: ignore[arg-type]
            "q",
            approval_policy=ToolApprovalPolicy.AUTO_APPROVE,
            retry_transient=False,
            on_deny_hit=lambda what, _reason, _waivable: seen.append(what),
        )
    return seen


@pytest.mark.asyncio
async def test_a_refused_shell_call_is_named_by_its_command() -> None:
    hits = await _hits(_event({"command": "terraform destroy -auto-approve"}, "execute"))
    assert hits == ["terraform destroy -auto-approve"]


def test_each_new_refused_rule_is_told_as_it_is_recorded() -> None:
    from kiro_crew.slack.gateway import _GateTally

    told: list[tuple[str, str, bool]] = []
    tally = _GateTally()
    tally.on_deny_hit_noted = told.append
    tally.note_deny_hit("terraform destroy", _REASON, False)
    tally.note_deny_hit("terraform destroy -x", _REASON, False)  # same rule: not again
    tally.note_deny_hit("terraform destroy", _REASON, True)  # now an allow could reach it
    assert told == [("terraform destroy", _REASON, False), ("terraform destroy", _REASON, True)]


async def _waivable(mech: str, tier: str) -> list[bool]:
    async def _refuse(*_a: Any, on_decision: Any = None, **_kw: Any) -> bool:
        on_decision("denied", mech, _REASON, tier)
        return False

    seen: list[bool] = []
    event = _event({"command": "terraform destroy"}, "execute")
    with (
        patch.object(llm_helpers, "_resolve_permission", _refuse),
        patch("kiro_crew.dashboard.deny_override.request_takes_waivers", return_value=True),
    ):
        await stream_and_collect(
            _Provider(event),  # type: ignore[arg-type]
            "q",
            approval_policy=ToolApprovalPolicy.AUTO_APPROVE,
            retry_transient=False,
            on_deny_hit=lambda _what, _reason, waivable: seen.append(waivable),
        )
    return seen


@pytest.mark.asyncio
async def test_a_hook_refusal_is_offered_only_from_the_deny_rules_tier() -> None:
    # The deny-rules tier and the title tier read the waivers; an MCP auto-deny never does.
    assert await _waivable("always_deny_hook", "deny-rules") == [True]
    assert await _waivable("always_deny", "") == [True]
    assert await _waivable("always_deny_hook", "mcp-auto-deny") == [False]
    assert await _waivable("always_deny_hook", "") == [False]


@pytest.mark.asyncio
async def test_a_refused_call_with_no_command_keeps_its_title() -> None:
    hits = await _hits(_event({"path": "notes.txt"}, "other"))
    assert hits == ["Running a shell command"]
