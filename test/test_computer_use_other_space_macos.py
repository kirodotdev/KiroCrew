"""An app whose window is on another macOS Space is found, read and driven there.

A desktop is staged as three facts, the way macOS gives them: the windows on the screen,
every window of the session, and which ids are on a Space the person does not have on the
screen. Accessibility is staged through the fake frameworks of ``test_computer_use_ffi``,
so no native library is loaded.

What must never happen is pinned beside what must work: a window of the desktop the person
has now is not read, clicked or drawn on in place of the one that was named.
"""

from __future__ import annotations

import importlib
import random
import sys
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _req,
    _stage_element,
    all_windows_from,
    fakes_fixture,
)
from test_computer_use_ffi import _H_ELEMENT, _FakeFn, _Fakes
from test_computer_use_macos_window_key import _stage_windows, _walked
from test_desktop_agent_drawing import (  # noqa: F401 -- the fixtures are requested by name
    LINE,
    RING,
    editor,
    world,
)

from kiro_crew.computer_use import (
    apps_macos,
    backend,
    capture_macos,
    chromium_page_macos,
    enable_state,
    floors,
    macos_driver,
    macos_ffi,
    macos_skylight,
    overlay,
    point_refusals_macos,
    pointer_toolkit_macos,
    policy,
    render,
    served_call,
    snapshot_macos,
    structured,
    tools,
    tools_shape,
    types,
)
from kiro_crew.computer_use.desktop_agent import drawing
from kiro_crew.computer_use.types import (
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_GLOBAL,
    TOOL_CLICK,
    TOOL_DRAG,
    AppRef,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    ElementRec,
    LaunchIdentity,
    PolicyConfig,
)
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.synthetic_credentials import github_classic

# The ``fakes`` fixture replaces ctypes.CDLL and find_library, so the shared macOS handle
# caches are put back after each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_PID = 4242
_HERE, _THERE, _THERE_TOO = 10, 20, 21
_FRAME = (100.0, 200.0, 300.0, 300.0)
_POINT = (150.0, 250.0)


def _win(window_id: int, title: str = "Plan", *, pid: int = _PID, layer: int = 0, bounds=_FRAME):
    return macos_ffi.WindowInfo(
        window_id=window_id,
        pid=pid,
        owner_name="Slides" if pid == _PID else "Mail",
        title=title,
        layer=layer,
        bounds=bounds,
        alpha=1.0,
    )


@pytest.fixture
def desk(fakes: _Fakes, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """``shown``, ``hidden`` (off the screen), ``elsewhere``, the ids on another Space, and
    ``nowhere``, those on none.

    Over the fake frameworks: a list asks accessibility for the apps elsewhere."""
    staged = SimpleNamespace(shown=[], hidden=[], elsewhere=set(), nowhere=set())
    monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: True)
    monkeypatch.setattr(macos_ffi, "window_list", lambda titles=True: list(staged.shown))
    monkeypatch.setattr(
        macos_ffi, "all_windows", all_windows_from(lambda: [*staged.hidden, *staged.shown])
    )
    monkeypatch.setattr(
        macos_ffi,
        "window_identity",
        lambda wanted: next(
            (w for w in (*staged.hidden, *staged.shown) if w.window_id == wanted), None
        ),
    )
    monkeypatch.setattr(
        macos_skylight,
        "on_other_spaces",
        lambda ids: frozenset(ids) & staged.elsewhere,
        raising=False,
    )
    monkeypatch.setattr(
        macos_skylight,
        "on_current_space",
        lambda ids: frozenset(ids) - staged.elsewhere - staged.nowhere,
        raising=False,
    )
    monkeypatch.setattr(
        macos_skylight, "on_no_space", lambda ids: frozenset(ids) & staged.nowhere, raising=False
    )
    monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: apps_macos.AppIdentity())
    monkeypatch.setattr(pointer_toolkit_macos, "pointer_toolkit", lambda *_: None)
    return staged


@pytest.mark.parametrize("where", ["on the screen", "on another desktop"])
@pytest.mark.parametrize("front_title", ["Groceries", ""])
@pytest.mark.parametrize("length", [10, 5000])
def test_a_summon_names_no_app_with_a_sibling_whose_title_is_denied_or_too_long(
    fakes: _Fakes, desk, monkeypatch, front_title: str, length: int, where: str
) -> None:
    """One window with a denied title stands for its process. In one too long to read the
    denied phrase is seen by nobody, so the summon gives nothing: over the real window list."""
    from kiro_crew.computer_use import enable_state, service
    from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel

    def listed(windows: "dict[int, str]") -> "list[macos_ffi.WindowInfo]":
        entries = [
            fakes.new_dict(
                {
                    macos_ffi.CG_WINDOW_NUMBER: fakes.new_number(number),
                    macos_ffi.CG_WINDOW_OWNER_PID: fakes.new_number(_PID),
                    macos_ffi.CG_WINDOW_OWNER_NAME: fakes.new_string("Safari"),
                    macos_ffi.CG_WINDOW_NAME: fakes.new_string(title),
                    macos_ffi.CG_WINDOW_LAYER: fakes.new_number(0),
                }
            )
            for number, title in windows.items()
        ]
        found = [macos_ffi._window_info(entry) for entry in entries]
        return [replace(info, bounds=_FRAME, alpha=1.0) for info in found if info]

    here = {_HERE: front_title}
    sibling = {_THERE: "t" * length + " Kiro Crew"}
    if where == "on the screen":
        here |= sibling
    desk.elsewhere = {_THERE}
    monkeypatch.setattr(macos_ffi, "window_list", lambda titles=True: listed(here))
    monkeypatch.setattr(macos_ffi, "all_windows", all_windows_from(lambda: listed(here | sibling)))
    monkeypatch.setattr(enable_state, "is_enabled", lambda _s=None: True)
    svc = SimpleNamespace(
        session_refusal=lambda: None,
        list_apps=lambda: apps_macos.listing().apps,
        frontmost=lambda _app: True,
        anchor_verifier=lambda: None,
    )
    monkeypatch.setattr(service, "get_shared_service", lambda: svc)
    front = panel.read_front_app()
    if length > 4096:
        assert front is panel.REFUSED_FRONT
        assert panel.prompt_front(front).refused
    elif where == "on the screen":
        assert front is None
    else:
        assert front is not None and front.name == "Safari"  # that window alone is left out


def _no_space_is_known(monkeypatch: pytest.MonkeyPatch) -> None:
    """macOS answers none of the three questions about a window's Space."""
    for name in ("on_other_spaces", "on_current_space", "on_no_space"):
        monkeypatch.setattr(macos_skylight, name, lambda _ids: frozenset(), raising=False)


@pytest.fixture
def parked(desk: SimpleNamespace) -> SimpleNamespace:
    """The person has Mail on the screen, over the place of Slides' window elsewhere."""
    desk.shown = [_win(_HERE, "Inbox", pid=99)]
    desk.hidden = [_win(_THERE)]
    desk.elsewhere = {_THERE}
    return desk


def _elsewhere():
    """The module under test, imported when a test runs: the file is collected without it."""
    return importlib.import_module("kiro_crew.computer_use.other_space_macos")


def _asking(monkeypatch: pytest.MonkeyPatch, hung: "list[int]") -> "tuple[ManualClock, list[int]]":
    """The clock, and the pids that are asked for their windows, those in *hung* in vain."""
    clock, asked = ManualClock(), []
    clock.install(monkeypatch, apps_macos)

    class Asking:
        """A thread whose app answers at once, or not before the caller stops waiting."""

        def __init__(self, *, target, args, **_how) -> None:
            self.pid, self.ask = args[1], lambda: target(*args)

        def start(self) -> None:
            asked.append(self.pid)
            if self.pid not in hung:
                self.ask()

        def join(self, timeout: float) -> None:
            if self.pid in hung:
                clock.advance(timeout)

    monkeypatch.setattr(apps_macos, "threading", SimpleNamespace(Thread=Asking))
    monkeypatch.setattr(
        _elsewhere(), "handed_out", lambda pid, ids: tuple((one, "Plan") for one in ids)
    )
    return clock, asked


def _parked_app() -> AppRef:
    return AppRef(name="Slides", pid=_PID, window_id=_THERE, window_title="Plan", other_space=True)


def _posts(fakes: _Fakes) -> "list[tuple]":
    return fakes.calls_named(fakes.cg, "CGEventPostToPid") + fakes.calls_named(
        fakes.cg, "CGEventPost"
    )


class TestWhichWindows:
    def test_nothing_else_is_read_while_none_is_elsewhere(self, desk, monkeypatch):
        """Every act asks, and most people have all their windows here."""
        desk.shown, desk.hidden = [_win(_HERE)], [_win(_THERE)]
        monkeypatch.setattr(macos_ffi, "window_list", lambda **_how: pytest.fail("not needed"))
        assert _elsewhere().windows() == ()

    def test_they_come_in_the_order_of_the_list_without_the_helpers(self, desk):
        desk.shown = [_win(_HERE)]
        desk.hidden = [_win(23), _win(24, bounds=(0, 0, 9, 9)), _win(25, layer=3), _win(21)]
        desk.elsewhere = {21, 23, 24, 25}
        assert [info.window_id for info in _elsewhere().windows()] == [23, 21]

    def test_one_that_a_second_display_shows_is_not_elsewhere(self, desk):
        """Each display has a Space of its own, and macOS calls one of them the current one."""
        desk.shown, desk.hidden = [_win(_HERE), _win(11)], [_win(_THERE)]
        desk.elsewhere = {11, _THERE}
        assert [info.window_id for info in _elsewhere().windows()] == [_THERE]

    def test_off_the_screen_are_those_it_does_not_show_on_any_space_or_none(self, desk):
        desk.shown = [_win(_HERE), _win(11)]
        desk.hidden = [_win(23), _win(24, bounds=(0, 0, 9, 9)), _win(25, layer=3), _win(21)]
        desk.elsewhere = {21}
        off = _elsewhere().app_windows_off_screen()
        assert [info.window_id for info in off] == [23, 21]


