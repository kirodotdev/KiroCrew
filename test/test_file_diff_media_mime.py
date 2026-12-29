"""``media_mime``: the type a media side is served under comes from its own bytes."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard.file_diff import media_mime


def _id3(size: int) -> bytes:
    """An ID3v2 header whose tag body is *size* bytes (four 7-bit size bytes)."""
    sizes = bytes((size >> shift) & 0x7F for shift in (21, 14, 7, 0))
    return b"ID3\x04\x00\x00" + sizes


def test_an_id3_tagged_adts_stream_is_aac_and_mpeg_audio_stays_mpeg() -> None:
    aac = _id3(20) + b"\x00" * 20 + b"\xff\xf1\x50\x80" + b"\x00" * 64
    mpeg = _id3(20) + b"\x00" * 20 + b"\xff\xfb\x90\x00" + b"\x00" * 64
    assert media_mime.media_mime("a.aac", aac) == "audio/aac"
    assert media_mime.media_mime("a.mp3", mpeg) == "audio/mpeg"


def test_an_id3v24_footer_is_skipped_and_a_tagged_flac_is_flac() -> None:
    footer = bytes((_id3(20)[5] | 0x10,))
    header = _id3(20)[:5] + footer + _id3(20)[6:]
    aac = (
        header
        + b"\x00" * 20
        + b"3DI\x04\x00\x00\x00\x00\x00\x00"
        + b"\xff\xf1\x50\x80"
        + b"\x00" * 64
    )
    assert media_mime.media_mime("a.aac", aac) == "audio/aac"
    flac = _id3(20) + b"\x00" * 20 + b"fLaC" + b"\x00" * 64
    assert media_mime.media_mime("a.flac", flac) == "audio/flac"


@pytest.mark.parametrize(
    "name, expected",
    [
        ("a.aac", "audio/aac"),
        ("a.mp3", "audio/mpeg"),
        ("a.flac", "audio/flac"),
        ("noext", "audio/mpeg"),
        # A name that is only an ending, with no dot, names no format.
        ("flac", "audio/mpeg"),
        ("AAC", "audio/mpeg"),
    ],
)
def test_an_id3_tag_that_fills_the_window_is_told_by_the_name(name: str, expected: str) -> None:
    head = _id3(1 << 20) + b"\x00" * (media_mime.HEAD_BYTES - 10)
    assert media_mime.media_mime(name, head[: media_mime.HEAD_BYTES]) == expected


def test_a_svg_whose_root_sits_past_4096_bytes_is_still_svg() -> None:
    # The summary reads this window to choose the media view, so the blob route does too.
    comment = b"<!-- " + b"x" * 5000 + b" -->"
    head = (b"<?xml version='1.0'?>" + comment + b"<svg xmlns='http://www.w3.org/2000/svg'/>")[
        : media_mime.HEAD_BYTES
    ]
    assert len(comment) > 4096
    assert media_mime.media_mime("logo", head) == "image/svg+xml"


_PAD = b"\x00" * 600


@pytest.mark.parametrize(
    "name, head, expected",
    [
        ("a.png", b"\x89PNG\r\n\x1a\n", "image/png"),
        ("a.jpg", b"\xff\xd8\xff\xe0", "image/jpeg"),
        ("a.gif", b"GIF89a", "image/gif"),
        ("a.gif", b"GIF87a", "image/gif"),
        ("a.ico", b"\x00\x00\x01\x00", "image/vnd.microsoft.icon"),
        ("a.bmp", b"BM", "image/bmp"),
        ("a.webp", b"RIFF\x00\x00\x00\x00WEBP", "image/webp"),
        ("a.avif", b"\x00\x00\x00\x18ftypavif", "image/avif"),
        ("a.mp4", b"\x00\x00\x00\x18ftypisom", "video/mp4"),
        ("a.mov", b"\x00\x00\x00\x18ftypqt  ", "video/quicktime"),
        ("a.3gp", b"\x00\x00\x00\x18ftyp3gp4", "video/3gpp"),
        ("a.3g2", b"\x00\x00\x00\x18ftyp3g2a", "video/3gpp2"),
        ("a.m4a", b"\x00\x00\x00\x18ftypM4A ", "audio/mp4"),
        ("a.mkv", b"\x1a\x45\xdf\xa3", "video/x-matroska"),
        ("a.webm", b"\x1a\x45\xdf\xa3webm", "video/webm"),
        ("a.ogg", b"OggS", "audio/ogg"),
        ("a.wav", b"RIFF\x00\x00\x00\x00WAVE", "audio/wav"),
        ("a.flac", b"fLaC", "audio/flac"),
        ("a.mp3", b"\xff\xfb\x90\x00", "audio/mpeg"),
        ("a.pdf", b"%PDF-1.4\n", "application/pdf"),
        ("a.bin", b"\x00\x01\x02", "application/octet-stream"),
        # A name that says PNG does not make a side one: the bytes decide.
        ("a.png", b"not a png at all", "application/octet-stream"),
    ],
)
def test_each_side_is_typed_by_its_own_bytes(name: str, head: bytes, expected: str) -> None:
    assert media_mime.media_mime(name, head + _PAD) == expected


def test_file_mime_reads_the_side_file_and_a_missing_file_is_none(tmp_path) -> None:
    png = tmp_path / "side.raw"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + _PAD)
    assert media_mime.file_mime(png, "pic.png") == "image/png"
    assert media_mime.file_mime(tmp_path / "gone.raw", "pic.png") is None


def test_a_tag_that_is_too_short_to_read_is_no_type() -> None:
    assert media_mime.media_mime("a.mp3", b"ID3") == "application/octet-stream"
