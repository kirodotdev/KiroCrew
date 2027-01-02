"""Shared inventory vet for untrusted zip containers.

Every site that hands an attacker-supplied ``.docx`` / ``.xlsx`` / ``.pptx``
to ``zipfile`` needs the same guard, and it has to run *before*
``zipfile.ZipFile`` is constructed. This module is that guard, once.

Why the guard binds on the central-directory **byte size**
---------------------------------------------------------
``ZipFile.__init__`` does not read the EOCD's declared entry count when it
materializes the inventory. CPython's ``ZipFile._RealGetContents`` (3.12,
``zipfile/__init__.py``) drives construction off the directory's declared
size::

    size_cd = endrec[_ECD_SIZE]     # bytes in central directory
    ...
    data = fp.read(size_cd)
    total = 0
    while total < size_cd:
        centdir = fp.read(sizeCentralDir)   # 46 bytes, one ZipInfo per pass

So ``size_cd`` is the field that decides how many bytes are read into memory
and how many ``ZipInfo`` objects are allocated. The declared entry count
(``_ECD_ENTRIES_TOTAL``) is parsed and then never consulted during
construction, which means a cap built on the count alone is not a bound at
all: an archive can under-declare its count while carrying a large real
directory and sail straight through to the allocation the cap existed to
prevent.

This vet therefore caps ``size_cd`` as the binding limit, expressed as
``max_members * max_cdir_entry_bytes`` -- one record is 46 fixed bytes plus
its name/extra/comment, so a byte ceiling bounds the entry count as well as
the bytes read. The declared count is capped too, but only as a cheap
consistency check on top; it is never the guard.

ZIP64: the numbers zipfile will use
-----------------------------------
When the classic fields saturate (``0xFFFF`` entries / ``0xFFFFFFFF`` bytes)
the real numbers live in a ZIP64 record. A saturated directory size is past every
caller's cap and is refused outright. A saturated entry count is refused only for
a caller whose member cap is below it: a listing cap can exceed 65,535.

An unsaturated classic record is not the end of it: CPython's
``zipfile._EndRecData64`` replaces the classic count and size with the ZIP64
record's whenever a ZIP64 locator sits right before the classic record, even
when the classic fields are small. So a crafted archive can declare one entry
in the classic record beside a ZIP64 record of millions. The vet follows the
same locator at the same fixed position, with the same consistency checks, and
caps the ZIP64 numbers exactly like the classic ones; a locator or record that
zipfile would reject is refused as ``unreadable``. A 3.12 release from before
the CVE-2025-8291 fix reads the record right before the locator instead, so a
record found there is capped too. It reads the 20-byte locator
from the tail and the 56-byte record at the offset the locator names, so it
needs the whole archive: a file object or path, or the whole archive's bytes.

Fail closed: an archive whose tail cannot be read or parsed is rejected, never
passed through. Callers pass their OWN caps -- a preview endpoint legitimately
runs tighter limits than an ingest path -- and translate
``ZipInventoryRejected`` into their own error channel.
"""

from __future__ import annotations

import os
import struct
from pathlib import Path
from typing import IO, Callable, Union

__all__ = [
    "DEFAULT_MAX_CDIR_ENTRY_BYTES",
    "WORKBOOK_MAX_EXPANDED_BYTES",
    "WORKBOOK_MAX_MEMBERS",
    "ZipInventoryRejected",
    "vet_zip_fileobj",
    "vet_zip_inventory",
    "vet_zip_inventory_bytes",
]

# End-of-central-directory record: 4-byte signature + 18 fixed bytes, followed
# by a comment of at most 65535 bytes. The record therefore starts within the
# last 22 + 65535 bytes of the file, which is all this vet ever reads.
_EOCD_SIG = b"PK\x05\x06"
_EOCD_FIXED_SIZE = 22
_MAX_ARCHIVE_COMMENT = 65535
TAIL_WINDOW = _EOCD_FIXED_SIZE + _MAX_ARCHIVE_COMMENT

# Field offsets inside the EOCD record, relative to its signature.
_OFF_ENTRIES_TOTAL = 10  # 2 bytes
_OFF_CDIR_SIZE = 12  # 4 bytes

# The ZIP64 end-of-central-directory locator (right before the classic record)
# and the ZIP64 record it names, as CPython's zipfile reads them.
_ZIP64_LOCATOR_SIG = b"PK\x06\x07"
_ZIP64_LOCATOR_SIZE = 20
_ZIP64_RECORD_SIG = b"PK\x06\x06"
_ZIP64_RECORD_SIZE = 56

# Saturation sentinels that push the real values into a ZIP64 record.
_ENTRIES_SATURATED = 0xFFFF
_CDIR_SIZE_SATURATED = 0xFFFFFFFF

# Per-member byte allowance when deriving the directory-size cap from a member
# cap. Generous next to the 46-byte fixed record: OOXML part names are short,
# so this leaves ample room for name/extra/comment without letting the byte
# ceiling become the effective member limit.
DEFAULT_MAX_CDIR_ENTRY_BYTES = 512

