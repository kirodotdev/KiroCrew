---
name: theme-pack-authoring
description: "Use when the user wants to create or edit a theme pack: build, validate and install Kiro Crew theme packs (anatomy, 61-variable palette, role-tagged fonts, overrides.css allowlist, install-verify)."
triggers: theme pack, custom theme, theme.json, variables.json, overrides.css, install theme, theme font, dashboard theme, build a theme
---

# Kiro Crew theme-pack authoring

House rules for building theme packs. The authoritative contract is
[`website/docs/theming-contract.md`](https://github.com/kirodotdev/KiroCrew/blob/main/website/docs/theming-contract.md);
this skill is the self-contained task-oriented digest, plus the traps that cost
real debugging time.

## Pack anatomy

```
my-theme/
├── theme.json          # manifest: slug, name, emoji, level, formatVersion, fonts[]
├── variables.json      # dark + light palettes (61 allowlisted CSS vars)
├── readme.md           # optional; attribution and notes
├── styles/
│   ├── overrides.css   # optional; scoped structural CSS (see allowlist below)
│   └── fonts/          # .woff2 / .ttf files, max 6 faces, 512 KB each
└── LICENSE.txt         # validates as meta, is NOT copied into the install
```

Levels: **0** = colors only. **1** = + fonts, branding, overrides.css. **2** = +
overlays/topbar/audio/persona. Declare the lowest level that covers the payload —
a level-0 pack shipping a font is refused.

## theme.json — complete working example

```json
{
  "slug": "my-theme",
  "name": "My Theme",
  "emoji": "🎨",
  "level": 1,
  "formatVersion": 1,
  "loaderIcons": ["star", "sparkles", "moon", "cloud"],
  "codeTheme": { "dark": "one-dark-pro", "light": "one-light" },
  "fonts": [
    { "family": "My Sans", "file": "my-sans-400.woff2", "weight": 400, "role": "sans" },
    { "family": "My Sans", "file": "my-sans-500.woff2", "weight": 500, "role": "sans" },
    { "family": "My Sans", "file": "my-sans-600.woff2", "weight": 600, "role": "sans" },
    { "family": "My Mono", "file": "my-mono-400.woff2", "weight": 400, "role": "mono" }
  ]
}
```

`loaderIcons` is optional and requires Level 1 or 2. Supply 4–8 distinct names
from: `cloud`, `flower`, `heart`, `moon`, `sparkles`, `star`, `sun`, `zap`.
Kiro Crew maps these names to bundled Lucide symbols and keeps the stock
cross-fading carousel; packs cannot inject loader code or SVG through this field.
To ship your own loader art instead, put 1–8 `.png`/`.webp`/`.gif`/`.svg` files
in `loader/` (Level 1): one renders alone, 2–8 are cycled, and they win over
`loaderIcons`. With neither, the default Kiro ghost poses remain. Animated art
(WebP/APNG/GIF, or SVG with its own animation) plays as authored, except under
reduced motion: there Kiro Crew shows each image's first frame, held still, so
make the first frame read as the loader at rest.

`codeTheme` is optional and read only on a Level 1 or 2 pack (a Level-0 pack's
is ignored, not refused). It names the Shiki scheme
that code blocks and diffs use in dark and light mode; a name must be one the
dashboard bundles (Shiki's bundled schemes such as `one-dark-pro`, `dracula`,
`github-light`), since a pack cannot ship a scheme file. A mode left out, or a
name it does not bundle, keeps the stock `pierre-dark` / `pierre-light` scheme.

`settingsTiles` is optional, at any level. Set `"settingsTiles": "palette"` to
make the Settings section icon tiles use your palette roles (variables, below).
Leave it out, or set `"fixed"`, to keep the fixed system hues every theme uses.
Install refuses any other value.

## Fonts — the role system (the ONLY supported route)

- Each face carries `role: "sans"` or `"mono"`. Absent role = `sans`.
- `sans` faces feed the **Sans** Font Family option; `mono` faces feed **Mono**
  AND code surfaces (code blocks, inline code, diffs) under every option except
  the two built-in accessibility fonts, OpenDyslexic and Atkinson Hyperlegible,
  which draw code in their own mono face.
- **System always stays the OS font**, and OpenDyslexic and Atkinson
  Hyperlegible always stay their bundled fonts — a pack cannot reach them. Unfilled roles
  fall back to Kiro Crew's own stacks.
- Max **6 faces across both roles**; pick weights deliberately. The UI uses
  400/500/600/700; with 3 sans slots ship 400/500/600 (`font-bold` resolves to
  600, acceptable; 400/500/700 makes the many semibold elements render heavy).
- CJK/Devanagari/Bengali fallbacks are wired automatically — the generated
  stacks carry the script-fallback aliases. Latin-only faces are fine.
- **Never set fonts in overrides.css.** `--font-body`, `--mono`, the
  `--theme-font-*` tokens, or `font`/`font-family` on `body`/`html`/`*`/`:root`
  are rejected at install and dropped at runtime (CSS-escape evasions included).
  A `font-family` on ONE allowlisted surface (e.g. `.topbar`) is fine.
- Ship the font's license as the pack's top-level `LICENSE`, `LICENSE.md` or
  `LICENSE.txt` (OFL/Apache/MIT text). Any other name or location (`OFL.txt`,
  `styles/fonts/OFL.txt`) is an unrecognized file and fails the install.
- Only `"sans"` and `"mono"` are valid; a wrong role *string* (e.g. the CSS
  keyword `"monospace"`) is **rejected at install** with an error naming the
  font and the bad value. An already-installed pack whose role predates this
  check keeps loading — the coercion-to-`sans` behavior only remains on that
  read path, never on a fresh install.

## variables.json — the palette

Two blocks, `dark` and `light`, each holding up to **61 allowlisted variables**.
Required minimum per block: `--bg`, `--text`, `--accent`. Unknown keys are
REJECTED (install fails), so do not invent variables; the allowlist is
`_THEME_CSS_VARS` in `kiro_crew/dashboard/theme_validate.py`.

- To clone a built-in theme's palette, transcribe its block from
  `website/src/styles/theme-palettes.css` (e.g. `[data-theme="kiro-dark"]`;
  the default `dark` / `light` blocks are in
  `website/src/styles/design-tokens.css`), keeping only allowlisted vars.
- `--accent-fg` and the four `--json-*` highlight colors (`--json-key`,
  `--json-str`, `--json-num`, `--json-bool`) are allowlisted — set them directly
  in `variables.json` like any other palette entry. No overrides.css workaround
  is needed for them.
- Two terminal hues (`--term-magenta`, `--term-cyan`) and the seven `--diff-*`
  vars are allowlisted too. The other fourteen terminal colors are derived from
  `--bg` / `--text` / `--danger` / `--ok` / `--warn` / `--info`, so a pack that
  wants its own terminal palette sets only those two. To colour the terminal
  surface itself independently of the agent chat, set `--term-bg`, `--term-fg`,
  `--term-cursor` and `--term-selection`; each falls back to `--bg`, `--text`,
  `--accent` and `--accent-subtle` respectively, so a pack that omits them keeps
  today's terminal colors.
- `--glass-band-plain` is optional: it colours the lit top/bottom band and its
  specular gradient on the Liquid Glass panes (composer dock, search fields, top
  bar capsules) when Translucent panels is on. Omit it to keep the white (light)
  / smoked (dark) band; set a value lighter than the pane, because one darker
  than the pane turns the light into a shadow.
- The Settings section icon tiles keep their fixed system hues unless your
  `theme.json` sets `"settingsTiles": "palette"` (see above). With it, each tile
  fills with `--muted`, `--info`, `--ok`, `--accent`, `--warn`, `--aim` or
  `--danger`, and its glyph uses the matching `-fg` ink. There is no tile
  variable to set. A `-fg` you omit is derived to read on its fill (below); one
  you declare is used as written, so check it against that fill.

### Omitted tokens are derived from your palette

You only have to declare the three required vars, so most packs omit most of the
61. Those omissions are **derived from your own `--bg` / `--text` / `--accent`**
by `buildCustomThemeCss` (`website/src/hooks/themeCss.ts`) — they are not
inherited from a built-in theme:

- **Surfaces and borders** (`--card`, `--bg-elevated`, `--chrome`, `--panel`,
  `--bg-accent`, `--bg-hover`, `--card-hl`, `--panel-strong`, `--border*`) are
  4–30% steps from `--bg` toward `--text`, so they track your palette's polarity.
- **`--muted` / `--muted-strong`** are 75% / 85% along the same axis — the floor
  that still clears WCAG AA against the derived `--card`.
- **`--text-strong`** and **`--card-fg`** fall back to `--text`; **`--muted-fg`**
  falls back to `--bg`.
- **A foreground on a saturated fill** (`--accent-fg`, `--ok-fg`, `--warn-fg`,
  `--danger-fg`, `--info-fg`, `--aim-fg`) is black or white, whichever that fill
  can carry. It is only derived when you declared the fill itself.
- **The designed sets** — the four `--json-*` syntax colors and the seven
  `--diff-*` tokens — cannot be mixed from a palette, so they fall back to the
  built-in theme's own set for whichever polarity your `--bg` has. Without this
  they would inherit the DARK values and land light-on-light on the derived light
  surfaces.

Two consequences worth knowing before you tune a palette:

- Declaring a token always wins — derivation only fills what you left out. So
  override any step whose derived value you dislike rather than working around it.
- The derivation reads `--bg` and `--text` as hex, `rgb()`/`rgba()` or
  `color(srgb …)`. In any other form (a named color, `hsl()`) the ramp is skipped
  and those tokens fall back to the stylesheet default, which is dark — so a light
  pack should not write its `--bg` as `hsl()`. A **translucent** `--bg`/`--text` is
  refused for the same reason: what it renders as depends on what is behind it.

Polarity is read from your `--bg`, not from which block you are writing, so a pack
that deliberately ships a dark `light` block gets the dark sets in both.

The remaining allowlisted tokens are not derived and do fall back to the
stylesheet default: `--accent-hover` / `--accent-subtle` / `--accent-glow` /
`--ring`, whose direction is polarity-dependent, the two `--term-*` hues, and
`--glass-band-plain`.
Declare those yourself if they matter to you.

## overrides.css — what installs is NOT what renders

Two different filters run, and they disagree by design:

- **Install** = denylist. Refuses known-bad: `@import`, external `url()`,
  `expression()`, font pins, `display:none`, viewport-covering `position:fixed`,
  `z-index` > 9999, `pointer-events:none` on a non-decorative selector,
  selectors touching `iframe`/`script`/`.token`/`[data-auth]`.
- **Runtime** = allowlist, the real boundary. Only rules targeting these
  surfaces survive; EVERYTHING else is silently dropped at apply time:
  `body` (and `body::before/::after`), `button.primary`, `.topbar`, `.sidebar`,
  `.chat-container`, `.message-bubble`, `.input-area`, `.code-block`.
  No descendant/child/sibling combinators, no ids, no attribute selectors
  (one leading `[data-theme="…"]` scoping prefix is allowed and stripped).

Consequence: a rule can pass install and never render. The browser console
lists any rules the runtime dropped from the active theme (`[theme]
overrides.css: dropped …`), and Settings → Display → Appearance shows the same list under the
theme selector whenever the active theme has any, with a link to the theming
contract. That notice is condition-derived: it disappears on its own once you fix
the pack and re-install, and that vanishing IS the confirmation. If a rule you
wrote has no effect, check there BEFORE suspecting specificity.

A compound on the same base survives, so `.topbar.compact:hover` is fine, and
the scoping prefix may be written `html[data-theme="…"]` too. One failing
selector kills the WHOLE comma group, so keep a risky selector in its own rule.
`@media` wrappers survive — the wrapper is kept and its inner rules filtered by
the same allowlist — while every other at-rule (`@font-face`, `@supports`,
`@import`) is dropped at runtime.

Each level also caps the pack as a whole: 32 entries / 256 KB at level 0, 64 /
2 MB at level 1, 160 / 5 MB at level 2. With 512 KB per font face, the level-1
total is what a font-heavy pack actually hits — budget the faces against 2 MB,
not against the count of 6.

Beyond `theme.json`, `variables.json`, `readme.md`, `styles/` and `LICENSE.txt`,
the classifier also recognizes `branding/logo.{svg,png}`,
`branding/favicon.{ico,png,svg}`, `branding/wordmark.{svg,png}`,
`branding/welcome.{svg,png,webp,gif}`, `branding/splash.{svg,png}` and
`branding/preview.{png,webp}` and `loader/*.{png,webp,gif,svg}` (max 8) at
level 1, and `persona.md`, `overlays/*.html`,
`topbar/{dark,light}.html`, `audio/manifest.json` and `audio/*.{mp3,ogg,wav}` at
level 2. `styles/variables.json` is accepted as an alternative to the top-level
file. Every path is classified against that fixed table, so an unrecognized file
fails the install — do not park notes or scratch files in the pack (only VCS and
LICENSE metadata is tolerated). Level-2 caps: at most 5 overlays, 2000 characters
of `persona.md`. A `branding.botName` (Level 1) is truncated to 48 characters.

## Validate and install

**Install IS the validator.** Two ways to run it:

- **Agent:** propose the `theme.install` change card with
  `source = {"type": "local", "path": "/path/to/pack"}`, the only parameter. The
  path must be absolute or start with `~/`.
  Preview reads only `theme.json`, labels the card **Install** or **Update**, and
  marks a declared Level 2 pack as code execution risk. The person's press runs
  Settings' own local-folder install as it exists at press time; the install
  refuses with `changed_since_preview` if the staged pack or its destination no
  longer matches the card, so do not edit `theme.json` after proposing. Settings performs the full validation and may refuse the
  pack with details; the agent receives fixed status only. The card never changes
  the selected theme.
- **Person:** Settings → Display → Appearance → Install Theme supports a local
  folder path, a `github.com` repo URL, or an uploaded `.zip` file. GitHub and ZIP
  are Settings-only sources, not `theme.install` card parameters.

A Settings refusal names exactly what to change. Re-install overwrites, and the
same update path runs from a card press. Iterate by editing the pack source and
pressing a refreshed card or re-installing from Settings; do not hand-edit the
installed copy under the data directory, which bypasses validation. Once a pack
is installed from a folder or a GitHub repo, the **Refresh** button on its row in
the Custom & Installed Themes list re-installs it from that same source (the same
validation, no re-typing); a pack uploaded as a `.zip` has no source to refresh
from and is re-installed by uploading again.

In a Kiro Crew dev checkout, `_validate_theme_dir(pack_dir, installing=True)`
from `kiro_crew.dashboard.theme_validate` runs the same check programmatically.

## Verify like you mean it

- Toggle a built-in theme vs your pack on the same screen — an A/B flip beats
  memory.
- Check: the chat transcript (body face), small accent badges (bold weight), a
  message with inline code and a link, a JSON payload (the `--json-*` patch),
  primary buttons (`--accent-fg`), Sans/Mono/System switching in Settings, and
  the dropped-rules notice staying absent.
