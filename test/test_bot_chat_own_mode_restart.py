# SPDX-License-Identifier: Apache-2.0
# flake8: noqa: F811 - the fixtures these tests import are their parameters too
"""A mode the owner picked in a Bot's chat is kept over a restart; the Bot's own mode is seeded.

A Bot's chat takes its Profile's ``approval_mode`` at its first turn after a start. A mode the
owner picked in that chat stands over it, before a restart and after one, until the owner picks
another, saves one on the Profile, or stops Kiro Crew.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from test_chat_trust_restart_notice import _new_process
from test_crewmate_worker_approval import _set_mode, home  # noqa: F401
from test_mate_worker_dispatch import _create, _fresh_create_budget, crewmate  # noqa: F401

from kiro_crew import _durable_vouch, execution_context, kept_grants
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import (
    chat_handlers,
    chat_trust_restart,
    crewmate_approval,
    mode_scope,
    pending_modes,
    token_secret,
)
from kiro_crew.dashboard.approve_for_me import approve_for_me_keys
from kiro_crew.dashboard.chat_handlers import apply_approval_mode
from kiro_crew.dashboard.chat_turn import approval_defer
from kiro_crew.dashboard.chat_utils import effective_session_key, slot_history_key
from kiro_crew.execution_context import read_session_execution
from kiro_crew.members_parts import member_sessions
from kiro_crew.testing.wait import LoopHop

BOTH = pytest.mark.parametrize("kind", ["chat", "worker"])


def _mode(slot) -> str:
    return "trust" if slot._trust else "trust_reads" if slot._trust_reads else "normal"


async def _turn(state, slot) -> None:
    """What turn admission does with the config it loaded."""
    config = await asyncio.to_thread(KiroCrewConfig.load)
    execution = await asyncio.to_thread(read_session_execution, slot_history_key(slot))
    crewmate_approval.seed_for_turn(state, slot, config, execution)


async def _apply(state, slot, mode: str, owner_set: bool = True) -> None:
    """The owner's own pick in the chat (``POST /api/chat/mode``'s mutation)."""
    response = await apply_approval_mode(
        state,
        mode=mode,
        slot=slot,
        slot_key=None if slot is None else slot.key,
        request_app="",
        cron_creator="",
        audit_caller=lambda label: label,
        owner_set=owner_set,
    )
    assert response.status == 200


@pytest.fixture(autouse=True)
def _own_signing_key(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(token_secret, "_SECRET", None)
    _floor_monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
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
    pick = mode_scope.begin_pick(state, slot, own=owner_set)
    refused = await mode_scope.before_pick(
        state, mode, slot, owner_set=owner_set, audit_caller=str, pick=pick
    )
    assert refused is None
    await _apply(state, slot, mode, owner_set)
    await mode_scope.after_pick(state, slot, owner_set=owner_set, pick=pick, mode=mode)


async def _restart(state, slot, tmp_path):
    """The next gateway over the same data home, once its restore gave the kept modes back."""
    await asyncio.to_thread(chat_trust_restart.record, state)
    return await _start(slot, tmp_path)


async def _start(slot, tmp_path):
    _new_process()
    # A new process knows no worker by its key.
    member_sessions._CREWMATE_WORKER_SLOTS.clear()
    member_sessions._CREWMATE_WORKER_MEMBERS.clear()
    execution_context._LIVE_EXECUTIONS.clear()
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
    await _apply(state, slot, "normal", owner_set=False)
    approve_for_me_keys(state).add(effective_session_key(slot))
    await mode_scope.after_pick(state, slot, owner_set=True, mode="approve_for_me")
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


@pytest.mark.asyncio
async def test_a_profile_changed_while_down_ends_a_pick_made_before_the_first_turn(home):
    state, slot, tmp_path = await _open(home, "")
    state, slot = await _restart(state, slot, tmp_path)
    await _pick(state, slot, "trust")
    await asyncio.to_thread(chat_trust_restart.record, state)
    await asyncio.to_thread(_set_mode, tmp_path, "normal")
    state, slot = await _start(slot, tmp_path)
    assert await _runs_on(state, slot) == "normal"


@pytest.mark.parametrize("last", ["every chat", "an app"])
@pytest.mark.asyncio
async def test_the_same_mode_set_again_by_something_else_is_no_pick(home, last):
    """The owner's Reads, then the Profile's Normal, then Reads from elsewhere."""
    state, slot, tmp_path = await _open(home, "")
    await _pick(state, slot, "trust_reads")
    await _save_profile(state, tmp_path, "normal")
    if last == "every chat":
        await _apply(state, None, "trust_reads")
    else:
        await _pick(state, slot, "trust_reads", owner_set=False)
    assert _mode(slot) == "trust_reads"
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == "normal"


@pytest.mark.parametrize("in_chat, expected", [(True, "trust"), (False, "normal")])
@pytest.mark.asyncio
async def test_a_crash_while_a_trust_is_saved_keeps_only_a_pick_in_the_chat(
    home, in_chat, expected
):
    state, slot, tmp_path = await _open(home, "normal")
    saved = await mode_scope.save_widening(state, [slot], "trust", owner_set=True, in_chat=in_chat)
    assert saved
    state, slot = await _start(slot, tmp_path)
    assert await _runs_on(state, slot) == expected


@pytest.mark.asyncio
async def test_a_refused_pick_leaves_the_one_before_it(home, monkeypatch):
    """The policy denies Reads after its flag is written: the chat is still on Normal."""
    state, slot, tmp_path = await _open(home, "")
    await _pick(state, slot, "normal")
    undo = mode_scope.begin_pick(state, slot, own=True)
    answers = iter([True, False])
    with monkeypatch.context() as patched:
        patched.setattr(chat_handlers, "session_mode_permitted", lambda _mode: next(answers))
        with pytest.raises(AssertionError):
            await _apply(state, slot, "trust_reads")
    undo()
    assert _mode(slot) == "normal"
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == "normal"


@pytest.mark.asyncio
async def test_an_overtaken_pick_does_not_name_the_mode(home):
    state, slot, _tmp_path = await _open(home, "")
    older = mode_scope.begin_pick(state, slot, own=True)
    mode_scope.begin_pick(state, slot, own=True)
    await _pick(state, slot, "trust_reads")
    await mode_scope.after_pick(state, slot, owner_set=True, pick=older, mode="normal")
    assert slot._own_mode == "trust_reads"


@pytest.mark.parametrize("picked, profile", [("normal", ""), ("trust_reads", "trust")])
@pytest.mark.asyncio
async def test_a_chat_opened_while_its_pick_comes_back_takes_the_pick(
    home, monkeypatch, picked, profile
):
    """Opening the Bot's chat seeds the Profile's Trust while the restore reads that Profile."""
    state, slot, tmp_path = await _open(home, profile)
    await _pick(state, slot, picked)
    await asyncio.to_thread(chat_trust_restart.record, state)
    stands = chat_trust_restart._pick_stands

    async def _opened_meanwhile(new_state, chat, entry):
        answer = await stands(new_state, chat, entry)
        await _turn(new_state, chat)
        assert _mode(chat) == "trust"
        return answer

    monkeypatch.setattr(chat_trust_restart, "_pick_stands", _opened_meanwhile)
    state, slot = await _start(slot, tmp_path)
    assert _mode(slot) == picked
    assert await _runs_on(state, slot) == picked


@pytest.mark.asyncio
async def test_a_pick_the_policy_refuses_at_the_restore_leaves_the_profiles_mode(home):
    state, slot, tmp_path = await _open(home, "trust_reads")
    await _pick(state, slot, "trust")
    held = next(h for h in chat_trust_restart._held_now(state) if h.key == slot.key)
    assert held.over == "trust_reads"
    chat_trust_restart._undo_restore(state, slot, [slot], held, policy_written=True)
    assert slot._own_mode == ""
    assert await _runs_on(state, slot) == "trust_reads"


@pytest.mark.asyncio
async def test_a_mode_picked_after_a_crew_cards_trust_stands(home):
    state, slot, tmp_path = await _open(home, "", "worker")
    slot._trust_card_scoped = True
    await _pick(state, slot, "normal")
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == "normal"


@pytest.mark.asyncio
async def test_a_release_that_cannot_compare_the_profile_keeps_no_pick_over_it(home):
    """It reads only ``keep``."""
    state, slot, _tmp_path = await _open(home, "normal")
    await _pick(state, slot, "trust")
    body = chat_trust_restart._chats_body(chat_trust_restart._held_now(state))
    (entry,) = [c for c in body["chats"] if c["key"] == slot.key]
    assert entry["keep"] is False and entry["over"] == "normal"
    (read,) = [h for h in chat_trust_restart._parse_chats([entry], signed=True)]
    assert read.keep and read.owner_set


@pytest.mark.parametrize("action", ["trust", "trust_reads"])
@pytest.mark.asyncio
async def test_a_mode_picked_on_a_card_stands(home, action):
    """Reads is on once the turn takes the card's answer."""
    state, slot, tmp_path = await _open(home, "normal")
    asked = asyncio.get_running_loop().create_future()
    card = json.dumps({"request_id": "req-1", "trust_grantable": "1"})
    slot.register_approval("req-1", asked, slot.append("permission", "Tool", card))
    async with TestClient(TestServer(_make_app(state))) as client:
        path = f"/api/chat/slots/{slot.key}/approve"
        pressed = await client.post(path, json={"action": action, "request_id": "req-1"})
        assert pressed.status == 200, await pressed.text()
    if action == "trust_reads":
        await approval_defer._trust_reads(state, slot)
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == action


