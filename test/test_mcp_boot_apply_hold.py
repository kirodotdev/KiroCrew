"""Background chat starts wait for the boot's first MCP apply (``live_manager`` hold).

A chat that starts before the boot's auto-share apply has published the broker runs its
own copy of every routed server until it is reset. The boot takes a hold, the apply
releases it on every exit, and the resume after restart and the eager spawn wait on it,
bounded by ``BOOT_APPLY_WAIT_SECS`` from the hold, then start as before.
"""

from __future__ import annotations

import asyncio
import logging
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from eager_spawn_helpers import (  # noqa: F401 -- fixtures are used by name
    _bindings,
    _cfg,
    _isolate_armed_registry,
    _mock_state,
    _pin_prewarm_allowance,
)

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import chat_runner, restart_resume
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.mcp_gateway import live_manager
from kiro_crew.slack import gateway as gw
from kiro_crew.testing.wait import async_wait_until, await_until, finished, until_parked


def _orchestrator(apply):
    """The attributes ``_auto_share_mcp_servers`` reads, with sharing off (no share pass)."""
    cfg = KiroCrewConfig.load()
    cfg.mcp_gateway.enabled = False

    async def _watch(*, pending=False, baseline=None):
        return None

    return SimpleNamespace(
        _cfg=cfg,
        _apply_mcp_stub=apply,
        _watch_mcp_declarations=_watch,
        # Up already: with the Runtime Fabric on, the boot starts no daemon of its own ahead.
        _mcp_gateway_manager=object(),
        _mcp_gateway_pending=None,
        _schedule_paused_share_note=lambda: None,
    )


def _resume_records(monkeypatch, started: list):
    """One recorded chat for the resume after restart; its start records the live broker."""
    monkeypatch.setattr(restart_resume, "take_intent_ordered", lambda: ["chat-a"])
    monkeypatch.setattr(restart_resume, "take_stop_cut_by_update_ordered", lambda: [])

    def _start(state, body, **kwargs):
        started.append(live_manager.live_manager())
        return 200, {"total": len(kwargs["only"])}

    from kiro_crew.dashboard import chat_resume_all

    monkeypatch.setattr(chat_resume_all, "start_resume_all", _start)


@pytest.mark.asyncio
async def test_a_resume_held_at_boot_starts_once_the_broker_is_published(tmp_path, monkeypatch):
    """The resumed chat starts after the apply, so it sees the broker and gets its stubs."""
    started: list = []
    _resume_records(monkeypatch, started)
    gate = asyncio.Event()
    broker = object()

    async def _apply():
        await gate.wait()
        live_manager.set_live_manager(broker)  # what ``_mark_mcp_broker_ready`` does
        return {"applied": True, "stub_servers": ["kirocrew-core"]}

    live_manager.hold_starts_until_boot_apply()
    resume = asyncio.create_task(restart_resume.resume_after_restart(SimpleNamespace()))
    share = asyncio.create_task(
        gw.GatewayOrchestrator._auto_share_mcp_servers(_orchestrator(_apply))
    )
    await until_parked(live_manager._BOOT_APPLY)
    assert started == []  # held: no broker yet
    gate.set()
    await await_until(asyncio.gather(resume, share), what="the resume and the apply")
    assert started == [broker]


@pytest.mark.asyncio
async def test_a_failed_boot_apply_releases_the_held_starts_at_once(tmp_path, monkeypatch):
    """A failed apply falls back at once: the resume starts on its own servers, no wait."""
    started: list = []
    _resume_records(monkeypatch, started)

    async def _apply():
        raise OSError("overlay dir unwritable")

    live_manager.hold_starts_until_boot_apply()
    resume = asyncio.create_task(restart_resume.resume_after_restart(SimpleNamespace()))
    await gw.GatewayOrchestrator._auto_share_mcp_servers(_orchestrator(_apply))
    await await_until(resume, what="the resume")
    assert started == [None]


@pytest.mark.asyncio
async def test_a_hold_past_its_bound_lets_the_resume_start_on_its_own_servers(
    tmp_path, monkeypatch, caplog
):
    """No apply within the bound: the resume starts anyway, and the log says why."""
    started: list = []
    _resume_records(monkeypatch, started)
    live_manager.hold_starts_until_boot_apply()
    # The hold's bound has run out: the deadline is already behind us.
    monkeypatch.setattr(live_manager, "_BOOT_APPLY_DEADLINE", time.monotonic())
    with caplog.at_level(logging.WARNING, logger=live_manager.__name__):
        await finished(restart_resume.resume_after_restart(SimpleNamespace()), "the resume")
    assert started == [None]
    assert "no longer wait for it" in caplog.text


