"""An ``upload`` into a file field inside a cross-origin frame goes to that frame's site.

The card names the frame's site, and a grant or an Allow counts for that site alone, not
for the page around the frame. ``upload._give_frame`` holds the field before the frame's
address is judged, so a frame that goes elsewhere gets nothing. The last tests load real
frames in the headless Chromium ``KIROCREW_TEST_CHROMIUM`` names.
"""

from __future__ import annotations

import dataclasses
import html
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from browser_upload_helpers import run_upload, sent
from test_browser_card_ask import _State
from test_browser_ops_route import _install, _no_stream, _Supervisor
from test_browser_walker_held_frames import _framed, _Tab, _tab, _url, ports  # noqa: F401
from test_browser_walker_shadow import CHROMIUM_ENV

from kiro_crew import browser_host_trust as bht
from kiro_crew.browser_harness import frames as fr
from kiro_crew.browser_harness import helper_worker
from kiro_crew.browser_harness import live_hub as hub_mod
from kiro_crew.browser_harness import ops, upload
from kiro_crew.browser_harness.host_vet import HostCheck
from kiro_crew.browser_harness.relay import CdpError
from kiro_crew.dashboard.handlers import browser_card_ask as card
from kiro_crew.dashboard.handlers import browser_ops as mod
from kiro_crew.testing.wait import async_wait_until
from kiro_crew.trust_patterns import approval_command

real = pytest.mark.skipif(not os.environ.get(CHROMIUM_ENV), reason=f"{CHROMIUM_ENV} is not set")
pytestmark = pytest.mark.asyncio

PAGE, FRAME = "https://app.example/form", "https://files.example/in"
_SESSION = "dashboard:chat-1"


# --- the field in the frame --------------------------------------------------------


