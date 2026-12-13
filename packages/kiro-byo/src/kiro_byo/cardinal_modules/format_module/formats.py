"""Bounded format hints and original-byte media intake. Recognition is not parsing.
The caller owns authorization. No network, executable loading, or conversion.
"""
from __future__ import annotations
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from ...data_encoding import BOMS

from .coverage import HINTS, extension_key

class FormatError(ValueError):
    pass

@contextmanager
def _regular(path: Path):
    # The existing sandbox resolves canonical paths before this function.
    # Avoid reading devices, and recheck file identity before/after IO.
    if not path.is_file() or path.resolve(strict=True) != path:
        raise FormatError("format inspection requires a canonical regular file")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        before = os.fstat(handle.fileno())
        if not stat.S_ISREG(before.st_mode) or not os.path.samestat(before, path.stat()) or path.resolve(strict=True) != path:
            raise FormatError("file path changed before read")
        yield handle, before.st_size
        after = os.fstat(handle.fileno())
        if ((before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
                or not os.path.samestat(after, path.stat()) or path.resolve(strict=True) != path):
            raise FormatError("file changed during read")

def raster_mime(head: bytes) -> str | None:
    try:
        from kiro_crew.messaging.raster import sniff_raster_mime
    except ImportError:
        # Standalone BYO: use the same existing wire admission for the three
        # supported native tool-result formats; no new image decoder.
        if head.startswith(b"\x89PNG\r\n\x1a\n"): return "image/png"
        if head.startswith(b"\xff\xd8\xff"): return "image/jpeg"
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP": return "image/webp"
        return None
    return sniff_raster_mime(head)

def _signature(head: bytes) -> str | None:
    raster = raster_mime(head)
    if raster: return raster
    for magic, hint in ((b"%PDF-", "PDF"), (b"PK\x03\x04", "ZIP container"), (b"PK\x05\x06", "ZIP container"), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "OLE compound container"), (b"\x1a\x45\xdf\xa3", "EBML container (e.g. MKV/WebM)"), (b"fLaC", "FLAC"), (b"OggS", "Ogg container"), (b"ID3", "ID3 header (often MP3)"), (b"GIF87a", "GIF"), (b"GIF89a", "GIF"), (b"II*\x00", "TIFF"), (b"MM\x00*", "TIFF"), (b"7z\xbc\xaf\x27\x1c", "7z"), (b"Rar!\x1a\x07", "RAR"), (b"\x1f\x8b", "gzip"), (b"SQLite format 3\x00", "SQLite"), (b"MZ", "MZ executable-family header"), (b"\x7fELF", "ELF"), (b"WEBVTT", "WebVTT text header"), (b"PG", "possible PGS subtitle header")):
        if head.startswith(magic): return hint
    if head[:4] == b"RIFF" and head[8:12] in (b"WAVE", b"AVI "): return "RIFF/" + head[8:12].decode("ascii").strip()
    for magic, hint in ((b"\x93NUMPY", "NumPy array header"), (b"GGUF", "GGUF header"),
                        (b"glTF", "GLB header"), (b"\x89HDF\r\n\x1a\n", "HDF5 header"),
                        (b"PAR1", "possible Parquet header"), (b"Obj\x01", "Avro object container"),
                        (b"ARROW1", "Arrow file header"), (b"BLENDER", "Blender header"),
                        (b"8BPS", "Photoshop header"), (b"MThd", "MIDI header"),
                        (b"wOFF", "WOFF header"), (b"wOF2", "WOFF2 header"),
                        (b"vhdxfile", "VHDX header"), (b"QFI\xfb", "QCOW header"),
                        (b"\xfd7zXZ\x00", "XZ header"), (b"BZh", "bzip2 header"),
                        (b"\x28\xb5\x2f\xfd", "Zstandard header"), (b"MSCF", "CAB header")):
        if head.startswith(magic): return hint
    if len(head) >= 132 and head[128:132] == b"DICM": return "DICOM preamble marker"
    if head[4:8] == b"ftyp": return "ISO base media container (brand not codec validation)"
    return None

def _wave_header(head: bytes, size: int) -> dict:
    """Inspect bounded RIFF chunks; never scan samples or trust chunk lengths."""
    declared_end = 8 + int.from_bytes(head[4:8], "little")
    if declared_end < 12 or declared_end > size:
        return {}
    out = {}
    cursor = 12
    while cursor + 8 <= min(len(head), declared_end):
        kind = head[cursor:cursor+4]
        length = int.from_bytes(head[cursor+4:cursor+8], "little")
        start = cursor + 8
        end = start + length
        if end + (length & 1) > declared_end:
            break
        if kind == b"fmt " and length >= 16 and start+16 <= len(head):
            fields = head[start:start+16]
            out.update({"declared_format_tag": int.from_bytes(fields[:2], "little"),
                        "channels": int.from_bytes(fields[2:4], "little"),
                        "sample_rate_hz": int.from_bytes(fields[4:8], "little"),
                        "declared_block_align": int.from_bytes(fields[12:14], "little"),
                        "bits_per_sample": int.from_bytes(fields[14:16], "little")})
        elif kind == b"data":
            out["declared_data_bytes"] = length
            break
        cursor = end + (length & 1)
    align = out.get("declared_block_align", 0)
    if align and out.get("declared_format_tag") == 1 and "declared_data_bytes" in out and out["declared_data_bytes"] % align == 0:
        out["declared_sample_frames"] = out["declared_data_bytes"] // align
    return out


