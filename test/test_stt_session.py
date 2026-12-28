"""What a live session emits, and when.

The session only ever talks to the engine's interface, so these tests substitute a
recorded fake for it rather than a fake native model. That makes the assertions
about the session's own rules: the partial cadence, where a phrase is cut, and
that the final is a decode of everything rather than the partials pasted together.
"""

from __future__ import annotations

import asyncio

import numpy as np
import pytest

from kiro_crew.stt import engine as engine_mod
from kiro_crew.stt import models
from kiro_crew.stt import session as session_mod
from kiro_crew.stt import telemetry, vad
from kiro_crew.testing.wait import await_until

SR = vad.SAMPLE_RATE_HZ


def _int16(seconds: float, amplitude: float = 0.3, freq: float = 220.0) -> bytes:
    """Speech-shaped int16 PCM: a syllable envelope over a tone.

    The envelope matters. A flat tone gives the detector no dynamics, so the noise
    floor it seeds from the first frame sits at signal level and nothing ever
    clears the speech margin. Real speech is amplitude-modulated by syllables,
    which is what this reproduces.
    """
    n = int(seconds * SR)
    t = np.arange(n, dtype=np.float32) / SR
    envelope = 0.5 + 0.5 * np.sin(2 * np.pi * 4.0 * t).astype(np.float32)
    wave = (amplitude * envelope * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    return (wave * 32767).astype("<i2").tobytes()


def _room_tone(seconds: float = 0.3, level: float = 0.001) -> bytes:
    """The quiet lead-in every real capture has before the first word.

    Fed first so the detector seeds its noise floor on the room rather than on
    speech, which is what a browser's microphone stream actually delivers.
    """
    n = int(seconds * SR)
    rng = np.random.default_rng(99)
    return ((rng.standard_normal(n) * level).astype(np.float32) * 32767).astype("<i2").tobytes()


def _silence_int16(seconds: float) -> bytes:
    return b"\x00\x00" * int(seconds * SR)


class _FakeEngine:
    """Records every decode so a test can assert what the session asked for."""

    def __init__(self, text: str = "spoken words", available: bool = True) -> None:
        self._text = text
        self._available = available
        self.decodes: list[tuple[int, bool]] = []
        self.evictions = 0
        self.loaded_with: list[tuple[str, str]] = []
        #: What the real engine would report as resident. Sessions snapshot it and
        #: hand it back on every decode, which is how a decode proves it ran on the
        #: model prepared for it rather than one another session swapped in.
        self.loaded_key = engine_mod.LoadedKey("/stub/ggml-base.bin", "en", 4)
        self.expected: list[object] = []
        #: The `kind` each decode was labelled with, in order.
        self.kinds: list[str] = []
        #: Whether each decode asked for a sized encoder window, in order.
        self.sized: list[bool] = []
        #: Set to a `DecodeFailed` to make every decode fail. Assigned per test rather
        #: than fixed at construction because the interesting cases are transitions:
        #: a session that keeps working after a failed partial, and one that recovers.
        self.fail_with: Exception | None = None

    def thread_count(self) -> int:
        """The count the real engine would key its next load with."""
        return engine_mod.thread_count()

    async def ensure_loaded(self, model_name: str, language: str):
        self.loaded_with.append((model_name, language))
        if self._available:
            return engine_mod.Availability(True)
        return engine_mod.Availability(False, engine_mod.CODE_EXTRA_MISSING, "no recogniser")

    async def decode(
        self,
        pcm,
        *,
        superseding: bool = False,
        expect=None,
        abort_if=None,
        kind: str = telemetry.KIND_FINAL,
        sized_window: bool = False,
    ) -> str:
        self.decodes.append((len(pcm), superseding))
        self.expected.append(expect)
        # Recorded so a test can assert WHICH path spent inference. The kind decides
        # what the partial budget reads back and what a diagnostic attributes cost
        # to, so a decode mislabelled as cosmetic would silently be budgeted.
        self.kinds.append(kind)
        self.sized.append(sized_window)
        if self.fail_with is not None:
            raise self.fail_with
        return self._text

    async def maybe_evict(self) -> bool:
        self.evictions += 1
        return False


@pytest.fixture
def fake(monkeypatch, tmp_path):
    """A session wired to a fake engine, with the configured model present on disk."""
    monkeypatch.setattr(models, "models_dir", lambda: tmp_path)
    model = models.resolve(models.DEFAULT_MODEL)
    with (tmp_path / model.filename).open("wb") as weights:
        weights.truncate(model.size_bytes)
    eng = _FakeEngine()
    monkeypatch.setattr(engine_mod, "shared_engine", lambda **_kw: eng)
    return eng


def _session(**kw) -> session_mod.LocalSession:
    kw.setdefault("language", "en")
    kw.setdefault("silence_ms", 400)
    kw.setdefault("partial_interval_ms", 0)
    return session_mod.LocalSession(**kw)


class _Clock:
    """A monotonic clock that advances only when audio is delivered.

    The partial cadence is a wall-clock rule, so a loop that feeds a whole second
    of audio in under a millisecond cannot observe it, and real sleeps would make
    the assertion depend on host load. Advancing the clock by exactly the duration
    of each chunk makes the cadence observable and the result identical every run.
    """

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def _feed(session, data: bytes, chunk_ms: int = 100, clock=None) -> list:
    """Stream *data* the way a socket delivers it, and collect every event.

    Chunk size matters. A browser sends short frames, so a commit and a partial
    interleave across calls; handing a whole second to one ``feed`` lets a phrase
    commit short-circuit the partial that would otherwise follow it.
    """
    step = int(SR * chunk_ms / 1000) * 2
    events: list = []
    for i in range(0, len(data), step):
        if clock is not None:
            clock.now += chunk_ms / 1000.0
        events.extend(await session.feed(data[i : i + step]))
        if session.ended:
            break
    return events


async def _started(**kw) -> session_mod.LocalSession:
    """A prepared session that has already heard its room-tone lead-in."""
    session = _session(**kw)
    await session.prepare()
    await session.feed(_room_tone())
    return session


# ── prepare ──


@pytest.mark.asyncio
async def test_prepare_is_silent_when_everything_is_ready(fake):
    assert await _session().prepare() == []


@pytest.mark.asyncio
async def test_a_first_run_download_is_reported_before_prepare_blocks_on_it(monkeypatch, tmp_path):
    """A silent multi-hundred-megabyte transfer is indistinguishable from a hang.

    prepare() cannot announce it, because prepare() returns only once the transfer
    is done. pending_download() is what a transport asks first.
    """
    monkeypatch.setattr(models, "models_dir", lambda: tmp_path)
    eng = _FakeEngine()
    monkeypatch.setattr(engine_mod, "shared_engine", lambda **_kw: eng)
    session = _session()
    pending = session.pending_download()
    assert pending is not None
    assert pending.size_bytes == models.resolve(models.DEFAULT_MODEL).size_bytes
    assert await session.prepare() == [], "prepare reports errors only"


@pytest.mark.asyncio
async def test_nothing_is_pending_once_the_model_is_on_disk(fake):
    assert _session().pending_download() is None


@pytest.mark.asyncio
async def test_a_present_but_unresident_model_reports_a_pending_load(fake):
    """The load prepare() will block on, so a transport can announce it.

    The `fake` fixture puts the model on disk but leaves the engine resident for a
    DIFFERENT key (the stub `/stub/ggml-base.bin`), which is exactly the first-session
    state: weights present, nothing loaded for them yet. That load is silent, so the
    transport has to know it is coming.
    """
    assert _session().pending_download() is None
    assert _session().pending_load() is True


@pytest.mark.asyncio
async def test_no_pending_load_once_the_model_is_resident(monkeypatch, tmp_path):
    """A resident model loads nothing, so nothing needs announcing.

    ``pending_load`` compares the engine's resident key against the one this session
    would build; when they match, prepare() returns without loading and the transport
    skips the ``preparing`` frame.
    """
    monkeypatch.setattr(models, "models_dir", lambda: tmp_path)
    model = models.resolve(models.DEFAULT_MODEL)
    with (tmp_path / model.filename).open("wb") as weights:
        weights.truncate(model.size_bytes)
    eng = _FakeEngine()
    # Make the engine resident for exactly the key this session builds.
    eng.loaded_key = engine_mod.LoadedKey(
        str(models.model_path(model)), "en", engine_mod.thread_count()
    )
    monkeypatch.setattr(engine_mod, "shared_engine", lambda **_kw: eng)
    assert _session().pending_load() is False


@pytest.mark.asyncio
async def test_no_pending_load_when_the_model_is_absent(monkeypatch, tmp_path):
    """An absent model is a pending DOWNLOAD, not a pending load.

    The two are distinct: the download path already announces itself, and the load
    only happens after the weights are on disk. Reporting a load while the file is
    missing would send a ``preparing`` frame the download refusal immediately
    contradicts.
    """
    monkeypatch.setattr(models, "models_dir", lambda: tmp_path)
    monkeypatch.setattr(engine_mod, "shared_engine", lambda **_kw: _FakeEngine())
    session = _session()
    assert session.pending_download() is not None
    assert session.pending_load() is False


@pytest.mark.asyncio
async def test_prepare_surfaces_an_unavailable_recogniser_with_its_code(monkeypatch, tmp_path):
    monkeypatch.setattr(models, "models_dir", lambda: tmp_path)
    model = models.resolve(models.DEFAULT_MODEL)
    with (tmp_path / model.filename).open("wb") as weights:
        weights.truncate(model.size_bytes)
    monkeypatch.setattr(engine_mod, "shared_engine", lambda **_kw: _FakeEngine(available=False))
    events = await _session().prepare()
    assert [e.kind for e in events] == [session_mod.KIND_ERROR]
    assert events[0].code == engine_mod.CODE_EXTRA_MISSING


@pytest.mark.asyncio
async def test_the_configured_model_and_language_reach_the_engine(fake):
    await _session(model_name="small", language="fr").prepare()
    assert fake.loaded_with == [("small", "fr")]


# ── partials ──


@pytest.mark.asyncio
async def test_a_partial_is_emitted_once_there_is_audible_speech(fake):
    """A short phrase is padded to the recogniser's minimum, not withheld."""
    session = await _started()
    events = await _feed(session, _int16(0.6))
    partials = [e for e in events if e.kind == session_mod.KIND_PARTIAL]
    assert partials and partials[-1].text == "spoken words"


@pytest.mark.asyncio
async def test_room_tone_alone_produces_no_partial(fake):
    """Nothing was said, so there is nothing to show and nothing to decode."""
    session = await _started()
    assert await _feed(session, _room_tone(1.5)) == []
    assert fake.decodes == []


@pytest.mark.asyncio
async def test_partials_are_abortable_and_the_final_is_not(fake):
    session = await _started()
    await _feed(session, _int16(1.5))
    await session.finish()
    assert any(superseding for _, superseding in fake.decodes), "no abortable partial ran"
    assert fake.decodes[-1][1] is False, "the final must never be aborted"


@pytest.mark.asyncio
async def test_only_display_decodes_ask_for_a_sized_window(fake, monkeypatch):
    """A partial and a phrase commit are previews; the final is the text kept.

    A sized encoder window can change punctuation or an unsettled word, so only a
    decode whose text the final replaces may ask for one.
    """
    monkeypatch.setattr(session_mod, "MIN_COMMIT_SECS", 0.2)
    session = await _started()
    await _feed(session, _int16(1.0) + _silence_int16(0.2) + _int16(0.5))
    await session.finish()
    by_kind = list(zip(fake.kinds, fake.sized))
    assert (telemetry.KIND_PARTIAL, True) in by_kind
    assert (telemetry.KIND_PHRASE_COMMIT, True) in by_kind
    assert by_kind[-1] == (telemetry.KIND_FINAL, False)
    assert all(not sized for kind, sized in by_kind if kind == telemetry.KIND_FINAL)


@pytest.mark.asyncio
async def test_the_partial_cadence_bounds_how_often_a_decode_runs(fake, monkeypatch):
    """Every audio frame must not cost a decode."""
    clock = _Clock()
    monkeypatch.setattr(session_mod.time, "monotonic", clock)

    eager = await _started(partial_interval_ms=0)
    await _feed(eager, _int16(2.5), clock=clock)
    eager_interim = sum(1 for _, superseding in fake.decodes if superseding)

    fake.decodes.clear()
    throttled = await _started(partial_interval_ms=60_000)
    await _feed(throttled, _int16(2.5), clock=clock)
    throttled_interim = sum(1 for _, superseding in fake.decodes if superseding)

    # The cadence bounds how often an interim decode REPEATS, not whether the first
    # one runs: the first partial fires as soon as there is speech, because making
    # the user wait out the interval to see any text at all would defeat the point.
    # A phrase commit is an event rather than a tick, so it reports whatever it
    # settled regardless of how long ago the last partial was.
    assert eager_interim > throttled_interim
    assert throttled_interim == 1, "only the immediate first partial should get through"


@pytest.mark.asyncio
async def test_a_failed_final_decode_becomes_an_error_event_not_an_empty_final(fake):
    """The transport DROPS an empty final, so returning one loses the utterance.

    This is the whole failure: whisper.cpp reported a failed encode, the engine
    answered "", the session called that silence, the empty final was dropped, and the
    dictation the user had just finished speaking vanished with nothing on screen.
    """
    session = await _started()
    fake.fail_with = engine_mod.DecodeFailed("whisper.cpp decode returned -6")
    await session.feed(_int16(1.5))
    event = await session.finish()
    assert event.kind == session_mod.KIND_ERROR
    assert event.code == engine_mod.CODE_DECODE_FAILED
    assert event.text, "an error event with no advisory text is untranslatable and blank"


@pytest.mark.asyncio
async def test_a_failed_partial_decode_keeps_the_session_alive(fake):
    """One bad partial must not end a session the speaker is still talking into.

    A partial is cosmetic and the next one is moments away, so the trade runs the
    other way from the final's: skip it, log it, keep listening. Ending the session
    here would stop transcribing mid-sentence over a decode nobody would have kept.
    """
    session = await _started()
    fake.fail_with = engine_mod.DecodeFailed("whisper.cpp decode returned -6")
    events = await _feed(session, _int16(1.5))
    assert fake.decodes, "no partial decode was attempted, so nothing was skipped"
    assert events == [], "a failed partial was surfaced instead of skipped"
    assert not session.ended

    # And the session still delivers once decoding recovers.
    fake.fail_with = None
    final = await session.finish()
    assert final.kind == session_mod.KIND_FINAL
    assert final.text == "spoken words"


@pytest.mark.asyncio
async def test_a_failed_phrase_commit_loses_no_text_from_the_final(fake, monkeypatch):
    """Committed text is display-only, so a failed commit is skipped, not surfaced.

    The phrase audio stays in the full buffer either way, so the final still decodes
    everything that was said.
    """
    monkeypatch.setattr(session_mod, "MIN_COMMIT_SECS", 0.2)
    session = await _started()
    fake.fail_with = engine_mod.DecodeFailed("whisper.cpp decode returned -6")
    await _feed(session, _int16(1.0) + _silence_int16(0.2) + _int16(0.5))
    assert fake.decodes, "no commit decode was attempted, so nothing was skipped"
    assert not session.ended
    fake.fail_with = None
    final = await session.finish()
    assert final.kind == session_mod.KIND_FINAL
    assert final.text == "spoken words"
    # The whole utterance, not just the phrase that survived: the commit's audio was
    # never removed from the full buffer.
    assert fake.decodes[-1][0] >= int(1.5 * SR)


@pytest.mark.asyncio
async def test_the_batch_path_reports_a_failed_decode_as_unavailable(fake):
    """`transcribe_pcm` answers an Availability, and its caller already reads it.

    Raising out of it would take a Slack voice memo's whole message with it, while
    returning ("", ok) would report a memo the recogniser could not hear.
    """
    fake.fail_with = engine_mod.DecodeFailed("whisper.cpp decode returned -6")
    text, result = await session_mod.transcribe_pcm(engine_mod.pcm_from_int16(_int16(1.0)))
    assert text == ""
    assert not result.ok
    assert result.code == engine_mod.CODE_DECODE_FAILED


@pytest.mark.asyncio
async def test_an_empty_decode_does_not_blank_the_textbox(fake, monkeypatch):
    """An empty partial means superseded, not silence."""
    session = await _started()
    monkeypatch.setattr(fake, "_text", "")
    assert await _feed(session, _int16(1.5)) == []


@pytest.mark.asyncio
async def test_committed_text_prefixes_later_partials(fake, monkeypatch):
    """Text already recognised must not vanish when a phrase is cut."""
    clock = _Clock()
    monkeypatch.setattr(session_mod.time, "monotonic", clock)
    session = await _started(partial_interval_ms=0, silence_ms=900)
    # Speech, then a gap long enough to commit the phrase but short of the endpoint.
    await _feed(session, _int16(1.5), clock=clock)
    await _feed(session, _silence_int16(0.3), clock=clock)
    assert session._committed, "a phrase boundary must commit its text"
    committed = session._committed
    events = await _feed(session, _int16(1.5), clock=clock)
    partials = [e for e in events if e.kind == session_mod.KIND_PARTIAL]
    assert partials, "speech after a commit must still produce partials"
    assert partials[-1].text.startswith(committed), "committed text must never be lost"
    assert len(partials[-1].text) > len(committed)
    assert all(event.audio_end_sample == 0 for event in events)
    final = await session.finish()
    assert final.audio_end_sample == int(3.6 * SR), "phrase commits must not advance final ack"


# ── endpointing ──


@pytest.mark.asyncio
async def test_the_detector_ending_the_utterance_produces_the_final(fake):
    session = await _started(silence_ms=300)
    await _feed(session, _int16(1.5))
    events = await _feed(session, _silence_int16(0.8))
    assert events[-1].kind == session_mod.KIND_FINAL
    assert [e.kind for e in events].count(session_mod.KIND_FINAL) == 1


@pytest.mark.asyncio
async def test_the_final_decodes_everything_heard_not_the_last_phrase(fake):
    """Partials are approximate; the final gets the whole utterance's context."""
    session = _session(silence_ms=300, partial_interval_ms=60_000)
    await session.prepare()
    lead = _room_tone()
    total = len(lead) // 2
    await session.feed(lead)
    for _ in range(3):
        chunk = _int16(1.0)
        total += len(chunk) // 2
        await session.feed(chunk)
    await session.finish()
    final_samples = fake.decodes[-1][0]
    assert final_samples == total


@pytest.mark.asyncio
async def test_feeding_after_the_session_ends_is_ignored(fake):
    """Terminal means terminal -- but only `finish()` is terminal."""
    session = await _started(silence_ms=300)
    await _feed(session, _int16(1.5))
    await session.finish()
    assert session.ended
    assert await session.feed(_int16(1.0)) == []


@pytest.mark.asyncio
async def test_the_detector_finalising_an_utterance_does_not_end_the_session(fake):
    """A pause finalises one utterance; the session keeps listening.

    Ending it here broke the continuous consumer outright: the socket closed on the
    speaker's first pause, `useMeetingTranscription` reported "disconnected" and ran
    its cleanup, and because its session binding keys only on `status` nothing
    restarted it -- transcription stayed dead for the rest of the meeting while the
    UI still showed Live. Both clients accumulate finals rather than treating the
    first as the end.
    """
    session = await _started(silence_ms=300)
    await _feed(session, _int16(1.5))
    first = await _feed(session, _silence_int16(0.8))
    assert [e.kind for e in first].count(session_mod.KIND_FINAL) == 1
    assert not session.ended, "the detector must not end the session"

    # A second utterance on the SAME session must transcribe too.
    await _feed(session, _int16(1.5))
    second = await _feed(session, _silence_int16(0.8))
    assert [e.kind for e in second].count(session_mod.KIND_FINAL) == 1
    assert not session.ended


@pytest.mark.asyncio
async def test_the_chunk_that_ends_an_utterance_is_split_not_filed_whole(fake):
    """Speech resumed inside the ENDPOINT chunk belongs to the next utterance.

    A caller's chunk is much longer than a detector frame -- 100 ms here against 20 ms
    -- so the chunk that trips the endpoint can also carry the start of the next
    utterance. Filing it whole attributed that audio to the utterance that just closed,
    where it sits behind a hangover of silence and contributes nothing, and clipped the
    onset off the word it belongs to.

    Asserted as CONSERVATION rather than against a predicted split point: every sample
    fed is accounted for exactly once, and the tail is non-empty. A sample count that
    depends on which frame the hangover expires in would be pinning the detector's
    arithmetic instead of the session's rule.
    """
    session = await _started(silence_ms=300)
    speech = _int16(1.5)
    await _feed(session, speech)

    # One chunk: enough silence to expire the hangover, then speech again. Fed in a
    # single `feed` call, which is the case the split exists for.
    ending = _silence_int16(0.5) + _int16(0.4)
    fed_samples = (len(speech) + len(ending)) // 2 + len(_room_tone()) // 2
    events = await session.feed(ending)

    assert [e.kind for e in events].count(session_mod.KIND_FINAL) == 1, "no final was emitted"
    carried = session._buffers.total_samples
    assert carried > 0, "the resumed speech was filed under the utterance that just ended"

    # The final is the last decode: `_decode_utterance` runs on the whole buffer, and
    # nothing decodes the carried tail. Committed phrases also decode non-superseding,
    # so filtering on that flag would not isolate it.
    final_samples, superseding = fake.decodes[-1]
    assert not superseding, "the final must not be a superseding partial"
    assert final_samples + carried == fed_samples, (
        f"audio was lost or duplicated: decoded {final_samples} + carried {carried} "
        f"!= {fed_samples} fed"
    )


@pytest.mark.asyncio
async def test_a_later_utterance_does_not_carry_the_previous_one_forward(fake):
    """Re-arming has to reset the audio and the committed text, not just the state.

    Otherwise utterance two decodes with utterance one's audio in front of it and
    its text prefixed to the result.
    """
    session = await _started(silence_ms=300)
    await _feed(session, _int16(1.5))
    await _feed(session, _silence_int16(0.8))
    assert not session.has_pending_audio, "the finalised utterance's audio must be dropped"
    assert session._committed == ""
    await _feed(session, _int16(0.5))
    assert session.has_pending_audio


@pytest.mark.asyncio
async def test_pending_audio_is_what_teardown_asks_about(fake):
    """ "A final was sent" and "there is audio to finalise" are different questions.

    Over a multi-utterance session both are true at once, and a teardown that reads
    the first discards whatever was said after the last detected pause.
    """
    session = _session(silence_ms=300)
    await session.prepare()
    assert not session.has_pending_audio, "nothing has been heard yet"
    await _feed(session, _room_tone())
    await _feed(session, _int16(1.5))
    await _feed(session, _silence_int16(0.8))  # utterance 1 finalised
    await _feed(session, _int16(1.0))  # utterance 2 still open
    assert session.has_pending_audio, "the trailing utterance would have been dropped"
    tail = await session.finish()
    assert tail.kind == session_mod.KIND_FINAL
    assert session.ended


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("after_a_final", "tail", "decoded", "final"),
    [
        (True, _room_tone(0.1), "you", ""),
        (True, _room_tone(0.1), "Thank you.", ""),
        (True, _room_tone(0.1), "spoken words", "spoken words"),
        (True, _room_tone(2.0), "spoken words", ""),
        (True, _silence_int16(0.5) + _int16(0.1) + _silence_int16(0.5), "No.", "No."),
        (True, _int16(0.3), "Thank you.", "Thank you."),
        (False, _room_tone(0.5), "Thank you.", "Thank you."),
    ],
    ids=[
        "short-room-tone-you",
        "short-room-tone-thank-you",
        "short-room-tone-other-text",
        "long-room-tone-other-text",
        "gated-short-word",
        "spoken-thank-you",
        "short-first-utterance-thank-you",
    ],
)
async def test_a_trailing_room_tone_final_drops_only_a_lone_filler(
    fake, after_a_final, tail, decoded, final
):
    """Room tone after a finalised utterance does not end the dictation with "you".

    A tail under a second is too short to judge on its audio, so it is decoded, and
    whisper turns it into a lone filler, which is dropped. A longer tail with nothing
    above its quiet floor is not decoded at all. Other text from a short tail, a
    word after a noise-gated pause, a filler the detector heard spoken, and a short
    first utterance are kept.
    """
    fake._text = decoded
    session = await _started(silence_ms=300)
    if after_a_final:
        await _feed(session, _int16(1.5))
        paused = await _feed(session, _room_tone(0.8))
        assert [e.kind for e in paused].count(session_mod.KIND_FINAL) == 1
    await session.feed(tail, allow_partial=False)
    event = await session.finish()
    assert event.kind == session_mod.KIND_FINAL
    assert event.text == final


