"""What a dashboard reader who is not the owner receives while redaction is off.

The owner's redaction setting governs only what the owner ALONE reads
(:func:`kiro_crew.redaction_seams.owner_alone`). The chat turn runs inside
``output_seam(CHAT)``, so with the setting off the text it produces (its websocket
frames, its chat SSE events, the rows a history read returns) is as written for every
reader. Each dashboard edge that hands that text to a reader asks who the reader is,
and a reader who is not the owner gets it redacted in full, whatever the setting:

* the websocket send chokepoint (``websocket_hub.WebSocketHub._spawn_ws_send``) and
  the direct sends of a socket's connect snapshot and subagent replay:
  :func:`for_socket`;
* the chat SSE writer (``chat_api.chat_send``): :class:`SseEvents`;
* every HTTP request: :func:`redaction_audience_middleware`, right after token auth
  on both server chains, runs a non-owner request's handler inside
  ``redaction_switch.always_scan``, so each credential pass it makes (a history read,
  a side or thread read, a slot detail) runs in full. A task the handler starts, a
  chat turn a teammate sends among them, inherits the scope and runs redacted in full
  for every reader.

Every one of those edges also hands a non-owner the plain copy of a host sandbox
refusal row (``host_sandbox_refusal``), whatever the setting reads: that row's text
is the machine owner's runbook for the host. The websocket edge also takes the command a
reply hands to the owner off each row of the chat list (``run_yourself_fence``).

A full pass here runs in a fresh :class:`contextvars.Context` under ``always_scan``,
as the live log stream's does (``handlers.updates_streams._stream_safe``), so no seam
or owner view the caller is inside stands it down.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import zlib
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from aiohttp import web

from kiro_crew import redaction_seams
from kiro_crew.dashboard import conditional_get, host_sandbox_refusal, run_yourself_fence
from kiro_crew.dashboard.owner_identity import owner_view_for_request

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: The websocket frames whose ``content`` is one slice of a streamed text. A
#: credential can straddle two slices, so each socket runs its own stream redactor
#: per slot over them, the one the turn itself runs with the setting on.
_STREAMED_FRAMES = frozenset({"chat_chunk", "chat_thinking"})

#: The frame that ends a slot's streams.
_STREAM_END_FRAME = "chat_done"

#: The websocket frame whose ``text`` is one slice of a sub-agent card's text, and the
#: id prefix of a card the chat turn itself streams (a native sub-agent of the turn's
#: agent). Only those slices are as written while the setting is off, so each socket
#: runs its own stream redactor per such card over them; a spawned run's card text is
#: redacted where the run produces it.
_CARD_FRAME = "subagent_chunk"
_NATIVE_CARD = "native:"

#: The frame that ends a card's stream, and a snapshot, which replaces the card's live
#: text with its tail so far and leaves the stream running. A reconnect's replay batch
#: carries both as items.
_CARD_DONE = "subagent_done"
_CARD_SNAPSHOT = "subagent_snapshot"
_CARD_REPLAY_BATCH = "subagent_snapshot_batch"

#: Socket attribute holding ``{(card id, slot): StreamRedactor}``, apart from the
#: slots' streams, so a card cannot take a slot's room. A card that sends text after
#: its done frame, or whose done never reaches this socket, keeps its stream until the
#: slot's ``chat_done`` finds it holding nothing; one that holds a run, or is dropping
#: a value's rest, is kept until the card's done frame (:func:`_end_streams`). A socket
#: that joins while a card runs has the card's stream seeded from the card's text so
#: far (:func:`seed_card_streams`).
_CARD_STREAMS_WS_KEY = "_non_owner_card_streams"

#: Socket attribute holding the ``(card id, slot)`` keys, as a dict used as a set, of
#: the cards whose text this socket withheld at the bound, a join's seed included: none
#: of a card's later slices is sent, whatever the setting reads, until its done frame,
#: which carries its result. So such a card shows no live text here for the rest of its
#: run (its snapshot and result still show), and a mark whose done never reaches this
#: socket stays until the socket closes.
_CARD_WITHHELD_WS_KEY = "_non_owner_withheld_cards"

#: Socket attribute holding ``{(frame type, slot): StreamRedactor}``. Kept across a
#: change of the setting, so a credential that started while it was off is still read
#: whole by the stream it started in.
_STREAMS_WS_KEY = "_non_owner_streams"

#: The most streams one socket holds in each of the two stores. A slice that would need
#: one more is not sent, and no stream is dropped for room: it may hold a value's head.
#: A card withheld so stays withheld on the socket until its done frame.
_MAX_STREAMS_PER_SOCKET = 64

#: The most characters of running cards' text one join seeds, some 50 ms of the loop:
#: four cards with a full 40 000-character tail. A card whose text does not fit what is
#: left is marked withheld, as at :data:`_MAX_STREAMS_PER_SOCKET`.
_MAX_SEED_CHARS_PER_JOIN = 160_000

#: The frames redacted most recently, ``text -> (shown, slot whose streams it ends)``,
#: so one fan-out to N non-owner sockets costs one redaction. A frame whose text and
#: redacted copy together pass :data:`_MAX_FRAME_CHARS` is not kept, so the memo holds
#: at most ``_MAX_FRAMES * _MAX_FRAME_CHARS`` characters.
_MAX_FRAMES = 32
_MAX_FRAME_CHARS = 64 * 1024
_frames: dict[str, tuple[str, str]] = {}
_frames_generation = -1


def _in_full(fn: Callable[..., _T], *args: Any) -> _T:
    """``fn(*args)`` with every credential pass in it run in full."""
    from kiro_crew.security.redaction_switch import always_scan

    def run() -> _T:
        with always_scan():
            return fn(*args)

    return contextvars.Context().run(run)


def _redact_values(value: Any) -> Any:
    """*value*, a decoded JSON document, with every string value redacted."""
    from kiro_crew.security import redact

    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [_redact_values(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_values(item) for key, item in value.items()}
    return value


# ── the audience of a request ──


def request_audience(request: web.Request) -> str:
    """Who reads what *request* is answered with, as a ``redaction_seams`` audience.

    :data:`~kiro_crew.redaction_seams.OWNER_DASHBOARD` for the owner's own session
    (``owner_identity.owner_view_for_request``), and
    :data:`~kiro_crew.redaction_seams.MODEL` for the crew's own agent: a caller that
    proved the internal secret and carries no app claim (kiro-cli, an MCP server), whose
    answer goes to the model. Anything else, an app token included, is
    :data:`~kiro_crew.redaction_seams.NON_OWNER`, and so is a request the check fails on.
    """
    try:
        if request.get("internal_auth") is True and not request.get("app"):
            return redaction_seams.MODEL
        # The machine owner alone: a Shared Crew teammate passes the owner gate, but
        # the owner's OFF covers only what the owner sees; a request the pane relay
        # forwarded for a capability holder is no owner view either.
        if owner_view_for_request(request):
            return redaction_seams.OWNER_DASHBOARD
    except Exception:
        logger.debug("redaction audience: owner check failed; read as non-owner", exc_info=True)
    return redaction_seams.NON_OWNER


@web.middleware
async def redaction_audience_middleware(
    request: web.Request,
    handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
) -> web.StreamResponse:
    """Run the handler of a request the owner does not alone read with every pass in full.

    Inner to token auth, which sets the claims :func:`request_audience` reads. Decided
    whatever the setting reads now: a websocket's handler lives for the socket, and the
    setting can be turned off while it runs.
    """
    if redaction_seams.owner_alone(request_audience(request)):
        return await handler(request)
    from kiro_crew.security.redaction_switch import always_scan

    with always_scan():
        response = await handler(request)
    if isinstance(response, web.Response) and "Content-Encoding" in response.headers:
        # zlib releases the GIL, as conditional_json_response's own gzip does.
        return await asyncio.to_thread(_without_host_detail, response)
    return _without_host_detail(response)


def _without_host_detail(response: web.StreamResponse) -> web.StreamResponse:
    """*response* with every host sandbox refusal row in its body read as a non-owner
    reads it (``host_sandbox_refusal``), whatever the redaction setting reads.

    Any buffered body is checked, whatever its content type: one JSON document or
    JSON lines (an archived transcript). A body the handler already gzipped
    (``conditional_json_response``) is read decompressed and goes out gzipped again,
    with an ``ETag`` of what the non-owner reads. A streamed answer is not buffered
    here: the session export, the one such route a teammate reads, carries no error
    row (``session_export``).
    """
    if not isinstance(response, web.Response):
        return response
    body = response.body
    if not isinstance(body, (bytes, bytearray)):
        return response
    gzipped = response.headers.get("Content-Encoding", "").strip().lower() == "gzip"
    plain = bytes(body)
    try:
        if gzipped:
            plain = zlib.decompress(plain, 31)
        shown = host_sandbox_refusal.body_for_non_owner(plain)
    except zlib.error:
        # Not a body this process wrote: none of it can be read, so none of it goes out.
        return web.json_response(
            {"error": "this answer could not be shown", "code": "host_detail_unreadable"},
            status=500,
        )
    if shown is None:
        return response
    if "ETag" in response.headers:
        response.headers["ETag"] = conditional_get.weak_content_etag(shown)
    response.body = conditional_get.gzip_bytes(shown) if gzipped else shown
    return response


# ── websocket frames ──


def _remember(text: str, shown: str, ends: str) -> str:
    """Keep *shown* as what *text* is for every non-owner socket, and return it."""
    global _frames_generation
    generation = redaction_seams.generation()
    if generation != _frames_generation:
        _frames.clear()
        _frames_generation = generation
    if len(text) + len(shown) > _MAX_FRAME_CHARS:
        return shown
    if len(_frames) >= _MAX_FRAMES:
        del _frames[next(iter(_frames))]
    _frames[text] = (shown, ends)
    return shown


def _socket_streams(ws: Any, key: str = _STREAMS_WS_KEY) -> dict[Any, Any] | None:
    """The stream redactors *ws* holds under *key*, or None for a socket that holds no state."""
    try:
        streams = ws.get(key)
        if not isinstance(streams, dict):
            streams = ws[key] = {}
    except (AttributeError, TypeError):
        return None
    held: dict[Any, Any] = streams
    return held


def _end_streams(ws: Any, slot: str) -> None:
    """Drop the streams of *slot* on *ws*: what they held never streams.

    The slot's saved rows, redacted in full for this socket, show it instead. A card
    stream of the slot is dropped only when it holds nothing: one that still holds a
    run or is dropping a value's rest is kept until the card's done frame, as a card
    kept open past its turn goes on in the next turn on the same slot and its next
    slice may finish that value.
    """
    streams = _socket_streams(ws)
    if streams:
        for key in [key for key in streams if key[1] == slot]:
            del streams[key]
    cards = _socket_streams(ws, _CARD_STREAMS_WS_KEY)
    if cards:
        idle = [
            key
            for key, stream in cards.items()
            if key[1] == slot and not stream.held and not stream.discarding
        ]
        for key in idle:
            del cards[key]


def _streamed_frame(ws: Any, frame: dict[str, Any], kind: str, slot: str) -> str | None:
    """A streamed slice for *ws*: what its stream redactor for the slot lets out.

    None when *ws* already holds :data:`_MAX_STREAMS_PER_SOCKET` streams: a slice of
    one more is not sent, and its slot's saved rows show it at ``chat_done``, so no
    redactor that holds a credential's head is ever dropped.
    """
    from kiro_crew.security import StreamRedactor

    shown = _in_full(_redact_values, frame)
    streams = _socket_streams(ws)
    if streams is not None:
        stream = streams.get((kind, slot))
        if stream is None:
            if len(streams) >= _MAX_STREAMS_PER_SOCKET:
                return None
            stream = streams[(kind, slot)] = StreamRedactor()
        shown["data"]["content"] = _in_full(stream.feed, frame["data"]["content"])
    return json.dumps(shown)


def _card_key(frame: Any) -> tuple[str, str] | None:
    """``(card id, slot)`` of a native sub-agent card's frame, or None for any other."""
    data = frame.get("data") if isinstance(frame, dict) else None
    if not isinstance(data, dict):
        return None
    card, slot = data.get("id"), data.get("slot")
    if not (isinstance(card, str) and card.startswith(_NATIVE_CARD)):
        return None
    return (card, slot) if isinstance(slot, str) and slot else None


