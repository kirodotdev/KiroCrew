# SPDX-License-Identifier: Apache-2.0
# flake8: noqa: F811 - the fixtures these tests import are their parameters too
"""A mode the owner picked in a Bot's chat is kept over a restart; the Bot's own mode is seeded.

A Bot's chat takes its Profile's ``approval_mode`` at its first turn after a start. A mode the
owner picked in that chat stands over it, before a restart and after one, until the owner picks
another, saves one on the Profile, or stops Kiro Crew.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from chat_test_helpers import _make_state
from test_chat_trust_restart_notice import _new_process
from test_crewmate_mode_follow import _mode
from test_crewmate_mode_follow import _pick as _apply
from test_crewmate_mode_follow import _turn
from test_crewmate_worker_approval import _set_mode, home  # noqa: F401
from test_mate_worker_dispatch import _create, _fresh_create_budget, crewmate  # noqa: F401

from kiro_crew import kept_grants
from kiro_crew.dashboard import (
    chat_trust_restart,
    crewmate_approval,
    mode_scope,
    pending_modes,
    token_secret,
)
from kiro_crew.dashboard.approve_for_me import approve_for_me_keys
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.testing.wait import LoopHop

BOTH = pytest.mark.parametrize("kind", ["chat", "worker"])


@pytest.fixture(autouse=True)
def _own_signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    _new_process()


async def _open(home, profile: str, kind: str = "chat"):
    """The Bot's chat, or a worker of it, that a recording gateway holds after one turn."""
    state, slot, _execution, tmp_path = home
    await asyncio.to_thread(_set_mode, tmp_path, profile)
    if kind == "worker":
        slot = state.get_slot((await asyncio.to_thread(_create, state, slot))["target"])
    await asyncio.to_thread(chat_trust_restart.arm, state)
    await _turn(state, slot)
    assert _mode(slot) == (profile or "trust")
    return state, slot, tmp_path


async def _pick(state, slot, mode: str, owner_set: bool = True) -> None:
    """``POST /api/chat/mode`` in the chat, by its owner or by an app or a job."""
    await _apply(state, slot, mode, owner_set)
    await mode_scope.after_pick(state, slot, owner_set=owner_set)


async def _restart(state, slot, tmp_path):
    """The next gateway over the same data home, once its restore gave the kept modes back."""
    await asyncio.to_thread(chat_trust_restart.record, state)
    return await _start(slot, tmp_path)


async def _start(slot, tmp_path):
    _new_process()
    state = _make_state(tmp_path)
    back = state.get_or_create_slot(slot.key, mode=slot.mode)
    back.agent, back.workspace, back.memory_store = slot.agent, slot.workspace, slot.memory_store
    held = await asyncio.to_thread(chat_trust_restart.arm, state)
    await chat_trust_restart.restore_or_report(state, held)
    report = chat_trust_restart.report_task(state)
    if report is not None:
        await report
    return state, back


async def _runs_on(state, slot) -> str:
    """The mode the chat's next two turns run on."""
    seen = set()
    for _ in range(2):
        await _turn(state, slot)
        seen.add(_mode(slot))
    assert len(seen) == 1
    return seen.pop()


async def _save_profile(state, tmp_path, mode: str) -> None:
    from kiro_crew.dashboard.agent_admin.crew_update import _apply_member_approval_to_live_thread

    await asyncio.to_thread(_set_mode, tmp_path, mode)
    request = SimpleNamespace(app={"state": state})
    await _apply_member_approval_to_live_thread(request, "pixel", mode)


@BOTH
@pytest.mark.parametrize(
    "profile, picked",
    [
        ("", "normal"),
        ("trust", "normal"),
        ("trust_reads", "normal"),
        ("", "trust_reads"),
        ("normal", "trust_reads"),
        ("normal", "trust"),
    ],
)
@pytest.mark.asyncio
async def test_the_owners_pick_stands_over_two_restarts(home, kind, profile, picked):
    state, slot, tmp_path = await _open(home, profile, kind)
    await _pick(state, slot, picked)
    for _ in range(2):  # the second one comes before any turn
        state, slot = await _restart(state, slot, tmp_path)
        assert _mode(slot) == picked
    assert await _runs_on(state, slot) == picked


@BOTH
@pytest.mark.asyncio
async def test_a_chat_with_no_pick_takes_the_profiles_mode(home, kind):
    state, slot, tmp_path = await _open(home, "", kind)
    state, slot = await _restart(state, slot, tmp_path)
    assert _mode(slot) == "normal" and slot._own_mode == ""
    assert await _runs_on(state, slot) == "trust"
    assert slot._trust_owner_set is False


