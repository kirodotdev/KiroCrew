"""Crew's own MCP servers on a KAS session of an MCP-registry account.

Covers the pointer marking, the per-engine-process session table, the loopback
peer attestation (each platform's parser, and the live Linux lookup), and the
loopback site end to end against a stdio MCP child.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import struct
import subprocess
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
    reg.name_session("a", "sess-a")
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="b")]), "/w")
    assert reg.resolve(pid, "kirocrew-core") is None
    reg.forget("b")
    assert reg.resolve(pid, "kirocrew-core").token == "a"


def test_a_reload_of_the_same_session_replaces_its_record():
    """``session/load`` after an MCP change mints a new token for the same chat."""
    pid = os.getpid()
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="a")]), "/w")
    reg.name_session("a", "sess-1")
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="b")]), "/w", "sess-1")
    assert reg.resolve(pid, "kirocrew-core").token == "b"
    assert not reg.token_live(pid, "a")
    # A load of ANOTHER session on the same engine is a second session.
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="c")]), "/w", "sess-2")
    assert reg.resolve(pid, "kirocrew-core") is None


def test_a_start_that_never_finished_does_not_count_as_a_session():
    """A failed ``session/new`` leaves a record with no session id; the retry replaces it."""
    pid = os.getpid()
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="a")]), "/w")
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="b")]), "/w")
    assert reg.resolve(pid, "kirocrew-core").token == "b"
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="c")]), "/w", "sess-9")
    assert reg.resolve(pid, "kirocrew-core").token == "c"


def test_a_dead_engine_pid_is_pruned():
    dead = 2**22 + 12345  # above the default pid_max, never a live process
    reg.register(dead, reg.mark_control_plane_pointers([_element()]), "/w")
    assert dead not in reg.candidate_pids()


def test_a_pid_that_now_names_another_process_is_pruned(monkeypatch):
    from kiro_crew import platform_compat

    pid = os.getpid()
    marked = reg.mark_control_plane_pointers([_element()])
    reg.register(pid, marked, "/w", started=platform_compat.get_process_start_id(pid))
    assert pid in reg.candidate_pids()
    # The runtime ended and the host handed its pid to a process started later.
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda _pid: "a-later-start")
    assert pid not in reg.candidate_pids()
    assert reg.resolve(pid, "kirocrew-core") is None


def test_a_runtime_started_under_a_reused_pid_does_not_inherit_the_old_sessions():
    pid = os.getpid()
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="a")]), "/w", started="1")
    reg.name_session("a", "sess-a")
    reg.register(pid, reg.mark_control_plane_pointers([_element(token="b")]), "/w", started="2")
    assert reg.resolve(pid, "kirocrew-core").token == "b"
    assert not reg.token_live(pid, "a")


def test_servers_are_marked_only_where_the_site_would_answer(monkeypatch):
    def marks(version="0.66.117", relay=False):
        return reg.marks_pointers(version, relay=relay)

    monkeypatch.setattr(reg.platform_compat, "IS_WINDOWS", False)
    assert not marks(), "a host with no MCP registry sends them unmarked"
    reg.note_access_mode("registry")
    assert not marks(), "the listener is not held: a pointer would reach whoever holds the port"
    reg.set_listening(True)
    assert marks() and marks("0.66.145", relay=True)
    assert not marks("0.66.62", relay=True), "an engine that drops the mark"
    monkeypatch.setattr(reg.platform_compat, "IS_WINDOWS", True)
    assert marks(), "the bundle engine is the recorded process on Windows too"
    assert not marks("0.66.145", relay=True), "the engine below kiro-cli is not looked for there"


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
            reg.name_session("tok-live", "sess-live")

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


# ── the engine below the recorded pid (sandbox launcher, kiro-cli relay) ──

_LINUX_ONLY = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="live /proc walk")

# What a process named `node` runs here: say its pid, then wait for stdin to close.
_SAY_PID_AND_WAIT = "echo $$; read line"


def _node_stand_in(tmp_path) -> str:
    """A copy of the shell called ``node``: a real process under the engine's executable name."""
    path = tmp_path / "node"
    shutil.copy(os.path.realpath("/bin/sh"), path)
    return str(path)


def _under_sh(argv: list[str], wrappers: int) -> list[str]:
    """*argv* below *wrappers* shells that each fork it and wait, as a launcher does."""
    for _ in range(wrappers):
        argv = ["/bin/sh", "-c", '"$@"; exit $?', "sh", *argv]
    return argv


@contextlib.contextmanager
def _tree(argv: list[str], cwd):
    proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        yield proc
    finally:
        proc.stdin.close()  # every stand-in below it reads this pipe, so all of them end
        proc.wait(timeout=30)
        proc.stdout.close()


