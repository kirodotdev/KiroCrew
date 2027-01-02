"""Cross-origin iframes of the agent's tab, read through the gateway's own CDP session.

Chrome runs a cross-origin iframe (a sign-in form from ``idmsa.apple.com`` inside
``secure9.store.apple.com``) as an out-of-process iframe (OOPIF): the page's own
script cannot reach into it, so the snapshot walker in the top document stops at
its ``<iframe>`` (a ``slot`` node). The live stream's relay-owned session turns on
``Target.setAutoAttach`` (flat), and every OOPIF directly under the tab gets a child
session (:class:`FrameRegistry`, fed by the stream's event callback; the relay keeps
the child sessions private, ``relay.CdpRelay._track_child``). Through it the gateway:

* walks each slot's frame with the same walker (:class:`FrameOps`), and names its
  refs ``f<tag>e<n>``: ``tag`` is a short number for the frame id, stable for the
  stream's life, and ``e<n>`` the frame's own walker ref;
* resolves those refs to page pixels by adding the frame owner's content box
  (``DOM.getFrameOwner`` + ``DOM.getBoxModel``, measured by the browser, not by the
  page); a scaled or transformed frame cannot be placed and is refused;
* reads the frame's focused field, and counts its password and quick-ask fields,
  so the agent's ``type``/``press_key``/``screenshot`` guards hold inside it too.

Same-origin iframes need none of this: the walker walks into them in place.
A cross-origin iframe of the SAME SITE (``idmsa.apple.com`` in ``store.apple.com``,
``secure.soundcloud.com`` in ``soundcloud.com``) is no OOPIF: Chrome keeps it in the
tab's own process, so no child session ever attaches. Such a frame, directly under
the top frame, is read through the stream's own session instead, in a fixed
isolated world of that frame (:data:`WALKER_WORLD`; Chrome hands back the same
world for the same name until the frame's document changes, so its refs live as
long as that document). Only frames directly under the tab are read into the
outline; one nested deeper stays a ``slot`` the outline marks as not read. An OOPIF
nested inside another OOPIF still attaches (the stream turns on auto-attach in each
child session), so the secret-field counts and the screenshot's frame coverage
check (:meth:`FrameOps.coverage`) reach it.
"""

from __future__ import annotations

import asyncio
import enum
import functools
import json
import logging
import math
import re
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

#: A ref into a cross-origin frame: ``f<tag>e<n>``.
FRAME_REF_RE = re.compile(r"^f([1-9][0-9]{0,3})(e[1-9][0-9]{0,6})$")
#: Most cross-origin frames one snapshot reads (the walker hands out as many slots).
FRAME_READ_CAP = 8
#: The most frame tags one stream hands out: the largest ``<tag>`` FRAME_REF_RE
#: accepts. A frame attached after that is still tracked for the secret-field
#: guards, but gets no tag, so it is never read into an outline.
FRAME_TAG_MAX = 9999
#: The isolated world a cross-origin frame's walker runs in (a same-process frame in
#: the stream's session, an out-of-process one in its own child session).
WALKER_WORLD = "kirocrew_frame_walker"
#: The isolated world the TOP document's walker runs in, shared by name with the
#: helper worker (``helper_worker._GUARD_WORLD``, kept equal by a test): Chrome hands
#: every session the same world for the same name, so the refs the helper's walker
#: makes are the ones the stream's session reads (frame slots, quick-ask targets).
TOP_WALKER_WORLD = "kirocrew_guard_walker"
#: How far the owner's box may differ from the frame's own viewport, in CSS
#: pixels, before the frame counts as scaled (its points would land elsewhere).
SCALE_TOLERANCE_PX = 1.5
#: Most cross-origin frames, at every depth, one screenshot's coverage check walks.
#: Each costs a few calls in its own session (a world, two counts, a pierced DOM),
#: so a page holding more is refused rather than walked.
FRAME_COVERAGE_CAP = 32


#: The address of the page a held field is in, if that is still the document of *root*: a
#: srcdoc or blank document answers for the page around it. The worker has the same text.
_FIELD_ADDRESS = """function (root) {
    const doc = Object.getOwnPropertyDescriptor(Node.prototype, 'ownerDocument').get.call(this);
    let view = doc.defaultView;
    if (!view || doc.documentElement !== root) return null;
    while (view.location.protocol === 'about:' && view !== view.parent) view = view.parent;
    return view.location.href;
}"""


def split_frame_ref(ref: Any) -> tuple[int, str] | None:
    """``"f2e14"`` -> ``(2, "e14")``; anything else -> ``None``."""
    if not isinstance(ref, str):
        return None
    m = FRAME_REF_RE.match(ref)
    return (int(m.group(1)), m.group(2)) if m else None


