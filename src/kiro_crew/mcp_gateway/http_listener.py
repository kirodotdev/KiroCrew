"""The loopback MCP front's listening socket, held by the gateway for its whole life.

A KAS session is handed ``http://127.0.0.1:<port>/mcp/<server>`` and a token once.
Were the port ever free (gatewayd exiting, or restarting), another OS user of the
machine could bind it, read the token from the engine's next request and answer the
engine's MCP calls itself. So the token is only ever honoured on a listener that has
been ours without a gap since it was minted: the gateway binds the socket here, hands
it to every gatewayd it spawns (its number on ``--http-listen-fd``: a descriptor from
``pass_fds``, or on Windows ``0``, the duplicate :func:`hand_over` writes to its stdin),
and keeps its own copy open, so the port stays bound while no daemon runs. A gatewayd
handed no socket runs no front at all, and its sessions keep their stubs.

The socket carries neither ``SO_REUSEADDR`` nor ``SO_REUSEPORT``, so while it is open
no other socket can bind ``127.0.0.1:<port>``: on Linux a bind to an address and port
a listening socket holds fails with ``EADDRINUSE`` whatever the newcomer sets, and
``SO_REUSEPORT`` sharing needs both sockets to set it under the same user; on macOS
binding the same address and port needs ``SO_REUSEPORT`` on both. Windows would let a
socket with ``SO_REUSEADDR`` take the port, so there the socket carries
``SO_EXCLUSIVEADDRUSE``, which refuses every other bind. While no daemon
accepts, the kernel completes up to ``listen()``'s backlog of handshakes on it and
holds them; past that, new connection attempts wait in the client's SYN retries. The
new daemon accepts what was held. When none is to follow (sharing was switched off),
the gateway takes each connection itself and closes it, after the one answer the client of
a call already running asks for (:func:`refuse`).

A gatewayd whose hand-over failed (Windows: no data on its stdin) is one handed no socket.
It says so in its pong, and the gateway sends it another duplicate (:func:`duplicate_for`).
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import http.client
import io
import logging
import selectors
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Optional

from kiro_crew import platform_compat
from kiro_crew.platform_compat_native import IS_LINUX, IS_MACOS, IS_WINDOWS

logger = logging.getLogger(__name__)

#: The platforms whose sessions may be served over the front. Positive: a platform
#: not named here keeps its stubs.
SUPPORTED: bool = IS_LINUX or IS_MACOS or IS_WINDOWS
#: The argv flag that names the handed socket's descriptor in gatewayd.
FD_FLAG = "--http-listen-fd"
#: Set in the environment of a gatewayd spawned before the gateway knows which servers it
#: serves: they come in a ``replace-targets`` frame (``gatewayd_fabric.servers_known``).
SERVERS_LATER_ENV = "KIROCREW_MCP_SERVERS_LATER"
LOOPBACK = "127.0.0.1"
#: Handshakes the kernel holds while no daemon accepts (capped by somaxconn).
BACKLOG = 4096
#: The number that names the data on gatewayd's stdin (Windows only).
_STDIN = 0


class _Held:
    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.port = int(sock.getsockname()[1])
        #: The gatewayd pid this gateway spawned serving this socket, 0 before one.
        self.daemon_pid = 0
        #: When that daemon was last stopped for a restart or replaced (:func:`note_cut`).
        self.cut_at: float | None = None
        #: Whether a session start waited for the next daemon and none came (:func:`note_missed`).
        self.missed = False
        #: What closes its connections while no daemon is to come (:func:`refuse`).
        self.refusal: _Refusal | None = None


class _Refusal(threading.Thread):
    """Takes each connection to *sock* and closes it, until :meth:`end`.

    A call the stopped daemon was running is ended first: its client comes back for the
    rest of the answer (``http_front_stream``) and, told nothing, would wait for good. No
    other request is answered, so each fails at once. That one answer needs no token: it
    holds nothing but the id the request itself named.

    A thread that waits in ``select``, as the front has on Windows
    (``http_front_accept``): the event loop would tie the listener to this process there.
    """

    #: The pause after an accept the system refused for want of resources.
    RETRY_SECS = 1.0
    #: How long a client has to send its request's head, and the longest head read.
    HEAD_SECS = 2.0
    HEAD_BYTES = 64 * 1024
    #: Most connections whose head is awaited at once: Windows' ``select`` takes 512
    #: sockets and raises past that. One more is closed unread.
    MAX_HEADS = 256

    def __init__(self, sock: socket.socket) -> None:
        super().__init__(name="mc-mcp-refuse", daemon=True)
        sock.setblocking(False)  # its client may have left by the accept
        self._sock = sock
        self._wake, self._woken = socket.socketpair()
        #: Each connection whose head is still read: what came, and until when it may.
        self._heads: dict[socket.socket, tuple[bytearray, float]] = {}

    def run(self) -> None:
        retry_at = 0.0  # when the listener is waited on again; 0 while it is
        with selectors.DefaultSelector() as waits, self._woken:
            waits.register(self._woken, selectors.EVENT_READ)
            waits.register(self._sock, selectors.EVENT_READ)
            try:
                while True:
                    due = [until for _head, until in self._heads.values()]
                    due += [retry_at] if retry_at else []
                    left = max(0.0, min(due) - time.monotonic()) if due else None
                    ready = {key.fileobj for key, _events in waits.select(left)}
                    if self._woken in ready:
                        return
                    if self._sock in ready and not self._take(waits):
                        waits.unregister(self._sock)
                        retry_at = time.monotonic() + self.RETRY_SECS
                    elif retry_at and time.monotonic() >= retry_at:
                        waits.register(self._sock, selectors.EVENT_READ)
                        retry_at = 0.0
                    for conn in [c for c in self._heads if self._over(c, c in ready)]:
                        waits.unregister(conn)
                        del self._heads[conn]
                        conn.close()
            finally:
                for conn in self._heads:
                    conn.close()

    def _take(self, waits: selectors.BaseSelector) -> bool:
        """Accept one connection; ``False`` when the system has no room for one."""
        try:
            conn = self._sock.accept()[0]
        except (BlockingIOError, ConnectionError):
            return True
        except OSError:
            return False
        if len(self._heads) >= self.MAX_HEADS:
            conn.close()
            return True
        conn.setblocking(False)
        waits.register(conn, selectors.EVENT_READ)
        self._heads[conn] = (bytearray(), time.monotonic() + self.HEAD_SECS)
        return True

    def _over(self, conn: socket.socket, readable: bool) -> bool:
        """Whether *conn* is to be closed now, answered first where a call waits on it."""
        head, until = self._heads[conn]
        if not readable:
            return time.monotonic() >= until
        try:
            data = conn.recv(self.HEAD_BYTES)
            head += data
            if data and b"\r\n\r\n" not in head:
                return len(head) >= self.HEAD_BYTES
            conn.sendall(_cut_call_answer(bytes(head)))
        except BlockingIOError:
            return False
        except (OSError, http.client.HTTPException):
            pass
        return True

    def end(self) -> None:
        self._wake.close()  # the thread's end of the pair turns readable
        self.join()


def _cut_call_answer(head: bytes) -> bytes:
    """The whole HTTP answer to a request with *head* that resumes a cut call, else none."""
    from kiro_crew.mcp_gateway.http_front_stream import answer_event, cut_answer

    line, _, fields = head.partition(b"\r\n")
    if not line.startswith(b"GET "):
        return b""
    answer = cut_answer(http.client.parse_headers(io.BytesIO(fields)).get("Last-Event-ID", ""))
    if answer is None:
        return b""
    body = answer_event(answer)
    return (
        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-cache\r\n"
        b"Connection: close\r\nContent-Length: %d\r\n\r\n%b" % (len(body), body)
    )


#: gatewayd socket path -> the listener this gateway holds for it.
_HELD: dict[str, _Held] = {}


def bind_listener() -> socket.socket:
    """A fresh ``127.0.0.1`` listening socket on a kernel-chosen port, no reuse options."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if IS_WINDOWS:
            exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE")
            sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        sock.bind((LOOPBACK, 0))
        _listen(sock)
    except OSError:
        sock.close()
        raise
    return sock


