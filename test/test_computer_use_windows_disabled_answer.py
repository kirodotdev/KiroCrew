"""A disabled Windows control: refused before the call, and named after one.

Two moments with two texts (``disabled_windows``):

* **Before.** The live ``IsEnabled`` is read on the element each state-changing pattern
  call is about to go to: every rung of the press ladder (a click by element, a point
  press and ``perform_action`` press), ``perform_action`` toggle, select, expand and
  collapse, ``Value.SetValue`` and the scroller of a scroll. An explicit False refuses
  with the shared disabled text, which says nothing was sent, and no pattern call is
  made. A Windows host measured why the provider's answer cannot carry that claim: a
  WinForms radio button answered ``SelectionItem.Select`` with ``UIA_E_ELEMENTNOTENABLED``
  after it had checked itself.
* **After.** ``UIA_E_ELEMENTNOTENABLED`` from the call gets the text that says the call
  was sent and the control answered that it is disabled, naming the call, and never
  "nothing was sent". It is reached when the read fails or answers enabled.

Runs on every platform: the element lookup, the live read and the pattern calls are
fakes at the driver's own module seams.
"""

from __future__ import annotations

import ast
import contextlib
import inspect
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.computer_use import (
    apps_windows,
    disabled_target,
    disabled_windows,
    point_hit_windows,
    snapshot_windows,
)
from kiro_crew.computer_use import types as cu_types
from kiro_crew.computer_use import windows_ffi as ffi
from kiro_crew.computer_use.snapshot_windows import ChainElement
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_AUTO,
    AppRef,
    ClickRequest,
    ElementRec,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend

_APP = AppRef(
    name="target", pid=99, bundle_id="target.exe", window_id=0x2222, window_title="Target"
)
_BUTTON = ElementRec(index=3, role="Button", title="Save")
_ITEM = ElementRec(index=4, role="ListItem", title="file001")
_DISABLED = ffi.UIA_E_ELEMENTNOTENABLED
_E_FAIL = -2147467259
#: ``UIA_E_NOTSUPPORTED`` (0x80040204): another UI Automation answer, not the disabled one.
_E_NOTSUPPORTED = -2147220988
_RUNGS = ("invoke_element", "toggle_element", "select_element", "do_default_action")
_POINT = (120.0, 80.0)
#: The live ``IsEnabled`` reads, as ``prop_value_ex`` returns them.
_ENABLED = (ffi.S_OK, ffi.VT_BOOL, True)
_OFF = (ffi.S_OK, ffi.VT_BOOL, False)


#: How a scroll names the list around the item it was addressed to.
_LIST = "element 2 (List, the nearest container of element 4 that scrolls vertically)"


def _before(rec: ElementRec, action: str, target: "str | None" = None) -> str:
    """The refusal before the call: the shared disabled text, which says nothing was sent."""
    return disabled_target.ERR_TARGET_DISABLED.format(
        action=action, target=target or f"element {rec.index}", app="target.exe"
    )


def _after(rec: ElementRec, action: str, target: "str | None" = None) -> str:
    """The text after a call the control answered with "disabled"."""
    return disabled_windows.ERR_ANSWERED_DISABLED.format(
        action=action, target=target or f"element {rec.index}", app="target.exe"
    )


class _Calls:
    """Every pattern call and live read a test saw, in order, and what each answers.

    *enabled* is what the live ``IsEnabled`` read answers, or an exception it raises.
    """

    def __init__(self) -> None:
        self.log: list[str] = []
        self.answers: dict[str, "int | None"] = {}
        self.enabled: Any = _ENABLED
        self.reads: list[tuple[object, int]] = []

    def fake(self, name: str):
        def call(_element: Any, *_args: Any, **kwargs: Any) -> "int | None":
            self.log.append(name if "expand" not in kwargs else f"{name}:{kwargs['expand']}")
            return self.answers.get(name)

        return call

    def read(self, element: Any, prop_id: int):
        self.reads.append((element, prop_id))
        assert prop_id == ffi.UIA_IsEnabledPropertyId
        if isinstance(self.enabled, BaseException):
            raise self.enabled
        return self.enabled


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> _Calls:
    """The lookup yields a sentinel element, and each pattern call answers as set."""
    seen = _Calls()

    @contextlib.contextmanager
    def addressed(app, rec, req, *, for_write: bool = False):
        yield object()

    monkeypatch.setattr(snapshot_windows, "addressed", addressed)
    for name in (*_RUNGS, "expand_element", "set_element_value"):
        monkeypatch.setattr(ffi, name, seen.fake(name))
    monkeypatch.setattr(ffi, "prop_value_ex", seen.read)
    monkeypatch.setattr(ffi, "dpi_awareness_scope", contextlib.nullcontext)
    monkeypatch.setattr(apps_windows, "hwnd_owns_point", lambda app, x, y: True)
    monkeypatch.setattr(point_hit_windows, "confirm", lambda app, point, element, rec: None)
    return seen


