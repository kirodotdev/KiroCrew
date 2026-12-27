#!/usr/bin/env python3
"""lint.py -- draw a widget body the way the chat frame does and list its geometry faults.

    python3 lint.py BODY.html

BODY.html holds a widget body: the HTML that goes inside an ``<mcwidget>`` tag,
or the whole tag. The script draws it three times in a headless Chromium:

* 800 px wide in the light palette, to measure the drawing;
* 800 px wide in the dark set of every built-in palette, to measure contrast;
* 390 px wide, a phone, to find what is cut off or too small to read.

It prints one JSON list on stdout. Each item names a fault the drawing has,
never a taste:

``text-past-box``     a label runs past the edge of the shape it sits in
``overlap``           two labels, or two shapes, partly cover each other
``arrow-through-box`` a line crosses a box that holds neither of its ends
``past-viewbox``      a part is drawn outside its ``<svg>``, so it is cut off
``clipped-390``       text is cut off, or runs off the page, 390 px wide
``tiny-text-390``     SVG text shrinks below 8.5 px 390 px wide
``low-contrast-dark`` text under 3:1 against what is under it, in some dark palette

An empty list means none of these was found, not that the drawing is right.
A last ``more-faults`` item says how many were found past the first 15.

shortcut: the checks are heuristics with known blind spots -- shapes under
14x10 px, lines under 20 px, stacked ``<tspan>`` lines, open paths without
``fill="none"``, parts of a nested ``<svg>`` against the outer one, and text
more than 16000 px down are not measured. Extend a
check when a real widget shows one of them matters.

Contrast is measured against every built-in
palette's dark set (``palettes.json`` beside this file, read from the web app's
stylesheets and pinned by a test), not against one sample palette. Status-hued
text on its own tint (``--ok`` on ``--ok-subtle``, and the same for warn, danger
and info) is judged on its own: the theme picks that pair, so it is reported only
when the widget makes it fainter than the theme's own pairing.

The frame is the living-ui preview's (``living-ui/scripts/harness.py``): the
chat frame's Content-Security-Policy, base body style and ``<mcwidget>`` unwrap
are read from there, so one copy is pinned against the web app. When that skill
was removed, the copy the ``kiro_crew`` package ships is used. The Tailwind
runtime the gateway serves is inlined when this installation has a built one.

The browser is, in order: ``CHROME_PATH``; Kiro's Chromium under the data home
(``browser-harness/chromium/``, installed from Settings -> Browser); a system
Chrome, Chromium or Edge. Nothing reaches the network: the frame's policy
refuses every fetch, no host name resolves and every connection goes to a
closed local port. Chromium's own sandbox cannot start inside Kiro Crew's agent
sandbox, so there, and only there, the browser runs without it; the agent
sandbox still holds the whole process tree.

The browser is driven over a DevTools pipe, which this script opens on Linux
and macOS; elsewhere it draws nothing.

Exit codes: 0 the list was printed (it may be empty); 2 BODY.html could not be
read; 3 nothing could draw it (no browser, or no frame harness), so nothing
was measured -- say that you checked the code, not the pixels.
"""

from __future__ import annotations

import functools
import json
import os
import re
import secrets
import select
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
HARNESS = HERE.parents[1] / "living-ui" / "scripts" / "harness.py"
PALETTES = HERE / "palettes.json"

#: At most this many items, so a broken drawing does not flood the turn; a
#: ``more-faults`` item after them says how many were left out.
MAX_ITEMS = 15

#: The tallest page measured whole, in px; below it, what is under text is not seen.
MAX_PAGE_HEIGHT = 16000

#: One draw's wall-clock limit, in seconds.
DRAW_TIMEOUT = 90

#: The probe's wait after ``load``, in ms: Tailwind restyles on the first mutation.
SETTLE_MS = 1500

#: Shared by every draw. Mirrors the no-egress switches of the gateway's own
#: Dashboard page check (its ``_BROWSER_ARGS``).
BROWSER_ARGS = (
    "--headless",
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
    "--password-store=basic",
    "--use-mock-keychain",
    "--disable-extensions",
    "--disable-sync",
    "--disable-default-apps",
    "--disable-component-update",
    "--disable-background-networking",
    "--disable-breakpad",
    "--disable-dev-shm-usage",
    "--mute-audio",
    "--hide-scrollbars",
    "--host-resolver-rules=MAP * ~NOTFOUND",
    "--proxy-server=http://127.0.0.1:9",
    "--proxy-bypass-list=<-loopback>",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
)