def _start_card_stream(streams: dict[Any, Any], withheld: dict[Any, Any], key: Any) -> Any:
    """A new stream for card *key* in *streams*, or None when the socket already holds
    :data:`_MAX_STREAMS_PER_SOCKET` card streams: the card is marked withheld instead."""
    from kiro_crew.security import StreamRedactor

    if len(streams) >= _MAX_STREAMS_PER_SOCKET:
        withheld[key] = True
        return None
    stream = streams[key] = StreamRedactor()
    return stream


def _card_frame(ws: Any, text: str, off: bool) -> Any:
    """A native sub-agent card's frame for *ws*, or :data:`_NOT_STREAMED` for a frame
    that goes as any other.

    A card's text slice goes through the socket's stream redactor for the card. A
    stream starts only while the setting is off and goes on after it is turned on,
    until the card's done frame (alone or in a replay batch) ends it, or its slot's
    ``chat_done`` finds it holding nothing (:func:`_end_streams`): a card kept open
    past its turn goes on in the next turn on the same slot, and its next slice may
    finish a value whose head the stream holds. What a stream holds when the done
    frame ends it never streams, as that frame carries the card's result. A snapshot
    of the card (alone or in a replay batch) leaves the stream running, since the
    card's next slice may finish a value whose head the stream read, and none of its
    text is fed to the stream: when its ``streaming`` ends with the run the stream
    still holds, as written or redacted in full, this socket gets a copy without that
    run, redacted in full, so the slice that releases the run does not show it twice;
    otherwise the snapshot goes as any other frame. A slice that would need a new
    stream while *ws* already holds :data:`_MAX_STREAMS_PER_SOCKET` card streams is not
    sent (None), and no stream is dropped for room; nor is any later slice of that card,
    whatever the setting reads and however much room frees, until its done frame
    (:data:`_CARD_WITHHELD_WS_KEY`). A socket that joins while a card runs has that
    card's stream seeded from the card's text so far (:func:`seed_card_streams`).
    Decided before the shared frame memo and never kept in it, so no socket's frame
    skips its own streams.
    """
    from kiro_crew.security import redact

    kinds = (_CARD_FRAME, _CARD_DONE, _CARD_SNAPSHOT, _CARD_REPLAY_BATCH)
    if not any(f'"{kind}"' in text for kind in kinds):
        return _NOT_STREAMED
    streams = _socket_streams(ws, _CARD_STREAMS_WS_KEY)
    withheld = _socket_streams(ws, _CARD_WITHHELD_WS_KEY)
    # With no card state on this socket only a slice while off has a stream to start.
    if streams is None or withheld is None:
        return _NOT_STREAMED
    if not (streams or withheld or (off and f'"{_CARD_FRAME}"' in text)):
        return _NOT_STREAMED
    try:
        frame = json.loads(text)
    except ValueError:
        return _NOT_STREAMED
    data = frame.get("data") if isinstance(frame, dict) else None
    if not isinstance(data, dict):
        return _NOT_STREAMED
    if frame.get("type") == _CARD_FRAME:
        key = _card_key(frame)
        if key in withheld:
            return None
        if key is None or not isinstance(data.get("text"), str):
            return _NOT_STREAMED
        stream = streams.get(key)
        if stream is None:
            if not off:
                # On, and no stream began while off: the slice goes as any other frame.
                return _NOT_STREAMED
            stream = _start_card_stream(streams, withheld, key)
            if stream is None:
                return None
        shown = _in_full(_redact_values, frame)
        shown["data"]["text"] = _in_full(stream.feed, data["text"])
        return json.dumps(shown)
    items = data.get("items") if frame.get("type") == _CARD_REPLAY_BATCH else [frame]
    cut = False
    for item in items if isinstance(items, list) else ():
        key = _card_key(item)
        if key is None:
            continue
        if item.get("type") == _CARD_DONE:
            streams.pop(key, None)
            withheld.pop(key, None)
        elif item.get("type") == _CARD_SNAPSHOT and key in streams:
            held, streaming = streams[key].held, item["data"].get("streaming")
            if not (held and isinstance(streaming, str)):
                continue
            # The replay builds a non-owner's snapshot redacted in full, run included.
            run = held if streaming.endswith(held) else _in_full(redact, held)
            if run and streaming.endswith(run):
                item["data"]["streaming"] = streaming[: len(streaming) - len(run)]
                cut = True
    return json.dumps(_in_full(_redact_values, frame)) if cut else _NOT_STREAMED


