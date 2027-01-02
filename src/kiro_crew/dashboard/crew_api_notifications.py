"""``POST /v1/crew/notifications``: put a note in the user's notification bell.

The machine owner may call it, and so may an app credential whose grant holds the
entitlement ``notifications.send`` and the scope ``notifications:send``.
``owner_route`` judges an app credential by the route's row in
``crew_api_scopes.ROUTES`` before this handler runs, entitlement first.

What the gateway sets, never the body:

- The note's ``source``: ``crew-api:<grant id>`` for an app, ``crew-api:owner`` for
  the owner. No installed App's source (``app:<name>``) and no system source can be
  named, so an app cannot read or replace another producer's notes through it.
- The ``crew_api_app`` field: the name the owner saw on the consent page, which the
  bell shows on the note as "From <name>". The app cannot change it.
- The channel, :data:`CHANNEL`, so the owner mutes every app's notes in one place.
- The stack: every note stacks under its sender (the ``source``), and a ``group_key``
  the app sends subdivides only that sender's notes.

An app may send at most :data:`PER_HOUR` notes an hour (the Crew API RFC, "Scopes");
past it the answer is ``429 notification_limited`` with ``Retry-After``. The owner's
calls are not counted. ``Idempotency-Key`` is honoured, so a retry with the same key
answers the first note and sends no second one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import secrets
import time
from collections import deque
from collections.abc import Callable
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY, Caller
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.crew_api_stream_pool import stream_ask
from kiro_crew.notifications.bus import NotificationPayload, NotificationValidationError
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

PATH: Final = "/v1/crew/notifications"
ROUTE_KEY: Final = ("POST", PATH)
OPERATION: Final = "crew_api.notifications.send"
#: The bell channel every Crew API note is published on (``SYSTEM_CHANNELS``).
CHANNEL: Final = "system.crew_api"
#: The note field the bell reads for "From <name>"; set by the gateway only.
APP_LABEL_FIELD: Final = "crew_api_app"
OWNER_SOURCE: Final = "crew-api:owner"
GRANT_SOURCE_PREFIX: Final = "crew-api:"
#: The contract's ``CreateNotificationRequest`` bounds, the bus's own.
TITLE_MAX: Final = 500
BODY_TEXT_MAX: Final = 20000
GROUP_KEY_MAX: Final = 500
PRIORITIES: Final = ("default", "passive")
_FIELDS: Final = frozenset({"title", "body", "priority", "group_key", "conversation"})
#: Room for the longest title and body with every character written as the JSON
#: escape of a surrogate pair (12 bytes), and for the rest of the object.
BODY_MAX: Final = (TITLE_MAX + BODY_TEXT_MAX + GROUP_KEY_MAX) * 12 + 1024
#: The RFC's default per grant: "Each grant sends at most 10 per hour by default".
PER_HOUR: Final = 10
WINDOW_SECS: Final = 3600.0
LIMITER_KEY: Final = "crew_api_notification_limiter"


class _Invalid(Exception):
    """The body is not one the contract allows; ``param`` names the field."""

    def __init__(self, message: str, param: str = "") -> None:
        super().__init__(message)
        self.param = param


class _Place:
    """One note's place in a grant's hour. Compared by identity, never by time."""

    __slots__ = ("at",)

    def __init__(self, at: float) -> None:
        self.at = at


class NotificationLimiter:
    """How many notes each grant sent in the last hour, in this process.

    shortcut: the window lives in memory, so a gateway restart forgives the notes sent
    before it; keep it on the grant record when ``notify_per_hour`` is served.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._sent: dict[str, deque[_Place]] = {}

    def retry_after(self, grant_id: str) -> int:
        """Seconds until *grant_id* may send again; 0 when it may send now."""
        now = self._clock()
        sent = self._sent.get(grant_id)
        if sent is None:
            return 0
        while sent and now - sent[0].at >= WINDOW_SECS:
            sent.popleft()
        if not sent:
            del self._sent[grant_id]
            return 0
        if len(sent) < PER_HOUR:
            return 0
        return max(1, math.ceil(WINDOW_SECS - (now - sent[0].at)))

    def record(self, grant_id: str) -> _Place:
        """Take one place for *grant_id*; hand it to :meth:`refund` if no note is sent."""
        place = _Place(self._clock())
        self._sent.setdefault(grant_id, deque()).append(place)
        return place

    def refund(self, grant_id: str, place: _Place) -> None:
        """Give back *place*, which :meth:`record` took for a note that was not sent.

        It removes that place and no other, so a request that failed while another
        succeeded never frees the place the successful note holds.
        """
        sent = self._sent.get(grant_id)
        if sent is None:
            return
        try:
            sent.remove(place)
        except ValueError:
            pass  # the hour already passed and retry_after dropped it
        if not sent:
            del self._sent[grant_id]


