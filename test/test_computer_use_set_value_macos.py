"""The macOS ``set_value`` readback, driven through the fake frameworks on every host.

``set_value_macos.write`` reads the element before and after the write, through the
element it wrote, and reports an ``EffectFact``; ``MacOSBackend.set_value`` refuses a
write that fact proves did not apply. The fake ``AXUIElementSetAttributeValue`` stores
nothing by default, which is the control that ignores the write; ``_apply_writes``
makes it a control that takes it, now or a few reads later.
"""

from __future__ import annotations

import collections
import logging

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_element,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import effect, macos_driver, macos_ffi, set_value_macos, snapshot_macos
from kiro_crew.computer_use.types import (
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    READBACK_UNCHANGED,
    SURFACE_DOCUMENT,
    SURFACE_NATIVE,
    SURFACE_WEB,
    EffectFact,
)
from kiro_crew.testing.clock import ManualClock

# The ``fakes`` fixture replaces ctypes.CDLL and find_library, so the shared macOS
# handle caches are put back after each test (see the helpers module).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_SECRET = "s3cr3t-written-value"


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    """One manual clock behind the reread's pauses and the readback's budget."""
    clock = ManualClock()
    clock.install(monkeypatch, effect)
    clock.install(monkeypatch, set_value_macos)
    return clock


def _apply_writes(fakes: _Fakes, *, after_reads: int = 0, stored: object = None) -> None:
    """Make a write land, visible from the ``after_reads + 1``-th read after it.

    *stored* replaces what the control then answers (an AX error code, say); by
    default it answers the written string.
    """
    ax = fakes.ax
    pending: dict[tuple[int, str], list] = {}
    original_set, original_copy = ax._set_attr, ax._copy_attr

    def set_attr(elem, key, value):
        err = original_set(elem, key, value)
        if err == macos_ffi.AX_ERR_SUCCESS:
            pending[(ax._id(elem), ax.heap.payload(key))] = [after_reads, ax.heap.payload(value)]
        return err

    def copy_attr(elem, key, out_ref):
        slot_key = (ax._id(elem), ax.heap.payload(key))
        slot = pending.get(slot_key)
        if slot is not None:
            if slot[0] == 0:
                ax.attrs[slot_key] = fakes.new_string(slot[1]) if stored is None else stored
                del pending[slot_key]
            else:
                slot[0] -= 1
        return original_copy(elem, key, out_ref)

    ax.AXUIElementSetAttributeValue._fn = set_attr
    ax.AXUIElementCopyAttributeValue._fn = copy_attr


def _slow_reads(fakes: _Fakes, clock: ManualClock, secs: float, *, only: str = "") -> None:
    """Every AX read (or only reads of *only*) answers *secs* late, as a hung app does."""
    ax = fakes.ax
    original = ax.AXUIElementCopyAttributeValue._fn

    def copy_attr(elem, key, out_ref):
        if not only or ax.heap.payload(key) == only:
            clock.advance(secs)
        return original(elem, key, out_ref)

    ax.AXUIElementCopyAttributeValue._fn = copy_attr


def _field(fakes: _Fakes, *, value: str = "old", document: object = None) -> tuple[int, int]:
    """A settable text field whose parent is its window: ``(field, window)``."""
    window = _stage_window(fakes)
    field = _stage_element(fakes, {"role": "AXTextField", "value": value, "settable": True})
    fakes.ax.attrs[(field, "AXParent")] = window
    if document is not None:
        fakes.ax.attrs[(window, "AXDocument")] = document
    return field, window


def _reads(fakes: _Fakes, attr: str) -> int:
    return sum(
        1
        for name, args in fakes.ax.calls
        if name == "AXUIElementCopyAttributeValue" and args[1] == attr
    )


def _write(fakes: _Fakes, element: int, value: str = "new") -> tuple[int, EffectFact]:
    """``write`` with a leak check: nothing it minted may stay live.

    A value ``_apply_writes`` staged is the control's own state, not a reference
    ``write`` took, so it is left out of the balance.
    """
    live_before = collections.Counter(fakes.heap.live)
    result = set_value_macos.write(element, value)
    assert result is not None
    staged = {v for v in fakes.ax.attrs.values() if isinstance(v, int) and v > 0}
    leaked = collections.Counter(h for h in fakes.heap.live if h not in staged) - live_before
    assert not leaked, f"references left unreleased: {sorted(leaked)}"
    return result


