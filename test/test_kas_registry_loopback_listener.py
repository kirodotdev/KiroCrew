"""The registry loopback listener: who may hold its port, and what a lost bind does.

Christoph Lumme's review of the dashboard entries (open/kiro-dashboard #310): Crew
must mark its servers as registry pointers only while this gateway holds the
listener, say so loudly when it cannot, keep the port exclusive, refuse a pid
whose start id it cannot confirm, and keep the peer lookup off the loop and
bounded. Each test uses a free port of its own, never the real 5470.
"""

from __future__ import annotations

import asyncio
import os
import socket

import pytest

from kiro_crew import kas_registry_loopback as reg
from kiro_crew.acp import kas_withheld_notice
from kiro_crew.dashboard import registry_loopback_site as site
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.testing.wait import async_wait_until, default_timeout

pytestmark = pytest.mark.xdist_group(name="kas_registry_loopback_live")


@pytest.fixture(autouse=True)
def _clean(_floor_monkeypatch):
    reg._reset_for_tests()
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    _floor_monkeypatch.setattr(reg, "LOOPBACK_PORT", port)
    _floor_monkeypatch.setattr(reg.platform_compat, "IS_WINDOWS", False)
    yield port
    reg._reset_for_tests()


def _foreign_listener(port: int) -> socket.socket:
    """Another process's listener on *port*, as a squatter would open it."""
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(1)
    return sock


def _marked() -> bool:
    return reg.marks_pointers("0.66.117", relay=False)


@pytest.mark.asyncio
async def test_a_taken_port_marks_nothing_and_says_why(_clean):
    squatter = _foreign_listener(_clean)
    try:
        assert await site.start() is False
        assert not _marked() and not reg.host_is_registry_governed()
        refusal = reg.listener_refusal()
        assert refusal.startswith("is held by ")
        # Loud in the chat: the start notice names the port and the way out.
        text = kas_withheld_notice._own_registry_part(["kirocrew-core"])
        assert "127.0.0.1:5470" in text and refusal in text and "kirocrew-core" in text
    finally:
        squatter.close()
        await site.stop()


@pytest.mark.asyncio
async def test_a_restart_that_loses_the_port_stops_marking(_clean):
    assert await site.start() is True
    assert _marked() and reg.listener_refusal() == ""
    await site.stop()
    # Between the old gateway letting go and the new one binding, nothing is marked.
    assert not _marked()
    squatter = _foreign_listener(_clean)
    try:
        assert await site.start() is False
        assert not _marked() and reg.listener_refusal()
    finally:
        squatter.close()
        await site.stop()
    # Once the port is free again, the next start takes it and clears the refusal.
    assert await site.start() is True
    assert _marked() and reg.listener_refusal() == ""
    await site.stop()


@pytest.mark.asyncio
async def test_no_one_can_bind_beside_the_held_listener(_clean):
    assert await site.start() is True
    try:
        with pytest.raises(OSError):
            _foreign_listener(_clean).close()
    finally:
        await site.stop()


