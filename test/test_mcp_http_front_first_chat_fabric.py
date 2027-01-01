"""The first chat after a start gets a person's servers from the front, though none runs yet.

Such a server's shared backend is down: nobody asked for it. The grant serves it all the
same and starts nothing; the engine's own ``initialize`` starts it, once the session's
organization rule is named. What the stub did when that start was refused, the front does:
the chat's own copy for a target the daemon cannot run, a typed error for a full host.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import (  # noqa: F401 -- fixtures register by import
    _held_listeners,
    grant_frame,
    record_dir,
    rpc_answer,
    start_front,
)
from test_http_per_chat_grant import _LAUNCH_WIRE

from kiro_crew.acp import mcp_reattempt
from kiro_crew.mcp_gateway import (
    gatewayd,
    gatewayd_fabric,
    http_front,
    http_front_carry,
    http_per_chat,
    http_rule,
    launch_approval,
    per_chat_copy,
    stub_link,
)
from kiro_crew.mcp_gateway.hashing import format_pool_label, hash_command, hash_effective_env
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.mcp_gateway.rewriter import env_sidecar_dir, env_sidecar_name, resolve_overlay_dir
from kiro_crew.testing.wait import finished

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

ENFORCE_LAUNCH_APPROVAL = True  # the question below is the real approval's

ME = os.getpid()
#: What the daemon says of a target it cannot run, and of a host with no room.
_COMPAT = {"class": "compat", "fallback": True, "reason": "no sandbox for a shared backend"}
_CAPACITY = {"class": "capacity", "retry_after_secs": 30, "reason": "spawn gate full"}


def _register(name: str, *_a: Any) -> dict[str, Any]:
    return {
        "type": "register",
        "server_name": name,
        "poolable": name != "private",
        "os_uid": 1000,
        "command_args_hash": "cmd-hash",
        "effective_env_hash": "env-hash",
        "work_dir": "/w",
    }


class _Daemon:
    """gatewayd's stub handler, scripted: the backends that run, and how it refuses one."""

    def __init__(self) -> None:
        self.up: set[str] = set()
        #: The servers it has no target for, or what that question fails with.
        self.unknown: Any = frozenset()
        #: Why a server keeps its stub for itself (``per_chat_copy.keeps_its_stub``).
        self.declared: dict[str, str] = {}
        self.refuses: dict[str, dict[str, Any]] = {}
        #: The answer to ``initialize`` where a copy and the shared server give the same one.
        self.handshake: Optional[dict[str, Any]] = None
        self.opened: list[tuple[str, str]] = []
        self.probed: list[list[str]] = []

    def runs(self, register: dict[str, Any]) -> bool:
        return register["poolable"] and register["server_name"] in self.up

    async def can_start(self, registers: dict[str, dict[str, Any]]) -> frozenset[str]:
        self.probed.append(sorted(registers))
        if isinstance(self.unknown, Exception):
            raise self.unknown
        return frozenset(registers) - self.unknown

    async def serve(self, reader: Any, writer: Any, identity: Any) -> None:
        name = json.loads(await reader.readline())["server_name"]
        whose = "shared" if identity.per_chat is None else "copy"
        self.opened.append((name, whose))
        writer.write(b'{"type":"registered"}\n')
        assert json.loads(await reader.readline())["type"] == "ensure_backend"
        refusal = self.refuses.get(name) if whose == "shared" else None
        if refusal is not None:
            writer.write(json.dumps({"type": "rejected", **refusal}).encode() + b"\n")
            await writer.drain()
            return
        writer.write(b'{"type":"ready"}\n')
        await writer.drain()
        while line := await reader.readline():
            msg = json.loads(line)
            if "id" in msg and "method" in msg:
                said = self.handshake if msg["method"] == "initialize" else None
                reply = {"jsonrpc": "2.0", "id": msg["id"], "result": said or {"from": whose}}
                writer.write(json.dumps(reply).encode() + b"\n")
                await writer.drain()


@pytest_asyncio.fixture
async def daemon(monkeypatch, record_dir):  # noqa: F811 -- the fixture above
    """A front on a scripted daemon; no backend of a person's server runs yet."""
    scripted = _Daemon()
    monkeypatch.setattr(http_front, "_register_for", _register)
    monkeypatch.setattr(per_chat_copy, "reproducible", lambda _launch: True)
    monkeypatch.setattr(
        per_chat_copy, "keeps_its_stub", lambda r: scripted.declared.get(r["server_name"], "")
    )
    monkeypatch.setattr(
        http_front,
        "_per_chat_keys",
        lambda name, _register, launch: (f"copy-{name}", f"record-{name}", launch),
    )
    await _serve(scripted)
    yield scripted
    await http_front.stop()


