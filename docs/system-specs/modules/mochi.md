# Mochi (desktop windows; the app ships from its own repository)

A desktop pet companion: an always-on-top animated character plus a chat panel,
a watch list, an appearance gallery, and an autonomous "owner loop" that plans
moves/moods, checks watched items, and delivers notifications. The app itself (its
manifest, its owner loop and routes, its two agents and their skills, its stdio MCP
server and its dashboard page) ships from
[KiroCrewCaptain/kirocrew-app-mochi](https://github.com/KiroCrewCaptain/kirocrew-app-mochi),
pinned in `apps/adoption-pins.json` (§ Adoption below); the wheel ships no copy of it.
What this tree keeps is what draws the pet: the window pages under
`website/src/apps/mochi/` and the desktop shell's code in `website/electron/mochi/`.
They render only in the Kiro Crew desktop (Electron) shell.

The app is `defaultEnabled: false` and `platform.requiresDesktopApp: true`: it appears in
the App Store, is opt-in, and its window surfaces need the Electron shell. Its
`permissions` are `api`, `storage`, `events`, `cron`, `spawn`, `mcpInventory` and
`desktopCapabilities` (`screenCapture`, `localFiles`, `gatewayChoice`): the shell
features its windows use today (the snip surface, reveal-file and open-image, the
instance switcher), declared so they are disclosed and approved like any app's
(app-kit-platform §35). Its own main-process windows do not read that grant; they are
the §9 exception until Mochi moves onto the window host. `mcpInventory`
(app-kit-platform §49) is the MCP server and tool names and the consent-checked probe its
Settings > MCP panel and its reach policy read. The pin row's `deletedCopy` keeps the
deleted wheel copy's permissions, grants, `mcpServers` and agent names, so adoption
compares against them. The reveal-file and open-image handlers run the shell's shared
`website/electron/app-local-files.js`.

Its global shortcuts (toggle the panel, hide all, screen capture; defaults
`CommandOrControl+Shift+M/H/X` on macOS, `Alt+Shift+M/H/X` elsewhere, rebindable in
Settings > Shortcuts) and the crew the pet shows live in the shell's
`mochi-machine.json` (`machineStore.js`). At every start `mochi/hostHandOff.js` copies the crew and
the rebinds into the host's gateway choice and bindings for `mochi`, never over a choice
the user made through the host; an adopted Mochi declares the defaults above as each
shortcut's `platformAccelerators` (app-kit-platform §35, "What still runs in the shell").
`shortcuts.js` reserves the configured chords as a plain shell owner, so the host refuses
them to any app, an adopted Mochi included, until the built-in steps aside for it
and can hand them over with `{ app: true }`.

The desktop pet keeps polling the gateway while disabled so enabling Mochi in
the App Store takes effect without restarting the shell. Probe diagnostics are
deduplicated per outcome for one minute, including alternating HTTP errors and
disabled responses; actual enabled-state changes still log immediately, and an
unchanged known state (installed, disabled, enabled) is logged once, when it
becomes current, not again once the minute lapses.
The probe re-resolves a cached link token once it is 240 s old, or when the wall
clock moved backwards (`website/electron/link-token-age.js`), so it never sends one
the gateway's 300 s link window refuses. That refusal would be a `denied` security
event, and its 403 would reset the reconcile to its 5 s base cadence
(`MOCHI_PET_RECONCILE_MS`). Without that reset, a disabled pet's reconcile settles at
its 300 s ceiling (`MOCHI_PET_RECONCILE_MAX_MS`). A borrowed session cookie is never aged out and
goes over Electron's own network stack (`gateway-request.js`), and a
401/403 still re-resolves the credential. The app window host and the
update lane's gateway arm (`runtime/update/gateway-arm.js`) use the same rule.

**A non-answer never creates a pet.** Every probe the reconcile tick makes is
tri-state (`enabled` / `disabled` / `unknown`), including the remote instance's
own Mochi flag (`instanceGate.remoteEnabledState`). `unknown` means keep
whatever is on screen: it never tears a pet down, and it never opens one. With
the host's Mochi disabled, a pet is created only on a definite `enabled` from
the remote named by the shell's `petInstance` pointer; on a non-answer it is
kept only if a pet window already exists, and a teardown resets the shown
pointer to `self`. The pet overlay is a full-display window pinned at the
`screen-saver` level on every Space, so an opaque page in it covers the whole
machine with nothing to dismiss: a main-frame `did-fail-load` (gateway
unreachable) and any `>=400` navigation both hide and latch the overlay, and
the reconcile tick re-arms it once a target answers.

**Showing the pet keeps the process type.** On macOS the overlay is a non-activating
panel (`type: "panel"`), which alone keeps it over a full-screen app, so the call that
puts it on every Space passes `skipTransformProcessType`. Kiro Crew never becomes an
accessory for it: its Dock tile stays and an active app keeps activation
(app-kit-platform §35). The chat panel and the crop window go on every Space without
`visibleOnFullScreen`, and they pass `skipTransformProcessType` too. Without it Electron
shows the app in the Dock again, and while the app is active that hands activation to the
Dock and takes it back a moment later.

**The crop window lives for one capture.** The capture shortcut opens the crop window hidden, from the crew the pet shows, and registers it with `capture-trust.js` as a one-shot surface: its first trusted request unregisters it, so a second request is refused. The stream that one request returns lives as long as the window, so the app bounds the window, not the page: it closes when its page asks (`mochi-snip:close`), when the pet moves to another crew or the reconcile tears Mochi down, and `SNIP_LIFETIME_MS` (90 s) after it opened, whatever the page sent; asking to be shown does not move that deadline. On macOS, where the session uses the system picker (`useSystemPicker`, `website/electron/runtime/window/session-security.js`), Electron may not call the display-media handler, so the one-shot grant does not apply there: a second request shows the OS picker again and needs the user to confirm it. Only the lifetime and teardown bounds hold on that path. Handing the page one still instead of a stream is #58141.

**The chat panel's capture switches return one value.** `createPanelWindow` calls `registerCaptureSurface` (`capture-trust.js`) for the chat panel's window without the one-shot option. `mochi/panelWindow.js` keeps one value, `panelCaptureOff`; before that call, `createPanelWindow` gives the new window's webContents to `suspendCaptureSurfaceWhile` with a switch that returns the value. `hidePanelOnDisable` sets the value to true, and `mochi/index.js` has one call site of it, in the branch of `reconcileMochi` whose test is `state === "hosted" || (state === "disabled" && hostDisabledMeansTeardown(...))`. `setPanelTarget` sets it to false, and its one call site in `mochi/index.js` comes after that branch's `return` and before the `openPetWindow` call that follows it. A tick whose state is `unknown` returns before that branch. When the gate in `capture-trust.js` finds a registered webContents for a request, it refuses the request if that webContents has a switch and the switch throws or returns a value other than `false`. For a request the gate refused, `display-media.js` asks `isSuspendedCaptureRequest` (which `session-security.js` passes it) and reports `suspended` on a truthy answer, `untrusted-frame` otherwise; the `onPermissionNeeded` in `session-security.js` logs its line for `untrusted-frame` and has no line for `suspended`. `display-media.js` also asks `isSuspendedCaptureRequest` about a request the gate passed, once the screen sources are here, and hands over nothing on a truthy answer. `mochi/test/panelWindow.test.js` drives this with fake windows: a panel page's request is refused after `hidePanelOnDisable` with the window hidden, with it shown by `mochi-pet:open-chat` or by a `did-finish-load` event, and with a window made after that call; with the hidden window and with the window made after the call it is granted after `setPanelTarget`. The gate does not read whether a window is visible, so it also refuses a request from a panel that is on screen while the value is true. Limits: a stream the page was handed earlier is not ended; on macOS the session uses the system picker (`useSystemPicker`), where Electron may not call the display-media handler, and then the gate is not asked; `isSuspendedCaptureRequest` looks up the request object, so if one object reached the handler for two requests it would answer for the webContents the gate last found for that object, and whether Electron reuses a request object was not tested; `reconcileMochi` has one call site of `mochiEnabledState()` and awaits other calls before its `setPanelTarget` call, so the state it acts on can be older than that call; a tick that throws before its `hidePanelOnDisable` call does not set the value, and one that throws before its `setPanelTarget` call does not clear it, so a value that is true stays true until a later tick reaches that call; apart from its initial `false`, `panelWindow.js` assigns the value nowhere else, so hiding the panel from the pet, its close button or hide-all leaves the value as it is.

**The pet page works in page pixels.** It loads from the dashboard's origin, so it
renders at the dashboard's zoom. The shell converts these to page pixels at that
zoom: the cursor and drag (`toPagePixels`), each display's bounds and work area in
`mochi-pet:displays-info`, the default start position, and the position after the
pet's display is removed. The page reports that display list to the app, so a move
target computed from it is in page pixels too. A zoom change while the pet is open
re-sends the display list.

**The pet stands down for a record the window host serves.** The host probe has a
fourth, definite answer, `hosted`: this computer's Mochi record declares a manifest
`desktop` block (`hostOwnsAppWindows`, app-kit-platform §35), so the desktop window
host serves Mochi here, from whichever crew it chose. The reconcile then takes the
full teardown whatever the pet shows, a remote's pet included, and backs off like the
settled disabled state. The probe's answer is `instanceGate.localMochiState`. A
remote whose Mochi record declares one reads as a definite
`disabled` for the built-in pet (`instanceGate.parseMochiEnabled`), so the pet shows
this computer's Mochi. The built-in record declares no block, so neither answer occurs
until a record that declares one replaces it.

## Adoption

The wheel pins Mochi for adoption (`apps/adoption-pins.json`; app-kit-platform §35,
"Mochi is adopted onto its own repository"): at a restart a host whose record is
builtin-owned moves onto `KiroCrewCaptain/kirocrew-app-mochi`, keeping `data/`, the
approved grants and `enabled`. The pin needs App Kit level 28: the release reaches the
gateway only through the backend SDK and the app context (`ctx.mcp_inventory`,
`ctx.refresh_agents`, `ctx.skills_dir`, `serve_mcp_tools`, `neutralizeAmbient`), listed
in that repository's `PORTING.md`. The adopted record declares no `desktop` block, so on
every desktop shell `localMochiState` answers `enabled` or `disabled` as for the built-in
record, and the shell code in `website/electron/mochi/` keeps drawing the pet, the panel
and the shortcuts from the window pages under `website/src/apps/mochi/`, over the
adopted copy's routes (the deleted wheel copy's table, served by the gateway's route
registry). Both stay in this tree until the windows move onto the window host. A host
that has not adopted yet has no Mochi backend until STAGE fetches the pin and the next
restart applies it; meanwhile the app's routes answer 404 to the windows. A fix to the
app lands in its repository; a change to the windows here that needs a matching app
change names its `App repo:` line (PR Hygiene).