@pytest.mark.asyncio
async def test_approve_for_me_picked_in_the_chat_stands(home, monkeypatch):
    async def _started_again(*_args) -> None:
        """No engine runs here."""

    monkeypatch.setattr(chat_trust_restart, "_restart_for_approve_for_me", _started_again)
    state, slot, tmp_path = await _open(home, "")
    await _pick(state, slot, "normal")
    approve_for_me_keys(state).add(effective_session_key(slot))
    mode_scope.note_own_mode(state, slot, "approve_for_me")
    state, slot = await _restart(state, slot, tmp_path)
    assert effective_session_key(slot) in approve_for_me_keys(state)
    assert await _runs_on(state, slot) == "normal"


@pytest.mark.parametrize(
    "picked, by_another", [("normal", "trust_reads"), ("trust_reads", "normal")]
)
@pytest.mark.asyncio
async def test_a_mode_something_else_set_after_the_pick_is_not_the_owners(home, picked, by_another):
    state, slot, tmp_path = await _open(home, "")
    await _pick(state, slot, picked)
    await _pick(state, slot, by_another, owner_set=False)
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == "trust"


@pytest.mark.asyncio
async def test_a_trust_set_over_the_owners_own_is_not_the_owners(home):
    state, slot, tmp_path = await _open(home, "normal")
    await _pick(state, slot, "trust")
    await _pick(state, slot, "trust", owner_set=False)
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == "normal"


@pytest.mark.parametrize("mark", ["_posture_inherited", "_trust_card_scoped"])
@pytest.mark.asyncio
async def test_a_mode_from_the_creator_or_from_a_crew_card_is_not_kept(home, mark):
    state, slot, tmp_path = await _open(home, "normal")
    await _pick(state, slot, "trust")
    setattr(slot, mark, True)
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == "normal"


@pytest.mark.parametrize(
    "profile, picked, saved", [("", "normal", "trust_reads"), ("normal", "trust", "trust_reads")]
)
@pytest.mark.parametrize("when", ["running", "down"])
@pytest.mark.asyncio
async def test_a_later_profile_mode_ends_the_pick(home, profile, picked, saved, when):
    state, slot, tmp_path = await _open(home, profile)
    await _pick(state, slot, picked)
    if when == "running":
        await _save_profile(state, tmp_path, saved)
    else:
        await asyncio.to_thread(chat_trust_restart.record, state)
        await asyncio.to_thread(_set_mode, tmp_path, saved)
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == saved


@pytest.mark.asyncio
async def test_a_profile_save_while_the_restore_reads_the_profile_wins(home, monkeypatch):
    state, slot, tmp_path = await _open(home, "")
    await _pick(state, slot, "normal")
    await asyncio.to_thread(chat_trust_restart.record, state)
    hop, read = LoopHop(asyncio.get_running_loop()), crewmate_approval.file_mode_of
    states = []
    arm = chat_trust_restart.arm
    monkeypatch.setattr(chat_trust_restart, "arm", lambda new: states.append(new) or arm(new))

    def _read_then_saved(chat):
        value = read(chat)
        monkeypatch.setattr(crewmate_approval, "file_mode_of", read)
        hop.run(pending_modes.end_for_bot(states[0], "pixel"), "the save")
        return value

    monkeypatch.setattr(crewmate_approval, "file_mode_of", _read_then_saved)
    state, slot = await _start(slot, tmp_path)
    assert await _runs_on(state, slot) == "trust"


@pytest.mark.asyncio
async def test_a_profile_that_cannot_be_read_ends_no_pick(home, monkeypatch):
    state, slot, tmp_path = await _open(home, "")
    await _pick(state, slot, "normal")
    monkeypatch.setattr(crewmate_approval, "file_mode_of", lambda _slot: None)
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == "normal"


@pytest.mark.asyncio
async def test_a_trust_the_policy_took_is_not_given_back_as_a_normal_pick(home):
    state, slot, tmp_path = await _open(home, "trust_reads")
    await _pick(state, slot, "trust")
    slot._trust = False  # as the policy's deny hook drops it
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == "trust_reads"


@pytest.mark.asyncio
async def test_a_stop_the_user_chose_ends_the_pick(home):
    state, slot, tmp_path = await _open(home, "")
    await _pick(state, slot, "normal")
    await asyncio.to_thread(chat_trust_restart.record, state)
    assert await asyncio.to_thread(kept_grants.mark_user_stop, "cli")
    state, slot = await _start(slot, tmp_path)
    assert await _runs_on(state, slot) == "trust"


@pytest.mark.asyncio
async def test_a_normal_picked_before_the_first_turn_stands(home):
    """The chat a restart brought back holds no mode yet when the owner picks Normal in it."""
    state, slot, tmp_path = await _open(home, "")
    state, slot = await _restart(state, slot, tmp_path)
    await _pick(state, slot, "normal")
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == "normal"