def seed_card_streams(ws: Any, cards: Any) -> None:
    """Seed *ws*'s card streams from the text so far of each native card still running
    in *cards*, so a socket that joins mid-card reads the head of a value the card's
    next slice finishes.

    *cards* is what ``DashboardState.native_subagent_snapshots()`` returns: a running
    card's ``streaming`` is the raw tail of what its slices carried. Only while the
    setting is off, and only for a card with text that *ws* holds neither a stream nor
    a mark for; at the bound, or past :data:`_MAX_SEED_CHARS_PER_JOIN` of text seeded
    by this join, the card is marked withheld instead (:func:`_start_card_stream`).
    Each tail is fed in full, its output discarded. A malformed card is skipped, and a
    socket that holds no state is left alone. Called as a socket that does not read as
    the owner joins (``WebSocketHub.register_ws``).

    Costs: every running card is seeded whatever the socket's scope, so on an app
    socket a card it never receives keeps its stream until the socket closes, and past
    the bound such cards withhold the app's own later ones. Each seed is one full pass
    over a tail of up to 40 000 characters, some 12 ms on the loop; the budget caps a
    join at about four such passes. A single value longer than that tail that began
    before the join is not read whole.
    """
    if not redaction_seams.published_off():
        return
    running: list[tuple[tuple[str, str], str]] = []
    for card in cards if isinstance(cards, list) else ():
        key = _card_key({"data": card})
        text = card.get("streaming") if key is not None else None
        if key is not None and card.get("done") is False and isinstance(text, str) and text:
            running.append((key, text))
    streams = _socket_streams(ws, _CARD_STREAMS_WS_KEY) if running else None
    withheld = _socket_streams(ws, _CARD_WITHHELD_WS_KEY) if running else None
    if streams is None or withheld is None:
        return
    left = _MAX_SEED_CHARS_PER_JOIN
    for key, text in running:
        if key in streams or key in withheld:
            continue
        if len(text) > left:
            withheld[key] = True
            continue
        stream = _start_card_stream(streams, withheld, key)
        if stream is not None:
            left -= len(text)
            _in_full(stream.feed, text)