## Layout

| Path | What it is |
|---|---|
| `website/src/apps/mochi/{pet,panel,settings,avatar,snip}.html` | the five window pages the shell loads from `/app-windows/mochi/` |
| `website/src/apps/mochi/` | vendored renderer (`ChatPanel`, `WatchlistPanel`, `GalleryPanel`, `SettingsPanel`, pet overlay), the `mochiApi` seam and the shared modules the windows use (`api.ts`, `builtinPacks.ts`, `i18nKeys.ts`, `src/shared/`) |
| `website/electron/mochi/` | the Electron main-process shell (pet overlay windows, panel/settings/avatar windows, global shortcuts, multi-instance) |

### Chat panel files

`website/src/apps/mochi/src/renderer/ChatPanel.tsx` is the chat panel's one import
path: `ChatApp.tsx`, the capture harnesses and the specs import from it, and it
re-exports `PinnedSidePanel`, `Bubble`, `fixStreamingFences`, `parseApproval` and
`externalApprovalApproved` from the owners that define them. It keeps the panel
component (header, transcript, composer, slash commands, the send-failure line and
the context ring). Owners never import it, and nothing outside the panel's own
files, bar its specs, imports an owner.

| Owner | Holds |
|---|---|
| `ChatPanelPinnedFiles.tsx` | the pinned-files side panel (`PinnedSidePanel`) and its file chips |
| `ChatPanelMarkdown.tsx` | message markdown: the remark and rehype chains, the element overrides (inline file chips, local images) and the streaming renderer (`StreamingMarkdown`, `fixStreamingFences`) |
| `ChatPanelBubble.tsx` | one transcript message (`Bubble`): the approval card and its scoped-trust rows, `parseApproval`, `externalApprovalApproved` and the relative timestamp |

