"""A relayed stdio MCP server's first two answers, sent from the package's ``__init__``.

An agent engine starts a session's servers a few at a time and holds the session until
each has listed its tools. The relay (``mcp_listing_relay``) already lets a server
answer ``initialize`` and ``tools/list`` with the lists its gateway built, but it runs
from the server's entry, after that has imported ``platform_compat``. About 120 ms of each server's start goes to
imports the two answers never use, and the engine's slots wait on it.

So on Linux the package's ``__init__`` calls :func:`run` first, for a ``python -m
kiro_crew mcp-<name>`` or ``kirocrew mcp-<name>`` launch whose environment names a
session, a session token and a gateway port. It asks the gateway on the same route, with
the same credential and the same two stamps as ``mcp_listing_relay.fetch_listing``,
answers the two requests with the same bytes, and then waits for the first real request
in ``mcp_light_wait``, the state ``mcp_listing_relay.wait_lightly`` hands over: by
running its own command line again where it can, else in place. The entry resumes from
that state when the first request comes (``mcp_listing_relay.resume_after_light_wait``).

Anything this path is not sure of returns before stdin is read, and the entry then
starts as it always has: another platform, another launch, a root process, a stderr
that is the gateway log, a held pickup, no credential, a gateway with no list, a frame
it does not read exactly. Only the standard library, ``kiro_crew.config.paths``,
``mcp_listing_relay`` (whose start-up imports are the standard library) and
``mcp_light_wait`` load here.
"""

from __future__ import annotations

import os
import sys

TYPE_CHECKING = False  # typing.TYPE_CHECKING without importing typing on the start path
if TYPE_CHECKING:
    from typing import Any

#: The servers whose gateway can list for them: ``mcp_entry.EARLY_ANSWERS``'s names,
#: repeated because ``mcp_entry`` loads the configuration (``test_mcp_relay_first``
#: holds the two equal).
COMMANDS = frozenset(
    ("mcp-core", "mcp-cron", "mcp-dashboard", "mcp-guide", "mcp-mate", "mcp-panel", "mcp-work")
)
#: ``agent_ipc_wire.PICKUP_ENV``, repeated for the same reason (same test).
PICKUP_ENV = "KIROCREW_IPC_PICKUP"
#: ``platform.tree_liveness``'s marker and lock names (same test).
TREE_MARKER = ".kirocrew-tree"
LIVENESS_LOCK = ".kirocrew-live.lock"
#: Each loopback address :func:`dial_host` can ask, and the two bind addresses that
#: cover it (``instances.run_marker._LOOPBACK_FAMILY_BINDS``, same test).
_FAMILY_BINDS = {"127.0.0.1": ("127.0.0.1", "0.0.0.0"), "::1": ("::1", "::")}
_HEADER = b"Content-Length: "


def run() -> None:
    """Relay both answers and wait for the first request, or return having read nothing.

    Never raises: a failure before stdin is read leaves the start-up to the entry; one
    after the first answer is out still hands the wait its state, so ``initialize`` is
    never answered twice.
    """
    waited = sys.modules.get("kiro_crew.mcp_light_wait")
    command = None if getattr(waited, "resumed", None) is not None else _command()
    if command is None:
        return  # a process the light wait resumed into, or one this path is not for
    try:
        relayed = _fetch(command)
    except Exception:  # noqa: BLE001 - every failure is the entry's ordinary start
        return
    if relayed is not None:
        _answer_and_wait(command, *relayed)


def _command() -> str | None:
    """The server this process was launched as, where this path may relay for it."""
    argv = sys.argv
    if sys.platform != "linux" or len(argv) != 2 or argv[1] not in COMMANDS:
        # shortcut: Linux only, as mcp_listing_relay.wait_lightly; macOS and Windows keep
        # the entry's relay. Open them once the whole-chat rig has run there.
        return None
    command = argv[1]
    orig = list(getattr(sys, "orig_argv", ()))
    # A read of how this process was launched, not a launch: __package__ is "kiro_crew".
    launched = orig[-3:] == ["-m", __package__, command] or (
        os.path.basename(argv[0]) == "kirocrew" and orig[-1:] == [command]
    )
    env = os.environ
    port = env.get("KIROCREW_PORT") or env.get("KIROCREW_BOUND_PORT") or ""
    geteuid = getattr(os, "geteuid", None)  # absent on Windows, which returned above
    if (
        not launched
        or getattr(sys, "frozen", False)
        or geteuid is None
        or geteuid() == 0  # the entry's root-run refusal reads this case
        or env.get(PICKUP_ENV)
        or not env.get("KIROCREW_SESSION_KEY")
        or not port.isdigit()
        or not 1 <= int(port) <= 65535
    ):
        return None
    return command


