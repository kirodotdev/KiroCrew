"""How the macOS driver presses and types into an addressed element, and when it refuses.

An accessibility click tries ``AXPress`` first, advances to ``AXConfirm`` only on an
action-unsupported answer and names the verb that worked, stops at the first real AX error,
opens a right click with ``AXShowMenu`` and never a press, and still attempts a verb the
element does not advertise. In a text field it puts the focus there in place of ``AXConfirm``,
which would submit the text. When every direct verb fails, the click presses a pressable
ancestor of comparable size and says so in its result; it declines an ancestor many times
larger, climbs at most ``MAX_ANCESTOR_PRESS_HOPS`` parents, never climbs from an element
with no frame, never falls back for a right click, leaks no CF reference, and is never
reached by a directly pressable element. When the ``AXFocused`` write fails, ``type_text``
and ``press_key`` refuse and deliver nothing; ``type_text`` still types when the focus
takes, and ``press_key`` with no addressed element is unaffected. The snapshot walk,
permissions, the driver's other paths, pointer delivery and point ownership are pinned in
``test_computer_use_snapshot_macos.py``, and element frames, traits, focus and child
collections in ``test_computer_use_snapshot_macos_tree_content.py``; the ``fakes`` fixture
and the staging helpers live in ``computer_use_snapshot_macos_helpers.py``.
"""

from __future__ import annotations

from contextlib import contextmanager

# Reuse the harness rather than forking a second set of fakes: a divergent copy
# would drift from the real symbol table and quietly stop proving anything.
import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _H_ELEMENT,
    _frame,
    _req,
    _stage_window,
    fakes_fixture,
    keys_fixture,
)

# The fake-framework harness is shared with ``test_computer_use_ffi`` rather than
# forked (a divergent copy would drift from the real symbol table and quietly stop
# proving anything). Imported by MODULE NAME, not as ``test.test_computer_use_ffi``:
# ``test/`` has no ``__init__.py``, so it is not a package — the dotted form happens
# to resolve when the whole suite is collected from the repo root and fails with
# ``ModuleNotFoundError`` under CI's sharded collection, which is exactly how it
# broke on the 3.10 shard. pytest inserts each test file's directory on
# ``sys.path`` (rootdir-relative ``consider_namespace_packages``-free import mode),
# so the bare module name is the form that always resolves.
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import (
    effect,
    macos_driver,
    macos_ffi,
    macos_ffi_ax,
    macos_skylight,
    served_call,
    set_value_macos,
    snapshot_macos,
    type_text_macos,
)
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    MAX_ANCESTOR_PRESS_HOPS,
    MOUSE_BUTTON_LEFT,
    MOUSE_BUTTON_MIDDLE,
    MOUSE_BUTTON_RIGHT,
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    READBACK_UNCHANGED,
    ClickRequest,
)
from kiro_crew.testing.clock import ManualClock

# This file replaces ctypes.CDLL, find_library or a cached libc handle for a test,
# so the shared macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


def _force_action_result(fake: _Fakes, action: str, code: int) -> None:
    """Make ``AXUIElementPerformAction(_, action)`` return *code* for ANY element.

    Keyed by ACTION rather than by handle: the addressed element's handle is minted
    during the tree walk, so a test cannot predict it.
    """
    real = fake.ax._perform

    def _perform(elem, name_ref):
        rc = real(elem, name_ref)
        if fake.ax.heap.payload(name_ref) == action:
            return code
        return rc

    fake.ax.AXUIElementPerformAction._fn = _perform  # type: ignore[attr-defined]


def _fail_focus(fake: _Fakes) -> None:
    """Make every ``AXFocused`` write fail, whatever handle the walk allocated."""
    real = fake.ax._set_attr

    def _set_attr(elem, key, value):
        rc = real(elem, key, value)
        if fake.ax.heap.payload(key) == "AXFocused":
            return macos_ffi.AX_ERR_CANNOT_COMPLETE
        return rc

    fake.ax.AXUIElementSetAttributeValue._fn = _set_attr  # type: ignore[attr-defined]