@pytest.mark.parametrize("picked", ["normal", "trust"])
@pytest.mark.asyncio
async def test_a_pick_before_the_first_turn_needs_no_whole_settings_file(home, monkeypatch, picked):
    """``config.local.json`` cannot be read: the chat is seeded from what is there, then picked."""
    state, slot, tmp_path = await _open(home, "")
    state, slot = await _restart(state, slot, tmp_path)
    with monkeypatch.context() as patched:
        patched.setattr(crewmate_approval, "_not_read_whole", lambda _config: True)
        await _pick(state, slot, picked)
        assert await _runs_on(state, slot) == picked
        await asyncio.to_thread(chat_trust_restart.record, state)
    await asyncio.to_thread(_set_mode, tmp_path, "trust_reads")
    state, slot = await _start(slot, tmp_path)
    assert await _runs_on(state, slot) == "trust_reads"


@pytest.mark.asyncio
async def test_a_crash_during_a_pick_for_every_chat_keeps_none_before_the_first_turn(home):
    state, slot, tmp_path = await _open(home, "normal")
    state, slot = await _restart(state, slot, tmp_path)
    assert slot._member_approval_seeded is False
    pick = mode_scope.begin_pick(state, None)
    refused = await mode_scope.before_pick(
        state, "trust", None, owner_set=True, audit_caller=str, pick=pick
    )
    assert refused is None
    state, slot = await _start(slot, tmp_path)
    assert await _runs_on(state, slot) == "normal"


