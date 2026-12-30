# Frontend extension seams

Additive registries let a **downstream edition** (a separate build that composes
this SPA, for example an internal fork) contribute UI without copy-and-shadowing
core files. The core registers nothing new into them, so every seam is inert in
the stock build.

The backend has the sibling mechanism, Composed Platform Providers: see
[`docs/system-specs/modules/platform-context.md`](../../docs/system-specs/modules/platform-context.md).
The two are independent. Nothing here reads `CONTRACT_VERSION`.

## The twenty-three registry seams

Each entry is one registrar the edition may call, paired with the reader the core
already calls. `src/extensions.ts` names exactly these twenty-three in its header.
`src/test/extensionSeams.test.tsx` exercises each one except the source-provider
seam (`src/test/sourceProviderSeam.test.ts`), the Feature Preview row seam
(`src/pages/settings/FeaturePreviewsEditionRows.test.tsx`), the document-tab
seam (`src/pages/chat/DocumentPanelTabs.test.tsx`), the side-panel tab seam
(`src/test/editionPanelTab.test.tsx`) and the connect-page seam
(`src/pages/ConnectPage.test.tsx`), which have their own suites.

File/tree/folder menu rows are **not** a composition-root seam: an installed app
declares them in its manifest under `contributes.fileMenuItems[]` and core
POSTs the file context to the app's endpoint — see the App Kit publishing guide.
Rows in the Sessions **New** menu work the same way: an app declares them under
`contributes.sessionCreateItems[]` (`src/apps/sessionCreateContributions.tsx`),
core POSTs `{ item_id }` to the app's endpoint and creates the session on the
`project_dir` it answers.

