"""What "Apply to open chats" reaches, as the Default Approval Mode row's help says.

The help says the press changes all open chats, and that Bots' own, app, scheduled and
Slack chats don't change. A session a Bot opened is not the Bot's own: it keeps its
creator's mode while it follows it, and changes once a person picked its mode by hand. ``mode_scope.all_chats_plan`` decides it, the same for the owner's
press and a Shared Crew teammate's (``test_teammate_session_turn_rights`` pins that
the two plans are equal).
"""

from __future__ import annotations

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard import mode_scope


def _chats(state):
    plain = state.get_or_create_slot("plain")
    others = state.get_or_create_slot("someone-elses")
    bot = state.get_or_create_slot("bot-chat")
    bot._member_approval_seeded = True  # its Bot's Profile sets its mode
    app = state.get_or_create_slot("app-chat")
    app._app = "some-app"
    scheduled = state.get_or_create_slot("cron-chat")
    scheduled._origin = "cron"
    slack = state.get_or_create_slot("slack-chat")
    slack._slack_linked = True
    return {plain.key, others.key}, {bot.key, app.key, scheduled.key, slack.key}


@pytest.mark.asyncio
async def test_the_press_reaches_every_open_chat_but_bot_app_scheduled_and_slack(
    tmp_path,
) -> None:
    state = _make_state(tmp_path)
    reached, kept = _chats(state)
    plan = {slot.key for slot, _ in await mode_scope.all_chats_plan(state)}
    assert reached <= plan, "everyone's open chats change"
    assert not (plan & kept), "Bots' own, app, scheduled and Slack chats keep their mode"


@pytest.mark.asyncio
async def test_a_bot_chat_its_profile_has_not_seeded_yet_still_keeps_its_mode(
    tmp_path, monkeypatch
) -> None:
    """A restored Bot chat before its first turn: its Profile, not the press, sets it."""
    from kiro_crew.dashboard import chat_trust_restart

    state = _make_state(tmp_path)
    plain = state.get_or_create_slot("plain")
    restored = state.get_or_create_slot("restored-bot-chat")
    monkeypatch.setattr(
        chat_trust_restart,
        "_profile_modes",
        lambda slots: {s.key: "normal" for s in slots if s is restored},
    )
    plan = {slot.key for slot, _ in await mode_scope.all_chats_plan(state)}
    assert plain.key in plan and restored.key not in plan


@pytest.mark.asyncio
@pytest.mark.parametrize(("follows_its_creator", "reached"), [(True, False), (False, True)])
async def test_a_session_a_bot_opened_changes_once_its_mode_was_picked_by_hand(
    tmp_path, follows_its_creator, reached
) -> None:
    state = _make_state(tmp_path)
    worker = state.get_or_create_slot("bot-opened")
    worker.agent = "kirocrew-worker"
    # What session_create sets; a person's own pick clears it (``slot_approval``).
    worker._posture_inherited = follows_its_creator
    plan = {slot.key for slot, _ in await mode_scope.all_chats_plan(state)}
    assert (worker.key in plan) is reached
