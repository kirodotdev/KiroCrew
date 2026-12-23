"""Cloud sandbox pools: a provider (E2B) starts a pool's runners, one lease each.

The plan of one pass is pure and pinned rule by rule; the loop runs against a
fake provider inside a whole server; the E2B client runs against a stand-in of
E2B's platform API and its sandbox daemon on loopback.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import struct
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from kirocrew_server_cloud_helpers import FakeProvider, audit_rows, cloud_service, put_cloud
from kirocrew_server_pool_helpers import LINUX, pool_of, world

from kiro_crew.kirocrew_server.pools import cloud_sandboxes as cloud
from kiro_crew.kirocrew_server.pools.cloud_e2b import (
    E2BProvider,
    PinnedResolver,
    ProviderError,
    pin_key,
    provider_session,
)
from kiro_crew.kirocrew_server.pools.cloud_runners import (
    ENROLLMENT_TOKEN_ENV,
    CloudRunners,
    server_tag,
)
from kiro_crew.kirocrew_server.pools.cloud_sandboxes import (
    BOOT_GRACE_SECONDS,
    KEEPALIVE_SECONDS,
    Sandbox,
    SandboxRunner,
)
from kiro_crew.kirocrew_server.sandboxes import runner_agent

NOW = 1_800_000_000.0
HOUR = 3600.0
IDLE = SandboxRunner(active=True, online=True, busy=False, draining=False)
BUSY = SandboxRunner(active=True, online=True, busy=True, draining=True)


def _box(box_id: str, age: float = 60.0, left: float = KEEPALIVE_SECONDS) -> Sandbox:
    return Sandbox(id=box_id, started_at=NOW - age, end_at=NOW + left)


def _plan(boxes: list[Sandbox], runners: dict[str, SandboxRunner], desired: int, **kw: Any):
    return cloud.plan(
        sandboxes=boxes,
        runners=runners,
        desired=desired,
        others_online=kw.pop("others_online", 0),
        now=NOW,
        lifetime_seconds=kw.pop("lifetime", HOUR),
    )


# -- the plan -----------------------------------------------------------------------------


def test_starts_what_the_demand_lacks_a_few_at_a_time() -> None:
    assert _plan([], {}, 2).start == 2
    assert _plan([], {}, 50).start == cloud.MAX_STARTS_PER_PASS
    # A booting sandbox already counts toward the demand.
    booting = _plan([_box("a")], {}, 2)
    assert (booting.start, booting.booting, booting.kill) == (1, 1, ())
    # Runners of the pool that are not sandboxes serve part of it.
    assert _plan([], {}, 3, others_online=2).start == 1


def test_a_sandbox_that_never_enrolls_is_killed_after_the_grace() -> None:
    late = _plan([_box("a", age=BOOT_GRACE_SECONDS + 1)], {}, 1)
    assert late.kill == (("a", cloud.KILL_NEVER_ENROLLED),)
    assert late.start == 1


def test_a_sandbox_orphaned_mid_start_goes_at_once_and_is_never_extended() -> None:
    low = KEEPALIVE_SECONDS / 4
    boxes = [_box("orphan", left=low), _box("handed", left=low)]
    planned = cloud.plan(
        sandboxes=boxes,
        runners={},
        desired=2,
        others_online=0,
        now=NOW,
        lifetime_seconds=HOUR,
        handed={"handed"},
    )
    assert planned.kill == (("orphan", cloud.KILL_NEVER_ENROLLED),)
    assert (planned.booting, planned.start) == (1, 1)
    # Booting with no runner: left to its provider timeout, never kept alive.
    assert planned.extend == ()


def test_a_sandbox_goes_the_moment_its_one_lease_ends() -> None:
    ended = SandboxRunner(active=True, online=True, busy=False, draining=True)
    planned = _plan([_box("a")], {"a": ended}, 5)
    assert planned.kill == (("a", cloud.KILL_LEASE_ENDED),)


def test_a_busy_sandbox_is_never_scaled_in() -> None:
    planned = _plan([_box("a"), _box("b", age=30)], {"a": BUSY, "b": IDLE}, 0)
    assert planned.kill == (("b", cloud.KILL_SCALE_IN),)
    assert planned.running == 1


def test_scale_in_takes_the_longest_running_idle_first() -> None:
    planned = _plan([_box("old", age=500), _box("new", age=100)], {"old": IDLE, "new": IDLE}, 1)
    assert planned.kill == (("old", cloud.KILL_SCALE_IN),)


def test_a_revoked_or_vanished_runner_takes_its_sandbox_down() -> None:
    revoked = SandboxRunner(active=False, online=True, busy=False, draining=False)
    gone = SandboxRunner(active=True, online=False, busy=False, draining=False)
    planned = _plan([_box("a"), _box("b")], {"a": revoked, "b": gone}, 2)
    assert set(planned.kill) == {("a", cloud.KILL_REVOKED), ("b", cloud.KILL_RUNNER_GONE)}


def test_no_sandbox_outlives_its_lifetime_busy_or_not() -> None:
    planned = _plan([_box("a", age=HOUR)], {"a": BUSY}, 1)
    assert planned.kill == (("a", cloud.KILL_LIFETIME),)


def test_the_timeout_is_extended_while_wanted_but_never_past_the_lifetime() -> None:
    # Plenty left: no call.
    assert _plan([_box("a")], {"a": BUSY}, 1).extend == ()
    # Running low: back to the keepalive.
    low = _plan([_box("a", left=60)], {"a": BUSY}, 1)
    assert low.extend == (("a", KEEPALIVE_SECONDS),)
    # Near the lifetime: only up to it.
    near = _plan([_box("a", age=HOUR - 120, left=60)], {"a": BUSY}, 1)
    assert near.extend == (("a", 120),)


# -- settings -----------------------------------------------------------------------------


def test_settings_take_an_https_api_and_derive_the_sandbox_domain() -> None:
    settings = cloud.parse_settings({"template": "kirocrew-runner"})
    assert settings.api_url == cloud.DEFAULT_E2B_API_URL
    assert settings.domain == "e2b.app"
    own = cloud.parse_settings(
        {"template": "t1", "api_url": "https://api.sandbox.corp.example/", "cpu_count": 4}
    )
    assert own.api_url == "https://api.sandbox.corp.example"
    assert own.domain == "sandbox.corp.example"
    for bad in (
        {"template": ""},
        {"template": "t", "api_url": "http://api.e2b.app"},
        {"template": "t", "api_url": "https://user:pw@api.e2b.app"},
        {"template": "t", "provider": "k8s"},
        {"template": "t", "memory_mb": 64},
        {"template": "t", "max_lifetime_minutes": 1},
    ):
        with pytest.raises(cloud.CloudError):
            cloud.parse_settings(bad)


def test_http_is_only_for_this_machine_and_always_pinned() -> None:
    hosted = cloud.parse_settings({"template": "t"})
    assert hosted.scheme == "https" and hosted.pin == ""
    space = cloud.parse_settings(
        {
            "template": "t",
            "api_url": "http://api.local.e2b.test:28080",
            "sandbox_domain": "Local.E2B.test:28090",
            "connect_to": "127.0.0.1",
        }
    )
    assert (space.scheme, space.pin, space.domain) == ("http", "127.0.0.1", "local.e2b.test:28090")
    assert space.to_public()["connect_to"] == "127.0.0.1"
    loopback = cloud.parse_settings({"template": "t", "api_url": "http://127.0.0.1:3000"})
    assert loopback.pin == "127.0.0.1"
    assert cloud.parse_settings({"template": "t", "api_url": "http://[::1]:3000"}).pin == "::1"
    assert cloud.parse_settings({"template": "t", "api_url": "http://localhost:3000"}).pin == (
        "127.0.0.1"
    )
    for bad in (
        # A name DNS answers could move off this machine: https only, unless pinned.
        {"template": "t", "api_url": "http://api.local.e2b.test:28080"},
        {"template": "t", "api_url": "http://10.0.0.5:3000"},
        {"template": "t", "api_url": "http://10.0.0.5", "connect_to": "127.0.0.1"},
        {"template": "t", "api_url": "http://api.x.test", "connect_to": "10.0.0.5"},
        {"template": "t", "api_url": "http://api.x.test", "connect_to": "localhost"},
        {"template": "t", "api_url": "http://api.x.test:99999", "connect_to": "127.0.0.1"},
        {"template": "t", "api_url": "ftp://127.0.0.1"},
        {"template": "t", "sandbox_domain": "e2b.app:0"},
        {"template": "t", "sandbox_domain": "e2b.app:http"},
        {"template": "t", "sandbox_domain": "e2b.app:70000"},
    ):
        with pytest.raises(cloud.CloudError):
            cloud.parse_settings(bad)


@pytest.mark.asyncio
async def test_a_pinned_resolver_answers_only_the_pools_names() -> None:
    settings = cloud.parse_settings(
        {
            "template": "t",
            "api_url": "http://api.local.e2b.test:28080",
            "sandbox_domain": "local.e2b.test:28090",
            "connect_to": "127.0.0.1",
        }
    )
    address, api_host, domain = pin_key(settings)
    assert (address, api_host, domain) == ("127.0.0.1", "api.local.e2b.test", "local.e2b.test")
    resolver = PinnedResolver(address, (api_host, domain), domain)
    answer = await resolver.resolve("49983-sbxA.local.e2b.test", 28090)
    assert [(a["host"], a["port"]) for a in answer] == [("127.0.0.1", 28090)]
    assert (await resolver.resolve("API.local.e2b.test", 28080))[0]["host"] == "127.0.0.1"
    for other in ("e2b.app", "evil-local.e2b.test", "local.e2b.test.evil.example"):
        with pytest.raises(OSError):
            await resolver.resolve(other, 80)
    assert pin_key(cloud.parse_settings({"template": "t"})) == ("", "", "")


def test_the_runner_command_carries_no_token_and_names_the_sandbox() -> None:
    line = cloud.runner_command("https://crews.example.com", "sbx1")
    assert "--ephemeral" in line and "--name sbx1" in line and "--engine none" in line
    assert "pcs_pool_" not in line and "enrollment-token" not in line
    assert line.startswith("command -v kirocrew")
    # The runner agent reads its enrollment token from this variable.
    assert ENROLLMENT_TOKEN_ENV == runner_agent.ENROLLMENT_TOKEN_ENV


# -- the loop in a server -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_key_is_write_only_and_sealed(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        await cloud_service(w, FakeProvider())
        pool = await pool_of(w, autoscale={"min": 0, "max": 3})
        status, body = await put_cloud(w, pool["id"], template="kirocrew-runner")
        assert (status, body["error"]["code"]) == (400, "invalid_cloud")
        status, body = await put_cloud(
            w, pool["id"], template="kirocrew-runner", api_key="e2b_secretkey1234"
        )
        assert status == 200, body
        cloud_view = body["cloud"]
        assert cloud_view["key_set"] and cloud_view["key_hint"] == "…1234"
        assert "e2b_secretkey1234" not in json.dumps(body)
        # The Runners page tells a pool a service fills from one whose runners enroll.
        _status, listed, _ = await w.admin.get("/api/v1/admin/pools")
        assert {p["id"]: p["cloud_provider"] for p in listed["pools"]}[pool["id"]] == "e2b"
        row = w.ctx.store.pool_cloud(pool["id"])
        assert row is not None and "secretkey" not in row.key_sealed
        # A change without a key keeps the stored one.
        status, body = await put_cloud(w, pool["id"], template="other", max_lifetime_minutes=30)
        assert status == 200 and body["cloud"]["key_hint"] == "…1234"
        assert body["cloud"]["template"] == "other"
        # Only an admin's session may set it.
        status, _body, _ = await w.ada.request(
            "PUT", f"/api/v1/admin/pools/{pool['id']}/cloud", json_body={"template": "x"}
        )
        assert status == 403
        assert len(audit_rows(w, "pool.cloud_set")) == 2


@pytest.mark.asyncio
async def test_the_static_pool_takes_no_cloud(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        await cloud_service(w, FakeProvider())
        static = w.ctx.store.static_pool_id()
        status, body = await put_cloud(w, static, template="t", api_key="e2b_secretkey1234")
        assert (status, body["error"]["code"]) == (400, "fixed_pool")


@pytest.mark.asyncio
async def test_a_sandbox_serves_one_lease_then_is_stopped(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        fake = FakeProvider()
        service = await cloud_service(w, fake)
        pool = await pool_of(w, autoscale={"min": 1, "max": 3})
        status, _body = await put_cloud(w, pool["id"], template="t", api_key="e2b_secretkey1234")
        assert status == 200

        await service.pass_once()
        assert fake.keys[-1] == "e2b_secretkey1234"
        ((box_id, command, env),) = fake.runs
        tags = fake.boxes[box_id][1]
        assert tags == {
            "kirocrew_pool": pool["id"],
            "kirocrew_server": server_tag(w.ctx.config.public_url),
        }
        assert f"--name {box_id}" in command and "--ephemeral" in command
        secret = env[ENROLLMENT_TOKEN_ENV]
        assert secret.startswith("pcs_pool_") and secret not in command
        assert service.status[pool["id"]].booting == 1

        # The sandbox's runner enrolls; the next pass spends its token.
        enrolled = await w.enroll(secret, box_id, LINUX, ephemeral=True)
        await service.pass_once()
        assert fake.killed == [] and len(fake.runs) == 1
        tokens = w.ctx.store.pool_tokens(pool["id"])
        assert all(not t.live(w.clock()) for t in tokens if t.name == "cloud:" + box_id)
        status, listed, _ = await w.admin.get(f"/api/v1/admin/pools/{pool['id']}/tokens")
        assert listed["tokens"] == []
        # Its token enrolls nothing more.
        async with w.client.post(
            "/runner/v1/register",
            json={"enrollment_token": secret, "name": "x", "capacity": 1, "facts": LINUX},
        ) as response:
            assert response.status in (401, 403)

        # Its one lease ends: the runner is idle and draining, and the sandbox goes.
        w.ctx.store.set_runner_draining(enrolled["runner_id"], True)
        await service.pass_once()
        assert fake.killed == [box_id]
        runner = w.ctx.store.runner(enrolled["runner_id"])
        assert runner is not None and runner.status == "revoked"
        stops = audit_rows(w, "pool.cloud_sandbox_stop")
        assert stops and stops[0].detail["reason"] == cloud.KILL_LEASE_ENDED
        # The pool's minimum is one, so a fresh sandbox replaces it.
        assert len(fake.runs) == 2


@pytest.mark.asyncio
async def test_a_sandbox_a_restart_left_unhanded_is_stopped_and_replaced(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        fake = FakeProvider()
        service = await cloud_service(w, fake)
        pool = await pool_of(w, autoscale={"min": 1, "max": 3})
        status, _body = await put_cloud(w, pool["id"], template="t", api_key="e2b_secretkey1234")
        assert status == 200
        # The last server created it, then stopped before handing it the runner.
        await fake.create(service._tags(pool["id"]), KEEPALIVE_SECONDS, w.clock())
        await service.pass_once()
        assert fake.killed == ["sbx1"]
        assert [r[0] for r in fake.runs] == ["sbx2"]
        stop = audit_rows(w, "pool.cloud_sandbox_stop")[0]
        assert stop.detail["reason"] == cloud.KILL_NEVER_ENROLLED
        assert service.status[pool["id"]].booting == 1


@pytest.mark.asyncio
async def test_a_runner_enrolled_under_another_name_is_revoked(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        fake = FakeProvider()
        service = await cloud_service(w, fake)
        pool = await pool_of(w, autoscale={"min": 1, "max": 1})
        await put_cloud(w, pool["id"], template="t", api_key="e2b_secretkey1234")
        await service.pass_once()
        ((_box_id, _command, env),) = fake.runs
        stolen = await w.enroll(env[ENROLLMENT_TOKEN_ENV], "not-the-sandbox", LINUX)
        await service.pass_once()
        runner = w.ctx.store.runner(stolen["runner_id"])
        assert runner is not None and runner.status == "revoked"
        assert audit_rows(w, "runner.cloud_revoke")


@pytest.mark.asyncio
async def test_a_template_without_kirocrew_takes_its_sandbox_down(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        fake = FakeProvider()
        fake.exit_code = 127
        service = await cloud_service(w, fake)
        pool = await pool_of(w, autoscale={"min": 1, "max": 1})
        await put_cloud(w, pool["id"], template="t", api_key="e2b_secretkey1234")
        await service.pass_once()
        assert fake.boxes == {} and len(fake.killed) == 1
        assert "no kirocrew" in service.status[pool["id"]].error
        status, body, _ = await w.admin.get(f"/api/v1/admin/pools/{pool['id']}/cloud")
        assert "no kirocrew" in body["cloud"]["status"]["error"]


@pytest.mark.asyncio
async def test_turning_it_off_or_removing_it_stops_every_sandbox(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        fake = FakeProvider()
        service = await cloud_service(w, fake)
        pool = await pool_of(w, autoscale={"min": 2, "max": 2})
        await put_cloud(w, pool["id"], template="t", api_key="e2b_secretkey1234")
        await service.pass_once()
        assert len(fake.boxes) == 2
        await put_cloud(w, pool["id"], template="t", enabled=False)
        await service.pass_once()
        assert fake.boxes == {} and len(fake.killed) == 2
        await service.pass_once()
        assert len(fake.runs) == 2
        # On again, then removed: stopped with the key the loop last used.
        await put_cloud(w, pool["id"], template="t", enabled=True)
        await service.pass_once()
        assert len(fake.boxes) == 2
        status, _body, _ = await w.admin.request(
            "DELETE", f"/api/v1/admin/pools/{pool['id']}/cloud"
        )
        assert status == 204
        await service.pass_once()
        assert fake.boxes == {}
        assert audit_rows(w, "pool.cloud_remove")


# -- the E2B client -------------------------------------------------------------------------


def _frame(message: dict[str, Any], flags: int = 0) -> bytes:
    data = json.dumps(message).encode()
    return struct.pack(">BI", flags, len(data)) + data


class StandInE2B:
    """E2B's platform API and one sandbox daemon, on loopback."""

    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.killed: list[str] = []
        self.timeouts: list[tuple[str, int]] = []
        self.started: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self.hosts: list[str] = []
        self.redirect = False
        self.forked: list[tuple[str, Any, str]] = []
        self.fork_answer: tuple[int, Any] = (201, [{"sandbox": {"sandboxID": "sbxC"}}])
        #: ``(method, what, body)`` of each suspend and resume call; ``what`` answered 501.
        self.asked: list[tuple[str, str, Any]] = []
        self.unsupported: set[str] = set()
        app = web.Application(middlewares=[self._seen])
        app.router.add_post("/sandboxes", self.create)
        app.router.add_get("/v2/sandboxes", self.list)
        app.router.add_post("/sandboxes/{id}/timeout", self.timeout)
        app.router.add_get("/sandboxes/{id}", self.show)
        app.router.add_post("/sandboxes/{id}/fork", self.fork)
        app.router.add_route("*", "/sandboxes/{id}/{what}", self.ask)
        app.router.add_delete("/sandboxes/{id}", self.kill)
        app.router.add_post("/process.Process/Start", self.start)
        self.server = TestServer(app)

    @web.middleware
    async def _seen(self, request: web.Request, handler: Any) -> web.StreamResponse:
        self.hosts.append(request.headers.get("Host", ""))
        if self.redirect:
            raise web.HTTPTemporaryRedirect("http://127.0.0.1:9/elsewhere")
        return await handler(request)

    async def create(self, request: web.Request) -> web.Response:
        if request.headers.get("X-API-Key") != "e2b_key_1234":
            return web.json_response({"code": 401, "message": "Invalid API key"}, status=401)
        self.created.append(await request.json())
        return web.json_response(
            {"sandboxID": "sbxA", "envdAccessToken": "acc", "domain": None, "envdVersion": "0.2"},
            status=201,
        )

    async def list(self, request: web.Request) -> web.Response:
        self.headers.append(dict(request.query))
        if "nextToken" not in request.query:
            return web.json_response(
                [
                    {
                        "sandboxID": "sbxA",
                        "startedAt": "2027-01-15T08:00:00Z",
                        "endAt": "2027-01-15T08:10:00Z",
                        "state": "paused",
                    }
                ],
                headers={"x-next-token": "p2"},
            )
        return web.json_response(
            [
                {
                    "sandboxID": "sbxB",
                    "startedAt": "2027-01-15T08:01:00Z",
                    "endAt": "2027-01-15T08:11:00Z",
                }
            ]
        )

    async def fork(self, request: web.Request) -> web.Response:
        key = request.headers.get("Idempotency-Key", "")
        self.forked.append((request.match_info["id"], await request.json(), key))
        status, body = self.fork_answer
        return web.json_response(body, status=status)

    async def timeout(self, request: web.Request) -> web.Response:
        self.timeouts.append((request.match_info["id"], (await request.json())["timeout"]))
        return web.Response(status=204)

    async def show(self, request: web.Request) -> web.Response:
        if request.match_info["id"] == "gone":
            return web.json_response({"code": 404, "message": "not found"}, status=404)
        box = {"sandboxID": request.match_info["id"], "state": "paused", "domain": None}
        return web.json_response({**box, "envdAccessToken": "acc2"})

    async def ask(self, request: web.Request) -> web.Response:
        what = request.match_info["what"]
        if what in self.unsupported:
            return web.json_response({"code": 501, "message": "not supported"}, status=501)
        self.asked.append((request.method, what, await request.json()))
        return web.Response(status=204)

    async def kill(self, request: web.Request) -> web.Response:
        self.killed.append(request.match_info["id"])
        return web.Response(status=404 if request.match_info["id"] == "gone" else 204)

    async def start(self, request: web.Request) -> web.StreamResponse:
        raw = await request.read()
        _flags, size = struct.unpack(">BI", raw[:5])
        self.started.append(
            {
                "body": json.loads(raw[5 : 5 + size]),
                "token": request.headers.get("X-Access-Token"),
                "host": request.headers.get("Host"),
            }
        )
        response = web.StreamResponse(headers={"Content-Type": "application/connect+json"})
        await response.prepare(request)
        await response.write(_frame({"event": {"start": {"pid": 7}}}))
        await response.write(
            _frame({"event": {"end": {"exited": True, "status": "exit status 0"}}})
        )
        await response.write(_frame({}, flags=2))
        await response.write_eof()
        return response


