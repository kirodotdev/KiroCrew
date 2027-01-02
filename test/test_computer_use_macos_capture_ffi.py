"""The macOS capture primitives over fake frameworks: the window re-check, the encode, the size scan.

``window_identity`` reads one window's owner, layer and bounds by id, through a CFArray
of raw window ids and ``CGWindowListCreateDescriptionFromArray``; the capture around it
in ``capture_macos`` keeps a frame only when two of those reads agree. The encode and
the JPEG size scan below moved here from ``test_computer_use_ffi.py`` and run on the
same fakes. One test reads real windows on a Mac, because only the real call proves the
raw-id array is the shape it accepts. What the window list reads, and how often, is here as
well.
"""

from __future__ import annotations

import collections
import struct
import sys

import pytest
from computer_use_snapshot_macos_helpers import fakes_fixture  # noqa: F401 -- requested by name
from test_computer_use_ffi import (
    _H_IMAGE,
    _TID_ARRAY,
    _TID_DICT,
    _TID_NUMBER,
    ENCODED_HEIGHT,
    ENCODED_WIDTH,
    _addr,
    _FakeFn,
    _Fakes,
)

from kiro_crew.computer_use import macos_ffi

# The ``fakes`` fixture replaces ctypes.CDLL and find_library, so the shared macOS
# handle caches are put back after each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_WINDOW = 8801
_PID = 637
_BOUNDS = (120.0, 80.5, 900.0, 600.0)


def _describe(fakes: _Fakes, *, window_id: int = _WINDOW, pid: "int | None" = _PID, bounds=_BOUNDS):
    """Stage the entry the fake describes ``_WINDOW`` with; a ``None`` field is left out.

    *window_id* is the id the entry itself names, so another id stages an answer for
    the wrong window.
    """
    entry = {
        macos_ffi.CG_WINDOW_NUMBER: fakes.new_number(window_id),
        macos_ffi.CG_WINDOW_LAYER: fakes.new_number(3),
        macos_ffi.CG_WINDOW_OWNER_NAME: fakes.new_string("TextEdit"),
    }
    if pid is not None:
        entry[macos_ffi.CG_WINDOW_OWNER_PID] = fakes.new_number(pid)
    if bounds is not None:
        keys = (
            macos_ffi.CG_BOUNDS_X,
            macos_ffi.CG_BOUNDS_Y,
            macos_ffi.CG_BOUNDS_W,
            macos_ffi.CG_BOUNDS_H,
        )
        rect = {key: fakes.new_number(value) for key, value in zip(keys, bounds)}
        entry[macos_ffi.CG_WINDOW_BOUNDS] = fakes.new_dict(rect)
    fakes.cg.descriptions[_WINDOW] = fakes.new_dict(entry)


def _arrays(fakes: _Fakes) -> list[int]:
    """Every CFArray the fakes handed out, in creation order."""
    return [handle for handle in fakes.heap.created if fakes.heap.type_of(handle) == _TID_ARRAY]


# ── the window re-check read ──


def test_window_identity_reads_owner_layer_and_bounds_and_releases_both_arrays(fakes: _Fakes):
    """One id in, its owner, layer and bounds out, and both Create-Rule arrays released."""
    _describe(fakes)
    identity = macos_ffi.window_identity(_WINDOW)
    assert (identity.pid, identity.layer, identity.bounds) == (_PID, 3, _BOUNDS)
    request, described = _arrays(fakes)
    assert fakes.calls_named(fakes.cf, "CFArrayCreate") == [([_WINDOW], 0)]
    assert fakes.calls_named(fakes.cg, "CGWindowListCreateDescriptionFromArray") == [([_WINDOW],)]
    assert {request, described} <= set(fakes.heap.released)


@pytest.mark.parametrize(
    "stage",
    [
        pytest.param({"pid": None}, id="no owner pid"),
        pytest.param({"bounds": None}, id="no bounds"),
        pytest.param({"bounds": (120.0, 80.5, 0.0, 600.0)}, id="empty bounds"),
        pytest.param({"window_id": _WINDOW + 1}, id="another window's entry"),
    ],
)
def test_a_window_that_cannot_be_read_whole_has_no_identity(fakes: _Fakes, stage):
    """An unread owner or rect, or an entry for another id, is not a window to check against."""
    _describe(fakes, **stage)
    assert macos_ffi.window_identity(_WINDOW) is None


@pytest.mark.parametrize(
    "bounds, read, unread",
    [(_BOUNDS, _BOUNDS, False), ((120.0, 80.5, 0.0, 600.0), None, False), (None, None, True)],
)
def test_a_window_of_no_size_is_not_one_that_cannot_be_read(fakes: _Fakes, bounds, read, unread):
    _describe(fakes, bounds=bounds)
    info = macos_ffi._window_info(fakes.cg.descriptions[_WINDOW], titles=False)
    assert info is not None and (info.bounds, info.unread) == (read, unread)


