---
name: widgets
description: "Load when emitting an `<mcwidget>`: render rich HTML inline with theme-aware styling, so the iframe inherits the dashboard theme instead of clashing with light, dark or custom palettes."
triggers: mcwidget, widget iframe, chart of, chart this, chart it, chart the data, make a chart, create a chart, draw a chart, show a chart, generate a chart, plot chart, bar chart, line chart, pie chart, make it visual, visual explainer, dashboard widget, render widget
---

# Inline widgets (`<mcwidget>`)

You can embed rich HTML in assistant messages using
`<mcwidget title="Title">HTML</mcwidget>`. The dashboard renders each tag as
a sandboxed iframe with Tailwind CSS preloaded. Use this for styled visual
content plain markdown cannot express: charts, color-coded tables, styled
cards, visual summaries, simple interactive probes.

Tailwind is preloaded and ready without any setup — it is served from the
dashboard's own origin, not from `cdn.tailwindcss.com`, which the iframe CSP
does NOT allow. Use only inline SVG for charts and diagrams. Keep their
data and theme-variable colours in the HTML so they need no library or network.

## When to use

- **Use** when styled HTML genuinely helps comprehension — inline SVG charts
  and diagrams, color-coded comparison tables, status cards, before/after
  previews, small interactive probes.
- **Skip it** when markdown already says it: plain prose, a bullet list,
  code, a simple table.
- **Save to file** past about 50 KB: write an HTML file and return its
  absolute path so the dashboard shows a thumbnail / link instead.

## Make it look designed

- **The explanation goes in your reply text; the widget holds only the
  picture.** No sentences inside boxes.
- **You default to cards of text.** For *how does X work*, draw the
  mechanism; for *what are the steps*, draw the flow. Cards are only for lists.
- **Draw the shape the content has**: a sequence as lanes, a flow as arrows,
  a quantity as a chart; cards and tables are for lists. Lead with the part
  the question asks about.
- **Every word reads in light and dark**, dimmed text too: dim with
  `var(--muted)`, not text opacity below 0.6.
- **Nothing clips at 390 px wide.**

## Check it before you show it

Write the body (or the whole tag) to a file and run the lint beside this file:

```bash
python3 scripts/lint.py body.html --shots <scratch-dir>
```

It draws at 800 px in light and dark and at 390 px, and prints a JSON list of
faults. If the list is not empty, fix exactly those items once. A last
`more-faults` item means run it once more. Open `light.png`, `dark.png` and
`390.png` in the shots directory. Check for empty, cramped or unreadable parts.
The lint cannot load CDN scripts; use inline SVG for charts instead.

| Fault | Means |
|---|---|
| `script-error` | a script threw, or a script file did not load |
| `resource-error` | an image or another non-script resource did not load |
| `csp-refused` | the frame refused a fetch, `eval` or a remote image |
| `wider-than-frame` | an element runs past the frame's right edge |
| `unknown-icon` | no Lucide icon has that name |
| `icon-from-script` | a script adds an unresolved `data-lucide` element; the host only inlines icons present when it builds the frame |
| `no-kc-root` | kit classes sit outside a `kc` root and have no styles of their own; for new widgets, use self-contained styles instead |
| `clipped-390`, `tiny-text-390` | cut off or too small on a phone |
| `text-past-box`, `overlap`, `arrow-through-box`, `past-viewbox` | an SVG drawing's parts collide or are cut off |
| `low-contrast-dark` | text under 3:1 in a dark palette |

The icon and kit faults help when editing existing widgets. They are not a
reason to add the kit to a new widget. Use inline SVG for new icons too.
Exit 3 means no browser could draw it: say you checked the code, not the pixels.

## Theme-aware styling (critical)

The widget iframe inherits the dashboard's active theme through CSS
custom properties injected into each srcdoc. Use these variables instead
of hardcoded colors so widgets render correctly on every theme (light,
dark, and user-defined custom palettes).

