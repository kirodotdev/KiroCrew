"""Out-of-process frames nested at any depth attach to the live stream, and a
screenshot is allowed on a page with cross-origin frames only when the frame
inspector proves it checked every one of them (``FrameOps.coverage``).

A web editor such as Word on the web runs inside a cross-origin frame that holds
frames of its own. Before, any frame the top page could not read refused the
screenshot even with the live view open. Now each such frame, nested ones
included, is walked in its own session, and the refusal stands whenever the proof
falls short: a frame with no session, a count that cannot be taken, a field or
frame in a closed shadow root, or a frame on a URL the browse gate refuses.

A same-site frame (``b.lvh.me`` in ``a.lvh.me``, or the hidden frames of a cloud
console page) never gets a session of its own: Chrome keeps it in the tab's
process. It is read through the tab's session instead, under the same rules.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from browser_live_helpers import SESSION, make_stream

from kiro_crew.browser_harness import frames as fr
from kiro_crew.browser_harness import ops
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.asyncio

TOP = "top-session"


def _any_url(_url: str) -> bool:
    return True


def _not_ext(url: str) -> bool:
    """A browse gate that refuses the nested proxy frame's site."""
    return "ext.example" not in url


async def _allow_all(url: str, _frame: str = "") -> bool:
    """The frame gate ``FrameOps.coverage`` awaits, allowing every site."""
    return _any_url(url)


async def _refuse_ext(url: str, _frame: str = "") -> bool:
    """The frame gate ``FrameOps.coverage`` awaits, refusing the proxy frame's site."""
    return _not_ext(url)


def _attach(source: str, frame_id: str, sid: str) -> dict[str, Any]:
    return {
        "method": "Target.attachedToTarget",
        "sessionId": source,
        "params": {"sessionId": sid, "targetInfo": {"targetId": frame_id, "type": "iframe"}},
    }


def _detach(source: str, sid: str) -> dict[str, Any]:
    return {
        "method": "Target.detachedFromTarget",
        "sessionId": source,
        "params": {"sessionId": sid},
    }


def _el(name: str, **kw: Any) -> dict[str, Any]:
    node: dict[str, Any] = {"nodeName": name}
    attrs = kw.pop("attrs", None)
    if attrs:
        node["attributes"] = [x for kv in attrs.items() for x in kv]
    node.update(kw)
    return node


def _doc(*kids: dict[str, Any]) -> dict[str, Any]:
    return _el("#document", children=[_el("HTML", children=list(kids))])


def _closed(*kids: dict[str, Any]) -> dict[str, Any]:
    return _el(
        "DIV",
        shadowRoots=[
            {"nodeName": "#document-fragment", "shadowRootType": "closed", "children": list(kids)}
        ],
    )


