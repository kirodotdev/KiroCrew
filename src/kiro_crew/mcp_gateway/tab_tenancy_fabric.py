"""Close the browser tabs a chat opened once the chat has left a shared browser server.

Fabric-only. ``tab_tenancy`` gives each chat of a shared browser an isolated context of its
own, and the first chat the browser's default one. On main their tabs stay open until the
browser ends, so a browser every chat of a gateway shares keeps the pages of each chat that
ever used it.

Nobody asks for this close, so it may only take a tab that is certainly a chat's. Three
conditions, each one enough to leave a tab open when it does not hold:

* **The server started the browser, with no window** (:func:`starts_its_own_browser`). One
  it attached to holds a person's pages, and in one with a window a person can open a tab
  in any context. This is told from the launch, and only a launch whose every word is known
  counts: another option, a config file, a script around the server or a key Playwright
  reads leaves every tab of that browser open.
* **The tab is in the chat's own isolated context**, which exists only because the gateway
  named it. The default context is never touched: its first tab comes from the browser
  itself, at the gateway's first listing, and nothing tells it from one that was there. So
  the first chat of each browser process leaves its page open, as on main.
* **The gateway saw the chat open every tab of that context** (:data:`_TabClosing.opened`):
  it made the tab for the chat, or passed on the chat's own ``new``. A listing gives a tab
  no name that lasts, only a place, so once one turned up or went unseen (a popup, a page
  that closed itself) none of them can be told for sure, and all stay.

A chat's connection also ends and comes back while the chat goes on (its MCP set is sent
again, it moves to another engine), so the tabs are closed only when none of its
connections has been attached for :data:`CLOSE_AFTER_SECS`. The close takes one turn at the
gate and is governed and audited as the gateway's other tab calls (:func:`close_departed`). A
chat that comes back later is told with its next answer that its page is gone
(:func:`tell_closed`).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Iterable, Sequence

from kiro_crew.mcp_gateway import backend_caller_scope as scope
from kiro_crew.mcp_gateway import tab_tenancy

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.backend import Backend
    from kiro_crew.mcp_gateway.backend_wire import _PendingRequest

logger = logging.getLogger("kiro_crew.mcp_gateway.backend")

#: How long a chat may be without a connection before its tabs are closed.
CLOSE_AFTER_SECS = 120.0
_STATE_ATTR = "_tab_close_state"
#: The stub a close is made for: no connection's, so its answer goes nowhere.
_CLOSING_STUB = "__tab_close__"
_UNTOLD_KEPT = 256
CLOSED_NOTE = (
    "Note from Kiro Crew: this chat had no connection to this browser for over "
    f"{CLOSE_AFTER_SECS / 60:.0f} minutes, so the browser tabs it had opened were closed. "
    "Open the page again if you still need it."
)

_PACKAGE = "@playwright/mcp"
#: The playwright-mcp options that leave the browser the server's own, started for it and
#: reachable by nobody else, without and with a value. ``--headless`` is required besides.
#: One missing here only leaves tabs open, so add one after reading what it does, never
#: because it looks harmless.
_PLAIN_OPTIONS = frozenset(
    {
        "--headless",
        "--isolated",
        "--sandbox",
        "--no-sandbox",
        "--ignore-https-errors",
        "--block-service-workers",
        "--ignore-roots",
        "--no-webmcp",
    }
)
_VALUE_OPTIONS = frozenset(
    {
        "--browser",
        "--executable-path",
        "--user-data-dir",
        "--viewport-size",
        "--user-agent",
        "--device",
        "--output-dir",
        "--image-responses",
        "--idle-timeout",
        "--timeout-action",
        "--timeout-navigation",
        "--timeout-settle",
    }
)
#: What Playwright reads from the environment, also under npm's config names. Every option
#: of the server has a form there, and others show a window (``PWDEBUG``) or take the browser
#: from another host (``SELENIUM_REMOTE_URL``). Only where browsers are installed is let by.
_ENV_KEY = re.compile(
    r"(NPM_(PACKAGE_)?CONFIG_)?"
    r"(PLAYWRIGHT_(?!BROWSERS_PATH$)|SELENIUM_|PW_|PWDEBUG|PWTEST|PWMCP)",
    re.IGNORECASE,
)


def starts_its_own_browser(argv: Sequence[str], env_keys: Iterable[str]) -> bool:
    """Whether this launch is a playwright-mcp that starts a browser with no window.

    False for anything not read in full, so a way to attach to a running browser needs no
    entry here to be refused (``--cdp-endpoint``, ``--extension``, ``--endpoint``,
    ``--config``, their environment forms, or whatever a later version adds).
    """
    if any(_ENV_KEY.match(key) for key in env_keys):
        return False
    words = [word.replace("\\", "/") for word in argv]
    if not words:
        return False
    program = words.pop(0).rsplit("/", 1)[-1].lower()
    program = program.removesuffix(".exe").removesuffix(".cmd")
    if program == "npx":
        while words and words[0] in ("-y", "--yes"):
            words.pop(0)
        if not words or not (words[0] == _PACKAGE or words[0].startswith(_PACKAGE + "@")):
            return False
        words.pop(0)
    elif program == "node":
        if not words or not words[0].endswith(f"/{_PACKAGE}/cli.js"):
            return False
        words.pop(0)
    elif program != "playwright-mcp":
        return False
    headless = False
    while words:
        name, joined, value = words.pop(0).partition("=")
        if name in _PLAIN_OPTIONS and not joined:
            headless = headless or name == "--headless"
        elif name in _VALUE_OPTIONS:
            if not joined:
                value = words.pop(0) if words else ""
            if not value or value.startswith("-"):
                return False
        else:
            return False
    return headless


@dataclass
class _TabClosing:
    """Of one browser server: what may be closed in it, and when.

    ``opened`` counts, only in a browser that is the server's own (``own_browser``), the
    tabs the gateway saw a chat open in its isolated context, while those are all it has
    there. A chat with a tab nobody saw opened has no entry.
    """

    own_browser: bool = False
    opened: dict[str, int] = field(default_factory=dict)
    timers: dict[str, asyncio.TimerHandle] = field(default_factory=dict)
    #: Chats whose tabs were closed while they were away and who have not been told, the
    #: oldest first; past :data:`_UNTOLD_KEPT` it goes, and that chat only misses the note.
    untold: dict[str, None] = field(default_factory=dict)
    #: Departed chats whose tab stays while another chat's is behind it (:func:`_look_again`).
    behind: dict[str, None] = field(default_factory=dict)


def _closing(self: Backend) -> _TabClosing:
    held: _TabClosing = self.__dict__.setdefault(_STATE_ATTR, _TabClosing())
    return held


def note_launch(self: Backend, argv: Sequence[str], env_keys: Iterable[str]) -> None:
    """Keep whether *self* was launched as a server whose browser is its own.

    *env_keys* are the names in its environment, those of resolved secrets included.
    """
    if starts_its_own_browser(argv, env_keys):
        _closing(self).own_browser = True


def listed(self: Backend, pending: _PendingRequest, mine: list[tab_tenancy.Tab]) -> None:
    """The server listed *mine* as *pending*'s chat's tabs: another number than was counted
    means one came or went unseen, and none is certainly the chat's any more."""
    opened = _closing(self).opened
    if opened.get(pending.session_key) != len(mine):
        opened.pop(pending.session_key, None)


