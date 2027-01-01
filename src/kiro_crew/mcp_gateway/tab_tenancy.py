"""A browser tab per caller on one shared browser MCP server.

A browser server (playwright-mcp) acts on ONE "current" tab per process, so on a
shared backend chat B's navigate moved chat A's page. With every call already
serialized (``call_gate``), the gateway gives each caller its own tab in its own
isolated context and makes it current before the caller's call runs:

* engaged by tool SHAPE: a tabs tool whose ``action`` enum holds
  list/new/close/select and whose schema has ``isolatedContext``
  (:func:`find_tabs_tool`); its sibling ``<prefix>close`` closes the browser;
* a tab's owner is read from the server's own listing, which labels every tab
  of a named context ``[isolatedContext: <name>]``; the name is derived from the
  caller's attested session key (:func:`context_name`), so a popup opened from
  a caller's tab is that caller's too;
* a caller's tab indices are its own (0..n-1) and are mapped to the server's;
  a listing in a reply shows only the caller's tabs, renumbered;
* closing the browser closes only the caller's tabs.

Chats seeing each other's pages is allowed (one local user); this is about the
right page answering the right chat, not isolation.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Optional

# A tab line is ``- <index>: [(current) ][<title>](<url>)[ [crashed]][ [isolatedContext: <ctx>]]``.
# Only the prefix is matched by a regex; the tails are peeled off the right end
# with plain string operations, so a page-chosen title full of ``]`` and ``(``
# costs linear time whether or not the line turns out to be a tab line.
_TAB_PREFIX = re.compile(r"- (?P<index>\d{1,9}): (?P<current>\(current\) )?")
_CTX_OPEN = " [isolatedContext: "
_CRASHED = " [crashed]"
_ACTIONS = frozenset({"list", "new", "close", "select"})


def _parse_tab_line(line: str) -> Optional[tuple[Tab, int]]:
    """``(tab, end of its index digits)`` for one tab line, or ``None`` when *line* is not one."""
    m = _TAB_PREFIX.match(line)
    if m is None:
        return None
    body = line[m.end() :].rstrip()
    if not body.startswith("["):
        return None
    ctx = ""
    if body.endswith("]"):
        # The context name holds no ``]``, so its opener is the last one after
        # the last ``]`` before the closing one. A fixed number of scans, none
        # repeated per opener, keeps a title full of openers linear. Context
        # names are ``kc-<hex>``, so one that holds the opener text itself is
        # not read.
        floor = body.rfind("]", 0, len(body) - 1) + 1
        at = body.rfind(_CTX_OPEN, floor)
        if at >= 0 and at + len(_CTX_OPEN) < len(body) - 1:
            ctx = body[at + len(_CTX_OPEN) : -1]
            body = body[:at]
    body = body.removesuffix(_CRASHED)
    # ``[<title>](<url>)``: a title and URL may hold any of ``[]()``.
    if not (body.endswith(")") and body.find("](", 1) != -1):
        return None
    if body.find("](", 1) + 2 > len(body) - 1:
        return None
    return Tab(int(m["index"]), bool(m["current"]), ctx), m.end("index")


def ceiling_bundled() -> bool:
    """Whether this process's ceiling has a companion-bundled tier; unreadable reads as yes.

    Sent on the owner-port announce: ``gatewayd`` cannot read that tier, so it
    makes no tab calls of its own while this is true.
    """
    try:
        from kiro_crew.platform.governance_parts.tiers import bundled_tier_loaded

        return bundled_tier_loaded()
    except Exception:  # noqa: BLE001 - an unknown ceiling must not enable tab calls
        return True


def context_name(session_key: str) -> str:
    """The isolated context a caller's tabs live in: stable, short, not the key itself."""
    # A name read from JSON can hold an unpaired surrogate.
    return "kc-" + hashlib.sha256(session_key.encode("utf-8", "surrogatepass")).hexdigest()[:12]


