"""The macOS element lookup is the drift check, so the service makes no walk for it.

Before every element action the service re-walked the window to compare the record at
the index with the one the model was shown, and then the driver walked it again to find
the element. The macOS driver declares ``lookup_checks_drift``: its lookup compares
``render.fingerprint`` before it acts, and on a mismatch or a missing index performs
nothing and returns ``lookup_drift.refused``. What these tests pin:

* a successful element action walks the window twice (the lookup and the refresh),
  not three times, and only the macOS driver declares the check;
* a drifted element is refused with the same drift text, naming both records, for
  every element tool, and nothing is pressed, focused, typed or set;
* an element gone from the index is refused as "no element at that index", and a
  lookup that a read the app did not answer, or the walk's time limit, ended before
  the index as not responding, with the snapshot kept;
* the refusal drops the snapshot, so a retry has to read the window again;
* the input-target policy now runs first, so a secure field that also drifted gets
  the secure-field refusal; nothing acts either way;
* a drift result that reaches the service outside ``drift_refusal`` still refuses.

The real macOS driver runs on the fake frameworks, through the dispatch chokepoint
where a test says so. The ``fakes`` fixture and the staging helpers live in
``computer_use_snapshot_macos_helpers.py``.
"""

from __future__ import annotations

import ctypes
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _name_no_window,
    _req,
    _stage_window,
    fakes_fixture,
)
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable
from test_computer_use_ffi import _H_ELEMENT, _TID_ELEMENT, _FakeFn, _Fakes
from test_computer_use_macos_read_timeout import _stall

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import lookup_drift, macos_driver, macos_ffi, macos_ffi_ax, render
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import session_macos, snapshot_macos, stuck_windows
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use import what_changed
from kiro_crew.computer_use.backend import ComputerUseBackend, UnsupportedBackend
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    ERROR_PREFIX,
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_PERFORM_ACTION,
    TOOL_PRESS_KEY,
    TOOL_SCROLL,
    TOOL_SET_VALUE,
    TOOL_TYPE_TEXT,
    ClickRequest,
    ComputerUseError,
    DriverResult,
    ElementRec,
    StaleIndex,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend

# This file installs the fake frameworks, which replace ctypes.CDLL and find_library,
# so the shared macOS handle caches are put back after each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

#: More controls than ``ELECTRON_STUB_NODE_THRESHOLD``, so no snapshot here waits on
#: the Electron opt-in.
_BUTTON_COUNT = 30
#: The button the model addresses.
_SHOWN = 5

#: The AX calls that act on an element, as opposed to reading it, and the event post.
_ACTING_AX = ("AXUIElementPerformAction", "AXUIElementSetAttributeValue")
_POSTED = "CGEventPostToPid"

#: Every element tool and its own required arguments.
_ELEMENT_TOOLS: dict[str, dict[str, Any]] = {
    TOOL_CLICK: {},
    TOOL_TYPE_TEXT: {"text": "x"},
    TOOL_PRESS_KEY: {"key": "a"},
    TOOL_SET_VALUE: {"value": "x"},
    TOOL_SCROLL: {"direction": "down"},
    TOOL_PERFORM_ACTION: {"action": "AXPress"},
}

#: Every driver verb that looks an element up, called with *rec*.
_VERBS: dict[str, Callable[[macos_driver.MacOSBackend, ElementRec], DriverResult]] = {
    "click": lambda b, rec: b.click(_APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)),
    "type_text": lambda b, rec: b.type_text(_APP, rec, "x"),
    "press_key": lambda b, rec: b.press_key(_APP, rec, "a"),
    "set_value": lambda b, rec: b.set_value(_APP, rec, "x"),
    "scroll": lambda b, rec: b.scroll(_APP, rec, "down", 1.0),
    "perform_action": lambda b, rec: b.perform_action(_APP, rec, "AXPress"),
}


