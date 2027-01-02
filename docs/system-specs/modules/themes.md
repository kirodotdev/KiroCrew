# Themes Module

## Overview

The dashboard is fully skinnable. A **theme** ranges from a bare color palette
up to a full "experience pack" (fonts, sandboxed overlays, audio, persona). A
color theme is the degenerate case of a pack — the whole spectrum lives behind
**one Theme dropdown** in Settings → Display: install many, select one.

Themes are a **standalone subsystem built on `useTheme`**, not Kiro Crew apps. This document is the **source of truth** for the end-to-end subsystem.
The frontend pack-author contract (the CSS-var surface and the
`overrides.css` selector allowlist) lives in
[`website/docs/theming-contract.md`](../../../website/docs/theming-contract.md);
where the two overlap, this spec governs.

## Browser toolbar colour

`useTheme` updates the existing `theme-color` meta tag from the resolved `--bg`
token after theme changes, including installed-palette refreshes. It reads the
target token rather than the body's in-progress colour transition. Before CSS
supplies a token, the HTML boot colour remains in place. Browsers decide whether
and where to use this hint; it does not change the page's colours.

## A relay Crew in front

A relay Crew's pane fills the desktop window under the local top bar, so the
local dashboard around it (the top bar, the rail, anything docked, menus) takes
that Crew's mode while it is in front, as an SSH Crew's header does by being the
pane's own. The Windows caption buttons follow it too: the dashboard pushes its
painted mode (`setTitleBarOverlayTheme`), and the shell stores it on that
window only (`_mcCaptionMode`, `runtime/window/chrome.js`), so a zoom step or a
focus re-sync repaints the stored mode, no other window takes it, and
`nativeTheme.themeSource` keeps the person's own. The shell reads the pane page's `data-mode`
when the pane shows and again on each theme colour change
(`did-change-theme-color`; the colour itself, a palette's background, is not
read as a mode), and tells the dashboard only whether it is dark;
`RelayCrewPaneHost` sets `hooks/themeModeOverride.ts` once the pane's page has
drawn (before that its colour is the boot page's), and `useTheme` paints that
mode over the person's own, and publishes it as the context's `theme`, without
saving it. Only the caption push carries that mode to the shell; the native
theme and the splash accent keep the person's own: the splash accent is not
reported meanwhile, and a Scheduled preference is handed to the shell as the
own resolved mode (`data-mode-pref`), since the shell reads `data-mode` for that
preference. Local, or a pane closing, clears
it. Only the mode follows, not the palette.

## Contrast setting

Settings → Display → Appearance has a **Contrast** row, a browser-local choice like
Translucent panels. It is one more input to the palette the shell paints, beside
the color theme and the mode, and it never rewrites the stored theme pick.

- **Key and event.** The choice lives in `localStorage` under `mc-contrast`
  (`CONTRAST_STORAGE_KEY`, `website/src/utils/contrastPreference.ts`). `normal`
  is the default and is stored as an absent key. Setting the choice also fires
  the same-tab `mc-contrast-changed` event (`CONTRAST_CHANGED_EVENT`) with the new
  value in `detail`, so a store that refuses the write cannot undo the flip.
- **Three options.** `normal` paints the chosen theme. `auto` paints the built-in
  High Contrast theme (`highcontrast`) while the OS reports `prefers-contrast:
  more`, and the chosen theme otherwise. `more` paints it always. Mode still
  picks the light or dark version of High Contrast.
- **Where the swap happens.** Only `useTheme`'s `applyTheme` writes
  `data-theme`, and it swaps the slug at that moment. `colorTheme`, the stored
  `mc-color-theme` and the Theme dropdown's value are untouched, so turning
  contrast off, or the OS dropping its request, brings the pick back. While the
  swap is in effect the Appearance page shows a notice, and the picked theme's entry
  reads "paused for High Contrast". On the settings page the notice's button
  opens the Contrast row through the settings link (`settingsRoute`, brought
  into view by `useSettingHighlight`); the embedded settings page has no such
  route, so its notice has no button.
- **Pack overrides, code theme and experience layer.** An installed pack has
  three more colour sources than the root palette, and none may undo the
  setting. Its `overrides.css` can set the color tokens below the root palette:
  while High Contrast is wanted, `useTheme` keeps the pack's scoped `<style>`
  element out of the document (`suspendThemeOverrides`) and puts the same element
  back when contrast is no longer wanted, so switching needs no refetch. Its
  `assets.codeTheme` (read by `usePierreThemes`) and the paint of its Level-2
  experience layer (overlays, top-bar strip and sounds in `ThemeExperienceLayer`)
  follow `paintedTheme` from the theme context, which is `highcontrast` while
  contrast is wanted and `colorTheme` otherwise. Code and diff blocks then use the
  built-in pair and the layer draws no overlay, strip or sound. The layer still
  resolves the pack, its saved choice and the persona consent dialog from
  `colorTheme`, so turning Persona on stays possible while contrast is wanted.
  Readers that edit or send the pick (the settings rows, the consent record, the
  chat `color_theme` field) keep `colorTheme`. When the pick already is
  `highcontrast`, nothing is paused, and the Appearance page shows no paused label or
  notice.
- **Cross-tab repaint.** The hook (`useContrastPreference`) follows the
  `mc-contrast-changed` event, the `storage` event for a change made in another
  tab of the same origin, and the OS media query. A tab that receives a `storage`
  event only reads the new value and writes nothing back. The `storage` event
  counts only for the real `localStorage`; the onboarding look preview, which
  swaps in its own storage facade, keeps the value it loaded with until it
  reloads.

## Capability Tiers

`theme.json` MUST declare `"formatVersion": 1` (required integer major,
mirroring the platform layer's pinned-`CONTRACT_VERSION` precedent). Validation
rejects a missing/non-integer value, and rejects an unknown major with an
explicit *"this pack requires a newer version of Kiro Crew"* message — never the
opaque generic-validation errors — so an older Kiro Crew degrades honestly when
handed a newer pack. Semantics changes within a major stay backward-tolerant;
breaking manifest changes bump the major.

A pack's JSON files (`theme.json`, `variables.json`, a saved custom theme record,
and an appearance pack's `manifest.json`) are read with
`user_json.loads_user_json`, which accepts one leading UTF-8 byte-order mark: an
editor that writes one (Windows Notepad does) must not turn a valid hand-edited
file into "not valid JSON" or drop the pack from the list.

An appearance pack's other files (the art a slot names, a sound cue's base64
text, a sprite source image) are read through `AppearanceStore._read_pack_file`,
which decodes them as `utf-8-sig`: one leading UTF-8 byte-order mark is dropped,
and a file without one reads exactly as `utf-8` reads it. Without that, the mark
stays on the text as U+FEFF, base64 decoding refuses it, and a valid cue or
sprite sheet saved by a tool that writes the mark (Windows PowerShell 5.1's
`Out-File -Encoding utf8` does) is dropped as unreadable. Only the first mark is
dropped, and a UTF-16 or UTF-32 pack file is still not decoded.

A pack's text files (`persona.md`, `styles/overrides.css`, overlay and top-bar
HTML) are read as bytes and checked with `user_json.wide_bom_reason` before they
are decoded. A file saved as UTF-16 or UTF-32 (Windows PowerShell 5.1's `>` writes
UTF-16LE with a mark), marked or, for UTF-16, unmarked, is refused at install with
`<file>: it is saved as UTF-16; re-save it as UTF-8`. Re-reading a pack that is
already installed (the theme-detail route) does not apply the refusal, so a pack
that predates it keeps loading. Decoding it as UTF-8 would
hand the validators a NUL after every character, so `persona.md` would be refused
for wording it contains and `overrides.css` would install with no effect. UTF-8
with or without a mark keeps installing. The asset descriptor does not surface
`personaInfo` for such a file.

