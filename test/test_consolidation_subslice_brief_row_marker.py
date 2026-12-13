"""An over-budget head behind a warm task brief row is consolidated once.

A return-triggered warm task brief writes ``assistant`` rows whose
``meta.kind`` is a ``warm_task_brief_*`` kind. ``_prompt_rows`` and
``_consolidation_chunk`` treat them as unrendered, so they ride in the chunk
prefix beside the head the way a display-only ``notice`` does. When the head
alone exceeds the prompt budget, the sub-slice path must keep those rows in the
chunk, so the final slice moves the marker past the head. Dropping one lands
the marker ON the head with the sub-offset cleared, and the next passes slice
and bill the whole head again, writing every slice's history entry once more
for each brief row before it.

The test counts billed model calls and history entries for one head of three
budgets, with and without unrendered rows around it: they must cost no extra
call.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import history as history_mod
from kiro_crew.history import (
    _CONSOLIDATION_PROMPT_BUDGET_CHARS,
    ConversationLog,
    HistoryConsolidator,
)
from kiro_crew.warm_task_brief_contract import (
    WARM_TASK_BRIEF_CLAIM_KIND,
    WARM_TASK_BRIEF_PREPARING_KIND,
    WARM_TASK_BRIEF_RESULT_KIND,
)

HEAD = "y" * (_CONSOLIDATION_PROMPT_BUDGET_CHARS * 3)

_CLAIM = ("notice", "", WARM_TASK_BRIEF_CLAIM_KIND)
_PREPARING = ("assistant", "Getting your brief ready.", WARM_TASK_BRIEF_PREPARING_KIND)
_RESULT = ("assistant", "Welcome back: two tasks are still running.", WARM_TASK_BRIEF_RESULT_KIND)
_HEAD = ("user", HEAD, None)


async def _drain(tmp_path, key: str, rows) -> tuple[int, int, int]:
    """(billed calls, history entries, final marker) for one drained session."""
    log = ConversationLog(base_dir=tmp_path / key.replace(":", "_"))
    log.init()
    with history_mod.allow_on_loop_persist():
        for role, content, kind in rows:
            extra = {"kind": kind} if kind else None
            log.append(key, role, content, extra_meta=extra)
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    c = HistoryConsolidator(
        log=log, memory=memory, migrated=True, history_idle_secs=0, sessions=None
    )
    calls = 0

    async def _ok(prompt, *, memory_store="", session_key=""):  # noqa: ANN001
        nonlocal calls
        calls += 1
        return {"history_entry": f"slice {calls}"}

    passes = 0
    with patch.object(c, "_call_llm", AsyncMock(side_effect=_ok)):
        while log.unconsolidated_count(key) and passes < 20:
            await asyncio.to_thread(log.update_metadata, key, {"consolidation_retry_at": 0.0})
            await c._consolidate(key, include_history=True)
            passes += 1
    assert log.unconsolidated_count(key) == 0
    marker = log.get_metadata(key).get("last_consolidated")
    return calls, memory.append_history.call_count, marker


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rows",
    [
        pytest.param([_RESULT, _HEAD], id="brief-result"),
        pytest.param([_CLAIM, _RESULT, _HEAD], id="claim-notice-and-result"),
        pytest.param([_PREPARING, _RESULT, _HEAD], id="older-opener-and-result"),
        # A control: a brief row after the head is billed nothing, whether
        # it rides in the head's chunk or opens the next span.
        pytest.param([_HEAD, _RESULT], id="brief-after-head-control"),
    ],
)
async def test_unrendered_rows_around_an_over_budget_head_cost_no_extra_pass(
    tmp_path, rows
) -> None:
    plain_calls, plain_entries, plain_marker = await _drain(
        tmp_path, "dashboard:chat-plain", [_HEAD]
    )
    assert plain_marker == 1
    assert plain_calls > 1, "fixture no longer exercises the sub-slice path"
    calls, entries, marker = await _drain(tmp_path, "dashboard:chat-brief", rows)
    assert marker == len(rows)
    assert calls == plain_calls, (
        f"the head was billed {calls} times beside brief rows and {plain_calls} "
        "times without them; every slice should be billed once"
    )
    assert (
        entries == plain_entries
    ), f"{entries} history entries beside brief rows, {plain_entries} without them"