@pytest.mark.asyncio
async def test_the_audio_ceiling_finalises_the_session(fake, monkeypatch):
    """A client that streams forever must still terminate."""
    monkeypatch.setattr(session_mod, "MAX_SESSION_SECS", 1)
    session = await _started()
    events = await session.feed(_int16(1.5))
    assert [e.kind for e in events] == [session_mod.KIND_FINAL]
    assert session.ended
    assert events[0].audio_end_sample == len(_room_tone()) // 2


# ── silence and cancellation ──


@pytest.mark.asyncio
async def test_a_silent_recording_is_not_decoded_at_all(fake):
    """A muted or unplugged device delivers zeros, which must not be decoded."""
    session = _session()
    await session.prepare()
    await _feed(session, _silence_int16(2.0))
    event = await session.finish()
    assert event.kind == session_mod.KIND_FINAL
    assert event.text == ""
    assert event.audio_end_sample == 2 * SR
    assert fake.decodes == []


#: RMS of a steady -45 dBFS background, such as a fan near the microphone.
NOISY_ROOM = 10 ** (-45 / 20)


def _quiet_word_in_a_room(
    seconds: float, room: float = NOISY_ROOM, total: float = 3.0, rise_db: float = 9.0
) -> bytes:
    """Steady room tone with one word a third of the way in that peaks *rise_db* above it."""
    pcm = np.frombuffer(_room_tone(total, level=room), dtype="<i2").astype(np.float32)
    n = int(seconds * SR)
    t = np.arange(n, dtype=np.float32) / SR
    # The tone's power adds to the room's, so this makes the sum *rise_db* above it.
    amplitude = room * np.sqrt(2 * (10 ** (rise_db / 10) - 1))
    word = amplitude * np.sin(np.pi * np.arange(n) / n) * np.sin(2 * np.pi * 200.0 * t)
    start = pcm.size // 3
    pcm[start : start + n] += (word * 32767).astype(np.float32)
    return pcm.astype("<i2").tobytes()


