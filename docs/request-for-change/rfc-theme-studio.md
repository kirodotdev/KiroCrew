---
title: Theme Studio — browse, preview, tune and remix theme packs, with the trust boundary kept in core
summary: "Nothing built; it changes no code. Answers [#46293](https://github.com/kirodotdev/KiroCrew/issues/46293) (`tier:T4`, parked); design sign-off requested from a maintainer. Verified at `6d72f306d2`: install records no origin or version, assets are served only for installed slugs so there is no preview, and the theme editor saves color-only themes. Proposes keeping validation, install, preview staging and a tune overlay in core behind a new `ctx.theme_packs` seam modeled on `ctx.appearance_packs`, a `theme-index` source format with an official source under `KiroCrewCaptain`, and the Theme Studio gallery, preview bar, tune panel and remix dialog as an app."
status: draft
author: robsable
created: 2026-12-02
last-audited: 2026-12-03
audited-at: 6d72f306d2
doc-pr: null
implementation-prs: []
tracking-issues: [46293]
supersedes: []
superseded-by: []
---

# RFC: Theme Studio

**Status:** draft. Nothing is built, and this document changes no code. It is the
design sign-off that [#46293](https://github.com/kirodotdev/KiroCrew/issues/46293)
(`tier:T4`, `parked`) asks for before any change. Every claim about current
behaviour was checked at `upstream/main` `6d72f306d2`. Citations name a file and a
symbol, not a line.

## Summary

Add five things to theme packs: **browse** packs from configured sources,
**preview** one on the live dashboard without installing it, **tune** an
installed pack without editing it, **remix** a pack into a new one, and
**update** a pack when its source has a newer version.

The split follows [`rfc-everything-is-an-app.md`](rfc-everything-is-an-app.md)
§5.1. Everything that is a trust boundary or shared state stays in core: the
validator, install, preview staging, the tune overlay and how it renders. Core
exposes them through one new app SDK seam, `ctx.theme_packs`, shaped like the
existing `ctx.appearance_packs`. The browsing and editing surface, **Theme
Studio**, is an app on that seam. Removing the app leaves Settings → Display
install working as it does today.

A theme pack never becomes an App Kit app. Installing, previewing or tuning a
theme never asks for app trust.

## Motivation

### Current state

- **Install is one pack at a time, from three sources.** `api_themes_install` in
  `src/kiro_crew/dashboard/handlers/themes.py` takes
  `{"source": {"type": "local" | "github", ...}}`. `api_themes_install_zip` takes
  an upload, which `extract_theme_zip` in `dashboard/theme_zip.py` unpacks. Both
  go through `_do_install`, which stages a private copy and runs
  `_validate_theme_dir` (`dashboard/theme_validate.py`) before it swaps the pack
  into place. The Settings UI offers the same three choices (`installType` in
  `website/src/pages/settings/DisplayPanel.tsx`: `'github' | 'local' | 'upload'`).
  `_clone_github` accepts only credential-free `https://github.com` URLs.
- **Where a pack came from is not recorded.** `_do_install` returns
  `"source": stype` to the caller and persists nothing about the origin. An
  installed pack has no URL or ref to check for an update.
- **A pack has no version.** The validator reads `formatVersion` (the manifest
  schema, `_THEME_FORMAT_VERSION = 1`) and `level` (`_THEME_MAX_LEVEL = 2`). No
  pack version is read anywhere. Identity is the slug, derived by
  `_theme_identity_source` from `theme.json`'s `slug` or `name`.
- **There is nothing to browse.** `GET /api/themes` (`_list_themes_sync`) lists
  what is on disk: editor custom themes as `<slug>.json` and installed packs as
  `<slug>/`. There is no remote index, and no theme catalog among App Store
  sources (`apps/official_catalog.py` and the `app-registry.json` seed hold apps
  only).
- **There is no preview.** A pack's assets, overlays and top bar are served only
  for an installed slug (`api_theme_asset`, `api_theme_overlay`,
  `api_theme_topbar`). Applying a theme goes through `applyTheme` in
  `website/src/hooks/useTheme.tsx`, and the choice is saved through
  `/api/config/theme` ("Server is the source of truth; localStorage is a render
  cache"). So seeing a pack on your own dashboard means installing and applying
  it.
- **Tuning makes a different kind of theme.** The theme editor
  (`website/src/components/themeEditor.tsx`) saves a color-only custom theme
  through `POST /api/themes` (picker, JSON or pasted-CSS modes). Starting from an
  installed Level 2 pack keeps only its variables. Fonts, art, overlays, top bar
  and loader icons are lost.
- **The pattern already exists for crew art.** `ctx.appearance_packs`
  (`apps/appearance_packs_sdk.py`, seam level 21) gives an app the gateway's
  appearance library by reference: list, read, save, **recolour**
  (`AppearanceStore.set_colour_map`, which keeps a `recoloured` flag beside the
  untouched pack), delete, `export_bundle` / `import_bundle`, and a fetch from one
  pinned host (`fetch_petdex_pet`). The module header gives the reason: a copy in
  an app "would be a second validator that drifts from the gateway's." Themes
  need the same thing.

### Problems

1. **Packs can't be found.** People only learn about a pack outside the product.
2. **You must install to judge.** Trying a pack means installing it, applying it,
   and uninstalling it if you don't like it.
3. **Updates are manual.** With no version and no recorded origin, every update
   is a reinstall by hand.
4. **Small changes are destructive.** Changing one accent color either loses the
   pack's art (editor) or means editing the installed copy, which the next
   reinstall overwrites.
5. **No way back to users.** A pack's author can't publish it anywhere users
   would see it, and a user who improves one can't pass it on.

## Goals

- Browse packs from one or more sources, with each pack's preview image, group,
  tags and palette.
- Preview a pack on the live dashboard with nothing persisted, and drop it on
  exit or reload.
- Tune an installed pack's palette variables, font roles and Experience parts
  without changing its files, and keep the tuning across pack updates.
- Remix a pack into a new pack that passes `_validate_theme_dir`, with credit to
  the original.
- Record a pack's origin and version so Update works the way it does for apps.
- Keep every byte that reaches the renderer on the paths that validate it today.

## Non-goals

- **Themes as App Kit apps.** A pack is data. Making it an app would ask users
  for app trust (app code runs with gateway privileges, see `docs/apps.md`
  "Permissions and trust") just to change colors.
- **New pack capabilities.** No new levels, variables, asset kinds or render
  surfaces. `rfc-theme-labels.md` and others own those.
- **Running the catalog service.** This RFC defines the index format a source
  serves and proposes where the official one lives (§3.1). It adds no hosted
  service: the index is a static file in a GitHub repository.
- **Editing art in the browser.** Remix copies art. Art that follows the palette
  (§5.4) is a pack-authoring convention, not an editor.
- **Signing.** Same position as `rfc-appstore-official-registry.md` R3: TLS to
  the source, and fail closed on anything unverified.

## Design

### 1. Where things live

| Part | Owner | Why |
|---|---|---|
| Validator, install, staging, swap | core (exists) | trust boundary |
| Origin + version record (§2) | core | shared state Update reads |
| Theme sources and index fetch (§3) | core | fetches untrusted data, pins hosts |
| Preview staging and serving (§4) | core | serves untrusted assets to the renderer |
| Tune overlay store and how it renders (§5) | core | merged into what every surface paints |
| `ctx.theme_packs` SDK seam (§7) | core | the published surface for all of the above |
| Theme Studio UI: gallery, preview bar, tune panel, remix dialog | app | passes §5.3's four tests in `rfc-everything-is-an-app.md` |

The Settings → Display install form stays in core, unchanged, as the
works-without-the-app path.

### 2. Origin and version

- `theme.json` gains an optional `version` (a semver string, at most 32 chars).
  Unknown keys are already ignored on install (`rfc-theme-labels.md` §Current
  state), so packs that ship it still install on older gateways.
- Install writes `<themes_dir>/.origin/<slug>.json`, sibling to the pack and not
  inside it:
  `{"type": "github"|"local"|"upload"|"source", "url"?, "ref"?, "source_id"?, "version"?, "installed_at"}`.
  Keeping it outside the pack means a reinstall can't be spoofed by a pack that
  ships its own origin file. It also stays out of the pack's byte caps.
- Update = re-run `_do_install` from the recorded origin. `local` and `upload`
  origins can't update by themselves; the UI says so.

### 3. Theme sources and the index

A **theme source** is an https URL to one JSON index document:

```jsonc
{
  "schemaVersion": 1,
  "kind": "theme-index",
  "packs": [
    {
      "slug": "high-tide",
      "name": "High Tide",
      "version": "1.4.0",
      "level": 2,
      "group": "Nature",
      "tags": ["idle-scene", "ghost", "top-bar"],
      "palette": { "dark": ["#071A26", "#0E2A3C", "#4FC3E8", "#D9ECF5"], "light": ["…"] },
      "preview": "https://…/high-tide/branding/preview.png",
      "source": { "type": "github", "url": "https://github.com/OWNER/REPO", "ref": "v1.4.0", "subdirectory": "themes/high-tide" }
    }
  ]
}
```

- **Its own document, not an app registry entry.** App entries carry install
  semantics (`resources`, `detectInstalled`, a trust class) that mean nothing for
  a pack, and an unknown `source.type` makes the app client fail closed
  (`rfc-appstore-official-registry.md` §3.1). Sharing the Sources *UI* is fine.
  Sharing the *entry schema* is not (§Alternatives 1).
- **Install from an index entry is the existing install.** The entry's `source`
  maps to `_do_install`'s `github` path, extended with `ref` and
  `subdirectory`. The index's own fields are display hints only. After install,
  the pack's own `theme.json` is the truth. If name, slug or level differ from
  the entry, the install says so and keeps the pack's values.
- **Display fields are untrusted text.** Sanitize them like `branding.botName`
  (strip, cap, `isprintable()`). Palette values go through `_sanitize_css_value`.
  The preview image is fetched by the gateway and served from its own origin,
  never hot-linked by the browser. It is capped in size and limited to
  `png`/`webp`.
- **Fetch rules.** https only, credential-free URLs, redirects re-checked,
  1 MB index cap, cached for an hour like the app catalog. A fetch failure shows
  the cached copy and says it is stale.
- **Who can add a source.** Adding or removing a source is an owner-gated write,
  through the same `_theme_write_refusal` (`require_owner_for_dashboard_caller`)
  gate every theme write uses today.
- **Org control.** Theme sources reuse the App Store's source plumbing in
  `src/kiro_crew/apps/registry_pipeline/sources.py`: edition-pinned rows
  (`_pinned_registries`) and operator-configured rows merge into one effective
  list (`_effective_registries`), and the clone-host trust check
  (`is_clone_host_trusted`) applies. An org pins or blocks theme sources in the
  same place it governs app sources. Theme rows carry `kind: "theme-index"`, so
  the app catalog never reads them as app registries.

#### 3.1 The official theme source

The official source is a theme repository under the `KiroCrewCaptain` GitHub
account. That account already hosts the official App Store apps (for example
[kirocrew-app-design-critique](https://github.com/KiroCrewCaptain/kirocrew-app-design-critique))
and is the maintainers' automation account in `.github/CODEOWNERS`.

- The repository holds the packs and a `theme-index.json` at its root, built
  from each pack's `theme.json` by a script in that repository.
- Core ships it as the one default source. A person can remove it, the same as
  any other source.
- Packs reach it by pull request to that repository. Its maintainers review
  them. Every pack still goes through `_validate_theme_dir` when it is installed.
- A seed set of about 70 Level 2 packs (core, Festivals and Cities groups,
  each with a `branding/preview.png`) is ready to move there.

### 4. Preview

- `POST /api/themes/preview` with an index entry or the same source shapes
  `install` takes. Core stages the pack exactly as `_do_install` does
  (`_validate_theme_dir(..., installing=True)`), but into
  `<themes_dir>/.preview/<token>/` and not under a slug.
- Assets are served under `/api/theme/preview/<token>/…` through the same
  handlers and the same render-time allowlist as an installed slug. The token is
  random, tied to the dashboard session, and lasts 30 minutes. A periodic sweep
  and gateway start remove stale preview trees.
- The client applies the preview through the same `applyTheme` path, but holds
  it in memory. It never writes `/api/config/theme` or the `mc-color-theme`
  cache key. A reload, **Exit**, or the token expiring returns the saved theme.
- **Experience parts during preview.** A preview never runs the
  first-activation consent dialog. Overlays (`ExperiencePart` in
  `website/src/utils/themeConsent.ts`) default **on**, so you see the pack as it
  is meant to look. This is the same rule a registered theme's overlays already
  follow (`REGISTERED_OVERLAYS_PACK`: "they show until turned off"). A person who
  has turned overlays off in their existing Experience settings, or who has
  `prefers-reduced-motion` set, sees the preview without them. No new setting is
  added. Sounds and persona stay off in a preview, since neither is something
  you can see on the page.

### 5. Tune

A **tune** is a small overlay on top of one installed pack:
`<themes_dir>/.tune/<slug>.json`.

```jsonc
{
  "formatVersion": 1,
  "base": { "slug": "high-tide", "version": "1.4.0" },
  "dark":  { "--accent": "#FF8A65", "--ring": "#FF8A65" },
  "light": { "--accent": "#C2410C" },
  "fonts": { "sans": "Mulish" },        // any family the Font Family picker offers
  "experience": { "overlays": true, "motion": "low" }
}
```

1. **Merge order:** pack variables, then the tune, then the existing per-surface
   rules. The tune passes the same `_strip_to_allowed_vars` and
   `_sanitize_css_value` as a pack, at write time and again at read time.
2. **It never edits the pack.** Removing the tune file restores the pack exactly.
3. **It survives updates.** A pack update keeps the tune. If the update drops a
   variable the tune sets, that key is ignored and the UI marks it `stale`.
4. **Art can follow the palette.** Pack SVGs that use `currentColor` or theme
   CSS variables recolor automatically. That is a pack-authoring convention to
   document in `website/docs/theming-contract.md`, not a render change. Art with
   fixed colors stays as it is.
5. **Fonts.** A tune can pick any family the dashboard already supports: the
   pack's own fonts, the bundled web fonts (`BUNDLED_WEB_FONT_FAMILIES` in
   `website/src/utils/fontFamilyOptions.ts`), and the installed fonts the Font
   Family picker finds (`useFontOptions`). A tune adds no font bytes. It stores a
   family name, which is checked like any other font value. If the family is
   missing on another machine, the pack's own font is used.
6. **Contrast checks.** The tune panel shows WCAG ratios for the pairs the
   dashboard uses (text on card, accent on bg, accent foreground on accent). It
   warns and never blocks.

This is the same shape as `AppearanceStore.set_colour_map`: a recolouring kept
beside an untouched pack, with a flag the list shows.

### 6. Remix and export

- **Remix** copies an installed pack, plus its tune if you choose, into a new
  staged pack with a new `name`/`slug`. It adds
  `"basedOn": {"slug", "name", "version"}` to `theme.json`, and keeps the
  original `LICENSE.txt` and font licenses. A tune font that the pack doesn't
  ship is kept as a family name and is not copied in. The result is installed through
  `_do_install`'s `local` path from a private staging directory, so a remix that
  fails validation can't be saved.
- **Export** zips a pack (and optionally bakes in its tune) in the layout
  `extract_theme_zip` accepts. Round-trip: export, then upload-install, gives an
  identical pack.
- **Publish** is not a core feature. The Studio app can open a pull request
  against a source repo with the user's own `gh` sign-in, and only after a
  confirm step showing what will be pushed. That is the app's own declared
  permission, not a new core reach.

### 7. `ctx.theme_packs` SDK seam

A new seam, by reference like `ctx.appearance_packs`. Every method calls core;
none is a copy.

| Method | Calls |
|---|---|
| `list_installed()` | `_list_themes_sync` + origin and tune records |
| `list_sources()` / `fetch_index(source_id)` | §3 |
| `install(entry)` / `update(slug)` / `uninstall(slug)` | `_do_install` and the existing delete |
| `preview_start(entry)` → token / `preview_end(token)` | §4 |
| `get_tune(slug)` / `set_tune(slug, tune)` / `clear_tune(slug)` | §5 |
| `remix(slug, name, include_tune)` / `export_zip(slug, include_tune)` | §6 |

Every write goes through the same owner gate (`_theme_write_refusal`) the HTTP
handlers use. Applying the active theme stays a user action in the
dashboard. An app can't silently switch someone's theme.

## Migration plan

Each phase is one PR, ships alone, and can be dropped alone.

| Phase | Ships | Exit criteria |
|---|---|---|
| **P1 Version + origin** | §2; Settings shows version and an Update button for `github` origins | A pack installed from GitHub has `.origin/<slug>.json`; reinstalling a newer `version` from the same URL updates it in place; a `local` origin shows no Update button; packs without `version` still install. |
| **P2 Preview** | §4 endpoint, staging, sweep; a Preview button in Settings for a GitHub URL | A previewed pack paints without any write to `/api/config/theme`; reload shows the saved theme; overlays run by default and stay off for someone whose Experience settings or `prefers-reduced-motion` turn them off; sounds and persona never run in a preview; a pack that fails `_validate_theme_dir` can't be previewed; stale `.preview/` trees are gone after the sweep. |
| **P3 Tune** | §5 store and merge; the editor can open "Tune this pack" | Clearing a tune restores byte-identical computed variables; a disallowed variable in a tune is dropped on write and on read; a tune survives a P1 update; a stale key is reported. |
| **P4 Sources + index** | §3 fetch, cache, owner-gated source list; the official `KiroCrewCaptain` source as the default (§3.1) | A malformed or oversize index is refused whole; display fields are sanitized; preview images are served from the gateway origin; install from an entry equals install from its `source`; removing the default source sticks across restarts. |
| **P5 SDK seam** | §7 `ctx.theme_packs` | Each method has a parity test against the HTTP handler it wraps; a governance refusal reaches the app as a refusal. |
| **P6 Theme Studio app** | the app, in its own `KiroCrewCaptain` repository: gallery, preview bar, tune panel, remix/export | Removing the app leaves P1–P4 working from Settings; every string translatable; passes `rfc-everything-is-an-app.md` §5.3. |

P2 and P3 depend only on P1. P4 depends on P1. P5 needs P1–P4. P6 needs P5.

## Backward compatibility

- Packs without `version` install and render as today. P1 shows no version and
  offers Update only when there is an origin.
- The new top-level keys (`version`, `basedOn`) are ignored by older gateways,
  as unknown keys are today.
- The dot-directories (`.origin/`, `.tune/`, `.preview/`) are skipped by
  `_list_themes_sync`, which already ignores dot-prefixed directories.
- **One-way doors:** the `.tune/<slug>.json` format and the index
  `schemaVersion: 1` are persisted or published formats. Both carry a
  `formatVersion` / `schemaVersion`, and an unknown one fails closed (ignore the
  tune; refuse the index).

## Security considerations

- **No new code paths into the renderer.** Index-installed packs, previews,
  tunes and remixes all reach the page through `_validate_theme_dir` at install
  and the existing render-time allowlist. That includes the `overrides.css`
  denylist/allowlist split, `_THEME_CSS_FORBIDDEN`, the HTML deny rules for
  overlays and top bars, and the per-level byte and entry caps.
- **Preview is still untrusted content.** Staged and validated like an install,
  served from the gateway origin, with a session-bound expiring token. The token
  must not be guessable or usable across sessions.
- **Remote fetch.** https only, no credentials in URLs, redirects re-checked,
  size caps, and the owner gate on adding a source. The browser never fetches
  from a source host directly.
- **Untrusted text.** Index display fields and `basedOn` are sanitized like
  `branding.botName`, and never rendered as HTML.
- **Supply chain.** An index entry pins `ref`. Update shows the version change
  before it applies. No signature check (Non-goals). Trust is TLS to the source
  plus the validator.
- **App seam reach.** `ctx.theme_packs` adds no filesystem or network reach
  beyond what core already does for these operations. It cannot apply a theme
  for the user.

## Alternatives considered

1. **Ship each theme as an App Store app.** Reuses Discover as-is. But every
   theme would need app trust, and an app's code runs in the gateway. The trust
   boundary would be wrong for data.
2. **Put theme entries in the app registry with a new `source.type`.** Older
   clients fail closed on an unknown type, which would hide the whole entry
   (and the registry RFC calls hiding an entry the costly failure). It also
   mixes install semantics that don't apply. Sharing the Sources settings UI gets
   most of the benefit.
3. **A third-party gallery app with no core change.** It would have to
   reimplement install or validation (a second validator that drifts), and it
   could not preview without writing the user's theme config.
4. **Tune by editing the installed pack.** Simple, but the next update wipes it,
   and "restore original" means reinstalling.
5. **Extend only the existing theme editor.** Covers part of Tune, not discovery,
   preview or updates.

## Open questions

Settled while drafting (recorded here so review can push back):

- **Official source:** a theme repository under `KiroCrewCaptain` (§3.1).
- **Preview and overlays:** on by default, off through the existing Experience
  settings (§4).
- **Tune fonts:** any family the dashboard supports (§5.5).
- **Where the Studio lives:** its own repository under `KiroCrewCaptain`,
  listed in the official app catalog like the other `kirocrew-app-*` apps. Core
  ships only P1–P5. It affects P6 only.
- **Org control of sources:** reuse the App Store's source plumbing, so an org
  pins or blocks theme sources in one place (§3, "Org control"). The cost is
  that P4 touches `registry_pipeline/sources.py` rather than adding a smaller,
  separate list. It affects P4 only.

Nothing is left open. Each settled answer above can be reversed in review
without changing the other phases.
