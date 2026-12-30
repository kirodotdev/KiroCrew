"""The one blank-frame check every driver shares (``blank_frame.py``), and its macOS caller.

A capture can succeed and hand back a frame that shows nothing, and relaying it gives
the model a blank rectangle to reason about as though it were the window. The rule is
pure over a byte buffer and a :class:`PixelLayout`, so it runs on every platform: the
Windows and X11 cases moved here from their capture modules' tests when both drivers
started calling it, and the macOS cases drive the layout read and the capture through
the fake frameworks. One test builds real CoreGraphics images on a Mac, offscreen, so
the six pixel-read calls are proven against the real framework without a screen capture.
"""

from __future__ import annotations

import ast
import ctypes
import ctypes.util
import importlib
import inspect
import sys
from pathlib import Path
from types import ModuleType

import pytest
from computer_use_snapshot_macos_helpers import fakes_fixture  # noqa: F401 -- requested by name
from test_computer_use_ffi import _H_IMAGE, _Fakes

from kiro_crew.computer_use import capture_macos, capture_windows, macos_ffi, x11_capture
from kiro_crew.computer_use.types import (
    OMITTED_BLANK_FRAME,
    OMITTED_CAPTURE_FAILED,
    SCREENSHOT_DIR_NAME,
    AppRef,
    ElementRec,
    Snapshot,
)

# The ``fakes`` fixture replaces ctypes.CDLL and find_library, so the shared macOS
# handle caches are put back after each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


@pytest.fixture(name="bf")
def blank_frame_fixture() -> ModuleType:
    """The shared check, imported here so a tree without it fails one test only."""
    return importlib.import_module("kiro_crew.computer_use.blank_frame")


#: Bytes per pixel at the Windows capture's depth, derived from the module: the depth
#: is dictated by what ``PW_RENDERFULLCONTENT`` renders into (``_BITSPIXEL``).
_BPP = capture_windows._BITSPIXEL // 8


