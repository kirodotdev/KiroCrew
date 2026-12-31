"""No reader of the page walker shows what a field marked secret holds, by one name rule.

``fixtures/walker_secret_fields.json`` is the table: page shapes by readers. In a real
headless Chromium each shape is read twice: with its secret mark no reader shows the
value, and with the mark taken off exactly the readers in ``shown`` do. The browser is
pinned as in ``test_browser_walker_shadow.py`` (``KIROCREW_TEST_CHROMIUM``), and the
test skips without it; ``website/src/test/snapshotWalker.secretFields.test.ts`` runs
the same table on every CI host.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
from test_browser_walker_shadow import CHROMIUM_ENV, evaluate_in_chromium

from kiro_crew.browser_harness import dom_census, helper_worker, ops, screencast

_FIXTURES = Path(__file__).parent / "fixtures"
TABLE = json.loads((_FIXTURES / "walker_secret_fields.json").read_text(encoding="utf-8"))


def _spellings(words: list[str]) -> list[str]:
    """One term joined, with each separator and in camelCase, by {alone, a word before,
    a word after, both}."""
    glued = "".join(words)
    names = []
    for before, after in (("", ""), ("login", ""), ("", "input"), ("login", "input")):
        for term, sep in (
            (glued, "-"),
            ("-".join(words), "-"),
            ("_".join(words), "_"),
            (" ".join(words), " "),
        ):
            names.append(sep.join(part for part in (before, term, after) if part))
        for parts in (words, [glued]):
            first, *rest = [part for part in (before, *parts, after) if part]
            names.append(first + "".join(part.capitalize() for part in rest))
    return sorted(set(names))


SECRET_NAMES = [name for words in TABLE["terms"] for name in _spellings(words)]
SECRET_NAMES += [name for name in TABLE["oddCapitals"] if name not in SECRET_NAMES]


def _in_chromium(tmp_path: Path, expression: str, body: str = "") -> Any:
    binary = os.environ.get(CHROMIUM_ENV, "")
    if not binary:
        pytest.skip(f"{CHROMIUM_ENV} is not set")
    style = "<style>.c { display: block; min-height: 20px }</style>"
    page = f"<!doctype html>{style}<body>{body}</body>"
    return asyncio.run(
        evaluate_in_chromium(binary, tmp_path / "profile", page, expression, isolated=True)
    )


def _read_every_shape() -> str:
    """One expression: for each shape, marked then not, the readers that show the value."""
    readers = ",".join(f"{name}: () => walker.{call}" for name, call in TABLE["readers"].items())
    return f"""(() => {{
  const table = {json.dumps(TABLE)}, walker = {ops.WALKER_SOURCE}, readers = {{{readers}}};
  const shows = (name) => {{
    const out = readers[name]();
    return out === true || (name === "locate" ? out.length > 0 : JSON.stringify(out).includes(table.value));
  }};
  const offered = {{ html: table.offered, mark: "" }};
  return [...table.shapes, offered].map((shape) => ["marked", "plain"].map((state) => {{
    const mark = (html) => html.replace("@@", state === "marked" ? shape.mark : "");
    document.body.innerHTML = mark(shape.html);
    let root = document;
    for (const part of [shape.shadow, shape.inner].filter(Boolean)) {{
      root = root.querySelector("x-otp").attachShadow({{ mode: "open" }});
      root.innerHTML = mark(part);
    }}
    return Object.keys(readers).filter(shows);
  }}));
}})()"""


def test_no_reader_shows_what_a_marked_field_holds(tmp_path: Path) -> None:
    seen: list[Any] = _in_chromium(tmp_path, _read_every_shape())
    offered = seen.pop()
    got = {shape["name"]: states for shape, states in zip(TABLE["shapes"], seen, strict=True)}
    assert got == {shape["name"]: [[], shape["shown"]] for shape in TABLE["shapes"]}
    # What the page offers is not what the person chose: an unchosen option reads.
    assert offered[0] == TABLE["offeredShown"] != []


def test_the_walker_and_the_replay_mask_know_every_spelling_of_a_secret_name(
    tmp_path: Path,
) -> None:
    names = [*SECRET_NAMES, *TABLE["ordinary"]]
    expression = f"""{json.dumps(names)}.map((name) => {{
      const input = document.createElement("input");
      input.name = name;
      input.value = "1";
      document.body.replaceChildren(input);
      return [{ops.WALKER_SOURCE}.secretValues(), {_mask()}.named.length];
    }})"""
    got = dict(zip(names, _in_chromium(tmp_path, expression), strict=True))
    assert got == {name: [1, 1] if name in SECRET_NAMES else [0, 0] for name in names}


def _mask() -> str:
    """The replay's mask as its world has it: with the walker's rule beside it."""
    return f"({screencast.mask_rule()}, {screencast._MASK_JS})"


def _overlay_namer() -> str:
    """The desktop overlay's ``accName``, from the source its module exports."""
    module = Path(__file__).parents[1] / "website" / "electron" / "browser-page-helpers.js"
    source = f"(() => {{ const module = {{}}; {module.read_text(encoding='utf-8')}; return module.exports; }})()"
    return f"new Function('el', {source}.PAGE_HELPERS_SOURCE + '; return accName(el)')"