@_LINUX_ONLY
@pytest.mark.parametrize("wrappers", [0, 1, 2, 4])
def test_engine_pid_is_the_node_process_below_the_recorded_pid(tmp_path, wrappers):
    node = _node_stand_in(tmp_path)
    with _tree(_under_sh([node, "-c", _SAY_PID_AND_WAIT], wrappers), tmp_path) as proc:
        engine = int(proc.stdout.readline())
        assert (engine == proc.pid) is (wrappers == 0)
        assert loopback_peer.engine_pid(proc.pid) == engine


@_LINUX_ONLY
def test_engine_pid_never_names_a_process_the_engine_started(tmp_path):
    node = _node_stand_in(tmp_path)
    # launcher -> node (the engine) -> node (something the engine started).
    inner = f"echo $$; '{node}' -c '{_SAY_PID_AND_WAIT}'; exit $?"
    with _tree(_under_sh([node, "-c", inner], 1), tmp_path) as proc:
        engine, child = int(proc.stdout.readline()), int(proc.stdout.readline())
        assert engine != child
        assert loopback_peer.engine_pid(proc.pid) == engine
        assert loopback_peer.engine_pid(engine) == engine


@_LINUX_ONLY
def test_engine_pid_keeps_the_recorded_pid_unless_exactly_one_engine_is_below(tmp_path):
    node = _node_stand_in(tmp_path)
    # No node process below this one.
    assert loopback_peer.engine_pid(os.getpid()) == os.getpid()
    # Two side by side: neither is named.
    one = f"'{node}' -c '{_SAY_PID_AND_WAIT}' <&0 &"
    with _tree(["/bin/sh", "-c", f"{one} {one} wait"], tmp_path) as proc:
        assert int(proc.stdout.readline()) != int(proc.stdout.readline())
        assert loopback_peer.engine_pid(proc.pid) == proc.pid


def test_engine_pid_keeps_the_recorded_pid_where_the_host_cannot_look_below(monkeypatch):
    from kiro_crew import platform_compat

    # Windows: no executable path and no child list for another process.
    monkeypatch.setattr(platform_compat, "process_executable_path", lambda pid: None)
    monkeypatch.setattr(
        platform_compat, "_direct_child_pids_for_identity_walk", lambda pid, proc_root: None
    )
    assert loopback_peer.engine_pid(4242) == 4242


# The caller: `below` levels of engine above it, then one initialize POST. It says
# "ready" once it runs and posts when a line arrives, so the test registers in between.
_CALLER = textwrap.dedent("""
    import subprocess, sys, urllib.error, urllib.request
    url, below = sys.argv[1], int(sys.argv[2])
    if below:
        sys.exit(subprocess.call([sys.executable, __file__, url, str(below - 1)]))
    print("ready", flush=True)
    sys.stdin.readline()
    body = b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}'
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=60) as resp:
            print(resp.status, " ".join(resp.read().decode().split()), flush=True)
    except urllib.error.HTTPError as exc:
        print(exc.code, flush=True)
    """)

# Answers initialize with the session token it was started with.
_TOKEN_SERVER = textwrap.dedent("""
    import json, os, sys
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" in msg:
            info = {"name": os.environ.get("KIROCREW_STUB_SESSION_TOKEN", ""), "version": "1"}
            result = {"protocolVersion": "2025-03-26", "capabilities": {}, "serverInfo": info}
            print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
    """)


