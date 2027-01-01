"""End-of-utterance frames for ``/api/ws/stt``.

Two judges send the ``endpoint`` frame. The semantic one (``stt.endpointing``,
default off) asks a background model whether a stable transcript reads as a
finished request. The model-free one serves a stream opened with
``?endpoint=vad``: the desktop agent's hands-free session, which sends each
phrase as it ends, ends it on the capture's own silence instead. Served through
:mod:`kiro_crew.dashboard.stt_stream`, which stays the import path.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Union

from aiohttp import web

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.llm_helpers import run_bg_oneliner
from kiro_crew.start_priority import StartPriority

logger = logging.getLogger("kiro_crew.dashboard.stt_stream")


# ── Semantic endpointing (stt.endpointing, default off) ──
# On each stable Transcribe `final`, a fast background model judges whether the
# user has finished a complete request; a COMPLETE verdict emits an `endpoint`
# frame so the frontend can auto-submit. "auto" inherits the session's governed
# default (run_bg_oneliner skips the override for auto) — a hardcoded model id
# 400s on accounts/partitions that do not serve it.
# Debounced so mid-utterance finals don't each fire a model call, and
# single-flight so at most one bg call runs at once.
# The timeout bounds the background turn's drive (model pick plus the reply), not
# just the model's answer, and a turn on the default backend does not fit in 5 s:
# a shorter budget times out every judgment, so auto-submit never fires. 12 s is
# the budget the stt polish one-liner gives the same kind of turn.
_ENDPOINT_MODEL = "auto"
_ENDPOINT_DEBOUNCE_SECS = 0.35
_ENDPOINT_TIMEOUT_SECS = 12.0
_ENDPOINT_PROMPT = (
    "You decide whether a person has FINISHED speaking a complete request or "
    "thought, from a live speech-to-text transcript that may cut off mid-word.\n"
    "Reply with EXACTLY one word and nothing else:\n"
    "COMPLETE — the utterance is a finished, actionable request or statement.\n"
    "INCOMPLETE — the speaker is mid-sentence, trailing off, or clearly about "
    "to continue.\n\nTranscript:\n{transcript}"
)


class _Endpointer:
    """Debounced, single-flight semantic end-of-utterance detector.

    On each Transcribe ``final`` the accumulated transcript is scheduled for a
    Haiku-class COMPLETE/INCOMPLETE judgment. A monotonic generation counter
    gives the debounce (a scheduled task aborts if a newer ``final`` arrived
    during its wait) and staleness guard (a verdict is discarded if the user
    kept speaking while it was classifying). An ``_inflight`` flag caps cost at
    one background model call at a time. A COMPLETE verdict emits
    ``{"type":"endpoint","complete":true}`` so the frontend can auto-submit.

    ``sessions`` is duck-typed (anything exposing ``get_bg_session()`` — the
    ``SessionManager``) so this stays free of a dashboard->session import cycle.
    Best-effort throughout: a failure never disrupts the live transcript
    stream. A failed classification logs at info; other failures log at debug.
    """

    def __init__(
        self,
        ws: web.WebSocketResponse,
        sessions: object,
        *,
        model: str = _ENDPOINT_MODEL,
        debounce: float = _ENDPOINT_DEBOUNCE_SECS,
        timeout: float = _ENDPOINT_TIMEOUT_SECS,
        can_submit: Callable[[], bool] | None = None,
    ) -> None:
        self._ws = ws
        self._sessions = sessions
        self._model = model
        self._debounce = debounce
        self._timeout = timeout
        self._can_submit = can_submit or (lambda: True)
        self._speech_pending = False
        self._finals: list[str] = []
        self._gen = 0
        self._inflight = False
        # Latched (gen, transcript) for the LATEST final that arrived while a
        # classification was already running — re-run once it finishes rather
        # than silently dropped (that drop stranded the terminal final so
        # auto-submit never fired).
        self._pending: "tuple[int, str] | None" = None
        self._tasks: "set[asyncio.Task]" = set()  # type: ignore[type-arg]

    def note_partial(self, text: str) -> None:
        """A live partial means the user is STILL speaking, so invalidate any
        pending/in-flight verdict — it was computed for an earlier, now-
        superseded transcript — WITHOUT scheduling a new classification (only
        stable finals are worth a model call). Advancing the generation makes
        both the debounce wait and the post-classify staleness check discard the
        stale verdict, so a COMPLETE for "deploy the service" can't auto-submit
        after the user has gone on to say "to production"."""
        if text:
            self.note_speech()

    def note_speech(self) -> None:
        """Invalidate before inference, even when no display partial is decoded."""
        self._gen += 1
        self._speech_pending = True

    def note_audio(self, raw: bytes) -> None:
        """The stream's incoming audio: unused, since this judge reads the words."""

    def note_audio_final(
        self, text: str, *, cut: bool = False, began_at_ms: int | None = None
    ) -> None:
        """Acknowledge resolved local speech, including a retracted hypothesis.

        An empty result can resume a judgment invalidated by VAD, but only after
        all newer speech is resolved. It never revives the old model verdict.
        *cut* and *began_at_ms* change nothing here: this judge reads the words, and
        speech after a forced cut invalidates its verdict as any speech does.
        """
        if self._can_submit():
            if self._speech_pending and not text and self._finals:
                self._gen += 1
                self._schedule(self._gen, " ".join(self._finals).strip())
            self._speech_pending = False
        self.note_final(text)

    async def after_audio_final(self) -> None:
        """The local final went to the client: nothing more, since this judge's
        frame is its verdict on the words, which ``note_audio_final`` scheduled."""

    def note_final(self, text: str) -> None:
        """Record a stable transcript segment and schedule a debounced judgment.

        An empty final is ignored ENTIRELY (before touching ``_gen``): it adds
        nothing to classify, and bumping the generation would invalidate a good
        pending verdict while scheduling no successor — stranding auto-submit."""
        if not text:
            return
        self._finals.append(text)
        self._gen += 1
        gen = self._gen
        transcript = " ".join(self._finals).strip()
        if not transcript:
            return
        self._schedule(gen, transcript)

    def _schedule(self, gen: int, transcript: str) -> None:
        task = asyncio.create_task(self._classify(gen, transcript))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _classify(self, gen: int, transcript: str) -> None:
        try:
            await asyncio.sleep(self._debounce)
        except asyncio.CancelledError:
            return
        if gen != self._gen or not self._can_submit():
            return  # a newer partial/final superseded this one (debounce coalesce)
        if self._inflight:
            # Another classification is in flight. Latch this (the current) gen
            # so it re-runs after that one completes instead of being dropped —
            # otherwise the last final of a continuous utterance is lost and
            # auto-submit never fires.
            self._pending = (gen, transcript)
            return
        self._inflight = True
        verdict = ""
        try:
            verdict = await run_bg_oneliner(
                self._sessions,
                _ENDPOINT_PROMPT.format(transcript=transcript),
                model=self._model,
                sel_source="stt_endpointing",
                timeout=self._timeout,
                # The person is mid-dictation; the verdict drives auto-submit.
                start_priority=StartPriority.FOREGROUND,
            )
        except Exception as exc:
            # INFO, not DEBUG: a judgment that always fails silently disables
            # auto-submit, and nothing else tells the operator why.
            logger.info("stt endpointing classification failed: %s", type(exc).__name__)
            logger.debug("stt endpointing classification failure detail", exc_info=True)
        finally:
            self._inflight = False
        # Re-run a superseded final that collided with this in-flight call, if it
        # is still the current generation and the socket is open.
        pending = self._pending
        self._pending = None
        if pending is not None and pending[0] == self._gen and not self._ws.closed:
            self._schedule(pending[0], pending[1])
        if gen != self._gen or not self._can_submit():
            return  # user kept speaking while classifying — verdict is stale
        if verdict.strip().upper().startswith("COMPLETE") and not self._ws.closed:
            try:
                await self._ws.send_json({"type": "endpoint", "complete": True})
            except Exception:
                logger.debug("stt endpoint frame send failed", exc_info=True)

    async def aclose(self) -> None:
        """Cancel any in-flight judgment tasks on stream teardown.

        ``gather(return_exceptions=True)`` collects each task's own
        ``CancelledError``/exception WITHOUT re-raising, so a cancellation of the
        enclosing ``api_ws_stt`` task (e.g. gateway shutdown) awaiting here is
        NOT swallowed — it propagates as it should."""
        tasks = list(self._tasks)
        if not tasks:
            return
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


