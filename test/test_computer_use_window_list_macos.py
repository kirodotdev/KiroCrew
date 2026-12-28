"""Window listing on macOS: ``apps_macos.list_windows`` and the dispatcher over it.

The cases pinned below: every layer-0 window of the resolved process is listed, an
app-modal dialog first; the driver returns them, and a failure in the enumeration is
its guard's refusal; and a browser showing Kiro Crew's own dashboard in any window
lists none, while a window that only mentions the bot's name is listed; a window
whose title the window list shortened is listed only by the full title accessibility
gives for it; and a window without a title is listed only when accessibility hands it
out with a title the policy allows, that of the window it is a part of.

Zero native calls: ``macos_ffi`` is monkeypatched, except in the one test that builds
window names with the real CoreFoundation, on macOS only.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import sys
import unicodedata
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from computer_use_snapshot_macos_helpers import fakes_fixture  # noqa: F401
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable
from test_computer_use_ffi import _H_ELEMENT, _Fakes
from test_computer_use_macos_window_key import _stage_windows

from kiro_crew.computer_use import (
    apps_macos,
    enable_state,
    macos_driver,
    macos_ffi,
    macos_skylight,
    other_space_macos,
    policy,
    render,
)
from kiro_crew.computer_use.render import UNLISTED_WINDOWS_NOTE
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    TOOL_LIST_WINDOWS,
    AppRef,
    DriverResult,
    PolicyConfig,
)
from kiro_crew.testing.clock import ManualClock

#: Tab titles of the dashboard: the default name, and a bot renamed "Atlas" in the
#: shapes the target policy recognises (a page label, the unread badge, Edge's tab
#: count, a right-to-left browser's direction marks).
DASHBOARD_TITLES = [
    "Kiro Crew - Google Chrome",
    "Settings — Atlas - Google Chrome",
    "(2) Atlas - Google Chrome",
    "Atlas and 2 more pages - Personal - Microsoft Edge",
    "\u202aSettings — Atlas\u202c - Google Chrome",
]


def route_through(monkeypatch: pytest.MonkeyPatch, fake, module) -> list:
    """Make the dispatcher resolve and list windows with *module*'s own code.

    Returns the list of apps ``list_windows`` was asked about, so a test can show the
    listing was never reached.
    """
    listed: list = []
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "Atlas")
    monkeypatch.setattr(
        fake, "resolve_app", lambda query: DriverResult(ok=True, app=module.resolve_app(query))
    )

    def list_windows(app):
        listed.append(app)
        return DriverResult(ok=True, windows=module.list_windows(app))

    monkeypatch.setattr(fake, "list_windows", list_windows)
    return listed


def _mac_win(window_id: int, pid: int, title: str, bounds=(0.0, 0.0, 800.0, 600.0)):
    return macos_ffi.WindowInfo(
        window_id=window_id, pid=pid, owner_name="Notes", title=title, layer=0, bounds=bounds
    )


@pytest.fixture
def mac_windows(monkeypatch: pytest.MonkeyPatch):
    """A Notes process with a 66x20 helper in front of its main window."""
    windows = [
        _mac_win(71, 500, "Window", bounds=(10.0, 10.0, 66.0, 20.0)),
        _mac_win(72, 500, "All on My Mac", bounds=(0.0, 25.0, 1200.0, 800.0)),
        _mac_win(80, 501, "Other app"),
        macos_ffi.WindowInfo(
            window_id=90, pid=500, owner_name="Notes", title="menu", layer=25, bounds=None
        ),
    ]
    _stage_spaces(monkeypatch, shown=windows, elsewhere=[])
    monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: apps_macos.AppIdentity())
    return windows


_NOTES = AppRef(name="Notes", pid=500, bundle_id="com.apple.Notes", window_id=71)


def test_macos_lists_every_layer_zero_window_of_the_process(mac_windows):
    listed = apps_macos.list_windows(_NOTES)
    assert [w.window_id for w in listed] == [71, 72]
    assert listed[0].bounds == (10.0, 10.0, 66.0, 20.0)


def test_macos_lists_no_window_for_a_ref_with_no_process(mac_windows):
    """A ref with no pid names no process, so no window of the window list is its,
    even one the window server reports with pid 0."""
    mac_windows.append(
        macos_ffi.WindowInfo(window_id=96, pid=0, owner_name="", title="stray", layer=0)
    )
    assert apps_macos.list_windows(replace(_NOTES, pid=0)) == ()


def test_macos_lists_an_app_modal_dialog_first(mac_windows, monkeypatch: pytest.MonkeyPatch):
    """An app-modal alert sits on the modal-panel layer over the document, which takes
    no input while it shows. ``list_apps`` keeps it as the app's window, so the listing
    shows it too, in front; a modal panel of a process with no layer-0 window (one
    another process draws for the app) is listed for nobody."""
    alert = macos_ffi.WindowInfo(
        window_id=70,
        pid=500,
        owner_name="Notes",
        title="",
        layer=macos_ffi.CG_WINDOW_LAYER_MODAL_PANEL,
        bounds=(300.0, 200.0, 420.0, 160.0),
        alpha=1.0,
    )
    service_panel = replace(alert, window_id=95, pid=502, owner_name="Open and Save Panel")
    mac_windows[:0] = [alert, service_panel]
    _accessibility(monkeypatch, {70: ""})
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "")
    assert [w.window_id for w in apps_macos.list_windows(_NOTES)] == [70, 71, 72]
    assert apps_macos.list_windows(replace(_NOTES, pid=502)) == ()
    assert [app.window_id for app in apps_macos.list_apps() if app.pid == 500] == [70]


@pytest.mark.parametrize("dialog_read", [True, False])
def test_macos_lists_no_window_whose_title_it_could_not_read(
    mac_windows, monkeypatch: pytest.MonkeyPatch, dialog_read: bool
):
    """A title macOS withheld reads as "", which is unknown, not untitled, and the
    target policy judges a listed window by its title, so that window is not listed.
    A window whose name reads back "" is, an untitled app-modal dialog included, when
    accessibility hands it out as a part of no refused window."""
    dialog = macos_ffi.WindowInfo(
        window_id=70,
        pid=500,
        owner_name="Notes",
        title="",
        layer=macos_ffi.CG_WINDOW_LAYER_MODAL_PANEL,
        bounds=(300.0, 200.0, 420.0, 160.0),
        alpha=1.0,
        title_read=dialog_read,
    )
    mac_windows[1] = replace(mac_windows[1], title="", title_read=False)
    mac_windows[:0] = [dialog]
    mac_windows.append(_mac_win(73, 500, ""))
    _accessibility(monkeypatch, {70: "", 73: ""})
    listed = [w.window_id for w in apps_macos.list_windows(_NOTES)]
    assert listed == ([70] if dialog_read else []) + [71, 73]
    mac_windows[:] = [replace(w, title="", title_read=False) for w in mac_windows]
    assert apps_macos.list_windows(_NOTES) == ()


def test_the_macos_driver_returns_the_process_windows(mac_windows):
    result = macos_driver.MacOSBackend().list_windows(_NOTES)
    assert result.ok is True, result.text
    assert [w.window_id for w in result.windows] == [71, 72]


def test_a_macos_enumeration_failure_is_the_driver_guards_refusal(monkeypatch):
    """The enumeration runs inside the driver's guard, so a failure in it is a refusal
    in the guard's wording, not an exception out of the driver."""

    def broken(app: AppRef):
        raise RuntimeError("window server gone")

    monkeypatch.setattr(apps_macos, "list_windows", broken)
    result = macos_driver.MacOSBackend().list_windows(_NOTES)
    assert (result.ok, result.text) == (False, "list_windows failed unexpectedly (RuntimeError)")


