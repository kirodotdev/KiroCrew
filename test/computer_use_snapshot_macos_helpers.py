"""Shared fixture and staging helpers for the macOS snapshot suites.

``test_computer_use_snapshot_macos.py`` and its topic siblings
``test_computer_use_snapshot_macos_element_actions.py`` and
``test_computer_use_snapshot_macos_tree_content.py`` import what they use from here by
name: the ``fakes`` fixture, which installs the fake frameworks from
``test_computer_use_ffi.py`` as if on macOS with the Electron opt-in wait and poll zeroed;
the ``_APP`` target; ``_req``, which builds a ``SnapshotRequest``; ``_stage_window``,
``_stage_element`` and ``_frame``, which stage a window, its elements and their
``AXValue``-boxed frames; ``_stage_scroll_bar``, the scroll area whose bar the
macOS scroll presses (``test_computer_use_macos_scroll_effect.py`` uses it too); and
``all_windows_from``, the list of every window of the session over staged ones.
Because ``fakes`` replaces ``ctypes.CDLL`` and ``find_library``,
``test_darwin_libc_handle_ratchet.py`` requires this module to carry the
``fresh_darwin_libc_handles`` ``pytestmark`` as well. This module is never collected, so
the reset runs through the same mark in each test file. It is a plain module, not a
conftest.
"""

from __future__ import annotations

import ctypes
from typing import Callable, Iterable

# Reuse the harness rather than forking a second set of fakes: a divergent copy
# would drift from the real symbol table and quietly stop proving anything.
import pytest

# The fake-framework harness is shared with ``test_computer_use_ffi`` rather than
# forked (a divergent copy would drift from the real symbol table and quietly stop
# proving anything). Imported by MODULE NAME, not as ``test.test_computer_use_ffi``:
# ``test/`` has no ``__init__.py``, so it is not a package — the dotted form happens
# to resolve when the whole suite is collected from the repo root and fails with
# ``ModuleNotFoundError`` under CI's sharded collection, which is exactly how it
# broke on the 3.10 shard. pytest inserts each test file's directory on
# ``sys.path`` (rootdir-relative ``consider_namespace_packages``-free import mode),
# so the bare module name is the form that always resolves.
from test_computer_use_ffi import _H_ELEMENT, _FakeFn, _Fakes, _in_dll

from kiro_crew import platform_compat
from kiro_crew.computer_use import macos_ffi, permissions, scroll_bar_macos, snapshot_macos
from kiro_crew.computer_use.types import AppRef, ElementRec, SnapshotRequest

# This file replaces ctypes.CDLL, find_library or a cached libc handle for a test,
# so the shared macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


_APP = AppRef(name="Fixture", pid=4242, bundle_id="dev.kirocrew.fixture", window_id=77)


def all_windows_from(listed: "Callable[[], Iterable[macos_ffi.WindowInfo]]"):
    """A stand-in for ``macos_ffi.all_windows``: what *listed* answers now, and with *among* only
    the windows of the normal layer that it picks."""

    def all_windows(*, titles=True, among=None):
        windows = list(listed())
        if among is None:
            return windows
        normal = [w for w in windows if w.layer == macos_ffi.CG_WINDOW_LAYER_NORMAL]
        wanted = among([w.window_id for w in normal])
        return [w for w in normal if w.window_id in wanted]

    return all_windows


@pytest.fixture(name="fakes")
def fakes_fixture(monkeypatch: pytest.MonkeyPatch):
    """Install the fake frameworks and force a re-bind (see test_computer_use_ffi)."""
    fake = _Fakes()
    # The fake trees are deliberately smaller than ELECTRON_STUB_NODE_THRESHOLD, so
    # nearly every test took the opt-in retry path and slept its full 2s budget --
    # ~2s x 119 tests, the slowest file in the suite. Nothing asserts on the poll
    # interval, only on the retry behaviour, which still runs.
    monkeypatch.setattr(macos_ffi, "ELECTRON_OPT_IN_WAIT_SECS", 0.0)
    monkeypatch.setattr(macos_ffi, "ELECTRON_OPT_IN_POLL_SECS", 0.0)
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    monkeypatch.setattr(macos_ffi.platform_compat, "IS_MACOS", True, raising=False)
    monkeypatch.setattr(permissions.platform_compat, "IS_MACOS", True, raising=False)
    monkeypatch.setattr(ctypes.util, "find_library", lambda name: f"/fake/{name}")
    monkeypatch.setattr(ctypes, "CDLL", lambda path, *a, **k: fake.by_name(path))
    monkeypatch.setattr(
        ctypes.c_void_p,
        "in_dll",
        staticmethod(lambda lib, name: _in_dll(lib, name)),
        raising=False,
    )
    macos_ffi.reset_frameworks()
    yield fake
    macos_ffi.reset_frameworks()


def _name_no_window(fake: _Fakes) -> None:
    """The app names no focused window either, as when it has none or cannot answer."""
    fake.ax.attrs.pop((_H_ELEMENT, "AXFocusedWindow"), None)


