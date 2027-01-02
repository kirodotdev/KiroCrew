"""The macOS side of a menu that is confirmed, a box's state and a walk that ends in time.

What these tests pin:

* return, enter and space on an item of an open menu press that item, in the keyboard's turn,
  and any other key goes as before, as does one for an item that takes no press;
* a check box that is ticked in part reads as mixed;
* a read with an end sends nothing after it and waits for no page to appear.
"""

# flake8: noqa: F811

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _FakeFn
from test_computer_use_window_state_macos import (  # noqa: F401 -- fixtures, by name
    _Mac,
    element,
    mac,
)

from kiro_crew.computer_use import (
    chromium_page_macos,
    macos_driver,
    macos_ffi,
    render,
    snapshot_macos,
    type_text_macos,
    walk_stop,
    window_state_macos,
)
from kiro_crew.computer_use.types import ComputerUseError, ElementRec

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_ITEM = ElementRec(index=4, role="AXMenuItem", title="Woodwork", actions=("AXPress",))


class TestReturnOnAnItemOfAnOpenMenu:
    @pytest.mark.parametrize("key", ["return", "enter", "space"])
    def test_it_presses_the_item(self, mac, element, key):
        result = macos_driver.MacOSBackend().press_key(mac.app(), _ITEM, key)
        assert (result.ok, result.text) == (
            True,
            f"pressed element 4, as {key} does in an open menu",
        )
        assert [what for what, _ in mac.log] == ["AXPress"]

    def test_it_waits_for_the_turn_of_the_keyboard(self, mac, element, monkeypatch):
        """Another call may be typing: the item could switch its document."""
        mac.hidden = True
        turns = []
        monkeypatch.setattr(
            type_text_macos,
            "in_turn",
            lambda send: (turns.append(window_state_macos._lock.locked()), send())[1],
        )
        assert macos_driver.MacOSBackend().press_key(mac.app(), _ITEM, "return").ok
        assert turns == [False]  # taken ahead of the window's, as when text is typed

    @pytest.mark.parametrize(("picks", "does"), [((), "key"), (("AXPick",), "AXPress")])
    def test_the_chosen_one_of_a_list_in_a_page_gets_the_key(self, mac, element, picks, does):
        """A press there takes the choice back. A menu that macOS draws has it once more."""
        chosen = replace(_ITEM, traits=("selected",), actions=("AXPress", *picks))
        assert macos_driver.MacOSBackend().press_key(mac.app(), chosen, "return").ok
        assert [what for what, _ in mac.log] == [does]

    @pytest.mark.parametrize("key", ["down", "escape"])
    def test_another_key_is_sent(self, mac, element, key):
        assert macos_driver.MacOSBackend().press_key(mac.app(), _ITEM, key).ok
        assert [what for what, _ in mac.log] == ["key"]


@pytest.mark.parametrize(("number", "says"), [(1, " (on)"), (0, " (off)"), (2, " (mixed)")])
def test_a_box_reads_as_what_macos_has_for_it(fakes, number, says):
    box = fakes.new_element()
    _stage_window(fakes, children=[{"handle": box, "role": "AXCheckBox", "title": "All"}])
    fakes.ax.attrs[(box, "AXValue")] = fakes.new_number(number)
    snap = snapshot_macos.build_snapshot(_APP, _req())
    assert f'checkbox "All"{says}' in render.render_tree(snap, text_limit=200)


def test_a_short_walk_waits_for_no_page(fakes, monkeypatch):
    """What makes Chrome show its page takes seconds, and the walk is made again for a moment."""
    _stage_window(fakes, children=[{"role": "AXButton", "title": "B"}])
    monkeypatch.setattr(chromium_page_macos, "needs_web_content", lambda *_: True)
    asked = []
    monkeypatch.setattr(
        chromium_page_macos, "expose_web_content", lambda *_a, **_kw: asked.append(1)
    )
    short = snapshot_macos.build_snapshot(_APP, _req(max_secs=30.0))
    assert asked == [] and short.walk_stop == walk_stop.TIME  # not a page that is gone
    snapshot_macos.build_snapshot(_APP, _req())
    assert asked == [1]


def test_a_read_ends_when_its_time_is_up(fakes):
    """Every read asks, also one in a scope of its own, as the rows of a long list are."""
    window = _stage_window(fakes)
    with macos_ffi.ax_read_scope(0.0):
        assert macos_ffi.ax_str(window, "AXTitle") == "" and macos_ffi.ax_read_timed_out()
        with macos_ffi.ax_read_scope():
            assert macos_ffi.ax_read_timed_out()
    with macos_ffi.ax_read_scope():
        assert macos_ffi.ax_str(window, "AXTitle") == "Fixture Window"