#: The frame's Tailwind ``dark:`` variant (``TAILWIND_V4_DIRECTIVES`` in
#: ``website/src/lib/widgetSrcdoc.ts``).
TAILWIND_DIRECTIVES = "@custom-variant dark (&:where([data-mode=dark], [data-mode=dark] *));"

#: Names the frame aliases to a theme variable (``THEME_VAR_ALIASES``).
ALIASES = {"--surface": "--card", "--surface-secondary": "--bg-elevated"}

#: Runs in the page after the widget. ``__OPTS__``, ``__PALETTES__``,
#: ``__SETTLE__`` and ``__ID__`` are filled in. It writes its findings as JSON
#: into a ``<script type="application/json">`` element, which the driver reads.
PROBE = r"""(function () {
const OPTS = __OPTS__, PALETTES = __PALETTES__, OUT_ID = '__ID__';
function run() {
  const out = [];
  const short = (s) => (s || '').replace(/\s+/g, ' ').trim().slice(0, 40);
  const R = (e) => e.getBoundingClientRect();
  const inside = (a, b, tol = 1) => a.left >= b.left - tol && a.right <= b.right + tol && a.top >= b.top - tol && a.bottom <= b.bottom + tol;
  const area = (r) => Math.max(0, r.width) * Math.max(0, r.height);
  const inter = (a, b) => Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left)) * Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
  const visible = (e) => { const s = getComputedStyle(e); return s.display !== 'none' && s.visibility !== 'hidden' && +s.opacity > 0.05 && (R(e).width > 0 || R(e).height > 0); };
  const mine = (e) => e.id === OUT_ID || e.hasAttribute('data-lint-probe');
  const all = [...document.body.querySelectorAll('*')].filter((e) => !mine(e));
  const svgs = all.filter((e) => e.localName === 'svg' && visible(e));
  // Each part once, under its nearest <svg>: a nested svg's parts are not the outer one's.
  const own = (svg, sel) => [...svg.querySelectorAll(sel)].filter((e) => e.ownerSVGElement === svg);
  const skip = (e) => e.closest('marker,defs,clipPath,mask,pattern,symbol');
  const shapes = [];
  for (const svg of svgs) {
    for (const e of own(svg, 'rect,circle,ellipse,polygon')) {
      if (!visible(e) || skip(e)) continue;
      const r = R(e); if (r.width < 14 || r.height < 10) continue;
      const s = getComputedStyle(e);
      if (s.fill === 'none' && (s.stroke === 'none' || !parseFloat(s.strokeWidth))) continue;
      shapes.push({ e, r, svg });
    }
  }
  // A label's box is its em box, not its line box: a CJK font's line box runs
  // about 1.45em tall, so two lines set 1.6em apart would read as overlapping.
  const emBox = (t) => {
    const r = R(t), m = t.getScreenCTM();
    const em = parseFloat(getComputedStyle(t).fontSize) * (m ? Math.hypot(m.c, m.d) : 1);
    if (!(em > 0) || em >= r.height) return r;
    const mid = (r.top + r.bottom) / 2;
    return { left: r.left, right: r.right, width: r.width, top: mid - em / 2, bottom: mid + em / 2, height: em };
  };
  const texts = [];
  for (const svg of svgs) for (const t of own(svg, 'text')) if (visible(t) && !skip(t) && short(t.textContent)) texts.push({ e: t, r: emBox(t), svg, s: short(t.textContent) });

  if (OPTS.geom) {
    for (const t of texts) {
      const hosts = shapes.filter((s) => s.svg === t.svg && inter(t.r, s.r) >= 0.3 * area(t.r) && area(s.r) < 30 * area(t.r));
      if (!hosts.length) continue;
      const host = hosts.sort((a, b) => area(a.r) - area(b.r))[0];
      if (!inside(t.r, host.r, 1.5)) out.push({ kind: 'text-past-box', text: t.s, detail: 'the label runs past the edge of its box' });
    }
    for (let i = 0; i < texts.length; i++) for (let j = i + 1; j < texts.length; j++) {
      const a = texts[i].r, b = texts[j].r;
      if (inter(a, b) > 0.15 * Math.min(area(a), area(b))) out.push({ kind: 'overlap', text: texts[i].s + ' / ' + texts[j].s, detail: 'two labels overlap' });
    }
    for (let i = 0; i < shapes.length; i++) for (let j = i + 1; j < shapes.length; j++) {
      const a = shapes[i].r, b = shapes[j].r;
      if (inter(a, b) > 0.1 * Math.min(area(a), area(b)) && !inside(a, b) && !inside(b, a)) {
        const la = texts.find((t) => inside(t.r, a)), lb = texts.find((t) => inside(t.r, b));
        out.push({ kind: 'overlap', text: (la ? la.s : shapes[i].e.localName) + ' / ' + (lb ? lb.s : shapes[j].e.localName), detail: 'two shapes partly overlap' });
      }
    }
    for (const svg of svgs) for (const ln of own(svg, 'line,path,polyline')) {
      if (!visible(ln) || skip(ln)) continue;
      const s = getComputedStyle(ln); if (s.stroke === 'none' || ln.getTotalLength() < 20) continue;
      if (s.fill !== 'none' && ln.localName !== 'line') continue;
      const m = ln.getScreenCTM(); if (!m) continue;
      const L = ln.getTotalLength(), pts = [];
      for (let k = 0; k <= 40; k++) { const p = ln.getPointAtLength((L * k) / 40); pts.push(new DOMPoint(p.x, p.y).matrixTransform(m)); }
      const ends = [pts[0], pts[pts.length - 1]];
      const inR = (p, r, pad = 0) => p.x > r.left + pad && p.x < r.right - pad && p.y > r.top + pad && p.y < r.bottom - pad;
      for (const sh of shapes) {
        if (sh.svg !== svg || ends.some((p) => inR(p, sh.r, -3))) continue;
        if (pts.slice(2, -2).filter((p) => inR(p, sh.r, 3)).length >= 2) {
          const lab = texts.find((t) => inside(t.r, sh.r));
          out.push({ kind: 'arrow-through-box', text: lab ? lab.s : sh.e.localName, detail: 'a line crosses this box instead of ending at its edge' });
          break;
        }
      }
    }
    for (const svg of svgs) {
      const sr = R(svg);
      for (const e of own(svg, 'text,rect,circle,ellipse,line,path,polygon,polyline')) {
        if (!visible(e) || skip(e)) continue;
        const r = R(e);
        if (r.right > sr.right + 2 || r.left < sr.left - 2 || r.bottom > sr.bottom + 2 || r.top < sr.top - 2)
          out.push({ kind: 'past-viewbox', text: short(e.textContent) || e.localName, detail: 'drawn outside the svg viewBox, so it is cut off' });
      }
    }
  }
  if (OPTS.narrow) {
    const de = document.documentElement;
    if (de.scrollWidth > de.clientWidth + 2) out.push({ kind: 'clipped-390', text: 'page', detail: `the content is ${de.scrollWidth}px wide in a ${de.clientWidth}px phone view` });
    for (const e of all) {
      if (!visible(e) || e.closest('svg')) continue;
      const s = getComputedStyle(e);
      if ((s.overflowX === 'hidden' || s.overflow === 'hidden' || s.textOverflow === 'ellipsis') && e.scrollWidth > e.clientWidth + 2 && short(e.textContent))
        out.push({ kind: 'clipped-390', text: short(e.textContent), detail: 'the text is cut off at 390px' });
      else if (R(e).right > de.clientWidth + 2 && e.children.length === 0 && short(e.textContent))
        out.push({ kind: 'clipped-390', text: short(e.textContent), detail: 'the text runs off the right edge at 390px' });
    }
    for (const t of texts) {
      const fs = parseFloat(getComputedStyle(t.e).fontSize), m = t.e.getScreenCTM();
      const eff = fs * (m ? Math.hypot(m.a, m.b) : 1);
      if (eff < 8.5) out.push({ kind: 'tiny-text-390', text: t.s, detail: `the svg text shrinks to ${eff.toFixed(1)}px at 390px` });
    }
  }
  if (OPTS.contrast) contrast(out, all, visible, short, R);
  return out;
}

function contrast(out, all, visible, short, R) {
  const parse = (c) => { const m = String(c).match(/rgba?\(([^)]+)\)/); if (!m) return null; const v = m[1].split(/[ ,/]+/).filter(Boolean).map(Number); return { r: v[0], g: v[1], b: v[2], a: v.length > 3 ? v[3] : 1 }; };
  const lum = (c) => { const f = (x) => { x /= 255; return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b); };
  const mix = (fg, bg) => ({ r: fg.r * fg.a + bg.r * (1 - fg.a), g: fg.g * fg.a + bg.g * (1 - fg.a), b: fg.b * fg.a + bg.b * (1 - fg.a), a: 1 });
  const ratio = (a, b) => { const L1 = lum(a), L2 = lum(b); return (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05); };
  const same = (a, b) => a && b && Math.abs(a.r - b.r) <= 1 && Math.abs(a.g - b.g) <= 1 && Math.abs(a.b - b.b) <= 1 && Math.abs(a.a - b.a) <= 0.02;
  const opac = (e) => { let o = 1; for (let n = e; n && n.nodeType === 1; n = n.parentElement || n.parentNode) o *= +getComputedStyle(n).opacity; return o; };
  const isSvg = (n) => n instanceof SVGElement;
  // The paint under a text point, bottom-up: each filled layer with its own alpha.
  const layersAt = (e, x, y) => {
    const stack = document.elementsFromPoint(x, y).filter((n) => (n === e ? !isSvg(e) : !e.contains(n)) && !n.closest('text'));
    const layers = [];
    for (const n of stack) {
      const s = getComputedStyle(n);
      if (isSvg(n) && !/^(rect|circle|ellipse|polygon|path)$/.test(n.localName)) continue;
      const raw = parse(isSvg(n) ? (s.fill === 'none' ? '' : s.fill) : s.backgroundColor);
      if (!raw || raw.a <= 0) continue;
      const own = { ...raw };
      const c = { ...raw };
      c.a *= (isSvg(n) && +s.fillOpacity >= 0 ? +s.fillOpacity : 1) * opac(n);
      layers.push({ c, own });
      if (c.a >= 0.99) break;
    }
    return layers.reverse();
  };
  const probeEl = document.createElement('i');
  probeEl.setAttribute('data-lint-probe', '');
  document.body.appendChild(probeEl);
  const resolve = (value) => { probeEl.style.color = ''; probeEl.style.color = value; return parse(getComputedStyle(probeEl).color); };
  const nodes = all.filter((e) => visible(e) && [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim()));
  const worst = new Map();
  const root = document.documentElement;
  for (const [theme, vars] of Object.entries(PALETTES)) {
    for (const [name, value] of Object.entries(vars)) root.style.setProperty(name, value);
    const page = parse(getComputedStyle(document.body).backgroundColor) || { r: 0, g: 0, b: 0, a: 1 };
    const hues = ['ok', 'warn', 'danger', 'info'].map((hue) => ({ hue, fg: resolve(`var(--${hue})`) }));
    const themeColours = Object.keys(vars).map((name) => resolve(`var(${name})`)).filter(Boolean);
    const themeColour = (c) => themeColours.some((t) => same(c, t));
    for (const e of nodes) {
      const s = getComputedStyle(e), r = R(e);
      const raw = parse(isSvg(e) ? s.fill : s.color); if (!raw) continue;
      const fgOwn = { ...raw };
      raw.a *= opac(e) * (isSvg(e) && +s.fillOpacity >= 0 ? +s.fillOpacity : 1);
      const layers = layersAt(e, r.left + Math.min(r.width / 2, 6), r.top + r.height / 2);
      let bg = page; for (const l of layers) bg = mix(l.c, bg);
      const cr = ratio(mix(raw, bg), bg);
      if (cr >= 3) continue;
      // Status-hued text on the theme's own surfaces and tints (--ok on --ok-subtle,
      // --danger on --card): the theme chose that pair, and the only fix a widget
      // has is to drop the colour. It fails only when the widget draws it fainter
      // than the theme does.
      const hue = hues.find((h) => h.fg && same({ ...fgOwn, a: 1 }, { ...h.fg, a: 1 }));
      const owned = hue && layers.every((l) => themeColour(l.own));
      if (owned && cr >= ratio(mix(fgOwn, bg), bg) - 0.05) continue;
      const key = short([...e.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' '));
      const seen = worst.get(key);
      if (!seen) worst.set(key, { cr, theme, themes: new Set([theme]), hue: owned ? hue.hue : null });
      else { seen.themes.add(theme); if (cr < seen.cr) { seen.cr = cr; seen.theme = theme; } }
    }
  }
  probeEl.remove();
  const total = Object.keys(PALETTES).length;
  for (const [key, w] of worst) {
    const n = w.themes.size;
    const where = n === total ? 'every built-in dark palette' : `${n} of ${total} built-in dark palettes, worst ${w.theme}`;
    out.push({
      kind: 'low-contrast-dark', text: key,
      detail: w.hue
        ? `--${w.hue} text drawn fainter than the theme draws it (${w.cr.toFixed(2)}:1 in ${where}): drop the opacity, keep --${w.hue}`
        : `contrast ${w.cr.toFixed(2)}:1 in ${where} (needs 3:1)`,
      fix: 'raise only this text; a status colour stays that status colour, and an empty marker must still look unlike a filled one',
    });
  }
}

function report() {
  let found;
  try { found = run(); } catch (err) { found = [{ kind: 'lint-error', text: '', detail: String(err && err.message || err).slice(0, 200) }]; }
  const el = document.createElement('script');
  el.type = 'application/json';
  el.id = OUT_ID;
  el.textContent = JSON.stringify(found);
  document.body.appendChild(el);
}
// Armed after load and a settle; the driver grows the viewport to the whole
// page first, since elementsFromPoint sees only what is on screen.
addEventListener('load', () => setTimeout(() => { window[OUT_ID] = report; }, __SETTLE__));
})();"""


