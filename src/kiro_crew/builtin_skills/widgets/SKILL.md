---
name: widgets
description: "Load when emitting an `<mcwidget>`: render HTML inline as a visual answer with the host's widget kit (a `kc` root: styled parts, charts, steppers, icons) in the dashboard theme, then lint it."
triggers: mcwidget, widget iframe, chart of, chart this, chart it, chart the data, make a chart, create a chart, draw a chart, show a chart, generate a chart, plot chart, bar chart, line chart, pie chart, make it visual, visual explainer, dashboard widget, render widget, widget kit
---

# Visual answers (`<mcwidget>`)

Draw a widget when a picture, a chart or something the user can click explains
better than text. The user does not need to ask for one. Plain prose, code, a
bullet list and a small table stay markdown.

## Output contract

Reply with a short text answer, then one widget. Put the tag on its own line,
after a blank line, never glued to a closing code fence:

```html
<mcwidget title="Short title">
<div class="kc">
  ...
</div>
</mcwidget>
```

- **Always start the body with `<div class="kc">`** and put everything inside
  it. The `kc` class turns the widget kit on. A body without it gets none of
  the kit: no kit styles, no `KC` runtime, no charts.
- The body is an HTML fragment: no `<html>`, `<head>`, `<body>` or stylesheet
  links. The frame's body has 16px padding; the `kc` root stacks its children
  in a column with a 20px gap.
- The explanation goes in your reply text. Inside the widget keep to labels,
  numbers and one-line notes.
- Write the widget in the user's language.
- One `<mcwidget>` per visual. Do not nest widgets.
- Past about 50 KB, write an HTML file and give its absolute path instead.

**Where the kit draws.** The inline chat widget and its bare-widget pop-out
load the kit. In a Remote Crew desktop pane, **Open in new tab** opens the
saved artifact when one exists; that artifact pop-out does not load the kit.
The Artifacts page, a Bot's Dashboard and a published web page also draw
with Tailwind only: kit classes are unstyled and charts stay empty. For a
page the user will publish or keep on a Dashboard, use the theme variables
and Tailwind below, not the kit.

## What the frame has

- **The kit stylesheet**, scoped under `.kc`. Every part below is styled from
  the dashboard theme, so dark, light and custom themes all work.
- **The `KC` runtime**: `KC.chart`, `KC.bind`, tooltips, tabs, steppers and
  slider fills. See `references/interactive.md`.
- **Observable Plot (`Plot`) and d3 (`d3`)**, but only when the body names
  `KC.chart` or `Plot.`. See `references/charts.md`.
- **Lucide icons**: `<i data-lucide="check"></i>` becomes the icon's SVG,
  kit or not. Write the icon in the HTML. An icon a script writes later stays
  blank.
- **Tailwind** utilities, with `dark:` keyed to the frame's mode.

The frame has no network. Put every value in the HTML; a widget cannot fetch
its own data.

## Check it before you show it

Write the body (or the whole tag) to a file and run the lint beside this file:

```bash
python3 scripts/lint.py body.html --shots <scratch-dir>
```

It draws the widget the way the chat does, 800px wide in light and dark and
390px wide, and prints a JSON list of faults. If the list is not empty, fix
exactly those items once. A last `more-faults` item means run it once more.
Then open `light.png`, `dark.png` and `390.png` in the shots directory and look
at them: fix what is cramped, empty, unbalanced or hard to read. One or two
rounds is normal.

| Fault | Means |
|---|---|
| `script-error` | a script threw, or a script file did not load |
| `resource-error` | an image or another non-script resource did not load |
| `csp-refused` | the frame refused a fetch, `eval` or a remote image |
| `wider-than-frame` | an element runs past the frame's right edge |
| `unknown-icon` | no Lucide icon has that name |
| `icon-from-script` | a script adds an unresolved `data-lucide` element, which stays blank |
| `no-kc-root` | kit classes sit outside the `kc` root |
| `clipped-390`, `tiny-text-390` | cut off or too small on a phone |
| `text-past-box`, `overlap`, `arrow-through-box`, `past-viewbox` | an SVG drawing's parts collide or are cut off |
| `low-contrast-dark` | text under 3:1 in a dark palette |

Exit 3 means no browser could draw it: say you checked the code, not the
pixels.

## Pick the shape first

Lead with what the user asked about: the verdict, the failing thing, the
number. Then pick the shape the content has.

| Content | Shape | Read |
|---|---|---|
| Status of several things (CI, deploys, tickets) | header, stats, list with the problem first | `references/status.md` |
| Numbers over time, parts of a whole, a comparison | a Plot chart with one or two stats | `references/charts.md` |
| "How does X work" for a newcomer | a stepper over a diagram | `references/explainers.md` |
| "What if", trade-offs, pricing | controls that update a number and a chart | `references/interactive.md` |
| Choose between options | cards or a table, the pick marked | `.grid` of `.card`, `.card.accent` on the pick |
| A UI idea | a mockup with real controls | the parts below |

