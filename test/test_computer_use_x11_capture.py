"""Tests for X11 window capture (``computer_use/x11_capture.py``).

The capture runs the real wire client against the fake X server over
``socket.socketpair()`` with a frozen clock, and the JPEG is decoded back with
Pillow to check what reached the encoder.
"""

from __future__ import annotations

import io
import struct
from dataclasses import replace
from typing import Callable

import pytest
from computer_use_x11_fake import (
    DEFAULT_ARGB_VISUAL,
    DEFAULT_VISUAL,
    FakeDisplay,
    FakeRequest,
    FakeXServer,
    connect_fake,
    default_setup,
    reply,
)

from kiro_crew.computer_use import x11_capture as cap
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.types import (
    MAX_SCREENSHOT_MAX_PX,
    MIN_SCREENSHOT_MAX_PX,
    OMITTED_BLANK_FRAME,
    OMITTED_CAPTURE_FAILED,
    OMITTED_MINIMIZED,
    OMITTED_OBSCURED,
)
from kiro_crew.computer_use.x11_capture import CaptureResult
from kiro_crew.computer_use.x11_windows import X11Window

CALC = 0x00600002
CALC_POPUP = 0x00600004
OTHER = 0x00C00002
#: Windows of the window manager: a virtual root, and one app's frame.
VROOT = 0x00200001
FRAME = 0x00200004
RED = (0xE0, 0x10, 0x10)
BLUE = (0x10, 0x10, 0xE0)
W, H = 64, 48


def _bgrx(colour: tuple[int, int, int], pad: int = 0) -> bytes:
    r, g, b = colour
    return bytes((b, g, r, pad))


def _xrgb(colour: tuple[int, int, int]) -> bytes:
    r, g, b = colour
    return bytes((0, r, g, b))


