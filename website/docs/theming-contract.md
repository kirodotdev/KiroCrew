# Theming / Customization Contract

The dashboard is fully themable. A **theme** ranges from a color palette
(Level 0) up to a full experience pack; a color theme is the degenerate case of
a pack. Themes are a **standalone subsystem built on `useTheme`**, not apps.
Source of truth: the in-repo system spec
[`docs/system-specs/modules/themes.md`](../../docs/system-specs/modules/themes.md).
This document is the **frontend pack-author contract**; the spec governs the
end-to-end subsystem (install pipeline, validation, routes, security model).

## The rule for contributors

**Pack manifest versioning:** every `theme.json` MUST declare
`"formatVersion": 1` (integer). Kiro Crew rejects packs with a missing value or
an unknown major with an explicit "this pack requires a newer version of
Kiro Crew" error. Author against the current major; breaking manifest changes
bump it.

**Every new UI element MUST be themable at least at the color layer.** Style it
with the theme CSS custom properties or Tailwind classes mapped to them,
**never** a hardcoded `#hex` / `rgb(...)` / `rgba(...)` literal.

```tsx
// don't
<div style={{ background: '#16213e', color: '#fff' }} />
<div className="bg-gray-900 text-white" />

// do
<div style={{ background: 'var(--card)', color: 'var(--card-fg)' }} />
<div className="bg-[var(--card)] text-[var(--card-fg)]" />
```

The 61 CSS variables are the single source of truth for color. They are the
customization surface a theme (built-in, custom, or installed) can set.

**Fills are flat.** The brand system is flat: a new decorative gradient fill
(`linear-`, `radial-`, or `conic-gradient` used as a background or surface
color) on chrome, a dialog, or an exported image such as a share card is a UX
review finding. A fill is one solid token, or the brand purple `#7c3aed` on an
outward-facing artifact. "Looks premium" is not an exception; a gradient also
bands under every social platform's re-encode. Functional gradients are not
fills and are fine: `mask-image` scroll-edge fades, loading shimmer, and the
streaming glow. So are the shipped gradient mechanisms — the appstore gradient
art in `components/appstore/gradient.ts` (which reads as content, not chrome)
and the session `'gradient'` color mode. So is what remains of the **crew gradient** that the maintainer decision `docs/decisions/2026-10-28-the-crew-gradient-marks-crew-mode-surfaces.md` admits as the one mark of a chat run by a crew: a purple-to-blue (`--aim` to `--info`) TEXT gradient on conductor mode's welcome title (`.conductor-mode-title-text`) and on the pressed composer chip's label, plus the transient turn-on effect (`ConductorModeEffect`), all in `src/styles/crew-mode.css`. Conductor mode's fills are flat: the ghost badge (`.crew-grad`) is a solid `--aim` disc and the current crew card (`.crew-card`) a flat `--aim` tint. The gradient is not a style for anything else. The UX review lane
(`.github/workflows/ux-review.yml` and its fork variant) applies this rule.
Theme blocks in `src/styles/design-tokens.css` and `src/styles/theme-palettes.css` also set a few non-color properties that are
deliberately NOT on the allowlist: the font tokens (`--font-body`, `--mono`)
and radii are injected as fixed defaults by `buildCustomThemeCss` (fonts are a
pack-level L1 surface, not per-color-mode data), and the `--search-highlight*`
trio is an internal find-in-page surface not exposed to theme packs.

**`buildCustomThemeCss` also fills the allowlisted colors a pack OMITS.** Fonts
and radii are not the only thing it emits. Because `variables.json` requires only
`--bg`, `--text` and `--accent`, a valid pack can leave ~50 tokens unset, and an
unset token inherits from the bare `:root` in `src/styles/design-tokens.css` — which carries the DARK
palette and has no light counterpart. A pack with a light `--bg` would therefore
paint dark-mode surfaces under its own light palette. So the builder derives the
gap from the pack's own palette: surfaces and borders as small steps from `--bg`
toward `--text`, the muted ramp at 75/85% of that axis, a foreground on a
saturated fill picked black-or-white by that fill's luminance, and the designed
syntax/diff sets taken from the built-in theme of the matching polarity. Only
omitted tokens are filled, so a declared value always wins, and only
`[data-theme="custom-*"]` selectors are written, so no built-in palette moves.
The author-facing detail lives in the `theme-pack-authoring` skill.

**A card must carry its own edge.** `--card` is not guaranteed to differ from
`--bg`: in `kiro-light` both are `#ffffff`, because the canvas is white and the
shell (nav rail, sessions list) steps back onto `--panel` instead. So a `bg-card`
surface that sits directly on the page and has no `border`, `ring`, or `shadow`
paints nothing visible there — it "works" in every other theme and ships invisible
in that one. `scripts/check-kiro-light-cards.mjs` renders the core dashboard routes
and every built-in app page (one per `src/apps/builtinRegistry.ts` entry) in
kiro-light and fails CI on such a surface (`docs/ci/kiro-light-card-gate.md` at the
repo root). A new page is covered once it is added to that script's route list,
with fixtures for the API answers it needs to render. The rule for a new component: a `bg-card` box on
`--bg` gets a `border-border`, a `ring-1 ring-border`, or a `shadow-*`, the way the
settings cards already do. The one surface that deliberately stays borderless (the
user bubble) is handled by a kiro-light-scoped hook in `src/styles/chat-transcript.css`, and
`src/test/kiroLightShellHooks.test.ts` pins that list; a new borderless card is a
second hook there, not an unmarked exception. A Liquid Glass pane (`components/Glass.tsx`,
below) is not one: the top bar's search trigger, readout capsule and Request a Feature
pill are glass, and the material draws its own lit edge on every canvas. The inverse
holds too: a `bg-bg`
well nested inside a `bg-card` container is the same pair of values seen from the
other side, so a code or output block that relies on the well being darker than its
card gets the same `border-border` — and a `hover:bg-card` on a row that sits on
the page is not a hover at all in this theme; hover states use `bg-bg-hover`.

