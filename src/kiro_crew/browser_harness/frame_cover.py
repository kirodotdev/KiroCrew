"""Frames that nobody can look inside, left blank for one ``screenshot``.

``frame_check`` counts the frames whose fields no guard can check for a password. Such a
frame does not refuse the picture: it is blank in it. The frame's own element gets an opacity
of 0 and a clip that leaves nothing of it, both with ``!important``, for the capture, so nothing of
it is painted anywhere, wherever it stands and whatever the page draws of it (a reflection, a
filter). The clip is for a frame of another site under an element with an SVG filter or a
reflection: the browser draws it past that effect, and past its own opacity too. The page runs on,
and hears of nothing but that style: a frame that has the focus keeps it, and what is typed into it
arrives.

A declaration on the element itself wins over every style sheet of the page. What could still
show a frame is a change of that one attribute, a frame that comes meanwhile, or a component made
around the frame, which the frame has left again by the time anybody looks. An observer in the
walker's isolated world hears of the first two before the browser draws them, and of the frame
that is taken out of its place, which is the only way to leave a component. If there was one,
or a frame that was read shows another document, the picture is taken once more, and then
refused. What no script can watch, a frame that comes and goes in a closed shadow root or in one
made in that moment, is judged as all else on a page is: before the capture and after it.

The page is judged while the frames are still blank, since it can answer that style with a field
it shows only for that time. Then they get their own style back, or by themselves
(:data:`LIMIT_MS`).

Where it is not certain that the style wins, the picture is refused as it is for a page that
cannot be checked: a frame the walk does not reach, one of a frameset, one handed to a component
(the component's style sheet wins), one under a closed shadow root, one that the page itself is
fading in or out, and a page in a view transition, which paints a picture of the page from before.
So is one in an editor: what it saves meanwhile would have our style in it for good.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.browser_harness import frames as _frames
from kiro_crew.browser_harness import ops as _ops

#: How long the frames stay blank when nobody shows them again: the gateway went away.
LIMIT_MS = 10_000
#: Where the walker's world keeps the cover. Not under a string: an element of the page with
#: that id or name would answer for it.
COVER = 'window[Symbol.for("kcCover")]'
#: Run in the walker's isolated world. Answers how many frames it hid, or -1 where that is not
#: certain. Any other page than the one at *ADDRESS* is left as it is.
_COVER_JS = ("""(() => {
  if (location.href !== ADDRESS) return -1;
  COVER?.show();
  const FRAMES = "iframe,frame,object,embed", NAMES = ["opacity", "clip-path"];
  const inner = el => { try { return el.contentDocument; } catch (e) { return null; } };
  // Read as every element's own class does: a form hides a member behind a control of that name.
  const E = Element.prototype;
  const walk = () => {
    const roots = [], unread = [], frames = new Map();
    const into = (root, depth) => {
      roots.push(root);
      for (const el of root.querySelectorAll("*")) {
        const frame = E.matches.call(el, FRAMES), doc = frame ? inner(el) : null;
        if (frame) frames.set(el, doc);
        if (frame && (!doc || !["iframe", "frame"].includes(el.localName))) unread.push(el);
        for (const next of [Reflect.get(E, "shadowRoot", el), doc]) if (next) {
          if (depth >= 8) return unread.push(null);
          into(next, depth + 1);
        }
      }
    };
    into(document, 0);
    return { roots, unread, frames };
  };
  const replayed = root => {
    try { return !!root.querySelector(":active-view-transition"); }
    catch (e) { return !!document.startViewTransition; }
  };
  const edited = el => Reflect.get(Document.prototype, "designMode", el.ownerDocument) === "on"
    || E.closest.call(el, ["", "true", "plaintext-only"].map(v => `[contenteditable="${v}" i]`));
  const fades = el => el.getAnimations().filter(run => NAMES.includes(run.transitionProperty));
  const { roots, unread, frames } = walk();
  if (roots.some(replayed) || unread.some(el => !el || el.localName === "frame"
    || fades(el).length || edited(el))) return -1;
  // At once: a transition of the page's own would keep the frame as it was for a while.
  const set = (el, rows) => {
    for (const row of rows) el.style.setProperty(...row);
    for (const run of fades(el)) run.cancel();
  };
  const was = new Map(unread.map(el => [el, [el.getAttribute("style"), NAMES.map(name =>
    [name, el.style.getPropertyValue(name), el.style.getPropertyPriority(name)])]]));
  // All below 0, which is 0 to the browser, and more than all of the box. Each its own, and none
  // that a page would write: it tells whose copy a copy is.
  const mine = new Map(unread.map((el, i) => [el, [["opacity", String(-7001 - i), "important"],
    ["clip-path", `inset(${7001 + i}%)`, "important"]]]));
  for (const el of unread) set(el, mine.get(el));
  const ours = new Map(unread.map(el => [el, el.getAttribute("style")]));
  // Without it the frame could be at 0 now and not in a moment: an animation of the page's own.
  const kept = (el, [name, value]) => el.style.getPropertyValue(name) === value
    && !!el.style.getPropertyPriority(name);
  const gone = ({ opacity, clipPath }, el) => opacity === "0" && clipPath === mine.get(el)[1][1];
  // A frame that comes is empty at first, and one that loads gets a document of its own. One that
  // could be read and is gone may have shown another page before it went.
  const blank = () => {
    const now = walk();
    return [...now.frames].every(([el, doc]) => frames.has(el) && frames.get(el) === doc)
      && [...frames].every(([el, doc]) => !doc || now.frames.has(el))
      && now.unread.every(el => el && mine.get(el)?.every(row => kept(el, row))
        && gone(el.ownerDocument.defaultView.getComputedStyle(el), el));
  };
  // Each frame that is hidden, and all that is around it. None of it may leave its place: a
  // component the page made there has shown the frame, and nothing of that is left to see.
  const around = new Set();
  const up = el => Reflect.get(Node.prototype, "parentNode", el) || el.host
    || el.defaultView?.frameElement;
  for (let el of unread) for (; el; el = up(el)) around.add(el);
  let sure = blank();
  const watch = new MutationObserver(records => {
    sure &&= blank() && !records.some(one => [...one.removedNodes].some(el => around.has(el)));
  });
  for (const root of roots) watch.observe(root, { childList: true, subtree: true });
  for (const el of unread) watch.observe(el, { attributes: true, attributeFilter: ["style"] });
  const show = () => {
    clearTimeout(limit);
    watch.disconnect();
    COVER = null;
    // A frame that came can be a copy of one, with our style in it.
    for (const el of [...unread, ...(sure ? [] : walk().frames.keys())]) {
      const ownerOf = one => mine.get(one).some(row => kept(el, row));
      const of = unread.find(ownerOf);
      if (!of) continue;  // the page gave it a style of its own meanwhile
      const [style, rows] = was.get(of);
      const untouched = el.getAttribute("style") === ours.get(of);
      set(el, rows.filter((_, i) => kept(el, mine.get(of)[i])));
      if (untouched && style === null) el.removeAttribute("style");
      else if (untouched && el.getAttribute("style") !== style) el.setAttribute("style", style);
    }
  };
  const limit = setTimeout(show, LIMIT);
  COVER = { blank: () => sure && blank(), show };
  return sure ? unread.length : -1;
})()""").replace("COVER", COVER).replace("LIMIT)", f"{LIMIT_MS})")


async def can_cover(ctx: _ops.OpContext, at: str = "") -> bool:
    """Whether every frame the browser counts can be hidden for certain: the walk reaches it,
    and a style set on it wins (``frame_owner_count`` with ``coverable``). Not where the live
    view sees a filled secret field in one: that refuses the picture, blank or not. With *at*,
    no other page than the one at that address is read."""
    seen, frames = await _ops._isolated_count(ctx, "framesSeen", at), ctx.frames()
    if seen is None:
        return False
    try:
        owners = await ctx.helper("frame_owner_count", coverable=True)
        if frames is not None and await _frames_hold(
            frames, lambda url, frame: _ops._frame_url_allowed(ctx, url, frame)
        ):
            return False
    except Exception:  # noqa: BLE001 - no tree, or not for certain
        return False
    return bool(seen == owners)


async def _frames_hold(
    frames: _frames.FrameOps, allowed: Callable[[str, str], Awaitable[bool]]
) -> bool:
    """Whether a frame the live view reads holds a filled secret field, or cannot be asked. The
    same frames as in ``FrameOps.count``, but one at an address that is not *allowed* is left out
    unread: it is blank like all of them."""
    known = [(frame, sid) for frame, sid, _parent in frames.registry.all_sessions()]
    known += [(frame, "") for frame in frames.registry.local]
    asks = f"{frames.walker}.askedValues() + {frames.walker}.secretValues()"
    for frame, sid in known:
        url = await frames._url_in(frames.top, frame)
        if not await allowed(url, frame):
            continue
        where = (sid, await frames._isolated(sid)) if sid else await frames.where(frame)
        if where is None and frame not in frames.registry.local:
            continue  # it left the page
        # It may have moved on since: the address is looked at in the same evaluation.
        here = f'location.href.split("#")[0] === {json.dumps(url)}'
        if not where or where[1] is None:
            return True
        if await frames._eval(where, f"{here} ? {asks} : null") != 0:
            return True
    return False


async def take(
    ctx: _ops.OpContext, capture: Callable[[], Awaitable[None]], notes: list[str]
) -> tuple[bool, dict[str, Any] | None]:
    """Run *capture* with the frames nobody can look inside blank, judge the page as it is then,
    and add to *notes* what the picture lacks. Answers whether all of that is certain, and the
    refusal where the page itself is the reason. Without the first the picture is not kept."""
    url = await _address(ctx)
    if not await _ops.landing_passes(ctx, url):
        return False, None
    try:
        # The address last: what stands in it is not looked at again.
        count = await _asked(ctx, _COVER_JS.replace("ADDRESS", json.dumps(url)))
        if not isinstance(count, int) or count < 1:
            return False, None  # not for certain, or the page took them away itself
        if count != await _ops._isolated_count(ctx, "unreadableFrames", url):
            return False, None
        await capture()
        # Another page may be there by now, and nothing of it is read.
        if await _address(ctx) != url:
            return False, None
        blocked = await _ops._screenshot_blocked(ctx, after=True, covered=True, at=url)
        if blocked is not None:
            # Kept where it is of this page, or of one that was refused and is gone by now. Else
            # another page came while this one was looked at, and is judged on its own.
            here = await _asked(ctx, "location.href")
            return False, blocked if here in (url, "about:blank") else None
        # The cover last: it was there for all that was judged.
        if not await can_cover(ctx, url) or await _asked(ctx, f"{COVER}?.blank()") is not True:
            return False, None
    finally:
        await _asked(ctx, f"{COVER}?.show()")
    notes.append(note(count))
    return True, None


async def _address(ctx: _ops.OpContext) -> str:
    tab = await ctx.helper("current_tab")
    return str(tab.get("url") or "") if isinstance(tab, dict) else ""


async def _asked(ctx: _ops.OpContext, expression: str) -> Any:
    try:
        return await ctx.helper("js_isolated", expression=expression)
    except Exception:  # noqa: BLE001 - it cannot be told
        return None


def note(count: int) -> str:
    """What the result says of the *count* frames that are blank in the picture."""
    many = "1 frame is" if count == 1 else f"{count} frames are"
    return (
        f"{many} left blank in the picture: its page could not be checked for secret fields. "
        "Use snapshot for what is around, or ask the user to look at it"
    )