def _point_click() -> ClickRequest:
    return ClickRequest(
        method=CLICK_METHOD_ACCESSIBILITY,
        requested_method=CLICK_METHOD_AUTO,
        resolved_from=_POINT,
    )


#: Every element path that changes state: (id, how it is called, the record, the name
#: the refusal before the call gives it).
_PATHS = [
    (
        "click",
        lambda: WindowsBackend().click(
            _APP, _BUTTON, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
        ),
        _BUTTON,
        "a press",
    ),
    ("press", lambda: WindowsBackend().perform_action(_APP, _BUTTON, "press"), _BUTTON, "a press"),
    ("toggle", lambda: WindowsBackend().perform_action(_APP, _BUTTON, "toggle"), _BUTTON, "Toggle"),
    (
        "select",
        lambda: WindowsBackend().perform_action(_APP, _BUTTON, "select"),
        _BUTTON,
        "SelectionItem.Select",
    ),
    (
        "expand",
        lambda: WindowsBackend().perform_action(_APP, _BUTTON, "expand"),
        _BUTTON,
        "ExpandCollapse.Expand",
    ),
    (
        "collapse",
        lambda: WindowsBackend().perform_action(_APP, _BUTTON, "collapse"),
        _BUTTON,
        "ExpandCollapse.Collapse",
    ),
    (
        "set-value",
        lambda: WindowsBackend().set_value(_APP, _BUTTON, "x"),
        _BUTTON,
        "Value.SetValue",
    ),
    (
        "point-ladder",
        lambda: WindowsBackend().click(_APP, _BUTTON, _point_click()),
        _BUTTON,
        "a press",
    ),
    (
        "point-item",
        lambda: WindowsBackend().click(_APP, _ITEM, _point_click()),
        _ITEM,
        "SelectionItem.Select",
    ),
]


class TestALiveDisabledReadRefusesBeforeTheCall:
    @pytest.mark.parametrize(
        ("call", "rec", "named"), [p[1:] for p in _PATHS], ids=[p[0] for p in _PATHS]
    )
    def test_nothing_is_sent(self, calls: _Calls, call, rec: ElementRec, named: str) -> None:
        calls.enabled = _OFF
        calls.answers = {
            name: ffi.S_OK for name in (*_RUNGS, "expand_element", "set_element_value")
        }
        result = call()
        assert (result.ok, result.text) == (False, _before(rec, named))
        assert calls.log == [], "a pattern call was sent to a control that reads disabled"
        assert len(calls.reads) == 1

    @pytest.mark.parametrize(
        ("call", "rec", "named"), [p[1:] for p in _PATHS], ids=[p[0] for p in _PATHS]
    )
    def test_an_enabled_read_sends_the_call(self, calls: _Calls, call, rec, named) -> None:
        """The read is live: a control the walk saw disabled but that reads enabled now
        is sent the call."""
        calls.answers = {
            name: ffi.S_OK for name in (*_RUNGS, "expand_element", "set_element_value")
        }
        result = call()
        assert result.ok is True, result.text
        assert len(calls.log) == 1
        assert len(calls.reads) == 1