def _fetch(command: str) -> tuple[dict, list, float] | None:
    """``mcp_listing_relay.fetch_listing``'s request and checks, over ``http.client``."""
    from kiro_crew.mcp_no_openssl import keep_openssl_out

    keep_openssl_out()  # first, as the package's __init__ orders it: http.client imports ssl
    import http.client
    import json
    import socket
    import time
    import urllib.parse

    from kiro_crew import mcp_listing_relay as relay
    from kiro_crew.config import paths

    env = os.environ
    session_key, token = env.get("KIROCREW_SESSION_KEY", ""), env.get(relay.SESSION_TOKEN_ENV, "")
    port = relay._env_port()
    if not session_key or not token or port is None:
        return None
    home = paths.config_dir()
    if _stderr_is(home / "gateway.log"):
        return None  # detached: the full CLI owns that shape
    started = time.perf_counter()
    host = dial_host(port)
    secret = local_secret(port, str(home), host)
    code, place = relay.code_stamp(), relay.place_stamp()
    if not secret or not code or not place:
        return None
    query = urllib.parse.urlencode(
        {relay.LISTING_PARAM: command, relay.CODE_PARAM: code, relay.PLACE_PARAM: place}
    )
    conn = http.client.HTTPConnection(host, port, timeout=relay.RELAY_FETCH_TIMEOUT_SECS)
    # The address as bytes: ``getaddrinfo`` encodes a str host with the ``idna``
    # codec, whose import (``stringprep``) costs each server about 0.2 MB.
    # ``_create_connection`` is the hook ``HTTPConnection.connect`` dials through;
    # typeshed omits it, and types the host as str though ``getaddrinfo`` takes bytes.
    conn._create_connection = lambda address, *a, **kw: socket.create_connection(  # type: ignore[attr-defined]
        (host.encode("ascii"), address[1]), *a, **kw  # type: ignore[arg-type]
    )
    try:
        conn.request(
            "GET",
            f"/api/session-tool-policy?{query}",
            headers={
                "X-Internal-Secret": secret,
                "X-Session-Key": session_key,
                "X-Session-Token": token,
            },
        )
        resp = conn.getresponse()
        status = resp.status
        answer = json.loads(resp.read()) if status == 200 else None
    except Exception as exc:  # noqa: BLE001 - asked and got no list, as fetch_listing reads it
        why = relay._TIMED_OUT if isinstance(exc, TimeoutError) else type(exc).__name__
        return _asked_without_a_list(command, why, started)
    finally:
        conn.close()
    if status != 200:
        return _asked_without_a_list(command, f"the gateway answered {status}", started)
    listing = answer.get(relay.LISTING_KEY) if isinstance(answer, dict) else None
    if not isinstance(listing, dict):
        return _asked_without_a_list(command, "the gateway answered no listing", started)
    initialize, tools = listing.get("initialize"), listing.get("tools")
    if not isinstance(initialize, dict) or not isinstance(tools, list):
        local = listing.get(relay.LOCAL_KEY)
        why = f"gateway: {local}" if isinstance(local, str) and local else "a malformed listing"
        return _asked_without_a_list(command, why, started)
    return initialize, tools, (time.perf_counter() - started) * 1000


def _asked_without_a_list(
    command: str, why: str, started: float
) -> tuple[dict, list, float] | None:
    """Record the request sent as this process's one relay attempt, answered *why*.

    ``mcp_listing_relay.relay_before_boot`` then finds the attempt made and asks no
    second time, the server builds its own list, and ``report_outcome`` logs *why* once.
    Returns ``None``, :func:`_fetch`'s answer for no list.
    """
    import time

    from kiro_crew import mcp_listing_relay as relay

    outcome = relay._OUTCOME
    outcome.made = True
    outcome.command = command
    outcome.fallback = why
    outcome.fetch_ms = (time.perf_counter() - started) * 1000
    outcome.frames = None
    return None