async def _serve(scripted: _Daemon) -> None:
    await start_front(scripted.serve, backend_up=scripted.runs)
    http_front._STATE["retreated"] = lambda _register: False
    http_front._STATE["startable"] = scripted.can_start


def _frame(*servers: str, chat: int = 1, **more: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "servers": {name: [] for name in servers},
        "launch": dict(_LAUNCH_WIRE),
        "rule": http_rule.NOT_IN_FORCE,
        **more,
    }
    return grant_frame(f"{chat}" * 64, f"stub-{chat}", f"dashboard:c{chat}", **fields)


async def _granted(frame: dict[str, Any]) -> dict[str, Any]:
    prepared = await http_front.prepare_per_chat(frame, ME, ME)
    return http_front.apply_grant(frame, ME, ME, prepared)


def _grant(chat: int = 1) -> Any:
    return http_front._GRANTS[http_front.token_digest(f"{chat}" * 64)]


async def _post(server: str, chat: int = 1, **session: str) -> tuple[int, Any]:
    """An ``initialize`` of *server*, or with a *session* a call on it: its id, and a method."""
    url = f"http://127.0.0.1:{http_front.http_port()}/mcp/{server}"
    headers = {"Authorization": "Bearer " + f"{chat}" * 64}
    if session:
        headers.update({"Mcp-Session-Id": session["sid"], "MCP-Protocol-Version": "2025-06-18"})
    method = session.get("method", "initialize")
    msg = {"jsonrpc": "2.0", "id": 7, "method": method, "params": {}}
    async with aiohttp.ClientSession() as http:
        async with http.post(url, json=msg, headers=headers) as resp:
            return resp.status, await rpc_answer(resp) if resp.status == 200 else None


async def _asked(server: str, chat: int = 1, **session: str) -> tuple[int, Any]:
    return await finished(_post(server, chat, **session), "the front's answer")


@pytest.mark.asyncio
async def test_the_first_chats_get_a_server_nobody_started_and_their_grants_start_none(daemon):
    """Two chats at once too: neither runs a stub, and neither waits for the other's start."""
    both = [_granted(_frame("kirocrew-core", "files", chat=chat)) for chat in (1, 2)]
    for answer in await finished(asyncio.gather(*both), "two grants"):
        assert answer["served"] == ["files", "kirocrew-core"] and answer["per_chat"] == []
    # An open for it would hold a place at the spawn gate for a handshake that may not come.
    assert set(_grant().ahead) == {"kirocrew-core"}
    assert daemon.probed == [["files"]] * 2  # Kiro Crew's own are served whatever it says
    assert await _asked("files") == (200, {"jsonrpc": "2.0", "id": 7, "result": {"from": "shared"}})
    assert [name for name, _ in daemon.opened].count("files") == 1


@pytest.mark.asyncio
async def test_a_backend_that_runs_is_still_opened_ahead(daemon):
    daemon.up.add("files")
    await _granted(_frame("files", "slow"))
    assert set(_grant().ahead) == {"files"} and daemon.probed == [["slow"]]


@pytest.mark.asyncio
async def test_a_grant_asks_once_for_all_its_servers_and_each_gets_its_own_answer(daemon):
    daemon.unknown = {"gone"}
    assert (await _granted(_frame("files", "gone", "slow")))["served"] == ["files", "slow"]
    daemon.up.update(("files", "gone", "slow"))
    await _granted(_frame("files", "gone", "slow", chat=2))
    assert daemon.probed == [["files", "gone", "slow"]]  # with none down there is no question


@pytest.mark.asyncio
async def test_a_grant_with_a_launch_nobody_can_read_is_refused_whole(daemon, monkeypatch):
    def built(name: str, *_a: Any) -> dict[str, Any]:
        if name == "broken":
            raise SystemExit(2)  # the stub's parser, on a flag it does not know
        return _register(name)

    monkeypatch.setattr(http_front, "_register_for", built)
    answer = await _granted(_frame("broken", "files"))
    assert answer == {"type": "http-refused", "reason": "unusable launch: broken"}


