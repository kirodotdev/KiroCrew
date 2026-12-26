"""The WAV read's memory stays bounded by its result and its slice budget.

``transcribe_local._pcm_from_wav`` reads a WAV of any channel count in slices of
``_WAV_SLICE_BYTES`` raw int16 bytes, folds a multichannel one to mono, and writes
each slice into the result. So beyond the result, one read's transient memory
follows the budget, not the file size or the channel count. Measured with
``tracemalloc`` (numpy reports its buffers to it) under a 64 KiB budget, so the
files stay small.
"""

from __future__ import annotations

import io
import tracemalloc

import numpy as np
import pytest
from transcribe_helpers import _write_wav

from kiro_crew import stt, transcribe, transcribe_local

#: The slice budget the measurement runs under.
_BUDGET = 64 * 1024

#: The open file's own read buffer: one per read, 8 KiB up to Python 3.13 and 128 KiB from 3.14.
_READ_BUFFER = io.DEFAULT_BUFFER_SIZE

#: Slices each file spans, so a whole-file read would hold several budgets.
_SLICES = 6


@pytest.mark.parametrize("channels", [2, 4, 256])
def test_one_fold_holds_a_few_slice_budgets_whatever_the_channel_count(
    tmp_path, monkeypatch, channels
):
    monkeypatch.setattr(transcribe_local, "_WAV_SLICE_BYTES", _BUDGET)
    frames = _BUDGET // (channels * 2) * _SLICES
    rng = np.random.default_rng(channels)
    interleaved = rng.integers(-30_000, 30_000, frames * channels, dtype=np.int16)
    audio = tmp_path / "multi.wav"
    _write_wav(audio, interleaved, channels=channels)
    # One untraced fold first resolves the lazy ``stt`` imports the fold reaches
    # (``stt.vad``, ``stt.engine``), so compiling them never counts as fold memory.
    assert transcribe._pcm_from_wav(str(audio)) is not None

    tracemalloc.start()
    try:
        pcm = transcribe._pcm_from_wav(str(audio))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert pcm is not None and pcm.size == frames
    # The mono output is held once (the buffer each slice is written into);
    # beyond that only one slice's raw bytes and their conversion are live. A
    # whole-file read would add six budgets of raw bytes and at least twelve of
    # conversion, past this bound for every channel count here.
    output_bytes = frames * np.dtype(np.float32).itemsize
    bound = output_bytes + 8 * _BUDGET + _READ_BUFFER
    assert peak < bound, f"{channels} channels peaked at {peak} bytes"


def test_a_mono_read_holds_its_result_and_one_slice(tmp_path, monkeypatch):
    monkeypatch.setattr(transcribe_local, "_WAV_SLICE_BYTES", _BUDGET)
    # A minute of audio, about thirty slices under the budget.
    frames = 60 * stt.SAMPLE_RATE_HZ
    samples = np.random.default_rng(1).integers(-32_768, 32_768, frames, dtype=np.int16)
    audio = tmp_path / "mono.wav"
    _write_wav(audio, samples)
    whole_file_conversion = samples.astype(np.float32) / 32768.0
    assert transcribe._pcm_from_wav(str(audio)) is not None

    tracemalloc.start()
    try:
        pcm = transcribe._pcm_from_wav(str(audio))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert pcm is not None and pcm.tobytes() == whole_file_conversion.tobytes()
    # The result, plus one slice's raw bytes and their float32 conversion. A
    # whole-file read adds every raw byte and a second full-length array.
    bound = pcm.nbytes + 4 * _BUDGET + _READ_BUFFER
    assert peak < bound, f"{frames} mono frames peaked at {peak} bytes"


@pytest.mark.parametrize(
    ("junk", "tail"),
    [
        pytest.param(0, 0, id="header-alone"),
        pytest.param(2 * 1024 * 1024, 0, id="chunk-before-data"),
        pytest.param(0, 2 * 1024 * 1024, id="bytes-after-riff"),
    ],
)
def test_a_header_promising_an_hour_over_one_second_reserves_only_its_data(tmp_path, junk, tail):
    samples = np.random.default_rng(2).integers(-32_768, 32_768, stt.SAMPLE_RATE_HZ, dtype=np.int16)
    audio = tmp_path / "promised.wav"
    _write_wav(audio, samples)
    wav = bytearray(audio.read_bytes())
    # A chunk before the data, which `wave` skips and the buffer must not count.
    at = wav.index(b"data")
    wav[at:at] = b"JUNK" + junk.to_bytes(4, "little") + bytes(junk)
    promised = 3600 * stt.SAMPLE_RATE_HZ * 2
    size_at = wav.index(b"data") + 4
    wav[size_at : size_at + 4] = promised.to_bytes(4, "little")
    # The RIFF size covers the promise, or ends at the one second with bytes
    # after it that `wave` never reads as data.
    riff_end = len(wav) if tail else size_at + 4 + promised
    wav[4:8] = (riff_end - 8).to_bytes(4, "little")
    audio.write_bytes(bytes(wav) + bytes(tail))
    assert transcribe._pcm_from_wav(str(audio)) is not None

    tracemalloc.start()
    try:
        pcm = transcribe._pcm_from_wav(str(audio))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert pcm is not None and pcm.tobytes() == (samples.astype(np.float32) / 32768.0).tobytes()
    # The result and one slice's raw bytes and conversion, a few times the
    # audio's own bytes. A buffer sized from the header alone reserves the hour,
    # and one sized from the whole file counts the junk chunk, or the bytes past
    # the RIFF chunk's end, as audio.
    size = audio.stat().st_size - junk - tail
    bound = 8 * size + _READ_BUFFER
    assert peak < bound, f"a {size}-byte file promising an hour peaked at {peak} bytes"