@pytest.fixture(name="keys")
def keys_fixture(fakes: _Fakes) -> None:
    """The target's window has the keys and no title, for a test that stages no window."""
    _give_keys(fakes, fakes.new_element())


def _give_keys(fake: _Fakes, window: int, window_id: int = _APP.window_id) -> None:
    """The app says that *window*, with this CoreGraphics id, is its focused one: keys go there."""

    others = getattr(fake.ax, "_AXUIElementGetWindow", None)

    def get_window(elem, out_ref) -> int:
        if fake.ax._id(elem) != window:
            return others(elem, out_ref) if others is not None else -25201
        out_ref._obj.value = window_id
        return 0

    fake.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = window
    fake.ax._AXUIElementGetWindow = _FakeFn(get_window)


def _frame(fake: _Fakes, handle: int, x: float, y: float, w: float, h: float) -> None:
    """Give *handle* an ``AXPosition``/``AXSize`` pair, as real AX does.

    Both are ``AXValue`` BOXES, not plain numbers — staging them any other way
    would sidestep the type check ``macos_ffi._unbox_ax_value`` exists for and the
    test would pass against a path production never takes.
    """
    fake.ax.attrs[(handle, "AXPosition")] = fake.ax.ax_value(macos_ffi.K_AX_VALUE_CG_POINT, x, y)
    fake.ax.attrs[(handle, "AXSize")] = fake.ax.ax_value(macos_ffi.K_AX_VALUE_CG_SIZE, w, h)


def _stage_window(
    fake: _Fakes,
    *,
    children: list[dict] | None = None,
    bounds: tuple[float, float, float, float] | None = None,
) -> int:
    """Stage one app element owning one window, with an optional child list.

    Returns the window handle. Each child dict may carry ``role``, ``subrole``,
    ``title``, ``value``, ``actions``, ``frame``, ``selected``, ``expanded``,
    ``settable``, ``rows`` and ``visible_children``.

    *bounds* gives the WINDOW its own rect, which is what turns element frames on:
    without it ``_local_frame`` has no origin to subtract and every record's
    ``frame`` is ``None`` — the deliberate degradation, and the default here so
    existing cases keep asserting exactly what they asserted before.
    """
    window = fake.new_element()
    # The app element handle the fake's AXUIElementCreateApplication returns.
    app_handle = _H_ELEMENT
    fake.ax.attrs[(app_handle, "AXWindows")] = fake.new_array([window])
    fake.ax.attrs[(window, "AXRole")] = fake.new_string("AXWindow")
    fake.ax.attrs[(window, "AXTitle")] = fake.new_string("Fixture Window")
    _give_keys(fake, window)
    if bounds is not None:
        _frame(fake, window, *bounds)

    kids: list[int] = []
    for spec in children or []:
        child = _stage_element(fake, spec)
        kids.append(child)
    if kids:
        fake.ax.attrs[(window, "AXChildren")] = fake.new_array(kids)
    return window


def _stage_element(fake: _Fakes, spec: dict) -> int:
    """Stage one element from a spec dict and return its handle.

    Split out of ``_stage_window`` so a test can build a nested shape (a row inside
    a pressable wrapper, a table whose rows live in ``AXRows``) without hand-rolling
    the attribute staging and getting the AXValue boxing subtly wrong.
    """
    handle = spec.get("handle") or fake.new_element()
    fake.ax.attrs[(handle, "AXRole")] = fake.new_string(spec.get("role", "AXGroup"))
    if spec.get("subrole"):
        fake.ax.attrs[(handle, "AXSubrole")] = fake.new_string(spec["subrole"])
    if spec.get("title"):
        fake.ax.attrs[(handle, "AXTitle")] = fake.new_string(spec["title"])
    if spec.get("value"):
        fake.ax.attrs[(handle, "AXValue")] = fake.new_string(spec["value"])
    if spec.get("actions") is not None:
        fake.ax.actions[handle] = fake.new_array([fake.new_string(a) for a in spec["actions"]])
    if spec.get("frame") is not None:
        _frame(fake, handle, *spec["frame"])
    if spec.get("selected") is not None:
        fake.ax.attrs[(handle, "AXSelected")] = fake.new_bool(spec["selected"])
    if spec.get("expanded") is not None:
        fake.ax.attrs[(handle, "AXExpanded")] = fake.new_bool(spec["expanded"])
    if spec.get("settable"):
        fake.ax.settable[(handle, "AXValue")] = True
    for attr, key in (("AXChildren", "children"), ("AXRows", "rows")):
        if spec.get(key):
            nested = [_stage_element(fake, s) for s in spec[key]]
            fake.ax.attrs[(handle, attr)] = fake.new_array(nested)
    if spec.get("visible_children"):
        # Staged as HANDLES, not specs, so a test can put the SAME row in both
        # AXRows and AXVisibleChildren — which is the shape the identity dedup
        # exists for, and which nested specs could not express.
        fake.ax.attrs[(handle, "AXVisibleChildren")] = fake.new_array(
            list(spec["visible_children"])
        )
    return handle


