"""A keyboard focus take is recorded in the audit trail, as a pointer move is.

An element-addressed keyboard verb that moved the user's keyboard focus leaves it in
the target app, and nothing gives it back. The model reads that in the result's focus
note; the operator, who is often not reading the transcript, reads it in the SEL. One
flag feeds both: ``DriverResult.took_focus``, carried from ``service._act`` to the
dispatcher on the confirmation text and on the refusal alike, so the two readers can
never disagree. The record has its own ``tool_kind`` (``computer_use_focus``), so
"did the agent ever take my keyboard?" is one filter, as ``computer_use_pointer`` is
for the mouse.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401 -- fixtures by name
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable, _get_state

from kiro_crew.computer_use import effect, gate
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import tools
from kiro_crew.computer_use import types as cu_types
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.service import (
    ActionDetail,
    ActionRefused,
    ComputerUseService,
    reported_focus_take,
)
from kiro_crew.computer_use.types import (
    CLICK_METHOD_GLOBAL,
    ERROR_PREFIX,
    TOOL_CLICK,
    TOOL_PRESS_KEY,
    TOOL_TYPE_TEXT,
    ComputerUseError,
    ElementRec,
)
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeComputerUseBackend

_FOCUS_KIND = "computer_use_focus"


class _Sel:
    """Records every tool-invocation row instead of writing the trail."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def log_tool_invocation(self, **kwargs):
        self.rows.append(kwargs)

    def log_governance_decision(self, **kwargs):
        pass

    def of_kind(self, kind: str) -> list[dict]:
        return [row for row in self.rows if row.get("tool_kind") == kind]


@pytest.fixture
def trail(monkeypatch) -> _Sel:
    recorder = _Sel()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: recorder)
    return recorder


def _service(backend: object) -> ComputerUseService:
    return ComputerUseService(backend=backend, idx=SnapshotIndex())  # type: ignore[arg-type]


def _taking(
    backend: FakeComputerUseBackend, verb: str, took: "bool | None", *, refuse: str = ""
) -> None:
    """Make *backend*'s *verb* report *took* as its focus take, refused with *refuse*."""
    original = getattr(backend, verb)

    def _verb(app, rec, arg, *, budget=None):
        result = original(app, rec, arg, budget=budget)
        if refuse:
            result = replace(result, ok=False, text=refuse)
        return replace(result, took_focus=took)

    setattr(backend, verb, _verb)


def _search_index() -> int:
    """The fake tree's editable text field."""
    return next(
        rec.index
        for rec in cu_index.get_shared_index()
        .get(FAKE_FILES_APP.window_key, session_key=_SESSION)
        .elements
        if rec.title == "Search"
    )


def _pressable_index() -> int:
    return next(
        rec.index
        for rec in cu_index.get_shared_index()
        .get(FAKE_FILES_APP.window_key, session_key=_SESSION)
        .elements
        if rec.title == "Save"
    )


# ── the service carries the take on both outcomes ──


class TestTheServiceCarriesTheTake:
    @pytest.mark.parametrize("took", [True, None, False])
    def test_the_confirmation_carries_the_drivers_flag(self, took):
        backend = FakeComputerUseBackend()
        _taking(backend, "type_text", took)
        text = _service(backend).type_text(FAKE_FILES_APP, ElementRec(index=3, role="x"), "hi")
        assert isinstance(text, ActionDetail)
        assert reported_focus_take(text) is took

    @pytest.mark.parametrize("took", [True, None, False])
    def test_a_refusal_carries_the_drivers_flag(self, took):
        backend = FakeComputerUseBackend()
        _taking(backend, "press_key", took)
        backend.force_error = "the keystrokes were not sent"
        with pytest.raises(ComputerUseError) as raised:
            _service(backend).press_key(FAKE_FILES_APP, ElementRec(index=3, role="x"), "a")
        assert isinstance(raised.value, ActionRefused)
        assert reported_focus_take(raised.value) is took

    def test_the_text_reads_exactly_as_before(self):
        backend = FakeComputerUseBackend()
        _taking(backend, "type_text", True)
        text = _service(backend).type_text(FAKE_FILES_APP, ElementRec(index=3, role="x"), "hi")
        assert text == (
            f"typed 2 character(s) into element 3; {cu_types.NOTE_FOCUS_TAKEN}\n"
            f"{effect.line(None)}"
        )
        assert str(text) == text

    @pytest.mark.parametrize(
        "outcome", ["plain text", ComputerUseError("plain refusal"), None, 1, True]
    )
    def test_anything_the_service_did_not_build_reports_no_take(self, outcome):
        assert reported_focus_take(outcome) is False


# ── the record ──


