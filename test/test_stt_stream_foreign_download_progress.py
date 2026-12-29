"""A dictation socket relays only its own model's download.

The model store's shown ``status`` follows whichever transfer is running, and
``POST /api/stt/prepare`` can fetch a model that is not selected yet. A local session
waiting on its own model must not relay that other transfer's bytes as its own; each
poll sends ``preparing`` in their place. Counted: the status frames the real
``/api/ws/stt`` handler sends before ``ready`` while a stub store reports one scripted
status per poll, then an idle one.
"""

from __future__ import annotations

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer
from stt_stream_helpers import _cfg, _make_app, _recv_json

from kiro_crew import stt

OWN = stt.resolve_model("base")
OTHER = stt.resolve_model("large-v3-turbo")
PREPARING = (stt.STAGE_PREPARING, 0)
OWN_BYTES = (stt.STAGE_DOWNLOADING, OWN.size_bytes)


def _status(model: stt.WhisperModel, step: str = stt.STAGE_DOWNLOADING, n: int = 1) -> dict:
    done = n * 10**6 if step == stt.STAGE_DOWNLOADING else 0
    return {
        "step": step,
        "model": model.name,
        "downloaded_bytes": done,
        "total_bytes": model.size_bytes,
        "error": "",
    }


class _Session:
    """``stt.LocalSession`` stand-in whose ``prepare`` ends once the store was polled enough."""

    def __init__(self, gate: asyncio.Event, pending_load) -> None:
        self._gate = gate
        self.pending_load = pending_load
        self.ended = False
        self.has_pending_audio = False

    def pending_download(self):
        return None

    async def prepare(self) -> list:
        # flake-ok: parks until the stub store's poll count opens the gate
        await self._gate.wait()
        return []

    async def feed(self, raw_int16: bytes, *, allow_partial=True) -> list:
        return []

    async def finish(self):
        self.ended = True
        return stt.SttEvent(stt.KIND_FINAL, text="")

    def cancel(self) -> None:
        self.ended = True

    def stop_partials(self) -> None:
        pass


_FOREIGN = [_status(OTHER, n=n) for n in (1, 2, 3)]
_OWN_FETCH = [_status(OWN, n=1), _status(OWN, n=2), _status(OWN, step="ready")]
_IDLE = _status(OWN, step="ready")
# (the selected model; statuses, one per poll; whether a load is pending at poll n
# (0 = the pre-check); the (stage, total_bytes) of every status frame before `ready`)
_CASES = {
    "foreign-while-own-loads": ("base", _FOREIGN, lambda n: True, [PREPARING] * 4),
    "foreign-while-own-missing": ("base", _FOREIGN, lambda n: False, [PREPARING] * 3),
    "foreign-then-own-then-load": (
        "base",
        _FOREIGN[:2] + _OWN_FETCH,
        lambda n: n >= 5,
        [PREPARING, PREPARING, OWN_BYTES, OWN_BYTES, PREPARING],
    ),
    "own-fetch-as-on-main": (
        "base",
        _OWN_FETCH,
        lambda n: n >= 3,
        [OWN_BYTES, OWN_BYTES, PREPARING],
    ),
    "own-fetch-after-announced-load": (
        "base",
        _OWN_FETCH,
        lambda n: n in (0, 3),
        [PREPARING, OWN_BYTES, OWN_BYTES, PREPARING],
    ),
    "own-fetch-selected-by-alias": (
        "turbo",
        [_status(OTHER, n=1), _status(OTHER, n=2), _status(OTHER, step="ready")],
        lambda n: n >= 3,
        [(stt.STAGE_DOWNLOADING, OTHER.size_bytes)] * 2 + [PREPARING],
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "selected, statuses, pending_at, expected", _CASES.values(), ids=_CASES.keys()
)
async def test_a_socket_relays_only_its_own_models_transfer(
    monkeypatch, selected, statuses, pending_at, expected
):
    from kiro_crew.dashboard import stt_stream

    gate = asyncio.Event()
    polls = {"n": 0}

    class _Store:
        @property
        def status(self):
            polls["n"] += 1
            if polls["n"] >= len(statuses):
                gate.set()
            return statuses[polls["n"] - 1] if polls["n"] <= len(statuses) else _IDLE

    monkeypatch.setattr(stt, "model_store", lambda: _Store())
    monkeypatch.setattr(stt_stream, "_MODEL_PROGRESS_INTERVAL_SECS", 0)
    monkeypatch.setattr(
        "kiro_crew.dashboard.stt_stream.KiroCrewConfig.load",
        classmethod(lambda cls: _cfg(provider="local", model=selected)),
    )
    monkeypatch.setattr("kiro_crew.dashboard.stt_stream.check_origin", lambda r, require: True)
    monkeypatch.setattr(
        stt, "LocalSession", lambda **kwargs: _Session(gate, lambda: pending_at(polls["n"]))
    )

    async with TestClient(TestServer(_make_app())) as client:
        ws = await client.ws_connect("/api/ws/stt")
        frames = []
        while (frame := await _recv_json(ws))["type"] != "ready":
            frames.append(frame)
        await ws.send_str('{"type":"stop"}')
        await ws.close()

    assert polls["n"] >= len(statuses), polls
    assert [(f["stage"], f["total_bytes"]) for f in frames] == expected, frames
