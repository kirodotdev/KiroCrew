"""A coordinate ``auto`` click resolved to the indexed control the live hit test finds.

``point_click`` is platform-free: a backend names the roles a point may press in
``ComputerUseBackend.point_click_roles`` and answers ``point_target`` with the control
its own hit test finds on top at the point, and the dispatcher turns a left single or
double ``auto`` click at x/y into an ``accessibility`` click on the ONE record of the
session's cached snapshot that is that control by role, title and frame. Pinned here
against the shipped fake, given a role set and a scripted hit test:

* the control the hit test names is pressed, even where a smaller record also holds
  the point (an area rule would press a control hidden under a flyout);
* the match (role, title and frame all equal; a frameless record never matches; the
  hit's frame must hold the window-local point, so the window origin is subtracted);
* every miss refuses BY NAME with nothing sent: the hit test's own refusal, no control
  there, not indexed, cut off, ambiguous, disabled, secure, a moved window, unknown
  bounds, no state and expired state;
* only the caller's own ``auto``, the left button and one or two clicks resolve, so any
  other click keeps today's path and the hit test is never asked;
* the resolved request never moves the pointer, and the drift check runs on the
  matched element before anything is pressed;
* a press that asked nobody, as what it was judged by commits nothing, goes by what is at the
  point right before it: each click and both ends of a drag, by each method;
* on a backend that posts points, a click where nothing is to press goes on to
  ``sky_click``, and one that misses for any other reason does not;
* a target ``policy.check_app`` refuses (the blocked list, or an allowed-apps entry
  whose program the backend's ``verify_anchor`` refuses) is refused before the window
  or the point is read, in the text an index click gets.
"""

from __future__ import annotations

import json
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable, _get_state

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import card_control, commit_rule, disabled_target
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import point_click, point_hit_macos, policy, served_call
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use import what_changed
from kiro_crew.computer_use.backend import UnsupportedBackend
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.macos_driver import MacOSBackend
from kiro_crew.computer_use.point_click import PointHit
from kiro_crew.computer_use.point_click_windows import POINT_CLICK_ROLES
from kiro_crew.computer_use.types import (
    AX_PRESS_ACTION,
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_GLOBAL,
    CLICK_METHOD_SKY_CLICK,
    ERR_NO_STATE,
    ERROR_PREFIX,
    PLATFORM_MACOS,
    SNAPSHOT_TTL_SECS,
    TOOL_CLICK,
    TOOL_DRAG,
    TOOL_GET_STATE,
    AppRef,
    ClickRequest,
    ComputerUseError,
    DeniedApp,
    DriverResult,
    ElementRec,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.fake_computer_use import (
    FAKE_FILES_APP,
    FAKE_WINDOW_BOUNDS,
    FakeComputerUseBackend,
    FakeNode,
)

_ROLES = frozenset({"AXButton", "AXCell"})
_LABEL = FAKE_FILES_APP.bundle_id
_OX, _OY = FAKE_WINDOW_BOUNDS[0], FAKE_WINDOW_BOUNDS[1]

_OPEN = FakeNode(
    role="AXButton", title="Open", actions=(AX_PRESS_ACTION,), frame=(20.0, 108.0, 60.0, 24.0)
)
_ROW = FakeNode(
    role="AXCell",
    title="Row",
    actions=(AX_PRESS_ACTION,),
    frame=(10.0, 100.0, 400.0, 40.0),
    children=(_OPEN,),
)
#: A page link and the larger navigation item drawn on top of it: the point below
#: lies in both, and the hit test names the navigation item.
_RENAME = FakeNode(
    role="AXButton", title="Rename", actions=(AX_PRESS_ACTION,), frame=(209.0, 220.0, 63.0, 26.0)
)
_SYSTEM = FakeNode(
    role="AXCell", title="System", actions=(AX_PRESS_ACTION,), frame=(29.0, 189.0, 347.0, 45.0)
)
#: Two look-alikes in one place.
_TWIN = FakeNode(
    role="AXButton", title="Twin", actions=(AX_PRESS_ACTION,), frame=(700.0, 300.0, 50.0, 20.0)
)

#: Pre-order indices: 0 window, 1 row, 2 Open, 3 Rename, 4 System, 5 and 6 the twins.
_TREE = FakeNode(
    role="AXWindow",
    title="Documents",
    frame=(0.0, 0.0, 900.0, 600.0),
    children=(_ROW, _RENAME, _SYSTEM, _TWIN, _TWIN),
)
_I_ROW, _I_OPEN, _I_RENAME, _I_SYSTEM = 1, 2, 3, 4


def _at(local: "tuple[float, float]") -> "tuple[float, float]":
    """The screen point over the window-local *local*."""
    return (_OX + local[0], _OY + local[1])


_ON_OPEN = _at((30.0, 115.0))
_ON_ROW_ONLY = _at((300.0, 120.0))
_ON_SYSTEM_OVER_RENAME = _at((231.0, 228.0))
_ON_SYSTEM = _at((100.0, 210.0))
_ON_TWIN = _at((710.0, 305.0))
_ON_NOTHING = _at((800.0, 500.0))


def _hit(node: FakeNode, **changes: Any) -> PointHit:
    """What a hit test reports for *node*, with *changes* applied."""
    found = PointHit(
        role=node.role,
        title=node.title,
        frame=node.frame,
        enabled=node.enabled,
        itself=(node.role, node.title),
    )
    return replace(found, **changes)


class _PointBackend(FakeComputerUseBackend):
    """The shipped fake with a role set, a scripted hit test, a live window rect, a log."""

    def __init__(self, roles: frozenset[str] = _ROLES) -> None:
        super().__init__()
        self.point_click_roles = roles
        self.live: "tuple[float, float, float, float] | None" = FAKE_WINDOW_BOUNDS
        self.bounds_reads = 0
        self.requests: list[ClickRequest] = []
        #: Screen point -> what the hit test answers there.
        self.hits: "dict[tuple[float, float], PointHit | str]" = {
            _ON_OPEN: _hit(_OPEN),
            _ON_ROW_ONLY: _hit(_ROW),
            _ON_SYSTEM_OVER_RENAME: _hit(_SYSTEM),
            _ON_TWIN: _hit(_TWIN),
        }
        self.asked: "list[tuple[tuple[float, float], Any, int]]" = []
        #: The other apps' windows over a point with no entry in :attr:`hits`, which is one where
        #: nothing is, or ``None`` without a ``sky_click``.
        self.over: "tuple[AppRef, ...] | None" = None

    def under_sky_click(
        self, app: AppRef, point: "tuple[float, float]"
    ) -> "tuple[AppRef, ...] | None":
        return None if point in self.hits else self.over

    def window_bounds(self, app: AppRef) -> "tuple[float, float, float, float] | None":
        self.bounds_reads += 1
        return self.live

    def point_target(
        self,
        app: AppRef,
        point: "tuple[float, float]",
        *,
        origin: "tuple[float, float, float, float]",
    ) -> "PointHit | str":
        self.asked.append((point, origin))
        if point in self.hits:
            return self.hits[point]
        return super().point_target(app, point, origin=origin)

    def click(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        req: ClickRequest,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        self.requests.append(req)
        return super().click(app, rec, req, budget=budget)


def _install(instance: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    cu_backend.register_computer_use_backend(lambda: instance)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()
    monkeypatch.setattr(cu_tools, "POST_ACTION_SETTLE_SECS", 0)


@pytest.fixture(name="point_backend")
def point_backend_fixture(
    keystone: Any, fake_backend: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
) -> _PointBackend:
    """A role-set fake behind the dispatcher, with :data:`_TREE` staged and enabled.

    Layered on ``fake_backend`` so its teardown drops the registration and the
    shared singletons.
    """
    _enable(keystone)
    instance = _PointBackend()
    instance.stage_tree(FAKE_FILES_APP.key, _TREE)
    _install(instance, monkeypatch)
    return instance


def _click_at(point: "tuple[float, float]", **extra: Any) -> str:
    return _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, x=point[0], y=point[1], **extra)


def _clicks(backend: FakeComputerUseBackend) -> "list[dict[str, Any]]":
    return [kwargs for name, kwargs in backend.calls if name == "click"]


def _refusal_text(template: str, point: "tuple[float, float]", **extra: Any) -> str:
    return template.format(app=_LABEL, x=int(point[0]), y=int(point[1]), **extra)


# ── the match ──


def _rec(
    index: int, frame: Any, *, role: str = "Button", title: str = "Go", **kw: Any
) -> ElementRec:
    return ElementRec(index=index, role=role, title=title, frame=frame, **kw)


_FRAME = (10.0, 10.0, 20.0, 20.0)


class TestTheMatch:
    def test_role_title_and_frame_must_all_be_equal(self) -> None:
        hit = PointHit(role="Button", title="Go", frame=_FRAME, enabled=True)
        same = _rec(0, _FRAME)
        others = (
            _rec(1, _FRAME, role="ListItem"),
            _rec(2, _FRAME, title="Stop"),
            _rec(3, (10.0, 10.0, 20.0, 21.0)),
        )
        assert point_click.matches((same, *others), hit) == (same,)

    def test_a_frameless_record_never_matches(self) -> None:
        hit = PointHit(role="Button", title="Go", frame=None, enabled=True)
        assert point_click.matches((_rec(0, None),), hit) == ()
        framed = PointHit(role="Button", title="Go", frame=_FRAME, enabled=True)
        assert point_click.matches((_rec(0, None),), framed) == ()

    def test_look_alikes_all_match_in_index_order(self) -> None:
        hit = PointHit(role="Button", title="Go", frame=_FRAME, enabled=True)
        recs = (_rec(4, _FRAME), _rec(9, _FRAME))
        assert point_click.matches(recs, hit) == recs

    def test_the_rect_is_half_open_and_no_frame_holds_nothing(self) -> None:
        assert point_click.holds((0.0, 0.0, 10.0, 10.0), (0.0, 0.0))
        assert point_click.holds((0.0, 0.0, 10.0, 10.0), (9.5, 9.5))
        assert not point_click.holds((0.0, 0.0, 10.0, 10.0), (10.0, 5.0))
        assert not point_click.holds((0.0, 0.0, 10.0, 10.0), (5.0, 10.0))
        assert not point_click.holds(None, (0.0, 0.0))

    def test_a_control_is_named_by_role_then_title(self) -> None:
        assert point_click.describe("ListItem", "System") == "ListItem 'System'"
        assert point_click.describe("Button", "") == "Button"


# ── through the dispatcher ──


class TestThePointResolvesToTheControlOnTop:
    def test_the_control_drawn_on_top_wins_over_a_smaller_one_under_it(
        self, point_backend: _PointBackend
    ) -> None:
        """An area rule would press 'Rename': it is smaller and lies under 'System'."""
        _get_state()
        out = _click_at(_ON_SYSTEM_OVER_RENAME)
        assert not out.startswith(ERROR_PREFIX), out
        assert f"pressed element {_I_SYSTEM}" in out
        assert [c["index"] for c in _clicks(point_backend)] == [_I_SYSTEM]

    def test_the_control_is_pressed_by_element(self, point_backend: _PointBackend) -> None:
        _get_state()
        out = _click_at(_ON_OPEN)
        assert not out.startswith(ERROR_PREFIX), out
        assert _clicks(point_backend) == [
            {
                "app": FAKE_FILES_APP.key,
                "index": _I_OPEN,
                "method": CLICK_METHOD_ACCESSIBILITY,
                "point": None,
                "button": "left",
                "count": 1,
                "moves_pointer": False,
            }
        ]

    def test_a_point_on_the_container_alone_presses_the_container(
        self, point_backend: _PointBackend
    ) -> None:
        _get_state()
        assert f"pressed element {_I_ROW}" in _click_at(_ON_ROW_ONLY)
        assert [c["index"] for c in _clicks(point_backend)] == [_I_ROW]

    def test_the_hit_test_is_asked_in_the_snapshots_terms(
        self, point_backend: _PointBackend
    ) -> None:
        """The screen point, the snapshot's window origin and its text limit."""
        _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, text_limit=40)
        _click_at(_ON_OPEN)
        assert point_backend.asked == [(_ON_OPEN, FAKE_WINDOW_BOUNDS)]

    def test_the_resolved_request_never_moves_the_pointer(
        self, point_backend: _PointBackend
    ) -> None:
        _get_state()
        _click_at(_ON_OPEN, click_count=2)
        (req,) = point_backend.requests
        assert req.method == CLICK_METHOD_ACCESSIBILITY
        assert req.point is None
        assert req.resolved_from == _ON_OPEN
        assert req.requested_method == CLICK_METHOD_AUTO
        assert req.count == 2
        assert req.moves_pointer is False

    def test_the_drift_check_runs_on_the_matched_element(
        self, point_backend: _PointBackend
    ) -> None:
        """The press is verified against a fresh walk exactly as an element_index is."""
        _get_state()
        point_backend.restage_title(FAKE_FILES_APP.key, _I_OPEN, "Renamed")
        out = _click_at(_ON_OPEN)
        assert out.startswith(ERROR_PREFIX), out
        assert f"element_index {_I_OPEN} changed" in out
        assert _clicks(point_backend) == []


_ANCHOR_REASON = "the program file could not be checked"


class TestTheTargetPolicyRunsBeforeThePoint:
    @pytest.mark.parametrize(
        ("lists", "reason"),
        [
            pytest.param(
                {"extra_denied_apps": [FAKE_FILES_APP.name]},
                "added to the blocked list by the operator",
                id="blocked-list",
            ),
            pytest.param({"allowed_apps": [FAKE_FILES_APP.name]}, _ANCHOR_REASON, id="identity"),
        ],
    )
    def test_a_refused_target_reads_no_window_and_asks_no_hit_test(
        self,
        point_backend: _PointBackend,
        keystone: Any,
        monkeypatch: pytest.MonkeyPatch,
        lists: "dict[str, list[str]]",
        reason: str,
    ) -> None:
        """``policy.check_app`` refuses before the window or the point is read.

        The allowed-apps entry matches by name and the backend's ``verify_anchor``
        refuses the program behind it. Either refusal is the text an index click on
        the same target gets.
        """
        anchors: list[AppRef] = []

        def refuse(app: AppRef) -> str:
            anchors.append(app)
            return _ANCHOR_REASON

        monkeypatch.setattr(point_backend, "verify_anchor", refuse)
        _get_state()
        _enable(keystone, **lists)
        point_backend.bounds_reads = 0
        out = _click_at(_ON_OPEN)
        assert f"is a blocked target for computer use ({reason})" in out, out
        assert out == _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=_I_OPEN)
        assert bool(anchors) == ("allowed_apps" in lists)
        assert point_backend.bounds_reads == 0
        assert point_backend.asked == []
        assert _clicks(point_backend) == []