def _stage(fakes: _Fakes, *, secure_at: int = -1) -> list[int]:
    """Stage the window's buttons and return their handles in order."""
    handles = [fakes.new_element() for _ in range(_BUTTON_COUNT)]
    specs: list[dict] = [
        {"handle": handle, "role": "AXButton", "title": f"b{i}", "actions": ["AXPress"]}
        for i, handle in enumerate(handles)
    ]
    if secure_at >= 0:
        specs[secure_at] = {
            "handle": handles[secure_at],
            "role": "AXTextField",
            "subrole": "AXSecureTextField",
            "title": f"b{secure_at}",
        }
    _stage_window(fakes, children=specs)
    return handles


def _retitle(fakes: _Fakes, handle: int, title: str) -> None:
    fakes.ax.attrs[(handle, "AXTitle")] = fakes.new_string(title)


def _acted(fakes: _Fakes, handles: list[int]) -> list[str]:
    """Every call that acted on one of *handles* or posted an event, in order.

    Limited to the staged controls: a snapshot of a small window writes the Electron
    opt-in on the application element, which acts on no control.
    """
    acting = [name for name, args in fakes.ax.calls if name in _ACTING_AX and args[0] in handles]
    return acting + [name for name, _ in fakes.cg.calls if name == _POSTED]


def _shown_index(title: str) -> int:
    cached = cu_index.get_shared_index().get(_APP.window_key, session_key=_SESSION)
    assert cached is not None, "no snapshot is cached"
    return next(rec.index for rec in cached.elements if rec.title == title)


class _FixtureMac(macos_driver.MacOSBackend):
    """The real macOS driver, resolving every query to the staged fixture app.

    App resolution reads the window server and running processes, which the fake
    frameworks do not model; everything an element tool does after it is the
    production path.
    """

    def resolve_app(self, query: str) -> DriverResult:
        return DriverResult(ok=True, app=_APP)


@pytest.fixture(name="mac")
def mac_fixture(fakes: _Fakes, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Fakes]:
    """Register :class:`_FixtureMac` behind the dispatcher with clean singletons."""
    instance = _FixtureMac()
    cu_backend.register_computer_use_backend(lambda: instance)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()
    # The post-action repaint wait is a real sleep and the fakes repaint nothing.
    monkeypatch.setattr(cu_tools, "POST_ACTION_SETTLE_SECS", 0.0)
    yield fakes
    cu_backend.register_computer_use_backend(None)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()