def _header_details(head: bytes, size: int) -> dict:
    # Only fixed headers: no archive expansion, object deserialization, codec
    # decoding, database opening or executable loading. Values are untrusted.
    if head.startswith(b"\x89PNG\r\n\x1a\n") and len(head) >= 29 and head[8:16] == b"\x00\x00\x00\rIHDR":
        width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        if width and height:
            return {"width_px": width, "height_px": height, "declared_bit_depth": head[24], "declared_color_type": head[25]}
    if head.startswith((b"GIF87a", b"GIF89a")) and len(head) >= 10:
        return {"width_px": int.from_bytes(head[6:8], "little"), "height_px": int.from_bytes(head[8:10], "little")}
    if head.startswith(b"fLaC") and len(head) >= 42 and head[4] & 0x7f == 0 and head[5:8] == b"\x00\x00\x22":
        fields = int.from_bytes(head[18:26], "big")
        return {"sample_rate_hz": fields >> 44, "channels": ((fields >> 41) & 7) + 1,
                "bits_per_sample": ((fields >> 36) & 31) + 1, "declared_total_samples": fields & ((1 << 36) - 1)}
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return _wave_header(head, size)
    if head[4:8] == b"ftyp" and len(head) >= 12:
        return {"major_brand_hex": head[8:12].hex()}
    if head.startswith(b"glTF") and len(head) >= 12:
        return {"declared_version": int.from_bytes(head[4:8], "little"),
                "declared_bytes": int.from_bytes(head[8:12], "little"),
                "declared_size_matches": int.from_bytes(head[8:12], "little") == size}
    if head.startswith(b"GGUF") and len(head) >= 8:
        return {"declared_version_le": int.from_bytes(head[4:8], "little")}
    if head.startswith(b"\x93NUMPY") and len(head) >= 8:
        return {"declared_version": list(head[6:8])}
    return {}


def inspect(path: Path, check) -> dict:
    check()
    with _regular(path) as (handle, size):
        head = handle.read(4096)
        check()
    bom = next((codec for marker, codec in BOMS if head.startswith(marker)), None)
    signature = _signature(head)
    ext = extension_key(path.name, path.suffix)
    hints = HINTS.get(ext, [])
    return {"extension": path.suffix.lower(), "format_key": ext, "extension_hints": hints,
            "bytes": size, "signature_hint": signature, "unicode_bom": bom,
            "header_details": _header_details(head, size),
            "original_mime_hint": original_mime(head, path.suffix),
            "coverage": "metadata only; no decoded contents, codec validation or model input claimed"}

def _read_bounded(path: Path, check, *, max_bytes: int) -> bytes:
    check()
    with _regular(path) as (handle, size):
        if size <= 0 or size > max_bytes:
            raise FormatError("media exceeds caller data budget")
        data = handle.read(size + 1)
        check()
        if len(data) != size:
            raise FormatError("media size changed during read")
    return data


def read_raster(path: Path, check, *, max_bytes: int) -> tuple[str, bytes]:
    """Compatibility entry point for bounded original raster bytes."""
    data = _read_bounded(path, check, max_bytes=max_bytes)
    mime = raster_mime(data[:32])
    if not mime or not mime.startswith("image/"):
        raise FormatError("unrecognized raster signature; no automatic conversion")
    check()
    return mime, data


# MIME identification for original-data handoff, not decoder validation.
# Require a matching suffix for non-image containers to avoid guessing e.g.
# MP4 from a HEIF image or an audio-only M4A file with an ISO-BMFF header.
def original_mime(head: bytes, suffix: str) -> str | None:
    raster = raster_mime(head)
    if raster:
        return raster
    suffix = suffix.lower()
    if suffix == ".pdf" and head.startswith(b"%PDF-"):
        return "application/pdf"
    if suffix == ".wav" and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio/wav"
    if suffix == ".flac" and head.startswith(b"fLaC"):
        return "audio/flac"
    if suffix == ".mp4" and head[4:8] == b"ftyp" and head[8:12] in {
        b"isom", b"iso2", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1", b"M4V ",
    }:
        return "video/mp4"
    return None


def read_original(path: Path, check, *, max_bytes: int) -> tuple[str, bytes]:
    """Read a bounded original file without decoding, rendering or conversion."""
    data = _read_bounded(path, check, max_bytes=max_bytes)
    mime = original_mime(data[:4096], path.suffix)
    if not mime:
        raise FormatError("unrecognized or unsupported original media signature; no automatic conversion")
    check()
    return mime, data