@pytest.mark.asyncio
async def test_it_starts_only_once_the_sessions_rule_is_named(daemon, monkeypatch):
    waits = asyncio.Event()
    real = http_rule.held_back

    async def held_back(grant: Any, server: str) -> Optional[str]:
        if server == "files":
            waits.set()
        return await real(grant, server)

    monkeypatch.setattr(http_rule, "held_back", held_back)
    await _granted(_frame("files", rule=None))
    asked = asyncio.ensure_future(_post("files"))
    await finished(waits.wait(), "the request to reach the gate")
    assert daemon.opened == []
    rule = {"stub_session_token": "stub-1", "rule": http_rule.NOT_IN_FORCE}
    assert http_rule.apply_rule(rule, ME, ME)["grants"] == 1
    status, body = await finished(asked, "the handshake")
    assert status == 200 and body["result"] == {"from": "shared"}
    assert daemon.opened == [("files", "shared")]


@pytest.mark.parametrize(
    "case",
    [
        "unknown target",
        "probe fails",
        "no probe",
        "no launch",
        "no copy",
        "opted out",
        "private",
        "crew name",
    ],
)
@pytest.mark.asyncio
async def test_a_server_only_its_stub_can_stand_for_keeps_it(daemon, monkeypatch, case):
    """Each would lose what its stub does when the shared start is refused, or has none."""
    frame, name = _frame("files"), "files"
    if case == "unknown target":
        daemon.unknown = {"files"}
    elif case == "probe fails":
        daemon.unknown = OSError("unreadable")
    elif case == "no probe":
        http_front._STATE["startable"] = None
    elif case == "no launch":
        del frame["launch"]
    elif case == "no copy":
        monkeypatch.setattr(per_chat_copy, "reproducible", lambda _launch: False)
    elif case == "opted out":
        daemon.declared["files"] = "opted out"
    elif case == "private":  # a backend of each connection's own, with a vault secret
        name = "private"
        frame, daemon.declared[name] = _frame(name), per_chat_copy.VAULT
    else:
        name = "kirocrew-debug"  # another server under it: the engine's to start or refuse
        frame = _frame(name)
        http_front._STATE["attested"] = _never
    assert (await _granted(frame))["served"] == []
    daemon.up.add(name)
    up = (await _granted(dict(frame, token="9" * 64)))["served"]
    assert up == ([] if name != "files" else ["files"])


async def _never(_register: dict[str, Any]) -> bool:
    return False


@pytest.mark.asyncio
async def test_a_server_with_a_vault_secret_is_served(daemon):
    """Only the daemon resolves the secret, so its stub has no way of its own either."""
    daemon.declared["files"] = per_chat_copy.VAULT
    assert (await _granted(_frame("files")))["served"] == ["files"]


@pytest.mark.asyncio
async def test_chats_whose_rule_sent_the_servers_back_cost_one_chat_that(daemon):
    """Where the organization's rule hands each chat's servers back, one learns it; the next
    chats keep their stubs, and get the front again once a chat's rule says it serves."""
    assert (await _granted(_frame("files", rule=None)))["served"] == ["files"]

    def named(rule: str, chat: int = 1) -> None:
        frame = {"stub_session_token": f"stub-{chat}", "rule": rule}
        assert http_rule.apply_rule(frame, ME, ME)["grants"] == 1

    named(http_rule.HAND_BACK)
    second = _frame("kirocrew-core", "files", chat=2, rule=None)
    assert (await _granted(second))["served"] == ["kirocrew-core"]
    named(http_rule.PENDING, chat=2)  # no verdict yet: nothing learned
    assert (await _granted(_frame("files", chat=3, rule=None)))["served"] == []
    named(http_rule.NOT_IN_FORCE, chat=2)
    assert (await _granted(_frame("files", chat=4)))["served"] == ["files"]


@pytest.mark.asyncio
async def test_a_target_the_daemon_cannot_run_gets_the_chats_own_copy(daemon):
    daemon.refuses["files"] = _COMPAT
    await _granted(_frame("files"))
    grant, digest = _grant(), http_front.token_digest("1" * 64)
    assert (await _asked("files"))[1]["result"] == {"from": "copy"}
    assert daemon.opened == [("files", "shared"), ("files", "copy")]
    assert grant.per_chat["files"][:2] == ("copy-files", "record-files")
    assert http_per_chat._HOLDERS == {"copy-files": {digest}}
    # The chat's for good: the daemon is not asked for a shared one again.
    assert (await _asked("files"))[1]["result"] == {"from": "copy"}
    assert daemon.opened.count(("files", "shared")) == 1
    copy = http_per_chat._COPIES["copy-files"]
    http_front.apply_revoke({"stub_session_token": "stub-1"}, ME, ME)
    assert copy.closed and http_per_chat._HOLDERS == {}


