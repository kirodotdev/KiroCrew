---
title: Ask Kiro Crew, a voice desktop agent in its own Mac app
status: draft
author: bolichen97
created: 2026-12-16
last-audited: 2026-12-20
audited-at: e029a1d964
doc-pr: null
implementation-prs: [54957, 54855, 54861, 56322]
tracking-issues: [54835]
supersedes: []
superseded-by: []
---

# RFC: Ask {{productName}}, a voice desktop agent in its own Mac app

**Status:** Draft. Acceptance requested from a maintainer: no maintainer has accepted this RFC as a whole. The owner decisions below are the maintainer's, restated on #54695. Built and on `main`: Part A, the Ask app and its Settings row (Phase 1), in #54957, with the Ask app's Quit ending the panel's listening in #56322; Part B, the permissions card and the guide (Phase 2), in #54855; and D.5 to D.8, the hands-free session (the voice half of Phase 3), in #54861. D.10, the place for a duplex voice provider, is built with no provider in it. Part C is built as C.0 changes it: the agent draws in an ordinary turn. Not built: D.2 (provider prewarm), D.3's stable partials, D.4 (early planning), Part C's Show, Note and Guide moves, and Part E apart from `voice.addressed`'s Model too slow row. #54861 took out, back to `main`'s behaviour, the provider prewarm and its warm at summon, the shared threshold module (E.5) and declared speeds for edition decision models (E.2); each can come back in its own pull request. For the built parts this RFC keeps the design intent and the reasons, and each section points to the spec that owns the shipped behaviour: [`computer-use.md`](../system-specs/modules/computer-use.md) ("The desktop agent (macOS)", "The hands-free voice session", "The permissions card and the guide"), [`stt-streaming.md`](../system-specs/modules/stt-streaming.md) ("The model-free endpoint"). Current state describes `main` before those pull requests, read at d59b8ba8e5, dcb669c3bf and 261733827d; the pointers were checked at e029a1d964. The one-contact rule is read from `computer-use.md` on `main` after #54882. The status moves to `partial` when a maintainer records acceptance here. This RFC amends the accepted [Computer Use desktop agent RFC](rfc-computer-use-desktop-agent.md), "the desktop RFC" from here on. Section G lists each amendment.

**Changed since, not signed off:** on 2026-12-22 the owner decided that no build ships the Ask app (Part A) for now, because an install or an update must not bring a second app that the person was not told about. The panel opens from the shortcut and the menu bar item. The source stays in the repository.

## Summary

The person clicks **Ask {{productName}}** ("Ask Kiro Crew" on the public build): the Open button beside the Computer Use switch in Settings, or the app in the Dock, in Spotlight or in Finder. A separate Mac app opens the desktop agent's panel over the app they were using. The Ask app has its own name, icon, bundle id, Dock tile, Cmd-Tab entry and Quit. It ships inside the desktop app and updates with it.

There are six parts:

- **A. The Ask app.** A small native app nested in `KiroCrew.app`. It never captures, never sends input, never asks macOS for a permission and never starts the gateway. It hands off to the running desktop app through one payload-free link. All grants stay with Kiro Crew.
- **B. Permissions.** One card lists Accessibility and Screen Recording, with an Allow button on each row. A prompt appears only after that click. A small guide then sits under System Settings' list. It holds a tile of the app that the person can drag into the list. It closes when the grant is given or when System Settings closes. We never click, type or toggle anything in System Settings.
- **C. Writing on the screen.** A click-through drawing layer owned by the gateway, over every app. The desktop agent's own chat writes and draws on it in an ordinary turn, with two tools of its own (C.0).
- **D. Voice.** Hands-free, full-duplex voice across the whole computer, through the speech provider seam (the providers an edition registers and the built-in ones). The panel keeps listening while it speaks, and the person can talk over a reply to stop it. Each utterance that ends is first judged as meant for the agent or not, so people talking to each other get no answer and no action. This RFC also adds an optional provider prewarm, a stable-partial signal computed in core, early planning while the person speaks, and spoken replies streamed one sentence at a time.
- **E. Decision model fast path.** Realtime from the desktop RFC (its Phase 2), with four additions: edition decision models declare their speed, the decision model is warmed at summon, Auto sends long asks to Plan early, and the browser and desktop loops share one set of thresholds.
- **H. The person's sessions.** The desktop agent reports on the person's sessions, finds one from a loose description and opens it in the main window. The panel does not change.

What this RFC does not add or change:

- no 12th tool, no new MCP server, and no change to the 11 `computer_*` tools. No new LLM-facing tool, with two exceptions, both for the desktop agent's own chat alone. Part H gives it three read-and-open tools: `sessions_overview`, `sessions_find` and `open_in_app`. Part C gives it `screen_draw` and `screen_clear`. They are not a 12th `computer_*` tool and not an MCP server. Every other chat refuses them, and they add no listener. A third since 2026-12-30: the voice model of D.11 has a few tools that start and steer chats. No agent and no chat sees them;
- no `computer_use.*` scope, capability row or approval ordinal;
- no prompt except from the person's click on a step;
- no read or write of the TCC database, and no input event sent to System Settings;
- no hardcoded model id, no new Python dependency, no new regex in product code, and no new listener or port.

## Owner decisions

The repository owner decided these points. This RFC designs within them.

Decided by the owner on 2026-12-22, not signed off on this page yet: Ask {{productName}} is not finished, so it is a feature preview (`ask_kiro_crew`), off by default, that the person turns on in Settings, Developer, Feature Previews. While it is off, no way in shows, no new run starts, and the `kirocrew://ask` link opens that switch. No build ships the Ask app (above), so with the preview on the ways in are the shortcut and the menu bar item. Every other section describes the design with the preview on.

Decided by the owner on 2026-12-23, not signed off on this page yet: Ask {{productName}} leaves a place for a real duplex voice backend that is built elsewhere. {{productName}} builds the interface and no backend, and the agent stays the one that thinks and acts. D.10 holds the contract. This changes three earlier lines of this RFC: D.9's first choice, a Non-goal and a rejected alternative.

Decided by the owner on 2026-12-28: the public edition may let the person set up a full-duplex voice of their own on AWS, and giving an AWS profile is enough. So {{productName}} builds one backend after all, Amazon Nova Sonic, on the contract of D.10, which does not change. This changes the decision of 2026-12-23 ("builds the interface and no backend"). Recorded in [`docs/decisions/2026-12-28-the-public-edition-lets-a-person-set-up-a-full-duplex-voice-in-their-own-aws-account.md`](../decisions/2026-12-28-the-public-edition-lets-a-person-set-up-a-full-duplex-voice-in-their-own-aws-account.md).

Decided by the owner on 2026-12-30, not signed off on this page yet: a speech-to-speech model must not be used as speech to text. The live voice may be a foreground agent: it talks with the person by itself, it does short steps in apps itself, and hands work to {{productName}}'s agents, which report back. This changes the decisions of 2026-12-23 and 2026-12-28 for this mode alone ("the agent stays the one that thinks and acts", and the contract of D.10 "does not change"), one exception to "No new LLM-facing tool", a Non-goal and a rejected alternative. The mode is a second, clear choice of the owner beside the provider. Without it everything in D.10 stands. D.11 holds the change.

Decided by the owner on 2026-12-25, not signed off on this page yet: "the Orb says it can not draw on the screen; I want it to write and draw on the whole screen". The agent draws in an ordinary turn, for D3, when the person asks it to write, draw, mark or point, or asks where something is or how to find it on the screen. This changes Part C, whose only way to draw was a move of a loop that is not built, and one Non-goal. C.0 holds the change.

Decided by the owner on 2026-12-28, not signed off on this page yet: in a voice conversation, the first sentence after the person starts it needs no name, and neither does the next one after a reply, when no decision model answers. Known and accepted: words said to somebody else in that time may go to the agent. This changes D.8's fail-closed rule and one answer of D.9.

