"""A scripts-off Dashboard page marks Bot-written cells the way the bootstrap does.

``dashboard_frame`` promises that "a number the crewmate asserted and a number the log
recorded are different kinds of claim", so the bootstrap's ``fill`` sets
``data-dashboard-agentic="true"`` on every bound cell of an agentic field it fills, and
the host CSS underlines it. A page served with ``scripts: false`` runs no bootstrap:
:func:`~kiro_crew.dashboard_frame.fill_bindings_as_text` fills its cells instead, and
it has to carry the same mark, as it already carries the "not current" one.

Counted, not timed: the number of cells marked agentic on each path, for one read.
"""

from __future__ import annotations

import json
import re
import shutil

import pytest
from node_vm_child import NodeVmChild

from kiro_crew import dashboard_frame

# One ``node`` serves every case in this module, so the module stays on one worker.
pytestmark = pytest.mark.xdist_group(name="node_child_dashboard_frame_static_agentic_mark")
_NODE = NodeVmChild()


@pytest.fixture(scope="module", autouse=True)
def _node_child():
    """Always reap the module's one ``node``."""
    try:
        yield
    finally:
        _NODE.close()


#: One Bot-written field and two fold fields, one of which did not resolve.
PAGE = (
    '<p data-dashboard-field="verdict">-</p>'
    '<p data-dashboard-field="boards">-</p>'
    '<p data-dashboard-field="owner">-</p>'
)


def _read() -> dict:
    return dashboard_frame.read_payload(
        {"verdict": "ship it", "boards": 3},
        agentic=["verdict"],
        missing=["owner"],
    )


def _agentic_cells(html: str) -> list[str]:
    """The binding names of the cells *html* marks agentic."""
    return [
        m.group(1)
        for m in re.finditer(r'<p data-dashboard-field="([^"]+)"([^>]*)>', html)
        if 'data-dashboard-agentic="true"' in m.group(2)
    ]


#: The DOM the bootstrap's ``fill`` touches: a query for the bound cells, their
#: attributes and their text. It records; it does not interpret.
_SHIM = r"""
function Cell(name) {
  this.attrs = { 'data-dashboard-field': name };
  this.textContent = '-';
}
Cell.prototype.getAttribute = function (k) { return k in this.attrs ? this.attrs[k] : null; };
Cell.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); };
Cell.prototype.removeAttribute = function (k) { delete this.attrs[k]; };
const nodes = NAMES.map((n) => new Cell(n));
globalThis.addEventListener = () => {};
globalThis.parent = { postMessage() {} };
globalThis.document = {
  readyState: 'complete',
  documentElement: { lang: '' },
  getElementById: (id) => (id === 'kirocrew-dashboard-data' ? { textContent: ISLAND } : null),
  querySelectorAll: () => nodes,
};
globalThis.window = globalThis;
"""


def _bootstrap_agentic_cells(read: dict, names: list[str]) -> list[str]:
    program = "\n".join(
        (
            f"const ISLAND = {json.dumps(json.dumps(read))};",
            f"const NAMES = {json.dumps(names)};",
            _SHIM,
            dashboard_frame._BOOTSTRAP_JS,
            "console.log(JSON.stringify(nodes.filter((c) =>"
            " c.attrs['data-dashboard-agentic'] === 'true').map((c) =>"
            " c.attrs['data-dashboard-field'])));",
        )
    )
    return list(_NODE.run(program))


def test_the_bootstrap_marks_the_bot_written_cell() -> None:
    """The reference: the scripted page marks exactly the one agentic cell it filled."""
    if shutil.which("node") is None:  # pragma: no cover - CI builds the website
        pytest.skip("node is needed to execute the frame bootstrap")
    assert _bootstrap_agentic_cells(_read(), ["verdict", "boards", "owner"]) == ["verdict"]


def test_the_scripts_off_fill_marks_the_bot_written_cell() -> None:
    """The same read on a page served without script marks the same one cell."""
    out = dashboard_frame.fill_bindings_as_text(PAGE, _read())
    assert ">ship it<" in out and ">3<" in out
    assert _agentic_cells(out) == ["verdict"]
    assert out.startswith(
        '<p data-dashboard-field="verdict" data-dashboard-agentic="true">ship it</p>'
    )


def test_a_missing_agentic_cell_is_marked_missing_only() -> None:
    """As in the bootstrap, a cell named in ``missing`` gets the "not current" mark and
    is left without the agentic one: it shows no value the Bot asserted."""
    read = dashboard_frame.read_payload({}, agentic=["verdict"], missing=["verdict"])
    out = dashboard_frame.fill_bindings_as_text('<p data-dashboard-field="verdict">-</p>', read)
    assert 'data-dashboard-missing="true"' in out
    assert _agentic_cells(out) == []


def test_the_host_owns_the_agentic_mark_on_a_filled_cell() -> None:
    """As the bootstrap's ``setAttribute`` / ``removeAttribute`` leave it: one host mark on
    the Bot-written cell whatever the page wrote there, and none on a fold cell."""
    page = (
        "<p data-dashboard-field=\"verdict\" DATA-DASHBOARD-AGENTIC='false'>-</p>"
        '<p data-dashboard-agentic data-dashboard-field="boards">-</p>'
    )
    out = dashboard_frame.fill_bindings_as_text(page, _read())
    # The white space around a dropped attribute stays; a tokenizer reads it as a gap.
    assert re.sub(r"\s+", " ", out) == (
        '<p data-dashboard-field="verdict" data-dashboard-agentic="true">ship it</p>'
        '<p data-dashboard-field="boards">3</p>'
    )
