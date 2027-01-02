---
name: widgets
description: "Load when emitting an `<mcwidget>`: render rich HTML inline in a theme-aware iframe. What the widget frame provides and refuses, the theme variables, links, data-action, artifacts and the lint."
triggers: mcwidget, widget iframe, chart of, chart this, chart it, chart the data, make a chart, create a chart, draw a chart, show a chart, generate a chart, plot chart, bar chart, line chart, pie chart, make it visual, visual explainer, dashboard widget, render widget
---

# Inline widgets (`<mcwidget>`)

An `<mcwidget>` tag in your reply is drawn as a sandboxed iframe in the chat.
Use one when a picture, a chart, a diagram or something to click answers
better than text. Prose, code, a list or a small table read as well in
markdown. Past about 50 KB, write an HTML file and give its absolute path
instead: the dashboard shows a link to it.

## Your design

This is your page to design for this question. Use the whole canvas, in any
layout and look you choose; sentences are fine, and there is no house layout.
You can draw charts and diagrams, and you can build parts that respond, such as
a slider, tabs, steps or a hover readout, with the numbers and the picture
changing live. Use them where they help the reader understand. The result
counts:

- It is written in the language of the person's question.
- It is a finished page, not a note: the answer is the most prominent thing on
  it, so the reader gets it at a glance.
- Every number and claim matches the facts you were given, checked sentence by
  sentence before you show it.
- Every word reads on a phone, including text inside an SVG after the SVG is
  scaled to the phone's width.

The rest of this skill only says what the frame provides and refuses.

## Format

```html
<mcwidget title="Deploy status">
<div>
  <p>order-api is live.</p>
</div>
</mcwidget>
```

- The body is an HTML fragment. `<style>` and `<script>` blocks inside it are
  fine; `<html>`, `<head>`, `<body>` and `<link>` are not.
- The opening tag takes two attributes, `title=` and `slug=`. See "Every widget
  is already an artifact" for `slug=`.
