"""Hold a stdio MCP server's process only while a session is using it.

``python -I -S kas_mcp_lazy.py --mode session [--idle SECS] -- COMMAND [ARG...]``

KAS starts every declared stdio MCP server when a session starts and keeps it until
the session closes, so an idle chat holds a browser server, a thought-history
server and the rest it never calls. KAS starts this launcher in their place
(:mod:`kiro_crew.acp.kas_mcp_lazy_launch`). It runs the server, relays the
handshake, and then lets the server go while nothing depends on its process:

* ``initialize`` and ``notifications/initialized`` are recorded. When the server
  has to run again, the recorded handshake is replayed to the new process and its
  answer is kept here, so KAS sees one server for the whole session. A server
  that answers ``server/discover`` (the stateless protocol, where every request
  carries its own client description) has that request as its handshake instead.
* ``subscriptions/listen`` (the stateless protocol's notification stream) is an
  open request with no answer until the stream ends. It does not keep the process
  alive: it is sent again to a restarted process, whose acknowledgement is not
  relayed a second time, and KAS keeps its one stream.
* A list request (``tools/list``, ``prompts/list``, ``resources/list``,
  ``resources/templates/list``) is answered from the last answer the server gave
  to the same request, until the server says that list changed.
* ``ping`` and ``logging/setLevel`` are answered here while no process runs; the
  level is replayed to the next process.
* Any other request starts the server again first and is then relayed.

When the process may go (``--mode session``, the one mode): the server may keep
state between calls (a browser, a thought history, a memo). Before the first such
request the process holds nothing but the handshake, so it is stopped once the
session has been quiet for ``--idle`` seconds, once: a server started again after that
stop stays, or one that indexes its workspace on start would do it over and over. After
the first such request it stays until the session ends too, exactly as before. ``--mode shared``, which a
declaration an engine already holds may still name, runs as ``session``.

With ``--cache DIR --key KEY`` (the launch module passes both, KEY a digest of the
declaration) the handshake answer and the list answers are also written to
``DIR/KEY.json``, for the declaration's list generation (``--gen``) and a session
start's ask. Nothing is answered from that file: the directory is writable from
inside the agent sandbox, so every handshake and first list waits for the server.
``--verify`` and ``--handshake``, which a declaration an engine already holds may
still name, are accepted and change nothing (:data:`_VALUED_OPTIONS`).

Starts are taken in turns: at most :data:`START_CAP` servers of one engine process
(this launcher's parent) are between their start and their handshake answer at
once, counted with lock files under ``DIR/starts`` (``flock``, ``msvcrt.locking`` on
Windows). An engine process that starts every server of 99 sessions at once otherwise
ran out of process ids (``spawn ... EAGAIN``). A start holds its turn for at most
:data:`_SLOT_HOLD_SECS`: servers stuck in their handshake must not hold up another
chat's healthy one. The server keeps starting without it.

The server command runs as the declaration names it: an ``npx`` or ``uvx`` server
starts through its launcher, which picks the package against settings and
registry state only it reads.

A server that exits on its own ends this launcher with the server's exit status,
so KAS sees the same failure it saw without it. Only a stop this launcher chose
is hidden. The server runs in a process group of its own, which a stop signals as
a whole (``npx`` runs the server as a grandchild); a signal to this launcher stops
the server first. On Windows each run of the server is held in a job object
(:class:`_WindowsJob`): a stop ends everything in it, a grandchild whose parent has
gone included, and so does the end of this launcher, however it ends. Where no job can
be made the tree is ended with ``taskkill /T``, started from the full path
``--taskkill PATH`` names (the launch module resolves it from the system directory): a
bare name would be looked up in the current directory first. Without either only the
server's own process is ended.

Standard library only, and run as a file with ``-I -S``: one of these runs per
session per server, so it must not import the package or ``site``.

While its server runs, a launcher with a cache also listens on a socket under
``DIR/live`` (POSIX only). A connection there asks the server every list again now
and is answered ``1`` once the answers are in the file, ``0`` when there was
nothing to ask. A session start asks before it declares the server
(``kiro_crew.acp.kas_mcp_list_ask``), so a new session is declared with the lists
the server has at that moment.
"""

from __future__ import annotations

import importlib
import json
import os
import queue
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable

#: Requests whose answer depends only on the server's code and launch, not on any
#: call a session made, so a recorded answer can stand in for a stopped process.
LIST_METHODS = frozenset(
    {"tools/list", "prompts/list", "resources/list", "resources/templates/list"}
)
#: The notification that makes a recorded list stale, per list method.
_LIST_CHANGED = {
    "notifications/tools/list_changed": ("tools/list",),
    "notifications/prompts/list_changed": ("prompts/list",),
    "notifications/resources/list_changed": ("resources/list", "resources/templates/list"),
}
#: Requests that start no state in the server: they never pin a ``session`` server.
_STATELESS_REQUESTS = LIST_METHODS | {
    "initialize",
    "ping",
    "logging/setLevel",
    "server/discover",
    "subscriptions/listen",
}
#: The requests that open a server for a client: replayed to a restarted process.
_HANDSHAKES = frozenset({"initialize", "server/discover"})
#: How often a running server is asked again for the lists it did not declare
#: ``listChanged`` for (``--recheck``, seconds), and a change announced to the sessions
#: it serves. A new session does not wait for this:
#: its start asks a running launcher on its socket (:class:`_AskSocket`). A recheck
#: every second costs a list request per running server per second, and still leaves
#: the first chat after a change on the old list.
LIST_RECHECK_SECS = 30.0
#: The directory under the cache that holds the sockets of launchers whose server runs.
LIVE_DIR = "live"
#: How many leading characters of the key name a launcher's socket (``KEY16.PID``).
LIVE_KEY_CHARS = 16
#: The longest socket path bound (``sun_path`` is 104 bytes on macOS, 108 on Linux).
_SOCKET_PATH_MAX = 100
#: How long an ask waits for the server's list answers.
_ASK_ANSWER_SECS = 5.0


def _names_unknown_tool(msg: dict[str, Any]) -> bool:
    """Whether a server's answer says the called tool does not exist."""
    error = msg.get("error")
    if isinstance(error, dict) and "unknown tool" in str(error.get("message", "")).lower():
        return True
    result = msg.get("result")
    if isinstance(result, dict) and result.get("isError") is True:
        for part in result.get("content") or ():
            if isinstance(part, dict) and "unknown tool" in str(part.get("text", "")).lower():
                return True
    return False


