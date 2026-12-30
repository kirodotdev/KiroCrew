"""Each chat's own memo of the texts its saves masked, so an unchanged row is not masked again.

A full save builds every row of the slot's window (``transcript_merge.compose_payload``),
and each build runs the URL and credential passes over the row's text
(``message_entries._build_message_entry_uncached``). The entry cache in
``chat_persistence`` skips that for most rows, but not for a row whose line is over its
per-entry bound, and not at all once the windows of every open chat together pass its
entry or byte bound: each save then evicts the rows the next save needs. This memo
belongs to ONE slot, so neither case depends on what other chats hold.

What it keeps, per text the passes read: a keyed digest of that text and the reading it
was masked in, and either nothing (the passes returned it unchanged, the common case) or
the masked text (only where they changed it). It never keeps the raw text. A hit returns
exactly what the two passes returned for the same text under the same reading.

The key holds every input the passes read besides the text: whether the credential pass
stands down here (``redaction_switch.credential_pass_bypassed``), the reading the plan
takes for this text on this thread (``redaction.reads_as_written_here``), the stream state
(``_TOKEN_PARAM_EXEMPT_SUSPENDED``; a look-behind skips the memo), and the token-parameter
prefix set. The published setting, its generation (``redaction_seams``) and the save's
transcript are the memo's epoch: a change empties it. A pass that spans a generation change, or that failed closed,
is not kept.

Bound: a full save calls :meth:`SaveMaskMemo.sweep`, which drops what neither this save
nor the one before it read, so the memo holds at most two saves' texts of this slot's own
window, and goes with the slot.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import hmac
import secrets
import threading
from collections.abc import Callable, Iterator
from typing import Any

from kiro_crew import redaction_seams

#: Per-process MAC key: the digested text may hold a credential, so a kept digest must
#: not be checkable offline against a guessed text. Never stored or logged.
_SALT = secrets.token_bytes(32)

#: The memo the current save builds its rows with, set by :func:`using`.
_CURRENT: contextvars.ContextVar[tuple[SaveMaskMemo, object] | None] = contextvars.ContextVar(
    "kirocrew_save_mask_memo", default=None
)


class SaveMaskMemo:
    """One slot's masked texts by keyed digest (module docstring)."""

    __slots__ = ("_lock", "_epoch", "_current", "_previous")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._epoch: tuple[int, bool, object] | None = None
        # digest -> None (the passes left the text as it was) or the masked text.
        self._current: dict[bytes, str | None] = {}
        self._previous: dict[bytes, str | None] = {}

    def __len__(self) -> int:
        with self._lock:
            return len(self._current) + len(self._previous)

    def mask(self, text: str, passes: Callable[[str], str], attachments: object = None) -> str:
        """``passes(text)``, or what it returned for this text under this reading.
        *attachments* is the save's ``(sessions directory, stem)``, part of the epoch."""
        # The epoch is read first: a setting that changes after it moves it, so a pass
        # read under the new setting is never stored under a key read under the old one.
        epoch = _epoch(attachments)
        key = _key(text)
        if key is None:
            return passes(text)
        with self._lock:
            if self._epoch != epoch:
                self._epoch, self._current, self._previous = epoch, {}, {}
            if key in self._current:
                kept = self._current[key]
                return text if kept is None else kept
            if key in self._previous:
                kept = self._previous.pop(key)
                self._current[key] = kept
                return text if kept is None else kept
        masked = passes(text)
        if _epoch(attachments) != epoch or _failed_closed(masked):
            return masked
        with self._lock:
            if self._epoch == epoch:
                self._current[key] = None if masked == text else masked
        return masked

    def sweep(self) -> None:
        """End of a full save: keep this save's texts and the one before's, drop the rest."""
        with self._lock:
            self._previous, self._current = self._current, {}


def _epoch(attachments: object) -> tuple[int, bool, object]:
    return (redaction_seams.generation(), redaction_seams.published_off(), attachments)


def _failed_closed(masked: str) -> bool:
    from kiro_crew.security.redaction import REDACTION_UNAVAILABLE_TAG

    return REDACTION_UNAVAILABLE_TAG in masked


def _key(text: str) -> bytes | None:
    """The keyed digest of *text* and of every other input the passes read here, or
    ``None`` where the memo does not apply (a stream's look-behind is set)."""
    from kiro_crew.atomic_write import on_event_loop
    from kiro_crew.security import redaction
    from kiro_crew.security.redaction_structured import compat, known_key, readings
    from kiro_crew.security.redaction_switch import credential_pass_bypassed

    if compat._LOOK_BEHIND.get() is not None:
        return None
    # The loop itself, not ``reads_as_written_here(text)``: the credential pass asks
    # that of the URL pass's output, which can be longer than *text*.
    flags = bytes(
        (
            credential_pass_bypassed(),
            bool(on_event_loop()),
            bool(redaction._TOKEN_PARAM_EXEMPT_SUSPENDED.get()),
            bool(readings.JSON_READING.get()),
            bool(known_key.ESCAPED_QUOTES.get()),
        )
    )
    prefixes = tuple(redaction._token_param_exempt_prefixes())
    mac = hmac.new(_SALT, flags + len(prefixes).to_bytes(8, "big"), hashlib.sha256)
    for part in (text, *prefixes):
        raw = part.encode("utf-8", errors="surrogatepass")
        mac.update(len(raw).to_bytes(8, "big") + raw)
    return mac.digest()


def of_slot(slot: Any) -> SaveMaskMemo | None:
    """*slot*'s memo, made on first use; ``None`` for an object that cannot hold one."""
    memo = getattr(slot, "_save_mask_memo", None)
    if isinstance(memo, SaveMaskMemo):
        return memo
    memo = SaveMaskMemo()
    try:
        slot._save_mask_memo = memo
    except (AttributeError, TypeError):
        return None
    return memo


@contextlib.contextmanager
def using(slot: Any, attachments: object) -> Iterator[SaveMaskMemo | None]:
    """Build rows inside this block with *slot*'s memo (:func:`mask`), for the
    transcript *attachments* names."""
    memo = of_slot(slot)
    token = _CURRENT.set(None if memo is None else (memo, attachments))
    try:
        yield memo
    finally:
        _CURRENT.reset(token)


def mask(text: str, passes: Callable[[str], str]) -> str:
    """``passes(text)``, through the current save's memo when one is set."""
    current = _CURRENT.get()
    if current is None or not isinstance(text, str):
        return passes(text)
    return current[0].mask(text, passes, current[1])
