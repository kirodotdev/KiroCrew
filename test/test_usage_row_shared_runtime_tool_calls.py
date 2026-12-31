"""A shared-runtime turn's usage row and "Turn complete" line count each of its calls once.
A call's updates, a repeated id (``acp_frames/antigravity/turn-live-step-error.jsonl``), a
child's call and an ownerless fan-out copy add none; the next turn counts afresh, a reused id
included (``acp_frames/deepseek/tool-call-id-reuse-live.jsonl``)."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import acp_runtime_helpers as helpers
import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401

from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.types import METHOD_SESSION_UPDATE, JsonRpcMessage, TurnUsage
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until


def _call(tcid: str, *, sid: str | None = "sA") -> dict[str, Any]:
    update = {"sessionUpdate": "tool_call", "toolCallId": tcid, "title": "bash", "kind": "execute"}
    params = {"update": update} if sid is None else {"sessionId": sid, "update": update}
    return {"method": METHOD_SESSION_UPDATE, "params": params}


def _progress(tcid: str, status: str) -> dict[str, Any]:
    update = {"sessionUpdate": "tool_call_update", "toolCallId": tcid, "status": status}
    return {"method": METHOD_SESSION_UPDATE, "params": {"sessionId": "sA", "update": update}}


def _updated(tcid: str) -> list[dict[str, Any]]:
    return [_call(tcid), _progress(tcid, "in_progress"), _progress(tcid, "completed")]


async def _drain(events: Any) -> None:
    async for _ev in events:
        pass


async def _run_turns(*turns: list[dict[str, Any]], co_tenants: tuple[str, ...] = ()):
    """One prompt per turn on session ``sA``; the handle and the usage row's count after each."""
    rt, reader, _ = helpers._make_runtime()
    handle = AcpSessionHandle("sA", helpers._register(rt, "sA", *co_tenants)["sA"], rt)
    task = await helpers._start_reader(rt)
    counts: list[int] = []
    try:
        for frames in turns:
            turn = handle.prompt("hi", timeout=FALLBACK_TIMEOUT_SECS)
            driver = asyncio.ensure_future(_drain(turn))
            req_id = (await helpers._await_routed(rt, "sA"))["sA"]
            for frame in frames:
                helpers._feed(reader, frame)
            helpers._feed(reader, {"id": req_id, "result": {"stopReason": "end_turn"}})
            await await_until(driver, what="the driver finishing its turn")
            counts.append(usage_mod.read_tool_calls(handle))
    finally:
        await helpers._stop_reader(task)
    return handle, counts


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("turns", "co_tenants", "counts"),
    [
        *(([[_call(f"tc{i}") for i in range(n)]], (), [n]) for n in (1, 5, 20)),
        ([_updated("tc0") + _updated("tc1")], (), [2]),
        (
            [[_call("call-1"), _progress("call-1", "failed"), _call("call-1"), _call("call-2")]],
            (),
            [2],
        ),
        ([[_call("call_0")], [_call("call_0"), _call("call_1")], []], (), [1, 2, 0]),
        # With a co-tenant a call naming no session may be either's; alone, it is this one's.
        ([[_call("own"), _call("anyone", sid=None)]], ("sB",), [1]),
        ([[_call("own"), _call("mine", sid=None)]], (), [2]),
    ],
    ids=["1-call", "5-calls", "20-calls", "updates", "reopened", "reused", "ownerless", "lone"],
)
async def test_a_shared_runtime_turn_counts_each_own_call_once(turns, co_tenants, counts) -> None:
    handle, seen = await _run_turns(*turns, co_tenants=co_tenants)
    assert seen == counts
    assert len(handle.last_prompt_stats.tool_calls) == counts[-1]


@pytest.mark.asyncio
async def test_the_usage_row_counts_the_turns_tool_calls(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", tmp_path)
    handle, _ = await _run_turns([_call(f"tc{i}") for i in range(4)])
    usage = TurnUsage(input_tokens=10, output_tokens=5)
    await usage_mod.persist_token_record_async(
        "chat-1-1", "auto", usage, provider="acp", model_source=handle, emit_metric=False
    )
    rows = [
        json.loads(line)
        for shard in tmp_path.glob("*.jsonl")
        for line in shard.read_text(encoding="utf-8").splitlines()
    ]
    assert len(rows) == 1
    assert rows[0]["tool_calls"] == 4


@pytest.mark.asyncio
async def test_a_native_childs_call_is_not_the_parents() -> None:
    queue: asyncio.Queue = asyncio.Queue()
    rt = MagicMock(pid=None, acp_backend="", _last_activity=time.monotonic())
    rt.is_alive.return_value = True
    rt.send_notification, rt.send_response = AsyncMock(), AsyncMock()
    rt.send_request = AsyncMock(return_value=1)
    handle = AcpSessionHandle("sA", queue, rt)
    handle._turn_done.clear()
    for frame in (_call("child-call", sid="child-a"), _call("own-call")):
        queue.put_nowait(JsonRpcMessage(method=frame["method"], params=frame["params"]))
    queue.put_nowait(JsonRpcMessage(id=1, result={"stopReason": "end_turn"}))
    await _drain(handle._dispatch_events(1, FALLBACK_TIMEOUT_SECS))
    assert usage_mod.read_tool_calls(handle) == 1