@pytest.fixture(name="walks")
def walks_fixture(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count every macOS tree walk, snapshot and lookup alike."""
    seen: list[int] = []
    real = snapshot_macos._walk

    def counting(*args: Any, **kwargs: Any):
        seen.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(snapshot_macos, "_walk", counting)
    return seen


def _slow(fakes: _Fakes, clock: ManualClock, handle: int, *, secs: float) -> None:
    """Make every read of *handle* answer, each *secs* after it was sent."""
    real = fakes.ax.AXUIElementCopyAttributeValue

    def copy(elem, key, out):
        if fakes.heap.identity(elem) == handle:
            clock.advance(secs)
        return real(elem, key, out)

    fakes.ax.AXUIElementCopyAttributeValue = _FakeFn(copy)


def _read(keystone: Path, mac: _Fakes, **stage: Any) -> list[int]:
    _enable(keystone)
    handles = _stage(mac, **stage)
    shown = _dispatch(TOOL_GET_STATE, app=_APP.name, screenshot=False)
    assert not shown.startswith(ERROR_PREFIX), shown
    mac.ax.calls.clear()
    mac.cg.calls.clear()
    return handles


class TestTheServiceMakesNoWalkForIt:
    def test_only_the_native_macos_and_windows_drivers_declare_the_check(self):
        assert macos_driver.MacOSBackend.lookup_checks_drift is True
        assert WindowsBackend.lookup_checks_drift is True
        assert ComputerUseBackend.lookup_checks_drift is False
        for backend in (
            UnsupportedBackend,
            LinuxBackend,
            FakeComputerUseBackend,
        ):
            assert backend.lookup_checks_drift is False, backend.__name__

    def test_a_click_walks_the_window_twice(
        self, keystone: Path, mac: _Fakes, walks: list[int], monkeypatch: pytest.MonkeyPatch
    ):
        """The lookup and the refresh; no walk before them."""
        # Nothing changes here, so the refresh would be made again for a moment.
        monkeypatch.setattr(what_changed, "WAIT_SECS", 0.0)
        handles = _read(keystone, mac)
        walks.clear()

        result = _dispatch(TOOL_CLICK, app=_APP.name, element_index=_shown_index("b5"))

        assert not result.startswith(ERROR_PREFIX), result
        assert len(walks) == 2
        assert [args[0] for name, args in mac.ax.calls if name in _ACTING_AX] == [handles[_SHOWN]]


class TestADriftedElementIsRefusedWithNothingDone:
    @pytest.mark.parametrize("tool", sorted(_ELEMENT_TOOLS))
    def test_every_element_tool(self, tool: str, keystone: Path, mac: _Fakes):
        handles = _read(keystone, mac)
        index = _shown_index("b5")
        _retitle(mac, handles[_SHOWN], "Delete")

        result = _dispatch(tool, app=_APP.name, element_index=index, **_ELEMENT_TOOLS[tool])

        assert result.startswith(ERROR_PREFIX), result
        assert f"element_index {index} changed since" in result
        assert '"b5"' in result and '"Delete"' in result
        assert _acted(mac, handles) == []

    def test_a_new_description_is_not_quoted_ahead_of_the_window(self, keystone: Path, mac: _Fakes):
        """It was read alone, so nothing around it could tell a credential in it."""
        _enable(keystone)
        handles = _stage(mac)
        _retitle(mac, handles[_SHOWN], "")
        described = (handles[_SHOWN], "AXDescription")
        mac.ax.attrs[described] = mac.new_string("Play")
        _dispatch(TOOL_GET_STATE, app=_APP.name, screenshot=False)
        cached = cu_index.get_shared_index().get(_APP.window_key, session_key=_SESSION)
        assert cached is not None
        index = next(rec.index for rec in cached.elements if rec.value == "Play")
        mac.ax.attrs[described] = mac.new_string("Pause")

        result = _dispatch(TOOL_CLICK, app=_APP.name, element_index=index)

        sentence, tree = result.split("Current state:")
        assert '"Play"' in sentence and "Pause" not in sentence and "Pause" in tree

    def test_an_element_gone_from_the_index(self, keystone: Path, mac: _Fakes):
        handles = _read(keystone, mac)
        index = _shown_index("b29")
        # The window now lists only its first ten buttons.
        kids_key = next(
            key
            for key, value in mac.ax.attrs.items()
            if key[1] == "AXChildren" and handles[0] in mac.heap.payload(value)
        )
        mac.ax.attrs[kids_key] = mac.new_array(handles[:10])

        result = _dispatch(TOOL_CLICK, app=_APP.name, element_index=index)

        assert result.startswith(ERROR_PREFIX), result
        assert "no element at that index" in result
        assert _acted(mac, handles) == []

    def test_the_refusal_shows_and_caches_the_window_now(self, keystone: Path, mac: _Fakes):
        """The old snapshot is dropped and the read the refusal shows takes its place."""
        handles = _read(keystone, mac)
        index = _shown_index("b5")
        _retitle(mac, handles[_SHOWN], "Delete")

        result = _dispatch(TOOL_CLICK, app=_APP.name, element_index=index)

        assert result.startswith(ERROR_PREFIX), result
        assert "\n\nCurrent state:\n" in result
        assert _shown_index("Delete") == index
        assert _acted(mac, handles) == []

    def test_an_unchanged_value_is_not_drift(self, keystone: Path, mac: _Fakes):
        """The fingerprint leaves the value out, as the service's walk did."""
        handles = _read(keystone, mac)
        _retitle(mac, handles[_SHOWN], "Notes")
        _dispatch(TOOL_GET_STATE, app=_APP.name, screenshot=False)
        mac.ax.attrs[(handles[_SHOWN], "AXValue")] = mac.new_string("typed meanwhile")

        result = _dispatch(TOOL_CLICK, app=_APP.name, element_index=_shown_index("Notes"))

        assert not result.startswith(ERROR_PREFIX), result


class TestTheDriverRefusesWithTheFact:
    @pytest.mark.parametrize("verb", sorted(_VERBS))
    def test_a_changed_record(self, verb: str, fakes: _Fakes):
        handles = _stage(fakes)
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.title == "b5")
        _retitle(fakes, handles[_SHOWN], "Delete")
        fakes.ax.calls.clear()

        result = _VERBS[verb](macos_driver.MacOSBackend(), rec)

        fact = lookup_drift.fact_of(result)
        assert result.ok is False
        assert fact is not None and fact.index == rec.index
        assert fact.now is not None and fact.now.title == "Delete"
        assert _acted(fakes, handles) == []

    @pytest.mark.parametrize(
        ("title", "refused"),
        [("", True), (" ", True), ("X", True), ("b5", True), ("Notes", False)],
        ids=["icon button", "blank title", "a letter", "a letter and a number", "titled"],
    )
    def test_a_changed_description(self, title: str, refused: bool, fakes: _Fakes):
        """An icon button is known by its description alone: Play can be Pause by now."""
        handles = _stage(fakes)
        described = (handles[_SHOWN], "AXDescription")
        _retitle(fakes, handles[_SHOWN], title)
        fakes.ax.attrs[described] = fakes.new_string("Play")
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.value == "Play")
        fakes.ax.attrs[described] = fakes.new_string("Pause")
        fakes.ax.calls.clear()

        result = _VERBS["click"](macos_driver.MacOSBackend(), rec)

        assert result.ok is not refused
        assert bool(_acted(fakes, handles)) is not refused
        fact = lookup_drift.fact_of(result)
        assert (fact is not None) is refused
        if fact is not None and fact.now is not None:
            assert [render.describe_record(one) for one in (rec, fact.now)] == [
                'AXButton "Play"',
                'AXButton "Pause"',
            ]

    @pytest.mark.parametrize("title", ["", "X"])
    @pytest.mark.parametrize("says", ["", "Next"])
    @pytest.mark.parametrize(
        ("was", "now", "same"),
        [
            ("Preview", "Send", False),
            ("\u27a4", "Send", False),
            ("", "Send", False),
            ("Play", "Play", True),
            ("0:34", "0:35", True),
        ],
    )
    def test_a_changed_word_on_a_button(
        self, title: str, says: str, was: str, now: str, same: bool, fakes: _Fakes
    ):
        """With no word in its title it is known by what it shows, or else by its description. A
        clock on it runs on."""
        handles = _stage(fakes)
        _retitle(fakes, handles[_SHOWN], title)
        fakes.ax.attrs[(handles[_SHOWN], "AXDescription")] = fakes.new_string(says)
        fakes.ax.attrs[(handles[_SHOWN], "AXValue")] = fakes.new_string(was)
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.title == title and r.role == "AXButton")
        assert rec.value == (was if was.isalpha() else says or was)
        fakes.ax.attrs[(handles[_SHOWN], "AXValue")] = fakes.new_string(now)
        fakes.ax.calls.clear()

        result = _VERBS["click"](macos_driver.MacOSBackend(), rec)

        assert result.ok is same
        assert bool(_acted(fakes, handles)) is same

    @pytest.mark.parametrize("now", ["Oil", "Watercolour"])
    def test_an_item_of_a_pages_list(self, now: str, fakes: _Fakes):
        """Its words are its value, and the card names it by them."""
        handles = _stage(fakes)
        _retitle(fakes, handles[_SHOWN], "")
        fakes.ax.attrs[(handles[_SHOWN], "AXRole")] = fakes.new_string("AXMenuItem")
        words = (handles[_SHOWN], "AXValue")
        fakes.ax.attrs[words] = fakes.new_string("Watercolour")
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.value == "Watercolour")
        fakes.ax.attrs[words] = fakes.new_string(now)
        fakes.ax.calls.clear()

        result = _VERBS["click"](macos_driver.MacOSBackend(), rec)

        assert result.ok is (now == rec.value)
        assert bool(_acted(fakes, handles)) is result.ok
        assert (lookup_drift.fact_of(result) is None) is result.ok

    @pytest.mark.parametrize(
        ("description", "refused"), [("", True), ("Message", False)], ids=["gone", "the same"]
    )
    def test_a_field_that_shows_a_text_now(self, description: str, refused: bool, fakes: _Fakes):
        """What it holds is not compared; what names it is, although the text is shown now."""
        handles = _stage(fakes)
        described = (handles[_SHOWN], "AXDescription")
        _retitle(fakes, handles[_SHOWN], "")
        fakes.ax.attrs[(handles[_SHOWN], "AXRole")] = fakes.new_string("AXTextArea")
        fakes.ax.attrs[described] = fakes.new_string("Message")
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if "Message" in (r.title, r.value))
        fakes.ax.attrs[(handles[_SHOWN], "AXValue")] = fakes.new_string("filled in meanwhile")
        fakes.ax.attrs[described] = fakes.new_string(description)
        fakes.ax.calls.clear()

        result = _VERBS["click"](macos_driver.MacOSBackend(), rec)

        assert result.ok is not refused
        assert bool(_acted(fakes, handles)) is not refused

    def test_a_description_the_app_did_not_answer_for_is_no_drift(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ):
        handles = _stage(fakes)
        _retitle(fakes, handles[_SHOWN], "")
        fakes.ax.attrs[(handles[_SHOWN], "AXDescription")] = fakes.new_string("Play")
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.value == "Play")
        fakes.ax.calls.clear()
        read, answered = macos_ffi.ax_str, []

        def ax_str(*args: object) -> str:
            text = read(*args)
            answered.extend([text] if text == "Play" else [])
            return text if len(answered) < 2 else ""

        # The walk of the lookup reads it, and the check after it gets no answer.
        monkeypatch.setattr(macos_ffi, "ax_str", ax_str)
        monkeypatch.setattr(macos_ffi, "ax_read_timed_out", lambda: len(answered) > 1)

        result = _VERBS["click"](macos_driver.MacOSBackend(), rec)

        assert result.ok is False and lookup_drift.fact_of(result) is None
        assert stuck_windows.ERR_NOT_RESPONDING.format(app=_APP.bundle_id) in result.text
        assert _acted(fakes, handles) == []

    def test_an_index_past_the_window(self, fakes: _Fakes):
        handles = _stage(fakes)
        rec = ElementRec(index=999, role="AXButton", title="b5")

        result = _VERBS["click"](macos_driver.MacOSBackend(), rec)

        assert lookup_drift.fact_of(result) == lookup_drift.DriftFact(index=999, now=None)
        assert _acted(fakes, handles) == []


