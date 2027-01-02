"""With the Runtime Fabric on, a no-op MCP write keeps a KAS session on the HTTP front resident.

Each composition mints a new HTTP grant token (``http_session.serve_over_http``) and
puts it in every front element's ``Authorization`` header. The re-inject compare
(``mcp_projection_fingerprint``) replaces that composition's own grant token as it
replaces the stub token, so an unchanged set sends no load and the session keeps
its first grant. The grant minted for the declined load is revoked
(``revoke_on_failed_start``). Every real change still reloads: the front's port, a
server added or removed, a server moved between stub and front, a ``url``, any
other header, a user server's own bearer.

The runtime is a real ``AcpRuntime`` on a fake process that records the verbs;
gatewayd's grant answer and revoke are fakes, and every token is a made-up value.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
from typing import Any, Callable
from unittest.mock import MagicMock

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _make_runtime
from test_kas_mcp_reinject_unchanged_set import _BATCH, _hold_a_job, _old_handle

from kiro_crew.acp import fabric_runtime_session_setup
from kiro_crew.acp import runtime as acp_runtime
from kiro_crew.acp import runtime_session_load, runtime_session_setup
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV, runtime_fabric_on
from kiro_crew.mcp_gateway import http_session

SOCK = "/sock-keep-resident"
DAEMON = 77


def _stub(name: str) -> dict[str, Any]:
    args = ["-m", http_session.STUB_MODULE, "--server", name]
    return {"name": name, "command": "/venv/bin/python", "args": args, "env": []}


def _user_http(url: str = "https://mcp.example.test/a", key: str = "made-up-key") -> dict:
    """A user's own remote server, which no grant token names."""
    return {
        "type": "http",
        "name": "remote",
        "url": url,
        "headers": [
            {"name": "X-Api-Key", "value": key},
            {"name": "Authorization", "value": "Bearer made-up-user-bearer"},
        ],
    }


class _World:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pooled: list[dict[str, Any]] = [_stub("docs"), _stub("web"), _user_http()]
        self.batch: list[dict[str, Any]] = copy.deepcopy(_BATCH)
        self.port = 4321
        self.serve: Callable[[list[str]], list[str]] = lambda names: names
        self.sent: list[str] = []
        self.revoked: list[str] = []
        counter = itertools.count(1)
        # Made-up grant tokens, 64 hex digits each, never a real one.
        monkeypatch.setattr(http_session.secrets, "token_hex", lambda n: f"{next(counter):064x}")

        async def noop(*a: Any, **k: Any) -> bool:
            return True

        async def grant(socket_path: str, frame: dict[str, Any]) -> tuple:
            return self.port, DAEMON, self.serve(sorted(frame["servers"])), []

        async def revoke(socket_path: str, stub: str) -> None:
            self.revoked.append(stub)

        monkeypatch.setattr(http_session, "_GRANTED", {})
        monkeypatch.setattr(http_session, "_grant", grant)
        monkeypatch.setattr(http_session, "_revoke", revoke)
        monkeypatch.setattr(http_session.http_listener, "held_port", lambda sock: self.port)
        monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda sock: DAEMON)
        monkeypatch.setattr(
            http_session, "build_claim_frame", lambda *a: {"caller": {}, "pid": 4242}
        )
        monkeypatch.setattr(fabric_runtime_session_setup.http_listener, "SUPPORTED", True)
        for module in (acp_runtime, runtime_session_setup):
            monkeypatch.setattr(module, "send_claim", noop)
            monkeypatch.setattr(module, "publish_session_token", lambda *a: None)
        monkeypatch.setattr(runtime_session_setup, "send_agent_binding", noop)
        monkeypatch.setattr(
            acp_runtime,
            "_pooled_session_servers_and_ref_spec",
            lambda *a, **k: (copy.deepcopy(self.pooled), None, (), ()),
        )
        monkeypatch.setattr(runtime_session_load, "MOUNTED_MCP_WAIT_SECS", 0)
        from kiro_crew.acp.harness import SessionExtras

        runtime, _, _ = _make_runtime()
        runtime._can_load_session = True
        runtime._acp_backend = ACP_BACKEND_KAS
        runtime._mcp_gateway_socket = SOCK

        async def send(method: str, params: dict, timeout: float | None = None) -> dict:
            if method in (METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD):
                self.sent.append(method)
            if method == METHOD_SESSION_LOAD:
                self.last_servers = params.get("mcpServers") or []
                if runtime_fabric_on():
                    # The engine names the session's organization rule (none in force)
                    # before it answers the load, as the reader loop records it.
                    from kiro_crew.mcp_gateway import http_rule

                    rule = {"sessionId": params.get("sessionId"), "isEnterprise": False}
                    http_rule.note_frame(runtime, http_rule.GOVERNANCE, rule)
                return {"modes": {"currentModeId": "kirocrew"}, "models": []}
            return {}

        async def agents(agent: str, **_kwargs: object) -> SessionExtras:
            return SessionExtras(custom_agents=copy.deepcopy(self.batch), mcp_prereg_clients={})

        monkeypatch.setattr(runtime, "_send_and_await", send)
        monkeypatch.setattr(runtime, "_kas_custom_agents", agents)
        # The fake engine reports no server, so nothing waits for Crew's own to be up.
        monkeypatch.setattr(runtime, "_wait_managed_mcp", noop)
        self.provider = AcpSessionProvider(
            _old_handle(),  # type: ignore[arg-type]
            runtime,
            session_key="dashboard:keep",
            kas_memory_mode="",
        )
        self.provider.reclaim = MagicMock()  # type: ignore[method-assign]

    async def reinject(self) -> None:
        self.provider.mark_mcp_config_changed()
        await self.provider.apply_pending_mcp_reinjection()
        # Each revoke is a task the loop runs; wait for exactly those.
        await asyncio.gather(*list(http_session._REVOKES))

    async def start(self) -> str:
        """Load once so the handle records its set; the stub token its grant is under."""
        await self.reinject()
        assert self.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
        self.sent.clear()
        self.revoked.clear()
        return str(self.provider._handle.stub_session_token)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    return _World(monkeypatch)


