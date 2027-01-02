"""The grant names a server per chat only when every condition holds; else the stub stays."""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import pytest
from mcp_http_front_helpers import grant_frame, registers_name_only

from kiro_crew.acp import child_spawn_record, fabric_runtime_session_setup, runtime_session_setup
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKENDS_KNOWN
from kiro_crew.config.integration_sections import MANAGED_STUB_LEADER
from kiro_crew.mcp_gateway import http_front, http_front_probes, http_session, per_chat_copy
from kiro_crew.mcp_gateway.pool import PoolKey

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

ME = os.getpid()
_LAUNCH_WIRE = {
    "wrap": {"mode": "standard", "strip_python_env": True},
    "background": False,
    "scoped": False,
    "wrapped": False,
    "rlimit": "session-host",
    "env": {"PATH": "/usr/bin"},
    "work_dir": "/work/chat",
    "scope_owner": "dashboard:chat-1",
}


def _frame(servers: dict[str, list[str]], **extra: Any) -> dict[str, Any]:
    return {
        **grant_frame(
            "t" * 64,
            "stub-token",
            caller={"session_key": "dashboard:chat-1", "session_type": "dashboard"},
            servers=servers,
        ),
        **extra,
    }


@pytest.fixture
def front(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setitem(http_front._STATE, "port", 4321)
    monkeypatch.setitem(http_front._STATE, "serve", None)
    monkeypatch.setitem(http_front._STATE, "backend_up", lambda register: False)
    retreated: set[str] = {"browser"}
    monkeypatch.setitem(
        http_front._STATE, "retreated", lambda register: register["server_name"] in retreated
    )
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {
            "type": "register",
            "server_name": name,
            "poolable": "--poolable" in argv,
        },
    )
    monkeypatch.setattr(
        http_front,
        "_per_chat_keys",
        lambda name, register, launch: (f"c-{name}", f"r-{name}", launch),
    )
    yield retreated
    http_front._GRANTS.clear()
    from kiro_crew.mcp_gateway import http_per_chat

    for copy in list(http_per_chat._COPIES.values()):
        copy.close()
    http_per_chat._COPIES.clear()
    http_per_chat._HOLDERS.clear()


def _prepared() -> dict[str, Any]:
    launch = per_chat_copy.parse_launch(dict(_LAUNCH_WIRE))
    assert launch is not None
    return {"launch": launch, "secret": set()}


def test_a_retreated_server_is_served_per_chat_and_opens_nothing_ahead(front) -> None:
    servers = {"browser": ["--poolable"], "fetch": ["--poolable"]}
    answer = http_front.apply_grant(_frame(servers), ME, ME, _prepared())
    assert answer["served"] == ["browser"] and answer["per_chat"] == ["browser"]
    (grant,) = http_front._GRANTS.values()
    assert grant.per_chat["browser"][0] == "c-browser"
    assert grant.ahead == {}


@pytest.mark.parametrize(
    "case",
    ["no launch", "secret", "not retreated", "control plane", "not owner"],
)
def test_without_every_condition_the_server_keeps_its_stub(front, case: str) -> None:
    prepared: dict[str, Any] = _prepared()
    servers = {"browser": ["--poolable"]}
    if case == "no launch":
        prepared = {}
    elif case == "secret":
        prepared["secret"] = {"browser"}
    elif case == "not retreated":
        front.clear()
    elif case == "control plane":
        front.add(MANAGED_STUB_LEADER)
        servers = {MANAGED_STUB_LEADER: ["--poolable"]}
    peer = ME + 1 if case == "not owner" else ME
    answer = http_front.apply_grant(_frame(servers), peer, ME, prepared)
    assert answer.get("per_chat", []) == []
    if case == "control plane":
        assert answer["served"] == [MANAGED_STUB_LEADER]
    elif case != "not owner":
        assert answer["served"] == []


def _broken(register: dict[str, Any]) -> bool:
    raise RuntimeError("the ledger cannot be read")


@pytest.mark.parametrize("probe", [None, _broken], ids=["no probe", "probe failed"])
def test_a_server_whose_retreat_cannot_be_told_is_served_per_chat(
    front, monkeypatch: pytest.MonkeyPatch, probe: Any
) -> None:
    """Unknown is not "no": the server is kept apart even with its shared backend up."""
    monkeypatch.setitem(http_front._STATE, "retreated", probe)
    monkeypatch.setitem(http_front._STATE, "backend_up", lambda register: True)
    assert http_front._retreated({"server_name": "fetch"}) is None
    answer = http_front.apply_grant(_frame({"fetch": ["--poolable"]}), ME, ME, _prepared())
    assert answer["served"] == ["fetch"] and answer["per_chat"] == ["fetch"]