def _louder_start(seconds: float, rise_db: float = 9.0, total: float = 12.0) -> bytes:
    """Room tone whose first *seconds* are *rise_db* louder, as before a browser's
    noise suppression settles, or as a word spoken right at the start."""
    pcm = np.frombuffer(_room_tone(total), dtype="<i2").astype(np.float32)
    pcm[: int(seconds * SR)] *= 10 ** (rise_db / 20)
    return pcm.astype("<i2").tobytes()


def _word_with_a_quieter_end() -> bytes:
    """A 0.4 s word at the very start: 0.2 s at 9 dB above the room, then 0.2 s at 4 dB."""
    pcm = np.frombuffer(_louder_start(0.2, total=3.0), dtype="<i2").astype(np.float32)
    pcm[int(0.2 * SR) : int(0.4 * SR)] *= 10 ** (4.0 / 20)
    return pcm.astype("<i2").tobytes()


def _click() -> bytes:
    """One 20 ms frame of a key click or a desk bump, far above room tone."""
    rng = np.random.default_rng(5)
    burst = rng.standard_normal(vad.FRAME_SAMPLES) * 0.3
    return (np.clip(burst, -1.0, 1.0).astype(np.float32) * 32767).astype("<i2").tobytes()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "recording",
    [
        _room_tone(12.0),
        _silence_int16(0.3) + _room_tone(12.0),
        _silence_int16(2.0) + _room_tone(10.0),
        _silence_int16(2.0) + _room_tone(10.0, level=10 ** (-55 / 20)),
        _silence_int16(1.0) + _room_tone(0.8),
        _room_tone(6.0) + _click() + _room_tone(6.0),
        _room_tone(12.0, level=NOISY_ROOM),
        _louder_start(0.1),
        _louder_start(0.18),
        _louder_start(0.18, rise_db=20.0),
    ],
    ids=[
        "room-tone",
        "warm-up-zeros-then-room-tone",
        "long-warm-up-zeros-then-room-tone",
        "long-warm-up-zeros-then-louder-room-tone",
        "warm-up-zeros-then-under-a-second-of-room-tone",
        "room-tone-with-a-click",
        "noisy-room",
        "short-louder-start",
        "longer-louder-start",
        "much-louder-start",
    ],
)
async def test_a_recording_with_nothing_said_is_not_decoded(fake, recording):
    """Pressing the mic and saying nothing leaves the message box empty.

    Quiet-room noise near -60 dBFS clears the digital-silence floor, and whisper fed
    seconds of it invents a sentence no text filter can tell from dictation. So a
    first utterance the detector heard no speech in, with nothing above the
    recording's own quiet floor, is not decoded.
    """
    fake._text = "1.5gm of flour 2.5gm of salt 1.5gm of sugar"
    session = _session()
    await session.prepare()
    assert await _feed(session, recording) == []
    event = await session.finish()
    assert event.kind == session_mod.KIND_FINAL
    assert event.text == ""
    assert event.audio_end_sample == len(recording) // 2
    assert fake.decodes == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "around",
    [_silence_int16(0.5), _room_tone(0.5)],
    ids=["noise-gated", "room-tone"],
)
async def test_a_word_too_short_for_the_detector_is_still_decoded(fake, around):
    """Five frames of speech do not latch the detector, and are still speech."""
    session = _session()
    await session.prepare()
    await _feed(session, around + around + _int16(0.1) + around)
    assert not session._endpointer.speech_frames_seen, "the detector must have missed it"
    event = await session.finish()
    assert event.text == "spoken words"
    assert fake.kinds == [telemetry.KIND_FINAL]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "recording",
    [
        _quiet_word_in_a_room(0.15),
        _quiet_word_in_a_room(0.4),
        _silence_int16(2.0) + _quiet_word_in_a_room(0.4, room=10 ** (-68 / 20)),
        _silence_int16(1.0) + _quiet_word_in_a_room(0.2, room=10 ** (-68 / 20), total=0.8),
        _quiet_word_in_a_room(0.2, room=10 ** (-80 / 20), rise_db=15.0),
        _louder_start(0.4),
        _louder_start(0.4, rise_db=20.0),
        _word_with_a_quieter_end(),
        _room_tone(0.2, level=NOISY_ROOM)
        + _room_tone(0.2, level=10 ** (-64 / 20))
        + _silence_int16(2.0),
    ],
    ids=[
        "short-word",
        "longer-word",
        "after-long-warm-up-zeros",
        "under-a-second-after-warm-up-zeros",
        "low-gain-microphone",
        "quiet-word-at-the-very-start",
        "loud-word-at-the-very-start",
        "word-at-the-very-start-with-a-quieter-end",
        "word-with-a-quieter-end-before-noise-gated-zeros",
    ],
)
async def test_a_quiet_word_below_the_detector_margin_is_still_decoded(fake, recording):
    """A rise the detector never latches on is still a word, and must not be dropped."""
    session = _session()
    await session.prepare()
    await _feed(session, recording)
    assert not session._endpointer.speech_frames_seen, "the detector must have missed it"
    event = await session.finish()
    assert event.text == "spoken words"
    assert fake.kinds == [telemetry.KIND_FINAL]


