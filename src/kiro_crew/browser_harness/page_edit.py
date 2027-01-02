"""The person's clipboard during a takeover: paste in, read the selection out, focus by point.

The browser the card shows has its own clipboard, never the person's, so a forwarded
Ctrl+V pastes nothing of theirs. The card sends the text instead (``{"type": "paste"}``),
and :func:`paste` hands it to the page the way a clipboard paste arrives: a ``paste``
event on what holds focus (a code split over six boxes, an editor), then plain insertion
into that same field when the page did not take the event. Each is ONE script, in a world
of ours that the page's own scripts cannot reach, so nothing can move in between.
:func:`selected_text` is the other way: what the person selected, for THEIR clipboard.

Nothing here touches the clipboard of the browser's computer, which other chats and the
person at that computer share, and nothing logs the text. What a password box holds is
never read out, as no browser copies it either.

A key's paste goes to the page that is there when it arrives, as in any browser and as the
keys typed before it do; a menu's Paste goes to the field it was opened on.

Focus can sit in a frame, often of another origin, which the page around it cannot look
into. Every frame is asked in a world of its own (:func:`_child_worlds`), whether it runs in
the tab's process or in one of its own; a field or a selection kept there is found there again.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from kiro_crew.browser_harness.quick_ask import AskError, PageProbe
from kiro_crew.browser_harness.screencast import Relay

#: The focused element, through open shadow roots. ``frame`` when it is a frame: that
#: document answers for itself.
_DEEP_JS = """
const deep = () => {
  let e = document.activeElement;
  for (let i = 0; i < 16 && e; i++) {
    if (e.shadowRoot && e.shadowRoot.activeElement) { e = e.shadowRoot.activeElement; continue; }
    if (e.tagName === 'IFRAME' || e.tagName === 'FRAME') return { frame: true };
    break;
  }
  return { el: e };
};
"""

#: ``done``: whether the page took the text. Not a read-only field, nor any when *into* (a
#: menu's Paste) names one that has the focus no more. A cancelled event means the page put
#: the text in itself, or refused it. In a one-line box something must show for it (a value, the
#: focus, a part of the page), at once or within a moment: a page's framework may draw later.
#: A password box must change itself. Not asked of an editor, which often takes the text through
#: a hidden field that stays as it is. A script's event inserts nothing, so the plain
#: insertion follows; each field keeps its own rules (one line, a length limit).
_PASTE_JS = "(async (text, into) => {" + _DEEP_JS + """
  const at = deep();
  if (at.frame) return { frame: true };
  const meant = globalThis.kcField;
  if (into && !(meant && meant.id === into && meant.field === at.el)) return { done: false };
  const data = new DataTransfer();
  data.setData('text/plain', text);
  const target = at.el || document.documentElement;
  const had = document.hasFocus();
  const box = target.tagName === 'INPUT';
  const secret = target.type === 'password' ? target.value : null;
  const scope = target.form || target.parentElement || target.getRootNode();
  const values = () => {
    const fields = [...scope.querySelectorAll('input:not([type=password]),textarea')];
    if (!scope.contains(target)) fields.push(target);
    return fields.map((el) => el.value);
  };
  const before = box && secret === null ? values() : [];
  let drew = false;
  const watch = new MutationObserver(() => { drew = true; });
  const took = () => {
    if (secret !== null) return target.value !== secret;
    return drew || deep().el !== at.el || values().some((v, i) => v !== before[i]);
  };
  try {
    if (box && secret === null) {
      watch.observe(scope, { childList: true, characterData: true, subtree: true });
    }
    const event = new ClipboardEvent('paste', {
      clipboardData: data, bubbles: true, cancelable: true, composed: true,
    });
    if (!target.dispatchEvent(event)) {
      if (!box || took()) return { done: true };
      await new Promise((resolve) => setTimeout(resolve, 250));
      return { done: took() };
    }
  } finally {
    watch.disconnect();
  }
  // Moved on by the page's own listener, which did with the text what it wanted.
  if (deep().el !== at.el || document.hasFocus() !== had) return { done: true };
  return { done: target.ownerDocument.execCommand('insertText', false, text) };
})"""

#: What is selected where focus is and where exactly, and whether that is still what was kept.
_SELECTED_JS = _DEEP_JS + """
// The fields the live card covers (``boxes`` of ``screencast._MASK_JS``): a password shown
// by its own "show password" button is still one. Not the ``named`` ones, which only the
// stored replay covers: the person sees those, and copies a new token from such a box.
const hidden = (e) => e.matches('input[type=password],input[autocomplete~=current-password],'
  + 'input[autocomplete~=new-password],input[autocomplete~=one-time-code],input[data-kc-asked]')
  || !['', 'none'].includes(getComputedStyle(e).webkitTextSecurity || '');