A row that the panel loads from the slot shows the time of the row's `ts`, and an
answer has Copy, in sight under the pointer or with keyboard focus. The row offers
no Edit: an edit names a row by its `ts`, which the panel doesn't keep. A message
sent since the panel opened offers one.

An answer is shown and copied without the agent's steering note, also while it
arrives (`extractSteeringAcks`; messaging.md, steering frames). The panel draws no
"Steered" chip, and an answer that is only a note is no row.

New work for a responsibility in the table goes to its owner; anything else starts
in `ChatPanel.tsx`. A fix ported from upstream Mochi's `ChatPanel.tsx` lands in
whichever of the four files holds that code. `ChatPanel.owners.test.tsx` pins the
owner set, the re-exports and the import direction.

## Load-bearing contracts

The desktop shell rate-limits repeated instance-resolution diagnostics per
outcome for one minute. Alternating unanswered and resolved polls do not flood
the log, while a confirmed target change (including a new port) logs immediately.

- **Reserved `mochi` chat slot.** The chat panel is backed by a dedicated core
  chat slot keyed `mochi`. It is the app's identity for streaming/approvals; do
  not repurpose it.
- **The app's own contracts live with it.** The owner loop, the behaviour queue, the
  watch list, the MCP reach policy (grants plus `neutralizeAmbient`), the redaction of
  agent-authored data at every browser sink and the owner gate on every mutating route
  are the app repository's, pinned by its own suites.