def test_the_retreat_probe_answers_yes_or_no_when_it_can_tell(front) -> None:
    assert http_front._retreated({"server_name": "browser"}) is True
    assert http_front._retreated({"server_name": "fetch"}) is False


@pytest.mark.parametrize("regrant", [False, True], ids=["first grant", "re-grant"])
def test_a_launch_no_per_chat_key_can_be_built_from_spares_the_rest_of_the_grant(
    front, monkeypatch: pytest.MonkeyPatch, regrant: bool
) -> None:
    """A register no pool key can be built from fails the retreat question and the key
    alike: that server keeps its stub (404 on a re-grant), the control plane is served."""
    monkeypatch.setattr(http_front, "_per_chat_keys", http_front_probes._per_chat_keys)
    monkeypatch.setitem(http_front._STATE, "retreated", PoolKey.from_register)
    frame = _frame({"browser": ["--poolable"], MANAGED_STUB_LEADER: ["--poolable"]})
    if regrant:
        frame.update(regrant=True, per_chat_names=["browser"])
    answer = http_front.apply_grant(frame, ME, ME, _prepared())
    assert answer["served"] == [MANAGED_STUB_LEADER]
    assert answer.get("per_chat", []) == []


def test_a_regrant_serves_a_per_chat_server_per_chat_again_or_not_at_all(front) -> None:
    servers = {"browser": ["--poolable"]}
    frame = _frame(servers, regrant=True, per_chat_names=["browser"])
    answer = http_front.apply_grant(frame, ME, ME, _prepared())
    assert answer["per_chat"] == ["browser"]
    http_front._GRANTS.clear()
    answer = http_front.apply_grant(dict(frame, token="u" * 64), ME, ME, {})
    assert answer["served"] == [] and answer["per_chat"] == []


@pytest.mark.asyncio
async def test_prepare_refuses_a_foreign_sender_a_bad_launch_or_one_it_cannot_reproduce(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    good = _frame({"browser": []}, launch=dict(_LAUNCH_WIRE))
    registers_name_only(monkeypatch)
    monkeypatch.setattr(per_chat_copy, "reproducible", lambda launch: True)
    monkeypatch.setattr(per_chat_copy, "keeps_its_stub", lambda r: r["server_name"] == "vault")
    assert await http_front.prepare_per_chat(good, ME + 1, ME) == {}
    bad = dict(good, launch={"wrap": {"mode": "standard", "seal": True}})
    assert "launch" not in await http_front.prepare_per_chat(bad, ME, ME)
    ready = await http_front.prepare_per_chat(
        _frame({"browser": [], "vault": []}, launch=dict(_LAUNCH_WIRE)), ME, ME
    )
    assert ready["secret"] == {"vault"} and ready["launch"].scope_owner == "dashboard:chat-1"
    monkeypatch.setattr(per_chat_copy, "reproducible", lambda launch: False)
    assert "launch" not in await http_front.prepare_per_chat(good, ME, ME)


def _record() -> child_spawn_record.ChildSpawnRecord:
    return child_spawn_record.ChildSpawnRecord(
        wrap_kwargs={"mode": "standard", "extra_hidden_dirs": ("/h",)},
        background_scope=True,
        scoped=True,
        rlimit_profile="session-host",
        env={"PATH": "/usr/bin"},
        cwd="/work",
        wrapped_by_crew=True,
    )


def test_only_a_kas_session_with_a_spawn_record_sends_a_launch() -> None:
    kas: Any = SimpleNamespace(acp_backend=ACP_BACKEND_KAS)
    assert fabric_runtime_session_setup._per_chat_launch(kas, "dashboard:a", "/w") is None
    setattr(kas, child_spawn_record.HOST_ATTR, _record())
    wire = fabric_runtime_session_setup._per_chat_launch(kas, "dashboard:a", "/w")
    assert wire is not None and wire["scope_owner"] == "dashboard:a"
    assert wire["wrap"]["extra_hidden_dirs"] == ["/h"] and wire["work_dir"] == "/w"
    assert per_chat_copy.parse_launch(wire) is not None
    other: Any = SimpleNamespace(acp_backend=ACP_BACKEND_CLAUDE)
    setattr(other, child_spawn_record.HOST_ATTR, _record())
    assert fabric_runtime_session_setup._per_chat_launch(other, "dashboard:a", "/w") is None


def test_the_launch_goes_to_exactly_the_backends_it_went_to_before() -> None:
    # Every known backend id, with a spawn record: only KAS gets a launch, as
    # before the gate read the HTTP-front membership table.
    launched = set()
    for backend in ACP_BACKENDS_KNOWN:
        rt: Any = SimpleNamespace(acp_backend=backend)
        setattr(rt, child_spawn_record.HOST_ATTR, _record())
        if fabric_runtime_session_setup._per_chat_launch(rt, "dashboard:a", "/w") is not None:
            launched.add(backend)
    assert launched == {ACP_BACKEND_KAS}


@pytest.mark.asyncio
async def test_the_gateway_sends_the_launch_and_keeps_per_chat_names_for_the_regrant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[dict[str, Any]] = []

    async def fake_grant(socket_path: str, frame: dict[str, Any]):
        sent.append(frame)
        return 4321, 77, ["browser"], ["browser"]

    monkeypatch.setattr(http_session, "_grant", fake_grant)
    monkeypatch.setattr(http_session.http_listener, "held_port", lambda sock: 4321)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda sock: 77)
    monkeypatch.setattr(http_session, "build_claim_frame", lambda *a: {"caller": {}, "pid": ME})
    stub = {
        "name": "browser",
        "command": "/venv/bin/python",
        "args": ["-m", http_session.STUB_MODULE, "--server", "browser"],
    }
    out = await http_session.serve_over_http(
        "/sock", ME, "dashboard:a", "stub-token", [stub], {"wrap": {}, "env": {"A": "1"}}
    )
    assert out[0]["type"] == "http"
    assert sent[0]["launch"]["env"] == {"A": "1"}
    assert http_session._GRANTED["stub-token"].frame["per_chat_names"] == ["browser"]
    http_session._GRANTED.clear()


