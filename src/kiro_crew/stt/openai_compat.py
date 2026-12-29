"""Speech-to-text through an OpenAI-compatible API: live over Realtime, files over REST.

One provider, ``openai_compatible``, reaching any server that speaks the OpenAI
speech wire: OpenAI itself, or a self-hosted one (vLLM, LocalAI, Speaches, ...).

- **Live** dictation and Meetings use the Realtime transcription socket,
  ``<base>/realtime?intent=transcription``: PCM16 at 24 kHz goes up as
  ``input_audio_buffer.append``, and ``...input_audio_transcription.delta`` /
  ``.completed`` events come back. The server is told to wait for explicit
  ``input_audio_buffer.commit`` calls (``turn_detection: null``), because the
  newest Realtime models refuse server-side turn detection; this module decides
  the turn boundaries itself with :class:`kiro_crew.stt.vad.Endpointer`, the endpointer
  the local provider uses.
- **Files** (a voice memo, an upload) use ``POST <base>/audio/transcriptions``.
- **Live without Realtime.** A server that only has ``/audio/transcriptions`` (the
  common self-hosted case) is detected at connect time and driven by
  :class:`_ChunkedSession`: the same endpointer cuts the speech into turns and each turn
  is uploaded as a WAV. Finals arrive one turn late and there are no partials.

**Where the audio goes is the owner's decision, not the agent's.** ``config.json``
is agent-writable, so neither the endpoint nor the key may live there: a
prompt-injected agent that could set the base URL would redirect every meeting to
a host it controls and collect the bearer token with it. Both are read from two
fixed dashboard-vault entries instead (:data:`VAULT_BASE_URL`,
:data:`VAULT_API_KEY`), which the agent cannot read or write. Only the model name
is ordinary config. A cleartext ``http`` endpoint is accepted for a literal
private-network address (loopback, RFC 1918, link-local) alone; everything else
must be ``https``.

This module imports numpy and the network library only inside functions, so the config
loader can read :func:`openai_model_name` on the boot path.
"""

from __future__ import annotations

import array
import asyncio
import base64
import contextlib
import io
import ipaddress
import json
import logging
import re
import sys
import wave
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, AsyncIterator, NamedTuple, TypeGuard
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from kiro_crew.stt.engine import Availability

logger = logging.getLogger(__name__)

PROVIDER = "openai_compatible"

#: The dashboard-vault entries this provider reads (Settings > Secrets). Fixed
#: names, never a name taken from config: a reference the agent could rewrite
#: would let it read any other vault entry through this provider.
VAULT_BASE_URL = "OPENAI_STT_BASE_URL"
VAULT_API_KEY = "OPENAI_STT_API_KEY"

DEFAULT_BASE_URL = "https://api.openai.com/v1"
#: ``stt.openai_model`` has no default. Which models a server serves is the
#: server's business (a self-hosted one rarely serves OpenAI's ids), and the
#: repository rule is that no concrete model id is a default
#: (docs/system-specs/common/model-selection.md). Unset is "not configured".
OPENAI_MODEL_UNSET = ""
_MODEL_MAX = 128
#: Hosted ids (``gpt-4o-transcribe``) and self-hosted ones (``Systran/faster-whisper-small``).
_MODEL_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z._:/@+-]*")

CODE_NOT_CONFIGURED = "stt_openai_not_configured"
CODE_AUTH = "stt_openai_auth_failed"
CODE_FAILED = "stt_openai_failed"
#: Every code a session's ``error`` event can carry; the dashboard has text for each.
SESSION_ERROR_CODES = frozenset({CODE_NOT_CONFIGURED, CODE_AUTH, CODE_FAILED})

#: The Realtime API takes 24 kHz PCM16; the dashboard sends 16 kHz.
INPUT_RATE_HZ = 16000
WIRE_RATE_HZ = 24000
#: The Realtime API refuses a commit of under 100 ms of audio.
MIN_COMMIT_MS = 100
#: A turn is cut at this length even while the speaker keeps talking.
MAX_TURN_MS = 15000
#: Audio that never contained speech is discarded after this long, not transcribed.
IDLE_DISCARD_MS = 5000
#: How long past the idle cut a turn ending on loud frames is held, for a word that
#: is just starting to latch the endpointer (a latch takes six 20 ms frames).
_ONSET_GRACE_MS = 1000
DEFAULT_SILENCE_MS = 700

_CONNECT_SECS = 15
_FINAL_SECS = 20
_MAX_FRAME_BYTES = 4 * 1024 * 1024
_FAILED_TURNS_FATAL = 3
#: Bounds on what a server's events may make this session hold. A turn is at most
#: ``MAX_TURN_MS`` of speech, a few hundred characters; past these the server is
#: misbehaving and the session ends with ``stt_openai_failed`` instead of growing.
_MAX_TURN_TEXT_CHARS = 8192
_MAX_OPEN_TURNS = 32
#: Every non-terminal event (partials and finals) the relay has not yet taken.
_MAX_QUEUED_EVENTS = 256
#: OpenAI's item ids are ``item_`` and about twenty characters; a longer one is refused
#: where it would be stored, so 32 open turns cannot hold 32 frames' worth of id.
_MAX_ITEM_ID_CHARS = 128
#: Realtime error codes named in the gateway log as they are; any other code is logged
#: as "unrecognised", because the server writes it and could put a line break in it.
_KNOWN_ERROR_CODES = frozenset(
    {
        "invalid_api_key",
        "invalid_request_error",
        "invalid_value",
        "insufficient_quota",
        "model_not_found",
        "rate_limit_exceeded",
        "server_error",
        "session_expired",
        "unknown_parameter",
    }
)
_LOST_TURNS_MESSAGE = "The speech server could not transcribe part of the audio."
_DRAIN_TIMEOUT_MESSAGE = "The speech server did not finish transcribing in time."
_OVERFLOW_MESSAGE = "The speech server sent more than a turn can hold."
#: ``/audio/transcriptions`` accepts at most this much (OpenAI's documented limit).
MAX_FILE_BYTES = 25 * 1024 * 1024


