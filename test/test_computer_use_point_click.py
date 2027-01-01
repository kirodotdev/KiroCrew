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
* a target ``policy.check_app`` refuses (the blocked list, or an allowed-apps entry
  whose program the backend's ``verify_anchor`` refuses) is refused before the window
  or the point is read, in the text an index click gets.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable, _get_state

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import disabled_target
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import point_click, point_hit_macos
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools as cu_tools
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
    ERR_NO_STATE,
    ERROR_PREFIX,
    SNAPSHOT_TTL_SECS,
    TOOL_CLICK,
    TOOL_GET_STATE,
    AppRef,
    ClickRequest,
    ComputerUseError,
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
_ON_TWIN = _at((710.0, 305.0))
_ON_NOTHING = _at((800.0, 500.0))


def _hit(node: FakeNode, **changes: Any) -> PointHit:
    """What a hit test reports for *node*, with *changes* applied."""
    found = PointHit(role=node.role, title=node.title, frame=node.frame, enabled=node.enabled)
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


class TestWhichBackendsNameRoles:
    @pytest.mark.parametrize("backend", [LinuxBackend, UnsupportedBackend, FakeComputerUseBackend])
    def test_every_other_backend_has_no_roles(self, backend: type) -> None:
        assert backend.point_click_roles == frozenset()

    def test_the_macos_driver_names_its_roles_and_posts_the_rest(self) -> None:
        assert MacOSBackend.point_click_roles == point_hit_macos.POINT_CLICK_ROLES
        assert MacOSBackend.posts_points and not WindowsBackend.posts_points

    def test_the_windows_driver_names_its_roles(self) -> None:
        assert WindowsBackend.point_click_roles == POINT_CLICK_ROLES
