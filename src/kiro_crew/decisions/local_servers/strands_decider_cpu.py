"""Serve Strands Decider v2 E2B for Kiro Crew's decision seam.

Runs inside the model's own environment, never the gateway's: it imports torch,
transformers and strands_decider, which Kiro Crew does not depend on. The
checkpoint is one merged Gemma 4 model with its readout, downloaded and
verified by the gateway, so nothing here reaches the network.

The model loads as bfloat16 on the Apple silicon GPU, and on a CPU whose x86
flags all name avx512_bf16 or amx_bf16. Otherwise a CPU load is float32 when the
machine has the memory for it, and bfloat16 when it does not.
"""

import argparse
import asyncio
import contextlib
import gc
import os
import sys
import threading
import time
from typing import Any

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")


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
# client's own timeout is 5 s and one CPU inference takes a second or more, so a
# request queued longer than this would be answered after its caller gave up.
QUEUE_WAIT_SECS = 1.0
# The gateway counts this server ready only once it echoes this secret, so a
# program that took the port while the weights loaded is never mistaken for it.
ATTEST = os.environ.pop("KIROCREW_LOCAL_ATTEST", "")
# Recent decisions the attest route's typical run time is the median of.
_HOLDS_KEPT = 32
# What a float32 load holds at its peak, measured on an x86 CPU without native
# bf16: 27.4 GiB while it loads, about 19 GiB once loaded.
FLOAT32_PEAK_BYTES = 28 << 30
# float32 only on a machine with this many times that peak.
FLOAT32_RAM_FACTOR = 1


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


def _x86_cpu_flags() -> list[set[str]]:
    """The flags of each CPU ``/proc/cpuinfo`` lists, or none where it lists none.

    Read as ``embeddings_native._linux_x86_64_cpu_flags`` reads them, which this
    environment cannot import. Only x86 prints a ``flags`` line, so aarch64,
    macOS and Windows answer an empty list. ``plumb_cpu.py`` carries the same
    function, and a test keeps the two equal.
    """
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as f:
            return [
                set(value.split())
                for key, _, value in (line.partition(":") for line in f)
                if key.strip() == "flags"
            ]
    except OSError:
        return []


def _float32_fits() -> bool:
    """Whether the machine, and every cgroup this process is in, holds a float32 load.

    The machine needs ``FLOAT32_RAM_FACTOR`` float32 peaks, and each cgroup v2
    ``memory.max`` and ``memory.high`` from this process's cgroup up to the root
    at least one, so a limit that fits bfloat16 never kills or throttles a float32
    load. A level without the file has no memory controller, so no limit there.
    macOS has no cgroups, so there physical memory alone decides. Anything else
    unread (cgroup v1, a hidden file, Windows) answers False.
    """
    try:
        if os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") < (
            FLOAT32_RAM_FACTOR * FLOAT32_PEAK_BYTES
        ):
            return False
        if sys.platform == "darwin":
            return True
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


def _float32_headroom() -> bool:
    if sys.platform == "darwin":
        return True
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            available = next(
                int(line.split()[1]) << 10 for line in f if line.startswith("MemAvailable:")
            )
        if available < FLOAT32_PEAK_BYTES:
            return False
        with open("/proc/self/cgroup", "rb") as f:
            group = next(line[3:] for line in f.read().split(b"\n") if line.startswith(b"0::"))
        cgroup = "/sys/fs/cgroup" + group.decode(errors="surrogateescape").rstrip("/")
        while True:
            limits = []
            for name in ("memory.max", "memory.high"):
                try:
                    with open(f"{cgroup}/{name}", encoding="utf-8") as f:
                        limit = f.read().strip()
                except FileNotFoundError:
                    continue
                if limit != "max":
                    limits.append(int(limit))
            if limits:
                with open(f"{cgroup}/memory.current", encoding="utf-8") as f:
                    used = int(f.read().strip())
                if min(limits) - used < FLOAT32_PEAK_BYTES:
                    return False
            if cgroup == "/sys/fs/cgroup":
                return True
            cgroup = cgroup.rsplit("/", 1)[0]
    except (IndexError, OSError, StopIteration, ValueError):
        return False


def _dtype(device: str) -> str:
    """``bfloat16`` on the GPU, or on a CPU whose x86 flags all name avx512_bf16 or amx_bf16.

    Otherwise ``float32`` when the machine holds one float32 peak and has one
    free, and ``bfloat16`` when it does not or cannot be read.
    """
    if device != "cpu":
        return "bfloat16"
    cpus = _x86_cpu_flags()
    if cpus and all(cpu & {"avx512_bf16", "amx_bf16"} for cpu in cpus):
        return "bfloat16"
    return "float32" if _float32_fits() and _float32_headroom() else "bfloat16"


