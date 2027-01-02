# Kiro Crew Desktop (Electron)

Desktop shell for the Kiro Crew web dashboard on macOS, Linux, and Windows. It
automatically starts `kirocrew gateway` and connects to `localhost:5476`.

## Quick Start

```bash
cd electron
npm install
npx electron .
```

The app will:

1. Reuse an existing gateway if one is already reachable and actually serving
   (`/api/ready` 200) — a gateway draining after `/api/shutdown` still answers
   `/api/live`, so it is not adopted at once (a remote tunnel skips this
   readiness check). The app waits for the draining gateway to release the
   port and then spawns fresh; quitting cancels the wait, an incumbent the app
   cannot verify ends the launch with an error, and a service that re-binds
   the port is checked again as a new holder. If the wait times out with the
   port still held, the app adopts the draining gateway anyway and leaves it to
   liveness recovery, which reconnects or spawns fresh once it has exited.
   Before reusing a same-family gateway on a packaged POSIX install, the app checks whether it is an older gateway it may
   replace: the port's sole listener, a plain local Kiro Crew gateway that
   holds this data folder's `gateway.lock`, with no service manager or
   supervisor loop behind it (whatever path it runs from, a separate CLI
   install included). It asks that
   gateway whether work is running. One that stays idle when asked to hold new
   turns, and proves that no cron run would be cut, is replaced with no
   dialog. One that is running work, or cannot say or prove it,
   gets one dialog with two choices: stop the work and update, or keep using
   the old version. The app never stops a gateway that may be running work
   without the user's choice. An older gateway from the current bundled
   backend path that it does not replace (service-managed, supervised, or
   holding no lock for this data folder) keeps the warning it always had:
   updated features may be unavailable, Continue or Quit, with instructions to
   stop the old gateway before reopening the app, and Stop and restart for a
   macOS orphan that nothing restarts. Any other older gateway it does not
   replace is reused as it is, with no dialog. Remote tunnels, unknown owners, same or newer versions, and Windows
   are outside this replacement. Details: `docs/build/desktop-app.md`
