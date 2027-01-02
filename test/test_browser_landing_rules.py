"""Where input lands, decided with no browser: a CDP session that answers as Chrome does.

``test_browser_frame_landing.py`` asks a real Chromium the same questions and is skipped
where none is named. Here the worker's ``landing_url`` runs over a small model of a tab, and
the gateway's rules over a context whose helpers answer from a table, so each decision is
held on every host.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from browser_upload_helpers import run_upload

from kiro_crew.browser_harness import frames as fr
from kiro_crew.browser_harness import helper_worker, ops, reflex, upload
from kiro_crew.browser_harness.reflex_space import Move
from kiro_crew.testing.wait import async_wait_until

PAGE, OTHER = "https://app.example/page", "https://app.example/other"
AWAY, DEEP = "https://away.example/", "https://deep.example/"
FLAT = [100, 100, 400, 100, 400, 220, 100, 220]


class Chrome:
    """A tab: ``TOP`` holds ``OWN`` (another path of its site), and in processes of their own
    ``AWAY``, ``DEEP`` in it and ``BOX``, which ``OWN`` wrote."""

    def __init__(self) -> None:
        own = {"frame": {"id": "OWN", "url": OTHER}}
        self.trees: dict[str | None, Any] = {
            None: {"frame": {"id": "TOP", "url": PAGE}, "childFrames": [own]},
            "s-AWAY": {"frame": {"id": "AWAY", "url": AWAY}},
            "s-DEEP": {"frame": {"id": "DEEP", "url": DEEP}},
            "s-BOX": {"frame": {"id": "BOX", "url": "about:srcdoc"}},
        }
        #: What a point of each session's document hits: the frame, and the node.
        self.hits: dict[str | None, tuple[str, str]] = {None: ("TOP", "P")}
        self.nodes: dict[str, dict[str, Any]] = {
            "P": {"nodeName": "P"},
            "TO-OWN": {"nodeName": "IFRAME", "frameId": "OWN"},
            "TO-AWAY": {"nodeName": "IFRAME", "frameId": "AWAY"},
            "TO-DEEP": {"nodeName": "IFRAME", "frameId": "DEEP"},
            "IMAGE": {"nodeName": "OBJECT"},
            "FENCED": {"nodeName": "FENCEDFRAME"},
        }
        self.corners = {"TO-AWAY": list(FLAT), "TO-DEEP": [0, 0, 300, 0, 300, 120, 0, 120]}
        self.views: dict[str | None, list[float]] = {None: [0, 0, 800, 600]}
        #: The refs of each frame: the node, and the frame its document is in.
        self.refs: dict[str, dict[str, tuple[str, str]]] = {"TOP": {}, "OWN": {}, "BOX": {}}
        self.parents = {"AWAY": "TOP", "DEEP": "AWAY", "BOX": "OWN"}
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.events: list[dict[str, Any]] = []
        self.objects: dict[str, tuple[str, str]] = {}
        #: Refs whose element left its page.
        self.detached: set[str] = set()

    def cdp(self, method: str, session_id: str | None = None, **p: Any) -> Any:
        self.sent.append((method, {**p, "sid": session_id}))
        name = "_" + method.replace(".", "_")
        return getattr(self, name)(session_id, p) if hasattr(self, name) else {}

    def _Page_getFrameTree(self, sid: str | None, _p: Any) -> Any:
        if sid not in self.trees:
            raise RuntimeError("Page.getFrameTree: Session with given id not found.")
        pending = [self.trees[sid]]
        while pending:
            node = pending.pop()
            node["frame"].setdefault("loaderId", "L" + node["frame"]["id"])
            pending.extend(node.get("childFrames", []))
        return {"frameTree": self.trees[sid]}

    def _Page_createIsolatedWorld(self, _sid: Any, p: Any) -> Any:
        return {
            "executionContextId": sorted(self.parents | {"TOP": "", "OWN": ""}).index(p["frameId"])
        }

    def _Runtime_evaluate(self, sid: str | None, p: Any) -> Any:
        if p["expression"] == helper_worker._VIEW_JS:
            return {"result": {"value": self.views.get(sid, [0, 0, 300, 120])}}
        frame = sorted(self.parents | {"TOP": "", "OWN": ""})[p["contextId"]]
        ref = p["expression"].rsplit('get("', 1)[1].split('"', 1)[0]
        found = self.refs[frame].get(ref)
        if found is None or (ref in self.detached and "isConnected" in p["expression"]):
            return {"result": {}}
        self.objects[ref] = found
        return {"result": {"objectId": ref}}

    def _Runtime_callFunctionOn(self, _sid: Any, p: Any) -> Any:
        owner = self.objects[p["objectId"]][1]
        if p.get("arguments"):
            assert p["arguments"] == [{"objectId": "doc:" + owner}]
            tree = self.trees[None]
            frame = next(
                node["frame"]
                for node in [tree, *tree["childFrames"]]
                if node["frame"]["id"] == owner
            )
            return {"result": {"value": frame["url"]}}
        return {"result": {"objectId": "doc:" + owner}}

    def _DOM_describeNode(self, _sid: Any, p: Any) -> Any:
        named = p.get("objectId") or p["backendNodeId"]
        if str(named).startswith("doc:"):
            return {"node": {"nodeName": "HTML", "frameId": named[4:]}}
        name = self.objects[named][0] if "objectId" in p else named
        return {"node": {**self.nodes[name], "backendNodeId": name}}

    def _DOM_getNodeForLocation(self, sid: str | None, _p: Any) -> Any:
        frame, node = self.hits[sid]
        return {"frameId": frame, "backendNodeId": node}

    def _DOM_getBoxModel(self, _sid: Any, p: Any) -> Any:
        return {"model": {"content": self.corners[p["backendNodeId"]]}}

    def _DOM_resolveNode(self, _sid: Any, p: Any) -> Any:
        self.objects["picked"] = ("P", p["backendNodeId"])  # the node names its frame here
        return {"object": {"objectId": "picked"}}

    def _Target_attachToTarget(self, _sid: Any, p: Any) -> Any:
        return {"sessionId": "s-" + p["targetId"]}

    def _Target_getTargetInfo(self, _sid: Any, p: Any) -> Any:
        if p["targetId"] not in self.parents:
            raise RuntimeError("Target.getTargetInfo: No target with given id found")
        return {"targetInfo": {"parentFrameId": self.parents[p["targetId"]]}}

    def drain_events(self) -> list[dict[str, Any]]:
        return self.events

    def click_at_xy(self, x: float, y: float) -> None:
        self.sent.append(("click", {"x": x, "y": y}))

    def said(self, method: str) -> list[dict[str, Any]]:
        return [p for m, p in self.sent if m == method]


@pytest.fixture(autouse=True)
def _no_waits(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(helper_worker, "_POLL_S", 0.0)
    _floor_monkeypatch.setattr(helper_worker, "_CHOOSER_WAIT_S", 0.0)


def _urls(chrome: Chrome, **where: Any) -> list[str] | None:
    rows = helper_worker._local_landing_url(chrome, **where)
    return [row[0] for row in rows] if rows is not None else None


def _at(chrome: Chrome, *points: tuple[float, float]) -> list[str] | None:
    return _urls(chrome, points=list(points or [(150, 150)]))


@pytest.mark.parametrize(
    ("hit", "lands"),
    [
        (("TOP", "P"), PAGE),
        (("OWN", "P"), OTHER),
        (("TOP", "TO-OWN"), PAGE),  # its border: a frame of this process is hit through
        (("TOP", "IMAGE"), PAGE),  # an object that shows an image has no frame
        (("TOP", "FENCED"), ""),
    ],
)
def test_a_point_lands_in_the_page_the_browser_hits(hit: tuple[str, str], lands: str) -> None:
    chrome = Chrome()
    chrome.hits[None] = hit
    assert _at(chrome) == [lands]


def test_a_point_is_followed_into_the_innermost_process() -> None:
    chrome = Chrome()
    chrome.hits = {None: ("TOP", "TO-AWAY"), "s-AWAY": ("AWAY", "TO-DEEP"), "s-DEEP": ("DEEP", "P")}
    assert _at(chrome, (150, 150), (160, 150)) == [DEEP, DEEP]
    # One session for each frame, however many points, and none left open.
    opened = [p["targetId"] for p in chrome.said("Target.attachToTarget")]
    closed = [p["sessionId"] for p in chrome.said("Target.detachFromTarget")]
    assert opened == ["AWAY", "DEEP"] and closed == ["s-AWAY", "s-DEEP"]
    # 50 of 300 across and 50 of 120 down the box, of a view of 300 by 120.
    inner = [p for p in chrome.said("DOM.getNodeForLocation") if p["sid"] == "s-AWAY"][0]
    assert (inner["x"], inner["y"]) == (50, 50)


@pytest.mark.parametrize(
    ("corners", "lands"),
    [
        ([0, 0, 90, 0, 90, 90, 0, 90], PAGE),  # the point is on the frame's border
        ([100, 100, 250, 100, 250, 160, 100, 160], AWAY),  # half its size
        ([200, 100, 200, 300, 100, 300, 100, 100], AWAY),  # a quarter turn
        ([100, 100, 400, 120, 380, 220, 100, 260], ""),  # in perspective
        ([100, 100, 100, 100, 100, 100, 100, 100], ""),  # no area
    ],
)
def test_a_frames_box_is_read_whatever_its_shape(corners: list[float], lands: str) -> None:
    chrome = Chrome()
    chrome.hits = {None: ("TOP", "TO-AWAY"), "s-AWAY": ("AWAY", "P")}
    chrome.corners["TO-AWAY"] = corners
    assert _at(chrome) == [lands]


def test_a_place_no_page_can_be_told_for_has_no_address() -> None:
    chrome = Chrome()
    assert _at(chrome, (800, 10), (10, 600), (-1, 10)) == ["", "", ""]
    # Frames in frames without end are not followed for ever.
    chrome.hits = {None: ("TOP", "TO-AWAY"), "s-AWAY": ("AWAY", "TO-DEEP")}
    chrome.nodes["TO-DEEP"]["frameId"] = "DEEP"
    chrome.hits["s-DEEP"] = ("DEEP", "TO-AWAY")
    chrome.corners["TO-AWAY"] = [0, 0, 800, 0, 800, 600, 0, 600]
    assert _at(chrome) == [""]


@pytest.mark.parametrize("moves", ["TOP", "OWN", "AWAY", "DEEP"])
def test_a_page_that_moved_on_before_it_was_hit_has_its_new_address(moves: str) -> None:
    """The addresses are read again once every point was hit, of each process once."""
    chrome = Chrome()
    if moves == "OWN":
        chrome.hits[None] = ("OWN", "P")
    elif moves != "TOP":
        chrome.hits = {None: ("TOP", "TO-AWAY"), "s-AWAY": ("AWAY", "P")}
    if moves == "DEEP":
        chrome.hits.update({"s-AWAY": ("AWAY", "TO-DEEP"), "s-DEEP": ("DEEP", "P")})
    look = chrome._DOM_getNodeForLocation

    def hit(sid: Any, p: Any) -> Any:
        if sid == {"AWAY": "s-AWAY", "DEEP": "s-DEEP"}.get(moves):
            tree = chrome.trees[sid]
            (tree["childFrames"][0] if moves == "OWN" else tree)["frame"]["url"] = "https://new/"
        return look(sid, p)

    chrome._DOM_getNodeForLocation = hit  # type: ignore[method-assign]
    points = [(150, 150), (160, 150), (170, 150)]
    assert _at(chrome, *points) == ["https://new/"] * 3
    # Twice for each process, however many points.
    processes = {"TOP": 1, "OWN": 1, "AWAY": 2, "DEEP": 3}[moves]
    assert len(chrome.said("Page.getFrameTree")) == 2 * processes


@pytest.mark.parametrize("gone", ["OWN", "AWAY"])
def test_a_frame_that_left_after_it_was_hit_has_no_address(gone: str) -> None:
    """The other points keep theirs: the drag is refused, and nothing failed."""
    chrome = Chrome()
    hit = {"OWN": ("OWN", "P"), "AWAY": ("TOP", "TO-AWAY")}[gone]
    chrome.hits = {None: hit, "s-AWAY": ("AWAY", "P")}
    look = chrome._DOM_getNodeForLocation

    def left(sid: Any, p: Any) -> Any:
        found = look(sid, p)
        if sid == {"OWN": None, "AWAY": "s-AWAY"}[gone]:
            chrome.trees[None]["childFrames"] = []
            chrome.trees.pop("s-AWAY", None)
            chrome.hits[None] = ("TOP", "P")
        return found

    chrome._DOM_getNodeForLocation = left  # type: ignore[method-assign]
    assert _at(chrome, (150, 150), (160, 150)) == ["", PAGE]


#: What Chrome says of what went away, by what it was asked. The harness's own faults differ.
WENT = {
    "Target.attachToTarget": "No target with given id found",
    "DOM.getBoxModel": "Could not compute box model.",
    "Page.createIsolatedWorld": "No frame for given id found",
    "Runtime.evaluate": "Cannot find context with specified id",
    "DOM.getNodeForLocation": "Session with given id not found.",
    "DOM.describeNode": "No node with given id found",
}


@pytest.mark.parametrize("method", WENT)
@pytest.mark.parametrize("went", [True, False])
def test_what_goes_away_while_it_is_looked_at_is_no_failure_of_the_browser(
    method: str, went: bool
) -> None:
    """For a point it has no address, for a ref it is stale. Any other failure is told."""
    says = WENT[method] if went else "the socket is closed"

    class Fails(Chrome):
        def cdp(self, name: str, session_id: str | None = None, **p: Any) -> Any:
            inside = session_id or name in ("Target.attachToTarget", "DOM.getBoxModel")
            if name == method and inside:
                raise RuntimeError(f"{name}: {says}")
            return super().cdp(name, session_id, **p)

    asks: list[dict[str, Any]] = [{"points": [(150, 150)]}]
    if method not in ("DOM.getBoxModel", "DOM.getNodeForLocation"):
        asks.append({"ref": "e1", "frame": "BOX"})
    for asked in asks:
        chrome = Fails()
        chrome.hits = {None: ("TOP", "TO-AWAY"), "s-AWAY": ("AWAY", "P")}
        chrome.refs["BOX"]["e1"] = ("P", "BOX")
        if went:
            want = [""] if "points" in asked else None
            assert _urls(chrome, **asked) == want
        else:
            with pytest.raises(RuntimeError, match="socket"):
                _urls(chrome, **asked)


@pytest.mark.parametrize(
    ("hit", "around"),
    [("TOP", [PAGE]), ("OWN", [OTHER, PAGE]), ("AWAY", [AWAY, PAGE]), ("DEEP", [DEEP, AWAY, PAGE])],
)
def test_a_wheel_names_each_document_around_the_one_it_is_over(hit: str, around: list[str]) -> None:
    chrome = Chrome()
    chrome.hits[None] = ("TOP", "TO-AWAY") if hit in ("AWAY", "DEEP") else (hit, "P")
    chrome.hits["s-AWAY"] = ("AWAY", "TO-DEEP" if hit == "DEEP" else "P")
    chrome.hits["s-DEEP"] = ("DEEP", "P")
    where = {"points": [(150, 150)], "scrolls": True}
    assert _urls(chrome, **where) == around


def test_what_a_page_wrote_has_no_address_once_that_page_is_gone() -> None:
    """At a point it is then in no page, and a ref in it is stale."""
    chrome = Chrome()
    chrome.refs["BOX"]["e1"] = ("P", "BOX")
    chrome.nodes["TO-BOX"] = {"nodeName": "IFRAME", "frameId": "BOX"}
    chrome.corners["TO-BOX"] = list(FLAT)
    chrome.hits = {None: ("OWN", "TO-BOX"), "s-BOX": ("BOX", "P")}
    look = chrome._DOM_describeNode

    def left(sid: Any, p: Any) -> Any:
        if sid == "s-BOX":
            chrome.trees[None]["childFrames"] = []
        return look(sid, p)

    chrome._DOM_describeNode = left  # type: ignore[method-assign]
    assert _at(chrome) == [""]
    chrome.trees[None]["childFrames"] = [{"frame": {"id": "OWN", "url": OTHER}}]
    assert _urls(chrome, ref="e1", frame="BOX") is None


def test_a_ref_whose_frame_left_while_it_was_looked_up_is_stale() -> None:
    chrome = Chrome()
    chrome.refs["TOP"]["e1"] = ("P", "OWN")
    look = chrome._DOM_describeNode

    def left(sid: Any, p: Any) -> Any:
        chrome.trees[None]["childFrames"] = []
        return look(sid, p)

    chrome._DOM_describeNode = left  # type: ignore[method-assign]
    assert _urls(chrome, ref="e1") is None


def test_a_failure_to_look_closes_what_was_opened() -> None:
    chrome = Chrome()
    chrome.hits = {None: ("TOP", "TO-AWAY")}
    with pytest.raises(KeyError):
        _at(chrome)
    assert [p["sessionId"] for p in chrome.said("Target.detachFromTarget")] == ["s-AWAY"]


@pytest.mark.parametrize(
    ("frame", "node", "stands", "urls"),
    [
        ("TOP", "P", "TOP", [PAGE]),
        ("TOP", "P", "OWN", [OTHER, PAGE]),
        ("TOP", "P", "IN", [DEEP, OTHER, PAGE]),
        ("TOP", "IMAGE", "TOP", [PAGE]),
        # A frame's own element: the page it shows, and the one it stands in.
        ("TOP", "TO-OWN", "TOP", [OTHER, PAGE]),
        ("TOP", "TO-AWAY", "IN", [AWAY, DEEP, OTHER, PAGE]),
        ("OWN", "P", "OWN", [OTHER, PAGE]),
        # It has no address of its own: it has that of the page that wrote it, not the tab's.
        ("BOX", "P", "BOX", [OTHER, OTHER, PAGE]),
        ("TOP", "P", "", None),  # its page is gone
    ],
)
def test_a_ref_names_the_page_it_shows_or_stands_in_and_all_around(
    frame: str, node: str, stands: str, urls: list[str] | None
) -> None:
    chrome = Chrome()
    chrome.trees[None]["childFrames"][0]["childFrames"] = [{"frame": {"id": "IN", "url": DEEP}}]
    chrome.refs[frame]["e1"] = (node, stands)
    where = {"ref": "e1", "frame": "" if frame == "TOP" else frame}
    assert _urls(chrome, **where) == urls
    assert len(chrome.said("Runtime.releaseObjectGroup")) == 1
    assert not chrome.said("DOM.getNodeForLocation"), "it takes no geometry"


@pytest.mark.parametrize(
    ("frame", "node", "stands", "moves", "at"),
    [
        ("TOP", "P", "OWN", None, "https://new/"),
        ("TOP", "TO-OWN", "TOP", None, "https://new/"),
        ("TOP", "TO-AWAY", "TOP", "s-AWAY", "https://new/"),
        # What another page wrote has the address that page has now.
        ("BOX", "P", "BOX", None, "https://new/"),
    ],
)
def test_the_page_of_a_ref_that_moved_on_meanwhile_has_its_new_address(
    frame: str, node: str, stands: str, moves: str | None, at: str
) -> None:
    chrome = Chrome()
    chrome.refs[frame]["e1"] = (node, stands)
    look = chrome._DOM_describeNode

    def moved(sid: Any, p: Any) -> Any:
        tree = chrome.trees[moves]
        (tree if moves else tree["childFrames"][0])["frame"]["url"] = at
        return look(sid, p)

    chrome._DOM_describeNode = moved  # type: ignore[method-assign]
    where = {"ref": "e1", "frame": "" if frame == "TOP" else frame}
    assert (_urls(chrome, **where) or [])[0] == at


def test_a_ref_nobody_has_or_of_a_frame_that_left_is_gone() -> None:
    chrome = Chrome()
    assert _urls(chrome, ref="e9") is None
    # One that left its page still says which page that was.
    chrome.refs["TOP"]["e1"] = ("P", "OWN")
    chrome.detached.add("e1")
    assert _urls(chrome, ref="e1") is None
    assert _urls(chrome, ref="e1", frame="LEFT") is None


def test_the_viewer_of_a_pdf_has_the_address_of_what_holds_it() -> None:
    chrome = Chrome()
    viewer = "chrome-extension://mhjfbmdgcfjbbpaeojofohoefgiehjai/index.html"
    chrome.trees["s-AWAY"] = {"frame": {"id": "AWAY", "url": viewer}}
    chrome.hits = {None: ("TOP", "TO-AWAY"), "s-AWAY": ("AWAY", "P")}
    assert _at(chrome) == [PAGE]
    # Another extension's page has its own.
    chrome.trees["s-AWAY"]["frame"]["url"] = "chrome-extension://other/index.html"
    assert _at(chrome) == ["chrome-extension://other/index.html"]


def test_a_drag_is_sent_through_the_points_it_was_judged_at() -> None:
    chrome = Chrome()
    helper_worker._local_drag(chrome, 1, 1, 9, 9, path=[(3, 4), (9, 9)])
    moves = [p for p in chrome.said("Input.dispatchMouseEvent") if p["type"] == "mouseMoved"]
    assert [(p["x"], p["y"]) for p in moves] == [(1, 1), (3, 4), (9, 9)]


def _picker(chrome: Chrome, frame: str) -> None:
    chrome.trees[None]["frame"]["securityOrigin"] = "https://app.example"
    chrome.trees[None]["childFrames"][0]["frame"]["securityOrigin"] = "https://app.example"
    params = {"frameId": frame, "backendNodeId": 7, "mode": "selectSingle"}

    def once() -> list[dict[str, Any]]:
        ready = bool(chrome.said("click"))
        return [{"method": "Page.fileChooserOpened", "params": params}] if ready else []

    chrome.drain_events = once  # type: ignore[method-assign]


def test_a_picker_says_whose_it_is_and_takes_no_file_until_told() -> None:
    chrome = Chrome()
    _picker(chrome, "OWN")
    chrome.trees[None]["childFrames"][0]["frame"]["loaderId"] = "L"
    out = helper_worker._local_chooser_files(chrome, 1, 2)
    assert out["opened"] == {
        "node": 7,
        "frame": "OWN",
        "address": OTHER,
        "mode": "selectSingle",
        "loader": "L",
    }
    assert not chrome.said("DOM.setFileInputFiles")


@pytest.mark.parametrize(
    ("now_in", "loader", "sets"),
    [
        ("OWN", "L", True),
        ("OWN", "L2", False),
        ("TOP", "L", False),
        ("", "L", False),
        (None, "L", False),
    ],
)
def test_a_picker_gets_its_files_only_while_its_input_is_in_the_page_judged(
    now_in: str | None, loader: str, sets: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    chrome = Chrome()

    def resolve(_sid: Any, _p: Any) -> Any:
        if now_in is None:
            raise RuntimeError("no such node")
        chrome.objects["picked"] = ("P", now_in)
        return {"object": {"objectId": "picked"}}

    monkeypatch.setattr(chrome, "_DOM_resolveNode", resolve)
    chrome.trees[None]["frame"]["url"] = OTHER  # another page at that address is another page
    chrome.trees[None]["childFrames"][0]["frame"]["loaderId"] = loader
    opened = {"node": 7, "frame": "OWN", "address": OTHER, "mode": "selectSingle", "loader": "L"}
    out = helper_worker._local_chooser_files(chrome, files=["/s/a"], opened=opened)
    assert out == (
        {"ok": True, "mode": "selectSingle"} if sets else {"ok": False, "code": "frame_refused"}
    )
    assert bool(chrome.said("DOM.setFileInputFiles")) is sets


@pytest.mark.parametrize(
    ("moved_to", "sets"),
    [
        (OTHER + "?step=2#files", True),
        ("https://app.example/else", False),
        ("https://away.example/other", False),
    ],
)
def test_a_picker_gets_its_files_while_its_page_has_the_origin_and_path_judged(
    moved_to: str, sets: bool
) -> None:
    chrome = Chrome()
    chrome.trees[None]["childFrames"][0]["frame"]["url"] = moved_to
    chrome.trees[None]["childFrames"][0]["frame"]["loaderId"] = "L"
    chrome.objects["picked"] = ("P", "OWN")
    chrome._DOM_resolveNode = (  # type: ignore[method-assign]
        lambda _sid, _p: {"object": {"objectId": "picked"}}
    )
    opened = {
        "node": 7,
        "frame": "OWN",
        "address": OTHER + "?step=1",
        "mode": "selectSingle",
        "loader": "L",
    }
    out = helper_worker._local_chooser_files(chrome, files=["/s/a"], opened=opened)
    assert out["ok"] is sets and bool(chrome.said("DOM.setFileInputFiles")) is sets


# --- the gateway's rules ---------------------------------------------------------


class Frames:
    """``FrameOps`` as the rules see it."""

    def __init__(self, inner: Any = None, focus: str = "F", held: bool = False) -> None:
        self.inner, self.focus, self.is_held = inner, focus, held

    async def focused(self, _allowed: Any) -> Any:
        return self.inner

    async def focus_frame(self) -> str:
        if self.focus == "raises":
            raise RuntimeError("gone")
        return self.focus

    async def held(self, _frame: str) -> bool:
        return self.is_held

    def frame_of(self, tag: int) -> str:
        return "F" if tag == 1 else ""


class Gateway:
    """A context whose browser answers from *answers*, and what was asked of it."""

    def __init__(self, sites: bool = True, frames: Any = None, **answers: Any) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.said: list[str] = []
        self.answers = {"landing_url": [PAGE], "page_info": {"w": 800, "h": 600}, **answers}
        self.walker: dict[str, Any] = {
            "resolve": {"ok": True, "x": 50.5, "y": 60.5, "tag": "div", "own": True},
        }
        self.ctx = ops.OpContext(
            helper=self.helper,
            sites=("https://app.example/*",) if sites else (),
            url_allowed=lambda url: url in (PAGE, DEEP),
            frames=lambda: frames,
            step=self.said.append,
        )

    async def helper(self, name: str, **kw: Any) -> Any:
        if name == "current_tab":
            return {"url": PAGE}
        self.calls.append((name, kw))
        if name == "js_isolated":
            if "visualViewport.width / 2" in kw["expression"]:
                return [200, 150]
            found = [v for k, v in self.walker.items() if f".{k}(" in kw["expression"]]
            answer = found[0] if found else None
            return answer(kw["expression"][-40:]) if callable(answer) else answer
        answer = self.answers.get(name)
        if isinstance(answer, Exception):
            raise answer
        value = answer(kw) if callable(answer) else answer
        if name == "landing_url" and value is not None:
            return [[url, "F", "L"] for url in value]
        return value

    def sent(self) -> list[tuple[str, dict[str, Any]]]:
        reads = ("landing_url", "js_isolated", "page_info", "closed_secret_count")
        return [c for c in self.calls if c[0] not in reads]


ACTIONS: list[tuple[str, dict[str, Any]]] = [
    ("click", {"ref": "e1"}),
    ("click", {"x": 5, "y": 6}),
    ("hover", {"ref": "e1"}),
    ("hover", {"x": 5, "y": 6}),
    ("scroll", {"ref": "e1"}),
    ("scroll", {"x": 5, "y": 6}),
    ("scroll", {}),
    ("drag", {"ref": "e1", "to_ref": "e2"}),
    ("drag", {"x": 5, "y": 6, "to_x": 85, "to_y": 6}),
]


@pytest.mark.parametrize(("op", "args"), ACTIONS)
@pytest.mark.asyncio
async def test_each_pointer_action_is_sent_only_where_its_page_may_be_used(
    op: str, args: dict[str, Any]
) -> None:
    for url in (OTHER, ""):
        refused = Gateway(landing_url=[url])
        out = await ops.run_op(op, args, refused.ctx)
        assert out["code"] == "site_not_allowed" and refused.sent() == []
        if "ref" in args:
            assert not [c for c in refused.calls if c[0] == "js_isolated"], "scrolled to it first"
    allowed = Gateway()
    assert (await ops.run_op(op, args, allowed.ctx))["ok"] is True
    assert len(allowed.sent()) == 1
    free = Gateway(sites=False)
    assert (await ops.run_op(op, args, free.ctx))["ok"] is True
    assert "landing_url" not in [c[0] for c in free.calls]


@pytest.mark.parametrize(
    ("op", "args"),
    [*(a for a in ACTIONS if "ref" in a[1]), ("type", {"ref": "e1", "text": "7"})],
)
@pytest.mark.asyncio
async def test_a_page_the_session_may_not_use_is_not_scrolled_to_reach_one_it_may(
    op: str, args: dict[str, Any]
) -> None:
    moves = "focus" if op == "type" else "resolve"
    for around, code in (([PAGE, OTHER, PAGE], "site_not_allowed"), ([PAGE, DEEP], None)):
        browser = Gateway(landing_url=lambda kw, urls=around: urls if "ref" in kw else [PAGE])
        browser.walker["focus"] = {"ok": False, "code": "ref_stale"}
        out = await ops.run_op(op, args, browser.ctx)
        moved = [kw for _n, kw in browser.calls if f".{moves}(" in kw.get("expression", "")]
        assert bool(moved) is (code is None)
        assert out.get("code") == (code or ("ref_stale" if op == "type" else None))


@pytest.mark.parametrize(("op", "args"), [a for a in ACTIONS if "ref" in a[1]])
@pytest.mark.asyncio
async def test_a_page_at_the_middle_of_an_allowed_element_is_judged_too(
    op: str, args: dict[str, Any]
) -> None:
    browser = Gateway(landing_url=lambda kw: [PAGE] if "ref" in kw else [OTHER])
    assert (await ops.run_op(op, args, browser.ctx))["code"] == "site_not_allowed"
    assert browser.sent() == []


@pytest.mark.asyncio
async def test_a_wheel_is_turned_only_where_every_page_around_may_be_used() -> None:
    for around, code in (([PAGE, OTHER], "site_not_allowed"), ([PAGE, DEEP], None)):
        browser = Gateway(landing_url=lambda kw, urls=around: urls if "scrolls" in kw else None)
        out = await ops.run_op("scroll", {"x": 5, "y": 6, "dy": 40}, browser.ctx)
        assert out.get("code") == code
        assert len(browser.sent()) == (0 if code else 1)


@pytest.mark.asyncio
async def test_a_point_just_outside_the_view_is_not_rounded_into_it() -> None:
    browser = Gateway()
    browser.walker["resolve"] = {"ok": True, "x": -0.5, "y": 60.9, "tag": "div"}
    await ops.run_op("click", {"ref": "e1"}, browser.ctx)
    asked = [kw["points"] for name, kw in browser.calls if name == "landing_url" and "points" in kw]
    assert asked == [[(-1, 60)]], "the worker says of -1 that no page is there"


@pytest.mark.asyncio
async def test_a_drag_is_judged_and_sent_as_the_same_nine_points() -> None:
    browser = Gateway()
    args = {"x": 5.7, "y": 6, "to_x": 85.7, "to_y": 6}
    assert (await ops.run_op("drag", args, browser.ctx))["ok"] is True
    ((_, asked),) = [c for c in browser.calls if c[0] == "landing_url"]
    ((_, sent),) = browser.sent()
    assert asked["points"] == [(5 + 10 * i, 6) for i in range(9)]
    assert [(sent["x"], sent["y"]), *sent["path"]] == asked["points"]
    # One place on the way that the app may not use, and nothing is sent.
    over = Gateway(landing_url=[PAGE] * 4 + [OTHER] + [PAGE] * 4)
    assert (await ops.run_op("drag", args, over.ctx))["code"] == "site_not_allowed"
    assert over.sent() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("apart", "own", "code"),
    # In view together; not; and one that the list around it hides.
    [(100, True, None), (900, True, "bad_target"), (100, False, "bad_target")],
)
async def test_a_drag_starts_where_its_source_is_once_both_ends_were_scrolled_to(
    apart: int, own: bool, code: str | None
) -> None:
    """Scrolling to the second end moves the first."""
    browser = Gateway(sites=False)
    middle = {"e1": 300, "e2": 300}

    def resolve(asked: str) -> dict[str, Any]:
        ref = "e1" if '"e1"' in asked else "e2"
        if "false" not in asked:
            middle.update(
                {"e1": 300, "e2": 300 + apart} if ref == "e1" else {"e1": 300 - apart, "e2": 300}
            )
        return {"ok": True, "x": 50, "y": middle[ref], "own": own or ref == "e2"}

    browser.walker["resolve"] = resolve
    out = await ops.run_op("drag", {"ref": "e1", "to_ref": "e2"}, browser.ctx)
    assert out.get("code") == code
    sent = [(kw["y"], kw["to_y"]) for _name, kw in browser.sent()]
    assert sent == ([(200, 300)] if code is None else [])


@pytest.mark.asyncio
async def test_a_scroll_with_no_place_named_goes_to_the_middle_of_what_is_in_view() -> None:
    limited, free = Gateway(), Gateway(sites=False)
    assert (await ops.run_op("scroll", {}, limited.ctx))["x"] == 200
    assert (await ops.run_op("scroll", {}, free.ctx))["x"] == 400


@pytest.mark.asyncio
async def test_a_step_of_the_fast_loop_sends_nothing_to_a_refused_page() -> None:
    """By the element's own pages first, then by what lies at its middle."""
    for by_ref, at_point, code in (
        (OTHER, PAGE, "site_not_allowed"),
        (PAGE, OTHER, "site_not_allowed"),
        (PAGE, PAGE, None),
    ):
        browser = Gateway(landing_url=lambda kw, a=by_ref, b=at_point: [a] if "ref" in kw else [b])
        browser.walker["check"] = {"ok": True, "x": 5, "y": 6}
        loop: Any = SimpleNamespace(ctx=browser.ctx)
        for kind in ("click", "hover"):
            move = Move(kind, kind, kind, {"ref": "e1"})
            out = await reflex.Loop._targeted(loop, browser.ctx, move, None, None)
            assert out.get("code") == code
        assert len(browser.sent()) == (0 if code else 2)


