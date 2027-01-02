# SPDX-License-Identifier: Apache-2.0
# flake8: noqa: F811 - the fixtures these tests import are their parameters too
"""A Bot's open chat and workers follow ``approval_mode`` written straight into the file.

The settings watcher's applier, or the next turn's start, lowers a chat to a stricter mode. A
looser one never reaches an open chat. A mode the owner picked in the chat stands while the
file's own value stays the same.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import os
import threading
from types import SimpleNamespace

import pytest
from aiohttp import web
from test_crewmate_worker_approval import _set_mode, home  # noqa: F401
from test_mate_worker_dispatch import _create, _fresh_create_budget, crewmate  # noqa: F401

from conftest import requires_symlinks
from kiro_crew import approval_mode_policy
from kiro_crew.config.live import ConfigChange
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.dashboard import crewmate_approval
from kiro_crew.dashboard.chat_handlers import apply_approval_mode
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.execution_context import read_session_execution
from kiro_crew.testing.wait import LoopHop

PATH = "agents.pixel.approval_mode"


def _mode(slot) -> str:
    return "trust" if slot._trust else "trust_reads" if slot._trust_reads else "normal"


async def _turn(state, slot) -> None:
    """What turn admission does with the config it loaded."""
    config = await asyncio.to_thread(KiroCrewConfig.load)
    execution = await asyncio.to_thread(read_session_execution, slot_history_key(slot))
    await crewmate_approval.settle_for_turn(state, slot, config, execution)


async def _seen(state, *changed: str) -> None:
    """The settings watcher read the file as it is now."""
    config = await asyncio.to_thread(KiroCrewConfig.load)
    change = ConfigChange(config, config, frozenset(changed or (PATH,)))
    await crewmate_approval.follow_changed_profiles(state, change)


async def _pick(state, slot, mode: str, owner_set: bool = True) -> None:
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


#: The lock of the hook this test task armed. ``asyncio.to_thread`` copies the task's
#: context, so the reader's load sees it; a plain new thread, a timer armed before the hook
#: and work an earlier test left running see another value or none.
_ARMED = contextvars.ContextVar("armed", default=None)


def _during_the_next_load(monkeypatch, coroutine) -> None:
    """Run *coroutine* on the loop while the reader's next settings load is in its thread.

    Only the first load made off the loop's thread, in the context of the task that armed
    this hook, runs it. Every other load reads the file as usual: the slot list's trailing
    broadcast reads the settings on the loop's own thread, and a hop made there would wait
    for the loop it is blocking.
    """
    hop, load, taken = LoopHop(asyncio.get_running_loop()), KiroCrewConfig.load, threading.Lock()
    loop_thread = threading.get_ident()
    _ARMED.set(taken)

    def _load() -> KiroCrewConfig:
        mine = _ARMED.get() is taken and threading.get_ident() != loop_thread
        if not (mine and taken.acquire(blocking=False)):
            return load()
        read = load()
        hop.run(coroutine, "the change made during the load")
        return read

    monkeypatch.setattr(KiroCrewConfig, "load", _load)


async def _started(home, mode: str, kind: str):
    """The Bot's chat (or a worker of it) after one turn on *mode*."""
    state, caller, _execution, tmp_path = home
    await asyncio.to_thread(_set_mode, tmp_path, mode)
    slot = caller
    if kind == "worker":
        slot = state.get_slot((await asyncio.to_thread(_create, state, caller))["target"])
    await _turn(state, slot)
    assert _mode(slot) == (mode or "trust")
    return state, slot, tmp_path


KINDS = pytest.mark.parametrize("kind", ["chat", "worker"])

#: What the next turn runs on: the file's mode at first, the one a Profile save then sets, a
#: time-limited grant, the mode then written by hand, and the answer. ``""``: no such step.
CASES = {
    "saved": ("normal", "trust", "", "", "trust"),
    "saved-then-reads": ("normal", "trust", "", "trust_reads", "trust_reads"),
    "saved-then-normal": ("normal", "trust", "", "normal", "normal"),
    "looser-reads": ("normal", "", "", "trust_reads", "normal"),
    "looser-trust": ("normal", "", "", "trust", "normal"),
    "live-grant": ("normal", "", "live", "", "trust"),
    "live-grant-then-reads": ("normal", "", "live", "trust_reads", "normal"),
    "live-grant-then-normal": ("trust_reads", "", "live", "normal", "normal"),
    "grant-over": ("normal", "", "over", "", "normal"),
    "grant-over-then-reads": ("normal", "", "over", "trust_reads", "normal"),
    "grant-over-then-normal": ("trust_reads", "", "over", "normal", "normal"),
}
EVERY_CASE = pytest.mark.parametrize("case", CASES.values(), ids=CASES)
READERS = pytest.mark.parametrize("reader", ["watcher", "turn"])
SCOPE = "test:timed"


