"""How ``dashboard_snapshot`` asks for a framed picture, and how it says it was framed.

Split from :mod:`kiro_crew.mcp_panel_snapshot` so that the panel server's start-up and
first calls never load it: only a ``dashboard_snapshot`` call imports it. The gateway
checks every argument again (``agent_panel_snapshot._view_from_query``); this module only
carries the tool's validated arguments to the route and words the answer's ``view``.
"""

from __future__ import annotations

from typing import Any, Final
from urllib.parse import urlencode

#: The tool arguments the route takes, as its query, in the order they are sent.
VIEW_ARGUMENTS: Final[tuple[str, ...]] = ("scheme", "width", "full_page")


#: The words for how much of the page the picture shows, by the answer's ``extent``
#: (``dashboard_page_image.EXTENT_*``). Any other extent is worded as the first screen,
#: the least a picture shows.
_EXTENT_WORDS: Final[dict[str, str]] = {
    "first_screen": "the first screen of the page",
    "whole_page": "the whole page",
    "cut": "the top {cut} CSS pixels of a longer page",
}

#: The height the browser runner cuts a whole-page picture at, restated so this module
#: imports nothing of the runner; a test pins the two equal.
FULL_PAGE_HEIGHT_MAX: Final[int] = 8000


def framing(view: Any, extent: Any = None) -> str:
    """How the gateway says it framed the picture, in words, or the default's words.

    *extent* is how much of the page the gateway says it drew, never what was asked for:
    a whole-page picture of a page that could not be measured is its first screen."""
    view = view if isinstance(view, dict) else {}
    scheme = view.get("scheme") if view.get("scheme") in ("light", "dark") else "light"
    width = view.get("width") if isinstance(view.get("width"), int) else 1280
    words = _EXTENT_WORDS.get(extent if isinstance(extent, str) else "", "")
    shown = (words or _EXTENT_WORDS["first_screen"]).format(cut=FULL_PAGE_HEIGHT_MAX)
    return f"in the Dashboard's default {scheme} look, {shown} at {width} CSS pixels wide"


def query(args: dict[str, Any] | None) -> str:
    """The route's query for the tool's own framing arguments, or ``""`` for none."""
    picked = {}
    for name in VIEW_ARGUMENTS:
        value = (args or {}).get(name)
        if value is None:
            continue
        picked[name] = ("true" if value else "false") if isinstance(value, bool) else str(value)
    return "?" + urlencode(picked) if picked else ""