def _listen(sock: socket.socket) -> None:
    """Listen with room for :data:`BACKLOG` handshakes.

    Windows holds 200 for any plain number and refuses the next client; more is asked for
    with the number negated (``SOMAXCONN_HINT``), which ``socket.listen`` turns into 0. The
    first listen on a socket sets the length there, so the second only matters where the
    first failed.
    """
    if IS_WINDOWS:
        winsock = ctypes.WinDLL("ws2_32")  # type: ignore[attr-defined,unused-ignore]
        winsock.listen(ctypes.c_size_t(sock.fileno()), -BACKLOG)
    sock.listen(BACKLOG)


def spawn_args(socket_path: str) -> tuple[list[str], tuple[int, ...]]:
    """``(argv to add, fds to pass)`` for spawning gatewayd on *socket_path*.

    Binds the listener the first time; empty on a platform not :data:`SUPPORTED`,
    with the Runtime Fabric off (no front, main's command line), or when the bind
    fails (that daemon then runs no front).
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if not SUPPORTED or not runtime_fabric_on():
        return [], ()
    held = _HELD.get(socket_path)
    if held is None:
        try:
            held = _HELD[socket_path] = _Held(bind_listener())
        except OSError:
            return [], ()
    if held.refusal is not None:
        held.refusal.end()
        held.refusal = None
    if IS_WINDOWS:
        return [FD_FLAG, str(_STDIN)], ()
    fd = held.sock.fileno()
    return [FD_FLAG, str(fd)], (fd,)


def launch(argv: list[str], http_argv: list[str], env: dict[str, str]) -> tuple[list[str], int]:
    """``(argv, stdin)`` of the gatewayd that is handed the socket *http_argv* names.

    On Windows a duplicate is made for one process, by pid. A virtual environment's
    ``python.exe`` is a launcher that runs the real interpreter as its child, so the spawn
    would answer the launcher's pid. The real one is started instead, told in *env* which
    environment it belongs to, as ``multiprocessing`` does for the same reason.
    """
    if not IS_WINDOWS:
        return argv + http_argv, subprocess.DEVNULL
    if platform_compat.python_launcher_hops():
        env["__PYVENV_LAUNCHER__"] = argv[0]
        argv = [getattr(sys, "_base_executable"), *argv[1:]]
    return argv + http_argv, subprocess.PIPE


def hand_over(socket_path: str, process: Any) -> None:
    """Windows: write *process* its duplicate of the held socket, and close its stdin.

    Elsewhere the spawn itself passed the socket, and *process* has no stdin pipe. The
    data opens the socket in that one process only.
    """
    pipe, held = getattr(process, "stdin", None), _HELD.get(socket_path)
    if pipe is None:
        return
    try:
        if held is not None:
            pipe.write(held.sock.share(process.pid))  # type: ignore[attr-defined,unused-ignore]
    except OSError:
        logger.warning("gatewayd gets no HTTP listener; new sessions keep stubs", exc_info=True)
    finally:
        with contextlib.suppress(OSError):  # buffered: a daemon already gone fails here
            pipe.close()


def duplicate_for(socket_path: str, daemon_pid: object) -> bytes | None:
    """Windows: a duplicate of the held socket for *daemon_pid*, whose hand-over failed.

    Only for the gatewayd this gateway started on *socket_path*. ``None`` for another, on
    another platform (the spawn itself passes the socket there), or when it cannot be made.
    """
    held = _HELD.get(socket_path)
    if not IS_WINDOWS or held is None or not held.daemon_pid or held.daemon_pid != daemon_pid:
        return None
    try:
        return bytes(held.sock.share(held.daemon_pid))  # type: ignore[attr-defined,unused-ignore]
    except OSError:
        logger.warning("the HTTP listener cannot be handed to gatewayd again", exc_info=True)
        return None


def note_spawned(socket_path: str, daemon_pid: int) -> None:
    """Record that *daemon_pid* was spawned serving this gateway's socket."""
    held = _HELD.get(socket_path)
    if held is not None:
        if held.daemon_pid:
            note_cut(socket_path)
        held.daemon_pid = int(daemon_pid)
        held.missed = False