def test_the_macos_drivers_listing_verb_is_the_mixins():
    """``MacOSBackend`` has ``list_windows`` from ``apps_macos.MacOSWindows``, named in its
    bases ahead of ``ComputerUseBackend``, so the refusing default never answers on macOS."""
    assert macos_driver.MacOSBackend.list_windows is apps_macos.MacOSWindows.list_windows


def _slides(window_id: int, title: str) -> "macos_ffi.WindowInfo":
    return macos_ffi.WindowInfo(
        window_id=window_id,
        pid=4242,
        owner_name="Slides",
        title=title,
        layer=0,
        bounds=(100.0, 200.0, 300.0, 300.0),
        alpha=1.0,
    )


def _stage_spaces(monkeypatch: pytest.MonkeyPatch, *, shown: list, elsewhere: list) -> None:
    """*shown* on the screen and *elsewhere* on another Space, staged at the three reads
    the windows of another Space are found by: the on-screen list, the list of every
    window and the Space read. The Screen Recording grant is there, so the titles of
    the lists count."""
    ids = frozenset(info.window_id for info in elsewhere)
    monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: True)
    monkeypatch.setattr(macos_ffi, "window_list", lambda titles=True: list(shown))
    monkeypatch.setattr(macos_ffi, "all_windows", lambda titles=True: [*elsewhere, *shown])
    monkeypatch.setattr(macos_skylight, "on_other_spaces", lambda found: frozenset(found) & ids)


