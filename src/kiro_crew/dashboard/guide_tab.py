"""The tab a dashboard socket belongs to, for guide links (a leaf module).

A tab declares its id in the socket's ``?tab=`` query. The id is random per page
load (``website/src/api/tabId.ts``) and proves nothing by itself; what it lets
``POST /api/guide/open`` check is that the tab a press names is a live socket of
the same signed-in person, so one person cannot start a guide in another's tab.
Kept import-free because ``ws.py`` reads it on every connect.
"""

from __future__ import annotations

#: Socket key holding the tab id a dashboard socket declared in ``?tab=``.
WS_GUIDE_TAB_KEY = "_guide_tab"

_TAB_ID_MAX = 128


def clean_socket_tab(raw: object) -> str:
    """The tab id a socket's ``?tab=`` names, or ``""`` for none or a bad one."""
    if not isinstance(raw, str) or not raw or len(raw) > _TAB_ID_MAX:
        return ""
    if any(ord(ch) < 0x21 or ch == "\x7f" for ch in raw):
        return ""
    return raw
