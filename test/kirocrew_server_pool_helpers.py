"""A whole Kiro Crew Server for runner-pool tests: an admin, a member, a clock.

Shared by the pool tests and the pool runner agent tests.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

from aiohttp.test_utils import TestClient
from kirocrew_server_helpers import Browser, Clock, make_ctx, running

from kiro_crew.connected_servers.lease_secret_contract import LEASE_SECRET_HEADER
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools.api import LEASES_KEY
from kiro_crew.kirocrew_server.pools.leases import LeaseService
from kiro_crew.kirocrew_server.sandboxes.runner_agent import RunnerAgent
from kiro_crew.testing.wait import async_wait_until

ADMIN = "boss@corp.example"
LINUX = {"os": "linux", "arch": "x86_64", "cpu": 8, "memory_gb": 32}
MAC = {"os": "darwin", "arch": "aarch64", "os_version": "15.1", "cpu": 10}


@dataclass
class World:
    ctx: ServerContext
    client: TestClient
    clock: Clock
    admin: Browser
    ada: Browser

    @property
    def leases(self) -> LeaseService:
        service = self.ctx.extras[LEASES_KEY]
        assert isinstance(service, LeaseService)
        return service

    def pass_time(self, seconds: float) -> None:
        """Let ``seconds`` go by with the server up: its loops kept their leads throughout.

        Moving ``clock.now`` alone is a computer that slept, and once a loop turns
        the server gives that time back (``pools.leadership``).
        """
        self.clock.now += seconds
        self.ctx.store._run("UPDATE leader_leases SET expires_at = ?", (self.clock.now,))

    async def runner_call(self, path: str, token: str, body: Any = None) -> tuple[int, Any]:
        async with self.client.post(
            path, json=body or {}, headers={"Authorization": f"Bearer {token}"}
        ) as response:
            return response.status, await response.json()

    async def enroll(self, secret: str, name: str, facts: Any, **extra: Any) -> dict[str, Any]:
        async with self.client.post(
            "/runner/v1/register",
            json={"enrollment_token": secret, "name": name, "capacity": 2, "facts": facts, **extra},
        ) as response:
            body = await response.json()
            assert response.status == 200, body
            return dict(body)

    async def poll(self, token: str) -> dict[str, Any]:
        status, body = await self.runner_call("/runner/v1/poll", token, {"wait": 0})
        assert status == 200, body
        return dict(body)


async def run_out(agent: RunnerAgent, http: Any) -> None:
    """One turn of the agent, what it began in the background, and the report of that."""
    await agent.cycle(http, wait=0)
    await async_wait_until(lambda: all(task.done() for _id, task in agent._running.values()))
    await agent.cycle(http, wait=0)


def lease_secret(asked: dict[str, Any]) -> dict[str, str]:
    """The header that opens the lease a ``POST /leases`` answer (``asked``) handed out."""
    return {LEASE_SECRET_HEADER: str(asked["exec_secret"])}


@asynccontextmanager
async def world(tmp_path: Path) -> AsyncIterator[World]:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock)
    async with running(ctx) as client:
        admin, ada = Browser(client), Browser(client)
        await admin.dev_login(ADMIN)
        await ada.dev_login("ada@corp.example", "Ada")
        yield World(ctx, client, clock, admin, ada)


async def pool_of(w: World, **settings: Any) -> dict[str, Any]:
    status, body, _ = await w.admin.post(
        "/api/v1/admin/pools", {"name": "Build", "settings": settings}
    )
    assert status == 201, body
    return dict(body["pool"])


async def enroll_token(w: World, pool_id: str, **extra: Any) -> dict[str, Any]:
    status, body, _ = await w.admin.post(
        f"/api/v1/admin/pools/{pool_id}/tokens", {"kind": "enroll", **extra}
    )
    assert status == 201, body
    return dict(body)


async def default_group(w: World) -> dict[str, Any]:
    """The Default compute group the first start shares every pool with everyone in."""
    status, body, _ = await w.admin.get("/api/v1/admin/compute-groups")
    assert status == 200, body
    return dict(next(g for g in body["groups"] if g["name"] == "Default"))


async def share_with(w: World, group_id: str, **change: Any) -> dict[str, Any]:
    """Change a compute group (``everyone=False`` narrows it to its ``members``)."""
    status, body, _ = await w.admin.request(
        "PATCH", f"/api/v1/admin/compute-groups/{group_id}", json_body=change
    )
    assert status == 200, body
    return dict(body["group"])
