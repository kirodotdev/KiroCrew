"""The page the connected-server connect callback answers in the person's browser tab.

``GET /api/connected-servers/callback`` (:mod:`.connected_servers`) finishes a connect
in the tab the server sent back here, and this module draws what that tab then
shows: connected, declined, failed, or a link that is spent or expired. It is a
page of its own, not the dashboard: the tab may be the system browser the
desktop app opened, which holds no dashboard token and loads no bundle.

The look is the dashboard's default theme (``website/src/styles/theme-palettes.css``,
``kiro-light`` and ``kiro-dark``), chosen by ``prefers-color-scheme``, with the
Kiro ghost mark (:mod:`kiro_crew.brand_mark`). A connected tab closes itself
after a moment, which a browser allows for a tab a script opened (the dialog's
*Sign in*); when it does not, the page says to close it.

Every word is fixed text or a name the gateway already holds (its own product
name, the server's name from the connect), HTML-escaped; nothing comes from the
request. The page's own policy admits its inline style, its one script by hash
and the mark's ``data:`` image, and nothing else.
"""

from __future__ import annotations

import base64
import hashlib
import html
from typing import NamedTuple

from aiohttp import web

from kiro_crew.brand_mark import GHOST_MARK_URI

#: How long a connected tab stays up before it tries to close itself.
CLOSE_AFTER_MS = 2500
_DEFAULT_PRODUCT = "Kiro Crew"


class _Copy(NamedTuple):
    tone: str
    title: str
    body: str
    hint: str


def _copy(kind: str, server: str, product: str) -> _Copy:
    if kind == "connected":
        return _Copy(
            "ok",
            f"Connected to {server}",
            f"{product} can now list and open your Crews on {server}.",
            f"This tab closes by itself. If it stays open, close it and go back to {product}.",
        )
    if kind == "denied":
        return _Copy(
            "err",
            "Not connected",
            f"Access to {server} wasn't allowed, so {product} didn't connect.",
            f"You can close this tab. To try again, connect from {product}.",
        )
    if kind == "failed":
        return _Copy(
            "err",
            "Couldn't connect",
            f"{server} didn't finish the sign-in.",
            f"Close this tab and go back to {product}: it says why, and you can try again.",
        )
    return _Copy(
        "warn",
        "This sign-in link no longer works",
        "It was already used, or it is more than 10 minutes old.",
        f"Close this tab and connect again from {product}.",
    )


#: Lucide's circle-check, circle-x and clock, as the dashboard draws them.
_ICONS = {
    "ok": '<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>',
    "err": '<circle cx="12" cy="12" r="10"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/>',
    "warn": '<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',
}

_SCRIPT = f"setTimeout(function(){{window.close()}},{CLOSE_AFTER_MS});"
_SCRIPT_HASH = base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode()

#: The kiro-light and kiro-dark tokens this page uses, by their dashboard names. The dark
#: ``--ok`` is lifted from the badge's ``#008543``, which reads at 3:1 on the dark card.
_STYLE = """
:root{color-scheme:light dark;--bg:#ffffff;--card:#ffffff;--text:#4a464f;--text-strong:#19161d;
--muted:#5e5966;--border:#e4e4e7;--accent:#8e48ff;--accent-fg:#ffffff;
--ok:#008543;--ok-subtle:rgba(0,133,67,.12);--danger:#d92544;--danger-subtle:rgba(217,37,68,.1);
--warn:#a38a00;--warn-subtle:rgba(163,138,0,.1);--shadow:0 12px 28px rgba(0,0,0,.12)}
@media (prefers-color-scheme:dark){:root{--bg:#19161d;--card:#211d25;--text:#dcdadf;
--text-strong:#f2f1f4;--muted:#938f9b;--border:#352f3d;--ok:#2fbf71;--ok-subtle:rgba(0,133,67,.15);
--danger:#f94359;--danger-subtle:rgba(249,67,89,.12);--warn:#e0b94d;--warn-subtle:rgba(224,185,77,.12);
--shadow:0 12px 28px rgba(0,0,0,.45)}}
*{box-sizing:border-box}
html,body{margin:0;min-height:100%}
body{min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px 16px;
background:var(--bg);color:var(--text);
font:400 14px/1.55 "Space Grotesk",-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{width:100%;max-width:420px;background:var(--card);border:1px solid var(--border);
border-radius:14px;padding:28px 24px 24px;box-shadow:var(--shadow)}
.brand{display:flex;align-items:center;gap:10px;margin-bottom:24px}
.mark{width:32px;height:32px;border-radius:9px;background:var(--accent);display:grid;
place-items:center;flex-shrink:0}
.mark img{width:20px;height:20px}
.product{font-weight:600;color:var(--text-strong)}
.state{width:44px;height:44px;border-radius:50%;display:grid;place-items:center;margin-bottom:14px}
.state svg{width:24px;height:24px;fill:none;stroke:currentColor;stroke-width:2;
stroke-linecap:round;stroke-linejoin:round}
.ok{background:var(--ok-subtle);color:var(--ok)}
.err{background:var(--danger-subtle);color:var(--danger)}
.warn{background:var(--warn-subtle);color:var(--warn)}
h1{margin:0 0 6px;font-size:19px;line-height:1.3;font-weight:600;color:var(--text-strong);
overflow-wrap:anywhere}
p{margin:0;overflow-wrap:anywhere}
.hint{margin-top:16px;padding-top:14px;border-top:1px solid var(--border);font-size:13px;
color:var(--muted)}
"""


def _csp(with_script: bool) -> str:
    script = f"script-src 'sha256-{_SCRIPT_HASH}'; " if with_script else ""
    return (
        "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
        f"{script}base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )


def render(kind: str, server: str = "", product: str = _DEFAULT_PRODUCT) -> str:
    """The page for *kind* (``connected``, ``denied``, ``failed``, ``stale``) as HTML."""
    esc = html.escape
    copy = _copy(kind, server.strip() or "the server", product)
    script = f"<script>{_SCRIPT}</script>" if kind == "connected" else ""
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<meta name='referrer' content='no-referrer'>"
        f"<title>{esc(copy.title)} · {esc(product)}</title><style>{_STYLE}</style></head>"
        f"<body><main data-kind='{esc(kind)}'>"
        f"<div class='brand'><span class='mark'><img src='{GHOST_MARK_URI}' alt=''></span>"
        f"<span class='product'>{esc(product)}</span></div>"
        f"<div class='state {copy.tone}' aria-hidden='true'>"
        f"<svg viewBox='0 0 24 24'>{_ICONS[copy.tone]}</svg></div>"
        f"<h1>{esc(copy.title)}</h1><p>{esc(copy.body)}</p>"
        f"<p class='hint' role='status'>{esc(copy.hint)}</p>"
        f"</main>{script}</body></html>"
    )


async def callback_page(
    kind: str, server: str = "", *, status: int = 200, headers: dict[str, str]
) -> web.Response:
    """The callback's answer: :func:`render`."""
    return web.Response(
        status=status,
        text=render(kind, server),
        content_type="text/html",
        headers={
            **headers,
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": _csp(kind == "connected"),
        },
    )
