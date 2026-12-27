"""System Settings' window frame for the permission guide: what is read, and when it answers.

The route answers only the machine owner on macOS (the refusals are pinned with the
desktop agent's other routes in ``test_computer_use_desktop_agent_routes.py``), answers
a null frame unless the Computer Use keystone is on, answers 503 when the window list
could not be read, and never raises. The reader makes one on-screen window-list pass
and reads each window's owner pid, layer and bounds and nothing else; it picks the
largest layer-0 window whose owner runs from System Settings' bundle, and opens no
other app's bundle. The CoreGraphics calls run on fakes.
"""

from __future__ import annotations

import ctypes
import ntpath
import os
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import platform_compat
from kiro_crew.computer_use import apps_macos, enable_state, macos_ffi
from kiro_crew.computer_use import settings_window_macos as reader
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.settings_window_macos import Frame, WindowRow
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as mod
from kiro_crew.dashboard.handlers import computer_use_settings_window as handler

OWNER = "owner-subject"
PATH = f"{mod.PATH}/settings-window"
SETTINGS = reader.SETTINGS_BUNDLE_ID
NORMAL = macos_ffi.CG_WINDOW_LAYER_NORMAL


@pytest.fixture(autouse=True)
def _quiet_audit(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **_: None)
    )


@pytest.fixture(autouse=True)
def _held(_floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    """The gateway's hold, replaced by one whose poll thread never runs."""
    fresh = hold_mod.Hold(idle_reader=lambda _event: 1_000.0, frontmost=lambda _pid: True)
    _floor_monkeypatch.setattr(fresh, "_start_poller_locked", lambda: None)
    _floor_monkeypatch.setattr(hold_mod, "_HOLD", fresh)
    yield fresh
    fresh.reset()


class _State:
    owner_id = OWNER
    subagents: Any = None

    async def deliver_ws_host_owners(self, _msg_type: str, _data: Any) -> int:
        return 0


def _app(*, macos: "bool | None" = True) -> web.Application:
    @web.middleware
    async def claims(request: web.Request, handler: Any) -> web.StreamResponse:
        request["app"], request["user"], request["is_dashboard_user"] = "", OWNER, True
        return await handler(request)

    app = web.Application(middlewares=[claims])
    app["state"] = _State()
    app.router.add_get(PATH, handler.api_desktop_agent_settings_window)
    if macos is None:
        mod.bind_desktop_agent(app)
    else:
        mod.bind_desktop_agent(app, is_macos=lambda: macos)
    return app


async def _get(app: web.Application) -> "tuple[int, Any]":
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(PATH)
        return resp.status, await resp.json()


def _keystone(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    monkeypatch.setattr(enable_state, "load_state", lambda: {"enabled": on})
    monkeypatch.setattr(enable_state, "is_enabled", lambda state=None, **_: bool(state["enabled"]))


class _Reads:
    """Counts the frame reads the route makes."""

    def __init__(self, frame: "Frame | None") -> None:
        self.frame = frame
        self.calls = 0

    def __call__(self) -> "Frame | None":
        self.calls += 1
        return self.frame


# ── the route ──


@pytest.mark.asyncio
async def test_off_macos_the_route_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    _keystone(monkeypatch, True)
    reads = _Reads(Frame(1, 2, 3, 4))
    monkeypatch.setattr(reader, "settings_window_frame", reads)
    status, body = await _get(_app(macos=None))
    assert (status, body["code"]) == (404, "not_found")
    assert reads.calls == 0


@pytest.mark.asyncio
async def test_the_frame_is_null_while_computer_use_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _keystone(monkeypatch, False)
    reads = _Reads(Frame(10, 20, 700, 500))
    monkeypatch.setattr(reader, "settings_window_frame", reads)
    status, body = await _get(_app())
    assert (status, body) == (200, {"frame": None})
    assert reads.calls == 0


@pytest.mark.asyncio
async def test_the_frame_is_read_while_computer_use_is_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _keystone(monkeypatch, True)
    monkeypatch.setattr(reader, "settings_window_frame", _Reads(Frame(10.4, 20.6, 700, 500)))
    status, body = await _get(_app())
    assert (status, body) == (200, {"frame": {"x": 10, "y": 21, "width": 700, "height": 500}})


@pytest.mark.asyncio
async def test_no_settings_window_answers_null(monkeypatch: pytest.MonkeyPatch) -> None:
    _keystone(monkeypatch, True)
    monkeypatch.setattr(reader, "settings_window_frame", _Reads(None))
    assert await _get(_app()) == (200, {"frame": None})


@pytest.mark.asyncio
async def test_an_unreadable_window_list_answers_503_not_a_null_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _keystone(monkeypatch, True)

    def unreadable() -> Frame:
        raise reader.WindowListUnreadable("CGWindowListCopyWindowInfo returned NULL")

    monkeypatch.setattr(reader, "settings_window_frame", unreadable)
    status, body = await _get(_app())
    assert (status, body) == (503, {"error": "frame_unreadable", "code": "frame_unreadable"})


@pytest.mark.asyncio
async def test_a_read_the_stopping_gateway_never_ran_answers_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.computer_use import dispatch_pool

    _keystone(monkeypatch, True)
    reads = _Reads(Frame(1, 2, 3, 4))
    monkeypatch.setattr(reader, "settings_window_frame", reads)

    async def refused(_call: Any, refuse: Any) -> Any:
        return refuse()

    monkeypatch.setattr(dispatch_pool, "run_dispatch", refused)
    status, body = await _get(_app())
    assert (status, body["code"]) == (503, "frame_unreadable")
    assert reads.calls == 0


@pytest.mark.asyncio
async def test_an_unreadable_keystone_answers_null(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> dict:
        raise OSError("unreadable")

    monkeypatch.setattr(enable_state, "load_state", broken)
    reads = _Reads(Frame(1, 2, 3, 4))
    monkeypatch.setattr(reader, "settings_window_frame", reads)
    assert await _get(_app()) == (200, {"frame": None})
    assert reads.calls == 0


def test_the_route_is_in_the_access_table() -> None:
    access = route_access.ROUTES[("GET", PATH)]
    assert (access.action, access.tier) == ("desktop_agent.settings_window", route_access.UNSTABLE)


# ── the pick ──


def _owners(settings: "set[int]") -> Any:
    asked: list[int] = []

    def is_settings(pid: int) -> bool:
        asked.append(pid)
        return pid in settings

    is_settings.asked = asked  # type: ignore[attr-defined]
    return is_settings


def test_the_largest_layer_zero_settings_window_is_the_frame() -> None:
    rows = [
        WindowRow(pid=7, layer=NORMAL, bounds=(0, 0, 2000, 1200)),
        WindowRow(pid=40, layer=NORMAL, bounds=(100, 80, 300, 200)),
        WindowRow(pid=40, layer=NORMAL, bounds=(200, 120, 715, 640)),
        WindowRow(pid=40, layer=NORMAL + 3, bounds=(0, 0, 3000, 3000)),
        WindowRow(pid=41, layer=NORMAL, bounds=(5, 5, 400, 300)),
    ]
    is_settings = _owners({40, 41})
    assert reader.pick_frame(rows, is_settings) == Frame(200, 120, 715, 640)
    assert sorted(is_settings.asked) == [7, 40, 41]


def test_no_settings_owner_means_no_frame() -> None:
    rows = [WindowRow(pid=7, layer=NORMAL, bounds=(0, 0, 900, 700))]
    assert reader.pick_frame(rows, _owners(set())) is None


def test_a_settings_window_off_layer_zero_is_not_the_frame() -> None:
    rows = [WindowRow(pid=40, layer=NORMAL + 8, bounds=(0, 0, 900, 700))]
    assert reader.pick_frame(rows, _owners({40})) is None


# ── which owner is System Settings ──

SETTINGS_APP = "/System/Applications/System Settings.app"


class _Bundles:
    """``proc_pidpath`` per pid, and every ``Info.plist`` the check opens."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, exes: "dict[int, str]", ids: "dict[str, str]"
    ) -> None:
        self.opened: list[str] = []
        monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: exes.get(pid, ""))

        def read_info_plist(path: str) -> dict:
            self.opened.append(path)
            bundle = path[: -len("/Contents/Info.plist")]
            return {apps_macos.PLIST_BUNDLE_ID_KEY: ids[bundle]} if bundle in ids else {}

        monkeypatch.setattr(apps_macos, "_read_info_plist", read_info_plist)


def test_an_app_outside_system_settings_bundle_is_never_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home_app = "/Users/someone/Documents/proj/node_modules/electron/dist/Electron.app"
    fake = _Bundles(
        monkeypatch,
        {
            7: f"{home_app}/Contents/MacOS/Electron",
            8: "/Volumes/USB/Tools.app/Contents/MacOS/Tools",
            9: "/usr/local/bin/helper",
            # A bundle that names itself System Settings, outside the system volume.
            10: "/Users/someone/Downloads/System Settings.app/Contents/MacOS/System Settings",
        },
        {home_app: SETTINGS, "/Users/someone/Downloads/System Settings.app": SETTINGS},
    )
    for pid in (7, 8, 9, 10, 11):
        assert reader.is_settings(pid) is False, pid
    assert fake.opened == []


@pytest.mark.parametrize("host", ["this host", "windows"])
def test_system_settings_bundle_is_confirmed_by_its_bundle_id(
    monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    if host == "windows":
        # Windows' os.path in the bundle reader, on any host: a macOS path joined with
        # it gains a backslash.
        monkeypatch.setattr(apps_macos, "os", SimpleNamespace(**{**vars(os), "path": ntpath}))
    prefs = "/System/Applications/System Preferences.app"
    fake = _Bundles(
        monkeypatch,
        {
            40: f"{SETTINGS_APP}/Contents/MacOS/System Settings",
            41: f"{prefs}/Contents/MacOS/System Preferences",
        },
        {SETTINGS_APP: SETTINGS, prefs: SETTINGS},
    )
    assert reader.is_settings(40) is True
    assert reader.is_settings(41) is True
    assert fake.opened == [f"{SETTINGS_APP}/Contents/Info.plist", f"{prefs}/Contents/Info.plist"]
    assert set(reader.SETTINGS_BUNDLE_PATHS) == {SETTINGS_APP, prefs}


def test_system_settings_path_with_another_bundle_id_is_not_system_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _Bundles(
        monkeypatch, {40: f"{SETTINGS_APP}/Contents/MacOS/System Settings"}, {SETTINGS_APP: "x.y"}
    )
    assert reader.is_settings(40) is False
    _Bundles(monkeypatch, {40: f"{SETTINGS_APP}/Contents/MacOS/System Settings"}, {})
    assert reader.is_settings(40) is False


# ── what the window-list pass reads ──


class _Entry(dict):
    """One window dictionary of the fake list."""


class _Lib:
    def __init__(self, handle: Any) -> None:
        self.handle = handle
        self.list_calls: list[tuple[int, int]] = []
        self.released: list[Any] = []

    def CGWindowListCopyWindowInfo(self, options: int, window_id: int) -> Any:  # noqa: N802
        self.list_calls.append((options, window_id))
        return self.handle

    def CFRelease(self, ref: Any) -> None:  # noqa: N802
        self.released.append(ref)


class _FakeList:
    """The facade's window-list helpers over a list of dicts, recording every key read."""

    DICT = object()

    def __init__(self, monkeypatch: pytest.MonkeyPatch, entries: "list[_Entry]") -> None:
        self.entries = entries
        self.lib = _Lib(handle=12345)
        self.keys: list[str] = []
        libs = SimpleNamespace(cg=self.lib, cf=self.lib)
        monkeypatch.setattr(macos_ffi, "_frameworks", lambda: libs)
        monkeypatch.setattr(macos_ffi, "type_ids", lambda: SimpleNamespace(dictionary=self.DICT))
        monkeypatch.setattr(macos_ffi, "cf_array_items", lambda _ref, **_: list(self.entries))
        monkeypatch.setattr(macos_ffi, "cf_is", lambda value, _type: isinstance(value, _Entry))
        monkeypatch.setattr(macos_ffi, "_dict_int", self._dict_int)
        monkeypatch.setattr(macos_ffi, "_dict_bounds", self._dict_bounds)
        monkeypatch.setattr(macos_ffi, "_dict_str", self._refused)
        monkeypatch.setattr(macos_ffi, "_dict_float", self._refused)
        monkeypatch.setattr(macos_ffi, "window_list", self._refused)

    def _dict_int(self, entry: _Entry, key: str) -> "int | None":
        self.keys.append(key)
        return entry.get(key)

    def _dict_bounds(self, entry: _Entry, *, empty: bool = False) -> Any:
        self.keys.append(macos_ffi.CG_WINDOW_BOUNDS)
        return entry.get(macos_ffi.CG_WINDOW_BOUNDS)

    def _refused(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the frame read touched a name, a title or the full window list")


def _window(pid: int, layer: int, bounds: Any) -> _Entry:
    entry = _Entry()
    entry[macos_ffi.CG_WINDOW_OWNER_PID] = pid
    entry[macos_ffi.CG_WINDOW_LAYER] = layer
    entry[macos_ffi.CG_WINDOW_BOUNDS] = bounds
    entry[macos_ffi.CG_WINDOW_NAME] = "a window title"
    entry[macos_ffi.CG_WINDOW_OWNER_NAME] = "an owner name"
    return entry


def test_the_pass_reads_pid_layer_and_bounds_only(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeList(
        monkeypatch,
        [
            _window(40, NORMAL, (200, 120, 715, 640)),
            _window(7, NORMAL, (0, 0, 2000, 1200)),
            _window(40, NORMAL, None),
        ],
    )
    monkeypatch.setattr(reader, "is_settings", lambda pid: pid == 40)
    assert reader.settings_window_frame() == Frame(200, 120, 715, 640)
    assert set(fake.keys) == {
        macos_ffi.CG_WINDOW_OWNER_PID,
        macos_ffi.CG_WINDOW_LAYER,
        macos_ffi.CG_WINDOW_BOUNDS,
    }
    assert fake.lib.list_calls == [
        (
            macos_ffi.K_CG_WINDOW_LIST_ON_SCREEN_ONLY | macos_ffi.K_CG_WINDOW_LIST_EXCLUDE_DESKTOP,
            macos_ffi.K_CG_NULL_WINDOW_ID,
        )
    ]
    assert len(fake.lib.released) == 1


def test_a_failed_entry_read_releases_the_list_and_is_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeList(monkeypatch, [_window(40, NORMAL, (0, 0, 10, 10))])

    def broken(_entry: Any, _key: str) -> int:
        raise ctypes.ArgumentError("bad argument")

    monkeypatch.setattr(macos_ffi, "_dict_int", broken)
    with pytest.raises(reader.WindowListUnreadable):
        reader.settings_window_frame()
    assert len(fake.lib.released) == 1


def test_a_framework_load_failure_is_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    def unloadable() -> Any:
        raise OSError("dlopen failed")

    monkeypatch.setattr(macos_ffi, "_frameworks", unloadable)
    with pytest.raises(reader.WindowListUnreadable):
        reader.settings_window_frame()


def test_a_null_list_is_unreadable_and_an_empty_one_has_no_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeList(monkeypatch, [])
    assert reader.settings_window_frame() is None
    assert len(fake.lib.released) == 1
    fake.lib.handle = None
    with pytest.raises(reader.WindowListUnreadable):
        reader.settings_window_frame()
    assert len(fake.lib.released) == 1, "a NULL list is nothing to release"
