"""A code in an editable box, or in a field that a closed component draws, stays with the person.

The copy keys, the screenshot, the decision hooks' capture, the turn replay and every reader
are asked of the same pages, in a real headless Chromium pinned as in
``test_browser_walker_shadow.py`` (``KIROCREW_TEST_CHROMIUM``). Each page is asked again with an
ordinary name on the box, and with nothing in it: then everything works as on any page.
"""

from __future__ import annotations

import dataclasses
import json
import os
from html import escape
from pathlib import Path
from typing import Any

import pytest
from test_browser_walker_held_frames import (  # noqa: F401
    _drawn,
    _Tab,
    _tab,
    _url,
    ports,
)
from test_browser_walker_shadow import CHROMIUM_ENV

from kiro_crew.browser_harness import decide, frame_check, ops, screencast
from kiro_crew.testing.wait import async_wait_until

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.environ.get(CHROMIUM_ENV), reason=f"{CHROMIUM_ENV} is not set"),
]

SECRET = "493021"

#: Makes each template the root of its parent, outermost first: its ``data-mode``, or open.
ROOTS = """<script>const roots = [document];
for (const root of roots) for (const template of root.querySelectorAll("template")) {
  const shadow = template.parentNode.attachShadow({ mode: template.dataset.mode || "open" });
  shadow.append(template.content); template.remove(); roots.push(shadow);
}</script>"""
SHUT = '<template data-mode="closed">'

#: An editable box the walker reaches: @N is its name, * what is in it.
OPEN = {
    "an editable box": '<div class="b" contenteditable id="@N">*</div>',
    "plain text only": '<div class="b" contenteditable="plaintext-only" id="@N">*</div>',
    "named by its autocomplete": '<div class="b" contenteditable autocomplete="@N">*</div>',
    "a role": '<div class="b" role="textbox" tabindex="0" id="@N">*</div>',
    "a text deeper in it": '<div class="b" contenteditable id="@N"><p><b>*</b></p></div>',
    "named by the component around it": '<x-otp id="@N"><div class="b" contenteditable>*</div></x-otp>',
    "in an open root": '<x-a><template><div class="b" contenteditable id="@N">*</div></template></x-a>',
    "a text in its slot": '<x-a><template><div class="b" role="textbox" tabindex="0" id="@N"><slot></slot></div></template>*</x-a>',
    "a box with no size of its own": '<div class="b" style="display:contents" role="textbox" id="@N">*</div>',
    "a text past its edge, in its slot": '<x-a style="white-space:nowrap"><template><div class="b" role="textbox" tabindex="0" id="@N" style="width:4px;height:4px"><slot></slot></div></template>*</x-a>',
    "a text in its root, with no size of its own": '<x-b class="b" role="textbox" id="@N" style="display:contents"><template><b>*</b></template></x-b>',
    "a box that the code field owns": '<div role="textbox" id="@N" aria-owns="part"></div><div class="b" contenteditable id="part">*</div>',
    "a text past its edge": '<div class="b" contenteditable id="@N" style="width:4px;height:4px;white-space:nowrap">*</div>',
}

#: A box or a field that only the browser's own DOM knows to be a secret's. ``t`` is what a
#: reader of the page reaches; a page where it stands in the closed root gives none of it.
CLOSED = {
    "an editable box in a closed root": f'<x-a>{SHUT}<div contenteditable id="@N">*</div></template></x-a>',
    "named by the component of the root": f'<x-otp id="@N">{SHUT}<div contenteditable>*</div></template></x-otp>',
    "a text in a slot of a closed box": f'<x-a>{SHUT}<div role="textbox" id="@N"><slot></slot></div></template><b class="t">*</b></x-a>',
    "a bare text in a slot of a closed box": f'<p class="t"><x-a>{SHUT}<div role="textbox" id="@N"><slot></slot></div></template>*</x-a></p>',
    "a box that draws its text in a closed root": f'<div contenteditable id="@N"><x-a>{SHUT}<b>*</b></template></x-a></div>',
    "an input in a slot of a closed box": f'<x-a>{SHUT}<div role="textbox" id="@N"><slot></slot></div></template><input class="t" value="*"></x-a>',
    "an input in a slot of a closed combobox": f'<x-a>{SHUT}<div role="combobox" id="@N"><slot></slot></div></template><input class="t" value="*"></x-a>',
    "an input in a slot of a closed component": f'<x-a>{SHUT}<x-otp id="@N"><slot></slot></x-otp></template><input class="t" value="*"></x-a>',
    "an input in a named slot": f'<x-a>{SHUT}<x-otp id="@N"><slot name="s"></slot></x-otp></template><input slot="s" class="t" value="*"></x-a>',
    "a text that a closed box owns": f'<x-a>{SHUT}<div role="textbox" id="@N" aria-owns="part"></div><b id="part">*</b></template></x-a>',
    "a text that a closed box has as active": f'<x-a>{SHUT}<div role="textbox" id="@N" aria-activedescendant="part"></div><b id="part">*</b></template></x-a>',
    "a choice that a closed box has as active": f'<x-a>{SHUT}<div role="textbox" id="@N" aria-activedescendant="o"></div><div role="listbox"><i role="option" id="o">*</i></div></template></x-a>',
    "a choice taken in a list that a closed box controls": f'<x-a>{SHUT}<div role="textbox" id="@N" aria-controls="part"></div><div role="listbox" id="part"><i role="option" aria-selected="true">*</i></div></template></x-a>',
    "a choice taken in an owned list with more than one role": f'<x-a>{SHUT}<div role="textbox" id="@N" aria-owns="part"></div><div role="listbox group" id="part"><i role="option listitem" aria-selected="true">*</i></div></template></x-a>',
    "a closed combobox edited with what is around it": f'<x-a>{SHUT}<div contenteditable><div role="combobox" id="@N">*</div></div></template></x-a>',
    "a slot in a slot": f'<x-a>{SHUT}<x-m>{SHUT}<x-otp id="@N"><slot></slot></x-otp></template><slot></slot></x-m></template><input class="t" value="*"></x-a>',
}