def test_a_picked_element_hands_over_nothing_a_secret_field_holds(tmp_path: Path) -> None:
    """``walker_secret_overlay.js``: the real overlay, by its own events and hit test."""
    electron = Path(__file__).parents[1] / "website" / "electron"
    sources = [
        json.dumps((electron / name).read_text(encoding="utf-8"))
        for name in ("browser-page-helpers.js", "browser-annotate.js")
    ]
    load = "(source, need) => { const m = {}; new Function('module', 'require', source)(m, need); return m.exports; }"
    overlay = f"(({load})({sources[1]}, () => ({load})({sources[0]})).OVERLAY_SOURCE)"
    picks = (_FIXTURES / "walker_secret_overlay.js").read_text(encoding="utf-8").strip()
    rows = _in_chromium(tmp_path, f"({picks})({overlay})")
    assert len(rows) > 60
    for row in rows:
        assert "493021" not in json.dumps(row), row
        # While it picks, the overlay's own shield covers what is in a component.
        if "in a component" in row["key"] or "component around" in row["key"]:
            continue
        assert [item["name"] for item in row["items"]] == [row["name"]], row
        assert set(row["items"][0]) == set("id n ref tag role name selector detached".split())


def test_every_kind_of_element_by_where_the_name_and_the_secret_sit(tmp_path: Path) -> None:
    """``walker_secret_cells.js``: no reader shows a withheld secret, none loses other text."""
    cells = (_FIXTURES / "walker_secret_cells.js").read_text(encoding="utf-8").strip()
    masked = f"() => {{ const m = {_mask()}; return m.named.length + m.boxes.length; }}"
    out = _in_chromium(tmp_path, f"({cells})({ops.WALKER_SOURCE}, {_overlay_namer()}, {masked})")
    assert len(out["cells"]) > 800
    assert out["leaks"] == []
    assert out["losses"] == []
    # What holds focus is judged by its name alone, a closed root's host included; the
    # screenshot guards and the replay mask count only what a person types in.
    counts = {key: cell["counts"] for key, cell in out["cells"].items() if key.endswith("| ")}
    assert counts["custom element, closed root | value | "][0] == 1
    assert counts["input text | value | "] == [1, 1, 1, 1]
    for kind in dom_census.NO_VALUE_TYPES:
        assert counts[f"input {kind} | value | "] == [1, 0, 0, 0], kind


@pytest.mark.parametrize("part", range(11))
def test_nothing_a_secret_field_holds_gives_a_text_from_any_source(
    tmp_path: Path, part: int
) -> None:
    """``walker_secret_sources.js``: every tag by every source of a text by every way a
    field holds the element, its choices listed elsewhere on the page included."""
    only = f"(kind, at) => at % 11 === {part}"
    sources = (_FIXTURES / "walker_secret_sources.js").read_text(encoding="utf-8").strip()
    out = _in_chromium(
        tmp_path, f"({sources})({ops.WALKER_SOURCE}, {_overlay_namer()}, () => false, {only})"
    )
    assert out["shown"] > 500
    assert out["leaks"] == []
    assert out["losses"] == []


#: The pages the copies of the rule are asked about, one input or textarea each.
_RULE_ATTRS = {
    "type": ["", "text", "password", "PASSWORD", "tel", "number", "hidden", "checkbox", "radio"]
    + ["submit", "button", "reset", "image", "made-up"],
    "name": ["", "otp", "login-token", "apiKey", "comments"],
    "autocomplete": ["", "one-time-code", "section-a cc-csc", "current-password", "email"],
    "data-kc-asked": [None, ""],
    "role": ["", "textbox", "button"],
}


