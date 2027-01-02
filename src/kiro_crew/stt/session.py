"""A live recognition session: PCM in, partial and final transcripts out.

whisper.cpp is not a streaming recogniser. It decodes a buffer, so "live" text
has to be produced by decoding repeatedly as audio arrives, and the only real
question is *what* to re-decode. Decoding the whole utterance every time is the
obvious answer and the wrong one: repeated work grows with the recording and
can fall behind the speaker, especially with large models on CPU runtimes.

So the detector that decides when the utterance ended also decides where to cut
it. On a pause too short to end the utterance, the audio so far is decoded once,
its text is *committed*, and the live buffer resets. A partial is then
``committed text + a decode of the current phrase``, which costs what the current
phrase costs rather than what the whole recording costs, and committed text never
regresses under the speaker.

Those committed decodes are for display only. The **final** transcript is one
decode of the entire buffer but a long quiet ahead of the speech, so the text that
reaches the user's message box has the full context the model would have had if it had
never been streamed. Partials are fast and approximate on purpose; the final is
accurate.

That decode need not wait until the detector calls the utterance over. Where the
transport tells the session what it has received (:meth:`LocalSession.note_speech`),
it starts in the pause that may be the end, its text takes the place of the committed
one, and it is taken back when the speaker goes on.

This module owns no socket and no HTTP. It emits :class:`SttEvent` values and
lets the transport render them, which is what makes a session testable without
one.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field, replace

import numpy as np

from kiro_crew.stt import engine as engine_mod
from kiro_crew.stt import models, telemetry
from kiro_crew.stt.engine import LoadedKey
from kiro_crew.stt.hallucinations import filter_hallucinations
from kiro_crew.stt.limits import (
    DEFAULT_PARTIAL_INTERVAL_MS,
    MIN_PARTIAL_INTERVAL_MS,
)
from kiro_crew.stt.vad import (
    ABSOLUTE_SILENCE_DB,
    DEFAULT_SILENCE_MS,
    FRAME_SAMPLES,
    SAMPLE_RATE_HZ,
    SPEECH_MARGIN_DB,
    Endpointer,
    _frame_db,
)

logger = logging.getLogger(__name__)

#: Shortest audio whisper.cpp will accept: it returns nothing at all for less.
#: A shorter buffer is padded up to this rather than withheld (see :func:`_padded`),
#: so a first partial and a one-word command both still transcribe.
MIN_DECODE_SECS = 1.0

#: A phrase is committed once it reaches this length even without a pause, so a
#: speaker who never breathes cannot grow the partial buffer without bound.
#: Actual inference latency depends on the model and its runtime acceleration.
MAX_PHRASE_SECS = 8.0

#: Audio needed before a pause is worth committing. Without a floor, the gap
#: between two words would cut a phrase in half and the model would lose the
#: context that makes the second half decode correctly.
MIN_COMMIT_SECS = 1.0

#: A quiet consonant or a syllable gap is not a phrase boundary. Require a short
#: sustained pause before discarding the phrase context used by live hypotheses.
PHRASE_SILENCE_MS = 160

#: How long it is quiet before an utterance is decoded early
#: (:meth:`LocalSession._decode_early`). Longer than for a phrase: a soft last syllable lies
#: under the detector's margin, and a decode that starts while it is still said loses it.
EARLY_SILENCE_MS = 400

#: How far speech stands above the room for an early decode. Nearer to it more than the last
#: syllable lies under that margin, and the recogniser needs all the sound behind it.
EARLY_RISE_DB = 30.0

#: The longest utterance decoded early (:meth:`LocalSession._decode_early`): what one
#: window of the recogniser holds (30 s), with room to spare. A longer one would cost
#: several windows in each of its pauses.
MAX_EARLY_DECODE_SECS = 25.0

#: Ceiling on a single session's buffered audio. At 16 kHz float32 this is
#: 4 bytes per sample, so ten minutes is ~38 MB. The point is to bound a client
#: that streams forever, and the transport's own duration cap normally fires
#: first.
MAX_SESSION_SECS = 600

#: Advisory English for a final decode that failed. Advisory because the machine
#: readable ``code`` beside it is the contract the dashboard renders from; this text
#: is what a client with no catalog entry for that code shows instead, and what the
#: log carries. Names retrying as the action because the fault is per-decode: the
#: model stays resident and the next utterance normally succeeds.
DECODE_FAILED_ADVISORY = "the speech recogniser could not finish this transcript"

#: What whisper decodes from room tone with no speech in it. Not part of
#: `filter_hallucinations`, whose list must never match dictated speech: dropped
#: only from a later utterance whose detector heard no speech.
_SILENCE_FILLERS = frozenset({"you", "thank you"})

#: Frames a recording must hold above its own quiet floor before a final whose
#: detector heard no speech is decoded. 60 ms: shorter than any spoken word, longer
#: than a key click or a bump on the microphone.
MIN_SPEECH_EVIDENCE_FRAMES = 3

#: The percentile of a recording's frame energies taken as its quiet floor. Low
#: enough to land in the pauses of any speech, high enough that a few unusually
#: quiet frames do not set it.
_QUIET_FLOOR_PERCENTILE = 10.0

#: The percentile of the frame energies of speech taken as how loud it is.
_LOUD_PERCENTILE = 90.0

#: How far above that floor :data:`MIN_SPEECH_EVIDENCE_FRAMES` frames IN A ROW must
#: stay to count as speech too quiet for the detector's onset margin. Lower than that
#: margin because a missed word is lost for good. Steady white, pink and fan-shaped
#: noise holds under 5 dB above its own floor for that long; a short word that peaks
#: 9 dB above the room holds over 7 dB.
SUSTAINED_RISE_DB = 6.0

#: Quiet kept ahead of the detected speech when the rest is left out of a decode: room
#: for a soft first consonant, and short enough that the speech is what whisper picks
#: the language from. After a sized preview it hears about the first 10 s for that.
#: As much is kept on both sides of what may be a word in that quiet.
LEAD_IN_SECS = 0.5

#: The shortest quiet left out. A pause before a dictation is not: the speech then still
#: falls in what whisper picks the language from, and the audio stays as it was recorded.
MIN_LEADING_QUIET_SECS = 5.0


def _padded(audio: np.ndarray) -> np.ndarray:
    """Extend *audio* with silence up to the recogniser's minimum length.

    whisper.cpp returns nothing for a buffer under a second, so a genuinely short
    utterance ("stop", "yes") would otherwise be dropped rather than transcribed.
    Padding preserves the word while satisfying the recognizer's input floor.
    """
    minimum = int(MIN_DECODE_SECS * SAMPLE_RATE_HZ)
    if audio.size >= minimum:
        return audio
    return np.concatenate((audio, np.zeros(minimum - audio.size, dtype=np.float32)))


def _is_audible(audio: np.ndarray) -> bool:
    """Whether *audio* carries anything above the digital-silence floor.

    Measures the loudest 20 ms frame rather than the whole buffer's average, so a
    single spoken word inside a long quiet recording still counts. A muted device,
    an unplugged input and a stream of exact zeros all fall below the floor.
    """
    usable = audio.size - (audio.size % FRAME_SAMPLES)
    if usable <= 0:
        return bool(audio.size) and float(np.abs(audio).max()) > 0.0
    frames = audio[:usable].reshape(-1, FRAME_SAMPLES)
    rms = np.sqrt(np.mean(np.square(frames, dtype=np.float64), axis=1) + 1e-20)
    peak_db = 20.0 * np.log10(float(rms.max()) + 1e-20)
    return bool(peak_db > ABSOLUTE_SILENCE_DB)


def _holds_speech(audio: np.ndarray) -> bool:
    """Whether *audio* rises above its own quiet floor, judged on the whole recording.

    For a final whose detector heard no speech. Room tone clears the digital-silence
    floor of :func:`_is_audible`, and whisper fed it invents a sentence. The
    streaming detector judges each frame against the floor seen so far; this judges
    every frame against the recording's own floor, so it keeps speech the detector
    missed: a word too short to latch it, or one whose first frame seeded its floor.

    The floor is a low percentile of the energies of every frame but exact zeros, so a
    microphone warming up does not stand in for the room, and the faint background of a
    low-gain one still does. Speech is :data:`MIN_SPEECH_EVIDENCE_FRAMES` audible frames
    in a row clearing that floor by :data:`SUSTAINED_RISE_DB`, which keeps a quiet word,
    or as many anywhere clearing it, held no lower than the digital-silence floor, by
    the detector's own margin. Under ``MIN_DECODE_SECS`` of nonzero frames may be
    nothing but a word between noise-gated zeros, which would be its own floor, so there
    the detector's margin is measured from every frame. A recording under
    ``MIN_DECODE_SECS`` counts as speech: too few frames to tell a floor from a word.
    """
    usable = audio.size - (audio.size % FRAME_SAMPLES)
    if usable < int(MIN_DECODE_SECS * SAMPLE_RATE_HZ):
        return True
    frames = audio[:usable].reshape(-1, FRAME_SAMPLES)
    rms = np.sqrt(np.mean(np.square(frames, dtype=np.float64), axis=1) + 1e-20)
    frame_db = 20.0 * np.log10(rms + 1e-20)
    nonzero_db = frame_db[frames.any(axis=1)]
    if not nonzero_db.size:
        return False
    room_db = float(np.percentile(nonzero_db, _QUIET_FLOOR_PERCENTILE))
    raised_db = max(ABSOLUTE_SILENCE_DB, room_db + SUSTAINED_RISE_DB)
    raised = (frame_db > raised_db).astype(np.int64)
    run = np.ones(MIN_SPEECH_EVIDENCE_FRAMES, dtype=np.int64)
    if int(np.convolve(raised, run, mode="valid").max()) == MIN_SPEECH_EVIDENCE_FRAMES:
        return True
    if nonzero_db.size * FRAME_SAMPLES < int(MIN_DECODE_SECS * SAMPLE_RATE_HZ):
        room_db = float(np.percentile(frame_db, _QUIET_FLOOR_PERCENTILE))
    floor_db = max(ABSOLUTE_SILENCE_DB, room_db)
    loud = int(np.count_nonzero(frame_db > floor_db + SPEECH_MARGIN_DB))
    if loud >= MIN_SPEECH_EVIDENCE_FRAMES:
        return True
    logger.info(
        "Voice final skipped: no speech in %.1fs of audio (floor %.1f dBFS, peak %.1f dBFS)",
        usable / SAMPLE_RATE_HZ,
        floor_db,
        float(frame_db.max()),
    )
    return False


def _rises(audio: np.ndarray, heard: int = 0) -> np.ndarray:
    """Which frames of a part the detector heard no speech in may be of a word it missed.

    Those that are either evidence of :func:`_holds_speech`. The room is measured on that
    part alone, so louder speech beside it cannot make a soft word pass for the room, and
    exact zeros count as quiet, so neither can a noise gate around it. The first *heard*
    samples tell what the room is, and a word that ends in them is none that was missed.
    """
    usable = audio.size - audio.size % FRAME_SAMPLES
    if usable < MIN_SPEECH_EVIDENCE_FRAMES * FRAME_SAMPLES:
        return np.empty(0, dtype=np.int64)
    first = -(-heard // FRAME_SAMPLES)
    frame_db = _frame_db(audio[:usable].reshape(-1, FRAME_SAMPLES))
    room_db = float(np.percentile(frame_db, _QUIET_FLOOR_PERCENTILE))
    raised = frame_db > max(ABSOLUTE_SILENCE_DB, room_db + SUSTAINED_RISE_DB)
    run = np.ones(MIN_SPEECH_EVIDENCE_FRAMES, dtype=np.int64)
    in_a_row = np.convolve(raised.astype(np.int64), run, mode="valid") == run.size
    found = np.convolve(in_a_row.astype(np.int64), run) > 0
    found, frame_db = found[first:], frame_db[first:]
    loud = frame_db > max(ABSOLUTE_SILENCE_DB, room_db) + SPEECH_MARGIN_DB
    if np.count_nonzero(loud) >= MIN_SPEECH_EVIDENCE_FRAMES:
        found |= loud
    return first + np.flatnonzero(found)


def _long_quiet(ahead: int, rises: np.ndarray) -> tuple[tuple[int, int], ...]:
    """Each long stretch, from which sample to which, of the first *ahead* samples of an
    utterance that holds no word. *rises*: the frames there that may be of one (:func:`_rises`).

    An utterance's buffer starts where the last one ended, so it can open with a minute
    of a quiet room. Whisper picks the language from the start of what it is given and
    invents words for quiet, so a sentence after a long quiet came out in another
    language or not at all.

    A lost word is worse than a wrong language, so what may be one is no part of a stretch, nor
    are the :data:`LEAD_IN_SECS` on both sides of it. A stretch that is then shorter than
    :data:`MIN_LEADING_QUIET_SECS` is none.
    """
    lead_in = int(LEAD_IN_SECS * SAMPLE_RATE_HZ)
    begins = [0, *((int(frame) + 1) * FRAME_SAMPLES + lead_in for frame in rises)]
    ends = [*(int(frame) * FRAME_SAMPLES - lead_in for frame in rises), ahead]
    least = int(MIN_LEADING_QUIET_SECS * SAMPLE_RATE_HZ)
    return tuple((start, end) for start, end in zip(begins, ends) if end - start >= least)


def _without(audio: np.ndarray, stretches: tuple[tuple[int, int], ...]) -> list[np.ndarray]:
    """The parts of *audio* beside *stretches* of it."""
    edges = [0, *(at for stretch in stretches for at in stretch), audio.size]
    return [audio[start:end] for start, end in zip(edges[::2], edges[1::2])]


@dataclass(frozen=True)
class SttEvent:
    """One thing that happened in a session, in transport-neutral form.

    ``kind`` is the discriminator and mirrors the websocket frame names the
    dashboard already speaks, so the transport is a rename rather than a
    translation. ``code`` carries a machine-readable reason on an error or a
    status, because the dashboard renders localised text and cannot key off an
    English sentence.
    """

    kind: str
    text: str = ""
    code: str = ""
    stage: str = ""
    downloaded_bytes: int = 0
    total_bytes: int = 0
    #: Internal final acknowledgement: cumulative input samples covered by this
    #: result, excluding decode padding and any coalesced next-utterance tail.
    audio_end_sample: int = field(default=0, compare=False)
    #: Internal: where on that count the sound a final's words come from begins, ``None``
    #: when that is not known. It can be a minute back: speech too quiet for the detector
    #: is kept until louder speech comes.
    audio_start_sample: int | None = field(default=None, compare=False)
    #: Internal: this final ends at the detector's length ceiling, not at silence
    #: (``vad.Endpointer.capped``), so the speaker may still be talking.
    cut: bool = field(default=False, compare=False)


KIND_STATUS = "status"
KIND_PARTIAL = "partial"
KIND_FINAL = "final"
KIND_ERROR = "error"

STAGE_DOWNLOADING = "downloading"
#: The model is on disk but not yet resident, so this session must load it (and
#: re-hash it against its pin) before the first ``ready``. Emitted to the client
#: BEFORE that load starts, because the load is otherwise silent: a present-model
#: first session sends no ``status`` (nothing is downloading) and no other frame
#: until ``ready``, so a cold load that outruns the client's pre-``ready`` budget is
#: indistinguishable from a hung microphone. This frame, and the log line beside
#: it, are the only signal that the load is under way.
STAGE_PREPARING = "preparing"
STAGE_READY = "ready"


@dataclass
class _Buffers:
    """Audio held by a session, split by what has already been decoded for display.

    The two lists and the two counts move together, which is why growing them is a
    method rather than four statements at the call site: an edit that appended to
    one list and forgot a count would leave the phrase length disagreeing with the
    phrase audio, and every cut decision reads that length.
    """

    #: Everything heard so far, including the current phrase. The final decodes this,
    #: but for what is ``left_out``.
    full: list[np.ndarray] = field(default_factory=list)
    #: The current phrase, since the last commit. Partials decode this.
    phrase: list[np.ndarray] = field(default_factory=list)
    phrase_samples: int = 0
    total_samples: int = 0
    #: The quiet ahead of the speech that no decode gets (:func:`_long_quiet`); ``None`` until
    #: the detector hears speech.
    left_out: tuple[tuple[int, int], ...] | None = None
    #: Where the sound of the words begins: with the buffer when that may hold a voice too
    #: soft for the detector, at the detected speech when all ahead of it is quiet, ``None``
    #: when too little is ahead of it to tell.
    heard_from: int | None = 0

    def append(self, pcm: np.ndarray) -> None:
        """Add *pcm* to both buffers and keep the counts in step."""
        self.full.append(pcm)
        self.phrase.append(pcm)
        self.phrase_samples += pcm.size
        self.total_samples += pcm.size

    def take_phrase(self) -> list[np.ndarray]:
        """Return the current phrase's audio and start a new one."""
        phrase, self.phrase, self.phrase_samples = self.phrase, [], 0
        return phrase

    def speech_began(self, speech_start: int) -> None:
        """Settle the leading quiet once, and leave what is long of it out of the first phrase.

        No phrase is cut before speech is heard, so the first one still starts where
        the utterance does.
        """
        audio = np.concatenate(self.phrase)
        ahead = max(0, speech_start - int(LEAD_IN_SECS * SAMPLE_RATE_HZ))
        rises = _rises(audio[:ahead])
        if ahead < MIN_SPEECH_EVIDENCE_FRAMES * FRAME_SAMPLES:
            self.heard_from = None
        elif not rises.size:
            self.heard_from = speech_start
        self.left_out = _long_quiet(ahead, rises)
        self.phrase = _without(audio, self.left_out)
        self.phrase_samples = sum(part.size for part in self.phrase)

    @property
    def utterance_samples(self) -> int:
        """How long the part is that a decode of the whole utterance gets."""
        return self.total_samples - sum(end - start for start, end in self.left_out or ())


