"""Tests for ``stt.endpointing`` — semantic end-of-utterance auto-submit.

Two surfaces:

1. Config + API — the flag defaults OFF, round-trips through PUT/GET, only
   accepts a real boolean, and a hand-edited non-bool coerces to the default
   (so a string ``"true"`` can't silently arm auto-submit).
2. ``_Endpointer`` — the debounced, single-flight classifier that emits the
   ``endpoint`` frame. A COMPLETE verdict emits exactly one frame; INCOMPLETE
   emits none; a superseding ``final`` (debounce coalesce) wins; a closed ws
   or a failing background call never sends.

Per-test config isolation comes from the autouse KIROCREW_HOME fixture in
conftest, so these do not take tmp_path themselves.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
from aiohttp import WSMsgType, web

import kiro_crew.dashboard.handlers.core as core
from kiro_crew.config.loader import KiroCrewConfig, config_path
from kiro_crew.dashboard import stt_stream
from kiro_crew.stt import engine as engine_mod
from kiro_crew.stt import models
from kiro_crew.stt import session as session_mod
from kiro_crew.stt import vad as vad_mod
from kiro_crew.testing.wait import async_wait_until, await_until, finished


def _req(method: str, body: dict | None = None):
    req = MagicMock(spec=web.Request)
    req.method = method
    if body is not None:
        req.json = AsyncMock(return_value=body)
    return req


@pytest.fixture(autouse=True)
def _stub_probes(monkeypatch):
    monkeypatch.setattr(core, "_stt_prereq_commands", lambda provider: {})
    monkeypatch.setattr(core, "availability_detail", lambda stt: core.stt.Availability(False))


# ── Config + API ────────────────────────────────────────────────────────────


def test_defaults_to_off() -> None:
    """Endpointing (auto-submit) is opt-in, so absent from config it is off."""
    assert KiroCrewConfig.load().stt.endpointing is False


def test_explicit_true_is_honoured() -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"stt": {"endpointing": True}}), encoding="utf-8")
    assert KiroCrewConfig.load().stt.endpointing is True


def test_non_bool_in_config_file_falls_back_to_off() -> None:
    """A hand-edited config.json can hold any JSON type; the loader must coerce
    a non-bool to the OFF default rather than arm auto-submit on a truthy
    string."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    for bogus in ("true", "false", 1, 0, None, [], {}):
        path.write_text(json.dumps({"stt": {"endpointing": bogus}}), encoding="utf-8")
        loaded = KiroCrewConfig.load().stt.endpointing
        assert loaded is False, f"{bogus!r} should fall back to off, got {loaded!r}"


@pytest.mark.asyncio
async def test_put_then_get_round_trips() -> None:
    resp = await core.api_stt_config(_req("PUT", {"endpointing": True}))
    assert resp.status == 200
    assert json.loads(resp.body)["endpointing"] is True

    data = json.loads(config_path().read_text(encoding="utf-8"))
    assert data["stt"]["endpointing"] is True

    resp = await core.api_stt_config(_req("PUT", {"endpointing": False}))
    assert json.loads(resp.body)["endpointing"] is False


@pytest.mark.asyncio
async def test_get_exposes_the_flag() -> None:
    resp = await core.api_stt_config(_req("GET"))
    assert resp.status == 200
    assert "endpointing" in json.loads(resp.body)


@pytest.mark.asyncio
async def test_non_boolean_is_rejected_by_put() -> None:
    await core.api_stt_config(_req("PUT", {"endpointing": True}))
    resp = await core.api_stt_config(_req("PUT", {"endpointing": "yes"}))
    assert resp.status == 200
    # Unchanged by the bogus write.
    assert json.loads(resp.body)["endpointing"] is True


@pytest.mark.asyncio
async def test_put_does_not_disturb_sibling_stt_fields() -> None:
    await core.api_stt_config(_req("PUT", {"language_code": "fr-FR", "streaming": True}))
    await core.api_stt_config(_req("PUT", {"endpointing": True}))
    data = json.loads(config_path().read_text(encoding="utf-8"))
    assert data["stt"]["language_code"] == "fr-FR"
    assert data["stt"]["streaming"] is True
    assert data["stt"]["endpointing"] is True


# ── _Endpointer ──────────────────────────────────────────────────────────────


