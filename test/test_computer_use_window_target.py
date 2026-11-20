"""Window listing: ``computer_list_windows``.

``apps_macos.list_apps`` collapses an app to its frontmost titled window, so a small
helper window with a generic title (a 66x20 window titled "Window") can win the
collapse and hide the app's other windows from the model. This tool lists them.

The cases pinned below:

* an auxiliary window in front of the main one: both are listed, front to back;
* the target policy refuses a denied app before listing, and hides a denied window;
* the reply goes through the observation ceiling and the redaction pass;
* every listing ends with a static note that windows can be left out, each field is
  redacted before it is clipped, and a driver failure is an error, not an empty
  listing;
* the class table carries ``mutate`` for the tool, and a call with no read-only ACP
  kind is not auto-approved, which the ACP kind decides whatever the class;
* each platform lists only the windows of the resolved application, through both
  drivers, and on Windows a listed title passed as ``app`` can reach another window
  or another application when names and titles overlap.

Zero native calls: the dispatcher cases run on the shipped fake backend, and the
platform cases monkeypatch ``macos_ffi`` / ``windows_ffi``.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable

from kiro_crew.computer_use import (
    apps_macos,
    apps_windows,
    enable_state,
    gate,
    macos_driver,
    macos_ffi,
    render,
    tools,
    windows_driver,
)
from kiro_crew.computer_use import windows_ffi as win_ffi
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    MUTATING_TOOLS,
    READ_ONLY_TOOLS,
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_LIST_APPS,
    TOOL_LIST_WINDOWS,
    UNLISTED_WINDOWS_NOTE,
    AppRef,
    DriverResult,
    WindowRef,
)
from kiro_crew.hooks import TOOL_ALLOW, TOOL_AUTO_APPROVE, HookManager, _cu_read_only_auto_approve
from kiro_crew.platform.governance_parts.tool_calls import (
    CU_CLASS_MUTATE,
    CU_CLASS_OBSERVE,
    computer_use_action_classes,
)
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeComputerUseBackend
from kiro_crew.testing.synthetic_credentials import github_classic

# A tiny helper window listed BEFORE the real document window.
_HELPER_ID = 9101
_MAIN_ID = FAKE_FILES_APP.window_id


def _stage_two_windows(fake: FakeComputerUseBackend) -> AppRef:
    """Put a helper window IN FRONT of Fake Files' main window; return the helper."""
    helper = replace(FAKE_FILES_APP, window_id=_HELPER_ID, window_title="Window")
    # The helper is the app's DEFAULT window (the one ``resolve_app`` returns), so the
    # document window is reachable only through the listing.
    fake.apps = (helper,) + tuple(a for a in fake.apps if a.key != FAKE_FILES_APP.key)
    fake.extra_windows = {FAKE_FILES_APP.key: (FAKE_FILES_APP,)}
    return helper


# ── dispatcher ──


def test_list_windows_shows_every_window_with_its_id(keystone: Path, fake_backend):
    _enable(keystone)
    _stage_two_windows(fake_backend)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert f"window_id {_HELPER_ID}" in out
    assert f"window_id {_MAIN_ID}" in out
    # The helper is listed first: front to back, the order the window server reports.
    assert out.index(f"window_id {_HELPER_ID}") < out.index(f"window_id {_MAIN_ID}")


def test_list_windows_of_a_denied_app_is_refused(keystone: Path, fake_backend):
    """The target policy runs on the resolved app before its windows are listed."""
    _enable(keystone, extra_denied_apps=[FAKE_FILES_APP.bundle_id])
    _stage_two_windows(fake_backend)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert out.startswith(ERROR_PREFIX)
    assert not any(name == "list_windows" for name, _ in fake_backend.calls)


def test_list_windows_hides_a_window_whose_title_the_operator_denies(keystone: Path, fake_backend):
    """``extra_denied_apps`` matches window titles, so a sibling whose title it denies
    stays out of the listing exactly as ``computer_list_apps`` keeps it out, even
    though the resolved (default) window passes the policy."""
    _enable(keystone, extra_denied_apps=[FAKE_FILES_APP.window_title])
    _stage_two_windows(fake_backend)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert f"window_id {_HELPER_ID}" in out
    assert f"window_id {_MAIN_ID}" not in out
    assert FAKE_FILES_APP.window_title not in out


