"""Window listing on macOS: ``apps_macos.list_windows`` and the dispatcher over it.

The cases pinned below: every layer-0 window of the resolved process is listed, an
app-modal dialog first; the driver returns them; and a browser showing Kiro Crew's
own dashboard in any window lists none, while a window that only mentions the bot's
name is listed. For ``window_id``: a window is selected by id, a small dialog stays
selectable, a pinned window is never swapped for another, and a denied window anywhere
in the process refuses the whole process.

Zero native calls: ``macos_ffi`` is monkeypatched.
"""

from __future__ import annotations

import types
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from computer_use_window_list_helpers import DASHBOARD_TITLES, route_through
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable

from kiro_crew.computer_use import (
    apps_macos,
    enable_state,
    macos_driver,
    macos_ffi,
    policy,
    service,
    snapshot_macos,
)
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_LIST_WINDOWS,
    AppRef,
    ComputerUseError,
    PolicyConfig,
)
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP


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
    monkeypatch.setattr(macos_ffi, "window_list", lambda: list(windows))
    monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: apps_macos.AppIdentity())
    return windows


_NOTES = AppRef(name="Notes", pid=500, bundle_id="com.apple.Notes", window_id=71)


def test_macos_lists_every_layer_zero_window_of_the_process(mac_windows):
    listed = apps_macos.list_windows(_NOTES)
    assert [w.window_id for w in listed] == [71, 72]
    assert listed[0].bounds == (10.0, 10.0, 66.0, 20.0)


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
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "")
    assert [w.window_id for w in apps_macos.list_windows(_NOTES)] == [70, 71, 72]
    assert apps_macos.list_windows(replace(_NOTES, pid=502)) == ()
    assert [app.window_id for app in apps_macos.list_apps() if app.pid == 500] == [70]


def test_the_macos_driver_returns_the_process_windows(mac_windows):
    result = macos_driver.MacOSBackend().list_windows(_NOTES)
    assert result.ok is True, result.text
    assert [w.window_id for w in result.windows] == [71, 72]


def _mac_browser(monkeypatch: pytest.MonkeyPatch, *titles: str) -> None:
    windows = [
        macos_ffi.WindowInfo(
            window_id=300 + i,
            pid=600,
            owner_name="Google Chrome",
            title=title,
            layer=0,
            bounds=(0.0, 0.0, 800.0, 600.0),
        )
        for i, title in enumerate(titles)
    ]
    monkeypatch.setattr(macos_ffi, "window_list", lambda: list(windows))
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


@pytest.mark.parametrize("dashboard", DASHBOARD_TITLES)
@pytest.mark.parametrize("front", [True, False])
def test_macos_a_window_id_cannot_reach_a_browser_showing_the_dashboard(
    keystone: Path, fake_backend, monkeypatch, dashboard: str, front: bool
):
    """Naming the browser's ordinary window by ``window_id`` is refused like naming the
    browser, for the default dashboard title and for each shape of a bot renamed
    "Atlas": macOS delivers input per process, so the dashboard in any window of it
    refuses every window. Nothing is walked and nothing is clicked."""
    _enable(keystone)
    route_through(monkeypatch, fake_backend, apps_macos)
    titles = (dashboard, "Hacker News") if front else ("Hacker News", dashboard)
    _mac_browser(monkeypatch, *titles)
    ordinary = 300 + titles.index("Hacker News")
    for tool, extra in ((TOOL_GET_STATE, {}), (TOOL_CLICK, {"element_index": 0})):
        out = _dispatch(tool, app="Google Chrome", window_id=ordinary, **extra)
        assert out.startswith(ERROR_PREFIX), (tool, out)
        assert "blocked target" in out, (tool, out)
    assert not any(name in ("snapshot", "click") for name, _ in fake_backend.calls)


# ── window_id: macOS ──


def test_macos_selects_the_main_window_by_id(mac_windows):
    chosen = apps_macos.resolve_window(_NOTES, 72)
    assert chosen.window_id == 72 and chosen.window_title == "All on My Mac"
    assert chosen.pinned_window is True
    assert chosen.pid == 500 and chosen.bundle_id == "com.apple.Notes"


def test_macos_keeps_a_small_dialog_selectable(mac_windows):
    assert apps_macos.resolve_window(_NOTES, 71).window_id == 71


