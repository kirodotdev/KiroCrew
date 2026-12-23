"""A clean gatewayd stop leaves every per-chat copy scope stopped or on the record.

The copies' scope stops start once ``pool.shutdown_all`` has ended
their processes, and ``run_gatewayd`` returned before they finished, removing the
record the next gatewayd reaps. These tests run the real ``run_gatewayd`` ending.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Iterator

import pytest

from kiro_crew.mcp_gateway import backend_record, per_chat_copy
from kiro_crew.mcp_gateway.pool import BackendPool
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = [
    pytest.mark.xdist_group("mcp_gateway"),
    pytest.mark.skipif(sys.platform == "win32", reason="gatewayd's socket is unix-only here"),
    pytest.mark.usefixtures("runtime_fabric_on"),  # per-chat copies run only with the fabric on
]


def _unit(i: int) -> str:
    return f"kirocrew-pc-{i:016x}.scope"


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    per_chat_copy._LIVE_SCOPES.clear()
    yield
    per_chat_copy._LIVE_SCOPES.clear()
    backend_record.set_target(None, None)


class _Copy:
    """A copy's process: it ends when the pool shuts down, as ``shutdown_all`` ends it."""

    returncode = None

    def __init__(self, ended: asyncio.Event) -> None:
        self._ended = ended

    async def wait(self) -> int:
        await self._ended.wait()
        return 0


async def _run_and_stop(
    tmp_path: Path,
    short_sock_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    copies: int,
    stop: Any,
    waited_for: asyncio.Event,
) -> tuple[Path, list[str]]:
    from kiro_crew.mcp_gateway import gatewayd as gw
    from kiro_crew.mcp_gateway import transport

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(per_chat_copy, "stop_scope", stop)
    ended = asyncio.Event()
    real_shutdown = BackendPool.shutdown_all

    async def _shutdown_all(self: BackendPool, *args: Any, **kwargs: Any) -> Any:
        try:
            return await real_shutdown(self, *args, **kwargs)
        finally:
            ended.set()

    monkeypatch.setattr(BackendPool, "shutdown_all", _shutdown_all)
    real_finish = per_chat_copy.finish_scope_stops

    async def _finish(timeout: float) -> list[str]:
        waited_for.set()
        return await real_finish(timeout)

    monkeypatch.setattr(per_chat_copy, "finish_scope_stops", _finish)
    sock = short_sock_dir / "gw.sock"
    stop_event = asyncio.Event()
    daemon = asyncio.create_task(
        gw.run_gatewayd(
            sock, max_backends=1, idle_timeout_secs=60, stop_event=stop_event
        )  # flake-ok: the idle sweep never fires
    )

    async def _bound() -> bool:
        assert not daemon.done(), "gatewayd exited before binding"
        return await asyncio.to_thread(transport.endpoint_exists, sock)

    await async_wait_until(_bound)
    units = [_unit(i) for i in range(copies)]
    for unit in units:
        backend = type("B", (), {"process": _Copy(ended)})()
        per_chat_copy._LIVE_SCOPES[unit] = (0, None)
        per_chat_copy.discard_wrap_on_exit(backend, None, unit)
    stop_event.set()
    await asyncio.wait_for(daemon, timeout=60)
    return backend_record.record_path(sock), units


async def _quick_stop(stopped: list[str], unit: str) -> bool:
    stopped.append(unit)
    return True


@pytest.mark.asyncio
@pytest.mark.parametrize("copies", [1, 10])
async def test_a_clean_stop_waits_for_its_copies_scope_stops(
    tmp_path: Path, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch, copies: int
) -> None:
    from kiro_crew.mcp_gateway import gatewayd as gw

    # The stops end once the daemon waits for them, so its bound is never what decides.
    monkeypatch.setattr(gw, "_COPY_SCOPE_STOPS_SECS", FALLBACK_TIMEOUT_SECS)
    stopped: list[str] = []
    waited_for = asyncio.Event()

    async def _stop(unit: str) -> bool:
        await waited_for.wait()
        return await _quick_stop(stopped, unit)

    record, units = await _run_and_stop(
        tmp_path, short_sock_dir, monkeypatch, copies, _stop, waited_for
    )
    assert sorted(stopped) == sorted(units)
    assert not record.exists()


@pytest.mark.asyncio
async def test_a_stop_that_hangs_past_the_bound_leaves_its_unit_on_the_record(
    tmp_path: Path, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.mcp_gateway import gatewayd as gw

    never = asyncio.Event()

    async def _hung(unit: str) -> bool:
        await never.wait()
        return True

    monkeypatch.setattr(gw, "_COPY_SCOPE_STOPS_SECS", 0)
    record, units = await _run_and_stop(
        tmp_path, short_sock_dir, monkeypatch, 2, _hung, asyncio.Event()
    )
    assert backend_record.parse_units(record.read_text(encoding="utf-8")) == units
    assert backend_record.parse(record.read_text(encoding="utf-8")) == []
    for task in list(per_chat_copy._WRAP_REAPS):
        task.cancel()


@pytest.mark.asyncio
async def test_a_clean_stop_with_no_copies_removes_the_record(
    tmp_path: Path, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record, units = await _run_and_stop(
        tmp_path,
        short_sock_dir,
        monkeypatch,
        0,
        lambda unit: _quick_stop([], unit),
        asyncio.Event(),
    )
    assert units == [] and not record.exists()


@pytest.mark.asyncio
async def test_the_next_start_reaps_what_a_clean_stop_left(
    tmp_path: Path, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.mcp_gateway import gatewayd as gw

    never = asyncio.Event()

    async def _hung(unit: str) -> bool:
        await never.wait()
        return True

    monkeypatch.setattr(gw, "_COPY_SCOPE_STOPS_SECS", 0)
    record, units = await _run_and_stop(
        tmp_path, short_sock_dir, monkeypatch, 1, _hung, asyncio.Event()
    )
    for task in list(per_chat_copy._WRAP_REAPS):
        task.cancel()
    left = backend_record.detach(record)
    stopped: list[str] = []
    monkeypatch.setattr(per_chat_copy, "stop_scope", lambda unit: _quick_stop(stopped, unit))
    await backend_record.reap_all(left, reason="test")
    assert stopped == units
