"""Removing the exact credentials an app call sent from what it hands back.

The Kiro call route (``apps/kiro_calls.py``) and the Connection call route
(``apps/connection_calls.py``) both pass an upstream's own error text back to the
app that made the call. An upstream can echo request headers, and a bare token
matches no secret pattern, so the exact values the call sent are removed here first;
each route then runs the app credential pass (:func:`host_redacted_text`) and the
credential scanner itself (``redact_and_truncate``), which is what makes it a
registered redaction sink. One copy of the removal, so the two routes cannot drift.
"""

from __future__ import annotations

from typing import Any

MASK = "[REDACTED]"
#: Most upstream error text the app credential pass reads. An app sees a few hundred
#: characters of it, and the pass runs on the event loop, so a longer text is cut first.
SCAN_LIMIT = 4096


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


def host_redacted_text(text: str) -> str:
    """Upstream *text* through the app credential pass, ``""`` when it cannot run. Blocking.

    The pass is ``app_redaction.redacted_for_app``, the one every app seam uses; text it
    cannot mask is withheld, never handed over as written.
    """
    from kiro_crew.apps.app_redaction import redacted_for_app  # noqa: PLC0415

    try:
        return redacted_for_app(text[:SCAN_LIMIT])
    except Exception:  # noqa: BLE001 - unmasked text never reaches the app
        return ""