@pytest.mark.asyncio
async def test_a_backend_that_ran_at_the_grant_and_is_refused_later_has_the_same_way_out(daemon):
    daemon.up.add("files")
    daemon.refuses["files"] = _COMPAT
    await _granted(_frame("files"))
    assert (await _asked("files"))[1]["result"] == {"from": "copy"}


async def _stub_says(monkeypatch, frame: dict[str, Any], label: str) -> dict[str, Any]:
    """What a stub the daemon refused with *frame* answers the engine's ``initialize``."""
    lines = [json.dumps({"jsonrpc": "2.0", "id": 7, "method": "initialize"}).encode(), b""]
    said: list[bytes] = []

    async def next_line() -> bytes:
        return lines.pop(0)

    monkeypatch.setattr(stub_link, "_write_stdout_line", said.append)
    await stub_link._serve_capacity_refusal(
        SimpleNamespace(next_line=next_line),  # type: ignore[arg-type]
        asyncio.Event(),
        reason=frame["reason"],
        retry_after_secs=frame["retry_after_secs"],
        pool_label=label,
    )
    return json.loads(said[0])


@pytest.mark.asyncio
async def test_a_full_host_is_told_as_the_stub_tells_it_and_gets_no_copy(daemon, monkeypatch):
    daemon.refuses["files"] = _CAPACITY
    await _granted(_frame("files"))
    status, body = await _asked("files")
    assert status == 200
    assert body == await _stub_says(monkeypatch, _CAPACITY, format_pool_label(_register("files")))
    assert mcp_reattempt._SHORTAGE.search(body["error"]["message"])
    assert daemon.opened == [("files", "shared")]
    assert _grant().per_chat == {} and http_per_chat._COPIES == {}
    # The engine's next try is asked of the daemon again.
    daemon.refuses.clear()
    assert (await _asked("files"))[1]["result"] == {"from": "shared"}


@pytest.mark.parametrize(
    "server, refusal",
    [
        ("files", {"reason": "the server exited at once"}),
        ("kirocrew-core", _CAPACITY),
        ("kirocrew-core", _COMPAT),
    ],
    ids=["broken server", "crew server on a full host", "crew server"],
)
@pytest.mark.asyncio
async def test_any_other_refusal_is_a_503_the_engine_may_try_again(daemon, server, refusal):
    daemon.refuses[server] = refusal
    await _granted(_frame(server))
    assert await _asked(server) == (503, None)
    assert http_per_chat._COPIES == {} and _grant().per_chat == {}


@pytest.mark.parametrize(
    "case", ["no launch", "a launch it cannot copy", "a secret in the engine's env"]
)
@pytest.mark.asyncio
async def test_a_refused_server_gets_no_copy_this_daemon_could_not_start(daemon, monkeypatch, case):
    """Its backend ran at the grant, so the grant serves it with no copy to fall back on."""
    daemon.up.add("files")
    daemon.refuses["files"] = _COMPAT
    frame = _frame("files")
    if case == "no launch":
        del frame["launch"]
    elif case == "a launch it cannot copy":
        monkeypatch.setattr(per_chat_copy, "reproducible", lambda _launch: False)
    else:
        frame["launch"]["env"] = {"TOKEN": "secret://vault/token"}
    assert (await _granted(frame))["served"] == ["files"]
    assert await _asked("files") == (503, None)
    assert http_per_chat._COPIES == {} and _grant().per_chat == {}


@pytest.mark.parametrize("regrant", [False, True], ids=["a first grant", "a re-grant"])
@pytest.mark.parametrize("why", [per_chat_copy.VAULT, "opted out"])
@pytest.mark.asyncio
async def test_a_refused_server_whose_env_rules_a_copy_out_is_asked_for_again(daemon, why, regrant):
    """No copy may stand in for it, whichever grant serves it: one stands in as long as the
    grant lives, and the daemon starts none that names a vault secret."""
    daemon.up.add("files")
    daemon.declared["files"], daemon.refuses["files"] = why, _COMPAT
    await _granted(_frame("files", regrant=regrant))
    assert [await _asked("files") for _ in range(2)] == [(503, None)] * 2
    assert daemon.opened == [("files", "shared")] * (2 if regrant else 3)  # one opened ahead
    assert _grant().per_chat == {} and http_per_chat._HOLDERS == {}
    daemon.refuses.clear()
    assert (await _asked("files"))[1]["result"] == {"from": "shared"}


