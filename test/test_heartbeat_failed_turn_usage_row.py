"""A heartbeat task whose turn raises writes its per-turn usage row.

``_heartbeat_task`` writes the row through ``_persist_turn_row`` when the turn
returns and when the bounded turn times out. A turn the backend billed and then
failed (an ``Exception`` out of ``stream_and_collect``) spent real credits too,
so the generic raise arm writes the row before the exception propagates. A raise
before the turn began and a run cancel write none.

The first group records the helper's calls; the last group runs the real helper
with the record writer recorded, the way ``test_workflow_pool_usage_row`` does.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from test_heartbeat_task_timeout import _capture_task, _make_orchestrator

import kiro_crew.dashboard.handlers.usage as usage_mod
import kiro_crew.slack.gateway as gw_mod
from kiro_crew.acp.types import TurnUsage
from kiro_crew.llm_helpers_parts.turn_usage import _TURN_BILLED_ATTR

pytestmark = pytest.mark.asyncio

_BILLED = 7.25


class _Failure(Exception):
    """The turn's own failure, told apart from any other by identity."""


@pytest.fixture
def helper_calls(_floor_monkeypatch):
    """Record every call to the per-turn row helper; write nothing."""
    calls: list[dict] = []

    async def fake_row(client, session_key, **kwargs):
        calls.append({"session_key": session_key, **kwargs})

    _floor_monkeypatch.setattr(gw_mod, "_persist_turn_row", fake_row, raising=False)
    return calls


@pytest.fixture
def captured_rows(_floor_monkeypatch):
    """Every record handed to the shard writer, with no disk write."""
    rows: list[dict] = []
    _floor_monkeypatch.setattr(
        usage_mod, "_write_token_record", lambda record, now: rows.append(record)
    )
    return rows


def _turn_that_raises(_floor_monkeypatch, exc: BaseException) -> None:
    async def boom(*_a, **_k):
        raise exc

    _floor_monkeypatch.setattr(gw_mod, "stream_and_collect", boom)


class _Provider:
    """A bare provider: no context or agent accessors, so the row falls back."""

    def __init__(self, billed: float | None = None) -> None:
        self.billed = billed


def _bill(provider: _Provider) -> None:
    """What ``stream_and_collect``'s ``finally`` leaves on the provider for the turn."""
    setattr(provider, _TURN_BILLED_ATTR, (None, TurnUsage(credits=_BILLED)))


async def _on_task(provider: _Provider | None = None):
    orch, sessions = _make_orchestrator()
    if provider is not None:
        sessions.get_or_create = AsyncMock(return_value=(provider, False, False))
    return orch, sessions, await _capture_task(orch)


# ── Paths that keep main's outcome ──


async def test_a_turn_that_returns_writes_one_row(helper_calls, _floor_monkeypatch):
    async def done(*_a, **_k):
        return "all done"

    _floor_monkeypatch.setattr(gw_mod, "stream_and_collect", done)
    _orch, _sessions, on_task = await _on_task()

    await on_task("do a thing", "")

    assert [(c["surface"], c["trigger"]) for c in helper_calls] == [("heartbeat", "heartbeat")]


async def test_a_turn_that_times_out_writes_one_row_and_returns(helper_calls, _floor_monkeypatch):
    _turn_that_raises(_floor_monkeypatch, asyncio.TimeoutError())
    _orch, sessions, on_task = await _on_task()

    result = await on_task("do a thing", "")

    assert "timed out" in result.lower()
    sessions.reset.assert_awaited_once()
    assert [(c["surface"], c["trigger"]) for c in helper_calls] == [("heartbeat", "heartbeat")]


@pytest.mark.parametrize("stage", ["session", "mcp-wait", "prompt-build"])
async def test_a_raise_before_the_turn_began_writes_no_row(helper_calls, _floor_monkeypatch, stage):
    orch, sessions = _make_orchestrator()
    failure = _Failure(stage)
    if stage == "session":
        sessions.get_or_create = AsyncMock(side_effect=failure)
    elif stage == "mcp-wait":
        _floor_monkeypatch.setattr(gw_mod, "wait_for_declared_mcp", AsyncMock(side_effect=failure))
    else:
        orch.ctx_builder.build_message.side_effect = failure
    on_task = await _capture_task(orch)

    with pytest.raises(_Failure) as raised:
        await on_task("do a thing", "")

    assert raised.value is failure
    assert helper_calls == []
    assert sessions.release.call_count == (0 if stage == "session" else 1)