def _front_elements(servers: list[dict[str, Any]]) -> list[str]:
    return sorted(e["name"] for e in servers if e.get("type") == "http" and e["name"] != "remote")


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_a_write_that_changes_nothing_keeps_the_session_and_its_grant(world) -> None:
    resident = await world.start()
    assert _front_elements(world.last_servers) == ["docs", "web"]
    held = http_session.granted_frame(resident)["token"]
    handle = world.provider._handle

    await world.reinject()

    assert world.sent == []
    assert world.provider._handle is handle
    # The session's MCP calls go on over the grant it already holds.
    assert http_session.granted_frame(resident)["token"] == held
    assert resident not in world.revoked


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_the_declined_grant_is_revoked(world) -> None:
    resident = await world.start()

    await world.reinject()

    assert world.sent == []
    assert list(http_session._GRANTED) == [resident]
    assert len(world.revoked) == 1 and world.revoked[0] != resident


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_the_front_not_serving_keeps_stubs_and_sends_no_load(world) -> None:
    world.serve = lambda names: []
    await world.start()
    assert _front_elements(world.last_servers) == []

    await world.reinject()

    assert world.sent == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_some_servers_on_the_front_and_some_stubs_send_no_load(world) -> None:
    world.serve = lambda names: [n for n in names if n != "web"]
    await world.start()
    assert _front_elements(world.last_servers) == ["docs"]

    await world.reinject()

    assert world.sent == []


def _port_moved(world: _World) -> None:
    world.port = 4322


def _server_added(world: _World) -> None:
    world.pooled.append(_stub("extra"))


def _server_removed(world: _World) -> None:
    world.pooled = [e for e in world.pooled if e["name"] != "web"]


def _moved_to_a_stub(world: _World) -> None:
    world.serve = lambda names: [n for n in names if n != "web"]


def _other_header(world: _World) -> None:
    world.pooled[2] = _user_http(key="made-up-key-2")


def _user_bearer(world: _World) -> None:
    world.pooled[2]["headers"][1]["value"] = "Bearer made-up-user-bearer-2"


