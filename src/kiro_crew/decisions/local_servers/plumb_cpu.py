"""Serve Plumb-4B for Kiro Crew's decision seam.

Runs inside the model's own environment, never the gateway's: it imports torch
and jevk5, which Kiro Crew does not depend on. The weights are a directory the
gateway already downloaded and verified, so nothing here reaches the network.

The model loads on the Apple Silicon GPU (``mps``) when this torch can use it,
and on the CPU otherwise or when loading on the GPU fails. It loads as
bfloat16, except as float32 on a CPU without native bf16 that has the memory.
"""

import argparse
import contextlib
import io
import os
import platform
import socket
import socketserver
import sys
import threading
import time
from http.server import ThreadingHTTPServer

os.environ.setdefault("HF_HUB_OFFLINE", "1")


def _torch_threads() -> int:
    # Half the CPUs this process may run on, at most 16: one inference keeps the
    # model fast while the owner's sessions keep the other half of the machine.
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    return max(1, min(16, (cpus or 2) // 2))


TORCH_THREADS = _torch_threads()
# Read by the OpenMP runtime when torch loads, so it must be set before the import.
os.environ.setdefault("OMP_NUM_THREADS", str(TORCH_THREADS))
os.environ.setdefault("MKL_NUM_THREADS", str(TORCH_THREADS))
# How long a decision waits for the one in progress before it is refused. The
# client gives up after a few seconds and one CPU inference can take far longer,
# so a request queued longer than this would be answered after its caller left.
QUEUE_WAIT_SECS = 1.0
DECIDE_PATH = "/v1/systemone"
# Largest decision body accepted. The gateway's largest menu is a few tens of KB.
_BODY_MAX_BYTES = 1 << 20
# How long a decision's whole body may take to arrive. It is read before the
# decision waits for the one in progress, so a client that stops sending, or
# trickles, never holds the gate. Also the socket timeout of every connection.
BODY_WAIT_SECS = 10.0
# The gateway counts this server ready only once it echoes this secret, so a
# program that took the port while the weights loaded is never mistaken for it.
ATTEST = os.environ.pop("KIROCREW_LOCAL_ATTEST", "").encode()
# Recent decisions the attest route's typical run time is the median of.
_HOLDS_KEPT = 32
# What a float32 load holds at its peak, reached while the bfloat16 weights are
# converted: measured on an x86 CPU without native bf16.
FLOAT32_PEAK_BYTES = 24 << 30
# float32 only on a machine with this many times that peak, so the model still
# takes at most a quarter of it. It is local_models.RECOMMEND_RAM_FACTOR, which
# this environment cannot import; a test keeps the two equal.
FLOAT32_RAM_FACTOR = 4


def _wait_for_end_of_input() -> None:
    # On Windows stdin is a synchronous pipe, and a read left pending on it makes
    # other queries of that pipe wait behind it. The start-up code of numpy's
    # OpenBLAS DLL is one of them, so the model imports would never return. There
    # the pipe is polled until the gateway closes its end; no read is left
    # pending. A stdin that is not a pipe is read to its end as elsewhere.
    if sys.platform == "win32":
        import msvcrt
        import time

        import _winapi

        handle = msvcrt.get_osfhandle(sys.stdin.fileno())
        while True:
            try:
                _winapi.PeekNamedPipe(handle, 0)
            except BrokenPipeError:
                return
            except OSError:
                break
            time.sleep(0.5)
    sys.stdin.buffer.read()


def _exit_when_gateway_lets_go() -> None:
    # The gateway holds this process's stdin open for as long as it wants the
    # server. End of input -- a stop, or the gateway exiting -- ends the server,
    # so it never outlives the process that started it.
    _wait_for_end_of_input()
    os._exit(0)


threading.Thread(target=_exit_when_gateway_lets_go, daemon=True).start()


def _disk_waits() -> tuple[int, int | None]:
    """This process's major page faults and bytes read from disk so far.

    Windows reports neither (0 faults), and only Linux has the bytes (else None).
    """
    try:
        import resource

        faults = resource.getrusage(resource.RUSAGE_SELF).ru_majflt
    except ImportError:
        faults = 0
    try:
        with open("/proc/self/io", encoding="utf-8") as f:
            return faults, next(int(line[12:]) for line in f if line.startswith("read_bytes: "))
    except (OSError, StopIteration, ValueError):
        return faults, None


@contextlib.contextmanager
def _log_disk_waits(name: str):  # type: ignore[no-untyped-def]
    """Log one decision's time and disk reads when it waited for pages from disk.

    Weights served from their mapped file are read back when memory cannot hold
    them, which makes every decision slow while the machine still shows memory
    free. A decision that found its pages in memory logs nothing. The first one
    after a start may log a line for weights nothing has read yet.
    """
    faults, read = _disk_waits()
    started = time.monotonic()
    try:
        yield
    finally:
        took = time.monotonic() - started
        faults_after, read_after = _disk_waits()
        if faults_after > faults:
            line = f"{name}: decision took {took:.1f} s, {faults_after - faults} major page faults"
            if read is not None and read_after is not None:
                line += f", {(read_after - read) / (1 << 20):.0f} MiB read from disk"
            print(line, file=sys.stderr, flush=True)


class _SlotClock:
    """How long the decision holding the slot has run, and how long recent ones took.

    The attest route reports both and answers while a decision runs, so the gateway
    can tell a wedged decision from a slow one without sending a decision itself.
    """

    def __init__(self) -> None:
        self.since: "float | None" = None
        self.holds: "list[float]" = []

    def start(self) -> None:
        self.since = time.monotonic()

    def stop(self) -> None:
        # Cleared first: the attest route reads both fields from another thread.
        since, self.since = self.since, None
        if since is not None:
            self.holds = [*self.holds[-(_HOLDS_KEPT - 1) :], time.monotonic() - since]

    def headers(self) -> "dict[str, str]":
        since, holds = self.since, sorted(self.holds)
        busy = 0.0 if since is None else time.monotonic() - since
        out = {"X-KiroCrew-Busy-Ms": str(int(busy * 1000))}
        if holds:
            mid = len(holds) // 2
            typical = holds[mid] if len(holds) % 2 else (holds[mid - 1] + holds[mid]) / 2
            out["X-KiroCrew-Typical-Ms"] = str(int(typical * 1000))
        return out


def _one_at_a_time(handler: type, wait_secs: float) -> type:
    """Subclass *handler* so it runs one decision request at a time.

    jevk5's handler serves each connection on its own thread and waits on its
    model lock with no limit, so requests queue behind a long inference, and it
    computes each to the end after its client has given up. The body is read
    first, within ``BODY_WAIT_SECS``; a decision that then cannot start within
    *wait_secs* is answered 503 at once, and the gate records it as a provider
    error and the caller falls back as it does for any refused decision. Other
    routes are not gated. ``stop_if_client_gone``, registered on each model
    layer, stops the decision in progress before its next layer once its
    client has closed the connection, so the gate is free for the next one.
    """
    gate = threading.Lock()
    # The connection of the decision the gate admitted, while it runs.
    running: list[socket.socket] = []

    class OneAtATime(handler):  # type: ignore[misc,valid-type]
        # Applied to the connection's socket before any request line is read.
        timeout = BODY_WAIT_SECS
        clock = _SlotClock()

        @staticmethod
        def stop_if_client_gone(_layer: object, _inputs: object) -> None:
            # The whole body was read before the decision started, so a client
            # still waiting for its answer sends nothing more: end of stream
            # means it left. A reset raises ConnectionResetError on its own.
            if not running:
                return
            conn = running[0]
            wait = conn.gettimeout()
            conn.settimeout(0)
            try:
                if conn.recv(1, socket.MSG_PEEK) == b"":
                    raise ConnectionAbortedError("the client closed the connection")
            except BlockingIOError:
                pass
            finally:
                conn.settimeout(wait)

        def do_POST(self) -> None:
            if self.path.rstrip("/") != DECIDE_PATH:
                super().do_POST()
                return
            body = self._read_body()
            if body is None:
                return
            # jevk5 reads the body by Content-Length; it now comes from memory.
            self.rfile = io.BytesIO(body)
            if not gate.acquire(timeout=wait_secs):
                self._reply(503, b'{"error": "busy: another decision is running"}')
                return
            running.append(self.connection)
            self.clock.start()
            try:
                with _log_disk_waits("plumb-4b"):
                    super().do_POST()
            except ConnectionError:
                # Nobody is left to read an answer, so none is sent.
                pass
            finally:
                self.clock.stop()
                running.clear()
                gate.release()

        def _read_body(self) -> bytes | None:
            # The whole body by one deadline, or None once a reply (or nothing,
            # for a client that stopped sending) has been given.
            self.close_connection = True
            try:
                length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                length = -1
            if length < 0 or length > _BODY_MAX_BYTES:
                self._reply(413, b'{"error": "request body too large or unsized"}')
                return None
            deadline = time.monotonic() + BODY_WAIT_SECS
            chunks: list[bytes] = []
            remaining = length
            try:
                while remaining > 0:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return None
                    # Each read waits only for what is left of the one deadline.
                    self.connection.settimeout(left)
                    chunk = self.rfile.read1(min(remaining, 65536))
                    if not chunk:
                        return None
                    chunks.append(chunk)
                    remaining -= len(chunk)
            except OSError:
                # The client stalled or went away mid-body; nobody is reading.
                return None
            if time.monotonic() > deadline:
                return None
            self.connection.settimeout(BODY_WAIT_SECS)
            return b"".join(chunks)

        def _reply(self, status: int, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

    return OneAtATime


import torch  # noqa: E402
from jevk5.runtime import JevK5  # noqa: E402
from jevk5.server import make_handler  # noqa: E402

torch.set_num_threads(TORCH_THREADS)
torch.set_num_interop_threads(1)

parser = argparse.ArgumentParser()
parser.add_argument("--weights", required=True)
parser.add_argument("--port", type=int, required=True)
args = parser.parse_args()


def _model_device() -> str:
    """``mps`` when this torch can use the Apple Silicon GPU, else ``cpu``."""
    try:
        if torch.backends.mps.is_available():
            return "mps"
    except Exception:
        return "cpu"
    return "cpu"


def _cpu_lacks_native_bf16() -> bool:
    """Whether this is an x86 CPU whose flags name neither avx512_bf16 nor amx_bf16.

    torch computes bfloat16 there by conversion, and float32 gives the same
    answers several times faster; torch's own mkldnn bf16 probe still says yes,
    so the flags decide. Read as ``embeddings_native._linux_x86_64_cpu_flags``
    reads them, which this environment cannot import. Windows has no flags line,
    so there torch's cpuinfo probes read avx512_bf16 and AMX tile support on an
    x86 CPU. No x86 flags line (aarch64, macOS) answers False.
    """
    if sys.platform == "win32":
        try:
            return platform.machine() == "AMD64" and not (
                torch.cpu._is_avx512_bf16_supported() or torch.cpu._is_amx_tile_supported()
            )
        except Exception:
            return False
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as f:
            cpus = [
                set(value.split())
                for key, _, value in (line.partition(":") for line in f)
                if key.strip() == "flags"
            ]
    except OSError:
        return False
    return bool(cpus) and not any(cpu & {"avx512_bf16", "amx_bf16"} for cpu in cpus)


def _windows_job_memory_limit() -> int | None:
    """The memory limit, in bytes, of the Windows job object this process is in.

    ``None`` when the process is in no job, or in one without a process or job
    memory limit. A Windows pod puts its gateway in a job with a memory limit
    (``max_memory_mb``), and this server inherits it. Raises ``OSError``
    when either call fails. Mirrors the ``JOBOBJECT_EXTENDED_LIMIT_INFORMATION``
    layout of ``platform_compat_native``, which this environment cannot import.
    shortcut: reads only the job this process is in directly, not a parent job
    of a nested one; read the chain if a parent job ever sets a tighter limit.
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

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.IsProcessInJob.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.BOOL),
    ]
    kernel32.IsProcessInJob.restype = wintypes.BOOL
    kernel32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryInformationJobObject.restype = wintypes.BOOL
    in_job = wintypes.BOOL()
    if not kernel32.IsProcessInJob(kernel32.GetCurrentProcess(), None, ctypes.byref(in_job)):
        raise OSError(ctypes.get_last_error(), "IsProcessInJob failed")  # type: ignore[attr-defined]
    if not in_job.value:
        return None
    info = _Extended()
    # 9 is JobObjectExtendedLimitInformation; a NULL job is the one this process is in.
    if not kernel32.QueryInformationJobObject(
        None, 9, ctypes.byref(info), ctypes.sizeof(info), None
    ):
        raise OSError(ctypes.get_last_error(), "QueryInformationJobObject failed")  # type: ignore[attr-defined]
    flags = info.BasicLimitInformation.LimitFlags
    limits = [
        limit
        for flag, limit in ((0x100, info.ProcessMemoryLimit), (0x200, info.JobMemoryLimit))
        if flags & flag
    ]
    return min(limits, default=None)


def _float32_fits() -> bool:
    """Whether the machine, and every cgroup this process is in, holds a float32 load.

    The machine needs ``FLOAT32_RAM_FACTOR`` float32 peaks, and each cgroup v2
    ``memory.max`` and ``memory.high`` from this process's cgroup up to the root
    at least one, so a limit that fits bfloat16 never kills or throttles a float32
    load. A level without the file has no memory controller, so no limit there.
    Windows has neither ``os.sysconf`` nor cgroups: there physical memory and the
    memory limit of the job object this process is in decide the same way.
    Anything else unread (cgroup v1, a hidden file, a job that cannot be
    queried) answers False.
    """
    if sys.platform == "win32":
        try:
            import psutil

            if psutil.virtual_memory().total < FLOAT32_RAM_FACTOR * FLOAT32_PEAK_BYTES:
                return False
            limit = _windows_job_memory_limit()
        except Exception:
            return False
        return limit is None or limit >= FLOAT32_PEAK_BYTES
    try:
        if os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") < (
            FLOAT32_RAM_FACTOR * FLOAT32_PEAK_BYTES
        ):
            return False
        # Bytes split at LF only: the kernel prints a group's path raw, in any bytes.
        with open("/proc/self/cgroup", "rb") as f:
            group = next(line[3:] for line in f.read().split(b"\n") if line.startswith(b"0::"))
        cgroup = "/sys/fs/cgroup" + group.decode(errors="surrogateescape").rstrip("/")
        with open(cgroup + "/cgroup.controllers", encoding="utf-8"):
            pass
        while True:
            for name in ("memory.max", "memory.high"):
                try:
                    with open(f"{cgroup}/{name}", encoding="utf-8") as f:
                        limit = f.read().strip()
                except FileNotFoundError:
                    continue
                if limit != "max" and int(limit) < FLOAT32_PEAK_BYTES:
                    return False
            if cgroup == "/sys/fs/cgroup":
                return True
            cgroup = cgroup.rsplit("/", 1)[0]
    except (AttributeError, OSError, StopIteration, ValueError):
        return False


def _dtype(device: str) -> str:
    """``bfloat16``, or ``float32`` on a CPU without native bf16 that has the memory."""
    if device == "cpu" and _cpu_lacks_native_bf16() and _float32_fits():
        return "float32"
    return "bfloat16"


def _load_model(weights: str):
    # jevk5's graph path is CUDA-only, so graphs stay off on every device. A GPU
    # load that fails (a sandbox hiding the device, too little memory) loads on
    # the CPU instead of failing the server.
    device = _model_device()
    dtype = _dtype(device)
    try:
        model = JevK5(weights, device=device, dtype=getattr(torch, dtype), graphs=False)
    except Exception as exc:
        if device == "cpu":
            raise
        print(f"plumb-4b: loading on {device} failed ({exc!r})", file=sys.stderr, flush=True)
        device = "cpu"
        dtype = _dtype(device)
        model = JevK5(weights, device=device, dtype=getattr(torch, dtype), graphs=False)
    print(f"plumb-4b device={device} dtype={dtype}", file=sys.stderr, flush=True)
    return model


model = _load_model(args.weights)
Handler = _one_at_a_time(make_handler(model, "plumb-4b"), QUEUE_WAIT_SECS)
# jevk5 has no step of its own to stop a forward pass at, but the pinned
# transformers model calls each decoder layer as a module, so torch runs this
# check before every layer (on mps, which queues kernels ahead, once per pass).
for layer in model.model.model.layers:
    layer.register_forward_pre_hook(Handler.stop_if_client_gone)  # type: ignore[attr-defined]


class AttestedHandler(Handler):  # type: ignore[misc,valid-type]
    def log_request(self, code: "int | str" = "-", size: "int | str" = "-") -> None:
        # The gateway probes this route every few seconds; logged, it would push
        # the server's own errors out of the log tail the card shows.
        if getattr(self, "path", None) != "/kirocrew-attest":
            super().log_request(code, size)

    def do_GET(self) -> None:
        if self.path == "/kirocrew-attest" and ATTEST:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(ATTEST)))
            for name, value in self.clock.headers().items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(ATTEST)
            return
        super().do_GET()


class LoopbackServer(ThreadingHTTPServer):
    # http.server sets SO_REUSEADDR. On POSIX that only waives TIME_WAIT; on
    # Windows it also lets another socket bind this port while the server is live.
    allow_reuse_address = not sys.platform.startswith("win")

    def server_bind(self) -> None:
        # http.server resolves socket.getfqdn(host) on bind, a system-resolver
        # lookup that can stall for a long time on some macOS hosts while the
        # socket sits bound but not listening. The gateway attests this server
        # by its secret, never by a name, so the lookup buys nothing here.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


LoopbackServer(("127.0.0.1", args.port), AttestedHandler).serve_forever()
