"""The helper worker: Harness's own helpers, one at a time, over JSON lines.

Run BY THE VENV'S INTERPRETER (``<prefix>/bin/python -I <this file>``), never imported
by the gateway: the gateway's Python carries no ``browser_harness`` package unless its
runtime bundles the harness, and this file has no ``kiro_crew`` import for the same
reason in reverse. ``-I`` keeps the script's own directory off ``sys.path``, so
``import browser_harness`` below resolves to the package in the venv (installed from
the lock or copied from the runtime), never to the ``kiro_crew.browser_harness``
directory this file happens to live in.

Protocol, one JSON object per line each way:

* request ``{"id": n, "helper": "<name>", "kwargs": {...}}`` -- run one allowlisted
  helper with those keyword arguments;
* request ``{"id": n, "ping": true}`` -- liveness;
* reply ``{"id": n, "ok": true, "result": <json>}`` or
  ``{"id": n, "ok": false, "error": "<text>"}``.

The allowlist is the whole surface: ``run.py``, Harness's MCP server and the
agent-helper loader are not reachable through it. ``js`` runs the gateway's own
accessibility walker and, with ``cdp`` and ``http_get``, the agent's ``js``, ``cdp``
and ``http_get`` ops (``browser_harness.raw_ops``). The supervisor checks the same
list before it sends (``supervisor.HELPERS``); this copy is what holds if anything
else ever reaches the pipe.
"""

from __future__ import annotations

import base64
import contextlib
import functools
import gzip
import ipaddress
import json
import re
import socket
import sys
import time
import traceback
import urllib.error
import urllib.request
from itertools import takewhile
from typing import Any, Callable, Generator

#: Helper name -> (helpers.py function, accepted keyword arguments). A name starting
#: with ``_local_`` is a function in THIS file, built from Harness's ``cdp`` primitive
#: (the mouse moves Harness has no helper for) or, for ``http_get``, from urllib.
_ALLOWLIST: dict[str, tuple[str, tuple[str, ...]]] = {
    "goto": ("_local_goto", ("url",)),
    "click": ("_local_click", ("x", "y", "button", "clicks")),
    "mouse_move": ("_local_mouse_move", ("x", "y")),
    "drag": ("_local_drag", ("x", "y", "to_x", "to_y", "path")),
    "type_text": ("type_text", ("text",)),
    "fill_input": ("fill_input", ("selector", "text", "clear_first")),
    "dispatch_key": ("dispatch_key", ("selector", "key", "event")),
    "press_key": ("press_key", ("key", "modifiers")),
    "scroll": ("scroll", ("x", "y", "dy", "dx")),
    "screenshot": ("capture_screenshot", ("path", "full", "max_dim")),
    "screenshot_clip": (
        "_local_screenshot_clip",
        ("path", "x", "y", "width", "height", "max_dim", "magnify"),
    ),
    "page_info": ("page_info", ()),
    "dialog": ("_local_dialog", ("action", "text")),
    "wait_for_load": ("wait_for_load", ("timeout",)),
    "wait_for_element": ("wait_for_element", ("selector", "timeout", "visible")),
    "wait_for_network_idle": ("wait_for_network_idle", ("timeout", "idle_ms")),
    "new_tab": ("new_tab", ("url",)),
    "switch_tab": ("switch_tab", ("target", "activate")),
    "list_tabs": ("list_tabs", ("include_chrome",)),
    "close_tab": ("_local_close_tab", ("target",)),
    "current_tab": ("current_tab", ()),
    "js": ("js", ("expression", "target_id")),
    "cdp": ("_local_cdp", ("method", "params")),
    "http_get": ("_local_http_get", ("url", "headers", "timeout", "addresses")),
    "js_isolated": ("_local_js_isolated", ("expression",)),
    "frame_owner_count": ("_local_frame_owner_count", ("coverable",)),
    "closed_secret_count": ("_local_closed_secret_count", ()),
    "page_clock": ("_local_page_clock", ("state",)),
    "set_files": ("_local_set_files", ("expression", "files", "judged")),
    "chooser_files": ("_local_chooser_files", ("x", "y", "files", "opened")),
    "drop_files": ("_local_drop_files", ("x", "y", "files", "judged")),
    "landing_url": ("_local_landing_url", ("points", "ref", "frame", "scrolls")),
}

#: The world :func:`_local_js_isolated` evaluates in: the top frame's own isolated
#: world, where page script cannot replace the DOM functions the walker reads with.
#: The walker keeps its refs there, and the gateway's stream session reaches the same
#: world by this name (``frames.TOP_WALKER_WORLD``, kept equal by a test).
_GUARD_WORLD = "kirocrew_guard_walker"
#: The world the walker keeps a cross-origin frame's refs in (``frames.WALKER_WORLD``,
#: kept equal by a test).
_FRAME_WORLD = "kirocrew_frame_walker"

#: Longest error text sent back; a Python traceback can be pages.
_ERROR_CAP = 4000

#: Longest reply line written to the gateway. The gateway reads with a stream limit
#: of ``supervisor.WORKER_LINE_LIMIT`` (8 MiB) and treats an over-limit line as a
#: protocol failure; a result that would serialise past this cap is replaced by an
#: error reply of a few hundred bytes instead, so the pipe never desynchronises.
#: The walker caps what it returns (nodes, console text) far below this.
REPLY_CAP_BYTES = 4 * 1024 * 1024
#: Most body bytes one ``http_get`` reads. JSON-escaped at its worst (six bytes a
#: character) it still fits :data:`REPLY_CAP_BYTES`.
HTTP_BODY_CAP_BYTES = 512 * 1024
#: How long ``goto`` waits for the daemon's ``Page.navigate`` reply. Harness's
#: ``goto_url`` uses its 5 s default for every CDP call, which reports a slow page
#: that renders a moment later as a failed navigate. Only ``goto`` gets this wait;
#: every other helper keeps Harness's default. It stays inside the supervisor's helper
#: round trip (``supervisor.CALL_TIMEOUT_SECS``) and the navigate op's budget
#: (``budgets.SLOW_OP_TIMEOUT_S``). A sign-in re-open bounds its whole navigate,
#: this wait plus the commit wait, by ``budgets.SIGN_IN_NAV_S``.
NAVIGATE_RESPONSE_TIMEOUT_S = 10.0


def _local_goto(helpers: Any, url: str) -> Any:
    """Harness ``goto_url``'s ``Page.navigate``, with :data:`NAVIGATE_RESPONSE_TIMEOUT_S`.

    ``goto_url``'s optional domain-skills listing is left out: the gateway reads only
    ``errorText`` from the reply.
    """
    return helpers.cdp("Page.navigate", url=url, _response_timeout=NAVIGATE_RESPONSE_TIMEOUT_S)


def _local_close_tab(helpers: Any, target: str) -> None:
    """Close the tab *target*: a page the gateway listed as the chat's, its own or a
    popup the chat never switched to.

    Harness's ``close_tab`` closes only a tab its caller has switched to, so a popup
    the chat opened and never drove would be refused; ``Target.closeTarget`` closes it
    and the daemon forgets the tab when the browser reports it destroyed.
    """
    helpers.cdp("Target.closeTarget", targetId=target)


def _local_mouse_move(helpers: Any, x: float, y: float) -> dict[str, float]:
    """Move the pointer to a viewport point (hover) on the daemon's current tab."""
    helpers.cdp("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    return {"x": x, "y": y}


def _local_cdp(helpers: Any, method: str, params: dict[str, Any] | None = None) -> Any:
    """Harness ``cdp(method, **params)`` on the daemon's current tab.

    A param named like one of the helper's own arguments would be taken as that
    argument (a ``session_id`` would move the command to another tab), so it is refused.
    """
    params = dict(params or {})
    taken = {"session_id", "_response_timeout"} & set(params)
    if taken:
        raise ValueError(f"cdp: params may not carry {sorted(taken)}")
    return helpers.cdp(method, **params)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


#: ``host_vet``'s inward answers, kept equal by a test: NAT64's prefix, ``0.0.0.0/8``
#: and the cloud metadata addresses outside the link-local ranges.
_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")
_THIS_NETWORK = ipaddress.IPv4Network("0.0.0.0/8")
_METADATA = frozenset(
    ipaddress.ip_address(a)
    for a in (
        "fd00:ec2::254",
        "fd00:ec2::23",
        "100.100.100.200",
        "fd20:ce::254",
        "168.63.129.16",
        "192.0.0.192",
    )
)


def _answer_is_inward(address: str) -> bool:
    """``host_vet._answer_is_inward``, kept equal by a test."""
    try:
        ip: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(
            address.strip("[]").split("%", 1)[0]
        )
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in _NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip in _METADATA:
        return True
    if isinstance(ip, ipaddress.IPv4Address):
        return ip in _THIS_NETWORK or ip.is_loopback or ip.is_link_local
    return ip.is_loopback or ip.is_unspecified


class _InwardAnswer(OSError):
    """This process's own lookup of a name answered an address the gateway refuses."""


def _checked_answers(host: str) -> list[str]:
    """*host*'s addresses from one lookup here, when none of them is inward.

    For a name the gateway could not resolve: the same rule its own answers meet,
    with an IPv6 scope kept as its interface index.
    """
    answers = []
    for *_, sockaddr in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM):
        address, scope = str(sockaddr[0]), sockaddr[3] if len(sockaddr) >= 4 else 0
        answers.append(f"{address}%{scope}" if scope and "%" not in address else address)
    if any(_answer_is_inward(a) for a in answers):
        raise _InwardAnswer(f"{host} resolved to an address http_get does not open")
    return list(dict.fromkeys(answers))


