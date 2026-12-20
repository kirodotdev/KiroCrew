"""A per-user request limit for the fake ACP backend, shared by every fake process.

Off unless ``KIROCREW_FAKE_ACP_RATE_DIR`` names a directory. Then every
``session/prompt`` of every fake backend process that sees the same directory is
one turn of :data:`CALLS_ENV` model calls (default 3), :data:`CALL_SECS_ENV`
seconds apart (default 1). Each call takes one token from a bucket of
:data:`BURST_ENV` tokens (default 6) that refills at :data:`PER_SEC_ENV` tokens a
second (default 2), kept in ``<dir>/bucket.json`` under an exclusive lock, so the
limit counts every session of the "user" the way Kiro's does.

A call that finds the bucket empty is tried again the way the KAS engine does,
:data:`TRANSPORT_ATTEMPTS` attempts in all, 0.5 s and then 1 s apart, each one a
request against the bucket. When every attempt is refused the prompt fails with
the frame Kiro sends for its per-user limit (``ClientThrottleError``, the same
words), before any reply text, as KAS answers a throttle it could not retry past.

Every attempt is one JSON line in ``<dir>/requests.jsonl``: ``ts``, ``pid``,
``session``, ``id`` (the prompt's ``[[ID:...]]`` marker, if any), ``call`` and
``outcome`` (``ok`` or ``throttled``), and every prompt that failed is a line with
``outcome`` ``failed``.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from typing import Any

from kiro_crew.owner_only_files import owner_only_opener

RATE_DIR_ENV = "KIROCREW_FAKE_ACP_RATE_DIR"
BURST_ENV = "KIROCREW_FAKE_ACP_RATE_BURST"
PER_SEC_ENV = "KIROCREW_FAKE_ACP_RATE_PER_SEC"
CALLS_ENV = "KIROCREW_FAKE_ACP_RATE_CALLS"
CALL_SECS_ENV = "KIROCREW_FAKE_ACP_RATE_CALL_SECS"

TRANSPORT_ATTEMPTS = 3
_ATTEMPT_PAUSES = (0.5, 1.0)
_ID_RE = re.compile(r"\[\[ID:([^\]]+)\]\]")


def active() -> bool:
    return bool(os.environ.get(RATE_DIR_ENV, ""))


def _num(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def throttle_frame() -> dict[str, Any]:
    """The JSON-RPC error Kiro sends for its per-user limit, with a fresh request id."""
    rid = str(uuid.uuid4())
    return {
        "code": -32000,
        "message": (
            "You're sending requests faster than your rate limit allows. Wait a moment "
            "before trying again, or run fewer sessions at the same time. "
            f"(Request ID: {rid})"
        ),
        "data": {
            "errorType": "ClientThrottleError",
            "retryErrorType": "THROTTLING",
            "requestId": rid,
        },
    }


def _take_token(rate_dir: str) -> bool:
    """One request against the shared bucket: True when it had a token.

    The bucket is shared by every fake process, so the read and write hold the
    repository's cross-platform lock (``platform_lock_compat``), which is
    ``flock`` on POSIX and ``msvcrt.locking`` on Windows.
    """
    from kiro_crew.platform_lock_compat import file_lock, open_lock_file

    burst = max(1.0, _num(BURST_ENV, 6.0))
    per_sec = max(0.0, _num(PER_SEC_ENV, 2.0))
    path = os.path.join(rate_dir, "bucket.json")
    lock_path = os.path.join(rate_dir, "bucket.lock")
    with open_lock_file(lock_path) as fd, file_lock(fd):
        now = time.time()
        try:
            with open(path, encoding="utf-8") as fh:
                state = json.load(fh)
            tokens = float(state["tokens"])
            last = float(state["t"])
        except (OSError, ValueError, KeyError):
            tokens, last = burst, now
        tokens = min(burst, tokens + (now - last) * per_sec)
        ok = tokens >= 1.0
        if ok:
            tokens -= 1.0
        with open(path, "w", encoding="utf-8", opener=owner_only_opener) as fh:
            json.dump({"tokens": tokens, "t": now}, fh)
        return ok


def _log(rate_dir: str, row: dict[str, Any]) -> None:
    with open(os.path.join(rate_dir, "requests.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def run_turn(session_id: str, text: str) -> dict[str, Any] | None:
    """Spend one turn's calls; None when every call got through, else the error frame."""
    rate_dir = os.environ.get(RATE_DIR_ENV, "")
    if not rate_dir:
        return None
    calls = max(1, int(_num(CALLS_ENV, 3)))
    gap = max(0.0, _num(CALL_SECS_ENV, 1.0))
    marker = _ID_RE.search(text)
    base = {"pid": os.getpid(), "session": session_id, "id": marker.group(1) if marker else ""}
    for call in range(calls):
        if call:
            time.sleep(gap)
        for attempt in range(TRANSPORT_ATTEMPTS):
            if attempt:
                time.sleep(_ATTEMPT_PAUSES[min(attempt - 1, len(_ATTEMPT_PAUSES) - 1)])
            ok = _take_token(rate_dir)
            _log(
                rate_dir,
                {**base, "ts": time.time(), "call": call, "outcome": "ok" if ok else "throttled"},
            )
            if ok:
                break
        else:
            _log(rate_dir, {**base, "ts": time.time(), "call": call, "outcome": "failed"})
            return throttle_frame()
    return None