class TestTheReadback:
    def test_a_write_the_control_took_is_confirmed(self, fakes: _Fakes, clock: ManualClock):
        field, _ = _field(fakes)
        _apply_writes(fakes)
        err, fact = _write(fakes, field)
        assert err == macos_ffi.AX_ERR_SUCCESS
        assert fact == EffectFact(readback=READBACK_MATCHED, same_handle=True)
        assert effect.resolve(fact)[0] == effect.CONFIRMED
        assert clock.sleeps == ()
        assert _reads(fakes, "AXValue") == 2, "one read before, one after"

    def test_a_control_that_applies_late_is_caught_by_the_rereads(
        self, fakes: _Fakes, clock: ManualClock
    ):
        field, _ = _field(fakes)
        _apply_writes(fakes, after_reads=2)
        _, fact = _write(fakes, field)
        assert fact.readback == READBACK_MATCHED
        assert clock.sleeps == (effect.REREAD_INTERVAL_SECS,) * 2

    def test_an_old_value_after_every_reread_reads_unchanged(
        self, fakes: _Fakes, clock: ManualClock
    ):
        field, _ = _field(fakes)
        _, fact = _write(fakes, field)
        assert fact == EffectFact(readback=READBACK_UNCHANGED, same_handle=True)
        assert effect.write_not_applied(fact)
        assert clock.sleeps == (effect.REREAD_INTERVAL_SECS,) * effect.REREAD_COUNT
        assert _reads(fakes, "AXValue") == 2 + effect.REREAD_COUNT

    def test_clearing_a_field_confirms_when_it_answers_no_value(
        self, fakes: _Fakes, clock: ManualClock
    ):
        field, _ = _field(fakes)
        _apply_writes(fakes, stored=macos_ffi.AX_ERR_NO_VALUE)
        _, fact = _write(fakes, field, "")
        assert fact.readback == READBACK_MATCHED


class TestTheSurface:
    def test_web_content_reads_the_web_reason_and_reads_no_value(
        self, fakes: _Fakes, clock: ManualClock
    ):
        """The echo is untrusted either way, so the walk stops before any value read."""
        window = _stage_window(fakes)
        web = _stage_element(fakes, {"role": "AXWebArea"})
        group = _stage_element(fakes, {"role": "AXGroup"})
        field = _stage_element(fakes, {"role": "AXTextField", "value": "old", "settable": True})
        fakes.ax.attrs[(field, "AXParent")] = group
        fakes.ax.attrs[(group, "AXParent")] = web
        fakes.ax.attrs[(web, "AXParent")] = window
        err, fact = _write(fakes, field)
        assert err == macos_ffi.AX_ERR_SUCCESS
        assert fact.surface == SURFACE_WEB
        assert effect.resolve(fact) == (effect.COULD_NOT_CONFIRM, effect.REASON_WEB_ECHO)
        assert not effect.write_not_applied(fact), "an old web value proves nothing"
        assert _reads(fakes, "AXValue") == 0
        assert clock.sleeps == ()
        writes = [a for n, a in fakes.ax.calls if n == "AXUIElementSetAttributeValue"]
        assert len(writes) == 1, "the write itself is never skipped"

    def test_a_web_area_element_is_itself_web(self, fakes: _Fakes, clock: ManualClock):
        _stage_window(fakes)
        web = _stage_element(fakes, {"role": "AXWebArea"})
        _, fact = _write(fakes, web)
        assert fact.surface == SURFACE_WEB

    def test_a_document_window_reads_the_document_reason(self, fakes: _Fakes, clock: ManualClock):
        field, _ = _field(fakes, document=fakes.new_string("file:///tmp/notes.txt"))
        _apply_writes(fakes)
        _, fact = _write(fakes, field)
        assert fact == EffectFact(
            readback=READBACK_MATCHED, same_handle=True, surface=SURFACE_DOCUMENT
        )
        assert effect.resolve(fact) == (effect.COULD_NOT_CONFIRM, effect.REASON_DOCUMENT_EDIT)

    def test_a_document_window_still_proves_a_write_did_not_apply(
        self, fakes: _Fakes, clock: ManualClock
    ):
        field, _ = _field(fakes, document=fakes.new_string("file:///tmp/notes.txt"))
        _, fact = _write(fakes, field)
        assert fact.surface == SURFACE_DOCUMENT
        assert effect.write_not_applied(fact)

    @pytest.mark.parametrize(
        "document",
        [None, macos_ffi.AX_ERR_NO_VALUE, "empty"],
        ids=["unsupported", "no-value", "empty"],
    )
    def test_a_window_without_a_document_is_native(
        self, fakes: _Fakes, clock: ManualClock, document
    ):
        staged = fakes.new_string("") if document == "empty" else document
        field, _ = _field(fakes, document=staged)
        _apply_writes(fakes)
        _, fact = _write(fakes, field)
        assert fact.surface == SURFACE_NATIVE

    def test_an_unreadable_document_attribute_reads_no_value(
        self, fakes: _Fakes, clock: ManualClock
    ):
        field, _ = _field(fakes, document=macos_ffi.AX_ERR_CANNOT_COMPLETE)
        _apply_writes(fakes)
        _, fact = _write(fakes, field)
        assert fact.readback == READBACK_INCONCLUSIVE
        assert _reads(fakes, "AXValue") == 0

    def test_no_parent_before_a_window_reads_no_value(self, fakes: _Fakes, clock: ManualClock):
        _stage_window(fakes)
        field = _stage_element(fakes, {"role": "AXTextField", "value": "old", "settable": True})
        _apply_writes(fakes)
        err, fact = _write(fakes, field)
        assert err == macos_ffi.AX_ERR_SUCCESS
        assert fact.readback == READBACK_INCONCLUSIVE
        assert _reads(fakes, "AXValue") == 0

    def test_the_walk_stops_at_its_hop_bound(self, fakes: _Fakes, clock: ManualClock):
        """A parent chain that never reaches a window (here a cycle) ends at the bound."""
        _stage_window(fakes)
        group = _stage_element(fakes, {"role": "AXGroup"})
        fakes.ax.attrs[(group, "AXParent")] = group
        _, fact = _write(fakes, group)
        assert fact.readback == READBACK_INCONCLUSIVE
        assert _reads(fakes, "AXParent") == set_value_macos.SURFACE_HOPS

    def test_the_deepest_element_a_walk_shows_reaches_its_window(
        self, fakes: _Fakes, clock: ManualClock
    ):
        """A walk numbers elements down to ``SURFACE_HOPS`` below the window, so that
        many parents must still reach it and read the window's own role."""
        parent = _stage_window(fakes)
        for _ in range(set_value_macos.SURFACE_HOPS - 1):
            group = _stage_element(fakes, {"role": "AXGroup"})
            fakes.ax.attrs[(group, "AXParent")] = parent
            parent = group
        field = _stage_element(fakes, {"role": "AXTextField", "value": "old", "settable": True})
        fakes.ax.attrs[(field, "AXParent")] = parent
        _apply_writes(fakes)
        _, fact = _write(fakes, field)
        assert fact == EffectFact(readback=READBACK_MATCHED, same_handle=True)
        assert _reads(fakes, "AXParent") == set_value_macos.SURFACE_HOPS