_CANCELLED = "notifications/cancelled"
_LISTEN = "subscriptions/listen"
_LISTEN_ACK = "notifications/subscriptions/acknowledged"
#: The idle time and the requests that pin nothing of a ``session`` server, also the
#: rule gatewayd stops an idle per-chat copy by (``mcp_gateway.http_per_chat``).
SESSION_IDLE_SECS = 20.0
STATELESS_REQUESTS = _STATELESS_REQUESTS
#: How long a restarted server may take to answer the replayed ``initialize``.
_REPLAY_TIMEOUT_SECS = 120.0
#: How long a stopped server gets to exit on its own after its stdin closes.
_STOP_GRACE_SECS = 2.0
#: Bytes queued for one server's stdin (the line being written counts) past which a
#: line is refused, as with stdin gone; one longer line is still taken alone.
_WRITE_QUEUE_CAP = 8 << 20
#: What a held client line costs beside its own bytes, so a flood of short ones is
#: bounded too (:class:`_Lines`).
_LINE_COST = 256
#: What a launcher keeps of its server's list answers, in memory and in its file: how
#: many (KAS asks four lists; paging adds one per page), a key's length, and the JSON
#: bytes of one answer and of all of them. The values of
#: ``mcp_gateway.per_chat_record``, which this file cannot import (a test pins them).
#: An answer past one of them is relayed and not kept, so it is never asked again.
MAX_LISTS = 32
MAX_LIST_KEY_BYTES = 4 << 10
MAX_ANSWER_BYTES, MAX_RECORD_BYTES = 1 << 20, 2 << 20
_SHIM_ID_PREFIX = "kirocrew-lazy-"
#: What an answer owed to this launcher's own list request is for, before the list key.
_REFRESH = "\0refresh\0"
#: How long a server still running when this launcher ends gets after SIGTERM.
_END_GRACE_SECS = 1.0
_JSONRPC_INTERNAL_ERROR = -32603
#: The ``list_changed`` notification that announces a new answer to a list method.
_CHANGED_NOTE = {m: note for note, methods in _LIST_CHANGED.items() for m in methods}
#: The longest a start waits for a turn before it goes ahead without one.
_SLOT_WAIT_SECS = 60.0
_SLOT_POLL_SECS = 0.1
#: The longest a start keeps its turn while its handshake is unanswered.
_SLOT_HOLD_SECS = 10.0
#: How many servers of one engine process may be starting at once.
START_CAP = 4

try:
    import fcntl
except ImportError:  # Windows: a turn is a byte locked with ``msvcrt`` there.
    fcntl = None  # type: ignore[assignment]
try:
    msvcrt: Any = importlib.import_module("msvcrt")
except ImportError:
    msvcrt = None


def _lock_turn(fd: int) -> bool:
    """Take the turn file *fd* is open on, without waiting; False while another holds it."""
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


def _unlock_turn(fd: int) -> None:
    """Windows frees a closed file's locks when it gets to it, so free this one first."""
    if fcntl is None and msvcrt is not None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


#: ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK``, as in
#: ``kas_env_shim``: the job ends its members when its last handle closes, and a server
#: that asks for ``CREATE_BREAKAWAY_FROM_JOB`` may still detach a process.
_JOB_LIMITS = 0x2000 | 0x0800
#: ``JobObjectExtendedLimitInformation``, the information class of the struct.
_JOB_EXTENDED_LIMITS = 9
_CREATE_SUSPENDED = 0x00000004


def _job_limits() -> Any:
    """``JOBOBJECT_EXTENDED_LIMIT_INFORMATION`` holding :data:`_JOB_LIMITS`.

    A copy of ``platform_compat_native._JobObjectExtendedLimitInformation`` (this file
    imports nothing of the package). ``ctypes`` is imported here: only Windows needs it.
    """
    import ctypes
    from ctypes import wintypes

    class _Basic(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _Extended(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _Basic),
            ("IoInfo", ctypes.c_ulonglong * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    info = _Extended()
    info.BasicLimitInformation.LimitFlags = _JOB_LIMITS
    return info


def _windows_apis() -> tuple[Any, Any]:
    """``(kernel32, ntdll)`` with the signatures :class:`_WindowsJob` calls."""
    import ctypes

    load = ctypes.WinDLL  # type: ignore[attr-defined]
    kernel32, ntdll = load("kernel32", use_last_error=True), load("ntdll")
    handle, integer = ctypes.c_void_p, ctypes.c_int
    kernel32.CreateJobObjectW.argtypes = [handle, ctypes.c_wchar_p]
    kernel32.CreateJobObjectW.restype = handle
    kernel32.SetInformationJobObject.argtypes = [handle, integer, handle, ctypes.c_uint32]
    kernel32.SetInformationJobObject.restype = integer
    kernel32.AssignProcessToJobObject.argtypes = [handle, handle]
    kernel32.AssignProcessToJobObject.restype = integer
    kernel32.TerminateJobObject.argtypes = [handle, ctypes.c_uint32]
    kernel32.TerminateJobObject.restype = integer
    kernel32.CloseHandle.argtypes = [handle]
    kernel32.CloseHandle.restype = integer
    ntdll.NtResumeProcess.argtypes = [handle]
    ntdll.NtResumeProcess.restype = ctypes.c_long
    return kernel32, ntdll


class _WindowsJob:
    """The Windows job one run of the server lives in, with everything it starts.

    The server is created suspended (:data:`_CREATE_SUSPENDED`), put in the job and
    then let run, so nothing it starts is outside. The handle is this process's alone
    and is never inherited, so the kernel ends the job when this launcher ends.
    """

    def __init__(self, kernel32: Any, ntdll: Any, handle: int) -> None:
        self.kernel32, self.ntdll, self.handle = kernel32, ntdll, handle

    @classmethod
    def make(cls) -> _WindowsJob | None:
        """A new empty job, or ``None`` where one cannot be made."""
        try:
            import ctypes

            kernel32, ntdll = _windows_apis()
            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                return None
            info = _job_limits()
            if not kernel32.SetInformationJobObject(
                handle, _JOB_EXTENDED_LIMITS, ctypes.byref(info), ctypes.sizeof(info)
            ):
                kernel32.CloseHandle(handle)
                return None
            return cls(kernel32, ntdll, handle)
        except Exception:
            # Containment only: a host that cannot make the job still runs the server.
            return None

    def hold(self, process: int) -> bool:
        """Put the suspended *process* (its handle) in the job, then let it run.

        Whether the job holds it; ``OSError`` when it cannot be let run.
        """
        held = bool(self.kernel32.AssignProcessToJobObject(self.handle, process))
        if self.ntdll.NtResumeProcess(process) < 0:
            raise OSError("the MCP server could not be resumed after its start")
        return held

    def end(self) -> None:
        """End every process in the job. Idempotent."""
        handle, self.handle = self.handle, 0
        if handle:
            self.kernel32.TerminateJobObject(handle, 1)
            self.kernel32.CloseHandle(handle)


class _Lines:
    """The client's lines, held in order while an earlier one waits for a restarted server.

    Bounded in bytes by the budget of the write queue they go to next, and refused past
    it as there. The reader never waits for room: a reply behind the refused line may be
    what the server's handshake waits for.
    """

    def __init__(self) -> None:
        self._lines: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
        self._lock = threading.Lock()
        self._held = 0

    def put(self, line: bytes) -> bool:
        """Hold *line*; False past the bound, unless nothing is held."""
        cost = len(line) + _LINE_COST
        with self._lock:
            if self._held and self._held + cost > _WRITE_QUEUE_CAP:
                return False
            self._held += cost
        self._lines.put(line)
        return True

    def close(self) -> None:
        self._lines.put(None)

    def get(self) -> bytes | None:
        line = self._lines.get()
        if line is not None:
            with self._lock:
                self._held -= len(line) + _LINE_COST
        return line


def _cancelled_id(msg: dict[str, Any]) -> str:
    """The key of the request a ``notifications/cancelled`` names."""
    params = msg.get("params")
    return _key(params.get("requestId") if isinstance(params, dict) else None)


def _is_reply(line: bytes) -> bool:
    """Whether a client's line answers a request of the server's."""
    try:
        msg = json.loads(line)
    except (ValueError, RecursionError):
        return False
    return isinstance(msg, dict) and "id" in msg and "method" not in msg


class _DiskCache:
    """Where this launcher writes its server's answers; nothing here reads them back."""

    def __init__(self, directory: str | None, key: str | None) -> None:
        valid = bool(directory and key and len(key) <= 128 and key.isalnum())
        self.path = os.path.join(directory, key + ".json") if valid and directory and key else None

    def save(self, data: dict[str, Any]) -> None:
        if self.path is None:
            return
        tmp = f"{self.path}.{os.getpid()}.tmp"
        try:
            os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, separators=(",", ":"))
            os.replace(tmp, self.path)  # rename-ok: python -I -S script, imports no kiro_crew
        except (OSError, TypeError, ValueError):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def list_key(method: str, params: Any) -> str:
    """The key a handshake or list answer is recorded under (:func:`_list_key`)."""
    return _list_key(method, params)


def _same_json(a: Any, b: Any) -> bool:
    """JSON equality: ``1``, ``true`` and ``1.0`` differ, as they do to a client."""
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def with_handshake(data: dict[str, Any], init_key: str, result: Any) -> tuple[dict[str, Any], bool]:
    """*data* with the handshake answer *result*, and whether it was already the record.

    A new handshake answer may come with other lists, so it keeps none of the old.
    """
    entry = {"key": init_key, "result": result}
    if _same_json(data.get("init"), entry):
        return data, True
    return {"init": entry, "lists": {}}, False


def with_list(data: dict[str, Any], list_key: str, result: Any) -> bool:
    """Record the list answer *result* in *data*; whether that changed it."""
    lists = data.setdefault("lists", {})
    if not isinstance(lists, dict) or _same_json(lists.get(list_key), result):
        return False
    lists[list_key] = result
    return True


def _json_size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":")))