def _stride(width: int, *, bpp: int = _BPP) -> int:
    """A DIB's DWORD-aligned row length, as ``_capture_window_bitmap`` computes it."""
    return ((width * bpp * 8 + 31) // 32) * 4


def _frame(width: int, height: int, *, fill: int = 0xFF, pad: int = 0x00, bpp: int = _BPP) -> bytes:
    """A uniform top-down DIB of *width* x *height*, alignment padding included.

    The shape of a real blank capture: the pixels are one repeated value and the
    padding is a DIFFERENT one, which is exactly what defeated a distinct-byte count.
    """
    row = bytes([fill]) * (width * bpp) + bytes([pad]) * (_stride(width, bpp=bpp) - width * bpp)
    return row * height


def _gdi(bf: ModuleType, width: int, height: int, *, bpp: int = _BPP):
    """The layout the Windows capture hands the check: colour bytes first, alpha left out."""
    return bf.PixelLayout(
        width=width,
        height=height,
        stride=_stride(width, bpp=bpp),
        bytes_per_pixel=bpp,
        colour_offset=0,
    )


def _x11(bf: ModuleType, width: int, height: int, *, stride: int = 0, rawmode: str = "BGRX"):
    """The layout the X11 capture hands the check, for a 32-bit pixel in *rawmode*."""
    return bf.PixelLayout(
        width=width,
        height=height,
        stride=stride or 4 * width,
        bytes_per_pixel=4,
        colour_offset=x11_capture._COLOUR_OFFSETS[rawmode],
    )


def _bgrx(colour: "tuple[int, int, int]", pad: int = 0) -> bytes:
    r, g, b = colour
    return bytes((b, g, r, pad))


_RED = (0xE0, 0x10, 0x10)
_BLUE = (0x10, 0x10, 0xE0)


# ── one owner ──


_DRIVERS = ("capture_windows", "x11_capture", "macos_ffi_window")
_NEIGHBOURS = ("capture_macos", "macos_ffi_bind", "macos_ffi_cf", "macos_ffi_ax")


def test_every_driver_calls_the_one_check_and_keeps_none_of_its_own(bf):
    """One rule for every platform: a driver that grew its own copy could drift from it."""
    for name in _DRIVERS + _NEIGHBOURS:
        source = inspect.getsource(importlib.import_module(f"kiro_crew.computer_use.{name}"))
        defined = {
            node.name
            for node in ast.walk(ast.parse(source))
            if isinstance(node, (ast.FunctionDef, ast.ClassDef))
        }
        assert not {"has_content", "_has_content", "BlankFrame"} & defined, name
        if name in _DRIVERS:
            assert "blank_frame.has_content(" in source, name


# ── a blank frame is rejected (moved from the Windows capture's tests) ──


class TestABlankFrameIsRejected:
    @pytest.mark.parametrize("width", [1005, 301, 302, 807, 1919])
    def test_row_padding_does_not_count_as_content(self, bf, width: int) -> None:
        """Rows are DWORD-aligned, so a 24-bit frame of most widths carries 1-3 bytes of
        padding per row. A distinct-byte count saw them as a second value and passed a
        blank frame: measured on 694 of the 1245 padded widths in 300..1959. Pinned at
        24 bits because a 32-bit row has no padding to mistake for a pixel."""
        buf = _frame(width, 40, bpp=3)
        assert _stride(width, bpp=3) != width * 3, "this width must actually be padded"
        layout = _gdi(bf, width, 40, bpp=3)
        assert bf.has_content(buf, layout) is False

    @pytest.mark.parametrize("width", [1920, 2560, 3840, 640])
    def test_an_unpadded_blank_frame_is_still_blank(self, bf, width: int) -> None:
        assert _stride(width) == width * _BPP
        assert bf.has_content(_frame(width, 20), _gdi(bf, width, 20)) is False

    def test_an_all_zero_frame_is_blank(self, bf) -> None:
        assert bf.has_content(_frame(1005, 30, fill=0x00), _gdi(bf, 1005, 30)) is False

    def test_an_empty_or_short_buffer_is_blank(self, bf) -> None:
        assert bf.has_content(b"", _gdi(bf, 100, 1)) is False
        assert bf.has_content(b"", _gdi(bf, 0, 0)) is False
        halves = (_bgrx(_RED) * 32 + _bgrx(_BLUE) * 32) * 48
        assert bf.has_content(halves[:-4], _x11(bf, 64, 48)) is False

    @pytest.mark.parametrize(
        ("pixel", "what"),
        [
            ((0x20, 0x20, 0x20, 0xFF), "opaque grey"),
            ((0xFF, 0xFF, 0xFF, 0xFF), "opaque white"),
            ((0x00, 0x00, 0x00, 0xFF), "opaque black"),
        ],
    )
    def test_a_uniform_OPAQUE_frame_is_blank(self, bf, pixel: "tuple[int, ...]", what: str) -> None:
        """32-bit grey is ``20 20 20 FF``: two byte values from ONE repeated pixel."""
        width, height = 800, 60
        buf = (bytes(pixel) * width) * height
        assert (
            bf.has_content(buf, _gdi(bf, width, height)) is False
        ), f"a uniform {what} frame passed"

    @pytest.mark.parametrize("width", [1920, 2560])
    def test_a_varying_spare_byte_alone_is_NOT_content(self, bf, width: int) -> None:
        """GDI leaves alpha undefined on the ``PrintWindow`` path, and X11 a pad byte, so
        a verdict that reads it depends on a byte no renderer promises."""
        assert bf.has_content(_vary_channel(width, 60, 3), _gdi(bf, width, 60)) is False


def _vary_channel(width: int, height: int, channel: int) -> bytes:
    """A uniform 32-bit frame whose *channel* alone varies across every pixel."""
    stride = _stride(width)
    buf = bytearray(_frame(width, height))
    for row in range(height):
        for pixel in range(width):
            buf[row * stride + pixel * _BPP + channel] = (pixel * 5) % 256
    return bytes(buf)


# ── a real frame is kept (moved from the Windows and X11 capture tests) ──


class TestARealFrameIsKept:
    def test_a_frame_with_a_varied_body_is_content(self, bf) -> None:
        width, height = 1005, 200
        stride = _stride(width)
        buf = bytearray(_frame(width, height))
        for row in range(height):
            for col in range(0, width * _BPP, 7):
                buf[row * stride + col] = (row * 3 + col) % 256
        assert bf.has_content(bytes(buf), _gdi(bf, width, height)) is True

    @pytest.mark.parametrize("width", [1920, 2560, 3840])
    @pytest.mark.parametrize("channel", [0, 1, 2], ids=["blue", "green", "red"])
    def test_content_in_ANY_COLOUR_channel_is_kept(self, bf, width: int, channel: int) -> None:
        """A byte-wise probe step can alias onto a byte lane (1920 x 60 at 32 bits gives
        an even step, visiting two of four); comparing whole pixels removes that."""
        assert bf.has_content(_vary_channel(width, 60, channel), _gdi(bf, width, 60)) is True

    def test_content_in_the_body_is_found_not_only_the_caption(self, bf) -> None:
        """A top-down buffer's head is just the title bar; a solid caption over varied
        content read as blank when only a prefix was sampled."""
        width, height = 1005, 400
        stride = _stride(width)
        buf = bytearray(_frame(width, height))
        for row in range(height - 30, height):
            for col in range(0, width * _BPP, 5):
                buf[row * stride + col] = (col + row) % 256
        assert bf.has_content(bytes(buf), _gdi(bf, width, height)) is True

    def test_two_colours_are_content_and_one_is_not(self, bf) -> None:
        uniform = _bgrx(_RED) * (64 * 48)
        halves = (_bgrx(_RED) * 32 + _bgrx(_BLUE) * 32) * 48
        assert not bf.has_content(uniform, _x11(bf, 64, 48))
        assert bf.has_content(halves, _x11(bf, 64, 48))

    def test_the_colour_bytes_follow_the_layout(self, bf) -> None:
        """Only the first byte differs: the pad byte for XRGB, a colour byte for BGRX."""
        pixels = b"".join(bytes((i % 2, 9, 9, 9)) for i in range(64 * 48))
        assert bf.has_content(pixels, _x11(bf, 64, 48, rawmode="BGRX"))
        assert not bf.has_content(pixels, _x11(bf, 64, 48, rawmode="XRGB"))

    def test_scanline_padding_is_never_read_as_a_pixel(self, bf) -> None:
        width, height, stride = 3, 4, 16
        rows = [_bgrx(_RED) * width + bytes((i, i, i, i)) for i in range(1, height + 1)]
        assert not bf.has_content(b"".join(rows), _x11(bf, width, height, stride=stride))

    def test_samples_drift_across_columns(self, bf) -> None:
        """1600 x 1024 with 4096 probes gives a step of 400, which divides the width:
        every sample would land in columns 0, 400, 800 and 1200, and only the other
        columns hold a second colour."""
        width, height = 1600, 1024
        row = bytearray(_bgrx(_BLUE) * width)
        for col in range(0, width, 400):
            row[4 * col : 4 * col + 4] = _bgrx(_RED)
        assert bf.has_content(bytes(row) * height, _x11(bf, width, height))


# ── alpha that says how much of a pixel shows ──


def _bgra(bf: ModuleType, width: int, height: int):
    """A premultiplied-first, little-endian layout: B, G, R, A in memory."""
    return bf.PixelLayout(
        width=width,
        height=height,
        stride=4 * width,
        bytes_per_pixel=4,
        colour_offset=0,
        alpha_offset=3,
    )


class TestAlphaThatSaysHowMuchShows:
    def test_a_fully_transparent_frame_is_blank_whatever_its_colour_bytes(self, bf) -> None:
        pixels = b"".join(bytes((i % 256, 7, 9, 0)) for i in range(64 * 32))
        assert bf.has_content(pixels, _bgra(bf, 64, 32)) is False

    def test_a_translucent_frame_is_compared_on_its_colour(self, bf) -> None:
        """A translucent window (a Terminal with a see-through background) is content."""
        pixels = b"".join(bytes((i % 256, 7, 9, 0x80)) for i in range(64 * 32))
        assert bf.has_content(pixels, _bgra(bf, 64, 32)) is True

    def test_transparent_corners_do_not_make_a_uniform_window_content(self, bf) -> None:
        """Rounded corners are fully transparent, and premultiplied, so their colour bytes
        are zero: without the skip they would be the second colour of a blank window."""
        width, height = 64, 32
        rows = []
        for row in range(height):
            corner = row in (0, height - 1)
            rows.append(
                b"".join(
                    (
                        bytes((0, 0, 0, 0))
                        if corner and col in (0, width - 1)
                        else bytes((40, 40, 40, 0xFF))
                    )
                    for col in range(width)
                )
            )
        assert bf.has_content(b"".join(rows), _bgra(bf, width, height)) is False


# ── the macOS pixel layout ──


_PREMULTIPLIED_FIRST, _PREMULTIPLIED_LAST, _LAST, _SKIP_LAST, _FIRST, _SKIP_FIRST = 2, 1, 3, 5, 4, 6
_LITTLE, _BIG = 0x2000, 0x4000


def _layout(info: int, *, bpc: int = 8, bpp: int = 32):
    return macos_ffi._pixel_layout(
        width=64, height=8, stride=256, bits_per_component=bpc, bits_per_pixel=bpp, bitmap_info=info
    )


class TestMacosPixelLayout:
    @pytest.mark.parametrize(
        ("info", "colour", "alpha"),
        [
            pytest.param(_PREMULTIPLIED_FIRST | _LITTLE, 0, 3, id="BGRA, the usual capture"),
            pytest.param(_FIRST | _LITTLE, 0, 3, id="BGRA straight"),
            pytest.param(_SKIP_FIRST | _LITTLE, 0, None, id="BGRX"),
            pytest.param(_PREMULTIPLIED_FIRST, 1, 0, id="ARGB"),
            pytest.param(_PREMULTIPLIED_FIRST | _BIG, 1, 0, id="ARGB big-endian"),
            pytest.param(_PREMULTIPLIED_LAST, 0, 3, id="RGBA"),
            pytest.param(_LAST | _BIG, 0, 3, id="RGBA straight big-endian"),
            pytest.param(_PREMULTIPLIED_LAST | _LITTLE, 1, 0, id="ABGR"),
            pytest.param(_SKIP_LAST | _LITTLE, 1, None, id="XBGR"),
        ],
    )
    def test_the_colour_and_alpha_bytes_are_where_the_bitmap_info_puts_them(
        self, bf, info, colour, alpha
    ):
        layout = _layout(info)
        assert (layout.width, layout.height, layout.stride, layout.bytes_per_pixel) == (
            64,
            8,
            256,
            4,
        )
        assert (layout.colour_offset, layout.colour_bytes) == (colour, 3)
        assert layout.alpha_offset == (bf.NO_ALPHA if alpha is None else alpha)

    @pytest.mark.parametrize(
        ("info", "bpc", "bpp"),
        [
            pytest.param(_PREMULTIPLIED_FIRST | _LITTLE, 16, 64, id="16-bit components"),
            pytest.param(_PREMULTIPLIED_LAST | 0x100, 8, 32, id="float components"),
            pytest.param(
                _PREMULTIPLIED_FIRST | _LITTLE | 0x10000, 8, 32, id="a packed pixel format"
            ),
            pytest.param(0, 8, 32, id="no alpha and no spare byte"),
            pytest.param(7, 8, 32, id="alpha only"),
            pytest.param(_PREMULTIPLIED_FIRST | 0x1000, 8, 32, id="16-bit byte order"),
            pytest.param(0, 8, 24, id="24-bit pixels"),
        ],
    )
    def test_a_layout_it_cannot_read_exactly_is_not_guessed(self, info, bpc, bpp):
        assert _layout(info, bpc=bpc, bpp=bpp) is None


# ── the macOS capture over the fake frameworks ──


def _uniform_bgra(fakes: _Fakes, pixel: bytes = b"\x28\x28\x28\xff") -> None:
    layout = fakes.cg.image_layout
    fakes.cg.image_pixels = pixel * (layout["width"] * layout["height"])


class TestMacosCaptureDropsABlankFrame:
    def test_a_uniform_frame_raises_before_anything_is_encoded(self, bf, fakes: _Fakes):
        _uniform_bgra(fakes)
        with pytest.raises(bf.BlankFrame):
            macos_ffi.capture_window_jpeg(8801, max_px=1280, quality=0.55)
        assert not fakes.calls_named(fakes.io, "CGImageDestinationCreateWithData")
        assert fakes.calls_named(fakes.cg, "CGImageRelease") == [(_H_IMAGE,)]
        ((_provider, pixels),) = fakes.calls_named(fakes.cg, "CGDataProviderCopyData")
        assert pixels in fakes.heap.released, "the pixel copy leaked on the blank path"

    def test_a_fully_transparent_frame_is_blank_too(self, bf, fakes: _Fakes):
        _uniform_bgra(fakes, b"\x00\x00\x00\x00")
        with pytest.raises(bf.BlankFrame):
            macos_ffi.capture_window_jpeg(8801, max_px=1280, quality=0.55)

    def test_a_frame_with_content_is_encoded_and_its_pixel_copy_released(self, fakes: _Fakes):
        raw, _w, _h = macos_ffi.capture_window_jpeg(8801, max_px=1280, quality=0.55)
        assert raw
        ((provider, pixels),) = fakes.calls_named(fakes.cg, "CGDataProviderCopyData")
        assert provider and pixels in fakes.heap.released

    @pytest.mark.parametrize(
        "unread", ["a layout it cannot read", "no pixel provider", "a copy short of its layout"]
    )
    def test_a_frame_it_cannot_check_is_kept_and_not_called_blank(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, unread: str
    ):
        """The check drops a frame only on evidence that it shows nothing: one whose
        pixels cannot be read is encoded and attached as it was before the check."""
        if unread == "a layout it cannot read":
            fakes.cg.image_layout["bpc"] = 16
        elif unread == "no pixel provider":
            monkeypatch.setattr(fakes.cg.CGImageGetDataProvider, "_fn", lambda ref: 0)
        else:
            fakes.cg.image_pixels = fakes.cg.image_pixels[:-1]
        raw, _w, _h = macos_ffi.capture_window_jpeg(8801, max_px=1280, quality=0.55)
        assert raw
        assert fakes.calls_named(fakes.io, "CGImageDestinationCreateWithData")
        assert fakes.calls_named(fakes.cg, "CGImageRelease") == [(_H_IMAGE,)]


@pytest.fixture
def spool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / SCREENSHOT_DIR_NAME
    monkeypatch.setattr(macos_ffi, "shots_dir_default", lambda: str(target))
    return target


@pytest.fixture(autouse=True)
def _the_title_of_the_window_passes(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """These cases are about the capture; ``test_computer_use_other_space_macos.py`` has the title."""
    elsewhere = capture_macos.other_space_macos
    _floor_monkeypatch.setattr(elsewhere, "target_may_be_driven", lambda *_: True)


class TestMacosSnapshotNamesTheBlankFrame:
    _APP = AppRef(name="Proof", pid=4242, bundle_id="dev.kirocrew.proof", window_id=77)

    def _snapshot(self) -> Snapshot:
        return Snapshot(app=self._APP, elements=(ElementRec(index=0, role="AXWindow"),))

    @pytest.fixture(autouse=True)
    def _steady(self, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
        identity = importlib.import_module("kiro_crew.computer_use.capture_identity")
        steady = identity.WindowIdentity(
            pid=self._APP.pid, layer=0, bounds=(0.0, 0.0, 400.0, 300.0)
        )
        _floor_monkeypatch.setattr(macos_ffi, "window_identity", lambda window_id: steady)
        _floor_monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: True)

    def test_a_blank_frame_is_stamped_and_never_spooled(self, bf, spool, monkeypatch):
        def _blank(window_id, **kwargs):
            raise bf.BlankFrame

        monkeypatch.setattr(macos_ffi, "capture_window_jpeg", _blank)
        result = capture_macos.capture_snapshot_image(self._snapshot())
        assert (result.image_jpeg, result.image_omitted) == (b"", OMITTED_BLANK_FRAME)
        assert not spool.exists() or not list(spool.iterdir())

    def test_any_other_failure_keeps_the_failed_capture_reason(self, spool, monkeypatch):
        monkeypatch.setattr(macos_ffi, "capture_window_jpeg", lambda window_id, **kw: (b"", 0, 0))
        result = capture_macos.capture_snapshot_image(self._snapshot())
        assert result.image_omitted == OMITTED_CAPTURE_FAILED


# ── the real framework, offscreen ──


@pytest.mark.skipif(sys.platform != "darwin", reason="builds real CoreGraphics images")
def test_real_images_read_through_the_six_calls():
    """Offscreen bitmap contexts, no screen capture: uniform, two colours, transparent."""
    cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
    cg.CGColorSpaceCreateDeviceRGB.restype = ctypes.c_void_p
    cg.CGBitmapContextCreate.restype = ctypes.c_void_p
    cg.CGBitmapContextCreate.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
    cg.CGBitmapContextCreate.argtypes += [ctypes.c_size_t, ctypes.c_size_t, ctypes.c_void_p]
    cg.CGBitmapContextCreate.argtypes += [ctypes.c_uint32]
    cg.CGBitmapContextCreateImage.restype = ctypes.c_void_p
    cg.CGBitmapContextCreateImage.argtypes = [ctypes.c_void_p]
    cg.CGContextRelease.argtypes = [ctypes.c_void_p]
    cg.CGColorSpaceRelease.argtypes = [ctypes.c_void_p]
    cg.CGImageRelease.argtypes = [ctypes.c_void_p]
    width, height = 32, 16

    def verdict(pixels: bytes):
        space = cg.CGColorSpaceCreateDeviceRGB()
        buffer = ctypes.create_string_buffer(pixels, len(pixels))
        context = cg.CGBitmapContextCreate(buffer, width, height, 8, 4 * width, space, 0x2002)
        image = cg.CGBitmapContextCreateImage(context)
        try:
            return macos_ffi._image_has_content(ctypes.c_void_p(image))
        finally:
            cg.CGImageRelease(image)
            cg.CGContextRelease(context)
            cg.CGColorSpaceRelease(space)

    grey = b"\x28\x28\x28\xff" * (width * height)
    halves = (b"\xe0\x10\x10\xff" * (width // 2) + b"\x10\x10\xe0\xff" * (width // 2)) * height
    clear = b"\x00\x00\x00\x00" * (width * height)
    assert (verdict(grey), verdict(halves), verdict(clear)) == (False, True, False)