def test_macos_an_app_whose_windows_are_all_on_another_space_gets_an_empty_listing(
    monkeypatch: pytest.MonkeyPatch,
):
    """The listing reads the on-screen window list. An app whose only window is on another
    Space has none there, so its listing is empty and ends with the note, which says such
    a window is not listed."""
    parked = _slides(20, "Plan")
    _stage_spaces(monkeypatch, shown=[_mac_win(10, 99, "Inbox")], elsewhere=[parked])
    assert [w.window_id for w in other_space_macos.windows()] == [20]
    app = AppRef(name="Slides", pid=4242, window_id=20, window_title="Plan", other_space=True)
    result = macos_driver.MacOSBackend().list_windows(app)
    assert result.ok and result.windows == ()
    out = render.render_windows(app, result.windows)
    assert out.startswith("0 on-screen window(s) of 'Slides'")
    assert out.endswith("\n" + UNLISTED_WINDOWS_NOTE)
    assert "window_id" not in out


def test_macos_an_app_with_windows_in_both_places_lists_the_on_screen_ones_only(
    monkeypatch: pytest.MonkeyPatch,
):
    """Of an app with one window on the screen and one on another Space, the listing
    holds the first only."""
    here, there = _slides(10, "Plan A"), _slides(20, "Plan B")
    _stage_spaces(monkeypatch, shown=[here], elsewhere=[there])
    assert [w.window_id for w in other_space_macos.windows()] == [20]
    app = AppRef(name="Slides", pid=4242, window_id=10, window_title="Plan A")
    assert [w.window_id for w in apps_macos.list_windows(app)] == [10]
    out = render.render_windows(app, apps_macos.list_windows(app))
    assert '- window_id 10 "Plan A"' in out and "Plan B" not in out


def _mac_browser(
    monkeypatch: pytest.MonkeyPatch, *titles: "str | None", elsewhere: "tuple[str, ...]" = ()
) -> None:
    """Browser windows 300, 301, ... front to back; ``None`` is a title not read. Those of
    *elsewhere* are its windows 400, 401, ... on another Space."""

    def window(window_id: int, title: "str | None") -> macos_ffi.WindowInfo:
        return macos_ffi.WindowInfo(
            window_id=window_id,
            pid=600,
            owner_name="Google Chrome",
            title=title or "",
            layer=0,
            bounds=(0.0, 0.0, 800.0, 600.0),
            title_read=title is not None,
        )

    _stage_spaces(
        monkeypatch,
        shown=[window(300 + i, title) for i, title in enumerate(titles)],
        elsewhere=[window(400 + i, title) for i, title in enumerate(elsewhere)],
    )
    monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: apps_macos.AppIdentity())


@pytest.mark.parametrize("dashboard", DASHBOARD_TITLES)
@pytest.mark.parametrize("front", [True, False])
def test_macos_a_browser_showing_the_dashboard_lists_no_window(
    keystone: Path, fake_backend, monkeypatch, dashboard: str, front: bool
):
    """macOS delivers input per process, so a browser with the dashboard in any window
    is refused as a whole: in front, or behind an ordinary window of the same browser."""
    _enable(keystone)
    listed = route_through(monkeypatch, fake_backend, apps_macos)
    titles = (dashboard, "Hacker News") if front else ("Hacker News", dashboard)
    _mac_browser(monkeypatch, *titles)
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert out.startswith(ERROR_PREFIX), out
    assert listed == []


def test_macos_a_window_that_only_mentions_the_bot_name_is_listed(
    keystone: Path, fake_backend, monkeypatch
):
    _enable(keystone)
    route_through(monkeypatch, fake_backend, apps_macos)
    _mac_browser(monkeypatch, "Atlas notes", "Jira — Atlassian - Google Chrome")
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert not out.startswith(ERROR_PREFIX), out
    assert "window_id 300" in out and "window_id 301" in out


@pytest.mark.parametrize("others", [("Hacker News",), ()])
def test_macos_a_dashboard_window_whose_title_was_not_read_is_not_listed(
    keystone: Path, fake_backend, monkeypatch, others: "tuple[str, ...]"
):
    """The dashboard's window with its title withheld would pass the per-window check
    as untitled, so it is not listed, and the reply says in general terms that such
    windows never are, with no count; an app whose every title was withheld lists none."""
    _enable(keystone)
    route_through(monkeypatch, fake_backend, apps_macos)
    _mac_browser(monkeypatch, None, *others)
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert not out.startswith(ERROR_PREFIX), out
    assert "window_id 300" not in out and "(untitled)" not in out
    assert ("window_id 301" in out) == bool(others)
    assert out.endswith("\n" + UNLISTED_WINDOWS_NOTE) and "title could not be read" in out


#: Two long titles the window list shortens to the same text: the operator blocks the
#: word that only one of them holds, in the part the list left out.
_PLAN = "Quarterly plan for Pro…est of the team"
_PLAN_ALLOWED = "Quarterly plan for Project Mandarin and the rest of the team"
_PLAN_BLOCKED = "Quarterly plan for Project Tangerine and the rest of the team"
_CHROME = AppRef(name="Google Chrome", pid=600, bundle_id="com.google.Chrome", window_id=300)


