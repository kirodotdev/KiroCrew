"""A cancelled voice model download does not leave its status stuck at downloading.

The download itself is pinned in ``test_stt_engine_download.py``.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from kiro_crew.stt import models


@pytest.mark.asyncio
async def test_a_cancelled_download_ends_failed_and_stays_failed(monkeypatch) -> None:
    monkeypatch.delenv(models.SKIP_DOWNLOAD_ENV, raising=False)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()  # set from the worker thread, awaited on the loop
    release = threading.Event()
    report: list = []

    def _blocking_download(_model, on_progress, on_complete=None):
        report.append(on_progress)
        on_progress(10, 100)
        loop.call_soon_threadsafe(started.set)
        release.wait(timeout=30)
        on_progress(20, 100)  # the thread outlives the cancelled caller
        raise RuntimeError("stopped by the test")

    store = models.ModelStore()

    async def _absent(_model):
        return None, False

    monkeypatch.setattr(store, "_accept_existing_or_refuse", _absent)
    monkeypatch.setattr(models, "_download_blocking", _blocking_download)
    model = SimpleNamespace(name="base", size_bytes=100)

    task = asyncio.create_task(store.ensure(model))
    await asyncio.wait_for(started.wait(), 30)
    assert store.status["step"] == "downloading"

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    try:
        assert store.status["step"] == "failed"
        assert store.status["error"] == "download cancelled"
    finally:
        release.set()

    # Late progress from the still-running thread must not bring "downloading" back.
    report[0](30, 100)
    assert store.status["step"] == "failed"


@pytest.mark.asyncio
async def test_an_orphaned_download_that_finishes_reports_ready(monkeypatch) -> None:
    # A cancel sets "failed", but the worker thread cannot be cancelled and keeps
    # going. When it lands the verified file, the status must flip to "ready" rather
    # than staying "failed" until the next ensure() accepts the file on disk.
    monkeypatch.delenv(models.SKIP_DOWNLOAD_ENV, raising=False)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()  # set from the worker thread, awaited on the loop
    release = threading.Event()  # let the thread finish only after the cancel landed
    completed = asyncio.Event()  # set (on the loop) once the thread ran on_complete

    def _blocking_download(_model, on_progress, on_complete=None):
        on_progress(10, 100)
        loop.call_soon_threadsafe(started.set)
        release.wait(timeout=30)  # the thread outlives the cancelled caller
        # The real _download_blocking lands the verified file, then calls this.
        if on_complete is not None:
            on_complete()
        loop.call_soon_threadsafe(completed.set)
        return "/models/ggml-base.bin"

    store = models.ModelStore()

    async def _absent(_model):
        return None, False

    monkeypatch.setattr(store, "_accept_existing_or_refuse", _absent)
    monkeypatch.setattr(models, "_download_blocking", _blocking_download)
    model = SimpleNamespace(name="base", size_bytes=100)

    task = asyncio.create_task(store.ensure(model))
    await asyncio.wait_for(started.wait(), 30)
    assert store.status["step"] == "downloading"

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert store.status["step"] == "failed"
    assert store.status["error"] == "download cancelled"

    # The orphaned thread now finishes the transfer and lands the file.
    release.set()
    await asyncio.wait_for(completed.wait(), 30)

    # The model is present, so its status reports "ready", not "failed".
    assert store.status["step"] == "ready"
    assert store.status["model"] == "base"
    assert store.status["error"] == ""


@pytest.mark.asyncio
async def test_orphaned_completion_does_not_clobber_a_newer_attempts_failure(monkeypatch) -> None:
    # A cancel releases the store lock; a second ensure() for a DIFFERENT model
    # then fails. When the first (orphaned) worker finishes, its "ready" must not
    # land over the second attempt's "failed" -- a later attempt owns the display.
    monkeypatch.delenv(models.SKIP_DOWNLOAD_ENV, raising=False)
    loop = asyncio.get_running_loop()
    first_started = asyncio.Event()
    release_first = threading.Event()
    first_completed = asyncio.Event()

    def _first(_model, on_progress, on_complete=None):
        loop.call_soon_threadsafe(first_started.set)
        release_first.wait(timeout=30)
        if on_complete is not None:
            on_complete()  # the orphaned worker lands the file
        loop.call_soon_threadsafe(first_completed.set)
        return "/models/ggml-base.bin"

    def _second(_model, on_progress, on_complete=None):
        raise RuntimeError("second model failed")

    store = models.ModelStore()

    async def _absent(_model):
        return None, False

    monkeypatch.setattr(store, "_accept_existing_or_refuse", _absent)

    monkeypatch.setattr(models, "_download_blocking", _first)
    task = asyncio.create_task(store.ensure(SimpleNamespace(name="base", size_bytes=100)))
    await asyncio.wait_for(first_started.wait(), 30)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert store.status["step"] == "failed"

    # A second, different download runs under a fresh token and fails.
    monkeypatch.setattr(models, "_download_blocking", _second)
    assert await store.ensure(SimpleNamespace(name="small", size_bytes=200)) is None
    assert store.status["step"] == "failed"
    assert store.status["model"] == "small"

    # Now the orphaned first worker finishes. Its "ready" must NOT overwrite the
    # second attempt's failure.
    release_first.set()
    await asyncio.wait_for(first_completed.wait(), 30)
    assert store.status["step"] == "failed"
    assert store.status["model"] == "small"


@pytest.mark.asyncio
async def test_completion_just_before_cancel_still_reports_ready(monkeypatch) -> None:
    # The worker lands the file and runs on_complete BEFORE the awaiting caller is
    # cancelled. The cancel must then report "ready" (the model is installed),
    # not "failed".
    monkeypatch.delenv(models.SKIP_DOWNLOAD_ENV, raising=False)
    loop = asyncio.get_running_loop()
    completed_in_thread = asyncio.Event()
    let_thread_return = threading.Event()

    def _blocking_download(_model, on_progress, on_complete=None):
        # Complete first, then signal the loop, then block so the cancel lands
        # while this attempt has already completed but ensure() has not resumed.
        if on_complete is not None:
            on_complete()
        loop.call_soon_threadsafe(completed_in_thread.set)
        let_thread_return.wait(timeout=30)
        return "/models/ggml-base.bin"

    store = models.ModelStore()

    async def _absent(_model):
        return None, False

    monkeypatch.setattr(store, "_accept_existing_or_refuse", _absent)
    monkeypatch.setattr(models, "_download_blocking", _blocking_download)

    task = asyncio.create_task(store.ensure(SimpleNamespace(name="base", size_bytes=100)))
    await asyncio.wait_for(completed_in_thread.wait(), 30)
    # The file has landed; the caller is cancelled before ensure() resumes.
    task.cancel()
    let_thread_return.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    # The model is installed, so the status reports "ready", not "failed".
    assert store.status["step"] == "ready"
    assert store.status["model"] == "base"


@pytest.mark.asyncio
async def test_orphaned_completion_does_not_clobber_a_non_download_status(monkeypatch) -> None:
    # After a cancel, the next ensure() may resolve through a NON-download path
    # (a model already on disk, a custom model, or an aliased-file refusal), which
    # writes status via _set without starting a download. The orphaned first
    # worker's "ready" must not land over that status either -- a non-download
    # write takes ownership of the display by claiming a fresh token.
    monkeypatch.delenv(models.SKIP_DOWNLOAD_ENV, raising=False)
    loop = asyncio.get_running_loop()
    first_started = asyncio.Event()
    release_first = threading.Event()
    first_completed = asyncio.Event()

    def _first(_model, on_progress, on_complete=None):
        loop.call_soon_threadsafe(first_started.set)
        release_first.wait(timeout=30)
        if on_complete is not None:
            on_complete()
        loop.call_soon_threadsafe(first_completed.set)
        return "/models/ggml-base.bin"

    store = models.ModelStore()

    async def _absent(_model):
        return None, False

    monkeypatch.setattr(store, "_accept_existing_or_refuse", _absent)
    monkeypatch.setattr(models, "_download_blocking", _first)
    task = asyncio.create_task(store.ensure(SimpleNamespace(name="base", size_bytes=100)))
    await asyncio.wait_for(first_started.wait(), 30)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert store.status["step"] == "failed"

    # A second ensure() resolves through a non-download path: the file is already
    # on disk and accepted. _accept_existing_or_refuse returns it, which calls
    # _set(step="ready", model="small") without a download.
    async def _accept_small(_model):
        store._set(step="ready", model="small", total=200)
        return "/models/ggml-small.bin", False

    monkeypatch.setattr(store, "_accept_existing_or_refuse", _accept_small)
    assert await store.ensure(SimpleNamespace(name="small", size_bytes=200)) is not None
    assert store.status["model"] == "small"

    # The orphaned base worker finishes; its "ready" must not clobber "small".
    release_first.set()
    await asyncio.wait_for(first_completed.wait(), 30)
    assert store.status["model"] == "small"
    assert store.status["step"] == "ready"


@pytest.mark.asyncio
async def test_a_non_download_write_does_not_cut_off_a_live_download(monkeypatch) -> None:
    # A live (NOT cancelled) download is in flight. A concurrent ensure() for a
    # different model resolves through a non-download path (a model on disk) and
    # writes status via _set. That must NOT fence the live download off from the
    # status: its progress and terminal result still have to be reportable.
    monkeypatch.delenv(models.SKIP_DOWNLOAD_ENV, raising=False)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    other_written = threading.Event()  # the concurrent non-download _set has landed

    def _blocking_download(_model, on_progress, on_complete=None):
        on_progress(10, 100)
        loop.call_soon_threadsafe(started.set)
        release.wait(timeout=30)
        # A different model's non-download write landed WHILE we were downloading
        # and NOT cancelled; our later progress + success must still report.
        on_progress(50, 100)
        if on_complete is not None:
            on_complete()
        return "/models/ggml-large.bin"

    store = models.ModelStore()

    async def _absent(_model):
        return None, False

    monkeypatch.setattr(store, "_accept_existing_or_refuse", _absent)
    monkeypatch.setattr(models, "_download_blocking", _blocking_download)

    task = asyncio.create_task(store.ensure(SimpleNamespace(name="large", size_bytes=100)))
    await asyncio.wait_for(started.wait(), 30)
    assert store.status["step"] == "downloading"
    assert store.status["model"] == "large"

    # A concurrent non-download write for a DIFFERENT, on-disk model. The live
    # download was never abandoned, so this must leave its token alone.
    store._set(step="ready", model="base", total=200)
    other_written.set()

    # Release the live download; its progress then success must reach the status.
    release.set()
    path = await asyncio.wait_for(task, 30)
    assert path == "/models/ggml-large.bin"
    assert store.status["step"] == "ready"
    assert store.status["model"] == "large"


_PATH = "/models/ggml-base.bin"


def _gated_store(monkeypatch, loop):
    """A store whose first transfer of "base" blocks on a gate, ticks once, then lands."""
    monkeypatch.delenv(models.SKIP_DOWNLOAD_ENV, raising=False)
    store = models.ModelStore()
    gate = SimpleNamespace(
        started=asyncio.Event(),  # set from the worker thread, awaited on the loop
        checked=asyncio.Event(),  # the retry ran its first existence check
        completed=asyncio.Event(),  # the thread ran on_complete
        in_check=asyncio.Event(),  # the retry is re-checking the landed file
        release=threading.Event(),
        after_complete=threading.Event(),
        hold_check=None,  # an asyncio.Event the landed re-check parks on, if set
        retrying=False,
        landed=False,
        fail=False,
        calls=0,
        decoder_fetches=0,
        tick_status=None,
        transfer=None,
        retry=None,
    )
    gate.after_complete.set()

    def _park(event: threading.Event, what: str) -> None:
        if not event.wait(timeout=30):
            raise TimeoutError(f"the test never released {what}")

    def _blocking_download(_model, on_progress, on_complete=None):
        gate.calls += 1
        if gate.calls > 1:
            return _PATH
        loop.call_soon_threadsafe(gate.started.set)
        _park(gate.release, "the first transfer")
        on_progress(50, 100)
        gate.tick_status = dict(store.status)
        if gate.fail:
            raise RuntimeError("transfer failed")
        gate.landed = True
        if on_complete is not None:
            on_complete()
        loop.call_soon_threadsafe(gate.completed.set)
        _park(gate.after_complete, "the landed transfer")
        return _PATH

    async def _on_disk(_model):
        if gate.retrying:
            gate.checked.set()
        if not gate.landed:
            return None, False
        if gate.hold_check is not None:
            gate.in_check.set()
            await gate.hold_check.wait()
        store._set(step="ready", model="base", total=100)  # as _accept_existing does
        return _PATH, False

    def _decoder_fetch() -> None:
        gate.decoder_fetches += 1

    monkeypatch.setattr(store, "_accept_existing_or_refuse", _on_disk)
    monkeypatch.setattr(store, "_start_decoder_autofetch", _decoder_fetch)
    monkeypatch.setattr(models, "_download_blocking", _blocking_download)
    return store, gate


def _running_transfer(store):
    """The store's running transfer of "base", or None (also for a store without one)."""
    return getattr(store, "_transfers", {}).get("base", (0, None))[1]


