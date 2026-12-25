"""Which rights a wake has that a chat set for itself.

A wake is an inbox message with a time (:mod:`kiro_crew.portable_events`). The store may
be a file another program writes or a service on another machine, so what comes out of it
proves nothing by itself. When a turn sets a wake, the gateway signs the chat, the id, the
time, the text and one answer: whether that turn itself followed the chat's mode
(:func:`setter_follows`). When the wake comes, :func:`wake_follows` reads the answer back.

A wake it says yes to starts a turn as any other background turn of the chat does, with the
same rule (``deny_override.turn_opens_in_chat_mode``) and the mode the chat has at that
moment. Every other wake still comes, as an untrusted turn, whatever that rule says.
"""

from __future__ import annotations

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
#: What of a wake's data is signed. ``tab`` is the tab that set it: two can run on one
#: session, each with a mode of its own. ``born`` is when its conversation began: a new
#: chat can take the name of a deleted one.
_SIGNED = {"text": str, "follows": bool, "history": str, "tab": str, "born": str}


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


def _mac(key: bytes, chat: str, event_id: str, due: float, data: dict[str, Any]) -> str:
    said = [chat, event_id, float(due), *(data[name] for name in _SIGNED)]
    signed = json.dumps(said, separators=(",", ":"))
    return hmac.new(key, signed.encode(), hashlib.sha256).hexdigest()


def setter_follows(slot: Any) -> bool:
    """Whether the turn *slot* runs now may set a wake that follows the chat's mode: only
    when the turn does so itself. A wake never has a right the turn that set it lacked."""
    from kiro_crew.dashboard.deny_override import turn_follows_chat_mode

    return bool(getattr(slot, "running", False)) and turn_follows_chat_mode(slot) is True


def wake_event(
    chat: str,
    event_id: str,
    due: float,
    text: str,
    *,
    follows: bool,
    history: str = "",
    tab: str = "",
    born: str = "",
) -> dict[str, Any]:
    """The event of a wake that *tab* sets for its session *chat*, whose saved transcript
    is *history* if it has one, and which began at *born*. Blocking: the key may be read
    from disk."""
    key = _key()
    follows = follows is True and key is not None
    data: dict[str, Any] = {
        "text": text,
        "follows": follows,
        "history": history,
        "tab": tab,
        "born": born,
    }
    if key is not None:
        data["mac"] = _mac(key, chat, event_id, due, data)
    return {"id": event_id, "type": WAKE_TYPE, "data": data}


def wake_follows(chat: str, event: dict[str, Any], due: object) -> bool | None:
    """The answer this gateway signed for *event*, which came for the session *chat* with
    the time *due*. None, which gives no right, when it signed no such wake: anything
    missing, changed or moved. Blocking."""
    data = event["data"]
    given = data.get("mac")
    if (
        event["type"] != WAKE_TYPE
        or not all(isinstance(data.get(name), kind) for name, kind in _SIGNED.items())
        or not isinstance(given, str)
        or type(due) not in (int, float)
    ):
        return None
    key = _key()
    if key is None:
        return None
    mac = _mac(key, chat, event["id"], due, data)  # type: ignore[arg-type]
    return (
        data["follows"]
        if hmac.compare_digest(mac.encode(), given.encode("utf-8", "replace"))
        else None
    )