class FrameRegistry:
    """The OOPIF child sessions under one stream's session.

    Fed from the stream's event callback (:meth:`handle`). Frames directly under
    the tab (``_session``) are the ones the outline reads and refs name. Frames
    nested deeper (``_nested``, attached once their parent frame's session turns
    on auto-attach) are tracked only for the secret-field guards: they get no tag
    and no ref, since their owner box sits in another frame's coordinates.

    A frame's ``tag`` is handed out once per frame id and never reused, so a ref
    minted before the frame went away cannot come to name another frame.
    """

    def __init__(self) -> None:
        self.parent = ""
        self._session: dict[str, str] = {}
        #: ``frame id -> (session id, parent session id)`` of OOPIFs nested inside
        #: another OOPIF, at any depth.
        self._nested: dict[str, tuple[str, str]] = {}
        #: Same-process cross-origin frames directly under the tab, read through
        #: the stream's own session (:meth:`FrameOps.adopt`, :meth:`FrameOps.coverage`).
        self.local: set[str] = set()
        self._tags: dict[str, int] = {}
        self._by_tag: dict[int, str] = {}
        #: ``frame tag -> host`` (``browser_host_trust.page_host``) as the last outline read
        #: it, for a site grant's key, which is made where nothing can wait for the browser.
        self.seen: dict[int, str] = {}

    def _known_child(self, sid: Any) -> bool:
        if not isinstance(sid, str) or not sid:
            return False
        return sid in self._session.values() or any(s == sid for s, _ in self._nested.values())

    def handle(self, msg: dict[str, Any]) -> str:
        """Track an attach or detach; the new child's session id, else ``""``.

        The caller turns on auto-attach in a returned session, so the frames
        nested inside that frame attach too.
        """
        method = msg.get("method")
        source = msg.get("sessionId")
        if not self.parent:
            return ""
        direct = source == self.parent
        if not direct and not self._known_child(source):
            return ""
        params = msg.get("params") or {}
        if method == "Target.attachedToTarget":
            info = params.get("targetInfo") or {}
            frame_id, sid = info.get("targetId"), params.get("sessionId")
            if info.get("type") == "iframe" and isinstance(frame_id, str) and isinstance(sid, str):
                if direct:
                    self._session[frame_id] = sid
                    # A same-site frame that navigated cross-site keeps its frame
                    # id but has its own session, so the top session does not
                    # read it.
                    self.local.discard(frame_id)
                    self.tag_of(frame_id)
                else:
                    self._nested[frame_id] = (sid, str(source))
                return sid
        elif method == "Target.detachedFromTarget":
            sid = params.get("sessionId")
            if isinstance(sid, str):
                self._forget(sid)
        return ""

    def _forget(self, sid: str) -> None:
        """Drop the frame on session *sid* and every frame nested under it."""
        for frame_id, s in list(self._session.items()):
            if s == sid:
                del self._session[frame_id]
        for frame_id, (s, _parent) in list(self._nested.items()):
            if s == sid:
                del self._nested[frame_id]
        for _frame_id, (s, parent) in list(self._nested.items()):
            if parent == sid:
                self._forget(s)

    def all_sessions(self) -> list[tuple[str, str, str]]:
        """``(frame id, session id, parent session id)`` of every attached OOPIF,
        direct and nested."""
        out = [(f, s, self.parent) for f, s in self._session.items()]
        out += [(f, s, p) for f, (s, p) in self._nested.items()]
        return out

    def child_count(self, sid: str) -> int:
        """How many attached OOPIFs sit directly inside the document of *sid*."""
        return sum(1 for _f, _s, parent in self.all_sessions() if parent == sid)

    def top_frame_of(self, sid: str) -> str:
        """The frame directly under the tab that holds the OOPIF on session *sid*
        (that frame itself when it is direct), or ``""`` when *sid* is unknown."""
        seen: set[str] = set()
        while sid and sid not in seen:
            seen.add(sid)
            for frame_id, s in self._session.items():
                if s == sid:
                    return frame_id
            parent = next((p for s, p in self._nested.values() if s == sid), "")
            sid = parent
        return ""

    def session_of(self, frame_id: str) -> str:
        return self._session.get(frame_id, "")

    def tag_of(self, frame_id: str) -> int:
        """The frame's tag, or 0 once :data:`FRAME_TAG_MAX` tags are handed out.

        Tags are never reused, so a stale ref cannot reach a later frame.
        """
        tag = self._tags.get(frame_id)
        if tag is None:
            if len(self._tags) >= FRAME_TAG_MAX:
                return 0
            tag = len(self._tags) + 1
            self._tags[frame_id] = tag
            self._by_tag[tag] = frame_id
        return tag

    def frame_of(self, tag: int) -> str:
        return self._by_tag.get(tag, "")

    def frames(self) -> list[tuple[str, str]]:
        """``(frame_id, session_id)`` of every attached child frame directly under
        the tab."""
        return list(self._session.items())


class Source(enum.IntEnum):
    """The browser's verdict on the source of a committed document."""

    OPEN = 0
    INWARD = 1
    UNKNOWN = 2


async def enable_auto_attach(relay: Any, session_id: str) -> None:
    """Attach every OOPIF under *session_id*, flat, without pausing it."""
    params: dict[str, Any] = {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True}
    try:
        await relay.send(
            "Target.setAutoAttach", {**params, "filter": [{"type": "iframe"}]}, session_id
        )
    except Exception:  # noqa: BLE001 - an older browser without target filters
        await relay.send("Target.setAutoAttach", params, session_id)


def _cuts() -> Any:
    """``credential_cut``, imported on use: every chat's helper server loads this module,
    and none of them cuts."""
    from kiro_crew import credential_cut

    return credential_cut


class LongText:
    """A page text over its cap, as the walker sends it (``cut`` in ``snapshot_walker.js``).

    Not a string, so nothing sends it as it is: :func:`cut_text` turns it into what a
    decision request may hold, :func:`shown_text` into what the agent reads. Its own
    text is the ellipsis alone, so a rendering that skips both shows nothing of it."""

    __slots__ = ("head", "after")

    def __init__(self, head: Any, after: Any) -> None:
        self.head = head if isinstance(head, str) else ""
        #: The text past the cap, or ``None`` when the walker had no room left for it.
        self.after = after if isinstance(after, str) else None

    def __repr__(self) -> str:
        return str(_cuts().MARK)

    def cut(self, folded: bool = False) -> str:
        if self.after is None:
            return str(self)
        return str(_cuts().cut_field(self.head, self.after, folded))

    def shown(self) -> str:
        text, end = _cuts().rejoined(self.head, self.after or "")
        return str(text[:end] + str(self))

    def whole(self) -> str:
        return str(_cuts().rejoined(self.head, self.after or "")[0])


#: The one field of a walker answer whose keys the agent chose: a ``read`` answer under
#: each probe's name. No name in it says what its value is.
READ_FIELD = "read"


def _long_texts(value: Any, named: bool = False) -> Any:
    """A walker answer with each long field as a :class:`LongText`. The answers of a
    ``read`` (*named*) are decoded one by one, whatever the agent called them."""
    if isinstance(value, dict):
        if "cutHead" in value and not named:
            return LongText(value["cutHead"], value.get("cutAfter"))
        return {k: _long_texts(v, k == READ_FIELD and not named) for k, v in value.items()}
    return [_long_texts(v) for v in value] if isinstance(value, list) else value