class TestEveryReadStops:
    """At the first unreadable answer, and at the readback's total budget."""

    def test_an_unreadable_answer_after_the_write_ends_the_rereads(
        self, fakes: _Fakes, clock: ManualClock
    ):
        field, _ = _field(fakes)
        _apply_writes(fakes, stored=macos_ffi.AX_ERR_CANNOT_COMPLETE)
        _, fact = _write(fakes, field)
        assert fact.readback == READBACK_INCONCLUSIVE
        assert effect.resolve(fact) == (effect.COULD_NOT_CONFIRM, effect.REASON_UNREADABLE)
        assert clock.sleeps == ()
        assert _reads(fakes, "AXValue") == 2

    def test_an_unreadable_value_before_the_write_skips_the_rereads(
        self, fakes: _Fakes, clock: ManualClock
    ):
        field, _ = _field(fakes)
        fakes.ax.attrs[(field, "AXValue")] = macos_ffi.AX_ERR_CANNOT_COMPLETE
        err, fact = _write(fakes, field)
        assert err == macos_ffi.AX_ERR_SUCCESS
        assert fact.readback == READBACK_INCONCLUSIVE
        assert _reads(fakes, "AXValue") == 1

    def test_a_hung_app_ends_the_surface_walk_at_the_budget(
        self, fakes: _Fakes, clock: ManualClock
    ):
        field, _ = _field(fakes)
        _slow_reads(fakes, clock, 0.6)
        err, fact = _write(fakes, field)
        assert err == macos_ffi.AX_ERR_SUCCESS
        assert fact.readback == READBACK_INCONCLUSIVE
        # The field's role at +0.6 s, its parent at +1.2 s: the walk itself stops
        # there, before the window's role, not only the value reads after it.
        assert _reads(fakes, "AXRole") == 1
        assert _reads(fakes, "AXValue") == 0
        writes = [a for n, a in fakes.ax.calls if n == "AXUIElementSetAttributeValue"]
        assert len(writes) == 1, "the write itself is never skipped"

    def test_a_window_reached_past_the_budget_is_not_read(self, fakes: _Fakes, clock: ManualClock):
        """The window's role answers at +1.2 s, so its ``AXDocument`` is never asked."""
        field, _ = _field(fakes, document=fakes.new_string("file:///tmp/notes.txt"))
        _slow_reads(fakes, clock, 0.4)
        _, fact = _write(fakes, field)
        assert fact.readback == READBACK_INCONCLUSIVE
        assert _reads(fakes, "AXRole") == 2
        assert _reads(fakes, "AXDocument") == 0
        assert _reads(fakes, "AXValue") == 0

    def test_a_slow_value_ends_the_rereads_at_the_budget(self, fakes: _Fakes, clock: ManualClock):
        field, _ = _field(fakes)
        _slow_reads(fakes, clock, 0.6, only="AXValue")
        _, fact = _write(fakes, field)
        # Before at +0.6 s, the first after at +1.2 s still old, then one pause and
        # the budget is spent: inconclusive, never a refusal built on a cut-off read.
        assert fact.readback == READBACK_INCONCLUSIVE
        assert not effect.write_not_applied(fact)
        assert clock.sleeps == (effect.REREAD_INTERVAL_SECS,)
        assert _reads(fakes, "AXValue") == 2


