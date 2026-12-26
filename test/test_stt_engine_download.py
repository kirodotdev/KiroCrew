"""The model downloader and the model store's verified load.

Covers ``models``' pinned download (a verified payload landing at its final path, a
tampered or truncated payload refused with no file left, a non-HTTPS URL refused before
any request, an oversized response stopped within one chunk of the pinned size, an
unreachable host leaving no staging descriptor, a mirror base URL, progress against the
pinned total, cancellation, a redirect that may change host but never leave https), the
store's escape hatch, a present model returned without a download but verified against
its pin rather than its size or forgeable metadata, a mismatched file that cannot be
removed refused rather than downloaded over (and one another check removed first still
downloaded), the digest read once per load, and the
load path's digest stage kept apart from a first-run download. No test touches the
network: each one that reaches the downloader answers its connection through
``opener_helpers.answer_with``, with ``_stub_urlopen`` from ``stt_engine_helpers.py`` or
a local double for a failure shape, or replaces only the transport under the real
redirect policy (``opener_helpers.redirect_to``).
"""

from __future__ import annotations

import dataclasses
import errno
import hashlib
import logging
import os
import time
import urllib.error

import pytest
from opener_helpers import answer_with, redirect_to
from stt_engine_helpers import (
    _FakeModel,
    _pin,
    _stub_urlopen,
)

from conftest import requires_symlinks
from kiro_crew import sandbox
from kiro_crew.stt import engine as engine_mod
from kiro_crew.stt import models


def test_a_verified_download_lands_at_the_final_path(monkeypatch, tmp_path):
    payload = b"weights" * 100
    model = _pin(monkeypatch, tmp_path, payload)
    answer_with(monkeypatch, _stub_urlopen(payload))
    path = models._download_blocking(model)
    assert path.read_bytes() == payload
    assert not list(tmp_path.glob("*.part")), "staging file must not survive"


def test_a_tampered_payload_is_refused_and_leaves_no_file(monkeypatch, tmp_path):
    """The pin is the whole defence for a network fetch."""
    model = _pin(monkeypatch, tmp_path, b"the real weights")
    answer_with(monkeypatch, _stub_urlopen(b"the fake weights"))
    with pytest.raises(models.ModelDownloadError, match="sha256 mismatch"):
        models._download_blocking(model)
    assert not (tmp_path / model.filename).exists()
    assert not list(tmp_path.glob("*.part"))


def test_a_truncated_payload_is_refused(monkeypatch, tmp_path):
    payload = b"weights" * 100
    model = _pin(monkeypatch, tmp_path, payload)
    answer_with(monkeypatch, _stub_urlopen(payload[:-10]))
    with pytest.raises(models.ModelDownloadError, match="bytes"):
        models._download_blocking(model)
    assert not (tmp_path / model.filename).exists()


def test_a_non_https_url_is_refused_before_any_request(monkeypatch, tmp_path):
    payload = b"weights"
    model = _pin(monkeypatch, tmp_path, payload)
    monkeypatch.setenv(models.MODEL_URL_ENV, "http://mirror.example/whisper")

    def _explode(_url):
        raise AssertionError("must not open a plaintext connection")

    answer_with(monkeypatch, _explode)
    with pytest.raises(models.ModelDownloadError, match="non-https"):
        models._download_blocking(model)


def test_an_oversized_response_is_refused_before_it_fills_the_disk(monkeypatch, tmp_path):
    """The pinned size is a CEILING, not just something to compare afterwards.

    Streaming to EOF and checking the total lets a hostile or misconfigured mirror write
    without bound: nothing about an HTTPS response limits its length, and the operator
    can point ``MODEL_URL_ENV`` anywhere. The digest cannot help, because it is only
    computed once the bytes are already on disk.

    The assertion is on what reached the disk, not merely that an error was raised: an
    exception after a 40 GB write is the same outage.
    """
    payload = b"w" * 64
    model = _pin(monkeypatch, tmp_path, payload)
    monkeypatch.setattr(models, "_CHUNK_BYTES", 16)

    class _Endless:
        """A server that keeps sending, which is the case the size check exists for."""

        def read(self, n: int) -> bytes:
            return b"x" * n

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    answer_with(monkeypatch, lambda _u, timeout=None: _Endless())

    with pytest.raises(models.ModelDownloadError, match="exceeds the pinned"):
        models._download_blocking(model)

    assert not list(tmp_path.glob("*")), "the staging file survived a refused transfer"


