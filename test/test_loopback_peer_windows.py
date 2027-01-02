"""The engine below kiro-cli on Windows, as the registry loopback site finds it.

The first half runs on every host against a process table this file stands in
for: Toolhelp's parent pids, each process's start id and its image path. The
walk under test is the real one (``_windows_process_descendant_identities`` and
``loopback_peer.engine_pid``). The second half runs only on Windows, against
real processes and the real loopback site.
"""

from __future__ import annotations

import asyncio
import contextlib
import ntpath
import os
import subprocess
import sys
import textwrap

import pytest

from kiro_crew import kas_registry_loopback as reg
from kiro_crew import loopback_peer, platform_compat
from kiro_crew.sandbox_rewrap import SandboxCommand
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.xdist_group(name="kas_registry_loopback_live")

# Pids no Linux or macOS host hands out (above the largest pid_max), so a walk
# that read the real process table instead of this one would find nothing.
KIRO_CLI, SHIM, ENGINE, SERVER, SHELL, OTHER = range(4_194_401, 4_194_407)


class _Table:
    """A Windows process table: pid -> (parent pid, start id, image path)."""

    def __init__(self, rows: dict[int, tuple[int, int, str]]) -> None:
        self.rows = rows
        self.image_reads: list[int] = []

    def install(self, monkeypatch) -> None:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(
            platform_compat,
            "_windows_process_parent_map",
            lambda: {pid: row[0] for pid, row in self.rows.items()},
        )
        monkeypatch.setattr(platform_compat, "get_process_start_id", self.start_id)
        monkeypatch.setattr(
            platform_compat, "windows_process_image_path", self.image, raising=False
        )

    def start_id(self, pid: int) -> str | None:
        row = self.rows.get(pid)
        return str(row[1]) if row else None

    def image(self, pid: int, start_id: str) -> str | None:
        self.image_reads.append(pid)
        row = self.rows.get(pid)
        return row[2] if row and row[2] and str(row[1]) == start_id else None


def _relay() -> dict[int, tuple[int, int, str]]:
    """kiro-cli.exe, the node.exe engine below it, and what the engine started."""
    return {
        4: (0, 1, "System"),
        KIRO_CLI: (4, 100, r"C:\Users\u\AppData\Local\Kiro-Cli\kiro-cli.exe"),
        ENGINE: (KIRO_CLI, 110, r"C:\Users\u\AppData\Local\Kiro-Cli\engine\NODE.EXE"),
        SERVER: (ENGINE, 120, r"C:\Program Files\nodejs\node.exe"),
        SHELL: (ENGINE, 121, r"C:\Windows\System32\cmd.exe"),
    }


def test_the_engine_is_the_node_exe_below_kiro_cli(monkeypatch):
    table = _Table(_relay())
    table.install(monkeypatch)
    assert loopback_peer.engine_pid(KIRO_CLI) == ENGINE
    # It stops at the engine: nothing the engine started is read.
    assert SERVER not in table.image_reads and SHELL not in table.image_reads


def test_the_engine_is_found_below_kiro_cli_shims(monkeypatch):
    rows = _relay()
    rows[SHIM] = (KIRO_CLI, 105, r"C:\Users\u\AppData\Local\Kiro-Cli\kiro-cli-chat.exe")
    rows[ENGINE] = (SHIM, 110, rows[ENGINE][2])
    _Table(rows).install(monkeypatch)
    assert loopback_peer.engine_pid(KIRO_CLI) == ENGINE


def test_a_recorded_node_exe_is_the_engine_itself(monkeypatch):
    # Crew's own bundle: the started process is the engine, and its node child is not.
    rows = {
        4: (0, 1, "System"),
        ENGINE: (4, 110, r"C:\crew\engine\node.exe"),
        SERVER: (ENGINE, 120, r"C:\crew\engine\node.exe"),
    }
    _Table(rows).install(monkeypatch)
    assert loopback_peer.engine_pid(ENGINE) == ENGINE


def test_two_node_exe_side_by_side_name_neither(monkeypatch):
    _Table(_relay() | {OTHER: (KIRO_CLI, 111, r"C:\other\node.exe")}).install(monkeypatch)
    assert loopback_peer.engine_pid(KIRO_CLI) == KIRO_CLI