@pytest.mark.asyncio
async def test_a_trust_for_every_chat_over_the_owners_trust_is_no_pick(home):
    state, slot, tmp_path = await _open(home, "normal")
    await _pick(state, slot, "trust")
    await _apply(state, None, "trust")
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == "normal"


@pytest.mark.asyncio
async def test_a_policy_that_takes_the_reads_under_a_trust_leaves_the_pick(home):
    state, slot, tmp_path = await _open(home, "normal")
    await _pick(state, slot, "trust_reads")
    await _pick(state, slot, "trust")
    slot._trust_reads = False  # as the policy's deny hook drops it
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == "trust"


def _write_config(tmp_path, text: str) -> None:
    from kiro_crew.config.loader import _invalidate_config_cache

    (tmp_path / "config.json").write_text(text, encoding="utf-8")
    _invalidate_config_cache()


@BOTH
@pytest.mark.parametrize("turn", [True, False])
@pytest.mark.parametrize(
    "profile, picked, expected",
    [
        ("normal", "trust", "normal"),
        ("normal", "normal", "normal"),
        ("trust", "normal", "normal"),
        ("trust", "trust", "trust"),
        ("", "normal", "normal"),
        ("", "trust", "trust"),
    ],
)
@pytest.mark.asyncio
async def test_a_pick_while_no_settings_name_the_bot_is_compared_later(
    home, kind, turn, profile, picked, expected
):
    """The Bot's row is in a file that cannot be read when the owner picks, and is back later."""
    state, slot, tmp_path = await _open(home, profile, kind)
    state, slot = await _restart(state, slot, tmp_path)
    good = (tmp_path / "config.json").read_text(encoding="utf-8")
    await asyncio.to_thread(_write_config, tmp_path, "{")
    await _pick(state, slot, picked)
    assert _mode(slot) == picked and slot._member_approval_from == "unread"
    await asyncio.to_thread(_write_config, tmp_path, good)
    if turn:  # an open chat keeps its pick; the next start compares it
        assert await _runs_on(state, slot) == picked
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == expected