def _halves(width: int, height: int, *, pixel: Callable[..., bytes] = _bgrx) -> bytes:
    """Red on the left half, blue on the right half."""
    row = pixel(RED) * (width // 2) + pixel(BLUE) * (width - width // 2)
    return row * height


def _win(xid: int = CALC, bounds: tuple[int, int, int, int] = (10, 20, W, H), **kw: object):
    fields: dict[str, object] = dict(
        xid=xid,
        frame=xid,
        pid=3101,
        title="Calculator",
        wm_instance="gnome-calculator",
        wm_class="Gnome-calculator",
        comm="gnome-calculato",
        exe_name="gnome-calculator",
        flatpak_id="",
        bounds=bounds,
        viewable=True,
        hidden=False,
        stack_index=0,
    )
    fields.update(kw)
    return X11Window(**fields)  # type: ignore[arg-type]


def _display(*, pixels: bytes | None = None, **attrs: object) -> FakeDisplay:
    d = FakeDisplay(**attrs.pop("display_kwargs", {}))  # type: ignore[arg-type]
    d.add_window(CALC, x=10, y=20, width=W, height=H, pixels=pixels, **attrs)
    return d


def _capture(
    d: FakeDisplay,
    win: X11Window | None = None,
    *,
    max_px: int = 1280,
    quality: int = 55,
    before: Callable[[FakeXServer], None] | None = None,
) -> tuple[CaptureResult, list[int]]:
    with FakeXServer(display=d) as server, connect_fake(server) as conn:
        if before is not None:
            before(server)
        result = cap.capture_window(conn, win or _win(), max_px=max_px, quality=quality)
        opcodes = server.opcodes()
    return result, opcodes


def _decoded(result: CaptureResult):
    from PIL import Image

    image = Image.open(io.BytesIO(result.jpeg))
    image.load()
    assert image.format == "JPEG"
    return image


def _near(actual: tuple[int, ...], expected: tuple[int, int, int]) -> bool:
    return all(abs(a - e) <= 40 for a, e in zip(actual, expected))


# What is captured.


def test_a_depth_24_window_is_captured_as_a_jpeg_of_its_own_pixels() -> None:
    result, opcodes = _capture(_display(pixels=_halves(W, H)))

    assert (result.omitted, result.width, result.height) == ("", W, H)
    image = _decoded(result)
    assert image.size == (W, H)
    assert _near(image.getpixel((8, 24)), RED)
    assert _near(image.getpixel((56, 24)), BLUE)
    assert opcodes.count(xw.OP_GET_IMAGE) == 1


def test_get_image_asks_for_the_whole_client_window() -> None:
    def check(server: FakeXServer) -> None:
        handler = server.display.handle  # type: ignore[union-attr]

        def recording(req: FakeRequest) -> object:
            seen.append(req.unpack("IhhHHI"))
            assert req.data == xw.ZPIXMAP
            return handler(req, {})

        server.on(xw.OP_GET_IMAGE, recording)

    seen: list[tuple[int, ...]] = []
    result, _ = _capture(_display(pixels=_halves(W, H)), before=check)

    assert result.omitted == ""
    assert seen == [(CALC, 0, 0, W, H, 0xFFFFFFFF)]


def test_a_depth_32_argb_window_is_captured() -> None:
    pixels = _halves(W, H, pixel=lambda c: _bgrx(c, pad=0xFF))
    result, _ = _capture(_display(pixels=pixels, depth=32, visual=DEFAULT_ARGB_VISUAL))

    assert result.omitted == ""
    assert _near(_decoded(result).getpixel((8, 24)), RED)


def test_an_msb_first_server_is_read_as_xrgb() -> None:
    d = _display(
        pixels=_halves(W, H, pixel=_xrgb),
        display_kwargs={"setup": default_setup(image_byte_order=1)},
    )
    result, _ = _capture(d)

    assert result.omitted == ""
    image = _decoded(result)
    assert _near(image.getpixel((8, 24)), RED)
    assert _near(image.getpixel((56, 24)), BLUE)


def test_a_large_window_is_scaled_to_the_requested_long_edge() -> None:
    d = FakeDisplay()
    d.add_window(CALC, x=0, y=0, width=800, height=200, pixels=_halves(800, 200))
    result, _ = _capture(d, _win(bounds=(0, 0, 800, 200)), max_px=400)

    assert (result.width, result.height) == (400, 100)
    assert _decoded(result).size == (400, 100)


def test_a_window_of_the_same_client_on_top_stops_the_capture() -> None:
    # Its pixels would be inside the frame, and the walk of this window never saw it.
    d = _display(pixels=_halves(W, H))
    d.add_window(CALC_POPUP, x=20, y=30, width=10, height=10, override_redirect=True)

    result, _ = _capture(d)

    assert result == CaptureResult(omitted=OMITTED_OBSCURED)


@pytest.mark.parametrize("embedded", [False, True], ids=["on-top", "embedded"])
def test_a_window_that_maps_while_the_pixels_are_read_drops_them(embedded: bool) -> None:
    # It was not there for the checks before GetImage, so they cannot have seen it,
    # and with no compositor its pixels are in the frame.
    d = _display(pixels=_halves(W, H))

    def mapping(server: FakeXServer) -> None:
        handler = server.display.handle  # type: ignore[union-attr]

        def get_image(req: FakeRequest) -> object:
            if embedded:
                d.add_window(OTHER, parent=CALC, x=5, y=5, width=20, height=20)
            else:
                d.add_window(OTHER, x=60, y=50, width=30, height=30)
            return handler(req, {})

        server.on(xw.OP_GET_IMAGE, get_image)

    result, opcodes = _capture(d, before=mapping)

    assert result == CaptureResult(omitted=OMITTED_OBSCURED)
    assert opcodes.count(xw.OP_GET_IMAGE) == 1


def _vroot_display() -> FakeDisplay:
    """The calculator inside a virtual root: one child of the root that holds every app."""
    d = FakeDisplay()
    d.add_window(VROOT, width=1600, height=1000)
    d.add_window(CALC, parent=VROOT, x=10, y=20, width=W, height=H, pixels=_halves(W, H))
    return d


def test_a_window_above_in_the_same_virtual_root_stops_the_capture() -> None:
    # Both apps share one child of the root, so the root's children do not show
    # which is on top, and with no compositor GetImage holds the upper one's pixels.
    d = _vroot_display()
    d.add_window(OTHER, parent=VROOT, x=60, y=50, width=30, height=30)

    result, opcodes = _capture(d, _win(frame=VROOT))

    assert result == CaptureResult(omitted=OMITTED_OBSCURED)
    assert xw.OP_GET_IMAGE not in opcodes


def test_a_window_that_maps_in_the_virtual_root_while_the_pixels_are_read_drops_them() -> None:
    d = _vroot_display()

    def mapping(server: FakeXServer) -> None:
        handler = server.display.handle  # type: ignore[union-attr]

        def get_image(req: FakeRequest) -> object:
            d.add_window(OTHER, parent=VROOT, x=60, y=50, width=30, height=30)
            return handler(req, {})

        server.on(xw.OP_GET_IMAGE, get_image)

    result, opcodes = _capture(d, _win(frame=VROOT), before=mapping)

    assert result == CaptureResult(omitted=OMITTED_OBSCURED)
    assert opcodes.count(xw.OP_GET_IMAGE) == 1


@pytest.mark.parametrize(
    "other",
    [
        None,
        dict(x=200, y=200, width=30, height=30),
        dict(x=60, y=50, width=30, height=30, map_state=xw.MAP_UNMAPPED),
        dict(x=60, y=50, width=30, height=30, klass=xw.CLASS_INPUT_ONLY),
    ],
    ids=["alone", "apart", "unmapped", "input-only"],
)
def test_a_window_nothing_draws_over_in_a_virtual_root_is_captured(other: dict | None) -> None:
    d = _vroot_display()
    if other is not None:
        d.add_window(OTHER, parent=VROOT, **other)

    result, _ = _capture(d, _win(frame=VROOT))

    assert result.omitted == ""
    assert _decoded(result).size == (W, H)


def test_a_window_inside_its_own_window_manager_frame_is_captured() -> None:
    # One frame per root child, holding the client and a title bar beside it.
    d = FakeDisplay()
    d.add_window(FRAME, x=6, y=0, width=W + 8, height=H + 24)
    d.add_window(CALC, parent=FRAME, x=4, y=20, width=W, height=H, pixels=_halves(W, H))
    d.add_window(FRAME | 2, parent=FRAME, x=0, y=0, width=W + 8, height=20)

    result, _ = _capture(d, _win(frame=FRAME))

    assert result.omitted == ""
    assert _decoded(result).size == (W, H)


def test_a_window_moved_under_another_since_it_was_listed_is_never_captured() -> None:
    # The listing is as old as the walk; with no compositor GetImage of the window
    # where it is now would return the other window's pixels.
    d = FakeDisplay()
    d.add_window(CALC, x=300, y=300, width=W, height=H, pixels=_halves(W, H))
    d.add_window(OTHER, x=290, y=290, width=40, height=40)

    result, opcodes = _capture(d, _win(bounds=(10, 20, W, H)))

    assert result == CaptureResult(omitted=OMITTED_OBSCURED)
    assert xw.OP_GET_IMAGE not in opcodes


@pytest.mark.parametrize("gone", [False, True], ids=["resized", "gone"])
def test_a_window_resized_or_gone_since_it_was_listed_is_a_failed_capture(gone: bool) -> None:
    # The tree was read at the listed size, so a frame of another size would not
    # line up with it.
    d = FakeDisplay()
    if not gone:
        d.add_window(CALC, x=10, y=20, width=W + 8, height=H, pixels=_halves(W + 8, H))

    result, opcodes = _capture(d)

    assert result == CaptureResult(omitted=OMITTED_CAPTURE_FAILED)
    assert xw.OP_GET_IMAGE not in opcodes


def test_a_window_that_moves_while_the_pixels_are_read_drops_them() -> None:
    # It was checked where it was, and GetImage read it where it went.
    d = _display(pixels=_halves(W, H))

    def moving(server: FakeXServer) -> None:
        handler = server.display.handle  # type: ignore[union-attr]

        def get_image(req: FakeRequest) -> object:
            d.windows[CALC].x, d.windows[CALC].y = 300, 300
            d.add_window(OTHER, x=290, y=290, width=40, height=40)
            return handler(req, {})

        server.on(xw.OP_GET_IMAGE, get_image)

    result, opcodes = _capture(d, before=moving)

    assert result == CaptureResult(omitted=OMITTED_CAPTURE_FAILED)
    assert opcodes.count(xw.OP_GET_IMAGE) == 1


# Why nothing is captured.


@pytest.mark.parametrize(
    "state", [{"viewable": False}, {"hidden": True}], ids=["unmapped", "hidden"]
)
def test_a_window_with_no_pixels_reads_minimized_and_sends_nothing(state: dict) -> None:
    result, opcodes = _capture(_display(pixels=_halves(W, H)), _win(**state))

    assert result == CaptureResult(omitted=OMITTED_MINIMIZED)
    assert opcodes == []


def test_a_window_another_client_covers_is_never_captured() -> None:
    d = _display(pixels=_halves(W, H))
    d.add_window(OTHER, x=60, y=50, width=30, height=30)

    result, opcodes = _capture(d)

    assert result == CaptureResult(omitted=OMITTED_OBSCURED)
    assert xw.OP_GET_IMAGE not in opcodes


@pytest.mark.parametrize(
    "bounds",
    [(-10, 20, W, H), (10, -1, W, H), (1590, 20, W, H), (10, 990, W, H), (10, 20, 0, H)],
    ids=["left", "top", "right", "bottom", "empty"],
)
def test_a_window_not_wholly_on_screen_is_a_failed_capture(
    bounds: tuple[int, int, int, int],
) -> None:
    x, y, w, h = bounds
    d = FakeDisplay()
    d.add_window(CALC, x=x, y=y, width=max(w, 1), height=h, pixels=None)

    result, opcodes = _capture(d, _win(bounds=bounds))

    assert result.omitted == OMITTED_CAPTURE_FAILED
    assert xw.OP_GET_IMAGE not in opcodes


def test_a_window_over_the_pixel_limit_is_a_failed_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cap, "MAX_CAPTURE_PIXELS", W * H - 1)

    result, opcodes = _capture(_display(pixels=_halves(W, H)))

    assert result.omitted == OMITTED_CAPTURE_FAILED
    assert xw.OP_GET_IMAGE not in opcodes


