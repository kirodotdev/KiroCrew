"""A restart the gateway starts carries each engine's own handshake to the next daemon.

Before it stops a gatewayd it will start again, the gateway asks that daemon for the
``initialize`` params each engine process sent it and keeps them on its grant
records; the re-grant frame brings them back, so a person's server is rebuilt for
an old session id as on an engine whose handshake the new daemon saw. Nothing
carried (a crash, a daemon that did not answer): the 404 of before.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import tempfile
from types import SimpleNamespace
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from mcp_http_front_helpers import (
    grant_frame,
    needs_listener_handoff,
    registers_name_only,
    release,
    start_front,
)
from test_mcp_http_front_rejoin import ENGINE, OLD, TOKEN, VERSION, _Daemon, _headers, _post
from tmpdir_helpers import SHORT_TMP_PREFIX, short_tmp_base

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import http_front, http_listener, http_session, transport
from kiro_crew.slack.gateway_runtime import start_stop
from kiro_crew.testing.wait import async_wait_until, finished

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

ME = os.getpid()
START = "start-a"


def _frame(token: str = TOKEN, **extra: Any) -> dict[str, Any]:
    return {
        **grant_frame(
            token,
            f"stub-{token[:4]}",
            caller={"session_key": "dashboard:chat-a", "session_type": "dashboard"},
            servers={"time": []},
            pid_start_id=START,
            # No organization sandbox rule is in force (``http_rule``); a re-grant carries it.
            rule="not_in_force",
        ),
        **extra,
    }


@pytest.fixture
def daemon(monkeypatch):
    registers_name_only(monkeypatch)
    # The rebuild's match on the engine process: the test process stands for it.
    monkeypatch.setattr(http_front, "_runtime_gone", lambda grant: False)
    d = _Daemon()
    yield d
    release()
    http_front._GRANTS.clear()
    http_session._GRANTED.clear()


async def _front(daemon: _Daemon, *frames: dict[str, Any], peer: int = ME) -> int:
    port = await start_front(daemon.serve, backend_up=lambda register: True)
    for frame in frames:
        http_front.apply_grant(frame, peer, ME)
    return port


# -- the daemon's side ---------------------------------------------------------
@pytest.mark.asyncio
async def test_a_carried_handshake_rebuilds_a_persons_server_after_the_restart(daemon):
    port = await _front(daemon, _frame(regrant=True, init_params=ENGINE))
    try:
        status, _, sid = await _post(port, _headers(), server="time")
        assert (status, sid) == (200, OLD)
        # The engine's own params, whole, under the version the request names.
        assert daemon.conns[0]["msgs"][0]["params"] == dict(ENGINE, protocolVersion=VERSION)
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_with_nothing_carried_the_old_id_stays_404(daemon):
    port = await _front(daemon, _frame(regrant=True))
    try:
        assert (await _post(port, _headers(), server="time"))[0] == 404
    finally:
        await http_front.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("carried", ["a string", ["a", "list"], 7])
async def test_carried_params_that_are_not_an_object_set_nothing(daemon, carried):
    port = await _front(daemon, _frame(regrant=True, init_params=carried))
    try:
        assert (await _post(port, _headers(), server="time"))[0] == 404
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_first_grant_frame_carrying_params_is_ignored(daemon):
    await _front(daemon, _frame(init_params=ENGINE))
    try:
        (grant,) = http_front._GRANTS.values()
        assert grant.init_params is None
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_frame_failing_the_owner_check_sets_nothing(daemon):
    await _front(daemon, _frame(regrant=True, init_params=ENGINE), peer=ME + 1)
    try:
        assert http_front._GRANTS == {}
        ask = {"type": "http_grant", "handshakes": True}
        assert http_front.apply_grant(ask, ME + 1, ME)["reason"] == "not the owner"
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_the_handshake_answer_names_each_params_object_once_with_its_engines(daemon):
    await _front(
        daemon,
        _frame(),
        _frame("b" * 64),
        _frame("c" * 64, pid_start_id="start-b"),
        _frame("d" * 64, pid_start_id="start-c"),
        _frame("f" * 64, pid_start_id=None),
    )
    try:
        other = dict(ENGINE, clientInfo={"name": "other", "version": "1"})
        for grant in http_front._GRANTS.values():
            if grant.stub_session_token != "stub-bbbb":
                grant.init_params = other if grant.pid_start_id == "start-c" else ENGINE
        answer = http_front.apply_grant({"type": "http_grant", "handshakes": True}, ME, ME)
        assert answer["type"] == "http-handshakes"
        groups = {json.dumps(g["init_params"], sort_keys=True): g for g in answer["handshakes"]}
        assert len(groups) == 2
        # The grant with no start id is not listed; the one with no params neither.
        assert sorted(map(tuple, groups[json.dumps(ENGINE, sort_keys=True)]["engines"])) == [
            (ME, "start-a"),
            (ME, "start-b"),
        ]
        assert groups[json.dumps(other, sort_keys=True)]["engines"] == [(ME, "start-c")]
        assert len(http_front._GRANTS) == 5
    finally:
        await http_front.stop()


# -- the gateway's side --------------------------------------------------------
def _record(stub: str, pid: int = ME, start: str = START, sock: str = "/sock") -> Any:
    frame = _frame(stub_session_token=stub, pid=pid, pid_start_id=start)
    http_session._GRANTED[stub] = http_session._Granted(sock, frame, 1, 1)
    return http_session._GRANTED[stub]


@pytest.mark.asyncio
async def test_kept_handshakes_go_only_to_this_daemons_records_of_their_engine(monkeypatch):
    other = dict(ENGINE, clientInfo={"name": "other", "version": "1"})
    answer = {
        "type": "http-handshakes",
        "handshakes": [
            {"init_params": ENGINE, "engines": [[ME, START], [ME + 1, START], [ME, None], "x"]},
            {"init_params": other, "engines": [[ME + 3, START]]},
            {"init_params": "not an object", "engines": [[ME, "start-b"]]},
            {"init_params": ENGINE, "engines": [[{"not": "hashable"}, START], [ME + 4]]},
            {"init_params": ENGINE, "engines": 3},
            "not a group",
        ],
    }
    monkeypatch.setattr(http_session, "_ask", AsyncMock(return_value=answer))
    mine = _record("s1")
    second = _record("s1b", pid=ME + 1)
    other_params = _record("s5", pid=ME + 3)
    no_start = _record("s6", start=None)
    other_engine = _record("s2", pid=ME + 2)
    restarted = _record("s3", start="start-b")
    other_socket = _record("s4", sock="/other")
    try:
        await http_session.keep_handshakes("/sock")
        assert mine.frame["init_params"] == ENGINE and second.frame["init_params"] == ENGINE
        assert other_params.frame["init_params"] == other
        for record in (no_start, other_engine, restarted, other_socket):
            assert "init_params" not in record.frame
        # The re-grant sends the record's frame, so the params ride it back.
        assert dict(mine.frame, regrant=True)["init_params"] == ENGINE
    finally:
        http_session._GRANTED.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        None,
        [],
        "x",
        {"type": "http-refused"},
        {"type": "http-handshakes", "handshakes": 3},
        # The first round's shape, which no installed daemon sends.
        {"type": "http-handshakes", "engines": [{"pid": ME, "pid_start_id": START}]},
    ],
)
async def test_an_answer_that_is_not_the_handshakes_keeps_nothing(monkeypatch, caplog, answer):
    monkeypatch.setattr(http_session, "_ask", AsyncMock(return_value=answer))
    record = _record("s1")
    try:
        with caplog.at_level("WARNING", logger=http_session.__name__):
            await http_session.keep_handshakes("/sock")
        assert "init_params" not in record.frame
        assert "handshakes not carried" in caplog.text
    finally:
        http_session._GRANTED.clear()


@pytest.mark.asyncio
async def test_a_daemon_that_does_not_answer_does_not_delay_the_restart_past_the_bound(
    monkeypatch,
):
    never = asyncio.Event()

    async def silent(socket_path: str, frame: dict[str, Any]) -> Any:
        await never.wait()

    monkeypatch.setattr(http_session, "_ask", silent)
    bound = "_GRANT_TIMEOUT_SECS"
    monkeypatch.setattr(http_session, bound, 0.05)  # flake-ok: the bound under test, never raced
    record = _record("s1")
    try:
        # Ends within the grant timeout (set tiny above), not when the daemon answers.
        await finished(http_session.keep_handshakes("/sock"), "the ask gives up")
        assert "init_params" not in record.frame
    finally:
        http_session._GRANTED.clear()


@pytest.mark.asyncio
async def test_a_daemon_that_is_gone_answers_at_once(tmp_path):
    await finished(http_session.keep_handshakes(str(tmp_path / "none.sock")), "the ask")


@pytest.mark.asyncio
@pytest.mark.parametrize("restarting", [True, False])
async def test_the_broker_asks_only_before_a_stop_it_starts_again_after(monkeypatch, restarting):
    asked: list[str] = []
    refused: list[str] = []
    monkeypatch.setattr(
        http_session, "keep_handshakes", AsyncMock(side_effect=lambda p: asked.append(p))
    )
    monkeypatch.setattr(http_listener, "refuse", refused.append)
    orch = SimpleNamespace(_mcp_gateway_manager=MagicMock(socket_path="/sock"))
    await start_stop._keep_mcp_handshakes(orch, restarting=restarting)
    assert (asked, refused) == ((["/sock"], []) if restarting else ([], ["/sock"]))
    orch._mcp_gateway_manager = None
    for again in (True, False):
        await start_stop._keep_mcp_handshakes(orch, restarting=again)
    assert len(asked + refused) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["stub", "sharing"])
@pytest.mark.parametrize("failure", [None, ValueError("line past the limit"), OSError("gone")])
async def test_both_broker_restarts_ask_before_the_stop(monkeypatch, via, failure):
    """The ask comes first, and one that fails never stops the restart."""
    from kiro_crew.slack.gateway import GatewayOrchestrator

    order: list[str] = []
    orch = GatewayOrchestrator.__new__(GatewayOrchestrator)
    orch._cfg = SimpleNamespace(mcp_gateway=SimpleNamespace(stub_servers=["alpha"]))
    orch._mcp_gateway_manager = MagicMock(socket_path="/sock")
    orch._mcp_gateway_pending = None
    orch._mcp_stub_servers_started = frozenset({"beta"} if via == "stub" else {"alpha"})
    orch.dashboard_state = None
    orch.sessions = None

    async def stop() -> None:
        order.append("stop")
        orch._mcp_gateway_manager = None

    async def init(stub_servers: Any = None) -> None:
        order.append("init")

    monkeypatch.setattr(orch, "_stop_mcp_broker", stop)
    monkeypatch.setattr(orch, "_init_mcp_gateway", init)
    # The broker's applies read the config through the last-valid load.
    monkeypatch.setattr("kiro_crew.config.live.load_last_valid", lambda prev: orch._cfg)
    if failure is None:
        ask = AsyncMock(side_effect=lambda p: order.append("ask"))
        monkeypatch.setattr(http_session, "keep_handshakes", ask)
    else:
        monkeypatch.setattr(http_session, "_ask", AsyncMock(side_effect=failure))
    if via == "stub":
        await orch._apply_mcp_stub()
    else:
        await orch._apply_mcp_gateway_enabled(True)
    restart = ["stop", "init"] if failure else ["ask", "stop", "init"]
    assert order[: len(restart)] == restart


@pytest.mark.asyncio
async def test_an_ask_that_reaches_a_stopping_daemon_is_refused_and_keeps_nothing(daemon):
    await _front(daemon, _frame())
    try:
        (grant,) = http_front._GRANTS.values()
        grant.init_params = ENGINE
        await http_front.begin_stop()
        answer = http_front.apply_grant({"type": "http_grant", "handshakes": True}, ME, ME)
        assert answer == {"type": "http-refused", "reason": "no listener"}
    finally:
        await http_front.stop()


# -- size: the answer at 1000 and 2000 engines -----------------------------------
def _engines(count: int, monkeypatch, *, start_len: int = 10) -> bytes:
    """*count* engine processes with KAS's handshake on the daemon and as gateway records.

    Returns the daemon's answer as it writes it: one compact JSON line.
    """
    monkeypatch.setitem(http_front._STATE, "port", 4321)
    for n in range(count):
        pid, start = 4194303 - n, str(10**start_len - 1 - n)
        grant = http_front._Grant(SimpleNamespace(), pid, start, f"stub-{n}", {"time": {}})
        grant.init_params = ENGINE
        http_front._GRANTS[f"g{n}"] = grant
        _record(f"stub-{n}", pid=pid, start=start)
    answer = http_front.apply_grant({"type": "http_grant", "handshakes": True}, ME, ME)
    return json.dumps(answer, separators=(",", ":")).encode() + b"\n"


@contextlib.asynccontextmanager
async def _control_socket(line: bytes) -> AsyncIterator[str]:
    """A control socket that answers every ask with *line*; the gateway's records point at it."""

    async def answer(reader: Any, writer: Any) -> None:
        await reader.readline()
        writer.write(line)
        await writer.drain()
        writer.close()

    # nosemgrep: kirocrew.test-shared-tmp-dir -- a short AF_UNIX socket path under short_tmp_base(), removed in the finally below
    folder = tempfile.mkdtemp(prefix=SHORT_TMP_PREFIX + "carry-", dir=short_tmp_base())
    path = os.path.join(folder, "g.sock")
    server = await asyncio.start_unix_server(answer, path=path)
    for record in http_session._GRANTED.values():
        record.socket_path = path
    try:
        yield path
    finally:
        server.close()
        await server.wait_closed()
        shutil.rmtree(folder, ignore_errors=True)
        http_front._GRANTS.clear()
        http_session._GRANTED.clear()


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="a unix control socket")
@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1000, 2000])
async def test_every_engine_is_carried_at_a_thousand_and_two_thousand(monkeypatch, count):
    line = _engines(count, monkeypatch)
    # One params object and a (pid, start id) pair per engine: far under the read limit.
    assert len(line) < transport.DEFAULT_READ_LIMIT
    assert len(line) < 23 * count + 300
    async with _control_socket(line) as path:
        await finished(http_session.keep_handshakes(path), "the ask")
        kept = [r for r in http_session._GRANTED.values() if r.frame.get("init_params") == ENGINE]
        assert len(kept) == count


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="a unix control socket")
@pytest.mark.asyncio
async def test_an_answer_past_the_read_limit_carries_nothing(monkeypatch, caplog):
    line = _engines(4000, monkeypatch, start_len=20)
    # Longer than a control frame, which it may be: every engine's handshake is in it.
    assert len(line) > transport.DEFAULT_READ_LIMIT
    monkeypatch.setattr(http_session, "_ANSWER_LIMIT_BYTES", transport.DEFAULT_READ_LIMIT)
    async with _control_socket(line) as path:
        with caplog.at_level("WARNING", logger=http_session.__name__):
            await finished(http_session.keep_handshakes(path), "the ask")
        assert not any("init_params" in r.frame for r in http_session._GRANTED.values())
        assert "handshakes not carried" in caplog.text