def note_cut(socket_path: str) -> None:
    """Record that the daemon on *socket_path* stops now for a restart, or was replaced."""
    if (held := _HELD.get(socket_path)) is not None:
        held.cut_at = time.monotonic()


def refuse(socket_path: str) -> None:
    """The daemon on *socket_path* stops now and none follows: a call to it fails at once.

    An engine whose turn still runs would otherwise wait on a connection the kernel holds
    until its own limit (300 s on KAS), and one whose call was cut has none. Ends when a daemon is spawned (:func:`spawn_args`).
    """
    held = _HELD.get(socket_path)
    if held is not None and held.refusal is None:
        held.refusal = _Refusal(held.sock)
        held.refusal.start()


def next_daemon_due(socket_path: str) -> bool:
    """Whether a session start waits for a daemon when none answers on *socket_path* now.

    The watchdog starts the next one within seconds. ``False`` when none follows
    (:func:`refuse`), and from :func:`note_missed` until one is spawned."""
    held = _HELD.get(socket_path)
    return held is not None and held.refusal is None and not held.missed


def note_missed(socket_path: str) -> None:
    """Record that a session start waited for a daemon on *socket_path* and none came."""
    if (held := _HELD.get(socket_path)) is not None:
        held.missed = True


def cut_ago(socket_path: str) -> float:
    """Seconds since that daemon was last stopped for a restart or replaced; inf for never.

    0 while it is gone: one that died is replaced only some seconds later."""
    held = _HELD.get(socket_path)
    if held is None:
        return float("inf")
    if held.daemon_pid and not platform_compat.pid_exists(held.daemon_pid):
        return 0.0
    return float("inf") if held.cut_at is None else time.monotonic() - held.cut_at


