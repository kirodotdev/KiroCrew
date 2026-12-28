"""``recorder_peek``: the latency middleware never builds the recorder and never waits for it.

The first build holds the provider's lock for the whole build. The middleware runs on the
event loop before a response goes out, so it must answer at once while any thread builds,
and its own first call must hand the build to a worker.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.metrics import provider, provider_flush, recorder_peek
from kiro_crew.metrics.http_metrics import make_route_latency_middleware
from kiro_crew.metrics.recorder import MetricsRecorder
from kiro_crew.metrics.recorder_build import _Build
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.fixture
def unbuilt() -> Iterator[None]:
    """A process that has built no recorder, before and after."""
    provider.reset_for_testing()
    yield
    provider.reset_for_testing()


class _HeldBuild:
    """``provider._build_recorder``, held by the test until ``release``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.recorder = MetricsRecorder(None)
        self.threads: list[str] = []
        self.entered, self.release = threading.Event(), threading.Event()
        monkeypatch.setattr(provider, "_build_recorder", self._build)

    def _build(self) -> _Build:
        self.threads.append(threading.current_thread().name)
        self.entered.set()
        assert self.release.wait(FALLBACK_TIMEOUT_SECS), "the test never released the build"
        return _Build(self.recorder, None, True)


def _built() -> None:
    assert provider_flush.join_all(FALLBACK_TIMEOUT_SECS), "the first build never ended"


def test_the_first_call_hands_the_build_to_a_worker_and_answers_at_once(
    unbuilt: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _HeldBuild(monkeypatch)
    try:
        assert recorder_peek.recorder_if_built() is recorder_peek._NOTHING
        assert held.entered.wait(FALLBACK_TIMEOUT_SECS)
        # The worker now holds the provider's lock: a caller that takes it would wait.
        assert provider._lock.locked()
        with ThreadPoolExecutor(1) as other:
            again = other.submit(recorder_peek.recorder_if_built)
            assert again.result(FALLBACK_TIMEOUT_SECS) is recorder_peek._NOTHING
    finally:
        held.release.set()
    _built()
    assert held.threads == ["kirocrew-telemetry-first-build"]
    assert recorder_peek.recorder_if_built() is held.recorder


def test_it_does_not_wait_for_a_build_another_caller_started(
    unbuilt: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _HeldBuild(monkeypatch)
    with ThreadPoolExecutor(2) as pool:
        builder = pool.submit(provider.get_recorder)
        try:
            assert held.entered.wait(FALLBACK_TIMEOUT_SECS)
            peek = pool.submit(recorder_peek.recorder_if_built)
            assert peek.result(FALLBACK_TIMEOUT_SECS) is recorder_peek._NOTHING
        finally:
            held.release.set()
        assert builder.result(FALLBACK_TIMEOUT_SECS) is held.recorder
    _built()
    # The worker found the recorder built.
    assert len(held.threads) == 1


def test_a_build_that_fails_is_tried_again(unbuilt: None, monkeypatch: pytest.MonkeyPatch) -> None:
    built = _Build(MetricsRecorder(None), None, True)
    answers: list[object] = [RuntimeError("no"), built]

    def build() -> _Build:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        assert isinstance(answer, _Build)
        return answer

    monkeypatch.setattr(provider, "_build_recorder", build)
    for _ in range(2):
        assert recorder_peek.recorder_if_built() is recorder_peek._NOTHING
        _built()
    assert recorder_peek.recorder_if_built() is built.recorder


def test_a_thread_that_cannot_start_leaves_the_next_call_free_to_try(
    unbuilt: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _HeldBuild(monkeypatch)
    held.release.set()
    with monkeypatch.context() as patched:
        patched.setattr(provider_flush, "start_tracked", lambda _thread: False)
        assert recorder_peek.recorder_if_built() is recorder_peek._NOTHING
    assert recorder_peek.recorder_if_built() is recorder_peek._NOTHING
    _built()
    assert recorder_peek.recorder_if_built() is held.recorder


@pytest.mark.asyncio
async def test_a_response_goes_out_while_the_recorder_is_being_built(
    unbuilt: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _HeldBuild(monkeypatch)
    app = web.Application(middlewares=[make_route_latency_middleware()])

    async def hello(_request: web.Request) -> web.Response:
        return web.Response(text="hi")

    app.router.add_get("/", hello)
    try:
        async with TestClient(TestServer(app)) as client:
            for _ in range(3):
                response = await client.get("/")
                assert (response.status, await response.text()) == (200, "hi")
            assert not provider._ever_built
    finally:
        held.release.set()
    _built()
    assert held.threads == ["kirocrew-telemetry-first-build"]