# -- which ask failure warns ------------------------------------------------------
_HUNG = object()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case, outcome, level",
    [
        ("gone", FileNotFoundError("no socket"), "DEBUG"),
        ("refused", ConnectionRefusedError("refused"), "DEBUG"),
        ("no listener", {"type": "http-refused", "reason": "no listener"}, "DEBUG"),
        ("old build", {"type": "http-refused", "reason": "malformed"}, "WARNING"),
        ("hung", _HUNG, "WARNING"),
        ("garbage", ValueError("Expecting value"), "WARNING"),
        (
            "past the limit",
            ValueError("Separator is found, but chunk is longer than limit"),
            "WARNING",
        ),
        ("round-1 shape", {"type": "http-handshakes", "engines": []}, "WARNING"),
        ("empty list", {"type": "http-handshakes", "handshakes": []}, None),
    ],
)
async def test_which_ask_failure_logs_at_which_level(monkeypatch, caplog, case, outcome, level):
    async def ask(socket_path: str, frame: dict[str, Any]) -> Any:
        if outcome is _HUNG:
            await asyncio.Event().wait()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(http_session, "_ask", ask)
    monkeypatch.setattr(http_session, "_GRANT_TIMEOUT_SECS", 0.05)  # flake-ok: hung case's bound
    record = _record("s1")
    try:
        with caplog.at_level("DEBUG", logger=http_session.__name__):
            await finished(http_session.keep_handshakes("/sock"), case)
        mine = [r for r in caplog.records if "handshakes not carried" in r.getMessage()]
        assert [r.levelname for r in mine] == ([level] if level else [])
        assert "init_params" not in record.frame
    finally:
        http_session._GRANTED.clear()