async def test_a_run_cancel_writes_no_row(helper_calls, _floor_monkeypatch):
    _turn_that_raises(_floor_monkeypatch, asyncio.CancelledError())
    _orch, _sessions, on_task = await _on_task()

    with pytest.raises(asyncio.CancelledError):
        await on_task("do a thing", "")

    assert helper_calls == []


# ── The raise arm ──


@pytest.mark.parametrize(
    "exc",
    [RuntimeError("turn stopped: stale_recover"), ConnectionError("backend went away")],
    ids=["runtime-error", "connection-error"],
)
async def test_a_turn_that_raises_writes_one_row_and_the_exception_propagates(
    helper_calls, _floor_monkeypatch, exc
):
    _turn_that_raises(_floor_monkeypatch, exc)
    _orch, sessions, on_task = await _on_task()

    with pytest.raises(type(exc)) as raised:
        await on_task("do a thing", "")

    assert raised.value is exc
    assert len(helper_calls) == 1
    assert helper_calls[0]["surface"] == "heartbeat"
    assert helper_calls[0]["trigger"] == "heartbeat"
    assert helper_calls[0]["session_key"] == gw_mod.HEARTBEAT_KEY
    sessions.release.assert_called_once()


async def test_a_raise_after_the_turn_returned_writes_one_row(helper_calls, _floor_monkeypatch):
    """The turn returned, then a step before the success row raised: one row, from the arm."""

    async def done(*_a, **_k):
        return "all done"

    failure = _Failure("annotate")

    def annotate(*_a, **_k):
        raise failure

    _floor_monkeypatch.setattr(gw_mod, "stream_and_collect", done)
    _floor_monkeypatch.setattr(gw_mod, "_annotate_model_fallback", annotate)
    _orch, _sessions, on_task = await _on_task()

    with pytest.raises(_Failure) as raised:
        await on_task("do a thing", "")

    assert raised.value is failure
    assert [(c["surface"], c["trigger"]) for c in helper_calls] == [("heartbeat", "heartbeat")]


# ── The real helper, the record writer recorded ──


async def test_a_billed_turn_that_raised_reaches_the_usage_row_once(
    captured_rows, _floor_monkeypatch
):
    provider = _Provider()
    failure = _Failure("backend never finished the prompt")

    async def billed_then_fails(client, *_a, **_k):
        _bill(client)
        raise failure

    _floor_monkeypatch.setattr(gw_mod, "stream_and_collect", billed_then_fails)
    _orch, _sessions, on_task = await _on_task(provider)

    with pytest.raises(_Failure) as raised:
        await on_task("do a thing", "")

    assert raised.value is failure
    assert [(r["surface"], r["credits"]) for r in captured_rows] == [("heartbeat", _BILLED)]
    assert not hasattr(provider, _TURN_BILLED_ATTR)


async def test_a_failure_with_no_billed_usage_writes_a_zero_credit_row(
    captured_rows, _floor_monkeypatch
):
    _turn_that_raises(_floor_monkeypatch, _Failure("failed before any billing"))
    _orch, _sessions, on_task = await _on_task(_Provider())

    with pytest.raises(_Failure):
        await on_task("do a thing", "")

    assert [(r["surface"], r["credits"]) for r in captured_rows] == [("heartbeat", 0)]


async def test_a_billed_turn_that_timed_out_writes_the_same_one_row(
    captured_rows, _floor_monkeypatch
):
    provider = _Provider()

    async def billed_then_times_out(client, *_a, **_k):
        _bill(client)
        raise asyncio.TimeoutError

    _floor_monkeypatch.setattr(gw_mod, "stream_and_collect", billed_then_times_out)
    _orch, _sessions, on_task = await _on_task(provider)

    await on_task("do a thing", "")

    assert [(r["surface"], r["credits"]) for r in captured_rows] == [("heartbeat", _BILLED)]