const selected = () => {
  const at = deep();
  if (at.frame) return { frame: true };
  const e = at.el;
  const tag = e ? e.tagName : '';
  if (tag === 'INPUT' && hidden(e)) return { text: '', place: [], masked: true };
  if (tag === 'INPUT' || tag === 'TEXTAREA') {
    let a = null, b = null;
    try { a = e.selectionStart; b = e.selectionEnd; } catch (_) {}
    if (a !== null && b !== null && b > a) return { text: e.value.slice(a, b), place: [e, a, b] };
  }
  const root = e ? e.getRootNode() : document;
  const of = (s) => ({ text: String(s || ''), place: s ? [e, s.anchorNode, s.anchorOffset, s.focusNode, s.focusOffset] : [] });
  const own = of(root.getSelection ? root.getSelection() : null);
  return own.text ? own : of((e ? e.ownerDocument : document).getSelection());
};
const kept = globalThis.kcSelection;
const same = (now) => !!kept && !!now.text && now.text === kept.text
  && now.place.length === kept.place.length && now.place.every((x, i) => x === kept.place[i]);
"""

#: The longest selection a copy takes, in Unicode code points. The card names it
#: (``useBrowserLive.input.ts``, ``MAX_COPY_CHARS``).
MAX_COPY_CHARS = 1_000_000
#: How long a selection waits for its cut: the person's clipboard may ask them first.
_CUT_KEPT_MS = 60_000

#: For a cut alone (*cutting*) the place is kept for a while in our world of this document, under
#: a name only that cut can give back. Two views can cut the same selection by the same id.
_SELECTION_JS = "((cutting) => {" + _SELECTED_JS + """
  const now = selected();
  if (now.frame) return now;
  if (now.masked) return { text: '', id: 'masked' };
  if (now.text.length > __MAX__ && (now.text.length > 2 * __MAX__ || [...now.text].length > __MAX__)) {
    return { text: '', id: 'too_long' };
  }
  if (!cutting || !now.text) return { text: now.text, id: '' };
  const reuse = same(now) && performance.now() < kept.until;
  const id = reuse ? kept.id : crypto.getRandomValues(new Uint32Array(4)).join('-');
  if (kept) clearTimeout(kept.timer);
  const timer = setTimeout(() => { globalThis.kcSelection = undefined; }, __KEPT__);
  globalThis.kcSelection = { id, text: now.text, place: now.place, timer,
    until: performance.now() + __KEPT__ };
  return { text: now.text, id };
})""".replace("__MAX__", str(MAX_COPY_CHARS)).replace("__KEPT__", str(_CUT_KEPT_MS))

#: Delete the selection named *id* as a cut does: a ``cut`` event, then the deletion when
#: the page did not take it. Nothing unless the same text in the same place is selected.
_CUT_JS = "((id) => {" + _SELECTED_JS + """
  const at = deep();
  if (at.frame) return { frame: true };
  if (!kept || kept.id !== id || performance.now() >= kept.until || !same(selected())) {
    return { cut: false };
  }
  clearTimeout(kept.timer);
  globalThis.kcSelection = undefined;
  const target = at.el || document.documentElement;
  const event = new ClipboardEvent('cut', { clipboardData: new DataTransfer(), bubbles: true, cancelable: true, composed: true });
  if (!target.dispatchEvent(event)) return { cut: true };
  return { cut: same(selected()) && target.ownerDocument.execCommand('delete') };
})"""

#: Run ON the node under the finger: focus the field it belongs to, clicking nothing, so a
#: long press follows no link and presses no button. Whether that field has focus then. A
#: field that had none gets its caret at the end. *id* names the field for a later paste.
_FOCUS_JS = """function (id) {
  const e = this.nodeType === 1 ? this : this.parentElement;
  if (!e) return false;
  const label = e.closest('label');
  let field = e.closest('input,textarea') || (label && label.control) || null;
  if (!field && e.isContentEditable) {
    field = e;
    while (field.parentElement && field.parentElement.isContentEditable) field = field.parentElement;
  }
  if (!field || field.disabled) return false;
  const root = field.getRootNode();
  if (root.activeElement !== field) {
    field.focus({ preventScroll: true });
    try { field.setSelectionRange(field.value.length, field.value.length); } catch (_) {}
  }
  // A read-only field has the focus for Copy and Select all, and takes no paste.
  if (root.activeElement !== field || field.readOnly) return false;
  globalThis.kcField = { id, field };
  return true;
}"""

_SCROLLED_JS = "[visualViewport.pageLeft, visualViewport.pageTop]"

#: How many frames of other origins may sit inside each other under one point.
_MAX_FRAME_DEPTH = 4


async def _child_worlds(
    relay: Relay, session_id: str, frames: Any
) -> AsyncIterator[tuple[PageProbe, int]]:
    """An isolated world of every frame under the tab's own document."""
    sessions = [session_id]
    if frames is not None:
        sessions += [sid for _frame_id, sid, _parent in frames.all_sessions()]
    for sid in sessions:
        probe = PageProbe(relay, sid)
        try:
            tree = (await probe._send("Page.getFrameTree", {})).get("frameTree") or {}
        except AskError:
            continue  # a frame that went away meanwhile
        # The tab's own document was asked first; a frame's own session starts at the frame.
        todo = list(tree.get("childFrames") or []) if sid == session_id else [tree]
        while todo:
            node = todo.pop(0)
            todo.extend(node.get("childFrames") or [])
            try:
                yield probe, await probe.world(str((node.get("frame") or {}).get("id") or ""))
            except AskError:
                continue