def runs_on(slot) -> str:
    """The mode a tool call is judged by, a time-limited grant included."""
    from kiro_crew.dashboard.chat_turn.tool_approval import _slot_is_trusted

    return "trust" if _slot_is_trusted(slot) else _mode(slot)


async def change_by(case, state, slot, name, write) -> None:
    """The steps of *case* after the first mode; *write* puts a mode into the file."""
    from kiro_crew.dashboard.agent_admin.crew_update import _apply_member_approval_to_live_thread
    from kiro_crew.safety_override import safety_override

    _before, saved, grant, written, _expected = case
    if saved:
        await asyncio.to_thread(write, saved)
        request = SimpleNamespace(app={"state": state})
        await _apply_member_approval_to_live_thread(request, name, saved)
        assert runs_on(slot) == saved
    if grant:
        slot._trust_scope = SCOPE
        result = await asyncio.to_thread(safety_override().activate_scoped, SCOPE, "dashboard")
        assert result.active and runs_on(slot) == "trust"
        if grant == "over":  # its time ran out: the slot still names it
            await asyncio.to_thread(safety_override().deactivate_scope, SCOPE)
    if written:
        await asyncio.to_thread(write, written)


async def timed_grant_left() -> bool:
    from kiro_crew.safety_override import safety_override

    return await asyncio.to_thread(safety_override().scope_remaining_secs, SCOPE) > 0


@KINDS
@pytest.mark.parametrize(
    "before, after",
    [("trust", "normal"), ("trust", "trust_reads"), ("trust_reads", "normal"), ("", "normal")],
)
@pytest.mark.asyncio
async def test_a_stricter_mode_in_the_file_holds_as_soon_as_it_is_read(home, kind, before, after):
    state, slot, tmp_path = await _started(home, before, kind)
    await asyncio.to_thread(_set_mode, tmp_path, after)
    await _seen(state)
    assert _mode(slot) == after
    await _turn(state, slot)
    assert _mode(slot) == after


@KINDS
@pytest.mark.parametrize("first", ["watcher", "turn"])
@pytest.mark.parametrize(
    "before, after", [("normal", "trust"), ("normal", "trust_reads"), ("trust_reads", "trust")]
)
@pytest.mark.asyncio
async def test_a_looser_mode_in_the_file_reaches_no_open_chat(
    home, monkeypatch, kind, first, before, after
):
    from kiro_crew.dashboard import pending_modes

    monkeypatch.setattr(pending_modes, "end_for_bot", lambda *_a: pytest.fail("ended a kept mode"))
    state, slot, tmp_path = await _started(home, before, kind)
    await asyncio.to_thread(_set_mode, tmp_path, after)
    if first == "watcher":
        await _seen(state)
    for _ in range(2):
        await _turn(state, slot)
        assert _mode(slot) == before
    # The Profile page and PATCH still loosen it.
    await crewmate_approval.apply_to_live_sessions(state, "pixel", after)
    assert _mode(slot) == (after if kind == "worker" else before)


@KINDS
@pytest.mark.parametrize("before, after", [("trust", "trust_reads"), ("trust", "normal")])
@pytest.mark.asyncio
async def test_a_turn_that_starts_before_the_watcher_looked_follows_too(home, kind, before, after):
    state, slot, tmp_path = await _started(home, before, kind)
    await asyncio.to_thread(_set_mode, tmp_path, after)
    await _turn(state, slot)
    assert _mode(slot) == after


@pytest.mark.parametrize("picked", ["normal", "trust"])
@pytest.mark.asyncio
async def test_the_owners_own_pick_stays_while_the_files_value_is_the_same(home, picked):
    mode = "trust" if picked == "normal" else "normal"
    state, slot, tmp_path = await _started(home, mode, "chat")
    await _pick(state, slot, picked)
    await asyncio.to_thread(_set_mode, tmp_path, mode)  # saved again, the same
    await _seen(state, "agents.pixel.purpose")
    await _seen(state)  # a retried change names the path with nothing new behind it
    await _turn(state, slot)
    assert _mode(slot) == picked


