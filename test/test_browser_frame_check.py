"""Whether input may land where it would (``browser_harness/frame_check.py``).

The decision of each branch, on fakes: what the page's walker, the browser's own frame
inspector and the element counts answer. ``test_browser_frame_sites.py`` and
``test_browser_frame_landing.py`` ask the same of real frames, where a Chromium is named.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.browser_harness import frame_check, ops
from kiro_crew.browser_harness.frames import FrameOps, FrameRegistry

pytestmark = pytest.mark.asyncio

APP = "https://app.example/"
OTHER = "https://other.example/"
DOWN = RuntimeError("the browser did not answer")
FIELD = {"focused": True, "tag": "input", "ref": "e7"}


@pytest.mark.parametrize(("where", "count"), [(None, None), (("TOP", 1), 0), (("CHILD", 1), 1)])
async def test_the_frame_with_focus_is_asked_for_its_closed_roots_or_it_is_not_known(
    monkeypatch: pytest.MonkeyPatch, where: Any, count: int | None
) -> None:
    box = {"nodeName": "INPUT", "attributes": ["type", "password"]}
    root = {"nodeName": "#document-fragment", "shadowRootType": "closed", "children": [box]}
    document = {"root": {"nodeName": "DIV", "shadowRoots": [root]}}

    async def send(method: str, params: Any, sid: str) -> Any:
        return document

    async def looked_up(frame: str) -> Any:
        return where

    async def none(ctx: Any) -> int:
        return 0

    frames = FrameOps(SimpleNamespace(send=send), "TOP", FrameRegistry(), "walker")
    monkeypatch.setattr(frames, "where", looked_up)
    monkeypatch.setattr(ops, "_closed_secrets", none)
    ctx = SimpleNamespace(frames=lambda: frames)
    assert await frame_check.closed_secrets(ctx, {"focused": True, "at": "F"}) == count
    assert await frame_check.closed_secrets(ctx, {"focused": True}) == 0


class _Frames:
    """The inspector: *holder* is the frame with focus, *field* what a page in it says."""

    def __init__(self, holder: Any = "", field: Any = None, at: str = APP, why: Any = "") -> None:
        self.holder, self.field, self.at, self.why = holder, field, at, why
        self.asked: list[str] = []

    async def focus_frame(self) -> str:
        self.asked.append("focus_frame")
        if isinstance(self.holder, Exception):
            raise self.holder
        return str(self.holder)

    async def focused(self, url_allowed: Callable[[str, str], Awaitable[bool]]) -> Any:
        self.asked.append("focused")
        return self.field if await url_allowed(self.at, "F1") else None

    def frame_of(self, tag: int) -> str:
        return "F1" if tag == 1 else ""

    async def held(self, frame_id: str) -> bool:
        self.asked.append(f"held {frame_id}")
        return True

    async def coverage(
        self, _count: int, url_allowed: Callable[[str, str], Awaitable[bool]]
    ) -> Any:
        if isinstance(self.why, Exception):
            raise self.why
        return self.why if await url_allowed(self.at, "F1") else "a frame of another site"


def _ctx(
    frames: _Frames | None = None,
    *,
    app: bool = True,
    owners: Any = 0,
    seen: Any = 0,
    unreadable: Any = 0,
    active: Any = None,
    landing: Callable[[dict[str, Any]], Any] | None = None,
) -> ops.OpContext:
    """A tab on the app's site; *app* binds the session to that site only. *landing* is what
    the browser says of where input lands."""
    answers = {"framesSeen": seen, "unreadableFrames": unreadable, "activeField": active}

    async def helper(name: str, **kw: Any) -> Any:
        if name == "current_tab":
            return {"url": APP}
        if name == "frame_owner_count":
            if isinstance(owners, Exception):
                raise owners
            return owners
        if name == "landing_url":
            urls = landing(kw) if landing else [APP]
            return [[url, "F", "L"] for url in urls] if urls is not None else None
        assert name == "js_isolated", name
        method = kw["expression"].removeprefix(ops.WALKER_SOURCE).strip(".()")
        return answers[method]

    return ops.OpContext(
        helper=helper,
        frames=lambda: frames,
        url_allowed=lambda url: url.startswith(APP),
        sites=(f"{APP}*",) if app else (),
    )


@pytest.mark.parametrize(
    ("top", "framed"),
    [
        ({"tag": "object"}, True),
        ({"tag": "object", "pageless": True}, False),
        ({"tag": "embed"}, True),
    ],
)
async def test_with_no_inspector_an_object_holds_a_page_unless_it_says_it_shows_none(
    top: dict[str, Any], framed: bool
) -> None:
    # Equal counts: the element alone decides.
    assert await frame_check._focus_is_framed(_ctx(owners=1, seen=1), None, top) is framed


@pytest.mark.parametrize("tag", ["object", "embed", "div", "x-pay", ""])
@pytest.mark.parametrize(("holder", "framed"), [("F2", True), ("", False), (DOWN, True)])
async def test_the_inspector_says_whether_a_frame_holds_focus_and_no_answer_is_yes(
    tag: str, holder: Any, framed: bool
) -> None:
    frames = _Frames(holder)
    # What the object says of itself does not count where the browser can be asked.
    top = {"tag": tag, "pageless": True}
    assert await frame_check._focus_is_framed(_ctx(frames), frames, top) is framed
    assert frames.asked == ["focus_frame"]


@pytest.mark.parametrize("tag", ["input", "textarea", "button", "a"])
async def test_an_element_that_can_hide_no_frame_holds_focus_itself(tag: str) -> None:
    frames = _Frames("F2")
    assert await frame_check._focus_is_framed(_ctx(frames), frames, {"tag": tag}) is False
    assert frames.asked == []
    # Nor are the counts taken, which would say yes here.
    assert await frame_check._focus_is_framed(_ctx(owners=2, seen=1), None, {"tag": tag}) is False


@pytest.mark.parametrize("tag", ["div", "x-pay", ""])
@pytest.mark.parametrize(
    ("owners", "seen", "framed"),
    [(1, 1, False), (0, 0, False), (2, 1, True), (DOWN, 0, True), (1, None, True)],
)
async def test_with_no_inspector_a_frame_the_walk_missed_may_hold_focus(
    tag: str, owners: Any, seen: Any, framed: bool
) -> None:
    ctx = _ctx(owners=owners, seen=seen)
    assert await frame_check._focus_is_framed(ctx, None, {"tag": tag}) is framed


async def test_focus_in_the_page_itself_is_answered_as_the_page_told_it() -> None:
    frames = _Frames("F2", {"focused": True})
    assert await frame_check.focused_field(_ctx(frames), FIELD) is FIELD
    assert frames.asked == []


@pytest.mark.parametrize(
    ("top", "marks"),
    [
        # The page told of the frame, and of no secret field around it.
        ({"tag": "iframe", "frame": True}, {}),
        # A frame inside a secret field: the page says so, the frame cannot.
        ({"tag": "iframe", "frame": True, "secretish": True}, {"secretish": True, "secret": True}),
        ({"tag": "object", "secretish": True}, {"secretish": True, "secret": True}),
        # The page sees the object, so an ordinary field in it stays ordinary.
        ({"tag": "object"}, {}),
        ({"tag": "embed"}, {}),
        # A closed root: what surrounds the frame is unknown.
        ({"tag": "div"}, {"secretish": True}),
        ({"tag": ""}, {"secretish": True}),
        # Focus is in a frame of the page's own site that a secret field holds.
        ({"tag": "", "secret": True}, {"secretish": True, "secret": True}),
    ],
)
async def test_a_field_in_a_frame_is_marked_by_what_the_page_around_it_knows(
    top: dict[str, Any], marks: dict[str, Any]
) -> None:
    field = {"focused": True, "tag": "input", "ref": "e2", "at": "F2"}
    ctx = _ctx(_Frames("F2", field))
    assert await frame_check.focused_field(ctx, top) == {**field, **marks}
    assert field == {"focused": True, "tag": "input", "ref": "e2", "at": "F2"}


@pytest.mark.parametrize(
    "frames",
    [
        None,
        _Frames("F2", None),
        _Frames("F2", {"focused": True, "tag": "input"}, at=OTHER),
    ],
    ids=["no inspector", "unreadable", "another site"],
)
async def test_focus_in_a_frame_that_may_not_be_used_is_unreadable(frames: _Frames | None) -> None:
    top = {"tag": "iframe", "frame": True, "focused": False, "hasFocus": True, "ref": "e3"}
    assert await frame_check.focused_field(_ctx(frames), top) == {
        **top,
        "focused": True,
        "unreadable": True,
    }


@pytest.mark.parametrize(
    ("frames", "top", "asks"),
    [
        (None, FIELD, {"ref": "e7"}),
        # A field in a frame of another site: by the ref and the frame that name it.
        (
            _Frames("F2", {"focused": True, "tag": "input", "ref": "e2", "at": "F2"}),
            {"tag": "iframe", "frame": True, "focused": True, "ref": "e3"},
            {"ref": "e2", "frame": "F2"},
        ),
    ],
)
@pytest.mark.parametrize(
    ("around", "read"), [([APP, APP], True), ([OTHER, APP], False), ([APP, OTHER], False)]
)
async def test_a_field_takes_text_only_where_every_page_around_it_may_be_used(
    frames: _Frames | None, top: dict[str, Any], asks: dict[str, Any], around: list[str], read: bool
) -> None:
    """Text that comes in moves them all, to show the caret."""
    asked: list[dict[str, Any]] = []
    ctx = _ctx(frames, landing=lambda kw: asked.append(kw) or around)
    found = await frame_check.focused_field(ctx, top)
    assert (not found.get("unreadable"), asked) == (read, [asks])
    free = _ctx(frames, app=False, landing=lambda _kw: pytest.fail("nobody is to be asked"))
    assert not (await frame_check.focused_field(free, top)).get("unreadable")


async def test_a_field_that_no_ref_names_takes_nothing_in_an_apps_session() -> None:
    top = {"focused": True, "tag": "input"}
    assert (await frame_check.focused_field(_ctx(), top))["unreadable"] is True


@pytest.mark.parametrize(
    ("key", "url", "refused"),
    [
        ("Enter", OTHER, True),
        ("PageDown", OTHER, True),
        ("Enter", APP, False),
        # These leave the field.
        ("Tab", OTHER, False),
        ("Escape", OTHER, False),
    ],
)
async def test_a_named_key_is_refused_only_where_its_page_may_not_take_it(
    key: str, url: str, refused: bool
) -> None:
    ctx = _ctx(active=FIELD, landing=lambda _kw: [url])
    out = await frame_check.refuse_named_key(ctx, key)
    assert (out or {}).get("code") == ("focus_in_frame" if refused else None)


async def test_a_named_key_is_not_judged_in_a_session_with_no_sites_of_its_own() -> None:
    """Not even where focus is in a frame that nothing can look inside."""
    frame = {"tag": "iframe", "frame": True, "focused": True}
    assert await frame_check.refuse_named_key(_ctx(app=False, active=frame), "Enter") is None
    out = await frame_check.refuse_named_key(_ctx(active=frame), "Enter")
    assert out is not None and out["code"] == "focus_in_frame"


@pytest.mark.parametrize(
    ("counts", "frames", "unchecked", "why"),
    [
        ({"owners": 2, "seen": 2}, None, 0, ""),
        ({"owners": DOWN}, None, None, "the frame tree could not be read"),
        ({"owners": True}, None, None, "the frame tree could not be read"),
        ({"owners": -1}, None, None, "the frame tree could not be read"),
        ({"owners": 1, "seen": None}, None, None, "the page's frames could not be counted"),
        (
            {"owners": 1, "seen": 2},
            None,
            None,
            "the page changed while its frames were counted",
        ),
        (
            {"owners": 2, "seen": 1, "unreadable": 1},
            None,
            2,
            "no live view holds the tab, so nothing can look inside its frames",
        ),
        ({"owners": 1}, _Frames(), 0, ""),
        ({"owners": 1}, _Frames(at=OTHER), 1, "a frame of another site"),
        ({"owners": 1}, _Frames(why=DOWN), 1, "the frames could not be checked"),
        ({"owners": 1}, _Frames(why=None), 1, "the frames could not be checked"),
    ],
)
async def test_frames_count_as_checked_only_on_proof(
    counts: dict[str, Any], frames: _Frames | None, unchecked: int | None, why: str
) -> None:
    assert await frame_check.frame_check(_ctx(frames, **counts)) == (unchecked, why)


@pytest.mark.parametrize(
    ("urls", "code"),
    [
        ([APP], None),
        ([APP, APP, OTHER], "site_not_allowed"),
        ([""], "site_not_allowed"),
        (["about:blank"], None),
        (None, "ref_stale"),
    ],
)
async def test_input_lands_only_where_every_page_it_reaches_may_be_used(
    urls: Any, code: str | None
) -> None:
    asked: list[dict[str, Any]] = []

    def landing(kw: dict[str, Any]) -> Any:
        asked.append(kw)
        return urls

    aimed = await frame_check.aim(_ctx(landing=landing), (3.9, 4.2), (5, 6))
    by_ref = await frame_check.refuse_refs(_ctx(landing=landing), "e1")
    if code is None:
        # The whole pixels that were judged are the ones to send.
        assert (aimed, by_ref) == ([(3, 4), (5, 6)], None)
    else:
        assert by_ref is not None and aimed["code"] == by_ref["code"] == code
    assert asked == [{"points": [(3, 4), (5, 6)]}, {"ref": "e1"}]


async def test_a_session_with_no_sites_of_its_own_asks_nothing_and_changes_no_point() -> None:
    ctx = _ctx(app=False)  # it has no answer to where input lands: asking would fail
    assert await frame_check.aim(ctx, (3.9, 4.2)) == ((3.9, 4.2),)
    assert await frame_check.refuse_refs(ctx, "e1") is None


@pytest.mark.parametrize(
    ("ref", "frames", "asks"),
    [
        ("f1e3", _Frames(), {"ref": "e3", "frame": "F1"}),
        # The op itself says that these are stale, or no refs.
        ("f2e3", _Frames(), None),
        ("f1e3", None, None),
        ("nonsense", _Frames(), None),
        (None, _Frames(), None),
    ],
)
async def test_a_ref_is_looked_up_in_the_frame_that_gave_it(
    ref: Any, frames: _Frames | None, asks: dict[str, Any] | None
) -> None:
    asked: list[dict[str, Any]] = []

    def landing(kw: dict[str, Any]) -> Any:
        asked.append(kw)
        return [OTHER]

    out = await frame_check.refuse_refs(_ctx(frames, landing=landing), ref)
    assert (out is not None, asked) == (asks is not None, [asks] if asks else [])


@pytest.mark.parametrize(("address", "refused"), [(APP, False), (OTHER, True), ("", True)])
async def test_a_file_picker_is_judged_by_the_page_its_input_is_in(
    address: str, refused: bool
) -> None:
    out = await frame_check.chooser_address_refusal(_ctx(), address, "F", "L")
    assert (out or {}).get("code") == ("site_not_allowed" if refused else None)


async def test_only_a_ref_of_a_frame_can_be_held_by_a_field_around_it() -> None:
    frames = _Frames()
    assert await frame_check.ref_held(_ctx(frames), "f1e3") is True
    assert await frame_check.ref_held(_ctx(frames), "e3") is False
    assert await frame_check.ref_held(_ctx(None), "f1e3") is True
    assert await frame_check.ref_held(_ctx(None), "e3") is False
    assert frames.asked == ["held F1"]


async def test_input_checks_each_distinct_frame_and_loader_at_one_address() -> None:
    from unittest.mock import AsyncMock

    ctx = _ctx()
    ctx.landing_inward = AsyncMock(
        side_effect=lambda _url, _tab, frame, loader: (frame, loader) != ("G", "L2")
    )
    allowed = [APP, "G", "L2"]
    assert await frame_check._all_allowed(ctx, [allowed, allowed])
    ctx.landing_inward.assert_awaited_once_with(APP, "", "G", "L2")
    assert not await frame_check._all_allowed(ctx, [allowed, [APP, "F", "L1"]])
    assert not await frame_check._all_allowed(ctx, [[APP, "G", "L1"]])