Core palette (use these first):

| Variable        | Role                            |
|-----------------|---------------------------------|
| `var(--bg)`     | Page background                 |
| `var(--text)`   | Foreground text                 |
| `var(--card)`   | Card / panel background         |
| `var(--card-fg)`| Foreground text on `--card`     |
| `var(--border)` | Borders and dividers            |
| `var(--accent)` | Primary accent / links          |
| `var(--muted)`  | Muted / secondary text          |
| `var(--ok)`     | Success state                   |
| `var(--warn)`   | Warning state                   |
| `var(--danger)` | Error / destructive state       |
| `var(--info)`   | Info / neutral callout (blue)   |

Give colour a job: `--accent` marks what matters now, and status colours
mean status.

Extended palette (also available):

| Variable                | Role                                                |
|-------------------------|-----------------------------------------------------|
| `var(--bg-elevated)`    | Raised surface above `--bg` (headers, modals)       |
| `var(--bg-hover)`       | Hover state for interactive backgrounds             |
| `var(--text-strong)`    | High-contrast text emphasis                         |
| `var(--muted-strong)`   | Resting icons; in most dark themes fainter than `--muted` |
| `var(--border-strong)`  | High-contrast border for emphasis                   |
| `var(--accent-hover)`   | Hover state for accent elements                     |
| `var(--accent-subtle)`  | Tinted background using accent (badges, highlights) |
| `var(--ok-subtle)`      | Tinted ok background (success banners)              |
| `var(--warn-subtle)`    | Tinted warn background (warning banners)            |
| `var(--danger-subtle)`  | Tinted danger background (error banners)            |

With Tailwind, use arbitrary values: `bg-[var(--card)]`,
`text-[var(--card-fg)]`, `border-[var(--border)]`. Avoid `bg-gray-900`,
`text-white`, `bg-white`, etc — they clash the moment the user switches
themes.

Only the names in these two tables reach the sandboxed frame; a parent
theme override cannot add more. Two common names are aliased for you:
`--surface` resolves to `--card` and `--surface-secondary` to
`--bg-elevated`. Any other name (`--surface-raised`, `--panel`, ...) is
undefined inside the frame, so `var(--panel, #1e1e1e)` always paints its
dark literal and is unreadable on a light theme.

The frame marks the active scheme as `data-mode="light"` or `data-mode="dark"`
on `<body>`; Tailwind `dark:` utilities read it. The body carries no class, so
a widget's own `.light` or `.dark` rule styles only the widget's own elements.

### The theme contract

These rules apply to **every artifact-bound HTML document**, not just
inline widgets — a page generated by a script and pushed via
`artifact_save` / `artifact_update` or the `kirocrew artifact` CLI
renders in the same themed iframe:

- **Never set one half of a foreground/background pair.** The iframe
  injects `body{background:var(--bg);color:var(--text)}` defaults, so a
  lone hardcoded `color:#111` lands on a dark canvas in dark mode (and a
  lone light `background` swallows themed light text). Set both halves,
  or neither.
- **Hardcode nothing; fall back instead.** Content that must also render
  standalone (outside the dashboard, where no theme vars exist) keeps a
  literal fallback inside the var: `color:var(--text,#111);
  background:var(--bg,#fff)`. Inside the dashboard the theme wins;
  standalone, the fallback reproduces the intended palette.
- **The renderer has a last-resort fallback, not a licence.** When a widget
  carries a hardcoded light background (`bg-white`, `bg-<hue>-50|100|200`, a
  light `#hex`) and references no `var(--…)` at all, a dark dashboard renders
  it on a neutral light canvas with dark text instead of white-on-white.
  That is a readability floor for content that already slipped through: it
  cannot honor the user's palette, it turns off the moment a single theme var
  appears, and it does nothing for a dark hardcoded palette. Write to the
  contract above; never design for the fallback.
