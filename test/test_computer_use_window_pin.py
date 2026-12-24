"""Pinned windows (``window_id``): what a caller learns, and what an action reaches.

The cases pinned below:

* a window the target policy refuses answers like an id that names no window;
* an action whose pinned window closes as a result reports the action, not an error;
* keystrokes to a pinned macOS window need it to be the app's focused window right
  before they are posted, and the front-window check is repeated when the app
  reports no focused window;
* a refusal on a pinned macOS window recommends a route the pinned paths accept.

Zero native calls: the dispatcher cases run on the shipped fake backend, and the
platform cases monkeypatch ``macos_ffi`` and the macOS driver's helpers.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable

from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use import window_change
from kiro_crew.computer_use.backend import DriverResult
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_LIST_WINDOWS,
    TOOL_SCROLL,
    AppRef,
)
from kiro_crew.testing.fake_computer_use import (
    FAKE_CREDENTIAL_FIXTURE,
    FAKE_FILES_APP,
    FakeComputerUseBackend,
    FakeNode,
)

_HELPER_ID = 9101
_MAIN_ID = FAKE_FILES_APP.window_id


def _press_tree(title: str) -> FakeNode:
    """A one-button window whose title says which window a walk reached."""
    return FakeNode(
        role="AXWindow",
        title=title,
        frame=(0.0, 0.0, 900.0, 600.0),
        children=(FakeNode(role="AXButton", title=f"{title} button", actions=("AXPress",)),),
    )


def _stage_two_windows(fake: FakeComputerUseBackend) -> AppRef:
    """Put a helper window IN FRONT of Fake Files' main window; return the helper."""
    helper = replace(FAKE_FILES_APP, window_id=_HELPER_ID, window_title="Window")
    fake.apps = (helper,) + tuple(a for a in fake.apps if a.key != FAKE_FILES_APP.key)
    fake.extra_windows = {FAKE_FILES_APP.key: (FAKE_FILES_APP,)}
    fake.window_trees = {
        helper.window_key: _press_tree("Helper"),
        FAKE_FILES_APP.window_key: _press_tree("Main document"),
    }
    return helper


# ── a window the target policy refuses is not told apart from a missing one ──

_BANK_ID = 9102


def _stage_bank_window(fake: FakeComputerUseBackend) -> None:
    """Add a live sibling titled "My Bank statements" behind the main window."""
    _stage_two_windows(fake)
    bank = replace(FAKE_FILES_APP, window_id=_BANK_ID, window_title="My Bank statements")
    fake.extra_windows = {FAKE_FILES_APP.key: (FAKE_FILES_APP, bank)}
    fake.window_trees[bank.window_key] = _press_tree("Bank")


@pytest.mark.parametrize(
    "policy_args",
    [
        {"extra_denied_apps": ["My Bank"]},
        {"extra_denied_apps": ["My Bank"], "allowed_apps": ["Some Other App"]},
    ],
    ids=["app-allowed", "app-denied-too"],
)
@pytest.mark.parametrize(
    "tool,extra",
    [
        (TOOL_GET_STATE, {}),
        (TOOL_SCROLL, {"element_index": 0, "direction": "down"}),
    ],
    ids=["get_state", "scroll"],
)
def test_a_window_the_policy_refuses_answers_like_a_missing_window(
    keystone: Path, fake_backend, policy_args: dict, tool: str, extra: dict
):
    """``computer_list_windows`` hides window 9102, whose title an operator pattern
    denies. Naming it must answer exactly what naming the unused id 9103 answers, so
    probing ids cannot find the hidden window, whether or not the app itself passes."""
    _enable(keystone, **policy_args)
    _stage_bank_window(fake_backend)
    listing = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert f"window_id {_BANK_ID}" not in listing
    live = _dispatch(tool, app=FAKE_FILES_APP.name, window_id=_BANK_ID, **extra)
    missing = _dispatch(tool, app=FAKE_FILES_APP.name, window_id=_BANK_ID + 1, **extra)
    assert live.startswith(ERROR_PREFIX), live
    assert live.replace(str(_BANK_ID), "N") == missing.replace(str(_BANK_ID + 1), "N")
    if "allowed_apps" in policy_args:
        assert "allowed-apps" in live, live  # the app's own refusal
    else:
        assert "is not an on-screen window" in live, live
    assert not any(name in ("snapshot", "scroll") for name, _ in fake_backend.calls)


# ── an action that closes its pinned window reports the action ──

_DIALOG_ID = 9103


