"""0.6.5: optional RSI handlers and plugin uploads keep host behavior unchanged."""
import asyncio
from pathlib import Path

import pytest

from Core.backend.plugin_upload import read_bounded_zip


class _Chunks:
    def __init__(self, data):
        self.data = data
        self.reads = 0

    async def iter_chunked(self, size):
        assert size == 64 * 1024
        for part in self.data:
            self.reads += 1
            yield part


class _Request:
    def __init__(self, chunks, length=None):
        self.content = _Chunks(chunks)
        self.content_length = length


def test_bounded_upload_reads_valid_zip_and_empty_data_without_disk_writes():
    request = _Request([b'PK', b'\x03\x04'])
    assert asyncio.run(read_bounded_zip(request, limit=8, too_large='too big')) == b'PK\x03\x04'
    assert request.content.reads == 2
    assert asyncio.run(read_bounded_zip(_Request([], length=0), limit=8,
                                        too_large='too big')) == b''


def test_bounded_upload_rejects_oversized_content_length_before_read():
    request = _Request([b'password'], length=13)
    with pytest.raises(ValueError, match='too big'):
        asyncio.run(read_bounded_zip(request, limit=12, too_large='too big'))
    assert request.content.reads == 0


def test_bounded_upload_rejects_lying_content_length_and_streamed_overflow():
    request = _Request([b'12345', b'67890'], length=2)
    with pytest.raises(ValueError, match='too big'):
        asyncio.run(read_bounded_zip(request, limit=9, too_large='too big'))
    assert request.content.reads == 2


