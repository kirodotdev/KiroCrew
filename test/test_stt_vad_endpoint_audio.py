"""The model-free endpoint holds while the incoming audio still holds speech.

A stream opened with ``?endpoint=vad`` (the desktop agent's hands-free session)
ends each utterance on silence. A recogniser final can land in a hesitation, and
the partial for the words after it can land later than ``stt.silence_ms``, so the
frame waits for the configured quiet in the audio itself, then for recognition
to catch up. A partial still waiting for its final holds it too, since that
final can correct or extend the words. The helper driver (``apple``, registered
providers, Codex), Amazon Transcribe and the local recogniser each feed it the
audio they receive.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
import test_stt_stream
from aiohttp.test_utils import TestClient, TestServer
from stt_stream_helpers import transcribe_consented_fixture  # noqa: F401
from stt_stream_helpers import _make_app, _recv_json

from kiro_crew.dashboard import stt_stream
from kiro_crew.testing.wait import async_wait_until

SAMPLE_RATE = stt_stream.STREAM_SAMPLE_RATE_HZ
ENDPOINT = {"type": "endpoint", "complete": True}


def _pcm(*parts: tuple[str, float]) -> bytes:
    """16 kHz Int16 PCM: ``("room", s)`` is quiet room tone, ``("speech", s)`` a voice."""
    rng = np.random.default_rng(7)
    chunks = []
    for kind, seconds in parts:
        n = int(seconds * SAMPLE_RATE)
        if kind == "room":
            chunks.append(rng.normal(0, 0.001, n))
        else:
            t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
            chunks.append(
                0.3 * (0.5 + 0.5 * np.sin(2 * np.pi * 4 * t)) * np.sin(2 * np.pi * 220 * t)
            )
    return (np.concatenate(chunks) * 32767).astype("<i2").tobytes()


class _Timers:
    """Each wait before a frame parks until the test lets it run out."""

    def __init__(self) -> None:
        self.waits: list[tuple[float, asyncio.Future[None]]] = []

    async def wait(self, delay: float) -> None:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.waits.append((delay, future))
        await future

    async def expire(self, ep: stt_stream._VadEndpointer) -> None:
        """Let every scheduled wait run out, and its frame decide."""
        tasks = list(ep._tasks)
        # Every frame still to decide is parked at its wait before any runs out.
        await async_wait_until(lambda: sum(not f.done() for _, f in self.waits) == len(tasks))
        for _, future in self.waits:
            if not future.done():
                future.set_result(None)
        await asyncio.gather(*tasks)


def _judge(monkeypatch) -> tuple[stt_stream._VadEndpointer, object, _Timers]:
    ws = MagicMock()
    ws.closed = False
    ws.send_json = AsyncMock()
    ep = stt_stream._VadEndpointer(ws, silence_ms=700)
    timers = _Timers()
    monkeypatch.setattr(ep, "_wait", timers.wait)
    return ep, ws, timers


@pytest.mark.asyncio
async def test_a_late_partial_after_resumed_speech_does_not_end_the_utterance(monkeypatch):
    ep, ws, timers = _judge(monkeypatch)
    ep.note_audio(_pcm(("room", 0.3), ("speech", 0.8), ("room", 0.3)))
    # A final in the hesitation, and the speaker goes on.
    ep.note_final("open the")
    ep.note_audio(_pcm(("speech", 0.6)))
    await timers.expire(ep)
    ws.send_json.assert_not_awaited()
    # The words after it arrive late; the audio then goes quiet.
    ep.note_partial("open the second file")
    ep.note_final("open the second file")
    ep.note_audio(_pcm(("room", 0.8)))
    await timers.expire(ep)
    ws.send_json.assert_awaited_once_with(ENDPOINT)


@pytest.mark.asyncio
async def test_a_final_after_the_audio_went_quiet_ends_it_after_its_own_wait(monkeypatch):
    ep, ws, timers = _judge(monkeypatch)
    ep.note_audio(_pcm(("room", 0.3), ("speech", 0.8)))
    # Exactly the quiet that ends the speech: no audio after it starts the next utterance.
    ep.note_audio(_pcm(("room", 0.7)))
    ep.note_final("open the door")
    await timers.expire(ep)
    ws.send_json.assert_awaited_once_with(ENDPOINT)
    assert [delay for delay, _ in timers.waits] == [0.7]


@pytest.mark.asyncio
async def test_speech_with_no_words_after_a_final_ends_it_once_the_audio_is_quiet(monkeypatch):
    """A cough after the last word: no transcript follows it, and the frame the
    final owed goes once the audio has been quiet for ``silence_ms`` and
    recognition has had ``silence_ms`` more to catch up."""
    ep, ws, timers = _judge(monkeypatch)
    ep.note_audio(_pcm(("room", 0.3), ("speech", 0.8), ("room", 0.3)))
    ep.note_final("open the door")
    ep.note_audio(_pcm(("speech", 0.2)))
    await timers.expire(ep)
    ws.send_json.assert_not_awaited()
    ep.note_audio(_pcm(("room", 0.8)))
    await timers.expire(ep)
    ws.send_json.assert_awaited_once_with(ENDPOINT)


@pytest.mark.asyncio
async def test_audio_that_never_held_speech_leaves_the_recogniser_timing(monkeypatch):
    ep, ws, timers = _judge(monkeypatch)
    ep.note_audio(_pcm(("room", 0.5)))
    ep.note_final("open the door")
    await timers.expire(ep)
    ws.send_json.assert_awaited_once_with(ENDPOINT)


@pytest.mark.asyncio
async def test_a_partial_still_waiting_for_its_final_holds_the_end_of_the_utterance(monkeypatch):
    """A final in a hesitation, a partial for the words after it, and quiet audio
    before that partial's final: the frame waits for the final, then for
    ``silence_ms`` after it, so the request carries the corrected words."""
    ep, ws, timers = _judge(monkeypatch)
    ep.note_audio(_pcm(("room", 0.3), ("speech", 0.8), ("room", 0.3)))
    ep.note_final("open the")
    ep.note_audio(_pcm(("speech", 0.6)))
    ep.note_partial("open the second")
    ep.note_audio(_pcm(("room", 0.8)))
    await timers.expire(ep)
    ws.send_json.assert_not_awaited()
    ep.note_final("open the second file")
    await timers.expire(ep)
    ws.send_json.assert_awaited_once_with(ENDPOINT)
    assert timers.waits[-1][0] == 0.7


@pytest.mark.asyncio
async def test_an_empty_final_that_retracts_the_partial_lets_the_earlier_words_end_it(
    monkeypatch,
):
    ep, ws, timers = _judge(monkeypatch)
    ep.note_audio(_pcm(("room", 0.3), ("speech", 0.8), ("room", 0.3)))
    ep.note_final("open the door")
    ep.note_audio(_pcm(("speech", 0.3)))
    ep.note_partial("uh")
    ep.note_audio(_pcm(("room", 0.8)))
    await timers.expire(ep)
    ws.send_json.assert_not_awaited()
    ep.note_final("")
    await timers.expire(ep)
    ws.send_json.assert_awaited_once_with(ENDPOINT)


@pytest.mark.asyncio
async def test_an_empty_partial_holds_nothing(monkeypatch):
    ep, ws, timers = _judge(monkeypatch)
    ep.note_final("open the door")
    ep.note_partial("")
    await timers.expire(ep)
    ws.send_json.assert_awaited_once_with(ENDPOINT)


@pytest.mark.asyncio
async def test_a_local_final_settles_the_partial_before_it(monkeypatch):
    ep, ws, timers = _judge(monkeypatch)
    ep.note_partial("open the")
    ep.note_audio_final("open the door")
    await ep.after_audio_final()
    ws.send_json.assert_awaited_once_with(ENDPOINT)


@pytest.mark.asyncio
async def test_a_local_final_its_length_ceiling_forced_waits_for_quiet(monkeypatch):
    """The local recogniser's two-minute ceiling ends an utterance mid-speech: its
    words are kept, and the frame waits until the person stops."""
    ep, ws, timers = _judge(monkeypatch)
    ep.note_audio(_pcm(("room", 0.3), ("speech", 0.8)))
    ep.note_partial("open the")
    ep.note_audio_final("open the", cut=True)
    await timers.expire(ep)
    ws.send_json.assert_not_awaited()
    ep.note_audio(_pcm(("room", 0.8)))
    await timers.expire(ep)
    ws.send_json.assert_awaited_once_with(ENDPOINT)


@pytest.mark.asyncio
async def test_a_local_final_silence_ended_does_not_wait_for_the_judge_s_own_quiet(monkeypatch):
    """The recogniser already waited out the silence, so its own read of the
    audio, not the judge's, ends the utterance."""
    ep, ws, timers = _judge(monkeypatch)
    ep.note_audio(_pcm(("room", 0.3), ("speech", 0.8)))
    ep.note_audio_final("open the door")
    await ep.after_audio_final()
    ws.send_json.assert_awaited_once_with(ENDPOINT)


