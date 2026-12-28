"""The stage timings never show one model's decodes as another model's.

The Settings speech card reads ``timings.last_final`` as the cost of the last
dictation on the model it names, and a decode sample carries no model. So a load of
another model drops the old decodes, and a snapshot for a selection nothing has
loaded yet shows none of them, while the model that ran them reads as before.
"""

from __future__ import annotations

import hashlib

import numpy as np
import pytest

from kiro_crew.stt import engine as engine_mod
from kiro_crew.stt import models, telemetry

_TURBO, _BASE = "large-v3-turbo", "base"


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> telemetry.Recorder:
    fresh = telemetry.Recorder()
    monkeypatch.setattr(telemetry, "_recorder", fresh)
    return fresh


def _final(wall_ms: float, audio_ms: float = 11_000.0) -> telemetry.DecodeSample:
    return telemetry.DecodeSample(
        kind=telemetry.KIND_FINAL, audio_ms=audio_ms, wall_ms=wall_ms, rtf=wall_ms / audio_ms
    )


def _decode_figures(snap: dict) -> tuple:
    keys = ("decodes", "last_final", "last_decode", "partials", "partials_aborted")
    return tuple(snap[k] for k in keys)


_NONE = ([], None, None, 0, 0)


def test_loading_another_model_drops_the_old_decodes_and_keeps_the_counts(recorder):
    recorder.record_hash(_TURBO, 5_480.0)
    recorder.record_load(_TURBO, 1_624_555_275, 540.0)
    for _ in range(5):
        recorder.record_decode(_final(12_000.0))
    recorder.record_hash(_BASE, 110.0)
    recorder.record_load(_BASE, 147_951_465, 90.0)

    snap = recorder.snapshot()
    assert snap["last_load"]["model"] == _BASE
    assert _decode_figures(snap) == _NONE
    # Lifetime counts, not this model's.
    assert (snap["loads"], snap["hashes"]) == (2, 2)
    recorder.record_decode(_final(650.0))
    assert [d["wall_ms"] for d in recorder.snapshot()["decodes"]] == [650.0]


def test_reloading_the_same_model_keeps_its_decodes(recorder):
    """An idle eviction and reload of the same weights is not a model change."""
    recorder.record_load(_BASE, 147_951_465, 90.0)
    recorder.record_decode(_final(650.0))
    recorder.record_load(_BASE, 147_951_465, 85.0)
    assert recorder.snapshot()["last_final"]["wall_ms"] == 650.0


def test_a_selection_nothing_has_loaded_shows_no_decode(recorder):
    """A Settings switch loads nothing, so ``last_load`` still names the old model."""
    recorder.record_load(_TURBO, 1_624_555_275, 540.0)
    recorder.record_decode(_final(12_000.0))

    switched = recorder.snapshot(_BASE)
    assert _decode_figures(switched) == _NONE
    assert switched["last_load"]["model"] == _TURBO
    assert recorder.snapshot(_TURBO) == recorder.snapshot()
    assert recorder.snapshot()["last_final"]["wall_ms"] == 12_000.0


class _FakeSegment:
    text = "hello world"


class _FakeModel:
    def transcribe(self, pcm, abort_callback=None, **_kw):
        return [_FakeSegment()]


@pytest.mark.asyncio
async def test_the_engine_s_model_switch_leaves_no_old_decode(monkeypatch, tmp_path, recorder):
    """Through the real engine: dictate on one model, load another, read the timings."""
    monkeypatch.setattr(engine_mod, "_engine", None)
    monkeypatch.setattr(engine_mod, "probe", lambda: engine_mod.Availability(True))
    monkeypatch.setattr(models, "models_dir", lambda: tmp_path)
    catalog = {}
    for name in (_TURBO, _BASE):
        payload = name.encode()
        catalog[name] = models.WhisperModel(name, len(payload), hashlib.sha256(payload).hexdigest())
        (tmp_path / catalog[name].filename).write_bytes(payload)
    monkeypatch.setattr(models, "resolve", lambda name: catalog[name])
    monkeypatch.setattr(models, "store", lambda: models.ModelStore())
    monkeypatch.setattr(
        engine_mod.WhisperEngine, "_build_model", staticmethod(lambda key: _FakeModel())
    )

    eng = engine_mod.WhisperEngine()
    one_second = np.zeros(16_000, dtype=np.float32)
    try:
        assert (await eng.ensure_loaded(_TURBO, "en")).ok
        for _ in range(3):
            await eng.decode(one_second, kind=telemetry.KIND_FINAL)
        assert len(recorder.snapshot()["decodes"]) == 3

        assert (await eng.ensure_loaded(_BASE, "en")).ok
        snap = recorder.snapshot()
        assert snap["last_load"]["model"] == _BASE
        assert _decode_figures(snap) == _NONE
        await eng.decode(one_second, kind=telemetry.KIND_FINAL)
        assert len(recorder.snapshot()["decodes"]) == 1
    finally:
        await eng.close()