@pytest.mark.asyncio
async def test_the_e2b_client_speaks_to_a_self_hosted_service_by_its_names() -> None:
    """A SPACE-like service on loopback, reached by its own names with no hosts file."""
    stand_in = StandInE2B()
    await stand_in.server.start_server()
    try:
        port = stand_in.server.port
        settings = cloud.parse_settings(
            {
                "template": "kirocrew-runner",
                "api_url": f"http://api.local.e2b.test:{port}",
                "sandbox_domain": f"local.e2b.test:{port}",
                "connect_to": "127.0.0.1",
                "cpu_count": 2,
            }
        )
        async with provider_session(settings) as http:
            provider = E2BProvider(http, settings, "e2b_key_1234")
            assert provider.envd_url("sbxA", settings.domain) == (
                f"http://49983-sbxA.local.e2b.test:{port}"
            )
            box, domain, access = await provider.create({"kirocrew_pool": "p-1"}, 600, NOW)
            assert (box.id, access, box.end_at) == ("sbxA", "acc", NOW + 600)
            assert domain == f"local.e2b.test:{port}"
            sent = stand_in.created[0]
            assert sent["templateID"] == "kirocrew-runner" and sent["timeout"] == 600
            assert sent["cpuCount"] == 2 and sent["metadata"] == {"kirocrew_pool": "p-1"}
            assert sent["autoPause"] is False

            listed = await provider.list({"kirocrew_pool": "p-1"})
            assert [b.id for b in listed] == ["sbxA", "sbxB"]
            assert stand_in.headers[0]["metadata"] == "kirocrew_pool=p-1"
            assert listed[0].end_at - listed[0].started_at == 600
            assert [b.paused for b in listed] == [True, False]

            code = await provider.run("sbxA", domain, access, "echo hi", {"T": "secret"})
            assert code == 0
            started = stand_in.started[0]
            assert started["token"] == "acc"
            assert started["host"].lower() == f"49983-sbxa.local.e2b.test:{port}"
            assert started["body"]["process"]["args"] == ["-l", "-c", "echo hi"]
            assert started["body"]["process"]["envs"] == {"T": "secret"}

            await provider.extend("sbxA", 300)
            await provider.kill("sbxA")
            await provider.kill("gone")
            assert stand_in.timeouts == [("sbxA", 300)]

            await provider.pause("sbxA")
            await provider.keep_paused("sbxA", 900)
            await provider.connect("sbxA", 600)
            assert stand_in.asked == [
                ("POST", "pause", {}),
                ("PUT", "paused-retention", {"pausedRetentionSeconds": 900}),
                ("POST", "connect", {"timeout": 600}),
            ]
            assert await provider.exists("sbxA") and not await provider.exists("gone")
            # A service without paused retention keeps a paused one for its timeout.
            stand_in.unsupported.add("paused-retention")
            await provider.keep_paused("sbxA", 900)
            assert stand_in.timeouts.pop() == ("sbxA", 900)
            assert stand_in.killed == ["sbxA", "gone"]
            api = {h for h in stand_in.hosts if not h.startswith("49983-")}
            assert api == {f"api.local.e2b.test:{port}"}

            refused = E2BProvider(http, settings, "wrong-key")
            with pytest.raises(ProviderError) as caught:
                await refused.create({}, 600, NOW)
            assert caught.value.status == 401
            assert "wrong-key" not in str(caught.value)
            assert "refused the API key" in str(caught.value)

            # A name outside the setting never connects, whatever DNS says.
            with pytest.raises(aiohttp.ClientError):
                await provider.run("sbxA", f"e2b.app:{port}", access, "echo hi", {})
            # And the key never follows a redirect.
            stand_in.redirect = True
            with pytest.raises(ProviderError) as moved:
                await provider.extend("sbxA", 300)
            assert moved.value.status == 307 and stand_in.timeouts == [("sbxA", 300)]
    finally:
        await stand_in.server.close()