@pytest.mark.asyncio
async def test_a_short_word_that_opens_a_later_utterance_is_still_decoded(fake):
    """Only the start of the capture is unsettled, not the start of each utterance."""
    session = await _started(silence_ms=300)
    ended = await session.feed(_int16(1.5) + _silence_int16(0.8), allow_partial=False)
    assert [e.kind for e in ended] == [session_mod.KIND_FINAL]
    # The silence that is left over begins the next utterance: end that one too, so
    # the word is the very first audio of the utterance under test.
    await session._finalise_utterance()
    fake.kinds.clear()
    await _feed(session, _louder_start(0.18, total=3.0))
    assert not session._endpointer.speech_frames_seen, "the detector must have missed it"
    event = await session.finish()
    assert event.text == "spoken words"
    assert fake.kinds == [telemetry.KIND_FINAL]


@pytest.mark.asyncio
async def test_cancel_yields_an_empty_final_and_no_decode(fake):
    session = await _started()
    await session.feed(_int16(1.2))
    before = len(fake.decodes)
    session.cancel()
    event = await session.finish()
    assert event.text == ""
    assert len(fake.decodes) == before, "an abandoned session must not decode"


@pytest.mark.asyncio
async def test_a_cancelled_session_stops_consuming_audio(fake):
    session = await _started()
    session.cancel()
    assert await session.feed(_int16(1.5)) == []