def test_the_pixel_limit_matches_the_largest_reply_the_wire_reads() -> None:
    assert xw.MAX_REPLY_BYTES == 32 + 4 * cap.MAX_CAPTURE_PIXELS


@pytest.mark.parametrize(
    "attrs",
    [{"visual": 0x22}, {"depth": 16}, {"depth": 32, "visual": DEFAULT_VISUAL}],
    ids=["directcolor", "depth-16", "visual-of-another-depth"],
)
def test_a_pixel_layout_this_module_cannot_read_is_a_failed_capture(attrs: dict) -> None:
    result, _ = _capture(_display(pixels=_halves(W, H), **attrs))

    assert result.omitted == OMITTED_CAPTURE_FAILED


def _setup_with(**changes: object) -> xw.SetupInfo:
    return replace(default_setup(), **changes)  # type: ignore[arg-type]


def test_a_visual_with_other_channel_masks_is_a_failed_capture() -> None:
    base = default_setup()
    swapped = xw.Visual(DEFAULT_VISUAL, 4, 8, 256, 0x0000FF, 0x00FF00, 0xFF0000)
    screen = replace(base.screens[0], depths=(xw.Depth(24, (swapped,)),))
    d = _display(pixels=_halves(W, H), display_kwargs={"setup": replace(base, screens=(screen,))})

    result, _ = _capture(d)

    assert result.omitted == OMITTED_CAPTURE_FAILED