def within_bounds(lists: dict[str, Any], list_key: str, result: Any) -> bool:
    """Whether *lists* may hold *result* under *list_key* (:data:`MAX_LISTS` and the rest).

    A new key is refused when the table is full and nothing is dropped for it: the first
    page of each list, which every session asks for, is there before any later page.
    """
    others = {k: v for k, v in lists.items() if k != list_key}
    size = len(list_key) + _json_size(result)
    return (
        len(others) < MAX_LISTS
        and len(list_key) <= MAX_LIST_KEY_BYTES
        and size <= MAX_ANSWER_BYTES
        and size + sum(len(k) + _json_size(v) for k, v in others.items()) <= MAX_RECORD_BYTES
    )


class _AskSocket:
    """Where a session start asks this launcher's running server for its lists now.

    Bound only while the server runs, so a session start connects to launchers that
    can answer, never to every idle one of a key.
    """

    def __init__(self, directory: str | None, key: str | None) -> None:
        self.path: str | None = None
        self.sock: socket.socket | None = None
        #: Closed with the socket: its other end wakes the accept loop, which otherwise
        #: sleeps until a session start connects.
        self.closing: socket.socket | None = None
        if not directory or not key or not key.isalnum() or os.name == "nt":
            return
        if not hasattr(socket, "AF_UNIX"):
            return
        path = os.path.join(directory, LIVE_DIR, f"{key[:LIVE_KEY_CHARS]}.{os.getpid()}")
        if len(path.encode("utf-8")) <= _SOCKET_PATH_MAX:
            self.path = path

    def open(self, on_ask: Any) -> None:
        """Listen, answering each connection with ``on_ask()``. Idempotent."""
        if self.path is None or self.sock is not None:
            return
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
            try:
                os.unlink(self.path)
            except OSError:
                pass
            sock.bind(self.path)
            sock.listen(16)
            sock.setblocking(False)
            self.closing, closed = socket.socketpair()
        except OSError:
            sock.close()
            return
        self.sock = sock
        threading.Thread(target=self._accept, args=(sock, closed, on_ask), daemon=True).start()

    def _accept(self, sock: socket.socket, closed: socket.socket, on_ask: Any) -> None:
        """Answer connections until the other end of *closed* is; then close both."""
        with sock, closed, selectors.DefaultSelector() as ready:
            ready.register(sock, selectors.EVENT_READ)
            ready.register(closed, selectors.EVENT_READ)
            while closed not in [key.fileobj for key, _ in ready.select()]:
                try:
                    conn, _ = sock.accept()
                except BlockingIOError:
                    continue
                except OSError:
                    return
                threading.Thread(target=self._answer, args=(conn, on_ask), daemon=True).start()

    @staticmethod
    def _answer(conn: socket.socket, on_ask: Any) -> None:
        with conn:
            try:
                conn.settimeout(_ASK_ANSWER_SECS)
                conn.sendall(b"1\n" if on_ask() else b"0\n")
            except OSError:
                pass

    def close(self) -> None:
        sock, self.sock = self.sock, None
        closing, self.closing = self.closing, None
        if sock is None or self.path is None:
            return
        try:
            os.unlink(self.path)
        except OSError:
            pass
        if closing is not None:
            closing.close()


class _StartSlots:
    """At most *cap* starts at once among the launchers of one engine process."""

    def __init__(self, directory: str | None, cap: int) -> None:
        usable = bool(directory and cap > 0 and (fcntl or msvcrt))
        self.dir = os.path.join(directory, "starts") if usable and directory else None
        self.cap = cap

    def acquire(self) -> int | None:
        """A held turn (an open, locked fd), or ``None`` when turns are not taken."""
        if self.dir is None:
            return None
        owner = os.getppid()
        try:
            os.makedirs(self.dir, mode=0o700, exist_ok=True)
            if not os.path.exists(os.path.join(self.dir, f"{owner}.0")):
                self._sweep()
        except OSError:
            return None
        deadline = time.monotonic() + _SLOT_WAIT_SECS
        while True:
            for i in range(self.cap):
                try:
                    fd = os.open(
                        os.path.join(self.dir, f"{owner}.{i}"), os.O_RDWR | os.O_CREAT, 0o600
                    )
                except OSError:
                    return None
                if _lock_turn(fd):
                    return fd
                os.close(fd)
            if time.monotonic() > deadline:
                return None
            time.sleep(_SLOT_POLL_SECS)

    def _sweep(self) -> None:
        """Remove the turn files of engine processes that are gone.

        On Windows, where ``os.kill(pid, 0)`` ends the process it names, no pid is
        asked: a file any process holds open refuses to be deleted, and one nobody
        holds is a turn nobody has.
        """
        assert self.dir is not None
        for name in os.listdir(self.dir):
            pid = name.split(".", 1)[0]
            if not pid.isdigit() or (fcntl is not None and not self._gone(int(pid))):
                continue
            try:
                os.unlink(os.path.join(self.dir, name))
            except OSError:
                pass

    @staticmethod
    def _gone(pid: int) -> bool:
        # The signal-0 probe, not platform_compat.pid_exists: this file runs as
        # ``python -I -S`` and imports nothing of kiro_crew. POSIX only (:meth:`_sweep`).
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            pass
        return False


def _release(fd: int | None) -> None:
    if fd is not None:
        _unlock_turn(fd)
        try:
            os.close(fd)
        except OSError:
            pass