def test_every_copy_of_the_rule_says_the_same_of_the_same_field(tmp_path: Path) -> None:
    """The walker, the census, the worker, the replay mask and the overlay, on one table."""
    fields = [
        {
            "tag": tag,
            "attrs": {
                name: value
                for name, value in zip(_RULE_ATTRS, row, strict=True)
                if value or (value == "" and name == "data-kc-asked")
            },
        }
        for tag in ("input", "textarea")
        for row in itertools.product(*_RULE_ATTRS.values())
    ]
    helpers = _overlay_namer().replace("return accName(el)", "return !!secretField(el)")
    expression = f"""((fields, overlay) => fields.map(({{ tag, attrs }}) => {{
      const el = document.createElement(tag);
      for (const [name, value] of Object.entries(attrs)) el.setAttribute(name, value);
      el.style.cssText = "display:block;width:90px;height:20px";
      document.body.replaceChildren(el);
      el.value = "1";
      const mask = {_mask()};
      return [{ops.WALKER_SOURCE}.secretValues() > 0 || {ops.WALKER_SOURCE}.passwordBoxes() > 0,
        mask.named.length + mask.boxes.length > 0, overlay(el)];
    }}))({json.dumps(fields)}, {helpers})"""
    answers = _in_chromium(tmp_path, expression)
    wrong = []
    for field, (walker, mask, overlay) in zip(fields, answers, strict=True):
        flat = [part for pair in field["attrs"].items() for part in pair]
        node = {"nodeName": field["tag"].upper(), "attributes": flat}
        said = {
            "walker": walker,
            "mask": mask,
            "overlay": overlay,
            "census": dom_census.is_secret_field(node),
            "worker": helper_worker._secret_attrs(node),
        }
        kind = field["attrs"].get("type", "")
        if field["tag"] == "input" and kind == "hidden":
            # Drawn nowhere: nothing to mask, and no filled box for the walker to count.
            del said["mask"], said["walker"]
        if len(set(said.values())) != 1:
            wrong.append((field, said))
    assert len(fields) == 4200
    assert {walker for walker, _, _ in answers} == {True, False}
    assert wrong == []


@pytest.mark.parametrize(
    "place",
    "before|after|between|nested apart|ordinary in a label|ordinary in a slot|inside".split("|"),
)
def test_a_secret_field_changes_nothing_in_the_text_beside_it(tmp_path: Path, place: str) -> None:
    """``walker_secret_pairs.js``: ordinary content beside, around and in a page with a
    secret field reads as it does when that field has an ordinary name and is empty,
    which is the text the browser's own ``innerText`` gives."""
    pairs = (_FIXTURES / "walker_secret_pairs.js").read_text(encoding="utf-8").strip()
    only = f"(kind, field, place) => place === {json.dumps(place)}"
    out = _in_chromium(tmp_path, f"({pairs})({ops.WALKER_SOURCE}, () => false, {only})")
    assert out["pages"] > 150
    assert out["leaks"] == []
    assert out["changed"] == []
    assert out["differs"] == []


#: The walker with its text function in reach.
_WITH_TEXT = ops.WALKER_SOURCE.replace(
    "return api;",
    "api.renderedText = (node) => { pointers = new Map(); return renderedText(node); }; return api;",
)


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_the_text_around_a_secret_field_is_the_browsers_own_inner_text(
    tmp_path: Path, seed: int
) -> None:
    """``walker_text_fuzz.js``: random pages with an empty secret field, compared with
    ``innerText``; a value in the field changes nothing. The first seed also takes the
    smallest page of every difference found so far."""
    cases = (
        (_FIXTURES / "walker_text_cases.json").read_text(encoding="utf-8") if seed == 1 else "[]"
    )
    fuzz = (_FIXTURES / "walker_text_fuzz.js").read_text(encoding="utf-8").strip()
    readers = "[() => walker.snapshot(), () => walker.observe({ table: true, text: true }), () => walker.glance(), () => walker.read(null)]"
    call = f"({fuzz})(walker.renderedText, {seed}, 150, {cases}, undefined, {readers})"
    out = _in_chromium(tmp_path, f"((walker) => {call})({_WITH_TEXT})")
    assert out["compared"] > 500
    assert out["differs"] == []