def _fields(raw: bytes) -> dict[str, Any]:
    """The note the body *raw* asks for. Raises :class:`_Invalid`."""
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise _Invalid("the body must be JSON") from exc
    if not isinstance(body, dict):
        raise _Invalid("the body must be a JSON object")
    extra = sorted(set(body) - _FIELDS)
    if extra:
        raise _Invalid(
            "the body takes title, body, priority, group_key and conversation only", extra[0]
        )
    title = body.get("title")
    if not isinstance(title, str) or not title.strip():
        raise _Invalid("title must be a non-empty string", "title")
    if len(title) > TITLE_MAX:
        raise _Invalid(f"title must be at most {TITLE_MAX} characters", "title")
    text = body.get("body", "")
    if not isinstance(text, str) or len(text) > BODY_TEXT_MAX:
        raise _Invalid(f"body must be a string of at most {BODY_TEXT_MAX} characters", "body")
    priority = body.get("priority", "default")
    if priority not in PRIORITIES:
        raise _Invalid("priority must be default or passive", "priority")
    group_key = body.get("group_key")
    if group_key is not None and (
        not isinstance(group_key, str) or not group_key or len(group_key) > GROUP_KEY_MAX
    ):
        raise _Invalid(
            f"group_key must be a non-empty string of at most {GROUP_KEY_MAX} characters",
            "group_key",
        )
    conversation = body.get("conversation")
    if conversation is not None and (
        not isinstance(conversation, str) or not conversation.startswith("conv_")
    ):
        raise _Invalid("conversation must be a conv_ id", "conversation")
    return {
        "title": title,
        "body": text,
        "priority": priority,
        "group_key": group_key,
        "conversation": conversation,
    }


def _app_label(grant_id: str) -> str | None:
    """The name the owner gave consent to for *grant_id*, or ``None``. File IO."""
    from kiro_crew.dashboard import local_authorization as la

    grant = la.gateway_local_authorization().grant(grant_id)
    return None if grant is None else str(grant["client_name"])


