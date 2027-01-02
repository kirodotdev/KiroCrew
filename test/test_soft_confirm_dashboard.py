"""A dashboard turn holds an irreversible cloud command for the card under Trust, not YOLO.

``security.soft_confirm`` is the third ``person_ask`` source. Under session trust or a
scoped grant the call reaches the approval card, on a turn a loop's own wake opened too.
The card carries the row and the cloud service its yes covers for the session, and offers
no standing grant. Under YOLO no card is drawn and the call is approved. A read command is
approved by Trust with no card.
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


async def _turn(tmp_path, mode: str, event, *, allowed: tuple[str, ...] = (), **run):
    """One turn on a chat in *mode* whose session already allows the kinds *allowed*."""
    state, client = _runner_state(tmp_path)
    slot = _slot()
    slot._session_approvals = set(allowed)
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
        patch("kiro_crew.safety_override.SafetyOverride.has_grant", return_value=mode == "yolo"),
    ):
        override.return_value.is_scope_active.return_value = mode == "scoped"
        override.return_value.is_active.return_value = mode == "yolo"
        slot._empty_response_retries = 2
        await chat_runner._run_chat(state, slot, "hello", **run)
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
    # Under Trust one yes covers every dangerous command of that CLI and service for the
    # session. A scoped grant is an app's and no Trust, so its card's yes runs this one.
    assert meta.get("session_allow") == ("aws s3" if mode == "trust" else None)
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
@pytest.mark.parametrize(("mode", "cards"), [("trust", 1), ("yolo", 0)])
async def test_a_monitor_self_wake_takes_the_chats_mode(tmp_path, mode, cards):
    """A loop's own wake is a turn of the chat like any other: Trust asks once, YOLO never."""
    client, slot = await _turn(
        tmp_path, mode, _shell("aws s3 rb s3://bucket --force"), _directive_self_wake=True
    )
    drawn = [json.loads(m["cls"]) for m in slot.messages if m.get("role") == "permission"]
    assert client.approve_tool.await_count == int(not cards)
    assert [(m["soft_confirm"], m["session_allow"]) for m in drawn] == [
        ("aws-s3-rm-rb", "aws s3")
    ] * cards


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "cards"),
    [
        ("aws s3 rm s3://bucket --recursive", 0),
        ("aws ec2 terminate-instances --instance-ids i-1", 1),
    ],
)
async def test_a_monitor_self_wake_runs_a_service_the_chat_already_allowed(
    tmp_path, command, cards
):
    """A yes the person gave earlier in the session covers the loop's wake, that service only."""
    client, slot = await _turn(
        tmp_path, "trust", _shell(command), allowed=("cloud:aws s3",), _directive_self_wake=True
    )
    assert client.approve_tool.await_count == int(not cards)
    assert len([m for m in slot.messages if m.get("role") == "permission"]) == cards


@pytest.mark.asyncio
@pytest.mark.parametrize("redacted", [False, True])
async def test_the_owners_card_names_the_narrower_tiers(tmp_path, redacted):
    """The owner's card says how "this exact command" and "any arguments" read;
    a command the transport redacted offers no exact tier."""
    event = _shell("aws --region us-east-1 s3 rb s3://bucket --force")
    event.tool_input_redacted = redacted
    with (
        patch("kiro_crew.dashboard.deny_override.slot_is_owners", return_value=True),
        patch("kiro_crew.dashboard.deny_override.turn_is_owners", return_value=True),
    ):
        _client, slot = await _turn(tmp_path, "trust", event)
    cards = [m for m in slot.messages if m.get("role") == "permission"]
    meta = json.loads(cards[0]["cls"])
    assert meta.get("soft_confirm_always") == "1"
    assert meta["soft_confirm_rule"] == "aws s3 rb, rm"
    # The root tier names catalog words only, so it is offered either way.
    assert meta["soft_confirm_root"] == "aws s3 rb"
    if redacted:
        assert "soft_confirm_exact" not in meta
    else:
        assert meta["soft_confirm_exact"] == "aws s3 rb s3://bucket --force"


@pytest.mark.asyncio
async def test_a_call_kiro_agent_flagged_offers_no_always_allow(tmp_path):
    """`permission_prompt` keeps the warning only: the next flagged call would ask all the same."""
    event = _shell("aws s3 rb s3://bucket --force")
    event.kas_flagged = "Kiro flagged this: it deletes a bucket."
    with (
        patch("kiro_crew.dashboard.deny_override.slot_is_owners", return_value=True),
        patch("kiro_crew.dashboard.deny_override.turn_is_owners", return_value=True),
    ):
        _client, slot = await _turn(tmp_path, "", event)
    (card,) = [json.loads(m["cls"]) for m in slot.messages if m.get("role") == "permission"]
    assert (card["soft_confirm"], card["safety_flagged"]) == ("aws-s3-rm-rb", "1")
    assert card["soft_confirm_why"]
    offers = ("soft_confirm_always", "soft_confirm_rule", "soft_confirm_root", "soft_confirm_exact")
    assert [offer for offer in offers if offer in card] == []


@pytest.mark.asyncio
async def test_the_tiers_never_name_another_row_than_the_card(tmp_path):
    """The owner's choices can move between the card's two reads; the tiers are
    then left out instead of naming a row the card does not hold."""
    event = _shell("aws s3 rb s3://old; aws ec2 terminate-instances --instance-ids i-1")
    moved = {
        "soft_confirm": "aws-ec2-irreversible",
        "soft_confirm_rule": "aws ec2 terminate-instances",
        "soft_confirm_exact": "aws ec2 terminate-instances --instance-ids i-1",
        "soft_confirm_root": "aws ec2 terminate-instances",
    }
    with (
        patch.object(soft_confirm, "tier_labels", new=AsyncMock(return_value=moved)),
        patch("kiro_crew.dashboard.deny_override.slot_is_owners", return_value=True),
        patch("kiro_crew.dashboard.deny_override.turn_is_owners", return_value=True),
    ):
        _client, slot = await _turn(tmp_path, "trust", event)
    meta = json.loads([m for m in slot.messages if m.get("role") == "permission"][0]["cls"])
    assert meta["soft_confirm"] == "aws-s3-rm-rb"
    tiers = ("soft_confirm_exact", "soft_confirm_root", "soft_confirm_rule")
    assert not any(k in meta for k in tiers)