def test_a_field_in_a_secret_element_is_part_of_it_only_where_that_element_is_a_field(
    tmp_path: Path,
) -> None:
    """The rows of ``snapshotWalker.secretFields.test.ts``, with slots and the real overlay."""
    slotted = [
        {"html": '<x-otp id="@"><input value="493021"></x-otp>', "shadow": "<b><slot></slot></b>"},
        {
            "html": '<x-otp id="@"></x-otp>',
            "shadow": '<x-box><template shadowrootmode="open"><input value="493021"></template></x-box>',
        },
    ]
    expression = f"""(() => {{
      const walker = () => {ops.WALKER_SOURCE}, overlay = {_overlay_namer()}, out = [];
      const find = (root) => {{ for (const el of root.querySelectorAll("*")) {{
        if (el.matches("input,textarea")) return el;
        const inner = el.shadowRoot && find(el.shadowRoot); if (inner) return inner; }} return null; }};
      for (const shell of {json.dumps(TABLE["shells"] + slotted)}) for (const name of ["row", "otp"]) {{
        document.body.innerHTML = shell.html.replace("@", name);
        if (shell.shadow) document.body.firstElementChild.attachShadow({{ mode: "open" }}).setHTMLUnsafe(shell.shadow);
        const said = [walker().snapshot(), walker().observe({{ table: true }}), walker().glance(), overlay(find(document.body))];
        out.push([name, JSON.stringify(said.slice(0, 3)).includes("493021"), said[3].includes("493021")]);
      }}
      const controls = '<input name="user" value="mei"><button>Continue</button><a href="#h">Need help?</a>';
      for (const html of {json.dumps(TABLE["containers"])}) {{
        document.body.innerHTML = html.replace("*", controls);
        const names = walker().snapshot().nodes.map((n) => n.name);
        out.push(["container", ["mei", "Continue", "Need help?"].every((n) => names.includes(n)), overlay(find(document.body)) === "mei"]);
      }}
      return out;
    }})()"""
    seen = _in_chromium(tmp_path, expression)
    assert len(seen) == 2 * (len(TABLE["shells"]) + 2) + len(TABLE["containers"])
    assert [row for row in seen if row[1:] != [row[0] != "otp"] * 2] == []


#: How a page can draw its text other than it is written, as the parts of one paragraph.
DRAWN = {
    "capitalize": '<b style="text-transform:capitalize">continue to well-known o\'k 3rd "quoted"</b>',
    "capitalize across parts": '<b style="text-transform:capitalize">con<i>tinue</i> to<br>step<i> two</i></b>',
    "uppercase": '<b style="text-transform:uppercase">Stra\u00dfe \ufb01n</b>',
    "uppercase in Turkish": '<b lang="tr" style="text-transform:uppercase">bilgi</b>',
    "uppercase in Greek": '<b lang="el-GR" style="text-transform:uppercase">\u03ac\u03bd</b>',
    "lowercase in Turkish": '<b lang="tr" style="text-transform:lowercase">BILGI</b>',
    "full-width": '<b style="text-transform:full-width">abc 12</b>',
    "small caps": '<b style="font-variant:all-small-caps">Small Caps</b>',
    "masked": '<b style="-webkit-text-security:disc">Pin 12</b>',
    "masked with circles": '<b style="-webkit-text-security:circle">Pin 12</b>',
    "masked with squares": '<b style="-webkit-text-security:square">Pin 12</b>',
    "a large first letter": '<style>.f::first-letter { text-transform: uppercase }</style><p class="f">once</p>',
    "a first line": '<style>.l::first-line { text-transform: uppercase }</style><p class="l">once</p>',
    "soft hyphens": "<b>co\u00adop\u00aderate</b>",
    "breaks": "one<br>two<br><br>three",
    "pre": "<pre>a  b\n\tc</pre><b style='white-space:pre'>x   y</b>",
    "a list": "<ul><li>one<li>two<ol><li>three</ol></ul>",
    "table cells": "<table><tr><td>a<td>b<tr><td>c<td>d</table>",
    "hidden parts": '<b>on</b><b hidden>off</b><i style="visibility:hidden">no</i><i style="display:none">no</i>',
    "generated text": "<style>.g::before { content: 'made ' }</style><b class='g'>up</b>",
    "spaces across elements": "<p>a <b> b</b> <i> </i> <u>c </u>\n d<b>e</b> <br> f</p>",
    "a tab of its own width": '<p style="white-space:pre; tab-size:2">a\tb</p>',
    "lines of wide letters": "<p>\u9a8c\u8bc1\n\u7801 \u3042\n\u3044 \ud55c\n\uae00 a\n\u7801</p>",
    "a no-break space": "<p>a \u00a0 b\u00a0<b> c</b></p>",
    "kept beside collapsed": '<p>a <b style="white-space:pre"> b  </b> c <i style="white-space:pre">\nd\n</i> e</p>',
    "lines kept beside collapsed": '<p>a <b style="white-space:pre-line"> b \n\t c </b> d <i style="white-space:pre-line">\ne\n</i> f</p>',
}
DRAWN |= {
    f"{name}: {value}": f'<p style="{name}:{value}">Verify\tcode  twice \n next\n\n\tline <b> bold </b> <i>\n end</i>\t<u>x</u></p>'
    for name, values in {
        "white-space": "normal nowrap pre pre-wrap pre-line break-spaces".split(),
        "text-wrap:nowrap; white-space-collapse": "preserve preserve-breaks break-spaces".split(),
        "white-space-collapse": "collapse preserve preserve-breaks preserve-spaces break-spaces".split(),
    }.items()
    for value in values
}