def _fake_ws(*, closed: bool = False):
    ws = MagicMock()
    ws.closed = closed
    ws.send_json = AsyncMock()
    return ws


async def _drain(ep: "stt_stream._Endpointer") -> None:
    """Await the classification tasks scheduled by note_final to completion.

    aclose() would CANCEL them; here we want their natural finish so the send
    (or its absence) is observable. Snapshot before awaiting — the done callback
    discards each task from the set as it finishes.
    """
    import asyncio

    tasks = list(ep._tasks)
    if tasks:
        await asyncio.gather(*tasks)


@pytest.mark.asyncio
async def test_complete_verdict_emits_endpoint_frame(monkeypatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.dashboard.stt_stream.run_bg_oneliner",
        AsyncMock(return_value="COMPLETE"),
    )
    ws = _fake_ws()
    ep = stt_stream._Endpointer(ws, object(), debounce=0.0, timeout=1.0)
    ep.note_final("deploy the service to production")
    await _drain(ep)
    ws.send_json.assert_awaited_once_with({"type": "endpoint", "complete": True})


@pytest.mark.asyncio
async def test_incomplete_verdict_emits_nothing(monkeypatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.dashboard.stt_stream.run_bg_oneliner",
        AsyncMock(return_value="INCOMPLETE"),
    )
    ws = _fake_ws()
    ep = stt_stream._Endpointer(ws, object(), debounce=0.0, timeout=1.0)
    ep.note_final("so i was thinking that maybe we could")
    await _drain(ep)
    ws.send_json.assert_not_awaited()


@pytest.mark.asyncio
async def test_newer_final_supersedes_the_debounced_one(monkeypatch) -> None:
    """Two finals in quick succession: the earlier task must abort after its
    debounce (gen bumped), so exactly one classification runs and one frame is
    emitted — not two."""
    bg = AsyncMock(return_value="COMPLETE")
    monkeypatch.setattr("kiro_crew.dashboard.stt_stream.run_bg_oneliner", bg)
    ws = _fake_ws()
    ep = stt_stream._Endpointer(ws, object(), debounce=0.02, timeout=1.0)
    ep.note_final("first part")
    ep.note_final("first part and the rest")
    await _drain(ep)
    assert bg.await_count == 1
    ws.send_json.assert_awaited_once()


@pytest.mark.asyncio
async def test_closed_ws_never_sends(monkeypatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.dashboard.stt_stream.run_bg_oneliner",
        AsyncMock(return_value="COMPLETE"),
    )
    ws = _fake_ws(closed=True)
    ep = stt_stream._Endpointer(ws, object(), debounce=0.0, timeout=1.0)
    ep.note_final("all done now")
    await _drain(ep)
    ws.send_json.assert_not_awaited()


@pytest.mark.asyncio
async def test_background_failure_is_swallowed(monkeypatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.dashboard.stt_stream.run_bg_oneliner",
        AsyncMock(side_effect=RuntimeError("model unavailable")),
    )
    ws = _fake_ws()
    ep = stt_stream._Endpointer(ws, object(), debounce=0.0, timeout=1.0)
    ep.note_final("whatever")
    await _drain(ep)  # must not raise
    ws.send_json.assert_not_awaited()
    # A failed call must release the single-flight latch, or no later final is judged.
    assert ep._inflight is False


@pytest.mark.asyncio
async def test_default_budget_fits_a_default_backend_turn(monkeypatch) -> None:
    """The default endpointer gives the background turn at least the stt polish
    one-liner's budget. A budget shorter than a turn on the default backend times
    out every judgment, so auto-submit never fires."""
    from kiro_crew.dashboard.handlers.core_stt_speech import _POLISH_TIMEOUT_SECS

    bg = AsyncMock(return_value="COMPLETE")
    monkeypatch.setattr("kiro_crew.dashboard.stt_stream.run_bg_oneliner", bg)
    ws = _fake_ws()
    ep = stt_stream._Endpointer(ws, object(), debounce=0.0)
    ep.note_final("deploy the service to production")
    await _drain(ep)
    assert bg.await_args.kwargs["timeout"] >= _POLISH_TIMEOUT_SECS
    ws.send_json.assert_awaited_once_with({"type": "endpoint", "complete": True})


