"""A long quiet time ahead of a sentence is left out of what the recogniser decodes.

With the language on ``auto``, whisper picks it from the start of the buffer. A session
that stays open buffers the quiet between two sentences ahead of the second one, which
then came out in another language, or made up.
"""

from __future__ import annotations

import numpy as np
import pytest
from test_stt_session import (  # noqa: F401 -- `fake` is a fixture
    NOISY_ROOM,
    SR,
    _click,
    _feed,
    _int16,
    _quiet_word_in_a_room,
    _room_tone,
    _session,
    _silence_int16,
    fake,
)

from kiro_crew.stt import session as session_mod
from kiro_crew.stt import telemetry, vad

#: Half a second, `LEAD_IN_SECS`.
LEAD = SR // 2


def _pcm(raw: bytes) -> np.ndarray:
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


@pytest.mark.asyncio
@pytest.mark.parametrize("quiet_secs", [6.0, 20.0, 60.0])
async def test_the_final_starts_just_ahead_of_the_speech(fake, quiet_secs):  # noqa: F811
    quiet, speech = _room_tone(quiet_secs), _int16(1.5)
    session = _session(partial_interval_ms=60_000)
    await session.prepare()
    await _feed(session, quiet + speech)
    event = await session.finish()

    assert event.text == "spoken words"
    assert fake.kinds[-1] == telemetry.KIND_FINAL
    spoken = len(speech) // 2
    assert LEAD + spoken - vad.FRAME_SAMPLES <= fake.decodes[-1][0] <= LEAD + spoken
    assert event.audio_end_sample == len(quiet + speech) // 2, "positions count the quiet"
    assert event.audio_start_sample == event.audio_end_sample - fake.decodes[-1][0] + LEAD


@pytest.mark.asyncio
async def test_a_later_utterance_leaves_out_its_own_quiet(fake):  # noqa: F811
    session = _session()
    await session.prepare()
    first = await _feed(session, _room_tone(1.0) + _int16(1.0) + _room_tone(1.0))
    assert [e.kind for e in first].count(session_mod.KIND_FINAL) == 1
    fake.decodes.clear()
    await _feed(session, _room_tone(20.0) + _int16(1.5))
    event = await session.finish()
    assert max(samples for samples, _ in fake.decodes) <= LEAD + int(1.5 * SR)
    assert event.audio_start_sample == event.audio_end_sample - fake.decodes[-1][0] + LEAD


@pytest.mark.asyncio
async def test_live_text_does_not_decode_the_quiet_either(fake):  # noqa: F811
    """The quiet alone passed the phrase ceiling, so the first word was cut in two."""
    session = _session()
    await session.prepare()
    await _feed(session, _room_tone(20.0) + _int16(0.6))
    assert fake.kinds and set(fake.kinds) == {telemetry.KIND_PARTIAL}
    assert max(samples for samples, _ in fake.decodes) <= SR + LEAD


def _soft(seconds: float, level_db: float) -> bytes:
    """Speech-shaped audio whose frames peak at about *level_db* dBFS."""
    return _int16(seconds, amplitude=10 ** (level_db / 20) * np.sqrt(2))


@pytest.fixture
def given(fake, monkeypatch):  # noqa: F811
    """What each decode was given, newest last."""
    sounds: "list[np.ndarray]" = []
    decode = fake.decode

    async def keeps(pcm: np.ndarray, **kw: object) -> "str | None":
        sounds.append(pcm)
        return await decode(pcm, **kw)

    monkeypatch.setattr(fake, "decode", keeps)
    return sounds


def _parts(whole: np.ndarray, sound: np.ndarray) -> "list[float]":
    """Where each part that *sound* is made of begins and ends in *whole*, in seconds."""
    at, edges = 0, []
    while sound.size:
        frame = sound[: vad.FRAME_SAMPLES]
        while not np.array_equal(whole[at : at + frame.size], frame):
            at += vad.FRAME_SAMPLES
            assert at < whole.size, "a sound that was not recorded there"
        both = min(sound.size, whole.size - at)
        differs = np.flatnonzero(sound[:both] != whole[at : at + both])
        same = int(differs[0]) if differs.size else both
        edges += [at / SR, (at + same) / SR]
        sound, at = sound[same:], at + same
    return edges


def _cut(sound: bytes, *at: float) -> "list[bytes]":
    """*sound* in pieces, cut at so many seconds."""
    edges = [0, *(2 * int(secs * SR) for secs in at), len(sound)]
    return [sound[begins:ends] for begins, ends in zip(edges, edges[1:])]


