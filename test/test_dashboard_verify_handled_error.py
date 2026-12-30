"""The page check fails a page whose own handler marks its script error handled.

The Dashboard tab's init guard counts every script error and unhandled rejection, handled
or not, and withholds the ready beacon. DevTools reports only an error the page left
unhandled, so a page with ``window.onerror = ... return true`` or an ``error`` listener that
calls ``preventDefault()`` would pass a check that read DevTools alone, and then stay off
the tab.

Two halves: the pipeline against the fake DevTools browser (the check installs the binding
and its script before the page, and a binding call fails the run at the page's own line),
and the before-the-page script itself, run in Node under a small event shim (it reports a
handled error once, and nothing for an unhandled one or a resource error).
"""

from __future__ import annotations

import importlib
import json
import random
import sys
import tempfile
from typing import Any

import pytest
from fake_devtools_browser import FakeBrowser
from node_vm_child import NodeVmChild, require_node

from kiro_crew import dashboard_frame, dashboard_synth, dashboard_verify, platform_compat

pytestmark = pytest.mark.xdist_group(name="node_child_verify_handled_error")

LINUX_ONLY = pytest.mark.skipif(
    not platform_compat.IS_LINUX, reason="the page check runs on Linux only"
)

#: The binding the check installs, spelled out so the pipeline half reads the contract
#: rather than the module that implements it.
BINDING = "__kirocrewHandledError"
#: The words the handled note opens with.
HANDLED_NOTE_START = "The page's own error handler marked a script error handled."


def _handled():
    return importlib.import_module("kiro_crew.dashboard_verify_handled")


def _has_handled_note(v: dashboard_verify.Verification) -> bool:
    return any(note.startswith(HANDLED_NOTE_START) for note in v.notes)


# One ``node`` serves every Node case in this module, so the module stays on one worker.
_CHILD = NodeVmChild()

_PAGE = (
    "<div id=e></div>\n"
    "<script>\n"
    "window.onerror = function (m) { document.getElementById('e').textContent = m; return true; };\n"
    "null.x;\n"
    "</script>"
)


@pytest.fixture(scope="module", autouse=True)
def _node_child():
    """Always reap the module's one ``node``."""
    try:
        yield
    finally:
        _CHILD.close()


@pytest.fixture(autouse=True)
def _fast_and_private(_floor_monkeypatch, tmp_path):
    _floor_monkeypatch.setattr(dashboard_verify, "find_launcher_python", lambda: sys.executable)
    _floor_monkeypatch.setattr(platform_compat, "host_available_mib", lambda: 1 << 20)
    _floor_monkeypatch.setattr(dashboard_verify, "_UNUSABLE", {})
    _floor_monkeypatch.setattr(dashboard_synth, "_fresh_rng", lambda: random.Random(1234))
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    _floor_monkeypatch.setattr(tempfile, "tempdir", str(temp_root))


def _run(monkeypatch, fake: FakeBrowser, page: str = _PAGE) -> dashboard_verify.Verification:
    monkeypatch.setattr(dashboard_verify, "find_browser", lambda: str(fake.executable))
    read = dashboard_frame.read_payload({"open_prs": 7}, agentic=[], seq=1)
    return dashboard_verify.verify_page(page, read)


def _binding(**payload: Any) -> dict[str, Any]:
    return {"type": "binding", "name": BINDING, "payload": payload}


# 1. The pipeline


@LINUX_ONLY
def test_a_handled_error_fails_the_check_at_the_pages_own_line(monkeypatch, tmp_path):
    message = "Uncaught TypeError: Cannot read properties of null (reading 'x')"
    event = {**_binding(kind="exception", message=message), "find": "null.x"}
    fake = FakeBrowser(tmp_path, events=[event])

    v = _run(monkeypatch, fake)

    assert v.status == dashboard_verify.STATUS_FAILED
    assert [(e.kind, e.message, e.line, e.column) for e in v.errors] == [
        ("exception", "TypeError: Cannot read properties of null (reading 'x')", 4, 1)
    ]
    assert _has_handled_note(v)


@LINUX_ONLY
def test_an_error_the_page_left_unhandled_carries_no_handled_note(monkeypatch, tmp_path):
    event = {"type": "exception", "find": "null.x", "description": "TypeError: no"}
    fake = FakeBrowser(tmp_path, events=[event])

    v = _run(monkeypatch, fake)

    assert v.status == dashboard_verify.STATUS_FAILED
    assert not _has_handled_note(v)


@LINUX_ONLY
def test_the_handled_note_sits_beside_the_refused_requests_note(monkeypatch, tmp_path):
    fake = FakeBrowser(
        tmp_path,
        events=[
            {"type": "request", "id": "r1", "url": "https://example.invalid/data.json"},
            _binding(kind="exception", message="Uncaught TypeError: no"),
        ],
    )

    v = _run(monkeypatch, fake)

    assert len(v.notes) >= 2
    assert "these requests were refused" in v.notes[0]
    assert _has_handled_note(v)


@LINUX_ONLY
def test_the_binding_and_its_script_are_installed_before_the_page(monkeypatch, tmp_path):
    fake = FakeBrowser(tmp_path)

    _run(monkeypatch, fake)

    methods = [row["method"] for row in fake.records("command")]
    assert "Runtime.addBinding" in methods
    # Fetch.enable is the last command sent before the page is navigated to.
    assert methods.index("Runtime.addBinding") < methods.index("Fetch.enable")
    (binding,) = [r for r in fake.records("command") if r["method"] == "Runtime.addBinding"]
    assert binding["params"] == {"name": BINDING}
    preludes = [
        r["params"]["source"]
        for r in fake.records("command")
        if r["method"] == "Page.addScriptToEvaluateOnNewDocument"
    ]
    assert any(BINDING in source for source in preludes)