class TestAnUnreadableStateSendsTheCall:
    """Only a supported ``VT_BOOL`` False refuses; nothing else is evidence of disabled."""

    @pytest.mark.parametrize(
        "enabled",
        [
            OSError("the read faulted"),
            (_E_FAIL, ffi.VT_EMPTY, None),
            (ffi.S_OK, ffi.VT_UNKNOWN, 0x1234),
            (ffi.S_OK, ffi.VT_EMPTY, None),
            (ffi.S_OK, ffi.VT_I4, 0),
        ],
        ids=["raised", "failed", "not-supported", "empty", "not-a-bool"],
    )
    def test_the_call_is_sent_and_its_answer_is_named(self, calls: _Calls, enabled) -> None:
        calls.enabled = enabled
        calls.answers = {"toggle_element": _DISABLED}
        result = WindowsBackend().perform_action(_APP, _BUTTON, "toggle")
        assert calls.log == ["toggle_element"]
        assert (result.ok, result.text) == (False, _after(_BUTTON, "Toggle"))


class TestEveryRungNamesItself:
    """With the read answering enabled, a rung the provider answers with "disabled" is
    named in the text that says the call was sent."""

    @pytest.mark.parametrize(
        ("absent", "disabled", "named"),
        [
            ((), "invoke_element", "Invoke"),
            (("invoke_element",), "toggle_element", "Toggle"),
            (("invoke_element", "toggle_element"), "select_element", "SelectionItem.Select"),
            (
                ("invoke_element", "toggle_element", "select_element"),
                "do_default_action",
                "LegacyIAccessible.DoDefaultAction",
            ),
        ],
        ids=["invoke", "toggle", "select", "default-action"],
    )
    def test_a_disabled_rung_is_named_and_the_ladder_stops(
        self, calls: _Calls, absent: tuple, disabled: str, named: str
    ) -> None:
        calls.answers = {name: ffi.S_OK for name in _RUNGS}
        calls.answers.update({name: None for name in absent})
        calls.answers[disabled] = _DISABLED
        result = WindowsBackend().click(
            _APP, _BUTTON, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
        )
        assert result.ok is False
        assert result.text == _after(_BUTTON, named)
        assert "nothing was sent" not in result.text
        assert calls.log == [*absent, disabled], "a rung ran past the disabled answer"

    def test_perform_action_press_names_the_rung(self, calls: _Calls) -> None:
        calls.answers = {"invoke_element": _DISABLED}
        result = WindowsBackend().perform_action(_APP, _BUTTON, "press")
        assert (result.ok, result.text) == (False, _after(_BUTTON, "Invoke"))


class TestEveryPatternVerbNamesItsCall:
    @pytest.mark.parametrize(
        ("action", "called", "named"),
        [
            ("toggle", "toggle_element", "Toggle"),
            ("select", "select_element", "SelectionItem.Select"),
            ("expand", "expand_element", "ExpandCollapse.Expand"),
            ("collapse", "expand_element", "ExpandCollapse.Collapse"),
        ],
    )
    def test_perform_action(self, calls: _Calls, action: str, called: str, named: str) -> None:
        calls.answers = {called: _DISABLED}
        result = WindowsBackend().perform_action(_APP, _BUTTON, action)
        assert (result.ok, result.text) == (False, _after(_BUTTON, named))
        assert len(calls.log) == 1

    def test_set_value(self, calls: _Calls) -> None:
        calls.answers = {"set_element_value": _DISABLED}
        result = WindowsBackend().set_value(_APP, _BUTTON, "x")
        assert (result.ok, result.text) == (False, _after(_BUTTON, "Value.SetValue"))

    @pytest.mark.parametrize(
        ("rec", "named"),
        [(_BUTTON, "Invoke"), (_ITEM, "SelectionItem.Select")],
        ids=["ladder", "item-select"],
    )
    def test_a_point_press(self, calls: _Calls, rec: ElementRec, named: str) -> None:
        """A point resolved to a control is pressed by element, and named the same way."""
        calls.answers = {"invoke_element": _DISABLED, "select_element": _DISABLED}
        result = WindowsBackend().click(_APP, rec, _point_click())
        assert (result.ok, result.text) == (False, _after(rec, named))


