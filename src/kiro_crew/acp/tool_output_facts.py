"""The whole-output facts of one tool result, computed off the event loop when large.

A tool result is redacted WHOLE before it is cut (``tool_result_events``), and four
facts read that whole redacted text: the crew log's digest and byte count, the
crew-api ``output_bytes`` and the credential fingerprints. For a 1 MB output that
is about half a second of CPU, too long to hold the event loop for.

:func:`compute` is that work, unchanged. :func:`precompute_frame` runs it in a
worker thread BEFORE the synchronous parser runs, and :func:`offered` hands the
result to the parser's builders through a context variable; a builder calls :func:`facts_for`, which
returns the precomputed facts only when they were made from the very same joined
text, and computes them inline otherwise. So a miss is never wrong, only slower.

The worker runs :func:`compute` inside an event loop of its own, so every
decision the redactor makes on "am I on a loop?"
(``redaction.reads_as_written_here``) reads exactly as it does on the caller's
loop, and the facts are byte-identical to the inline ones. The caller's context
variables (owner view, output seams) travel with it (``asyncio.to_thread`` copies
the context, and ``asyncio.Runner.run`` runs in a copy of that).

The caller awaits the worker before it parses the frame, so frames of one session
are still parsed, and their events yielded, in arrival order.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from kiro_crew.acp.types import TERMINAL_TOOL_STATUSES, UPDATE_TOOL_CALL, UPDATE_TOOL_CALL_UPDATE

#: Joined outputs shorter than this stay inline. A worker still holds the loop for
#: about one GIL switch interval while it runs; inline redaction passes CPython's own
#: 5 ms near 10,000 characters (measured with it: 16 KiB costs the loop 8-15 ms inline,
#: 5 ms here).
OFFLOAD_MIN_CHARS = 16 * 1024


@dataclass(frozen=True)
class OutputFacts:
    """The whole-output facts of *joined*, exactly as the builders compute them."""

    joined: str
    redacted: str
    digest: str
    digest_bytes: int
    #: None when the engine cut the output, which then reports no byte count.
    output_bytes: int | None
    credentials: tuple[tuple[str, str | None], ...]
    #: ``redaction_seams.generation()`` when these were made: a flip of the owner's
    #: redaction setting since then voids them.
    generation: int


def compute(joined: str, update: dict[str, Any] | None = None) -> OutputFacts:
    """Every fact the tool-result builders read from the whole redacted *joined*, the
    output of *update*."""
    from kiro_crew import redaction_seams
    from kiro_crew.acp._dispatch_parts.surfaced_text import _redact
    from kiro_crew.acp._dispatch_parts.tool_result_events import _measure_tool_output
    from kiro_crew.acp.tool_call_facts import _engine_cut, _full_bytes
    from kiro_crew.security.credential_sources import tool_output_fingerprints

    generation = redaction_seams.generation()
    redacted = _redact(joined)
    digest, digest_bytes = _measure_tool_output(redacted)
    cut = update is not None and _engine_cut(update)
    return OutputFacts(
        joined=joined,
        redacted=redacted,
        digest=digest,
        digest_bytes=digest_bytes,
        output_bytes=None if cut else _full_bytes(joined, redacted),
        generation=generation,
        # Only a result the redactor changed can hold a credential worth a
        # fingerprint, so an ordinary result pays nothing extra.
        credentials=tool_output_fingerprints(joined) if redacted != joined else (),
    )


_PRECOMPUTED: contextvars.ContextVar[OutputFacts | None] = contextvars.ContextVar(
    "kirocrew_tool_output_facts", default=None
)


def facts_for(joined: str, update: dict[str, Any]) -> OutputFacts:
    """The facts :func:`precompute_frame` made for *joined* under the current redaction
    setting, else the facts of *joined*, the output of *update*, computed now."""
    from kiro_crew import redaction_seams

    pre = _PRECOMPUTED.get()
    if pre is not None and pre.generation == redaction_seams.generation() and pre.joined == joined:
        return pre
    return compute(joined, update)


#: Large results computed at once, across every session. Each holds the GIL for
#: most of its run, so more at once only slow the loop; a third waits in its thread.
_RUNNING = threading.BoundedSemaphore(2)


def _compute_on_a_loop(joined: str, update: dict[str, Any]) -> OutputFacts:
    """:func:`compute` on a loop of this worker thread's own (the module docstring)."""

    async def run() -> OutputFacts:
        return compute(joined, update)

    with _RUNNING, asyncio.Runner() as runner:
        return runner.run(run())


async def precompute(joined: str, update: dict[str, Any]) -> OutputFacts | None:
    """The facts of *joined*, the output of *update*, from a worker thread, or None
    when it is small enough to stay inline."""
    if len(joined) < OFFLOAD_MIN_CHARS:
        return None
    return await asyncio.to_thread(_compute_on_a_loop, joined, update)


async def precompute_frame(
    msg: Any, parts: Callable[[dict[str, Any]], list[str]]
) -> OutputFacts | None:
    """:func:`precompute` for the tool-result output of the ``session/update`` *msg*,
    joined from *parts* as its builder joins it; None for any other frame."""
    params = getattr(msg, "params", None)
    update = params.get("update") if isinstance(params, dict) else None
    if not isinstance(update, dict):
        return None
    kind = update.get("sessionUpdate")
    status = update.get("status")
    # A ``tool_call`` is a result only when it settles on arrival, which needs a
    # terminal status; any other one is left to the parser alone.
    if kind != UPDATE_TOOL_CALL_UPDATE and not (
        kind == UPDATE_TOOL_CALL and isinstance(status, str) and status in TERMINAL_TOOL_STATUSES
    ):
        return None
    return await precompute("\n".join(parts(update)), update)


@contextlib.contextmanager
def offered(facts: OutputFacts | None) -> Iterator[None]:
    """Offer *facts* to the builders that run inside this block."""
    token = _PRECOMPUTED.set(facts)
    try:
        yield
    finally:
        _PRECOMPUTED.reset(token)