class Relay:
    """Answers the CDP calls each frame session makes, from a table per session.

    A same-process frame's isolated world on a session reads that session's
    ``frames[<frame id>]`` table instead of the session's own; a frame with such a
    table is one the session's own document cannot read.
    """

    def __init__(self, sessions: dict[str, dict[str, Any]]) -> None:
        self.sessions = sessions
        self.calls: list[tuple[str, str]] = []
        self.worlds: dict[int, dict[str, Any]] = {}
        self.owners: dict[int, str] = {}

    async def send(self, method: str, params: dict[str, Any], sid: str) -> dict[str, Any]:
        self.calls.append((method, sid))
        s = self.sessions[sid]
        if method in s.get("fail", ()):
            raise RuntimeError(f"{method}: gone")
        if method == "Page.getFrameTree":
            kids = [
                {"frame": c if isinstance(c, dict) else {"id": c}} for c in s.get("children", ())
            ]
            frame = {"id": "F-" + sid, "url": s.get("url", ""), "securityOrigin": s.get("origin")}
            return {"frameTree": {"frame": frame, "childFrames": kids}}
        if method == "Page.createIsolatedWorld":
            inner = s.get("frames", {}).get(params.get("frameId"))
            if inner is None:
                return {"executionContextId": 7}
            ctx = 100 + len(self.worlds)
            self.worlds[ctx] = inner
            return {"executionContextId": ctx}
        if method == "Runtime.evaluate":
            table = self.worlds.get(params.get("contextId"), s)
            for name, value in table.get("walker", {}).items():
                if f".{name}(" in params["expression"]:
                    return {"result": {"value": value}}
            return {"result": {"value": 0}}
        if method == "DOM.getDocument":
            return {"root": s["root"]}
        if method == "DOM.performSearch":  # no slot on the page
            return {"searchId": "s", "resultCount": 0}
        if method in ("DOM.enable", "DOM.discardSearchResults", "DOM.disable"):
            return {}
        if method == "DOM.getFrameOwner":
            node = 9 + len(self.owners)
            self.owners[node] = params.get("frameId", "")
            return {"backendNodeId": node}
        if method == "DOM.resolveNode":
            return {"object": {"objectId": "owner:" + self.owners[params["backendNodeId"]]}}
        if method == "Runtime.callFunctionOn":
            frame_id = params["objectId"].split(":", 1)[1]
            return {"result": {"value": frame_id in s.get("frames", {})}}
        if method == "Runtime.releaseObject":
            return {}
        if method == "DOM.getBoxModel":
            return {"model": {"content": s["quad"]}}
        raise AssertionError(method)


def _word_page(**over: Any) -> tuple[fr.FrameOps, fr.FrameRegistry]:
    """The tab holds the editor frame (one session); the editor holds one nested
    cross-origin frame of its own (a second session); both read clean."""
    editor: dict[str, Any] = {
        "url": "https://usc-word-edit.officeapps.live.com/we/wordeditorframe.aspx?token=s3cret",
        "walker": {"unreadableFrames": 1, "framesSeen": 1},
        "root": _doc(_el("BODY", children=[_el("IFRAME")])),
    }
    proxy: dict[str, Any] = {
        "url": "https://ext.example/proxy",
        "walker": {"unreadableFrames": 0, "framesSeen": 0},
        "root": _doc(_el("BODY")),
    }
    editor.update(over.pop("editor", {}))
    proxy.update(over.pop("proxy", {}))
    reg = fr.FrameRegistry()
    reg.parent = TOP
    reg.handle(_attach(TOP, "editor", "s-editor"))
    reg.handle(_attach("s-editor", "proxy", "s-proxy"))
    top: dict[str, Any] = {"children": ["editor"]}
    top.update(over.pop("top", {}))
    relay = Relay({TOP: top, "s-editor": editor, "s-proxy": proxy})
    return fr.FrameOps(relay, TOP, reg, "W"), reg


TOP_ORIGIN = "http://a.lvh.me:8080"


def _same_site_page(*, sessions: Any = (), **frame: Any) -> tuple[fr.FrameOps, fr.FrameRegistry]:
    """The tab holds one hidden same-site frame (``b.lvh.me`` in ``a.lvh.me``),
    which no session holds; its own walk reads clean. *sessions* attach to the
    tab's session as ``(frame id, session id, table)``."""
    walker = {"unreadableFrames": 0, "framesSeen": 0}
    walker.update(frame.pop("walker", {}))
    child = {
        "id": "same-site",
        "url": "http://b.lvh.me:8080/",
        "securityOrigin": "http://b.lvh.me:8080",
    }
    child.update(frame)
    top = {"origin": TOP_ORIGIN, "children": [child], "frames": {"same-site": {"walker": walker}}}
    reg = fr.FrameRegistry()
    reg.parent = TOP
    tables: dict[str, dict[str, Any]] = {TOP: top}
    for frame_id, sid, table in sessions:
        reg.handle(_attach(TOP, frame_id, sid))
        tables[sid] = table
    return fr.FrameOps(Relay(tables), TOP, reg, "W"), reg


# ── the registry tracks frames nested at any depth ─────────────────────────