`theme.json` also declares a `level` (0/1/2) that gates which asset categories
a pack may ship. Validation is tier-scaled to payload trust.

| Tier | `level` | Surface unlocked |
|---|---|---|
| **L0 Color** | 0 | the 61 theme CSS variables (dark + light) only |
| **L1 Branded** | 1 | + `branding/` (logo, favicon, wordmark, welcome, splash), `styles/fonts/`, scoped `overrides.css`, `loader/*.png\|webp\|gif\|svg` |
| **L2 Experience** | 2 | + `overlays/` + `topbar/` sandboxed HTML, `audio/`, `persona.md` |

Level-1 and Level-2 manifests may also declare `loaderIcons`: 4–8 distinct
names from the bundled stock-symbol allowlist (`cloud`, `flower`, `heart`,
`moon`, `sparkles`, `star`, `sun`, `zap`). The backend validates and surfaces
the names in the theme asset descriptor; the frontend maps them to bundled
Lucide components and reuses the existing carousel. No component code, SVG, or
asset path crosses the manifest boundary. Missing declarations preserve the
Kiro ghost poses, and trusted compiled themes retain the broader
`registerThemeBranding()` component seam.

Level-1 and Level-2 manifests may also declare `codeTheme`,
`{"dark": "<scheme>", "light": "<scheme>"}`: the Shiki scheme every code and diff
view uses in that mode (a Level-0 pack's is ignored). The backend passes each
string value to the asset descriptor and checks nothing else, so nothing is
refused at install. The
frontend (`pierreThemesFor`, `website/src/pierre/config.ts`) uses a name only when
the build bundles that scheme (`@pierre/theming`'s collection); a mode left out,
or a name it does not bundle, keeps the stock `pierre-dark` / `pierre-light`
scheme for that mode. The one highlighter pool every view shares starts on the
active pack's pair and is re-themed when the pack changes, which re-renders the
open views.

A manifest at any level may declare `"settingsTiles": "palette"` to opt the
Settings icon tiles into the pack's palette; the default, `"fixed"`, keeps the
fixed system hues every theme paints. Install refuses any other value
(`_validate_theme_dir(installing=True)`); a re-read keeps loading and treats an
unknown value as `"fixed"`. `api_theme_detail` carries `settingsTiles: "palette"`
only when the manifest says so, and `buildCustomThemeCss` then emits the
tile-scoped role map (`website/docs/theming-contract.md`). Editor themes have no
`theme.json` and keep the fixed hues.

Installed packs may also supply the loader **art**, not just select symbols:
`loader/*.png` `.webp` `.gif` `.svg` (1–8 images, Level 1) are the pack's own
loader art: one image renders on its own, 2–8 are cycled by the stock carousel.
Animated WebP/APNG/GIF and animated SVG self-animate inside the `<img>`, so a
pack can ship a single fully-authored loop. Under `prefers-reduced-motion:
reduce` each loader image is instead painted once, at its first frame, onto a
`<canvas>` (`PackLoaderImage`, `website/src/pages/chat/PackLoaderImage.tsx`):
nothing on the page can pause an image's own animation, and theme overlays
already stand down under reduced motion. Each is served through the ordinary
asset route with a strict Content-Type + `nosniff` under `_THEME_ASSET_CSP`
(`default-src 'none'; sandbox`) and referenced only as an `<img>` — SVG is safe
the same way `logo.svg` is (an `<img>`-loaded SVG runs in the browser's secure
static/animated mode: no scripts, no external loads, animation still plays), so
it needs no HTML-serving route of its own. The frontend
`resolveLoader` precedence is: compiled `loader` → pack images (one on its own,
2–8 cycled) → `loaderIcons` (manifest, then compiled) → the default poses.

The empty chat's welcome screen (`WelcomeView`) has one brand-mark slot, and a
Level-1 pack fills it with `branding/welcome.svg|png|webp|gif` (256 KB, served
and rendered like the loader art through `PackLoaderImage`, so an animated image
plays in place and holds its first frame under `prefers-reduced-motion: reduce`).
Precedence: compiled `registerThemeBranding()` `logo` → pack welcome image →
pack `logo` → the stock ghost. So a pack that ships only a logo shows it there
too, matching the left rail. The mark floats while the window has the focus and holds still,
where it is, while it has not (`useWindowAway`): an endless animation keeps the page painting. The left rail and the narrow-screen header draw the
logo through `PackLoaderImage` as well, so an animated logo holds its first frame
under reduced motion.

The desktop app's boot splash (`website/electron/loading.html`, the "waiting for
gateway" screen) paints before any gateway can serve a pack, so a Level-1 pack's
`branding/splash.svg|png` (512 KB) reaches it through the shell. Each time the
active theme's branding is applied, `reportThemeSplash`
(`website/src/hooks/themeSplash.ts`) fetches the image and hands its bytes to the
main process, or hands it `null` when the theme ships none; a custom selection
whose detail has not loaded, or an image download that fails (an expired session
mid-refresh, a network blip), hands over nothing, so a slow or failed load keeps
the stored art, as it keeps the render cache.
`website/electron/theme-splash.js` keeps the last one as `theme-splash.png|svg`
in the shell's own userData directory and refuses any other type, an empty body
or one over 512 KB, which clears the stored art. `splashQuery` passes the file as
`?splash=` on every splash paint, cold boot and reconnect alike. The art takes the
place of the ghosts, over the theme accent the splash already follows; with no
art, or art that fails to load, the stock ghosts play.
Under `prefers-reduced-motion: reduce` the art's `<img>` stays hidden and only
decodes it, and one frame is painted onto a canvas, as the dashboard's
`PackLoaderImage` does, so an animated SVG holds still.
Like the accent, it is the last value any dashboard window reported, so it shows
from the launch after the theme is picked.

Constants (`dashboard/theme_validate.py`): `_THEME_MAX_LEVEL=2`,
`_THEME_MAX_FONTS=6`, `_THEME_MAX_OVERLAYS=5`, `_THEME_PERSONA_MAX_CHARS=2000`,
plus per-file byte caps (`_THEME_FILE_CAPS`) and per-level entry-count + total
uncompressed byte ceilings.

### Fonts are role-tagged

Each entry in `theme.json`'s `fonts` list carries a `role` of `sans` or `mono`
(absent ⇒ `sans`, so pre-role packs keep their meaning). A role fills a CSS token
— `--theme-font-sans` / `--theme-font-mono` — that the Font Family preference
reads through, which is what routes a pack's proportional face to the Sans option
and its monospace face to Mono while System stays on the OS face. `--mono` reads
the mono token as well, so code surfaces follow a pack's monospace face.

The indirection is load-bearing: the preference applies `--font-body` as an inline
style on `<html>`, and an inline declaration outranks every selector, so a pack
declaring `--font-body` on its own `[data-theme=…]` block would never win.
`_THEME_MAX_FONTS` covers both roles at once, so shipping a mono face does not
cost a sans weight. Declaring any font token — or `font` / `font-family` on a
whole-UI surface — in `overrides.css` is rejected **at install**
(`_overrides_font_violation`, which decodes CSS escapes and matches the `font`
shorthand as well as the longhand) and dropped by the runtime scoper, keeping the
manifest the single route and the preference honest for every pack.

The font layer is gated behind `_validate_theme_dir(..., installing=True)` rather
than applied on every call, because that function also runs when the theme-detail
route re-reads an installed pack — and that route answers 500 on a validation
failure, which the dashboard fetches for every theme at boot. Enforcing it there
would drop a pre-rule pack out of the theme map entirely, colours included. The
runtime scoper still removes the pin, so the preference is protected either way.

## File-drop artwork contrast

`ChatDropOverlay` renders its transparent file-chomper image with the stable
class `chat-drop-art` and paints no inline colour. `website/src/styles/chat-transcript.css`
(next to the loader-ghost block) gives that class a 1px black silhouette
shadow (`drop-shadow`) under `[data-mode="light"]`, the resolved mode
`useTheme` writes on `<html>`, so it applies to installed light palettes too.
The white ghost and paper stay visible against light backgrounds without
recoloring the artwork or changing drag behavior. Dark palettes are excluded
by the selector, not by an assumption about their `--bg`, and render the art
as they did before. Only a compiled edition theme's own CSS can override the
rule. An installed pack cannot: `chat-drop-art` is not an `overrides.css` class
hook, so `scopeOverridesCss` drops any rule that targets it, and palette tokens
cannot reach the hardcoded shadow value.

## Terminal text contrast

The built-in terminal's 16 ANSI colours come from the active theme
(`website/src/utils/terminalPalette.ts`), and ANSI white is the light end of
that palette, so on a light theme it is the terminal background itself. Shells
paint ordinary text in it (PowerShell's PSReadLine draws arguments as `\e[37m`).
`CliPanel` therefore builds its one xterm with `minimumContrastRatio: 4.5`
(`TERMINAL_MIN_CONTRAST_RATIO`, WCAG AA). xterm darkens or lightens a cell's
foreground at render time only when it falls below that ratio against the cell's
background, so the floor holds in both polarities and for every theme, an
installed pack included. Backgrounds and colours that already pass the floor are
unchanged. The option is set at construction and a theme change only swaps
`options.theme`, so the floor stays in force across theme switches.

## Install Pipeline

1. **Source** — a local directory (read in place, then copied into staging), an
   uploaded `.zip`, or an https `github.com` repo
   shallow-cloned server-side (`_clone_github`, `--depth 1`, 30s timeout, host
   allowlist). The clone spawns through the sandbox chokepoint, which fails
   **closed** where no OS sandbox backend exists: that refusal answers `503`
   with `code: "theme_install_sandbox_unavailable"`, never an unsandboxed
   retry — the URL is user-influenced and `git clone` executes remote content.
   A **local** source spawns nothing, so it stays available on such a host.
   A **`.zip`** upload (`POST /api/themes/install-zip`, the archive as the body)
   is how a browser that is not on the gateway host installs a pack: a folder
   path names the gateway's filesystem, which a phone cannot reach.
   `dashboard/theme_zip.py` unpacks it into a private temporary directory and
   refuses what only an archive can express — a name that leaves the directory
   (absolute, `:` in any component, `..`, backslash, or a target that does not
   resolve under the directory), a component Windows rewrites on write (a
   trailing dot or space, or a device stem such as `nul` or `com1.txt`), a symlink or other non-regular entry, a file
   and a folder sharing one name, a path over six parts (even metadata),
   an unreadable member, a member compressed
   with anything but stored or deflate (`zipfile` decompresses a whole BZIP2 or
   LZMA buffer at once, before any byte count sees it), more entries than the
   largest tier allows (vetted by `zip_vet.vet_zip_inventory_bytes` before
   `zipfile` parses the directory), or more unpacked bytes than it allows
   (counted on the bytes written, not only the headers). Refusals answer `400`
   with `code: "theme_zip_invalid"`; an empty body is `400` `theme_zip_empty`,
   an oversized one `413` `theme_zip_too_large`. macOS metadata
   (`__MACOSX/`, `._*`, `.DS_Store`) is skipped, and a pack wrapped in one
   top-level folder is found inside it. The unpacked directory then goes through
   the same local-source steps below; the governance gate is the same one.
2. **Stage** — the source is copied into a private staging snapshot
   (`.install-staging-<token>`) via a per-file, symlink-rejecting,
   byte-bounded loop (`_copy_installed_theme`). The source dir remains
   attacker-writable throughout, so nothing read from it is trusted twice:
   the copy enforces a hard cumulative byte ceiling, and everything after
   this step operates on the snapshot only.
3. **Validate** — `_validate_theme_dir(stage, installing=True)` runs on the immutable staging
   snapshot and returns `(record | None, error)`: tier-gated category
   allowlist, filename allowlist, per-file/total size caps, symlink rejection,
   path-traversal rejection (`_safe_theme_slug`), CSS/HTML denylists, audio
   magic-byte sniff, and persona bounds. Validating the snapshot (not the
   source) closes the validate/copy TOCTOU class. Layout and manifest-schema
   problems (a missing or non-positive `formatVersion`, a bad `level`/`name`/`emoji`/
   `loaderIcons`/font role, a refused or level-gated folder or file, a missing
   `variables.json`) do not stop the walk, nor does a content error (only the
   first is kept): the error lists every one, joined with `; `; each refused part
   carries `_theme_entry_hint`'s note on where it belongs (`sounds/` → `audio/`,
   `branding/loader.svg` → `loader/`; none when it is already there); the allowed
   layout ends the error once. A refused folder's contents still count.
4. **Promote** — the validated snapshot is atomically renamed into
   `~/.kiro/crew/themes/<slug>/`. Concurrent installs of the same slug are
   serialized so staging never clobbers a live pack. **Re-install overwrites**
   (the update path); a `409` is returned only when a slug collides with an
   editor-created custom record.
5. **Record** — under the same per-slug lock, right before the swap, the install
   writes a promotion journal, `.sources/<slug>.json.swap` (the backup name the
   old pack directory is about to be renamed to, `.<slug>.old-<token>`, and that
   directory's identity: `st_dev` and `st_ino`, on Windows the volume serial and
   the file id `os.stat` reports, plus its creation time when it can be read), and
   then sets the slug's older record aside (it names the previous source) by
   renaming it to `.sources/<slug>.json.prior`. Neither file is ever read as a
   record or served, and the journal is owner-only like the record. If either
   cannot be written or set aside, or a real `.sources/` will not open (for example under
   `EMFILE`), the install is refused with `503 theme_source_record_stuck` and
   the old pack and record are left as they were. The message says the theme
   records directory is the cause; the gateway log names the directory, its
   mode and whether this account owns it, since a directory that never opens
   (mode `000`, another owner) refuses every install until it is fixed. A
   missing `.sources/`, or a link or file in its place, counts as no record.
   Right after the swap it
   writes where the pack came from to `~/.kiro/crew/themes/.sources/<slug>.json`
   (`dashboard/theme_sources.py`; file `0600`, and on Windows an owner-only
   DACL set on the staged file before it is written; a read or write takes
   group and other access off the directory but never adds an owner bit, so a
   `.sources/` the operator made read-only stays read-only): schema `1`, the `type` (`github`, `local` or `zip`),
   the `url` exactly as accepted or the resolved local `path`, the commit the
   clone checked out (`git rev-parse HEAD` through the same sandbox chokepoint;
   `null` when it cannot be read, which never fails the install), a SHA-256 of
   the validated snapshot, the install time, and a random `generation` per
   promotion (added within schema 1: older records lack it), which is what lets
   refresh's under-lock re-read tell two same-second installs of the same bytes
   apart. A zip upload records no
   locator: its unpacked folder is temporary. The record sits beside the pack,
   not in it, because the swap replaces `<slug>/` whole and an in-pack file
   would be served by the asset route; the list skips dot-prefixed entries and a
   slug cannot start with `.`. Records are read, written and removed only
   through a descriptor for `.sources/` opened as a real directory (no link
   followed; the leaf is reached relative to it on POSIX), so a link or file in
   its place means "no record" and nothing is written or removed through it. A
   record that cannot be written leaves the install in place with no record
   for the slug (the older one was set aside before the swap and is removed), and adds
   `"source_recorded": false` to the response; the pack then reads as not
   recorded until it is installed again. Once the new pack has landed the
   set-aside record is removed right after the landing rename, and the journal
   after the new record is written. A swap that fails before the new pack lands
   moves the old pack back and, still under the lock, renames its set-aside
   record back, byte for byte, whatever identity the filesystem reports after
   the renames. A process that stops at any step leaves the journal and the
   set-aside record, and recovery reads no pack file: when nothing is at the
   slug and the journal's own backup (`.<slug>.old-<12 hex>`, the only name a
   journal can give) is a directory, the backup is renamed back by that name, so
   the theme is listed again; then the journal's identity decides the record
   alone. The directory at the slug has it, so the record is renamed back;
   another directory is there, so the record is removed, and the backup with it
   only when its identity matches the journal's (one that proves neither keeps
   every file, below). A record is therefore never put back onto another
   directory, however alike its bytes, and on a filesystem whose identity changes
   across a rename a pack recovered after a crash is listed but unrecorded. A
   journal with no identity, one this code did not write (a link, another shape,
   a backup name other than the swap's own), or none at all, proves no
   directory: the record is removed and the pack stays unrecorded, never
   mis-recorded. A read that fails for a reason other than absence (an `lstat`,
   a creation time, the journal, the set-aside record), an identity read that
   gives less than the journal holds (a journal written without a creation time
   is compared by device and inode alone), or something other than a directory at
   the slug while the backup is still there, is inconclusive: every file stays,
   a later read finishes the job, and an install meanwhile is refused with `503
   theme_source_record_stuck`. The list takes one listing of `.sources/` and
   runs recovery only for the slugs it names, including a slug whose directory
   is missing, so a pack left only in its backup is listed again; refresh
   recovers before it looks for the pack. Both read without the per-slug lock
   and take it for recovery without waiting; while a promotion holds it they read
   the record as it stands and leave its files alone. A live record always wins
   over a set-aside one. `DELETE` removes the record, the set-aside record and
   the journal; when one cannot be removed it answers `500
   theme_delete_incomplete` (the pack is gone, the record stays), and a retried
   `DELETE` clears them under the same lock although the pack is gone. Editor
   create, install and `DELETE` settle a cut-short promotion of the slug under its
   lock before they claim or remove it, so an old pack left in its backup is put
   back first (and `DELETE` removes it with the rest); while that is inconclusive,
   or a real `.sources/` will not open so nothing proves the slug free, they answer
   `503 theme_source_record_stuck` and change nothing. A record whose fields have the wrong JSON type (a list as
   `type`, `true` as `schema`), a `content_sha256` that is not 64 lower-case hex
   digits (every install writes one; refresh compares it when no commit is
   recorded), a `commit` other than `null` or a full lower-case SHA-1 or
   SHA-256 object name (what the installer records; refresh compares two of
   them), or JSON nested past the decoder's limit, reads
   as no record. **Who sees the recorded source.** The recorded `url` or `path`
   reaches a caller only when it is the owner or a teammate
   (`is_owner_dashboard_request`, the predicate the theme write gate asks) and
   the request did not come through the pane relay (`_may_see_install_locator`).
   The rule is the same for the list and for refresh. `GET /api/themes` gives
   every installed row `refreshable` and `install_source.type`, and adds the
   locator only for such a caller. Refresh, for any other caller (a relayed
   pane, an app token, an internal caller), leaves `url` and `path` out of its
   `refresh` block and replaces an install refusal that is not one of the
   module's fixed messages (a source check can quote the path, a clone failure
   the URL) with a fixed message, keeping its status and code. Install, detail
   and delete never read the record, so they cannot echo it; install's errors
   quote only the caller's own input.
   `DELETE` removes the record with the pack. A pack installed before records
   existed has none until it is installed again; nothing is migrated.