def _non_owner_text(ws: Any, text: str, off: bool) -> str | None:
    card = _card_frame(ws, text, off)
    if card is not _NOT_STREAMED:
        return card
    if not off:
        # On: a streamed slice goes as the turn's own redactor let it out, or through
        # the socket's stream redactor for a stream that began while the setting was
        # off, so a credential that straddles the change is read whole. Every other
        # frame is redacted in full, as while off: one built from what was read while
        # the setting was off (a cached subagent task, say) may still hold it.
        streamed = _on_streamed(ws, text)
        if streamed is not _NOT_STREAMED:
            return streamed
    hit = _frames.get(text)
    if hit is not None and _frames_generation == redaction_seams.generation():
        shown, ends = hit
        if ends:
            _end_streams(ws, ends)
        return shown
    try:
        frame = json.loads(text)
    except ValueError:
        from kiro_crew.security import redact

        return _remember(text, _in_full(redact, text), "")
    ends = ""
    data = frame.get("data") if isinstance(frame, dict) else None
    if isinstance(data, dict) and isinstance(data.get("slot"), str) and data["slot"]:
        kind, slot = frame.get("type"), data["slot"]
        if kind in _STREAMED_FRAMES and isinstance(data.get("content"), str):
            return _streamed_frame(ws, frame, kind, slot)
        if kind == _STREAM_END_FRAME:
            _end_streams(ws, slot)
            ends = slot
    redacted = _in_full(_redact_values, frame)
    # A frame the pass leaves as it was keeps its own bytes.
    return _remember(text, text if redacted == frame else json.dumps(redacted), ends)


