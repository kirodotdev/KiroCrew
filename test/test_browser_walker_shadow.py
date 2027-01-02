"""The snapshot walker in a real headless Chromium, on a web-component dialog.

Alaska Airlines draws its fare upsell as ``<fs-auro-dialog>``: a 0-px-high host
whose open shadow root holds a fixed dialog with a ``<slot>``, and the dialog's
content (a scroll box) is the host's light-DOM child. Its buttons are
``<auro-button>``s: an inner shadow ``<button>`` around a ``<slot>``, labelled by
the host's text. ``offsetParent`` is null across the shadow boundary and a shadow
button's own ``textContent`` holds no slotted text, so the walker judges
visibility with ``checkVisibility()`` and names through ``assignedNodes()``.

The browser is pinned, never searched for: set ``KIROCREW_TEST_CHROMIUM`` to a
Chromium binary to run this test, which skips without it. The same page shape
runs on every CI host in ``website/src/test/snapshotWalker.shadowDom.test.ts``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from spawn_test_helpers import unblocked_signals

from kiro_crew.browser_harness import html_read, ops
from kiro_crew.browser_harness.relay import CdpRelay

CHROMIUM_ENV = "KIROCREW_TEST_CHROMIUM"
#: The walker in a world its html reader was installed in, as ``ops._read`` leaves it.
HTML_WALKER = f"({html_read.INSTALL}, {ops.WALKER_SOURCE})"
#: The html-read checks run only on the Chromium binary pinned in the variable.
needs_chromium = pytest.mark.skipif(
    not os.environ.get(CHROMIUM_ENV), reason=f"needs a Chromium binary pinned in {CHROMIUM_ENV}"
)

PAGE = """<!doctype html><html><body style="margin:0">
<script>
class XButton extends HTMLElement {
  constructor() { super(); this.attachShadow({mode: 'open'}).innerHTML =
    '<button style="padding:8px"><span style="overflow:hidden"><slot></slot></span></button>'; }
}
class XDialog extends HTMLElement {
  constructor() { super(); this.attachShadow({mode: 'open'}).innerHTML =
    '<div style="position:fixed;top:40px;left:40px;width:400px;height:200px;background:#fff"><slot></slot></div>'; }
}
class XLabel extends HTMLElement {
  constructor() { super(); this.attachShadow({mode: 'open'}).innerHTML =
    '<button style="padding:8px"><slot name="label"></slot><slot style="display:none"></slot></button>'; }
}
customElements.define('x-button', XButton);
customElements.define('x-dialog', XDialog);
customElements.define('x-label', XLabel);
</script>
<main><p>Fares</p><x-button id="cart">Add to cart</x-button>
<x-button id="pay">Pay<textarea style="display:none">tok-in-markup</textarea><span hidden>note-hidden</span></x-button>
<x-button>Continue <span style="display:contents">to seats</span></x-button>
<x-button>$1<span>.99</span></x-button>
<x-label><span slot="label">Book</span>stray-text</x-label></main>
<x-dialog style="display:block;height:0"><div style="position:relative;overflow:auto;height:180px">
  <h2>Get your money back</h2><x-button>Continue with flights</x-button></div></x-dialog>
