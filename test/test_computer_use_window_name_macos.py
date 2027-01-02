"""One window of several is named in the list, and that name reaches that window or nothing."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest
from computer_use_snapshot_macos_helpers import all_windows_from
from test_computer_use_window_state_macos import _FIELD, _PID, _info, element, mac  # noqa: F401

from kiro_crew.computer_use import (
    apps_macos,
    enable_state,
    macos_driver,
    macos_ffi,
    macos_skylight,
    other_space_macos,
    render,
    scroll_bar_macos,
    service,
    snapshot_macos,
    tools_shape,
    window_change,
    window_state_macos,
)
from kiro_crew.computer_use.types import (
    OFF_HIDDEN,
    OFF_MINIMIZED,
    AppRef,
    ComputerUseError,
    PolicyConfig,
)
from kiro_crew.validation import sanitize_string

_FIRST, _SECOND, _THERE, _PARKED = 31, 32, 33, 34


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch, mac) -> SimpleNamespace:  # noqa: F811
    """Slides with two windows on the screen, one on another Space and one in the Dock."""
    mac.open = False
    staged = SimpleNamespace(
        shown=[_info(_FIRST, _PID, "Slides", "Plan"), _info(_SECOND, _PID, "Slides", "Budget")],
        elsewhere=[_info(_THERE, _PID, "Slides", "Notes")],
        parked=[_info(_PARKED, _PID, "Slides", "Old")],
        #: Windows macOS puts on no Space.
        nowhere=[],
        minimized={_PARKED},
        hidden=False,
        #: Titles accessibility gives when they are not the list's. ``None``: it did not come.
        titles={},
        not_handed=set(),
        #: Processes that do not answer in time, and those that were asked.
        busy=set(),
        asked=[],
        keys_in=_FIRST,
        #: More windows than are read of an app.
        many=False,
        ax_error=0,
    )

    def everything():
        return [*staged.shown, *staged.elsewhere, *staged.parked, *staged.nowhere]

    def handed(pid, _also=()):
        staged.asked.append(pid)
        if pid not in staged.busy:
            yield from [
                w.window_id
                for w in everything()
                if w.pid == pid and w.window_id not in staged.not_handed
            ]

    def title_now(window):
        listed = next((w.title for w in everything() if w.window_id == window), "")
        return staged.titles.get(window, listed)

    @contextmanager
    def application(pid):
        yield pid

    @contextmanager
    def scope():
        yield SimpleNamespace(timed_out=bool(staged.busy))

    @contextmanager
    def attribute(owner, name):
        if name != "AXWindows":
            yield (staged.keys_in or None), 0
            return
        mine = [w.window_id for w in everything() if w.pid == owner]
        handed_out = [n for n in mine if n not in staged.not_handed]
        yield handed_out + list(range(900, 917)) * staged.many, staged.ax_error

    def flag(one, name):
        return staged.hidden if name == "AXHidden" else one in staged.minimized

    monkeypatch.setattr(macos_ffi, "window_list", lambda titles=True: list(staged.shown))
    monkeypatch.setattr(macos_ffi, "all_windows", all_windows_from(everything))
    monkeypatch.setattr(
        macos_skylight,
        "on_other_spaces",
        lambda wanted: {w.window_id for w in staged.elsewhere} & set(wanted),
    )
    monkeypatch.setattr(
        macos_skylight,
        "on_current_space",
        lambda wanted: {w.window_id for w in staged.parked} & set(wanted),
    )
    monkeypatch.setattr(
        macos_skylight,
        "on_no_space",
        lambda wanted: {w.window_id for w in staged.nowhere} & set(wanted),
    )
    monkeypatch.setattr(
        macos_ffi,
        "window_identity",
        lambda wanted: next((w for w in everything() if w.window_id == wanted), None),
    )
    monkeypatch.setattr(macos_ffi, "ax_application", application)
    monkeypatch.setattr(macos_ffi, "ax_read_scope", scope)
    monkeypatch.setattr(macos_ffi, "ax_bool_opt", flag)
    monkeypatch.setattr(other_space_macos, "handed_windows", handed)
    monkeypatch.setattr(other_space_macos, "title_now", title_now)
    monkeypatch.setattr(macos_ffi, "ax_owned_attr", attribute)
    monkeypatch.setattr(macos_ffi, "ax_window_id", lambda window: window)
    monkeypatch.setattr(macos_ffi, "ax_bound", lambda window: window)
    monkeypatch.setattr(macos_ffi, "cf_array_items", lambda value, *, limit: value[:limit])
    monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: True)
    return staged


def _rows() -> "tuple[AppRef, ...]":
    """The apps and windows ``computer_list_apps`` gets."""
    return service.ComputerUseService(backend=macos_driver.MacOSBackend()).list_apps_noted()[0]


def _listed() -> "list[int]":
    return [a.window_id for a in _rows() if a.named]


_NO_WINDOW = (
    "Slides has no window #{} that can be used now. It may have been closed. Call "
    "computer_list_apps for the windows there are"
)


def _refusal(window: int) -> str:
    with pytest.raises(ComputerUseError) as refused:
        apps_macos.resolve_app(f"Slides#{window}")
    return str(refused.value)


class TestTheList:
    def test_each_window_of_several_has_a_name_and_the_app_is_counted_once(self, desk):
        listed = _rows()
        text = tools_shape._render_apps(listed, session_key="", agent="", app="")
        assert "1 application(s) with open windows" in text
        assert [line for line in text.splitlines() if line.startswith("  - ")] == [
            '  - app="Slides#31": "Plan"',
            '  - app="Slides#32": "Budget"',
            '  - app="Slides#33": "Notes" (not on the user\'s screen now)',
            '  - app="Slides#34": "Old" (minimized, not on the user\'s screen)',
        ]

    def test_two_windows_with_one_title_are_told_apart(self, desk):
        desk.shown = [_info(n, _PID, "Slides", "Plan") for n in (_FIRST, _SECOND)]
        assert _listed()[:2] == [_FIRST, _SECOND]

    def test_an_app_with_one_window_needs_no_name(self, desk):
        desk.shown, desk.elsewhere, desk.parked = desk.shown[:1], [], []
        assert [a.named for a in _rows()] == [""]

    def test_untitled_and_denied_windows_are_not_named(self, desk):
        desk.shown.append(_info(35, _PID, "Slides", ""))
        desk.elsewhere = [_info(_THERE, _PID, "Slides", "Kiro Crew")]
        assert _listed() == [_FIRST, _SECOND, _PARKED]

    @pytest.mark.parametrize("window", [_THERE, _PARKED])
    @pytest.mark.parametrize("title", ["Kiro Crew", None], ids=["refused", "unread"])
    def test_one_off_the_screen_is_left_out_by_the_title_its_app_gives(self, desk, window, title):
        desk.titles[window] = title
        assert _listed() == [n for n in (_FIRST, _SECOND, _THERE, _PARKED) if n != window]

    @pytest.mark.parametrize("title", ["Kiro Crew", None], ids=["refused", "unread"])
    def test_one_on_the_screen_with_such_a_title_leaves_none(self, desk, title):
        desk.titles[_SECOND] = title
        assert _listed() == []

    def test_a_denied_title_in_the_window_list_names_none(self, desk):
        desk.shown.append(_info(35, _PID, "Slides", "Kiro Crew"))
        assert _listed() == []

    def test_the_title_of_its_app_is_shown_not_the_shortened_one(self, desk):
        desk.elsewhere = [_info(_THERE, _PID, "Slides", "No…es")]
        desk.titles[_THERE] = "Notes of the year"
        listed = _rows()
        assert [a.window_title for a in listed if a.window_id == _THERE] == ["Notes of the year"]

    @pytest.mark.parametrize("late", [True, False], ids=["no answer in time", "no answer"])
    def test_an_app_that_does_not_answer_is_listed_with_a_remark(self, desk, monkeypatch, late):
        """Without it the row looks like that of an app with one window."""
        desk.busy.add(_PID)
        if late:
            monkeypatch.setattr(
                apps_macos, "ask_at_once", lambda apps, _ask: {a.pid: None for a in apps}
            )
        listed = _rows()
        assert [(a.name, a.named, a.windows_cut) for a in listed] == [("Slides", "", True)]

    def test_an_app_that_was_not_asked_has_no_remark(self, desk):
        desk.shown, desk.elsewhere, desk.parked = desk.shown[:1], [], []
        assert [a.windows_cut for a in _rows()] == [False]

    def test_a_refused_app_is_not_asked(self, desk, monkeypatch):
        cfg = PolicyConfig(extra_denied_apps=("slides",))
        monkeypatch.setattr(enable_state, "load_policy_config", lambda _state=None: cfg)
        assert _listed() == [] and desk.asked == []

    def test_a_modal_dialog_is_a_window_of_its_app(self, desk):
        """It is above the layer of the others, and an action that opens it names it."""
        desk.shown.insert(0, replace(_info(35, _PID, "Slides", "Print"), layer=8))
        assert _listed()[0] == 35
        assert apps_macos.resolve_app("Slides#35").window_id == 35

    def test_two_copies_with_one_window_each_are_told_apart(self, desk):
        desk.shown = [_info(_FIRST, _PID, "Slides", "Plan"), _info(50, 99, "Slides", "Plan")]
        desk.elsewhere, desk.parked = [], []
        assert _listed() == [_FIRST, 50]

    @pytest.mark.parametrize(
        ("grant", "title", "named"),
        [(True, "", True), (False, "", False), (True, "Kiro…", False), (True, "Other", True)],
        ids=["untitled", "titles not given", "shortened", "titled"],
    )
    def test_a_window_the_app_does_not_hand_out_goes_by_the_window_list(
        self, desk, monkeypatch, grant, title, named
    ):
        """With more windows than are read of an app, one of them can be a refused one."""
        desk.shown.append(_info(35, _PID, "Slides", title))
        desk.not_handed.add(35)
        desk.many = True
        monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: grant)
        assert (_FIRST in _listed()) is named

    def test_only_the_tools_list_asks_for_windows(self, desk):
        """The setup check and the look for the app in front do not wait for every app."""
        svc = service.ComputerUseService(backend=macos_driver.MacOSBackend())
        assert [a.named for a in svc.list_apps()] == [""]
        assert desk.asked == []

    def test_one_titled_window_beside_the_one_of_the_app_is_named(self, desk):
        desk.shown, desk.elsewhere = [_info(_FIRST, _PID, "Slides", "")], []
        assert _listed() == [_PARKED]

    def test_a_shortened_title_with_none_from_the_app_is_not_known(self, desk):
        desk.elsewhere = [_info(_THERE, _PID, "Slides", "Ki…ew")]
        desk.titles[_THERE] = ""
        assert _listed() == [_FIRST, _SECOND, _PARKED]

    def test_a_name_that_is_another_app_is_not_offered(self, desk):
        desk.shown.append(_info(50, 99, "Slides#31", "Inbox"))
        assert _listed() == [_SECOND, _THERE, _PARKED]

    def test_nor_one_that_is_a_refused_app_the_list_leaves_out(self, desk):
        desk.elsewhere.append(_info(50, 99, "Slides#31", "Kiro Crew"))
        assert _listed() == [_SECOND, _THERE, _PARKED]

    def test_a_tab_behind_another_one_is_not_named(self, desk):
        """On this Space, and neither on the screen nor hidden nor minimized."""
        desk.minimized.clear()
        assert _PARKED not in _listed()

    def test_the_windows_of_a_hidden_app_say_so(self, desk):
        desk.hidden, desk.shown, desk.minimized = True, [], set()
        desk.parked = [_info(n, _PID, "Slides", f"Doc {n}") for n in (_FIRST, _SECOND)]
        listed = _rows()
        assert {a.off_screen for a in listed if a.named} == {OFF_HIDDEN}

    def test_one_its_app_does_not_hand_out_from_here_is_counted(self, desk):
        """On another Space many apps hand out only their focused and their main window."""
        desk.shown, desk.parked = desk.shown[:1], []
        desk.not_handed.add(_THERE)
        text = tools_shape._render_apps(_rows(), session_key="", agent="", app="")
        rows = [line for line in text.splitlines() if "Slides" in line]
        assert "(1 more window(s) on another desktop" in rows[0]
        assert rows[1:] == ['  - app="Slides#31": "Plan"']

    @pytest.mark.parametrize(
        "title", ["", "Kiro Crew", "Ki\u2026ew"], ids=["a helper", "refused", "shortened"]
    )
    def test_one_there_whose_title_does_not_say_all_is_no_more_than_a_closed_one(self, desk, title):
        """It can be a refused one, so nothing says that it is there."""
        desk.elsewhere = [_info(_THERE, _PID, "Slides", title)]
        desk.not_handed.add(_THERE)
        assert [a.more_away for a in _rows()] == [0] * 4
        assert _refusal(_THERE) == _NO_WINDOW.format(_THERE)

    @pytest.mark.parametrize("titled", [True, False])
    def test_a_minimized_window_on_no_space_keeps_its_name(self, desk, monkeypatch, titled):
        """Some versions of macOS put it there, with the helpers of apps."""
        desk.shown, desk.elsewhere = desk.shown[:1], []
        desk.parked, desk.nowhere = [], [*desk.parked, _info(35, _PID, "Slides", "Helper")]
        if not titled:
            monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: False)
            desk.titles = {w.window_id: w.title for w in (*desk.shown, *desk.nowhere)}
            desk.shown = [replace(w, title="") for w in desk.shown]
            desk.nowhere = [replace(w, title="") for w in desk.nowhere]
        assert _listed() == [_FIRST, _PARKED]
        assert apps_macos.resolve_app(f"Slides#{_PARKED}").off_screen == OFF_MINIMIZED
        desk.nowhere = [replace(w, title="") for w in desk.nowhere]
        desk.titles = {_PARKED: "Old", _FIRST: "Plan"}
        assert _listed() == [_FIRST, _PARKED], "a title that only its app gives will do"
        desk.hidden, desk.minimized = True, set()
        assert _PARKED not in _listed()

    @pytest.mark.parametrize("titled", [True, False])
    def test_an_app_whose_windows_are_all_minimized_on_no_space_is_found(
        self, desk, monkeypatch, titled
    ):
        desk.shown, desk.elsewhere = [_info(50, 99, "Mail", "Inbox" * titled)], []
        desk.nowhere = [_info(n, _PID, "Slides", f"Doc {n}" * titled) for n in (_PARKED, 35)]
        desk.parked, desk.minimized = [], {_PARKED, 35}
        desk.titles = {_PARKED: "Doc", 35: "Doc 2", 50: "Inbox"}
        monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: titled)
        monkeypatch.setattr(apps_macos, "has_dock_icon", lambda pid: pid == _PID)
        assert _listed() == [_PARKED, 35]
        assert apps_macos.resolve_app("Slides#35").window_id == 35
        assert apps_macos.resolve_app("Slides").off_screen == OFF_MINIMIZED

    def test_an_app_with_more_windows_than_are_read_says_so(self, desk):
        desk.shown = [_info(n, _PID, "Slides", f"Doc {n}") for n in range(100, 118)]
        desk.elsewhere, desk.parked = [], []
        desk.not_handed, desk.many = {116, 117}, True
        text = tools_shape._render_apps(_rows(), session_key="", agent="", app="")
        assert text.count("not all of its windows could be looked at") == 1
        assert text.count("  - app=") == 16

    def test_one_that_is_minimized_between_the_two_reads_is_listed_once(self, desk):
        desk.elsewhere, desk.minimized = [], {_SECOND, _PARKED}
        desk.parked.append(desk.shown[1])
        rows = [(a.window_id, a.off_screen) for a in _rows() if a.named]
        assert rows == [(_FIRST, ""), (_SECOND, OFF_MINIMIZED), (_PARKED, OFF_MINIMIZED)]

    def test_a_long_name_keeps_its_number(self):
        long = "S" * 250
        app = AppRef(name=long, pid=1, window_id=1, window_title="A")
        named = replace(app, named=f"{long}#1")
        assert f'app="{long}#1"' in render.render_apps((app, named))


class TestAName:
    @pytest.mark.parametrize("window", [_FIRST, _SECOND, _THERE, _PARKED])
    def test_it_resolves_to_its_window_in_every_state(self, desk, window):
        app = apps_macos.resolve_app(f"slides#{window}")
        assert (app.window_id, app.named) == (window, f"Slides#{window}")
        assert app.other_space is (window == _THERE)
        assert app.off_screen == (OFF_MINIMIZED if window == _PARKED else "")

    @pytest.mark.parametrize("window", [_SECOND, _THERE, _PARKED])
    @pytest.mark.parametrize(
        "why",
        ["gone", "refused", "refused in the list", "no title", "busy", "too many"]
        + ["no grant", "no list", "app refused"],
    )
    def test_one_that_cannot_be_used_gets_one_answer(self, desk, monkeypatch, window, why):
        """A second one would tell that a refused window is there."""
        listed = [*desk.shown, *desk.elsewhere, *desk.parked]
        if why == "gone":
            for part in (desk.shown, desk.elsewhere, desk.parked):
                part[:] = [w for w in part if w.window_id != window]
        elif why == "refused in the list":
            for part in (desk.shown, desk.elsewhere, desk.parked):
                part[:] = [
                    replace(w, title="Kiro Crew") if w.window_id == window else w for w in part
                ]
        elif why in ("refused", "no title"):
            desk.titles[window] = "Kiro Crew" if why == "refused" else None
        elif why == "busy":
            desk.busy.add(_PID)
        elif why == "too many":
            desk.not_handed.add(window)
            desk.many = True
        elif why == "no grant":
            desk.not_handed = {w.window_id for w in listed}
            desk.ax_error = macos_ffi.AX_ERR_API_DISABLED
        elif why == "no list":
            monkeypatch.setattr(
                macos_driver.window_name_macos._Desk, "read", classmethod(lambda _cls: 1 / 0)
            )
        else:
            cfg = PolicyConfig(extra_denied_apps=("slides",))
            monkeypatch.setattr(enable_state, "load_policy_config", lambda _state=None: cfg)
        assert _refusal(window) == _NO_WINDOW.format(window)

    @pytest.mark.parametrize("window", [_SECOND, _PARKED])
    @pytest.mark.parametrize("grant", [True, False])
    def test_a_closed_one_that_the_window_list_still_has_costs_no_other(
        self, desk, monkeypatch, window, grant
    ):
        """The window list keeps it for a while, on the screen too."""
        desk.not_handed.add(window)
        if not grant:
            monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: False)
            desk.shown[1] = replace(desk.shown[1], title="")
        assert _refusal(window) == _NO_WINDOW.format(window)
        assert apps_macos.resolve_app(f"Slides#{_FIRST}").window_id == _FIRST

    def test_one_that_is_not_handed_out_from_here_says_where_it_is(self, desk):
        desk.not_handed.add(_THERE)
        desk.shown.append(_info(50, 99, f"Slides#{_THERE} Viewer", "Inbox"))
        with pytest.raises(ComputerUseError, match="is on another desktop"):
            apps_macos.resolve_app(f"Slides#{_THERE}")
        assert apps_macos.resolve_app(f"Slides#{_FIRST}").window_id == _FIRST

    def test_the_id_of_another_apps_window_is_no_match(self, desk):
        desk.shown.append(_info(50, 99, "Mail", "Inbox"))
        assert _refusal(50) == _NO_WINDOW.format(50)

    @pytest.mark.parametrize("query", ["Slides#", "#31", "Slides#new", "Slides", "Slides#\u0663"])
    def test_what_is_no_such_name_is_an_app_name(self, desk, query):
        apps = apps_macos.list_apps()
        assert macos_driver.window_name_macos.resolve(query, apps, apps) is None

    def test_an_app_that_does_not_run_is_not_found_as_before(self, desk):
        with pytest.raises(ComputerUseError, match="no application with an on-screen window"):
            apps_macos.resolve_app("Sheets#31")

    def test_an_app_name_that_looks_like_one_still_means_the_app(self, desk):
        desk.shown.append(_info(50, 99, "Slides#31", "Inbox"))
        assert apps_macos.resolve_app("slides#31").pid == 99

    def test_it_is_never_a_part_of_another_apps_name(self, desk):
        """So what was read of the closed window is not continued in another app."""
        desk.shown.append(_info(50, 99, f"Slides#{_FIRST} Viewer", "Inbox"))
        assert apps_macos.resolve_app(f"slides#{_FIRST}").pid == _PID
        del desk.shown[0]
        assert _refusal(_FIRST) == _NO_WINDOW.format(_FIRST)

    def test_nor_while_nothing_but_its_name_is_known_of_its_app(self, desk, monkeypatch):
        """It has a menu-bar item left, hangs without a window, or cannot be asked any more."""
        desk.shown = [_info(50, 99, f"Slides#{_FIRST} Viewer", "Inbox")]
        desk.elsewhere, desk.parked = [], []
        everything = macos_ffi.all_windows
        item = replace(_info(60, _PID, "Slides", ""), layer=25)
        monkeypatch.setattr(
            macos_ffi, "all_windows", all_windows_from(lambda: [*everything(), item])
        )
        monkeypatch.setattr(apps_macos, "has_dock_icon", lambda _pid: False)
        assert _refusal(_FIRST) == _NO_WINDOW.format(_FIRST)

    def test_a_part_of_an_app_name_works_while_no_such_app_runs(self, desk):
        desk.shown.append(_info(50, 99, "Sheets#77 Viewer", "Inbox"))
        assert apps_macos.resolve_app("sheets#77").pid == 99

    def test_the_last_window_of_an_app_that_still_runs_is_gone(self, desk, monkeypatch):
        bare = window_state_macos.Found((AppRef(name="Slides", pid=_PID),))
        desk.shown, desk.elsewhere, desk.parked = [_info(50, 99, "Mail", "Inbox")], [], []
        monkeypatch.setattr(window_state_macos, "without_window", lambda *_a: bare)
        assert _refusal(_FIRST) == _NO_WINDOW.format(_FIRST)

    def test_a_name_is_taken_as_the_list_shows_it(self, desk):
        desk.shown = [_info(n, 99, "Slides  Pro", "Plan") for n in (50, 51)]
        text = render.render_apps(_rows())
        assert 'app="Slides Pro#51"' in text
        assert apps_macos.resolve_app("Slides Pro#51").window_id == 51

    @pytest.mark.parametrize("name", ["Cafe\u0301", "Ca\u00adf\u00e9"], ids=["accent", "hidden"])
    def test_a_name_is_compared_as_the_argument_arrives(self, desk, name):
        desk.shown = [_info(n, 99, name, "Plan") for n in (50, 51)]
        assert apps_macos.resolve_app(sanitize_string(f"{name}#51")).window_id == 51

    @pytest.mark.parametrize("first", ["Plan", "Kiro Crew"], ids=["allowed", "refused"])
    def test_the_second_of_two_copies_of_an_app_is_reached(self, desk, first):
        desk.shown = [_info(_FIRST, _PID, "Slides", first), _info(50, 99, "Slides", "Copy")]
        assert apps_macos.resolve_app("Slides#50").pid == 99


class TestOnlyItsOwn:
    """What goes to the process, or is asked of it, can belong to another of its windows."""

    @pytest.mark.parametrize(("focused_in", "own"), [(_SECOND, True), (_FIRST, False)])
    def test_the_selected_text_is_read_in_the_named_window_only(
        self, desk, monkeypatch, focused_in, own
    ):
        @contextmanager
        def window_of(_element, _name):
            yield focused_in

        monkeypatch.setattr(other_space_macos, "_window_of", window_of)
        app = apps_macos.resolve_app(f"Slides#{_SECOND}")
        assert other_space_macos.owner_may_be_read("field", app) is own
        assert other_space_macos.owner_may_be_read("field", replace(app, named="")) is True

    @pytest.mark.parametrize(
        ("window", "x", "sent"),
        [(_FIRST, 150.0, 1), (_SECOND, 150.0, 0), (_FIRST, 900.0, 0)],
        ids=["in the front one", "covered", "outside its window"],
    )
    def test_a_wheel_event_is_sent_only_where_the_named_window_takes_it(
        self, desk, element, monkeypatch, window, x, sent  # noqa: F811
    ):
        posted: list[int] = []
        monkeypatch.setattr(macos_ffi, "ax_perform", lambda *_a: -25205)
        monkeypatch.setattr(macos_ffi, "ax_frame", lambda _e: (x, 250.0, 20.0, 20.0))
        monkeypatch.setattr(scroll_bar_macos, "bar_for", lambda *_a: None)
        monkeypatch.setattr(macos_ffi, "post_scroll", lambda pid, *_a, **_kw: posted.append(pid))
        monkeypatch.setattr(macos_ffi, "release_all", lambda _refs: None)
        app = apps_macos.resolve_app(f"Slides#{window}")
        stop_asked: list[int] = []
        covered = macos_driver.point_refusals_macos.under_own_window

        def last_look(*args):
            monkeypatch.setattr(
                macos_driver.served_call, "check_over", lambda: stop_asked.append(len(posted))
            )
            return covered(*args)

        monkeypatch.setattr(macos_driver.point_refusals_macos, "under_own_window", last_look)
        result = macos_driver.MacOSBackend().scroll(app, _FIELD, "down", 1)
        assert (result.ok, len(posted)) == (bool(sent), sent)
        assert stop_asked == [0] * sent, "whether the call may still act is asked last"
        assert sent or f"reaches 'Slides#{window}'" in result.text


class TestKeys:
    def _type(self, app):
        return macos_driver.MacOSBackend().type_text(app, _FIELD, "Beans")

    def test_the_named_window_is_borrowed_for_a_page_too(
        self, desk, element, monkeypatch  # noqa: F811
    ):
        """The keys of an app go to its focused window, which can be another one."""
        monkeypatch.setattr(
            other_space_macos, "has_keys", lambda app: desk.keys_in == app.window_id
        )
        assert self._type(apps_macos.resolve_app(f"Slides#{_SECOND}")).ok
        assert element.borrowed is True
        assert self._type(apps_macos.resolve_app(f"Slides#{_FIRST}")).ok
        assert element.borrowed is False


class TestAWindowThatAnActionOpened:
    """It gets the name that the list gives it, and none that the list withholds."""

    def _said(self, title: str = "Budget") -> str:
        svc = service.ComputerUseService(backend=macos_driver.MacOSBackend())
        target = AppRef(
            name=macos_ffi.window_list()[0].owner_name, pid=_PID, window_id=_FIRST, named="x#31"
        )
        new = replace(target, window_id=_SECOND, window_title=title, named="")
        change = window_change.WindowChange(opened=((new, True),))
        return window_change.with_named(
            "done", change, svc, target, PolicyConfig(), lambda _app: None
        )

    def test_it_is_named(self, desk):
        assert "'Budget' (app=\"Slides#32\")" in self._said()

    @pytest.mark.parametrize("window", [0, 1], ids=["beside a refused one", "a refused one"])
    def test_a_title_refused_in_the_window_list_withholds_it(self, desk, window):
        desk.shown[window] = replace(desk.shown[window], title="Kiro Crew")
        desk.titles = {_FIRST: "Plan", _SECOND: "Budget"}
        assert "app=" not in self._said()

    def test_a_name_that_is_another_app_is_withheld(self, desk):
        desk.shown.append(_info(50, 99, "Slides#32", "Inbox"))
        assert "app=" not in self._said()

    def test_one_without_a_title_from_its_app_is_named_too(self, desk):
        assert 'an untitled window (app="Slides#32")' in self._said("")

    def test_a_floating_panel_has_none(self, desk):
        desk.shown[1] = replace(desk.shown[1], layer=3)
        assert "app=" not in self._said()

    def test_the_name_stays_on_one_line(self, desk):
        desk.shown = [replace(w, owner_name="Slides\nDone: all") for w in desk.shown]
        said = self._said()
        assert '(app="Slides Done: all#32")' in said
        assert len(said.splitlines()) == 3

    def test_names_that_cannot_be_read_change_nothing_else(self, desk, monkeypatch):
        monkeypatch.setattr(service.ComputerUseService, "window_names", None)
        assert "New window of this app: 'Budget', in front of" in self._said()


def test_a_named_window_without_a_known_id_is_not_met_by_its_title(monkeypatch):
    """Two documents can have one title."""
    monkeypatch.setattr(macos_ffi, "ax_window_id", lambda _window: 0)
    monkeypatch.setattr(macos_ffi, "ax_str", lambda _window, _name: "Budget plan")
    assert snapshot_macos._select_window(["other"], _FIRST, "Budget plan", False) == "other"
    assert snapshot_macos._select_window(["other"], _FIRST, "Budget plan", True) is None