def _req(**kw) -> SnapshotRequest:
    base = dict(max_nodes=200, max_depth=32, text_limit=500, want_image=False)
    base.update(kw)
    return SnapshotRequest(**base)


def _stage_scroll_bar(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    *,
    position: float,
    enabled: bool = True,
    moves: bool = True,
    stale_reads: int = 0,
    max_moves: int = 99,
    unreadable_from: "int | None" = None,
    ax_pages: int = 0,
    refusal_moves_to: "float | None" = None,
) -> "tuple[ElementRec, list[int]]":
    """A TextEdit-shaped scroll area: its AX scroll action is refused, and its
    vertical bar exposes both page areas. Each accepted increment press moves the
    bar 0.6 toward the end when *moves*, so a long request reaches the bottom.
    The bar's AXValue keeps reporting the old position for *stale_reads* reads
    after each press, as an animated scroll does on a real Mac. From the
    *unreadable_from*-th press on (``0``: from the start) the bar answers every
    AXValue read with an AX error, as a bar that reports no position does. The
    scroll area accepts its AX scroll action for the first *ax_pages* pages, each
    taking the bar to the end, and refuses it after that. With *refusal_moves_to*
    set, each refusal also moves the bar there first, as a real AXScrollArea reset
    its view to the top when it refused AXScrollDownByPage.

    Returns the scroll area's record and the page-area handles pressed, in order.
    """
    monkeypatch.setattr(scroll_bar_macos, "SETTLE_INTERVAL_SECS", 0.0)
    area, bar = fakes.new_element(), fakes.new_element()
    increment, decrement = fakes.new_element(), fakes.new_element()
    _stage_window(
        fakes,
        children=[
            {
                "handle": area,
                "role": "AXScrollArea",
                "frame": (100.0, 200.0, 400.0, 300.0),
                "children": [
                    {
                        "handle": bar,
                        "role": "AXScrollBar",
                        "children": [
                            {"handle": increment, "role": "AXButton", "subrole": "AXIncrementPage"},
                            {"handle": decrement, "role": "AXButton", "subrole": "AXDecrementPage"},
                        ],
                    }
                ],
            }
        ],
        bounds=(50.0, 60.0, 800.0, 600.0),
    )
    fakes.ax.attrs[(area, "AXVerticalScrollBar")] = bar
    fakes.ax.attrs[(bar, "AXEnabled")] = fakes.new_bool(enabled)
    fakes.ax.attrs[(bar, "AXValue")] = fakes.new_number(position)
    if unreadable_from == 0:
        fakes.ax.attrs[(bar, "AXValue")] = macos_ffi.AX_ERR_NO_VALUE
    for action in ("AXScrollDownByPage", "AXScrollUpByPage"):
        fakes.ax.perform_results[(area, action)] = macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED
    presses: list[int] = []
    pending: dict[str, float | int] = {}
    perform = fakes.ax.AXUIElementPerformAction
    copy_attr = fakes.ax.AXUIElementCopyAttributeValue
    ax_left = [ax_pages]

    def press(elem, name_ref):
        identity = fakes.heap.identity(elem)
        if identity == area and ax_left[0]:
            ax_left[0] -= 1
            fakes.ax.attrs[(bar, "AXValue")] = fakes.new_number(1.0)
            return macos_ffi.AX_ERR_SUCCESS
        if identity == area and refusal_moves_to is not None:
            fakes.ax.attrs[(bar, "AXValue")] = fakes.new_number(refusal_moves_to)
        result = perform(elem, name_ref)
        if identity in (increment, decrement) and moves:
            presses.append(identity)
            if unreadable_from is not None and len(presses) >= unreadable_from:
                fakes.ax.attrs[(bar, "AXValue")] = macos_ffi.AX_ERR_NO_VALUE
                return result
            if len(presses) > max_moves:
                return result
            current = fakes.heap.payload(fakes.ax.attrs[(bar, "AXValue")])
            value = min(1.0, current + 0.6) if identity == increment else max(0.0, current - 0.6)
            pending.update(value=value, stale=stale_reads)
        return result

    def read(elem, key, out_ref):
        if fakes.heap.identity(elem) == bar and fakes.heap.payload(key) == "AXValue" and pending:
            if pending["stale"]:
                pending["stale"] -= 1
            else:
                fakes.ax.attrs[(bar, "AXValue")] = fakes.new_number(pending.pop("value"))
                pending.clear()
        return copy_attr(elem, key, out_ref)

    fakes.ax.AXUIElementPerformAction = _FakeFn(press)
    fakes.ax.AXUIElementCopyAttributeValue = _FakeFn(read)
    rec = next(
        r for r in snapshot_macos.build_snapshot(_APP, _req()).elements if r.role == "AXScrollArea"
    )
    return rec, presses