def _each_long(value: Any, turn: Callable[[LongText], str]) -> Any:
    if isinstance(value, LongText):
        return turn(value)
    if isinstance(value, dict):
        return {k: _each_long(v, turn) for k, v in value.items()}
    return [_each_long(v, turn) for v in value] if isinstance(value, list) else value


def shown_text(value: Any) -> Any:
    """*value* as the agent reads it: a long field is its first characters, as the page
    wrote them. That can end inside a credential, so no decision request holds it."""
    return _each_long(value, LongText.shown)


def whole_text(value: Any) -> Any:
    """*value* with all the walker sent of each long field: to look a text up in this
    process, never to show or send."""
    return _each_long(value, LongText.whole)


#: The fields whose white space the page or its browser folds to single spaces: an
#: element's name (``snapshot_walker.js`` ``labelText``), a dropdown's option and what it
#: holds, the page's title.
FOLDED_FIELDS = ("name", "label", "value", "title")


#: What :func:`cut_text` may spend on one page read: characters the detector is given, each
#: reading of a text counted. About 0.5 s on a plain machine. A text past it is left out of
#: the request, never sent unread.
SCAN_CHARS = 600_000


class Scans:
    """What is left of :data:`SCAN_CHARS` for one page read."""

    def __init__(self) -> None:
        self.left = SCAN_CHARS

    def take(self, chars: int) -> bool:
        if chars > self.left:
            return False
        self.left -= chars
        return True


async def cut_text(value: Any, scans: Scans | None = None) -> Any:
    """*value* as a decision request may hold it: a long field is cut where no credential
    is parted (``credential_cut.cut_field``), and in a folded field a key is replaced
    that the fold hides (``credential_cut.without_folded_keys``), or that the words and
    quotes a request puts around a name would (``without_unread_keys``). So whatever
    carries the name after this carries no key the gate would miss. Off the event loop
    when there is a text to read. *scans* is shared by the calls for one page read."""
    folded: list[Any] = []
    _each_folded(value, folded.append)
    if folded or _holds_long(value):
        return await asyncio.to_thread(_request_form, value, folded, scans or Scans())
    return value


def _request_form(value: Any, folded: list[Any], scans: Scans) -> Any:
    cuts = _cuts()
    #: The request form of each name, so that one a page repeats is read once.
    forms: dict[Any, str] = {}
    short = [t for t in dict.fromkeys(t for t in folded if isinstance(t, str))]
    # One scan of three readings over all of them; then only those with a hit are read.
    fits = [t for t in short if scans.take(3 * (len(t) + 2))]
    held = cuts.texts_with_keys(fits, folded=True)
    forms.update((t, cuts.well_formed(t)) for t in fits if t not in held)

    def read(text: Any) -> str:
        long = isinstance(text, LongText)
        if long:
            if text.after is None or not scans.take(3 * (len(text.head) + cuts.NEAR)):
                return str(cuts.MARK)
            settled = cuts.settled_cut(text.head, text.after)
            if settled is not None:
                return str(settled)
        elif text not in held:
            return str(cuts.MARK)
        # The exact work: up to eight readings of the whole text.
        if not scans.take(8 * len(text.whole() if long else text)):
            return str(cuts.MARK)
        text = text.cut(True) if long else cuts.without_folded_keys(cuts.well_formed(text))
        return str(cuts.without_unread_keys(text, quoted=True))

    def turn(text: Any) -> str:
        key = (text.head, text.after) if isinstance(text, LongText) else text
        if key not in forms:
            forms[key] = read(text)
        return forms[key]

    return _each_long(_each_folded(value, turn), LongText.cut)


