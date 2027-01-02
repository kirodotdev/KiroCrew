"""The final's decode starts in the pause that may end the utterance, not after it.

The detector waits out ``stt.silence_ms`` before it calls an utterance over, and the
final was decoded only then. The session now decodes the whole utterance once the speaker
has been quiet for ``EARLY_SILENCE_MS``: when they stay quiet the final has its text already,
and when they go on that decode is taken back. Only for a transport that tells the session what
it has received (``note_speech``), which is how a decode under way learns that they went on.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import numpy as np
import pytest
from test_stt_endpointing import _endpoint_utterance, _LocalEndpointStream
from test_stt_session import (  # noqa: F401 -- `fake` is a fixture
    SR,
    _click,
    _Clock,
    _int16,
    _quiet_word_in_a_room,
    _room_tone,
    _session,
    _silence_int16,
    fake,
)

from kiro_crew.stt import engine as engine_mod
from kiro_crew.stt import session as session_mod
from kiro_crew.stt import telemetry, vad
from kiro_crew.testing.wait import await_until

CHUNK = SR // 10 * 2  # the browser's 100 ms, in bytes


class _Caller:
    """Feeds a session as the transport does: what was received is told before it is fed."""

    def __init__(self, session, *, silence_ms: int) -> None:
        self.session = session
        self.silence_ms = silence_ms
        self.detector = vad.Endpointer(silence_ms=silence_ms)
        self.start = self.received = 0

    def receive(self, raw: bytes) -> None:
        pcm = engine_mod.pcm_from_int16(raw)
        while pcm.size:
            update = self.detector.push(pcm)
            self.received += pcm.size - update.pending.size
            if self.detector.speech_end_sample is not None:
                self.session.note_speech(self.start, self.start + self.detector.speech_end_sample)
            if not update.ended:
                return
            self.detector, self.start = vad.Endpointer(silence_ms=self.silence_ms), self.received
            pcm = update.pending

    async def feed(self, raw: bytes, clock: _Clock | None = None) -> list:
        events = []
        for at in range(0, len(raw), CHUNK):
            if clock is not None:
                clock.now += 0.1
            self.receive(raw[at : at + CHUNK])
            events += await self.session.feed(raw[at : at + CHUNK])
        return events


async def _caller(*, silence_ms: int = 700, room: bytes = _room_tone()) -> _Caller:
    """A session with the end of an utterance as the product has it, in a quiet room."""
    session = _session(silence_ms=silence_ms)
    await session.prepare()
    caller = _Caller(session, silence_ms=silence_ms)
    await caller.feed(room)
    return caller


def _whole(fake) -> list[tuple[int, bool]]:  # noqa: F811
    """The decodes at the full window, as ``(samples, superseding)``: the early ones are
    superseding, the finals are not."""
    return [decode for decode, sized in zip(fake.decodes, fake.sized) if not sized]


@pytest.mark.asyncio
async def test_the_final_uses_the_early_decode(fake):  # noqa: F811
    caller = await _caller()
    spoken = _room_tone() + _int16(1.5)
    await caller.feed(_int16(1.5))
    shown = await caller.feed(_silence_int16(0.5))
    assert shown[-1].kind == session_mod.KIND_PARTIAL
    assert len(_whole(fake)) == 1, "no decode of the whole utterance in the pause"
    samples, superseding = _whole(fake)[0]
    assert superseding, "an early decode must give way to another session's final"
    assert samples >= len(spoken) // 2 + SR * session_mod.EARLY_SILENCE_MS // 1000

    fake._text = "a decode after the pause"
    final = (await caller.feed(_silence_int16(0.3)))[-1]
    assert (final.kind, final.text) == (session_mod.KIND_FINAL, "spoken words")
    assert final.audio_end_sample == len(spoken) // 2 + int(0.7 * SR)
    assert len(_whole(fake)) == 1, "the final was decoded a second time"


@pytest.mark.asyncio
async def test_a_short_pause_has_no_early_decode(fake):  # noqa: F811
    """A soft last syllable lies under the detector's margin, and may still be going on."""
    caller = await _caller()
    await caller.feed(_int16(1.5))
    fake.kinds.clear()
    await caller.feed(_silence_int16(0.3))
    assert fake.kinds == [telemetry.KIND_PHRASE_COMMIT]