class TestAWindowTheLookupCannotRead:
    def test_an_app_with_no_accessibility_connection_refuses_as_a_snapshot_does(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ):
        """Not drift: the lookup learned nothing about the index."""
        handles = _stage(fakes)
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.title == "b5")
        monkeypatch.setattr(fakes.ax, "AXUIElementCreateApplication", _FakeFn(lambda pid: 0))
        fakes.ax.AXUIElementCreateApplication.argtypes = [ctypes.c_int32]

        result = _VERBS["click"](macos_driver.MacOSBackend(), rec)

        assert result.ok is False
        assert lookup_drift.fact_of(result) is None
        assert "could not open an accessibility connection" in result.text
        assert _acted(fakes, handles) == []

    def test_a_locked_screen_is_named_as_a_snapshot_names_it(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ):
        """The lookup shares the snapshot's no-window text, the lock's sentence included."""
        handles = _stage(fakes)
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.title == "b5")
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([])
        _name_no_window(fakes)
        monkeypatch.setattr(macos_ffi, "session_screen_locked", lambda: True)

        result = _VERBS["click"](macos_driver.MacOSBackend(), rec)

        assert result.ok is False
        assert lookup_drift.fact_of(result) is None
        assert session_macos.SCREEN_LOCKED_TEXT in result.text
        assert "Electron" not in result.text
        assert _acted(fakes, handles) == []

    @pytest.mark.parametrize("verb", sorted(_VERBS))
    def test_a_locked_screen_is_named_when_the_app_lists_only_itself(
        self, verb: str, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ):
        """What a locked Mac was measured to answer: the lock is named, not a restart."""
        handles = _stage(fakes)
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.title == "b5")
        itself = fakes.heap.new(_TID_ELEMENT, None, origin=_H_ELEMENT)
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([itself])
        _name_no_window(fakes)
        monkeypatch.setattr(macos_ffi, "session_screen_locked", lambda: True)

        result = _VERBS[verb](macos_driver.MacOSBackend(), rec)

        assert result.ok is False
        assert lookup_drift.fact_of(result) is None
        assert session_macos.SCREEN_LOCKED_TEXT in result.text
        assert "malformed" not in result.text
        assert _acted(fakes, handles) == []

    def test_an_app_that_stops_answering_refuses_as_not_responding(
        self, keystone: Path, mac: _Fakes, monkeypatch: pytest.MonkeyPatch
    ):
        """Not drift: the lookup stopped at a read the app did not answer.

        The window may be unchanged, so the snapshot is kept and no fresh read is
        shown; the model can send the same index again once the app answers.
        """
        handles = _read(keystone, mac)
        index = _shown_index("b5")
        clock = ManualClock(monotonic_start=500.0)
        clock.install(monkeypatch, macos_ffi_ax)
        _stall(mac, clock, handles[2], secs=macos_ffi.AX_MESSAGING_TIMEOUT_SECS)

        result = _dispatch(TOOL_CLICK, app=_APP.name, element_index=index)

        not_responding = stuck_windows.ERR_NOT_RESPONDING.format(app=_APP.bundle_id)
        assert result.startswith(ERROR_PREFIX + not_responding), result
        assert "changed since" not in result and "Current state:" not in result
        assert _acted(mac, handles) == []
        assert _shown_index("b5") == index

    def test_a_lookup_its_time_limit_ended_before_the_index_refuses_as_not_responding(
        self, keystone: Path, mac: _Fakes, monkeypatch: pytest.MonkeyPatch
    ):
        """Not drift: every read answered, but the walk's time limit ended it before b5.

        The walk says nothing about which element is at the index, so the refusal and
        the kept snapshot are the ones a read the app did not answer gets.
        """
        handles = _read(keystone, mac)
        index = _shown_index("b5")
        clock = ManualClock(monotonic_start=500.0)
        clock.install(monkeypatch, snapshot_macos)
        _slow(mac, clock, handles[2], secs=snapshot_macos.MAX_WALK_SECS)

        result = _dispatch(TOOL_CLICK, app=_APP.name, element_index=index)

        not_responding = stuck_windows.ERR_NOT_RESPONDING.format(app=_APP.bundle_id)
        assert result.startswith(ERROR_PREFIX + not_responding), result
        assert "changed since" not in result and "Current state:" not in result
        assert _acted(mac, handles) == []
        assert _shown_index("b5") == index


