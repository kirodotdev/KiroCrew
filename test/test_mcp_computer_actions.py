"""The ``kirocrew-computer`` action verbs, driven through the gateway dispatcher.

Covers click and drag validation, ``auto`` never resolving to ``global``, the action
header's redaction, the keyboard element-index contract, and the snapshot budget.
Shared fixtures and dispatch helpers come from ``mcp_computer_helpers.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable, _get_state
from skill_script_helpers import skill_text

from kiro_crew import mcp_computer, platform_compat
from kiro_crew.computer_use import effect
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import policy as cu_policy
from kiro_crew.computer_use import saving
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.types import (
    CLICK_METHOD_GLOBAL,
    CLICK_METHOD_SKY_CLICK,
    CLICK_METHODS,
    ERROR_PREFIX,
    POINTER_MOVING_METHODS,
    READBACK_MATCHED,
    TOOL_CLICK,
    TOOL_DRAG,
    TOOL_GET_STATE,
    TOOL_LAUNCH_APP,
    TOOL_LIST_APPS,
    TOOL_PERFORM_ACTION,
    TOOL_PRESS_KEY,
    TOOL_SCROLL,
    TOOL_SET_VALUE,
    TOOL_TYPE_TEXT,
    AppRef,
    EffectFact,
)
from kiro_crew.testing.fake_computer_use import (
    FAKE_CREDENTIAL_FIXTURE,
    FAKE_FILES_APP,
    FakeComputerUseBackend,
)
from kiro_crew.validation import ValidationError

# Coordinate clicking + drag: the one-of rule, the enums, and `auto`


def _pressable_index() -> int:
    """The fake tree's index for a node that ADVERTISES ``AXPress``.

    Element 0 is a window, which legitimately has no press action — using it would
    make an accessibility-click assertion fail for a reason that has nothing to do
    with what is being tested.
    """
    return next(
        rec.index
        for rec in cu_index.get_shared_index()
        .get(FAKE_FILES_APP.window_key, session_key=_SESSION)
        .elements
        if rec.title == "Save"
    )


class TestClickTargeting:
    """Exactly one of (``element_index`` | ``x`` + ``y``).

    Both failure modes are REFUSED rather than resolved by a precedence rule, and
    both directions matter: silently preferring the index would make a model that
    meant the coordinates act somewhere else entirely, in a live application, with no
    signal that it happened; accepting neither has no meaning at all.
    """

    def test_element_index_alone_uses_the_accessibility_press(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        _enable(keystone)
        _get_state()
        result = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=_pressable_index())
        assert not result.startswith(ERROR_PREFIX), result
        clicks = [args for name, args in fake_backend.calls if name == "click"]
        assert clicks[0]["method"] == "accessibility"
        assert clicks[0]["point"] is None
        assert clicks[0]["moves_pointer"] is False

    def test_coordinates_alone_use_the_app_scoped_mouse_path(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        _enable(keystone)
        _get_state()
        result = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, x=120, y=340)
        assert not result.startswith(ERROR_PREFIX), result
        clicks = [args for name, args in fake_backend.calls if name == "click"]
        assert clicks[0]["method"] == "app_post"
        assert clicks[0]["point"] == (120.0, 340.0)
        assert clicks[0]["index"] is None
        assert clicks[0]["moves_pointer"] is False

    def test_both_target_forms_are_refused(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        _enable(keystone)
        _get_state()
        result = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=0, x=1, y=2)
        assert result.startswith(ERROR_PREFIX)
        assert "not both" in result
        assert not [args for name, args in fake_backend.calls if name == "click"]

    def test_neither_target_form_is_refused(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        _enable(keystone)
        _get_state()
        result = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name)
        assert result.startswith(ERROR_PREFIX)
        assert "element_index" in result
        assert not [args for name, args in fake_backend.calls if name == "click"]

    @pytest.mark.parametrize("half", ["x", "y"])
    def test_half_a_coordinate_pair_is_refused(
        self, half: str, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        """A lone ``x`` is not a target, and ``(x, 0)`` would click the screen edge."""
        _enable(keystone)
        _get_state()
        result = _dispatch(TOOL_CLICK, **{"app": FAKE_FILES_APP.name, half: 42})
        assert result.startswith(ERROR_PREFIX)
        assert not [args for name, args in fake_backend.calls if name == "click"]

    def test_a_boolean_coordinate_is_rejected_by_the_schema(self):
        """``bool`` is an ``int`` subclass, so ``x: true`` would become the number 1."""
        with pytest.raises(ValidationError):
            mcp_computer._validate_args(TOOL_CLICK, {"app": "Finder", "x": True, "y": 2})

    def test_an_out_of_range_coordinate_is_rejected(self):
        with pytest.raises(ValidationError):
            mcp_computer._validate_args(TOOL_CLICK, {"app": "Finder", "x": 10**9, "y": 2})

    def test_a_fractional_coordinate_is_accepted(self):
        """An element's frame centre is legitimately fractional."""
        clean = mcp_computer._validate_args(TOOL_CLICK, {"app": "Finder", "x": 10.5, "y": 20.25})
        assert clean["x"] == pytest.approx(10.5)