class TestListing:
    def test_an_app_on_another_desktop_is_listed_after_those_on_the_screen(self, parked):
        apps = apps_macos.list_apps()
        assert [(a.name, a.window_id, a.other_space) for a in apps] == [
            ("Mail", _HERE, False),
            ("Slides", _THERE, True),
        ]
        text = tools_shape._render_apps(apps, session_key="", agent="", app="")
        assert "2 application(s) with open windows" in text
        assert f'"Plan"{render.OTHER_SPACE_MARK}' in text
        assert f'"Inbox"{render.OTHER_SPACE_MARK}' not in text

    def test_a_window_on_the_screen_stands_for_its_app_even_when_untitled(self, parked):
        parked.shown.append(_win(11, ""))
        app = next(a for a in apps_macos.list_apps() if a.pid == _PID)
        assert (app.window_id, app.other_space) == (11, False)

    @pytest.mark.parametrize(
        "window",
        [_win(_THERE, layer=25), _win(_THERE, bounds=(0, 0, 9, 9)), _win(_THERE, bounds=None)],
        ids=["menu-bar layer", "a dot", "no bounds"],
    )
    def test_a_helper_window_is_not_an_app_to_drive(self, parked, window):
        parked.hidden = [window]
        assert [a.name for a in apps_macos.list_apps()] == ["Mail"]

    def test_a_window_on_no_space_is_not_listed(self, parked):
        parked.elsewhere = set()
        assert [a.name for a in apps_macos.list_apps()] == ["Mail"]

    @pytest.mark.parametrize("other", ["here", "there", None])
    def test_a_denied_title_there_is_no_target_and_leaves_the_other_windows(self, parked, other):
        parked.hidden = [_win(_THERE_TOO, "Kiro Crew")]
        parked.elsewhere = {_THERE, _THERE_TOO}
        if other == "here":
            parked.shown.append(_win(11, "Notes"))
        elif other == "there":
            parked.hidden.append(_win(_THERE))
        found = [a for a in apps_macos.list_apps() if a.pid == _PID]
        assert [a.window_id for a in found] == {"here": [11], "there": [_THERE], None: []}[other]
        assert all(policy.check_app(a, PolicyConfig()) is None for a in found)

    def test_a_denied_title_on_the_screen_still_refuses_the_app(self, parked):
        parked.shown.append(_win(11, "Kiro Crew"))
        app = next(a for a in apps_macos.list_apps() if a.pid == _PID)
        assert policy.check_app(app, PolicyConfig()) is not None