@pytest.mark.asyncio
@pytest.mark.parametrize(("loudness", "early"), [(0.3, 1), (0.05, 0)])
async def test_speech_that_is_near_to_the_noise_of_the_room_has_none(
    fake, loudness: float, early: int  # noqa: F811
):
    """More than its last syllable lies under that margin then, and the recogniser needs all
    the sound behind it. The final is decoded as it was without any."""
    room = 0.003
    caller = await _caller(room=_room_tone(level=room))
    # The noise of the room goes on under the speech.
    sounds = (_int16(1.5, amplitude=loudness), _room_tone(1.5, level=room))
    speech, noise = (np.frombuffer(sound, dtype="<i2") for sound in sounds)
    await caller.feed((speech + noise).tobytes() + _room_tone(0.5, level=room))
    assert len(_whole(fake)) == early
    fake._text = "a decode after the pause"
    final = (await caller.feed(_room_tone(0.3, level=room)))[-1]
    assert final.text == ("spoken words" if early else "a decode after the pause")


@pytest.mark.asyncio
async def test_a_command_after_a_long_quiet_has_its_early_decode_too(fake):  # noqa: F811
    """A session that stays open keeps the quiet before a command, and no decode gets it."""
    caller = await _caller()
    await caller.feed(_room_tone(session_mod.MAX_EARLY_DECODE_SECS + 5.0))
    await caller.feed(_int16(1.5) + _silence_int16(0.5))
    ((samples, superseding),) = _whole(fake)
    assert superseding and samples < 3 * SR


@pytest.mark.asyncio
async def test_a_transport_that_tells_nothing_gets_no_early_decode(fake):  # noqa: F811
    """A meeting, or dictation that nobody waits on, keeps its decodes as they were."""
    session = _session()
    await session.prepare()
    for raw in (_room_tone(), _int16(1.5), _silence_int16(0.5)):
        for at in range(0, len(raw), CHUNK):
            await session.feed(raw[at : at + CHUNK])
    assert [superseding for _, superseding in _whole(fake)] == [False]


@pytest.mark.asyncio
async def test_no_decode_over_a_quiet_that_was_heard_already(fake):  # noqa: F811
    """There is nothing new in it, and whisper fed room tone invents words."""
    caller = await _caller(silence_ms=5_000)
    await caller.feed(_int16(1.5))
    fake.kinds.clear()
    await caller.feed(_room_tone(3.0))
    assert fake.kinds == [telemetry.KIND_PHRASE_COMMIT, telemetry.KIND_FINAL]


@pytest.mark.asyncio
async def test_speech_after_the_early_decode_decodes_again(fake, monkeypatch):  # noqa: F811
    clock = _Clock()
    monkeypatch.setattr(session_mod, "time", SimpleNamespace(monotonic=clock))
    caller = await _caller()
    await caller.feed(_int16(0.4))
    fake._text = "turn on"
    await caller.feed(_silence_int16(0.4))
    assert len(_whole(fake)) == 1, "a phrase too short to be committed has no early decode"
    fake._text = "the light"
    live = await caller.feed(_int16(1.5), clock)
    assert live[-1].text == "turn on the light", "the live text goes on from the early one"
    assert fake.decodes[-1][0] == int(1.5 * SR), "live text decoded the first words again"
    fake._text = "turn on the light"
    final = (await caller.feed(_silence_int16(0.8)))[-1]
    assert (final.kind, final.text) == (session_mod.KIND_FINAL, "turn on the light")
    assert _whole(fake)[-1][0] >= int(2.4 * SR), "the final did not hear everything"


@pytest.mark.asyncio
async def test_the_same_length_said_again_gets_its_own_text(fake):  # noqa: F811
    """Two commands can end at the same place of their utterances, sample for sample."""
    caller = await _caller()
    first = (await caller.feed(_int16(1.5) + _silence_int16(0.7)))[-1]
    fake._text = "something else"
    second = await caller.feed(_room_tone() + _int16(1.5) + _silence_int16(0.7))
    finals = [event for event in [first, *second] if event.kind == session_mod.KIND_FINAL]
    assert [event.text for event in finals] == ["spoken words", "something else"]
    assert finals[1].audio_end_sample == 2 * finals[0].audio_end_sample


@pytest.mark.asyncio
async def test_a_word_too_soft_for_the_detector_is_not_left_out(fake):  # noqa: F811
    """It comes after the early decode and moves no speech frame, so it is looked for."""
    caller = await _caller(silence_ms=1_500)
    await caller.feed(_int16(1.5) + _room_tone(0.5))
    fake._text = "spoken words softly"
    final = (await caller.feed(_quiet_word_in_a_room(0.3, room=0.001, total=1.5)))[-1]
    assert (final.kind, final.text) == (session_mod.KIND_FINAL, "spoken words softly")
    assert [superseding for _, superseding in _whole(fake)] == [True, False]