def made_first(self: Backend, pending: _PendingRequest) -> None:
    """The gateway opened a tab for *pending*'s chat, whose context had none."""
    held = _closing(self)
    if held.own_browser and scope._tab_context(self, pending.session_key):
        held.opened[pending.session_key] = 1


def _tabs_in(reply: dict[str, Any], ctx: str) -> list[tab_tenancy.Tab]:
    """*ctx*'s tabs in a tab call's *reply*, which may list the tabs twice."""
    tabs = tab_tenancy.own_tabs(tab_tenancy.parse_tabs(tab_tenancy.result_text(reply)), ctx)
    return list({tab.index: tab for tab in tabs}.values())


def called(self: Backend, pending: _PendingRequest, msg: dict[str, Any]) -> None:
    """The server answered a call of the chat's: count a tab it opened or closed itself."""
    tools = scope.state(self).tab_tools
    result = msg.get("result")
    held = _closing(self)
    if tools is None or pending.tool_name != tools[0] or not held.own_browser:
        return
    if not isinstance(result, dict) or result.get("isError") is True:
        return
    action = (pending.tool_arguments or {}).get("action")
    if action == "close":
        _look_again(self)
    key = pending.session_key
    ctx = scope._tab_context(self, key)
    if not ctx:
        return
    count = held.opened.get(key, 0)
    if action == "new" and len(_tabs_in(msg, ctx)) == count + 1:
        held.opened[key] = count + 1
    elif action == "close" and count:
        if count == 1:
            del held.opened[key]
        else:
            held.opened[key] = count - 1


def _attached(self: Backend, session_key: str) -> bool:
    sessions = scope.state(self).stub_sessions
    return any(sessions.get(stub) == session_key for stub in scope._real_stubs(self))


async def _back_to_its_tab(
    self: Backend,
    reply: dict[str, Any],
    tab_call: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
) -> None:
    """After a close, *reply*: the browser made a neighbour current. Where its chat was on
    another of its tabs, select that one, as its next call finds its own context current
    and goes to whatever tab that is."""
    tabs = tab_tenancy.parse_tabs(tab_tenancy.result_text(reply))
    current = next((tab for tab in tabs if tab.current), None)
    if current is None:
        return
    its = _tabs_in(reply, current.context)
    saved = scope.state(self).tab_active.get(current.context)
    if saved is not None and saved < len(its) and its[saved].index != current.index:
        try:
            await tab_call({"action": "select", "index": its[saved].index})
        except Exception:  # noqa: BLE001 - a crashed tab; its chat's next call meets it anyway
            logger.debug("backend pid=%s: a chat's tab was not selected", self.pid, exc_info=True)


