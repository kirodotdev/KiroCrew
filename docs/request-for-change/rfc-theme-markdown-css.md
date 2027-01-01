---
title: Theme Markdown styles — a scoped styles/markdown.css and GFM callouts for the Markdown file preview
summary: "Accepted by a maintainer on 2026-12-29 ([decision](https://github.com/kirodotdev/KiroCrew/pull/61340#issuecomment-8176962943)); phase 1 is in [#61907](https://github.com/kirodotdev/KiroCrew/pull/61907). Answers [#61336](https://github.com/kirodotdev/KiroCrew/issues/61336). Verified at `b8943d23af`: `overrides.css` is the only stylesheet install accepts, and an unknown file such as `styles/markdown.css` is refused (`_classify_theme_file`), the runtime scoper keeps only single compounds on `body`, `button.primary` and six classes (`_selectorAllowed`), and GFM alerts render as plain blockquotes (`REMARK_BASE_PLUGINS`). Proposes a Level 1 `styles/markdown.css` (pack `formatVersion: 2`) that styles the Markdown file preview only, wrapped by the runtime in an `@scope` block rooted at `.mc-markdown` and bounded by `.mc-md-chrome`, behind its own element allowlist, the existing declaration denylist and refusals for hiding and stacking effects, with every kept declaration `!important` and pack paint kept inside the preview without clipping fixed-position chrome; keeps the font-family ban; suspends with High Contrast; and renders the five GFM alert kinds as `.mc-callout` everywhere."
status: accepted
author: rnoack
created: 2026-12-28
last-audited: 2026-12-29
audited-at: b8943d23af
doc-pr: 61340
implementation-prs: [61907]
tracking-issues: [61336]
supersedes: []
superseded-by: []
---

# RFC: Theme Markdown styles