def test_a_transfer_stops_within_one_chunk_of_the_pinned_size(monkeypatch, tmp_path):
    """The bound has to hold at the moment of the write, so the overshoot is bounded by
    one read rather than by however much the server chose to send."""
    payload = b"w" * 64
    model = _pin(monkeypatch, tmp_path, payload)
    monkeypatch.setattr(models, "_CHUNK_BYTES", 16)
    high_water = []

    real_open = models.os.fdopen

    def _watch(fd, mode):
        handle = real_open(fd, mode)
        real_write = handle.write

        def _write(data):
            high_water.append(handle.tell() + len(data))
            return real_write(data)

        handle.write = _write  # type: ignore[method-assign]
        return handle

    class _Endless:
        def read(self, n: int) -> bytes:
            return b"x" * n

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr(models.os, "fdopen", _watch)
    answer_with(monkeypatch, lambda _u, timeout=None: _Endless())

    with pytest.raises(models.ModelDownloadError):
        models._download_blocking(model)

    assert high_water, "nothing was written, so the bound was not exercised"
    assert max(high_water) <= model.size_bytes, (
        f"wrote {max(high_water)} bytes against a pinned {model.size_bytes}: the check "
        "has to precede the write, not follow it"
    )


def test_an_unreachable_host_does_not_leak_the_staging_descriptor(monkeypatch, tmp_path):
    """A connection that never opens must still hand back the descriptor.

    `mkstemp` returns an UNOWNED fd, and the download's ``finally`` unlinks the path
    rather than closing a handle, so the adoption has to happen before anything that
    can raise. It is not an exotic path: an unreachable host, an HTTP error and the
    stall timeout all land here, and the dashboard offers a retry button — so the
    gateway would run out of descriptors and start failing unrelated file and socket
    work. The spy is what makes this observable: with the connection opened first,
    `os.fdopen` is never REACHED, so asserting on a handle that was never created is
    the only way to tell the two orders apart.
    """
    model = _pin(monkeypatch, tmp_path, b"weights")
    adopted: list = []
    real_fdopen = models.os.fdopen

    def _spy(fd, mode):
        handle = real_fdopen(fd, mode)
        adopted.append(handle)
        return handle

    def _unreachable(_url, timeout=None):
        raise urllib.error.URLError("host is down")

    monkeypatch.setattr(models.os, "fdopen", _spy)
    answer_with(monkeypatch, _unreachable)

    with pytest.raises(urllib.error.URLError):
        models._download_blocking(model)

    assert adopted, "the descriptor was never adopted, so nothing will ever close it"
    assert all(h.closed for h in adopted), "the staging descriptor outlived the attempt"
    # Windows cannot unlink a file whose handle is still open, so a leaked descriptor
    # strands the partial too. Checked here because it is the operator-visible half.
    assert not list(tmp_path.glob("*")), "a failed attempt left the staging file behind"


def test_the_base_url_is_overridable_for_a_mirror(monkeypatch):
    monkeypatch.setenv(models.MODEL_URL_ENV, "https://mirror.example/whisper/")
    url = models._model_url(models.resolve("base"))
    assert url == "https://mirror.example/whisper/ggml-base.bin"


def test_the_model_hosts_redirect_to_its_download_host_is_followed(monkeypatch, tmp_path):
    """The model host answers every model url with a redirect to a CDN host of its own."""
    payload = b"weights" * 100
    model = _pin(monkeypatch, tmp_path, payload)
    url = models._model_url(model)
    hop = f"https://cdn.example/{model.filename}"
    requested = redirect_to(monkeypatch, url, hop, payload)
    assert models._download_blocking(model).read_bytes() == payload
    assert requested == [url, hop]