@dataclass(frozen=True)
class _EarlyDecode:
    """The utterance as it stood in a pause, decoded before the detector called it over."""

    #: Where the speech before that pause ends. Speech since then has moved it.
    speech_end: int
    #: How much of the utterance the decode heard.
    samples: int
    #: ``None`` when the decode was taken back or failed, empty when it heard no words.
    text: str | None = None


class LocalSession:
    """Drives the resident recogniser over a live audio stream.

    One session per client connection. Not thread-safe and not re-entrant: it is
    driven from the single task that owns the socket.

    A session spans MANY utterances: the detector finalising one emits its final,
    resets, and listens for the next, as the other two providers do behind the same
    socket. Both clients (`useStreamingStt`, `useMeetingTranscription`) accumulate
    finals, and `useMeetingTranscription` does not restart after a server-side close,
    so ending on the first pause would kill a meeting's transcription while the UI
    still showed Live. Only the client (a `stop` frame, a close) or a resource
    ceiling ends a session.
    """

    def __init__(
        self,
        *,
        model_name: str = models.DEFAULT_MODEL,
        language: str = "",
        silence_ms: int = DEFAULT_SILENCE_MS,
        partial_interval_ms: int = DEFAULT_PARTIAL_INTERVAL_MS,
        idle_evict_secs: int = engine_mod.DEFAULT_IDLE_EVICT_SECS,
        timeout_secs: int = engine_mod.DEFAULT_TIMEOUT_SECS,
        threads: int | None = None,
    ) -> None:
        self._model_name = model_name
        self._language = language
        self._partial_interval = max(MIN_PARTIAL_INTERVAL_MS / 1000.0, partial_interval_ms / 1000.0)
        self._engine = engine_mod.shared_engine(
            idle_evict_secs=idle_evict_secs, timeout_secs=timeout_secs, threads=threads
        )
        # Kept so each utterance gets a FRESH detector: `Endpointer`'s ENDED state is
        # terminal by design (it must not re-arm under a client that keeps sending
        # after a finalise), so continuing means replacing it, not resetting it.
        self._silence_ms = silence_ms
        self._endpointer = Endpointer(silence_ms=silence_ms)
        self._buffers = _Buffers()
        self._finalized_samples = 0
        self._committed = ""
        self._last_partial = 0.0
        self._early: _EarlyDecode | None = None
        # The newest speech the transport has received (:meth:`note_speech`).
        self._heard: tuple[int, int] | None = None
        # Where the newest utterance ends that is over in what was received (:meth:`note_end`).
        self._over = 0
        self._cancelled = False
        self._partials_stopped = False
        self._ended = False
        # Set by prepare(); every decode carries it so a concurrent session
        # cannot retarget this one's model or language unnoticed.
        self._key: LoadedKey | None = None
        # The reload `_reload_if_released` started, and whether it failed this utterance.
        self._reload: asyncio.Task[LoadedKey | None] | None = None
        self._reload_failed = False

    @property
    def ended(self) -> bool:
        """Whether the SESSION is over, i.e. no further audio will be accepted.

        True only after :meth:`finish` or :meth:`cancel`. Deliberately not set by the
        detector finalising an utterance: see the class docstring.
        """
        return self._ended

    @property
    def has_pending_audio(self) -> bool:
        """Whether anything worth decoding has arrived since the last final.

        What a transport's teardown needs to know, and NOT the same question as "has
        a final been sent". Over a multi-utterance session both are true at once: the
        detector finalises utterance one, the speaker starts utterance two, and the
        client then stops. Deciding on "a final already went out" discards that
        second utterance; deciding on this decodes it.

        Measures audibility rather than sample count, because the frames that arrive
        immediately after a finalise are the trailing silence that CAUSED it. Counting
        those would make this true almost always and spend a full-buffer decode on
        room tone at the end of every session.
        """
        if self._buffers.total_samples == 0:
            return False
        return bool(_is_audible(self._joined(self._buffers.full)))

    def pending_download(self) -> models.WhisperModel | None:
        """The model this session must fetch before it can run, or ``None``.

        Asked BEFORE :meth:`prepare`, because a transport has to say "downloading,
        148 MB" while the transfer is happening rather than after it: a silent
        multi-hundred-megabyte fetch is indistinguishable from a hang, which is the
        worst moment in a first-run voice experience. ``prepare`` cannot report it
        itself, since it only returns once the transfer it is waiting on is done.
        """
        model = models.resolve(self._model_name)
        # A custom model is never downloaded, so there is no transfer to announce;
        # an unusable file fails in `prepare` with its reason.
        if model.name == models.CUSTOM_MODEL:
            return None
        return None if models.is_present(model) else model

    def pending_load(self) -> bool:
        """Whether :meth:`prepare` will block loading the model into memory.

        True when the weights are on disk but the shared recogniser holds no
        resident context for this session's model, language and thread count, so
        ``prepare`` must re-hash the file against its pin (up to 1.6 GB) and build a
        native context before it can answer. Nothing reaches the client during that
        work (:meth:`pending_download` is ``None``), and on a slow host it outruns the
        client's pre-``ready`` buffer and the mic releases. Asked BEFORE
        :meth:`prepare` so the transport can announce the load.

        Advisory, like :meth:`pending_download`: a concurrent session can change the
        resident model in between, which at worst skips an announce or sends one
        extra preparing frame. ``prepare`` still loads either way.
        """
        model = models.resolve(self._model_name)
        if not models.is_present(model):
            return False
        key = engine_mod.LoadedKey(
            str(models.model_path(model)),
            self._language,
            self._engine.thread_count(),
        )
        return self._engine.loaded_key != key

    async def prepare(self) -> list[SttEvent]:
        """Make the recogniser ready, fetching the model if this is a first run.

        Returns the events a transport must relay, which is an error and nothing
        else: an empty list means the session is ready. Progress is deliberately
        not reported through the return value (see :meth:`pending_download`); live
        byte counts come from the model store's status instead.
        """
        events: list[SttEvent] = []
        result = await self._engine.ensure_loaded(self._model_name, self._language)
        if not result.ok:
            events.append(SttEvent(KIND_ERROR, text=result.detail, code=result.code))
            return events
        self._key = self._engine.loaded_key
        return events

    async def feed(self, raw_int16: bytes, *, allow_partial: bool = True) -> list[SttEvent]:
        """Consume one chunk of little-endian int16 PCM and return what to emit.

        Returns utterance finals and at most one partial. ``allow_partial=False``
        lets a transport catch up on queued audio without spending inference on
        obsolete display text. Every sample still reaches endpointing and finals.
        """
        if self._cancelled or self._ended:
            return []
        pcm = engine_mod.pcm_from_int16(raw_int16)
        if pcm.size == 0:
            return []

        if self._buffers.total_samples + pcm.size > MAX_SESSION_SECS * SAMPLE_RATE_HZ:
            logger.info("Voice session hit its %ds audio ceiling; finalising", MAX_SESSION_SECS)
            return [await self.finish()]

        # Pushed BEFORE the buffer append, because a chunk that ends the utterance has
        # to be SPLIT rather than filed whole. The caller's chunk is much longer than a
        # detector frame (a browser sends ~100 ms against 20 ms), so the chunk carrying
        # the endpoint routinely carries the start of the next utterance too. Appending
        # it first put a resumed word into the utterance that just closed -- where it
        # lands after a hangover of silence and contributes nothing -- and clipped that
        # word's onset off the utterance it actually belongs to.
        events: list[SttEvent] = []
        update = self._endpointer.push(pcm)
        while update.ended:
            tail = update.pending
            self._buffer(pcm[: pcm.size - tail.size])
            events.append(await self._finalise_utterance())
            if not tail.size:
                return events
            # A legal WebSocket frame can contain several seconds, hence several
            # utterances. Process every endpoint in its tail before accepting more.
            pcm = tail
            update = self._endpointer.push(pcm)

        self._buffer(pcm)

        if events or not allow_partial or self._partials_stopped:
            return events

        speech_end = self._endpointer.speech_end_sample
        if speech_end is None:
            # Nothing has been recognised as speech yet, so there is nothing to
            # show and nothing worth decoding. Gated on the DETECTOR here, not on
            # the audibility test finish() uses, and the asymmetry is deliberate:
            # a partial is cosmetic and repeatable, so a conservative gate costs at
            # most a late first partial, while room tone that slipped past it would
            # put an invented sentence on screen. finish() takes the opposite
            # trade, because the text it returns is the text the user keeps.
            return []
        if self._early is not None and self._early.speech_end == speech_end:
            # Still the pause an early decode was tried in: nothing new to hear.
            return []

        phrase_secs = self._buffers.phrase_samples / SAMPLE_RATE_HZ
        # A gap in the audio right now is the best place to cut, because the model
        # decodes a phrase far better than it decodes half of one. Reads the
        # frame-level ``silent``, not the utterance-level ``speech``, which stays
        # true across exactly these pauses. The length ceiling is the fallback for
        # a speaker who never pauses, so the partial buffer is bounded either way.
        pause = self._endpointer.silence_ms >= PHRASE_SILENCE_MS
        if phrase_secs >= MAX_PHRASE_SECS or (pause and phrase_secs >= MIN_COMMIT_SECS):
            if await self._commit_phrase():
                # Report the text the commit just confirmed. A commit is the moment
                # a phrase became settled, so staying silent here would leave the
                # user watching a stalled box at exactly the point most was learned.
                self._last_partial = time.monotonic()
                return [SttEvent(KIND_PARTIAL, text=self._committed)]
            return []

        short = self._buffers.utterance_samples <= MAX_EARLY_DECODE_SECS * SAMPLE_RATE_HZ
        if pause and self._heard is not None and short and self._stands_out():
            if self._endpointer.silence_ms < EARLY_SILENCE_MS:
                return []
            return await self._decode_early(speech_end)

        now = time.monotonic()
        if now - self._last_partial < self._partial_interval:
            return []
        phrase = self._joined(self._buffers.phrase)
        if phrase.size == 0:
            return []
        if not self._reload_if_released():
            return []
        try:
            text = await self._engine.decode(
                _padded(phrase),
                superseding=True,
                expect=self._key,
                abort_if=self._partial_obsolete,
                kind=telemetry.KIND_PARTIAL,
                sized_window=True,
            )
        except engine_mod.DecodeFailed as exc:
            # A partial is cosmetic and the next one is moments away, so one failed
            # decode must not end a session the speaker is still talking into. Logged
            # rather than surfaced: only the FINAL is text the user keeps, so that is
            # the one whose failure they have to be told about.
            logger.warning("Partial decode failed: %s", exc.detail)
            return []
        finally:
            # Cadence starts when inference finishes: measuring from its start
            # makes a slow CPU immediately decode the next obsolete frame again.
            self._last_partial = time.monotonic()
        if not text:
            # An empty result here is a superseded decode, not silence: newer
            # audio arrived and aborted it. Emitting an empty partial would blank
            # the user's textbox mid-sentence.
            return []
        return [SttEvent(KIND_PARTIAL, text=self._with_committed(text))]

    def _buffer(self, pcm: np.ndarray) -> None:
        """File *pcm* under the current utterance, once the detector has read it."""
        self._buffers.append(pcm)
        speech_start = self._endpointer.speech_start_sample
        if speech_start is not None and self._buffers.left_out is None:
            self._buffers.speech_began(speech_start)

    async def finish(self) -> SttEvent:
        """End the SESSION: decode what is buffered and accept no more audio.

        Called when the client stops (a ``stop`` frame, a close) or a resource
        ceiling fires, NOT when the detector finalises an utterance -- that is
        :meth:`_finalise_utterance`, which leaves the session running.
        """
        self._ended = True
        event = await self._decode_utterance()
        # Only on the terminal path. Per utterance this would release the model in
        # the middle of a meeting whenever the idle window is short.
        await self._engine.maybe_evict()
        return event

    async def _finalise_utterance(self) -> SttEvent:
        """Emit the current utterance's final and re-arm for the next one.

        The session stays open. Everything utterance-scoped is reset -- the audio,
        the committed display text and the detector -- because the next utterance
        must not decode with this one's audio in front of it or its text prefixed to
        the result.
        """
        event = await self._decode_utterance()
        if event.kind == KIND_FINAL and self._endpointer.capped:
            event = replace(event, cut=True)
        self._finalized_samples += self._buffers.total_samples
        self._buffers = _Buffers()
        self._committed = ""
        self._last_partial = 0.0
        self._early = None
        self._reload_failed = False
        if self._reload is not None and self._reload.done():
            self._reload = None  # the final above used what it loaded, or loaded again
        self._endpointer = Endpointer(silence_ms=self._silence_ms)
        return event

    async def _decode_utterance(self) -> SttEvent:
        """Decode everything buffered for the current utterance.

        This is a full-buffer decode rather than the committed partials joined
        together, so the model sees the whole utterance and the text the user
        keeps is not a concatenation of context-free fragments. Only a long quiet
        ahead of the speech is left out (:func:`_long_quiet`). It is over already
        when the pause that ended the utterance decoded it (:meth:`_decode_early`).

        Answers a ``final`` -- possibly an empty one, which means nothing was heard --
        or an ``error`` when the decode itself failed. Those are different outcomes
        with different remedies, and reporting the second as the first is what made a
        failed decode look like a silent room.
        """
        audio_end_sample = self._finalized_samples + self._buffers.total_samples
        if self._cancelled:
            return SttEvent(KIND_FINAL, text="", audio_end_sample=audio_end_sample)
        audio = self._joined(self._buffers.full)
        if not _is_audible(audio):
            # A muted or unplugged device delivers digital silence, which the model
            # would turn into an invented sentence.
            #
            # Measured on the audio, NOT read from the detector: the detector can miss
            # real speech (a first frame mid-word seeds its noise floor at speech
            # level), and a dropped sentence is worse than a hallucination, which
            # filter_hallucinations below handles.
            return SttEvent(KIND_FINAL, text="", audio_end_sample=audio_end_sample)
        if not self._endpointer.speech_frames_seen and not _holds_speech(audio):
            # Room tone with nothing said in it, in any utterance, the first too:
            # whisper turns it into an invented sentence that no text filter can
            # tell from dictation. Judged on the audio, so speech the detector
            # missed still has frames above the recording's own quiet floor.
            return SttEvent(KIND_FINAL, text="", audio_end_sample=audio_end_sample)
        try:
            text = self._early_text(audio)
            if text is None:
                text = await self._engine.decode(
                    self._to_decode(audio), expect=self._key, kind=telemetry.KIND_FINAL
                )
            if not text and self._engine.loaded_key != self._key:
                # The engine refuses a decode whose model a concurrent session replaced
                # (e.g. `stt.model` changed mid-meeting), which would drop the utterance.
                # Re-prepare and retry ONCE, as `transcribe_pcm` does: looping would let
                # two sessions with different settings starve each other, and an empty
                # transcript may be genuine.
                result = await self._engine.ensure_loaded(self._model_name, self._language)
                if not result.ok:
                    return SttEvent(KIND_ERROR, text=result.detail, code=result.code)
                self._key = self._engine.loaded_key
                text = await self._engine.decode(
                    self._to_decode(audio), expect=self._key, kind=telemetry.KIND_FINAL
                )
        except engine_mod.DecodeFailed as exc:
            # The one decode whose failure the user has to be told about: this is the
            # text they keep. Reported as an `error` event rather than an empty final
            # because the transport drops an empty final, so returning one is exactly
            # how a failed decode became a dictation that vanished with no feedback.
            logger.warning("Final transcript decode failed: %s", exc.detail)
            return SttEvent(KIND_ERROR, text=DECODE_FAILED_ADVISORY, code=exc.code)
        # Only the final is filtered. A partial is a prefix of speech still in
        # progress, so collapsing a repetition there could delete one the speaker
        # had only begun.
        text = filter_hallucinations(text or "")
        if (
            self._finalized_samples
            and not self._endpointer.speech_frames_seen
            and text.rstrip(".!? ").casefold() in _SILENCE_FILLERS
        ):
            # Room tone after a pause. Whole text only: a short word after a gated
            # (digitally silent) pause can also fail to latch the detector.
            text = ""
        heard_from = self._buffers.heard_from
        return SttEvent(
            KIND_FINAL,
            text=text,
            audio_end_sample=audio_end_sample,
            audio_start_sample=None if heard_from is None else self._finalized_samples + heard_from,
        )

    async def _decode_early(self, speech_end: int) -> list[SttEvent]:
        """Decode the whole utterance in a pause, before the detector calls it over.

        The detector waits out ``silence_ms`` before it ends an utterance. Most pauses that
        get here are that end, so the final's decode starts now and its text is there when
        the wait is over (:meth:`_early_text`). The pause's phrase was committed first, so
        live text never waits for this. One try for each pause, taken back when the speaker
        goes on (:meth:`note_speech`) or another session needs the recogniser.
        """
        samples = self._buffers.total_samples
        self._early = _EarlyDecode(speech_end, samples)
        if not self._reload_if_released():
            return []
        try:
            text = await self._engine.decode(
                self._to_decode(self._joined(self._buffers.full)),
                superseding=True,
                expect=self._key,
                abort_if=self._spoke_on,
                kind=telemetry.KIND_FINAL,
            )
        except engine_mod.DecodeFailed as exc:
            logger.warning("Early decode failed: %s", exc.detail)
            return []
        # Without words it is an answer too: asked again, whisper makes some up for a cough.
        self._early = _EarlyDecode(speech_end, samples, text)
        if not text:
            return []
        # The best text there is for everything said so far: live text goes on from it.
        self._buffers.take_phrase()
        self._committed = text
        self._last_partial = time.monotonic()
        return [SttEvent(KIND_PARTIAL, text=text)]

    def _to_decode(self, audio: np.ndarray) -> np.ndarray:
        """What a decode of the whole utterance gets of *audio*, which is all of it."""
        return _padded(self._joined(_without(audio, self._buffers.left_out or ())))

    def _stands_out(self) -> bool:
        """Whether the speech so far is well above the room (:data:`EARLY_RISE_DB`)."""
        start, end = self._endpointer.speech_start_sample, self._endpointer.speech_end_sample
        said = _frame_db(self._joined(self._buffers.full)[start:end].reshape(-1, FRAME_SAMPLES))
        loud_db = float(np.percentile(said, _LOUD_PERCENTILE))
        return loud_db - self._endpointer.noise_floor_db >= EARLY_RISE_DB

    def _early_text(self, audio: np.ndarray) -> str | None:
        """The text :meth:`_decode_early` already has for the utterance *audio*, if any.

        Only when nothing was said since: the detector heard no speech after that pause
        began, and the quiet that decode did not get holds no soft word either.
        """
        early = self._early
        if early is None or early.speech_end != self._endpointer.speech_end_sample:
            return None
        pause = audio[early.speech_end :]
        return None if _rises(pause, early.samples - early.speech_end).size else early.text

    def note_speech(self, utterance_start: int, speech_end: int) -> None:
        """Hear how far the speech the transport has RECEIVED goes, ahead of :meth:`feed`.

        Both count the samples of the whole stream: where the utterance that speech is in
        begins, and where its newest speech ends. An early decode runs only for a transport
        that tells this, because without it the audio queued behind one waits for its end.
        """
        self._heard = (utterance_start, speech_end)

    def note_end(self, end: int) -> None:
        """Hear that an utterance is over in what the transport has RECEIVED, at sample *end* of
        the stream. Its final is next, so live text of it that is still being decoded is taken
        back: whisper can decode half a sentence several times over, and the final waits."""
        self._over = end

    def _spoke_on(self) -> bool:
        """Whether the early decode's speaker went on. Speech of a later utterance, heard
        while a slow decode of this one still runs, leaves it alone."""
        if self._heard is None or self._early is None:
            return self._cancelled
        start, end = self._heard
        return self._cancelled or (
            start == self._finalized_samples and end > start + self._early.speech_end
        )

    def cancel(self) -> None:
        """Abandon the session. Any in-flight decode is left to abort on its own."""
        self._cancelled = True
        self._ended = True

    def stop_partials(self) -> None:
        """Stop cosmetic inference while queued audio is drained to the final."""
        self._partials_stopped = True

    def _partial_obsolete(self) -> bool:
        over = self._over > self._finalized_samples
        return self._cancelled or self._partials_stopped or over

    async def _commit_phrase(self) -> bool:
        """Fold the current phrase into the committed display text.

        Returns whether the committed text grew, so the caller knows whether there
        is anything new to show. A phrase carrying no audible content is discarded
        without a decode: transcribing room tone spends a decode to learn nothing
        and invites a hallucination into text the user cannot see being formed.
        """
        if not self._reload_if_released():
            self._buffers.take_phrase()  # out of the live text as on main, not decoded
            return False
        phrase = self._joined(self._buffers.take_phrase())
        if not _is_audible(phrase):
            return False
        try:
            text = await self._engine.decode(
                _padded(phrase),
                superseding=True,
                expect=self._key,
                abort_if=self._partial_obsolete,
                kind=telemetry.KIND_PHRASE_COMMIT,
                sized_window=True,
            )
        except engine_mod.DecodeFailed as exc:
            # Display-only text, so the same trade as a partial: skip this phrase and
            # keep the session alive. The phrase audio is still in the full buffer, so
            # the final decodes it with everything else and nothing is lost from the
            # text the user keeps.
            logger.warning("Phrase commit decode failed: %s", exc.detail)
            return False
        if not text:
            return False
        self._committed = f"{self._committed} {text}".strip()
        return True

    def _reload_if_released(self) -> bool:
        """Whether a cosmetic decode can run now; reload a model the idle sweep released.

        The sweep does not know about live sessions, and with nothing resident `decode`
        answers ``None``, so the live text stopped until the final reloaded. The first
        cosmetic decode to find NOTHING resident starts that reload as a task, so `feed`
        never waits for a load; ``restore_only`` keeps a model another caller loaded
        and fetches no missing one. A failed one waits for the next utterance.
        """
        task = self._reload
        if task is not None:
            if not task.done():
                return False
            self._reload = None
            key = None if task.cancelled() else task.result()
            if key is None:
                self._reload_failed = True
                return False
            self._key = key
        if self._key is None or self._engine.loaded_key is not None:
            return True
        if not self._reload_failed:
            self._reload = asyncio.create_task(self._restore())
        return False

    async def _restore(self) -> LoadedKey | None:
        try:
            result = await self._engine.ensure_loaded(
                self._model_name, self._language, restore_only=True
            )
        except Exception:  # noqa: BLE001 -- cosmetic; the final re-prepares and reports
            logger.warning("Reloading the released speech model failed", exc_info=True)
            return None
        # No await since the load lock was released, so this is the key just loaded.
        return self._engine.loaded_key if result.ok else None

    def _with_committed(self, text: str) -> str:
        return f"{self._committed} {text}".strip() if self._committed else text

    @staticmethod
    def _joined(chunks: list[np.ndarray]) -> np.ndarray:
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        if len(chunks) == 1:
            return chunks[0]
        return np.concatenate(chunks)