def test_text_reads_as_it_is_drawn_with_a_secret_field_in_the_page_and_without(
    tmp_path: Path,
) -> None:
    """The same words in a paragraph with a field in it, and around the words themselves."""
    expression = f"""(() => {{
      const walker = {_WITH_TEXT}, out = [];
      const field = '<span role="textbox" id="otp"></span>';
      for (const [name, html] of Object.entries({json.dumps(DRAWN)})) {{
        const inside = new DOMParser().parseFromString(html, "text/html").body;
        inside.lastElementChild.insertAdjacentHTML("beforeend", " " + field);
        for (const page of [`<div>Go ${{html}} now</div>`, `<div>Go ${{html}} now ${{field}}</div>`, `<div>${{inside.innerHTML}}</div>`]) {{
          document.body.innerHTML = page;
          const drawn = document.body.innerText, read = walker.renderedText(document.body);
          if (drawn !== read) out.push([name, page.includes("otp"), drawn, read]);
        }}
      }}
      return out;
    }})()"""
    assert _in_chromium(tmp_path, expression) == []


#: What a secret field can hold, and whether the browser's own text of the page shows it.
IN_TEXT = {
    "an input": ('<input id="otp" value="493021">', False),
    "a password input": ('<input type="password" value="493021">', False),
    "a textarea": ('<textarea id="otp">493021</textarea>', False),
    "a restyled textarea": (
        '<textarea id="otp" style="display:block;appearance:none">493021</textarea>',
        False,
    ),
    "a textarea with no box": (
        '<textarea id="otp" style="display:contents">493021</textarea>',
        False,
    ),
    "a placeholder": ('<textarea id="otp" placeholder="493021"></textarea>', False),
    "an input in a shell": ('<x-otp id="otp"><input value="493021"></x-otp>', False),
    "a textarea in a shell": ('<x-otp id="otp"><textarea>493021</textarea></x-otp>', False),
    "a textarea a field owns": (
        '<b id="otp" role="textbox" aria-owns="part"></b><textarea id="part">493021</textarea>',
        None,
    ),
    "a select": ('<select id="otp"><option>493021</option></select>', True),
    "an editable box": ('<div id="otp" contenteditable>493021</div>', True),
    "a role": ('<b id="otp" role="textbox">493021</b>', True),
    "an editable box in a shell": ('<x-otp id="otp"><b contenteditable>493021</b></x-otp>', True),
}


@pytest.mark.parametrize("kind", IN_TEXT)
def test_the_browsers_own_text_is_read_where_no_secret_field_can_be_in_it(
    tmp_path: Path, kind: str
) -> None:
    """``None``: the field is in no text, and beside it stands one that could be."""
    field, drawn = IN_TEXT[kind]
    expression = f"""(() => {{
      document.body.innerHTML = `<p>Go on</p>{field}`;
      // Whatever a script puts into a textarea is no text of the page either.
      document.querySelectorAll("textarea").forEach((el) => el.append(document.createElement("b"), "493021"));
      const walker = {_WITH_TEXT}, text = document.body.innerText;
      const shown = [walker.read(null).content, walker.observe({{ text: true }}).text].join().includes("493021") || walker.textPresent("493021");
      Object.defineProperty(document.body, "innerText", {{ get: () => "the browser's own" }});
      return [text.includes("493021"), shown, walker.textPresent("the browser's own")];
    }})()"""
    assert _in_chromium(tmp_path, expression) == [drawn is True, False, drawn is False]