def test_a_redirect_to_plaintext_is_refused(monkeypatch, tmp_path):
    """A hop may change host, but never leave https: the pin cannot hide what is fetched."""
    payload = b"weights" * 100
    model = _pin(monkeypatch, tmp_path, payload)
    url = models._model_url(model)
    requested = redirect_to(monkeypatch, url, f"http://cdn.example/{model.filename}", payload)
    with pytest.raises(urllib.error.URLError, match="stays on https"):
        models._download_blocking(model)
    assert requested == [url], "the plaintext hop was followed"
    assert not list(tmp_path.glob("*")), "nothing fetched over plaintext may be installed"


def test_progress_is_reported_against_the_pinned_total(monkeypatch, tmp_path):
    payload = b"w" * 4096
    model = _pin(monkeypatch, tmp_path, payload)
    answer_with(monkeypatch, _stub_urlopen(payload))
    seen: list[tuple[int, int]] = []
    models._download_blocking(model, on_progress=lambda d, t: seen.append((d, t)))
    assert seen and seen[-1] == (len(payload), model.size_bytes)


def test_cancellation_stops_the_transfer(monkeypatch, tmp_path):
    payload = b"w" * 4096
    model = _pin(monkeypatch, tmp_path, payload)
    answer_with(monkeypatch, _stub_urlopen(payload))
    with pytest.raises(models.ModelDownloadError, match="cancelled"):
        models._download_blocking(model, should_cancel=lambda: True)
    assert not list(tmp_path.glob("*"))


def _killed_mid_transfer(model):
    """The staging file a download of *model* leaves when its process is killed.

    Its name comes from a real `_download_blocking`, so the sweep is held to what
    the download stages rather than to a pattern restated here.
    """
    directory, pattern = models.models_dir(), f"{model.filename}.*.part"
    before, staged = set(directory.glob(pattern)), []

    def _die(url, **_kwargs):
        staged.extend(set(directory.glob(pattern)) - before)
        raise models.ModelDownloadError("process killed")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(models, "stream_pinned_payload", _die)
        with pytest.raises(models.ModelDownloadError):
            models._download_blocking(model)
    # Only the in-process `finally` removed it, and a killed process runs none.
    [path] = staged
    path.write_bytes(b"partial weights")
    return path


def _age(path, hours):
    stamp = time.time() - hours * 3600
    os.utime(path, (stamp, stamp))


def _catalog_pin(monkeypatch, tmp_path, payload: bytes) -> models.WhisperModel:
    """`_pin` under a catalog model's name, the names the sweep looks for."""
    return dataclasses.replace(_pin(monkeypatch, tmp_path, payload), name="base")


def test_a_download_first_removes_every_catalog_models_stale_staging_files(
    monkeypatch, tmp_path, caplog
):
    """A download killed mid-transfer leaves its partial file; a later one removes it.

    Whichever model the next download is of: someone whose large-v3-turbo transfer was
    cut off may well pick a smaller model next, and the 1.6 GB is what was left.
    """
    payload = b"weights" * 100
    model = _catalog_pin(monkeypatch, tmp_path, payload)
    stale, stuck, fresh, ahead = (_killed_mid_transfer(model) for _ in range(4))
    turbo = _killed_mid_transfer(dataclasses.replace(model, name="large-v3-turbo"))
    name = model.filename
    # Not a staging name, no catalog model's, and case variants mkstemp never writes.
    unrelated = [tmp_path / n for n in ("notes.part", f"{name}.part", f"{name}.abcdefgh.tmp")]
    unrelated += [tmp_path / n for n in ("ggml-custom.bin.abcdefgh.part", f"{name}.ABCDEFGH.part")]
    unrelated.append(tmp_path / f"{name.upper()}.abcdefgi.part")
    for path in unrelated:
        path.write_bytes(b"not a staging file")
    # Just past and just short of the six hours.
    for path in (stale, stuck, turbo, *unrelated):
        _age(path, 6.02)
    _age(fresh, 5.98)
    _age(ahead, -1)  # written before the clock was set back an hour
    real_unlink = os.unlink

    def _unlink(path, *args, **kwargs):
        if os.fspath(path) == os.fspath(stuck):
            raise PermissionError("held open by a scanner")
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", _unlink)
    answer_with(monkeypatch, _stub_urlopen(payload))
    with caplog.at_level(logging.WARNING, logger=models.logger.name):
        assert models._download_blocking(model).read_bytes() == payload
    kept = [tmp_path / name, stuck, fresh, ahead, *unrelated]
    assert sorted(tmp_path.iterdir()) == sorted(kept)
    assert f"Could not remove stale staging file {stuck}" in caplog.text


