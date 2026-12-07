"""The daily retention prune runs on a gateway that is restarted every day.

The heartbeat counts ticks in memory, from 0 at each start. Pruning only on
"tick % _PRUNE_TICKS == 0" therefore meant once per 24 hours of UPTIME: a gateway
restarted at least once a day, as a laptop's is, never reached it, and neither
``memory.history_max_days`` nor the security event log's age retention was ever
enforced. The prune now runs ``_PRUNE_OFFSET`` ticks into each start and every
``_PRUNE_TICKS`` after that.

The beats are driven directly, the way ``_loop`` does: no test here waits out an
interval.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import kiro_crew.heartbeat as hb_mod
from kiro_crew.heartbeat import HeartbeatService


@pytest.fixture
def pruned(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[int]]:
    """The ticks on which each prune ran, by name."""
    seen: dict[str, list[int]] = {"history": [], "sel": []}
    monkeypatch.setattr(hb_mod.KiroCrewConfig, "load", classmethod(lambda cls: MagicMock()))
    fake_sel = MagicMock()
    monkeypatch.setattr(hb_mod, "sel", lambda: fake_sel)
    monkeypatch.setattr(HeartbeatService, "_schedule_memory_backup", lambda self: None)
    seen["_sel"] = fake_sel  # type: ignore[assignment]
    return seen


async def _run(pruned: dict[str, list[int]], beats: int) -> None:
    """One gateway process: a fresh service beaten *beats* times."""
    memory = MagicMock()
    memory.rebuild_index.return_value = 0
    svc = HeartbeatService(memory=memory, on_task=None)
    svc._processing = True  # HEARTBEAT.md processing is not under test
    fake_sel = pruned["_sel"]
    memory.prune_history.side_effect = lambda **_kw: pruned["history"].append(svc._tick)
    fake_sel.prune.side_effect = lambda: pruned["sel"].append(svc._tick)  # type: ignore[attr-defined]
    for _ in range(beats):
        svc._tick += 1
        await svc._beat()


@pytest.mark.asyncio
async def test_a_gateway_restarted_every_day_still_prunes(pruned) -> None:
    for _day in range(3):
        await _run(pruned, hb_mod._PRUNE_TICKS - 1)  # 23 h 59 min of beats, then a restart

    assert pruned["history"] == [hb_mod._PRUNE_OFFSET] * 3
    assert pruned["sel"] == [hb_mod._PRUNE_OFFSET] * 3


@pytest.mark.asyncio
async def test_a_gateway_that_stays_up_prunes_once_a_day(pruned) -> None:
    await _run(pruned, 2 * hb_mod._PRUNE_TICKS + hb_mod._PRUNE_OFFSET)

    expected = [hb_mod._PRUNE_OFFSET + day * hb_mod._PRUNE_TICKS for day in range(3)]
    assert pruned["history"] == expected
    assert pruned["sel"] == expected


@pytest.mark.asyncio
async def test_the_prune_is_not_on_the_first_beat_or_the_backup_tick(pruned) -> None:
    await _run(pruned, hb_mod._PRUNE_OFFSET - 1)
    assert pruned["history"] == [] and pruned["sel"] == []
    # a start already schedules the backup on its first beat, and then at its offset
    assert hb_mod._PRUNE_OFFSET not in (1, hb_mod._MEMORY_BACKUP_OFFSET)
    assert 1 < hb_mod._PRUNE_OFFSET < hb_mod._MEMORY_BACKUP_OFFSET
