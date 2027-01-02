"""A field that has its secret name from the custom element around it: one table.

Each cell is a page: how the element holds its fields, whether the root in it is open or
closed, and what the fields are. Every reader answers for it: the page walker, the overlay
that names a picked element, the replay's mask, and the counts that hold a screenshot back
(the walker's own, and the census of the browser's DOM with its copy in the helper worker).
Real Chromium, pinned as in ``test_browser_walker_shadow.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from test_browser_guard_isolated_count import _Cdp
from test_browser_walker_held_frames import _tab, _url, ports  # noqa: F401
from test_browser_walker_secret_fields import _overlay_namer
from test_browser_walker_shadow import CHROMIUM_ENV

from kiro_crew.browser_harness import dom_census, helper_worker, ops, screencast

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.environ.get(CHROMIUM_ENV), reason=f"{CHROMIUM_ENV} is not set"),
]

VALUE = "493021"
#: What the fields are, and how many of them take the secret name of the element around them:
#: each that has no name of its own, and a one-letter box always.
FIELDS = {
    "one input": ("<input>", 1),
    "a textarea": ("<textarea></textarea>", 1),
    "one input and a hidden copy": ('<input><input type="hidden">', 1),
    "a combobox around its input": ('<div role="combobox"><input></div>', 1),
    "a combobox input and its list": ('<input role="combobox"><ul role="listbox"></ul>', 1),
    "an input beside a role's field": ('<input><i role="textbox"></i>', 1),
    "a row of one-letter boxes": ('<input maxlength="1"><input maxlength="1">', 2),
    "several fields": ("<input><input>", 2),
    "a field and a list": ("<input><select><option>One</option></select>", 1),
    "a button only": ("<button>Send</button>", 0),
    # A field with a name of its own is judged by that name alone.
    "a name": ('<input name="field1">', 0),
    "an id": ('<input id="user">', 0),
    "autocomplete": ('<input autocomplete="username">', 0),
    "a label by its id": ('<label for="t">Town</label><input id="t">', 0),
    "a login name": ('<input name="username">', 0),
    "a word that says nothing beside a name": ('<input name="value" id="username">', 0),
    "such a word and autocomplete": ('<input name="value" autocomplete="username">', 0),
    "such a word in a name": ('<input name="valueDate"><input id="input-1">', 0),
    # "on" and "off" are settings of autocomplete only.
    "named on": ('<input name="on">', 0),
    "named off": ('<input id="off">', 0),
    # A label is no name: a code box often has one.
    "aria-label": ('<input aria-label="Town">', 1),
    "aria-labelledby": ('<input aria-labelledby="t"><b id="t">Town</b>', 1),
    "a placeholder": ('<textarea placeholder="Town"></textarea>', 1),
    "a label around it": ("<label>Town<input></label>", 1),
    # What names nothing.
    "blank names": ('<input name="" id=" " placeholder="">', 1),
    "a name that says nothing": ('<input name="value">', 1),
    "an id that says nothing": ('<textarea id=" Input "></textarea>', 1),
    "both say nothing": ('<input name="field" id="value" autocomplete="off">', 1),
    "autocomplete off": ('<input autocomplete="off">', 1),
    "one-letter boxes with names": (
        '<input maxlength="1" name="a"><input maxlength="1" id="b">',
        2,
    ),
    "one-letter boxes spelled otherwise": (
        '<input maxlength="01" name="a"><input maxlength=" 1" name="b">',
        2,
    ),
    "boxes of ten letters": ('<input maxlength="10" name="a"><input maxlength="0" name="b">', 0),
    "a tick and a button": ('<input type="checkbox"><input type="submit">', 0),
}
#: Where they stand, as ``[light children, its root, ...]`` from the outside in: ``@`` is the
#: element, ``*`` the fields.
PLACES = {
    "its own children": ["<@>*</@>"],
    "deeper in it": ["<@><p>*</p></@>"],
    "its root": ["<@></@>", "*"],
    "a root in its root": ["<@></@>", "<x-in></x-in>", "*"],
    "its own children in a slot": ["<@>*</@>", "<b><slot></slot></b>"],
    "a slot in it": ["<x-card>*</x-card>", "<@><slot></slot></@>"],
    "a slot in a slot in it": [
        "<x-card>*</x-card>",
        "<x-mid><slot></slot></x-mid>",
        "<@><slot></slot></@>",
    ],
}

BUILD = """(steps, mode) => {
  document.body.innerHTML = steps[0];
  let at = document.body.querySelector("x-otp,x-card");
  const roots = [document];
  for (const html of steps.slice(1)) {
    // Only the innermost root is the closed one.
    const root = at.attachShadow({ mode: html === steps.at(-1) ? mode : "open" });
    root.innerHTML = html; roots.push(root);
    at = root.querySelector("x-in,x-mid,x-otp") ?? at;
  }
  globalThis.kcFields = roots.flatMap((r) => [...r.querySelectorAll("input,textarea")]);
  for (const el of kcFields) { el.setAttribute("value", "%s"); el.value = "%s"; }
  return kcFields.length;
}""" % (VALUE, VALUE)


async def _cell(tab: Any, place: str, mode: str, fields: str, name: str) -> dict[str, Any]:
    tag = f'x-otp id="{name}"'
    steps = [
        s.replace("</@>", "</x-otp>").replace("<@>", f"<{tag}>").replace("*", FIELDS[fields][0])
        for s in PLACES[place]
    ]
    await tab.js(f"({BUILD})({json.dumps(steps)}, {json.dumps(mode)})")
    walk = ops.WALKER_SOURCE
    said = await tab.js(
        f"JSON.stringify([{walk}.snapshot(), {walk}.observe({{ table: true }}), {walk}.glance()])"
    )
    overlay = await tab.js(f"kcFields.map({_overlay_namer()}).join()")
    await tab.js(screencast.mask_rule())
    mask = await tab.js(screencast._MASK_JS)
    dom = (await tab.relay.send("DOM.getDocument", {"depth": -1, "pierce": True}, tab.sid))["root"]
    census = dom_census.closed_secret_count(dom)
    worker = helper_worker._local_closed_secret_count(_Cdp({"DOM.getDocument": {"root": dom}}))
    assert census == worker
    return {
        "walker": VALUE in said,
        "overlay": VALUE in overlay,
        "mask": len(mask["named"]),
        "walker's count": await tab.js(f"{walk}.secretValues()"),
        "census": census,
    }


@pytest.mark.parametrize("mode", ["open", "closed"])
@pytest.mark.parametrize("place", PLACES)
async def test_every_reader_takes_the_same_fields_for_the_elements_own(
    tmp_path: Path, ports: tuple[int, int], place: str, mode: str  # noqa: F811
) -> None:
    if mode == "closed" and len(PLACES[place]) == 1:
        pytest.skip("it has no root")
    #: The fields stand in the closed root, or outside it where a script cannot tell that the
    #: element in it draws them: only the browser's own DOM says so.
    inside = mode == "closed" and "*" in PLACES[place][-1]
    blind = mode == "closed" and "slot in" in place
    wrong = {}
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", "<p>Words</p>"), 0)
        for fields, (html, secret) in FIELDS.items():
            for name in ("row", "otp"):
                count = secret if name == "otp" else 0
                typed = "<input" in html or "<textarea" in html
                hidden = count > 0 and not blind
                # One with words on it is named by them. The element table, which gives the value
                # too, does not go into a root; the outline does.
                worded = "Town" in html
                tabled = not worded or "*" not in PLACES[place][-1] or len(PLACES[place]) == 1
                want = {
                    "walker": typed and not hidden and not inside and tabled,
                    "overlay": typed and not hidden and not worded,
                    "mask": 0 if inside or blind else count,
                    "walker's count": 0 if inside or blind else count,
                    "census": count if inside or blind else 0,
                }
                got = await _cell(tab, place, mode, fields, name)
                if inside:  # its hit test never gives the overlay an element in there
                    got["overlay"] = want["overlay"]
                if got != want:
                    wrong[f"{fields} | {name}"] = {
                        k: (got[k], want[k]) for k in want if got[k] != want[k]
                    }
    assert wrong == {}


async def test_a_field_by_its_role_takes_the_name_as_an_input_does(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    kinds = ('role="textbox"', "contenteditable", 'role="combobox"')
    async with _tab(tmp_path) as tab:
        for kind in kinds:
            for name, own, shown in (
                ("otp", "", False),
                ("row", "", True),
                ("otp", 'aria-label="Note"', False),
                ("otp", 'id="note"', True),
            ):
                page = f'<x-otp id="{name}"><i {kind} {own}>{VALUE}</i></x-otp>'
                await tab.open(_url(ports, "top", page), 0)
                text = await tab.js(f"{ops.WALKER_SOURCE}.read(null).content")
                assert (VALUE in text) == shown, (kind, name, own)


async def test_a_labelled_field_keeps_its_label_and_takes_text(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """What the rule costs an ordinary field with only a label: its value, and nothing else."""
    page = '<x-otp id="otp"><input aria-label="Your code" value="4"></x-otp>'
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", page), 0)
        outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
        line = next(part for part in outline.splitlines() if "Your code" in part)
        ref = line.split("[ref=", 1)[1].split("]", 1)[0]
        out = await ops.run_op("type", {"ref": ref, "text": "2"}, tab.ctx)
        assert (out["ok"], out["secret"]) == (True, True)
        assert "2" in await tab.js("document.querySelector('input').value")


async def test_fields_deep_in_nested_slots_are_judged_in_time(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """Each wrapper draws its child by a slot: a walk that took both ways would double, and the
    browser ends a script that runs on."""
    build = """(() => {
      let at = document.body;
      for (let n = 0; n < 12; n++) {
        const host = document.createElement(n ? "x-box" : "x-otp");
        if (!n) host.id = "otp";
        host.attachShadow({ mode: "%s" }).innerHTML = "<div><slot></slot></div>";
        at.append(host); at = host;
      }
      const field = document.createElement("input");
      field.value = "493021"; field.setAttribute("value", "493021"); at.append(field);
    })()"""
    async with _tab(tmp_path) as tab:
        for mode in ("open", "closed"):
            await tab.open(_url(ports, "top", f"<p>{mode}</p>"), 0)
            await tab.js(build % mode)
            walk = ops.WALKER_SOURCE
            read = f"JSON.stringify([{walk}.snapshot(), {walk}.observe({{table: true}}), {_overlay_namer()}(document.querySelector('input'))])"
            params = {"expression": read, "returnByValue": True, "timeout": 5000}
            out = await tab.relay.send("Runtime.evaluate", params, tab.sid)
            assert VALUE not in out["result"]["value"]
            dom = await tab.relay.send("DOM.getDocument", {"depth": -1, "pierce": True}, tab.sid)
            # The way up through the light tree is open to the walker: it is no blind spot.
            assert dom_census.closed_secret_count(dom["root"]) == 0


@pytest.mark.parametrize("world", [False, True])
@pytest.mark.parametrize("member", ["host", "assignedSlot", "parentNode", "parentElement"])
async def test_a_form_named_like_a_step_up_ends_no_walk_late(
    tmp_path: Path, ports: tuple[int, int], member: str, world: bool  # noqa: F811
) -> None:
    """The overlay runs in the page's own world, where a document gives its forms by name; the
    walker in one of its own, where a form still gives its controls."""
    page = f'<form name="{member}"><input name="{member}" value="mei"></form><input id="b" value="lin">'
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", page), 0)
        read = f"{ops.WALKER_SOURCE}.snapshot().nodes.map((n) => n.name)"
        names = f"[...document.querySelectorAll('input')].map({_overlay_namer()})"
        params: dict[str, Any] = {"expression": names, "returnByValue": True}
        if world:
            params["expression"] = read
            tree = await tab.relay.send("Page.getFrameTree", {}, tab.sid)
            made = await tab.relay.send(
                "Page.createIsolatedWorld",
                {"frameId": tree["frameTree"]["frame"]["id"]},
                tab.sid,
            )
            params["contextId"] = made["executionContextId"]
        # The browser ends a script that runs on: a loop would hold the page for good.
        out = await tab.relay.send("Runtime.evaluate", {**params, "timeout": 5000}, tab.sid)
        assert out["result"].get("value") == ["mei", "lin"], out


async def test_a_design_mode_document_is_edited_from_its_root(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", '<iframe width="300" height="100"></iframe>'), 0)
        for name, mode, shown in (("otp", "on", False), ("otp", "off", True), ("row", "on", True)):
            await tab.js(
                "((name, mode) => { const doc = document.querySelector('iframe').contentDocument;"
                f" doc.documentElement.id = name; doc.body.innerHTML = '<b>{VALUE}</b>'; doc.designMode = mode; }})"
                f"({json.dumps(name)}, {json.dumps(mode)})"
            )
            read = await ops.run_op("read", {}, tab.ctx)
            named = await tab.js(
                f"({_overlay_namer()})(document.querySelector('iframe').contentDocument.querySelector('b'))"
            )
            assert (VALUE in read["content"], VALUE in named) == (shown, shown), (name, mode)


async def test_a_label_is_looked_up_in_the_tree_the_field_stands_in(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    page = (
        '<label id="l" for="f">Search the site</label><b id="b">Page</b><x-field>'
        '<template shadowrootmode="open"><label for="f">Your code</label><span id="b">Sent by text</span>'
        '<div role="combobox" id="otp"><input id="f"></div><input aria-labelledby="b">'
        '<input aria-labelledby="l"><label for="g">Your town</label><input id="g"></template></x-field>'
    )
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", page), 0)
        fields = "[...document.querySelector('x-field').shadowRoot.querySelectorAll('input')]"
        nodes = f"{ops.WALKER_SOURCE}.snapshot().nodes.filter((n) => n.role === 'textbox')"
        # An id of the page around it names nothing in there.
        want = ["Your code", "Sent by text", "", "Your town"]
        assert await tab.js(f"{nodes}.map((n) => n.name)") == want
        # The overlay picks a secret field, never a part of one.
        assert await tab.js(f"{fields}.map({_overlay_namer()})") == ["", *want[1:]]
