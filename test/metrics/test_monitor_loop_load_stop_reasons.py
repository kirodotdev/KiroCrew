"""A loop the boot load stops is counted under the reason it was stopped for.

``_load`` deactivates two kinds of row itself and stamps each with a reason
constant of ``autonudge_service/model.py``: a loop a restart caught mid-delivery
(``interrupted_cycle``) and a row changed outside the gateway since its last save
(``unverified_row``). The stop baseline is taken from the rows active on disk, so
the repair commit records each as a stop (``store_loader.py``). The counter must
report that stop under its own closed value, as the module docstring and
``docs/system-specs/modules/metrics.md`` promise for every ``*_REASON`` constant,
not as ``other``.

Driven through the real service, store, loader and commit point. No clock is
waited on: the first fire is held on an ``asyncio.Event`` and the store files are
copied while it is held, which is the state a gateway that died mid-delivery
leaves on disk.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from unittest.mock import patch

import pytest

from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service import model as loop_model
from kiro_crew.metrics import monitor_loops as ml


class _CapturingRecorder:
    def __init__(self) -> None:
        self.counters: list[dict] = []

    def counter(self, name, value=1, *, attrs=None, **kwargs) -> None:
        self.counters.append({"name": name, "value": value, "attrs": dict(attrs or {})})

    def histogram(self, name, value, **kwargs) -> None:  # pragma: no cover - unused
        pass


@pytest.fixture
def rec():
    r = _CapturingRecorder()
    with patch("kiro_crew.metrics.provider.get_recorder", return_value=r):
        yield r


@pytest.fixture(autouse=True)
def _autonudge_enabled(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


def _stops(rec) -> list[dict]:
    return [c["attrs"] for c in rec.counters if c["name"] == ml.LOOPS_STOPPED]


@pytest.mark.asyncio
async def test_a_restart_mid_delivery_is_counted_as_an_interrupted_cycle(rec, tmp_path):
    live = tmp_path / "live"
    after_crash = tmp_path / "after_crash"
    live.mkdir()
    first = AutoNudgeService(base_dir=live)
    await first.start()
    loop = await first.add(slot_key="chat-1-123", message="go", idle_secs=3600)

    entered = asyncio.Event()
    release = asyncio.Event()

    async def _held_fire(_loop):
        entered.set()
        await release.wait()
        return True

    first._on_fire = _held_fire
    claimed_cycle = loop.cycle_count + 1
    tick = asyncio.create_task(first._timer(loop, delay=0))
    try:
        await asyncio.wait_for(entered.wait(), timeout=60)
        # The cycle claim is on disk and the turn has not settled: the files a
        # gateway that died here leaves behind.
        shutil.copytree(live, after_crash)
    finally:
        release.set()
        await asyncio.wait_for(tick, timeout=60)
        first.stop()
    assert (
        json.loads((after_crash / "autonudge.json").read_text())["loops"][0].get("inflight_cycle")
        == claimed_cycle
    )

    rec.counters.clear()
    restarted = AutoNudgeService(base_dir=after_crash)
    await restarted.start()
    try:
        held = restarted._loops[loop.id]
        assert held.active is False
        assert held.stopped_reason == loop_model.INTERRUPTED_CYCLE_REASON
    finally:
        restarted.stop()

    stops = _stops(rec)
    assert len(stops) == 1
    assert stops[0]["reason"] == "interrupted_cycle"
    assert stops[0]["ended_by"] == "error"


@pytest.mark.asyncio
async def test_a_row_edited_outside_the_gateway_is_counted_as_unverified(rec, tmp_path):
    first = AutoNudgeService(base_dir=tmp_path)
    await first.start()
    loop = await first.add(slot_key="chat-1-123", message="go", idle_secs=3600)
    first.stop()
    store = tmp_path / "autonudge.json"
    data = json.loads(store.read_text())
    data["loops"][0]["message"] = "edited by hand while the gateway was down"
    store.write_text(json.dumps(data))
    # A record without sealed copies, as a build before the seal wrote it: nothing to
    # restore the edited row from, so it loads stopped.
    record = tmp_path / ".vault" / "autonudge-row-digests.json"
    sealed = json.loads(record.read_text())
    sealed.pop("rows", None)
    record.write_text(json.dumps(sealed))

    rec.counters.clear()
    restarted = AutoNudgeService(base_dir=tmp_path)
    await restarted.start()
    try:
        held = restarted._loops[loop.id]
        assert held.active is False
        assert held.stopped_reason == loop_model.UNVERIFIED_ROW_REASON
    finally:
        restarted.stop()

    stops = _stops(rec)
    assert len(stops) == 1
    assert stops[0]["reason"] == "unverified_row"
    assert stops[0]["ended_by"] == "error"