@pytest.mark.asyncio
async def test_the_e2b_client_copies_a_sandbox() -> None:
    stand_in = StandInE2B()
    await stand_in.server.start_server()
    try:
        port = stand_in.server.port
        settings = cloud.parse_settings(
            {
                "template": "kirocrew-runner",
                "api_url": f"http://api.local.e2b.test:{port}",
                "sandbox_domain": f"local.e2b.test:{port}",
                "connect_to": "127.0.0.1",
            }
        )
        async with provider_session(settings) as http:
            provider = E2BProvider(http, settings, "e2b_key_1234")
            assert await provider.access("sbxA") == (f"local.e2b.test:{port}", "acc2")
            assert await provider.fork("sbxA", 600, "k-1") == "sbxC"
            assert stand_in.forked == [("sbxA", {"timeout": 600, "count": 1}, "k-1")]

            # SPACE lists the sandbox itself, where E2B wraps it.
            stand_in.fork_answer = (201, [{"sandboxID": "sbxD", "templateID": "t", "domain": "d"}])
            assert await provider.fork("sbxA", 600, "k-space") == "sbxD"

            # A copy that could not be made is an error inside a successful answer.
            stand_in.fork_answer = (201, [{"error": {"code": 500, "message": "no room"}}])
            with pytest.raises(ProviderError, match="no room") as failed:
                await provider.fork("sbxA", 600, "k-2")
            assert failed.value.status == 0
            for unread in ([], {}, [{"sandbox": {}}], ["sbxE"]):
                stand_in.fork_answer = (201, unread)
                with pytest.raises(ProviderError, match="malformed") as lost:
                    await provider.fork("sbxA", 600, "k-3")
                assert lost.value.status == 201
            stand_in.fork_answer = (503, {"message": "Sandbox fork is unavailable"})
            with pytest.raises(ProviderError, match="fork is unavailable") as off:
                await provider.fork("sbxA", 600, "k-4")
            assert off.value.status == 503
    finally:
        await stand_in.server.close()


