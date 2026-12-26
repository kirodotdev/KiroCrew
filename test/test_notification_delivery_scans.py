"""A notification delivery's in-memory work stays linear in the held notes.

Every delivery runs the expiry sweep over the held notes, and a keyed note's
commit finds its place among them. Counts calls to the repo's own timestamp parser
and the steps taken over the held snapshot, not file opens, so Windows counts the
same.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.dashboard import state as state_facade
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.state_parts import notification_log

_SIZES = [50, 200, 1000]
_DAY = "2026-12-04"
_TTL = 1
# Every _note timestamp falls on _DAY, so a day later any _TTL has elapsed.
_AFTER_EVERY_NOTE = datetime.fromisoformat(_DAY).replace(tzinfo=timezone.utc).timestamp() + 86400


def _note(i: int, **extra) -> dict:
    return {
        "kind": "agent",
        "source": "system",
        "channel": "system.agent",
        "priority": "default",
        "title": f"step {i} finished",
        "body": "done",
        "ts": f"{_DAY}T{i // 3600 % 24:02d}:{i // 60 % 60:02d}:{i % 60:02d}.{i % 1000:03d}+00:00",
        **extra,
    }


def _held(pushed: int) -> list[dict]:
    """The notes the bell holds after *pushed* deliveries: the newest, up to its cap."""
    return [_note(i) for i in range(pushed)][-notification_log._MAX_PERSISTED_NOTIFICATIONS :]


@pytest.mark.parametrize("pushed", _SIZES)
def test_the_sweep_parses_only_the_timestamps_that_can_expire(pushed):
    held = _held(pushed)
    held[0] = {**held[0], "priority": "passive", "ttl": _TTL}
    count = len(held)
    # Patched through the facade, which mirrors the name onto every module that binds it.
    with patch.object(
        state_facade, "_note_ts_epoch", wraps=notification_log._note_ts_epoch
    ) as parsed:
        removed = notification_log.sweep_expired_notifications(held, now=_AFTER_EVERY_NOTE)
    assert removed == 1
    assert parsed.call_count <= 1, (
        f"one delivery's sweep parsed {parsed.call_count} timestamps for {count} held"
        " notes; only the one passive note with a ttl can expire"
    )


def test_the_sweep_still_keeps_a_passive_note_whose_timestamp_does_not_parse():
    passive = _note(0, priority="passive", ttl=_TTL, ts="not a time")  # flake-ok: data, now= pinned
    held = [passive, _note(1)]
    assert notification_log.sweep_expired_notifications(held, now=_AFTER_EVERY_NOTE) == 0
    assert len(held) == 2


class _CountingList(list):
    def __init__(self, rows):
        super().__init__(rows)
        self.steps = 0

    def __iter__(self):
        for item in super().__iter__():
            self.steps += 1
            yield item


@pytest.mark.parametrize("pushed", _SIZES)
def test_a_keyed_commit_walks_the_held_snapshot_once(monkeypatch, tmp_path, pushed):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    state = DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    held = _held(pushed)
    state._notification_log[:] = held
    snapshot = _CountingList(held)
    arrival = _note(99_999, key="status")
    state._notification_coordinator._commit_replacement(state, arrival, snapshot, [])
    assert state._notification_log[-1] is arrival
    assert snapshot.steps <= len(held), (
        f"committing one keyed note among {len(held)} held notes walked the held snapshot"
        f" {snapshot.steps} times; one pass is {len(held)}"
    )
