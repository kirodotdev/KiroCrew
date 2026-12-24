"""Compute groups: runner pools shared with people under one name, split by kind of runner.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Compute groups".
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import pytest
from kirocrew_server_helpers import Clock
from kirocrew_server_pool_helpers import (
    LINUX,
    MAC,
    default_group,
    enroll_token,
    pool_of,
    share_with,
    world,
)

from kiro_crew.kirocrew_server.pools import compute_groups
from kiro_crew.kirocrew_server.store import Store


def test_the_default_group_is_made_once(tmp_path: Path) -> None:
    store = Store.open(tmp_path, clock=Clock())
    try:
        store.ensure_static_pool()
        store.ensure_default_compute_group()
        [group] = store.compute_groups()
        assert (group.name, group.all_pools, group.everyone) == ("Default", True, True)

        # Once made, never again: an admin may remove Default for good.
        store.delete_compute_group(group.id)
        store.ensure_default_compute_group()
        assert store.compute_groups() == []
    finally:
        store.close()


@pytest.mark.asyncio
async def test_a_fresh_server_shares_every_pool_as_default(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        group = await default_group(w)
        assert group["all_pools"] and group["everyone"] and group["split"]
        pool = await pool_of(w)
        _s, body, _ = await w.admin.get("/api/v1/admin/compute-groups")
        [listed] = body["groups"]
        assert pool["id"] in [p["id"] for p in listed["pools"]]


@pytest.mark.asyncio
async def test_a_group_of_several_kinds_is_offered_split_and_lands_on_its_kind(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w)
        token = await enroll_token(w, pool["id"])
        linux = await w.enroll(token["secret"], "linux-1", LINUX)
        mac = await w.enroll(token["secret"], "mac-1", MAC)
        group = await default_group(w)

        _s, body, _ = await w.ada.get("/api/v1/compute")
        offered = {p["name"]: p for p in body["choices"]}
        # The whole group leads, for work that does not mind its OS; then each kind.
        assert list(offered) == [
            "Default · Any OS",
            "Default · x86_64 · Linux",
            "Default · arm64 · macOS",
        ]
        assert offered["Default · Any OS"]["id"] == group["id"]
        assert offered["Default · Any OS"]["variant"] is None
        mac_choice = offered["Default · arm64 · macOS"]
        assert mac_choice["id"].startswith(group["id"] + "-")
        assert mac_choice["variant"] == {"os": "macos", "arch": "arm64"}
        assert mac_choice["requires"] == {"os": ["macos"], "arch": ["arm64"]}
        assert [t["label"] for t in mac_choice["targets"]] == ["arm64 · macOS 15.1"]
        assert compute_groups.TARGET_RE.fullmatch(mac_choice["id"])

        status, body, _ = await w.ada.post(
            "/api/v1/leases", {"kind": "workspace", "pools": [mac_choice["id"]]}
        )
        assert status == 201, body
        assert body["lease"]["runner_name"] == "mac-1"
        assert body["lease"]["requires"] == {"arch": ["arm64"], "os": ["macos"]}
        status, body, _ = await w.ada.post(
            "/api/v1/compute/preview", {"pools": [offered["Default · x86_64 · Linux"]["id"]]}
        )
        assert status == 200 and body["plan"]["runner"] == linux["runner_id"]

        # Unsplit, the group is one choice that takes either kind.
        await share_with(w, group["id"], split=False)
        _s, body, _ = await w.ada.get("/api/v1/compute")
        assert [(p["id"], p["name"]) for p in body["choices"]] == [(group["id"], "Default")]
        assert body["choices"][0]["runners_online"] == 2
        _s, admin_view, _ = await w.admin.get("/api/v1/admin/compute-groups")
        assert admin_view["groups"][0]["choices"] == [
            {"id": group["id"], "name": "Default", "runners": 2}
        ]
        assert mac["runner_id"]


@pytest.mark.asyncio
async def test_any_os_lands_where_the_most_capacity_is_free(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w)
        token = await enroll_token(w, pool["id"])
        # Named so the pool's own order would pick the Mac first.
        mac = await w.enroll(token["secret"], "a-mac", MAC)
        await w.enroll(token["secret"], "b-linux-1", LINUX)
        await w.enroll(token["secret"], "b-linux-2", LINUX)
        group = await default_group(w)

        status, body, _ = await w.ada.post("/api/v1/compute/preview", {"pools": [group["id"]]})
        assert status == 200 and body["plan"]["runner"] != mac["runner_id"]
        status, body, _ = await w.ada.post(
            "/api/v1/leases", {"kind": "workspace", "pools": [group["id"]]}
        )
        assert status == 201, body
        # Two Linux runners are free to one Mac, so the Mac stays free for work that needs it.
        assert body["lease"]["runner_name"].startswith("b-linux-")
        assert body["lease"]["requires"] == {}
        lease = w.ctx.store.runner_lease(body["lease"]["id"])
        assert lease is not None and lease.balance


@pytest.mark.asyncio
async def test_a_kind_that_is_gone_is_refused_not_placed_elsewhere(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w)
        token = await enroll_token(w, pool["id"])
        await w.enroll(token["secret"], "linux-1", LINUX)
        group = await default_group(w)
        gone = compute_groups.target_id(group["id"], compute_groups.Variant("windows", "arm64"))
        status, body, _ = await w.ada.post("/api/v1/leases", {"kind": "workspace", "pools": [gone]})
        assert status == 409 and body["error"]["code"] == "variant_gone"


@pytest.mark.asyncio
async def test_groups_name_their_pools_and_who_may_use_them(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w)
        token = await enroll_token(w, pool["id"])
        await w.enroll(token["secret"], "linux-1", LINUX)
        default = await default_group(w)
        await share_with(w, default["id"], everyone=False)
        me = w.ctx.store.members_by_email("ada@corp.example")[0]

        status, body, _ = await w.admin.post(
            "/api/v1/admin/compute-groups",
            {
                "name": "Builds",
                "pools": [pool["id"]],
                "everyone": False,
                "members": [{"type": "member", "id": me.id}],
            },
        )
        assert status == 201, body
        builds = body["group"]
        assert builds["pools"] == [{"id": pool["id"], "name": "Build"}]
        assert builds["members"][0]["label"] == "Ada"
        _s, body, _ = await w.ada.get("/api/v1/compute")
        assert [p["name"] for p in body["choices"]] == ["Builds"]

        # Names are unique, a group holds pools, and a desktop is no one's to share.
        status, body, _ = await w.admin.post(
            "/api/v1/admin/compute-groups", {"name": "Builds", "all_pools": True}
        )
        assert status == 400 and body["error"]["code"] == "name_taken"
        status, body, _ = await w.admin.post("/api/v1/admin/compute-groups", {"name": "Empty"})
        assert status == 400 and body["error"]["code"] == "invalid_pools"
        status, body, _ = await w.ada.get("/api/v1/admin/compute-groups")
        assert status == 403

        # A folder on the group keeps it until the folder goes.
        status, body, _ = await w.ada.post(
            "/api/v1/folders", {"name": "Site", "pool_id": builds["id"]}
        )
        assert status == 201, body
        assert body["folder"]["pool_name"] == "Builds"
        status, body, _ = await w.admin.request(
            "DELETE", f"/api/v1/admin/compute-groups/{builds['id']}"
        )
        assert status == 409 and body["error"]["code"] == "group_in_use"
        status, _b, _h = await w.admin.request(
            "DELETE", f"/api/v1/admin/compute-groups/{default['id']}"
        )
        assert status == 204
    actions = {e.action for e in w.ctx.store.audit_entries()}
    assert {"compute_group.create", "compute_group.update", "compute_group.delete"} <= actions


@pytest.mark.asyncio
async def test_a_borrow_skips_a_groups_pools_that_lend_nothing(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, aux={"enabled": False})
        token = await enroll_token(w, pool["id"])
        await w.enroll(token["secret"], "linux-1", LINUX)
        group = await default_group(w)
        await share_with(w, group["id"], all_pools=False, pools=[pool["id"]])
        status, body, _ = await w.ada.post(
            "/api/v1/leases", {"kind": "aux", "pools": [group["id"]]}
        )
        assert status == 403 and body["error"]["code"] == "aux_disabled"
        status, body, _ = await w.ada.post(
            "/api/v1/leases", {"kind": "workspace", "pools": [group["id"]]}
        )
        assert status == 201, body


@pytest.mark.asyncio
async def test_a_group_caps_how_long_a_lease_stays_once_work_stops(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w)
        token = await enroll_token(w, pool["id"])
        await w.enroll(token["secret"], "linux-1", LINUX)
        await w.enroll(token["secret"], "linux-2", LINUX)
        await w.enroll(token["secret"], "linux-3", LINUX)
        group = await default_group(w)
        changed = await share_with(w, group["id"], max_idle_minutes=10)
        assert changed["max_idle_minutes"] == 10
        _s, body, _ = await w.ada.get("/api/v1/compute")
        assert body["choices"][0]["idle_minutes"] == 10

        async def idle(asked: Optional[int]) -> int:
            req: dict[str, Any] = {"kind": "workspace", "pools": [group["id"]]}
            if asked is not None:
                req["idle_minutes"] = asked
            status, body, _ = await w.ada.post("/api/v1/leases", req)
            assert status == 201, body
            return int(body["lease"]["idle_minutes"])

        # The pool's 30 minutes, the group's 10 and the person's own: the shortest wins.
        assert await idle(None) == 10
        assert await idle(5) == 5
        assert await idle(60) == 10


@pytest.mark.asyncio
async def test_a_lease_that_waited_takes_the_rules_of_the_pool_it_lands_on(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        full = await pool_of(w, hold={"minutes": 60}, idle_minutes=30)
        second = {"minutes": 0, "max_minutes": 5}
        status, body, _ = await w.admin.post(
            "/api/v1/admin/pools",
            {"name": "Cloud", "settings": {"hold": second, "idle_minutes": 7}},
        )
        assert status == 201, body
        cloud = body["pool"]

        async def ask(**asked: Any) -> str:
            pools = [full["id"], cloud["id"]]
            status, body, _ = await w.ada.post(
                "/api/v1/leases", {"kind": "workspace", "pools": pools, **asked}
            )
            assert status == 201 and body["lease"]["state"] == "waiting", body
            return str(body["lease"]["id"])

        asleep = await enroll_token(w, full["id"])
        await w.enroll(asleep["secret"], "off", LINUX)
        w.pass_time(3600)
        plain, chosen = await ask(), await ask(hold_minutes=45, idle_minutes=3)
        token = await enroll_token(w, cloud["id"])
        await w.enroll(token["secret"], "cloud-1", LINUX)
        w.leases.sweep()

        for lease_id, hold, idle in ((plain, 0, 7), (chosen, 5, 3)):
            lease = w.ctx.store.runner_lease(lease_id)
            assert lease is not None and lease.pool_id == cloud["id"]
            assert (lease.hold_minutes, lease.idle_minutes) == (hold, idle)
