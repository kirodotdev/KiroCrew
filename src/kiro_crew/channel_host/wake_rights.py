"""Which rights a wake has that a chat set for itself.

A wake is an inbox message with a time (:mod:`kiro_crew.portable_events`). The store may
be a file another program writes or a service on another machine, so what comes out of it
proves nothing by itself. When a turn sets a wake, the gateway signs its inbox, the id, the
time, the text and one answer: whether that turn itself followed the chat's mode
(:func:`setter_follows`). When the wake comes, :func:`wake_follows` reads the answer back.

A wake it says yes to starts a turn as any other background turn of the chat does, with the
same rule (``deny_override.turn_opens_in_chat_mode``) and the mode the chat has at that
moment. Every other wake still comes, as an untrusted turn, whatever that rule says.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The ``type`` of a wake's event.
WAKE_TYPE = "crew.wake"
#: Under a label of its own, so no other signature made with the key reads as a wake.
_MAC_LABEL = b"kirocrew/wakes/v1"
#: What of a wake's data is signed.
_SIGNED = {"text": str, "follows": bool, "due": float}


def _key() -> bytes | None:
    """The key, or None while the token-signing key is not on disk: a wake signed with
    one that a restart forgets would lose its rights without a word."""
    try:
        from kiro_crew.dashboard.token_secret import get_persisted_secret

        secret = get_persisted_secret()
    except Exception:  # noqa: BLE001 - no key means no rights
        logger.debug("wakes: no persisted signing key", exc_info=True)
        return None
    return hmac.new(secret, _MAC_LABEL, hashlib.sha256).digest()


def _mac(key: bytes, inbox: str, event_id: str, data: dict[str, Any]) -> str:
    said = [inbox, event_id, *(data[name] for name in _SIGNED)]
    signed = json.dumps(said, separators=(",", ":"))
    return hmac.new(key, signed.encode(), hashlib.sha256).hexdigest()


def has_key() -> bool:
    """Whether a signature can be made and checked now. Blocking."""
    return _key() is not None


def setter_follows(slot: Any) -> bool:
    """Whether the turn *slot* runs now may set a wake that follows the chat's mode: only
    when the turn does so itself. A wake never has a right the turn that set it lacked."""
    from kiro_crew.dashboard.deny_override import turn_follows_chat_mode

    return bool(getattr(slot, "running", False)) and turn_follows_chat_mode(slot) is True


def wake_event(
    inbox: str, event_id: str, due: float, text: str, *, follows: bool
) -> dict[str, Any]:
    """The event of a wake for *inbox*, which names one conversation
    (``wakes.Conversation``). Blocking: the key may be read from disk."""
    key = _key()
    follows = follows is True and key is not None
    data: dict[str, Any] = {"text": text, "follows": follows, "due": float(due)}
    if key is not None:
        data["mac"] = _mac(key, inbox, event_id, data)
    return {"id": event_id, "type": WAKE_TYPE, "data": data}


def wake_follows(inbox: str, event: dict[str, Any]) -> bool | None:
    """The answer this gateway signed for *event*, which came out of *inbox*. None, which gives no right, when it signed no such wake: anything
    missing, changed or moved. Blocking."""
    data = dict(event["data"])
    if type(data.get("due")) is int:
        with contextlib.suppress(OverflowError):
            data["due"] = float(data["due"])  # JSON on the way may write 5.0 as 5.
    given = data.get("mac")
    if (
        event["type"] != WAKE_TYPE
        or not all(isinstance(data.get(name), kind) for name, kind in _SIGNED.items())
        or not isinstance(given, str)
    ):
        return None
    key = _key()
    if key is None:
        return None
    mac = _mac(key, inbox, event["id"], data)
    return (
        data["follows"]
        if hmac.compare_digest(mac.encode(), given.encode("utf-8", "replace"))
        else None
    )