@pytest.mark.asyncio
async def test_speech_past_the_recogniser_s_length_ceiling_does_not_end_the_utterance(
    monkeypatch,
):
    """The judge's own detector has no length ceiling: speech still going at two
    minutes is still speech, so only the quiet after it ends the utterance."""
    ep, ws, timers = _judge(monkeypatch)
    ep.note_partial("open the")
    ep.note_final("open the")
    # A tenth of a second past two minutes: shorter than the onset a fresh
    # detector needs, so what follows the ceiling never reads as speech on its own.
    ep.note_audio(_pcm(("room", 0.3), ("speech", 119.8)))
    await timers.expire(ep)
    ws.send_json.assert_not_awaited()
    ep.note_audio(_pcm(("room", 0.8)))
    await timers.expire(ep)
    ws.send_json.assert_awaited_once_with(ENDPOINT)


def _retracted_by_a_final(ep: stt_stream._VadEndpointer) -> None:
    ep.note_partial("uh")
    ep.note_final("")


async def _retracted_by_a_local_final(ep: stt_stream._VadEndpointer) -> None:
    ep.note_partial("uh")
    ep.note_audio_final("")
    await ep.after_audio_final()


def _retracted_and_quiet(ep: stt_stream._VadEndpointer) -> None:
    """The final takes the words back while the person still speaks, so only
    the quiet after it can end the utterance."""
    ep.note_audio(_pcm(("room", 0.3), ("speech", 0.8)))
    ep.note_partial("uh")
    ep.note_final("")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "retract", [_retracted_by_a_final, _retracted_by_a_local_final, _retracted_and_quiet]
)
async def test_an_utterance_whose_final_took_back_its_only_words_still_ends_once(
    monkeypatch, retract
):
    """Every utterance that showed a partial ends with exactly one frame once the
    audio is quiet, whether or not its final kept any words: the client reads
    it as the end of the utterance, and the next begins at its own sound."""
    ep, ws, timers = _judge(monkeypatch)
    retracted = retract(ep)
    if retracted is not None:
        await retracted
    await timers.expire(ep)
    ep.note_audio(_pcm(("room", 0.8)))
    await timers.expire(ep)
    ws.send_json.assert_awaited_once_with(ENDPOINT)
    # The frame is paid: nothing after it ends the utterance again.
    ep.note_final("")
    ep.note_audio_final("")
    await ep.after_audio_final()
    await timers.expire(ep)
    ws.send_json.assert_awaited_once_with(ENDPOINT)


