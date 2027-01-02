"""The slots of closed shadow roots, for the page walker.

What stands in a slot is part of what is around that slot, and no script can ask for a slot in
a closed root: the walker would take a field in one for a field with nothing around it. So
:func:`closed_slot_calls` asks the browser and leaves the roots in the walker's
isolated world, where ``snapshot_walker.js`` (``readSlotted``) reads them. The tab's own top
document goes through the helper worker, which imports nothing from ``kiro_crew`` and keeps an
equal copy of it (``test/test_browser_closed_slots.py``); a cross-origin frame goes through
:func:`learn`, on the gateway's own session. A component that the page makes between these
calls and the read is found right after it, and then the page is read again (:data:`READS`), until a read has none after it.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Generator
from typing import Any

#: What :func:`closed_slot_calls` yields, is sent and returns.
SlotCalls = Generator[tuple[str, dict[str, Any]], Any, bool]
#: The walker methods that only read: one is asked again where a closed root came meanwhile.
READS = re.compile(r"(snapshot|read|observe|glance|cells|locate|pick|textPresent)\(")
#: How often at most. A page that has a new closed root each time gives no answer.
REREADS = 4
#: How many slots a script finds, the roots it was handed before included, and how many texts
#: that write one (a component's own source), which the browser's search finds as well. A root
#: whose document a frame has left is dropped: it stays connected to that document.
SLOTS_SEEN_JS = """(() => {
  let n = 0; const seen = new Set(), known = window[Symbol.for("kc.closed")] || new Set();
  const walk = (root) => {
    if (!root || ![9, 11].includes(root.nodeType) || seen.has(root)) return;
    seen.add(root); n += root.querySelectorAll("slot").length;
    const words = document.createNodeIterator(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_COMMENT);
    for (let it = words.nextNode(); it; it = words.nextNode()) if (/<slot>/i.test(it.data)) n++;
    for (const el of root.querySelectorAll("*")) {
      walk(el.shadowRoot);
      if (/^(iframe|frame|object|embed)$/i.test(el.localName)) try { walk(el.contentDocument); } catch (e) {}
    }
  };
  walk(document);
  for (const root of known) if (root.isConnected && root.ownerDocument.defaultView) walk(root); else known.delete(root);
  return n;
})()"""
#: Keeps the roots it is given under a symbol, which no page element's name can shadow.
KEEP_ROOTS_JS = """function (...roots) {
  const key = Symbol.for("kc.closed"), kept = window[key] = window[key] || new Set(), had = kept.size;
  for (const root of roots) kept.add(root);
  return kept.size - had;
}"""


def closed_slot_calls(context: int) -> SlotCalls:
    """The browser calls that leave each closed shadow root with a slot in it in the walker's
    world *context*, as ``(method, params)``; each is sent its reply, or thrown its error. The
    whole document, slow on a large page, is read only where the browser's own search, which goes
    into closed roots, finds a slot that no script reaches. Returns whether a root is new."""
    found = None
    try:
        yield "DOM.enable", {}
        search = yield "DOM.performSearch", {"query": "<slot>"}
        found = search["resultCount"]
        yield "DOM.discardSearchResults", {"searchId": search["searchId"]}
    except Exception:  # noqa: BLE001 - another reader turned the domain off: read it all
        pass
    if found != 0:
        ask = {"expression": SLOTS_SEEN_JS, "contextId": context, "returnByValue": True}
        seen = yield "Runtime.evaluate", ask
        if found is None or (seen.get("result") or {}).get("value") != found:
            found = yield "DOM.getDocument", {"depth": -1, "pierce": True}
    if not isinstance(found, dict):
        return False
    try:  # only after that read, which ended each node id of the session's other users anyway
        yield "DOM.disable", {}
    except Exception:  # noqa: BLE001 - already off
        pass
    roots, pending = list[Any](), [found["root"]]
    while pending:
        node = pending.pop()
        inner = node.get("contentDocument")
        pending += [*(node.get("children") or []), *([inner] if inner else [])]
        for root in node.get("shadowRoots") or []:
            pending.append(root)
            own = list(root.get("children") or [])
            for kid in own:  # grows: the root's own tree, and the open roots in it
                opened = [r for r in kid.get("shadowRoots") or [] if r["shadowRootType"] == "open"]
                own += [n for at in (kid, *opened) for n in at.get("children") or []]
            slots = [k for k in own if k["nodeName"].upper() == "SLOT"]
            if slots and root.get("shadowRootType") == "closed":
                roots.append(root.get("backendNodeId"))
    held = []
    for node_id in roots:
        where = {"backendNodeId": node_id, "executionContextId": context}
        try:
            got = yield "DOM.resolveNode", {**where, "objectGroup": "kc-closed"}
            held.append({"objectId": got["object"]["objectId"]})
        except Exception:  # noqa: BLE001 - it left the page, or is another site's
            continue
    new, keep = 0, {"functionDeclaration": KEEP_ROOTS_JS, "returnByValue": True}
    for at in range(0, len(held), 500):  # the daemon takes 64 KiB in one request
        part = {**held[at], **keep, "arguments": held[at : at + 500]}
        new += (yield "Runtime.callFunctionOn", part)["result"]["value"]
    yield "Runtime.releaseObjectGroup", {"objectGroup": "kc-closed"}
    return new > 0


async def learn(send: Callable[[str, dict[str, Any]], Awaitable[Any]], context: int) -> bool:
    """Run :func:`closed_slot_calls` through *send*, one session's ``(method, params)``."""
    calls = closed_slot_calls(context)
    try:
        step = next(calls)
        while True:
            try:
                reply = await send(*step)
            except Exception as exc:  # noqa: BLE001 - the steps say which error ends them
                step = calls.throw(exc)
            else:
                step = calls.send(reply)
    except StopIteration as done:
        return bool(done.value)