| Seam | Module | Registrar to reader |
|------|--------|---------------------|
| Builtin page routes | `apps/builtinRegistry.ts` | `registerBuiltinComponents()` to `getBuiltinApp(route)` (returns `{ component, appId, opensPathParam? }`) |
| "Open in <app>" for a file | `apps/pathOpener.ts` | an entry's `opensPathParam` to `pathOpenerTarget(apps)` |
| Nav icons | `apps/builtinIcons.tsx` | `registerBuiltinIcons()` to `getBuiltinIcon()` |
| Theme branding | `themeBranding.tsx` | `registerThemeBranding()` to `getThemeBranding()` |
| Theme picker options | `hooks/useTheme.tsx` | `registerTheme()` to `getRegisteredThemes()` |
| Top-bar widgets | `apps/topBarWidgets.tsx` | `registerTopBarWidgets()` to `getTopBarWidgets()` |
| Readout-capsule segments | `apps/capsuleSegments.tsx` | `registerCapsuleSegment()` to `getCapsuleSegments()` |
| Overview status cards | `pages/overviewStatCards.tsx` | `registerOverviewStatCards()` to `getOverviewStatCards()` |
| Feature Preview rows | `pages/settings/featurePreviewRows.ts` | `registerFeaturePreviewRows()` to `getFeaturePreviewRows()` (duplicate id refused through `reportSeamCollision`) |
| Overview lower panel (single owner), shown on Settings > About | `pages/overviewPanel.tsx` | `registerOverviewPanel()` to `getOverviewPanel()` |
| App Store registry fetch notice footer (single owner) | `components/appstore/registryFetchNoticeFooter.ts` | `registerRegistryFetchNoticeFooter()` to `getRegistryFetchNoticeFooter()`, rendered inside the Discover page's registry fetch notice |
| Remote Control card notice for an edition with its own tunnel (single owner) | `components/remoteControlNotice.ts` | `registerRemoteControlNotice()` to `getRemoteControlNotice()`, rendered by `pages/settings/RemoteControlCard.tsx` when the route says `edition_tunnel` |
| Overview built-in suppression (subtractive) | `pages/overviewBuiltins.ts` | `suppressOverviewBuiltin()` to `isOverviewBuiltinSuppressed()` |
| Panel-navigation chords | `hooks/useKeyboardShortcuts.ts` | `registerPanelShortcut()`, read by the shortcut handler and `DEFAULT_SHORTCUTS` |
| Non-app route prefixes | `components/MigrationCheck.tsx` | `registerNonAppPrefix()`, read by `MigrationCheck` |
| Source providers (Changes panel + sidebar chips) | `utils/pullRequestLinks.ts` | `registerSourceProvider()` to `sourceProviderDescriptor()` |
| Phone-connection method renderers | `components/mobileConnectRenderers.tsx` | `registerMobileConnectRenderer()` to `getMobileConnectRenderers()` / `canRenderMobileConnectKind()` |
| Connect pages for a `kirocrew://connect/<provider>?n=<nonce>` link (kebab-case provider of at most 64 characters; refuses any other kind and a duplicate; an unregistered provider shows a notice) | `components/connectRenderers.tsx` | `registerConnectRenderer()` to `getConnectRenderer(provider)`, rendered by `pages/ConnectPage.tsx` at `/connect/:provider` |
| Remote-instance provisioner forms | `components/remoteProvisionerRenderers.tsx` | `registerRemoteProvisionerRenderer()` to `getRemoteProvisionerRenderer()` / `canRenderRemoteProvisionerKind()` |
| Remote-crew row actions (keyed by the row's `provisioner_id`; refuses `aws_ec2`, a chained row, an empty contribution and a duplicate) | `components/remoteCrewRowActions.tsx` | `registerCrewRowActions()` to `getCrewRowActions(inst)` |
| Artifact actions on library entries and the viewer (menu items and a detail line; refuses an empty or padded id, no component and a duplicate) | `components/library/artifactActions.tsx` | `registerArtifactActions()` to `ArtifactActionsMenu` / `ArtifactActionMenuItems` / `ArtifactActionDetails` |
| Bare-token autolink rules | `utils/autolinkRules.ts` | `registerAutolinkRules()` to `getAutolinkRules()` |
| Tabs beside an opened file or artifact (side panel) | `pages/chat/documentPanelTabRegistry.ts` | `registerDocumentPanelTabs()` to `getDocumentPanelTabs()`, rendered by `DocumentPanelTabs` |
| Side-panel tabs with an edition component (optionally pinned in every chat; refuses an empty id and a duplicate) | `hooks/panelTabRegistry.ts` | `registerPanelTabs()` to `usePanelTabDescriptors()`, rendered by `AppPanelTabBody` |

Plus two **exported-setter** seams for a value the core consumes itself (the
product name and the feedback tracker), one **exported-transport** seam for
edition-owned API methods and one **data-module** seam for syntax-highlighting
languages. None is a registry; see "Product name", "Feedback tracker", "API
methods" and "Highlighting languages" below.

Other `register*()` functions in `src/` (built-in surfaces, command-palette
providers, tool pills, terminal sockets) are core-internal wiring, not edition
seams. Only the twenty-three above are called from the composition root.

Twenty-two of the twenty-three are **additive** — the edition contributes a surface. The
remaining one is **subtractive**: `suppressOverviewBuiltin()` removes a built-in
Overview surface for a distribution whose environment makes it permanently
inapplicable, which no additive seam can express. It is named `suppress*` rather
than `register*` precisely so a call site cannot be misread as a contribution.

## Composition root

`src/extensions.ts` is **core-owned** and imported first in `main.tsx`, before the
store, the providers, and `App`, so all registration runs before render. Its whole
body is one side-effect import of the `virtual:kirocrew-edition` module plus
`export {}`. `extensionSeams.test.tsx` strips comments and asserts exactly that
body, so a core registration added here fails a test rather than quietly ending
the stock build's no-op property. Core registrations belong in the seed maps
(`BUILTIN_COMPONENT_REGISTRY`, `BUILTIN_ICON_REGISTRY`, `THEMES`, and so on).

`editionExtensionPlugin` in `vite.config.ts` resolves the virtual module to:

- an **inert empty module** in the stock OSS build (`KIROCREW_EDITION_DIR` unset),
  so the stock build registers nothing and is byte-identical to having no seam;
- the **edition's own** `$KIROCREW_EDITION_DIR/extensions.tsx` (or `.ts`) when that
  env var points at an edition repo, so the edition injects its `register*()`
  calls and component imports by build config, compiled through the same
  Vite/Rolldown pass, without shadowing or overlaying any core file. That
  copy-and-shadow erosion is what the seams exist to eliminate.

Resolution is eager, so a misconfigured `KIROCREW_EDITION_DIR` (set but with no
`extensions.tsx`/`.ts` inside) **fails the build loudly** instead of silently
degrading to the stock SPA, which would ship an edition build with none of its
edition behavior.

## Edition-build safety: fail-closed opt-in

Edition composition needs **two** env vars, not one. `KIROCREW_EDITION_DIR` alone
throws: the plugin also requires `KIROCREW_ALLOW_EDITION=1`.

Why the opt-in exists in this direction: an edition build compiles that edition's
proprietary sources into `website/dist`, and that `dist` is staged into the public
OSS wheel. A published release cannot be unpublished, so contamination is a
one-way door. With the opt-in as the gate, every pipeline (release, publish, and
the runtime rebuild below) is protected **by default**: a
stray or inherited `KIROCREW_EDITION_DIR` fails the build instead of silently
compiling edition sources into a public artifact. Only the edition's own build
script sets the opt-in. Forgetting it fails safe before any artifact is emitted;
the build never falls back to stock. There is no guard variable a release job must
remember to set. Never set
`KIROCREW_ALLOW_EDITION=1` in a release or publish job.

An edition-mode build also prints a loud self-identifying warning naming the
resolved composition root, so the mode is unmissable in local and CI logs.

## The RUNTIME rebuild threads the seam too

`POST /api/update`, `kirocrew update`, and the gateway's auto-apply all shell
`npm run build` and stage the result over the served `static/dist`. Vite reads the
composition root from the environment, so what those rebuilds pass decides **which
edition gets built** — and both ways of getting it wrong are silent:

dropping the vars compiles the **stock** SPA over an edition dashboard — the build
succeeds, so nothing raises; the dashboard just becomes upstream's.

`frontend._edition_build_env()` forwards the pair, and **reads the opt-in rather
than synthesizing it**: forcing `KIROCREW_ALLOW_EDITION=1` would defeat the
fail-closed gate above precisely when it should fire, quietly turning an
edition dir left in a gateway's environment into edition-composed *packaged* data.
So an edition dir without the operator's own opt-in returns `None` and the
plugin's explicit error stands. With no edition dir it also returns `None`, so the
stock path inherits the environment unchanged.

A packaged install (wheel or bundle) ships the built `dist` but **not** the
edition's TypeScript sources, where a rebuild could only produce a stock bundle.
`frontend.edition_sources_missing()` detects that and the rebuild is **skipped**,
keeping the shipped dashboard. Covered by `test/test_frontend_edition_build.py`.

## Pre-boot shell branding: `branding.json` and the `public/` overlay

Everything the registry seams brand is rendered by React — which means none of it
exists before React mounts. Four surfaces are shown earlier: the `<title>` during
boot (and whenever a PWA-install dialog or bookmark samples it), the
`<meta name="theme-color">`, the boot-failure panel's "worth reporting at" issue
tracker links (shown when the bundle never arrived; the panel's heading also names
the product from that `<title>` when it reveals), and the PWA identity
(`manifest.json` plus `icon-192.png` / `icon-512.png`). `registerThemeBranding()`
cannot reach any of them. The edition plugin patches them instead — the HTML
fields on every build and dev transform, the `public/` overlay at build emit —
from two optional inputs in the edition dir:

- **`branding.json`** — `{"title": "Acme Crew", "themeColor": "#0055aa",
  "issuesUrl": "https://tracker.example.com/issues"}`. Every key optional;
  values are HTML-escaped into the root `index.html` only (app panel pages are
  untouched). `issuesUrl` must be an absolute `http(s)` URL and replaces both the
  target and the visible text of every boot-failure tracker link. An unknown
  key, a non-string value, or malformed JSON **fails the build** — a typoed key
  silently shipping the stock title is the exact silent-degrade class this seam
  bans. So does a missing target tag: if the core shell drops `<title>`, the
  theme-color meta or the boot-failure tracker link, the edition build breaks
  loudly rather than quietly reverting to stock.
- **`public/`** — files here overlay the stock copies in the built `dist`,
  edition-wins, emitted through the bundler (`generateBundle`/`emitFile`, which
  takes precedence over the `publicDir` copy). Only an allowlist is accepted —
  `manifest.json`, `icon-192.png`, `icon-512.png` — and any other file or
  subdirectory in the edition's `public/` fails the build (OS junk dotfiles like
  `.DS_Store` are skipped). The allowlist is the structural guarantee
  that an edition cannot overwrite `index.html`, `sw.js`, or `vendor/*`; widen it
  consciously (`SHELL_OVERLAY_ALLOWLIST` in `scripts/lib/editionShell.mjs`).

Two known edges: the overlay is **build-only** (`generateBundle` never runs in
the dev server, which keeps serving the stock `public/` files — the branded
manifest/icons appear in `dist`), and `branding.json` is read eagerly at config
load, so the dev server needs a restart after editing it.

Both inputs are inert when absent, and the stock build (no `KIROCREW_EDITION_DIR`)
is byte-identical to a build without this seam.

**Replacing `icon-512.png` obliges you to replace the served logo too.** The
gateway serves `/logo.png` (sidebar logo, favicon fallback, chat avatar) from its
own static tree, and core CI pins that file byte-identical to
`website/public/icon-512.png` so the installed-app icon and the favicon can never
drift apart. An edition that overlays the PWA icons but leaves the gateway logo
stock reintroduces exactly that drift — brand one, brand both.

## Edition peer-dependency rule

An edition dir resolves bare imports from its OWN `node_modules`, so any
**context-carrying singleton** the core's provider tree owns must be de-duplicated
or the edition's hooks bind to a second instance. The symptoms are
`Invalid hook call` (React), `No QueryClient set`, a null router context, or
silently empty data, and they appear only at runtime, only in the edition build.

`resolve.dedupe` in `vite.config.ts` reads `CONTEXT_SINGLETON_DEDUPE` from `website/vite.shared.ts`, which covers seven packages: `react`, `react-dom`,
`react-redux`, `react-router`, `react-router-dom`, `@tanstack/react-query`,
`framer-motion`. **When the core adds a new global-context provider, add its
package to `CONTEXT_SINGLETON_DEDUPE`**, and the edition should declare these as peer deps. The
dedupe is harmless in the stock single-`node_modules` build.