@pytest.mark.asyncio
async def test_failed_judgment_is_logged_at_info(monkeypatch, caplog) -> None:
    """A judgment that fails (a timeout every time) must be visible at the
    normal log level, or auto-submit stops working with nothing to say why."""
    import logging

    monkeypatch.setattr(
        "kiro_crew.dashboard.stt_stream.run_bg_oneliner",
        AsyncMock(side_effect=asyncio.TimeoutError()),
    )
    ws = _fake_ws()
    ep = stt_stream._Endpointer(ws, object(), debounce=0.0)
    with caplog.at_level(logging.INFO, logger=stt_stream.logger.name):
        ep.note_final("whatever")
        await _drain(ep)
    messages = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert any("stt endpointing classification failed: TimeoutError" in m for m in messages)
    ws.send_json.assert_not_awaited()


async def _drain_until_idle(ep: "stt_stream._Endpointer") -> None:
    """Await all scheduled tasks, including ones a completing task re-schedules
    (the single-flight latch), until the endpointer is quiescent.

    Yields each iteration so a completed task's ``discard`` done-callback (queued
    via ``call_soon``) actually runs — otherwise a done-but-not-yet-removed task
    lingers in ``_tasks`` forever and this never sees idle."""
    import asyncio

    for _ in range(200):
        await asyncio.sleep(0)  # let done-callbacks (self._tasks.discard) run
        live = [t for t in ep._tasks if not t.done()]
        if not live:
            return
        await asyncio.gather(*live, return_exceptions=True)
    raise AssertionError("endpointer did not reach idle")


@pytest.mark.asyncio
async def test_partial_invalidates_pending_verdict(monkeypatch) -> None:
    """A partial arriving after a final (user resumed speaking) must invalidate
    the scheduled verdict so a stale COMPLETE cannot auto-submit a truncated
    request."""
    bg = AsyncMock(return_value="COMPLETE")
    monkeypatch.setattr("kiro_crew.dashboard.stt_stream.run_bg_oneliner", bg)
    ws = _fake_ws()
    ep = stt_stream._Endpointer(ws, object(), debounce=0.02, timeout=1.0)
    ep.note_final("deploy the service")  # schedules gen 1
    ep.note_partial("deploy the service to")  # user keeps talking -> gen 2, no schedule
    await _drain_until_idle(ep)
    # The gen-1 task wakes to find gen advanced, so it never classifies or sends.
    assert bg.await_count == 0
    ws.send_json.assert_not_awaited()


@pytest.mark.asyncio
async def test_single_flight_collision_reruns_not_drops(monkeypatch) -> None:
    """When a second final collides with an in-flight classification, the second
    must be latched and re-run (not dropped) so the terminal final still yields
    an endpoint frame."""
    import asyncio

    release = asyncio.Event()
    calls: list[str] = []

    async def fake(_sessions, prompt, **_kw):
        calls.append(prompt)
        if len(calls) == 1:
            await release.wait()  # hold the first call in-flight
        return "COMPLETE"

    monkeypatch.setattr("kiro_crew.dashboard.stt_stream.run_bg_oneliner", fake)
    ws = _fake_ws()
    ep = stt_stream._Endpointer(ws, object(), debounce=0.0, timeout=1.0)

    async def _yield_until(pred, label):
        for _ in range(100):
            if pred():
                return
            await asyncio.sleep(0)
        raise AssertionError(f"condition never held: {label}")

    ep.note_final("first")  # task gen 1
    await _yield_until(lambda: ep._inflight, "gen-1 reaches run_bg (in-flight)")
    ep.note_final("second")  # gen 2, collides with in-flight gen 1
    await _yield_until(lambda: ep._pending is not None, "gen-2 latches _pending")
    release.set()  # gen-1 call returns -> re-schedules gen 2
    await _drain_until_idle(ep)
    assert len(calls) == 2  # in-flight gen 1 + re-run gen 2
    ws.send_json.assert_awaited_once_with({"type": "endpoint", "complete": True})


@pytest.mark.asyncio
async def test_empty_final_does_not_invalidate_pending(monkeypatch) -> None:
    """An empty final must be ignored entirely — it must not bump the generation
    and strand a good pending verdict."""
    bg = AsyncMock(return_value="COMPLETE")
    monkeypatch.setattr("kiro_crew.dashboard.stt_stream.run_bg_oneliner", bg)
    ws = _fake_ws()
    ep = stt_stream._Endpointer(ws, object(), debounce=0.02, timeout=1.0)
    ep.note_final("turn on the lights")  # schedules gen 1
    ep.note_final("")  # empty: must NOT bump gen or schedule
    await _drain_until_idle(ep)
    assert (ep._gen, ep._finals) == (1, ["turn on the lights"])
    assert bg.await_count == 1
    ws.send_json.assert_awaited_once_with({"type": "endpoint", "complete": True})