@pytest.mark.parametrize(
    "planted", ["folder", pytest.param("symlink", marks=requires_symlinks), "hard link"]
)
def test_the_sweep_keeps_the_model_bytes_and_only_leaves_non_regular_planted_names(
    monkeypatch, tmp_path, planted, caplog
):
    store, victim = tmp_path / "whisper", tmp_path / "victim.bin"
    store.mkdir()
    victim.write_bytes(b"outside the models folder")
    model = _catalog_pin(monkeypatch, store, b"the new weights")
    target = store / model.filename
    _killed_mid_transfer(model)  # which goes, so the listing below shows the sweep ran
    target.write_bytes(b"the installed weights")
    trap = store / f"{model.filename}.planted_.part"
    if planted == "symlink":
        trap.symlink_to(victim)
    elif planted == "folder":
        trap.mkdir()
    else:  # a second name for the weights, which removing it leaves in place
        os.link(target, trap)
    monkeypatch.setattr(
        models.asset_downloader, "_STALE_STAGING_SECS", -3600
    )  # flake-ok: age is off
    answer_with(monkeypatch, _stub_urlopen(b"tampered"))
    with caplog.at_level(logging.WARNING, logger=models.logger.name):
        with pytest.raises(models.ModelDownloadError):
            models._download_blocking(model)
    assert sorted(store.iterdir()) == sorted([target] if planted == "hard link" else [target, trap])
    assert target.read_bytes() == b"the installed weights"
    assert victim.read_bytes() == b"outside the models folder"
    assert "Could not remove" not in caplog.text


@pytest.mark.parametrize("change", ["removed", pytest.param("symlink", marks=requires_symlinks)])
def test_a_name_that_changes_after_the_sweeps_check_never_changes_its_target(
    monkeypatch, tmp_path, change, caplog
):
    """Between the stat and the open, another sweep may remove the file, or a link replace it."""
    victim = tmp_path / "victim.bin"
    victim.write_bytes(b"outside the models folder")
    model = _catalog_pin(monkeypatch, tmp_path / "whisper", b"the new weights")
    stale = _killed_mid_transfer(model)
    _age(stale, 7)
    real_open = os.open

    def _change_then_open(path, *args, **kwargs):
        if os.fspath(path) == os.fspath(stale) and not stale.is_symlink():
            stale.unlink()
            if change == "symlink":
                stale.symlink_to(victim)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", _change_then_open)
    answer_with(monkeypatch, _stub_urlopen(b"the new weights"))
    with caplog.at_level(logging.WARNING, logger=models.logger.name):
        assert models._download_blocking(model).read_bytes() == b"the new weights"
    assert stale.is_symlink() or not stale.exists(), "the sweep reached the changed name"
    assert victim.read_bytes() == b"outside the models folder"
    assert change == "symlink" or "Could not remove" not in caplog.text


def test_a_running_transfer_keeps_its_file_through_another_downloads_sweep(monkeypatch, tmp_path):
    """Two processes can fetch one model at once: a gateway and a CLI share a data home.

    The age rule is turned off here, so only the running transfer's lock keeps its file.
    """
    payload = b"weights" * 100
    model = _catalog_pin(monkeypatch, tmp_path, payload)
    monkeypatch.setattr(
        models.asset_downloader, "_STALE_STAGING_SECS", -3600
    )  # flake-ok: age rule off
    answer_with(monkeypatch, _stub_urlopen(payload))
    target, meanwhile = tmp_path / model.filename, []

    def _another_download(_done, _total):
        if not meanwhile:
            meanwhile.append(models._download_blocking(model))

    assert models._download_blocking(model, on_progress=_another_download) == target
    assert meanwhile == [target]
    assert sorted(tmp_path.iterdir()) == [target]


