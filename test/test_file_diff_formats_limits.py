"""The file diff normalizers' bounds: streamed memory, size ceilings, inventory vets, deadline."""

from __future__ import annotations

import bz2
import gzip
import io
import lzma
import math
import struct
import tarfile
import tracemalloc
import zipfile
from pathlib import Path

import pytest

from kiro_crew.dashboard.file_diff import formats_archive, formats_docs, formats_stream
from kiro_crew.dashboard.file_diff.formats import normalize_to_file

_ABC = f"{zipfile.crc32(b'abc'):08x}"

#: Deadlines no clock reading crosses, and one every reading has passed.
_NEVER = math.inf
_PASSED = -math.inf


def _run(kind, view, src: Path, tmp_path: Path, deadline: float = _NEVER):
    dst = tmp_path / "out.txt"
    return normalize_to_file(kind, view, src, dst, deadline=deadline), dst


def test_a_300_mb_text_side_streams_in_bounded_memory(tmp_path):
    src = tmp_path / "big.txt"
    line = b"0123456789 abcdefghijklmnopqrstuvwxyz ABCDEFGHIJKLMNOPQRSTUVWXYZ\r\n"
    block = line * ((1 << 20) // len(line))
    with open(src, "wb") as fh:
        for _ in range(300 * (1 << 20) // len(block) + 1):
            fh.write(block)
    size = src.stat().st_size
    assert size >= 300 * 1024 * 1024
    tracemalloc.start()
    try:
        result, dst = _run("text", "text", src, tmp_path)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    try:
        assert result.ok
        assert peak < 64 * 1024 * 1024
        assert dst.stat().st_size == size - size // len(line)  # each \r\n became \n
    finally:
        src.unlink()
        dst.unlink()


def test_pretty_past_the_parse_ceiling_is_too_large(tmp_path, monkeypatch):
    monkeypatch.setattr(formats_stream, "STRUCTURED_MAX_BYTES", 64)
    src = tmp_path / "a.json"
    src.write_text('{"a": "' + "x" * 100 + '"}', encoding="utf-8")
    result, _dst = _run("json", "pretty", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")
    result, _dst = _run("json", "text", src, tmp_path)
    assert result.ok  # the engine's fallback view still works


def test_a_side_past_the_parse_ceiling_is_refused_before_it_is_parsed(tmp_path, monkeypatch):
    # The parse builds the whole object tree, so the size check comes first: a side one
    # byte over the ceiling must never reach `json.loads`.
    assert formats_stream.STRUCTURED_MAX_BYTES == 16 * 1024 * 1024

    def no_parse(*_args, **_kwargs):
        raise AssertionError("an over-ceiling side must not be parsed")

    monkeypatch.setattr(formats_stream.json, "loads", no_parse)
    src = tmp_path / "big.json"
    src.write_bytes(b"[" + b"{}," * (formats_stream.STRUCTURED_MAX_BYTES // 3) + b"{}]")
    for kind, view in (("json", "pretty"), ("notebook", "cells")):
        result, _dst = _run(kind, view, src, tmp_path)
        assert (result.ok, result.reason) == (False, "too_large")


def test_notebook_past_the_parse_ceiling_is_too_large(tmp_path, monkeypatch):
    monkeypatch.setattr(formats_stream, "STRUCTURED_MAX_BYTES", 8)
    src = tmp_path / "n.ipynb"
    src.write_text('{"cells": []}', encoding="utf-8")
    result, _dst = _run("notebook", "cells", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")


def test_output_past_its_ceiling_is_too_large(tmp_path):
    src = tmp_path / "a.txt"
    src.write_text("x" * 100, encoding="utf-8")
    sink_out = io.StringIO()
    sink = formats_stream.Sink(sink_out, _NEVER, max_chars=10)
    with pytest.raises(formats_stream.NormalizeStop) as stop:
        formats_stream.write_text(src, sink)
    assert stop.value.reason == "too_large"


def _zip_with_patched_eocd(*, cdir_size: int) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.txt", b"a")
    data = bytearray(buf.getvalue())
    eocd = data.rfind(b"PK\x05\x06")
    data[eocd + 12 : eocd + 16] = cdir_size.to_bytes(4, "little")
    return bytes(data)


def test_listing_refuses_an_inventory_past_the_vet(tmp_path):
    src = tmp_path / "bomb.zip"
    src.write_bytes(_zip_with_patched_eocd(cdir_size=0xFFFFFFF0))
    result, _dst = _run("archive", "listing", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")


def _zip64_under_a_small_classic_record(members: int, monkeypatch) -> bytes:
    """A zip whose ZIP64 record holds the real inventory and whose classic one says 1."""
    buf = io.BytesIO()
    with monkeypatch.context() as patch:
        # Past this count zipfile writes the ZIP64 end records as well.
        patch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 1)
        with zipfile.ZipFile(buf, "w") as zf:
            for index in range(members):
                zf.writestr(f"m{index:04d}", b"x")
    data = bytearray(buf.getvalue())
    eocd = data.rfind(b"PK\x05\x06")
    assert data[eocd - 20 : eocd - 16] == b"PK\x06\x07"  # the ZIP64 locator
    data[eocd + 8 : eocd + 12] = (1).to_bytes(2, "little") * 2  # entries
    data[eocd + 12 : eocd + 16] = (46).to_bytes(4, "little")  # directory bytes
    return bytes(data)


def test_a_zip64_record_cannot_hide_an_inventory_past_the_vet(tmp_path, monkeypatch):
    data = _zip64_under_a_small_classic_record(100, monkeypatch)
    assert len(zipfile.ZipFile(io.BytesIO(data)).infolist()) == 100  # what zipfile reads
    with pytest.raises(formats_stream.NormalizeStop) as stop:
        formats_docs.vet_zip_handle(io.BytesIO(data), max_members=3)
    assert stop.value.reason == "too_large"


def test_a_zip64_archive_within_the_caps_still_lists(tmp_path, monkeypatch):
    src = tmp_path / "small64.zip"
    src.write_bytes(_zip64_under_a_small_classic_record(3, monkeypatch))
    result, dst = _run("archive", "listing", src, tmp_path)
    assert result.ok
    assert dst.read_text(encoding="utf-8").count("\n") == 3


def test_listing_refuses_a_tar_with_too_many_members(tmp_path, monkeypatch):
    monkeypatch.setattr(formats_archive, "LISTING_MAX_MEMBERS", 3)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for index in range(5):
            info = tarfile.TarInfo(f"f{index}")
            info.size = 0
            tf.addfile(info, io.BytesIO(b""))
    src = tmp_path / "many.tar"
    src.write_bytes(buf.getvalue())
    result, _dst = _run("archive", "listing", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")


@pytest.mark.parametrize("mode, codec", [("w:bz2", "bz2"), ("w:xz", "lzma")])
def test_a_tar_whose_codec_this_python_lacks_is_unsupported(tmp_path, monkeypatch, mode, codec):
    # A Python built without _bz2 or _lzma still starts the gateway: the module
    # imports either codec optionally, and only a tar that needs it is refused.
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        info = tarfile.TarInfo("a.txt")
        info.size = 1
        tf.addfile(info, io.BytesIO(b"a"))
    src = tmp_path / "a.tar"
    src.write_bytes(buf.getvalue())
    monkeypatch.setattr(formats_archive, codec, None)
    result, _dst = _run("archive", "listing", src, tmp_path)
    assert (result.ok, result.reason) == (False, "unsupported")
    gz = tmp_path / "b.tar"
    gz_buf = io.BytesIO()
    with tarfile.open(fileobj=gz_buf, mode="w:gz") as tf:
        tf.addfile(info, io.BytesIO(b"a"))
    gz.write_bytes(gz_buf.getvalue())
    assert _run("archive", "listing", gz, tmp_path)[0].ok  # other codecs still work


class _ChecksLeft:
    """A sink whose deadline passes after *left* checks: no clock involved."""

    def __init__(self, left: int) -> None:
        self.left = left
        self.calls = 0
        self.redact = None  # no credential pass: member checksums read as they are
        self.checksum_key = None

    def check(self) -> None:
        self.calls += 1
        if self.calls > self.left:
            raise formats_stream.NormalizeStop("timeout")


def test_a_compressed_tar_checks_the_deadline_while_it_skips_a_payload(tmp_path):
    # One large member, then a small one: advancing to the second decompresses
    # and discards the first's whole payload, which must not outlast the deadline.
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        big = tarfile.TarInfo("disk.img")
        big.size = 8 * 1024 * 1024
        tf.addfile(big, io.BytesIO(bytes(big.size)))
        small = tarfile.TarInfo("note.txt")
        small.size = 0
        tf.addfile(small, io.BytesIO(b""))
    src = tmp_path / "backup.tar.gz"
    src.write_bytes(buf.getvalue())
    sink = _ChecksLeft(left=2)
    with pytest.raises(formats_stream.NormalizeStop) as stop:
        formats_archive._tar_entries(src, sink)  # type: ignore[arg-type]
    assert stop.value.reason == "timeout"


@pytest.mark.parametrize("mode", ["w:bz2", "w:xz"])
def test_a_tiny_bomb_tar_stops_at_the_deadline_in_bounded_memory(tmp_path, mode):
    # bzip2 and xz shrink zeros by orders of magnitude more than gzip: a file of
    # a few hundred bytes expands to a 64 MiB member in one decompress call
    # unless the expansion is taken in bounded steps that each check the deadline.
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        big = tarfile.TarInfo("zeros.img")
        big.size = 64 * 1024 * 1024
        tf.addfile(big, io.BytesIO(bytes(big.size)))
        tail = tarfile.TarInfo("tail.txt")
        tail.size = 0
        tf.addfile(tail, io.BytesIO(b""))
    src = tmp_path / "bomb.tar"
    src.write_bytes(buf.getvalue())
    assert src.stat().st_size < 64 * 1024
    sink = _ChecksLeft(left=8)
    tracemalloc.start()
    try:
        with pytest.raises(formats_stream.NormalizeStop) as stop:
            formats_archive._tar_entries(src, sink)  # type: ignore[arg-type]
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert stop.value.reason == "timeout"
    # The decoder's own window (8 MiB for xz's default preset) plus a few
    # bounded steps, never the 64 MiB member.
    assert peak < 24 * 1024 * 1024


@pytest.mark.parametrize("compress", [gzip.compress, bz2.compress, lzma.compress])
def test_a_tar_split_across_concatenated_streams_lists_every_member(tmp_path, compress):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name in ("one.txt", "two.txt"):
            info = tarfile.TarInfo(name)
            info.size = 3
            tf.addfile(info, io.BytesIO(b"abc"))
    plain = buf.getvalue()
    src = tmp_path / "joined.tar"
    # xz allows null padding (a multiple of four bytes) between its streams.
    gap = bytes(8) if compress is lzma.compress else b""
    src.write_bytes(compress(plain[:700]) + gap + compress(plain[700:]))
    result, dst = _run("archive", "listing", src, tmp_path)
    assert result.ok
    assert (
        dst.read_text(encoding="utf-8")
        == f"one.txt\t3\t{_ABC}\t- 0644\ntwo.txt\t3\t{_ABC}\t- 0644\n"
    )


def _two_member_tar(first: str = "one.txt") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name in (first, "two.txt"):
            info = tarfile.TarInfo(name)
            info.size = 3
            tf.addfile(info, io.BytesIO(b"abc"))
    return buf.getvalue()


def test_a_plain_tar_whose_first_name_looks_like_a_magic_still_lists(tmp_path):
    src = tmp_path / "names.tar"
    src.write_bytes(_two_member_tar(first="BZhello.txt"))
    result, dst = _run("archive", "listing", src, tmp_path)
    assert result.ok
    assert (
        dst.read_text(encoding="utf-8")
        == f"BZhello.txt\t3\t{_ABC}\t- 0644\ntwo.txt\t3\t{_ABC}\t- 0644\n"
    )


@pytest.mark.parametrize("compress", [gzip.compress, bz2.compress, lzma.compress])
def test_padding_after_an_unpadded_compressed_tar_ends_it(tmp_path, compress):
    # Two 512-byte blocks per member and the two-block end marker, without the
    # 10240-byte record padding Python writes (Go's archive/tar omits it), then
    # zeros after the compressed stream, as a padding writer leaves them.
    unpadded = _two_member_tar()[: 2 * 1024 + 1024]
    src = tmp_path / "padded.tar"
    src.write_bytes(compress(unpadded) + bytes(512))
    result, dst = _run("archive", "listing", src, tmp_path)
    assert result.ok
    assert (
        dst.read_text(encoding="utf-8")
        == f"one.txt\t3\t{_ABC}\t- 0644\ntwo.txt\t3\t{_ABC}\t- 0644\n"
    )


@pytest.mark.parametrize("tar_format", [tarfile.GNU_FORMAT, tarfile.PAX_FORMAT])
def test_a_tar_name_extension_past_the_metadata_budget_is_refused_before_it_is_read(
    tmp_path, tar_format
):
    # GNU writes a long name as a ././@LongLink member, PAX as an extended
    # header: either declares its body size up front, and tarfile would read
    # the whole body into memory before any member reaches the listing loop.
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tar_format) as tf:
        info = tarfile.TarInfo("n" * (8 * 1024 * 1024))
        info.size = 0
        tf.addfile(info, io.BytesIO(b""))
    src = tmp_path / "longname.tar.gz"
    src.write_bytes(buf.getvalue())
    tracemalloc.start()
    try:
        result, _dst = _run("archive", "listing", src, tmp_path)
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert (result.ok, result.reason) == (False, "too_large")
    assert peak < 4 * 1024 * 1024


def test_a_global_pax_header_past_its_budget_is_refused(tmp_path):
    # A global header is merged into every later member, so its budget is small.
    keys = {f"k{index:07d}": "" for index in range(8000)}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT, pax_headers=keys) as tf:
        info = tarfile.TarInfo("a.txt")
        info.size = 0
        tf.addfile(info, io.BytesIO(b""))
    src = tmp_path / "global.tar.gz"
    src.write_bytes(buf.getvalue())
    result, _dst = _run("archive", "listing", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")


def test_the_walk_keeps_no_member_and_no_copy_of_the_global_header(tmp_path):
    # A global header within its budget, copied into each of 400 members:
    # tarfile's stream mode would keep all 400 members and their copies.
    keys = {f"k{index:05d}": "" for index in range(2000)}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT, pax_headers=keys) as tf:
        for index in range(400):
            info = tarfile.TarInfo(f"f{index:04d}")
            info.size = 0
            tf.addfile(info, io.BytesIO(b""))
    src = tmp_path / "copies.tar.gz"
    src.write_bytes(buf.getvalue())
    tracemalloc.start()
    try:
        entries = formats_archive._tar_entries(src, _ChecksLeft(left=10**9))  # type: ignore[arg-type]
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(entries) == 400
    assert peak < 8 * 1024 * 1024


def test_chained_extension_headers_share_one_budget(tmp_path, monkeypatch):
    # Each GNU long-name header is under the per-header cap, but tarfile holds
    # every body of a chain at once, so the walk charges them to one budget.
    monkeypatch.setattr(formats_archive, "TAR_EXTENSIONS_MAX_BYTES", 100 * 1024)
    chain = b"".join(
        tarfile.TarInfo._create_gnu_long_header(  # type: ignore[attr-defined]
            "n" * (40 * 1024), tarfile.GNUTYPE_LONGNAME, "utf-8", "surrogateescape"
        )
        for _ in range(4)
    )
    last = tarfile.TarInfo("short.txt")
    last.size = 0
    body = chain + last.tobuf(tarfile.USTAR_FORMAT) + bytes(1024)
    src = tmp_path / "chain.tar.gz"
    src.write_bytes(gzip.compress(body))
    result, _dst = _run("archive", "listing", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")


def _with_checksum(block: bytearray) -> bytes:
    block[148:156] = b" " * 8
    block[148:156] = b"%06o\0 " % sum(block)
    return bytes(block)


def test_an_old_gnu_sparse_map_of_any_length_is_read_past_and_not_kept(tmp_path):
    # An old-GNU sparse member chains 512-byte extension blocks of 21 extents
    # each; tarfile would keep every extent before the member is yielded.
    info = tarfile.TarInfo("sparse.img")
    info.type = tarfile.GNUTYPE_SPARSE
    info.size = 0
    header = bytearray(info.tobuf(tarfile.GNU_FORMAT))
    header[482] = 1  # isextended
    header[483:495] = b"%011o\0" % (1 << 20)  # the expanded size
    blocks = 20_000
    extension = bytearray(512)
    for pair in range(21):
        extension[pair * 24 : pair * 24 + 24] = b"%011o\0%011o\0" % (pair + 1, 1)
    extension[504] = 1
    last = bytearray(extension)
    last[504] = 0
    tail = tarfile.TarInfo("after.txt")
    tail.size = 0
    body = (
        _with_checksum(header)
        + bytes(extension) * (blocks - 1)
        + bytes(last)
        + tail.tobuf(tarfile.GNU_FORMAT)
        + bytes(1024)
    )
    src = tmp_path / "sparse.tar.gz"
    src.write_bytes(gzip.compress(body))
    tracemalloc.start()
    try:
        entries = formats_archive._tar_entries(src, _ChecksLeft(left=10**9))  # type: ignore[arg-type]
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # The map is kept as one CRC-32: the header's four extents, then each block's.
    extents = zipfile.crc32(b"0 0\n" * 4)
    for block in [bytes(extension)] * (blocks - 1) + [bytes(last)]:
        extents = zipfile.crc32(block[:504], extents)
    assert entries == [
        ("sparse.img", 1 << 20, f"{extents:08x}", "S 0644", ""),
        ("after.txt", 0, "00000000", "- 0644", ""),
    ]
    assert peak < 4 * 1024 * 1024


def test_a_pax_size_record_on_an_old_gnu_sparse_member_keeps_the_walk_going(tmp_path):
    # A PAX ``size`` record overrides the header's size field, and with it where
    # the next header starts: the member's checksum reads up to that header only.
    data = b"data"
    pax = tarfile.TarInfo._create_pax_generic_header(  # type: ignore[attr-defined]
        {"size": str(len(data))}, tarfile.XHDTYPE, "utf-8"
    )
    info = tarfile.TarInfo("sparse.img")
    info.type = tarfile.GNUTYPE_SPARSE
    info.size = 4096  # the header's own field, past the next header
    header = bytearray(info.tobuf(tarfile.GNU_FORMAT))
    header[386:410] = b"%011o\0%011o\0" % (0, len(data))
    header[483:495] = b"%011o\0" % 8192  # the expanded size
    tail = tarfile.TarInfo("after.txt")
    tail.size = 0
    body = pax + _with_checksum(header) + data + bytes(508) + tail.tobuf(tarfile.GNU_FORMAT)
    src = tmp_path / "pax-size.tar"
    src.write_bytes(body + bytes(1024))
    result, dst = _run("archive", "listing", src, tmp_path)
    assert result.ok, result.reason
    names = [row.split("\t")[0] for row in dst.read_text().splitlines()]
    assert names == ["after.txt", "sparse.img"]


def test_a_gnu_1_0_sparse_map_of_any_length_is_read_past_and_not_kept(tmp_path):
    extents = 100_000
    sparse_map = b"%d\n" % extents + b"0\n1\n" * extents
    sparse_map += bytes(-len(sparse_map) % 512)
    info = tarfile.TarInfo("GNUSparseFile.0/disk.img")
    info.size = len(sparse_map)
    info.pax_headers = {
        "GNU.sparse.major": "1",
        "GNU.sparse.minor": "0",
        "GNU.sparse.name": "disk.img",
        "GNU.sparse.realsize": "1",
    }
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT) as tf:
        tf.addfile(info, io.BytesIO(sparse_map))
        tail = tarfile.TarInfo("after.txt")
        tail.size = 0
        tf.addfile(tail, io.BytesIO(b""))
    src = tmp_path / "sparse10.tar.gz"
    src.write_bytes(buf.getvalue())
    tracemalloc.start()
    try:
        entries = formats_archive._tar_entries(src, _ChecksLeft(left=10**9))  # type: ignore[arg-type]
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert [entry[0] for entry in entries] == ["disk.img", "after.txt"]
    assert peak < 4 * 1024 * 1024


def test_ordinary_long_names_fit_the_metadata_budget(tmp_path):
    buf = io.BytesIO()
    long_name = "deep/" * 200 + "file.txt"
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT) as tf:
        for name in (long_name, "short.txt"):
            info = tarfile.TarInfo(name)
            info.size = 0
            tf.addfile(info, io.BytesIO(b""))
    src = tmp_path / "names.tar.gz"
    src.write_bytes(buf.getvalue())
    result, dst = _run("archive", "listing", src, tmp_path)
    assert result.ok
    assert (
        dst.read_text(encoding="utf-8")
        == f"{long_name}\t0\t00000000\t- 0644\nshort.txt\t0\t00000000\t- 0644\n"
    )


def test_an_xz_tar_past_the_decoder_memory_limit_is_unreadable(tmp_path, monkeypatch):
    monkeypatch.setattr(formats_archive, "_XZ_MEMLIMIT", 1024 * 1024)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tf:
        info = tarfile.TarInfo("a.txt")
        info.size = 1
        tf.addfile(info, io.BytesIO(b"x"))
    src = tmp_path / "wide.tar.xz"
    src.write_bytes(buf.getvalue())
    result, _dst = _run("archive", "listing", src, tmp_path)
    assert (result.ok, result.reason) == (False, "unreadable")


@pytest.mark.parametrize("mode", ["w", "w:gz", "w:bz2", "w:xz"])
def test_every_tar_compression_lists_its_members(tmp_path, mode):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        for name, body in (("b.txt", b"hello\n"), ("a/c.bin", bytes(300_000))):
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tf.addfile(info, io.BytesIO(body))
    src = tmp_path / "pack.tar"
    src.write_bytes(buf.getvalue())
    result, dst = _run("archive", "listing", src, tmp_path)
    assert result.ok
    big, small = zipfile.crc32(bytes(300_000)), zipfile.crc32(b"hello\n")
    assert (
        dst.read_text(encoding="utf-8")
        == f"a/c.bin\t300000\t{big:08x}\t- 0644\nb.txt\t6\t{small:08x}\t- 0644\n"
    )


def test_sheet_that_expands_past_its_ceiling_is_too_large(tmp_path, monkeypatch):
    monkeypatch.setattr(formats_docs, "WORKBOOK_MAX_EXPANDED_BYTES", 1024)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", b"\0" * 4096)
    src = tmp_path / "bomb.xlsx"
    src.write_bytes(buf.getvalue())
    result, _dst = _run("sheet", "cells", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")


def test_a_shared_string_repeated_across_a_row_is_written_in_bounded_records(tmp_path, monkeypatch):
    # A workbook stores a repeated string once and every cell points at it, so a
    # few KiB on disk can name a row far longer than its file. csv.writer builds
    # each record whole before the sink sees it, so the row is cut into records
    # that each fit the row budget, and the part past the first names its column.
    openpyxl = pytest.importorskip("openpyxl")
    monkeypatch.setattr(formats_docs, "SHEET_ROW_MAX_CHARS", 64 * 1024)
    book = openpyxl.Workbook()
    shared = "s" * (16 * 1024)
    book.active.append([shared] * 64)  # a 1 MiB row from one 16 KiB string
    book.create_sheet("Other").append(["still", "here"])
    src = tmp_path / "shared.xlsx"
    book.save(src)
    seen: list[int] = []
    real = formats_stream.RecordEscaper.write
    monkeypatch.setattr(
        formats_stream.RecordEscaper,
        "write",
        lambda self, text: (seen.append(len(text)), real(self, text))[1],
    )
    result, dst = _run("sheet", "cells", src, tmp_path)
    assert result.ok
    assert seen and max(seen) <= 64 * 1024
    lines = dst.read_text(encoding="utf-8").splitlines()
    parts = [line for line in lines if line.startswith("### Row ")]
    assert parts == [f"### Row 1 from column {col}" for col in range(4, 65, 3)]
    assert "still,here" in lines  # the unchanged wide row hides nothing on the next sheet


def test_an_ordinary_sheet_row_is_written_whole(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    book.active.append(["name", "qty", 'say "hi"'])
    src = tmp_path / "plain.xlsx"
    book.save(src)
    result, dst = _run("sheet", "cells", src, tmp_path)
    assert result.ok
    assert dst.read_text(encoding="utf-8").endswith('name,qty,"say ""hi"""\n')


def test_a_cell_that_reads_as_a_sheet_header_is_quoted(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    book.active.title = "Data"
    book.active.append(["### Sheet: fake", "1"])
    src = tmp_path / "spoof.xlsx"
    book.save(src)
    result, dst = _run("sheet", "cells", src, tmp_path)
    assert result.ok
    lines = dst.read_text(encoding="utf-8").splitlines()
    # The text cell `1` is written with the apostrophe that tells it from the number 1.
    assert lines == ["### Sheet: Data", '"### Sheet: fake","\'1"']
    assert [line for line in lines if line.startswith("### Sheet: ")] == ["### Sheet: Data"]


def test_a_cell_that_reads_as_a_row_part_line_is_quoted(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    book.active.title = "Data"
    book.active.append(["### Row 1 from column 9", "x"])
    src = tmp_path / "spoof_row.xlsx"
    book.save(src)
    result, dst = _run("sheet", "cells", src, tmp_path)
    assert result.ok
    lines = dst.read_text(encoding="utf-8").splitlines()
    assert lines == ["### Sheet: Data", '"### Row 1 from column 9","x"']


def test_sheet_refuses_an_inventory_past_the_vet(tmp_path):
    src = tmp_path / "bomb.xlsx"
    src.write_bytes(_zip_with_patched_eocd(cdir_size=0xFFFFFFF0))
    result, _dst = _run("sheet", "cells", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")


@pytest.mark.parametrize(
    "kind, view, body",
    [
        ("text", "text", b"hello\n"),
        ("json", "pretty", b'{"a": 1}'),
        ("notebook", "cells", b'{"cells": [{"cell_type": "code", "source": "x"}]}'),
        ("binary", "hex", b"\0\1\2"),
        ("pdf", "extracted", b"%PDF-1.7\n"),
        ("archive", "listing", None),
    ],
)
def test_a_passed_deadline_answers_timeout(tmp_path, kind, view, body):
    src = tmp_path / "side"
    if body is None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("a", b"a")
        body = buf.getvalue()
    src.write_bytes(body)
    result, _dst = _run(
        kind, view, src, tmp_path, deadline=_PASSED  # flake-ok: -inf, every reading passed
    )
    assert (result.ok, result.reason) == (False, "timeout")


def test_media_ignores_the_deadline(tmp_path):
    src = tmp_path / "x.png"
    src.write_bytes(b"\x89PNG\r\n\x1a\n")
    result, _dst = _run(
        "image", "media", src, tmp_path, deadline=_PASSED  # flake-ok: -inf, every reading passed
    )
    assert result.ok


def test_json_lines_past_the_parse_ceiling_still_reindent_record_by_record(tmp_path, monkeypatch):
    monkeypatch.setattr(formats_stream, "STRUCTURED_MAX_BYTES", 64)
    src = tmp_path / "log.jsonl"
    src.write_bytes(b"".join(b'{"n": %d, "msg": "ok"}\r\n' % index for index in range(20)))
    result, dst = _run("json", "pretty", src, tmp_path)
    assert result.ok, result.reason
    assert dst.read_text(encoding="utf-8").count('"msg": "ok"') == 20
    # One record past the ceiling is refused, counted in bytes before it is decoded.
    src.write_bytes(b'{"n": 1}\n{"msg": "' + "é".encode() * 40 + b'"}\n')
    result, _dst = _run("json", "pretty", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")


def test_one_parsed_value_past_the_container_budget_is_too_large(tmp_path, monkeypatch):
    monkeypatch.setattr(formats_stream, "PARSE_MAX_CONTAINERS", 3)
    src = tmp_path / "a.json"
    src.write_text('[{"a": 1}, {"a": 1}, {"a": "[{[{"}]', encoding="utf-8")
    result, _dst = _run("json", "pretty", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")
    # Brackets inside strings are not counted, and the budget is per record, so
    # JSON Lines whose records each fit still reindent.
    src.write_text('{"a": "[[[[[[["}\n{"b": [1]}\n{"c": {}}\n', encoding="utf-8")
    result, dst = _run("json", "pretty", src, tmp_path)
    assert result.ok, result.reason
    assert dst.read_text(encoding="utf-8").count("\n}") == 3


def test_a_flat_array_of_many_scalars_past_the_value_budget_is_too_large(tmp_path, monkeypatch):
    # One container holds millions of scalars; each is kept as an object, so the values are
    # counted too. Commas inside strings are not counted.
    monkeypatch.setattr(formats_stream, "PARSE_MAX_VALUES", 5)
    src = tmp_path / "a.json"
    src.write_text("[-0, 1, 2, 3, 4, 5, 6]", encoding="utf-8")
    result, _dst = _run("json", "pretty", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")
    src.write_text('["a,b,c,d,e,f,g,h", 1, 2]', encoding="utf-8")
    result, dst = _run("json", "pretty", src, tmp_path)
    assert result.ok, result.reason
    # Each value is counted once. `[[], [], 1, 2]` holds five values (the root, two empty
    # arrays and two scalars): it fits a budget of five, where counting an empty array as
    # a container and again as a sibling would make it six. A container of strings is not
    # empty: `[[""], 1, 2]` holds five values, not four.
    for text, fits in (
        ("[[], [], 1, 2]", True),
        ("[[], [], 1, 2, 3]", False),
        ('[[""], 1, 2]', True),
        ('[[""], 1, 2, 3]', False),
    ):
        src.write_text(text, encoding="utf-8")
        result, _dst = _run("json", "pretty", src, tmp_path)
        assert (result.ok, result.reason) == ((True, "") if fits else (False, "too_large")), text


def _zip_with_undeclared_records(members: int, first_name: str = "m0") -> bytes:
    """A zip whose end record declares one member while its directory holds *members*."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for index in range(members):
            zf.writestr(first_name if index == 0 else f"m{index}", b"")
    data = bytearray(buf.getvalue())
    eocd = data.rfind(b"PK\x05\x06")
    data[eocd + 8 : eocd + 12] = (1).to_bytes(2, "little") * 2
    return bytes(data)


def test_listing_counts_the_directory_records_zipfile_would_build(tmp_path, monkeypatch):
    monkeypatch.setattr(formats_archive, "LISTING_MAX_MEMBERS", 3)
    data = _zip_with_undeclared_records(5)
    assert len(zipfile.ZipFile(io.BytesIO(data)).infolist()) == 5  # what zipfile builds
    formats_docs.vet_zip_handle(io.BytesIO(data), max_members=3)  # the vet lets it pass
    src = tmp_path / "under.zip"
    src.write_bytes(data)
    result, _dst = _run("archive", "listing", src, tmp_path)
    assert (result.ok, result.reason) == (False, "too_large")
    src.write_bytes(_zip_with_undeclared_records(3))
    result, dst = _run("archive", "listing", src, tmp_path)
    assert result.ok and dst.read_text(encoding="utf-8").count("\n") == 3


@pytest.mark.parametrize("tail", ["", "\\"])
def test_the_container_precount_reads_an_unterminated_string_once(tail):
    # A quote, then 15,000 escaped quotes and no closing quote (30,001 bytes, a lone
    # backslash after them too): a pattern that fails there is retried at every later
    # quote, quadratic in the size. Every match must succeed instead, so the whole
    # text is one match and each byte is read once (the work is linear in the size).
    text = '"' + '\\"' * 15_000 + tail
    spans = [match.span() for match in formats_stream._JSON_STRING.finditer(text)]
    assert spans == [(0, len(text))]
    # Strings that close are still read one by one, their brackets skipped.
    closed = '["[", "\\"{", {}]'
    found = [match.group() for match in formats_stream._JSON_STRING.finditer(closed)]
    assert found == ['"["', '"\\"{"']
    with pytest.raises(ValueError):
        formats_stream.parse_json(text)


def _zip64_with_undeclared_records(members: int) -> bytes:
    """A ZIP64 zip whose ZIP64 end record declares one member; its directory holds *members*."""
    data = _zip_with_undeclared_records(members)
    eocd = data.rfind(b"PK\x05\x06")
    size = int.from_bytes(data[eocd + 12 : eocd + 16], "little")
    offset = int.from_bytes(data[eocd + 16 : eocd + 20], "little")
    record = struct.pack("<4sQ2H2L4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, 1, 1, size, offset)
    locator = struct.pack("<4sLQL", b"PK\x06\x07", 0, eocd, 1)
    return data[:eocd] + record + locator + data[eocd:]


def _zip64_with_first_record_of(members: int, first_name: str) -> bytes:
    data = _zip_with_undeclared_records(members, first_name)
    eocd = data.rfind(b"PK\x05\x06")
    size = int.from_bytes(data[eocd + 12 : eocd + 16], "little")
    offset = int.from_bytes(data[eocd + 16 : eocd + 20], "little")
    record = struct.pack("<4sQ2H2L4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, 1, 1, size, offset)
    locator = struct.pack("<4sLQL", b"PK\x06\x07", 0, eocd, 1)
    return data[:eocd] + record + locator + data[eocd:]


def _emulate_pre_fix_zipfile(monkeypatch) -> None:
    """``zipfile._EndRecData64`` as it was before its ZIP64 fix: it leaves the location
    at the classic end record (that ``zipfile`` subtracted the 76 bytes itself)."""
    fixed = zipfile._EndRecData64

    def pre_fix(fpin, offset, endrec):
        location = endrec[zipfile._ECD_LOCATION]
        result = fixed(fpin, offset, endrec)
        result[zipfile._ECD_LOCATION] = location
        return result

    monkeypatch.setattr(zipfile, "_EndRecData64", pre_fix)


@pytest.mark.parametrize("pre_fix", [False, True])
def test_the_zip_record_count_finds_a_zip64_directory_on_either_zipfile(monkeypatch, pre_fix):
    monkeypatch.setattr(formats_archive, "LISTING_MAX_MEMBERS", 3)
    data = _zip64_with_undeclared_records(5)
    endrec = zipfile._EndRecData(io.BytesIO(data))
    assert endrec[zipfile._ECD_SIGNATURE] == b"PK\x06\x06"
    assert endrec[zipfile._ECD_ENTRIES_TOTAL] == 1
    if pre_fix:
        _emulate_pre_fix_zipfile(monkeypatch)
        assert zipfile._EndRecData(io.BytesIO(data))[zipfile._ECD_LOCATION] == len(data) - 22
    sink = formats_docs.Sink(io.StringIO(), _NEVER, max_chars=2000)
    with pytest.raises(formats_docs.NormalizeStop) as stop:
        formats_archive._count_zip_records(io.BytesIO(data), sink)
    assert stop.value.reason == "too_large"
    # At the cap the count passes on either layout.
    formats_archive._count_zip_records(io.BytesIO(_zip64_with_undeclared_records(3)), sink)


def test_the_zip_record_count_does_not_guess_the_layout_from_a_record_boundary(monkeypatch):
    # The first record is exactly 76 bytes (46 + a 30-byte name), the length of the ZIP64
    # tail: starting 76 bytes late on a pre-fix zipfile lands on the second record's
    # signature and would count one record fewer. The layout is read from the end records.
    _emulate_pre_fix_zipfile(monkeypatch)
    monkeypatch.setattr(formats_archive, "LISTING_MAX_MEMBERS", 3)
    first = "m" + "0" * 29
    assert len(first) == 30
    sink = formats_docs.Sink(io.StringIO(), _NEVER, max_chars=2000)
    with pytest.raises(formats_docs.NormalizeStop) as stop:
        formats_archive._count_zip_records(io.BytesIO(_zip64_with_first_record_of(4, first)), sink)
    assert stop.value.reason == "too_large"
    formats_archive._count_zip_records(io.BytesIO(_zip64_with_first_record_of(3, first)), sink)
