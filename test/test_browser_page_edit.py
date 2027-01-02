"""The person's clipboard in a takeover: paste in, selection out, focus by point, shortcut keys."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from browser_live_helpers import SESSION
from test_browser_live_routes import _app, _home, _live, _post  # noqa: F401 - autouse fixture

from kiro_crew.browser_harness import live_hub as lh
from kiro_crew.browser_harness import page_edit
from kiro_crew.browser_harness import takeover as tk


class Frames:
    """The stream's registry, with one frame that runs in its own process."""

    def all_sessions(self) -> list[tuple[str, str, str]]:
        return [("F2", "child", SESSION)]


class Page:
    """A tab whose document answers *top*; each world of a child frame answers *worlds*.

    Worlds are named ``session/frame``. ``F3`` is a frame of another origin in the tab's own
    process, ``F2`` one in a process of its own, at (100, 200) in the tab.
    """

    def __init__(self, top: Any, **worlds: Any) -> None:
        self.top = top
        self.worlds = {"F1": top, **worlds}
        self.calls: list[tuple[str, dict[str, Any], str | None]] = []
        self._ctx: dict[int, str] = {}
        #: What the hit test finds, per session: ``(node, frame)``.
        self.hits: dict[str, tuple[int, str]] = {}
        #: The size F2's own document sees: its box in the tab is 400 by 300.
        self.inner = [400, 300]
        self.focused: list[tuple[str, int, str]] = []

    async def send(self, method: str, params: dict[str, Any], session_id: str | None = None) -> Any:
        self.calls.append((method, params, session_id))
        root = "F1" if session_id == SESSION else "F2"
        if method == "Page.getFrameTree":
            kids = [{"frame": {"id": "F3", "url": "https://b.test/"}}] if root == "F1" else []
            return {
                "frameTree": {"frame": {"id": root, "url": "https://a.test/"}, "childFrames": kids}
            }
        if method == "Page.createIsolatedWorld":
            self._ctx[len(self._ctx) + 1] = params["frameId"]
            return {"executionContextId": len(self._ctx)}
        if method == "Runtime.evaluate":
            if "visualViewport" in params["expression"]:
                return {"result": {"value": [0, 1000 if root == "F1" else 0]}}
            if "innerWidth" in params["expression"]:
                return {"result": {"value": self.inner}}
            in_world = "contextId" in params
            value = self.worlds.get(self._ctx[params["contextId"]]) if in_world else self.top
            if isinstance(value, Exception):
                raise value
            return {"result": {"value": value}}
        if method == "DOM.getNodeForLocation":
            node, frame = self.hits[str(session_id)]
            return {"backendNodeId": node, "frameId": frame}
        if method == "DOM.describeNode":
            held = {"nodeName": "IFRAME", "frameId": "F2"} if params["backendNodeId"] == 9 else {}
            return {"node": {"nodeName": "INPUT", **held}}
        if method == "DOM.getBoxModel":
            return {"model": {"content": [100, 200, 500, 200, 500, 500, 100, 500]}}
        if method == "DOM.resolveNode":
            world = self._ctx[params["executionContextId"]]
            return {"object": {"objectId": f"{params['backendNodeId']}:{world}"}}
        if method == "Runtime.callFunctionOn":
            node, world = params["objectId"].split(":")
            self.focused.append((str(session_id), int(node), world))
            return {"result": {"value": int(node) != 7}}  # node 7 is no field
        return {}

    def scripts(self) -> list[str]:
        """The scripts run in a world of ours, the page's own document first."""
        return [
            p["expression"] for m, p, _s in self.calls if "contextId" in p and "expression" in p
        ]


@pytest.mark.asyncio
async def test_a_paste_goes_in_whole_as_data_in_one_script_of_ours() -> None:
    page = Page({"done": True})
    text = 'line 1\n"line" 2\u2028</script> \U0001f600'
    assert await page_edit.paste(page, SESSION, text) is True  # type: ignore[arg-type]
    (script,) = page.scripts()
    assert script.endswith(f'({json.dumps(text)}, "")'), "the text goes in as data, never as code"
    assert not [m for m, _p, _s in page.calls if m.startswith("Input.")], "no second step to race"


