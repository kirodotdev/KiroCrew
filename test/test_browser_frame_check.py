"""Whether keyboard input may land where focus is (``browser_harness/frame_check.py``).

The decision of each branch, on fakes: what the page's walker, the browser's own frame
inspector and the element counts answer. ``test_browser_frame_sites.py`` asks the same of
real frames, where a Chromium is named.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from kiro_crew.browser_harness import frame_check, ops

pytestmark = pytest.mark.asyncio

APP = "https://app.example/"
OTHER = "https://other.example/"
DOWN = RuntimeError("the browser did not answer")
FIELD = {"focused": True, "tag": "input", "url": APP}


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

    async def focused(self, url_allowed: Callable[[str], Awaitable[bool]]) -> Any:
        self.asked.append("focused")
        return self.field if await url_allowed(self.at) else None

    async def coverage(self, _count: int, url_allowed: Callable[[str], Awaitable[bool]]) -> Any:
        if isinstance(self.why, Exception):
            raise self.why
        return self.why if await url_allowed(self.at) else "a frame of another site"


def _ctx(
    frames: _Frames | None = None,
    *,
    app: bool = True,
    owners: Any = 0,
    seen: Any = 0,
    unreadable: Any = 0,
    active: Any = None,
) -> ops.OpContext:
    """A tab on the app's site; *app* binds the session to that site only."""
    answers = {"framesSeen": seen, "unreadableFrames": unreadable, "activeField": active}

    async def helper(name: str, **kw: Any) -> Any:
        if name == "current_tab":
            return {"url": APP}
        if name == "frame_owner_count":
            if isinstance(owners, Exception):
                raise owners
            return owners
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
    ],
)
async def test_a_field_in_a_frame_is_marked_by_what_the_page_around_it_knows(
    top: dict[str, Any], marks: dict[str, Any]
) -> None:
    field = {"focused": True, "tag": "input"}
    ctx = _ctx(_Frames("F2", field))
    assert await frame_check.focused_field(ctx, top) == {**field, **marks}
    assert field == {"focused": True, "tag": "input"}


@pytest.mark.parametrize(
    "frames",
    [
        None,
        _Frames("F2", None),
        _Frames("F2", {"focused": True, "tag": "input"}, at=OTHER),
        # The frame's own answer names a document at an address the app may not use.
        _Frames("F2", {"focused": True, "tag": "input", "url": OTHER}),
    ],
    ids=["no inspector", "unreadable", "another site", "another document"],
)
async def test_focus_in_a_frame_that_may_not_be_used_is_unreadable(frames: _Frames | None) -> None:
    top = {"tag": "iframe", "frame": True, "focused": False, "hasFocus": True}
    assert await frame_check.focused_field(_ctx(frames), top) == {
        **top,
        "focused": True,
        "unreadable": True,
    }


async def test_a_frame_of_the_pages_own_site_is_judged_by_its_own_address() -> None:
    top = {**FIELD, "url": OTHER}
    assert await frame_check.focused_field(_ctx(), top) == {**top, "unreadable": True}
    assert await frame_check.focused_field(_ctx(app=False), top) is top


@pytest.mark.parametrize(
    ("app", "found", "allowed"),
    [
        (True, {"url": APP}, True),
        (True, {"url": OTHER}, False),
        (True, {}, True),
        (True, {"url": ""}, True),
        (False, {"url": OTHER}, True),
    ],
)
async def test_only_an_apps_session_judges_the_document_by_its_address(
    app: bool, found: dict[str, Any], allowed: bool
) -> None:
    assert await frame_check._document_allowed(_ctx(app=app), found) is allowed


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
    out = await frame_check.refuse_named_key(_ctx(active={**FIELD, "url": url}), key)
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