class TestEveryMissRefusesByNameWithNothingSent:
    def test_the_hit_tests_own_refusal_reaches_the_model(
        self, point_backend: _PointBackend
    ) -> None:
        point_backend.hits[_ON_OPEN] = "the hit test could not run here"
        _get_state()
        out = _click_at(_ON_OPEN)
        assert out == f"{ERROR_PREFIX}the hit test could not run here"
        assert _clicks(point_backend) == []

    def test_no_control_there(self, point_backend: _PointBackend) -> None:
        _get_state()
        out = _click_at(_ON_NOTHING)
        assert out.startswith(ERROR_PREFIX)
        assert _refusal_text(point_click.ERR_NO_CONTROL_AT_POINT, _ON_NOTHING) in out
        assert _clicks(point_backend) == []

    @pytest.mark.parametrize(
        "frame",
        [
            pytest.param((10.0, 100.0, 40.0, 10.0), id="climbed-control-beside-the-point"),
            pytest.param(None, id="frameless"),
        ],
    )
    def test_a_hit_whose_frame_does_not_hold_the_point(
        self, point_backend: _PointBackend, frame: Any
    ) -> None:
        """A tab item climbed to from its content panel is not the control under it."""
        point_backend.hits[_ON_ROW_ONLY] = _hit(_ROW, frame=frame)
        _get_state()
        out = _click_at(_ON_ROW_ONLY)
        assert _refusal_text(point_click.ERR_NO_CONTROL_AT_POINT, _ON_ROW_ONLY) in out
        assert _clicks(point_backend) == []

    def test_the_window_origin_is_subtracted_before_the_frame_is_tested(
        self, point_backend: _PointBackend
    ) -> None:
        """The same numbers as a WINDOW-LOCAL point are a screen point off the control."""
        local = (_ON_OPEN[0] - _OX, _ON_OPEN[1] - _OY)
        point_backend.hits[local] = _hit(_OPEN)
        _get_state()
        out = _click_at(local)
        assert _refusal_text(point_click.ERR_NO_CONTROL_AT_POINT, local) in out
        assert _clicks(point_backend) == []

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"frame": (24.0, 108.0, 60.0, 24.0)}, id="moved-since"),
            pytest.param({"title": "Open now"}, id="renamed-since"),
            pytest.param({"role": "AXCell"}, id="other-role"),
        ],
    )
    def test_a_control_the_snapshot_does_not_hold_there_is_not_indexed(
        self, point_backend: _PointBackend, changes: "dict[str, Any]"
    ) -> None:
        point_backend.hits[_ON_OPEN] = _hit(_OPEN, **changes)
        _get_state()
        out = _click_at(_ON_OPEN)
        assert _refusal_text(point_click.ERR_POINT_NOT_INDEXED, _ON_OPEN) in out
        assert _clicks(point_backend) == []

    @pytest.mark.parametrize(
        ("budget", "point", "control"),
        [
            pytest.param({"max_tree_nodes": 3}, _ON_SYSTEM_OVER_RENAME, "AXCell", id="node-budget"),
            pytest.param({"max_tree_depth": 1}, _ON_OPEN, "AXButton", id="depth-budget"),
        ],
    )
    def test_a_cut_off_walk_names_the_control_and_the_budget(
        self,
        point_backend: _PointBackend,
        budget: "dict[str, int]",
        point: "tuple[float, float]",
        control: str,
    ) -> None:
        """The node budget stops before 'System'; the depth budget before 'Open'."""
        _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, **budget)
        out = _click_at(point)
        expected = _refusal_text(point_click.ERR_POINT_TRUNCATED, point, control=control)
        assert expected in out
        assert "max_tree_nodes" in out and "click_method 'global'" in out
        assert _clicks(point_backend) == []

    def test_a_cut_elsewhere_does_not_explain_a_control_that_moved(
        self, point_backend: _PointBackend
    ) -> None:
        """'Open' is read and then moves by a few pixels, still under the point."""
        _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, max_tree_nodes=_I_OPEN + 1)
        point_backend.hits[_ON_OPEN] = _hit(_OPEN, frame=(24.0, 108.0, 60.0, 24.0))
        out = _click_at(_ON_OPEN)
        assert _refusal_text(point_click.ERR_POINT_NOT_INDEXED, _ON_OPEN) in out
        assert _clicks(point_backend) == []

    def test_look_alikes_in_one_place_are_ambiguous(self, point_backend: _PointBackend) -> None:
        _get_state()
        out = _click_at(_ON_TWIN)
        expected = _refusal_text(
            point_click.ERR_POINT_AMBIGUOUS, _ON_TWIN, control="AXButton 'Twin'", indices="5, 6"
        )
        assert expected in out
        assert _clicks(point_backend) == []

    def test_a_disabled_control_on_top_gives_the_disabled_text(
        self, point_backend: _PointBackend
    ) -> None:
        point_backend.hits[_ON_OPEN] = _hit(_OPEN, enabled=False)
        _get_state()
        out = _click_at(_ON_OPEN)
        expected = disabled_target.ERR_TARGET_DISABLED.format(
            action="a click", target=f"element {_I_OPEN}", app=_LABEL
        )
        assert expected in out
        assert _clicks(point_backend) == []

    def test_a_moved_window(self, point_backend: _PointBackend) -> None:
        _get_state()
        point_backend.live = (_OX + 10.0, _OY, FAKE_WINDOW_BOUNDS[2], FAKE_WINDOW_BOUNDS[3])
        out = _click_at(_ON_OPEN)
        assert _refusal_text(point_click.ERR_POINT_WINDOW_MOVED, _ON_OPEN) in out
        assert _clicks(point_backend) == []
        assert point_backend.asked == []

    def test_a_resized_window(self, point_backend: _PointBackend) -> None:
        _get_state()
        point_backend.live = (_OX, _OY, FAKE_WINDOW_BOUNDS[2] + 2.0, FAKE_WINDOW_BOUNDS[3])
        assert _refusal_text(point_click.ERR_POINT_WINDOW_MOVED, _ON_OPEN) in _click_at(_ON_OPEN)
        assert _clicks(point_backend) == []
        assert point_backend.asked == []

    def test_two_reads_of_one_window_that_round_apart(self, point_backend: _PointBackend) -> None:
        """macOS reads the two rects from two sources. The control is matched to the snapshot."""
        _get_state()
        point_backend.live = (_OX - 0.5, _OY + 0.5, *FAKE_WINDOW_BOUNDS[2:])
        assert _click_at(_ON_OPEN).startswith("pressed element")
        assert len(_clicks(point_backend)) == 1

    def test_unreadable_live_bounds(self, point_backend: _PointBackend) -> None:
        _get_state()
        point_backend.live = None
        assert _refusal_text(point_click.ERR_POINT_BOUNDS_UNKNOWN, _ON_OPEN) in _click_at(_ON_OPEN)
        assert _clicks(point_backend) == []
        assert point_backend.asked == []

    def test_a_snapshot_without_bounds(self, point_backend: _PointBackend) -> None:
        point_backend.stage_tree(FAKE_FILES_APP.key, replace(_TREE, frame=None))
        _get_state()
        assert _refusal_text(point_click.ERR_POINT_BOUNDS_UNKNOWN, _ON_OPEN) in _click_at(_ON_OPEN)
        assert _clicks(point_backend) == []
        assert point_backend.asked == []

    def test_no_state(self, point_backend: _PointBackend) -> None:
        out = _click_at(_ON_OPEN)
        assert ERR_NO_STATE.format(app=_LABEL, tool=TOOL_GET_STATE) in out
        assert _clicks(point_backend) == []
        assert point_backend.bounds_reads == 0
        assert point_backend.asked == []

    def test_expired_state_says_how_old(self, point_backend: _PointBackend) -> None:
        """Resolved before the budget read, which drops an expired entry unreported."""
        _get_state()
        shared = cu_index.get_shared_index()
        snap = shared.get(FAKE_FILES_APP.window_key, session_key=_SESSION)
        assert snap is not None
        shared.put(
            replace(snap, captured_at=snap.captured_at - SNAPSHOT_TTL_SECS - 5),
            session_key=_SESSION,
        )
        out = _click_at(_ON_OPEN)
        assert f"state for '{_LABEL}' is " in out and "s old" in out, out
        assert _clicks(point_backend) == []
        assert point_backend.asked == []