async def test_a_nested_frame_attaches_for_the_guards_but_gets_no_ref() -> None:
    reg = fr.FrameRegistry()
    reg.parent = TOP
    assert reg.handle(_attach(TOP, "editor", "s-editor")) == "s-editor"
    assert reg.handle(_attach("s-editor", "proxy", "s-proxy")) == "s-proxy"
    assert reg.frames() == [("editor", "s-editor")]
    assert reg.all_sessions() == [
        ("editor", "s-editor", TOP),
        ("proxy", "s-proxy", "s-editor"),
    ]
    assert reg.child_count(TOP) == 1 and reg.child_count("s-editor") == 1
    assert reg.tag_of("editor") == 1 and reg.frame_of(2) == ""
    assert reg.session_of("proxy") == ""


async def test_an_attach_from_a_session_the_stream_does_not_own_is_ignored() -> None:
    reg = fr.FrameRegistry()
    reg.parent = TOP
    assert reg.handle(_attach("stranger", "x", "s-x")) == ""
    assert reg.all_sessions() == []


async def test_a_detached_frame_takes_the_frames_inside_it_along() -> None:
    reg = fr.FrameRegistry()
    reg.parent = TOP
    reg.handle(_attach(TOP, "editor", "s-editor"))
    reg.handle(_attach("s-editor", "proxy", "s-proxy"))
    reg.handle(_attach("s-proxy", "deep", "s-deep"))
    reg.handle(_detach(TOP, "s-editor"))
    assert reg.all_sessions() == []


async def test_the_stream_turns_on_auto_attach_inside_each_attached_frame() -> None:
    stream, relay, _clock, _sink = make_stream()
    await stream.start()
    await relay.on_event(_attach(SESSION, "editor", "s-editor"))
    await asyncio.gather(*stream._attach_tasks)
    sids = [s for m, _p, s in relay.calls if m == "Target.setAutoAttach"]
    assert sids == [SESSION, "s-editor"]
    await stream.stop()


async def test_stop_cancels_an_auto_attach_still_in_flight() -> None:
    stream, relay, _clock, _sink = make_stream()
    await stream.start()
    gate = asyncio.Event()
    send = relay.send

    async def held(method: str, params: Any = None, session_id: Any = None) -> Any:
        if method == "Target.setAutoAttach" and session_id == "s-editor":
            await gate.wait()
        return await send(method, params, session_id)

    relay.send = held  # type: ignore[method-assign]
    await relay.on_event(_attach(SESSION, "editor", "s-editor"))
    (task,) = stream._attach_tasks
    await stream.stop()
    with pytest.raises(asyncio.CancelledError):
        await await_until(task, what="the nested-frame auto-attach task to cancel")
    assert not stream._attach_tasks


async def test_a_nested_frame_with_a_password_masks_its_top_frame_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream, relay, _clock, _sink = make_stream()
    await stream.start()
    stream.frames.handle(_attach(SESSION, "editor", "s-editor"))
    stream.frames.handle(_attach("s-editor", "proxy", "s-proxy"))

    async def mask_query(sid: str) -> Any:
        boxes = [[5.0, 5.0, 40.0, 10.0]] if sid == "s-proxy" else []
        return {"result": {"value": {"boxes": boxes}}}, False

    async def frame_box(self: Any, frame_id: str, where: Any) -> Any:
        assert (frame_id, where) == ("editor", ("s-editor", None))
        return [100.0, 50.0, 800.0, 600.0]

    monkeypatch.setattr(stream, "_mask_query", mask_query)
    monkeypatch.setattr(fr.FrameOps, "frame_box", frame_box)
    assert await stream._frame_boxes() == [[100.0, 50.0, 800.0, 600.0]]
    await stream.stop()


async def test_a_clean_nested_frame_masks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    stream, relay, _clock, _sink = make_stream()
    await stream.start()
    stream.frames.handle(_attach(SESSION, "editor", "s-editor"))
    stream.frames.handle(_attach("s-editor", "proxy", "s-proxy"))

    async def mask_query(_sid: str) -> Any:
        return {"result": {"value": {"boxes": []}}}, False

    monkeypatch.setattr(stream, "_mask_query", mask_query)
    assert await stream._frame_boxes() == []
    await stream.stop()


