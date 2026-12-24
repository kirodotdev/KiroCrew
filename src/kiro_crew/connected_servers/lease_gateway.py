"""The program that runs a runner chat's own Kiro Crew inside its lease.

Started by the runner's session host (``kirocrew_server.sandboxes.session_crew``) in
the lease, beside the chat's harness. It writes the settings the chat brought from
the person's computer into the gateway's own data folder, starts ``kirocrew
gateway --headless`` on it, and prints one line of JSON once that gateway answers:
its port, its internal secret and its MCP servers' commands. It ends the gateway
when its own stdin closes, so a runner that goes away leaves none behind.

The model requests of the sessions it opens leave through this program, to be signed in
by the server (:mod:`.lease_sign_in`).

A lease container's loopback is its own, so there the program also listens on a
Unix socket in the lease's folder and copies each connection to the gateway's port.

Its settings arrive on the first line of stdin, never on the command line: they
hold the chat's policy files.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import signal
import socket
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from kiro_crew.connected_servers.lease_sign_in import SignInListener, direct, splice
from kiro_crew.platform_compat import make_process_undumpable

#: The governance files a chat brings, by their name in the data folder. The runner's
#: gateway answers to the same ceiling and the same denied commands as the computer
#: the chat was started from.
POLICY_FILES = ("security_policy.json", "admission_policy.json", "denied_commands.json")
PROFILES_DIR = "profiles"
#: Kiro Crew's tool servers that stay on the person's computer: its desktop, its
#: settings and keys, and the Bots that live there.
COMPUTER_SERVERS = frozenset(
    {"kirocrew-computer", "kirocrew-guide", "kirocrew-mate", "kirocrew-secrets"}
)
READY_PREFIX = "KIROCREW_READY:"
PORT_FILE = "lease-gateway.port"
START_SECONDS = 120.0
_STOP_SECONDS = 10.0
_CHUNK = 64 * 1024


def write_settings(home: Path, seed: dict[str, Any]) -> None:
    """Write what the chat brought into ``home``, this process's data folder.

    Goes through the gateway's own writers, so a host that holds hand edits of a
    protected file for review does not hold these.
    """
    from kiro_crew.atomic_write import atomic_write
    from kiro_crew.config import loosening_provenance
    from kiro_crew.config.loader import update_config_locked
    from kiro_crew.owner_only_files import mkdirs_owner_only

    mkdirs_owner_only(home)
    given = seed.get("policy")
    policy: dict[str, Any] = given if isinstance(given, dict) else {}
    for name in POLICY_FILES:
        text = policy.get(name)
        path = home / name
        if not isinstance(text, str):
            continue
        if path.is_file() and path.read_text(encoding="utf-8") == text:
            continue
        with loosening_provenance.endorsing(
            loosening_provenance.leaf_for(path), text.encode("utf-8"), resolving_pending=True
        ):
            atomic_write(path, text, restrict_to_owner=True)
    profiles = policy.get(PROFILES_DIR)
    if isinstance(profiles, dict):
        mkdirs_owner_only(home / PROFILES_DIR)
        for name, text in profiles.items():
            if isinstance(text, str) and _plain_json_name(name):
                atomic_write(home / PROFILES_DIR / name, text, restrict_to_owner=True)
    harness = seed.get("harness")

    def mutate(doc: dict[str, Any]) -> dict[str, Any]:
        agent = doc.setdefault("agent", {})
        if isinstance(harness, str) and harness:
            agent["acp_backend"] = harness
        # The chat's own harness runs with the lease as its boundary and no sandbox
        # inside it. The sessions it opens run the same way where the lease offers none, as a
        # container does; a policy that requires a sandbox still refuses them.
        agent["sandbox_allow_unsandboxed_exec"] = True
        return doc

    update_config_locked(home / "config.json", mutate=mutate)


def _plain_json_name(name: Any) -> bool:
    return (
        isinstance(name, str)
        and name.endswith(".json")
        and name == os.path.basename(name)
        and "\\" not in name
        and not name.startswith(".")
    )


def gateway_env(home: Path, harness: Any) -> dict[str, str]:
    """The gateway's environment: everything it writes stays in ``home``, not in the
    agent's folder (which is the lease's ``HOME``), and it fetches nothing at start that
    a chat on ``harness`` does not use."""
    env = {
        **os.environ,
        "KIROCREW_HOME": str(home),
        "KIRO_HOME": str(home / "kiro"),
        "KIROCREW_WORKSPACE": str(home / "workspace"),
        "KIROCREW_SKIP_MODEL_DOWNLOAD": "1",
        "KIROCREW_SKIP_BROWSER_HARNESS_SETUP": "1",
    }
    if harness != "kas":
        env["KIROCREW_SKIP_KAS_ENGINE_INSTALL"] = "1"
    return env


def pick_port(home: Path) -> int:
    """The port this lease's gateway keeps, so its tools find it again after a restart."""
    path = home / PORT_FILE
    with contextlib.suppress(OSError, ValueError, OverflowError):
        port = int(path.read_text(encoding="utf-8"))
        with socket.socket() as probe:
            if sys.platform != "win32":
                # As the gateway binds it: connections the last one closed keep the port
                # for a minute, which is no other listener. On Windows the option would
                # take a port that is in use, and a plain bind passes over them.
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", port))
            return port
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    path.write_text(str(port), encoding="utf-8")
    return port


def gateway_argv(port: int) -> list[str]:
    from kiro_crew import platform_compat

    # Safe-path: the lease's folder is the working directory, and is the agent's.
    return platform_compat.isolated_python_argv(
        "-P",
        "-m",
        "kiro_crew",
        "gateway",
        "--headless",
        "--no-tunnel",
        "--port",
        str(port),
        "--json-ready",
        executable=sys.executable,
    )