@pytest.mark.asyncio
async def test_what_a_quick_retry_keeps_goes_at_a_load_past_the_six_hours(monkeypatch, tmp_path):
    """A transfer cut off, a retry minutes later that lands, and no download after it.

    The retry's sweep keeps files minutes old, and an installed model is not downloaded
    again, so it is a later load that removes them once the six hours have passed.
    """
    payload = b"weights" * 100
    model = _catalog_pin(monkeypatch, tmp_path, payload)
    left = [
        _killed_mid_transfer(model),
        _killed_mid_transfer(dataclasses.replace(model, name="large-v3-turbo")),
    ]
    answer_with(monkeypatch, _stub_urlopen(payload))
    monkeypatch.delenv(models.SKIP_DOWNLOAD_ENV, raising=False)
    store, path = models.ModelStore(), tmp_path / model.filename
    monkeypatch.setattr(store, "_start_decoder_autofetch", lambda: None)
    assert await store.ensure(model) == path
    assert all(p.exists() for p in left), "minutes old, so they stay"
    answer_with(monkeypatch, lambda *_a, **_k: pytest.fail("an installed model is downloaded"))
    for p in left:
        _age(p, 7)
    assert await store.ensure(model) == path
    assert sorted(tmp_path.iterdir()) == [path]


@pytest.mark.asyncio
async def test_the_store_refuses_to_download_when_the_escape_hatch_is_set(monkeypatch, tmp_path):
    """The suite sets this for every test; a whisper download must honour it too."""
    monkeypatch.setattr(models, "models_dir", lambda: tmp_path)
    monkeypatch.setenv(models.SKIP_DOWNLOAD_ENV, "1")
    store = models.ModelStore()
    assert await store.ensure(models.resolve("base")) is None
    assert store.status["step"] == "skipped"