async def transcribe_pcm(
    pcm: np.ndarray,
    *,
    model_name: str = models.DEFAULT_MODEL,
    language: str = "",
    idle_evict_secs: int = engine_mod.DEFAULT_IDLE_EVICT_SECS,
    timeout_secs: int = engine_mod.DEFAULT_TIMEOUT_SECS,
    threads: int | None = None,
) -> tuple[str, engine_mod.Availability]:
    """One-shot decode of complete audio, for the batch path.

    Shares the resident model with live sessions, which is the whole point: a
    Slack voice memo and a dashboard dictation both land on a model that is
    already loaded.
    """
    if not _is_audible(pcm):
        return "", engine_mod.Availability(True)
    eng = engine_mod.shared_engine(
        idle_evict_secs=idle_evict_secs, timeout_secs=timeout_secs, threads=threads
    )
    result = await eng.ensure_loaded(model_name, language)
    if not result.ok:
        return "", result
    # Padded like the live paths: whisper.cpp returns nothing for a buffer under a
    # second, so a one-word voice memo ("stop", "yes") would otherwise transcribe
    # to nothing at all rather than to the word that was said.
    #
    # Retried ONCE, because the engine refuses a decode whose model was replaced by
    # a concurrent session between the prepare above and this call. A single retry
    # covers that; looping would let two sessions with different settings starve
    # each other indefinitely.
    padded = _padded(pcm)
    expected = eng.loaded_key
    try:
        # Labelled `batch`, not `final`: this is one whole recording decoded once,
        # with no partials before it and no phrase commits, so averaging it into the
        # live path's finals would flatter a number the live path never achieves.
        # Telling them apart is what lets a diagnostic answer "is dictation slow, or
        # is this host slow" separately for the two entry points.
        text = await eng.decode(padded, expect=expected, kind=telemetry.KIND_BATCH)
        if not text and eng.loaded_key != expected:
            result = await eng.ensure_loaded(model_name, language)
            if not result.ok:
                return "", result
            expected = eng.loaded_key
            text = await eng.decode(padded, expect=expected, kind=telemetry.KIND_BATCH)
            if not text and eng.loaded_key != expected:
                # The retry was refused as well: a second concurrent swap landed
                # before this decode took the lock. That is a refusal, not
                # silence, and this recording is audible, so it is reported as a
                # failed decode. Answering ``("", ok)`` would tell the caller the
                # recogniser heard nothing and the spoken audio would be dropped.
                logger.warning("Batch transcript decode refused twice by concurrent model swaps")
                return "", engine_mod.Availability(
                    False,
                    engine_mod.CODE_DECODE_FAILED,
                    "the recogniser model was replaced during the decode",
                )
    except engine_mod.DecodeFailed as exc:
        # Reported through the Availability this function already returns, so the batch
        # caller's existing "unavailable" branch names the real reason instead of
        # reporting a memo it could not hear. Returned rather than raised for the same
        # reason every other failure here is: the caller is a channel handler, and an
        # exception out of a voice memo would take the message with it.
        logger.warning("Batch transcript decode failed: %s", exc.detail)
        return "", engine_mod.Availability(False, exc.code, exc.detail)
    await eng.maybe_evict()
    return filter_hallucinations(text or ""), result


