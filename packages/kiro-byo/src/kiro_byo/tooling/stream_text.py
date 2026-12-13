"""Opt-in bounded text reader. No Crew internals, indexing, or worker process."""
from __future__ import annotations

from .text_encoding import select_codec
from contextlib import contextmanager
import io
import os
import stat

MAX_BYTES = 64 * 1024 * 1024

class StreamTextError(RuntimeError):
    pass

class _BoundedRaw(io.RawIOBase):
    def __init__(self, handle, size):
        self.handle, self.remaining = handle, size
    def readable(self):
        return True
    def readinto(self, buffer):
        if not self.remaining:
            return 0
        view = memoryview(buffer)[:self.remaining]
        count = self.handle.readinto(view)
        self.remaining -= count
        return count

@contextmanager
def stream_rows(path, encoding, max_line_chars, check):
    if not path.is_file():
        raise StreamTextError('stream requires a regular file')
    with path.open('rb', buffering=0) as raw:
        info = os.fstat(raw.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise StreamTextError('stream requires a regular file of at most 64 MiB')
        prefix = raw.read(4)
        raw.seek(0)
        if prefix.startswith((b'PK\x03\x04', b'PK\x05\x06', b'%PDF', b'\xd0\xcf\x11\xe0')):
            raise StreamTextError('document/archive is not plain text; use an authorized Crew document capability or attachment')
        try:
            codec, bom = select_codec(prefix, encoding)
        except (ValueError, LookupError) as exc:
            raise StreamTextError(str(exc)) from exc
        raw.seek(len(bom))
        with io.TextIOWrapper(io.BufferedReader(_BoundedRaw(raw, info.st_size - len(bom))), encoding=codec, errors='strict', newline=None) as text:
            def rows():
                number = 0
                try:
                    while True:
                        check()
                        chunk = text.readline(max_line_chars + 1)
                        if not chunk:
                            return
                        number += 1
                        if '\x00' in chunk:
                            raise StreamTextError('binary content is not supported')
                        first = chunk.rstrip('\n')[:max_line_chars]
                        truncated = len(chunk.rstrip('\n')) > max_line_chars
                        if not chunk.endswith('\n') and len(chunk) > max_line_chars:
                            while True:
                                check()
                                chunk = text.readline(8192)
                                if '\x00' in chunk:
                                    raise StreamTextError('binary content is not supported')
                                if not chunk or chunk.endswith('\n'):
                                    break
                        yield f'{number}: {first}' + (' …[line truncated]' if truncated else '')
                except UnicodeError as exc:
                    raise StreamTextError('invalid text for selected encoding') from exc
            yield rows()
            # Partial reading is not a full-file validation or mutation fingerprint.
            after = os.fstat(raw.fileno())
            if (after.st_size, after.st_mtime_ns) != (info.st_size, info.st_mtime_ns):
                raise StreamTextError('file changed during read; retry with current content')