async def test_the_top_frame_of_a_deeply_nested_frame_is_found() -> None:
    reg = fr.FrameRegistry()
    reg.parent = TOP
    reg.handle(_attach(TOP, "editor", "s-editor"))
    reg.handle(_attach("s-editor", "proxy", "s-proxy"))
    reg.handle(_attach("s-proxy", "deep", "s-deep"))
    assert reg.top_frame_of("s-deep") == "editor"
    assert reg.top_frame_of("s-editor") == "editor"
    assert reg.top_frame_of("unknown") == ""


# ── coverage: the proof that every unreadable frame was checked ────────────


async def test_an_editor_with_a_nested_frame_is_covered() -> None:
    ops_, _reg = _word_page()
    assert await ops_.coverage(1, _allow_all) == ""


async def test_a_nested_frame_with_no_session_of_its_own_is_not_covered() -> None:
    ops_, _reg = _word_page(editor={"walker": {"unreadableFrames": 2, "framesSeen": 1}})
    why = await ops_.coverage(1, _allow_all)
    assert "holds 2 frame(s)" in why and "1 with a frame session" in why


async def test_the_reason_names_the_host_and_never_the_path_or_query() -> None:
    ops_, _reg = _word_page(editor={"walker": {"unreadableFrames": 3, "framesSeen": 1}})
    why = await ops_.coverage(1, _allow_all)
    assert why.startswith("usc-word-edit.officeapps.live.com:")
    assert "token" not in why and "wordeditorframe" not in why


async def test_a_frame_on_a_site_the_gate_refuses_is_not_covered() -> None:
    ops_, _reg = _word_page()
    why = await ops_.coverage(1, _refuse_ext)
    assert why == "ext.example: a site the browser may not read"
    # The refused frame is never read: no world, walk or DOM in its session.
    assert [m for m, sid in ops_.relay.calls if sid == "s-proxy"] == ["Page.getFrameTree"]


async def test_a_frame_with_no_committed_url_is_not_covered() -> None:
    ops_, _reg = _word_page(proxy={"url": ""})
    gate = ops._frame_url_allowed
    assert "may not read" in await ops_.coverage(
        1, lambda url, frame: gate(ops.OpContext(helper=_no_helper), url, frame)
    )


async def test_a_top_count_the_sessions_do_not_match_is_not_covered() -> None:
    ops_, _reg = _word_page()
    assert "2 frame(s)" in await ops_.coverage(2, _allow_all)


async def test_a_password_in_a_closed_shadow_root_inside_a_frame_is_not_covered() -> None:
    root = _doc(_el("IFRAME"), _closed(_el("INPUT", attrs={"type": "password"})))
    ops_, _reg = _word_page(editor={"root": root})
    assert "closed shadow root" in await ops_.coverage(1, _allow_all)


async def test_a_frame_hidden_in_a_closed_shadow_root_inside_a_frame_is_not_covered() -> None:
    ops_, _reg = _word_page(proxy={"root": _doc(_closed(_el("IFRAME")))})
    assert "closed shadow root" in await ops_.coverage(1, _allow_all)


async def test_a_frame_whose_walk_misses_a_frame_owner_is_not_covered() -> None:
    # The browser sees two frame owners in the editor; the walk reached one.
    root = _doc(_el("IFRAME"), _el("IFRAME", contentDocument=_doc()))
    ops_, _reg = _word_page(editor={"root": root})
    assert "holds 2 frame(s)" in await ops_.coverage(1, _allow_all)