class _StubService:
    """The service reads ``resolve`` makes, over one snapshot and one hit."""

    backend = FakeComputerUseBackend()

    def __init__(self, snap: Snapshot, answer: "PointHit | str") -> None:
        self.snap = snap
        self.answer = answer

    def point_click_roles(self) -> frozenset[str]:
        return frozenset({"Button"})

    def cached(self, app: AppRef, *, session_key: str) -> Snapshot:
        return self.snap

    def window_bounds(self, app: AppRef) -> "tuple[float, float, float, float] | None":
        return self.snap.window_bounds

    def point_target(self, app: AppRef, point: Any, *, origin: Any) -> Any:
        return self.answer


class TestASecureRecordIsNeverPressedFromAPoint:
    def test_a_secure_match_refuses_as_no_control(self) -> None:
        """No shipped walk gives a secure record a frame; a backend that did is held."""
        app = AppRef(name="vault", pid=1, bundle_id="vault.app", window_id=3)
        rec = _rec(0, _FRAME, secure=True)
        snap = Snapshot(app=app, elements=(rec,), window_bounds=(0.0, 0.0, 100.0, 100.0))
        hit = PointHit(role="Button", title="Go", frame=_FRAME, enabled=True)
        svc: Any = _StubService(snap, hit)
        req = ClickRequest(
            method=CLICK_METHOD_APP_POST, point=(15.0, 15.0), requested_method=CLICK_METHOD_AUTO
        )
        with pytest.raises(ComputerUseError) as raised:
            point_click.resolve(svc, app, req, session_key=_SESSION)
        assert str(raised.value) == point_click.ERR_NO_CONTROL_AT_POINT.format(
            app="vault.app", x=15, y=15
        )
        plain = replace(snap, elements=(replace(rec, secure=False),))
        resolved = point_click.resolve(_StubService(plain, hit), app, req, session_key=_SESSION)  # type: ignore[arg-type]
        assert resolved is not None and resolved[0].index == 0