#: In the answers of :func:`_accessibility`: the app does not answer for this window.
_HANGS = object()


def _accessibility(
    monkeypatch: pytest.MonkeyPatch, titles: "dict[int, object] | None", *, takes: float = 0.0
) -> list:
    """Accessibility's answer for each window, by id: the title it hands the window out
    with, ``None`` for a read the app did not answer in full, or :data:`_HANGS` for an app
    that does not answer. A window not named is handed out to nobody. An answer takes
    *takes* seconds and an app that hangs takes all the time its caller waits, on a clock
    that only these two move: the thread of an ask is run in place, so no test here
    depends on how fast this machine is. With ``None`` for *titles* main's own
    ``handed_out`` answers, over stand-ins at the FFI. Returns the asks made, in order."""
    clock, asked = ManualClock(), []
    clock.install(monkeypatch, apps_macos)

    def handed_out(pid: int, window_ids):
        (window_id,) = tuple(window_ids)
        clock.advance(takes)
        if window_id not in titles:
            return ()
        title = titles[window_id]
        return None if title is None else ((window_id, title),)

    class Ask:
        """The thread of one ask: its app answers in place, or not while the caller waits."""

        def __init__(self, *, target, args, **_how) -> None:
            self.pid, (self.window_id,) = args[1], args[2]
            self.hangs = titles is not None and titles.get(self.window_id) is _HANGS
            self.ask = lambda: target(*args)

        def start(self) -> None:
            asked.append((self.pid, self.window_id))
            if not self.hangs:
                self.ask()

        def join(self, timeout: float) -> None:
            if self.hangs:
                clock.advance(timeout)

    if titles is not None:
        monkeypatch.setattr(other_space_macos, "handed_out", handed_out)
    monkeypatch.setattr(apps_macos, "threading", SimpleNamespace(Thread=Ask))
    return asked


def _block_tangerine(monkeypatch: pytest.MonkeyPatch) -> None:
    """The operator blocks every window whose title holds "Tangerine"."""
    blocks = PolicyConfig(extra_denied_apps=("Tangerine",))
    monkeypatch.setattr(enable_state, "load_policy_config", lambda: blocks)


def test_macos_a_shortened_title_is_listed_by_its_full_title_and_keeps_the_lists(monkeypatch):
    """The window list put ``…`` for the middle of a long title. Accessibility gives the
    full one, with the app's name after it, and the policy allows it: the window is
    listed, and its row keeps the list's title."""
    _mac_browser(monkeypatch, "Inbox", _PLAN)
    asked = _accessibility(monkeypatch, {301: _PLAN_ALLOWED + " - Google Chrome"})
    _block_tangerine(monkeypatch)
    listed = apps_macos.list_windows(_CHROME)
    assert [(w.window_id, w.title) for w in listed] == [(300, "Inbox"), (301, _PLAN)]
    assert asked == [(600, 301)]


def test_macos_a_shortened_title_whose_full_title_is_blocked_is_not_listed(monkeypatch):
    """The word the operator blocks stands in the part the window list left out, so the
    list's title passes the policy and the full one does not: the window is not listed."""
    assert not policy.title_is_refused(_PLAN, PolicyConfig(extra_denied_apps=("Tangerine",)))
    _mac_browser(monkeypatch, "Inbox", _PLAN)
    _accessibility(monkeypatch, {301: _PLAN_BLOCKED + " - Google Chrome"})
    _block_tangerine(monkeypatch)
    assert [w.window_id for w in apps_macos.list_windows(_CHROME)] == [300]


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {301: None},
        {301: ""},
        {301: "Inbox - Google Chrome"},
        {301: "Notes for the rest of the team"},
        {301: _PLAN_ALLOWED[:40]},
    ],
    ids=["not-handed-out", "not-read", "no-title", "another-title", "another-start", "another-end"],
)
def test_macos_a_shortened_title_with_no_full_title_is_not_listed(monkeypatch, answer: dict):
    """What the list left out is known only from the full title. A window accessibility
    hands out to nobody (it closed since the list was read, it is past the windows the
    app lists, or this process holds no Accessibility grant), one the app did not answer
    for, one it gives no title, and one whose title is not the list's in full (the window
    shows another tab by now: another title, or one that only begins or only ends as the
    list's does) are not listed."""
    _mac_browser(monkeypatch, "Inbox", _PLAN)
    _accessibility(monkeypatch, answer)
    _block_tangerine(monkeypatch)
    assert [w.window_id for w in apps_macos.list_windows(_CHROME)] == [300]