def _pinned_connect(addresses: list[str]) -> Callable[..., socket.socket]:
    """``HTTPConnection._create_connection`` dialing only *addresses*, in order.

    With none (the gateway's lookup failed), the host is looked up here once and
    only its checked answers are dialed (:func:`_checked_answers`).
    """

    def connect(address: tuple[str, int], *args: Any, **kwargs: Any) -> socket.socket:
        last: OSError = OSError(f"{address[0]} did not resolve to an approved address")
        for ip in addresses or _checked_answers(address[0]):
            try:
                return socket.create_connection((ip, address[1]), *args, **kwargs)
            except OSError as exc:
                last = exc
        raise last

    return connect


class _PinnedOpen:
    """A handler whose DIRECT connection goes only to the addresses the gateway approved.

    The gateway resolved the URL's host name and vetted every answer; dialing those
    addresses, not the name, keeps a second lookup from landing somewhere else. With
    none approved, the connection makes its own one lookup and checks it. The
    TLS name check still uses the host name. The direct connection, its ``Host``
    header and its TLS name carry only the URL's host (and port), never its user and
    password (a caller's own ``Host`` is kept). A request through a proxy
    (``HTTP(S)_PROXY``) is left alone: the proxy, not this process, reaches the host.
    """

    addresses: list[str] = []

    def do_open(self, http_class: Any, req: Any, **kwargs: Any) -> Any:
        if not (req.has_proxy() or req._tunnel_host):
            req.host = req.host.rpartition("@")[2]
            if "Host" not in req.headers:
                req.add_unredirected_header("Host", req.host)
            http_class = functools.partial(_pinned_conn, http_class, self.addresses)
        return super().do_open(http_class, req, **kwargs)  # type: ignore[misc]


def _pinned_conn(base: Any, addresses: list[str], host: str, **kwargs: Any) -> Any:
    conn = base(host, **kwargs)
    conn._create_connection = _pinned_connect(addresses)
    return conn


class _PinnedHTTP(_PinnedOpen, urllib.request.HTTPHandler):
    pass


class _PinnedHTTPS(_PinnedOpen, urllib.request.HTTPSHandler):
    pass


def _local_http_get(
    helpers: Any,
    url: str,
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
    addresses: list[str] | None = None,
) -> Any:
    """Harness ``http_get``'s plain urllib GET, without following a redirect.

    The gateway judges only the URL it was asked for, so a redirect is answered as
    ``{"status", "location"}`` and the next hop is a new call that is judged and
    asked again. At most :data:`HTTP_BODY_CAP_BYTES` of the body are read (after
    gzip), so a huge response cannot fill this process; the gateway cuts far below
    that. Harness's hosted fetch proxy is not used. *addresses*, when given, are the
    only ones a direct connection may dial (:class:`_PinnedOpen`); an empty list
    means the gateway could not resolve the name, so a direct connection dials only
    this process's own answers, and an inward one is answered ``{"inward": true}``
    for the gateway to refuse.
    """
    del helpers
    h = {"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"}
    h.update(headers or {})
    pinned: list[Any] = []
    if addresses is not None:
        for handler in (_PinnedHTTP(), _PinnedHTTPS()):
            handler.addresses = [str(a) for a in addresses]
            pinned.append(handler)
    opener = urllib.request.build_opener(_NoRedirect, *pinned)
    try:
        with opener.open(urllib.request.Request(url, headers=h), timeout=timeout) as r:
            body: Any = r
            if r.headers.get("Content-Encoding") == "gzip":
                body = gzip.GzipFile(fileobj=r)
            data = body.read(HTTP_BODY_CAP_BYTES)
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            location = exc.headers.get("Location", "")
            exc.close()
            return {"status": exc.code, "location": location}
        raise
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, _InwardAnswer):
            return {"inward": True}
        raise
    return data.decode("utf-8", errors="replace")


#: ``buttons`` bit for each ``button`` (the DOM MouseEvent.buttons mask).
_BUTTON_BITS = {"left": 1, "right": 2, "middle": 4, "back": 8, "forward": 16}