@pytest.mark.asyncio
async def test_a_menus_paste_names_the_field_its_press_focused() -> None:
    page = Page({"done": False})
    page.hits = {SESSION: (5, "F1")}
    await tk.dispatch_input(page, SESSION, {"type": "focus", "x": 1, "y": 1, "id": "7-a"})  # type: ignore[arg-type]
    given = next(p for m, p, _s in page.calls if m == "Runtime.callFunctionOn")["arguments"]
    assert given == [{"value": "7-a"}]
    event = {"type": "paste", "text": "x", "id": "7-a"}
    assert await tk.dispatch_input(page, SESSION, event) == 0, "a read-only field took nothing"  # type: ignore[arg-type]
    assert page.scripts()[-1].endswith('("x", "7-a")')


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [{"done": False}, {"frame": True}, None])
async def test_a_paste_whose_field_went_away_is_refused(answer: Any) -> None:
    event = {"type": "paste", "text": "secret"}
    assert await tk.dispatch_input(Page(answer), SESSION, event, frames=Frames()) == 0  # type: ignore[arg-type]
    gone = Page(RuntimeError("Execution context was destroyed"))
    assert await tk.dispatch_input(gone, SESSION, event) == 0  # type: ignore[arg-type]


@pytest.mark.asyncio
@pytest.mark.parametrize("frame", ["F2", "F3"])
async def test_a_paste_a_copy_and_a_cut_reach_the_frame_of_another_origin(frame: str) -> None:
    there = {"done": True, "text": "picked", "id": "s1", "cut": True}
    page = Page({"frame": True}, **{frame: there})
    assert await page_edit.paste(page, SESSION, "x", Frames()) is True  # type: ignore[arg-type]
    got = await page_edit.selected_text(
        page, SESSION, Frames(), cutting=True  # type: ignore[arg-type]
    )
    assert got == ("picked", "s1")
    assert page.scripts()[-1].endswith("(true) : null"), "only a cut has the page keep it"
    assert await page_edit.cut(page, SESSION, "s1", Frames()) is True  # type: ignore[arg-type]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, sent", [({"cut": True}, 1), ({"cut": False}, 0), (None, 0)])
async def test_a_cut_names_its_selection_and_says_whether_it_went(answer: Any, sent: int) -> None:
    page = Page(answer)
    event = {"type": "cut", "id": 's"1'}
    assert await tk.dispatch_input(page, SESSION, event) == sent  # type: ignore[arg-type]
    assert page.scripts()[0].endswith(f"({json.dumps(event['id'])})")
    assert not [m for m, _p, _s in page.calls if m.startswith("Input.")]


@pytest.mark.asyncio
async def test_a_password_box_in_a_frame_of_another_origin_is_told_as_one() -> None:
    field = {"editable": True, "kind": "password", "mode": ""}
    page = Page({"editable": True, "kind": "frame", "mode": ""}, F2=field)
    assert await tk.focused_field(page, SESSION, Frames()) == field  # type: ignore[arg-type]
    assert (await tk.focused_field(page, SESSION))["kind"] == "frame"  # type: ignore[arg-type]


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [{"frame": True}, None])
async def test_a_selection_that_cannot_be_read_is_not_nothing(value: Any) -> None:
    empty = Page({"text": "", "id": ""})
    assert await page_edit.selected_text(empty, SESSION) == ("", "")  # type: ignore[arg-type]
    with pytest.raises(LookupError):
        await page_edit.selected_text(Page(value), SESSION)  # type: ignore[arg-type]
    assert empty.scripts()[0].endswith("(false)"), "a copy leaves nothing in the page"


