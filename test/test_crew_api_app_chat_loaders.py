"""In an app's chat, KAS's own loaders run without a card and the tool they reach asks.

A turn in a chat ``crew_api_app_chats`` opened for a local grant runs on the batch
``acp.kas_grant_batch`` holds to asking. KAS gives the session its loaders itself
(``load_resource``, ``tool_load``, ``tool_call``); they load a deferred tool's schema
or route one call to it, and raise no permission request of their own. The tool
``tool_call`` runs is the one that asks, and in the app's chat that ask reaches the
owner's card through the real decision in ``chat_turn.tool_approval``, even when the
hook gate would auto-approve it.

The turn harness is ``test_crew_api_app_turn.py``'s; the projection is
``test_crew_api_grant_engine.py``'s.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _complete, _runner_state, _set_stream, _settle, _slot
from test_app_session_bot_identity import PRIVATE_BOT, _add_bots

from kiro_crew.acp import kas_grant_batch
from kiro_crew.acp.kas_agents import to_client_custom_agent
from kiro_crew.acp.kas_permissions import META_CAPABILITY_EXPANSION
from kiro_crew.acp.types import (
    EVENT_PERMISSION_REQUEST,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    AcpEvent,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.tool_search import KAS_ENGINE_LOADER_TOOLS, kas_engine_loader_survives
from kiro_crew.apps import agent_launch
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import crew_api_grant_engine as engine
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.crew_api_app_chats import KEY_PREFIX
from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX
from kiro_crew.hooks import TOOL_AUTO_APPROVE, ToolHookResult

CLAIM = f"{LOCAL_GRANT_APP_PREFIX}grt_0123456789abcdef"
AGENT = "kirocrew-mate-conductor"
SERVER, TOOL = "probe-a", "probe_a_echo"
#: The real tool's id in KAS's deferred catalogue.
TOOL_ID = f"{SERVER}::{TOOL}"
#: A Bot's spec that pre-approves the server the deferred tool is on.
SPEC = {
    "name": AGENT,
    "description": "The agent a Bot chats on.",
    "tools": [f"@{SERVER}", "fs_read"],
    "allowedTools": [f"@{SERVER}/{TOOL}", "fs_read"],
    "mcpServers": {SERVER: {"command": "unused-test-mcp"}},
}


def _loader(tool: str, tc: str, raw: dict[str, Any]) -> list[AcpEvent]:
    """One loader call as KAS streams it: its row and its result, no permission request."""
    return [
        AcpEvent(
            kind=EVENT_TOOL_CALL,
            title=tool,
            tool_call_id=tc,
            tool_kind="other",
            tool_name=tool,
            tool_input=json.dumps(raw),
        ),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id=tc,
            tool_output="loaded",
            tool_final=True,
            tool_kind="other",
            tool_name=tool,
        ),
    ]


def _turn_events() -> list[AcpEvent]:
    """A turn that loads the deferred tool with each loader, then runs it through ``tool_call``.

    The ask KAS raises for the ``tool_call`` is titled with the real tool and carries its
    verified MCP identity, as ``fixtures/acp_frames/kas/mcp-live-apply-live.jsonl`` shows.
    """
    params = {"text": "one"}
    return [
        *_loader("load_resource", "tc-load-resource", {"id": TOOL_ID}),
        *_loader("tool_load", "tc-tool-load", {"tool_ids": [TOOL_ID]}),
        AcpEvent(
            kind=EVENT_TOOL_CALL,
            title=f"@{SERVER}/{TOOL}",
            wire_title=f"@{SERVER}/{TOOL}",
            tool_call_id="tc-tool-call",
            tool_kind="other",
            tool_name=TOOL,
            mcp_server_name=SERVER,
            tool_input=json.dumps({"tool_id": TOOL_ID, "arguments": params}),
        ),
        AcpEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title=f"Running: @{SERVER}/{TOOL}",
            tool_kind="other",
            tool_input=json.dumps(params),
            request_id="req-tool-call",
            tool_call_id="tc-tool-call",
            is_shell=False,
            tool_name=TOOL,
            mcp_server_name=SERVER,
            raw_tool_params=params,
            raw_params_trusted=True,
            mcp_identity_trusted=True,
        ),
        _complete(),
    ]


def _builder() -> MagicMock:
    """A context builder whose hook gate auto-approves the call: the operator's own list
    names the tool. Only the turn's own rules may then keep it from running unasked."""
    builder = MagicMock()
    builder.hooks.on_tool_call.return_value = ToolHookResult(action=TOOL_AUTO_APPROVE)
    builder.hooks._config = MagicMock(confirm_tools=[], confirm_tools_unknown=False)
    builder.build_message.return_value = ("hello", None)
    return builder