## Authoring an edition: the build pitfalls

The seams above make an edition build possible; this section is what makes a
first one work. Each pitfall below is silent or misleading at the moment it is
introduced, and every one was hit in practice by a real downstream edition.

### Theme CSS: never rely on load order, take specificity

An edition that registers a theme (`registerTheme()`) ships that theme's CSS
block in its own file, imported from its composition root. In the current
build that CSS lands in the entry chunk's stylesheet, which `index.html` links
**before** the chunk carrying the core's `index.css` — but chunk order is an
artifact of the build, not a contract. What is contractual is the cascade: the
core's default palette block sets the theme variables on
`:root, [data-theme="dark"], …`, and `:root` is specificity (0,1,0). An edition
block headed `[data-theme="acme"]` is also (0,1,0), so whichever stylesheet
loads later wins — today that is the core, and every variable its default block
also sets silently overrides the edition's. Nothing errors: the picker shows
the theme, the palette stays stock.

The built-in themes never hit this because their blocks live in
`src/styles/theme-palettes.css`, which `index.css` imports after the default
block in `src/styles/design-tokens.css` — same sheet, later, wins.

Prescription: prefix the edition's theme selectors with `html`, which wins on
specificity regardless of load order:

```css
/* loses: (0,1,0), and the core's :root default block loads later */
[data-theme='acme'] { --accent: #0055aa; }

/* wins: (0,1,1) beats (0,1,0) in either load order */
html[data-theme='acme'] { --accent: #0055aa; }
```

### Bare imports: the edition dir needs its own `node_modules`

The composition root lives outside the SPA root, and Node-style resolution
walks **up from the importing file** — it never reaches
`website/node_modules` from a sibling repo. The first bare specifier in the
edition (`import { Sparkles } from 'lucide-react'`) fails the build:

```
[vite]: Rolldown failed to resolve import "lucide-react" from
"<edition dir>/extensions.tsx".
```

Give the edition dir its own `node_modules`: either a real install that
declares the shared packages as peer dependencies, or a build-script symlink to
`website/node_modules`. Either way, read the "Edition peer-dependency rule"
above — once two `node_modules` trees exist, every context-carrying singleton
must stay deduplicated or hooks bind to a second React.

### Typecheck the edition, or ship ReferenceErrors

The core's `tsc -p tsconfig.app.json` covers `website/src` only (`tsconfig.app.json` has
`"include": ["src"]`), so the edition's sources are outside every typecheck the
core runs. The bundler does not fill the gap: TypeScript is erased, and a free
identifier — a typo such as `registerTheme` with one `e` too many — compiles into the bundle as an
assumed **global**. The build succeeds, the type check stays green, and the app
throws `ReferenceError` at module load. Because the composition root runs
before `App` mounts, that is a blank page, not a broken widget.

Give the edition a `tsconfig.json` that extends the core's and run it in the
edition's own build or CI (`npx tsc -p <edition>/tsconfig.json`) — the core
will never run it for you:

```jsonc
{
  "extends": "../KiroCrew/website/tsconfig.app.json",
  "compilerOptions": {
    "noEmit": true,
    // Without vite/client, every `import.meta.env` the edition touches
    // (directly or via a core module it imports) is a TS2339 false positive.
    "types": ["vite/client"],
    // The core's tsconfig sets an incremental cache, and an inherited
    // `tsBuildInfoFile` resolves against the file that DECLARED it -- so
    // without this override the edition writes its cache into
    // `../KiroCrew/website/tsconfig.app.tsbuildinfo`, the core's own file,
    // and the two programs invalidate each other on every run.
    "tsBuildInfoFile": "./tsconfig.tsbuildinfo"
  },
  "include": ["."]
}
```

`extends` keeps the `@/*` path mapping working (TypeScript resolves inherited
`paths` relative to the config that declares them), so the edition's
`import { registerTheme } from '@/hooks/useTheme'` typechecks against the real
core sources. With this in place the typo above is caught at build time:

```text
TS2552: Cannot find name 'registerThemee'. Did you mean 'registerTheme'?
```

### A default theme needs configuration, not a seam

To make the edition's theme the default, do not look for a frontend seam —
seed `dashboard.theme_color` (and `theme_mode`) in the deployment's
`config.json`. The dashboard applies the server value from
`GET /api/theme/boot` over any stored client choice and writes it back, so a
fresh install lands on the edition's theme and the user keeps free choice from
then on. A browser that has never opened the dashboard asks for that response
from `index.html`'s head while the entry module loads, and seeds the theme keys
it finds absent, so the first render already uses the edition's theme when the
answer lands before that render starts. One caveat: when it lands later, the
very first paint uses the compiled-in default (`DEFAULT_COLOR_THEME`) until the
app applies the answer; a returning visitor is unaffected because the applied
value persists in `localStorage`.

## Collision policy

`apps/seamCollision.ts` is the one policy every **additive** registrar routes
rejections through. A registration whose key collides with a core entry (or an
already-registered one) is resolved core-wins, and `reportSeamCollision`:

- **fails loud in dev and test** (it throws under `import.meta.env.DEV`, which is
  true under Vite dev and vitest), so a colliding upstream sync is caught at
  build/test time rather than by an end user;
- **degrades safe in production** (warn and ignore), so a shipped app never
  white-screens over a duplicate.

Degrading safe is not the same as degrading **silently**, and closing that gap is
not this module's job. An edition compiles its own bundle, so the dev/test throw
never runs over its registrations: the first anyone hears of a refused one is a
`console.warn` in a shipped app, which is how one edition shipped ten builtin
pages that all clicked straight through to chat with no signal a user could see.
The refusal is still not thrown at registration — that runs before `App` mounts,
so a throw takes the whole dashboard down over one bad entry, which is worse than
the entry being missing.

**Remembering a refusal belongs to the seam that has somewhere to show it.**
Today that is the builtin-page seam alone, because a refused route is a URL the
user can still navigate to and find nothing at, so `builtinRegistry.ts` keeps its
own `Map` of reasons and `builtinRefusalReason(route)` as the reader; nothing
about it is in `seamCollision.ts`, which stays the shared fail-loud/degrade-safe
policy and nothing more. Every other rejection leaves the core's own surface
rendered rather than a blank the user can address — a rejected theme is absent
from the picker, a rejected autolink rule leaves a token unlinked, a rejected
renderer's row is filtered out before it can open an empty dialog — so a store
there would be a generalisation with one consumer. A **duplicate** is not
recorded either, at any seam: the key still resolves to the winning registration,
so there is no empty space to explain and a record would only describe a
registration that lost a race. A seam that later grows a user-reachable hole can
keep its own record next to the miss path that reads it, which is where this one
lives.

The subtractive seam is deliberately **exempt**. `suppressOverviewBuiltin()` is a
set, and a repeat is not a conflict: two owners cannot share one render slot, but
two parties that both want a surface gone agree. So re-entrant registration (HMR,
a module imported twice) is silently idempotent rather than a
`reportSeamCollision` — which is why it is the one seam whose second call is not
an error.