def test_macos_a_title_that_is_only_the_mark_is_not_listed_without_a_full_title(monkeypatch):
    """The list kept no part of the title, so no title is its full form unless
    accessibility gives one: with none the window is left out, with one it is listed."""
    _mac_browser(monkeypatch, "…")
    answers: "dict[int, object]" = {300: ""}
    _accessibility(monkeypatch, answers)
    _block_tangerine(monkeypatch)
    assert apps_macos.list_windows(_CHROME) == ()
    answers[300] = _PLAN_ALLOWED
    assert [w.window_id for w in apps_macos.list_windows(_CHROME)] == [300]


def test_macos_a_title_that_is_not_shortened_asks_accessibility_nothing(monkeypatch):
    """A listing whose windows all have a title that is not shortened reads the window
    list alone: accessibility is not asked, and the policy is not read here (the
    dispatcher judges each row)."""
    _mac_browser(monkeypatch, "Inbox", "Hacker News")
    asked = _accessibility(monkeypatch, {})
    monkeypatch.setattr(
        enable_state, "load_policy_config", lambda: pytest.fail("the policy was read")
    )
    assert [w.window_id for w in apps_macos.list_windows(_CHROME)] == [300, 301]
    assert asked == []


def _named_by_accessibility(fakes: _Fakes, *windows: "tuple[str, int]") -> list:
    """The app's windows as accessibility names them, ``(title, id)`` each and the first
    one focused, staged at the FFI so that main's own ``handed_out`` and ``title_now``
    answer. Returns their elements."""
    fakes.hit.other_pid = _CHROME.pid
    elements = _stage_windows(fakes, [(title, window_id, False) for title, window_id in windows])
    fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = elements[0]
    return elements


@pytest.mark.parametrize(
    ("shown", "elsewhere", "named", "listed"),
    [
        (("Inbox", "", "Tangerine notes"), (), (("", 301),), [300, 302]),
        (("Inbox", ""), ("Tangerine notes",), (("", 301),), [300]),
        (("Inbox", ""), (), (("", 301), ("Tangerine notes", 777)), [300]),
        (("Inbox", ""), (_PLAN,), (("", 301),), [300]),
        (("Inbox", _PLAN, ""), (), ((_PLAN_BLOCKED, 301), ("", 302)), [300]),
        (("Inbox", _PLAN, ""), (), ((_PLAN_ALLOWED, 301), ("", 302)), [300, 301, 302]),
        (("Inbox", ""), ("Mandarin notes",), (("", 301), ("Mandarin plan", 777)), [300, 301]),
        (("Inbox", "", ""), (), (("", 301), ("", 302)), [300, 301, 302]),
    ],
    ids=[
        "refused-on-the-screen",
        "refused-on-another-space",
        "refused-in-neither-list",
        "shortened-on-another-space",
        "beside-a-shortened-one-refused",
        "beside-a-shortened-one-allowed",
        "allowed-everywhere",
        "none-refused",
    ],
)
def test_macos_a_window_without_a_title_is_judged_by_the_window_it_is_part_of(
    fakes: _Fakes, monkeypatch, shown: tuple, elsewhere: tuple, named: tuple, listed: list
):
    """A window without a title can be a part of another window of its app, as an alert
    is. Main's own ``handed_out`` and ``title_now`` answer here, over stand-ins at the
    FFI: such a window is part of a refused one that the window lists hold, on the screen
    or on another Space, and of one that is in neither list and that only accessibility
    names. It is left out then, and where a title beside it is not known, and listed
    otherwise. The driver hands over the windows with a title, for the
    dispatcher to judge."""
    _mac_browser(monkeypatch, *shown, elsewhere=elsewhere)
    _named_by_accessibility(fakes, *named)
    _accessibility(monkeypatch, None)
    _block_tangerine(monkeypatch)
    assert [w.window_id for w in apps_macos.list_windows(_CHROME)] == listed


@pytest.mark.parametrize(
    ("under", "listed"),
    [(301, [300, 301, 302]), (302, [301, 302])],
    ids=["on-an-allowed-window", "on-a-refused-window"],
)
def test_macos_a_sheet_without_a_title_is_judged_by_the_window_it_is_on(
    fakes: _Fakes, monkeypatch, under: int, listed: list
):
    """Main gives a sheet the title of the window it is on, again over stand-ins at the
    FFI. A sheet on an allowed window is listed while another window of its app is
    refused, and a sheet on the refused one is not."""
    _mac_browser(monkeypatch, "", "Mandarin notes", "Tangerine notes")
    sheet, *documents = _named_by_accessibility(
        fakes, ("", 300), ("Mandarin notes", 301), ("Tangerine notes", 302)
    )
    fakes.ax.attrs[(sheet, "AXRole")] = fakes.new_string("AXSheet")
    fakes.ax.attrs[(sheet, "AXParent")] = documents[under - 301]
    _accessibility(monkeypatch, None)
    _block_tangerine(monkeypatch)
    assert [w.window_id for w in apps_macos.list_windows(_CHROME)] == listed