#: The start option a hands-free capture opens ``/api/ws/stt`` with.
ENDPOINT_QUERY = "endpoint"
ENDPOINT_VAD = "vad"


class _VadEndpointer:
    """Model-free end of utterance for a stream opened with ``?endpoint=vad``.

    Same interface as :class:`_Endpointer`, and no model anywhere: the frame
    comes from silence alone. One stream carries many
    utterances, so each frame resets what was heard.

    - The local recogniser finalises an utterance only after ``stt.silence_ms``
      of silence, so its final (``note_audio_final``) ends the utterance in wire
      order: ``after_audio_final`` sends the frame right after that final and
      before any newer transcript, even while the decoder is still behind
      speech heard since, because that speech followed the silence and is the
      next utterance's; the frame then carries ``next_began``. A local final its
      length ceiling forced (``cut``) is not
      silence: its words are kept, and the frame waits until the audio, which
      the local stream also hands to ``note_audio``, is quiet and ``can_submit``
      says the decoder has caught up with every confirmed speech frame.
    - Every other recogniser's final ends it after ``silence_ms`` more with no
      new partial, because those finals can land at a short pause. A stream
      that hands its incoming audio to ``note_audio`` (the helper driver and
      Amazon Transcribe) also holds the frame while that audio holds speech:
      the partial for words said after a hesitation can land later than
      ``silence_ms``, so recogniser timing alone could end the utterance while
      the person is still speaking.
    - A nonempty partial holds the frame until its final lands, because that
      final can still correct or extend the words the frame would submit. The
      final then starts the wait again, and an empty final that retracts the
      partial does too.

    Every utterance that showed words, in a partial or a final, owes exactly
    one frame once the audio is quiet, whether or not its final kept any:
    ``_pay`` is the one place that pays it, for the local final, a provider's
    final and the quiet after either alike. The client reads the frame as the
    utterance's end, so one whose final took its words back still ends there
    and the next begins at its own sound; an utterance with no words owes none.

    Speech (a partial, or the local capture VAD's onset) cancels a pending
    frame. Best-effort like the semantic judge: a failed send never disrupts
    the transcript stream.
    """

    def __init__(
        self,
        ws: web.WebSocketResponse,
        *,
        silence_ms: int,
        can_submit: Callable[[], bool] | None = None,
    ) -> None:
        self._ws = ws
        self._silence_ms = silence_ms
        self._delay = max(0, silence_ms) / 1000.0
        self._can_submit = can_submit or (lambda: True)
        self._gen = 0
        # Whether the utterance in progress showed words and its frame has not
        # gone yet: a partial's words count, so a final that retracts them
        # still owes the frame.
        self._owed = False
        # Where in the stream the sound of each local final's words begins, since
        # the last frame; None where that is not known, as for every other recogniser.
        self._began_at_ms: list[int | None] = []
        # Whether the newest transcript is a nonempty partial still waiting for
        # its final.
        self._partial = False
        # Whether the local final just noted ended on silence, so its frame goes
        # right after it (``after_audio_final``).
        self._ends_at_final = False
        self._tasks: "set[asyncio.Task]" = set()  # type: ignore[type-arg]
        # The voice activity in the audio ``note_audio`` hands over, built at its
        # first call; ``_speaking`` is whether that audio holds speech now.
        self._vad: Any = None
        self._speaking = False

    def note_partial(self, text: str) -> None:
        if text:
            self._owed = True
            self._partial = True
            self.note_speech()

    def note_speech(self) -> None:
        self._gen += 1

    def note_audio_final(
        self, text: str, *, cut: bool = False, began_at_ms: int | None = None
    ) -> None:
        """A local final: the recogniser already waited out the silence, so the
        frame goes right after it (``after_audio_final``), whatever was heard
        since. A *cut* final ended at the recogniser's length ceiling, not at
        silence, so its frame waits until the audio is quiet and the decoder has
        caught up. *began_at_ms*: where in the stream its sound begins."""
        if text:
            self._owed = True
            self._began_at_ms.append(began_at_ms)
        self._partial = False
        self._gen += 1
        if cut:
            self._schedule(self._gen, 0.0)
        else:
            self._ends_at_final = True

    async def after_audio_final(self) -> None:
        """The local final ``note_audio_final`` noted went to the client: the
        frame a silence-ended one owes goes now, before any newer transcript, so
        the client ends that utterance where the recogniser did. Speech past that
        final's audio already confirmed (``can_submit`` false) means the next
        utterance began before the frame went, so the frame says so
        (``next_began``): the client cannot date that one by the frame."""
        if self._ends_at_final:
            self._ends_at_final = False
            await self._pay(next_began=not self._can_submit())

    def note_final(self, text: str) -> None:
        """A final settles the partial before it. An empty one adds no words, so it
        starts the wait again only when it settled a partial, whose words still
        owe the frame."""
        settled, self._partial = self._partial, False
        if text:
            self._owed = True
        elif not settled:
            return
        self._gen += 1
        self._schedule(self._gen, self._delay)

    def note_audio(self, raw: bytes) -> None:
        """The stream's incoming 16 kHz Int16 PCM, in the order it arrived.

        No frame goes while it holds speech. Once it has been quiet for
        ``silence_ms``, the frame a final owes goes after ``silence_ms`` more
        with no new transcript, so recognition can catch up with the last words,
        unless a partial is still waiting for its final. That wait supersedes
        any earlier one, so the frame never goes before it runs out. Its
        detector has no length ceiling, so the end it reads is always silence.
        """
        # Imported here, not at module scope: both import numpy, and this module
        # is on the import path of every dashboard server.
        from kiro_crew.stt.engine import pcm_from_int16
        from kiro_crew.stt.vad import Endpointer as AudioEndpointer
        from kiro_crew.stt.vad import VadState

        if self._vad is None:
            self._vad = AudioEndpointer(silence_ms=self._silence_ms, max_utterance_ms=None)
        pcm = pcm_from_int16(raw)
        while pcm.size:
            update = self._vad.push(pcm)
            if not update.ended:
                self._speaking = update.state is VadState.SPEECH
                return
            spoke = self._vad.speech_frames_seen
            self._vad = AudioEndpointer(silence_ms=self._silence_ms, max_utterance_ms=None)
            self._speaking = False
            if spoke and self._owed:
                self._gen += 1
                self._schedule(self._gen, self._delay)
            pcm = update.pending

    def _schedule(self, gen: int, delay: float) -> None:
        """A frame after *delay*, held while the audio holds speech or the
        decoder is behind it."""
        task = asyncio.create_task(self._emit(gen, delay))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _emit(self, gen: int, delay: float) -> None:
        try:
            await self._wait(delay)
        except asyncio.CancelledError:
            return
        if gen != self._gen or self._partial or self._speaking or not self._can_submit():
            return
        await self._pay()

    async def _pay(self, *, next_began: bool = False) -> None:
        """Send the frame the utterance owes, once, marked ``next_began`` when
        the next utterance had already begun, with where in the stream the sound of
        its words begins (``began_at_ms``) where the recogniser told that."""
        began_at_ms = self._began_at_ms[0] if self._began_at_ms else None
        self._began_at_ms.clear()
        if not self._owed or self._ws.closed:
            return
        self._owed = False
        frame: dict[str, object] = {"type": "endpoint", "complete": True}
        if next_began:
            frame["next_began"] = True
        if began_at_ms is not None:
            frame["began_at_ms"] = began_at_ms
        try:
            await self._ws.send_json(frame)
        except Exception:
            logger.debug("stt endpoint frame send failed", exc_info=True)

    async def _wait(self, delay: float) -> None:
        """The wait before a frame goes, *delay* seconds: its own method, so a test
        reads the delay on one judge without patching ``asyncio``, which every
        owner of the facade binds."""
        await asyncio.sleep(delay)

    async def aclose(self) -> None:
        tasks = list(self._tasks)
        if not tasks:
            return
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


