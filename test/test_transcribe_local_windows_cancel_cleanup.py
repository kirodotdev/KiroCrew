"""A transcription cancelled mid-read still removes its temp clip on Windows.

Cancelling the awaiting task ends ``asyncio.to_thread(_pcm_from_wav, ...)`` at once
while the worker thread keeps reading, so the caller's cleanup deletes the file the
worker still holds. A CRT open (the builtin ``open`` that ``wave.open`` calls for a
path) grants no delete sharing, so on Windows that delete fails with ``WinError 32``
and the file stays. ``_WindowsDeletes`` reproduces that rule on any host: a delete of
a file held by a CRT open raises the sharing violation, and an open through
``platform_compat.open_file_for_shared_read`` (which grants delete sharing) holds
nothing.
"""

from __future__ import annotations

import asyncio
import builtins
import os
import threading
import wave
from pathlib import Path

import pytest

from kiro_crew import stt, transcribe_ffmpeg, transcribe_local
from kiro_crew.testing.wait import async_wait_until


def _clip(path: Path) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(stt.SAMPLE_RATE_HZ)
        wav.writeframes(b"\x00\x00" * 1600)


class _WindowsDeletes:
    """Refuse ``os.unlink`` of a path a CRT open still holds, as Windows does."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
        self._path = os.path.normcase(os.path.abspath(path))
        self.crt_holds = 0
        real_open, real_unlink = builtins.open, os.unlink

        deletes = self

        class _CrtHandle:
            """A CRT file object that releases its hold when closed."""

            def __init__(self, fh) -> None:  # type: ignore[no-untyped-def]
                self._fh = fh

            def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
                return getattr(self._fh, name)

            def close(self) -> None:
                if not self._fh.closed:
                    deletes.crt_holds -= 1
                self._fh.close()

        def crt_open(file, *args, **kwargs):  # type: ignore[no-untyped-def]
            fh = real_open(file, *args, **kwargs)
            if isinstance(file, (str, os.PathLike)) and self._is_clip(file):
                self.crt_holds += 1
                return _CrtHandle(fh)
            return fh

        def unlink(path, *args, **kwargs):  # type: ignore[no-untyped-def]
            if self._is_clip(path) and self.crt_holds:
                raise PermissionError(
                    13, "The process cannot access the file (WinError 32)", os.fspath(path)
                )
            real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", crt_open)
        monkeypatch.setattr(os, "unlink", unlink)

    def _is_clip(self, path) -> bool:  # type: ignore[no-untyped-def]
        return os.path.normcase(os.path.abspath(os.fspath(path))) == self._path


@pytest.mark.asyncio
async def test_a_clip_deleted_while_the_worker_reads_it_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = tmp_path / "kc_stt_cancelled.wav"
    _clip(clip)
    _WindowsDeletes(monkeypatch, clip)

    reading, release = threading.Event(), threading.Event()
    real_pcm = stt.pcm_from_int16

    def slow_pcm(raw):  # type: ignore[no-untyped-def]
        # The worker is inside the read, with the clip open, until released.
        reading.set()
        assert release.wait(10)
        return real_pcm(raw)

    monkeypatch.setattr(stt, "pcm_from_int16", slow_pcm)

    worker = asyncio.ensure_future(asyncio.to_thread(transcribe_local._pcm_from_wav, str(clip)))
    await async_wait_until(reading.is_set, describe=lambda: "the worker never reached the read")
    # The client went away: the await ends while the worker thread keeps the file.
    shielded = asyncio.shield(worker)
    shielded.cancel()
    with pytest.raises(asyncio.CancelledError):
        await shielded

    # The handler's cleanup runs now, as the stt-streaming spec's ``finally`` does.
    transcribe_ffmpeg._unlink_if_exists(str(clip))
    release.set()
    pcm = await worker

    assert pcm is not None and pcm.size == 1600
    assert not clip.exists()
