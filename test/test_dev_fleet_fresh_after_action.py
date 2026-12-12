"""A ``fresh=1`` fleet read sent after an action must not answer with an older build.

Every row action (pod up, pod down, restart, sync, make live, create) ends with
``GET /fleet?fresh=1`` so the row shows what the action did. The poll's own
background rebuild may already be in flight then, and that build read git and the
service manager BEFORE the action finished. Answering the fresh read with it (and
caching it) shows the pre-action row until two more polls have passed.
"""

from __future__ import annotations

import asyncio

import pytest

import kiro_crew.apps.builtins.dev_fleet.server as mod
from kiro_crew.apps.builtins.dev_fleet import fleet_state as fleet_state_mod
from kiro_crew.testing.wait import await_until


@pytest.fixture
def _clean_fleet_cache():
    saved = dict(mod._FLEET_CACHE)
    saved_inflight = fleet_state_mod._FLEET_INFLIGHT
    saved_begun = fleet_state_mod._FLEET_INFLIGHT_BEGUN
    saved_epoch = fleet_state_mod._FLEET_EPOCH
    saved_tombs = dict(fleet_state_mod._FLEET_TOMBSTONES)
    mod._FLEET_CACHE.update({"data": None, "ts": 0.0})
    fleet_state_mod._FLEET_INFLIGHT = None
    fleet_state_mod._FLEET_INFLIGHT_BEGUN = False
    fleet_state_mod._FLEET_EPOCH = 0
    fleet_state_mod._FLEET_TOMBSTONES = {}
    try:
        yield
    finally:
        mod._FLEET_CACHE.clear()
        mod._FLEET_CACHE.update(saved)
        fleet_state_mod._FLEET_INFLIGHT = saved_inflight
        fleet_state_mod._FLEET_INFLIGHT_BEGUN = saved_begun
        fleet_state_mod._FLEET_EPOCH = saved_epoch
        fleet_state_mod._FLEET_TOMBSTONES = saved_tombs


@pytest.mark.asyncio
async def test_fresh_read_after_pod_up_does_not_answer_with_the_build_that_predates_it(
    _clean_fleet_cache, monkeypatch
):
    pod = {"running": False}
    first_build_read = asyncio.Event()
    release_first = asyncio.Event()
    builds = 0

    async def _build():
        nonlocal builds
        builds += 1
        # What the service manager says when this build looks.
        seen = pod["running"]
        if builds == 1:
            first_build_read.set()
            await release_first.wait()
        return {"worktrees": [{"name": "wt-a", "running": seen}]}

    monkeypatch.setattr(fleet_state_mod, "_build_fleet", _build)

    # The 12 s poll found the snapshot past its TTL and started a rebuild.
    background = fleet_state_mod._fleet_rebuild_task()
    await await_until(first_build_read)

    # Pod up finishes while that build is still out; the page sends fresh=1.
    pod["running"] = True
    fresh = asyncio.create_task(fleet_state_mod._fleet_refresh(after_action=True))
    release_first.set()
    served = await await_until(fresh)
    await await_until(background)

    assert served["worktrees"][0]["running"] is True, served
    assert builds == 2
    assert mod._FLEET_CACHE["data"]["worktrees"][0]["running"] is True


@pytest.mark.asyncio
async def test_fresh_reads_sent_together_still_share_one_build(_clean_fleet_cache, monkeypatch):
    calls = 0
    gate = asyncio.Event()

    async def _build():
        nonlocal calls
        calls += 1
        await gate.wait()
        return {"worktrees": [{"name": "main"}]}

    monkeypatch.setattr(fleet_state_mod, "_build_fleet", _build)
    waiters = [
        asyncio.create_task(fleet_state_mod._fleet_refresh(after_action=True)) for _ in range(4)
    ]
    gate.set()
    await await_until(asyncio.gather(*waiters))
    assert calls == 1


@pytest.mark.asyncio
async def test_fresh_read_answers_from_the_next_build_when_the_older_one_fails(
    _clean_fleet_cache, monkeypatch
):
    first_build_read = asyncio.Event()
    release_first = asyncio.Event()
    builds = 0

    async def _build():
        nonlocal builds
        builds += 1
        if builds == 1:
            first_build_read.set()
            await release_first.wait()
            raise RuntimeError("git worktree list failed")
        return {"worktrees": [{"name": "wt-a"}]}

    monkeypatch.setattr(fleet_state_mod, "_build_fleet", _build)

    background = fleet_state_mod._fleet_rebuild_task()
    await await_until(first_build_read)
    fresh = asyncio.create_task(fleet_state_mod._fleet_refresh(after_action=True))
    release_first.set()
    served = await await_until(fresh)
    with pytest.raises(RuntimeError):
        await await_until(background)

    assert served == {"worktrees": [{"name": "wt-a"}]}
    assert builds == 2


@pytest.mark.asyncio
async def test_a_cold_load_still_joins_the_build_already_reading(_clean_fleet_cache, monkeypatch):
    """Only the post-action read waits for a newer build. The first page load
    after boot (no cache yet) shares the warm build that is already reading."""
    first_build_read = asyncio.Event()
    release_first = asyncio.Event()
    builds = 0

    async def _build():
        nonlocal builds
        builds += 1
        first_build_read.set()
        await release_first.wait()
        return {"worktrees": [{"name": "main"}]}

    monkeypatch.setattr(fleet_state_mod, "_build_fleet", _build)

    warm = fleet_state_mod._fleet_rebuild_task()
    await await_until(first_build_read)
    cold = asyncio.create_task(fleet_state_mod._fleet_cached())
    release_first.set()
    served = await await_until(cold)
    await await_until(warm)

    assert served == {"worktrees": [{"name": "main"}]}
    assert builds == 1
