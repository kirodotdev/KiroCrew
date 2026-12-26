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
    # Port 0: the site takes a free port the kernel picks, never a probed one
    # another worker could take first. A test that needs a squatter sets the port
    # to the squatter's own.
    _floor_monkeypatch.setattr(reg, "LOOPBACK_PORT", 0)
    _floor_monkeypatch.setattr(reg.platform_compat, "IS_WINDOWS", False)
    # A fixed start id, so a record of this test's own pid does not depend on
    # what the host reports for it; a test that needs none patches it again.
    _floor_monkeypatch.setattr(reg.platform_compat, "get_process_start_id", lambda _pid: "start-1")
    yield
    reg._reset_for_tests()


def _foreign_listener(port: int = 0) -> socket.socket:
    """Another process's listener on *port*, as a squatter would open it."""
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(1)
    return sock


def _squat(monkeypatch) -> socket.socket:
    """A squatter on a free port, made the site's port."""
    squatter = _foreign_listener()
    monkeypatch.setattr(reg, "LOOPBACK_PORT", squatter.getsockname()[1])
    return squatter


def _held_port() -> int:
    assert site._RUNNER is not None
    return int(site._RUNNER.addresses[0][1])


def _marked() -> bool:
    return reg.marks_pointers("0.66.117")


@pytest.mark.asyncio
async def test_a_taken_port_marks_nothing_and_says_why(monkeypatch):
    squatter = _squat(monkeypatch)
    try:
        assert await site.start() is False
        assert not _marked() and not reg.host_is_registry_governed()
        refusal = reg.listener_refusal()
        assert refusal.startswith("is held by ")
        # POSIX: a refused bind is final until a restart; nothing retries it.
        assert site._REBIND is None
        # Loud in the chat: the start notice names the port and the way out.
        text = kas_withheld_notice._own_registry_part(["kirocrew-core"])
        assert "127.0.0.1:5470" in text and refusal in text and "kirocrew-core" in text
        # Conditional: on a profile without a registry the unmarked servers still run.
        assert "If your Kiro profile is registry-governed" in text
    finally:
        squatter.close()
        await site.stop()


@pytest.mark.asyncio
async def test_a_restart_that_loses_the_port_stops_marking(monkeypatch):
    assert await site.start() is True
    assert _marked() and reg.listener_refusal() == ""
    await site.stop()
    # Between the old gateway letting go and the new one binding, nothing is marked.
    assert not _marked()
    squatter = _squat(monkeypatch)
    try:
        assert await site.start() is False
        assert not _marked() and reg.listener_refusal()
    finally:
        squatter.close()
        await site.stop()
    # A port that is free again: the next start takes it and clears the refusal.
    monkeypatch.setattr(reg, "LOOPBACK_PORT", 0)
    assert await site.start() is True
    assert _marked() and reg.listener_refusal() == ""
    await site.stop()


@pytest.mark.asyncio
async def test_no_one_can_bind_beside_the_held_listener():
    assert await site.start() is True
    try:
        with pytest.raises(OSError):
            _foreign_listener(_held_port()).close()
    finally:
        await site.stop()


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


def test_a_pid_without_a_start_id_is_named_in_the_notice(monkeypatch):
    from kiro_crew.acp.session_handle_mcp import GOVERNED_DROP_REASON

    line = "could not read this session's engine process start id"
    after = kas_withheld_notice.started_without_own_notice
    dropped = {"kirocrew-core": GOVERNED_DROP_REASON}
    assert _record(os.getpid()) == 1
    assert line not in after(dropped)
    monkeypatch.setattr(reg.platform_compat, "get_process_start_id", lambda _pid: None)
    assert _record(os.getpid()) == 0
    # After the start, the session whose record was skipped is told why.
    text = after(dropped)
    assert line in text and "kirocrew-core" in text
    # Before a start (a session that sends Crew's servers unmarked) its own
    # register() has not run, so another session's skip is not named.
    assert line not in kas_withheld_notice._registry_mode_notice([], ["kirocrew-core"])
    # The next engine that gives one is recorded, and the line goes.
    monkeypatch.setattr(reg.platform_compat, "get_process_start_id", lambda _pid: "start-2")
    assert _record(os.getpid()) == 1
    assert line not in after(dropped)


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
        return os.getpid(), "start-1"

    monkeypatch.setattr(site, "_engine_behind", lookup)
    _record(os.getpid())
    transport = _Transport()
    assert await site._attest(_Request(transport)) == (os.getpid(), "start-1")
    assert await site._attest(_Request(transport)) == (os.getpid(), "start-1")
    assert len(calls) == 1
    # A torn-down session's engine is not answered from the cache.
    reg.forget("tok")
    assert await site._attest(_Request(transport)) is None