class TestTheRecord:
    def test_a_take_is_recorded_with_its_own_kind(self, trail):
        gate.audit_focus_take(
            TOOL_TYPE_TEXT, taken=True, session_key=_SESSION, agent="a", app_label="Files"
        )
        (row,) = trail.of_kind(_FOCUS_KIND)
        assert row["resources"] == "focus=taken cause=action outcome=left app=Files"
        assert row["tool_name"] == f"{cu_types.AUDIT_TOOL_PREFIX}{TOOL_TYPE_TEXT}"
        assert row["session_key"] == _SESSION
        assert row["agent"] == "a"

    def test_a_possible_take_is_recorded_as_possible(self, trail):
        gate.audit_focus_take(TOOL_PRESS_KEY, taken=None, session_key=_SESSION)
        (row,) = trail.of_kind(_FOCUS_KIND)
        assert row["resources"] == "focus=possible cause=action outcome=left"

    def test_no_take_records_nothing(self, trail):
        gate.audit_focus_take(TOOL_PRESS_KEY, taken=False, session_key=_SESSION)
        assert trail.rows == []

    def test_a_failing_trail_never_raises(self, monkeypatch):
        def _boom():
            raise RuntimeError("the trail is unavailable")

        monkeypatch.setattr("kiro_crew.sel.sel", _boom)
        gate.audit_focus_take(TOOL_TYPE_TEXT, taken=True, session_key=_SESSION)

    def test_the_pointer_record_names_the_method_once(self, trail):
        gate.audit_pointer_move(
            TOOL_CLICK, method=CLICK_METHOD_GLOBAL, session_key=_SESSION, app_label="Files"
        )
        (row,) = trail.of_kind("computer_use_pointer")
        assert row["resources"] == f"click_method={CLICK_METHOD_GLOBAL} app=Files"


# ── through the dispatcher ──


class TestTheDispatcherRecordsEveryReportedTake:
    def test_a_keyboard_verb_that_took_focus_is_recorded(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, trail
    ):
        _taking(fake_backend, "type_text", True)
        _enable(keystone)
        _get_state()
        result = _dispatch(
            TOOL_TYPE_TEXT, app=FAKE_FILES_APP.name, element_index=_search_index(), text="hi"
        )
        assert not result.startswith(ERROR_PREFIX), result
        assert cu_types.NOTE_FOCUS_TAKEN in result
        (row,) = trail.of_kind(_FOCUS_KIND)
        assert (
            row["resources"] == f"focus=taken cause=action outcome=left app={FAKE_FILES_APP.label}"
        )
        assert row["tool_name"] == f"{cu_types.AUDIT_TOOL_PREFIX}{TOOL_TYPE_TEXT}"

    def test_a_possible_take_is_recorded_as_possible(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, trail
    ):
        _taking(fake_backend, "press_key", None)
        _enable(keystone)
        _get_state()
        result = _dispatch(
            TOOL_PRESS_KEY, app=FAKE_FILES_APP.name, element_index=_search_index(), key="return"
        )
        assert not result.startswith(ERROR_PREFIX), result
        (row,) = trail.of_kind(_FOCUS_KIND)
        assert row["resources"].startswith("focus=possible")

    def test_a_refusal_after_the_take_is_recorded_too(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, trail
    ):
        _taking(fake_backend, "type_text", True, refuse="the keystrokes were not sent")
        _enable(keystone)
        _get_state()
        result = _dispatch(
            TOOL_TYPE_TEXT, app=FAKE_FILES_APP.name, element_index=_search_index(), text="hi"
        )
        assert result.startswith(ERROR_PREFIX)
        assert cu_types.NOTE_FOCUS_TAKEN in result
        (row,) = trail.of_kind(_FOCUS_KIND)
        assert row["resources"].startswith("focus=taken")

    def test_an_element_action_records_no_take(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, trail
    ):
        _enable(keystone)
        _get_state()
        result = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=_pressable_index())
        assert not result.startswith(ERROR_PREFIX), result
        assert trail.of_kind(_FOCUS_KIND) == []

    def test_a_keyboard_verb_that_took_nothing_records_nothing(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, trail
    ):
        _enable(keystone)
        _get_state()
        result = _dispatch(
            TOOL_TYPE_TEXT, app=FAKE_FILES_APP.name, element_index=_search_index(), text="hi"
        )
        assert not result.startswith(ERROR_PREFIX), result
        assert trail.of_kind(_FOCUS_KIND) == []

    @pytest.mark.parametrize("refuse", ["", "the keystrokes were not sent"])
    def test_a_borrowed_window_is_recorded_without_the_text(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, trail, refuse: str
    ):
        """The driver says so before its first key, so a call that fails later is there too."""
        typed = fake_backend.type_text

        def type_text(app, rec, text, *, budget=None):
            tools.served_call.current().borrowed()
            result = typed(app, rec, text, budget=budget)
            return replace(result, ok=False, text=refuse) if refuse else result

        fake_backend.type_text = type_text  # type: ignore[method-assign]
        _enable(keystone)
        _get_state()
        _dispatch(
            TOOL_TYPE_TEXT, app=FAKE_FILES_APP.name, element_index=_search_index(), text="s3cret"
        )
        (row,) = trail.of_kind(_FOCUS_KIND)
        assert row["resources"] == (
            f"focus=borrowed cause=action outcome=in-call app={FAKE_FILES_APP.label}"
        )
        assert row["tool_name"] == f"{cu_types.AUDIT_TOOL_PREFIX}{TOOL_TYPE_TEXT}"
        assert "s3cret" not in str(row)
        assert tools.served_call.current().refusal() is None, "the context ended with the call"