class TestTheDefaultSeamFailsClosed:
    def test_a_backend_with_roles_that_does_not_answer_refuses(
        self, keystone: Any, fake_backend: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class _RolesOnly(FakeComputerUseBackend):
            point_click_roles = _ROLES

            def window_bounds(self, app: AppRef) -> "tuple[float, float, float, float] | None":
                return FAKE_WINDOW_BOUNDS

        _enable(keystone)
        instance = _RolesOnly()
        instance.stage_tree(FAKE_FILES_APP.key, _TREE)
        _install(instance, monkeypatch)
        _get_state()
        out = _click_at(_ON_OPEN)
        assert _refusal_text(point_click.ERR_NO_CONTROL_AT_POINT, _ON_OPEN) in out
        assert _clicks(instance) == []

    def test_the_service_forwards_to_the_backend(self, point_backend: _PointBackend) -> None:
        svc = cu_service.get_shared_service()
        app = FAKE_FILES_APP
        answer = svc.point_target(app, _ON_OPEN, origin=FAKE_WINDOW_BOUNDS)
        assert answer == _hit(_OPEN)
        assert point_backend.asked == [(_ON_OPEN, FAKE_WINDOW_BOUNDS)]


class TestEveryOtherClickKeepsItsPath:
    @pytest.mark.parametrize(
        "extra",
        [
            pytest.param({"mouse_button": "right"}, id="right"),
            pytest.param({"mouse_button": "middle"}, id="middle"),
            pytest.param({"click_count": 3}, id="triple"),
        ],
    )
    def test_a_click_the_patterns_cannot_reproduce_stays_app_post(
        self, point_backend: _PointBackend, extra: "dict[str, Any]"
    ) -> None:
        _get_state()
        _click_at(_ON_OPEN, **extra)
        (req,) = point_backend.requests
        assert req.method == CLICK_METHOD_APP_POST
        assert req.point == _ON_OPEN
        assert req.resolved_from is None
        assert point_backend.bounds_reads == 0
        assert point_backend.asked == []

    @pytest.mark.parametrize("method", [CLICK_METHOD_APP_POST, CLICK_METHOD_GLOBAL])
    def test_a_named_method_keeps_its_route(
        self, point_backend: _PointBackend, method: str
    ) -> None:
        _get_state()
        _click_at(_ON_OPEN, click_method=method)
        (req,) = point_backend.requests
        assert req.method == method
        assert req.point == _ON_OPEN
        assert req.resolved_from is None
        assert point_backend.bounds_reads == 0
        assert point_backend.asked == []

    def test_an_empty_role_set_leaves_the_request_byte_identical(
        self, point_backend: _PointBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        plain = _PointBackend(roles=frozenset())
        plain.stage_tree(FAKE_FILES_APP.key, _TREE)
        _install(plain, monkeypatch)
        _get_state()
        _click_at(_ON_OPEN)
        built = cu_tools._build_click_request({"x": _ON_OPEN[0], "y": _ON_OPEN[1]})
        assert plain.requests == [built]
        assert built.method == CLICK_METHOD_APP_POST
        assert plain.bounds_reads == 0
        assert plain.asked == []

    @pytest.mark.parametrize("button", ["left", "right", "middle"])
    @pytest.mark.parametrize("count", [1, 2, 3])
    @pytest.mark.parametrize("point", [_ON_OPEN, _ON_NOTHING], ids=["control", "nothing"])
    def test_auto_never_reaches_a_pointer_moving_method(
        self,
        point_backend: _PointBackend,
        button: str,
        count: int,
        point: "tuple[float, float]",
    ) -> None:
        _get_state()
        _click_at(point, mouse_button=button, click_count=count)
        for call in _clicks(point_backend):
            assert call["method"] != CLICK_METHOD_GLOBAL
            assert call["moves_pointer"] is False


class TestABackendThatPostsPoints:
    """``posts_points``: what cannot be pressed goes the backend's own way instead."""

    @pytest.fixture(autouse=True)
    def _posts(self, point_backend: _PointBackend) -> None:
        point_backend.posts_points = True

    @pytest.mark.parametrize("point", [_ON_NOTHING, _ON_TWIN], ids=["nothing", "two alike"])
    def test_a_point_without_the_one_control_is_posted(
        self, point_backend: _PointBackend, point: "tuple[float, float]"
    ) -> None:
        _get_state()
        out = _click_at(point)
        assert not out.startswith(ERROR_PREFIX), out
        (req,) = point_backend.requests
        assert (req.method, req.point, req.resolved_from) == (CLICK_METHOD_APP_POST, point, None)
        assert not req.another_there

    @pytest.mark.parametrize(
        ("changes", "budget", "another"),
        [
            pytest.param({"title": "Remove"}, {}, True, id="renamed"),
            pytest.param({"frame": (24.0, 108.0, 60.0, 24.0)}, {}, True, id="moved"),
            pytest.param({"title": "Remove"}, {"max_tree_nodes": 3}, True, id="before the cut"),
            pytest.param({}, {"max_tree_depth": 1}, False, id="past the cut of the tree"),
        ],
    )
    def test_the_backend_is_told_of_a_control_that_changed_since(
        self,
        point_backend: _PointBackend,
        changes: "dict[str, Any]",
        budget: "dict[str, int]",
        another: bool,
    ) -> None:
        point_backend.hits[_ON_OPEN] = _hit(_OPEN, **changes)
        _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, **budget)
        _click_at(_ON_OPEN)
        (req,) = point_backend.requests
        assert (req.method, req.point) == (CLICK_METHOD_APP_POST, _ON_OPEN)
        assert req.another_there is another

    def test_a_control_is_still_pressed(self, point_backend: _PointBackend) -> None:
        _get_state()
        _click_at(_ON_OPEN)
        (req,) = point_backend.requests
        assert (req.method, req.resolved_from) == (CLICK_METHOD_ACCESSIBILITY, _ON_OPEN)

    def test_a_disabled_control_is_refused_and_not_posted_to(
        self, point_backend: _PointBackend
    ) -> None:
        point_backend.hits[_ON_OPEN] = _hit(_OPEN, enabled=False)
        _get_state()
        assert _click_at(_ON_OPEN).startswith(ERROR_PREFIX)
        assert point_backend.requests == []

    def test_nor_one_that_the_state_does_not_have(self, point_backend: _PointBackend) -> None:
        point_backend.hits[_ON_OPEN] = _hit(_OPEN, title="Not read", enabled=False)
        _get_state()
        expected = disabled_target.ERR_TARGET_DISABLED.format(
            action="a click",
            target=f"the {_OPEN.role} at ({int(_ON_OPEN[0])}, {int(_ON_OPEN[1])})",
            app=_LABEL,
        )
        assert expected in _click_at(_ON_OPEN)
        assert point_backend.requests == []

    def test_a_point_without_a_state_is_refused(self, point_backend: _PointBackend) -> None:
        assert _click_at(_ON_OPEN).startswith(ERROR_PREFIX)
        assert point_backend.requests == []

    def test_a_double_click_is_posted_whole(self, point_backend: _PointBackend) -> None:
        _get_state()
        _click_at(_ON_OPEN, click_count=2)
        (req,) = point_backend.requests
        assert (req.method, req.count) == (CLICK_METHOD_APP_POST, 2)
        assert point_backend.asked == []


def _judged(
    monkeypatch: pytest.MonkeyPatch,
    then: Any = lambda: None,
    tool: str = TOOL_CLICK,
    **args: Any,
) -> str:
    """A press that asks nobody, by default a click on Open, with *then* between its judgement
    and the press."""
    at = {"x": _ON_OPEN[0], "y": _ON_OPEN[1]} if tool == TOOL_CLICK else {}
    call = {"app": FAKE_FILES_APP.name, **at, **args}
    allowed = commit_rule.judged(_SESSION, tool, call)
    judge = cu_tools._is_for

    def judge_then(*asked: Any) -> bool:
        said = judge(*asked)
        then()
        return said

    monkeypatch.setattr(cu_tools, "_is_for", judge_then)
    return cu_tools.dispatch_tool(tool, call, session_key=_SESSION, allowed=allowed)


@pytest.mark.parametrize("posts", [False, True], ids=["presses only", "posts"])
class TestAClickThatWasJudged:
    """One that asks nobody goes by the reading it was judged in, whatever is there by then."""

    def test_the_control_that_was_judged_is_pressed(
        self, point_backend: _PointBackend, monkeypatch: pytest.MonkeyPatch, posts: bool
    ) -> None:
        point_backend.posts_points = posts
        _get_state()
        # The same window, read once more in between.
        out = _judged(monkeypatch, _get_state)
        assert not out.startswith(ERROR_PREFIX), out
        (req,) = point_backend.requests
        assert (req.method, req.resolved_from) == (CLICK_METHOD_ACCESSIBILITY, _ON_OPEN)

    @pytest.mark.parametrize("read", [True, False], ids=["read again", "not read"])
    def test_another_control_there_is_neither_pressed_nor_posted_to(
        self, point_backend: _PointBackend, monkeypatch: pytest.MonkeyPatch, posts: bool, read: bool
    ) -> None:
        point_backend.posts_points = posts
        _get_state()

        def becomes_delete() -> None:
            delete = replace(_OPEN, title="Delete")
            row = replace(_ROW, children=(delete,))
            tree = replace(_TREE, children=(row, *_TREE.children[1:]))
            point_backend.stage_tree(FAKE_FILES_APP.key, tree)
            point_backend.hits[_ON_OPEN] = _hit(delete)
            if read:
                _get_state()

        out = _judged(monkeypatch, becomes_delete)
        assert out.startswith(ERROR_PREFIX) and point_backend.requests == [], out
        if posts:
            assert card_control.OTHER_CONTROL.format(app=FAKE_FILES_APP.name) in out

    def test_a_window_that_moved_is_not_clicked(
        self, point_backend: _PointBackend, monkeypatch: pytest.MonkeyPatch, posts: bool
    ) -> None:
        point_backend.posts_points = posts
        point_backend.binds_points_to_snapshot = True
        _get_state()

        def moves() -> None:
            point_backend.live = (_OX + 5, _OY, *FAKE_WINDOW_BOUNDS[2:])
            index = cu_index.get_shared_index()
            ((session, window),) = index.keys
            snap = index.held(window, session_key=session)
            index.put(replace(snap, window_bounds=point_backend.live), session_key=session)

        out = _judged(monkeypatch, moves)
        assert out.startswith(ERROR_PREFIX) and point_backend.requests == [], out

    def test_a_control_that_the_reply_had_no_room_for_is_known(
        self, point_backend: _PointBackend, monkeypatch: pytest.MonkeyPatch, posts: bool
    ) -> None:
        point_backend.posts_points = posts
        _get_state()
        index = cu_index.get_shared_index()
        ((session, window),) = index.keys
        snap = index.held(window, session_key=session)
        index.put(
            replace(snap, elements=snap.elements[:_I_OPEN], walked=snap.elements),
            session_key=session,
        )
        out = _judged(monkeypatch)
        assert out.startswith(ERROR_PREFIX) is not posts, out
        assert [req.method for req in point_backend.requests] == [CLICK_METHOD_APP_POST] * posts


_THE_CUT = {"max_tree_depth": 1}
_DRAG = {
    "from_x": _ON_OPEN[0],
    "from_y": _ON_OPEN[1],
    "to_x": _ON_OPEN[0] + 2,
    "to_y": _ON_OPEN[1],
}


@pytest.mark.parametrize(
    ("tool", "how"),
    [
        pytest.param(TOOL_CLICK, {}, id="click"),
        pytest.param(TOOL_CLICK, {"click_count": 2}, id="double click"),
        pytest.param(TOOL_CLICK, {"click_method": CLICK_METHOD_APP_POST}, id="named method"),
        pytest.param(TOOL_DRAG, _DRAG, id="drag"),
    ],
)
class TestWhatIsThereByTheTimeOfThePress:
    """A press that asked nobody is held back by what is known to commit, and by nothing else."""

    @pytest.fixture(autouse=True)
    def _a_mac(self, point_backend: _PointBackend, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
        point_backend.posts_points = True
        _floor_monkeypatch.setattr(
            commit_rule, "platform_id_for_current_os", lambda: PLATFORM_MACOS
        )

    @pytest.mark.parametrize("budget", [{}, _THE_CUT], ids=["whole", "cut off"])
    @pytest.mark.parametrize(
        ("title", "sent"), [("Send", False), ("Preview", True), ("", True), ("OK", True)]
    )
    def test_a_control_that_was_not_read_is_judged_by_its_own_name(
        self,
        point_backend: _PointBackend,
        monkeypatch: pytest.MonkeyPatch,
        tool: str,
        how: "dict[str, Any]",
        budget: "dict[str, int]",
        title: str,
        sent: bool,
    ) -> None:
        _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, **budget)

        def appears() -> None:
            point_backend.hits[_ON_OPEN] = _hit(_OPEN, title=title)

        self._goes(point_backend, _judged(monkeypatch, appears, tool, **how), tool, sent)

    @pytest.mark.parametrize("budget", [{}, _THE_CUT], ids=["whole", "cut off"])
    def test_a_place_that_nothing_is_known_of_gets_it(
        self,
        point_backend: _PointBackend,
        monkeypatch: pytest.MonkeyPatch,
        tool: str,
        how: "dict[str, Any]",
        budget: "dict[str, int]",
    ) -> None:
        _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, **budget)
        point_backend.hits[_ON_OPEN] = "It did not answer."
        self._goes(point_backend, _judged(monkeypatch, tool=tool, **how), tool, True)

    def test_it_can_be_asked_again_right_before_each_press(
        self,
        point_backend: _PointBackend,
        monkeypatch: pytest.MonkeyPatch,
        tool: str,
        how: "dict[str, Any]",
    ) -> None:
        """A driver waits itself, and the first of two clicks can bring another control there."""
        _get_state()
        point_backend.hits[_ON_OPEN] = "It did not answer."
        said: "list[str | None]" = []
        verb = "click" if tool == TOOL_CLICK else "drag"
        send = getattr(point_backend, verb)

        def sends(*args: Any, **more: Any) -> DriverResult:
            press = served_call.current().press
            said.append(press())
            point_backend.hits[_ON_OPEN] = _hit(_OPEN, title="Submit")
            said.append(press())
            return send(*args, **more)

        monkeypatch.setattr(point_backend, verb, sends)
        out = _judged(monkeypatch, tool=tool, **how)
        assert not out.startswith(ERROR_PREFIX), out
        assert said == [None, card_control.OTHER_CONTROL.format(app=FAKE_FILES_APP.name)]
        assert served_call.current().press is None, "only for that call"

    @pytest.mark.parametrize("budget", [{}, _THE_CUT], ids=["whole", "cut off"])
    def test_no_answer_after_something_else_was_found_holds_nothing_back(
        self,
        point_backend: _PointBackend,
        monkeypatch: pytest.MonkeyPatch,
        tool: str,
        how: "dict[str, Any]",
        budget: "dict[str, int]",
    ) -> None:
        """The first of two clicks can draw the window anew, as one that opens something does."""
        _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, **budget)
        point_backend.hits[_ON_OPEN] = _hit(_OPEN, title="Next")
        said: "list[str | None]" = []
        verb = "click" if tool == TOOL_CLICK else "drag"
        send = getattr(point_backend, verb)

        def sends(*args: Any, **more: Any) -> DriverResult:
            press = served_call.current().press
            said.append(press())
            point_backend.hits[_ON_OPEN] = "It did not answer."
            said.append(press())
            return send(*args, **more)

        monkeypatch.setattr(point_backend, verb, sends)
        out = _judged(monkeypatch, tool=tool, **how)
        assert not out.startswith(ERROR_PREFIX), out
        assert said == [None, None]

    @staticmethod
    def _goes(backend: _PointBackend, out: str, tool: str, sent: bool) -> None:
        said = card_control.OTHER_CONTROL.format(app=FAKE_FILES_APP.name) in out
        verb = "click" if tool == TOOL_CLICK else "drag"
        done = [name for name, _ in backend.calls if name in {"click", "drag"}]
        assert (done, said) == ([verb] * sent, not sent), out