@pytest.mark.parametrize("picked", ["trust_reads", "trust"])
@pytest.mark.asyncio
async def test_a_stricter_mode_is_measured_against_what_the_chat_runs_on(home, picked):
    """The file goes from ``normal`` to a looser mode, which is stricter than the owner's pick."""
    state, slot, tmp_path = await _started(home, "normal", "chat")
    await _pick(state, slot, picked)
    await asyncio.to_thread(_set_mode, tmp_path, "trust_reads")
    await _seen(state)
    assert _mode(slot) == "trust_reads"


@pytest.mark.asyncio
async def test_an_ask_picked_after_a_looser_edit_stands_when_the_watcher_passed_the_chat(
    home, monkeypatch
):
    """A policy install began as the watcher looked, so it compared nothing in this chat."""
    state, slot, tmp_path = await _started(home, "trust_reads", "chat")
    await asyncio.to_thread(_set_mode, tmp_path, "trust")
    await _pick(state, slot, "normal")
    with monkeypatch.context() as pending:
        pending.setattr(approval_mode_policy, "verdict_pending", lambda: True)
        await _seen(state)
    for _ in range(2):
        await _turn(state, slot)
        assert _mode(slot) == "normal"


@pytest.mark.parametrize("reader", ["watcher", "turn"])
@pytest.mark.asyncio
async def test_an_ask_picked_after_a_second_looser_edit_stands(home, monkeypatch, reader):
    """The gateway read the first edit and has not noted it when the second one and the Ask land."""
    state, slot, tmp_path = await _started(home, "normal", "chat")
    await _pick(state, slot, "trust_reads")
    await asyncio.to_thread(_set_mode, tmp_path, "trust_reads")

    async def _edit_and_pick() -> None:
        await asyncio.to_thread(_set_mode, tmp_path, "trust")
        await _pick(state, slot, "normal")

    config = await asyncio.to_thread(KiroCrewConfig.load)
    execution = await asyncio.to_thread(read_session_execution, slot_history_key(slot))
    _during_the_next_load(monkeypatch, _edit_and_pick())
    if reader == "watcher":
        await crewmate_approval.follow_changed_profiles(
            state, ConfigChange(config, config, frozenset({PATH}))
        )
    else:
        await crewmate_approval.settle_for_turn(state, slot, config, execution)
    await _seen(state)
    await _turn(state, slot)
    assert _mode(slot) == "normal"


@pytest.mark.parametrize("written", ["", "trsut"], ids=["cleared", "typo"])
@pytest.mark.parametrize("before", ["normal", "trust_reads", "trust"])
@pytest.mark.asyncio
async def test_a_cleared_or_misspelt_mode_leaves_the_open_chat_as_it_is(home, before, written):
    state, slot, tmp_path = await _started(home, before, "chat")
    await asyncio.to_thread(_set_mode, tmp_path, written)
    await _seen(state)
    await _turn(state, slot)
    assert _mode(slot) == before


@pytest.mark.parametrize("between", ["trust", ""], ids=["looser", "cleared"])
@pytest.mark.asyncio
async def test_a_stricter_mode_written_again_after_another_one_holds(home, between):
    state, slot, tmp_path = await _started(home, "normal", "chat")
    await asyncio.to_thread(_set_mode, tmp_path, between)
    await _seen(state)
    await _pick(state, slot, "trust")
    await asyncio.to_thread(_set_mode, tmp_path, "normal")
    await _seen(state)
    assert _mode(slot) == "normal"


def _write_modes(tmp_path, base: str, override: str = "") -> None:
    """*base* in ``config.json``, and *override* over it in ``config.local.json``."""
    if override:
        row = {"agents": {"pixel": {"approval_mode": override}}}
        (tmp_path / "config.local.json").write_text(json.dumps(row), encoding="utf-8")
    _set_mode(tmp_path, base)


def _break(path, fault: str) -> None:
    """Leave *path* as a load cannot read it whole."""
    if fault == "locked":
        path.chmod(0)
    elif fault in ("gone", "link"):
        path.unlink()
        if fault == "link":
            path.symlink_to(path.with_name("no-such-file.json"))
    else:
        text = {"half": '{"agents": {"pixel"', "empty": "", "section": '{"agents": []}'}[fault]
        path.write_text(text, encoding="utf-8")
    _invalidate_config_cache()


_LOCKED = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="this user reads any file"
)


