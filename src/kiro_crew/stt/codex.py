"""Optional Codex dictation using its existing ChatGPT login and voice transport."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import logging
from typing import TYPE_CHECKING, Any, AsyncIterator

from kiro_crew import sandbox
from kiro_crew.agent_sdk.backends import CODEX_ACP_TESTED_INSTALL
from kiro_crew.stt import codex_media, codex_rpc
from kiro_crew.stt.codex_rpc import (
    CODE_FAILED,
    CODE_LOGIN,
    CODE_SANDBOX,
    CODE_UNAVAILABLE,
    CodexError,
    CodexRpc,
)
from kiro_crew.stt.engine import Availability

if TYPE_CHECKING:
    from kiro_crew.agent_sdk import CodexCliResolution

logger = logging.getLogger(__name__)
PROVIDER = "codex"
CODE_MISSING = "stt_codex_missing"
CODE_EXTRA = "stt_codex_extra_missing"
_MISSING_DETAIL = (
    f"Install the Codex adapter with {CODEX_ACP_TESTED_INSTALL}, "
    "or set CODEX_PATH, then sign in with codex login."
)
#: The adapter IS installed, but its bundled Codex CLI could not be located from it
#: (a Volta or asdf launcher shim, a native adapter binary, no node). Installing the
#: adapter again would not help, so this is not ``CODE_MISSING``.
CODE_CLI_UNRESOLVED = "stt_codex_cli_unresolved"
#: Every code a Codex session's ``error`` event can carry. The dashboard has text
#: for each one, so the stream relays them to the client as they are.
SESSION_ERROR_CODES = frozenset(
    {
        CODE_MISSING,
        CODE_EXTRA,
        CODE_CLI_UNRESOLVED,
        CODE_LOGIN,
        CODE_UNAVAILABLE,
        CODE_FAILED,
        CODE_SANDBOX,
    }
)
_UNRESOLVED_DETAIL = (
    "The Codex adapter was found, but its bundled Codex CLI could not be located. "
    "Set CODEX_PATH to the codex binary."
)
MAX_AUDIO_SECS = 300
_TAIL_SECS = 4
_FINAL_SECS = 15
_CONNECT_SECS = 30
_MAX_EVENTS = 128
_MAX_TEXT_CHARS = 32000
_MAX_ITEMS = 10000
#: Item ids are opaque server tokens; anything longer is not a real id.
_MAX_ITEM_ID_CHARS = 256
_DECODE_SECS = 60


def codex_cli() -> CodexCliResolution:
    """The provider's resolution of the ``codex`` CLI, with the reason when none.

    Delegated to the provider's own resolution
    (:func:`kiro_crew.agent_sdk.resolve_codex_cli`): ``CODEX_PATH``,
    else the ``@openai/codex`` script the codex-acp adapter depends on. Dictation
    keeps no install search of its own, so the two cannot pick different binaries.
    The child runs inside the agent sandbox (:mod:`kiro_crew.stt.codex_rpc`).
    """
    from kiro_crew.agent_sdk import resolve_codex_cli

    return resolve_codex_cli()


def codex_argv() -> list[str] | None:
    """The argv prefix that runs the ``codex`` CLI the Codex model provider runs."""
    return codex_cli().argv


def _cli_verdict() -> Availability | None:
    """The refusal for a ``codex`` CLI that does not resolve, or None when it does."""
    from kiro_crew import agent_sdk

    found = codex_cli()
    if found.argv is not None:
        return None
    if found.reason == agent_sdk.CODEX_CLI_UNRESOLVED:
        return Availability(False, CODE_CLI_UNRESOLVED, _UNRESOLVED_DETAIL)
    if found.reason == agent_sdk.CODEX_CLI_OVERRIDE_UNUSABLE:
        return Availability(
            False,
            CODE_MISSING,
            f"{found.detail} Point CODEX_PATH at the codex binary, or unset it to use "
            "the Codex adapter's own copy.",
        )
    return Availability(False, CODE_MISSING, _MISSING_DETAIL)


def extra_importable() -> bool:
    """Whether the ``voice-codex`` extra is importable in this interpreter.

    Separate from :func:`availability` because that one reports the missing
    ``codex`` binary first, and Settings must still name the extra then: the
    user needs both, and should learn of both at once.
    """
    return importlib.util.find_spec("aiortc") is not None


def sandbox_refuses() -> bool:
    """Whether this host refuses to spawn Codex at all (its credential mask cannot apply).

    The same predicate the Codex model provider's ``enforce_sandbox_floor`` uses,
    :func:`kiro_crew.sandbox.credential_mask_applies`, read at the tier the child
    runs at. Checked before any install step is named: installing the CLI or the
    extra cannot make Codex run on such a host, so advising either would be a dead
    end. A failing pre-check counts as a refusal.
    """
    try:
        return not sandbox.credential_mask_applies(codex_rpc.sandbox_mode())
    except Exception as exc:
        logger.debug("codex sandbox pre-check failed: %s", exc)
        return True


def availability() -> Availability:
    """Local prerequisites only; voice entitlement is checked when recording starts.

    The sandbox refusal comes first, because it is the one cause no install
    step can fix.
    """
    if sandbox_refuses():
        return Availability(
            False, CODE_SANDBOX, "Codex dictation needs the agent sandbox on this host."
        )
    missing = _cli_verdict()
    if missing is not None:
        return missing
    if not extra_importable():
        return Availability(
            False, CODE_EXTRA, "The voice-codex extra is not installed in the gateway's Python."
        )
    return Availability(True)


class StreamingSession:
    """The ordinary STT session contract, backed by one disposable voice connection."""

    def __init__(self) -> None:
        self.rpc = CodexRpc()
        self.pc: Any = None
        self.track: Any = None
        self.channel: Any = None
        self.thread_id: str | None = None
        self.queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=_MAX_EVENTS)
        self.tasks: set[asyncio.Task[Any]] = set()
        self.negotiated = asyncio.Event()
        self.connected = asyncio.Event()
        self.ready = asyncio.Event()
        self.finalize_done = asyncio.Event()
        self.failure: CodexError | None = None
        self.stopping = False
        self.finalizing = False
        self.confirmed = False
        self.finished = False
        self.pending_text = ""
        self.text_chars = 0
        self.seen: set[str] = set()

    def _emit(self, event: dict[str, Any] | None) -> None:
        if self.queue.full():
            self.queue.get_nowait()
            self.failure = CodexError(CODE_FAILED, "Codex dictation output could not keep up.")
            event = {"type": "error", "message": str(self.failure), "code": self.failure.code}
        self.queue.put_nowait(event)

    def _fail(self, error: CodexError) -> None:
        if self.failure is None:
            self.failure = error
            self._emit({"type": "error", "message": str(error), "code": error.code})
        self.negotiated.set()
        self.connected.set()
        self.ready.set()
        self.finalize_done.set()

    def _spawn(self, coroutine: Any) -> None:
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

        def completed(done: asyncio.Task[Any]) -> None:
            if (
                not done.cancelled()
                and done.exception() is not None
                and not self.stopping
                and not self.confirmed
            ):
                self._fail(CodexError(CODE_FAILED, "The Codex dictation connection failed."))

        task.add_done_callback(completed)

    async def start(self) -> str | None:
        try:
            problem = await asyncio.to_thread(availability)
            if not problem.ok:
                raise CodexError(problem.code, problem.detail)
            argv = await asyncio.to_thread(codex_argv)
            if argv is None:
                raise CodexError(CODE_MISSING, _MISSING_DETAIL)
            await asyncio.to_thread(codex_media.load_media_stack)
            self.pc, self.track = codex_media.create_peer()
            self.channel = self.pc.createDataChannel("oai-events")

            @self.channel.on("message")
            def message(raw: str | bytes) -> None:
                try:
                    self._data_event(json.loads(raw))
                except Exception:
                    self._fail(
                        CodexError(CODE_FAILED, "Codex returned an invalid transcript event.")
                    )

            @self.pc.on("connectionstatechange")
            def state_changed() -> None:
                if self.pc.connectionState == "connected":
                    self.connected.set()
                elif (
                    self.pc.connectionState in {"failed", "closed"}
                    and not self.stopping
                    and not self.confirmed
                ):
                    self._fail(CodexError(CODE_FAILED, "The Codex voice connection closed."))

            @self.pc.on("track")
            def discard_output(track: Any) -> None:
                self._spawn(self._discard_output(track))

            await self.pc.setLocalDescription(await self.pc.createOffer())
            await self.rpc.start(argv)
            assert self.rpc.directory is not None
            result = await self.rpc.call(
                "thread/start",
                {
                    "ephemeral": True,
                    "cwd": self.rpc.directory.name,
                    "sandbox": "read-only",
                    "approvalPolicy": "untrusted",
                    "baseInstructions": "Dictation transport only. Never execute tasks or use tools.",
                },
            )
            self.thread_id = result["thread"]["id"]
            self._spawn(self._rpc_events())
            await self.rpc.call(
                "thread/realtime/start",
                {
                    "threadId": self.thread_id,
                    "version": "v3",
                    "outputModality": "audio",
                    "includeStartupContext": False,
                    "clientManagedHandoffs": True,
                    "flushTranscriptTailOnSessionEnd": False,
                    "prompt": "Listen for dictation. Do not answer or perform tasks. The client handles all work.",
                    "transport": {"type": "webrtc", "sdp": self.pc.localDescription.sdp},
                },
            )
            try:
                await asyncio.wait_for(self.negotiated.wait(), _CONNECT_SECS)
                await asyncio.wait_for(self.connected.wait(), _CONNECT_SECS)
                await asyncio.wait_for(self.ready.wait(), _CONNECT_SECS)
            except TimeoutError as exc:
                if self.failure:
                    raise self.failure
                raise CodexError(CODE_FAILED, "The Codex dictation connection timed out.") from exc
            if self.failure:
                raise self.failure
            return None
        except asyncio.CancelledError:
            await self.close()
            raise
        except Exception as exc:
            if isinstance(exc, CodexError):
                error = exc
            else:
                # Not a Codex answer: a local fault (the media stack, the peer, a
                # malformed reply) that a retry can clear. The type is logged, and the
                # detail goes to debug only, because it can carry the reply's text.
                logger.warning("codex dictation did not start: %s", type(exc).__name__)
                logger.debug("codex dictation start failure detail", exc_info=True)
                error = CodexError(CODE_FAILED, "The Codex dictation connection failed.")
            self.failure = error
            await self.close()
            return str(error)

    async def _discard_output(self, track: Any) -> None:
        while not self.stopping:
            await track.recv()

    async def _rpc_events(self) -> None:
        while True:
            message = await self.rpc.events.get()
            if self.confirmed or self.stopping:
                return
            method, params = message.get("method"), message.get("params", {})
            if method == "thread/realtime/sdp":
                await self.pc.setRemoteDescription(codex_media.remote_answer(params["sdp"]))
                self.negotiated.set()
            elif method == codex_rpc.TRANSPORT_FAILED:
                self._fail(
                    self.rpc.failure
                    or CodexError(CODE_FAILED, "The Codex dictation connection failed.")
                )
                return
            elif method == "thread/realtime/error":
                self._fail(
                    CodexError(
                        CODE_UNAVAILABLE, "Codex voice is unavailable for this build or account."
                    )
                )
                return
            elif method == "thread/realtime/closed" and not self.finalizing:
                self._fail(
                    CodexError(CODE_FAILED, "The Codex dictation session closed unexpectedly.")
                )
                return

    def _final(self) -> None:
        if self.pending_text:
            self._emit({"type": "final", "text": self.pending_text})
            self.pending_text = ""

    def _data_event(self, event: dict[str, Any]) -> None:
        if self.failure or self.finished or self.confirmed:
            return
        kind = event.get("type")
        if kind == "session.started":
            self.ready.set()
        elif kind == "session.closed":
            if not self.finalizing or event.get("reason") not in {
                "client_request",
                "close_requested",
            }:
                self._fail(CodexError(CODE_FAILED, "Codex dictation ended before finalization."))
                return
            self.confirmed = True
            self.finalize_done.set()
        elif kind == "error":
            self._fail(CodexError(CODE_FAILED, "Codex could not transcribe this recording."))
        elif kind == "input_transcript.added":
            item = event.get("item", {})
            ident, text = item.get("id"), item.get("text")
            if (
                not isinstance(ident, str)
                or not isinstance(text, str)
                or len(ident) > _MAX_ITEM_ID_CHARS
            ):
                raise ValueError("Invalid Codex input transcript")
            if ident in self.seen:
                return
            self.text_chars += len(text)
            if len(self.seen) >= _MAX_ITEMS or self.text_chars > _MAX_TEXT_CHARS:
                raise ValueError("Codex transcript exceeded its limit")
            self.seen.add(ident)
            self.pending_text += text
            self._emit({"type": "partial", "text": self.pending_text})
        elif kind == "turn.done" and event.get("turn", {}).get("role") == "user":
            self._final()
        # Assistant speech, duplicate RPC transcripts, and delegation events are
        # never exposed or executed. Only the data channel's input ASR is text.

    async def feed(self, pcm: bytes) -> bool:
        if self.track is None or self.failure or self.stopping or self.finalizing:
            return False
        try:
            self.track.append(pcm)
            return True
        except ValueError:
            self._fail(CodexError(CODE_FAILED, "Codex microphone audio exceeded its buffer limit."))
            return False

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        while (event := await self.queue.get()) is not None:
            yield event
            if event.get("type") == "error":
                return

    async def finish(self) -> None:
        if self.finalizing or self.finished or self.stopping:
            return
        self.finalizing = True
        try:
            if not self.failure and self.track is not None:
                await self.track.drain()
                # Let the final RTP packet arrive before requesting a flush.
                await asyncio.sleep(_TAIL_SECS)
                if not self.failure:
                    self.channel.send(json.dumps({"type": "session.close"}))
                    await asyncio.wait_for(self.finalize_done.wait(), _FINAL_SECS)
                if self.confirmed and not self.failure:
                    self._final()
        except Exception:
            self._fail(CodexError(CODE_FAILED, "Codex could not finish this recording."))
        self.finished = True
        self._emit(None)

    async def close(self) -> None:
        self.stopping = True
        if self.thread_id is not None and self.rpc.process is not None:
            with contextlib.suppress(Exception):
                await self.rpc.call("thread/realtime/stop", {"threadId": self.thread_id})
            self.thread_id = None
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        try:
            if self.track is not None:
                with contextlib.suppress(Exception):
                    self.track.stop()
                self.track = None
            if self.pc is not None:
                with contextlib.suppress(Exception):
                    await self.pc.close()
                self.pc = None
        finally:
            await self.rpc.close()


async def transcribe_file(audio_path: str) -> str | None:
    """Use the same voice session for a bounded recording, with no local-model load."""
    from kiro_crew.transcribe import _pcm_from_wav, _pcm_via_ffmpeg

    session = StreamingSession()
    collector: asyncio.Task[None] | None = None
    parts: list[str] = []
    try:
        pcm = await asyncio.to_thread(_pcm_from_wav, audio_path, MAX_AUDIO_SECS + 1)
        if pcm is None:
            pcm = await _pcm_via_ffmpeg(audio_path, _DECODE_SECS, MAX_AUDIO_SECS + 1)
        if pcm is None or len(pcm) > MAX_AUDIO_SECS * codex_media.SAMPLE_RATE:
            return None
        if not len(pcm):
            return ""
        if await session.start():
            return None

        async def collect() -> None:
            async for event in session.events():
                if event["type"] == "error":
                    raise CodexError(CODE_FAILED, "Codex could not transcribe this recording.")
                if event["type"] == "final":
                    parts.append(str(event["text"]).strip())

        collector = asyncio.create_task(collect())
        audio = (pcm * 32768).clip(-32768, 32767).astype("<i2").tobytes()
        chunk_bytes = codex_media.SAMPLE_RATE * 2 // 10
        for offset in range(0, len(audio), chunk_bytes):
            chunk = audio[offset : offset + chunk_bytes]
            if not await session.feed(chunk):
                return None
            await asyncio.sleep(len(chunk) / (codex_media.SAMPLE_RATE * 2))
        await session.finish()
        await asyncio.wait_for(collector, _CONNECT_SECS)
        return " ".join(parts)
    except Exception:
        logger.warning("Codex dictation could not transcribe the recording")
        return None
    finally:
        if collector is not None:
            collector.cancel()
            await asyncio.gather(collector, return_exceptions=True)
        await session.close()
