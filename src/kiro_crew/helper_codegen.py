"""The chat MCP servers' dataclass methods and regular expressions, compiled once.

A chat server's first tool call boots it (``mcp_entry._boot_steps``), and about a
third of that boot is Python compiling text the module bodies make: each dataclass
method is one ``exec`` of generated source (about 1,000 of them, some 140 ms), and each
pattern one ``re`` compile (about 300, some 120 ms). The text is the same at every start, so the
opt-2 fill (:mod:`kiro_crew.opt2_pycache`) compiles it once into one file,
:data:`FILE_NAME`, inside the opt-2 cache the servers already load their bytecode from,
and :func:`install` answers those compiles from it. The gateway's own start does the
same from its boot image (:mod:`kiro_crew.boot_image`), which is far too large for a
server to open.

One more entry holds a value a module would compute at every start, read with
:func:`stored`: the committed UI index's search forms (``ui_index_load``), keyed by the
index text and the source of the code that computes them.

**It is a cache, never a source.** Each entry is keyed by a digest of the exact text
(and flags) and holds what compiling that text gives, under the interpreter and flags
the file records. A text the file lacks, a file of another Python or of other flags,
and any error while reading fall through to the compile Python would have made.

**Trust.** The file sits beside the ``.opt-2.pyc`` files in the cache directory, which
every sandbox seals read-only, and only the gateway's fill writes it, outside the
sandbox, so it has their trust. Its recorder (:mod:`kiro_crew.helper_codegen_record`)
imports the servers' own modules, as each server start does, and compiles each text
itself.

Standard library only, and some 60 KB of index: every server holds it for life. POSIX
only (``os.pread``), as the opt-2 launch is.
"""

from __future__ import annotations

import contextlib
import dataclasses
import marshal
import os
import re
import stat
import sys
import types
from importlib.util import MAGIC_NUMBER
from typing import Any

try:
    from _blake2 import blake2b  # hashlib's own, without the OpenSSL libraries hashlib loads
except ImportError:  # a Python built without it, or FIPS mode: no cache
    blake2b = None  # type: ignore[assignment, misc]

#: The file's name inside the opt-2 cache directory.
FILE_NAME = "helper-codegen.bin"
#: First bytes of the file. The number is the format's version.
MAGIC = b"KCHELPERCODEGEN\x03"
#: One index row: a 16-byte key, the value's offset and length (4 bytes each), then a
#: 16-byte digest of the value's bytes, checked before they are unmarshalled.
_ROW = 40
_KEY = 16

#: The flags a stored pattern may have; ``DEBUG`` prints and ``LOCALE`` reads the locale.
_PATTERN_FLAGS = (re.A | re.I | re.M | re.S | re.U | re.X).value


def codegen_key(kind: bytes, text: str | bytes, flags: int = 0) -> bytes:
    """The key of one dataclass text or one pattern (as :mod:`kiro_crew.boot_image`'s)."""
    raw = text.encode("utf-8", "surrogatepass") if isinstance(text, str) else text
    tag = kind + (b"s" if isinstance(text, str) else b"b") + flags.to_bytes(4, "little")
    return blake2b(raw, digest_size=_KEY, person=tag[:16]).digest()


def value_digest(data: bytes) -> bytes:
    """The index's digest of one stored value's bytes."""
    return blake2b(data, digest_size=_KEY, person=b"kc-codegen-value").digest()


def identity_bytes() -> bytes:
    """:func:`identity` as the file stores it: text, compared byte for byte, never unmarshalled."""
    return repr(identity()).encode("ascii", "backslashreplace")


def identity() -> tuple[Any, ...]:
    """What a stored value depends on besides its text: the Python, ``-O``, and whether
    code keeps column ranges (``-X no_debug_ranges`` drops them)."""
    columns = next(iter(compile("0", "", "eval").co_positions()))[2] is not None
    return (
        sys.implementation.cache_tag,
        sys.hexversion,
        MAGIC_NUMBER,
        re._compiler._sre.MAGIC,  # type: ignore[attr-defined]
        sys.flags.optimize,
        sys.platform,
        columns,
    )


