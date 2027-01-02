"""A decision card's page as one whole HTML document, for a client that is not the dashboard.

The dashboard draws a plain page itself and puts a drawn one in a locked frame. Another client
gets the page with its own lock inside (:func:`whole_page`): a content policy that runs no
script, loads nothing and sends no form, and no link that can be pressed. So a client that
forgets to lock the view it shows the page in still reaches no network from it.
"""

from __future__ import annotations

import html as html_lib
from collections.abc import Mapping
from html.parser import HTMLParser
from typing import Any, Final

from kiro_crew.dashboard.decision_card_page import PAGE_ELEMENTS
from kiro_crew.dashboard.decision_card_picture import _FONTS, _PAGE_CSS, _PLAIN

POLICY: Final = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "connect-src 'none'; form-action 'none'; base-uri 'none'"
)
#: What a plain page's elements need beside the drawn page's base style.
_TEXT_CSS: Final = (
    "p,ul,ol,pre,h1,h2,h3,h4,h5,h6{margin:0 0 8px}ul,ol{padding-left:20px}"
    "h1,h2,h3,h4,h5,h6{font-size:1em}pre{white-space:pre-wrap}"
)


class _Unlinked(HTMLParser):
    """A plain page written again from its allow-list, with no attribute. A link is its text,
    then its address as text, as the dashboard draws it (``CardPageText.tsx``)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        #: Each open link's address and where its text starts in :attr:`out`.
        self._links: list[tuple[str, int]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._links.append((dict(attrs).get("href") or "", len(self.out)))
        elif tag in PAGE_ELEMENTS:
            self.out.append(f"<{tag}>")

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._end_link()
        elif tag in PAGE_ELEMENTS and tag != "br":
            self.out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        self.out.append(html_lib.escape(data))

    def _end_link(self) -> None:
        if not self._links:
            return
        address, start = self._links.pop()
        shown = html_lib.escape(address)
        if address and "".join(self.out[start:]).strip() != shown:
            self.out.append(f" ({shown})")

    def text(self, page: str) -> str:
        self.feed(page)
        self.close()
        while self._links:
            self._end_link()
        return "".join(self.out)


def whole_page(card: Mapping[str, Any]) -> str:
    """The page of *card*, a stored record, as a document that is safe to show by itself."""
    drawn = bool(card.get("drawn"))
    body = card["body_html"] if drawn else _Unlinked().text(card["body_html"])
    look = {**_PLAIN, **(card.get("look") or {})}
    colours = ";".join(f"--{name}:{look[name]}" for name in _PLAIN)
    return (
        f'<!doctype html><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{POLICY}">'
        f'<meta name="viewport" content="width=device-width">'
        f"<style>:root{{color-scheme:light;{colours};{_FONTS}}}{_PAGE_CSS}"
        # The shared css leaves the page clear: a client's own view may be any colour.
        "html{background-color:var(--surface)}"
        f"{'' if drawn else _TEXT_CSS}</style><body>{body}"
    )


__all__ = ["POLICY", "whole_page"]