def test_a_24_bit_pixmap_format_is_a_failed_capture() -> None:
    formats = (xw.PixmapFormat(1, 1, 32), xw.PixmapFormat(24, 24, 32))
    d = _display(pixels=_halves(W, H), display_kwargs={"setup": _setup_with(formats=formats)})

    result, _ = _capture(d)

    assert result.omitted == OMITTED_CAPTURE_FAILED


@pytest.mark.parametrize("pad", [False, True], ids=["uniform", "uniform-colour-varied-pad"])
def test_a_uniform_frame_is_a_blank_frame(pad: bool) -> None:
    pixels = b"".join(_bgrx(RED, pad=(i % 251) if pad else 0) for i in range(W * H))

    result, _ = _capture(_display(pixels=pixels))

    assert result == CaptureResult(omitted=OMITTED_BLANK_FRAME)


def test_an_msb_first_frame_with_only_its_pad_byte_varied_is_a_blank_frame() -> None:
    """XRGB puts the pad byte first, so the check's layout starts one byte in."""
    r, g, b = RED
    d = _display(
        pixels=b"".join(bytes((i % 251, r, g, b)) for i in range(W * H)),
        display_kwargs={"setup": default_setup(image_byte_order=1)},
    )

    result, _ = _capture(d)

    assert result == CaptureResult(omitted=OMITTED_BLANK_FRAME)


def test_a_get_image_error_is_a_failed_capture() -> None:
    result, _ = _capture(
        _display(pixels=_halves(W, H)), before=lambda s: s.fail_next(xw.OP_GET_IMAGE, 8)
    )

    assert result == CaptureResult(omitted=OMITTED_CAPTURE_FAILED)


