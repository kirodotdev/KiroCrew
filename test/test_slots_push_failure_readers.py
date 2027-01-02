"""What a caller that reads a failed slots broadcast sees once the list is long.

Main's contract (``learn-cron-dashboard.md``, the ``slots_push`` row): a direct
``push_slots_update()`` on a leading edge raises when its broadcast fails, and
some callers act on that raise. Each test here drives one kind of reader against a
state whose last pass outgrew a slice and whose broadcast fails, and asserts what
main gives that reader.
"""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import MagicMock, patch

import pytest
from dashboard_source_link_unlink_helpers import PR_A, _identity_key, _request, _slot

from kiro_crew import fabric_slots_push as slots_push_fabric
from kiro_crew.dashboard import channel_slots
from kiro_crew.dashboard.chat_handlers import api_chat_slot_source_link_unlink
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.state_parts import slots_frame

SLOTS = 40


def _long_failing_state(monkeypatch, tmp_path) -> DashboardState:
    """A real state on the running loop: its last pass took a second, its broadcast raises."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(slots_push_fabric, "_SLICED_PASS_MIN_ROWS", 0)
    state = DashboardState(
        sessions=MagicMock(count=0),
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
    )
    state.is_yolo_active = lambda: False  # type: ignore[method-assign]
    state._serving_loop = asyncio.get_running_loop()
    with state.suspend_slots_push():
        for i in range(SLOTS):
            state.get_or_create_slot(f"chat-{i}")
    state._slots_last_pass_secs = 1.0

    def views(_state, **_kwargs):
        raise TypeError("a slot field is not serializable")

    # Both passes build their views here: an inline one through serialize_slot_views,
    # a sliced one from its own rows.
    monkeypatch.setattr(slots_frame, "slot_views", views)
    state._slots_broadcast_interval = 0.0
    state._slots_broadcast_last = -1e9
    return state


async def _drain(state: DashboardState) -> None:
    task = getattr(state, "_slots_pass_task", None)
    if task is not None:
        await task


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_an_inline_leading_edge_push_raises_its_failure_and_a_plain_one_logs_it(
    monkeypatch, tmp_path, caplog
):
    """The contract the readers below rely on: ``inline=True`` raises; a plain push slices."""
    state = _long_failing_state(monkeypatch, tmp_path)
    with pytest.raises(TypeError):
        slots_push_fabric.push_inline(state)
    assert getattr(state, "_slots_pass_task", None) is None
    state._slots_broadcast_last = -1e9
    with caplog.at_level(logging.ERROR, logger="kiro_crew.dashboard.state"):
        state.push_slots_update()  # sliced: returns, and the failure is logged
        await _drain(state)
    assert "Sliced slots broadcast failed" in caplog.text


@pytest.mark.asyncio
async def test_source_link_unlink_still_audits_broadcast_failed(monkeypatch, tmp_path):
    """Reader kind 1 (audit and flag): chat_api/source_links.py:223-233 ``_publish``."""
    real = _long_failing_state(monkeypatch, tmp_path)
    primary = _slot()
    req = _request("s1", _identity_key(PR_A), {"s1": primary})
    state = req.app["state"]
    state.conversation_log.get_metadata_status.side_effect = lambda _h: (
        {"_type": "metadata", "created_at": "t", "dismissed_source_links": []},
        True,
    )
    state.conversation_log.update_metadata_if.side_effect = lambda _h, _f, _g: True
    state.push_slots_update.side_effect = lambda **kw: real.push_slots_update(**kw)
    with patch("kiro_crew.dashboard.chat_handlers.sel") as audit:
        resp = await api_chat_slot_source_link_unlink(req)
    await _drain(real)
    assert resp.status == 200
    failed = [
        call.kwargs
        for call in audit.return_value.log_tool_invocation.call_args_list
        if call.kwargs.get("outcome") == "failed" and call.kwargs.get("error") == "broadcast_failed"
    ]
    assert failed, "the failed broadcast left no broadcast_failed audit row"
    # publication_needed was set, so the final re-publish ran (source_links.py:1093-1094).
    assert [row["metadata"]["phase"] for row in failed] == ["broadcast", "final"]
    # Main's call, both ways: on, ``push_inline`` makes it with its pass held inline.
    assert all(c.kwargs == {} for c in state.push_slots_update.call_args_list)


@pytest.mark.asyncio
async def test_a_channel_reconcile_whose_push_fails_holds_every_key_and_raises(
    monkeypatch, tmp_path
):
    """Reader kind 2 (compensate, then re-raise): channel_slots.py:1171."""
    state = _long_failing_state(monkeypatch, tmp_path)
    held: list[object] = []

    async def locked(_state, _window):
        return (0, True)

    monkeypatch.setattr(channel_slots, "_reconcile_channel_slots_locked", locked)
    monkeypatch.setattr(channel_slots, "_linked_running_flipped", lambda _s: True)
    monkeypatch.setattr(channel_slots, "_hold_every_channel_key", held.append)
    with pytest.raises(TypeError):
        await channel_slots._reconcile_with_status(state, 5)
    await _drain(state)
    assert held == [state]


@pytest.mark.asyncio
async def test_a_suspend_block_exit_logs_a_failed_broadcast_and_does_not_raise(
    monkeypatch, tmp_path, caplog
):
    """Reader kind 3 (a ``suspend_slots_push`` block): its exit logs, it never raises."""
    state = _long_failing_state(monkeypatch, tmp_path)
    with caplog.at_level(logging.ERROR, logger="kiro_crew.dashboard.state"):
        with state.suspend_slots_push():
            state.get_or_create_slot("chat-new")
        await _drain(state)
    assert "broadcast failed" in caplog.text.lower()


@pytest.mark.asyncio
async def test_a_deferred_flush_retries_its_failure_once(monkeypatch, tmp_path, caplog):
    """Reader kind 4 (``_deferred_slots_flush``'s retry): it calls the pass inline."""
    state = _long_failing_state(monkeypatch, tmp_path)
    later: list[tuple] = []
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "call_later", lambda *a, **k: later.append(a))
    with caplog.at_level(logging.ERROR, logger="kiro_crew.dashboard.state"):
        state._deferred_slots_flush("persistent-memory create", 1)
    assert "retries remaining=1" in caplog.text
    assert [a[1].__name__ for a in later] == ["_deferred_slots_flush"]
    assert getattr(state, "_slots_pass_task", None) is None
