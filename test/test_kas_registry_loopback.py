"""Crew's own MCP servers on a KAS session of an MCP-registry account.

Covers the pointer marking, the per-engine-process session table, the loopback
peer attestation (each platform's parser, and the live Linux lookup), and the
loopback site end to end against a stdio MCP child.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import struct
import sys
import textwrap

import pytest

from kiro_crew.acp import kas_registry_loopback as reg
from kiro_crew.acp import loopback_peer
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV


@pytest.fixture(autouse=True)
def _clean_table():
    reg._reset_for_tests()
    yield
    reg._reset_for_tests()


def _element(name: str = "kirocrew-core", token: str = "tok-a", **extra):
    return {
        "name": name,
        "command": sys.executable,
        "args": ["-c", "pass"],
        "env": [{"name": STUB_SESSION_TOKEN_ENV, "value": token}],
        "type": "stdio",
        **extra,
    }


# ── engine gate and marking ──


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.66.117-node22.23.4", True),
        ("0.66.117", True),
        ("0.66.135", True),
        ("0.66.62", False),
        ("", False),
        (None, False),
        ("garbage", False),
    ],
)
def test_engine_gate(version, expected):
    assert reg.engine_resolves_session_pointers(version) is expected


def test_marks_only_crew_stdio_elements_and_keeps_their_meta():
    pinned = _element(_meta={"kiro": {"versionNegotiation": "legacy", "timeout": 120000}})
    user = {"name": "github", "command": "npx", "args": [], "env": [], "type": "stdio"}
    remote = {"name": "kirocrew-core", "type": "http", "url": "https://x", "headers": []}
    out = reg.mark_control_plane_pointers([pinned, user, remote])
    assert out[0]["_meta"]["kiro"] == {
        "versionNegotiation": "legacy",
        "timeout": 120000,
        "type": "registry",
    }
    assert out[0]["command"] == pinned["command"] and out[0]["env"] == pinned["env"]
    assert out[1] is user and out[2] is remote
    assert "type" not in pinned["_meta"]["kiro"], "the input is not mutated"


# ── session table ──


def test_register_resolve_forget():
    marked = reg.mark_control_plane_pointers([_element(), _element("kirocrew-cron")])
    assert reg.register(os.getpid(), marked, "/work") == 2
    launch = reg.resolve(os.getpid(), "kirocrew-core")
    assert launch is not None and launch.token == "tok-a" and launch.cwd == "/work"
    assert (STUB_SESSION_TOKEN_ENV, "tok-a") in launch.env
    assert reg.resolve(os.getpid(), "kirocrew-guide") is None
    reg.forget("tok-a")
    assert reg.resolve(os.getpid(), "kirocrew-core") is None
    assert reg.candidate_pids() == frozenset()


def test_unmarked_or_tokenless_elements_are_not_recorded():
    assert reg.register(os.getpid(), [_element()], "/w") == 0
    tokenless = reg.mark_control_plane_pointers([_element(token="")])
    assert reg.register(os.getpid(), tokenless, "/w") == 0
    assert reg.register(None, reg.mark_control_plane_pointers([_element()]), "/w") == 0


def test_an_engine_process_with_two_sessions_is_refused():
    pid = os.getpid()
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="a")]), "/w")
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="b")]), "/w")
    assert reg.resolve(pid, "kirocrew-core") is None
    reg.forget("b")
    assert reg.resolve(pid, "kirocrew-core").token == "a"


@pytest.mark.skipif(os.name == "nt", reason="no signal-0 probe on Windows")
def test_a_dead_engine_pid_is_pruned():
    dead = 2**22 + 12345  # above the default pid_max, never a live process
    reg.register(dead, reg.mark_control_plane_pointers([_element()]), "/w")
    assert dead not in reg.candidate_pids()


def test_governed_flag_from_status_frame():
    reg.note_access_mode("nonRegistry")
    reg.note_access_mode(None)
    assert reg._GOVERNED.is_set() is False
    reg.note_access_mode("registry")
    assert reg.host_is_registry_governed() is True


def test_no_proxy_gets_loopback_once_in_both_spellings():
    env = {"NO_PROXY": "corp.example", "no_proxy": "localhost"}
    reg.with_loopback_no_proxy(env)
    assert env["NO_PROXY"] == env["no_proxy"] == "corp.example,localhost,127.0.0.1"


# ── peer attestation: parsers ──


def test_proc_net_tcp_parser_matches_the_client_end_only():
    text = textwrap.dedent("""\
          sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
           0: 0100007F:1566 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 111 1
           1: 0100007F:BE52 0100007F:1566 01 00000000:00000000 00:00000000 00000000  1000        0 222 1
           2: 0100007F:1566 0100007F:BE52 01 00000000:00000000 00:00000000 00000000  1000        0 333 1
           3: 0A000001:BE52 0100007F:1566 01 00000000:00000000 00:00000000 00000000  1000        0 444 1
        """)
    assert loopback_peer.inode_from_proc_net_tcp(text, 0x1566, 0xBE52) == "222"
    assert loopback_peer.inode_from_proc_net_tcp(text, 0x1566, 0x1234) is None


def test_lsof_parser_needs_the_exact_socket_name():
    out = "p100\nf5\nn127.0.0.1:5470->127.0.0.1:50000\np200\nf9\nn127.0.0.1:50001->127.0.0.1:5470\n"
    assert loopback_peer.pid_from_lsof(out, 5470, 50001) == 200
    assert loopback_peer.pid_from_lsof(out, 5470, 50000) is None  # that is the server end


def _row(state, laddr, lport, raddr, rport, pid):
    addr = lambda a: struct.unpack("<I", socket.inet_aton(a))[0]  # noqa: E731
    port = lambda p: socket.htons(p)  # noqa: E731
    return struct.pack("<6I", state, addr(laddr), port(lport), addr(raddr), port(rport), pid)


def test_windows_tcp_table_parser():
    rows = [
        _row(5, "127.0.0.1", 5470, "127.0.0.1", 50001, 4000),
        _row(5, "127.0.0.1", 50001, "127.0.0.1", 5470, 4242),
        _row(5, "10.0.0.1", 50002, "127.0.0.1", 5470, 9999),
    ]
    buf = struct.pack("<I", len(rows)) + b"".join(rows)
    assert loopback_peer.pid_from_tcp_table(buf, 5470, 50001) == 4242
    assert loopback_peer.pid_from_tcp_table(buf, 5470, 50002) is None


def test_no_candidates_answers_none():
    assert loopback_peer.peer_pid(1, 2, []) is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="live /proc lookup")
def test_live_linux_lookup_names_the_exact_owner():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    cli = socket.create_connection(srv.getsockname())
    conn, (_, peer_port) = srv.accept()
    try:
        port = srv.getsockname()[1]
        assert loopback_peer.peer_pid(port, peer_port, [os.getpid()]) == os.getpid()
        # A pid that does not hold the socket is never named.
        assert loopback_peer.peer_pid(port, peer_port, [os.getppid()]) is None
    finally:
        conn.close()
        cli.close()
        srv.close()


# ── the loopback site, end to end (Linux: the peer lookup is live) ──

_ECHO_SERVER = textwrap.dedent("""
    import json, os, sys
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        if msg.get("method") == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {},
                      "serverInfo": {"name": "echo", "version": "1"}}
        else:
            result = {"token": os.environ.get("KIROCREW_STUB_SESSION_TOKEN", "")}
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
    """)


def _sse_messages(body: str) -> list[dict]:
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="live /proc lookup")
@pytest.mark.asyncio
async def test_site_serves_the_attested_session_and_refuses_the_rest():
    from aiohttp import ClientSession
    from aiohttp.test_utils import TestServer

    from kiro_crew.dashboard import registry_loopback_site as site

    server = TestServer(site.build_app(), host="127.0.0.1")
    await server.start_server()
    url = f"http://127.0.0.1:{server.port}/mcp/kirocrew-core"
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    try:
        async with ClientSession() as http:
            # Nothing recorded for this process: refused.
            async with http.post(url, json=init) as resp:
                assert resp.status == 403

            element = _element(token="tok-live")
            element["args"] = ["-c", _ECHO_SERVER]
            reg.register(os.getpid(), reg.mark_control_plane_pointers([element]), os.getcwd())

            async with http.post(url, json=init) as resp:
                assert resp.status == 200
                sid = resp.headers[site.SESSION_HEADER]
                assert _sse_messages(await resp.text())[0]["result"]["serverInfo"]["name"] == "echo"

            call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {}}
            async with http.post(url, json=call, headers={site.SESSION_HEADER: sid}) as resp:
                assert _sse_messages(await resp.text())[0]["result"]["token"] == "tok-live"

            # A notification is accepted without a stream.
            note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            async with http.post(url, json=note, headers={site.SESSION_HEADER: sid}) as resp:
                assert resp.status == 202

            # A second session on the same engine process: every request refused,
            # the open MCP session's included.
            reg.register(os.getpid(), reg.mark_control_plane_pointers([_element(token="b")]), "/")
            async with http.post(url, json=init) as resp:
                assert resp.status == 403
            async with http.post(url, json=call, headers={site.SESSION_HEADER: sid}) as resp:
                assert resp.status == 403
            reg.forget("b")

            # The session is torn down: its MCP session is gone.
            reg.forget("tok-live")
            async with http.post(url, json=call, headers={site.SESSION_HEADER: sid}) as resp:
                assert resp.status in (403, 404)
    finally:
        for key in list(site._BRIDGES):
            await site._drop(key)
        await server.close()
        await asyncio.sleep(0)