def _stderr_is(path: os.PathLike[str] | str) -> bool:
    """``mcp_entry._stderr_is``."""
    try:
        a, b = os.fstat(2), os.stat(path)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def dial_host(port: int) -> str:
    """``loopback_http.loopback_dial_host(port)``, repeated: that module imports
    ``urllib.request``, which this start path does not load (same test).

    ``::1`` when the gateway exported ``KIROCREW_BOUND_HOST=::1`` with *port* as its
    ``KIROCREW_BOUND_PORT``, else ``127.0.0.1``.
    """
    bound_port = os.environ.get("KIROCREW_BOUND_PORT", "").strip()
    if (
        os.environ.get("KIROCREW_BOUND_HOST", "").strip() == "::1"
        and bound_port.isdigit()
        and int(bound_port) == int(port)
    ):
        return "::1"
    return "127.0.0.1"


def local_secret(port: int, home: str, host: str) -> str:
    """``config.loader_locations.read_local_secret(port, dial_host=host)``.

    The same files in the same order, read the way that function reads them on Linux:
    a listener entry of *host*'s family (``127.0.0.1`` / ``0.0.0.0``, or ``::1`` /
    ``::``) first; none at all when another listener's entry exists on this port, or
    ``run/`` cannot be listed; then the port's entry, then the data home's
    ``.local_secret``. ``test_mcp_relay_first`` holds the two equal over each case.
    """
    run_dir = os.path.join(home, "run")
    listeners = {
        secret
        for bind in _FAMILY_BINDS[host]
        if (
            secret := _read(
                os.path.join(run_dir, f"gateway-{port}-{bind.replace(':', '_')}.secret")
            )
        )
    }
    if listeners:
        return sorted(listeners)[0]
    if os.path.isdir(run_dir):
        prefix = f"gateway-{port}-"
        try:
            with os.scandir(run_dir) as entries:
                if any(
                    e.name.startswith(prefix) and e.name.endswith(".secret") and e.is_file()
                    for e in entries
                ):
                    return ""
        except OSError:
            return ""
    return _read(os.path.join(run_dir, f"gateway-{port}.secret")) or _read(
        os.path.join(home, ".local_secret")
    )


def _read(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            return handle.read().decode("utf-8").strip()
    except (OSError, ValueError):
        return ""


def _answer_and_wait(command: str, initialize: dict, tools: list, fetch_ms: float) -> None:
    """Answer ``initialize`` and ``tools/list`` from stdin's buffer, then wait light."""
    import json

    from kiro_crew import mcp_light_wait as light

    try:
        if sys.stdin.fileno() != 0 or sys.stdout.fileno() != 1:
            return
        buffer: Any = sys.stdin.buffer
    except (AttributeError, OSError, ValueError):
        return
    framing = None
    init = None
    listed = False
    while True:
        try:
            held = buffer.peek(light.MAX_FRAME_BYTES)  # waits when the buffer is empty
        except (OSError, ValueError):
            break
        if framing is None:
            framing = _framing_of(held)
            if framing is None:
                return  # nothing read: the entry reads it as it always has
        frame = light.one_frame(held, framing)
        message: Any = frame[1] if frame else None
        method = _request(message)
        try:
            if method == "initialize" and init is None:
                buffer.read(frame[0])
                init = message.get("params", {})  # read: the entry must not answer it again
                _write(
                    json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": initialize}),
                    framing,
                )
            elif method == "notifications/initialized" and init is not None:
                buffer.read(frame[0])
            elif method == "tools/list" and init is not None and not _caller_named(message):
                buffer.read(frame[0])
                _write(
                    json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {"tools": tools}}),
                    framing,
                )
                listed = True
                break
            else:
                break  # left unread, for the wait or the entry
        except OSError:
            break  # a client gone mid-answer: the wait meets the closed pipes and ends

    if init is None:
        return
    state = {
        "pid": os.getpid(),
        "command": command,
        "framing": framing,
        "init": init,
        "listed": listed,
        "fetch_ms": fetch_ms,
        "sandbox": bool(os.environ.get("KIROCREW_SANDBOX_ACTIVE")),
        "lock": _hold_tree_lock(),
    }
    os.environ[light.ENV] = json.dumps(state)
    if _buffer_empty(buffer):
        # As mcp_listing_relay.wait_lightly: the same pid, pipes and command line, holding
        # only what the light wait holds. Returns only where the exec failed.
        if state["lock"] >= 0:
            os.set_inheritable(state["lock"], True)
        from kiro_crew import inherited_signal_ignores

        try:
            sys.stdout.flush()
            # Nothing released an inherited ignore yet (the entry does that later), so
            # this keeps them as they came; the wrap is the rule for every restart.
            with inherited_signal_ignores.kept_across_exec():
                # This process's own interpreter and command line, run again; no shell
                # parses them and no peer chose them.
                # nosemgrep: python.lang.security.audit.dangerous-os-exec-tainted-env-args.dangerous-os-exec-tainted-env-args
                os.execve(sys.executable, list(sys.orig_argv), dict(os.environ))
        except OSError:
            if state["lock"] >= 0:
                os.set_inheritable(state["lock"], False)
    light.run_from_package()  # a byte already read, or no exec: wait in place


