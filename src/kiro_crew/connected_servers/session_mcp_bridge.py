"""The program a runner's harness starts for each of a chat's tool servers.

A chat on a runner pool keeps its MCP servers on the person's computer
(:mod:`.session_mcp`): the harness, here on the runner, starts this bridge in
their place, and it carries the harness's stdio to the session host, which
carries it over the session channel to the computer that runs the server.

``--connect`` is ``unix:<path>`` (a lease container reaches the host through a
socket in the lease's folder) or ``tcp:127.0.0.1:<port>`` (a folder lease, which
runs on the runner itself). The first line proves the lease's tunnel key, read
from :data:`TOKEN_ENV`, and names the session and the server; every line after
it is the MCP server's own JSON-RPC, both ways.

The lease's own gateway (:mod:`.lease_gateway`) starts it too, naming
``contract.ATTACH_SERVER``: the lines are then ACP, for a conversation the host
holds, and ``--token-file`` holds the key.

Stdlib only: it runs in a lease container's Python, which may hold nothing else.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
from typing import Optional

#: The environment variable the host puts the lease's tunnel key in.
TOKEN_ENV = "KIROCREW_SESSION_MCP_TOKEN"
_CHUNK = 64 * 1024
_CONNECT_SECONDS = 10.0


def connect(address: str) -> socket.socket:
    kind, _, rest = address.partition(":")
    if kind == "unix" and hasattr(socket, "AF_UNIX"):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(_CONNECT_SECONDS)
        directory, name = os.path.split(rest)
        if directory and len(rest) > 100:
            # A socket path is capped near 104 bytes; a relative one is not.
            os.chdir(directory)
            sock.connect(name)
        else:
            sock.connect(rest)
        sock.settimeout(None)
        return sock
    if kind == "tcp":
        host, _, port = rest.rpartition(":")
        if host not in ("127.0.0.1", "::1"):
            raise SystemExit("the session host is reached on loopback only")
        sock = socket.create_connection((host, int(port)), timeout=_CONNECT_SECONDS)
        sock.settimeout(None)
        return sock
    raise SystemExit(f"cannot reach the session host at {address!r}")


def _pump_in(sock: socket.socket) -> None:
    """The harness's lines to the host, until the harness closes stdin."""
    fd = sys.stdin.fileno()
    try:
        while chunk := os.read(fd, _CHUNK):
            sock.sendall(chunk)
    except OSError:
        pass
    finally:
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="kiro_crew.connected_servers.session_mcp_bridge")
    parser.add_argument("--connect", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--server", required=True)
    parser.add_argument("--name", default="")
    parser.add_argument("--token-file", default="")
    args = parser.parse_args(argv)
    token = os.environ.get(TOKEN_ENV, "")
    if args.token_file:
        with open(args.token_file, encoding="ascii") as f:
            token = f.read().strip()
    try:
        sock = connect(args.connect)
    except OSError as exc:
        print(f"session tool bridge: the session host is not reachable: {exc}", file=sys.stderr)
        return 75
    hello = {"token": token, "session": args.session, "server": args.server, "name": args.name}
    sock.sendall(json.dumps(hello).encode("utf-8") + b"\n")
    threading.Thread(target=_pump_in, args=(sock,), daemon=True).start()
    out = sys.stdout.buffer
    try:
        while chunk := sock.recv(_CHUNK):
            out.write(chunk)
            out.flush()
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