class TestTheAccessibilityPressLadder:
    """``AXPress`` alone was the driver's biggest avoidable refusal.

    ``AXUIElementPerformAction`` returns ``-25206`` (action unsupported) on a
    disclosure triangle, a Finder row and many web controls — all of which answer
    ``AXConfirm`` or ``AXOpen``. Before the ladder the model was told "the click
    failed" for elements that were perfectly clickable, and its only remaining move
    was to guess coordinates, which is exactly the trial-and-error this is meant to
    remove.
    """

    @staticmethod
    def _staged_button(fakes: _Fakes, *, actions: list[str] | None = None):
        """A driver plus an ElementRec whose advertised actions we control."""
        child: dict = {"role": "AXButton", "title": "Save"}
        if actions is not None:
            child["actions"] = actions
        _stage_window(fakes, children=[child])
        backend = macos_driver.MacOSBackend()
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.role == "AXButton")
        return backend, rec

    @staticmethod
    def _performed(fakes: _Fakes) -> list:
        return [a[1] for (n, a) in fakes.ax.calls if n == "AXUIElementPerformAction"]

    def test_AXPress_alone_still_wins_and_is_tried_FIRST(self, fakes: _Fakes):
        backend, rec = self._staged_button(fakes)
        result = backend.click(_APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
        assert result.ok is True
        assert self._performed(fakes)[0] == "AXPress"

    def test_an_unsupported_press_falls_through_to_AXConfirm(self, fakes: _Fakes):
        """The recoverable case: the element advertises the verb but presses badly."""
        backend, rec = self._staged_button(fakes, actions=["AXPress", "AXConfirm"])
        _force_action_result(fakes, "AXPress", macos_ffi.AX_ERR_ACTION_UNSUPPORTED)
        result = backend.click(_APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
        assert result.ok is True
        assert "AXConfirm" in self._performed(fakes)
        # And the winning verb is NAMED, so the model learns what this element wants.
        assert "AXConfirm" in result.text

    def test_a_REAL_failure_stops_the_ladder(self, fakes: _Fakes):
        """Only "wrong verb" advances. A wedged app or destroyed widget must not have
        three different verbs thrown at it and then be reported under the last one —
        the FIRST real error is the true cause."""
        backend, rec = self._staged_button(fakes, actions=["AXPress", "AXConfirm"])
        _force_action_result(fakes, "AXPress", macos_ffi.AX_ERR_CANNOT_COMPLETE)
        result = backend.click(_APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
        assert result.ok is False
        assert "AXConfirm" not in self._performed(fakes)

    def test_a_RIGHT_click_uses_AXShowMenu_and_never_falls_back_to_a_press(self, fakes: _Fakes):
        """A right click is a different GESTURE, not a press.

        Falling back to ``AXPress`` would activate the control instead of opening its
        context menu — performing a different action than the model asked for.
        """
        backend, rec = self._staged_button(fakes, actions=["AXPress", "AXShowMenu"])
        result = backend.click(
            _APP,
            rec,
            ClickRequest(method=CLICK_METHOD_ACCESSIBILITY, button=MOUSE_BUTTON_RIGHT),
        )
        assert result.ok is True
        performed = self._performed(fakes)
        assert "AXShowMenu" in performed
        assert "AXPress" not in performed

    def test_an_unadvertised_verb_is_still_ATTEMPTED(self, fakes: _Fakes):
        """Advertisement is unreliable on web content: a node can perform a press it
        never listed, so an empty/foreign action list must not short-circuit."""
        backend, rec = self._staged_button(fakes, actions=["AXSomethingElse"])
        result = backend.click(_APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
        assert result.ok is True
        assert "AXPress" in self._performed(fakes)


class TestAClickInATextField:
    """It puts the cursor there. ``AXConfirm``, which a native field lists in place of
    ``AXPress``, submits the text as Return does, so no click sends it."""

    @staticmethod
    def _staged(fakes: _Fakes, monkeypatch, actions: "list[str] | None", clock=None, **more):
        """A driver, the field's record, and a click that says what it sent and focused."""
        field = fakes.new_element()
        spec = {"role": "AXTextField", "value": "abc", "handle": field, **more}
        if actions is not None:
            spec["actions"] = actions
        _stage_window(fakes, children=[spec])
        fakes.ax.settable[(field, "AXFocused")] = True
        backend = macos_driver.MacOSBackend()
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.role == spec["role"])
        focused: list = []

        def write(elem, name):
            if name == "AXFocused":
                focused.append(elem)
                fakes.ax.attrs[(_H_ELEMENT, "AXFocusedUIElement")] = elem
            return macos_ffi.AX_ERR_SUCCESS, False

        monkeypatch.setattr(macos_ffi, "ax_set_true_bounded", write)
        monkeypatch.setattr(macos_driver.apps_macos, "is_frontmost", lambda _pid: False)
        (clock or ManualClock()).install(monkeypatch, effect)

        def click(**request):
            del fakes.ax.calls[:], focused[:]
            asked = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY, **request)
            result = backend.click(_APP, rec, asked)
            return result, TestTheAccessibilityPressLadder._performed(fakes), len(focused)

        return click

    @pytest.mark.parametrize("role", ["AXTextField", "AXTextArea", "AXComboBox"])
    @pytest.mark.parametrize("count", [1, 2])
    def test_one_that_lists_AXConfirm_gets_the_focus_and_no_action(
        self, fakes: _Fakes, monkeypatch, role: str, count: int
    ):
        click = self._staged(fakes, monkeypatch, ["AXConfirm", "AXShowMenu"], role=role)
        result, sent, focused = click(count=count)
        assert result.ok and (sent, focused) == ([], 1)
        assert "takes the focus" in result.text
        assert result.effect.readback == READBACK_MATCHED and not result.took_focus
        # It has the focus now, and a second write could take it away again.
        result, sent, focused = click(count=count)
        assert result.ok and (sent, focused) == ([], 0) and "already" in result.text
        assert result.effect.readback == READBACK_UNCHANGED and not result.took_focus

    @pytest.mark.parametrize(
        "actions, tried",
        [(["AXPress", "AXConfirm"], ["AXPress"]), (["AXShowMenu"], []), ([], ["AXPress"])],
    )
    def test_one_that_takes_no_press_gets_the_focus_too(
        self, fakes: _Fakes, monkeypatch, actions: "list[str]", tried: "list[str]"
    ):
        click = self._staged(fakes, monkeypatch, actions)
        _force_action_result(fakes, "AXPress", macos_ffi.AX_ERR_ACTION_UNSUPPORTED)
        result, sent, focused = click()
        assert result.ok and (sent, focused) == (tried, 1)

    def test_one_that_takes_a_press_is_pressed(self, fakes: _Fakes, monkeypatch):
        click = self._staged(fakes, monkeypatch, ["AXPress", "AXConfirm"])
        result, sent, focused = click()
        assert result.ok and (sent, focused) == (["AXPress"], 0)

    def test_a_right_click_opens_its_menu(self, fakes: _Fakes, monkeypatch):
        click = self._staged(fakes, monkeypatch, ["AXConfirm", "AXShowMenu"])
        result, sent, focused = click(button=MOUSE_BUTTON_RIGHT)
        assert result.ok and (sent, focused) == (["AXShowMenu"], 0)

    def test_a_middle_click_neither_focuses_nor_submits_it(self, fakes: _Fakes, monkeypatch):
        click = self._staged(fakes, monkeypatch, ["AXConfirm", "AXShowMenu"])
        result, sent, focused = click(button=MOUSE_BUTTON_MIDDLE)
        assert not result.ok and (sent, focused) == ([], 0)

    @pytest.mark.parametrize("actions", [["AXPress"], ["AXConfirm"]])
    def test_it_waits_while_another_call_types(
        self, fakes: _Fakes, monkeypatch, actions: "list[str]"
    ):
        """The rest of that text would go on in this field: a press can move the focus too. The
        window's lock comes second, as it does for that call, so neither waits for the other."""
        click = self._staged(fakes, monkeypatch, actions)
        monkeypatch.setattr(served_call, "TURN_WAIT_SECS", 0.0)
        place, turns = macos_driver.window_state_macos.as_it_was, []

        def as_it_was(*args, **more):
            turns.append(type_text_macos.TURN.locked())
            return place(*args, **more)

        monkeypatch.setattr(macos_driver.window_state_macos, "as_it_was", as_it_was)
        with type_text_macos.TURN:
            result, sent, focused = click()
        assert not result.ok and (sent, focused) == ([], 0) and "nothing was sent" in result.text
        assert not turns
        assert click()[0].ok and turns == [True] and not type_text_macos.TURN.locked()

    def test_an_app_that_stops_answering_is_not_read_for_long(self, fakes: _Fakes, monkeypatch):
        """Keys for any other app wait for this click. Past the end of the scope a read answers
        without asking the app."""
        clock, ended = ManualClock(), []
        clock.install(monkeypatch, type_text_macos)
        clock.install(monkeypatch, macos_ffi_ax)
        click = self._staged(fakes, monkeypatch, ["AXConfirm"], clock)

        def read(*_a):
            ended.append(macos_ffi.ax_read_timed_out())
            clock.advance(set_value_macos.READBACK_BUDGET_SECS)
            return False

        monkeypatch.setattr(macos_driver.snapshot_macos, "holds_focus", read)
        assert click()[0].effect.readback == READBACK_INCONCLUSIVE
        assert ended == [False, False, True, True, True]  # the first is before the write

    def test_one_that_has_the_focus_keeps_the_click(self, fakes: _Fakes, monkeypatch):
        """Whether or not it could be given: the click goes to no control around it."""
        click = self._staged(fakes, monkeypatch, ["AXConfirm"])
        assert click()[2] == 1
        fakes.ax.settable.clear()
        monkeypatch.setattr(macos_driver, "_ancestor_press", lambda *_a, **_k: pytest.fail("sent"))
        result, sent, focused = click()
        assert result.ok and (sent, focused) == ([], 0)

    def test_a_stop_while_the_focus_is_read_keeps_the_cursor(self, fakes: _Fakes, monkeypatch):
        click = self._staged(fakes, monkeypatch, ["AXConfirm"])
        reads: list = []
        monkeypatch.setattr(
            macos_driver.snapshot_macos, "holds_focus", lambda *_a: bool(reads.append(1))
        )
        stopped = served_call.ServedCall(refusal=lambda: "stopped" if reads else None)
        with served_call.serving(stopped):
            result, sent, focused = click()
        assert reads and (sent, focused) == ([], 0)
        assert not result.ok and result.text == "stopped"

    @pytest.mark.parametrize("front", [True, None])
    def test_the_users_own_focus_is_told(self, fakes: _Fakes, monkeypatch, front: "bool | None"):
        """As it was at the write: the person can be in another app once it is read back."""
        click = self._staged(fakes, monkeypatch, ["AXConfirm"])
        answers = [front, False]
        monkeypatch.setattr(macos_driver.apps_macos, "is_frontmost", lambda _pid: answers.pop(0))
        assert click()[0].took_focus is front

    @pytest.mark.parametrize("front, took", [(True, None), (None, None), (False, False)])
    @pytest.mark.parametrize(
        "answer, seen",
        [
            ((macos_ffi.AX_ERR_SUCCESS, False), READBACK_INCONCLUSIVE),
            ((macos_ffi.AX_ERR_CANNOT_COMPLETE, True), effect.TIMED_OUT.readback),
        ],
    )
    def test_one_that_does_not_show_the_focus_was_only_asked(
        self, fakes: _Fakes, monkeypatch, answer: tuple, seen: str, front, took
    ):
        click = self._staged(fakes, monkeypatch, ["AXConfirm"])
        monkeypatch.setattr(macos_ffi, "ax_set_true_bounded", lambda *_a: answer)
        monkeypatch.setattr(macos_driver.apps_macos, "is_frontmost", lambda _pid: front)
        result, sent, _focused = click()
        assert result.ok and sent == [] and result.text.startswith("asked element")
        assert result.effect.readback == seen and result.took_focus is took

    def test_one_that_refuses_the_focus_is_not_submitted_instead(self, fakes: _Fakes, monkeypatch):
        click = self._staged(fakes, monkeypatch, ["AXConfirm"])
        failed = macos_ffi.AX_ERR_CANNOT_COMPLETE
        monkeypatch.setattr(macos_ffi, "ax_set_true_bounded", lambda *_a: (failed, False))
        result, sent, _focused = click()
        assert not result.ok and sent == [] and "nothing else was sent" in result.text

    def test_one_that_cannot_have_the_focus_leaves_the_click_to_its_row(
        self, fakes: _Fakes, monkeypatch
    ):
        """Text in a row that is not edited now. ``AXConfirm`` is not sent there either."""
        click = self._staged(fakes, monkeypatch, ["AXConfirm"])
        fakes.ax.settable.clear()
        climbed: list = []
        monkeypatch.setattr(macos_driver, "_ancestor_press", lambda *_a, **_k: climbed.append(1))
        _result, sent, focused = click()
        assert (sent, focused, climbed) == ([], 0, [1])

    @pytest.mark.parametrize(
        "secure", [{"subrole": "AXSecureTextField"}, {"role": "AXSecureTextField"}]
    )
    def test_a_password_field_gets_a_press_and_nothing_else(
        self, fakes: _Fakes, monkeypatch, secure: dict
    ):
        """A press neither reads nor writes its value. What it lists is not read, so the press
        is tried, and one that takes none is neither submitted nor given the focus."""
        click = self._staged(fakes, monkeypatch, ["AXConfirm"], **secure)
        result, sent, focused = click()
        assert result.ok and (sent, focused) == (["AXPress"], 0)
        _force_action_result(fakes, "AXPress", macos_ffi.AX_ERR_ACTION_UNSUPPORTED)
        monkeypatch.setattr(macos_driver, "_ancestor_press", lambda *_a, **_k: pytest.fail("sent"))
        for button in (MOUSE_BUTTON_LEFT, MOUSE_BUTTON_MIDDLE):
            result, sent, focused = click(button=button)
            assert not result.ok and (sent, focused) == (["AXPress"], 0)
            assert "password" in result.text


class TestTheKeyboardBorrowsTheKeyWindow:
    """An app that is not in front loses what is posted to it while it has no key window."""

    @staticmethod
    def _sent(fakes: _Fakes, monkeypatch, send) -> list[str]:
        seen: list[str] = []

        @contextmanager
        def key_window(pid, window_id):
            seen.append("borrow")
            yield True
            seen.append("give back")

        def focus(elem, name):
            if name == "AXFocused":  # the snapshot asks for an app's web content this way too
                seen.append("focus")
            return macos_ffi.AX_ERR_SUCCESS

        monkeypatch.setattr(macos_skylight, "key_window", key_window, raising=False)
        monkeypatch.setattr(macos_ffi, "ax_set_true", focus)
        monkeypatch.setattr(macos_ffi, "post_text", lambda *a, **k: seen.append("text"))
        monkeypatch.setattr(macos_ffi, "post_key", lambda *a, **k: seen.append("key"))
        field = fakes.new_element()
        spec = {"role": "AXTextField", "value": "abc", "handle": field}
        fakes.ax.attrs[(field, "AXParent")] = _stage_window(fakes, children=[spec])
        surfaces: list[object] = []
        surface_of = set_value_macos.surface_of
        monkeypatch.setattr(
            set_value_macos, "surface_of", lambda *a: surfaces.append(a) or surface_of(*a)
        )
        # Another field, so the focus is written.
        other = fakes.new_element()
        fakes.ax.attrs[(other, "AXRole")] = fakes.new_string("AXTextArea")
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedUIElement")] = other
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.role == "AXTextField")
        typing = getattr(macos_driver, "type_text_macos", None)
        if typing is not None:  # absent on a tree that does not borrow, which must fail below
            clock = ManualClock()
            clock.install(monkeypatch, typing)
            clock.install(monkeypatch, set_value_macos)
        assert send(macos_driver.MacOSBackend(), rec).ok is True
        assert len(surfaces) <= 1, "one decision for the reading and the borrow"
        return seen

    def test_text_is_sent_inside_the_borrow(self, fakes: _Fakes, monkeypatch):
        sent = self._sent(fakes, monkeypatch, lambda b, rec: b.type_text(_APP, rec, "x"))
        assert sent == ["borrow", "focus", "text", "give back"]

    def test_one_keyboard_call_waits_for_another(self, fakes: _Fakes, monkeypatch):
        held: list[bool] = []

        def send(backend, rec):
            typing = macos_driver.type_text_macos
            real = typing.type_into
            monkeypatch.setattr(
                typing,
                "type_into",
                lambda *a, **k: held.append(typing.TURN.locked()) or real(*a, **k),
            )
            return backend.type_text(_APP, rec, "x")

        self._sent(fakes, monkeypatch, send)
        assert held == [True]
        assert macos_driver.type_text_macos.TURN.locked() is False

    def test_a_named_key_is_sent_inside_the_borrow(self, fakes: _Fakes, monkeypatch):
        sent = self._sent(fakes, monkeypatch, lambda b, rec: b.press_key(_APP, rec, "return"))
        assert sent == ["borrow", "focus", "key", "give back"]


@pytest.mark.usefixtures("keys")
class TestKeyboardRefusesOnAFailedFocus:
    """A failed focus must not fall through to blind input.

    ``policy.check_input_target`` validated the element the model ADDRESSED — that is
    where ``ElementRec.secure`` is read from. If ``AXFocused`` does not take,
    ``post_text``/``post_key`` deliver to the app's EXISTING focus, which the policy
    layer never inspected and which can be the password field it just refused.
    "Best effort" there would silently defeat the secure-field floor.
    """

    @staticmethod
    def _staged(fakes: _Fakes):
        _stage_window(fakes, children=[{"role": "AXButton", "title": "Save"}])
        backend = macos_driver.MacOSBackend()
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.role == "AXButton")
        return backend, rec

    def test_type_text_refuses_and_types_NOTHING(self, fakes: _Fakes):
        backend, rec = self._staged(fakes)
        _fail_focus(fakes)
        result = backend.type_text(_APP, rec, "secret")
        assert result.ok is False
        # THE assertion: no keystrokes reached the app at all.
        assert not [a for (n, a) in fakes.cg.calls if n == "CGEventKeyboardSetUnicodeString"]
        # And the refusal is actionable rather than a bare failure.
        assert "focus" in result.text.lower()

    def test_press_key_refuses_and_posts_NOTHING(self, fakes: _Fakes):
        backend, rec = self._staged(fakes)
        _fail_focus(fakes)
        result = backend.press_key(_APP, rec, "cmd+a")
        assert result.ok is False
        assert not [a for (n, a) in fakes.cg.calls if n == "CGEventPostToPid"]

    def test_a_SUCCESSFUL_focus_still_types(self, fakes: _Fakes):
        """Inverse guard: the refusal must not break the normal path."""
        backend, rec = self._staged(fakes)
        assert backend.type_text(_APP, rec, "hello").ok is True

    def test_indexless_keyboard_input_is_unaffected(self, fakes: _Fakes):
        """No element to focus means nothing to fail — the refusal must not fire on a
        path that never attempted a focus."""
        _stage_window(fakes, children=[{"role": "AXButton", "title": "Save"}])
        assert macos_driver.MacOSBackend().press_key(_APP, None, "cmd+s").ok is True