AROUND = '<style>body{{margin:0}}</style><a href="#x" id="link">Help</a><input id="note" value="mine"><input type="range" id="level">{0}'


def _page(shape: str, name: str, text: str) -> str:
    return AROUND.format(shape.replace("@N", name).replace("*", text)) + ROOTS


def _keys(tab: _Tab, shots: Path) -> list[str]:
    """Keep *tab*'s keys and pictures from the page, and give the list of what was let through.
    What is kept of a picture goes to *shots*."""
    sent: list[str] = []
    tab.ctx = dataclasses.replace(tab.ctx, screenshot_dir=shots)
    helper = tab.ctx.helper

    async def counted(name: str, **kw: Any) -> Any:
        if name == "press_key":
            sent.append(kw["key"])
            return None
        if name == "screenshot":
            sent.append("screenshot")
            Path(kw["path"]).write_bytes(b"png")
            return None
        return await helper(name, **kw)

    tab.ctx.helper = counted
    return sent


async def _copies(tab: _Tab, blind: bool = False) -> bool:
    """Whether the keys that select and copy go through from where focus is now."""
    said = [
        (await ops.run_op("press_key", {"key": key, "modifiers": [by]}, tab.ctx)).get("code")
        for key, by in (("a", "ctrl"), ("c", "ctrl"), ("c", "meta"), ("End", "shift"))
    ]
    assert said in ([None] * 4, ["secret_field"] * 4), said
    # These leave the field or the page as it is, whatever the page holds. Where the walker is
    # *blind* to the field, no key with a modifier goes through, as for any field in a closed root.
    for args in ({},) if blind else ({}, {"modifiers": ["shift"]}):
        assert (await ops.run_op("press_key", {"key": "Tab", **args}, tab.ctx))["ok"] is True
    return said[0] is None


BOX = """(() => { const find = (root) => { for (const el of root.querySelectorAll("*")) {
  if (el.classList.contains("b")) return el;
  const inner = el.shadowRoot && find(el.shadowRoot); if (inner) return inner; } return null; };
  return find(document); })()"""
#: What is drawn of the box's text, in page pixels.
INK = f"""(() => {{ const r = document.createRange(), el = {BOX};
  const slot = el.querySelector("slot"), text = slot ? slot.assignedNodes()[0] : el.shadowRoot || el;
  slot ? r.selectNode(text) : r.selectNodeContents(text);
  const b = r.getBoundingClientRect(); return [b.x, b.y, b.width, b.height]; }})()"""