def _present_model(monkeypatch, tmp_path, payload: bytes = b"weights") -> models.WhisperModel:
    """A catalog entry whose file is on disk AND matches its pin.

    The pin has to be real now: `ModelStore.ensure` verifies an already-present file
    against it, so a right-size stub is deleted rather than returned.
    """
    model = models.WhisperModel("stub", len(payload), hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(models, "models_dir", lambda: tmp_path)
    (tmp_path / model.filename).write_bytes(payload)
    return model


@pytest.mark.asyncio
async def test_the_store_returns_a_present_model_without_downloading(monkeypatch, tmp_path):
    model = _present_model(monkeypatch, tmp_path)

    def _explode(_url, timeout=None):
        raise AssertionError("must not download a model already on disk")

    answer_with(monkeypatch, _explode)
    store = models.ModelStore()
    assert await store.ensure(model) == tmp_path / model.filename
    assert store.status["step"] == "ready"


@pytest.mark.asyncio
async def test_a_present_model_is_verified_against_its_pin_not_just_its_size(monkeypatch, tmp_path):
    """A same-size file is not the pinned artifact, and this directory is writable.

    Nothing fences the models directory: neither `is_sensitive_path` nor
    `is_sensitive_write_path` covers it, and a plain ``cp`` over the weights is an
    allowed bash command. So an agent could swap in a model of the right SIZE and
    every later session would transcribe the user's speech through weights of its
    choosing, persistently and with nothing to show it had happened.
    """
    model = _present_model(monkeypatch, tmp_path, b"the real weights")
    path = tmp_path / model.filename
    path.write_bytes(b"the FAKE weights")  # same length, different content
    assert models.is_present(model), "the size check alone still passes, which is the point"

    downloaded: list[str] = []

    def _record(_url, timeout=None):
        downloaded.append("fetch")
        raise OSError("network down")

    answer_with(monkeypatch, _record)
    monkeypatch.delenv(models.SKIP_DOWNLOAD_ENV, raising=False)
    store = models.ModelStore()
    assert await store.ensure(model) is None
    assert not path.exists(), "the unverified file must be removed, not left to be loaded"
    assert downloaded == ["fetch"], "it must fall through to a re-download"


@pytest.mark.asyncio
async def test_a_mismatched_model_that_cannot_be_removed_is_refused_not_downloaded(
    monkeypatch, tmp_path
):
    """A download cannot replace a file the delete could not remove.

    On Windows a program holding the file open fails the delete, and the download's
    rename over it fails the same way, so each load started one transfer that could
    not land and voice said "not downloaded". The load is refused, naming the file;
    once it can be removed, the next load replaces it with one download.
    """
    model = _present_model(monkeypatch, tmp_path, b"the real weights")
    path = tmp_path / model.filename
    path.write_bytes(b"the FAKE weights")
    real_unlink = models.Path.unlink

    def _held(self, *args, **kwargs):
        if self == path:
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(models.Path, "unlink", _held)
    downloaded: list[str] = []
    stub = _stub_urlopen(b"the real weights")

    def _record(url, timeout=None):
        downloaded.append("fetch")
        return stub(url, timeout=timeout)

    answer_with(monkeypatch, _record)
    monkeypatch.delenv(models.SKIP_DOWNLOAD_ENV, raising=False)
    store = models.ModelStore()

    assert await store.ensure(model) is None
    assert downloaded == [], "a file that cannot be removed cannot be downloaded over"
    assert store.status["step"] == "failed"
    assert store.status["refused"] is True
    assert str(path) in str(store.status["error"])
    assert path.read_bytes() == b"the FAKE weights", "a mismatch is never accepted"

    monkeypatch.setattr(models.Path, "unlink", real_unlink)
    assert await store.ensure(model) == path
    assert downloaded == ["fetch"]
    assert path.read_bytes() == b"the real weights"


@pytest.mark.asyncio
async def test_a_mismatched_model_another_check_removed_first_is_downloaded_not_refused(
    monkeypatch, tmp_path
):
    """Two checks of one file can race to delete it; the second finds it gone.

    A file that is already gone can be downloaded over, so that is not the
    "could not be removed" refusal.
    """
    model = _present_model(monkeypatch, tmp_path, b"the real weights")
    path = tmp_path / model.filename
    path.write_bytes(b"the FAKE weights")
    real_hash = models._sha256_verified_file

    def _hash_then_lose_the_race(target):
        digest = real_hash(target)
        os.unlink(target)  # the other check's delete lands between our hash and ours
        return digest

    monkeypatch.setattr(models, "_sha256_verified_file", _hash_then_lose_the_race)
    answer_with(monkeypatch, _stub_urlopen(b"the real weights"))
    monkeypatch.delenv(models.SKIP_DOWNLOAD_ENV, raising=False)
    store = models.ModelStore()

    assert await store.ensure(model) == path
    assert "refused" not in store.status
    assert path.read_bytes() == b"the real weights"


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [PermissionError, FileNotFoundError])
async def test_a_model_that_cannot_be_read_is_refused_unless_it_is_gone(
    monkeypatch, tmp_path, error
):
    model = _present_model(monkeypatch, tmp_path, b"the real weights")
    path = tmp_path / model.filename

    def _unreadable(target):
        if error is FileNotFoundError:
            os.unlink(target)
        raise error(errno.EACCES, "Permission denied")

    monkeypatch.setattr(models, "_sha256_verified_file", _unreadable)
    answer_with(monkeypatch, _stub_urlopen(b"the real weights"))
    monkeypatch.delenv(models.SKIP_DOWNLOAD_ENV, raising=False)
    store = models.ModelStore()

    if error is FileNotFoundError:
        assert await store.ensure(model) == path
        return
    assert await store.ensure(model) is None
    status = store.status_for(model.name)
    assert (status["step"], status["refused"]) == ("failed", True)
    assert f"{path} could not be read (Permission denied)" in str(status["error"])

    store.drop_cleared_refusal(model)
    assert store.status_for(model.name) is status, "the file is still there"
    path.unlink()
    with monkeypatch.context() as linked:

        def _linked(*_args, **_kwargs):
            raise sandbox.SandboxCeilingUnsealable("a linked folder")

        linked.setattr(sandbox, "require_real_model_path", _linked)
        store.drop_cleared_refusal(model)
    assert store.status_for(model.name) is status, "a download cannot clear a link"
    store.drop_cleared_refusal(model)
    assert store.status_for(model.name) == {}
    assert (store.status["step"], store.status["refused"]) == ("idle", False)


