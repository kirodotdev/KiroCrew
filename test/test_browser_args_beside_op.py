"""A call that puts an op's arguments beside ``op`` is told where they belong.

The tool reads an op's parameters only from ``args``. A model that sends
``{"op": "navigate", "url": "https://..."}`` got the URL gate's refusal, which says that
only public pages open, so it told the user that the browser cannot open the page. The
result now names the arguments nothing read and shows the shape of the call to make.

The governance gate, the session key and the HTTP hop are stood in; the op runs for
real against the scripted page of ``test_browser_harness_ops``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_browser_harness_ops import FakeBrowser, run

from kiro_crew.browser_harness import ops
from kiro_crew.mcp_tools import browser as browser_tool

PAGE = "https://example.com/board"


@pytest.fixture
def sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """The ``(op, args)`` pairs the tool posts; the op runs for real on the scripted page."""
    fake = FakeBrowser(tmp_path)
    posted: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(browser_tool.mcp_core, "_vet_browse_governance", lambda s: None)
    monkeypatch.setattr(browser_tool.mcp_core, "_resolve_session_key", lambda: "")

    def post(_key: str, op: str, args: dict, _header: str, _timeout: float) -> tuple[int, dict]:
        posted.append((op, dict(args)))
        result = run(ops.run_op(op, args, fake.ctx()))
        return 200, ({"ok": True, "result": result} if result.get("ok") else result)

    monkeypatch.setattr(browser_tool, "_post_command", post)
    return posted


def _call(**call: Any) -> str:
    return str(browser_tool.browser("browser", call))


@pytest.mark.parametrize("op", ["navigate", "http_get"])
def test_a_url_beside_op_is_not_reported_as_a_refused_page(sent: list, op: str) -> None:
    out = _call(op=op, url=PAGE)
    assert out == (
        f"Error: {op} got no url. Not read: url. An op's arguments go inside args: "
        f'{{"op": "{op}", "args": {{"url": "..."}}}}'
    )
    assert sent == []


def test_the_call_the_note_shows_opens_the_page(sent: list) -> None:
    out = _call(op="navigate", args={"url": PAGE})
    assert sent == [("navigate", {"url": PAGE})]
    assert "Not read" not in out


def test_an_op_that_fails_for_want_of_its_argument_says_where_it_goes(sent: list) -> None:
    out = _call(op="click", ref="e1")
    assert sent == [("click", {})]
    assert out.startswith("Error")
    assert out.endswith('inside args: {"op": "click", "args": {"ref": "..."}}')


def test_an_op_that_works_without_them_still_works_and_says_so(sent: list) -> None:
    """``tabs`` lists the tabs when it reads no action, so its answer looked like success."""
    plain, out = _call(op="tabs"), _call(op="tabs", action="new", url=PAGE)
    assert sent == [("tabs", {}), ("tabs", {})]
    assert out == (
        plain + "\nNot read: action, url. An op's arguments go inside args: "
        '{"op": "tabs", "args": {"action": "...", "url": "..."}}'
    )


def test_the_note_repeats_no_value(sent: list) -> None:
    assert "s3cret" not in _call(op="type", ref="e1", text="s3cret")


def test_a_refused_page_inside_args_keeps_its_reason(sent: list) -> None:
    url = "http://169.254.169.254/"
    assert _call(op="navigate", args={"url": url}) == browser_tool._url_refusal_text(url)
    assert _call(op="navigate", args={"url": url}, wait=1).startswith(
        browser_tool._url_refusal_text(url)
    )


def test_the_calls_own_keys_are_never_called_unread(sent: list) -> None:
    out = _call(op="navigate", args={"url": PAGE}, handback_options=["Done"])
    assert "Not read" not in out


def test_every_top_level_key_of_the_schema_is_one_of_the_calls_own() -> None:
    from kiro_crew.mcp_tools.catalog.browser import schemas

    (tool,) = [t for t in schemas() if t["name"] == "browser"]
    assert set(tool["inputSchema"]["properties"]) == set(browser_tool._CALL_KEYS)