def _stage_dialog(fake: FakeComputerUseBackend) -> AppRef:
    """Add a confirmation dialog as a third window of Fake Files; return it."""
    _stage_two_windows(fake)
    dialog = replace(FAKE_FILES_APP, window_id=_DIALOG_ID, window_title="Delete?")
    fake.extra_windows = {FAKE_FILES_APP.key: (FAKE_FILES_APP, dialog)}
    fake.window_trees[dialog.window_key] = _press_tree("Delete")
    return dialog


def _list_app_windows(fake: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer ``app_windows`` from the staged windows, as the native drivers list them.

    The shipped fake answers it "unknown", which keeps ``window_change`` out of every
    other test; these tests need the read the macOS and Windows drivers make.
    """

    def app_windows(app: AppRef) -> DriverResult:
        return DriverResult(ok=True, apps=fake.extra_windows.get(app.key, ()))

    monkeypatch.setattr(fake, "app_windows", app_windows)


def _click_then(fake: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch, after) -> None:
    """Make the next click run *after* once the fake has recorded it."""

    def click(app, rec, req, *, budget=None):
        result = FakeComputerUseBackend.click(fake, app, rec, req, budget=budget)
        after()
        return result

    monkeypatch.setattr(fake, "click", click)


def test_an_action_that_closes_its_pinned_window_reports_the_action(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """The click on the dialog's button closes the dialog. The pinned dialog is the
    call's target, so ``window_change`` sees it leave the app's windows: the reply is
    the action's detail and ``WINDOW_CLOSED`` in place of the tree, and the dialog's
    cache entry is gone. An ``Error:`` reply would read as a refusal, and the model
    could repeat a destructive action that already ran."""
    _enable(keystone)
    dialog = _stage_dialog(fake_backend)
    _list_app_windows(fake_backend, monkeypatch)
    _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, window_id=_DIALOG_ID)

    def close_dialog():
        fake_backend.extra_windows = {FAKE_FILES_APP.key: (FAKE_FILES_APP,)}

    _click_then(fake_backend, monkeypatch, close_dialog)
    out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, window_id=_DIALOG_ID, element_index=1)
    assert not out.startswith(ERROR_PREFIX), out
    # No tree: there is none, and the line after the header says so.
    detail, _, body = out.partition("\n\nRefreshed state:\n")
    assert detail.startswith("pressed element 1"), out
    assert body == window_change.WINDOW_CLOSED, out
    names = [name for name, _ in fake_backend.calls]
    assert names.count("click") == 1
    # The closed window is not walked again after the action.
    assert "snapshot" not in names[names.index("click") :], names
    shared = cu_index.get_shared_index()
    assert shared.get(dialog.window_key, session_key=_SESSION) is None


def test_both_halves_of_the_closed_window_reply_are_redacted(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """The click's detail names the app, a label the desktop supplies, so it is
    redacted; the closed-window line is static and names nothing. The app is renamed,
    not added: its key is the bundle id, so the staged dialog still resolves."""
    _enable(keystone)
    _stage_dialog(fake_backend)
    _list_app_windows(fake_backend, monkeypatch)
    secret = f"Notes aws_secret_access_key={FAKE_CREDENTIAL_FIXTURE}"

    def renamed(windows):
        return tuple(replace(w, name=secret) if w.key == FAKE_FILES_APP.key else w for w in windows)

    fake_backend.apps = renamed(fake_backend.apps)
    fake_backend.extra_windows = {
        key: renamed(windows) for key, windows in fake_backend.extra_windows.items()
    }
    _dispatch(TOOL_GET_STATE, app=secret, window_id=_DIALOG_ID)

    def close_dialog():
        fake_backend.extra_windows = {FAKE_FILES_APP.key: renamed((FAKE_FILES_APP,))}

    _click_then(fake_backend, monkeypatch, close_dialog)
    out = _dispatch(TOOL_CLICK, app=secret, window_id=_DIALOG_ID, x=10, y=20)
    detail, note = out.split("\n\n")
    assert "click at (10, 20)" in detail and note.endswith(window_change.WINDOW_CLOSED), out
    assert FAKE_CREDENTIAL_FIXTURE not in out and "REDACTED" in detail, out


def test_a_failed_refresh_of_a_pinned_window_that_is_still_open_keeps_its_reason(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """Only a window missing from the app's window list is reported as closed. A
    refresh that fails while the window is still there is reported as any failed
    refresh is (``tools._refreshed``): the action's line, then the walk's reason."""
    _enable(keystone)
    _stage_dialog(fake_backend)
    _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, window_id=_DIALOG_ID)

    def fail_next_walk():
        fake_backend.force_error = "the walk failed"

    _click_then(fake_backend, monkeypatch, fail_next_walk)
    out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, window_id=_DIALOG_ID, element_index=1)
    assert not out.startswith(ERROR_PREFIX), out
    detail, body = out.split("\n\nRefreshed state:\n", 1)
    assert detail.startswith("pressed element 1"), out
    assert body == cu_tools.REFRESH_UNAVAILABLE.format(reason="the walk failed")
    assert window_change.WINDOW_CLOSED not in out


# ── keystrokes to a pinned macOS window need it focused right before posting ──

_PINNED_ID = 72


def _pinned_mac_app() -> AppRef:
    return replace(FAKE_FILES_APP, window_id=_PINNED_ID, pinned_window=True)


@pytest.fixture
def mac_keys(monkeypatch: pytest.MonkeyPatch):
    """The macOS keyboard path with every native call replaced.

    The addressed element resolves and takes focus, and ``state`` drives the two
    window checks: ``front`` answers each ``pinned_window_is_front`` call in turn
    (the pre-walk check first, then any posting-time repeat), and ``focus`` is what
    ``pinned_window_focus`` reports when the keystrokes are about to be posted.
    """
    from contextlib import contextmanager

    from kiro_crew.computer_use import apps_macos, macos_driver, macos_ffi, snapshot_macos

    state: dict = {"front": [True, True], "focus": snapshot_macos.FOCUS_ON_PINNED, "sent": []}

    @contextmanager
    def addressed(app, rec, budget):
        yield object()

    monkeypatch.setattr(macos_driver, "_addressed", addressed)
    monkeypatch.setattr(macos_ffi, "ax_set_true", lambda *a: macos_ffi.AX_ERR_SUCCESS)
    monkeypatch.setattr(macos_ffi, "post_text", lambda *a: state["sent"].append(a))
    monkeypatch.setattr(macos_ffi, "post_key", lambda *a, **_k: state["sent"].append(a))
    monkeypatch.setattr(
        apps_macos, "pinned_window_is_front", lambda pid, window_id: state["front"].pop(0)
    )
    monkeypatch.setattr(snapshot_macos, "pinned_window_focus", lambda app: state["focus"])
    return state


def _send_keys(verb: str):
    from kiro_crew.computer_use import macos_driver
    from kiro_crew.computer_use.types import ElementRec

    arg = "hello" if verb == "type_text" else "return"
    rec = ElementRec(index=3, role="AXTextField")
    return getattr(macos_driver.MacOSBackend(), verb)(_pinned_mac_app(), rec, arg)


@pytest.mark.parametrize("verb", ["type_text", "press_key"])
def test_keystrokes_are_refused_when_another_window_has_focus_at_posting_time(mac_keys, verb):
    """The pinned window was the front normal-layer window when the call began, but
    by the time the keystrokes are posted the app's focused window is another one (a
    floating panel that is key, or a sibling that came to the front during the
    addressing walk). Nothing is posted."""
    from kiro_crew.computer_use import snapshot_macos

    mac_keys["focus"] = snapshot_macos.FOCUS_ELSEWHERE
    result = _send_keys(verb)
    assert result.ok is False and f"window_id {_PINNED_ID}" in result.text
    assert mac_keys["sent"] == []


@pytest.mark.parametrize("verb", ["type_text", "press_key"])
def test_keystrokes_reach_a_pinned_window_that_is_focused_at_posting_time(mac_keys, verb):
    result = _send_keys(verb)
    assert result.ok is True, result.text
    assert len(mac_keys["sent"]) == 1


@pytest.mark.parametrize("verb", ["type_text", "press_key"])
def test_without_a_focused_window_the_front_check_is_repeated_before_posting(mac_keys, verb):
    """The app reports no focused window (common in the background). The pinned
    window was in front before the walk and a sibling is in front at posting time:
    refused. When it is still in front, the keystrokes are posted."""
    from kiro_crew.computer_use import snapshot_macos

    mac_keys["focus"] = snapshot_macos.FOCUS_UNKNOWN
    mac_keys["front"] = [True, False]
    result = _send_keys(verb)
    assert result.ok is False and f"window_id {_PINNED_ID}" in result.text
    assert mac_keys["sent"] == []
    mac_keys["front"] = [True, True]
    assert _send_keys(verb).ok is True
    assert len(mac_keys["sent"]) == 1


class _AxWindow:
    """An AX window with a CoreGraphics id, as ``_select_window`` reads it."""

    def __init__(self, window_id: int) -> None:
        self.window_id = window_id


@pytest.fixture
def ax_focused_window(monkeypatch: pytest.MonkeyPatch):
    """``pinned_window_focus`` over fake AX reads: the app's windows and its
    ``AXFocusedWindow`` come from ``state``; released references are recorded."""
    from contextlib import contextmanager

    from kiro_crew.computer_use import macos_ffi

    pinned, sibling = _AxWindow(_PINNED_ID), _AxWindow(_PINNED_ID + 1)
    state: dict = {
        "windows": [sibling, pinned],
        "focused": (pinned, macos_ffi.AX_ERR_SUCCESS),
        "released": [],
        "pinned": pinned,
        "sibling": sibling,
    }

    @contextmanager
    def application(pid):
        yield object()

    @contextmanager
    def owned(elem, attr):
        assert attr == "AXFocusedWindow"
        yield state["focused"]

    monkeypatch.setattr(macos_ffi, "ax_application", application)
    monkeypatch.setattr(macos_ffi, "ax_owned_attr", owned)
    monkeypatch.setattr(
        macos_ffi, "ax_retained_elements", lambda elem, name, *, limit=0: list(state["windows"])
    )
    monkeypatch.setattr(macos_ffi, "ax_window_id", lambda w: w.window_id)
    monkeypatch.setattr(macos_ffi, "same_element", lambda a, b: a is b)
    monkeypatch.setattr(macos_ffi, "release_all", lambda refs: state["released"].extend(refs))
    return state


def test_the_focus_read_tells_the_pinned_window_from_another_focused_window(ax_focused_window):
    from kiro_crew.computer_use import macos_ffi, snapshot_macos

    app = _pinned_mac_app()
    assert snapshot_macos.pinned_window_focus(app) == snapshot_macos.FOCUS_ON_PINNED
    assert ax_focused_window["pinned"] in ax_focused_window["released"]
    ax_focused_window["focused"] = (ax_focused_window["sibling"], macos_ffi.AX_ERR_SUCCESS)
    assert snapshot_macos.pinned_window_focus(app) == snapshot_macos.FOCUS_ELSEWHERE
    # The pinned window has left the accessibility tree: nothing to type into.
    ax_focused_window["windows"] = [ax_focused_window["sibling"]]
    assert snapshot_macos.pinned_window_focus(app) == snapshot_macos.FOCUS_ELSEWHERE


def test_the_focus_read_reports_unknown_when_the_app_names_no_focused_window(ax_focused_window):
    from kiro_crew.computer_use import macos_ffi, snapshot_macos

    app = _pinned_mac_app()
    ax_focused_window["focused"] = (None, macos_ffi.AX_ERR_SUCCESS)
    assert snapshot_macos.pinned_window_focus(app) == snapshot_macos.FOCUS_UNKNOWN
    ax_focused_window["focused"] = (None, macos_ffi.AX_ERR_SUCCESS - 1)
    assert snapshot_macos.pinned_window_focus(app) == snapshot_macos.FOCUS_UNKNOWN


# ── a refusal on a pinned window recommends a route the pinned paths accept ──

_OVER_SIBLING = (150.0, 150.0)
_OVER_OTHER_APP = (1100.0, 700.0)


@pytest.fixture
def mac_points(monkeypatch: pytest.MonkeyPatch):
    """Pinned window 72 of Fake Files with sibling 73 over its top-left corner and
    another application's window over its lower right. Posted events are recorded."""
    from kiro_crew.computer_use import macos_ffi

    pid = FAKE_FILES_APP.pid
    windows = [
        macos_ffi.WindowInfo(
            window_id=66,
            pid=pid + 1,
            owner_name="Other",
            title="Other app",
            layer=0,
            bounds=(1000.0, 600.0, 200.0, 200.0),
        ),
        macos_ffi.WindowInfo(
            window_id=73,
            pid=pid,
            owner_name="Fake Files",
            title="Sibling",
            layer=0,
            bounds=(100.0, 100.0, 300.0, 300.0),
        ),
        macos_ffi.WindowInfo(
            window_id=_PINNED_ID,
            pid=pid,
            owner_name="Fake Files",
            title="Main",
            layer=0,
            bounds=(0.0, 25.0, 1400.0, 900.0),
        ),
    ]
    posted: list = []
    monkeypatch.setattr(macos_ffi, "window_list", lambda: list(windows))
    for name in ("post_mouse_global", "post_mouse_drag_global", "post_mouse_click"):
        monkeypatch.setattr(macos_ffi, name, lambda *a, _n=name, **k: posted.append(_n))
    monkeypatch.setattr(macos_ffi, "post_mouse_drag", lambda *a, **k: posted.append("drag"))
    return posted