Read the matching reference before you write. Combine shapes when the question
has parts.

## The parts

Use these classes. You will rarely need CSS of your own.

**Page.** Open with
`<div class="header"><div class="eyebrow">Topic</div><h1>The answer in one line</h1><p class="lead">One supporting line.</p></div>`,
then `h2` sections.

**Layout.** `.grid` (auto columns, 160px minimum), `.grid.wide` (240px),
`.split` (two columns that stack when narrow), `.row` and `.row.between`,
`.stack` (a column with a 12px gap), `.grow` (takes the free width).

**Surfaces.** `.card` is the default panel (soft tint, no border).
`.card.framed` adds an edge for the one panel that should stand out.
`.card.ok|warn|danger|accent` tint by meaning. `.canvas` is a dotted board for
a diagram. Do not nest cards more than one level.

**Pieces.**

- Big number: `<div class="card stat"><span class="stat-label">Failed</span><span class="stat-value danger-text">1</span><span class="stat-delta down">+1</span></div>` (`.up` is green, `.down` red).
- Badge: `<span class="badge ok"><span class="dot"></span>Passed</span>` (`ok warn danger accent info`).
- Status icon: `<span class="status-icon danger"><i data-lucide="x"></i></span>`.
- Icon tile: `<div class="icon-tile"><i data-lucide="lock"></i></div>`.
- List: `.list > .list-row`, each row a `.status-icon`, a `.grow` holding `.title` and `.sub`, and a `.meta`; `.list-row.danger|warn|active` tints a row.
- Table: `<div class="table-wrap"><table class="table">`; `td.num` right-aligns a number, `tr.hl` marks a row.
- Progress: `<div class="progress"><span class="ok" style="flex:3"></span><span class="danger" style="flex:1"></span></div>`.
- Bars without a chart: `.bars > .bar`, each a label, `.track > .fill` with `style="width:40%"`, and a value.
- Steps: `<ol class="steps"><li class="done"><span class="title">…</span><span class="sub">…</span></li><li class="active">…</li></ol>`.
- Flow: `.flow > .node` with `<i class="arrow" data-lucide="arrow-right"></i>` between nodes; `.node.active` marks one.
- Callout: `<div class="callout warn"><i data-lucide="triangle-alert"></i><div><strong>Next</strong> …</div></div>` (the icon is a direct child).
- Key and value: `<dl class="kv"><dt>Commit</dt><dd class="mono">a1b2c3d</dd></dl>`.
- Buttons: `.btn`, `.btn.primary`, `.btn.ghost`; a segmented control is `.seg > button`, with `aria-selected="true"` or `.active` on the chosen one.
- Text: `.muted .small .mono .num`, and `.ok-text .warn-text .danger-text .accent-text`; `data-tooltip="…"` on any element.

**Icons.** Use current Lucide names: `check`, `x`, `circle-check`,
`circle-x`, `triangle-alert`, `info`, `loader-circle`, `clock`, `lock`,
`key-round`, `server`, `monitor`, `database`, `globe`, `git-branch`,
`git-pull-request`, `arrow-right`, `chevron-left`, `chevron-right`, `play`,
`pause`, `send`. Old names (`alert-triangle`, `loader-2`, `check-circle`) draw
nothing. Use icons, not emoji, for status marks; an emoji is fine as an
illustration. The kit has no spin animation: a running item is a `loader-circle`
icon that stands still, or one you turn with your own `@keyframes`.

## Color

Status colors mean status only: green passed, yellow running or warning, red
failed. `--accent` marks what matters now.

Never write a literal color in a kit widget. Inside `.kc` these exist besides
the theme variables below:

| Variable | Use |
|---|---|
| `--c1` … `--c6` | chart series, the accent and hues turned from it |
| `--surface-1`, `--surface-2` | soft panel tints (a card is `--surface-1`) |
| `--dim` | secondary text |
| `--line`, `--line-strong` | hairlines and borders |

For a chart use `t.palette` and `t.ok` and friends (`references/charts.md`).
For an SVG drawing use `currentColor` and the variables.

### Theme variables (every widget, kit or not)

The frame injects the dashboard's active theme as CSS variables. Only these
names reach it:

