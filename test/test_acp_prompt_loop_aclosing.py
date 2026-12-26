"""Regression tests for closing _prompt_loop deterministically (#59850)."""

from __future__ import annotations

import ast
import asyncio
from contextlib import aclosing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

_CLIENT_TURN = (
    Path(__file__).resolve().parent.parent / "src" / "kiro_crew" / "acp" / "client_turn.py"
)


def _load_turn_functions():
    """Compile _dispatch_events and _read_prompt_response with minimal stub globals."""
    source = _CLIENT_TURN.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(_CLIENT_TURN))
    wanted = {"_dispatch_events", "_read_prompt_response"}
    nodes = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name in wanted]
    assert {n.name for n in nodes} == wanted
    mod = ast.Module(body=nodes, type_ignores=[])
    ast.fix_missing_locations(mod)

    class _AcpEvent:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class _Stats:
        text_chunks = 0
        refusal = None
        credits = 0.0

        def carry_over(self):
            return self

        def terminal_refusal(self, reason):
            return reason, None

        def to_turn_usage(self):
            return None

    async def _queued_read(_self, action, msg, _req_id):
        return action, msg, []

    ns = {
        "aclosing": aclosing,
        "logger": SimpleNamespace(
            debug=lambda *a, **k: None,
            info=lambda *a, **k: None,
            warning=lambda *a, **k: None,
        ),
        "workflow_steer": SimpleNamespace(start_turn=lambda *_a, **_k: None),
        "claude_steer_runs": lambda _self: SimpleNamespace(start_turn=lambda *_a: None),
        "raw_sdk_tasks": SimpleNamespace(
            begin_draw=lambda _self: False,
            track_turn=lambda _self: None,
            pending_events=lambda _self: [],
        ),
        "MAX_ACTIVE_TOOL_CALLS": 100,
        "claude_queued_steer": SimpleNamespace(read=_queued_read),
        "pi_steer_turn": SimpleNamespace(
            raise_model_error=lambda *a: None,
            raise_prompt_error=lambda *a: None,
            model_error=lambda *a: None,
        ),
        "AcpEvent": _AcpEvent,
        "EVENT_COMPLETE": "complete",
        "EVENT_TEXT_CHUNK": "text_chunk",
        "EVENT_AGENT_SWITCHED": "agent_switched",
        "EVENT_STEER_CONSUMED": "steer_consumed",
        "STOP_REASON_END_TURN": "end_turn",
        "STOP_REASON_CANCELLED": "cancelled",
        "STOP_REASON_COMPACTION_FAILED": "compaction_failed",
        "_AGENT_STARTED_REQUEST_ID": -1,
        "_loggable_request_id": lambda v: v,
        "engine_stop_reason": lambda reason, refused=False: reason,
        "error_is_refusal_terminal": lambda *a: False,
        "add_credits": lambda a, b: a + b,
        "format_command_result": lambda _r: "",
        "_Stats": _Stats,
        "AcpTimeoutError": TimeoutError,
    }
    exec(compile(mod, str(_CLIENT_TURN), "exec"), ns)
    return ns["_dispatch_events"], ns["_read_prompt_response"], _Stats


def _fake_client(stats_cls, held_gens: list, lock: asyncio.Lock, released: asyncio.Event):
    async def _prompt_loop(_req_id, _timeout):
        await lock.acquire()
        try:
            yield (
                "complete",
                SimpleNamespace(method="session/prompt", id=1, result={"stopReason": "end_turn"}),
            )
            # Never reached unless the consumer closes this generator explicitly.
            await asyncio.sleep(3600)
        finally:
            lock.release()
            released.set()

    def _keep_prompt_loop(req_id, timeout):
        gen = _prompt_loop(req_id, timeout)
        # Hold a strong reference so GC/refcounting cannot close the generator for us.
        held_gens.append(gen)
        return gen

    return SimpleNamespace(
        _prompt_loop=_keep_prompt_loop,
        _tool_call_inputs={},
        _tool_call_input_redacted=set(),
        _tool_call_is_shell=set(),
        _tool_call_unclassified=set(),
        _skill_reads=SimpleNamespace(clear=lambda: None),
        _tool_call_mcp_server={},
        _tool_call_tool_name={},
        _tool_call_harness_tool_name={},
        _tool_call_identity_unreadable=set(),
        _tool_call_params={},
        _tool_call_diff_path={},
        _permission_options={},
        cancel_pending_elicitations=AsyncMock(),
        _active_tool_calls=SimpleNamespace(evicted_count=0, clear=lambda: None),
        _observed_tool_calls={},
        _observed_tool_inputs={},
        _sel_settled_tool_calls=set(),
        last_prompt_stats=stats_cls(),
        _reset_native_child_turn=lambda: None,
        _engine_fallback=SimpleNamespace(begin_prompt=lambda _s: None),
        _between_turn_credits=0.0,
        _redact_native_child_events=lambda evts: evts,
        _track_prompt_usage=lambda _r: None,
        _read_new_tool_results=AsyncMock(return_value=[]),
        _settle_harness_compaction=lambda _r: None,
        _settle_codex_compaction=lambda _r: None,
        _release_accepted_steers=lambda *_a: [],
        _turn_done=asyncio.Event(),
        _last_stop_reason="",
        _tool_dispatched=False,
        _stale_eligible=False,
        _stale_idle_secs=0.0,
        _compaction_failed_turn=False,
        flush_native_child_text=lambda: [],
        _steers_held=[],
        _held_steers_unanswered=set(),
        _held_steers_unsent=set(),
        _steering_turn_req=None,
        _draws_background=False,
        _agent_turn_pending=lambda: False,
    )


@pytest.mark.asyncio
async def test_dispatch_events_closes_prompt_loop_on_complete():
    dispatch_events, _, stats_cls = _load_turn_functions()
    held: list = []
    lock = asyncio.Lock()
    released = asyncio.Event()
    client = _fake_client(stats_cls, held, lock, released)

    async with aclosing(dispatch_events(client, 1, 5.0)) as stream:
        events = [event async for event in stream]

    assert events[-1].kind == "complete"
    assert released.is_set(), "_prompt_loop finally did not run before _dispatch_events returned"
    assert not lock.locked()


@pytest.mark.asyncio
async def test_read_prompt_response_closes_prompt_loop_on_complete():
    _, read_prompt_response, stats_cls = _load_turn_functions()
    held: list = []
    lock = asyncio.Lock()
    released = asyncio.Event()
    client = _fake_client(stats_cls, held, lock, released)

    result = await read_prompt_response(client, 1, 5.0)

    assert result == ""
    assert released.is_set(), (
        "_prompt_loop finally did not run before _read_prompt_response returned"
    )
    assert not lock.locked()
