"""Lines a child process may write that no line-oriented JSON reader can use.

One corpus for every reader's "a stray line costs that line" tests, so a new
bad-line shape is added once and every reader is held to it. Each entry is a
factory: the nested line probes the decoder depth, which depends on the thread
that asks, so it is built only when a test asks for it.
"""

from __future__ import annotations

import functools
import gc
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, TypeVar

import pytest

_Test = TypeVar("_Test", bound=Callable[..., Any])


def _refused_depth(codec: str, attempt: Callable[[int], object]) -> int:
    """A nesting depth *attempt* refuses with ``RecursionError``, with room to spare.

    Probed rather than hardcoded: up to 3.13 the interpreter counts levels, and from
    3.14 it measures the C stack of the calling thread, so the ceiling moves with the
    version, the platform and ``ulimit -s``. A call made with slightly less stack in use
    accepts a depth just past the ceiling, so the answer is a tenth past it, and at least
    250 levels. No further: on CI's 3.14 the decoder takes only a fifth more objects than
    the encoder, and an answer for the encoder has to stay ordinary input to the decoder.
    """

    def refused(depth: int) -> bool:
        try:
            attempt(depth)
        except RecursionError:
            return True
        return False

    accepted, depth = 0, 1000
    while not refused(depth):
        accepted, depth = depth, depth * 5 // 4
        if depth > 262144:
            raise AssertionError(f"no nesting up to 2**18 is refused by {codec}")
    while depth - accepted > depth // 50:
        middle = (accepted + depth) // 2
        if refused(middle):
            depth = middle
        else:
            accepted = middle
    return depth + max(250, depth // 10)


def too_deep_to_decode_depth() -> int:
    """Levels of arrays or objects past THIS thread's ``json.loads`` ceiling."""
    return _refused_depth("json.loads", lambda depth: json.loads("[" * depth + "]" * depth))


def too_deep_to_decode() -> str:
    """JSON text nested past THIS thread's DECODER ceiling.

    The decoder's ceiling is higher than the encoder's, so text the encoder refuses
    is still ordinary input to ``json.loads``.
    """
    depth = too_deep_to_decode_depth()
    return "[" * depth + "]" * depth


def nested_objects(depth: int, leaf: Any = "deep") -> dict[str, Any]:
    """``{"nested": {"nested": ... {"leaf": leaf}}}``, *depth* levels around the leaf."""
    payload: dict[str, Any] = {"leaf": leaf}
    for _ in range(depth):
        payload = {"nested": payload}
    return payload


def too_deep_to_encode_depth(**dumps_kwargs: Any) -> int:
    """Levels of OBJECTS past THIS thread's ``json.dumps`` ceiling for *dumps_kwargs*.

    ``indent=2`` stops near 1000 levels up to 3.13 and as deep as a compact dump from
    3.14. Objects, because the encoder takes nearly twice as many arrays there. The
    decoder still accepts this depth. With ``indent`` the output grows with the square
    of the depth, so probe that under :func:`on_a_small_stack`. Callers hold the cyclic
    collector off (``cyclic_gc_quiesced``).
    """
    return _refused_depth(
        "json.dumps", lambda depth: json.dumps(nested_objects(depth), **dumps_kwargs)
    )


def too_deep_to_encode(**dumps_kwargs: Any) -> dict[str, Any]:
    """Nested objects THIS thread's encoder refuses for *dumps_kwargs*."""
    return nested_objects(too_deep_to_encode_depth(**dumps_kwargs))


def on_a_small_stack(test: _Test) -> _Test:
    """Run a sync *test* on a thread with a 1.5 MiB stack where the stack sets the ceiling.

    On an 8 MiB stack 3.14 encodes over 32,000 nested objects, and with ``indent=2``
    that is gigabytes of spaces; the size of the output falls with the square of the
    stack. Not 2 MiB: glibc gives a new thread the stack of a finished one when that is
    at most four times the size asked for, and an ordinary thread's is 8 MiB.
    Up to 3.13 the ceiling is a level count that a smaller stack might not hold, so the
    test runs where it is.
    """
    if sys.version_info < (3, 14):
        return test

    @functools.wraps(test)
    def run(*args: Any, **kwargs: Any) -> Any:
        with ThreadPoolExecutor(max_workers=1) as pool:
            previous = threading.stack_size(1536 * 1024)
            try:
                future = pool.submit(test, *args, **kwargs)
            finally:
                threading.stack_size(previous)
            return future.result()

    return run  # type: ignore[return-value]


def too_deep_line() -> bytes:
    """One newline-terminated line ``json.loads`` refuses with ``RecursionError``."""
    return too_deep_to_decode().encode("ascii") + b"\n"


def too_deep_result_line() -> bytes:
    """A response line whose ``result`` content is nested past the decoder."""
    return ('{"result": {"content": ' + too_deep_to_decode() + "}}\n").encode("ascii")


#: Every newline-terminated line that is not a usable JSON object. Each must be
#: dropped by a reader, never end its stream and never raise out of it.
STRAY_LINES: dict[str, Callable[[], bytes]] = {
    "not-json": lambda: b"not json\n",
    "undecodable": lambda: b"\x80\xff{}\n",
    "null": lambda: b"null\n",
    "scalar": lambda: b"42\n",
    "string": lambda: b'"a string"\n',
    "list": lambda: b"[1]\n",
    "truncated": lambda: b'{"unterminated": \n',
    "over-digit-limit": lambda: b'{"n": ' + b"9" * 5000 + b"}\n",
    "nested-past-the-decoder": too_deep_line,
}


@pytest.fixture
def cyclic_gc_quiesced():
    """Keep a cyclic-GC pass (and any finalizer it runs) out of a deep walk.

    A recursion-limit fixture drives a walker to the bottom of the stack; a
    collection firing there could run an inherited finalizer with no stack
    left. Drain first, disable for the walk, then restore and drain again.
    """
    gc.collect()
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()
        gc.collect()