class _Relay:
    """The CDP session of one frame, with its file field ``o1``."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.given: dict[str, Any] = {}
        self.owner = "F"
        self.url = FRAME
        self.field: dict[str, Any] = {"subtype": "node", "objectId": "o1"}
        self.fails = ""

    async def send(
        self, method: str, params: dict[str, Any], sid: str, **_kw: Any
    ) -> dict[str, Any]:
        assert sid == "S", "every message is for the frame's own session"
        self.sent.append(method)
        if method == self.fails:
            raise CdpError(method, {"message": "Cannot find context with specified id"})
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "F", "url": self.url, "loaderId": "L"}}}
        if method == "Runtime.callFunctionOn" and params.get("arguments"):
            assert params["arguments"] == [{"objectId": "root"}]
            return {"result": {"value": self.url}}
        if method == "Runtime.callFunctionOn":
            return {"result": {"objectId": "root"}}
        if method == "DOM.describeNode":
            return {"node": {"frameId": self.owner}}
        if method == "Page.createIsolatedWorld":
            return {"executionContextId": 3}
        if method == "Runtime.evaluate" and "snapshot" in params["expression"]:
            return {"result": {"value": {"nodes": []}}}
        if method == "Runtime.evaluate":
            assert params == {"expression": 'walker.fileInput("e1", true)', "contextId": 3}
            return {"result": self.field}
        if method == "DOM.setFileInputFiles":
            self.given = params
        if method == "DOM.performSearch":  # no slot on the page
            return {"searchId": "s", "resultCount": 0}
        return {}


def _one_frame(relay: Any) -> fr.FrameOps:
    registry = fr.FrameRegistry()
    registry.parent = "TOP"
    info = {"sessionId": "S", "targetInfo": {"targetId": "F", "type": "iframe"}}
    registry.handle({"method": "Target.attachedToTarget", "sessionId": "TOP", "params": info})
    return fr.FrameOps(relay, "TOP", registry, "walker")


async def _fine(_url: str, _owner: str, _loader: str) -> None:
    return None


async def _give(relay: Any, judge: Any = _fine, tag: int = 1) -> Any:
    return await upload._give_frame(_one_frame(relay), (tag, "e1"), ["/s/a.txt"], judge)


async def test_the_field_is_held_before_the_frame_s_address_is_judged() -> None:
    relay, judged = _Relay(), []

    async def judge(url: str, _owner: str, _loader: str) -> None:
        judged.append((url, list(relay.sent)))

    assert await _give(relay, judge) == {"ok": True}
    ((url, calls),) = judged
    assert url == FRAME and calls.index("Runtime.evaluate") < calls.index("DOM.describeNode")
    assert calls[-1] == "Page.getFrameTree"
    assert relay.given == {"files": ["/s/a.txt"], "objectId": "o1"}
    # A takeover cuts an op short where it waits, and its staged copy is then dropped: a
    # field that has its files is waited on no more.
    assert relay.sent[-1] == "DOM.setFileInputFiles"


async def test_a_frame_that_is_refused_gets_no_file_and_frees_the_field() -> None:
    relay, no = _Relay(), {"ok": False, "code": "site_not_allowed", "error": "no"}

    async def judge(_url: str, _owner: str, _loader: str) -> dict[str, Any]:
        return no

    assert await _give(relay, judge) is no
    assert not relay.given and relay.sent[-1] == "Runtime.releaseObject"


@pytest.mark.parametrize("gone", ["Runtime.evaluate", "DOM.setFileInputFiles"])
async def test_a_frame_that_left_its_document_gets_no_file(gone: str) -> None:
    relay = _Relay()
    relay.fails = gone
    assert await _give(relay) == {"ok": False}
    assert not relay.given


async def test_a_ref_that_is_no_file_field_or_no_frame_gets_no_file() -> None:
    relay = _Relay()
    relay.field = {"type": "object", "subtype": "null", "value": None}
    assert await _give(relay) == {"ok": False}
    assert await _give(relay, tag=7) == {"ok": False}
    assert not relay.given


# --- the op ------------------------------------------------------------------------


class _Frames:
    """``FrameOps`` with one frame, tag 1, at *urls*: one per read, the last one stays."""

    walker = "walker"

    def __init__(self, *urls: str, field: dict[str, Any] | None = None) -> None:
        self.urls = list(urls)
        self.field = field or {"ok": True, "multiple": False, "directory": False}
        self.given: list[list[str]] = []

    def frame_of(self, tag: int) -> str:
        return "F" if tag == 1 else ""

    async def held(self, _frame: str) -> bool:
        return False

    async def url_for_ref(self, tag: int) -> str:
        if tag != 1:
            return ""
        return self.urls.pop(0) if len(self.urls) > 1 else self.urls[0]

    async def call(self, _tag: int, method: str, _ref: str, *_args: Any) -> Any:
        return self.field if method == "fileInput" else None

    async def where(self, _frame: str) -> tuple[str, int]:
        return "S", 3

    async def url(self, _frame: str) -> str:
        return await self.url_for_ref(1)

    async def document(self, _frame: str) -> tuple[str, str]:
        return await self.url_for_ref(1), "L"

    async def field_root(self, _session: str, _field: str) -> str:
        return "root"

    async def field_matches(self, _session: str, _field: str, _root: str, _url: str) -> bool:
        return True

    async def field_document(self, _session: str, _root: str) -> tuple[str, str, str]:
        url, loader = await self.document("F")
        return url, "F", loader

    async def _send(self, method: str, params: dict[str, Any], _sid: str) -> dict[str, Any]:
        if method == "DOM.setFileInputFiles":
            self.given.append(params["files"])
        return {"result": {"subtype": "node", "objectId": "o1"}}


@pytest.fixture
def receipt(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    _floor_monkeypatch.setenv("HOME", str(home))
    _floor_monkeypatch.setenv("USERPROFILE", str(home))
    (home / "receipt.txt").write_bytes(b"total 12.50")
    return home / "receipt.txt"


def _ctx(tmp_path: Path, frames: Any, **more: Any) -> ops.OpContext:
    async def helper(name: str, **_kw: Any) -> Any:
        assert name in ("current_tab", "landing_url"), f"{name}: the files are not the page's"
        return {"url": PAGE} if name == "current_tab" else [[PAGE, "F", "L"]]

    return ops.OpContext(
        helper=helper, upload_dir=tmp_path / "staged", frames=lambda: frames, **more
    )


def _left(tmp_path: Path) -> list[Path]:
    return [p for p in (tmp_path / "staged").rglob("*") if p.is_file()]


async def test_the_frame_s_field_gets_the_staged_copy(tmp_path: Path, receipt: Path) -> None:
    frames = _Frames(FRAME)
    args = {"ref": "f1e1", "path": str(receipt)}
    out = await run_upload(_ctx(tmp_path, frames, approved_host="files.example"), args)
    assert out == {"ok": True, "ref": "f1e1", "file": "receipt.txt", "size": 11}
    ((staged,),) = frames.given
    assert Path(staged) != receipt and Path(staged).read_bytes() == b"total 12.50"


@pytest.mark.parametrize(
    ("args", "urls", "code"),
    [
        ({"via": "drop"}, [FRAME], "bad_ref"),
        ({"via": "chooser"}, [FRAME], "bad_ref"),
        ({"ref": "f2e1"}, [FRAME], "ref_stale"),
        ({}, ["about:srcdoc"], "frame_refused"),
        ({}, [""], "ref_stale"),
    ],
)
async def test_a_frame_that_cannot_take_files_is_refused_before_one_is_read(
    tmp_path: Path, receipt: Path, args: dict[str, Any], urls: list[str], code: str
) -> None:
    frames = _Frames(*urls)
    out = await run_upload(_ctx(tmp_path, frames), {"ref": "f1e1", "path": str(receipt), **args})
    assert out["code"] == code and frames.given == []
    assert not (tmp_path / "staged").exists()


async def test_a_folder_field_in_a_frame_is_refused(tmp_path: Path, receipt: Path) -> None:
    frames = _Frames(FRAME, field={"ok": True, "multiple": True, "directory": True})
    args = {"ref": "f1e1", "path": str(receipt)}
    out = await run_upload(_ctx(tmp_path, frames), args)
    assert out["code"] == "folder_field_unsupported" and frames.given == []


async def test_a_frame_with_no_stream_to_read_it_is_stale(tmp_path: Path, receipt: Path) -> None:
    out = await run_upload(_ctx(tmp_path, None), {"ref": "f1e1", "path": str(receipt)})
    assert out["code"] == "ref_stale"


@pytest.mark.parametrize(
    ("then", "code"),
    [("https://other.example/", bht.SCOPE_CHANGED_CODE), ("about:blank", "frame_refused")],
)
async def test_a_frame_that_moved_while_the_files_were_copied_gets_none(
    tmp_path: Path, receipt: Path, then: str, code: str
) -> None:
    class Moves(_Frames):
        async def url_for_ref(self, tag: int) -> str:
            return then if _left(tmp_path) else FRAME

    frames = Moves(FRAME)
    ctx = _ctx(tmp_path, frames, approved_host="files.example")
    out = await run_upload(ctx, {"ref": "f1e1", "path": str(receipt)})
    assert out["code"] == code and frames.given == [] and _left(tmp_path) == []


async def test_an_app_s_session_sends_files_only_to_a_frame_of_its_sites(
    tmp_path: Path, receipt: Path
) -> None:
    for allowed in (True, False):
        frames = _Frames(FRAME)
        ctx = _ctx(
            tmp_path,
            frames,
            sites=("https://app.example/*",),
            url_allowed=lambda url, ok=allowed: url == PAGE or ok,
        )
        out = await run_upload(ctx, {"ref": "f1e1", "path": str(receipt)})
        assert out.get("code") == (None if allowed else "frame_refused")
        assert len(frames.given) == int(allowed)


@pytest.mark.parametrize(
    ("found", "gets"),
    [
        (HostCheck(False, ("203.0.113.7",)), True),
        (None, True),  # a listed origin or an address: no name to look up
        (HostCheck(True, ("10.0.0.5",)), False),
        (HostCheck(False, ()), False),
    ],
)
async def test_a_frame_on_a_site_nobody_can_look_up_gets_no_file(
    tmp_path: Path, receipt: Path, found: HostCheck | None, gets: bool
) -> None:
    async def check(url: str) -> HostCheck | None:
        return found if url == FRAME else None

    frames = _Frames(FRAME)
    ctx = _ctx(tmp_path, frames, check_host=check)
    out = await run_upload(ctx, {"ref": "f1e1", "path": str(receipt)})
    assert out.get("code") == (None if gets else "frame_refused")
    assert len(frames.given) == int(gets)
    assert (tmp_path / "staged").exists() is gets


async def test_the_settings_file_is_read_off_the_event_loop() -> None:
    threads: list[int] = []

    def allowed(_url: str) -> bool:
        threads.append(threading.get_ident())
        return True

    async def helper(_name: str, **_kw: Any) -> None:
        return None

    assert await ops.url_passes(ops.OpContext(helper=helper, url_allowed=allowed), FRAME)
    assert threads and threading.get_ident() not in threads


# --- the card and the site grant ---------------------------------------------------


@pytest.fixture
def route(monkeypatch: pytest.MonkeyPatch, _floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    """The op route on a tab at ``PAGE`` that holds ``FRAME``; the ``_Frames`` it reads."""
    _floor_monkeypatch.setattr(mod, "_sel", lambda: MagicMock())
    _floor_monkeypatch.setattr(bht, "_pending", {})
    hub_mod.reset_live_hub()
    supervisor = _Supervisor()
    supervisor.tab = {"targetId": "T1", "url": PAGE, "title": "t"}
    supervisor.relay.came_from_inward = AsyncMock(return_value=0)
    _install(monkeypatch, supervisor)
    _no_stream(monkeypatch)
    frames = _Frames(FRAME)
    monkeypatch.setattr(mod, "frame_ops", lambda *_a, **_k: frames)
    hub_mod.get_live_hub()._session(bht.browser_session_key(_SESSION)).url = PAGE
    yield frames
    hub_mod.reset_live_hub()


def _granted(*hosts: str, **slot: Any) -> _State:
    state = _State()
    patterns = {bht.grant_pattern(bht.trust_key(host, "act")) for host in hosts}
    state._slots["chat-1"] = SimpleNamespace(
        key="chat-1", _trusted_patterns=patterns, _trusted_pattern_deadlines={}, **slot
    )
    config = SimpleNamespace(confirm_tools=[], confirm_tools_unknown=False)
    state.context_builder = SimpleNamespace(  # type: ignore[attr-defined]
        hooks=SimpleNamespace(_config=config)
    )
    return state


async def _post(state: _State, receipt: Path, **more: Any) -> dict[str, Any]:
    args = sent({"ref": "f1e1", "path": str(receipt)})
    answer, _status = await mod.run_browser_op(_SESSION, "upload", args, state=state, **more)
    return answer


async def test_the_card_names_the_frame_s_site_and_offers_trust_for_it(
    route: _Frames, receipt: Path
) -> None:
    state = _granted("app.example")  # a grant on the page around the frame does not cover it
    answer = await _post(state, receipt)
    assert answer["code"] == "needs_approval" and route.given == []
    ((asked,),) = state.opened
    assert asked["question"].splitlines()[-1] == "To files.example, in a frame of the page"
    assert card.trust_label("files.example") in [o["label"] for o in asked["options"]]


@pytest.mark.parametrize("cls", ["act", "read"])
async def test_a_grant_on_the_frame_s_site_covers_the_upload(
    route: _Frames, receipt: Path, cls: str
) -> None:
    state = _granted()
    state._slots["chat-1"]._trusted_patterns.add(  # type: ignore[attr-defined]
        bht.grant_pattern(bht.trust_key("files.example", cls))
    )
    answer = await _post(state, receipt)
    if cls == "read":
        assert answer["code"] == "needs_approval" and route.given == []
    else:
        assert answer["ok"] is True and state.opened == [] and len(route.given) == 1


async def test_an_allow_sends_the_files_to_the_site_the_card_named(
    route: _Frames, receipt: Path
) -> None:
    for then in (FRAME, "https://other.example/"):
        state = _granted()
        asked = await _post(state, receipt)
        state.answer(asked["ask_id"], card.ALLOW)
        route.urls = [then]
        answer = await _post(state, receipt, approval=asked["ask_id"])
        if then == FRAME:
            assert answer["ok"] is True and len(route.given) == 1
        else:
            assert answer["code"] == bht.SCOPE_CHANGED_CODE and len(route.given) == 1


async def test_trust_on_the_card_covers_the_frame_s_site_and_not_the_page(
    route: _Frames, receipt: Path
) -> None:
    state = _granted()
    asked = await _post(state, receipt)
    label = card.trust_label("files.example")
    state.answer(asked["ask_id"], label)
    assert (await _post(state, receipt, approval=asked["ask_id"]))["ok"] is True
    args = {"ref": "e1", "path": str(receipt)}
    assert card.site_grant_host(state, _SESSION, "upload", args, None, FRAME) == "files.example"
    assert card.site_grant_host(state, _SESSION, "upload", args) == ""


async def test_a_frame_that_cannot_take_files_opens_no_card(route: _Frames, receipt: Path) -> None:
    route.urls = ["about:srcdoc"]
    state = _granted("app.example")
    answer = await _post(state, receipt)
    assert answer["code"] == "frame_refused" and state.opened == []


# --- a harness that asks before each step ------------------------------------------


async def test_an_outline_keeps_the_frame_s_site_and_no_more_of_its_address() -> None:
    frames = _one_frame(_Relay())
    assert await frames.outline("F", 5) == (1, FRAME, [])
    assert frames.registry.seen == {1: "files.example"}


@pytest.mark.parametrize(
    ("ref", "host"), [("f1e1", "files.example"), ("f2e1", ""), ("e1", "app.example")]
)
async def test_the_step_s_own_card_offers_trust_for_the_frame_s_site(
    monkeypatch: pytest.MonkeyPatch, route: _Frames, ref: str, host: str
) -> None:
    monkeypatch.setattr(bht, "_eligible", lambda *_a: True)
    session = hub_mod.get_live_hub()._session(bht.browser_session_key(_SESSION))
    registry = fr.FrameRegistry()
    registry.seen[1] = "files.example"
    monkeypatch.setattr(session, "stream", SimpleNamespace(frames=registry))
    params = {"op": "upload", "args": {"ref": ref, "path": "/r.txt"}}
    event = SimpleNamespace(raw_tool_params=params)
    at = bht.page_url_for(event, _SESSION, None, None)
    key = approval_command("", is_shell=False, raw_tool_params=params, browser_page_url=at)
    assert key == (bht.trust_key(host, "act") if host else "")


async def test_a_step_approved_for_the_frame_s_site_is_checked_against_the_frame(
    route: _Frames, receipt: Path
) -> None:
    args = {"ref": "f1e1", "path": str(receipt)}
    for host, code in (("files.example", None), ("app.example", bht.SCOPE_CHANGED_CODE)):
        note = bht.trust_key(host, "act")
        assert bht.note_host_approval(_SESSION, note, {"op": "upload", "args": args})
        state = _granted(_trust=True)
        answer, _status = await mod.run_browser_op(_SESSION, "upload", sent(args), state=state)
        assert answer.get("code") == code
    assert len(route.given) == 1


async def test_a_step_approved_for_one_site_never_sends_to_another_granted_one(
    route: _Frames, receipt: Path
) -> None:
    """The frame went from one granted site to another between the approval and the route."""
    args = {"ref": "f1e1", "path": str(receipt)}
    state = _granted("first.example", "files.example")
    note = bht.trust_key("first.example", "act")
    assert bht.note_host_approval(_SESSION, note, {"op": "upload", "args": args})
    assert (await _post(state, receipt))["code"] == bht.SCOPE_CHANGED_CODE
    assert route.given == [] and not bht._pending
    # Also one that goes on while the files are copied.
    note = bht.trust_key("files.example", "act")
    assert bht.note_host_approval(_SESSION, note, {"op": "upload", "args": args})
    route.urls = [FRAME, "https://first.example/"]
    assert (await _post(state, receipt))["code"] == bht.SCOPE_CHANGED_CODE
    assert route.given == []


@pytest.mark.parametrize("earlier", [1, 2])
@pytest.mark.parametrize("back", [False, True])
async def test_the_site_on_the_answered_card_is_the_one_that_counts(
    route: _Frames, receipt: Path, earlier: int, back: bool
) -> None:
    """Identical calls that never reached the route left approvals for another site, and the
    frame may be back on that site when the answer comes."""
    args = {"ref": "f1e1", "path": str(receipt)}
    state = _granted()
    note = bht.trust_key("first.example", "act")
    for _ in range(earlier):
        assert bht.note_host_approval(_SESSION, note, {"op": "upload", "args": args})
    asked = await _post(state, receipt)
    state.answer(asked["ask_id"], card.ALLOW)
    if back:
        route.urls = ["https://first.example/"]
    answer = await _post(state, receipt, approval=asked["ask_id"])
    if back:
        assert answer["code"] == bht.SCOPE_CHANGED_CODE and route.given == []
    else:
        assert answer["ok"] is True and len(route.given) == 1


async def test_a_refused_frame_leaves_no_approval_behind(route: _Frames, receipt: Path) -> None:
    args = {"ref": "f1e1", "path": str(receipt)}
    route.urls = ["about:srcdoc"]
    note = bht.trust_key("files.example", "act")
    for _ in range(bht._PER_SESSION_CAP + 1):
        assert bht.note_host_approval(_SESSION, note, {"op": "upload", "args": args})
        assert (await _post(_granted("files.example"), receipt))["code"] == "frame_refused"
    assert not bht._pending


async def test_trust_all_tools_sends_the_files_with_no_card(route: _Frames, receipt: Path) -> None:
    state = _granted(_trust=True)
    answer = await _post(state, receipt)
    assert answer["ok"] is True and state.opened == [] and len(route.given) == 1


# --- a real browser ----------------------------------------------------------------

FORM = """<label>Receipt <input type="file" id="f"></label><script>
f.onchange = async () => { document.title = f.files[0].name + ':' + await f.files[0].text();%s }
</script>"""


async def _shown(tab: _Tab, tmp_path: Path) -> dict[str, Any]:
    """The upload of a small file into the frame's one ``[file]`` field, by its ref."""
    out = await ops.run_op("snapshot", {}, tab.ctx)
    (line,) = [row for row in out["snapshot"].splitlines() if "[file]" in row]
    ref = line.split("[ref=")[1].split("]")[0] if "[ref=" in line else ""
    assert upload.split_frame_ref(ref) is not None, out["snapshot"]
    file = tmp_path / "receipt.txt"
    file.write_text("total 12.50", encoding="utf-8")
    ctx = dataclasses.replace(tab.ctx, upload_dir=tmp_path / "staged")
    return await run_upload(ctx, {"ref": ref, "path": str(file)})


