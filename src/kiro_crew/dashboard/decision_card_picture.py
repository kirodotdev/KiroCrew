"""A picture of one decision card, for the Bot that drew it.

A Bot writes ``body_html`` without seeing it. :func:`take` lays the checked card out as the
tray does (its colours and backdrop, the question, the drawing, the answers) and has the
offline page run draw it once (:func:`kiro_crew.dashboard_verify.picture`), so the Bot can
look at its card before the person does.

The document holds this one card and nothing else of the dashboard. Its policy admits only
this module's own two scripts, by a nonce made for the one document, inline styles and
``data:`` images. The drawing stands in a frame of its own origin, as in ``CardFrame.tsx``,
with the same base style (``cardPaint.ts``; ``test_decision_card_picture.py`` holds the two
together). Text outside it is escaped. What is only close to the tray: the Bot's face, the
close and reply buttons are left out, and a card with no colours of its own is drawn light.
"""

from __future__ import annotations

import html as html_lib
import secrets
from collections.abc import Mapping
from typing import Any, Final
from urllib.parse import quote

from kiro_crew import dashboard_verify
from kiro_crew.dashboard.decision_card_checks import page_load
from kiro_crew.dashboard_page_image import PageImage

#: A card's width on a phone and on a computer, and the ground left around it.
PHONE_WIDTH: Final[int] = 335
COMPUTER_WIDTH: Final[int] = 420
_AROUND: Final[int] = 16

#: The dashboard's own light colours, for a card without a look.
_PLAIN: Final[dict[str, str]] = {
    "surface": "#ffffff",
    "ink": "#18181b",
    "muted": "#5b5b64",
    "accent": "#18181b",
}

_FONTS: Final[str] = (
    "--font-sans:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Noto Sans SC',sans-serif;"
    "--font-serif:ui-serif,Georgia,'Songti SC','Noto Serif SC',serif;"
    "--font-mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace"
)
_PAGE_CSS: Final[str] = (
    "*,*::before,*::after{box-sizing:border-box;animation:none!important;transition:none!important}"
    "html,body{margin:0;background:transparent;color:var(--ink);font:14px/1.45 var(--font-sans);overflow-wrap:break-word}"
    "p{margin:0}"
)
_CARD_CSS: Final[str] = (
    "*{box-sizing:border-box}body{margin:0;background:#e5e7eb;font:14px/1.45 var(--font-sans)}"
    f"main{{position:relative;isolation:isolate;width:{PHONE_WIDTH}px;margin:{_AROUND}px;"
    "background:var(--surface);color:var(--ink);border-radius:var(--r);padding:12px 0;"
    "display:flex;flex-direction:column;gap:8px;overflow-wrap:break-word}"
    "p,h1{margin:0;padding:0 16px}.who,.sub{color:var(--muted)}.who{padding-left:50px;font-size:12px}"
    "h1{font:600 20px/1.25 var(--title)}iframe{display:block;border:0;width:100%;height:10px}"
    ".art{position:absolute;inset:0;width:100%;height:100%;border-radius:inherit;object-fit:cover;"
    "object-position:right top;z-index:-1}.behind{clip-path:inset(6px);filter:url(#cap)}"
    ".rim{clip-path:polygon(evenodd,0 0,100% 0,100% 100%,0 100%,0 0,6px 6px,6px calc(100% - 6px),"
    "calc(100% - 6px) calc(100% - 6px),calc(100% - 6px) 6px,6px 6px)}"
    ".answers{display:flex;flex-wrap:wrap;gap:8px;justify-content:flex-end;padding:4px 16px 0}"
    ".answers.many{justify-content:flex-start}"
    ".answers span{padding:7px 12px;border-radius:8px;font-weight:600;background:var(--surface);"
    "box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--ink) 30%,transparent)}"
    ".answers .on{box-shadow:inset 0 0 0 2px var(--accent)}"
    # The drawing once more at a computer's width: measured, never seen.
    f"#computer{{position:absolute;left:0;top:0;width:{COMPUTER_WIDTH}px;visibility:hidden}}"
    "svg{position:absolute;width:0;height:0}"
)
#: Alpha as it is up to 0.2 and no more past it, as ``cardPaint.ts`` holds a backdrop.
_CAP: Final[str] = (
    '<svg><filter id="cap" color-interpolation-filters="sRGB"><feComponentTransfer><feFuncA '
    'type="table" tableValues="0 .2 .2 .2 .2 .2"/></feComponentTransfer></filter></svg>'
)