#: What is or may be a word, between what is ahead of it and what is behind it, in a room at
#: -60 dBFS (`_room_tone`) or a louder one. Last: how long it takes to rise above that, in seconds.
MAY_BE_SPEECH = {
    "too-short-for-the-detector": (_room_tone(10.0), _int16(0.1), _room_tone(10.0), 0.0),
    "too-short-and-too-soft": (_room_tone(7.0), _soft(0.08, -50), _room_tone(8.0), 0.0),
    "a-soft-sentence": (*_cut(_quiet_word_in_a_room(3.0, 0.001, total=21.0), 7.0, 10.0), 0.7),
    "far-and-just-over-the-noise": (*_cut(_quiet_word_in_a_room(0.6, total=21.0), 7.0, 7.6), 0.15),
    "peaks-that-are-not-in-a-row": (
        _room_tone(7.0),
        (_click() + _room_tone(0.06)) * 3,
        _room_tone(7.0),
        0.0,
    ),
    "where-the-microphone-opens": (b"", _soft(0.3, -50), _room_tone(8.0), 0.15),
    "with-a-short-quiet-on-both-sides": (_room_tone(4.0), _int16(0.1), _room_tone(4.0), 0.0),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ahead", "word", "behind", "rises"), MAY_BE_SPEECH.values(), ids=MAY_BE_SPEECH.keys()
)
async def test_what_may_be_a_word_in_the_quiet_is_kept_and_a_long_quiet_beside_it_is_not(
    fake, given, ahead, word, behind, rises  # noqa: F811
):
    """A word left out is lost for good, which is worse than a wrong language. But one sound in
    the quiet is no reason to give the recogniser all of it."""
    session = _session(silence_ms=5_000)
    await session.prepare()
    recording = ahead + word + behind + _int16(1.5)
    await _feed(session, recording)
    whole = _pcm(recording)
    speech = whole.size / SR - 1.5
    word_ends = speech - len(behind) / 2 / SR
    word_begins = word_ends - len(word) / 2 / SR
    start = session._endpointer.speech_start_sample
    assert start is not None and start / SR >= speech - 0.02, "heard early"
    event = await session.finish()

    edges = [max(0.0, word_begins + rises - 0.5), whole.size / SR]
    if edges[0] < 5.0:
        edges[0] = 0.0
    if speech - 0.5 - (word_ends - rises + 0.5) >= 5.0:
        edges[1:1] = [word_ends - rises + 0.5, speech - 0.5]
    assert _parts(whole, given[-1]) == pytest.approx(edges, abs=0.1)
    assert event.text == "spoken words"
    # Its words may begin with the buffer.
    assert event.audio_start_sample == event.audio_end_sample - whole.size


@pytest.mark.asyncio
async def test_one_click_in_the_quiet_is_no_word(fake, given):  # noqa: F811
    session = _session(silence_ms=5_000)
    await session.prepare()
    recording = _room_tone(9.0) + _click() + _room_tone(11.0) + _int16(1.5)
    await _feed(session, recording)
    await session.finish()
    whole = _pcm(recording)
    assert _parts(whole, given[-1]) == pytest.approx(
        [whole.size / SR - 2.0, whole.size / SR], abs=0.1
    )


@pytest.mark.asyncio
async def test_a_soft_word_between_the_zeros_of_a_noise_gate_is_kept(fake, given):  # noqa: F811
    session, word = _session(), _soft(0.3, -34)
    await session.prepare()
    await _feed(session, _silence_int16(7.0) + word + _silence_int16(8.0) + _int16(1.5))
    assert (await session.finish()).text == "spoken words"
    said = np.trim_zeros(_pcm(word))
    assert np.array_equal(np.trim_zeros(given[-1])[: said.size], said)
    assert given[-1].size / SR == pytest.approx(0.5 + 0.3 + 0.5 + 0.5 + 1.5, abs=0.1)


@pytest.mark.asyncio
async def test_each_long_quiet_between_such_sounds_is_left_out(fake, given):  # noqa: F811
    """A browser's noise suppression needs a moment as the microphone opens, and lets a plain room
    flutter now and then."""
    louder = _room_tone(0.08, level=0.0022)
    recording = (
        _room_tone(0.1)
        + louder
        + _room_tone(9.0)
        + louder
        + _room_tone(4.0)
        + louder
        + _room_tone(12.0)
        + _int16(1.5)
    )
    session = _session(partial_interval_ms=60_000)
    await session.prepare()
    await _feed(session, recording)
    assert (await session.finish()).text == "spoken words"
    edges = _parts(_pcm(recording), given[-1])
    assert edges == pytest.approx([0.0, 0.68, 8.68, 13.84, 24.84, 26.84], abs=0.1)


@pytest.mark.asyncio
@pytest.mark.parametrize("quiet_secs", [0.4, 1.0, 5.0])
async def test_a_dictation_after_a_pause_keeps_the_whole_buffer(fake, quiet_secs):  # noqa: F811
    recording = _room_tone(quiet_secs) + _int16(1.0)
    session = _session()
    await session.prepare()
    await _feed(session, recording)
    event = await session.finish()
    assert fake.decodes[-1][0] == len(recording) // 2
    if quiet_secs < 0.5:
        assert event.audio_start_sample is None, "too little ahead of the speech to tell"
        return
    after = event.audio_start_sample - quiet_secs * SR
    assert abs(after) <= 2 * vad.FRAME_SAMPLES, "its words begin after the quiet"


@pytest.mark.asyncio
async def test_a_soft_word_the_detector_never_hears_keeps_the_whole_buffer(fake):  # noqa: F811
    recording = _room_tone(30.0, level=NOISY_ROOM) + _quiet_word_in_a_room(0.4)
    session = _session()
    await session.prepare()
    await _feed(session, recording)
    assert not session._endpointer.speech_frames_seen, "the detector must have missed it"
    event = await session.finish()
    assert event.text == "spoken words"
    assert fake.decodes[-1][0] == len(recording) // 2


@pytest.mark.asyncio
async def test_a_recorded_file_is_decoded_whole(fake):  # noqa: F811
    """No detector reads a file, so nothing says which part of it is quiet."""
    recording = _pcm(_soft(3.0, -50) + _room_tone(20.0) + _int16(1.5))
    text, _ = await session_mod.transcribe_pcm(recording)
    assert text == "spoken words"
    assert fake.decodes[-1][0] == recording.size


def test_the_detector_says_where_the_speech_starts():
    ep = vad.Endpointer(silence_ms=400)
    ep.push(_pcm(_room_tone(2.0)))
    assert ep.speech_start_sample is None
    ep.push(_pcm(_int16(0.5)))
    assert ep.speech_start_sample is not None
    assert abs(ep.speech_start_sample - 2 * SR) <= 2 * vad.FRAME_SAMPLES