- Put `<mcwidget>` on its own line after a blank line, never glued to a closing
  ``` fence.
- One `<mcwidget>` per visual. Widgets do not nest.

## What the frame provides

- **Tailwind CSS v4**, the browser build, served from the dashboard's own
  origin and ready without setup. Its preflight reset is on, so headings,
  paragraphs and lists start with no size, weight or margin of their own.
  `dark:` utilities follow the frame's mode.
- **Your own CSS** in a `<style>` block or `style=`, **inline SVG**, and
  **inline scripts**, without HTML sanitization, subject to the policy and
  sandbox below.
- **The body** has `margin:0`, `padding:16px`, the system sans-serif font,
  `background:var(--bg)` and `color:var(--text)`. It carries
  `data-mode="light"` or `data-mode="dark"` and no class.
- **The width** follows the chat column, which the person can set, or the
  artifact page. One body meets every width from 320 px, inside the padding on
  a 390 px phone, to past 1100 px on a wide artifact page. The frame grows to
  the height of its content. The expand button shows it almost full-window.

## What the frame refuses

- **No browser storage:** the sandbox has an opaque origin, so `localStorage`,
  `sessionStorage`, cookies and IndexedDB throw; state lives in script variables
  and is gone on reload.
- **No `alert`, `confirm`, `prompt`, downloads, native popups, top navigation or
  parent DOM access:** the sandbox grants only `allow-scripts`, with links
  opening through the dashboard's bridge.

The content policy is `default-src 'none'`, so:

- **No data requests.** `fetch`, XHR and WebSockets fail (`connect-src 'none'`).
  Put every value the widget needs in its HTML.
- **No remote images or fonts** (`img-src data: blob:`, `font-src data:`).
  Use inline SVG or a data URI.
- **No form submission** (`form-action 'none'`). See `data-action` below.
- **No `eval` or `new Function`.** A library that compiles code at run time
  fails.
- **CDN scripts.** The chat frame allows scripts from `cdn.jsdelivr.net` and
  `cdnjs.cloudflare.com`, but a CDN script may still be blocked by the network
  or by a stricter frame, such as a crewmate's dashboard, and the lint cannot
  load it. Use only inline SVG for charts.

## It is shown again, in other themes

Saved widgets are drawn again in Artifacts: their page, the side panel and
the library thumbnails, using the person's light, dark or custom palette.
The dashboard supplies these theme variables:

| Variable | Role |
|---|---|
| `--bg`, `--text` | page background and its text |
| `--card`, `--card-fg` | panel background and its text |
| `--bg-elevated`, `--bg-hover` | raised surface, hover background |
| `--text-strong`, `--muted`, `--muted-strong` | strong text, secondary text, resting icons (in most dark palettes fainter than `--muted`) |
| `--border`, `--border-strong` | borders and dividers |
| `--accent`, `--accent-fg`, `--accent-hover`, `--accent-subtle` | accent, text on the accent, its hover, its tint |
| `--ok`, `--warn`, `--danger`, `--info` | status colours |
| `--ok-subtle`, `--warn-subtle`, `--danger-subtle` | status tints for backgrounds |

- `--surface` is an alias of `--card` and `--surface-secondary` of
  `--bg-elevated`; other theme names are not injected, so
  `var(--panel, #1e1e1e)` paints its fallback unless your CSS defines `--panel`.
- **Set a surface and its text as a pair, or neither.** The body already uses
  `--bg` and `--text`, so a lone `color:#111`, or a lone light background,
  can be unreadable in one of the two modes.
- With Tailwind, use arbitrary values such as `bg-[var(--card)]`. Palette
  classes such as `bg-white` or `text-gray-900` do not follow the theme.
- Content that must also render outside the dashboard keeps a fallback inside
  the variable: `color:var(--text,#111)`.
- `artifact_save` and `artifact_update` warn when content has literal colours
  and no variable. Fix that in the same turn, unless the user asked for a fixed
  palette (brand colours, a print mock); then say so.

## What the dashboard does with it

### Links

Links that leave the page use `target="_blank"` and `rel="noopener noreferrer"`;
a link to `#id` in the same widget has no `target` and scrolls to that element.
Link an identifier (a PR, a commit, a run) to its known `https://` page; when
the URL is unknown, leave plain text. Paste a URL the user shared exactly,
never rebuilt.

### `data-action` fills the chat box

Any clickable element can carry `data-action` and an optional `data-payload`
(a JSON string):

```html
<button data-action="approve" data-payload='{"id":"123"}'>Approve</button>
```

A click PRE-FILLS the chat composer with `[UI] approve: {"id":"123"}`. It never
sends it. The user reads it and presses send; only then do you get it, as a
normal message. So do not say a click submits anything, and do not wait on a
click as if it were a reply. Inputs (`<input>`, `<select>`, `<textarea>`) that
carry a `name`, `id` or `data-field` are collected on the click and merged
into the payload as `formData`.

### Every widget is already an artifact

Each finished `<mcwidget>` without `slug=` is registered as an unpinned
artifact, keyed by the message time and the body, even if nobody opens it.
Incognito and temporary sessions never register one.
Eligible unpinned ones past 200 are pruned oldest first; a star or other
curation keeps one.

- Do not call `artifact_save` on a widget you emitted: it makes a duplicate.
- `slug=` binds the widget to an artifact that exists and skips registration;
  it neither reads nor writes it. To revise one, `artifact_get` it,
  `artifact_update` it, then emit `<mcwidget title="…" slug="<known-slug>">`.

### Density setting

`dashboard.widget_density` (`more` or `less`, default `more`) changes only the
short pointer in your prompt: `less` prefers markdown, `more` draws unasked.
This skill is the same either way.

## The lint

Write the body (or the whole tag) to a file and run the lint beside this file:

```bash
python3 scripts/lint.py body.html --shots <scratch-dir>
```

It draws the body in a headless browser inside the chat frame's policy: 800 px
wide in the light palette, 800 px wide in the dark set of every built-in
palette, and 390 px wide. It prints one JSON list of faults on stdout. If the
list is not empty, fix exactly those items once; a last `more-faults` item
means run it once more. `--shots` saves `light.png`, `dark.png` and `390.png`
in the directory; open all three pictures and fix anything missing or unreadable,
even when the list is empty, because contrast is measured only in dark palettes.
It flags SVG text on a phone only below 8.5 px.

| Fault | Means |
|---|---|
| `script-error` | a script threw, or a script file did not load |
| `resource-error` | an image or another non-script resource did not load |
| `csp-refused` | the frame refused a fetch, `eval` or a remote image |
| `wider-than-frame` | an element runs past the frame's right edge |
| `clipped-390`, `tiny-text-390` | cut off, or SVG text below 8.5 px, 390 px wide |
| `text-past-box`, `overlap`, `arrow-through-box`, `past-viewbox` | parts of an SVG drawing collide or are cut off |
| `low-contrast-dark` | text under 3:1 in a dark palette |
| `unknown-icon`, `icon-from-script` | an icon name in an older widget that draws blank; use inline SVG instead |

Exit codes: 0, the list was printed (it may be empty); 2, the file could not
be read; 3, no browser could draw it, so nothing was measured: say you checked
the code, not the pixels.

## Animation

The `living-ui` skill's gate is the freeze-one-frame test: if one still frame
carries the meaning, the figure stays still. When something moves:

- An animation that runs past about 5 seconds has a pause control.
- Honour `matchMedia('(prefers-reduced-motion: reduce)')` with an equal still
  version: no autoplay, changes without movement.

Load the `living-ui` skill once you decide to move; it covers how motion
feels, keyboard and screen-reader use, and how to check it.
