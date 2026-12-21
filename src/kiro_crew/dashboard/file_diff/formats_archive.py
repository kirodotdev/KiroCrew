"""The ``listing`` normalizer: an archive's entries, one per line, never extracted.

A zip (``.zip``, ``.jar``, ``.whl``) is listed from its central directory after
the shared inventory vet; a tar (plain or compressed) is walked header by header
in stream mode, so no member's data is held or written anywhere.
"""

from __future__ import annotations

import re
import stat
import struct
import tarfile
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from typing import IO, Any, cast

from kiro_crew.dashboard.file_diff import fingerprint, safe_open
from kiro_crew.dashboard.file_diff.formats_docs import vet_zip_handle
from kiro_crew.dashboard.file_diff.formats_stream import NormalizeStop, Sink

# Optional: a Python built without ``_bz2`` or ``_lzma`` still starts the gateway;
# only a tar compressed that way is ``unsupported`` there.
try:
    import bz2
except ImportError:  # pragma: no cover - depends on how Python was built
    bz2 = None  # type: ignore[assignment]
try:
    import lzma
except ImportError:  # pragma: no cover - depends on how Python was built
    lzma = None  # type: ignore[assignment]

_CODEC_ERRORS: tuple[type[BaseException], ...] = (zlib.error, OSError, EOFError) + (
    (lzma.LZMAError,) if lzma is not None else ()
)

#: Entries one archive may list. Every entry is held to be sorted, so this
#: bounds memory as well as the output.
LISTING_MAX_MEMBERS = 100_000
#: Characters of entry names one listing may hold before it is sorted.
LISTING_MAX_NAME_CHARS = 64 * 1024 * 1024
#: Body bytes one tar extension header (a GNU long name or link, a PAX or
#: Solaris extended header) may declare. A real one holds a path of a few KiB;
#: ``tarfile`` parses a PAX body into a dict worth many times its bytes.
TAR_EXTENSION_MAX_BYTES = 64 * 1024
#: Body bytes one chain of extension headers (each read while the next is
#: parsed, so all held at once) may declare, and the links it may have.
TAR_EXTENSIONS_MAX_BYTES = 256 * 1024
TAR_EXTENSION_CHAIN_MAX = 16
#: Body bytes every global PAX header of one walk may declare together: each is
#: merged into the headers of every later member.
TAR_GLOBAL_PAX_MAX_BYTES = 64 * 1024
_TAR_EXTENSION_TYPES = (
    tarfile.GNUTYPE_LONGNAME,
    tarfile.GNUTYPE_LONGLINK,
    tarfile.XHDTYPE,
    tarfile.XGLTYPE,
    tarfile.SOLARIS_XHDTYPE,
)
#: Most bytes one step of a tar walk reads from the file or expands from it.
_STEP_BYTES = 64 * 1024
#: Memory an xz stream's decoder may use: ``xz -9`` needs 65 MiB, so every
#: standard preset fits.
_XZ_MEMLIMIT = 128 * 1024 * 1024
#: A compressed stream's first bytes. A plain tar starts with its first member's
#: name, so each pattern is long enough that no likely name matches it: gzip's
#: magic plus its deflate method, bzip2's header plus its first block's magic.
_TAR_MAGIC = (
    (re.compile(rb"\x1f\x8b\x08"), "gz"),
    (re.compile(rb"BZh[1-9]1AY&SY"), "bz2"),
    (re.compile(rb"\xfd7zXZ\x00"), "xz"),
)
#: Bytes :func:`_compression` reads to tell them apart.
_MAGIC_BYTES = 10
_ESCAPES = str.maketrans({"\t": "\\t", "\n": "\\n", "\r": "\\r", "\\": "\\\\"})
_ESCAPED_CHARS = ("\t", "\n", "\r", "\\")