@pytest.mark.parametrize(
    "editor",
    [
        {"fail": ("DOM.getDocument",)},
        {"fail": ("Page.createIsolatedWorld",)},
        {"walker": {"unreadableFrames": True, "framesSeen": 1}},
        {"walker": {"unreadableFrames": None, "framesSeen": 1}},
        {"walker": {"unreadableFrames": 1, "framesSeen": -1}},
        {"walker": {"unreadableFrames": 1, "framesSeen": 3}},
    ],
)
async def test_a_frame_that_cannot_be_counted_is_not_covered(editor: dict[str, Any]) -> None:
    ops_, _reg = _word_page(editor=editor)
    assert await ops_.coverage(1, _allow_all) != ""


async def test_a_same_site_frame_is_read_through_the_tab_and_covered() -> None:
    ops_, reg = _same_site_page()
    assert await ops_.coverage(1, _allow_all) == ""
    assert reg.local == {"same-site"}


async def test_a_same_origin_frame_is_left_to_the_top_walk() -> None:
    # The top walk reads a same-origin frame itself: adopting it would count it twice.
    same_origin = {"id": "same-origin", "securityOrigin": TOP_ORIGIN}
    ops_, reg = _word_page(top={"origin": TOP_ORIGIN, "children": ["editor", same_origin]})
    assert await ops_.coverage(1, _allow_all) == ""
    assert reg.local == set()


async def test_an_out_of_process_frame_inside_a_same_site_frame_is_covered() -> None:
    # The cross-site frame inside the same-site one attaches to the tab's session;
    # the top count holds the same-site frame and that frame's owner.
    clean = {"url": "https://x.example/", "walker": {}, "root": _doc(_el("BODY"))}
    ops_, _reg = _same_site_page(
        walker={"unreadableFrames": 1, "framesSeen": 1}, sessions=[("x", "s-x", clean)]
    )
    assert await ops_.coverage(2, _allow_all) == ""


async def test_an_about_blank_frame_beside_a_cross_site_frame_is_left_to_the_top_walk() -> None:
    # An about:blank frame takes the top page's origin, so the top walk reads it,
    # whatever origin the frame tree reports for it: counting it too would refuse.
    blank = {"id": "blank", "url": "about:blank", "securityOrigin": "://"}
    ops_, reg = _word_page(top={"origin": TOP_ORIGIN, "children": ["editor", blank]})
    assert await ops_.coverage(1, _allow_all) == ""
    assert reg.local == set()


async def test_a_frame_the_top_walk_reads_never_stands_in_for_one_nothing_reads() -> None:
    # The one frame the top walk cannot read is a same-site frame inside the
    # same-origin frame, which nothing reads: the about:blank frame beside it
    # must not make up the count.
    blank = {"id": "blank", "url": "about:blank", "securityOrigin": "://"}
    same_origin = {"id": "same-origin", "url": TOP_ORIGIN + "/inner", "securityOrigin": TOP_ORIGIN}
    reg = fr.FrameRegistry()
    reg.parent = TOP
    relay = Relay({TOP: {"origin": TOP_ORIGIN, "children": [blank, same_origin]}})
    ops_ = fr.FrameOps(relay, TOP, reg, "W")
    assert "holds 1 frame(s)" in await ops_.coverage(1, _allow_all)
    assert reg.local == set()


@pytest.mark.parametrize(
    "method",
    ["Page.createIsolatedWorld", "DOM.getFrameOwner", "DOM.resolveNode", "Runtime.callFunctionOn"],
)
async def test_a_same_site_frame_the_top_cannot_be_asked_about_is_not_covered(method: str) -> None:
    ops_, reg = _same_site_page()
    ops_.relay.sessions[TOP]["fail"] = (method,)
    assert "holds 1 frame(s)" in await ops_.coverage(1, _allow_all)
    assert reg.local == set()


async def test_a_same_site_frame_on_a_refused_site_is_not_adopted() -> None:
    # Adopting it would let later ops read the frame through the tab.
    ops_, reg = _same_site_page(url="http://ext.example:8080/")
    assert await ops_.coverage(1, _refuse_ext)
    assert reg.local == set()