def test_a_closed_window_has_no_identity(fakes: _Fakes):
    """A closed window's id describes nothing, and the request array is still freed."""
    assert macos_ffi.window_identity(_WINDOW) is None
    assert set(_arrays(fakes)) <= set(fakes.heap.released)


def test_a_null_description_has_no_identity_and_frees_the_request(fakes: _Fakes):
    fakes.cg.description_null = True
    assert macos_ffi.window_identity(_WINDOW) is None
    (request,) = _arrays(fakes)
    assert request in fakes.heap.released


def test_the_window_list_reads_each_windows_alpha(fakes: _Fakes):
    """``kCGWindowAlpha`` is how ``list_apps`` tells a drawn modal panel from a helper
    surface; an entry without one reads as unknown, never as drawn."""
    common = {
        macos_ffi.CG_WINDOW_OWNER_PID: fakes.new_number(_PID),
        macos_ffi.CG_WINDOW_OWNER_NAME: fakes.new_string("TextEdit"),
        macos_ffi.CG_WINDOW_LAYER: fakes.new_number(macos_ffi.CG_WINDOW_LAYER_MODAL_PANEL),
    }
    drawn = {**common, macos_ffi.CG_WINDOW_NUMBER: fakes.new_number(1)}
    drawn[macos_ffi.CG_WINDOW_ALPHA] = fakes.new_number(0.5)
    unread = {**common, macos_ffi.CG_WINDOW_NUMBER: fakes.new_number(2)}
    fakes.cg.window_list_handle = fakes.new_array([fakes.new_dict(drawn), fakes.new_dict(unread)])
    assert [(w.window_id, w.alpha) for w in macos_ffi.window_list()] == [(1, 0.5), (2, None)]


class TestTheListOfAllWindows:
    """Every act needs it, a session has hundreds of windows, and each value is a call."""

    @pytest.fixture
    def read(self, fakes: _Fakes) -> "list[tuple[int, str]]":
        """A session of a window on the menu bar's layer, one without an id, and 1, 2 and 3 on
        the normal layer; what is read of them, each time as its window and the value's name."""
        number, entries = fakes.new_number, {}
        for window_id, layer in ((9, 25), (None, 0), (1, 0), (2, 0), (3, 0)):
            rect = {name: number(50) for name in ("X", "Y", "Width", "Height")}
            entry = {
                macos_ffi.CG_WINDOW_OWNER_PID: number(_PID),
                macos_ffi.CG_WINDOW_OWNER_NAME: fakes.new_string("TextEdit"),
                macos_ffi.CG_WINDOW_NAME: fakes.new_string(f"Document {window_id}"),
                macos_ffi.CG_WINDOW_LAYER: number(layer),
                macos_ffi.CG_WINDOW_BOUNDS: fakes.new_dict(rect),
                macos_ffi.CG_WINDOW_ALPHA: number(1.0),
            }
            if window_id:
                entry[macos_ffi.CG_WINDOW_NUMBER] = number(window_id)
            entries[fakes.new_dict(entry)] = window_id
        fakes.cg.window_list_handle = fakes.new_array(list(entries))
        reads: "list[tuple[int, str]]" = []
        value_of = fakes.cf.CFDictionaryGetValue

        def value(entry, name):
            if entry in entries:
                reads.append((entries[entry], fakes.heap.payload(name)))
            return value_of(entry, name)

        fakes.cf.CFDictionaryGetValue = _FakeFn(value)
        return reads

    def test_of_a_window_that_is_not_wanted_its_layer_and_its_id_are_read(self, read):
        everything = macos_ffi.all_windows()
        read.clear()
        offered: "list[list[int]]" = []

        def among(window_ids):
            offered.append(window_ids)
            return {3, 1, 9}

        found = macos_ffi.all_windows(among=among)
        assert offered == [[1, 2, 3]]
        assert found == [w for w in everything if w.window_id in (1, 3)]
        assert [w.title for w in found] == ["Document 1", "Document 3"]
        of = {window: {name for one, name in read if one == window} for window, _name in read}
        both = {macos_ffi.CG_WINDOW_LAYER, macos_ffi.CG_WINDOW_NUMBER}
        assert (of[9], of[None], of[2]) == ({macos_ffi.CG_WINDOW_LAYER}, both, both)

    def test_the_name_of_a_value_is_made_once_for_all_lists_and_goes_with_the_binding(
        self, read, fakes: _Fakes
    ):
        def made():
            names = fakes.calls_named(fakes.cf, "CFStringCreateWithCString")
            return collections.Counter(name.decode() for name, _encoding in names)

        assert len(macos_ffi.all_windows()) == len(macos_ffi.window_list()) == 4
        assert len(macos_ffi.all_windows(among=set)) == 3
        names = ["X", "Y", "Width", "Height", *{name for _window, name in read}]
        assert made() == dict.fromkeys(names, 1)
        macos_ffi.reset_frameworks()
        assert not [ref for ref in fakes.heap.live if fakes.heap.payload(ref) in names]
        assert len(macos_ffi.window_list()) == 4
        assert made() == dict.fromkeys(names, 2)

    def test_a_name_that_could_not_be_made_is_tried_again(self, read, fakes: _Fakes):
        make = fakes.cf.CFStringCreateWithCString
        fakes.cf.CFStringCreateWithCString = _FakeFn(lambda *_how: 0)
        assert macos_ffi.all_windows() == [] == macos_ffi.all_windows(among=set)
        fakes.cf.CFStringCreateWithCString = make
        assert [w.window_id for w in macos_ffi.all_windows()] == [9, 1, 2, 3]