def test_a_soft_word_that_lasts_to_the_end_of_the_pause_is_found():
    """All that the early decode did not hear is that word. By itself it looks like the noise
    of a room, and the quiet before it says what the room is."""
    room = engine_mod.pcm_from_int16(_room_tone(0.5))
    word = engine_mod.pcm_from_int16(_room_tone(0.3, level=0.004))
    assert session_mod._rises(np.concatenate((room, word)), room.size).size
    assert not session_mod._rises(word).size
    # One that the decode did hear is none that was missed, and makes no word of a click.
    assert not session_mod._rises(np.concatenate((word, room)), word.size).size
    loud = engine_mod.pcm_from_int16(_room_tone(0.3, level=0.01))
    click = engine_mod.pcm_from_int16(_click())
    assert not session_mod._rises(np.concatenate((loud, room, click, room)), loud.size).size


@pytest.mark.parametrize("heard", [1, 2, 3])
def test_a_soft_word_of_which_the_decode_heard_only_the_start_is_found(heard):
    """What came after it is less than a word has to be by itself."""
    frame = vad.FRAME_SAMPLES
    room, word = _room_tone(0.4), _room_tone(4 * frame / SR, level=0.004)
    pause = engine_mod.pcm_from_int16(room + word + room)
    began = len(room) // 2 // frame
    rest = session_mod._rises(pause, (began + heard) * frame)
    assert rest.tolist() == [*range(began + heard, began + 4)]


@pytest.mark.asyncio
async def test_an_utterance_longer_than_a_window_is_decoded_as_before(fake):  # noqa: F811
    caller = await _caller()
    await caller.feed(_int16(session_mod.MAX_EARLY_DECODE_SECS) + _silence_int16(0.8))
    assert [superseding for _, superseding in _whole(fake)] == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer", [None, engine_mod.DecodeFailed("whisper.cpp decode returned -6")]
)
async def test_an_early_decode_that_gave_nothing_leaves_the_final_its_own(
    fake, answer  # noqa: F811
):
    """Taken back or failed: one try for the pause, and the final as before."""
    caller = await _caller()
    await caller.feed(_int16(1.5))
    fake.fail_with, fake._text = answer, None
    assert await caller.feed(_silence_int16(0.5)) == []
    fake.fail_with, fake._text = None, "spoken words"
    final = (await caller.feed(_silence_int16(0.3)))[-1]
    assert (final.kind, final.text) == (session_mod.KIND_FINAL, "spoken words")
    assert [superseding for _, superseding in _whole(fake)] == [True, False]


@pytest.mark.asyncio
async def test_a_stop_in_the_quiet_takes_the_early_text(fake):  # noqa: F811
    caller = await _caller(silence_ms=5_000)
    await caller.feed(_int16(1.5) + _silence_int16(0.5))
    fake._text = "a decode after the stop"
    assert (await caller.session.finish()).text == "spoken words"


@pytest.mark.asyncio
async def test_a_sound_without_words_is_not_asked_about_again(fake):  # noqa: F811
    """A cough or a key that the detector takes for speech: asked a second time, whisper now and
    then makes up a word for it, which a page that listens hands-free would send."""
    caller = await _caller()
    await caller.feed(_int16(1.5))
    fake._text = ""
    assert await caller.feed(_silence_int16(0.5)) == []
    fake._text = "you"
    final = (await caller.feed(_silence_int16(0.3)))[-1]
    assert (final.kind, final.text) == (session_mod.KIND_FINAL, "")
    assert [superseding for _, superseding in _whole(fake)] == [True]


@pytest.mark.asyncio
async def test_a_stop_right_after_more_speech_decodes_that_too(fake):  # noqa: F811
    """The stop can come before any quiet, and nothing then rises above the room."""
    caller = await _caller(silence_ms=5_000)
    await caller.feed(_int16(1.5) + _silence_int16(0.5))
    fake._text = "spoken words and more"
    await caller.feed(_click() * 4)
    assert (await caller.session.finish()).text == "spoken words and more"