@pytest.mark.parametrize(
    "frame, top_unchecked, expected",
    [
        ({"url": "http://ext.example:8080/"}, 1, "ext.example: a site the browser may not read"),
        # A frame inside it that no walk or session reads: the top count is one short.
        ({"walker": {"unreadableFrames": 1, "framesSeen": 1}}, 2, "1 read through the tab"),
        ({"walker": {"unreadableFrames": None}}, 1, "b.lvh.me: could not be counted"),
        ({"walker": {"framesSeen": True}}, 1, "b.lvh.me: could not be counted"),
    ],
)
async def test_a_same_site_frame_that_cannot_be_proven_is_not_covered(
    frame: dict[str, Any], top_unchecked: int, expected: str
) -> None:
    ops_, _reg = _same_site_page(**frame)
    assert expected in await ops_.coverage(top_unchecked, _refuse_ext)


async def test_a_same_site_frame_that_navigates_cross_site_gets_its_screenshot(
    tmp_path: Path,
) -> None:
    # Adopted while same-site, then the frame navigates cross-site: Chromium gives
    # the same frame id its own out-of-process session, so the stale same-site
    # entry must not keep refusing the screenshot.
    ops_, reg = _word_page(top={"children": ["editor", "moved"]})
    assert await ops_.adopt("moved") is True
    assert reg.local == {"moved"}
    ctx = _ctx(tmp_path, ops_, unreadable=2, owners=2)
    assert (await ops.run_op("screenshot", {}, ctx)).get("ok") is not True
    ops_.relay.sessions["s-moved"] = {
        "url": "https://moved.example/page",
        "walker": {"unreadableFrames": 0, "framesSeen": 0},
        "root": _doc(_el("BODY")),
    }
    assert reg.handle(_attach(TOP, "moved", "s-moved")) == "s-moved"
    assert reg.local == set()
    out = await ops.run_op("screenshot", {}, ctx)
    assert out.get("ok") is True, out


async def test_a_same_site_frame_that_left_the_tab_no_longer_blocks() -> None:
    # Adopted by an earlier snapshot, then the tab navigated: the frame is gone
    # from the tree, so it must not keep every later screenshot refused.
    ops_, reg = _word_page()
    reg.local.add("gone")
    assert await ops_.coverage(1, _allow_all) == ""
    assert "gone" not in reg.local


async def test_an_unreadable_tree_keeps_a_same_site_frame_blocking() -> None:
    ops_, reg = _word_page(top={"fail": ("Page.getFrameTree",)})
    reg.local.add("same-site")
    assert "same-site" in await ops_.coverage(1, _allow_all)


async def test_every_frame_read_turns_the_dom_domain_off_again() -> None:
    ops_, _reg = _word_page()
    assert await ops_.coverage(1, _allow_all) == ""
    calls = ops_.relay.calls
    for sid in ("s-editor", "s-proxy"):
        got = [m for m, s in calls if s == sid and m.startswith("DOM.")]
        assert got == ["DOM.getDocument", "DOM.disable"], (sid, got)


async def test_the_dom_domain_is_turned_off_even_when_the_read_fails() -> None:
    ops_, _reg = _word_page(editor={"fail": ("DOM.getDocument",)})
    assert await ops_.coverage(1, _allow_all) != ""
    assert ("DOM.disable", "s-editor") in ops_.relay.calls


async def test_a_scaled_frame_is_bounded_by_its_owner_quad() -> None:
    # A frame rotated 90 degrees: the quad's corners are not in reading order.
    quad = [300.0, 10.0, 300.0, 210.0, 100.0, 210.0, 100.0, 10.0]
    ops_, _reg = _word_page(top={"quad": quad})
    assert await ops_.owner_bounds("editor") == [100.0, 10.0, 200.0, 200.0]


@pytest.mark.parametrize("quad", [None, [1, 2, 3], [0, 0, 0, 0, 0, 0, 0, 0], ["a"] * 8])
async def test_an_owner_with_no_usable_quad_has_no_bounds(quad: Any) -> None:
    ops_, _reg = _word_page(top={"quad": quad})
    assert await ops_.owner_bounds("editor") is None