@pytest.mark.parametrize("window_id", [99, 80])
def test_macos_refuses_a_window_that_is_gone_or_another_process(mac_windows, window_id):
    """80 is a live window, but of pid 501: a recycled id must not cross processes."""
    with pytest.raises(ComputerUseError, match=TOOL_LIST_WINDOWS):
        apps_macos.resolve_window(_NOTES, window_id)


def test_macos_a_denied_sibling_refuses_the_whole_process(monkeypatch):
    """Input is per pid on macOS, so selecting an innocuous window of a browser that
    also hosts Kiro Crew's dashboard must still be refused."""
    windows = [
        _mac_win(1, 637, "Inbox"),
        _mac_win(2, 637, "Kiro Crew - Settings"),
    ]
    monkeypatch.setattr(macos_ffi, "window_list", lambda: list(windows))
    chrome = AppRef(name="Google Chrome", pid=637, bundle_id="com.google.Chrome", window_id=1)
    picked = apps_macos.resolve_window(chrome, 1)
    assert policy.check_app(picked, PolicyConfig()) is not None


def test_an_app_post_click_on_a_pinned_window_is_held_to_that_window(monkeypatch):
    """A point gesture is held to the window the call names, pinned or not, so a pinned
    window adds no pointer rule of its own: the pinned id is the one the rect and the
    covering-window reads get, and a sibling of the same app over the point refuses the
    click with nothing posted."""
    from kiro_crew.computer_use import macos_driver, pointer_toolkit_macos
    from kiro_crew.computer_use.types import CLICK_METHOD_APP_POST, ClickRequest

    posted: list = []
    asked: list = []
    monkeypatch.setattr(macos_ffi, "post_mouse_click", lambda *a, **k: posted.append(a))
    monkeypatch.setattr(pointer_toolkit_macos, "pointer_toolkit", lambda *_: None)

    def bounds(window_id, pid):
        asked.append(("bounds", window_id))
        return (0.0, 25.0, 1200.0, 800.0)

    def above(pid, window_id, points):
        asked.append(("above", window_id))
        return apps_macos.PointVerdict(False, "'Sibling' is on top there", (150.0, 150.0))

    monkeypatch.setattr(apps_macos, "window_bounds", bounds)
    monkeypatch.setattr(apps_macos, "window_above_target", above)
    pinned = replace(FAKE_FILES_APP, window_id=72, pinned_window=True)
    req = ClickRequest(method=CLICK_METHOD_APP_POST, point=(150.0, 150.0))
    result = macos_driver.MacOSBackend().click(pinned, None, req)
    assert result.ok is False and "Sibling" in result.text, result.text
    assert posted == []
    assert asked and all(window_id == 72 for _read, window_id in asked), asked


def test_a_pinned_scroll_does_not_fall_back_to_a_process_wide_wheel_event(monkeypatch):
    """The wheel fallback carries no window, so the app may scroll a sibling while
    the reply refreshes the pinned window. Refused when pinned; kept when not."""
    from kiro_crew.computer_use import macos_driver
    from kiro_crew.computer_use.types import SCROLL_DOWN, ElementRec

    @contextmanager
    def _element(app, rec, budget):
        yield object()

    wheels: list = []
    monkeypatch.setattr(macos_driver, "_addressed", _element)
    monkeypatch.setattr(macos_driver, "_scroll_bar_for", lambda element, direction: None)
    monkeypatch.setattr(macos_ffi, "ax_perform", lambda el, action: macos_ffi.AX_ERR_SUCCESS - 1)
    monkeypatch.setattr(macos_driver, "_scroll_by_page_area", lambda *a, **k: None)
    monkeypatch.setattr(macos_ffi, "ax_frame", lambda el: (10.0, 20.0, 300.0, 200.0))
    monkeypatch.setattr(macos_ffi, "post_scroll", lambda *a, **k: wheels.append(a))
    rec = ElementRec(index=3, role="AXScrollArea")
    pinned = replace(FAKE_FILES_APP, window_id=72, pinned_window=True)
    result = macos_driver.MacOSBackend().scroll(pinned, rec, SCROLL_DOWN, 1)
    assert result.ok is False and "window_id 72" in result.text
    assert wheels == []
    unpinned = replace(FAKE_FILES_APP, window_id=72)
    assert macos_driver.MacOSBackend().scroll(unpinned, rec, SCROLL_DOWN, 1).ok is True
    assert len(wheels) == 1