## Deliberate divergences (do NOT "fix" in an upstream sync)

- **The vendored `ChatPanel`/`panelBridge` are a deliberately owned fork, not a
  convergence-pending copy.** The product intentionally keeps Mochi's original
  chat surface rather than adopting the dashboard's `ChatEmbed`. Consequence,
  accepted: an approval-flow or widget-protocol change made in the dashboard
  chat must be ported to Mochi's panel too — the two surfaces are maintained in
  parallel on purpose. Do not replace `ChatPanel` with `ChatEmbed`.
- **The Electron main-process code under `website/electron/mochi/` is a
  first-party exception**, not a precedent that third-party builtins may ship
  main-process code. App Kit apps are renderer + backend only; Mochi's shell
  windows exist because it is a first-party desktop pet.

## Cross-platform

Pending dropped attachments display the basename of Windows drive and UNC
producer paths in the chip, tooltip and accessible labels. Display calculation
uses `pathBasename` (the shared separator-aware basename helper); the staged
attachment path stays unchanged for removal and send serialization. POSIX
filenames containing a literal backslash retain that character.

Shortcut hints resolve `CommandOrControl` for the current platform via
`website/src/apps/mochi/src/shared/shortcut.ts` (⌘ on macOS, `Ctrl` on
Windows/Linux) — the pet's Hide hint is the only recovery path once hidden, so a
wrong glyph there strands the user. The time in the same menu's quiet row is
written in the language of its words (`fmtDateFields`), not in the computer's
format. Route/pageUrl and window discovery are
generic App Kit mechanisms (`/app-windows/<app>/<name>.html`), carrying no
mochi-specific branching in core.