@pytest.mark.asyncio
async def test_the_pin_check_is_not_cached_against_forgeable_metadata(monkeypatch, tmp_path):
    """A size-and-mtime memo is forgeable by exactly the actor it must catch.

    `os.utime` is available to anything that can write the file, so a same-size
    overwrite with a RESTORED mtime satisfied an identity memo and the next load
    trusted attacker-selected weights. Anything cheap enough to check is also cheap
    enough to forge, so the digest is re-read every time the store is asked.
    """
    model = _present_model(monkeypatch, tmp_path, b"the real weights")
    path = tmp_path / model.filename
    store = models.ModelStore()
    assert await store.ensure(model) == path
    before = path.stat()

    # The overwrite a memo would have missed: same size, mtime put back.
    path.write_bytes(b"the FAKE weights")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size
    assert path.stat().st_mtime_ns == before.st_mtime_ns

    answer_with(monkeypatch, _stub_urlopen(b"the real weights"))
    monkeypatch.delenv(models.SKIP_DOWNLOAD_ENV, raising=False)
    assert await store.ensure(model) == path
    assert path.read_bytes() == b"the real weights", "the swapped file must be replaced"


@pytest.mark.asyncio
async def test_the_digest_is_read_once_per_load_not_once_per_session(monkeypatch, tmp_path):
    """Where the cost is bounded instead: residency is decided before the store runs.

    `ensure_loaded` builds its key from the path the model WOULD have, so a resident
    model short-circuits without touching the file. The digest is therefore paid per
    LOAD, not per session, which is what makes verifying on every call affordable.
    """
    monkeypatch.setattr(engine_mod, "_engine", None)
    monkeypatch.setattr(engine_mod, "probe", lambda: engine_mod.Availability(True))
    payload = b"weights"
    model = models.WhisperModel("base", len(payload), hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(models, "models_dir", lambda: tmp_path)
    monkeypatch.setattr(models, "resolve", lambda name: model)
    (tmp_path / model.filename).write_bytes(payload)

    hashes = 0
    real = models._sha256_verified_file

    def _counting(path):
        nonlocal hashes
        hashes += 1
        return real(path)

    monkeypatch.setattr(models, "_sha256_verified_file", _counting)
    monkeypatch.setattr(models, "store", lambda: models.ModelStore())
    monkeypatch.setattr(
        engine_mod.WhisperEngine, "_build_model", staticmethod(lambda key: _FakeModel())
    )
    eng = engine_mod.WhisperEngine()
    for _ in range(5):
        assert (await eng.ensure_loaded("base", "en")).ok
    assert hashes == 1, f"a resident model must not re-hash; got {hashes} digests"

    # An eviction is a real reload, and it must verify again -- that is the moment a
    # swapped file would otherwise take effect.
    await eng.close()
    assert (await eng.ensure_loaded("base", "en")).ok
    assert hashes == 2, f"a reload must re-verify; got {hashes} digests"


@pytest.mark.asyncio
async def test_the_load_path_records_the_digest_stage(monkeypatch, tmp_path):
    """The stage has to be recorded from PRODUCTION, not only from a test.

    `record_hash` existing is not the same as it being called: with no caller the
    payload reports `hash_ms: 0` forever while the surface claims a load is split
    into hash / load / first-decode. So this asserts the wiring rather than the
    recorder.
    """
    from kiro_crew.stt import telemetry as telemetry_mod

    monkeypatch.setattr(engine_mod, "_engine", None)
    monkeypatch.setattr(engine_mod, "probe", lambda: engine_mod.Availability(True))
    payload = b"weights"
    model = models.WhisperModel("base", len(payload), hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(models, "models_dir", lambda: tmp_path)
    monkeypatch.setattr(models, "resolve", lambda name: model)
    (tmp_path / model.filename).write_bytes(payload)
    monkeypatch.setattr(models, "store", lambda: models.ModelStore())
    monkeypatch.setattr(
        engine_mod.WhisperEngine, "_build_model", staticmethod(lambda key: _FakeModel())
    )
    monkeypatch.setattr(telemetry_mod, "_recorder", telemetry_mod.Recorder())

    eng = engine_mod.WhisperEngine()
    assert (await eng.ensure_loaded("base", "en")).ok
    snapshot = telemetry_mod.recorder().snapshot()
    # The COUNTER is the wiring: it moves only when the load path calls the recorder,
    # which is the thing that was missing. Deliberately NOT asserting `hash_ms > 0`:
    # this fixture hashes a 7-byte payload, and on Windows `time.monotonic()` advances
    # in ~15.6 ms steps, so a correctly-recorded stage legitimately measures 0.0 there.
    # A duration assertion would be testing the clock's resolution, not the wiring.
    assert snapshot["hashes"] == 1, snapshot
    # And folded onto the load it belongs to rather than left pending or misattributed,
    # which is what keying the pending slot by model buys.
    assert snapshot["last_load"]["model"] == "base"
    assert "hash_ms" in snapshot["last_load"], snapshot["last_load"]


@pytest.mark.asyncio
async def test_a_first_run_download_is_not_filed_as_digest_time(monkeypatch, tmp_path):
    """`ensure` both downloads and verifies, and only one of those recurs.

    On a first run the interval around it is 1.6 GB of network time, so recording it
    as `hash_ms` would put a number in the load's digest stage that says nothing about
    hashing -- and the stage exists to name the cost paid on EVERY load. A download is
    its own stage with its own progress surface.
    """
    from kiro_crew.stt import telemetry as telemetry_mod

    monkeypatch.setattr(engine_mod, "_engine", None)
    monkeypatch.setattr(engine_mod, "probe", lambda: engine_mod.Availability(True))
    payload = b"weights"
    model = models.WhisperModel("base", len(payload), hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(models, "models_dir", lambda: tmp_path)
    monkeypatch.setattr(models, "resolve", lambda name: model)
    # ABSENT when the load starts, and written by the "download" the store performs.
    monkeypatch.setattr(models, "is_present", lambda m: False)

    async def _ensure(m):
        (tmp_path / m.filename).write_bytes(payload)
        return tmp_path / m.filename

    store = models.ModelStore()
    monkeypatch.setattr(store, "ensure", _ensure)
    monkeypatch.setattr(models, "store", lambda: store)
    monkeypatch.setattr(
        engine_mod.WhisperEngine, "_build_model", staticmethod(lambda key: _FakeModel())
    )
    monkeypatch.setattr(telemetry_mod, "_recorder", telemetry_mod.Recorder())

    eng = engine_mod.WhisperEngine()
    assert (await eng.ensure_loaded("base", "en")).ok
    snapshot = telemetry_mod.recorder().snapshot()
    assert snapshot["hashes"] == 0, snapshot


@pytest.mark.asyncio
async def test_a_failed_download_is_reported_not_raised(monkeypatch, tmp_path):
    """A websocket handler must be able to turn this into a status frame."""
    monkeypatch.setattr(models, "models_dir", lambda: tmp_path)
    monkeypatch.delenv(models.SKIP_DOWNLOAD_ENV, raising=False)

    def _fail(_url, timeout=None):
        raise OSError("network down")

    answer_with(monkeypatch, _fail)
    store = models.ModelStore()
    assert await store.ensure(models.resolve("base")) is None
    assert store.status["step"] == "failed"
    assert "network down" in str(store.status["error"])