@pytest.mark.asyncio
async def test_a_selection_in_a_refused_page_changes_nothing() -> None:
    args = {"ref": "e1", "values": ["Blue"]}
    refused, allowed = Gateway(landing_url=[OTHER]), Gateway()
    for browser in (refused, allowed):
        browser.walker["selectOption"] = {"ok": True, "selected": ["KC-2"]}
    assert (await ops.run_op("select_option", args, refused.ctx))["code"] == "site_not_allowed"
    assert not [c for c in refused.calls if c[0] == "js_isolated"]
    assert (await ops.run_op("select_option", args, allowed.ctx))["selected"] == ["KC-2"]


@pytest.mark.parametrize(
    ("before", "after"), [(True, False), (False, True), (False, None), (False, False)]
)
@pytest.mark.asyncio
async def test_a_choice_in_a_held_frame_gives_no_value(before: bool, after: bool | None) -> None:
    """``None``: the live view ended while the frame answered, so nobody can be asked."""

    class Turns(Frames):
        async def call(self, *_args: Any) -> Any:
            self.is_held = bool(after)
            if after is None:
                live.clear()
            return {"ok": True, "selected": ["KC-2"]}

        async def url_for_ref(self, _tag: int) -> str:
            return PAGE

    live = [Turns(held=before)]
    browser = Gateway(sites=False)
    browser.ctx.frames = lambda: live[0] if live else None
    out = await ops.run_op("select_option", {"ref": "f1e1", "values": ["Blue"]}, browser.ctx)
    assert out["selected"] == (["KC-2"] if not before and after is False else [""])