def test_a_process_that_names_kiro_cli_as_a_parent_it_never_had_is_not_the_engine(monkeypatch):
    # A node.exe whose own parent ended, created before kiro-cli.exe got that
    # parent's pid: Toolhelp still lists kiro-cli's pid as its parent.
    stale = (KIRO_CLI, 50, r"C:\elsewhere\node.exe")
    _Table(_relay() | {OTHER: stale}).install(monkeypatch)
    assert loopback_peer.engine_pid(KIRO_CLI) == ENGINE
    # Alone, it is not taken for the engine either.
    rows = {pid: row for pid, row in _relay().items() if pid not in (ENGINE, SERVER, SHELL)}
    _Table(rows | {OTHER: stale}).install(monkeypatch)
    assert loopback_peer.engine_pid(KIRO_CLI) == KIRO_CLI


@pytest.mark.parametrize("unreadable", [KIRO_CLI, SHIM])
def test_an_unreadable_image_above_the_engine_names_no_engine(monkeypatch, unreadable):
    rows = _relay()
    rows[SHIM] = (KIRO_CLI, 105, r"C:\Users\u\AppData\Local\Kiro-Cli\kiro-cli-chat.exe")
    rows[ENGINE] = (SHIM, 110, rows[ENGINE][2])
    rows[unreadable] = rows[unreadable][:2] + ("",)
    _Table(rows).install(monkeypatch)
    assert loopback_peer.engine_pid(KIRO_CLI) == KIRO_CLI


def test_a_pid_that_now_names_another_process_names_no_engine(monkeypatch):
    table = _Table(_relay())
    table.install(monkeypatch)
    # The engine ended and its pid went to another process between the walk and the image read.
    monkeypatch.setattr(
        platform_compat, "windows_process_image_path", lambda pid, start: None, raising=False
    )
    assert loopback_peer.engine_pid(KIRO_CLI) == KIRO_CLI


def test_an_unreadable_table_names_no_engine(monkeypatch):
    table = _Table(_relay())
    table.install(monkeypatch)

    def fails():
        raise OSError("snapshot refused")

    monkeypatch.setattr(platform_compat, "_windows_process_parent_map", fails)
    assert loopback_peer.engine_pid(KIRO_CLI) == KIRO_CLI


@pytest.mark.parametrize(
    ("chain", "found"),
    [
        ((OTHER, KIRO_CLI), KIRO_CLI),  # could be a second engine beside the first
        ((OTHER, SHIM, KIRO_CLI), KIRO_CLI),  # the same, one level down
        ((), KIRO_CLI),  # a cycle: nothing is known of it
        ((OTHER, ENGINE, KIRO_CLI), ENGINE),  # below the engine, which is never read
        ((OTHER, SERVER, ENGINE, KIRO_CLI), ENGINE),
    ],
)
def test_an_unproven_process_counts_unless_it_is_below_the_engine(monkeypatch, chain, found):
    rows = _relay()
    rows[SHIM] = (KIRO_CLI, 105, r"C:\Users\u\AppData\Local\Kiro-Cli\kiro-cli-chat.exe")
    table = _Table(rows)
    table.install(monkeypatch)
    real = platform_compat._windows_process_descendant_identities

    def walk(root, candidate_pids=None, *, inconclusive_chains=None):
        found_rows = real(root, candidate_pids, inconclusive_chains=inconclusive_chains)
        inconclusive_chains.append(chain)
        return found_rows

    monkeypatch.setattr(platform_compat, "_windows_process_descendant_identities", walk)
    assert loopback_peer.engine_pid(KIRO_CLI) == found


def test_the_walk_reports_where_each_unproven_process_sits(monkeypatch):
    rows = _relay()
    table = _Table(rows)
    table.install(monkeypatch)
    # The server below the engine ends between the two snapshots.
    maps = iter(
        [
            {pid: row[0] for pid, row in rows.items()},
            {pid: row[0] for pid, row in rows.items() if pid != SERVER},
        ]
    )
    monkeypatch.setattr(platform_compat, "_windows_process_parent_map", lambda: next(maps))
    unproven: list[tuple[int, ...]] = []
    found = platform_compat._windows_process_descendant_identities(
        KIRO_CLI, inconclusive_chains=unproven
    )
    assert unproven == [(SERVER, ENGINE, KIRO_CLI)]
    assert {row.pid for row in found} == {ENGINE, SHELL}


