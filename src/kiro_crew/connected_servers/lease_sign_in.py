"""What a harness on a runner sends its model requests through, in its lease.

A harness whose sign-in stays on the server (``kirocrew_server.sign_in_relay``) is
started by this program. It listens on the lease's loopback, tells the harness to send
its requests there, and passes each connection to the runner's session host
(``kirocrew_server.sandboxes.session_sign_ins``), which passes it to the server.

Several people's agents may run in one lease, as one user. So that none can spend
another's sign-in:

* a connection is taken only from a process this harness started (Linux; there is no
  shared lease elsewhere), found by the socket's owner in ``/proc``;
* the key that opens the way to the host comes on this program's stdin, never in an
  environment or a command line, and the program's memory is closed to other processes
  of its user (:func:`kiro_crew.platform_compat.make_process_undumpable`).

The lease's own Kiro Crew (:mod:`.lease_gateway`) listens the same way for the sessions
it starts.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import signal
import sys
from pathlib import Path
from typing import Iterator, Optional

#: Stands for the listener's address, whose port is not known before it listens, in the
#: environment and command a harness is started with. No service is on port 1.
LEASE_BASE = "http://127.0.0.1:1"
#: What a shell exits with for a program it did not find; the session host reads it so.
NOT_FOUND = 127
#: How long a harness asked to end has; under the wait of :meth:`LeaseShell.stop`.
_END_SECONDS = 5.0
_CHUNK = 64 * 1024
_LOOPBACK = "0100007F" if sys.byteorder == "little" else "7F000001"
_NO_PROXY = ("NO_PROXY", "no_proxy")


async def splice(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    up_reader: asyncio.StreamReader,
    up_writer: asyncio.StreamWriter,
) -> None:
    """Copy both ways until both sides end, then close both."""

    async def pump(source: asyncio.StreamReader, to: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError):
            while chunk := await source.read(_CHUNK):
                to.write(chunk)
                await to.drain()
        with contextlib.suppress(OSError, RuntimeError):
            if to.can_write_eof():
                to.write_eof()

    try:
        await asyncio.gather(pump(reader, up_writer), pump(up_reader, writer))
    finally:
        up_writer.close()
        writer.close()


async def dial(address: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """The session host at ``address`` (``unix:<path>`` or ``tcp:127.0.0.1:<port>``)."""
    kind, _, rest = address.partition(":")
    if kind == "unix":
        return await asyncio.open_unix_connection(rest)
    return await asyncio.open_connection("127.0.0.1", int(rest.rpartition(":")[2]))


# -- whose connection it is ----------------------------------------------------------------


def _parents() -> dict[int, int]:
    """Each process's parent."""
    out: dict[int, int] = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            with contextlib.suppress(OSError, ValueError, IndexError):
                # The name is in brackets and may hold any character.
                stat = Path(f"/proc/{entry}/stat").read_text(errors="replace")
                out[int(entry)] = int(stat.rpartition(")")[2].split()[1])
    return out


def descendants(root: int) -> Iterator[int]:
    """``root`` and every process under it."""
    children: dict[int, list[int]] = {}
    for pid, parent in _parents().items():
        children.setdefault(parent, []).append(pid)
    waiting = [root]
    while waiting:
        pid = waiting.pop()
        yield pid
        waiting += children.get(pid, ())


def _socket_inode(port: int, to_port: int) -> str:
    """The loopback connection from ``port`` to ``to_port``, as ``/proc`` numbers sockets."""
    local, remote = f"{_LOOPBACK}:{port:04X}", f"{_LOOPBACK}:{to_port:04X}"
    # A program may open an IPv6 socket for an IPv4 address.
    for name in ("tcp", "tcp6"):
        with contextlib.suppress(OSError):
            for line in Path(f"/proc/net/{name}").read_text().splitlines()[1:]:
                fields = line.split()
                if (
                    len(fields) > 9
                    and fields[1].endswith(local)
                    and fields[2].endswith(remote)
                    and fields[9] != "0"
                ):
                    return fields[9]
    return ""