def test_a_control_that_was_read_around_another_is_judged_itself_when_it_is_on_top(
    point_backend: _PointBackend,
) -> None:
    """What is drawn in it was judged, and is gone by the time of the press."""
    picture = replace(_OPEN, role="AXStaticText", title="Arrow", actions=())
    send = replace(_OPEN, title="Send", children=(picture,))
    point_backend.stage_tree(FAKE_FILES_APP.key, replace(_TREE, children=(send,)))
    _get_state()
    index = cu_index.get_shared_index()
    ((session, window),) = index.keys
    snap = index.held(window, session_key=session)
    point_backend.hits[_ON_OPEN] = _hit(send)
    service = cu_service.get_shared_service()
    assert not commit_rule.may_go_to(service, FAKE_FILES_APP, _ON_OPEN, snap)


@pytest.mark.parametrize("posts", [False, True], ids=["presses only", "posts"])
def test_a_control_found_around_what_was_judged_is_judged_before_it_is_pressed(
    point_backend: _PointBackend, monkeypatch: pytest.MonkeyPatch, posts: bool
) -> None:
    """A button inside it was on top, and is gone by the time of the press."""
    more = replace(_OPEN, title="More")
    send = replace(_ROW, role="AXButton", title="Send", children=(more,))
    point_backend.posts_points = posts
    point_backend.stage_tree(FAKE_FILES_APP.key, replace(_TREE, children=(send,)))
    point_backend.hits[_ON_OPEN] = _hit(more)
    _get_state()

    def goes() -> None:
        point_backend.hits[_ON_OPEN] = _hit(send)

    out = _judged(monkeypatch, goes)
    assert out.startswith(ERROR_PREFIX) and point_backend.requests == [], out
    assert card_control.OTHER_CONTROL.format(app=FAKE_FILES_APP.name) in out


@pytest.mark.parametrize("role", ["AXImage", "AXStaticText", "AXGroup"])
@pytest.mark.parametrize("budget", [{}, _THE_CUT], ids=["whole", "cut off"])
@pytest.mark.parametrize(("label", "sent"), [("Delete", False), ("Preview", True), ("", True)])
def test_a_part_of_a_page_that_takes_a_press_is_judged_by_its_text(
    point_backend: _PointBackend,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    budget: "dict[str, int]",
    label: str,
    sent: bool,
) -> None:
    """Its own role says that its name is content."""
    point_backend.posts_points = True
    _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, **budget)
    point_backend.hits[_ON_OPEN] = _hit(_OPEN, role=role, title="", texts=(label,) if label else ())
    out = _judged(monkeypatch)
    assert len(point_backend.requests) == sent, out


@pytest.mark.parametrize("budget", [{}, _THE_CUT], ids=["whole", "cut off"])
@pytest.mark.parametrize("label", ["Delete", "Preview", ""])
def test_a_part_that_was_read_is_judged_by_the_text_it_has_now(
    point_backend: _PointBackend,
    monkeypatch: pytest.MonkeyPatch,
    budget: "dict[str, int]",
    label: str,
) -> None:
    """Its role, its name and its frame are as they were read."""
    part = replace(_ROW, role="AXGroup", title="", children=())
    point_backend.posts_points = True
    point_backend.stage_tree(
        FAKE_FILES_APP.key, replace(_TREE, children=(part, replace(_ROW, role="AXGroup")))
    )
    _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, **budget)
    point_backend.hits[_ON_OPEN] = _hit(part, texts=(label,) if label else ())
    out = _judged(monkeypatch)
    assert len(point_backend.requests) == (label != "Delete"), out


@pytest.mark.parametrize("name", ["Preview", "\u27a4", "1", ""])
@pytest.mark.parametrize(
    ("beside", "asks"),
    [
        ("Delete", True),
        ("Delete all messages of this chat", True),
        ("See how it looks before you send it.", True),
        ("How to delete your account", True),
        ("See what is new in this version", False),
        ("", False),
    ],
)
def test_each_text_of_a_button_there_counts_for_itself(
    point_backend: _PointBackend, name: str, beside: str, asks: bool
) -> None:
    """An act anywhere in one is enough, whether the button shows its name as its title or value."""
    for title in (name, ""):
        texts = tuple(text for text in (beside, name) if text)
        point_backend.hits[_ON_OPEN] = _hit(_OPEN, title=title, texts=texts)
        _get_state()
        call = {"app": FAKE_FILES_APP.name, "x": _ON_OPEN[0], "y": _ON_OPEN[1]}
        assert commit_rule.commits(_SESSION, TOOL_CLICK, call) is asks, title


@pytest.mark.parametrize(
    "saved",
    [
        {"enabled": False},
        {"enabled": True, "extra_denied_apps": [FAKE_FILES_APP.name]},
        {"enabled": True, "allowed_apps": ["Another app"]},
    ],
    ids=["switched off", "app blocked", "app not listed"],
)
def test_a_window_that_may_not_be_read_is_not_looked_at_for_a_card(
    point_backend: _PointBackend, keystone: Path, saved: "dict[str, Any]"
) -> None:
    """The last reading alone tells then, and the call is refused when it comes."""
    delete = replace(_RENAME, title="Delete")
    point_backend.stage_tree(FAKE_FILES_APP.key, replace(_TREE, children=(_ROW, delete)))
    point_backend.hits[_ON_OPEN] = _hit(_OPEN, title="Delete")
    _get_state()

    drag = {"app": FAKE_FILES_APP.name, **_DRAG}

    def asks(at: "tuple[float, float]") -> bool:
        call = {"app": FAKE_FILES_APP.name, "x": at[0], "y": at[1]}
        return commit_rule.commits(_SESSION, TOOL_CLICK, call)

    assert asks(_ON_OPEN) and commit_rule.commits(_SESSION, TOOL_DRAG, drag) and point_backend.asked
    point_backend.asked.clear()
    keystone.write_text(json.dumps(saved), encoding="utf-8")
    assert not asks(_ON_OPEN) and asks(_ON_SYSTEM_OVER_RENAME)
    assert not commit_rule.commits(_SESSION, TOOL_DRAG, drag)
    assert _click_at(_ON_OPEN).startswith(ERROR_PREFIX)
    assert not point_backend.asked and not point_backend.requests


@pytest.mark.parametrize("role", ["AXGroup", "AXCell"])
@pytest.mark.parametrize("presses", ["", "no name", "title", "description"])
@pytest.mark.parametrize(
    "says",
    [
        "How to delete your account",
        "Anna Lee 2h I will send you the slides after the meeting",
        "Your order has shipped and will arrive Monday",
    ],
)
def test_a_sentence_that_speaks_of_an_act_asks_nobody_by_number_or_at_its_point(
    point_backend: _PointBackend, role: str, presses: str, says: str
) -> None:
    """In a text of a page, and in a row that takes a press, also where it is the row's own name."""
    text = replace(_OPEN, role="AXStaticText", title="", value=says, actions=())
    row = replace(_ROW, role=role, title="", actions=(), children=(text,))
    if presses:
        row = replace(row, actions=_ROW.actions, title=says if presses == "title" else "")
    if presses == "description":
        row = replace(row, value=says, described=True)
    page = replace(_ROW, role="AXWebArea", title="", actions=(), children=(_RENAME, row))
    point_backend.stage_tree(FAKE_FILES_APP.key, replace(_TREE, children=(page,)))
    point_backend.hits[_ON_OPEN] = _hit(row if presses else text, texts=(says,))
    _get_state()
    places = [{"element_index": 3}, {"element_index": 4}, {"x": _ON_OPEN[0], "y": _ON_OPEN[1]}]
    for how in places:
        call = {"app": FAKE_FILES_APP.name, **how}
        assert not commit_rule.commits(_SESSION, TOOL_CLICK, call), how


@pytest.mark.parametrize("title", ["", "Draft"])
def test_a_part_whose_text_changed_gets_no_second_press(
    point_backend: _PointBackend, monkeypatch: pytest.MonkeyPatch, title: str
) -> None:
    """Its role, its name and its frame are as they were read."""
    text = replace(_OPEN, role="AXStaticText", title="Preview", actions=())
    part = replace(_ROW, role="AXGroup", title=title, children=(text,))
    point_backend.posts_points = True
    point_backend.stage_tree(FAKE_FILES_APP.key, replace(_TREE, children=(part,)))
    _get_state()
    point_backend.hits[_ON_OPEN] = _hit(part, texts=("Preview",))
    said: "list[str | None]" = []
    send = point_backend.click

    def sends(*args: Any, **more: Any) -> DriverResult:
        for now in ("Preview", "Send"):
            point_backend.hits[_ON_OPEN] = _hit(part, texts=(now,))
            said.append(served_call.current().press())
        return send(*args, **more)

    monkeypatch.setattr(point_backend, "click", sends)
    out = _judged(monkeypatch, click_count=2)
    assert said == [None, card_control.OTHER_CONTROL.format(app=FAKE_FILES_APP.name)], out