class TestClickEnums:
    """``click_method`` and ``mouse_button`` are CLOSED enums.

    An unknown value must be refused before any event is synthesized: a substituted
    button or method performs a DIFFERENT gesture in a live application, which is the
    same class of defect as ``keymap.parse_key`` swallowing an unrecognised modifier.
    """

    @pytest.mark.parametrize("method", ["auto", "accessibility", "app_post", "global"])
    def test_every_shipped_method_is_accepted_by_the_schema(self, method: str):
        clean = mcp_computer._validate_args(
            TOOL_CLICK, {"app": "Finder", "element_index": 0, "click_method": method}
        )
        assert clean["click_method"] == method

    def test_sky_click_IS_a_shipped_method_but_must_be_named(self):
        """``sky_click`` ships, but uses private SkyLight ABI, so it is reachable only by NAME.

        It covers a canvas behind another app's overlay, which no public method can click.
        ``auto`` never resolves onto it (see ``TestAutoNeverResolvesToAPrivateOrPointerPath``).
        """
        assert CLICK_METHOD_SKY_CLICK in CLICK_METHODS
        clean = mcp_computer._validate_args(
            TOOL_CLICK,
            {"app": "Finder", "x": 10, "y": 20, "click_method": CLICK_METHOD_SKY_CLICK},
        )
        assert clean["click_method"] == CLICK_METHOD_SKY_CLICK

    def test_an_unknown_method_is_rejected(self):
        with pytest.raises(ValidationError):
            mcp_computer._validate_args(
                TOOL_CLICK, {"app": "Finder", "element_index": 0, "click_method": "teleport"}
            )

    @pytest.mark.parametrize("button", ["left", "right", "middle"])
    def test_every_shipped_button_is_accepted(self, button: str):
        clean = mcp_computer._validate_args(
            TOOL_CLICK, {"app": "Finder", "x": 1, "y": 2, "mouse_button": button}
        )
        assert clean["mouse_button"] == button

    def test_an_unknown_button_is_rejected(self):
        with pytest.raises(ValidationError):
            mcp_computer._validate_args(
                TOOL_CLICK, {"app": "Finder", "x": 1, "y": 2, "mouse_button": "pinky"}
            )

    @pytest.mark.parametrize("count", [0, 4])
    def test_click_count_is_bounded_to_one_through_three(self, count: int):
        """macOS itself only reports up to a triple click as a distinct gesture."""
        with pytest.raises(ValidationError):
            mcp_computer._validate_args(
                TOOL_CLICK, {"app": "Finder", "x": 1, "y": 2, "click_count": count}
            )

    def test_a_button_and_count_reach_the_driver(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        _enable(keystone)
        _get_state()
        result = _dispatch(
            TOOL_CLICK,
            app=FAKE_FILES_APP.name,
            x=5,
            y=6,
            mouse_button="right",
            click_count=2,
        )
        assert not result.startswith(ERROR_PREFIX), result
        clicks = [args for name, args in fake_backend.calls if name == "click"]
        assert clicks[0]["button"] == "right"
        assert clicks[0]["count"] == 2

    def test_accessibility_without_an_element_index_is_refused(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        """AXPress addresses an element; there is no coordinate form of it."""
        _enable(keystone)
        _get_state()
        result = _dispatch(
            TOOL_CLICK, app=FAKE_FILES_APP.name, x=1, y=2, click_method="accessibility"
        )
        assert result.startswith(ERROR_PREFIX)
        assert "element_index" in result
        assert not [args for name, args in fake_backend.calls if name == "click"]

    def test_app_post_without_coordinates_is_refused(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        _enable(keystone)
        _get_state()
        result = _dispatch(
            TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=0, click_method="app_post"
        )
        assert result.startswith(ERROR_PREFIX)
        assert not [args for name, args in fake_backend.calls if name == "click"]


class TestAutoNeverResolvesToGlobal:
    """**The invariant.**

    ``auto`` resolving onto ``global`` would let a model take the operator's physical
    mouse without naming the method, and there is no separate pointer opt-in. Asserted
    three ways so a resolver refactor cannot slip past one case.
    """

    @pytest.mark.parametrize(
        "element_index,point",
        [(0, None), (None, (10.0, 20.0)), (None, None)],
    )
    def test_resolver_never_returns_global(self, element_index, point):
        resolved = cu_policy.resolve_click_method("auto", element_index=element_index, point=point)
        assert resolved != CLICK_METHOD_GLOBAL

    def test_global_is_not_in_the_resolvers_reachable_set(self):
        """Structural: the pointer-moving set and what ``auto`` can produce are
        DISJOINT, so a future branch added to the resolver is still bounded."""
        reachable = {
            cu_policy.resolve_click_method("auto", element_index=idx, point=pt)
            for idx, pt in ((0, None), (None, (1.0, 2.0)), (None, None))
        }
        assert reachable & POINTER_MOVING_METHODS == set()

    def test_auto_click_with_coordinates_reaches_the_driver_as_app_post(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        """End-to-end: even with the opt-in ON and governance permitting, an ``auto``
        request must not arrive at the driver as the pointer-moving method."""
        _enable(keystone)
        _get_state()
        result = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, x=7, y=8)
        assert not result.startswith(ERROR_PREFIX), result
        clicks = [args for name, args in fake_backend.calls if name == "click"]
        assert clicks[0]["method"] == "app_post"
        assert clicks[0]["moves_pointer"] is False

    def test_auto_drag_reaches_the_driver_as_app_post(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        _enable(keystone)
        _get_state()
        result = _dispatch(TOOL_DRAG, app=FAKE_FILES_APP.name, from_x=1, from_y=2, to_x=3, to_y=4)
        assert not result.startswith(ERROR_PREFIX), result
        drags = [args for name, args in fake_backend.calls if name == "drag"]
        assert drags[0]["method"] == "app_post"
        assert drags[0]["moves_pointer"] is False


class TestCursorMotionIsWiredToThePointerPath:
    """Cursor Motion must actually RUN, not merely exist.

    The overlay supervisor, the motion planner and the AppKit child are each
    unit-tested, but unless a production dispatch path calls them the feature
    never appears on a user's screen. These pin the
    call at the one place it belongs: immediately before a REAL-POINTER gesture.
    """

    @pytest.fixture
    def motions(self, monkeypatch) -> list:
        """Record ``show_pointer_motion`` calls, with the target window, instead of drawing."""
        from kiro_crew.computer_use import overlay as overlay_mod

        seen: list = []
        monkeypatch.setattr(
            overlay_mod,
            "show_pointer_motion",
            lambda x, y, count=1, *, window_id: seen.append((x, y, count, window_id)),
        )
        return seen

    def test_a_global_click_animates_the_cursor_to_the_target(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, monkeypatch, motions
    ):
        _enable(keystone)
        _get_state()
        result = _dispatch(
            TOOL_CLICK, app=FAKE_FILES_APP.name, x=42, y=99, click_method="global", click_count=2
        )
        assert not result.startswith(ERROR_PREFIX), result
        # Drawn above the window the click addresses, never above every window.
        assert motions == [(42, 99, 2, FAKE_FILES_APP.window_id)]

    def test_an_app_scoped_click_animates_NOTHING(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, motions
    ):
        """The physical cursor does not move on this path, so drawing one would lie."""
        _enable(keystone)
        _get_state()
        result = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, x=42, y=99, click_method="app_post")
        assert not result.startswith(ERROR_PREFIX), result
        assert motions == []

    def test_an_accessibility_press_animates_NOTHING(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, motions
    ):
        _enable(keystone)
        _get_state()
        save = next(
            rec.index
            for rec in cu_index.get_shared_index()
            .get(FAKE_FILES_APP.window_key, session_key=_SESSION)
            .elements
            if rec.title == "Save"
        )
        result = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=save)
        assert not result.startswith(ERROR_PREFIX), result
        assert motions == []

    def test_a_global_drag_animates_to_the_START_point_only(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, monkeypatch, motions
    ):
        """The sweep itself is drawn by the real cursor the driver moves."""
        _enable(keystone)
        _get_state()
        result = _dispatch(
            TOOL_DRAG,
            app=FAKE_FILES_APP.name,
            from_x=10,
            from_y=20,
            to_x=30,
            to_y=40,
            click_method="global",
        )
        assert not result.startswith(ERROR_PREFIX), result
        assert motions == [(10, 20, 1, FAKE_FILES_APP.window_id)]

    def test_an_unrecognized_keystone_key_does_not_imply_the_primary_enable(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        """Only ``enabled`` enables. Anything else on the keystone is not a grant.

        ``allow_pointer_move`` looks like a consent switch, but ``PolicyConfig.from_state``
        never reads it, so a keystone carrying only it resolves to DISABLED.
        """
        keystone.write_text(json.dumps({"allow_pointer_move": True}), encoding="utf-8")
        result = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, x=1, y=2, click_method="global")
        assert result.startswith(ERROR_PREFIX)
        assert "disabled" in result
        assert fake_backend.calls == []

    def test_an_app_post_click_never_consults_the_pointer_permit(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, monkeypatch
    ):
        """A pointer-free click must not travel the real-pointer code path at all.

        ``require_pointer_move`` is a no-op, but its CALL marks which gestures move the
        cursor; an ``app_post`` click asking for it means that tracking is lost.
        """
        from kiro_crew.computer_use import gate as cu_gate

        asked: list[str] = []
        monkeypatch.setattr(
            cu_gate,
            "require_pointer_move",
            lambda *a, **k: asked.append("asked") or None,
        )
        _enable(keystone)
        _get_state()
        for args in (
            {"element_index": _pressable_index()},
            {"x": 1, "y": 2},
            {"x": 1, "y": 2, "click_method": "app_post"},
        ):
            assert not _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, **args).startswith(
                ERROR_PREFIX
            )
        assert asked == [], "a pointer-free click must not consult the pointer permit"

    def test_a_permitted_pointer_move_is_audited_by_method(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, monkeypatch
    ):
        """SEL must record the METHOD on the ALLOW path, so "did the agent ever take
        control of my mouse?" is answerable from the trail."""
        recorded: list[dict] = []

        class _Sel:
            def log_tool_invocation(self, **kwargs):
                recorded.append(kwargs)

            def log_governance_decision(self, **kwargs):
                pass

        monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Sel())
        _enable(keystone)
        _get_state()
        _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, x=1, y=2, click_method="global")
        pointer_records = [r for r in recorded if r.get("tool_kind") == "computer_use_pointer"]
        assert pointer_records
        assert CLICK_METHOD_GLOBAL in pointer_records[-1]["resources"]

    def test_a_pointer_free_click_emits_no_pointer_audit_record(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, monkeypatch
    ):
        recorded: list[dict] = []

        class _Sel:
            def log_tool_invocation(self, **kwargs):
                recorded.append(kwargs)

            def log_governance_decision(self, **kwargs):
                pass

        monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Sel())
        _enable(keystone)
        _get_state()
        _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=_pressable_index())
        assert not [r for r in recorded if r.get("tool_kind") == "computer_use_pointer"]