<div style="display:none"><button>Hidden away</button></div>
</body></html>"""

_INPUT_TYPES = (
    "button checkbox color date datetime-local email file hidden image month number password"
    " radio range reset search submit tel text time url week"
).split()


def _value_carriers(name: str) -> str:
    inputs = "".join(
        (
            f'<input type="{input_type}" name="{name}" value="' f'{input_type.upper()}-LABEL">'
            if input_type in {"button", "reset", "submit"}
            else f'<input type="{input_type}" name="{name}" ' 'value="CONTROL-STATE-SENTINEL">'
        )
        for input_type in _INPUT_TYPES
    )
    option_label = (
        f"SECRET-{name.upper()}-OPTION-LABEL"
        if name.startswith("apiToken")
        else "plain option label"
    )
    return (
        inputs
        + f'<textarea name="{name}">CONTROL-STATE-SENTINEL</textarea>'
        + f'<select name="{name}"><optgroup value="CONTROL-STATE-SENTINEL">'
        + f'<option value="CONTROL-STATE-SENTINEL">{option_label}</option></optgroup></select>'
        + '<datalist><option value="CONTROL-STATE-SENTINEL">choice</option></datalist>'
        + '<button value="CONTROL-STATE-SENTINEL">button label</button>'
        + '<output value="CONTROL-STATE-SENTINEL">output label</output>'
        + '<meter value="CONTROL-STATE-SENTINEL">meter label</meter>'
        + '<progress value="CONTROL-STATE-SENTINEL">progress label</progress>'
        + '<ol><li value="CONTROL-STATE-SENTINEL">item</li></ol>'
        + '<data value="CONTROL-STATE-SENTINEL">data label</data>'
        + f'<object><param name="{name}" value="CONTROL-STATE-SENTINEL"></object>'
        + "".join(
            f'<div role="{role}" name="{name}" value="CONTROL-STATE-SENTINEL" '
            'aria-valuenow="CONTROL-STATE-SENTINEL" '
            'aria-valuetext="CONTROL-STATE-SENTINEL">role label</div>'
            for role in ("slider", "spinbutton", "combobox", "textbox")
        )
    )


HTML_READ_PAGE = (
    "<!doctype html><html><body><p>kept prose</p>"
    + _value_carriers("quantity")
    + _value_carriers("apiToken")
    + "<template>"
    + _value_carriers("quantity")
    + _value_carriers("apiTokenTemplate")
    + "</template>"
    + "".join(
        f'<{tag}><input value="RAW-TEXT-SENTINEL"></{tag}>'
        for tag in (
            "script",
            "style",
            "xmp",
            "iframe",
            "noembed",
            "noframes",
            "noscript",
            "textarea",
        )
    )
    + '<plaintext><input value="RAW-TEXT-SENTINEL"></plaintext></body></html>'
)

_LISTENING = re.compile(rb"DevTools listening on (ws://\S+)")


@contextlib.asynccontextmanager
async def chromium_relay(binary: str, profile: Path, *flags: str) -> AsyncIterator[CdpRelay]:
    """A relay to a headless Chromium of its own, started with *flags* too, which ends
    with the block."""
    with unblocked_signals():
        proc = await asyncio.create_subprocess_exec(
            binary,
            "--headless=new",
            "--no-first-run",
            "--disable-gpu",
            "--no-sandbox",
            "--remote-debugging-port=0",
            f"--user-data-dir={profile}",
            *flags,
            "about:blank",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            # The browser's per-user state outside --user-data-dir (NSS db, caches)
            # goes under HOME and XDG dirs: point them, and the CWD, into the test's
            # own directory so nothing outlives the run. Chromium's singleton socket
            # lives in TMPDIR and aborts on a path past the unix-socket limit, which
            # the runner's per-test temp base can exceed.
            cwd=str(profile.parent),
            env={
                **os.environ,
                "HOME": str(profile.parent / "home"),
                "XDG_CACHE_HOME": str(profile.parent / "cache"),
                "XDG_CONFIG_HOME": str(profile.parent / "config"),
                "TMPDIR": os.environ.get("KIROCREW_TEST_SHORT_TMP_ROOT") or tempfile.gettempdir(),
            },
        )
    relay = CdpRelay()
    drain: asyncio.Task[bytes] | None = None
    try:
        assert proc.stderr is not None
        url = None
        while url is None:
            line = await asyncio.wait_for(proc.stderr.readline(), 30)
            if not line:
                raise RuntimeError("chromium exited before it listened")
            found = _LISTENING.search(line)
            url = found.group(1).decode() if found else None
        # Keep reading so a chatty Chromium never blocks on a full pipe.
        drain = asyncio.ensure_future(proc.stderr.read())
        await relay.start(url)
        yield relay
    finally:
        await relay.close()
        if proc.returncode is None:
            proc.terminate()
        await asyncio.wait_for(proc.wait(), 30)
        if drain is not None:
            await drain


async def evaluate_in_chromium(
    binary: str, profile: Path, page: str, expression: str, *, isolated: bool = False
) -> Any:
    """The value of *expression* in *page*, loaded in a headless Chromium of its own.
    With *isolated* it runs in an isolated world, as the walker does in the product."""
    async with chromium_relay(binary, profile) as relay:
        target = (await relay.send("Target.createTarget", {"url": "about:blank"}))["targetId"]

        async def ignore(_msg: dict[str, Any]) -> None:
            return None

        sid = await relay.attach(target, ignore)
        tree = await relay.send("Page.getFrameTree", {}, sid)
        frame = tree["frameTree"]["frame"]["id"]
        # Parses and runs the page's scripts before it answers, so the custom
        # elements are defined and upgraded by the time the walker runs.
        await relay.send("Page.setDocumentContent", {"frameId": frame, "html": page}, sid)
        params: dict[str, Any] = {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": True,
        }
        if isolated:
            world = await relay.send(
                "Page.createIsolatedWorld", {"frameId": frame, "worldName": "kirocrew_test"}, sid
            )
            params["contextId"] = world["executionContextId"]
        out = await relay.send(
            "Runtime.evaluate",
            params,
            sid,
        )
        assert "exceptionDetails" not in out, out["exceptionDetails"]
        return out["result"]["value"]


def test_a_slotted_web_component_dialog_and_its_buttons_are_in_the_snapshot(
    tmp_path: Path,
) -> None:
    binary = os.environ.get(CHROMIUM_ENV, "")
    if not binary:
        pytest.skip(f"{CHROMIUM_ENV} is not set")
    outline = f"{ops.WALKER_SOURCE}.snapshot()"
    nodes = asyncio.run(evaluate_in_chromium(binary, tmp_path / "profile", PAGE, outline))["nodes"]
    buttons = [n["name"] for n in nodes if n["role"] == "button"]
    # A shadow <button> is named by the text slotted into it.
    assert "Add to cart" in buttons
    # Slotted field text and hidden slotted text never join a name.
    assert "Pay" in buttons
    assert not any("tok-in-markup" in b or "note-hidden" in b for b in buttons)
    # A display:contents wrapper's text counts; pieces join as drawn; a hidden
    # slot adds nothing.
    assert "Continue to seats" in buttons
    assert "$1.99" in buttons
    assert "Book" in buttons
    # The dialog slotted into a fixed shadow box is walked, buttons and heading.
    assert "Continue with flights" in buttons
    assert any(n["role"] == "heading" and n["name"] == "Get your money back" for n in nodes)
    # display: none still hides.
    assert "Hidden away" not in buttons
    assert all(n.get("ref") for n in nodes if n["role"] == "button")


@needs_chromium
def test_html_read_blanks_control_state_raw_text_bodies_and_template_content(
    tmp_path: Path,
) -> None:
    binary = os.environ[CHROMIUM_ENV]
    out = asyncio.run(
        evaluate_in_chromium(
            binary,
            tmp_path / "html-profile",
            HTML_READ_PAGE,
            f"{HTML_WALKER}.read(null, 'html')",
        )
    )
    assert out["ok"] is True
    html = out["content"]
    for sentinel in ("CONTROL-STATE", "RAW-TEXT", "LABEL", "kept prose", "TEMPLATE"):
        assert sentinel not in html, html
    assert "<p>\u2026</p>" in html and "<button>\u2026</button>" in html
    assert "<template></template>" in html


@needs_chromium
def test_html_read_drops_an_attribute_name_set_attribute_refuses(tmp_path: Path) -> None:
    binary = os.environ[CHROMIUM_ENV]
    page = (
        '<!doctype html><html><head><base href="https://site.example/app/"></head>'
        '<body><div @keydown="ATTR-NAME-SECRET" '
        '@click.prevent="/go?token=ATTR-URL-SECRET&amp;v=2">kept text</div>'
        '<a href="https:\\\\alice:BS-1@files.example/report">a</a>'
        '<a href="http://[::1?token=BAD-1">b</a>'
        '<img data-src="//user:DSRC-1@cdn.example/a.png">'
        '<div data-z="https://u:SP-4 PART@h.example/">z</div>'
        '<div id="t" title="note: plain" data-next="/relative/page">k</div></body></html>'
    )
    out = asyncio.run(
        evaluate_in_chromium(
            binary, tmp_path / "attr-profile", page, f"{HTML_WALKER}.read(null, 'html')"
        )
    )
    assert out["ok"] is True
    html = out["content"]
    for secret in ("ATTR-NAME-SECRET", "ATTR-URL-SECRET", "@click", "alice", "BS-1", "BAD-1"):
        assert secret not in html
    for secret in ("user", "DSRC-1", "SP-4", "PART", "note: plain"):
        assert secret not in html
    assert 'href="https://files.example/report"' in html
    assert '<a href="">\u2026</a>' in html
    assert "<img><div>\u2026</div>" in html
    assert '<div id="t">\u2026</div>' in html
    assert "<body><div>\u2026</div>" in html


@needs_chromium
def test_html_read_keeps_only_the_listed_attributes(tmp_path: Path) -> None:
    binary = os.environ[CHROMIUM_ENV]
    page = (
        '<!doctype html><html><head><base href="https://site.example/app/">'
        '<meta name="description" content="META-1"></head><body>'
        '<img id="i" data-srcset="/a.png 1x, //alice:LIST-1@cdn.example/b.png 2x" '
        'srcset="/a.png 1x, //bob:LIST-2@cdn.example/b.png 2x" src="/a.png?sig=LIST-5#f">'
        '<a id="p" href="/x?token=LIST-6#t" ping="/a //carol:LIST-3@h.example/b" '
        'style="color:red" onclick="steal(\'LIST-4\')" data-kind="card">p</a>'
        '<select id="s" data-kc-asked><option value="v" label="ASKED-LABEL" selected>'
        "ASKED-OPTION</option></select>"
        # A form's named controls shadow its own members (`form.attributes`).
        '<form id="f" action="/post?csrf=FORM-1" data-x="FORM-2" onsubmit="FORM-3">'
        '<input name="attributes"><input name="removeAttributeNode">'
        '<input name="removeAttributeNS"></form>'
        '<form id="g" data-x="FORM-4"><input id="attributes"></form>'
        # Controls named for the secret-field climb's steps, and an image named like
        # one: in the walker's isolated world, where the product reads, the climb ends.
        '<form id="h"><input name="parentNode"><input name="assignedSlot"></form>'
        '<img name="assignedSlot">'
        '<img alt=\'{"api_key":"ALT-1"}\' class="a [&amp;_svg]:size-4 b">'
        "</body></html>"
    )
    expression = f"{HTML_WALKER}.read(null, 'html')"
    out = asyncio.run(
        evaluate_in_chromium(binary, tmp_path / "allow-profile", page, expression, isolated=True)
    )
    assert out["ok"] is True
    html = out["content"]
    for secret in ("alice", "LIST-1", "bob", "LIST-2", "carol", "LIST-3", "LIST-4", "LIST-5"):
        assert secret not in html
    for secret in ("LIST-6", "META-1", "FORM-1", "FORM-2", "FORM-3", "FORM-4", "ALT-1", "ASKED"):
        assert secret not in html
    for dropped in ("data-srcset", "srcset", "ping", "style", "onclick", "data-kind", "selected"):
        assert f" {dropped}=" not in html
    assert " data-kc-asked=" not in html and " content=" not in html
    assert '<base><meta name="description">' in html
    assert '<img id="i" src="https://site.example/a.png">' in html
    assert '<a id="p" href="https://site.example/x">\u2026</a>' in html
    # The asked select holds its option, by the rule the text read uses.
    assert '<select id="s"></select>' in html
    assert (
        '<form id="f" action="https://site.example/post"><input name="attributes">'
        '<input name="removeAttributeNode"><input name="removeAttributeNS"></form>'
        '<form id="g"><input id="attributes"></form>' in html
    )
    assert (
        '<form id="h"><input name="parentNode"><input name="assignedSlot"></form>'
        '<img name="assignedSlot">' in html
    )
    assert '<img class="a b">' in html


@needs_chromium
def test_html_read_reads_no_member_a_named_control_or_element_shadows(tmp_path: Path) -> None:
    binary = os.environ[CHROMIUM_ENV]
    page = (
        '<!doctype html><html><head><base href="https://site.example/app/"></head><body>'
        '<form id="a" role="button" aria-label="Go"><a href="rel/a">a</a></form>'
        '<form id="b"><a href="/b?t=B-1">b</a></form><form id="c"><i>c</i></form>'
        '<embed><a href="rel/z">z</a></body></html>'
    )
    controls = {
        "a": "localName ownerDocument outerHTML querySelectorAll matches",
        "b": "getAttribute hasAttribute tagName isContentEditable",
        "c": "nodeType",
    }
    late = {
        f"document.getElementById('{form}')": "".join(f'<input name="{n}">' for n in names.split())
        for form, names in controls.items()
    }
    late["document.body"] = (
        '<img name="documentElement"><img name="baseURI"><img name="createTreeWalker">'
        '<img name="defaultView"><form name="implementation"></form>'
    )
    # The snapshot, the shared walker, reads some of these members off what it
    # walks (`tagName`, `getAttribute`, `ownerDocument`), so the named controls and
    # elements go in after it has given form a its ref.
    plant = "".join(f"{at}.insertAdjacentHTML('beforeend', '{tags}');" for at, tags in late.items())
    expression = (
        f"(function () {{ var w = {HTML_WALKER};"
        " var ref = w.snapshot().nodes.filter(function (n) { return n.name === 'Go'; })[0].ref;"
        f" {plant} return {{ whole: w.read(null, 'html'), ref: w.read(ref, 'html') }}; }})()"
    )
    both = asyncio.run(evaluate_in_chromium(binary, tmp_path / "named-profile", page, expression))
    whole, scoped = both["whole"], both["ref"]
    assert whole["ok"] is True and whole["content"].startswith("<html"), whole
    html = whole["content"]
    form_a = (
        '<form id="a" role="button"><a href="https://site.example/app/rel/a">\u2026</a>'
        '<input name="localName"><input name="ownerDocument"><input name="outerHTML">'
        '<input name="querySelectorAll"><input name="matches"></form>'
    )
    assert scoped["ok"] is True and scoped["content"] == form_a, scoped
    # The walker's field rule reads a form past its controls, as the text read does,
    # so forms b and c are not protected fields and keep their markup.
    form_b = (
        '<form id="b"><a href="https://site.example/b">\u2026</a><input name="getAttribute">'
        '<input name="hasAttribute"><input name="tagName"><input name="isContentEditable"></form>'
    )
    assert (
        form_a in html
        and form_b + '<form id="c"><i>\u2026</i><input name="nodeType"></form>' in html
    ), html
    assert "B-1" not in html and 'href="https://site.example/app/rel/z"' in html
    assert '<img name="documentElement">' in html and whole["skippedFrames"] == 1


@needs_chromium
def test_html_read_empties_the_chosen_option_copy_a_select_makes_again(tmp_path: Path) -> None:
    """A copied option that loses `selected` makes Chromium copy the newly chosen
    option into `selectedcontent`; every `selectedcontent` comes back empty. The
    person's pick in `#d` is a span where the copy's default is a text, and the
    copy still pairs with the page."""
    binary = os.environ[CHROMIUM_ENV]
    page = (
        "<!doctype html><html><body>"
        '<select id="s" name="apiToken"><button><selectedcontent></selectedcontent></button>'
        '<option>FIRST-OPTION<b title="OPTION-TITLE">FIRST-BOLD</b></option>'
        "<option selected>CHOSEN-OPTION</option></select>"
        '<select id="d"><button><selectedcontent></selectedcontent></button>'
        "<option selected disabled>CHOOSE-OPTION</option>"
        '<option><span title="LATER-TITLE">LATER-TEXT</span></option></select>'
        "<script>document.getElementById('d').selectedIndex = 1</script>"
        "</body></html>"
    )
    # The walker runs only where the page has the customizable select, so a
    # browser without it skips instead of failing on markup it parses otherwise.
    read = f"{HTML_WALKER}.read(null, 'html')"
    expression = (
        "(function () { var c = CSS.supports('appearance', 'base-select');"
        f" return {{ customizable: c, read: c ? {read} : null }}; }})()"
    )
    both = asyncio.run(evaluate_in_chromium(binary, tmp_path / "chosen-profile", page, expression))
    if not both["customizable"]:
        pytest.skip("this Chromium has no customizable select (appearance: base-select)")
    out = both["read"]
    assert out["ok"] is True
    html = out["content"]
    for secret in ("OPTION", "TITLE", "FIRST-BOLD", "LATER-TEXT"):
        assert secret not in html
    # A secret-named select holds its options, by the rule the text read uses: all go.
    assert '<select id="s" name="apiToken"></select>' in html
    assert (
        '<select id="d"><button><selectedcontent></selectedcontent></button>'
        '<option disabled="">\u2026</option><option><span>\u2026</span></option></select>' in html
    )
    assert re.findall(r"<selectedcontent>(.*?)</selectedcontent>", html) == [""]


#: Every kind of text node a light DOM holds, under every parent a parser or a
#: script can leave one in, once each; every character of every one is from
#: `WORD` (`W` in the page), which no tag or kept attribute here holds. Each case
#: is its own script, so one an engine refuses cannot stop the others; the read's
#: probe says each node was made.
WORD = "\u1e9e\u01c2"
MARK_PAGE = """<!doctype html><html><head><title>W</title><style>.caps{text-transform:uppercase}
</style></head><body><p id="p">W</p><p>ghp_<span class="caps">W</span></p>
<select id="s1"><option>W</option>W</select><select><optgroup label="g">W<option>W</option></optgroup></select>
<table><colgroup id="cg"><col></colgroup><tr><td>W</td></tr></table>
<svg id="svg" width="200" height="20"><desc>W</desc><text x="0" y="15">W</text></svg><math><mtext>W</mtext></math>
<noscript>W</noscript><textarea>W</textarea><xmp>W</xmp><template id="tpl">W<!--W--></template><p id="cd"></p>
<closed-host id="hid"><b>W</b></closed-host><field-host id="fh"><a href="https://site.example/x">W</a></field-host>
<no-slot id="ns"><i>W</i></no-slot><details><summary>W</summary>W</details><ruby>W<rt>W</rt></ruby>
<p hidden>W</p><p style="display:none">W</p><button>W</button><pre>
W</pre><p is="x-is">W</p><form><input name="removeChild"><!--W-->W</form>
<script>document.getElementById('s1').prepend(Object.assign(document.createElement('button'), {textContent: 'W'}));</script>
<script>document.getElementById('p').append(document.createProcessingInstruction('kc', 'W'));</script>
<script>document.getElementById('cg').append('W'); document.getElementById('svg').append('W');</script>
<script>var x = new DOMParser().parseFromString('<x/>', 'application/xml');
document.getElementById('cd').append(x.createCDATASection('W'));
var h = document.getElementById('hid'); h.append(x.createCDATASection('W'));
h.attachShadow({mode: 'closed'}).innerHTML = '<div role="textbox" data-kc-asked><slot></slot></div>';
var f = document.getElementById('fh'); f.prepend(x.createCDATASection('W'));
f.attachShadow({mode: 'open'}).innerHTML = '<div role="textbox" data-kc-asked><slot></slot></div>';</script>
<script>document.getElementById('ns').attachShadow({mode: 'open'}).innerHTML = '<b>no slot</b>';</script>
</body></html>""".replace("W", WORD)


@needs_chromium
def test_html_read_leaves_out_every_character_of_every_text_node(tmp_path: Path) -> None:
    binary = os.environ[CHROMIUM_ENV]
    expression = (
        f"(function () {{ var d = document, out = {HTML_WALKER}.read(null, 'html');"
        " out.probe = [d.getElementById('p').lastChild.nodeType,"
        " d.getElementById('cd').firstChild.nodeType, d.getElementById('hid').lastChild.nodeType,"
        " d.getElementById('fh').firstChild.nodeType, d.getElementById('s1').lastChild.nodeType];"
        " return out; })()"
    )
    out = asyncio.run(
        evaluate_in_chromium(binary, tmp_path / "mark-profile", MARK_PAGE, expression)
    )
    assert out["ok"] is True and out["title"] == ""
    # A processing instruction, three CDATA sections and the stray select text.
    assert out["probe"] == [7, 4, 4, 4, 3], out["probe"]
    html = out["content"]
    assert not set(WORD) & set(html), html
    # Each text, white space between tags too, is one mark; script, style,
    # textarea and template bodies are empty.
    assert set(re.findall(r">([^<]*)<", html)) <= {"", "\u2026"}, html
    assert "ghp_" not in html and "x-is" not in html and "<!--" not in html
    assert '<template id="tpl"></template>' in html and "<script></script>" in html
    # Light DOM slotted into a protected field goes whole, attributes too.
    assert '<field-host id="fh"></field-host>' in html
    # The HTML serializer writes a CDATA section as the text it is; Chromium
    # writes its brackets around the mark.
    assert re.search(
        r'<closed-host id="hid"><b>\u2026</b>(\u2026|<!\[CDATA\[\u2026\]\]>)</closed-host>', html
    ), html