@pytest.mark.parametrize("text", [None, "{"])
@pytest.mark.asyncio
async def test_a_pick_marks_no_plain_chat_as_a_bots(home, text):
    state, _slot, _execution, tmp_path = home
    plain = state.get_or_create_slot("plain")
    if text is not None:
        await asyncio.to_thread(_write_config, tmp_path, text)
    await _pick(state, plain, "trust")
    assert plain._member_approval_seeded is False and plain._member_approval_from is None


@BOTH
@pytest.mark.asyncio
async def test_a_mode_the_owner_did_not_pick_there_keeps_no_bots_chat_from_its_seed(home, kind):
    """A mode for every chat, set while no settings name the Bot, is no pick in its chat."""
    state, slot, tmp_path = await _open(home, "trust", kind)
    state, slot = await _restart(state, slot, tmp_path)
    good = (tmp_path / "config.json").read_text(encoding="utf-8")
    await asyncio.to_thread(_write_config, tmp_path, "{")
    refused = await mode_scope.before_pick(state, "normal", None, owner_set=True, audit_caller=str)
    assert refused is None
    await asyncio.to_thread(_write_config, tmp_path, good)
    assert await _runs_on(state, slot) == "trust"


@BOTH
@pytest.mark.parametrize("picked", ["trust", "trust_reads"])
@pytest.mark.asyncio
async def test_a_profile_made_stricter_while_down_wins_over_the_pick(home, kind, picked):
    state, slot, tmp_path = await _open(home, "", kind)
    await _pick(state, slot, picked)
    await asyncio.to_thread(chat_trust_restart.record, state)
    await asyncio.to_thread(_set_mode, tmp_path, "normal")
    state, slot = await _start(slot, tmp_path)
    assert await _runs_on(state, slot) == "normal"


def _as_before_over(monkeypatch, *unkept: str) -> None:
    """Write the record as a release from before ``over`` does, which keeps no mode in *unkept*."""
    body_of = chat_trust_restart._chats_body

    def _older(held):
        body = body_of(held)
        for chat in (body or {}).get("chats", ()):
            if chat.pop("over") or chat["key"] in unkept:
                chat["keep"] = False
        return body

    monkeypatch.setattr(chat_trust_restart, "_chats_body", _older)