@pytest.mark.parametrize("shape", OPEN)
async def test_a_code_in_an_editable_box_is_not_copied_pictured_or_replayed(
    tmp_path: Path, ports: tuple[int, int], shape: str, monkeypatch: Any  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        sent = _keys(tab, tmp_path)
        for name, text, held in (
            ("otp", SECRET, True),
            ("note2", SECRET, False),
            ("otp", "", False),
            ("otp", "&#8203;<br>", False),
        ):
            row = (name, text)
            await tab.open(_url(ports, "top", _page(OPEN[shape], name, text)), 0)
            copied = {}
            focused = await tab.js(
                f"{BOX}.focus(), !!document.activeElement && document.activeElement !== document.body"
            )
            copied["the box"] = await _copies(tab)
            await tab.js("document.activeElement.blur()")
            copied["the page"] = await _copies(tab)
            await tab.js("document.querySelector('#link').focus()")
            copied["a link"] = await _copies(tab)
            assert copied == dict.fromkeys(copied, not held), (row, focused)
            # A slider has no text of its own to keep them to.
            await tab.js("document.querySelector('#level').focus()")
            assert await _copies(tab) is not held, row
            # A text field keeps these keys to its own text.
            await tab.js("document.querySelector('#note').focus()")
            assert await _copies(tab) is True, row
            sent.clear()
            shot = await ops.run_op("screenshot", {}, tab.ctx)
            assert shot.get("code") == ("secret_value_on_page" if held else None), (row, shot)
            assert ("screenshot" in sent) is not held
            assert await decide._may_capture(tab.ctx) is not held, row
            drawn = (await _drawn(tab, "page", monkeypatch))["replay"]
            # A box that another one owns is painted once for each.
            assert len(drawn) == int(held) * (1 + ("aria-owns" in OPEN[shape])), (row, drawn)
            if held:
                x, y, width, height = await tab.js(INK)
                for box in drawn:
                    assert width > 0 and box[0] <= x + 1 and box[1] <= y + 1, (row, box)
                    assert box[0] + box[2] >= x + width - 1 and box[1] + box[3] >= y + height - 1


async def test_a_list_to_choose_from_and_a_button_take_keys_and_pictures(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """A page that lists currencies calls them tokens: nothing is typed there."""
    ordinary = (
        '<div role="combobox" id="token-select" tabindex="0">USDC</div>',
        '<i id="token-note" tabindex="0">Pick one</i><select role="combobox" id="token"><option>USDC</option></select>',
        '<div role="listbox" id="token"><div role="option">USDC</div></div>',
        '<i id="token-note" tabindex="0">Pick one</i><select id="token"><option>USDC</option></select>',
        '<div role="listbox" id="t"><div role="option" aria-selected="true" tabindex="0" id="token">USDC</div></div>',
        '<div role="listbox" name="token"><div role="option" aria-selected="true" tabindex="0" id="token-usdc">USDC</div></div>',
        # An empty box: its hint is hidden, or stands where the component draws nothing.
        '<div contenteditable id="otp"><i style="display:none">Wrong code</i></div>',
        '<x-otp contenteditable id="otp">Enter the code<template><b></b></template></x-otp>'
        + ROOTS,
        '<button id="otp-resend">Send a new code</button>',
        '<div id="otp-help">We sent a code</div>',
        '<div contenteditable><p id="token">A word</p></div>',
    )
    async with _tab(tmp_path) as tab:
        _keys(tab, tmp_path)
        for html in ordinary:
            await tab.open(_url(ports, "top", AROUND.format(html)), 0)
            await tab.js("(document.querySelector('[id^=token],[id^=otp]')).focus()")
            assert await _copies(tab), html
            shot = await ops.run_op("screenshot", {}, tab.ctx)
            assert shot.get("ok") is True, (html, shot)


async def test_a_code_that_a_box_owns_from_elsewhere_is_kept_like_one_in_it(
    tmp_path: Path, ports: tuple[int, int], monkeypatch: Any  # noqa: F811
) -> None:
    """Every reader asks it: the page's text, the keys, the picture, the capture, the replay."""
    owner = '<div role="textbox" tabindex="0" id="@N" aria-owns="part"></div>'
    words = '<p>Between them</p><div contenteditable class="b"><b id="part">*</b></div>'
    at = (
        "(() => { const b = document.querySelector('#part').getBoundingClientRect();"
        " return [b.x, b.y, b.width, b.height]; })()"
    )
    async with _tab(tmp_path) as tab:
        _keys(tab, tmp_path)
        for name, held in (("otp", True), ("note2", False)):
            await tab.open(_url(ports, "top", _page(owner + words, name, SECRET)), 0)
            read = (await ops.run_op("read", {}, tab.ctx))["content"]
            assert (SECRET in read) is not held and "Between" in read
            for focus in ("#link", ".b"):
                await tab.js(f"document.querySelector('{focus}').focus()")
                assert await _copies(tab) is not held, focus
            shot = await ops.run_op("screenshot", {}, tab.ctx)
            assert shot.get("code") == ("secret_value_on_page" if held else None), shot
            assert await decide._may_capture(tab.ctx) is not held
            drawn = (await _drawn(tab, "page", monkeypatch))["replay"]
            x, y, width, height = await tab.js(at)
            covered = [
                b
                for b in drawn
                if b[0] <= x + 1
                and b[1] <= y + 1
                and b[0] + b[2] >= x + width - 1
                and b[1] + b[3] >= y + height - 1
            ]
            assert width > 0 and bool(covered) is held, drawn
        # Suggestions that a search for a token offers are no text of it.
        offer = '<div role="listbox" id="part"><div role="option">USDC</div></div>'
        await tab.open(_url(ports, "top", _page(owner + offer, "token", "")), 0)
        assert await _copies(tab)
        assert (await ops.run_op("screenshot", {}, tab.ctx)).get("ok") is True
        several = offer.replace("listbox", "listbox group").replace("option", "option listitem")
        controls = owner.replace("owns", "controls")
        for html in (owner + several, controls + offer, controls + '<b id="part">USDC</b>'):
            await tab.open(_url(ports, "top", _page(html, "token", "")), 0)
            assert await _copies(tab), html
            assert (await ops.run_op("screenshot", {}, tab.ctx)).get("ok") is True, html
        # One that is chosen or active is what the box holds.
        taken = ('option" aria-selected="true', 'option listitem" aria-selected="true')
        chosen, many = (offer.replace("USDC", SECRET).replace("option", how) for how in taken)
        active = owner.replace('owns="part', 'activedescendant="o')
        noted = offer.replace("USDC", SECRET).replace("option", 'option" id="o')
        for html in (
            owner + chosen,
            owner + many.replace("listbox", "listbox group"),
            controls + chosen,
            active + noted,
            active + f'<b id="o">{SECRET}</b>',
        ):
            await tab.open(_url(ports, "top", _page(html, "otp", "")), 0)
            assert not await _copies(tab), html
            shot = await ops.run_op("screenshot", {}, tab.ctx)
            assert shot.get("code") == "secret_value_on_page", (html, shot)
            assert (await _drawn(tab, "page", monkeypatch))["replay"], html


BOXED = '<div role="textbox" id="otp" aria-@A="@T"></div>'
LIST = '<div role="listbox" id="l"@L><div role="@R"@O id="o">*</div></div>'
CHOSEN = ' aria-selected="true"'


def _named(by: str, role: str = "option", chosen: str = "", at: str = "l", own: str = "") -> str:
    offer = LIST.replace("@L", own).replace("@R", role).replace("@O", chosen)
    return BOXED.replace("@A", by).replace("@T", at) + offer


#: What an empty box names, and whether the text there is its value.
NAMED = {
    "a choice offered": (_named("owns"), False),
    "a choice offered by what it controls": (_named("controls"), False),
    "a choice taken": (_named("owns", chosen=CHOSEN), True),
    "a choice taken in what it controls": (_named("controls", chosen=CHOSEN), True),
    "a role after a space": (_named("controls", " option", CHOSEN), True),
    "a role after a space, offered": (_named("owns", " option"), False),
    "a role before another": (_named("owns", "option listitem"), False),
    "a role in capitals": (_named("owns", "OPTION"), False),
    "the list has it as active": (_named("controls", own=' aria-activedescendant="o"'), True),
    "the box has it as active": (_named("activedescendant", at="o"), True),
    "a row taken in a grid": (
        BOXED.replace("@A", "controls").replace("@T", "g")
        + f'<div role="grid" id="g"><div role="row"{CHOSEN}><b>*</b></div></div>',
        True,
    ),
    "a row offered in a grid": (
        BOXED.replace("@A", "controls").replace("@T", "g")
        + '<div role="grid" id="g"><div role="row"><b>*</b></div></div>',
        False,
    ),
    "a choice taken that the list owns": (
        BOXED.replace("@A", "controls").replace("@T", "l")
        + f'<div role="listbox" id="l" aria-owns="o"></div><p role="option"{CHOSEN} id="o">*</p>',
        True,
    ),
    "a choice offered that the list owns": (
        BOXED.replace("@A", "owns").replace("@T", "l")
        + '<div role="listbox" id="l" aria-owns="o"></div><p role="option" id="o">*</p>',
        False,
    ),
    "a choice offered that draws its own words": (
        BOXED.replace("@A", "owns").replace("@T", "l")
        + '<div role="listbox" id="l"><div role="option"><template><b>*</b></template></div></div>',
        False,
    ),
    "a form that hides what it is": (
        BOXED.replace("@A", "owns").replace("@T", "d")
        + '<form id="d"><button name="nodeType"></button><button name="ownerDocument"></button>*</form>',
        True,
    ),
    "a role the browser does not know": (_named("owns", "x-item option"), False),
    "a field to search in the list": (
        BOXED.replace("@A", "owns").replace("@T", "l")
        + '<div role="listbox" id="l"><input><div role="option">*</div></div>',
        False,
    ),
    "a field it controls has it as active": (
        BOXED.replace("@A", "controls").replace("@T", "f")
        + '<input id="f" aria-activedescendant="o"><div role="listbox"><p role="option" id="o">*</p></div>',
        True,
    ),
    "a filter of the grid it controls": (
        BOXED.replace("@A", "controls").replace("@T", "g")
        + '<div role="grid" id="g"><button aria-controls="l">All</button></div>'
        + f'<div role="listbox" id="l"><p role="option"{CHOSEN}>*</p></div>',
        False,
    ),
    "the first of two with one id": (
        BOXED.replace("@A", "owns").replace("@T", "d") + '<b id="d"></b><p id="d">*</p>',
        False,
    ),
    "the first of two with one id, filled": (
        BOXED.replace("@A", "owns").replace("@T", "d") + '<b id="d">*</b><p id="d"></p>',
        True,
    ),
    "one in the other, with one id": (
        BOXED.replace("@A", "owns").replace("@T", "d") + '<p id="d">*<b id="d"></b></p>',
        True,
    ),
}


@pytest.mark.parametrize("shape", NAMED)
async def test_open_and_closed_components_give_one_answer(
    tmp_path: Path, ports: tuple[int, int], shape: str  # noqa: F811
) -> None:
    """The page script reads an open root, the browser's own DOM is read for a closed one."""
    html, held = NAMED[shape]
    async with _tab(tmp_path) as tab:
        _keys(tab, tmp_path)
        for root, code in (
            (html, "secret_value_on_page"),
            (f"<x-a><template>{html}</template></x-a>", "secret_value_on_page"),
            (f"<x-a>{SHUT}{html}</template></x-a>", "secret_field_on_page"),
        ):
            await tab.open(_url(ports, "top", _page(root, "", SECRET)), 0)
            shot = await ops.run_op("screenshot", {}, tab.ctx)
            assert shot.get("code") == (code if held else None), (root, shot)
            await tab.js("document.querySelector('#link').focus()")
            said = await ops.run_op("press_key", {"key": "c", "modifiers": ["ctrl"]}, tab.ctx)
            assert said.get("code") == ("secret_field" if held else None), (root, said)


@pytest.mark.parametrize(
    ("box", "pick", "held"),
    [
        # The browser takes the first option by itself.
        ('role="textbox" id="otp" aria-controls="s"', 0, True),
        # A script or a person takes another: no attribute of the page changes.
        ('role="textbox" id="otp" aria-owns="s"', 1, True),
        # A list that belongs to no secret box is as on any page.
        ('role="textbox" id="note" aria-controls="s"', 1, False),
        ('role="textbox" id="otp"', 1, False),
    ],
)
async def test_a_native_list_of_a_box_in_a_closed_root_counts_as_chosen_from(
    tmp_path: Path, ports: tuple[int, int], box: str, pick: int, held: bool  # noqa: F811
) -> None:
    options = "".join(f"<option>{text}</option>" for text in (SECRET, SECRET[::-1]))
    page = (
        "<x-a></x-a><script>{ const root = document.querySelector('x-a').attachShadow({mode: 'closed'});"
        f'root.innerHTML = `<div {box}></div><select id="s">{options}</select>`;'
        f"root.querySelector('select').selectedIndex = {pick}; }}</script>"
    )
    async with _tab(tmp_path) as tab:
        _keys(tab, tmp_path)
        await tab.open(_url(ports, "top", AROUND.format(page)), 0)
        shot = await ops.run_op("screenshot", {}, tab.ctx)
        assert shot.get("code") == ("secret_field_on_page" if held else None), shot
        await tab.js("document.querySelector('#link').focus()")
        assert await _copies(tab, blind=held) is not held


async def test_keys_go_through_in_a_frame_that_no_outline_has_met(
    tmp_path: Path, ports: tuple[int, int], monkeypatch: Any  # noqa: F811
) -> None:
    """A page can give focus to a frame of its own site before the agent has read anything."""
    field = '<input value="mine" autofocus>'
    code = f'<x-a>{SHUT}<div contenteditable id="otp">{SECRET}</div></template></x-a>' + ROOTS
    async with _tab(tmp_path) as tab:
        sent = _keys(tab, tmp_path)
        for inner, goes in ((field, True), (field + code, False)):
            src = _url(
                ports, "port", inner + "<script>document.querySelector('input').focus()</script>"
            )
            await tab.open(_url(ports, "top", f'<iframe id="f" src="{src}"></iframe>'), 0)
            await tab.js("{ f.focus() }", world=False)
            assert not tab.frames.registry.local
            sent.clear()
            said = await ops.run_op("press_key", {"key": "c", "modifiers": ["ctrl"]}, tab.ctx)
            assert (said.get("ok") is True and sent == ["c"]) is goes, said
            assert said.get("code") == (None if goes else "secret_field"), said
            tab.frames.registry.local.clear()
        # One that cannot be read is no reason to let a key through.
        active = {"focused": True, "at": "gone"}
        assert await frame_check.closed_secrets(tab.ctx, active) != 0


async def test_a_closed_editor_in_a_frame_of_another_process_gives_no_copy(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        sent = _keys(tab, tmp_path)
        for name, copied in (("otp", False), ("note2", True)):
            inner = (
                "<div id=h></div><script>const s = h.attachShadow({mode: 'closed'});"
                f"s.innerHTML = '<div contenteditable id={name}>{SECRET}</div>';"
                "s.querySelector('div').focus()</script>"
            )
            src = _url(ports, "localhost", inner)
            await tab.open(_url(ports, "top", f'<iframe id="f" src="{src}"></iframe>'), 1)
            await tab.js("{ f.focus() }", world=False)
            sent.clear()
            said = await ops.run_op("press_key", {"key": "c", "modifiers": ["ctrl"]}, tab.ctx)
            assert (said.get("ok") is True and sent == ["c"]) is copied, said
            assert said.get("code") == (None if copied else "secret_field"), said


async def test_a_mask_that_could_not_place_all_stands_for_no_later_picture(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """What was drawn once more when the picture was taken can be gone by the next question."""
    box = f'<div contenteditable id="otp">{SECRET}</div>'
    page = f'<div id="d" style="-webkit-box-reflect:below">{box}</div>'
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", page), 0)
        stream = screencast.LiveStream(tab.relay, "page", object(), auto_control=False)
        stream.session_id, stream.frames = tab.sid, tab.frames.registry
        said = []
        for turn in range(4):
            if turn == 2:
                await tab.js("document.querySelector('#d').removeAttribute('style')")
            await stream._mask_rects(4_000, 4_000, force=True)
            said.append(stream._mask_ok)
        assert said == [False, False, False, True]


async def test_an_svg_element_named_slot_breaks_no_read(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    drawing = "<svg><slot><text>Art</text></slot></svg>"
    shape = (
        f"<x-a>{SHUT}{drawing}<p><slot></slot></p></template>Words</x-a>"
        f'<div contenteditable id="otp">{drawing}</div>'
    )
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", shape + ROOTS), 0)
        assert (await ops.run_op("snapshot", {}, tab.ctx)).get("snapshot")
        assert "Words" in (await ops.run_op("read", {}, tab.ctx))["content"]
        assert isinstance(await ops._isolated_count(tab.ctx, "secretValues"), int)


async def test_an_editor_beside_something_too_deep_keeps_its_copy_keys(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    deep = "<div><template>" * 10 + "<i>x</i>" + "</template></div>" * 10
    async with _tab(tmp_path) as tab:
        _keys(tab, tmp_path)
        for html, copied in (
            (f'<div class="b" contenteditable>Words</div>{deep}', True),
            (
                f'<div class="b" contenteditable>Words<x-m><template>@me</template></x-m></div>{deep}',
                True,
            ),
            (f'<div class="b" contenteditable>Words{deep}</div>', False),
            # Keys on the page take nothing of a document in a frame.
            (
                f'<button class="b">Go</button><iframe srcdoc="{escape(deep + ROOTS)}"></iframe>',
                True,
            ),
            # What is in the editor, or what it is in, lies too deep to look for a code there.
            (
                "<x-m><template>" * 9
                + f'<div class="b" contenteditable>Words<p contenteditable id="otp">{SECRET}</p></div>'
                + "</template></x-m>" * 9,
                False,
            ),
            (
                f'<x-m><template><div class="b" contenteditable>Words<slot></slot></div></template>{deep}</x-m>',
                False,
            ),
            # As deep as it is looked for, with and without one.
            (
                "<x-m><template>" * 8
                + '<div class="b" contenteditable>Words</div>'
                + "</template></x-m>" * 8,
                True,
            ),
            # A code that a component in the editor draws goes with the editor's text.
            (
                f'<div class="b" contenteditable>Words<x-m><template><div contenteditable id="otp">{SECRET}</div></template></x-m></div>',
                False,
            ),
        ):
            await tab.open(_url(ports, "top", AROUND.format(html) + ROOTS), 0)
            await tab.js(f"{BOX}.focus()")
            assert await _copies(tab) is copied, html[:60]


async def test_an_editor_keeps_its_keys_beside_a_code_and_not_around_one(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    code = f'<div contenteditable id="otp">{SECRET}</div>'
    async with _tab(tmp_path) as tab:
        _keys(tab, tmp_path)
        for html, copied in (
            (f'<div class="b" contenteditable>Words</div>{code}', True),
            (
                f'<div class="b" contenteditable>Words<p contenteditable="false">{code}</p></div>',
                False,
            ),
            # Keys in one document take nothing of another.
            (
                f'<button class="b">Go</button><iframe srcdoc="{code.replace(chr(34), "")}"></iframe>',
                True,
            ),
        ):
            await tab.open(_url(ports, "top", AROUND.format(html)), 0)
            await tab.js(f"{BOX}.focus()")
            assert await _copies(tab) is copied, html


#: Where focus (``b``) can stand in an editor; * is something else in that editor.
IN_EDITOR = {
    "a part that takes focus": '<div contenteditable><p class="b" tabindex="0">One</p>*</div>',
    "a part deeper in it": '<div contenteditable><ul><li><i class="b" tabindex="0">One</i></ul>*</div>',
    "a part of plain text": '<div contenteditable="plaintext-only"><p class="b" tabindex="0">One</p>*</div>',
    "a button": '<div contenteditable><button class="b">One</button>*</div>',
    "a slider": '<div contenteditable><input type="range" class="b">*</div>',
    "an editor in it": '<div contenteditable><p class="b" contenteditable tabindex="0">One</p>*</div>',
    "an editor in a part that is not edited": '<div contenteditable><div contenteditable="false"><p class="b" contenteditable>One</p></div>*</div>',
    "a part that is not edited": '<div contenteditable><p class="b" contenteditable="false" tabindex="0">One</p>*</div>',
    "a part of a component": '<div contenteditable><x-a><template><p class="b" tabindex="0">One</p></template></x-a>*</div>',
    "a part in a slot": '<div contenteditable><x-a><template><slot></slot></template><p class="b" tabindex="0">One</p></x-a>*</div>',
    "the whole document": '<script>document.designMode = "on"</script><p class="b" tabindex="0">One</p>*',
}


@pytest.mark.parametrize("shape", IN_EDITOR)
async def test_focus_on_a_part_of_an_editor_copies_no_code_elsewhere_in_it(
    tmp_path: Path, ports: tuple[int, int], shape: str  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        _keys(tab, tmp_path)
        for name, copied in (("otp", False), ("note2", True)):
            code = f'<div contenteditable id="{name}">{SECRET}</div>'
            html = AROUND.format(IN_EDITOR[shape].replace("*", code)) + ROOTS
            await tab.open(_url(ports, "top", html), 0)
            at = await tab.js(
                f"(() => {{ const b = {BOX}; b.focus(); return b.getRootNode().activeElement === b; }})()"
            )
            assert at is True
            assert await _copies(tab) is copied, name
        if shape in ("a part that takes focus", "an editor in it", "a part in a slot"):
            # A code beside the editor is no part of it.
            code = f'<div contenteditable id="otp">{SECRET}</div>'
            html = AROUND.format(IN_EDITOR[shape].replace("*", "") + code) + ROOTS
            await tab.open(_url(ports, "top", html), 0)
            await tab.js(f"{BOX}.focus()")
            assert await _copies(tab)


@pytest.mark.parametrize("shape", CLOSED)
async def test_what_a_closed_component_draws_as_a_code_reaches_no_reader(
    tmp_path: Path, ports: tuple[int, int], shape: str, monkeypatch: Any  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        _keys(tab, tmp_path)
        for name, held in (("otp", True), ("note2", False)):
            html = _page(CLOSED[shape], name, SECRET)
            await tab.open(_url(ports, "top", html), 0)
            reached = 'class="t"' in CLOSED[shape]
            probe = {"name": "p", "sel": ".t", "prop": "value" if "<input" in html[60:] else "text"}
            said = {
                "snapshot": await ops.run_op("snapshot", {}, tab.ctx),
                "read": await ops.run_op("read", {}, tab.ctx),
                "observe": await ops._page(
                    tab.ctx, "observe", {"table": True, "text": True, "read": [probe]}
                ),
                "cells": await ops._page(tab.ctx, "cells", ".t"),
                "wait": SECRET if await ops._page(tab.ctx, "textPresent", SECRET) else "",
            }
            shown = {reader for reader, answer in said.items() if SECRET in json.dumps(answer)}
            if held:
                assert shown == set(), (shape, shown)
            else:
                assert bool(shown) is reached, (shape, shown)
            shot = await ops.run_op("screenshot", {}, tab.ctx)
            assert shot.get("code") == ("secret_field_on_page" if held else None), shot
            assert await decide._may_capture(tab.ctx) is not held
            await tab.js("document.activeElement.blur()")
            assert await _copies(tab, blind=held) is not held
            # The replay keeps no frame of a page with a field it cannot place.
            drawn = (await _drawn(tab, "page", monkeypatch, kept=not held))["replay"]
            assert drawn == ([[0, 0, 4_000, 1_000_000]] if held else []), drawn


async def test_an_empty_box_in_a_closed_root_takes_keys_and_pictures(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        _keys(tab, tmp_path)
        offers = (
            f'<x-a>{SHUT}<div role="textbox" id="@N" aria-owns="part"></div><div role="{roles[0]}" id="part">'
            f'<i role="{roles[1]}">USDC</i></div></template></x-a>'
            for roles in (("listbox", "option"), ("listbox group", "option listitem"))
        )
        for shape in (*list(CLOSED.values())[:2], *offers):
            await tab.open(_url(ports, "top", _page(shape, "otp", "")), 0)
            assert await _copies(tab), shape
            shot = await ops.run_op("screenshot", {}, tab.ctx)
            assert shot.get("ok") is True, (shape, shot)


@pytest.mark.parametrize("host", ["top", "port", "localhost"])
async def test_a_closed_component_in_a_frame_hides_its_field_there_too(
    tmp_path: Path, ports: tuple[int, int], host: str  # noqa: F811
) -> None:
    """In a frame of the page's own origin, of its site, and of another one."""
    shape = CLOSED["an input in a slot of a closed component"]
    async with _tab(tmp_path) as tab:
        for name, held in (("otp", True), ("note2", False)):
            inner = _url(ports, host, _page(shape, name, SECRET))
            page = _url(ports, "top", f'<iframe width="500" height="200" src="{inner}"></iframe>')
            await tab.open(page, int(host == "localhost"))
            outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
            assert "Help" in outline and "mine" in outline, outline
            assert (SECRET in outline) is not held


async def test_a_component_that_left_the_page_is_let_go(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    shape = CLOSED["an input in a slot of a closed component"].replace("@N", "otp")
    kept = "window[Symbol.for('kc.closed')].size"
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", shape + ROOTS), 0)
        await ops.run_op("snapshot", {}, tab.ctx)
        assert await tab.js(kept) == 1
        await tab.js("document.querySelector('x-a').remove()")
        await ops.run_op("snapshot", {}, tab.ctx)
        assert await tab.js(kept) == 0


async def test_a_field_moved_into_another_slot_is_judged_by_where_it_is_now(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """The roots are kept from the first read on, and what is in them is read anew."""
    shape = (
        f'<x-a>{SHUT}<x-otp id="otp"><slot name="s"></slot></x-otp><p><slot></slot></p></template>'
        f'<input class="t" value="{SECRET}"></x-a>'
    )
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", shape + ROOTS), 0)
        for slot, held in (("", False), ("s", True), ("", False), ("s", True)):
            await tab.js(f"document.querySelector('.t').slot = {json.dumps(slot)}")
            outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
            assert (SECRET in outline) is not held, slot


async def test_an_editor_of_the_whole_document_is_painted_over(
    tmp_path: Path, ports: tuple[int, int], monkeypatch: Any  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        for name, kind, held in (
            ("otp", "contenteditable", True),
            ("note2", "contenteditable", False),
            ("otp", "role", True),
            ("note2", "role", False),
        ):
            await tab.open(_url(ports, "top", f"<p>{SECRET}</p>"), 0)
            value = "textbox" if kind == "role" else ""
            await tab.js(
                f"document.documentElement.id = {json.dumps(name)},"
                f" document.documentElement.setAttribute({json.dumps(kind)}, {json.dumps(value)})"
            )
            drawn = (await _drawn(tab, "page", monkeypatch))["replay"]
            assert len(drawn) == int(held), drawn


async def test_a_field_handed_on_by_an_outer_component_keeps_its_name_among_many(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    others = "<x-o>word</x-o>" * 80
    roots = "<script>for (const x of document.querySelectorAll('x-o')) x.attachShadow({mode: 'closed'}).innerHTML = '<b><slot></slot></b>'</script>"
    shape = CLOSED["a slot in a slot"].replace("@N", "otp").replace("*", SECRET)
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", others + roots + shape + ROOTS), 0)
        outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
        text = (await ops.run_op("read", {}, tab.ctx))["content"]
        assert "textbox" in outline and "word" in text and SECRET not in outline + text


async def test_a_frame_in_a_slot_of_a_closed_code_box_is_kept_from_the_replay(
    tmp_path: Path, ports: tuple[int, int], monkeypatch: Any  # noqa: F811
) -> None:
    shape = f'<x-a>{SHUT}<div role="textbox" id="@N"><slot></slot></div></template>@F</x-a>'
    async with _tab(tmp_path) as tab:
        for name, held in (("otp", True), ("note2", False)):
            frame = f'<iframe width="300" height="60" src="{_url(ports, "top", SECRET)}"></iframe>'
            page = shape.replace("@N", name).replace("@F", frame) + ROOTS
            await tab.open(_url(ports, "top", page), 0)
            drawn = (await _drawn(tab, "page", monkeypatch, kept=not held))["replay"]
            assert drawn == ([[0, 0, 4_000, 1_000_000]] if held else []), drawn
            read = (await ops.run_op("read", {}, tab.ctx))["content"]
            assert (SECRET in read) is not held


#: What draws a field once more, outside its box: around it, or on it.
ONCE_MORE = {
    "nothing": ("", ""),
    "a shadow under a card": ("box-shadow:0 2px 9px #000", "text-shadow:0 1px 1px #fff"),
    "a reflection around it": ("-webkit-box-reflect:below", ""),
    "a reflection of its own": ("", "-webkit-box-reflect:right"),
    "a filter of the page": ("filter:url(#m)", ""),
    "a shadow filter": ("filter:drop-shadow(0 90px 0 #000)", ""),
    "a far shadow of the text": ("", "text-shadow:0 90px #000"),
}


@pytest.mark.parametrize("how", ONCE_MORE)
async def test_a_code_that_is_drawn_once_more_is_in_no_replay(
    tmp_path: Path, ports: tuple[int, int], how: str, monkeypatch: Any  # noqa: F811
) -> None:
    around, own = ONCE_MORE[how]
    kept = how in ("nothing", "a shadow under a card")
    async with _tab(tmp_path) as tab:
        for box in (
            f'<div contenteditable id="@N" style="{own}">{SECRET}</div>',
            f'<div contenteditable id="@N"><p><b style="{own};display:block">{SECRET}</b></p></div>',
            f'<input id="@N" value="{SECRET}" style="{own}">',
            f'<input id="@N" autocomplete="@A" value="{SECRET}" style="{own}">',
            f'<x-a contenteditable id="@N"><template><b style="{own};display:block"><slot></slot></b></template>{SECRET}</x-a>',
        ):
            page = f'<div style="{around}">{box}</div>'
            await tab.open(
                _url(
                    ports, "top", page.replace("@N", "otp").replace("@A", "one-time-code") + ROOTS
                ),
                0,
            )
            drawn = (await _drawn(tab, "page", monkeypatch, kept=kept))["replay"]
            assert len(drawn) == 1 and (drawn == [[0, 0, 4_000, 1_000_000]]) is not kept, drawn
            await tab.open(
                _url(ports, "top", page.replace("@N", "note2").replace("@A", "off") + ROOTS), 0
            )
            assert (await _drawn(tab, "page", monkeypatch))["replay"] == []


async def test_a_form_whose_fields_have_the_names_of_the_dom_ends_the_walk_up_from_a_code(
    tmp_path: Path, ports: tuple[int, int], monkeypatch: Any  # noqa: F811
) -> None:
    fields = "".join(
        f'<input name="{name}">'
        for name in ("parentNode", "assignedSlot", "host", "nodeType", "defaultView", "matches")
    )
    code = f'<input autocomplete="one-time-code" value="{SECRET}">'
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", f'<form role="search">{fields}{code}</form>'), 0)
        assert len((await _drawn(tab, "page", monkeypatch))["replay"]) == 1


async def test_a_code_that_a_closed_root_draws_is_in_no_replay(
    tmp_path: Path, ports: tuple[int, int], monkeypatch: Any  # noqa: F811
) -> None:
    """What the root draws of it, and where, no script can tell."""
    root = f'{SHUT}<b style="-webkit-box-reflect:below"><slot></slot></b></template>'
    hint = '<i style="display:none">Wrong code</i>'
    async with _tab(tmp_path) as tab:
        _keys(tab, tmp_path)
        for shape, kept, pictured in (
            (f'<x-a contenteditable id="otp">{root}{SECRET}</x-a>', False, False),
            (f'<x-a contenteditable id="note2">{root}{SECRET}</x-a>', True, True),
            (f'<x-a>{root}<input id="otp" value="{SECRET}"></x-a>', False, False),
            (f'<x-a>{root}<input id="note2" value="{SECRET}"></x-a>', True, True),
            (
                f'<x-b contenteditable id="otp"><template><x-a>{root}<slot></slot></x-a></template>{SECRET}</x-b>',
                False,
                False,
            ),
            (
                f'<x-a>{root}<input type="hidden" name="csrf_token" value="{SECRET}"></x-a>',
                True,
                True,
            ),
            # Nothing of it is drawn, which the walker sees: no picture and no key is refused.
            (f'<x-a contenteditable id="otp">{root}{hint}</x-a>', False, True),
        ):
            await tab.open(_url(ports, "top", AROUND.format(shape) + ROOTS), 0)
            drawn = (await _drawn(tab, "page", monkeypatch, kept=kept))["replay"]
            assert drawn == ([] if kept else [[0, 0, 4_000, 1_000_000]]), shape
            shot = await ops.run_op("screenshot", {}, tab.ctx)
            assert bool(shot.get("ok")) is pictured, (shape, shot)
            assert await _copies(tab) is (pictured or "<input" in shape), shape


async def test_a_frame_that_loads_again_is_asked_for_its_closed_roots_again(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """The root of the page before stays connected to the document it was in."""
    shape = CLOSED["an input in a slot of a closed component"]
    first, then = (_url(ports, "top", _page(shape, "otp", text)) for text in ("old", SECRET))
    async with _tab(tmp_path) as tab:
        page = f'<iframe id="f" width="500" height="200" src="{first}"></iframe>'
        await tab.open(_url(ports, "top", page), 0)
        assert "mine" in (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
        await tab.js(f"f.src = {json.dumps(then)}; 1", world=False)

        async def loaded() -> bool:
            at = "f.contentWindow.location.href + f.contentDocument.readyState"
            return await tab.js(at, world=False) == then + "complete"

        await async_wait_until(loaded)
        outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
        assert "mine" in outline and SECRET not in outline, outline


async def test_what_stands_in_a_slot_of_a_closed_code_box_is_in_no_html(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    shape = f'<x-a>{SHUT}<div role="textbox" id="@N"><slot></slot></div></template><img alt="{SECRET}"></x-a>'
    async with _tab(tmp_path) as tab:
        for name, held in (("otp", True), ("note2", False)):
            await tab.open(_url(ports, "top", _page(shape, name, "")), 0)
            html = (await ops.run_op("read", {"format": "html"}, tab.ctx))["content"]
            assert "x-a" in html and (SECRET in html) is not held, html


async def test_a_page_too_deep_to_look_into_takes_no_copy_keys(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """As it takes no screenshot: a code can stand below the eighth root."""
    box = f'<div contenteditable id="otp">{SECRET}</div>'
    async with _tab(tmp_path) as tab:
        _keys(tab, tmp_path)
        for deep, copied in ((3, False), (10, False)):
            page = "<div><template>" * deep + box + "</template></div>" * deep
            await tab.open(_url(ports, "top", page + ROOTS), 0)
            assert await _copies(tab) is copied, deep