#: One listing row before it is written: name, size, crc, and the attributes
#: (type, mode, link target) that can change while the other three do not.
_Entry = tuple[str, int, str, str]
#: The type letter of a tar member, as ``ls -l`` spells it; a sparse member is ``S``.
_TAR_TYPE_LETTERS = {
    tarfile.REGTYPE: "-",
    tarfile.AREGTYPE: "-",
    tarfile.CONTTYPE: "-",
    tarfile.DIRTYPE: "d",
    tarfile.SYMTYPE: "l",
    tarfile.LNKTYPE: "h",
    tarfile.CHRTYPE: "c",
    tarfile.BLKTYPE: "b",
    tarfile.FIFOTYPE: "p",
    tarfile.GNUTYPE_SPARSE: "S",
}
#: The type letter of a zip entry from the Unix mode its external attributes hold.
_ZIP_TYPE_LETTERS = (
    (stat.S_ISLNK, "l"),
    (stat.S_ISDIR, "d"),
    (stat.S_ISREG, "-"),
)


def _zip_attrs(info: zipfile.ZipInfo) -> str:
    """``<type> <mode>`` of a zip entry; ``- -`` when the archive records no Unix mode.

    A symbolic link's target is its stored bytes, so the crc column already
    shows a retarget.
    """
    mode = info.external_attr >> 16
    if info.create_system != 3 or not mode:
        return ("d" if info.is_dir() else "-") + " -"
    # A writer that stores the permission bits alone leaves the type to the name.
    if info.is_dir():
        fallback = "d"
    elif not stat.S_IFMT(mode):
        fallback = "-"
    else:
        fallback = "?"
    letter = next((ch for test, ch in _ZIP_TYPE_LETTERS if test(mode)), fallback)
    return f"{letter} {stat.S_IMODE(mode):04o}"


#: The ZIP64 end record plus its locator (56 + 20 bytes), which sit between the
#: central directory and the classic end record.
_ZIP64_TAIL = 76


def _count_zip_records(fh: IO[bytes], sink: Sink) -> None:
    """Refuse a central directory holding more than :data:`LISTING_MAX_MEMBERS` records.

    ``zipfile`` builds one ``ZipInfo`` per record it finds in the directory's
    declared bytes, whatever count the end record declares, and the vet caps those
    bytes only at 512 per member: a directory of bare 46-byte records holds about
    eleven times the member cap. So the records are counted here, from the same
    end record and in the same way ``zipfile`` walks them, before it builds any.
    A directory ``zipfile`` would refuse is left for it to refuse.
    """
    try:
        endrec = zipfile._EndRecData(fh)  # type: ignore[attr-defined]
    except OSError as exc:
        raise NormalizeStop("unreadable") from exc
    if not endrec:
        raise NormalizeStop("unreadable")
    size = endrec[zipfile._ECD_SIZE]  # type: ignore[attr-defined]
    location = endrec[zipfile._ECD_LOCATION]  # type: ignore[attr-defined]
    fh.seek(location)
    if (
        endrec[zipfile._ECD_SIGNATURE] == b"PK\x06\x06"  # type: ignore[attr-defined]
        and fh.read(4) == b"PK\x05\x06"
    ):
        # A ``zipfile`` from before its ZIP64 end-record fix leaves the location at
        # the classic end record of a ZIP64 archive and subtracts the ZIP64 record
        # and locator itself: the directory ends that much earlier.
        location -= _ZIP64_TAIL
    start = location - size
    if start < 0:
        raise NormalizeStop("unreadable")
    fh.seek(start)
    directory = fh.read(size)
    record = zipfile.sizeCentralDir  # type: ignore[attr-defined]
    pos = count = 0
    while pos + record <= len(directory) and directory[pos : pos + 4] == b"PK\x01\x02":
        count += 1
        if count > LISTING_MAX_MEMBERS:
            raise NormalizeStop("too_large")
        if count % 4096 == 0:
            sink.check()
        name_len, extra_len, comment_len = struct.unpack_from("<3H", directory, pos + 28)
        pos += record + name_len + extra_len + comment_len


