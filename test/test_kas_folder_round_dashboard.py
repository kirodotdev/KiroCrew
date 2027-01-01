"""How a dashboard chat turn decides KAS's folder round once the handle reads it as a listing.

The handle never answers the folder round (``test_kas_folder_round.py``): it hands
the dashboard the listing of the command's folder, built by a real session handle
from the engine's wire shape. The dashboard's own path decides it as any listing:
a read in the project runs with no card, and an organisation's ask, a confirm rule
or a blocking hook still has its say, with one audit row and one count.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from dashboard_approval_helpers import (
    _answer_approval,
    _async_iter,
    _complete_event,
    _drain,
    _make_hook_store,
    _make_slot,
    _make_state,
    _patch_stats,
)
from test_kas_folder_round import _COMMAND, _folder_round, _turn

from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.hooks import (
    HOOK_EVENT_PRE_TOOL_USE,
    HookManager,
    HooksConfig,
    ScriptHookResult,
)
from kiro_crew.providers.acp import AcpProvider

_ORG_ASK = {"matchedRule": {"effect": "ask"}, "scope": "organization"}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


async def _listing(project: Path, *, rule: dict | None = None) -> Any:
    """The folder round as the session handle hands it to the dashboard."""
    asked, _ = await _turn(
        project,
        {"command": _COMMAND, "cwd": str(project)},
        _folder_round(".", str(project), rule=rule),
    )
    listing = AcpProvider._to_llm_event(asked[1])
    assert listing.title == "List Directory" and not listing.is_shell
    assert listing.raw_tool_params == {"path": os.path.realpath(project)}
    return listing


def _blocking_hook_store() -> MagicMock:
    hs = _make_hook_store()
    blocked = ScriptHookResult(
        hook_id="h-no-listing",
        hook_name="no-listing",
        event=HOOK_EVENT_PRE_TOOL_USE,
        exit_code=2,
        stdout="",
        stderr="no folder listings here",
    )

    async def _fire(event: str, *args: Any, **kwargs: Any) -> list:
        return [blocked] if event == HOOK_EVENT_PRE_TOOL_USE else []

    hs.fire = MagicMock(side_effect=_fire)
    return hs


async def _decide(
    tmp_path: Path,
    listing: Any,
    *,
    gate: HooksConfig | None = None,
    hook_store: MagicMock | None = None,
    answer: str = "",
    cards: list[str] | None = None,
    before: tuple[Any, ...] = (),
    after: tuple[Any, ...] = (),
    frames: list[tuple[str, dict]] | None = None,
) -> tuple[MagicMock, Any, MagicMock, list[dict]]:
    """One dashboard turn whose only request is *listing*, judged by the real gate."""
    context_builder = MagicMock()
    context_builder.hooks = HookManager(gate or HooksConfig())
    context_builder.build_message.return_value = ("hello", None)
    state, client = _make_state(tmp_path, context_builder=context_builder, hook_store=hook_store)
    client.context_usage_pct = MagicMock(return_value=0.0)
    client._client = client
    client.last_prompt_stats = None
    calls = {"n": 0}

    def _stream(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        first = [*before, listing, *after, _complete_event()]
        return _async_iter(first if calls["n"] == 1 else [_complete_event()])

    client.stream = MagicMock(side_effect=_stream)
    slot = _make_slot()
    counted: list[dict] = []

    def _count(name: str, attrs: dict, *a: Any, **k: Any) -> None:
        if name == "kirocrew.approval.decisions":
            counted.append(attrs)

    audit = MagicMock()
    answerer = None
    if answer:
        answerer = asyncio.get_running_loop().create_task(
            _answer_approval(
                slot,
                str(listing.request_id),
                answer,
                before_answer=lambda: (cards if cards is not None else []).append(answer),
            )
        )
    try:
        with (
            _patch_stats(),
            patch("kiro_crew.dashboard.chat_runner.sel", return_value=audit),
            patch("kiro_crew.metrics.events.emit_counter", side_effect=_count),
        ):
            await asyncio.wait_for(_run_chat(state, slot, "hello"), timeout=60)
    finally:
        if answerer is not None:
            await _drain(answerer)
        if frames is not None:
            frames.extend((c.args[0], c.args[1]) for c in state.broadcast_ws.call_args_list)
    return client, slot, audit, counted


def _rows(audit: MagicMock, request_id: Any) -> list[str]:
    return [
        c.kwargs.get("outcome", "")
        for c in audit.log_tool_invocation.call_args_list
        if c.kwargs.get("request_id") == request_id
    ]


@pytest.mark.asyncio
async def test_a_listing_in_the_project_runs_with_no_card_one_row_and_one_count(tmp_path, project):
    listing = await _listing(project)
    client, slot, audit, counted = await _decide(tmp_path, listing)
    client.approve_tool.assert_called_once()
    assert client.approve_tool.call_args.args[0] == listing.request_id
    client.reject_tool.assert_not_called()
    assert listing.request_id not in slot._approval_futures
    assert _rows(audit, listing.request_id) == ["auto_approved"]
    # The row names the listing; the command is in no row.
    (row,) = audit.log_tool_invocation.call_args_list
    assert row.kwargs["tool_name"] == "List Directory"
    assert _COMMAND not in repr(audit.mock_calls)
    assert len(counted) == 1


@pytest.mark.asyncio
async def test_an_organisations_ask_brings_the_card(tmp_path, project, monkeypatch):
    listing = await _listing(project, rule=_ORG_ASK)
    assert listing.kas_managed_ask is True
    monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
    cards: list[str] = []
    client, _, _, _ = await _decide(tmp_path, listing, answer="approved", cards=cards)
    # The card was put to the person and answered there.
    assert cards == ["approved"]
    client.approve_tool.assert_called_once()


@pytest.mark.asyncio
async def test_a_confirm_rule_for_list_directory_brings_the_card(tmp_path, project):
    listing = await _listing(project)
    client, _, _, _ = await _decide(
        tmp_path, listing, gate=HooksConfig(confirm_tools=["List Directory"]), answer="rejected"
    )
    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called_once()


@pytest.mark.asyncio
async def test_a_blocking_hook_refuses_the_listing(tmp_path, project):
    listing = await _listing(project)
    client, slot, _, _ = await _decide(tmp_path, listing, hook_store=_blocking_hook_store())
    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called_once()
    _assert_the_refusal_marks_the_command(slot, listing)


def _assert_the_refusal_marks_the_command(slot: Any, listing: Any) -> None:
    """The refusal row sits under the command's own id: the folder round draws no row."""
    refused = [
        m.get("meta") or {}
        for m in slot.messages
        if m.get("role") == "tool" and str(m.get("content", "")).startswith("Refused:")
    ]
    assert refused
    assert all(meta.get("tool_call_id") == listing.tool_call_id for meta in refused)
    assert not any(meta.get("done") for meta in refused)


