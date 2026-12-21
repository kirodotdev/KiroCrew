"""A third-party server reached through the HTTP front is scoped to the chat's folder.

gatewayd scopes a third-party call's relative folder arguments to the caller's folder
(``folder_scope``), and learns that folder from a session's claim. A session on the
HTTP front is served from its grant, so when its claim is not applied (a first-start
claim that timed out, a restart replay cut short) its calls would run with no folder.
The grant frame carries the folder too: a first grant records it like a claim, and a
replayed re-grant only when the session has none yet, so it never replaces a newer claim's.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import hold, release, start_front

from kiro_crew.acp import child_spawn_record, fabric_runtime_session_setup, runtime_session_setup
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import (
    folder_scope,
    folder_scope_fabric,
    http_front,
    http_listener,
    http_rule,
    http_session,
)
from kiro_crew.mcp_gateway import manager as manager_mod

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

ME = os.getpid()
#: Spelled as the manager reads its socket path (``str(Path)``), so the held listener's
#: key is the one the restart looks up on every host.
SOCK = str(Path("/sock-grant-folder"))
OLD_DAEMON = 2_000_001
KEY = "dashboard:chat-a"
STUB = "stub-a"
#: The third-party tool every test calls: ``repo_path`` is a folder argument.
SCOPE = folder_scope.ToolScope(confinable=True, fill=("repo_path",))
GIT = {
    "name": "git",
    "command": "/usr/bin/python3",
    "args": ["-m", http_session.STUB_MODULE, "--server", "git"],
}


async def _daemon(reader, writer, identity) -> None:
    """The stub handler's answers; a call answers with its arguments as gatewayd scopes them."""
    json.loads(await reader.readline())
    writer.write(b'{"type":"registered"}\n')
    json.loads(await reader.readline())
    writer.write(b'{"type":"ready"}\n')
    await writer.drain()
    while line := await reader.readline():
        msg = json.loads(line)
        if "id" not in msg or "method" not in msg:
            continue
        result: Any = {}
        if msg["method"] == "tools/call":
            folder = folder_scope.session_folder(identity.caller.session_key)
            args = msg["params"].get("arguments")
            result = folder_scope.scope_arguments(args, SCOPE, folder, folder_user=False)
        writer.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}).encode())
        writer.write(b"\n")
        await writer.drain()


@pytest_asyncio.fixture
async def front(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """A front on *SOCK*, and the gateway's grant sent straight to its ``apply_grant``."""
    hold(SOCK, daemon_pid=OLD_DAEMON)
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    port = await start_front(_daemon, SOCK, backend_up=lambda register: True)
    monkeypatch.setattr(http_session, "_GRANTED", {})
    monkeypatch.setattr(http_session, "_PASS_TOLD", {})

    async def _grant(_path: str, frame: dict[str, Any]) -> tuple:
        # No organization sandbox rule is in force for the chat (``http_rule``): in a
        # gateway the verdict follows once the session's start succeeds.
        answer = http_front.apply_grant(dict(frame, rule=http_rule.NOT_IN_FORCE), ME, ME)
        assert answer["type"] == "http-granted", answer
        return port, http_listener.serving_daemon(SOCK), answer["served"], answer["per_chat"]

    monkeypatch.setattr(http_session, "_grant", _grant)
    folder = tmp_path / "chat-a"
    folder.mkdir()
    try:
        yield port, str(folder)
    finally:
        await http_front.stop()
        http_front._GRANTS.clear()
        release()


async def _call(port: int, element: dict[str, Any]) -> Any:
    """One ``tools/call`` of git's tool through the front with *element*'s token."""
    assert element["type"] == "http", element
    url = f"http://127.0.0.1:{port}/mcp/git"
    auth = {h["name"]: h["value"] for h in element["headers"]}
    async with aiohttp.ClientSession() as http:
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        async with http.post(url, json=init, headers=auth) as resp:
            assert resp.status == 200
            auth["Mcp-Session-Id"] = resp.headers["Mcp-Session-Id"]
        call = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "git_status", "arguments": {"repo_path": "."}},
        }
        async with http.post(url, json=call, headers=auth) as resp:
            return (await resp.json())["result"]


@pytest.mark.asyncio
async def test_a_grant_with_no_claim_scopes_a_third_party_call_to_the_chats_folder(front):
    port, folder = front
    [element] = await http_session.serve_over_http(SOCK, ME, KEY, STUB, [GIT], work_dir=folder)
    assert await _call(port, element) == {"repo_path": folder}
    assert folder_scope_fabric._RUNTIMES[KEY][0] == ME, "keyed to the grant's runtime"


