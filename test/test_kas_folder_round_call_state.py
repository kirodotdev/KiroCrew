"""KAS's folder round, read as a listing, leaves what consumers keep about its call alone.

The folder round names the command's folder, not the command (``AcpEvent.folder_round``).
A consumer that keeps a call's input or in-flight state from its permission request
keeps the command's, and the interactive CLI asks about the listing as it asks about
any listing rather than refusing it as unclassified.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_kas_folder_round import _COMMAND, _folder_round, _turn

from kiro_crew.acp.types import AcpEvent
from kiro_crew.cli_chat import _unverifiable_shell
from kiro_crew.hook_output import keep_post_tool_input
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager.card_tool_results import CardCalls
from kiro_crew.trust_patterns import approval_command


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


async def _command_and_listing(project: Path) -> tuple[AcpEvent, AcpEvent]:
    asked, _ = await _turn(
        project, {"command": _COMMAND, "cwd": str(project)}, _folder_round(".", str(project))
    )
    command, listing = asked
    assert command.is_shell and listing.folder_round and not listing.is_shell
    return command, listing


@pytest.mark.asyncio
async def test_the_post_tool_input_stays_the_command(project):
    command, listing = await _command_and_listing(project)
    inputs: dict[str, Any] = {}
    keep_post_tool_input(inputs, command, permission_request=True)
    kept = dict(inputs)
    keep_post_tool_input(inputs, AcpProvider._to_llm_event(listing), permission_request=True)
    assert inputs == kept and _COMMAND in str(inputs[command.tool_call_id])


@pytest.mark.asyncio
async def test_a_sub_agent_still_judges_the_command_in_flight(project):
    command, listing = await _command_and_listing(project)
    info = SubagentInfo(id="a1b2c3d4", task="t", agent="")
    SubagentManager._note_tool_dispatch(info, command, backend="kas")
    SubagentManager._note_tool_dispatch(info, listing, backend="kas")
    tool = info._inflight_tool
    assert tool is not None and tool.is_shell


@pytest.mark.asyncio
async def test_a_sub_agent_card_row_keeps_the_command(project):
    command, listing = await _command_and_listing(project)
    card = CardCalls(SimpleNamespace())
    card._titles._on = True
    card.note_call(command)
    titles = dict(card._titles._title_digests)
    card.note_call(listing)
    assert _COMMAND in card._results._calls[command.tool_call_id].input
    assert card._titles._title_digests == titles and titles


@pytest.mark.asyncio
async def test_the_cli_does_not_refuse_the_listing_as_unclassified(project):
    command, listing = await _command_and_listing(project)
    assert _unverifiable_shell(AcpProvider._to_llm_event(listing)) is False


@pytest.mark.asyncio
async def test_no_path_grant_binds_to_the_listing(project):
    """Its card saves no grant on the folder, and no saved grant answers it."""
    command, listing = await _command_and_listing(project)
    shown = AcpProvider._to_llm_event(listing)
    assert shown.path_scope_trusted is False
    key = approval_command(
        shown.tool_input,
        is_shell=shown.is_shell,
        tool_name=shown.tool_name,
        mcp_server_name=shown.mcp_server_name,
        raw_tool_params=shown.raw_tool_params,
        path_scope_trusted=shown.path_scope_trusted,
    )
    assert key == ""


@pytest.mark.asyncio
async def test_the_dashboard_draws_the_listing_as_a_done_row_of_its_own(project):
    """A result or patch keyed on the call id reaches the command's row, not the listing's."""
    from kiro_crew.dashboard.chat_turn.tool_rows import _tool_meta
    from kiro_crew.dashboard.chat_utils import _broadcast_auto_tool, folder_round_row_id

    command, listing = await _command_and_listing(project)
    shown = AcpProvider._to_llm_event(listing)
    own = folder_round_row_id(command.tool_call_id)
    meta = _tool_meta(shown)
    assert meta is not None and meta["tool_call_id"] == own and meta["done"] is True
    assert "path" in meta["input"]
    assert (_tool_meta(command) or {})["tool_call_id"] == command.tool_call_id
    sent: list[tuple[str, dict[str, Any]]] = []
    state = SimpleNamespace(broadcast_ws=lambda kind, data: sent.append((kind, data)))
    slot = SimpleNamespace(key="s")
    _broadcast_auto_tool(state, slot, shown)
    assert [(kind, data["tool_call_id"]) for kind, data in sent] == [
        ("tool_call", own),
        ("tool_result", own),
    ]
    assert sent[1][1]["final"] is True
    sent.clear()
    _broadcast_auto_tool(state, slot, command)
    assert [(kind, data["tool_call_id"]) for kind, data in sent] == [
        ("tool_call", command.tool_call_id)
    ]


@pytest.mark.asyncio
async def test_post_tool_hooks_still_meet_the_command(project):
    """The call's PostToolUse identity stays the command's after its folder round."""
    from kiro_crew.acp_backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.agent_sdk.spec_hooks import post_tool_identity

    command, listing = await _command_and_listing(project)
    client = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_KAS), cwd=str(project))
    first = post_tool_identity(client, command, is_shell=False)
    assert first is not None and first.requested
    after = post_tool_identity(
        client, AcpProvider._to_llm_event(listing), is_shell=False, earlier=first
    )
    assert after == first