@pytest.mark.asyncio
async def test_a_deny_pattern_refusal_marks_the_command(tmp_path, project):
    listing = await _listing(project)
    client, slot, _, _ = await _decide(
        tmp_path, listing, gate=HooksConfig(auto_deny_tools=["List Directory"])
    )
    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called_once()
    _assert_the_refusal_marks_the_command(slot, listing)


@pytest.mark.asyncio
async def test_the_command_output_stays_on_the_command_row(project, tmp_path):
    """The listing is drawn as a done row of its own; the command's output stays on its row."""
    from kiro_crew.acp.types import EVENT_TOOL_CALL, EVENT_TOOL_RESULT, AcpEvent
    from kiro_crew.dashboard.chat_utils import folder_round_row_id

    listing = await _listing(project)
    call = AcpEvent(
        kind=EVENT_TOOL_CALL,
        tool_call_id=listing.tool_call_id,
        title=_COMMAND,
        tool_kind="execute",
        is_shell=True,
        tool_input=f'{{"command": "{_COMMAND}"}}',
    )
    result = AcpEvent(
        kind=EVENT_TOOL_RESULT,
        tool_call_id=listing.tool_call_id,
        tool_output="command-output",
        tool_status="completed",
        tool_final=True,
    )
    frames: list[tuple[str, dict]] = []
    _client, slot, _audit, _counted = await _decide(
        tmp_path, listing, before=(call,), after=(result,), frames=frames
    )
    own = folder_round_row_id(listing.tool_call_id)
    rows = [m.get("meta", {}) for m in slot.messages if m.get("role") == "tool"]
    of_call = [meta for meta in rows if meta.get("tool_call_id") == listing.tool_call_id]
    assert of_call and all(_COMMAND in str(meta.get("input", "")) for meta in of_call)
    assert any(meta.get("output") == "command-output" for meta in of_call)
    assert all(meta.get("done") for meta in rows if meta.get("tool_call_id") == own)
    live = [(kind, d) for kind, d in frames if kind in ("tool_call", "tool_result")]
    assert not [d for _, d in live if d.get("tool") == "List Directory"]
    assert not [d for _, d in live if d.get("tool_call_id") == own]
