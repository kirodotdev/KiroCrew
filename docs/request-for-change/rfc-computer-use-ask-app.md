---
title: Ask Kiro Crew, a voice desktop agent in its own Mac app
status: draft
author: bolichen97
created: 2026-12-16
last-audited: 2026-12-16
audited-at: 5f66fa0877
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Ask {{productName}}, a voice desktop agent in its own Mac app

**Status:** Draft. Nothing in this RFC is on `main` yet. Code claims were read at `origin/main` d59b8ba8e5, dcb669c3bf and 261733827d, so a few line numbers may be off by some lines at 5f66fa0877. Parts A, B and D are built in the open pull requests #54957 (the Ask app), #54855 (the permissions card) and #54861 (hands-free voice). Where those pull requests settled a detail, this RFC follows them, and the one-contact rule is read from `computer-use.md` on `main` after #54882. This RFC amends the accepted [Computer Use desktop agent RFC](rfc-computer-use-desktop-agent.md), "the desktop RFC" from here on. Section G lists each amendment.

## Summary

The person clicks **Ask {{productName}}** ("Ask Kiro Crew" on the public build): the Open button beside the Computer Use switch in Settings, or the app in the Dock, in Spotlight or in Finder. A separate Mac app opens the desktop agent's panel over the app they were using. The Ask app has its own name, icon, bundle id, Dock tile, Cmd-Tab entry and Quit. It ships inside the desktop app and updates with it.

There are five parts:

- **A. The Ask app.** A small native app nested in `KiroCrew.app`. It never captures, never sends input, never asks macOS for a permission and never starts the gateway. It hands off to the running desktop app through one payload-free link. All grants stay with Kiro Crew.
- **B. Permissions.** One card lists Accessibility and Screen Recording, with an Allow button on each row. A prompt appears only after that click. A small guide then sits under System Settings' list. It holds a tile of the app that the person can drag into the list. It closes when the grant is given or when System Settings closes. We never click, type or toggle anything in System Settings.
- **C. Writing on the screen.** A click-through drawing layer owned by the gateway. Rings and arrows are pinned above the target window, and short notes sit on a full-display layer. New **Show** and **Note** moves in the desktop agent's own closed move set draw them. No LLM-facing tool is added.
- **D. Voice.** Hands-free, full-duplex voice across the whole computer, through the speech provider seam (the providers an edition registers and the built-in ones). The panel keeps listening while it speaks, and the person can talk over a reply to stop it. Each utterance that ends is first judged as meant for the agent or not, so people talking to each other get no answer and no action. This RFC also adds an optional provider prewarm, a stable-partial signal computed in core, early planning while the person speaks, and spoken replies streamed one sentence at a time.
- **E. Decision model fast path.** Realtime from the desktop RFC (its Phase 2), with four additions: edition decision models declare their speed, the decision model is warmed at summon, Auto sends long asks to Plan early, and the browser and desktop loops share one set of thresholds.

What this RFC does not add or change:

- no 12th tool, no new LLM-facing tool, no new MCP server, and no change to the 11 `computer_*` tools;
- no `computer_use.*` scope, capability row or approval ordinal;
- no prompt except from the person's click on a step;
- no read or write of the TCC database, and no input event sent to System Settings;
- no hardcoded model id, no new Python dependency, no new regex in product code, and no new listener or port.

## Owner decisions

The repository owner decided these points. This RFC designs within them.

| # | Decision |
|---|---|
| D1 | The desktop agent is a separate Mac application that the person clicks to open. |
| D2 | Its name is `Ask {{productName}}`: "Ask Kiro Crew" on the public build. It never takes the name of the product studied for this RFC, or a diving metaphor. |
| D3 | It can write and draw on the full screen. |
| D4 | It is operated by voice across the whole computer, through our own voice provider and other voice providers. |
| D5 | It uses the decision model to speed up operations. |
| D6 | One card lists Accessibility and Screen Recording, with Allow on each row. A prompt appears only after that click. |
| D7 | A small guide sits under System Settings' list with a draggable app tile. It closes itself when the grant is given or when System Settings closes. |
| D8 | Product UI copy is minimal: short imperative labels and no explanatory paragraphs. This matches `docs/decisions/2026-12-13-computer-use-setup-says-only-what-to-do.md`. |
| D9 | Settings, Computer Use holds an Ask {{productName}} row with an Open button, beside the Computer Use switch and not in its place. |
| D10 | Voice is full duplex and fast: it keeps listening while it speaks, and the person can talk over it. |
| D11 | It tells speech meant for it (to act or to answer) from people talking to each other, and stays silent and still for the latter. |

## Rules this design keeps

1. Computer Use exposes exactly the 11 frozen `computer_*` tools. They are pinned by `test/fixtures/computer_use_tools_list.json` and `test_computer_use_advertised_tools.py`.
2. Computer Use has one on/off row: the operator opt-in in `computer_use.json` AND `capabilities.computer_use`.
3. We never click, type or toggle in System Settings for the person. We never drive System Settings with our tools. We never read or write the TCC database. We never raise a permission prompt except from the person's click on a step.
4. The real pointer moves only when the model named a pointer-moving method. A background action is never moved to the foreground without saying so.
5. Model defaults are `"auto"`. Substitutes go through `acp.client.resolve_usable_model`, and worker roles go through `agent.role_models.<role>`.
6. No new Python dependency, no new regex in product code, POSIX calls through `platform_compat`, and MCP tools stay stateless.
7. Public text never names internal systems. An edition plugs in only through public seams.

## Motivation

### Current state

**The panel**
- It is a window of the Electron main process: a non-activating `type: "panel"` shown with `showInactive()`, titled "Kiro Crew" (`website/electron/runtime/desktop-agent/panel-window.js`).
- It is summoned only by the global shortcut or the tray's Ask item.
- It is offered only when this app spawned the gateway (`runtime/desktop-agent/index.js`).
- No Dock tile, Spotlight entry or app name stands for it.

**One electron-builder product**
- One `appId`, and `productName` `KiroCrew` (`website/electron/package.json`).
- The display name is stamped per channel: "Kiro Crew", "Kiro Crew Nightly" and "Kiro Crew LTS" (`packaging/build-desktop.sh`).
- Nightly shares the bundle id on purpose, so a lookup by bundle id or URL scheme cannot tell the channels apart (`packaging/build-desktop.sh`, `website/electron/instance-guard.js`).

**Signing**
- The release-lane manifest generator accepts nested code only under `Contents/MacOS`, `Contents/Frameworks` and `Contents/Resources` (`packaging/signing/generate-manifest.py`). `validate_layout` fails anything else.
- Each `Contents/Frameworks/*.app` is signed under its own identifier (`collect_shell_entries`).
- The local lane (`@electron/osx-sign`) signs every nested `.app`, wherever it sits.

**Grants**
- macOS charges a grant to the process it holds responsible. Electron main is launched by LaunchServices, and it spawns the gateway with plain `child_process.spawn`. The gateway, the cursor child and the probe are therefore all charged to `KiroCrew.app`.
- The probe reports `this_app` only when the holder is the gateway's parent and the gateway's program lies inside the holder's bundle (`src/kiro_crew/permissions.py`).

**Asking for a grant**
- Only the desktop app asks, only after a real click, only when it owns the gateway, and only for Accessibility. Screen Recording answers `unsupported` (`website/electron/computer-use-grant.js`; `docs/system-specs/modules/computer-use.md`).
- The gateway may never call `CGRequestScreenCaptureAccess` or `AXIsProcessTrustedWithOptions`, and a test pins that.
- **One contact per process.** A process reaches macOS's Accessibility alert service once, at its first trust check, whatever that check is. An accessibility request then, without the grant, shows the "Accessibility Access" alert. A plain `AXIsProcessTrusted()` read shows nothing and lists the app in System Settings > Accessibility, switched off. No later check in that process shows anything (`computer-use.md`, #54882).
- So no accessibility request leaves the gateway while its grant read says it lacks the grant, except the setup step's Run check. Summon raises no alert: without the grant it names the first app in window order that is not Kiro Crew, from the window list alone (`macos_ffi_ax`, `computer_use/ax_trust_probe.py`).
- The shell already enumerates capture sources in main through `desktopCapturer.getSources` (`website/electron/display-media.js`).