def opened_under(root: int, port: int, to_port: int) -> bool:
    """Whether ``root`` or a process under it holds the connection ``port`` to ``to_port``."""
    inode = _socket_inode(port, to_port)
    if not inode:
        return False
    wanted = f"socket:[{inode}]"
    for pid in descendants(root):
        folder = f"/proc/{pid}/fd"
        with contextlib.suppress(OSError):
            for fd in os.listdir(folder):
                with contextlib.suppress(OSError):
                    if os.readlink(f"{folder}/{fd}") == wanted:
                        return True
    return False


# -- the listener --------------------------------------------------------------------------


class SignInListener:
    """The loopback address a harness's requests are taken at."""

    def __init__(self, connect: str, key: str, *, check: bool = True) -> None:
        self.connect = connect
        self.key = key
        self.check = check and sys.platform.startswith("linux")
        #: The process whose requests, and those of the ones it starts, are passed on.
        self.root: Optional[int] = None
        self.port = 0
        self._server: Optional[asyncio.base_events.Server] = None

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = int(self._server.sockets[0].getsockname()[1])

    def close(self) -> None:
        if self._server is not None:
            self._server.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        port = int(writer.get_extra_info("peername")[1])
        if self.check and (self.root is None or not opened_under(self.root, port, self.port)):
            writer.close()
            return
        try:
            up_reader, up_writer = await dial(self.connect)
        except OSError:
            writer.close()
            return
        up_writer.write(json.dumps({"key": self.key}).encode("ascii") + b"\n")
        await splice(reader, writer, up_reader, up_writer)


def at(base: str, text: str) -> str:
    """``text`` with the listener's real address in it."""
    return text.replace(LEASE_BASE + "/", base + "/")


def direct(env: dict[str, str]) -> dict[str, str]:
    """``env`` with loopback kept from any proxy it names."""
    out = dict(env)
    for name in _NO_PROXY:
        out[name] = ",".join(filter(None, (out.get(name, ""), "127.0.0.1")))
    return out


# -- the program ---------------------------------------------------------------------------


def _read_key() -> str:
    """The first line of stdin, and not a byte more: the rest is the harness's."""
    line = bytearray()
    while len(line) < 4096:
        byte = os.read(0, 1)
        if not byte or byte == b"\n":
            break
        line += byte
    return line.decode("ascii", "replace").strip()


async def run(argv: list[str], connect: str, key: str, *, check: bool) -> int:
    listener = SignInListener(connect, key, check=check)
    await listener.start()
    command = [at(listener.base, part) for part in argv]
    env = direct({name: at(listener.base, value) for name, value in os.environ.items()})
    try:
        proc = await asyncio.create_subprocess_exec(*command, env=env)
    except FileNotFoundError:
        print(f"{command[0]} was not found", file=sys.stderr)
        return NOT_FOUND
    listener.root = proc.pid

    def end() -> None:
        # Whoever stops this program ends it by force soon after, and the harness is to be
        # gone by then. Ended unasked, this program leaves the harness a closed stdin.
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        loop.call_later(_END_SECONDS, force)

    def force() -> None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()

    loop = asyncio.get_running_loop()
    if sys.platform != "win32":
        for number in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(number, end)
    code = await proc.wait()
    listener.close()
    return code if code >= 0 else 128 - code


def main(argv: Optional[list[str]] = None) -> int:
    from kiro_crew.platform_compat import make_process_undumpable

    parser = argparse.ArgumentParser(prog="kiro_crew.connected_servers.lease_sign_in")
    parser.add_argument("--connect", required=True)
    parser.add_argument("--any-process", action="store_true")
    parser.add_argument("command", nargs="+")
    args = parser.parse_args(argv)
    # Before the key is read, so that no moment is left to read it here.
    make_process_undumpable()
    key = _read_key()
    return asyncio.run(run(args.command, args.connect, key, check=not args.any_process))


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)


__all__ = [
    "LEASE_BASE",
    "NOT_FOUND",
    "SignInListener",
    "at",
    "descendants",
    "opened_under",
    "splice",
]