class Forwarder:
    """A TCP port proxy: each connection goes to where ``port`` was when it was made."""

    def __init__(self, port: int) -> None:
        self.port = port
        self._writers: list[asyncio.StreamWriter] = []

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return int(self.server.sockets[0].getsockname()[1])

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up_reader, up_writer = await asyncio.open_connection("127.0.0.1", self.port)
        self._writers += [writer, up_writer]
        await asyncio.gather(self._pipe(reader, up_writer), self._pipe(up_reader, writer))

    async def _pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError):
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        writer.close()

    async def close(self) -> None:
        self.server.close()
        for writer in self._writers:
            writer.close()
        await self.server.wait_closed()


@pytest.mark.asyncio
async def test_the_loop_reaches_a_restarted_service_behind_a_port_proxy() -> None:
    """While SPACE starts, its port proxy may tie a connection to something else, whose
    404s must not outlast the restart."""
    space, other = StandInE2B(), TestServer(web.Application())
    await space.server.start_server()
    await other.start_server()
    assert space.server.port and other.port
    proxy = Forwarder(other.port)
    port = await proxy.start()
    runners = CloudRunners(ctx=MagicMock(), leases=MagicMock())  # only its sessions are used
    settings = cloud.parse_settings(
        {
            "template": "t",
            "api_url": f"http://api.local.e2b.test:{port}",
            "connect_to": "127.0.0.1",
        }
    )
    provider = E2BProvider(runners._client(settings), settings, "e2b_key_1234")
    try:
        with pytest.raises(ProviderError, match="not the sandbox service") as wrong:
            for _ in range(2):
                await provider.list({})
        assert wrong.value.status == 404
        proxy.port = space.server.port
        assert len(await provider.list({})) == 2
    finally:
        await provider.http.close()
        await proxy.close()
        await space.server.close()
        await other.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ['{"ok": true}', "<html>starting</html>"])