@pytest.mark.asyncio
async def test_a_long_press_focuses_the_field_under_it_in_whichever_frame() -> None:
    event = {"type": "focus", "x": 100, "y": 125, "w": 640}
    page = Page(None)
    page.hits = {SESSION: (5, "F1")}
    assert await tk.dispatch_input(page, SESSION, event, scale=0.5, frames=Frames()) == 1  # type: ignore[arg-type]
    hit = next(p for m, p, _s in page.calls if m == "DOM.getNodeForLocation")
    assert (hit["x"], hit["y"]) == (200, 1250), "page pixels, counted from the top of the document"
    assert page.focused == [(SESSION, 5, "F1")]
    assert not [m for m, _p, _s in page.calls if m.startswith("Input.")], "nothing is clicked"
    # A frame in the tab's own process, then one in its own: its own coordinates, its own session.
    page.hits = {SESSION: (6, "F3")}
    assert await page_edit.focus_at(page, SESSION, 200, 250, Frames()) is True  # type: ignore[arg-type]
    page.hits = {SESSION: (9, "F1"), "child": (5, "F2")}
    assert await page_edit.focus_at(page, SESSION, 200, 250, Frames()) is True  # type: ignore[arg-type]
    assert page.focused[1:] == [(SESSION, 6, "F3"), ("child", 5, "F2")]
    hit = [p for m, p, _s in page.calls if m == "DOM.getNodeForLocation"][-1]
    assert (hit["x"], hit["y"]) == (100, 50)
    # Drawn at half its size, the same point is over another field of it.
    page.inner = [800, 600]
    assert await page_edit.focus_at(page, SESSION, 200, 250, Frames()) is False  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_a_long_press_on_no_field_says_so() -> None:
    page = Page(None)
    page.hits = {SESSION: (7, "F1")}
    assert await page_edit.focus_at(page, SESSION, 1, 1, Frames()) is False  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "raw, code",
    [
        ({"type": "paste"}, "invalid_input_event"),
        ({"type": "paste", "text": ""}, "invalid_input_event"),
        ({"type": "paste", "text": 5}, "invalid_input_event"),
        ({"type": "paste", "text": "x", "id": 5}, "invalid_input_event"),
        ({"type": "paste", "text": "a" * (tk.MAX_PASTE_CHARS + 1)}, "paste_too_long"),
        ({"type": "cut"}, "invalid_input_event"),
        ({"type": "cut", "id": "x" * 65}, "invalid_input_event"),
        ({"type": "focus", "x": -1, "y": 1}, "invalid_input_event"),
    ],
)
def test_a_bad_paste_or_focus_is_refused(raw: dict[str, Any], code: str) -> None:
    with pytest.raises(tk.InputEventError) as info:
        tk.parse_input_event(raw)
    assert info.value.code == code


@pytest.mark.parametrize(
    "mac, key, sent, modifiers, commands",
    [
        (False, "a", 4, 2, None),  # Cmd+A on the person's Mac, browser on Linux or Windows
        (True, "a", 2, 4, ["selectAll"]),  # Ctrl+A on their PC, browser on a Mac
        (True, "z", 2 | 8, 4 | 8, ["redo"]),
        (True, "a", 4 | 8, 4 | 8, None),  # Cmd+Shift+A is another shortcut
        (True, "c", 2, 2, None),  # Ctrl+C in a web terminal stays Ctrl+C
        (True, "d", 2, 2, None),
        # Never a native copy or cut: it would write the clipboard of the browser's computer.
        (True, "c", 4, 4, None),
        (True, "x", 4, 4, None),
    ],
)
def test_a_shortcut_goes_out_on_the_browsers_own_shortcut_key(
    mac: bool, key: str, sent: int, modifiers: int, commands: list[str] | None
) -> None:
    raw = {"type": "key", "action": "press", "key": key, "modifiers": sent, "primary": True}
    down, up = (p for _m, p in tk.cdp_calls(tk.parse_input_event(raw), mac=mac))
    assert (down["modifiers"], up["modifiers"]) == (modifiers, modifiers)
    assert down.get("commands") == commands and "commands" not in up