# ── the peer's start id, read after the lookup ──

_SERVER = ("127.0.0.1", 5470)
_PEER = ("127.0.0.1", 50000)


def _process_table(monkeypatch, start_ids: dict[int, str | None]) -> dict[int, str | None]:
    """Each pid's start id as the host reports it; a test edits the dict to change one.

    No engine is found below a started process unless the test names one: the real
    walk would read this worker's own children.
    """
    monkeypatch.setattr(reg.platform_compat, "get_process_start_id", start_ids.get)
    monkeypatch.setattr(reg, "engine_pid", lambda pid: pid)
    return start_ids


def _peer_lookup(monkeypatch, owner, during=lambda: None) -> None:
    """The kernel names *owner* as the peer; *during* runs while the lookup reads the table."""

    def lookup(server, peer):
        during()
        return owner

    monkeypatch.setattr(site.platform_compat, "get_tcp_peer_pid", lookup)


def test_the_recorded_engine_behind_a_connection_is_served(monkeypatch):
    pid = os.getpid()
    _process_table(monkeypatch, {pid: "start-1"})
    _record(pid)
    _peer_lookup(monkeypatch, pid)
    assert site._engine_behind(_SERVER, _PEER) == (pid, "start-1")


def test_a_pid_handed_on_during_the_peer_lookup_is_refused(monkeypatch):
    """The engine passed its check, then ended; the lookup names its pid for a later process."""
    pid = os.getpid()
    table = _process_table(monkeypatch, {pid: "start-1"})
    _record(pid)
    _peer_lookup(monkeypatch, pid, during=lambda: table.update({pid: "a-later-start"}))
    assert site._engine_behind(_SERVER, _PEER) is None
    # Before the lookup the same change is caught by the engines' own check.
    assert site._engine_behind(_SERVER, _PEER) is None and reg.candidate_pids() == {}


def test_a_peer_whose_start_id_cannot_be_read_is_refused(monkeypatch):
    pid = os.getpid()
    table = _process_table(monkeypatch, {pid: "start-1"})
    _record(pid)
    _peer_lookup(monkeypatch, pid, during=lambda: table.update({pid: None}))
    assert site._engine_behind(_SERVER, _PEER) is None


@pytest.mark.parametrize("another", [False, True], ids=["no-owner", "another-process"])
def test_a_peer_that_is_no_recorded_engine_is_refused(monkeypatch, another):
    pid = os.getpid()
    _process_table(monkeypatch, {pid: "start-1", os.getppid(): "start-1"})
    _record(pid)
    _peer_lookup(monkeypatch, os.getppid() if another else None)
    assert site._engine_behind(_SERVER, _PEER) is None


def test_an_engine_below_the_started_process_is_held_to_its_own_start_id(monkeypatch):
    """The start id compared is the engine's, not the one of the process the gateway started."""
    started, engine = os.getpid(), os.getppid()  # two live pids; which is whose parent is not read
    table = _process_table(monkeypatch, {started: "start-1", engine: "engine-1"})
    monkeypatch.setattr(reg, "engine_pid", lambda _pid: engine)
    _record(started)
    _peer_lookup(monkeypatch, engine)
    assert site._engine_behind(_SERVER, _PEER) == (engine, "engine-1")
    # The started process itself is not the engine, whatever its start id.
    _peer_lookup(monkeypatch, started)
    assert site._engine_behind(_SERVER, _PEER) is None
    # The engine's pid handed on during the lookup: the started process still lives.
    _peer_lookup(monkeypatch, engine, during=lambda: table.update({engine: "a-later-start"}))
    assert site._engine_behind(_SERVER, _PEER) is None