def _zip_entries(src: Path, sink: Sink) -> list[_Entry]:
    with safe_open.open_read(src) as fh:
        vet_zip_handle(fh, max_members=LISTING_MAX_MEMBERS)
        _count_zip_records(fh, sink)
        fh.seek(0)
        try:
            with zipfile.ZipFile(fh) as archive:
                infos = archive.infolist()
        except zipfile.BadZipFile as exc:
            raise NormalizeStop("unreadable") from exc
    sink.check()
    redacted = sink.redact is not None
    return [
        (
            info.filename,
            info.file_size,
            fingerprint.shown(f"{info.CRC:08x}", redacted=redacted, key=sink.checksum_key),
            _zip_attrs(info),
        )
        for info in infos
    ]


def _compression(head: bytes) -> str:
    """``gz``, ``bz2`` or ``xz`` from a tar file's first bytes; ``""`` for a plain tar."""
    for magic, kind in _TAR_MAGIC:
        if magic.match(head):
            return kind
    return ""


class _TarReader:
    """The tar stream of *fh* for ``tarfile``'s ``r|`` mode, expanded in bounded steps.

    ``tarfile``'s own ``r|*`` decompresses each 10 KiB of input in one unbounded
    call and serves its reads from that buffer: a few hundred bytes of bzip2 or
    xz expand to gigabytes before the next read reaches the file. Here every step
    expands at most :data:`_STEP_BYTES` and checks the deadline first, so advancing
    past a large member stops on time and memory stays at a few steps.
    """

    def __init__(self, fh: IO[bytes], kind: str, sink: Sink) -> None:
        self._fh = fh
        self._kind = kind
        self._sink = sink
        self._out = bytearray()
        self._input = b""
        self._inflater: Any = self._new_inflater() if kind else None

    def _new_inflater(self) -> Any:
        if self._kind == "gz":
            return zlib.decompressobj(wbits=31)
        if (self._kind == "bz2" and bz2 is None) or (self._kind != "bz2" and lzma is None):
            raise NormalizeStop("unsupported")  # this Python has no such codec
        if self._kind == "bz2":
            return bz2.BZ2Decompressor()
        # An xz header names its own dictionary size, up to 1.5 GiB; past the
        # limit the decompressor refuses and the listing answers ``unreadable``.
        return lzma.LZMADecompressor(memlimit=_XZ_MEMLIMIT)

    def _next_input(self) -> bytes:
        data, self._input = self._input, b""
        return data or self._fh.read(_STEP_BYTES)

    def _step(self) -> bool:
        """Append one bounded step of the tar stream to the buffer; False at its end."""
        self._sink.check()
        if self._inflater is None:
            data = self._fh.read(_STEP_BYTES)
            self._out += data
            return bool(data)
        inflater = self._inflater
        if inflater.eof:
            # What follows a finished stream is either another stream of the same
            # kind (concatenated files) or trailing padding, which ends the tar.
            rest = inflater.unused_data + self._input
            if self._kind == "xz":
                # xz allows null stream padding between concatenated streams.
                rest = rest.lstrip(b"\0")
                while not rest:
                    more = self._fh.read(_STEP_BYTES)
                    if not more:
                        break
                    self._sink.check()
                    rest = more.lstrip(b"\0")
            while len(rest) < _MAGIC_BYTES:
                more = self._fh.read(_STEP_BYTES)
                if not more:
                    break
                rest += more
            if _compression(rest) != self._kind:
                self._input = b""
                return False
            self._input = rest
            inflater = self._inflater = self._new_inflater()
        if self._kind == "gz":
            data = inflater.unconsumed_tail or self._next_input()
        else:
            data = self._next_input() if inflater.needs_input else b""
        if not data and (self._kind == "gz" or inflater.needs_input):
            return False
        self._out += inflater.decompress(data, _STEP_BYTES)
        return True

    def read(self, size: int = -1) -> bytes:
        try:
            while (size < 0 or len(self._out) < size) and self._step():
                pass
        except _CODEC_ERRORS as exc:
            raise tarfile.ReadError("corrupt compressed stream") from exc
        if size < 0:
            size = len(self._out)
        data = bytes(self._out[:size])
        del self._out[:size]
        return data


