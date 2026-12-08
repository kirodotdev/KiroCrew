"""The pause reference names the step that was running when a Bot's turn was paused.

A person's send to a busy Bot cancels the running turn (``responsive_chat.accept``),
and the next turn gets a bounded reference of the paused work
(``_recovery_rows``, then ``prompt_context``). It lists each tool step as
``finished`` or ``unfinished``, so the Bot can check a step that may have
stopped partway before it acts again. The step cut by the pause is the newest
row. The bound must keep it, and the opener, however many steps came before
and however long the opener is.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from test_responsive_chat import fixture as responsive_fixture  # noqa: F401  (registers it)

from kiro_crew.dashboard import responsive_chat as rc

OPENER = "Migrate the billing service to the new cluster"
CUT_STEP = "kubectl apply -f billing-cutover.yaml"
# The role and status labels are kept whole, so the last row may pass the
# character bound by their length.
LABEL_SLACK = 64


@pytest.fixture
def env(responsive_fixture):  # noqa: F811  (the shared fixture, by its imported name)
    return responsive_fixture


def _busy(slot, opener: str) -> None:
    slot.task = asyncio.get_running_loop().create_future()
    rc.begin_turn(slot, protected=False)
    slot._active_turn_session_key = rc.effective_session_key(slot)
    slot._acp_client = SimpleNamespace(awaiting_permission=False, has_active_turn=lambda: True)
    slot.append("user", opener)


def _finished_steps(slot, count: int) -> None:
    for step in range(count):
        slot.append(
            "tool",
            f"🔧 Shell step {step}",
            meta={"input": f"./check.sh {step}", "output": f"step {step} ok\n" + "log " * 800},
        )


def _cut_step(slot) -> None:
    # The step running when the person's send paused the turn: no result yet.
    slot.append("tool", "🔧 Shell", meta={"input": CUT_STEP})


async def _pause(env) -> list[dict[str, str]]:
    state, slot, request, *_ = env
    receipt = json.loads((await rc.accept(request, slot, "How is it going?", None)).text)
    assert receipt["responsive"] == "cancel_requested"
    recovery = rc.turn_state(slot).recovery
    slot.task.cancel()
    tools = [row for row in recovery if row["role"] == "tool"]
    unfinished = [row for row in tools if row["status"] == "unfinished"]
    assert unfinished, (
        f"the reference lists {len(tools)} tool steps, all finished; "
        f"the step the pause cut ({CUT_STEP!r}) is missing"
    )
    assert unfinished[-1]["input"] == CUT_STEP and tools[-1] is unfinished[-1]
    assert sum(len(v) for row in recovery for v in row.values()) <= (
        rc.RECOVERY_CHARS + LABEL_SLACK
    )
    assert len(recovery) <= rc.RECOVERY_ROWS
    assert '"status": "unfinished"' in rc.prompt_context(recovery)
    return recovery


@pytest.mark.asyncio
@pytest.mark.parametrize("finished_steps", [3, 8, 20, 40])
async def test_the_pause_reference_keeps_the_step_the_pause_cut(env, finished_steps):
    slot = env[1]
    _busy(slot, OPENER)
    _finished_steps(slot, finished_steps)
    _cut_step(slot)
    recovery = await _pause(env)
    assert recovery[0] == {"role": "user", "content": OPENER}


@pytest.mark.asyncio
async def test_a_long_opener_does_not_push_the_cut_step_out(env):
    slot = env[1]
    opener = "Apply this runbook:\n" + "step " * rc.RECOVERY_CHARS
    _busy(slot, opener)
    _finished_steps(slot, 3)
    _cut_step(slot)
    recovery = await _pause(env)
    assert recovery[0]["role"] == "user" and opener.startswith(recovery[0]["content"])
    assert len(recovery[0]["content"]) >= rc.RECOVERY_CHARS // 2 - len("user")


@pytest.mark.asyncio
async def test_every_field_of_a_tool_step_counts_against_the_bound(env):
    slot = env[1]
    _busy(slot, OPENER)
    slot.append(
        "tool",
        "🔧 Shell",
        meta={
            "input": "i" * rc.TOOL_INPUT_CHARS,
            "output": "o" * rc.TOOL_OUTPUT_CHARS,
        },
    )
    slot.append("assistant", "a" * (rc.RECOVERY_CHARS - rc.TOOL_INPUT_CHARS))
    _cut_step(slot)
    recovery = await _pause(env)
    assert recovery[0] == {"role": "user", "content": OPENER}