def _gesture(kind: str, method: str, point: "tuple[float, float]"):
    from kiro_crew.computer_use import macos_driver
    from kiro_crew.computer_use.types import ClickRequest, DragRequest

    backend, app = macos_driver.MacOSBackend(), _pinned_mac_app()
    if kind == "click":
        return backend.click(app, None, ClickRequest(method=method, point=point))
    end = (point[0] + 20.0, point[1] + 20.0)
    return backend.drag(app, DragRequest(start=point, end=end, method=method))


@pytest.mark.parametrize("kind", ["click", "drag"])
def test_a_point_a_sibling_covers_is_refused_on_both_routes(mac_points, kind):
    """Main holds every macOS point gesture to the window the call names, so a point
    sibling 73 covers is refused for pinned window 72 as a real-pointer gesture and as
    ``app_post`` alike, and nothing is posted: the pin adds no pointer rule."""
    from kiro_crew.computer_use.types import CLICK_METHOD_APP_POST, CLICK_METHOD_GLOBAL

    result = _gesture(kind, CLICK_METHOD_GLOBAL, _OVER_SIBLING)
    assert result.ok is False
    assert result.text.startswith("refusing a real-pointer action at (150, 150)"), result.text
    assert _gesture(kind, CLICK_METHOD_APP_POST, _OVER_SIBLING).ok is False
    assert mac_points == []