class TestThePolicyRunsFirst:
    def test_a_secure_field_that_drifted_gets_the_secure_refusal(self, keystone: Path, mac: _Fakes):
        """The input-target policy reads the cached record before the lookup runs."""
        handles = _read(keystone, mac, secure_at=_SHOWN)
        index = _shown_index("b5")
        _retitle(mac, handles[_SHOWN], "Delete")

        result = _dispatch(TOOL_TYPE_TEXT, app=_APP.name, element_index=index, text="x")

        assert "refusing to send input to a secure (password) field" in result
        assert "changed since" not in result
        assert _acted(mac, handles) == []


class TestTheServiceMapping:
    def test_a_drift_result_outside_the_scope_still_refuses(self):
        result = lookup_drift.refused(7, None)

        with pytest.raises(lookup_drift.Drifted) as raised:
            cu_service.ComputerUseService._act(result)

        assert isinstance(raised.value, ComputerUseError)
        assert "nothing was done" in str(raised.value)

    def test_another_refusal_passes_through_the_scope(self):
        svc = cu_service.ComputerUseService(backend=FakeComputerUseBackend())
        rec = ElementRec(index=3, role="AXButton", title="Save")

        with pytest.raises(ComputerUseError, match="the app said no") as raised:
            with svc.drift_refusal(_APP, rec, session_key=_SESSION):
                raise ComputerUseError("the app said no")

        assert not isinstance(raised.value, StaleIndex)

    def test_any_other_result_has_no_fact(self):
        assert lookup_drift.fact_of(DriverResult(ok=False, text="no")) is None