class _Reader:
    """An open, validated file: the index in memory, each value read with one ``pread``."""

    def __init__(self, fd: int, index: bytes, base: int, size: int) -> None:
        self._fd = fd
        self._index = index
        self._count = len(index) // _ROW
        self._base = base
        self._size = size

    @classmethod
    def open(cls, path: str) -> _Reader | None:
        try:
            fd = os.open(
                path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
            )
        except OSError:
            return None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022:
                raise ValueError("not a regular file only its owner may write")
            folder = os.stat(os.path.dirname(path))
            if folder.st_mode & 0o022 or folder.st_uid != info.st_uid:
                raise ValueError("in a directory someone else may write")
            head = os.pread(fd, len(MAGIC) + 8, 0)
            if head[: len(MAGIC)] != MAGIC:
                raise ValueError("not a codegen file of this format")
            count = int.from_bytes(head[len(MAGIC) : len(MAGIC) + 4], "little")
            id_length = int.from_bytes(head[len(MAGIC) + 4 :], "little")
            at = len(MAGIC) + 8
            # Nothing in the header is unmarshalled, and no length read from it is used
            # before it is checked against what it must be or against the file's size.
            expected = identity_bytes()
            if id_length != len(expected) or os.pread(fd, id_length, at) != expected:
                raise ValueError("another Python or other flags")
            base = at + id_length + count * _ROW
            if base > info.st_size:
                raise ValueError("an index longer than the file")
            index = os.pread(fd, count * _ROW, at + id_length)
            if len(index) != count * _ROW:
                raise ValueError("short")
            return cls(fd, index, base, info.st_size)
        except Exception:  # noqa: BLE001 - a cache that cannot be used is no cache
            os.close(fd)
            return None

    def close(self) -> None:
        """Close the file; a second call does nothing."""
        fd, self._fd = self._fd, -1
        if fd >= 0:
            os.close(fd)

    def value(self, key: bytes) -> Any:
        """The stored value for *key*, or ``None``."""
        index, lo, hi = self._index, 0, self._count
        while lo < hi:
            mid = (lo + hi) // 2
            at = mid * _ROW
            found = index[at : at + _KEY]
            if found < key:
                lo = mid + 1
            elif found > key:
                hi = mid
            else:
                offset = int.from_bytes(index[at + _KEY : at + _KEY + 4], "little")
                length = int.from_bytes(index[at + _KEY + 4 : at + _KEY + 8], "little")
                if self._base + offset + length > self._size:  # never read past the file
                    return None
                try:
                    data = os.pread(self._fd, length, self._base + offset)
                    # A short or changed value is never unmarshalled: a corrupt length
                    # inside it could ask marshal for gigabytes.
                    if (
                        len(data) != length
                        or value_digest(data) != index[at + _KEY + 8 : at + _ROW]
                    ):
                        return None
                    # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- beside the .pyc files, with their trust
                    return marshal.loads(data)
                except Exception:  # noqa: BLE001 - MemoryError included: a miss compiles
                    return None
        return None


class _PatternCache(dict):  # type: ignore[type-arg]
    """``re``'s own cache of compiled patterns; a miss asks *answer* before ``re`` compiles.

    ``re`` asks this cache with ``pop`` just before it compiles a pattern.
    """

    def __init__(self, held: dict[Any, Any], answer: Any) -> None:
        super().__init__(held)
        self._answer = answer

    def pop(self, key: Any, *default: Any) -> Any:
        found = super().pop(key, None)
        if found is None and type(key) is tuple and len(key) == 3:
            found = self._answer(*key)
        if found is None:
            if default:
                return default[0]
            raise KeyError(key)
        return found


def _pattern_parts(kind: Any, text: Any, flags: Any) -> bytes | None:
    """The key of a pattern this cache may answer, or ``None``."""
    if kind not in (str, bytes) or type(flags) is not int or flags & ~_PATTERN_FLAGS:
        return None
    return codegen_key(b"re", text, flags)


class _Answers:
    """Answers ``dataclasses`` and ``re`` from one open file."""

    def __init__(self, reader: _Reader) -> None:
        self.reader = reader
        self.hits = 0
        self.misses = 0

    def exec_(self, source: Any, namespace: Any = None, local: Any = None) -> None:
        """``exec`` as ``dataclasses`` calls it: the text of one method to define."""
        if type(source) is str:
            code = self.reader.value(codegen_key(b"dataclass", source))
            if isinstance(code, types.CodeType):
                self.hits += 1
            else:
                self.misses += 1
                code = compile(source, "<string>", "exec", dont_inherit=True)
            source = code
        # nosemgrep: python.lang.security.audit.exec-detected.exec-detected -- text dataclasses made, run as dataclasses runs it
        exec(source, namespace, local)  # noqa: S102

    def pattern(self, kind: Any, text: Any, flags: Any) -> Any:
        """The compiled pattern ``re`` is about to compile, or ``None``."""
        key = _pattern_parts(kind, text, flags)
        stored = None if key is None else self.reader.value(key)
        if isinstance(stored, tuple) and len(stored) == 5:
            merged, code, groups, groupindex, indexgroup = stored
            with contextlib.suppress(Exception):
                compiled = re._compiler._sre.compile(  # type: ignore[attr-defined]
                    text, merged, list(code), groups, groupindex, indexgroup
                )
                self.hits += 1
                return compiled
        self.misses += 1
        return None


def stored(kind: bytes, text: bytes) -> Any:
    """The value the fill stored for *text* under *kind* (``codegen_key``), or ``None``.

    For a module that keeps one large value it would otherwise compute at every
    start (``ui_index_load``'s search forms). Only under ``-X pycache_prefix``, as
    :func:`install`; the file is opened, read once and closed. Never raises.
    """
    if blake2b is None or not sys.pycache_prefix:
        return None
    try:
        reader = _Reader.open(os.path.join(sys.pycache_prefix, FILE_NAME))
    except Exception:  # noqa: BLE001 - a cache that cannot be used is no cache
        return None
    if reader is None:
        return None
    try:
        return reader.value(codegen_key(kind, text))
    finally:
        reader.close()


def install() -> _Answers | None:
    """Answer this process's dataclass and pattern compiles from the opt-2 cache's file.

    A chat server, at the start of its boot. Only under ``-X pycache_prefix`` (the
    opt-2 launch): the file lives in that directory. Never raises; ``None`` when there
    is no usable file or ``dataclasses`` is already answered, and then nothing changed.
    """
    if "exec" in vars(dataclasses) or blake2b is None or not sys.pycache_prefix:
        return None
    try:
        reader = _Reader.open(os.path.join(sys.pycache_prefix, FILE_NAME))
        if reader is None:
            return None
        answers = _Answers(reader)
        dataclasses.exec = answers.exec_  # type: ignore[attr-defined]
        re._cache = _PatternCache(re._cache, answers.pattern)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - without the cache the boot is Python's own
        return None
    return answers