def openai_model_name(value: object) -> str | None:
    """The model id *value* names, or None when unusable. Surrounding space is dropped.

    The one rule both writers apply: ``PUT /api/config/stt`` stores only a value
    this accepts and the loader keeps only what this accepts. The id travels in a
    JSON body and a form field, never in a path or a shell, so the shape check is
    about keeping junk out of config rather than about injection.
    """
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not name or len(name) > _MODEL_MAX or not _MODEL_RE.fullmatch(name):
        return None
    return name


# ── endpoint ──


@dataclass(frozen=True)
class Endpoint:
    """Where the audio goes and how to authenticate there."""

    base_url: str
    api_key: str
    #: True when the owner did not set a URL and the OpenAI default applies.
    default_url: bool


class EndpointError(Exception):
    """The vault holds no usable endpoint. ``code`` and the text are safe to show."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _is_private_literal(host: str) -> bool:
    """Whether *host* is a LITERAL loopback, RFC 1918 or link-local address.

    Literal only: a name is resolved by a hosts file or a resolver the owner does not
    control, so it is no proof the request stays on a network they own. An unusual
    numeric spelling (``127.1``, ``0x7f.1``) fails to parse and so counts as public,
    which fails toward ``https``. Plain ``http`` there is the owner's own choice for a
    server on their network; across the internet it would put the key and the audio in
    cleartext.
    """
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def validate_base_url(raw: str) -> str:
    """The normalised base URL, or raise :class:`EndpointError`.

    ``https`` anywhere; ``http`` only for a literal private-network address. No user info,
    query or fragment: user info is how a URL that reads as one host is made to
    dial another. The text of *raw* is never put in the error: it comes from the
    vault and may carry a credential pasted into the wrong field.
    """
    try:
        parts = urlsplit(raw.strip())
        parts.port  # raises on a malformed port
    except ValueError:
        raise EndpointError(
            CODE_NOT_CONFIGURED, "The stored base URL is not a valid URL."
        ) from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise EndpointError(CODE_NOT_CONFIGURED, "The stored base URL must be an http(s) URL.")
    if "@" in parts.netloc or parts.query or parts.fragment:
        raise EndpointError(
            CODE_NOT_CONFIGURED, "The stored base URL must not carry credentials or a query."
        )
    if parts.scheme == "http" and not _is_private_literal(parts.hostname):
        raise EndpointError(
            CODE_NOT_CONFIGURED,
            "A base URL that is not a private-network address must use https.",
        )
    return raw.strip().rstrip("/")


def resolve_endpoint() -> Endpoint:
    """Read the endpoint from the vault. BLOCKING (vault file I/O); call off the loop."""
    from kiro_crew.config.paths import config_dir
    from kiro_crew.secrets.vault import SecretVault

    try:
        found = SecretVault(config_dir()).get_many([VAULT_BASE_URL, VAULT_API_KEY])
    except Exception as exc:
        # The class only: a vault path or entry name does not belong in a log line.
        logger.warning("openai_compatible STT: the vault could not be read: %s", type(exc).__name__)
        raise EndpointError(CODE_NOT_CONFIGURED, "The secrets vault could not be read.") from None
    url_secret, key_secret = found.get(VAULT_BASE_URL), found.get(VAULT_API_KEY)
    raw_url = url_secret.reveal().strip() if url_secret is not None else ""
    api_key = key_secret.reveal().strip() if key_secret is not None else ""
    if "\r" in api_key or "\n" in api_key:
        raise EndpointError(CODE_NOT_CONFIGURED, "The stored API key is not a single line.")
    if not raw_url:
        if not api_key:
            raise EndpointError(
                CODE_NOT_CONFIGURED,
                f"Store {VAULT_API_KEY} (and {VAULT_BASE_URL} for a server other than "
                "OpenAI) under Settings > Secrets.",
            )
        return Endpoint(DEFAULT_BASE_URL, api_key, True)
    return Endpoint(validate_base_url(raw_url), api_key, False)


def configured_model(stt_config: Any) -> str:
    """The model id *stt_config* selects, or :data:`OPENAI_MODEL_UNSET`."""
    return openai_model_name(getattr(stt_config, "openai_model", "")) or OPENAI_MODEL_UNSET


def require_model(stt_config: Any) -> str:
    """The configured model id, or raise :class:`EndpointError` (not configured)."""
    model = configured_model(stt_config)
    if not model:
        raise EndpointError(
            CODE_NOT_CONFIGURED,
            "Choose the speech model your server serves under Settings > Voice (stt.openai_model).",
        )
    return model


def availability(stt_config: Any) -> "Availability":
    """Whether the model and endpoint are configured. Local checks only: no network
    call. BLOCKING (reads the vault)."""
    from kiro_crew.stt.engine import Availability

    try:
        require_model(stt_config)
        resolve_endpoint()
    except EndpointError as exc:
        return Availability(False, exc.code, str(exc))
    return Availability(True)


class _RedirectRefused(Exception):
    """The server answered with a redirect. Never followed: see :func:`_client_session`."""


def _client_session(timeout: Any) -> Any:
    """An ``aiohttp`` session that follows no redirect and decompresses nothing.

    The owner chose where the audio goes by storing the address; a redirect would let
    the server at that address hand the socket, the uploads and the key to a host the
    owner never named, or downgrade ``https`` to cleartext. ``ws_connect`` takes no
    ``allow_redirects``, so the refusal is a trace hook that runs before the next hop.
    """
    import aiohttp

    async def refuse(_session: Any, _context: Any, params: Any) -> None:
        params.response.release()
        raise _RedirectRefused()

    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(refuse)
    # No transparent decompression either: a small compressed reply could expand past
    # every byte bound before the reader sees it. Identity is asked for, and an encoded
    # reply stays encoded, so it fails to parse instead of growing.
    return aiohttp.ClientSession(
        timeout=timeout,
        trace_configs=[trace],
        auto_decompress=False,
        headers={"Accept-Encoding": "identity"},
    )


def _headers(endpoint: Endpoint) -> dict[str, str]:
    return {"Authorization": f"Bearer {endpoint.api_key}"} if endpoint.api_key else {}


def request_language(language_code: str) -> str:
    """The ISO 639-1 code to send for ``stt.language_code``, or ``""`` for auto-detect."""
    code = (language_code or "").strip()
    if not code or code.lower() == "auto":
        return ""
    return code.split("-", 1)[0].lower()


# ── audio ──


class _Resampler:
    """16 kHz to 24 kHz mono PCM16 by linear interpolation, continuous across chunks.

    The position advances 2/3 of an input sample per output sample, kept in thirds
    so no float error accumulates over a long meeting. The unconsumed input tail
    carries into the next chunk, so chunk boundaries leave no click.
    """

    def __init__(self) -> None:
        self._tail: list[int] = []
        self._pos3 = 0

    def process(self, pcm: bytes) -> bytes:
        samples = array.array("h")
        samples.frombytes(pcm[: len(pcm) // 2 * 2])
        if sys.byteorder == "big":
            samples.byteswap()
        buf = self._tail + samples.tolist()
        out = array.array("h")
        pos3 = self._pos3
        last = len(buf) - 1
        while pos3 // 3 < last:
            i, rem = divmod(pos3, 3)
            value = buf[i] if rem == 0 else (buf[i] * (3 - rem) + buf[i + 1] * rem) // 3
            out.append(value)
            pos3 += 2
        keep = pos3 // 3
        self._tail = buf[keep:]
        self._pos3 = pos3 - keep * 3
        if sys.byteorder == "big":
            out.byteswap()
        return out.tobytes()


class _Cut(NamedTuple):
    """What :meth:`_Turn.feed` decided about one batch of PCM.

    ``keep`` bytes of the batch belong to the turn and go upstream with it; when the
    verdict is ``commit`` or ``discard``, ``carry`` opens the next turn: the audio after
    the endpoint, or the onset of a word the idle cut would otherwise drop.
    """

    verdict: str
    keep: int
    carry: bytes = b""


class _Turn:
    """One turn: the shared endpointer, the audio it holds, and how loud each frame was.

    The endpointer is :class:`kiro_crew.stt.vad.Endpointer`, the one the local provider
    uses, so ``stt.silence_ms`` means one thing for every provider. One per turn, as in
    :mod:`kiro_crew.stt.session`, because an endpointer is terminal once it ends.

    The endpointer seeds its noise floor from the first real frame, so a short word
    spoken the moment capture opens sets the floor at speech level and never latches.
    Its frame levels are kept so the decision to send or drop the turn can ask the
    question again against the floor the endpointer has settled on since (see
    :meth:`heard`): a dropped word is worse than a hallucination, as the local provider
    reasons at decode (``stt/session.py``). numpy is imported here, not at module
    import, so this module stays light on the config loader's path.
    """

    def __init__(self, silence_ms: int) -> None:
        from kiro_crew.stt.vad import FRAME_MS, FRAME_SAMPLES, MIN_SPEECH_FRAMES, Endpointer

        self.endpointer = Endpointer(silence_ms=silence_ms, max_utterance_ms=MAX_TURN_MS)
        self.ms = 0.0
        self._frame_bytes = FRAME_SAMPLES * 2
        # The endpointer cuts a turn at MAX_TURN_MS, so a turn never holds more frames;
        # the deque bound states that instead of trusting it.
        self._levels: deque[float] = deque(maxlen=MAX_TURN_MS // FRAME_MS + 1)
        # Frames are measured on whole frames across batches, so the newest levels name
        # the newest bytes; ``_recent`` keeps the bytes a speech onset can span.
        self._partial = b""
        self._recent = bytearray()
        self._recent_max = MIN_SPEECH_FRAMES * self._frame_bytes + self._frame_bytes

    def feed(self, pcm: bytes) -> _Cut:
        """Take *pcm* BEFORE it goes upstream, and say how much of it this turn keeps.

        A turn the endpointer ends keeps the batch up to the endpoint; the rest opens
        the next turn. A turn holding :data:`IDLE_DISCARD_MS` of audio the endpointer
        never latched on keeps the whole batch. Either is committed when :meth:`heard`
        says it carries speech and discarded otherwise, because transcribing room tone
        makes models invent words. A turn that reaches the idle cut on loud frames is
        held up to :data:`_ONSET_GRACE_MS` longer, so a word starting there is not split
        from its onset; one still unlatched after that hands the loud frames it ends on
        to the next turn when it is discarded.
        """
        import numpy as np

        pcm = pcm[: len(pcm) // 2 * 2]
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
        samples /= 32768.0
        update = self.endpointer.push(samples)
        keep = len(pcm) - 2 * len(update.pending) if update.ended else len(pcm)
        self._measure(pcm[:keep])
        if update.ended:
            return _Cut("commit" if self.heard() else "discard", keep, pcm[keep:])
        if not self.endpointer.speech_frames_seen and self.ms >= IDLE_DISCARD_MS:
            if self._onset() and self.ms < IDLE_DISCARD_MS + _ONSET_GRACE_MS:
                # A word may be starting at the cut: let it latch the endpointer (the
                # turn then ends at its pause) or fall quiet, rather than cut it.
                return _Cut("", keep)
            if self.heard():
                return _Cut("commit", keep)
            return _Cut("discard", keep, self._onset())
        return _Cut("", keep)

    def _measure(self, pcm: bytes) -> None:
        import numpy as np

        from kiro_crew.stt.vad import FRAME_SAMPLES

        self.ms += _pcm_ms(pcm)
        self._recent += pcm
        del self._recent[: max(0, len(self._recent) - self._recent_max)]
        buf = self._partial + pcm
        usable = len(buf) - len(buf) % self._frame_bytes
        self._partial = buf[usable:]
        if not usable:
            return
        frames = np.frombuffer(buf[:usable], dtype="<i2").astype(np.float32)
        frames /= 32768.0
        rms = np.sqrt(
            np.mean(np.square(frames.reshape(-1, FRAME_SAMPLES), dtype=np.float64), axis=1) + 1e-20
        )
        levels: list[float] = (20.0 * np.log10(rms + 1e-20)).tolist()
        self._levels.extend(levels)

    def _loud(self) -> list[bool]:
        from kiro_crew.stt.vad import ABSOLUTE_SILENCE_DB, SPEECH_MARGIN_DB

        floor = max(ABSOLUTE_SILENCE_DB, self.endpointer.noise_floor_db)
        return [level > floor + SPEECH_MARGIN_DB for level in self._levels]

    def _onset(self) -> bytes:
        """The bytes of the loud frames this turn ends on: a word that has just begun."""
        run = 0
        for loud in reversed(self._loud()):
            if not loud:
                break
            run += 1
        if not run:
            return b""
        return bytes(self._recent[-(run * self._frame_bytes + len(self._partial)) :])

    def heard(self) -> bool:
        """Whether the turn carries speech: the endpointer latched, or, when it did not,
        a run of consecutive frames sits a speech margin above the floor it settled on.

        The second half is what keeps the word that opened the capture. Against the
        settled floor, room tone stays under the margin, and a key click, or a few
        clicks spread over the turn, never makes a run of
        :data:`kiro_crew.stt.vad.MIN_SPEECH_FRAMES`.
        """
        from kiro_crew.stt.vad import MIN_SPEECH_FRAMES

        if self.endpointer.speech_frames_seen:
            return True
        run = 0
        for loud in self._loud():
            run = run + 1 if loud else 0
            if run >= MIN_SPEECH_FRAMES:
                return True
        return False

    def worth_sending(self) -> bool:
        """Whether the turn still open when the session ends is committed or uploaded."""
        return self.ms >= MIN_COMMIT_MS and self.heard()


def _pcm_ms(pcm: bytes) -> float:
    return len(pcm) // 2 * 1000 / INPUT_RATE_HZ


def _queue_bounded(queue: "asyncio.Queue[dict[str, Any] | None]", event: dict[str, Any]) -> bool:
    """Queue the non-terminal *event* unless :data:`_MAX_QUEUED_EVENTS` are already waiting.

    False means the relay is not draining what the server sends; the caller ends the
    session. The queue itself is unbounded only so the terminal error and the end
    sentinel can always be put after this refuses.
    """
    if queue.qsize() >= _MAX_QUEUED_EVENTS:
        return False
    queue.put_nowait(event)
    return True


# ── live session ──


def _session_update(model: str, language: str) -> dict[str, Any]:
    transcription: dict[str, Any] = {"model": model}
    if language:
        transcription["language"] = language
    return {
        "type": "session.update",
        "session": {
            "type": "transcription",
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": WIRE_RATE_HZ},
                    "transcription": transcription,
                    "turn_detection": None,
                }
            },
        },
    }


def _realtime_url(base_url: str) -> str:
    return base_url.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + (
        "/realtime?intent=transcription"
    )


class StreamingSession:
    """The ordinary STT session contract over one Realtime transcription socket."""

    def __init__(self, stt_config: Any) -> None:
        self._model = configured_model(stt_config)
        self._language = request_language(getattr(stt_config, "language_code", ""))
        self._silence_ms = int(getattr(stt_config, "silence_ms", DEFAULT_SILENCE_MS))
        self._reset_turn()
        self._resampler = _Resampler()
        self._http: Any = None
        self._ws: Any = None
        self._reader: asyncio.Task[None] | None = None
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._ready = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._outstanding = 0
        self._order: deque[str] = deque()
        self._done: dict[str, str] = {}
        self._pending: dict[str, str] = {}
        self._failed_in_a_row = 0
        self._lost_turns = 0
        self._failure: tuple[str, str] | None = None
        self._finishing = False
        self._closed = False
        self._ended = False
        self._stt_config = stt_config
        self._chunked: _ChunkedSession | None = None

    @property
    def failure_code(self) -> str | None:
        """The code of the failure that ended or refused this session, if any."""
        if self._chunked is not None:
            return self._chunked.failure_code
        return self._failure[0] if self._failure else None

    # events

    def _emit(self, event: dict[str, Any] | None) -> None:
        if event is not None and event.get("type") != "error":
            if self._failure is None and not _queue_bounded(self._queue, event):
                self._fail(CODE_FAILED, _OVERFLOW_MESSAGE)
            return
        # The terminal error and the end sentinel always go through.
        self._queue.put_nowait(event)

    def _fail(self, code: str, message: str) -> None:
        if self._failure is None:
            self._failure = (code, message)
            self._emit({"type": "error", "message": message, "code": code})
        self._ready.set()
        self._idle.set()

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        if self._chunked is not None:
            async for forwarded in self._chunked.events():
                yield forwarded
            return
        while (event := await self._queue.get()) is not None:
            yield event
            if event.get("type") == "error":
                return

    # lifecycle

    async def start(self) -> str | None:
        try:
            problem = await self._start()
            if problem is not None:
                # Refused after the socket opened (an error answering session.update):
                # the driver never calls close() on a session that did not start.
                await self.close()
            return problem
        except asyncio.CancelledError:
            await self.close()
            raise
        except EndpointError as exc:
            self._failure = (exc.code, str(exc))
            await self.close()
            return str(exc)
        except Exception as exc:
            logger.warning(
                "openai_compatible STT: could not open the socket: %s", type(exc).__name__
            )
            if _lacks_realtime(exc):
                return await self._start_chunked()
            code, message = _classify_connect_error(exc)
            self._failure = (code, message)
            await self.close()
            return message

    async def _start_chunked(self) -> str | None:
        """Drive a server with no Realtime socket one uploaded turn at a time."""
        await self._release_socket()
        chunked = _ChunkedSession(self._stt_config)
        problem = await chunked.start()
        if problem:
            self._failure = (chunked.failure_code or CODE_FAILED, problem)
            await chunked.close()
            return problem
        logger.info("openai_compatible STT: no Realtime socket; transcribing turn by turn")
        self._chunked = chunked
        return None

    async def _start(self) -> str | None:
        import aiohttp

        # Before any network: an unset model must not reach the server as a guess.
        require_model(self._stt_config)
        endpoint = await asyncio.to_thread(resolve_endpoint)
        self._http = _client_session(aiohttp.ClientTimeout(total=None))
        self._ws = await asyncio.wait_for(
            self._http.ws_connect(
                _realtime_url(endpoint.base_url),
                headers=_headers(endpoint),
                heartbeat=20,
                max_msg_size=_MAX_FRAME_BYTES,
            ),
            _CONNECT_SECS,
        )
        self._reader = asyncio.create_task(self._read())
        await self._ws.send_json(_session_update(self._model, self._language))
        try:
            await asyncio.wait_for(self._ready.wait(), _CONNECT_SECS)
        except asyncio.TimeoutError:
            raise ConnectionError("the server never opened a transcription session") from None
        if self._failure is not None:
            return self._failure[1]
        return None

    async def _read(self) -> None:
        import aiohttp

        try:
            async for msg in self._ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        event = json.loads(msg.data)
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        self._on_event(event)
                elif msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSED):
                    break
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("openai_compatible STT: the socket failed", exc_info=True)
        if not self._closed and not (self._finishing and self._outstanding == 0):
            self._fail(CODE_FAILED, "The speech server closed the connection.")

    def _open(self, item: object) -> TypeGuard[str]:
        """Whether *item* is a committed turn still waiting for its transcript.

        Only such a turn may hold a partial or settle on a completion: an id the server
        never committed, or one already transcribed, is ignored, so the server cannot
        grow ``_pending`` past the open turns, emit finals for audio it was never sent,
        or settle a turn that is still outstanding.
        """
        return isinstance(item, str) and item in self._order and item not in self._done

    def _on_event(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        item = event.get("item_id")
        if isinstance(item, str) and len(item) > _MAX_ITEM_ID_CHARS:
            self._fail(CODE_FAILED, _OVERFLOW_MESSAGE)
            return
        if kind in ("session.created", "session.updated", "transcription_session.created"):
            self._ready.set()
        elif kind == "input_audio_buffer.committed" and isinstance(item, str):
            if item in self._order:
                return
            if len(self._order) >= _MAX_OPEN_TURNS:
                self._fail(CODE_FAILED, _OVERFLOW_MESSAGE)
                return
            self._order.append(item)
        elif kind == "conversation.item.input_audio_transcription.delta":
            delta = event.get("delta")
            if self._open(item) and isinstance(delta, str):
                text = self._pending.get(item, "") + delta
                if len(text) > _MAX_TURN_TEXT_CHARS:
                    self._fail(CODE_FAILED, _OVERFLOW_MESSAGE)
                    return
                self._pending[item] = text
                self._emit({"type": "partial", "text": text})
        elif kind == "conversation.item.input_audio_transcription.completed":
            if not self._open(item):
                return
            transcript = event.get("transcript")
            text = transcript if isinstance(transcript, str) else ""
            if len(text) > _MAX_TURN_TEXT_CHARS:
                self._fail(CODE_FAILED, _OVERFLOW_MESSAGE)
                return
            self._failed_in_a_row = 0
            self._finish_item(item, text)
        elif kind == "conversation.item.input_audio_transcription.failed":
            if not self._open(item):
                return
            self._failed_in_a_row += 1
            self._lost_turns += 1
            logger.warning("openai_compatible STT: a turn could not be transcribed")
            if self._failed_in_a_row >= _FAILED_TURNS_FATAL:
                self._fail(CODE_FAILED, "The speech server could not transcribe the audio.")
                return
            self._finish_item(item, "")
        elif kind == "error":
            err = event.get("error")
            code = err.get("code") if isinstance(err, dict) else None
            if code == "input_audio_buffer_commit_empty":
                self._turn_settled()
                return
            # The server's text is not relayed: it is third-party text bound for the DOM.
            # Nor is its code logged as sent: only a code this module knows is named.
            known = isinstance(code, str) and code in _KNOWN_ERROR_CODES
            label = code if known else "unrecognised code"
            logger.warning("openai_compatible STT: the server reported an error (%s)", label)
            if code == "invalid_api_key":
                # OpenAI opens the socket for a wrong key and refuses it in an event.
                self._fail(CODE_AUTH, "The speech server refused the API key.")
                return
            self._fail(CODE_FAILED, "The speech server reported an error.")

    def _finish_item(self, item: str, text: str) -> None:
        """Settle the open turn *item* (callers check :meth:`_open` first)."""
        self._pending.pop(item, None)
        self._done[item] = text
        # Finals leave in commit order, so a late completion cannot overtake an earlier turn.
        while self._order and self._order[0] in self._done:
            self._emit({"type": "final", "text": self._done.pop(self._order.popleft())})
        self._turn_settled()

    def _turn_settled(self) -> None:
        self._outstanding = max(0, self._outstanding - 1)
        if self._outstanding == 0:
            self._idle.set()

    async def _send(self, event: dict[str, Any]) -> bool:
        if self._ws is None or self._ws.closed or self._failure is not None:
            return False
        try:
            await self._ws.send_json(event)
            return True
        except Exception:
            self._fail(CODE_FAILED, "The speech server stopped accepting audio.")
            return False

    def _reset_turn(self) -> None:
        self._turn = _Turn(self._silence_ms)

    async def _commit(self) -> bool:
        self._outstanding += 1
        self._idle.clear()
        self._reset_turn()
        return await self._send({"type": "input_audio_buffer.commit"})

    async def feed(self, pcm: bytes) -> bool:
        if self._chunked is not None:
            return await self._chunked.feed(pcm)
        if self._finishing or self._closed or self._failure is not None or not pcm:
            return False
        # The turn decides first, so the server's buffer holds exactly the turn: the
        # audio past an endpoint, or a word starting at the idle cut, opens the next.
        while pcm:
            cut = self._turn.feed(pcm)
            if cut.keep:
                audio = base64.b64encode(self._resampler.process(pcm[: cut.keep]))
                event = {"type": "input_audio_buffer.append", "audio": audio.decode("ascii")}
                if not await self._send(event):
                    return False
            if cut.verdict == "commit":
                if not await self._commit():
                    return False
            elif cut.verdict == "discard":
                self._reset_turn()
                if not await self._send({"type": "input_audio_buffer.clear"}):
                    return False
            else:
                return True
            pcm = cut.carry
        return True

    async def finish(self) -> None:
        if self._chunked is not None:
            await self._chunked.finish()
            return
        if self._finishing:
            return
        self._finishing = True
        try:
            if self._failure is None:
                if self._turn.worth_sending():
                    await self._commit()
                try:
                    await asyncio.wait_for(self._idle.wait(), _FINAL_SECS)
                except asyncio.TimeoutError:
                    self._fail(CODE_FAILED, _DRAIN_TIMEOUT_MESSAGE)
                # A failed turn is skipped so a long meeting goes on, but the session
                # must not end looking complete: the user is told part was lost.
                if self._lost_turns:
                    self._fail(CODE_FAILED, _LOST_TURNS_MESSAGE)
        finally:
            if not self._ended:
                self._ended = True
                self._emit(None)

    async def _release_socket(self) -> None:
        if self._reader is not None:
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)
            self._reader = None
        for resource in (self._ws, self._http):
            if resource is not None:
                with contextlib.suppress(Exception):
                    await resource.close()
        self._ws = self._http = None

    async def close(self) -> None:
        self._closed = True
        await self._release_socket()
        if self._chunked is not None:
            await self._chunked.close()
        if not self._ended:
            self._ended = True
            self._emit(None)


def _lacks_realtime(exc: Exception) -> bool:
    """Whether a failed connect means "this server has no Realtime socket".

    A handshake the server answers with an HTTP status (404 and 405 for a missing route,
    426 for a refused upgrade, 403 from a gateway that only exposes the REST routes, 200
    from a catch-all page that never upgrades) says nothing about the key; the fallback checks the key itself against ``/models``.
    A refused TCP connection, a TLS failure or a timeout is a different problem and is
    reported as one.
    """
    return getattr(exc, "status", None) in (200, 400, 401, 403, 404, 405, 426, 501)


def _wav(pcm: bytes) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(INPUT_RATE_HZ)
        w.writeframes(pcm)
    return out.getvalue()


#: The most of a transcription response body read for one live turn, and for one
#: recorded file. A turn's text is bounded by ``_MAX_TURN_TEXT_CHARS``; JSON escaping can
#: take a character to twelve bytes, and a server may add fields around it.
_MAX_TURN_BODY_BYTES = 256 * 1024
_MAX_FILE_BODY_BYTES = 4 * 1024 * 1024


async def _read_bounded(resp: Any, limit: int) -> bytes | None:
    """The response body, or None once it passes *limit* bytes (read no further)."""
    body = bytearray()
    async for chunk in resp.content.iter_chunked(64 * 1024):
        body += chunk
        if len(body) > limit:
            return None
    return bytes(body)


async def _post_transcription(
    http: Any,
    endpoint: Endpoint,
    data: bytes,
    model: str,
    language: str,
    *,
    max_body: int | None = None,
) -> tuple[int, str | None]:
    """Upload *data* to ``/audio/transcriptions``: the HTTP status and the text if it was 200.

    The body is read at most *max_body* bytes deep (one live turn's bound by default)
    before it is parsed; a longer one is no transcript (status 200, text None), so a
    server cannot make the gateway hold it.
    """
    import aiohttp

    form = aiohttp.FormData()
    form.add_field("model", model)
    form.add_field("response_format", "json")
    if language:
        form.add_field("language", language)
    form.add_field("file", data, filename="audio" + sniff_extension(data[:16]))
    async with http.post(
        endpoint.base_url + "/audio/transcriptions", data=form, headers=_headers(endpoint)
    ) as resp:
        if resp.status != 200:
            return resp.status, None
        raw = await _read_bounded(resp, _MAX_TURN_BODY_BYTES if max_body is None else max_body)
    if raw is None:
        logger.warning("openai_compatible STT: the transcription response was too large")
        return 200, None
    try:
        body = json.loads(raw)
    except ValueError:
        return 200, None
    text = body.get("text") if isinstance(body, dict) else None
    return 200, text.strip() if isinstance(text, str) else None


_CHUNK_QUEUE_MAX = 8
_PROBE_SECS = 10
#: ``/models`` answers that say the route is missing or closed, not that the server failed.
_PROBE_ROUTE_ABSENT = frozenset({403, 404, 405, 501})
_CHUNK_FINAL_SECS = 60


class _ChunkedSession:
    """The session contract for a server that only has ``/audio/transcriptions``.

    The endpointer cuts the speech exactly as it does for the Realtime socket; each turn
    is wrapped as a 16 kHz WAV and uploaded by one worker, in order, so finals leave in
    the order they were spoken. There are no partials: the server returns a turn whole.
    """

    def __init__(self, stt_config: Any) -> None:
        self._model = configured_model(stt_config)
        self._language = request_language(getattr(stt_config, "language_code", ""))
        self._silence_ms = int(getattr(stt_config, "silence_ms", DEFAULT_SILENCE_MS))
        self._reset_turn()
        self._endpoint: Endpoint | None = None
        self._http: Any = None
        self._jobs: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=_CHUNK_QUEUE_MAX)
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._worker: asyncio.Task[None] | None = None
        self._failed_in_a_row = 0
        self._lost_turns = 0
        self._failure: tuple[str, str] | None = None
        self._finishing = False
        self._ended = False

    @property
    def failure_code(self) -> str | None:
        return self._failure[0] if self._failure else None

    def _fail(self, code: str, message: str) -> None:
        if self._failure is None:
            self._failure = (code, message)
            self._queue.put_nowait({"type": "error", "message": message, "code": code})

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        while (event := await self._queue.get()) is not None:
            yield event
            if event.get("type") == "error":
                return

    async def start(self) -> str | None:
        import aiohttp

        try:
            if not self._model:
                raise EndpointError(
                    CODE_NOT_CONFIGURED,
                    "Choose the speech model your server serves under Settings > Voice (stt.openai_model).",
                )
            self._endpoint = await asyncio.to_thread(resolve_endpoint)
        except EndpointError as exc:
            self._failure = (exc.code, str(exc))
            return str(exc)
        self._http = _client_session(aiohttp.ClientTimeout(total=max(30, _CHUNK_FINAL_SECS)))
        try:
            # The key and the server are checked now, not on the first uploaded turn, so a
            # wrong key or a failing server is reported as the setup failure it is,
            # before the browser is told to record. A server with no /models route
            # (404, 405, 501) proves nothing either way and is let through, and so does a
            # 403: a proxy that exposes only /audio/transcriptions forbids the route, not
            # the key. A refused key on that proxy is still caught on the first upload.
            async with self._http.get(
                self._endpoint.base_url + "/models",
                headers=_headers(self._endpoint),
                timeout=aiohttp.ClientTimeout(total=_PROBE_SECS),
            ) as resp:
                status = resp.status
        except Exception as exc:
            logger.warning("openai_compatible STT: probe failed: %s", type(exc).__name__)
            self._failure = (CODE_FAILED, "Could not connect to the speech server.")
            return self._failure[1]
        if status == 401:
            self._failure = (CODE_AUTH, "The speech server refused the API key.")
            return self._failure[1]
        if not (200 <= status < 300 or status in _PROBE_ROUTE_ABSENT):
            # A rate limit or a server error: recording now would only lose the speech.
            logger.warning("openai_compatible STT: the server probe returned %d", status)
            self._failure = (CODE_FAILED, "The speech server is not answering requests.")
            return self._failure[1]
        self._worker = asyncio.create_task(self._work())
        return None

    async def _work(self) -> None:
        assert self._http is not None and self._endpoint is not None
        while (turn := await self._jobs.get()) is not None:
            if self._failure is not None:
                continue
            try:
                status, text = await _post_transcription(
                    self._http, self._endpoint, _wav(bytes(turn)), self._model, self._language
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("openai_compatible STT: a turn failed: %s", type(exc).__name__)
                status, text = 0, None
            if status in (401, 403):
                self._fail(CODE_AUTH, "The speech server refused the API key.")
            elif text is None:
                self._failed_in_a_row += 1
                self._lost_turns += 1
                logger.warning(
                    "openai_compatible STT: a turn could not be transcribed (%d)", status
                )
                if self._failed_in_a_row >= _FAILED_TURNS_FATAL:
                    self._fail(CODE_FAILED, "The speech server could not transcribe the audio.")
            elif len(text) > _MAX_TURN_TEXT_CHARS or not _queue_bounded(
                self._queue, {"type": "final", "text": text}
            ):
                self._fail(CODE_FAILED, _OVERFLOW_MESSAGE)
            else:
                self._failed_in_a_row = 0

    def _reset_turn(self) -> None:
        self._turn = _Turn(self._silence_ms)
        self._audio = bytearray()

    def _submit(self) -> bool:
        turn = bytes(self._audio)
        self._reset_turn()
        try:
            self._jobs.put_nowait(turn)
        except asyncio.QueueFull:
            self._fail(CODE_FAILED, "The speech server could not keep up with the audio.")
            return False
        return True

    async def feed(self, pcm: bytes) -> bool:
        if self._finishing or self._failure is not None or not pcm:
            return False
        while pcm:
            cut = self._turn.feed(pcm)
            self._audio += pcm[: cut.keep]
            if cut.verdict == "commit":
                if not self._submit():
                    return False
            elif cut.verdict == "discard":
                self._reset_turn()
            else:
                return True
            pcm = cut.carry
        return True

    async def finish(self) -> None:
        if self._finishing:
            return
        self._finishing = True
        try:
            if self._failure is None and self._worker is not None:
                try:
                    # One deadline covers queueing the last turn, the end marker and the
                    # drain: a full queue at Stop waits for room rather than failing the
                    # turns already accepted, and never holds the session past it.
                    await asyncio.wait_for(self._drain(), _CHUNK_FINAL_SECS)
                except asyncio.TimeoutError:
                    self._fail(CODE_FAILED, _DRAIN_TIMEOUT_MESSAGE)
                if self._lost_turns:
                    self._fail(CODE_FAILED, _LOST_TURNS_MESSAGE)
        finally:
            if not self._ended:
                self._ended = True
                self._queue.put_nowait(None)

    async def _drain(self) -> None:
        assert self._worker is not None
        if self._turn.worth_sending():
            turn = bytes(self._audio)
            self._reset_turn()
            await self._jobs.put(turn)
        await self._jobs.put(None)
        await asyncio.shield(self._worker)

    async def close(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
            self._worker = None
        if self._http is not None:
            with contextlib.suppress(Exception):
                await self._http.close()
            self._http = None
        if not self._ended:
            self._ended = True
            self._queue.put_nowait(None)


def _classify_connect_error(exc: Exception) -> tuple[str, str]:
    """A code and a fixed sentence for a failed connect. Never the exception text."""
    status = getattr(exc, "status", None)
    if status in (401, 403):
        return CODE_AUTH, "The speech server refused the API key."
    if status == 404:
        return CODE_FAILED, "The speech server has no Realtime transcription endpoint."
    return CODE_FAILED, "Could not connect to the speech server."


# ── files ──

_AUDIO_MAGIC: tuple[tuple[bytes, int, str], ...] = (
    (b"RIFF", 0, ".wav"),
    (b"OggS", 0, ".ogg"),
    (b"\x1aE\xdf\xa3", 0, ".webm"),
    (b"fLaC", 0, ".flac"),
    (b"ID3", 0, ".mp3"),
    (b"ftyp", 4, ".m4a"),
)


def sniff_extension(head: bytes) -> str:
    """A file extension for the audio container *head* begins with, ``.webm`` if unknown.

    The server picks its decoder from the upload's name, and the path handed to the
    transcribe seam can be a descriptor (``/dev/fd/N``) with no extension to use.
    """
    for magic, offset, ext in _AUDIO_MAGIC:
        if head[offset : offset + len(magic)] == magic:
            return ext
    if _is_mpeg_audio_frame(head):
        return ".mp3"
    return ".webm"


def _is_mpeg_audio_frame(head: bytes) -> bool:
    """Whether *head* opens with an MPEG audio frame header (an MP3 with no ID3 tag).

    Eleven sync bits, then a version that is not the reserved ``01`` and a layer that
    is not the reserved ``00``: MPEG-1, MPEG-2 and MPEG-2.5 frames of any layer.
    """
    if len(head) < 2 or head[0] != 0xFF or head[1] & 0xE0 != 0xE0:
        return False
    version, layer = (head[1] >> 3) & 0b11, (head[1] >> 1) & 0b11
    return version != 0b01 and layer != 0b00


def _read_upload(audio_path: str) -> bytes | None:
    from kiro_crew.bounded_read import bounded_read

    with open(audio_path, "rb") as fh:
        data = bounded_read(fh, MAX_FILE_BYTES + 1)
    return None if len(data) > MAX_FILE_BYTES else data


async def transcribe_file(audio_path: str, stt_config: Any) -> str | None:
    """Transcribe a recorded file. Text, ``""`` for silence, None on any failure; never raises."""
    try:
        import aiohttp

        model = require_model(stt_config)
        endpoint = await asyncio.to_thread(resolve_endpoint)
        data = await asyncio.to_thread(_read_upload, audio_path)
        if data is None:
            logger.warning("openai_compatible STT: the recording exceeds %d bytes", MAX_FILE_BYTES)
            return None
        if not data:
            return ""
        language = request_language(getattr(stt_config, "language_code", ""))
        timeout = aiohttp.ClientTimeout(
            total=max(10, int(getattr(stt_config, "timeout_secs", 300)))
        )
        async with _client_session(timeout) as http:
            status, text = await _post_transcription(
                http, endpoint, data, model, language, max_body=_MAX_FILE_BODY_BYTES
            )
        if status != 200:
            logger.warning("openai_compatible STT: file transcription returned %d", status)
        return text
    except asyncio.CancelledError:
        raise
    except EndpointError as exc:
        logger.warning("openai_compatible STT: %s", exc)
        return None
    except Exception as exc:
        logger.warning("openai_compatible STT: file transcription failed: %s", type(exc).__name__)
        return None


__all__ = [
    "CODE_AUTH",
    "CODE_FAILED",
    "CODE_NOT_CONFIGURED",
    "DEFAULT_BASE_URL",
    "OPENAI_MODEL_UNSET",
    "PROVIDER",
    "SESSION_ERROR_CODES",
    "VAULT_API_KEY",
    "VAULT_BASE_URL",
    "Endpoint",
    "EndpointError",
    "StreamingSession",
    "availability",
    "configured_model",
    "openai_model_name",
    "require_model",
    "resolve_endpoint",
    "transcribe_file",
    "validate_base_url",
]