@pytest.mark.parametrize("state", ["hidden", "minimized"])
class TestAnAppWithoutAWindowToSee:
    """Through the whole driver; ``test_computer_use_window_state_macos.py`` has the rest."""

    @pytest.fixture
    def there(self, fakes: _Fakes, parked, monkeypatch, state) -> None:
        parked.elsewhere = set()
        monkeypatch.setattr(macos_skylight, "on_current_space", frozenset, raising=False)
        (window,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        where = (_H_ELEMENT, "AXHidden") if state == "hidden" else (window, "AXMinimized")
        fakes.ax.attrs[where] = fakes.new_bool(True)

    def test_it_is_listed_with_its_state(self, there, state):
        apps = macos_driver.MacOSBackend().list_apps().apps
        assert [app.window_title for app in apps] == ["Inbox", "Plan"]
        assert f"({state}, not on the user's screen)" in render.render_apps(apps)

    def test_it_is_read_where_it_is(self, there, state):
        snap = snapshot_macos.build_snapshot(apps_macos.resolve_app("Slides"), _req())
        assert _walked(snap) == ["in Plan"]


class TestReading:
    @pytest.mark.parametrize("attribute", ["AXFocusedWindow", "AXMainWindow"])
    def test_a_window_the_app_does_not_list_is_read_by_attribute(
        self, fakes: _Fakes, parked, attribute
    ):
        shown, there = _stage_windows(fakes, [("Other", 11, True), ("Plan", _THERE, False)])
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([shown])
        fakes.ax.attrs[(_H_ELEMENT, attribute)] = there
        snap = snapshot_macos.build_snapshot(_parked_app(), _req())
        assert _walked(snap) == ["in Plan"]
        assert render.OTHER_SPACE_MARK in render.render_tree(snap, text_limit=200)

    def test_a_window_nobody_hands_out_is_refused_and_no_other_is_read(self, fakes: _Fakes, parked):
        _stage_windows(fakes, [("Plan", 0, True)])
        with pytest.raises(ComputerUseError, match="is open on another desktop"):
            snapshot_macos.build_snapshot(_parked_app(), _req())

    def test_of_several_windows_there_the_one_that_can_be_read_is_resolved(
        self, fakes: _Fakes, parked
    ):
        parked.hidden = [_win(_THERE_TOO, "Second"), _win(_THERE)]
        parked.elsewhere = {_THERE, _THERE_TOO}
        (there,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([])
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = there
        app = apps_macos.resolve_app("Slides")
        assert (app.window_id, app.window_title, app.other_space) == (_THERE, "Plan", True)
        running = macos_driver._running_app(LaunchIdentity("Slides"))
        assert running == app, "a second launch means the same one"
        assert [a for a in apps_macos.list_apps() if a.pid == _PID] == [app], "and so does a list"

    @pytest.mark.parametrize("main", [True, False], ids=["another is main", "no other"])
    def test_without_titles_in_the_window_list_accessibility_says_which_is_denied(
        self, fakes: _Fakes, parked, main
    ):
        """The list has no titles without the Screen Recording grant."""
        parked.hidden = [_win(_THERE_TOO, ""), _win(_THERE, "")]
        parked.elsewhere = {_THERE, _THERE_TOO}
        there, denied = _stage_windows(
            fakes, [("Plan", _THERE, main), ("Kiro Crew - Browser", _THERE_TOO, False)]
        )
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([])
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = denied
        if main:
            fakes.ax.attrs[(_H_ELEMENT, "AXMainWindow")] = there
        listed = [(a.window_id, a.window_title) for a in apps_macos.list_apps() if a.pid == _PID]
        if main:
            assert listed == [(_THERE, "Plan")]
            app = apps_macos.resolve_app("Slides")
            assert (app.window_id, app.window_title) == (_THERE, "Plan")
        else:
            assert listed == [], "neither the list nor the setup check gets it"
            with pytest.raises(ComputerUseError, match="each window it has there has a title"):
                apps_macos.resolve_app("Slides")

    @pytest.mark.parametrize("attribute", ["AXWindows", "AXFocusedWindow"])
    def test_a_window_that_came_to_show_a_denied_tab_is_not_read(
        self, fakes: _Fakes, parked, attribute
    ):
        """The id stays, so the target chosen before is no answer: a read after an action."""
        (there,) = _stage_windows(fakes, [("Kiro Crew - Browser", _THERE, True)])
        if attribute != "AXWindows":
            fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([])
            fakes.ax.attrs[(_H_ELEMENT, attribute)] = there
        for app in (_parked_app(), replace(_parked_app(), other_space=False)):
            with pytest.raises(ComputerUseError, match="now has a title") as refused:
                snapshot_macos.build_snapshot(app, _req())
            assert "Kiro Crew" not in str(refused.value)
            rec = ElementRec(index=0, role="AXButton", title="in Kiro Crew - Browser")
            with pytest.raises(ComputerUseError, match="now has a title"):
                with snapshot_macos.resolve_element(app, rec):
                    pytest.fail("an element of it was looked up")

    def test_a_tab_that_changed_during_the_walk_is_not_in_the_read(
        self, fakes: _Fakes, parked, monkeypatch
    ):
        (there,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        walk = snapshot_macos._walk

        def turns(window, *args, **kwargs):
            fakes.ax.attrs[(there, "AXTitle")] = fakes.new_string("Kiro Crew - Browser")
            return walk(window, *args, **kwargs)

        monkeypatch.setattr(snapshot_macos, "_walk", turns)
        with pytest.raises(ComputerUseError, match="now has a title"):
            snapshot_macos.build_snapshot(_parked_app(), _req())

    def test_a_walk_cut_by_a_timeout_does_not_pass_a_title_nobody_read(
        self, fakes: _Fakes, parked, monkeypatch
    ):
        """The title is read in a scope of its own, and a read that fails is no yes."""
        (there,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        walk = snapshot_macos._walk

        def stops(window, *args, **kwargs):
            walked = walk(window, *args, **kwargs)
            fakes.ax.attrs[(there, "AXTitle")] = macos_ffi.AX_ERR_API_DISABLED
            return walked

        monkeypatch.setattr(snapshot_macos, "_walk", stops)
        with pytest.raises(ComputerUseError, match="title of the 'Slides' window could not"):
            snapshot_macos.build_snapshot(_parked_app(), _req())

    @pytest.mark.parametrize("attribute", ["AXFocusedWindow", "AXMainWindow"])
    def test_such_a_window_has_a_timeout_before_its_first_read(
        self, fakes: _Fakes, parked, attribute
    ):
        (there,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([])
        fakes.ax.attrs[(_H_ELEMENT, attribute)] = there
        asked: list[str] = []
        get_window = fakes.ax._AXUIElementGetWindow
        bound = macos_ffi.ax_bound

        def binds(element):
            asked.append("bound" if fakes.ax._id(element) == there else "")
            return bound(element)

        def reads(element, out):
            asked.append("read" if fakes.ax._id(element) == there else "")
            return get_window(element, out)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(macos_ffi, "ax_bound", binds)
            patch.setattr(fakes.ax, "_AXUIElementGetWindow", _FakeFn(reads))
            _elsewhere().handed_out(_PID, [_THERE])
            assert [a for a in asked if a][:2] == ["bound", "read"]
            asked.clear()
            _elsewhere().has_keys(_parked_app())
            assert [a for a in asked if a][:1] == ["bound"] or attribute == "AXMainWindow"

    def test_apps_that_hang_share_one_budget_and_are_said_to_be_left_out(self, monkeypatch, parked):
        """Each alone would take its own time, one after the other."""
        hung = [5001, 5002, 5003]
        parked.hidden += [_win(100 + pid, "Busy", pid=pid) for pid in hung]
        parked.elsewhere |= {100 + pid for pid in hung}
        clock, asked = _asking(monkeypatch, hung)
        started = clock.monotonic()
        listed = macos_driver.MacOSBackend().list_apps()
        assert clock.monotonic() - started == apps_macos.ASK_SECS, "once for all of them"
        assert [a.pid for a in listed.apps] == [99, _PID]
        assert sorted(asked) == [_PID, *hung]
        assert "3 application(s) on another desktop did not answer in time" in listed.text
        parked.shown = []
        with pytest.raises(ComputerUseError, match="'Mail' is open .* did not answer in time"):
            apps_macos.resolve_app("Mail")

    @pytest.mark.parametrize(
        ("query", "pid", "asks"),
        [
            ("Inbox", 99, []),
            ("inb", 99, []),
            ("Slides", _PID, [_PID]),
            ("Twin", 5003, [5002, 5003]),
        ],
        ids=["on the screen", "a part of its name", "elsewhere", "one of two hangs"],
    )
    def test_an_app_that_hangs_delays_only_a_call_that_names_it(
        self, monkeypatch, parked, query, pid, asks
    ):
        names = {99: "Inbox", _PID: "Slides", 5001: "Busy", 5002: "Twin", 5003: "Twin"}
        parked.shown = [replace(_win(_HERE, "Mail", pid=99), owner_name="Inbox")]
        parked.hidden = [
            replace(_win(100 + one, "Plan", pid=one), owner_name=name)
            for one, name in names.items()
            if one != 99
        ]
        parked.elsewhere = {w.window_id for w in parked.hidden}
        clock, asked = _asking(monkeypatch, [5001, 5002])
        started = clock.monotonic()
        assert apps_macos.resolve_app(query).pid == pid
        assert asked == asks
        waited = clock.monotonic() - started
        assert waited == (apps_macos.ASK_SECS if 5002 in asks else 0.0)

    @pytest.mark.parametrize("why", ["silent", "refused by the list", "refused by accessibility"])
    def test_an_app_that_cannot_be_used_is_not_replaced_by_one_with_a_longer_name(
        self, monkeypatch, parked, why
    ):
        names = {5001: "Notes", 5002: "Goodnotes"}
        title = "Kiro Crew" if why == "refused by the list" else "Plan"
        parked.shown = []
        parked.hidden = [
            replace(_win(100 + p, title if n == "Notes" else "Plan", pid=p), owner_name=n)
            for p, n in names.items()
        ]
        parked.elsewhere = {100 + pid for pid in names}
        said = None if why == "silent" else ((5101, "Kiro Crew - Browser"),)
        answers = {5001: said, 5002: ((5102, "Plan"),)}
        monkeypatch.setattr(
            apps_macos, "_answers", lambda apps, _listed: {a.pid: answers[a.pid] for a in apps}
        )
        for query in ("Notes", "notes"):
            with pytest.raises(ComputerUseError, match="^'Notes' is open on another desktop") as no:
                apps_macos.resolve_app(query)
            assert ("did not answer in time" in str(no.value)) is (why == "silent")
            assert "Kiro Crew" not in str(no.value)
        assert apps_macos.resolve_app("goodnotes").pid == 5002
        assert [a.pid for a in apps_macos.list_apps()] == [5002]

    def test_the_indicator_of_a_shared_window_does_not_stand_for_its_app(self, monkeypatch, parked):
        parked.shown.append(_win(11, ""))
        monkeypatch.setattr(apps_macos, "sharing_indicator_ids", lambda _w: frozenset({11}))
        app = next(a for a in apps_macos.list_apps() if a.pid == _PID)
        assert (app.window_id, app.other_space) == (_THERE, True)

    def test_an_app_on_the_screen_comes_first_whatever_the_window_order(self, monkeypatch, parked):
        """The indicator of a shared window stands before the others and shows no document."""
        shared, visible = _win(11, "", pid=5001), _win(12, "Notes", pid=5002)
        parked.shown = [shared, visible]
        parked.hidden = [_win(21, "Plan", pid=5001)]
        parked.elsewhere = {21}
        monkeypatch.setattr(apps_macos, "sharing_indicator_ids", lambda _w: frozenset({11}))
        assert [(a.pid, a.other_space) for a in apps_macos.list_apps()] == [
            (5002, False),
            (5001, True),
        ]
        assert apps_macos.resolve_app("mail").pid == 5002

    @pytest.mark.parametrize(
        ("listed", "now", "shown"),
        [
            ("Plan", "Plan - Slides", "Plan - Slides"),
            ("Report\u20262025", "Report of 2026", "Report of 2026"),
            ("", "Plan", "Plan"),
            ("Plan", "", "Plan"),
            ("Report\u20262025", "", ""),
        ],
    )
    def test_the_list_names_the_document_the_app_shows_now(
        self, fakes: _Fakes, parked, listed, now, shown
    ):
        parked.hidden = [_win(_THERE, listed)]
        _stage_windows(fakes, [(now, _THERE, True)])
        app = next(a for a in apps_macos.list_apps() if a.pid == _PID)
        assert app.window_title == shown

    def test_the_first_allowed_window_is_answered_without_another_read(
        self, fakes: _Fakes, parked, monkeypatch
    ):
        """A later read can wait, and the title be another one by then."""
        denied, there = _stage_windows(
            fakes, [("Kiro Crew", _THERE_TOO, True), ("Plan", _THERE, False)]
        )
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = denied
        fakes.ax.attrs[(_H_ELEMENT, "AXMainWindow")] = there
        read, asked = macos_ffi.ax_owned_attr, []

        def notes(element, name):
            asked.append(name)
            return read(element, name)

        monkeypatch.setattr(macos_ffi, "ax_owned_attr", notes)
        both = [_THERE, _THERE_TOO]
        assert _elsewhere().handed_out(_PID, both) == ((_THERE, "Plan"),)
        one = ["AXRole", "AXTitle"]
        assert asked == ["AXFocusedWindow", *one, "AXMainWindow", *one]
        asked.clear()
        assert _elsewhere().handed_out(_PID, [_THERE_TOO]) == ((_THERE_TOO, "Kiro Crew"),)
        assert asked == ["AXFocusedWindow", *one]

    def test_an_app_is_asked_in_the_context_of_the_call(self, monkeypatch, parked):
        """The click on Run check may make macOS show its one question. The context says so."""
        seen: list[object] = []

        def handed_out(pid, ids):
            seen.append(importlib.import_module(ax).__dict__["_SETUP_CLICK"].get())
            return tuple((one, "Plan") for one in ids)

        ax = "kiro_crew.computer_use.macos_ffi_ax"
        monkeypatch.setattr(_elsewhere(), "handed_out", handed_out)
        with macos_ffi.ax_setup_click():
            apps_macos.list_apps()
        apps_macos.list_apps()
        assert seen == [True, False]

    @pytest.mark.parametrize("handed", [True, False])
    def test_an_app_that_stops_answering_gives_what_it_had_or_no_answer(
        self, fakes: _Fakes, parked, monkeypatch, handed
    ):
        (there,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        if handed:
            fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = there
        scope = SimpleNamespace(timed_out=True)
        monkeypatch.setattr(macos_ffi, "ax_read_scope", lambda: nullcontext(scope))
        monkeypatch.setattr(macos_ffi, "ax_retained_elements", lambda *_a, **_kw: [])
        assert _elsewhere().handed_out(_PID, [_THERE]) == (((_THERE, "Plan"),) if handed else None)

    def test_nothing_is_asked_of_an_app_the_policy_refuses(self, monkeypatch, parked):
        monkeypatch.setattr(
            enable_state,
            "load_policy_config",
            lambda _state=None: PolicyConfig(extra_denied_apps=("slides",)),
        )
        monkeypatch.setattr(macos_ffi, "ax_application", lambda pid: pytest.fail("it was asked"))
        assert apps_macos.resolve_app("Slides").window_id == _THERE

    def test_a_window_that_became_denied_since_it_was_listed_is_not_used(
        self, fakes: _Fakes, parked
    ):
        parked.hidden = [_win(_THERE, "Kiro Crew")]
        with pytest.raises(ComputerUseError, match="each window it has there has a title"):
            apps_macos.resolve_app("Slides")

    @pytest.mark.parametrize("full", ["Plan Payroll 2026 of the team", "Plan of the team", None])
    def test_a_title_the_window_list_shortened_is_judged_whole(
        self, fakes: _Fakes, parked, monkeypatch, full
    ):
        """It leaves out the middle of a long title, and with it a term the operator blocks."""
        monkeypatch.setattr(
            enable_state,
            "load_policy_config",
            lambda _state=None: PolicyConfig(extra_denied_apps=("payroll",)),
        )
        parked.hidden = [_win(_THERE, "Plan\u2026of the team")]
        if full:
            _stage_windows(fakes, [(full, _THERE, True)])
        listed = [a.window_title for a in apps_macos.list_apps() if a.pid == _PID]
        assert listed == {None: [""], "Plan of the team": ["Plan of the team"]}.get(full, [])

    def test_an_app_that_did_not_answer_keeps_its_error(self, fakes: _Fakes, parked):
        """A cold Electron app and a missing grant have their own ways out."""
        refused = macos_ffi.AX_ERR_API_DISABLED
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = refused
        with macos_ffi.ax_application(_PID) as app_elem:
            _window, err = snapshot_macos._frontmost_window(
                app_elem, window_id=_THERE, window_title="Plan"
            )
        assert err == refused

    @pytest.mark.parametrize("denied", [True, False])
    def test_the_selection_of_a_refused_window_is_not_in_a_read(
        self, fakes: _Fakes, parked, denied
    ):
        title = "Kiro Crew" if denied else "Notes"
        there, other = _stage_windows(fakes, [("Plan", _THERE, True), (title, _THERE_TOO, False)])
        field = _stage_element(fakes, {"role": "AXTextArea"})
        fakes.ax.attrs[(field, "AXSelectedText")] = fakes.new_string("chosen words")
        fakes.ax.attrs[(field, "AXValue")] = fakes.new_string("The chosen words.")
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedUIElement")] = field
        fakes.ax.attrs[(field, "AXWindow")] = other
        # The focus moved to the named window while that was walked.
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = there
        snap = snapshot_macos.build_snapshot(_parked_app(), _req())
        assert snap.selected_text == ("" if denied else "chosen words")

    @pytest.mark.parametrize("owner", [None, "untitled", "the target, untitled"])
    def test_a_selection_needs_a_window_it_is_known_to_be_in(self, fakes: _Fakes, parked, owner):
        there, other = _stage_windows(fakes, [("", _THERE, True), ("", _THERE_TOO, False)])
        field = _stage_element(fakes, {"role": "AXTextArea"})
        fakes.ax.attrs[(field, "AXSelectedText")] = fakes.new_string("chosen words")
        fakes.ax.attrs[(field, "AXValue")] = fakes.new_string("The chosen words.")
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedUIElement")] = field
        if owner:
            fakes.ax.attrs[(field, "AXWindow")] = other if owner == "untitled" else there
        snap = snapshot_macos.build_snapshot(_parked_app(), _req())
        known = owner == "the target, untitled"
        assert snap.selected_text == ("chosen words" if known else "")

    def test_a_window_that_lost_the_focus_there_is_not_called_closed(self, fakes: _Fakes, parked):
        (second,) = _stage_windows(fakes, [("Second", _THERE_TOO, True)])
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([])
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = second
        assert snapshot_macos.app_windows(_parked_app()) is None

    def test_a_window_still_open_there_does_not_read_as_closed(self, fakes: _Fakes, parked):
        (there,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([])
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = there
        found = snapshot_macos.app_windows(_parked_app())
        assert found is not None
        assert [w.window_id for w in found] == [_THERE]


class TestAWebPage:
    def test_a_read_says_that_the_picture_and_the_text_are_late(self, fakes: _Fakes, parked):
        (window,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        web = _stage_element(fakes, {"role": "AXWebArea"})
        fakes.ax.attrs[(window, "AXChildren")] = fakes.new_array([web])
        for depth in (5, 0):  # with the page root in the tree, and with no room for it
            snap = snapshot_macos.build_snapshot(_parked_app(), _req(max_depth=depth))
            assert render.PAGE_ELSEWHERE_NOTE in render.render_tree(snap, text_limit=200)
        parked.shown = [_win(_THERE)]
        here = snapshot_macos.build_snapshot(replace(_parked_app(), other_space=False), _req())
        assert render.PAGE_ELSEWHERE_NOTE not in render.render_tree(here, text_limit=200)

    @pytest.mark.parametrize(
        "bundle_id",
        ["", "com.google.Chrome", "com.microsoft.edgemac"],
        ids=["page root", "Chrome", "Edge"],
    )
    @pytest.mark.parametrize("place", ["here", "elsewhere", "unread", "empty"])
    def test_its_old_picture_is_not_taken(
        self, fakes: _Fakes, parked, monkeypatch, bundle_id, place
    ):
        """It can show a password form that the page, and so the tree, holds no more."""
        monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: "/A.app/Contents/MacOS/A")
        monkeypatch.setattr(chromium_page_macos, "needs_web_content", lambda *_: False)
        (window,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        if not bundle_id:
            web = _stage_element(fakes, {"role": "AXWebArea"})
            fakes.ax.attrs[(window, "AXChildren")] = fakes.new_array([web])
        shown = {"here": [_win(_THERE)], "elsewhere": parked.shown, "empty": []}

        def window_list(titles=True):
            if place == "unread":
                raise OSError("no window server")
            return shown[place]

        monkeypatch.setattr(macos_ffi, "window_list", window_list)
        taken: list[int] = []

        def capture(window_id, **_kw):
            taken.append(window_id)
            return b"\xff\xd8\xffjpeg", 10, 10

        monkeypatch.setattr(macos_ffi, "capture_window_jpeg", capture)
        monkeypatch.setattr(
            capture_macos.capture_identity,
            "capture_unchanged",
            lambda _identity, encode, *, pid: encode(),
        )
        # The desktop is read at the walk: *app* was resolved while it was the other way.
        app = replace(_parked_app(), bundle_id=bundle_id, other_space=place == "here")
        snap = capture_macos.capture_window_frame(
            snapshot_macos.build_snapshot(app, _req()), max_px=800, quality=60
        )
        seen = place == "here"
        assert (taken, bool(snap.image_jpeg)) == (([_THERE], True) if seen else ([], False))
        assert bool(floors.live_hold_reason(snap)) is not seen
        text = render.render_tree(snap, text_limit=200)
        said = [state for state, note in types.PAGE_UNSEEN_NOTES.items() if note in text]
        unknown = types.PAGE_PLACE_UNKNOWN
        want = {"here": [], "elsewhere": [types.PAGE_OFF_SCREEN]}
        assert said == want.get(place, [unknown])

    @pytest.mark.parametrize("when", ["before the capture", "during it"])
    def test_a_desktop_that_changes_around_the_capture_leaves_no_picture(
        self, fakes: _Fakes, parked, monkeypatch, when
    ):
        (window,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        web = _stage_element(fakes, {"role": "AXWebArea"})
        fakes.ax.attrs[(window, "AXChildren")] = fakes.new_array([web])
        parked.shown = [_win(_THERE)]
        snap = snapshot_macos.build_snapshot(replace(_parked_app(), other_space=False), _req())
        assert floors.screenshot_permitted(snap)
        away = [_win(_HERE, "Inbox", pid=99)]
        if when == "before the capture":
            parked.shown = away

        def encode(_identity, _encode, *, pid):
            parked.shown = away
            return b"\xff\xd8\xffjpeg", 10, 10, ""

        monkeypatch.setattr(capture_macos.capture_identity, "capture_unchanged", encode)
        shot = capture_macos.capture_window_frame(snap, max_px=800, quality=60)
        text = render.render_tree(shot, text_limit=200)
        assert shot.image_jpeg == b""
        assert types.PAGE_UNSEEN_NOTES[types.PAGE_OFF_SCREEN] in text

    def test_a_page_that_was_off_the_screen_during_the_walk_gets_no_picture_later(
        self, fakes: _Fakes, parked, monkeypatch
    ):
        """The tree is of the time before it was drawn again, and can lack a password field."""
        (window,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        web = _stage_element(fakes, {"role": "AXWebArea"})
        fakes.ax.attrs[(window, "AXChildren")] = fakes.new_array([web])
        snap = snapshot_macos.build_snapshot(_parked_app(), _req())
        parked.shown = [_win(_THERE)]
        monkeypatch.setattr(
            capture_macos.capture_identity, "capture_unchanged", lambda *_a, **_k: pytest.fail("no")
        )
        shot = capture_macos.capture_window_frame(snap, max_px=800, quality=60)
        assert (shot.image_jpeg, shot.page_unseen) == (b"", types.PAGE_OFF_SCREEN)

    @pytest.mark.parametrize("before", [[], ["away"]], ids=["not known", "off the screen"])
    def test_a_page_that_came_on_the_screen_during_the_walk_gets_no_picture(
        self, fakes: _Fakes, parked, monkeypatch, before
    ):
        """It can draw a password field then, which the part that was read before lacks."""
        (window,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        web = _stage_element(fakes, {"role": "AXWebArea"})
        fakes.ax.attrs[(window, "AXChildren")] = fakes.new_array([web])
        parked.shown = [_win(_HERE, "Inbox", pid=99)] if before else []
        walk = snapshot_macos._walk

        def walks(*args, **kwargs):
            parked.shown = [_win(_THERE)]
            return walk(*args, **kwargs)

        monkeypatch.setattr(snapshot_macos, "_walk", walks)
        snap = snapshot_macos.build_snapshot(_parked_app(), _req())
        assert snap.page_unseen == (types.PAGE_OFF_SCREEN if before else types.PAGE_PLACE_UNKNOWN)
        assert snap.app.other_space is False, "the header says where it is now"
        assert floors.screenshot_permitted(snap) is False

    @pytest.mark.parametrize("when", ["before the capture", "during it"])
    @pytest.mark.parametrize("title", ["Kiro Crew", None], ids=["refused", "not read"])
    @pytest.mark.parametrize("on_screen", [True, False])
    def test_a_window_that_shows_another_document_gets_no_picture(
        self, fakes: _Fakes, parked, monkeypatch, when, title, on_screen
    ):
        """A native one too: its id, its owner and its place are as they were."""
        monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: "/A.app/Contents/MacOS/A")
        (window,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        parked.shown = [_win(_THERE)] if on_screen else parked.shown
        snap = snapshot_macos.build_snapshot(_parked_app(), _req())
        assert floors.screenshot_permitted(snap)

        def turns() -> None:
            now = fakes.new_string(title) if title else macos_ffi.AX_ERR_API_DISABLED
            fakes.ax.attrs[(window, "AXTitle")] = now

        def encode(_identity, _encode, *, pid):
            assert when == "during it", "nothing is captured"
            turns()
            return b"\xff\xd8\xffjpeg", 10, 10, ""

        monkeypatch.setattr(capture_macos.capture_identity, "capture_unchanged", encode)
        if when == "before the capture":
            turns()
        shot = capture_macos.capture_window_frame(snap, max_px=800, quality=60)
        assert (shot.image_jpeg, shot.image_omitted) == (b"", types.OMITTED_TITLE)
        assert types.TITLE_NOTE in render.render_tree(shot, text_limit=200)
        assert floors.live_hold_reason(shot)

    @pytest.mark.parametrize("page", [True, False])
    @pytest.mark.parametrize("shown", [True, False])
    def test_the_header_says_where_the_window_is_at_the_walk(
        self, fakes: _Fakes, parked, monkeypatch, page, shown
    ):
        """The person changed the desktop after the app was resolved."""
        monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: "/A.app/Contents/MacOS/A")
        (window,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        if page:
            web = _stage_element(fakes, {"role": "AXWebArea"})
            fakes.ax.attrs[(window, "AXChildren")] = fakes.new_array([web])
        parked.shown = [_win(_THERE)] if shown else parked.shown
        app = replace(_parked_app(), other_space=shown)
        text = render.render_tree(snapshot_macos.build_snapshot(app, _req()), text_limit=200)
        assert (render.OTHER_SPACE_MARK in text) is not shown
        assert "another desktop" not in text, "it can be minimized as well"

    def test_a_native_window_there_keeps_its_picture(self, fakes: _Fakes, parked, monkeypatch):
        monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: "/A.app/Contents/MacOS/A")
        _stage_windows(fakes, [("Plan", _THERE, True)])
        snap = snapshot_macos.build_snapshot(_parked_app(), _req())
        assert floors.screenshot_permitted(snap) is True


class TestKeys:
    """Keys go to the process, whose focused window can be one that may not be driven."""

    @pytest.fixture
    def dashboard(self, fakes: _Fakes, parked) -> SimpleNamespace:
        parked.hidden = [_win(_THERE), _win(_THERE_TOO, "Kiro Crew")]
        parked.elsewhere = {_THERE, _THERE_TOO}
        there, denied = _stage_windows(
            fakes, [("Plan", _THERE, False), ("Kiro Crew - Browser", _THERE_TOO, True)]
        )
        return SimpleNamespace(there=there, denied=denied)

    @pytest.mark.parametrize(
        ("answer", "goes"),
        [
            ("the window", True),
            ("another window", False),
            ("a sheet on the window", True),
            ("a sheet on another window", False),
            ("a sheet whose own title is blocked", False),
            ("a sheet whose own title is not read", False),
            ("nothing, and the window is the main one", False),
            ("the window, whose title is not read", False),
            ("the window, without a title", True),
            ("the window, without a title beside a denied one", False),
            ("the window, with a title the operator blocks", False),
        ],
    )
    def test_keys_go_only_to_a_window_that_is_known_and_may_be_driven(
        self, fakes: _Fakes, dashboard, parked, monkeypatch, answer, goes
    ):
        there, focused = dashboard.there, dashboard.there
        if "sheet" in answer or "another" in answer:
            focused = fakes.new_element() if "sheet" in answer else dashboard.denied
            if "sheet" in answer:
                parent = dashboard.denied if "another" in answer else there
                fakes.ax.attrs[(focused, "AXRole")] = fakes.new_string("AXSheet")
                fakes.ax.attrs[(focused, "AXParent")] = parent
                if "own" in answer:
                    title = fakes.new_string("Kiro Crew")
                    unread = macos_ffi.AX_ERR_API_DISABLED
                    fakes.ax.attrs[(focused, "AXTitle")] = title if "blocked" in answer else unread
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = focused
        if answer.startswith("nothing"):
            fakes.ax.attrs.pop((_H_ELEMENT, "AXFocusedWindow"))
            fakes.ax.attrs[(_H_ELEMENT, "AXMainWindow")] = there
        elif "whose title is not read" in answer:
            fakes.ax.attrs[(there, "AXTitle")] = macos_ffi.AX_ERR_API_DISABLED
        elif "without" in answer:
            fakes.ax.attrs.pop((there, "AXTitle"))
            if "beside" not in answer:
                parked.hidden = [_win(_THERE, "")]
                fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([there])
        elif "blocks" in answer:
            cfg = PolicyConfig(extra_denied_apps=("plan",))
            monkeypatch.setattr(enable_state, "load_policy_config", lambda _state=None: cfg)
        assert _elsewhere().has_keys(_parked_app()) is goes
        driver = macos_driver.MacOSBackend()
        typed = driver.type_text(_parked_app(), None, "Beans")
        pressed = driver.press_key(_parked_app(), None, "return")
        assert (typed.ok, pressed.ok, bool(_posts(fakes))) == (goes, goes, goes)
        assert ("it is not confirmed that the keys" in typed.text) is not goes

    @pytest.mark.parametrize(
        ("document", "own", "shown"),
        [
            ("Plan", "", "Plan"),
            ("Plan", "Export", "Plan"),
            ("Plan", "Kiro Crew", None),
            ("Kiro Crew", "", None),
            ("Kiro Crew", "Export", None),
            (None, "", None),
            ("", "Export", "Export"),
        ],
    )
    def test_a_sheet_counts_with_the_title_of_the_window_it_is_on(
        self, fakes: _Fakes, parked, document, own, shown
    ):
        """Accessibility names the sheet as the app's window, by an id of its own."""
        parked.hidden = [_win(_THERE, document or ""), _win(_THERE_TOO, own)]
        parked.elsewhere = {_THERE, _THERE_TOO}
        there, sheet = _stage_windows(
            fakes, [(document or "", _THERE, True), (own, _THERE_TOO, False)]
        )
        if document is None:
            fakes.ax.attrs[(there, "AXTitle")] = macos_ffi.AX_ERR_API_DISABLED
        fakes.ax.attrs[(sheet, "AXRole")] = fakes.new_string("AXSheet")
        fakes.ax.attrs[(sheet, "AXParent")] = there
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([there])
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = sheet
        called = replace(_parked_app(), window_id=_THERE_TOO, window_title="")
        may = shown is not None
        assert (_elsewhere().target_may_be_driven(_THERE_TOO, _PID) is True) is may
        assert _elsewhere().has_keys(called) is may
        typed = macos_driver.MacOSBackend().type_text(called, None, "Beans")
        assert (typed.ok, bool(_posts(fakes))) == (may, may)
        if own != "Kiro Crew":  # the document itself may be used then
            listed = [a.window_title for a in apps_macos.list_apps() if a.pid == _PID]
            assert listed == ([shown] if may else [])
        if not may:
            with pytest.raises(ComputerUseError):
                snapshot_macos.build_snapshot(called, _req())

    @pytest.mark.parametrize("denied", [True, False])
    def test_a_part_that_nobody_hands_out_is_not_listed_beside_a_denied_window(
        self, fakes: _Fakes, parked, denied
    ):
        """A popover is a window of its own, and accessibility names the one below it."""
        title = "Kiro Crew" if denied else ""
        parked.hidden = [_win(_THERE_TOO, ""), _win(_THERE, title)]
        parked.elsewhere = {_THERE, _THERE_TOO}
        (document,) = _stage_windows(fakes, [(title, 77, True)])
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = document
        assert [a.pid for a in apps_macos.list_apps() if a.pid == _PID] == (
            [] if denied else [_PID]
        )
        if denied:
            with pytest.raises(ComputerUseError, match="each window it has there"):
                apps_macos.resolve_app("Slides")

    @pytest.mark.parametrize("space", ["here", "there"])
    @pytest.mark.parametrize(
        ("beside", "said_by", "may"),
        [
            ("Notes", "the window list", True),
            ("Kiro Crew", "the window list", False),
            ("Kiro Crew", "accessibility", False),
            (None, "accessibility", False),
        ],
    )
    def test_an_alert_counts_as_part_of_a_denied_window_of_its_app(
        self, fakes: _Fakes, parked, space, beside, said_by, may
    ):
        """It has no title, belongs to the app, and does not say which document asks."""
        listed = beside if said_by == "the window list" else ""
        windows = [_win(_THERE_TOO, ""), _win(_THERE, listed or "")]
        if space == "here":
            parked.shown, parked.hidden, parked.elsewhere = windows, [], set()
        else:
            parked.hidden, parked.elsewhere = windows, {_THERE, _THERE_TOO}
        alert, document = _stage_windows(
            fakes, [("", _THERE_TOO, False), (beside or "", _THERE, True)]
        )
        if beside is None:
            fakes.ax.attrs[(document, "AXTitle")] = macos_ffi.AX_ERR_API_DISABLED
        named = [document] if said_by == "accessibility" else []
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = alert
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([alert, *named])
        called = replace(
            _parked_app(), window_id=_THERE_TOO, window_title="", other_space=space == "there"
        )
        assert (_elsewhere().target_may_be_driven(_THERE_TOO, _PID) is True) is may
        typed = macos_driver.MacOSBackend().type_text(called, None, "Beans")
        assert (typed.ok, bool(_posts(fakes))) == (may, may)
        if not may:
            with pytest.raises(ComputerUseError):
                snapshot_macos.build_snapshot(called, _req())

    @pytest.mark.parametrize(
        ("others", "may"),
        [
            ("none", True),
            ("listed without a title", False),
            ("listed without a title, with the grant", True),
            ("listed with a shortened title", False),
            ("a list that failed", False),
            ("a list that is longer than is read", False),
            ("no pid", False),
        ],
    )
    def test_an_alert_is_refused_when_the_other_windows_are_not_all_known(
        self, fakes: _Fakes, parked, monkeypatch, others, may
    ):
        """Without the Screen Recording grant the window list has no titles."""
        (alert,) = _stage_windows(fakes, [("", _THERE_TOO, True)])
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = alert
        listed = {"without": "", "shortened": "Plan\u2026team"}
        title = next((text for word, text in listed.items() if word in others), None)
        parked.shown = [_win(_HERE, "Inbox", pid=99)]
        parked.hidden = [_win(_THERE_TOO, ""), *([] if title is None else [_win(_THERE, title)])]
        parked.elsewhere = {_THERE, _THERE_TOO}
        granted = "with the grant" in others
        monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: granted)
        if "failed" in others:
            fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = macos_ffi.AX_ERR_API_DISABLED
        elif "longer" in others:
            many = [alert, *(fakes.new_element() for _ in range(_elsewhere().MAX_AX_WINDOWS))]
            fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array(many)
        elif others == "no pid":
            fakes.hit.other_pid = 0
        assert _elsewhere().may_drive(alert) is (True if may else None)

    @pytest.mark.parametrize(("beside", "may"), [("Notes", True), ("Kiro Crew", False)])
    def test_a_window_that_is_hidden_or_minimized_counts_too(
        self, fakes: _Fakes, parked, beside, may
    ):
        """It is on this desktop and not on the screen, and only the window list names it."""
        (alert,) = _stage_windows(fakes, [("", _THERE_TOO, True)])
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = alert
        parked.shown, parked.elsewhere = [_win(_HERE, "Inbox", pid=99)], set()
        parked.hidden = [_win(_THERE_TOO, ""), _win(_THERE, beside)]
        assert _elsewhere().may_drive(alert) is may

    def test_a_helper_on_no_desktop_does_not_make_an_alert_unreadable(
        self, fakes: _Fakes, parked, monkeypatch
    ):
        """Without the Screen Recording grant its title is not known, and most apps keep one."""
        (alert,) = _stage_windows(fakes, [("", _THERE_TOO, True)])
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = alert
        parked.shown = [_win(_THERE_TOO, "")]
        parked.hidden, parked.elsewhere, parked.nowhere = [_win(_THERE, "")], set(), {_THERE}
        monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: False)
        assert _elsewhere().may_drive(alert) is True

    def test_it_does_while_no_space_is_known(self, fakes: _Fakes, parked, monkeypatch):
        """Then the window can be one that the person has open, with a title nobody read."""
        (alert,) = _stage_windows(fakes, [("", _THERE_TOO, True)])
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = alert
        parked.shown, parked.hidden = [_win(_THERE_TOO, "")], [_win(_THERE, "")]
        monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: False)
        _no_space_is_known(monkeypatch)
        assert _elsewhere().may_drive(alert) is None

    @pytest.mark.parametrize("space", ["here", "there", "hidden", "not known"])
    def test_a_title_of_the_window_list_counts_for_a_window_with_another_one(
        self, fakes: _Fakes, parked, monkeypatch, space
    ):
        """Accessibility gives the document an allowed title, and the window list a refused one."""
        alert, document = _stage_windows(fakes, [("", _THERE_TOO, True), ("Plan", _THERE, False)])
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = alert
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([alert, document])
        windows = [_win(_THERE_TOO, ""), _win(_THERE, "Kiro Crew")]
        parked.shown = windows if space == "here" else [_win(_HERE, "Inbox", pid=99)]
        parked.hidden = [] if space == "here" else windows
        parked.elsewhere = {_THERE, _THERE_TOO} if space == "there" else set()
        if space == "not known":
            _no_space_is_known(monkeypatch)
        assert _elsewhere().may_drive(alert) is False

    def test_the_look_ends_at_the_first_window_that_does_not_answer(
        self, fakes: _Fakes, parked, monkeypatch
    ):
        """Each further read would cost the app's whole timeout again."""
        windows = [("", _THERE_TOO, True), *(("Plan", 30 + i, False) for i in range(8))]
        alert, *rest = _stage_windows(fakes, windows)
        for one in rest:
            fakes.ax.attrs[(one, "AXTitle")] = macos_ffi.AX_ERR_API_DISABLED
        read, asked = macos_ffi.ax_owned_attr, []

        def notes(element, name):
            asked.append(fakes.heap.identity(element))
            return read(element, name)

        monkeypatch.setattr(macos_ffi, "ax_owned_attr", notes)
        assert _elsewhere().may_drive(alert) is None
        assert len(set(asked) & set(rest)) == 1

    def test_a_sheet_is_judged_after_a_timeout_in_the_walk(self, fakes: _Fakes, parked):
        there, sheet = _stage_windows(fakes, [("Plan", _THERE, True), ("", _THERE_TOO, False)])
        fakes.ax.attrs[(sheet, "AXRole")] = fakes.new_string("AXSheet")
        fakes.ax.attrs[(sheet, "AXParent")] = there
        with macos_ffi.ax_read_scope() as scope:
            scope.timed_out = True
            assert _elsewhere().may_drive(sheet) is True

    @pytest.mark.parametrize("moment", ["the focus moves", "the document changes", None])
    @pytest.mark.parametrize("sheet", [True, False])
    def test_what_changes_while_the_titles_are_read_counts(
        self, fakes: _Fakes, parked, monkeypatch, moment, sheet
    ):
        """The id of the window is matched first and its title read after it."""
        there, other = _stage_windows(fakes, [("Plan", _THERE, True), ("", _THERE_TOO, False)])
        if sheet:
            fakes.ax.attrs[(other, "AXRole")] = fakes.new_string("AXSheet")
            fakes.ax.attrs[(other, "AXParent")] = there
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = other if sheet else there
        matched = macos_ffi.ax_window_id

        def then(element):
            found = matched(element)
            if found == _THERE and moment == "the focus moves":
                fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = fakes.new_element()
            elif found == _THERE and moment:
                fakes.ax.attrs[(there, "AXTitle")] = fakes.new_string("Kiro Crew")
            return found

        monkeypatch.setattr(macos_ffi, "ax_window_id", then)
        assert _elsewhere().has_keys(_parked_app()) is (moment is None)

    @pytest.mark.parametrize("change", ["another window", "a denied tab", "no window", None])
    @pytest.mark.parametrize("addressed", [True, False])
    def test_a_text_ends_where_its_window_loses_the_keys(
        self, fakes: _Fakes, dashboard, monkeypatch, change, addressed
    ):
        """An ordinary call on a page, which takes the whole text at once, and so does one for
        no element: it is asked before each character."""
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = dashboard.there
        fakes.ax.attrs[(dashboard.denied, "AXTitle")] = fakes.new_string("Notes")
        built = macos_ffi._key_event

        def key_event(*args):
            if len(_posts(fakes)) == 4 and change:
                key = (_H_ELEMENT, "AXFocusedWindow")
                if change == "a denied tab":
                    fakes.ax.attrs[(dashboard.there, "AXTitle")] = fakes.new_string("Kiro Crew")
                elif change == "no window":
                    fakes.ax.attrs.pop(key, None)
                else:
                    fakes.ax.attrs[key] = dashboard.denied
            return built(*args)

        monkeypatch.setattr(macos_ffi, "_key_event", key_event)
        driver, rec = macos_driver.MacOSBackend(), None
        if addressed:
            monkeypatch.setattr(macos_ffi, "ax_set_true", lambda *_a: 0)
            snap = snapshot_macos.build_snapshot(_parked_app(), _req())
            rec = next(r for r in snap.elements if r.role == "AXButton")
        result = driver.type_text(_parked_app(), rec, "Beans")
        assert (result.ok, len(_posts(fakes))) == ((False, 4) if change else (True, 10))
        assert ("after 2 of 5 character(s)" in result.text) is bool(change)

    @pytest.mark.parametrize("key", [True, False])
    def test_a_refusal_after_the_caret_was_moved_says_so(
        self, fakes: _Fakes, dashboard, monkeypatch, key
    ):
        """The person works in the app, and the next key would go where the call put the caret."""
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = dashboard.there
        snap = snapshot_macos.build_snapshot(_parked_app(), _req())
        rec = next(r for r in snap.elements if r.role == "AXButton")
        monkeypatch.setattr(apps_macos, "is_frontmost", lambda _pid: True)

        def writes(_element, _name):
            fakes.ax.attrs.pop((_H_ELEMENT, "AXFocusedWindow"), None)
            return 0

        monkeypatch.setattr(macos_ffi, "ax_set_true", writes)
        monkeypatch.setattr(macos_skylight, "key_window", lambda *_: nullcontext(False))
        driver, app = macos_driver.MacOSBackend(), _parked_app()
        said = driver.press_key(app, rec, "a") if key else driver.type_text(app, rec, "Beans")
        assert (said.ok, said.took_focus, _posts(fakes)) == (False, True, [])

    def test_a_slow_app_ends_a_text_when_the_time_of_the_call_is_used_up(
        self, fakes: _Fakes, dashboard, monkeypatch
    ):
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = dashboard.there
        typing, has_keys = macos_driver.type_text_macos, _elsewhere().has_keys
        clock = ManualClock()
        clock.install(monkeypatch, typing)

        def slow(app):
            clock.advance(typing.TYPING_BUDGET_SECS / 3)
            return has_keys(app)

        monkeypatch.setattr(_elsewhere(), "has_keys", slow)
        monkeypatch.setattr(typing, "check_keys", lambda _app: None)
        result = macos_driver.MacOSBackend().type_text(_parked_app(), None, "Beans")
        assert (result.ok, len(_posts(fakes))) == (False, 2 * 2), "the third read ended too late"
        assert "after 2 of 5 character(s): the time of this call was used up" in result.text

    @pytest.mark.parametrize("asked", ["the window", "the run"])
    def test_the_permission_of_the_call_is_the_last_thing_asked(
        self, fakes: _Fakes, dashboard, monkeypatch, asked
    ):
        """A Stop that comes while accessibility is waited for ends the text there. And a no
        about the window leaves a fast run with nothing sent."""
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = dashboard.there
        has_keys, stopped = _elsewhere().has_keys, []

        def slow(app):
            if len(_posts(fakes)) == 4:
                stopped.append(True)
            return has_keys(app) and not (asked == "the window" and len(_posts(fakes)) == 0)

        monkeypatch.setattr(_elsewhere(), "has_keys", slow)
        monkeypatch.setattr(macos_driver.type_text_macos, "check_keys", lambda _app: None)
        leave = structured.Leave(lambda: True)
        call = served_call.ServedCall(refusal=lambda: "The person stopped it." if stopped else None)
        with structured._collecting(None, leave), served_call.serving(call):
            result = macos_driver.MacOSBackend().type_text(_parked_app(), None, "Beans")
        assert result.ok is False
        sent = 0 if asked == "the window" else 4
        assert (len(_posts(fakes)), leave.close()) == (sent, bool(sent))
        if sent:
            assert result.text == "The person stopped it. 2 of 5 character(s) had been typed"


class TestPoints:
    def test_the_pointer_guard_never_awards_a_point_to_a_window_there(self, parked):
        """What is at the point is the person's: Mail, on the screen now."""
        verdict = apps_macos.point_verdict(_PID, (_POINT,), _THERE)
        assert verdict.granted is False

    def test_a_click_posted_to_the_app_reaches_it(self, fakes: _Fakes, parked):
        req = ClickRequest(method=CLICK_METHOD_APP_POST, point=_POINT)
        result = macos_driver.MacOSBackend().click(_parked_app(), None, req)
        assert result.ok is True, result.text
        posted = fakes.calls_named(fakes.cg, "CGEventPostToPid")
        assert {args[0] for args in posted} == {_PID}
        assert fakes.calls_named(fakes.cg, "CGEventPost") == []

    @pytest.mark.parametrize("first", [True, False], ids=["listed before", "listed after"])
    @pytest.mark.parametrize("on_screen", [True, False], ids=["on the screen", "elsewhere"])
    def test_a_window_of_the_app_over_the_point_refuses_it(
        self, fakes: _Fakes, parked, first, on_screen
    ):
        """macOS promises no order there, so any other window of the app counts as above."""
        popup = _win(30, "", layer=101)
        if on_screen:
            parked.shown.append(popup)
        else:
            parked.hidden.insert(0 if first else 1, popup)
            parked.elsewhere.add(30)
        req = ClickRequest(method=CLICK_METHOD_APP_POST, point=_POINT)
        assert macos_driver.MacOSBackend().click(_parked_app(), None, req).ok is False
        assert _posts(fakes) == []

    @pytest.mark.parametrize("gesture", ["click", "drag"])
    @pytest.mark.parametrize(
        ("source", "title", "said"),
        [
            ("accessibility", "Kiro Crew - Browser", "shows something else now"),
            ("accessibility", "Plan 2", ""),
            ("accessibility", "", ""),
            ("accessibility", None, "could not be read"),
            ("the window list", "Kiro Crew", "shows something else now"),
            ("the window list", "Plan 2", ""),
            ("the window list", "", "could not be read"),
            ("the window list", "Plan\u2026of the team", "could not be read"),
        ],
    )
    def test_a_tab_that_changed_while_the_gesture_was_prepared_gets_no_point(
        self, fakes: _Fakes, parked, monkeypatch, gesture, source, title, said
    ):
        (there,) = _stage_windows(fakes, [("Plan", _THERE, True)])
        if source == "the window list":
            fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([])

        def turns(*_args):
            if source == "the window list":
                parked.hidden = [_win(_THERE, title)]
            elif title is None:
                fakes.ax.attrs[(there, "AXTitle")] = macos_ffi.AX_ERR_API_DISABLED
            else:
                fakes.ax.attrs[(there, "AXTitle")] = fakes.new_string(title)

        monkeypatch.setattr(pointer_toolkit_macos, "pointer_toolkit", turns)
        driver, app = macos_driver.MacOSBackend(), _parked_app()
        if gesture == "click":
            req = ClickRequest(method=CLICK_METHOD_APP_POST, point=_POINT)
            result = driver.click(app, None, req)
        else:
            end = (200.0, 300.0)
            drag = DragRequest(start=_POINT, end=end, method=CLICK_METHOD_APP_POST)
            result = driver.drag(app, drag)
        assert (result.ok, bool(_posts(fakes))) == (not said, not said)
        assert said in result.text

    @pytest.mark.parametrize("gesture", ["click", "drag"])
    @pytest.mark.parametrize("meanwhile", ["it moved", "the person stopped it"])
    def test_what_changed_while_the_title_was_read_counts(
        self, fakes: _Fakes, parked, monkeypatch, gesture, meanwhile
    ):
        """Accessibility can wait, so the place comes after the title, and the permission last."""
        _stage_windows(fakes, [("Plan", _THERE, True)])
        title_now, stopped = _elsewhere().title_now, []

        def slow(window):
            if meanwhile == "it moved":
                parked.hidden = [_win(_THERE, bounds=(110.0, 200.0, 300.0, 300.0))]
            else:
                stopped.append(True)
            return title_now(window)

        monkeypatch.setattr(_elsewhere(), "title_now", slow)
        call = served_call.ServedCall(refusal=lambda: "stopped" if stopped else None)
        driver, app = macos_driver.MacOSBackend(), _parked_app()
        with served_call.serving(call):
            if gesture == "click":
                req = ClickRequest(method=CLICK_METHOD_APP_POST, point=_POINT)
                result = driver.click(app, None, req)
            else:
                end = (200.0, 300.0)
                drag = DragRequest(start=_POINT, end=end, method=CLICK_METHOD_APP_POST)
                result = driver.drag(app, drag)
        assert (result.ok, _posts(fakes)) == (False, [])
        assert ("moved or changed size" if meanwhile == "it moved" else "stopped") in result.text

    def test_a_helper_on_no_space_covers_nothing(self, parked):
        parked.hidden.append(_win(30, ""))
        assert apps_macos.window_above_target(_PID, _THERE, (_POINT,)).granted is True

    def test_a_window_on_no_space_is_no_target(self, parked):
        parked.elsewhere = set()
        assert apps_macos.window_above_target(_PID, _THERE, (_POINT,)).granted is False

    def test_the_real_pointer_is_refused_with_what_works(self, fakes: _Fakes, parked):
        driver, app = macos_driver.MacOSBackend(), _parked_app()
        said = point_refusals_macos.ERR_POINTER_OTHER_SPACE.format(app="Slides")
        click = driver.click(app, None, ClickRequest(method=CLICK_METHOD_GLOBAL, point=_POINT))
        drag = driver.drag(
            app, DragRequest(start=_POINT, end=(200.0, 300.0), method=CLICK_METHOD_GLOBAL)
        )
        assert (click.ok, click.text, drag.ok, drag.text) == (False, said, False, said)
        assert _posts(fakes) == []
        assert fakes.calls_named(fakes.cg, "CGWarpMouseCursorPosition") == []

    @pytest.mark.parametrize("other_space", [True, False])
    def test_no_pointer_motion_is_drawn_over_the_desktop_on_the_screen(
        self, monkeypatch: pytest.MonkeyPatch, other_space
    ):
        drawn: list[tuple] = []
        monkeypatch.setattr(overlay, "show_pointer_motion", lambda *a, **kw: drawn.append(a))
        svc = SimpleNamespace(click=lambda *a, **kw: "", drag=lambda *a, **kw: "")
        app = AppRef(name="Slides", pid=_PID, window_id=_THERE, other_space=other_space)
        click = ClickRequest(method=CLICK_METHOD_GLOBAL, point=_POINT)
        drag = DragRequest(start=_POINT, end=(200.0, 300.0), method=CLICK_METHOD_GLOBAL)
        for name, request in ((TOOL_CLICK, click), (TOOL_DRAG, drag)):
            tools._perform(name, {}, svc, app, None, "", request, budget=_req(), session_key="s")
        assert len(drawn) == (0 if other_space else 2)

    def test_the_rect_of_a_window_there_is_read_against_its_pid(self, parked):
        assert apps_macos.window_bounds(_THERE, _PID) == _FRAME
        assert apps_macos.window_bounds(_THERE, 99) is None


class TestTheSpaceRead:
    """``macos_skylight.on_other_spaces`` over the fake frameworks."""

    @pytest.fixture
    def spi(self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
        """``on``: the Spaces of each window, ``None`` where macOS has no answer. Windows that are
        ``asked`` about together get every Space that one of them is on. ``kept()``: what was made
        for the questions and not released."""
        number = {space: fakes.new_number(space) for space in (3, 7, 9)}

        def spaces(connection, mask, ids):
            windows = [macos_ffi.cf_number_int(one) for one in macos_ffi.cf_array_items(ids)]
            spi.asked.append(windows)
            on = [spi.on[window] for window in windows]
            return None if None in on else fakes.new_array([number[s] for s in {*sum(on, [])}])

        spi = SimpleNamespace(
            connection=lambda: 1,
            active_space=lambda _c: 3,
            spaces_for_windows=spaces,
            on={10: [3], 20: [7], 21: [3, 7], 22: []},
            asked=[],
            kept=lambda: set(fakes.heap.live) - set(number.values()),
        )
        monkeypatch.setattr(macos_skylight, "_get_spi", lambda: spi)
        return spi

    def test_one_question_is_enough_while_no_window_is_elsewhere(self, spi):
        """Every act asks, and a session has hundreds of windows."""
        spi.on = {window: [3] if window % 3 else [] for window in range(1, 301)}
        assert macos_skylight.on_other_spaces(spi.on) == frozenset()
        assert spi.asked == [list(spi.on)]
        spi.on[150] = [7]
        spi.asked.clear()
        assert macos_skylight.on_other_spaces(spi.on) == {150}
        assert len(spi.asked) < 20

    @pytest.mark.parametrize("seed", range(12))
    def test_windows_asked_about_together_are_told_apart(self, spi, seed):
        chance = random.Random(seed)
        places = [[3], [3], [], [7], [3, 7], [7, 9], None]
        spi.on = {window: chance.choice(places) for window in range(1, 6 * seed)}
        alone = {window for window, on in spi.on.items() if on and 3 not in on}
        assert macos_skylight.on_other_spaces(spi.on) == alone
        assert not spi.kept()

    def test_a_window_that_could_not_be_asked_about_is_not_elsewhere(self, spi, fakes: _Fakes):
        create = fakes.cf.CFNumberCreate
        fakes.cf.CFNumberCreate = _FakeFn(
            lambda alloc, kind, ref: 0 if ref._obj.value == 23 else create(alloc, kind, ref)
        )
        spi.on[23] = [7]
        assert macos_skylight.on_other_spaces([10, 20, 21, 22, 23]) == {20}
        assert not spi.kept()

    def test_only_a_window_with_a_space_and_not_the_current_one_counts(self, spi):
        assert macos_skylight.on_other_spaces([10, 20, 21, 22]) == {20}
        assert macos_skylight.on_current_space([10, 20, 21, 22]) == {10, 21}
        assert macos_skylight.on_no_space([10, 20, 21, 22]) == {22}

    @pytest.mark.parametrize("how", ["no list", "no active Space", "an id that is no number"])
    def test_a_read_that_failed_does_not_say_where_a_window_is(self, spi, fakes: _Fakes, how):
        if how == "no list":
            spi.spaces_for_windows = lambda *_: None
        elif how == "no active Space":
            spi.active_space = lambda _c: 0
        else:
            spi.spaces_for_windows = lambda *_: fakes.new_array([fakes.new_string("three")])
        assert macos_skylight.on_no_space([22]) == frozenset()
        assert macos_skylight.on_other_spaces([20]) == frozenset()

    @pytest.mark.parametrize("name", ["connection", "active_space", "spaces_for_windows"])
    def test_without_one_of_the_reads_none_counts(self, spi, name):
        setattr(spi, name, None)
        assert macos_skylight.on_other_spaces([20]) == frozenset()
        assert macos_skylight.on_no_space([22]) == frozenset()


@pytest.mark.skipif(sys.platform != "darwin", reason="asks the real window server")
def test_the_real_window_server_names_the_spaces_of_many_windows_together():
    """``on_other_spaces`` is built on this, and no document of Apple says it. Reads only."""
    _active, spaces_of = macos_skylight._space_on_screen()
    windows = [info.window_id for info in macos_ffi.all_windows(titles=False)]
    before = [spaces_of([window]) for window in windows]
    together = spaces_of(windows)
    if together is None or None in before or before != [spaces_of([one]) for one in windows]:
        pytest.skip("no answer, or a window was opened, closed or moved meanwhile")
    assert {*together} == {space for found in before for space in found}


class TestTheWindowTheBorrowAndTheBackgroundClickAddress:
    def test_one_on_another_space_is_current(self, parked):
        assert macos_skylight._window_is_current(_THERE, _PID) is True

    def test_one_of_another_app_or_on_no_space_is_not(self, parked):
        assert macos_skylight._window_is_current(_THERE, 99) is False
        parked.elsewhere = set()
        assert macos_skylight._window_is_current(_THERE, _PID) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("item", [LINE, RING], ids=["line", "ring"])
async def test_an_app_there_is_not_drawn_on(world, editor, item) -> None:  # noqa: F811
    editor.app = replace(editor.app, other_space=True)
    with pytest.raises(drawing.DrawRefused, match="on another desktop"):
        await world.draw(item, app="Editor")
    assert not editor.walks


@pytest.mark.asyncio
@pytest.mark.parametrize("item", ["line", "ring"])
async def test_a_hidden_app_is_not_drawn_on(world, editor, item) -> None:  # noqa: F811
    editor.app = replace(editor.app, off_screen="hidden")
    with pytest.raises(drawing.DrawRefused, match="it is hidden"):
        await world.draw(LINE if item == "line" else RING, app="Editor")
    assert not editor.walks


def test_a_second_launch_says_where_the_window_is():
    refusal = backend.running_refusal("Slides", _parked_app())
    assert "on another desktop" in refusal.text
    assert "on screen" not in refusal.text


class TestACredentialInATitle:
    """The replies show the title without it; the rules read the title the app gave."""

    def test_no_reply_about_a_window_there_shows_it(self, fakes: _Fakes, parked, monkeypatch):
        secret = github_classic()
        title = f"Plan {secret}"
        _stage_windows(fakes, [(title, _THERE, True)])
        (app,) = [a for a in apps_macos.list_apps() if a.pid == _PID]
        snap = snapshot_macos.build_snapshot(app, _req())
        monkeypatch.setattr(backend, "await_launched_window", lambda find, **_kw: (find(), 0.0))
        spawned: list[str] = []
        launched = backend.run_launch(
            "Slides",
            resolve=lambda _q: ("/Slides.app", "Slides"),
            find=lambda _q: app if spawned else None,
            spawn=spawned.append,
        )
        assert launched.ok
        assert title == app.window_title == snap.window_title
        for reply in (
            render.render_apps((app,)),
            render.render_tree(snap, text_limit=200),
            backend.running_refusal("Slides", app).text,
            launched.text,
        ):
            assert secret not in reply and "Plan" in reply
        assert all(
            render.OTHER_SPACE_MARK in reply
            for reply in (render.render_apps((app,)), render.render_tree(snap, text_limit=200))
        )

    def test_a_rule_finds_what_no_reply_would_show(self, fakes: _Fakes, parked, monkeypatch):
        secret = github_classic()
        _stage_windows(fakes, [(f"Plan {secret}", _THERE, True)])
        allowed = apps_macos.other_space_macos.target_may_be_driven
        assert allowed(_THERE, _PID) is True
        blocked = PolicyConfig(extra_denied_apps=(secret,))
        monkeypatch.setattr(enable_state, "load_policy_config", lambda _state=None: blocked)
        assert allowed(_THERE, _PID) is False


class TestLaunching:
    @pytest.mark.parametrize("title", ["Kiro Crew", None], ids=["refused", "not running"])
    def test_an_app_with_only_refused_windows_is_not_taken_for_one_that_does_not_run(
        self, monkeypatch, parked, title
    ):
        parked.hidden = [_win(_THERE, title)] if title else []
        spawned: list[str] = []
        launch = macos_driver.launch_macos
        monkeypatch.setattr(launch, "resolve_target", lambda _q: ("/Slides.app", "Slides"))
        monkeypatch.setattr(launch, "target_identity", lambda _p, n: LaunchIdentity(display=n))
        monkeypatch.setattr(launch, "spawn_detached", spawned.append)
        monkeypatch.setattr(
            backend, "await_launched_window", lambda find, **_kw: (find(), 0.0), raising=True
        )
        result = macos_driver.MacOSBackend().launch_app("Slides")
        assert (result.ok, spawned) == ((False, []) if title else (True, ["/Slides.app"]))
        if title:
            assert "already running" in result.text and title not in result.text

    def test_a_launch_whose_window_may_not_be_driven_is_not_said_to_have_none(
        self, monkeypatch, parked
    ):
        parked.hidden = []
        launch = macos_driver.launch_macos
        monkeypatch.setattr(launch, "resolve_target", lambda _q: ("/Slides.app", "Slides"))
        monkeypatch.setattr(launch, "target_identity", lambda _p, n: LaunchIdentity(display=n))
        restores = _win(_THERE, "Kiro Crew")
        monkeypatch.setattr(launch, "spawn_detached", lambda _t: parked.hidden.append(restores))
        monkeypatch.setattr(backend, "await_launched_window", lambda find, **_kw: (find(), 0.0))
        result = macos_driver.MacOSBackend().launch_app("Slides")
        assert result.ok is False
        assert "was launched, and it has no window that computer use can drive" in result.text
        assert "Kiro Crew" not in result.text

    @pytest.mark.parametrize("fails", [False, True], ids=["in neither list", "a failed read"])
    def test_a_window_that_changes_its_desktop_between_two_reads_is_found_again(
        self, monkeypatch, parked, fails
    ):
        """The list on the screen was read first, and it was not there yet."""
        listed, reads = apps_macos.list_apps, []

        def moving():
            reads.append(1)
            if len(reads) > 1:
                return listed()
            parked.hidden = []
            if fails:
                raise ComputerUseError("it is not there")
            before = listed()
            parked.shown.append(_win(_THERE))
            return before

        parked.elsewhere = set()
        parked.shown += [_win(_THERE)] if fails else []
        monkeypatch.setattr(apps_macos, "list_apps", moving)
        found = macos_driver._running_app(LaunchIdentity("Slides"))
        assert found is not None and (found.window_id, found.other_space) == (_THERE, False)

    def test_one_that_keeps_moving_is_a_miss_and_no_error(self, monkeypatch, parked):
        def never() -> None:
            raise ComputerUseError("it is not there")

        monkeypatch.setattr(apps_macos, "list_apps", never)
        assert macos_driver._running_app(LaunchIdentity("Slides")) is None

    @pytest.mark.parametrize("title", ["Plan", "Kiro Crew"], ids=["usable", "refused"])
    @pytest.mark.parametrize("key", ["com.example.slides", "com.example.other", ""])
    def test_an_app_is_known_by_its_bundle_id_and_by_its_name_only_without_one(
        self, monkeypatch, parked, title, key
    ):
        """Its folder was renamed, or its name is translated: the process has another name."""
        parked.hidden = [_win(_THERE, title)]
        identity = apps_macos.AppIdentity(bundle_id="com.example.slides")
        monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: identity)
        renamed = LaunchIdentity("Folien 2026", key)
        runs = macos_driver._running_app(renamed) or apps_macos.runs_unusable(renamed)
        assert bool(runs) is (key == "com.example.slides")
        same_name = LaunchIdentity("Slides", key)
        runs = macos_driver._running_app(same_name) or apps_macos.runs_unusable(same_name)
        assert bool(runs) is (key != "com.example.other")


def test_nothing_is_elsewhere_when_a_read_fails(monkeypatch: pytest.MonkeyPatch, parked):
    def fails(**_how):
        raise OSError("no window server")

    monkeypatch.setattr(macos_ffi, "all_windows", fails)
    assert _elsewhere().windows() == ()
    assert [a.name for a in apps_macos.list_apps()] == ["Mail"]