@pytest.mark.parametrize(
    ("answer", "listed"),
    [
        ({}, [300]),
        ({301: None}, [300]),
        ({301: "Tangerine notes"}, [300]),
        ({301: ""}, [300, 301]),
        ({301: "Mandarin notes"}, [300, 301]),
    ],
    ids=["not-handed-out", "not-read", "a-refused-title", "no-title", "an-allowed-title"],
)
def test_macos_a_window_without_a_title_is_listed_by_what_accessibility_hands_out(
    monkeypatch, answer: dict, listed: list
):
    """One ask for the window. Handed out to nobody (no Accessibility grant, or past the
    windows the app lists), not answered in full, or handed out with a refused title,
    that of the window it is a part of: left out. Handed out with no title, as a part of
    no refused window, or with an allowed one, that of the window a sheet is on: listed."""
    _mac_browser(monkeypatch, "Inbox", "")
    asked = _accessibility(monkeypatch, answer)
    _block_tangerine(monkeypatch)
    assert [w.window_id for w in apps_macos.list_windows(_CHROME)] == listed
    assert asked == [(600, 301)]


def test_macos_a_window_without_a_title_and_a_shortened_one_share_the_listings_time(monkeypatch):
    """The asks of one listing share ``ASK_SECS``, for a window without a title as for a
    shortened one: the app hangs at the first, so it is not asked for the other and the
    listing costs one wait."""
    _mac_browser(monkeypatch, "", "Inbox", _PLAN)
    asked = _accessibility(monkeypatch, {300: _HANGS, 302: _HANGS})
    _block_tangerine(monkeypatch)
    started = apps_macos.time.monotonic()
    assert [w.window_id for w in apps_macos.list_windows(_CHROME)] == [301]
    assert asked == [(600, 300)]
    assert apps_macos.time.monotonic() - started == apps_macos.ASK_SECS, "one wait"


def test_macos_a_full_title_holds_the_lists_parts_in_the_lists_order(monkeypatch):
    """The parts the list kept stand in the full title in the list's order. A title that
    holds them in another order is another title, and the window is left out."""
    _mac_browser(monkeypatch, "Quar…Proj…team")
    _accessibility(monkeypatch, {300: "Quarterly team notes for Project Mandarin"})
    _block_tangerine(monkeypatch)
    assert apps_macos.list_windows(_CHROME) == ()


@pytest.mark.parametrize(
    "shortened",
    ["…and the rest of the team", "Quarterly plan for Pro…", "Quar…Proj…team"],
    ids=["start", "end", "twice"],
)
@pytest.mark.parametrize("full", [_PLAN_ALLOWED, _PLAN_BLOCKED], ids=["allowed", "blocked"])
def test_macos_a_title_shortened_at_its_start_or_end_is_judged_by_the_full_one(
    monkeypatch, shortened: str, full: str
):
    """Wherever the ``…`` stands, and however often, the full title decides."""
    _mac_browser(monkeypatch, shortened)
    _accessibility(monkeypatch, {300: full})
    _block_tangerine(monkeypatch)
    listed = [w.window_id for w in apps_macos.list_windows(_CHROME)]
    assert listed == ([300] if full is _PLAN_ALLOWED else [])


@pytest.mark.parametrize(
    ("shortened", "full"),
    [("Plan…Plan", "Plan"), ("Notes…ab…ab", "Notesab")],
    ids=["the-start-again", "a-part-again"],
)
def test_macos_a_full_title_holds_each_part_of_the_lists_title_once(monkeypatch, shortened, full):
    """The parts the list kept stand one after another in the full title. A title that holds
    a part once does not spell out a list title that holds it twice."""
    _mac_browser(monkeypatch, shortened)
    _accessibility(monkeypatch, {300: full})
    assert apps_macos.list_windows(_CHROME) == ()


@pytest.mark.parametrize(("list_form", "read_form"), [("NFD", "NFC"), ("NFC", "NFD")])
def test_macos_a_full_title_in_another_normal_form_spells_the_lists_out(
    monkeypatch, list_form: str, read_form: str
):
    """The window list and accessibility can give one title in two Unicode normal forms.
    The two are compared in one, so the window is listed, with the list's text as it is."""
    shortened = unicodedata.normalize(list_form, "Résumé for Pro…est of the team")
    full = unicodedata.normalize(read_form, "Résumé for Project Mandarin and the rest of the team")
    assert not full.startswith(shortened[:6])
    _mac_browser(monkeypatch, shortened)
    _accessibility(monkeypatch, {300: full})
    _block_tangerine(monkeypatch)
    assert [(w.window_id, w.title) for w in apps_macos.list_windows(_CHROME)] == [(300, shortened)]