#: What :func:`_on_streamed` answers for a frame that is not a streamed slice.
_NOT_STREAMED: Any = object()


def _on_streamed(ws: Any, text: str) -> Any:
    """A streamed slice for a non-owner socket while the setting is on, or
    :data:`_NOT_STREAMED` for any other frame (a ``chat_done`` ends the slot's streams).

    A slice of a stream that began while the setting was off goes on through the
    socket's redactor for it, which read its head, until the slot's ``chat_done``. A
    slice of a stream the turn started with the setting on goes as it is: the turn's
    own redactor held back header and value together, and a change to off then
    releases them in one slice.
    """
    if not any(f'"{kind}"' in text for kind in (*_STREAMED_FRAMES, _STREAM_END_FRAME)):
        return _NOT_STREAMED
    try:
        frame = json.loads(text)
    except ValueError:
        return _NOT_STREAMED
    data = frame.get("data") if isinstance(frame, dict) else None
    if not (isinstance(data, dict) and isinstance(data.get("slot"), str) and data["slot"]):
        return _NOT_STREAMED
    kind = frame.get("type")
    if kind in _STREAMED_FRAMES and isinstance(data.get("content"), str):
        if (kind, data["slot"]) in (_socket_streams(ws) or {}):
            return _streamed_frame(ws, frame, kind, data["slot"])
        return text
    if kind == _STREAM_END_FRAME:
        _end_streams(ws, data["slot"])
    return _NOT_STREAMED