def held_port(socket_path: str) -> int:
    """The port of the listener held for *socket_path*, or 0 when none is held."""
    held = _HELD.get(socket_path)
    return held.port if held is not None else 0


def serving_daemon(socket_path: str) -> int:
    """The pid of the gatewayd spawned with the held socket, or 0."""
    held = _HELD.get(socket_path)
    return held.daemon_pid if held is not None else 0


def adopt_handed(fd: int) -> Optional[socket.socket]:
    """The listening socket gatewayd was handed as *fd*, or ``None`` when it is not one.

    Only a TCP socket listening on ``127.0.0.1`` is taken (bound there, where the kernel
    cannot say whether it listens: macOS). A socket that fails the checks is closed; an fd
    that is not a socket is refused and left as it is. Either way no front runs.
    """
    if fd < 0:
        return None
    try:
        if IS_WINDOWS and fd == _STDIN:
            # To its end: the gateway closes the pipe behind the data, or by exiting.
            return adopt_shared(sys.stdin.buffer.read())
        sock = socket.socket(fileno=fd)
    except (OSError, ValueError):
        return None
    return _checked(sock)


def adopt_shared(data: bytes) -> Optional[socket.socket]:
    """Windows: the listener *data* duplicates for this process, or ``None``; checked alike."""
    try:
        sock = _open_shared(data)
    except (OSError, ValueError):
        return None
    return _checked(sock)


def _open_shared(data: bytes) -> socket.socket:
    return socket.fromshare(data)  # type: ignore[attr-defined,unused-ignore,no-any-return]


def _checked(sock: socket.socket) -> Optional[socket.socket]:
    """*sock* when it listens on loopback (:func:`adopt_handed`), else ``None``, closed."""
    try:
        try:
            listening = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
        except OSError as exc:
            # macOS refuses the option. The fence is the three checks below; the front's
            # start listens on the socket, and nothing is accepted here.
            if exc.errno != errno.ENOPROTOOPT:
                raise
            listening = 1
        ok = (
            sock.family == socket.AF_INET
            and sock.type == socket.SOCK_STREAM
            and sock.getsockname()[0] == LOOPBACK
            and bool(listening)
        )
    except OSError:
        ok = False
    if not ok:
        sock.close()
        return None
    # ``pass_fds`` made it inheritable in this process; no child of gatewayd (a
    # backend is third-party code) may get a listener it could accept on.
    sock.set_inheritable(False)
    return sock