@pytest.mark.parametrize(
    ("tool", "args"),
    [(TOOL_CLICK, {"x": _ON_OPEN[0], "y": _ON_OPEN[1]}), (TOOL_DRAG, _DRAG)],
    ids=["click", "drag"],
)
@pytest.mark.parametrize("budget", [{}, _THE_CUT], ids=["whole", "cut off"])
@pytest.mark.parametrize(
    ("there", "shows"),
    [
        ("It did not answer.", False),
        (_hit(_OPEN, title="Send"), True),
        (_hit(_OPEN, title="Preview"), False),
        (_hit(_OPEN, title=""), False),
        (_hit(_OPEN, title="OK"), False),
    ],
    ids=["no answer", "Send", "Preview", "no name", "OK"],
)
def test_what_the_last_look_would_stop_shows_a_card_from_the_start(
    point_backend: _PointBackend,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    args: "dict[str, Any]",
    budget: "dict[str, int]",
    there: "PointHit | str",
    shows: bool,
) -> None:
    """Refused, the agent would read the same again and be refused again."""
    point_backend.posts_points = True
    _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, **budget)
    point_backend.hits[_ON_OPEN] = there
    call = {"app": FAKE_FILES_APP.name, **args}
    asks = commit_rule.commits(_SESSION, tool, call)
    assert asks is shows
    # What shows none is sent, and what the person said yes to is not looked at again.
    allowed = None if asks else commit_rule.judged(_SESSION, tool, call)
    out = cu_tools.dispatch_tool(tool, call, session_key=_SESSION, allowed=allowed)
    assert not out.startswith(ERROR_PREFIX), out


_TRASH = _hit(_SYSTEM, role="AXRow", title="Trash")
_TRASH_LINK = replace(_TRASH, role="AXLink", title="", texts=("Trash",))
_UNNAMED = replace(_TRASH, title="")
_COUNTED = replace(_TRASH, title="3 items", texts=("3 items", "Trash"))
#: What the file and the place are in, and another thing that has come over both of them.
_PAGE = FakeNode(role="ListItem", title="Mail", frame=(0.0, 90.0, 500.0, 200.0))
_OVER = replace(_TRASH, title="Notes", frame=_PAGE.frame)
_BOTH = (_ON_ROW_ONLY, _ON_SYSTEM)
#: A file in a place that was empty when the window was read.
_CAME = replace(_TRASH, title="Notes.txt", frame=(700.0, 480.0, 150.0, 40.0))


def _stage_files(backend: _PointBackend, place: str, *inside: FakeNode) -> None:
    """Read a window with a file, *inside* it what is given, beside a *place* ("name: label"),
    whose name can have a description ("name, description")."""
    name, _, label = place.partition(": ")
    title, _, says = name.partition(", ")
    text = FakeNode(role="AXStaticText", value=label, frame=_SYSTEM.frame)
    row = replace(_SYSTEM, role="AXRow", title=title, value=says)
    there = replace(row, children=(text,) if label else ())
    file = replace(_ROW, role="AXRow", children=inside or _ROW.children)
    page = replace(_PAGE, children=(file, there))
    backend.stage_tree(FAKE_FILES_APP.key, replace(_TREE, children=(page,)))
    _get_state()


@pytest.mark.parametrize(
    ("read", "start", "now", "asks"),
    [
        ("System", _ON_ROW_ONLY, {_ON_SYSTEM: _TRASH}, True),
        ("System", _ON_ROW_ONLY, {_ON_SYSTEM: _TRASH_LINK}, True),
        ("System", _ON_ROW_ONLY, {_ON_SYSTEM: replace(_TRASH, title="Archive")}, False),
        ("System", _ON_ROW_ONLY, {_ON_SYSTEM: replace(_TRASH, role="AXButton")}, False),
        ("Trash", _ON_ROW_ONLY, {_ON_SYSTEM: replace(_TRASH, role="AXButton", title="New")}, False),
        ("Trash", _ON_ROW_ONLY, dict.fromkeys(_BOTH, _OVER), False),
        ("Trash", _ON_ROW_ONLY, dict.fromkeys(_BOTH, _hit(_PAGE)), True),
        ("Trash", _ON_ROW_ONLY, {_ON_ROW_ONLY: replace(_OVER, role="TabItem")}, True),
        ("Trash", _ON_ROW_ONLY, {_ON_SYSTEM: replace(_OVER, frame=(0.0, 0.0, 9.0, 9.0))}, True),
        ("System", _ON_NOTHING, {_ON_NOTHING: _CAME, _ON_SYSTEM: _TRASH}, True),
        ("Trash", _ON_NOTHING, {_ON_NOTHING: _CAME}, True),
        ("Trash", _ON_NOTHING, {_ON_NOTHING: replace(_CAME, role="AXButton")}, False),
        ("Trash", _ON_NOTHING, {_ON_SYSTEM: _TRASH}, False),
        ("Trash", _ON_ROW_ONLY, {_ON_SYSTEM: replace(_TRASH, title="Archive")}, False),
        ("Trash", _ON_ROW_ONLY, {_ON_ROW_ONLY: _hit(_ROW, role="AXButton", title="New")}, False),
        ("3 items: Trash", _ON_ROW_ONLY, {_ON_SYSTEM: replace(_TRASH, title="3 items")}, True),
        ("3 items: Trash", _ON_ROW_ONLY, {_ON_SYSTEM: replace(_TRASH, title="Archive")}, False),
        (": Archive", _ON_ROW_ONLY, {_ON_SYSTEM: replace(_UNNAMED, texts=("Trash",))}, True),
        (": Trash", _ON_ROW_ONLY, {_ON_SYSTEM: replace(_UNNAMED, texts=("Archive",))}, False),
        (": Trash", _ON_ROW_ONLY, {_ON_SYSTEM: _UNNAMED}, True),
        ("3 items, Trash", _ON_ROW_ONLY, {_ON_SYSTEM: _COUNTED}, True),
        (": Archive", _ON_ROW_ONLY, {_ON_SYSTEM: replace(_TRASH_LINK, role="AXGroup")}, True),
        (": Archive", _ON_ROW_ONLY, {_ON_SYSTEM: replace(_TRASH_LINK, role="AXButton")}, False),
    ],
    ids=[
        "the Trash",
        "a link to it",
        "another entry",
        "a button",
        "a button over the Trash",
        "one thing over both ends",
        "what both ends are in",
        "a page with another name",
        "an entry that is shown elsewhere",
        "a file that came and the Trash",
        "a file that came",
        "a button that came",
        "nothing at the start",
        "another entry in the place of the Trash",
        "a button in the place of the file",
        "the Trash by a text in it",
        "another entry in the place of that one",
        "the same entry with the Trash in it now",
        "the same entry with another text in it now",
        "the same entry and no text told",
        "the Trash by its description",
        "a part of the entry that came with the Trash in it",
        "a button that came with the Trash in it",
    ],
)
def test_a_drag_goes_by_what_is_at_both_of_its_ends_now(
    point_backend: _PointBackend,
    monkeypatch: pytest.MonkeyPatch,
    read: str,
    start: "tuple[float, float]",
    now: "dict[tuple[float, float], PointHit]",
    asks: bool,
) -> None:
    """The list can have moved since it was read."""
    point_backend.posts_points = True
    _stage_files(point_backend, read)
    drag = dict(zip(("from_x", "from_y", "to_x", "to_y"), (*start, *_ON_SYSTEM)))

    def moves() -> None:
        point_backend.hits.update(now)

    out = _judged(monkeypatch, moves, TOOL_DRAG, **drag)
    TestWhatIsThereByTheTimeOfThePress._goes(point_backend, out, TOOL_DRAG, not asks)
    call = {"app": FAKE_FILES_APP.name, **drag}
    assert commit_rule.commits(_SESSION, TOOL_DRAG, call) is asks


@pytest.mark.parametrize("read", [True, False], ids=["it was", "it was not"])
@pytest.mark.parametrize(
    "now",
    ["It did not answer.", {}, {"writes": True}, {"writes": False}],
    ids=["no answer", "not told", "it is", "it is not"],
)
def test_whether_a_name_is_being_written_is_looked_at_again_before_it_is_dragged(
    point_backend: _PointBackend, read: bool, now: "dict[str, bool] | str"
) -> None:
    """A person can have begun or ended it since. Where nothing tells, the reading does."""
    name = FakeNode(role="AXTextField", value="Notes.txt", focused=read, frame=_ROW.frame)
    _stage_files(point_backend, "Trash", name)
    told = {} if isinstance(now, str) else now
    hit = now if isinstance(now, str) else _hit(_ROW, role="AXRow", **now)
    point_backend.hits[_ON_ROW_ONLY] = hit
    ends = zip(("from_x", "from_y", "to_x", "to_y"), (*_ON_ROW_ONLY, *_ON_SYSTEM))
    call = {"app": FAKE_FILES_APP.name, **dict(ends)}
    assert commit_rule.commits(_SESSION, TOOL_DRAG, call) is not told.get("writes", read)


#: A button named by its description alone, as an icon is, and a part of a page named by a text in it.
_ICON = replace(_OPEN, title="", value="Record")
_PART = replace(_ROW, role="AXGroup", title="", children=())


def _part(text: str) -> FakeNode:
    return replace(_PART, children=(replace(_OPEN, role="AXStaticText", title=text, actions=()),))


def _dialog(title: str, *inside: FakeNode) -> FakeNode:
    return FakeNode(
        role="AXGroup",
        subrole="AXApplicationDialog",
        title=title,
        frame=_ROW.frame,
        children=inside,
    )


