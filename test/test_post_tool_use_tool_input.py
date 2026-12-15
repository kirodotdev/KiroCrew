"""A ``PostToolUse`` hook gets the call's ``tool_input``, as its ``PreToolUse`` got it.

Each turn loop keeps, per tool call id, the input ``hooks.hook_tool_input`` builds from
the call's ``tool_call`` frame, replaced by its permission request
(``hook_output.keep_post_tool_input``), and hands it to the call's PostToolUse: so the
post is masked as the pre is and shows no more, and a call that raised no PreToolUse
(one a KAS agent ran on its own) still gets what one would have got.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from dashboard_approval_helpers import _async_iter, _complete_event, _make_slot, _make_state
from redaction_structured_cases import github_classic

from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import chat_runner
from kiro_crew.hooks import HOOK_EVENT_POST_TOOL_USE, HOOK_EVENT_PRE_TOOL_USE, hook_tool_input
from kiro_crew.providers.base import (
    EVENT_PERMISSION_REQUEST,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    LLMEvent,
)

_SECRET = github_classic(seed=41)
# What the engine asks to run: a write whose content holds a credential.
_PARAMS = {"path": "notes.txt", "content": f"token {_SECRET}"}


def _frame(params: dict) -> LLMEvent:
    return LLMEvent(
        kind=EVENT_TOOL_CALL,
        tool_call_id="tc-1",
        title="Editing file",
        tool_kind="edit",
        raw_tool_params=params,
        tool_input=json.dumps(params, indent=2),
    )


def _request(params: dict, **named: object) -> LLMEvent:
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        tool_call_id="tc-1",
        title="Editing file",
        tool_kind="edit",
        request_id="req-1",
        raw_tool_params=params,
        raw_params_trusted=True,
        tool_input=json.dumps(params, indent=2),
        is_shell=False,
        shell_classified=True,
        **named,
    )


def _result() -> LLMEvent:
    return LLMEvent(kind=EVENT_TOOL_RESULT, tool_call_id="tc-1", tool_output="ok", tool_final=True)


async def _dashboard_fires(tmp_path, events: list[LLMEvent], *, kas: bool) -> list:
    """Every hook fire of one dashboard turn streaming *events*, on a trusted slot."""
    state, client = _make_state(tmp_path)
    slot = _make_slot(trust=True)
    client.context_usage_pct = MagicMock(return_value=0.0)
    client._client = client
    client.last_prompt_stats = None
    if kas:
        client.capabilities = capabilities_for(ACP_BACKEND_KAS)
    calls = {"n": 0}

    def _stream(*_a, **_kw):
        calls["n"] += 1
        return _async_iter([*events, _complete_event()] if calls["n"] == 1 else [_complete_event()])

    client.stream = MagicMock(side_effect=_stream)
    with patch("kiro_crew.dashboard.chat.sel"):
        await chat_runner._run_chat(state, slot, "write it")
        if slot.task:
            await slot.task
    return state._hook_store.fire.call_args_list


def _fired(calls: list, event: str) -> list[dict]:
    return [c.kwargs for c in calls if c.args and c.args[0] == event]


@pytest.mark.asyncio
async def test_a_dashboard_post_gets_the_input_its_permission_requests_pre_got(tmp_path):
    # The frame streams the call before its params are known; the request carries them.
    calls = await _dashboard_fires(tmp_path, [_frame({}), _request(_PARAMS), _result()], kas=False)
    [post] = _fired(calls, HOOK_EVENT_POST_TOOL_USE)
    pre = _fired(calls, HOOK_EVENT_PRE_TOOL_USE)
    assert pre[-1]["tool_input"] == hook_tool_input(_PARAMS, None)
    assert post.get("tool_input") == pre[-1]["tool_input"]
    assert post["tool_input"]["path"] == "notes.txt"
    assert _SECRET not in json.dumps(post["tool_input"])


@pytest.mark.asyncio
async def test_a_kas_deferred_mcp_calls_post_gets_the_arguments_its_pre_got(tmp_path):
    # KAS runs a Tool Search tool through its tool_call meta-tool; only the request names it.
    raw = {"tool_id": "probe-a::probe_a_echo", "arguments": {"text": "one"}}
    request = _request(
        raw, tool_name="probe_a_echo", mcp_server_name="probe-a", mcp_identity_trusted=True
    )
    calls = await _dashboard_fires(tmp_path, [_frame(raw), request, _result()], kas=True)
    [pre] = _fired(calls, HOOK_EVENT_PRE_TOOL_USE)
    [post] = _fired(calls, HOOK_EVENT_POST_TOOL_USE)
    assert pre["tool_input"] == {"text": "one"}
    assert post.get("tool_input") == pre["tool_input"]


@pytest.mark.asyncio
async def test_a_kas_call_with_no_pre_tool_use_posts_the_input_one_would_get(tmp_path):
    # On KAS a call no PreToolUse hook covers raises no request and no informational fire.
    calls = await _dashboard_fires(tmp_path, [_frame(_PARAMS), _result()], kas=True)
    assert _fired(calls, HOOK_EVENT_PRE_TOOL_USE) == []
    [post] = _fired(calls, HOOK_EVENT_POST_TOOL_USE)
    assert post.get("tool_input") == hook_tool_input(_PARAMS, None)
    assert _SECRET not in json.dumps(post["tool_input"])


def test_a_channel_post_gets_the_input_its_permission_requests_pre_got(monkeypatch):
    from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
    from kiro_crew.messaging import tool_hooks

    store = SimpleNamespace(fire=AsyncMock(return_value=[]))
    monkeypatch.setattr(tool_hooks, "observer_store", lambda _turn, _spec: store)
    monkeypatch.setattr(tool_hooks, "get_global_hook_store", lambda: store)
    hooks = tool_hooks.ChannelTurnHooks(
        SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_KAS), session_id="s"),
        SimpleNamespace(session_key="slack:t", store_hooks=True),
        TurnSpecHooks([], None, False, True),
    )

    async def _turn() -> None:
        await hooks.on_tool_call(_frame({}))
        assert await hooks.pre_tool_refusal(_request(_PARAMS)) is None
        await hooks.on_tool_result(_result())

    asyncio.run(_turn())
    fires = [(c.args[0], c.kwargs) for c in store.fire.await_args_list]
    [pre] = [kw for ev, kw in fires if ev == HOOK_EVENT_PRE_TOOL_USE]
    [post] = [kw for ev, kw in fires if ev == HOOK_EVENT_POST_TOOL_USE]
    assert pre["tool_input"] == hook_tool_input(_PARAMS, None)
    assert post.get("tool_input") == pre["tool_input"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
async def test_a_sub_agent_post_gets_the_input_of_the_call_it_ran(monkeypatch):
    from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions

    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.subagent import SubagentInfo, SubagentManager

    async def _stream(*_a, **_kw):  # type: ignore[no-untyped-def]
        yield _frame(_PARAMS)
        yield _result()

    sessions = _mock_sessions()
    provider = AsyncMock()
    provider.context_usage_pct = lambda: 0.0
    provider.stream = MagicMock(side_effect=lambda *a, **kw: _stream())
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    manager = SubagentManager(sessions=sessions, ctx_builder=_mock_ctx_builder_auto_spawn())
    manager.hook_store = MagicMock()
    manager.hook_store.fire = AsyncMock()
    info = SubagentInfo(
        execution_context=execution_for_store(""),
        id="t03",
        task="test",
        parent_session_key="dashboard:p",
    )
    manager._log_spawned(info)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        await manager._run_inner(info, "subagent:t03")

    [post] = [
        c.kwargs
        for c in manager.hook_store.fire.await_args_list
        if c.args[0] == HOOK_EVENT_POST_TOOL_USE
    ]
    assert post.get("tool_input") == hook_tool_input(_PARAMS, None)
    assert _SECRET not in json.dumps(post["tool_input"])


@pytest.mark.asyncio
async def test_each_acp_layer_post_gets_the_input_its_pre_fire_got(monkeypatch):
    import kiro_crew.acp.client as acp_client
    from kiro_crew.acp.client import AcpClient

    store = SimpleNamespace(fire=AsyncMock(return_value=[]))
    monkeypatch.setattr(acp_client, "get_global_hook_store", lambda: store)
    client = AcpClient(session_key="sk", agent="pool-worker", audit_source="subagent")
    await client._maybe_fire_pre_tool_hooks(_frame(_PARAMS))
    # The layer fires once per result update, and a call can send two.
    await client._maybe_fire_post_tool_hooks(_result())
    await client._maybe_fire_post_tool_hooks(_result())
    fires = [(c.args[0], c.kwargs) for c in store.fire.await_args_list]
    [pre] = [kw for ev, kw in fires if ev == HOOK_EVENT_PRE_TOOL_USE]
    posts = [kw for ev, kw in fires if ev == HOOK_EVENT_POST_TOOL_USE]
    assert [p.get("tool_input") for p in posts] == [pre["tool_input"]] * 2
    assert pre["tool_input"] == hook_tool_input(_PARAMS, None)