def _framing_of(held: bytes) -> str | None:
    """The framing the client's first frame sets, where ``one_frame`` can read it."""
    if held.startswith(_HEADER):
        return "content-length"
    return "bare" if held.lstrip()[:1] == b"{" else None


def _request(message: object) -> str | None:
    """*message*'s method, for a plain request or notification ``mcp_light_wait`` reads.

    The envelope ``mcp_light_wait.kind`` accepts, with a request id that is a string or
    an int, as ``wire_envelopes.validate_jsonrpc_request`` takes it.
    """
    from kiro_crew import mcp_light_wait as light

    if not isinstance(message, dict) or not light._ENVELOPE_KEYS.issuperset(message):
        return None
    method, params = message.get("method"), message.get("params", {})
    if (
        message.get("jsonrpc") != "2.0"
        or not isinstance(method, str)
        or not isinstance(params, dict)
    ):
        return None
    if "id" in message:
        req_id = message["id"]
        if not (isinstance(req_id, str) or type(req_id) is int) or method.startswith(
            "notifications/"
        ):
            return None
    elif not method.startswith("notifications/"):
        return None
    return method


def _caller_named(message: dict) -> bool:
    """A ``tools/list`` a gateway stamped with a caller: the loop answers it."""
    from kiro_crew.mcp_listing_relay import CALLER_META_KEY

    meta = message.get("params", {}).get("_meta")
    return isinstance(meta, dict) and CALLER_META_KEY in meta


def _write(body: str, framing: str) -> None:
    """``mcp_shared_wire._write_frame``'s bytes for *body*, written whole to fd 1."""
    payload = body.encode("utf-8")
    if framing == "content-length":
        payload = b"Content-Length: %d\r\n\r\n" % len(payload) + payload
    else:
        payload += b"\n"
    view = memoryview(payload)
    while view:
        view = view[os.write(1, view) :]


def _hold_tree_lock() -> int:
    """``tree_liveness.hold_running_tree_lock``'s shared hold, as a descriptor, or -1."""
    import fcntl

    tree = os.path.realpath(sys.prefix)
    if not os.path.isfile(os.path.join(tree, TREE_MARKER)):
        return -1
    try:
        fd = os.open(os.path.join(tree, LIVENESS_LOCK), os.O_RDWR | os.O_CLOEXEC)
    except OSError:
        return -1
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return -1
    return fd


def _buffer_empty(buffer: object) -> bool:
    """``mcp_listing_relay._stdio_handed_over``'s peek: no byte read off the pipe yet."""
    try:
        was_blocking = os.get_blocking(0)
    except OSError:
        return False
    try:
        os.set_blocking(0, False)
        try:
            held = buffer.peek(1)  # type: ignore[attr-defined]
        except BlockingIOError:
            held = b""
        except (OSError, ValueError):
            return False
    finally:
        try:
            os.set_blocking(0, was_blocking)
        except (OSError, ValueError):
            pass
    return not held
