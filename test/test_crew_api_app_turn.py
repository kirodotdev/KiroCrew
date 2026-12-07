"""A session that belongs to a local grant: its turn takes no auto-approval, and it
does not run as a Bot.

No route creates such a session yet, so each test stamps the grant's claim on a slot
the way ``crew_api_auth`` stamps it on a request. The approval harness is the one
``test_card_turn_untrusted.py`` uses; the Bot harness is the one
``test_app_session_bot_identity.py`` uses.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from chat_agent_selection_helpers import _finished, _turn_state
from chat_runner_coverage_helpers import (
    _complete,
    _permission,
    _runner_state,
    _set_stream,
    _settle,
    _slot,
)
from chat_test_helpers import drain_background_tasks
from test_app_session_bot_identity import PRIVATE_BOT, _add_bots, _assert_nothing_of_a_bot

from kiro_crew.dashboard import (
    card_send,
    chat_runner,
    crew_api_app_turn,
    crew_api_auth,
    crew_api_grant_engine,
    crewmate_approval,
    slot_ownership,
)
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.state_parts.dashboard_services import approval_timeout_for

GRANT = "grt_0123456789abcdef"
CLAIM = f"{crew_api_auth.APP_CREDENTIAL_APP_PREFIX}{GRANT}"
_LS = json.dumps({"command": "ls -la"})
#: Two values to tell the windows apart; nothing waits on either.
_UNATTENDED_WINDOW = 180
_ATTENDED_WINDOW = 7200


def test_the_claim_on_a_request_and_on_a_session_is_one_prefix():
    assert crew_api_auth.APP_CREDENTIAL_APP_PREFIX == crew_api_app_turn.LOCAL_GRANT_APP_PREFIX


@pytest.mark.parametrize(
    ("owner", "grant"),
    [(CLAIM, GRANT), ("notely", ""), ("", ""), (None, "")],
)
def test_only_a_local_grants_session_names_a_grant(owner, grant):
    assert crew_api_app_turn.grant_of(SimpleNamespace(_app=owner)) == grant


@pytest.mark.asyncio
async def test_a_grants_session_does_not_run_as_a_bot(tmp_path, monkeypatch):
    """Fail closed: nothing lets a local grant's session start a Bot's turn."""
    await asyncio.to_thread(_add_bots, monkeypatch)
    state = _turn_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("resp-1", agent=PRIVATE_BOT, app=CLAIM)
    monkeypatch.setattr(slot_ownership, "sel", lambda: MagicMock())

    await _finished(chat_runner._run_chat(state, slot, "hi"), "the chat turn")
    await _finished(drain_background_tasks(state), "the background tasks draining")

    await _assert_nothing_of_a_bot(state, slot)
    assert not [m for m in slot.messages if m["role"] == "assistant"]
    refusals = [m["content"] for m in slot.messages if m["role"] == "error"]
    assert refusals == [chat_runner.APP_BOT_TURN_REFUSAL]


def test_a_grants_session_waits_for_an_approval_as_an_attended_one_does():
    state = SimpleNamespace()
    state._BACKGROUND_APPROVAL_TIMEOUT_SECS = _UNATTENDED_WINDOW
    state._APPROVAL_TIMEOUT = _ATTENDED_WINDOW
    grants = SimpleNamespace(unattended=True, _app=CLAIM)
    installed = SimpleNamespace(unattended=True, _app="notely")

    assert approval_timeout_for(state, grants) == float(_ATTENDED_WINDOW)
    assert approval_timeout_for(state, installed) == float(_UNATTENDED_WINDOW)


def test_a_grants_session_is_not_seeded_with_a_bots_profile_permissions(monkeypatch):
    monkeypatch.setattr(crewmate_approval, "crewmate_name_for", lambda config, execution: "bot")
    seed = Mock()
    monkeypatch.setattr("kiro_crew.dashboard.handlers.members._seed_member_approval", seed)
    config = SimpleNamespace(agents={"bot": SimpleNamespace(approval_mode="trust")})

    grants = SimpleNamespace(_member_approval_seeded=False, _app=CLAIM)
    assert crewmate_approval.seed_for_turn(object(), grants, config, object()) is False
    seed.assert_not_called()
    # The control: the same Bot's own session is seeded.
    owners = SimpleNamespace(_member_approval_seeded=False, _app="")
    assert crewmate_approval.seed_for_turn(object(), owners, config, object()) is True
    seed.assert_called_once()


async def _one_permission_turn(state, client, slot) -> Mock:
    """One turn with one permission request; returns the spy on the card-turn mark."""
    _set_stream(client, [_permission(tool_input=_LS), _complete()])
    with (
        # Which engine the session runs on, its rule files and its projection are
        # test_crew_api_grant_engine's. Here the double stands for a KAS session
        # that was projected while its key was bound.
        patch.object(crew_api_grant_engine, "engine_refusal", return_value=""),
        patch.object(crew_api_grant_engine, "rule_file_refusal", return_value=""),
        patch.object(crew_api_grant_engine, "_session_held", return_value=True),
        patch.object(card_send, "card_turn", wraps=card_send.card_turn) as marked,
        patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
        patch.object(chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=None)),
        patch.object(chat_runner, "_name_grant_refusal_for", new=AsyncMock(return_value=None)),
    ):
        slot._empty_response_retries = 2
        await chat_runner._run_chat(state, slot, "hello")
        await _settle(slot)
    return marked


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["trust", "trust_reads", "trusted_pattern", "yolo"])
async def test_a_turn_on_a_grants_session_takes_no_auto_approval(tmp_path, mode):
    state, client = _runner_state(tmp_path)
    slot = _slot()
    slot._app = CLAIM
    if mode == "trust":
        slot._trust = True
    elif mode == "trust_reads":
        slot._trust_reads = True
    elif mode == "trusted_pattern":
        slot._trusted_patterns = {"ls*"}
    else:
        state.is_yolo_active = MagicMock(return_value=True)

    marked = await _one_permission_turn(state, client, slot)

    client.approve_tool.assert_not_awaited()
    assert len([m for m in slot.messages if m.get("role") == "permission"]) == 1
    # The session stores no policy a subagent would read as auto-approval.
    assert state.sessions.set_approval_policy.call_args.args[1] == ""
    # The session is marked as a card's is while the turn runs, which the spawn gate reads.
    marked.assert_called_once_with(effective_session_key(slot))


@pytest.mark.asyncio
async def test_the_same_turn_on_the_owners_session_is_auto_approved(tmp_path):
    """The control: without it the test above would pass for any reason."""
    state, client = _runner_state(tmp_path)
    slot = _slot()
    slot._trust = True

    marked = await _one_permission_turn(state, client, slot)

    client.approve_tool.assert_awaited_once_with("req-cov-1")
    assert state.sessions.set_approval_policy.call_args.args[1] == "auto"
    marked.assert_not_called()