@pytest.mark.parametrize(
    ("read", "found", "now", "goes"),
    [
        pytest.param(_ICON, _hit(_ICON, texts=("Record",)), "Send", False, id="an icon"),
        pytest.param(
            _dialog("Delete project", _part("Next")),
            _hit(_PART, texts=("Next",)),
            "Yes",
            False,
            id="a yes to a deletion",
        ),
        pytest.param(
            _dialog("Update finished", _part("Next")),
            _hit(_PART, texts=("Next",)),
            "Yes",
            True,
            id="a yes to nothing known",
        ),
        pytest.param(_part("Next"), _hit(_PART, texts=("Next",)), "", True, id="nothing any more"),
    ],
)
def test_what_is_written_there_by_the_second_click_is_what_counts(
    point_backend: _PointBackend,
    monkeypatch: pytest.MonkeyPatch,
    read: FakeNode,
    found: PointHit,
    now: str,
    goes: bool,
) -> None:
    """The role, the title and the frame are as they were read, and so is what is around it."""
    point_backend.posts_points = True
    point_backend.stage_tree(FAKE_FILES_APP.key, replace(_TREE, children=(read,)))
    _get_state()
    point_backend.hits[_ON_OPEN] = found
    said: "list[str | None]" = []
    send = point_backend.click

    def sends(*args: Any, **more: Any) -> DriverResult:
        said.append(served_call.current().press())
        point_backend.hits[_ON_OPEN] = replace(found, texts=(now,) if now else ())
        said.append(served_call.current().press())
        return send(*args, **more)

    monkeypatch.setattr(point_backend, "click", sends)
    out = _judged(monkeypatch, click_count=2)
    other = card_control.OTHER_CONTROL.format(app=FAKE_FILES_APP.name)
    assert said == [None, None if goes else other], out


@pytest.mark.parametrize("told", [True, False])
@pytest.mark.parametrize(("title", "asks"), [("Delete project", True), ("Update finished", False)])
@pytest.mark.parametrize(("role", "name"), [("AXButton", "OK"), ("AXLink", "Yes")])
def test_a_button_that_only_says_yes_goes_by_what_the_reading_tells(
    point_backend: _PointBackend, role: str, name: str, title: str, asks: bool, told: bool
) -> None:
    yes = replace(_OPEN, role=role, title=name)
    point_backend.point_click_roles = point_hit_macos.POINT_CLICK_ROLES
    point_backend.stage_tree(FAKE_FILES_APP.key, replace(_TREE, children=(_dialog(title, yes),)))
    point_backend.hits[_ON_OPEN] = _hit(yes) if told else "It did not answer."
    _get_state()
    for how in ({"x": _ON_OPEN[0], "y": _ON_OPEN[1]}, {"element_index": 2}):
        call = {"app": FAKE_FILES_APP.name, **how}
        assert commit_rule.commits(_SESSION, TOOL_CLICK, call) is asks, how


@pytest.mark.parametrize("budget", [{}, _THE_CUT], ids=["whole", "cut off"])
@pytest.mark.parametrize("count", [1, 2])
def test_no_click_that_asks_nobody_is_stopped_by_what_it_was_judged_on(
    point_backend: _PointBackend,
    monkeypatch: pytest.MonkeyPatch,
    budget: "dict[str, int]",
    count: int,
) -> None:
    """Else the agent would read the same again, and be stopped again."""
    point_backend.posts_points = True
    # The staged window never changes after a press, so the wait for a change only walks
    # the same tree again until its time is up, once for every click sent.
    monkeypatch.setattr(what_changed, "WAIT_SECS", 0)
    names = ("", "Next", "OK", "Preview", "Send", "Yes")
    readings = [(replace(_OPEN, title=one), _hit(_OPEN, title=one)) for one in names]
    readings += [(replace(_OPEN, title="", value=one), _hit(_ICON)) for one in names]
    readings += [(_part(one), _hit(_PART)) for one in names]
    for title in ("Delete project", "Update finished"):
        readings += [(_dialog(title, _part(one)), _hit(_PART)) for one in names]
    asked = sent = 0
    for read, found in readings:
        point_backend.stage_tree(FAKE_FILES_APP.key, replace(_TREE, children=(read,)))
        lives: "list[PointHit | str]" = ["It did not answer."]
        lives += [replace(found, texts=(one,) if one else ()) for one in names]
        for there in lives:
            _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, **budget)
            point_backend.hits[_ON_OPEN] = there
            call = {"app": FAKE_FILES_APP.name, "x": _ON_OPEN[0], "y": _ON_OPEN[1]}
            call["click_count"] = count
            if commit_rule.commits(_SESSION, TOOL_CLICK, call):
                asked += 1
                continue
            allowed = commit_rule.judged(_SESSION, TOOL_CLICK, call)
            out = cu_tools.dispatch_tool(TOOL_CLICK, call, session_key=_SESSION, allowed=allowed)
            assert not out.startswith(ERROR_PREFIX), (read, there, out)
            sent += 1
    assert asked and sent and asked + sent == len(readings) * 7 == 210


def test_a_stop_during_the_last_look_holds_the_press_back(point_backend: _PointBackend) -> None:
    _get_state()
    index = cu_index.get_shared_index()
    ((session, window),) = index.keys
    snap = index.held(window, session_key=session)
    stopped: "list[str]" = []
    call = served_call.ServedCall(refusal=lambda: stopped[0] if stopped else None)
    req = ClickRequest(method=CLICK_METHOD_APP_POST, point=_ON_OPEN)
    service = cu_service.get_shared_service()
    with (
        served_call.serving(call),
        service._aimed(FAKE_FILES_APP, req, "click", session_key=_SESSION, snap=snap),
    ):
        press = served_call.current().press
        assert press() is None
        stopped.append("The person pressed Stop.")
        assert press() == "The person pressed Stop."


@pytest.mark.parametrize("asked_nobody", [True, False])
def test_only_a_call_that_asked_nobody_is_asked_about_before_each_press(
    point_backend: _PointBackend, monkeypatch: pytest.MonkeyPatch, asked_nobody: bool
) -> None:
    """One that a card, a grant or another mode let through goes as on a system with no rule."""
    point_backend.posts_points = True
    _get_state()
    point_backend.hits[_ON_OPEN] = "It did not answer."
    asks: "list[bool]" = []
    send = point_backend.click

    def sends(*args: Any, **more: Any) -> DriverResult:
        asks.append(served_call.current().press is not None)
        return send(*args, **more)

    monkeypatch.setattr(point_backend, "click", sends)
    call = {"app": FAKE_FILES_APP.name, "x": _ON_OPEN[0], "y": _ON_OPEN[1], "click_count": 2}
    allowed = commit_rule.judged(_SESSION, TOOL_CLICK, call) if asked_nobody else None
    out = cu_tools.dispatch_tool(TOOL_CLICK, call, session_key=_SESSION, allowed=allowed)
    assert not out.startswith(ERROR_PREFIX), out
    assert asks == [asked_nobody]


@pytest.mark.parametrize(
    "at",
    [{"element_index": _I_OPEN}, {"x": _ON_OPEN[0], "y": _ON_OPEN[1]}],
    ids=["by number", "by point"],
)
@pytest.mark.parametrize("asked_nobody", [True, False])
def test_a_control_that_was_judged_alone_is_pressed_alone(
    point_backend: _PointBackend, at: "dict[str, Any]", asked_nobody: bool
) -> None:
    """After a card, or where nobody judges, what is around it can take the press for it."""
    _get_state()
    call = {"app": FAKE_FILES_APP.name, **at}
    allowed = commit_rule.judged(_SESSION, TOOL_CLICK, call) if asked_nobody else None
    out = cu_tools.dispatch_tool(TOOL_CLICK, call, session_key=_SESSION, allowed=allowed)
    assert not out.startswith(ERROR_PREFIX), out
    (req,) = point_backend.requests
    assert req.for_it_alone is asked_nobody