def socket_reads_as_owner(ws: Any, owner_sockets: Any) -> bool:
    """Whether *ws* reads as the owner for redaction: an owner socket no teammate opened.

    A Shared Crew teammate's socket is an owner socket, so every owner frame reaches it,
    but it carries ``teammate_access.TEAMMATE_WS_FLAG`` and reads as any non-owner.
    """
    from kiro_crew.shared_crew.teammate_access import TEAMMATE_WS_FLAG

    if ws not in owner_sockets:
        return False
    getter = getattr(ws, "get", None)
    return not (callable(getter) and getter(TEAMMATE_WS_FLAG, False) is True)


def for_socket(ws: Any, text: str, *, owner: bool) -> str | None:
    """The frame *text* as socket *ws* may receive it, or None to send it nothing.

    *owner*: whether *ws* is an owner socket (``DashboardState._owner_ws_clients``,
    filled from ``is_owner_dashboard_request`` at connect). An owner socket gets *text*
    as it is. Any other socket gets the text of a streamed slice
    (:data:`_STREAMED_FRAMES`) through its own stream redactor for the slot while the
    setting is off, so a credential split across two slices is caught whole; a stream
    that began while it was off stays on that redactor until the slot's ``chat_done``
    whatever the setting reads, so turning it on mid-reply cannot release a credential
    whose head streamed while it was off (:func:`_on_streamed`). The text slices of a
    native sub-agent card get the same, one stream redactor per card, which a snapshot
    of the card leaves running, until the card's done frame, or the slot's
    ``chat_done`` when it holds nothing; a card withheld at the bound stays withheld on
    the socket until its done frame (:func:`_card_frame`), and a socket that joins while
    a card runs has that card's stream seeded from the card's text so far
    (:func:`seed_card_streams`). While the setting is off, every other frame reaches
    such a socket with every string value redacted in full; while it is on, as it is. A
    frame that cannot be redacted is not sent. Asked for every non-owner frame whatever
    the setting reads (the hub's chokepoint does).
    """
    if owner:
        return text
    try:
        text = host_sandbox_refusal.text_for_non_owner(text)
        text = run_yourself_fence.text_for_non_owner(text)
        return _non_owner_text(ws, text, redaction_seams.published_off())
    except Exception:
        logger.warning("a frame for a non-owner socket could not be redacted; not sent")
        return None


