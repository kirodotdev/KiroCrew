"""A grant of an MCP server nobody signed in to says so, and is never held up by the check."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from test_work_grant_mcp import (  # noqa: F401 -- the fixtures of the grant tests
    WORKER_KEY,
    _grant,
    _open_item,
    _worker_slot,
    _world,
    delivered,
    records,
)

from kiro_crew.dashboard.handlers import work_grant_mcp as grant

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("runtime_fabric_on")]


@pytest.mark.parametrize("backend", ["kas", "codex"])
async def test_rf_row_58_a_grant_of_an_unsigned_server_says_so(
    records, delivered, monkeypatch, backend  # noqa: F811
):
    """On KAS the worker gets no tools of it until a person signs in, so the reply names it
    and the way in. A server that is signed in, and a backend Crew starts no sign-in on,
    add nothing."""
    from kiro_crew.agent_sdk import mcp_sign_in_fabric as engine
    from kiro_crew.mcp_work_grant_mcp import run_work_grant_mcp

    async def wants(name: str) -> bool:
        return name == "slack"

    monkeypatch.setattr(engine, "wants_sign_in", wants)
    item_id = _open_item()

    status, body = await _grant(
        {"item_id": item_id, "servers": ["slack", "puppeteer"]}, slot=_worker_slot(backend)
    )

    assert status == 200 and body["servers_added"] == ["puppeteer", "slack"]
    told = run_work_grant_mcp(
        {"item_id": item_id},
        SimpleNamespace(client=MagicMock(post=lambda *a, **k: body), caller_key=""),
    )
    if backend == "kas":
        assert body["needs_sign_in"] == ["slack"]
        assert "not signed in yet: slack" in told and '"Sign in to slack"' in told
    else:
        assert "needs_sign_in" not in body and "sign" not in told


@pytest.mark.parametrize("answer", ["raises", "hangs"])
async def test_rf_row_58_a_sign_in_check_that_fails_or_hangs_never_holds_the_grant(
    records, delivered, monkeypatch, answer  # noqa: F811
):
    from kiro_crew.agent_sdk import mcp_sign_in_fabric as engine

    async def wants(name: str) -> bool:
        if answer == "raises":
            raise OSError("no config")
        await asyncio.Event().wait()
        return True

    monkeypatch.setattr(engine, "wants_sign_in", wants)
    if answer == "hangs":
        monkeypatch.setattr(grant, "SIGN_IN_CHECK_SECS", 0)
    item_id = _open_item()

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert status == 200 and body["servers_added"] == ["slack"]
    assert "needs_sign_in" not in body


async def test_rf_row_58_a_server_connected_on_the_workers_engine_is_not_asked_about(monkeypatch):
    from kiro_crew.agent_sdk import mcp_sign_in_fabric as engine

    async def wants(name: str) -> bool:
        raise AssertionError("asked")

    monkeypatch.setattr(engine, "wants_sign_in", wants)
    monkeypatch.setattr(engine, "ready_on_engine", lambda provider, name: name == "slack")
    state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda key: None))

    assert await grant._unsigned(state, WORKER_KEY, "kas", ["slack"]) == []