@BOTH
@pytest.mark.parametrize(
    "profile, picked, later, expected",
    [
        ("", "normal", "", "normal"),
        ("", "trust_reads", "", "trust_reads"),
        ("", "trust_reads", "normal", "normal"),
        ("normal", "trust_reads", "normal", "normal"),
        ("normal", "trust", "normal", "normal"),
        ("trust", "normal", "trust", "normal"),
    ],
)
@pytest.mark.asyncio
async def test_an_older_releases_record_gives_the_stricter_of_pick_and_profile(
    home, monkeypatch, kind, profile, picked, later, expected
):
    state, slot, tmp_path = await _open(home, profile, kind)
    with monkeypatch.context() as patched:
        _as_before_over(patched)
        await _pick(state, slot, picked)
        await asyncio.to_thread(chat_trust_restart.record, state)
    path = kept_grants.kept_dir() / kept_grants.CHATS_RECORD
    written = await asyncio.to_thread(path.read_text, encoding="utf-8")
    assert picked in written and '"over"' not in written
    await asyncio.to_thread(_set_mode, tmp_path, later)
    state, slot = await _start(slot, tmp_path)
    assert await _runs_on(state, slot) == expected
    state, slot = await _restart(state, slot, tmp_path)
    assert await _runs_on(state, slot) == expected


@pytest.mark.parametrize("mark", ["_posture_inherited", "_trust_card_scoped"])
@pytest.mark.parametrize("mode", ["normal", "trust_reads", "approve_for_me"])
@pytest.mark.asyncio
async def test_an_older_releases_record_gives_no_other_chat_a_mode_it_did_not_keep(
    home, monkeypatch, mark, mode
):
    """A worker that a code channel's change reached follows its creator and holds the
    own-pick mark; that release wrote it as it wrote a Bot's chat."""
    state, _slot, _execution, tmp_path = home
    await asyncio.to_thread(chat_trust_restart.arm, state)
    worker = state.get_or_create_slot("chat-worker")
    await _apply(state, worker, mode, True)
    if mode == "approve_for_me":
        approve_for_me_keys(state).add(effective_session_key(worker))
    worker._mode_own_pick = True
    setattr(worker, mark, True)
    _as_before_over(monkeypatch, worker.key)
    await asyncio.to_thread(chat_trust_restart.record, state)
    path = kept_grants.kept_dir() / kept_grants.CHATS_RECORD
    (written,) = json.loads(await asyncio.to_thread(path.read_text, encoding="utf-8"))["body"][
        "chats"
    ]
    assert (written["mode"], written["keep"], written["own_pick"]) == (mode, False, True)
    state, back = await _start(worker, tmp_path)
    assert _mode(back) == "normal" and not back._mode_own_pick and not back._own_mode
    assert effective_session_key(back) not in approve_for_me_keys(state)


@pytest.mark.parametrize("vouch", ["missing", "unreadable", "another agent"])
@pytest.mark.asyncio
async def test_an_older_releases_record_needs_the_gateways_word_for_a_worker(
    home, monkeypatch, vouch
):
    """The worker's own record names it a worker still, and counts for nothing."""
    state, slot, tmp_path = await _open(home, "", "worker")
    with monkeypatch.context() as patched:
        _as_before_over(patched)
        await _pick(state, slot, "trust_reads")
        await asyncio.to_thread(chat_trust_restart.record, state)
    path = _durable_vouch.durable_vouch_path(effective_session_key(slot))
    stored = json.loads(await asyncio.to_thread(path.read_text, encoding="utf-8"))
    if vouch == "missing":
        await asyncio.to_thread(path.unlink)
    elif vouch == "unreadable":
        await asyncio.to_thread(path.write_text, "{", encoding="utf-8")
    else:
        stored["execution"]["template_id"] = "kirocrew"
        await asyncio.to_thread(path.write_text, json.dumps(stored), encoding="utf-8")
    state, slot = await _start(slot, tmp_path)
    assert _mode(slot) == "normal" and not slot._own_mode
    assert await _runs_on(state, slot) == "trust"