### Refresh from source

`POST /api/themes/{slug}/refresh` re-runs the install of an installed pack from
its record: the Display panel's **Refresh** button on an installed row whose
list entry says `refreshable` (a `github` or `local` record). It is the same
install, not a second path:

- It asks the same owner gate as the other theme writes first (the owner or a
  teammate; another dashboard session gets `403 owner_only`), then the same
  governance admission (`capabilities.theme_install`, fail-closed), audited
  with `tool_name: "api_themes_refresh"`. It is in no internal-path list.
- It accepts no body (an empty object at most): the locator comes only from the
  server-side record, which only a successful install writes. The URL re-enters
  `_clone_github` and the path `_resolve_local_source`, so a record edited by
  hand is refused exactly where an install request naming it would be.
- Inside the promotion lock it refuses an upstream whose manifest now derives a
  different slug (`409 theme_refresh_slug_changed`, no twin is forked) and a
  pack deleted or re-installed since its record was read
  (`409 theme_refresh_conflict`, no resurrection).
- `404 theme_not_found` when no pack is installed under the slug, `409
  theme_source_not_recorded` for a pack with no record, `409
  theme_source_not_refreshable` for a zip upload. Every install error passes
  through with its own status, and with its own code where it has one, else
  `theme_refresh_failed` (an old record that cannot be cleared is `503
  theme_source_record_stuck`). Every refusal happens before the swap, so the
  old pack and its old record stay.