@pytest.mark.parametrize("path", ["watcher", "turn", "second read"])
@pytest.mark.parametrize(
    "leaf, fault",
    [
        ("config.json", "half"),
        ("config.json", "empty"),
        ("config.json", "gone"),
        ("config.json", "section"),
        pytest.param("config.json", "link", marks=requires_symlinks),
        pytest.param("config.json", "locked", marks=_LOCKED),
        ("config.local.json", "half"),
        ("config.local.json", "empty"),
        ("config.local.json", "section"),
        pytest.param("config.local.json", "link", marks=requires_symlinks),
        pytest.param("config.local.json", "locked", marks=_LOCKED),
    ],
)
@pytest.mark.asyncio
async def test_settings_not_read_whole_change_no_open_chat(home, leaf, fault, path):
    """A broken ``config.local.json`` said ``trust`` over the ``normal`` in ``config.json``."""
    override = leaf == "config.local.json"
    state, slot, tmp_path = await _started(home, "trust", "chat")
    if override:
        await asyncio.to_thread(_write_modes, tmp_path, "normal", "trust")
    config = await asyncio.to_thread(KiroCrewConfig.load)
    execution = await asyncio.to_thread(read_session_execution, slot_history_key(slot))
    if path == "second read":  # a stricter mode was read whole, and the file broke since
        config.agents["pixel"].approval_mode = "normal"
    await asyncio.to_thread(_break, tmp_path / leaf, fault)
    if path == "watcher":
        await _seen(state)
    elif path == "second read":
        await crewmate_approval.settle_for_turn(state, slot, config, execution)
    else:
        await _turn(state, slot)
    assert _mode(slot) == "trust"


@pytest.mark.parametrize(
    "base, override, after", [("normal", "trust", "normal"), ("trust", "normal", "normal")]
)
@pytest.mark.asyncio
async def test_an_override_the_owner_deletes_is_an_edit(home, base, override, after):
    state, slot, tmp_path = await _started(home, override, "chat")
    await asyncio.to_thread(_write_modes, tmp_path, base, override)
    await _turn(state, slot)
    assert _mode(slot) == override
    await asyncio.to_thread((tmp_path / "config.local.json").unlink)
    _invalidate_config_cache()
    await _turn(state, slot)
    assert _mode(slot) == after


@KINDS
@pytest.mark.parametrize("fault", ["", "half", pytest.param("link", marks=requires_symlinks)])
@pytest.mark.asyncio
async def test_a_stricter_profile_save_under_a_looser_override_stands(home, kind, fault):
    """The save writes ``config.json``; ``config.local.json`` says ``trust`` before and after,
    and with a *fault* cannot be read as the save lands."""
    from kiro_crew.dashboard.agent_admin.crew_update import _apply_member_approval_to_live_thread

    state, slot, tmp_path = await _started(home, "trust", kind)
    overlay = tmp_path / "config.local.json"
    await asyncio.to_thread(_write_modes, tmp_path, "normal", "trust")
    if fault:
        await asyncio.to_thread(_break, overlay, fault)
    request = SimpleNamespace(app={"state": state})
    await _apply_member_approval_to_live_thread(request, "pixel", "normal")
    assert _mode(slot) == "normal"
    await _turn(state, slot)
    if fault:
        await asyncio.to_thread(overlay.unlink)
        await asyncio.to_thread(_write_modes, tmp_path, "normal", "trust")
    await _seen(state)
    await _turn(state, slot)
    assert _mode(slot) == "normal"


@KINDS
@pytest.mark.asyncio
async def test_a_looser_profile_save_under_a_stricter_override_stands(home, kind):
    """The save writes ``config.json``; ``config.local.json`` says ``normal`` before and after."""
    from kiro_crew.dashboard.agent_admin.crew_update import _apply_member_approval_to_live_thread

    state, slot, tmp_path = await _started(home, "normal", kind)
    await asyncio.to_thread(_write_modes, tmp_path, "trust", "normal")
    await _apply_member_approval_to_live_thread(
        SimpleNamespace(app={"state": state}), "pixel", "trust"
    )
    await _seen(state)
    await _turn(state, slot)
    assert _mode(slot) == "trust"
    # A stricter mode written into the override is still an edit.
    await asyncio.to_thread(_write_modes, tmp_path, "trust", "trust_reads")
    await _turn(state, slot)
    assert _mode(slot) == "trust_reads"