def _url(world: _World) -> None:
    world.pooled[2] = _user_http(url="https://mcp.example.test/b")


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "change",
    [
        _port_moved,
        _server_added,
        _server_removed,
        _moved_to_a_stub,
        _other_header,
        _user_bearer,
        _url,
    ],
)
async def test_a_real_change_reloads(world, change) -> None:
    await world.start()
    change(world)

    await world.reinject()

    assert world.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]


def _other_argv(world: _World) -> None:
    """A front element shows the server's name alone: its command is in the grant."""
    world.pooled[0]["args"].append("--verbose")


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "change, waits",
    [(_server_added, True), (_server_removed, False), (_other_argv, False), (_user_bearer, False)],
)
async def test_only_an_added_server_waits_for_a_background_job(
    world, monkeypatch, change, waits
) -> None:
    resident = await world.start()
    held = http_session.granted_frame(resident)["token"]
    _hold_a_job(monkeypatch, world.provider.session_id)
    change(world)

    await world.reinject()

    assert world.sent == ([] if waits else [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD])
    assert world.provider._mcp_reinject_pending is waits
    if waits:
        assert http_session.granted_frame(resident)["token"] == held


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("change", [None, _server_added], ids=["alone", "with an added server"])
async def test_a_lost_grant_waits_for_no_job(world, monkeypatch, change) -> None:
    """Nothing the front serves answers the session until it reloads."""
    resident = await world.start()
    _hold_a_job(monkeypatch, world.provider.session_id)
    if change is not None:
        change(world)
    http_session._GRANTED.pop(resident)

    await world.reinject()

    assert world.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_the_first_server_on_the_front_waits_for_a_background_job(world, monkeypatch) -> None:
    """The session had nothing on the front, so it held no grant that could be lost."""
    world.pooled = [_user_http()]
    await world.start()
    assert http_session._GRANTED == {}
    _hold_a_job(monkeypatch, world.provider.session_id)
    _server_added(world)

    await world.reinject()

    assert world.sent == [] and world.provider._mcp_reinject_pending is True


def _front_comes_up(world: _World) -> None:
    world.serve = lambda names: names


def _front_comes_up_and_a_server_is_added(world: _World) -> None:
    _front_comes_up(world)
    _server_added(world)


def _front_comes_up_and_a_server_is_removed(world: _World) -> None:
    _front_comes_up(world)
    _server_removed(world)


def _front_comes_up_and_a_server_is_edited(world: _World) -> None:
    _front_comes_up(world)
    _other_argv(world)


def _front_comes_up_and_a_bearer_changes(world: _World) -> None:
    _front_comes_up(world)
    _user_bearer(world)


