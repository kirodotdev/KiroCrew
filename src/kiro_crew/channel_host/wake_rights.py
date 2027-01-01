"""Which rights a wake-up has that a chat scheduled for itself.

When a turn makes a
row that will wake its chat later (a schedule, a subscription), the gateway signs a grant for
the row (:func:`sign_grant`): the chat's inbox, the row's name, the values that decide what it
sends, and one answer: whether that turn itself followed the chat's mode, or was a listed
channel sender's proven live message, which takes the chat's tool grants alone
(:func:`setter_follows`, :data:`LISTED`). A row is stored on this computer, so each time it sends,
:func:`grant_follows` reads that answer back, and the gateway signs the one ``kiro.*`` event it
sends (:func:`signed_event`) with no more than that. The inbox may be a service on another
machine, so what comes out of it proves nothing by itself: :func:`event_follows` reads the
event's answer back.

A wake-up it says yes to starts a turn as any other background turn of the chat does, with
the same rule (``deny_override.turn_opens_in_chat_mode``) and the mode the chat has at that
moment. One a listed sender's turn set starts a turn like that one
(:func:`runs_as_listed`). Every other wake-up still comes, as an untrusted turn. So a wake-up never has a right
the turn that set it lacked.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from typing import Any, Literal, Union

from kiro_crew.events.api import WATCH_EVENT, WATCH_SERVER

logger = logging.getLogger(__name__)

#: The ``type`` of a wake-up's event. Every ``kiro.*`` type is Kiro Crew's own: its id never
#: repeats for a new occurrence, so a chat drops a repeat of it by the event id.
WAKE_TYPE = "kiro.schedule.due"
OWN_PREFIX = "kiro."
#: Under labels of their own, so no other signature made with the key reads as one of these.
_MAC_LABEL = b"kirocrew/schedule-wakes/event/v1"
_JOB_LABEL = b"kirocrew/schedule-wakes/job/v1"
#: What of an event's data is signed. ``own`` says the whole ``text`` is the setter's own,
#: fixed when the row was made: no server, sender or later step wrote any of it.
_SIGNED = {"text": str, "follows": bool, "own": bool}
#: How a schedule's signature is kept in the job's ``header``: ``<version>:<follows>:<mac>``.
_HEADER_VERSION = "w1"
#: The grant that says no: with no key, and for a turn that lost its right before the row was made.
NO_GRANT = f"{_HEADER_VERSION}:0:"

#: The answer of a turn that a listed channel sender's proven live message started: ordinary
#: tool calls take the chat's Trust, YOLO and saved patterns, and nothing else follows its mode.
LISTED: Literal["listed"] = "listed"
#: What a wake-up may take of the chat: all of its mode, :data:`LISTED`, or nothing.
Follows = Union[bool, Literal["listed"]]
#: *follows* in a stored header. A build that knows no "2" reads it as a no.
_FOLLOWS_CODES: dict[str, Follows] = {"0": False, "1": True, "2": LISTED}
#: The event data key that says :data:`LISTED`, with a signature of its own. ``follows`` stays
#: False beside it, so a build that does not know the key runs the event untrusted.
_LISTED_KEY = "listed"
_LISTED_LABEL = b"kirocrew/schedule-wakes/listed/v1"


def _key(label: bytes) -> bytes | None:
    """The key, or None while the token-signing key is not on disk: a wake-up signed with
    one that a restart forgets would lose its rights without a word."""
    try:
        from kiro_crew.dashboard.token_secret import get_persisted_secret

        secret = get_persisted_secret()
    except Exception:  # noqa: BLE001 - no key means no rights
        logger.debug("schedule wakes: no persisted signing key", exc_info=True)
        return None
    return hmac.new(secret, label, hashlib.sha256).digest()


def key_readable() -> bool:
    """Whether this process holds the persisted signing key, so :func:`event_follows` can
    tell a signed event from one that is not. With no key, every answer is None. Blocking."""
    return _key(_MAC_LABEL) is not None


def _digest(key: bytes, said: list[Any]) -> str:
    signed = json.dumps(said, separators=(",", ":"), ensure_ascii=False)
    return hmac.new(key, signed.encode(), hashlib.sha256).hexdigest()


def _mac(key: bytes, inbox: str, event_id: str, kind: str, due: float, data: dict[str, Any]) -> str:
    return _digest(key, [inbox, event_id, kind, float(due), *(data[name] for name in _SIGNED)])


def setter_follows(slot: Any) -> Follows:
    """What the turn *slot* runs now may give a wake-up it sets: the chat's mode only when the
    turn follows it itself, :data:`LISTED` only when it is a listed sender's own turn. A
    wake-up never has a right the turn that set it lacked."""
    from kiro_crew.dashboard.deny_override import turn_follows_chat_mode, turn_is_listed_senders

    if not getattr(slot, "running", False):
        return False
    if turn_follows_chat_mode(slot) is True:
        return True
    return LISTED if turn_is_listed_senders(slot) else False


def _row_said(inbox: str, subject: str, said: list[Any], follows: Follows) -> list[Any]:
    return [inbox, subject, said, follows]


def sign_grant(inbox: str, subject: str, said: list[Any], *, follows: Follows) -> str:
    """The setter's signed grant, which a stored row (a schedule, a subscription) keeps beside
    itself. Blocking.

    *inbox* is the chat it wakes (``Conversation.inbox``), *subject* names the row (a job's
    name, a subscription's id), and *said* is every value of the row that decides what it
    sends, as plain JSON values, so a row changed on disk does not read as signed. *follows*
    is :func:`setter_follows` of the turn that made the row. Without the key the answer is no.
    """
    key = _key(_JOB_LABEL)
    if key is None:
        return NO_GRANT
    code = "1" if follows is True else "2" if follows == LISTED else "0"
    mac = _digest(key, _row_said(inbox, subject, said, _FOLLOWS_CODES[code]))
    return f"{_HEADER_VERSION}:{code}:{mac}"


def grant_follows(grant: object, inbox: str, subject: str, said: list[Any]) -> Follows:
    """What the row's signed grant says for these values. Anything missing, changed or
    moved is a no, which gives no right. Blocking."""
    if not isinstance(grant, str):
        return False
    header = grant
    parts = header.split(":")
    if len(parts) != 3 or parts[0] != _HEADER_VERSION or parts[1] not in _FOLLOWS_CODES:
        return False
    follows = _FOLLOWS_CODES[parts[1]]
    key = _key(_JOB_LABEL)
    if key is None or not follows:
        return False
    mac = _digest(key, _row_said(inbox, subject, said, follows))
    return hmac.compare_digest(mac.encode(), parts[2].encode("utf-8", "replace")) and follows


def signed_event(
    inbox: str,
    event_id: str,
    due: float,
    text: str,
    *,
    follows: Follows,
    kind: str = WAKE_TYPE,
    own: bool | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The event for *inbox*, which names one conversation
    (``scheduling.chat_wakes.Conversation``). *kind* is a ``kiro.*`` type; *follows* is
    :func:`grant_follows` of the row that sends it, never more. A pure function of its
    arguments and the key, so sending it again is the same event. *own* says the whole
    *text* is the setter's own, fixed when the row was made (a schedule's text, a resource
    wake's URI and instruction); it defaults to yes for a schedule and no for any other type,
    so text a server wrote never passes as the setter's. *extra* keys go into its data
    unsigned (``source``, ``subject``, ``payload``): they give no right, and a ``payload`` makes
    the turn untrusted. Blocking."""
    if not kind.startswith(OWN_PREFIX):
        raise ValueError("only a kiro.* event is signed")
    key = _key(_MAC_LABEL)
    listed = follows == LISTED
    follows = follows is True and key is not None
    own = (kind == WAKE_TYPE) if own is None else own is True
    data: dict[str, Any] = {
        **(extra or {}),
        "text": text,
        "follows": follows,
        "own": own,
        "due": float(due),
    }
    if key is not None:
        data["mac"] = _mac(key, inbox, event_id, kind, due, data)
        if listed and own:
            data[_LISTED_KEY] = _listed_mac(data["mac"])
    return {"id": event_id, "type": kind, "data": data}


def wake_event(
    inbox: str, event_id: str, due: float, text: str, *, follows: Follows
) -> dict[str, Any]:
    """A schedule's event: :func:`signed_event` of type :data:`WAKE_TYPE`."""
    return signed_event(inbox, event_id, due, text, follows=follows)


def runs_in_chat_mode(inbox: str, event: dict[str, Any]) -> bool:
    """Whether *event* starts the chat's own background turn: signed here with a yes, and
    everything the turn reads from it is the setter's own signed text. Any other event, a
    signed one whose text a server wrote or that carries a payload included, is untrusted.
    Blocking."""
    data = event.get("data")
    return (
        event_follows(inbox, event) is True
        and isinstance(data, dict)
        and data.get("own") is True
        and "payload" not in data
    )


#: The gateway-owned server and event a pull request watch polls, and the only payload
#: keys its wake carries (``events.mcp_source``).
_WATCH_SOURCE = f"mcp:{WATCH_SERVER}"
_WATCH_PAYLOAD = {"server": WATCH_SERVER, "event": WATCH_EVENT}
#: Every key a watch wake's data may have: the signed ones, the signature, and the ids
#: ``dashboard.mcp_event_sink.signed_event`` adds. Anything else (a held-text reference
#: included) and the turn would read more than the signed text, so it runs untrusted.
_WATCH_DATA_KEYS = frozenset({*_SIGNED, "due", "mac", "v", "source", "subject", "payload"})


def watch_wake_of(event: dict[str, Any]) -> tuple[str, str] | None:
    """The ``(watch row, occurrence)`` a pull request watch's wake *event* names, or None
    for any other event (a watch row's notice included): its type, its id
    ``evt_<row>_<occurrence>`` of an Event service row (``evs_...``), and the payload
    naming the same row. Parses only; whether it is signed is asked apart."""
    from kiro_crew.events.api import TYPE_MATCH

    if event.get("type") != TYPE_MATCH:
        return None
    data = event.get("data")
    payload = data.get("payload") if isinstance(data, dict) else None
    watch = payload.get("watch") if isinstance(payload, dict) else None
    prefix = f"evt_{watch}_" if isinstance(watch, str) and watch.startswith("evs_") else ""
    event_id = str(event.get("id") or "")
    if not prefix or not event_id.startswith(prefix) or len(event_id) == len(prefix):
        return None
    return str(watch), event_id[len(prefix) :]


def runs_as_watch_wake(inbox: str, event: dict[str, Any]) -> bool:
    """Whether *event* is a pull request watch's wake that starts the chat's own turn, as
    today's engine runs a watch's wake: this gateway signed it with a yes; its signed id
    names the same watch row and occurrence as its payload; that is the row's wake in
    flight now, for this *inbox*, on a row armed under ``channel_servers.watches_on_events``
    by a turn that followed the chat's mode (``dashboard.mcp_wake_held``); its source is
    the gateway-owned ``kirocrew-watch``; and its data holds nothing but the signed text
    and those ids, so the turn reads only what the gateway wrote from typed facts and the
    setter's own words. :func:`runs_in_chat_mode` is not loosened: every other event, a
    watch notice and an opt-in ``deliver: "events"`` row stay untrusted. Blocking."""
    if event_follows(inbox, event) is not True:
        return False
    data = event.get("data")
    if not isinstance(data, dict) or not set(data) <= _WATCH_DATA_KEYS:
        return False
    payload = data.get("payload")
    if (
        data.get("source") != _WATCH_SOURCE
        or not isinstance(payload, dict)
        or set(payload) != {*_WATCH_PAYLOAD, "watch"}
        or any(payload.get(key) != value for key, value in _WATCH_PAYLOAD.items())
    ):
        return False
    found = watch_wake_of(event)
    if found is None:
        return False
    from kiro_crew.dashboard.mcp_wake_held import watch_wake_in_chat_mode

    return watch_wake_in_chat_mode(found[0], found[1], inbox)


def _listed_mac(mac: str) -> str:
    """The signature that says :data:`LISTED` of the one event whose own signature is *mac*."""
    key = _key(_LISTED_LABEL)
    return _digest(key, [mac]) if key is not None else ""


def runs_as_listed(inbox: str, event: dict[str, Any]) -> bool:
    """Whether *event* starts a turn like the listed sender's one that set it
    (:data:`LISTED`): signed here as such, and everything the turn reads from it is the
    setter's own signed text, as :func:`runs_in_chat_mode` asks. Never under
    ``gateway --approval yolo``, where a listed sender's own turn is untrusted too. Blocking."""
    from kiro_crew.safety_override import safety_override

    if safety_override().is_cli_launch is True:
        return False
    data = event.get("data")
    if not isinstance(data, dict) or data.get("own") is not True or "payload" in data:
        return False
    given = data.get(_LISTED_KEY)
    if not isinstance(given, str) or not given or event_follows(inbox, event) is not False:
        return False
    return hmac.compare_digest(_listed_mac(data["mac"]).encode(), given.encode("utf-8", "replace"))


def event_follows(inbox: str, event: dict[str, Any]) -> bool | None:
    """The answer this gateway signed for *event*, which came out of *inbox*. None, which
    gives no right, when it signed no such event: anything missing, changed or moved.
    Blocking."""
    data = event.get("data")
    if not isinstance(data, dict):
        return None
    given, due = data.get("mac"), data.get("due")
    if (
        not isinstance(event.get("type"), str)
        or not event["type"].startswith(OWN_PREFIX)
        or not isinstance(event.get("id"), str)
        or not all(isinstance(data.get(name), kind) for name, kind in _SIGNED.items())
        or not isinstance(given, str)
        or type(due) not in (int, float)
    ):
        return None
    key = _key(_MAC_LABEL)
    if key is None:
        return None
    mac = _mac(key, inbox, event["id"], event["type"], float(due), data)  # type: ignore[arg-type]
    return (
        data["follows"]
        if hmac.compare_digest(mac.encode(), given.encode("utf-8", "replace"))
        else None
    )