@KINDS
@pytest.mark.asyncio
async def test_a_pick_after_a_profile_save_under_an_override_stands(home, kind):
    """``config.local.json`` says ``trust_reads`` through the save of ``normal`` and the pick."""
    from kiro_crew.dashboard.agent_admin.crew_update import _apply_member_approval_to_live_thread

    state, slot, tmp_path = await _started(home, "trust_reads", kind)
    await asyncio.to_thread(_write_modes, tmp_path, "normal", "trust_reads")
    await _apply_member_approval_to_live_thread(
        SimpleNamespace(app={"state": state}), "pixel", "normal"
    )
    assert _mode(slot) == "normal"
    await _pick(state, slot, "trust")
    await _seen(state)
    await _turn(state, slot)
    assert _mode(slot) == "trust"


@pytest.mark.asyncio
async def test_an_old_config_never_undoes_a_newer_profile_save(home):
    """Both readers loaded ``normal``; the save of ``trust`` was applied before they compared."""
    state, slot, tmp_path = await _started(home, "normal", "worker")
    stale = await asyncio.to_thread(KiroCrewConfig.load)
    execution = await asyncio.to_thread(read_session_execution, slot_history_key(slot))
    await asyncio.to_thread(_set_mode, tmp_path, "trust")
    await crewmate_approval.apply_to_live_sessions(state, "pixel", "trust")
    await crewmate_approval.follow_changed_profiles(
        state, ConfigChange(stale, stale, frozenset({PATH}))
    )
    await crewmate_approval.settle_for_turn(state, slot, stale, execution)
    assert _mode(slot) == "trust"


@pytest.mark.parametrize("reader", ["watcher", "turn"])
@pytest.mark.asyncio
async def test_a_profile_save_while_the_file_is_read_again_wins(home, monkeypatch, reader):
    state, slot, tmp_path = await _started(home, "trust", "worker")
    await asyncio.to_thread(_set_mode, tmp_path, "normal")
    config = await asyncio.to_thread(KiroCrewConfig.load)
    execution = await asyncio.to_thread(read_session_execution, slot_history_key(slot))

    async def _save() -> None:
        await asyncio.to_thread(_set_mode, tmp_path, "trust_reads")
        await crewmate_approval.apply_to_live_sessions(state, "pixel", "trust_reads")

    _during_the_next_load(monkeypatch, _save())
    if reader == "watcher":
        await crewmate_approval.follow_changed_profiles(
            state, ConfigChange(config, config, frozenset({PATH}))
        )
    else:
        await crewmate_approval.settle_for_turn(state, slot, config, execution)
    assert _mode(slot) == "trust_reads"


@KINDS
@pytest.mark.asyncio
async def test_a_turn_after_a_first_one_with_an_old_config_takes_the_stricter_mode(home, kind):
    """The edit landed, and the watcher read it, while the first turn held its older config."""
    state, slot, _execution, tmp_path = home
    await asyncio.to_thread(_set_mode, tmp_path, "trust")
    if kind == "worker":
        slot = state.get_slot((await asyncio.to_thread(_create, state, slot))["target"])
        # As a restart leaves it: its grant was in memory only.
        slot._trust = slot._member_approval_seeded = False
        slot._member_approval_from = None
    config = await asyncio.to_thread(KiroCrewConfig.load)
    execution = await asyncio.to_thread(read_session_execution, slot_history_key(slot))
    await asyncio.to_thread(_set_mode, tmp_path, "trust_reads")
    await _seen(state)
    await crewmate_approval.settle_for_turn(state, slot, config, execution)
    await _turn(state, slot)
    assert _mode(slot) == "trust_reads"


@pytest.mark.parametrize("route", ["file", "turn", "profile"])
@pytest.mark.parametrize(
    "before, after",
    [("trust", "normal"), ("normal", "trust"), ("trust", ""), ("trust", "nromal")],
    ids=["stricter", "looser", "cleared", "typo"],
)
@pytest.mark.asyncio
async def test_the_yolo_turned_on_in_the_chat_stays(home, monkeypatch, route, before, after):
    from kiro_crew.dashboard import chat_yolo

    state, slot, tmp_path = await _started(home, before, "worker")
    for name in ("end", "end_all"):
        monkeypatch.setattr(chat_yolo, name, lambda *_a, **_k: pytest.fail("ended the YOLO"))
    await asyncio.to_thread(_set_mode, tmp_path, after)
    if route == "profile":
        await crewmate_approval.apply_to_live_sessions(state, "pixel", after)
    elif route == "file":
        await _seen(state)
    await _turn(state, slot)