@pytest.mark.parametrize(
    ("answer", "held"), [(True, True), (False, False), (None, True), (RuntimeError("gone"), True)]
)
@pytest.mark.asyncio
async def test_a_frame_is_held_unless_the_page_around_says_it_is_not(
    answer: Any, held: bool
) -> None:
    released: list[str] = []

    class Relay:
        async def send(self, method: str, params: dict[str, Any], _sid: str) -> dict[str, Any]:
            if method == "Runtime.callFunctionOn":
                assert "holdsFrame(this)" in params["functionDeclaration"]
                if isinstance(answer, Exception):
                    raise answer
                return {"result": {} if answer is None else {"value": answer}}
            if method == "Runtime.releaseObject":
                released.append(params["objectId"])
            return {
                "Page.getFrameTree": {"frameTree": {"frame": {"id": "TOP"}}},
                "Page.createIsolatedWorld": {"executionContextId": 3},
                "DOM.getFrameOwner": {"backendNodeId": 5},
                "DOM.resolveNode": {"object": {"objectId": "o1"}},
            }.get(method, {})

    frames = fr.FrameOps(Relay(), "S", fr.FrameRegistry(), "walker")
    assert await frames.held("F") is held
    assert released == ["o1"]


@pytest.mark.asyncio
async def test_what_was_read_of_a_frame_a_secret_field_took_is_dropped() -> None:
    class Read(Frames):
        async def slot_frames(self, _n: int) -> list[str]:
            return ["F"]

        async def url(self, _frame: str) -> str:
            return PAGE

        async def outline(self, _frame: str, _budget: int) -> Any:
            return 1, PAGE, [{"depth": 0, "role": "button", "name": "KC-493021", "ref": "f1e1"}]

    for held in (False, True):
        browser = Gateway(sites=False, frames=Read(held=held))
        node = {"depth": 0, "role": "iframe", "name": "Code", "slot": 0}
        browser.walker["snapshot"] = {"nodes": [node], "url": PAGE, "title": ""}
        shown = (await ops.run_op("snapshot", {}, browser.ctx))["snapshot"]
        assert ("KC-493021" in shown, "Code" in shown) == (not held, not held)