# ── short utterances ──


@pytest.mark.asyncio
async def test_a_one_word_utterance_is_padded_rather_than_dropped(fake):
    """The recogniser refuses a buffer under a second; a short command is still real."""
    session = await _started()
    await session.feed(_int16(0.4))
    event = await session.finish()
    assert event.text == "spoken words"
    assert fake.decodes[-1][0] == int(session_mod.MIN_DECODE_SECS * SR)


# ── output hygiene ──


@pytest.mark.asyncio
async def test_the_final_passes_through_the_hallucination_filter(fake, monkeypatch):
    monkeypatch.setattr(fake, "_text", "Subtitles by the Amara.org community")
    session = await _started()
    await session.feed(_int16(1.2))
    assert (await session.finish()).text == ""


@pytest.mark.asyncio
async def test_a_partial_is_not_filtered(fake, monkeypatch):
    """A partial is a prefix of speech in progress, so collapsing it would be wrong."""
    monkeypatch.setattr(fake, "_text", "No. No. No. No. No. No.")
    session = await _started()
    events = await _feed(session, _int16(1.5))
    partials = [e for e in events if e.kind == session_mod.KIND_PARTIAL]
    assert partials and partials[0].text.endswith("No. No. No. No. No. No.")


@pytest.mark.asyncio
async def test_every_decode_names_the_model_it_was_prepared_for(fake):
    """The engine is a process singleton, so a decode has to say what it expects.

    Without it, a second session whose configuration names a different model or
    language replaces the resident context and this session's next decode returns
    text from the wrong weights with nothing to show it happened.
    """
    session = await _started()
    await _feed(session, _int16(1.5))
    await session.finish()
    assert fake.expected, "nothing was decoded"
    assert all(e == fake.loaded_key for e in fake.expected)