- Success answers as install does, plus `refresh: {type, url | path,
  previous_commit, commit, changed}`; `url` / `path` only for the owner or a
  teammate, not through the pane relay (see "Who sees the recorded source"
  above), and the same rule decides whether a refusal may quote the source.
  `changed` compares commits when both are known, else the snapshot digests;
  an unchanged source still re-installs.
- The UI refetches the catalog and keeps the current selection. A list request
  landing between the swap's two renames can still miss the pack and reset the
  selection to the default; that window is the same one any reinstall has, and
  it is accepted rather than closed with more lock work.

### Install a local folder from a change card (`theme.install`)

An agent cannot call `POST /api/themes/install`: the route requires the owner's
dashboard session. It can propose a `theme.install` change card with one parameter,
`source: {type: "local", path}`. GitHub URLs and uploaded ZIP archives remain
Settings-only sources.

- **Admission first.** Preview runs the route's fail-closed,
  SEL-recorded `capabilities.theme_install` admission before reading the source.
- **Preview.** The path passes Settings' local-source screen. The gateway performs
  one pinned, no-link, size-capped read of `theme.json`; it does not walk, copy or
  digest the pack. The card shows the manifest name, slug, emoji and declared level,
  and labels the destination **install** (empty) or **update** (an installed pack);
  Settings checks the variables at install. It records which install holds
  the slot (`_installed_theme_revision`: the directory's device, inode and
  nanosecond mtime, from one `lstat` that follows no link). Declared Level 2 is
  `code_exec`, which the card's risk note states. It offers no card for a source the
  press would refuse: a linked `theme.json`, a source holding the themes directory,
  or one at or under the slot it would replace. A refused proposal returns
  fixed `invalid_theme` text and exposes no validator or manifest detail to the
  agent; a slug an editor theme (`themes/<slug>.json`) already holds is refused as
  `theme_name_taken`, since the press could never apply it, and so is the slug of a
  theme that ships with Kiro Crew, which the card does not replace. The card's path
  must be absolute (on Windows, with its drive) or start with `~/` (`invalid_param`
  otherwise), because the proposer's working folder is not the gateway's. It is
  judged on its text alone, so a `~name` path is refused rather than looked up on
  the event loop; Settings keeps its own path rule. The `theme.json` read uses
  the canonical sensitive-path gate Settings' copy uses.