@pytest.mark.asyncio
async def test_a_bool_pid_is_not_taken_as_a_pid(monkeypatch):
    # True == 1 in Python; only a real int names a process.
    answer = {
        "type": "http-handshakes",
        "handshakes": [{"init_params": ENGINE, "engines": [[True, START]]}],
    }
    monkeypatch.setattr(http_session, "_ask", AsyncMock(return_value=answer))
    record = _record("s1", pid=1)
    try:
        await http_session.keep_handshakes("/sock")
        assert "init_params" not in record.frame
    finally:
        http_session._GRANTED.clear()


# -- what a session was told ---------------- ------------------------------------------

_TOLD = {"jsonrpc": "2.0", "result": {"capabilities": {"resources": {}}}}


async def _open(port: int, server: str, *more: dict[str, Any]) -> str:
    """The engine's own session on *server*: its initialize, then *more*. Its id."""
    url = f"http://127.0.0.1:{port}/mcp/{server}"
    headers = {"Authorization": f"Bearer {TOKEN}"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": ENGINE}
    async with aiohttp.ClientSession() as http:
        for msg in (init, *more):
            async with http.post(url, json=msg, headers=headers) as resp:
                assert resp.status in (200, 202)
                headers["Mcp-Session-Id"] = resp.headers.get("Mcp-Session-Id") or headers.get(
                    "Mcp-Session-Id", ""
                )
    return headers["Mcp-Session-Id"]


async def _crashed(daemon: _Daemon, monkeypatch, *more: dict[str, Any]) -> tuple[Any, str]:
    """A session opened on one daemon, a liveness pong's ask, then that daemon gone.

    The gateway's record of the grant, as the next re-grant sends it, and the session id.
    """
    daemon.init_reply = _TOLD
    port = await _front(daemon, _frame())
    record = _record(f"stub-{TOKEN[:4]}")
    record.frame[http_session.SESSIONS_FIELD] = {}

    async def ask(_path: str, frame: dict[str, Any]) -> Any:
        return json.loads(json.dumps(http_front.apply_grant(frame, ME, ME)))

    monkeypatch.setattr(http_session, "_ask", ask)
    try:
        sid = await _open(port, "time", *more)
        await http_session.keep_handshakes("/sock")
    finally:
        await http_front.stop()
        http_front._GRANTS.clear()
    return dict(record.frame, regrant=True), sid


@needs_listener_handoff
@pytest.mark.asyncio
async def test_a_session_is_resumed_after_a_crash_from_what_the_last_pong_carried(
    daemon, monkeypatch
):
    regrant, sid = await _crashed(daemon, monkeypatch)
    port = await _front(daemon, regrant)
    try:
        assert (await _post(port, _headers(sid=sid), server="time"))[::2] == (200, sid)
        # The daemon that resumed it knows as much of it as the one before.
        answer = http_front.apply_grant({"type": "http_grant", "handshakes": True}, ME, ME)
        assert (
            answer[http_session.SESSIONS_FIELD][f"stub-{TOKEN[:4]}"]
            == regrant[http_session.SESSIONS_FIELD]
        )
    finally:
        await http_front.stop()


@needs_listener_handoff
@pytest.mark.asyncio
async def test_a_server_that_answers_its_handshake_differently_is_opened_afresh(
    daemon, monkeypatch
):
    regrant, sid = await _crashed(daemon, monkeypatch)
    daemon.init_reply = {"jsonrpc": "2.0", "result": {"capabilities": {"tools": {}}}}
    port = await _front(daemon, regrant)
    try:
        assert (await _post(port, _headers(sid=sid), server="time"))[0] == 404
        methods = [m["method"] for m in daemon.conns[-1]["msgs"]]
        assert methods == ["initialize"], "the call reached a server the session never met"
    finally:
        await http_front.stop()


@needs_listener_handoff
@pytest.mark.asyncio
async def test_a_session_the_gateway_never_heard_of_is_resumed_on_crews_servers_only(
    daemon, monkeypatch
):
    regrant, _sid = await _crashed(daemon, monkeypatch)
    regrant["servers"] = {"time": [], "kirocrew-cron": []}
    port = await _front(daemon, regrant)
    try:
        assert (await _post(port, _headers(), server="time"))[0] == 404
        assert (await _post(port, _headers(), server="kirocrew-cron"))[0] == 200
    finally:
        await http_front.stop()


@needs_listener_handoff
@pytest.mark.asyncio
async def test_a_connect_the_restart_cut_after_its_initialize_is_closed_unanswered(
    daemon, monkeypatch
):
    """The engine reads ``fetch failed`` and connects again; it meets a 404 with an SSE try."""
    regrant, _sid = await _crashed(daemon, monkeypatch)
    port = await _front(daemon, regrant)
    try:
        note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        async with aiohttp.ClientSession() as http:
            with pytest.raises(aiohttp.ServerDisconnectedError):
                await http.post(f"http://127.0.0.1:{port}/mcp/time", json=note, headers=_headers())
        # Any other request says the session is older than its connect, and stays 404.
        assert (await _post(port, _headers(), server="time"))[0] == 404
    finally:
        await http_front.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("told", ["x", {"s": 1}, {"s": ["d"]}, {"s": None}])
async def test_carried_sessions_of_another_shape_are_not_taken(daemon, told):
    await _front(daemon, _frame(regrant=True, **{http_session.SESSIONS_FIELD: told}))
    try:
        (grant,) = http_front._GRANTS.values()
        assert not grant.carried
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_each_ask_is_answered_with_the_grants_changed_since_the_last(daemon, monkeypatch):
    daemon.init_reply = _TOLD
    port = await _front(daemon, _frame(), _frame("b" * 64))
    asked: list[dict[str, Any]] = []
    answers: list[Any] = []

    async def ask(_path: str, frame: dict[str, Any]) -> Any:
        asked.append(frame)
        answers.append(http_front.apply_grant(frame, ME, ME))
        return answers[-1]

    monkeypatch.setattr(http_session, "_ask", ask)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda _path: ME)
    _record(f"stub-{TOKEN[:4]}")
    try:
        await _open(port, "time")
        for _ in range(2):
            await http_session.keep_handshakes("/sock")
        assert list(answers[0][http_session.SESSIONS_FIELD]) == [f"stub-{TOKEN[:4]}"]
        assert answers[1]["handshakes"] == [] and answers[1][http_session.SESSIONS_FIELD] == {}
        assert asked[0]["since"] == 0 and asked[1]["since"] == answers[0]["seq"] > 0
        # Another daemon numbers its own changes, so it is asked for all of them.
        monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda _path: ME + 1)
        await http_session.keep_handshakes("/sock")
        assert asked[2]["since"] == 0
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_every_liveness_pong_of_the_serving_daemon_asks(monkeypatch):
    kept: list[str] = []
    monkeypatch.setattr(http_session, "keep_handshakes", AsyncMock(side_effect=kept.append))
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda _path: 4321)
    monkeypatch.setattr(http_session, "_PASS_TOLD", {"/sock": 4321})
    await http_session.regrant_after_restart("/sock", 4321)
    assert kept == []  # no session holds a grant: nothing to keep
    _record("s1").daemon_pid = 4321
    await http_session.regrant_after_restart("/sock", 4321)
    assert kept == ["/sock"]