@pytest.mark.asyncio
async def test_sound_with_no_words_owes_no_frame(monkeypatch):
    ep, ws, timers = _judge(monkeypatch)
    ep.note_audio(_pcm(("room", 0.3), ("speech", 0.8), ("room", 0.8)))
    ep.note_speech()
    ep.note_partial("")
    ep.note_final("")
    ep.note_audio_final("")
    await ep.after_audio_final()
    await timers.expire(ep)
    ws.send_json.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_utterance_whose_final_and_quiet_both_end_it_sends_one_frame(monkeypatch):
    ep, ws, timers = _judge(monkeypatch)
    ep.note_audio(_pcm(("room", 0.3), ("speech", 0.8)))
    ep.note_partial("open the")
    ep.note_final("open the door")
    ep.note_audio(_pcm(("room", 0.8)))
    await timers.expire(ep)
    ws.send_json.assert_awaited_once_with(ENDPOINT)


@pytest.mark.asyncio
async def test_quiet_after_a_final_supersedes_the_final_s_earlier_wait(monkeypatch):
    ep, ws, timers = _judge(monkeypatch)
    ep.note_audio(_pcm(("room", 0.3), ("speech", 0.8)))
    ep.note_final("open the door")
    ep.note_audio(_pcm(("room", 0.8)))
    await async_wait_until(lambda: len(timers.waits) == 2)
    (final_delay, final_wait), (quiet_delay, quiet_wait) = timers.waits
    assert (final_delay, quiet_delay) == (0.7, 0.7)
    final_wait.set_result(None)
    await async_wait_until(lambda: len(ep._tasks) == 1)
    ws.send_json.assert_not_awaited()
    quiet_wait.set_result(None)
    await asyncio.gather(*ep._tasks)
    ws.send_json.assert_awaited_once_with(ENDPOINT)