class TestOtherAnswersKeepTheirOwnText:
    def test_a_generic_failure_is_not_called_disabled(self, calls: _Calls) -> None:
        calls.answers = {"toggle_element": _E_FAIL}
        result = WindowsBackend().perform_action(_APP, _BUTTON, "toggle")
        assert result.ok is False
        assert result.text == "toggled on element 3 in target.exe failed (0x80004005)"

    def test_a_read_only_field_stays_read_only(self, calls: _Calls) -> None:
        calls.answers = {"set_element_value": ffi.E_ACCESSDENIED}
        result = WindowsBackend().set_value(_APP, _BUTTON, "x")
        assert (result.ok, result.text) == (False, "element 3 in target.exe is read-only")

    def test_set_value_still_lands(self, calls: _Calls) -> None:
        calls.answers = {"set_element_value": ffi.S_OK}
        result = WindowsBackend().set_value(_APP, _BUTTON, "x")
        assert (result.ok, result.text) == (True, "set element 3")


class TestAScroll:
    """The scroller is read before the first page, and its first page's answer is named.

    The item does not scroll, so the list around it (element 2) is the scroller: the
    read goes to the list, and both texts name the list, as the scroll's own result
    does, so the model looks for "(disabled)" on the control that reported it.
    """

    @staticmethod
    def _scroll(
        monkeypatch: pytest.MonkeyPatch, answers: "list[int]", pages: float, enabled=_ENABLED
    ):
        sent: list[int] = []
        reads: list[object] = []

        def scroll_element(element: Any, *, horizontal: int, vertical: int) -> int:
            sent.append(vertical)
            return answers[len(sent) - 1]

        def read(element: Any, prop_id: int):
            assert prop_id == ffi.UIA_IsEnabledPropertyId
            reads.append(element)
            return enabled

        item = ChainElement(element=object(), index=_ITEM.index, role="ListItem", secure=False)
        scroller = ChainElement(element=object(), index=2, role="List", secure=False)

        @contextlib.contextmanager
        def chain(app, rec, req):
            yield (item, scroller)

        monkeypatch.setattr(snapshot_windows, "addressed_chain", chain)
        monkeypatch.setattr(
            ffi, "cached_prop", lambda element, prop_id: element is scroller.element
        )
        monkeypatch.setattr(
            ffi, "scroll_percent", lambda element, *, horizontal: (ffi.S_OK, 10.0 * len(sent))
        )
        monkeypatch.setattr(ffi, "scroll_element", scroll_element)
        monkeypatch.setattr(ffi, "prop_value_ex", read)
        result = WindowsBackend().scroll(_APP, _ITEM, "down", pages)
        assert reads == [scroller.element], "the read did not go to the scroller once"
        return result, sent

    def test_a_disabled_scroller_is_sent_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        result, sent = self._scroll(monkeypatch, [ffi.S_OK], 2, enabled=_OFF)
        assert (result.ok, result.text) == (False, _before(_ITEM, "Scroll", _LIST))
        assert sent == []

    def test_the_first_page_answer_says_it_was_sent(self, monkeypatch) -> None:
        result, sent = self._scroll(monkeypatch, [_DISABLED, ffi.S_OK], 2)
        assert (result.ok, result.text) == (False, _after(_ITEM, "Scroll", _LIST))
        assert len(sent) == 1, "a page was sent after the disabled answer"

    @pytest.mark.parametrize(
        "answers, enabled, text",
        [([ffi.S_OK], _OFF, _before), ([_DISABLED], _ENABLED, _after)],
        ids=["before", "after"],
    )
    def test_an_addressed_scroller_is_named_as_addressed(
        self, monkeypatch: pytest.MonkeyPatch, answers, enabled, text
    ) -> None:
        """When the addressed element is the scroller, both texts name it, as every
        other Windows call's disabled text does."""
        item = ChainElement(element=object(), index=_ITEM.index, role="List", secure=False)

        @contextlib.contextmanager
        def chain(app, rec, req):
            yield (item,)

        monkeypatch.setattr(snapshot_windows, "addressed_chain", chain)
        monkeypatch.setattr(ffi, "cached_prop", lambda element, prop_id: True)
        monkeypatch.setattr(ffi, "scroll_percent", lambda element, *, horizontal: (ffi.S_OK, 0.0))
        monkeypatch.setattr(
            ffi, "scroll_element", lambda element, *, horizontal, vertical: answers.pop(0)
        )
        monkeypatch.setattr(ffi, "prop_value_ex", lambda element, prop_id: enabled)
        result = WindowsBackend().scroll(_APP, _ITEM, "down", 1)
        assert (result.ok, result.text) == (False, text(_ITEM, "Scroll"))

    def test_a_later_page_keeps_the_pages_that_landed(self, monkeypatch) -> None:
        """Something moved, so the result is not a refusal: it says which page stopped."""
        result, sent = self._scroll(monkeypatch, [ffi.S_OK, _DISABLED, ffi.S_OK], 3)
        assert result.ok is True
        assert result.text.endswith("Page 2 failed (0x80040200), so the rest were not sent")
        assert len(sent) == 2