def _local_click(
    helpers: Any, x: float, y: float, button: str = "left", clicks: int = 1
) -> dict[str, Any]:
    """Click a viewport point the way a real pointer does: move there first, then
    press and release, with ``buttons`` set while the button is down.

    A press with no move before it reaches the page at a point the pointer never
    entered: editors that place the caret from their own pointer tracking (Word
    on the web) keep the caret where it was, so the keys that follow land
    elsewhere or nowhere. A double click repeats the press/release pair with a
    rising ``clickCount``, as Chrome does for a real one.
    """
    bit = _BUTTON_BITS.get(button, 0)
    helpers.cdp("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    for count in range(1, max(1, int(clicks)) + 1):
        helpers.cdp(
            "Input.dispatchMouseEvent",
            type="mousePressed",
            x=x,
            y=y,
            button=button,
            buttons=bit,
            clickCount=count,
        )
        helpers.cdp(
            "Input.dispatchMouseEvent",
            type="mouseReleased",
            x=x,
            y=y,
            button=button,
            buttons=0,
            clickCount=count,
        )
    return {"x": x, "y": y, "button": button, "clicks": clicks}


def _local_drag(
    helpers: Any,
    x: float,
    y: float,
    to_x: float,
    to_y: float,
    path: list[tuple[float, float]] | None = None,
) -> dict[str, Any]:
    """Press at one point, move in a few steps, release at another (drag and drop). The
    steps are *path* when given: the points the gateway judged, sent as they are."""
    helpers.cdp("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    helpers.cdp(
        "Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1
    )
    steps = 8
    for px, py in path or [
        (x + (to_x - x) * i / steps, y + (to_y - y) * i / steps) for i in range(1, steps + 1)
    ]:
        helpers.cdp("Input.dispatchMouseEvent", type="mouseMoved", x=px, y=py, button="left")
    helpers.cdp(
        "Input.dispatchMouseEvent",
        type="mouseReleased",
        x=to_x,
        y=to_y,
        button="left",
        clickCount=1,
    )
    return {"from": [x, y], "to": [to_x, to_y]}


def _local_dialog(
    helpers: Any, action: str | None = None, text: str | None = None
) -> dict[str, Any]:
    """Read the tab's open JavaScript dialog and, given an *action*, answer it.

    Harness's daemon records the dialog the page opened (``page_info`` returns it
    in place of the page's size while it is open). ``accept`` sends *text* to a
    prompt; ``dismiss`` never does. With no dialog open nothing is sent.
    """
    if action not in (None, "accept", "dismiss"):
        raise ValueError("dialog action must be accept or dismiss")
    info = helpers.page_info()
    pending = info.get("dialog") if isinstance(info, dict) else None
    if not isinstance(pending, dict):
        return {"dialog": None}
    if action is None:
        return {"dialog": pending}
    params: dict[str, Any] = {"accept": action == "accept"}
    if action == "accept" and text is not None:
        params["promptText"] = text
    helpers.cdp("Page.handleJavaScriptDialog", **params)
    return {"dialog": pending, "answered": action}


#: ``page_clock`` states: hold the page's timers and animation frames, let them run
#: again, or let them run and stop holding the page at all.
_CLOCK_STATES = ("hold", "run", "release")
#: The page callbacks a hold stops at: each one pauses the page's script at its
#: first statement, so nothing the page schedules runs until ``run``.
_HELD_CALLBACKS = (
    "requestAnimationFrame.callback",
    "setTimeout.callback",
    "setInterval.callback",
)


def _local_screenshot_clip(
    helpers: Any,
    path: str,
    x: float,
    y: float,
    width: float,
    height: float,
    max_dim: int,
    magnify: float,
) -> dict[str, Any]:
    """Write a PNG of one box of the page: an element, or a region to read up close.

    *x*, *y*, *width*, *height* are CSS pixels from the top left of the visible
    page (the pixels a click uses). The image is scaled so its longest side is at
    most *max_dim* device pixels, and is magnified past one-to-one by at most
    *magnify* (1 keeps an element at its own size).
    """
    metrics = helpers.cdp("Page.getLayoutMetrics")
    view = metrics.get("cssVisualViewport") or metrics.get("visualViewport") or {}
    scale_now = helpers.cdp(
        "Runtime.evaluate", expression="window.devicePixelRatio", returnByValue=True
    )
    ratio = (scale_now.get("result") or {}).get("value")
    ratio = float(ratio) if isinstance(ratio, (int, float)) and ratio > 0 else 1.0
    scale = min(magnify, max_dim / (max(width, height) * ratio))
    shot = helpers.cdp(
        "Page.captureScreenshot",
        format="png",
        captureBeyondViewport=True,
        fromSurface=True,
        clip={
            "x": x + float(view.get("pageX") or 0),
            "y": y + float(view.get("pageY") or 0),
            "width": width,
            "height": height,
            "scale": scale,
        },
    )
    data = shot.get("data") if isinstance(shot, dict) else None
    if not isinstance(data, str) or not data:
        raise RuntimeError("screenshot_clip: the browser returned no image")
    with open(path, "wb") as handle:
        handle.write(base64.b64decode(data))
    return {"path": path, "scale": scale}


def _local_page_clock(helpers: Any, state: str) -> dict[str, str]:
    """Hold or run the tab's timers and animation frames: ``reflex`` ``virtual_time``.

    A break on the page's next timer or animation-frame callback, not CDP virtual
    time: Chromium's virtual-time policy cannot be handed back (``advance`` then
    fast-forwards an idle page and ``pause`` leaves it, navigation included,
    frozen). And not a bare ``Debugger.pause``: on an idle page that lands in the
    next script to run, which is the gateway's own walker call, and the call never
    returns. While held, the walker still reads the page (its call is not a
    callback); input is not delivered, so the loop runs before it acts.
    """
    if state not in _CLOCK_STATES:
        raise ValueError(f"page_clock state must be one of {_CLOCK_STATES}")
    if state == "hold":
        helpers.cdp("Debugger.enable")
        for name in _HELD_CALLBACKS:
            helpers.cdp("EventBreakpoints.setInstrumentationBreakpoint", eventName=name)
        return {"state": state}
    for name in _HELD_CALLBACKS:
        helpers.cdp("EventBreakpoints.removeInstrumentationBreakpoint", eventName=name)
    try:
        helpers.cdp("Debugger.resume")
    except Exception:  # noqa: BLE001 - not paused (the page had no callback due): nothing to resume
        pass
    if state == "release":
        helpers.cdp("Debugger.disable")
    return {"state": state}


#: These and :func:`closed_slot_calls` are those of ``closed_slots``, kept equal by a test.
SlotCalls = Generator[tuple[str, dict[str, Any]], Any, bool]
READS = re.compile(r"(snapshot|read|observe|glance|cells|locate|pick|textPresent)\(")
REREADS = 4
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


def _learn_closed_slots(helpers: Any, context: int) -> bool:
    """Run :func:`closed_slot_calls` on the tab, before the walker reads it."""
    calls = closed_slot_calls(context)
    try:
        method, params = next(calls)
        while True:
            try:
                reply = helpers.cdp(method, **params)
            except Exception as exc:  # noqa: BLE001 - the steps say which error ends them
                method, params = calls.throw(exc)
            else:
                method, params = calls.send(reply)
    except StopIteration as done:
        return bool(done.value)


def _local_js_isolated(helpers: Any, expression: str) -> Any:
    """Evaluate *expression* in an isolated world of the current tab's top frame.

    The walker and the guards' counts run here: a page that replaces a DOM function in its own
    world cannot change what they see in this one. Any step that does not give a value raises,
    so the gateway's guard fails closed instead of reading an empty answer as zero.
    """
    context = _isolated_context(helpers, "js_isolated")
    _learn_closed_slots(helpers, context)
    ask = {"expression": expression, "contextId": context, "returnByValue": True}
    out = helpers.cdp("Runtime.evaluate", **ask)
    # The method follows the walker itself: its source and the arguments name others.
    left = REREADS if READS.match(expression.partition("})().")[2]) else 0
    while left and _learn_closed_slots(helpers, context):
        out, left = helpers.cdp("Runtime.evaluate", **ask), left - 1
        if not left:
            raise RuntimeError("js_isolated: the page keeps changing")
    if out.get("exceptionDetails"):
        raise RuntimeError("js_isolated: the expression threw")
    return (out.get("result") or {}).get("value")


def _local_set_files(
    helpers: Any, expression: str, files: Any, judged: list[str] | None = None
) -> dict[str, Any]:
    """Set one ``<input type=file>`` to *files* (1 to :data:`_MAX_FILES` gateway-staged paths).

    *expression* is the walker's ``fileInput(ref, true)``, evaluated in the same
    isolated world as :func:`_local_js_isolated` (where the refs live); it gives the
    element only when it is a visible, enabled file input, else ``null``, and then
    nothing is set (``{"ok": false}``). ``DOM.setFileInputFiles`` on that node fires
    the page's own ``input`` and ``change`` events.

    A folder field (``webkitdirectory``) is filled by the browser listing the staged
    folder, which the full Chrome build does only for the active tab, and Harness
    opens its tabs in the background: the tab is brought to the front first. The
    browser's own ``input`` event on the field, noted by a listener in this world, must
    fire within :data:`_FOLDER_WAIT_S`, else ``folder_field_unsupported``; ``files`` is
    not read, since the page's ``change`` handler may clear it. A flag read that fails
    because a new document replaced the page after the set (the page acted on the
    files, as one that submits on its own ``change`` does) counts as filled.
    """
    _check_files(files, "set_files")
    out = helpers.cdp(
        "Runtime.evaluate",
        expression=expression,
        contextId=_isolated_context(helpers, "set_files"),
        returnByValue=False,
    )
    if out.get("exceptionDetails"):
        raise RuntimeError("set_files: the expression threw")
    found = out.get("result") or {}
    object_id = found.get("objectId")
    if found.get("subtype") != "node" or not isinstance(object_id, str):
        return {"ok": False}
    try:
        folder = _node_value(helpers, object_id, "this.webkitdirectory") is True
        if folder:
            _node_value(helpers, object_id, _ARM_FOLDER_INPUT)
            helpers.cdp("Page.bringToFront")
            loader = _top_loader(helpers)
        if judged is not None and not _field_matches(helpers, object_id, judged):
            return {"ok": False}
        helpers.cdp("DOM.setFileInputFiles", files=files, objectId=object_id)
        if folder:
            deadline = time.monotonic() + _FOLDER_WAIT_S
            while True:
                try:
                    if _node_value(helpers, object_id, f"this.{_FOLDER_INPUT_FLAG}") is True:
                        break
                except Exception:
                    # The world went with its document: filled only when a new document
                    # replaced the page after the set, as a page submitting on change does.
                    if loader is None or _top_loader(helpers) in (None, loader):
                        raise
                    break
                if time.monotonic() >= deadline:
                    return {"ok": False, "code": "folder_field_unsupported"}
                time.sleep(_POLL_S)
    finally:
        try:
            if judged is not None:
                helpers.cdp("Runtime.releaseObjectGroup", objectGroup=_LANDING_OBJECTS)
            helpers.cdp("Runtime.releaseObject", objectId=object_id)
        except Exception:  # noqa: BLE001 - the page dropped it already: nothing to free
            pass
    return {"ok": True}


def _node_value(helpers: Any, object_id: str, value: str) -> Any:
    """*value* (an expression over ``this``) read on the node *object_id*, in its own world."""
    out = helpers.cdp(
        "Runtime.callFunctionOn",
        objectId=object_id,
        functionDeclaration=f"function() {{ return {value}; }}",
        returnByValue=True,
    )
    return (out.get("result") or {}).get("value")


def _top_loader(helpers: Any) -> str | None:
    """The ``loaderId`` of the tab's top frame, which a new document there replaces."""
    tree = helpers.cdp("Page.getFrameTree").get("frameTree") or {}
    loader = (tree.get("frame") or {}).get("loaderId")
    return loader if isinstance(loader, str) and loader else None


#: Most paths one helper call hands the browser; the gateway's ``upload``
#: (``UPLOAD_MAX_TREE_FILES``) is the same, kept equal by a test.
_MAX_FILES = 100
#: How long a click is given to open a file chooser before ``no_chooser``.
_CHOOSER_WAIT_S = 3.0
#: How long the browser is given to list a staged folder into a folder field.
_FOLDER_WAIT_S = 3.0
#: Set on the folder field's wrapper in the walker's world by the browser's own next
#: ``input`` event (``isTrusted``: one the page makes is ignored), seen in capture on the
#: field's root (its document or shadow root, where ``target`` is still the field) before
#: a page listener on the field can stop it; reset on every call, since that world is
#: reused across calls.
_FOLDER_INPUT_FLAG = "__kcFolderInput"
_ARM_FOLDER_INPUT = (
    f"(this.{_FOLDER_INPUT_FLAG} = false, ((n, r) => r.addEventListener('input', "
    f"function noted(e) {{ if (e.isTrusted && e.target === n) {{ n.{_FOLDER_INPUT_FLAG} = true; "
    f"r.removeEventListener('input', noted, true); }} }}, true))(this, this.getRootNode()))"
)
_POLL_S = 0.05


def _check_files(files: Any, who: str) -> None:
    if not (
        isinstance(files, list)
        and 1 <= len(files) <= _MAX_FILES
        and all(isinstance(f, str) and f for f in files)
    ):
        raise ValueError(f"{who} takes 1 to {_MAX_FILES} file paths")


def _chooser_opened(helpers: Any) -> dict[str, Any]:
    """The first ``Page.fileChooserOpened`` buffered since the last read, or ``{}``.

    Harness's daemon keeps the page's events in one buffer that every read empties;
    the gateway reads no other event from it, so the ones read past here are dropped.
    """
    for event in helpers.drain_events() or []:
        if isinstance(event, dict) and event.get("method") == "Page.fileChooserOpened":
            params = event.get("params")
            return params if isinstance(params, dict) else {}
    return {}


def _own_frame(helpers: Any, frame_id: str) -> bool:
    """Whether *frame_id* is this tab's top frame or a frame of the top frame's origin.

    A chooser opened in a frame from another origin (the click landed on an iframe
    inside the ref) would give a third party the files; a frame that runs in its own
    process is not in this tree at all. The tree also names this tab's frames only,
    so a chooser another tab opened never answers here.
    """
    tree = helpers.cdp("Page.getFrameTree").get("frameTree") or {}
    top = tree.get("frame") or {}
    origin = top.get("securityOrigin")
    stack = [tree]
    while stack:
        node = stack.pop()
        frame = node.get("frame") or {}
        if frame.get("id") == frame_id:
            return bool(origin) and frame.get("securityOrigin") == origin
        stack.extend(node.get("childFrames") or [])
    return False


#: Element names that draw another document: a drop on one lands in that page.
_FRAME_NODES = frozenset({"IFRAME", "FRAME", "OBJECT", "EMBED", "PORTAL", "FENCEDFRAME"})


def _local_drop_files(
    helpers: Any, x: float, y: float, files: Any, judged: list[str] | None = None
) -> dict[str, Any]:
    """Drop *files* (gateway-staged paths) at ``(x, y)``, pressing nothing.

    The browser is told a drag carrying those files entered, moved over and dropped
    there, so a drop zone with no ``<input type=file>`` gets them in its ``drop``
    event's ``dataTransfer`` (a staged folder arrives as a folder entry). A point
    over a frame, or inside one, is ``frame_refused``: the drop would land in that
    frame's page.
    """
    _check_files(files, "drop_files")
    # One point for the check and the drop, so they cannot land a pixel apart.
    x, y = int(x), int(y)
    # The browser's own hit test, through every shadow root (a closed one too): the
    # node must be in the tab's top frame and not itself an embedded document. It
    # honours ``pointer-events: none`` as the drop does, so an overlay that lets the
    # drop through to a frame below cannot stand in for it.
    tree = helpers.cdp("Page.getFrameTree").get("frameTree") or {}
    top = (tree.get("frame") or {}).get("id")
    data = {"items": [], "files": files, "dragOperationsMask": 1}
    try:
        for kind in ("dragEnter", "dragOver", "drop"):
            # Again before each event: the page's own drag handlers run in between and
            # can put a frame under the point.
            if not top or not _drop_point_is_top(helpers, top, x, y, judged):
                if kind != "dragEnter":
                    helpers.cdp(
                        "Input.dispatchDragEvent",
                        type="dragCancel",
                        x=x,
                        y=y,
                        data={**data, "files": []},
                    )
                return {"ok": False, "code": "frame_refused"}
            helpers.cdp("Input.dispatchDragEvent", type=kind, x=x, y=y, data=data)
        return {"ok": True}
    finally:
        if judged is not None:
            _free_landing(helpers)  # only now: nothing comes between a last look and its event


def _drop_point_is_top(helpers: Any, top: str, x: int, y: int, judged: list[str] | None) -> bool:
    """Whether the node the browser hits at ``(x, y)`` is in frame *top* and not a frame."""
    try:
        guard = None
        if judged is not None:
            # Held before it is compared: a handle names one document, as a world's number does not.
            page = _in_world(helpers, None, top, _GUARD_WORLD, "document", by_value=False)
            guard = (page["objectId"], judged[0])
            if not _same_document(helpers, top, judged):
                return False
        frame, node, _x, _y = _hit(helpers, None, top, x, y, guard=guard)
    except Exception:  # the judged document or the node went away before dispatch
        if judged is None:
            raise
        return False
    return frame == top and _node_name(node) not in _FRAME_NODES


#: Where the view starts in its document, scrolled or zoomed by a pinch, and its size: of
#: a frame its whole box, of the tab what a pinch leaves in view.
_VIEW_JS = (
    "[visualViewport.pageLeft, visualViewport.pageTop,"
    " innerWidth / visualViewport.scale, innerHeight / visualViewport.scale]"
)


def _node_name(node: dict[str, Any]) -> str:
    return str(node.get("nodeName") or "").upper()


def _hit(
    helpers: Any,
    sid: str | None,
    root: str,
    x: float,
    y: float,
    part: tuple[float, float] | None = None,
    guard: tuple[str, str] | None = None,
) -> tuple[str, dict[str, Any], float, float]:
    """The frame and the node the browser hits at a point of the view of *root*, session
    *sid*'s root frame (``None``: the tab's), and that point: ``x``, ``y``, or *part* of the
    view's size. No frame for a point outside the view, or in a page that is never at rest.

    The hit test counts from the top of the document, so it is asked again when the page
    scrolled meanwhile: it answered for another place. With *guard*, a held document and the
    address it was judged at, the last call says both: the view, and where that document is.
    """
    for _ in range(_HIT_TRIES):
        view = _in_world(helpers, sid, root, _GUARD_WORLD, _VIEW_JS)["value"]
        from_left, from_top, width, height = view
        if part is not None:
            x, y = part[0] * width, part[1] * height
        if not (0 <= x < width and 0 <= y < height):
            return "", {}, x, y
        try:
            hit = helpers.cdp(
                "DOM.getNodeForLocation",
                session_id=sid,
                x=int(x + from_left),
                y=int(y + from_top),
                includeUserAgentShadowDOM=True,
                ignorePointerEventsNone=False,
            )
        except Exception as exc:
            # A frame that just loaded has no box for its page until it is first drawn.
            if "No node found" not in str(exc):
                raise
        else:
            stable = (
                guard is not None
                or _in_world(helpers, sid, root, _GUARD_WORLD, _VIEW_JS)["value"] == view
            )
            if stable:
                node = helpers.cdp(
                    "DOM.describeNode", session_id=sid, backendNodeId=hit.get("backendNodeId")
                )
                if guard is not None:
                    reply = helpers.cdp(
                        "Runtime.callFunctionOn",
                        session_id=sid,
                        objectId=guard[0],
                        functionDeclaration=f"function () {{ return [{_VIEW_JS},"
                        " this.defaultView.location.href]; }",
                        returnByValue=True,
                    )
                    if reply.get("exceptionDetails"):
                        return "", {}, x, y
                    last, url = reply["result"]["value"]
                    if _page_of(url) != _page_of(guard[1]):
                        return "", {}, x, y
                    stable = last == view
                if stable:
                    return str(hit.get("frameId") or ""), node.get("node") or {}, x, y
        time.sleep(_POLL_S)
    return "", {}, x, y


#: The call this worker runs now. It marks each attach (``kcCall``), so that the gateway's relay
#: detaches the session when this worker is stopped before it does (``CdpRelay.end_call``).
_CALL: dict[str, Any] = {"id": None}


def _world(helpers: Any, sid: str | None, frame: str, name: str) -> int:
    made = helpers.cdp("Page.createIsolatedWorld", session_id=sid, frameId=frame, worldName=name)
    return int(made["executionContextId"])


def _in_world(
    helpers: Any, sid: str | None, frame: str, world: str, expression: str, by_value: bool = True
) -> dict[str, Any]:
    """*expression* in the isolated *world* of *frame*, a frame of session *sid*'s process."""
    out = helpers.cdp(
        "Runtime.evaluate",
        session_id=sid,
        expression=expression,
        contextId=_world(helpers, sid, frame, world),
        returnByValue=by_value,
        objectGroup=_LANDING_OBJECTS,
    )
    if out.get("exceptionDetails"):
        raise RuntimeError("the frame could not be read")
    return out.get("result") or {}


#: How often a point is asked for, :data:`_POLL_S` apart, while the page is not at rest.
_HIT_TRIES = 10
#: Most frames, one in another and each in a process of its own, followed to a point.
_LANDING_DEPTH = 16
#: What has no address of its own but that of the page around it: a document that page
#: wrote, and the browser's own PDF viewer.
_NO_ADDRESS = ("about:", "chrome-extension://mhjfbmdgcfjbbpaeojofohoefgiehjai/")


def _addresses(
    helpers: Any, sid: str | None, around: str, loaders: dict[str, str] | None = None
) -> tuple[str, dict[str, str]]:
    """The root frame of session *sid*, and the address each frame of its process answers
    for; *around* is that of the document its root frame stands in."""
    tree = helpers.cdp("Page.getFrameTree", session_id=sid)["frameTree"]
    out: dict[str, str] = {}
    pending = [(tree, around)]
    while pending:
        node, held_by = pending.pop()
        url = str(node["frame"].get("url") or "")
        if held_by and (not url or url.startswith(_NO_ADDRESS)):
            url = held_by
        if loaders is not None:
            loaders[node["frame"]["id"]] = str(node["frame"].get("loaderId") or "")
        out[node["frame"]["id"]] = url
        pending += [(kid, url) for kid in node.get("childFrames") or []]
    return tree["frame"]["id"], out


#: What Chrome says of a frame, or its page, that went away while it was looked at.
_GONE = (
    "No target with given id",
    "No frame for given id",
    "Session with given id",
    "Cannot find context with specified id",
    "Could not compute box model",
    "No node with given id",
)


def _while_there(look: Any, *args: Any) -> Any:
    """What *look* finds, or ``None`` when what it looks at went away meanwhile. Any other
    failure is raised: nothing can be told then."""
    try:
        return look(*args)
    except Exception as exc:
        if not any(said in str(exc) for said in _GONE):
            raise
        return None


#: The remote objects one :func:`_local_landing_url` call makes, let go of together.
_LANDING_OBJECTS = "kirocrew_landing"


def _free_landing(helpers: Any) -> None:
    """Let go of them. The page can be gone by then, which changes nothing of what was done."""
    with contextlib.suppress(Exception):
        helpers.cdp("Runtime.releaseObjectGroup", objectGroup=_LANDING_OBJECTS)


def _local_landing_url(
    helpers: Any,
    points: list[tuple[float, float]] | None = None,
    ref: str = "",
    frame: str = "",
    scrolls: bool = False,
) -> list[list[str]] | None:
    """The address, frame id and loader id of each document that input lands in.

    At a point of the view: the document the browser's own hit test ends in, through closed
    shadow roots and into frames of other processes, each asked in a session of its own.
    Three empty strings when no page can be named. With *scrolls* the documents
    around it follow: a wheel can move any of them.
    For a *ref* of the walker (in the child *frame* that gave it): the page the element
    shows, if any, the one it stands in and all around that, since each moves when the
    element is brought into view; ``None`` when no page holds it. The browser names each
    frame, so an ``object`` that shows an image is part of its page. Raises when it cannot
    be told, and then the gateway sends nothing; what went away meanwhile has no address,
    or is a ref nobody has.
    """
    #: Each process entered, by the frame at its root: its session and its addresses.
    entered: dict[str, tuple[str, dict[str, str]]] = {}
    #: The place in the page around that holds each.
    around_of: dict[str, tuple[str, str]] = {}
    loaders: dict[str, str] = {}
    now: dict[str, dict[str, str]] = {}

    def enter(target: str, around: str, held_at: tuple[str, str]) -> Any:
        if target not in entered:
            made = helpers.cdp(
                "Target.attachToTarget", targetId=target, flatten=True, kcCall=_CALL["id"]
            )
            entered[target], around_of[target] = (made["sessionId"], {}), held_at
            entered[target] = made["sessionId"], _addresses(helpers, made["sessionId"], around)[1]
        return entered[target]

    def address(process: str, holder: str) -> str:
        """The address of the frame *holder* of *process*, read once all were found; ``""``
        when that frame, or the process it was in, is gone since."""
        if process not in now:
            sid, around = (
                (entered[process][0], address(*around_of[process])) if process else (None, "")
            )
            # In a page that is gone, a document it wrote has no address either.
            read = (
                _while_there(_addresses, helpers, sid, around, loaders)
                if around or not process
                else None
            )
            now[process] = read[1] if read else {}
        return now[process].get(holder, "")

    def outwards(place: tuple[str, str]) -> list[tuple[str, str]]:
        """The frames around the frame *place*, the nearest first."""
        out, at = [], _around(helpers, place, entered, around_of)
        while at:
            out.append(at)
            at = _around(helpers, at, entered, around_of)
        return out

    def row(place: tuple[str, str] | None) -> list[str]:
        if place and (url := address(*place)) and (loader := loaders.get(place[1])):
            return [url, place[1], loader]
        return ["", "", ""]

    def by_ref() -> list[list[str]] | None:
        found = _ref_landing(helpers, ref, frame, top, tab, enter)
        urls = [row(at) for at in [*found, *outwards(found[-1])]] if found else []
        return urls if urls and all(at[0] for at in urls) else None

    def by_point(x: float, y: float) -> list[tuple[str, str]] | None:
        hit = _landing(helpers, x, y, top, tab, enter)
        return [hit, *(outwards(hit) if scrolls else [])] if hit else None

    try:
        top, tab = _addresses(helpers, None, "")
        if ref:
            return _while_there(by_ref)  # type: ignore[no-any-return]
        ways = [_while_there(by_point, float(x), float(y)) or [None] for x, y in points or ()]
        # A frame can have moved on since the first look: what was found has the address of now.
        return [row(place) for way in ways for place in way]
    finally:
        with contextlib.suppress(Exception):  # the tab went away, and its objects too
            if ref:
                helpers.cdp("Runtime.releaseObjectGroup", objectGroup=_LANDING_OBJECTS)
        for opened, _known in entered.values():
            with contextlib.suppress(Exception):  # the frame went away, and its session too
                helpers.cdp("Target.detachFromTarget", sessionId=opened)


def _landing(
    helpers: Any, at_x: float, at_y: float, root: str, known: dict[str, str], enter: Any
) -> tuple[str, str] | None:
    """The innermost frame hit at a point of the tab's view, after the process it is in (that
    process's root frame, ``""`` for the tab's); ``None`` when no page can be named there."""
    sid: str | None = None
    process = ""
    part: tuple[float, float] | None = None
    for _ in range(_LANDING_DEPTH):
        holder, node, at_x, at_y = _hit(helpers, sid, root, at_x, at_y, part)
        if not holder:
            return None  # outside the view, or not at rest
        inner = str(node.get("frameId") or "")
        if _node_name(node) in _FRAME_NODES - _FRAME_OWNERS:
            return None  # a kind of frame that has no page to ask here
        # A frame of this process is hit through; its own element is hit at its border.
        if _node_name(node) not in _FRAME_OWNERS or not inner or inner in known:
            return process, holder
        corners = helpers.cdp(
            "DOM.getBoxModel", session_id=sid, backendNodeId=node["backendNodeId"]
        )["model"]["content"]
        if not _is_flat(corners):
            return None  # drawn in perspective: no telling where in it the point is
        part = _part_of_box(corners, at_x, at_y)
        if part is None:
            return process, holder
        sid, known = enter(inner, known.get(holder, ""), (process, holder))
        root = process = inner
    return None  # more frames, one in another, than are followed


def _around(
    helpers: Any, at: tuple[str, str], entered: dict[str, Any], around_of: dict[str, Any]
) -> tuple[str, str] | None:
    """The frame around the frame *at*, each as :func:`_landing` names one; ``None``: the tab's."""
    process, frame = at
    if process == frame:
        return around_of[process]  # type: ignore[no-any-return]
    sid = entered[process][0] if process else None
    pending = [helpers.cdp("Page.getFrameTree", session_id=sid)["frameTree"]]
    while pending:
        node = pending.pop()
        for kid in node.get("childFrames") or []:
            if kid["frame"]["id"] == frame:
                return process, str(node["frame"]["id"])
            pending.append(kid)
    return None


def _ref_landing(
    helpers: Any, ref: str, frame: str, top: str, known: dict[str, str], enter: Any
) -> list[tuple[str, str]] | None:
    """The frame that *ref*'s element shows, if any, and the one it stands in, each as
    :func:`_landing` names one; ``None``: gone."""
    sid: str | None = None
    process = ""
    if frame and frame not in known:
        # What the page around it wrote has that page's address, which need not be the tab's.
        # The browser names the parent; no page script has a part in it.
        parent = helpers.cdp("Target.getTargetInfo", targetId=frame)["targetInfo"]["parentFrameId"]
        sid, known = enter(frame, known.get(parent, ""), ("", parent))
        process = frame
    element = _in_world(
        helpers,
        sid,
        frame or top,
        _FRAME_WORLD if frame else _GUARD_WORLD,
        f"[(window.__kcRefs || new Map()).get({json.dumps(ref)})].find((e) => e && e.isConnected)",
        by_value=False,
    ).get("objectId")
    stands = _standing_frame(helpers, sid, element)[0] if element else ""
    if not stands:
        return None
    node = helpers.cdp("DOM.describeNode", session_id=sid, objectId=element)["node"]
    shown = str(node.get("frameId") or "") if _node_name(node) in _FRAME_OWNERS else ""
    if not shown:
        return [(process, stands)]
    if shown in known:
        return [(process, shown), (process, stands)]
    enter(shown, known.get(stands, ""), (process, stands))
    return [(shown, shown), (process, stands)]


def _standing_frame(helpers: Any, sid: str | None, element: str) -> tuple[str, str]:
    """The frame and the document element that names it (both empty when gone)."""
    out = helpers.cdp(
        "Runtime.callFunctionOn",
        session_id=sid,
        objectId=element,
        objectGroup=_LANDING_OBJECTS,
        # As its own class reads it: a form's control can hide the form's member.
        functionDeclaration="function () { return Object.getOwnPropertyDescriptor("
        "Node.prototype, 'ownerDocument').get.call(this).documentElement; }",
    )
    page = (out.get("result") or {}).get("objectId")
    if not page:
        return "", ""
    node = helpers.cdp("DOM.describeNode", session_id=sid, objectId=page)["node"]
    return str(node.get("frameId") or ""), page


def _is_flat(corners: list[float]) -> bool:
    """Whether the four corners are those of a box with an area, scaled or turned at most."""
    ax, ay, bx, by, cx, cy, dx, dy = corners
    if abs(bx + dx - ax - cx) > 1 or abs(by + dy - ay - cy) > 1:
        return False
    return abs((bx - ax) * (dy - ay) - (by - ay) * (dx - ax)) > 0


def _part_of_box(corners: list[float], x: float, y: float) -> tuple[float, float] | None:
    """Where in the box the point is, each side as 0 to 1; ``None`` outside, on its border."""
    ax, ay, bx, by, _cx, _cy, dx, dy = corners
    ux, uy, vx, vy = bx - ax, by - ay, dx - ax, dy - ay
    area = ux * vy - uy * vx
    u = ((x - ax) * vy - (y - ay) * vx) / area
    v = ((y - ay) * ux - (x - ax) * uy) / area
    return (u, v) if 0 <= u < 1 and 0 <= v < 1 else None


def _local_chooser_files(
    helpers: Any,
    x: float = 0,
    y: float = 0,
    files: Any = None,
    opened: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Click at ``(x, y)`` and answer the file chooser it opens with *files*.

    File-chooser interception is on only for this call: the chooser never shows
    (on the person's own Chrome it would be a native dialog nobody answers), and the
    browser names the input it was opened for, hidden or not even in the document,
    which then gets the files. ``no_chooser`` when the click opened none within
    :data:`_CHOOSER_WAIT_S`; ``not_multiple`` for several files on a single-file
    chooser; nothing is set then.

    With no *files* nothing is set either: the answer is what opened, with the address of
    the page its input is in, for the gateway to judge. That answer comes back as *opened*
    with the files, which go to that input, with no click, while it is in that frame and the
    page there has that origin and path.
    """
    if opened is not None:
        _check_files(files, "chooser_files")
        # The page can have put the input in another of its documents since: the address
        # of the one it is in now has to be the one that was judged.
        try:
            world = _world(helpers, None, opened["frame"], _GUARD_WORLD)
            held = helpers.cdp(
                "DOM.resolveNode",
                backendNodeId=opened["node"],
                executionContextId=world,
                objectGroup=_LANDING_OBJECTS,
            )
            field = held["object"]["objectId"]
        except Exception:  # the node or its frame went away
            field = ""
        try:
            judged = [opened["address"], opened["frame"], opened["loader"]]
            if not field or not _field_matches(helpers, field, judged):
                return {"ok": False, "code": "frame_refused"}
            helpers.cdp("DOM.setFileInputFiles", files=files, objectId=field)
            return {"ok": True, "mode": opened["mode"]}
        finally:
            _free_landing(helpers)
    if files is not None:
        _check_files(files, "chooser_files")
    helpers.cdp("Page.setInterceptFileChooserDialog", enabled=True)
    try:
        helpers.drain_events()
        helpers.click_at_xy(x, y)
        chooser: dict[str, Any] = {}
        deadline = time.monotonic() + _CHOOSER_WAIT_S
        while True:
            chooser = _chooser_opened(helpers)
            if chooser or time.monotonic() >= deadline:
                break
            time.sleep(_POLL_S)
        node = chooser.get("backendNodeId")
        if not isinstance(node, int) or isinstance(node, bool):
            return {"ok": False, "code": "no_chooser"}
        mode = str(chooser.get("mode") or "")
        frame = str(chooser.get("frameId") or "")
        if not _own_frame(helpers, frame):
            return {"ok": False, "code": "frame_refused"}
        if files is None:
            loaders: dict[str, str] = {}
            address = _addresses(helpers, None, "", loaders)[1].get(frame, "")
            what = {"node": node, "frame": frame, "address": address, "mode": mode}
            what["loader"] = loaders.get(frame, "")
            return {"ok": True, "opened": what}
        if len(files) > 1 and mode != "selectMultiple":
            return {"ok": False, "code": "not_multiple", "mode": mode}
        helpers.cdp("DOM.setFileInputFiles", files=files, backendNodeId=node)
        return {"ok": True, "mode": mode}
    finally:
        try:
            helpers.cdp("Page.setInterceptFileChooserDialog", enabled=False)
        except Exception:  # noqa: BLE001 - the tab went away: nothing left to intercept
            pass


#: The same text as ``frames._FIELD_ADDRESS``: this module runs in the helper's own process.
_FIELD_ADDRESS = """function (root) {
    const doc = Object.getOwnPropertyDescriptor(Node.prototype, 'ownerDocument').get.call(this);
    let view = doc.defaultView;
    if (!view || doc.documentElement !== root) return null;
    while (view.location.protocol === 'about:' && view !== view.parent) view = view.parent;
    return view.location.href;
}"""


def _field_matches(helpers: Any, field: str, judged: list[str]) -> bool:
    """Whether the held *field* is in the *judged* document: its frame and loader, then, in one
    last call, that it is still in that document and the page's address."""
    try:
        owner, root = _standing_frame(helpers, None, field)
        if not _same_document(helpers, owner, judged):
            return False
        out = helpers.cdp(
            "Runtime.callFunctionOn",
            objectId=field,
            functionDeclaration=_FIELD_ADDRESS,
            arguments=[{"objectId": root}],
            returnByValue=True,
        )
        url = out.get("result", {}).get("value")
        return (
            not out.get("exceptionDetails")
            and isinstance(url, str)
            and _page_of(url) == _page_of(judged[0])
        )
    except Exception:  # the document or its view could not be read
        return False


def _same_document(helpers: Any, stands: str, judged: list[str]) -> bool:
    url, frame, loader = judged
    if not (stands == frame and frame and url and loader):
        return False
    loaders: dict[str, str] = {}
    now = _addresses(helpers, None, "", loaders)[1].get(stands, "")
    return loaders.get(stands) == loader and _page_of(now) == _page_of(url)


def _page_of(url: str) -> str:
    return url.partition("#")[0].partition("?")[0]


def _isolated_context(helpers: Any, who: str) -> int:
    """The execution context of the walker's isolated world in the tab's top frame."""
    tree = helpers.cdp("Page.getFrameTree")
    frame_id = ((tree.get("frameTree") or {}).get("frame") or {}).get("id")
    if not isinstance(frame_id, str) or not frame_id:
        raise RuntimeError(f"{who}: the tab has no top frame")
    made = helpers.cdp(
        "Page.createIsolatedWorld",
        frameId=frame_id,
        worldName=_GUARD_WORLD,
        grantUniveralAccess=False,
    )
    context_id = made.get("executionContextId")
    if not isinstance(context_id, int) or isinstance(context_id, bool):
        raise RuntimeError(f"{who}: no isolated world was created")
    return context_id


def _pierced_document(helpers: Any, who: str) -> dict[str, Any]:
    """The tab's whole DOM as the browser sees it (``DOM.getDocument`` with ``pierce``).

    Read by the browser, not by page script, so closed shadow roots are included,
    and so is the owner element of a frame that runs out of process. The DOM
    domain is turned off again afterwards, so the session is not sent mutation
    events for the rest of its life. Raises when there is no document.
    """
    try:
        reply = helpers.cdp("DOM.getDocument", depth=-1, pierce=True)
    finally:
        try:
            helpers.cdp("DOM.disable")
        except Exception:  # noqa: BLE001 - already off: nothing to undo
            pass
    root = reply.get("root") if isinstance(reply, dict) else None
    if not isinstance(root, dict):
        raise RuntimeError(f"{who}: the tab has no document")
    return root


def _walk_dom(root: dict[str, Any], who: str) -> Any:
    """Every node under *root* with whether it sits inside a closed shadow root.

    Descends into children, shadow roots and documents the browser hands back
    inline. Raises on any malformed node, so a guard built on it fails closed.
    """
    pending: list[tuple[Any, bool]] = [(root, False)]
    while pending:
        node, closed = pending.pop()
        if not isinstance(node, dict) or not isinstance(node.get("nodeName"), str):
            raise RuntimeError(f"{who}: malformed node")
        yield node, closed
        kids = node.get("children")
        if kids is not None:
            if not isinstance(kids, list):
                raise RuntimeError(f"{who}: malformed node")
            pending.extend((k, closed) for k in reversed(kids))
        roots = node.get("shadowRoots")
        if roots is not None:
            if not isinstance(roots, list):
                raise RuntimeError(f"{who}: malformed node")
            for r in roots:
                inner = closed or (isinstance(r, dict) and r.get("shadowRootType") == "closed")
                pending.append((r, inner))
        doc = node.get("contentDocument")
        if doc is not None:
            pending.append((doc, closed))


def _local_frame_owner_count(helpers: Any, coverable: bool = False) -> int:
    """How many ``iframe``/``frame``/``object``/``embed`` elements the tab's DOM holds.

    Counted from :func:`_pierced_document`, so an element in a closed shadow root
    is counted, and so is one whose frame runs out of process (the frame tree of
    this session would miss that one). *coverable*: raises when a style set on one of them
    could lose to the page's (:func:`_component_styles_a_frame`).
    """
    root = _pierced_document(helpers, "frame_owner_count")
    if coverable and _component_styles_a_frame(root):
        raise RuntimeError("frame_owner_count: not every frame can be hidden for certain")
    return sum(
        1
        for node, _closed in _walk_dom(root, "frame_owner_count")
        if node["nodeName"].upper() in _FRAME_OWNERS
    )


def _component_styles_a_frame(root: dict[str, Any]) -> bool:
    """Whether a frame's element is handed to a component, or a closed shadow root is above it.

    The style sheet of a component wins over the own ``!important`` style of an element put
    into it, and what a closed root draws of the elements under it nobody can ask.
    """
    pending: list[tuple[dict[str, Any], bool]] = [(root, False)]
    while pending:
        node, closed = pending.pop()
        roots, kids = node.get("shadowRoots") or [], node.get("children") or []
        kinds = {r.get("shadowRootType") for r in roots} - {"user-agent"}
        closed = closed or "closed" in kinds
        if (closed or kinds) and any(k["nodeName"].upper() in _FRAME_OWNERS for k in kids):
            return True
        inner = node.get("contentDocument")
        pending += [(n, closed) for n in (*roots, *kids, *([inner] if inner else []))]
    return False


def _local_closed_secret_count(helpers: Any) -> int:
    """How many secret-looking fields sit inside closed shadow roots.

    Page-world and isolated-world walks cannot enter a closed root, so a password,
    one-time-code or quick-ask field there is invisible to the screenshot guards
    and the replay mask. Counted from the browser's own DOM by the walker's own
    rule (:func:`_secret_attrs`), whether or not the field holds a value (the DOM
    gives attributes, not the live value), so the guard refuses rather than passes.
    A frame owner in a closed root with no document handed back inline runs out of
    process: nothing here looked inside it, so it counts as one secret field.
    """
    root = _pierced_document(helpers, "closed_secret_count")
    nodes = list(_walk_dom(root, "closed_secret_count"))
    named = _shell_fields(nodes)
    found = {
        id(node)
        for node, closed in nodes
        if (named.get(id(node)) and not _typed_box(node))
        or (closed and (_secret_attrs(node) or _uninspected_frame(node)))
    }
    return len(found | _boxed_secrets(nodes, named))


def _uninspected_frame(node: dict[str, Any]) -> bool:
    """Whether *node* owns a document the browser did not hand back inline."""
    return node["nodeName"].upper() in _FRAME_OWNERS and node.get("contentDocument") is None


def _attributes(node: dict[str, Any]) -> dict[str, str]:
    flat = node.get("attributes") or []
    if not isinstance(flat, list):
        raise RuntimeError("closed_secret_count: malformed node")
    return {str(flat[i]).lower(): str(flat[i + 1]) for i in range(0, len(flat) - 1, 2)}


def _secret_name(attrs: dict[str, str]) -> bool:
    auto = attrs.get("autocomplete", "").lower()
    if any(word in auto.split() for word in _SECRET_AUTOCOMPLETE):
        return True
    named = "|".join((attrs.get("name", ""), attrs.get("id", ""), attrs.get("autocomplete", "")))
    return bool(_SECRET_NAME_RE.search(named) or _SECRET_NAME_RE.search(_split_camel(named)))


def _secret_attrs(node: dict[str, Any]) -> bool:
    """Whether a DOM node is a field the walker's ``secretNamed`` names a secret."""
    tag = node["nodeName"].upper()
    if tag not in ("INPUT", "TEXTAREA"):
        return False
    attrs = _attributes(node)
    # Only an input has a type: a page can write the attribute on a textarea too.
    kind = attrs.get("type", "").lower() if tag == "INPUT" else ""
    if kind == "password" or "data-kc-asked" in attrs:
        return True
    return kind not in _NO_VALUE_TYPES and _secret_name(attrs)


def _role(node: dict[str, Any]) -> str:
    """The role in use: ``role`` can list several, and the first one known here counts."""
    roles = _attributes(node).get("role", "").lower().split()
    return next((r for r in roles if r in _KNOWN_ROLES), (roles or [""])[0])


def _typed_box(node: dict[str, Any]) -> bool:
    """``dom_census._typed_box``, kept equal by a test."""
    attrs = _attributes(node)
    if node["nodeName"].upper() in ("INPUT", "TEXTAREA", "SELECT"):
        return False
    return _edited(attrs) or not _FIELD_ROLES.isdisjoint(attrs.get("role", "").lower().split())


def _listed(node: dict[str, Any]) -> bool:
    """Whether *node* is a list to choose from or a choice in one."""
    return (_role(node) or node["nodeName"].lower()) in ("listbox", "option")


def _chosen(node: dict[str, Any]) -> bool:
    attrs = _attributes(node)
    said = {attrs.get(key, "").lower() for key in ("aria-selected", "aria-checked")}
    native = node["nodeName"].upper() == "OPTION" and "selected" in attrs
    return native or bool(said - {"", "false", "undefined"})


def _edited(attrs: dict[str, str]) -> bool:
    return attrs.get("contenteditable", "no").lower() in ("", "true", "plaintext-only")


def _nameless(node: dict[str, Any]) -> bool:
    """Whether a person types into *node* and it has no name of its own, or takes one letter."""
    attrs, tag = _attributes(node), node["nodeName"].upper()
    native = tag in ("INPUT", "TEXTAREA")
    kinds = ("hidden", *_NO_VALUE_TYPES) if tag == "INPUT" else ()
    if attrs.get("type", "").lower() in kinds or not (native or _typed_box(node)):
        return False
    # A number as HTML reads one: "01" and " 1" are 1.
    length = attrs.get("maxlength", "").strip(" \t\n\f\r").removeprefix("+")
    digits = takewhile("0123456789".__contains__, length)
    if "".join(digits).lstrip("0") == "1":
        return True
    if not native and _role(node) == "listbox":
        return False
    empty = _EMPTY_NAMES if native else ("",)
    named = any(attrs.get(k, "").strip().lower() not in empty for k in ("name", "id"))
    return not named and attrs.get("autocomplete", "").strip().lower() in ("", "on", "off")


def _below(node: dict[str, Any], by_id: dict[Any, dict[str, Any]]) -> list[dict[str, Any]]:
    """``dom_census._below``, kept equal by a test."""
    given = [by_id.get(d.get("backendNodeId")) for d in node.get("distributedNodes") or []]
    roots = node.get("shadowRoots") or []
    slots = given or any(root.get("shadowRootType") != "user-agent" for root in roots)
    return [*([] if slots else node.get("children") or []), *roots, *filter(None, given)]


def _shell_fields(nodes: list[tuple[dict[str, Any], bool]]) -> dict[int, bool]:
    """``dom_census._shell_fields``, kept equal by a test."""
    by_id = {node.get("backendNodeId"): node for node, _ in nodes}
    closed, out = {id(node) for node, inside in nodes if inside}, dict[int, bool]()
    above: dict[int, list[dict[str, Any]]] = {}
    for node, _ in nodes:
        for kid in _below(node, by_id):
            above.setdefault(id(kid), []).append(node)
    for field, _ in nodes:
        seen: set[int] = set()
        pending = [field] if _nameless(field) else []
        while pending:
            for node in above.get(id(pending.pop()), []):
                if id(node) in seen:
                    continue
                seen.add(id(node))
                pending.append(node)
                named = "-" in node["nodeName"] and _secret_name(_attributes(node))
                if named:
                    hidden = id(field) in closed or id(node) in closed
                    out[id(field)] = hidden or out.get(id(field), False)
    return out


def _part(node: dict[str, Any]) -> str:
    """What *node* is in a box: a filled ``field``, a ``text``, what to look ``into``, a ``select``, or nothing."""
    tag = node["nodeName"].upper()
    if tag == "#TEXT":
        return "text" if _DRAWN_RE.search(str(node.get("nodeValue") or "")) else ""
    if tag in ("INPUT", "TEXTAREA", *_FRAME_OWNERS):
        kind = _attributes(node).get("type", "").lower() if tag == "INPUT" else ""
        return "" if kind in ("hidden", *_NO_VALUE_TYPES) else "field"
    if tag == "SELECT":
        return "select"
    # An option can show its label, and not the text in it.
    if tag == "OPTION" and _DRAWN_RE.search(_attributes(node).get("label", "")):
        return "text"
    return "" if tag in ("SCRIPT", "STYLE", "TEMPLATE") else "into"


#: How many nodes the boxes of one page are followed through. A page can name one part from
#: anywhere, so without an end it could hold the gateway; past it, each box counts as filled.
LOOKS = 200_000


def _boxed_secrets(nodes: list[tuple[dict[str, Any], bool]], named: dict[int, bool]) -> set[int]:
    """``dom_census._boxed_secrets``, kept equal by a test."""
    by_id = {node.get("backendNodeId"): node for node, _ in nodes}
    closed, out = {id(node) for node, inside in nodes if inside}, set[int]()
    edits, ids, roots_of = set[int](), dict[Any, dict[str, Any]](), dict[int, int]()
    if not closed:
        return out
    native = set[int]()  # what stands in a native `select`
    for node, _ in nodes:  # what is around a node comes before it
        if node["nodeName"].upper() == "SELECT" or id(node) in native:
            native.update(id(n) for n in node.get("children") or [])
        attrs, inside = _attributes(node), id(node) in edits
        edits.discard(id(node))
        if _edited(attrs) or (inside and attrs.get("contenteditable", "").lower() != "false"):
            held = [node, *(node.get("children") or []), *(node.get("shadowRoots") or [])]
            edits.update(id(n) for n in held)
        # An id names the first that has it, in its own document or root alone.
        top_id = roots_of.setdefault(id(node), id(node))
        roots_of.update((id(n), top_id) for n in node.get("children") or [])
        ids.setdefault((top_id, attrs.get("id")), node)
    roots = [root for node, _ in nodes for root in node.get("shadowRoots") or []]
    built = [root for root in roots if root.get("shadowRootType") == "user-agent"]
    inner = {id(node) for root in built for node, _ in _walk_dom(root, "closed_secret_count")}
    # Each node is read once: many boxes can lead to one that holds very much.
    part = {id(node): _part(node) for node, _ in nodes}
    lists = {id(node) for node, _ in nodes if _listed(node)}
    # Each option of a `select` counts as taken: the browser picks one by itself, a person or a
    # script another, and the DOM tree tells of neither.
    picked = {id(node) for node, _ in nodes if _chosen(node)}
    picked |= {id(n) for n, _ in nodes if id(n) in native and n["nodeName"].upper() == "OPTION"}
    links = dict[int, list[list[dict[str, Any]]]]()
    for node, _ in nodes:
        attrs = _attributes(node)
        said = [attrs.get(f"aria-{k}", "") for k in ("owns", "activedescendant", "controls")]
        found = [[(roots_of[id(node)], n) for n in dict.fromkeys(s.split())] for s in said]
        links[id(node)] = [[ids[key] for key in keys if key in ids] for keys in found]
    looks = 0
    for box, _ in nodes:
        secret = id(box) in named or _secret_name(_attributes(box))
        if not secret or id(box) in inner or not _typed_box(box):
            continue
        blind = id(box) in closed or named.get(id(box), False)
        typed = id(box) in edits or _role(box) not in ("combobox", "listbox")
        # How a node is met: 0 in the box, 1 as a part it names, 2 as one only offered, in a
        # list there or by what it controls. What is chosen or active is a part (`boxTexts`).
        seen, pending = [set[int]() for _ in range(3)], [(box, 0)]
        while pending and looks < LOOKS:
            at, how = pending.pop()
            if id(at) in seen[how] or at.get("shadowRootType") == "user-agent":
                continue
            seen[how].add(id(at))
            hidden, what = blind or id(at) in closed, "into" if at is box else part[id(at)]
            if what == "field" and hidden and how < 2:
                out.add(id(at))
            elif what == "text" and hidden and typed and how < 2:
                out.add(id(box))
            owned, active, controlled = links[id(at)]
            into = what == "into" or (what == "select" and how)
            met = [(n, how) for n in _below(at, by_id)] if into else []
            met += [(n, how or 1) for n in owned] + [(n, 2) for n in controlled if how < 2]
            looks += len(met) + len(active)
            pending += [(n, 1) for n in active]
            for n, by in met:
                offered = 2 if by and id(n) in lists else by
                pending.append((n, min(by, 1) if id(n) in picked else offered))
        if looks >= LOOKS:
            out.add(id(box))
    return out


_FRAME_OWNERS = frozenset({"IFRAME", "FRAME", "OBJECT", "EMBED"})
#: ``autocomplete`` tokens that name a secret (the replay mask's rule).
_SECRET_AUTOCOMPLETE = ("current-password", "new-password", "one-time-code", "cc-csc")
#: Input types that are only pressed or ticked (the walker's ``NO_VALUE_TYPES``).
_NO_VALUE_TYPES = ("checkbox", "radio", "submit", "button", "reset", "image")
_EMPTY_NAMES = ("", "value", "input", "field")
#: ``dom_census.FIELD_ROLES``, ``DRAWN_RE`` and, above, ``EMPTY_NAMES``, kept equal by a test.
_FIELD_ROLES = frozenset({"textbox", "searchbox", "spinbutton", "combobox", "listbox"})
#: The roles the walker knows (its ``explicitRole``), kept equal by a test.
_KNOWN_ROLES = frozenset(
    "button link checkbox radio switch tab menuitem menuitemradio option gridcell combobox"
    " textbox searchbox spinbutton slider heading listbox".split()
)
_DRAWN_RE = re.compile(r"[^\s\u200b-\u200d\u2060\ufeff]")
#: The walker's ``SECRET_NAME_RE`` (snapshot_walker.js), kept equal by a test.
_SECRET_NAME_RE = re.compile(
    r"(^|[^a-z])(pass[-_ ]?(word|wd|code|phrase)|pwd|otp|totp|mfa|cvv|cvc|secret|token|api[-_ ]?key|one[-_ ]?time[-_ ]?code)([^a-z]|$)",
    re.IGNORECASE,
)


def _split_camel(text: str) -> str:
    """``dom_census.split_camel``, kept equal by a test."""
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)


_LOCAL: dict[str, Callable[..., Any]] = {
    "_local_goto": _local_goto,
    "_local_cdp": _local_cdp,
    "_local_http_get": _local_http_get,
    "_local_dialog": _local_dialog,
    "_local_close_tab": _local_close_tab,
    "_local_mouse_move": _local_mouse_move,
    "_local_click": _local_click,
    "_local_drag": _local_drag,
    "_local_page_clock": _local_page_clock,
    "_local_screenshot_clip": _local_screenshot_clip,
    "_local_js_isolated": _local_js_isolated,
    "_local_set_files": _local_set_files,
    "_local_chooser_files": _local_chooser_files,
    "_local_drop_files": _local_drop_files,
    "_local_landing_url": _local_landing_url,
    "_local_frame_owner_count": _local_frame_owner_count,
    "_local_closed_secret_count": _local_closed_secret_count,
}


def _resolve(helpers: Any, name: str) -> tuple[Callable[..., Any], tuple[str, ...]]:
    entry = _ALLOWLIST.get(name)
    if entry is None:
        raise ValueError(f"helper not allowed: {name}")
    attr, accepted = entry
    local = _LOCAL.get(attr)
    if local is not None:
        return (lambda **kw: local(helpers, **kw)), accepted
    fn = getattr(helpers, attr, None)
    if not callable(fn):
        raise ValueError(f"helper missing in this Harness release: {attr}")
    return fn, accepted


def _handle(helpers: Any, request: dict[str, Any]) -> dict[str, Any]:
    rid = _CALL["id"] = request.get("id")
    if request.get("ping"):
        return {"id": rid, "ok": True, "result": {"pong": True}}
    try:
        name = str(request.get("helper", ""))
        fn, accepted = _resolve(helpers, name)
        kwargs = request.get("kwargs") or {}
        if not isinstance(kwargs, dict):
            raise ValueError("kwargs must be an object")
        unknown = sorted(set(kwargs) - set(accepted))
        if unknown:
            raise ValueError(f"{name}: unexpected arguments {unknown}")
        # stdout is the reply pipe; a helper's own print (``new_tab`` prints its
        # target) goes to stderr, which the gateway discards.
        with contextlib.redirect_stdout(sys.stderr):
            result = fn(**kwargs)
        return _bounded({"id": rid, "ok": True, "result": _jsonable(result)})
    except Exception as exc:  # noqa: BLE001 - every failure is reported to the gateway
        detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
        return {"id": rid, "ok": False, "error": detail[:_ERROR_CAP]}


def _bounded(reply: dict[str, Any]) -> dict[str, Any]:
    """*reply* if it serialises under :data:`REPLY_CAP_BYTES`, else an error reply."""
    size = len(json.dumps(reply, default=str).encode("utf-8"))
    if size <= REPLY_CAP_BYTES:
        return reply
    return {
        "id": reply.get("id"),
        "ok": False,
        "error": f"helper result too large ({size} bytes, limit {REPLY_CAP_BYTES})",
    }


def _jsonable(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return str(value)


def main() -> int:
    try:
        from browser_harness import helpers  # the pinned package in the venv
    except Exception as exc:  # noqa: BLE001 - reported on the pipe, then exit
        sys.stdout.write(
            json.dumps({"id": None, "ok": False, "error": f"import failed: {exc}"}) + "\n"
        )
        sys.stdout.flush()
        return 1
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            reply: dict[str, Any] = {"id": None, "ok": False, "error": "invalid JSON"}
        else:
            reply = _handle(helpers, request if isinstance(request, dict) else {})
        sys.stdout.write(json.dumps(reply, default=str) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
