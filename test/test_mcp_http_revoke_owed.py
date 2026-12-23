"""A session's revoke ends its grant on every gatewayd, whatever order it lands in.

The gateway sends a revoke without waiting, and a loaded gatewayd whose accept queue
is full refuses the connection at once (``EAGAIN``). So the gateway keeps each revoke
until a daemon answers it (``http_session._UNREVOKED``) and sends it again before the
next re-grant pass grants anything; and the pass reads each record again right before
it sends that record's grant, so a session that ended after the pass took its list is
not granted to the restarted daemon.

The daemon here is the real front's ``apply_grant`` and ``apply_revoke``, reached
through ``http_session._ask``; a restart empties its tables, as a new process starts.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from kiro_crew.mcp_gateway import folder_scope
from kiro_crew.mcp_gateway import http_front as hf
from kiro_crew.mcp_gateway import http_session
from kiro_crew.start_priority import START_PRIORITY_ENV, StartPriority
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

ME = os.getpid()
_SOCK = "/run/gw-owed.sock"
_PORT = 4242
_ARGS = ["-m", http_session.STUB_MODULE, "--server", "kirocrew-core", "--agent", "kirocrew"]


class _Gatewayd:
    """One gatewayd at a time on :data:`_SOCK`, running the real front's grant and revoke.

    ``full`` is a full accept queue: every connect fails at once. ``hold_regrants``,
    when set, keeps each re-grant on the wire until it is set again (``on_wire`` says
    one arrived).
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pid = UNALLOCATABLE_PID
        self.full = False
        self.refuse_revokes = False
        self.peer: Optional[int] = ME
        self.hold_regrants: Optional[asyncio.Event] = None
        self.on_wire = asyncio.Event()
        #: ``(daemon pid, frame type, stub token)`` of each frame a daemon read.
        self.read: list[tuple[int, str, str]] = []
        monkeypatch.setattr(hf, "_daemon_pid", lambda: self.pid)
        monkeypatch.setattr(http_session, "_ask", self.ask)
        monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda sock: self.pid)

    def restart(self) -> None:
        """A new gatewayd process: no grant and no note of a revoked stub token."""
        hf._GRANTS.clear()
        hf._REVOKED_STUBS.clear()
        self.pid += 1

    async def ask(self, socket_path: str, frame: dict[str, Any]) -> Any:
        if self.full:
            raise BlockingIOError(11, "Resource temporarily unavailable")
        kind = "regrant" if frame.get("regrant") else str(frame.get("type"))
        stub = str(frame.get("stub_session_token") or "")
        if kind == "http_revoke" and self.refuse_revokes:
            raise ConnectionRefusedError(111, "Connection refused")
        self.read.append((self.pid, kind, stub))
        if kind == "http_revoke":
            return hf.apply_revoke(frame, self.peer, ME)
        if kind == "regrant" and self.hold_regrants is not None:
            self.on_wire.set()
            await self.hold_regrants.wait()
        return hf.apply_grant(frame, ME, ME)

    def granted_stubs(self) -> list[str]:
        return sorted(g.stub_session_token for g in hf._GRANTS.values())

    def grants_read(self, stub: str) -> list[int]:
        """The daemons that read a grant or re-grant of *stub*."""
        return [pid for pid, kind, s in self.read if s == stub and kind != "http_revoke"]


@pytest.fixture
def gatewayd(monkeypatch: pytest.MonkeyPatch) -> _Gatewayd:
    monkeypatch.setitem(hf._STATE, "port", _PORT)
    monkeypatch.setattr(hf, "_register_for", lambda name, argv, pid, tok: {"server": name})
    monkeypatch.setattr(hf, "_open_ahead", lambda grant: None)
    monkeypatch.setattr(folder_scope, "record_session_folder", lambda *a, **k: None)
    monkeypatch.setattr(http_session.http_listener, "held_port", lambda sock: _PORT)
    monkeypatch.setattr(
        http_session,
        "build_claim_frame",
        lambda pid, key, channel, stub, work_dir="": {
            "caller": {"session_key": key},
            "pid": ME,
            "pid_start_id": None,
            "stub_session_token": stub,
        },
    )
    return _Gatewayd(monkeypatch)