**Polarity-fixed variables are not roles.** A few `src/styles/liquid-glass.css` variables are read
from `data-mode` (the polarity `useTheme` paints), not from the theme, and a pack
cannot override them: `--glass-tint`, `--glass-band` (and its plain base
`--glass-band-plain`, the one glass token a pack MAY set in `variables.json`: its
default stays polarity-fixed, and every other glass token stays pack-proof),
`--glass-edge` and `--glass-hairline` — the fill, the top/bottom light bands, the
side-line / in-pane-divider hairline, and the half-pixel dark sliver outside each
lit band (none has a focus form: a pane looks the same whether or not a control
inside it has focus) that
the Liquid Glass surfaces (the composer dock and everything in it, the mobile
Settings search capsule, the session list's and the crew roster's search field,
the top bar's search trigger, readout capsule and Request a Feature pill)
lay over their blurred backdrop (the pane draws no ring:
lit top and bottom, a line down each side). The tint is a ladder of five
thicknesses, `--glass-tint-ultrathin` / `-thin` / `-regular` / `-thick` /
`-ultrathick`, each a polarity-fixed `rgba()`: a pane picks one with the
`thickness` prop on `components/Glass.tsx`, which puts `glass-<step>` on the
host, and that class sets `--glass-tint` (what the primitive paints) and
`--glass-tint-step` (the step's plain tint). Blur moves with it (2 / 4 / 8 / 14 /
28px, owned by `Glass.tsx`), so a thickness is one material step, never a blur or
an alpha chosen at a call site; `thin` is the default and the pre-ladder recipe.
The colours are tuned so a pane over the plain page keeps one overall colour
across the ladder (light `#f8f8f8` over white): the tint whitens as the alpha
rises. The hue modifiers `glass-accent` / `glass-warn` / `glass-danger` /
`glass-hover` / `glass-faded` (the picked chip, the incognito chip, the offline
readout capsule, a hovered pane, a receding row) mix into `--glass-tint-step` on
the host, so they land on the pane's own thickness and follow the polarity too.
The three hue modifiers also mix the same hue, at the same share, into
`--glass-band-plain` (the polarity's plain band) and set `--glass-band`, so the
lit top and bottom edges of a tinted pane are lit in its hue; a white band on
an accent pane read as a white frame in light mode and a grey edge in dark.
They are fixed on purpose — the glass must read as a lit pane on any light
palette and as smoked glass on any dark one — the same reasoning as the neutral
`glass-shadow` rest shadow. Adding one of these takes a `:root` line plus a
`[data-mode="light"]` line and no allowlist work; adding a color a pack should be
able to change takes the role path below.

**Settings icon tiles are fixed unless a pack opts in.** The `--tile-*` set
behind the Settings section icons (`src/styles/liquid-glass.css`) is not on the
allowlist. It is fixed on purpose: a section's tile is an identity mark, so by
default it is the same system hue, with one white glyph ink, in every theme,
custom ones included. An installed pack may opt in to its own palette with one
`theme.json` key:

```json
"settingsTiles": "palette"
```

The default is `"fixed"`, and install refuses any other value. In a pack that
opts in, each hue reads a palette role instead, and its glyph reads that role's
own `-fg` ink, so the rail follows the roles the pack already sets.
`buildCustomThemeCss` emits that mapping only for such a pack, on the tile
element itself (`[data-icon-tile]`, set by `SidePanelLayout`), so a `--tile-*`
hue read anywhere else keeps its fixed value: the global-memory avatar
(`MemoryStoreCard`) paints `--tile-blue` in every theme. An editor theme has no
`theme.json` and keeps the fixed hues.

The opt-in mapping (`SETTINGS_TILE_ROLES` in `src/hooks/themeCss.ts`):

| Tile hue | Fill | Glyph |
|---|---|---|
| gray | `--muted` | `--muted-fg` |
| blue, teal | `--info` | `--info-fg` |
| green | `--ok` | `--ok-fg` |
| indigo | `--accent` | `--accent-fg` |
| orange | `--warn` | `--warn-fg` |
| pink, purple | `--aim` | `--aim-fg` |
| red | `--danger` | `--danger-fg` |

The glyph's contrast is the role pair's. A role the pack omits keeps the `:root`
pair. An ink the pack omits is derived (above): black or white on a saturated
fill, which clears 4.5:1 on any opaque fill, and `--bg` on the gray tile's
`--muted`, which reads as well as the pack's own secondary text does on its page.
An ink the pack declares is used as written, as it already is on that role's
filled buttons. `src/test/SidePanelLayout.iconTile.test.tsx` pins that every hue
the Settings tabs use maps onto an allowlisted role and that role's own ink, that
sparse packs declaring no ink clear 4.5:1 on every tile, that a pack without the
key gets no mapping, and that no stylesheet rule reassigns a `--tile-*` hue for
a custom theme.

## Adding a new color role

When you genuinely need a new color role, add the variable to **both** sides in
parity (a parity test guards drift), then define it in **every** built-in theme:

- Frontend: `ALLOWED_CSS_VARS` in `src/hooks/themeCss.ts`
- Backend: `_THEME_CSS_VARS_SET` (built from `_THEME_CSS_VARS`) in
  `src/kiro_crew/dashboard/theme_validate.py`

`--glass-band-plain` is allowlisted but its default comes from `liquid-glass.css`'s
two polarity lines, not from per-theme blocks.

Never introduce a one-off literal instead of a variable.

Both sides are checked from Python: in `test/test_theme_css_security.py`,
`TestAllowlistParity` parses `ALLOWED_CSS_VARS` out of `themeCss.ts` and
asserts set equality with the backend `_THEME_CSS_VARS_SET`;
`TestCssVarsSetSync` asserts the required roles and the shadow roles are in the
backend set and that an unknown name is not, and `TestStripToAllowedVars` asserts the
filter keeps known keys, drops unknown ones, and drops unsafe values. The CSS
parsers on the two sides are pinned against each other by a shared fixture,
`test/fixtures/theme_css_corpus.json`: `test/test_theme_install.py`
(`TestCssParserCorpus`) asserts the `installAccepts` column and
`src/test/themeCssCorpus.test.tsx` asserts the `runtimeKeeps` column of the same
cases, so a future divergence between them fails a test rather than a user. The
two parsers differ by design (install-time is a denylist, runtime is a positive
allowlist), which is exactly why the corpus pins both verdicts.

`src/test/PhasedViewTheme.test.tsx` guards the other drift direction: it parses
`index.css` and its `src/styles/` partials for every custom property any theme block defines, and asserts a view
references no token that does not exist. A `var(--nope, #16213e)` fallback would
otherwise always win and silently ignore the active theme.

**The MCP App surface is a consumer of this token set.**
`src/lib/mcpAppTheme.ts` maps the tokens onto SEP-1865's `McpUiStyleVariableKey`
set and hands them to a null-origin app iframe as `hostContext.styles.variables`
(the theming handoff, spec'd in
[`docs/system-specs/modules/mcp-apps.md`](../../docs/system-specs/modules/mcp-apps.md)).
So renaming a color role reaches this map too: `mcpAppTheme.test.ts` parses
`ALLOWED_CSS_VARS` out of `themeCss.ts` and asserts every `--color-*` source in
`COLOR_TOKEN_MAP` is a member, so a rename that misses the map fails a test rather
than silently un-theming apps. Two reads there are **not** allowlisted tokens and
are deliberate: `--font-body` (feeding `--font-sans`) and `--mono` (feeding
`--font-mono`) are read as the host-fixed font defaults `buildCustomThemeCss`
injects, so an installed pack's faces reach the app; they are the same host-fixed
defaults called out above, not a theme-customizable per-color surface.

**The four status roles map symmetrically**, and that is load-bearing. Every
`--color-background-{info,success,warning,danger}` gets the `-subtle` wash; every
`--color-text-*` / `--color-border-*` / `--color-ring-*` gets the strong hue. That
keeps both pairings an app can build legible — strong hue on its own wash, and
strong hue on `--color-background-primary`. A `-fg` token (`--info-fg`,
`--danger-fg`, …) is the ink for a SOLID fill and is `#000` in most themes, so it
never belongs on a `--color-text-*` key: `--color-text-info` read `--info-fg` once
and rendered black-on-dark in every dark theme.

**Reading resolved tokens: key the read on `themeVersion` ALONE.** Anything that
resolves tokens off `document.documentElement` (`getComputedStyle`, i.e.
`readThemeVars` / `readMcpAppStyleVariables`) must memoize on
`useTheme().themeVersion` and **not** on `theme` / `colorTheme`. Those two change
during RENDER, while `applyTheme` writes `data-theme` in a `ThemeProvider`
effect — and React flushes child effects before parent ones, so a read keyed on
them resolves the OUTGOING palette one commit early. `themeVersion` is bumped by
the same effect that writes the attribute, so a read keyed on it sees the palette
that mode actually renders. Where a mode NAME travels beside the palette, keep
both in one memoized value so they cannot be read independently
(`McpAppFrame`'s `themeSnapshot`).

Some sites still key on the three-dep spelling and are **not** fixed here — find
them with `grep -rn '\[theme, colorTheme, themeVersion\]' src/`, plus
`hooks/useSessionPalette.ts`, which spells it `[themeMode, colorTheme, themeVersion]`
(a `useLayoutEffect`, same ordering). A grep rather than a list on purpose: a cited line goes stale silently, and
the dep array IS the defect, so the pattern is the honest locator. Each takes an
extra early read that the `themeVersion` re-read then corrects, and none pairs a
mode name into a wire payload, so the residue is a transient frame rather than a
stuck value — which is why they are recorded here rather than changed in a PR
about MCP apps. Do not copy the three-dep spelling into a new site.

**Where each wash comes from is not symmetric, and follows the dashboard.**
`--ok-subtle`, `--warn-subtle` and `--danger-subtle` are stored per theme and are
read directly. `--info` has no stored companion in the 61 — `bg-info-subtle` is
derived in `src/tailwind-theme.css` as
`color-mix(in srgb, var(--info) 12%, transparent)` — so `COLOR_TOKEN_MAP` derives
`--color-background-info` the same way, from `INFO_WASH` of the resolved
`--info`, rather than adding a 62nd variable to the customization surface. One
wash, one definition: an app's info fill and the dashboard's own
`bg-info-subtle` surfaces cannot drift into two visibly different washes of one
hue, and `mcpAppTheme.test.ts` parses `src/tailwind-theme.css` to keep the two
percentages equal. A pack that wants a different info wash retunes `--info`,
which moves both. Adding the stored token later is still open — the customization
surface only ever grows safely, because a pack install REJECTS unknown keys and so
cannot shrink.

## What is / isn't customizable

| Tier | Surface |
|---|---|
| **L0 Color** | the 61 CSS vars (dark + light) |
| **L1 Brand** | logo, favicon, welcome image, desktop splash art, wordmark, botName, fonts, code scheme, scoped `overrides.css` |
| **L2 Experience** | sandboxed overlays, topbar, audio, persona |

Out of contract: app structure/routing, functional-control behavior, security
chrome, and anything outside the CSS-var set + the `overrides.css` selector
allowlist.

**L2 overlay stacking.** A pack's `assets.overlays` render inside the dashboard
shell's own stacking context, strictly below the top bar (`OVERLAY_Z_MAX` in
`src/lib/themeDecorLayer.ts`, derived from the header's z-indexes), whatever
`zIndex` the manifest asks for — so a `fullscreen` overlay decorates the chat
surface but never paints over the header's controls. The `topbar` asset
is the opposite by design: it is branding laid OVER the header strip and stays
above it. The `body::before` / `body::after` idiom in `overrides.css` is not
covered by this rule: it paints at the document root and therefore over the
whole shell, header included.

**L2 overlay triggers.** An overlay's `trigger` is `continuous`, `activate`, or
`idle-<N>s`. An `idle-<N>s` overlay mounts after N seconds without input and
unmounts on the next one. Input is a key press, a pointer press, or a wheel or
touch scroll anywhere in the dashboard: inside a scroll container, and in the
built-in terminal, which stops propagation of the events it consumes, so
`ThemeExperienceLayer` listens in the capture phase. Under
`prefers-reduced-motion: reduce` no overlay mounts at all.

## Brand identity

An installed L1/L2 theme can brand the main left command palette without CSS or
executable code. Put the display label in `theme.json` and use the conventional
packaged asset names:

```json
{
  "level": 1,
  "branding": { "botName": "KIRO CREW" }
}
```

```text
branding/logo.svg       # left command-palette mark
branding/favicon.svg    # browser-tab icon
branding/welcome.svg    # brand mark on a new chat's welcome screen
branding/splash.svg     # desktop app's boot splash, while the gateway starts
branding/wordmark.svg   # reserved brand artwork for supporting surfaces
```

`logo` accepts `.svg` or `.png`; `favicon` accepts `.ico`, `.png`, or `.svg`;
`welcome` accepts `.svg`, `.png`, `.webp`, or `.gif` (256 KB), and an animated
WebP/GIF/SVG plays in place; under `prefers-reduced-motion: reduce` it holds its
first frame, like the loader art. The welcome screen shows `welcome`, else `logo`,
else the stock ghost, in the 48px hero slot. `splash` accepts `.svg` or `.png`
(512 KB) and takes the place of the ghosts on the desktop app's next boot
splash, over the theme accent; under `prefers-reduced-motion: reduce` an
animated SVG holds still on one frame. Without it the stock splash stays.
The backend serves only validated files from the installed pack, and the label is
trimmed to 48 printable characters. When an asset or label is absent, the shell
falls back independently to its configured Kiro Crew branding. Compiled edition
branding registered through `registerThemeBranding()` has precedence over an
installed pack. `useShellBranding` in `src/shell/branding.ts` owns that order.

## Fonts

A pack ships faces in `theme.json`'s `fonts` list, tagging each with the **role**
it feeds — `sans` (proportional) or `mono`. Absent means `sans`, so a pack written
before roles existed keeps its meaning.

```json
"fonts": [
  { "family": "Manrope",       "file": "manrope-400.ttf", "weight": 400, "role": "sans" },
  { "family": "Manrope",       "file": "manrope-600.ttf", "weight": 600, "role": "sans" },
  { "family": "IBM Plex Mono", "file": "plex-400.ttf",    "weight": 400, "role": "mono" }
]
```

Files live under `styles/fonts/` as `.woff2` or `.ttf`, at most
`_THEME_MAX_FONTS` faces across both roles, each within the per-file cap.

Each role fills a token — `--theme-font-sans`, `--theme-font-mono` — and
Settings → Display → Appearance → **Font Family** reads through them:

| Option | Resolves to |
|---|---|
| Sans | the pack's `sans` face, else Kiro Crew's own proportional stack |
| Mono | the pack's `mono` face, else Kiro Crew's own monospace stack |
| System | the OS face — no token, so a pack cannot reach the body font here |
| OpenDyslexic | the bundled OpenDyslexic stack — no token, so a pack cannot take this accessibility choice away; it supplies its own monospace face too |
| Atkinson Hyperlegible | the bundled Atkinson Hyperlegible Next / Mono stack — no token, so a pack cannot take this accessibility choice away; it supplies its own monospace face too |
| Custom | the family the user types (`resolveCustomFontFamily`), bypassing the pack's sans token |

`--mono` reads the mono token too, so code blocks, inline code and diffs follow a
pack's monospace face without the user having to switch the whole UI to
monospace. That applies under every option except OpenDyslexic and Atkinson
Hyperlegible, System included —
System governs the body font, not the code font. The terminal is separate: it reads its family from a
Settings field, not from CSS, so a pack never changes it.

**`overrides.css` must not declare a font.** Declaring `--font-body`, `--mono`,
either role token, or `font` / `font-family` on a whole-UI surface (`body`,
`html`, `*`, `:root`) is **rejected at install** and dropped at runtime. Such a
pin lands the font below where the Font Family preference is applied, so the
user's Mono/System choice would silently stop working with nothing on screen
explaining why. A `font-family` on ONE allowlisted surface (`.topbar`,
`.code-block`, `button.primary`) is fine — that is theming, not a pin.

A pack **already installed** with such a pin keeps working: the rule is applied when
a pack is *installed*, not when an installed pack is re-read, so the theme still
loads and keeps its colours. Its font pin is dropped when the stylesheet is scoped,
so the typeface falls back to the built-in stack until the face moves into the
`fonts` list. Re-installing the pack surfaces the rejection message that explains
what to change.

## Code scheme

A Level-1 or Level-2 pack may name the Shiki scheme that code blocks, diffs and
the file viewer use in each mode:

```json
"codeTheme": { "dark": "one-dark-pro", "light": "one-light" }
```

A name must be one the dashboard build bundles (Shiki's bundled schemes, plus
the Pierre schemes such as `pierre-dark` and `pierre-light-soft`); a pack ships
no scheme file. A Level-0 pack's `codeTheme` is ignored. A mode left out, or
a name the build does not bundle, keeps the stock `pierre-dark` / `pierre-light`
scheme for that mode, and nothing is refused at install. Switching packs
re-renders the open code views in the new pair.

## Stable hooks

An L1 pack's `overrides.css` may only target the surfaces below. This is the list
that the source comments citing this file point at, and it is the runtime
boundary, not a style suggestion: `scopeOverridesCss` in
`src/hooks/themeCss.ts` DROPS every rule whose selector group does not pass, so a
rule aimed at anything else never reaches the document.

**Six class hooks** (`_ALLOWED_CLASSES`):

| Class | Where it is applied |
|---|---|
| `topbar` | the header shell (`shell/topbar/shellHeader.tsx`) |
| `sidebar` | the conversation-list cards: the chat session list (`ChatSidebar.tsx`) and the Crew Members roster (`members/MembersPageRoster.tsx`), both via `LIST_SHELL_CLS` in `components/listShell.ts` |
| `chat-container` | the chat scroll region (`pages/chat/TranscriptScrollShell.tsx`) |
| `message-bubble` | a user or assistant turn (`pages/chat/UserMessage.tsx`, `pages/chat/AssistantMessage.tsx`), the pinned card that stands in for a user turn (`pages/chat/PinnedPrompt.tsx`), and a Bot's live typing bubble (`components/chat/CrewmateLiveActivity.tsx`) |
| `input-area` | the composer (`ChatInput.tsx`) |
| `code-block` | a rendered fenced block (`components/CodeBlock.tsx`) and a fenced block shown with a credential masked (`RedactedCodeBlock` in `components/RedactionCards.tsx`) |

Do not rename or drop one of these classes when refactoring the component that
carries it. There is no compiler reference to break, so the only signal is a
shipped pack quietly losing its styling. Keep the comment next to the class too:
it is what tells the next reader the class is API.

**Element hooks** (`_ALLOWED_ELEMENTS` is `''`, `body`, `button`):

- **`button.primary`** is a special case: a bare `button` selector is rejected, and
  a `button` compound is kept ONLY when it also carries `.primary`. So a pack can
  restyle the primary action and cannot restyle every button in the app.
- **Bare `body`** is allowed, but only bare: `body`, `body::before`, `body::after`
  (a single-colon `:before` / `:after` is tolerated). Any class on `body`, or any
  other pseudo-element on it, is rejected. The two pseudo-elements exist for the
  decorative-overlay idiom (a scanline, a vignette).
- The empty-string element means a class-only compound such as `.topbar:hover`,
  which is the normal case.

**Forbidden classes** (`_FORBIDDEN_CLASSES`, rejected even when chained onto an
otherwise-allowed compound): `token`, `credential`. These name credential-bearing
chrome, and a pack that could restyle them could hide or spoof them.

**Selector shape.** Every selector in a comma group must pass, and each one must
be a single compound:

- **No combinators.** Whitespace, `>`, `+` and `~` are all rejected, so
  `.topbar .btn` never applies. Style the hook itself, not its descendants.
- **No ids and no attribute selectors** in the compound. This is what blocks
  `#app-root` and `[data-auth]`.
- **One optional `[data-theme="…"]` prefix** may lead the selector, with or without
  a leading `html`, and it is stripped before the compound is checked. So
  `[data-theme="mytheme-dark"] .topbar` and `html[data-theme="mytheme-dark"] body`
  are both fine, but a second prefix is not.
- Chained classes and pseudo-classes on the SAME base are fine
  (`.topbar:hover`, `.message-bubble.mine`). Single-colon pseudo-classes are
  ignored by the check.

An `@media` block is recursed into with its wrapper preserved and its inner rules
filtered the same way; every other at-rule is dropped. A kept rule that nests rules
(CSS Nesting) keeps its own declarations, and each inner rule is checked as the
selector the browser resolves it to: `&` is the parent, and an inner selector
without `&` is a descendant of the parent, which the no-combinator rule refuses.
So `.topbar { &:hover { … } }` is kept and `.topbar { .other { … } }` is dropped.
A kept rule's declaration
body is then denylisted (`@import`, `expression()`, `javascript:`, `-moz-binding`,
an external `url()`, an `image-set()` with an http(s) or protocol-relative string),
both raw and after CSS escape-decoding, so an escaped token
cannot hide from the scoper.

**Install-time forbidden selectors.** The backend has its own, independent check.
`_THEME_CSS_FORBIDDEN` in `src/kiro_crew/dashboard/theme_validate.py` rejects a
pack outright if its `overrides.css` contains any of `iframe`, `script`,
`[data-auth]`, `.token`, `.credential`, `#app-root`, matched case-insensitively
against both the raw text and a comment-stripped, escape-decoded copy. The same
module also rejects rules that could hijack the viewport or block interaction
(`z-index` above 9999 or set through `var()` or another function,
`display:none`, `pointer-events:none`, a viewport-covering `position:fixed`: all
four sides pinned at 0 through physical or logical insets, or a width or height of
50 or more in a viewport unit or `%`), with an exemption for purely decorative
`body::before` / `body::after`. It reads names and values after CSS
escape-decoding, and reads a nesting rule's own declarations as well as its inner
rules.

The two layers are deliberately different models: install-time is a denylist that
refuses the pack with an explainable error, and the runtime scoper is the positive
allowlist that is the actual enforced boundary. A rule that slips past the former
still gets dropped by the latter.

## Markdown hooks

> Styled by packs once `styles/markdown.css` ships (the theme Markdown styles
> RFC, [#61340](https://github.com/kirodotdev/KiroCrew/pull/61340), phase 2).
> Until then no pack CSS reaches them; `overrides.css` still cannot.

The rendered Markdown in the **file preview** (the Markdown panel) carries the
hooks below. They are API like the six class hooks: do not rename or drop one
when refactoring the renderer.

| Hook | What it is |
|---|---|
| `:scope` | the preview root, `.mc-markdown`: body size, line height, colour |
| `h1`–`h6`, `p`, `a`, `strong`, `em`, `del`, `hr` | text |
| `ul`, `ol`, `li`, `input[type=checkbox]` (task lists) | lists |
| `table`, `thead`, `tbody`, `tr`, `th`, `td` | tables |
| `blockquote` | quotes that are not callouts |
| `code` (inline), `pre` (authored HTML only) | code; a fenced block is product chrome, styled through `overrides.css`'s `.code-block` |
| `img`, `figure`, `figcaption` | images |
| `.mc-callout`, `.mc-callout-note` / `-tip` / `-important` / `-warning` / `-caution` | a callout and its kind |
| `.mc-callout-title`, `.mc-callout-icon`, `.mc-callout-body` | a callout's parts |
| `.mc-md-footnotes` | the footnote list: `rehypeMarkdownHooks` adds it to the footnote `<section>` that `remark-gfm` emits, after the sanitizer |

Where they come from (`components/markdown/themeHooks.ts`):

- **`mc-markdown`** is on the root of `MarkdownRenderer` only when its
  `themeScope` prop is set, and only `MarkdownPanel` sets it (through
  `ContentRenderer`). A chat reply and an artifact (`ArtifactBody`) never carry
  it. The root sits inside a product-owned `<div class="mc-md-frame">`, which is
  outside the scope.
- **`mc-md-chrome`** marks the root of every product control drawn inside a
  rendered document: code, diff, Mermaid, PlantUML and Excalidraw blocks, path,
  session, folder and reference chips, link cards and chips, image and media
  controls, the table copy row and column grips (not the table), the quote's
  copy and jump buttons (not the quote), widgets, and the credential and
  blocked-link chips. A pack rule will stop at it. The product rule in
  `styles/markdown-hooks.css` gives every chrome root inside the preview its own
  inherited text properties and `position: relative; z-index: 1`, at zero
  specificity (`:where()`), so a chrome root's own utilities, an `absolute`
  included, still win.
- **Both scope classes are reserved.** `rehypeSanitize` strips `mc-markdown` and
  `mc-md-chrome` from authored HTML on every surface (`keepInFlow`), and
  `stripReservedClasses` (`mermaidSanitize.ts`) strips them from a rendered
  Mermaid diagram, where a `classDef` name becomes a node class. Content can
  neither open a scope root nor mark itself as chrome. Callout classes are not
  reserved: an authored box that looks like a callout is only formatting.
- **Callouts** come from GFM alert syntax (`remarkGfmAlerts`, in the shared
  `REMARK_BASE_PLUGINS`), so they render in chat replies, artifacts and the
  rich-text copy too; only pack styling is preview-only. A blockquote whose
  first line is exactly `[!NOTE]`, `[!TIP]`, `[!IMPORTANT]`, `[!WARNING]` or
  `[!CAUTION]` (any case) becomes

  ```html
  <div class="mc-callout mc-callout-note" role="note">
    <p class="mc-callout-title"><span class="mc-callout-icon" aria-hidden="true">…</span>Note</p>
    <div class="mc-callout-body">…</div>
  </div>
  ```

  The title is the localized kind name and the icon a `lucide-react` glyph. Any
  other `[!word]` stays a blockquote. The default look reads theme variables
  only (`styles/markdown-hooks.css`). The Markdown source is unchanged: a copied
  quote and every channel keep the `[!NOTE]` line as written.

## Chat loader

The loading indicator in the chat footer (shown while a turn is running) supports
both installed packs and compiled themes.

### Installed packs: stock symbols

A Level-1 or Level-2 pack may select 4–8 distinct bundled symbols in
`theme.json`. The names are a closed allowlist; packs never ship executable
components or inline SVG through this field.

```json
"loaderIcons": ["star", "sparkles", "moon", "cloud"]
```

Allowed names: `cloud`, `flower`, `heart`, `moon`, `sparkles`, `star`, `sun`,
`zap`. The existing four-slot carousel supplies the cross-fade, cascade timing,
and reduced-motion behavior. An absent declaration preserves the default Kiro
ghost poses. Invalid names, duplicates, fewer than four entries, or declarations
on a Level-0 pack are rejected during install.

### Compiled themes: component seam

Themes bundled into the build may still register arbitrary trusted artwork or a
whole custom loader through `registerThemeBranding()` (`src/themeBranding.tsx`),
which runs at module load from the composition root (`src/extensions.ts`):

```tsx
import { registerThemeBranding } from '@/themeBranding'

registerThemeBranding({
  mytheme: {
    logo: '/mytheme/logo.png',

    // Level 1: keep the stock carousel, swap the artwork it cycles.
    loaderIcons: [Sun, Moon, Star, Cloud, Comet],

    // Level 2: replace the indicator outright (wins over loaderIcons).
    loader: MyMascotLoader,
  },
})
```

**`loaderIcons`** is the easy path and the one to reach for first. The default
loader is a 4-slot carousel: each slot cross-fades between two icons, the slots
cascade 0.25s apart on a 2.8s beat, and every beat re-samples **4 distinct** icons
from your pool (never repeating the set it replaces or the other layer). Supply at
least 4; more gives more variety. You inherit the cross-fade, the cascade timing
and the reduced-motion handling for free.

**`loader`** fills the indicator's artwork slot with your component: a mascot
animation, a progress bar, a canvas, anything. `ChatFooter` renders it inside its
`role="status"` wrapper, beside the localized "Thinking" label, which is always
visible so a sighted user can read what the row means. Your component owns its
size, layout and motion. Keep it small (the band is ~32px tall), mark it
`aria-hidden` (it is decorative — the status's `aria-label` carries the single
spoken name), and honour `prefers-reduced-motion` yourself. Leave room for the
label beside your artwork.

Resolution is `loader` → `loaderIcons` → artwork bundled for a core theme → the
default icons, so a theme that registers neither renders exactly what it does
today, and an empty pool falls back rather than rendering nothing. Both branches
render inside an `ErrorBoundary fallback={null}`: the loader is decorative, so a
component that throws collapses to nothing instead of escaping to the route
boundary and replacing the chat UI with an error card.

**Colour belongs in your CSS, not in the artwork.** Each icon renders itself,
takes no props, and is sized to 14px by the carousel. A `lucide-react` glyph
inherits `currentColor` (the accent) and needs no styling at all.

For bespoke brand art, mind the `use-lucide-icons` rule (`website/AUTOSDE.yaml`):
lucide ships no mascot marks, so your own art is exempt, but **only while it stays
an asset**. Keep the art in an `.svg` file, import it by URL, and render it in an
`<img>`; no `<svg>` element or path data may appear in a `.tsx` file (the CI gate
blocks that in every file, tests included). Theme it by filtering the `<img>`,
which traces the rendered alpha, so one asset serves every palette:

```css
[data-theme="mytheme-light"] .csb4 .lyr > .my-mark {
  filter: drop-shadow(.6px 0 0 #000) drop-shadow(0 .6px 0 #000)
          drop-shadow(-.6px 0 0 #000) drop-shadow(0 -.6px 0 #000);
}
```

That is how the bundled Kiro poses get their light-palette outline; see
`src/components/GhostPoses.tsx` and `src/assets/onboarding/GhostIcons.tsx`.

One implementation constraint if you write a custom `loader`: the carousel's
cross-fade animation lives on a persistent `.lyr` wrapper rather than on the icon,
because swapping an icon changes the rendered component type and remounts its
element, and animating the icon itself would restart that animation and desync it
from the other layer. If your loader swaps artwork on a timer, animate a stable
wrapper for the same reason.

### Installed packs: custom loader art

`registerThemeBranding()` is compiled-theme only. An **installed pack** (a
`theme.json` dropped in via Settings) reaches the loader through **files**, not
code:

- **`loaderIcons`** — the allowlisted stock symbols (Level 1), as above.
- **`loader/*.png` `.webp` `.gif` `.svg`** — ship your **own images** (Level 1).
  Ship **one** and it renders on its own; ship **2–8** and the stock carousel
  cycles them. Animated WebP/APNG/GIF and animated SVG **self-animate** inside
  the `<img>`, so a single fully-authored loop is a first-class loader. Under
  `prefers-reduced-motion: reduce` each image is painted once, at its first
  frame, onto a `<canvas>` instead (`src/pages/chat/PackLoaderImage.tsx`),
  because the page cannot pause an image's own animation; make that first
  frame read as the loader at rest. Ordered
  by filename; each is served with a strict Content-Type + `nosniff` under the
  sandboxed asset CSP (`default-src 'none'; sandbox`), referenced only as an
  `<img>`. SVG is safe here for the same reason `logo.svg` is: an `<img>`-loaded
  SVG runs in the browser's **secure static/animated mode** — scripts disabled,
  external references not fetched — so it cannot run code or beacon out, while
  its SMIL/CSS animation still plays. A count outside 1–8 fails install.

Precedence, highest first: compiled `loader` → pack `loader/*` images (one on its
own, 2–8 cycled) → `loaderIcons` (pack manifest, then compiled) → the default
mascot pool.

Registration is read at module load (see `src/extensions.ts`); registering after
the shell has rendered does not take effect until the next theme switch.

Authoring a compiled (edition) theme end to end — CSS specificity against the
core palette, module resolution, typechecking — is covered in
[extension-seams § Authoring an edition](extension-seams.md#authoring-an-edition-the-build-pitfalls).

## Adopted apps' utilities

A former built-in that installs from its own repository
([app-kit-platform § 33](../../docs/system-specs/modules/app-kit-platform.md#33-former-built-in-adoption))
ships a UI bundle with no stylesheet. Its Tailwind classes resolve against this
dashboard's compiled sheet, and that sheet holds only the utilities `src/index.css`
finds in its `@source` scan of `src/`. While core still carries the app's wheel
copy under `src/apps/<name>/`, the copy is what keeps those utilities compiled.
Deleting it would drop every one that nothing else in core uses, and the adopted
app would render unstyled on every host, including a host that runs a pin no
later release can replace.

`src/tailwind-adopted-app-classes.css` is the seam that keeps them. Each line is
one `@source inline("<class>");`, and `index.css` imports the file in its
Tailwind header, so the sheet emits every listed class whether or not any file
under `src/` uses it. The file is generated: `npm run gen:adopted-app-classes`
(`scripts/gen-adopted-app-classes.mjs`, networked) reads every row of
`src/kiro_crew/apps/adoption-pins.json` and scans

- the pinned tree's `ui/src/`, read out of the row's codeload archive once its
  SHA-256 matches `archiveSha256`. This is the source of the bundle a host runs,
  so it still answers after the copy is gone, and it covers an app whose copy
  never lived under `src/apps/<name>/`;
- the wheel copy under `src/apps/<name>/`, while one exists.

Test files are skipped in both, and a candidate is kept only when Tailwind emits
a rule for it, asked through the phantom-classes gate's oracle
(`emittedClasses` in `scripts/check-phantom-classes.mjs`). Core names no app
here: the pin table is the only input.

- **Append-only.** A class stays once it is listed, even when no scan finds it
  any more: the copy it came from may be gone, and a host may still run the pin
  that uses it. The generator never removes a line; never remove one by hand.
- **Regenerate when the pin table changes.** The file records the pin commits it
  was generated against, so a pin PR runs `npm run gen:adopted-app-classes` and
  commits the result.
- **What it costs.** The sheet grows only by the listed classes nothing else in
  `src/` uses; every other line compiles to a rule the sheet already holds.

`src/test/adoptedAppClassSafelist.test.ts` fails when a pinned app's wheel copy
uses a utility the list lacks, when the list drops a class the base branch held
(read through `I18N_BASE_REF`, which the unit-test job sets), when the recorded
commits differ from the pin table, when a listed class stops emitting a rule
(a Tailwind upgrade that drops a utility an adopted bundle uses), or when
`index.css` stops importing the file.

Out of scope: CSS that is not a Tailwind utility, such as a stylesheet an app
imports itself or a plain class a core partial defines. The long-term path for an
adopted app's styling is a stylesheet the app ships with its bundle; this list
keeps the existing pins styled until then.

## Checkers

Two are blocking, in the `eslint src/ --max-warnings 0` CI gate through
`@shadcn/lint` (the `shadcn` block of `eslint.config.js`):
`shadcn/no-raw-colors` reports a raw Tailwind palette class (`text-red-500`)
or a literal color in an SVG `fill`/`stroke`/`stopColor` attribute, and
`shadcn/no-unknown-classes` reports a color utility whose token was never
declared (`bg-surface-2`) along with every other class Tailwind emits nothing
for. Rule scope and the sanctioned exceptions are in
[frontend-conventions § Styling](frontend-conventions.md#styling).

The literal checker below covers what those rules do not read: `#hex` /
`rgb()` literals in CSS and in `style={}` values.

```bash
npm run lint:theme-colors          # report raw literals in src/ (exit 0)
node scripts/check-theme-colors.mjs --strict   # exit 1 if any
node scripts/check-theme-colors.mjs --json     # {file: literal lines}
```

The checker excludes the files where a raw literal is legitimate
(`src/hooks/useTheme.tsx`, `src/components/themeEditor.tsx`, `src/index.css` and
the partials it imports from `src/styles/`,
`src/lib/cssSanitize.ts`, `src/utils/sessionColors.ts`), plus tests, generated
code, and type declarations. Its report is advisory (the existing tree has
legitimate literals in themes, icons and palettes). The blocking half is
`src/test/themeColorsRatchet.test.ts`: it holds each file to its count in
`src/test/themeColors.baseline.json`, so a new literal fails and a removed one
lowers the entry. `--strict` becomes a CI gate once the baseline is burned down.

## Installing a pack

A person can install from a local folder, a `github.com` repository URL, or an
uploaded `.zip` archive in Settings → Display → Install theme. An agent can
propose only `source: {type: "local", path}` as a `theme.install` change card;
GitHub and ZIP remain Settings-only.

Preview reads one pinned, no-link, size-capped `theme.json`. It shows the name,
slug, emoji and declared level, labels an existing destination as an update, and
marks every declared Level 2 pack `code_exec`. It does not walk, copy or digest
the pack. Invalid proposals return fixed status without validator or manifest
detail. The card never changes the selected theme.

The person's press runs Settings' local-folder install route as it exists at
press time, including its full validation, staging, replacement and update
behavior. The install checks its staged, validated copy and the destination
under the slug lock, and answers `409 changed_since_preview` if the slug,
declared level, name or emoji no longer match the card, or the slot no longer
holds the install the card was shown (none for an install). The card adds no
private copy, stage, rename or lock path. After success the browser refreshes the theme catalog.