async def test_a_nested_password_in_a_scaled_frame_still_masks_the_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream, relay, _clock, _sink = make_stream()
    await stream.start()
    stream.frames.handle(_attach(SESSION, "editor", "s-editor"))
    stream.frames.handle(_attach("s-editor", "proxy", "s-proxy"))

    async def mask_query(sid: str) -> Any:
        boxes = [[5.0, 5.0, 40.0, 10.0]] if sid == "s-proxy" else []
        return {"result": {"value": {"boxes": boxes}}}, False

    async def no_box(self: Any, frame_id: str, where: Any) -> Any:
        return None

    async def bounds(self: Any, frame_id: str) -> Any:
        return [90.0, 40.0, 820.0, 620.0]

    monkeypatch.setattr(stream, "_mask_query", mask_query)
    monkeypatch.setattr(fr.FrameOps, "frame_box", no_box)
    monkeypatch.setattr(fr.FrameOps, "owner_bounds", bounds)
    assert await stream._frame_boxes() == [[90.0, 40.0, 820.0, 620.0]]
    await stream.stop()


async def test_a_page_with_more_frames_than_the_cap_is_not_covered() -> None:
    ops_, reg = _word_page()
    for i in range(fr.FRAME_COVERAGE_CAP):
        reg.handle(_attach("s-proxy", f"extra-{i}", f"s-extra-{i}"))
    assert f"more than {fr.FRAME_COVERAGE_CAP}" in await ops_.coverage(1, _allow_all)


@pytest.mark.parametrize(
    "size", [[0, 600], [800, -1], ["800", 600], [True, 600], [float("nan"), 600], None]
)
async def test_a_frame_with_no_usable_size_cannot_be_boxed(size: Any) -> None:
    class Sized(fr.FrameOps):
        async def owner_origin_box(self, frame_id: str, where: Any) -> Any:
            return (10.0, 20.0)

        async def _eval(self, where: Any, expression: str) -> Any:
            return size

    ops_ = Sized(Relay({}), TOP, fr.FrameRegistry(), "W")
    assert await ops_.frame_box("editor", ("s-editor", None)) is None


async def test_a_placed_frame_is_boxed_at_its_viewport_size() -> None:
    class Sized(fr.FrameOps):
        async def owner_origin_box(self, frame_id: str, where: Any) -> Any:
            return (10.0, 20.0)

        async def _eval(self, where: Any, expression: str) -> Any:
            return [800, 600]

    ops_ = Sized(Relay({}), TOP, fr.FrameRegistry(), "W")
    assert await ops_.frame_box("editor", ("s-editor", None)) == [10.0, 20.0, 800.0, 600.0]


# ── the screenshot guard ───────────────────────────────────────────────────


async def _no_helper(name: str, **_kw: Any) -> Any:
    raise AssertionError(name)


def _ctx(
    tmp_path: Path,
    frames: Any,
    *,
    unreadable: int = 1,
    owners: int = 1,
    url_allowed: Any = _any_url,
    on_capture: Any = None,
) -> ops.OpContext:
    """A page whose frames cannot be hidden, so ``frame_cover`` leaves none of them blank."""

    async def helper(name: str, **kw: Any) -> Any:
        if name == "closed_secret_count":
            return 0
        if name == "frame_owner_count":
            return owners
        if name == "current_tab":
            return {"url": "https://example.com/"}
        if name == "js_isolated":
            expr = kw["expression"]
            if ".unreadableFrames(" in expr:
                return unreadable
            if ".framesSeen(" in expr:
                return owners
            return 0
        if name == "screenshot":
            Path(kw["path"]).write_bytes(b"png")
            if on_capture is not None:
                on_capture()
        return None

    return ops.OpContext(
        helper=helper, screenshot_dir=tmp_path, frames=lambda: frames, url_allowed=url_allowed
    )


async def test_a_page_whose_frames_are_all_covered_gets_its_screenshot(tmp_path: Path) -> None:
    ops_, _reg = _word_page()
    out = await ops.run_op("screenshot", {}, _ctx(tmp_path, ops_))
    assert out.get("ok") is True, out