**Other reads that matter here**
- **System Settings pane URLs.** The two exact pane URLs are allowlisted byte for byte (`website/src/pages/settings/computerUseSetup.ts`, `website/electron/external-scheme.js`). Nothing helps the person find the app in the list.
- **The self denylist.** It matches two bundle-id prefixes (the desktop app's `appId` and `dev.kiro.crew`) and the names `kiro crew` and `kirocrew` (`src/kiro_crew/computer_use/policy.py`). Summon's `read_front_app` skips every app on that list (`dashboard/handlers/computer_use_desktop_agent.py`).
- **The agent cursor child.** It is a click-through AppKit process that the gateway owns (`computer_use/overlay_proc.py`). It is ordered directly above the target window, and `own_window()` takes it out of the point-guard walk (`computer_use/overlay.py`, `computer_use/point_guard_macos.py`). It clamps every point into the main display (`overlay_proc.py`), which is wrong for a second display.
- **Speech.** The `speech` slot on `PlatformContext` registers STT and TTS providers (`platform/interfaces_runtime.py`). Built-in STT providers are `local`, `apple`, `transcribe` and `codex` (`config/sections_stt.py`). `/api/stt/prewarm` skips any provider other than `local` (`dashboard/handlers/core_stt_status.py`). No frame marks a partial as stable. `dashboard/stt_stream.py` is 1,999 lines.
- **Decisions.**
  - `decide` and the provider registry declare each provider's latency.
  - An edition `DecisionModelEntry` (`interfaces_runtime.py`) always reports the default 1000 ms and 1 in flight (`decisions/provider.py`). So no edition model can pass a 500 ms check, however fast it is.
  - Realtime (`computer.task`, `desktop_text`, the planner and the loop) is designed in the desktop RFC but not built.

### Problems

1. Nothing the person can click opens the agent. The shortcut has to be learned, and the tray item sits inside another app's menu.
2. The permission steps open System Settings and stop there. When the app is not in the list, nothing helps the person get it in.
3. Screen Recording has no Allow from a click.
4. The agent cannot show the person where to click without acting.
5. Voice partials start nothing early. The first partial on a registered provider pays its connect time. Spoken replies wait for the end of the turn.
6. Realtime is not built, and an edition's decision model could never qualify for it.

## Goals

1. A click on Ask {{productName}} shows the panel over the app the person was using, and that app stays in front and stays the target.
2. The Ask app is its own app for the person (name, icon, Dock, Spotlight, Quit). It is the same app as Kiro Crew for macOS grants.
3. One card and one guide take a person from missing to granted with an Allow click and a toggle. We do nothing in System Settings ourselves.
4. The agent can point at an element and write short notes anywhere on the screen. The marks never appear in the agent's own screenshots and never block a click.
5. Every registered and built-in voice provider works unchanged. A voice session is hands-free and full duplex, and the person can talk over a reply to stop it. Planning starts while the person speaks, and nothing acts before an utterance has ended and been judged as meant for the agent.
6. Short tasks finish in a few seconds through the decision model, and long asks reach Plan without waiting for the planner.
7. Speech between people is left alone: over a scripted 10-minute two-voice conversation, zero actions, zero replies and nothing kept.
8. The entry is one Open button in Settings, Computer Use.

## Non-goals

- A second Electron app, a second Chromium, or a second microphone grant.
- Moving the panel into the Ask app's own process (Alternatives, A-4c).
- A model-facing drawing tool, free-form shapes, colors or images chosen by the model, or drawing parsed out of agent replies.
- Driving, reading the accessibility tree of, or sending input to System Settings during setup. Toggling a privacy switch for the person.
- Changing what an ordinary chat or a Plan turn may do. The recorded "What no longer refuses" behaviour (`computer-use.md`) stands.
- Listening while no voice session is open, or a wake word detected on the device. A voice session opens only from the person's click or shortcut.
- Telling people apart by enrolled voice prints.
- A realtime audio socket to the model, or any new voice destination.
- Windows, Linux and remote Macs.

## Design

```
 Dock / Spotlight / Finder click
            |
   Ask {{productName}}.app  (nested, native, no grants)
            |  hide self, then open kirocrew://ask at its containing app
            v
   Kiro Crew main (Electron) -- panel, card, guide, mic, grant asks
            |  owner-only routes on the existing gateway listener
            v
   Gateway -- Plan turn | Realtime / Guide loop -- tools._dispatch
            |                     |
            |                     +-- decision model (computer.task)
            +-- annotation child (marks above the target window)
            +-- speech providers (registered and built-in)
```

### A. The Ask app

#### A.1 What the person sees

- Settings, Computer Use shows one row, Ask {{productName}}, with an Open button beside the Computer Use switch (D9). The row shows only in the desktop app, once its config is read and the desktop agent is offered.
  - Open is disabled while Computer Use is off: the switch above it is the way on.
  - Open is hidden while the desktop agent is off. The shortcut row holds the desktop agent's on/off (`desktopAgent.enabled`) and is the one way to turn it on.
  - Open sends `desktop-agent:open-ask-app` with no argument. Main checks that the desktop agent is offered and on, then opens the one `.app` in its own bundle's `Contents/Applications` through `shell.openPath` (`runtime/desktop-agent/ask-app.js`), so a click on Open starts the Ask app the same way a Dock click does. No such entry, or more than one, refuses with a log line, and the row shows one short line.
- An app named Ask {{productName}} with its own icon. It is listed in Spotlight and can be kept in the Dock.
- A click shows the panel at the top center of the display under the pointer, with its field focused. This is the same panel as a shortcut press, but the click never starts listening, sends or stops. The app they were in stays frontmost.
- While the Ask app runs it has a Dock dot and a Cmd-Tab entry. Its Dock menu holds the system items, including Quit.
- Quit quits only the Ask app. The panel keeps its own Stop and hide, and a live run or Plan turn goes on. Quitting Kiro Crew also quits the Ask app.
- The person never sees "Ask {{productName}}" in a Privacy list. The grant they give is Kiro Crew's (A.6).

#### A.2 Bundle and identity

| Field | Value |
|---|---|
| Location | `KiroCrew.app/Contents/Applications/Ask {{productName}}.app` |
| `CFBundleIdentifier` | the containing app's id plus `.ask` |
| `AskContainerBundleIdentifier` | the containing app's id, stamped by the build |
| `CFBundleDisplayName` and bundle file name | `Ask ` plus the containing app's display name, stamped per channel |
| `LSUIElement` | absent (a regular app) |
| `LSMultipleInstancesProhibited` | true |
| `LSMinimumSystemVersion` | 12.0, the Ask app's own floor |
| Executable | one universal Mach-O (arm64 and x86_64), Foundation and AppKit only |
| Entitlements | an empty set (hardened runtime only) |

The id prefix and the name put the Ask app on the self denylist with no new row.

#### A.3 The hand-off link

`website/electron/deep-link.js` accepts six shapes today. It gains one:

| Link | Effect |
|---|---|
| `kirocrew://ask` | Shows the panel through the same path as the tray's Ask item: shown inactive, made key, summon recorded, field focused. The panel hears it as `desktop-agent:summon`, a channel apart from the shortcut's. It never starts listening, never sends, never stops and never changes a setting. While the panel listens or a run is live, it only shows the panel. |

There is no close link. Rules for the link:

- The shell compares the string it was handed with `kirocrew://ask` character by character, ignoring only ASCII case, and never a parsed URL, whose normalization could turn a dot segment, an escape, a tab or newline, an empty user or port, or a trailing slash into it. Every other spelling and every path under it, `kirocrew://ask/close` included, is refused. There is no regex.
- The shell hands the link to the desktop agent's owner, never to the dashboard (`deep-link-handler.js`).
- When the desktop agent is not offered (it is off, this is not macOS, or this app did not spawn the gateway), `kirocrew://ask` opens Settings > Computer Use in the dashboard window.
- The Ask app opens the link with `NSWorkspace openURLs:withApplicationAtURL:configuration:`, `activates = NO`, at **its own containing bundle**. That bundle is the nearest `.app` above its own path, found by path alone. Its id is the one the build stamped into the Ask app's own Info.plist (`AskContainerBundleIdentifier`), taken only when it equals the Ask app's id minus `.ask`. A running app is the container only when its resolved path and its id both match.
- It reads no file outside its own bundle, so a copy in Downloads, Desktop or Documents raises no folder prompt.
- It never resolves by scheme or bundle id, because stable and nightly share both.
- It never sends an Apple Event, because that would raise an Automation prompt.

#### A.4 Lifecycle

1. On launch, on reopen from a Dock click, or on activation from Cmd-Tab, the Ask app hides itself (`[NSApp hide:nil]`) and gives activation back to the app the person was in: the last other app that was active, never its containing app. On macOS 14 and later it does so through `yieldActivationToApplication:` and `activateFromApplication:options:`. At launch that is the app in front before the Ask app checked in with LaunchServices, which `main()` reads before it creates `NSApplication`. With no such app known, it calls `[NSApp deactivate]`.
2. It then opens the link on resigning active or after a 0.5 s fallback, whichever comes first, once per activation, so the app that was in front is active again before the panel becomes key. Its decisions on each event are plain C in `handoff.h`, which a test drives without AppKit.
3. It keeps running hidden. It polls nothing, and its only timers are that fallback and the 60 s check below.
4. It quits as soon as its containing app exits. Once that app runs, a dispatch source watches its pid for the kernel's exit event, beside the `NSWorkspace` terminate notification, which can arrive late or not at all for a hidden app. A hand-off before the containing app runs arms a 60 s check: still absent then, the Ask app quits. It also quits at launch when it finds no containing app.
5. The person's Quit quits only the Ask app. It sends no link.
6. If Kiro Crew is not running, the link launches it in the background through LaunchServices, so Kiro Crew stays its own responsible process. A launch the link started builds the dashboard window hidden, connects without showing it, and saves no window state until it shows. The connection windows the last run kept open come back at the main window's first show, not on a launch that only shows the panel. A Dock click or a relaunch shows the window, also during the boot. The link is held until the gateway serves and the owner knows whether the desktop agent is offered, so the panel shows rather than the setup page.

#### A.5 Build, signing and update

- **Source.** `website/electron/native/ask-app/` holds `main.m` (about 260 lines of Objective-C), its decisions in plain C (`handoff.h`), `Info.plist` and the symbols it may import (`allowed-symbols.txt`). The icon is each pack's own.
- **Build.** electron-builder's `beforePack` hook (`scripts/ask-app-stage.js`) runs `packaging/desktop-ask-app.sh` at the start of every macOS pack, with that pack's app id, display name, icon and version, its `-c` overrides included. It compiles with `clang -O2 -fobjc-arc -arch arm64 -arch x86_64` at the Ask app's own floor, macOS 12.0, the floor `allowed-symbols.txt` is generated at, and stamps the plist with `plutil`. It refuses any imported symbol, in either architecture, that the allowlist does not name.
- **Placement.** The hook stages the bundle into `native/ask-app/build/app.noindex`. Spotlight skips a folder whose name ends in `.noindex`, so LaunchServices never registers the staged copy as a second app with the Ask id. electron-builder `mac.extraFiles` copies it into `Contents/Applications/`. electron-builder documents that `extraFiles` lands in `Contents` on macOS.
- **Universal merge.** The same fat Mach-O is in both arch packs: one stage serves both packs of a universal build, so `@electron/universal` merges two identical copies.
- **LC_UUID.** `scripts/mac-executable-uuid.js` rewrites only `Contents/MacOS` and `Contents/Frameworks/*.app`. The Ask app keeps its own linker UUID, which is unique to its code.
- **Local lane.** electron-builder's `mac.sign` hook (`scripts/mac-sign.js`) signs the nested app with the empty `build/entitlements.ask-app.plist`, where electron-builder would give it the main app's `entitlementsInherit`, then verifies it on its own (`verifyNestedApps`). Every other path keeps the options electron-builder computed.
- **Release lane.**
  - `generate-manifest.py` adds `Contents/Applications/` to `_UNDERSTOOD_SCOPES`, and `collect_shell_entries` lists each `.app` directly under it under its own identifier, signed with the empty `AskApp.entitlements`. `validate_layout` refuses any other Mach-O there.
  - `sign.sh` runs `verify-nested-apps.sh` on each nested app and fails the job on it, because the outer app's `--deep` verify does not reach `Contents/Applications`.
  - `test_signing_manifest_ask_app.py` and `test_signing_nested_app_verify.py` cover both.
  - Nested identifiers sign under the existing per-identifier authorization, the way the Electron helpers do.
  - The first real sign, notarize and `spctl` run is a Phase 1 exit criterion.
- **Update.** The Ask app is inside the bundle, so Squirrel's atomic swap of the whole bundle updates it. That swap runs only after Kiro Crew quits, and the Ask app quits with Kiro Crew, so the swap never replaces a running Ask app. The Dock pin points at an unchanged path.
- **Size.** Tens of KB against the 1000 MiB update ceiling (`build-desktop.sh`).

#### A.6 Grant identity

| Process | Started by | macOS holds responsible | Touches TCC |
|---|---|---|---|
| Ask app | LaunchServices | itself | never: no AX, CG capture, AVCapture or TCC call |
| Kiro Crew main | LaunchServices | `KiroCrew.app` | asks Accessibility and Screen Recording from a click; microphone |
| Gateway, probe, cursor and annotation children | main, then the gateway | `KiroCrew.app` | Accessibility reads and actions, single-window capture |

Two pins keep the Ask app out of the grant chain:

- The build runs `nm -u` on the built Ask app for both architectures and refuses any import that `allowed-symbols.txt` does not name, an exact allowlist. `ask-app-packaging.test.js` checks that the allowlist names none of the refused families: `AX*`, `CGWindowList*`, `CGDisplay*`, `CGRequest*`, `CGPreflight*`, `AVCapture*`, `posix_spawn`, `exec*`, `fork`, `system`, or the `NSTask` class.
- On a real Mac, after the Ask app has run, the probe still reports `this_app` named Kiro Crew.

#### A.7 Editions

The Ask app works only inside its containing bundle (A.3). A copy outside a `.app` whose stamped id matches finds no container and quits at launch, so an edition cannot place a copy in `~/Applications`: it never resolves the containing app by bundle id. An edition that installs the desktop app in a folder that Spotlight does not index keeps the Dock and Settings' Open. Core names no edition.

#### A.8 Self-grill

- **Choice: a nested native app, not a second Electron product.**
  - Objection: a WKWebView or Electron Ask app would make the panel truly the Ask app's own window.
  - Why it survives: a second Electron adds about 250 MB per arch against a 1 GiB update cliff, a second updater and three more signing legs. It also needs a second Chromium with its own microphone grant, and it must never start the gateway. The nested app costs tens of KB and changes no grant.
- **Choice: `Contents/Applications`, not `Contents/Frameworks`.**
  - Objection: `Contents/Frameworks` signs today with no generator change.
  - Why it survives: a read-only `mdfind` on a macOS 26 Mac indexed nested apps under `Contents/Applications` (Finder's own and a third-party one) and none of 89 nested bundles under `Frameworks`, `Helpers` or `LoginItems`. An Ask app that Spotlight cannot find misses D1. The generator change is small and is tested.
- **Choice: it stays running hidden, not a launcher that exits.**
  - Objection: a running process whose only job is to exist is waste, and a launcher that exits is simpler.
  - Why it survives: a Dock dot, a Cmd-Tab entry and Quit are what make it "a separate app" to the person (D1). The process polls nothing, and its only timers are the hand-off fallback and the 60 s check. The launcher that exits stays the fallback if real-Mac checks show a problem.
- **Choice: grants stay with Kiro Crew.**
  - Objection: the comparable product lists its agent under its own name in Privacy, and a person who clicked "Ask" may look for "Ask" there.
  - Why it survives: the process that captures and sends input is the gateway, which is a child of Kiro Crew. To give the Ask app the grants, the Ask app would have to spawn the gateway. Every existing grant would then read missing, prompts would name a bundle buried in a package, and two holders would compete for one gateway. The guide's tile names and shows Kiro Crew, so the person grants the right app.
- **Choice: a payload-free link that any local program can open.**
  - Objection: any program on the Mac can show the panel.
  - Why it survives: any program can already open `kirocrew://` and raise the window. The link carries nothing, and the panel answers it only by recording the summon and focusing its field: it starts no listening, sends nothing, stops nothing and changes nothing. There is no close link, so the Ask app's Quit only quits the Ask app. An authenticated channel would need a secret in a bundle that any user process can read.
- **Choice: it hides itself before handing off.**
  - Objection: the person clicked the Ask app, so it should be the active app.
  - Why it survives: the panel's target is the app the person was in, and the panel already takes keys without activating Kiro Crew. If the Ask app stayed active, the person's app would lose key status and the summon could pick the wrong target. So it hands activation back to that app before the link opens, and the summon's front-app read passes over the Ask app even while it is still active: it has no window, and its id is a Kiro Crew one.

### B. Permissions card and the System Settings guide

#### B.1 The card

- One card titled "Permissions" with two rows: Accessibility and Screen Recording. Each name keeps macOS's word and carries an info tip with one line on what the grant lets the app do, so the row itself shows no line. Each row has Allow, or reads Allowed with a check.
- It shows in two places, rendered by one component (`PermissionsCard.tsx`):
  - Settings, Computer Use, as the desktop agent card's permission step. It replaces the Accessibility step and desktop RFC setup steps 4 and 5's Screen Recording steps. The screenshot switch stays its own toggle.
  - In the panel, above its notices, when the Ask app or the shortcut summons it, hidden there only while both rows read granted. A grant whose reading is `unknown` keeps its Allow and shows too.
- The rows read Kiro Crew main's own readings through a read-only IPC, `computer-use:grant-state`: `isTrustedAccessibilityClient(false)` and `getMediaAccessStatus("screen")`, each `granted`, `missing` or `unknown`. These are the holder's own readings, never the probe child's. They are read when the card mounts, on window focus, on each summon, after an Allow and on each change the guide reports, never on a timer.
- When a Screen Recording grant has to wait for a relaunch (the reading turned granted after an earlier reading in this run said otherwise), the row keeps Allowed beside **Restart Kiro Crew**, with the existing restart line (`restart_cost`) under the row. Restart Kiro Crew quits and reopens the app through `update:relaunch`, the call behind About's Restart now. Unsent words in the panel's field come back after it.
- A read that fails shows one short line with Retry in place of the rows.
- The card is offered only when this app spawned the gateway. Otherwise the existing step that names the holder, with Open System Settings, stays as it is (`computer-use.md`).

#### B.2 Allow

Both rows use the one existing channel, `computer-use:ask-grant`, with its existing checks in order: a local dashboard top document, a real press within 2 s, and this app owning the gateway.

**Accessibility**
1. The existing step 5 runs: `already_granted`, `already_asked`, or `isTrustedAccessibilityClient(true)` answering `asked`.
2. On `asked` or `already_asked`, main opens the exact Accessibility pane URL (the existing allowlisted constant) and shows the guide for `accessibility`.

The one-contact rule (Current state) holds in main as in any process. macOS shows its Accessibility alert only when the ask is main's first trust check. When an earlier plain read in main came first, macOS has already listed Kiro Crew in the Accessibility list, switched off, and the ask shows nothing. Either way the pane and the guide follow, and the person turns the switch on.

Measured on a real Mac (macOS 26.7.3, #54855 head 9fc67b36aa):
- The gateway's probe child made the first trust check at launch. It listed the app switched off with no alert.
- Main's first Allow still showed the alert, and so did the first Allow after a relaunch. The rule is per process, not per app.
- After Allow the app is already in the list, switched off. So the guide leads with turning the switch on, and keeps the tile for an app that is not listed.
- Dropping the tile into the Accessibility list made macOS ask for Touch ID or the password. That is macOS's own check, and the person answers it.

**Screen Recording** (new; today this word answers `unsupported`)
1. `getMediaAccessStatus("screen") === "granted"` answers `already_granted`. A second ask in this run answers `already_asked`.
2. Otherwise main makes one `desktopCapturer.getSources({ types: ["screen"], thumbnailSize: { width: 0, height: 0 } })` call and drops the result unread. The answer is `asked`. No pixels are requested.
3. Then the pane and the guide, as for Accessibility.

On every path:
- `not_owner`, `no_click` and `unsupported` keep their existing `ErrorNotice` lines. After `not_owner` or `unsupported` the row offers Open System Settings.
- `asked`, `already_asked` and `already_granted` read the grants again at once.
- The gateway asks for nothing. Its binding-table pin is unchanged.

#### B.3 The guide window

- An Electron `BrowserWindow` of `type: "panel"`: frameless, transparent, not resizable, at the floating level so it stays above System Settings, and shown with `showInactive()` so System Settings keeps focus. Its title is "Kiro Crew", so the self denylist covers it.
- It loads `/desktop-agent/guide?grant=<word>` on the dashboard origin, through the panel's loading path (`loadDashboardWithToken`). It takes its strings from the i18n catalog and its colors from theme tokens.
- It holds a heading that names the grant, after an arrow that points up at the list, one tile with a caption that says where the tile goes, and a close button.
- The tile is the containing app's icon with its name, on a raised card with a grip. The icon is a Quick Look thumbnail (`nativeImage.createThumbnailFromPath`), else the `normal` file icon (`app.getFileIcon`), else the icon the app ships.
- **Drag.** The page's `dragstart` sends `permission-guide:drag` with no argument. Main checks that the sender is the guide's own top document, then calls `event.sender.startDrag({ file, icon })`. `file` is the `.app` that holds `app.getPath("exe")`, computed by main, and never comes from the page.
- The person does the drag. We send nothing to System Settings.
- One guide shows at a time. A second Allow replaces it.
- **Ask the agent.** A tile read that fails shows one short line with Retry and Ask the agent. Ask the agent loads nothing into the guide's window:
  - main takes the prompts the guide staged only from the guide's own top document, and sends them with a request id to the main window while its view shows the dashboard's origin, which it shows and focuses;
  - that window takes the request up once, before its page is asked to be left. The take-up is the one check of time (within `HANDOFF_TAKE_UP_MS`, 10 s) and of a newer request;
  - from the take-up on, the hand-off is committed. No deadline runs while the page's leave guard asks the person, however long they take, and a newer hand-off is refused and sent nowhere. A newer one before the take-up replaces the waiting one;
  - the prompts are staged for a fresh chat on `/chat` and never sent. The guide closes only on that window's yes for its id. A no keeps its line and Retry.
  - The card has no hand-off, because both its hosts hold an unsaved draft.

#### B.4 Where it sits

- While the guide shows, main polls a new owner-only read every 250 ms: `GET /api/computer-use/desktop-agent/settings-window`.
- The gateway answers `{"frame": {"x","y","width","height"}}` for System Settings' largest on-screen layer-0 window, or `{"frame": null}`:
  - one `CGWindowListCopyWindowInfo` pass with on-screen-only and exclude-desktop options (`computer_use/settings_window_macos.py`);
  - an owner is System Settings only when the `.app` that holds its executable (`apps_macos.bundle_of`, from `proc_pidpath`) is System Settings' own bundle on the system volume. Only that bundle's `Info.plist` is read, to confirm `com.apple.systempreferences`, once per pid. No other app's bundle is opened;
  - it reads bounds, layer and owner pid only, never a window name, never the accessibility tree, never pixels, and it sends no input;
  - it answers 404 off macOS and `null` unless the Computer Use keystone is on, an unreadable keystone included (fail closed). A window list that could not be read answers 503 `frame_unreadable`, never `null`, since the guide closes on `null`. Its `RouteAccess` is `desktop_agent.settings_window`, tier `unstable`.
- The guide is centered under the window's app list, which is the right two-thirds of the window, a small gap below its bottom edge. When the work area has no room below the window, the guide sits inside the window's bottom margin.
- With no frame in the first 3 s, it sits at the bottom center of the display under the pointer, and it moves once a frame arrives.

#### B.5 When it closes

- main's own reading turns granted (polled every 500 ms), or Restart for Screen Recording;
- the frame reads `null` for 1 s, counted from its first `null` after a frame was seen (System Settings closed, quit, minimized or moved to another Space);
- the person's close button;
- the main window's yes to the guide's Ask the agent (B.3);
- the window going away;
- 10 minutes have passed.

A read the gateway did not answer (a 503, a timeout) counts toward no close, so a stalled gateway leaves the guide in place. It never reopens by itself.

#### B.6 Copy

| Element | Text |
|---|---|
| Settings row | "Ask {{productName}}" with the button "Open" |
| Card title | "Permissions" |
| Rows | "Accessibility", "Screen Recording" |
| Row info tips | "Lets {{productName}} click and type for you.", "Lets {{productName}} see your screen." |
| Row button | "Allow" |
| Row states | "Allowed", or "Allowed" beside the button "Restart {{productName}}" |
| Guide heading | "Turn on Accessibility", "Turn on Screen Recording" |
| Guide tile caption | "Drag {{productName}} into the list above" |
| Guide close | an icon button, with the accessible label "Close" |
| Failure lines | "Could not open the app", "Could not check permissions", "Could not load the icon to drag", "Could not restart {{productName}}. Quit it and open it again." |

No other text beyond the existing answer lines. The why lives in the Computer Use guide.

#### B.7 Self-grill

- **Choice: Allow asks macOS and opens the pane in the same click.**
  - Objection: macOS's own alert and System Settings then show together.
  - Why it survives: the alert does not grant anything. It adds the app to the list and offers to open the same pane. By the one-contact rule it shows only when the ask is main's first trust check, and otherwise the app is already listed, switched off. Opening the pane in the same click saves the person a click and puts the guide in place at once. If the real-Mac check shows the overlap confuses people, the implementer drops the ask and keeps the pane and the drag tile (open question 4).
- **Choice: Screen Recording is asked from main through a zero-size source enumeration.**
  - Objection: this enumerates capture sources only to trigger a prompt.
  - Why it survives: main is the holder, so the prompt names the right app. `desktopCapturer` already runs in main, the gateway's pin against prompting APIs stays, and no pixels are requested. The fallback is the existing owner Run check, which takes one capture from the same click.
- **Choice: the guide is an Electron window, not the Ask app or a gateway child.**
  - Objection: a native window could read System Settings' frame and watch it quit without a route.
  - Why it survives: only main reads the holder's grant correctly. The Ask app would read its own (empty) grant, and the gateway's readings are advisory. `startDrag` is built in. The frame read is one rectangle over the existing ctypes code.
- **Choice: the frame read requires the keystone.**
  - Objection: setup can come before Computer Use is turned on.
  - Why it survives: one row governs every read of another app's windows. Setup already turns Computer Use on first, and without the read the guide still works at a fixed spot.
- **Choice: the Screen Recording row shows although the screenshot switch is off by default.**
  - Objection: this asks for more than the desktop agent needs.
  - Why it survives: the owner asked for both rows (D6). Allow only follows a click, the row never blocks the Ask app, and the screenshot switch stays the control for what leaves the Mac. Other chats and the Run check also use Screen Recording.

### C. Writing on the screen

#### C.1 What is drawn and who decides

- A **ring** around one element, and one **caption pill** with an arrow to it.
- They come from a **Show** move in the desktop agent's closed move set. The decision model picks the element from the same `target` Choice over accessibility elements. The caption is the plan's optional `say` line.
- Nothing else draws. A Plan turn draws nothing new: its reply is in the panel and the agent cursor shows its actions.
- There is no LLM-facing tool. The model supplies no colors, fonts, shapes, images or URLs.

#### C.2 Show and Guide runs

The planner vocabulary (desktop RFC 8.2) changes:

- `ops` may include `show`.
- A new optional `say` field is kept only when, after cleaning (C.5), it is one line of 1 to 80 characters.
- A plan whose ops are only `show` and `wait` is a **Guide** plan.

The decision Choice `op` gains `show`.

How Show runs:

- A Show move reads the element's frame through `dispatch_structured`, a read verb, so every refusal still applies. It then calls `annotation.show(...)`. No acting verb runs.
- A Guide run does not pause on the person's input, because that input is expected. After each Show it re-reads the window every 0.5 s. When the refreshed walk differs, or after 20 s, it decides the next step.

Guide budgets are code constants: 10 shows and 120 s. Its stops are "Done", "Needs you" (no clear target) and "Stopped".

Guide runs start only from the person's send, like Realtime.

#### C.3 The drawing child

- `computer_use/annotation_proc.py`: a separate AppKit child reusing `ObjCRuntime`, `serve()` and the parse helpers from `overlay_proc.py`. Its supervisor is `computer_use/annotation.py`, which follows `overlay.py`:
  - a fixed argv from `platform_compat.isolated_python_argv`, in its own process group;
  - a bounded ready wait, and it gives up after 3 failures;
  - teardown is quit, then EOF, then `kill_process_tree`;
  - it never raises and never blocks the loop.
- It spawns at a run's first Show, only while `enable_state.is_enabled()` and only on macOS. `enable_state.add_save_listener` stops it when Computer Use is turned off.
- Window:
  - borderless and clear, with `setIgnoresMouseEvents:YES`;
  - `setSharingType:0`;
  - normal level and accessory policy, so it never becomes key or front;
  - it joins all Spaces.
- It is a separate process from the cursor, so a fault in one does not take the other down.

#### C.4 Geometry

- The window is the target window's frame plus a 32 pt margin.
- It is ordered directly above the target window's number, only after that number is seen on screen, and hidden otherwise. This is the cursor's rule, so windows the person keeps above the target cover the marks.
- While a drawing is live, the gateway re-reads the target's bounds with `apps_macos.window_bounds` every 250 ms and clears the drawing on any change.
- Points travel as top-left global points. The child flips them once using the primary display's height and clips to its own window. Nothing is clamped to the main display.
- The cursor's main-display clamp (`overlay_proc.py`) is fixed in the same phase, with its own test.

#### C.5 Text

- Cleaning drops Unicode categories Cc, Cf, Zl and Zp (`unicodedata`, no regex), caps the text at 80 characters and passes it through `redact_via_context`.
- It reaches the layer only through `NSString stringWithUTF8String:` on a `CATextLayer`, never as markup.
- Fixed style: the agent tint with a white edge, as the cursor uses, a fixed font size, and the pill carries the agent cursor glyph, so it reads as Kiro Crew's and not as the app's own UI.
- The same line shows in the panel's step feed.

#### C.6 When drawings clear

There is one live drawing per gateway, and the latest Show wins. It clears on:

- its timer (6 s by default; a Guide run keeps it until the next step);
- the same session's next mutating move, before that move runs, through `computer_use/dispatch_scope.py`;
- the end of the run or turn;
- Stop or Pause;
- Computer Use turned off;
- the target moving, resizing or leaving the screen;
- stdin EOF;
- the 30 s idle backstop.

A drawing that was hidden is never shown again.

#### C.7 Captures and clicks

- **Captures.** Every agent capture is one window's own buffer (`CGWindowListCreateImage` with `kCGWindowListOptionIncludingWindow` and one id), so another process's window can never appear in it. A static test pins that rule under `computer_use/`. `NSWindowSharingNone` stays on as a second layer.
- **Clicks.** `overlay.own_window()` becomes `own_windows()`, returning `(pid, number)` for the cursor and annotation children, and only while each is the live supervised child. `point_guard_macos.on_screen_windows` excludes both, so a `global` click under a mark is never refused because of the mark.
- **Display setups that do not draw protected windows.** The marks do not show there, and the panel's step line is the fallback.

#### C.8 System Settings

- Show and Guide runs may target System Settings. They read and draw, and send no input.
- Realtime's acting moves never target it. Planner validation rejects any acting op when `app` resolves to bundle id `com.apple.systempreferences`. The run stops with "Needs you" and is never handed to Plan.
- The desktop chat's skill section tells the agent to say where to click in System Settings and to leave the switch to the person.
- No `_dispatch` refusal is added.

#### C.9 Notes on the full screen

- A **Note** move shows up to 3 lines of text, each cleaned as in C.5, on a full-display layer of the same drawing child. The layer is one borderless, clear, click-through window per display at the status-window level. It joins all Spaces and has `setSharingType:0`.
- A Note may carry an arrow to the element of the run's last Show.
- It sits at the display edge nearest that element, or at the top center when there is none, and never over the panel.
- When the pointer enters a note, the note fades to 15 % so it never hides what the person reaches for. The child reads the pointer location for this, which is not input.
- Notes clear on the C.6 events, with a 10 s default timer.
- The planner vocabulary gains `note` with a `text` field. A Guide plan may hold `note` with `show` and `wait`.

#### C.10 Self-grill

- **Choice: no model-facing drawing tool.**
  - Objection: the comparable product lets its model draw anything, and a Plan turn cannot point without acting.
  - Why it survives: a drawing tool gated by the Computer Use row would make Computer Use expose a 12th LLM-facing tool, which breaks the frozen set and the desktop RFC's "no 12th tool". The person's asks ("where is it", "show me") reach Show through Auto's planner, which is already the designated tool-less output.
- **Choice: the gateway owns the drawing process, not Electron or the Ask app.**
  - Objection: Electron already draws transparent click-through overlays (`petOverlay.js`).
  - Why it survives:
    - The point guard can safely exclude only windows whose pid the gateway spawned itself.
    - An Electron full-display window hides the Dock icon and paints over the person's front app.
    - Agent text would render in a dashboard-origin page that has preload bridges.
    - Gateways that the desktop app did not spawn would get nothing.
- **Choice: element marks are pinned above the target window, and notes use the full display.**
  - Objection: the owner said "write on the full screen", so every mark could sit on one top layer.
  - Why it survives: a ring on a top layer would show over an app the person put over the target, which is the defect the background-operation RFC removed. Notes are not tied to one window, so they take the full display (D3), stay small, sit at an edge and fade under the pointer.
- **Choice: System Settings is look-only for code this RFC adds, while Plan stays as recorded.**
  - Objection: the rule says never drive System Settings with our tools, and a Plan turn still can.
  - Why it survives: every path this RFC adds (setup, guide, Realtime, Guide runs, drawings) sends System Settings nothing. Auto never sends a System Settings acting ask to Plan. Removing the existing Plan reach would reverse a recorded decision, which only a maintainer's superseding record can do. The desktop RFC already rejected a System Settings floor for that reason.

### D. Voice through the provider seam

#### D.1 What exists and stays

- **Input** stays on `/api/ws/stt` with `SttStreamSession`: `start`, `feed`, `events`, `finish` and `close`. Every `streaming=True` provider already supplies partials, finals, errors and its own session limit.
- **Output** stays on `/api/voice/synthesize` with `voice_chunk` frames and `/api/voice/cancel`.
- An edition's provider (its own STT and TTS, set as the default) and the built-ins (`local`, `apple`, `transcribe`, `codex`) are selected by the person's existing voice settings. Desktop code names no provider.
- The panel keeps using `useComposerVoice`. Command+D switches between voice and typing.

#### D.2 Prewarm

- `SttProvider` gains an optional `async prewarm(stt_config)`. It counts only when the attribute is callable.
- Core runs it fire-and-forget, at most one warm per provider at a time, and stops waiting after `PREWARM_TIMEOUT_SECS` (10 s) without cancelling it. It never raises, sends no audio and bills nothing.
- `api_stt_prewarm` calls it for a registered provider instead of answering `provider_not_local`, and summon reuses that function while dictation is on, never starting the local model's load. A registered provider without it answers `provider_has_no_prewarm`.
- It is a v1 addition with no `CONTRACT_VERSION` bump. `interfaces_runtime.py` and `stt-streaming.md` change in the same commit.

#### D.3 Stable partials

- `src/kiro_crew/stt/stability.py` is a pure helper. It tracks the token-wise common prefix that held across consecutive partials for a minimum age, and resets on each final. It uses no regex.
- It is fed at the points that already feed the endpointer, and it emits `{"type":"stable","text":...}`. `useStreamingStt` ignores unknown frame types, so older clients are unaffected.
- `stt_stream.py` (1,999 lines) is split first, moving whole definitions into sibling modules (`stt_stream_wire.py`, `stt_stream_endpointer.py`, `stt_stream_local.py`) with `dashboard.stt_stream` kept as the import path.
- Hands-free endpoints on every streaming path, registered providers included, come from the model-free endpointer (D.6).

#### D.4 Starting early

- On a `stable` frame, when Realtime is available, the gateway starts the tool-less planner and the read-only outline. It also starts the Auto pre-route (E.4).
- A final that differs from the stable text cancels them.
- The first move still waits for the person's send: the shortcut, the `endpoint` frame, or a final that matches the planned text. In a hands-free session the send is the end of an utterance judged act or reply (D.8). This keeps "Realtime starts only from the person's own send".

#### D.5 Spoken replies

- With Speak replies on, Plan replies are spoken sentence by sentence as they stream, through the existing auto-speak path keyed to the panel's slot (`lib/autoSpeakSlots.ts`), instead of `speakText` on the finished reply (`useDesktopAgentPanel.ts`). When the gateway cannot synthesize, the webview's own speech reads them in order.
- A sentence read to its end counts as heard. A barge-in, a Stop, or a sentence that failed and was not read in its place cuts the reply, and the cut holds for the whole reply, until a new turn, a replay or a Read aloud starts the next (`noteReplyStart`).
- In voice mode a Guide run's `say` line and a Note's first line are spoken too.
- Every Stop, the shortcut and the switch to voice stop playback (`stopSpeaking`, the `voice-stop` event that `voicePlayback.ts` handles), in every mode.

#### D.6 Hands-free session

- A voice session opens from the panel's mic (the switch to voice), or from the shortcut while voice is chosen, when voice input is ready, streaming is on (Settings > Voice, Streaming) and Computer Use is on. Otherwise the same press starts one plain capture into the field, because only a stream's endpoints end an utterance. It stays open across turns, and the panel does not hide after a run ends.
- It closes on Stop, the Stop listening control, two Escapes within 600 ms, the shortcut, the switch to typing, typing in the field, Computer Use or streaming turned off, a voice error, a capture that will not start again ("Listening stopped"), or 5 minutes without an utterance judged as meant for the agent (a code constant). At that idle deadline an utterance in progress first finishes and is judged. The Ask app's Quit does not close it (A.4).
- On a close, typing and a voice error keep the field as it is and send nothing. The shortcut sends the capture as a plain send. Every other close takes the unjudged words of an utterance in progress out of the field, and puts the field back only while it still holds exactly the text the session last wrote (`restoreField`), so a send, Clear or typing in between leaves the field as they left it.
- While it is open, the pill reads Listening, or Speaking while a reply is read aloud, and a visible Stop listening control sits beside the field: it ends the session, keeps voice chosen and sends nothing. While a run is live, the status is the run's. macOS shows its own microphone indicator as well.
- An utterance ends at the model-free endpoint. A session's capture opens its stream with `?endpoint=vad`, so `_VadEndpointer` ends each utterance from silence alone, whatever `stt.endpointing` says, and the capture runs no AI Cleanup. Each ended utterance goes to the addressee check (D.8) before anything but the speech recognizer sees it.
- The panel stays a window of Kiro Crew main, so `mic-owner.js` and its renderer lock are unchanged. The microphone grant stays Kiro Crew's, and the Ask app needs none.

#### D.7 Full duplex

- The microphone stays open while a reply plays. Capture asks Chromium for `echoCancellation`, `noiseSuppression` and `autoGainControl`. The reply plays in the same renderer, so Chromium's echo canceller has it as its reference (open question 12 measures this).
- **Barge-in.** While a reply plays, speech on the cancelled stream that lasts at least 300 ms stops playback through `stopSpeaking`: at once when a partial that is not the reply's own words has come, else 150 ms later. Listening goes on. Both numbers are code constants.
- **Self-echo guard.** A partial or an utterance whose casefolded tokens are at least 0.6 of the lines the agent read aloud lately (the last eight, `lib/spokenLines.ts`) is the reply's own sound. Such a partial stops nothing. An utterance that began while the reply played, or within 500 ms after it, is the agent's own voice unless a follow-up window (D.8) takes it. It is never sent by itself. The check is a casefolded token overlap over `Intl.Segmenter` words, with no regex.
- When the guard fires 3 times in one session, the echo canceller is not holding on this device. Barge-in by voice then turns off for that session, and the press keeps working. This is never worse than press-only.
- **During a live run.** An utterance judged as meant for the agent pauses the run before its words are handled. This is the same pause that a click into the driven app causes. The words then go in as a steer, and nothing resumes the run after it. A Stop while the pause is out, or a pause that fails, steers nothing and puts the words back in the field.

#### D.8 Speech meant for the agent

Every ended utterance in a hands-free session gets one answer: **act** (do something on the computer), **reply** (a question or remark for the agent), or **none** (people talking to each other, a radio or video, the agent's own voice).

Rules in core, before any model, in this order:
- The self-echo guard judged it the agent's own voice (D.7). It is never sent by itself and is kept for a click, as a none is.
- The utterance holds the agent's name as whole casefolded tokens (the product name or its first word). It is meant for the agent. The name, and the mark after it, are removed. The name alone sends nothing and opens the follow-up window below.
- It starts within 8 s after a bare name, or after a whole reply that ended on a question and played to its end. It is meant for the agent, as a follow-up. A reply that was cut (D.5) opens no window, even when its last sentence then plays to its end. A window opens only while a session is open and takes one utterance.

Otherwise:
- One decision goes to the decision model at a new point, `voice.addressed`, through the owner-only `POST /api/computer-use/desktop-agent/addressed`. This is a `DECISION_POINT_NAMES` data change, with a Choice over `act`, `reply` and `none`.
- It carries the utterance, the agent's last spoken line (else its last written one), whether the agent spoke within 8 s, and the front app's name, each clipped to the render `text_limit`.
- It needs the strict `desktop_text` consent (E.1), which the switch in the Decisions card's "Voice: speech meant for {{productName}}" panel records. It has the same 0.5 s wait and the qualification of E.2.
- The act and reply thresholds live in the shared threshold module (E.5): 0.85 for act and 0.7 for reply. Act sits well above reply so that a wrong act is much rarer than a missed one.

It fails closed. No consent, no qualifying decision model, a missed wait, `None`, a score under the threshold, or any client error all count as **none**. A session then still answers every utterance that holds the name.

What each answer does:
- **act** and **reply** become the person's send, exactly as a typed send. Every refusal, risk stop and "Needs you" applies. A reply skips the planner and goes to Plan, which saves the planner's 1 to 3 s.
- **none** leaves no trace. The transcript is kept in the panel's memory only for 8 s. It is never sent to the session LLM, never stored in history and never logged. The decisions log keeps opaque keys only.
- After a none, the ghost pulses once. For those 8 s the ghost is a button, and a visible "Send what you said" chip sits next to it (on the pill, the opened island's run row and the folded mark). A click on either takes that utterance as meant for the agent. Words a capture cut off with no error are held the same way.

#### D.9 Self-grill

- **Choice: no change to the provider interface beyond optional prewarm.**
  - Objection: a realtime audio-to-model socket would be faster.
  - Why it survives: it would add a new destination and pass over every provider the person chose (D4). Today's frames already carry what the loop needs.
- **Choice: core computes stability, not providers.**
  - Objection: providers know their own stability best.
  - Why it survives: one helper serves every provider, the internal one included, at once. A provider hint can be added later if measurement shows the derived signal lags.
- **Choice: speculation stops at planning.**
  - Objection: acting on a stable partial would save another second.
  - Why it survives: a partial is not the end of what the person said. Acting on words they may still change would move their apps without consent. Endpointing adds a few hundred milliseconds, not seconds.
- **Choice: full duplex in v1, with the self-echo guard.**
  - Objection: echo cancellation differs by device, so the agent may hear itself and stop its own reply.
  - Why it survives: the owner asked for duplex (D10). Chromium's canceller has the reply as its reference, the guard drops the reply's own sound, and a device where the canceller fails falls back to the press for that session.
- **Choice: the addressee check fails closed to none.**
  - Objection: a person who does not say the name may be ignored.
  - Why it survives: an action nobody asked for moves the person's apps, and a missed one costs a repeat with the name. The pulse and click recover a miss.
- **Choice: the addressee check runs on the decision model, not the session LLM.**
  - Objection: the session LLM reads context better.
  - Why it survives: the check runs on every utterance, talk between people included. A session-LLM turn costs seconds and would put everyone's talk into the chat. The decision point is fast and bounded, and it drops what it rejects.
- **Choice: talk between people may reach the decision model.**
  - Objection: when the decision model is remote, that talk leaves the Mac.
  - Why it survives: this happens only with the strict `desktop_text` consent, whose Decisions card row names the provider. Without the consent only the name rule runs, and a local preset keeps the check on the Mac.
- **Choice: no speaker identification.**
  - Objection: knowing who spoke would separate the person from the room.
  - Why it survives: no provider reports speakers today, and voice prints are biometric data this RFC does not collect. An optional speaker hint on partials can come later (open question 13).

### E. Decision model fast path

#### E.1 Base

This part builds desktop RFC Phase 2 as written:

- `computer.task` in `DECISION_POINT_NAMES`;
- strict `desktop_text` consent (absent means no, with no copy of the browser's default-on exception);
- `dispatch_structured` over the split `_dispatch`, from the executor RFC section 3.5;
- the planner through `run_bg_oneliner(start_priority=FOREGROUND)`, whose model comes through `resolve_usable_model`;
- one decision and one dispatch in flight at a time, with `max_wait_s=0.5`;
- clicks through `accessibility`.

Plan turns stay routed by `model.route`.

#### E.2 Declared speed for edition models

- `DecisionModelEntry` gains optional `latency_ms: Optional[int] = None` and `max_in_flight: int = 1`. An entry that leaves `latency_ms` out is read as 1000 ms (`UNDECLARED_LATENCY_MS`).
- `validate_registry` bounds a declared value: `latency_ms` from 1 to the entry's `timeout_ms` (at most `MAX_TIMEOUT_MS` 5000), and `max_in_flight` from 1 to 8. `entry_speed` is the one reading, and `decisions.provider` builds the entry's spec from it.
- Defaults equal today's values, so no existing entry changes.
- Realtime and `voice.addressed` qualify on `gate.capabilities().latency_ms <= REALTIME_LATENCY_MS` (500), read from declared values, never from a provider's name.
- While the selected decision model does not qualify, Settings' Decisions card shows the point as "Model too slow", in the warning colour, and not as the active one. Consent is unchanged.
- A local preset counts only when its measured median is at most 500 ms.

#### E.3 Warm at summon

When Realtime is available, summon calls `gate.warm("computer.task", ...)` off the loop. This hides the 189 to 507 ms cold start measured on a real Mac (desktop RFC, Current state). While dictation is on, summon also warms `voice.addressed` in the background (`DesktopAgent.start_addressee_warm`), which opens nothing without that point's consent.

#### E.4 Auto pre-route

- In Auto, alongside the planner, one Noul goes to the decision model: "Is this a short task in one app?". It carries the request and the front app's name, and it needs `desktop_text` consent.
- At 0.3 or below, the planner is cancelled and the ask goes straight to Plan, which saves the planner's 1 to 3 s.
- At anything else, the planner's `fits` decides.
- A wrong "no" only makes the ask slower.

#### E.5 One threshold module

The yes, no and pick thresholds, the risk stop, the addressee thresholds and the budgets move into one module, `src/kiro_crew/decision_thresholds.py`, that `browser_harness` and `computer_use/desktop_agent` both import, so there is no second copy.

#### E.6 Fallbacks

- A step that returns `None`, misses the wait or raises `DecisionRefused` stops the run as Stuck. In Auto it goes to Plan with the run summary.
- "Needs you" and the person's own stop never hand off.
- No second decision lane: the session LLM never serves `computer.task`.
- Labels are clipped to the render `text_limit`, and the log keeps opaque keys only.

#### E.7 Self-grill

- **Choice: declared latency, not measured at run time.**
  - Objection: a provider can declare a speed it does not have.
  - Why it survives: built-in providers are declared the same way, a slow answer still misses the 0.5 s wait and counts as no answer, and the 2026-11-23 browser decision already reads speed from declared values.
- **Choice: a pre-route request on every Auto ask.**
  - Objection: it adds a decision call and its cost.
  - Why it survives: it runs in parallel with the planner, so it never adds latency. It runs only when Realtime is available, and it saves seconds on every ask that ends in Plan.

### F. Modules, routes and settings

| Side | New | Changed |
|---|---|---|
| Shell | `website/electron/native/ask-app/`, `runtime/desktop-agent/ask-app.js`, `scripts/ask-app-stage.js`, `scripts/mac-sign.js`, `build/entitlements.ask-app.plist`, `runtime/permission-guide/`, the `desktop-agent:open-ask-app`, `computer-use:grant-state` and `permission-guide:*` IPC | `deep-link.js`, `deep-link-handler.js`, `main.js`, `window-lifecycle.js`, `runtime/gateway/connect-flow.js`, `computer-use-grant.js`, `runtime/desktop-agent/index.js`, `package.json` (`beforePack`, `mac.sign`, `extraFiles`), packaging tests |
| Packaging | `packaging/desktop-ask-app.sh`, `packaging/signing/AskApp.entitlements`, `packaging/signing/verify-nested-apps.sh` | `packaging/signing/generate-manifest.py`, `sign.sh` and their tests |
| Gateway | `computer_use/annotation_proc.py`, `computer_use/annotation.py`, `computer_use/desktop_agent/{planner,moves,loop,decide,records,addressed}.py`, `dashboard/handlers/computer_use_settings_window.py`, `computer_use/settings_window_macos.py`, `stt/stability.py`, `dashboard/stt_stream_{wire,endpointer,local}.py`, the shared threshold module `decision_thresholds.py` | `overlay.py` (`own_windows`), `point_guard_macos.py`, `overlay_proc.py` (clamp), `decision_models.py`, `decisions/{consent,gate,provider}.py`, `platform/interfaces_runtime.py`, `speech_providers.py`, `core_stt_status.py`, `handlers/computer_use_desktop_agent.py`, `stt_stream.py` (split first) |
| Website | `PermissionsCard`, the `/desktop-agent/guide` route (`PermissionGuidePage`), the Ask row (`DesktopAgentAskAppRow`), the hands-free session and barge-in in the panel (`useHandsFreeSession`, `handsFree.ts`, `lib/spokenLines.ts`) | Computer Use panel, desktop agent setup card, panel, `useComposerVoice` capture constraints (`hooks/mic.ts`), `voicePlayback.ts`, `lib/autoSpeakSlots.ts`, the Decisions card |

- **New routes:** `GET /api/computer-use/desktop-agent/settings-window` and `POST /api/computer-use/desktop-agent/addressed`. Each is owner only, sits on the existing listener, and refuses app tokens and the shim credential.
- **Settings:** none added beyond the strict `desktop_text` consent scope of E.1, which the Decisions card's switch records. No config key, no keystone leaf and no electron-store key.
- **Line caps:** `agent.py` is untouched, because no MCP server is added. `stt_stream.py` is split before it grows, to 908 lines in #54861. `decisions/gate.py` (1,499 lines in #54861) stays under 1,600.

### G. Amendments to the desktop RFC

1. **Non-goals, "A built-in app":** the desktop agent is part of the shell (including the nested Ask app, which is a launcher and not an App Kit app), the website and the Computer Use package.
2. **Setup:** steps 4 and 5's Screen Recording steps become the Permissions card. The screenshot switch stays.
3. **8.2:** the vocabulary gains `show` and an optional `say`.
4. **8.1 item 3:** qualification reads the declared latency, an edition entry's included. A local preset counts only when its measured median is at most 500 ms.
5. **12:** code-owned paths never send input to System Settings. No `_dispatch` refusal is added.
6. **Phase 3:** element-keyed Show moves out of the `desktop_images` dependency. Image and Box answers stay behind it.
7. **Voice:** a hands-free, full-duplex voice session with the addressee check (D.6 to D.8) is added, and the decision points gain `voice.addressed`.
8. **Entry:** Settings, Computer Use gains the Ask row (A.1).

## Migration plan

**Proof rules for every phase**
- Use a proof build with its own bundle id under `dev.kiro.crew.` and its own `KIROCREW_HOME`, so the person's installed app and its grants are never touched.
- Check that the person is idle (HID idle time) before every step that activates an app or sends input.
- A person clicks every grant.
- Clean up afterwards: delete the proof build. The person removes its grants in System Settings.

**Phase 0: this RFC.**
- The RFC, the amendments in G, the decision records for D1 with D2 and D9, D3, D6 with D7, and D10 with D11, and the index row.
- Exit: accepted on `main`.

**Phase 1: the Ask app and its Settings row (A).** Exit criteria:
1. Settings, Computer Use shows the Ask row with Open. Open is disabled while Computer Use is off and hidden while the desktop agent is off. Open starts the Ask app and shows the panel.
2. Spotlight lists "Ask Kiro Crew", and LaunchServices holds only the bundled copy after a build. Whether the macOS 26 Apps view lists it is recorded.
3. With TextEdit in front, a Dock click shows the panel. TextEdit stays frontmost, the recorded front app is TextEdit, and the pointer has not moved.
4. With Kiro Crew not running, a click starts it without showing the dashboard window or the connection windows the last run kept open, and the panel shows when it is ready.
5. Quitting Kiro Crew quits the Ask app within 2 s. Quitting the Ask app quits only the Ask app: the panel and a live run are unchanged.
6. After an update from the proof feed, the Dock pin still opens the Ask app.
7. On the notarized universal build, `codesign --verify --deep --strict` and `spctl -a -vv` pass, `lipo -archs` lists both architectures, and `nm -u` holds no symbol outside the allowlist.
8. After the Ask app has run, the probe reports `this_app` named Kiro Crew, and no Privacy list shows the Ask app.
9. `kirocrew://ask?x=1`, `kirocrew://ask/more` and `kirocrew://ask/close` are refused. `kirocrew://ask` before setup opens the setup card.

**Phase 2: permissions (B).** Exit criteria:
1. No prompt appears at launch, at summon or while the card shows. Each prompt follows an Allow click.
2. Accessibility:
   - Allow opens the pane, and the guide sits under the System Settings window and follows it when moved.
   - Dragging the tile adds the app.
   - Turning it on closes the guide within 1 s, and the row reads Allowed.
3. Screen Recording: Allow raises macOS's prompt or opens the pane, and the guide works the same way. After the grant the row keeps Allowed beside Restart Kiro Crew, and after the restart it reads Allowed alone.
4. Quitting System Settings closes the guide within 1 s.
5. A file-access trace of Kiro Crew's processes during the flow shows no open of the TCC database, and the audit log shows no Computer Use call against System Settings.
6. A plain browser tab or a remote window offers the pane button only.

**Phase 3: voice (D.2, D.5 to D.8, with E.2 and E.3).** Exit criteria:
1. Over 10 summons, the median time to the first partial on a registered provider is lower with prewarm.
2. Spoken Plan replies start before the turn ends.
3. Full duplex, on built-in speakers at normal volume and on headphones:
   - over 20 spoken replies, no reply stops itself;
   - over 10 tries, talking over a reply stops it within 450 ms of the speech onset (300 ms of speech, then at most 150 ms), and listening goes on.
4. A scripted 10-minute conversation between two system voices, played through the speakers without the name: zero acts, zero replies, zero session-LLM turns, and nothing of it in history or in logs.
5. The same script with 10 requests mixed in, 5 with the name and 5 without: all 5 with the name are taken; the count taken without the name is recorded; the chat lines still cause zero acts.
6. Without `desktop_text` consent, only utterances that hold the name are taken.
7. A click on the ghost or on the "Send what you said" chip within 8 s after a none takes that utterance.
8. An utterance meant for the agent during a live run pauses the run before the steer.
9. A session closes after 5 minutes without an utterance meant for the agent, and the microphone indicator goes off.
10. All of these hold on one registered provider and one built-in provider.

**Phase 4: Realtime and the fast path (E with desktop RFC Phase 2, and D.3, D.4).** Exit criteria:
1. The desktop RFC's Phase 2 exit criteria.
2. An edition entry declaring 150 ms qualifies, and one declaring 1000 ms does not. The chip shows the reason.
3. The first decision after summon is measured warm and cold, and warm is faster.
4. An ask that ends in Plan reaches its first Plan token sooner with the pre-route than without, measured over 10 asks.
5. "Turn on dark mode" in Auto stops with "Needs you" and sends no input to System Settings.
6. `stable` frames arrive before the final, and the planner starts on one. A final that differs cancels the planner, and the audit log shows no move before the end of the utterance.
7. A hands-free endpoint on a registered provider does not fire while speech resumes.

**Phase 5: writing on the screen (C).** Needs Phase 4. Exit criteria:
1. A Guide run marks a button over TextEdit.
2. Neither `computer_get_state`'s image of that window nor a full-screen `screencapture` shows the mark or a note.
3. The front app and the pointer are unchanged.
4. A window raised over the target covers the ring. A note stays on its display edge.
5. A target on a second display is marked correctly, and the cursor clamp fix holds there. A note shows on the display that holds its element.
6. A note fades when the pointer enters it.
7. `global`, accessibility and `app_post` clicks still pass while a mark or a note is live.
8. `kill -9` of the gateway removes the marks and notes.
9. "Where is dark mode" marks the control in System Settings with zero input events sent to it.

## Backward compatibility

- `computer-use:ask-grant` now answers `screen_recording` (it answered `unsupported` before), and the card and its tests change in the same PR. "Ask macOS for Accessibility" becomes "Allow". Open System Settings stays for gateways this app does not own. The desktop agent card's Run check leaves with its Screen Recording step, and Run check stays on the Computer Use setup card and dialog.
- `deep-link.js` gains one link shape. The existing six are unchanged.
- `DecisionModelEntry` and `SttProvider` gain optional members whose defaults keep today's behavior. There is no `CONTRACT_VERSION` bump.
- `POST /api/stt/prewarm` keeps its 202 and its `provider_not_local` skip for a built-in provider. A registered provider without `prewarm` answers `provider_has_no_prewarm`.
- The STT socket gains a `stable` frame, which older clients ignore, and a `?endpoint=vad` start option. A stream without it keeps today's endpointing.
- The planner vocabulary gains `show`, `note` and `say`. A plan without them validates as before.
- The decision points gain `voice.addressed`, a data change.
- The Computer Use panel gains the Ask row. Nothing on it moves.
- No setting is added, removed or renamed. No existing route changes what it answers. Two routes are added: the frame read and the addressee check.

## Security considerations

**Who can start what**
- The desktop-agent routes, the frame read and the addressee check answer the owner's dashboard session only.
- Realtime and Guide runs start only from the person's send.
- The Ask app holds no token, no entitlement and no grant, and it spawns nothing.

**Where refusals happen**
- Every move still goes through `_dispatch`. Show uses read verbs only.

**Permissions**
- Every prompt follows a click checked in main.
- No accessibility request leaves the gateway without the grant, so a summon raises no alert (the one-contact rule, Current state).
- Nothing reads or writes the TCC database.
- Nothing sends input to System Settings. Its frame is the only thing read from it.

**Data that leaves the Mac**
- Unchanged from the desktop RFC. The pre-route request and the addressee check need `desktop_text` consent.
- Voice follows the person's voice settings.

**Hands-free voice**
- The microphone is open only inside a session the person opened, and the session closes after 5 minutes without speech meant for the agent.
- An utterance judged none is never stored, logged or sent to the session LLM. It reaches the decision model only under `desktop_text` consent.
- An utterance taken as meant for the agent is a send, with every refusal of a typed send.

**Failure behavior**
- The frame read answers `null` with the keystone off or unreadable, and 503 `frame_unreadable` when the window list cannot be read. A 503 closes no guide.
- The annotation child never raises and stops when Computer Use is turned off.
- Unknown link shapes are refused.

**Exposure**
- No new listener, port or ingress.

### Recorded residuals

- **The planner's `say` line can be steered by text in the target window.** This is bounded by: plain text, 80 characters, the fixed Kiro Crew style with the agent glyph, the same line in the panel, and no action taken from it.
- **Any local program can show the panel and focus its field through the link.** It can do nothing else: the link never listens, sends or stops.
- **An utterance from another person or a recording that holds the name is taken as meant for the agent.** This is bounded by every refusal, risk stop and "Needs you" of a send, by the island in view, and by Stop.
- **A click into the panel may still activate Kiro Crew.** This is desktop RFC open question 1.
- **Some display setups never draw protected windows,** so marks do not show there.

## Risks

- **Signing.** The first release-lane signature of `Contents/Applications` could fail at notarization. Mitigation: a dry run on the proof build before Phase 1 merges.
- **macOS versions.** Prompt behavior and pane names differ across macOS versions (14, 15 and 26). The card names rows by macOS's current words, and the proofs run on each supported major version.
- **Shared bundle id.** Stable and nightly Ask apps share a bundle id, which can confuse LaunchServices. The Ask app targets its containing bundle by path only.
- **Pinned tile during an update.** A pinned Ask tile clicked during an update swap may fail once. The person clicks again.
- **The guide trails a moving window.** Polling every 250 ms makes the guide lag a dragged System Settings window. This is accepted.
- **Echo cancellation.** Some speakers and rooms may defeat Chromium's canceller. The self-echo guard turns barge-in off per session there.
- **Addressee mistakes.** A wrong act is the costly failure, so the threshold favors none, and Phase 3 measures it on a scripted conversation.
- **Speculative planner turns cost tokens.** They start only on a stable partial, and a differing final cancels them.
- **Electron overlays.** The Electron full-display overlays may not be excluded from the point-guard walk (read from code, not run). If a real-Mac check shows a refusal under them, it is fixed in its own PR.

## Alternatives considered

- **A second Electron app.** Rejected: about 500 MB universal, a second updater and signing legs, a second Chromium and microphone grant, and version skew between the two apps.
- **Reusing the Electron binary under a second Info.plist.** Rejected: it needs an rpath rewrite, and Electron finds its helper apps from `CFBundleName`. It still boots a second Chromium, and no tooling supports it.
- **A launcher that exits after the hand-off.** It is kept as the fallback, but loses the Dock dot, Cmd-Tab and Quit (D1).
- **Copying the Ask app into `~/Applications` from the app.** Rejected: it writes outside the bundle and is never updated, and a copy outside its containing bundle quits at launch (A.7).
- **Giving the Ask app the grants.** Rejected (A.8).
- **A `screen_show` MCP tool on a new server.** Rejected: it would be a 12th LLM-facing Computer Use tool (C.10).
- **Drawing parsed out of agent replies.** Rejected: that is a hidden tool.
- **An Electron or Ask-app drawing layer, or element marks on a full-display layer.** Rejected (C.10).
- **Reading System Settings' accessibility tree, or using AppleScript, to place the guide.** Rejected: no AX grant exists yet during setup, it would be operating System Settings, and AppleScript raises an Automation prompt.
- **`CGRequestScreenCaptureAccess` from the gateway, or a native addon in Electron.** Rejected: the gateway call is pinned refused and would prompt from a background process. The shell has no native addons.
- **A realtime audio socket to the model.** Rejected (D.9).
- **Acting on a stable partial.** Rejected (D.9).
- **Press-only interruption in v1.** Rejected: the owner asked for duplex (D10), and the self-echo guard falls back to the press per session (D.7).
- **A session-LLM turn to judge every utterance.** Rejected (D.9).
- **Answering only when the name is said.** Kept as the fail-closed floor, not the design (D.8).
- **Qualifying a decision model by provider name.** Rejected: speed is read from declared values only.
- **A session-LLM lane for `computer.task`.** Rejected: that lane carries the judge's separate authority.
- **A System Settings refusal in `_dispatch`.** Rejected: it reverses the recorded behavior.

## Open questions (the implementer resolves each by measurement)

1. Does the macOS 26 Apps view list a `Contents/Applications` app? If it does not, keep the placement: Spotlight and the Dock still work, and `Frameworks` does worse.
2. Does hiding, handing activation back, then opening the link on resigning active or after the 0.5 s fallback, leave the panel key with the person's app active on each supported macOS? If not, main makes the panel key after the Ask app's deactivation.
3. Does a click into the panel activate Kiro Crew? If it does, return activation to the recorded front app on hide (desktop RFC open question 1).
4. When the macOS alert shows (only at main's first trust check, B.2), does it overlapping System Settings confuse people? If it does, drop the ask and keep the pane and the tile.
5. Does a zero-size `getSources` raise the Screen Recording prompt on each supported macOS? If not, use the Run check capture from the same click.
6. When does `getMediaAccessStatus("screen")` turn granted? If only after a relaunch, the close-on-System-Settings-close rule and the Restart state cover it.
7. Does the Privacy list accept a `startDrag` of the `.app` folder? If not, a tile click reveals the app in Finder (`shell.showItemInFolder`) so the person drags it from there. Measured on macOS 26.7.3: the drop reaches the Accessibility list, and macOS asks for Touch ID or the password before it changes the list.
8. Both lanes sign the nested app with an empty-dict entitlements plist (`AskApp.entitlements`, `build/entitlements.ask-app.plist`), pinned by `ask-app-packaging.test.js`. Does notarization accept it on the first real release-lane run?
9. On an ask launch macOS hands the link to `open-url` before `ready`, so the window is built hidden (A.4). Does that hold on each supported macOS? If not, the dashboard shows as well, which is harmless.
10. Which stable-partial parameters (consecutive partials, minimum age) keep cancelled speculations under one in five? Measure on a built-in and a registered provider.
11. Which pre-route threshold is right? Measure on a set of 50 labeled asks.
12. Does Chromium's echo canceller remove the reply on built-in speakers on each supported Mac and macOS version? If not on some, the self-echo guard's per-session fallback covers them.
13. Does any provider report speakers? If one does, add an optional speaker hint on partials and feed it to `voice.addressed`.
14. Which act threshold keeps wrong acts at zero on the Phase 3 script while taking most requests without the name? Measure on the script and on 50 labeled utterances.

## Spec and doc updates (same commits as the code)

- `docs/system-specs/modules/computer-use.md`: the desktop agent section, the grant section (Screen Recording asked from a click in main), a new "Drawing layer" section, and module-table rows.
- `docs/system-specs/modules/platform-context.md`: the new `DecisionModelEntry` fields and `SttProvider.prewarm`.
- `docs/system-specs/modules/stt-streaming.md` and `voice-streaming.md`: prewarm, `stable` frames, spoken replies, the hands-free session, barge-in and the self-echo guard.
- `docs/system-specs/modules/route-access.md`: the frame read.
- `docs/build/desktop-app.md`: the nested app, signing and the update path.
- `src/kiro_crew/docs/decisions.md`: `computer.task` and `voice.addressed`.
- The user-facing Computer Use guide and the built-in `computer-use` skill's desktop section.