async def prewarm(
    *,
    model_name: str = models.DEFAULT_MODEL,
    language: str = "",
    threads: int | None = None,
    idle_evict_secs: int | None = None,
    timeout_secs: int | None = None,
) -> engine_mod.Availability:
    """Load and warm the recogniser ahead of a user actually speaking.

    *threads* is ``stt.threads``; ``None`` keeps the engine's current setting, so a
    caller without config cannot reset an operator's count.
    *idle_evict_secs* and *timeout_secs* likewise; both must be given to change either.
    """
    return await engine_mod.shared_engine(
        idle_evict_secs=idle_evict_secs, timeout_secs=timeout_secs, threads=threads
    ).prewarm(model_name, language)


async def close() -> None:
    """Release the resident model. Called from the gateway's shutdown path."""
    await engine_mod.shared_engine().close()


# Kept so a caller can await a download without opening a session (the settings
# panel's "get it ready now" action).
async def ensure_model(model_name: str) -> bool:
    # Off the loop: resolving the CUSTOM selection reads and validates `config.json`
    # synchronously (see `models.resolve`), and this is awaited from the dashboard's
    # handler task.
    model = await asyncio.to_thread(models.resolve, model_name)
    return (await models.store().ensure(model)) is not None


__all__ = [
    "DECODE_FAILED_ADVISORY",
    "KIND_ERROR",
    "KIND_FINAL",
    "KIND_PARTIAL",
    "KIND_STATUS",
    "LocalSession",
    "STAGE_DOWNLOADING",
    "STAGE_READY",
    "SttEvent",
    "close",
    "ensure_model",
    "prewarm",
    "transcribe_pcm",
]