class _LocalEndpointStream:
    """Real local session/VAD/relay with only native inference and LLM replaced."""

    def __init__(self, monkeypatch, *, second_text="with the latest changes"):
        self.closed = False
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()
        self.frames = []
        self.judgments = []
        self.first_judge_started = asyncio.Event()
        self.release_judge = asyncio.Event()
        self.second_decode_started = asyncio.Event()
        self.release_second_decode = asyncio.Event()
        self.final_decodes = 0
        self.loaded_key = (models.DEFAULT_MODEL, "")
        self.second_text = second_text
        self.received = 0
        self.received_changed = asyncio.Event()
        monkeypatch.setattr(engine_mod, "shared_engine", lambda **_kw: self)
        monkeypatch.setattr(models, "is_present", lambda _model: True)
        monkeypatch.setattr(stt_stream, "run_bg_oneliner", self.judge)
        # Exercise the real factory and its optional local freshness predicate.
        original = stt_stream._Endpointer

        def endpointer(*args, **kwargs):
            self.endpoint = original(*args, **kwargs, debounce=0.0)
            return self.endpoint

        monkeypatch.setattr(stt_stream, "_Endpointer", endpointer)

    def thread_count(self):
        return engine_mod.thread_count()

    async def ensure_loaded(self, *_args):
        return engine_mod.Availability(True)

    async def maybe_evict(self):
        return False

    async def decode(self, _pcm, *, sized_window=False, **_kwargs):
        if sized_window:
            return "live hypothesis"
        self.final_decodes += 1
        if self.final_decodes == 1:
            return "check the files"
        self.second_decode_started.set()
        await await_until(self.release_second_decode)
        return self.second_text

    async def judge(self, _sessions, prompt, **_kwargs):
        self.judgments.append(prompt)
        if len(self.judgments) == 1:
            self.first_judge_started.set()
            await await_until(self.release_judge)
        return "COMPLETE"

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.closed:
            raise StopAsyncIteration
        msg = await finished(self.incoming.get(), "incoming message")
        self.received += 1
        self.received_changed.set()
        return msg

    async def send_json(self, frame):
        self.frames.append(frame)
        self.outgoing.put_nowait(frame)

    async def close(self):
        self.closed = True

    def send_audio(self, audio, *, chunk_bytes=3200):
        for offset in range(0, len(audio), chunk_bytes):
            self.incoming.put_nowait(
                SimpleNamespace(type=WSMsgType.BINARY, data=audio[offset : offset + chunk_bytes])
            )

    async def next_frame(self, kind):
        while True:
            frame = await finished(self.outgoing.get(), f"next frame of kind {kind!r}")
            if frame["type"] == kind:
                return frame

    async def wait_received(self, count):
        await async_wait_until(lambda: self.received >= count)

    def start(self, *, endpointing=True, query=None):
        cfg = KiroCrewConfig.load()
        cfg.stt.endpointing = endpointing
        cfg.stt.silence_ms = 700
        request = SimpleNamespace(
            app={"state": SimpleNamespace(sessions=object())}, query=query or {}
        )
        return asyncio.create_task(stt_stream._run_local_session(self, cfg, request, "test"))

    async def cleanup(self, task):
        self.release_judge.set()
        self.release_second_decode.set()
        task.cancel()
        await finished(asyncio.gather(task, return_exceptions=True), "task cleanup")


def _endpoint_utterance(*, speech_seconds=1.2):
    """Room tone, syllable-shaped speech, then the configured endpoint silence."""
    sr = stt_stream.STREAM_SAMPLE_RATE_HZ
    room = np.random.default_rng(42).normal(0, 0.001, int(0.3 * sr))
    t = np.arange(int(speech_seconds * sr), dtype=np.float32) / sr
    speech = 0.3 * (0.5 + 0.5 * np.sin(2 * np.pi * 4 * t)) * np.sin(2 * np.pi * 220 * t)
    return (np.concatenate((room, speech, np.zeros(int(0.7 * sr)))) * 32767).astype("<i2").tobytes()