_REPORT_JS: Final[str] = (
    "addEventListener('load',()=>parent.postMessage("
    "Math.ceil(document.documentElement.getBoundingClientRect().height),'*'))"
)
#: Each frame takes the height its page reports, up to the tray's own most.
_MEASURE_JS: Final[str] = (
    "const sizes={};window.measured=new Promise(done=>addEventListener('message',e=>{"
    "const frames=[...document.querySelectorAll('iframe')];"
    "const f=frames.find(f=>f.contentWindow===e.source);"
    "if(!f||typeof e.data!=='number')return;"
    "f.style.height=Math.min(2000,Math.max(8,e.data))+'px';sizes[f.id]=e.data;"
    "if(frames.every(f=>f.id in sizes))done({...sizes,height:Math.ceil("
    f"document.querySelector('main').getBoundingClientRect().bottom)+{_AROUND}}})}}))"
)


def compose(bot: str, card: Mapping[str, Any]) -> str:
    """*card*, as ``decision_cards.validate_open`` returned it, as one HTML document."""
    look = {**_PLAIN, **(card.get("look") or {})}
    nonce = secrets.token_hex(16)
    colours = ";".join(f"--{name}:{look[name]}" for name in _PLAIN)
    policy = (
        '<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="'
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
        "img-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'\">"
    )
    # Both documents are measured before they have their height: a scroll bar would narrow them.
    root = f":root{{overflow:hidden;color-scheme:light;{colours};{_FONTS}"
    page = html_lib.escape(
        f"<!doctype html>{policy}<style>{root}}}{_PAGE_CSS}</style>"
        f'<script nonce="{nonce}">{_REPORT_JS}</script><body>{card["body_html"]}'
    )
    frames = [
        f'<iframe id="{name}" sandbox="allow-scripts" srcdoc="{page}"></iframe>'
        for name in ("phone", "computer")
    ]
    backdrop = ""
    if art := (card.get("media") or {}).get("art"):
        src = html_lib.escape("data:image/svg+xml;charset=utf-8," + quote(art))
        backdrop = f'{_CAP}<img class="art behind" src="{src}"><img class="art rim" src="{src}">'
    say = html_lib.escape
    # Of two buttons the recommended one stands last (``CardActions.tsx``, ``pressSends``).
    pair = len(card["answers"]) == 2 and not (card.get("media") or {}).get("pictures")
    answers = "".join(
        f'<span{" class=on" if a.get("recommended") else ""}>{say(a["label"])}</span>'
        for a in sorted(card["answers"], key=lambda a: pair and a.get("recommended") is True)
    )
    title = "var(--font-serif)" if look.get("title") == "serif" else "var(--font-sans)"
    return (
        f"<!doctype html>{policy}<style>{root};--r:{look.get('radius', 16)}px;--title:{title}}}"
        f'{_CARD_CSS}</style><script nonce="{nonce}">{_MEASURE_JS}</script>'
        f"<main>{backdrop}<p class=who>{say(bot)}</p>"
        f"<h1>{say(card['title'])}</h1>"
        + (f"<p class=sub>{say(card['subtitle'])}</p>" if card.get("subtitle") else "")
        + f'{frames[0]}<div class="answers{" many" if len(card["answers"]) > 2 else ""}">'
        f"{answers}</div></main>{frames[1]}"
    )


def take(bot: str, card: Mapping[str, Any]) -> tuple[PageImage, dict[str, int]]:
    """The picture of *card* and its drawing's measures: how tall it is on a ``phone`` and on a
    ``computer`` in CSS pixels, and how many ``words`` it has to read.

    Blocking, so a caller on the event loop offloads it. An empty picture says why.
    """
    shot = dashboard_verify.Shot(PHONE_WIDTH + 2 * _AROUND, "window.measured")
    image, sizes = dashboard_verify.picture(compose(bot, card), shot)
    if not image.png:
        return image, {}
    tall = {k: int(sizes[k]) for k in ("phone", "computer")}
    return image, {**tall, "words": page_load(card["body_html"])}
