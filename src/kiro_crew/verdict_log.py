"""Log a repeated decision at INFO once per process, and again when it changes.

Every KAS start projects the agent's spec again, and every spec rebuild runs the
``autoApprove`` filter again, so the lines that state those decisions (a grant
withheld, a server not declared, an owner's list honoured) would repeat on each
start with nothing new in them. :func:`say` logs such a line at INFO the first time
this process meets its key, and again whenever the line for that key differs from
the one it last said. An unchanged repeat goes to DEBUG. :func:`end` is for the
outcome no line states (the grant travels, the guard is off), so that the line is
said at INFO again when the decision comes back.

Only the log line is affected. The permission trail and SEL rows beside each line
are written every time, by their callers, exactly as before.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading

#: Most keys remembered at once. Past it the oldest is dropped, which costs one more
#: INFO line for that key. Each entry is two 16-byte digests. An install meets about
#: one key per agent and server or rule, so this bound is far above what the memo
#: holds in practice. It is a bound, not a tuned value.
MAX_KEYS = 1024

#: Key digest -> digest of the line last said at INFO for it.
_said: dict[bytes, bytes] = {}
_lock = threading.Lock()


def _digest(value: object) -> bytes:
    text = json.dumps(value, sort_keys=True, default=repr, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()[:16]


def say(logger: logging.Logger, key: tuple[object, ...], message: str, *args: object) -> None:
    """Log *message* at INFO unless *key*'s last line was the same one, else at DEBUG.

    Nothing is remembered while the logger's gate drops INFO (``agent.log_level``
    is WARNING by default), so the first start after the gate opens says the line.
    """
    if not logger.isEnabledFor(logging.INFO):
        return
    slot = _digest([logger.name, *key])
    line = _digest([message, *args])
    with _lock:
        repeat = _said.get(slot) == line
        if not repeat:
            _said.pop(slot, None)
            if len(_said) >= MAX_KEYS:
                del _said[next(iter(_said))]
            _said[slot] = line
    logger.log(logging.DEBUG if repeat else logging.INFO, message, *args)


def end(logger: logging.Logger, key: tuple[object, ...]) -> None:
    """Forget *key*'s line: its decision is now one no line states."""
    with _lock:
        _said.pop(_digest([logger.name, *key]), None)