class NoBrowser(Exception):
    """Nothing could draw the page."""


def _load_harness() -> Any:
    """The living-ui preview harness as a module, without leaving bytecode beside it.

    The installed sibling skill first; when an owner removed that skill, the copy
    the ``kiro_crew`` package ships. With neither, nothing can frame the widget.
    """
    import importlib.util

    package = package_dir() if not HARNESS.is_file() else None
    shipped = (
        package / "builtin_skills" / "living-ui" / "scripts" / "harness.py" if package else None
    )
    path = HARNESS if HARNESS.is_file() else shipped
    if path is None or not path.is_file():
        raise NoBrowser(
            "the living-ui skill's frame harness is missing, so nothing can frame the widget"
        )
    spec = importlib.util.spec_from_file_location("_living_ui_harness", path)
    if spec is None or spec.loader is None:
        raise NoBrowser(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    before = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = before
    return module


def _data_home() -> Path:
    home = os.environ.get("KIROCREW_HOME")
    return Path(home).expanduser() if home else Path.home() / ".kiro" / "crew"


def browser_candidates() -> list[str]:
    """Browsers to try, in order. Only paths that exist."""
    found: list[str] = []
    env = os.environ.get("CHROME_PATH")
    if env:
        found.append(env)
    root = _data_home() / "browser-harness" / "chromium"
    patterns = (
        "*/chrome-*/chrome",
        "*/chrome-headless-shell-*/chrome-headless-shell",
        "*/chrome-*/chrome.exe",
        "*/chrome-*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    )
    # Newest version first: an update leaves the old directory until it is swept.
    for pattern in patterns:
        found.extend(str(p) for p in sorted(root.glob(pattern), reverse=True))
    for name in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "chrome",
        "msedge",
    ):
        path = shutil.which(name)
        if path:
            found.append(path)
    found.extend(
        (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        )
    )
    unique: list[str] = []
    for path in found:
        if path not in unique and os.path.isfile(path):
            unique.append(path)
    return unique


@functools.lru_cache(maxsize=1)
def package_dir() -> Path | None:
    """The installed ``kiro_crew`` package, or ``None``.

    Imported when this interpreter can; otherwise asked of the interpreter a
    crewmate's shell names in ``KIROCREW_RUNTIME_PYTHON``, as the living-ui
    harness does for its Dashboard mode.
    """
    try:
        import kiro_crew  # type: ignore[import-not-found,unused-ignore]

        return Path(kiro_crew.__file__).parent
    except ImportError:
        pass
    runtime = os.environ.get("KIROCREW_RUNTIME_PYTHON", "").strip()
    if not runtime:
        return None
    try:
        found = subprocess.run(
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args -- no shell; the interpreter is the one the gateway names in the agent's environment after its scrub, and the arguments are this script's own
            [runtime, "-c", "import kiro_crew,os;print(os.path.dirname(kiro_crew.__file__))"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(found) if found else None


def tailwind_runtime() -> str:
    """The built Tailwind runtime the gateway serves to the frame, or ``""``."""
    package = package_dir()
    if package is None:
        return ""
    rel = Path("vendor") / "tailwindcss-browser.js"
    # The universal macOS app ships its bundle once, beside both backends
    # (kiro_crew.served_dist): `backend-dist/dashboard-dist`, not `static/dist`.
    bundles = [package / "static" / "dist"]
    if "backend-dist" in package.parts:
        root = package.parts[: len(package.parts) - package.parts[::-1].index("backend-dist")]
        bundles.append(Path(*root) / "dashboard-dist")
    for bundle in bundles:
        try:
            return (bundle / rel).read_text(encoding="utf-8")
        except OSError:
            continue
    return ""


def page(
    body: str,
    mode: str,
    theme: dict[str, str],
    opts: dict[str, bool],
    palettes: dict[str, dict[str, str]],
    harness: Any,
    tailwind: str,
    out_id: str,
) -> str:
    """One frame document: the chat frame's head, the widget, then the probe."""
    declarations = [f"{name}:{value}" for name, value in theme.items()]
    declarations += [
        f"{alias}:var({target})" for alias, target in ALIASES.items() if alias not in theme
    ]
    theme_css = (
        f":root{{{';'.join(declarations)};color-scheme:{mode}}}"
        "html{background:var(--bg)}body{background:var(--bg);color:var(--text)}"
    )
    runtime = ""
    if tailwind:
        runtime = (
            "<script>" + re.sub(r"</(script)", r"<\\/\1", tailwind, flags=re.I | re.A) + "</script>"
        )
    probe = (
        PROBE.replace("__OPTS__", json.dumps(opts))
        .replace("__PALETTES__", json.dumps(palettes))
        .replace("__SETTLE__", str(SETTLE_MS))
        .replace("__ID__", out_id)
    )
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{harness.FRAME_CSP}">'
        f'<style type="text/tailwindcss">{TAILWIND_DIRECTIVES}</style>'
        f"<style>{harness.BASE_BODY_CSS} {theme_css}</style>"
        f'{runtime}</head><body data-mode="{mode}">\n{body}\n'
        f"<script data-lint-probe>{probe}</script></body></html>"
    )


#: Runs between fork and exec as a fresh interpreter rather than a ``preexec_fn``:
#: DevTools over a pipe reads commands on descriptor 3 and writes replies on 4.
#: The same launcher the gateway's Dashboard page check uses (its ``_LAUNCHER``).
LAUNCHER = (
    "import fcntl, os, sys\n"
    "r, w = int(sys.argv[1]), int(sys.argv[2])\n"
    "a = fcntl.fcntl(r, fcntl.F_DUPFD, 10)\n"
    "b = fcntl.fcntl(w, fcntl.F_DUPFD, 10)\n"
    "os.dup2(a, 3)\n"
    "os.dup2(b, 4)\n"
    "for fd in {r, w, a, b} - {3, 4}:\n"
    "    os.close(fd)\n"
    "os.execv(sys.argv[3], sys.argv[3:])\n"
)


class Browser:
    """One headless browser driven over a DevTools pipe."""

    def __init__(self, path: str, work: Path, no_sandbox: bool) -> None:
        self.next_id = 0
        self.buffer = b""
        self.log = work / f"browser-{secrets.token_hex(4)}.log"
        profile = tempfile.mkdtemp(prefix="profile-", dir=work)
        self.profile = Path(profile)
        argv = [path, *BROWSER_ARGS, "--remote-debugging-pipe", f"--user-data-dir={profile}"]
        if no_sandbox:
            argv.append("--no-sandbox")
        argv.append("about:blank")
        to_child, self.to_browser = os.pipe()
        self.from_browser, from_child = os.pipe()
        # The browser's own home is its profile, so its key store and font cache
        # (``~/.pki``, ``~/.cache``) go with the profile instead of the real home.
        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        env["HOME"] = profile
        with self.log.open("wb") as err:
            self.proc = subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", LAUNCHER, str(to_child), str(from_child), *argv],
                pass_fds=(to_child, from_child),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=err,
                cwd=work,
                env=env,
                start_new_session=True,
            )
        os.close(to_child)
        os.close(from_child)

    def stderr(self) -> str:
        try:
            return self.log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session: str | None = None,
        timeout: float = 30,
    ) -> dict[str, Any]:
        self.next_id += 1
        message: dict[str, Any] = {"id": self.next_id, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        os.write(self.to_browser, json.dumps(message).encode() + b"\0")
        deadline = time.monotonic() + timeout
        while True:
            while b"\0" in self.buffer:
                raw, self.buffer = self.buffer.split(b"\0", 1)
                reply = json.loads(raw)
                if reply.get("id") == self.next_id:
                    if "error" in reply:
                        raise NoBrowser(f"{method}: {reply['error'].get('message')}")
                    result: dict[str, Any] = reply.get("result", {})
                    return result
            left = deadline - time.monotonic()
            if left <= 0:
                raise NoBrowser(f"the browser did not answer {method}")
            ready, _, _ = select.select([self.from_browser], [], [], min(left, 1.0))
            if ready:
                chunk = os.read(self.from_browser, 1 << 16)
                if not chunk:
                    raise NoBrowser("the browser exited")
                self.buffer += chunk

    def measure(self, url: str, width: int, out_id: str) -> list[dict[str, Any]]:
        """Open *url* at *width* and wait for the probe's findings."""
        target = self.call("Target.createTarget", {"url": "about:blank"})["targetId"]
        session = self.call("Target.attachToTarget", {"targetId": target, "flatten": True})[
            "sessionId"
        ]
        try:
            self.call(
                "Emulation.setDeviceMetricsOverride",
                {"width": width, "height": 900, "deviceScaleFactor": 1, "mobile": False},
                session,
            )
            self.call("Page.navigate", {"url": url}, session)
            key = json.dumps(out_id)
            armed = f"typeof window[{key}] === 'function'"
            deadline = time.monotonic() + DRAW_TIMEOUT
            while time.monotonic() < deadline:
                ready = self.call(
                    "Runtime.evaluate", {"expression": armed, "returnByValue": True}, session
                )["result"].get("value")
                if ready:
                    tall = self.call(
                        "Runtime.evaluate",
                        {
                            "expression": "document.documentElement.scrollHeight",
                            "returnByValue": True,
                        },
                        session,
                    )["result"].get("value")
                    height = min(max(900, int(tall or 0)), MAX_PAGE_HEIGHT)
                    self.call(
                        "Emulation.setDeviceMetricsOverride",
                        {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
                        session,
                    )
                    run = f"window[{key}](); document.getElementById({key}).textContent"
                    value = self.call(
                        "Runtime.evaluate", {"expression": run, "returnByValue": True}, session
                    )["result"].get("value")
                    if not isinstance(value, str):
                        raise NoBrowser("the page's probe did not report its findings")
                    items: list[dict[str, Any]] = json.loads(value)
                    return items
                time.sleep(0.25)
            raise NoBrowser("the page did not finish drawing")
        finally:
            self.call("Target.closeTarget", {"targetId": target})

    def close(self) -> None:
        # Asked first: a browser that quits on its own removes the scratch
        # directory it made under TMPDIR, and a killed one leaves it behind.
        if self.proc.poll() is None:
            try:
                self.call("Browser.close", timeout=5)
            except (NoBrowser, OSError):
                pass
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        for fd in (self.to_browser, self.from_browser):
            try:
                os.close(fd)
            except OSError:
                pass
        # The launcher exec'd into the browser, so this pid is the browser itself;
        # its renderers exit when it does.
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=10)
        self._remove_scratch()

    def _remove_scratch(self) -> None:
        """Remove the dir the browser made under TMPDIR for its singleton socket.

        The profile's ``SingletonSocket`` link names it, so only this browser's own
        dir is removed. A browser that exits cleanly removes it itself; one that was
        killed, or a build that does not, leaves it behind.
        """
        link = self.profile / "SingletonSocket"
        try:
            scratch = Path(os.readlink(link)).parent
        except OSError:
            return
        if scratch.name.startswith(("org.chromium.Chromium.", "com.google.Chrome.")):
            shutil.rmtree(scratch, ignore_errors=True)


def open_browser(work: Path) -> Browser:
    """The first candidate that answers over the pipe."""
    if os.name != "posix":
        raise NoBrowser(
            "this lint drives the browser over a DevTools pipe, opened on Linux and macOS only"
        )
    candidates = browser_candidates()
    if not candidates:
        raise NoBrowser("no Chrome, Chromium or Edge was found")
    # Chromium's own sandbox cannot start inside Kiro Crew's agent sandbox (Linux:
    # "No usable sandbox!", macOS: forbidden-sandbox-reinit). There, and only there,
    # it runs without it, as a wrapped Playwright server does
    # (``_with_chrome_sandbox_off`` in ``kiro_crew/mcp_gateway/backend.py``): the
    # agent sandbox still holds the whole process tree.
    no_sandbox = bool(os.environ.get("KIROCREW_SANDBOX_LEVEL"))
    why = ""
    for path in candidates:
        browser = Browser(path, work, no_sandbox)
        try:
            browser.call("Target.getTargets", timeout=30)
            return browser
        except (NoBrowser, OSError) as err:
            browser.close()
            fatal = next((line for line in browser.stderr().splitlines() if "FATAL" in line), "")
            why = f"{path}: {err}" + (f" ({fatal.strip()[:300]})" if fatal else "")
    raise NoBrowser(why)


def lint(body: str) -> list[dict[str, Any]]:
    harness = _load_harness()
    data = json.loads(PALETTES.read_text(encoding="utf-8"))
    light = data["light"][data["default"]]
    dark_default = data["dark"][data["default"]]
    tailwind = tailwind_runtime()
    if not tailwind:
        print(
            "lint: no built Tailwind runtime here; Tailwind classes are drawn unstyled",
            file=sys.stderr,
        )
    found: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="widget-lint-") as tmp:
        work = Path(tmp)
        browser = open_browser(work)
        try:
            passes: tuple[tuple[str, int, dict[str, str], dict[str, bool], dict[str, Any]], ...] = (
                ("light", 800, light, {"geom": True}, {}),
                ("dark", 800, dark_default, {"contrast": True}, data["dark"]),
                ("light", 390, light, {"narrow": True}, {}),
            )
            for mode, width, theme, opts, palettes in passes:
                out_id = "lint-" + secrets.token_hex(8)
                target = work / f"{mode}-{width}.html"
                target.write_text(
                    page(body, mode, theme, opts, palettes, harness, tailwind, out_id),
                    encoding="utf-8",
                )
                found.extend(browser.measure(target.as_uri(), width, out_id))
        finally:
            browser.close()
    unique: list[dict[str, Any]] = []
    keys: set[str] = set()
    for item in found:
        key = f"{item.get('kind')}|{item.get('text')}"
        if key not in keys:
            keys.add(key)
            unique.append(item)
    if len(unique) <= MAX_ITEMS:
        return unique
    dropped = len(unique) - MAX_ITEMS
    return unique[:MAX_ITEMS] + [
        {
            "kind": "more-faults",
            "text": "",
            "detail": f"{dropped} more faults were found and not listed",
            "fix": "fix the items above, then run the lint once more and fix what it lists",
        }
    ]


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0] in ("-h", "--help"):
        print(__doc__.split("\n\n")[1].strip(), file=sys.stderr)
        return 2
    try:
        text = Path(args[0]).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        print(f"lint: cannot read {args[0]}: {err}", file=sys.stderr)
        return 2
    try:
        body, _ = _load_harness().widget_body(text)
        items = lint(body)
    except NoBrowser as err:
        print(f"lint: nothing was drawn, so nothing was measured: {err}", file=sys.stderr)
        print("lint: say you checked the code, not the pixels", file=sys.stderr)
        return 3
    print(json.dumps(items, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