def for_reader(text: str, *, owner: bool) -> str | None:
    """The data *text* of one status-stream event as its reader may receive it, or
    None to send it nothing.

    The status stream (``/api/stream``) fans one note out to every reader, the
    owner's own tab and any other (a Shared Crew teammate, an app token), and the
    note was built inside the owner's seam, so with the setting off it may hold what
    only the owner may read. An owner reader gets *text* as it is; any other gets
    every string value of the JSON document redacted in full whatever the setting
    reads (text that is not JSON is redacted whole). A text that cannot be redacted
    is not sent.
    """
    if owner:
        return text
    try:
        text = host_sandbox_refusal.text_for_non_owner(text)
        try:
            value = json.loads(text)
        except ValueError:
            from kiro_crew.security import redact

            return _in_full(redact, text)
        return json.dumps(_in_full(_redact_values, value))
    except Exception:
        logger.warning("a status event for a non-owner reader could not be redacted; not sent")
        return None


# ── chat SSE events ──


class SseEvents:
    """The chat SSE events one request may read.

    As built for a request the owner alone reads (:func:`request_audience`), decided
    once per request; for any other, while the setting is off, every string value of
    each event redacted in full. A ``chunk`` event is one slice of the streamed reply,
    so their text runs through one stream redactor for the request; a run of chunks
    that began while the setting was off stays on it when the setting is turned on, as
    a non-owner socket's slices do (:func:`_on_streamed`), so the change cannot release a
    credential whose head streamed while it was off. What it holds back goes out as one
    more ``chunk`` event before the next other event, and at :meth:`close`.
    """

    def __init__(self, request: web.Request) -> None:
        self._owner = redaction_seams.owner_alone(request_audience(request))
        self._stream: Any = None
        self._last_chunk: dict[str, Any] | None = None

    def events(self, event: str) -> list[str]:
        """The events to write for the built event *event*, in order."""
        if self._owner:
            return [event]
        event = host_sandbox_refusal.text_for_non_owner(event)
        off = redaction_seams.published_off()
        if not off and (self._stream is None or '"chunk"' not in event):
            return [*self.close(), event]
        try:
            decoded = json.loads(event)
            if isinstance(decoded, dict) and decoded.get("type") == "chunk":
                if isinstance(decoded.get("content"), str):
                    return self._chunk(decoded)
            if not off:
                return [*self.close(), event]
            return [*self.close(), json.dumps(_in_full(_redact_values, decoded))]
        except Exception:
            logger.warning("a chat SSE event for a non-owner could not be redacted; not sent")
            return []

    def _chunk(self, event: dict[str, Any]) -> list[str]:
        from kiro_crew.security import StreamRedactor

        if self._stream is None:
            self._stream = StreamRedactor()
        self._last_chunk = event
        content = _in_full(self._stream.feed, event["content"])
        if not content:
            return []
        shown = _in_full(_redact_values, event)
        shown["content"] = content
        return [json.dumps(shown)]

    def done(self) -> bytes:
        """The end of the stream: every held event, then ``[DONE]``."""
        return (
            b"".join(f"data: {event}\n\n".encode() for event in self.close()) + b"data: [DONE]\n\n"
        )

    def close(self) -> list[str]:
        """What the chunk stream still holds, as one ``chunk`` event; ``[]`` when nothing."""
        stream, last, self._stream = self._stream, self._last_chunk, None
        if stream is None or last is None:
            return []
        try:
            tail = _in_full(stream.flush)
            if not tail:
                return []
            shown = _in_full(_redact_values, last)
        except Exception:
            logger.warning("a chat SSE event for a non-owner could not be redacted; not sent")
            return []
        shown["content"] = tail
        return [json.dumps(shown)]