async def _cancel_then_park_a_retry(store, gate, between=None):
    """Cancel the first caller, then start a retry and keep it once it has decided.

    *between*, if given, runs after the cancel and before the retry. The retry runs
    from its first existence check to its first real suspension before this wakes,
    so by then it has started a transfer or joined the first.
    """
    model = SimpleNamespace(name="base", size_bytes=100)
    first = asyncio.create_task(store.ensure(model))
    await asyncio.wait_for(gate.started.wait(), 30)
    gate.transfer = _running_transfer(store)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    if between is not None:
        between()
    gate.retrying = True
    gate.retry = asyncio.create_task(store.ensure(model))
    await asyncio.wait_for(gate.checked.wait(), 30)


async def _settle(gate) -> None:
    """Release every park, then end the retry and the first transfer."""
    gate.release.set()
    gate.after_complete.set()
    if gate.hold_check is not None:
        gate.hold_check.set()
    pending = [t for t in (gate.retry, gate.transfer) if t is not None]
    for task in pending:
        if task is gate.retry and not task.done():
            task.cancel()
    await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), 30)


@pytest.mark.asyncio
async def test_a_retry_after_a_cancel_joins_the_running_transfer(monkeypatch) -> None:
    store, gate = _gated_store(monkeypatch, asyncio.get_running_loop())
    try:
        await _cancel_then_park_a_retry(store, gate)
        assert store.status["step"] == "downloading"
        gate.release.set()
        path = await asyncio.wait_for(gate.retry, 30)
    finally:
        await _settle(gate)
    assert gate.calls == 1
    assert path == _PATH
    assert gate.tick_status["step"] == "downloading"
    assert gate.tick_status["downloaded_bytes"] == 50
    assert store.status["step"] == "ready"
    assert gate.decoder_fetches == 1