class TestTheSecondStepOfAuto:
    """Where nothing is to press, a backend that posts points goes on to ``sky_click``."""

    @pytest.fixture(autouse=True)
    def _nothing_there(self, point_backend: _PointBackend) -> None:
        point_backend.posts_points = True
        point_backend.over = ()

    @staticmethod
    def _sent(backend: _PointBackend, **click: Any) -> str:
        """The method the one click at :data:`_ON_NOTHING` was sent with."""
        _get_state()
        out = _click_at(_ON_NOTHING, **click)
        assert not out.startswith(ERROR_PREFIX), out
        (req,) = backend.requests
        assert req.point == _ON_NOTHING and not req.moves_pointer and not req.another_there
        return req.method

    def test_it_is_sky_click_at_the_same_point(self, point_backend: _PointBackend) -> None:
        assert self._sent(point_backend) == CLICK_METHOD_SKY_CLICK

    def test_another_apps_window_over_the_point_does_not_matter(
        self, point_backend: _PointBackend
    ) -> None:
        point_backend.over = (AppRef(name="Notes", pid=9, window_title="Plan"),)
        assert self._sent(point_backend) == CLICK_METHOD_SKY_CLICK

    def test_nor_does_one_that_is_blocked_for_another_reason_than_being_ours(
        self, point_backend: _PointBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        vault = DeniedApp(category="vault", reason="", name_substrings=("vault",))
        monkeypatch.setattr(policy, "_DENIED_BUNDLE_PREFIXES", (vault,))
        point_backend.over = (AppRef(name="Vault", pid=9),)
        assert self._sent(point_backend) == CLICK_METHOD_SKY_CLICK

    @pytest.mark.parametrize(
        "over",
        [
            pytest.param(None, id="no sky_click here"),
            pytest.param((AppRef(name="Kiro Crew", pid=9),), id="our app"),
            pytest.param(
                (
                    AppRef(name="Notes", pid=8, window_title="Plan"),
                    AppRef(name="Google Chrome", pid=9, window_title="(3) Kiro Crew"),
                ),
                id="our dashboard in a browser",
            ),
        ],
    )
    def test_it_stays_a_posted_event(
        self, point_backend: _PointBackend, over: "tuple[AppRef, ...] | None"
    ) -> None:
        point_backend.over = over
        assert self._sent(point_backend) == CLICK_METHOD_APP_POST

    @pytest.mark.parametrize(
        "click",
        [{"click_count": 2}, {"mouse_button": "right"}, {"click_method": CLICK_METHOD_APP_POST}],
        ids=["double", "right", "named"],
    )
    def test_only_a_single_left_auto_click_goes_on(
        self, point_backend: _PointBackend, click: "dict[str, Any]"
    ) -> None:
        assert self._sent(point_backend, **click) == CLICK_METHOD_APP_POST

    @staticmethod
    def _goes_on(backend: _PointBackend, field: "ElementRec | None", **state: Any) -> bool:
        """Whether a click at :data:`_ON_NOTHING` goes on when the last state has *field*.

        By hand: the shipped fake gives a password field no frame, and macOS does."""
        snap = Snapshot(
            app=FAKE_FILES_APP,
            elements=() if field is None else (field,),
            window_bounds=FAKE_WINDOW_BOUNDS,
        )
        stub: Any = _StubService(replace(snap, **state), "nothing there")
        stub.backend = backend
        req = ClickRequest(
            method=CLICK_METHOD_APP_POST, point=_ON_NOTHING, requested_method=CLICK_METHOD_AUTO
        )
        ask = partial(point_click.resolve, stub, FAKE_FILES_APP, req, session_key=_SESSION)
        assert ask() is None, "a card only names the control"
        picked = ask(ours=lambda _: False)
        assert picked in (None, (None, replace(req, method=CLICK_METHOD_SKY_CLICK)))
        return picked is not None

    @pytest.mark.parametrize("shown", [True, False], ids=["shown", "left out"])
    @pytest.mark.parametrize("secure", [True, False])
    def test_a_password_field_of_the_last_state_there_keeps_it_posted(
        self, point_backend: _PointBackend, secure: bool, shown: bool
    ) -> None:
        x, y = _ON_NOTHING[0] - _OX, _ON_NOTHING[1] - _OY
        field = _rec(0, (x - 5.0, y - 5.0, 40.0, 20.0), role="AXTextField", secure=secure)
        left_out = {} if shown else {"elements": (), "walked": (field,)}
        assert self._goes_on(point_backend, field, **left_out) is not secure

    @pytest.mark.parametrize(
        ("frame", "state", "goes_on"),
        [
            pytest.param(_FRAME, {}, True, id="elsewhere"),
            pytest.param(_FRAME, {"truncated": True}, False, id="elsewhere in a cut walk"),
            pytest.param(_FRAME, {"depth_truncated": True}, False, id="elsewhere, cut by depth"),
            pytest.param(None, {}, False, id="no frame"),
            pytest.param(None, {"elements": ()}, False, id="seen and not kept"),
            pytest.param(None, {"elements": (), "truncated": True}, False, id="past the end"),
            pytest.param(
                None, {"elements": (), "truncated": True, "has_secure": False}, True, id="none seen"
            ),
        ],
    )
    def test_one_whose_place_the_last_state_does_not_know_counts_as_there(
        self, point_backend: _PointBackend, frame: Any, state: "dict[str, Any]", goes_on: bool
    ) -> None:
        """A walk that was cut goes on to look for one, and keeps no record of it."""
        field = _rec(0, frame, role="AXTextField", secure=True)
        state = {"has_secure": True, **state}
        assert self._goes_on(point_backend, field, **state) is goes_on

    @pytest.mark.parametrize(
        ("point", "answer"),
        [
            pytest.param(_ON_NOTHING, "the app did not answer", id="not known"),
            pytest.param(_ON_OPEN, _hit(_OPEN, title="Remove"), id="another control"),
            pytest.param(_ON_TWIN, _hit(_TWIN), id="two alike"),
        ],
    )
    def test_no_other_miss_goes_on(
        self,
        point_backend: _PointBackend,
        point: "tuple[float, float]",
        answer: "PointHit | str",
    ) -> None:
        point_backend.hits[point] = answer
        _get_state()
        _click_at(point)
        (req,) = point_backend.requests
        assert req.method == CLICK_METHOD_APP_POST

    @pytest.mark.parametrize("live", [None, (_OX + 10.0, _OY, *FAKE_WINDOW_BOUNDS[2:])])
    def test_nor_one_on_a_window_that_moved_or_whose_place_is_not_known(
        self, point_backend: _PointBackend, live: "tuple[float, float, float, float] | None"
    ) -> None:
        _get_state()
        point_backend.live = live
        _click_at(_ON_NOTHING)
        assert CLICK_METHOD_SKY_CLICK not in [req.method for req in point_backend.requests]

    @pytest.mark.parametrize("came", ["nothing", "a control", "our window"])
    def test_what_came_there_while_the_click_waited_stops_it(
        self, point_backend: _PointBackend, monkeypatch: pytest.MonkeyPatch, came: str
    ) -> None:
        send = point_backend.click

        def waits_first(
            app: AppRef, rec: "ElementRec | None", req: ClickRequest, **more: Any
        ) -> DriverResult:
            if came == "a control":
                frame = (_ON_NOTHING[0] - _OX - 5.0, _ON_NOTHING[1] - _OY - 5.0, 40.0, 20.0)
                point_backend.hits[_ON_NOTHING] = _hit(_OPEN, frame=frame)
            elif came == "our window":
                point_backend.over = (AppRef(name="Kiro Crew", pid=9),)
            served_call.check()
            return send(app, rec, req, **more)

        monkeypatch.setattr(point_backend, "click", waits_first)
        _get_state()
        out = _click_at(_ON_NOTHING)
        stopped = _refusal_text(point_click.ERR_POINT_CHANGED, _ON_NOTHING)
        assert (stopped in out) is (came != "nothing"), out
        assert len(point_backend.requests) == (1 if came == "nothing" else 0)

    def test_a_stop_pressed_while_the_app_is_asked_again_stops_it(self) -> None:
        picked = (None, ClickRequest(method=CLICK_METHOD_SKY_CLICK, point=_ON_NOTHING))
        stopped: list[str] = []

        def decide() -> "tuple[None, ClickRequest]":
            stopped.append("Stopped by the person.")
            return picked

        held = point_click.held_to(
            decide, picked, FAKE_FILES_APP, lambda: stopped[-1] if stopped else None
        )
        assert held() == "Stopped by the person."

    @pytest.mark.parametrize("asked", ["a person", "the rule", "nobody"])
    @pytest.mark.parametrize("when", ["during the look", "while it waits", "never"])
    def test_it_is_for_the_reading_that_it_was_decided_in(
        self,
        point_backend: _PointBackend,
        monkeypatch: pytest.MonkeyPatch,
        when: str,
        asked: str,
    ) -> None:
        """Another call of the chat can read the window meanwhile, and then the agent knows another
        one than this click was meant for."""
        send, over = point_backend.click, point_backend.under_sky_click
        left = [when]

        def read_at(now: str) -> None:
            if left == [now]:
                left.clear()
                _get_state()

        def looks(app: AppRef, point: "tuple[float, float]") -> "tuple[AppRef, ...] | None":
            read_at("during the look")
            return over(app, point)

        def waits_first(
            app: AppRef, rec: "ElementRec | None", req: ClickRequest, **more: Any
        ) -> DriverResult:
            read_at("while it waits")
            served_call.check()
            return send(app, rec, req, **more)

        _get_state()
        args = {"app": FAKE_FILES_APP.name, "x": _ON_NOTHING[0], "y": _ON_NOTHING[1]}
        allowed: Any = None
        if asked == "a person":
            allowed = card_control.name_for(_SESSION, FAKE_FILES_APP.name, None)
        elif asked == "the rule":
            allowed = commit_rule.judged(_SESSION, TOOL_CLICK, args)
        monkeypatch.setattr(point_backend, "under_sky_click", looks)
        monkeypatch.setattr(point_backend, "click", waits_first)
        out = cu_tools.dispatch_tool(TOOL_CLICK, args, session_key=_SESSION, allowed=allowed)
        assert ("was read again while this call waited" in out) is (when != "never"), out
        methods = [req.method for req in point_backend.requests]
        assert methods == ([CLICK_METHOD_SKY_CLICK] if when == "never" else [])

    @pytest.mark.parametrize("point", [_ON_OPEN, _ON_NOTHING], ids=["named", "not named"])
    def test_it_is_for_a_card_that_named_no_control(
        self, point_backend: _PointBackend, point: "tuple[float, float]"
    ) -> None:
        _get_state()
        args = {"app": FAKE_FILES_APP.name, "x": point[0], "y": point[1]}
        card = cu_tools.control_at_point(args, session_key=_SESSION)
        named = point == _ON_OPEN
        assert card is not None and (card.at is not None) is named
        point_backend.hits.pop(point, None)
        out = cu_tools.dispatch_tool(TOOL_CLICK, args, session_key=_SESSION, allowed=card)
        methods = [req.method for req in point_backend.requests]
        assert methods == ([] if named else [CLICK_METHOD_SKY_CLICK]), out
        assert ("is not at that point of" in out) is named

    def test_a_backend_that_posts_no_points_refuses_as_before(
        self, point_backend: _PointBackend
    ) -> None:
        point_backend.posts_points = False
        _get_state()
        expected = _refusal_text(point_click.ERR_NO_CONTROL_AT_POINT, _ON_NOTHING)
        assert expected in _click_at(_ON_NOTHING)
        assert point_backend.requests == []


class TestWhichBackendsNameRoles:
    @pytest.mark.parametrize("backend", [LinuxBackend, UnsupportedBackend, FakeComputerUseBackend])
    def test_every_other_backend_has_no_roles(self, backend: type) -> None:
        assert backend.point_click_roles == frozenset()

    def test_the_macos_driver_names_its_roles_and_posts_the_rest(self) -> None:
        assert MacOSBackend.point_click_roles == point_hit_macos.POINT_CLICK_ROLES
        assert MacOSBackend.posts_points and not WindowsBackend.posts_points

    def test_no_backend_has_a_second_step_unless_it_says_so(self) -> None:
        assert UnsupportedBackend("none", "").under_sky_click(FAKE_FILES_APP, _ON_NOTHING) is None

    def test_the_windows_driver_names_its_roles(self) -> None:
        assert WindowsBackend.point_click_roles == POINT_CLICK_ROLES