class TestTheAncestorPressFallback:
    """The last rung: press the container that visually IS the row.

    Web content renders a clickable row as a plain ``AXStaticText`` inside a
    pressable wrapper. The text node advertises no actions and refuses every verb,
    so an element click reported failure for a row a human clicks without thinking —
    leaving the model to guess coordinates, which is what the element path exists to
    avoid.

    Both guards are asserted here, because an unguarded version of this is a
    wrong-click generator: walk far enough up and something is always pressable, and
    that something is eventually the page.
    """

    @staticmethod
    def _staged(
        fakes: _Fakes,
        *,
        target_frame=(10.0, 10.0, 100.0, 20.0),
        parent_frame=(10.0, 10.0, 200.0, 20.0),
        parent_presses: bool = True,
        hops: int = 1,
    ):
        """A dead text node nested *hops* deep inside a pressable wrapper."""
        window = _stage_window(
            fakes,
            bounds=(0.0, 0.0, 800.0, 600.0),
            children=[{"role": "AXStaticText", "title": "Row label", "frame": target_frame}],
        )
        child = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])[0]
        # Chain of ancestors above the addressed node. Every level is given the SAME
        # frame, so a case that wants the walk to run out of hops (rather than trip
        # the area guard) can do so without the geometry deciding it first.
        current = child
        ancestors: list[int] = []
        for _ in range(hops):
            parent = fakes.new_element()
            fakes.ax.attrs[(parent, "AXRole")] = fakes.new_string("AXGroup")
            _frame(fakes, parent, *parent_frame)
            fakes.ax.attrs[(current, "AXParent")] = parent
            current = parent
            ancestors.append(parent)
        if not parent_presses:
            for parent in ancestors:
                fakes.ax.perform_results[(parent, "AXPress")] = macos_ffi.AX_ERR_ACTION_UNSUPPORTED
        backend = macos_driver.MacOSBackend()
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.role == "AXStaticText")
        return backend, rec, child

    @staticmethod
    def _kill_direct_verbs(fakes: _Fakes, target: int) -> None:
        """Make every verb fail on *target* only, as a web text node does.

        Scoped to the addressed handle rather than applied globally: the whole point
        of the fallback is that the ANCESTOR still presses, so a blanket failure
        would make every case here fail for the wrong reason. The handle is known
        because the caller staged it.

        Note this cannot be built by calling ``_force_action_result`` once per verb —
        each call re-wraps the ORIGINAL ``_perform``, so only the last would survive.
        """
        for verb in ("AXPress", "AXConfirm", "AXOpen", "AXShowMenu"):
            fakes.ax.perform_results[(target, verb)] = macos_ffi.AX_ERR_ACTION_UNSUPPORTED

    def test_a_dead_text_node_is_activated_through_its_wrapper(self, fakes: _Fakes):
        backend, rec, target = self._staged(fakes)
        self._kill_direct_verbs(fakes, target)
        result = backend.click(_APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
        assert result.ok is True

    def test_a_control_that_was_judged_alone_is_not_pressed_through_it(self, fakes: _Fakes):
        """What is around a "More" can be a "Send", which nobody was asked about."""
        backend, rec, target = self._staged(fakes)
        self._kill_direct_verbs(fakes, target)
        alone = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY, for_it_alone=True)
        assert backend.click(_APP, rec, alone).ok is False
        pressed = fakes.calls_named(fakes.ax, "AXUIElementPerformAction")
        assert pressed and {args[0] for args in pressed} == {target}

    def test_the_result_SAYS_it_pressed_the_container(self, fakes: _Fakes):
        """The model has to know the press landed somewhere other than where it
        aimed: that is the difference between "my click worked" and "something near
        my click worked", and the only clue if the outcome looks wrong."""
        backend, rec, target = self._staged(fakes)
        self._kill_direct_verbs(fakes, target)
        result = backend.click(_APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
        assert "enclosing" in result.text
        assert "verify" in result.text

    def test_an_ancestor_MANY_times_the_size_is_refused(self, fakes: _Fakes):
        """THE guard. A container far larger than the element addressed is a layout
        wrapper or the page body, not the row — pressing it would activate something
        the model never named, and report success for it."""
        backend, rec, target = self._staged(
            fakes,
            target_frame=(10.0, 10.0, 100.0, 20.0),
            parent_frame=(0.0, 0.0, 800.0, 600.0),
        )
        self._kill_direct_verbs(fakes, target)
        result = backend.click(_APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
        assert result.ok is False

    def test_the_walk_stops_at_the_hop_bound(self, fakes: _Fakes):
        """Climb far enough and SOMETHING is always pressable — eventually the page.

        Staged with an ancestor chain longer than the bound, every level refusing the
        press and every level the same size (so the area guard cannot be what stops
        it). The assertion is on the number of ancestors actually VISITED, not merely
        that the click failed: a failed click proves nothing about where the walk
        stopped, and an unbounded version would still fail here while having pressed
        its way up the whole tree.
        """
        bound = MAX_ANCESTOR_PRESS_HOPS
        backend, rec, target = self._staged(fakes, hops=bound + 4, parent_presses=False)
        self._kill_direct_verbs(fakes, target)
        parents_before = len(
            [
                a
                for (n, a) in fakes.ax.calls
                if n == "AXUIElementCopyAttributeValue" and a[1] == "AXParent"
            ]
        )
        result = backend.click(_APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
        assert result.ok is False
        climbed = (
            len(
                [
                    a
                    for (n, a) in fakes.ax.calls
                    if n == "AXUIElementCopyAttributeValue" and a[1] == "AXParent"
                ]
            )
            - parents_before
        )
        assert climbed == bound

    def test_no_frame_on_the_TARGET_declines_entirely(self, fakes: _Fakes):
        """Without the element's own rect there is nothing to compare an ancestor
        against, so there is no way to tell the row from the page. Declining is the
        only safe answer — guessing would press an unknown container."""
        window = _stage_window(fakes, children=[{"role": "AXStaticText", "title": "Row label"}])
        target = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])[0]
        # A pressable ancestor IS present, so the only thing that can decline here is
        # the missing-frame guard itself.
        parent = fakes.new_element()
        fakes.ax.attrs[(parent, "AXRole")] = fakes.new_string("AXGroup")
        _frame(fakes, parent, 0.0, 0.0, 120.0, 24.0)
        fakes.ax.attrs[(target, "AXParent")] = parent
        backend = macos_driver.MacOSBackend()
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.role == "AXStaticText")
        assert rec.frame is None
        self._kill_direct_verbs(fakes, target)
        result = backend.click(_APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
        assert result.ok is False
        # And it never even asked for the parent — the guard is checked BEFORE the
        # climb, so no AX round-trips are spent on a walk that cannot be judged.
        assert not [
            a
            for (n, a) in fakes.ax.calls
            if n == "AXUIElementCopyAttributeValue" and a[1] == "AXParent"
        ]

    def test_a_RIGHT_click_never_uses_the_fallback(self, fakes: _Fakes):
        """A context menu on the wrapper is a different menu from one on the row.
        Same reasoning as the menu ladder never falling back to a press."""
        backend, rec, target = self._staged(fakes)
        # The addressed node refuses the menu; its ancestor would happily press.
        self._kill_direct_verbs(fakes, target)
        result = backend.click(
            _APP,
            rec,
            ClickRequest(method=CLICK_METHOD_ACCESSIBILITY, button=MOUSE_BUTTON_RIGHT),
        )
        assert result.ok is False
        # THE assertion: no press was attempted anywhere. Turning "open the context
        # menu" into "activate the enclosing control" is a different action, not a
        # recovery.
        performed = [a[1] for (n, a) in fakes.ax.calls if n == "AXUIElementPerformAction"]
        assert "AXPress" not in performed

    def test_a_DIRECTLY_pressable_element_never_reaches_the_fallback(self, fakes: _Fakes):
        """Inverse guard: the heuristic must not fire on the normal path, where it
        could press a container after the element had already been activated."""
        backend, rec, target = self._staged(fakes)
        result = backend.click(_APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
        assert result.ok is True
        assert "enclosing" not in result.text

    def test_the_fallback_leaves_no_cf_reference_behind(self, fakes: _Fakes):
        """``ax_parent`` returns +1 references and the walk climbs several."""
        backend, rec, target = self._staged(fakes, hops=3, parent_presses=False)
        self._kill_direct_verbs(fakes, target)
        before = len(fakes.heap.live)
        backend.click(_APP, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
        assert len(fakes.heap.live) <= before