@pytest.mark.parametrize("refusal", [_COMPAT, _CAPACITY], ids=["compat", "capacity"])
@pytest.mark.asyncio
async def test_a_chat_that_ended_while_its_server_was_refused_gets_no_copy(
    daemon, monkeypatch, refusal
):
    async def refused_at_its_end(session: Any, _serve: Any) -> None:
        http_front.apply_revoke({"stub_session_token": "stub-1"}, ME, ME)
        raise http_front.NoBackend(session.server, refusal)

    await _granted(_frame("files"))
    monkeypatch.setattr(http_front._VirtualSession, "open", refused_at_its_end)
    assert await _asked("files") == (401, None)
    assert http_per_chat._COPIES == {} and http_per_chat._HOLDERS == {}


@pytest.mark.asyncio
async def test_a_chat_that_ends_while_its_servers_env_is_read_gets_no_copy(daemon, monkeypatch):
    daemon.refuses["files"] = _COMPAT
    await _granted(_frame("files"))
    loop = asyncio.get_running_loop()

    async def end() -> None:
        http_front.apply_revoke({"stub_session_token": "stub-1"}, ME, ME)

    def read(_register: dict[str, Any]) -> str:  # in a worker thread, the loop free meanwhile
        asyncio.run_coroutine_threadsafe(end(), loop).result(timeout=10)
        return ""

    monkeypatch.setattr(per_chat_copy, "keeps_its_stub", read)
    assert await _asked("files") == (401, None)
    assert http_per_chat._COPIES == {} and http_per_chat._HOLDERS == {}


@pytest.mark.asyncio
async def test_a_rebuilt_session_is_never_answered_by_another_server(daemon):
    """Its id names a session of the shared server: refused, it is unknown, and the engine
    opens the server again."""
    daemon.refuses["files"] = _COMPAT
    await _granted(_frame("files", regrant=True))
    assert await http_front._open_virtual(_grant(), "files", "old-session") is None
    assert http_per_chat._COPIES == {} and _grant().per_chat == {}
    assert (await _asked("files"))[1]["result"] == {"from": "copy"}


@pytest.mark.parametrize(
    "method, per_chat_names, goes_on_with",
    [
        ("tools/call", [], None),
        ("tools/list", [], {"from": "shared"}),
        ("tools/call", ["files"], {"from": "copy"}),
    ],
    ids=["it had state", "it had none", "a per-chat server's"],
)
@pytest.mark.asyncio
async def test_the_state_of_an_own_copy_is_not_taken_for_the_shared_servers(
    daemon, method, per_chat_names, goes_on_with
):
    """The next daemon can start the shared server. A session whose state ended with the
    copy is unknown there, so its engine opens the server again. One with nothing to lose
    goes on, and so does one the next daemon serves from a copy, which tells its chat."""
    daemon.refuses["files"], daemon.handshake = _COMPAT, {"capabilities": {}}
    await _granted(_frame("files"))
    await _asked("files")
    (sid,) = _grant().sessions
    assert (await _asked("files", sid=sid, method=method))[1]["result"] == {"from": "copy"}
    kept = http_front_carry.answer(http_front._GRANTS.values(), None)
    await http_front.stop()
    daemon.refuses.clear()
    await _serve(daemon)
    more = {"regrant": True, "init_params": {}, "per_chat_names": per_chat_names}
    sessions = {http_front_carry.SESSIONS_FIELD: kept[http_front_carry.SESSIONS_FIELD]["stub-1"]}
    await _granted(_frame("files", **more, **sessions))
    status, body = await _asked("files", sid=sid, method="tools/list")
    assert status == (404 if goes_on_with is None else 200)
    assert goes_on_with is None or body["result"] == goes_on_with


#: What each agent that declares a server gives it as env.
_ENVS: dict[str, list[dict[str, str]]] = {
    "plain": [{"A": "1"}],
    "no env": [{}],
    "one token": [{"B": "1", "OAUTH_TOKEN": "x"}],
    "a token of its identity": [{"H": "1", "OAUTH_ACCOUNT": "me", "OAUTH_TOKEN": "x"}],
    "two tokens": [{"C": "1", "OAUTH_TOKEN": "x"}, {"C": "1", "OAUTH_TOKEN": "y"}],
    "another has its env": [{"D": "1", "OAUTH_TOKEN": "x"}],
    "the other": [{"D": "1"}],
    "not approved": [{"E": "1"}],
    "no target": [{"F": "1"}],
    "edited": [{"G": "1"}],
}