@pytest.mark.skipif(sys.platform != "darwin", reason="reads the real window server")
def test_the_real_window_server_describes_a_listed_window_by_id():
    """On a Mac the raw-id array is accepted: a listed window reads back with its owner.

    Reads only: no capture, no input and no permission prompt. A window can close
    between the two calls, so one match among the listed windows is the assertion.
    """
    windows = macos_ffi.window_list()[:20]
    if not windows:
        pytest.skip("no on-screen window to describe")
    assert macos_ffi.window_identity(0xFFFFFFF0) is None
    found = [(w.pid, macos_ffi.window_identity(w.window_id)) for w in windows]
    assert any(identity is not None and identity.pid == pid for pid, identity in found)


# ── in-process capture ──


def test_capture_passes_both_image_io_option_keys(fakes: _Fakes):
    """BOTH ``MaxPixelSize`` and ``LossyCompressionQuality`` must be set.

    They are what make the capture 1280px/q55 (~8.3k tokens) instead of a
    native-resolution PNG (~41k). Dropping either silently reverts the whole
    compression decision, and the only visible symptom is a bigger context bill.
    """
    raw, width, height = macos_ffi.capture_window_jpeg(8801, max_px=1280, quality=0.55)
    assert raw
    assert (width, height) == (ENCODED_WIDTH, ENCODED_HEIGHT)

    numbers = fakes.calls_named(fakes.cf, "CFNumberCreate")
    assert (macos_ffi.K_CF_NUMBER_SINT32, 1280) in numbers
    assert any(
        kind == macos_ffi.K_CF_NUMBER_DOUBLE and value == pytest.approx(0.55)
        for (kind, value) in numbers
    )
    keys = {key for (_dict_ref, key, _value) in fakes.calls_named(fakes.cf, "CFDictionarySetValue")}
    assert fakes.io.kCGImageDestinationImageMaxPixelSize in keys
    assert fakes.io.kCGImageDestinationLossyCompressionQuality in keys


def test_capture_uses_a_null_rect_and_the_including_window_option(fakes: _Fakes):
    """A null ``CGRect`` means "this window's own bounds", never the screen.

    Per-window capture is the mitigation for the "any window can be in frame"
    risk, so the option mask and the zero rect are both load-bearing.
    """
    macos_ffi.capture_window_jpeg(8801, max_px=1280, quality=0.55)
    ((rect, options, window_id, image_options),) = fakes.calls_named(
        fakes.cg, "CGWindowListCreateImage"
    )
    assert rect == (0.0, 0.0, 0.0, 0.0)
    assert options == macos_ffi.K_CG_WINDOW_LIST_INCLUDING_WINDOW
    assert window_id == 8801
    assert image_options == macos_ffi.K_CG_WINDOW_IMAGE_BOUNDS_IGNORE_FRAMING


def test_capture_creates_the_options_dict_with_real_callbacks(fakes: _Fakes):
    """``kCFTypeDictionaryKeyCallBacks`` is a STRUCT: its ADDRESS must be passed.

    ``c_void_p.in_dll(...).value`` reads the struct's first word (verified
    ``None``), and passing that means "no callbacks": CF would neither retain the
    CFNumbers we insert nor release them, so releasing ours leaves dangling
    entries. Non-zero addresses are the assertion.
    """
    macos_ffi.capture_window_jpeg(8801, max_px=1280, quality=0.55)
    ((key_cb, value_cb),) = fakes.calls_named(fakes.cf, "CFDictionaryCreateMutable")
    assert key_cb, "key callbacks must be a real address, not None"
    assert value_cb, "value callbacks must be a real address, not None"


