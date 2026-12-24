"""The runner agent against the real runner API on a loopback ``TestServer``.

A static runner (one-time registration token) registers, polls and reports; the
agent's lifecycle (back-off, a refused token) and its flags are checked here. Lease
work, pool enrollment and lease commands are ``test_kirocrew_server_runner_pool_agent``.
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
from kiro_crew.kirocrew_server.sandboxes.runner_agent import (
    AgentError,
    RunnerAgent,
    RunnerState,
    main,
)
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import LEASES_ONLY_ENGINE
from kiro_crew.kirocrew_server.sandboxes.runners import RunnerApi, RunnerQueue
from kiro_crew.kirocrew_server.store import Store

ISSUER = "https://crews.example.com"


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


class Server:
    """The runner API over a real store, on loopback port 0."""

    def __init__(self, tmp_path: Path) -> None:
        self.store = Store(tmp_path / "server" / "state.db")
        self.ctx = ServerContext(config=_config(tmp_path), store=self.store)
        self.queue = RunnerQueue()
        self.owner = self.store.upsert_member(
            provider="okta",
            issuer="https://example.okta.com",
            subject="ada",
            email="ada@example.com",
            name="Ada",
            groups=(),
            make_admin=True,
        )
        self.http_server: TestServer | None = None

    async def __aenter__(self) -> "Server":
        app = web.Application()
        RunnerApi(self.ctx, self.queue).install(app)
        self.http_server = TestServer(app, host="127.0.0.1", port=0)
        await self.http_server.start_server()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        assert self.http_server is not None
        await self.http_server.close()
        self.store.close()

    @property
    def url(self) -> str:
        assert self.http_server is not None
        return str(self.http_server.make_url("")).rstrip("/")


def _agent(server_url: str, state_dir: Path, token: str, **kw: Any) -> RunnerAgent:
    return RunnerAgent(
        server=server_url,
        token=token,
        name="box-1",
        labels=["site-a"],
        capacity=2,
        state_dir=state_dir,
        engine=LEASES_ONLY_ENGINE,
        **kw,
    )


@pytest.mark.asyncio
async def test_a_static_runner_registers_and_polls(tmp_path: Path) -> None:
    async with Server(tmp_path) as server:
        token = server.store.create_registration_token(server.owner.id, ("site-a",), 3600)
        agent = _agent(server.url, tmp_path / "runner", token)
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            assert await agent.cycle(http, wait=0) == 0
        runner = server.store.runner(agent.runner_id)
        assert runner is not None and runner.labels == ("site-a",)
        assert runner.info["agent"]["engine"] == LEASES_ONLY_ENGINE
        assert "crews" not in runner.info
        # The registration token is spent; the runner token is what it keeps.
        assert RunnerState(tmp_path / "runner").load(server.url) == (
            agent.runner_id,
            agent._runner_token,
        )


@pytest.mark.asyncio
async def test_work_the_runner_does_not_do_is_refused(tmp_path: Path) -> None:
    async with Server(tmp_path) as server:
        agent = _agent(server.url, tmp_path / "runner", "pcr_x")
        result = await agent.do({"id": 7, "action": "start", "payload": {}})
        assert result == {"id": 7, "ok": False, "detail": "unknown work 'start'"}


@pytest.mark.asyncio
async def test_the_agent_backs_off_while_the_server_is_unreachable(tmp_path: Path) -> None:
    async with Server(tmp_path) as server:
        url = server.url
    pauses: list[float] = []
    agent: RunnerAgent

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) == 5:
            agent.stop()

    agent = _agent(url, tmp_path / "runner", "pcr_x", sleep=sleep)
    assert await asyncio.wait_for(agent.run(), timeout=30) == 0
    assert pauses == [1.0, 2.0, 4.0, 8.0, 16.0]


@pytest.mark.asyncio
async def test_a_revoked_runner_token_ends_the_agent(tmp_path: Path) -> None:
    async with Server(tmp_path) as server:
        agent = _agent(server.url, tmp_path / "runner", "pcr_revoked")
        assert await asyncio.wait_for(agent.run(), timeout=30) == 3


@pytest.mark.asyncio
async def test_a_refused_registration_ends_the_agent_instead_of_retrying(tmp_path: Path) -> None:
    async with Server(tmp_path) as server:
        # The token grants site-b; the agent asks for site-a, which no retry can change.
        token = server.store.create_registration_token(server.owner.id, ("site-b",), 3600)
        pauses: list[float] = []

        async def sleep(seconds: float) -> None:
            pauses.append(seconds)

        agent = _agent(server.url, tmp_path / "runner", token, sleep=sleep)
        assert await asyncio.wait_for(agent.run(), timeout=30) == 3
        assert pauses == []


def test_the_server_url_must_be_https_unless_loopback(tmp_path: Path) -> None:
    with pytest.raises(AgentError):
        _agent("http://crews.example.com", tmp_path, "pcr_x")
    argv = ["--server", "http://crews.example.com", "--token", "pcreg_x"]
    assert main([*argv, "--state-dir", str(tmp_path / "s"), "--engine", "none"]) == 2


def test_the_state_file_is_per_server(tmp_path: Path) -> None:
    state = RunnerState(tmp_path)
    state.save("https://a.example.com", "r-1", "pcr_a")
    assert state.load("https://a.example.com") == ("r-1", "pcr_a")
    assert state.load("https://b.example.com") is None
