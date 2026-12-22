"""The organization's sandbox rule holds on the HTTP front as it holds on main.

On main the engine decides every server that is not Kiro Crew's: under an
organization's sandbox rule it refuses a stdio server while Kiro's sandbox is not
running, and starts it inside that sandbox while it runs. Over the front the engine
starts nothing for such a server, so gatewayd holds each of a session's requests to
one until the session's verdict is known (``mcp_gateway.http_rule``), a per-chat copy
starts under the same gate, and a session whose verdict hands its servers back to the
engine gets main's entries again before its turn.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from mcp_http_front_helpers import release, start_front

from kiro_crew.mcp_gateway import http_front, http_per_chat, http_rule, http_session
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import finished

GOV = http_rule.GOVERNANCE
SBX = http_rule.SANDBOX
TOKEN = "c" * 64
STUB = "stub-token-rule"
THIRD = "github"


@pytest.fixture(autouse=True)
def _clean():
    yield
    release()
    http_session._GRANTED.clear()
    http_front._GRANTS.clear()


# ── the verdict ──


@pytest.mark.parametrize(
    ("governance", "sandbox", "want"),
    [
        (None, None, http_rule.PENDING),
        (None, {"status": "unavailable"}, http_rule.PENDING),
        ({"isEnterprise": False}, None, http_rule.NOT_IN_FORCE),
        ({"isEnterprise": False}, {"status": "unavailable"}, http_rule.NOT_IN_FORCE),
        ({"isEnterprise": False}, {"status": "running"}, http_rule.NOT_IN_FORCE),
        ({"isEnterprise": True}, {"status": "unavailable"}, http_rule.PENDING),
        ({"policyState": "undecided"}, {"status": "unavailable"}, http_rule.PENDING),
        ({"policyState": "unavailable"}, None, http_rule.STOPPED),
        ({"policyState": "in-force"}, None, http_rule.PENDING),
        ({"policyState": "in-force"}, {"status": "disabled"}, http_rule.NOT_IN_FORCE),
        ({"policyState": "in-force"}, {"status": "unavailable"}, http_rule.REFUSE),
        ({"policyState": "in-force"}, {"status": "running"}, http_rule.HAND_BACK),
        ({"policyState": "in-force"}, {"status": "starting"}, http_rule.PENDING),
    ],
)
def test_the_verdict_reads_governance_first_and_the_sandbox_only_under_a_rule(
    governance: Any, sandbox: Any, want: str
) -> None:
    assert http_rule.verdict(governance, sandbox) == want


def test_a_pending_request_is_bounded_below_the_engines_own_patience() -> None:
    # KAS gives up on one MCP request after 60 s; the handshake must get an answer.
    assert 0 < http_rule.RULE_WAIT_SECS < 60


# ── the gateway's half ──


def _runtime() -> SimpleNamespace:
    return SimpleNamespace()


def _record(stub: str, session_key: str, servers: dict[str, list[str]]) -> http_session._Granted:
    frame = {
        "type": "http_grant",
        "token": stub * 2,
        "stub_session_token": stub,
        "caller": {"session_key": session_key},
        "servers": servers,
    }
    record = http_session._Granted("/sock", frame, 4242, 77)
    http_session._GRANTED[stub] = record
    return record


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    monkeypatch.setattr(http_rule, "_send", lambda path, stub, rule: out.append((path, stub, rule)))
    return out


def test_frames_before_the_start_answer_name_the_verdict_at_bind(sent: list) -> None:
    runtime = _runtime()
    record = _record(STUB, "dashboard:chat-a", {THIRD: []})
    # The engine sends both frames before its session/new answer, so before the bind.
    http_rule.note_frame(runtime, GOV, {"sessionId": "s1", "policyState": "in-force"})
    http_rule.note_frame(runtime, SBX, {"sessionId": "s1", "status": "disabled"})
    http_rule.note_frame(runtime, SBX, {"sessionId": "s1", "status": "unavailable"})
    assert sent == []
    http_rule.bind(runtime, "s1", STUB)
    assert sent == [("/sock", STUB, http_rule.REFUSE)]
    # The re-grant after a gatewayd restart replays the record, verdict included.
    assert record.frame["rule"] == http_rule.REFUSE
    # A later frame that changes the verdict is sent again; an equal one is not.
    http_rule.note_frame(runtime, SBX, {"sessionId": "s1", "status": "unavailable"})
    http_rule.note_frame(runtime, SBX, {"sessionId": "s1", "status": "running"})
    assert sent[1:] == [("/sock", STUB, http_rule.HAND_BACK)]
    assert http_rule.handed_back(runtime, "dashboard:chat-a")


def test_each_session_gets_its_own_verdict_across_many_starts(sent: list) -> None:
    runtime = _runtime()
    want: dict[str, str] = {}
    for n in range(500):
        sid, stub = f"s{n}", f"stub-{n}"
        _record(stub, f"dashboard:chat-{n}", {THIRD: []})
        status = ("disabled", "unavailable", "running")[n % 3]
        http_rule.note_frame(runtime, GOV, {"sessionId": sid, "policyState": "in-force"})
        http_rule.note_frame(runtime, SBX, {"sessionId": sid, "status": status})
        want[stub] = {
            "disabled": http_rule.NOT_IN_FORCE,
            "unavailable": http_rule.REFUSE,
            "running": http_rule.HAND_BACK,
        }[status]
    for n in reversed(range(500)):
        http_rule.bind(runtime, f"s{n}", f"stub-{n}")
    assert {stub: rule for _path, stub, rule in sent} == want
    assert len(sent) == 500


def test_a_session_end_drops_its_frames_and_keeps_the_hand_back(sent: list) -> None:
    runtime = _runtime()
    _record(STUB, "dashboard:chat-a", {THIRD: []})
    http_rule.note_frame(runtime, GOV, {"sessionId": "s1", "policyState": "in-force"})
    http_rule.note_frame(runtime, SBX, {"sessionId": "s1", "status": "running"})
    http_rule.bind(runtime, "s1", STUB)
    http_rule.forget(runtime, "s1")
    assert "s1" not in runtime._http_rule_frames
    assert "s1" not in runtime._http_rule_bound
    # The chat keeps main's entries on this engine process for every later assembly.
    assert http_rule.handed_back(runtime, "dashboard:chat-a")
    assert not http_rule.handed_back(runtime, "dashboard:chat-b")


def test_a_frame_naming_no_session_or_another_method_is_not_kept(sent: list) -> None:
    runtime = _runtime()
    http_rule.note_frame(runtime, GOV, {"policyState": "in-force"})
    http_rule.note_frame(runtime, "_kiro/mcp/status", {"sessionId": "s1"})
    http_rule.note_frame(runtime, SBX, ["not", "a", "mapping"])
    assert runtime.__dict__.get("_http_rule_frames", {}) == {}


class _Provider:
    def __init__(self, runtime: Any, session_id: str) -> None:
        self._runtime = runtime
        self._handle = SimpleNamespace(session_id=session_id)
        self.marked = 0

    def mark_mcp_config_changed(self) -> None:
        self.marked += 1


def test_a_session_still_pending_at_its_turn_is_handed_back(sent: list) -> None:
    runtime = _runtime()
    record = _record(STUB, "dashboard:chat-a", {"kirocrew-core": [], THIRD: []})
    http_rule.bind(runtime, "s1", STUB)
    provider = _Provider(runtime, "s1")
    http_rule.hand_back_at_turn(provider)
    assert provider.marked == 1
    assert record.frame["rule"] == http_rule.HAND_BACK
    assert sent == [("/sock", STUB, http_rule.HAND_BACK)]
    assert http_rule.handed_back(runtime, "dashboard:chat-a")


@pytest.mark.parametrize("status", ["disabled", "unavailable"])
def test_a_session_with_a_serving_or_refusing_verdict_is_not_reloaded(
    sent: list, status: str
) -> None:
    runtime = _runtime()
    _record(STUB, "dashboard:chat-a", {THIRD: []})
    http_rule.note_frame(runtime, GOV, {"sessionId": "s1", "policyState": "in-force"})
    http_rule.note_frame(runtime, SBX, {"sessionId": "s1", "status": status})
    http_rule.bind(runtime, "s1", STUB)
    provider = _Provider(runtime, "s1")
    http_rule.hand_back_at_turn(provider)
    assert provider.marked == 0
    assert not http_rule.handed_back(runtime, "dashboard:chat-a")


def test_a_session_serving_only_the_control_plane_is_never_handed_back(sent: list) -> None:
    runtime = _runtime()
    _record(STUB, "dashboard:chat-a", {"kirocrew-core": []})
    http_rule.bind(runtime, "s1", STUB)
    provider = _Provider(runtime, "s1")
    http_rule.hand_back_at_turn(provider)
    assert provider.marked == 0 and sent == []


@pytest.mark.asyncio
async def test_a_handed_back_chat_keeps_its_other_servers_as_stubs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.acp import fabric_runtime_session_setup as setup
    from kiro_crew.agent_sdk.backends_mcp import ACP_BACKEND_KAS

    seen: list[bool] = []

    async def serve(*args: Any, confined: bool = False, **kwargs: Any) -> list:
        seen.append(confined)
        return []

    monkeypatch.setattr(setup, "serve_over_http", serve)
    monkeypatch.setattr(setup.http_listener, "SUPPORTED", True)
    monkeypatch.setattr(setup, "session_confined", lambda runtime: False)
    monkeypatch.setattr(setup, "_per_chat_launch", lambda *a: None)
    runtime = SimpleNamespace(
        _mcp_gateway_socket="/sock", pid=UNALLOCATABLE_PID, acp_backend=ACP_BACKEND_KAS
    )
    await setup.served_over_http(runtime, "dashboard:chat-a", "tok", [], "/w")
    runtime._http_rule_handed_back = {"dashboard:chat-a"}
    await setup.served_over_http(runtime, "dashboard:chat-a", "tok", [], "/w")
    await setup.served_over_http(runtime, "dashboard:chat-b", "tok", [], "/w")
    assert seen == [False, True, False]


@pytest.mark.asyncio
async def test_a_daemon_that_names_no_rule_gate_serves_the_control_plane_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = [
        {"type": "http-granted", "port": 4242, "daemon_pid": 7, "served": ["kirocrew-core", THIRD]},
        {
            "type": "http-granted",
            "port": 4242,
            "daemon_pid": 7,
            "served": ["kirocrew-core", THIRD],
            "per_chat": [THIRD],
            "rule_gate": http_rule.FRONT_RULE_VERSION,
        },
    ]

    async def ask(path: str, frame: dict) -> dict:
        return answers.pop(0)

    monkeypatch.setattr(http_session, "_ask", ask)
    assert await http_session._grant("/sock", {}) == (4242, 7, ["kirocrew-core"], [])
    assert await http_session._grant("/sock", {}) == (4242, 7, ["kirocrew-core", THIRD], [THIRD])


# ── gatewayd's half ──


def _grant(rule: str = http_rule.PENDING) -> SimpleNamespace:
    grant = SimpleNamespace(
        rule=rule,
        rule_known=asyncio.Event(),
        caller=SimpleNamespace(session_key="dashboard:chat-a"),
        stub_session_token=STUB,
    )
    if rule != http_rule.PENDING:
        grant.rule_known.set()
    return grant


def test_kiro_crews_own_servers_are_the_set_mains_rule_path_names() -> None:
    from kiro_crew import kas_registry_loopback
    from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS

    # Main serves these over its loopback web entries when the engine refuses their
    # stubs under the rule (``web_entries``); the front must name the same set.
    for name in (*KIROCREW_BIN_MCP_SERVERS, THIRD):
        element = {"name": name, "command": "/usr/bin/kirocrew"}
        assert (name in http_rule._CONTROL_PLANE) is kas_registry_loopback._is_control_plane(
            element
        ), name


@pytest.mark.asyncio
@pytest.mark.parametrize("server", ["kirocrew-core", "kirocrew-secrets", "kirocrew-computer"])
async def test_kiro_crews_own_servers_wait_for_nothing_and_stop_only_with_mains_start(
    server: str,
) -> None:
    for rule in http_rule.VERDICTS - {http_rule.STOPPED}:
        # PENDING included: never held, so an engine that names no rule waits for none.
        assert await http_rule.held_back(_grant(rule), server) is None, rule
    # The engine could not read the rules: main's start fails at Crew's first server.
    why = await http_rule.held_back(_grant(http_rule.STOPPED), server)
    assert why is not None and server in why and "could not read" in why


def test_a_session_serving_an_opted_in_crew_server_is_not_handed_back(sent: list) -> None:
    runtime = _runtime()
    _record(STUB, "dashboard:chat-a", {"kirocrew-core": [], "kirocrew-secrets": []})
    http_rule.note_frame(runtime, GOV, {"sessionId": "s1", "policyState": "in-force"})
    http_rule.note_frame(runtime, SBX, {"sessionId": "s1", "status": "running"})
    http_rule.bind(runtime, "s1", STUB)
    provider = _Provider(runtime, "s1")
    http_rule.hand_back_at_turn(provider)
    assert provider.marked == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", [http_rule.REFUSE, http_rule.STOPPED, http_rule.HAND_BACK])
async def test_a_ruled_out_server_is_refused_and_a_free_one_served(rule: str) -> None:
    assert await http_rule.held_back(_grant(http_rule.NOT_IN_FORCE), THIRD) is None
    why = await http_rule.held_back(_grant(rule), THIRD)
    assert why is not None and THIRD in why


@pytest.mark.asyncio
async def test_a_pending_request_is_refused_at_the_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_rule, "RULE_WAIT_SECS", 0)
    why = await http_rule.held_back(_grant(), THIRD)
    assert why is not None and "no organization rule" in why


@pytest.mark.asyncio
async def test_a_pending_request_waits_for_the_verdict_and_takes_it() -> None:
    grant = _grant()
    waiting = asyncio.ensure_future(http_rule.held_back(grant, THIRD))
    await asyncio.sleep(0)
    assert not waiting.done()
    http_front._GRANTS["d"] = grant  # type: ignore[assignment]
    taken = http_rule.apply_rule(
        {"stub_session_token": STUB, "rule": http_rule.NOT_IN_FORCE}, os.getpid(), os.getpid()
    )
    assert taken == {"type": "http-rule-taken", "grants": 1}
    assert await finished(waiting, "the held request") is None


def test_only_the_owning_gateway_names_a_verdict() -> None:
    grant = _grant()
    http_front._GRANTS["d"] = grant  # type: ignore[assignment]
    frame = {"stub_session_token": STUB, "rule": http_rule.NOT_IN_FORCE}
    assert http_rule.apply_rule(frame, 4242, os.getpid())["type"] == "http-refused"
    assert http_rule.apply_rule(frame, None, os.getpid())["type"] == "http-refused"
    assert http_rule.apply_rule(frame, os.getpid(), 0)["type"] == "http-refused"
    bad = {"stub_session_token": STUB, "rule": "serve-everything"}
    assert http_rule.apply_rule(bad, os.getpid(), os.getpid())["type"] == "http-refused"
    assert grant.rule == http_rule.PENDING and not grant.rule_known.is_set()


def test_a_regrant_carries_the_verdict_and_a_first_grant_none() -> None:
    grant = _grant()
    http_rule.take_from_frame(grant, {})
    assert grant.rule == http_rule.PENDING
    http_rule.take_from_frame(grant, {"rule": "anything else"})
    assert grant.rule == http_rule.PENDING
    http_rule.take_from_frame(grant, {"rule": http_rule.REFUSE})
    assert grant.rule == http_rule.REFUSE and grant.rule_known.is_set()


class _Virtual:
    opened = 0

    def __init__(self) -> None:
        self.closed = False

    async def open(self, serve: Any) -> None:
        _Virtual.opened += 1

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg["id"], "result": {"capabilities": {}}}

    async def send(self, msg: dict[str, Any]) -> None:
        return None

    def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_a_per_chat_copy_starts_nothing_the_rule_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from kiro_crew.mcp_gateway import per_chat_record

    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    monkeypatch.setattr(http_rule, "RULE_WAIT_SECS", 0)
    _Virtual.opened = 0
    copy = http_per_chat.copy_for("rule-copy", THIRD, "rk", lambda: (_Virtual(), None))
    try:
        for rule in (http_rule.PENDING, http_rule.REFUSE, http_rule.HAND_BACK):
            grant = _grant(rule)
            session = http_per_chat.PerChatSession(copy, lambda sid: None)
            session.admit = lambda g=grant: http_rule.held_back(g, THIRD)
            init = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}
            reply = await finished(session.request(init), "the held handshake")
            assert "error" in reply, rule
            call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {}}
            reply = await finished(session.request(call), "the held call")
            assert "error" in reply, rule
        assert _Virtual.opened == 0 and not copy.running
        session = http_per_chat.PerChatSession(copy, lambda sid: None)
        session.admit = lambda: http_rule.held_back(_grant(http_rule.NOT_IN_FORCE), THIRD)
        init = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}
        await finished(session.request(init), "the served handshake")
        assert _Virtual.opened == 1 and copy.running
    finally:
        copy.close()


# ── the front, end to end ──


async def _daemon(reader, writer, identity) -> None:
    """The stub handler: registered, ready, then answers each request."""
    import json

    json.loads(await reader.readline())
    writer.write(b'{"type":"registered"}\n')
    await reader.readline()
    writer.write(b'{"type":"ready"}\n')
    await writer.drain()
    while line := await reader.readline():
        msg = json.loads(line)
        if "id" in msg and "method" in msg:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": {"m": msg["method"]}}
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()


@pytest.mark.asyncio
async def test_the_front_holds_a_third_party_request_until_the_verdict_and_refuses_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    monkeypatch.setattr(http_rule, "RULE_WAIT_SECS", 0)
    port = await start_front(_daemon, backend_up=lambda register: True)
    try:
        frame = {
            "type": "http_grant",
            "token": TOKEN,
            "pid": os.getpid(),
            "pid_start_id": None,
            "stub_session_token": STUB,
            "caller": {"session_key": "dashboard:chat-a", "session_type": "dashboard"},
            "servers": {"kirocrew-core": [], THIRD: []},
        }
        answer = http_front.apply_grant(frame, os.getpid(), os.getpid())
        assert answer["rule_gate"] == http_rule.FRONT_RULE_VERSION
        assert sorted(answer["served"]) == sorted(["kirocrew-core", THIRD])
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        auth = {"Authorization": f"Bearer {TOKEN}"}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        async with aiohttp.ClientSession() as http:
            base = f"http://127.0.0.1:{port}/mcp/"
            # PENDING at the bound: refused, and no session is kept for it.
            async with http.post(base + THIRD, json=init, headers=auth) as resp:
                body = await resp.json()
            assert "no organization rule" in body["error"]["message"]
            assert not grant.sessions
            # Kiro Crew's own server is never held.
            async with http.post(base + "kirocrew-core", json=init, headers=auth) as resp:
                assert (await resp.json())["result"] == {"m": "initialize"}
            # REFUSE: main's engine refuses the server; so does the front.
            http_rule.apply_rule(
                {"stub_session_token": STUB, "rule": "refuse"}, os.getpid(), os.getpid()
            )
            async with http.post(base + THIRD, json=init, headers=auth) as resp:
                assert "not running" in (await resp.json())["error"]["message"]
            # NOT_IN_FORCE: served, as main's engine starts it.
            http_rule.apply_rule(
                {"stub_session_token": STUB, "rule": "not_in_force"}, os.getpid(), os.getpid()
            )
            async with http.post(base + THIRD, json=init, headers=auth) as resp:
                assert (await resp.json())["result"] == {"m": "initialize"}
            # STOPPED: main's start stops at Kiro Crew's first server; so does the front.
            http_rule.apply_rule(
                {"stub_session_token": STUB, "rule": "stopped"}, os.getpid(), os.getpid()
            )
            for server in ("kirocrew-core", THIRD):
                async with http.post(base + server, json=init, headers=auth) as resp:
                    assert "could not read" in (await resp.json())["error"]["message"]
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_verdict_gatewayd_did_not_take_is_sent_again_until_it_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _record(STUB, "dashboard:chat-a", {THIRD: []})
    record.daemon_pid = 7
    record.frame = dict(record.frame, rule=http_rule.NOT_IN_FORCE)
    record.rule_taken = http_rule.NOT_IN_FORCE
    asked: list[str] = []
    answers: list[Any] = [ConnectionRefusedError(), {}, {"type": "http-rule-taken", "grants": 1}]

    async def ask(path: str, frame: dict[str, Any]) -> Any:
        asked.append(frame["rule"])
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(http_session, "_ask", ask)
    # The rule now refuses, and the frame that says so is lost: gatewayd would go on
    # serving under the old verdict.
    http_rule._set(_runtime(), STUB, record, http_rule.REFUSE, "s1")
    await asyncio.gather(*http_rule._SENDS)
    await http_rule.resend_owed("/sock", 8)  # another daemon: its re-grant carries it
    assert len(asked) == 1
    for _ in range(3):
        await http_rule.resend_owed("/sock", 7)
    assert asked == [http_rule.REFUSE] * 3 and record.rule_taken == http_rule.REFUSE


def test_a_verdict_the_engine_withdraws_is_withdrawn_at_gatewayd(sent: list) -> None:
    runtime = _runtime()
    record = _record(STUB, "dashboard:chat-a", {THIRD: []})
    http_rule.note_frame(runtime, GOV, {"sessionId": "s1", "isEnterprise": False})
    http_rule.bind(runtime, "s1", STUB)
    # The organization's rule comes in force and its sandbox is not up yet.
    http_rule.note_frame(runtime, GOV, {"sessionId": "s1", "policyState": "in-force"})
    http_rule.note_frame(runtime, SBX, {"sessionId": "s1", "status": "starting"})
    http_rule.note_frame(runtime, SBX, {"sessionId": "s1", "status": "unavailable"})
    rules = [rule for _path, _stub, rule in sent]
    assert rules == [http_rule.NOT_IN_FORCE, http_rule.PENDING, http_rule.REFUSE]
    assert record.frame["rule"] == http_rule.REFUSE


@pytest.mark.asyncio
async def test_a_grant_whose_verdict_is_withdrawn_waits_for_the_next_one() -> None:
    grant = _grant(http_rule.NOT_IN_FORCE)
    http_rule.take_from_frame(grant, {"rule": http_rule.NOT_IN_FORCE})
    http_rule.take_from_frame(grant, {"rule": http_rule.PENDING})
    waiting = asyncio.ensure_future(http_rule.held_back(grant, THIRD))
    for _ in range(3):
        await asyncio.sleep(0)
    assert not waiting.done()
    http_rule.take_from_frame(grant, {"rule": http_rule.REFUSE})
    assert "is not started" in str(await finished(waiting, "the held request"))