async def _where_focus_is(
    relay: Relay, session_id: str, frames: Any, expression: str
) -> dict[str, Any] | None:
    """Run *expression* in the document that holds focus.

    Its answer, ``{"frame": True}`` when focus is in a frame that could not be asked, or
    ``None`` when the page could not be.
    """
    probe = PageProbe(relay, session_id)
    try:
        root_id, _loader, _origin = await probe.top_frame()
        value = await probe.evaluate(await probe.world(root_id), expression, wait=True)
    except AskError:
        return None  # never reported in full: it could quote the text
    if not isinstance(value, dict):
        return None
    if value.get("frame") is not True:
        return value
    inner = await focused_in_frames(relay, session_id, frames, expression)
    return value if inner is None else inner


async def paste(
    relay: Relay, session_id: str, text: str, frames: Any = None, *, into: str = ""
) -> bool:
    """Paste *text* where focus is, as a clipboard paste would. ``False``: nothing there takes it.

    *into*: the id :func:`focus_at` gave the field it is meant for, and no other gets it. A page that could not be asked, or whose focus is in a frame that could not be (one of
    them is being replaced), gets nothing: the text was meant for the document the person saw.
    """
    call = f"{_PASTE_JS}({json.dumps(text)}, {json.dumps(into)})"
    found = await _where_focus_is(relay, session_id, frames, call)
    return found is not None and found.get("done") is True