@pytest.mark.asyncio
async def test_a_retry_joins_a_transfer_that_a_later_status_write_fenced_out(
    monkeypatch,
) -> None:
    store, gate = _gated_store(monkeypatch, asyncio.get_running_loop())

    def _other_model_on_disk() -> None:
        store._set(step="ready", model="small", total=200)

    try:
        await _cancel_then_park_a_retry(store, gate, between=_other_model_on_disk)
        assert store.status["step"] == "downloading"
        assert store.status["model"] == "base"
        gate.release.set()
        path = await asyncio.wait_for(gate.retry, 30)
    finally:
        await _settle(gate)
    assert gate.calls == 1
    assert path == _PATH
    assert gate.tick_status["step"] == "downloading"
    assert gate.tick_status["model"] == "base"
    assert gate.tick_status["downloaded_bytes"] == 50
    assert store.status["step"] == "ready"
    assert store.status["model"] == "base"
    assert gate.decoder_fetches == 1


@pytest.mark.asyncio
async def test_a_retry_after_a_cancelled_transfer_fails_starts_a_new_one(monkeypatch) -> None:
    store, gate = _gated_store(monkeypatch, asyncio.get_running_loop())
    gate.fail = True
    try:
        await _cancel_then_park_a_retry(store, gate)
        gate.release.set()
        path = await asyncio.wait_for(gate.retry, 30)
    finally:
        await _settle(gate)
    assert gate.calls == 2
    assert path == _PATH
    assert store.status["step"] == "ready"
    assert gate.decoder_fetches == 1