2. When nothing answers the first health check but the port is held by this
   app's own data-folder gateway (`gateway.lock` names its pid and that pid holds
   the lock) and it keeps failing for 15 seconds, offer Stop and restart or Quit
   (see [the desktop app guide](../../docs/build/desktop-app.md#how-the-app-finds-and-launches-the-backend))
3. Launch `kirocrew gateway` when needed
4. Show a loading screen while the backend boots. A live bundled backend gets an
   extended cold-start window on every platform; a child that actually exits
   still fails immediately with its launch-log cause.
5. Load the dashboard
6. On a first run, or on a locked LTS gateway, show the gateway's Kiro sign-in
   screen when Kiro Crew is not signed in. Outside a locked LTS gateway, an
   install that finished setup opens the dashboard even when signed out; sign in
   again from Settings → Kiro account.

The Electron shell uses the same gateway-hosted setup screen as every browser;
it has no separate installer or login runner. The screen signs Kiro Crew in to
Kiro, or says why the engine cannot start; kiro-cli is not needed. Remote tunnel
sessions check the remote gateway host.

A user who will only use crews on other machines can connect to one instead of
that setup: the screen's "Connect to a crew on another machine" link opens the
remote-crew form, and saving it stops the gateway this app started, saves the
crew for the launch port, turns "Run a local gateway" off and reconnects the
main window to the crew (`runtime/gateway/remote-switch.js`). The link appears only in the main window,
and only while the gateway on the port is one this app spawned and still runs.

Settings → About's Restart gateway restarts that same gateway through the app:
it stops the child with liveness recovery disarmed, respawns it and reconnects
the main window (`runtime/gateway/user-restart.js`). It does not use the
gateway's own `POST /api/restart`, whose in-place `os.execv` the supervisor
cannot follow: liveness reads a slow rebind as a wedge and kills it. On Windows,
where an exec starts a new process the app would not own, that restart ends the
gateway with exit code 80 and the app starts it again with the page left alone
(`RESTART_EXIT_CODE` in `gateway-supervisor.js`), unless an edition named a launcher for
restarts, which then starts the current version.
The page asks first with `GET /api/restart`, which restarts nothing, so running
work gets the same "Work is still running" dialog as every other restart.
The row appears only in the main window, connected to a gateway this app spawned.
Undo it with the failure dialog's Start Local Gateway or Settings → Developer.

The same restart runs on its own in one case: the main window shows the
gateway's "Dashboard HTML not found" page (an update pruned the files of the
running install), the gateway is one this app spawned, and the gateway's
`POST /api/restart/when-idle` answers idle as a read and then with `commit`,
never forced; while work runs it asks again on a capped backoff, and it restarts
at most once per incident (`runtime/gateway/fallback-restart.js`,
[decision](../../docs/decisions/2026-12-04-the-desktop-app-restarts-its-own-gateway-once-idle-when-its-window-shows-the-fallback-page.md)).

## Main-process owners

`main.js` is the composition root. Between them, `main.js` and `ipc-registrar.js`
require four lifecycle facades (the updater is composed from `ipc-registrar.js`),
and each facade composes cohesive owners under `runtime/<area>/`:

| Facade (what `main.js` and `ipc-registrar.js` require) | Runtime owners it composes | What stays in the facade |
|---|---|---|
| `gateway-supervisor.js` (`createGatewaySupervisor`) | `runtime/gateway/launch-preflight.js` (backend binary, bundle completeness, project dir, sandbox-profile advice, launchd `PATH`, relaunch target) · `port-holders.js` (lsof/ps/netstat probes, the macOS launchd job check that tells a service from an orphan, trusted Windows gateway commands, incumbent snapshot and exit wait, force-stop) · `family-takeover.js` (quitting the other release family's app, or stopping its gateway that outlived it) · `token-sources.js` (the local-secret mint and the SSH token fetch) · `remote-crew-prompt.js` (the Add / Edit Remote Crew form) · `home-lock.js` (whether a pid holds this data folder's `gateway.lock`, the CLI's pid-pinned stop, the CLI's stop of a gateway nothing restarts (a macOS orphan, or this home's older lock holder, pinned to its pid on Linux), the `gateway-pid` lock probe) · `holder-decision.js` (what a launch does about a gateway already on its port: adopt, wait out a drain, warn about an older bundled one, stop and restart an orphaned older one or a stuck one, refuse one it cannot attribute) · `successor-handoff.js` (restarting through a successor copy that must serve before this one exits, keeping the open connection windows for that copy to reopen, whether the failure dialog may offer Start Local Gateway, the `/api/health`, any-responder and `/api/ready` probes) · `failure-dialog.js` (the gateway-failure window and its installing auto-retry, the restart-required dialog, the reveal before the token prompt and both dialogs) · `shutdown.js` (the graceful and pre-update stops, the bounded and the wedge tree kills) · `reconnect.js` (the liveness recoveries that wait instead of killing: an external gateway, an adopted one) · `remote-switch.js` (first-run setup's switch to a crew on another machine: stop the gateway this app spawned, save the crew, turn the local gateway off, reconnect) · `respawn-owner.js` (the one respawn in flight that liveness recovery, the failure dialog's retries and a failed update install's recovery all join, and its hand-over to an update install) · `user-restart.js` (Settings → About's Restart gateway: stop the gateway this app spawned with liveness disarmed, respawn it, reconnect the main window to the page it was on) · `fallback-restart.js` (that restart, run on its own when the main window shows the gateway's fallback page, the gateway is this app's child and its idle check answers idle) | All gateway state (child, ownership, start failure, liveness monitor, update handoff) and the getters and setters owners reach it through, the spawn site and its environment, the port occupancy and identity probes every decision reads, the launch and connect flows and their failure wording, the liveness monitor, and the choice of recovery with the kill-and-respawn of its own child |
| `window-lifecycle.js` (`createWindowLifecycle`) | `runtime/window/chrome.js` (traffic lights, title-bar overlay, native theme, zoom, focus-mode chrome) · `prompts.js` (New Connection Window port prompt, Rename Window) · `session-security.js` (session permission policy, microphone and screen-recording recovery dialogs) · `linux-captions.js` (frameless Linux caption controls) · `browser-panels.js` (per-window native browser panels and their agent command channel) · `relaunch-windows.js` (the connection windows a relaunch reopens) | Window creation and state restore, the drag band, fullscreen handling, close-to-tray and every show path, the tray, the remote-host prompt, the menu, window-control admission, and the browser IPC routing |
| `auto-update.js` (`initAutoUpdate` and 18 policy exports) | `runtime/update/state-reporter.js` (channel, lane pair, lifecycle pushes, replayable info) · `feed-lane.js` (electron-updater discovery, download, staged install, and the download-time freshness gate that re-checks the feed before a click's download) · `linux-manifest.js` (composed by the feed lane: a Linux download is staged only when its bytes match a manifest signed by the pinned release key) · `appimage-disk.js` (composed by the feed lane: an AppImage update is on the disk before the restart is offered) · `freshness-gate.js` (composed by the feed lane: the check lifecycle (claim, settle, abandon) and `verifyStageIsLatest`, the pre-install verdict that reads the feed so only the newest build is installed) · `win-prepare.js`, `mac-prepare.js` + `mac-switch.py` (handed to the feed lane: a downloaded update is unpacked beside the running app, and the quit only exchanges the two versions) · `staging-hold.js` (composed by the feed lane: holds quits while Squirrel stages an update, then waits for Squirrel's own quit) · `managed-lane.js` (the marker-driven check, the arm click and the quit-time apply) · `managed-exec.js` (the hardened marker-command executor, shared by the lane and the start-time apply) · `update-arm.js` (the armed-update record in the app's store) · `armed-apply.js` + `startup-apply.js` (the apply of a leftover arm at the next app start, before the gateway spawns) · `install-splash.js` (the boot splash window shown while that apply's command runs; `main.js` composes it, as it does `runtime/update/gateway-probe.js`) · `gateway-arm.js` (best-effort client for the gateway's own armed record) · `policy-channel.js` (the release channel an LTS build must follow, or none) · `policy-source.js` (whether the security policy pins an update provider, read by `startup-apply.js`) | Channel and feed policy (`KNOWN_CHANNELS`, `channelHasLane`, `channelForVersion`, `buildFeedBase`, `manualDownloadUrl`), the update-policy flags, the `EXTERNALLY-MANAGED` marker reader and its caps, the narrowed marker-command `PATH`, the install-shape probes, and the gates that choose a lane |
| `crash-collector.js` (`armCrashCollector`, `collectCrashReports`, `crashNoticeSummary`) | `runtime/crash/ownership.js` · `artifact-parsers.js` · `candidates.js` · `persistence.js` · `scan.js` | The export surface and `crashNoticeSummary`, the one renderer-facing view |

Three rules keep this layout safe to change:

- Consumers require only the facades, except the update owners `main.js`
  (`gateway-probe.js`, `install-splash.js`), `ipc-registrar.js`
  (`policy-channel.js`, `update-arm.js`, `gateway-arm.js`, `overnight.js`) and
  `gateway-supervisor.js` (`overnight.js`, for the spawn environment) require directly,
  and `runtime/desktop-agent/index.js` and `runtime/permission-guide/index.js`, which
  `main.js` composes as each area's own facade (see [Desktop agent](#desktop-agent)
  and [Permission guide](#permission-guide)). Their export names, factory options,
  returned object shapes and module-scope constants are the contract. Many tests
  also read source text, so a pinned construct moves only together with its pin,
  and the pin reads the file that defines it: the facade for most, a runtime
  owner for a few (the managed lane's pinned shell, the browser panels' view
  wiring). Gateway-supervisor pins that hold over every site at once, and pins
  on code a `runtime/gateway/` owner defines, read those owners and then the
  facade as one text, named once per test in `SUPERVISOR_FILES`; an owner that
  takes more of the facade's code joins those lists.
- A runtime owner never requires Electron, the facade, or `fs`/`os`/`path`/
  `http`/`child_process` where its facade injects them, and never resolves a
  path from its own `__dirname`: the Electron directory (`loading.html`, the
  preload, icons, the baked marker) is always the facade's.
- Every file is listed individually in `package.json` `build.files` and
  required with a double-quoted, extensionless, file-explicit path
  (`require("./runtime/gateway/port-holders")`, `require("../../gateway-stop")`).
  `test/shell-contract.test.js` fails on a required file missing from the
  allowlist, and `test/packaging.test.js` on a single-quoted or template-literal
  relative require, which the scans cannot read, or on an owner no facade
  composes.

New main-process code goes to the runtime owner whose entry above names its
responsibility, not to the facade: a new lsof/ps/netstat or process-identity
probe goes to `runtime/gateway/port-holders.js`, a launch precondition to
`launch-preflight.js`, a new verdict about a gateway already on the port to
`holder-decision.js`, a new kind of stop to `shutdown.js`, a failure-dialog
control to `failure-dialog.js`, native window chrome to
`runtime/window/chrome.js`, an
update lane's step to `feed-lane.js` or `managed-lane.js` (a check-lifecycle or
pre-install-verdict rule to `freshness-gate.js`), and a crash-artifact
rule to its owner under `runtime/crash/`. A facade grows only in its "What stays
in the facade" column, and a responsibility no owner names gets a new file under
`runtime/<area>/` that its facade composes.

### App windows

A window or global shortcut an app needs is declared in its manifest `desktop`
block and served by `app-window-host.js` (rules in `app-window-host-rules.js`,
the page bridge in `app-window-preload.js`, the dashboard pages a window may
open in `app-window-route.js`, the one-avatar-across-displays drag
hand-off in `app-window-span.js`, placement beside an anchor in
`app-window-placement.js`); main.js composes it next to the companion surfaces,
with `dashboard-session.js` raising the dashboard on a session for a page that
asks. What a hosted page may ask beyond its own windows is the app's approved
`permissions.desktopCapabilities`, each with one implementation the shell's own
windows share: `capture-trust.js` (screen capture), `app-local-files.js` (reveal a
file, open an image) and `app-window-gateways.js` (which crew an app's windows show). A shell owner of a global shortcut (the summon hotkey,
`mochi/shortcuts.js`, the desktop agent's shortcut) records the chords it is configured for in
`shell-shortcut-reservations.js`, and the host never gives an app one of them, except an owner
that is an app's own shell code (`{ app: true }`) hands its chords to the host serving that app.
What the host keeps per app on this computer (the user's shortcut bindings) is `app-window-prefs.js`,
in its own `app-window-prefs.json` store. It names no app and runs no app code, and a new app never
gets a directory of its own here. `mochi/` predates it, shrinks as it moves
onto it, and stands down whenever its app's record is one the host serves
(`hostOwnsAppWindows`); `test/app-window-host-independence.test.js`
holds all three rules. Contract: `docs/system-specs/modules/app-kit-platform.md` §35.

### Desktop agent

`runtime/desktop-agent/` is the shell half of the Computer Use desktop agent: a
global shortcut that shows a small panel over the app in front, macOS only.
`index.js` composes the rest; `main.js` composes it after the IPC registrar,
re-checks it on every spawn, exit or switch the supervisor announces and again
each time the main window connects to that gateway (`onOwnGatewayServing`: a
spawn is announced before the child listens), and disposes it at `will-quit`.
It is offered only while this app runs the gateway it spawned
(`ownsSpawnedGateway` in `computer-use-grant.js`) and that gateway says the Ask
Kiro Crew feature preview is on (`run-stop.js` `previewOn`; off by default, and
unread is off, and a turned-on agent has it read again every 30 s, sooner after no
answer), and nothing is registered until setup turns it on. The stored
settings stay while the preview is off. Turning it off or clearing its chord applies whoever
runs the gateway, so a reserved chord can always be given back.

- `hotkey.js`: the shortcut, reserved under `shell:desktop-agent` in
  `shell-shortcut-reservations.js`. Registered only while `desktopAgent.enabled`
  is true and `desktopAgent.hotkey` names a chord; refused as `reserved` when
  another owner reserves the chord, and as `unavailable` when `globalShortcut`
  cannot take it; released on disable, on a change, when the gateway is no longer
  this app's, and at quit.
- `panel-window.js`: a `type: "panel"` window, content-protected, always on top
  and on every Space, its orb at the top center of the display under the
  pointer, shown with `showInactive()`. Kiro Crew keeps its Dock tile, and
  stays the active app, while the panel shows and after it hides: the panel's
  `setVisibleOnAllWorkspaces` call passes `skipTransformProcessType`, because
  without it Electron turns the app into an accessory, which takes the tile out
  of the Dock and hands activation to the next app (`app-window-host.js` passes
  it too). A shortcut press
  or the tray's Ask with nothing live also calls `focus()`, so typing reaches
  the panel; a panel-type window takes
  key without activating the app (a click in the panel does activate it, and
  `front-return.js` gives the front back as the panel hides, and keeps the app's
  other windows from taking the keys meanwhile). It loads the dashboard's `/desktop-agent`
  route on the dashboard's own session, signed in as the dashboard window is,
  and is created on first use and reused. It hides when the agent is turned off
  or the gateway stops being this app's, except during a run, whose Stop stays
  on screen until the run ends. Every hide, whatever made it (macOS included),
  reaches the owner through the window's own `hide` event, which sends the
  panel `desktop-agent:panel-hidden`, never kept for a later document, so the
  panel ends its listening; a screen lock, which leaves the window on screen,
  and a panel that reports listening while its window is hidden or the screen
  is locked are told the same. Its `show` event, a display change that
  places it again and an unlock send
  `desktop-agent:panel-shown`, on which a card's buttons wait their half second
  again and an ending counts as seen. Either notice of a hide drops a press still waiting for
  the panel's document to load, and behind a locked screen a press or the
  tray's Ask starts nothing (a press during a run still stops it). The local-dashboard gate admits its sender through
  `ipcRegistrar.admitLocalSurface`, and its mic requests never raise the macOS
  prompt (`mayAskForMic`). The window is frameless and transparent, with no
  vibrancy and the window's own shadow, redrawn after each fit, for the page's
  round shapes (`roundedCorners: false`). Clicks on its clear corners go to the
  app under it while the page says that the pointer is over one
  (`desktop-agent:pass-clicks`). The page
  draws the icon, the input pill, the run's mark or the opened island in the theme's
  tokens, as one surface that changes shape between them, and the window takes
  its size. The page reports it over the `desktop-agent:panel-size` invoke
  (`{width, height, icon}`, CSS pixels, `icon` the size it draws the icon at), which answers `true` once the window has
  taken it, or the room the page has when its display holds less: the page asks for room before its surface grows and for less once
  it has shrunk. `clampPanelSize` ignores anything but two finite numbers and
  clamps the width to 36 to 584 and the height to 36 to 360, rounded up; the
  first size is the orb, as large as the person made it. The page has the dashboard's
  zoom, so the window takes that size in points at the page's zoom. A fit keeps the window's
  top-left corner, the orb's spot from `panel-placement.js`, while the orb keeps its size, so a face grows
  right and down, and never animates the window. The preload says so with the
  literal `desktopAgentAPI.pinsPanelOrigin: true`, and the page pins its frame
  at the left edge only when it sees it, so a new page in an older shell, whose
  window keeps its top center, stays centered; a size the window already
  has still redraws the shadow, as the surface may have changed shape inside
  it. The size is kept across a hide, so the panel shows again at the size it
  last had. A display added, removed or changed (`screen` `display-added`,
  `display-removed`, `display-metrics-changed`) while the panel shows places it
  again on its display while that display is there, and on the display under
  the pointer once it is gone.
- `panel-placement.js`: where the panel's orb goes on a display, pure. The
  window's left edge is the display's center (`bounds`, where a notch's camera
  housing is) minus half the orb, 8 pt inside the work area's sides; its top is
  8 pt under the menu bar. The menu bar's height is the one shown now, kept by
  display id (`rememberInset`) for when the menu bar hides, and 38 pt on a
  built-in display or 25 pt on another one never seen with its menu bar.
- `tray-items.js`: "Ask Kiro Crew", with the shortcut beside it, while the agent
  is offered and on, and "Stop" while a run is live and this app runs its
  gateway, the agent or its preview turned off or its panel gone included, placed by the owner-agnostic
  `extraItems` of `close-hide-notice.js` `trayMenuTemplate`. Stop, like the
  shortcut pressed during a run (the second press while only sub-agents work: the
  first opens the field), is the shell's stop: the shell stops the run at
  the gateway itself, so a hung or reloading panel cannot swallow it, and tells
  an open panel (`desktop-agent:shell-stop`) so it ends its own listening and
  sends. The panel sends no stop of its own for it, so one press is one stop
  request.
- `tray-face.js`: the menu bar item's face, macOS only. The panel reports one of `rest`, `done`, `notdone`, `needs` (a card waits) and `mic` (the panel listens)
  with its state (a live run shows its ring on the panel, which stays on screen, so it
  has no face of its own),
  and the owner puts the template image `agent-<face>Template.png` (with its
  `@2x`, beside `main.js`) and a tooltip that names the face on the item. Each
  face is the crew mark with one badge in place of its top-right head; `rest`
  is `trayTemplate.png` itself. The image changes only when the face or the
  tray object does; an image that did not load changes nothing and counts as
  not shown, so it is tried again. The owner puts the face on again each time the tray
  rebuilds its menu, so an icon turned off and on gets it back. While the
  agent cannot show the panel and nothing is live the face is `rest`, and
  while a lost panel's run waits for the shell's stop it is `rest` too.
- `run-stop.js`: the shell's own stop. `POST /api/computer-use/desktop-agent/stop`,
  then, when that fails, `GET /api/computer-use/desktop-agent`, each signed in
  with a token `mintLocalToken` mints for that one request, sent as `?token=` to
  the gateway's own origin with a 5 s timeout; it never rejects and never logs
  the token. Only a run state of `idle` or `stopped` counts as not going. When
  the panel's document goes away during a run (its renderer died, it closed, its
  main frame navigated) the shell stops the run this way and keeps Stop in the
  tray until the stop answered or the read says the run is not going; a stop
  that could not answer is tried again by the tray's Stop and once this app
  serves its gateway again. A newer panel that reports takes the run's state
  back. Quit during a run sends the stop, unless the shell's stop is already
  out, and does not wait for it.
- `ipc.js`: every `desktop-agent:*` channel behind `assertLocalDashboard`, top
  document only. An invoke never rejects; the panel's own calls (its state, its
  hide, its mic claim, `desktop-agent:panel-size`) count only from the panel, in
  arrival order. The state's `tray` is a face from `tray-face.js`'s closed
  list; a missing or unknown one reads as `rest`. A size passes on its
  `width` and `height` alone, and anything else, or a size from anyone but the
  panel, answers `false`. Sizes coalesce:
  while one from the panel's top document waits for its turn, a newer one takes
  its place and the older answers `false`, so a burst costs one resize.
- `mic-owner.js`: which renderer holds the mic, each watched for going away
  once. A claim sends `desktop-agent:stop-other-voice` to every other dashboard
  document. The setup step asks macOS only right after a real click
  (`watchRealInput` in `computer-use-grant.js`, shared with the grant asks).
- `ask-app.js` and `native/ask-app/`: the Ask app, which no build ships now
  ([desktop-app](../../docs/build/desktop-app.md)), a small launcher nested at
  `Contents/Applications/Ask <display name>.app` that shows the panel. It opens
  `kirocrew://ask` at the app it sits in, and `deep-link-handler.js` hands that
  to the owner's `ask()`, which shows the panel as the tray's Ask does but sends
  `desktop-agent:summon`, which the panel answers by focusing its field, never
  by listening, sending or stopping, since any program can open the link; when
  the panel may not show, the link opens Settings > Computer Use, or the Ask
  Kiro Crew switch in Feature Previews while that is off (`previewOff()`).
  Quitting the
  Ask app opens `kirocrew://ask/quit` at the app it sits in while that app runs,
  and the handler hands it to the owner's `askAppQuit()`: the panel's document
  hears `desktop-agent:panel-hidden` and ends its listening, and nothing else
  changes. A launch that an `ask` link started (the link arrives
  before `ready`) builds the main window hidden, unless a Dock click, a
  relaunch (`noteShowRequest`) or a bare `kirocrew://` came before the window
  existed, loads the
  dashboard into it without showing it, saves no window state and brings back
  no connection window a relaunch left until it has shown, and holds the link
  until the owner has read whether it is offered (`desktopAgentReady`).
  Settings' Open sends
  `desktop-agent:open-ask-app`, and the owner opens, with `shell.openPath`, the
  one `.app` in its own bundle's `Contents/Applications`, the rule both signing
  lanes use, so the name staging gave it is never computed.

Settings are electron-store `desktopAgent.enabled` (default false) and
`desktopAgent.hotkey` (default empty; setup suggests
`CommandOrControl+Shift+Space`), and `desktopAgent.iconSize`, how large the person made
the panel's icon by its grip (36 to 224; anything else, or nothing, is 112). The panel's
page reads it before it draws (`desktop-agent:icon-size`, synchronous) and keeps a new one
(`desktop-agent:keep-icon-size`).

### Permission guide

Computer Use needs two macOS grants, Accessibility and Screen Recording. The
setup card's Allow calls `computer-use:ask-grant` (`computer-use-grant.js`),
which asks macOS only right after a real click in that window, only for a
gateway this app spawned and still serves, and at most once per grant per run:
Accessibility through `isTrustedAccessibilityClient(true)`, Screen Recording
through one `desktopCapturer.getSources` call for screens at a zero thumbnail
size, whose result is dropped unread. After that ask, now or earlier in the
run, it opens the grant's Privacy & Security pane (the two URLs
`external-scheme.js` allows) and shows the guide. `computer-use:grant-state`
answers the card's rows from this app's own readings, which never prompt:
`granted`, `missing`, `unknown`, or `restart` for Screen Recording turned on
after a reading in this run said otherwise, which macOS applies only to a new
process. The card reads them on mount, on window focus, on each summon of the
panel and on `computer-use:grant-changed`, never on a timer: each reading runs
the local-dashboard check. The panel's links open only web pages and the same
two panes, from the one list in `external-scheme.js`.

`runtime/permission-guide/` is the guide: a small window under System
Settings' window that names the grant, says to turn on this app's switch in that
grant's list, and holds this app's tile, for the person to drag into that list
when it does not show the app. `index.js` composes the rest; `main.js` composes it once and disposes it
at `will-quit`. It shows only on macOS, and only when a `.app` holds this
process.

- `guide-window.js`: a `type: "panel"` window, frameless and transparent, at the
  floating level, shown with `showInactive()` so System Settings keeps focus.
  It takes clicks and the drag but never the keyboard (`focusable: false`), so
  the password macOS asks for after the drop goes to its own window.
  Its title stays "Kiro Crew". It loads the dashboard's `/desktop-agent/guide`
  route signed in as the desktop agent's panel is, admitted through
  `ipcRegistrar.admitLocalSurface`; its links open nothing and its top frame
  stays on the dashboard's origin. One guide shows at a time: a second Allow
  closes the first and opens its own.
- `session.js`: where it sits and when it closes. It reads System Settings'
  frame from `GET /api/computer-use/desktop-agent/settings-window` every 250 ms
  through the window's own session (1 s timeout), and this app's readings of
  both grants every 500 ms; each change goes to the page whose Allow showed the
  guide as `computer-use:grant-changed`. With no frame in the first 3 s it shows
  at the bottom center of the display under the pointer. It closes once the
  grant reads granted (or Restart for Screen Recording), once the gateway has
  answered no window for a second after one was seen, on its close button, or
  after ten minutes, and never reopens by itself. A read the gateway did not
  answer (a 503, a timeout) counts toward no close.
- `placement.js`: under the window, centered under its app list, or inside its
  bottom margin when the display has no room below; always on the work area.
- `ipc.js`: `permission-guide:tile` (the bundle's name and Finder icon),
  `permission-guide:drag` and `permission-guide:close`, which take no argument,
  and `permission-guide:handoff`, each from the guide's top document only.
  `:handoff` carries the prompts the guide's "Ask the agent" staged, 1 to 8
  non-empty strings of at most 64 KiB; `index.js` sends them with a request id
  to the main window's view as `permission-guide:stage-handoff`, only while that
  view shows the dashboard's origin, and shows and focuses the main window. Its
  preload takes the request up first on `permission-guide:handoff-take`, which
  main grants once, within `HANDOFF_TAKE_UP_MS`, while no newer one replaced it.
  From the take on, no deadline runs: that dashboard asks its page to be left
  with the staging as the continuation, which never refuses, so a page whose
  discard dialog answers later stages them once the person discards, however
  long that takes; it stages them in a fresh chat and sends nothing, and its
  preload answers on `permission-guide:handoff-answer` whether it staged them.
  Both channels answer that view's top document only. The guide closes only on
  that yes; a no, a take-up that does not come, or that view loading another
  document, going away or ending leaves it with its notice. A newer hand-off
  before the take replaces the waiting one, which is answered no; one while a
  hand-off is taken is answered no and sent nowhere. The guide's own window
  never loads the chat. The icon is a Quick Look thumbnail
  (`nativeImage.createThumbnailFromPath`), else the `normal` file icon, else
  the icon the app ships; never `app.getFileIcon` at `large`, which aborts the
  process on macOS. The drag is main's own `webContents.startDrag` of the
  `.app` that holds `app.getPath("exe")` with that icon; the page names no
  file.

Nothing here clicks, types or toggles in System Settings, or reads or writes
the TCC database. The frame read is the gateway's, and it reads System
Settings' window bounds, layer and owner pid only.

## Install as macOS App

Build a native `.app` bundle and install to `/Applications`:

```bash
cd electron
npm install
npx electron-builder --mac --dir
APP_DIR=$([ "$(uname -m)" = "arm64" ] && echo "dist/mac-arm64" || echo "dist/mac")
sudo rm -rf /Applications/KiroCrew.app
sudo cp -R "$APP_DIR/KiroCrew.app" /Applications/KiroCrew.app
```

Launch via Spotlight (Cmd+Space → "KiroCrew"), Dock, or `open /Applications/KiroCrew.app`.
Right-click the Dock icon → Options → Keep in Dock to pin it.

## Build `.dmg`

```bash
npm run dist
```

Output goes to `electron/dist/`. The DMG opens to a branded 660×420 logical-size
drag-to-Applications layout on a flat light-purple ground carrying the opening
animation's white ghost cast, with one chevron pointing from the app to
`/Applications`.
Its background is a multi-resolution TIFF with 1× and Retina 2× representations.
The release workflow uses this Electron-built DMG as a layout template, removes
its unsigned app, and inserts the signed/stapled app before the DMG itself is
signed and notarized. That keeps local previews and shipped downloads aligned.

## Build Windows Installer (NSIS)

The Windows desktop build is wired end to end: `package.json` declares an
`nsis` target under `build.win`, and `packaging/build-desktop.sh` has a full
Windows branch. Run it from Git Bash (or MSYS/Cygwin — the script normalizes
those to `windows`) at the repo root:

```bash
bash packaging/build-desktop.sh
```

Notes:

- **The build must run natively on Windows**, not cross-built from macOS or
  Linux: the script provisions a Windows python-build-standalone interpreter
  via `uv` and executes its `python.exe` to install and verify the bundled
  backend, then runs `electron-builder --win` to produce the NSIS installer.
- **Signing is optional for a local build.** The `signtoolOptions.sign` hook
  (`scripts/sign-windows.js`) skips cleanly when none of the
  `WINDOWS_SIGNING_*` environment variables are set, so a credential-less
  build produces a working unsigned installer. (Setting only some of the five
  variables is treated as a misconfiguration and fails the build.)
- The result is an assisted (non-one-click, per-user) NSIS installer,
  `KiroCrew Setup <version>.exe` (nightly builds:
  `KiroCrew Nightly Setup <version>.exe`), in `website/electron/dist/`.
- The pinned electron-builder NSIS template is patched during `npm install`
  (`scripts/patch-nsis-template.js`): an installer that defines
  `customReplaceInstall` replaces an installed version its own way instead of
  running the old uninstaller first. Ours is `build/installer-switch.nsh`: unpack
  beside the old version, write every file to the disk, end the old version's programs,
  rename the two. An app that a person
  opened while an update unpacks is not ended: the next quit renames. `scripts/payload-files.js`
  writes the number of packed files, which the installer compares with what it
  unpacked, because its unpacker reports no error on a full disk. Below the number it
  names the archives of the Python modules and of botocore's service descriptions, their
  indexes and what reads them, none of which may be missing. A build that lacks one stops.
- Most Python modules of the Windows backend lie in two archives, and so do botocore's
  service descriptions: every single file costs an install and an update time
  ([desktop-app](../../docs/build/desktop-app.md)).
- The Windows backend ships hash-based (unchecked)
  bytecode for the measured gateway import closure and the MCP stub's, so first launch consumes
  build-time caches rather than generating thousands of files under Defender.
  Unchecked rather than checked so the loader does not also re-read and re-hash
  every `.py` it imports, which cost a median 12.5 s per cold boot; macOS's
  caches (its own traced closure, plus the standard library and `kiro_crew`
  whole) are checked-hash.
- The native welcome/finish sidebar and the header used on intermediate pages
  carry the Kiro Crew logo and ghost artwork. The standard NSIS controls and
  localized instructions remain native. Page boundaries use a short Win32
  alpha-blended cross-fade that follows the system client-area animation setting;
  extraction itself stays on the native progress page without timer-driven art.
- A fresh install's native Finish page offers to launch the app; it names no
  Kiro CLI prerequisite, since the default agent runs the KAS engine the app
  carries. Updates end without it, and the installer opens the app: in front after a
  restart, behind the other windows after a plain quit.

See `../../docs/guides/windows-install.md` for the CI-built installer and the
current Windows support status.

## Updating

After pulling new code and rebuilding (`npm run build`):

```bash
# Rebuild and reinstall the desktop app
cd electron && npx electron-builder --mac --dir
APP_DIR=$([ "$(uname -m)" = "arm64" ] && echo "dist/mac-arm64" || echo "dist/mac")
sudo rm -rf /Applications/KiroCrew.app
sudo cp -R "$APP_DIR/KiroCrew.app" /Applications/KiroCrew.app

# Restart the gateway (service-aware)
kirocrew restart
```

## Uninstall

```bash
# Remove the desktop app
sudo rm -rf /Applications/KiroCrew.app

# Stop and remove the managed gateway service, if installed
kirocrew service uninstall
```

## Remote Tunnel Mode (Headless CDE)

If the gateway runs on a remote dev desktop (the recommended setup per
`../../docs/guides/remote-and-mobile.md`), the app can fetch tokens automatically
via SSH instead of minting one from the local listener secret (see Token flow
below).

### Prerequisites

1. An SSH tunnel forwarding the remote gateway port to localhost. Either tick
   **Keep an SSH tunnel to this crew open** for the app's launch port (in the
   Add/Edit Remote Crew form the "no gateway is answering" dialog opens, or in
   Set Remote Host… on that window, below), and the app opens and maintains it;
   saving either form applies the choice at once, except while a gateway this
   app started holds that port: then quit the app and open it again. Or run your own:
   `kirocrew doctor`, in an ssh session on the remote host, prints the command for it.
   Or use a macOS LaunchAgent (see `../../docs/guides/assets/`).

2. `kirocrew` installed on the remote host. The default auto-discovers across common
   install layouts — no configuration needed unless you installed somewhere unusual.

### Configure

Remote host settings are **per-port** — each window can have its own remote host
(or none, for local gateways). Focus the window you want to configure, then use
**Connection → Set Remote Host…** (on macOS, also the title-bar right-click menu):

1. The modal shows which port it's configuring (e.g. "Remote host for :5476")
2. Enter your remote host's hostname or SSH config alias (e.g. `myhost.example.com` or `clouddesk`)
3. Leave the binary path at the default unless you installed kirocrew somewhere
   unusual. The default tries, in order:
   - `~/.toolbox/bin/kirocrew` (toolbox install — recommended)
   - `~/.local/bin/kirocrew` (install.sh / source install)
   - `~/.kirocrew-app/.venv/bin/kirocrew` (one-liner installer venv)
4. Optionally set a **Remote port** if the gateway port on the remote host differs
   from the window's local port (default: same as the window's port)
5. Optionally set a **Remote PATH** if kirocrew needs additional directories
   (default: `~/.toolbox/bin:/usr/bin:/bin`)
6. **Keep an SSH tunnel to this crew open** (macOS and Linux) starts ticked for
   a crew being added, here and in the "no gateway is answering" dialog's form.
   The checkbox appears only for the port the app launched on, and never on
   Windows; another window's form carries its stored choice over unchanged.
   The app then runs `kirocrew desktop tunnel`, which holds the forward from the
   window's port to the crew's with the same supervisor and backoff Remote Crew uses
   inside a gateway. A dropped forward is rebuilt on its own, and waking the
   machine from sleep rebuilds it at once. Leave it unticked if something else
   (your own ssh, a VPN, `kubectl port-forward`) already carries that port: the
   app never takes a port over that answers or that something listens on. With
   the local gateway off, a crew saved unticked whose port nothing answers or
   listens on at launch still gets the forward for that launch, so it keeps
   working with nothing to edit (`tunnel-keeper.js`, `startForUnansweredPort`).
   Saving this form unticked ends that forward. Routing and identity come
   from your `~/.ssh/config`, and ssh runs non-interactively, so the host must
   authenticate without a prompt. The same keeper also forwards the port of
   each Remote Crew pane that crew's dashboard shows, with the same number on
   both ends: the crew's gateway reaches its own crews over forwards on ITS
   machine, so a pane's port answers on yours only once the app carries it.
   A pane loads once its forward has been tried, and a port no window shows
   any more is dropped.
7. Click Save. Leave hostname empty to clear (use local token for that port). On a
   scheme-default port (`:80` / `:443`) that still resolves to a remote host, the
   Clear is refused so the record cannot be dropped from under a live tunnel: reopen
   the crew on a selectable port and clear it there.

**Multi-instance example:**
- Window 1 on `:5476` — local gateway, no remote host needed
- Window 2 on `:7778` — SSH tunnel to another host, remote host configured

The app will SSH into the configured remote host and run `kirocrew token` on
each launch to get a fresh JWT — no manual paste required.

### Token flow (per window)

```
1. Read `<data home>/run/gateway-<port>-<bind address>.secret` (`:` written as `_`)
   for every loopback family the window's host can reach: v4 (`127.0.0.1`,
   `0.0.0.0`) and v6 (`::1`, `::`). A literal host (`127.0.0.1` / `[::1]`) needs
   its own family; `localhost` / `kirocrew.localhost` (the default backend URL is
   `http://localhost:<port>`) need BOTH, carrying the same secret (one gateway
   generation). Then call `/api/token/local` on that port. A missing family, or
   families covered by different secrets, means refuse, not fall back: the
   home-wide `.local_secret` is not consulted here.
2. If remote host configured for this port:
   SSH: sh -c 'export PATH="<remotePath>" KIROCREW_PORT=<port>; <bin> token'
3. Fallback: show manual token prompt
```

A token from step 1 or 2, or one pasted into the step 3 prompt, is sent once,
on a `GET` for the same page with `?token=…` made through the window's own
session, whose response sets the session cookie. The dashboard then loads with
no token in its address, so the page address Chromium writes beside every
console line in `chromium.log` carries no credential (`loadDashboardWithToken`
in `token-retry.js`).

When the session lapses while the page is open and its silent refresh cannot
recover it, the main dashboard window asks the app once, through
`window.desktopSignInAPI.signInAgain()`, before it shows the paste banner. The
app mints with step 1 and exchanges the token on `/api/auth/me` in the window's
own session, without reloading the page (`sign-in-again.js`). It asks once per
expiry: a later 403 shows the banner until a request succeeds again or the
banner is dismissed. The bridge takes no argument, answers
only `{ tokenAccepted, ownerOk }`, runs behind the local-dashboard gate and is
absent in windows on another machine's gateway, which keep the paste path.

### Menus

| Location | Item | Action |
|----------|------|--------|
| Connection menu (macOS) | New Window (⌘⇧N) | Open another dashboard window with a new blank session on the existing local gateway |
| Connection menu / macOS title-bar right-click | New Connection Window… | Open a dashboard window for another gateway port |
| Connection menu / macOS title-bar right-click | Rename Window… | Name the **focused window** |
| Connection menu / macOS title-bar right-click | Set Remote Host… | Configure hostname for the **focused window's** port |
| Connection menu / macOS title-bar right-click | Refresh Token (⌘⌥T on macOS, Ctrl+Alt+Shift+T on Windows/Linux) | Fetch a fresh token for the **focused window** |
| Connection menu / tray | Open Config File | Open `config.json` in default editor |
| Window menu (macOS) | Close Window (⌘⇧W) | Close the **focused window**; ⌘W stays "close session" |

### Window naming

Windows default to `[:port]`. You can set a **default name** per port via
**Rename Window… → ☑ Set as default name for :port windows**. New windows on that
port will use it automatically. Names are stored in `remoteHosts[port].defaultName`.

### Config file

Settings are persisted via `electron-store`. On macOS the file is
`~/Library/Application Support/KiroCrew/config.json`; on Linux and Windows, use
**Open Config File** to reveal the platform-specific application-data path:

```json
{
  "remoteHosts": {
    "5476": {
      "host": "myhost.example.com",
      "binPath": "~/.toolbox/bin/kirocrew",
      "remotePort": "",
      "remotePath": "",
      "defaultName": "Cloud"
    }
  },
  "sshTimeoutMs": 20000
}
```

Open via **Connection → Open Config File** or the tray menu.

Outside Windows, `config.json` and Mochi's `mochi-machine.json` beside it
are owner-only (`0600`). Every save writes that mode (`configFileMode` on both
stores; electron-store's own default is `0666`), and each launch tightens a
file that any group or other permission bit can reach back to `0600`
(`store-file-mode.js`). A mode with no group or other bit, such as `0400`, is
left as the user set it.

### Troubleshooting

| Issue | Fix |
|-------|-----|
| "SSH token fetch failed" | Check `ssh -o BatchMode=yes YOUR_HOST true` works from Terminal: the fetch runs ssh non-interactively (`-n`, `BatchMode=yes`), so the host must authenticate without a prompt |
| "ssh client not found: …" | Install the OpenSSH client. The app takes ssh only from the system directories (`/usr/bin`, `/bin`, `/usr/sbin`, `/sbin`, `/run/current-system/sw/bin`; on Windows the in-box `System32\OpenSSH\ssh.exe`), never from `PATH` |
| "ssh YOUR_HOST timed out after N s" | Raise `sshTimeoutMs` in the config file; ssh's `ConnectTimeout` is sized from it |
| "kirocrew binary not found in any of …" | Install Kiro Crew through a [supported install path](../../docs/guides/install.md#install-paths), or set a custom path |
| "command not found: kiro-cli" | Set Remote PATH to include `~/.toolbox/bin` (default does this) |
| "command not found: dirname" | Remote PATH missing `/usr/bin` — reset to default or add it |
| Token fetched but 403 | Restart the remote gateway — `ssh host kirocrew restart` |
| Wrong window refreshed | Focus the target window first (use the Connection menu, not the tray) |

## Notes

- On macOS, **Connection → New Window** (⌘⇧N) opens an independent
  dashboard window and creates a blank session. It shares the running local
  gateway and authentication origin, but does not copy the current session,
  project, draft, or context.
- Closing the window hides it and keeps the app running, reachable from the tray
  icon, the Dock on macOS, or a relaunch. The first time this happens a system
  notification says so and names the setting below; clicking it opens that
  setting. It is shown once: the `closeHideNoticeShown` key is written when the
  system reports the notification shown (on Linux, once it is sent; at once where
  notifications are unsupported), so one the
  system dropped comes back on the next launch (`close-hide-notice.js`). Right-click the tray icon and choose
  **Quit Kiro Crew** (**Quit Kiro Crew and Stop Background Sessions** while the app runs
  a gateway it started), or press Cmd+Q / Ctrl+Q, to quit. To make the close button quit instead,
  turn off **Keep running in the background after closing the window** in Settings → General →
  Desktop app. The row appears in the main window only, local or remote
  gateway alike, because it controls that window's close button (connection
  windows always just close).
  The choice is the `closeAction` key (`"background"` or `"quit"`) in this
  app's config file, read on every close (`close-action.js`). Quitting this way
  takes the same path as the Quit menu item: a gateway the app started stops,
  and a gateway it connected to keeps running. The app waits for that stop
  before it exits (`quit-hold.js`): on Windows the app's exit would otherwise
  end the gateway mid-shutdown and leave its app backends and ssh forwarders
  running.
- The tray icon (the menu bar icon on macOS) shows by default. Turn off
  **Show tray icon** in the same section to remove it. On Windows and Linux the
  icon is how a window the close button hid comes back, so the switch is locked
  on while **Keep running in the background after closing the window** is on,
  and the icon returns whenever that is turned back on. The choice is the
  `showTrayIcon` key in this app's config file; only `false` hides the icon
  (`tray-icon.js`), and the icon appears or disappears as soon as either
  setting changes.
- **Minimize to tray** (off by default, Windows and Linux) makes minimizing
  hide the window to the tray instead of the taskbar; click the tray icon to
  bring it back. It is offered on Windows, and on Linux only when the desktop
  has a tray (a StatusNotifier host on the session bus, asked with the
  `dbus-send` in a fixed system directory, never one found on `PATH`; GNOME
  has none without an extension). It stays off while
  **Show tray icon** is off. The choice is the `minimizeToTray` key; only
  `true` turns it on (`minimize-to-tray.js`).
- **Hide pets from screen capture** (on by default, macOS and Windows) keeps
  Mochi's pet overlay, and every app's `overlay` window
  (`app-window-host.js`, which draws Crew Companion's avatar), out of
  screenshots, recordings and screen sharing. Some macOS display setups do not
  draw such a window at all; turning the switch off shows the pet there, on the
  overlays already open and on every later one. Windows that are never shown
  (the companion's hidden notification window, an app's `background` page)
  stay protected either way. The choice is the `petContentProtection` key; only
  `false` turns it off (`pet-content-protection.js`).
- **GPU rendering.** Hardware acceleration is on by default, except in a
  Windows RDP session (`SESSIONNAME` starting with `RDP-`), where it starts
  off. The decision, first match wins (`disable-gpu.js`):
  `KIROCREW_DISABLE_GPU=0` (or `false`/`no`/`off`) or `--enable-gpu` keeps it
  on, including over RDP; `KIROCREW_DISABLE_GPU=1` or `--disable-gpu` turns it
  off for a launch; otherwise an RDP session turns it off; otherwise it stays
  on. On Windows, if the GPU process dies before the dashboard
  has loaded, the app relaunches itself once with software rendering
  (`--in-process-gpu --use-angle=swiftshader`, never `--no-sandbox`) and keeps
  that setting for the current app version under `gpuSoftwareFallback` in
  `config.json`; a new version tries hardware rendering again once
  (`gpu-crash-fallback.js`). The software-mode boot drops the opt-in's
  `--disable-software-rasterizer` so `KIROCREW_DISABLE_GPU=1` cannot veto
  SwiftShader. Remove the key to retry hardware rendering sooner.
- **Dead renderer.** When the dashboard's renderer process dies, the app
  reloads it up to three times a minute (`renderer-recovery.js`). When that
  budget is spent, a native error dialog says so and offers Try again or Quit
  (`renderer-exhausted-notice.js`); native because no renderer is left to
  draw an error page. On Windows, when the renderer exited with
  `0x80000003` before any dashboard document had loaded, the dialog's heading
  names the cause ("Security software is blocking Kiro Crew's window.") and it
  explains that Chromium's sandboxed child processes are being blocked on
  the device, names the supported fix (a process exclusion for the
  executable in the software that blocks them) and opens the Windows guide,
  then asks again (same buttons, Try again now the default) so the user is
  never handed back the bare black window. Esc and the close button act as Try
  again, never as Quit. The dialog reads the gpu-crash-fallback latch for
  "has a dashboard document loaded in this run"; there is one such latch.
  No sandbox switch is ever applied.
- **AppImage without Chromium's sandbox.** The AppImage's AppRun starts the app
  with `--no-sandbox` when the host refuses an unprivileged user namespace (an
  AppImage runs from a FUSE mount, which cannot carry Chromium's setuid sandbox
  helper). When that switch is on argv, the app shows a native notice as soon
  as the main window exists, before the gateway boot, saying why. On a host
  with `kernel.apparmor_restrict_unprivileged_userns=1` it names the bundled
  CLI's `sandbox install-profile` command by absolute path, which fixes both
  this and the agent sandbox, with a Copy command button; otherwise it opens
  the install guide's other-causes section. Both say the AppImage installs no
  `kirocrew` command and that the one-line install puts one on PATH (the
  packages add only `kirocrew-desktop`). "Don't show this again" sets
  `chromiumSandboxNoticeDismissed` in `config.json`
  (`chromium-sandbox-notice.js`).
- **AppImage search paths stay in the app.** AppRun prepends the AppImage mount
  to `PATH`, `LD_LIBRARY_PATH`, `XDG_DATA_DIRS` and `GSETTINGS_SCHEMA_DIR`. The
  gateway, the external terminal and the ssh helpers start without those
  entries, so the system programs they run load the system's own libraries
  (`withoutAppImageMount` in `gateway-env.js`).
- External links open in your default browser
- **`kirocrew://` links.** The installer registers the scheme, and `deep-link.js`
  accepts exactly eight shapes, refusing everything else with a logged reason:
  `kirocrew://` (bring the window forward), `kirocrew://chat?sid=<slot key>`
  (open that session; what `kirocrew open` builds),
  `kirocrew://chat?crew=<crew id>&sid=<slot key>` (open that session on a
  remote crew), `kirocrew://apps/detail/<name>` (show that app's detail page,
  so a companion program can send the user to its app without a walk through
  the store),
  `kirocrew://remote-crew/add?host=<ssh host>[&user=<u>][&port=<n>][&name=<label>]`
  (open Settings → Remote Crew with its add form filled in, so a page listing
  the user's machines can hand one over) and
  `kirocrew://members[?member=<name>]` (open the Bots page, on the Bot whose
  roster `name`, its config key, is `<name>` when one is given), and the Ask
  app's `kirocrew://ask` and `kirocrew://ask/quit` (see
  [Desktop agent](#desktop-agent)), which take no query or fragment, no path but
  the quit's, and never reach the dashboard, and
  `kirocrew://connect/<provider>?n=<nonce>` (open the dashboard's
  `/connect/<provider>` page, which an edition draws for that provider through
  `registerConnectRenderer`; the provider is kebab case of at most 64
  characters and the query must be exactly `?n=` with 16 to 128 of
  `A-Z a-z 0-9 _ -`, so an encoded, repeated or extra value refuses the link;
  the nonce is a one-time id, not a credential, and the page acts only on the
  user's click). The route is rebuilt from the validated pieces, never copied from the URL, and a
  link only navigates: the detail page takes its install, update and enable
  trigger from router state, never from a URL, and the add link's values reach
  the form through the store, never the dashboard's URL, so the click stays the
  user's. The add link is capped at 8192 characters, takes each of its four keys
  once and no other, checks the host with a copy of the gateway's
  `validate_ssh_host` (`test/fixtures/ssh-host-samples.json` keeps the two
  agreeing), and fills in fields only: saving is the user's Add click. A members
  link takes one `member` key, percent-encoded, and opens the Bot as a roster
  click does, including the first greeting a new Bot still owes. Its name
  check admits every name the gateway can hold. It refuses control and
  line-break characters and every format character except four shaping marks
  (ZWNJ, ZWJ, LRM, RLM), which pass only where the gateway keeps them, beside
  non-ASCII text (`test/fixtures/member-name-samples.json`).
  `deep-link-handler.js` holds a link until the dashboard document reports
  `navigate-ready`, and `main.js` sends it through the same `navigate` IPC as
  the native menu's Settings and About. In the launch log a refused link
  writes its reason and a held link writes a line naming the route kind each
  time it is held; a
  link the window takes, at once or after a hold, then writes
  `deep link: applied route kind=<kind>` (the route's first segment such as
  `chat` or `apps`, or `bare` for a link that only raised the window; never a
  session id, a query value or a name). A bare link with no window to raise
  writes nothing.
- Desktop leaves the child `PATH` unchanged; the gateway-side prerequisite
  service independently probes Kiro CLI's supported user-local, Homebrew,
  macOS app-bundle, and Windows MSI locations

### Sharing this computer

Connected computers is a default-off, Linux-only preview. A local dashboard
asks to share with one of its gateway's Remote Crews through
`connected-computers:share`, passing only that crew's id. The desktop shell
checks the sender through the existing local-dashboard gate, starts a
consent-only desktop host for that one share, reads the crew name and local
tools from it, asks for a folder and each local tool in native dialogs, and
hands the answers to that host, which writes the grant. Without a local
gateway, the Connection menu offers Share This Computer, Sharing Status and
Turn Off Sharing. The target is the focused window's saved Remote Crew
connection, never a renderer-supplied host or folder. The desktop host reads
the crew name and local tools, the app asks for a folder and each local tool
in native dialogs, and the host writes the grant from those answers. The
gateway has no route that grants, so nothing holding its internal secret can
share a folder.

`runtime/gateway/connected-computers-host.js` supervises the Python desktop host
on a private stdin/stdout pipe. The same local controller, OS keyring, grant
store and controller lock are used by both launch paths. Quitting ends the pipe
and stops connectors; turning sharing off revokes grants. macOS and Windows
start no host. Shared Crews do not permit this preview.

The preview query is `kirocrew connected-computer preview`. It reads through
`connected_computers.flag.local_enabled`, including edition and Shared Crew
exclusions; Electron never interprets the config key itself. It runs
asynchronously (never on the main thread, so no window waits on it), in the
data home the app hands its gateway. Its `switch` field is `null` when the
configuration could not be read: that, a failed or timed-out query, and an
unparsable answer all read as unknown, which starts no host and is never
recorded as the user's Off (only an Off revokes saved shares on the next
start). Off and unknown start no desktop host, so every sharing menu item
stays hidden. The host also checks the flag before every share.

The bounded facade owners include `runtime/gateway/connect-flow.js` for loading
and connection recovery, `runtime/ipc/shell.js` for shell channel registration,
and `runtime/window/contents.js` and `remote-host.js` for dashboard view wiring
and the Remote Crew form. Their facade functions retain signatures and pass
call-time accessors to the same state, including write-through accessors for
mutable bindings. Source-contract readers use `test/source-with-owners.js` to
follow these bodies; runtime tests continue loading the actual modules.

The supervisor repeats the effective preview query immediately before each host
spawn, including delayed respawns. Switching the preview off after app launch
therefore prevents a later connection edit or retry from starting a new host.