# Ceilings for one .xlsx workbook, for every reader that opens one (the sheet
# preview, file grep's document pass, the knowledge reader): the members its
# directory may declare, and the bytes those members may expand to. An on-disk
# size cap bounds only the compressed archive.
WORKBOOK_MAX_MEMBERS = 4096
WORKBOOK_MAX_EXPANDED_BYTES = 200 * 1024 * 1024

ZipSource = Union[str, "os.PathLike[str]"]


class ZipInventoryRejected(Exception):
    """A zip container's declared inventory failed the vet.

    ``reason`` is a short machine-readable discriminator so each call site can
    map it onto its own existing error channel without re-deriving the cause:

    ``missing_eocd``
        No end-of-central-directory record in the tail window -- not a zip
        container as far as ``zipfile`` is concerned either.
    ``truncated_eocd``
        The record starts inside the window but the file ends before its fixed
        fields do.
    ``unreadable``
        The tail could not be read at all (missing path, I/O error).
    ``zip64_saturated``
        A classic field saturates past what the caller's cap can accept.
    ``cdir_too_large``
        Declared central-directory byte size exceeds the cap -- the binding
        limit, since this is the field that drives allocation.
    ``too_many_members``
        Declared entry count exceeds the cap.
    """

    def __init__(self, reason: str, message: str = ""):
        super().__init__(message or reason)
        self.reason = reason


#: ``read_at(offset, size)``: *size* bytes of the archive from *offset* (fewer at its end).
_ReadAt = Callable[[int, int], bytes]


def _unreadable(message: str) -> ZipInventoryRejected:
    return ZipInventoryRejected("unreadable", message)


def _zip64_inventory(read_at: _ReadAt, eocd_at: int) -> tuple[int, int] | None:
    """The (entries, directory bytes) zipfile takes from a ZIP64 record, or None.

    Mirrors CPython's ``zipfile._EndRecData64`` (3.12 to 3.14) step by step: the
    locator sits right before the classic record at *eocd_at*, and the record is
    read at the offset the locator names, or right before the locator when
    nothing is prepended. Whatever zipfile would reject is refused here.
    """
    locator_at = eocd_at - _ZIP64_LOCATOR_SIZE
    if locator_at < 0:
        return None
    locator = read_at(locator_at, _ZIP64_LOCATOR_SIZE)
    if len(locator) != _ZIP64_LOCATOR_SIZE:
        raise _unreadable("ZIP64 locator is truncated")
    sig, disk, record_at, disks = struct.unpack("<4sLQL", locator)
    if sig != _ZIP64_LOCATOR_SIG:
        return None
    if disk != 0 or disks > 1:
        raise _unreadable("archive spans multiple disks")
    end = locator_at - _ZIP64_RECORD_SIZE
    if record_at > end:
        raise _unreadable("ZIP64 locator points past its record")
    extra = end - record_at
    record = read_at(record_at, _ZIP64_RECORD_SIZE)
    if not record.startswith(_ZIP64_RECORD_SIG) and record_at != end:
        extra = 0
        record = read_at(end, _ZIP64_RECORD_SIZE)
    if len(record) != _ZIP64_RECORD_SIZE or not record.startswith(_ZIP64_RECORD_SIG):
        raise _unreadable("ZIP64 end record not found")
    fields = struct.unpack("<4sQ2H2L4Q", record)
    record_size, total, cdir_size, cdir_offset = fields[1], fields[7], fields[8], fields[9]
    if cdir_offset + cdir_size != record_at or record_size + 12 != _ZIP64_RECORD_SIZE + extra:
        raise _unreadable("ZIP64 end record is inconsistent")
    # A 3.12 release from before the CVE-2025-8291 fix reads the record right
    # before the locator and checks nothing else, so cap that one as well.
    before = read_at(end, _ZIP64_RECORD_SIZE)
    if len(before) == _ZIP64_RECORD_SIZE and before.startswith(_ZIP64_RECORD_SIG):
        old = struct.unpack("<4sQ2H2L4Q", before)
        total, cdir_size = max(total, old[7]), max(cdir_size, old[8])
    return total, cdir_size