@pytest.mark.asyncio
async def test_a_confined_sessions_user_stub_stays_a_stub_and_only_the_control_plane_is_granted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.mcp_gateway.session_confinement import PER_CHAT_ENV

    sent: list[dict[str, Any]] = []

    async def fake_grant(socket_path: str, frame: dict[str, Any]):
        sent.append(frame)
        return 4321, 77, sorted(frame["servers"]), []

    monkeypatch.setattr(http_session, "_grant", fake_grant)
    monkeypatch.setattr(http_session.http_listener, "held_port", lambda sock: 4321)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda sock: 77)
    monkeypatch.setattr(http_session, "build_claim_frame", lambda *a: {"caller": {}, "pid": ME})
    marked = [{"name": PER_CHAT_ENV, "value": "1"}]

    def stub(name: str) -> dict[str, Any]:
        args = ["-m", http_session.STUB_MODULE, "--server", name]
        return {"name": name, "command": "/venv/bin/python", "args": args, "env": marked}

    out = await http_session.serve_over_http(
        "/sock", ME, "dashboard:a", "stub-token", [stub("browser"), stub(MANAGED_STUB_LEADER)]
    )
    assert sorted(sent[0]["servers"]) == [MANAGED_STUB_LEADER]
    by_name = {e["name"]: e for e in out}
    assert by_name["browser"] == stub("browser")
    assert by_name[MANAGED_STUB_LEADER]["type"] == "http"
    http_session._GRANTED.clear()


async def _own_stub_session(
    monkeypatch: pytest.MonkeyPatch, session_key: str, supported: bool
) -> list[Any]:
    """``_own_stub_session`` for one KAS session with a spawn record; the launches sent."""
    from kiro_crew.acp import runtime as acp_runtime

    launches: list[Any] = []

    async def fake_serve(sock, pid, key, token, entries, launch=None, confined=False, work_dir=""):
        launches.append(launch)
        return entries

    async def noop(*a, **k):
        return True

    monkeypatch.setattr(fabric_runtime_session_setup, "serve_over_http", fake_serve)
    monkeypatch.setattr(fabric_runtime_session_setup.http_listener, "SUPPORTED", supported)
    monkeypatch.setattr(acp_runtime, "send_claim", noop)
    monkeypatch.setattr(runtime_session_setup, "send_agent_binding", noop)
    monkeypatch.setattr(acp_runtime, "publish_session_token", lambda *a: None)
    rt: Any = SimpleNamespace(acp_backend=ACP_BACKEND_KAS, _mcp_gateway_socket="/sock", pid=ME)
    setattr(rt, child_spawn_record.HOST_ATTR, _record())
    stub = {
        "name": "browser",
        "command": "/venv/bin/python",
        "args": ["-m", http_session.STUB_MODULE, "--server", "browser"],
    }
    await runtime_session_setup._own_stub_session(rt, [stub], session_key, "/w")
    return launches


