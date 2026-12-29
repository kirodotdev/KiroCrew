"""A model the idle sweep released mid-session must not freeze the live text.

`engine.idle_sweep_loop` releases the model once it sat unused for
`stt.idle_evict_secs` (0: at the next tick, mid-dictation), knowing nothing about
live sessions. Every cosmetic decode then answered ``""`` and was dropped, so the
live text stopped until the final re-prepared. Driven on the REAL `WhisperEngine`
(only its native `_build_model` is faked, and a build can be held open) with the
real `maybe_evict`; the session's cadence clock advances one second per read.
"""

from __future__ import annotations

import asyncio
import itertools
import threading
from types import SimpleNamespace

import numpy as np
import pytest
from stt_engine_helpers import _FakeModel

from kiro_crew.stt import engine as engine_mod
from kiro_crew.stt import models
from kiro_crew.stt import session as session_mod
from kiro_crew.stt import vad
from kiro_crew.testing.wait import async_wait_until

SR = vad.SAMPLE_RATE_HZ
CHUNK = SR // 10  # the browser's ~100 ms frame


def _speech(seconds: float) -> bytes:
    n = int(seconds * SR)
    t = np.arange(n, dtype=np.float32) / SR
    envelope = 0.5 + 0.5 * np.sin(2 * np.pi * 4.0 * t).astype(np.float32)
    wave = (0.3 * envelope * np.sin(2 * np.pi * 220.0 * t)).astype(np.float32)
    return (wave * 32767).astype("<i2").tobytes()


def _room_tone(seconds: float) -> bytes:
    rng = np.random.default_rng(99)
    n = int(seconds * SR)
    return ((rng.standard_normal(n) * 0.001).astype(np.float32) * 32767).astype("<i2").tobytes()


def _chunks(raw: bytes):
    step = CHUNK * 2
    for offset in range(0, len(raw), step):
        yield raw[offset : offset + step]


async def _feed(session, raw: bytes, *, settle: bool = True) -> list:
    """Feed *raw* chunk by chunk; with *settle*, let a started reload land in between,
    as the transport's own awaits do."""
    events = []
    for chunk in _chunks(raw):
        events += await session.feed(chunk)
        reload = getattr(session, "_reload", None)
        if settle and reload is not None:
            await asyncio.wait({reload})
    return [e for e in events if e.kind == session_mod.KIND_PARTIAL]


@pytest.fixture
def world(monkeypatch, tmp_path):
    """The real engine over the fake model, its loads, and builds to refuse or hold."""
    monkeypatch.setattr(engine_mod, "_engine", None)
    monkeypatch.setattr(engine_mod, "probe", lambda: engine_mod.Availability(True))
    monkeypatch.setattr(models, "models_dir", lambda: tmp_path)
    stub = tmp_path / "ggml-base.bin"
    stub.write_bytes(b"not a real model")
    monkeypatch.setattr(models, "is_present", lambda _model: stub.exists())

    async def _ensure(_model):
        return stub

    monkeypatch.setattr(models, "store", lambda: type("S", (), {"ensure": staticmethod(_ensure)})())
    w = SimpleNamespace(loads=[], refused=set(), holds={})
    fake = _FakeModel()

    def _build(key):
        w.loads.append(key)
        if key.language in w.holds:
            entered, release = w.holds.pop(key.language)
            entered.set()
            release.wait()
        if len(w.loads) in w.refused:
            raise RuntimeError("the weights would not load")
        return fake

    monkeypatch.setattr(engine_mod.WhisperEngine, "_build_model", staticmethod(_build))
    # 0 is the documented "release as soon as you stop speaking" setting.
    w.eng = engine_mod.WhisperEngine(idle_evict_secs=0)
    monkeypatch.setattr(engine_mod, "shared_engine", lambda **_kw: w.eng)
    clock = SimpleNamespace(monotonic=itertools.count(1000).__next__)  # never a sleep
    monkeypatch.setattr(session_mod, "time", clock)
    released: list[threading.Event] = []

    def _hold(language: str) -> threading.Event:
        """Hold the next *language* build open; answers the event set once it started."""
        entered, release = threading.Event(), threading.Event()
        w.holds[language] = (entered, release)
        released.append(release)
        return entered

    w.hold = _hold
    w.release = lambda: [event.set() for event in released]
    yield w
    w.release()


async def _talking_session() -> session_mod.LocalSession:
    session = session_mod.LocalSession(language="en", silence_ms=700, partial_interval_ms=100)
    assert await session.prepare() == []
    assert await _feed(session, _room_tone(0.3) + _speech(1.5)), "no partial before the sweep"
    return session


async def _sweep(eng) -> None:
    """One tick of `engine.idle_sweep_loop` while the speaker is still talking."""
    assert await eng.maybe_evict(), "the sweep did not release the model"
    assert eng.loaded_key is None


@pytest.mark.asyncio
async def test_partials_keep_coming_after_the_idle_sweep_releases_the_model(world):
    session = await _talking_session()
    await _sweep(world.eng)
    partials = await _feed(session, _speech(2.0))
    assert partials, "the live text froze: 2 s of speech after the idle release produced 0 partials"
    assert partials[-1].text == "hello world"
    final = await session.finish()
    assert (final.kind, final.text) == (session_mod.KIND_FINAL, "hello world")
    # The reload is paid once either way (the final paid it on main); the fix
    # only moves it to the first partial that finds nothing resident.
    assert len(world.loads) == 2, f"expected the first load plus one reload, got {len(world.loads)}"