def windows_child_command(command: str, env: dict[str, str]) -> str | None:
    """The file a Windows launcher should start for *command*, or ``None``.

    A bare name is looked up only in the absolute entries of *env*'s ``PATH``, by
    full path: on Windows a bare-name ``shutil.which`` searches the current
    directory first, and so does ``CreateProcess``, so neither is given a bare
    name. ``PATHEXT`` still applies. A command with a directory part is used as
    given. ``None`` means nothing was found, and the caller must not start it.

    A copy of ``kas_env_shim.windows_child_command`` and ``windows_child_resolution``,
    and of ``program_resolution.home_collapsed`` and ``resolution_record`` (the stderr
    line in ``_Backend``): this launcher runs as a file with ``-I -S`` and imports
    nothing of the package, and main's shim must not import this module. Change both
    together.
    """
    return windows_child_resolution(command, env)[0]


def windows_child_resolution(command: str, env: dict[str, str]) -> tuple[str | None, str]:
    if os.path.dirname(command):
        return shutil.which(command) or command, "given"
    for index, entry in enumerate(env.get("PATH", "").split(os.pathsep)):
        found = shutil.which(os.path.join(entry, command)) if os.path.isabs(entry) else None
        if found:
            return found, f"path[{index}]"
    return None, "not_found"


def _home_collapsed(path: str) -> str:
    home = os.path.expanduser("~").rstrip("/\\")
    if not home or home == "~":
        return path
    rest = path[len(home) :]
    if os.path.normcase(path[: len(home)]) == os.path.normcase(home) and (
        not rest or rest[0] in "/\\"
    ):
        return "~" + rest
    return path


def _key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _list_key(method: str, params: Any) -> str:
    """The recorded-answer key of a list request: its method and params, without ``_meta``."""
    if isinstance(params, dict):
        params = {k: v for k, v in params.items() if k != "_meta"}
    return method + "\0" + _key(params)


def _exit_status(code: int) -> int:
    """The status this process ends with for a server that ended with *code*.

    ``os._exit`` takes a C ``int`` and raises past it. Windows reports a crash as an
    unsigned DWORD (``0xC0000005``), so that is reinterpreted as signed, which the OS
    reads back as the same DWORD (``kas_env_shim._child_exit_status``). POSIX reports a
    signal as a negative code.
    """
    if os.name == "nt":
        return code - 0x100000000 if code > 0x7FFFFFFF else code
    return code if code >= 0 else 128 - code


