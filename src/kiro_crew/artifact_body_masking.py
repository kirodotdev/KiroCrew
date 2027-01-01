"""Mask an artifact body once per content, and a large one off the gateway's threads.

Every artifact route that returns a body (``_serialize(..., include_content=True)``)
masks it here, with the two passes it hands in (``record_serialization._mask_content``).
A small body is masked with them in the caller's thread, as before. A large one
(:data:`LARGE_BODY_CHARS` and up):

* is masked ONCE for every caller that asks while the pass runs, and the masked text
  is kept for the next caller (:data:`CACHE_MAX_CHARS`). Only masked text is kept.
  A caller that gives up does not stop the pass for the others: nothing cancels it.
* is masked in a child process (:mod:`kiro_crew.artifact_mask_child`), whose own GIL
  leaves the event loop and every other thread of the gateway free. If the child
  fails, or its code may not be the gateway's (below), the same pass runs in the gateway,
  logged. A child that runs out of time fails the read instead: the scan that took
  it so long is not started again on the gateway's threads. A failure raises: the
  raw body is never returned.
  shortcut: a child that can never start (no process slots, a broken interpreter) or
  that the host kills (out of memory) brings back the old cost: that body is then
  masked in the gateway, one at a time, with a warning each time; add a back-off or
  an alarm if it is seen in use.
* waits for its turn on one thread of its own (:data:`_POOL`), so one large body is
  masked at a time and no default-executor worker spends CPU on it.

The cache key is the SHA-256 of the raw body plus the companion ``token`` prefix set
(the one platform value the passes read, ``redaction._token_param_exempt_prefixes``).
The rule table is code, fixed for the life of the process, so it needs no key. The
child's answer is kept only when its code is the code the gateway loaded: the child
sends the ``kiro_crew`` version and the source file of each ``kiro_crew`` module it
loaded, and the gateway refuses the answer when the version differs, a file is
missing or outside its own package folder, or a file changed (the later of mtime and
ctime; mtime alone on Windows, where ctime is the creation time) at or after the OS
started the gateway process. A packed build has no source files: there the version
check stands alone. The answer comes back as JSON, and one that is not well formed is
refused too, and so is one from a package folder other than the one the gateway
loaded, which it records once at import (one folder, no walk).
Limit: the check covers code that changed on disk since the gateway started; it does
not defend against code that already runs as the gateway's own child. The check
relies on the host's clock and file times.

A call whose context changes the passes (an
owner-view scope, an output seam, a stream's look-behind, a suspended or as-written
reading) does not use this path at all: it masks in its own thread as before.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor

from kiro_crew import artifact_mask_child

logger = logging.getLogger(__name__)

#: A body this long or longer is masked through the shared, off-thread path. Below it
#: the pass takes about a second or less and holds the GIL for milliseconds at a time.
LARGE_BODY_CHARS = 1_000_000
#: Characters of masked text kept. Guards gateway memory: about three bodies at the
#: store's size limit. The oldest entry goes first; a body larger than this is not kept.
CACHE_MAX_CHARS = 64 * 1024 * 1024
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="artifact-mask")
_LOCK = threading.RLock()
_CACHE: OrderedDict[tuple[str, tuple[str, ...]], str] = OrderedDict()
_CACHED_CHARS = 0
_IN_FLIGHT: dict[tuple[str, tuple[str, ...]], Future[str]] = {}


def _plain_scope() -> bool:
    """Whether this call masks with the default context, the only one the key covers."""
    from kiro_crew.atomic_write import on_event_loop
    from kiro_crew.security import redaction
    from kiro_crew.security.redaction_structured import compat, readings
    from kiro_crew.security.redaction_switch import credential_pass_bypassed

    return not (
        credential_pass_bypassed()
        or redaction._TOKEN_PARAM_EXEMPT_SUSPENDED.get()
        or compat._LOOK_BEHIND.get() is not None
        or not readings.JSON_READING.get()
        or on_event_loop()
    )


def _mask_large(text: str, prefixes: tuple[str, ...]) -> str:
    """Runs on :data:`_POOL`: the child first, the same passes here if it fails.

    A child that timed out raises :class:`~kiro_crew.artifact_mask_child.ChildMaskTimedOut`
    to every caller: the read fails, and nothing is kept, so a later read tries again.
    """
    try:
        return artifact_mask_child.mask_in_child(text, prefixes)
    except artifact_mask_child.ChildMaskTimedOut:
        raise
    except artifact_mask_child.ChildMaskFailed as exc:
        logger.warning(
            "artifact body of %d characters: the masking child failed (%s); "
            "masking it in the gateway",
            len(text),
            exc,
        )
    return artifact_mask_child.mask(text, prefixes)


def _keep(key: tuple[str, tuple[str, ...]], masked: str) -> None:
    global _CACHED_CHARS
    if len(masked) > CACHE_MAX_CHARS:
        return
    _CACHE[key] = masked
    _CACHED_CHARS += len(masked)
    while _CACHED_CHARS > CACHE_MAX_CHARS:
        _, old = _CACHE.popitem(last=False)
        _CACHED_CHARS -= len(old)


def _settle(key: tuple[str, tuple[str, ...]], fut: Future[str]) -> None:
    with _LOCK:
        _IN_FLIGHT.pop(key, None)
        if fut.exception() is None:
            _keep(key, fut.result())


def masked_body(text: str, mask_here: Callable[[str], str]) -> str:
    """*text* with every credential masked, byte for byte what ``mask_here(text)`` gives.

    *mask_here* is the caller's two passes (URLs, then credentials) in its own thread.
    Blocks the calling thread (a worker, never the event loop) until the text is ready.
    """
    if len(text) < LARGE_BODY_CHARS or not _plain_scope():
        return mask_here(text)
    from kiro_crew.security.redaction import _token_param_exempt_prefixes

    prefixes = _token_param_exempt_prefixes()
    digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
    key = (digest, prefixes)
    with _LOCK:
        hit = _CACHE.get(key)
        if hit is not None:
            _CACHE.move_to_end(key)
            return hit
        fut = _IN_FLIGHT.get(key)
        if fut is None:
            fut = _POOL.submit(_mask_large, text, prefixes)
            _IN_FLIGHT[key] = fut
            fut.add_done_callback(lambda done: _settle(key, done))
    return fut.result()


def _clear_for_tests() -> None:
    global _CACHED_CHARS
    with _LOCK:
        _CACHE.clear()
        _IN_FLIGHT.clear()
        _CACHED_CHARS = 0


__all__ = ["CACHE_MAX_CHARS", "LARGE_BODY_CHARS", "masked_body"]