@LINUX_ONLY
def test_a_handled_rejection_fails_the_check(monkeypatch, tmp_path):
    fake = FakeBrowser(tmp_path, events=[_binding(kind="rejection", message="Error: boom")])

    v = _run(monkeypatch, fake)

    assert v.status == dashboard_verify.STATUS_FAILED
    assert [(e.kind, e.message, e.line) for e in v.errors] == [("rejection", "Error: boom", None)]


@LINUX_ONLY
def test_another_binding_or_a_malformed_payload_is_not_an_error(monkeypatch, tmp_path):
    fake = FakeBrowser(
        tmp_path,
        events=[
            {"type": "binding", "name": "somethingElse", "payload": {"message": "x"}},
            {"type": "binding", "name": BINDING, "payload": {}},
        ],
    )
    # An empty object still names an error (the page called the binding itself), so only
    # the other binding is ignored here; a payload that is not an object is checked below.
    v = _run(monkeypatch, fake)

    assert [e.message for e in v.errors] == ["Uncaught"]


@pytest.mark.parametrize("payload", [None, 5, "not json", "[1, 2]", '"text"'])
def test_parse_refuses_a_payload_that_is_not_an_object(payload):
    assert _handled().parse(payload) is None


def test_parse_refuses_json_nested_past_the_recursion_limit():
    """The page can call the binding itself, with JSON that ``json.loads`` cannot nest."""
    assert _handled().parse("[" * 100_000 + "]" * 100_000) is None


def test_parse_makes_positions_zero_based_and_drops_bad_ones():
    error = _handled().parse(json.dumps({"message": "Uncaught x", "line": 3, "column": True}))

    assert error == _handled().Handled("exception", "x", 2, None, "")


# 2. The before-the-page script, in Node

#: Just the window events the script touches: capture listeners run first, as at the
#: target in a browser, and a timer queue the test drains after each dispatch.
_SHIM = r"""
const listeners = [];
const timers = [];
const __stringify = JSON.stringify;
globalThis.window = globalThis;
globalThis.__sent = [];
globalThis[BINDING] = function (payload) { __sent.push(JSON.parse(payload)); };
globalThis.addEventListener = function (type, fn, capture) {
  listeners.push({ type, fn, capture: !!capture });
};
globalThis.setTimeout = function (fn) { timers.push(fn); return timers.length; };
function dispatch(event) {
  event.defaultPrevented = false;
  event.preventDefault = function () { event.defaultPrevented = true; };
  let stopped = false;
  event.stopImmediatePropagation = function () { stopped = true; };
  const ordered = listeners.filter((l) => l.capture).concat(listeners.filter((l) => !l.capture));
  for (const l of ordered) if (!stopped && l.type === event.type) l.fn(event);
  while (timers.length) timers.shift()();
}
"""


def _execute(page_js: str) -> list[dict[str, Any]]:
    require_node()
    program = "\n".join(
        (
            f"const BINDING = {json.dumps(BINDING)};",
            _SHIM,
            "(0, eval)(" + json.dumps(_handled().REPORT_HANDLED_JS) + ");",
            page_js,
            "console.log(__stringify(__sent));",
        )
    )
    return list(_CHILD.run(program))


_ERROR = (
    "dispatch({ type: 'error', target: window, message: 'Uncaught TypeError: no',"
    " lineno: 7, colno: 3, filename: 'https://dashboard.invalid/page' });"
)


def test_a_handled_error_is_sent_once_with_its_place():
    sent = _execute(
        "addEventListener('error', function (e) { e.preventDefault(); });\n"
        # The page replaces what the script read before it ran.
        "window.setTimeout = function () {}; JSON.stringify = function () { return ''; };\n"
        + _ERROR
    )

    assert sent == [
        {
            "kind": "exception",
            "message": "Uncaught TypeError: no",
            "line": 7,
            "column": 3,
            "url": "https://dashboard.invalid/page",
        }
    ]


def test_an_unhandled_error_is_left_to_the_browser():
    assert _execute(_ERROR) == []


def test_a_resource_error_is_not_sent():
    sent = _execute(
        "addEventListener('error', function (e) { e.preventDefault(); }, true);\n"
        "dispatch({ type: 'error', target: { tagName: 'IMG' } });"
    )

    assert sent == []


def test_a_handled_rejection_is_sent():
    sent = _execute(
        "addEventListener('unhandledrejection', function (e) { e.preventDefault(); });\n"
        "dispatch({ type: 'unhandledrejection', reason: new Error('boom') });\n"
        "dispatch({ type: 'unhandledrejection', reason: 5 });"
    )

    assert sent == [
        {"kind": "rejection", "message": "Error: boom"},
        {"kind": "rejection", "message": "5"},
    ]


def test_a_rejection_the_page_stops_before_the_tabs_guard_is_not_sent():
    """The tab's guard listens for ``unhandledrejection`` outside the capture phase, so a
    page's capture listener that stops the event hides it from the tab, and from here."""
    sent = _execute(
        "addEventListener('unhandledrejection', function (e) {"
        " e.preventDefault(); e.stopImmediatePropagation(); }, true);\n"
        "dispatch({ type: 'unhandledrejection', reason: new Error('boom') });"
    )

    assert sent == []