async def test_an_answer_that_is_no_list_is_not_read_as_no_sandboxes(answer: str) -> None:
    async def hello(_request: web.Request) -> web.Response:
        return web.Response(text=answer)

    app = web.Application()
    app.router.add_get("/v2/sandboxes", hello)
    server = TestServer(app)
    await server.start_server()
    settings = cloud.parse_settings({"template": "t", "api_url": f"http://127.0.0.1:{server.port}"})
    try:
        async with provider_session(settings) as http:
            with pytest.raises(ProviderError, match="malformed"):
                await E2BProvider(http, settings, "e2b_key_1234").list({})
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_the_loop_keeps_one_session_per_pin() -> None:
    runners = CloudRunners(ctx=MagicMock(), leases=MagicMock())  # only its sessions are used
    hosted = cloud.parse_settings({"template": "t"})
    space = cloud.parse_settings(
        {"template": "t", "api_url": "http://api.local.e2b.test:28080", "connect_to": "127.0.0.1"}
    )
    shared, pinned = runners._client(hosted), runners._client(space)
    try:
        assert runners._client(hosted) is shared and runners._client(space) is pinned
        assert pinned is not shared
        assert isinstance(pinned.connector._resolver, PinnedResolver)  # type: ignore[union-attr]
        assert not isinstance(shared.connector._resolver, PinnedResolver)  # type: ignore[union-attr]
        assert shared.connector.force_close and pinned.connector.force_close  # type: ignore[union-attr]
    finally:
        await shared.close()
        await pinned.close()