Decided by the owner on 2026-12-30 ([record](https://github.com/kirodotdev/KiroCrew/pull/62828#issuecomment-8218242168)): "都去掉 用户不想要自然会说" (remove them all; if the user does not want it, they will say so). A drawing stays until the person ends it, and the agent may clear its own when it no longer helps. This changes C.4 and C.6; C.0 holds the change.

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
| D12 | It reports on all of the person's sessions, finds one from a fuzzy description and opens it in the app. The UI does not change: a report is spoken or written in the chat, not shown in a new view. |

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
- A drawing tool for any chat but the desktop agent's own, a free colour, font or image, a filled shape, or drawing parsed out of agent replies. (Until 2026-12-25 this line refused every model-facing drawing tool. The owner asked for one, and the desktop chat could only say that it cannot draw.)
- Driving, reading the accessibility tree of, or sending input to System Settings during setup. Toggling a privacy switch for the person.
- Changing what an ordinary chat or a Plan turn may do. The recorded "What no longer refuses" behaviour (`computer-use.md`) stands.
- Listening while no voice session is open, or a wake word detected on the device. A voice session opens only from the person's click or shortcut.
- Telling people apart by enrolled voice prints.
- A realtime audio socket to the model that thinks or acts, or a voice destination the person did not choose by name. D.10 leaves a place for a duplex voice provider that hears and speaks for the agent. (Changed by the owner on 2026-12-30: a model that talks and hands work over, D.11.)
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

- Settings, Computer Use gains an Open button for Ask {{productName}}, and the Computer Use switch keeps its place (D9). Open starts the Ask app the same way a Dock click does.
- Ask {{productName}} is its own app to the person: its own name and icon, listed in Spotlight, kept in the Dock, and with a Dock dot, a Cmd-Tab entry and Quit while it runs.
- A click shows the same panel as a shortcut press over the app the person was in, and that app stays in front. The click never starts listening, never sends and never stops.
- Quit ends the panel's listening, as a hidden panel does. A live run or Plan turn goes on. Quitting Kiro Crew also quits the Ask app.
- The person never sees "Ask {{productName}}" in a Privacy list. The grant they give is Kiro Crew's (A.6).

The shipped behaviour: [`computer-use.md`, "The desktop agent (macOS)"](../system-specs/modules/computer-use.md#the-desktop-agent-macos), **The Ask app** and **The panel**.

#### A.2 Bundle and identity

The Ask app is nested in the desktop app's `Contents/Applications`. Its bundle id is the containing app's id plus `.ask`, and its name is "Ask" plus the containing app's name, so the self denylist covers it with no new row. It holds no entitlements. The shipped layout: **The Ask app**, and [`desktop-app.md`, "The nested Ask app (`Contents/Applications/`)"](../build/desktop-app.md#the-nested-ask-app-contentsapplications).

#### A.3 The hand-off link

- The Ask app hands off to the desktop app through a payload-free link, and its Quit opens a second one. A link carries nothing, and the shell hands it to the desktop agent's owner, never to the dashboard.
- The shell compares the string it was handed with each link and never parses it as a URL, so every other spelling and every other path is refused. There is no regex.
- The summon link shows the panel, as the tray's Ask item does. It never starts listening, never sends, never stops and never changes a setting. When the desktop agent cannot be used, it opens Settings, Computer Use instead, or the preview's switch while the preview is off.
- The quit link ends the panel's listening, as a screen lock does. A run goes on.
- The Ask app opens a link at its own containing bundle, found by path alone. It never resolves the app by scheme or bundle id, because stable and nightly share both, and it never sends an Apple Event, because that would raise an Automation prompt. It reads no file outside its own bundle, so it raises no folder prompt.

The shipped behaviour: **The Ask app**.

#### A.4 Lifecycle

- On a launch, a Dock click or Cmd-Tab, the Ask app hides itself and gives activation back to the app the person was in, never to its containing app. Only then does it hand off, so the person's app is in front again when the panel shows.
- It keeps running hidden and polls nothing.
- It quits when its containing app exits, and no path leaves it running without that app.
- On the person's Quit it first tells its containing app, while that app runs, so the panel ends its listening. With the containing app not running it opens nothing, because the link would start it.
- If Kiro Crew is not running, the link starts it in the background through LaunchServices, so Kiro Crew stays its own responsible process. That launch builds the dashboard window hidden, and the panel shows once the gateway serves.

The shipped behaviour: **The Ask app** and **When the panel window hides.**

#### A.5 Build, signing and update

- Every macOS pack builds the Ask app with that pack's own id, name and icon, and stages it where Spotlight does not index it, so macOS never registers the staged copy as a second app.
- Both signing lanes sign it as its own nested app with an empty entitlements set, and both verify it on its own.
- It is part of the desktop app's bundle, so an update replaces it with the rest of the bundle, and a Dock pin keeps its path.

The shipped build: [`desktop-app.md`, "The nested Ask app (`Contents/Applications/`)"](../build/desktop-app.md#the-nested-ask-app-contentsapplications).

#### A.6 Grant identity

| Process | Started by | macOS holds responsible | Touches TCC |
|---|---|---|---|
| Ask app | LaunchServices | itself | never: no AX, CG capture, AVCapture or TCC call |
| Kiro Crew main | LaunchServices | `KiroCrew.app` | asks Accessibility and Screen Recording from a click; microphone |
| Gateway, probe, cursor and annotation children | main, then the gateway | `KiroCrew.app` | Accessibility reads and actions, single-window capture |

Two pins keep the Ask app out of the grant chain: the build refuses any import outside an exact allowlist, and on a real Mac the probe still names Kiro Crew as the holder after the Ask app has run. The shipped pins: **The Ask app**.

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
  - Why it survives: a Dock dot, a Cmd-Tab entry and Quit are what make it "a separate app" to the person (D1). The process polls nothing, and it quits with Kiro Crew. The launcher that exits stays the fallback if real-Mac checks show a problem.
- **Choice: grants stay with Kiro Crew.**
  - Objection: the comparable product lists its agent under its own name in Privacy, and a person who clicked "Ask" may look for "Ask" there.
  - Why it survives: the process that captures and sends input is the gateway, which is a child of Kiro Crew. To give the Ask app the grants, the Ask app would have to spawn the gateway. Every existing grant would then read missing, prompts would name a bundle buried in a package, and two holders would compete for one gateway. The guide's tile names and shows Kiro Crew, so the person grants the right app.
- **Choice: a payload-free link that any local program can open.**
  - Objection: any program on the Mac can show the panel.
  - Why it survives: any program can already open `kirocrew://` and raise the window. The link carries nothing, and the panel answers it only by recording the summon and focusing its field: it starts no listening, sends nothing, stops nothing and changes nothing. The quit link does no more than a screen lock, which any program can also start: it ends listening and stops a reply, and a run goes on. An authenticated channel would need a secret in a bundle that any user process can read.
- **Choice: it hides itself before handing off.**
  - Objection: the person clicked the Ask app, so it should be the active app.
  - Why it survives: the panel's target is the app the person was in, and the panel already takes keys without activating Kiro Crew. If the Ask app stayed active, the person's app would lose key status and the summon could pick the wrong target. So it hands activation back to that app before the link opens, and the summon's front-app read passes over the Ask app even while it is still active: it has no window, and its id is a Kiro Crew one.

### B. Permissions card and the System Settings guide

#### B.1 The card

- One card titled Permissions with two rows, Accessibility and Screen Recording, each with Allow, or Allowed once the grant is given (D6). Each name keeps macOS's word, and an info tip says what the grant lets the app do, so the row itself shows no line.
- One component renders it in two places: in Settings, Computer Use, in place of the separate Accessibility and Screen Recording steps, with the screenshot switch kept as its own toggle; and in the panel, while a grant still needs the person.
- The rows show the holder's own readings, Kiro Crew main's, never the probe child's. They are read when something may have changed them, never on a timer.
- When a grant applies only after a relaunch, the row keeps Allowed beside **Restart Kiro Crew**.
- A read that fails shows one short line with Retry in place of the rows.
- The card is offered only when this app spawned the gateway. Otherwise the existing step that names the holder, with Open System Settings, stays as it is.

The shipped behaviour: [`computer-use.md`, "The permissions card and the guide"](../system-specs/modules/computer-use.md#the-permissions-card-and-the-guide), **The card**.

#### B.2 Allow

Both rows use the existing grant channel, with its existing checks: a real click on the local dashboard, and this app owning the gateway.

**Accessibility.** Allow asks macOS from main. Unless the grant is already given, main then opens the exact Accessibility pane and shows the guide (B.3).

The one-contact rule (Current state) holds in main as in any process. macOS shows its Accessibility alert only when the ask is main's first trust check. When an earlier plain read in main came first, macOS has already listed Kiro Crew in the Accessibility list, switched off, and the ask shows nothing. Either way the pane and the guide follow, and the person turns the switch on.

Measured on a real Mac (macOS 26.7.3, #54855 head 9fc67b36aa):
- The gateway's probe child made the first trust check at launch. It listed the app switched off with no alert.
- Main's first Allow still showed the alert, and so did the first Allow after a relaunch. The rule is per process, not per app.
- After Allow the app is already in the list, switched off. So the guide leads with turning the switch on, and keeps the tile for an app that is not listed.
- Dropping the tile into the Accessibility list made macOS ask for Touch ID or the password. That is macOS's own check, and the person answers it.

**Screen Recording** (new; before #54855 this grant had no ask). Allow asks from main through a zero-size enumeration of capture sources whose result is dropped unread, so no pixels are requested. Then the pane and the guide follow, as for Accessibility.

The gateway asks for nothing, and its pin against prompting calls is unchanged.

The shipped behaviour: the same section, **Allow**.

#### B.3 The guide window

- The guide is a small Kiro Crew window that sits under System Settings' list and does not take focus from it (D7). Its title is Kiro Crew, so the self denylist covers it.
- It names the grant, points up at the list, and holds a close button and one tile of the app with a caption: turn on the app's switch, or drag the tile in when the app is not listed.
- Main starts the drag of the app's own bundle, which main finds itself and never takes from the page. The person does the drag and the switch. We send nothing to System Settings.
- One guide shows at a time. A second Allow replaces it.
- When the tile cannot be read, the guide offers Retry and Ask the agent. Ask the agent loads nothing into the guide: it stages the prompts for a fresh chat in the main window and sends nothing, and the guide closes only when that window says yes.

The shipped behaviour: the same section, **The guide**.

#### B.4 Where it sits

- While the guide shows, main reads System Settings' window frame through an owner-only route on the gateway. The read takes bounds only, never a window name, the accessibility tree or pixels, and it sends no input.
- It reads only System Settings' own windows, and it fails closed: with Computer Use off, or its state unreadable, it answers no frame. A window list it cannot read is an error, never "no frame", because the guide closes on no frame.
- The guide sits centered under the window's app list, or inside the window's bottom margin when there is no room below the window. Until a frame arrives, it sits at the bottom center of the display under the pointer.

The route's label is in [`route-access.md`, "Picking an action name"](../system-specs/modules/route-access.md#picking-an-action-name).

#### B.5 When it closes

- the grant reading granted, or Restart for Screen Recording;
- the frame read finding no System Settings window for a short while after it found one (System Settings closed, quit, minimized or moved to another Space);
- the person's close button;
- the main window's yes to the guide's Ask the agent (B.3);
- the window going away;
- a time limit.

A read the gateway did not answer counts toward no close, so a stalled gateway leaves the guide in place. It never reopens by itself.

#### B.6 Copy

Product copy is minimal (D8): short imperative labels and no explanatory paragraphs. The why lives in the Computer Use guide. The shipped strings are in the catalog, named in [The permissions card and the guide](../system-specs/modules/computer-use.md#the-permissions-card-and-the-guide).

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

#### C.0 What is built, and how it differs from C.1 to C.10

The agent draws in an ordinary turn, when the person asks it to write, draw, mark or point, or asks where something is or how to find it on the screen, and for no other answer. It has two tools of the desktop agent's own chat, offered and refused as Part H's are: `screen_draw` and `screen_clear`. [`computer-use.md`, "Writing and drawing on the screen"](../system-specs/modules/computer-use.md#writing-and-drawing-on-the-screen) owns the behaviour. Where this table and a later section differ, the table holds. C.2 and the Show and Note moves stay a design for the loop, which would draw through the same layer.

| Section | Designed | Built, and why |
|---|---|---|
| C.1 | A ring and a caption from a move of the loop. No tool | A closed list of kinds (text, line, arrow, circle, box, path, ring), colours, widths and sizes, named by the model. The loop does not exist, and the owner asked the agent itself to draw |
| C.3 | One window above the target | One window per display, at a level over application windows and under the panel, menus, notifications and macOS's own alerts, so those cover a drawing without a rule |
| C.4 | Marks ordered above the target window | Marks of a window share the display's layer, so they follow that window, and are hidden while it is away or covered there. An element is read again first, and refused when it is not surely the same |
| C.5 | One line of 80 characters on a pill | Three lines of 80, with an edge and no pill: nothing is ever filled. Each text, and each call's strokes, carry the ghost |
| C.6 | One drawing, 6 s, gone with the turn | A call adds items. They have no time unless the call gives one, and that has no upper limit. As built since 2026-12-30, see below |
| C.8 | Reads and draws on System Settings | Strokes only. No text over it, and everything is hidden while a password field has the focus (macOS says that secure keyboard entry is on) or a macOS security or permission window is open |
| C.9 | Notes at a screen edge that fade under the pointer | Text where the agent puts it. The process reads no pointer; clicks go through |
| - | Not said | No approval card for the two tools in this chat, in any mode but one that runs only proven reads. Decided on 2026-12-25. The bounds make it safe, not consent: clicks go through, the ghost, an end by a clear and by Stop, hidden beside a password field or a prompt, no text over System Settings |
| C.10 | No model-facing drawing tool, since the Computer Use row would expose a 12th tool | The tools are no `computer_*` tools and that row does not expose them. The policy of one chat gives them, and the 11 stay frozen |

**As built since 2026-12-30: what ends a drawing.** Until then a drawing also ended at the agent's next action, at Pause, at another chat's ask, when a turn failed, when the screen was locked or its displays changed, when the window moved or the person clicked, typed or scrolled, and half a second after the last read of the screen. The owner saw a ring of 60 s go at once and decided ([record](https://github.com/kirodotdev/KiroCrew/pull/62828#issuecomment-8218242168)): "都去掉 用户不想要自然会说" (remove them all; if the user does not want it, they will say so). So C.6 no longer holds, and neither does the last rule of C.4. A drawing ends by the person ("clear it", Stop, Computer Use or Ask {{productName}} turned off, the chat closed), with its display, or with the gateway. The agent may clear its own drawing too when it no longer helps. A time ends it only when the call gave one. No time by default follows from these words; the owner did not spell it out: the first cut had 15 s by default and an hour at most, which nobody had asked for. A mark on a window follows it and is hidden while the window is away. One exception is for safety: beside a password field or a macOS security or permission window every drawing is hidden, and comes back.

#### C.1 What is drawn and who decides

- A **ring** around one element, and one **caption pill** with an arrow to it.
- They come from a **Show** move in the desktop agent's closed move set. The decision model picks the element from the same `target` Choice over accessibility elements. The caption is the plan's optional `say` line.
- Nothing else draws. A Plan turn draws nothing new: its reply is in the panel and the agent cursor shows its actions.
- Drawing adds no LLM-facing tool. The model supplies no colors, fonts, shapes, images or URLs. The one LLM-facing addition in this RFC is Part H's three read-and-open tools for the desktop agent's own chat (`sessions_overview`, `sessions_find` and `open_in_app`). They are not a 12th `computer_*` tool and not an MCP server, every other chat refuses them, and they add no listener.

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

A drawing that was hidden is never shown again. (Not as built: C.0.)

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

- With Speak replies on, Plan replies are spoken a sentence at a time as they stream, not after the reply ends. When the gateway cannot synthesize, the webview's own speech reads them in order.
- Each sentence is its own synthesis request, so only the sentence that plays is marked as playing, which the self-echo guard reads (D.7).
- In voice mode a Guide run's `say` line and a Note's first line are spoken too (Part C).
- Any Stop stops playback, in every mode.

The shipped behaviour: [`voice-streaming.md`, "Dashboard auto-speak"](../system-specs/modules/voice-streaming.md#dashboard-auto-speak).

#### D.6 Hands-free session

- A voice session opens only from the person's press: the panel's switch to voice, or the shortcut while voice is chosen. It needs voice input ready, streaming on and Computer Use on. Otherwise the same press starts one plain capture into the field, because only a stream's endpoints end an utterance.
- It stays open across turns, and the panel does not hide after a run ends.
- Each utterance ends at the model-free endpoint, from the pause alone. Nothing but the speech recognizer hears it before the addressee check (D.8).
- One capture serves the whole session.
- While the session listens, one control takes the voice switch's place, so the row gains no control. **Stop listening** ends the session and sends nothing. While a reply is read aloud, the same control is **Stop reading** and stops only the reply: the session listens on.
- The panel never listens while its window is hidden or the screen is locked. The Ask app's Quit ends its listening the same way (A.4).
- The session closes when the person stops it, switches to typing or types in the field, when the panel hides or the screen locks, when Computer Use or streaming turns off, on a voice error or a capture that cannot start again, and after a while with no utterance meant for the agent.
- The panel stays a window of Kiro Crew main, so the microphone grant stays Kiro Crew's and the Ask app needs none.

The shipped behaviour: [`computer-use.md`, "The hands-free voice session"](../system-specs/modules/computer-use.md#the-hands-free-voice-session), and [`stt-streaming.md`, "The model-free endpoint"](../system-specs/modules/stt-streaming.md#the-model-free-endpoint).

#### D.7 Full duplex

- The microphone stays open while a reply plays, with the browser's echo cancellation on. The reply plays in the same renderer, so the echo canceller has it as its reference (open question 12 measures this).
- **Barge-in.** Speech over a playing reply stops the reply, and listening goes on.
- **Self-echo guard.** Words that are the reply's own sound never stop the reply and are never sent by themselves: they are kept for a click, as a none is (D.8). Only words that played count, never a line still waiting to play. The check is a token overlap, with no regex.
- When the guard finds that the echo canceller is not holding on a device, barge-in by voice turns off for that session, and the press keeps working. This is never worse than press-only.
- **During a live run.** An utterance meant for the agent goes in as a steer, as typed words do, and nothing pauses the run. A pause is sticky until Resume and refuses every action, so a spoken correction would leave the run unable to act on it. As built, one said while an approval card is open waits for the card's answer and does not decline it.
- **Until the send.** Otherwise the words are a request, and the session that judged them owns them until the request is sent. A session that ends first sends nothing and puts the words back in the field.

The shipped behaviour: the same section, **Full duplex.** and **What happens to it.**

#### D.8 Speech meant for the agent

Every ended utterance in a hands-free session, apart from the name alone (below), gets one answer: **act** (do something on the computer), **reply** (a question or remark for the agent), or **none** (people talking to each other, a radio or video, the agent's own voice).

- Rules in core run first, before any model. The agent's own voice is never sent by itself (D.7). An utterance that starts with the agent's name, or with a greeting and then the name, is meant for the agent, and only that address is removed. The name said anywhere else is a mention, not an address. The name alone sends nothing and opens a follow-up window. An utterance soon after a bare name, or after a whole reply that ended on a question and played to its end, is meant for the agent as a follow-up.
- Anything else goes to the decision model at a new point, `voice.addressed`, with one Choice over act, reply and none. It needs the strict `desktop_text` consent (E.1), and it asks only a decision model fast enough to answer in time. Act's bar sits well above reply's, so a wrong act is much rarer than a missed one.
- It fails closed: no consent, no fast enough model, no answer in time, a low score or any error counts as **none**. A session then still takes each utterance that starts with the name and each follow-up.
- **Changed by the owner on 2026-12-28.** Recognizers often write "Kiro" as another word, so the name alone is a weak sign, and the person's own press to start is a stronger one. As built: when no decision model answered (no consent, no fast enough model, no answer in time, an error), the first utterance that begins within 8 s after the person started listening goes to the agent without the name. So does the first one within 8 s after a whole reply, whatever it ended with. The window takes one utterance, the echo rule stays ahead of it, and a capture the session starts by itself opens none. A low score of a model is still **none**.
- **Reversed by the owner on 2026-12-30.** This part is gone. The person opens the session and sees that it listens, so everything said in it is for the agent. In one conversation of 4 minutes the check answered 25 times about words that were all meant for the agent; the bars above would have held 15 of them, and a wrong **none** came at 0.85. As built: no model and no rule judges an utterance. Each phrase is sent as it ends, and what the person says next joins the same request. Only the agent's own voice (D.7) is not sent: it is dropped, and the ghost pulses once. The decision point `voice.addressed`, its `desktop_text` scope, its Settings row, the windows and the button for kept words are removed. Accepted cost: words said to somebody else in the room reach the agent; tool approvals still apply, and Stop listening ends it.

What each answer does:
- **act** and **reply** become the person's send, exactly as a typed send. Every refusal, risk stop and "Needs you" applies. A reply skips the planner (Phase 4) and goes to Plan. Until Phase 4 builds the planner, an act is a send to Plan as well.
- An answer that arrives after a later utterance went to the agent sends nothing, so it never sends an instruction after the correction said since.
- **none** leaves no trace. It is kept only briefly in the panel's memory, and it is never sent to the session LLM, never stored in history and never logged.
- After a none, the ghost pulses once, and for a short while one button shows the kept words. A press on it takes that utterance as meant for the agent. No row gains a control.

The shipped behaviour: the same section, **Who an utterance is for.** and **What happens to it.**

#### D.9 Self-grill

- **Choice: no change to the provider interface beyond optional prewarm.**
  - Objection: a realtime audio-to-model socket would be faster.
  - Why it survives: today's frames already carry what the speech-to-text and text-to-speech providers need. A duplex backend does not fit those two, so it gets an interface of its own beside them (D.10, the owner's decision of 2026-12-23). It passes over no provider the person chose (D4): it runs only after the person picks it by name.
- **Choice: core computes stability, not providers.**
  - Objection: providers know their own stability best.
  - Why it survives: one helper serves every provider, the internal one included, at once. A provider hint can be added later if measurement shows the derived signal lags.
- **Choice: speculation stops at planning.**
  - Objection: acting on a stable partial would save another second.
  - Why it survives: a partial is not the end of what the person said. Acting on words they may still change would move their apps without consent. Endpointing adds a few hundred milliseconds, not seconds.
- **Choice: full duplex in v1, with the self-echo guard.**
  - Objection: echo cancellation differs by device, so the agent may hear itself and stop its own reply.
  - Why it survives: the owner asked for duplex (D10). Chromium's canceller has the reply as its reference, the guard keeps the reply's own words from stopping the reply or being sent by themselves, and a device where the canceller fails falls back to the press for that session.
- **Choice: the addressee check fails closed to none.** Reversed by the owner on 2026-12-30 (D.8).
  - Objection: a person who does not say the name may be ignored.
  - Why it survives: an action nobody asked for moves the person's apps, and a missed one costs a repeat with the name. The pulse and click recover a miss.
  - Changed on 2026-12-28 (D.8): a model's **none** still holds the words. With no model to answer, one sentence after the person's start and one after each reply now go through without the name, so that a request is not ignored because its name was heard wrong. The owner accepted that a sentence said to somebody else in that time may go too. Every refusal, risk stop and "Needs you" of a send still applies.
- **Choice: the addressee check runs on the decision model, not the session LLM.**
  - Objection: the session LLM reads context better.
  - Why it survives: the check runs on every utterance, talk between people included. A session-LLM turn costs seconds and would put everyone's talk into the chat. The decision point is fast and bounded, and it drops what it rejects.
- **Choice: talk between people may reach the decision model.**
  - Objection: when the decision model is remote, that talk leaves the Mac.
  - Why it survives: this happens only with the strict `desktop_text` consent, whose Decisions card row names the provider. Without the consent only the core rules of D.8 run, and a local preset keeps the check on the Mac.
- **Choice: no speaker identification.**
  - Objection: knowing who spoke would separate the person from the room.
  - Why it survives: no provider reports speakers today, and voice prints are biometric data this RFC does not collect. An optional speaker hint on partials can come later (open question 13).

#### D.10 A place for a duplex voice provider

A duplex backend hears the person and speaks in one session. This part is the contract such a backend can build against. Core has the place and, as built, one such provider, Amazon Nova Sonic in the person's own AWS account (below). None is on until the owner picks it, so nobody hears a change before that. Core reads an edition's providers once, at boot. With none picked, or when one fails, voice runs as D.1 to D.8 say.

**What stays ours.** The agent writes every word that is spoken. Core decides who an utterance is for (D.8), redacts text before it is spoken, and stops a reply (D.7). The provider gets the microphone's audio and the text to speak. It gets no tool that acts, no screen and no chat history.

```python
class DuplexProvider(Protocol):
    name: str
    ends_utterances: bool           # True: the backend ends a turn; False: core's silence endpoint does
    async def check(self, config) -> ProviderStatus: ...
    def open_session(self, config) -> DuplexSession: ...

class DuplexSession(Protocol):
    async def start(self) -> str | None: ...                      # None, or why it cannot start
    async def send_audio(self, pcm16_16k: bytes) -> bool: ...     # mono; False once it takes no more
    async def say(self, say_id: str, text: str) -> None: ...      # one sentence, already redacted
    async def interrupt(self) -> None: ...                        # stop all speech asked for so far
    async def end_audio(self) -> None: ...                        # the microphone ended: last transcripts, then the end
    def events(self) -> AsyncIterator[DuplexEvent]: ...
    async def close(self) -> None: ...                            # safe to call twice
```

| Event | Fields | Meaning |
|---|---|---|
| `Transcript` | `text`, `final` | What the person said, in their words, never a model's summary of it |
| `UtteranceEnd` | none | The person's turn ended. Only from a provider with `ends_utterances` |
| `Speech` | `say_id`, `text`, `pcm16`, `sample_rate` | Audio for one `say`. `text` is what is about to be heard, set on its first piece and empty on the rest |
| `SpeechEnd` | `say_id`, `reason` | `done`, or `interrupted` when the backend stopped it by itself |
| `Ended` | `code`, `message` | The session is over. `code` is `done`, or a short fixed word for a failure; `message` holds no transcript |

An edition registers providers in `SpeechProviderRegistry` through an optional `duplex_providers()`, on the terms of the other two: only added, never replacing a built-in name, and never loaded from config. The names follow the live model seam proposed in [#58051](https://github.com/kirodotdev/KiroCrew/pull/58051) (`send_audio`, `events`, `Transcript`, `Speech`, `Ended`), so one adapter can serve both. That proposal lets its model act; this contract does not. D.11 adds one that does, beside it.

**Two rules keep the agent the one that thinks.**
1. **Core plays only speech it asked for.** A `Speech` with no `say_id`, an unknown one or a stopped one is dropped.
2. **The words must be the agent's.** Core compares `text` with the sentence it sent, character by character and without a regex. Only white space, the form of quotes, a missing full stop or exclamation mark at the end, and a whole number that stands alone written as English words may differ. A sentence with more than words, whole numbers and sentence punctuation is never given to the backend and goes to text-to-speech at once. When they differ, or no audio comes in 1.5 s, that audio does not play, and the sentence goes to the text-to-speech provider.

One contract then serves both kinds of backend. One kind reads text aloud. The other is a speech-to-speech model that answers by itself. Its adapter may give the model one tool that passes the person's request on, and return the agent's words as that tool's result, with the instruction to read them as written. The tool stays inside the adapter: core sees a `Transcript`, sends `say`, and applies the two rules. What such a model says by itself ("let me check", an answer of its own, a shorter version of the reply) is not played. The chat always shows the agent's own text.

**One turn.** (1) The person opens a voice session. Core checks the caller and the person's choice, calls `start()`, and sends audio. (2) `Transcript` events fill the caption. (3) The utterance ends. (4) Core judges who it is for. (5) Words for the agent become the person's send, as in D.8. (6) Each sentence of the reply is redacted and goes to `say`. (7) `Speech` plays, and `SpeechEnd` closes the sentence. For words not meant for the agent, core stops at step 4 and sends no `say`.

**A barge-in.** (1) Core's barge-in (D.7) says that the person speaks over the reply. `SpeechEnd` with `interrupted` ends its own sentence alone: a backend may take the reply's echo for the person, and core's echo rule decides. (2) Core stops playback, marks every open `say_id` as stopped and calls `interrupt()`. (3) Late audio for those ids is dropped. (4) Listening never stops.

**An error.** (1) `start()` gives a reason, `Ended` arrives, the connection drops, or audio stops inside a sentence. (2) Core closes the session, and the listening ends: the microphone is released, sound not sent is dropped, and the words in the field stay as a draft. Nothing listens in its place, since a second recognizer would need every permission check again in the middle of a capture. (3) An error says so. When the person starts listening again, the speech-to-text provider listens, until the choice changes or the page is loaded again. (4) Sentences not yet heard go to the text-to-speech provider; one heard in part is not read again. (5) After a changed choice the next start uses what is chosen.

**A normal stop.** (1) The page ends the microphone. (2) Core calls `end_audio()`. (3) The provider sends the last `Transcript` events and ends `events()`; core waits 3 seconds at most. (4) Core calls `close()`.

**The provider's own work.** Its login, transport, retries and session limit stay behind the interface. When its backend limits a session, it renews without an event, at a moment when nobody speaks. It keeps no audio and no text after `close()`, and its description, one plain sentence of at most 200 characters, says where the sound goes and what the backend keeps. Settings shows it before the owner picks the provider, and one without it is not registered. An optional `learn_more_url`, https only, is linked beside it.

**As built: Amazon Nova Sonic.** Core's own provider runs Amazon Nova 2 Sonic in Amazon Bedrock. Its profile, region and account are the owner's AWS confirmation, the same kind Amazon Polly and Amazon Transcribe need, and no other setting holds them. An edition can not replace it. The shipped behaviour: [`computer-use.md`](../system-specs/modules/computer-use.md), **Amazon Nova Sonic**.

**The person's choice.** Only the owner picks a duplex provider, by name, in Settings. The choice is kept in a record that the agent cannot write, not in `config.json`: whoever writes it decides who hears the microphone. The line beside its button says that turning it on does not start listening, and that during a conversation with the panel it hears everything the microphone picks up, other people included, and speaks in place of the voice settings. The provider's own sentence stands under it. No session is open unless the person opened one (D.6). A conversation keeps the provider it opened with. A conversation has one recognizer from its start to its end. Without Computer Use, the preview or voice input it ends.

The shipped behaviour: [`computer-use.md`](../system-specs/modules/computer-use.md), **A duplex voice provider.**

#### D.11 The live voice as a foreground agent

By the owner's decision of 2026-12-30. In this mode the provider's model hears, thinks, speaks and calls a few tools. The work is done by {{productName}}'s agents in chats of their own. The two play rules of D.10 do not hold here, because the words are the model's own.

**What stays ours.** (1) A tool call is worth a press in the panel of the browser that opened the socket: it goes through the page's own routes on that browser's request, so each chat keeps its agent, its mode, its rules and its cards. (2) Only a turn that the person's speech opened may start or change work. A turn that news opened may not. (3) The model has no tool for a card. As built since: the person's own yes answers an ordinary card, by code alone; what deletes, sends, pays or pushes needs a click. (4) Fixed words stop at once, without the model. (5) Text is redacted before it goes to the model, and text of agents and titles is marked as something to tell about. (6) What was said is kept in memory by core and given to the next session, since a service ends one after some minutes.

- **Choice: the person's own transcript goes along with each instruction, and no rule compares the two.**
  - Objection: a small model can write an instruction the person did not mean.
  - Why it survives: a rule that asks for the person's words in the instruction refuses honest rewordings, other languages and "the other one". The agent and the chat show both, and the chat's rules and cards stand.
- **Choice: a sentence that claims a finish is not held back.** It is counted, in numbers alone. The model gets the real states as the person begins to speak, and with each tool answer. Words of several languages cannot decide what may be said.
  - As built, turned round where the voice acts in apps itself: there such a sentence is held back, with its sound, until the answers of its steps bear it out, and the model is told once why. What decides is the answer of the step, and the words only tell which sentence is about an end. Without that it said "Saved" and "Sent" of steps that were refused or still ran. A voice that only talks and hands out work is as above.
- **Choice: a task that operates apps is a request of the panel, one at a time.** Any other task is a chat, and several run at once.

- **Choice: the voice does short steps in an app itself, with no chat and no card.** The owner's words of 2026-12-30: "what it can do it should do itself, since that is much faster", and "we do not need so many artificial workflows in the way". Asked about the approval card on 2026-12-31, the owner agreed that the voice's own steps show none, and that deleting, sending, paying and pushing code still need a click ([record](https://github.com/kirodotdev/KiroCrew/pull/63380#issuecomment-8264508397), [decision](../decisions/2026-12-30-the-live-voice-does-itself-what-it-can-do-and-hands-complex-work-to-an-agent.md)). What sends, deletes, pays, pushes code, signs in or grants stays the person's own click on the control itself.
  - Objection: in the Normal mode a chat of the panel asks before each click, and this does not.
  - Why it survives: the person said it aloud a moment ago, it is on their screen under the panel's Stop, and it can be undone. A fast run already works so.
  - Objection: it can write over a text of theirs that they did not mean.
  - Why it survives: it keeps what it replaces, says so in a sentence, and puts it back on "change it back". It changes a part only by its own words and where they stand in the text just once, and all of a text only for a call that says so. It asks first only where the old text could not be put back letter by letter. Not taken: judging from the person's words whether they meant to replace something. That was built first, and each language and each way to say it missed one more.
  - Objection: the window's text goes to the provider.
  - Why it survives: it goes only as the answer to a look or a step of the model, never with the note about the app in front. The model decides that by what it heard: in 4 of 123 wishes that were only talk it looked. And it is a choice of its own (`acts` in the record): a yes to a voice that only talks does not count for it. Settings says where what it reads goes in the line under the switch, for all three choices. No picture, no password field and no app for passwords goes.
  - Not taken: telling the window's text as the person begins to speak. It saves the model a look, but others wrote that text, and what the model does because of a message of its own cannot be told from the person's wish.
- **Choice: the model names a thing by its words, never by a number.** Code finds it, with the decision model where it is on. A number would be old after the next step.

**Phases.** As built: the backend, the page (the choice in Settings, the voice and its transcript in the panel, Chinese read aloud, a task's card on the panel), the direct steps in apps, a third choice in Settings, and a spoken yes for ordinary cards. Then the same on web pages.

The shipped behaviour: [`computer-use.md`](../system-specs/modules/computer-use.md), **The live voice as a foreground agent.**

**The route.** One WebSocket on the gateway's existing listener, for the owner's own dashboard session on the Mac, with the origin check of `/api/ws/stt` and the gate of the desktop agent's other routes: no app token, no internal secret, and only while the `ask_kiro_crew` preview is on. `/api/ws/stt` alone would not do, because it also serves apps. Audio and transcripts are never stored or logged.

### E. Decision model fast path

#### E.1 Base

A first cut of this part is built; the desktop RFC's section 8, "As built", lists where it differs (no planner, and the scope is `desktop_app_text`). E.2, E.3 (for `computer.task`) and E.5 are built. E.4 has nothing to run beside: its question is the first request of the run.

This part builds desktop RFC Phase 2 as written:

- `computer.task` in `DECISION_POINT_NAMES`;
- strict `desktop_text` consent (absent means no, with no copy of the browser's default-on exception);
- `dispatch_structured` over the split `_dispatch`, from the executor RFC section 3.5;
- the planner through `run_bg_oneliner(start_priority=FOREGROUND)`, whose model comes through `resolve_usable_model`;
- one decision and one dispatch in flight at a time, with `max_wait_s=0.5`;
- clicks through `accessibility`.

Plan turns stay routed by `model.route`.

#### E.2 Declared speed for edition models

- Built. `DecisionModelEntry` has optional `latency_ms: int | None = None` and `max_in_flight: int | None = None`. An entry that leaves them out is read as 1000 ms and one request.
- `validate_registry` bounds a declared value: `latency_ms` from 1 to the entry's `timeout_ms` (at most `MAX_TIMEOUT_MS` 5000), and `max_in_flight` from 1 to 8. `decisions.provider.entry_spec` carries both to the entry's spec.
- An omitted value is never checked and equals today's, so no existing entry changes and none can fail to boot.
- Realtime and `voice.addressed` qualify on `gate.capabilities().latency_ms <= REALTIME_LATENCY_MS` (500), read from declared values, never from a provider's name.
- While the selected decision model does not qualify, Settings' Decisions card shows the point as "Model too slow", in the warning colour, and not as the active one. Consent is unchanged.
- A local preset counts only when its measured median is at most 500 ms.

#### E.3 Warm at summon

When Realtime is available, summon calls `gate.warm("computer.task", ...)` off the loop. This hides the 189 to 507 ms cold start measured on a real Mac (desktop RFC, Current state). While dictation is on, summon also warms `voice.addressed` in the background, and that warm opens nothing without that point's consent.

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

The parts not built yet (C.2, D.2 to D.4, and E) add and change these modules. The built parts' files are listed in [`computer-use.md`, "Files"](../system-specs/modules/computer-use.md#files) and [`desktop-app.md`, "The nested Ask app (`Contents/Applications/`)"](../build/desktop-app.md#the-nested-ask-app-contentsapplications).

| Side | New | Changed |
|---|---|---|
| Gateway | `computer_use/desktop_agent/{planner,moves,loop,decide,records}.py`, `stt/stability.py`, the shared threshold module `decision_thresholds.py` | `overlay.py` (`own_windows`), `point_guard_macos.py`, `overlay_proc.py` (clamp), `decision_models.py`, `decisions/{consent,gate,provider}.py`, `platform/interfaces_runtime.py`, `speech_providers.py`, `core_stt_status.py`, `handlers/computer_use_desktop_agent.py` |
| Website | none | the panel's step feed (C.5), the Decisions card (E.2) |

- **Routes:** the parts not built add none. The built parts' routes are owner only, sit on the existing listener, and refuse app tokens and the shim credential; [`route-access.md`, "Picking an action name"](../system-specs/modules/route-access.md#picking-an-action-name) labels them.
- **Settings:** none added beyond the feature preview's switch and the strict `desktop_text` consent scope of E.1, which the Decisions card's switch records. No other config key and no electron-store key. D.10 adds one owner-only record for the duplex provider the person picked, and its row on the setup card. As built, core's own provider adds the AWS confirmation of its profile, region and account, in that row. D.11 adds one yes or no to that record.
- **Line caps:** `agent.py` is untouched, because no MCP server is added. A phase that grows a file toward the line cap splits it first.

### G. Amendments to the desktop RFC

1. **Non-goals, "A built-in app":** the desktop agent is part of the shell (including the nested Ask app, which is a launcher and not an App Kit app), the website and the Computer Use package.
2. **Setup:** steps 4 and 5's Screen Recording steps become the Permissions card. The screenshot switch stays.
3. **8.2:** the vocabulary gains `show` and an optional `say`.
4. **8.1 item 3:** qualification reads the declared latency, an edition entry's included. A local preset counts only when its measured median is at most 500 ms.
5. **12:** code-owned paths never send input to System Settings. No `_dispatch` refusal is added.
6. **Phase 3:** element-keyed Show moves out of the `desktop_images` dependency. Image and Box answers stay behind it.
7. **Voice:** a hands-free, full-duplex voice session with the addressee check (D.6 to D.8) is added, and the decision points gain `voice.addressed`.
8. **Entry:** Settings, Computer Use gains the Ask row (A.1).

### H. The person's sessions from the panel

The person asks the panel "report on all my sessions" or "take me to the session that was fixing the login page" (D12). Without this part the agent cannot answer it in one call. `list_sessions` and `search_chat_history` carry no run state, folder or summary; `chat_folder_tree` lists the live sessions by folder with a running mark, and `session_summary` reads one session's summary at a time. None says which session waits for the person, and none opens one. The `computer_*` tools refuse Kiro Crew's own window. Part H is built in the pull request that adds it. [`computer-use.md`, "Sessions and places in Kiro Crew"](../system-specs/modules/computer-use.md#sessions-and-places-in-kiro-crew) owns the shipped behaviour.

#### H.1 Who gets the tools

- The three tools are on the existing `kirocrew-core` server. No MCP server, process or config entry is added.
- `GET /api/session-tool-policy` gives them (`desktop_tools`) only to a desktop agent chat: a slot with origin `desktop_agent` and no app. Every other session's tool list holds none of them.
- The chat keeps the session tools every chat has (`list_sessions`, `search_chat_history`, `get_chat_session`), unchanged. They answer for a closed chat, which the three tools do not read.
- Each tool calls a strict internal route under `/api/desktop-agent-sessions` on the existing listener. The route checks the caller again:
  - the transport attests the session key (else 403 `session_unattested`);
  - the key is a desktop agent chat's (else 403 `not_desktop_agent`);
  - off macOS, the routes answer 404;
  - while the Ask Kiro Crew feature preview is off, no chat lists the tools and the routes answer 409 `desktop_agent_off`.
- The request entry that every ask seats tells the agent to use these tools for questions about Kiro Crew, never to use the `computer_*` tools on the Kiro Crew window, and to answer in the person's language with session titles unchanged. The tools answer in English. The tool descriptions do not repeat the rule; the `computer-use` skill's section on the request entry names it in one line.

#### H.2 What each tool reads and returns

- **`sessions_overview`** reads the sessions the person's sidebar lists, through the sidebar's own filter, less the sessions of H.3. Each row has the title, the state, the last activity, the cached summary, the folder and the tags. The state is running, waiting for the person, interrupted or idle, by the sidebar's own rule, so a session that waits only for a choice is waiting. The answer holds one line to speak ("5 sessions, 4 idle. Waiting for you: "Fix login page". 1 private session was not read."), which names the waiting sessions first and last counts the sessions of H.3 the sidebar lists, never by name, and the count per state. It also holds at most 50 rows, those that wait for the person first when there are more, and the number of the rest.
- **`sessions_find(query)`** matches the words of a loose description against the title, summary, folder and tags of every session of the roster. It matches Chinese, Japanese, Korean and Thai words inside a text, as the session search does. What it could not read it counts and says. It adds the sessions whose chat holds those words, from the dashboard's own content search. It answers the best 5, with a reason where the title does not show the match ("Its summary has the words Fix, login and page."). A content search row that names no session of the roster is dropped, so a find never reaches past the sidebar. It reads open sessions only: with no match, or none that has every word, the answer points the agent to `search_chat_history` for a closed chat.
- **`open_in_app(target)`** takes a session of the roster, so not a closed chat, or a place of the dashboard's location index, and asks the main window to show it (H.5). The answer says that much and no more: a page there with unsaved work asks the person before it leaves, and they may keep it. It sends nothing to a session and changes no setting. It is refused while the person has paused or stopped the run, or taken the app back, as the acting `computer_*` tools are.
- **Approval.** The desktop chat's own approval mode decides, as for every tool. Normal asks for each of the three. Reads runs `sessions_overview` and `sessions_find` and asks for `open_in_app`, which moves a window and so is no read. Approve for me leaves each to the agent runtime's classifier, with a card for what it does not approve. Trust and YOLO ask for none. The card is the panel's own.
- The title is the one the sidebar shows. A session the sidebar shows as untitled has an empty title and `untitled: true`, and the find's spoken line names it "an untitled session". The gateway keeps no second copy of the sidebar's label.
- The summary is the side panel's cached one, read only while session summaries are on. These tools never generate one.
- Every text is redacted as `GET /api/sessions/search` redacts it, put on one line and cut (title 120 characters, summary 160).

#### H.3 Sessions left out

- **A crew member's private store.** It is that member's work, not the person's, and a reply can be spoken to a room. The main window still lists it for the owner.
- **An incognito or temporary session.** The person asked that it leave no record. A report would copy it into the desktop chat's transcript.
- **An app-scoped session.** It is an app's working state, and the app opens it.
- **The desktop agent's own chats.** They are the asker. A report on them would describe the report itself, and an open would put the panel's chat in the main window.

When the config cannot be read, a member's store cannot be told apart. The whole read then fails with 503 `roster_unavailable`, never a partial list.

#### H.4 The panel does not change

The owner asked that a report is spoken or written in the chat, not shown in a new view (D12). The tools answer the model, and the model answers in its usual reply, which the panel shows and speaks as any other. No row, card, list or layout is added to the panel, the island or the mark. One thing about the opened reply changes: a finished one opens at its top, where a report says what waits, and one that streams follows its newest line as before. A real-Mac proof found the same panel test ids before and after.

#### H.5 What a jump does to the main window

- The route pushes a `desktop_agent_open` frame to the owner's sockets. Only the panel listens for it, and it hands the route, a page or a session's own, to the shell.
- The shell checks the route again (it must stay on the dashboard's origin). It opens it in the focused window while that shows this gateway's dashboard, else in the main one, so another gateway's window in front does not stop it. The gateway opens only the very session the agent named: one the person closed meanwhile is refused, even when another session has its key now.
- The window is restored if it is minimized, shown and focused, so Kiro Crew becomes the front app. The dashboard then routes to the session or the page in place, as a click on a sidebar row does. A main window closed to the tray is only hidden, so it is shown again. One on another Space stays there, and macOS switches to it. While the main window still loads or reloads, or once it is gone, nothing moves and the answer is `not_opened`.
- The frame carries an end, 4 s after it is sent. The panel and the shell drop a request past it, so an open that the agent was told did not happen never raises the window later. An answer has 1 s more to arrive. When the open's turn comes, the shell asks the gateway again: when the person has paused or stopped the run, started another or closed the session since then, it opens nothing. An answer that is lost after the window may have moved is told as unknown, not as "not opened".
- The window comes forward on a screen it already has. Nothing new is drawn, and the panel shows its reply and hides as after any run.

#### H.6 Failure and empty cases

| Case | Answer |
|---|---|
| No session in the roster | "No open sessions.", with the count of those left out, if any. |
| No exact match | "Nothing matches exactly. Nearest: "Fix login page".", and the agent asks before it opens it. |
| No match | "No open session matches "login page".", with the person's own words, and with the hint to search closed chats. |
| Content search fails | The field matches stay, and the line says that the chats' text was not read. |
| Config unreadable | 503 `roster_unavailable` (H.3). |
| Query empty or over 200 characters | 400 `invalid_query`. |
| Target not in the roster or the location index | 404 `unknown_target`. |
| The shell refuses the target, or the dashboard is not loaded | 409 `not_opened`. Nothing moves. |
| No panel socket, or no answer within 5 s | 504 `panel_unanswered`. |
| A caller other than a desktop agent chat | 403, and no data. |

#### H.7 Security

- **Whose data.** The three tools read only the person's own sessions: the rows of the owner's sidebar, less H.3. A find never reaches past them. The session tools every chat has keep their own reach in this chat too.
- **What leaves the Mac.** Nothing goes to a new place. A result goes only into the desktop chat's own turn, to the model that chat already uses, redacted and cut as in H.2. No summary is generated, so no model call is added.
- **Scope.** No `computer_use.*` scope, capability row, consent or approval ordinal is added. The tools read and navigate only.
- **Exposure.** No listener, port or ingress is added. The routes are on the existing listener, the frame uses the owner's existing sockets, and the shell takes the open over its own IPC.
- **Shared and crew callers.** A session a Slack shared user drives and a desktop chat that runs as a crew member are refused, as they are for the owner's session list.
- **Audit.** The 403 caller refusals and each outcome of an open whose target was read are audited (`log_api_access`, source `mcp`). A 400, the 503 and the 404 off macOS are not.
- **Residual.** A session title or summary can steer the agent's reply. This is bounded by: read and navigate only, an open only to a target of the roster or the location index, and no send.

#### H.8 Self-grill

- **Choice: three tools, not the `computer_*` tools on the Kiro Crew window.**
  - Objection: the RFC adds no LLM-facing tool, and the agent could read the sidebar from the screen.
  - Why it survives: the `computer_*` tools refuse Kiro Crew's own window. Lifting that refusal would let the model click in the app that holds the grants. The screen shows only the rows in view and no summaries. The three tools are listed for one chat only and only read and navigate, and the 11 `computer_*` tools stay frozen.
- **Choice: the existing `kirocrew-core` server, not a new MCP server.**
  - Objection: a server of their own would keep them apart.
  - Why it survives: a server adds a process, a config entry and an `agent.py` change. The policy give is checked twice instead: in the tool list and again at the route.
- **Choice: the answer stays in the chat.**
  - Objection: a list of 20 sessions is hard to hear.
  - Why it survives: the owner asked for it (D12). The overview gives a one-line count to speak, the model sums up the rows, and the sidebar is one `open_in_app` away.
- **Choice: a find of its own, not only the overview.**
  - Objection: the overview already gives the model the titles and summaries to match.
  - Why it survives: the overview names at most 50 sessions and cuts each summary to one line, and it holds nothing that was said in a chat. A person who remembers a word from the chat, or a session past the 50, is found only by a search over the whole roster.
- **Choice: a matcher of its own beside the session search.**
  - Objection: the session search exists, and a plain match on the titles could stand next to it.
  - Why it survives: that search does not hold the summaries, folders and tags, which are what a person remembers of a session. The ask is a loose sentence in any of many scripts, over a roster that can pass 50, so its words are weighed one by one and the best sessions come first.
- **Choice: the gateway matches, not the model.**
  - Objection: `sessions_overview` could answer compact rows for the whole roster, the model could match them, and the existing content search could cover the chats. That needs no matcher. And the gateway has one already, `ui_index_match`, for the questions of `find_ui`.
  - Why it loses: the rows cost the model about 37,000 tokens at 500 sessions and 7,400 at 100 (149 KB and 30 KB of JSON at four characters a token), on each ask and again in every later turn of that chat; the find's five rows are about 1.5 KB. The content search wants every word of the ask in the chat: for the 32 loose sentences of the language tests, in every shipped language and 10 more, it finds the chat for none, and `sessions_find` puts it first for all 32. The model could pick better words and search again, one more round for each try.
  - Why not `ui_index_match`: it answers "is this label what the question is about", so it wants the question and a short label to explain each other. A loose sentence and a summary do not. On 122 asks of the language tests (title, one word, loose sentence, signed terms such as `R&D`, stems and typos) this matcher puts the right title first, alone, for 122, `ui_index_match` for 48, and for 76 without its cut-off. In a summary it is 122, 0 and 65. The rules are few, one per kind of word, and stand as one table in the system spec. Its tokenizer alone (stop words, CJK phrases, stems, character pairs) with a plain count of shared words gives 102 and 100: it drops the signs of `R&D` and `C++`, knows no typos, and has no word borders for Thai. These are the tests' own asks, so they show what would be lost, not how the find does on a person's words.
- **Choice: private stores are left out, even for the owner.**
  - Objection: the owner may want a report on everything on the host.
  - Why it survives: a spoken reply reaches whoever is in the room, and the main window still lists those sessions for the owner.
- **Choice: an open follows the approval mode, and is no read in Reads mode.**
  - Objection: the person asked to be taken there, so the card in Normal and Reads is one press too many.
  - Why it survives: the open changes what the main window shows, and the list of reads that skip the card is closed to tools that change nothing. The person who does not want the card has Trust. An exception for one tool would make the mode's promise ("act on reads, ask before changes") untrue.
- **Choice: an untitled session has an empty title, not the sidebar's label.**
  - Objection: the agent could say "Untitled session" as the sidebar does.
  - Why it survives: the label is in the website's translation catalog, and a copy in the gateway would drift from it. The gateway applies the sidebar's rule with the one constant that the rule reads.

## Migration plan

**Proof rules for every phase**
- Use a proof build with its own bundle id under `dev.kiro.crew.` and its own `KIROCREW_HOME`, so the person's installed app and its grants are never touched.
- Check that the person is idle (HID idle time) before every step that activates an app or sends input.
- A person clicks every grant.
- Clean up afterwards: delete the proof build. The person removes its grants in System Settings.

**Phase 0: this RFC.**
- The RFC, the amendments in G, the decision records for D1 with D2 and D9, D3, D6 with D7, and D10 with D11, and the index row.
- Exit: accepted on `main`.

**Phase 1: the Ask app and its Settings row (A).** Done in #54957 and #56322; the proof is in each pull request's description.

**Phase 2: permissions (B).** Done in #54855; the proof is in its description.

**Phase 3: voice (D.2, D.5 to D.8, with E.2 and E.3).** D.5 to D.8 are done in #54861; E.2 is built; E.3 is built for `computer.task`; D.2 is not. Exit criteria:
1. Over 10 summons, the median time to the first partial on a registered provider is lower with prewarm.
2. Criteria 2 to 10 (spoken replies, full duplex, the addressee check and the hands-free session) were met in #54861; the proof is in its description.

**Phase 4: Realtime and the fast path (E with desktop RFC Phase 2, and D.3, D.4).** Partly built: fast runs with no planner, E.2 and E.5. Exit criteria:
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

- The built parts (A, B and D.5 to D.8) record what they changed for existing callers in their pull requests, and the specs above own the result: [`computer-use.md`](../system-specs/modules/computer-use.md), [`voice-streaming.md`](../system-specs/modules/voice-streaming.md), [`stt-streaming.md`](../system-specs/modules/stt-streaming.md), [`route-access.md`](../system-specs/modules/route-access.md) and [`decisions.md`](../system-specs/modules/decisions.md).
- `DecisionModelEntry` and `SttProvider` gain optional members whose defaults keep today's behavior. There is no `CONTRACT_VERSION` bump.
- `POST /api/stt/prewarm` keeps its 202 and its `provider_not_local` skip for a built-in provider. A registered provider without `prewarm` answers `provider_has_no_prewarm`.
- The STT socket gains a `stable` frame, which older clients ignore.
- The planner vocabulary gains `show`, `note` and `say`. A plan without them validates as before.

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
- Voice follows the person's voice settings. A duplex provider (D.10) hears the microphone for as long as a voice session is open, only after the owner picked it by name.

**Hands-free voice**
- The microphone opens only in a session the person opened, and the session closes after a while without speech meant for the agent. It also closes when the panel window hides or the screen locks.
- An utterance judged none is never stored, logged or sent to the session LLM. It reaches the decision model only under `desktop_text` consent.
- An utterance taken as meant for the agent is a send, with every refusal of a typed send.

**Failure behavior**
- The frame read fails closed: with Computer Use off or its state unreadable it answers no frame, and a window list it cannot read is an error, which closes no guide.
- The annotation child never raises and stops when Computer Use is turned off.
- Unknown link shapes are refused.

**Exposure**
- No new listener, port or ingress.

### Recorded residuals

- **The planner's `say` line can be steered by text in the target window.** This is bounded by: plain text, 80 characters, the fixed Kiro Crew style with the agent glyph, the same line in the panel, and no action taken from it.
- **Any local program can show the panel and focus its field through the summon link, and end its listening through the quit link.** It can do nothing else: neither link listens or sends, and neither stops a run.
- **An utterance from another person or a recording that starts with the name is taken as meant for the agent, unless the self-echo guard holds it.** This is bounded by every refusal, risk stop and "Needs you" of a send, by the island in view, and by Stop. Without the name the same is true of everything said while a session is open (D.8, as reversed on 2026-12-30).
- **A click into the panel may still activate Kiro Crew.** This is desktop RFC open question 1.
- **Some display setups never draw protected windows,** so marks do not show there.

## Risks

- **Signing.** The first release-lane signature of `Contents/Applications` could fail at notarization. Mitigation: a dry run on the proof build before Phase 1 merges.
- **macOS versions.** Prompt behavior and pane names differ across macOS versions (14, 15 and 26). The card names rows by macOS's current words, and the proofs run on each supported major version.
- **Shared bundle id.** Stable and nightly Ask apps share a bundle id, which can confuse LaunchServices. The Ask app targets its containing bundle by path only.
- **Pinned tile during an update.** A pinned Ask tile clicked during an update swap may fail once. The person clicks again.
- **The guide trails a moving window.** The guide follows System Settings by polling, so it lags a dragged System Settings window. This is accepted.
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
- **A realtime audio socket to a model that answers or acts by itself.** Rejected (D.10): the agent would no longer be the one that thinks. (Reversed by the owner on 2026-12-30 for a mode of its own, D.11.) A duplex provider that hears and speaks for the agent has a place (D.10).
- **Acting on a stable partial.** Rejected (D.9).
- **Press-only interruption in v1.** Rejected: the owner asked for duplex (D10), and the self-echo guard falls back to the press per session (D.7).
- **A session-LLM turn to judge every utterance.** Rejected (D.9).
- **Answering only when the name is said.** Rejected: the person's own press to start says who the words are for (D.8, as reversed on 2026-12-30).
- **Qualifying a decision model by provider name.** Rejected: speed is read from declared values only.
- **A session-LLM lane for `computer.task`.** Rejected: that lane carries the judge's separate authority.
- **A System Settings refusal in `_dispatch`.** Rejected: it reverses the recorded behavior.

## Open questions (the implementer resolves each by measurement)

1. Does the macOS 26 Apps view list a `Contents/Applications` app? If it does not, keep the placement: Spotlight and the Dock still work, and `Frameworks` does worse.
2. Does hiding, handing activation back, then opening the link on resigning active or after a short fallback, leave the panel key with the person's app active on each supported macOS? If not, main makes the panel key after the Ask app's deactivation.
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

15. Can a speech-to-speech model read the agent's sentences as written often enough to be used (D.10)? **Answered: yes.** In 420 turns over 60 replies, Amazon Nova 2 Sonic wrote every reply word for word, and Amazon Nova 2.5 Sonic never changed one it read, but it spelled out numbers and paths in 27% of its turns and stayed silent on Chinese, which is why rule 2 reads plain sentences alone; 29% of these turns, on a set that leans to numbers and paths, go to text-to-speech.
16. How long after the last word does a backend with `ends_utterances` end the turn, and is that slower than core's silence endpoint? If it is, use core's. **Answered for Amazon Nova 2 Sonic:** 1.1 to 1.5 s. The last words come only shortly before that, so core's silence rule could not be earlier.
17. Does a backend that stops by itself also stop for the reply's own echo (D.7)? **Answered: yes.** Amazon Nova 2.5 Sonic did with the reply back in the microphone, so `interrupted` ends one sentence and only core stops a reply.
18. Which languages does a duplex backend hear and speak? A voice session in any other language must keep today's providers. **Answered for Amazon Nova 2 Sonic:** Amazon lists English, French, German, Hindi, Italian, Portuguese and Spanish. It also heard Chinese, with fewer wrong characters than the local recognizer on the same 20 recordings of people (12.4% against 18.2%), and read 25 of 25 Chinese sentences as written (2026-12-28). It does not name the language it hears, so nothing switches by itself: the row lists the languages, and the person turns it off.

## Spec and doc updates (same commits as the code)

- `docs/system-specs/modules/computer-use.md`: the desktop agent section, the grant section (Screen Recording asked from a click in main), a new "Drawing layer" section, the "Sessions and places in Kiro Crew" section (Part H), and module-table rows.
- `docs/system-specs/modules/platform-context.md`: the new `DecisionModelEntry` fields and `SttProvider.prewarm`.
- `docs/system-specs/modules/stt-streaming.md` and `voice-streaming.md`: prewarm, `stable` frames, spoken replies, the hands-free session, barge-in and the self-echo guard.
- `docs/system-specs/modules/route-access.md`: the frame read.
- `docs/build/desktop-app.md`: the nested app, signing and the update path.
- `src/kiro_crew/docs/decisions.md`: `computer.task` and `voice.addressed`.
- The user-facing Computer Use guide and the built-in `computer-use` skill's desktop section.