@pytest.mark.parametrize("verb", ["type_text", "press_key"])
def test_keystrokes_to_a_pinned_background_window_are_refused(monkeypatch, verb):
    """Keystrokes are posted to the process and land in its front window, so a
    pinned background window would forward them to a sibling the target policy
    never judged (possibly one an operator pattern denies). Refused before any
    focus change or keystroke; delivered when the pinned window is in front."""
    from kiro_crew.computer_use import apps_macos, macos_driver

    sent: list = []
    focused: list = []
    monkeypatch.setattr(macos_ffi, "post_text", lambda *a: sent.append(a))
    monkeypatch.setattr(macos_ffi, "post_key", lambda *a, **_k: sent.append(a))
    monkeypatch.setattr(macos_ffi, "ax_set_true", lambda *a: focused.append(a))
    front = {"id": 11}
    monkeypatch.setattr(
        apps_macos, "pinned_window_is_front", lambda pid, window_id: window_id == front["id"]
    )
    # The app reports no focused window, so the posting-time check repeats the
    # front-window check this test drives.
    monkeypatch.setattr(
        snapshot_macos, "pinned_window_focus", lambda app: snapshot_macos.FOCUS_UNKNOWN
    )
    arg = "hello" if verb == "type_text" else "return"
    pinned = replace(FAKE_FILES_APP, window_id=72, pinned_window=True)
    result = getattr(macos_driver.MacOSBackend(), verb)(pinned, None, arg)
    assert result.ok is False and "window_id 72" in result.text
    assert sent == [] and focused == []
    front["id"] = 72
    assert getattr(macos_driver.MacOSBackend(), verb)(pinned, None, arg).ok is True
    assert len(sent) == 1


def test_the_front_window_check_reads_the_first_normal_layer_window_of_the_pid(monkeypatch):
    from kiro_crew.computer_use import apps_macos

    class _Info:
        def __init__(self, pid, window_id, layer):
            self.pid, self.window_id, self.layer = pid, window_id, layer

    normal = macos_ffi.CG_WINDOW_LAYER_NORMAL
    windows = [
        _Info(9, 1, normal),
        _Info(5, 30, normal + 3),
        _Info(5, 11, normal),
        _Info(5, 72, normal),
    ]
    monkeypatch.setattr(macos_ffi, "window_list", lambda: windows)
    assert apps_macos.pinned_window_is_front(5, 11) is True
    assert apps_macos.pinned_window_is_front(5, 72) is False

    def _boom():
        raise OSError("window server")

    monkeypatch.setattr(macos_ffi, "window_list", _boom)
    assert apps_macos.pinned_window_is_front(5, 11) is False


class _AxWin:
    def __init__(self, window_id: int, title: str = "", main: bool = False) -> None:
        self.window_id, self.title, self.main = window_id, title, main


