"""An AutoNudge wake waits for a spent usage limit's reset.

A conductor chat whose turn stopped on a usage limit that names its reset ends on a
``usage_limit`` row, and its card offers "continue after the reset"
(``dashboard/limit_continue.py``). A wake turn there would meet the same limit, and
its start would end the armed wait (the wait counts turns), so the chat would never
resume. The dashboard fire path refuses the wake as busy until the reset plus the
margin, and while an armed wait has not queued its continue; after the reset the
wake runs as usual.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_autonudge_dashboard_fire import _fake_spawn, _loop, _orchestrator, _slot

from kiro_crew.dashboard import limit_continue
from kiro_crew.slack import gateway as gw


def _limit_row(reset_epoch: float) -> dict:
    iso = datetime.fromtimestamp(reset_epoch, tz=timezone.utc).isoformat()
    return {"role": "error", "content": "limit", "meta": {"kind": "usage_limit", "reset_at": iso}}


class _Chat:
    def __init__(self, key: str, rows: list[dict]) -> None:
        self.key = key
        self.messages = rows
        self._queue: list[dict] = []
        self._turns_started = 0


@pytest.fixture(autouse=True)
def _no_waits_left():
    yield
    for key, armed in list(limit_continue._ARMED.items()):
        # A test may mark a wait queued with no continue to end it; cancel() keeps those.
        armed.queued = False
        limit_continue.cancel(key)
    limit_continue._STARTED.clear()


def test_a_chat_ending_on_a_limit_row_holds_the_wake_until_the_reset_and_margin():
    reset = 1_800_000_000.0
    chat = _Chat("chat-hold", [{"role": "user", "content": "go"}, _limit_row(reset)])
    margin = limit_continue.RESUME_MARGIN_SECS

    assert limit_continue.holds_unattended_wake(chat, now=reset - 3600)
    assert limit_continue.holds_unattended_wake(chat, now=reset + margin - 1)
    assert not limit_continue.holds_unattended_wake(chat, now=reset + margin)


def test_a_chat_that_moved_on_or_names_no_reset_is_not_held():
    reset = 1_800_000_000.0
    moved_on = _Chat("chat-moved", [_limit_row(reset), {"role": "user", "content": "hi"}])
    no_reset = _Chat(
        "chat-unknown", [{"role": "error", "content": "limit", "meta": {"kind": "usage_limit"}}]
    )
    plain = _Chat("chat-plain", [{"role": "error", "content": "boom", "meta": {}}])

    for chat in (moved_on, no_reset, plain):
        assert not limit_continue.holds_unattended_wake(chat, now=reset - 3600)


@pytest.mark.asyncio
async def test_an_armed_wait_holds_the_wake_until_it_queues_its_continue():
    chat = _Chat("chat-armed", [_limit_row(time.time() + 3600)])
    # Armed on the row's own reading, as the card's POST is.
    reset = limit_continue.limit_reset_of(chat.messages)
    armed = limit_continue.arm(SimpleNamespace(), chat, reset)

    # Past the margin, but the wait has not fired yet: a wake now would end it.
    assert limit_continue.holds_unattended_wake(chat, now=reset + 3600)
    armed.queued = True
    assert not limit_continue.holds_unattended_wake(chat, now=reset + 3600)


@pytest.mark.asyncio
async def test_a_wake_before_the_reset_starts_no_turn_and_keeps_the_armed_wait():
    orch = _orchestrator()
    reset = time.time() + 3600
    slot = _slot("chat-1-limit")
    slot.messages = [{"role": "user", "content": "work"}, _limit_row(reset)]
    slot._turns_started = 4
    orch.dashboard_state.get_slot = MagicMock(return_value=slot)
    limit_continue.arm(SimpleNamespace(), slot, limit_continue.limit_reset_of(slot.messages))
    loop = _loop("chat-1-limit")
    before = loop.cycle_count
    spawn = _fake_spawn()

    with (
        patch.object(gw, "spawn_guarded_turn", spawn),
        patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
    ):
        assert await orch._fire_dashboard_nudge(loop) is False

    assert spawn.calls == []
    assert loop.cycle_count == before
    orch.autonudge_svc.remove.assert_not_awaited()
    assert limit_continue.armed_resume_iso(slot) is not None


@pytest.mark.asyncio
async def test_a_wake_after_the_reset_fires_as_usual():
    orch = _orchestrator()
    reset = time.time() - 2 * limit_continue.RESUME_MARGIN_SECS
    slot = _slot("chat-1-reset")
    slot.messages = [_limit_row(reset)]
    orch.dashboard_state.get_slot = MagicMock(return_value=slot)
    spawn = _fake_spawn()

    with (
        patch.object(gw, "spawn_guarded_turn", spawn),
        patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
    ):
        assert await orch._fire_dashboard_nudge(_loop("chat-1-reset")) is True

    assert spawn.calls == [slot]


@pytest.mark.asyncio
async def test_a_limit_row_that_lands_after_the_first_check_still_holds_the_wake():
    """The turn starter asks again after the fire's last await: a turn that ended on a
    spent limit while the body was composed takes no wake either."""
    orch = _orchestrator()
    slot = _slot("chat-1-late")
    slot.messages = [_limit_row(time.time() + 3600)]
    spawn = _fake_spawn()

    with (
        patch.object(orch, "_dashboard_mode_admits", AsyncMock(return_value=True)),
        patch.object(gw, "spawn_guarded_turn", spawn),
        patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
    ):
        result = await orch._start_dashboard_wake_turn(
            _loop("chat-1-late"), slot, None, "nudge", "nudge", None, 0
        )

    assert result is gw.MonitorDispatchResult.BUSY
    assert spawn.calls == []
    slot.append.assert_not_called()


@pytest.mark.asyncio
async def test_a_disabled_apps_loop_is_still_stopped_while_its_chat_waits_for_the_reset(
    _floor_monkeypatch,
):
    """The usage-limit hold comes after the disabled-app stop: a loop whose app was
    disabled is retired, not left active behind the hold."""
    from test_autonudge_app_slot_scope import APP, OWN
    from test_autonudge_app_slot_scope import _loop as _app_loop
    from test_autonudge_app_slot_scope import _slot as _app_slot

    orch = _orchestrator()
    slot = _app_slot(OWN, APP)
    slot.is_closing = False
    slot.memory_mode = "persistent"
    slot.window_pending = False
    slot.messages = [_limit_row(time.time() + 3600)]
    orch.dashboard_state = SimpleNamespace(get_slot=lambda key: slot, _background_tasks=set())
    orch.autonudge_svc.update = AsyncMock(return_value=None)
    _floor_monkeypatch.setattr(
        "kiro_crew.apps.manager._read_installed",
        lambda name, **_: SimpleNamespace(enabled=False) if name == APP else None,
    )
    spawn = _fake_spawn()

    with patch.object(gw, "spawn_guarded_turn", spawn):
        assert await orch._fire_dashboard_nudge(_app_loop("own", OWN)) is False

    orch.autonudge_svc.update.assert_awaited_once_with(
        "own", active=False, stopped_reason="app_disabled"
    )
    assert spawn.calls == []


@pytest.fixture
def _usage_state():
    from kiro_crew import usage_limit_pause

    usage_limit_pause.reset_state()
    yield usage_limit_pause
    usage_limit_pause.reset_state()


def _kiro_402():
    from kiro_crew.acp.client import AcpError

    exc = AcpError("Kiro 402: usage limit reached", transient=False)
    exc.usage_limit = True
    exc.kiro_usage_limit = True
    exc.usage_limit_reset_at = None
    return exc


def test_a_usage_read_reset_stops_holding_the_wake_once_the_account_changes(_usage_state):
    """A Kiro 402 names no reset: its row's reset comes from the account's usage, so it
    holds a wake only while the readings are for that account."""
    from kiro_crew.dashboard.chat_turn.recovery import _terminal_error_meta
    from kiro_crew.usage_limit_contract import UsageWindowReading

    now = time.time()
    _usage_state.note_account(("crew-a", "user-a"))
    _usage_state.note_usage_windows([UsageWindowReading("5-hour limit", 100.0, now + 3600)])
    meta = _terminal_error_meta(_kiro_402())
    assert meta is not None and meta.get("usage_account")
    chat = _Chat("chat-switch", [{"role": "error", "content": "limit", "meta": meta}])

    assert limit_continue.holds_unattended_wake(chat, now=now)
    _usage_state.note_account(("crew-b", "user-b"))
    assert not limit_continue.holds_unattended_wake(chat, now=now)


def test_a_reset_the_limit_named_itself_holds_across_an_account_change(_usage_state):
    """A provider-named reset ("resets in 1 hour") is not read off usage, so the row
    names no account and an account reading does not end the hold."""
    from kiro_crew.acp.client import AcpError
    from kiro_crew.dashboard.chat_turn.recovery import _terminal_error_meta

    now = time.time()
    exc = AcpError("You've hit your limit · resets in 1 hour", transient=False)
    exc.usage_limit = True
    exc.usage_limit_reset_at = now + 3600
    meta = _terminal_error_meta(exc)
    assert meta is not None and "usage_account" not in meta
    chat = _Chat("chat-named", [{"role": "error", "content": "limit", "meta": meta}])

    _usage_state.note_account(("crew-b", "user-b"))
    assert limit_continue.holds_unattended_wake(chat, now=now)