@contextmanager
def app_chat_session() -> Iterator[None]:
    """An app chat's turn runs on a KAS session: which engine and the engine's rule files
    are test_crew_api_grant_engine's. The session's batch is the real one, held by
    :func:`app_chat`, and the session registered under the key is the one sent it."""
    with (
        patch.object(
            agent_launch, "app_agent_turn_backend", new=AsyncMock(return_value=ACP_BACKEND_KAS)
        ),
        patch.object(engine, "engine_refusal", return_value=""),
        patch.object(engine, "rule_file_refusal", return_value=""),
        patch.object(chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=None)),
    ):
        yield


async def _run(tmp_path, slot) -> Any:
    state, client = _runner_state(tmp_path, context_builder=_builder())
    _set_stream(client, _turn_events())
    with ExitStack() as stack:
        if slot._app:
            state.sessions.get_provider.return_value = client
            stack.enter_context(app_chat_session())
        stack.enter_context(patch.object(chat_runner, "sel", return_value=MagicMock()))
        stack.enter_context(
            patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0)
        )
        stack.enter_context(
            patch.object(chat_runner, "_name_grant_refusal_for", new=AsyncMock(return_value=None))
        )
        slot._empty_response_retries = 2
        await chat_runner._run_chat(state, slot, "use the probe tool")
        await _settle(slot)
    return client


def _cards(slot) -> list[dict[str, Any]]:
    return [m for m in slot.messages if m.get("role") == "permission"]


@pytest.fixture
def app_chat(monkeypatch) -> Any:
    """An app's chat on a Bot its active grant may run, its session held to asking by KAS."""
    store = MagicMock(spec=["bots_a_turn_may_run", "works_now", "active_now"])
    store.bots_a_turn_may_run.return_value = [PRIVATE_BOT]
    store.works_now.return_value = store.active_now.return_value = True
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    _add_bots(monkeypatch)
    slot = _slot(f"{KEY_PREFIX}0123456789ab")
    slot.agent = PRIVATE_BOT
    slot._app = CLAIM
    key = effective_session_key(slot)
    engine.bind_grant_session(key)
    entry = to_client_custom_agent(AGENT, SPEC, "prompt", session_key=key, crew_panel=True)
    yield slot, kas_grant_batch.batch_for_session([entry], AGENT, key)
    engine.unbind_grant_session(key)


def test_the_app_chats_batch_asks_on_every_capability_and_keeps_kas_s_loaders(app_chat) -> None:
    _, batch = app_chat
    (entry,) = batch
    rules = entry["permissions"]["rules"]
    assert not [r for r in rules if r.get("effect") == "allow"]
    asks = {r["capability"] for r in rules if r["effect"] == "ask" and not r.get("match")}
    assert asks == set(META_CAPABILITY_EXPANSION["all"])
    assert kas_grant_batch.allowing_entries(batch) == []
    # The loaders are KAS's own: nothing in the batch takes them away.
    assert kas_engine_loader_survives(entry.get("excludedTools"))
    assert not set(KAS_ENGINE_LOADER_TOOLS) & set(entry.get("excludedTools") or ())


@pytest.mark.asyncio
async def test_in_an_app_chat_the_loaders_raise_no_card_and_the_tool_they_call_does(
    tmp_path, app_chat
) -> None:
    slot, _batch = app_chat
    client = await _run(tmp_path, slot)

    cards = _cards(slot)
    assert len(cards) == 1, cards
    shown = json.dumps(cards[0])
    assert TOOL in shown
    for loader in ("load_resource", "tool_load"):
        assert loader not in shown
    client.approve_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_same_turn_in_the_owners_own_chat_runs_the_tool_with_no_card(tmp_path) -> None:
    """The control: without it the test above would pass for any reason."""
    slot = _slot()

    client = await _run(tmp_path, slot)

    assert _cards(slot) == []
    client.approve_tool.assert_awaited_once()
    assert client.approve_tool.await_args.args[0] == "req-tool-call"