@pytest.mark.asyncio
async def test_feed_never_waits_for_the_reload(world):
    """Audio keeps draining while the model loads: a slow load cannot back the socket up."""
    session = await _talking_session()
    await _sweep(world.eng)
    entered = world.hold("en")
    assert await _feed(session, _speech(0.1), settle=False) == []
    await async_wait_until(
        entered.is_set, describe=lambda: "no reload started"
    )  # the load is held open
    feeding = asyncio.ensure_future(_feed(session, _speech(3.0), settle=False))
    await async_wait_until(feeding.done, describe=lambda: "feed() waited for the model load")
    assert feeding.result() == []
    world.release()
    assert await _feed(session, _speech(1.0)), "no partial once the reload landed"
    assert (await session.finish()).text == "hello world"
    assert len(world.loads) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("reload", ["held", "failed"])
async def test_the_phrase_stays_bounded_while_the_model_is_away(world, reload):
    """A phrase cut while the model is away leaves the live text as on main, so a slow
    or failed reload never leaves one long decode for the feed loop to wait on."""
    session = await _talking_session()
    await _sweep(world.eng)
    if reload == "held":
        entered = world.hold("en")
        await _feed(session, _speech(0.1), settle=False)
        await async_wait_until(entered.is_set, describe=lambda: "no reload started")
    else:
        world.refused.add(2)
    assert await _feed(session, _speech(10.0), settle=reload == "failed") == []
    phrase_secs = session._buffers.phrase_samples / SR
    assert phrase_secs < session_mod.MAX_PHRASE_SECS, f"the phrase grew to {phrase_secs:.1f} s"
    world.release()
    if reload == "held":
        assert await _feed(session, _speech(1.0)), "no partial once the reload landed"
    assert (await session.finish()).text == "hello world"
    assert len(world.loads) == (2 if reload == "held" else 3)


@pytest.mark.asyncio
async def test_a_phrase_committed_after_the_release_stays_in_the_live_text(world):
    session = await _talking_session()
    await _sweep(world.eng)
    # A pause long enough to commit the phrase, too short to end the utterance.
    texts = [p.text for p in await _feed(session, _speech(1.5) + _room_tone(0.3) + _speech(1.0))]
    assert "hello world hello world" in texts, texts
    assert len(world.loads) == 2


@pytest.mark.asyncio
async def test_two_live_sessions_share_one_reload(world):
    first, second = await _talking_session(), await _talking_session()
    await _sweep(world.eng)
    chunk = _speech(0.1)
    await asyncio.gather(first.feed(chunk), second.feed(chunk))
    assert await _feed(first, _speech(1.0)) and await _feed(second, _speech(1.0))
    assert (
        len(world.loads) == 2
    ), f"expected one reload for both sessions, got {len(world.loads) - 1}"


@pytest.mark.asyncio
@pytest.mark.parametrize("in_flight", [False, True], ids=["loaded", "loading"])
async def test_another_callers_model_is_left_to_the_final(world, in_flight):
    """No swap war: a reload never replaces a model another caller loaded, or is loading."""
    session = await _talking_session()
    await _sweep(world.eng)
    entered = world.hold("fr") if in_flight else None
    other = asyncio.ensure_future(world.eng.ensure_loaded("base", "fr"))  # another language
    if entered is not None:
        await async_wait_until(entered.is_set)
        await _feed(session, _speech(0.1), settle=False)
        assert session._reload is not None, "the feed started no reload"
        await async_wait_until(
            lambda: bool(world.eng._load_lock._waiters),
            describe=lambda: "the reload never queued behind the 'fr' load",
        )
        world.release()
    assert (await other).ok
    await _feed(session, _speech(1.0))
    assert [key.language for key in world.loads] == ["en", "fr"]
    assert (await session.finish()).text == "hello world"
    # The final's single retry, unchanged.
    assert [key.language for key in world.loads] == ["en", "fr", "en"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["stop_partials", "cancel"])
async def test_a_session_that_ends_during_the_reload(world, ending):
    session = await _talking_session()
    await _sweep(world.eng)
    entered = world.hold("en")
    await _feed(session, _speech(0.1), settle=False)
    await async_wait_until(entered.is_set, describe=lambda: "no reload started")
    getattr(session, ending)()  # a stop frame, or the socket going away, mid-load
    world.release()
    assert await _feed(session, _speech(1.0)) == []
    if ending == "stop_partials":
        # The queued audio drains to the final on the model the reload brought back.
        assert (await session.finish()).text == "hello world"
    else:
        # A cancelled session sends no final; the next sweep tick releases its reload.
        assert await world.eng.maybe_evict()
    assert len(world.loads) == 2


@pytest.mark.asyncio
async def test_a_failed_reload_waits_for_the_next_utterance(world):
    session = await _talking_session()
    await _sweep(world.eng)
    world.refused.add(2)
    assert await _feed(session, _speech(2.0)) == []
    assert len(world.loads) == 2, f"expected one reload attempt, got {len(world.loads) - 1}"
    # The pause ends the utterance; the final's own retry, as on main.
    await _feed(session, _room_tone(1.0))
    assert len(world.loads) == 3
    await _sweep(world.eng)
    assert await _feed(session, _speech(1.5)), "the next utterance did not reload"
    assert len(world.loads) == 4