class _RepeatsItself(_LocalEndpointStream):
    """A recogniser that decodes live text again and again until it is taken back."""

    def __init__(self, monkeypatch):
        super().__init__(monkeypatch)
        self.under_way = asyncio.Event()

    async def decode(self, _pcm, *, sized_window=False, abort_if=None, **_kwargs):
        if not sized_window:
            return "turn off the kitchen light"
        self.under_way.set()
        await async_wait_until(abort_if)
        return None


@pytest.mark.asyncio
async def test_live_text_does_not_hold_up_the_final_of_a_sentence_that_is_over(monkeypatch):
    stream = _RepeatsItself(monkeypatch)
    task = stream.start(endpointing=False, query={"endpoint": "vad"})
    spoken = _endpoint_utterance()
    half = len(spoken) // 6400 * 3200
    try:
        await stream.next_frame("ready")
        stream.send_audio(spoken[:half])
        await await_until(stream.under_way)
        stream.send_audio(spoken[half:])
        assert (await stream.next_frame("final"))["text"] == "turn off the kitchen light"
    finally:
        await stream.cleanup(task)


@pytest.mark.asyncio
@pytest.mark.parametrize("second_text", ["with the latest changes", ""])
async def test_local_backlog_invalidates_judgment_before_next_final(monkeypatch, second_text):
    """A ready burst skips partials but cannot submit while the next decode waits."""
    stream = _LocalEndpointStream(monkeypatch, second_text=second_text)
    task = stream.start()
    try:
        await stream.next_frame("ready")
        stream.send_audio(_endpoint_utterance())
        await stream.next_frame("final")
        await await_until(stream.first_judge_started)
        stream.send_audio(_endpoint_utterance())
        await await_until(stream.second_decode_started)
        stream.release_judge.set()
        await finished(_drain_until_idle(stream.endpoint), "endpoint idle")
        assert not any(frame["type"] == "endpoint" for frame in stream.frames)
        stream.release_second_decode.set()
        assert (await stream.next_frame("final"))["text"] == second_text
        await stream.next_frame("endpoint")
        assert len(stream.judgments) == 2
        assert "check the files" in stream.judgments[-1]
        if second_text:
            assert second_text in stream.judgments[-1]
    finally:
        await stream.cleanup(task)


@pytest.mark.asyncio
async def test_local_coalesced_next_speech_blocks_older_final(monkeypatch):
    """One feed can return a final AFTER already consuming the next live onset."""
    stream = _LocalEndpointStream(monkeypatch)
    task = stream.start()
    try:
        await stream.next_frame("ready")
        utterance = _endpoint_utterance()
        next_prefix = 32000  # One second, including confirmed speech.
        coalesced = utterance + utterance[:next_prefix]
        assert len(coalesced) < stt_stream._MAX_WS_MSG_SIZE
        stream.send_audio(coalesced, chunk_bytes=len(coalesced))
        await stream.next_frame("final")
        stream.release_judge.set()
        await finished(_drain_until_idle(stream.endpoint), "endpoint idle")
        assert stream.judgments == []
        assert not any(frame["type"] == "endpoint" for frame in stream.frames)
        stream.send_audio(utterance[next_prefix:])
        await await_until(stream.second_decode_started)
        stream.release_second_decode.set()
        await stream.next_frame("final")
        await stream.next_frame("endpoint")
        assert len(stream.judgments) == 1
        assert "with the latest changes" in stream.judgments[0]
    finally:
        await stream.cleanup(task)


@pytest.mark.asyncio
async def test_local_continued_silence_keeps_auto_submit_live(monkeypatch):
    """A hot mic continues sending silence throughout the semantic judgment."""
    stream = _LocalEndpointStream(monkeypatch)
    task = stream.start()
    try:
        await stream.next_frame("ready")
        stream.send_audio(_endpoint_utterance())
        await stream.next_frame("final")
        await await_until(stream.first_judge_started)
        received = stream.received
        stream.send_audio(bytes(32000))
        await stream.wait_received(received + 10)
        stream.release_judge.set()
        await stream.next_frame("endpoint")
        assert len(stream.judgments) == 1
    finally:
        await stream.cleanup(task)