class TestTheRefusalsReferenceNamesEveryCall:
    """Each Windows name either text can carry is listed in its own refusals.md row, so a
    model reading a refusal for it finds the row that says whether anything was sent."""

    @staticmethod
    def _row(prefix: str) -> str:
        refusals = (
            Path(inspect.getfile(cu_types)).parent.parent
            / "builtin_skills"
            / "computer-use"
            / "references"
            / "refusals.md"
        )
        rows = [
            line
            for line in refusals.read_text(encoding="utf-8").splitlines()
            if line.startswith(prefix)
        ]
        assert len(rows) == 1, prefix
        return rows[0]

    def test_the_row_before_the_call(self) -> None:
        row = self._row(
            "| `refusing A on element N of 'X': the control reports that it is disabled"
        )
        assert [n for n in _NAMED if f"`{n}`" not in row] == []

    def test_the_row_after_the_call(self) -> None:
        row = self._row(
            "| `C was sent to element N of 'X', and the control answered that it is disabled"
        )
        assert [n for n in _ANSWERED if f"`{n}`" not in row] == []


#: Every name the text before the call gives, and every call the text after one names.
_NAMED = sorted({p[3] for p in _PATHS} | {"Scroll"})
_ANSWERED = (
    "Invoke",
    "Toggle",
    "SelectionItem.Select",
    "LegacyIAccessible.DoDefaultAction",
    "ExpandCollapse.Expand",
    "ExpandCollapse.Collapse",
    "Value.SetValue",
    "Scroll",
)


class TestTheOneReading:
    @pytest.mark.parametrize("hr", [ffi.S_OK, _E_FAIL, ffi.E_ACCESSDENIED, _E_NOTSUPPORTED])
    def test_every_other_answer_is_left_to_the_caller(self, hr: int) -> None:
        assert disabled_windows.refusal(_APP, _BUTTON, "Invoke", hr) is None

    def test_the_disabled_answer_says_the_call_was_sent(self) -> None:
        result = disabled_windows.refusal(_APP, _BUTTON, "Invoke", _DISABLED)
        assert result is not None
        assert (result.ok, result.text) == (False, _after(_BUTTON, "Invoke"))
        assert "nothing was sent" not in result.text
        assert _DISABLED & 0xFFFFFFFF == 0x80040200

    def test_no_other_module_reads_the_code(self) -> None:
        """One mapping: the code is named in code only where it is defined, re-exported
        and read, so a second module comparing an HRESULT with it fails here."""
        package = Path(inspect.getfile(cu_types)).parent
        readers = sorted(path.name for path in package.rglob("*.py") if _CODE in _identifiers(path))
        assert readers == ["disabled_windows.py", "windows_ffi.py", "windows_ffi_com.py"]

    def test_the_scan_sees_a_read_and_not_a_mention(self, tmp_path: Path) -> None:
        """The detector against planted source, so a scan that matched nothing fails."""
        read = tmp_path / "read.py"
        read.write_text(f"def f(hr):\n    return hr == ffi.{_CODE}\n", encoding="utf-8")
        mention = tmp_path / "mention.py"
        mention.write_text(f'"""Answers ``{_CODE}``."""\n', encoding="utf-8")
        assert _CODE in _identifiers(read)
        assert _CODE not in _identifiers(mention)


_CODE = "UIA_E_ELEMENTNOTENABLED"


def _identifiers(path: Path) -> "set[str]":
    """Every name, attribute and imported name *path*'s code uses, docstrings left out."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.alias):
            names.add(node.name)
    return names