@pytest.mark.parametrize(
    "hide",
    [
        '<section class="s" style="display:none">{}</section>',
        '<section class="s" hidden>{}</section>',
        '<div style="display:none"><section class="s">{}</section></div>',
        '<section class="s" style="display:contents">{}</section>',
        '<div style="display:none"><section class="s" style="display:contents">{}</section></div>',
        '<details><section class="s">{}</section></details>',
        '<div style="content-visibility:hidden"><section class="s">{}</section></div>',
        '<section class="s" style="content-visibility:hidden">{}</section>',
        '<section class="s" style="visibility:hidden">{}</section>',
        '<section class="s"><div style="display:none">{}</div></section>',
    ],
)
def test_a_hidden_section_gives_no_default_text_of_a_secret_textarea(
    tmp_path: Path, hide: str
) -> None:
    """``innerText`` is ``textContent`` where the element is not drawn, a textarea's text too."""
    page = hide.format('<p>Go on</p><textarea id="otp">493021</textarea>')
    expression = f"""(() => {{
      const walker = {ops.WALKER_SOURCE}, out = [];
      for (const display of ["", "none"]) {{
        document.body.style.display = display;
        document.body.innerHTML = {json.dumps(page)};
        const probe = walker.observe({{ text: true, read: [{{ name: "t", sel: ".s", prop: "text" }}] }});
        out.push(JSON.stringify([probe, walker.read(null)]).includes("493021"), walker.textPresent("493021"));
      }}
      return out;
    }})()"""
    assert _in_chromium(tmp_path, expression) == [False] * 4


def test_a_letter_that_grows_in_capitals_stops_no_read(tmp_path: Path) -> None:
    """Text in the line of an open shadow root is read node by node with no secret there."""
    expression = f"""["uppercase", "lowercase", "capitalize"].map((how) => {{
      const words = `<span style="text-transform:${{how}}">Schlie\u00dfen <b>\ufb03</b> \u0149 end\u00df </span>`;
      document.body.innerHTML = `<div>${{words}}</div>`;
      const drawn = document.body.innerText;
      document.body.innerHTML = "<x-box></x-box>";
      document.body.firstElementChild.attachShadow({{ mode: "open" }}).innerHTML = words;
      return [drawn, {ops.WALKER_SOURCE}.read(null).content];
    }})"""
    upper, lower, capitalized = _in_chromium(tmp_path, expression)
    assert upper[1] == upper[0] and lower[1] == lower[0]
    assert capitalized[1] == capitalized[0]


@pytest.mark.parametrize(
    ("html", "root"),
    [
        ('<div lang="tr"><x-box></x-box></div>', "<b>istanbul</b>"),
        ('<x-box lang="tr"></x-box>', '<i><b lang="en">istanbul</b> <b>istanbul</b></i>'),
        ("<x-box><b>istanbul</b></x-box>", '<i lang="tr"><slot></slot></i>'),
        ('<div lang="tr"><x-box></x-box></div>', "<x-in></x-in>"),
    ],
)
def test_text_in_a_shadow_root_is_drawn_in_the_language_it_inherits(
    tmp_path: Path, html: str, root: str
) -> None:
    expression = f"""(() => {{
      document.body.style.textTransform = "uppercase";
      document.body.innerHTML = {json.dumps(html)};
      const open = (host, html) => {{ const r = host.attachShadow({{ mode: "open" }}); r.innerHTML = html; return r; }};
      let root = open(document.querySelector("x-box"), {json.dumps(root)});
      if (root.querySelector("x-in")) root = open(root.querySelector("x-in"), "<b>istanbul</b>");
      const words = [...document.querySelectorAll("b"), ...root.querySelectorAll("b")].map((b) => b.innerText);
      return [words, {ops.WALKER_SOURCE}.read(null).content.split(/\\s+/).filter(Boolean)];
    }})()"""
    drawn, read = _in_chromium(tmp_path, expression)
    assert "\u0130STANBUL" in drawn
    assert set(read) == set(drawn)


def test_a_list_of_several_choices_reads_by_the_option_its_value_comes_from(tmp_path: Path) -> None:
    red, blue = "<option value=r selected>Red", "<option id=passcode value=493021 selected>Blue"
    expression = f"""{json.dumps([red + blue, blue + red])}.map((options) => {{
      document.body.innerHTML = `<select multiple class="c">${{options}}</select>`;
      const out = {ops.WALKER_SOURCE}.observe({{ table: true, read: [{{ name: "v", sel: ".c", prop: "value" }}] }});
      return [out.read.v, out.elements[0].value ?? "", JSON.stringify(out).includes("493021")];
    }})"""
    assert _in_chromium(tmp_path, expression) == [["r", "r", False], ["", "", False]]


def test_a_section_drawn_or_skipped_by_content_visibility_reads_as_the_browser_reads_it(
    tmp_path: Path,
) -> None:
    expression = f"""(async () => {{
      const out = [];
      for (const [value, top] of [["", 0], ["493021", 0], ["", 90000], ["493021", 90000]]) {{
        document.body.innerHTML = `one<div style="height:${{top}}px"></div>
          <div style="content-visibility:auto">Pay now <span role="textbox" id="otp">${{value}}</span></div>two
          <div style="content-visibility:auto"><div role="textbox" id="otp">${{value}}</div></div>three`;
        for (let i = 0; i < 3; i++) await new Promise(requestAnimationFrame);
        out.push([document.body.innerText, {_WITH_TEXT}.renderedText(document.body)]);
      }}
      return out;
    }})()"""
    seen = _in_chromium(tmp_path, expression)
    words = [["".join(text.split()) for text in texts] for texts in seen]
    assert [ours for _, ours in words] == [words[0][0], words[0][0], words[2][0], words[2][0]]
    assert "Pay now" in seen[0][1] and "Pay now" not in seen[2][1]