- **Apply.** The owner's press runs the existing `POST /api/themes/install` route
  under the card hook's exact-plan check, through Settings' local-folder install
  path (`_do_install`) with the card's preview passed in. The install checks its
  staged, validated copy against the previewed slug, level, name and emoji, and,
  under the destination's slug lock right before the swap, that the destination
  is still the previewed slot holding the previewed install (none for install).
  Any mismatch returns `409 changed_since_preview` and removes the stage, so a
  card shown as a new install never replaces a pack that appeared after the
  preview, an update card never replaces a newer install made in Settings after
  the preview, and the agent cannot swap the manifest after the check. The
  preview and the install share one destination rule, so a legacy `custom` pack
  is previewed as an update of `custom`. Settings installs pass no preview and
  behave as before. Updates use Settings' normal stage, validation, `_swap_onto`
  and replacement behavior; the card has no private stage, digest, copy, lock or
  rename path.
- **After apply.** The browser refreshes the custom-theme catalog. Installing does
  not change the selected theme.
- **Undo.** None; the card has no identity-checked delete step.

## HTTP Routes

Registered by `dashboard/routes/themes.py` (`register`), except `GET /api/theme/boot`, which `dashboard/routes/realtime.py` registers. The validation/parsing core lives in
`dashboard/theme_validate.py` (constants, CSS tokenizer, `_validate_*`,
`_theme_asset_descriptor`, path/slug helpers); the HTTP handlers below are reached
through `dashboard/handlers/themes.py`, a facade over its owners: `themes_gates.py`
(the owner write gate, who sees a recorded source, install admission),
`themes_recovery.py` (the per-slug lock and promotion recovery), `themes_install.py`
(`_do_install`), `themes_card.py` (the `theme.install` card's manifest-only preview and
its proposer) and `themes_refresh.py` (the refresh route and a Delete's removal):

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/api/themes/install` | Install from local dir or GitHub (overwrite on re-install) |
| `POST` | `/api/themes/install-zip` | Install from an uploaded `.zip` body (overwrite on re-install) |
| `POST` | `/api/themes/{slug}/refresh` | Re-install a pack from its recorded GitHub or local source (no body) |
| `DELETE` | `/api/themes/{slug}` | Remove an installed theme |
| `GET` | `/api/themes` | List official, custom and installed themes (the frontend adds built-ins) |
| `GET` | `/api/themes/{slug}` | Theme detail + resolved `level` |
| `GET` | `/api/theme/{slug}/assets/{path}` | Serve a pack asset (nosniff + content-type allowlist, validator + 304) |
| `GET` | `/api/theme/{slug}/overlay/{id}` | Serve overlay HTML (locked CSP, validator + 304) |
| `GET` | `/api/theme/{slug}/topbar/{mode}` | Serve topbar HTML for `dark`/`light` (locked CSP, validator + 304) |

(`GET /api/theme/boot` and the editor CRUD `POST/PUT /api/themes[/{slug}]`
predate this subsystem and remain the color-theme surface.)

### Asset, overlay and topbar responses revalidate, never expire

All three serving routes answer through one helper (`_theme_asset_response`),
which itself calls the dashboard-wide `kiro_crew.dashboard.conditional_get`
(the same compare the appearance-media, app-art and crew-avatar routes use).
A `200` carries `ETag: W/"<hex>"` — the 8-byte blake2b digest of the body bytes
just read — and `Cache-Control: private, max-age=0, must-revalidate`. A request
whose `If-None-Match` matches (RFC 9110 weak comparison via aiohttp's parsed
`request.if_none_match`, so a list, the strong form of the same value and `*`
all match) answers `304` with no body. The `304` repeats the `200`'s `ETag`,
`Cache-Control`, `X-Content-Type-Options: nosniff` and
`Content-Security-Policy` (`_THEME_ASSET_CSP` for assets, `_THEME_OVERLAY_CSP`
for overlay/topbar HTML), so a revalidation never relaxes what the full
response promised.

There is deliberately no long `max-age`: a re-install replaces the pack
directory in place under the same slug and the same asset URLs, so a
freshness lifetime would keep serving the old pack's bytes from the browser
cache. Hashing the body keeps the validator honest across that swap while
still turning the fonts, `overrides.css` and branding images fetched on every
dashboard load into header-only round trips.

## Security Model

- **Sandboxed rendering** — overlays and topbars render in
  `sandbox="allow-scripts"` iframes **without** `allow-same-origin`, so they get
  no cookies, storage, or same-origin fetch. This is the real runtime boundary;
  install-time denylists are defense-in-depth.
- **Overlay layers** — each overlay declaration may set `layer`. `above`
  (default) paints in the shell's decor slot, over the chat but under the top
  bar. `behind` paints in a second slot at z-index -1 inside the shell, over the
  shell background but under the nav, content and panels, so message bubbles
  and cards cover it. A `behind` overlay must be click-through: install rejects
  `layer: "behind"` with `pointerEvents: true`, and the client forces
  `pointer-events: none` on it. Routes without the shell (`/popout/`, `/embed/`)
  have no behind slot and skip `behind` overlays, since nothing there would
  cover them.
- **The composer stays uncovered** — the decor slot carries a `clip-path`
  with a hole for each box marked `data-guide-keep-clear` (the chat
  composer and the notice rows each composer host draws beside it), so an `above` overlay, a pack's or a registered theme's, is cut
  where it meets the composer at every width and looks tucked behind it
  (`website/src/lib/themeDecorKeepClear.ts`). The clip is on the slot, so an
  overlay cannot opt out of it. It is measured only while the slot holds a
  decoration, and only on a window resize, a marked box or one of its
  containers resizing (how a box that moves at the same size is seen), or a
  marked box coming or going; a reply streaming into the transcript does not
  re-measure.
- **Locked CSP** — overlay/topbar responses carry a fixed
  `Content-Security-Policy` including a `sandbox` directive; asset responses
  carry `X-Content-Type-Options: nosniff` and a content-type allowlist.
- **Descriptor-pinned containment** — pack install and serving resolve the
  opened file descriptor before trusting bytes: `/proc/self/fd` on Linux,
  `fcntl.F_GETPATH` on macOS, and `GetFinalPathNameByHandleW` on Windows. The
  resolved path must remain inside the pack root; an unavailable or failed
  resolution rejects the read rather than falling back to a pathname-only
  check. On macOS, a case-only spelling mismatch is accepted by the shared
  reader only after a no-follow walk proves identity with the held descriptor;
  containment compares kernel spellings of the file and pinned root, never a
  globally case-folded prefix. This lets legitimate APFS aliases reach the
  install destination guard, which still refuses a source inside its own
  destination before promotion and preserves source and sibling contents.
- **postMessage allowlist** — the parent (`ThemeExperienceLayer.tsx`) accepts
  only `theme:resize`, `theme:sound`, and `theme:visibility` messages from a
  pack iframe; all others are dropped. `theme:state` travels in the opposite
  direction, from the parent to each live theme iframe.
- **CSS containment** — install-time denylist (no `@import`, external `url()`,
  dangerous functions/bindings, forbidden selectors, `z-index` >
  `_THEME_OVERLAY_MAX_ZINDEX`; the layout rules live in
  `dashboard/theme_css_layout.py`) via a string-aware rule tokenizer that also
  reads a CSS Nesting rule's own declarations, plus
  a **runtime positive-selector scoper** (`scopeOverridesCss`, `website/src/hooks/themeCss.ts`) that keeps only
  allowlisted selector forms and drops every non-`@media` at-rule; a nested
  inner rule is checked as the selector the browser resolves it to.
  The scoper is the **load-bearing runtime boundary** for attacker-authored
  `overrides.css` injected into the main document; both hand-rolled parsers are
  slated for consolidation onto CSSOM rule-walking as a **pre-1.0 blocker**,
  tracked in kirodotdev/KiroCrew#316 (milestone-bound to the first L1-pack
  release). Until then, drift between the two parsers — and between the scoper
  and real browser CSS parsing (escapes, comments, exotic at-rules) — is pinned
  by the shared adversarial corpus `test/fixtures/theme_css_corpus.json`,
  asserted against **both** parsers (pytest + vitest); new evasion classes MUST
  land as corpus cases.
  Same-pack-relative `url()`s are rewritten to absolute asset-route URLs
  (`rewriteOverridesUrls`); fonts are declared via `theme.json` `fonts` (served
  as `font/ttf`) and injected by `injectThemeFonts`, since an `@font-face` in
  `overrides.css` would be scoped away.
- **HTML containment** — overlay/topbar HTML is rejected at install if it
  references external scripts, `fetch`/`XMLHttpRequest`, `document.cookie`, or
  `localStorage`/`sessionStorage`.
- **Persona** — `persona.md` capped at 2000 chars (`_THEME_PERSONA_MAX_CHARS`,
  the enforced control). `_validate_persona` additionally runs an **advisory
  keyword check** for boundary phrases (e.g. a "drop persona" / security-override
  clause): this is a hygiene nudge on the pack author, **not** a security
  control — it is a substring scan that carries no runtime authority and is
  trivially satisfiable. The enforced server-side controls are (1) the hard
  2000-char length bound and (2) **content-binding** (the injected text must
  hash-match the value the request supplies). The consent flow itself is a
  **client-side UX affordance**, not server-enforced authorization — see below.

  **Parts and the consent dialog.** An installed Level-2 pack has up to three
  parts, each on or off on its own: **Sounds** (audio and the mute button),
  **Overlays** (overlays and the topbar strip) and **Persona**. The palette,
  branding and `overrides.css` always apply while the pack is selected. A pack
  that ships sounds or a persona shows a dialog on first activation with one
  checkbox per part it ships, all checked, and the persona text verbatim under
  the Persona checkbox. **Save** applies the checked parts; **Keep colors only**
  (also Escape) turns every part off on this first answer. A pack that ships only overlays shows them
  without asking. The answer is one record per slug in the browser's
  localStorage, `mc-theme-experience-<slug>` = `{sounds, overlays, persona}`
  (`website/src/utils/themeConsent.ts`); while it exists the dialog does not
  return. A part the record does not list is off, so a part a re-install adds
  stays off until the user turns it on. The record is stored before the
  grant, so no grant is ever left without a record. When localStorage refuses
  the record (full or disabled), the answer is kept for that tab only with the
  persona off and no grant; when it refuses the grant, the persona is saved as
  off, since chat sends only a stored grant.

  A registered theme whose branding declares `overlays` (see *One theme, one
  picker row* below) has one part, **Overlays**, on the same record keyed by
  its slug, so light and dark share it, as does an installed pack of that slug,
  which is never in the picker beside it. Like an overlays-only pack it shows
  them without asking, and the Experience section lists Overlays alone for it;
  turned off, the shell unmounts those overlays (`App.tsx`). Its top-bar
  elements and its own CSS are not part of it. The overlays portal into the
  shell's decor slot, as a pack's do (the slot is click-through, so a part
  that must take clicks, such as a close button, sets `pointer-events: auto`
  on itself), and they also unmount while a remote
  Crew is shown: they follow this dashboard's theme, and the remote pane
  draws its own theme's overlays.

  **Consent gate (what it actually guarantees — and what it does not).** The
  persona grant is a separate key, `mc-theme-consent-<slug>`, holding
  `sha256(persona_text)` of the text the user saw and checked. It is written only
  while the Persona part is on and revoked whenever it is off; Sounds and
  Overlays never read or write it, so a pack without a persona never holds one.
  On every first-turn chat the frontend threads the stored grant as
  `theme_consent_sha`; `_maybe_inject_persona` (`chat_utils_slots.py`)
  injects the pack's persona **only when `theme_consent_sha` equals sha256 of
  the persona text it reads from disk at that moment** (constant-time compare).
  That read folds CRLF and a lone CR to LF, and `personaInfo` folds them the
  same way, so a `persona.md` saved with Windows line endings is granted and
  injected like an LF one.
  A missing hash, or a stale one after a reinstall rewrote `persona.md`, **fails
  closed**: the new, never-consented text is not injected. The layer revokes the
  stale grant before the user answers and asks again about the persona only;
  Sounds and Overlays keep their answer. This is **surprise-prevention**: *what is
  injected is exactly the persona text the user saw and checked*. It is **not**
  server-enforced consent: the
  server never records a grant, `GET /api/themes/{slug}` returns
  `personaInfo.sha256` (and the text) to any authenticated caller, so an
  authenticated API client can synthesize a valid `theme_consent_sha` without a
  human ever seeing the modal. Consent also lives in one browser's
  localStorage, so headless/multi-browser clients have no consent story. Anyone
  extending persona scope (longer bound, per-turn injection, richer tiers) MUST
  NOT build on a server-side-consent invariant — it does not exist. The legacy
  boolean `theme_consent` request field is still parsed for backward-compatible
  bodies/logging but **grants no injection on its own**.

  **"Keep colors only" and changing the answer later.** On a first answer, Keep
  colors only stores every part off and revokes any grant, so nothing reaches `theme_consent_sha`,
  and no sounds, overlays, topbar or mute button run. No change to the pack clears
  it. The parts of the active pack are changed in Settings > Display > Appearance >
  Custom & Installed Themes (`ThemeExperienceSettings.tsx`), which lists only the parts the pack
  ships. Sounds and Overlays apply when toggled. Turning Persona on stores the
  persona as wanted without a grant, which opens the consent dialog asking about
  the persona only, with its text; the grant is written when Save is pressed
  there. That dialog's decline button reads **Keep persona off**; it (or Escape)
  turns only the persona off and leaves Sounds and Overlays as they were.
  Turning Persona off revokes the grant at once. When Save in the dialog cannot
  store the choice, the dialog closes and the choice applies for that tab. When
  it cannot store the persona grant, the dialog stays open on the persona alone
  and shows an error without the agent hand-off, since the persona pick is not
  saved yet. When
  a toggle in the Experience section cannot be stored, the choice still applies
  for that tab and an error with the agent hand-off shows under the section
  until the next toggle is stored. The layer and the section re-read on the
  `mc-theme-experience-changed` event and the `storage` event. Picking a theme in
  the picker or restoring it at boot changes no record, so a pack with a record
  never asks again and one without a record asks. A grant from an older build
  that matches the pack migrates once to an all-on record.

  **All personas come from installed packs** and are content-bound
  consent-gated by the mechanism above — there is **no built-in / unconditional
  persona path**. A theme injects a persona only via a validated `persona.md`
  in an installed pack (`custom-<slug>`), and only when the caller's
  `theme_consent_sha` matches the on-disk text. There is no trusted first-party
  registry that injects without consent.

  **Scope of a persona.** A persona is **tone/voice only**. It cannot change the
  agent's available tools, its refusals, or any guardrail — it is appended as
  ordinary text appended to the **first user message** of a session (not the
  system prompt) with no runtime authority over policy.

  **Governance.** Persona injection is gated by the
  `capabilities.theme_persona` governance capability (`SCOPE_CATALOG`,
  `capability_default=True`): standalone it defaults to allow, but an
  enterprise POLICY can force-disable installed-pack persona injection
  wholesale (consulted at the injection site in `_turn_build_prompt`,
  `chat_turn/prompt_assembly.py`; a denying policy skips injection silently). See `governance.md`.

## Frontend Integration Points

| Surface | File | Role |
|---|---|---|
| Loader | `website/src/hooks/useTheme.tsx` | Applies CSS vars; `applyThemeOverrides` → `scopeOverridesCss` + `rewriteOverridesUrls` (`themeCss.ts`); `injectThemeFonts`; pre-apply self-repair; `themeSwitching` state |
| Render cache | `website/src/hooks/themeRenderCache.ts` | Persists the active pack's detail under `localStorage["mc-theme-data"]` and reads it back synchronously at `ThemeProvider` mount so the first paint is themed |
| Experience layer | `website/src/components/ThemeExperienceLayer.tsx` | Mounts sandboxed overlay/topbar iframes + audio; enforces the postMessage allowlist |
| Settings UI | `website/src/pages/settings/DisplayPanel.tsx` | Mode switch (Auto / Light / Dark / Scheduled, with Scheduled's two times) + single Theme dropdown + install-from-GitHub/local folder/uploaded `.zip` + remove + "Applying…" status indicator; the Experience section listing the active Level-2 pack's parts (Sounds, Overlays, Persona), or a registered theme's Overlays alone, as toggles (`ThemeExperienceSettings.tsx`); the catalog-failure and unstyled-theme notices with Retry (see *Catalog failure* below) |
| Utility bridge | `website/src/tailwind-theme.css` | Tailwind v4 `@theme` mapping each utility (`bg-accent`, `text-muted/40`, `rounded-md`, `shadow-sm`, `font-mono`) onto the runtime CSS variable of the same stem, plus the `dark:` variant keyed on `[data-theme="dark"]`. A pack changes what a utility renders by writing the variable; it never touches this file. |
| Adopted-app class safelist | `website/src/tailwind-adopted-app-classes.css` | Generated by `website/scripts/gen-adopted-app-classes.mjs` from every `adoption-pins.json` row (the pinned tree's `ui/src/` and the wheel copy under `website/src/apps/<name>/`): one `@source inline` candidate per Tailwind utility an adopted former built-in's bundle uses, imported by `index.css`'s Tailwind header so the sheet keeps those utilities after the wheel copy is deleted. Append-only, regenerated when the pin table changes, and pinned by `adoptedAppClassSafelist.test.ts`. Contract: theming-contract.md, *Adopted apps' utilities*. |

### Mode preference

`useTheme` holds one mode preference, workspace-backed as `dashboard.theme_mode`
(config.md, *Dashboard theme persistence*): `system` (Auto) follows
`prefers-color-scheme`, `light` and `dark` are fixed, and `schedule` (Scheduled)
is light from `theme_schedule_light` until `theme_schedule_dark` on the device's
own clock and time zone, wrapping past midnight, 07:00 and 19:00 when unset.
Scheduled has two methods: Fixed times (the default, the two times above) and
Sunrise and sunset, light from local sunrise until local sunset at a typed
latitude and longitude (decimal degrees, north and east positive), computed on
the device with no geolocation call or online lookup; a polar day is light, a
polar night dark. The method and the location are kept in this browser's
`mc-theme-schedule` copy only, never in the workspace, so another browser, the
desktop app or another dashboard address uses the two times until a location is
typed there, and so does this one while the location is missing or out of range.
Changing them never writes the workspace; the boot adopt merges the served times
into this copy, so it never clears them. Each tab adopts another tab's write of
the copy (its `storage` event) before its own next write, and does not rewrite
an unchanged copy, so an older tab never drops a method or location saved since
and two tabs never echo each other. While the sun decides at a valid location,
Settings labels the two times as the fallback where no location is set.
A manual pick replaces the schedule and keeps its times. First run's look step
offers Auto, Light and Dark only, because Scheduled needs the two times. A
schedule save the workspace refuses shows an inline notice under the two times;
this device keeps the new times, and leaving a time field saves them again.

- **One resolver.** `website/src/utils/themeSchedule.ts` has no imports, so the
  crew companion and Mochi windows, which paint from `localStorage["mc-theme"]`,
  resolve `schedule` the same way from the `mc-theme-schedule` copy, which
  carries the method and location as well as the two times.
- **The desktop agent's panel follows the main window's pick.** An ordinary tab
  reads the pick once, at mount, and keeps the workspace as its source of truth.
  The desktop agent's panel window is a second document the desktop app keeps for
  as long as it runs, so, like the look-preview frame, it follows each pick as it
  is made (`hooks/themeFollowsStorage.ts`): the picking window writes `mc-theme`
  and `mc-color-theme`, and their `storage` event repaints the panel. The panel
  reads the new values and saves nothing to the workspace.
- **A minute tick, not a timer to the next switch.** While Scheduled is active
  the dashboard (`useThemeSchedule.ts`) re-reads the clock every minute, so the
  switch lands within a minute of each time and of the device waking from sleep.
- **The desktop shell.** `nativeTheme.themeSource` has no scheduled value, so
  under Scheduled the shell is sent the resolved `light` or `dark`. That re-pin
  fires `prefers-color-scheme` change events, which is how a switch reaches the
  companion and Mochi windows; they hold no clock of their own. The shell takes
  that push only while no other dashboard window has focus: `themeSource` is
  process-wide and the focused window re-syncs it when it gains focus, so a
  background window's switch cannot re-pin the focused one.
- **Toggle Theme** from Scheduled picks the appearance not on screen, a manual
  pick like any other, rather than stepping to Auto, which often looks the same.

### Boot sequence: themed first paint

Fetching `/api/themes`, then each pack's detail, then `overrides.css`, then the
fonts, each round trip behind the last, would paint an installed theme seconds
late. The boot path therefore has two parts.

1. **Render cache (zero requests).** `localStorage["mc-theme-data"]` holds ONE
   entry: the active pack's `CustomThemeData` JSON (the `GET /api/themes/{slug}`
   detail), written when that pack is applied. `ThemeProvider` reads it
   synchronously at mount and seeds variables, fonts and branding before the
   first paint. The cache holds only the Level-1 projection (colors, fonts,
   branding, overrides flag, loader art and code scheme); Level-2 experience content
   (overlays, topbar, audio and persona) is applied only from the current server
   detail because consent is bound to its content hash. The server stays the
   source of truth: `customThemesLoaded` is never set from the cache, so
   self-repair and the picker still wait for the real catalog. The entry is
   removed when the selection moves to a built-in theme, when the pack is
   deleted, or when the catalog no longer lists the slug (the pack was removed
   elsewhere). It is never written when the serialized detail exceeds roughly
   200 KB (`MAX_ENTRY_CHARS`), so the cache cannot grow past one small pack.
2. **Parallel active fetch.** `fetchCatalog`, run by the `["custom-themes-catalog"]`
   React Query (`staleTime: Infinity`), requests the active pack's detail
   alongside `/api/themes` instead of after it, applies it on arrival
   (refreshing the cache entry), and skips that slug in the catalog pass.
   `loadCustomThemes` is the one-shot refresh for post-mutation callers (the theme
   editor and the Display panel): it cancels the in-flight catalog fetch,
   refetches, is serialized so back-to-back mutations cannot race, and resolves
   `true` or `false` without ever rejecting.

The asset routes' validators (above) cover the third leg: once the detail is
applied, the fonts and `overrides.css` it references revalidate as `304`s
rather than re-downloading.

### Catalog failure

- **Auth denial.** A `/api/themes` 403 with a lapsed access cookie waits for the
  silent refresh `checkSessionExpired` starts and replays exactly once; an auth
  denial is never retried by the query, and the re-auth banner owns that recovery.
- **Anything else.** While no catalog has loaded, the query retries indefinitely
  (the gateway may still be booting, or a tunnel answered 502/503); once one has
  loaded, a failed refetch follows the app-wide retry policy. Delays use the
  shared curve, 1 s doubling to a 30 s cap.
- **Notices.** `customThemesLoadError` reports a catalog that will not load (a
  gateway auth denial excluded; a proxy challenge included), and
  `installedThemeLoadFailed` reports a selected pack that is listed but whose
  detail failed. The Display panel renders both, with a Retry for the catalog. A
  pack the gateway refused answers 500 `invalid_installed_theme` with a `reason`, the
  finding a reinstall would show, and the panel shows it under the notice
  (`installedThemeLoadReason`). Paths on disk are taken out of `reason`; the
  gateway log has the whole text.
- **Listed but unstyled.** While `installedThemeLoadFailed` holds, the default
  built-in theme's attribute is painted and the user's selection is kept, so the
  picker still shows it and the notice explains the state.
- **Self-repair keys on the listing.** A pack the catalog lists is not reset to
  the default because its detail failed; only a slug the catalog no longer lists is.

### One theme, one picker row (registered vs installed)

`allThemes` is `[...builtinThemes(), ...REGISTERED_THEMES, ...customThemes]`. A
downstream edition contributes a built-in theme through the `registerTheme()` seam
(see [`extension-seams`](../../../website/docs/extension-seams.md)), and that
registrar de-duplicates against `THEMES` and `REGISTERED_THEMES` — but **not**
against installed packs, which arrive asynchronously from `GET /api/themes` long
after registration. Their `value`s differ too (`lcars` vs `custom-lcars`), so an
edition that ships a theme BOTH ways gets two picker rows for one theme with
nothing flagging it.

The pack row is the broken one, which is why registration wins: a registered
theme's CSS is keyed to `[data-theme="<slug>-dark"]` and lives in the edition's
compiled stylesheet, while a pack renders under
`[data-theme="custom-<slug>-dark"]` — a selector that stylesheet does not define.
The pack copy therefore shows only the flat variables in its `variables.json` and
loses every structural rule (nav shapes, `body::before` overlays, message
bubbles), which `variables.json` cannot express at all. `allThemes` drops an
installed pack whose slug matches a registered theme; matching is on the whole
slug, so `kr-extended` is not evicted by a registered `kr`. Pinned by
`website/src/test/themeRegisteredPackDedupe.test.tsx`.

Contribute a theme ONE way. A pack is the right vehicle when it needs a persona
(`_maybe_inject_persona` gates on the `custom-` prefix, so a registered theme
cannot carry one); registration is the right vehicle when the theme needs
structural CSS beyond the variable set.

## Official Packs

Two packs ship in the code package, under `src/kiro_crew/official_themes/<slug>/`:
**Kiro Christmas** (`kiro-christmas`) and **Kiro New Year** (`kiro-new-year`).
`_OFFICIAL_THEME_SLUGS` names them, and a request can reach no other directory
there. They use the same read routes, checks and CSP as an installed pack.

- `GET /api/themes` lists them first, with `official: true`. The picker offers them,
  and the list with **Edit** and **Delete** leaves them out.
- They are read-only: `DELETE` answers `400` `theme_official_read_only`, and the
  editor cannot create a theme under their slug (`409`).
- They have no source record: their rows carry `refreshable: false` and
  `install_source: null`, and `POST /api/themes/{slug}/refresh` answers `404`
  `theme_not_found`, since refresh acts only on `themes/<slug>/`. A pack the person
  installs under an official slug is theirs: it records its source and refreshes.
- A pack or theme the person already has under the same slug wins, and the official
  one is not listed. Deleting theirs brings the official one back.
- Their files may be hard links, because an installer such as uv makes them. The
  asset read accepts one, for these packs only, when its bytes match the digest in the
  installed package's RECORD (`skills_discovery._recorded_bytes_match`).
- An official pack carries no persona and no sound.

## Sample / Test Packs

Sample and test packs never ship in the code package (wheel/sdist/frozen). They live **outside the repo**; the full-L2 install/validate/persona
regression is exercised entirely from fixtures built in a temp directory (see
`test/test_theme_install.py::TestFullL2Fixture`), so nothing shippable carries
a persona or third-party-derived branding.

This covers **art assets too**, not just personas and manifests. When retiring
a theme, delete its art in the same change: `MANIFEST.in`'s
`recursive-include src/kiro_crew/static *` ships every file under
`src/kiro_crew/static/` in the sdist, wheel and DMG, so an orphan there is a
shipped orphan, not dead weight in a dev tree.