def test_the_listener_sets_the_exclusive_option_on_windows(monkeypatch):
    calls: list[tuple[int, int, int]] = []

    class _Sock:
        def setsockopt(self, level, opt, value):
            calls.append((level, opt, value))

        def bind(self, addr):
            pass

        def listen(self, n):
            pass

        def setblocking(self, flag):
            pass

        def close(self):
            pass

    monkeypatch.setattr(site.socket, "socket", lambda *a, **k: _Sock())
    monkeypatch.setattr(site.platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(site.socket, "SO_EXCLUSIVEADDRUSE", 0x7FFF, raising=False)
    site._exclusive_listener("127.0.0.1", 1)
    assert calls == [(socket.SOL_SOCKET, 0x7FFF, 1)]


def _record(pid: int, token: str = "tok", started=None) -> int:
    element = {
        "name": "kirocrew-core",
        "command": "kirocrew",
        "args": ["mcp-core"],
        "env": [{"name": STUB_SESSION_TOKEN_ENV, "value": token}],
        "type": "stdio",
    }
    return reg.register(pid, reg.mark_control_plane_pointers([element]), "/w", started=started)


def test_a_pid_without_a_start_id_is_not_recorded(monkeypatch):
    monkeypatch.setattr(reg.platform_compat, "get_process_start_id", lambda _pid: None)
    assert _record(os.getpid()) == 0
    assert reg.resolve(os.getpid(), "kirocrew-core") is None


def test_an_unreadable_start_id_later_prunes_the_record(monkeypatch):
    assert _record(os.getpid()) == 1
    assert os.getpid() in reg.candidate_pids()
    # A reused pid whose start id cannot be read must not pass for the recorded one.
    monkeypatch.setattr(reg.platform_compat, "get_process_start_id", lambda _pid: None)
    assert os.getpid() not in reg.candidate_pids()


class _Transport:
    def __init__(self, peer=("127.0.0.1", 50000), sock=("127.0.0.1", 5470)):
        self._extra = {"peername": peer, "sockname": sock}

    def get_extra_info(self, key):
        return self._extra.get(key)


class _Request:
    def __init__(self, transport):
        self.transport = transport


@pytest.mark.asyncio
async def test_one_peer_lookup_per_connection(monkeypatch):
    calls = []

    def lookup(server, peer):
        calls.append(peer)
        return os.getpid()

    monkeypatch.setattr(site, "_engine_behind", lookup)
    _record(os.getpid())
    transport = _Transport()
    assert await site._attest(_Request(transport)) == os.getpid()
    assert await site._attest(_Request(transport)) == os.getpid()
    assert len(calls) == 1
    # A torn-down session's engine is not answered from the cache.
    reg.forget("tok")
    assert await site._attest(_Request(transport)) is None


@pytest.mark.asyncio
async def test_a_slow_lookup_is_refused_and_does_not_hold_the_loop(monkeypatch):
    release = asyncio.Event()
    loop = asyncio.get_running_loop()

    def slow(server, peer):
        asyncio.run_coroutine_threadsafe(release.wait(), loop).result(timeout=default_timeout())
        return os.getpid()

    monkeypatch.setattr(site, "_engine_behind", slow)
    # The lookup blocks until released, so only this bound ends the wait.
    monkeypatch.setattr(
        site, "_ATTEST_TIMEOUT_SECS", 0.2
    )  # flake-ok: the timeout under test, the lookup never answers first
    _record(os.getpid())
    ran = asyncio.Event()

    async def other_work():
        ran.set()

    other = asyncio.create_task(other_work())
    assert await site._attest(_Request(_Transport())) is None
    assert ran.is_set(), "the event loop kept running while the lookup hung"
    release.set()
    await other


@pytest.mark.asyncio
async def test_lookups_past_the_cap_are_refused(monkeypatch):
    gate = asyncio.Event()
    loop = asyncio.get_running_loop()

    def held(server, peer):
        asyncio.run_coroutine_threadsafe(gate.wait(), loop).result(timeout=default_timeout())
        return os.getpid()

    monkeypatch.setattr(site, "_engine_behind", held)
    monkeypatch.setattr(site, "_ATTEST_SLOTS", asyncio.Semaphore(site._ATTEST_CONCURRENCY))
    _record(os.getpid())
    busy = [
        asyncio.create_task(site._attest(_Request(_Transport(peer=("127.0.0.1", 50000 + i)))))
        for i in range(site._ATTEST_CONCURRENCY)
    ]
    await async_wait_until(site._ATTEST_SLOTS.locked)
    assert await site._attest(_Request(_Transport(peer=("127.0.0.1", 60000)))) is None
    gate.set()
    assert await asyncio.gather(*busy) == [os.getpid()] * site._ATTEST_CONCURRENCY


def test_a_reload_on_the_same_engine_keeps_one_session():
    pid = os.getpid()
    assert _record(pid, "first") == 1
    reg.name_session("first", "sess-1")
    element = {
        "name": "kirocrew-core",
        "command": "kirocrew",
        "args": [],
        "env": [{"name": STUB_SESSION_TOKEN_ENV, "value": "second"}],
        "type": "stdio",
    }
    reg.register(pid, reg.mark_control_plane_pointers([element]), "/w", session_id="sess-1")
    # The reload's new token replaced the old one, so the chat's servers still resolve.
    assert reg.resolve(pid, "kirocrew-core").token == "second"