def find_tabs_tool(tools: Any) -> Optional[tuple[str, str]]:
    """``(tabs tool, close tool)`` names when the listing has the tab shape, else ``None``."""
    # Server-authored JSON: only string names and enum members are compared, so
    # an object where a string belongs is a non-tab shape, never a TypeError.
    names = (
        {t["name"] for t in tools if isinstance(t, dict) and isinstance(t.get("name"), str)}
        if isinstance(tools, list)
        else set()
    )
    for tool in tools if isinstance(tools, list) else ():
        if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
            continue
        schema = tool.get("inputSchema")
        props = schema.get("properties") if isinstance(schema, dict) else None
        if not isinstance(props, dict) or "isolatedContext" not in props or "index" not in props:
            continue
        action = props.get("action")
        enum = action.get("enum") if isinstance(action, dict) else None
        if not isinstance(enum, list) or not _ACTIONS <= {e for e in enum if isinstance(e, str)}:
            continue
        name = tool["name"]
        prefix = name.rsplit("_", 1)[0] + "_" if "_" in name else ""
        close = prefix + "close"
        return name, (close if close in names else "")
    return None


#: A launch part that names chrome-devtools-mcp: the package, its binary or its script.
_CHROME_DEVTOOLS_RE = re.compile(
    r"(?:.*/)?chrome-devtools-mcp(?:@[^/]*|\.(?:js|cmd|exe|ps1))?", re.IGNORECASE
)
_NPM_RE = re.compile(r"(?:.*/)?npm(?:\.cmd|\.exe)?", re.IGNORECASE)
#: Its options that connect to a browser already running, dashes and case removed.
_BROWSER_ENDPOINT_OPTIONS = frozenset({"browserurl", "u", "wsendpoint", "w", "autoconnect"})


def saved_profile_launch(argv: Sequence[str]) -> bool:
    """A chrome-devtools-mcp launch that opens Chrome on one saved profile folder.

    That is its default. Chrome refuses a second copy on the same folder, so with
    a copy per chat only the first chat would get a browser. ``--isolated`` gives
    each copy its own folder, unless ``--userDataDir`` names one.

    Only the words after the last one that names the server are its options; the
    ones before it belong to the launcher (npm's ``-w`` is a workspace).
    """
    # A shell wrapper holds the whole launch in one part, so read it word by word.
    words = [word.strip("'\"").replace("\\", "/") for word in " ".join(argv).split()]
    named = [i for i, word in enumerate(words) if _CHROME_DEVTOOLS_RE.fullmatch(word)]
    if not named:
        return False
    launcher, args = words[: named[-1]], words[named[-1] + 1 :]
    # npm keeps every option that stands before its ``--``.
    if "--" in args:
        args = args[args.index("--") + 1 :]
    elif "--" not in launcher and any(_NPM_RE.fullmatch(word) for word in launcher):
        args = []
    options = {
        arg.partition("=")[0].replace("-", "").lower()
        for arg, value in zip(args, [*args[1:], ""])
        if arg.startswith("-") and "false" not in (value.lower(), arg.lower().partition("=")[2])
    }
    if options & _BROWSER_ENDPOINT_OPTIONS:
        return False
    return "userdatadir" in options or "isolated" not in options


#: A launch part that names Playwright MCP: the package or its script.
_PLAYWRIGHT_MCP_RE = re.compile(r"(?:.*/)?@playwright/mcp/cli\.js|@playwright/mcp(?:@.*)?")
_LAUNCHER_RE = re.compile(r"(?:.*/)?(?:npx|bunx|node)(?:\.cmd|\.exe)?|-y|--yes", re.IGNORECASE)
#: Its options that do not change whose browser it opens, or that it saves the profile.
_PROFILE_KEPT = frozenset(
    "browser caps executable-path headless no-sandbox output-dir sandbox user-data-dir"
    " viewport-size".split()
)


def opens_saved_profile(argv: Sequence[str], env: Iterable[str]) -> bool:
    """A Playwright MCP launch known to open a browser of its own, on a profile it saves.

    With an option not known here it may use one the user has open, which is not
    the gateway's to close. The names in *env* that set an option count too.
    """
    # npm installs ``playwright-mcp`` as a link to the package's script. Another
    # script of that name may add options of its own.
    parts = [os.path.realpath(p) if p.endswith("/playwright-mcp") else p for p in argv]
    parts = [part.replace("\\", "/") for part in parts]
    at = next((i for i, part in enumerate(parts) if _PLAYWRIGHT_MCP_RE.fullmatch(part)), None)
    if at is None or not all(_LAUNCHER_RE.fullmatch(part) for part in parts[:at]):
        return False
    options = {part.lstrip("-").partition("=")[0] for part in parts[at + 1 :] if part[:1] == "-"}
    prefix = "PLAYWRIGHT_MCP_"
    options |= {
        name[len(prefix) :].replace("_", "-").lower()
        for name in env
        if name.upper().startswith(prefix)
    }
    return options <= _PROFILE_KEPT


