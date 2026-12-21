"""The ``browser`` tool reads a flag sent as the text ``"false"`` as the boolean ``False``.

Some runtimes send a boolean tool argument as its text. The ops read ``submit``,
``doubleClick`` and ``load`` by truthiness, and ``bool("false")`` is ``True``, so a
``type`` with ``submit: "false"`` would press Enter and a ``click`` with
``doubleClick: "false"`` would click twice. The tool's entry reads the exact texts
``"true"`` and ``"false"`` of those three flags as booleans before it posts the op.
Other values, the typed ``text`` and the refusals of ``fill`` and ``resize`` stay
as they are.

The governance gate, the session key and the HTTP hop are stood in; the op runs for
real against the scripted page of ``test_browser_harness_ops``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_browser_harness_ops import FakeBrowser, run

from kiro_crew.browser_harness import ops, recording
from kiro_crew.mcp_tools import browser as browser_tool

FLAG_OPS = [("type", "submit"), ("click", "doubleClick"), ("wait_for", "load")]
BASE_ARGS: dict[str, dict[str, Any]] = {
    "type": {"ref": "e1", "text": "hello"},
    "click": {"x": 5, "y": 6},
    "wait_for": {"text": "Done"},
}


@pytest.fixture
def fake(tmp_path: Path) -> FakeBrowser:
    page = FakeBrowser(tmp_path)
    page.page["focus"] = {"ok": True, "focused": True, "activeTag": "input"}
    page.page["activeField"] = {"focused": True, "password": False, "tag": "input"}
    return page


@pytest.fixture
def sent(fake: FakeBrowser, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """The ``(op, args)`` pairs the tool posts; the op runs for real on the scripted page."""
    posted: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(browser_tool.mcp_core, "_vet_browse_governance", lambda s: None)
    monkeypatch.setattr(browser_tool.mcp_core, "_resolve_session_key", lambda: "")

    def post(_key: str, op: str, args: dict, _header: str, _timeout: float) -> tuple[int, dict]:
        posted.append((op, dict(args)))
        result = run(ops.run_op(op, args, fake.ctx()))
        return 200, ({"ok": True, "result": result} if result.get("ok") else result)

    monkeypatch.setattr(browser_tool, "_post_command", post)
    return posted


def _call(op: str, args: dict[str, Any]) -> str:
    return str(browser_tool.browser("browser", {"op": op, "args": args}))


def _enter_presses(fake: FakeBrowser) -> int:
    return sum(1 for call in fake.calls if call == ("press_key", {"key": "Enter", "modifiers": 0}))


@pytest.mark.parametrize(("op", "flag"), FLAG_OPS)
@pytest.mark.parametrize(("text", "value"), [("false", False), ("true", True)])
def test_the_exact_text_of_a_flag_is_posted_as_the_boolean(
    sent: list[tuple[str, dict[str, Any]]], op: str, flag: str, text: str, value: bool
) -> None:
    _call(op, {**BASE_ARGS[op], flag: text})
    assert sent[0][1][flag] is value


def test_type_with_submit_text_false_presses_no_enter(
    fake: FakeBrowser, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    out = _call("type", {"ref": "e1", "text": "hello", "submit": "false"})
    assert sent[0][1]["submit"] is False
    assert _enter_presses(fake) == 0
    assert '"submitted": false' in out


def test_control_type_with_submit_text_true_presses_enter_once(
    fake: FakeBrowser, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    out = _call("type", {"ref": "e1", "text": "hello", "submit": "true"})
    assert _enter_presses(fake) == 1
    assert '"submitted": true' in out


def test_click_with_double_click_text_false_clicks_once(
    fake: FakeBrowser, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    _call("click", {"x": 5, "y": 6, "doubleClick": "false"})
    (kw,) = [kw for helper, kw in fake.calls if helper == "click"]
    assert kw["clicks"] == 1


def test_control_click_with_double_click_text_true_clicks_twice(
    fake: FakeBrowser, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    _call("click", {"x": 5, "y": 6, "doubleClick": "true"})
    (kw,) = [kw for helper, kw in fake.calls if helper == "click"]
    assert kw["clicks"] == 2


def test_wait_for_with_load_text_false_waits_for_no_load(
    fake: FakeBrowser, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    fake.helpers["wait_for_load"] = True
    _call("wait_for", {"time": 0, "load": "false"})
    assert sent[0][1]["load"] is False
    assert "wait_for_load" not in fake.helper_names()


def test_control_wait_for_with_load_text_true_waits_for_the_load(
    fake: FakeBrowser, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    fake.helpers["wait_for_load"] = True
    _call("wait_for", {"time": 0, "load": "true"})
    assert "wait_for_load" in fake.helper_names()


@pytest.mark.parametrize(("op", "flag"), FLAG_OPS)
@pytest.mark.parametrize("value", [True, False])
def test_control_a_boolean_flag_is_posted_unchanged(
    sent: list[tuple[str, dict[str, Any]]], op: str, flag: str, value: bool
) -> None:
    _call(op, {**BASE_ARGS[op], flag: value})
    assert sent[0][1][flag] is value


@pytest.mark.parametrize(("op", "flag"), FLAG_OPS)
@pytest.mark.parametrize("value", ["False", "no", "0"])
def test_control_other_text_is_posted_unchanged(
    sent: list[tuple[str, dict[str, Any]]], op: str, flag: str, value: str
) -> None:
    _call(op, {**BASE_ARGS[op], flag: value})
    assert sent[0][1][flag] == value


def test_control_the_typed_text_false_stays_text(
    fake: FakeBrowser, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    _call("type", {"ref": "e1", "text": "false", "submit": "false"})
    assert sent[0][1]["text"] == "false"
    assert ("type_text", {"text": "false"}) in fake.calls


def test_control_fill_clear_text_false_is_refused_as_before(
    sent: list[tuple[str, dict[str, Any]]],
) -> None:
    out = _call("fill", {"ref": "e1", "text": "hello", "clear": "false"})
    assert sent[0][1]["clear"] == "false"
    assert "must be true or false" in out


def test_control_resize_reset_text_false_is_refused_as_before(
    sent: list[tuple[str, dict[str, Any]]],
) -> None:
    out = _call("resize", {"reset": "false"})
    assert sent[0][1]["reset"] == "false"
    assert "must be true or false" in out


def test_the_schema_names_the_flags_the_recording_keeps() -> None:
    schema = getattr(browser_tool, "_FLAG_SCHEMA", None)
    assert schema is not None
    assert {field.name for field in schema.fields} == set(recording._FLAG_ARGS)