def _each_folded(value: Any, turn: Callable[[Any], Any]) -> Any:
    """*value* with *turn* of each text in one of the :data:`FOLDED_FIELDS`, which is no
    name the agent gave a ``read``."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in FOLDED_FIELDS and v and isinstance(v, (str, LongText)):
                v = turn(v)
            elif k != READ_FIELD:
                v = _each_folded(v, turn)
            out[k] = v
        return out
    return [_each_folded(v, turn) for v in value] if isinstance(value, list) else value


def _holds_long(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_holds_long(v) for v in value.values())
    if isinstance(value, list):
        return any(_holds_long(v) for v in value)
    return isinstance(value, LongText)


async def walker_answer(value: Any, long: bool) -> Any:
    """What a walker call answers: its long fields cut, or with *long* each one a
    :class:`LongText`, for a caller that also shows them to the agent. A caller that
    sends a folded field passes the answer through :func:`cut_text`."""
    value = _long_texts(value)
    if long or not _holds_long(value):
        return value
    return await asyncio.to_thread(_each_long, value, LongText.cut)


#: The element that holds focus in ``this``, a document or a shadow root, as the walker's
#: ``deepActive`` finds it: down through open shadow roots and same-origin frames, to a frame
#: that document cannot read. ``null`` for one it reads, whose focus is its own. From a
#: closed root it is any frame: no walker tells which document holds focus there.
_FOCUS_JS = (
    "function(){let a=this.activeElement;for(let i=0;a&&i<32;i++){"
    "let d=a.shadowRoot;const f=this.nodeType===9&&['iframe','frame'].includes(a.localName);"
    "if(!d&&f)d=a.contentDocument;"
    "const next=d&&d.activeElement;if(!next)break;a=next;}"
    "return a&&this.nodeType===9&&['iframe','frame'].includes(a.localName)&&a.contentDocument"
    "?null:a;}"
)
#: Most closed shadow roots, one in another, followed to the element that holds focus.
FOCUS_ROOTS_CAP = 32


class FrameOps:
    """What ``ops.py`` asks of the cross-origin frames of the stream's tab."""

    def __init__(self, relay: Any, top_session: str, registry: FrameRegistry, walker: str) -> None:
        self.relay = relay
        self.top = top_session
        self.registry = registry
        self.walker = walker

    async def _send(self, method: str, params: dict[str, Any], sid: str) -> dict[str, Any]:
        reply = await self.relay.send(method, params, sid)
        return reply if isinstance(reply, dict) else {}

    async def _eval(self, where: tuple[str, int | None], expression: str) -> Any:
        """Evaluate in *where*: ``(session, None)`` is that session's page world,
        ``(session, context id)`` a frame's isolated walker world."""
        sid, ctx = where
        params: dict[str, Any] = {"expression": expression, "returnByValue": True}
        if ctx is not None:
            params["contextId"] = ctx
        out = await self._send("Runtime.evaluate", params, sid)
        if out.get("exceptionDetails"):
            return None
        return (out.get("result") or {}).get("value")

    async def _walker(
        self, where: tuple[str, int | None], method: str, *args: Any, long: bool = False
    ) -> Any:
        from kiro_crew.browser_harness import closed_slots  # deferred, as in _frame_coverage

        rendered = ", ".join(json.dumps(a) for a in args)
        expression = f"{self.walker}.{method}({rendered})"
        sid, ctx = where
        # What only counts frames asks nothing about a field.
        if ctx is None or method in ("unreadableFrames", "framesSeen"):
            return await walker_answer(await self._eval(where, expression), long)
        send = functools.partial(self._send_on, sid)
        await closed_slots.learn(send, ctx)
        value = await self._eval(where, expression)
        left = closed_slots.REREADS if closed_slots.READS.match(f"{method}(") else 0
        while left and await closed_slots.learn(send, ctx):
            left -= 1
            value = await self._eval(where, expression) if left else None
        return await walker_answer(value, long)

    async def _send_on(self, sid: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        return await self._send(method, params, sid)

    async def _children(self) -> dict[str, str]:
        """``{frame id: url}`` of the frames directly under the tab's top frame."""
        tree = await self._send("Page.getFrameTree", {}, self.top)
        out: dict[str, str] = {}
        for child in (tree.get("frameTree") or {}).get("childFrames") or []:
            frame = child.get("frame") or {}
            if isinstance(frame.get("id"), str):
                out[frame["id"]] = str(frame.get("url") or "")
        return out

    async def adopt(self, frame_id: str) -> bool:
        """Read *frame_id* through the top session: only a frame directly under the
        tab that no child session holds (a same-process cross-origin frame)."""
        if not frame_id or self.registry.session_of(frame_id):
            return False
        if frame_id not in await self._children():
            return False
        self.registry.local.add(frame_id)
        return True

    async def where(self, frame_id: str) -> tuple[str, int | None] | None:
        """Where *frame_id*'s walker runs, or ``None`` when it cannot be read now.

        A same-process frame that left the tree is forgotten here, so a guard
        counting frames stops counting it as unreadable."""
        sid = self.registry.session_of(frame_id) if frame_id else ""
        if sid:
            # An isolated world of the child's own frame: a script in that frame
            # cannot change what the walker reads there.
            try:
                ctx = await self._isolated(sid)
            except Exception:  # noqa: BLE001 - mid-navigation: unreadable this time
                return None
            return (sid, ctx) if ctx is not None else None
        if frame_id not in self.registry.local:
            return None
        try:
            if frame_id not in await self._children():
                self.registry.local.discard(frame_id)
                return None
            return await self._local_world(frame_id)
        except Exception:  # noqa: BLE001 - mid-navigation: unreadable this time
            return None

    async def _local_world(self, frame_id: str) -> tuple[str, int | None] | None:
        """The walker's isolated world of *frame_id*, a frame in the tab's own process."""
        if self.registry.session_of(frame_id):
            return None
        params = {"frameId": frame_id, "worldName": WALKER_WORLD, "grantUniveralAccess": False}
        ctx = (await self._send("Page.createIsolatedWorld", params, self.top)).get(
            "executionContextId"
        )
        return (self.top, ctx) if isinstance(ctx, int) else None

    async def owner_origin_box(
        self, frame_id: str, where: tuple[str, int | None]
    ) -> tuple[float, float] | None:
        """Where the frame's viewport sits in the page's, or ``None`` when it cannot
        be placed exactly (scaled, rotated, gone)."""
        try:
            owner = await self._send("DOM.getFrameOwner", {"frameId": frame_id}, self.top)
            node = owner.get("backendNodeId")
            if not isinstance(node, int):
                return None
            model = (await self._send("DOM.getBoxModel", {"backendNodeId": node}, self.top)).get(
                "model"
            ) or {}
            q = model.get("content")
            size = await self._eval(where, "[innerWidth, innerHeight]")
        except Exception:  # noqa: BLE001 - the frame is gone or mid-navigation
            return None
        if not isinstance(size, list) or len(size) != 2:
            return None
        return content_origin(q, size[0], size[1])

    async def frame_box(self, frame_id: str, where: tuple[str, int | None]) -> list[float] | None:
        """``[x, y, width, height]`` of the frame's viewport in the page's CSS
        pixels, or ``None`` when it cannot be placed exactly."""
        at = await self.owner_origin_box(frame_id, where)
        if at is None:
            return None
        try:
            size = await self._eval(where, "[innerWidth, innerHeight]")
        except Exception:  # noqa: BLE001 - the frame is gone or mid-navigation
            return None
        if not isinstance(size, list) or len(size) != 2:
            return None
        if any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0
            for v in size
        ):
            return None
        return [at[0], at[1], float(size[0]), float(size[1])]

    async def owner_bounds(self, frame_id: str) -> list[float] | None:
        """``[x, y, width, height]`` around the frame owner's content quad, in the
        page's CSS pixels, whatever its scale or rotation; ``None`` when the owner
        is gone. A box to paint the whole frame over, not to place a point in."""
        try:
            owner = await self._send("DOM.getFrameOwner", {"frameId": frame_id}, self.top)
            node = owner.get("backendNodeId")
            if not isinstance(node, int):
                return None
            model = (await self._send("DOM.getBoxModel", {"backendNodeId": node}, self.top)).get(
                "model"
            ) or {}
        except Exception:  # noqa: BLE001 - the frame is gone or mid-navigation
            return None
        q = model.get("content")
        if not isinstance(q, list) or len(q) != 8:
            return None
        try:
            nums = [float(v) for v in q]
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(v) for v in nums):
            return None
        xs, ys = nums[0::2], nums[1::2]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        if w <= 0 or h <= 0:
            return None
        return [min(xs), min(ys), w, h]

    async def call(self, tag: int, method: str, local_ref: str, *args: Any) -> Any:
        """Run one ref-taking walker method in the frame *tag*; ``None`` when unreadable.

        A point it answers (``resolve``, ``check``) comes back in page pixels: the
        frame's point plus its owner's box.
        """
        frame_id = self.registry.frame_of(tag)
        where = await self.where(frame_id) if frame_id else None
        if where is None:
            return None
        try:
            value = await self._walker(where, method, local_ref, *args)
        except Exception:  # noqa: BLE001 - the frame went away under the call
            return None
        if (
            isinstance(value, dict)
            and value.get("ok")
            and isinstance(value.get("x"), (int, float))
            and isinstance(value.get("y"), (int, float))
        ):
            at = await self.owner_origin_box(frame_id, where)
            if at is None:
                return {"ok": False, "code": "frame_unplaceable"}
            value = {**value, "x": float(value["x"]) + at[0], "y": float(value["y"]) + at[1]}
        return value

    async def _top_world(self) -> int:
        """The top document's walker world on the stream's session."""
        tree = await self._send("Page.getFrameTree", {}, self.top)
        top_id = str(((tree.get("frameTree") or {}).get("frame") or {}).get("id") or "")
        made = await self._send(
            "Page.createIsolatedWorld",
            {"frameId": top_id, "worldName": TOP_WALKER_WORLD, "grantUniveralAccess": False},
            self.top,
        )
        ctx = made.get("executionContextId")
        if not isinstance(ctx, int) or isinstance(ctx, bool):
            raise RuntimeError("no isolated world was created")
        return ctx

    async def _node(self, sid: str, obj: Any) -> dict[str, Any]:
        """The browser's own account of the element *obj* holds, its shadow roots included."""
        params = {"objectId": obj, "pierce": True}
        try:
            return (await self._send("DOM.describeNode", params, sid)).get("node") or {}
        finally:
            await self._send("Runtime.releaseObject", {"objectId": obj}, sid)

    async def _frame_id(self, expression: str, where: tuple[str, int | None]) -> str | None:
        """The frame id of the element *expression* gives *where*: ``None`` for no element,
        ``""`` for one that is no frame. The browser names it."""
        params = {"expression": expression, "contextId": where[1]}
        found = await self._send("Runtime.evaluate", params, where[0])
        obj = (found.get("result") or {}).get("objectId")
        return str((await self._node(where[0], obj)).get("frameId") or "") if obj else None

    async def focus_frame(self, where: tuple[str, int | None] | None = None) -> str:
        """The frame that holds focus in the document *where* (the tab's own), or ``""``
        when that document does. A closed shadow root, which reads as its host to any
        script, is followed by the browser's node of it."""
        sid, ctx = where or (self.top, await self._top_world())
        params = {"expression": f"({_FOCUS_JS}).call(document)", "contextId": ctx}
        found = await self._send("Runtime.evaluate", params, sid)
        for _ in range(FOCUS_ROOTS_CAP):
            obj = (found.get("result") or {}).get("objectId")
            if not obj:
                return ""
            node = await self._node(sid, obj)
            if node.get("frameId"):
                return str(node["frameId"])
            roots = node.get("shadowRoots") or []
            closed = [r for r in roots if r.get("shadowRootType") == "closed"]
            if not closed:
                return ""
            at = {"backendNodeId": closed[0].get("backendNodeId"), "executionContextId": ctx}
            root = (await self._send("DOM.resolveNode", at, sid)).get("object") or {}
            held = {"objectId": root.get("objectId")}
            try:
                call = {**held, "functionDeclaration": _FOCUS_JS}
                found = await self._send("Runtime.callFunctionOn", call, sid)
            finally:
                await self._send("Runtime.releaseObject", held, sid)
        raise RuntimeError("focus: too many closed roots")

    async def _url_in(self, sid: str, frame_id: str) -> str:
        """The committed URL of *frame_id*, at any depth of the document of *sid*."""
        own = next((s for f, s, _p in self.registry.all_sessions() if f == frame_id), "")
        if own:
            return await self.frame_url(frame_id, (own, None))
        trees = [(await self._send("Page.getFrameTree", {}, sid)).get("frameTree") or {}]
        for tree in trees:
            if (tree.get("frame") or {}).get("id") == frame_id:
                return str(tree["frame"].get("url") or "")
            trees += tree.get("childFrames") or []
        return ""

    async def slot_frames(self, count: int) -> list[str]:
        """The frame id behind each of the walker's ``slot`` nodes ('' when unknown)."""
        out: list[str] = []
        try:
            world = await self._top_world()
        except Exception:  # noqa: BLE001 - no world: every slot stays unread
            world = None
        for i in range(min(count, FRAME_READ_CAP)):
            frame_id = ""
            try:
                if world is None:
                    raise RuntimeError("no walker world")
                slot = f"(window.__kcFrameSlots || [])[{i}] || null"
                frame_id = await self._frame_id(slot, (self.top, world)) or ""
            except Exception:  # noqa: BLE001 - one unreadable slot stays unread
                frame_id = ""
            out.append(frame_id)
        return out

    async def frame_url(self, frame_id: str, where: tuple[str, int | None]) -> str:
        if where[0] == self.top:
            return (await self._children()).get(frame_id, "")
        tree = await self._send("Page.getFrameTree", {}, where[0])
        return str(((tree.get("frameTree") or {}).get("frame") or {}).get("url") or "")

    async def url(self, frame_id: str) -> str:
        """Read only the browser's committed URL, before any frame content is read."""
        return (await self.document(frame_id))[0]

    async def document(self, frame_id: str) -> tuple[str, str]:
        """``(url, loader id)`` of the document *frame_id* shows, each ``""`` when unknown."""
        if not frame_id:
            return "", ""
        try:
            sid = self.registry.session_of(frame_id)
            tree = (await self._send("Page.getFrameTree", {}, sid or self.top))["frameTree"]
            for node in [tree] if sid else tree.get("childFrames") or []:
                frame = node["frame"]
                if sid or frame.get("id") == frame_id:
                    return str(frame.get("url") or ""), str(frame.get("loaderId") or "")
        except Exception:  # noqa: BLE001 - unknown URLs fail the caller's gate closed
            pass
        return "", ""

    async def field_root(self, session: str, field: str) -> str:
        """Hold the document element that names the field's frame."""
        params = {
            "objectId": field,
            "functionDeclaration": "function () { return Object.getOwnPropertyDescriptor("
            "Node.prototype, 'ownerDocument').get.call(this).documentElement; }",
        }
        return str(
            (await self._send("Runtime.callFunctionOn", params, session))
            .get("result", {})
            .get("objectId")
            or ""
        )

    async def field_document(self, session: str, root: str) -> tuple[str, str, str]:
        """Address, frame and loader of the document whose element *root* is."""
        from kiro_crew.browser_harness.relay import _no_address

        if root:
            node = (await self._send("DOM.describeNode", {"objectId": root}, session))["node"]
            tree = (await self._send("Page.getFrameTree", {}, session))["frameTree"]
            pending = [(tree, "")]
            while pending:
                entry, parent_url = pending.pop()
                frame = entry["frame"]
                url = (
                    parent_url if parent_url and _no_address(frame) else str(frame.get("url") or "")
                )
                if frame["id"] == node.get("frameId"):
                    return url, str(frame["id"]), str(frame.get("loaderId") or "")
                pending.extend((kid, url) for kid in entry.get("childFrames") or [])
        return "", "", ""

    async def field_matches(self, session: str, field: str, root: str, url: str) -> bool:
        """Whether *field* is still in the document of *root*, at the page of *url*: one call,
        the last look before it gets files."""
        from kiro_crew.browser_harness.relay import _page_of

        call = {
            "objectId": field,
            "functionDeclaration": _FIELD_ADDRESS,
            "arguments": [{"objectId": root}],
            "returnByValue": True,
        }
        try:
            out = await self._send("Runtime.callFunctionOn", call, session)
        except Exception:  # the field or its document cannot be verified
            return False
        now = out.get("result", {}).get("value")
        return (
            not out.get("exceptionDetails")
            and isinstance(now, str)
            and _page_of(now) == _page_of(url)
        )

    def frame_of(self, tag: int) -> str:
        return self.registry.frame_of(tag)

    async def url_for_ref(self, tag: int) -> str:
        return await self.url(self.registry.frame_of(tag))

    async def held(self, frame_id: str) -> bool:
        """Whether *frame_id* is now part of what a secret field of the page around it holds:
        only that page can tell, so its walker is asked. Unknown is yes."""
        try:
            owner = await self._send("DOM.getFrameOwner", {"frameId": frame_id}, self.top)
            node = {"backendNodeId": owner.get("backendNodeId")}
            at = {**node, "executionContextId": await self._top_world()}
            held = (await self._send("DOM.resolveNode", at, self.top))["object"]["objectId"]
            asks = f"function () {{ return {self.walker}.holdsFrame(this); }}"
            call = {"objectId": held, "functionDeclaration": asks, "returnByValue": True}
            try:
                out = await self._send("Runtime.callFunctionOn", call, self.top)
            finally:
                await self._send("Runtime.releaseObject", {"objectId": held}, self.top)
        except Exception:  # noqa: BLE001 - it could not be told
            return True
        return (out.get("result") or {}).get("value") is not False

    async def outline(self, frame_id: str, budget: int) -> tuple[int, str, list[Any]] | None:
        """``(tag, url, nodes)`` of one frame, its refs already ``f<tag>``-prefixed."""
        if not frame_id or budget <= 0:
            return None
        try:
            if not self.registry.session_of(frame_id):
                await self.adopt(frame_id)
            where = await self.where(frame_id)
            if where is None:
                return None
            url = await self.frame_url(frame_id, where)
            data = await self._walker(where, "snapshot", budget, long=True)
        except Exception:  # noqa: BLE001 - the frame navigated or went away
            return None
        if not isinstance(data, dict) or not isinstance(data.get("nodes"), list):
            return None
        tag = self.registry.tag_of(frame_id)
        if not tag:
            return None  # past the ref grammar's range: read as not readable
        from kiro_crew.browser_host_trust import page_host  # kept out of the tool process

        self.registry.seen[tag] = page_host(url)
        nodes = []
        for n in data["nodes"]:
            if not isinstance(n, dict):
                continue
            n = dict(n)
            if n.get("ref"):
                n["ref"] = f"f{tag}{n['ref']}"
            n.pop("slot", None)  # a cross-origin frame nested in this one is not read
            nodes.append(n)
        return tag, url, nodes

    async def focused(
        self, url_allowed: Callable[[str, str], Awaitable[bool]]
    ) -> dict[str, Any] | None:
        """The focused field inside the child frame that holds focus, or ``None``.

        WHICH frame holds focus is read from the browser, not from any frame's
        script: :data:`_FOCUS_JS` in an isolated world of the top document (page
        script cannot patch it there), then ``DOM.describeNode`` for its frame id.
        Only that frame is asked what its field is; ``None`` when it cannot be read, when
        focus is in a frame nested in it, or when its committed URL does not pass
        *url_allowed*, however it was read before: a frame can have moved since. The URL is
        judged before anything is asked of the frame and again after it answered.
        ``{"focused": False}`` where all that passed and no field in the frame has focus:
        its page does.
        """
        try:
            frame_id = await self.focus_frame()
            if not frame_id or not await url_allowed(
                await self._url_in(self.top, frame_id), frame_id
            ):
                return None
            # One the outline left out, or in the page's own frame, is read here only.
            where = await self.where(frame_id) or await self._local_world(frame_id)
            if where is None:
                return None
            active = await self._walker(where, "activeField")
            # What was inspected still holds focus, itself, and still shows an allowed page.
            if await self.focus_frame(where) or await self.focus_frame() != frame_id:
                return None
            if not await url_allowed(await self._url_in(self.top, frame_id), frame_id):
                return None
        except Exception:  # noqa: BLE001 - unreadable: the caller fails closed
            return None
        if not isinstance(active, dict) or active.get("frame"):
            return None
        return {**active, "at": frame_id}

    async def closed_secrets(self, frame_id: str) -> int:
        """The secret fields in closed roots (``dom_census.closed_secret_count``) of the frame
        *frame_id* where it has a session of its own; the tab's count has those of any other."""
        from kiro_crew.browser_harness import dom_census  # deferred, as in _frame_coverage

        # As in `focused`: one that no outline has met is found here too.
        where = await self.where(frame_id) or await self._local_world(frame_id)
        if where is None:
            raise LookupError("the frame that holds focus cannot be read")
        if where[0] == self.top:
            return 0
        doc = await self._pierced_document(where[0])
        return dom_census.closed_secret_count(doc.get("root"))

    async def _isolated(self, sid: str) -> int | None:
        """An isolated world on the root frame of child session *sid*, or ``None``."""
        tree = await self._send("Page.getFrameTree", {}, sid)
        frame_id = str(((tree.get("frameTree") or {}).get("frame") or {}).get("id") or "")
        if not frame_id:
            return None
        made = await self._send(
            "Page.createIsolatedWorld",
            {"frameId": frame_id, "worldName": WALKER_WORLD, "grantUniveralAccess": False},
            sid,
        )
        ctx = made.get("executionContextId")
        return ctx if isinstance(ctx, int) else None

    async def count(self, method: str) -> int:
        """Sum of ``askedValues``/``passwordBoxes`` over the child frames, nested
        ones included; one that cannot be read counts as one, so a guard fails
        closed."""
        total = 0
        for _frame_id, sid, _parent in self.registry.all_sessions():
            try:
                # In an isolated world of the child's own frame: a frame script that
                # patches its DOM functions cannot make the count read zero there.
                ctx = await self._isolated(sid)
                n = await self._walker((sid, ctx), method) if ctx is not None else None
            except Exception:  # noqa: BLE001
                n = None
            total += n if isinstance(n, int) and not isinstance(n, bool) else 1
        for frame_id in list(self.registry.local):
            try:
                where = await self.where(frame_id)
                if where is None and frame_id not in self.registry.local:
                    continue  # it left the page: nothing there to count
                n = await self._walker(where, method) if where is not None else None
            except Exception:  # noqa: BLE001
                n = None
            total += n if isinstance(n, int) and not isinstance(n, bool) else 1
        return total

    async def coverage(
        self, top_unchecked: int, url_allowed: Callable[[str, str], Awaitable[bool]]
    ) -> str:
        """Why the frames the top walk could not read are not all checked, or
        ``""`` when every one of them is.

        *top_unchecked* is the top document's count of frames no walk reached
        (``ops._frames_unchecked``). It is covered only when it equals the OOPIFs
        attached directly under the tab, and each attached OOPIF, at any depth,
        is covered in turn: in that frame's own session, its walker (in an
        isolated world) counts the frames it cannot read, the browser's pierced
        DOM counts the frame owners the walker missed (a closed shadow root), and
        the sum must equal the OOPIFs attached directly inside it, with no
        secret-looking field or uninspected frame in a closed shadow root.
        A count is never matched to a frame's identity, only to the number of
        sessions attached under that document: every attached session is a frame
        the walk cannot read, so equal counts leave no frame unaccounted for.

        Each attached OOPIF's committed URL must also pass *url_allowed* (the
        browse gate, ``ops._frame_url_allowed``) before that frame is read: a
        frame from a site the gate refuses is never covered, so its pixels stay
        out of a screenshot, as its outline stays out of a snapshot.

        A same-process frame directly under the tab whose document the top walk
        cannot read (a same-site frame, which never gets a session of its own) is
        read through the tab's session instead, in its own isolated world
        (:meth:`where`), under the same URL rule; it joins ``registry.local`` once
        its URL passes. It counts as one frame the top walk cannot read, and the
        frames its own walk read inside it count too: the browser's frame-owner
        count the top walk is matched with holds that frame's whole document,
        while an out-of-process frame inside it attaches to the tab's session and
        counts there. Any frame inside it that neither its walk nor a session
        reads leaves the sum short. One that has left the tab is forgotten.
        """
        kids = await self._same_process_frames()
        if kids is None:
            if self.registry.local:
                return "a same-site frame under the tab could not be read"
            kids = {}
        self.registry.local &= set(kids)
        local = await self._unread_by_top(kids)
        sessions = self.registry.all_sessions()
        if len(sessions) + len(local) > FRAME_COVERAGE_CAP:
            return f"the page holds more than {FRAME_COVERAGE_CAP} cross-origin frames"
        direct = self.registry.child_count(self.top)
        read = 0
        for frame_id in sorted(local):
            why, inside = await self._local_coverage(frame_id, local[frame_id], url_allowed)
            if why:
                return why
            read += 1 + inside
        if top_unchecked != direct + read:
            return (
                f"the page holds {top_unchecked} frame(s) the walk cannot read, "
                f"{direct} with a frame session, {read} read through the tab"
            )
        for frame_id, sid, _parent in sessions:
            why = await self._frame_coverage(frame_id, sid, url_allowed)
            if why:
                return why
        return ""

    async def _same_process_frames(self) -> dict[str, str] | None:
        """``{frame id: url}`` of the frames directly under the tab's top frame
        that no child session holds; ``None`` when the tree cannot be read."""
        try:
            kids = await self._children()
        except Exception:  # noqa: BLE001 - unknown tree: the caller fails closed
            return None
        return {f: url for f, url in kids.items() if not self.registry.session_of(f)}

    async def _unread_by_top(self, kids: dict[str, str]) -> dict[str, str]:
        """The frames of *kids* whose document the top page's walker world cannot
        read, by the walk's own ``contentDocument`` test, so the top count holds
        each one. The frame tree's origin is not asked: an ``about:blank`` frame
        takes its creator's origin, so the top walk reads it whatever the tree
        reports. A frame this cannot tell about is left out: the proof then falls
        short, rather than counting a frame the top walk read."""
        if not kids:
            return {}
        try:
            world = await self._top_world()
        except Exception:  # noqa: BLE001 - no world: no frame is counted
            return {}
        out: dict[str, str] = {}
        for frame_id, url in kids.items():
            try:
                owner = await self._send("DOM.getFrameOwner", {"frameId": frame_id}, self.top)
                found = await self._send(
                    "DOM.resolveNode",
                    {"backendNodeId": owner.get("backendNodeId"), "executionContextId": world},
                    self.top,
                )
                obj = (found.get("object") or {}).get("objectId")
                if not obj:
                    continue
                try:
                    got = await self._send(
                        "Runtime.callFunctionOn",
                        {
                            "objectId": obj,
                            "functionDeclaration": "function () { try {"
                            " return !this.contentDocument; } catch (e) { return true; } }",
                            "returnByValue": True,
                        },
                        self.top,
                    )
                finally:
                    await self._send("Runtime.releaseObject", {"objectId": obj}, self.top)
            except Exception:  # noqa: BLE001 - it cannot be told: not counted
                continue
            if (got.get("result") or {}).get("value") is True:
                out[frame_id] = url
        return out

    async def _local_coverage(
        self, frame_id: str, url: str, url_allowed: Callable[[str, str], Awaitable[bool]]
    ) -> tuple[str, int]:
        """Why the same-process frame *frame_id* is not covered, else ``("", n)``
        with *n* the frames inside it that its own walk read (:meth:`coverage`)."""
        host = "a same-site frame"
        try:
            host = urlsplit(url).hostname or host
            if not await url_allowed(url, frame_id):
                return f"{host}: a site the browser may not read", 0
            self.registry.local.add(frame_id)
            where = await self.where(frame_id)
            if where is None:
                return f"{host}: no isolated world", 0
            unread = await self._walker(where, "unreadableFrames")
            seen = await self._walker(where, "framesSeen")
        except Exception:  # noqa: BLE001 - unreadable this time: fail closed
            return f"{host}: could not be read", 0
        for v in (unread, seen):
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                return f"{host}: could not be counted", 0
        return "", seen - unread

    async def _pierced_document(self, sid: str) -> dict[str, Any]:
        """The browser's whole DOM of session *sid*, shadow roots included.

        The DOM domain is turned off again afterwards, so the frame session is not
        sent a mutation event for every change in that frame for the rest of the
        stream (``helper_worker._pierced_document`` does the same).
        """
        try:
            return await self._send("DOM.getDocument", {"depth": -1, "pierce": True}, sid)
        finally:
            try:
                await self._send("DOM.disable", {}, sid)
            except Exception:  # noqa: BLE001 - already off or gone: nothing to undo
                pass

    async def _frame_coverage(
        self, frame_id: str, sid: str, url_allowed: Callable[[str, str], Awaitable[bool]]
    ) -> str:
        """Why the OOPIF on session *sid* is not covered, or ``""`` (:meth:`coverage`)."""
        from kiro_crew.browser_harness import dom_census  # deferred: keeps list-time imports small

        host = "a frame"
        try:
            tree = await self._send("Page.getFrameTree", {}, sid)
            url = str(((tree.get("frameTree") or {}).get("frame") or {}).get("url") or "")
            # Only the host names the frame: a path or query can carry a token.
            host = urlsplit(url).hostname or host
            if not await url_allowed(url, frame_id):
                return f"{host}: a site the browser may not read"
            ctx = await self._isolated(sid)
            if ctx is None:
                return f"{host}: no isolated world"
            unread = await self._walker((sid, ctx), "unreadableFrames")
            seen = await self._walker((sid, ctx), "framesSeen")
            doc = await self._pierced_document(sid)
            root = doc.get("root")
            owners = sum(
                1
                for node, _closed in dom_census.walk(root)
                if node["nodeName"].upper() in dom_census.FRAME_OWNERS
            )
            closed = dom_census.closed_secret_count(root)
        except Exception:  # noqa: BLE001 - unreadable this time: fail closed
            return f"{host}: could not be read"
        for v in (unread, seen):
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                return f"{host}: could not be counted"
        if closed:
            return f"{host}: a field or frame sits in a closed shadow root"
        if seen > owners:
            return f"{host}: changed while it was read"
        inside = self.registry.child_count(sid)
        unchecked = unread + (owners - seen)
        if unchecked != inside:
            return (
                f"{host}: holds {unchecked} frame(s) the walk cannot read, "
                f"{inside} with a frame session"
            )
        return ""


