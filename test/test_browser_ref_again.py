"""An op whose ref left the page runs on the element it named, or shows the page.

A page that draws a part of itself anew drops the elements the agent's refs name.
``ref_again`` looks for the one element that is the same now. What these tests pin:

* in a real Chromium, and in happy-dom on every CI host (``snapshotRefAgain.test.ts``), over
  one table: a row drawn again, sorted or pushed down keeps its button; another row, another
  item under the same buttons, one of two alike, and a field that masks its text now do not;
* the op runs once more on the element that was found, and sends once;
* otherwise the refusal carries the new snapshot, whose refs the next op can use;
* an op that was refused after it sent something is never repeated.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from test_browser_harness_ops import FakeBrowser
from test_browser_walker_shadow import CHROMIUM_ENV, evaluate_in_chromium, needs_chromium

from kiro_crew.browser_harness import ops, ref_again
from kiro_crew.mcp_tools import browser as browser_tool

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "browser_ref_again.json").read_text(encoding="utf-8")
)

#: Draws each case, notes it, draws it anew and answers what the ref's element stands in.
_TABLE = """(cases => {
  const walker = () => %s;
  %s();
  return cases.map(one => {
    document.body.innerHTML = one.shown;
    const ref = window.__kcNote(walker().snapshot()).nodes.filter(n => n.ref)[one.ref].ref;
    document.body.innerHTML = one.now;
    window.__kcNote(walker().snapshot());
    if (!window.__kcAgain(ref)) return null;
    const el = window.__kcRefs.get(ref);
    return el.closest("li, p, label").textContent.split(/\\s+/).join(" ").trim();
  });
})(%s)"""


@needs_chromium
def test_the_table_in_a_real_browser(tmp_path: Path) -> None:
    script = _TABLE % (ops.WALKER_SOURCE, ref_again.script(), json.dumps(CASES))
    page = "<!doctype html><html><body></body></html>"
    found = asyncio.run(
        evaluate_in_chromium(
            os.environ[CHROMIUM_ENV], tmp_path / "profile", page, script, isolated=True
        )
    )
    assert dict(zip([one["name"] for one in CASES], found)) == {
        one["name"]: one["in"] for one in CASES
    }


_FRAME = """(() => {
  const walker = () => %s, page = '<p>Name <button>Save</button></p>';
  %s();
  document.body.innerHTML = "<iframe></iframe>";
  const inside = document.querySelector("iframe").contentDocument;
  inside.body.innerHTML = page;
  const ref = window.__kcNote(walker().snapshot()).nodes.filter(n => n.ref && n.name === "Save")[0].ref;
  inside.body.innerHTML = page;
  const again = window.__kcNote(walker().snapshot()).nodes.filter(n => n.name === "Save").length;
  return [again, window.__kcAgain(ref)];
})()"""


@needs_chromium
def test_an_element_of_a_frame_is_not_looked_for_in_a_real_browser(tmp_path: Path) -> None:
    """The frame can show another record now, and its page may not say so."""
    script = _FRAME % (ops.WALKER_SOURCE, ref_again.script())
    page = "<!doctype html><html><body></body></html>"
    found = asyncio.run(
        evaluate_in_chromium(
            os.environ[CHROMIUM_ENV], tmp_path / "profile", page, script, isolated=True
        )
    )
    assert found == [1, False], "the outline shows the button, and the ref is refused"


class _Page(FakeBrowser):
    """A page that has drawn the element of ``e1`` anew: *found* says it is recognised."""

    def __init__(self, tmp_path: Path, *, found: bool) -> None:
        super().__init__(tmp_path)
        self.found = found
        self.pointed = False
        self.asked: "list[str]" = []
        self.page["snapshot"] = {
            "url": "https://example.com/",
            "title": "People",
            "nodes": [{"role": "button", "name": "Delete", "ref": "e7"}],
        }
        self.page["resolve"] = lambda ref, scroll=True: (
            {"ok": True, "x": 5, "y": 6} if self.pointed else {"ok": False, "code": "ref_stale"}
        )

    async def call(self, helper: str, **kwargs: Any) -> Any:
        expression = str(kwargs.get("expression", ""))
        if helper == "js_isolated" and expression.startswith("window.__kcAgain"):
            self.asked.append(expression)
            self.pointed = self.found
            return self.found
        return await super().call(helper, **kwargs)


def _run(page: FakeBrowser, op: str, **args: Any) -> dict[str, Any]:
    return asyncio.run(ops.run_op(op, args, page.ctx()))


def test_the_op_runs_once_more_on_the_element_it_named(tmp_path: Path) -> None:
    page = _Page(tmp_path, found=True)
    out = _run(page, "click", ref="e1")
    assert out["ok"] is True and "snapshot" not in out
    assert page.asked == ['window.__kcAgain("e1")']
    assert page.helper_names().count("click") == 1


def test_a_ref_that_cannot_be_told_is_refused_with_the_page_as_it_is(tmp_path: Path) -> None:
    page = _Page(tmp_path, found=False)
    out = _run(page, "click", ref="e1")
    assert (out["ok"], out["code"]) == (False, "ref_stale")
    assert "[ref=e7]" in out["snapshot"]
    assert page.asked == ['window.__kcAgain("e1")']
    assert "click" not in page.helper_names()
    text = browser_tool._settle("click", 200, out)
    assert text is not None and text.startswith("Error (ref_stale)")
    assert "Browser snapshot of https://example.com/ -- People" in text and "[ref=e7]" in text


def test_a_frames_ref_is_not_looked_for(tmp_path: Path) -> None:
    page = _Page(tmp_path, found=True)
    out = _run(page, "click", ref="f1e1")
    assert out["code"] == "ref_stale" and "[ref=e7]" in out["snapshot"]
    assert page.asked == []


def test_a_read_of_html_is_refused_without_the_words_of_the_page(tmp_path: Path) -> None:
    page = _Page(tmp_path, found=False)

    async def gone() -> dict[str, Any]:
        return ops.refusal("ref_stale", "gone")

    args = {"ref": "e1", "format": "html"}
    assert "snapshot" not in asyncio.run(ref_again.run(page.ctx(), "read", args, gone))
    refused = ops.refusal("popup_opened", "a popup window opened")
    assert asyncio.run(ref_again.moved(page.ctx(), args, refused)) == refused


def test_a_paste_the_page_has_had_is_not_repeated(tmp_path: Path) -> None:
    """Its handler drew the field anew, so the text can not follow by the keyboard."""
    page = _Page(tmp_path, found=True)
    focused = iter([{"ok": True, "focused": True, "activeTag": "div"}])
    page.page["focus"] = lambda *_: next(focused, {"ok": False, "code": "ref_stale"})
    page.page["activeField"] = {"focused": True, "password": False, "tag": "div"}
    page.page["paste"] = {"ok": True, "handled": False}
    out = _run(page, "paste", ref="e1", text="x")
    assert (out.get("code"), out.get("sent")) == ("ref_stale", True), out
    assert page.asked == []


def test_a_drag_is_not_made_again(tmp_path: Path) -> None:
    """Its other end can be a point, where another thing can be by now."""
    page = _Page(tmp_path, found=True)
    out = _run(page, "drag", ref="e1", to_x=5, to_y=9)
    assert out["code"] == "ref_stale" and "[ref=e7]" in out["snapshot"]
    assert page.asked == []


def test_an_op_that_sent_something_is_not_repeated(tmp_path: Path) -> None:
    page = _Page(tmp_path, found=True)
    ran: list[int] = []

    async def act() -> dict[str, Any]:
        ran.append(1)
        return {**ops.refusal("ref_stale", "gone"), "sent": True}

    out = asyncio.run(ref_again.run(page.ctx(), "type", {"ref": "e1", "text": "x"}, act))
    assert ran == [1] and page.asked == [] and out["sent"] is True


def test_every_refusal_after_input_says_that_it_was_sent() -> None:
    from kiro_crew.browser_harness import frame_check, type_steps

    async def gone() -> dict[str, Any]:
        return ops.refusal("ref_stale", "gone")

    assert asyncio.run(frame_check.after_input(gone(), "x was typed"))["sent"] is True
    assert type_steps._ran_steps_refusal(ops.refusal("ref_stale", "gone"), 1)["sent"] is True


def test_a_snapshot_whose_script_fails_is_still_a_snapshot(tmp_path: Path) -> None:
    page = _Page(tmp_path, found=True)

    async def broken(helper: str, **kwargs: Any) -> Any:
        if str(kwargs.get("expression", "")).startswith(ref_again.script()):
            raise RuntimeError("the page is leaving")
        return await _Page.call(page, helper, **kwargs)

    ctx = page.ctx()
    ctx.helper = broken
    assert asyncio.run(ops.run_op("snapshot", {}, ctx))["ok"] is True


def test_a_step_aimed_at_the_page_before_a_popup_gets_the_page_the_tab_is_on(
    tmp_path: Path,
) -> None:
    page = _Page(tmp_path, found=True)
    refused = ops.refusal("popup_opened", "a popup window opened")
    out = asyncio.run(ref_again.moved(page.ctx(), {}, refused))
    assert (out["ok"], out["code"]) == (False, "popup_opened")
    assert "[ref=e7]" in out["snapshot"]
    page.page["snapshot"] = None
    assert asyncio.run(ref_again.moved(page.ctx(), {}, refused)) == refused