def _front_comes_up_and_an_env_entry_goes(world: _World) -> None:
    """The front carries no env, so an entry that is not Crew's own is not on it."""
    world.pooled[0]["env"] = []
    _front_comes_up(world)


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "change, waits",
    [
        (_front_comes_up, True),
        (_front_comes_up_and_a_server_is_added, True),
        (_front_comes_up_and_a_server_is_removed, False),
        (_front_comes_up_and_a_server_is_edited, False),
        (_front_comes_up_and_a_bearer_changes, False),
        (_front_comes_up_and_an_env_entry_goes, False),
    ],
)
async def test_the_move_of_a_chat_opened_before_the_front_was_up_waits_for_its_job(
    world, monkeypatch, change, waits
) -> None:
    """Its servers are the same ones, so the move by itself is no change to end a job for."""
    if change is _front_comes_up_and_an_env_entry_goes:
        world.pooled[0]["env"] = [{"name": "DOCS_ROOT", "value": "/srv/docs"}]
    world.serve = lambda names: []
    await world.start()
    assert _front_elements(world.last_servers) == []
    _hold_a_job(monkeypatch, world.provider.session_id)
    change(world)

    await world.reinject()

    assert world.sent == ([] if waits else [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD])
    assert world.provider._mcp_reinject_pending is waits


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_the_move_is_made_once_the_job_has_ended(world, monkeypatch) -> None:
    from kiro_crew.agent_sdk import background_tasks as bt

    world.serve = lambda names: []
    await world.start()
    sid = world.provider.session_id
    store = _hold_a_job(monkeypatch, sid)
    _front_comes_up_and_a_server_is_added(world)
    await world.reinject()
    assert world.sent == []

    monkeypatch.setattr(bt, "WAKE_GRACE_SECS", 0)
    store.upsert(sid, bt.BACKEND_KAS, "job-1", status=bt.STATUS_COMPLETED)
    await world.provider.apply_pending_mcp_reinjection()

    assert world.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
    assert _front_elements(world.last_servers) == ["docs", "extra", "web"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("added", [False, True], ids=["alone", "with an added server"])
async def test_a_front_at_another_address_waits_for_no_job(world, monkeypatch, added) -> None:
    """The session's elements name the address nothing answers on any more."""
    await world.start()
    _hold_a_job(monkeypatch, world.provider.session_id)
    _port_moved(world)
    if added:
        _server_added(world)

    await world.reinject()

    assert world.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_a_server_back_on_its_stub_waits_for_a_background_job(world, monkeypatch) -> None:
    await world.start()
    _hold_a_job(monkeypatch, world.provider.session_id)
    _moved_to_a_stub(world)

    await world.reinject()

    assert world.sent == [] and world.provider._mcp_reinject_pending is True


def _crews_own_started_by_the_engine(name: str = "kirocrew-guide") -> dict[str, Any]:
    """How a session of an agent no overlay holds yet runs one of Crew's own servers."""
    env = [{"name": "KIROCREW_PORT", "value": "5000"}]
    return {
        "type": "stdio",
        "name": name,
        "command": "/venv/bin/kirocrew",
        "args": [name.replace("kirocrew", "mcp")],
        "env": env,
    }


def _pooled_on_the_front(world: _World) -> None:
    world.pooled[0] = _stub("kirocrew-guide")


def _pooled_on_a_stub(world: _World) -> None:
    _pooled_on_the_front(world)
    world.serve = lambda names: []


def _pooled_and_a_server_is_added(world: _World) -> None:
    _pooled_on_the_front(world)
    _server_added(world)


def _pooled_and_a_server_is_removed(world: _World) -> None:
    _pooled_on_the_front(world)
    _server_removed(world)


def _crews_own_is_gone(world: _World) -> None:
    del world.pooled[0]


def _a_persons_own_is_pooled(world: _World) -> None:
    """Whether a person's server is pooled is theirs to set, so it is a change to it."""
    world.pooled[1] = _stub("mine")


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "change, waits",
    [
        (_pooled_on_the_front, True),
        (_pooled_on_a_stub, True),
        (_pooled_and_a_server_is_added, True),
        (_pooled_and_a_server_is_removed, False),
        (_crews_own_is_gone, False),
        (_a_persons_own_is_pooled, False),
    ],
)
async def test_crews_own_servers_of_a_new_agent_file_get_pooled_after_its_job(
    world, monkeypatch, change, waits
) -> None:
    """The session began before gatewayd's pass wrote its agent an overlay."""
    mine = {**_crews_own_started_by_the_engine("mine"), "env": []}
    world.pooled = [_crews_own_started_by_the_engine(), mine, _stub("web"), _user_http()]
    await world.start()
    recorded = world.provider._handle.mcp_projection_fingerprint
    assert recorded.direct == {"kirocrew-guide"}
    _hold_a_job(monkeypatch, world.provider.session_id)
    change(world)

    await world.reinject()

    assert world.sent == ([] if waits else [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD])
    assert world.provider._mcp_reinject_pending is waits


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_a_load_that_pools_crews_own_records_them_pooled(world) -> None:
    """The form the compare lends the next set never reaches the handle's record."""
    world.pooled = [_crews_own_started_by_the_engine(), _user_http()]
    await world.start()
    _pooled_on_the_front(world)

    await world.reinject()

    assert world.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
    recorded = world.provider._handle.mcp_projection_fingerprint
    assert recorded.direct == frozenset() and "stub" in recorded.parts["mcpServers"][0]


