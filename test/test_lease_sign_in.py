"""The program an agent is started by in a lease, which keeps its way to the server.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, section 4, "Sign-ins stay on the
server". What the server does with a request is ``test_kirocrew_server_model_relay.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import pytest
from spawn_test_helpers import unblocked_signals

from kiro_crew.connected_servers import lease_sign_in
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="reads a socket's owner from /proc"
)


async def _spawn(*argv: str, **options: Any) -> asyncio.subprocess.Process:
    with unblocked_signals():
        return await asyncio.create_subprocess_exec(*argv, **options)


@asynccontextmanager
async def _host_end() -> AsyncIterator[tuple[str, list[bytes]]]:
    """Stands for the session host: keeps what reaches it and answers ``ok``."""
    got: list[bytes] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        got.append(await reader.readline())
        got.append(await reader.readline())
        writer.write(b"ok\n")
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    try:
        yield f"tcp:127.0.0.1:{server.sockets[0].getsockname()[1]}", got
    finally:
        server.close()


_CALL = """
import socket, sys
s = socket.create_connection(("127.0.0.1", int(sys.argv[1])))
try:
    s.sendall(b"hi\\n")
    print(s.recv(9).decode().strip() or "refused")
except OSError:
    print("refused")
"""


async def _run(*argv: str) -> str:
    proc = await _spawn(*argv, stdout=subprocess.PIPE)
    out, _ = await asyncio.wait_for(proc.communicate(), FALLBACK_TIMEOUT_SECS)
    return out.decode().strip()


@linux_only
@pytest.mark.asyncio
async def test_only_the_harness_and_what_it_starts_reach_its_sign_in() -> None:
    async with _host_end() as (address, got):
        listener = lease_sign_in.SignInListener(address, "the-key")
        await listener.start()
        try:
            port = str(listener.port)
            # Another agent in the lease: the same user, another process.
            sleeper = await _spawn(
                sys.executable, "-c", "import sys; sys.stdin.read()", stdin=subprocess.PIPE
            )
            listener.root = sleeper.pid
            assert await _run(sys.executable, "-c", _CALL, port) == "refused"
            assert got == []
            sleeper.kill()
            await sleeper.wait()
            # The harness's own child, a process further down.
            inner = f"import subprocess,sys; sys.stdin.read(1); subprocess.run([sys.executable, '-c', {_CALL!r}, {port!r}])"
            harness = await _spawn(
                sys.executable, "-c", inner, stdin=subprocess.PIPE, stdout=subprocess.PIPE
            )
            listener.root = harness.pid
            out, _ = await asyncio.wait_for(harness.communicate(b"g"), FALLBACK_TIMEOUT_SECS)
            assert out.decode().strip() == "ok"
            assert json.loads(got[0]) == {"key": "the-key"} and got[1] == b"hi\n"
        finally:
            listener.close()


_LOOK = """
import os, sys
parent = os.getppid()
def read(name):
    try:
        return open(f"/proc/{parent}/{name}", "rb").read()
    except OSError:
        return b""
print(sys.stdin.readline().strip(), os.environ["ADDRESS"], sys.argv[1])
print(sys.argv[2][::-1].encode() in read("environ") + read("cmdline"))
sys.exit(7)
"""


@pytest.mark.asyncio
async def test_the_program_keeps_its_key_and_gives_the_harness_the_rest() -> None:
    base = lease_sign_in.LEASE_BASE
    proc = await _spawn(
        *(sys.executable, "-m", "kiro_crew.connected_servers.lease_sign_in"),
        *(
            "--connect",
            "tcp:127.0.0.1:9",
            "--",
            sys.executable,
            "-c",
            _LOOK,
            f"--at={base}/kiro",
            "yek-eht",
        ),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={**os.environ, "ADDRESS": f"{base}/claude"},
    )
    out, _ = await asyncio.wait_for(proc.communicate(b"the-key\nfirst\n"), FALLBACK_TIMEOUT_SECS)
    said, looked = out.decode().splitlines()
    line, address, argument = said.split()
    assert line == "first" and proc.returncode == 7
    assert address.endswith("/claude") and base not in address
    assert argument == "--at=" + address.removesuffix("/claude") + "/kiro"
    assert looked == "False"


@linux_only
@pytest.mark.asyncio
async def test_a_harness_that_will_not_end_ends_with_the_program() -> None:
    deaf = (
        "import signal; signal.signal(15, signal.SIG_IGN); print('up', flush=True); signal.pause()"
    )
    program = (
        "import sys; from kiro_crew.connected_servers import lease_sign_in as m; "
        "m._END_SECONDS = 0.05; sys.exit(m.main(sys.argv[1:]))"
    )
    proc = await _spawn(
        *(sys.executable, "-c", program, "--connect", "tcp:127.0.0.1:9", "--"),
        *(sys.executable, "-c", deaf),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(b"k\n")
    assert await asyncio.wait_for(proc.stdout.readline(), FALLBACK_TIMEOUT_SECS) == b"up\n"
    proc.terminate()
    assert await asyncio.wait_for(proc.wait(), FALLBACK_TIMEOUT_SECS) == 128 + 9


@pytest.mark.asyncio
async def test_a_harness_that_is_not_there_is_named() -> None:
    proc = await _spawn(
        *(sys.executable, "-m", "kiro_crew.connected_servers.lease_sign_in"),
        *("--connect", "tcp:127.0.0.1:9", "--", "no-such-harness"),
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    _, err = await asyncio.wait_for(proc.communicate(b"k\n"), FALLBACK_TIMEOUT_SECS)
    assert proc.returncode == lease_sign_in.NOT_FOUND
    assert b"no-such-harness was not found" in err