- `artifact_save` / `artifact_update` attach a `⚠️` hint when widget/html
  content carries literal colors (`#hex` / `rgb()` / `hsl()`) and no
  `var(--…)` reference. Treat that hint as a defect to fix in the same
  turn — **unless the user explicitly asked for a fixed palette** (brand
  colors, a print-faithful mock): the heuristic cannot distinguish
  deliberate branding, so honor the user's choice and say the hint was
  intentionally not applied.

## Format

```html
<mcwidget title="Deploy status">
<div class="p-4 rounded-lg" style="background:var(--card);color:var(--text);border:1px solid var(--border)">
  <div class="text-sm font-semibold" style="color:var(--ok)">✅ Green across all stages</div>
  <div class="text-xs" style="color:var(--muted)">last build 08:42 UTC</div>
  <div class="text-xs">
    <a href="https://github.com/example-org/example-repo/pull/1234"
       target="_blank" rel="noopener noreferrer"
       style="color:var(--accent)">#1234</a>
  </div>
</div>
</mcwidget>
```

The opening tag takes two attributes: `title=` and `slug=`. A `slug=` binds the
impression to an artifact that already exists and suppresses registration; omit
it for new content.
Put `<mcwidget>` on its own line after a blank line, never glued to a closing ``` fence.

## Every widget is already an artifact

Each finalized `<mcwidget>` without `slug=` is auto-registered on the backend,
keyed idempotently by message timestamp and a fingerprint of the widget body
(two identical bodies in one message are one artifact), even if never viewed.
Incognito and temporary sessions never register widgets. Unpinned auto-registered
widgets are pruned oldest-first past 200; the user's star keeps one out of the sweep.

Do **not** call `artifact_save` on emitted content: it creates a duplicate and
returns a warning. `slug=` only binds an impression; it skips registration and
neither reads nor writes the artifact. To revise one, call `artifact_get`, then
`artifact_update` to persist a new version, and re-emit with
`<mcwidget title="…" slug="<known-slug>">`.

Rules:

- One `<mcwidget>` per visual payload — don't nest widgets.
- Keep the body self-contained: Tailwind classes, inline `style=`, or a
  short `<style>` block are all fine. Inline `<script>` is permitted for
  small interactions. Use only inline SVG for charts, with a fixed `viewBox`
  and theme variables. Do not load a chart library from a CDN.
- When editing an existing widget, the chat frame's script policy allows only
  two CDN hosts: `cdn.jsdelivr.net` and `cdnjs.cloudflare.com`. A CDN script
  may still be blocked by the network or a stricter frame, such as a welcome
  brief. The lint cannot load it. Allowed does not mean available.
- The iframe CSP is `default-src 'none'`, which forbids more than script
  sources: there are **no network calls** (`connect-src 'none'`, so `fetch`,
  XHR and websockets fail), **no remote images or web fonts** (`img-src data:
  blob:`, `font-src data:` — use inline SVG or a data URI), **no form
  submission** (`form-action 'none'` — use the `data-action` event path
  below), and **no `eval`** (`'unsafe-eval'` is not granted, so a library that
  compiles at runtime is dead on arrival). Pass every value the widget needs
  in its HTML; a widget cannot fetch its own data. A silently blank widget is
  usually one of these.
- Your widget's own CSS is NOT sanitized: the CSP above is the only
  control on it. `website/src/lib/cssSanitize.ts` filters only the theme
  variable VALUES the dashboard injects into the frame, so do not rely on
  it to strip anything you write.

## Links

**Always open links in a new tab.** Every `<a>` inside an `<mcwidget>` MUST
carry `target="_blank"` AND `rel="noopener noreferrer"`. The widget iframe
is sandboxed; without `target="_blank"`, navigation either fails silently
or replaces the iframe content with the link target — both broken UX. The
`rel` attribute is non-negotiable for security: it blocks reverse-tabnabbing
and prevents the destination from accessing `window.opener`.

Style links with `style="color:var(--accent)"` (or Tailwind
`text-[var(--accent)]`) for theme-correct contrast. Add `hover:underline`
or `underline` based on density — long copy benefits from underline,
chips / badges look cleaner without.

```html
<a href="https://github.com/example-org/example-repo/pull/1234"
   target="_blank" rel="noopener noreferrer"
   style="color:var(--accent)">#1234</a>