## Per-seam validation

**Builtin routes.** `registerBuiltinComponents()` accepts only a single, plain
top-level path segment, `/^\/[A-Za-z0-9][A-Za-z0-9._~-]*$/`. `BuiltinAppRoute`
resolves the catch-all `/:builtinApp` from one path parameter and matches only
`location.pathname`, never the query or hash. So a multi-segment (`/reports/daily`),
query (`/reports?daily`), hash (`/reports#x`), dot-segment (`/../reports`),
whitespace, or `.`/`..` route could
never resolve as written. The mandatory alphanumeric first character is what
excludes `.` and `..`. A non-conforming route routes through
`reportSeamCollision`, as does an entry whose `appId` is missing or outside
`[a-z0-9-]`.

Both refusals are **recorded**, under the leading segment the router would have
asked for rather than the string the entry was registered with — `/reports` for all
four spellings above. That difference is the whole point: nothing can ask for
`/reports/daily`, so a reason filed under it would be unreadable and the route
would still vanish into chat. The record is written BEFORE `reportSeamCollision`,
whose dev/test branch throws, so a dev/test run leaves the same record a
production run leaves; and the first refusal for a key wins, since a second report
describes a retry rather than the reason the key is empty. A route with no leading
`/` is the one case that gets no synthesised key: no URL produces that spelling, so
there is no empty page to explain, and inventing one would let a refusal for
`reports` answer for the different key `/reports`.

`BuiltinAppRoute` splits its miss path on that record. A path nobody registered is
a typo or a stale link and still redirects to chat; a path whose registration was
REFUSED renders instead, through the route's own `ErrorBoundary` so the failure is
journaled to `recordError` and the RUM `react_error` event. What it renders is an
explicit `fallback`, not the boundary's default card, for three reasons specific to
a refusal: the default card's **"Try Again" cannot succeed** (the refusal is
decided once at startup and immutable for the page load, so clearing the boundary
re-throws the same reason), it **names no page** (nothing in the sidebar is active
on a refused route, so the route goes in the heading), and it shows **only the
registration diagnostic** — charsets and storage keys, addressed to whoever built
the bundle. So a plain sentence leads, the diagnostic is kept below it under a
label saying who it is for, and the only action offered is the agent hand-off,
which carries that diagnostic into a chat that can act on it. What that hand-off
does is stated in the page rather than in the button's `title`: a tooltip reaches
neither keyboard nor touch, and on a page with one affordance a reader who cannot
tell a context-carrying hand-off from a plain new chat is guessing at the only
thing left to try. Supplying a
`fallback` changes what RENDERS, never what is journaled: `componentDidCatch` runs
either way, which is why the refusal is still thrown rather than rendered directly.

Deriving that key is **normalisation plus percent-decoding, not string slicing**.
The route is first run through `URL`, the normaliser the browser itself applies
before the router sees anything: that cuts the query and hash on a LITERAL `?`/`#`
and removes dot segments in every spelling, so `/../reports`, `/./reports` and
`/%2e%2e/reports` are all asked for as `/reports`. Then the two passes
react-router performs on what survives, worth mirroring exactly, because `%` is
outside the route pattern and so every escaped route is refused — the class the
record exists for. `decodePath` decodes every segment of the pathname under ONE
try/catch, then `matchPath` turns `%2F` back into `/` on the captured parameter.
So `/reports%2Ddaily` is asked for as `/reports-daily`, `/reports%2Fdaily`
as `/reports/daily` — a `/` that stays INSIDE the one parameter, so the key is read
to its end rather than cut there — and a double-encoded `%252F` resolves all the way
to `/`. Three consequences a plain `decodeURIComponent` would get wrong: an encoded
`%3F`/`%23` is still in the pathname and decodes inside the parameter, which is why
the cut is on a literal one; one malformed escape anywhere leaves the
WHOLE pathname undecoded, so `/x%2Dy/z%ZZ` keeps its `%2D`; and the decode cannot be
allowed to throw, which would abandon every entry after the offending one in the
same batch. Two spellings get no local key at all: a route with no leading `/`
(above), and an **authority-relative** one — `//host/path`, plus the `/\host/path`
and tab-smuggled forms the URL parser treats identically — which opens with a `/`
but addresses another origin, where this build has no empty page to explain.

**Panel shortcuts.** `registerPanelShortcut({ code, path, label })` identifies the
chord solely by its `KeyboardEvent.code`, which the handler reads for a letter key
as the letter the layout types (`KeyX` fires from the key that types `x`; a key
typing no Latin letter, or a macOS Option chord, fires by position), and the
displayed key is derived from that code, so the advertised chord can never diverge
from the handled one. A chord matched by position is labelled with what the user's
keyboard layout prints on that physical key (`navigator.keyboard.getLayoutMap()`,
read once per page load in Chromium and Electron; elsewhere the label is the US
glyph). Beyond core
panel chords and prior registrations, it rejects any code in
`RESERVED_PANEL_CODES`: the Alt chords the handler consumes before panel routing
(shortcuts modal, settings, focus-input, MRU toggle, chat-jump digits, prev/next
arrows). A panel bound to one of those would be advertised but unreachable. The
label is used verbatim, because the core has no catalog key for a panel it does
not know about, so the edition owns its localization.

**Theme picker options.** `registerTheme([{ value, label }])` adds a built-in theme
to the picker; `useTheme` reads it via
`allThemes = [...THEMES, ...registered, ...customThemes]`. The theme's CSS block
ships in the edition's own overlay: this seam contributes only the picker entry. A
`value` already in `THEMES`, or already registered by an earlier call, is rejected
(core wins).

**Theme branding reaches three consumers.** `getThemeBranding(colorTheme)` drives
the shell chrome (resolved once in `shell/branding.ts`, which the shell's header
and rail read), `WelcomeView.tsx` (the new-session brand mark), and
`pages/chat/ChatFooter.tsx` (the turn-running loader). A registered theme's `logo`
shows in the first two, falling back to the stock ghost mark when the theme
registers none. The loader contract is documented in
[theming-contract](theming-contract.md).

A branding's optional `onActivate` side-effect fires on each transition into that
theme, including the first render for the initially-active theme, because the
"previous theme" ref starts empty. Keep it idempotent and cheap. `shell/branding.ts`
wraps the call in a `try`/`catch` so an edition-owned effect that throws cannot take
down the shell, but it still logs. `favicon` is handled the same generic way: the
core has no per-theme favicon and falls back to a tile of `dashboard.instance_label`'s
initial on the theme accent when that label is set, else to `/logo.png`.

**Readout-capsule segments.** `registerCapsuleSegment([{ id, order?, component, hideOnMobile? }])`
mounts a status segment INSIDE the header's readout capsule, sharing its border,
`|` dividers, and offline tint, rather than as a standalone sibling pill. Choose
this over `registerTopBarWidgets` when the readout must join that grouping (a
credential-TTL or spend segment, say). `shell/topbar/shellHeader.tsx` splices registered segments after
the core segments in ascending `order`; each renders with an `offline` prop and is
isolated in its own `ErrorBoundary` with `fallback={null}`. A segment must not
change its size in response to the header's collapse classes (`tbl-N` / `tbr-N`)
or level: the desktop bar picks the level by measuring its contents, so a
segment that resizes with it re-lays the bar out without ever settling.