@pytest.mark.parametrize("page", [False, True], ids=["app", "page"])
def test_an_item_that_takes_no_press_gets_the_key(mac, element, monkeypatch, page):
    """And nothing around it is pressed in its place."""
    state = macos_driver._PageState("field", page=page)
    monkeypatch.setattr(macos_driver, "_page_state", lambda *_: state)
    monkeypatch.setattr(macos_driver.chromium_page_macos, "live_actions", lambda *_: set())
    monkeypatch.setattr(
        macos_ffi,
        "ax_perform_bounded",
        lambda *_, **_ask: (macos_ffi.AX_ERR_ACTION_UNSUPPORTED, False),
    )
    monkeypatch.setattr(macos_driver, "_ancestor_press", lambda *_a, **_k: pytest.fail("pressed"))
    result = macos_driver.MacOSBackend().press_key(mac.app(), _ITEM, "return")
    assert (result.ok, result.text) == (True, "sent return")
    assert [what for what, _ in mac.log] == ["key"]


@pytest.mark.parametrize("refusal", ["_page_takes_no_press", "_page_never_drawn"])
def test_the_words_of_the_refusal_do_not_decide_it(mac, element, monkeypatch, refusal):
    """A note on a window that was shown for the press can stand with them."""
    refused = getattr(macos_driver, refusal)(mac.app(), _ITEM)
    reworded = replace(refused, text="It was not pressed; its window was shown for this")
    monkeypatch.setattr(macos_driver, "_in_place", lambda *_a, **_k: reworded)
    assert macos_driver.MacOSBackend().press_key(mac.app(), _ITEM, "return").ok
    assert [what for what, _ in mac.log] == ["key"]


@pytest.mark.parametrize("err", [-25204, -25202], ids=["no-answer", "gone"])
def test_a_press_that_failed_otherwise_sends_no_key(mac, element, monkeypatch, err):
    """It may have landed, or the item is another one."""
    monkeypatch.setattr(macos_ffi, "ax_perform_bounded", lambda *_, **_ask: (err, False))
    assert not macos_driver.MacOSBackend().press_key(mac.app(), _ITEM, "return").ok
    assert mac.log == []


def test_a_read_that_ran_out_of_its_time_says_so(fakes, monkeypatch):
    """Its caller keeps the walk from before, and does not take it for a window that closed."""
    _stage_window(fakes, children=[{"role": "AXButton", "title": "B"}])
    snap = snapshot_macos.build_snapshot(_APP, _req(max_secs=0.0))
    assert (snap.walk_stop, snap.elements) == (walk_stop.TIME, ())
    monkeypatch.setattr(snapshot_macos, "_frontmost_window", lambda *_a, **_k: (None, 0))
    with pytest.raises(ComputerUseError):
        snapshot_macos.build_snapshot(_APP, _req(max_secs=30.0))


def test_a_read_with_an_end_waits_for_no_answer_past_it(fakes, monkeypatch):
    """An app that hangs answers each read only once its messaging timeout has passed. A later
    read of the same element has the usual time again."""
    window = _stage_window(fakes)
    monkeypatch.setattr(macos_ffi, "time", SimpleNamespace(monotonic=lambda: 10.0))
    macos_ffi.ax_bound(window)
    with macos_ffi.ax_read_scope(10.5):
        assert macos_ffi.ax_str(window, "AXTitle") == "Fixture Window"
    sent = [(name, args) for name, args in fakes.ax.calls if args and args[0] == window][-4:]
    asked = ["AXUIElementSetMessagingTimeout", "AXUIElementCopyAttributeValue"]
    assert [name for name, _ in sent] == [asked[0], asked[0], asked[1], asked[0]]
    usual = macos_ffi.AX_MESSAGING_TIMEOUT_SECS
    assert [sent[at][1][1] for at in (0, 1, 3)] == [usual, 0.5, usual]


def test_the_list_of_windows_is_read_in_the_time_it_is_given(fakes, monkeypatch):
    """A read of an app that hangs waits for what is left at most."""
    _stage_window(fakes)
    clock = SimpleNamespace(now=10.0)
    monkeypatch.setattr(macos_ffi, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(macos_driver, "time", SimpleNamespace(monotonic=lambda: clock.now))
    waited = []

    def hangs(elem, secs):
        waited.append(float(getattr(secs, "value", secs)))
        return 0

    def read(elem, name, out):
        clock.now += waited[-1]
        return macos_ffi.AX_ERR_CANNOT_COMPLETE

    monkeypatch.setattr(fakes.ax, "AXUIElementSetMessagingTimeout", _FakeFn(hangs))
    monkeypatch.setattr(fakes.ax, "AXUIElementCopyAttributeValue", _FakeFn(read))
    macos_ffi.reset_frameworks()
    driver = macos_driver.MacOSBackend()
    assert not driver.app_windows(_APP, max_secs=0.25).ok
    assert clock.now - 10.0 == pytest.approx(0.25)