def test_list_windows_hides_a_kiro_crew_window_of_the_app(keystone: Path, fake_backend):
    """The built-in floor applies per window too: a sibling showing Kiro Crew's own
    dashboard is left out of the listing with no operator pattern configured."""
    _enable(keystone)
    _stage_two_windows(fake_backend)
    own = replace(FAKE_FILES_APP, window_id=9102, window_title="Kiro Crew dashboard")
    fake_backend.extra_windows = {FAKE_FILES_APP.key: (FAKE_FILES_APP, own)}
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert f"window_id {_MAIN_ID}" in out
    assert "window_id 9102" not in out
    assert "Kiro Crew" not in out


def test_list_windows_of_an_app_showing_kiro_crew_is_refused(keystone: Path, fake_backend):
    """When the resolved window is Kiro Crew's own, the target policy refuses before
    any window of that process is listed."""
    _enable(keystone)
    own = replace(FAKE_FILES_APP, window_title="Kiro Crew")
    fake_backend.apps = (own,) + tuple(a for a in fake_backend.apps if a.key != own.key)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert out.startswith(ERROR_PREFIX)
    assert not any(name == "list_windows" for name, _ in fake_backend.calls)


def test_list_windows_of_an_unknown_app_is_refused(keystone: Path, fake_backend):
    _enable(keystone)
    out = _dispatch(TOOL_LIST_WINDOWS, app="No Such App")
    assert out.startswith(ERROR_PREFIX)
    assert not any(name == "list_windows" for name, _ in fake_backend.calls)


def test_list_windows_requires_an_app(keystone: Path, fake_backend):
    _enable(keystone)
    assert _dispatch(TOOL_LIST_WINDOWS).startswith(ERROR_PREFIX)


def test_an_app_with_no_listed_window_renders_an_empty_listing():
    """The renderer's answer for an app with no window left: a header, no window line,
    and the note that windows can be left out, so it does not read as an app whose
    windows all closed."""
    out = render.render_windows(FAKE_FILES_APP, ())
    assert out.startswith("0 on-screen window(s)")
    assert "window_id" not in out
    assert out.endswith("\n" + UNLISTED_WINDOWS_NOTE)


@pytest.mark.parametrize("deny_sibling", [False, True], ids=["none-left-out", "one-left-out"])
def test_every_window_listing_ends_with_the_unlisted_note(
    keystone: Path, fake_backend, deny_sibling: bool
):
    """The listing leaves out each window the target policy refuses, so it ends with a
    note saying so. The note is the same whether or not a window was left out: it
    names no hidden window and counts none."""
    denied = [FAKE_FILES_APP.window_title] if deny_sibling else []
    _enable(keystone, extra_denied_apps=denied)
    _stage_two_windows(fake_backend)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert (f"window_id {_MAIN_ID}" in out) is not deny_sibling
    assert out.endswith("\n" + UNLISTED_WINDOWS_NOTE)
    assert out.count(UNLISTED_WINDOWS_NOTE) == 1
    assert not any(ch.isdigit() for ch in UNLISTED_WINDOWS_NOTE)