@pytest.mark.asyncio
async def test_local_coalesced_empty_final_rechecks_once(monkeypatch):
    """Resolving an empty tail must not revive the older final's debounce task."""
    stream = _LocalEndpointStream(monkeypatch, second_text="")
    task = stream.start()
    try:
        await stream.next_frame("ready")
        coalesced = _endpoint_utterance(speech_seconds=0.8) * 2
        assert len(coalesced) < stt_stream._MAX_WS_MSG_SIZE
        stream.release_judge.set()
        stream.send_audio(coalesced, chunk_bytes=len(coalesced))
        await await_until(stream.second_decode_started)
        stream.release_second_decode.set()
        await stream.next_frame("final")
        assert (await stream.next_frame("final"))["text"] == ""
        await finished(_drain_until_idle(stream.endpoint), "endpoint idle")
        assert len(stream.judgments) == 1
        assert [frame for frame in stream.frames if frame["type"] == "endpoint"] == [
            {"type": "endpoint", "complete": True}
        ]
    finally:
        await stream.cleanup(task)


# ── endpoint=vad: a hands-free capture ends each utterance with no model ─────


@pytest.mark.asyncio
@pytest.mark.parametrize("endpointing", [False, True])
async def test_a_vad_stream_ends_each_local_utterance_with_no_model(monkeypatch, endpointing):
    """One stream, two utterances, two endpoint frames, and the judge never asked."""
    stream = _LocalEndpointStream(monkeypatch)
    stream.release_second_decode.set()
    task = stream.start(endpointing=endpointing, query={"endpoint": "vad"})
    try:
        await stream.next_frame("ready")
        stream.send_audio(_endpoint_utterance())
        assert (await stream.next_frame("final"))["text"] == "check the files"
        await stream.next_frame("endpoint")
        stream.send_audio(_endpoint_utterance())
        assert (await stream.next_frame("final"))["text"] == "with the latest changes"
        await stream.next_frame("endpoint")
        assert stream.judgments == []
        kinds = [frame["type"] for frame in stream.frames if frame["type"] in ("final", "endpoint")]
        assert kinds == ["final", "endpoint", "final", "endpoint"]
    finally:
        await stream.cleanup(task)


@pytest.mark.asyncio
async def test_a_vad_endpoint_ends_an_utterance_whose_final_lands_after_the_next_onset(
    monkeypatch,
):
    """A final that lands after the next utterance's sound was already heard still
    ends its own utterance, right after it and before the next one's words: the
    client must not take the two as one. That frame says the next one had begun;
    the next one's own frame, with nothing heard after it, does not."""
    stream = _LocalEndpointStream(monkeypatch)
    task = stream.start(endpointing=False, query={"endpoint": "vad"})
    try:
        await stream.next_frame("ready")
        utterance = _endpoint_utterance()
        next_prefix = 32000
        coalesced = utterance + utterance[:next_prefix]
        stream.send_audio(coalesced, chunk_bytes=len(coalesced))
        assert (await stream.next_frame("final"))["text"] == "check the files"
        assert (await stream.next_frame("endpoint")).get("next_began") is True
        stream.send_audio(utterance[next_prefix:])
        await await_until(stream.second_decode_started)
        stream.release_second_decode.set()
        assert (await stream.next_frame("final"))["text"] == "with the latest changes"
        assert "next_began" not in await stream.next_frame("endpoint")
        kinds = [frame["type"] for frame in stream.frames if frame["type"] in ("final", "endpoint")]
        assert kinds == ["final", "endpoint", "final", "endpoint"]
        assert stream.judgments == []
    finally:
        await stream.cleanup(task)