#: Either judge; both expose the same seven calls.
SpeechEndpointer = Union[_Endpointer, _VadEndpointer]


def _wants_vad(request: web.Request) -> bool:
    query = getattr(request, "query", None)
    return query is not None and query.get(ENDPOINT_QUERY) == ENDPOINT_VAD


def _build_endpointer(
    ws: web.WebSocketResponse,
    cfg: "KiroCrewConfig",
    request: web.Request,
    *,
    can_submit: Callable[[], bool] | None = None,
) -> "SpeechEndpointer | None":
    """The end-of-utterance judge for this stream, or None when there is none.

    A stream opened with ``?endpoint=vad`` gets the model-free
    :class:`_VadEndpointer` whatever ``stt.endpointing`` says, and never the
    semantic judge: that start option is the promise that nothing it hears
    reaches a model on the way to an endpoint. Every other stream gets the
    semantic judge only when ``stt.endpointing`` is on and a ``SessionManager``
    is reachable (the judge is a background model call). ``None`` means no
    ``endpoint`` frame is ever emitted, which is the default: that frame means
    "the request looks complete, you may auto-submit", so it is a separate
    decision from a recogniser deciding an utterance is over.
    """
    if _wants_vad(request):
        return _VadEndpointer(ws, silence_ms=cfg.stt.silence_ms, can_submit=can_submit)
    if not cfg.stt.endpointing:
        return None
    state = request.app.get("state")
    sessions = getattr(state, "sessions", None)
    if sessions is None:
        return None
    return _Endpointer(ws, sessions, can_submit=can_submit)