async def _audit(request: web.Request, resources: str, error: str = "") -> None:
    """One audit row: ``denied`` with *error*, else ``allowed``. Never the note's text."""
    caller = str(request.get("user") or "unknown")

    def write() -> None:
        sel().log_api_access(
            caller=caller,
            operation=OPERATION,
            outcome="denied" if error else "allowed",
            source="crew_api",
            resources=resources,
            error=error,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("No audit row written for %s", OPERATION)


async def _refused(
    request: web.Request,
    status: int,
    code: str,
    message: str,
    *,
    param: str = "",
    headers: dict[str, str] | None = None,
) -> web.Response:
    await _audit(request, f"status={status}", code)
    response = contract_error(status, code, message, request_id_for(request), headers=headers)
    if param and isinstance(response.body, (bytes, bytearray)):
        body = json.loads(response.body)
        body["error"]["param"] = param
        response.body = json.dumps(body).encode()
    return response


def limiter(app: web.Application) -> NotificationLimiter:
    """The gateway's :class:`NotificationLimiter`, made on first use."""
    found = app.get(LIMITER_KEY)
    if isinstance(found, NotificationLimiter):
        return found
    made = NotificationLimiter()
    app[LIMITER_KEY] = made
    return made


async def _send(request: web.Request) -> web.StreamResponse:
    credential = request.get(CREDENTIAL_KEY)
    if credential is None:
        # Not a verified app credential: the caller must be the machine owner.
        denied = await _host_owner_refusal(request, OPERATION)
        if denied is not None:
            return denied
    grant_id = str(credential.grant_id) if credential is not None else None
    length = request.content_length
    if length is None:
        return await _refused(request, 400, "invalid_request", "the body must carry its length")
    if length > BODY_MAX:
        return await _refused(request, 413, "payload_too_large", "the body is too large")
    raw = await request.read()
    if len(raw) > BODY_MAX:
        return await _refused(request, 413, "payload_too_large", "the body is too large")
    try:
        fields = _fields(raw)
    except _Invalid as invalid:
        return await _refused(request, 400, "invalid_request", str(invalid), param=invalid.param)
    # The caller and body checks above answer a retry as they answer any request. The
    # conversation is loaded inside the work, so a retry of a note already sent replays
    # its 201 even when the caller has since deleted the conversation.
    return await idempotency.run_once(request, fields, lambda: _sent(request, fields, grant_id))


async def _conversation_refusal(
    request: web.Request, conversation: str, grant_id: str | None
) -> web.Response | None:
    """The refusal for a *conversation* the caller cannot attach a note to, or ``None``."""
    store = request.app.get(CONVERSATIONS_KEY)
    try:
        record = (
            None
            if store is None
            else await stream_ask(request, store.load, conversation, Caller(grant_id))
        )
    except OSError:
        return await _refused(
            request, 503, "instance_unavailable", "the conversations are unavailable"
        )
    if record is None:
        # An unknown conversation and another caller's answer alike.
        return await _refused(
            request, 400, "invalid_request", "no such conversation", param="conversation"
        )
    return None


async def _sent(request: web.Request, fields: dict[str, Any], grant_id: str | None) -> web.Response:
    if fields["conversation"] is not None:
        refusal = await _conversation_refusal(request, fields["conversation"], grant_id)
        if refusal is not None:
            return refusal
    if grant_id is not None:
        counts = limiter(request.app)
        wait = counts.retry_after(grant_id)
        if wait:
            return await _refused(
                request,
                429,
                "notification_limited",
                f"this grant sent {PER_HOUR} notifications in the last hour",
                headers={"Retry-After": str(wait)},
            )
        # Taken before the first await, so two requests at once cannot both take
        # the last place; given back below when no note is sent.
        place = counts.record(grant_id)
        try:
            sent = await _deliver(request, fields, grant_id)
        except BaseException:
            counts.refund(grant_id, place)
            raise
        if sent.status != 201:
            counts.refund(grant_id, place)
        return sent
    return await _deliver(request, fields, None)


async def _deliver(
    request: web.Request, fields: dict[str, Any], grant_id: str | None
) -> web.Response:
    label: str | None = None
    if grant_id is not None:
        try:
            label = await asyncio.to_thread(_app_label, grant_id)
        except Exception:
            label = None
        if label is None:
            return await _refused(
                request, 503, "instance_unavailable", "the grant could not be read"
            )
    note_id = f"ntf_{secrets.token_hex(12)}"
    meta: dict[str, Any] = {"crew_api_notification": note_id}
    if grant_id is not None:
        meta[APP_LABEL_FIELD] = label
    if fields["conversation"] is not None:
        meta["crew_api_conversation"] = fields["conversation"]
    source = OWNER_SOURCE if grant_id is None else f"{GRANT_SOURCE_PREFIX}{grant_id}"
    # Every note stacks under its sender, so two apps never share one deck on the
    # shared channel; an app's own group_key subdivides only its own notes.
    group_key = source if fields["group_key"] is None else f"{source}:{fields['group_key']}"
    # A keyed note is written to the notification log before anyone is shown it,
    # so a note the log could not keep is never on screen while the app hears 503.
    # The id is unique, so the key replaces no other note.
    payload = NotificationPayload(
        source=source,
        channel=CHANNEL,
        title=fields["title"],
        body=fields["body"],
        priority=fields["priority"],
        group_key=group_key,
        key=note_id,
        meta=meta,
    )
    state = request.app["state"]
    try:
        state.notification_bus.push(payload)
    except NotificationValidationError:
        return await _refused(request, 400, "invalid_request", "the notification is not valid")
    except Exception:
        logger.warning("Crew API notification delivery failed")
        return await _refused(
            request, 503, "instance_unavailable", "the notification could not be delivered"
        )
    # Acknowledge only a note that reached the notification log: a 201 is kept for
    # its Idempotency-Key, so a note lost to a failed write must not be answered as
    # sent. No await ran since the push, so the stashed write is this note's.
    persisted = getattr(state, "last_notification_persist", None)
    if persisted is not None and not await persisted:
        logger.warning("Crew API notification was not written to the notification log")
        return await _refused(
            request, 503, "instance_unavailable", "the notification could not be saved"
        )
    await _audit(request, f"grant={grant_id or '-'} notification={note_id}")
    return web.json_response(
        {"id": note_id, "object": "notification", "created_at": int(time.time())}, status=201
    )


#: Registered with its own key as ``app_route``, as the Bot and artifact routes are.
api_notification_send = owner_route(_send, OPERATION, app_route=ROUTE_KEY)