@pytest.mark.parametrize("kind", ["click", "drag"])
def test_a_real_pointer_refusal_under_another_app_recommends_app_post_which_works(mac_points, kind):
    """Another application covers the point, and the pinned window is its own app's
    top window there: the refusal recommends ``app_post``, and ``app_post`` is
    delivered."""
    from kiro_crew.computer_use.types import CLICK_METHOD_APP_POST, CLICK_METHOD_GLOBAL

    result = _gesture(kind, CLICK_METHOD_GLOBAL, _OVER_OTHER_APP)
    assert result.ok is False
    assert result.text.startswith("refusing a real-pointer action at (1100, 700)"), result.text
    assert "app_post" in result.text
    assert mac_points == []
    assert _gesture(kind, CLICK_METHOD_APP_POST, _OVER_OTHER_APP).ok is True
    assert len(mac_points) == 1


def test_the_pinned_keys_refusal_names_a_way_to_bring_the_window_to_the_front(mac_keys):
    from kiro_crew.computer_use import snapshot_macos
    from kiro_crew.computer_use.types import TOOL_PERFORM_ACTION, TOOL_SET_VALUE

    mac_keys["focus"] = snapshot_macos.FOCUS_ELSEWHERE
    text = _send_keys("type_text").text
    assert TOOL_SET_VALUE in text
    assert f"{TOOL_PERFORM_ACTION} action 'AXRaise'" in text
    assert "index 0" in text