# --- uploads ---------------------------------------------------------------------


@pytest.fixture()
def note(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    file = tmp_path / "note.txt"
    file.write_text("hello", encoding="utf-8")
    rows: list[str] = []
    monkeypatch.setattr(upload, "_audit_all", lambda _staged, outcome: rows.append(outcome))
    return {"path": str(file), "staged": tmp_path / "staged", "rows": rows}


def _left(note: dict[str, Any]) -> list[Path]:
    return [p for p in note["staged"].rglob("*") if p.is_file()]


async def _upload(browser: Gateway, note: dict[str, Any], **args: Any) -> dict[str, Any]:
    browser.walker["fileInput"] = {"ok": True, "multiple": False, "directory": False}
    ctx = dataclasses.replace(browser.ctx, upload_dir=note["staged"])
    return await run_upload(ctx, {"path": note["path"], **args})


@pytest.mark.parametrize("via", ["input", "chooser", "drop"])
@pytest.mark.asyncio
async def test_files_for_a_refused_page_are_not_even_copied(note: dict[str, Any], via: str) -> None:
    for args in ({"ref": "e1"}, {"x": 5, "y": 6}):
        if via == "input" and "x" in args:
            continue
        browser = Gateway(landing_url=[OTHER])
        out = await _upload(browser, note, via=via, **args)
        assert out["code"] == "site_not_allowed" and browser.sent() == []
    assert not note["staged"].exists() and note["rows"] == []


@pytest.mark.parametrize("via", ["input", "drop"])
@pytest.mark.asyncio
async def test_a_page_that_changed_while_the_files_were_copied_gets_none(
    note: dict[str, Any], via: str
) -> None:
    browser = Gateway(landing_url=lambda _kw: [OTHER] if _left(note) else [PAGE])
    out = await _upload(browser, note, via=via, ref="e1")
    assert out["code"] == "site_not_allowed" and browser.sent() == []
    assert _left(note) == [] and note["rows"] == ["site_not_allowed"]


@pytest.mark.parametrize(
    ("address", "code"), [(PAGE, None), (OTHER, "site_not_allowed"), ("", "site_not_allowed")]
)
@pytest.mark.asyncio
async def test_a_picker_is_judged_by_the_page_its_input_is_in(
    note: dict[str, Any], address: str, code: str | None
) -> None:
    opened = {"node": 7, "frame": "OWN", "address": address, "mode": "selectSingle", "loader": "L"}
    browser = Gateway(
        chooser_files=lambda kw: {"ok": True} if "opened" in kw else {"ok": True, "opened": opened}
    )
    out = await _upload(browser, note, via="chooser", x=5, y=6)
    assert out.get("code") == code
    given = [kw for _name, kw in browser.sent() if "files" in kw]
    assert len(given) == (0 if code else 1) and bool(_left(note)) is (code is None)
    assert note["rows"] == [code or "ok"]


@pytest.mark.asyncio
async def test_a_picker_that_takes_one_file_is_told_so_and_one_that_did_not_open_too(
    note: dict[str, Any], tmp_path: Path
) -> None:
    second = tmp_path / "second.txt"
    second.write_text("x", encoding="utf-8")
    opened = {"node": 7, "frame": "TOP", "address": PAGE, "mode": "selectSingle", "loader": "L"}
    for answer, code in (
        ({"ok": True, "opened": opened}, "not_multiple"),
        ({"ok": False, "code": "no_chooser"}, "no_chooser"),
    ):
        browser = Gateway(chooser_files=answer)
        both = {**note, "path": [note["path"], str(second)]}
        assert (await _upload(browser, both, via="chooser", x=5, y=6))["code"] == code
        assert len(browser.sent()) == 1 and _left(note) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", ["landing_url", "drop_files"])
async def test_files_do_not_stay_behind_when_the_browser_fails_at_the_end(
    note: dict[str, Any], fails: str
) -> None:
    def answer(_kw: Any) -> Any:
        if _left(note):
            raise ConnectionError("the tab closed")
        return [PAGE]

    browser = Gateway(**{fails: answer})
    with pytest.raises(ConnectionError):
        await _upload(browser, note, via="drop", x=5, y=6)

    async def swept() -> bool:
        return not _left(note)

    await async_wait_until(swept)
    assert note["rows"] == ["browser_error"]


def test_hit_identifies_the_frame_and_loader() -> None:
    chrome = Chrome()
    chrome.trees[None]["frame"]["loaderId"] = "L1"
    assert helper_worker._local_landing_url(chrome, points=[(5, 5)]) == [[PAGE, "TOP", "L1"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(("via", "helper"), [("input", "set_files"), ("drop", "drop_files")])
async def test_file_worker_receives_the_judged_document(
    note: dict[str, Any], via: str, helper: str
) -> None:
    browser = Gateway(**{helper: {"ok": True}})
    assert (await _upload(browser, note, via=via, ref="e1"))["ok"]
    assert browser.sent()[-1][1]["judged"] == [PAGE, "F", "L"]


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["chooser", "drop"])
async def test_site_grant_checks_the_receiving_document(note: dict[str, Any], via: str) -> None:
    opened = {
        "node": 7,
        "address": "https://elsewhere.test/file",
        "frame": "F",
        "loader": "L",
        "mode": "selectSingle",
    }
    browser = Gateway(
        sites=False,
        chooser_files={"ok": True, "opened": opened},
        drop_files={"ok": True},
        landing_url=[opened["address"]],
    )
    browser.ctx = dataclasses.replace(
        browser.ctx, approved_host="app.example", url_allowed=lambda _: True
    )
    out = await _upload(browser, note, via=via, x=5, y=6)
    assert out["code"] == "trust_scope_changed"
    assert not any("files" in kw for _, kw in browser.sent())


def test_hit_names_the_loader_of_the_address_it_gives() -> None:
    """A page that is replaced before the hit is found is named whole: its address and its loader."""

    class Loads(Chrome):
        def _DOM_getNodeForLocation(self, sid: str | None, p: Any) -> Any:
            self.trees[None]["frame"].update(url=OTHER, loaderId="L2")
            return super()._DOM_getNodeForLocation(sid, p)

    chrome = Loads()
    chrome.trees[None]["frame"]["loaderId"] = "L1"
    assert helper_worker._local_landing_url(chrome, points=[(5, 5)]) == [[OTHER, "TOP", "L2"]]


@pytest.mark.asyncio
async def test_a_grant_is_for_the_page_that_gets_the_file_not_for_the_button(
    note: dict[str, Any],
) -> None:
    opened = {"node": 7, "address": PAGE, "frame": "TOP", "loader": "L", "mode": "selectSingle"}
    browser = Gateway(
        landing_url=[DEEP],
        chooser_files=lambda kw: {"ok": True} if "files" in kw else {"ok": True, "opened": opened},
    )
    browser.ctx = dataclasses.replace(browser.ctx, approved_host="app.example")
    assert (await _upload(browser, note, via="chooser", x=5, y=6))["ok"] is True
    assert browser.sent()[-1][1]["opened"] == opened