class _Backend:
    """One run of the server process and what is still owed on it."""

    #: The job this run and everything it starts live in (Windows only).
    job: _WindowsJob | None = None
    #: When the run was started, on the launcher's clock (:data:`_SLOT_HOLD_SECS`).
    started_at = 0.0

    def __init__(
        self, argv: list[str], slot: int | None = None, taskkill: str | None = None
    ) -> None:
        #: The full path of Windows' ``taskkill`` (``--taskkill``), never a bare name.
        self.taskkill = taskkill
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            resolved, via = windows_child_resolution(argv[0], dict(os.environ))
            shown = "-" if resolved is None else _home_collapsed(resolved)
            print(
                f"kirocrew: MCP server resolved program: command={_home_collapsed(argv[0])} "
                f"path={shown} via={via}",
                file=sys.stderr,
                flush=True,
            )
            if resolved is None:
                raise FileNotFoundError(f"{argv[0]!r} is not on the server's PATH")
            argv = [resolved, *argv[1:]]
            self.job = _WindowsJob.make()
            if self.job is not None:
                kwargs["creationflags"] |= _CREATE_SUSPENDED
        else:
            kwargs["process_group"] = 0
        #: The start turn this run holds until its handshake is answered, it ends or
        #: :data:`_SLOT_HOLD_SECS` have passed. Given up under the relay's lock.
        self.slot = slot
        try:
            # An argv list, never a shell: the server command the spec names, as KAS runs it.
            self.proc = subprocess.Popen(
                argv,  # noqa: E501  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=None,
                **kwargs,
            )
            if self.job is not None:
                self._enter_job(self.job)
        except BaseException:
            self.end_job()
            self.release_slot()
            raise
        self.stopping = False
        self.write_broken = False
        self._write_lock = threading.Lock()
        self._writes: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._writer: threading.Thread | None = None
        self._queued = 0
        self.replayed_listen = False
        self.ready = threading.Event()
        self.ready_ok = False

    def _enter_job(self, job: _WindowsJob) -> None:
        try:
            held = job.hold(int(getattr(self.proc, "_handle")))
        except BaseException:
            self.proc.kill()
            raise
        if not held:
            self.end_job()

    def end_job(self) -> None:
        job, self.job = self.job, None
        if job is not None:
            job.end()

    def release_slot(self) -> None:
        slot, self.slot = self.slot, None
        _release(slot)

    def mark_ready(self, ok: bool) -> None:
        if ok:
            self.ready_ok = True
        self.ready.set()
        self.release_slot()

    def write(
        self, line: bytes, on_fail: Callable[[], None] | None = None, capped: bool = True
    ) -> bool:
        """Queue *line* for stdin, in order; False once it cannot be written.

        The writer thread writes it, so a caller holding the relay lock never blocks
        on a full pipe while :meth:`LazyServer._pump` waits for that lock to drain the
        server's stdout. *on_fail* runs there if the line is then not written.
        Refused past :data:`_WRITE_QUEUE_CAP`, unless nothing is queued or it is not
        *capped*.
        """
        if self.proc.stdin is None:
            return False
        with self._write_lock:
            data = line if line.endswith(b"\n") else line + b"\n"
            if self.write_broken or self.stopping:
                return False
            if capped and self._queued and self._queued + len(data) > _WRITE_QUEUE_CAP:
                return False
            self._queued += len(data)
            if self._writer is None:
                self._writer = threading.Thread(target=self._drain_writes, daemon=True)
                self._writer.start()
            self._writes.put((data, on_fail))
            return True

    def _drain_writes(self) -> None:
        stdin = self.proc.stdin
        assert stdin is not None
        while (item := self._writes.get()) is not None:
            try:
                stdin.write(item[0])
                stdin.flush()
                with self._write_lock:
                    self._queued -= len(item[0])
            except (OSError, ValueError):
                with self._write_lock:
                    self.write_broken = True
                    self._queued = 0
                while item is not None:
                    if item[1] is not None:
                        item[1]()
                    item = None if self._writes.empty() else self._writes.get()
                break
        try:
            stdin.close()
        except (OSError, ValueError):
            pass

    def stop(self) -> None:
        """End the process and its group: stdin first, then a signal to the group."""
        with self._write_lock:
            self.stopping = True
            writer = self._writer
            if writer is not None:
                self._writes.put(None)
        try:
            if writer is None and self.proc.stdin is not None:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(_STOP_GRACE_SECS)
        except subprocess.TimeoutExpired:
            self._signal_group()
            try:
                self.proc.wait(_STOP_GRACE_SECS)
            except subprocess.TimeoutExpired:
                self._signal_group(kill=True)
                self.proc.wait(_STOP_GRACE_SECS)
        self.end_job()
        if os.name != "nt":
            # The server ended first, but a grandchild (``npx``'s node) may live on in
            # the group it was started in. The group id is the server's own pid, which
            # no other group can reuse while a member of it is alive.
            self._signal_group(kill=True)
        if writer is not None and writer is not threading.current_thread():
            # Not on a failed write's answer, whose send may end the relay (``finish``).
            writer.join(_STOP_GRACE_SECS)

    def _signal_group(self, kill: bool = False) -> None:
        pid = self.proc.pid
        if not isinstance(pid, int) or pid <= 1:
            return
        if os.name == "nt":
            if self.job is not None:
                self.end_job()
                return
            if not self.taskkill:
                # No trusted path: a bare ``taskkill`` would be looked up in the
                # current directory first, so only the server's own process ends.
                try:
                    self.proc.kill()
                except OSError:
                    pass
                return
            subprocess.run(
                [self.taskkill, "/T", "/F", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            return
        try:
            os.killpg(pid, signal.SIGKILL if kill else signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass


class LazyServer:
    """Relay between KAS (this process's stdio) and a server started only when needed."""

    def __init__(
        self,
        argv: list[str],
        idle_secs: float,
        out: Any,
        cache: _DiskCache | None = None,
        slots: _StartSlots | None = None,
        recheck_secs: float = LIST_RECHECK_SECS,
        asker: _AskSocket | None = None,
        taskkill: str | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.clock = clock
        self.cache = cache or _DiskCache(None, None)
        #: Windows' ``taskkill`` by full path (``--taskkill``), for each server run.
        self.taskkill = taskkill
        #: Open while the server runs: a session start's ask for the lists now.
        self.asker = asker or _AskSocket(None, None)
        #: Asks waiting for the answers to the lists they had asked again.
        self.ask_waiters: list[threading.Event] = []
        #: When the oldest list refresh still unanswered was asked (monotonic).
        self.refresh_asked_at = 0.0
        #: How many of this launcher's own requests the server was never sent.
        self.unsent = 0
        #: How often a running server is asked its lists again (``--recheck``): a
        #: server that changes its own tools without ``list_changed`` would
        #: otherwise keep the old list for every session KAS serves through it.
        self.recheck_secs = recheck_secs
        #: When the server's lists were last asked or answered (:attr:`clock`).
        self.lists_checked_at = clock()
        #: The capabilities the server declared in its handshake answer.
        self.capabilities: dict[str, Any] = {}
        #: Whether an idle stop has ended a run: the next one is not stopped early.
        self.stopped_once = False
        #: The ``_meta`` of the session's latest request: a stateless-protocol server
        #: needs that envelope on every request, a re-asked list included.
        self.last_meta: Any = None
        #: A restarted server whose lists are still to be asked again.
        self.recheck_due = False
        self.slots = slots or _StartSlots(None, 0)
        #: What this process writes to :attr:`cache`, from its own server's answers
        #: only: the file is never read back (the module docstring says why).
        self.disk: dict[str, Any] = {}
        #: The handshake params key of this session (see :func:`_list_key`).
        self.init_key = ""
        self.argv = argv
        self.idle_secs = idle_secs
        self.out = out
        self.lock = threading.RLock()
        self.out_lock = threading.Lock()
        self.backend: _Backend | None = None
        #: Every server started here whose stop has not finished (:meth:`end_running`).
        self.running: list[_Backend] = []
        self.init_request: dict[str, Any] | None = None
        self.initialized_seen = False
        self.log_level: Any = None
        self.lists: dict[str, Any] = {}
        #: Client request id key -> the list key to record its answer under (or "").
        self.owed: dict[str, str] = {}
        #: Server request ids the client still owes an answer to.
        self.asked: set[str] = set()
        self.pinned = False
        #: The client's open ``subscriptions/listen`` request (its line and id key).
        self.listen: tuple[bytes, str] | None = None
        self.last_activity = clock()
        self.exit_code: int | None = None
        self.done = threading.Event()
        #: Set to have :meth:`watch_idle` read its next deadline again.
        self.wake = threading.Event()
        #: The deadline :meth:`watch_idle` sleeps until; ``None``: until woken.
        self.watching: float | None = None
        self._shim_seq = 0

    # -- output ---------------------------------------------------------------
    def send(self, obj: Any) -> None:
        self.send_raw(json.dumps(obj, separators=(",", ":")).encode("utf-8"))

    def send_raw(self, line: bytes) -> None:
        with self.out_lock:
            try:
                self.out.write(line if line.endswith(b"\n") else line + b"\n")
                self.out.flush()
            except (OSError, ValueError):
                self.finish(0)

    def _error(self, req_id: Any, message: str) -> None:
        self.send(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": _JSONRPC_INTERNAL_ERROR, "message": message},
            }
        )

    # -- the server process ---------------------------------------------------
    def _start(self, slot: int | None = None, taken: bool = False) -> _Backend:
        """A new server process, after a start turn unless one was *taken* (*slot*)."""
        backend = _Backend(
            self.argv, slot if taken else self.slots.acquire(), taskkill=self.taskkill
        )
        self.running.append(backend)
        backend.started_at = self.clock()
        threading.Thread(target=self._pump, args=(backend,), daemon=True).start()
        return backend

    def _await_ready(self, backend: _Backend) -> bool:
        """Wait, lock released, for *backend*'s handshake answer. Holds the lock."""
        if not backend.ready.is_set():
            self.lock.release()
            try:
                backend.ready.wait(_REPLAY_TIMEOUT_SECS)
            finally:
                self.lock.acquire()
        return backend.ready.is_set() and backend.ready_ok and self.backend is backend

    def _ensure(self, slot: int | None = None, taken: bool = False) -> _Backend | None:
        """The running server, started and re-handshaken when none runs. Holds the lock."""
        if self.backend is not None:
            _release(slot)
            running = self.backend
            return running if self._await_ready(running) else None
        try:
            backend = self._start(slot, taken)
        except OSError as exc:
            sys.stderr.write(f"kas_mcp_lazy: the MCP server did not start again: {exc}\n")
            return None
        self.backend = backend
        self._watch_sooner()  # its turn has a deadline while the wait below is on
        if self.init_request is None:
            # No handshake: the server takes its protocol era from its first
            # request (the 2026 SDK), so the lists served from memory are asked
            # again only after the session's own request, with its envelope
            # (:meth:`_client_request`), never bare ahead of it.
            backend.mark_ready(True)
            self.asker.open(self.answer_ask)
            self._replay_listen(backend)
            self.recheck_due = True
            return backend
        self._ask_server(backend, self.init_request, "\0replay")
        return backend if self._await_ready(backend) else None

    def _after_handshake(self, backend: _Backend) -> None:
        """Bring a restarted server to where the session is. Holds the lock.

        Runs on the handshake answer, before the server is marked ready, so no
        request another thread is holding reaches the server ahead of these.
        """
        if self.initialized_seen:
            backend.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}')
        if self.log_level is not None:
            self._ask_server(
                backend,
                {
                    "jsonrpc": "2.0",
                    "method": "logging/setLevel",
                    "params": {"level": self.log_level},
                },
                "\0quiet",
            )
        self._replay_listen(backend)
        # Every list served from memory is asked again too, the server may have
        # changed its tools while it was stopped: after the request it was started
        # for, so that request stays the first the server sees.
        self.recheck_due = True

    def _stateless(self) -> bool:
        return self.init_request is None or self.init_request.get("method") == "server/discover"

    def _unannounced_lists(self) -> list[str]:
        """The recorded lists the server did not say it announces changes of.

        Only these are asked again on a timer. A stateless server's announcements come
        on the session's ``subscriptions/listen`` stream, so without one none do.
        """
        if self._stateless() and self.listen is None:
            return sorted(self.lists)
        return sorted(
            key
            for key in self.lists
            if not isinstance(declared := self.capabilities.get(key.split("/", 1)[0]), dict)
            or declared.get("listChanged") is not True
        )

    def _recheck_lists(self, backend: _Backend, list_keys: list[str] | None = None) -> None:
        """Ask the running server *list_keys*, or every list it answered, again.

        Holds the lock.
        """
        self.lists_checked_at = self.clock()
        list_keys = sorted(self.lists) if list_keys is None else list_keys
        if list_keys:
            self._refresh_lists(backend, list_keys, self.last_meta if self._stateless() else None)

    def _refresh_lists(self, backend: _Backend, list_keys: list[str], meta: Any) -> None:
        """Ask the server again for each of *list_keys*. Holds the lock.

        *meta* is the ``_meta`` of the stateless request the server was started
        for: that protocol needs its envelope on every request.
        """
        waiting = {p for p in self.owed.values() if p.startswith(_REFRESH)}
        if not waiting:
            self.refresh_asked_at = self.clock()
        for list_key in list_keys:
            if _REFRESH + list_key in waiting:
                continue  # asked and not answered yet: one request per list is enough
            method, _, params = list_key.partition("\0")
            request: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
            body = json.loads(params) if params != "null" else None
            if isinstance(meta, dict):
                body = {**(body if isinstance(body, dict) else {}), "_meta": meta}
            if body is not None:
                request["params"] = body
            self._ask_server(backend, request, _REFRESH + list_key)

    def _ask_server(self, backend: _Backend, request: dict[str, Any], purpose: str) -> None:
        """Send this launcher's own *request*, its answer owed for *purpose*. Holds the lock.

        One the server is never sent is owed nothing: left in :attr:`owed`, it would keep
        the server from ever going idle and every ask of its lists waiting.
        """
        ask_id = self._shim_id()
        self.owed[_key(ask_id)] = purpose

        def unsent() -> None:
            with self.lock:
                if self.owed.pop(_key(ask_id), None) is None:
                    return
                if purpose == "\0replay":
                    backend.mark_ready(False)
                self.unsent += 1
                self._wake_asks()
                self._watch_sooner()

        line = json.dumps({**request, "id": ask_id}).encode("utf-8")
        if not backend.write(line, unsent):
            unsent()

    def _holds(self, list_key: str, result: Any) -> bool:
        return list_key in self.lists and _same_json(self.lists[list_key], result)

    def _keep_list(self, list_key: str, result: Any) -> None:
        """Keep a list answer, here and in the file, or drop the old one when the new one
        is past the bounds: the next request for it goes to the server. Holds the lock."""
        if not self._holds(list_key, result):
            if within_bounds(self.lists, list_key, result):
                self.lists[list_key] = result
            else:
                self.lists.pop(list_key, None)
        self._record(list_key, result)

    def _record(self, list_key: str | None, result: Any) -> None:
        """Keep the handshake (``None``) or a list answer in the file. Holds the lock."""
        if list_key is None:
            declared = result.get("capabilities") if isinstance(result, dict) else None
            self.capabilities = declared if isinstance(declared, dict) else {}
            if not self.init_key:
                return
            self.disk, same = with_handshake(self.disk, self.init_key, result)
            if same:
                return
        else:
            lists = self.disk.setdefault("lists", {})
            if _same_json(lists.get(list_key), result):
                return
            if within_bounds(lists, list_key, result):
                lists[list_key] = result
            elif lists.pop(list_key, None) is None:
                return
        self.cache.save(self.disk)

    def _replay_listen(self, backend: _Backend) -> None:
        if self.listen is not None:
            backend.replayed_listen = True
            self._write_listen(backend, *self.listen)

    def _write_listen(self, backend: _Backend, line: bytes, key: str) -> None:
        """Send the client's open listen, or end it with an error when it is not sent:
        no acknowledgement and no notification would come. Holds the lock."""

        def unsent() -> None:
            with self.lock:
                # A server being stopped takes nothing, and the next one is sent it again.
                if backend.stopping or self.listen is None or self.listen[1] != key:
                    return
                self.listen = None
            self._error(json.loads(key), "the MCP server is not accepting requests")

        if not backend.write(line, unsent):
            unsent()

    def _shim_id(self) -> str:
        self._shim_seq += 1
        return f"{_SHIM_ID_PREFIX}{self._shim_seq}"

    def _pump(self, backend: _Backend) -> None:
        """Relay the server's stdout to KAS until it closes."""
        stdout = backend.proc.stdout
        assert stdout is not None
        for line in iter(stdout.readline, b""):
            self._from_server(backend, line)
        code = backend.proc.wait()
        with self.lock:
            if self.backend is backend:
                self.backend = None
            chosen = backend.stopping
            if not chosen:
                for owed_key in list(self.owed):
                    self.owed.pop(owed_key, None)
            if self.backend is None:
                self._no_server()
            backend.ready.set()
            backend.release_slot()
        if not chosen:
            # The server ended on its own: KAS must see that, as it would have
            # without this launcher, so this process ends with the server's status.
            # What it left in its group or job goes first: nothing else knows of it.
            self._stop_backend(backend)
            self.finish(_exit_status(code))
            os._exit(self.exit_code or 0)

    def _from_server(self, backend: _Backend, line: bytes) -> None:
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            self.send_raw(line)
            return
        if not isinstance(msg, dict):
            self.send_raw(line)
            return
        method = msg.get("method")
        has_id = "id" in msg
        with self.lock:
            if method == _LISTEN_ACK and backend.replayed_listen:
                backend.replayed_listen = False
                return
            if method is None and has_id and self.listen and self.listen[1] == _key(msg.get("id")):
                self.listen = None
            elif method is None and has_id:
                purpose = self.owed.pop(_key(msg.get("id")), None)
                if purpose == "\0replay":
                    if "result" in msg:
                        self._record(None, msg["result"])
                        self._after_handshake(backend)
                    self._mark_ready(backend, "result" in msg)
                    return
                if purpose == "\0quiet":
                    self._watch_sooner()
                    return
                if purpose and purpose.startswith(_REFRESH):
                    self._refreshed(purpose[len(_REFRESH) :], msg)
                    self._wake_asks()
                    self._watch_sooner()
                    return
                if purpose == "\0init":
                    if "result" in msg:
                        self._record(None, msg["result"])
                    self._mark_ready(backend, "result" in msg)
                elif purpose and "result" in msg:
                    self._keep_list(purpose, msg["result"])
                elif not purpose and _names_unknown_tool(msg):
                    # The session called a tool the server does not have: its list
                    # is stale, so it is asked again and a change announced.
                    self._recheck_lists(backend)
                self.last_activity = self.clock()
            elif method is not None and has_id:
                self.asked.add(_key(msg.get("id")))
            elif method == _CANCELLED:
                self.asked.discard(_cancelled_id(msg))  # the client owes no answer now
            elif method in _LIST_CHANGED:
                stale = _LIST_CHANGED[method]
                for list_key in [k for k in self.lists if k.split("\0", 1)[0] in stale]:
                    self.lists.pop(list_key, None)
            self._watch_sooner()
        self.send_raw(line)

    def _refreshed(self, list_key: str, msg: dict[str, Any]) -> None:
        """The server's own answer to a list served from memory. Holds the lock."""
        if "result" not in msg:
            return
        result = msg["result"]
        self.lists_checked_at = self.clock()
        same = self._holds(list_key, result)
        self._keep_list(list_key, result)
        if same:
            return
        note = _CHANGED_NOTE.get(list_key.split("\0", 1)[0])
        if note:
            self.send({"jsonrpc": "2.0", "method": note})

    # -- a session start's ask ------------------------------------------------
    def _mark_ready(self, backend: _Backend, ok: bool) -> None:
        """*backend* answered its handshake. Holds the lock."""
        backend.mark_ready(ok)
        if ok and self.backend is backend:
            self.asker.open(self.answer_ask)
        self._watch_sooner()

    def _wake_asks(self) -> None:
        """Answer the asks once no list asked again is still owed. Holds the lock."""
        if any(p.startswith(_REFRESH) for p in self.owed.values()):
            return
        waiters, self.ask_waiters = self.ask_waiters, []
        for done in waiters:
            done.set()

    def _no_server(self) -> None:
        """The server stopped or ended: no ask can be answered. Holds the lock."""
        self.asker.close()
        self._wake_asks()

    def answer_ask(self) -> bool:
        """Ask the running server every list again; True once its answers are recorded."""
        done = threading.Event()
        with self.lock:
            running = self.backend
            if running is None or not running.ready_ok or not self.lists:
                return False
            self.ask_waiters.append(done)
            unsent = self.unsent
            self._recheck_lists(running)
            self._wake_asks()
        answered = done.wait(_ASK_ANSWER_SECS)
        with self.lock:
            if done in self.ask_waiters:
                self.ask_waiters.remove(done)
        return answered and self.exit_code is None and self.unsent == unsent

    # -- input from KAS -------------------------------------------------------
    def from_client(self, line: bytes) -> None:
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            msg = None
        with self.lock:
            if self.exit_code is not None:
                return  # ending: a late line starts no server
            self.last_activity = self.clock()
            if not isinstance(msg, dict):
                if self.backend is not None:
                    self.backend.write(line)
                return
            method = msg.get("method")
            if method is None:
                self._client_answer(msg, line)
            elif "id" not in msg:
                if method == _CANCELLED:
                    # The server owes no answer now, and most send none. A handshake
                    # (its purpose starts with NUL) is not the client's to cancel.
                    request = _cancelled_id(msg)
                    if not self.owed.get(request, "\0").startswith("\0"):
                        del self.owed[request]
                self._client_notification(method, line)
            else:
                self._client_request(msg, method, line)
            self._watch_sooner()

    def _client_answer(self, msg: dict[str, Any], line: bytes) -> None:
        answered = _key(msg.get("id"))
        if answered in self.asked:
            self.asked.discard(answered)
            if self.backend is not None:
                # Past the cap: the server waits for it, nobody could be told it was
                # refused, and there is one per question the server itself asked.
                self.backend.write(line, capped=False)

    def _client_notification(self, method: str, line: bytes) -> None:
        if method == "notifications/initialized":
            self.initialized_seen = True
        # A server still starting is sent ``initialized`` after its handshake answer
        # (:meth:`_ensure`); nothing else may reach it before that answer.
        if self.backend is not None and self.backend.ready.is_set():
            self.backend.write(line)

    def _warm(self) -> None:
        """Start the server behind a list answered from memory."""
        slot = self.slots.acquire()
        with self.lock:
            if self.done.is_set():
                _release(slot)
                return
            running = self._ensure(slot, taken=True)
            if running is not None and self.recheck_due:
                self.recheck_due = False
                self._recheck_lists(running)

    def _client_request(self, msg: dict[str, Any], method: str, line: bytes) -> None:
        req_id = msg.get("id")
        params = msg.get("params")
        if isinstance(params, dict) and isinstance(params.get("_meta"), dict):
            self.last_meta = params["_meta"]
        if method in _HANDSHAKES:
            self.init_request = {k: v for k, v in msg.items() if k != "id"}
            self.init_request["jsonrpc"] = "2.0"
            self.init_key = _list_key(method, params)
            try:
                backend = self.backend or self._start()
            except OSError as exc:
                sys.stderr.write(f"kas_mcp_lazy: the MCP server did not start: {exc}\n")
                self.finish(127)
                os._exit(127)
            self.backend = backend
            self.owed[_key(req_id)] = "\0init"
            if not backend.write(line, lambda: self._unwritten(req_id)):
                self._unwritten(req_id)
            return
        starting = self.backend is not None and not self.backend.ready.is_set()
        if (self.backend is None or starting) and method == "ping":
            self.send({"jsonrpc": "2.0", "id": req_id, "result": {}})
            return
        if method == "logging/setLevel":
            self.log_level = params.get("level") if isinstance(params, dict) else None
            if self.backend is None:
                self.send({"jsonrpc": "2.0", "id": req_id, "result": {}})
                return
        if method == _LISTEN:
            # Open until the stream ends; held here, not owed, so it pins nothing.
            running = self._ensure()
            if running is None:
                self._error(req_id, "the MCP server did not start again")
                return
            self.listen = (line, _key(req_id))
            self._write_listen(running, *self.listen)
            return
        list_key = _list_key(method, params) if method in LIST_METHODS else ""
        if list_key and (self.backend is None or starting) and list_key in self.lists:
            self.send({"jsonrpc": "2.0", "id": req_id, "result": self.lists[list_key]})
            if self.backend is None and self.clock() - self.lists_checked_at >= self.recheck_secs:
                # Answered from memory while nothing runs: start the server behind it,
                # whose replayed handshake asks every list again (``_after_handshake``).
                self.lists_checked_at = self.clock()
                threading.Thread(target=self._warm, daemon=True).start()
            return
        if method not in _STATELESS_REQUESTS:
            self.pinned = True
        running = self._ensure()
        if running is None:
            self._error(req_id, "the MCP server did not start again")
            return
        self.owed[_key(req_id)] = list_key
        if not running.write(line, lambda: self._unwritten(req_id)):
            self._unwritten(req_id)
            return
        if self.recheck_due:
            self.recheck_due = False
            self._recheck_lists(running)

    def _unwritten(self, req_id: Any) -> None:
        """The session's request never reached the server: it gets its error answer."""
        with self.lock:
            purpose = self.owed.pop(_key(req_id), None)
            if purpose is None:
                return
            if purpose == "\0init" and self.backend is not None:
                # No request waits for the answer to a handshake that was not sent.
                self.backend.mark_ready(False)
            self._watch_sooner()
        self._error(req_id, "the MCP server is not accepting requests")

    # -- stopping -------------------------------------------------------------
    def _may_idle_stop(self, backend: _Backend) -> bool:
        """Whether *backend* may be stopped once the session has been quiet long enough."""
        owed = any(not purpose.startswith(_REFRESH) for purpose in self.owed.values())
        return not (self.pinned or self.stopped_once or owed or self.asked) and (
            backend.ready.is_set() and backend.ready_ok
        )

    def _idle_stop_at(self) -> float:
        """When a server that may be stopped is. A list this launcher asked again counts
        for one recheck window: a server that never answers it still goes."""
        quiet = self.last_activity + self.idle_secs
        return max(quiet, self.refresh_asked_at + self.recheck_secs) if self.owed else quiet

    def idle_stop_due(self, now: float) -> bool:
        backend = self.backend
        return backend is not None and self._may_idle_stop(backend) and now >= self._idle_stop_at()

    def next_deadline(self) -> float | None:
        """When the running server next needs something of :meth:`watch_idle`.

        ``None``: nothing until the session or the server does something. Holds the lock.
        """
        backend = self.backend
        if backend is None:
            return None
        if backend.slot is not None:
            return backend.started_at + _SLOT_HOLD_SECS
        if not (backend.ready.is_set() and backend.ready_ok):
            return None
        due = [self._idle_stop_at()] if self._may_idle_stop(backend) else []
        if self._unannounced_lists():
            due.append(self.lists_checked_at + self.recheck_secs)
        return min(due, default=None)

    def _watch_sooner(self) -> None:
        """Wake :meth:`watch_idle` if it sleeps past the next deadline. Holds the lock.

        A deadline that moved later wakes nobody: it is read again at the old one.
        """
        due = self.next_deadline()
        if due is not None and (self.watching is None or due < self.watching):
            self.watching = due
            self.wake.set()

    def watch_step(self) -> float | None:
        """Do what is due now; how long :meth:`watch_idle` may sleep then (``None``: until woken)."""
        with self.lock:
            now = self.clock()
            backend = self.backend
            if (
                backend is not None
                and backend.slot is not None
                and now >= backend.started_at + _SLOT_HOLD_SECS
            ):
                backend.release_slot()
            # An idle stop wins: a recheck in flight would otherwise keep the
            # server from ever going idle.
            if backend is None or not self.idle_stop_due(now):
                if (
                    backend is not None
                    and backend.ready.is_set()
                    and backend.ready_ok
                    and now >= self.lists_checked_at + self.recheck_secs
                    and (unannounced := self._unannounced_lists())
                ):
                    self._recheck_lists(backend, unannounced)
                self.watching = self.next_deadline()
                return None if self.watching is None else max(0.0, self.watching - now)
            self.backend = None
            self.owed.clear()  # at most list refreshes this process never answered
            self.stopped_once = True
            self.watching = None
            self._no_server()
            backend.stopping = True
        # Outside the lock: a request arriving meanwhile starts a new process.
        self._stop_backend(backend)
        return 0.0

    def watch_idle(self) -> None:
        """Sleep from one deadline to the next; an idle launcher wakes for nothing."""
        while True:
            self.wake.clear()  # first, so a wake for what is read below is not lost
            if self.done.is_set():
                return
            self.wake.wait(self.watch_step())

    def finish(self, code: int) -> None:
        with self.lock:
            if self.exit_code is None:
                self.exit_code = code
            backend = self.backend
            self.backend = None
            self._no_server()
        if backend is not None:
            self._stop_backend(backend)
        self.done.set()
        self.wake.set()

    def _stop_backend(self, backend: _Backend) -> None:
        backend.stop()
        if backend in self.running:
            self.running.remove(backend)

    def end_running(self) -> None:
        """End every server whose stop has not finished, before this process ends.

        A stop runs on whichever thread chose it, for up to three graces. This process
        ending in the middle of one (the engine's SIGTERM after it closed stdin, or stdin
        closing during an idle stop) would leave the server, in a group of its own, to
        run on. Takes no lock: a signal may have interrupted the thread that holds one.
        """
        left = list(self.running)
        for backend in left:
            backend._signal_group()
        deadline = time.monotonic() + _END_GRACE_SECS
        for backend in left:
            try:
                backend.proc.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
            backend._signal_group(kill=True)

    def _refuse_line(self, line: bytes) -> None:
        """Answer a request there was no room to hold; a notification is owed nothing."""
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            return
        if isinstance(msg, dict) and "id" in msg:
            self._error(msg["id"], "the MCP server is not accepting requests")

    def _relay_lines(self, lines: _Lines) -> None:
        """Take the client's requests and notifications in order, off the stdin reader.

        One that needs a restarted server waits here for its handshake. The server may
        ask the client something first (a ``ping``), and the reader is then free to pass
        the reply on.
        """
        try:
            while (line := lines.get()) is not None:
                if not self.done.is_set():
                    self.from_client(line)
        except Exception:
            # As an error on the reader ends the launcher: the engine sees it go.
            sys.excepthook(*sys.exc_info())  # type: ignore[arg-type]
            self.finish(1)
            self.end_running()
            os._exit(1)

    def run(self, stdin: Any) -> int:
        threading.Thread(target=self.watch_idle, daemon=True).start()
        lines = _Lines()
        relay = threading.Thread(target=self._relay_lines, args=(lines,), daemon=True)
        relay.start()
        for line in iter(stdin.readline, b""):
            if self.done.is_set():
                break
            if not line.strip():
                continue
            if _is_reply(line):
                self.from_client(line)
            elif not lines.put(line):
                self._refuse_line(line)
        lines.close()
        relay.join(_STOP_GRACE_SECS)  # one still waiting for a server is not waited for
        self.finish(0)
        self.end_running()
        return self.exit_code or 0


_USAGE = (
    "kas_mcp_lazy: usage: --mode session [--idle SECS] [--cache DIR --key KEY]"
    " [--taskkill PATH] -- COMMAND"
)


#: shortcut: ``verify`` and ``handshake`` are parsed and unread, because an engine
#: started before an upgrade still declares them and runs this same file; drop them
#: one release after the release that stopped passing them.
_VALUED_OPTIONS = (
    "mode",
    "idle",
    "cache",
    "key",
    "verify",
    "recheck",
    "gen",
    "handshake",
    "taskkill",
)


def _parse(argv: list[str]) -> tuple[float, dict[str, str], list[str]]:
    if "--" not in argv:
        raise SystemExit(_USAGE)
    split = argv.index("--")
    opts, command = argv[:split], argv[split + 1 :]
    values: dict[str, str] = {}
    i = 0
    while i < len(opts):
        name = opts[i][2:] if opts[i].startswith("--") else ""
        if name in _VALUED_OPTIONS and i + 1 < len(opts):
            values[name] = opts[i + 1]
            i += 2
        else:
            raise SystemExit(f"kas_mcp_lazy: unknown option {opts[i]!r}")
    # shortcut: ``shared`` is accepted and runs as ``session``, because an engine started
    # before an upgrade still declares it and runs this same file; drop it with
    # ``verify`` and ``handshake``.
    if values.pop("mode", "session") not in ("session", "shared") or not command:
        raise SystemExit(_USAGE)
    idle = values.pop("idle", None)
    return SESSION_IDLE_SECS if idle is None else float(idle), values, command


def main(argv: list[str] | None = None) -> int:
    idle, opts, command = _parse(sys.argv[1:] if argv is None else argv)
    cache_dir = opts.get("cache")
    try:
        recheck = max(0.05, float(opts.get("recheck", str(LIST_RECHECK_SECS))))
    except ValueError:
        recheck = LIST_RECHECK_SECS
    server = LazyServer(
        command,
        idle,
        sys.stdout.buffer,
        cache=_DiskCache(cache_dir, opts.get("key")),
        slots=_StartSlots(cache_dir, START_CAP),
        recheck_secs=recheck,
        asker=_AskSocket(cache_dir, opts.get("key")),
        taskkill=opts.get("taskkill"),
    )

    def _stop(signum: int, _frame: Any) -> None:
        server.finish(128 + signum)
        server.end_running()
        os._exit(server.exit_code or 0)

    for name in ("SIGTERM", "SIGHUP", "SIGINT"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _stop)
            except (OSError, ValueError):
                pass
    code = server.run(sys.stdin.buffer)
    return code


if __name__ == "__main__":
    sys.exit(main())
