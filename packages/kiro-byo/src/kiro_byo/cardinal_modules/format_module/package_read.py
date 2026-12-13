"""Read bounded source parts of ZIP-based formats, using Crew's inventory guard.
No extraction, XML execution, nested archive traversal, or file mutation.
"""
from __future__ import annotations
import stat
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from .formats import _regular, FormatError
from ...data_encoding import decode_text

MAX_ARCHIVE = 64 * 1024 * 1024
MAX_MEMBERS = 4096
MAX_PART = 1024 * 1024
# Only source text parts; never unpickle, execute macros, or follow relationships.
PART_SUFFIXES = frozenset(('.xml','.rels','.opf','.ncx','.xhtml','.html','.htm','.css','.svg',
    '.json','.txt','.csv','.tsv','.md','.ini','.yaml','.yml','.toml','.srt','.ass','.ssa','.vtt','.ttml','.lrc'))


def _safe_name(info: zipfile.ZipInfo, allowed) -> bool:
    name = info.filename
    parts = name.rstrip('/').split('/')
    # Reject Windows aliases, traversal, alternate data streams and link entries.
    if (not name or info.orig_filename != name or '\\' in name or ':' in name
        or any(ord(c) < 32 for c in name)
        or any(p in ('', '.', '..') or p.endswith((' ', '.')) for p in parts)):
        return False
    if any(p.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))} for p in parts):
        return False
    kind = stat.S_IFMT(info.external_attr >> 16)
    return kind in (0, stat.S_IFREG, stat.S_IFDIR) and allowed(PurePosixPath(*parts))


def read_package(path: Path, member: str | None, encoding: str, check, allowed) -> tuple[list[str], str]:
    try:
        from kiro_crew.zip_vet import TAIL_WINDOW, vet_zip_inventory_bytes, ZipInventoryRejected
    except ImportError as exc:
        raise FormatError('package mode requires the installed Crew ZIP inventory guard') from exc
    check()
    try:
        with _regular(path) as (handle, size):
            if not 0 < size <= MAX_ARCHIVE:
                raise FormatError('package exceeds 64 MiB input limit')
            if handle.read(4) not in (b'PK\x03\x04', b'PK\x05\x06'):
                raise FormatError('package mode requires ZIP container bytes')
            handle.seek(max(0, size-TAIL_WINDOW))
            vet_zip_inventory_bytes(handle.read(TAIL_WINDOW), max_members=MAX_MEMBERS)
            handle.seek(0)
            with zipfile.ZipFile(handle) as archive:
                entries = archive.infolist()
                if len(entries) > MAX_MEMBERS or len({i.filename.casefold() for i in entries}) != len(entries):
                    raise FormatError('package has too many entries or ambiguous names')
                visible = {}
                for info in entries:
                    check()
                    if _safe_name(info, allowed):
                        visible[info.filename] = info
                if member is None:
                    rows = [f'{name}\t{info.file_size} bytes' for name, info in visible.items()]
                    return rows, 'ZIP package inventory; unsafe or sensitive paths omitted; no extraction.'
                info = visible.get(member)
                if info is None or info.is_dir():
                    raise FormatError('package member is unavailable or blocked')
                if PurePosixPath(member).suffix.lower() not in PART_SUFFIXES and member != 'mimetype':
                    raise FormatError('only source text package members are supported')
                if info.flag_bits & 1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise FormatError('encrypted or unsupported compression method')
                if info.file_size > MAX_PART:
                    raise FormatError('package member exceeds 1 MiB text limit')
                with archive.open(info) as source:
                    raw = source.read(MAX_PART+1)
                check()
                if len(raw) != info.file_size or len(raw) > MAX_PART:
                    raise FormatError('package member size mismatch')
                try:
                    text, codec, _ = decode_text(raw, encoding)
                except (ValueError, LookupError) as exc:
                    raise FormatError("package member is not valid source text in selected encoding") from exc
                return text.splitlines(), f'Original package source text ({codec}); no XML interpretation, extraction or layout rendering.'
    except (ZipInventoryRejected, zipfile.BadZipFile, zlib.error, NotImplementedError, UnicodeError, LookupError) as exc:
        raise FormatError('package rejected or source text unavailable') from exc