def _declared(monkeypatch: Any, home: Path) -> tuple[Path, dict[str, dict[str, Any]]]:
    """The servers above as the rewriter leaves them: their env files, one chat's registers."""
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    kept = frozenset({"OAUTH_ACCOUNT"})  # the operator's ``pool_identity_env``
    monkeypatch.setattr(gatewayd, "pool_identity_env_keys", lambda: kept)
    folder = env_sidecar_dir(resolve_overlay_dir())
    folder.mkdir(parents=True)
    launches: dict[str, list[launch_approval.ResolvedLaunch]] = {}
    registers: dict[str, dict[str, Any]] = {"malformed": {"server_name": "malformed"}}
    for server, envs in _ENVS.items():
        name = server.replace(" ", "-")
        for n, env in enumerate(envs):
            (folder / env_sidecar_name(f"agent-{n}", name)).write_text(json.dumps(env), "utf-8")
        if server != "no target":
            stem = launch_approval.target_stem(name)
            monkeypatch.setenv(f"KIROCREW_MCP_TARGET_{stem}", f"/bin/x {name}")
        if server != "not approved":
            launches[name] = [
                launch_approval.ResolvedLaunch(
                    launch_approval.launch_fingerprint("/bin/x", [name], env),
                    "/bin/x",
                    (name,),
                    frozenset({launch_approval.env_fingerprint(env)}),
                )
                for env in envs
            ]
        launched = [name, "--before"] if server == "edited" else [name]
        registers[server] = {
            **_register(name),
            "binary_version": "1",
            "command_args_hash": hash_command("/bin/x", launched),
            "effective_env_hash": hash_effective_env(envs[0], identity_keys=kept),
        }
    launch_approval.approve(launches)
    return folder, registers


def _resolves(register: dict[str, Any]) -> bool:
    try:
        return gatewayd.env_target_resolver(PoolKey.from_register(register)) is not None
    except (ValueError, gatewayd._TargetUnknown):
        return False


def test_a_grants_servers_are_judged_on_one_read_of_the_env_files(monkeypatch, tmp_path):
    """Each gets the resolver's own answer, approval and all. Asked for one server, the
    resolver reads every agent's env files, so a chat with many would wait on them."""
    folder, registers = _declared(monkeypatch, tmp_path)
    real, read = Path.read_text, []

    def read_text(path: Path, *args: Any, **kwargs: Any) -> str:
        if path.parent == folder:
            read.append(path)
        return real(path, *args, **kwargs)

    with monkeypatch.context() as counted:
        counted.setattr(Path, "read_text", read_text)
        found = gatewayd_fabric._with_a_target(gatewayd.env_target_resolver, registers)
    assert sorted(read) == sorted(folder.iterdir())
    assert found == {name for name, register in registers.items() if _resolves(register)}
    assert found == {"plain", "no env", "one token", "a token of its identity", "the other"}
    # A start reads them again: what it runs is judged as the files are then.
    (folder / env_sidecar_name("agent-0", "one-token")).unlink()
    assert not _resolves(registers["one token"])


@pytest.mark.parametrize("target", [("/bin/files", [], {}, "/w"), None, OSError("unreadable")])
@pytest.mark.asyncio
async def test_the_daemon_can_start_what_its_resolver_finds(monkeypatch, tmp_path, target):
    probes: list[Any] = []
    asked_on: list[int] = []

    async def started(*args: Any) -> int:
        probes.extend(args[2:])
        return 1

    def resolver(_key: Any) -> Any:
        asked_on.append(threading.get_ident())
        if isinstance(target, Exception):
            raise target
        return target

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(PoolKey, "from_register", lambda r: SimpleNamespace(**r))
    monkeypatch.setattr(http_front, "start", started)
    monkeypatch.setattr(gatewayd_fabric.http_listener, "adopt_handed", lambda _fd: object())
    monkeypatch.setattr(gatewayd_fabric.backend_record, "set_target", lambda *_a: None)
    log = gatewayd_fabric.logging.getLogger("t")
    await gatewayd_fabric.start_front(None, 3, "/sock", SimpleNamespace(), log, resolver)
    found = await probes[-1]({"files": _register("files")})
    assert found == ({"files"} if isinstance(target, tuple) else set())
    assert len(asked_on) == 1 and asked_on[0] != threading.get_ident()  # off the event loop