@pytest.mark.asyncio
async def test_the_engine_is_offered_for_eviction_after_a_final(fake):
    """A 148MB resident model must not survive an idle gateway."""
    session = await _started()
    await session.feed(_int16(1.2))
    await session.finish()
    assert fake.evictions == 1


# ── batch path ──


@pytest.mark.asyncio
async def test_the_batch_path_shares_the_resident_model(fake):
    text, availability = await session_mod.transcribe_pcm(
        engine_mod.pcm_from_int16(_int16(1.0)), model_name="base", language="en"
    )
    assert availability.ok
    assert text == "spoken words"
    assert fake.decodes == [(SR, False)]


@pytest.mark.asyncio
async def test_the_batch_path_reports_an_unavailable_engine(monkeypatch, tmp_path):
    monkeypatch.setattr(models, "models_dir", lambda: tmp_path)
    monkeypatch.setattr(engine_mod, "shared_engine", lambda **_kw: _FakeEngine(available=False))
    text, availability = await session_mod.transcribe_pcm(engine_mod.pcm_from_int16(_int16(1.0)))
    assert text == ""
    assert availability.code == engine_mod.CODE_EXTRA_MISSING


@pytest.mark.asyncio
async def test_the_batch_path_filters_hallucinations(fake, monkeypatch):
    monkeypatch.setattr(fake, "_text", "Subtitles by the Amara.org community")
    text, _ = await session_mod.transcribe_pcm(engine_mod.pcm_from_int16(_int16(1.0)))
    assert text == ""