class _BoundedTarInfo(tarfile.TarInfo):
    """A tar header that refuses an oversized extension before its body is read.

    A GNU long name or link, a PAX header and a Solaris extended header each
    declare their body's size in the header before it; ``tarfile`` reads that
    whole body into memory (and keeps a long name) before the member reaches
    the listing loop, so the size is checked here, ahead of the read.
    """

    #: The walk's budget, set on the per-walk subclass ``_tar_entries`` makes.
    budget: _ExtensionBudget
    #: An old GNU sparse member's extent map as one CRC-32 (``_proc_sparse``).
    extents_crc: int

    def _proc_member(self, archive: Any) -> Any:
        if self.type in _TAR_EXTENSION_TYPES:
            self.budget.charge(self.type, self.size)
        else:
            self.budget.chain_ended()
        # ``TarInfo._proc_member`` is the one dispatch every header passes through
        # (3.12 to 3.14), but typeshed does not declare it.
        return super()._proc_member(archive)  # type: ignore[misc]

    # A sparse member's extent map is read whole by ``tarfile`` (old GNU
    # extension blocks, the GNU 1.0 map at the start of the data) and its length
    # is the archive's to choose. A listing keeps no map: these read past it, and
    # the old GNU map is kept only as one CRC; each read still goes through
    # ``_TarReader``'s deadline.

    def _proc_sparse(self, archive: Any) -> Any:
        structs, isextended, origsize = self._sparse_structs  # type: ignore[attr-defined]
        del self._sparse_structs  # type: ignore[attr-defined]
        extents = zlib.crc32(b"".join(b"%d %d\n" % pair for pair in structs))
        while isextended:
            block = archive.fileobj.read(tarfile.BLOCKSIZE)
            if len(block) != tarfile.BLOCKSIZE:
                raise tarfile.ReadError("truncated sparse header")
            extents = zlib.crc32(block[:504], extents)
            isextended = bool(block[504])
        self.sparse = None
        self.extents_crc = extents
        self.offset_data = archive.fileobj.tell()
        archive.offset = self.offset_data + self._block(self.size)  # type: ignore[attr-defined]
        self.size = origsize
        return self

    def _proc_gnusparse_10(self, next: Any, pax_headers: Any, archive: Any) -> None:  # noqa: A002
        block = archive.fileobj.read(tarfile.BLOCKSIZE)
        first, _sep, rest = block.partition(b"\n")
        if not _sep or not first.strip().isdigit():
            raise tarfile.ReadError("bad sparse map")
        lines_left = int(first) * 2 - rest.count(b"\n")
        while lines_left > 0:
            block = archive.fileobj.read(tarfile.BLOCKSIZE)
            if not block:
                raise tarfile.ReadError("truncated sparse map")
            lines_left -= block.count(b"\n")
        next.offset_data = archive.fileobj.tell()
        next.sparse = []

    def _proc_gnusparse_01(self, next: Any, pax_headers: Any) -> None:  # noqa: A002
        next.sparse = []

    def _proc_gnusparse_00(self, next: Any, raw_headers: Any) -> None:  # noqa: A002
        next.sparse = []


