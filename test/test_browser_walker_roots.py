"""What a secret field holds across a shadow root, a slot, a frame and an id, by consumer.

Every reader and guard asks one walk up the tree the page draws (``holds`` in
``snapshot_walker.js``), and the desktop overlay has a copy of it. Each row is a page where
that walk has to cross a boundary, with one column for each consumer, in a real headless
Chromium. The browser is pinned as in ``test_browser_walker_shadow.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from test_browser_walker_held_frames import SECRET, _drawn, _Tab, _tab, _url, ports  # noqa: F401
from test_browser_walker_secret_fields import _overlay_namer
from test_browser_walker_shadow import CHROMIUM_ENV

from kiro_crew.browser_harness import ops

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.environ.get(CHROMIUM_ENV), reason=f"{CHROMIUM_ENV} is not set"),
]

FIELD = '<input role="combobox" aria-controls="list" id="@N" aria-label="Field">'
LIST = '<div role="listbox" id="list">'
CHOSEN = f'<div class="t" role="option" aria-selected="true">{SECRET}</div>'
OFFERED = f'<div class="t" role="option">{SECRET}</div>'
OWNED = (
    '<div role="textbox" id="@N" aria-label="Field" aria-owns="part"></div>'
    f'<button class="t" id="part">{SECRET}</button>'
)
FRAME = f'<iframe class="t" title="{SECRET}" width="300" height="80" src="@S"></iframe>'
SELECT = f'<div role="combobox" id="@N" aria-label="Field">{FRAME}</div>'

READERS = ("outline", "read", "pick", "probe", "overlay")
ALL = set(READERS)
#: Row: the page (a ``<template>`` is the open root of the element around it), the frame's
#: host and document if it has one, the readers that show the text while the field has an
#: ordinary name, those that still do when its name is secret, and then whether the
#: replay shows nothing of the element and the screenshot guard counts it.
ROWS: dict[str, tuple[str, str, str, set[str], set[str], bool, bool]] = {
    "chosen in the root of a controlled list": (
        f"{FIELD}{LIST}<template>{CHOSEN}</template></div>",
        *("", ""),
        *(ALL - {"probe"}, set()),
        *(False, False),
    ),
    "offered in the root of a controlled list": (
        f"{FIELD}{LIST}<template>{OFFERED}</template></div>",
        *("", ""),
        *(ALL - {"probe"}, ALL - {"probe"}),
        *(False, False),
    ),
    "chosen in a slot of a controlled list": (
        f"<div><template>{FIELD}{LIST}<slot></slot></div></template>{CHOSEN}</div>",
        *("", ""),
        *(ALL, set()),
        *(False, False),
    ),
    "offered in a slot of a controlled list": (
        f"<div><template>{FIELD}{LIST}<slot></slot></div></template>{OFFERED}</div>",
        *("", ""),
        *(ALL, ALL),
        *(False, False),
    ),
    "selected in a native list the field controls": (
        f'{FIELD}<select id="list" size="3"><option>Other</option>'
        f'<option class="t" selected>{SECRET}</option></select>',
        *("", ""),
        *({"outline", "read", "probe", "overlay"}, set()),
        *(False, False),
    ),
    # `read` stops at the eighth root and says so, the guard counts that stop, and the
    # replay keeps no picture of such a page.
    "owned in the ninth root": (
        "<div><template>" * 9 + OWNED + "</template></div>" * 9,
        *("", ""),
        *({"outline", "pick", "overlay"}, set()),
        *(True, True),
    ),
    "a frame with an offered choice in a combobox": (
        SELECT,
        *("top", OFFERED),
        *(ALL, set()),
        *(True, True),
    ),
    "a frame with a chosen choice in a combobox": (
        SELECT,
        *("top", CHOSEN),
        *(ALL, set()),
        *(True, True),
    ),
    # `read` enters no cross-site frame.
    "a cross-site frame in a root": (
        f'<div><template><div contenteditable="true" id="@N">{FRAME}</div></template></div>',
        *("localhost", CHOSEN),
        *({"outline", "pick", "overlay"}, set()),
        *(True, True),
    ),
}

#: Makes each template the open root of its parent, outermost first, and keeps the roots.
ROOTS = """<script>const roots = [document];
for (const root of roots) for (const template of root.querySelectorAll("template")) {
  const shadow = template.parentNode.attachShadow({ mode: "open" });
  shadow.append(template.content); template.remove(); roots.push(shadow);
}</script>"""
TARGET = """(() => { const found = (root) => { for (const el of root.querySelectorAll("*")) {
  if (el.classList.contains("t")) return el;
  const in_ = el.shadowRoot && found(el.shadowRoot); if (in_) return in_; } return null; };
  return found(document); })()"""


async def _consumers(tab: _Tab, monkeypatch: Any) -> tuple[set[str], bool, bool]:
    box = await tab.js(
        f"(() => {{ const b = {TARGET}.getBoundingClientRect(); return [b.x, b.y, b.width, b.height]; }})()"
    )
    probe = {"read": [{"name": "p", "sel": ".t", "prop": "text"}]}
    title = {"read": [{"name": "p", "sel": ".t", "prop": "attr:title"}]}
    said = {
        "outline": await ops.run_op("snapshot", {}, tab.ctx),
        "read": await ops.run_op("read", {}, tab.ctx),
        "pick": await ops._page(tab.ctx, "pick", box[0] + box[2] / 2, box[1] + box[3] / 2),
        "probe": [await ops._page(tab.ctx, "observe", ask) for ask in (probe, title)],
        "overlay": await tab.js(f"({_overlay_namer()})({TARGET})"),
    }
    assert set(said) == ALL
    rects = (await _drawn(tab, "page", monkeypatch, kept=False))["replay"]
    painted = any(
        r[0] <= box[0]
        and r[1] <= box[1]
        and r[0] + r[2] >= box[0] + box[2]
        and r[1] + r[3] >= box[1] + box[3]
        for r in rects
    )
    counted = await ops._page(tab.ctx, "secretValues") > 0
    return {name for name, answer in said.items() if SECRET in json.dumps(answer)}, painted, counted


@pytest.mark.parametrize("row", ROWS)
async def test_every_consumer_follows_the_field_across_the_boundary(
    tmp_path: Path, ports: tuple[int, int], row: str, monkeypatch: Any  # noqa: F811
) -> None:
    html, host, inner, plain, secret, painted, counted = ROWS[row]
    async with _tab(tmp_path) as tab:
        got = {}
        for name in ("row", "otp"):
            page = html.replace("@N", name).replace("@S", _url(ports, host, inner) if host else "")
            await tab.open(_url(ports, "top", page + ROOTS), int(host == "localhost"))
            got[name] = await _consumers(tab, monkeypatch)
        assert got["row"][0] == plain
        assert got["otp"] == (secret, painted, counted)


async def test_what_is_typed_in_a_combobox_of_an_editor_is_no_choice_it_offers(
    tmp_path: Path, ports: tuple[int, int], monkeypatch: Any  # noqa: F811
) -> None:
    """The combobox takes its editability from the editor around it."""
    choice = f'<div role="combobox" id="otp"><span class="t" role="option">{SECRET}</span></div>'
    async with _tab(tmp_path) as tab:
        for editor, leaves in (("div contenteditable", True), ("div", False)):
            html = f"<{editor}>{choice}</div>"
            await tab.open(_url(ports, "top", html), 0)
            said, _painted, _counted = await _consumers(tab, monkeypatch)
            assert not said if leaves else {"read", "pick", "overlay"} <= said, (editor, said)


NESTED = "<template><input></template>"


async def test_a_pick_on_the_host_of_a_secret_field_does_not_read_its_label(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        for name, inner in (("row", "<input>"), ("otp", "<input>"), ("otp", f"<p>{NESTED}</p>")):
            host = f'<div id="{name}" aria-label="{SECRET}" style="padding:40px"><template>{inner}</template></div>'
            await tab.open(_url(ports, "top", host + ROOTS), 0)
            out = await ops._page(tab.ctx, "pick", 60, 20)
            assert (out.get("text"), out.get("code")) == (
                (SECRET, None) if name == "row" else (None, "password_field")
            )


async def test_a_form_whose_controls_are_named_like_a_shadow_root_stops_no_reader(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """A form gives its controls by name, and a list of them for a name used twice."""
    named = '<form><input name="shadowRoot"><input name="shadowRoot"></form>'
    async with _tab(tmp_path) as tab:
        await tab.open(
            _url(ports, "top", f"{named}{OWNED.replace('@N', 'otp')}<button>Go</button>"), 0
        )
        outline = await ops.run_op("snapshot", {}, tab.ctx)
        read = await ops.run_op("read", {}, tab.ctx)
        assert "partial" not in outline and "Go" in outline["snapshot"]
        assert read["ok"] and "Go" in read["content"]
        assert SECRET not in json.dumps([outline, read])
        assert (await tab.js(f"({_overlay_namer()})(document.querySelector('.t'))")) == ""


BOXES = {
    '<input type="checkbox" role="switch" checked aria-label="Box">': (True, "true"),
    '<input type="checkbox" role="switch" aria-label="Box">': (False, "false"),
    '<input type="checkbox" role="switch" aria-checked="true" aria-label="Box">': (
        False,
        "false",
    ),
    '<input type="checkbox" checked aria-label="Box">': (True, "true"),
    '<div role="checkbox" tabindex="0" aria-checked="true">Box</div>': (True, "true"),
    '<div role="switch" tabindex="0" aria-checked="true">Box</div>': (True, "true"),
    '<input type="button" role="switch" aria-checked="true" value="Box">': (True, "true"),
    '<div role="switch" tabindex="0" aria-checked="false">Box</div>': (
        False,
        "false",
    ),
}


@pytest.mark.parametrize("html", BOXES)
async def test_a_switch_that_is_on_says_so(
    tmp_path: Path, ports: tuple[int, int], html: str  # noqa: F811
) -> None:
    """A native check box with the role of a switch read as off, whatever it was."""
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", html), 0)
        [line] = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"].splitlines()
        [row] = (await ops._page(tab.ctx, "observe", {"table": True}))["elements"]
        assert ("[checked]" in line, row.get("checked")) == BOXES[html], line
