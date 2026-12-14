"""A macOS press re-reads ``AXEnabled`` on the live element and refuses an explicit false.

The walk renders ``(disabled)`` from ``AXEnabled``, but that value is as old as the
snapshot. A control can turn disabled before the action arrives, and AX can answer
success for a press that a disabled control ignores, so the model would report a change
that never happened. So the left-button accessibility click and ``perform_action`` read
``AXEnabled`` on the live element right before an action that operates the control, and
refuse with the shared ``disabled_target`` wording when it is false. Nothing is sent on a
refusal. An action that does not operate the control (``AXScrollToVisible``, a right
click's ``AXShowMenu``) goes ahead.

Only an explicit false refuses. An absent attribute (most elements carry none) and an
unreadable one both go ahead, and so does a control that has turned enabled since the
walk, because the live read wins over the snapshot's ``enabled``. The click ladder's
enclosing-control rung stops at any disabled ancestor it climbs through, with or
without a frame, instead of pressing it or a container above it, and the click returns
the same refusal. Only a governed action pays for the live read.

The ``fakes`` fixture and the staging helpers live in
``computer_use_snapshot_macos_helpers.py``.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from types import ModuleType
from typing import Callable

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _frame,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import macos_driver, macos_ffi, snapshot_macos
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    MOUSE_BUTTON_RIGHT,
    ClickRequest,
    DriverResult,
    ElementRec,
)

# The ``fakes`` fixture replaces ctypes.CDLL and find_library for a test, so the shared
# macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_LEFT = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
_RIGHT = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY, button=MOUSE_BUTTON_RIGHT)


@pytest.fixture(name="disabled_target")
def disabled_target_fixture() -> ModuleType:
    """The shared refusal owner, imported here so a missing module fails one test only."""
    return importlib.import_module("kiro_crew.computer_use.disabled_target")


@pytest.fixture(name="governed_actions")
def governed_actions_fixture() -> "frozenset[str]":
    """The actions the rule refuses, read here so a missing constant fails one test only."""
    return importlib.import_module("kiro_crew.computer_use.types").AX_ENABLED_GOVERNED_ACTIONS


def _staged_button(
    fakes: _Fakes,
    *,
    enabled_at_walk: "bool | None" = None,
    actions: "tuple[str, ...]" = ("AXPress", "AXShowMenu"),
) -> "tuple[macos_driver.MacOSBackend, ElementRec, int]":
    """A driver, the button's record from a real walk, and the button's handle.

    *enabled_at_walk* stages ``AXEnabled`` before the walk; ``None`` leaves it absent,
    which is what most elements answer. *actions* is what the element advertises.
    """
    handle = fakes.new_element()
    _stage_window(
        fakes,
        children=[
            {
                "handle": handle,
                "role": "AXButton",
                "title": "Save",
                "actions": list(actions),
            }
        ],
    )
    if enabled_at_walk is not None:
        fakes.ax.attrs[(handle, "AXEnabled")] = fakes.new_bool(enabled_at_walk)
    snap = snapshot_macos.build_snapshot(_APP, _req())
    rec = next(r for r in snap.elements if r.role == "AXButton")
    return macos_driver.MacOSBackend(), rec, handle


def _performed(fakes: _Fakes) -> list:
    return [args[1] for (name, args) in fakes.ax.calls if name == "AXUIElementPerformAction"]


def _disable_now(fakes: _Fakes, handle: int) -> None:
    """Make the live element report disabled after the walk saw it enabled."""
    fakes.ax.attrs[(handle, "AXEnabled")] = fakes.new_bool(False)


class TestAPressOnAControlThatIsNowDisabledRefuses:
    """The snapshot said enabled; the live element says disabled; nothing is sent."""

    def test_a_left_click_refuses_and_presses_nothing(self, fakes: _Fakes):
        backend, rec, handle = _staged_button(fakes)
        assert rec.enabled is True
        _disable_now(fakes, handle)
        result = backend.click(_APP, rec, _LEFT)
        assert result.ok is False
        assert _performed(fakes) == []
        assert "disabled" in result.text
        assert "nothing was sent" in result.text

    def test_perform_action_refuses_and_performs_nothing(self, fakes: _Fakes):
        backend, rec, handle = _staged_button(fakes)
        _disable_now(fakes, handle)
        result = backend.perform_action(_APP, rec, "AXPress")
        assert result.ok is False
        assert _performed(fakes) == []
        assert "nothing was sent" in result.text

    def test_the_refusal_is_the_shared_wording(self, fakes: _Fakes, disabled_target: ModuleType):
        """One constant, so a second driver that makes the same check cannot drift."""
        backend, rec, handle = _staged_button(fakes)
        _disable_now(fakes, handle)
        result = backend.click(_APP, rec, _LEFT)
        assert result.text == disabled_target.ERR_TARGET_DISABLED.format(
            action="AXPress", target=f"element {rec.index}", app=_APP.bundle_id
        )

    @pytest.mark.parametrize(
        ("advertised", "named"),
        [
            (("AXConfirm",), "AXConfirm"),
            (("AXOpen", "AXShowMenu"), "AXOpen"),
            (("AXConfirm", "AXPress"), "AXPress"),
            # No ladder verb advertised: the click would send the primary verb blind.
            (("AXShowMenu",), "AXPress"),
        ],
    )
    def test_a_left_click_names_the_verb_it_would_have_sent(
        self, fakes: _Fakes, advertised: "tuple[str, ...]", named: str
    ):
        """The refusal names the ladder verb the click would send first, not always AXPress."""
        backend, rec, handle = _staged_button(fakes, actions=advertised)
        _disable_now(fakes, handle)
        result = backend.click(_APP, rec, _LEFT)
        assert result.ok is False
        assert _performed(fakes) == []
        assert result.text.startswith(f"refusing {named} on element {rec.index} ")

    def test_the_refusal_leaves_no_cf_reference_behind(self, fakes: _Fakes):
        """The live read is a Copy-Rule read, and the refusal returns early."""
        backend, rec, handle = _staged_button(fakes)
        _disable_now(fakes, handle)
        before = len(fakes.heap.live)
        backend.click(_APP, rec, _LEFT)
        backend.perform_action(_APP, rec, "AXPress")
        assert len(fakes.heap.live) <= before


#: The actions that operate a control. A disabled control ignores them while AX still
#: answers success, so each one refuses on a live false.
_OPERATING_ACTIONS = ("AXPress", "AXConfirm", "AXOpen", "AXPick", "AXIncrement", "AXDecrement")
#: Actions that do not operate the control, so its enabled state does not govern them:
#: a disabled web button still scrolls into view, and a right click is not a press.
_OTHER_ACTIONS = ("AXScrollToVisible", "AXShowMenu", "AXRaise", "AXShowDefaultUI")


class TestOnlyAnActionThatOperatesTheControlRefuses:
    """The rule covers the verbs a disabled control ignores, not every AX action."""

    @pytest.mark.parametrize("action", _OPERATING_ACTIONS)
    def test_an_operating_action_refuses(self, fakes: _Fakes, action: str):
        backend, rec, handle = _staged_button(fakes)
        _disable_now(fakes, handle)
        result = backend.perform_action(_APP, rec, action)
        assert result.ok is False
        assert _performed(fakes) == []
        assert f"refusing {action} " in result.text

    @pytest.mark.parametrize("action", _OTHER_ACTIONS)
    def test_an_action_that_does_not_operate_it_is_performed(self, fakes: _Fakes, action: str):
        backend, rec, handle = _staged_button(fakes)
        _disable_now(fakes, handle)
        result = backend.perform_action(_APP, rec, action)
        assert result.ok is True
        assert _performed(fakes) == [action]

    def test_a_right_click_on_a_disabled_control_still_opens_its_menu(self, fakes: _Fakes):
        """``AXShowMenu`` is a different gesture from a press, so a right click goes ahead."""
        backend, rec, handle = _staged_button(fakes)
        _disable_now(fakes, handle)
        result = backend.click(_APP, rec, _RIGHT)
        assert result.ok is True
        assert _performed(fakes) == ["AXShowMenu"]


def test_the_refusals_reference_names_every_action_the_rule_refuses(
    governed_actions: "frozenset[str]",
):
    """The skill's refusal row lists each governed verb, so a model reading it for an
    ``AXPick`` or ``AXDecrement`` refusal finds its row; a verb added to the set and
    not to the row fails here."""
    refusals = (
        Path(macos_driver.__file__).resolve().parent.parent
        / "builtin_skills"
        / "computer-use"
        / "references"
        / "refusals.md"
    )
    rows = [
        line
        for line in refusals.read_text(encoding="utf-8").splitlines()
        if line.startswith("| `refusing ") and "disabled right now" in line
    ]
    assert len(rows) == 1
    missing = sorted(a for a in governed_actions if f"`{a}`" not in rows[0])
    assert missing == []


def _enabled_reads(fakes: _Fakes, handle: int, since: int) -> int:
    """How many ``AXEnabled`` reads named *handle* from call number *since* on."""
    return sum(
        1
        for (name, args) in fakes.ax.calls[since:]
        if name == "AXUIElementCopyAttributeValue" and args == (handle, "AXEnabled")
    )


class TestOnlyAGovernedActionPaysForTheLiveRead:
    """The membership test runs before the read, so an action the rule never refuses
    costs no ``AXEnabled`` read beyond the addressing re-walk's own, and a governed one
    costs exactly one."""

    @staticmethod
    def _reads_during(fakes: _Fakes, handle: int, call: "Callable[[], object]") -> int:
        since = len(fakes.ax.calls)
        call()
        return _enabled_reads(fakes, handle, since)

    @classmethod
    def _addressing_reads(cls, fakes: _Fakes, rec: ElementRec, handle: int) -> int:
        """The reads the addressing re-walk makes on its own: the baseline every call pays."""

        def address() -> None:
            with snapshot_macos.resolve_element(_APP, rec) as (element, _found):
                assert element is not None

        return cls._reads_during(fakes, handle, address)

    @pytest.mark.parametrize("action", _OTHER_ACTIONS)
    def test_an_ungoverned_perform_action_reads_nothing_extra(self, fakes: _Fakes, action: str):
        backend, rec, handle = _staged_button(fakes, enabled_at_walk=True)
        baseline = self._addressing_reads(fakes, rec, handle)
        reads = self._reads_during(fakes, handle, lambda: backend.perform_action(_APP, rec, action))
        assert reads == baseline
        assert _performed(fakes) == [action]

    def test_a_right_click_reads_nothing_extra(self, fakes: _Fakes):
        backend, rec, handle = _staged_button(fakes, enabled_at_walk=True)
        baseline = self._addressing_reads(fakes, rec, handle)
        reads = self._reads_during(fakes, handle, lambda: backend.click(_APP, rec, _RIGHT))
        assert reads == baseline
        assert _performed(fakes) == ["AXShowMenu"]

    @pytest.mark.parametrize("action", _OPERATING_ACTIONS)
    def test_a_governed_perform_action_reads_once(self, fakes: _Fakes, action: str):
        backend, rec, handle = _staged_button(fakes, enabled_at_walk=True)
        baseline = self._addressing_reads(fakes, rec, handle)
        reads = self._reads_during(fakes, handle, lambda: backend.perform_action(_APP, rec, action))
        assert reads == baseline + 1
        assert _performed(fakes) == [action]


class TestOnlyAnExplicitFalseRefuses:
    """Fail open: an attribute that is missing or unreadable is not evidence of disabled."""

    def test_an_absent_attribute_still_presses(self, fakes: _Fakes):
        backend, rec, _handle = _staged_button(fakes)
        result = backend.click(_APP, rec, _LEFT)
        assert result.ok is True
        assert _performed(fakes) == ["AXPress"]

    def test_an_unreadable_attribute_still_presses(self, fakes: _Fakes):
        backend, rec, handle = _staged_button(fakes)
        fakes.ax.attrs[(handle, "AXEnabled")] = macos_ffi.AX_ERR_CANNOT_COMPLETE
        result = backend.perform_action(_APP, rec, "AXPress")
        assert result.ok is True
        assert _performed(fakes) == ["AXPress"]

    def test_an_explicit_true_still_presses(self, fakes: _Fakes):
        """A left click sends ``AXPress``, a governed verb, so the live true is consulted."""
        backend, rec, _handle = _staged_button(fakes, enabled_at_walk=True)
        result = backend.click(_APP, rec, _LEFT)
        assert result.ok is True
        assert _performed(fakes) == ["AXPress"]

    def test_a_control_enabled_since_the_walk_is_pressed_not_refused(self, fakes: _Fakes):
        """The live read wins over the snapshot, so a stale ``(disabled)`` refuses nothing."""
        backend, rec, handle = _staged_button(fakes, enabled_at_walk=False)
        assert rec.enabled is False
        fakes.ax.attrs[(handle, "AXEnabled")] = fakes.new_bool(True)
        result = backend.click(_APP, rec, _LEFT)
        assert result.ok is True
        assert _performed(fakes) == ["AXPress"]


class TestTheEnclosingControlRungStopsAtADisabledContainer:
    """The last rung presses the same-size container that IS the control.

    When that container reports disabled, the control the model meant is disabled. The
    rung must not press it, and must not climb on to a larger container either, which
    would act on something the model never addressed.
    """

    @staticmethod
    def _staged(
        fakes: _Fakes, *, disabled: "tuple[bool, ...]", framed: "tuple[bool, ...] | None" = None
    ):
        """A dead text node under one ancestor per entry of *disabled*, all the same size.

        *framed* says, per ancestor, whether it carries a frame; ``None`` frames them
        all. A wrapper with no frame is common in web content, and the rung climbs past
        it to judge its parent.
        """
        window = _stage_window(
            fakes,
            bounds=(0.0, 0.0, 800.0, 600.0),
            children=[
                {
                    "role": "AXStaticText",
                    "title": "Row label",
                    "frame": (10.0, 10.0, 100.0, 20.0),
                }
            ],
        )
        target = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])[0]
        for verb in ("AXPress", "AXConfirm", "AXOpen"):
            fakes.ax.perform_results[(target, verb)] = macos_ffi.AX_ERR_ACTION_UNSUPPORTED
        current = target
        ancestors: list[int] = []
        for position, is_disabled in enumerate(disabled):
            parent = fakes.new_element()
            fakes.ax.attrs[(parent, "AXRole")] = fakes.new_string("AXGroup")
            if framed is None or framed[position]:
                _frame(fakes, parent, 10.0, 10.0, 120.0, 24.0)
            if is_disabled:
                fakes.ax.attrs[(parent, "AXEnabled")] = fakes.new_bool(False)
            fakes.ax.attrs[(current, "AXParent")] = parent
            current = parent
            ancestors.append(parent)
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(r for r in snap.elements if r.role == "AXStaticText")
        return macos_driver.MacOSBackend(), rec, ancestors

    @staticmethod
    def _pressed_on(fakes: _Fakes, handles: "list[int]") -> list:
        return [
            args
            for (name, args) in fakes.ax.calls
            if name == "AXUIElementPerformAction" and args[0] in handles
        ]

    @staticmethod
    def _is_the_disabled_refusal(
        result: DriverResult, rec: ElementRec, disabled_target: ModuleType
    ) -> bool:
        """The click names the press the rung held back, not the generic failure.

        Without it the model reads "advertises no AXPress action and none succeeded"
        and goes down the ladder to a parent or to coordinates, while the refusal row
        for a disabled control tells it to stop and enable the control first.
        """
        return result.text == disabled_target.ERR_TARGET_DISABLED.format(
            action="AXPress", target=f"element {rec.index}", app=_APP.bundle_id
        )

    def test_a_disabled_container_is_not_pressed(self, fakes: _Fakes, disabled_target: ModuleType):
        backend, rec, ancestors = self._staged(fakes, disabled=(True,))
        result = backend.click(_APP, rec, _LEFT)
        assert result.ok is False
        assert self._pressed_on(fakes, ancestors) == []
        assert self._is_the_disabled_refusal(result, rec, disabled_target)

    def test_the_climb_does_not_pass_a_disabled_container(
        self, fakes: _Fakes, disabled_target: ModuleType
    ):
        backend, rec, ancestors = self._staged(fakes, disabled=(True, False))
        result = backend.click(_APP, rec, _LEFT)
        assert result.ok is False
        assert self._pressed_on(fakes, ancestors) == []
        assert self._is_the_disabled_refusal(result, rec, disabled_target)

    def test_a_disabled_ancestor_without_a_frame_stops_the_climb(
        self, fakes: _Fakes, disabled_target: ModuleType
    ):
        """Every ancestor the rung climbs through counts, not only the ones it can measure.

        The disabled wrapper has no frame, so the rung cannot judge its size and climbs
        on. The enabled container above it is still not pressed: the disabled wrapper
        encloses the control the model meant, so a press further up would act past it.
        """
        backend, rec, ancestors = self._staged(fakes, disabled=(True, False), framed=(False, True))
        result = backend.click(_APP, rec, _LEFT)
        assert result.ok is False
        assert self._pressed_on(fakes, ancestors) == []
        assert self._is_the_disabled_refusal(result, rec, disabled_target)

    def test_an_enabled_container_that_refuses_the_press_is_not_called_disabled(
        self, fakes: _Fakes, disabled_target: ModuleType
    ):
        """Inverse guard: a rung that found nothing pressable keeps the generic failure."""
        backend, rec, ancestors = self._staged(fakes, disabled=(False,))
        fakes.ax.perform_results[(ancestors[0], "AXPress")] = macos_ffi.AX_ERR_ACTION_UNSUPPORTED
        result = backend.click(_APP, rec, _LEFT)
        assert result.ok is False
        assert self._pressed_on(fakes, ancestors) == [(ancestors[0], "AXPress")]
        assert not self._is_the_disabled_refusal(result, rec, disabled_target)
        assert "disabled" not in result.text

    def test_an_enabled_ancestor_without_a_frame_is_climbed_past(self, fakes: _Fakes):
        """Inverse guard: a frameless wrapper with no false still lets the rung climb."""
        backend, rec, ancestors = self._staged(fakes, disabled=(False, False), framed=(False, True))
        result = backend.click(_APP, rec, _LEFT)
        assert result.ok is True
        assert self._pressed_on(fakes, ancestors) == [(ancestors[1], "AXPress")]

    def test_an_enabled_container_is_still_pressed(self, fakes: _Fakes):
        """Inverse guard: the rung keeps working for a container with no false."""
        backend, rec, ancestors = self._staged(fakes, disabled=(False,))
        result = backend.click(_APP, rec, _LEFT)
        assert result.ok is True
        assert self._pressed_on(fakes, ancestors) == [(ancestors[0], "AXPress")]