@pytest.mark.asyncio
async def test_a_vad_stream_ends_a_request_spoken_across_the_length_ceiling_once_quiet(
    monkeypatch,
):
    """The recogniser's length ceiling (two seconds here, two minutes in use) cuts
    a request the person is still speaking: the cut's final keeps its words, and
    the endpoint waits for the words after it and the quiet that ends them."""
    real = vad_mod.Endpointer

    def _two_second_ceiling(silence_ms=vad_mod.DEFAULT_SILENCE_MS, max_utterance_ms=2000):
        return real(silence_ms=silence_ms, max_utterance_ms=max_utterance_ms)

    monkeypatch.setattr(vad_mod, "Endpointer", _two_second_ceiling)
    monkeypatch.setattr(session_mod, "Endpointer", _two_second_ceiling)
    judges: list[stt_stream._VadEndpointer] = []
    vad_judge = stt_stream._VadEndpointer

    def _recorded_judge(*args, **kwargs):
        judges.append(vad_judge(*args, **kwargs))
        return judges[-1]

    monkeypatch.setattr(stt_stream, "_VadEndpointer", _recorded_judge)
    stream = _LocalEndpointStream(monkeypatch)
    stream.release_second_decode.set()
    task = stream.start(endpointing=False, query={"endpoint": "vad"})
    try:
        await stream.next_frame("ready")
        request = _endpoint_utterance(speech_seconds=2.8)
        # The room tone and the voice up to three frames past the ceiling: fewer
        # than an onset needs, so the capture VAD has not confirmed them yet.
        across = (2 * stt_stream.STREAM_SAMPLE_RATE_HZ + 3 * vad_mod.FRAME_SAMPLES) * 2
        stream.send_audio(request[:across], chunk_bytes=across)
        assert (await stream.next_frame("final"))["text"] == "check the files"
        await finished(_drain_until_idle(judges[0]), "endpoint idle")
        assert not any(frame["type"] == "endpoint" for frame in stream.frames)
        stream.send_audio(request[across:])
        assert (await stream.next_frame("final"))["text"] == "with the latest changes"
        await stream.next_frame("endpoint")
        kinds = [frame["type"] for frame in stream.frames if frame["type"] in ("final", "endpoint")]
        assert kinds == ["final", "final", "endpoint"]
    finally:
        await stream.cleanup(task)


def test_only_the_vad_start_option_builds_the_model_free_judge() -> None:
    cfg = KiroCrewConfig()
    cfg.stt.endpointing = True
    sessions = SimpleNamespace(app={"state": SimpleNamespace(sessions=object())})
    vad = SimpleNamespace(app={}, query={"endpoint": "vad"})
    other = SimpleNamespace(
        app={"state": SimpleNamespace(sessions=object())}, query={"endpoint": "x"}
    )
    ws = _fake_ws()
    assert isinstance(stt_stream._build_endpointer(ws, cfg, vad), stt_stream._VadEndpointer)
    assert isinstance(stt_stream._build_endpointer(ws, cfg, other), stt_stream._Endpointer)
    assert isinstance(stt_stream._build_endpointer(ws, cfg, sessions), stt_stream._Endpointer)
    cfg.stt.endpointing = False
    assert isinstance(stt_stream._build_endpointer(ws, cfg, vad), stt_stream._VadEndpointer)
    assert stt_stream._build_endpointer(ws, cfg, other) is None


@pytest.mark.asyncio
async def test_a_vad_judge_waits_out_the_silence_and_speech_cancels_it() -> None:
    ws = _fake_ws()
    ep = stt_stream._VadEndpointer(ws, silence_ms=0)
    ep.note_final("open the")
    ep.note_partial("open the door")
    await _drain(ep)
    ws.send_json.assert_not_awaited()
    ep.note_final("open the door")
    await _drain(ep)
    ws.send_json.assert_awaited_once_with({"type": "endpoint", "complete": True})
    # What was heard is spent: an empty local final after it ends nothing.
    ep.note_audio_final("")
    await ep.after_audio_final()
    await _drain(ep)
    assert ws.send_json.await_count == 1


@pytest.mark.asyncio
async def test_a_vad_judge_ends_a_silence_ended_local_final_while_the_decoder_lags() -> None:
    """Speech heard after the recogniser's silence is the next utterance's, so a
    decoder still behind it does not hold the frame this final owes, and the
    frame says that utterance had already begun."""
    ws = _fake_ws()
    ep = stt_stream._VadEndpointer(ws, silence_ms=0, can_submit=lambda: False)
    ep.note_audio_final("first part")
    ep.note_speech()
    await ep.after_audio_final()
    ws.send_json.assert_awaited_once_with(
        {"type": "endpoint", "complete": True, "next_began": True}
    )


@pytest.mark.asyncio
async def test_a_vad_judge_marks_no_next_utterance_when_the_decoder_has_caught_up() -> None:
    """With no speech confirmed past the final, the frame carries no mark."""
    ws = _fake_ws()
    ep = stt_stream._VadEndpointer(ws, silence_ms=0, can_submit=lambda: True)
    ep.note_audio_final("first part")
    await ep.after_audio_final()
    ws.send_json.assert_awaited_once_with({"type": "endpoint", "complete": True})


