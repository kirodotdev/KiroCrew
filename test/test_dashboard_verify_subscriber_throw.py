"""The save's page check must see a ``subscribe`` callback that throws on first paint.

``window.kirocrew.subscribe(name, cb)`` is the entry point the dashboard skill and its
gallery teach (``subscribe('boards', draw)``), and it calls ``cb`` at once, during parse,
over the read the page was handed. The bootstrap runs each callback inside a ``try`` so
that one failing callback leaves the others running (``frame-contract.md``). The offline
check (``dashboard_verify.verify_page``) learns about errors only from what the browser
reports, so the catch hands the throw to a hook only the check installs: a page whose
drawing callback throws on a null field must be answered ``failed``, not ``passed``.

The test runs the real check against the fake DevTools browser, takes the document and the
before-the-page scripts the check really handed the browser, and executes them in Node in
document order under a small DOM shim. It COUNTS the errors that document reports to the
browser (an uncaught throw out of a script, or a ``reportError`` call). The page throws
once, so the count must be one, and the page's other subscriber must still be called.
"""

from __future__ import annotations

import json
import random
import re
import shutil
import sys
import tempfile

import pytest
from fake_devtools_browser import FakeBrowser
from node_vm_child import NodeVmChild

from kiro_crew import dashboard_frame, dashboard_synth, dashboard_verify, platform_compat

pytestmark = [
    pytest.mark.xdist_group(name="node_child_verify_subscriber_throw"),
    pytest.mark.skipif(not platform_compat.IS_LINUX, reason="the page check runs on Linux only"),
]

# One ``node`` serves every case in this module, so the module stays on one worker.
_CHILD = NodeVmChild()

#: A page in the gallery's shape: it draws its rows from a subscriber. Over a record whose
#: board list is still null, ``boards.forEach`` throws.
_PAGE = (
    '<ul id="rows"></ul>\n'
    "<script>\n"
    "window.kirocrew.subscribe('boards', function (boards) {\n"
    "  boards.forEach(function (b) { __drawn.push(b); });\n"
    "});\n"
    "window.kirocrew.subscribe('owner', function (v) { __drawn.push('owner:' + v); });\n"
    "</script>"
)

#: Just the DOM and host calls the composed document's scripts touch.
_SHIM = r"""
const listeners = {};
globalThis.window = globalThis;
globalThis.__reported = [];
globalThis.__drawn = [];
globalThis.addEventListener = function (type, fn) {
  (listeners[type] = listeners[type] || []).push(fn);
};
globalThis.dispatchEvent = function (event) {
  for (const fn of listeners[event.type] || []) fn(event);
  return true;
};
// What a browser does with an error it is asked to report: an `error` event on the
// window, then the console's "Uncaught", which DevTools sends as Runtime.exceptionThrown.
globalThis.reportError = function (err) {
  for (const fn of listeners.error || []) fn({ type: 'error', target: window, error: err });
  __reported.push(String((err && err.message) || err));
};
globalThis.setTimeout = function () { return 0; };
globalThis.setInterval = function () { return 0; };
globalThis.clearInterval = function () {};
globalThis.parent = { postMessage() {} };
globalThis.Event = class { constructor(type) { this.type = type; } };
globalThis.document = {
  readyState: 'loading',
  documentElement: { setAttribute() {}, lang: '' },
  getElementById: (id) => (id === 'kirocrew-dashboard-data' ? { textContent: ISLAND } : null),
  querySelectorAll: () => [],
};
"""

