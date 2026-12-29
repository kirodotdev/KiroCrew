"""The MCP config routes write the global ``mcp.json`` off the event loop.

``_write_mcp_json`` reads the file for a JSONC refusal, creates the folder and
writes atomically with an fsync. Called bare from an ``async def`` handler, a slow
home directory (a network mount) stalled every session for the length of that
write, as a slow read would. These tests spy on the
atomic writer to record the thread it ran on and whether the mcp lock was held,
and check that a cancelled request still lets its write finish under the lock.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import Any, Awaitable, Callable
from unittest.mock import MagicMock

import pytest
from handlers_mcp_coverage_helpers import sandbox_fixture  # noqa: F401
from handlers_mcp_coverage_helpers import _read_global, _request, _write_global

import kiro_crew.mcp_discovery as disc
from kiro_crew.dashboard.handlers import _shared
from kiro_crew.dashboard.handlers import mcp as mcp_mod
from kiro_crew.mcp_discovery import McpServerInfo


class _Writes:
    """Each global write as (thread id, mcp lock held); the real write still runs."""

    def __init__(self) -> None:
        self.seen: list[tuple[int, bool]] = []
        self.held = 0
        self.on_enter: Callable[[], None] | None = None
        self.release: threading.Event | None = None
        self.gate_opened: list[bool] = []
        self.loop_thread = threading.get_ident()

    def write(self, real: Callable[..., Any]) -> Callable[..., Any]:
        def _spy(path: Any, data: Any, *args: Any, **kwargs: Any) -> Any:
            self.seen.append((threading.get_ident(), self.held > 0))
            if self.on_enter is not None:
                self.on_enter()
            if self.release is not None and threading.get_ident() != self.loop_thread:
                self.gate_opened.append(self.release.wait(timeout=10))
            return real(path, data, *args, **kwargs)

        return _spy

    def counted(self, lock_factory: Callable[[], Any]) -> Callable[[], Any]:
        outer = self

        class _Counted:
            def __init__(self) -> None:
                self._inner = lock_factory()

            async def __aenter__(self) -> None:
                await self._inner.__aenter__()
                outer.held += 1

            async def __aexit__(self, *args: Any) -> None:
                outer.held -= 1
                await self._inner.__aexit__(*args)

        return _Counted


@pytest.fixture
def writes(sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> _Writes:
    rec = _Writes()
    monkeypatch.setattr(mcp_mod, "_atomic_json_write", rec.write(mcp_mod._atomic_json_write))
    monkeypatch.setattr(mcp_mod, "_get_mcp_lock", rec.counted(mcp_mod._get_mcp_lock))
    no_manager = MagicMock()
    no_manager.available.return_value = False
    monkeypatch.setattr(_shared, "_capability_manager", lambda: no_manager)
    monkeypatch.setattr(mcp_mod, "_agent_home_not_owned", lambda _name: None)
    _write_global(sandbox, {"srv": {"command": "x"}, "keep": {"command": "y"}})
    return rec


def _remove() -> Awaitable[Any]:
    return mcp_mod.api_mcp_remove(_request({"name": "srv"}))


def _detail(method: str, body: Any, name: str) -> Awaitable[Any]:
    req = _request(body, match_info={"name": name}, method=method)
    return mcp_mod.api_mcp_server_detail(req)


def _sync() -> Awaitable[Any]:
    return mcp_mod.api_mcp_sync(_request(None))


_ROUTES: dict[str, Callable[[], Awaitable[Any]]] = {
    "api_mcp_toggle": lambda: mcp_mod.api_mcp_toggle(_request({"name": "srv", "enabled": False})),
    "api_mcp_toggle_tool": lambda: mcp_mod.api_mcp_toggle_tool(
        _request({"server": "srv", "tool": "t", "enabled": False})
    ),
    "api_mcp_toggle_all": lambda: mcp_mod.api_mcp_toggle_all(_request({"enabled": False})),
    "api_mcp_remove": _remove,
    "api_mcp_server_detail_put": lambda: _detail("PUT", {"command": "node"}, "new"),
    "api_mcp_server_detail_delete": lambda: _detail("DELETE", None, "srv"),
    "api_mcp_sync": _sync,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("route", sorted(_ROUTES))
async def test_a_config_route_writes_the_global_mcp_json_off_the_loop_thread(
    writes: _Writes, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    found = [McpServerInfo(name="found", command="found-cmd")]
    monkeypatch.setattr(disc, "sync_discovered_servers", lambda: found)
    monkeypatch.setattr(disc, "kirocrew_managed_names", set)
    monkeypatch.setattr(mcp_mod, "_mcp_hot_reload_active", lambda _request: True)

    resp = await _ROUTES[route]()

    assert resp.status == 200
    assert writes.seen, "the route did not write the global mcp.json"
    assert writes.loop_thread not in {tid for tid, _ in writes.seen}, "written on the event loop"
    assert all(held for _, held in writes.seen), "written outside the mcp lock"


@pytest.mark.asyncio
async def test_a_write_moved_off_the_loop_still_lands_in_the_file(
    sandbox: SimpleNamespace, writes: _Writes
) -> None:
    resp = await _remove()

    assert resp.status == 200
    assert set(_read_global(sandbox)) == {"keep"}


@pytest.mark.asyncio
async def test_a_write_moved_off_the_loop_still_answers_its_coded_error(
    sandbox: SimpleNamespace, writes: _Writes, monkeypatch: pytest.MonkeyPatch
) -> None:
    boom = MagicMock(side_effect=OSError(28, "No space left on device"))
    monkeypatch.setattr(mcp_mod, "_atomic_json_write", boom)

    resp = await _ROUTES["api_mcp_toggle"]()

    assert resp.status == 500
    assert json.loads(resp.body)["code"]


@pytest.mark.asyncio
async def test_a_cancelled_request_keeps_the_lock_until_its_write_finished(
    sandbox: SimpleNamespace, writes: _Writes
) -> None:
    """The lock is released only after the worker thread's write returned."""
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    writes.on_enter = lambda: loop.call_soon_threadsafe(entered.set)
    writes.release = threading.Event()
    task = asyncio.ensure_future(_remove())
    await asyncio.wait_for(entered.wait(), 30)
    task.cancel()
    # Three turns of the loop: enough for a request that is not shielded to unwind.
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert not task.done(), "the request unwound while its write was still running"
    assert writes.held == 1
    writes.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert writes.held == 0
    assert writes.gate_opened == [True]
    assert set(_read_global(sandbox)) == {"keep"}