class TestDragTool:
    def test_all_four_coordinates_reach_the_driver(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        _enable(keystone)
        _get_state()
        result = _dispatch(
            TOOL_DRAG, app=FAKE_FILES_APP.name, from_x=10, from_y=20, to_x=110, to_y=220
        )
        assert not result.startswith(ERROR_PREFIX), result
        drags = [args for name, args in fake_backend.calls if name == "drag"]
        assert drags[0]["start"] == (10.0, 20.0)
        assert drags[0]["end"] == (110.0, 220.0)

    def test_drag_has_no_element_form(self, keystone: Path):
        """A drag's meaning IS the path between two points, and no accessibility
        action expresses it — so ``element_index`` is not even a field."""
        with pytest.raises(ValidationError):
            mcp_computer._validate_args(
                TOOL_DRAG,
                {
                    "app": "Finder",
                    "element_index": 0,
                    "from_x": 1,
                    "from_y": 2,
                    "to_x": 3,
                    "to_y": 4,
                },
            )

    def test_accessibility_method_is_refused_for_a_drag(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        _enable(keystone)
        _get_state()
        result = _dispatch(
            TOOL_DRAG,
            app=FAKE_FILES_APP.name,
            from_x=1,
            from_y=2,
            to_x=3,
            to_y=4,
            click_method="accessibility",
        )
        assert result.startswith(ERROR_PREFIX)
        assert not [args for name, args in fake_backend.calls if name == "drag"]

    def test_drag_is_refused_while_the_feature_is_disabled(
        self, home: Path, fake_backend: FakeComputerUseBackend
    ):
        result = _dispatch(TOOL_DRAG, app=FAKE_FILES_APP.name, from_x=1, from_y=2, to_x=3, to_y=4)
        assert result.startswith(ERROR_PREFIX)
        assert fake_backend.calls == []

    def test_drag_is_refused_for_a_blocked_app(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        """The one retained refusal applies to the new verb like every other one.

        Retargeted from a terminal (not refused) onto Kiro Crew's own window,
        which stays refused because driving our own Settings UI would route around
        the keystone that holds the primary enable.
        """
        _enable(keystone)
        result = _dispatch(TOOL_DRAG, app="Kiro Crew", from_x=1, from_y=2, to_x=3, to_y=4)
        assert result.startswith(ERROR_PREFIX)
        assert not [args for name, args in fake_backend.calls if name == "drag"]

    def test_drag_result_carries_the_refreshed_tree(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        """Every mutator ends with a structural re-walk, so the model can see what it
        did without a second call."""
        _enable(keystone)
        _get_state()
        result = _dispatch(TOOL_DRAG, app=FAKE_FILES_APP.name, from_x=1, from_y=2, to_x=3, to_y=4)
        assert "Refreshed state:" in result


def _index_titled(title: str) -> int:
    """The fake Files tree's index for the node titled *title*, from the cached walk."""
    snap = cu_index.get_shared_index().get(FAKE_FILES_APP.window_key, session_key=_SESSION)
    assert snap is not None, "call _get_state() first"
    return next(rec.index for rec in snap.elements if rec.title == title)


def _effect_rows(text: str) -> list[str]:
    return [row for row in text.split("\n") if row.startswith(effect.EFFECT_PREFIX)]


#: One ok call of every mutating verb on the fake Files window, keyed for the test id.
_MUTATIONS = {
    "click-element": (TOOL_CLICK, lambda: {"element_index": _index_titled("Save")}),
    "click-point": (TOOL_CLICK, lambda: {"x": 10, "y": 20}),
    "drag": (TOOL_DRAG, lambda: {"from_x": 1, "from_y": 2, "to_x": 3, "to_y": 4}),
    "type-text": (TOOL_TYPE_TEXT, lambda: {"element_index": _index_titled("Search"), "text": "q"}),
    "press-key": (TOOL_PRESS_KEY, lambda: {"element_index": _index_titled("Search"), "key": "a"}),
    "set-value": (
        TOOL_SET_VALUE,
        lambda: {"element_index": _index_titled("Search"), "value": "annual"},
    ),
    "scroll": (TOOL_SCROLL, lambda: {"element_index": _index_titled("Search"), "direction": "up"}),
    "perform-action": (
        TOOL_PERFORM_ACTION,
        lambda: {"element_index": _index_titled("Save"), "action": "AXShowMenu"},
    ),
}


class TestEveryMutationCarriesOneEffectLine:
    """One Effect line per ok mutation, between the action's line and ``Refreshed state:``.

    Only ``service._act`` adds it, so a second writer anywhere on the path shows up here
    as a doubled line. A launch, an observation and every refusal carry none.
    """

    @pytest.mark.parametrize("name", sorted(_MUTATIONS))
    def test_it_sits_right_before_the_refreshed_state(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, name: str
    ):
        _enable(keystone)
        _get_state()
        tool, args = _MUTATIONS[name]
        out = _dispatch(tool, app=FAKE_FILES_APP.name, **args())
        assert not out.startswith(ERROR_PREFIX), out
        header, marker, _ = out.partition("\n\nRefreshed state:\n")
        assert marker, out
        detail, _, last = header.rpartition("\n")
        assert detail, "the action's own line comes first"
        assert last.startswith(effect.EFFECT_PREFIX), header
        assert _effect_rows(out) == [last], "exactly one Effect line"

    @pytest.mark.parametrize("name", sorted(set(_MUTATIONS) - {"set-value"}))
    def test_a_verb_that_reads_nothing_back_says_what_the_window_shows(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, name: str
    ):
        _enable(keystone)
        _get_state()
        tool, args = _MUTATIONS[name]
        out = _dispatch(tool, app=FAKE_FILES_APP.name, **args())
        seen = effect.seen(effect.line(None), False, "", whole=True)
        # Only the press of "Save" asks the app to save, and not the menu that it opens.
        asked = f" {saving.NOT_SHOWN}" if name == "click-element" else ""
        assert _effect_rows(out) == [f"{seen}{asked}"]

    def test_the_fake_set_value_reads_its_own_element_back(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        """The shipped fake confirms from its model, so the confirmed path runs end to end."""
        _enable(keystone)
        _get_state()
        tool, args = _MUTATIONS["set-value"]
        out = _dispatch(tool, app=FAKE_FILES_APP.name, **args())
        confirmed = effect.line(EffectFact(readback=READBACK_MATCHED, same_handle=True))
        assert _effect_rows(out) == [confirmed]
        assert "annual" not in out.partition("\n\nRefreshed state:\n")[0], "no value quoted"

    def test_a_refusal_carries_none(self, keystone: Path, fake_backend: FakeComputerUseBackend):
        _enable(keystone)
        _get_state()
        fake_backend.force_error = "the driver refused it"
        tool, args = _MUTATIONS["set-value"]
        out = _dispatch(tool, app=FAKE_FILES_APP.name, **args())
        assert out.startswith(ERROR_PREFIX)
        assert not _effect_rows(out)

    def test_a_drift_refusal_carries_none(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        _enable(keystone)
        _get_state()
        save = _index_titled("Save")
        fake_backend.restage_title(FAKE_FILES_APP.key, save, "Delete")
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=save)
        assert out.startswith(ERROR_PREFIX)
        assert not _effect_rows(out)

    def test_a_launch_and_an_observation_carry_none(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        """The launch header is the action header, and still carries no Effect line."""
        _enable(keystone)
        launched = _dispatch(TOOL_LAUNCH_APP, app="Fake Draw")
        assert not launched.startswith(ERROR_PREFIX), launched
        assert "Refreshed state:" in launched
        assert not _effect_rows(launched)
        assert not _effect_rows(_get_state())
        assert not _effect_rows(_dispatch(TOOL_LIST_APPS))

    def test_a_launch_with_no_window_yet_carries_none(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        _enable(keystone)
        fake_backend.launched_with_window = False
        launched = _dispatch(TOOL_LAUNCH_APP, app="Fake Draw")
        assert not launched.startswith(ERROR_PREFIX), launched
        assert not _effect_rows(launched)

    def test_the_redacted_header_keeps_it(self, keystone: Path, fake_backend):
        """The header is redacted as one piece, Effect line included, and loses nothing."""
        out = TestTheActionHeaderIsRedacted()._dispatch_click(keystone, fake_backend)
        assert FAKE_CREDENTIAL_FIXTURE not in out
        assert _effect_rows(out) == [effect.seen(effect.line(None), False, "", whole=True)]


class TestTheActionHeaderIsRedacted:
    """The action header of ``"<detail>\\n\\nRefreshed state:\\n<tree>"`` is redacted too.

    ``detail`` interpolates app-supplied text such as ``app.name``, which a process can
    set to ``Notes key=AKIA…``; one unredacted line is the whole failure.
    """

    @staticmethod
    def _credential_named_app() -> AppRef:
        """The Files fixture, renamed to carry a credential-shaped literal.

        Renamed rather than added so its staged tree still resolves: the index is
        keyed by ``window_key`` (pid + window id), which is unchanged.
        """
        return AppRef(
            name=f"Notes aws_secret_access_key={FAKE_CREDENTIAL_FIXTURE}",
            pid=FAKE_FILES_APP.pid,
            bundle_id=FAKE_FILES_APP.bundle_id,
            window_id=FAKE_FILES_APP.window_id,
            window_title=FAKE_FILES_APP.window_title,
        )

    def _dispatch_click(self, keystone: Path, fake_backend) -> str:
        _enable(keystone)
        app = self._credential_named_app()
        fake_backend.apps = (app,) + tuple(
            a for a in fake_backend.apps if a.key != FAKE_FILES_APP.key
        )
        _dispatch(TOOL_GET_STATE, app=app.name)
        return _dispatch(TOOL_CLICK, app=app.name, x=10, y=20)

    def test_a_credential_in_the_app_NAME_never_reaches_the_model(
        self, keystone: Path, fake_backend
    ):
        out = self._dispatch_click(keystone, fake_backend)
        # The action succeeded, so the header really was rendered (this would pass
        # trivially against a refusal).
        assert "Refreshed state:" in out
        assert FAKE_CREDENTIAL_FIXTURE not in out
        assert "REDACTED" in out

    def test_the_TREE_half_is_not_redacted_a_SECOND_time(self, keystone: Path, fake_backend):
        """The header and the body are redacted SEPARATELY, never as one joined string.

        The screenshot spool path is appended after ``render_tree``'s pass and must stay
        byte-exact; ``redact_credentials`` would read it as a bare secret. Asserted on the
        source because action results use ``want_image=False`` and carry no screenshot note.
        """
        import inspect

        source = inspect.getsource(cu_tools._run)
        # The header is redacted at the interpolation...
        assert "redact_result(detail)" in source
        # ...and the body is passed through as-is, never re-redacted.
        assert "redact_result(body)" not in source


class TestTheSkillContractMatchesTheRuntime:
    """The skill and spec say keyboard verbs need an element index, as the runtime enforces.

    ``_ELEMENT_REQUIRED_TOOLS`` refuses an indexless keyboard call: an unnamed target has
    no role for the secure-field check. A stale doc makes the model learn this by failing.
    """

    _SKILL = (
        Path(__file__).resolve().parents[1] / "src/kiro_crew/builtin_skills/computer-use/SKILL.md"
    )

    _SPEC = Path(__file__).resolve().parents[1] / "docs/system-specs/modules/computer-use.md"

    def test_the_spec_names_every_screenshot_spool_writer(self):
        """The security contract must cover every place that persists pixels."""
        text = self._SPEC.read_text(encoding="utf-8")
        writers = {
            "service._persist_image",
            "capture_macos.persist_jpeg",
            "capture_windows.persist_jpeg",
        }
        missing = {writer for writer in writers if writer not in text}
        assert not missing, missing
        assert "invocation-owned partial frame" in text

    def test_the_skill_does_not_advertise_an_optional_element_index(self):
        text = skill_text(self._SKILL)
        assert "element_index?" not in text
        # And it says WHY, so a reader does not "helpfully" make it optional again.
        assert "required" in text.lower()

    def test_the_SPEC_does_not_claim_indexless_input_works(self):
        """The spec lists indexless keyboard input under **What still refuses**.

        A spec claiming the control is gone would mislead a security audit.
        """
        text = self._SPEC.read_text(encoding="utf-8")
        assert "**indexless keyboard input**" not in text
        assert "Indexless keyboard input" in text

    @pytest.mark.parametrize("tool", [TOOL_TYPE_TEXT, TOOL_PRESS_KEY])
    def test_the_runtime_really_does_refuse_an_indexless_keyboard_call(
        self, tool, keystone: Path, fake_backend
    ):
        """The behaviour the doc now matches — asserted so "the doc is right" is a
        verified claim rather than two files that happen to agree today."""
        _enable(keystone)
        _get_state()
        args = {"app": FAKE_FILES_APP.name}
        args["text" if tool == TOOL_TYPE_TEXT else "key"] = (
            "hi" if tool == TOOL_TYPE_TEXT else "return"
        )
        out = _dispatch(tool, **args)
        assert out.startswith(ERROR_PREFIX)
        assert "element_index" in out

    def test_click_is_the_ONLY_element_tool_with_an_alternative(self):
        """The exception, pinned. ``computer_click`` may omit the index because
        coordinates are a target the chokepoint can still check; nothing else has one,
        so a future tool cannot quietly join that list."""
        assert TOOL_CLICK not in cu_tools._ELEMENT_REQUIRED_TOOLS
        for tool in (TOOL_TYPE_TEXT, TOOL_PRESS_KEY, TOOL_SET_VALUE, TOOL_SCROLL):
            assert tool in cu_tools._ELEMENT_REQUIRED_TOOLS, tool

    def test_no_worked_example_in_the_skill_omits_a_required_element_index(self):
        """The shipped example must be RUNNABLE, not just the prose correct.

        An example call without ``element_index`` is refused, so a model copying it fails.
        """
        text = skill_text(self._SKILL)
        offenders: list[str] = []
        for line in text.splitlines():
            stripped = line.strip()
            for tool in sorted(cu_tools._ELEMENT_REQUIRED_TOOLS):
                # Only literal invocations, not the signature rows in the tool table
                # (which are rendered as `| \`tool(app, element_index, …)\` |`).
                if stripped.startswith(f"{tool}(") and "element_index" not in stripped:
                    offenders.append(stripped)
        assert not offenders, (
            "SKILL.md shows call(s) that every layer refuses — a model copying them "
            f"gets an error, not a result: {offenders}"
        )

    def test_the_skill_documents_the_truncated_screenshot_suppression(self):
        """Every non-failure message the model can see belongs in the skill's table.

        A screenshot suppressed on a truncated walk is routine for browsers; the skill must
        quote ``TRUNCATED_WINDOW_NOTE`` so the model reads it as an answer, not a fault.
        """
        from kiro_crew.computer_use.types import TRUNCATED_WINDOW_NOTE

        text = skill_text(self._SKILL)
        # The distinctive opening clause, not the whole sentence: the table wraps it.
        head = TRUNCATED_WINDOW_NOTE.split(",")[0]
        assert head in text, f"SKILL.md does not document the {head!r} response"
        # And the remedy the model can actually act on.
        assert "max_tree_nodes" in TRUNCATED_WINDOW_NOTE


def _pin_platform(monkeypatch: pytest.MonkeyPatch, *, windows: bool) -> None:
    monkeypatch.setattr(platform_compat, "IS_MACOS", not windows)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)


def test_the_app_examples_name_forms_the_hosts_resolver_accepts(monkeypatch):
    """Windows has no bundle id, so a macOS example there is refused.

    ``apps_windows.resolve_app`` matches an app name, an image name, the exe stem or a
    title fragment. The macOS text stays as it was.
    """
    _pin_platform(monkeypatch, windows=True)
    tools = {t["name"]: t for t in mcp_computer._tool_definitions()}
    shared = [
        t["inputSchema"]["properties"]["app"]["description"]
        for name, t in tools.items()
        if "app" in t["inputSchema"]["properties"] and name != TOOL_LAUNCH_APP
    ]
    assert shared
    for text in shared:
        assert "'notepad.exe'" in text
        assert "com.apple" not in text and "bundle id" not in text
    assert "bundle id" not in tools[TOOL_LIST_APPS]["description"]
    assert '"notepad.exe"' in skill_text(TestTheSkillContractMatchesTheRuntime._SKILL)

    _pin_platform(monkeypatch, windows=False)
    macos = {t["name"]: t for t in mcp_computer._tool_definitions()}
    assert macos[TOOL_GET_STATE]["inputSchema"]["properties"]["app"]["description"] == (
        "Application to target: a display name ('Finder', 'Preview') or a bundle id "
        "('com.apple.finder'). Call computer_list_apps to see what is on screen."
    )
    assert "with their bundle id and window title" in macos[TOOL_LIST_APPS]["description"]


class TestTheDriftWalkHonoursTheSnapshotBudget:
    """A raised ``max_tree_nodes`` must not make its own elements un-actionable.

    The drift walk re-walks at ``Snapshot.walk_budget``. At the config default (1200),
    element 1400 from a 2001-node snapshot would be refused on every retry.
    """

    @staticmethod
    def _wide_tree(count: int = 1500, *, named_from: int = 0):
        """*count* buttons under one window; those before *named_from* are plain images,
        which a tree cut to fit the reply leaves out first."""
        from kiro_crew.testing.fake_computer_use import FakeNode

        return FakeNode(
            role="AXWindow",
            title="Wide",
            children=tuple(
                (
                    FakeNode(role="AXImage")
                    if i < named_from
                    else FakeNode(role="AXButton", title=f"b{i}", actions=("AXPress",))
                )
                for i in range(count)
            ),
        )

    def test_an_element_above_the_config_default_stays_actionable(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        _enable(keystone)
        fake_backend.trees[FAKE_FILES_APP.key] = self._wide_tree(named_from=1390)
        shown = _dispatch(
            TOOL_GET_STATE, app=FAKE_FILES_APP.name, max_tree_nodes=2001, screenshot=False
        )
        assert '1400 button "b1399"' in shown, "the raised budget did not render element 1400"

        result = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=1400)
        assert not result.startswith(ERROR_PREFIX), result
        assert "no element at that index" not in result

    def test_the_snapshot_records_the_budget_it_was_walked_at(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        """The mechanism, asserted directly: a stamp of ``None`` would silently
        restore the old behaviour via the ``or req`` fallback."""
        _enable(keystone)
        fake_backend.trees[FAKE_FILES_APP.key] = self._wide_tree(20)
        _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, max_tree_nodes=1777, screenshot=False)
        svc = cu_service.get_shared_service()
        cached = svc.index.get(FAKE_FILES_APP.window_key, session_key=_SESSION)
        assert cached is not None
        assert cached.walk_budget is not None, "service.snapshot did not stamp walk_budget"
        assert cached.walk_budget.max_nodes == 1777

    def test_the_drift_walk_reuses_that_budget_not_the_config_default(
        self, keystone: Path, fake_backend: FakeComputerUseBackend
    ):
        """Read off the fake's own journal, so this pins the request the driver saw."""
        _enable(keystone)
        fake_backend.trees[FAKE_FILES_APP.key] = self._wide_tree(20)
        _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, max_tree_nodes=1777, screenshot=False)
        fake_backend.calls.clear()
        _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=3)
        walks = [kw["max_nodes"] for name, kw in fake_backend.calls if name == "snapshot"]
        assert walks, "the mutating action performed no verification walk"
        assert all(n == 1777 for n in walks), (
            f"the drift/refresh walks used {walks} instead of the snapshot's own 1777 — "
            "an element the model was legitimately shown would be refused"
        )