@pytest.mark.asyncio
async def test_a_vad_judge_says_where_in_the_stream_the_sound_of_the_words_begins() -> None:
    """From the first final whose words the frame ends, a cut one too, and once. Not from a
    later one where that one's place is not known."""
    ws = _fake_ws()
    ep = stt_stream._VadEndpointer(ws, silence_ms=0)
    ep.note_audio_final("", cut=True, began_at_ms=0)  # no words of it stay
    ep.note_audio_final("the first part", cut=True, began_at_ms=30_000)
    ep.note_audio_final("and the rest", began_at_ms=60_000)
    await ep.after_audio_final()
    ep.note_audio_final("next", began_at_ms=90_000)
    await ep.after_audio_final()
    ep.note_audio_final("of no known place", cut=True)
    ep.note_audio_final("and the rest", began_at_ms=120_000)
    await ep.after_audio_final()
    end = {"type": "endpoint", "complete": True}
    assert [call.args[0] for call in ws.send_json.await_args_list] == [
        {**end, "began_at_ms": 30_000},
        {**end, "began_at_ms": 90_000},
        end,
    ]


@pytest.mark.asyncio
async def test_a_voice_heard_too_softly_for_a_while_counts_from_its_first_sound(monkeypatch):
    """The local recogniser keeps a voice its detector does not hear, and gives all of its
    words once a louder one comes: the frame then says where the first of it was."""
    stream = _LocalEndpointStream(monkeypatch)
    stream.release_second_decode.set()
    task = stream.start(endpointing=False, query={"endpoint": "vad"})
    try:
        await stream.next_frame("ready")
        loud = _endpoint_utterance()
        room = np.random.default_rng(7).normal(0, 33, 20 * stt_stream.STREAM_SAMPLE_RATE_HZ)
        # A long line of the same voice, about 9 dB over the room.
        soft = np.frombuffer(_endpoint_utterance(speech_seconds=19.0), dtype="<i2")
        soft = (soft * 0.012 + room[: soft.size]).astype("<i2").tobytes()
        hush = room[: 2 * stt_stream.STREAM_SAMPLE_RATE_HZ].astype("<i2").tobytes()
        told = []
        for audio in (soft + loud, hush + loud, loud):
            stream.send_audio(audio, chunk_bytes=len(audio))
            await stream.next_frame("final")
            told.append((await stream.next_frame("endpoint")).get("began_at_ms"))
        # 32 bytes a ms, and the loud part opens with 300 ms of a quiet room: too little ahead
        # of the last speech to tell its place.
        place = len(soft + loud + hush) // 32 + 300
        assert told[0] == 0 and abs(told[1] - place) <= 60 and told[2] is None, (told, place)
    finally:
        await stream.cleanup(task)


@pytest.mark.asyncio
async def test_a_vad_judge_holds_a_cut_local_final_while_the_decoder_lags() -> None:
    """A final the length ceiling forced is not silence: its frame waits for the
    decoder as well as the quiet."""
    ws = _fake_ws()
    caught_up = False
    ep = stt_stream._VadEndpointer(ws, silence_ms=0, can_submit=lambda: caught_up)
    ep.note_audio_final("first part", cut=True)
    await ep.after_audio_final()
    await _drain(ep)
    ws.send_json.assert_not_awaited()
    caught_up = True
    ep.note_audio_final("", cut=True)
    await _drain(ep)
    ws.send_json.assert_awaited_once_with({"type": "endpoint", "complete": True})


@pytest.mark.asyncio
async def test_a_vad_judge_waits_silence_ms_after_a_final_and_none_after_a_local_one(
    monkeypatch,
) -> None:
    """A recogniser final can land at a short pause, so its frame waits
    ``stt.silence_ms``; a local final already waited it out, so its frame waits
    nothing more."""
    waited: list[float] = []

    async def _recorded_wait(delay: float) -> None:
        waited.append(delay)

    ws = _fake_ws()
    ep = stt_stream._VadEndpointer(ws, silence_ms=700)
    monkeypatch.setattr(ep, "_wait", _recorded_wait)
    ep.note_final("open the door")
    await _drain(ep)
    ep.note_audio_final("and the window")
    await ep.after_audio_final()
    await _drain(ep)
    assert waited == [0.7]
    assert ws.send_json.await_count == 2