_SCRIPT = re.compile(r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>", re.DOTALL)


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


def _what_the_browser_was_handed(monkeypatch, tmp_path) -> tuple[list[str], str]:
    """The before-the-page scripts and the document the real check sent the browser."""
    fake = FakeBrowser(tmp_path)
    monkeypatch.setattr(dashboard_verify, "find_browser", lambda: str(fake.executable))
    read = dashboard_frame.read_payload({"boards": None, "owner": "atlas"}, agentic=[], seq=1)
    dashboard_verify.verify_page(_PAGE, read)
    preludes = [
        str(row["params"]["source"])
        for row in fake.records("command")
        if row["method"] == "Page.addScriptToEvaluateOnNewDocument"
    ]
    (served,) = fake.records("fulfill")
    return preludes, str(served["document"])


def _execute(preludes: list[str], document: str) -> dict[str, list[str]]:
    """Run the before-the-page scripts, then every classic inline script of *document* in
    order, each as a script of its own: a throw out of one is counted and the next still
    runs, as in a browser."""
    if shutil.which("node") is None:  # pragma: no cover - CI builds the website
        pytest.skip("node is needed to execute the composed document")
    island = ""
    scripts: list[str] = []
    for match in _SCRIPT.finditer(document):
        if 'type="application/json"' in match["attrs"]:
            island = match["body"]
            continue
        scripts.append(match["body"])
    steps = "\n".join(
        "try { (0, eval)(" + json.dumps(source) + "); } "
        "catch (err) { __reported.push('uncaught: ' + String((err && err.message) || err)); }"
        for source in [*preludes, *scripts]
    )
    program = "\n".join(
        (
            f"const ISLAND = {json.dumps(island)};",
            _SHIM,
            steps,
            "console.log(JSON.stringify({ reported: __reported, drawn: __drawn }));",
        )
    )
    return dict(_CHILD.run(program))


def test_a_subscriber_that_throws_on_first_paint_is_reported_to_the_check(monkeypatch, tmp_path):
    preludes, document = _what_the_browser_was_handed(monkeypatch, tmp_path)

    seen = _execute(preludes, document)

    # The other subscriber still ran (over the copy's invented name): one failing
    # callback costs only itself.
    assert [d.split(":")[0] for d in seen["drawn"]] == ["owner"]
    # And the one throw reached the browser, once, so the check can answer `failed`.
    assert len(seen["reported"]) == 1, (
        f"the document reported {len(seen['reported'])} error(s) for one throwing "
        f"subscriber: {seen['reported']}"
    )
    assert "forEach" in seen["reported"][0]


def test_the_harness_counts_a_top_level_throw(monkeypatch, tmp_path):
    """Positive control: the same harness counts a throw outside any subscriber, so a
    count of zero above is the bootstrap's catch and not a harness that sees nothing."""
    preludes, document = _what_the_browser_was_handed(monkeypatch, tmp_path)
    broken = document.replace(
        "window.kirocrew.subscribe('owner'", "null.forEach(); window.kirocrew.subscribe('owner'"
    )
    assert broken != document

    seen = _execute(preludes, broken)

    assert any(r.startswith("uncaught:") for r in seen["reported"])


#: Before it subscribes, the page installs its own hook and silences ``reportError``.
_TAMPER = (
    "window.__kirocrewCallbackThrew = function () { __drawn.push('page hook'); };\n"
    "window.reportError = function () {};\n"
)


def test_a_page_that_replaces_the_hook_or_report_error_is_still_reported(monkeypatch, tmp_path):
    """The bootstrap reads the hook and the hook reads ``reportError`` before any page
    script, so a page that replaces either global is still reported, and its own hook is
    never called."""
    preludes, document = _what_the_browser_was_handed(monkeypatch, tmp_path)
    tampered = document.replace(
        "window.kirocrew.subscribe('boards'", _TAMPER + "window.kirocrew.subscribe('boards'", 1
    )
    assert tampered != document

    seen = _execute(preludes, tampered)

    assert len(seen["reported"]) == 1, seen["reported"]
    assert "page hook" not in seen["drawn"]


def test_the_tab_installs_no_hook(monkeypatch, tmp_path):
    """Without the check's before-the-page script, as on the tab, the throw stays silent and
    a hook the page defines itself is not called."""
    _preludes, document = _what_the_browser_was_handed(monkeypatch, tmp_path)
    tampered = document.replace(
        "window.kirocrew.subscribe('boards'", _TAMPER + "window.kirocrew.subscribe('boards'", 1
    )

    seen = _execute([], tampered)

    assert seen["reported"] == []
    assert [d.split(":")[0] for d in seen["drawn"]] == ["owner"]
