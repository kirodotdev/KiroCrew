"""A lossy WebP photo over the 2000 px edge cap is downscaled to a lossy WebP.

Re-encoded lossless, a ~300 KB lossy photo comes out near 3 MB, so three use up the
prompt's 12 MiB image budget and later ones are left out. Only a still whose image data
is lossy (``VP8 ``) is re-encoded lossy; a lossless, an animated or an unclassifiable
source keeps the lossless re-encode, with the same metadata. Pillow-only, no clocks.
"""

from __future__ import annotations

import io
import random

import pytest
from PIL import Image

from kiro_crew import imaging
from kiro_crew.acp.prompt_blocks import PROMPT_LIMIT_NOTE, build_prompt_blocks

_METADATA = (b"ICCP", b"EXIF", b"XMP ")


def _photo_like(w: int, h: int, seed: int = 0) -> Image.Image:
    """Smooth multi-scale structure plus fine grain: compresses like a camera photo."""
    rng = random.Random(seed)

    def noise(size: tuple[int, int], spread: int) -> Image.Image:
        """Seeded uniform noise about mid-grey, up to *spread* levels either way."""
        flat = Image.frombytes("L", size, rng.randbytes(size[0] * size[1]))
        return flat.point(lambda v: 128 + (v - 128) * spread // 128)

    layers = []
    for _ in range(3):
        coarse = noise((max(2, w // 64), max(2, h // 64)), 128).resize((w, h), Image.BICUBIC)
        mid = noise((max(2, w // 8), max(2, h // 8)), 87).resize((w, h), Image.BICUBIC)
        layers.append(Image.blend(Image.blend(coarse, mid, 0.35), noise((w, h), 21), 0.15))
    return Image.merge("RGB", layers)


def _webp(image: Image.Image, **save: object) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="WEBP", **save)
    return buf.getvalue()


def _chunks(raw: bytes) -> list[bytes]:
    """The fourcc of each chunk of a WebP file, in order."""
    tags, offset = [], 12
    while offset + 8 <= len(raw):
        size = int.from_bytes(raw[offset + 4 : offset + 8], "little")
        tags.append(raw[offset : offset + 4])
        offset += 8 + size + (size & 1)
    return tags


def _riff(*chunks: tuple[bytes, bytes]) -> bytes:
    """A WebP container holding *chunks*, each a ``(fourcc, payload)``."""
    body = b"".join(
        tag + len(data).to_bytes(4, "little") + data + b"\0" * (len(data) & 1)
        for tag, data in chunks
    )
    return b"RIFF" + (4 + len(body)).to_bytes(4, "little") + b"WEBP" + body


def test_a_lossy_photo_over_the_cap_stays_lossy_near_its_source_size() -> None:
    raw = _webp(_photo_like(2400, 1800), quality=80)
    assert _chunks(raw) == [b"VP8 "]  # a plain lossy WebP, as most tools save a photo

    fitted = imaging.downscale_image_block(raw, "image/webp")

    assert fitted is not None
    out, mime = fitted
    assert mime == "image/webp"
    with Image.open(io.BytesIO(out)) as im:
        assert im.size == (2000, 1500)  # the cap itself, not a further shrink
    assert _chunks(out) == [b"VP8 "], f"rendition chunks {_chunks(out)}: re-encoded lossless"
    # Fewer pixels at a higher quality than the source's: a little larger at most.
    assert len(out) <= 2 * len(raw), f"rendition {len(out)} bytes vs source {len(raw)} bytes"


@pytest.mark.parametrize("source", ["lossless", "animated"])
def test_a_lossless_or_animated_source_keeps_the_lossless_re_encode(source: str) -> None:
    if source == "lossless":
        gradient = Image.linear_gradient("L").resize((2400, 1800)).convert("RGB")
        raw = _webp(gradient, lossless=True)
        assert _chunks(raw) == [b"VP8L"]
    else:
        frames = [_photo_like(2400, 200, seed) for seed in (0, 1)]
        raw = _webp(frames[0], save_all=True, append_images=frames[1:], quality=80, duration=100)
        assert _chunks(raw)[:3] == [b"VP8X", b"ANIM", b"ANMF"]

    fitted = imaging.downscale_image_block(raw, "image/webp")

    assert fitted is not None
    assert b"VP8L" in _chunks(fitted[0])


_STILL = (b"VP8X", bytes(10))
#: Built when a case runs, so a missing peek fails each case rather than the module.
_PEEK_CASES = {
    "simple-lossy": (lambda: _riff((b"VP8 ", b"x")), True),
    "extended-lossy-alpha": (
        lambda: _riff(_STILL, (b"ICCP", b""), (b"ALPH", b""), (b"VP8 ", b"x")),
        True,
    ),
    "simple-lossless": (lambda: _riff((b"VP8L", b"x")), False),
    "extended-lossless": (lambda: _riff(_STILL, (b"VP8L", b"x"), (b"EXIF", b"e")), False),
    "animated": (
        lambda: _riff((b"VP8X", b"\x02" + bytes(9)), (b"ANIM", bytes(6)), (b"ANMF", b"x")),
        False,
    ),
    "animation-not-flagged": (lambda: _riff(_STILL, (b"ANIM", bytes(6)), (b"ANMF", b"x")), False),
    "no-image-data": (lambda: _riff(_STILL, (b"EXIF", b"e")), False),
    # VP8X is the first chunk the peek reads: after N - 2 others, the image data is its last.
    "image-data-in-the-peek's-last-chunk": (
        lambda: _riff(_STILL, *[(b"JUNK", b"")] * (imaging._WEBP_PEEK_CHUNKS - 2), (b"VP8 ", b"")),
        True,
    ),
    "image-data-past-the-peek": (
        lambda: _riff(_STILL, *[(b"JUNK", b"")] * (imaging._WEBP_PEEK_CHUNKS - 1), (b"VP8 ", b"")),
        False,
    ),
    "not-a-riff-file": (lambda: b"JUNK" + _riff((b"VP8 ", b"x"))[4:], False),
    "chunk-runs-past-the-file": (
        lambda: _riff(_STILL) + b"ICCP" + (1 << 20).to_bytes(4, "little") + b"VP8 ",
        False,
    ),
    "header-cut-short": (lambda: _riff(_STILL)[:20], False),
    "unknown-tag": (lambda: _riff((b"VP8?", b"x")), False),
}


@pytest.mark.parametrize("case", sorted(_PEEK_CASES))
def test_only_a_still_of_lossy_image_data_reads_as_lossy(case: str) -> None:
    build, lossy = _PEEK_CASES[case]
    assert imaging._webp_holds_lossy_still(build()) is lossy


def test_five_large_lossy_photos_all_reach_the_bot(tmp_path) -> None:
    """Five ~300 KB WebP photos (1.5 MB in all) fit one prompt's 12 MiB budget."""
    photo, paths = _photo_like(2400, 1800), []
    for index in range(5):
        # One pixel apart, so the prompt does not take two of them for one picture.
        photo.putpixel((index, 0), (index, 0, 0))
        path = tmp_path / f"photo{index}.webp"
        path.write_bytes(_webp(photo, quality=80))
        paths.append(str(path))

    blocks = build_prompt_blocks("look at these: " + " ".join(paths))

    assert PROMPT_LIMIT_NOTE not in blocks[0]["text"], blocks[0]["text"]
    assert sum(block["type"] == "image" for block in blocks) == 5


def test_the_lossy_re_encode_keeps_the_metadata_the_lossless_one_does(monkeypatch) -> None:
    exif = Image.Exif()
    exif[0x010F] = "Camera"  # Make
    exif[0x8825] = {1: "N", 2: (37.0, 48.0, 30.0)}  # the GPS IFD's latitude
    photo = _photo_like(2400, 300)
    raw = _webp(photo, quality=80, exif=exif.tobytes(), icc_profile=b"icc", xmp=b"<x/>")
    assert set(_METADATA) <= set(_chunks(raw))
    with Image.open(io.BytesIO(raw)) as im:
        assert im.getexif().get_ifd(0x8825)

    lossy = imaging.downscale_image_block(raw, "image/webp")
    monkeypatch.setattr(imaging, "_webp_holds_lossy_still", lambda _raw: False)
    lossless = imaging.downscale_image_block(raw, "image/webp")

    assert lossy is not None and lossless is not None
    assert b"VP8 " in _chunks(lossy[0]) and b"VP8L" in _chunks(lossless[0])
    kept = [[tag for tag in _chunks(out) if tag in _METADATA] for out in (lossy[0], lossless[0])]
    # The same on both paths, and, as the comment above the lossy save says, none.
    assert kept == [[], []]
