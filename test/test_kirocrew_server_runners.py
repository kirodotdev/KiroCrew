"""Registered runners, server side: registration, the long poll, reports, lost work.

The runner API runs on a loopback ``TestServer`` (port 0); the backend is driven
directly. Time is the store's injected clock.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew.kirocrew_server.config import parse_config
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools.leases import ACTION_LEASE_END
from kiro_crew.kirocrew_server.sandboxes.runners import (
    BODY_MAX_BYTES,
    MAX_WORK_CLAIMS,
    POLL_PATH,
    REGISTER_PATH,
    REPORT_PATH,
    RunnerApi,
    RunnerQueue,
)
from kiro_crew.kirocrew_server.store import Store
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.asyncio

ISSUER = "https://crews.example.com"
LEASE = "l-aaaaaaaaaaaaaaaa"


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _config(tmp_path: Path) -> Any:
    return parse_config(
        {
            "public_url": ISSUER,
            "auth": {
                "providers": [
                    {"id": "okta", "issuer": "https://example.okta.com", "client_id": "abc"}
                ]
            },
        },
        tmp_path,
    )


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.clock = Clock()
        self.store = Store(tmp_path / "state.db", clock=self.clock)
        self.ctx = ServerContext(
            config=_config(tmp_path),
            store=self.store,
            clock=self.clock,
        )
        self.queue = RunnerQueue()
        self.api = RunnerApi(self.ctx, self.queue)
        self.owner = self.store.upsert_member(
            provider="okta",
            issuer="https://example.okta.com",
            subject="ada",
            email="ada@example.com",
            name="Ada",
            groups=(),
            make_admin=True,
        )
        self.server: TestServer | None = None
        self.http: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> "World":
        app = web.Application()
        self.api.install(app)
        self.server = TestServer(app, host="127.0.0.1", port=0)
        await self.server.start_server()
        self.http = aiohttp.ClientSession()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        assert self.http is not None and self.server is not None
        await self.http.close()
        await self.server.close()
        self.store.close()

    def url(self, path: str) -> str:
        assert self.server is not None
        return str(self.server.make_url(path))

    async def post(self, path: str, body: Any, token: str = "") -> tuple[int, Any]:
        assert self.http is not None
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with self.http.post(self.url(path), json=body, headers=headers) as resp:
            return resp.status, await resp.json(content_type=None)

    def registration(self, labels: tuple[str, ...] = ()) -> str:
        return self.store.create_registration_token(self.owner.id, labels, 3600)

    async def register(self, name: str, labels: list[str], capacity: int = 2) -> tuple[str, str]:
        status, body = await self.post(
            REGISTER_PATH,
            {
                "registration_token": self.registration(tuple(x.lower() for x in labels)),
                "name": name,
                "labels": labels,
                "capacity": capacity,
                "info": {"engine": "none"},
            },
        )
        assert status == 200, body
        return body["runner_id"], body["runner_token"]

    def queue_work(self, runner_id: str) -> int:
        work_id = self.store.enqueue_work(
            runner_id, LEASE, ACTION_LEASE_END, {"lease_id": LEASE, "folder": "ws"}
        )
        self.queue.notify(runner_id)
        return work_id

    def work(self, work_id: int) -> Any:
        return self.store._one("SELECT * FROM runner_work WHERE id = ?", (work_id,))


async def test_a_runner_takes_only_the_labels_its_token_grants(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        token = world.registration(("dev",))
        body = {"registration_token": token, "name": "box-1", "labels": ["dev", "prod"]}
        status, answer = await world.post(REGISTER_PATH, {**body, "capacity": 1})
        assert status == 403 and answer["error"]["code"] == "labels_not_allowed"
        # The refusal spends nothing; naming no labels takes the token's.
        status, answer = await world.post(REGISTER_PATH, {**body, "labels": [], "capacity": 1})
        assert status == 200 and answer["labels"] == ["dev"]


async def test_a_registration_token_registers_one_runner_and_is_audited(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        token = world.registration(("gpu", "site-a"))
        body = {"registration_token": token, "name": "box-1", "labels": ["GPU"], "capacity": 3}
        status, answer = await world.post(REGISTER_PATH, body)
        assert status == 200
        assert answer["runner_token"].startswith("pcr_")
        assert answer["labels"] == ["gpu"]
        assert answer["capacity"] == 3
        runner = world.store.runner_for_token(answer["runner_token"])
        assert runner is not None and runner.name == "box-1"
        status, again = await world.post(REGISTER_PATH, body)
        assert status == 403 and again["error"]["code"] == "registration_refused"
        actions = [e.action for e in world.store.audit_entries(limit=10)]
        assert "runner.register" in actions and "runner.register_refused" in actions


@pytest.mark.parametrize(
    "change, code",
    [
        ({"name": "bad name"}, "invalid_name"),
        ({"capacity": 0}, "invalid_capacity"),
        ({"capacity": True}, "invalid_capacity"),
        ({"labels": ["no spaces"]}, "invalid_labels"),
        ({"registration_token": ""}, "invalid_request"),
    ],
)
async def test_a_malformed_registration_is_refused(tmp_path: Path, change: dict, code: str) -> None:
    async with World(tmp_path) as world:
        body = {"registration_token": world.registration(), "name": "box", "capacity": 1}
        body.update(change)
        status, answer = await world.post(REGISTER_PATH, body)
        assert status == 400 and answer["error"]["code"] == code


async def test_bodies_are_bounded_and_the_poll_needs_a_runner_token(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        assert world.http is not None
        too_big = b"x" * (BODY_MAX_BYTES + 1)
        async with world.http.post(world.url(REGISTER_PATH), data=too_big) as resp:
            assert resp.status == 413
        status, answer = await world.post(POLL_PATH, {"wait": 0}, token="pcr_nope")
        assert status == 401
        status, answer = await world.post(REPORT_PATH, {}, token="")
        assert status == 401


async def test_the_runner_records_what_its_agent_reports(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        runner_id, token = await world.register("a", [])
        runner = world.store.runner(runner_id)
        assert runner is not None and runner.info == {"agent": {"engine": "none"}}
        await world.post(POLL_PATH, {"wait": 0, "info": {"engine": "docker"}}, token=token)
        runner = world.store.runner(runner_id)
        assert runner is not None and runner.info == {"agent": {"engine": "docker"}}


async def test_the_long_poll_wakes_when_work_is_queued(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        runner_id, token = await world.register("a", [])
        world.api.long_poll_seconds = 30.0
        poll = asyncio.ensure_future(world.post(POLL_PATH, {"wait": 30}, token=token))
        await asyncio.sleep(0)
        world.queue_work(runner_id)
        status, answer = await asyncio.wait_for(poll, timeout=FALLBACK_TIMEOUT_SECS)
        assert status == 200
        assert [(w["lease_id"], w["action"]) for w in answer["work"]] == [(LEASE, ACTION_LEASE_END)]


async def test_a_report_finishes_work(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        runner_id, token = await world.register("a", [])
        work_id = world.queue_work(runner_id)
        _, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        (item,) = answer["work"]
        assert item["id"] == work_id and "secrets" not in item
        status, done = await world.post(
            REPORT_PATH,
            {"results": [{"id": work_id, "ok": False, "detail": "x" * 5000}]},
            token=token,
        )
        assert status == 200 and done["finished"] == 1
        row = world.work(work_id)
        assert row["state"] == "failed"
        # A report for work it does not hold finishes nothing.
        status, done = await world.post(
            REPORT_PATH, {"results": [{"id": work_id, "ok": True}]}, token=token
        )
        assert status == 200 and done["finished"] == 0


async def test_work_a_lost_poll_answer_took_is_handed_out_again(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        runner_id, token = await world.register("a", [])
        work_id = world.queue_work(runner_id)
        status, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        (first,) = answer["work"]
        # The answer never reached the runner, which polls again later.
        world.clock.now += 30
        status, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        assert status == 200
        (again,) = answer["work"]
        assert again["id"] == first["id"] == work_id


async def test_work_lost_on_every_claim_fails_and_says_so(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        runner_id, token = await world.register("a", [])
        work_id = world.queue_work(runner_id)
        for _ in range(MAX_WORK_CLAIMS):
            status, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
            assert len(answer["work"]) == 1
            world.clock.now += 30
        status, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        assert status == 200 and answer["work"] == []
        row = world.work(work_id)
        assert row["state"] == "failed" and '"lost"' in row["result_json"]
        assert "runner.work_lost" in [e.action for e in world.store.audit_entries(limit=20)]


async def test_work_the_runner_says_it_is_still_doing_stays_claimed(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        runner_id, token = await world.register("a", [])
        work_id = world.queue_work(runner_id)
        await world.post(POLL_PATH, {"wait": 0}, token=token)
        world.clock.now += 30
        _, answer = await world.post(POLL_PATH, {"wait": 0, "working": [work_id]}, token=token)
        assert answer["work"] == []
        assert world.work(work_id)["state"] == "claimed"


async def test_a_reported_item_is_not_reclaimed(tmp_path: Path) -> None:
    async with World(tmp_path) as world:
        runner_id, token = await world.register("a", [])
        work_id = world.queue_work(runner_id)
        _, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        (item,) = answer["work"]
        status, done = await world.post(
            REPORT_PATH, {"results": [{"id": item["id"], "ok": True}]}, token=token
        )
        assert status == 200 and done["finished"] == 1
        world.clock.now += 30
        _, answer = await world.post(POLL_PATH, {"wait": 0}, token=token)
        assert answer["work"] == []
        assert world.work(work_id)["state"] == "done"