@pytest.mark.asyncio
async def test_a_refused_decode_is_reprepared_rather_than_reported_as_silence(fake):
    """A model swapped by a concurrent session must not silently eat an utterance.

    The engine refuses a decode whose resident model is not the one the session
    prepared for, and that refusal returns "" -- indistinguishable here from silence.
    The transport drops an empty final, so the utterance the user just spoke left no
    trace at all. Changing `stt.model` mid-meeting is enough to cause it.

    The counters are armed AFTER the audio has been fed, so they see only the
    final-decode path and not the commit decodes a live phrase also makes.
    """
    session = await _started(silence_ms=300)
    await _feed(session, _int16(1.5))

    calls: list[str] = []
    real_decode = session._engine.decode
    real_ensure = session._engine.ensure_loaded

    async def _refuse_once(pcm, **kw):
        calls.append("decode")
        if calls.count("decode") == 1:
            fake.loaded_key = engine_mod.LoadedKey("/stub/swapped.bin", "fr", 4)
            return ""  # the key check refused
        return await real_decode(pcm, **kw)

    async def _ensure(model_name, language):
        calls.append("ensure")
        return await real_ensure(model_name, language)

    session._engine.decode = _refuse_once  # type: ignore[method-assign]
    session._engine.ensure_loaded = _ensure  # type: ignore[method-assign]
    try:
        final = await session.finish()
    finally:
        session._engine.decode = real_decode  # type: ignore[method-assign]
        session._engine.ensure_loaded = real_ensure  # type: ignore[method-assign]
    assert calls == ["decode", "ensure", "decode"], calls
    assert final.text, "the utterance was lost instead of being decoded on retry"


@pytest.mark.asyncio
async def test_the_reprepare_retry_is_bounded_to_one_attempt(fake):
    """Bounded on purpose: two sessions with different settings must not starve.

    A genuinely empty transcript also has to be allowed to stay empty.
    """
    session = await _started(silence_ms=300)
    await _feed(session, _int16(1.5))

    decodes = 0
    real_decode = session._engine.decode

    async def _always_refuse(pcm, **kw):
        nonlocal decodes
        decodes += 1
        fake.loaded_key = engine_mod.LoadedKey(f"/stub/swapped-{decodes}.bin", "fr", 4)
        return ""

    session._engine.decode = _always_refuse  # type: ignore[method-assign]
    try:
        final = await session.finish()
    finally:
        session._engine.decode = real_decode  # type: ignore[method-assign]
    assert decodes == 2, f"expected exactly one retry, got {decodes} decodes"
    assert final.text == ""