@pytest.mark.asyncio
async def test_a_prewarmed_session_and_a_platform_without_the_front_send_no_grant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert await _own_stub_session(monkeypatch, "", True) == []
    assert await _own_stub_session(monkeypatch, "dashboard:a", False) == []
    (launch,) = await _own_stub_session(monkeypatch, "dashboard:a", True)
    assert launch is not None and launch["scope_owner"] == "dashboard:a"


class _RunningVirtual:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _started_copy(grant: Any) -> tuple[Any, _RunningVirtual]:
    session = http_front._per_chat_session(grant, "browser")
    virtual = _RunningVirtual()
    session.copy.virtual = virtual
    return session.copy, virtual


def test_the_copy_ends_with_the_last_grant_that_holds_it(front) -> None:
    from kiro_crew.mcp_gateway import http_per_chat

    servers = {"browser": ["--poolable"]}
    http_front.apply_grant(_frame(servers), ME, ME, _prepared())
    second = _frame(servers, token="s" * 64, stub_session_token="sub-agent-token")
    http_front.apply_grant(second, ME, ME, _prepared())
    grant = next(iter(http_front._GRANTS.values()))
    copy, virtual = _started_copy(grant)
    http_front.apply_revoke({"stub_session_token": "stub-token"}, ME, ME)
    assert not virtual.closed and not copy.closed
    http_front.apply_revoke({"stub_session_token": "sub-agent-token"}, ME, ME)
    assert virtual.closed and copy.closed
    assert "c-browser" not in http_per_chat._COPIES and "c-browser" not in http_per_chat._HOLDERS


@pytest.mark.asyncio
async def test_the_copy_ends_when_the_sweep_finds_its_engine_gone(
    front, monkeypatch: pytest.MonkeyPatch
) -> None:
    http_front.apply_grant(_frame({"browser": ["--poolable"]}), ME, ME, _prepared())
    copy, virtual = _started_copy(next(iter(http_front._GRANTS.values())))
    monkeypatch.setattr("kiro_crew.mcp_gateway.live_bound.runtime_gone", lambda pid, start: True)
    assert await http_front.sweep_gone() == 1
    assert virtual.closed and copy.closed


def test_a_stub_that_does_not_pool_is_served_per_chat(front) -> None:
    """Sharing switched off with servers still stubbed: today a private backend per chat
    at chat start; now a per-chat copy at the first call."""
    front.clear()
    answer = http_front.apply_grant(
        _frame({"time": [], "fetch": ["--poolable"]}), ME, ME, _prepared()
    )
    assert answer["per_chat"] == ["time"] and answer["served"] == ["time"]
    kept_on_stub = _prepared()
    kept_on_stub["secret"] = {"time"}
    http_front._GRANTS.clear()
    answer = http_front.apply_grant(_frame({"time": []}, token="v" * 64), ME, ME, kept_on_stub)
    assert answer["per_chat"] == [] and answer["served"] == []


