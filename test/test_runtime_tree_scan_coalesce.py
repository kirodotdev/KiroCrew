"""Descendant passes asked for while one runs collapse into one queued pass (on).

Every session start and turn end on a shared engine asks for a walk of its whole
tree; a 1000-step workflow asked twice a step, 15% of the gateway's CPU.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew.acp.runtime_tree_kill import _record_tree_in_background, wait_tree_recorded
from kiro_crew.testing.wait import finished


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_asks_during_a_pass_run_one_more_pass_after_it():
    gate = asyncio.Event()
    walks: list[str] = []

    async def snapshot(*, retry_when_empty=False):
        walks.append("start")
        if len(walks) == 1:
            await finished(gate.wait(), "gate.wait()")

    rt = SimpleNamespace(_snapshot_descendants=snapshot)
    _record_tree_in_background(rt)
    await asyncio.sleep(0)
    for _ in range(5):
        _record_tree_in_background(rt)
    gate.set()
    assert await finished(wait_tree_recorded(rt), "wait_tree_recorded(rt)")
    assert walks == ["start", "start"]
    # Once idle, the next ask walks again.
    _record_tree_in_background(rt)
    assert await finished(wait_tree_recorded(rt), "wait_tree_recorded(rt)")
    assert len(walks) == 3


@pytest.mark.asyncio
async def test_off_every_ask_starts_its_own_pass_as_on_main(monkeypatch):
    """Off (row 4.72), two asks while a pass runs start two more passes, as main."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    gate = asyncio.Event()
    walks: list[str] = []

    async def snapshot(*, retry_when_empty=False):
        walks.append("start")
        await finished(gate.wait(), "gate.wait()")

    rt = SimpleNamespace(_snapshot_descendants=snapshot)
    for _ in range(3):
        _record_tree_in_background(rt)
    await asyncio.sleep(0)
    assert walks == ["start", "start", "start"]
    gate.set()
    assert await finished(wait_tree_recorded(rt), "wait_tree_recorded(rt)")