| Variable | Role |
|---|---|
| `--bg`, `--text` | page background and text |
| `--card`, `--card-fg` | panel background and its text |
| `--border`, `--border-strong` | borders |
| `--accent`, `--accent-hover`, `--accent-subtle`, `--accent-fg` | accent, its hover, its tint, text on it |
| `--muted`, `--muted-strong` | secondary text; resting icons (in most dark themes fainter than `--muted`) |
| `--ok`, `--warn`, `--danger`, `--info` | status colors |
| `--ok-subtle`, `--warn-subtle`, `--danger-subtle` | status tints |
| `--bg-elevated`, `--bg-hover`, `--text-strong` | raised surface, hover, strong text |

`--surface` is an alias of `--card` and `--surface-secondary` of
`--bg-elevated`. Any other name is undefined in the frame, so
`var(--panel, #1e1e1e)` always paints its dark fallback. The body carries
`data-mode="light"` or `data-mode="dark"`.

These rules hold for every themed HTML document, a saved html artifact too:

- **Set both halves of a pair or neither.** The frame sets
  `body{background:var(--bg);color:var(--text)}`, so a lone `color:#111` is
  unreadable in dark mode.
- **Hardcode nothing.** Content that must also render outside the dashboard
  keeps a fallback inside the variable: `color:var(--text,#111)`.
- With Tailwind, use arbitrary values: `bg-[var(--card)]`,
  `text-[var(--card-fg)]`. Not `bg-white`, `text-gray-900` or `bg-green-50`.
- `artifact_save` and `artifact_update` warn when content carries literal
  colors and no variable. Fix that in the same turn, unless the user asked for
  a fixed palette (brand colors, a print mock); then say so.

## Frame limits

The frame is a sandboxed iframe with this policy:

- **No network.** `fetch`, XHR and WebSockets fail. Script files load only
  from the dashboard itself (the kit's charts) and from `cdn.jsdelivr.net` and
  `cdnjs.cloudflare.com`. Many networks block those two, which leaves the
  widget blank, so do not load a library from them: draw with the kit.
- **No remote images or fonts.** Use an inline SVG, a Lucide icon or a data URI.
- **No form submission.** Use `data-action` (below).
- **No `eval` or `new Function`.** A library that compiles code at run time fails.
- Your own CSS and inline scripts are allowed and are not sanitized.

## Links

Every `<a>` carries `target="_blank"` and `rel="noopener noreferrer"`. Without
`target`, a click goes nowhere or replaces the widget; `rel` keeps the new tab
from reaching back.

Link an identifier (a PR, a commit, a run) to its known `https://` page and
keep the identifier as the label. When the URL is unknown, leave plain text.
Paste a URL the user shared exactly; never rebuild one. A long URL gets a short
label.

## Interaction

Tabs, steppers and controls that update a chart are welcome; see
`references/interactive.md`. Every control must change something the user can
see.

**`data-action` fills the composer; it does not send.** Any clickable element
can carry `data-action` and an optional `data-payload` (a JSON string):

```html
<button class="btn primary" data-action="fix-e2e" data-payload='{"tests":3}'>Fix the 3 failing tests</button>
```

A click PRE-FILLS the chat composer with `[UI] fix-e2e: {"tests":3}`. The user
reads it and presses send; only then do you get it as a normal message. Inputs
with a `name`, `id` or `data-field` are collected into the payload as
`formData`. Never tell the user a click submits anything, and do not wait on a
click as if it were a reply. Offer one or two such buttons, only for a real
next step.

## Animation

Move only when the motion carries information. Freeze one frame: if the
meaning survives, keep it still. Steps in order, change over time and things
flowing may move. Tables, lookups, code and a status panel watched all day
stay still.

- An animation that runs past about 5 seconds has a pause control. The
  stepper's play button is one.
- Honor `prefers-reduced-motion: reduce` with an equal still version. The
  stepper's autoplay is already off then.
- Stop when done. Only a small decorative loop may run forever.
- On a canvas, use `requestAnimationFrame` and size it to `devicePixelRatio`.

How to move is the `living-ui` skill's job. Load it once you decide to move.
If the user wants the picture elsewhere (a slide, Slack, an email), a widget is
the wrong container: make a video or image file.

## Every widget is already an artifact

Each finished `<mcwidget>` without `slug=` is registered as an unpinned
artifact, keyed by the message time and the body, even if nobody opens it.
Incognito and temporary sessions never register one. Unpinned ones past 200
are pruned oldest first; the user's star keeps one.

- Do not call `artifact_save` on a widget you emitted: it makes a duplicate.
- The tag takes two attributes, `title=` and `slug=`. `slug=` binds the widget
  to an artifact that exists and skips registration; it neither reads nor
  writes it. To revise one, `artifact_get` it, `artifact_update` it, then emit
  `<mcwidget title="…" slug="<known-slug>">`.

## Density setting

`dashboard.widget_density` (`more` or `less`, default `more`) only changes the
short pointer in your prompt: `less` prefers markdown, `more` draws unasked.
This skill holds the rules either way.