@pytest.mark.asyncio
async def test_a_trust_pressed_in_slack_stands_over_a_mode_read_before_it(home, monkeypatch):
    from unittest.mock import MagicMock

    import kiro_crew.slack.handler as handler
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.messaging.session_trust import clear_trusted_sessions

    state, slot, tmp_path = await _started(home, "normal", "chat")
    await asyncio.to_thread(_set_mode, tmp_path, "trust_reads")
    await _seen(state)
    monkeypatch.setattr(handler, "_dashboard_state", state)
    entry = handler._LinkedApproval(
        request_id="1", session_key=effective_session_key(slot), trust_grantable=True
    )
    try:
        assert handler._grant_linked_trust(entry, MagicMock())
    finally:
        clear_trusted_sessions()
    await _turn(state, slot)
    assert _mode(slot) == "trust"


@pytest.mark.asyncio
async def test_a_turn_reads_the_settings_again_only_when_the_mode_differs(home, monkeypatch):
    state, slot, _tmp_path = await _started(home, "normal", "chat")
    config = await asyncio.to_thread(KiroCrewConfig.load)
    execution = await asyncio.to_thread(read_session_execution, slot_history_key(slot))
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: pytest.fail("a second read"))
    await crewmate_approval.settle_for_turn(state, slot, config, execution)


@pytest.mark.asyncio
async def test_other_settings_read_no_chats_record(home, monkeypatch):
    state, _slot, _tmp_path = await _started(home, "normal", "chat")
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution", lambda *_a: pytest.fail("a read")
    )
    await _seen(state, "agents.pixel.purpose", "agents.ada.approval_modes")
    await _seen(state)  # the value this chat has already


@pytest.mark.asyncio
async def test_a_file_edit_leaves_the_gateways_yolo_alone(home, monkeypatch):
    from kiro_crew.dashboard import chat_handlers

    state, slot, tmp_path = await _started(home, "trust", "chat")
    monkeypatch.setattr(
        chat_handlers,
        "safety_override",
        lambda: SimpleNamespace(
            is_declared=True,
            is_cli_launch=True,
            is_active=lambda *_a, **_k: False,
            deactivate=lambda *_a: pytest.fail("ended YOLO for every chat"),
        ),
    )
    await asyncio.to_thread(_set_mode, tmp_path, "normal")
    await _seen(state)
    assert _mode(slot) == "normal"


@pytest.mark.asyncio
async def test_a_channel_session_is_never_put_on_its_bots_trust(home):
    from kiro_crew.channel_host.bot_messaging import settle_channel_seat

    state, slot, tmp_path = await _started(home, "trust", "worker")
    await settle_channel_seat(state, slot.key, fresh=True)
    assert _mode(slot) == "normal"
    for written in ("trust_reads", "trust"):
        await asyncio.to_thread(_set_mode, tmp_path, written)
        await _seen(state)
        await _turn(state, slot)
        assert _mode(slot) == "normal"


@pytest.mark.parametrize("kind", ["chat", "channel"])
@READERS
@EVERY_CASE
@pytest.mark.asyncio
async def test_what_the_next_turn_runs_on(home, kind, reader, case):
    from kiro_crew.channel_host.bot_messaging import settle_channel_seat

    before, _saved, grant, written, expected = case
    state, slot, tmp_path = await _started(home, before, "worker" if kind == "channel" else "chat")
    if kind == "channel":
        await settle_channel_seat(state, slot.key, fresh=True)
    await change_by(case, state, slot, "pixel", lambda mode: _set_mode(tmp_path, mode))
    if kind == "channel":
        await settle_channel_seat(state, slot.key)  # as each message in the channel does
    if reader == "watcher":
        await _seen(state)
    await _turn(state, slot)
    assert runs_on(slot) == expected
    assert await timed_grant_left() is (grant == "live" and not written)


@READERS
@pytest.mark.asyncio
async def test_a_stricter_mode_ends_a_time_limited_grant_the_policy_hides(
    home, monkeypatch, reader
):
    """It would let the chat run on Trust again as the policy lets it."""
    from kiro_crew.dashboard import approval_posture

    state, slot, tmp_path = await _started(home, "trust_reads", "chat")
    case = ("trust_reads", "", "live", "normal", "normal")
    await change_by(case, state, slot, "pixel", lambda mode: _set_mode(tmp_path, mode))
    with monkeypatch.context() as denied:
        denied.setattr(approval_posture, "remote_scope_denied", lambda _scope: True)
        assert runs_on(slot) == "trust_reads"
        if reader == "watcher":
            await _seen(state)
        await _turn(state, slot)
    assert runs_on(slot) == "normal"
    assert not await timed_grant_left()