def test_a_driver_failure_while_listing_is_an_error_not_an_empty_listing(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """A driver that fails to enumerate the windows gives an ``Error:`` reply. Read as
    an empty result instead, the failure would say the app has no window, which the
    model cannot tell from the truth."""
    _enable(keystone)
    resolve = fake_backend.resolve_app

    def resolve_then_fail(query: str) -> DriverResult:
        result = resolve(query)
        fake_backend.force_error = "the window server refused"
        return result

    monkeypatch.setattr(fake_backend, "resolve_app", resolve_then_fail)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert out.startswith(ERROR_PREFIX), out
    assert "the window server refused" in out
    assert "on-screen window(s)" not in out
    assert any(name == "list_windows" for name, _ in fake_backend.calls)


def test_list_windows_of_an_app_whose_windows_closed_after_resolving_shows_none(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """Every window of the app closes between resolving it and listing its windows:
    the reply is an empty listing, not a refusal and not a stale window."""
    _enable(keystone)
    resolve = fake_backend.resolve_app

    def resolve_then_close(query: str) -> DriverResult:
        result = resolve(query)
        fake_backend.apps = tuple(a for a in fake_backend.apps if a.key != FAKE_FILES_APP.key)
        return result

    monkeypatch.setattr(fake_backend, "resolve_app", resolve_then_close)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert out.startswith("0 on-screen window(s)"), out
    assert "window_id" not in out
    assert any(name == "list_windows" for name, _ in fake_backend.calls)


def test_a_credential_in_a_window_title_is_redacted_in_the_listing(keystone: Path, fake_backend):
    """Window titles are user content; the listing ends with the redaction pass."""
    _enable(keystone)
    token = github_classic(seed=71)
    leaky = replace(FAKE_FILES_APP, window_id=9103, window_title=f"deploy {token} notes")
    fake_backend.extra_windows = {FAKE_FILES_APP.key: (leaky,)}
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert "window_id 9103" in out
    assert token not in out


#: Each clipped listing field, rendered with *text* in it.
_CLIPPED_FIELDS = {
    "window-title": lambda text: render.render_windows(
        FAKE_FILES_APP, (WindowRef(window_id=5, title=text),)
    ),
    "window-listing-label": lambda text: render.render_windows(
        replace(FAKE_FILES_APP, bundle_id=text), ()
    ),
    "app-name": lambda text: render.render_apps((replace(FAKE_FILES_APP, name=text),)),
    "app-bundle-id": lambda text: render.render_apps((replace(FAKE_FILES_APP, bundle_id=text),)),
    "app-window-title": lambda text: render.render_apps(
        (replace(FAKE_FILES_APP, window_title=text),)
    ),
}


@pytest.mark.parametrize("field", sorted(_CLIPPED_FIELDS))
def test_a_credential_the_field_clip_would_cut_is_still_redacted(field: str):
    """Each listing field is redacted before it is clipped to 200 characters. A token
    starting at character 187 is cut by the clip; clipped first, the token's first 14
    characters would survive, too short for the credential pattern to match, and the
    pass over the whole listing would let them through."""
    token = github_classic(seed=72)
    out = _CLIPPED_FIELDS[field]("x" * 185 + " " + token)
    assert "x" * 185 in out, out
    assert token[:4] not in out, out


def test_list_windows_goes_through_the_observation_ceiling(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """The listing is shaped by ``gate.apply_observation_ceiling`` like the app list,
    so a ceiling that narrows window titles or drops a window narrows this reply."""
    _enable(keystone)
    _stage_two_windows(fake_backend)
    note = "Window titles are withheld here."

    def ceiling(payload, **_scope):
        windows = payload.get(tools._PAYLOAD_WINDOWS)
        if windows is None:
            return dict(payload)
        kept = tuple({**w, gate.APP_WINDOW_TITLE_KEY: ""} for w in windows[:1])
        return {tools._PAYLOAD_WINDOWS: kept, gate.PAYLOAD_NOTES: (note,)}

    monkeypatch.setattr(gate, "apply_observation_ceiling", ceiling)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert f"window_id {_HELPER_ID} (untitled)" in out
    assert f"window_id {_MAIN_ID}" not in out
    assert FAKE_FILES_APP.window_title not in out
    assert out.endswith(note)


# ── the class table and the gate ──


def test_list_windows_is_not_an_observation():
    """The class table records the listing as ``mutate``, not ``observe``, and the
    tool-set partition puts it with the tools meant to be approved per call. The row
    documents that intent; the gate's decision for this tool rests on the ACP kind
    (see the gate test below)."""
    assert computer_use_action_classes(TOOL_LIST_WINDOWS) == (CU_CLASS_MUTATE,)
    assert CU_CLASS_OBSERVE not in computer_use_action_classes(TOOL_LIST_WINDOWS)
    assert TOOL_LIST_WINDOWS in MUTATING_TOOLS
    assert TOOL_LIST_WINDOWS not in READ_ONLY_TOOLS


@pytest.mark.parametrize(
    ("tool", "auto_approved"),
    [
        (TOOL_LIST_APPS, True),
        (TOOL_GET_STATE, True),
        (TOOL_LIST_WINDOWS, False),
        (TOOL_CLICK, False),
    ],
)
def test_read_only_auto_approve_helper_passes_only_the_observation_tools(
    monkeypatch: pytest.MonkeyPatch, tool: str, auto_approved: bool
):
    """With Computer Use enabled, ``_cu_read_only_auto_approve`` reads the class table:
    it passes the two ``observe`` tools and refuses ``computer_list_windows``, the same
    answer it gives a click. This pins the helper's reading of the table, not a gate
    decision: the gate calls the helper only for kind ``read`` or ``fetch``, which its
    kind allow-list has already auto-approved for every tool."""
    from kiro_crew.computer_use import enable_state

    monkeypatch.setattr(enable_state, "is_enabled", lambda: True)
    assert _cu_read_only_auto_approve(f"mcp__kirocrew-computer__{tool}") is auto_approved


@pytest.mark.parametrize("kind", ["", "other"])
def test_the_gate_prompts_for_list_windows_without_a_read_only_kind(kind: str):
    """At the PreToolUse gate a listing call with no ACP kind, or kind ``other``, is
    not auto-approved: it reaches the approval prompt.

    This does not pin the ``mutate`` row. No ``kirocrew-computer`` call without a
    ``read`` or ``fetch`` kind is auto-approved, ``computer_list_apps`` included, and
    the test passes with the row set to ``observe``."""
    listing = HookManager().on_tool_call(
        f"mcp__kirocrew-computer__{TOOL_LIST_WINDOWS}", tool_kind=kind
    )
    assert listing.action == TOOL_ALLOW
    assert listing.action != TOOL_AUTO_APPROVE


# ── macOS: window enumeration ──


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


def test_the_macos_driver_returns_the_process_windows(mac_windows):
    result = macos_driver.MacOSBackend().list_windows(_NOTES)
    assert result.ok is True, result.text
    assert [w.window_id for w in result.windows] == [71, 72]


# ── Windows: the windows of one application ──


@contextmanager
def _null_scope():
    yield


def _w(
    hwnd: int,
    pid: int,
    title: str,
    exe: str = "notepad.exe",
    cls: str = "Notepad",
    root: "int | None" = None,
) -> win_ffi.WindowInfo:
    return win_ffi.WindowInfo(
        hwnd=hwnd,
        root_hwnd=hwnd if root is None else root,
        pid=pid,
        title=title,
        class_name=cls,
        exe_name=exe,
        bounds=(0.0, 0.0, 100.0, 100.0),
    )


@pytest.fixture
def win_windows(monkeypatch: pytest.MonkeyPatch):
    infos = [
        _w(0x10, 42, "a.txt - Notepad"),
        _w(0x20, 42, "b.txt - Notepad"),
        _w(0x30, 43, "c.txt - Notepad"),
        # Two packaged apps behind one broker pid: each is its own application.
        _w(0x40, 7, "Settings", exe="ApplicationFrameHost.exe"),
        _w(0x50, 7, "HP Audio Control", exe="ApplicationFrameHost.exe"),
    ]
    monkeypatch.setattr(win_ffi, "window_list", lambda: list(infos))
    monkeypatch.setattr(win_ffi, "dpi_awareness_scope", _null_scope)
    monkeypatch.setattr(win_ffi, "window_bounds", lambda h: (1.0, 2.0, 3.0, 4.0))
    monkeypatch.setattr(win_ffi, "window_is_live", lambda h: True)
    return infos


def test_windows_lists_the_windows_of_the_same_process_only(win_windows):
    notepad = apps_windows.resolve_app("notepad")
    listed = apps_windows.list_windows(notepad)
    assert [w.window_id for w in listed] == [0x10, 0x20]
    assert listed[0].bounds == (1.0, 2.0, 3.0, 4.0)


def test_the_windows_driver_returns_the_app_windows(win_windows):
    notepad = apps_windows.resolve_app("notepad")
    result = windows_driver.WindowsBackend().list_windows(notepad)
    assert result.ok is True, result.text
    assert [w.window_id for w in result.windows] == [0x10, 0x20]


def test_windows_lists_one_window_per_app_behind_one_broker(win_windows):
    """Settings and HP Audio Control share a pid; neither is a window of the other."""
    settings = apps_windows.resolve_app("Settings")
    assert [w.window_id for w in apps_windows.list_windows(settings)] == [0x40]


def test_windows_an_unreadable_image_name_keeps_each_window_its_own_app(
    monkeypatch: pytest.MonkeyPatch,
):
    """A window whose process the gateway cannot open has no image name, so its title
    is its name and its bundle id is empty. Two such windows under one pid are told
    apart by that name, not merged by the shared pid and the shared empty bundle id."""
    _win_desktop(
        monkeypatch,
        _w(0x40, 7, "Settings", exe=""),
        _w(0x50, 7, "HP Audio Control", exe=""),
    )
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "")
    settings = apps_windows.resolve_app("Settings")
    assert (settings.name, settings.bundle_id) == ("Settings", "")
    assert [w.window_id for w in apps_windows.list_windows(settings)] == [0x40]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("mspaint", [(0x80, "Untitled - Paint")]),
        ("explorer", [(0x90, "Documents")]),
        ("chrome", [(0xA0, "Kiro Crew - Google Chrome")]),
    ],
    ids=["transient-popup", "shell-window", "denied-handle"],
)
def test_windows_lists_only_the_windows_list_apps_publishes(
    monkeypatch: pytest.MonkeyPatch, query: str, expected: list
):
    """The listing narrows ``list_apps``' entries, so it keeps its filters: Paint's
    97x52 ``PopupHost`` and Explorer's taskbar are not windows of those apps, and a
    window whose title is denied keeps its handle against a later frame under the
    same top-level handle. Enumerating the raw window list would list all three."""
    _win_desktop(
        monkeypatch,
        _w(
            0x81,
            50,
            "PopupHost",
            exe="mspaint.exe",
            cls="Microsoft.UI.Content.PopupWindowSiteBridge",
        ),
        _w(0x80, 50, "Untitled - Paint", exe="mspaint.exe", cls="MSPaintApp"),
        _w(0x91, 9, "", exe="explorer.exe", cls="Shell_TrayWnd"),
        _w(0x90, 9, "Documents", exe="explorer.exe", cls="CabinetWClass"),
        _w(0xA0, 77, "Kiro Crew - Google Chrome", exe="chrome.exe", cls="Chrome_WidgetWin_1"),
        _w(0xA1, 77, "Hacker News", exe="chrome.exe", cls="Chrome_WidgetWin_1", root=0xA0),
    )
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "")
    app = apps_windows.resolve_app(query)
    assert [(w.window_id, w.title) for w in apps_windows.list_windows(app)] == expected


