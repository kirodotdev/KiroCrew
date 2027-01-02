"""A Crew server reached through the registry loopback site still calls as its session.

The site starts the session's stub as a child of the gateway, not of the engine, so
gatewayd does not place it under the runtime the session's claim named and refuses its
session token. This drives a REAL stub through a real gatewayd and reads back the caller
the backend was handed, the way ``test_mcp_gateway_pool_integ.py`` tells two sessions
apart.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest
from fake_pool_mcp_server import recorded
from test_mcp_gateway_pool_integ import _FAKE_SERVER, _REPLY_TIMEOUT

from kiro_crew import code_fingerprint as cf
from kiro_crew import kas_registry_loopback as reg
from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import transport
from kiro_crew.mcp_gateway.hashing import STUB_FLAGS_FLAG, encode_target_args
from kiro_crew.sandbox_rewrap import SandboxCommand
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

_SESSION = "dashboard:chat-governed"
_CHANNEL = "C-thread"


def _held(pid: int) -> list[tuple[str, str]]:
    """The caller gatewayd holds for each stub connection of process *pid*."""
    return sorted((c.caller.session_key, c.caller.channel_id) for c in gw._CONN_INDEX.get(pid, ()))


# One worker with the site's other live-process tests (test_kas_registry_loopback.py).
pytestmark = pytest.mark.xdist_group(name="kas_registry_loopback_live")


@pytest.fixture(autouse=True)
def _no_git_fingerprint(_floor_monkeypatch):
    """``run_gatewayd`` warms ``code_fingerprint()`` without a git spawn on this checkout."""
    _floor_monkeypatch.setattr(cf, "trusted_git_bin", lambda: None)
    cf.code_fingerprint.cache_clear()
    yield
    cf.code_fingerprint.cache_clear()


def _stub_element(sock: Path, work_dir: Path, home: Path, token: str) -> dict:
    """Crew's stub launch for one control-plane server, as the session array carries it."""
    # fmt: off
    flags = encode_target_args([
        "--server", "fake",
        "--agent", "probe",
        "--target-command", sys.executable,
        "--target-args", str(_FAKE_SERVER),
        "--work-dir", str(work_dir),
        "--socket", str(sock),
        "--sandbox-mode", "off",
        "--approval-mode", "auto",
        "--poolable",
    ])
    # fmt: on
    return {
        "name": "kirocrew-core",
        "type": "stdio",
        "command": sys.executable,
        # The rewriter's shape: every stub flag inside one encoded envelope.
        "args": ["-m", "kiro_crew.mcp_gateway.stub", f"{STUB_FLAGS_FLAG}={flags}"],
        "env": [
            {"name": claim_mod.STUB_SESSION_TOKEN_ENV, "value": token},
            {"name": "KIROCREW_HOME", "value": str(home)},
        ],
    }


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="live /proc peer lookup")
@pytest.mark.asyncio
async def test_a_relayed_server_calls_as_its_session(
    tmp_path: Path, short_sock_dir, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aiohttp import ClientSession
    from aiohttp.test_utils import TestServer

    from kiro_crew.dashboard import registry_loopback_site as site

    sock = short_sock_dir / "gw.sock"
    work_dir = tmp_path / "ws"
    work_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    launch_log = tmp_path / "launches.txt"
    caller_log = tmp_path / "callers.txt"

    def _resolver(_key: object) -> tuple[str, list[str], dict[str, str], str]:
        argv = [str(_FAKE_SERVER), str(launch_log), str(caller_log)]
        return (sys.executable, argv, {}, str(work_dir))

    # The stub must name its session through the token alone.
    monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
    monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)
    token = claim_mod.mint_stub_session_token()
    keys = {token: _SESSION}
    monkeypatch.setattr(site, "verify_session_token", lambda t: keys.get(t, ""))

    stop = asyncio.Event()
    daemon = asyncio.create_task(
        gw.run_gatewayd(
            socket_path=sock,
            max_backends=8,
            idle_timeout_secs=FALLBACK_TIMEOUT_SECS,
            stop_event=stop,
            target_resolver=_resolver,
            prewarm_count=0,
        )
    )
    # The session's runtime, as its claim names it: a process the stub is NOT under.
    runtime = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import sys; sys.stdin.read()", stdin=asyncio.subprocess.PIPE
    )
    server = TestServer(site.build_app(), host="127.0.0.1")
    try:
        await async_wait_until(
            lambda: transport.endpoint_exists(sock),
            off_loop=True,
            describe=lambda: "gatewayd never bound its endpoint",
        )
        await claim_mod.send_claim(str(sock), runtime.pid, _SESSION, None, token)
        # This process plays the engine: it holds the socket the site looks up.
        element = _stub_element(sock, work_dir, home, token)
        marked = reg.mark_control_plane_pointers([element])
        assert (
            reg.register(os.getpid(), marked, "", channel_id=_CHANNEL, sandbox=SandboxCommand())
            == 1
        )

        await server.start_server()
        url = f"http://127.0.0.1:{server.port}/mcp/kirocrew-core"
        init = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "loopback-identity", "version": "0.0.0"},
            },
        }
        call = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "noop", "arguments": {}},
        }
        async with ClientSession() as http:
            async with http.post(url, json=init) as resp:
                assert resp.status == 200, await resp.text()
                sid = resp.headers[site.SESSION_HEADER]
                assert '"result"' in await resp.text()
            async with http.post(url, json=call, headers={site.SESSION_HEADER: sid}) as resp:
                assert resp.status == 200 and '"result"' in await resp.text()
            # The channel too, from the first claim on: gatewayd keeps the caller a
            # session key was first claimed with, and cron's thread inheritance reads it.
            child_pid = site._BRIDGES[sid].proc.pid
            assert _held(child_pid) == [(_SESSION, _CHANNEL)]

            # A re-key hands the session to another chat: key and channel move together.
            keys[token] = "dashboard:chat-next"
            reg.name_channel(token, "C-next")
            async with http.post(
                url, json={**call, "id": 3}, headers={site.SESSION_HEADER: sid}
            ) as resp:
                assert resp.status == 200 and '"result"' in await resp.text()
            assert _held(child_pid) == [("dashboard:chat-next", "C-next")]

        assert recorded(caller_log) == [_SESSION, "dashboard:chat-next"], (
            "the backend was not handed the session: an empty string means gatewayd "
            "refused the relayed stub's token and no claim named the stub itself"
        )
    finally:
        for key in list(site._BRIDGES):
            await site._drop(key)
        await server.close()
        assert runtime.stdin is not None
        runtime.stdin.close()
        await asyncio.wait_for(runtime.wait(), _REPLY_TIMEOUT)
        stop.set()
        await asyncio.wait_for(daemon, _REPLY_TIMEOUT)