import torch  # noqa: E402
import uvicorn  # noqa: E402
from fastapi.responses import PlainTextResponse  # noqa: E402
from strands_decider.server import create_app  # noqa: E402

torch.set_num_threads(TORCH_THREADS)
torch.set_num_interop_threads(1)

parser = argparse.ArgumentParser()
parser.add_argument("--weights", required=True)
parser.add_argument("--port", type=int, required=True)
args = parser.parse_args()


def _model_device() -> str:
    try:
        if torch.backends.mps.is_available():
            return "mps"
    except Exception:
        return "cpu"
    return "cpu"


def _release_mps() -> None:
    gc.collect()
    try:
        torch.mps.empty_cache()
    except Exception:
        pass


def _create(weights: str, device: str, dtype: str) -> Any:
    return create_app(
        weights,
        device=device,
        dtype=dtype,
        model_name="strands-decider-2b",
        queue_timeout=QUEUE_WAIT_SECS,
    )


def _load_app(weights: str) -> Any:
    device = _model_device()
    dtype = _dtype(device)
    try:
        app = _create(weights, device, dtype)
    except Exception as exc:
        if device == "cpu":
            raise
        print(f"strands-decider: loading on {device} failed ({exc!r})", file=sys.stderr, flush=True)
        app = None
    if app is None:
        _release_mps()
        device = "cpu"
        dtype = _dtype(device)
        app = _create(weights, device, dtype)
    print(f"strands-decider device={device} dtype={dtype}", file=sys.stderr, flush=True)
    return app


app = _load_app(args.weights)


@app.get("/kirocrew-attest", include_in_schema=False)
def _attest() -> PlainTextResponse:
    status = 200 if ATTEST else 404
    return PlainTextResponse(ATTEST, status_code=status, headers=gate.clock.headers())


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


class _OneAtATime:
    """ASGI wrapper running one decision request at a time.

    The engine already runs one inference at a time. This wrapper also runs one
    request at a time so that ``stop_if_client_gone``, registered on each model
    layer, stops the decision in progress before its next layer once its client
    has closed the connection, and the lock is free for the next one. A request
    that cannot start within ``QUEUE_WAIT_SECS`` is answered 503 at once;
    ``decide`` records it as a provider error and the caller falls back as it
    does for any refused decision.
    """

    def __init__(self, inner: Any, wait_secs: float) -> None:
        self.inner = inner
        self.wait_secs = wait_secs
        self.lock = asyncio.Lock()
        # Set once the client of the decision in progress has gone.
        self.client_gone = threading.Event()
        self.clock = _SlotClock()

    def stop_if_client_gone(self, _layer: object, _inputs: object) -> None:
        # Runs on the endpoint's worker thread before each model layer.
        if self.client_gone.is_set():
            raise ConnectionAbortedError("the client closed the connection")

    async def __call__(self, scope, receive, send):  # type: ignore[no-untyped-def]
        if scope["type"] != "http" or scope.get("path") != "/v1/systemone":
            return await self.inner(scope, receive, send)
        try:
            await asyncio.wait_for(self.lock.acquire(), timeout=self.wait_secs)
        except asyncio.TimeoutError:
            body = b'{"detail": "busy: another decision is running"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 503,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        gone = self.client_gone = threading.Event()
        watching: list[asyncio.Task[None]] = []

        async def watch_client() -> None:
            # Once the body is in, the server's next message is the disconnect.
            await receive()
            gone.set()

        async def receive_then_watch():  # type: ignore[no-untyped-def]
            message = await receive()
            if not message.get("more_body") and not watching:
                watching.append(asyncio.create_task(watch_client()))
            return message

        self.clock.start()
        try:
            with _log_disk_waits("strands-decider-2b"):
                await self.inner(scope, receive_then_watch, send)
        except ConnectionAbortedError:
            # Its client has gone: there is no one to answer and no error to log.
            pass
        finally:
            self.clock.stop()
            for task in watching:
                task.cancel()
            self.lock.release()


gate = _OneAtATime(app, QUEUE_WAIT_SECS)
# Strands has no step of its own to stop a decision at, but the Gemma 4 decoder
# calls each layer as a module, so torch runs this check before every layer.
for layer in app.state.engine.backend.model.model.language_model.layers:
    layer.register_forward_pre_hook(gate.stop_if_client_gone)

uvicorn.run(gate, host="127.0.0.1", port=args.port, log_level="warning")