#: A frame's document, by how it is made; each has no body, or not yet, or no document.
FRAMES = {
    "no address": "",
    "about:blank": "frame.src = 'about:blank';",
    "words": "frame.contentDocument.body.textContent = 'In the frame';",
    "an SVG document": "await load('image/svg+xml', '<svg xmlns=\"http://www.w3.org/2000/svg\"><text>In the frame</text></svg>');",
    "an XML document": "await load('text/xml', '<note>In the frame</note>');",
    "still in its head": "frame.contentDocument.body.remove();",
    "no root element": "frame.contentDocument.documentElement.remove();",
    "a frameset": "frame.contentDocument.body.replaceWith(frame.contentDocument.createElement('frameset'));",
    "being written": "frame.contentDocument.open(); frame.contentDocument.write('<p>In the');",
    "opened and empty": "frame.contentDocument.open();",
    "taken out": "const gone = frame.contentDocument; frame.remove(); gone.body.textContent = 'gone';",
}


@pytest.mark.parametrize("kind", FRAMES)
def test_a_frame_with_no_body_stops_no_reader(tmp_path: Path, kind: str) -> None:
    calls = ",".join(f"{name}: () => walker.{call}" for name, call in TABLE["readers"].items())
    expression = f"""(async () => {{
      const read = async (framed) => {{
        document.body.innerHTML = '<p>Before it</p><button>Send it</button><div role="textbox" id="otp">{TABLE["value"]}</div>';
        const frame = document.createElement("iframe");
        const load = (type, text) => new Promise((done) => {{
          frame.onload = done;
          frame.src = URL.createObjectURL(new Blob([text], {{ type }}));
        }});
        if (framed) {{ document.body.append(frame); {FRAMES[kind]} }}
        document.body.append("After it");
        const walker = {ops.WALKER_SOURCE}, readers = {{{calls}}}, out = {{}};
        for (const name of Object.keys(readers)) {{
          try {{ out[name] = JSON.stringify(readers[name]()); }} catch (e) {{ out[name] = "threw " + e; }}
        }}
        return out;
      }};
      return [await read(false), await read(true)];
    }})()"""
    alone, framed = _in_chromium(tmp_path, expression)
    for name, answer in framed.items():
        assert not answer.startswith("threw"), (name, answer)
        assert TABLE["value"] not in answer, name
    for name in ("text", "probe", "cells", "present", "until"):
        assert framed[name] == alone[name]
    assert "Before it" in framed["read"] and "After it" in framed["read"]


def test_a_name_that_hides_a_member_of_the_document_does_not_reach_the_walker(
    tmp_path: Path,
) -> None:
    """In the isolated world a form named ``host`` cannot send the walk upwards round again."""
    names = ("host", "parentNode", "assignedSlot", "defaultView", "nodeType", "body")
    body = 'Enter the code <span role="textbox" id="otp">493021</span>' + "".join(
        f'<form name="{name}"></form><img name="{name}">' for name in names
    )
    expression = f"[{ops.WALKER_SOURCE}.read(null).content, {ops.WALKER_SOURCE}.textPresent('Enter the code')]"
    assert _in_chromium(tmp_path, expression, body) == ["Enter the code", True]


def test_a_control_that_holds_no_value_keeps_its_name_whatever_it_is_called(
    tmp_path: Path,
) -> None:
    """A button, a link, a heading and an input that is only pressed or ticked."""
    expression = f"""{json.dumps(TABLE["controls"])}.map(({{ html, role, name }}) => {{
      const walker = {ops.WALKER_SOURCE};
      document.body.innerHTML = html;
      const el = document.body.firstElementChild, box = el.getBoundingClientRect();
      const row = walker.observe({{ table: true }}).elements[0];
      const picked = walker.pick(box.left + box.width / 2, box.top + box.height / 2);
      const own = !html.startsWith("<input");
      return {{
        outline: walker.snapshot().nodes.map((n) => [n.role, n.name]),
        table: role === "heading" || row.name === name,
        pick: picked.ok && (!own || picked.text === name),
        probe: !own || walker.observe({{ read: [{{ name: "t", sel: "body > *" }}] }}).read.t === name,
        counts: [walker.secretValues(), walker.passwordBoxes(), {_mask()}.named.length],
      }};
    }})"""
    for control, got in zip(TABLE["controls"], _in_chromium(tmp_path, expression), strict=True):
        assert got == {
            "outline": [[control["role"], control["name"]]],
            "table": True,
            "pick": True,
            "probe": True,
            "counts": [0, 0, 0],
        }, control