class _ExtensionBudget:
    """What one tar walk's extension headers may hold, charged before each body is read.

    ``tarfile`` reads an extension's body, then the next header inside the same
    call, so every body of a chain of extensions is held at once (and each link
    is one more stack frame): a chain shares :data:`TAR_EXTENSIONS_MAX_BYTES` and
    :data:`TAR_EXTENSION_CHAIN_MAX` links. A global PAX header is merged into the
    archive's headers for the rest of the walk, so all of them share
    :data:`TAR_GLOBAL_PAX_MAX_BYTES`.
    """

    def __init__(self) -> None:
        self._global_left = TAR_GLOBAL_PAX_MAX_BYTES
        self.chain_ended()

    def chain_ended(self) -> None:
        self._chain_left = TAR_EXTENSIONS_MAX_BYTES
        self._links_left = TAR_EXTENSION_CHAIN_MAX

    def charge(self, kind: bytes, size: int) -> None:
        self._links_left -= 1
        self._chain_left -= size
        if kind == tarfile.XGLTYPE:
            self._global_left -= size
        if (
            min(self._links_left, self._chain_left, self._global_left) < 0
            or size > TAR_EXTENSION_MAX_BYTES
        ):
            raise NormalizeStop("too_large")


def _is_hashable(member: tarfile.TarInfo) -> bool:
    """A regular member, or an old GNU sparse one, whose stored bytes can be hashed.

    A PAX sparse member is not: its size is the expanded size and the walk keeps
    no map of it (``sparse`` is ``[]``). The old GNU type is: the walk keeps its
    map as one CRC and sets ``sparse`` to ``None``.
    """
    return member.isfile() and not member.issparse()


def _member_crc(archive: tarfile.TarFile, member: tarfile.TarInfo, sink: Sink) -> str:
    """The CRC-32 of a regular member's bytes, the column a zip entry carries.

    The stream is read once, in bounded steps, and the walk reads every member's
    bytes anyway to reach the next header, so this adds no read. Without it two
    versions that replace a member with other bytes of the same size list alike.
    """
    if member.type == tarfile.GNUTYPE_SPARSE:
        return _stored_crc(archive, cast(_BoundedTarInfo, member), sink)
    stream = archive.extractfile(member)
    if stream is None:
        return "-"
    crc = 0
    while True:
        chunk = stream.read(_STEP_BYTES)
        if not chunk:
            return f"{crc:08x}"
        sink.check()  # a sparse member expands without reading the file
        crc = zlib.crc32(chunk, crc)


def _stored_crc(archive: tarfile.TarFile, member: _BoundedTarInfo, sink: Sink) -> str:
    """An old GNU sparse member's CRC-32: its extent map, then the bytes it stores.

    The map says where each stored extent lands, so moving one is a change too.
    The holes are never expanded: this reads the member's bytes up to the next
    header (``archive.offset``, which a PAX ``size`` record may have moved), the
    bytes the walk reads past anyway.
    """
    stream = cast(IO[bytes], archive.fileobj)
    stream.seek(member.offset_data)
    crc, left = member.extents_crc, archive.offset - member.offset_data
    while left > 0:
        chunk = stream.read(min(left, _STEP_BYTES))
        if not chunk:
            raise tarfile.ReadError("truncated sparse member")
        sink.check()
        crc = zlib.crc32(chunk, crc)
        left -= len(chunk)
    return f"{crc:08x}"


def _tar_attrs(member: tarfile.TarInfo) -> str:
    """``<type> <mode>`` of a tar member: the type letter and the Unix permission bits.

    The link target is its own column (:func:`write_listing`).
    """
    sparse_type = member.type == tarfile.GNUTYPE_SPARSE or member.issparse()
    letter = "S" if sparse_type else _TAR_TYPE_LETTERS.get(member.type, "?")
    return f"{letter} {stat.S_IMODE(member.mode):04o}"


def _link_target(member: tarfile.TarInfo) -> str:
    """The target a symbolic or hard link names; ``""`` for any other member."""
    return member.linkname if member.issym() or member.islnk() else ""