def test_windows_a_listed_title_reaches_that_window(win_windows):
    """On Windows ``app`` matches a title fragment, so a title from the listing
    resolves to that window rather than the app's first one."""
    assert apps_windows.resolve_app("b.txt - Notepad").window_id == 0x20


def test_windows_a_title_inside_another_or_shared_can_reach_the_other_window(
    monkeypatch: pytest.MonkeyPatch,
):
    """The documented limit of passing a listed title as ``app``: the fragment tier
    returns the frontmost window whose title CONTAINS the query. So a title inside a
    window title in front of it, and the second of two identical titles, resolve to
    the front window; the skill tells the model to check the ``Window:`` line."""
    _win_desktop(
        monkeypatch,
        _w(0x10, 42, "data.txt - Notepad"),
        _w(0x20, 42, "a.txt - Notepad"),
        _w(0x30, 42, "Untitled - Notepad"),
        _w(0x40, 42, "Untitled - Notepad"),
    )
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "")
    listed = apps_windows.list_windows(apps_windows.resolve_app("notepad"))
    assert [w.window_id for w in listed] == [0x10, 0x20, 0x30, 0x40]
    assert apps_windows.resolve_app("a.txt - Notepad").window_id == 0x10
    assert apps_windows.resolve_app("Untitled - Notepad").window_id == 0x30