def test_a_dropped_connection_is_a_failed_capture_not_a_raise() -> None:
    result, _ = _capture(
        _display(pixels=_halves(W, H)), before=lambda s: s.drop_on(xw.OP_GET_IMAGE)
    )

    assert result == CaptureResult(omitted=OMITTED_CAPTURE_FAILED)


def test_an_image_shorter_than_the_window_is_a_failed_capture() -> None:
    def short(req: FakeRequest) -> bytes:
        data = _halves(W, H - 1)
        return reply(req.seq, data=24, body=struct.pack("<I20x", DEFAULT_VISUAL) + data)

    result, _ = _capture(
        _display(pixels=_halves(W, H)), before=lambda s: s.on(xw.OP_GET_IMAGE, short)
    )

    assert result.omitted == OMITTED_CAPTURE_FAILED


@pytest.mark.parametrize(
    "error",
    [RuntimeError("boom"), xw.X11Timeout("late"), MemoryError()],
    ids=["unexpected", "timeout", "memory"],
)
def test_the_encoder_failing_is_a_failed_capture(
    monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    def failing(*_args: object, **_kwargs: object) -> tuple[bytes, int, int]:
        raise error

    monkeypatch.setattr(cap, "encode_jpeg", failing)

    result, _ = _capture(_display(pixels=_halves(W, H)))

    assert result == CaptureResult(omitted=OMITTED_CAPTURE_FAILED)


# The pieces.


def test_rawmode_for_accepts_only_exact_32_bit_truecolor_layouts() -> None:
    setup = default_setup()
    assert cap.rawmode_for(setup, 24, DEFAULT_VISUAL) == "BGRX"
    assert cap.rawmode_for(setup, 32, DEFAULT_ARGB_VISUAL) == "BGRX"
    assert cap.rawmode_for(_setup_with(image_byte_order=1), 24, DEFAULT_VISUAL) == "XRGB"
    assert cap.rawmode_for(_setup_with(image_byte_order=2), 24, DEFAULT_VISUAL) is None
    assert cap.rawmode_for(setup, 24, DEFAULT_ARGB_VISUAL) is None
    assert cap.rawmode_for(setup, 24, 0x22) is None
    assert cap.rawmode_for(setup, 16, DEFAULT_VISUAL) is None
    assert cap.rawmode_for(setup, 30, DEFAULT_VISUAL) is None
    assert cap.rawmode_for(_setup_with(formats=()), 24, DEFAULT_VISUAL) is None
    packed = (xw.PixmapFormat(24, 24, 32),)
    assert cap.rawmode_for(_setup_with(formats=packed), 24, DEFAULT_VISUAL) is None


def test_encode_jpeg_holds_the_long_edge_inside_the_screenshot_bounds() -> None:
    def encode(width: int, height: int, max_px: int) -> tuple[int, int]:
        data = _halves(width, height)
        _jpeg, w, h = cap.encode_jpeg(
            data,
            width=width,
            height=height,
            stride=4 * width,
            rawmode="BGRX",
            max_px=max_px,
            quality=55,
        )
        return w, h

    assert encode(640, 100, 10) == (MIN_SCREENSHOT_MAX_PX, 50)
    assert encode(2400, 100, 100_000) == (MAX_SCREENSHOT_MAX_PX, 83)
    assert encode(100, 640, 320) == (50, 320)
    # A small window is never enlarged.
    assert encode(64, 48, 1280) == (64, 48)


def test_encode_jpeg_holds_quality_between_1_and_95() -> None:
    def encode(quality: int) -> bytes:
        jpeg, _, _ = cap.encode_jpeg(
            _halves(W, H),
            width=W,
            height=H,
            stride=4 * W,
            rawmode="BGRX",
            max_px=1280,
            quality=quality,
        )
        return jpeg

    assert encode(500) == encode(cap.JPEG_QUALITY_MAX)
    assert encode(-5) == encode(1)
    assert encode(1) != encode(cap.JPEG_QUALITY_MAX)


def test_capture_result_repr_carries_no_pixels() -> None:
    text = repr(CaptureResult(jpeg=b"\xff\xd8secret-bytes", width=2, height=3))
    assert "secret-bytes" not in text
    assert "14 bytes" in text