**Top-bar widgets.** `registerTopBarWidgets([{ id, component }])` mounts a
standalone pill in the header's right-hand actions area, next to the capsule.
Widgets render in insertion order, take no props (each reads its own state or
queries), and are each `ErrorBoundary`-isolated. The same rule as for capsule
segments applies: a widget's size must not depend on the collapse classes or
level.

**A widget that owns the desktop update flow.** A widget that offers and arms
the desktop app's update itself (through `window.updateAPI`) also needs the
core's two update prompts to stay closed, or they open over it. That is not a
frontend registration: the edition sets `"updatePrompts": "edition"` in the
`EXTERNALLY-MANAGED` marker it bakes into the app, and every update push then
carries the flag the prompts read
([desktop-app.md → Externally-managed installs](../../docs/build/desktop-app.md#externally-managed-installs-repackagers)).

**Theme centre decoration is a backdrop, not a cell.** Under the three-track grid
`branding.topBar` renders as a full-header background layer, not as a sized flow
cell between the search and the actions group: `absolute inset-0`, `pointer-events-none`,
`aria-hidden`. A fourth in-flow child would land in an implicit column and shift
the search off centre, and a sweep or scanline is visually a backdrop anyway. The
narrowed contract: a registered decoration **cannot receive pointer events** and
is **not announced**, so an interactive or gap-sized decoration degrades silently
(the `ErrorBoundary` never fires — nothing throws). Register interactive chrome
through `registerTopBarWidgets` instead.

**Rung thresholds are locale-measured.** The container-query breakpoints in
`.topbar`'s ladder (`src/styles/shell-chrome.css`) are the measured content width of each
readout tier plus a margin, taken through
`website/capture/topbar-search-variants.tsx`. The base rungs are measured in one
locale; the update-pill shift (below) is measured across every shipped locale. A
wider-than-measured tier squeezes or truncates its text before the rung fires —
graceful, but it means the constants are an approximation, not a guarantee.
Re-measure with that harness when readout content or the catalogs change
materially. On desktop the measured ladder also counts registered components and
folds built-ins wherever the container rungs still leave the group overflowing.


**Width budget for both top-bar seams.** The header is a three-track grid whose
side groups are pure remainder (`minmax(0,1fr)`, no floor) — see `.topbar` in
`src/styles/shell-chrome.css`. The actions group therefore does NOT grow to fit its contents;
it gets what the window leaves after the centred search, and its built-in
readouts give that space back through container-query rungs. Registered widgets do
not participate in those rungs, and registered capsule segments only in the
last, dot-only one, so a registered component must
stay inside a budget: **keep the collapsed form under ~40px** and drop your own
labels with your own `@container` rule keyed off `.tb-right` if you render text.
On desktop the measured ladder counts the component too and folds built-ins to
make room, while the component itself never collapses with the measured level.
The narrowest desktop width leaves the group about 206px, of which the built-in
dot, metric icon, credit icon and bell already claim roughly 139px. At the last
rungs the capsule is reduced to its connection glyph, which hides registered
segments along with the core readouts (a click on the glyph then shows them all,
registered segments included, in a popover under it), and the measured ladder folds the update
pill to its icon. A group that still overflows clips instead of overflowing the
header: on desktop from its far end, the bell first and the connection glyph last;
on phones from its leading edge.

**An update pending takes room from the readouts.** While an update is pending,
the top bar mounts the update pill — a non-shrinking sibling of the ladder — and
the actions group carries `tb-has-update`, which shifts the container rungs by
the pill's footprint at ≥640px (up to 208px for the widest shipped-locale label,
including the group gap). The desktop measured ladder also counts the pill and
its last rung folds the label to its icon. A registered component's ~40px budget
therefore holds only in the no-update state; with an update pending the same
window width leaves that much less. Below 640px the pill is icon-only and the
container ladder takes no shift; a phone renders no readouts to give back, so its
actions group clips from the leading edge.

**Overview status cards.** `registerOverviewStatCards([{ id, order?, component }])`
adds a self-contained `StatCard` (owning its own query and state, like the core
`TunnelStatus`) to the status grid on Settings > About, after the core cards, in ascending
`order`. Each receives a `delay` prop for the grid's stagger animation.

**Feature Preview rows.** `registerFeaturePreviewRows([{ id, component }])` adds a
self-contained row to Settings > Developer > Feature Previews, after the core cards
and before the Decisions card, in registration order. The component renders its
own `SettingsCard` and switch and owns its own read and write, through the
edition's own route (`contribute_routes`) and API module (`apiTransport`). Each
row is wrapped in its own `ErrorBoundary` with the standard crash card, so a
throwing row shows that card in its place and the other rows stay. A duplicate
`id` is a collision (`reportSeamCollision`) and is ignored.

**Document tabs.** `registerDocumentPanelTabs([{ id, label, requiresApp?, component }])`
adds a tab beside a file or artifact opened in the chat side panel. App panel
tabs (`contributes.panelTabs`) are free-standing and do not know which document
is open; this seam's component receives it as `target` (`{ kind: 'file', path }`
or `{ kind: 'artifact', slug, artifactKind }`), plus `active` and `slot`. The
strip's first tab is the document itself, named by its file name or slug, and the
document stays mounted while another tab shows. `label` is a function, read at
render, so it follows the language picked after registration. `requiresApp`
shows the tab only while that installed app is enabled, the same opt-in rule app
contributions follow. Each tab body sits in its own `ErrorBoundary`. A
working-tree diff gets no strip, and with no visible tab the document renders
exactly as in the stock build.

**Side-panel tabs.** `registerPanelTabs([{ id, title, menuLabel, menuDescription?, icon, component, pinned? }])`
adds a free-standing side-panel tab whose body is the edition's own component, which
receives `active` and `slot` (the chat that owns the body). `title`, `menuLabel` and
`menuDescription` are functions, read at render, so they follow the language picked
after registration. App tabs
(`contributes.panelTabs`) need an installed, enabled app and mount its ESM entry;
an edition tab needs no app record and no app enable state removes it. Its kind is
`app:(edition):<id>`: an app name cannot hold a parenthesis, so no app can collide
with it, and the strip, chip, icon, persistence and prune code treat it as any
contributed tab. A host that withholds app tabs (`hiddenViews` with `'app'`)
withholds it too. `pinned: true` keeps it in every chat after the core's pinned
block, without a close control and out of the + menu and launcher; otherwise it
opens from those like an app tab. The body sits in its own `ErrorBoundary`.
Unlike an app tab body, it is not hosted across chats: it is mounted only while it
is the shown tab of the open chat, and unmounts when another tab or chat is shown,
so it keeps across that whatever state it needs. Closing the panel can unmount it
too; while the panel stays mounted but collapsed, `active` is false. Registration is read at module load: a later call does not reach a
chat already open. A duplicate or empty `id` is a collision (`reportSeamCollision`:
it throws in dev and test builds, and is warned about and ignored in production).
The stock build registers none.