def test_windows_a_short_title_can_resolve_to_another_application(
    monkeypatch: pytest.MonkeyPatch,
):
    """The documented limit across applications: ``resolve_app`` tries names and
    bundle ids (exact, the ``.exe`` stem, then a substring) before any window title.
    So the listed title "Window" resolves to ``WindowsTerminal.exe``, whose name
    contains it, though the terminal is the last window on screen; the skill tells
    the model to check both the ``App=`` and the ``Window:`` line before acting."""
    _win_desktop(
        monkeypatch,
        _w(0x31, 31, "Helper App", exe="helperapp.exe"),
        _w(0x32, 31, "Window", exe="helperapp.exe"),
        _w(0x10, 20, "Windows PowerShell", exe="WindowsTerminal.exe"),
    )
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "")
    listed = apps_windows.list_windows(apps_windows.resolve_app("helperapp"))
    assert [(w.window_id, w.title) for w in listed] == [(0x31, "Helper App"), (0x32, "Window")]
    reached = apps_windows.resolve_app("Window")
    assert (reached.bundle_id, reached.window_id) == ("WindowsTerminal.exe", 0x10)


def test_a_window_title_over_the_field_limit_is_clipped_in_the_listing():
    """A title longer than 200 characters is listed clipped, so it is not the full
    title a later ``app`` argument would need."""
    title = "report " + "x" * 250
    out = render.render_windows(FAKE_FILES_APP, (WindowRef(window_id=5, title=title),))
    assert title not in out
    assert 'window_id 5 "report x' in out
    assert "…" in out


# ── Kiro Crew's own dashboard, through each platform's own enumeration ──

