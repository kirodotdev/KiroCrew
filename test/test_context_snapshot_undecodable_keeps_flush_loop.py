"""A context_snapshots.json holding a non-UTF-8 byte must not end the 5 s flush loop.

``ensure_context_snapshots_loaded`` read the sidecar with ``read_text()`` and caught
``FileNotFoundError`` and ``OSError`` only. Undecodable bytes raised
``UnicodeDecodeError`` (a ``ValueError``), which leaves ``_persist_context_snapshots``
outside its ``try``, then ``_flush_dirty_slots``, and the periodic ``_flush_loop``
treats a raising callee as fatal: the task ends and no dirty slot is saved again for
the life of the process. The file is never repaired (the shutdown flush swallows the
same raise), so every later boot loses its flush loop on the first context reading.

The spec (learn-cron-dashboard.md, "Context meter survives a reopen") says content
that was read but does not parse is merged as empty and the next write repairs the
file. This test counts flush passes and saved rows; it uses no clock: the loop's
interval is 0 and a stub shutdown event is set by the third pass (or by any pass
that raises, so a loop that keeps going on a raising pass still ends).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew.atomic_write import atomic_write
from kiro_crew.dashboard.chat_utils import _history_key_for
from kiro_crew.dashboard.dashboard_persistence import DashboardPersistenceCoordinator

KEY = "s1"
PASSES = 3


class _StubShutdown:
    """A shutdown event the test sets itself, after a counted number of passes."""

    def __init__(self) -> None:
        self.flag = False
        self._never = asyncio.Event()

    def is_set(self) -> bool:
        return self.flag

    async def wait(self) -> None:
        await self._never.wait()


@pytest.mark.asyncio
async def test_undecodable_context_snapshots_do_not_end_the_flush_loop(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    # A torn sidecar ending in a byte that is not UTF-8: 0x81 is a stray
    # continuation byte (it is also undefined in cp1252 and a dangling lead
    # byte in cp932, so the read raises whatever codec it uses).
    (config / "context_snapshots.json").write_bytes(b'{"s1": {"pct": 1\x81')

    shutdown = _StubShutdown()
    coordinator = DashboardPersistenceCoordinator(
        config_dir_provider=lambda: config,
        atomic_write_provider=lambda: atomic_write,
        logger_provider=lambda: logging.getLogger("test.flushloop"),
        json_codec_provider=lambda: json,
        wall_time_provider=time.time,
        shutdown_event_provider=lambda: shutdown,
    )
    state = _make_state(tmp_path / "sessions")
    state._persistence_coordinator = coordinator
    state.open_slots_restored = True
    state._FLUSH_INTERVAL = 0  # no clock: every wait times out at once
    state.broadcast_ws = MagicMock()
    slot = state.get_or_create_slot(KEY)
    slot.model = "test-model"
    # A finished turn's reading: the context map is dirty, as after any turn.
    state.broadcast_context_usage(KEY, {"slot": KEY, "pct": 42.0})

    passes = 0

    def counting_flush() -> None:
        nonlocal passes
        passes += 1
        # One new row per pass: what a running chat appends between flushes.
        slot.append("user", f"row written before pass {passes}", "msg msg-u")
        try:
            coordinator._flush_dirty_slots(state)
        except BaseException:
            shutdown.flag = True
            raise
        if passes >= PASSES:
            shutdown.flag = True

    state._flush_dirty_slots = counting_flush

    loop_error = None
    try:
        await coordinator._flush_loop(state)
    except Exception as exc:  # the pinned commit ends the loop here
        loop_error = exc

    saved = [
        m.get("content")
        for m in state.conversation_log.read_messages(_history_key_for(KEY))
        if m.get("role") == "user"
    ]
    assert loop_error is None, f"flush loop ended after {passes} pass(es): {loop_error!r}"
    assert passes == PASSES
    assert saved == [f"row written before pass {n}" for n in range(1, PASSES + 1)]
    # And the damaged sidecar is repaired with the live reading.
    on_disk = json.loads((config / "context_snapshots.json").read_text(encoding="utf-8"))
    assert on_disk[KEY]["pct"] == 42.0