def test_capture_releases_all_four_objects_on_success(fakes: _Fakes):
    """image, data, dest and options are all released on the happy path."""
    macos_ffi.capture_window_jpeg(8801, max_px=1280, quality=0.55)
    released = set(fakes.heap.released)
    dict_handle = next(
        handle for handle, (tid, _p) in fakes.heap.objects.items() if tid == _TID_DICT
    )
    assert _addr(fakes.io.dest_handle) in released
    assert dict_handle in released
    assert fakes.calls_named(fakes.cg, "CGImageRelease") == [(_H_IMAGE,)]


def test_capture_releases_everything_even_when_finalize_returns_false(fakes: _Fakes):
    """**The leak-prone branch.** A failed encode must still release all four.

    An early ``return`` on a failed ``Finalize`` is exactly where four CF/CG
    objects leak, and a failed encode is not hypothetical: a window closing
    mid-capture produces it.
    """
    fakes.io.finalize_ok = False
    raw, width, height = macos_ffi.capture_window_jpeg(8801, max_px=1280, quality=0.55)
    # Degrades to "no image": the tree is the primary channel, so a failed encode
    # must not fail the whole observation.
    assert (raw, width, height) == (b"", 0, 0)

    released = set(fakes.heap.released)
    dict_handle = next(
        handle for handle, (tid, _p) in fakes.heap.objects.items() if tid == _TID_DICT
    )
    assert _addr(fakes.io.dest_handle) in released, "destination leaked on the failure path"
    assert dict_handle in released, "options dict leaked on the failure path"
    assert fakes.calls_named(fakes.cg, "CGImageRelease") == [(_H_IMAGE,)]
    # And every CFNumber created for the options is released too.
    number_handles = {
        handle for handle, (tid, _p) in fakes.heap.objects.items() if tid == _TID_NUMBER
    }
    assert number_handles.issubset(released)


def test_capture_of_an_invalid_window_returns_no_image(fakes: _Fakes):
    """A closed or invalid window id yields a NULL image, not a crash."""
    fakes.cg.image_handle = 0
    assert macos_ffi.capture_window_jpeg(999, max_px=1280, quality=0.55) == (b"", 0, 0)
    # Nothing was allocated, so nothing needs releasing.
    assert not fakes.calls_named(fakes.cg, "CGImageRelease")


def test_capture_releases_the_image_when_the_destination_cannot_be_made(fakes: _Fakes):
    """A NULL destination must not leak the CGImage that was already created."""
    fakes.io.dest_handle = 0
    assert macos_ffi.capture_window_jpeg(8801, max_px=1280, quality=0.55) == (b"", 0, 0)
    assert fakes.calls_named(fakes.cg, "CGImageRelease") == [(_H_IMAGE,)]


# ── the JPEG dimension scan ──


def test_jpeg_dimensions_reports_the_encoded_size(fakes: _Fakes):
    """Dimensions come from the encoded bytes, not from ``CGImageGetWidth``.

    ImageIO downscales internally via ``MaxPixelSize``, so reading the INPUT
    image's width over-reports by the scale factor and the size line the model
    sees would be wrong (verified: a 1676x1320 window encoded to 1280x1008).
    """
    # A minimal SOF0: 0xFFC0, length, precision, height=1008, width=1264.
    sof = b"\xff\xd8\xff\xc0\x00\x11\x08" + struct.pack(">HH", 1008, 1264)
    assert macos_ffi.jpeg_dimensions(sof) == (1264, 1008)


def test_jpeg_dimensions_skips_intervening_segments(fakes: _Fakes):
    """APPn/DQT segments before the SOF must be walked over, not misread."""
    app0 = b"\xff\xe0\x00\x10" + b"JFIF\x00" + b"\x00" * 9
    sof = b"\xff\xc2\x00\x11\x08" + struct.pack(">HH", 604, 1280)
    assert macos_ffi.jpeg_dimensions(b"\xff\xd8" + app0 + sof) == (1280, 604)


def test_jpeg_dimensions_of_garbage_is_zero_zero(fakes: _Fakes):
    """An unparseable stream degrades cosmetically, never fatally."""
    assert macos_ffi.jpeg_dimensions(b"") == (0, 0)
    assert macos_ffi.jpeg_dimensions(b"not a jpeg") == (0, 0)
    assert macos_ffi.jpeg_dimensions(b"\xff\xd8\xff") == (0, 0)
    # A truncated SOF: the length says more bytes follow than exist.
    assert macos_ffi.jpeg_dimensions(b"\xff\xd8\xff\xc0\x00\x11\x08\x03") == (0, 0)


def test_jpeg_dimensions_rejects_a_zero_length_segment(fakes: _Fakes):
    """A segment length below 2 would make the scan loop forever."""
    assert macos_ffi.jpeg_dimensions(b"\xff\xd8\xff\xe0\x00\x00\x00\x00") == (0, 0)