**Status:** accepted by a maintainer on 2026-12-29
([decision](https://github.com/kirodotdev/KiroCrew/pull/61340#issuecomment-8176962943)).
Phase 1 is in [#61907](https://github.com/kirodotdev/KiroCrew/pull/61907). Building
it changed two points, now folded in: the frame ships without its paint CSS until
phase 2 settles how fixed-position chrome escapes it (§2, *Paint*), and the Mermaid
class strip runs on the render result (§6). This document changes no code. It is
the design that [#61336](https://github.com/kirodotdev/KiroCrew/issues/61336) asks
for before any code. Every claim was checked at `main` `b8943d23af`. Citations name a file and
a symbol, not a line.

## Summary

A Level 1 theme pack may ship one more file, `styles/markdown.css`. Its rules style
the rendered Markdown in the **file preview only** (the Markdown panel). The runtime
wraps every kept rule in an `@scope` block rooted at `.mc-markdown` and bounded by
`.mc-md-chrome`, so a rule can match headings, lists, tables, quotes, links and
callouts inside the preview, and cannot match the rest of the dashboard or the
product's own controls drawn inside the document. Every kept declaration is
marked `!important` so it wins over the product's own utility classes. A
product-owned frame around the preview keeps pack paint inside the preview's box,
while expanded chrome can still cover the viewport. A
second scoper, separate from the `overrides.css` one, keeps only Markdown elements
and a documented class list, and reuses the same declaration denylist plus a few
more refusals. Install validation in `theme_validate.py` mirrors the denylist.

GFM alert callouts (`> [!NOTE]`, `> [!TIP]`, `> [!IMPORTANT]`, `> [!WARNING]`,
`> [!CAUTION]`) render as callouts with stable classes everywhere the shared
renderer runs, with or without a pack.

There is no new setting. Picking the theme turns it on; High Contrast suspends it.

## Motivation

### Current state

- **The only CSS a pack can ship is `styles/overrides.css`.** `_classify_theme_file`
  in `src/kiro_crew/dashboard/theme_validate.py` maps `styles/overrides.css` to
  category `overrides` at level 1; it is the only stylesheet accepted today. An
  unknown path returns `(None, 0)`, so install refuses a pack that holds
  `styles/markdown.css`.
- **The runtime scoper cannot reach Markdown.** `_selectorAllowed` in
  `website/src/hooks/themeCss.ts` keeps a selector only when it is a single compound
  on `body`, `button.primary` or one of six classes in `_ALLOWED_CLASSES`
  (`topbar`, `chat-container`, `sidebar`, `message-bubble`, `input-area`,
  `code-block`), with no combinators, ids or attribute selectors. `h1`,
  `blockquote` or `table` inside the preview are out of reach.
  `website/docs/theming-contract.md` (*Stable hooks*) records that boundary.
- **Fonts go through the manifest only.** `_overrides_font_violation` refuses a
  font token, `font` or `font-family` in `overrides.css` at install, and the runtime
  scoper drops it; `docs/system-specs/modules/themes.md` explains why (the Font
  Family preference reads `--theme-font-sans` / `--theme-font-mono`).
- **High Contrast suspends pack CSS.** `suspendThemeOverrides` in
  `website/src/hooks/useTheme.tsx` keeps the pack's scoped `<style>` out of the
  document while High Contrast is wanted.
- **Dropped rules are reported.** `applyThemeOverrides` in `useTheme.tsx` builds an
  `OverridesDropReport` from `scopeOverridesCss`, and
  `website/src/pages/settings/ThemeDroppedRulesNotice.tsx` shows it on the Display
  settings page.
- **The preview shares its renderer.** `MarkdownPanel` →
  `ContentRenderer` → `MarkdownRenderer` (`website/src/components/`). The Markdown
  is drawn in the main document; only HTML and PDF previews use an iframe
  (`FileRenderers.tsx`). `ContentRenderer` is also used by `ArtifactBody`, and
  `MarkdownRenderer` by chat replies and many panels.
- **The renderer's root has no stable class.** The root `<div>` in
  `MarkdownRenderer` carries `group`, animation classes and `MD_FLOW_ROOT_CLS`
  (Tailwind arbitrary variants from `components/markdown/typography.ts`).
- **The product styles Markdown with unlayered utility classes.** `h1` carries
  `MD_HEADING_CLS[0]` (`text-xl …`), `li` carries `MD_LIST_ITEM_CLS`
  (`text-sm leading-normal …`), and lists and the root add arbitrary variants up
  to specificity 0,4,0 (`MD_FLOW_ROOT_CLS`). `website/src/index.css` emits
  `@tailwind utilities` unlayered on purpose (its header says why). A bare `h1 {}`
  from a pack has specificity 0,0,1 and loses to all of them.
- **No callout plugin.** `REMARK_BASE_PLUGINS` in
  `components/markdown/remarkBase.ts` is `remarkBoundDepth`, `remark-cjk-friendly`,
  `remark-gfm` and its CJK strikethrough companion. `[!NOTE]` stays the first line
  of a plain `<blockquote>`.
- **Authored HTML may carry classes.** `GLOBAL_ATTRS` in
  `components/markdown/sanitize.ts` keeps `class`, passed through `keepInFlow`,
  which strips only position-escaping tokens.

### Problem

People want to restyle the Markdown preview the way editor "CSS snippets" do:
heading sizes, body size and line height, link and quote colors, table borders,
callouts. Variables in `variables.json` reach the preview but restyle the whole
dashboard at once, and `overrides.css` cannot target anything inside a document.

## Goals

1. A pack can style the Markdown file preview's typography, colors, spacing,
   borders and callouts.
2. Pack CSS cannot match anything outside the preview or inside product chrome,
   cannot paint outside the preview's box, and cannot draw over product chrome or
   hide it with `display`, `visibility`, `opacity` or a filter. It can still change
   the layout of a document element that holds chrome (§2, *What stays possible*).
3. Callouts render from standard GFM alert syntax with stable, documented classes.
4. A pack that does not ship the file sees no change.

## Non-goals

- Styling chat replies, artifacts or any other surface (§3 says why).
- Arbitrary user CSS outside a pack (§9, *Alternatives*).
- Changing `overrides.css` or its allowlist.
- New fonts routes beyond the manifest (§4).
- Custom callout kinds beyond the five GFM ones.

## Design

### 1. Root class and class contract

`MarkdownRenderer` gains an optional `themeScope` prop. When it is set, the root
`<div>` also carries `mc-markdown`. Only `MarkdownPanel` sets it (through a
`ContentRenderer` prop), so the class marks exactly the file preview and not an
artifact, which reaches `ContentRenderer` through `ArtifactBody`. Both scope
classes, `mc-markdown` and `mc-md-chrome`, are reserved: `keepInFlow` strips them
from authored HTML on every surface (§6, *Spoofing*), so only the renderer can
open or close the scope.

When `themeScope` is set, `MarkdownRenderer` also draws a product-owned frame
`<div class="mc-md-frame">` around the root. The frame is outside the scope, so
no pack rule matches it. Phase 2 gives it the CSS that keeps pack paint inside the
preview (§2, *Paint*); phase 1 ships the element alone.

Product chrome rendered inside the document carries `mc-md-chrome` on its own root:
code-block toolbars and copy buttons, path and reference chips (`mc-md-ref-chip`),
Mermaid, PlantUML and Excalidraw frames, image controls, the table copy row and
column grips (on the controls only, not the table wrapper, so the table stays
styleable), and the blockquote copy and jump buttons (`CopyableBlockquote`).
Phase 1 lists every such root by reading the `MD_COMPONENTS` map in
`MarkdownRenderer`. That class is the `@scope` lower bound (§2), so pack rules
stop at it. One product rule, `.mc-md-chrome { … }`, sets on every chrome root
the inherited properties chrome relies on (`color`, `font-size`, `line-height`,
`letter-spacing`, `word-spacing`, `font-weight`, `font-style`, `text-transform`,
`text-shadow`, `cursor`, `visibility`) from theme variables, plus `z-index: 1`.
`position: relative` goes only on chrome roots that are otherwise static; a root
that is already positioned, such as a column grip or the blockquote jump button
(`absolute`), keeps its own `position`. A value a pack sets on an ancestor is inherited
only until it meets a declared value, so it stops at the chrome root.

The documented contract, added to `theming-contract.md` as a new *Markdown hooks*
section and treated as API like the six class hooks:

| Hook | What it is |
|---|---|
| `:scope` | the preview root (`.mc-markdown`): body size, line height, color |
| `h1`–`h6`, `p`, `a`, `strong`, `em`, `del`, `hr` | text |
| `ul`, `ol`, `li`, `input[type=checkbox]` (task lists) | lists |
| `table`, `thead`, `tbody`, `tr`, `th`, `td` | tables |
| `blockquote` | quotes that are not callouts |
| `code` (inline), `pre` (authored HTML only) | code; a fenced block is product chrome, styled through `overrides.css`'s `.code-block` |
| `img`, `figure`, `figcaption` | images |
| `.mc-callout`, `.mc-callout-note` / `-tip` / `-important` / `-warning` / `-caution` | a callout and its kind |
| `.mc-callout-title`, `.mc-callout-icon`, `.mc-callout-body` | a callout's parts |
| `.mc-md-footnotes` | the footnote list. A rehype step after `rehypeSanitize` adds it to the footnote `<section>` that `remark-gfm` emits |

### 2. `styles/markdown.css` and its scoper

**File.** `styles/markdown.css`, level 1, category `markdown`, the same byte cap as
`overrides.css`, counted in the same level-1 total. A pack that ships it must
declare `formatVersion: 2`; `_THEME_FORMAT_VERSION` becomes 2 and version 1 packs
keep installing unchanged. An older build then refuses such a pack with "this pack
requires a newer version of Kiro Crew" rather than an unrecognized-file error.

**Runtime scoper.** A new `scopeMarkdownCss` in `themeCss.ts`, beside
`scopeOverridesCss`, returns the same `{ css, dropped, droppedRules }` shape. A
selector is kept when every compound in it, split on descendant, child and sibling
combinators, is one of:

- an element from the table above, optionally with classes from the table and
  single-colon pseudo-classes (`:hover`, `:first-child`, `:nth-child()`, `:not()`
  whose argument passes the same check);
- a class-only compound from the table;
- `:scope`, only as the first compound.

Refused: ids, attribute selectors other than the one task-list form, `*`, `html`,
`body`, `:root`, `:has()`, any `@scope` the pack writes, and every at-rule except
`@media` (recursed into, as today). Pseudo-elements are limited to `::before`,
`::after`, `::marker` and `::first-line`. CSS nesting resolves as it does for
`overrides.css`.

**Declarations.** Each kept rule's body goes through `_DECL_DENY_RE` and the
escape-decoded and `image-set()` checks that `overrides.css` uses. `@scope` bounds
which elements a selector matches, not what they paint or what their children
inherit, so `scopeMarkdownCss` also drops a declaration, after escape decoding and
reading every duplicate (as `_overrides_layout_violation` does), when it sets:

- `display: none`, `pointer-events: none`, `visibility`, or `content-visibility`;
- `position: fixed` or `sticky`, or any `z-index`;
- `display`, `pointer-events` or `position` through `var()` or any function, so
  `--p: fixed; position: var(--p)` is dropped;
- `opacity`, `filter`, `backdrop-filter`, `mix-blend-mode`, `transform`,
  `translate`, `rotate`, `scale`, `zoom`, `perspective`, `clip-path`, `mask` and
  its longhands, `isolation`, `will-change` or `contain`. Each of these either
  fades or hides what is inside, or makes a stacking context that a chrome root's
  `z-index: 1` could not rise out of;
- `animation`, `transition` or any of their longhands (*Winning over product styles*).

The runtime scoper is the boundary for these refusals; install refuses the same
list (below) so an author sees why.

**Winning over product styles.** The product's Markdown classes are unlayered
utilities with specificity up to 0,4,0 (*Current state*). Prefixing `:scope` gives
0,1,1, which still loses to the root's variants and to `[&>li+li]` on lists.
Moving the product's styles to a lower layer would undo the unlayered cascade that
`index.css` keeps on purpose. So `scopeMarkdownCss` marks every kept declaration
`!important`. The Markdown classes are never `!important`, so a pack rule beats
them wherever it matches. Among a pack's own rules, specificity and order decide
as usual. A matched element's authored inline `style` loses too, which in the
reader's own preview is the point. The product's few global `!important` rules
(reduced motion, search highlights, page zoom) could then tie with a pack rule,
so Phase 2 lists each one that reaches the preview and its exit criteria check
that it still wins. `animation`, `transition` and their longhands are refused
outright, so a pack cannot undo the reduced-motion rule.

**The wrapper.** The kept CSS is emitted inside one block:

```css
@scope (.mc-markdown:not(.mc-md-chrome *)) to (.mc-md-chrome) { /* kept rules */ }
```

so `h1 { … }` in the file means "an `h1` in the preview, outside product chrome".
The `:not(.mc-md-chrome *)` guard keeps a `.mc-markdown` drawn inside chrome from
opening a root of its own, whatever wrote it (§6, *Spoofing*). The wrapper is the
enforced boundary for matching; the selector allowlist keeps the contract small
and explainable.

**Paint.** Pack paint must stay inside the preview's box: a descendant's
`position: absolute`, negative margin or `box-shadow` must not paint over the
panel's own controls. `contain: paint` on the whole frame does that, but it also
makes the frame the containing block for `position: fixed` descendants, so an
expanded widget (`WidgetFrame`, `fixed inset-4`) would be clipped to the preview
instead of covering the viewport. Phase 2 therefore picks one of two shapes before
it adds any frame CSS: portal expanded and floating chrome out of the frame, or
clip only an inner layer that holds document content (for example
`overflow: clip`), leaving chrome outside the clip (open question 4). Inside the
box, chrome roots carry `z-index: 1`, and a pack can set no `z-index` and make no
stacking context, so pack content cannot be drawn over chrome.

**What stays possible.** A rule can still size, move or clip a document element
that holds chrome: a `p` with `height: 0; overflow: hidden` hides the chip inside
it, as an `overrides.css` rule can already do to `.chat-container`. That is
layout, and it stays inside the preview's box.

**Browser floor.** `@scope` needs Chrome and Edge 118, Safari 17.4 and Firefox 146
or later. A browser without it ignores the whole `@scope` block, so the pack's
Markdown styles are lost there but nothing leaks out. Phase 2 checks these
versions against the browsers the dashboard supports.

**Install validation.** `_validate_markdown_css` in `theme_validate.py` reuses the
`overrides.css` denylist pass (`_THEME_CSS_DENY_RE`, `_THEME_CSS_FORBIDDEN`, the
viewport and `display:none` / `pointer-events:none` checks, the function-value check
on `display`, `pointer-events` and `position`, escape decoding, nesting depth) and
adds the declaration refusals above. It does not re-implement the positive
allowlist: as for `overrides.css`, install is the explainable denylist and the
runtime scoper is the boundary. The asset descriptor gains `hasMarkdownCss`.

### 3. Surfaces: the file preview only

**Recommendation: file preview only.** The two other candidates were weighed:

- **Chat replies.** A reply's Markdown carries product UI that has to look like the
  product: the run-it-yourself card, blocked-link chips, credential redaction
  cards, session chips, approval code. A pack is already able to style the bubble
  (`message-bubble`); letting it restyle text inside replies makes the transcript a
  surface where content and chrome can be made to look alike. The issue does not
  ask for it.
- **Artifacts.** An artifact's look is part of what its author made, and an artifact
  can be shared. A reader's theme changing its tables or quotes is a surprise for
  the author, and artifacts that bring their own HTML styling would mix with pack
  rules.

The file preview is the user's own document in their own panel, which is exactly
what editor snippets style. Widening later is additive: set `themeScope` on one
more surface, in a PR that amends this RFC.

### 4. Fonts: keep the ban

**Recommendation: `markdown.css` refuses font tokens, `font` and `font-family`**,
with the same `_overrides_font_violation` pass. `font-size`, `font-weight`,
`font-style`, `line-height` and `letter-spacing` are allowed.

A pack's sans and mono faces already reach the preview through `--font-body` and
`--mono`, and the Font Family preference stays the one control that can return the
reader to the system face. A Markdown-only face is a real request; it belongs in
the manifest as a third font role, so the preference can still override it. That
is open question 1, not part of this design.

### 5. High Contrast, Theme Studio preview, dropped rules

- **High Contrast.** `markdown.css` lives in its own `<style>` element
  (`_MARKDOWN_ID`) and `suspendThemeOverrides` suspends it with the
  `overrides.css` element. The "paused for High Contrast" notice covers both.
- **Theme Studio preview.** `rfc-theme-studio.md` (draft) routes every preview
  through `_validate_theme_dir` and the render-time allowlist. `markdown.css` joins
  that path with no new branch: a staged preview runs the same install validation
  and the same `scopeMarkdownCss`. If Studio adds a preview canvas, it needs a
  sample document rendered with `themeScope`.
- **Dropped rules.** `OverridesDropReport` gains a `file` field (`overrides.css` or
  `markdown.css`), and `ThemeDroppedRulesNotice` lists rules per file. The console
  line names the file, as it does today.

### 6. GFM alert callouts

A new `remarkGfmAlerts` plugin joins `REMARK_BASE_PLUGINS` after `remark-gfm`. It
turns a blockquote whose first line is exactly `[!NOTE]`, `[!TIP]`,
`[!IMPORTANT]`, `[!WARNING]` or `[!CAUTION]` (case-insensitive, as GitHub
accepts) into:

```html
<div class="mc-callout mc-callout-note" role="note">
  <p class="mc-callout-title"><span class="mc-callout-icon" aria-hidden="true"></span>Note</p>
  <div class="mc-callout-body">…</div>
</div>
```

- The title is the localized kind name. The icon is a bundled glyph drawn by the
  product's default callout styles (theme variables only), which a pack can
  override.
- Any other `[!word]` stays a plain blockquote, as today.
- The plugin is in the shared list, so chat replies, artifacts and rich-text copy
  render callouts the same way; only pack styling is preview-only.
- **Spoofing.** Authored HTML can already write `class="mc-callout-warning"`
  (`GLOBAL_ATTRS` keeps `class`). That draws a box that looks like a callout,
  which is harmless: a callout is formatting, not a product signal. The two scope
  classes are different. `keepInFlow` strips `mc-markdown` and `mc-md-chrome`
  from authored HTML wherever the shared sanitizer runs. A chat reply, an artifact
  or a relayed channel message therefore cannot open its own `.mc-markdown` root
  and pull pack rules onto a surface §3 excludes. A previewed document cannot mark
  its own content as product chrome to escape pack styling.
- **Classes that do not pass through the sanitizer.** Mermaid turns a `classDef`
  name into a class on an SVG node, so `class A mc-markdown` in a chat reply's
  diagram would put the reserved class on that node. Mermaid's own final DOMPurify
  pass uses Mermaid's config, not `MERMAID_DOMPURIFY_CONFIG`, so a hook there never
  sees the class. Two things stop it instead: a strip step in `mermaidSanitize.ts`
  (`withoutReservedClasses`) removes both reserved classes from the render result
  before it is installed, and the `:not(.mc-md-chrome *)` guard (§2) ignores a root inside the
  Mermaid frame, which is chrome. KaTeX runs with its default `trust: false`, so
  `\htmlClass` is refused.
- **Channels that cannot render callouts.** The Markdown source is unchanged; the
  plugin is render-side only. A channel that receives the text shows what its own
  renderer makes of it, normally a quote whose first line is `[!NOTE]`, which still
  reads. Plain-text copy keeps the source. No channel code changes.

### 7. Where the rules live

| Rule | Code | Doc |
|---|---|---|
| file category, level, cap, format version | `theme_validate.py` | `themes.md` tier table |
| install denylist | `_validate_markdown_css` | `theming-contract.md` *Markdown hooks* |
| runtime allowlist and `@scope` wrapper | `scopeMarkdownCss` | `theming-contract.md` *Markdown hooks* |
| class contract | `MarkdownRenderer`, `remarkGfmAlerts` | `theming-contract.md` *Markdown hooks* |
| authoring guide | — | the `theme-pack-authoring` skill |

## Migration plan

**Phase 1 — callouts and hooks, no pack file.** `remarkGfmAlerts` with default
styles; `themeScope`, the `mc-md-frame` frame and `mc-markdown` on the preview
root; `mc-md-chrome` and its base rule on in-document chrome; the
`.mc-md-footnotes` step; `keepInFlow` and the Mermaid render-result strip remove
`mc-markdown` and `mc-md-chrome`; the class contract in `theming-contract.md`
marked "styled by packs once `styles/markdown.css` ships". Exit criteria: each of
the five alert kinds renders with its classes in the preview, a chat reply and an
artifact; `[!FOO]` stays a blockquote; only the preview root carries `mc-markdown`;
authored `class="mc-markdown"` and `class="mc-md-chrome"` are removed in the
preview, a chat reply and an artifact; a chat reply's Mermaid diagram with
`classDef` / `class A mc-markdown` renders no node with that class.

**Phase 2 — `styles/markdown.css`.** The frame's paint clip (§2, *Paint*), install
category, format version 2, install validation, `scopeMarkdownCss` with the `@scope` wrapper, its own `<style>`
element, High Contrast suspension, per-file dropped-rule report, docs and the
authoring skill. Exit criteria, checked in a real browser: a fixture pack's
`h1 { font-size }` rule beats `MD_HEADING_CLS` and an `li { margin-top }` rule
beats the list's `[&>li+li]` variant in the preview, and neither changes a chat
reply, including a reply whose authored HTML writes `<div class="mc-markdown">`;
a rule on `.mc-md-ref-chip a`, `body`, `#app-root` or `[data-auth]` is dropped and
listed; `position: fixed`, `position: var(--p)`, `display: none`, `opacity` and
`z-index` are refused at install and dropped at runtime; a `color` and
`font-size` set on `:scope` do not reach a reference chip; a `box-shadow` or
negative margin is clipped at the preview's box; an expanded widget in the preview
still covers the viewport; every overlay the preview opens (hover cards, the
copy-failed notice, image menus) is either portaled out of the clip or fits inside
it; a positioned chrome root (column grip, blockquote jump button) keeps its
`absolute` placement; each product `!important` rule that
reaches the preview still applies with the pack on; turning on High Contrast removes the
element; a version 1 pack with the file is refused with the version message; a
version 1 pack without it installs unchanged.

Phase 2 depends on phase 1. Phase 1 is useful alone.

## Backward compatibility

Additive. Version 1 packs and packs without the file are untouched. The root class,
chrome class and callout markup are new. A document that already used a
blockquote starting `[!NOTE]` now renders as a callout, which matches GitHub. An
older build refuses a version 2 pack with a clear message.

## Security considerations

- **Matching is structural.** The `@scope` block (§2) is applied by the runtime,
  not by the pack; a pack cannot write its own `@scope`. Content cannot place
  either bound: `keepInFlow` and the Mermaid render-result strip remove both classes, and a
  root inside chrome is ignored. So no rule can match outside the preview or
  inside product chrome.
- **Inheritance stops at chrome.** `@scope` does not stop inherited values. Each
  chrome root declares the inherited text properties it uses (§1), so a pack's
  `color` or `font-size` on an ancestor does not reach it.
- **Painting stays in the box.** Phase 2's paint clip (§2, *Paint*) holds anything
  a pack moves or shadows to the preview's box, so it cannot cover the panel's own
  controls; phase 2 does not ship without it. Inside the box, chrome sits at `z-index: 1` and a pack can neither set
  `z-index` nor make a stacking context.
- **No hiding chrome by effect.** `display: none`, `pointer-events: none`,
  `visibility`, `content-visibility`, `opacity`, filters, transforms, masks and
  clip paths are refused at install and dropped at runtime, including through
  `var()`. What is not enforced: a pack can still size or clip a document element
  that holds chrome (§2, *What stays possible*).
- **No network.** The same denylist refuses `@import`, remote `url()`,
  `image-set()` with remote strings, `expression()`, `javascript:` and
  `-moz-binding`, raw and escape-decoded. Pack-relative `url()` is rewritten to the
  asset route, as `rewriteOverridesUrls` does.
- **Content cannot opt in or out.** `mc-markdown` and `mc-md-chrome` are
  stripped from authored HTML, so content can neither open a scope root nor
  close one.
- **Two layers, as today.** Install is a denylist with an explainable error; the
  runtime scoper is the boundary.

## Alternatives considered

- **A user-local snippet folder outside packs** (`config_dir()/snippets/*.css`).
  Rejected: it is a second, unversioned CSS surface with no level, no install
  validation step and no place in the trust model; anything it offers a pack can
  offer, and a user can make a one-file pack for their own snippet.
- **A Settings textarea.** Rejected: free text pasted into Settings is the
  easiest place to land CSS someone else wrote, with no review point; it also
  needs storage and sync that packs already have.
- **CSS variables only** (`--md-h1-size`, `--md-quote-border`, …). Kept as the
  product's own default styles read theme variables, but rejected as the pack
  contract: every new property needs a new variable, the list grows without end,
  and it still cannot style callouts or tables in any shape the product did not
  foresee.
- **Widening `overrides.css`.** Rejected: its no-combinator rule is what keeps it
  safe on the whole UI; a separate file with its own scope keeps both contracts
  simple.

## Open questions

1. **A Markdown-only font.** Add a manifest font role (for example `"reading"`)
   read by the preview root, overridable by the Font Family preference? Not needed
   for phase 1 or 2.
2. **Widening surfaces.** Should artifacts opt in later, per artifact or per
   reader? Blocked on a maintainer's call; no phase depends on it.
3. **Print and export.** `markdownPanelPrint.ts` prints the preview. Should a
   pack's `markdown.css` apply to print? This design says no, so a printout looks
   the same for every theme; a maintainer may prefer yes.
4. **How the paint clip spares fixed chrome.** Portal expanded and floating chrome
   out of the frame, or clip an inner content layer only (§2, *Paint*)? Phase 2
   decides this before it adds frame CSS; phase 1 does not depend on it.