class _Held:
    """Holds the early decode open and gives the test its abort predicate."""

    def __init__(self, fake, monkeypatch) -> None:  # noqa: F811
        self.under_way = asyncio.Event()
        self.release = asyncio.Event()
        self.taken_back = lambda: False
        decode = fake.decode

        async def held(pcm, **kw):
            if kw.get("superseding") and not kw.get("sized_window"):
                self.taken_back = kw["abort_if"]
                self.under_way.set()
                await await_until(self.release)
                if self.taken_back():
                    return ""
            return await decode(pcm, **kw)

        monkeypatch.setattr(fake, "decode", held)


@pytest.mark.asyncio
async def test_an_early_decode_is_taken_back_only_by_its_own_speaker(
    fake, monkeypatch  # noqa: F811
):
    """More quiet does not take it back, and neither does the next utterance: both can
    arrive while a slow host still decodes. The speaker going on does."""
    held = _Held(fake, monkeypatch)
    caller = await _caller(silence_ms=1_000)
    await caller.feed(_int16(1.5) + _silence_int16(0.1))
    task = asyncio.create_task(caller.feed(_silence_int16(0.3)))
    try:
        await await_until(held.under_way)
        spoken, start = caller.detector.speech_end_sample, caller.start
        caller.receive(_silence_int16(0.1))
        assert not held.taken_back(), "quiet sound took it back"
        later = start + spoken + SR
        caller.session.note_speech(later, later + 2 * spoken)
        assert not held.taken_back(), "the next utterance took it back"
        caller.receive(_int16(0.3))
        assert held.taken_back(), "the speaker went on and it was kept"
        held.release.set()
        assert len(await await_until(task)) == 1, "more than the phrase committed before it"
    finally:
        held.release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_stop_while_the_early_decode_runs_leaves_it_running(
    fake, monkeypatch  # noqa: F811
):
    """The final after the stop needs just that text."""
    held = _Held(fake, monkeypatch)
    caller = await _caller()
    await caller.feed(_int16(1.5) + _silence_int16(0.1))
    task = asyncio.create_task(caller.feed(_silence_int16(0.3)))
    try:
        await await_until(held.under_way)
        caller.session.stop_partials()
        assert not held.taken_back()
        caller.session.cancel()
        assert held.taken_back(), "an abandoned session went on decoding"
    finally:
        held.release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


class _Stream(_LocalEndpointStream):
    """The transport over the real session: the early decode waits for the test."""

    def __init__(self, monkeypatch) -> None:
        super().__init__(monkeypatch)
        self.committed = asyncio.Event()
        self.under_way = asyncio.Event()
        self.release = asyncio.Event()
        self.kept: bool | None = None

    async def decode(self, _pcm, *, superseding=False, abort_if=None, kind="", **_kw):
        if not superseding:
            return "decoded after the pause"
        if kind != telemetry.KIND_FINAL:
            if kind == telemetry.KIND_PHRASE_COMMIT:
                self.committed.set()
            return "live hypothesis"
        self.under_way.set()
        await await_until(self.release)
        self.kept = not abort_if()
        return "decoded in the pause" if self.kept else None


@pytest.mark.asyncio
@pytest.mark.parametrize("goes_on", [False, True])
async def test_the_transport_tells_a_running_early_decode_that_the_speaker_went_on(
    monkeypatch, goes_on
):
    """In the second utterance of the stream, whose places count from where it begins."""
    stream = _Stream(monkeypatch)
    task = stream.start(endpointing=False, query={"endpoint": "vad"})
    spoken = _endpoint_utterance()
    quiet = bytes(int(0.7 * SR) * 2)
    try:
        await stream.next_frame("ready")
        stream.release.set()
        stream.send_audio(spoken)
        await stream.next_frame("endpoint")
        for event in (stream.release, stream.committed, stream.under_way):
            event.clear()

        stream.send_audio(spoken[: -len(quiet)] + quiet[: CHUNK * 2])
        await await_until(stream.committed)
        stream.send_audio(quiet[: CHUNK * 2])
        await await_until(stream.under_way)
        rest = _int16(0.5) + quiet if goes_on else quiet[CHUNK * 4 :]
        received = stream.received
        stream.send_audio(rest)
        await stream.wait_received(received + len(rest) // CHUNK)
        stream.release.set()
        final = await stream.next_frame("final")
        assert stream.kept is not goes_on
        assert final["text"] == ("decoded after the pause" if goes_on else "decoded in the pause")
        await stream.next_frame("endpoint")
    finally:
        stream.release.set()
        await stream.cleanup(task)
