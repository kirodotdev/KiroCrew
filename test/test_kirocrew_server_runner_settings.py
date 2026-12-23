"""Per-runner settings: slots and their recommendation, isolation types, the static pool.

Spec: ``docs/system-specs/modules/kirocrew-server.md`` section 4, Runner settings
and isolation.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from kirocrew_server_pool_helpers import LINUX, MAC, enroll_token, pool_of, world

from kiro_crew.kirocrew_server.pools import runner_settings as rs
from kiro_crew.kirocrew_server.sandboxes import lease_isolation as li
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import lease_command_argv
from kiro_crew.kirocrew_server.store import StoreError

AGENT = {"agent": {"isolations": ["container", "container_nested"], "nested": "podman"}}

# -- the settings model -----------------------------------------------------------------------


def test_the_recommendation_leaves_the_host_its_share_and_follows_the_heaviest_isolation() -> None:
    eight = {"cpu": 8, "memory_gb": 32}
    assert rs.recommended_capacity(eight, ("container",)) == 7
    # A nested engine takes two CPUs and 4 GB a lease.
    assert rs.recommended_capacity(eight, ("container", "container_nested")) == 3
    # Memory can be the smaller answer, and a small machine still gets one slot.
    assert rs.recommended_capacity({"cpu": 16, "memory_gb": 8}, ("container",)) == 3
    assert rs.recommended_capacity({"cpu": 1, "memory_gb": 1}, ("container",)) == 1
    assert rs.recommended_capacity({"cpu": 512, "memory_gb": 4096}, ()) == rs.RECOMMENDED_MAX
    assert rs.recommended_capacity({"cpu": 8}, ("container",)) is None


def test_offered_is_the_admins_choice_within_what_the_agent_supports() -> None:
    assert rs.supported_isolations(AGENT) == ("container", "container_nested")
    assert rs.offered_isolations(AGENT, {}) == ("container",)
    assert rs.offered_isolations(AGENT, {"isolations": ["container_nested", "process"]}) == (
        "container_nested",
    )
    # One that has not said what it runs.
    assert rs.offered_isolations({}, {}) == rs.ISOLATIONS
    assert rs.check_isolations(["container_nested", "container"], AGENT) == (
        "container",
        "container_nested",
    )
    for bad in ([], ["vm"], ["process"]):
        with pytest.raises(rs.RunnerSettingsError):
            rs.check_isolations(bad, AGENT)


# -- the agent's side -------------------------------------------------------------------------


def test_the_agent_names_what_it_can_run_and_refuses_what_it_cannot() -> None:
    assert li.parse_isolations("auto") is None
    assert li.parse_isolations("container_nested, container") == ("container_nested", "container")
    with pytest.raises(SandboxError):
        li.parse_isolations("vm")
    found = li.supported_isolations(
        None, lease_image="img", engine="docker", nested="podman", process_ok=False
    )
    assert found == ("container", "container_nested")
    assert li.supported_isolations(None, lease_image="", engine="", nested="", process_ok=True) == (
        "process",
    )
    with pytest.raises(SandboxError, match="container_nested"):
        li.supported_isolations(
            ("container_nested",), lease_image="img", engine="docker", nested="", process_ok=False
        )


def test_nesting_prefers_sysbox_and_podman_needs_the_lease_images_user() -> None:
    assert li.sysbox_in('{"runc": {}, "sysbox-runc": {}}')
    assert not li.sysbox_in("not json")
    assert li.pick_nested("auto", engine="docker", has_sysbox=True) == "sysbox"
    assert li.pick_nested("auto", engine="docker", has_sysbox=False, uid=1000) == "podman"
    assert li.pick_nested("auto", engine="docker", has_sysbox=False, uid=0) == ""
    assert li.pick_nested("off", engine="docker", has_sysbox=True) == ""
    assert li.pick_nested("privileged", engine="podman", has_sysbox=False) == "privileged"
    with pytest.raises(SandboxError):
        li.pick_nested("sysbox", engine="docker", has_sysbox=False)
    with pytest.raises(SandboxError):
        li.pick_nested("podman", engine="docker", has_sysbox=False, uid=0)


def test_a_nested_command_gets_its_engine_and_never_privilege_unless_asked(tmp_path: Path) -> None:
    podman = li.nested_run_args("docker", "podman", fuse=True)
    assert "--privileged" not in podman and "systempaths=unconfined" in podman
    assert ["--device", "/dev/fuse"] == podman[
        podman.index("--device") : podman.index("--device") + 2
    ]
    assert "unmask=ALL" in li.nested_run_args("podman", "podman", fuse=False)
    assert "--privileged" in li.nested_run_args("docker", "privileged", fuse=False)
    assert "sysbox-runc" in li.nested_run_args("docker", "sysbox", fuse=False)

    kwargs: dict[str, Any] = {"engine": "docker", "image": "img", "lease_id": "l-1"}
    plain = lease_command_argv("make", tmp_path, isolation="container", nested="podman", **kwargs)
    assert "--cap-drop" in plain and li.NESTED_ENTRYPOINT not in plain
    nested = lease_command_argv(
        "make", tmp_path, isolation="container_nested", nested="podman", **kwargs
    )
    assert nested[nested.index("--entrypoint") + 1] == li.NESTED_ENTRYPOINT
    assert "--privileged" not in nested


# -- the server -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_admin_sets_a_runners_slots_and_isolations(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        runner = await w.enroll(token["secret"], "linux-1", LINUX, info=AGENT["agent"])
        path = f"/api/v1/admin/runners/{runner['runner_id']}"

        _s, body, _ = await w.admin.get(path)
        view = body["runner"]
        assert view["isolations"] == {
            "supported": ["container", "container_nested"],
            "offered": ["container"],
            "chosen": False,
            "nested": "podman",
        }
        assert view["recommended_capacity"] == 7 and view["leases"] == []

        status, body, _ = await w.admin.request(
            "PATCH", path, json_body={"isolations": ["process"]}
        )
        assert status == 400 and body["error"]["code"] == "invalid_isolations"
        status, body, _ = await w.ada.request("PATCH", path, json_body={"capacity": 4})
        assert status == 403

        status, body, _ = await w.admin.request(
            "PATCH",
            path,
            json_body={"name": "linux-big", "capacity": 3, "isolations": ["container_nested"]},
        )
        assert status == 200, body
        view = body["runner"]
        assert view["name"] == "linux-big" and view["capacity"] == 3
        assert view["isolations"]["offered"] == ["container_nested"]
        assert view["isolations"]["chosen"] is True
        assert view["recommended_capacity"] == 3

        status, body, _ = await w.admin.request("PATCH", path, json_body={"isolations": None})
        assert body["runner"]["isolations"]["offered"] == ["container"]
    assert "runner.update" in {e.action for e in w.ctx.store.audit_entries()}


@pytest.mark.asyncio
async def test_a_lease_needing_an_isolation_goes_only_to_a_runner_offered_it(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        runner = await w.enroll(token["secret"], "linux-1", LINUX, info=AGENT["agent"])
        await w.poll(runner["runner_token"])
        ask = {
            "kind": "workspace",
            "pools": [pool["id"]],
            "requires": {"isolation": "container_nested"},
        }
        # Supported but not offered: no runner could take it.
        status, body, _ = await w.ada.post("/api/v1/leases", ask)
        assert status == 409 and body["error"]["code"] == "unsatisfiable"
        assert "isolation container_nested" in str(body)

        status, _b, _h = await w.admin.request(
            "PATCH",
            f"/api/v1/admin/runners/{runner['runner_id']}",
            json_body={"isolations": ["container", "container_nested"]},
        )
        assert status == 200
        status, body, _ = await w.ada.post("/api/v1/leases", ask)
        assert status == 201, body
        assert body["lease"]["state"] == "starting"
        work = (await w.poll(runner["runner_token"]))["work"]
        start = next(i for i in work if i["action"] == "lease_start")
        assert start["payload"]["isolation"] == "container_nested"


@pytest.mark.asyncio
async def test_a_hand_registered_runner_serves_the_static_pool(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        static_id = w.ctx.store.static_pool_id()
        assert static_id
        # Hidden from members until a runner serves it.
        _s, listed, _ = await w.ada.get("/api/v1/compute")
        assert static_id not in [p["id"] for p in listed["choices"]]

        status, body, _ = await w.admin.post("/api/v1/admin/runners/registration-tokens", {})
        assert status == 201, body
        assert body["docker_command"].startswith("docker run -d --name kirocrew-runner")
        async with w.client.post(
            "/runner/v1/register",
            json={"registration_token": body["token"], "name": "this-pc", "capacity": 2},
        ) as response:
            registered = await response.json()
            assert response.status == 200, registered
        runner = w.ctx.store.runner(registered["runner_id"])
        assert runner is not None and runner.pool_id == static_id

        _s, admin_pools, _ = await w.admin.get("/api/v1/admin/pools")
        static = next(p for p in admin_pools["pools"] if p["id"] == static_id)
        assert static["static"] is True
        status, body, _ = await w.admin.request("DELETE", f"/api/v1/admin/pools/{static_id}")
        assert status >= 400
        with pytest.raises(StoreError):
            w.ctx.store.delete_pool(static_id)


# -- labels and tags ---------------------------------------------------------------------------


def test_a_runner_is_tagged_by_its_os_arch_and_gpu() -> None:
    from kiro_crew.kirocrew_server.pools import model

    assert model.system_tags(MAC) == ("os=macos", "arch=arm64")
    assert model.system_tags({**LINUX, "gpu": 1}) == ("os=linux", "arch=x86_64", "gpu")
    assert model.system_tags({}) == ()


@pytest.mark.asyncio
async def test_labels_are_set_after_registration_on_the_runner_and_its_pool(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        mac = await w.enroll(token["secret"], "mac-1", MAC, info=AGENT["agent"])
        await w.poll(mac["runner_token"])
        path = f"/api/v1/admin/runners/{mac['runner_id']}"

        def ask(*labels: str) -> dict[str, Any]:
            return {
                "kind": "workspace",
                "pools": [pool["id"]],
                "requires": {"labels": list(labels)},
            }

        # A runner's facts tag it: a lease asks for os=macos with no admin step.
        status, body, _ = await w.ada.post("/api/v1/leases", ask("os=macos", "arch=arm64"))
        assert status == 201, body
        status, body, _ = await w.ada.post("/api/v1/leases", ask("os=linux"))
        assert status == 409 and body["error"]["code"] == "unsatisfiable"

        # An admin labels the runner after it registered.
        status, body, _ = await w.admin.request(
            "PATCH", path, json_body={"labels": ["Xcode-16", "team=ios"]}
        )
        assert status == 200, body
        view = body["runner"]
        assert view["labels"] == ["team=ios", "xcode-16"]
        assert view["tags"] == ["os=macos", "arch=arm64"]
        for bad in (["no spaces"], ["os=linux"], ["gpu"]):
            status, body, _ = await w.admin.request("PATCH", path, json_body={"labels": bad})
            assert status == 400 and body["error"]["code"] == "invalid_labels", bad

        # And the pool: every runner in it carries the pool's labels.
        status, body, _ = await w.ada.post("/api/v1/leases", ask("signing"))
        assert status == 409
        status, body, _ = await w.admin.request(
            "PATCH",
            f"/api/v1/admin/pools/{pool['id']}",
            json_body={"settings": {"everyone": True, "labels": ["signing"]}},
        )
        assert status == 200, body
        _s, body, _ = await w.admin.get(path)
        assert body["runner"]["pool_labels"] == ["signing"]
        status, body, _ = await w.ada.post("/api/v1/leases", ask("signing", "team=ios"))
        assert status == 201, body
    assert any(
        e.action == "runner.update" and "labels" in (e.detail or {})
        for e in w.ctx.store.audit_entries()
    )