def _runtime() -> SimpleNamespace:
    return SimpleNamespace(_mcp_gateway_socket=_SOCK)


async def _start(runtime: SimpleNamespace, sid: str, stub: str, person: bool = False) -> None:
    element: dict[str, Any] = {"name": "kirocrew-core", "command": "python3", "args": list(_ARGS)}
    if person:
        element["env"] = [{"name": START_PRIORITY_ENV, "value": StartPriority.FOREGROUND.value}]
    out = await http_session.serve_over_http(_SOCK, ME, f"dashboard:{sid}", stub, [element])
    assert out[0]["type"] == "http"
    http_session.note_http_session(runtime, sid, stub)


async def _settled() -> None:
    while http_session._REVOKES:
        await asyncio.gather(*list(http_session._REVOKES), return_exceptions=True)


@pytest.mark.asyncio
async def test_a_session_that_ends_after_the_pass_took_its_list_is_not_granted_again(gatewayd):
    runtime = _runtime()
    await _start(runtime, "chat-p", "stub-p", person=True)
    await _start(runtime, "chat-s", "stub-s")
    gatewayd.restart()
    gatewayd.hold_regrants = asyncio.Event()
    passing = asyncio.ensure_future(http_session.regrant_after_restart(_SOCK, gatewayd.pid))
    await finished(gatewayd.on_wire.wait(), "the person's re-grant on the wire")

    gatewayd.full = True
    http_session.revoke_http_session(runtime, "chat-s")
    await _settled()
    gatewayd.full = False
    gatewayd.hold_regrants.set()

    assert await finished(passing, "the re-grant pass") == 1
    assert gatewayd.grants_read("stub-s") == [
        UNALLOCATABLE_PID
    ]  # only its first grant, never the re-grant
    assert gatewayd.granted_stubs() == ["stub-p"]
    assert list(http_session._UNREVOKED) == ["stub-s"]


@pytest.mark.asyncio
async def test_a_grant_whose_engine_is_gone_is_dropped_by_the_next_pong(gatewayd, monkeypatch):
    # A session that owned its engine ends with it, and sends no revoke of its own.
    await _start(_runtime(), "chat-a", "stub-a")
    assert await http_session.regrant_after_restart(_SOCK, gatewayd.pid) == 0
    assert list(http_session._GRANTED) == ["stub-a"]
    monkeypatch.setattr("kiro_crew.platform_compat.pid_exists", lambda pid: False)
    await http_session.regrant_after_restart(_SOCK, gatewayd.pid)
    assert http_session._GRANTED == {}


@pytest.mark.asyncio
async def test_a_revoke_a_full_queue_refused_is_sent_again_at_the_next_pass(gatewayd):
    runtime = _runtime()
    await _start(runtime, "chat-t", "stub-t")
    gatewayd.full = True
    http_session.revoke_http_session(runtime, "chat-t")
    await _settled()
    gatewayd.full = False
    assert gatewayd.granted_stubs() == ["stub-t"]

    # The watchdog's next liveness pong on the same daemon.
    await http_session.regrant_after_restart(_SOCK, gatewayd.pid)

    assert gatewayd.granted_stubs() == []
    assert "stub-t" in hf._REVOKED_STUBS
    assert http_session._UNREVOKED == {}


