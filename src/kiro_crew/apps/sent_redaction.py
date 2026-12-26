"""Removing the exact credentials an app call sent from what it hands back.

The Kiro call route (``apps/kiro_calls.py``) and the Connection call route
(``apps/connection_calls.py``) both pass an upstream's own error text back to the
app that made the call. An upstream can echo request headers, and a bare token
matches no secret pattern, so the exact values the call sent are removed here first;
each route then runs the app credential pass (``app_redaction``) and the credential
scanner itself (``redact_and_truncate``), which is what makes it a registered
redaction sink. One copy of the removal, so the two routes cannot drift.
"""

from __future__ import annotations

from typing import Any

MASK = "[REDACTED]"


def remove_sent(value: Any, sent: list[str] | tuple[str, ...]) -> Any:
    """*value* with every exact token in *sent* replaced by ``[REDACTED]``.

    Every string inside dicts and lists is rewritten, keys included; any other value
    is returned unchanged.
    """
    if isinstance(value, str):
        # The longest first, so a token that holds another is removed whole.
        for token in sorted({t for t in sent if t}, key=len, reverse=True):
            value = value.replace(token, MASK)
        return value
    if isinstance(value, dict):
        return {remove_sent(k, sent): remove_sent(v, sent) for k, v in value.items()}
    if isinstance(value, list):
        return [remove_sent(v, sent) for v in value]
    return value


def sent_removed_text(text: Any, sent: list[str] | tuple[str, ...]) -> str:
    """Upstream *text* with every token the call sent removed; ``""`` when not a string."""
    return remove_sent(text, sent) if isinstance(text, str) else ""
