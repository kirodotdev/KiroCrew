"""A member's connected desktop runs their own work from the server (the desktops' pool).

A desktop registers with the member's own sign-in, serves the desktops' pool,
and takes only its own member's leases; no one else sees or reaches it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from kirocrew_server_helpers import Browser
from kirocrew_server_pool_helpers import LINUX, World, world

from kiro_crew.kirocrew_server.store import StoreError

pytestmark = pytest.mark.asyncio


async def _register(browser: Browser, name: str = "ada-pc", **extra: Any) -> dict[str, Any]:
    status, body, _ = await browser.post(
        "/api/v1/me/desktops", {"name": name, "facts": LINUX, **extra}
    )
    assert status == 201, body
    return dict(body)


async def _desktop_pool(w: World, browser: Browser) -> dict[str, Any]:
    _s, listed, _ = await browser.get("/api/v1/compute")
    return next(p for p in listed["choices"] if p["desktop"])


async def test_a_desktop_serves_only_its_own_members_leases(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        bob = Browser(w.client)
        await bob.dev_login("bob@corp.example", "Bob")
        mine = await _register(w.ada)
        assert mine["runner_token"].startswith("pcr_")
        await w.poll(mine["runner_token"])

        pool = await _desktop_pool(w, w.ada)
        assert pool["id"] == mine["pool_id"]
        assert [t["label"] for t in pool["targets"]] == ["ada-pc"]
        # Bob has no desktop: the pool is not his to see, and he cannot reach Ada's.
        _s, listed, _ = await bob.get("/api/v1/compute")
        assert pool["id"] not in [p["id"] for p in listed["choices"]]
        status, body, _ = await bob.post(
            "/api/v1/leases", {"kind": "workspace", "pools": [pool["id"]]}
        )
        assert status == 409 and body["error"]["code"] == "unsatisfiable"

        # Ada's agent borrows her desktop for a step: it lands there.
        status, body, _ = await w.ada.post("/api/v1/leases", {"kind": "aux", "pools": [pool["id"]]})
        assert status == 201, body
        assert body["lease"]["runner_id"] == mine["desktop"]["id"]
        work = (await w.poll(mine["runner_token"]))["work"]
        assert [i["action"] for i in work] == ["lease_start"]


async def test_turning_a_desktop_off_ends_its_leases(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        mine = await _register(w.ada)
        await w.poll(mine["runner_token"])
        pool_id = mine["pool_id"]
        _s, body, _ = await w.ada.post("/api/v1/leases", {"kind": "workspace", "pools": [pool_id]})
        lease_id = body["lease"]["id"]

        status, _b, _ = await w.ada.request(
            "DELETE", f"/api/v1/me/desktops/{mine['desktop']['id']}"
        )
        assert status == 204
        w.leases.sweep()
        _s, body, _ = await w.ada.get(f"/api/v1/leases/{lease_id}")
        assert body["lease"]["state"] == "failed"
        status, _b = await w.runner_call("/runner/v1/poll", mine["runner_token"], {"wait": 0})
        assert status == 401
        _s, listed, _ = await w.ada.get("/api/v1/me/desktops")
        assert listed["desktops"] == []


async def test_a_disabled_members_desktop_stops(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        mine = await _register(w.ada)
        member = w.ctx.store.desktop_runners(w.ctx.store.runner(mine["desktop"]["id"]).owner_id)
        assert len(member) == 1
        w.ctx.store.set_member_status(member[0].owner_id, "disabled")
        status, _b = await w.runner_call("/runner/v1/poll", mine["runner_token"], {"wait": 0})
        assert status == 401


async def test_registering_again_replaces_and_the_count_is_capped(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        first = await _register(w.ada, "pc-1")
        again = await _register(w.ada, "pc-1")
        assert again["desktop"]["id"] != first["desktop"]["id"]
        status, _b = await w.runner_call("/runner/v1/poll", first["runner_token"], {"wait": 0})
        assert status == 401
        for name in ("pc-2", "pc-3", "pc-4"):
            await _register(w.ada, name)
        status, body, _ = await w.ada.post("/api/v1/me/desktops", {"name": "pc-5"})
        assert status == 409 and body["error"]["code"] == "desktop_limit"


async def test_the_desktop_pool_holds_no_shared_folder_and_stays(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        mine = await _register(w.ada)
        status, body, _ = await w.ada.post(
            "/api/v1/folders", {"name": "Notes", "pool_id": mine["pool_id"]}
        )
        assert status == 400 and body["error"]["code"] == "desktop_pool"
        status, body, _ = await w.admin.request("DELETE", f"/api/v1/admin/pools/{mine['pool_id']}")
        assert status == 409
        with pytest.raises(StoreError):
            w.ctx.store.delete_pool(mine["pool_id"])
        _s, pools, _ = await w.admin.get("/api/v1/admin/pools")
        desktops = next(p for p in pools["pools"] if p["id"] == mine["pool_id"])
        assert desktops["desktop"] is True
        assert [r["owner_id"] for r in desktops["runners"]] != [None]


async def test_the_desktop_pool_takes_no_runner_token(tmp_path: Path) -> None:
    """A runner enrolled there would be no one's desktop, open to every member's work."""
    async with world(tmp_path) as w:
        mine = await _register(w.ada)
        for kind in ("enroll", "scale"):
            status, body, _ = await w.admin.post(
                f"/api/v1/admin/pools/{mine['pool_id']}/tokens", {"kind": kind}
            )
            assert status == 400 and body["error"]["code"] == "fixed_pool"


async def test_a_bad_name_is_refused(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        status, body, _ = await w.ada.post("/api/v1/me/desktops", {"name": "../x"})
        assert status == 400 and body["error"]["code"] == "invalid_name"
