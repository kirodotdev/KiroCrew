"""A dashboard turn holds an irreversible cloud command for the card under Trust, not YOLO.

``security.soft_confirm`` is the third ``person_ask`` source. Under session trust or a
scoped grant the call reaches the approval card, which carries the row and offers no
standing grant; under YOLO no card is drawn and the call is approved as before. A
read command is approved by Trust as before.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import (
    _complete,
    _permission,
    _runner_state,
    _set_stream,
    _settle,
    _slot,
)

from kiro_crew.dashboard import chat_runner
from kiro_crew.security import soft_confirm


def _off(ids=(), *, all_off=False, on=()):
    return soft_confirm.OffState(all_off=all_off, off_ids=frozenset(ids), on_ids=frozenset(on))


@pytest.fixture(autouse=True)
def _vouch_for_the_program():
    soft_confirm.reset_cache()
    with (
        patch.object(chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=None)),
        patch.object(chat_runner, "_name_grant_refusal_for", new=AsyncMock(return_value=None)),
        patch.object(soft_confirm, "off_state", return_value=_off()),
    ):
        yield
    soft_confirm.reset_cache()


def _shell(command: str):
    return _permission(
        title=command,
        tool_input=json.dumps({"command": command}),
        tool_kind="execute",
        is_shell=True,
    )


async def _turn(tmp_path, mode: str, event):
    state, client = _runner_state(tmp_path)
    slot = _slot()
    if mode == "trust":
        slot._trust = True
    elif mode == "yolo":
        state.is_yolo_active = MagicMock(return_value=True)
    elif mode == "scoped":
        slot._trust_scope = "scope-1"
    _set_stream(client, [event, _complete()])
    with (
        patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
        patch.object(chat_runner, "safety_override") as override,
    ):
        override.return_value.is_scope_active.return_value = mode == "scoped"
        override.return_value.is_active.return_value = mode == "yolo"
        slot._empty_response_retries = 2
        await chat_runner._run_chat(state, slot, "hello")
        await _settle(slot)
    return client, slot


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["trust", "scoped"])
async def test_trust_leaves_an_irreversible_command_to_the_card(tmp_path, mode):
    client, slot = await _turn(tmp_path, mode, _shell("aws s3 rb s3://bucket --force"))
    client.approve_tool.assert_not_awaited()
    cards = [m for m in slot.messages if m.get("role") == "permission"]
    assert len(cards) == 1
    meta = json.loads(cards[0]["cls"])
    assert meta.get("soft_confirm") == "aws-s3-rm-rb"
    assert "trust_grantable" not in meta


@pytest.mark.asyncio
async def test_yolo_approves_an_irreversible_command_with_no_card(tmp_path):
    client, slot = await _turn(tmp_path, "yolo", _shell("aws s3 rb s3://bucket --force"))
    client.approve_tool.assert_awaited_once()
    assert not [m for m in slot.messages if m.get("role") == "permission"]


@pytest.mark.asyncio
async def test_trust_approves_a_read_command_as_before(tmp_path):
    client, _slot_ = await _turn(tmp_path, "trust", _shell("aws s3 ls s3://bucket"))
    client.approve_tool.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_unattended_app_slot_keeps_its_grant(tmp_path):
    """An app's worker slot, which nobody drives, runs it under its grant as before."""
    state, client = _runner_state(tmp_path)
    slot = _slot()
    slot._trust = True
    cmd = "aws s3 rb s3://bucket --force"
    _set_stream(client, [_shell(cmd), _complete()])
    with (
        patch.object(type(slot), "unattended", new=property(lambda self: True)),
        patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
        patch.object(chat_runner, "safety_override") as override,
    ):
        override.return_value.is_scope_active.return_value = False
        override.return_value.is_active.return_value = False
        slot._empty_response_retries = 2
        await chat_runner._run_chat(state, slot, "hello")
        await _settle(slot)
    client.approve_tool.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_monitor_self_wake_keeps_the_chats_trust(tmp_path):
    """A loop's own wake has nobody watching: Trust answers it as before."""
    state, client = _runner_state(tmp_path)
    slot = _slot()
    slot._trust = True
    _set_stream(client, [_shell("aws s3 rb s3://bucket --force"), _complete()])
    with (
        patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
        patch.object(chat_runner, "safety_override") as override,
    ):
        override.return_value.is_scope_active.return_value = False
        override.return_value.is_active.return_value = False
        slot._empty_response_retries = 2
        await chat_runner._run_chat(state, slot, "hello", _directive_self_wake=True)
        await _settle(slot)
    client.approve_tool.assert_awaited_once()
