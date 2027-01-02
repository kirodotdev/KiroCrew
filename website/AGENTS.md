# Kiro Crew Website — Agent Guidelines

**This file is a ROUTER, not a manual.** It carries only the rules whose violation
causes damage before a pointer could be read. Everything else is a link you MUST
open before touching that area. The backend router is [`../AGENTS.md`](../AGENTS.md).

## Read before you touch

| If you are touching… | Read first |
|---|---|
| layout of a page, panels, headers, any box with an edge, fill or shadow | [page-layout](docs/page-layout.md) (use a type from the container types table; a new type needs an RFC or an issue the design team approves) |
| narrow screens, gutters, page zoom, touch gestures | [narrow-viewport](docs/narrow-viewport.md) |
| themes, colors, CSS vars, stable class hooks | [theming-contract](docs/theming-contract.md) |
| Tailwind: a new utility for a token, `src/tailwind-theme.css`, `src/index.css`'s Tailwind header, safe-area utilities | [frontend-conventions § Styling](docs/frontend-conventions.md#styling) |
| shared components, a11y, URL sanitization, data fetching, the stack, adding a dependency | [frontend-conventions](docs/frontend-conventions.md) |
| any user-facing string, date, number, or sort order | [frontend-conventions § UI copy](docs/frontend-conventions.md#ui-copy-show-dont-describe) (what to write, and what to cut) + [i18n-catalog](docs/i18n-catalog.md) + [i18n gates](../docs/ci/i18n-gates.md) |
| `src/extensions.ts`, edition composition, registries | [extension-seams](docs/extension-seams.md) |
| `src/api/` — `client.ts`, `api/client/*.ts`, adding an API method | [extension-seams](docs/extension-seams.md) (the transport seam and the method ratchets) |
| a registered find_ui location: `src/uiLocations/` area descriptors, a `{...uiLocation(id)}` spread, `conditions.ts`, or anything the generated index is cut from (a registry, marker, descriptor or catalog) | [find_ui and the UI location index](../docs/architecture/mcp.md#find_ui-and-the-ui-location-index) + [Adding a UI location](../docs/architecture/mcp.md#adding-a-ui-location) — register at both sites |
| tests (vitest, MSW, Playwright, Electron), or a test that fails only in CI | [testing](docs/testing.md) |
| the Electron desktop shell | [electron/README.md](electron/README.md) |
| a file nearing 2,000 lines, or splitting one | [code-style § No file over 2,000 lines](../docs/system-specs/common/code-style.md#no-file-over-2000-lines): `scripts/check_file_line_cap.py` enforces it in CI's lint jobs. A change that takes a file past 1,600 lines splits it per [§ Splitting a file](../docs/system-specs/common/code-style.md#splitting-a-file): the facade re-exports with explicit `export { … } from` lists, and no owner imports it |
| anything backend, or a whole-system question | [`../AGENTS.md`](../AGENTS.md) |

## Build and test

Commands and layers:
[testing](docs/testing.md).

## This is a public OSS fork: don't reintroduce internal couplings

The public build is plain npm + Vite, and a downstream edition re-adds a removed
surface **additively** through the extension seams, never by editing core. The full list — build and infra, identity and
telemetry, the removed product surfaces, and the Channels / Board divergences an
upstream sync must not restore — is
[oss-fork-boundaries](../docs/system-specs/oss-fork-boundaries.md), gated by
the `internal-content-scan` check.

> **`AUTOSDE.yaml` in this directory is live and authoritative.** Read it before
> changing frontend code; never treat it as historical.

## No built-in app pages

Kiro Crew accepts no new built-in app, so the frontend gets no new per-app code:
never add a per-app entry in `src/apps/builtinRegistry.ts`, `overlayRegistry.ts`
or `builtinIcons.tsx`. `../test/test_no_new_builtin_apps.py` fails a new app
directory, asset directory or `app.json`. A new app's UI, first-party included,
is its own ESM bundle (`ui.entry`) shipped from a dedicated GitHub repository listed in the official
registry (`kirodotdev/KiroCrewApps`). The former
built-ins have moved out; `src/apps/` still holds the Workflows page and, with
`electron/`, the desktop windows of Mochi; fixing those in place until they leave is
fine. A host surface an app cannot reach is an App Kit seam gap: fix the
seam. Rule: `no-new-builtin-apps` in `../AUTOSDE.yaml`; the backend half:
[`../AGENTS.md` § No built-in apps](../AGENTS.md#no-built-in-apps).

## The Bot chat page changes only with an RFC and approval

Do not add anything to the Bot chat page (`src/pages/members/`, the Bot's chat
column and its header) without an accepted RFC in `../docs/request-for-change/`
and a maintainer's approval before the code. Fixing a bug in what is already
there needs no RFC.

## Rules that must not wait for a pointer

- **Settings primitives: a `SettingsToggle`/`SettingsField` that writes a config path
  passes `configKey`**, or the `<SettingRef configKey="...">` chip silently degrades to
  a CLI popover even though a toggle exists. `src/test/settingsConfigKey.test.ts`
  fails a new unkeyed one.
- **Icons: use `lucide-react`; use `className="lucide-inline"` when a glyph sits
  inline with text.** Never use an emoji or hand-rolled SVG as an icon. Size props
  are valid for standalone glyphs. Enforced by `AUTOSDE.yaml`
  (`use-lucide-icons`, `no-emoji-as-icons`).
  Scope: [the 2026-11-18 emoji decision](../docs/decisions/2026-11-18-emoji-are-replaced-only-in-the-web-ui.md).
- **Errors shown to the user render through `ErrorNotice`**, never a hand-written
  `text-danger` line; `src/test/errorNoticeRatchet.test.ts` fails a new one.
  Turn on `askAgent` wherever the hand-off cannot lose anything. Next to an
  unsaved draft, leave it off and name that draft in a `{/* No hand-off: … */}`
  comment. Inside a Radix menu, leave it
  off and render a sibling `ErrorNoticeMenuItem`; its `describedBy` must point to
  the passive notice's `id`, so the hand-off is a real menu focus stop rather than
  a nested button. When the agent the hand-off would open cannot run (its own
  credential or backend is what failed), pass `noHandoffReason="…"` instead: a
  reason for the reviewer, never rendered.
  `AUTOSDE.yaml` (`errors-use-error-notice`) checks the rest.
- **Security: every `dangerouslySetInnerHTML` goes through DOMPurify** via
  `md()` / `sanitize()` / `esc()` in `src/api/helpers.ts`. A bypass is an XSS bug,
  so there is no acceptable pointer for this one.
- **An owner-only control asks the rule table.** Wrap it in `<OwnerOnly action>` or
  read `useOwnerOnlyAction(action)`, with the action's name from `OWNER_RULES`; a
  control with no row is a teammate's too. Steps:
  [shared-crew](../docs/system-specs/modules/shared-crew.md#adding-a-feature-that-needs-a-permission).
- **Never format a date, number, or sort order without naming a locale.** Route
  through the `src/i18n/format.ts` seam; naming a locale explicitly IS the opt-out.
  CI-gated, and the failure (a Chinese UI rendering `7/30/2026`) ships silently.
- **Never hardcode a user-facing English string.** Add a catalog key. CI-gated.
- **Data fetching is React Query**, never `useState` + `useEffect`. Follow the
  existing query-key convention. `src/test/effectFetchRatchet.test.ts` fails a
  new effect that fetches into a setter.
- **Animation is Framer Motion.**
- **A persistent element that changes form or place stays one element.** When
  a user action or a state flip minimizes, collapses, relocates or replaces
  something the user already has on screen, animate that one element between the
  two states (`layoutId` / `layout`, a landing spot the eye can follow, text that
  stays continuous, restore as the reverse). Never a hard swap of two components
  (`flag ? <Chip/> : <Card/>`): the user reads it as "that vanished and something
  else appeared" and no label repairs it. `prefers-reduced-motion` drops the
  motion, not the continuity. Loading/empty/error → content transitions are not
  this rule. Evidence for such a change is a recording, not a screenshot. Gated by
  the UX Review lane (lens 13) — a hard swap with no stated reason is a BLOCK.
- **Styling uses design tokens** (`var(--bg)`, `var(--text)`, …).
- **Frontend tests are deterministic.** `Date` pinned with `vi.setSystemTime`;
  fake timers restored in an `afterEach` or `onTestFinished`, which still run when
  the test times out; wait for every value you read whose content comes from a different async source
  than the one you awaited. Enforced on new and
  changed test lines by `AUTOSDE.yaml` (`frontend-tests-are-deterministic`). A
  Playwright spec that passes only on a retry is flaky: fix it.
  Detail in
  [testing § Determinism](docs/testing.md#determinism-establish-the-state-you-assert-on).
- **UI copy shows, it does not describe.** A line of copy stays on the screen
  only if a user would make a real mistake without it. Do not add a subtitle
  that restates its heading or lists the controls below it, or a paragraph of
  explanation under a toggle. Do not add a line that repeats the control's
  state or describes internals. Optional detail goes into the row's `hint` (an
  `InfoTip`). An error and its fix, a cost, a restart, a lock, data that leaves
  the machine, an action that cannot be undone and copy that a decision in
  `../docs/decisions/` pins stay visible.
  Ask the questions in
  [frontend-conventions § UI copy](docs/frontend-conventions.md#ui-copy-show-dont-describe)
  for every string you add, and write what stays by
  [How to write UI text](docs/frontend-conventions.md#how-to-write-ui-text) there.
  A Settings row is a name and a control: what it
  would explain goes in the user guide (`src/kiro_crew/docs/`), not in a tip. `src/i18n/uiCopyLength.test.ts`
  refuses a new English value over 40 words, or over 20 on a Settings page. The blocking `AUTOSDE.yaml` rule
  `ui-copy-shows-not-describes` and the UX Review lane (lens 2) check the
  rest.
- **Typography:** no `text-xs`, and no text below 10px.
- **Accessibility:** use `<Clickable>` rather than `<div onClick>`; give every
  icon-only button an `aria-label`; use `<Btn>` / `<SendBtn>` rather than a raw
  `<button>` (`src/test/rawButtonRatchet.test.ts` fails a new one); announce
  streaming regions with `aria-live`; honor the modal focus-trap contract.
- **Compose from `src/components/ui.tsx`.** Never hand-roll a panel section
  header; use `PanelSectionHeader`. `src/test/panelSectionHeaderRatchet.test.ts`
  fails a new hand-rolled one.
- **Core registrations belong in the seed maps, not `src/extensions.ts`.**
- **Edition composition is fail-closed:** it needs `KIROCREW_EDITION_DIR` **and**
  `KIROCREW_ALLOW_EDITION=1`. Never set the latter in a release or publish job. A
  contaminated public wheel cannot be unpublished.