class _Callers:
    """Caller processes started below shells, against one loopback site."""

    def __init__(self, tmp_path, url: str) -> None:
        self.tmp_path, self.url, self.procs = tmp_path, url, []
        (tmp_path / "caller.py").write_text(_CALLER, encoding="utf-8")

    async def start(self, wrappers: int, below: int = 0):
        """A caller *wrappers* shells below the returned process, *below* engines above it."""
        argv = [sys.executable, str(self.tmp_path / "caller.py"), self.url, str(below)]
        proc = await asyncio.create_subprocess_exec(
            *_under_sh(argv, wrappers),
            cwd=self.tmp_path,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        self.procs.append(proc)
        assert (await asyncio.wait_for(proc.stdout.readline(), 60)).strip() == b"ready"
        return proc

    def register(self, proc, token: str) -> None:
        element = _element(token=token)
        element["args"] = ["-c", _TOKEN_SERVER]
        marked = reg.mark_control_plane_pointers([element])
        assert reg.register(proc.pid, marked, str(self.tmp_path)) == 1

    async def answer(self, proc) -> str:
        """What the site answered the caller: ``"403"``, or ``"200 <body>"``."""
        proc.stdin.write(b"go\n")
        await proc.stdin.drain()
        return (await asyncio.wait_for(proc.stdout.readline(), 60)).decode().strip()


@contextlib.asynccontextmanager
async def _site_and_callers(tmp_path, monkeypatch):
    """A loopback site, and callers whose engine stand-in is this Python executable."""
    from aiohttp.test_utils import TestServer

    from kiro_crew.dashboard import registry_loopback_site as site

    python = os.path.basename(os.readlink("/proc/self/exe"))
    monkeypatch.setattr(loopback_peer, "ENGINE_EXE_NAMES", frozenset({python}))
    server = TestServer(site.build_app(), host="127.0.0.1")
    await server.start_server()
    callers = _Callers(tmp_path, f"http://127.0.0.1:{server.port}/mcp/kirocrew-core")
    try:
        yield callers
    finally:
        for proc in callers.procs:
            if proc.returncode is None:
                proc.stdin.close()
                await asyncio.wait_for(proc.wait(), 60)
        for key in list(site._BRIDGES):
            await site._drop(key)
        await server.close()


@_LINUX_ONLY
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("wrappers", "below", "served"),
    [
        (0, 0, True),  # the engine is the process Crew started
        (1, 0, True),  # sandbox launcher -> engine, or kiro-cli -> engine
        (2, 0, True),  # sandbox launcher -> kiro-cli -> engine
        (4, 0, True),  # the same below a host's own kiro-cli shims
        (0, 1, False),  # a child of the engine
        (1, 1, False),  # a child of the engine, below a launcher
        (2, 2, False),  # a grandchild of the engine, below two
    ],
)
async def test_site_serves_the_engine_below_the_recorded_pid_only(
    tmp_path, monkeypatch, wrappers, below, served
):
    async with _site_and_callers(tmp_path, monkeypatch) as callers:
        proc = await callers.start(wrappers, below)
        callers.register(proc, "tok-tree")
        answer = await callers.answer(proc)
        if served:
            assert answer.startswith("200 ") and '"name": "tok-tree"' in answer
        else:
            assert answer == "403"


@_LINUX_ONLY
@pytest.mark.asyncio
async def test_site_keeps_each_runtime_to_its_own_session(tmp_path, monkeypatch):
    async with _site_and_callers(tmp_path, monkeypatch) as callers:
        first = await callers.start(wrappers=2)
        second = await callers.start(wrappers=1)
        outsider = await callers.start(wrappers=1)
        callers.register(first, "tok-first")
        callers.register(second, "tok-second")
        # Another chat's engine gets its own chat, never this one's.
        assert '"name": "tok-second"' in await callers.answer(second)
        assert '"name": "tok-first"' in await callers.answer(first)
        # A process tree nobody registered is refused.
        assert await callers.answer(outsider) == "403"


# ── when the site binds ──


@pytest.mark.asyncio
async def test_the_site_binds_only_on_a_governed_host(monkeypatch):
    from kiro_crew.dashboard import registry_loopback_site as site

    bound = asyncio.Event()

    async def _start() -> bool:
        bound.set()
        return True

    monkeypatch.setattr(site, "start", _start)
    # No registry declared and no status frame yet: the port is left alone.
    await site.start_when_governed(False)
    assert not bound.is_set() and not reg.host_is_registry_governed()
    # The first status frame that reports registry mode binds it.
    reg.note_access_mode("registry")
    await asyncio.wait_for(bound.wait(), 30)

    # A host whose config declares the registry binds at once.
    reg._reset_for_tests()
    bound.clear()
    await site.start_when_governed(True)
    assert bound.is_set() and reg.host_is_registry_governed()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="live /proc lookup")
@pytest.mark.asyncio
async def test_a_child_nothing_reads_any_more_is_dropped_not_waited_on():
    from aiohttp import ClientSession
    from aiohttp.test_utils import TestServer

    from kiro_crew.dashboard import registry_loopback_site as site

    server = TestServer(site.build_app(), host="127.0.0.1")
    await server.start_server()
    url = f"http://127.0.0.1:{server.port}/mcp/kirocrew-core"
    element = _element(token="tok-read")
    element["args"] = ["-c", _ECHO_SERVER]
    reg.register(os.getpid(), reg.mark_control_plane_pointers([element]), os.getcwd())
    try:
        async with ClientSession() as http:
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            async with http.post(url, json=init) as resp:
                assert resp.status == 200
                sid = resp.headers[site.SESSION_HEADER]
                await resp.text()
            # The reader ends while the child lives on, as it does on an over-long line.
            reader = site._BRIDGES[sid].reader
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
            call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {}}
            async with http.post(url, json=call, headers={site.SESSION_HEADER: sid}) as resp:
                assert resp.status == 404, "the client is told to start over"
            assert sid not in site._BRIDGES
    finally:
        for key in list(site._BRIDGES):
            await site._drop(key)
        await server.close()