def test_a_new_launch_never_joins_or_restarts_the_copy_of_the_old_one(
    front, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An engine started again for the same chat (another launch) gets its own copy; the
    old copy ends with the old grant and is never restarted from the new launch."""
    monkeypatch.setattr(
        http_front,
        "_per_chat_keys",
        lambda name, register, launch: (
            per_chat_copy.copy_key(launch.scope_owner, name, "ident", launch),
            "r",
            launch,
        ),
    )
    old = per_chat_copy.parse_launch(dict(_LAUNCH_WIRE, env={"PATH": "/usr/bin", "OLD": "x"}))
    new = per_chat_copy.parse_launch(dict(_LAUNCH_WIRE, work_dir="/work/chat-new"))
    assert old is not None and new is not None
    servers = {"browser": ["--poolable"]}
    http_front.apply_grant(_frame(servers), ME, ME, {"launch": old, "secret": set()})
    old_grant = next(iter(http_front._GRANTS.values()))
    first = http_front._per_chat_session(old_grant, "browser")
    renewed = _frame(servers, token="n" * 64, stub_session_token="new-engine")
    http_front.apply_grant(renewed, ME, ME, {"launch": new, "secret": set()})
    new_grant = http_front._GRANTS[http_front.token_digest("n" * 64)]
    second = http_front._per_chat_session(new_grant, "browser")
    assert first.copy is not second.copy
    virtual, _serve = second.copy._open_virtual()
    assert virtual.per_chat is new
    http_front.apply_revoke({"stub_session_token": "stub-token"}, ME, ME)
    assert first.copy.closed and not second.copy.closed
    # A sub-agent on the chat's engine has the same spawn record: the same copy.
    sub = _frame(servers, token="q" * 64, stub_session_token="sub-agent")
    http_front.apply_grant(sub, ME, ME, {"launch": new, "secret": set()})
    sub_grant = http_front._GRANTS[http_front.token_digest("q" * 64)]
    assert http_front._per_chat_session(sub_grant, "browser").copy is second.copy


@pytest.mark.parametrize("case", ["secret", "control plane"])
def test_a_regrant_runs_the_first_grants_checks(front, case: str) -> None:
    name = "browser" if case == "secret" else MANAGED_STUB_LEADER
    prepared = _prepared()
    if case == "secret":
        prepared["secret"] = {"browser"}
    frame = _frame({name: ["--poolable"]}, regrant=True, per_chat_names=[name])
    answer = http_front.apply_grant(frame, ME, ME, prepared)
    assert answer["per_chat"] == [] and answer["served"] == []


@pytest.mark.asyncio
async def test_an_engine_env_naming_a_vault_secret_keeps_every_stub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(per_chat_copy, "reproducible", lambda launch: True)
    monkeypatch.setattr(per_chat_copy, "keeps_its_stub", lambda register: "")
    wire = dict(_LAUNCH_WIRE, env={"PATH": "/usr/bin", "TOKEN": "secret://vault/x"})
    frame = _frame({"browser": []}, launch=wire)
    assert "launch" not in await http_front.prepare_per_chat(frame, ME, ME)


@pytest.mark.asyncio
async def test_a_strict_sessions_real_start_grants_only_the_control_plane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through ``_own_stub_session`` and the real ``serve_over_http``: the runtime's
    per-chat mark reaches every stub element, so the grant names only Kiro Crew's own
    server and the user's stays a stub that runs per chat."""
    from kiro_crew.acp import runtime as acp_runtime
    from kiro_crew.mcp_gateway.session_confinement import PER_CHAT_ENV

    sent: list[dict[str, Any]] = []

    async def fake_grant(socket_path: str, frame: dict[str, Any]):
        sent.append(frame)
        return 4321, 77, sorted(frame["servers"]), []

    async def noop(*a, **k):
        return True

    monkeypatch.setattr(http_session, "_grant", fake_grant)
    monkeypatch.setattr(http_session.http_listener, "held_port", lambda sock: 4321)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda sock: 77)
    monkeypatch.setattr(http_session, "build_claim_frame", lambda *a: {"caller": {}, "pid": ME})
    monkeypatch.setattr(fabric_runtime_session_setup.http_listener, "SUPPORTED", True)
    monkeypatch.setattr(acp_runtime, "send_claim", noop)
    monkeypatch.setattr(runtime_session_setup, "send_agent_binding", noop)
    monkeypatch.setattr(acp_runtime, "publish_session_token", lambda *a: None)
    rt: Any = SimpleNamespace(
        acp_backend=ACP_BACKEND_KAS,
        _mcp_gateway_socket="/sock",
        pid=ME,
        _extra_env={PER_CHAT_ENV: "1"},
    )
    setattr(rt, child_spawn_record.HOST_ATTR, _record())

    def stub(name: str) -> dict[str, Any]:
        args = ["-m", http_session.STUB_MODULE, "--server", name]
        return {"name": name, "command": "/venv/bin/python", "args": args}

    entries, _token = await runtime_session_setup._own_stub_session(
        rt, [stub("browser"), stub(MANAGED_STUB_LEADER)], "dashboard:strict", "/w"
    )

    assert [sorted(f["servers"]) for f in sent] == [[MANAGED_STUB_LEADER]]
    by_name = {e["name"]: e for e in entries}
    assert by_name["browser"].get("type") != "http"
    assert by_name[MANAGED_STUB_LEADER]["type"] == "http"
    http_session._GRANTED.clear()