def _look_again(self: Backend) -> None:
    """A tab closed, so one kept for having another chat's behind it may be the last now."""
    held = _closing(self)
    waiting, held.behind = held.behind, {}
    for key in waiting:
        _close_tabs(self, key)


async def close_departed(
    self: Backend,
    pending: _PendingRequest,
    mine: list[tab_tenancy.Tab],
    tab_call: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
) -> None:
    """Close *mine*, the tabs of a chat that left, and end the call made for it.

    Returns at once for a chat's own close call. The browser takes only a number to close,
    and a tab that goes between the check and the close moves each later one down. So a tab
    is closed only as the browser's last one, by its number: where it, or one before it,
    went meanwhile, that number names no tab and nothing closes. One with another chat's
    tab behind it stays until that one is gone (:func:`_look_again`). It stops where the
    chat came back or the tabs are not those counted.
    """
    if pending.stub_uuid != _CLOSING_STUB:
        return
    key, held = pending.session_key, _closing(self)
    ctx = scope._tab_context(self, key)
    any_closed = False
    while mine and held.opened.get(key) == len(mine) and not _attached(self, key):
        shown = await tab_call({"action": "select", "index": mine[-1].index})
        now = _tabs_in(shown, ctx)
        if len(now) != len(mine) or not now[-1].current or _attached(self, key):
            break
        last = max(tab.index for tab in tab_tenancy.parse_tabs(tab_tenancy.result_text(shown)))
        if now[-1].index != last:
            held.behind[key] = None
            break
        after = await tab_call({"action": "close", "index": last})
        any_closed = True
        mine = now[:-1]
        held.opened[key] = len(mine)
        held.untold[key] = None
        if len(held.untold) > _UNTOLD_KEPT:
            del held.untold[next(iter(held.untold))]
        await _back_to_its_tab(self, after, tab_call)
    if not mine:
        held.opened.pop(key, None)
        scope.state(self).tab_active.pop(ctx, None)
    if any_closed:
        _look_again(self)
    raise scope._Unwanted()


def closed(self: Backend, pending: _PendingRequest) -> None:
    """The chat closed all its tabs with its own call."""
    held = _closing(self)
    held.opened.pop(pending.session_key, None)
    held.untold.pop(pending.session_key, None)
    _look_again(self)


def tell_closed(self: Backend, pending: _PendingRequest, msg: dict[str, Any]) -> dict[str, Any]:
    """*msg*, saying once that the tabs its chat had opened were closed while it was away."""
    result = msg.get("result")
    untold = _closing(self).untold
    if pending.session_key not in untold or not isinstance(result, dict):
        return msg
    content = result.get("content")
    if not isinstance(content, list):
        return msg
    del untold[pending.session_key]
    told = [*content, {"type": "text", "text": CLOSED_NOTE}]
    return {**msg, "result": {**result, "content": told}}


def session_left(self: Backend, session_key: str) -> None:
    """One of *session_key*'s connections detached: close its tabs if none comes back."""
    if not session_key or not scope.tab_tenancy_on(self):
        return
    held = _closing(self)
    if not held.opened.get(session_key):
        return  # nothing here may be closed, and a listing would start the browser
    if (earlier := held.timers.pop(session_key, None)) is not None:
        earlier.cancel()
    held.timers[session_key] = asyncio.get_running_loop().call_later(
        CLOSE_AFTER_SECS, _close_tabs, self, session_key
    )


def _close_tabs(self: Backend, session_key: str) -> None:
    from kiro_crew.mcp_gateway.backend_wire import _PendingRequest

    _closing(self).timers.pop(session_key, None)
    st = scope.state(self)
    if not self.is_alive or st.call_gate is None or st.tab_tools is None:
        return
    tabs_tool, close_tool = st.tab_tools
    if not close_tool or not scope.tab_tenancy_on(self) or _attached(self, session_key):
        return
    fid = self._next_forward_id()
    self._pending_requests[fid] = _PendingRequest(
        stub_uuid=_CLOSING_STUB,
        original_id=None,
        method="tools/call",
        t_start_ms=time.monotonic() * 1000.0,
        session_key=session_key,
        tool_name=close_tool,
        tool_arguments={},
    )
    logger.info("backend pid=%s: closing the tabs of a chat that left", self.pid)
    # The call is answered from ``close_departed``. Its frame only lists the tabs: with tab
    # tenancy switched off while it waits, it goes out as it is, and a close tool's own
    # frame would end the browser for every chat.
    params = {"name": tabs_tool, "arguments": {"action": "list"}}
    st.call_gate.submit(
        fid, {"jsonrpc": "2.0", "id": fid, "method": "tools/call", "params": params}
    )
