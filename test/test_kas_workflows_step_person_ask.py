"""A call only a person may approve waits for one on a workflow step too.

The chat turn asks ``person_ask.needs_person`` before any rung approves a call: an
organization's ``ask`` on a Kiro Agent web term, or the first use of the AWS access
tool for an account and role. The step gate asks the same module, so under Trust
either waits for a person.
"""

from __future__ import annotations

import pytest
from test_kas_workflows_step_gate import _OPTIONS, _ask_framed, _real_identity_router, _sent

from kiro_crew.testing.wait import async_wait_until

_AWS_FRAME = {
    "sessionUpdate": "tool_call",
    "toolCallId": "tc-aws",
    "title": "aws_access",
    "kind": "other",
    "status": "in_progress",
    "rawInput": {"profile": "dev", "task": "list the buckets"},
    "_meta": {"kiro": {"mcpServerName": "kirocrew-core", "toolName": "aws_access"}},
}
_AWS_REQ = {
    "sessionId": "s0",
    "toolCall": {
        "toolCallId": "tc-aws",
        "status": "pending",
        "title": "@kirocrew-core/aws_access",
    },
    "options": list(_OPTIONS),
    "_meta": {
        "kiro": {
            "toolId": "mcp_kirocrew_core_aws_access",
            "consent": {"capability": "mcp", "resource": "kirocrew-core/aws_access"},
        }
    },
}


@pytest.mark.asyncio
async def test_a_first_use_of_the_aws_access_tool_holds_a_trusted_step_for_a_person():
    router, rt, sink, _, _ = await _real_identity_router("trust")
    await _ask_framed(sink, 1, _AWS_FRAME, _AWS_REQ)
    await async_wait_until(lambda: router.approvals() or rt.responses)
    assert _sent(rt) == [] and len(router.approvals()) == 1