# ── live, on Windows ──

_WINDOWS_ONLY = pytest.mark.skipif(sys.platform != "win32", reason="Windows process table")


def _python() -> str:
    """The interpreter itself: a venv's python.exe is a launcher that starts it as a child."""
    return getattr(sys, "_base_executable", "") or sys.executable


@_WINDOWS_ONLY
def test_the_image_path_is_read_for_the_process_its_start_id_names():
    me = os.getpid()
    start = platform_compat.get_process_start_id(me)
    path = platform_compat.windows_process_image_path(me, start)
    assert path and ntpath.basename(path).lower().startswith("python")
    assert ntpath.isabs(path)
    assert platform_compat.windows_process_image_path(me, start + "1") is None
    assert platform_compat.windows_process_image_path(me, "") is None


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


def _command_line(argv: list[str], wrappers: int) -> str:
    """*argv* below *wrappers* cmd.exe processes that each run it and wait, as kiro-cli does."""
    line = subprocess.list2cmdline(argv)
    comspec = os.environ.get("COMSPEC") or r"C:\Windows\System32\cmd.exe"
    for _ in range(wrappers):
        # /s: cmd.exe drops only the first and the last quote, so the line inside is kept as is.
        line = f'"{comspec}" /d /s /c "{line}"'
    return line


@_WINDOWS_ONLY
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("wrappers", "below", "served"),
    [
        (0, 0, True),  # the engine is the process Crew started (Crew's bundle)
        (1, 0, True),  # kiro-cli.exe -> node.exe
        (2, 0, True),  # kiro-cli.exe -> its shim -> node.exe
        (1, 1, False),  # a child of the engine
        (2, 2, False),  # a grandchild of the engine, below two
    ],
)
async def test_site_serves_the_engine_below_the_recorded_pid_only_on_windows(
    tmp_path, monkeypatch, wrappers, below, served
):
    from aiohttp.test_utils import TestServer

    from kiro_crew.dashboard import registry_loopback_site as site
    from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV

    python = _python()
    # The engine stand-in is this interpreter; cmd.exe stands in for kiro-cli.
    monkeypatch.setattr(
        loopback_peer, "_WINDOWS_ENGINE_EXE_NAMES", frozenset({ntpath.basename(python).lower()})
    )
    server = TestServer(site.build_app(), host="127.0.0.1")
    await server.start_server()
    (tmp_path / "caller.py").write_text(_CALLER, encoding="utf-8")
    url = f"http://127.0.0.1:{server.port}/mcp/kirocrew-core"
    argv = [python, str(tmp_path / "caller.py"), url, str(below)]
    proc = subprocess.Popen(
        _command_line(argv, wrappers),
        cwd=tmp_path,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        ready = await asyncio.wait_for(asyncio.to_thread(proc.stdout.readline), default_timeout())
        assert ready.strip() == b"ready"
        element = {
            "name": "kirocrew-core",
            "command": sys.executable,
            "args": ["-c", _TOKEN_SERVER],
            "env": [{"name": STUB_SESSION_TOKEN_ENV, "value": "tok-win"}],
            "type": "stdio",
        }
        marked = reg.mark_control_plane_pointers([element])
        assert reg.register(proc.pid, marked, str(tmp_path), sandbox=SandboxCommand()) == 1
        proc.stdin.write(b"go\n")
        proc.stdin.flush()
        answer = await asyncio.wait_for(asyncio.to_thread(proc.stdout.readline), default_timeout())
        answer = answer.decode().strip()
        if served:
            assert answer.startswith("200 ") and '"name": "tok-win"' in answer
        else:
            assert answer == "403"
    finally:
        with contextlib.suppress(OSError):
            proc.stdin.close()
        # Its last line is read and its stdin closed, so it is already ending.
        proc.wait(default_timeout())
        proc.stdout.close()
        reg.forget("tok-win")
        for key in list(site._BRIDGES):
            await site._drop(key)
        await server.close()