@pytest.mark.parametrize(
    "first", [{300: _PLAN_BLOCKED}, {300: None}, {}], ids=["blocked", "not-read", "not-handed-out"]
)
def test_macos_two_shortened_windows_of_one_app_are_each_judged_by_their_own_title(
    monkeypatch, first: dict
):
    """The front one is left out, for its own title or for none. The app is still asked
    for the other, which is listed."""
    _mac_browser(monkeypatch, _PLAN, "Inbox", _PLAN)
    asked = _accessibility(monkeypatch, {**first, 302: _PLAN_ALLOWED})
    _block_tangerine(monkeypatch)
    assert [w.window_id for w in apps_macos.list_windows(_CHROME)] == [301, 302]
    assert asked == [(600, 300), (600, 302)]


def test_macos_an_app_that_does_not_answer_is_asked_for_one_shortened_window_only(monkeypatch):
    """The app hangs: the first ask ends at ``ASK_SECS`` with no answer, which uses the
    listing's time up, so the app is not asked for its next shortened window and the
    listing costs one wait. Both windows are left out; the one with a short title is
    listed."""
    _mac_browser(monkeypatch, _PLAN, "Inbox", _PLAN)
    asked = _accessibility(monkeypatch, {300: _HANGS, 302: _HANGS})
    _block_tangerine(monkeypatch)
    started = apps_macos.time.monotonic()
    assert [w.window_id for w in apps_macos.list_windows(_CHROME)] == [301]
    assert asked == [(600, 300)]
    assert apps_macos.time.monotonic() - started == apps_macos.ASK_SECS, "one wait"


def test_macos_an_app_that_answers_slowly_is_asked_no_more_once_the_time_is_over(monkeypatch):
    """Every ask of one listing shares ``ASK_SECS``: the app answers for two windows, each
    in more than half of it, so it is not asked for the third, which is left out."""
    slow = apps_macos.ASK_SECS * 0.75
    _mac_browser(monkeypatch, _PLAN, _PLAN, _PLAN)
    asked = _accessibility(monkeypatch, dict.fromkeys((300, 301, 302), _PLAN_ALLOWED), takes=slow)
    _block_tangerine(monkeypatch)
    assert [w.window_id for w in apps_macos.list_windows(_CHROME)] == [300, 301]
    assert asked == [(600, 300), (600, 301)]


def test_macos_the_dashboards_window_under_a_shortened_title_is_not_listed(
    keystone: Path, fake_backend, monkeypatch
):
    """The window list shortened the dashboard's tab title past the words the built-in
    rule knows it by. Its full title is the dashboard's, so it is left out, the other
    window is listed, and the closing note counts it with the titles not read."""
    shortened, full = "At…e pages - Personal", DASHBOARD_TITLES[3]
    _enable(keystone)
    route_through(monkeypatch, fake_backend, apps_macos)
    _mac_browser(monkeypatch, "Hacker News", shortened)
    _accessibility(monkeypatch, {301: full})
    assert not policy.title_is_refused(shortened, enable_state.load_policy_config())
    assert policy.title_is_refused(full, enable_state.load_policy_config())
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert not out.startswith(ERROR_PREFIX), out
    assert "window_id 300" in out and "window_id 301" not in out and shortened not in out
    assert out.endswith("\n" + UNLISTED_WINDOWS_NOTE) and "title could not be read" in out


@pytest.mark.parametrize("full", [_PLAN_ALLOWED, _PLAN_BLOCKED], ids=["allowed", "blocked"])
def test_macos_no_reply_lists_a_window_whose_full_title_the_operator_blocks(
    keystone: Path, fake_backend, monkeypatch, full: str
):
    """Through the dispatcher, with the operator's block on a word: the same shortened
    title is in the reply when its full title is allowed, and the window is not when the
    full title holds the word."""
    _enable(keystone, extra_denied_apps=["Tangerine"])
    route_through(monkeypatch, fake_backend, apps_macos)
    _mac_browser(monkeypatch, "Inbox", _PLAN)
    _accessibility(monkeypatch, {301: full + " - Google Chrome"})
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert not out.startswith(ERROR_PREFIX), out
    assert "window_id 300" in out and "Tangerine" not in out
    assert ("window_id 301" in out) == (full is _PLAN_ALLOWED)
    assert (_PLAN in out) == (full is _PLAN_ALLOWED)


