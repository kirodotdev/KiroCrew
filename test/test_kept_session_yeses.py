"""A planned restart keeps the yeses a session holds in memory; nothing else does.

Trust's once-a-session answers and a mode's AWS confirm for a session come back after
the two planned restarts, a restart card's press and the overnight update
(``dashboard.kept_session_yeses``). Every other restart keeps none. A person's AWS yes
ends at the restart, as its card says. The record is written among the last steps before the
process ends, so a crash before that, a stop the user chose, a tampered or stale
record, and a chat closed before the restart give nothing back.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from test_chat_trust_restart_notice import home  # noqa: F401
from test_chat_trust_restart_notice import KEY
from test_chat_trust_restart_notice import _boot as _boot_at
from test_restart_waits_for_cut_turns import _first_save_skipped  # noqa: F401
from test_restart_waits_for_cut_turns import (
    _RESTARTS,
    _Restart,
)

from kiro_crew import kept_grants
from kiro_crew.aws_vend import state as aws_state
from kiro_crew.aws_vend.identity import IdentityKey
from kiro_crew.config.loader import config_dir
from kiro_crew.dashboard import crash_dump_store, kept_wake_marks
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.session_approvals import kinds_of

#: The open chat ``home`` seeds, with its own signing key.
pytestmark = pytest.mark.usefixtures("home")

KINDS = {"cloud:aws ec2", "permissions"}
ROLE = IdentityKey(account="123456789012", kind="role", name="Admin", partition="aws")


@pytest.fixture
def yeses():
    """Imported here, so a tree without the module fails these tests and no others."""
    from kiro_crew.dashboard import kept_session_yeses as module

    return module


@pytest.fixture(autouse=True)
def _fresh_aws_state():
    aws_state.reset()
    yield
    aws_state.reset()


def _record() -> Path:
    return kept_grants.kept_dir() / kept_grants.SESSION_YESES_RECORD


async def _boot():
    """A new gateway image: its AWS yeses start empty, as a new process's do."""
    aws_state.reset()
    return await _boot_at(config_dir())


async def _with_yeses():
    """A booted chat holding Trust answers, and a mode's AWS confirm for its session."""
    state = await _boot()
    slot = state.get_slot(KEY)
    slot._session_approvals = set(KINDS)
    aws_state.confirm(ROLE, effective_session_key(slot), by="trust")
    return state


async def _planned_restart(state, yeses) -> None:
    await yeses.save_before_restart(state, yeses.capture(state, overnight=True))


@pytest.mark.asyncio
async def test_a_planned_restart_keeps_each_chats_trust_answers_and_mode_aws_confirms(yeses):
    before = await _with_yeses()
    session = effective_session_key(before.get_slot(KEY))
    await _planned_restart(before, yeses)

    after = await _boot()

    assert kinds_of(after.get_slot(KEY)) == KINDS
    assert aws_state.confirmed_by(ROLE, session) == "trust"
    assert not _record().exists(), "the record is ended once it is read"


@pytest.mark.asyncio
async def test_a_restart_cards_press_keeps_them(yeses):
    """The press holds its card (``pending_restart.pressed``) while its restart runs."""
    from kiro_crew.dashboard import pending_restart

    before = await _with_yeses()
    setattr(before, pending_restart._PRESSED_ATTR, ("card-1", {KEY: ""}))
    await yeses.save_before_restart(before, yeses.capture(before))

    after = await _boot()

    assert kinds_of(after.get_slot(KEY)) == KINDS


@pytest.mark.asyncio
async def test_any_other_restart_keeps_none(yeses):
    """Settings' Restart, ``POST /api/restart``, a bind refresh, Slack's ``/kirocrew
    restart``: no card press and not the overnight update."""
    before = await _with_yeses()
    captured = yeses.capture(before)
    await yeses.save_before_restart(before, captured)

    after = await _boot()

    assert captured == {}
    assert not _record().exists()
    assert kinds_of(after.get_slot(KEY)) == frozenset()
    assert aws_state.confirmed_in(ROLE, effective_session_key(after.get_slot(KEY))) == ""


@pytest.mark.asyncio
async def test_a_persons_aws_yes_still_ends_at_a_planned_restart(yeses):
    before = await _boot()
    session = effective_session_key(before.get_slot(KEY))
    aws_state.confirm(ROLE, session)  # a person's yes, on the card that showed it
    await _planned_restart(before, yeses)

    await _boot()

    assert aws_state.confirmed_in(ROLE, session) == ""