@pytest.fixture
def ax(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(macos_ffi, "ax_window_id", lambda w: w.window_id)
    monkeypatch.setattr(macos_ffi, "ax_str", lambda w, attr: w.title)
    monkeypatch.setattr(macos_ffi, "ax_bool", lambda w, attr, default=False: w.main)


def test_a_pinned_window_missing_from_the_ax_tree_is_not_substituted(ax):
    windows = [_AxWin(71, "Window", main=False), _AxWin(73, "Other", main=True)]
    assert snapshot_macos._select_window(windows, 72, "All on My Mac", pinned=True) is None
    # Main's walk stays on the named window too once the windows report ids.
    assert snapshot_macos._select_window(windows, 72, "", pinned=False) is None


def test_a_pinned_window_is_not_found_by_title_once_window_ids_answer(ax, monkeypatch):
    """The id symbol answers for the app's windows and none is 72, so 72 is not in the
    accessibility tree. Sibling 73's title starts like 72's, and the window list shows
    72 alone with that title (73 is off screen), so only the known ids refuse it."""
    _cg_windows(monkeypatch, (72, "Document A"))
    windows = [_AxWin(73, "Document A (copy)")]
    assert snapshot_macos._select_window(windows, 72, "Document A", pinned=True, pid=5) is None


def test_the_chromium_re_walk_does_not_substitute_a_pinned_window(ax, monkeypatch):
    """After ``AXEnhancedUserInterface`` the browser window is found again. A pinned
    window that is gone by then is not swapped for the browser's main window: the
    re-walk finds nothing, and the caller keeps the walk it already had."""
    windows = [_AxWin(71, "Strip"), _AxWin(73, "Main page", main=True)]
    walked: list = []
    monkeypatch.setattr(
        macos_ffi, "ax_retained_elements", lambda elem, name, *, limit=0: list(windows)
    )
    monkeypatch.setattr(macos_ffi, "same_element", lambda a, b: a is b)
    monkeypatch.setattr(macos_ffi, "release_all", lambda refs: None)
    monkeypatch.setattr(macos_ffi, "ax_set_true", lambda elem, attr: macos_ffi.AX_ERR_SUCCESS)
    monkeypatch.setattr(snapshot_macos, "_browser_process", lambda pid: (pid, "start-1"))
    monkeypatch.setattr(snapshot_macos, "_window_bounds", lambda window: None)
    monkeypatch.setattr(
        snapshot_macos,
        "_walk",
        lambda window, req, **_: walked.append(window) or ((), snapshot_macos.WalkStats(), None),
    )
    monkeypatch.setattr(snapshot_macos, "time", ManualClock())
    chrome = AppRef(
        name="Google Chrome",
        pid=4242,
        bundle_id="com.google.Chrome",
        window_id=72,
        window_title="Gone",
        pinned_window=True,
    )
    req = service.snapshot_request()
    assert snapshot_macos._expose_chromium_web_content(object(), chrome, req) is None
    assert walked == []


def test_the_electron_retry_does_not_substitute_a_pinned_window(ax, monkeypatch):
    """The ``AXManualAccessibility`` retry selects the window again on every poll. A
    pinned window that is not in the tree is not swapped for the app's main window:
    no poll walks anything, and the retry returns no window."""
    windows = [_AxWin(71, "Strip"), _AxWin(73, "Main page", main=True)]
    walked: list = []
    monkeypatch.setattr(
        macos_ffi, "ax_retained_elements", lambda elem, name, *, limit=0: list(windows)
    )
    monkeypatch.setattr(macos_ffi, "same_element", lambda a, b: a is b)
    monkeypatch.setattr(macos_ffi, "release_all", lambda refs: None)
    monkeypatch.setattr(macos_ffi, "ax_set_true", lambda elem, attr: macos_ffi.AX_ERR_SUCCESS)
    monkeypatch.setattr(snapshot_macos, "_window_bounds", lambda window: None)
    monkeypatch.setattr(
        snapshot_macos,
        "_walk",
        lambda window, req, **_: walked.append(window) or ((), snapshot_macos.WalkStats(), None),
    )
    monkeypatch.setattr(snapshot_macos, "time", ManualClock())
    pinned = replace(FAKE_FILES_APP, window_id=72, window_title="Gone", pinned_window=True)
    window, _err, elements, _stats = snapshot_macos._retry_with_manual_accessibility(
        object(), pinned, service.snapshot_request(), macos_ffi.AX_ERR_CANNOT_COMPLETE
    )
    assert window is None and elements == ()
    assert walked == []


def _cg_windows(monkeypatch: pytest.MonkeyPatch, *infos: "tuple[int, str]", pid: int = 5):
    rows = [
        types.SimpleNamespace(
            pid=pid, window_id=wid, title=title, layer=macos_ffi.CG_WINDOW_LAYER_NORMAL
        )
        for wid, title in infos
    ]
    monkeypatch.setattr(macos_ffi, "window_list", lambda: rows)


def test_a_pinned_window_falls_back_to_its_title_only_without_window_ids(ax, monkeypatch):
    """When the private id symbol answers 0 for every window, the title prefix is the
    only correlation left; AXMain and the first window are still never used."""
    _cg_windows(monkeypatch, (71, "Other"), (72, "All on My Mac"))
    windows = [_AxWin(0, "Other", main=True), _AxWin(0, "All on My Mac – 6 notes")]
    chosen = snapshot_macos._select_window(windows, 72, "All on My Mac", pinned=True, pid=5)
    assert chosen is windows[1]
    assert snapshot_macos._select_window(windows, 72, "Nothing", pinned=True, pid=5) is None


def test_a_pinned_title_fallback_does_not_reach_a_sibling_after_the_window_closes(ax, monkeypatch):
    """Window 72 "Document A" closes between the window-list read and the AX walk.
    The only AX title left that starts with "Document A" is a sibling the target
    policy never checked, so the fallback must refuse instead of walking it."""
    _cg_windows(monkeypatch, (73, "Document A private"))
    windows = [_AxWin(0, "Document A private")]
    assert snapshot_macos._select_window(windows, 72, "Document A", pinned=True, pid=5) is None


def test_a_pinned_title_fallback_refuses_a_prefix_two_live_windows_share(ax, monkeypatch):
    """Both windows are live, but the AX tree only exposes one. The CoreGraphics list
    shows the prefix is not unique, so the AX match cannot be trusted to be 72."""
    _cg_windows(monkeypatch, (72, "Document A"), (73, "Document A private"))
    windows = [_AxWin(0, "Document A private")]
    assert snapshot_macos._select_window(windows, 72, "Document A", pinned=True, pid=5) is None


def test_a_pinned_title_fallback_refuses_when_the_pinned_window_was_retitled(ax, monkeypatch):
    """Window 72 is still live but now reads "Document B", so the one window left
    with the old prefix is sibling 73. The sole match has to be 72 itself."""
    _cg_windows(monkeypatch, (72, "Document B"), (73, "Document A private"))
    windows = [_AxWin(0, "Document B"), _AxWin(0, "Document A private")]
    assert snapshot_macos._select_window(windows, 72, "Document A", pinned=True, pid=5) is None


def test_a_pinned_window_past_the_default_inspection_cap_is_found(ax, monkeypatch):
    """``computer_list_windows`` lists every window, so a pinned id beyond the first
    ``MAX_WINDOWS_TO_INSPECT`` AX windows must still be selected; the unpinned default
    keeps its bounded scan."""
    count = snapshot_macos.MAX_WINDOWS_TO_INSPECT + 1
    windows = [_AxWin(1000 + i, f"Document {i}") for i in range(count)]
    released: list = []

    def retained(elem, name, *, limit=0):
        return list(windows if limit <= 0 else windows[:limit])

    monkeypatch.setattr(macos_ffi, "ax_retained_elements", retained)
    monkeypatch.setattr(macos_ffi, "same_element", lambda a, b: a is b)
    monkeypatch.setattr(macos_ffi, "release_all", lambda refs: released.extend(refs))
    target = windows[-1]
    chosen, err = snapshot_macos._frontmost_window(
        object(), window_id=target.window_id, window_title="", pinned=True
    )
    assert chosen is target and err == macos_ffi.AX_ERR_SUCCESS
    assert target not in released and len(released) == count - 1
    released.clear()
    unpinned, _ = snapshot_macos._frontmost_window(
        object(), window_id=target.window_id, window_title="", pinned=False
    )
    assert unpinned is not target


def test_a_pinned_title_shared_by_two_windows_selects_neither(ax, monkeypatch):
    """Without window ids, two windows with the same title cannot be told apart, so
    a pinned selection is refused rather than handed the first one. The window list
    shows 72 alone with that title (the twin is off screen), so it would confirm the
    title: only the two matches in the accessibility tree refuse it."""
    _cg_windows(monkeypatch, (72, "Untitled document 1"))
    windows = [_AxWin(0, "Untitled document 1"), _AxWin(0, "Untitled document 1")]
    assert (
        snapshot_macos._select_window(windows, 72, "Untitled document", pinned=True, pid=5) is None
    )
    assert (
        snapshot_macos._select_window(windows, 72, "Untitled document", pinned=False) is windows[0]
    )


class _AxElem:
    def __init__(self, owner: object) -> None:
        self.owner = owner


@pytest.fixture
def ax_focus(monkeypatch: pytest.MonkeyPatch):
    @contextmanager
    def owned(elem, attr):
        yield (elem.owner, macos_ffi.AX_ERR_SUCCESS if elem.owner is not None else -25205)

    monkeypatch.setattr(macos_ffi, "ax_owned_attr", owned)
    monkeypatch.setattr(macos_ffi, "same_element", lambda a, b: a is b)
    monkeypatch.setattr(snapshot_macos, "_selected_text", lambda focused, text_limit: "secret")


def test_a_pinned_snapshot_reports_no_selection_from_a_sibling_window(ax_focus):
    """The app's focused element sits in a sibling (possibly one the operator denies):
    a pinned snapshot of another window must not relay that sibling's selection."""
    chosen, sibling = object(), object()
    assert (
        snapshot_macos._window_selection(_AxElem(sibling), chosen, pinned=True, text_limit=50) == ""
    )
    assert snapshot_macos._window_selection(_AxElem(None), chosen, pinned=True, text_limit=50) == ""
    assert (
        snapshot_macos._window_selection(_AxElem(chosen), chosen, pinned=True, text_limit=50)
        == "secret"
    )
    # The unpinned default window keeps reporting the app's selection.
    assert (
        snapshot_macos._window_selection(_AxElem(sibling), chosen, pinned=False, text_limit=50)
        == "secret"
    )
