"""One duplex voice session: the person's microphone out, the reply's audio back.

Drives a :class:`~kiro_crew.platform.interfaces.DuplexSession` for the desktop agent's
panel. Speech core did not ask for is dropped. A sentence plays only when the provider's
words for it are that sentence (:func:`kiro_crew.spoken_match.says`); one that does not
play, or gets no audio in :data:`FIRST_AUDIO_SECS`, is answered ``said`` with ``reason:
"fallback"``, for the text-to-speech provider. One sentence is with the provider at a
time, so its wait never counts the sentences before it. The frames are in computer-use.md,
"A duplex voice provider". No audio and no word is stored or logged.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import wave
from collections import deque
from typing import Any, Awaitable, Callable, Iterable

from aiohttp import WSMsgType, web

from kiro_crew.dashboard.stt_stream_endpointer import _VadEndpointer
from kiro_crew.platform.context import redact_via_context
from kiro_crew.platform.interfaces import (
    DUPLEX_ACCOUNT_WAITS,
    DUPLEX_NO_ANSWER,
    DUPLEX_NO_PERMISSION,
    DUPLEX_NOT_READY,
    DUPLEX_TOO_MANY,
    DuplexSession,
    Ended,
    Speech,
    SpeechEnd,
    Transcript,
    UtteranceEnd,
)
from kiro_crew.provider_checks import bounded, let_go
from kiro_crew.spoken_match import readable, says
from kiro_crew.voice_reply import strip_markdown

logger = logging.getLogger(__name__)

#: A sentence with no audio after this long goes to the text-to-speech provider. Twice
#: the slowest tenth measured on two public speech-to-speech models (817 ms).
FIRST_AUDIO_SECS = 1.5
#: Silence this long inside a sentence means the provider stopped working.
STALL_SECS = 5.0
CALL_SECS = 3.0
#: A start can wait for the person to sign in. It ends before that with the page or a grant.
START_SECS = 60.0
MAX_SESSION_SECS = 300.0
#: How long the last transcripts may take once the microphone ended. The slowest measured came
#: after 2.2 s, and a provider listens on for a while after it.
DRAIN_SECS = 5.0

#: The typographic ones alone: plain quotes can be the answer, as code.
CLOSING_QUOTES = "\u201d\u2019\u300d\u300f"
MAX_SAY_CHARS = 2000
MAX_QUEUED = 64
MAX_ID_CHARS = 64
MAX_TEXT_FRAME_BYTES = 6 * MAX_SAY_CHARS + 1024
MAX_PIECE_BYTES = 1024 * 1024
SAMPLE_RATES = range(8000, 48001)

CODE_FAILED = "duplex_failed"
CODE_CAP = "duplex_max_duration"
CODE_REVOKED = "duplex_provider_changed"
#: What listening itself needs is off.
CODE_OFF = "duplex_off"
#: Why a provider did not start, where the page has words for it.
START_CODES = frozenset(
    {
        DUPLEX_NOT_READY,
        DUPLEX_NO_PERMISSION,
        DUPLEX_NO_ANSWER,
        DUPLEX_ACCOUNT_WAITS,
        DUPLEX_TOO_MANY,
    }
)

SAID_DONE = "done"
SAID_INTERRUPTED = "interrupted"
SAID_FALLBACK = "fallback"

Send = Callable[[dict[str, Any]], Awaitable[None]]


class ProviderFailed(Exception):
    """The provider broke its contract or stopped answering. Carries no transcript."""


def longest_secs(text: str) -> float:
    """More time than reading *text* takes: past it, the provider says something else."""
    return 10.0 + 0.5 * len(text)


def as_read(text: str) -> str:
    """*text* as the read-only session speaks it: with no Markdown, and redacted before and after,
    since a word can take its marked shape only once the Markdown is gone."""
    return redact_via_context(strip_markdown(redact_via_context(text)))


def _wav(pcm: bytes, rate: int) -> bytes:
    """*pcm* as the WAV piece the page already plays."""
    out = io.BytesIO()
    with wave.open(out, "wb") as piece:
        piece.setnchannels(1)
        piece.setsampwidth(2)
        piece.setframerate(rate)
        piece.writeframes(pcm)
    return out.getvalue()


class Speaker:
    """The sentences of a reply, given to the provider one at a time."""

    def __init__(self, session: DuplexSession, send: Send) -> None:
        self._session = session
        self._send = send
        self._queue: deque[tuple[str, str]] = deque()
        #: The sentence the provider has now, as ``(id, text)``. Audio for any other id,
        #: none and a stopped one included, is dropped.
        self._now: tuple[str, str] | None = None
        #: Its time ran out: what still comes for it is dropped.
        self._late = False
        self._heard_secs = 0.0
        #: One call to the provider at a time, so a stop never lands on the next sentence.
        self._turn = asyncio.Lock()
        #: Stops still to reach the provider: the next sentence waits for them.
        self._stops = 0
        self._timer: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        #: Resolved with the failure when a timed step finds one.
        self.failed: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    async def say(self, say_id: str, text: str) -> None:
        # What is really read: the page plays it, and gives it to text-to-speech, as this.
        await self._send({"type": "sentence", "id": say_id, "text": text})
        # Markup alone, or the quote that closes a sentence split at its full stop: nothing to read.
        if not text.strip().strip(CLOSING_QUOTES):
            await self._said(say_id, SAID_DONE)
            return
        # One no reading can pass is never asked for: nobody waits for what would not play.
        if len(self._queue) >= MAX_QUEUED or not readable(text):
            await self._said(say_id, SAID_FALLBACK)
            return
        self._queue.append((say_id, text))
        await self._next()

    async def interrupt(self) -> None:
        """The person spoke over the reply, or stopped it: nothing asked for so far plays."""
        self._queue.clear()
        self._drop_now()
        await self._stop_provider()

    async def end(self) -> None:
        """The page ended the capture: a sentence still open is unwanted now."""
        if self._now is not None or self._queue:
            await self.interrupt()

    async def on_speech(self, piece: Speech) -> None:
        if self._now is None or self._late or piece.say_id != self._now[0]:
            return
        say_id, text = self._now
        first = not self._heard_secs
        if first and not says(text, piece.text):
            await self._give_up(say_id, SAID_FALLBACK)
            return
        pcm, rate = piece.pcm16, piece.sample_rate
        if rate not in SAMPLE_RATES or len(pcm) % 2 or not 0 < len(pcm) <= MAX_PIECE_BYTES:
            raise ProviderFailed("speech audio")
        secs = self._heard_secs + len(pcm) / 2 / rate
        # Words or sound beyond the sentence. Nothing of it was sent if this is the first;
        # else it was not heard to its end, so no question in it waits for an answer.
        if secs > longest_secs(text) or (piece.text and not first):
            await self._give_up(say_id, SAID_FALLBACK if first else SAID_INTERRUPTED)
            return
        self._arm(STALL_SECS)
        audio = base64.b64encode(_wav(pcm, rate)).decode("ascii")
        words = {"words": redact_via_context(piece.text)} if first else {}
        self._heard_secs = secs
        await self._send({"type": "speech", "id": say_id, "audio": audio, **words})

    async def on_end(self, end: SpeechEnd) -> None:
        if self._now is None or self._late or end.say_id != self._now[0]:
            return
        say_id, heard = self._now[0], self._heard_secs
        self._drop_now()
        # A backend may take the reply's own echo for the person, so its stop ends this
        # sentence alone: whether the reply stops is the panel's to say.
        whole = SAID_INTERRUPTED if end.reason == SAID_INTERRUPTED else SAID_DONE
        await self._said(say_id, whole if heard else SAID_FALLBACK)
        await self._next()

    async def aclose(self) -> None:
        self._queue.clear()
        self._drop_now()
        if not self.failed.cancel():
            self.failed.exception()
        for task in list(self._tasks):
            task.cancel()
        await _settle(self._tasks)

    async def _next(self) -> None:
        if self._stops:  # whoever stops goes on by itself; the page's reader waits for nobody
            return
        async with self._turn:
            if self._now is not None or self._stops or not self._queue:
                return
            self._now = self._queue.popleft()
            self._arm(FIRST_AUDIO_SECS)
            await self._call(self._session.say(*self._now))

    async def _stop_provider(self) -> None:
        async with self._turn:
            await self._call(self._session.interrupt())

    async def _give_up(self, say_id: str, reason: str) -> None:
        """Say how this sentence ended, stop the provider on it, and go on."""
        if self._now is None or self._now[0] != say_id:
            return
        self._drop_now()
        self._stops += 1
        try:
            # The page first: it has the sentence read elsewhere while the provider stops.
            await self._said(say_id, reason)
            await self._stop_provider()
        finally:
            self._stops -= 1
        await self._next()

    def _drop_now(self) -> None:
        self._now = None
        self._late = False
        self._heard_secs = 0.0
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _arm(self, secs: float) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = asyncio.get_running_loop().call_later(secs, self._time_up)

    def _time_up(self) -> None:
        self._timer = None
        if self._now is None:
            return
        if self._heard_secs:
            self._fail(ProviderFailed("speech stalled"))
            return
        self._late = True  # at once: a piece that comes before the task runs is too late
        task = asyncio.ensure_future(self._give_up(self._now[0], SAID_FALLBACK))
        self._tasks.add(task)
        task.add_done_callback(self._settled)

    def _settled(self, task: "asyncio.Task[None]") -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            self._fail(exc)

    def _fail(self, exc: BaseException) -> None:
        if not self.failed.done():
            self.failed.set_exception(exc)

    async def _said(self, say_id: str, reason: str) -> None:
        await self._send({"type": "said", "id": say_id, "reason": reason})

    async def _call(self, step: Awaitable[None]) -> None:
        try:
            await bounded(lambda: step, CALL_SECS)
        except asyncio.TimeoutError:
            raise ProviderFailed("no answer") from None


async def tell_end(ws: web.WebSocketResponse, code: str) -> None:
    """The one frame that says why the session ends. A page that does not read holds nothing up."""
    if ws.closed:
        return
    try:
        frame = {"type": "error", "code": code, "message": code}
        await asyncio.wait_for(ws.send_json(frame), CALL_SECS)
    except Exception:
        logger.debug("duplex voice error frame not delivered")


async def run_session(
    ws: web.WebSocketResponse,
    session: DuplexSession,
    *,
    ends_utterances: bool,
    silence_ms: int,
    ended: "asyncio.Future[str]",
) -> str:
    """Run *session* over the prepared *ws* to its end, and answer how it ended for the
    audit: ``ok``, ``timeout``, ``revoked`` or ``error``. *ended* resolves with the code of a
    withdrawn grant. The caller closes *ws*."""
    code = ""
    tasks: list[asyncio.Future[Any]] = []
    endpointer = None if ends_utterances else _VadEndpointer(ws, silence_ms=silence_ms)
    speaker = Speaker(session, ws.send_json)
    try:
        starting = asyncio.ensure_future(session.start())
        # The page says nothing before ``ready``, so what comes first is that it has gone.
        gone = asyncio.ensure_future(ws.receive())
        tasks = [starting, gone]
        await asyncio.wait([*tasks, ended], timeout=START_SECS, return_when=asyncio.FIRST_COMPLETED)
        if ended.done():
            # Before ``ready``, so the page still holds every sound of its microphone.
            code = ended.result()
            return "revoked"
        if gone.done():
            return "ok"
        if not starting.done():
            raise ProviderFailed("start")
        if problem := starting.result():
            if problem not in START_CODES:
                raise ProviderFailed("start")
            code = problem
            return "error"
        await _settle([gone])
        await ws.send_json({"type": "ready", "max_duration_ms": int(MAX_SESSION_SECS * 1000)})
        reader = asyncio.ensure_future(_read_page(ws, session, speaker, endpointer))
        relay = asyncio.ensure_future(_relay(ws, session, speaker, endpointer))
        tasks = [reader, relay]
        done, _ = await asyncio.wait(
            [*tasks, ended, speaker.failed],
            timeout=MAX_SESSION_SECS,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if not done:
            code = CODE_CAP
        elif ended in done:
            code = ended.result()
        elif reader in done and reader.result():
            draining = asyncio.ensure_future(_drain(session, speaker, relay))
            tasks.append(draining)
            ends: list[asyncio.Future[Any]] = [draining, ended]
            await asyncio.wait(ends, return_when=asyncio.FIRST_COMPLETED)
            if ended.done():
                code = ended.result()  # after its stop the page takes any end as words missing
                return "revoked"
            draining.result()
        else:
            for task in done:
                task.result()
            if relay in done:
                raise ProviderFailed("ended")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if not ws.closed:
            # The type and our own fixed word: a provider's text may hold a transcript.
            detail = f": {exc}" if isinstance(exc, ProviderFailed) else ""
            logger.warning("duplex voice session failed (%s%s)", type(exc).__name__, detail)
            code = CODE_FAILED
    finally:
        # The microphone's reader first, before a write that can wait for the page. The page
        # holds its audio from the frame on.
        for task in tasks:
            task.cancel()
        if code:
            await tell_end(ws, code)
        await _settle(tasks)
        await speaker.aclose()
        for close in (session.close, *((endpointer.aclose,) if endpointer is not None else ())):
            try:
                await bounded(close, CALL_SECS)
            except Exception as exc:
                logger.warning("duplex voice session did not close (%s)", type(exc).__name__)
    return {"": "ok", CODE_CAP: "timeout", CODE_REVOKED: "revoked", CODE_OFF: "revoked"}.get(
        code, "error"
    )


async def _settle(tasks: "Iterable[asyncio.Future[Any]]") -> None:
    """Cancel *tasks* and wait for them, for :data:`CALL_SECS` at most: a provider may swallow it."""
    if waiting := list(tasks):
        for task in waiting:
            let_go(task)
        await asyncio.wait(waiting, timeout=CALL_SECS)


async def _drain(session: DuplexSession, speaker: Speaker, relay: "asyncio.Future[bool]") -> None:
    """The microphone ended: relay the last transcripts, for :data:`DRAIN_SECS` at most.
    Raises when they may not all have come."""
    await speaker.end()
    await bounded(session.end_audio, CALL_SECS)
    done, _ = await asyncio.wait([relay], timeout=DRAIN_SECS)
    if not done or relay.cancelled() or not relay.result():
        raise ProviderFailed("last words")


async def _read_page(
    ws: web.WebSocketResponse,
    session: DuplexSession,
    speaker: Speaker,
    endpointer: _VadEndpointer | None,
) -> bool:
    """The page's frames until it stops (True) or leaves. A malformed one ends the session."""
    async for msg in ws:
        if msg.type == WSMsgType.BINARY:
            if len(msg.data) % 2:
                return False
            if endpointer is not None:
                endpointer.note_audio(msg.data)
            if not await bounded(lambda: session.send_audio(msg.data), CALL_SECS):
                raise ProviderFailed("audio refused")
            continue
        if msg.type != WSMsgType.TEXT or len(msg.data) > MAX_TEXT_FRAME_BYTES:
            return False
        try:
            frame = json.loads(msg.data)
        except ValueError:
            return False
        kind = frame.get("type") if isinstance(frame, dict) else None
        if kind == "interrupt":
            await speaker.interrupt()
        elif kind == "say":
            say_id, text = frame.get("id"), frame.get("text")
            if not isinstance(say_id, str) or not 0 < len(say_id) <= MAX_ID_CHARS:
                return False
            if not isinstance(text, str) or not 0 < len(text) <= MAX_SAY_CHARS:
                return False
            await speaker.say(say_id, as_read(text))
        else:
            return kind == "stop"
    return False


async def _relay(
    ws: web.WebSocketResponse,
    session: DuplexSession,
    speaker: Speaker,
    endpointer: _VadEndpointer | None,
) -> bool:
    """The provider's events, until it ends. False when it says that it failed."""
    async for event in session.events():
        if isinstance(event, Transcript):
            text = redact_via_context(event.text).strip()
            if endpointer is not None:
                (endpointer.note_final if event.final else endpointer.note_partial)(text)
            # An empty partial too: it takes back what was heard before.
            await ws.send_json({"type": "final" if event.final else "partial", "text": text})
        elif isinstance(event, UtteranceEnd):
            if endpointer is None:
                await ws.send_json({"type": "endpoint", "complete": True})
        elif isinstance(event, Speech):
            await speaker.on_speech(event)
        elif isinstance(event, SpeechEnd):
            await speaker.on_end(event)
        elif isinstance(event, Ended):
            return event.code == SAID_DONE
    return True
