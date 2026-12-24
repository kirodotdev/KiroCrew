"""Serve Strands Decider 2B for Kiro Crew's decision seam.

Runs inside the model's own environment, never the gateway's: it imports torch,
transformers, peft and strands_decider, which Kiro Crew does not depend on. The
checkpoint is the LoRA adapter and head; the Qwen base it adapts is mirrored
beside it in ``base/``. Both were downloaded and verified by the gateway, so
nothing here reaches the network.
"""

import argparse
import asyncio
import contextlib
import gc
import json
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
# client's own timeout is 5 s and one CPU inference takes about 3 s, so a request
# queued longer than this would be answered after its caller gave up.
QUEUE_WAIT_SECS = 1.0
# The gateway counts this server ready only once it echoes this secret, so a
# program that took the port while the weights loaded is never mistaken for it.
ATTEST = os.environ.pop("KIROCREW_LOCAL_ATTEST", "")
# Recent decisions the attest route's typical run time is the median of.
_HOLDS_KEPT = 32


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

import torch  # noqa: E402
import uvicorn  # noqa: E402
from fastapi.responses import PlainTextResponse  # noqa: E402
from strands_decider import modeling  # noqa: E402
from strands_decider.server import create_app, get_engine  # noqa: E402

torch.set_num_threads(TORCH_THREADS)
torch.set_num_interop_threads(1)

parser = argparse.ArgumentParser()
parser.add_argument("--weights", required=True)
parser.add_argument("--port", type=int, required=True)
args = parser.parse_args()

# The checkpoint's config names its base by Hub id; the pinned files cannot be
# edited, so the id is replaced with the mirrored copy as the config is read.
BASE_DIR = os.path.join(args.weights, "base")
_from_json = modeling.StrandsDeciderConfig.from_json


def _from_json_local_base(path: str) -> "modeling.StrandsDeciderConfig":
    config = _from_json(path)
    config.base_model = BASE_DIR
    return config


modeling.StrandsDeciderConfig.from_json = staticmethod(_from_json_local_base)  # type: ignore[method-assign]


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


def _load_app(weights: str) -> Any:
    device = _model_device()
    try:
        app = create_app(weights, device=device, model_name="strands-decider-2b")
    except Exception as exc:
        if device == "cpu":
            raise
        print(f"strands-decider: loading on {device} failed ({exc!r})", file=sys.stderr, flush=True)
        app = None
    if app is None:
        _release_mps()
        device = "cpu"
        app = create_app(weights, device=device, model_name="strands-decider-2b")
    print(f"strands-decider device={device}", file=sys.stderr, flush=True)
    return app


app = _load_app(args.weights)


@app.get("/kirocrew-attest", include_in_schema=False)
def _attest() -> PlainTextResponse:
    status = 200 if ATTEST else 404
    return PlainTextResponse(ATTEST, status_code=status, headers=gate.clock.headers())


def _blank_null_criteria(body: bytes) -> bytes:
    # Kiro Crew sends an option with no rubric as ``null``; Strands' schema
    # types every rubric as a string and answers 422 to a null one, which would
    # skip every decision. An empty rubric means the same thing to it.
    try:
        data = json.loads(body)
    except ValueError:
        return body
    questions = data.get("questions") if isinstance(data, dict) else None
    if not isinstance(questions, dict):
        return body
    for question in questions.values():
        criteria = question.get("criteria") if isinstance(question, dict) else None
        if isinstance(criteria, dict):
            for option, rubric in criteria.items():
                if rubric is None:
                    criteria[option] = ""
    return json.dumps(data).encode()


class _NullCriteriaToEmpty:
    """ASGI wrapper applying ``_blank_null_criteria`` to decision requests."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def __call__(self, scope, receive, send):  # type: ignore[no-untyped-def]
        if scope["type"] != "http" or scope.get("path") != "/v1/systemone":
            return await self.inner(scope, receive, send)
        chunks = []
        while True:
            message = await receive()
            chunks.append(message.get("body", b""))
            if not message.get("more_body"):
                break
        body = _blank_null_criteria(b"".join(chunks))
        headers = [(k, v) for k, v in scope["headers"] if k != b"content-length"]
        headers.append((b"content-length", str(len(body)).encode()))
        delivered = False

        async def replay():  # type: ignore[no-untyped-def]
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.inner(dict(scope, headers=headers), replay, send)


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

    Strands' endpoint is synchronous, so its framework runs each request on a
    thread pool of about 40 with no lock, and every inference uses
    ``TORCH_THREADS`` cores. Concurrent requests then oversubscribe the CPU until
    each takes longer than the client waits, and an abandoned request would
    still be computed to the end. A request that cannot start within
    ``QUEUE_WAIT_SECS`` is answered 503 at once; the gate records it as a
    provider error and the caller falls back as it does for any refused
    decision. ``stop_if_client_gone``, registered on each model layer, stops
    the decision in progress before its next layer once its client has closed
    the connection, so the lock is free for the next one.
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


gate = _OneAtATime(_NullCriteriaToEmpty(app), QUEUE_WAIT_SECS)
# Strands has no step of its own to stop a decision at, but the Qwen base it
# adapts calls each decoder layer as a module, so torch runs this check before
# every layer.
for layer in get_engine().model.torso.get_base_model().layers:
    layer.register_forward_pre_hook(gate.stop_if_client_gone)

uvicorn.run(gate, host="127.0.0.1", port=args.port, log_level="warning")