# -- between two pongs -------------------------------------------------------------------


def _stub(name: str) -> dict[str, Any]:
    argv = ["-m", http_session.STUB_MODULE, "--server", name]
    return {"name": name, "command": "python3", "args": argv, "env": []}


@needs_listener_handoff
@pytest.mark.asyncio
async def test_a_session_opened_after_the_last_pong_is_resumed_after_a_crash(daemon, monkeypatch):
    """No pong comes here: the grant's own asks bring what the engine was told."""
    monkeypatch.setattr(http_session, "_FOLLOW_GAP_SECS", 0.0)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda _path: ME)
    daemon.init_reply = _TOLD
    port = await _front(daemon)

    async def ask(_path: str, frame: dict[str, Any]) -> Any:
        return json.loads(json.dumps(http_front.apply_grant(frame, ME, ME, {"own": {"time"}})))

    monkeypatch.setattr(http_session, "_ask", ask)
    try:
        (element,) = await http_session.serve_over_http(
            "/sock", ME, "dashboard:chat-a", "stub-new", [_stub("time")]
        )
        assert element["type"] == "http", "the front did not take the server"
        frame = http_session._GRANTED["stub-new"].frame
        monkeypatch.setitem(globals(), "TOKEN", frame["token"])
        sid = await _open(port, "time")
        await async_wait_until(
            lambda: sid in http_session._GRANTED["stub-new"].frame[http_session.SESSIONS_FIELD],
            describe=lambda: "the gateway never heard of the session",
        )
    finally:
        await http_front.stop()
        http_front._GRANTS.clear()
    # As the engine's answer to the session start leaves it on the record (``http_rule``).
    kept = dict(http_session._GRANTED["stub-new"].frame, rule="not_in_force")
    port = await _front(daemon, dict(kept, regrant=True))
    try:
        headers = dict(_headers(sid=sid), Authorization=f"Bearer {frame['token']}")
        status, reply, again = await _post(port, headers, server="time")
        assert (status, again) == (200, sid) and "result" in reply
    finally:
        await http_front.stop()


