"""The texts the credential search found nothing in, so that each is searched once.

Runtime Fabric only. Most of what the gateway redacts it has redacted before: a label, a
title, an environment value, an audit field. :func:`answer` stands in front of the search
in ``redaction._credential_redaction_plan``, which every redactor calls, and says "nothing
found" for a text a search has already found nothing in. Only that verdict is kept. A text
something was found in is searched each time, and neither it nor the finding is held. No
text is too short to keep: a search of an empty one costs more than a digest.

What is held is a digest, salted for this process, of the whole text and of all else its
verdict turns on:

* the companion prefixes whose ``token`` values stay readable, the caller's snapshot or the
  live set, and whether the caller leaves those values to a later run;
* whether this thread reads the text as written only, which its length and an event loop
  decide (``redaction.reads_as_written_here``).

Inside a scope that changes how a text is read (:data:`_SCOPES`) nothing is looked up or
kept. The rule table is built once for the life of the process, as this memory is, so the
digest has no part for it. Nor has it one for the owner's setting: a plan that stands down
does so before it asks here.
"""

from __future__ import annotations

import secrets
from contextvars import ContextVar
from typing import Any

from kiro_crew.security import redaction
from kiro_crew.security.redaction_structured import compat, headers, known_key, readings
from kiro_crew.security.redaction_switch import always_scan

#: The most it takes. An entry is a 128-bit digest and its room in a set.
MEMORY_BYTES = 8 * 1024 * 1024
ENTRY_BYTES = 128
MAX_ENTRIES = MEMORY_BYTES // ENTRY_BYTES

#: What stands in front of a text for each half of its digest.
_KEYS = (secrets.token_hex(16), secrets.token_hex(16))
_HALF = (1 << 64) - 1

#: The digests asked about since the last turn-over, and the ones before it. At half the
#: bound the first becomes the second, so a text that is asked about again stays. No lock:
#: each step is one operation on a set, and a thread that reads between two of them at
#: worst searches a text again.
_young: set[int] = set()
_old: set[int] = set()

#: Set around the search :func:`answer` makes, which comes through the same plan.
_SEARCHING: ContextVar[bool] = ContextVar("kirocrew_clean_text_searching", default=False)

#: The scopes that change how a text is read, each with its value outside them: a stream's
#: window and what it is read between, a cron text's shell quoting, and a reading the
#: detectors make of a text of their own.
_SCOPES: tuple[tuple[ContextVar[Any], object], ...] = (
    (_SEARCHING, False),
    (redaction._TOKEN_PARAM_EXEMPT_SUSPENDED, False),
    (compat._LOOK_BEHIND, None),
    (headers.RAW_OFFSETS, None),
    (headers._WRITTEN, None),
    (known_key.ESCAPED_QUOTES, False),
    (readings.JSON_READING, True),
)


def answer(
    text: str, defer_token_param: bool, token_param_prefixes: tuple[str, ...] | None
) -> tuple[list[tuple[int, int, str]], list[str], dict[int, tuple[str, str]]] | None:
    """The plan for *text*, searched unless a search has found nothing in it before; None
    where the plan must search without this memory. The arguments are the plan's."""
    if type(text) is not str or compat._LOAD_FAILED:
        return None
    for scope, outside in _SCOPES:
        if scope.get() is not outside:
            return None
    # Read once: the search runs under the set the digest names.
    if token_param_prefixes is None:
        prefixes = redaction._token_param_exempt_prefixes()
    else:
        prefixes = redaction._well_formed_token_param_prefixes(token_param_prefixes)
    digest = _digest(text, bool(defer_token_param), redaction.reads_as_written_here(text), prefixes)
    if digest not in _young:
        if digest not in _old:
            searching = _SEARCHING.set(True)
            try:
                # In full, so that a setting turned off since the plan asked here does not
                # leave "nothing found" for a text that was not searched.
                with always_scan():
                    plan = redaction._credential_redaction_plan(
                        text, defer_token_param=defer_token_param, token_param_prefixes=prefixes
                    )
            finally:
                _SEARCHING.reset(searching)
            if any(plan) or not _has_room():
                return plan
        _keep(digest)
    return [], [], {}


def _has_room(frames: int = 32) -> bool:
    # A detector whose JSON read runs out of stack answers "no token" for that one call.
    try:
        return not frames or _has_room(frames - 1)
    except RecursionError:
        return False


def _digest(text: str, *context: object) -> int:
    """Two runs of the interpreter's own keyed hash, 128 bits together. Each starts with a
    secret of this process, so nobody can choose two texts with one digest. It is as fast as
    SHA-256 and never lets go of the interpreter, as ``hashlib`` does for 2,048 bytes or more:
    in a busy process a thread waits far longer to get it back than the digest takes."""
    # A tuple's repr ends at its own bracket, so where the text begins is never in doubt.
    read = repr(context) + text
    first, second = (hash(key + read) & _HALF for key in _KEYS)
    return first << 64 | second


def _keep(digest: int) -> None:
    global _young, _old
    young = _young
    young.add(digest)
    if len(young) >= MAX_ENTRIES // 2:
        _old, _young = young, set()
