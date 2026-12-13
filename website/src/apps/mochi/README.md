# Mochi — architecture map

Mochi is a desktop pet companion, migrated from a standalone Electron app into a
Kiro Crew built-in and then moved to its own repository,
[KiroCrewCaptain/kirocrew-app-mochi](https://github.com/KiroCrewCaptain/kirocrew-app-mochi):
its manifest, Python backend (owner loop, services, MCP server, routes), agents and
skills, and its dashboard page ship from there. What stays here is what draws the pet.
This file is the map: where everything lives, why the layout looks the way it does,
and where the seams are. Read it before moving files or adding cross-boundary calls.

## The two roots

| Root | What lives there |
|---|---|
| `website/src/apps/mochi/` (here) | The windows: window entry HTML + React, bridges, vendored original renderer |
| `website/electron/mochi/` + `website/electron/mochi-session-token.js` | Electron shell layer: windows, preload, instance resolution, session-token borrowing |

Reusable core modules do not depend on Mochi internals; the Electron `main.js`,
`package.json` and `mochi-session-token.js` surfaces name it at explicit integration
points, and `website/electron/test/app-window-host-independence.test.js` holds those
rows to a list that only shrinks. The windows' strings are the `apps.mochi` i18n
subtree. Search `website/src`, `website/electron` and `test` for `mochi` rather than
relying on a fixed count.

## Why the double `src` (`src/apps/mochi/src/renderer/...`)

The migration vendors the original app's `src/renderer` and `src/shared` trees
**verbatim** — each vendored file changed by exactly one import line, pointing
at the `api` seam. Keeping the original's internal layout (including its own
`src/`) is what keeps diffs against upstream reviewable and lets fixes be
ported line-for-line. It is intentional, not a nesting mistake.

- `src/renderer/`, `src/shared/` — vendored original code. Change sparingly;
  prefer changing the seam. Two sanctioned exceptions. First, the two players.
  `SpriteRenderer.tsx`'s and `LottieRenderer.tsx`'s implementations live in
  core (`website/src/components/appearancePacks/`), shared by both companion
  apps and by the crew avatar that wears a pack; each file here is a one-line
  re-export shim, so the other vendored files' `./SpriteRenderer` and
  `./LottieRenderer` imports stay byte-identical to upstream and still port
  line-for-line. The Lottie one matters for more than deduplication: core's
  player refuses a clip that names a remote image or font before
  `loadAnimation`, and the re-export keeps that fenced player the only call
  site in the tree. Second, the chat panel: `ChatPanel.tsx` keeps the panel
  component and stays the only import path, while its pinned-files side panel,
  markdown pipeline and message bubble live in `ChatPanelPinnedFiles.tsx`,
  `ChatPanelMarkdown.tsx` and `ChatPanelBubble.tsx`, which keep it under the
  repo's 2,000-line cap. It re-exports `PinnedSidePanel`, `Bubble`,
  `fixStreamingFences`, `parseApproval` and `externalApprovalApproved`, so every
  `./ChatPanel` import stays unchanged; a fix ported from upstream's
  `ChatPanel.tsx` lands in whichever of the four files holds that code.
- `src/mochiApi.ts` — **the** seam. The composed `api` handle every vendored
  file imports. Original IPC calls resolve here to HTTP routes, WS events, or
  Electron preload channels. Spread order matters (web transports win over
  shell channels so a browser tab works).
- `pet/`, `panel/` — entry wiring + bridges for the two stateful standalone windows
  (`petBridge.ts`, `panelBridge.ts`): subscribe gateway WS events and forward
  them into the vendored components.
- `avatar/`, `settings/`, `snip/` — focused entry wiring for the gallery, settings,
  and screen-crop windows.
- `*.html` — five Vite multi-page window entries. They live here; the gateway
  serves them at `/app-windows/mochi/<name>.html` via the generic app-window-entries
  discovery (`dashboard/server.py`), so the URL contract is independent of
  file location.
- `test/` — frontend tests (vitest picks up `src/**/*.test.*` with zero
  config).

## Backend

The backend is the app repository's: its `PORTING.md` maps the owner loop, the
services, the stdio MCP server and the routes, and the public seams they reach. The
windows reach it only over its routes under `/api/apps/mochi/` and its events.

## Electron layer (`website/electron/mochi/`)

The pet needs real OS windows (transparent, click-through, multi-monitor), so
this layer runs in the Electron **main process** — a deliberate first-party
exception, not a generic extension point (arbitrary app JS in the main process
would bypass sandboxing). `main.js` touches it through exactly two calls
(`initMochi` / `shutdownMochi` in `index.js`); injected context is the gateway
origin, token fetcher, logger, and dashboard-window accessor. Shell tests live in
`test/` here.

## Test placement

Frontend and Electron tests live inside the mochi folders. The backend's and the
dashboard page's tests live in the app repository.

## Rules of thumb

- New capability the vendored code needs → add it to `mochiApi.ts`, not a new
  import path into core.
- New backend work → the app repository, with its own release and a re-pin here.
- Anything that would put a mochi name in a core file → stop; find or build
  the generic mechanism instead (precedent: app window entries discovery).
- Prose the agent sees (`agents/`, skills, MCP tool descriptions) must match
  actual behavior — it ships to users.