@pytest.mark.parametrize("kind", ["checkbox", "radio", "submit", "button", "reset", "image"])
def test_the_census_and_the_worker_pass_an_input_that_holds_no_typed_value(kind: str) -> None:
    node = {"nodeName": "INPUT", "attributes": ["name", "token", "type", kind.upper()]}
    assert dom_census.is_secret_field(node) is False
    assert helper_worker._secret_attrs(node) is False
    # A textarea has no type: the attribute on one changes nothing.
    area = {**node, "nodeName": "TEXTAREA"}
    assert dom_census.is_secret_field(area) is True
    assert helper_worker._secret_attrs(area) is True


#: Every member the walker reads, taken from its source: a form's control of that name
#: hides the form's own member.
MEMBERS = sorted(set(re.findall(r"\.([A-Za-z]+)", ops.WALKER_SOURCE)))


def test_a_forms_control_named_like_a_member_neither_stops_a_reader_nor_shows_the_field(
    tmp_path: Path,
) -> None:
    calls = ",".join(f"{name}: () => walker.{call}" for name, call in TABLE["readers"].items())
    expression = f"""(() => {{
      const walker = {ops.WALKER_SOURCE}, value = {json.dumps(TABLE["value"])};
      const readers = {{{calls},
        words: () => walker.textPresent("Enter the code"),
        read_words: () => walker.read(null).content.includes("Enter the code"),
        text_words: () => walker.observe({{ text: true }}).text.includes("Enter the code"),
        outline_words: () => walker.snapshot().nodes.some((n) => n.name === "Send it") }};
      const members = {json.dumps(MEMBERS)}.filter((name) => name in document.createElement("form"));
      const bad = [];
      for (const name of members) for (const attrs of ['', ' tabindex="0" class="c" contenteditable="true" id="otp"']) {{
        const field = attrs ? value : '<span role="textbox" id="otp">' + value + "</span>";
        document.body.innerHTML = `<form${{attrs}}>Enter the code ${{field}}<input name="${{name}}">` +
          "<button>Send it</button></form>";
        for (const reader of Object.keys(readers)) {{
          let out;
          try {{ out = readers[reader](); }} catch (e) {{ bad.push([name, reader, String(e)]); continue; }}
          const words = reader.endsWith("words");
          if (attrs && words) continue;
          const shows = out === true || (reader === "locate" ? out.length > 0 : JSON.stringify(out).includes(value));
          if (shows !== words) bad.push([name, reader, attrs ? "form is the field" : "field in the form"]);
        }}
      }}
      return [members.length, bad];
    }})()"""
    count, bad = _in_chromium(tmp_path, expression)
    assert count > 30
    assert bad == []


def test_text_beside_a_secret_field_is_read_in_the_case_it_is_drawn_in(tmp_path: Path) -> None:
    expression = f"""["uppercase", "lowercase", "capitalize", "none"].map((how) => {{
      const text = "Next STEP: well-known (first) don't 3rd";
      const p = document.createElement("p");
      p.style.textTransform = how;
      p.append(text);
      document.body.replaceChildren(p);
      const drawn = p.innerText;
      const field = document.createElement("span");
      field.id = "otp";
      field.setAttribute("role", "textbox");
      p.append(field);
      return [drawn, {ops.WALKER_SOURCE}.read(null).content];
    }})"""
    assert all(read == drawn for drawn, read in _in_chromium(tmp_path, expression))


@pytest.mark.parametrize("name", [*SECRET_NAMES, *TABLE["ordinary"]])
def test_the_census_and_the_worker_know_every_spelling_of_a_secret_name(name: str) -> None:
    node = {"nodeName": "INPUT", "attributes": ["name", name]}
    assert dom_census.is_secret_field(node) is (name in SECRET_NAMES)
    assert helper_worker._secret_attrs(node) is (name in SECRET_NAMES)


def test_two_attributes_never_join_into_one_secret_name() -> None:
    node = {"nodeName": "INPUT", "attributes": ["name", "api", "id", "key"]}
    assert dom_census.is_secret_field(node) is False
    assert helper_worker._secret_attrs(node) is False