async def _title(tab: _Tab) -> str:
    where = await tab.frames.where(tab.frames.frame_of(1))
    assert where is not None
    params = {"expression": "document.title", "contextId": where[1], "returnByValue": True}
    out = await tab.relay.send("Runtime.evaluate", params, where[0])
    return str(out["result"]["value"])


@real
@pytest.mark.parametrize("host", ["localhost", "port"])
async def test_a_real_frame_reads_the_file_it_was_given(
    tmp_path: Path, ports: tuple[int, int], host: str  # noqa: F811
) -> None:
    page = _framed(ports, (host,), FORM % "")
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", page), 1 if host == "localhost" else 0)
        assert (await _shown(tab, tmp_path))["ok"] is True

        async def read() -> bool:
            return await _title(tab) == "receipt.txt:total 12.50"

        await async_wait_until(read)


@real
async def test_a_real_frame_that_goes_on_after_the_file_was_given_still_has_it(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    go = " location.search = '?' + f.files[0].name;"
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", _framed(ports, ("localhost",), FORM % go)), 1)
        assert (await _shown(tab, tmp_path))["ok"] is True

        async def went() -> bool:
            return (await tab.frames.url_for_ref(1)).endswith("?receipt.txt")

        await async_wait_until(went)


@real
@pytest.mark.parametrize("to", ["localhost", "a.localhost"], ids=["same-site", "cross-site"])
async def test_a_real_frame_that_moves_after_its_address_was_judged_gets_nothing(
    tmp_path: Path, ports: tuple[int, int], to: str  # noqa: F811
) -> None:
    file = tmp_path / "receipt.txt"
    file.write_text("total 12.50", encoding="utf-8")
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", _framed(ports, ("localhost",), FORM % "")), 1)
        await ops.run_op("snapshot", {}, tab.ctx)
        there = _url(ports, to, FORM % "")

        async def moves(_url: str, _owner: str, _loader: str) -> None:
            await tab.js(f"document.querySelector('iframe').src = {there!r}")

            async def moved() -> bool:
                return await tab.frames.url_for_ref(1) == there

            await async_wait_until(moved)

        out = await upload._give_frame(tab.frames, (1, "e1"), [str(file)], moves)
        assert out == {"ok": False} and await _title(tab) == ""


@pytest.mark.parametrize("then", [(FRAME + "/private", "L"), (FRAME, "L2")])
async def test_a_frame_that_goes_on_while_it_is_judged_gets_no_file(
    tmp_path: Path, receipt: Path, then: tuple[str, str]
) -> None:
    now, asked = (FRAME, "L"), []

    class Moves(_Frames):
        async def document(self, _frame: str) -> tuple[str, str]:
            return now

    async def inward(*where: str) -> int:
        nonlocal now
        if _left(tmp_path) and where[3:]:  # the last look, once the files were copied
            asked.append(where[3])
            now = then
        return 0

    frames = Moves(FRAME)
    ctx = _ctx(tmp_path, frames, approved_host="files.example", landing_inward=inward)
    out = await run_upload(ctx, {"ref": "f1e1", "path": str(receipt)})
    assert out["ok"] is False and frames.given == [] and _left(tmp_path) == []
    assert asked[-1] == "L"


async def test_file_owner_must_still_be_the_judged_frame() -> None:
    relay = _Relay()

    async def judge(*_row: str) -> None:
        relay.owner = "other"

    assert await _give(relay, judge) == {"ok": False}
    assert not relay.given


@pytest.mark.parametrize("inner", [FRAME + "/nested", "about:srcdoc"])
async def test_framed_file_uses_the_nested_document_and_allows_query_changes(inner: str) -> None:
    class Nested(_Relay):
        async def send(
            self, method: str, params: dict[str, Any], sid: str, **kw: Any
        ) -> dict[str, Any]:
            out = await super().send(method, params, sid, **kw)
            if (
                method == "Runtime.callFunctionOn"
                and params.get("arguments")
                and not inner.startswith("about:")
            ):
                return {"result": {"value": inner}}
            if method == "Page.getFrameTree":
                out["frameTree"]["childFrames"] = [
                    {"frame": {"id": "K", "url": inner, "loaderId": "child"}}
                ]
            return out

    relay = Nested()
    relay.owner = "K"

    async def judge(url: str, owner: str, loader: str) -> None:
        nonlocal inner
        assert (url, owner, loader) == (FRAME if inner == "about:srcdoc" else inner, "K", "child")
        inner += "?step=2"
        relay.url += "?step=2"

    assert await _give(relay, judge) == {"ok": True}
    assert relay.sent[-1] == "DOM.setFileInputFiles"


@real
@pytest.mark.parametrize("srcdoc", [False, True])
async def test_nested_same_origin_field_receives_the_file(
    tmp_path: Path, ports: tuple[int, int], srcdoc: bool  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        form = FORM % " parent.document.title = document.title;"
        if srcdoc:
            page = _framed(ports, ("localhost",), f'<iframe srcdoc="{html.escape(form)}"></iframe>')
        else:
            page = _framed(ports, ("localhost", "localhost"), form)
        await tab.open(_url(ports, "top", page), 1)
        assert (await _shown(tab, tmp_path))["ok"]

        async def read() -> bool:
            return await _title(tab) == "receipt.txt:total 12.50"

        await async_wait_until(read)


@real
async def test_a_real_field_that_moves_to_another_document_gets_nothing(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    file = tmp_path / "receipt.txt"
    file.write_text("total 12.50", encoding="utf-8")
    async with _tab(tmp_path) as tab:
        page = _framed(ports, ("localhost",), FORM % "" + '<iframe srcdoc="<p>"></iframe>')
        await tab.open(_url(ports, "top", page), 1)
        await ops.run_op("snapshot", {}, tab.ctx)
        where = await tab.frames.where(tab.frames.frame_of(1))
        assert where is not None

        async def inside(expression: str) -> Any:
            params = {"expression": expression, "contextId": where[1], "returnByValue": True}
            out = await tab.relay.send("Runtime.evaluate", params, where[0])
            return out["result"].get("value")

        async def moves(*_row: str) -> None:
            await inside("frames[0].document.body.append(document.querySelector('input'))")

        out = await upload._give_frame(tab.frames, (1, "e1"), [str(file)], moves)
        assert out == {"ok": False}
        assert await inside("frames[0].document.querySelector('input').files.length") == 0


@pytest.mark.parametrize("address", [None, FRAME + "/else", FRAME + "?q"])
async def test_frame_checks_the_held_document_last(address: str | None) -> None:
    class Field(_Relay):
        async def send(
            self, method: str, params: dict[str, Any], sid: str, **kw: Any
        ) -> dict[str, Any]:
            out = await super().send(method, params, sid, **kw)
            if method == "Runtime.callFunctionOn" and params.get("arguments"):
                return {"result": {"value": address}}
            return out

    relay = Field()
    accepted = address == FRAME + "?q"
    assert (await _give(relay))["ok"] is accepted
    assert bool(relay.given) is accepted
    if accepted:
        assert relay.sent[-2:] == ["Runtime.callFunctionOn", "DOM.setFileInputFiles"]


async def test_held_address_readers_agree() -> None:
    assert fr._FIELD_ADDRESS == helper_worker._FIELD_ADDRESS


@real
@pytest.mark.parametrize(("via", "navigate"), [("input", False), ("drop", False), ("drop", True)])
async def test_app_page_receives_the_file_only_at_the_judged_path(
    tmp_path: Path, ports: tuple[int, int], via: str, navigate: bool  # noqa: F811
) -> None:
    body = (
        FORM % ""
        if via == "input"
        else (
            '<body style="height:100vh" ondragover="event.preventDefault()" '
            'ondrop="event.preventDefault(); document.title=String(event.dataTransfer.files.length)">Drop</body>'
        )
    )
    if navigate:
        body += "<script>document.ondragenter = () => history.pushState(null, '', '/next')</script>"
    url = _url(ports, "top", body)
    async with _tab(tmp_path) as tab:
        await tab.open(url, 0)
        ctx = dataclasses.replace(
            tab.ctx,
            sites=(url,),
            url_allowed=lambda address: address == url,
            upload_dir=tmp_path / "staged",
        )
        args: dict[str, Any] = {"via": via}
        if via == "input":
            out = await ops.run_op("snapshot", {}, ctx)
            (line,) = [row for row in out["snapshot"].splitlines() if "[file]" in row]
            args["ref"] = line.split("[ref=")[1].split("]")[0]
        else:
            args.update(x=30, y=30)
        file = tmp_path / "receipt.txt"
        file.write_text("total 12.50", encoding="utf-8")
        result = await run_upload(ctx, {**args, "path": str(file)})
        if navigate:
            assert result["ok"] is False and result["code"] == "frame_refused"
            assert await tab.js("location.pathname") == "/next"
            assert await tab.js("document.title") == ""
            return
        assert result["ok"]

        async def delivered() -> bool:
            title = await tab.js("document.title")
            return title == ("receipt.txt:total 12.50" if via == "input" else "1")

        await async_wait_until(delivered)