def test_the_semantic_judge_takes_the_audio_and_does_nothing_with_it():
    ws = MagicMock()
    ep = stt_stream._Endpointer(ws, object())
    ep.note_audio(_pcm(("speech", 0.2)))
    assert ep._tasks == set()


class _Fed:
    """What a driver handed its judge, in order, and the judge itself."""

    def __init__(self, monkeypatch) -> None:
        self.audio: list[bytes] = []
        self.calls: list[tuple[str, object]] = []
        self.judge: stt_stream._VadEndpointer | None = None
        for name in ("note_audio", "note_partial", "note_final"):
            monkeypatch.setattr(stt_stream._VadEndpointer, name, self._recorded(name))

    def _recorded(self, name: str):
        real = getattr(stt_stream._VadEndpointer, name)

        def _record(ep, arg) -> None:
            self.judge = ep
            self.calls.append((name, arg))
            if name == "note_audio":
                self.audio.append(arg)
            real(ep, arg)

        return _record


AUDIO = b"\x00\x01" * 16


@pytest.mark.asyncio
async def test_the_helper_driver_feeds_the_judge_the_audio_it_receives(monkeypatch):
    test_stt_stream.TestAppleStreamingSession()._install(monkeypatch)
    fed = _Fed(monkeypatch)
    async with TestClient(TestServer(_make_app())) as client:
        ws = await client.ws_connect("/api/ws/stt?endpoint=vad")
        assert (await _recv_json(ws))["type"] == "ready"
        await ws.send_bytes(AUDIO)
        await async_wait_until(lambda: fed.audio == [AUDIO])
        await ws.send_json({"type": "stop"})
        await ws.close()


@pytest.mark.asyncio
async def test_amazon_transcribe_feeds_the_judge_the_audio_it_receives(
    monkeypatch, transcribe_consented
):
    pytest.importorskip("amazon_transcribe")
    test_stt_stream.TestStreamLifecycle()._install_stubs(monkeypatch)
    fed = _Fed(monkeypatch)
    async with TestClient(TestServer(_make_app())) as client:
        ws = await client.ws_connect("/api/ws/stt?endpoint=vad")
        assert (await _recv_json(ws))["type"] == "ready"
        await ws.send_bytes(AUDIO)
        await async_wait_until(lambda: fed.audio == [AUDIO])
        await ws.send_str('{"type":"stop"}')
        await ws.close()


def _parked(monkeypatch) -> _Timers:
    """Every driver-built judge's wait parks until the test lets it run out."""
    timers = _Timers()

    async def _wait(ep, delay: float) -> None:
        await timers.wait(delay)

    monkeypatch.setattr(stt_stream._VadEndpointer, "_wait", _wait)
    return timers


async def _quiet_before_the_partial_settles(ws, fed: _Fed, timers: _Timers, say, last: str):
    """Drive the case through a real stream: a final in a hesitation, a partial
    for the words after it, the audio going quiet, then the partial's own final
    *last*. Each frame the client reads proves the server has handled its step."""

    async def _handled(count: int) -> None:
        await async_wait_until(
            lambda: len(fed.calls) == count, describe=lambda: [name for name, _ in fed.calls]
        )

    await ws.send_bytes(_pcm(("room", 0.3), ("speech", 0.8), ("room", 0.3)))
    await _handled(1)
    await say("final", "open the")
    assert await _recv_json(ws) == {"type": "final", "text": "open the"}
    await ws.send_bytes(_pcm(("speech", 0.6)))
    await _handled(3)
    await say("partial", "open the second")
    assert await _recv_json(ws) == {"type": "partial", "text": "open the second"}
    await ws.send_bytes(_pcm(("room", 0.8)))
    await _handled(5)
    await timers.expire(fed.judge)
    await say("final", last)
    await _handled(6)
    await timers.expire(fed.judge)


