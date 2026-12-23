"""Groups an admin keeps by hand on a Kiro Crew Server, beside the provider's.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Groups kept on the server".
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from kirocrew_server_helpers import Browser, Clock, add_member
from kirocrew_server_pool_helpers import (
    LINUX,
    World,
    enroll_token,
    pool_of,
    share_with,
    world,
)

from kiro_crew.kirocrew_server.store import Store, StoreError

_PATH = "/api/v1/admin/groups"


class _Ctx:
    def __init__(self, store: Store) -> None:
        self.store = store


def test_a_member_holds_the_servers_groups_beside_the_providers(tmp_path: Path) -> None:
    store = Store.open(tmp_path, clock=Clock())
    try:
        ada = add_member(_Ctx(store), "ada@corp.example", groups=("eng",))
        group = store.create_member_group(" Design  team ", member_ids=[ada.id], created_by="x")
        assert group.name == "Design team" and group.key == "local:Design team"
        me = store.member(ada.id)
        assert me is not None
        assert me.groups == ("eng",) and me.local_groups == ("Design team",)
        assert me.group_keys == ("corp:eng", "local:Design team")
        # A sign-in refreshes the provider's groups and leaves the server's alone.
        store.upsert_member(
            provider="corp",
            issuer=me.issuer,
            subject=me.subject,
            email=me.email,
            name=me.name,
            groups=("ops",),
            make_admin=False,
        )
        again = store.member(ada.id)
        assert again is not None and again.group_keys == ("corp:ops", "local:Design team")
        # Names are unique whatever their case, and never blank.
        with pytest.raises(StoreError) as taken:
            store.create_member_group("design TEAM", created_by="x")
        assert taken.value.code == "name_taken"
        with pytest.raises(StoreError):
            store.create_member_group("  ", created_by="x")
        with pytest.raises(StoreError) as nobody:
            store.create_member_group("Ghosts", member_ids=["m-" + "a" * 26], created_by="x")
        assert nobody.value.code == "unknown_person"
    finally:
        store.close()


def test_a_rename_carries_its_grants_and_a_delete_takes_them(tmp_path: Path) -> None:
    store = Store.open(tmp_path, clock=Clock())
    try:
        ada = add_member(_Ctx(store), "ada@corp.example")
        pool = store.create_pool("Build", {"everyone": False}, "system")
        group = store.create_member_group("Design", member_ids=[ada.id], created_by="x")
        store.set_pool_members(pool.id, [("group", "local:Design"), ("group", "corp:Design")])

        store.update_member_group(group.id, name="Designers")
        assert {m.grantee for m in store.pool_members(pool.id)} == {
            "local:Designers",
            "corp:Design",
        }
        renamed = store.member(ada.id)
        assert renamed is not None and renamed.local_groups == ("Designers",)

        store.delete_member_group(group.id)
        # A provider's group of the same name keeps its grant.
        assert [m.grantee for m in store.pool_members(pool.id)] == ["corp:Design"]
        gone = store.member(ada.id)
        assert gone is not None and gone.local_groups == ()
        # A new group of the old name starts with nothing.
        store.create_member_group("Designers", created_by="x")
        assert [m.grantee for m in store.pool_members(pool.id)] == ["corp:Design"]
    finally:
        store.close()


async def _bea(w: World) -> Browser:
    bea = Browser(w.client)
    await bea.dev_login("bea@corp.example", "Bea")
    return bea


async def _make(w: World, name: str, members: list[str]) -> dict[str, Any]:
    status, body, _ = await w.admin.post(_PATH, {"name": name, "members": members})
    assert status == 201, body
    return dict(body["group"])


@pytest.mark.asyncio
async def test_admins_make_rename_fill_and_remove_a_group(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        bea = await _bea(w)
        ada_id = (await w.ada.get("/api/v1/me"))[1]["member"]["id"]
        bea_id = (await bea.get("/api/v1/me"))[1]["member"]["id"]

        group = await _make(w, "Design", [ada_id])
        assert group["key"] == "local:Design"
        assert [m["name"] for m in group["members"]] == ["Ada"]

        status, body, _ = await w.admin.request(
            "PATCH", f"{_PATH}/{group['id']}", json_body={"name": "Designers", "members": [bea_id]}
        )
        assert status == 200, body
        assert body["group"]["key"] == "local:Designers"
        assert [m["name"] for m in body["group"]["members"]] == ["Bea"]

        # The member list shows it, and every member finds it in the directory.
        _s, listed, _ = await w.admin.get("/api/v1/admin/members")
        by_name = {m["name"]: m for m in listed["members"]}
        assert by_name["Bea"]["local_groups"] == ["Designers"]
        assert by_name["Ada"]["local_groups"] == []
        _s, found, _ = await w.ada.get("/api/v1/directory", params={"q": "design"})
        assert found["groups"] == ["local:Designers"]

        status, body, _ = await w.admin.post(_PATH, {"name": "designers"})
        assert status == 400 and body["error"]["code"] == "name_taken"
        _s, audit, _ = await w.admin.get("/api/v1/admin/audit", params={"action": "member_group"})
        actions = [e["action"] for e in audit["entries"]]
        assert actions == ["member_group.update", "member_group.create"]
        assert audit["labels"][group["id"]] == "Designers"

        status, _b, _ = await w.admin.request("DELETE", f"{_PATH}/{group['id']}")
        assert status == 204
        _s, listed, _ = await w.admin.get(_PATH)
        assert listed["groups"] == []
        status, _b, _ = await w.admin.request("DELETE", f"{_PATH}/{group['id']}")
        assert status == 404


@pytest.mark.asyncio
async def test_members_may_not_manage_groups(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        status, _b, _ = await w.ada.get(_PATH)
        assert status == 403
        status, _b, _ = await w.ada.post(_PATH, {"name": "Mine"})
        assert status == 403


@pytest.mark.asyncio
async def test_a_group_kept_here_opens_a_shared_folder_and_compute(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        await w.enroll(token["secret"], "linux-1", LINUX)
        bea = await _bea(w)
        bea_id = (await bea.get("/api/v1/me"))[1]["member"]["id"]
        group = await _make(w, "Launch crew", [])

        status, body, _ = await w.ada.post(
            "/api/v1/folders",
            {
                "name": "Launch site",
                "pool_id": pool["id"],
                "shares": [{"type": "group", "id": "local:Launch crew"}],
            },
        )
        assert status == 201, body
        folder = body["folder"]
        _s, listed, _ = await bea.get("/api/v1/folders")
        assert listed["folders"] == []

        # Adding Bea to the group shares the folder with her at once.
        status, _b, _ = await w.admin.request(
            "PATCH", f"{_PATH}/{group['id']}", json_body={"members": [bea_id]}
        )
        assert status == 200
        _s, listed, _ = await bea.get("/api/v1/folders")
        assert [f["id"] for f in listed["folders"]] == [folder["id"]]

        # A compute group shared with it offers its pools to her, too.
        _s, groups, _ = await w.admin.get("/api/v1/admin/compute-groups")
        compute = groups["groups"][0]
        await share_with(
            w,
            compute["id"],
            everyone=False,
            members=[{"type": "group", "id": "local:Launch crew"}],
        )
        _s, offered, _ = await bea.get("/api/v1/compute")
        assert offered["choices"], offered

        # Removed from the group, she loses both.
        await w.admin.request("PATCH", f"{_PATH}/{group['id']}", json_body={"members": []})
        _s, listed, _ = await bea.get("/api/v1/folders")
        assert listed["folders"] == []
        _s, offered, _ = await bea.get("/api/v1/compute")
        assert offered["choices"] == []
