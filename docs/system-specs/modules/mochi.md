# Mochi (builtin app)

A desktop pet companion: an always-on-top animated character plus a chat panel,
a watch list, an appearance gallery, and an autonomous "owner loop" that plans
moves/moods, checks watched items, and delivers notifications. The pet windows
render only in the Kiro Crew desktop (Electron) shell; the dashboard page is a
browser-visible status/watch/plan surface.

`defaultEnabled: false` and `platform.requiresDesktopApp: true` — it appears in
the App Store, is opt-in, and its window surfaces need the Electron shell.
`permissions`: `api`, `storage`, `events`, `cron`, `spawn`, `mcpInventory` and `desktopCapabilities`
(`screenCapture`, `localFiles`, `gatewayChoice`): the shell features its windows use
today (the snip surface, reveal-file and open-image, the instance switcher), declared so
they are disclosed and approved like any app's (app-kit-platform §35). Its own
main-process windows do not read that grant; they are the §9 exception until Mochi moves
onto the window host. It also declares `mcpInventory` (app-kit-platform §49), the MCP
server and tool names and the consent-checked probe its Settings > MCP panel needs, so the
app repository's copy may declare it at adoption; this wheel copy still reads
`mcp_discovery` directly until it is deleted. The reveal-file and open-image handlers run the shell's shared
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
its 300 s ceiling (`MOCHI_PET_RECONCILE_MAX_MS`). A borrowed session cookie is never aged out, and a
401/403 still re-resolves the credential. Crew Companion, the app window host and the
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
approved grants and `enabled`. The adopted record declares no `desktop` block, so on
every desktop shell `localMochiState` answers `enabled` or `disabled` as for the built-in
record, and the shell code in `website/electron/mochi/` keeps drawing the pet, the panel
and the shortcuts from the window pages under `website/src/apps/mochi/`, over the
adopted copy's routes (the wheel copy's table, served by the gateway's route registry).
Both stay in this tree until the windows move onto the window host. A fix to Mochi lands
in the app repository first; a change here needs its `App repo:` line (PR Hygiene).

## Layout

| Path | What it is |
|---|---|
| `src/kiro_crew/apps/builtins/mochi/app.json` | manifest (`backend.routes`, `backend.hooks`, top-level `mcpServers`, `ui.pages`, agents, permissions, `platform.requiresDesktopApp`) |
| `.../hooks.py` | **the owner loop** — `MochiRuntime`, the `on_startup`/`on_shutdown` lifecycle hooks, the poller/idle/watchlist callback bags, and the notify path |
| `.../queue_file.py`, `.../queue_poller.py` | the behaviour queue (planned moves/moods/reminders) + the poller that executes it — a **file-based scheduler that lives beside core `cron.py`**, not on top of it |
| `.../watchlist_file.py`, `.../watchlist_service.py` | watch items (add/cancel/remove/update), cross-process-locked RMW |
| `.../pinned_files_service.py`, `.../stats_service.py`, `.../idle_manager.py` | pinned-file tracking, companion stats, idle/presence |
| `.../notification_gate.py` | leading-edge notify gate (merge window, silent mode, critical bypass) |
| `.../agent_policy.py` | builds the per-agent MCP policy (grants + **neutralize**) |
| `.../soul_loader.py` | persona text + rendered agent prompt |
| `.../mcp_server.py` | the stdio `mochi:mochi` MCP server (get/update plan, perform_pet_action, watchlist, pins, read_mochi_file) |
| `.../redact.py` | shared credential/exfiltration-URL redactor for agent-authored data |
| `.../backend/routes.py` | the dashboard/panel HTTP surface (gated + validated) |
| `.../agents/mochi.json`, `.../agents/mochi-bg.json` | the two shipped agent specs (chat + background) |
| `.../agents/context/`, `.../agents/skills/` | the behaviour prompt + bundled skills |
| `website/src/apps/mochi/` | vendored renderer (`ChatPanel`, `WatchlistPanel`, `GalleryPanel`, `SettingsPanel`, pet overlay) + the `mochiApi` seam |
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
- **First `backend.hooks` lifecycle consumer.** Mochi is the first builtin to
  use the App Kit `on_startup`/`on_shutdown` lifecycle hooks. `on_startup` is
  **async** — it loads persisted stats/pins off the event loop via
  `asyncio.to_thread` (the lifecycle dispatcher awaits a coroutine-returning
  hook), so enabling/disabling Mochi never blocks gateway requests or heartbeats.
- **MCP neutralize policy.** `agent_policy.py` grants the app's own tools and
  **neutralizes every ungranted ambient MCP server** — including an unprobed one
  (empty tool list) — by handing the bridge a `disabled: true` server-level
  entry. Deferring the unprobed case would be a fail-open that leaks ambient
  access. The shipped agent templates carry **no `allowedTools`** (that would
  skip the PreToolUse gate); tools live in `tools` and are gated per call.
- **File-based scheduler beside `cron.py`.** The behaviour queue + poller are a
  separate, app-owned scheduler (moves/moods/reminders on `nextCheckAfter`), not
  a layer over core cron. The `update_watchlist` MCP schema must advertise every
  op the poller/prompts send (`add`/`cancel`/`update`/`remove`, plus
  `historyEntry`/`notified`/`nextCheckAfter`) or a watch-check write is rejected
  and the item re-spawns forever.
- **Agent-authored data is redacted at every browser sink.** notify/mood/
  watchlist/chat-push/pins all pass through `redact.redact_tree` (or
  `_redact_plan_tree`) before reaching the browser.
- **Mutating routes are owner-only for dashboard subjects.** Every POST/DELETE
  handler in `backend/routes.py` calls `_owner_denied` first: a caller with an
  empty or missing `app` claim must pass `require_owner_dashboard_request` or
  gets the shared 403 `owner_only`, before any body read or runtime use. An app
  token keeps the scope `token_auth` already granted it. GET routes are not
  owner-gated. Pinned by `test/test_mochi_owner_gate.py`.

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
wrong glyph there strands the user. Route/pageUrl and window discovery are
generic App Kit mechanisms (`/app-windows/<app>/<name>.html`), carrying no
mochi-specific branching in core.
