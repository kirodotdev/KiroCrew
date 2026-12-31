"""``knowledge.extraction_effort`` reaches a running extraction pool with no restart.

The pool resolves its effort when it starts, so a pool that scales to zero picks a
new value up at its next start. A pool with no idle TTL never scales down on its
own, so a change recycles it at its next idle boundary, the way a width or harness
change does; an ingest already running keeps the effort it started with.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from llm_pool_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _config_dir_tracks_patched_home,
    _real_client_without_io,
)

from kiro_crew.agent_sdk import backends as acp_backends
from kiro_crew.config import schema
from kiro_crew.knowledge import extraction_backend
from kiro_crew.knowledge import llm_pool as llm_pool_mod
from kiro_crew.knowledge.llm_pool import LLMPool

OPENCODE = acp_backends.ACP_BACKEND_OPENCODE
KEY = "extraction_effort"


@pytest.fixture(autouse=True)
def _registry(_floor_monkeypatch):
    for name in ("_baseline", "_selectable"):
        _floor_monkeypatch.setattr(acp_backends, name, {OPENCODE})
    _floor_monkeypatch.setattr(
        extraction_backend, "configured_harness_sandbox_mode", lambda _b: "auto"
    )
    _floor_monkeypatch.setattr(extraction_backend, "sandbox_floor_refusal", lambda _b, _m: "")
    llm_pool_mod._WARNED_UNSAFE_BACKENDS.clear()


@pytest.fixture
def pool_env(monkeypatch):
    config: dict = {"agent": {"acp_backend": OPENCODE}, "knowledge": {KEY: "high"}}
    built: list[object] = []

    class _Worker:
        def __init__(self, **kwargs: object) -> None:
            built.append(kwargs["effort"])
            self.alive = True

        async def start(self) -> None:
            return None

        async def shutdown(self) -> None:
            self.alive = False

        def is_alive(self) -> bool:
            return self.alive

    monkeypatch.setattr(llm_pool_mod, "_read_config", lambda: config)
    monkeypatch.setattr(llm_pool_mod, "AcpWorker", _Worker)
    return config, built


def test_the_effort_is_not_restart_marked() -> None:
    assert schema.requires_restart("knowledge.extraction_effort") is False


@pytest.mark.asyncio
async def test_without_an_idle_ttl_a_new_effort_recycles_the_pool_once_idle(pool_env):
    config, built = pool_env
    config["knowledge"]["pool_idle_ttl_secs"] = 0
    pool = LLMPool(pool_size=1, effort_key=KEY, fallback_effort="high")
    try:
        idx, _ = await pool.acquire()
        config["knowledge"][KEY] = "low"
        await pool.reconfigure(config)
        assert pool._started, "an ingest in flight keeps its workers"
        before = set(llm_pool_mod._BACKGROUND_TASKS)
        pool.release(idx)
        await asyncio.gather(*(llm_pool_mod._BACKGROUND_TASKS - before))
        assert not pool._started
        await pool.acquire()
        assert built == ["high", "low"]
    finally:
        await pool.shutdown()


@pytest.mark.asyncio
async def test_with_an_idle_ttl_the_next_scale_to_zero_applies_it(pool_env):
    config, built = pool_env
    config["knowledge"]["pool_idle_ttl_secs"] = 300
    pool = LLMPool(pool_size=1, effort_key=KEY, fallback_effort="high")
    try:
        await pool.start()
        config["knowledge"][KEY] = "low"
        await pool.reconfigure(config)
        assert pool._started and built == ["high"]
        pool._idle_since = time.monotonic() - 301
        assert await pool._maybe_scale_to_zero()
        await pool.acquire()
        assert built == ["high", "low"]
    finally:
        await pool.shutdown()


@pytest.mark.asyncio
async def test_an_unchanged_effort_leaves_an_idle_pool_running(pool_env):
    config, built = pool_env
    config["knowledge"]["pool_idle_ttl_secs"] = 0
    pool = LLMPool(pool_size=1, effort_key=KEY, fallback_effort="high")
    try:
        await pool.start()
        await pool.reconfigure(config)
        assert pool._started and built == ["high"]
    finally:
        await pool.shutdown()


def test_the_pool_subscribes_to_the_effort() -> None:
    pool = LLMPool(pool_size=1, effort_key=KEY)
    assert "knowledge.extraction_effort" in pool._config_sub.prefixes