@pytest.mark.asyncio
@pytest.mark.parametrize("last", ["open the second file", " "])
async def test_the_helper_driver_ends_it_only_once_the_partial_has_its_final(monkeypatch, last):
    events, _fed_pcm = test_stt_stream.TestAppleStreamingSession()._install(monkeypatch)
    fed = _Fed(monkeypatch)
    timers = _parked(monkeypatch)

    async def say(kind: str, text: str) -> None:
        await events.put({"type": kind, "text": text})

    async with TestClient(TestServer(_make_app())) as client:
        ws = await client.ws_connect("/api/ws/stt?endpoint=vad")
        assert (await _recv_json(ws))["type"] == "ready"
        await _quiet_before_the_partial_settles(ws, fed, timers, say, last)
        # An empty final settles the partial and reaches the client before the end.
        assert fed.calls[-1] == ("note_final", last.strip())
        assert await _recv_json(ws) == {"type": "final", "text": last.strip()}
        assert await _recv_json(ws) == ENDPOINT
        await ws.send_json({"type": "stop"})
        await ws.close()


@pytest.mark.asyncio
async def test_the_helper_driver_drops_an_empty_partial_and_sends_an_empty_final(monkeypatch):
    events, _fed_pcm = test_stt_stream.TestAppleStreamingSession()._install(monkeypatch)
    _parked(monkeypatch)
    async with TestClient(TestServer(_make_app())) as client:
        ws = await client.ws_connect("/api/ws/stt?endpoint=vad")
        assert (await _recv_json(ws))["type"] == "ready"
        for kind, text in (("partial", " "), ("final", " "), ("final", "done")):
            await events.put({"type": kind, "text": text})
        assert await _recv_json(ws) == {"type": "final", "text": ""}
        assert await _recv_json(ws) == {"type": "final", "text": "done"}
        await ws.send_json({"type": "stop"})
        await ws.close()


@pytest.mark.asyncio
async def test_the_helper_driver_ends_an_utterance_whose_final_took_back_its_words(monkeypatch):
    events, _fed_pcm = test_stt_stream.TestAppleStreamingSession()._install(monkeypatch)
    fed = _Fed(monkeypatch)
    timers = _parked(monkeypatch)
    async with TestClient(TestServer(_make_app())) as client:
        ws = await client.ws_connect("/api/ws/stt?endpoint=vad")
        assert (await _recv_json(ws))["type"] == "ready"
        await events.put({"type": "partial", "text": "uh"})
        assert await _recv_json(ws) == {"type": "partial", "text": "uh"}
        await events.put({"type": "final", "text": " "})
        assert await _recv_json(ws) == {"type": "final", "text": ""}
        await async_wait_until(lambda: fed.calls[-1:] == [("note_final", "")])
        await timers.expire(fed.judge)
        assert await _recv_json(ws) == ENDPOINT
        await ws.send_json({"type": "stop"})
        await ws.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("last", ["open the second file", ""])
async def test_amazon_transcribe_ends_it_only_once_the_partial_has_its_final(
    monkeypatch, transcribe_consented, last
):
    pytest.importorskip("amazon_transcribe")
    from amazon_transcribe.handlers import TranscriptResultStreamHandler

    _client, input_stream = test_stt_stream.TestStreamLifecycle()._install_stubs(monkeypatch)
    fed = _Fed(monkeypatch)
    timers = _parked(monkeypatch)
    results: asyncio.Queue = asyncio.Queue()

    async def _relay_results(handler) -> None:
        while (event := await results.get()) is not None:
            await handler.handle_transcript_event(event)

    monkeypatch.setattr(TranscriptResultStreamHandler, "handle_events", _relay_results)
    input_stream.end_stream = AsyncMock(side_effect=lambda: results.put_nowait(None))

    async def say(kind: str, text: str) -> None:
        result = MagicMock(alternatives=[MagicMock(transcript=text)], is_partial=kind == "partial")
        await results.put(MagicMock(transcript=MagicMock(results=[result])))

    async with TestClient(TestServer(_make_app())) as client:
        ws = await client.ws_connect("/api/ws/stt?endpoint=vad")
        assert (await _recv_json(ws))["type"] == "ready"
        await _quiet_before_the_partial_settles(ws, fed, timers, say, last)
        assert await _recv_json(ws) == {"type": "final", "text": last}
        assert await _recv_json(ws) == ENDPOINT
        await ws.send_str('{"type":"stop"}')
        await ws.close()