@pytest.mark.asyncio
async def test_an_owed_revoke_reaches_the_next_daemon_before_any_regrant(gatewayd):
    runtime = _runtime()
    await _start(runtime, "chat-live", "stub-live")
    gatewayd.full = True
    http_session.revoke_http_session(runtime, "chat-gone")  # noted nothing: owes nothing
    http_session._spawn_revoke(_SOCK, "stub-gone")
    await _settled()
    gatewayd.full = False
    gatewayd.restart()

    assert await http_session.regrant_after_restart(_SOCK, gatewayd.pid) == 1

    on_the_new_daemon = [
        (kind, stub) for pid, kind, stub in gatewayd.read if pid == UNALLOCATABLE_PID + 1
    ]
    assert on_the_new_daemon[:2] == [("http_revoke", "stub-gone"), ("regrant", "stub-live")]
    assert "stub-gone" in hf._REVOKED_STUBS and http_session._UNREVOKED == {}


@pytest.mark.asyncio
async def test_an_answered_revoke_is_forgotten(gatewayd):
    runtime = _runtime()
    await _start(runtime, "chat-a", "stub-a")
    http_session.revoke_http_session(runtime, "chat-a")
    await _settled()

    assert gatewayd.granted_stubs() == [] and http_session._UNREVOKED == {}


@pytest.mark.asyncio
async def test_a_revoke_still_refused_leaves_the_rest_for_the_next_pass_and_regrants_go_on(
    gatewayd,
):
    runtime = _runtime()
    await _start(runtime, "chat-live", "stub-live")
    gatewayd.full = True
    for stub in ("stub-1", "stub-2"):
        http_session._spawn_revoke(_SOCK, stub)
    await _settled()
    gatewayd.full = False
    gatewayd.restart()
    gatewayd.refuse_revokes = True

    assert await http_session.regrant_after_restart(_SOCK, gatewayd.pid) == 1

    assert gatewayd.granted_stubs() == ["stub-live"]
    assert list(http_session._UNREVOKED) == ["stub-1", "stub-2"]
    gatewayd.refuse_revokes = False
    await http_session.regrant_after_restart(_SOCK, gatewayd.pid)
    assert http_session._UNREVOKED == {}
    assert [s for _pid, kind, s in gatewayd.read if kind == "http_revoke"][-2:] == [
        "stub-1",
        "stub-2",
    ]


@pytest.mark.asyncio
async def test_a_revoke_the_daemon_refused_stays_owed_until_one_takes_it(gatewayd):
    runtime = _runtime()
    await _start(runtime, "chat-r", "stub-r")
    gatewayd.peer = None  # the kernel did not say who sent it
    http_session.revoke_http_session(runtime, "chat-r")
    await _settled()
    assert gatewayd.granted_stubs() == ["stub-r"]
    assert http_session._UNREVOKED == {"stub-r": _SOCK}

    gatewayd.peer = ME
    await http_session.regrant_after_restart(_SOCK, gatewayd.pid)
    assert gatewayd.granted_stubs() == [] and http_session._UNREVOKED == {}


@pytest.mark.asyncio
async def test_an_owed_revoke_is_sent_only_to_its_own_socket(gatewayd):
    gatewayd.full = True
    http_session._spawn_revoke("/run/another-gw.sock", "stub-elsewhere")
    await _settled()
    gatewayd.full = False

    await http_session.regrant_after_restart(_SOCK, gatewayd.pid)

    assert not [r for r in gatewayd.read if r[1] == "http_revoke"]
    assert http_session._UNREVOKED == {"stub-elsewhere": "/run/another-gw.sock"}


def test_a_revoke_with_no_loop_is_owed_and_the_record_keeps_only_the_newest(monkeypatch):
    monkeypatch.setattr(http_session, "_MAX_UNREVOKED", 3)
    for n in range(5):
        http_session._spawn_revoke(_SOCK, f"stub-{n}")

    assert list(http_session._UNREVOKED) == ["stub-2", "stub-3", "stub-4"]


def test_off_a_session_end_owes_no_revoke(monkeypatch):
    """Off no grant is minted and nothing is noted, so nothing is owed, as on main."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    runtime = _runtime()
    http_session.note_http_session(runtime, "chat-off", "stub-off")
    http_session.revoke_http_session(runtime, "chat-off")

    assert http_session._UNREVOKED == {}