@pytest.mark.asyncio
async def test_two_waits_past_the_deadline_write_one_line(monkeypatch, caplog):
    """Two starts that meet the deadline together: one releases the hold and logs, once."""
    live_manager.hold_starts_until_boot_apply()
    # The deadline is behind us, so both waits time out at their first await.
    monkeypatch.setattr(live_manager, "_BOOT_APPLY_DEADLINE", time.monotonic())
    with caplog.at_level(logging.WARNING, logger=live_manager.__name__):
        waits = asyncio.gather(
            live_manager.wait_for_boot_apply("a"), live_manager.wait_for_boot_apply("b")
        )
        results = await await_until(waits, what="the two waits")
    assert False in results
    assert live_manager._BOOT_APPLY.is_set()
    assert caplog.text.count("no longer wait for it") == 1


@pytest.mark.asyncio
async def test_a_resume_refused_by_a_running_resume_all_is_submitted_when_it_ends(monkeypatch):
    """The owner's Resume All holds the run at release: the boot resume submits after it."""
    from kiro_crew.dashboard import chat_resume_all

    monkeypatch.setattr(restart_resume, "take_intent_ordered", lambda: ["chat-a"])
    monkeypatch.setattr(restart_resume, "take_stop_cut_by_update_ordered", lambda: [])
    owners_run = asyncio.get_running_loop().create_future()
    state = SimpleNamespace()
    setattr(state, chat_resume_all._RUN_ATTR, (owners_run, "owner", 1))
    calls: list = []

    def _start(state, body, **kwargs):
        calls.append(sorted(kwargs["only"]))
        return (409, {"total": 1}) if not owners_run.done() else (202, {"total": 1})

    monkeypatch.setattr(chat_resume_all, "start_resume_all", _start)
    resume = asyncio.create_task(restart_resume.resume_after_restart(state))
    await async_wait_until(lambda: len(calls) == 1)
    assert state._boot_resume_held == ["chat-a"]  # refused: still recorded as cut
    owners_run.set_result(None)
    await await_until(resume, what="the resume")
    assert calls == [["chat-a"], ["chat-a"]]
    assert state._boot_resume_held == []


@pytest.mark.asyncio
async def test_a_stop_during_the_hold_records_the_held_resumes_and_starts_none(monkeypatch):
    """The held chats are cut by the stop: recorded for the next start, not resumed here."""
    started: list = []
    _resume_records(monkeypatch, started)
    written: list = []
    monkeypatch.setattr(restart_resume, "cut_slots", lambda state: ([], None))
    monkeypatch.setattr(restart_resume, "removed_install_slots", lambda state, skip: [])
    monkeypatch.setattr(
        restart_resume, "write_last_stop", lambda names, **_kw: written.append(names)
    )
    state = SimpleNamespace(_slots={})
    import kiro_crew

    stopping = asyncio.Event()
    monkeypatch.setattr(kiro_crew, "shutdown_event", stopping)
    live_manager.hold_starts_until_boot_apply()
    resume = asyncio.create_task(restart_resume.resume_after_restart(state))
    await until_parked(live_manager._BOOT_APPLY)

    # The stop records what it cuts, then its exit releases the hold.
    await restart_resume.record_running_slots(state, stop=True)
    stopping.set()
    live_manager.release_boot_apply_hold()
    await await_until(resume, what="the resume")

    assert written == [["chat-a"]]
    assert started == []


@pytest.mark.asyncio
async def test_an_eager_spawn_before_the_boot_apply_waits_for_it(tmp_path):
    """A pre-start held at boot reaches ``get_or_create`` only once the hold is released."""
    slot = _ChatSlot("t1")
    slot.project = str(tmp_path)
    state = _mock_state(slot)
    live_manager.hold_starts_until_boot_apply()
    with (
        patch.object(chat_runner.KiroCrewConfig, "load", _cfg(True)),
        patch.object(chat_runner, "resolve_agent_bindings", return_value=_bindings()),
    ):
        spawn = asyncio.create_task(chat_runner._eager_spawn(state, slot, debounce=0.0))
        await until_parked(live_manager._BOOT_APPLY)
        state.sessions.get_or_create.assert_not_awaited()
        live_manager.release_boot_apply_hold()
        await await_until(spawn, what="the pre-start")
    state.sessions.get_or_create.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_start_with_no_hold_does_not_wait():
    """A process whose boot took no hold (or a test) starts at once."""
    assert await finished(live_manager.wait_for_boot_apply("x"), "the wait") is True
