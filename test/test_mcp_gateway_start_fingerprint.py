"""With the runtime fabric on, a gateway takes the code fingerprint its own gatewayd has read.

The manager compares the fingerprint of its own code with the one a daemon answers with. Main
reads it before its election, a walk of the whole package that no daemon needs to start, and
that takes its turn with every other thread of the boot, file by file. So on, the process the
manager has just started from the same package reads it for both. Any other answer is compared
with what this process reads itself (``manager_http_regrant``).
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import code_fingerprint as cf
from kiro_crew import opt2_pycache
from kiro_crew.edition_locks import runtime_fabric_on as fabric_is_on
from kiro_crew.env import pinned_gateway_spec_path
from kiro_crew.mcp_gateway import gatewayd
from kiro_crew.mcp_gateway import manager as manager_mod
from kiro_crew.mcp_gateway.manager import GatewayManager, GatewaySpec
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

_OWN, _DAEMONS = "read here", "read by the daemon"


class _Start:
    """A manager's start whose parts only note their turn."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.turns: list[str] = []
        #: What the daemon that is there answers, and the one that is spawned.
        self.incumbent: dict[str, Any] | None = None
        self.spawned: dict[str, Any] | None = self.pong()
        self.manager = manager = GatewayManager(GatewaySpec(socket_path=tmp_path / "gw.sock"))
        drifted = manager._code_drift

        async def ping() -> Any:
            self.turns.append("ping")
            return self.incumbent

        async def spawn() -> dict[str, Any] | None:
            self.turns.append("spawn")
            process = SimpleNamespace(pid=UNALLOCATABLE_PID, returncode=None)
            manager._process = process  # type: ignore[assignment]
            return self.spawned

        def read(_root: Path) -> str:
            with contextlib.suppress(RuntimeError):  # raised in a worker thread, its place
                asyncio.get_running_loop()
                self.turns.append("on the loop")
            self.turns.append("read")
            return _OWN

        def drift(pong: dict[str, Any]) -> bool:
            self.turns.append("compare")
            return drifted(pong)

        async def watch() -> None:
            return None

        monkeypatch.setattr(manager, "_ping_payload", ping)
        monkeypatch.setattr(manager, "_spawn_and_confirm", spawn)
        monkeypatch.setattr(manager, "_code_drift", drift)
        monkeypatch.setattr(manager, "_run_watchdog", watch)
        monkeypatch.setattr(cf, "_git_fingerprint", read)

    def pong(self, **other: Any) -> dict[str, Any]:
        """What the process the manager starts answers; *other* fields differ."""
        answer = {
            "type": "pong",
            "pid": UNALLOCATABLE_PID,
            "fingerprint": _DAEMONS,
            "code_origin": cf.code_origin(),
            "runtime_fabric": fabric_is_on(),
            "opt2_launch": opt2_pycache.launch_decision(),
            "gateway_path": pinned_gateway_spec_path(),
        }
        return answer | other

    async def turns_of_a_start(self, comes_up: bool = True) -> list[str]:
        assert await finished(self.manager.start(), "the start") is comes_up
        return self.turns


@pytest.fixture(autouse=True)
def _fresh_cache():
    cf.code_fingerprint.cache_clear()
    yield
    cf.code_fingerprint.cache_clear()


@pytest.fixture
def start(tmp_path, monkeypatch) -> _Start:
    return _Start(tmp_path, monkeypatch)


@pytest.mark.asyncio
async def test_the_value_its_own_daemon_has_read_is_taken(runtime_fabric_on, start):
    assert await start.turns_of_a_start() == ["ping", "spawn", "compare"]
    assert cf.code_fingerprint() == _DAEMONS
    # From here on it is what this process runs: a daemon of other code is told from it.
    assert not start.manager._code_drift(start.pong())
    assert start.manager._code_drift(start.pong(fingerprint="other code"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "other",
    [
        {"pid": UNALLOCATABLE_PID - 1},
        {"code_origin": "0.0.0 /another/install"},
        {"code_origin": None},
    ],
    ids=["another-daemons", "another-installs", "no-origin"],
)
async def test_any_other_value_is_compared_with_what_is_read_here(runtime_fabric_on, start, other):
    start.spawned = start.pong(fingerprint=_OWN, **other)
    assert await start.turns_of_a_start() == ["ping", "spawn", "read", "compare"]
    assert cf.code_fingerprint() == _OWN


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["", None, 7])
async def test_a_daemon_that_names_no_fingerprint_gives_none(runtime_fabric_on, start, value):
    start.spawned = start.pong(fingerprint=value)
    turns = await start.turns_of_a_start(comes_up=False)
    assert turns[:4] == ["ping", "spawn", "read", "compare"]
    assert cf.code_fingerprint() == _OWN


@pytest.mark.asyncio
async def test_a_value_read_here_first_stands(runtime_fabric_on, start):
    """The package was replaced since: the daemon that runs the new code is not this one's."""
    assert cf.code_fingerprint() == _OWN
    await start.turns_of_a_start(comes_up=False)
    assert cf.code_fingerprint() == _OWN


@pytest.mark.asyncio
async def test_a_daemon_that_is_there_is_compared_with_what_is_read_here(runtime_fabric_on, start):
    start.incumbent = start.pong(fingerprint=_OWN)
    assert await start.turns_of_a_start() == ["ping", "read", "compare"]


@pytest.mark.asyncio
async def test_a_start_that_fails_has_read_it_here(runtime_fabric_on, start):
    """So a later start compares its daemon with the code this process began with."""
    start.spawned = None
    assert await start.turns_of_a_start(comes_up=False) == ["ping", "spawn", "read"]


@pytest.mark.asyncio
async def test_off_it_is_read_first_as_on_main(runtime_fabric_off, start):
    start.spawned = start.pong(fingerprint=_OWN)
    assert await start.turns_of_a_start() == ["read", "ping", "spawn", "compare"]
    assert "code_origin" not in gatewayd._pong_payload()


@pytest.mark.asyncio
async def test_a_real_gatewayd_reads_it_for_its_gateway(
    runtime_fabric_on, tmp_path, short_sock_dir, monkeypatch
):
    for name in ("_git_fingerprint", "_mtime_fingerprint"):
        monkeypatch.setattr(cf, name, lambda _root: _OWN)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(manager_mod, "_PING_TIMEOUT_SECS", FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(manager_mod, "_SOCKET_READY_TIMEOUT_SECS", FALLBACK_TIMEOUT_SECS)
    manager = GatewayManager(GatewaySpec(socket_path=short_sock_dir / "gw.sock"))
    try:
        assert await finished(manager.start(), "the start")
        pong = await manager._ping_payload()
        assert pong is not None and not manager._adopted
        assert cf.code_fingerprint() == pong["fingerprint"] != _OWN
    finally:
        await finished(manager.shutdown(), "the daemon's stop")
