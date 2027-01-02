"""Mask a large artifact body once, for every caller, on one thread of its own.

Every artifact route that returns a body (``_serialize(..., include_content=True)``)
masks it here, with the two passes it hands in (``record_serialization._mask_content``).
A small body is masked with them in the caller's thread, as before. A large one
(:data:`LARGE_BODY_CHARS` and up):

* is masked ONCE for every caller that asks while the pass runs, and the masked text
  is kept for the next caller (:data:`CACHE_MAX_CHARS`). Only masked text is kept.
  A caller that gives up does not stop the pass for the others: nothing cancels it.
  A pass that fails raises to every caller that waits on it: the raw body is never
  returned, and nothing is kept, so a later read tries again.
* waits for its turn on one thread of its own (:data:`_POOL`), so one large body is
  masked at a time and no default-executor worker spends CPU on it. The pass runs in
  the gateway with the gateway's own rules.

Cost: while a new large body is masked (about 20 s for 22 MB), the event loop can
wait up to about half a second at a time for the GIL. A body that is edited again and
again is masked once per edit: each edit is new content.

The cache key is the SHA-256 of the raw body, the companion ``token`` prefix set (the
one platform value the passes read, ``redaction._token_param_exempt_prefixes``) and
the passes themselves. The pass masks with the prefix set in its key, read once by
the caller that started it, so what is kept under a key is what that key's set gives.
The rule table is code, fixed for the life of the process, so it needs no key.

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

logger = logging.getLogger(__name__)

#: A body this long or longer is masked through the shared, off-thread path. Below it
#: the pass takes about a second or less and holds the GIL for milliseconds at a time.
LARGE_BODY_CHARS = 1_000_000
#: Characters of masked text kept. Guards gateway memory: about three bodies at the
#: store's size limit. The oldest entry goes first; a body larger than this is not kept.
CACHE_MAX_CHARS = 64 * 1024 * 1024
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="artifact-mask")
_LOCK = threading.RLock()
#: The passes: ``mask(text, token_param_prefixes=None)``, ``None`` reading the live set.
Passes = Callable[..., str]
_Key = tuple[str, tuple[str, ...], Passes]
_CACHE: OrderedDict[_Key, str] = OrderedDict()
_CACHED_CHARS = 0
_IN_FLIGHT: dict[_Key, Future[str]] = {}


def _plain_scope() -> bool:
    """Whether this call masks with the default context, the only one the key covers."""
    from kiro_crew.atomic_write import on_event_loop
    from kiro_crew.security import redaction
    from kiro_crew.security.redaction_structured import compat, known_key, readings
    from kiro_crew.security.redaction_switch import credential_pass_bypassed

    return not (
        credential_pass_bypassed()
        or redaction._TOKEN_PARAM_EXEMPT_SUSPENDED.get()
        or compat._LOOK_BEHIND.get() is not None
        or not readings.JSON_READING.get()
        or known_key.ESCAPED_QUOTES.get()
        or on_event_loop()
    )


def _prefixes() -> tuple[str, ...]:
    from kiro_crew.security.redaction import _token_param_exempt_prefixes

    return _token_param_exempt_prefixes()


def _keep(key: _Key, masked: str) -> None:
    global _CACHED_CHARS
    if len(masked) > CACHE_MAX_CHARS:
        return
    _CACHE[key] = masked
    _CACHED_CHARS += len(masked)
    while _CACHED_CHARS > CACHE_MAX_CHARS:
        _, old = _CACHE.popitem(last=False)
        _CACHED_CHARS -= len(old)


def _mask_and_settle(key: _Key, text: str, mask_here: Passes) -> str:
    """The pass itself. It settles the cache before its future wakes a waiter, so a
    caller that reads next finds the kept text, or, after a failure, starts a new pass."""
    try:
        masked = mask_here(text, token_param_prefixes=key[1])
    except BaseException:
        with _LOCK:
            _IN_FLIGHT.pop(key, None)
        raise
    with _LOCK:
        _IN_FLIGHT.pop(key, None)
        _keep(key, masked)
    return masked


def masked_body(text: str, mask_here: Passes) -> str:
    """*text* with every credential masked, byte for byte what ``mask_here(text)`` gives.

    *mask_here* is the caller's two passes (URLs, then credentials) in its own thread.
    Blocks the calling thread (a worker, never the event loop) until the text is ready.
    """
    if len(text) < LARGE_BODY_CHARS or not _plain_scope():
        return mask_here(text)
    digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
    prefixes = _prefixes()
    key: _Key = (digest, prefixes, mask_here)
    with _LOCK:
        hit = _CACHE.get(key)
        if hit is not None:
            _CACHE.move_to_end(key)
            return hit
        fut = _IN_FLIGHT.get(key)
        if fut is None:
            fut = _POOL.submit(_mask_and_settle, key, text, mask_here)
            _IN_FLIGHT[key] = fut
    return fut.result()


def _clear_for_tests() -> None:
    global _CACHED_CHARS
    with _LOCK:
        _CACHE.clear()
        _IN_FLIGHT.clear()
        _CACHED_CHARS = 0


__all__ = ["CACHE_MAX_CHARS", "LARGE_BODY_CHARS", "masked_body"]