@pytest.mark.asyncio
async def test_a_cancelled_retry_hands_the_transfer_back(monkeypatch) -> None:
    store, gate = _gated_store(monkeypatch, asyncio.get_running_loop())
    try:
        await _cancel_then_park_a_retry(store, gate)
        gate.retry.cancel()
        with pytest.raises(asyncio.CancelledError):
            await gate.retry
        assert store.status["step"] == "failed"
        assert store.status["error"] == "download cancelled"
    finally:
        await _settle(gate)
    assert gate.calls == 1
    assert store.status["step"] == "ready"
    assert gate.decoder_fetches == 1


@pytest.mark.asyncio
async def test_a_retry_cancelled_between_landing_and_return_reports_ready(monkeypatch) -> None:
    store, gate = _gated_store(monkeypatch, asyncio.get_running_loop())
    gate.after_complete.clear()
    try:
        await _cancel_then_park_a_retry(store, gate)
        gate.release.set()
        await asyncio.wait_for(gate.completed.wait(), 30)
        gate.retry.cancel()
        with pytest.raises(asyncio.CancelledError):
            await gate.retry
    finally:
        await _settle(gate)
    assert gate.calls == 1
    assert store.status["step"] == "ready"
    assert _running_transfer(store) is None
    assert gate.decoder_fetches == 1