def _rule(**fields: Any) -> dict[str, Any]:
    return {"capability": "subagent", "effect": "deny", **fields}


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("held", [[], [_rule(match=["kirocrew"])]], ids=["no rule", "a rule"])
@pytest.mark.parametrize(
    "added, waits",
    [
        (_rule(match=["written-meanwhile"]), True),
        (_rule(), False),
        (_rule(match=["*"], exclude=["reviewer"]), False),
        (_rule(match=["*"]), False),
        ({"capability": "shell", "effect": "deny", "match": ["rm"]}, False),
    ],
    ids=["an agent by name", "every agent", "all but a list", "a star", "another capability"],
)
async def test_an_agent_file_written_meanwhile_ends_no_job(
    world, monkeypatch, held, added, waits
) -> None:
    """Crew denies the sub-agent tool each agent it cannot register, from the files on disk."""
    if held:
        world.batch[0]["permissions"] = {"rules": list(held)}
    await world.start()
    _hold_a_job(monkeypatch, world.provider.session_id)
    world.batch[0]["permissions"] = {"rules": [*held, added]}
    _server_added(world)

    await world.reinject()

    assert world.sent == ([] if waits else [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD])


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_a_deny_added_to_a_sub_agents_file_waits_for_no_job(world, monkeypatch) -> None:
    """Its author wrote that one, and only the sub-agent's own entry shows it."""
    helper = {"id": "helper", "description": "helps", "prompt": "help"}
    world.batch.append(helper)
    await world.start()
    _hold_a_job(monkeypatch, world.provider.session_id)
    helper["permissions"] = {"rules": [_rule(match=["deployer"])]}
    _server_added(world)

    await world.reinject()

    assert world.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("name", ["kirocrew-core", "docs"])
def test_a_stub_and_its_front_element_compare_equal_as_kas_gets_them(monkeypatch, name) -> None:
    """Each transport gets keys of its own on the way to the engine: none tells them apart."""
    from kiro_crew.acp import mcp_projection_fabric
    from kiro_crew.acp.harness.kas import _with_reply_limit
    from kiro_crew.acp.kas_legacy_negotiation import _pin_legacy_negotiation
    from kiro_crew.acp.mcp_projection_fingerprint import only_adds_servers, projection_fingerprint
    from kiro_crew.providers.mirrors.identity import with_env

    argv = ["--server", name]
    grant = {"token": "b" * 64, "servers": {name: argv}}
    granted = MagicMock(frame=grant)
    stub = {**_stub(name), "autoApprove": ["read"], "disabledTools": ["write"], "timeout": 9000}
    stub = with_env(stub, {"KIROCREW_STUB_SESSION_TOKEN": "a" * 64})
    monkeypatch.setattr(http_session, "_GRANTED", {"on-the-front": granted})
    front = http_session.http_element(stub, 4321, grant["token"])

    def digest(element: dict[str, Any], token: str) -> str:
        servers = _pin_legacy_negotiation([_with_reply_limit(element)], 60_000)
        return projection_fingerprint({"mcpServers": servers}, token)

    before, after = digest(stub, "on-a-stub"), digest(front, "on-the-front")

    assert isinstance(after, mcp_projection_fabric._FabricDigest)
    assert (before.front, after.front) == ("", "127.0.0.1:4321")
    assert before != after
    assert only_adds_servers(before, after) and only_adds_servers(after, before)


@pytest.mark.asyncio
async def test_fabric_off_reaches_no_grant_code(world, monkeypatch) -> None:
    # Unset even under a run that forces the fabric on for every test.
    monkeypatch.delenv(RUNTIME_FABRIC_ENV, raising=False)
    calls: list[str] = []
    monkeypatch.setattr(http_session, "granted_frame", lambda stub: calls.append(stub) or {})
    monkeypatch.setattr(http_session, "grant_lost", lambda stub: calls.append(stub) or False)
    await world.start()
    assert _front_elements(world.last_servers) == []

    await world.reinject()

    assert world.sent == []
    assert calls == []
    assert http_session._GRANTED == {}