def _answer(seq: int, **sessions: Any) -> dict[str, Any]:
    fields = {http_session.SESSIONS_FIELD: sessions, "seq": seq}
    return {"type": "http-handshakes", "handshakes": [], **fields}


@pytest.mark.asyncio
async def test_many_chats_opened_at_once_share_one_line_of_asks(monkeypatch):
    """One ask at a time for the whole gateway, a gap apart, whatever the number of grants."""
    monkeypatch.setattr(http_session, "_FOLLOW_GAP_SECS", 0.0)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda _path: ME)
    now = [100.0]
    monkeypatch.setattr(http_session, "_follow_clock", lambda: now[0])
    out, most, asked = 0, 0, []

    async def ask(_path: str, frame: dict[str, Any]) -> Any:
        nonlocal out, most
        out += 1
        most = max(most, out)
        asked.append(frame["since"])
        await asyncio.sleep(0)
        out -= 1
        if len(asked) == 3:
            now[0] += http_session._FOLLOW_SECS  # quiet for the whole window
        return _answer(7)  # one change, heard with the first ask

    monkeypatch.setattr(http_session, "_ask", ask)
    for n in range(500):
        _record(f"s{n}")
        http_session._follow("/sock")
    try:
        await finished(http_session._FOLLOWING["/sock"], "the asks end once nothing changes")
        assert asked == [0, 7, 7] and most == 1
    finally:
        http_session._GRANTED.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["hung or gone", "no session left"])