@pytest.mark.asyncio
async def test_backlogged_audio_skips_partials_but_preserves_the_complete_final(fake):
    session = await _started()
    audio = _int16(2.0)
    step = SR // 5
    for offset in range(0, len(audio), step):
        assert await session.feed(audio[offset : offset + step], allow_partial=False) == []
    assert fake.decodes == [], "queued audio spent inference on obsolete text"
    final = await session.finish()
    assert final.text == "spoken words"
    assert fake.decodes == [((len(audio) + len(_room_tone())) // 2, False)]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["spoken words", ""])
async def test_one_large_frame_finalises_every_utterance_without_losing_audio(fake, text):
    fake._text = text
    session = await _started(silence_ms=300)
    phrase = _int16(1.0) + _silence_int16(0.5)
    audio = phrase + phrase + _int16(0.4)
    events = await session.feed(audio, allow_partial=False)
    assert [event.kind for event in events] == [session_mod.KIND_FINAL] * 2
    assert session.has_pending_audio
    assert [event.audio_end_sample for event in events] == [
        fake.decodes[0][0],
        sum(samples for samples, _ in fake.decodes),
    ]
    assert (
        sum(samples for samples, _ in fake.decodes) + session._buffers.total_samples
        == (len(audio) + len(_room_tone())) // 2
    )
    final = await session.finish()
    assert final.text == text
    assert final.audio_end_sample == (len(audio) + len(_room_tone())) // 2


@pytest.mark.asyncio
async def test_max_duration_finals_acknowledge_only_their_audio(fake, monkeypatch):
    monkeypatch.setattr(
        session_mod, "Endpointer", lambda **kw: vad.Endpointer(max_utterance_ms=1000, **kw)
    )
    session = await _started(silence_ms=5000)
    events = await session.feed(_int16(2.2), allow_partial=False)
    assert [event.audio_end_sample for event in events] == [SR, 2 * SR]
    assert (await session.finish()).audio_end_sample == int(2.5 * SR)


@pytest.mark.asyncio
async def test_only_a_final_the_length_ceiling_forced_is_marked_cut(fake, monkeypatch):
    """The ceiling's final keeps its words and says the speaker may still be
    talking; a final that silence ended does not."""
    monkeypatch.setattr(
        session_mod, "Endpointer", lambda **kw: vad.Endpointer(max_utterance_ms=2000, **kw)
    )
    session = await _started(silence_ms=400)
    # The room tone already heard plus this reaches the two-second ceiling.
    cut = await session.feed(_int16(1.7), allow_partial=False)
    assert [(e.text, e.cut) for e in cut if e.kind == session_mod.KIND_FINAL] == [
        ("spoken words", True)
    ]
    ended = await session.feed(
        _room_tone() + _int16(0.6) + _silence_int16(0.5), allow_partial=False
    )
    assert [(e.text, e.cut) for e in ended if e.kind == session_mod.KIND_FINAL] == [
        ("spoken words", False)
    ]


@pytest.mark.asyncio
async def test_a_syllable_gap_keeps_phrase_context_until_a_sustained_pause(fake):
    session = await _started(silence_ms=900)
    await session.feed(_int16(1.2))
    await session.feed(_silence_int16(0.02))
    assert session._committed == "", "a 20 ms consonant gap cut the phrase"
    await session.feed(_silence_int16(session_mod.PHRASE_SILENCE_MS / 1000))
    assert session._committed == "spoken words"


@pytest.mark.asyncio
async def test_slow_partial_waits_after_completion_before_decoding_again(fake, monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(session_mod.time, "monotonic", clock)
    session = await _started(partial_interval_ms=400, silence_ms=900)
    original_decode = fake.decode

    async def slow_decode(pcm, **kwargs):
        clock.now += 2.0
        return await original_decode(pcm, **kwargs)

    monkeypatch.setattr(fake, "decode", slow_decode)
    await session.feed(_int16(0.6))
    before = list(fake.decodes)
    clock.now += 0.1
    assert await session.feed(_int16(0.1)) == []
    assert fake.decodes == before


@pytest.mark.asyncio
async def test_empty_recognition_is_not_decoded_twice_without_a_model_change(fake):
    session = await _started()
    await session.feed(_int16(1.0), allow_partial=False)
    fake._text = ""
    assert (await session.finish()).text == ""
    assert len(fake.decodes) == 1


@pytest.mark.asyncio
async def test_batch_digital_silence_never_loads_or_decodes_a_model(fake):
    text, availability = await session_mod.transcribe_pcm(np.zeros(SR, dtype=np.float32))
    assert availability.ok and text == ""
    assert fake.loaded_with == []
    assert fake.decodes == []


@pytest.mark.asyncio
async def test_empty_batch_recognition_is_not_decoded_twice(fake):
    fake._text = ""
    text, availability = await session_mod.transcribe_pcm(engine_mod.pcm_from_int16(_int16(1.0)))
    assert availability.ok and text == ""
    assert len(fake.decodes) == 1


@pytest.mark.asyncio
async def test_a_batch_decode_refused_once_is_decoded_on_the_retry(fake):
    """One concurrent swap is covered by the single re-prepare."""
    real_decode = fake.decode
    decodes = 0

    async def _refuse_once(pcm, **kw):
        nonlocal decodes
        decodes += 1
        if decodes == 1:
            fake.loaded_key = engine_mod.LoadedKey("/stub/swapped.bin", "fr", 4)
            return ""  # the key check refused
        return await real_decode(pcm, **kw)

    fake.decode = _refuse_once  # type: ignore[method-assign]
    text, availability = await session_mod.transcribe_pcm(engine_mod.pcm_from_int16(_int16(1.0)))
    assert decodes == 2
    assert availability.ok
    assert text == "spoken words"


@pytest.mark.asyncio
async def test_a_retry_that_decodes_to_silence_is_success_not_a_failure(fake):
    """A retry that decodes with the key unchanged and hears nothing is ``("", ok)``.

    Only a SECOND key change marks the retry's ``""`` as a refusal; an empty
    transcript under the expected key is the recogniser hearing nothing.
    """
    decodes = 0

    async def _refuse_then_silence(pcm, **kw):
        nonlocal decodes
        decodes += 1
        if decodes == 1:
            fake.loaded_key = engine_mod.LoadedKey("/stub/swapped.bin", "fr", 4)
        return ""

    fake.decode = _refuse_then_silence  # type: ignore[method-assign]
    text, availability = await session_mod.transcribe_pcm(engine_mod.pcm_from_int16(_int16(1.0)))
    assert decodes == 2
    assert text == ""
    assert availability.ok


@pytest.mark.asyncio
async def test_a_batch_decode_refused_on_the_retry_too_is_a_failure_not_silence(fake):
    """Audible audio whose retry is also refused must not read as ``("", ok)``.

    ``("", ok)`` is the success-with-nothing-heard answer, which the transcribe
    endpoint turns into a 200 with an empty transcript, so the spoken recording
    would be dropped without any failure being reported.
    """
    decodes = 0

    async def _always_refuse(pcm, **kw):
        nonlocal decodes
        decodes += 1
        fake.loaded_key = engine_mod.LoadedKey(f"/stub/swapped-{decodes}.bin", "fr", 4)
        return ""

    fake.decode = _always_refuse  # type: ignore[method-assign]
    text, availability = await session_mod.transcribe_pcm(engine_mod.pcm_from_int16(_int16(1.0)))
    assert decodes == 2, f"expected exactly one retry, got {decodes} decodes"
    assert text == ""
    assert not availability.ok
    assert availability.code == engine_mod.CODE_DECODE_FAILED


@pytest.mark.asyncio
async def test_an_empty_phrase_commit_keeps_the_session_alive(fake):
    fake._text = ""
    session = await _started(silence_ms=900)
    await session.feed(_int16(1.0))
    assert await session.feed(_silence_int16(0.2)) == []
    assert not session.ended


@pytest.mark.asyncio
async def test_stop_aborts_an_inflight_partial_and_preserves_audio_for_the_final(fake, monkeypatch):
    session = await _started()
    started = asyncio.Event()
    release = asyncio.Event()
    original_decode = fake.decode
    predicates = []

    async def partial_decode(pcm, **kwargs):
        predicates.append(kwargs["abort_if"])
        started.set()
        await await_until(release)
        return "" if kwargs["abort_if"]() else await original_decode(pcm, **kwargs)

    monkeypatch.setattr(fake, "decode", partial_decode)
    task = asyncio.create_task(session.feed(_int16(0.6)))
    try:
        await await_until(started)
        assert not predicates[0]()
        session.stop_partials()
        assert predicates[0](), "stop did not invalidate the active native partial"
        release.set()
        assert await await_until(task) == []
        monkeypatch.setattr(fake, "decode", original_decode)
        assert await session.feed(_int16(0.4)) == []
        assert (await session.finish()).text == "spoken words"
        assert fake.decodes == [(int(1.3 * SR), False)]
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