```

**Render identifiers and bare URLs as links** to their known canonical `https://`
targets, keeping the identifier as the label. If a canonical URL is unknown, leave
the identifier as plain text rather than guessing.

For chat messages, paste the full URL the user shares; never reconstruct.

When the visible label can be made shorter than the URL (e.g. a long doc
title), use a meaningful label (`<a href="…">Migration design doc</a>`)
rather than dumping the raw URL.

## Animation

Move only when the motion itself carries information. The test: freeze one
frame. If the meaning survives, keep it still.

| Content | Animate? | Example |
|---|---|---|
| Change over time | Yes | a CI queue growing |
| Steps in order | Yes | one request walking the stack |
| Things flowing | Yes | messages entering a queue |
| Before / after | Yes | old vs new layout |
| Space, 3D | Yes | an architecture diagram turning |
| The user asked for animation | Yes | a playful scene |
| Lookups, tables | No | a PR list |
| Code, prose | No | a diff, a report |
| Something watched all day | No | a status panel |

Every animation:

- Has a play / pause control, unless it runs under ~5 seconds and stops.
- Honours `matchMedia('(prefers-reduced-motion: reduce)')`: show an
  equal still version instead, such as every step labelled side by side.
- Stops when it is done. Only small decorative loops may run forever.
- On Canvas, uses `requestAnimationFrame` and sizes the canvas to
  `devicePixelRatio`, so it stays sharp and pauses in a hidden tab.
- Carries every value it needs in the HTML: the frame blocks runtime
  fetches (see Rules).

How to move is the `living-ui` skill's job. Once the test above says move,
load it: it covers how motion feels, where the eye goes, where words sit,
keyboard and screen-reader use, and how to check the result before you show
it. It never picks a colour, a font or a shape.

If the user wants to take it elsewhere (a slide, Slack, an email), a widget is
the wrong container: render a video or GIF file instead.

## Interactive widgets

Widgets can send events back to the agent. Add `data-action` and an
optional `data-payload` (JSON string) attribute to any clickable element:

```html
<button data-action="approve" data-payload='{"id":"123"}'>Approve</button>
```

When clicked, the dashboard PRE-FILLS the chat composer with a message of
the form `[UI] approve: {"id":"123"}`; it never sends it on its own. The
user reviews the text and presses send, and only then does the agent
receive it as a normal message and respond with text, a new widget, or
both. Do not tell the user a click "submits" anything, and do not wait on a
click as if it were a reply: nothing arrives until they send.

Form inputs (`<input>`, `<select>`, `<textarea>`) carrying a `name` (or
`id`, or `data-field`) are auto-collected on click and merged into the payload as
`formData`. Use this for creation forms: render pre-filled elements, the
user adjusts values, clicks the action button, then sends the pre-filled
message, and the agent receives every field.

Styling for interactive controls (consistent with the dashboard chrome):

- Buttons: `text-xs py-1.5 px-3.5 rounded-md` + theme-var background.
- Labels: `text-[11px]` + `text-[var(--muted)]`.
- Inputs: `text-sm px-2.5 py-2 rounded-md` + `bg-[var(--bg)]` +
  `border-[var(--border)]`.
- Zero hardcoded hex colors. Use the theme variables above for every
  background, foreground, and border.

## Density config

`cfg.dashboard.widget_density` (`more` / `less`, default `more`) controls
the wording of the short pointer that lives in the system prompt. `less`
biases against widgets by default; `more` encourages them. Users can flip
this in dashboard settings. Either way, this skill holds the full rules —
the main prompt only discovers that `<mcwidget>` exists.
