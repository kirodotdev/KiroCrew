"""A hidden app and a minimized window on macOS are found, worked in, and left as they were.

``mac`` is a Mac with one app of two states (the app hidden, its window minimized) that
answers accessibility as the real one was measured to. It keeps every write and every
gesture in order, with whether the window was on the screen at that moment, because a
gesture at a point that is sent while it is not is lost and still answered as a success.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from types import SimpleNamespace

import pytest
from computer_use_snapshot_macos_helpers import _req

from kiro_crew import platform_compat
from kiro_crew.computer_use import (
    apps_macos,
    backend,
    capture_macos,
    chromium_page_macos,
    effect,
    enable_state,
    launch_macos,
    lookup_drift,
    macos_driver,
    macos_ffi,
    macos_skylight,
    other_space_macos,
    overlay,
    pointer_toolkit_macos,
    render,
    served_call,
    set_value_macos,
    snapshot_macos,
    structured,
    tools,
    tools_shape,
    type_text_macos,
    window_state_macos,
)
from kiro_crew.computer_use.backend import NoSuchLaunchTarget
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_GLOBAL,
    CLICK_METHOD_SKY_CLICK,
    OFF_HIDDEN,
    OFF_MINIMIZED,
    OFF_NO_WINDOW,
    OMITTED_OFF_SCREEN,
    TOOL_CLICK,
    TOOL_DRAG,
    AppRef,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    ElementRec,
    LaunchIdentity,
    PolicyConfig,
    Snapshot,
)

_PID, _WINDOW = 4242, 20
_FRAME = (100.0, 200.0, 300.0, 300.0)
_POINT = (150.0, 250.0)
_WRITE = set_value_macos.write
_FIELD = ElementRec(index=3, role="AXTextArea", actions=("AXPress",))


@dataclass
class _Mac:
    """One app, "Slides", with one window, "Plan", and Mail on the screen."""

    hidden: bool = False
    minimized: bool = False
    title: str = "Plan"
    #: The title accessibility gives, when it is another one.
    ax_title: str = ""
    open: bool = True
    untitled: "list[str]" = field(default_factory=list)
    front: "bool | None" = False
    #: What the app does with a write: takes it, or ignores it.
    takes: bool = True
    #: False once its process is gone, None while it has ended and still has its pid.
    alive: "bool | None" = True
    #: Until then the app is busy and answers no read.
    busy_until: float = 0.0
    #: Windows the app lists before this one, and whether one of them does not give its id.
    others: int = 0
    unnamed: bool = False
    comes_up_at: "tuple[float, float, float, float]" = _FRAME
    log: "list[tuple]" = field(default_factory=list)
    clock: float = 0.0

    @property
    def visible(self) -> bool:
        return self.open and not self.hidden and not self.minimized

    @property
    def busy(self) -> bool:
        return self.clock < self.busy_until

    def listed(self) -> "list[str]":
        others = [*["mute"] * self.unnamed, *["other"] * self.others]
        return [*others, *["window"] * self.open]

    def did(self, what: str) -> None:
        self.log.append((what, "on the screen" if self.visible else "off"))

    def window(self) -> "macos_ffi.WindowInfo":
        return _info(_WINDOW, _PID, "Slides", self.title, self.comes_up_at)

    def write(self, element: str, name: str, value: bool) -> int:
        self.log.append((name, value))
        if name == "AXHidden" and value is self.hidden is False:
            self.front = True  # what macOS does with the write to a visible app
        if self.takes:
            setattr(self, {"AXHidden": "hidden", "AXMinimized": "minimized"}[name], value)
        return 0

    def app(self) -> AppRef:
        state = OFF_MINIMIZED if self.minimized else OFF_HIDDEN if self.hidden else ""
        return AppRef(
            name="Slides", pid=_PID, window_id=_WINDOW, window_title="Plan", off_screen=state
        )


def _info(window_id, pid, name, title, bounds=_FRAME) -> "macos_ffi.WindowInfo":
    return macos_ffi.WindowInfo(
        window_id=window_id,
        pid=pid,
        owner_name=name,
        title=title,
        layer=0,
        bounds=bounds,
        alpha=1.0,
    )


@pytest.fixture
def mac(monkeypatch: pytest.MonkeyPatch) -> _Mac:
    staged = _Mac()
    mail = _info(10, 99, "Mail", "Inbox")

    @contextmanager
    def application(pid):
        yield "app" if pid == _PID else ""

    def handed(element, _also=()):
        # The focused window, the main one and the first 16 listed: an untitled one among them.
        if element == "app" and not staged.busy:
            seen = staged.listed()[: other_space_macos.MAX_AX_WINDOWS]
            yield from [*staged.untitled, *seen, *seen]

    @contextmanager
    def attribute(element, name):
        yield (staged.listed(), 0) if not staged.busy else (None, -25204)

    @contextmanager
    def scope():
        yield SimpleNamespace(timed_out=staged.busy)

    def flag(element, name):
        known = {("app", "AXHidden"): staged.hidden, ("window", "AXMinimized"): staged.minimized}
        return None if staged.busy else known.get((element, name))

    def sleep(seconds):
        staged.clock += seconds

    monkeypatch.setattr(
        macos_ffi, "window_list", lambda titles=True: [*([staged.window()] * staged.visible), mail]
    )
    monkeypatch.setattr(
        macos_ffi, "all_windows", lambda titles=True: [*([staged.window()] * staged.open), mail]
    )
    monkeypatch.setattr(macos_skylight, "on_other_spaces", lambda ids: frozenset())
    monkeypatch.setattr(macos_skylight, "on_no_space", lambda _ids: frozenset())
    monkeypatch.setattr(macos_skylight, "on_current_space", frozenset)
    monkeypatch.setattr(macos_ffi, "ax_application", application)
    monkeypatch.setattr(other_space_macos, "handed_windows", handed)
    monkeypatch.setattr(
        macos_ffi, "ax_window_id", lambda element: {"window": _WINDOW, "mute": 0}.get(element, 21)
    )
    monkeypatch.setattr(macos_ffi, "ax_owned_attr", attribute)
    monkeypatch.setattr(macos_ffi, "ax_read_scope", scope)
    monkeypatch.setattr(macos_ffi, "ax_bound", lambda element: element)
    monkeypatch.setattr(macos_ffi, "cf_array_items", lambda value, *, limit: value[:limit])
    monkeypatch.setattr(
        macos_ffi,
        "ax_str",
        lambda element, _name: (staged.ax_title or staged.title) * (element == "window"),
    )
    monkeypatch.setattr(
        other_space_macos,
        "title_now",
        lambda element: (staged.ax_title or staged.title) * (element == "window"),
    )
    monkeypatch.setattr(macos_ffi, "ax_frame", lambda element: _FRAME)
    monkeypatch.setattr(macos_ffi, "ax_bool_opt", flag)
    monkeypatch.setattr(macos_ffi, "ax_set_bool", staged.write)
    monkeypatch.setattr(
        macos_ffi, "ax_attr_error", lambda *_: (False, -25204) if staged.busy else (True, 0)
    )
    monkeypatch.setattr(apps_macos, "is_frontmost", lambda pid: staged.front)
    monkeypatch.setattr(platform_compat, "pid_exists", lambda pid: staged.alive is not False)
    monkeypatch.setattr(platform_compat, "pid_is_zombie", lambda pid: staged.alive is None)
    monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: apps_macos.AppIdentity())
    monkeypatch.setattr(apps_macos, "has_dock_icon", lambda pid: True)
    monkeypatch.setattr(pointer_toolkit_macos, "pointer_toolkit", lambda *_: None)
    monkeypatch.setattr(
        window_state_macos,
        "time",
        SimpleNamespace(sleep=sleep, monotonic=lambda: staged.clock),
    )
    monkeypatch.setattr(
        macos_ffi, "post_mouse_click", lambda *_a, **_kw: staged.did("click"), raising=True
    )
    monkeypatch.setattr(macos_ffi, "post_mouse_drag", lambda *_a, **_kw: staged.did("drag"))
    monkeypatch.setattr(macos_skylight, "sky_click", lambda **_kw: staged.did("click"))
    monkeypatch.setattr(macos_ffi, "post_scroll", lambda *_a, **_kw: staged.did("wheel"))
    return staged


@pytest.fixture
def element(monkeypatch: pytest.MonkeyPatch, mac: _Mac) -> SimpleNamespace:
    """The addressed element is there; what reaches it is logged as the gestures are."""
    found = SimpleNamespace(answer="field")

    @contextmanager
    def addressed(app, rec, budget):
        yield found.answer

    @contextmanager
    def aimed(app, element, *, borrow):
        found.borrowed = borrow
        yield type_text_macos.Aim(0, False, False)

    def typed(app, text, seen, borrowed, **_how):
        mac.did("type")
        return len(text), ""

    def pressed(element, action):
        mac.did(action)
        return 0, False

    monkeypatch.setattr(macos_driver, "_addressed", addressed)
    monkeypatch.setattr(macos_driver, "_refuses_while_disabled", lambda *_: False)
    monkeypatch.setattr(macos_driver, "_scroll_bar_for", lambda *_: None)
    monkeypatch.setattr(macos_driver.ax_select_macos, "routes", lambda *_: False)
    monkeypatch.setattr(other_space_macos, "has_keys", lambda app: True)
    monkeypatch.setattr(chromium_page_macos, "is_page_element", lambda *_: False)
    monkeypatch.setattr(type_text_macos, "is_native", lambda element: False)
    monkeypatch.setattr(type_text_macos, "look", lambda *_: None)
    monkeypatch.setattr(type_text_macos, "aimed", aimed)
    monkeypatch.setattr(type_text_macos, "type_into", typed)
    monkeypatch.setattr(type_text_macos, "press", lambda *_: mac.did("key"))
    monkeypatch.setattr(macos_ffi, "ax_perform_bounded", pressed)
    monkeypatch.setattr(macos_ffi, "ax_perform", lambda element, action: -25206)
    monkeypatch.setattr(
        set_value_macos, "write", lambda *_, **_how: (mac.did("value"), (0, None))[1]
    )
    return found


def _click(mac: _Mac, method: str = CLICK_METHOD_SKY_CLICK, app: "AppRef | None" = None):
    request = ClickRequest(method=method, point=_POINT)
    return macos_driver.MacOSBackend().click(app or mac.app(), None, request)


class TestListing:
    @pytest.mark.parametrize(
        ("state", "mark"), [("hidden", "(hidden,"), ("minimized", "(minimized,")]
    )
    def test_an_app_nobody_sees_is_listed_last_and_says_why(self, mac, state, mark):
        setattr(mac, state, True)
        apps = apps_macos.list_apps()
        assert [(a.name, a.window_id, a.off_screen) for a in apps] == [
            ("Mail", 10, ""),
            ("Slides", _WINDOW, state),
        ]
        text = tools_shape._render_apps(apps, session_key="", agent="", app="")
        assert "2 application(s) with open windows" in text
        assert f'"Plan" {mark} not on the user' in text
        assert apps_macos.resolve_app("Slides") == apps[1]

    def test_an_app_of_several_windows_is_listed_once_by_one_with_a_title(self, mac, monkeypatch):
        mac.hidden, mac.untitled = True, ["bare"]
        listed = [_info(21, _PID, "Slides", ""), mac.window()]
        monkeypatch.setattr(macos_ffi, "all_windows", lambda titles=True: listed)
        apps = [a for a in apps_macos.list_apps() if a.pid == _PID]
        assert [a.window_id for a in apps] == [_WINDOW]

    def test_no_hidden_app_is_asked_for_the_sake_of_one_on_the_screen(self, mac, monkeypatch):
        """Notes took ten seconds to answer while it was hidden."""
        mac.hidden = True
        monkeypatch.setattr(window_state_macos, "parked", lambda _pids: pytest.fail("it was asked"))
        assert apps_macos.resolve_app("mail").window_id == 10

    def test_nor_for_a_part_of_a_name_it_does_not_have(self, mac, monkeypatch):
        mac.hidden = True
        application = macos_ffi.ax_application
        asked = []
        monkeypatch.setattr(
            macos_ffi, "ax_application", lambda pid: asked.append(pid) or application(pid)
        )
        assert apps_macos.resolve_app("mai").window_id == 10 and _PID not in asked
        assert apps_macos.resolve_app("lide").window_id == _WINDOW and _PID in asked

    def test_an_app_that_is_hidden_and_minimized_is_minimized(self, mac):
        """That is the narrower state: no keys, and up over everything when it is shown."""
        mac.hidden = mac.minimized = True
        assert apps_macos.resolve_app("Slides").off_screen == OFF_MINIMIZED

    def test_an_app_shown_for_another_call_is_looked_up_after_it(self, mac, monkeypatch):
        mac.hidden = True
        asked = []

        class Lock:
            def acquire(self, timeout):
                asked.append(timeout)
                return True

            def release(self):
                asked.append("done")

        monkeypatch.setattr(window_state_macos, "_lock", Lock())
        apps_macos.resolve_app("Slides")
        assert asked == [served_call.TURN_WAIT_SECS, "done"]

    def test_a_window_that_is_neither_is_a_helper_and_is_not_listed(self, mac, monkeypatch):
        """Apps keep windows they never show; those say of themselves neither."""
        monkeypatch.setattr(macos_ffi, "window_list", lambda titles=True: [])
        assert apps_macos.list_apps() == ()

    def test_one_with_a_window_on_the_screen_is_listed_once(self, mac):
        assert [a.off_screen for a in apps_macos.list_apps()] == ["", ""]

    @pytest.mark.parametrize("by", ["title", "ax_title"])
    @pytest.mark.parametrize("state", ["hidden", "minimized"])
    def test_a_denied_title_is_no_target_in_any_state(self, mac, state, by):
        setattr(mac, state, True)
        setattr(mac, by, "Kiro Crew")
        assert [a.name for a in macos_driver.MacOSBackend().list_apps().apps] == ["Mail"]
        with pytest.raises(ComputerUseError, match="'Slides' is running, and"):
            apps_macos.resolve_app("Slides")

    @pytest.mark.parametrize("told", ["Kiro Crew", None], ids=["a refused one", "not known"])
    @pytest.mark.parametrize("state", ["hidden", "minimized"])
    def test_one_without_a_title_is_judged_as_part_of_its_app(self, mac, monkeypatch, state, told):
        """An alert says nothing of its own; ``title_now`` answers for the window beside it."""
        setattr(mac, state, True)
        mac.title = ""
        monkeypatch.setattr(other_space_macos, "title_now", lambda _window: told)
        assert [a.name for a in apps_macos.list_apps()] == ["Mail"]
        with pytest.raises(ComputerUseError, match="'Slides' is running, and"):
            apps_macos.resolve_app("Slides")

    @pytest.mark.parametrize("why", ["its title", "the policy", "the policy, no window"])
    def test_a_refused_app_is_not_replaced_by_one_whose_name_contains_its_own(
        self, mac, monkeypatch, why
    ):
        mac.hidden = True
        shown = [_info(12, 98, "Slides Preview", "Other")]
        monkeypatch.setattr(macos_ffi, "window_list", lambda titles=True: shown)
        if why == "its title":
            mac.title = "Kiro Crew"
        else:
            denied = PolicyConfig(extra_denied_apps=("com.slides",))
            monkeypatch.setattr(enable_state, "load_policy_config", lambda _state=None: denied)
            ids = {_PID: apps_macos.AppIdentity(bundle_id="com.slides")}
            monkeypatch.setattr(
                apps_macos, "resolve_identity", lambda pid: ids.get(pid, apps_macos.AppIdentity())
            )
        if why == "the policy, no window":
            bar = _info(11, _PID, "Slides", "", (0.0, 0.0, 1728.0, 33.0))
            monkeypatch.setattr(macos_ffi, "all_windows", lambda titles=True: [bar, *shown])
        with pytest.raises(ComputerUseError, match="'Slides' is running, and"):
            apps_macos.resolve_app("Slides")
        assert apps_macos.resolve_app("slides p").window_id == 12

    def test_a_listed_window_is_found_by_the_name_of_an_app_with_a_denied_one_elsewhere(
        self, mac, monkeypatch
    ):
        mac.minimized = True
        there = _info(30, _PID, "Slides", "Kiro Crew")
        monkeypatch.setattr(macos_ffi, "all_windows", lambda titles=True: [there, mac.window()])
        monkeypatch.setattr(
            macos_skylight, "on_other_spaces", lambda ids: frozenset({30}) & set(ids)
        )
        monkeypatch.setattr(macos_skylight, "on_current_space", lambda ids: frozenset(ids) - {30})
        listed = [a for a in apps_macos.list_apps() if a.pid == _PID]
        assert [a.window_id for a in listed] == [_WINDOW]
        assert apps_macos.resolve_app("Slides") == listed[0]

    def test_a_title_the_window_list_does_not_have_comes_from_accessibility(self, mac):
        mac.hidden, mac.title, mac.ax_title = True, "", "Plan"
        assert apps_macos.resolve_app("Slides").window_title == "Plan"

    def test_nothing_is_asked_of_an_app_the_policy_refuses(self, mac, monkeypatch):
        mac.hidden = True
        denied = PolicyConfig(extra_denied_apps=("slides",))
        monkeypatch.setattr(enable_state, "load_policy_config", lambda _state=None: denied)

        def asked(pid):
            assert pid != _PID, "it was asked"
            return SimpleNamespace(__enter__=lambda s: "", __exit__=lambda s, *_: None)

        monkeypatch.setattr(macos_ffi, "ax_application", asked)
        assert [a.name for a in apps_macos.list_apps()] == ["Mail"]

    def test_a_failed_read_lists_what_is_on_the_screen(self, mac, monkeypatch):
        mac.hidden = True

        def fails(ids):
            raise OSError("no window server")

        monkeypatch.setattr(macos_skylight, "on_current_space", fails)
        assert [a.name for a in apps_macos.list_apps()] == ["Mail"]

    def test_a_hidden_app_on_another_desktop_says_that_it_is_hidden(self, mac, monkeypatch):
        """Its window needs showing there too, so being elsewhere is not the whole answer."""
        mac.hidden = True
        monkeypatch.setattr(macos_skylight, "on_other_spaces", lambda ids: frozenset({_WINDOW}))
        app = apps_macos.resolve_app("Slides")
        assert (app.other_space, app.off_screen) == (True, OFF_HIDDEN)

    def test_one_there_that_does_not_say_is_not_taken_for_shown(self, mac, monkeypatch):
        mac.hidden = True
        monkeypatch.setattr(macos_skylight, "on_other_spaces", lambda ids: frozenset({_WINDOW}))
        monkeypatch.setattr(window_state_macos, "is_hidden", lambda _pid: None)
        with pytest.raises(ComputerUseError, match="did not answer in time"):
            apps_macos.resolve_app("Slides")

    def test_an_app_that_does_not_answer_is_not_replaced_by_another(self, mac, monkeypatch):
        mac.hidden, mac.busy_until = True, 1000.0
        shown = [_info(12, 98, "Slides Preview", "Other")]
        monkeypatch.setattr(macos_ffi, "window_list", lambda titles=True: shown)
        with pytest.raises(ComputerUseError, match="'Slides' is running, and"):
            apps_macos.resolve_app("Slides")


@pytest.mark.usefixtures("bare")
class TestAnAppWithoutAWindow:
    @pytest.fixture
    def bare(self, mac, monkeypatch):
        """Its menu bar is still a window of the list."""
        mac.open = False
        bar = _info(11, _PID, "Slides", "", (0.0, 0.0, 1728.0, 33.0))
        shown = macos_ffi.window_list
        monkeypatch.setattr(macos_ffi, "all_windows", lambda titles=True: [bar, *shown()])

    def test_it_is_listed_and_reading_it_says_what_opens_one(self, mac):
        driver = macos_driver.MacOSBackend()
        listed = driver.list_apps().apps
        assert [(a.name, a.off_screen) for a in listed] == [("Mail", ""), ("Slides", OFF_NO_WINDOW)]
        assert "running, with no window open" in render.render_apps(listed)
        read = driver.snapshot(apps_macos.resolve_app("slides"), _req())
        assert read.ok is False
        assert "has no window open" in read.text and "computer_launch_app" in read.text

    @pytest.mark.parametrize("why", ["an agent", "no answer", "a window it hands out"])
    def test_what_is_no_such_app_is_not_listed(self, mac, monkeypatch, why):
        if why == "an agent":
            monkeypatch.setattr(apps_macos, "has_dock_icon", lambda pid: False)
        elif why == "no answer":
            monkeypatch.setattr(macos_ffi, "ax_attr_error", lambda *_: (False, -25204))
        else:
            mac.open = True
        assert [a.name for a in window_state_macos.without_window({99}).apps] == []

    def test_its_full_name_comes_before_a_part_of_another_apps(self, mac, monkeypatch):
        preview = _info(12, 98, "Slides Preview", "Other")
        monkeypatch.setattr(macos_ffi, "window_list", lambda titles=True: [preview])
        assert apps_macos.resolve_app("Slides").off_screen == OFF_NO_WINDOW
        assert apps_macos.resolve_app("slides p").window_id == 12

    @pytest.mark.parametrize("asked", [True, False])
    def test_its_own_bundle_is_opened_once_more_for_a_person(self, mac, monkeypatch, asked):
        """By its id: the Finder is in no folder of apps, and its name is in their language."""
        finder = "/System/Library/CoreServices/Finder.app"
        runs = AppRef("Findeur", _PID, "com.apple.finder", off_screen=OFF_NO_WINDOW)
        monkeypatch.setattr(apps_macos, "resolve_app", lambda _query: runs)
        monkeypatch.setattr(apps_macos, "bundle_of", lambda pid: finder if pid == _PID else "")
        monkeypatch.setattr(launch_macos, "installed_apps", lambda: ())
        monkeypatch.setattr(launch_macos, "_writable_component", lambda _app: None)
        monkeypatch.setattr(structured, "comes_forward", lambda: asked)
        if asked:
            assert launch_macos.target_to_show("com.apple.finder") == (finder, "Finder")
        for query in ("Findeur", *([] if asked else ["com.apple.finder"])):
            with pytest.raises(NoSuchLaunchTarget):
                launch_macos.target_to_show(query)
        with pytest.raises(NoSuchLaunchTarget):  # who can replace a folder above it is not known
            launch_macos.own_target("/Volumes/Apps/Findeur.app")
        slides = launch_macos.InstalledApp("Slides", "/Applications/Slides.app", "/Applications")
        monkeypatch.setattr(launch_macos, "installed_apps", lambda: (slides,))
        assert launch_macos.own_target(slides.path) == (slides.path, "Slides")

    @pytest.mark.parametrize(
        "err, late, reads, ok, said",
        [
            (0, False, None, True, "is in front now"),
            (-1, True, True, True, "is in front now"),
            (-1, True, None, True, effect.line(effect.TIMED_OUT)),
            (-1, False, None, False, "did not come to the front"),
        ],
    )
    def test_an_app_that_answers_late_is_not_said_to_have_stayed_behind(
        self, mac, monkeypatch, err, late, reads, ok, said
    ):
        monkeypatch.setattr(macos_ffi, "ax_application", lambda _pid: nullcontext(object()))
        monkeypatch.setattr(macos_ffi, "ax_set_true_bounded", lambda *_a: (err, late))
        monkeypatch.setattr(apps_macos, "reads_as_frontmost", lambda _pid: reads)
        result = macos_driver.MacOSBackend().bring_forward(AppRef("Slides", _PID, "org.slides"))
        assert result.ok is ok and said in result.text
        assert result.took_focus is (True if "is in front" in said else None if ok else False)

    def test_a_launch_goes_ahead_for_it(self, mac):
        who = LaunchIdentity(key="", display="Slides")
        assert macos_driver._running_app(who) is None
        assert apps_macos.runs_unusable(who) is False


@pytest.mark.parametrize(
    ("bundle", "info", "expected"),
    [
        ("/Applications/Slides.app", {"CFBundleName": "Slides"}, True),
        ("/Applications/Slides.app", {"LSUIElement": True}, False),
        ("/Applications/Slides.app", {"LSUIElement": "1"}, False),
        ("/Applications/Slides.app", {"LSBackgroundOnly": True}, False),
        ("/Applications/Slides.app", {"LSUIElement": False}, True),
        ("/Applications/A.app/Contents/Frameworks/B.app", {"CFBundleName": "B"}, False),
        ("/Applications/Slides.app", {}, False),
        ("", {"CFBundleName": "Slides"}, False),
    ],
)
def test_only_an_application_of_its_own_has_a_dock_icon(monkeypatch, bundle, info, expected):
    monkeypatch.setattr(apps_macos, "bundle_of", lambda pid: bundle)
    monkeypatch.setattr(apps_macos, "read_bundle_plist", lambda path: info)
    assert apps_macos.has_dock_icon(1) is expected


class TestInTheStateItIs:
    def test_a_window_whose_state_is_read_as_they_stop_it_stays_in_the_dock(self, mac, monkeypatch):
        mac.minimized = True
        app, on, read = mac.app(), [True], macos_ffi.ax_bool_opt

        def reads(element, name):
            state = read(element, name)
            on[0] = on[0] and len(asked) < 2
            asked.append(name)
            return state

        asked: list[str] = []
        monkeypatch.setattr(macos_ffi, "ax_bool_opt", reads)
        with structured._collecting(None, structured.Leave(lambda: on[0], strict=False)):
            assert macos_driver.MacOSBackend().bring_forward(app).ok is False
        assert mac.minimized is True and mac.log == []

    @pytest.mark.parametrize("reads", [0, 1])
    def test_an_app_that_waits_as_they_stop_it_stays_where_it_is(self, mac, monkeypatch, reads):
        mac.minimized = True
        app, fronted, allowed = mac.app(), [], iter([True] * reads + [False] * 9)
        monkeypatch.setattr(
            macos_ffi, "ax_set_true_bounded", lambda *_a: fronted.append(1) or (0, False)
        )
        with structured._collecting(None, structured.Leave(lambda: next(allowed), strict=False)):
            result = macos_driver.MacOSBackend().bring_forward(app)
        assert result.ok is False and fronted == [] and mac.minimized is (reads == 0)

    @pytest.mark.parametrize("takes", [True, False])
    @pytest.mark.parametrize("state", ["hidden", "minimized"])
    def test_an_app_that_comes_to_the_front_shows_its_window(self, mac, monkeypatch, state, takes):
        setattr(mac, state, True)
        app = mac.app()
        mac.takes = takes
        monkeypatch.setattr(macos_ffi, "ax_set_true_bounded", lambda *_a: (0, False))
        text = macos_driver.MacOSBackend().bring_forward(app).text
        assert mac.visible is takes
        assert ("is in front now" in text) is takes
        assert (effect.line(effect.TIMED_OUT) in text) is not takes

    @pytest.mark.parametrize("state", ["hidden", "minimized"])
    def test_a_press_and_a_value_do_not_show_the_window(self, mac, element, state):
        setattr(mac, state, True)
        driver, app = macos_driver.MacOSBackend(), mac.app()
        pressed = driver.click(app, _FIELD, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
        value = driver.set_value(app, _FIELD, "Beans")
        assert (pressed.ok, value.ok) == (True, True), (pressed.text, value.text)
        assert mac.log == [("AXPress", "off"), ("value", "off")]
        assert "shown" not in pressed.text + value.text

    def test_a_hidden_app_takes_text_and_keys(self, mac, element):
        mac.hidden = True
        driver, app = macos_driver.MacOSBackend(), mac.app()
        assert driver.type_text(app, _FIELD, "Beans").ok
        assert driver.press_key(app, _FIELD, "return").ok
        assert mac.log == [("type", "off"), ("key", "off")]
        assert element.borrowed is False

    def test_a_window_the_app_shows_by_itself_goes_back(self, mac, element, monkeypatch):
        """PowerPoint un-hides itself on Save."""
        mac.hidden = True

        def saves(_element, _action):
            mac.hidden = False
            return 0, False

        monkeypatch.setattr(macos_ffi, "ax_perform_bounded", saves)
        app = mac.app()
        result = macos_driver.MacOSBackend().click(
            app, _FIELD, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
        )
        assert mac.log == [("AXHidden", True)]
        assert "the app showed its window by itself, and it is hidden again" in result.text

    @pytest.mark.parametrize("state", ["hidden", "minimized"])
    def test_a_page_that_takes_no_press_yet_is_shown_for_its_switch(
        self, mac, element, monkeypatch, state
    ):
        """Its tree changes only while the page is drawn, and stays so when it is hidden again."""
        setattr(mac, state, True)
        awake: list[bool] = []
        monkeypatch.setattr(chromium_page_macos, "is_page_element", lambda *_: True)
        monkeypatch.setattr(chromium_page_macos, "takes_presses", lambda *_: bool(awake))
        monkeypatch.setattr(chromium_page_macos, "needs_switch", lambda *_: not awake)
        monkeypatch.setattr(chromium_page_macos, "live_actions", lambda *_: {"AXPress"})
        monkeypatch.setattr(chromium_page_macos, "ready", lambda *_: awake.append(mac.visible))
        monkeypatch.setattr(macos_driver, "_reports_disabled", lambda _element: False)
        monkeypatch.setattr(macos_ffi, "retain", lambda element: element)
        monkeypatch.setattr(macos_ffi, "release_all", lambda _refs: None)
        monkeypatch.setattr(macos_ffi, "same_element", lambda a, b: a == b)
        request = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
        result = macos_driver.MacOSBackend().click(mac.app(), _FIELD, request)
        assert result.ok and awake == [True], result.text
        assert getattr(mac, state) and f"shown for this and is {state} again" in result.text

    @pytest.mark.parametrize("state", ["hidden", "minimized"])
    def test_no_wheel_goes_to_a_window_that_is_not_drawn(self, mac, element, state):
        setattr(mac, state, True)
        result = macos_driver.MacOSBackend().scroll(mac.app(), _FIELD, "down", 1)
        assert result.ok is False
        assert mac.log == []


class TestAStop:
    """Pressed at any moment before the native call, and nothing reaches the app."""

    @pytest.fixture
    def stopped_late(self, mac, element, monkeypatch):
        """The Stop lands while the state of the window is read, which can take seconds."""
        mac.hidden = True
        read, late = window_state_macos._states, []

        def states(app):
            late.append(True)
            return read(app)

        monkeypatch.setattr(window_state_macos, "_states", states)
        return served_call.ServedCall(refusal=lambda: "stopped" if late else None)

    @pytest.mark.parametrize("verb", ["press", "action", "page of a scroll area", "value"])
    def test_a_late_one_still_holds_the_action_back(
        self, mac, element, monkeypatch, stopped_late, verb
    ):
        monkeypatch.setattr(set_value_macos, "write", _WRITE)
        monkeypatch.setattr(set_value_macos, "surface_of", lambda *_: None)
        monkeypatch.setattr(macos_ffi, "ax_set_str", lambda *_: (mac.did("value"), 0)[1])
        monkeypatch.setattr(macos_ffi, "ax_perform", lambda *_: (mac.did("action"), 0)[1])
        monkeypatch.setattr(macos_ffi, "release_all", lambda _refs: None)
        driver, app = macos_driver.MacOSBackend(), mac.app()
        with served_call.serving(stopped_late):
            if verb == "press":
                request = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
                result = driver.click(app, _FIELD, request)
            elif verb == "action":
                result = driver.perform_action(app, _FIELD, "AXPress")
            elif verb == "value":
                result = driver.set_value(app, _FIELD, "Beans")
            else:
                result = driver.scroll(app, _FIELD, "down", 1)
        assert (result.ok, result.text, mac.log) == (False, "stopped", [])


class TestShownForTheWork:
    @pytest.mark.parametrize("method", [CLICK_METHOD_SKY_CLICK, CLICK_METHOD_APP_POST])
    @pytest.mark.parametrize(
        ("state", "name"), [("hidden", "AXHidden"), ("minimized", "AXMinimized")]
    )
    def test_a_click_at_a_point_lands_on_the_screen(self, mac, state, name, method):
        setattr(mac, state, True)
        result = _click(mac, method)
        assert result.ok, result.text
        assert mac.log == [(name, False), ("click", "on the screen"), (name, True)]
        assert result.text.endswith(f"; its window was shown for this and is {state} again")
        assert mac.front is False

    def test_a_drag_does_too(self, mac):
        mac.hidden = True
        request = DragRequest(start=_POINT, end=(200.0, 300.0), method=CLICK_METHOD_APP_POST)
        assert macos_driver.MacOSBackend().drag(mac.app(), request).ok
        assert ("drag", "on the screen") in mac.log
        assert mac.hidden

    @pytest.mark.parametrize("verb", ["type", "key"])
    def test_keys_for_a_minimized_window_do_too(self, mac, element, verb):
        mac.minimized = True
        driver, app = macos_driver.MacOSBackend(), mac.app()
        result = (
            driver.type_text(app, _FIELD, "Beans")
            if verb == "type"
            else driver.press_key(app, _FIELD, "return")
        )
        assert mac.log == [("AXMinimized", False), (verb, "on the screen"), ("AXMinimized", True)]
        assert "is minimized again" in result.text
        assert element.borrowed is True, "a page out of the Dock takes no keys without it"

    @pytest.mark.parametrize("native", [True, False], ids=["a slide", "a page"])
    def test_keys_for_what_a_hidden_app_draws_itself_do_too(
        self, mac, element, monkeypatch, native
    ):
        """PowerPoint took no text for a slide while it was hidden, and a page did."""
        mac.hidden = True
        monkeypatch.setattr(type_text_macos, "is_native", lambda element: native)
        drawn = replace(_FIELD, role="AXLayoutArea")
        assert macos_driver.MacOSBackend().type_text(mac.app(), drawn, "Beans").ok
        assert ("type", "on the screen" if native else "off") in mac.log
        assert (element.borrowed, mac.hidden) == (native, True)

    def test_a_window_hidden_and_minimized_gets_both_back(self, mac):
        mac.hidden = mac.minimized = True
        assert _click(mac).ok
        assert [entry for entry in mac.log if entry[0] != "click"] == [
            ("AXHidden", False),
            ("AXMinimized", False),
            ("AXMinimized", True),
            ("AXHidden", True),
        ]

    def test_an_app_the_person_showed_meanwhile_gets_no_write(self, mac):
        """The write would bring a visible app to the front (measured)."""
        mac.hidden = True
        app = mac.app()
        mac.hidden = False
        assert _click(mac, app=app).ok
        assert mac.log == [("click", "on the screen")]
        assert mac.front is False

    @pytest.mark.parametrize("front", [True, None])
    def test_a_window_the_person_may_have_taken_stays(self, mac, monkeypatch, front):
        mac.hidden = True

        def click(**_kw):
            mac.did("click")
            mac.front = front

        monkeypatch.setattr(macos_skylight, "sky_click", click)
        result = _click(mac)
        assert ("AXHidden", True) not in mac.log
        assert "was hidden before and is on the user's screen now" in result.text

    def test_a_window_of_the_app_in_front_goes_back(self, mac):
        """Its app was in front before, so that says nothing about the person."""
        mac.minimized, mac.front = True, True
        assert "is minimized again" in _click(mac).text

    def test_an_error_puts_it_back_and_says_so(self, mac, monkeypatch):
        mac.hidden = True

        def fails(**_kw):
            raise ComputerUseError("the click could not be built")

        monkeypatch.setattr(macos_skylight, "sky_click", fails)
        result = _click(mac)
        assert result.ok is False
        assert mac.hidden
        assert "could not be built" in result.text and "is hidden again" in result.text

    def test_a_stop_before_it_is_shown_leaves_it_alone(self, mac):
        mac.hidden = True
        with served_call.serving(served_call.ServedCall(refusal=lambda: "stopped")):
            result = _click(mac)
        assert (result.ok, result.text, mac.log) == (False, "stopped", [])

    def test_a_stop_while_it_comes_up_sends_nothing(self, mac):
        mac.hidden = True
        call = served_call.ServedCall(refusal=lambda: None if mac.hidden else "stopped")
        with served_call.serving(call):
            result = _click(mac, CLICK_METHOD_APP_POST)
        assert (result.ok, mac.hidden) == (False, True)
        assert ("click", "on the screen") not in mac.log

    def test_a_window_the_action_closed_is_not_called_open(self, mac, monkeypatch):
        mac.minimized = True

        def closes(**_kw):
            mac.open = False

        monkeypatch.setattr(macos_skylight, "sky_click", closes)
        assert "screen now" not in _click(mac).text

    @pytest.mark.parametrize("both", [False, True], ids=["hidden", "hidden and minimized"])
    def test_an_app_whose_window_the_action_closed_is_hidden_again(self, mac, monkeypatch, both):
        """Its other windows came up with that one."""
        mac.hidden, mac.minimized = True, both

        def closes(**_kw):
            mac.open = False

        monkeypatch.setattr(macos_skylight, "sky_click", closes)
        text = _click(mac).text
        assert mac.hidden and mac.log[-1] == ("AXHidden", True)
        assert text.endswith("that closed the window, and the app is hidden again")

    @pytest.mark.parametrize("alive", [False, None], ids=["gone", "not collected yet"])
    def test_an_app_that_quit_with_its_window_is_not_called_open(self, mac, monkeypatch, alive):
        mac.hidden = True

        def quits(**_kw):
            mac.open, mac.front, mac.alive = False, None, alive

        monkeypatch.setattr(macos_skylight, "sky_click", quits)
        assert "screen" not in _click(mac).text

    @pytest.mark.parametrize("state", ["hidden", "minimized"])
    @pytest.mark.parametrize("answers", [True, False], ids=["for a second", "for good"])
    def test_a_window_that_cannot_be_read_is_not_taken_for_closed(
        self, mac, monkeypatch, state, answers
    ):
        """A busy app names no window. It is asked again, and told of when it stays silent."""
        setattr(mac, state, True)

        def click(**_kw):
            mac.busy_until = mac.clock + (1.0 if answers else 1000.0)

        monkeypatch.setattr(macos_skylight, "sky_click", click)
        text = _click(mac).text
        assert getattr(mac, state) is answers
        assert "closed" not in text
        if answers:
            assert text.endswith(f"was shown for this and is {state} again")
        else:
            assert f"its window was {state} before and is on the user's screen now" in text

    @pytest.mark.parametrize("why", ["more windows than are read", "one without its id"])
    def test_nor_is_one_that_the_list_does_not_settle(self, mac, monkeypatch, why):
        """The click opened other windows, and this one is not among those that were read."""
        mac.minimized = True

        def opens(**_kw):
            if why == "one without its id":
                mac.open, mac.unnamed = False, True
            else:
                mac.others = other_space_macos.MAX_AX_WINDOWS + 1

        monkeypatch.setattr(macos_skylight, "sky_click", opens)
        assert "its window was minimized before and is on the user's screen now" in _click(mac).text

    def test_one_missing_from_a_whole_list_is_closed(self, mac, monkeypatch):
        mac.minimized = True

        def closes(**_kw):
            mac.open, mac.others = False, other_space_macos.MAX_AX_WINDOWS

        monkeypatch.setattr(macos_skylight, "sky_click", closes)
        assert "screen now" not in _click(mac).text

    @pytest.mark.parametrize("verb", ["click", "press"])
    def test_nothing_is_sent_while_the_app_does_not_say_where_its_window_is(
        self, mac, element, verb
    ):
        mac.minimized, mac.busy_until = True, 1000.0
        app = mac.app()
        if verb == "click":
            result = _click(mac, app=app)
        else:
            request = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
            result = macos_driver.MacOSBackend().click(app, _FIELD, request)
        assert (result.ok, mac.log) == (False, [])

    def test_one_that_does_not_go_back_after_that_is_told(self, mac, monkeypatch):
        mac.hidden = True

        def closes(**_kw):
            mac.open = mac.takes = False

        monkeypatch.setattr(macos_skylight, "sky_click", closes)
        text = _click(mac).text
        assert "that closed the window, and the app, which was hidden before, is on the" in text
        assert "the app did not take it back. Tell the user" in text

    def test_a_stop_while_it_is_shown_puts_it_back(self, mac, monkeypatch):
        mac.hidden = True
        monkeypatch.setattr(macos_skylight, "sky_click", lambda **_kw: served_call.check())
        call = served_call.ServedCall(refusal=lambda: None if mac.hidden else "stopped")
        with served_call.serving(call):
            result = _click(mac)
        assert (result.ok, mac.hidden) == (False, True)

    def test_an_app_that_does_not_come_up_gets_nothing(self, mac):
        mac.hidden, mac.takes = True, False
        result = _click(mac)
        assert result.ok is False
        assert "it did not come up" in result.text
        assert [entry[0] for entry in mac.log] == ["AXHidden"]

    def test_an_app_that_does_not_go_back_is_told(self, mac, monkeypatch):
        mac.hidden = True

        def click(**_kw):
            mac.takes = False

        monkeypatch.setattr(macos_skylight, "sky_click", click)
        assert "the app did not take it back. Tell the user" in _click(mac).text

    def test_a_window_that_comes_up_elsewhere_takes_no_point(self, mac):
        mac.hidden, mac.comes_up_at = True, (500.0, 200.0, 300.0, 300.0)
        result = _click(mac)
        assert result.ok is False
        assert "came up in another place" in result.text
        assert ("click", "on the screen") not in mac.log
        assert mac.hidden

    def test_a_click_that_is_refused_anyway_does_not_show_it(self, mac, monkeypatch):
        mac.hidden = True
        monkeypatch.setattr(pointer_toolkit_macos, "refusal", lambda *_: "takes no such click")
        assert _click(mac).text == "takes no such click"
        assert _click(mac, CLICK_METHOD_GLOBAL).ok is False
        assert mac.log == []

    @pytest.mark.parametrize("verb", ["click", "drag"])
    def test_a_point_outside_the_window_does_not_show_it(self, mac, verb):
        mac.minimized = True
        driver, out = macos_driver.MacOSBackend(), (900.0, 250.0)
        if verb == "click":
            request = ClickRequest(method=CLICK_METHOD_APP_POST, point=out)
            result = driver.click(mac.app(), None, request)
        else:
            request = DragRequest(start=_POINT, end=out, method=CLICK_METHOD_APP_POST)
            result = driver.drag(mac.app(), request)
        assert (result.ok, mac.log) == (False, [])
        assert "outside" in result.text

    def test_a_drag_whose_way_leaves_the_window_does_not_show_it(self, mac):
        """Both ends are inside, and a curved drag bows out between them."""
        mac.minimized = True
        way = {"start": (110.0, 210.0), "end": (390.0, 210.0), "path": "curved", "steps": 32}
        request = DragRequest(method=CLICK_METHOD_APP_POST, **way)
        up = replace(request, start=(110.0, 490.0), end=(390.0, 490.0))
        results = [macos_driver.MacOSBackend().drag(mac.app(), one) for one in (request, up)]
        refused = [one for one in results if "outside" in one.text]
        assert len(refused) == 1, [one.text for one in results]
        assert [entry for entry in mac.log if entry[0] == "AXMinimized"] == [
            ("AXMinimized", False),
            ("AXMinimized", True),
        ], "shown for the other one alone"

    def test_an_element_that_changed_does_not_show_it(self, mac, element):
        mac.minimized = True
        element.answer = lookup_drift.refused(3, None)
        assert macos_driver.MacOSBackend().type_text(mac.app(), _FIELD, "Beans").ok is False
        assert mac.log == []

    def test_the_rect_a_point_is_checked_by_is_known_in_every_state(self, mac):
        mac.hidden = True
        assert macos_driver.MacOSBackend().window_bounds(mac.app()) == _FRAME
        assert apps_macos.window_bounds(_WINDOW, _PID) is None

    def test_a_second_call_waits_for_the_first_to_put_it_back(self, mac, monkeypatch):
        mac.hidden = True
        monkeypatch.setattr(served_call, "TURN_WAIT_SECS", 0.0)
        with window_state_macos._lock:
            result = _click(mac)
        assert (result.ok, mac.log) == (False, [])
        assert "another call is typing or clicking" in result.text


class TestAPicture:
    @pytest.fixture
    def read(self, mac, monkeypatch):
        def snap(app, _req):
            secure = (ElementRec(index=0, role="AXTextField", secure=True),)
            elements = secure if read.secure else (_FIELD,)
            return Snapshot(app=app, elements=elements, has_secure=read.secure, window_title="Plan")

        def capture(snapshot, **_kw):
            mac.did("picture")
            return replace(snapshot, image_jpeg=b"jpeg")

        def read(want_image=True):
            result = macos_driver.MacOSBackend().snapshot(mac.app(), _req(want_image=want_image))
            assert result.ok, result.text
            return result.snapshot

        read.secure = False
        monkeypatch.setattr(snapshot_macos, "build_snapshot", snap)
        monkeypatch.setattr(capture_macos, "capture_snapshot_image", capture)
        return read

    @pytest.mark.parametrize("state", ["hidden", "minimized"])
    def test_a_window_nobody_sees_is_not_shown_for_one(self, mac, read, state):
        setattr(mac, state, True)
        snap = read()
        assert (snap.image_omitted, snap.image_jpeg, mac.log) == (OMITTED_OFF_SCREEN, b"", [])
        text = render.render_tree(snap, text_limit=200)
        assert (
            "no picture of a window that is not on the screen; the tree above is complete" in text
        )

    def test_a_read_without_one_does_not_speak_of_it(self, mac, read):
        mac.hidden = True
        assert read(want_image=False).image_omitted == ""

    def test_a_picture_that_would_be_withheld_keeps_its_own_reason(self, mac, read):
        mac.hidden, read.secure = True, True
        assert read().image_omitted == ""
        assert mac.log == []


@pytest.mark.parametrize("state", ["hidden", "minimized"])
def test_an_app_with_only_a_refused_window_is_not_launched_again(mac, state):
    setattr(mac, state, True)
    mac.title = "Kiro Crew"
    who = LaunchIdentity(key="", display="Slides")
    assert macos_driver._running_app(who) is None
    assert apps_macos.runs_unusable(who) is True
    assert apps_macos.runs_unusable(LaunchIdentity(key="", display="Notes")) is False


def test_a_second_launch_says_that_the_app_is_hidden():
    app = AppRef(name="Slides", pid=_PID, window_title="Plan", off_screen=OFF_HIDDEN)
    assert "which is hidden, so it was NOT launched again" in backend.running_refusal("S", app).text


def test_no_pointer_motion_is_drawn_for_a_window_nobody_sees(monkeypatch):
    drawn: list[tuple] = []
    monkeypatch.setattr(overlay, "show_pointer_motion", lambda *a, **kw: drawn.append(a))
    svc = SimpleNamespace(click=lambda *a, **kw: "", drag=lambda *a, **kw: "")
    app = AppRef(name="Slides", pid=_PID, window_id=_WINDOW, off_screen=OFF_HIDDEN)
    click = ClickRequest(method=CLICK_METHOD_GLOBAL, point=_POINT)
    drag = DragRequest(start=_POINT, end=(200.0, 300.0), method=CLICK_METHOD_GLOBAL)
    for name, request in ((TOOL_CLICK, click), (TOOL_DRAG, drag)):
        tools._perform(name, {}, svc, app, None, "", request, budget=_req(), session_key="s")
    assert drawn == []