async def selected_text(
    relay: Relay, session_id: str, frames: Any = None, *, cutting: bool = False
) -> tuple[str, str]:
    """``(text, id)`` of what is selected where focus is; ``("", "")`` for nothing, and always
    ``("", "masked")`` in a secret field: the page must not have the copy key for it either.
    ``("", "too_long")`` past ``MAX_COPY_CHARS``. *cutting*: the id is what :func:`cut` takes;
    a copy gets none, and the page keeps nothing of it.

    Raises ``LookupError`` when it cannot be read, which is not the same as nothing: a cut
    must not go ahead on it.
    """
    found = await _where_focus_is(
        relay, session_id, frames, f"{_SELECTION_JS}({json.dumps(cutting)})"
    )
    text = found.get("text") if found is not None else None
    if found is None or not isinstance(text, str):
        raise LookupError("selection_unreadable")
    return text, str(found.get("id") or "")


async def cut(relay: Relay, session_id: str, selection: str, frames: Any = None) -> bool:
    """Delete the selection :func:`selected_text` named, if it is still the one selected.

    While its text was on the way to the person's clipboard, the page or a second view of
    it may have moved the caret or selected something else. ``False`` then: nothing is deleted.
    """
    found = await _where_focus_is(relay, session_id, frames, f"{_CUT_JS}({json.dumps(selection)})")
    return found is not None and found.get("cut") is True


async def focused_in_frames(relay: Relay, session_id: str, frames: Any, expression: str) -> Any:
    """*expression*'s value in the frame of another origin that holds focus, or ``None``."""
    async for probe, ctx in _child_worlds(relay, session_id, frames):
        try:
            value = await probe.evaluate(
                ctx, f"document.hasFocus() ? {expression} : null", wait=True
            )
        except AskError:
            continue
        # A frame around the focused one has focus too, and answers ``frame`` itself.
        if (
            isinstance(value, dict)
            and value.get("frame") is not True
            and value.get("kind") != "frame"
        ):
            return value
    return None


async def _child_session(probe: PageProbe, node: int, frames: Any) -> str:
    """The session of the frame *node* holds, when that frame runs in its own process."""
    described = (await probe._send("DOM.describeNode", {"backendNodeId": node})).get("node") or {}
    frame_id = described.get("frameId")
    if frames is None or described.get("nodeName") not in ("IFRAME", "FRAME"):
        return ""
    return next((sid for fid, sid, _parent in frames.all_sessions() if fid == frame_id), "")


async def focus_at(
    relay: Relay, session_id: str, x: float, y: float, frames: Any = None, *, name: str = ""
) -> bool:
    """Focus the field at viewport point (*x*, *y*), in whichever frame it is. Clicks nothing.

    Whether that field has focus now. The card offers Paste only then: with focus still
    somewhere else, the text would go to a field the person is not pointing at. *name* is
    what a paste names the field by.
    """
    probe = PageProbe(relay, session_id)
    try:
        for _ in range(_MAX_FRAME_DEPTH):
            root_id, _loader, _origin = await probe.top_frame()
            ctx = await probe.world(root_id)
            # The hit test counts from the top of the document.
            left, top = await probe.evaluate(ctx, _SCROLLED_JS)
            hit = await probe._send(
                "DOM.getNodeForLocation", {"x": int(x + left), "y": int(y + top)}
            )
            node, frame_id = hit.get("backendNodeId"), hit.get("frameId")
            if not isinstance(node, int):
                return False
            child = await _child_session(probe, node, frames)
            if not child:
                inner = ctx
                if isinstance(frame_id, str) and frame_id and frame_id != root_id:
                    inner = await probe.world(frame_id)
                took = await probe.call(node, inner, _FOCUS_JS, name) is True
                # A page that scrolled meanwhile had another field under the point.
                return took and await probe.evaluate(ctx, _SCROLLED_JS) == [left, top]
            inside = PageProbe(relay, child)
            child_root, _loader, _origin = await inside.top_frame()
            w, h = await inside.evaluate(
                await inside.world(child_root), "[window.innerWidth, window.innerHeight]"
            )
            # Refuses a frame drawn scaled or turned: the point would be another field's.
            left, top = await probe.content_origin(node, w, h)
            x, y = x - left, y - top
            probe = inside
    except (AskError, KeyError, IndexError, TypeError, ValueError):
        return False
    return False


__all__ = [
    "cut",
    "focus_at",
    "focused_in_frames",
    "paste",
    "selected_text",
]