def test_an_engine_whose_pid_is_handed_on_while_it_is_found_is_refused(monkeypatch):
    """The start id read after the walk counts only when a second walk names the same pid."""
    started, engine = os.getpid(), os.getppid()
    _process_table(monkeypatch, {started: "start-1", engine: "a-later-start"})
    walks = iter([engine, started])
    monkeypatch.setattr(reg, "engine_pid", lambda _pid: next(walks, engine))
    _record(started)
    _peer_lookup(monkeypatch, engine)
    assert site._engine_behind(_SERVER, _PEER) is None
    # The next check walks again; an engine that stays put is found and served.
    assert site._engine_behind(_SERVER, _PEER) == (engine, "a-later-start")


def test_an_engine_found_below_a_pid_that_was_handed_on_is_not_recorded(monkeypatch):
    """The started process ended while it was walked: the walks read below a later process."""
    started, engine = os.getpid(), os.getppid()
    table = _process_table(monkeypatch, {started: "start-1", engine: "engine-1"})

    def walk(_pid):
        table[started] = "a-later-start"
        return engine

    monkeypatch.setattr(reg, "engine_pid", walk)
    _record(started)
    _peer_lookup(monkeypatch, engine)
    assert site._engine_behind(_SERVER, _PEER) is None
    assert reg.recorded_engines() == {} and reg.resolve(engine, "kirocrew-core") is None


def test_an_engine_found_without_a_start_id_is_refused(monkeypatch):
    started, engine = os.getpid(), os.getppid()
    _process_table(monkeypatch, {started: "start-1", engine: None})
    monkeypatch.setattr(reg, "engine_pid", lambda _pid: engine)
    _record(started)
    assert engine in reg.candidate_pids()
    _peer_lookup(monkeypatch, engine)
    assert site._engine_behind(_SERVER, _PEER) is None


@pytest.mark.asyncio
async def test_a_refused_peer_is_not_cached_for_its_connection(monkeypatch):
    pid = os.getpid()
    table = _process_table(monkeypatch, {pid: "start-1"})
    _record(pid)
    _peer_lookup(monkeypatch, pid, during=lambda: table.update({pid: "a-later-start"}))
    transport = _Transport()
    assert await site._attest(_Request(transport)) is None
    assert transport not in site._ATTESTED


@pytest.mark.asyncio
async def test_a_cached_connection_is_not_served_as_a_later_process_on_its_pid(monkeypatch):
    """The cache holds the engine's start id: its pid recorded again is another engine."""
    pid = os.getpid()
    table = _process_table(monkeypatch, {pid: "start-1"})
    _record(pid)
    _peer_lookup(monkeypatch, pid)
    transport = _Transport()
    engine = await site._attest(_Request(transport))
    assert engine == (pid, "start-1")
    assert site._launch(engine, "kirocrew-core", "").token == "tok"
    # That engine ended and the gateway started a runtime that was given its pid.
    table[pid] = "start-2"
    assert _record(pid, token="tok-2") == 1
    # A request attested before that gets no launch of the later runtime.
    assert site._launch(engine, "kirocrew-core", "") is None
    assert site._launch(engine, "kirocrew-core", "tok-2") is None
    assert await site._attest(_Request(transport)) is None
    # A connection of the later process is looked up afresh and served as itself.
    later = await site._attest(_Request(_Transport(peer=("127.0.0.1", 50001))))
    assert later == (pid, "start-2")
    assert site._launch(later, "kirocrew-core", "").token == "tok-2"
    assert site._launch(later, "kirocrew-core", "tok-2").token == "tok-2"


@pytest.mark.asyncio
async def test_a_slow_lookup_is_refused_and_does_not_hold_the_loop(monkeypatch):
    release = asyncio.Event()
    loop = asyncio.get_running_loop()

    def slow(server, peer):
        asyncio.run_coroutine_threadsafe(release.wait(), loop).result(timeout=default_timeout())
        return os.getpid(), "start-1"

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
async def test_lookups_past_the_cap_wait_for_a_slot(monkeypatch):
    gate = asyncio.Event()
    loop = asyncio.get_running_loop()

    def held(server, peer):
        asyncio.run_coroutine_threadsafe(gate.wait(), loop).result(timeout=default_timeout())
        return os.getpid(), "start-1"

    monkeypatch.setattr(site, "_engine_behind", held)
    monkeypatch.setattr(site, "_ATTEST_SLOTS", asyncio.Semaphore(site._ATTEST_CONCURRENCY))
    _record(os.getpid())
    busy = [
        asyncio.create_task(site._attest(_Request(_Transport(peer=("127.0.0.1", 50000 + i)))))
        for i in range(site._ATTEST_CONCURRENCY)
    ]
    await async_wait_until(site._ATTEST_SLOTS.locked)
    # One more connection while every slot is held: it waits, no lookup of its own runs.
    extra = asyncio.create_task(site._attest(_Request(_Transport(peer=("127.0.0.1", 60000)))))
    await asyncio.sleep(0)
    assert not extra.done()
    gate.set()
    served = [(os.getpid(), "start-1")] * (site._ATTEST_CONCURRENCY + 1)
    assert await asyncio.gather(*busy, extra) == served