async def test_the_asks_end_with_the_daemon_or_the_last_session(monkeypatch, caplog, why):
    monkeypatch.setattr(http_session, "_FOLLOW_GAP_SECS", 0.0)
    asks = AsyncMock(side_effect=asyncio.TimeoutError)
    monkeypatch.setattr(http_session, "_ask", asks)
    if why == "hung or gone":
        _record("s1")
    try:
        http_session._follow("/sock")
        await finished(http_session._FOLLOWING["/sock"], "the asks")
        assert asks.await_count == (1 if why == "hung or gone" else 0)
    finally:
        http_session._GRANTED.clear()


@pytest.mark.asyncio
async def test_an_answer_older_than_one_already_heard_takes_nothing_back(monkeypatch):
    """A pong's ask and a grant's can be out together, and end in either order."""
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda _path: ME)
    record = _record("s1")
    late: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    answers = iter([late, None])

    async def ask(_path: str, _frame: dict[str, Any]) -> Any:
        held = next(answers)
        return await held if held is not None else _answer(9, s1={"new": "d"})

    monkeypatch.setattr(http_session, "_ask", ask)
    try:
        first = asyncio.ensure_future(http_session.keep_handshakes("/sock"))
        await asyncio.sleep(0)
        await http_session.keep_handshakes("/sock")
        late.set_result(_answer(5, s1={}))
        await finished(first, "the older ask")
        assert record.frame[http_session.SESSIONS_FIELD] == {"new": "d"}
        assert http_session._HEARD["/sock"] == (ME, 9)
    finally:
        http_session._GRANTED.clear()