**Registry fetch notice footer.** `registerRegistryFetchNoticeFooter({ id, component })`
claims one line under the message of the notice the App Store's Discover page shows
when registries failed to fetch. Only an edition knows what a reader can do about a
registry the edition itself pins (who grants access, where to ask); the core's
remedies cover only the causes it can tell apart. The component receives
`failures` (each `{ name, cause?, host?, repo?, cached? }`, the list the notice
names; empty when the notice shows only the offline-catalog line) and renders
`null` when it has nothing to add for them. It sits inside the
notice, so it closes and comes back with it, and inside its own `ErrorBoundary`,
so a throwing footer leaves the notice as it was. One owner: a second
registration is a collision, as with the Overview lower panel below. The stock
build registers none and the notice is unchanged.

**Remote Control card notice.** `registerRemoteControlNotice({ id, component })`
claims the body of the Remote Control card in Settings > Remote Crew on an edition
with its own tunnel. The card is about the Kiro relay, which such an edition never
runs; `GET /api/remote-control` says so with `edition_tunnel: true`, and then
`restart_needed` stays false. The setting does nothing there, so the card offers
no restart and no Turn off, and it shows only while the setting is on or a relay
runs, as everywhere. With a notice registered, the card draws it in place of the
relay lines. The component receives no props: it reads what it needs itself, so
the route returns no more than the flag. It sits inside its own `ErrorBoundary`,
whose fallback is the locked line. With no notice, the card reads as on a locked
build ("managed by this build"). One owner: a second
registration is a collision. The stock build registers none and never sets the
flag, so the card is unchanged.

**Overview lower panel.** `registerOverviewPanel({ id, component })` claims the
region below the status tiles on Settings > About (Overview's status moved
there when the Overview tab was split up), which the stock build leaves empty.
Unlike every other registry here this slot holds **at most one** entry: the first
registration owns the region, and a second is a collision (throws in dev/test,
warns and is ignored in production) rather than appending or replacing. That is
the point — the region has one owner who renders whatever internal layout it
wants and owns all of it, so there is no layout negotiation between parties who
cannot see each other. Reach for `registerOverviewStatCards` instead when the
contribution really is one more tile in the status grid; use this slot when the
content does not fit a 150px tile. The component receives no props and is wrapped
in an `ErrorBoundary`, so a throwing panel disables only itself.

**Overview built-in suppression.** `suppressOverviewBuiltin(id)` takes an id from
a **typed union**, not a free string. That is the validation: a misspelled
free-form id would suppress nothing and say nothing, and that symptom is
indistinguishable from the seam not working at all, so the union turns it into a
compile error at the call site. Keep the union minimal and add a member only
alongside a real consumer — an id with no caller is API surface that has never
been exercised. The seam is **one-way** (there is no `unsuppress`) and, like every
registry here, is read at render and not reactive, so suppression must be
registered during composition.

It is **not a security control**. Suppression removes a piece of guidance from one
page and relaxes nothing: whatever policy made the surface inapplicable is still
enforced server-side (for `tailnet-mobile` the status endpoint still derives its
step and the QR mint still refuses a pinned install with `governance_pinned`), so
hiding a card cannot grant access the backend would otherwise deny. At the render
site the gate sits outside both the `ErrorBoundary` and the spacing wrapper, so a
suppressed build emits no element at all rather than an empty, still-spaced one.
`settingEntryOffered` reads the same registry, so Settings search and the command
palette do not offer a card the build removed.

**Non-app route prefixes.** `registerNonAppPrefix(prefix)` tells `MigrationCheck`
that a route can never host a migratable app, so the migration banner does not
probe it. A duplicate prefix is a no-op.

**Source providers.** `registerSourceProvider(descriptor)` adds a code-review
forge to link extraction, sidebar chips, and the Changes panel. It is the one
seam whose registration is HALF a provider: the descriptor covers parsing and
rendering (`parse`, `chipLabel`, `refLabel`, an optional `icon` glyph, and the
`capabilities` flags gating each write affordance), while fetching and every
mutation are served by a backend plugin the edition registers with
`register_source_provider()`, defined in
`src/kiro_crew/dashboard/source_providers/plugins.py` (still importable from
`dashboard/handlers/source_providers.py`), under the same id. The
two registries validate the same id grammar (`/^[a-z][a-z0-9_-]{0,31}$/`) and
both refuse the built-in ids (`github`, `gitlab`, `jira`, `bitbucket_server`,
`gerrit`; the backend also refuses `linear` and `servicenow`), so a descriptor can
never restyle a core provider and a payload provider id round-trips through both
layers. A descriptor missing `parse`/`chipLabel`/`refLabel`/`capabilities`
routes through `reportSeamCollision`.

Every capability flag names the backend hooks it commits the plugin to (see
`SourceProviderCapabilities` in `utils/pullRequestLinks.ts`): a flag set without
its hooks renders a button whose call can only fail, which is exactly what the
flags exist to prevent. Descriptor-returned links are re-validated
(`validRegisteredLink`): the link must carry the descriptor's own id, an
`https://` canonical URL that survives persist-and-reparse, and `kind: 'change'`
— issue refs are refused at admission because the issue pipeline is
built-in-only. A provider id the frontend has no descriptor for renders through
fail-closed fallback meta (`utils/sourceProviderMeta.ts`): neutral labels, no
logo, no write affordances. The backend plugin contract — payload schema
(`SourceChangePayload`), shared caches, redaction, byte caps, the optional
mutation hooks, and the optional DISCOVERY hooks `path_markers()` and
`search_ref()` — is documented on `SourceProviderPlugin` in
`dashboard/source_providers/contract.py` (also re-exported by
`handlers/source_providers.py`). The discovery hooks exist because a built-in-only
recogniser is blind to an edition's own id and URL shapes: `path_markers()`
contributes the URL substrings worth parsing, so an edition's chips appear at
all, and `search_ref()` contributes the spellings of one item, so a transcript
citing an edition's review by URL is found by its id. Both are optional, both are
bounded per plugin in core, and a plugin that raises is isolated per provider so
it cannot suppress another's — for `search_ref()` the search module's own guard
around the resolver contains it a second time, degrading the query to a literal
needle. This seam's suite
is `src/test/sourceProviderSeam.test.ts`
plus `test/test_source_provider_plugin.py` on the backend.

**Phone-connection method renderers.**
`registerMobileConnectRenderer({ kind, component })` supplies the "Connect your
phone" dialog section that draws one `MobileConnectMethod.kind` contributed by the
backend `mobile_connect` CPP seam. It keys on `kind`, not `id`, because that is
the descriptor's own split: `id` is the governed identifier the
`capabilities.mobile_connect` `methods` ruleset narrows on, while `kind` exists to
name the renderer — so two methods may share one kind and a component that needs
the ids reads `/api/mobile-connect/methods` itself. A blank kind, a duplicate, or
a **built-in** kind (`tailnet_qr`, `login_link`) routes through
`reportSeamCollision`: those two are drawn by core sections whose mint endpoints
the core audits, so registering over one would be an override that silently
redirects a credential mint, not a contribution.