class TestTheBackend:
    """``MacOSBackend.set_value``: the fact rides on an ok result, a proven no-op refuses."""

    @staticmethod
    def _target(fakes: _Fakes, *, document: object = None):
        window = _stage_window(
            fakes,
            children=[{"role": "AXTextField", "title": "Name", "value": "old", "settable": True}],
        )
        field = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])[0]
        fakes.ax.attrs[(field, "AXParent")] = window
        if document is not None:
            fakes.ax.attrs[(window, "AXDocument")] = document
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.role == "AXTextField")
        return macos_driver.MacOSBackend(), rec

    def test_a_write_that_did_not_apply_is_refused(self, fakes: _Fakes, clock: ManualClock):
        """The old value is still there after the rereads, so the call fails closed."""
        backend, rec = self._target(fakes)
        result = backend.set_value(_APP, rec, "new")
        assert result.ok is False
        assert result.text == effect.ERR_WRITE_NOT_APPLIED.format(index=rec.index)
        assert result.effect is None
        assert clock.sleeps == (effect.REREAD_INTERVAL_SECS,) * effect.REREAD_COUNT

    def test_a_document_write_that_did_not_apply_is_refused(
        self, fakes: _Fakes, clock: ManualClock
    ):
        backend, rec = self._target(fakes, document=fakes.new_string("file:///tmp/a.txt"))
        result = backend.set_value(_APP, rec, "new")
        assert result.ok is False

    def test_a_write_that_applied_carries_its_fact(self, fakes: _Fakes, clock: ManualClock):
        backend, rec = self._target(fakes)
        _apply_writes(fakes)
        result = backend.set_value(_APP, rec, "new")
        assert result.ok is True
        assert result.text == f"set element {rec.index}"
        assert result.effect == EffectFact(readback=READBACK_MATCHED, same_handle=True)
        assert effect.line(result.effect) == effect.line(
            EffectFact(readback=READBACK_MATCHED, same_handle=True)
        )

    def test_an_ax_refusal_is_still_the_ax_refusal(self, fakes: _Fakes, clock: ManualClock):
        backend, rec = self._target(fakes)
        window_children = [
            h
            for (h, attr) in fakes.ax.attrs
            if attr == "AXRole" and fakes.heap.payload(fakes.ax.attrs[(h, attr)]) == "AXTextField"
        ]
        fakes.ax.set_results[(window_children[0], "AXValue")] = (
            macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED
        )
        result = backend.set_value(_APP, rec, "new")
        assert result.ok is False
        assert result.text != effect.ERR_WRITE_NOT_APPLIED.format(index=rec.index)

    @pytest.mark.parametrize("applies", [True, False], ids=["applied", "not-applied"])
    def test_the_value_is_never_quoted_or_logged(
        self, fakes: _Fakes, clock: ManualClock, caplog: pytest.LogCaptureFixture, applies
    ):
        backend, rec = self._target(fakes)
        if applies:
            _apply_writes(fakes)
        with caplog.at_level(logging.DEBUG):
            result = backend.set_value(_APP, rec, _SECRET)
        assert result.ok is applies
        assert _SECRET not in result.text
        assert _SECRET not in effect.line(result.effect)
        assert _SECRET not in caplog.text