def test_a_key_not_marked_as_a_shortcut_keeps_its_modifiers() -> None:
    raw = {"type": "key", "action": "down", "key": "c", "modifiers": 2}
    assert tk.cdp_calls(tk.parse_input_event(raw), mac=True)[0][1]["modifiers"] == 2


@pytest.mark.asyncio
async def test_paste_and_selection_over_the_routes_need_the_takeover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _wire = _app()
    _stream, relay = await _live()
    relay.answers["Page.getFrameTree"] = {
        "frameTree": {"frame": {"id": "F1", "url": "https://a.test"}}
    }
    relay.answers["Page.createIsolatedWorld"] = {"executionContextId": 1}
    page: dict[str, Any] = {"text": "picked", "id": "s1", "done": True, "cut": True}
    relay.answers["Runtime.evaluate"] = {"result": {"value": page}}
    recorded: list[str] = []
    recorder = SimpleNamespace(user_input=lambda _key, event, _url: recorded.append(event.type))
    monkeypatch.setattr(lh.get_live_hub(), "recorder", recorder)
    paste = {"session_key": "chat-1", "event": {"type": "paste", "text": "p" * 50_000}}
    async with TestClient(TestServer(app)) as client:
        for path, body in (
            ("/api/browser/input/event", paste),
            ("/api/browser/input/selection", {"session_key": "chat-1"}),
        ):
            status, out = await _post(client, path, body)
            assert status == 409 and out["code"] == "not_in_control"
        assert relay.calls == []
        await _post(client, "/api/browser/input/claim", {"session_key": "chat-1"})
        status, out = await _post(client, "/api/browser/input/event", paste)
        assert status == 200 and out["sent"] == 1 and "focus" not in out
        for more, kept in (
            ({}, "(true)"),
            ({"cut": False}, "(false)"),
            ({"cut": "yes"}, "(false)"),
            ({"cut": True}, "(true)"),
        ):
            body = {"session_key": "chat-1", **more}
            status, out = await _post(client, "/api/browser/input/selection", body)
            assert status == 200 and out["text"] == "picked"
            assert relay.calls[-1][1]["expression"].endswith(kept)
        cut = {"session_key": "chat-1", "event": {"type": "cut", "id": out["id"]}}
        assert (await _post(client, "/api/browser/input/event", cut))[1]["sent"] == 1
        page["cut"] = False
        assert (await _post(client, "/api/browser/input/event", cut))[1]["sent"] == 0
        assert recorded == ["paste", "cut"], "a cut that was refused is no step of the replay"
        # A long press that found no field says so, whatever the page has focused.
        press = {"session_key": "chat-1", "event": {"type": "focus", "x": 1, "y": 1}}
        _status, out = await _post(client, "/api/browser/input/event", press)
        assert out["sent"] == 0 and out["focus"]["editable"] is False
        # Only a human check's own box is theirs: nothing is pasted or read outside it.
        sess = lh.get_live_hub().get("chat-1")
        assert sess is not None
        sess.input_rect = (0.0, 0.0, 10.0, 10.0)
        sent = len(relay.calls)
        assert (await _post(client, "/api/browser/input/event", paste))[1]["sent"] == 0
        _status, out = await _post(
            client, "/api/browser/input/selection", {"session_key": "chat-1"}
        )
        assert out["text"] == "" and len(relay.calls) == sent


@pytest.mark.asyncio
async def test_a_selection_read_that_hangs_lets_later_input_go(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _live()
    hub = lh.get_live_hub()
    assert await hub.claim("chat-1")
    monkeypatch.setattr(lh, "SELECTION_TIMEOUT_S", 0)

    async def never(*_args: Any, **_kwargs: Any) -> Any:
        await asyncio.Event().wait()

    monkeypatch.setattr(page_edit, "selected_text", never)
    with pytest.raises(LookupError, match="selection_unreadable"):
        await hub.selected_text("chat-1")
    assert not hub.get("chat-1").input_fence.locked()  # type: ignore[union-attr]