The registry is also the **single** definition of the renderable set, read by two
consumers that would otherwise each carry it as matching literals: `canRenderMobileConnectKind()`
gates the nav rail's row and `getMobileConnectRenderers()` supplies the dialog's
sections. A kind neither drawn nor registered is still filtered out at the rail, so
the row stays hidden rather than opening a dialog with an empty body — the seam adds
a way to draw a method, it does not remove that guard. Registered sections render
above the built-ins, each in its own `ErrorBoundary`, so a throwing renderer
disables only itself. It **cannot widen governance**: the endpoint filters every id
through `capabilities.mobile_connect` before the dialog sees a kind, and each mint
endpoint re-runs that decision (`mint_denied_reason`), so a renderer for a denied or
unoffered method draws nothing.

**Remote-instance provisioner forms.**
`registerRemoteProvisionerRenderer({ kind, component })` supplies the launch form
that Settings → Remote Crew → Add Crew → "Set up a new Crew" draws for one provisioner
the backend offers. It keys on `kind`, not `id`, for the same reason as the seam
above: `id` is what `POST /api/cloud/launch` names in `provider_id` (an id the
server does not offer is refused with `unknown_provisioner`), while `kind` exists
to name the renderer — so two rows may share one kind, and a form that needs its
own row reads the `provisioner` prop it is handed. A blank kind, a duplicate, or
the **built-in** kind (`aws_ec2`) routes through `reportSeamCollision`: that one
is drawn by the panel's own prerequisites card and launch form, so registering
over it would silently redirect a launch into a different AWS account while the
core still believes it owns the form.

**The server's list decides what exists, not this registry.**
`GET /api/cloud/provisioners` returns the rows a deployment offers, and the setup
tab filters them through `canRenderRemoteProvisionerKind()` — so a registered
kind the gateway does not list draws nothing, and a listed kind nothing can draw
is never offered. When more than one renderable row survives, the tab shows a
selector above the form (the choice persists in `mc-cloud-provisioner`); with a
single row, or while the query is loading, failed, or empty, the tab renders the
built-in EC2 form unchanged. The registered form
is mounted in its own `ErrorBoundary`, and the launch-progress card and status
notice stay core-owned below whichever form shows, so a launch already in flight
survives a throwing renderer.

It **cannot skip a check**: the backend `LaunchEngine` runs its own preflight on
every launch whatever the form collected, and a `posix_only` provisioner on a
Windows gateway is refused server-side (400 `posix_host_required`) rather than
hidden client-side. An edition's own provisioner enforces its own authorization
in its backend, not here.

**Bare-token autolink rules.**
`registerAutolinkRules([{ id, pattern, href }])` teaches the markdown renderer that
a bare token is an address. GFM already autolinks anything carrying a scheme; what
it cannot know is that in a given organisation `TICKET-1234` is a link. The core
registers none, so the stock build is byte-identical — the plugin returns before
walking when the registry is empty — and the vocabulary stays
downstream, where it belongs: a token scheme usually names infrastructure specific
to one deployment.

`getAutolinkRules()` is the reader, returning rules in **registration order**;
where two rules match overlapping spans the earlier-registered one wins.
`remarkAutolinkRules` is the consumer, ordered after `remarkGfm` and immediately
before `remarkVerbatimUnknownTags`, second-to-last in `REMARK_PLUGINS`.

Everything is validated at **registration**, so a bad rule fails once and loudly
instead of on one unlucky message: a sticky pattern is refused, an empty-matching
pattern is refused, a missing `g` is added, and `href` must be an absolute
`http(s)` URL template containing `{match}`, with no userinfo and the placeholder
outside the authority. `{match}` is substituted percent-encoded, which is what
makes that single check sufficient — a token cannot introduce a scheme, userinfo,
host or separator, so no per-match re-check could reach a different verdict.

The safety argument for *where* rules are applied belongs to the plugin and is
documented in `website/src/utils/remarkAutolinkRules.ts`.

## Reactivity

Registries are read at module load or first render and are **not reactive**. The
edition registers through the `extensions.ts` import path, before `main.tsx`
mounts `App`; registering after mount does not appear until an unrelated
re-render. Builtin routes are the one relaxed case, because they resolve lazily on
navigation.

## Product name: exported setter, not a registry

