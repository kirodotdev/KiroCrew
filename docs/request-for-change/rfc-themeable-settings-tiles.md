---
title: Themeable Settings icon tiles — a theme pack opts its tiles into palette roles it already sets
summary: "An installed theme pack may recolour the icons of the Settings sections by setting `\"settingsTiles\": \"palette\"` in its `theme.json`. On main since [#28765](https://github.com/kirodotdev/KiroCrew/pull/28765)."
status: implemented
author: leozhad
created: 2026-11-02
last-audited: 2026-11-08
audited-at: 25c084866d
doc-pr: 28765
implementation-prs: [28765]
tracking-issues: [23670]
supersedes: []
superseded-by: []
---

# RFC: Themeable Settings Icon Tiles

> **Status:** `implemented`. Accepted on 2026-12-23 by maintainer bolichen97, in
> [the decision on #28765](https://github.com/kirodotdev/KiroCrew/pull/28765#issuecomment-8015345325):
> the mapping is opt-in per pack, as designed here. That decision leaves Open
> questions 1 and 2 open. The design and its implementation are on main from
> [#28765](https://github.com/kirodotdev/KiroCrew/pull/28765) (`d98ceb1ed3`). The baseline below
> was verified at `25c084866d`. Tracks [#23670](https://github.com/kirodotdev/KiroCrew/issues/23670).

## Summary

An installed theme pack may opt its Settings section icon tiles into its own
palette with one `theme.json` key, `"settingsTiles": "palette"`. In a pack that
opts in, each tile takes the fill of a palette role the pack already sets, and
its glyph takes that role's own `-fg` ink. Every other theme keeps today's fixed
system hues and white glyph: built-in themes, editor themes, and every pack that
does not set the key. No variable is added to the pack allowlist.

This keeps a recorded decision as the default: a section's tile is an identity
mark that looks the same in every theme. A pack author may trade it for the
pack's palette. The section "Does the identity-mark goal still hold?" below says
what that trade keeps and what it gives up.

## Motivation

### Current state (verified at `25c084866d`)

- **The hues are fixed on purpose.** `website/src/styles/liquid-glass.css:80-95`
  defines nine `--tile-*` hues and one glyph ink, `--tile-fg: #fff`, in a
  `:root` block and a deeper `[data-mode="light"]` block. Its comment
  (lines 82-83): "Fixed hues by design -- a tile is an identity mark for its
  section, and the same section must look the same in every theme".
  `website/docs/theming-contract.md:120-126` records the same rule: "a section's
  tile is an identity mark that must look the same in every theme".
- **Where it came from.** [#14460](https://github.com/kirodotdev/KiroCrew/pull/14460)
  (@CrysisDeu, merged 2026-09-27 as `61e100dedd`) added the tiles and listed under
  Not a goal: "Making the glass or tile colours theme-pack overridable. They are
  polarity-fixed on purpose". The First Principles lane blocked an earlier
  revision of [#23552](https://github.com/kirodotdev/KiroCrew/pull/23552) on that
  rule, and the tile change was dropped from it before it merged.
- **One reader.** `SidePanelTab.tile` in
  `website/src/components/SidePanelLayout.tsx` is a CSS value (`tile?: string`),
  painted as `style={{ background: t.tile }}` with the glyph in
  `text-[color:var(--tile-fg)]`, on the mobile root list (30 px) and on the
  desktop rail (20 px). The only caller that sets it is `buildTabs()` in
  `website/src/pages/SettingsPage.tsx`: 23 tabs on 9 hues at that commit, 24
  on main at `a26d74c57e`. `git grep -e '--tile-'` found no other code reader
  then; since then `website/src/pages/overview/MemoryStoreCard.tsx` paints the
  global-memory avatar with `--tile-blue` and `--tile-fg`. The opt-in rule below
  is scoped to `[data-icon-tile]`, so that avatar keeps the fixed hue.
  `docs/system-specs/modules/crew-mode.md:2621` says the crewmate goal colours
  are tile hues, but `GOAL_COLORS` in `website/src/pages/members/CrewGoals.tsx`
  reads `--goal-1` to `--goal-5`, so that spec line is stale.
- **Pinned.** The test "defines every --tile-* token for both polarities in
  index.css" in `website/src/test/SidePanelLayout.iconTile.test.tsx` checks that
  every `--tile-*` token `SettingsPage.tsx` uses is defined in both blocks.
- **Not pack-settable as a variable.** No `--tile-*` name is in
  `ALLOWED_CSS_VARS` (`website/src/hooks/themeCss.ts`) or the backend
  `_THEME_CSS_VARS` (`src/kiro_crew/dashboard/theme_validate.py`), so a
  `variables.json` and the theme editor cannot set them.
- **But a pack stylesheet can.** A Level 1 pack's `styles/overrides.css` may
  declare custom properties on its allowlisted surfaces (`_ALLOWED_ELEMENTS`
  and `_ALLOWED_CLASSES` in `themeCss.ts`). `scopeOverridesCss` keeps
  `body{--tile-blue:#ff0000}` and `[data-theme="custom-x-dark"] body{--tile-blue:#ff0000}`,
  and drops only `:root{...}`; the install validator `_validate_overrides_css`
  accepts both. The
  inherited value on `body` reaches every tile. So the hues are fixed for
  colour-only packs and editor themes, and only by convention for Level 1 packs;
  the contract's sentence that "a pack cannot override" the polarity-fixed
  variables (`theming-contract.md:90-92`) does not hold for this set.

### The problem

A custom theme is one palette someone chose. On a narrow palette such as a
green-on-black pack, every surface of the Settings page follows it except the
rail, which stays system blue, pink, orange and indigo:
[green pack, dark, on main](https://raw.githubusercontent.com/leozhad/KiroCrew/71d8b32577412edc9afbf336492717a35badce59/temp-screenshots/themeable-settings-tiles/before-pack-dark.png),
[green pack, light, on main](https://raw.githubusercontent.com/leozhad/KiroCrew/71d8b32577412edc9afbf336492717a35badce59/temp-screenshots/themeable-settings-tiles/before-pack-light.png).

The fixed hues also carry one glyph ink, white, whatever the hue. Measured on the
built bundle (computed styles in headless Chromium), white on the dark hues is
1.99:1 (teal) to 5.06:1 (indigo), and on the light hues 2.20:1 (orange) to
5.65:1 (indigo). 18 of the 20 tiles the rail renders in that setup are below
4.5:1, in either polarity, in every theme, custom ones included.

## Goals

1. A pack author can make the Settings rail use the pack's palette.
2. In a pack that opts in, each glyph is paired with the ink the pack defines
   for text on that fill, so the glyph reads wherever the pack's own filled
   buttons and badges read.
3. Built-in themes, editor themes and every pack without the key render exactly
   as today, so nothing changes on upgrade.
4. Opting in takes one key, and the pack sets no new variable.

## Non-goals

- Changing any built-in theme's tiles, including the low contrast of the white
  glyph on them.
- Adding `--tile-*` (or any variable) to the allowlist.
- Changing which hue each Settings section uses, or the tiles' shape, size or
  glyphs.
- An opt-in for editor themes. They have no `theme.json`; a toggle in the theme
  editor is a separate change (see Open questions).
- Recolouring other tiles. The welcome suggestions already use role tokens
  (`SUGGESTION_KIND_STYLE` in `website/src/components/WelcomeView.tsx`), and the crewmate goal marks
  use `--goal-*`.
- Deciding the fate of the `overrides.css` route described above (see Open
  questions).

## Design

### The opt-in key

`theme.json` gains one optional key, `settingsTiles`: `"fixed"` (the default) or
`"palette"`. It is valid at any level, since it only reads colour roles a Level-0
pack already sets. `_validate_theme_dir(installing=True)` refuses any other
value. A re-read (`installing=False`, as the theme-detail route runs it) keeps an
unknown value loading and treats it as `"fixed"`, the same install-only rule a
font's `role` follows. `api_theme_detail` adds `settingsTiles: "palette"` to an
installed pack's payload only when its manifest says so.

### Which themes

Only an installed pack whose manifest opts in. `buildCustomThemeCss` writes each
custom palette as `[data-theme="custom-<slug>-dark"]` and `-light`, and for a
pack whose detail carries `settingsTiles: "palette"` it adds one more rule on the
same two selectors. Editor themes keep the fixed hues: the editor saves only a
name, an emoji and the two palettes, so its records never carry the key.

### The role map

| Tile hue | Fill | Glyph |
|---|---|---|
| gray | `--muted` | `--muted-fg` |
| blue, teal | `--info` | `--info-fg` |
| green | `--ok` | `--ok-fg` |
| indigo | `--accent` | `--accent-fg` |
| orange | `--warn` | `--warn-fg` |
| pink, purple | `--aim` | `--aim-fg` |
| red | `--danger` | `--danger-fg` |

Each hue goes to the role nearest its meaning in the stock palette. Nine hues
share seven roles: teal joins blue on `--info`, and pink joins purple on `--aim`.
Every fill and every ink is already in the allowlist, and each `-fg` token exists
for text on its own fill: `bg-<role> text-<role>-fg` is how the theme's filled
buttons, badges and status pills are painted.

### Glyph ink per hue

Each hue gains a `--tile-<hue>-fg`. Every one is `var(--tile-fg)`, declared on the
tile element (`[data-icon-tile]`) rather than on `:root`, so it reads the
`--tile-fg` the tile inherits: every theme that does not opt in paints the same
glyph as on main, including a pack that sets `--tile-fg` on `body`. For a pack that
opts in, `buildCustomThemeCss` appends this rule (`settingsTileCss`, from the
`SETTINGS_TILE_ROLES` table in `website/src/hooks/themeCss.ts`):

```css
[data-theme="custom-<slug>-dark"] [data-icon-tile],
[data-theme="custom-<slug>-light"] [data-icon-tile] {
  --tile-gray: var(--muted);    --tile-gray-fg: var(--muted-fg);
  --tile-blue: var(--info);     --tile-blue-fg: var(--info-fg);
  --tile-teal: var(--info);     --tile-teal-fg: var(--info-fg);
  --tile-green: var(--ok);      --tile-green-fg: var(--ok-fg);
  --tile-indigo: var(--accent); --tile-indigo-fg: var(--accent-fg);
  --tile-orange: var(--warn);   --tile-orange-fg: var(--warn-fg);
  --tile-pink: var(--aim);      --tile-pink-fg: var(--aim-fg);
  --tile-purple: var(--aim);    --tile-purple-fg: var(--aim-fg);
  --tile-red: var(--danger);    --tile-red-fg: var(--danger-fg);
}
```

The rule matches the tile element itself: `SidePanelLayout` sets
`data-icon-tile` on the tile span in both branches. A value declared on the tile
outranks the hues it inherits from `:root` and the `[data-mode="light"]` block, so
source order does not matter. The roles it reads still come from the pack's
palette block on `<html>`, by inheritance. Any other element that reads a
`--tile-*` hue keeps the fixed value: the global-memory avatar
(`website/src/pages/overview/MemoryStoreCard.tsx`) paints `--tile-blue` as a fixed
identity mark, which is the "Recolouring other tiles" non-goal. Tests pin that
the stylesheet has no custom-theme rule reassigning a `--tile-*` hue, and that a
pack without the key gets no tile rule.

`SidePanelTab.tile` becomes a hue name (`'gray' | 'blue' | … | 'red'`) instead of a
CSS value, so the layout can pair each fill with its ink:
`background: var(--tile-<hue>)`, `color: var(--tile-<hue>-fg)`. The type is
internal to `website/src`, and `SettingsPage.tsx` is its only caller.

### What does not change

The allowlist on both sides and its parity test, the theme editor, every
built-in theme's pixels, and every installed pack that does not set the key.

## Does the identity-mark goal still hold?

- **Built-in themes, editor themes and packs without the key: yes.** The
  Settings rail renders byte-identical PNGs before and after the change.
- **A pack that opts in: partly.** The glyph, label, position and group of every
  section are unchanged, and a section keeps the same role in every pack that
  opts in (Chat is always the `--ok` tile). The hue itself becomes the pack's,
  and sections can share a colour when a pack gives several roles the same one.
  In the green test pack's light palette `--ok`, `--accent` and `--aim` are all
  `#007538`, so its 20 rendered tiles show 5 distinct fills (7 in its dark
  palette, 9 under the fixed hues).
- **What the colour identified before.** 24 tabs share 9 hues today (gray alone
  marks 5), so a tile's colour already grouped sections rather than naming one;
  the glyph and the label name it. The light block already shifts every hue but
  gray.

So the recorded rule stays the default, and a constant colour still wins
wherever no pack author chose otherwise. The trade is the author's to make, per
pack.

## Migration plan

### One phase ([#28765](https://github.com/kirodotdev/KiroCrew/pull/28765))

The `--tile-<hue>-fg` tokens in `liquid-glass.css`; the `settingsTiles` key in
the install validator, the theme-detail route and `CustomThemeData`; the opt-in
rule in `buildCustomThemeCss`; the hue-name `SidePanelTab.tile` and the
`SettingsPage.tsx` values; the theming contract, the `themes.md` spec, the
`theme-pack-authoring` skill, and the stale `crew-mode.md` line.

Exit criteria:

- Built-in dark and built-in light Settings rails, and a pack without the key,
  render byte-identical PNGs from the built bundle before and after.
- In a pack that opts in, every rendered tile's computed background equals its
  mapped role and its computed colour equals that role's `-fg`.
- `SidePanelLayout.iconTile.test.tsx` pins the map onto allowlisted roles and
  their own inks, a rule only for a pack that opts in, its scope to the tile
  element, and 4.5:1 or better on every tile for sparse packs that declare no
  ink. Backend tests pin that install refuses any other value, a re-read keeps
  loading, and the detail payload carries the key only for `"palette"`.

The earlier revision, the mapping for every custom theme with no key, is
restorable from `2831f970e5` if a maintainer prefers it (Alternatives, 2).

## Backward compatibility

- **Built-in themes and editor themes:** unchanged, as above.
- **Installed packs:** unchanged on upgrade. The rail changes only for a pack
  whose author adds the key. The green test pack's palette (taken from the
  public `leozhad/kirocrew-theme-matrix` pack) declares every role and every ink;
  with the key, its tiles measure 6.14:1 to 18.63:1 in dark and 5.62:1 to 6.19:1
  in light.
- **A pack that already carries some other `settingsTiles` value** (the key was
  ignored before) keeps loading; re-installing it is refused until the value is
  fixed or removed.
- **The contrast a pack that opts in gets:**
  - A role the pack omits keeps the `:root` pair: `--muted` 6.63, `--info`
    5.70, `--ok` 9.22, `--accent` 10.83, `--warn` 10.95, `--aim` 7.72,
    `--danger` 5.58 (ratio to 1).
  - An ink the pack omits for a fill it declares is derived black or white by
    the fill's luminance (`derivedDefaults` in `themeCss.ts`), which is at least
    4.58:1 on any opaque fill.
  - An omitted `--muted-fg` is derived as `--bg` and an omitted `--muted` as a
    75% step toward `--text` (the same function), so the gray tile
    reads as well as the pack's own secondary text does on its page.
  - An ink the pack declares is used as written, as it already is on that
    role's filled controls. Nothing in this proposal raises a declared ink that
    is too weak.
- **Measured across palettes.** Using each of the 42 built-in palettes as if a
  pack had copied it and opted in (the skill tells authors how to clone one): 22
  of the 378 hue cases are below 4.5:1 under the mapping, against 336 under the
  fixed white glyph. 17 cases are lower than today, and 6 of those drop below
  4.5:1: the `--aim` pair of `amoled-grey-calm-dark` (2.72:1 on pink and purple,
  against 3.52:1), of `kiro-light` (3.82:1) and of `intellij-light` (3.90:1) on
  purple, and the `--accent` pair of `amoled-dark` (3.65:1) and
  `amoled-midnight-dark` (3.85:1) on indigo. These are the same weak pairs
  `website/src/test/themeFillForeground.test.ts` records (its `KNOWN_BELOW_AA`
  list, and its header note that `aim` is not covered).
- **A pack that sets `--tile-*` in `overrides.css`** keeps its fills while it
  leaves the key out. If it also opts in, the tile rule sets the hues on the tile
  element itself, so fills set on `body` or `:root` no longer reach the tiles and
  each glyph moves from `--tile-fg` to the role's `-fg`. To keep its own fills, a
  pack leaves the key out. It cannot move them onto the tile element instead:
  `scopeOverridesCss` strips the `[data-theme]` prefix and drops any rule whose
  remaining selector is an attribute selector, so a rule on `[data-icon-tile]`
  is discarded. No pack known to this document does this.

## Security considerations

The change adds one pack input: a `theme.json` key that install checks against
two values and the read path only compares with `"palette"`. It adds no
allowlisted variable and no parser or sanitizer path. The rule it emits is fixed
text plus the slug the palette selectors already use, after the same `safeSlug`
pass, and the values it reads are tokens `buildCustomThemeCss` already sanitizes
(`escapeCssValue`) before they reach the page. A hostile pack can already make
these role pairs unreadable on its own buttons; it can make the tiles unreadable
the same way and gains nothing else.

## Alternatives considered

1. **Keep the tiles fixed for every pack (main).** A section looks the same in
   every theme and nothing changes. A pack author has no way to put the rail on
   the pack's palette, and the white glyph stays below 4.5:1 on 18 of 20 tiles.
2. **The mapping for every custom theme, with no key.** The earlier revision of
   this proposal, restorable from `2831f970e5`. Every custom palette's rail
   follows it with no action from the author, editor themes included. But every
   installed pack's rail changes on upgrade, which reverses the recorded rule for
   all custom themes without their authors' say.
3. **Allowlist the `--tile-*` variables.** A pack sets each hue itself: the most
   control. It adds nine variables per mode (eighteen with inks) to both
   allowlists and their parity test, every author has to learn them, and nothing
   keeps a glyph readable unless the derivation gains nine more rules. Level 1
   authors who want this control can already get it through `overrides.css`, as
   described above.
4. **Generate nine hues from the pack's accent.** Rejected: it invents colours
   the author never chose, which is the complaint.

## Open questions

1. **Default or opt-in for custom themes?** This revision proposes opt-in per
   pack. A maintainer may prefer the mapping for every custom theme
   (Alternatives, 2).
2. **Do editor themes get the opt-in?** Proposed: not yet. They have no
   `theme.json`, so they keep the fixed hues. A checkbox in the theme editor,
   saved with the record, would be a separate change.
3. **Should the install validator or the theme editor warn when a declared `-fg`
   reads below 4.5:1 on its fill?** That would cover the tiles and the theme's
   buttons alike, and is a separate change.
4. **The `overrides.css` route for `--tile-*`.** Document it, close it, or leave
   it? Today the contract says a pack cannot override the polarity-fixed
   variables, and the scoper lets it.
5. **The built-in tiles' white glyph** is below 4.5:1 on 18 of 20 tiles. Is that
   acceptable for a decorative mark next to a text label, or a separate issue?

## Evidence

Frames are 2x captures of the Settings rail from the built bundle, served
locally with stubbed API answers, in headless Chromium with motion off. The
pack "after" frames show the green test pack described above with the mapping
on, which is what the pack gets once it sets `"settingsTiles": "palette"`. It
was loaded through the real `/api/themes` path with its palette only (no fonts
or stylesheet).

- On main: [green pack, dark](https://raw.githubusercontent.com/leozhad/KiroCrew/71d8b32577412edc9afbf336492717a35badce59/temp-screenshots/themeable-settings-tiles/before-pack-dark.png),
  [green pack, light](https://raw.githubusercontent.com/leozhad/KiroCrew/71d8b32577412edc9afbf336492717a35badce59/temp-screenshots/themeable-settings-tiles/before-pack-light.png)
- With the change: [built-in dark, unchanged](https://raw.githubusercontent.com/leozhad/KiroCrew/71d8b32577412edc9afbf336492717a35badce59/temp-screenshots/themeable-settings-tiles/after-builtin-dark.png),
  [built-in light, unchanged](https://raw.githubusercontent.com/leozhad/KiroCrew/71d8b32577412edc9afbf336492717a35badce59/temp-screenshots/themeable-settings-tiles/after-builtin-light.png),
  [green pack, dark](https://raw.githubusercontent.com/leozhad/KiroCrew/71d8b32577412edc9afbf336492717a35badce59/temp-screenshots/themeable-settings-tiles/after-pack-dark.png),
  [green pack, light](https://raw.githubusercontent.com/leozhad/KiroCrew/71d8b32577412edc9afbf336492717a35badce59/temp-screenshots/themeable-settings-tiles/after-pack-light.png)

The per-palette ratios come from the repository's own resolver and contrast
helpers (`website/src/test/themePalette.ts`, `website/src/lib/iconContrast.ts`)
and `buildCustomThemeCss`.