@pytest.mark.asyncio
async def test_a_retry_cancelled_while_checking_the_landed_file_reports_ready(
    monkeypatch,
) -> None:
    store, gate = _gated_store(monkeypatch, asyncio.get_running_loop())
    gate.hold_check = asyncio.Event()
    try:
        await _cancel_then_park_a_retry(store, gate)
        gate.release.set()
        await asyncio.wait_for(gate.in_check.wait(), 30)
        gate.retry.cancel()
        with pytest.raises(asyncio.CancelledError):
            await gate.retry
    finally:
        await _settle(gate)
    assert gate.calls == 1
    assert store.status["step"] == "ready"
    assert gate.decoder_fetches == 1


@pytest.mark.asyncio
async def test_an_orphaned_transfer_that_lands_with_no_retry_starts_the_decoder_fetch(
    monkeypatch,
) -> None:
    store, gate = _gated_store(monkeypatch, asyncio.get_running_loop())
    first = asyncio.create_task(store.ensure(SimpleNamespace(name="base", size_bytes=100)))
    try:
        await asyncio.wait_for(gate.started.wait(), 30)
        gate.transfer = _running_transfer(store)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert gate.decoder_fetches == 0
    finally:
        await _settle(gate)
    assert store.status["step"] == "ready"
    assert gate.decoder_fetches == 1