def single_page_browser(tools: Any) -> bool:
    """A browser server with one page and no caller-ownable tab.

    Read from the listing, on a server with no tabs tool of the
    :func:`find_tabs_tool` shape: a tool that takes a ``url`` and whose name ends
    in ``navigate`` (puppeteer), or a ``*navigate_page`` beside a ``*select_page``
    (chrome-devtools-mcp without page ids). The second acts on the page selected
    last, whoever selected it; one that takes a ``pageId`` names its own page.
    The caller leaves out a :func:`saved_profile_launch`.
    """
    if not isinstance(tools, list) or find_tabs_tool(tools) is not None:
        return False
    selects = any(
        isinstance(t, dict) and str(t.get("name", "")).endswith("select_page") for t in tools
    )
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        name = str(tool.get("name", ""))
        by_page = selects and name.endswith("navigate_page")
        if not (by_page or name.endswith("navigate")):
            continue
        schema = tool.get("inputSchema")
        props = schema.get("properties") if isinstance(schema, dict) else None
        if not isinstance(props, dict) or "url" not in props:
            continue
        if not (by_page and "pageId" in props):
            return True
    return False


@dataclass(frozen=True)
class Tab:
    index: int
    current: bool
    context: str


def parse_tabs(text: str) -> list[Tab]:
    """Every tab line in a listing or an ``### Open tabs`` section."""
    tabs = []
    for line in text.splitlines():
        parsed = _parse_tab_line(line)
        if parsed is not None:
            tabs.append(parsed[0])
    return tabs


def only_blank_tabs(text: str) -> bool:
    """Whether a listing shows no page, as when the browser just opened.

    Not read with ``parse_tabs``, which skips a tab whose title breaks its line.
    """
    tabs = [line.rstrip() for line in text.split("\n") if _TAB_PREFIX.match(line)]
    return all(line.endswith("](about:blank)") for line in tabs)


def own_tabs(tabs: list[Tab], ctx: str) -> list[Tab]:
    return [t for t in tabs if t.context == ctx]


def rewrite_listing(text: str, ctx: str, *, whole: bool = False) -> str:
    """*text* with every tab line not in *ctx* removed and the rest renumbered 0..n-1.

    Only lines under an ``### Open tabs`` heading are tab lines, or every line
    when *whole* (the tabs tool's own reply); page content that happens to look
    like one is left alone.
    """
    out, n = [], 0
    in_tabs = whole
    for line in text.split("\n"):
        if line.startswith("### "):
            in_tabs = whole or line.strip() == "### Open tabs"
        parsed = _parse_tab_line(line) if in_tabs else None
        if parsed is None:
            out.append(line)
            continue
        if parsed[0].context != ctx:
            continue
        out.append(f"- {n}: " + line[parsed[1] + 2 :])
        n += 1
    return "\n".join(out)


def result_text(msg: Any) -> str:
    """The joined text of a ``tools/call`` result, or ``""``."""
    result = msg.get("result") if isinstance(msg, dict) else None
    content = result.get("content") if isinstance(result, dict) else None
    if not isinstance(content, list):
        return ""
    return "\n".join(
        c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"
    )


def rewrite_reply(msg: dict[str, Any], ctx: str, *, whole: bool = False) -> dict[str, Any]:
    """*msg* with every text block's tab lines limited to *ctx*."""
    result = msg.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("content"), list):
        return msg
    content = result["content"]
    new_content = [
        (
            {**c, "text": rewrite_listing(c["text"], ctx, whole=whole)}
            if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str)
            else c
        )
        for c in content
    ]
    return {**msg, "result": {**result, "content": new_content}}


def map_index(local: Any, mine: list[Tab]) -> Optional[int]:
    """The server's index for the caller's *local* index, or ``None`` when out of range."""
    if isinstance(local, bool) or not isinstance(local, (int, float)) or int(local) != local:
        return None
    i = int(local)
    return mine[i].index if 0 <= i < len(mine) else None
