"""A provider's fault costs at most the sandbox it is about, never the others' files.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Cloud sandbox pools".
"""

from __future__ import annotations

from pathlib import Path

import pytest
from kirocrew_server_cloud_helpers import FakeProvider
from test_kirocrew_server_cloud_suspend import Cloud, cloud_pool

from kiro_crew.kirocrew_server.pools import cloud_sandboxes as cloud
from kiro_crew.kirocrew_server.pools.cloud_e2b import ProviderError
from kiro_crew.kirocrew_server.pools.leases import ONLINE_SECONDS, RUNNER_LOST_SECONDS


async def _busy_a_while(c: Cloud, seconds: float) -> None:
    """The pool's runners go on polling and its passes go on, for ``seconds``."""
    for _ in range(int(seconds // 30)):
        c.w.pass_time(30)
        for box_id in c.agents:
            await c.cycle(box_id)
        await c.service.pass_once()
        c.w.leases.sweep()


@pytest.mark.asyncio
async def test_one_list_that_leaves_a_sandbox_out_does_not_end_its_chat(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path) as c:
        lease_id, _ = await c.ask()
        box_id = c.box_of(lease_id)
        await _busy_a_while(c, 180)

        # A service that is restarting answers, and names none of its sandboxes.
        c.fake.denied.add(box_id)
        await c.service.pass_once()
        c.fake.denied.clear()
        await _busy_a_while(c, 60)
        assert c.lease(lease_id).state == "active" and c.fake.killed == []

        # Gone for good is still believed, once it was said for long enough.
        c.fake.boxes.pop(box_id)
        await c.passes(cloud.ABSENT_SECONDS)
        c.w.leases.sweep()
        assert c.lease(lease_id).end_reason == "runner_lost"


@pytest.mark.asyncio
async def test_a_sandbox_that_cannot_be_stopped_or_kept_leaves_the_others_alive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with cloud_pool(tmp_path) as c:
        ended, _ = await c.ask()
        stuck, _ = await c.ask()
        fine, _ = await c.ask()
        ended_box, stuck_box, fine_box = (c.box_of(i) for i in (ended, stuck, fine))

        async def _kill(_self: FakeProvider, sandbox_id: str) -> None:
            raise ProviderError("the provider answered 500", 500)

        async def _extend(self: FakeProvider, sandbox_id: str, seconds: int) -> None:
            if sandbox_id == stuck_box:
                raise ProviderError("the provider answered 503", 503)
            self.extended.append(sandbox_id)

        monkeypatch.setattr(FakeProvider, "kill", _kill)
        monkeypatch.setattr(FakeProvider, "extend", _extend)
        await c.w.ada.request("DELETE", f"/api/v1/leases/{ended}")
        await _busy_a_while(c, cloud.KEEPALIVE_SECONDS * 0.8)
        assert fine_box in c.fake.extended
        assert ended_box in c.fake.boxes
        # And the admin is told.
        assert "answered 50" in c.service.status[c.pool_id].error


@pytest.mark.asyncio
async def test_a_busy_sandbox_whose_runner_goes_quiet_has_as_long_as_any_runner(
    tmp_path: Path,
) -> None:
    async with cloud_pool(tmp_path) as c:
        lease_id, _ = await c.ask()
        box_id = c.box_of(lease_id)
        await c.passes(ONLINE_SECONDS + 60)
        assert c.fake.killed == []
        await c.cycle(box_id)
        c.w.leases.sweep()
        assert c.lease(lease_id).state == "active"

        await c.passes(RUNNER_LOST_SECONDS + 60)
        assert c.fake.killed == [box_id]