def content_origin(
    quad: Any, frame_width: Any, frame_height: Any = None
) -> tuple[float, float] | None:
    """The top-left of an axis-aligned, unscaled content quad, else ``None``.

    Unscaled on both axes: a ``scaleY`` frame is still axis-aligned and as wide as
    its viewport, but its points land elsewhere. *frame_height* ``None`` checks the
    width only (a caller that has just one side).
    """
    if not isinstance(quad, list) or len(quad) != 8:
        return None
    try:
        x1, y1, x2, y2, x3, y3, x4, y4 = (float(v) for v in quad)
    except (TypeError, ValueError):
        return None
    if abs(y1 - y2) > 0.5 or abs(x2 - x3) > 0.5 or abs(y3 - y4) > 0.5 or abs(x4 - x1) > 0.5:
        return None  # rotated or skewed
    if isinstance(frame_width, bool) or not isinstance(frame_width, (int, float)):
        return None
    if abs((x2 - x1) - float(frame_width)) > SCALE_TOLERANCE_PX:
        return None  # scaled: a frame pixel is not a page pixel
    if frame_height is not None:
        if isinstance(frame_height, bool) or not isinstance(frame_height, (int, float)):
            return None
        if abs((y4 - y1) - float(frame_height)) > SCALE_TOLERANCE_PX:
            return None
    return x1, y1


__all__ = [
    "TOP_WALKER_WORLD",
    "FRAME_COVERAGE_CAP",
    "FRAME_READ_CAP",
    "FRAME_REF_RE",
    "FrameOps",
    "FrameRegistry",
    "content_origin",
    "enable_auto_attach",
    "split_frame_ref",
]
