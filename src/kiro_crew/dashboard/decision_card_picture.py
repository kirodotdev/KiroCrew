"""A picture of one decision card, for the Bot that drew it.

A Bot writes ``body_html`` without seeing it. :func:`take` lays the checked card out as the
tray does (its colours and backdrop, the question, the drawing, the answers) and has the
offline page run draw it once (:func:`kiro_crew.dashboard_verify.picture`), so the Bot can
look at its card before the person does.

The document holds this one card and nothing else of the dashboard. Its policy admits only
this module's own two scripts, by a nonce made for the one document, inline styles and
``data:`` images. The drawing stands in a frame of its own origin, as in ``CardFrame.tsx``,
with the same base style (``cardPaint.ts``; ``test_decision_card_picture.py`` holds the two
together). Text outside it is escaped. The whole card is laid out twice, at the narrowest and
the widest width, with the tray's own sizes, so its height is the one the person gets. What is
only close to the tray: the Bot's face is left out, the dashboard's few words are English, a
chart beside the drawing is not drawn, and a card with no colours of its own is drawn light.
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

#: The narrowest and the widest open card (``phoneRow`` in ``openFit.ts``: a share of the
#: screen, 309.6 at 360px, up to ``OPEN_W``), and the ground left around it. The Bot sees the
#: narrow one: what is cut off or too small to read shows there.
PHONE_WIDTH: Final[int] = 310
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
    "p{margin:0}body>*,svg,img{max-width:100%}"
    ":where(img[width]){height:auto}:where(img){object-fit:contain}"
)
_CARD_CSS: Final[str] = (
    "*,*::before{box-sizing:border-box}body{margin:0;background:#e5e7eb;font:13px/1.55 var(--font-sans)}"
    f"main{{position:relative;isolation:isolate;width:{PHONE_WIDTH}px;margin:{_AROUND}px;"
    "background:var(--surface);color:var(--ink);border-radius:var(--r);padding:12px 0;"
    "display:flex;flex-direction:column;gap:8px;overflow-wrap:break-word}"
    # The sizes below are the tray's (``DecisionCardBody``, ``AnswerChoice``, ``CardActions``).
    "p,h1{margin:0}.who,.sub,.does{color:var(--muted)}"
    ".who{padding:0 16px 0 50px;font-size:12px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}"
    ".head{padding:0 16px 4px;display:flex;flex-direction:column;gap:2px}.sub{font-size:14px;line-height:1.45}"
    "h1{font:600 20px/1.25 var(--title)}iframe{display:block;border:0;width:100%;height:10px}"
    ".art{position:absolute;inset:0;width:100%;height:100%;border-radius:inherit;object-fit:cover;"
    "object-position:right top;z-index:-1}.behind{clip-path:inset(6px);filter:url(#cap)}"
    ".rim{clip-path:polygon(evenodd,0 0,100% 0,100% 100%,0 100%,0 0,6px 6px,6px calc(100% - 6px),"
    "calc(100% - 6px) calc(100% - 6px),calc(100% - 6px) 6px,6px 6px)}"
    ".box{display:flex;flex-direction:column;gap:12px}.box>:not(iframe){margin:0 16px}"
    "b{font-weight:600}i{font:11px/1.5 var(--font-sans)}"
    ".name{display:flex;flex-wrap:wrap;align-items:center;column-gap:8px}"
    ".rows{display:flex;flex-direction:column;border:1px solid var(--line);border-radius:10px}"
    ".rows>div{display:flex;gap:10px;padding:8px 12px}.rows>div+div{border-top:1px solid var(--line)}"
    ".rows>div::before{content:'';flex:none;width:14px;height:14px;margin-top:3px;"
    "border:1px solid var(--muted);border-radius:50%}.rows .on::before{border:4px solid var(--accent)}"
    ".rows .hint{flex:1;display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;column-gap:12px}"
    ".tiles{display:grid;grid-template-columns:repeat(var(--n),1fr);gap:8px}"
    ".tiles>div{position:relative;min-width:0;overflow:hidden;border:1px solid var(--line);border-radius:10px}"
    ".tiles i{position:absolute;top:6px;left:6px;padding:0 4px;border-radius:4px;background:var(--surface)}"
    ".tiles img{display:block;width:100%;aspect-ratio:4/3;object-fit:contain}"
    ".tiles p{padding:6px 8px}.tiles .does{display:block;font-size:12px}"
    ".chips,.pair{display:flex;flex-wrap:wrap;gap:8px}"
    ".chips>span,.pair>span,.send{padding:6px 12px;border:1px solid var(--line);border-radius:6px;max-width:100%}"
    ".foot{display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:0 16px}"
    ".type{margin-right:auto;color:var(--muted)}.pair,.send{margin-left:auto}.pair{justify-content:flex-end}"
    # Send has the room of its longest name (``SendWords``).
    ".send{display:grid;justify-items:center}.send>*{grid-area:1/1}.send>:not(:first-child){visibility:hidden}"
    ".pair.told{display:grid;width:100%;grid-template-columns:repeat(auto-fit,minmax(min(100%,180px),1fr))}"
    ".told>span{display:flex;flex-direction:column;justify-content:center;gap:2px;min-height:44px;padding:8px 12px}"
    ".told .does{font-size:12px;line-height:1.4}.on{border-color:var(--accent)}"
    # Over the border every button has: nothing else marks the recommended one of a plain pair.
    ".pair>.on{border-color:var(--accent)}"
    # The card once more at a computer's width: measured, never seen.
    f"main.wide{{position:absolute;left:0;top:0;margin:0;width:{COMPUTER_WIDTH}px;visibility:hidden}}"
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
    "if(!frames.every(f=>f.id in sizes))return;"
    "for(const f of frames){const m=f.closest('main'),tall=e=>Math.ceil(e.getBoundingClientRect().height);"
    # A drawing over the most a frame gets counts whole.
    "sizes[f.id+'_card']=tall(m)+Math.max(0,sizes[f.id]-2000);"
    "sizes[f.id+'_words']=tall(m.querySelector('.head'))}"
    "done({...sizes,height:Math.ceil("
    f"document.querySelector('main').getBoundingClientRect().bottom)+{_AROUND}}})}}))"
)


def _does(answer: Mapping[str, Any]) -> str:
    """What *answer* says beside its name."""
    says = answer.get("effect") or answer.get("hint")
    return f"<span class=does>{html_lib.escape(says)}</span>" if says else ""


def _answers(card: Mapping[str, Any]) -> tuple[str, str]:
    """The answers of *card* as the tray lays them out: over the last line, and on it."""
    say = html_lib.escape
    pictures = (card.get("media") or {}).get("pictures") or {}
    answers = card["answers"]
    # Beside an answer that cannot be taken back none is recommended (``shownAnswers``).
    final = any(a.get("final") for a in answers)
    best = [a.get("recommended") is True and not final for a in answers]
    told = any(a.get("effect") or a.get("hint") for a in answers)

    def name(i: int) -> str:
        tag = "<i>Recommended</i>" if best[i] else ""
        return f'<span class=name><b>{say(answers[i]["label"])}</b>{tag}</span>'

    order = range(len(answers))
    if len(answers) == 2 and not final and not pictures:
        # One press sends (``CardActions.tsx``, ``pressSends``).
        buttons = "".join(
            f'<span{" class=on" if best[i] else ""}>'
            + (name(i) + _does(answers[i]) if told else say(answers[i]["label"]))
            + "</span>"
            for i in order
        )
        return "", f'<div class="pair{" told" if told else ""}">{buttons}</div>'
    if pictures:
        cells = "".join(
            f"<div{' class=on' if best[i] else ''}>"
            f'<img src="{say(pictures.get(answers[i]["id"], ""))}">'
            # The name of an only answer stands on its button alone (``OnlyAnswer.tsx``).
            f"<p>{'' if len(answers) == 1 and not final else name(i)}{_does(answers[i])}</p></div>"
            for i in order
        )
        above = f'<div class=tiles style="--n:{3 if len(answers) == 3 else 2}">{cells}</div>'
    elif told and len(answers) == 1 and not final:
        above = f"<p>{_does(answers[0])}</p>"
    elif told:
        cells = "".join(
            f'<div{" class=on" if best[i] else ""}>'
            f'<span class={"effect" if answers[i].get("effect") else "hint"}>'
            f"{name(i)}{_does(answers[i])}</span></div>"
            for i in order
        )
        above = f"<div class=rows>{cells}</div>"
    elif len(answers) == 1 and not final:
        above = ""
    else:
        cells = "".join(f'<span{" class=on" if best[i] else ""}>{name(i)}</span>' for i in order)
        above = f"<div class=chips>{cells}</div>"
    # Send says the answer it sends; an only answer that cannot be taken back is picked first.
    picked = best.index(True) if True in best else 0 if len(answers) == 1 and not final else None
    names = [] if len(answers) == 1 and final else [a["label"] for a in answers]
    words = [names[picked]] if picked is not None else []
    send = "".join(f"<span>{say(w)}</span>" for w in (*words, "Send", *names))
    return above, f"<div class=send>{send}</div>"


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
    backdrop = ""
    if art := (card.get("media") or {}).get("art"):
        src = html_lib.escape("data:image/svg+xml;charset=utf-8," + quote(art))
        backdrop = f'{_CAP}<img class="art behind" src="{src}"><img class="art rim" src="{src}">'
    say = html_lib.escape
    above, send = _answers(card)

    def face(name: str) -> str:
        return (
            f"<p class=who>From {say(bot)}</p><div class=head><h1>{say(card['title'])}</h1>"
            + (f"<p class=sub>{say(card['subtitle'])}</p>" if card.get("subtitle") else "")
            + f'</div><div class=box><iframe id="{name}" sandbox="allow-scripts" srcdoc="{page}">'
            f"</iframe>{above}</div><div class=foot><span class=type>&gt; Type a reply</span>{send}</div>"
        )

    title = "var(--font-serif)" if look.get("title") == "serif" else "var(--font-sans)"
    return (
        f"<!doctype html>{policy}<style>{root};--r:{look.get('radius', 16)}px;--title:{title};"
        "--line:color-mix(in srgb,var(--ink) 30%,transparent)}"
        f'{_CARD_CSS}</style><script nonce="{nonce}">{_MEASURE_JS}</script>'
        f"<main>{backdrop}{face('phone')}</main><main class=wide>{face('computer')}</main>"
    )


def take(bot: str, card: Mapping[str, Any]) -> tuple[PageImage, dict[str, int]]:
    """The picture of *card* and its measures in CSS pixels, in the narrowest card (``phone``)
    and in the widest (``computer``): how tall its drawing is, the whole card (``phone_card``)
    and its question with the line under it (``phone_words``); and how many ``words`` its
    drawing has to read.

    Blocking, so a caller on the event loop offloads it. An empty picture says why.
    """
    shot = dashboard_verify.Shot(PHONE_WIDTH + 2 * _AROUND, "window.measured")
    image, sizes = dashboard_verify.picture(compose(bot, card), shot)
    if not image.png:
        return image, {}
    tall = {
        w + of: int(sizes[w + of]) for w in ("phone", "computer") for of in ("", "_card", "_words")
    }
    return image, {**tall, "words": page_load(card["body_html"])}