def own_servers() -> dict[str, dict[str, Any]]:
    """Kiro Crew's own tool servers as this lease starts them, by name."""
    from kiro_crew.agent import _kirocrew_mcp_invocation
    from kiro_crew.mcp_discovery_managed import _MANAGED_SERVER_SUBCOMMANDS

    out: dict[str, dict[str, Any]] = {}
    for name, subcommand in _MANAGED_SERVER_SUBCOMMANDS.items():
        if name not in COMPUTER_SERVERS:
            command, args = _kirocrew_mcp_invocation(subcommand)
            out[name] = {"command": command, "args": list(args)}
    return out


async def _forward(socket_path: str, port: int) -> asyncio.base_events.Server:
    """Listen on ``socket_path`` and copy each connection to the gateway's port."""

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            up_reader, up_writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            writer.close()
            return
        await splice(reader, writer, up_reader, up_writer)

    from kiro_crew.kirocrew_server.sandboxes.session_mcp import bound_unix_socket

    with contextlib.suppress(FileNotFoundError):
        os.unlink(socket_path)
    sock = bound_unix_socket(socket_path)
    os.chmod(socket_path, 0o600)
    return await asyncio.start_unix_server(serve, sock=sock)


async def run(home: Path, socket_path: str, seed: dict[str, Any], gone: asyncio.Event) -> int:
    from kiro_crew.config.loader import read_local_secret

    await asyncio.to_thread(write_settings, home, seed)
    port = pick_port(home)
    sign_in = seed.get("sign_in") or {}
    listener = SignInListener(
        str(sign_in.get("connect") or ""),
        str(sign_in.get("key") or ""),
        check=sign_in.get("any_process") is not True,
    )
    await listener.start()
    log = open(home / "lease-gateway.log", "ab")  # noqa: SIM115 -- the gateway's, for its life
    proc = await asyncio.create_subprocess_exec(
        *gateway_argv(port),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=log,
        env=direct(gateway_env(home, seed.get("harness"))),
        limit=1 << 20,
    )
    log.close()
    listener.root = proc.pid
    assert proc.stdout is not None
    ended = asyncio.ensure_future(proc.wait())
    left = asyncio.ensure_future(gone.wait())
    forwarder: Optional[asyncio.base_events.Server] = None

    async def ready() -> dict[str, Any]:
        assert proc.stdout is not None
        while line := await proc.stdout.readline():
            text = line.decode("utf-8", "replace").strip()
            if text.startswith(READY_PREFIX):
                doc = json.loads(text[len(READY_PREFIX) :])
                return doc if isinstance(doc, dict) else {}
        raise RuntimeError("the gateway ended before it was ready")

    async def drain() -> None:
        assert proc.stdout is not None
        while await proc.stdout.read(_CHUNK):
            pass

    starting = asyncio.ensure_future(asyncio.wait_for(ready(), START_SECONDS))
    drained: Optional[asyncio.Future[None]] = None
    try:
        await asyncio.wait({starting, left}, return_when=asyncio.FIRST_COMPLETED)
        if not starting.done():
            return 0
        doc = starting.result()
        drained = asyncio.ensure_future(drain())
        bound = int(doc.get("port") or port)
        if socket_path:
            forwarder = await _forward(socket_path, bound)
        hello = {
            "port": bound,
            "home": str(home),
            "secret": await asyncio.to_thread(read_local_secret, bound),
            "servers": await asyncio.to_thread(own_servers),
            "sign_in_base": listener.base,
        }
        print(json.dumps(hello), flush=True)
        await asyncio.wait({ended, left}, return_when=asyncio.FIRST_COMPLETED)
        return 0 if left.done() else 1
    except (RuntimeError, asyncio.TimeoutError) as exc:
        print(json.dumps({"error": str(exc) or "the gateway did not start in time"}), flush=True)
        return 1
    finally:
        listener.close()
        if forwarder is not None:
            forwarder.close()
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(asyncio.shield(ended), _STOP_SECONDS)
            except asyncio.TimeoutError:
                from kiro_crew import platform_compat

                await asyncio.to_thread(platform_compat.kill_process_tree, proc.pid)
        for task in (starting, left, drained):
            if task is not None:
                task.cancel()
        await asyncio.gather(
            *(t for t in (starting, left, drained) if t is not None), return_exceptions=True
        )


async def _main(home: Path, socket_path: str, seed: dict[str, Any]) -> int:
    loop, gone = asyncio.get_running_loop(), asyncio.Event()

    def wait_for_host() -> None:
        # Nothing more is sent: the read returns when the session host goes away.
        with contextlib.suppress(OSError, ValueError):
            while sys.stdin.buffer.read(_CHUNK):
                pass
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(gone.set)

    threading.Thread(target=wait_for_host, daemon=True).start()
    if sys.platform != "win32":
        for number in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(number, gone.set)
    return await run(home, socket_path, seed, gone)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="kiro_crew.connected_servers.lease_gateway")
    parser.add_argument("--home", required=True)
    parser.add_argument("--socket", default="")
    args = parser.parse_args(argv)
    home = Path(args.home)
    # Its seed holds the key its sessions' model requests leave with.
    make_process_undumpable()
    # Before anything reads the data folder: this process and the gateway share it.
    os.environ["KIROCREW_HOME"] = str(home)
    try:
        seed = json.loads(sys.stdin.buffer.readline() or b"{}")
    except (ValueError, RecursionError):
        seed = {}
    return asyncio.run(_main(home, args.socket, seed if isinstance(seed, dict) else {}))


if __name__ == "__main__":
    # A daemon thread may still hold stdin's lock when the interpreter ends.
    code = main()
    sys.stdout.flush()
    os._exit(code)