async def test_a_nested_frame_on_a_refused_site_that_cannot_be_left_blank_refuses(
    tmp_path: Path,
) -> None:
    ops_, _reg = _word_page()
    out = await ops.run_op("screenshot", {}, _ctx(tmp_path, ops_, url_allowed=_not_ext))
    assert out.get("code") == "unreadable_frame_on_page", out
    assert "ext.example" in out["error"]
    assert not list(tmp_path.glob("shot-*.png"))


async def test_a_frame_that_moves_to_a_refused_site_during_the_capture_drops_it(
    tmp_path: Path,
) -> None:
    ops_, _reg = _word_page(proxy={"url": "https://ok.example/proxy"})

    def navigate() -> None:
        ops_.relay.sessions["s-proxy"]["url"] = "https://ext.example/landing"

    ctx = _ctx(tmp_path, ops_, url_allowed=_not_ext, on_capture=navigate)
    out = await ops.run_op("screenshot", {}, ctx)
    assert out.get("code") == "unreadable_frame_on_page", out
    assert "ext.example" in out["error"]
    assert not list(tmp_path.glob("shot-*.png"))


async def test_a_filled_code_in_a_nested_frame_still_refuses(tmp_path: Path) -> None:
    ops_, _reg = _word_page(proxy={"walker": {"secretValues": 1}})
    out = await ops.run_op("screenshot", {}, _ctx(tmp_path, ops_))
    assert out.get("code") == "secret_value_on_page", out


async def test_an_asked_value_in_a_nested_frame_still_refuses(tmp_path: Path) -> None:
    ops_, _reg = _word_page(proxy={"walker": {"askedValues": 1}})
    out = await ops.run_op("screenshot", {}, _ctx(tmp_path, ops_))
    assert out.get("code") == "asked_value_on_page", out


async def test_the_refusal_says_which_frame_was_not_checked_and_cannot_be_left_blank(
    tmp_path: Path,
) -> None:
    ops_, _reg = _word_page(editor={"walker": {"unreadableFrames": 2, "framesSeen": 1}})
    out = await ops.run_op("screenshot", {}, _ctx(tmp_path, ops_))
    assert out.get("code") == "unreadable_frame_on_page", out
    assert "usc-word-edit.officeapps.live.com" in out["error"]
    assert not list(tmp_path.glob("shot-*.png"))


async def test_a_page_with_a_hidden_same_site_frame_gets_its_screenshot(tmp_path: Path) -> None:
    ops_, _reg = _same_site_page()
    out = await ops.run_op("screenshot", {}, _ctx(tmp_path, ops_))
    assert out.get("ok") is True, out


@pytest.mark.parametrize(
    "walker, code",
    [({"secretValues": 1}, "secret_value_on_page"), ({"askedValues": 1}, "asked_value_on_page")],
)
async def test_a_filled_field_in_a_same_site_frame_still_refuses(
    tmp_path: Path, walker: dict[str, Any], code: str
) -> None:
    ops_, _reg = _same_site_page(walker=walker)
    out = await ops.run_op("screenshot", {}, _ctx(tmp_path, ops_))
    assert out.get("code") == code, out
    assert not list(tmp_path.glob("shot-*.png"))


async def test_with_no_live_view_and_a_frame_that_cannot_be_left_blank_the_refusal_says_so(
    tmp_path: Path,
) -> None:
    out = await ops.run_op("screenshot", {}, _ctx(tmp_path, None))
    assert out.get("code") == "unreadable_frame_on_page", out
    assert "no live view" in out["error"]


async def test_an_object_with_no_session_that_cannot_be_left_blank_refuses(tmp_path: Path) -> None:
    # Two unreadable frames on the tab (the editor and an object); one session.
    ops_, _reg = _word_page()
    out = await ops.run_op("screenshot", {}, _ctx(tmp_path, ops_, unreadable=2, owners=2))
    assert out.get("code") == "unreadable_frame_on_page", out