@pytest.mark.parametrize(
    "own, expected", [("trust_reads", "trust_reads"), ("trust", "trust_reads")]
)
@pytest.mark.asyncio
async def test_a_timed_grant_that_ends_leaves_the_chats_own_mode(home, own, expected):
    state, slot, tmp_path = await _started(home, "normal", "chat")
    await _pick(state, slot, own)
    case = ("normal", "", "live", "trust_reads", expected)
    await change_by(case, state, slot, "pixel", lambda mode: _set_mode(tmp_path, mode))
    await _turn(state, slot)
    assert runs_on(slot) == expected
    assert not await timed_grant_left()


@pytest.mark.asyncio
async def test_trust_reads_is_not_given_to_a_chat_whose_trust_the_policy_hides(home, monkeypatch):
    from kiro_crew.dashboard.state_parts import chat_slot

    state, slot, tmp_path = await _started(home, "trust", "chat")
    with monkeypatch.context() as denied:
        denied.setattr(chat_slot, "session_mode_permitted", lambda mode: mode != "trust")
        assert _mode(slot) == "normal"
        await asyncio.to_thread(_set_mode, tmp_path, "trust_reads")
        await _turn(state, slot)
        assert _mode(slot) == "normal"
    assert _mode(slot) == "normal"


@pytest.mark.parametrize(
    "suspended, expected",
    [
        ("", "trust_reads"),
        ("mirrored", "normal"),
        ("profile", "normal"),
        ("engine-too-old", "normal"),
        ("another-engine", "normal"),
        ("engine-unknown", "normal"),
    ],
)
@READERS
@pytest.mark.asyncio
async def test_trust_reads_is_not_given_to_a_chat_whose_approve_for_me_is_suspended(
    home, monkeypatch, reader, suspended, expected
):
    from kiro_crew.agent_sdk import kas_approve_for_me
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
    from kiro_crew.dashboard import approve_for_me, chat_handlers
    from kiro_crew.dashboard.chat_utils import effective_session_key

    state, slot, tmp_path = await _started(home, "normal", "chat")
    keys, key = approve_for_me.approve_for_me_keys(state), effective_session_key(slot)
    keys.add(key)
    monkeypatch.setattr(
        kas_approve_for_me, "engine_supported", lambda: suspended != "engine-too-old"
    )
    monkeypatch.setattr(approve_for_me, "slot_is_owners", lambda _slot: True)
    monkeypatch.setattr(approve_for_me, "profile_binds", lambda *_a: suspended == "profile")

    async def _backend(_slot) -> str:
        if suspended == "engine-unknown":
            raise RuntimeError("the pinned engine cannot start here")
        return ACP_BACKEND_CLAUDE if suspended == "another-engine" else ACP_BACKEND_KAS

    monkeypatch.setattr(chat_handlers, "_configured_backend_for_slot", _backend)
    if suspended == "mirrored":
        slot._slack_channel = "C1"
    await asyncio.to_thread(_set_mode, tmp_path, "trust_reads")
    if reader == "watcher":
        await _seen(state)
    await _turn(state, slot)
    assert runs_on(slot) == expected and key not in keys


@pytest.mark.asyncio
async def test_a_profile_save_while_the_chats_engine_is_looked_up_wins(home, monkeypatch):
    from kiro_crew.dashboard import approve_for_me, mode_scope
    from kiro_crew.dashboard.chat_utils import effective_session_key

    state, slot, tmp_path = await _started(home, "normal", "worker")
    approve_for_me.approve_for_me_keys(state).add(effective_session_key(slot))
    await asyncio.to_thread(_set_mode, tmp_path, "trust_reads")

    async def _save_first(_state, _slot) -> bool:
        await asyncio.to_thread(_set_mode, tmp_path, "trust")
        await crewmate_approval.apply_to_live_sessions(state, "pixel", "trust")
        return True

    monkeypatch.setattr(mode_scope, "approve_for_me_applies", _save_first)
    await _turn(state, slot)
    assert _mode(slot) == "trust"