@pytest.mark.asyncio
async def test_a_crash_drops_them(yeses):
    before = await _with_yeses()
    yeses.capture(before, overnight=True)  # the process died before the save

    after = await _boot()

    assert kinds_of(after.get_slot(KEY)) == frozenset()
    assert aws_state.confirmed_in(ROLE, effective_session_key(after.get_slot(KEY))) == ""


@pytest.mark.asyncio
async def test_a_user_stop_drops_them(yeses):
    before = await _with_yeses()
    await _planned_restart(before, yeses)
    kept_grants.mark_user_stop("test")

    after = await _boot()

    assert kinds_of(after.get_slot(KEY)) == frozenset()
    assert not _record().exists()


@pytest.mark.asyncio
async def test_a_tampered_record_grants_nothing_and_is_removed(yeses):
    before = await _with_yeses()
    await _planned_restart(before, yeses)
    envelope = json.loads(_record().read_text(encoding="utf-8"))
    envelope["body"]["chats"][KEY]["kinds"].append("network")
    _record().write_text(json.dumps(envelope), encoding="utf-8")

    after = await _boot()

    assert kinds_of(after.get_slot(KEY)) == frozenset()
    assert not _record().exists()


@pytest.mark.asyncio
async def test_a_chat_closed_before_the_restart_gets_nothing_back(yeses):
    before = await _with_yeses()
    before._slots.pop(KEY)  # closed: not among the chats the restart keeps
    await _planned_restart(before, yeses)

    after = await _boot()

    assert kinds_of(after.get_slot(KEY)) == frozenset()


@pytest.mark.asyncio
async def test_a_chat_now_on_another_session_gets_nothing_back(yeses):
    before = await _with_yeses()
    captured = yeses.capture(before, overnight=True)
    captured["chats"][KEY]["session"] = "web:another-session"
    await yeses.save_before_restart(before, captured)

    after = await _boot()

    assert kinds_of(after.get_slot(KEY)) == frozenset()


@pytest.mark.asyncio
async def test_a_record_older_than_30_minutes_grants_nothing(yeses):
    before = await _with_yeses()
    await _planned_restart(before, yeses)
    kept_grants._reset_for_tests()

    later = time.time() + yeses.FRESH_SECS + 60
    assert await asyncio.to_thread(yeses.take, now=lambda: later) == ({}, None)
    assert not _record().exists()


def _recorded(restart: _Restart, yeses, monkeypatch) -> None:
    """Each step of the yeses, and the wake marks' save, in the restart's order."""

    def _capture(state, **_kw):
        restart.order.append("yeses captured")
        return {"at": 0, "chats": {"s1": {"session": "s", "kinds": ["k"]}}, "aws_mode": []}

    async def _save(_state, captured) -> None:
        assert captured["chats"], captured
        restart.order.append("yeses saved")

    async def _marks(_state) -> None:
        restart.order.append("marks saved")

    monkeypatch.setattr(yeses, "capture", _capture)
    monkeypatch.setattr(yeses, "save_before_restart", _save)
    monkeypatch.setattr(kept_wake_marks, "save_at_exit", _marks)


@_RESTARTS
@pytest.mark.asyncio
async def test_both_restarts_copy_the_yeses_before_close_and_save_them_last(
    run, ends_with, yeses, monkeypatch, _first_save_skipped  # noqa: F811
):
    """Copied while the sessions are open; written right before the wake marks, which
    take the last turn of the loop (``test_restart_waits_for_cut_turns``)."""
    restart = _Restart()
    restart.turn.set_result(None)
    _recorded(restart, yeses, monkeypatch)

    await asyncio.wait_for(run(restart, monkeypatch), timeout=30)

    order = restart.order
    assert order.index("yeses captured") < order.index("close_all"), order
    assert order[order.index("yeses saved") :][:3] == ["yeses saved", "marks saved", ends_with]


class _Crash(Exception):
    """The process dies here: nothing after this step runs."""


@_RESTARTS
@pytest.mark.asyncio
async def test_a_crash_after_the_config_write_and_before_the_last_step_drops_them(
    run, ends_with, yeses, monkeypatch, _first_save_skipped  # noqa: F811
):
    """A card's writes run before its restart step, so any crash between them and the
    end is a crash before the save, which therefore never runs."""
    restart = _Restart()
    restart.turn.set_result(None)
    _recorded(restart, yeses, monkeypatch)

    async def _dies() -> None:
        raise _Crash

    monkeypatch.setattr(crash_dump_store, "mark_clean_exit", _dies)

    with pytest.raises(_Crash):
        await asyncio.wait_for(run(restart, monkeypatch), timeout=30)

    assert "yeses captured" in restart.order
    assert "yeses saved" not in restart.order
    assert not _record().exists()