@pytest.mark.parametrize(
    ("shown", "elsewhere", "answer"),
    [
        (("Hacker News", "Tangerine notes", ""), (), {302: "Tangerine notes"}),
        (("Hacker News", ""), ("Tangerine notes",), {301: "Tangerine notes"}),
        (("Hacker News", ""), (DASHBOARD_TITLES[0],), {301: DASHBOARD_TITLES[0]}),
        (("Hacker News", ""), (), {}),
    ],
    ids=[
        "refused-on-the-screen",
        "refused-on-another-space",
        "dashboard-on-another-space",
        "not-handed-out",
    ],
)
def test_macos_no_reply_lists_a_window_without_a_title_beside_a_refused_one(
    keystone: Path, fake_backend, monkeypatch, shown: tuple, elsewhere: tuple, answer: dict
):
    """Through the dispatcher, with accessibility's answer a stand-in: the window is handed
    out with the refused title of the window it is a part of, or to nobody. The reply
    holds the allowed window alone and counts one. The window without a title is not in
    it, and the reply ends with the note, which counts it with the blocked windows or
    with the titles that could not be read."""
    _enable(keystone, extra_denied_apps=["Tangerine"])
    route_through(monkeypatch, fake_backend, apps_macos)
    _mac_browser(monkeypatch, *shown, elsewhere=elsewhere)
    _accessibility(monkeypatch, answer)
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert out.startswith("1 on-screen window(s) of "), out
    assert "window_id 300" in out and "window_id 301" not in out and "window_id 302" not in out
    assert "(untitled)" not in out and "Tangerine" not in out
    assert out.endswith("\n" + UNLISTED_WINDOWS_NOTE) and "Windows blocked in" in out


def test_macos_a_reply_lists_a_window_without_a_title_of_an_app_with_no_refused_window(
    keystone: Path, fake_backend, monkeypatch
):
    """Through the dispatcher, with the operator's block on a word no window holds and
    accessibility handing the window out with no title: it is in the reply, as
    ``(untitled)``."""
    _enable(keystone, extra_denied_apps=["Tangerine"])
    route_through(monkeypatch, fake_backend, apps_macos)
    _mac_browser(monkeypatch, "Hacker News", "", elsewhere=("Mandarin notes",))
    _accessibility(monkeypatch, {301: ""})
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert out.startswith("2 on-screen window(s) of "), out
    assert "window_id 300" in out and "- window_id 301 (untitled)" in out


def _units(text: str) -> "list[int]":
    raw = text.encode("utf-16-le", "surrogatepass")
    return [int.from_bytes(raw[i : i + 2], "little") for i in range(0, len(raw), 2)]


@pytest.mark.skipif(sys.platform != "darwin", reason="builds real CoreFoundation strings")
@pytest.mark.parametrize(
    ("name", "title", "read"),
    [
        ("Agenda\x00Payroll", "Agenda", False),
        ("Agenda\x00", "Agenda", False),
        ("Agenda\x00\x00Payroll", "Agenda", False),
        ("\x00Payroll", "", False),
        ("\U0001f600 Payroll", "\U0001f600 Payroll", True),
        ("Cafe\u0301 menu", "Cafe\u0301 menu", True),
        ("", "", True),
        (None, "", False),
        ("Payroll \ud83d", "", False),
    ],
    ids=[
        "nul-after-prefix",
        "nul-last",
        "two-nuls",
        "nul-first",
        "surrogate-pair",
        "combining-mark",
        "empty",
        "absent",
        "unpaired-surrogate",
    ],
)
def test_a_real_window_name_is_read_only_when_all_of_it_decodes(name, title, read):
    """The real CoreFoundation decode ends at a NUL and fails on an unpaired surrogate,
    so only a text with every UTF-16 unit of the name is read; ``title`` keeps what the
    decode gives, as the other tools read it."""
    cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
    cf.CFStringCreateWithCharacters.restype = ctypes.c_void_p
    cf.CFStringCreateWithCharacters.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint16),
        ctypes.c_long,
    ]
    cf.CFDictionaryCreateMutable.restype = ctypes.c_void_p
    cf.CFDictionaryCreateMutable.argtypes = [ctypes.c_void_p, ctypes.c_long] + [ctypes.c_void_p] * 2
    cf.CFDictionarySetValue.argtypes = [ctypes.c_void_p] * 3
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    callbacks = [
        ctypes.addressof(ctypes.c_void_p.in_dll(cf, f"kCFTypeDictionary{kind}CallBacks"))
        for kind in ("Key", "Value")
    ]
    entry = cf.CFDictionaryCreateMutable(None, 0, *callbacks)
    if name is not None:
        units = _units(name)
        value = cf.CFStringCreateWithCharacters(
            None, (ctypes.c_uint16 * len(units))(*units), len(units)
        )
        with macos_ffi.cf_string(macos_ffi.CG_WINDOW_NAME) as key:
            cf.CFDictionarySetValue(entry, key, value)
        cf.CFRelease(value)
    try:
        read_back = macos_ffi._dict_text(ctypes.c_void_p(entry), macos_ffi.CG_WINDOW_NAME)
        assert read_back == (title, read)
    finally:
        cf.CFRelease(entry)