def _vet(
    tail: bytes,
    tail_at: int,
    read_at: _ReadAt,
    *,
    max_members: int,
    max_cdir_entry_bytes: int,
) -> None:
    # Search only the window CPython's _EndRecData searches. A caller may hand
    # us a whole file, and a `PK\x05\x06` sequence sitting in member data
    # further back is not an EOCD to zipfile, so it must not be one here either
    # -- reading an inventory from outside the window could only ever accept an
    # archive on numbers zipfile will never use.
    idx = tail.rfind(_EOCD_SIG, max(0, len(tail) - TAIL_WINDOW))
    if idx < 0:
        raise ZipInventoryRejected("missing_eocd", "no end-of-central-directory record")
    if len(tail) < idx + _EOCD_FIXED_SIZE:
        raise ZipInventoryRejected("truncated_eocd", "end-of-central-directory record is truncated")

    count = int.from_bytes(tail[idx + _OFF_ENTRIES_TOTAL : idx + _OFF_ENTRIES_TOTAL + 2], "little")
    cdir_size = int.from_bytes(tail[idx + _OFF_CDIR_SIZE : idx + _OFF_CDIR_SIZE + 4], "little")

    # zipfile writes 0xFFFF as the true count of a 65,535-entry archive, and a
    # larger one keeps its real count in the ZIP64 record read below, so a caller
    # whose cap reaches that far lets the caps judge it.
    count_past_cap = count == _ENTRIES_SATURATED and max_members < _ENTRIES_SATURATED
    if count_past_cap or cdir_size == _CDIR_SIZE_SATURATED:
        raise ZipInventoryRejected("zip64_saturated", "archive declares a ZIP64-scale inventory")

    def read_known(offset: int, size: int) -> bytes:
        # The locator (and often the record) sit inside the tail already read.
        start = offset - tail_at
        if start >= 0 and start + size <= len(tail):
            return tail[start : start + size]
        return read_at(offset, size)

    zip64 = _zip64_inventory(read_known, tail_at + idx)
    if zip64 is not None:
        # The larger of the two pairs binds: a 3.12 release from before the
        # CVE-2025-8291 fix can read the classic pair when it finds no ZIP64 record.
        count, cdir_size = max(count, zip64[0]), max(cdir_size, zip64[1])

    # The binding cap: this is the field zipfile reads to size its directory
    # read and its ZipInfo allocation loop.
    if cdir_size > max_members * max_cdir_entry_bytes:
        raise ZipInventoryRejected(
            "cdir_too_large",
            f"central directory declares {cdir_size} bytes",
        )
    if count > max_members:
        raise ZipInventoryRejected("too_many_members", f"archive declares {count} members")


def vet_zip_inventory_bytes(
    data: bytes,
    *,
    max_members: int,
    max_cdir_entry_bytes: int = DEFAULT_MAX_CDIR_ENTRY_BYTES,
) -> None:
    """Vet an archive held in memory. Raises ``ZipInventoryRejected``.

    *data* is the whole archive: a ZIP64 locator names its record by offset from
    the archive's start. A caller holding a file object uses ``vet_zip_fileobj``.
    """
    view = memoryview(data)

    def read_at(offset: int, size: int) -> bytes:
        return bytes(view[offset : offset + size])

    _vet(
        bytes(view[max(0, len(view) - TAIL_WINDOW) :]),
        max(0, len(view) - TAIL_WINDOW),
        read_at,
        max_members=max_members,
        max_cdir_entry_bytes=max_cdir_entry_bytes,
    )


def vet_zip_fileobj(
    fh: IO[bytes],
    *,
    max_members: int,
    max_cdir_entry_bytes: int = DEFAULT_MAX_CDIR_ENTRY_BYTES,
) -> None:
    """Vet the archive open on seekable *fh*, the handle ``zipfile`` reads next.

    Reads the tail window, plus the 56-byte ZIP64 record when a locator names
    one, and restores the handle's position. Raises ``ZipInventoryRejected``.
    """
    try:
        position = fh.tell()
        size = fh.seek(0, os.SEEK_END)
        tail_at = max(0, size - TAIL_WINDOW)
        fh.seek(tail_at)
        tail = fh.read(TAIL_WINDOW)

        def read_at(offset: int, count: int) -> bytes:
            fh.seek(offset)
            return fh.read(count)

        try:
            _vet(
                tail,
                tail_at,
                read_at,
                max_members=max_members,
                max_cdir_entry_bytes=max_cdir_entry_bytes,
            )
        finally:
            fh.seek(position)
    except OSError as exc:
        raise _unreadable(f"cannot read archive: {exc}") from exc


def vet_zip_inventory(
    source: ZipSource,
    *,
    max_members: int,
    max_cdir_entry_bytes: int = DEFAULT_MAX_CDIR_ENTRY_BYTES,
) -> None:
    """Vet an untrusted zip container's declared inventory before parsing it.

    *source* is a filesystem path; only the archive tail (and a ZIP64 record a
    locator names) is read. Raises ``ZipInventoryRejected`` -- callers translate
    it into their own error channel. Returns ``None`` when the archive is
    within the caller's caps.

    This does synchronous file I/O, so async callers MUST run it off the event
    loop (``asyncio.to_thread``).
    """
    path = Path(os.fspath(source))
    try:
        fh = open(path, "rb")
    except OSError as exc:
        raise _unreadable(f"cannot read archive tail: {exc}") from exc
    with fh:
        vet_zip_fileobj(fh, max_members=max_members, max_cdir_entry_bytes=max_cdir_entry_bytes)