#: Tab titles of the dashboard: the default name, and a bot renamed "Atlas" in the
#: shapes the target policy recognises (a page label, the unread badge, Edge's tab
#: count, a right-to-left browser's direction marks).
_DASHBOARD_TITLES = [
    "Kiro Crew - Google Chrome",
    "Settings — Atlas - Google Chrome",
    "(2) Atlas - Google Chrome",
    "Atlas and 2 more pages - Personal - Microsoft Edge",
    "\u202aSettings — Atlas\u202c - Google Chrome",
]


def _route_through(monkeypatch: pytest.MonkeyPatch, fake, module) -> list:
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


@pytest.mark.parametrize("dashboard", _DASHBOARD_TITLES)
@pytest.mark.parametrize("front", [True, False])
def test_macos_a_browser_showing_the_dashboard_lists_no_window(
    keystone: Path, fake_backend, monkeypatch, dashboard: str, front: bool
):
    """macOS delivers input per process, so a browser with the dashboard in any window
    is refused as a whole: in front, or behind an ordinary window of the same browser."""
    _enable(keystone)
    listed = _route_through(monkeypatch, fake_backend, apps_macos)
    titles = (dashboard, "Hacker News") if front else ("Hacker News", dashboard)
    _mac_browser(monkeypatch, *titles)
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert out.startswith(ERROR_PREFIX), out
    assert listed == []


def test_macos_a_window_that_only_mentions_the_bot_name_is_listed(
    keystone: Path, fake_backend, monkeypatch
):
    _enable(keystone)
    _route_through(monkeypatch, fake_backend, apps_macos)
    _mac_browser(monkeypatch, "Atlas notes", "Jira — Atlassian - Google Chrome")
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert not out.startswith(ERROR_PREFIX), out
    assert "window_id 300" in out and "window_id 301" in out


def _win_desktop(monkeypatch: pytest.MonkeyPatch, *infos: win_ffi.WindowInfo) -> None:
    monkeypatch.setattr(win_ffi, "window_list", lambda: list(infos))
    monkeypatch.setattr(win_ffi, "dpi_awareness_scope", _null_scope)
    monkeypatch.setattr(win_ffi, "window_bounds", lambda h: (1.0, 2.0, 3.0, 4.0))
    monkeypatch.setattr(win_ffi, "window_is_live", lambda h: True)


@pytest.mark.parametrize("dashboard", _DASHBOARD_TITLES)
def test_windows_naming_the_dashboard_window_is_refused(
    keystone: Path, fake_backend, monkeypatch, dashboard: str
):
    """On Windows ``app`` also matches a window title, so the dashboard's own title, or
    the browser's name when the dashboard is its first window, resolves to that window."""
    _enable(keystone)
    listed = _route_through(monkeypatch, fake_backend, apps_windows)
    _win_desktop(
        monkeypatch,
        _w(0x60, 77, dashboard, exe="chrome.exe"),
        _w(0x61, 77, "Hacker News - Google Chrome", exe="chrome.exe"),
    )
    for query in (dashboard, "chrome"):
        out = _dispatch(TOOL_LIST_WINDOWS, app=query)
        assert out.startswith(ERROR_PREFIX), (query, out)
    assert listed == []


@pytest.mark.parametrize("dashboard", _DASHBOARD_TITLES)
def test_windows_lists_a_browser_without_its_dashboard_window(
    keystone: Path, fake_backend, monkeypatch, dashboard: str
):
    """Windows identity and input are per top-level window, so the browser's other
    window stays listed, as ``computer_list_apps`` lists it, and the dashboard window
    is left out."""
    _enable(keystone)
    _route_through(monkeypatch, fake_backend, apps_windows)
    _win_desktop(
        monkeypatch,
        _w(0x61, 77, "Hacker News - Google Chrome", exe="chrome.exe"),
        _w(0x60, 77, dashboard, exe="chrome.exe"),
    )
    out = _dispatch(TOOL_LIST_WINDOWS, app="chrome")
    assert not out.startswith(ERROR_PREFIX), out
    assert f"window_id {0x61}" in out
    assert f"window_id {0x60}" not in out
    assert "Atlas" not in out and "Kiro Crew" not in out


def test_windows_a_window_that_only_mentions_the_bot_name_is_listed(
    keystone: Path, fake_backend, monkeypatch
):
    _enable(keystone)
    _route_through(monkeypatch, fake_backend, apps_windows)
    _win_desktop(monkeypatch, _w(0x70, 88, "Atlas notes - Notepad"))
    out = _dispatch(TOOL_LIST_WINDOWS, app="notepad")
    assert not out.startswith(ERROR_PREFIX), out
    assert f"window_id {0x70}" in out
