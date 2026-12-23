"""Waiting leases are served first come, first served, whatever each one asks for.

Spec: ``docs/system-specs/modules/kirocrew-server.md`` section 4, Runner pools.

Each test frees a slot and asks for a new lease in one synchronous stretch (the
store calls never yield), so the background sweep cannot place the waiting
lease first: the request path alone has to keep the line.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from kirocrew_server_pool_helpers import LINUX, MAC, World, enroll_token, world

from kiro_crew.kirocrew_server.pools.leases import END_RELEASED
from kiro_crew.kirocrew_server.store import Member


async def _pool(w: World, name: str) -> str:
    status, body, _ = await w.admin.post(
        "/api/v1/admin/pools", {"name": name, "settings": {"everyone": True}}
    )
    assert status == 201, body
    return str(body["pool"]["id"])


async def _runner(w: World, pool_id: str, name: str, facts: Any) -> None:
    token = await enroll_token(w, pool_id)
    await w.enroll(token["secret"], name, facts)


def _ada(w: World) -> Member:
    return w.ctx.store.members_by_email("ada@corp.example")[0]


async def _ask(w: World, pools: list[str], **requires: Any) -> str:
    """A lease for Ada, one tick of the clock after the last, so the line is strict."""
    w.clock.now += 1
    made = await w.leases.request(_ada(w), kind="workspace", pools=pools, requires=requires or None)
    return made.lease.id


def _state(w: World, lease_id: str) -> str:
    lease = w.ctx.store.runner_lease(lease_id)
    assert lease is not None
    return lease.state


def _free(w: World, lease_id: str) -> None:
    lease = w.ctx.store.runner_lease(lease_id)
    assert lease is not None
    w.leases._end(lease, END_RELEASED, "test")


@pytest.mark.asyncio
async def test_a_freed_slot_goes_to_the_oldest_waiting_lease_not_the_next_ask(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await _pool(w, "Build")
        await _runner(w, pool, "linux-1", LINUX)
        first = await _ask(w, [pool])
        await _ask(w, [pool])
        waiting = await _ask(w, [pool])
        assert _state(w, waiting) == "waiting"

        _free(w, first)
        w.clock.now += 1
        made = await w.leases.request(_ada(w), kind="workspace", pools=[pool])

        assert _state(w, waiting) == "starting"
        assert made.lease.state == "waiting"
        assert [s.outcome for s in made.plan.steps] == ["full"]


@pytest.mark.asyncio
async def test_a_waiting_lease_no_free_runner_fits_does_not_hold_up_one_that_fits(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await _pool(w, "Build")
        await _runner(w, pool, "linux-1", LINUX)
        await _runner(w, pool, "mac-1", MAC)
        await _ask(w, [pool], os="macos")
        await _ask(w, [pool], os="macos")
        mac = await _ask(w, [pool], os="macos")
        assert _state(w, mac) == "waiting"

        linux = await _ask(w, [pool], os="linux")

        assert _state(w, linux) == "starting"
        assert _state(w, mac) == "waiting"


@pytest.mark.asyncio
async def test_the_line_follows_shared_pools_from_one_lease_to_the_next(
    tmp_path: Path,
) -> None:
    """An older lease keeps its turn on a pool a younger one reaches only through a third."""
    async with world(tmp_path) as w:
        a = await _pool(w, "Pool A")
        b = await _pool(w, "Pool B")
        await _runner(w, a, "a-1", LINUX)
        await _runner(w, b, "b-1", LINUX)
        in_a = [await _ask(w, [a]) for _ in range(2)]
        in_b = [await _ask(w, [b]) for _ in range(2)]
        oldest = await _ask(w, [a])
        either = await _ask(w, [a, b])
        assert _state(w, oldest) == _state(w, either) == "waiting"

        _free(w, in_a[0])
        _free(w, in_b[0])
        newest = await _ask(w, [b])

        # Without the chain, ``either`` would take A ahead of ``oldest`` and
        # ``newest`` would take B ahead of ``either``.
        assert _state(w, oldest) == "starting"
        assert _state(w, either) == "starting"
        assert _state(w, newest) == "waiting"
        lease = w.ctx.store.runner_lease(either)
        assert lease is not None and lease.pool_id == b