def _tar_entries(src: Path, sink: Sink) -> list[tuple[str, int, str, str, str]]:
    entries: list[tuple[str, int, str, str, str]] = []
    names_left = LISTING_MAX_NAME_CHARS
    try:
        with safe_open.open_read(src) as raw:
            kind = _compression(raw.read(_MAGIC_BYTES))
            raw.seek(0)
            reader = cast(IO[bytes], _TarReader(raw, kind, sink))
            # One header class per walk carries the walk's budget: ``tarfile.open``
            # reads the first header itself, before any later hook could attach it.
            walk_info = type("_WalkTarInfo", (_BoundedTarInfo,), {"budget": _ExtensionBudget()})
            with tarfile.open(fileobj=reader, mode="r|", tarinfo=walk_info) as archive:
                while True:
                    member = archive.next()
                    # Stream mode keeps every member it yields, each with its
                    # own copy of the global PAX headers; the listing keeps none.
                    # (``members`` is the list ``next`` appends to; typeshed omits it.)
                    archive.members.clear()  # type: ignore[attr-defined]
                    if member is None:
                        break
                    if len(entries) % 256 == 0:
                        sink.check()
                    if len(entries) >= LISTING_MAX_MEMBERS:
                        raise NormalizeStop("too_large")
                    name = member.name + ("/" if member.isdir() else "")
                    target = _link_target(member)
                    # A link target is a path as long as a name, so it shares
                    # the names' budget.
                    names_left -= len(name) + len(target)
                    if names_left < 0:
                        raise NormalizeStop("too_large")
                    entries.append(
                        (
                            name,
                            member.size if member.isfile() else 0,
                            fingerprint.shown(
                                _member_crc(archive, member, sink) if _is_hashable(member) else "-",
                                redacted=sink.redact is not None,
                                key=sink.checksum_key,
                            ),
                            _tar_attrs(member),
                            target,
                        )
                    )
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise NormalizeStop("unreadable") from exc
    return entries


def _path_key(name: str) -> tuple[str, ...]:
    """The path an extract writes a member to, spelled one way, for sorting.

    A directory's trailing slash, a leading ``./`` or ``/``, a doubled slash and a
    ``.`` component are spellings of one path: ``./item``, ``item/`` and ``a//./b``
    sort as ``item`` and ``a/b``. A ``..`` component is kept as written: where an
    extract puts such a member depends on the tool (a tar tool, ``ZipFile.extractall``),
    so a name with one is its own path here. An archive path is always ``/``
    separated, so it is read as a POSIX path on every platform.
    """
    return tuple(part for part in PurePosixPath(name).parts if part.strip("/"))


def write_listing(src: Path, sink: Sink) -> None:
    """``name<TAB>size<TAB>crc<TAB>type mode[<TAB>-> target]`` per entry, sorted by path.

    Entries with the same path keep the order the archive stores them in.

    The columns after the crc are the type and Unix mode, and a symbolic or hard
    link's target. A tar entry that is not a regular file has crc ``-``, and so
    has a PAX sparse member: the walk keeps no map of it, so its extents are not
    compared. An old GNU sparse member's crc covers its extent map and the bytes
    it stores, never its expanded holes. A link target is masked and escaped as a
    name is.

    A tab, newline or backslash in a name is escaped so one entry stays one line;
    a name that holds one goes through the audience's pass first (:meth:`Sink.masked`).
    """
    with safe_open.open_read(src) as fh:
        is_zip = fh.read(4) in (b"PK\x03\x04", b"PK\x05\x06")
    rows: list[tuple[str, int, str, str, str]] = (
        [(*entry, "") for entry in _zip_entries(src, sink)] if is_zip else _tar_entries(src, sink)
    )
    # By path alone, and stable: two entries with one path keep the archive's
    # order (the later one is what an extract leaves), so swapping them is a change.
    rows.sort(key=lambda row: _path_key(row[0]))
    for count, (name, size, crc, attrs, target) in enumerate(rows):
        if count % 4096 == 0:
            sink.check()
        shown = sink.masked(name, _ESCAPED_CHARS).translate(_ESCAPES)
        line = f"{shown}\t{size}\t{crc}\t{attrs}"
        if target:
            line += "\t-> " + sink.masked(target, _ESCAPED_CHARS).translate(_ESCAPES)
        sink.write(line + "\n")
