"""A grant whose answer never came is revoked as well as one that was answered.

gatewayd may apply a grant (and open its per-chat copies) after the gateway stopped
waiting for the answer: the wait timed out, or the session start was cancelled
during it. The start notes the grant before the answer, so a start that then fails,
or is cancelled, revokes it; a revoke of a grant gatewayd never applied drops
nothing, and gatewayd refuses that grant when it lands after its revoke. A re-grant
whose session ended while it was on the wire is revoked again.

Most tests fake gatewayd's grant answer and revoke, as in
``test_mcp_http_grant_lifecycle``; the ``gatewayd`` fixture's run the real
``apply_grant`` and ``apply_revoke`` on their own task, as gatewayd does whatever the
gateway still waits for.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sys
from types import SimpleNamespace
from typing import Any

import pytest
from test_mcp_http_grant_lifecycle import (  # noqa: F401 -- fixtures register by import
    _SOCK,
    ME,
    _front,
    _grant,
    start_grants,
)

from kiro_crew.mcp_gateway import http_front as hf
from kiro_crew.mcp_gateway import http_session
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_ARGS = ["-m", http_session.STUB_MODULE, "--server", "kirocrew-core", "--agent", "kirocrew"]

#: Before ``start_grants`` puts a granting daemon in its place.
_real_grant = http_session._grant


def _stub_entry() -> dict[str, Any]:
    return {"name": "kirocrew-core", "command": "python3", "args": list(_ARGS), "env": []}


def _unanswered(monkeypatch: pytest.MonkeyPatch, started: asyncio.Event) -> None:
    """gatewayd took the grant and has not answered it yet."""

    async def _slow(socket_path: str, frame: dict[str, Any]) -> tuple:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("never answered")

    monkeypatch.setattr(http_session, "_grant", _slow)


@pytest.mark.asyncio
async def test_a_grant_that_times_out_is_revoked_when_its_start_fails(
    start_grants, monkeypatch  # noqa: F811 -- the fixture imported above
):
    _unanswered(monkeypatch, asyncio.Event())
    # The grant never answers, so any wait times out.
    monkeypatch.setattr(http_session, "_GRANT_TIMEOUT_SECS", 0.05)  # flake-ok: never answered
    runtime = SimpleNamespace(_mcp_gateway_socket=_SOCK)
    kept: list[Any] = []

    @http_session.revoke_on_failed_start
    async def start(rt: Any) -> None:
        entries = [_stub_entry()]
        out = await http_session.serve_over_http(_SOCK, ME, "dashboard:t", "stub-t", entries)
        kept.extend(out)
        raise RuntimeError("session/new refused")

    with pytest.raises(RuntimeError):
        await start(runtime)
    await finished(start_grants.revoked.wait(), "the timed-out grant's revoke")
    assert kept == [_stub_entry()]  # the session kept its stub
    assert start_grants.sent == ["stub-t"]


@pytest.mark.asyncio
async def test_a_start_cancelled_during_the_grant_revokes_it(
    start_grants, monkeypatch  # noqa: F811 -- the fixture imported above
):
    started = asyncio.Event()
    _unanswered(monkeypatch, started)
    runtime = SimpleNamespace(_mcp_gateway_socket=_SOCK)

    @http_session.revoke_on_failed_start
    async def start(rt: Any) -> None:
        await http_session.serve_over_http(_SOCK, ME, "dashboard:c", "stub-c", [_stub_entry()])

    task = asyncio.ensure_future(start(runtime))
    await finished(started.wait(), "the grant on the wire")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await finished(start_grants.revoked.wait(), "the cancelled start's revoke")
    assert start_grants.sent == ["stub-c"]


@pytest.mark.asyncio
async def test_a_good_grant_of_a_start_that_succeeds_is_not_revoked(
    start_grants,  # noqa: F811 -- the fixture imported above
):
    runtime = SimpleNamespace(_mcp_gateway_socket=_SOCK)

    @http_session.revoke_on_failed_start
    async def start(rt: Any) -> None:
        out = await http_session.serve_over_http(
            _SOCK, ME, "dashboard:g", "stub-g", [_stub_entry()]
        )
        assert out[0]["type"] == "http"
        http_session.note_http_session(rt, "sid-g", "stub-g")

    await start(runtime)
    assert not http_session._REVOKES and start_grants.sent == []
    assert "stub-g" in http_session._GRANTED


def test_a_revoke_of_a_grant_never_applied_drops_nothing() -> None:
    live = _grant("dashboard:live", "stub-live")

    answer = hf.apply_revoke({"stub_session_token": "stub-never-applied"}, ME, ME)

    assert answer == {"type": "http-revoked"}
    assert list(hf._GRANTS) == [live]


@pytest.mark.asyncio
async def test_a_regrant_whose_session_ended_on_the_wire_is_revoked_again(
    start_grants, monkeypatch  # noqa: F811 -- the fixture imported above
):
    record = http_session._Granted(_SOCK, {"pid": ME, "servers": {}}, 4242, 1)
    http_session._GRANTED["stub-r"] = record

    async def _answer_after_the_end(socket_path: str, frame: dict[str, Any]) -> tuple:
        http_session._GRANTED.pop("stub-r")  # the session ended meanwhile
        return 4242, 77, [], []

    monkeypatch.setattr(http_session, "_grant", _answer_after_the_end)
    monkeypatch.setattr(http_session, "_PASS_TOLD", {_SOCK: 77})

    assert await http_session.regrant_after_restart(_SOCK, 77) == 0
    await finished(start_grants.revoked.wait(), "the re-grant's revoke")
    assert start_grants.sent == ["stub-r"]


@pytest.mark.asyncio
async def test_an_unanswered_grant_handed_to_a_collector_is_revoked_once_it_settles(
    start_grants, monkeypatch  # noqa: F811 -- the fixture imported above
):
    _unanswered(monkeypatch, asyncio.Event())
    monkeypatch.setattr(http_session, "_GRANT_TIMEOUT_SECS", 0.05)  # flake-ok: never answered
    runtime = SimpleNamespace(_mcp_gateway_socket=_SOCK)
    settled: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    class _Timeout(Exception):
        collector = SimpleNamespace(_task=settled)

    @http_session.revoke_on_failed_start
    async def start(rt: Any) -> None:
        await http_session.serve_over_http(_SOCK, ME, "dashboard:u", "stub-u", [_stub_entry()])
        raise _Timeout()

    with pytest.raises(_Timeout):
        await start(runtime)
    assert not http_session._REVOKES, "the collector may still adopt the late session"
    settled.set_result(None)
    await finished(start_grants.revoked.wait(), "the unanswered collector start's revoke")
    assert start_grants.sent == ["stub-u"]


def test_a_grant_that_lands_after_its_revoke_is_refused() -> None:
    assert hf.apply_revoke({"stub_session_token": "stub-late"}, ME, ME) == {"type": "http-revoked"}
    frame = {
        "token": secrets.token_hex(32),
        "pid": ME,
        "caller": {"session_key": "dashboard:l"},
        "servers": {"kirocrew-core": []},
        "stub_session_token": "stub-late",
    }

    assert hf.apply_grant(frame, ME, ME)["type"] == "http-refused"
    assert hf._GRANTS == {}


def test_the_note_of_revoked_stub_tokens_keeps_only_the_newest(monkeypatch) -> None:
    monkeypatch.setattr(hf, "_MAX_GRANTS", 3)
    for n in range(5):
        hf.apply_revoke({"stub_session_token": f"stub-{n}"}, ME, ME)

    assert list(hf._REVOKED_STUBS) == ["stub-2", "stub-3", "stub-4"]


@pytest.fixture
def gatewayd(start_grants, monkeypatch):  # noqa: F811 -- the fixture imported above
    """gatewayd's grant and revoke, the real ``apply_grant`` and ``apply_revoke``.

    A grant is prepared on its own task until ``prepared`` is set, then applied,
    whether or not the gateway still waits for the answer; a revoke is applied at
    once. ``applied`` holds each grant's answer.
    """
    state = SimpleNamespace(prepared=asyncio.Event(), received=asyncio.Event(), applied=[])
    state.tasks = []

    async def _daemon(frame: dict[str, Any]) -> tuple:
        await state.prepared.wait()
        answer = hf.apply_grant(frame, ME, ME)
        state.applied.append(answer["type"])
        if answer["type"] != "http-granted":
            return 0, 0, [], []
        return 4242, 77, answer.get("served"), answer.get("per_chat") or []

    async def _grant(socket_path: str, frame: dict[str, Any]) -> tuple:
        task = asyncio.ensure_future(_daemon(frame))
        state.tasks.append(task)
        state.received.set()
        return await asyncio.shield(task)

    async def _revoke(socket_path: str, stub: str) -> None:
        hf.apply_revoke({"stub_session_token": stub}, ME, ME)
        start_grants.sent.append(stub)
        start_grants.revoked.set()

    monkeypatch.setattr(http_session, "_grant", _grant)
    monkeypatch.setattr(http_session, "_revoke", _revoke)
    monkeypatch.setattr(
        http_session,
        "build_claim_frame",
        lambda pid, key, ch, tok, work_dir="": {
            "caller": {"session_key": key},
            "pid": ME,
            "stub_session_token": tok,
        },
    )
    state.sent = start_grants.sent
    state.revoked = start_grants.revoked
    return state


def _stubs_granted() -> list[str]:
    return sorted(g.stub_session_token for g in hf._GRANTS.values())


def _start(fail: bool = False, note: bool = False) -> Any:
    @http_session.revoke_on_failed_start
    async def start(rt: Any, stub: str) -> None:
        await http_session.serve_over_http(_SOCK, ME, f"dashboard:{stub}", stub, [_stub_entry()])
        if note:
            http_session.note_http_session(rt, f"sid-{stub}", stub)
        if fail:
            raise RuntimeError("session/new refused")

    return start


@pytest.mark.asyncio
async def test_a_timed_out_grant_whose_start_fails_at_once_stays_out_of_gatewayd(
    gatewayd, monkeypatch
):
    monkeypatch.setattr(http_session, "_GRANT_TIMEOUT_SECS", 0.05)  # flake-ok: never answered
    runtime = SimpleNamespace(_mcp_gateway_socket=_SOCK)

    with pytest.raises(RuntimeError):
        await _start(fail=True)(runtime, "stub-l")
    await finished(gatewayd.revoked.wait(), "the failed start's revoke")
    gatewayd.prepared.set()  # gatewayd applies the grant after the revoke
    await finished(asyncio.gather(*gatewayd.tasks), "gatewayd's late grant")

    assert gatewayd.applied == ["http-refused"]
    assert _stubs_granted() == []


@pytest.mark.asyncio
async def test_a_start_cancelled_while_gatewayd_prepares_its_grant_leaves_no_grant(gatewayd):
    runtime = SimpleNamespace(_mcp_gateway_socket=_SOCK)
    task = asyncio.ensure_future(_start()(runtime, "stub-c"))
    await finished(gatewayd.received.wait(), "the grant at gatewayd")

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await finished(gatewayd.revoked.wait(), "the cancelled start's revoke")
    gatewayd.prepared.set()
    await finished(asyncio.gather(*gatewayd.tasks), "gatewayd's late grant")

    assert gatewayd.applied == ["http-refused"]
    assert _stubs_granted() == []


@pytest.mark.asyncio
async def test_a_good_grant_whose_start_succeeds_stays_in_gatewayd(gatewayd):
    runtime = SimpleNamespace(_mcp_gateway_socket=_SOCK)
    gatewayd.prepared.set()

    await _start(note=True)(runtime, "stub-g")

    assert gatewayd.applied == ["http-granted"]
    assert _stubs_granted() == ["stub-g"] and gatewayd.sent == []


@pytest.mark.asyncio
async def test_a_retry_keeps_its_grant_when_the_failed_attempts_grant_lands_late(gatewayd):
    runtime = SimpleNamespace(_mcp_gateway_socket=_SOCK)
    first = asyncio.ensure_future(_start()(runtime, "stub-1"))
    await finished(gatewayd.received.wait(), "the first attempt's grant at gatewayd")
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    await finished(gatewayd.revoked.wait(), "the first attempt's revoke")
    gatewayd.prepared.set()

    await _start(note=True)(runtime, "stub-2")  # a retry mints its own stub token
    await finished(asyncio.gather(*gatewayd.tasks), "both grants at gatewayd")

    assert sorted(gatewayd.applied) == ["http-granted", "http-refused"]
    assert _stubs_granted() == ["stub-2"] and gatewayd.sent == ["stub-1"]


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="gatewayd's socket is unix-only here")
async def test_a_daemon_that_stops_reading_holds_no_caller_past_its_bound(short_sock_dir):
    # The frame is larger than the socket's buffer: closing would wait for a flush that
    # never comes, inside the wait the bound had already ended.
    accepted = asyncio.Event()
    writers: list[asyncio.StreamWriter] = []

    async def never_reads(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)
        reader._transport.pause_reading()  # type: ignore[attr-defined]
        accepted.set()

    path = str(short_sock_dir / "wedged.sock")
    server = await asyncio.start_unix_server(never_reads, path)
    try:
        frame = {"type": "http_grant", "pad": "x" * (8 * 1024 * 1024)}
        asked = asyncio.ensure_future(http_session._ask(path, frame))
        await finished(accepted.wait(), "the connect")
        asked.cancel()
        with pytest.raises(asyncio.CancelledError):
            await finished(asked, "the cancelled ask")
    finally:
        for writer in writers:
            writer.transport.abort()
        server.close()


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="gatewayd's socket is unix-only here")
async def test_an_answer_longer_than_a_control_frame_is_read_whole(short_sock_dir):
    # Every engine's handshake comes back in one line at a planned restart.
    params = {"capabilities": {"x": "y" * (200 * 1024)}}

    async def answers(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readline()
        writer.write(json.dumps({"handshakes": [{"init_params": params}]}).encode() + b"\n")
        await writer.drain()
        writer.close()

    path = str(short_sock_dir / "long.sock")
    server = await asyncio.start_unix_server(answers, path)
    try:
        asked = http_session._ask(path, {"type": "http_grant", "handshakes": True})
        answer = await finished(asked, "the long answer")
    finally:
        server.close()
    assert answer["handshakes"][0]["init_params"] == params


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [{"type": "http-refused", "reason": "no listener"}, {}])
async def test_a_regrant_a_front_not_serving_yet_refuses_keeps_the_record(
    start_grants, monkeypatch, first  # noqa: F811 -- the fixture imported above
):
    record = http_session._Granted(_SOCK, {"pid": ME, "servers": {}}, 4242, 1)
    monkeypatch.setitem(http_session._GRANTED, "stub-r", record)
    monkeypatch.setattr(http_session, "_PASS_TOLD", {})
    answers: list[dict[str, Any]] = [
        first,  # refused as not serving, or closed unanswered
        {"type": "http-granted", "port": 4242, "daemon_pid": 77},
        {"type": "http-regrant-done"},
        {"type": "http-handshakes", "handshakes": []},
    ]

    async def _ask(socket_path: str, frame: dict[str, Any]) -> dict[str, Any]:
        return answers.pop(0)

    monkeypatch.setattr(http_session, "_ask", _ask)
    monkeypatch.setattr(http_session, "_grant", _real_grant)
    assert await http_session.regrant_after_restart(_SOCK, 77) == 0
    assert http_session._GRANTED["stub-r"] is record and record.daemon_pid == 1
    assert await http_session.regrant_after_restart(_SOCK, 77) == 1
    assert record.daemon_pid == 77 and not answers
