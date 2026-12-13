"""Bounded binary EventStream framing, independent of any service or codec."""
from __future__ import annotations
import http.client
import struct
import zlib
from .base import ProviderError, ProviderInterrupted, ProviderTransportError
from .http_sse import MAX_STREAM_BYTES, MAX_STREAM_LINES, _read_failure

MAX_FRAME_BYTES = 16 * 1024 * 1024
MAX_HEADERS_BYTES = 128 * 1024


def _headers(raw):
    pos, result = 0, {}
    def take(n):
        nonlocal pos
        if pos + n > len(raw):
            raise ValueError('truncated EventStream header')
        data = raw[pos:pos+n]; pos += n
        return data
    while pos < len(raw):
        key = take(take(1)[0]).decode('utf-8')
        if not key or key in result:
            raise ValueError('duplicate or empty EventStream header')
        kind = take(1)[0]
        if kind in (0, 1): value = kind == 0
        elif kind in (2, 3, 4, 5, 8): value = int.from_bytes(take({2:1,3:2,4:4,5:8,8:8}[kind]), 'big', signed=True)
        elif kind in (6, 7):
            value = take(int.from_bytes(take(2), 'big'))
            if kind == 7: value = value.decode('utf-8')
        elif kind == 9: value = take(16)
        else: raise ValueError('unknown EventStream header type')
        result[key] = value
    return result


def iter_eventstream(response, should_interrupt=None):
    """Yield (headers, payload) only after both CRCs and lengths validate."""
    count = size = 0
    def read_exact(n, *, eof=False):
        parts = bytearray()
        while len(parts) < n:
            if should_interrupt and should_interrupt(): raise ProviderInterrupted()
            try:
                chunk = response.read(n-len(parts))
            except (OSError, ValueError, http.client.HTTPException) as exc:
                if should_interrupt and should_interrupt(): raise ProviderInterrupted() from exc
                raise _read_failure(exc, 'stream_read', lines=count, size=size) from exc
            if not chunk:
                if should_interrupt and should_interrupt(): raise ProviderInterrupted()
                if eof and not parts: return b''
                raise ProviderTransportError('truncated EventStream frame')
            parts.extend(chunk)
        return bytes(parts)
    while True:
        prelude = read_exact(12, eof=True)
        if not prelude: return
        total, header_len, checksum = struct.unpack('>III', prelude)
        if total < 16 or total > MAX_FRAME_BYTES or header_len > min(total-16, MAX_HEADERS_BYTES):
            raise ProviderTransportError('invalid EventStream frame size')
        if zlib.crc32(prelude[:8]) != checksum:
            raise ProviderTransportError('invalid EventStream prelude CRC')
        if size + total > MAX_STREAM_BYTES or count >= MAX_STREAM_LINES:
            raise ProviderError('upstream EventStream exceeded stream limit', failover_allowed=False)
        rest = read_exact(total-12)
        if zlib.crc32(rest[:-4], zlib.crc32(prelude)) != int.from_bytes(rest[-4:], 'big'):
            raise ProviderTransportError('invalid EventStream message CRC')
        try: headers = _headers(rest[:header_len])
        except ValueError as exc: raise ProviderTransportError('invalid EventStream headers') from exc
        count += 1; size += total
        yield headers, rest[header_len:-4]