def test_the_pinned_scroll_refusal_raises_the_window_before_recommending_a_key(monkeypatch):
    """A key reaches a pinned window only once it is the app's focused front window,
    so the scroll refusal does not offer ``press_key`` on its own."""
    from contextlib import contextmanager

    from kiro_crew.computer_use import macos_driver, macos_ffi
    from kiro_crew.computer_use.types import (
        SCROLL_DOWN,
        TOOL_PERFORM_ACTION,
        TOOL_PRESS_KEY,
        ElementRec,
    )

    @contextmanager
    def addressed(app, rec, budget):
        yield object()

    monkeypatch.setattr(macos_driver, "_addressed", addressed)
    monkeypatch.setattr(macos_driver, "_scroll_bar_for", lambda element, direction: None)
    monkeypatch.setattr(macos_ffi, "ax_perform", lambda el, action: macos_ffi.AX_ERR_SUCCESS - 1)
    monkeypatch.setattr(macos_driver, "_scroll_by_page_area", lambda *a, **k: None)
    monkeypatch.setattr(macos_ffi, "ax_frame", lambda el: (10.0, 20.0, 300.0, 200.0))
    monkeypatch.setattr(macos_ffi, "post_scroll", lambda *a, **k: None)
    rec = ElementRec(index=3, role="AXScrollArea")
    text = macos_driver.MacOSBackend().scroll(_pinned_mac_app(), rec, SCROLL_DOWN, 1).text
    raise_at = text.index(f"{TOOL_PERFORM_ACTION} action 'AXRaise'")
    assert raise_at < text.index(TOOL_PRESS_KEY)
    assert "without window_id" not in text