The i18n catalogs interpolate `{{productName}}` instead of hardcoding the
displayed product name (authoring rules:
[i18n-catalog](i18n-catalog.md#the-product-name-is-an-interpolation-variable)).
`initI18n()` feeds the variable to i18next as `interpolation.defaultVariables`,
defaulting to `Kiro Crew`, so the stock build renders unchanged text.

An edition rebrands by calling `setProductName('…')` (exported from
`src/i18n`) in its composition root. The root is imported before `main.tsx`
calls `initI18n()`, so the ordering holds by construction; a call after init
throws in dev rather than half-applying (in production it returns silently
rather than crash the shell). Like the API transport above, this is
a single exported function rather than a registry: the core consumes the value
itself, there is nothing to enumerate, and a whole-catalog transform hook would
hand an edition the power to break any string for what is a one-variable
substitution.

Scope: catalog strings only, and which catalog keys keep the literal name is
[i18n-catalog](i18n-catalog.md#the-product-name-is-an-interpolation-variable)'s
rule. The shell logo and welcome mark are the theme-branding seam's job; the chat
bot display name stays `dashboard.bot_name`.

## Feedback tracker: exported setter, not a registry

Three surfaces send a user to the project's issue tracker, and the stock build
points every one of them at the public GitHub repository: the top bar's **Request
a Feature** (the hidden prompt it seeds, which tells the agent to search, label
and file with `gh`; the copy/paste route that prompt offers; and the
non-inference form link the `usage_limit` row shows when the plan is spent),
the prerelease **report it** link in Settings › About, and the
false-positive report a redaction card offers. On an edition where that
repository is unreachable each of them dead-ends, and the agent, handed `gh`
instructions it cannot follow, improvises a fallback nobody designed.

`setFeedbackTracker({ prompt, issueUrl? })` (exported from
`src/feedbackTracker.ts`) retargets them in one call from the composition root.
The readers go through `feedbackTracker()`, which answers `{ prompt, issueUrl,
formUrl }`; the public values stay as constants in `src/prompts/featureRequest.ts`,
so the stock build is byte-identical. The seam seals on its first read: a later
call throws in dev and is ignored in production, because a set that landed after
one surface had rendered would retarget some surfaces and not others.

Two rules a caller must know:

- **The prompt is the fix, and it is replaced wholesale, never templated.** The
  public prompt already carries its own tracker URL and its own filing steps
  (`gh issue list` for duplicates, `gh label list` for the live taxonomy, `gh
  issue create`, the 200-character pre-filled-URL rule), all GitHub's; an
  edition's tracker has its own, so the edition writes the whole prompt, URL
  included, in the agent's language. `featureRequestLabels.test.ts` pins the
  PUBLIC prompt's label rules only.
- **`issueUrl` is optional** and only moves the three links that do not go
  through a prompt: the About link, the redaction report, and the spent-plan exit
  (`formUrl`, which becomes `issueUrl` since an edition tracker has no public-repo
  template form). Without it those links keep the public tracker.

Validation runs through `reportSeamCollision`: `prompt` must be non-empty and
`issueUrl`, when given, an absolute `http(s)` URL (a relative path or a
`javascript:` URL is refused). A refused call leaves the stock tracker in place,
so the surfaces keep working. `src/test/feedbackTrackerSeam.test.ts` exercises
the seam on a fresh module per test, since the seal is a module singleton.

Out of scope: the **Report a Problem** flow's issue link is built by the
gateway (`diagnostics.github_issue_url`), so the backend `feedback` Composed
Platform Provider retargets it
([platform-context](../../docs/system-specs/modules/platform-context.md)), not
this seam. The boot-failure panel's tracker links are static pre-boot HTML, so
`branding.json`'s `issuesUrl` retargets them ("Pre-boot shell branding" above).
An edition sets all three.

## API methods: exported transport, not a registry

There is no registrar for edition API methods. The core never *consumes* them:
they are written and read only by the edition. A registry the core never reads
would add public, stringly-typed (`unknown`-cast) seam surface for zero
composition benefit.

So `api/apiTransport.ts` **exports** the blessed `apiTransport`, the same
`get`/`post`/`put`/`del`/`patch` plus `j`/`jNullable` the core methods use
(`client.ts` defines them and installs them via `installApiTransport` at its
module load), and `getWithSignal`, the same `get` aborted by an `AbortSignal`
for a read its caller bounds with `lib/withDeadline`. `request` takes the global
`fetch`'s arguments and sends them unchanged, adding no header, through the
transport's journal and its edge-throttle write retry; a core component whose
request fits none of the helpers uses it instead of the bare `fetch`, and the
lint rule for issue #40178 refuses a write on the bare `fetch` outside
`src/api/` and `src/apps/`. An edition builds its OWN fully-typed API module on it:

```ts
import { apiTransport as t } from '../api/apiTransport'
export const editionApi = {
  sessionTtl: () => t.get('/api/session-ttl').then(t.j) as Promise<SessionTtl>,
}
```

That gives the edition the two things it needs by construction: the
`X-Session-Key` header and the auth-recovery / `ApiError` pipeline, with full
static types on the edition side and no new *registry* contract. It never forks
`client.ts` and never writes raw `fetch`, which would silently drop the session
key.

`ApiTransport` (the request helpers plus the `j`/`jNullable` semantics) **is**
a small, intentionally frozen downstream contract, because a separately built
edition compiles against it. There is no version guard on this seam, and the stock
build stays green whatever you do to it (the seam is inert), so breakage surfaces
only at runtime in the out-of-repo edition. Changing a request helper's shape or
`j`'s error behavior is edition-breaking, not a free refactor. Evolve additively.

Each `apiTransport` method is a stable wrapper that resolves the installed helper
at call time, so an edition may import and even destructure it at module init
without an ordering hazard against `extensions.ts`.

The core's own methods sit on the same helpers. They are defined by domain in
`api/client/*.ts`, one module per product area (chat, memory, security, …), each
a `create*Endpoints` factory that `client.ts` hands the transport it owns
(`ClientTransport`, `api/client/transport.ts`): the five helpers, the parsers,
the shared `X-Session-Key` header, the session-expiry hooks a
method that reads its own response calls, and `withJournaledDeadline` (a
deadline that also records a timed-out read in the error journal). The
route-specific parsers (`jInstancesDisabled`, `jCrewBoard`, `jSlotEnvironment`,
`jRemoteBrowse`, `jSharedCrewPreview`, `jMembers`, `jApps`, `jRelayViewer`, `jConfigPending`,
`jKasLoginRead`, `jCrewPeerFolders`, `jInstanceChatSlots`, `jCrewPeerRooms` and `jMobileLinkStatus`)
are core-only and deliberately absent from `ApiTransport` above: each opts one
specific benign denial on one core route out of the error journal (a disabled
instances control plane's 403, a conductor with no ledger's 404 `no_ledger`, a
remote-artifact provider's 400 `scope_unsupported` for a browse scope it does not list, and
the slot-environment, Shared Crew preview, members roster, config-pending, bots-missing and Kiro sign-in reads' 403 `owner_only`
for a caller that is not the dashboard owner, the app list's 403
`relay_apps_teammate` for a teammate reaching the Crew through the relay, the
relay viewer's routine refusals of `GET /api/relay-viewer/crews`, and the 503
`proxy_peer_not_connected` and `proxy_peer_restarting` returned to the sidebar's
folder and chat-slots polls of a remote crew (`crewPeerFolders`,
`instanceChatSlots`) and to the Channels page's crew room polls (`crewPeerRooms`)
while the hub still calls an offline crew connected, or
while the hub itself restarts it, the crew's own 503 `channels_unavailable` to the
room polls while the crew boots, and the sign-in link status read's 404
`not_found` for a link the caller's session did not lend),
which is not an edition's decision to make. The reads a person starts on a remote
crew (`crewPeerGet`) keep `j`. None of them imports a
runtime value
from `client.ts` (the telemetry module takes the Kiro usage types defined there
as types only), so the transport and its recovery keep one definition.
`client.ts` spreads their
segments into the one `api` object, in its original key order, and re-exports
their wire types. That split is core-internal: the seam is still
`apiTransport`, and an edition never imports a domain module.

Two tests ratchet the split. A new method goes in its domain's `create*Endpoints`
segment; `ApiClient.refactor.surface.test.ts` rebuilds the groups the facade
spreads from the same factories and fails when a member comes from two groups or
an inline member shadows one. The method joins `NO_SESSION_KEY` there only when it
deliberately bypasses the request helpers. A method defined inline on the facade instead of in
a segment joins `INLINE` in `ApiClient.refactor.facade.test.ts`.

Trust boundary: the transport carries the session key. It is for the edition
composition root, **never** for app or plugin-contributed frontend code.

## Highlighting languages: a data module, not a registrar

An edition adds a syntax-highlighting language with
`$KIROCREW_EDITION_DIR/languages.ts`, whose default export is a
`HighlightLanguageContribution[]` (`utils/highlightLanguages.ts`): an `id`, optional
fence `aliases` and file `extensions`, and an `hljs` grammar, a `textmate` loader,
or both. `editionLanguagesPlugin` in `vite.config.ts` resolves
`virtual:kirocrew-edition-languages` to that file when the edition seam is armed,
and to an empty list otherwise, for the main bundle and the worker bundles.

It is a data module rather than a `register*()` call because a highlight.js grammar
is a function: it cannot be posted to the highlight Web Worker, and the worker never
imports the composition root. Keep the module worker-safe (no React, no DOM), and
load TextMate grammars with a dynamic `import()` so they stay out of the worker.

The export is untrusted data. `validateHighlightLanguages` copies it into a plain
array and copies each entry's known fields into a fresh object, checking their
runtime types; an entry or array that throws while being read counts as malformed.
Every refusal goes through `reportSeamCollision`, so a malformed module can drop a
language but cannot stop the dashboard from mounting.

Core wins every collision, and **each consumer owns its conflict table**:
`registerHljsLanguages` checks the highlight.js set, and
`registerEditionShikiLanguages` checks Pierre's grammar names, extension tokens and
reserved `text` / `ansi` ids. A new consumer of `HIGHLIGHT_LANGUAGES` must check
its own core table the same way; `validateHighlightLanguages` only rejects entries
that are malformed or collide with each other.