@KINDS
@pytest.mark.parametrize("first", ["turn", "opened-again", "channel-message"])
@pytest.mark.parametrize("written, expected", [("trust_reads", "trust_reads"), ("", "trust")])
@pytest.mark.asyncio
async def test_a_pick_made_before_the_first_turn_after_a_restart_yields_to_a_stricter_edit(
    home, monkeypatch, kind, first, written, expected
):
    from kiro_crew.channel_host.bot_messaging import settle_channel_seat
    from kiro_crew.config import live
    from kiro_crew.dashboard.handlers.members import _seed_member_approval

    state, slot, tmp_path = await _started(home, "normal", kind)
    # As a restart leaves it, with the settings the watcher read as it started.
    slot._member_approval_seeded, slot._member_approval_from = False, None
    seen = await asyncio.to_thread(KiroCrewConfig.load)
    monkeypatch.setattr(live, "snapshot", lambda: seen)
    await _pick(state, slot, "trust")
    if written:
        await asyncio.to_thread(_set_mode, tmp_path, written)
    if first == "opened-again":
        _seed_member_approval(state, slot, written or "normal", "pixel")
    elif first == "channel-message":
        await settle_channel_seat(state, slot.key)
    for _ in range(2):
        await _turn(state, slot)
        assert _mode(slot) == expected


@pytest.mark.asyncio
async def test_the_owners_pick_in_a_restored_channel_session_yields_to_a_stricter_edit(home):
    from kiro_crew.channel_host.bot_messaging import settle_channel_seat

    state, slot, tmp_path = await _started(home, "trust", "worker")
    # As a restart leaves it.
    slot._trust = slot._member_approval_seeded = False
    slot._member_approval_from = None
    await settle_channel_seat(state, slot.key)
    await _turn(state, slot)
    assert _mode(slot) == "normal"
    await _pick(state, slot, "trust")
    await _turn(state, slot)
    assert _mode(slot) == "trust"
    await asyncio.to_thread(_set_mode, tmp_path, "trust_reads")
    await settle_channel_seat(state, slot.key)
    await _turn(state, slot)
    assert _mode(slot) == "trust_reads"


@pytest.mark.asyncio
async def test_a_grants_session_takes_no_mode_from_the_file(home):
    from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX

    state, slot, tmp_path = await _started(home, "trust", "worker")
    slot._app = LOCAL_GRANT_APP_PREFIX + "g1"
    await asyncio.to_thread(_set_mode, tmp_path, "normal")
    await _seen(state)
    await _turn(state, slot)
    assert _mode(slot) == "trust"


@pytest.mark.asyncio
async def test_a_policy_answer_that_is_not_final_changes_nothing_yet(home, monkeypatch):
    state, slot, tmp_path = await _started(home, "trust", "chat")
    await asyncio.to_thread(_set_mode, tmp_path, "normal")
    with monkeypatch.context() as pending:
        pending.setattr(approval_mode_policy, "verdict_pending", lambda: True)
        await _seen(state)
        await _turn(state, slot)
        assert _mode(slot) == "trust"
    await _turn(state, slot)
    assert _mode(slot) == "normal"


@pytest.mark.asyncio
async def test_another_bots_edit_leaves_this_chat_alone(home):
    state, slot, tmp_path = await _started(home, "trust", "chat")

    def _edit() -> None:
        path = tmp_path / "config.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        config["agents"]["ada"]["approval_mode"] = "normal"
        path.write_text(json.dumps(config), encoding="utf-8")
        _invalidate_config_cache()

    await asyncio.to_thread(_edit)
    await _seen(state, "agents.ada.approval_mode")
    await _turn(state, slot)
    assert _mode(slot) == "trust"


@pytest.mark.asyncio
async def test_the_settings_watcher_calls_it(monkeypatch):
    from kiro_crew.dashboard.server import _register_config_watch

    seen = []

    async def _follow(state, change):
        seen.append((state, change))

    monkeypatch.setattr(crewmate_approval, "follow_changed_profiles", _follow)
    state = SimpleNamespace(
        workflow_service=None, channel_manager=None, set_dynamic_cards_enabled=lambda *_a: None
    )
    app = web.Application()
    _register_config_watch(app, state, None)
    sub = next(s for s in app["config_watch_subscriptions"] if s.name == "crewmate.approval_mode")
    config = KiroCrewConfig()
    change = ConfigChange(old=config, new=config, changed=frozenset({PATH}))
    await sub.callback()(change)
    assert seen == [(state, change)]