@pytest.mark.asyncio
async def test_a_connection_that_gets_no_slot_in_time_is_refused(monkeypatch):
    monkeypatch.setattr(site, "_ATTEST_SLOTS", asyncio.Semaphore(0))
    monkeypatch.setattr(
        site, "_ATTEST_TIMEOUT_SECS", 0.2
    )  # flake-ok: the timeout under test, no slot is ever released
    _record(os.getpid())
    assert await site._attest(_Request(_Transport())) is None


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


@pytest.mark.asyncio
async def test_windows_retries_a_port_no_process_holds(monkeypatch):
    """Windows: the exclusive bind is refused while closed connections linger; it retries."""
    real_bind = site._bind
    refused = []

    def bind(host, port):
        if not refused:
            refused.append(port)
            raise OSError(10048, "only one usage of each socket address")
        return real_bind(host, port)

    async def no_holder(_port):
        return []

    monkeypatch.setattr(site.platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(site, "_bind", bind)
    monkeypatch.setattr(site, "_holders", no_holder)
    monkeypatch.setattr(
        site, "_REBIND_EVERY_SECS", 0.01
    )  # flake-ok: the retry step under test; the wait below polls for the bind, not this time
    try:
        assert await site.start() is False
        assert "retries" in reg.listener_refusal() and not _marked()
        await async_wait_until(_marked)
        assert reg.listener_refusal() == ""
    finally:
        await site.stop()


@pytest.mark.asyncio
async def test_windows_a_listener_the_loop_closes_marks_nothing_until_it_is_bound_again(
    monkeypatch,
):
    """Windows: the loop closed the listener after a failed accept; no marks while it is free."""
    monkeypatch.setattr(site.platform_compat, "IS_WINDOWS", True)
    assert await site.start() is True
    squatter = None
    try:
        port = _held_port()
        assert _marked()
        # What the proactor loop leaves after a failed accept: its listener closed
        # and the port free, here taken by another process before a rebind.
        next(iter(site._RUNNER.sites))._server.close()
        squatter = _foreign_listener(port)
        asyncio.get_running_loop().call_exception_handler(
            {"message": "Accept failed on a socket", "exception": OSError(64, "net name deleted")}
        )
        await async_wait_until(lambda: not _marked())
        assert "was closed" in reg.listener_refusal() and "retries" in reg.listener_refusal()
        squatter.close()
        squatter = None
        # The port is free again: the site holds it once more and marks again.
        await async_wait_until(_marked)
        assert reg.listener_refusal() == ""
        with pytest.raises(OSError):
            _foreign_listener(port).close()
    finally:
        if squatter is not None:
            squatter.close()
        await site.stop()


@pytest.mark.asyncio
async def test_a_timed_out_lookup_keeps_its_slot_until_the_work_ends(monkeypatch):
    gate = asyncio.Event()
    loop = asyncio.get_running_loop()

    def held(server, peer):
        asyncio.run_coroutine_threadsafe(gate.wait(), loop).result(timeout=default_timeout())
        return os.getpid(), "start-1"

    monkeypatch.setattr(site, "_engine_behind", held)
    monkeypatch.setattr(site, "_ATTEST_SLOTS", asyncio.Semaphore(1))
    monkeypatch.setattr(
        site, "_ATTEST_TIMEOUT_SECS", 0.2
    )  # flake-ok: the timeout under test, the lookup never answers first
    _record(os.getpid())
    assert await site._attest(_Request(_Transport())) is None
    # The request gave up, but the executor work still runs: its slot stays taken.
    assert site._ATTEST_SLOTS.locked()
    gate.set()
    await async_wait_until(lambda: not site._ATTEST_SLOTS.locked())