@pytest.mark.asyncio
async def test_after_a_restart_whose_claims_replay_stopped_the_regrant_scopes_the_call(
    front, monkeypatch: pytest.MonkeyPatch
):
    port, folder = front
    [element] = await http_session.serve_over_http(SOCK, ME, KEY, STUB, [GIT], work_dir=folder)
    # A built claim carries a start token; without one replay drops it unsent.
    claim = {
        "pid": ME,
        "pid_start_id": "start-1",
        "caller": {"session_key": KEY},
        "work_dir": folder,
    }
    monkeypatch.setattr(claim_mod, "_SENT_CLAIMS", OrderedDict({STUB: claim}))
    monkeypatch.setattr(claim_mod, "_BOUND_AGENTS", {})

    async def _timed_out(_path: str, _frame: dict) -> bool:
        raise asyncio.TimeoutError

    async def _ask(_path: str, _frame: dict) -> dict:
        return {"type": "http-regrant-done"}

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _timed_out)
    monkeypatch.setattr(http_session, "_ask", _ask)
    # gatewayd restarted: the new daemon holds no grant and no folder.
    http_front._GRANTS.clear()
    folder_scope.forget_session_folders()
    http_listener._HELD[SOCK].daemon_pid = ME
    mgr = manager_mod.GatewayManager.__new__(manager_mod.GatewayManager)
    mgr._spec = SimpleNamespace(socket_path=Path(SOCK))

    async def _socket_is_up(_path: Path, _timeout: float) -> bool:
        return True

    monkeypatch.setattr(mgr, "_wait_for_socket", _socket_is_up)
    await mgr._replay_bindings_when_ready()

    assert http_session._GRANTED[STUB].daemon_pid == ME, "the re-grant landed"
    assert await _call(port, element) == {"repo_path": folder}


@pytest.mark.asyncio
async def test_a_first_start_whose_claim_timed_out_scopes_the_call(
    front, monkeypatch: pytest.MonkeyPatch
):
    from kiro_crew.acp import runtime as acp_runtime

    port, folder = front

    async def _claim_timed_out(*_a: Any, **_k: Any) -> bool:
        return False  # ``send_claim``'s answer when the daemon did not answer in time

    async def _bound(*_a: Any, **_k: Any) -> bool:
        return True

    monkeypatch.setattr(acp_runtime, "send_claim", _claim_timed_out)
    monkeypatch.setattr(runtime_session_setup, "send_agent_binding", _bound)
    monkeypatch.setattr(acp_runtime, "publish_session_token", lambda *a: None)
    monkeypatch.setattr(fabric_runtime_session_setup.http_listener, "SUPPORTED", True)
    rt: Any = SimpleNamespace(acp_backend=ACP_BACKEND_KAS, _mcp_gateway_socket=SOCK, pid=ME)
    setattr(rt, child_spawn_record.HOST_ATTR, None)

    entries, _token = await runtime_session_setup._own_stub_session(rt, [GIT], KEY, folder)

    assert await _call(port, entries[0]) == {"repo_path": folder}


def _frame(work_dir: Any) -> dict[str, Any]:
    return {
        "type": "http_grant",
        "token": "g" * 64,
        "pid": ME,
        "pid_start_id": None,
        "stub_session_token": STUB,
        "caller": {"session_key": KEY},
        "servers": {"kirocrew-core": []},
        "work_dir": work_dir,
    }


@pytest.mark.asyncio
async def test_a_regrant_never_replaces_a_claims_folder_and_keeps_only_an_absolute_one(
    front, monkeypatch: pytest.MonkeyPatch
):
    _port, folder = front
    assert http_front.apply_grant(_frame("relative/dir"), ME, ME)["type"] == "http-granted"
    assert folder_scope.session_folder(KEY) == ""
    http_front._GRANTS.clear()
    folder_scope.record_session_folder(KEY, folder)  # the claim's
    regrant = dict(_frame("/elsewhere"), regrant=True)
    assert http_front.apply_grant(regrant, ME, ME)["type"] == "http-granted"
    assert folder_scope.session_folder(KEY) == folder
    http_front._GRANTS.clear()
    folder_scope.forget_session_folders()
    assert http_front.apply_grant(_frame(folder), 4242, ME)["type"] == "http-refused"
    assert folder_scope.session_folder(KEY) == "", "only the owner's grant names a folder"


@pytest.mark.asyncio
async def test_a_first_grant_replaces_an_earlier_lifes_folder_when_the_claim_was_not_applied(
    front, tmp_path: Path
):
    """The same session key held folder A (a revived chat, a changed project); its new
    start's claim did not land, and the first grant carries B: calls are scoped to B."""
    port, folder_b = front
    folder_scope.record_session_folder(KEY, str(tmp_path), pid=ME)  # an earlier life's
    [element] = await http_session.serve_over_http(SOCK, ME, KEY, STUB, [GIT], work_dir=folder_b)
    assert await _call(port, element) == {"repo_path": folder_b}


@pytest.mark.asyncio
async def test_a_replayed_regrant_never_replaces_a_newer_claims_folder(front, tmp_path: Path):
    _port, folder = front
    folder_scope.record_session_folder(KEY, folder, pid=ME)  # the claim's, newer
    old = dict(_frame(str(tmp_path)), regrant=True)  # the replayed frame names the old one
    assert http_front.apply_grant(old, ME, ME)["type"] == "http-granted"
    assert folder_scope.session_folder(KEY) == folder


def test_a_grant_records_its_runtimes_start_id_with_the_folder(front):
    """The pid-reuse guard holds for a grant-recorded folder too (``live_bound``)."""
    _port, folder = front
    frame = dict(_frame(folder), pid_start_id="start-1")
    assert http_front.apply_grant(frame, ME, ME)["type"] == "http-granted"
    assert folder_scope._FOLDERS[KEY] == folder
    assert folder_scope_fabric._RUNTIMES[KEY] == (ME, "start-1")
