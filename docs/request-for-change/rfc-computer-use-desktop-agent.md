---
title: Computer Use desktop agent
summary: "Accepted 2026-12-15 by maintainer bolichen97 in [the sign-off on #53400](https://github.com/kirodotdev/KiroCrew/pull/53400#issuecomment-7732583864). Built: Phase 1 in [#53569](https://github.com/kirodotdev/KiroCrew/pull/53569), and a first cut of Phase 2, fast runs with no planner, which its section 8 (\"As built\") describes. Not built: the planner, the mode chip, named keys and scrolling, and Phases 3 and 4. The current-state claims were verified at `334954e14c`: Computer Use is reached only from a chat turn through the 11 tools and `_dispatch` in `computer_use/tools.py`; the shell registers one recordable global hotkey (`website/electron/global-hotkey.js`) and other chords through `website/electron/shell-shortcut-reservations.js`; a fast, code-owned decision loop exists only for the browser (`browser_harness/reflex.py`); and nothing reads the person's input idle time (no `CGEventSourceSecondsSinceLastEventType` binding in `computer_use/macos_ffi_bind.py`)."
status: partial
author: bolichen97
created: 2026-12-15
last-audited: 2026-12-15
audited-at: 334954e14c
doc-pr: 53400
implementation-prs: [53569]
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Computer Use desktop agent

**Status:** Accepted 2026-12-15 by maintainer bolichen97 in [the sign-off on #53400](https://github.com/kirodotdev/KiroCrew/pull/53400#issuecomment-7732583864). Phase 1 (the panel, Plan mode, voice and the safety controls) is on main from [#53569](https://github.com/kirodotdev/KiroCrew/pull/53569); Of Phase 2, a first cut is built: a fast run inside the chat turn the ask starts, with no planner ("As built" in section 8). The mode chip, the planner, named keys and scrolling, and Phases 3 and 4 (starting while speaking, the keyboard tap) are not built. The current-state claims below were read at `origin/main` 334954e14c.

## Summary

This RFC adds a desktop agent for macOS that lives in the menu bar. One global shortcut opens a small panel over any app. The person speaks or types a request, and Kiro Crew carries it out in the Mac's apps using the Computer Use tools that already exist.

The agent has two speeds:

- **Plan.** A normal agent turn in one dedicated desktop chat. That chat runs on the operator's own harness and agent, with model "auto", and uses the 11 `computer_*` tools exactly as they work today.
- **Realtime.** A code-owned loop for short tasks that fit it. The decision model picks each move from a closed set, and every move goes through the same Computer Use chokepoint as every other call.

**Auto**, the default mode, chooses between the two.

The person stays in control:

- The panel shows every action as it happens.
- Stop shows as the person points at the icon or presses it (settled point 8, as built, says each way to it).
- Pressing the shortcut again stops a run.
- The person's own input to the driven app makes the run wait (section 10, "As built").
- One switch keeps screenshots on the Mac (section 11, "As built").

What this RFC does not add or change:

- no 12th tool, and none of the 11 tools change;
- no new governance scope;
- no new permission prompt, except from the person's own click on a setup step;
- no Input Monitoring in the first release.

## Motivation

### Current state

- **Computer Use is reachable only from a chat turn.** An agent calls the 11 `computer_*` tools (`src/kiro_crew/computer_use/types_tools.py`, the tool-name constants). Every call runs through `src/kiro_crew/computer_use/tools.py` `_dispatch`, in this order:
  1. the keystone enable check (`enable_state.is_enabled`);
  2. `session_refusal`;
  3. identity resolution;
  4. `policy.check_app`;
  5. `verify_fingerprint`;
  6. `policy.check_input_target`;
  7. the action;
  8. a `POST_ACTION_SETTLE_SECS` settle (0.15 s, `computer_use/types.py`);
  9. the refresh walk (`_refreshed`).

  Async callers enter through `tools.dispatch`. Its docstring already anticipates "a future in-process surface". It runs on `computer_use/dispatch_pool.py` (`MAX_DISPATCH_WORKERS` = 4).
- **Nothing listens globally for a request to the agent.** The shell owns one recordable global hotkey (`website/electron/global-hotkey.js`), and `planFreshInstallHotkeySeed` leaves it empty on a fresh install. Other global chords register through `website/electron/shell-shortcut-reservations.js` (`reserve`, `isReserved`).
- **A fast, code-owned loop already exists for the browser.** `src/kiro_crew/browser_harness/reflex.py`:
  - uses a closed move set;
  - only types text that appears verbatim in the goal, a fact or the page;
  - lets the decision model judge but never act;
  - keeps budgets, stop rules and the risk stop in code.

  `browser_harness/decide.py` sets the request waits (`TEXT_WAIT_S`, `IMAGE_WAIT_S`) and the yes, no and pick thresholds.
- **Decision-model requests go through `src/kiro_crew/decisions/gate.py` `decide`.** Points and scopes are declared in data: `DECISION_POINT_NAMES`, `POINT_SCOPE_KEYS`, `_POINT_SCOPES`, `REQUEST_SCOPES` and `IMAGE_SCOPES`. Consent lives in `src/kiro_crew/decisions/consent.py`. A strict scope such as `consented_memory_text` reads an absent answer as "no".
- **The accepted task-executor RFC (`docs/request-for-change/rfc-jev-task-executor.md`) already designs three pieces this RFC needs:** the decision point `computer.task`, the strict scope `desktop_text`, and `dispatch_structured`, a sanitized structured export over the split `_dispatch` (its section 3.5). Only its rollout step 2, the wire types (#16014), is built.
- **Computer Use permissions are asked only from a click.** `website/electron/computer-use-grant.js` (#51882) asks for Accessibility only after the person's own click and recent real input. Screen Recording is never asked directly.
- **Every observation channel is currently allowed.** `src/kiro_crew/computer_use/gate.py` `permitted_observation_channels` allows them all and is documented as the single place where an edition can narrow them.
- **Measured on a real Mac on 2026-12-15, with the hosted decision model:**

  | Request | Time |
  |---|---|
  | A warm text question | 44 to 67 ms (cold: 189 to 507 ms) |
  | A Choice over Calculator's buttons (picked the right key) | about 45 ms |
  | An image request carrying a Noul, a Box and a Choice | 119 to 158 ms |
  | A direct driver loop typing `12+30=` | 628 ms total (44 to 63 ms per decision) |

  In the driver-loop run, the display read 42 and the pointer never moved. That loop called the driver directly, not through `_dispatch` (see Design, Cost).

### Problems

1. **Asking means switching apps.** To ask for anything, the person leaves the app they are in and goes to the dashboard.
2. **Small tasks pay for a full turn.** A three-press task costs a whole agent turn (seconds of planning and one tool round trip per action), even though the decision model answers in tens of milliseconds.
3. **There is no stop outside the dashboard.** Nothing global stops an agent that is driving apps, and nothing notices when the person takes the mouse or keyboard back.
4. **There is no per-person screenshot choice for this surface.** An agent that can be summoned over any app needs one, and today the only lever is the operator-wide `attach_screenshot` config (`src/kiro_crew/config/sections_computer_use.py`).

### Settled before this RFC

The repository owner decided the following points. This RFC designs within them. None of them reverses a recorded decision.

1. **No approval gate or countdown in the first release.** The panel shows each action and an always-visible Stop. The `tool.risk` badge first listed here went away when the owner removed that decision point on 2026-12-19, because Approve for me already judges each call.
2. **The default shortcut** is not Control+Space, Command+Space or Option+Space. It avoids the app's own reservations, and the person can change it at setup.
3. **One dedicated desktop chat per owner.** It is a normal session on the operator's ACP harness and agent, with model "auto", and it shows in History. Follow-ups continue it; New starts a fresh one.
4. **A per-person screenshot switch, off by default.** While it is off, only accessibility text leaves the Mac, both on the ACP path and to the decision model, and the panel shows a list of actions instead of a picture. As built since: on by default (section 11).
5. **Local Mac only, and macOS only.**
6. **Realtime reuses the shape of the browser reflex loop.** It adds no 12th `computer_*` tool and changes none of the 11.
7. **First-release keyboard listening:**
   - registered shortcuts only, with no Input Monitoring;
   - pressing the desktop-agent shortcut again stops a run, and no bare Escape is registered (`docs/decisions/2026-12-08-a-person-may-bind-a-stop-key-in-settings-shortcuts.md`);
   - the person's input to the driven app is detected;
   - a listen-only tap comes later, only behind a permission step the person clicks, and it never records key contents.
8. **The resting panel is no bigger than one icon.** The repository owner decided this ([comment on #56567](https://github.com/kirodotdev/KiroCrew/pull/56567#issuecomment-7921453215)); #56207 records the proposal. This RFC meets it with a pinned orb:
   - At rest the panel is a 36 pt orb with the ghost, under the top center of the display.
   - During a run it is the orb with a ring that shows the run's state, and Stop beside it for the whole run. The newest step shows to the right of Stop as it lands, and on a hover or a Tab into the face. A press on the face opens the run, whose head row holds Pause; a paused run's face holds Resume.
   - The panel window is pinned at its left edge, so every face grows right and down from the orb, and the orb and Stop never move.
   - The menu bar item shows a badge for an ending the person has not seen. A live run, or a card waiting on the person, has no badge there: the panel stays on screen with its ring or its card.

   As built since, on the owner's direction that the panel shows no text box while the mouse is not on it and is a good-looking, animated small icon: the panel is the 36 pt icon alone, in every state, until the person points at it, presses it, moves the keyboard to it or asks for it with the shortcut. The icon's ring, pose and a small mark say what goes on. Stop, the newest step, the cards and the reply show on that attention, a card no longer opens by itself, and Stop is one step away in every live state: point at the icon and it is there first, or press the icon and it is in the opened run's head row, always; press the shortcut again or choose Stop from the menu bar, while those are turned on. The menu bar item shows a card that waits and a microphone that is on as well as an unread ending. This reverses "Stop beside it for the whole run" above, and "always-visible Stop" in point 1 and in goal 4.

   As built since, on the owner's words of 2026-12-29 ([recorded on #62828](https://github.com/kirodotdev/KiroCrew/pull/62828#issuecomment-8216525101)): first that the icon is a bit too small, then, of a 56 pt one, "twice as large again; the X is not there all the time, it comes only with the pointer on it; while it works no steps come out, just Working in Notes, and no Ask Kiro Crew either; the ways to type show only with the pointer on it". The icon is 112 pt, with one place and one size. What there is to say or do stands in a pill beside it, no longer in a face around it. At rest there is the icon alone, and while a run is live or a card still waits one quiet line beside it: what it does, or that it waits for the person. The pointer on the panel, a press or the shortcut brings Stop, Pause, the field, the switch to voice and the reply, and the button that hides the panel shows only with the pointer or once Tab reaches it. A run's steps are in the chat on the dashboard and no longer on the panel. The panel can also be hidden during a run while the shortcut or the menu bar icon works: the shortcut stops the run and shows the panel, and the menu bar has Stop and Ask Kiro Crew. This reverses "The panel shows each action" in point 1, "each action as it happens" in goal 4, and the newest step and the opened run's steps above. Stop is still one step away in every live state, in the ways named above.

   As built since, on the owner's direction of 2026-12-31 ([recorded on #63438](https://github.com/kirodotdev/KiroCrew/pull/63438#issuecomment-8266312124)) that the person sets the size of the icon by dragging: a small grip shows at the icon's lower right edge while the pointer is on it, and dragging it makes the icon 36 to 224 pt wide, in the same place. The size is kept for every display; a double-click on the grip gives 112 pt back, and the arrow keys do the same as the drag. This reverses "one size" above.

## Goals

1. Summon from any app with one shortcut, then speak or type.
2. Plan: the operator's normal agent with the 11 tools, in one desktop chat that shows in History.
3. Realtime: short tasks that fit finish in a few seconds, with no new tool and no bypass of `_dispatch`.
4. The person always sees what is happening and can stop it: each action as it happens, an always-visible Stop, the shortcut pressed again, and a pause when they take over. As built since: the agent waits for them instead (section 10), the icon always shows that a run works, and Stop is drawn only while the person attends to the panel (settled point 8 says each way to it).
5. Screenshots stay on the Mac when the person turns the switch off. As built since: it is on by default (section 11).
6. No permission prompt except from the person's click on a step. Setup never operates System Settings for the person.
7. The design fits the existing seams:
   - the single Computer Use on/off row;
   - the frozen 11-tool contract;
   - refusals made in band in `_dispatch`;
   - harness parity.

## Non-goals

- An approval gate, a countdown or per-action consent (settled point 1).
- Remote Macs, Windows or Linux (settled point 5).
- Input Monitoring, a keyboard event tap or hold-to-talk in the first release (Phase 4).
- A bare Escape that stops a run. The 2026-12-08 decision keeps Escape from stopping a reply, and a globally registered Escape would also swallow the key in every other app while a run is live.
- A 12th `computer_*` tool, a change to any of the 11, or a hidden tool, such as a plan block parsed out of agent replies.
- Any `computer_use.*` governance scope, capability row, approval ordinal or pointer permit.
- Undo. Realtime never sends an undo chord.
- Setup driving System Settings, including to grant a permission.
- A new app refusal. Desktop sessions refuse exactly what every chat refuses (`docs/system-specs/modules/computer-use.md`, "What no longer refuses").
- A built-in app. The desktop agent is part of the shell, the website and the Computer Use package.
- A new Python dependency. Everything new on the macOS side is ctypes in `computer_use/macos_ffi_bind.py`.
- Any change to how other chats use Computer Use. The hold and the screenshot withhold apply to desktop sessions only.

## Design

### 1. Shape

```
shortcut ──> shell panel (non-activating, top center)
               │  voice: streaming STT     typing: field
               ▼
   POST /api/computer-use/desktop-agent/ask  (owner only)
               │
     ┌─────────┴──────────┐
     ▼                    ▼
   Plan                 Realtime (Auto picks)
   normal turn in       planner: tool-less one-shot turn
   the desktop chat     loop: decision model picks moves
     │                    │
     ▼                    ▼
   11 computer_* tools  dispatch_structured
     └──────> tools._dispatch <───┘
              (keystone, refusals, desktop hold, identity, check_app,
               fingerprint, input target, perform, settle, refresh)
```

### 2. Shell

A new owner lives in `website/electron/runtime/desktop-agent/`, following the shell rule that a new responsibility gets its own `runtime/<area>/` that the facade composes. It owns five pieces.

- **Shortcut**
  - The default is Command+Shift+Space. The setup step offers it prefilled; the person confirms it or records another. Nothing is registered before setup.
  - The chord is reserved under the owner `shell:desktop-agent` through `reserve`. Setup refuses a chord that `isReserved` reports for another owner, and a chord that `globalShortcut.register` cannot take.
  - `parseRecordedHotkey` already accepts Space with Command, Control or Option.
- **Panel**
  - A `BrowserWindow` of `type: "panel"`, shown with `showInactive()` so the app the person was using stays in front.
  - Content-protected through `setContentProtection(true)`, as `app-window-host.js` already does.
  - Always on top, on all Spaces, at the top center of the active display. The title is "Kiro Crew".
  - The Computer Use self denylist (`computer_use/policy.py`) already covers the app's own bundle ids and window titles, so the panel can never be a target.
- **Tray**
  - `trayMenuTemplate` (`website/electron/close-hide-notice.js`) gains an optional, owner-agnostic list of extra items.
  - The desktop-agent owner fills it with "Ask Kiro Crew", which shows the shortcut, and "Stop" while a run is live.
- **IPC**
  - `desktop-agent:*` channels, each behind `assertLocalDashboard`.
  - The feature is offered only when this app spawned the gateway it talks to, which is the same ownership test that `computer-use-grant.js` uses.
- **Microphone owner**
  - The main process tracks which renderer holds the mic. When the panel starts listening, main tells every other renderer to stop voice input.
  - The panel has its own playback owner for spoken replies.

The shortcut works differently depending on state:

| State | A shortcut press |
|---|---|
| Panel hidden, idle | Shows the panel. In voice mode it starts listening and prewarms STT. In typing mode it focuses the field. |
| Listening | Sends what was heard. |
| A run or Plan turn is live | Stops it. |

**As built:** while only sub-agents of the run work, the chat's own turn being over, the first press opens the panel with its field and Stop, and the next one stops. People do ask for something else then, and nothing on screen said where. While the chat's own turn acts, one press stops, as recorded.

### 3. Panel

The panel loads a compact single-chat route from the dashboard SPA, next to the existing `/popout/chat/:slug?` route. It holds:

- one input row: the field, a mic state indicator, and a mode chip (Auto, Plan or Realtime);
- a step feed underneath;
- Stop, while a run or turn is live (settled point 8 says when it is drawn);
- New.

Command+D switches between voice and typing, matching the letter that the layout types. Enter sends. An Esc pressed inside the panel while nothing is running hides the panel.

The step feed shows one row per action, for example "Press 3 in Calculator". Rows come from the desktop chat's tool-call stream (Plan) or from `desktop_agent_step` frames (Realtime). With the screenshot switch off, the feed is the whole display.

UI copy follows `website/AUTOSDE.yaml` `ui-copy-shows-not-describes` and the 2026-12-13 setup copy record: short imperative labels, with descriptions only in InfoTips.

| Element | Text |
|---|---|
| Field placeholder | "Ask Kiro Crew" |
| Buttons | "Stop", "Pause", "Resume", "New", "Use Plan" |
| Mode chip | "Auto", "Plan", "Realtime"; when Realtime is unavailable the chip is disabled with InfoTip "Needs a fast decision model" (or the missing setting) |
| Stop reasons | "Done", "Needs you", "Stopped", "Paused", "Handed to Plan" |

### 4. Setup

Setup lives in a Desktop agent card under Settings, Computer Use. The steps are titles and buttons only:

1. **"Turn on Computer Use"** links to the existing toggle when the keystone or capability is off.
2. **"Pick a shortcut"** shows the recorder, prefilled with the default.
3. **"Allow microphone"** asks through `askForMediaAccess` only from this click, after a check for recent real input (the same rule as `computer-use-grant.js`).
4. **"Allow accessibility"** is the existing step.
5. **"Share screenshots"** is a toggle that is off by default, with InfoTip "Off: only on-screen text leaves this Mac". Turning it on shows the existing Run check, System Settings pane button and restart step for Screen Recording.

Two more rules:

- A shortcut press while the mic is not granted shows step 3 in the panel. It never prompts.
- The mic usage string in `website/electron/package.json` is updated to name the shortcut as well as the mic button.

The Shortcuts panel lists the desktop-agent shortcut as a row.

### 5. The desktop chat

- **The slot.** The desktop chat is a slot of origin `desktop_agent` (section 5, The origin), with an ordinary dashboard session key. It is created through `get_or_create_slot` and runs on the operator's selected harness and agent with model "auto". It is a normal chat: it shows in History, it can be opened in the dashboard, and the stop route works on it.
- **Current and New.** "Current" means the newest slot of origin `desktop_agent`, so no pointer file is needed. New creates a fresh slot, and older desktop chats stay in History.
- **The origin.** A desktop chat is marked by its slot origin, `desktop_agent`, which only the owner-only desktop-agent route sets when it creates the slot. The generic slot-create route cannot set that origin, so no slot name is reserved and no other slot can become "current".
- **One owner.** The surface belongs to the owner only (see Routes), so there is one desktop chat per owner.

### 6. Desktop-session identity

The hold and the screenshot withhold apply to a desktop session. A caller is a desktop session when any of these holds:

1. Its slot has origin `desktop_agent`.
2. Its sub-agent lineage, followed through `parent_session_key`, reaches such a slot's session key. The lookup is installed at gateway start, so `computer_use` imports no dashboard or sub-agent module.
3. It is an `unresolved:` caller (the shim pid form that `docs/system-specs/modules/computer-use.md` describes) while a desktop turn or run is live. This rule fails closed.

The check is lock-free, never raises, and answers "desktop" whenever it cannot tell during a live desktop turn or run.

### 7. Plan mode

1. The ask route places a pending-context entry on the desktop slot through `append_pending_context`. The entry is headed `[Desktop agent request]` and holds:
   - the name of the target app: the app in front at the newest summon while the person stayed in the panel and no turn ran since, else the app in front as the request is asked;
   - its front window title;
   - as built, also the text selected there and the document or page open there, each only when the panel showed it as a chip and the person left it in;
   - as built, the order of routes to take: a connector, files or a command, the browser, then the app;
   - what is shared ("on-screen text only" or "screenshots on").
2. The panel sends the person's words through the chat send route that the composer already uses.
3. The agent acts with the 11 tools exactly as today. The built-in `computer-use` skill gains a short section for desktop requests.
4. The panel shows the harness's own permission prompts and answers them through the existing `/api/approvals/{id}/{action}` route.
5. The panel never changes the session's trust or approval mode. It never infers approval from stored state, matching the stance of `api_computer_use_invoke`, which records `approval_recorded=False`. **As built since 2026-12-30, on the owner's decision:** the gateway starts a chat that the panel opens on Approve for me, with Claude Sonnet 5.6 and low effort, instead of on Normal with model "auto" (section 5). It is a default of a new chat only; the panel still changes no chat that exists. What wins over it and where it falls back: [`computer-use.md`](../system-specs/modules/computer-use.md#the-desktop-agent-macos), "What a new chat starts with".

### 8. Realtime mode

**As built (first cut).** [`computer-use.md`, "Fast runs"](../system-specs/modules/computer-use.md#fast-runs) owns the behaviour. It differs from the design below in these points:

- **No planner (8.2).** One decision request says whether the request fits, and code cuts the text to type out of it; the request itself is the goal. A model turn before the loop would cost more than the loop: on a recorded real Mac the model took about 17 s of a 29 s run, and the calls took 2 s.
- **Inside the chat turn (8.1, 9).** The loop runs in the turn the person's words start, before an agent session is claimed. So a hand-over is the same turn going on, and the panel needs no new frame. There is no mode setting and no chip: the consent switch turns fast runs on, and they always behave as Auto. In a chat on Approve for me, Trust or YOLO a request that names one control exactly needs no switch (below).
- **A smaller move set (8.3).** Press, open or select an entry, type, and starting the app. No named keys, no set-value and no scroll yet.
- **One plan (8.4, 8.5).** As built since 2027-01-01, in place of a request for each step. One request about the words, with nothing from the screen, says whether they are for a run in this app. One about the window says how each control has to be in the end, which text goes where and what has to be opened. Code makes one plan of the answers and does it in one go; the model is asked again only where that left something open. A request that says the exact name of one switch, tab or ordinary button of the app in front is done by its words alone, with no model and no card, on the owner's decision of 2027-01-01 ([the record](https://github.com/kirodotdev/KiroCrew/pull/63180#issuecomment-8297318838)). A step with another one right behind it is not looked at by itself; the window is read after the last one. More than 100 options are no stop.
- **Hard to undo (8.5).** Stricter: anything but a clear "it can be undone" keeps the run from a button, a link, a choice and a switch, and a missing answer hands it to the agent. The same holds for an entry that only opens something, such as a row or a tab. A text for an empty field has no such question, and neither has an exactly named control: there closed lists say which buttons are ordinary and which switches are left out. Whatever the model answers, code refuses closed lists of controls, and of apps before anything of them is read. Changed on 2026-12-30 by the owner: no word of the request keeps it from a run, since only the control that would be pressed is judged, by the same closed lists. Changed on 2026-12-31 by the owner ([the decision](https://github.com/kirodotdev/KiroCrew/pull/63180#issuecomment-8273196329)): a step that may be hard to undo, or a control such as "OK", hands over to the agent, which goes on under the chat's own mode, and "Needs you" is left for a password field. That reverses "never handed to Plan" in 8.5, "A Needs-you stop never hands off" in 9 and exit criterion 2 of Phase 2 (Migration plan) for those steps.
- **No resume (9).** A pause ends the run and hands it to the agent, which the same pause holds. While the person works in the same app the next call waits (section 10).
- **Scope (8.4, 13).** `desktop_app_text`, not `desktop_text`. That name was taken in the meantime for what is heard near the Mac, and a yes to one category never covers another.
- **`dispatch_structured`** wraps `dispatch_tool` rather than splitting `_dispatch`. The rows are collected where the tree becomes text.
- **The shortcut (8.1 item 5)** is not checked: the gateway cannot see the registration, and the panel that is the only way to ask shows Stop.

#### 8.1 Where it starts

Realtime starts only from the person's own send: `POST /api/computer-use/desktop-agent/ask` with mode `realtime`, or `auto` when Auto picks Realtime. No agent turn, MCP tool, cron job or sub-agent can start a run. **As built:** a routine that the person asked for in the panel starts one when it is due, an agent run and never a Realtime one.

Realtime is offered only when all of the following hold:

1. Computer Use is enabled: the keystone opt-in and `capabilities.computer_use`.
2. `decisions.gate.is_enabled("computer.task")` is true.
3. The selected decision provider declares a latency of 500 ms or less:
   - hosted providers declare 150 ms;
   - the local provider declares 400 ms, with one request in flight;
   - the session-LLM provider declares 8000 ms, so it never qualifies.
4. The person consented to `desktop_text`.
5. The desktop-agent shortcut is registered, because pressing it is the run's stop.
6. The input-idle probe (section 10) reads successfully at preflight.

If any of these fails, Realtime is unavailable and the chip explains why in its InfoTip.

#### 8.2 Planner

The planner is one tool-less background turn through `run_bg_oneliner` with `start_priority` FOREGROUND, because a person is waiting. Its model is resolved by that function's existing path through `resolve_usable_model`; this RFC adds no model choice.

The planner's input:

- the request;
- the name of the target app (section 7);
- a bounded text outline of the target's front window, read through `dispatch_structured`, so every refusal applies;
- the closed vocabulary below.

It returns one JSON object:

```json
{"fits": true, "app": "Calculator", "goal": "compute 12 + 30",
 "until": "the display shows the result",
 "ops": ["press"], "text": [], "keys": []}
```

Code then validates the object:

- **Shape.** Exactly one object. Any unknown field rejects the plan.
- **`app`** is either the target app (section 7), or an app named verbatim in the request that is running or can be launched.
- **`ops`** is a subset of the move set in 8.3.
- **Each `text` item** is a verbatim substring of the request. Never window text, so text on screen can never decide what gets typed.
- **`keys`** is a subset of a closed list of named keys: Return, Tab, Space, Delete, Forward Delete, the arrow keys, Home, End, Page Up and Page Down. There are no modifier chords, and Escape is not on the list.

A plan with `fits: false`, or one that fails validation, is not a Realtime task. Auto hands it to Plan. A forced Realtime ask shows "Use Plan".

#### 8.3 Moves

Each move maps onto an existing verb through `dispatch_structured`, inside the same overlay and frame scope that `api_computer_use_invoke` sets up (section 16):

| Move | Verb and argument |
|---|---|
| press | click by `element_index`, `click_method` `accessibility` |
| set_value | the set-value verb by `element_index`, value from the validated `text` list |
| type | the type verb, text from the validated `text` list |
| key | the key verb, one named key from the validated `keys` list |
| scroll | the scroll verb by `element_index` |
| launch | the launch verb, which opens the app in the background (`open -g`) |
| wait | a code sleep of 0.2 to 1 s; no tool call |

The loop never uses:

- coordinates or drag;
- `global`, `sky_click` or `app_post`;
- any pointer-moving method;
- an undo chord.

A verb that refuses, or that reports it would take the person's focus, stops the run. The loop never moves an action to the foreground.

#### 8.4 Decisions

A run uses one decision point, `computer.task`, with the strict scope `desktop_text`. Both names come from the accepted executor RFC.

Each step sends one request over the refreshed walk from the previous move. The request carries:

- **Choices**
  - `op`: the next move, `done`, or `stuck`.
  - `target`: up to 100 actionable elements, each with an opaque key and its text label.
  - `text`: which validated text to type, when one is needed.
- **Nouls**
  - `done`: is the `until` condition met?
  - `off_path`: has the app left the expected path?
  - `as_expected`: did the last move do what it should have?
  - `hard_to_undo`: would the chosen move be hard to undo?

Thresholds follow the browser loop: yes at 0.7 or above, no at 0.3 or below, and a pick counts at p ≥ 0.6. The wait is the browser's text wait of 0.5 s. An answer that misses it counts as no answer.

The decision model only judges. It never writes text and never picks a coordinate.

#### 8.5 Stops

Code stops the run. Each stop has a reason the person sees:

| Stop | Trigger | Shown as |
|---|---|---|
| Done | `done` yes | "Done" |
| Needs you | `hard_to_undo` ≥ 0.5, the browser's `RISK_STOP` | "Needs you" (never handed to Plan). As built since: handed to the agent, and only a password field shows "Needs you" (section 8) |
| Stuck | no pick, no answer in time, or more than 100 options | "Handed to Plan" in Auto |
| Off path | `off_path` yes or `as_expected` no | "Handed to Plan" in Auto |
| Budget | any budget below is exhausted | "Handed to Plan" in Auto |
| Refusal | any `_dispatch` refusal or focus take | "Handed to Plan" in Auto |
| Keystone off | Computer Use turned off | "Stopped" |
| Person | Stop, the shortcut, or tray Stop | "Stopped" (never handed to Plan) |
| Takeover | the person's input to the target (section 10) | "Paused", with "Resume" and "Stop" |

#### 8.6 Budgets

Budgets are code constants that mirror `browser_harness/reflex.py`:

| | Default | Cap |
|---|---|---|
| Running time (time spent paused is excluded) | 20 s | 45 s |
| Steps | 60 | 300 |
| Decisions | 600 | 2000 |

At most one decision request and one dispatch are in flight at a time, so a run never holds more than one of the four dispatch workers. One run per owner can be live at a time; a second ask during a run gets 409. **As built:** the panel's ask says that it may wait (`"waits": true`) and is taken, and its words start by themselves once the run before it is over; one Stop ends the run and all that wait ([the owner's decision, 2026-12-31](https://github.com/kirodotdev/KiroCrew/pull/63244#issuecomment-8249378193)).

#### 8.7 Records

- The person's request is added to the desktop chat through `append_and_surface`, so it shows in History.
- The result is a `[Desktop run]` envelope with role `inject`, defined next to the existing prefixes in `src/kiro_crew/dashboard/state_parts/injected_turns.py` and documented in `docs/system-specs/common/injected-messages.md`. It holds the steps and the stop reason.
- The same summary goes into a pending-context entry, so the next Plan turn knows what happened.
- The decisions log keeps opaque keys and one summary row per run. It never stores window text.

### 9. Auto

Auto is the default mode:

- When Realtime is available, the planner runs. If the plan fits, the loop runs.
- A stuck, off-path, budget or refusal stop hands the request to Plan as the person's own turn, with the run summary as pending context.
- A Needs-you stop or a person's stop never hands off. **As built, changed on 2026-12-31 by the owner:** a step that may be hard to undo does (section 8); a password field and a person's stop do not.
- When Realtime is unavailable, Auto goes straight to Plan.

### 10. Stop, pause and takeover

The new hold module `src/kiro_crew/computer_use/desktop_agent/hold.py` keeps one latch per owner. The latch is idle, running, paused (by takeover or the person) or stopped. The module is lock-guarded, never raises, and is consulted in band from `_dispatch` for desktop sessions, next to `refuse_while_stopping`:

| Latch state | Effect on `_dispatch` |
|---|---|
| Stopped | Every mutating verb is refused ("Stopped by the person.") until the next ask. |
| Paused | Every mutating verb is refused ("Paused by the person.") until Resume. Reads still answer. |

Pointer-moving verbs get one more rule. Any input from the person less than 1 s old, mouse moves included, refuses a verb that moves the pointer. This only affects Plan mode, and only when the model named a pointer-moving method.

**How stops reach the agent**

- **Plan mode.** Stop calls the existing slot stop route and sets the latch, so a tool call already queued by the agent is refused in band.
- **As built:** a run lasts as long as its work, not as long as its turn. Sub-agents the turn started keep the desktop until they have reported, an ask meanwhile joins the run, and the one Stop ends the turn, the sub-agents and their cards. A run whose sub-agents cannot be read ends and says so. The run starts with the turn of the person's words, and the ask only prepares it. [`computer-use.md`, "The run and its helpers"](../system-specs/modules/computer-use.md#the-desktop-agent-macos) owns the behaviour.
- **Realtime.** The loop checks the latch between steps.

**Takeover detection**

- **As built, changed on 2026-12-30 by the owner:** the person's own input never pauses a run. A call on the app they type or click in waits until they have been still for 2 s and goes on by itself; scrolling, and work in another app, hold nothing up. No poll thread runs and no state is sticky but Pause and Stop. This replaces the "sticky pause" and the poll below, exit criterion 6 of Phase 1, and the takeover stop in 8.5. [`computer-use.md`, "Step 6b"](../system-specs/modules/computer-use.md#the-desktop-agent-macos) owns the behaviour.
- While a desktop run or Plan turn is live, a gateway thread polls `CGEventSourceSecondsSinceLastEventType` every 50 to 100 ms. It reads the HID system state once per event type, for key down, the three mouse-button downs and scroll wheel; mouse moves are ignored for pausing. It never reads the any-event value: measured on a real Mac on 2026-12-15, an AXPress left every per-type idle time unchanged, and a key posted to the app's pid moved the any-event idle time but not the key-down one. The function is newly bound through ctypes in `macos_ffi_bind.py` and needs no Input Monitoring.
- **As built until 2026-12-30:** every app the run had driven was watched, not only the target of the last call, and input in any of them paused the whole run, sub-agents included. One target was enough while a run was one worker.
- The time of the person's last input is compared with the run's start and with the last Resume. Input newer than both, while the target app is frontmost (`apps_macos.is_frontmost`; a `None` answer counts as frontmost), sets a sticky pause.
- The person's own Enter, Stop or Resume click happens before the route call it triggers, so it never pauses the run it starts or resumes.
- A probe read that fails counts as "the person is active".
- The target is the app of the last mutating verb. Before any mutating verb has run, nothing is paused.

### 11. Screenshots and what leaves the Mac

**The switch.** The screenshot switch is a new flat leaf, `desktop_agent_screenshots`, in the keystone `computer_use.json`:

- It is written only through `keystone_patch`, next to `enabled`, `keep_screen_awake`, `allowed_apps` and `extra_denied_apps`.
- Only a literal `true` turns it on; absent or anything else means off. **As built, changed on 2026-12-30 by the owner:** absent means on, since only the owner's switch ever writes it; `false` stays off. The cost was named: pictures of windows go to the model. A window with a password field is never captured. While it is absent, the first picture waits until the owner's Run check passed once on this Mac, because a first capture can make macOS ask.
- The leaf is READONLY in the sandbox, so the agent can read it but cannot turn it on.
- It is a consent leaf, not a governance scope: no `POLICY ∩ PROFILE` evaluator reads it, and it can only narrow what desktop sessions observe.

**When the switch is off:**

- `computer_use/gate.py` `permitted_observation_channels` withholds `OBS_SCREENSHOT` for desktop sessions, so tool results carry accessibility text only, and no screenshot is captured or written.
- The invoke path's frame capture is skipped for desktop sessions too. With the switch off, the desktop path never captures pixels, so it can never be the first capture that makes macOS ask about Screen Recording.
- The planner and the decision model get text only.

**When the switch is on:**

- A `CGPreflightScreenCaptureAccess` check runs before any capture. If Screen Recording is not granted, the panel shows the existing setup steps instead of capturing.
- Decision-model images for desktop sessions stay off until Phase 3 adds a strict consent for them.

**Other data that may leave the Mac:**

- Voice uses the streaming STT already in the dashboard (`/api/stt/prewarm`, `/api/ws/stt`).
- Spoken replies, which are off by default, use `/api/voice/synthesize`.
- Where audio and reply text go is decided by the person's existing voice settings. This RFC adds no new destination.

### 12. No new app refusals

A desktop session refuses exactly what every chat refuses. This RFC adds no app floor: System Settings stays a target the way `docs/system-specs/modules/computer-use.md` ("What no longer refuses") records it, and the self denylist still keeps the panel and the rest of Kiro Crew out of reach. What this RFC does add is the rule for its own setup: setup opens a System Settings pane only from the person's click and never operates it.

### 13. Settings

| Setting | Where | Default | Notes |
|---|---|---|---|
| Desktop agent on | electron-store `desktopAgent.enabled` | off | Setup turns it on. |
| Shortcut | electron-store `desktopAgent.hotkey` | empty until setup | Prefilled Command+Shift+Space. |
| Mode | config `computer_use.desktop_agent.mode` | `auto` | `auto`, `plan` or `realtime`. A preference, not a scope; live, no restart. |
| Speak replies | config `computer_use.desktop_agent.speak_replies` | `false` | |
| Approval mode for new chats | config `computer_use.desktop_agent.start_mode` | `approve_for_me` | As built since: Normal, Reads or Approve for me; a stricter choice for every chat wins. |
| Share screenshots | keystone `computer_use.json` leaf `desktop_agent_screenshots` | absent (off; as built since: on) | Only literal `true` or no leaf counts as on. |
| Desktop text to the decision model | decisions consent scope `desktop_text` | absent (no) | Strict, like `memory_text`. |

Budgets are code constants, not settings. There is no capability row and no `computer_use.*` scope.

### 14. Routes and frames

The routes are served on the existing gateway listener, with no new listener or port. Each route:

- answers only the owner's own dashboard session: `request["app"] == ""`, with teammates refused through `require_owner_for_dashboard_caller`;
- answers 404 off macOS;
- carries a `RouteAccess` label with tier `unstable`;
- refuses the credentials that app backends and the Computer Use shim present.

| Route | Action |
|---|---|
| `GET /api/computer-use/desktop-agent` | `desktop_agent.read` |
| `POST /api/computer-use/desktop-agent/summon` | `desktop_agent.summon` (records the front app, prewarms STT) |
| `POST /api/computer-use/desktop-agent/ask` | `desktop_agent.ask` |
| `POST /api/computer-use/desktop-agent/stop` | `desktop_agent.stop` |
| `POST /api/computer-use/desktop-agent/pause` | `desktop_agent.pause` |
| `POST /api/computer-use/desktop-agent/resume` | `desktop_agent.resume` |

The WebSocket frames `desktop_agent_state` and `desktop_agent_step` go to the owner's sockets only. Step frames carry the verb, the app name and the element label. They never carry pixels.

### 15. Harness parity

- The desktop chat runs on whatever `agent.acp_backend` and agent the operator selected. `agent.provider` stays `acp`.
- Plan needs only what any harness with the Computer Use MCP tools already has.
- The Realtime planner uses `run_bg_oneliner`, which every harness serves.
- Nothing in this design tests for a harness by its absence (H5), and the surface stays opt-in (H6).
- Phase 1 and Phase 2 are each proven on two selectable harnesses.

### 16. Modules and line caps

**Gateway side**

- New: `src/kiro_crew/computer_use/desktop_agent/`, containing `identity.py`, `hold.py`, `planner.py`, `moves.py`, `loop.py`, `decide.py` and `records.py`. The package imports no dashboard module.
- New: `src/kiro_crew/computer_use/dispatch_scope.py`, a shared overlay and frame-scope helper (`cursor_overlay.bind_gateway_loop`, `screencast.frame_scope`). `api_computer_use_invoke` and the loop both use it.
- New: `src/kiro_crew/dashboard/handlers/computer_use_desktop_agent.py` holds the routes and chat records.

**Line caps**

- `src/kiro_crew/computer_use/tools.py` is at 1,600 lines. The phase that adds the hold check to `_dispatch` first moves whole definitions into a sibling module and keeps `computer_use.tools` as the import path (`docs/system-specs/common/code-style.md`, Splitting a file).
- `decisions/gate.py` is at 1,487 lines. Adding the point and scope stays under the cap. Any larger growth gets the same kind of split.

**Shell side**

- New: `website/electron/runtime/desktop-agent/`.
- Changed: `close-hide-notice.js` (extra tray items), `window-lifecycle.js` (passes them on) and `main.js` (composes the owner).

### 17. Cost

Each Realtime move goes through `_dispatch`, which costs:

- a fingerprint walk before the action;
- the 0.15 s settle;
- the refresh walk after it;
- plus about 50 ms for the decision.

That comes to about 300 to 400 ms per move. `12+30=` therefore takes about 2 to 2.5 s of loop time, plus 1 to 3 s for the planner. That is still well under a Plan turn.

Any later speedup goes into `_dispatch` for every caller. Realtime never gets a bypass, such as skipping the refresh.

## Migration plan

**Phase 0: this RFC.**
- Add this document and its index row.
- Exit: the RFC is accepted on `main`. No decision record is reversed, so no superseding record is needed.

**Phase 1: panel, Plan mode, voice and the safety controls.** Contents:
- the shell owner;
- the panel route;
- setup;
- the desktop chat and its origin;
- desktop-session identity;
- the screenshot leaf and withhold;
- the hold (Stop, takeover, pointer rule) with the `tools.py` split;
- the routes and frames;
- spoken replies.

Exit criteria, on a real Mac, with a data home of its own and every grant clicked by a person:
1. A shortcut press shows the panel while the front app stays frontmost.
2. A spoken request becomes a Plan turn in a desktop chat that shows in History.
3. With the switch off, no tool result carries an image, no screenshot file is written, and no Screen Recording prompt appears.
4. Turning Computer Use off stops a live run, and setup never operates System Settings.
5. Pressing the shortcut during a run stops it, and Escape keeps working in every app.
6. A click into the driven app pauses the run.
7. The pointer position is unchanged unless the model named a pointer-moving method.
8. A shortcut press without a mic grant shows the step and raises no prompt.

**Phase 2: Realtime and Auto.** Partly built (section 8, "As built"). Contents: `dispatch_structured` (executor RFC section 3.5), the point `computer.task`, the scope `desktop_text`, the planner, the loop, the records and the Decisions card row.

Exit criteria:
1. "In Calculator, 12 plus 30" shows 42, with the front app unchanged and the pointer unmoved.
2. A hard-to-undo request stops with "Needs you" and is not handed to Plan. **As built, changed on 2026-12-31 by the owner:** the run leaves a hard-to-undo control alone and hands the rest to the agent, whose press of it goes by the approval mode of the chat.
3. An off-path run in Auto is handed to Plan.
4. On the session-LLM provider, or without `desktop_text` consent, Realtime is unavailable.
5. The decisions log holds opaque keys only.
6. The tool list still holds exactly the 11 tools.

**Phase 3: start while speaking, Show and images.**
- Blocked on Phase 2 measurements and on a strict `desktop_images` consent.
- Contents:
  - the planner starts on a stable partial transcript and is cancelled if the final differs;
  - Show highlights an element without acting;
  - with the switch on and the consent given, image requests and Box answers act through `app_post`, which does not move the pointer.
- Exit: the same proofs as Phase 2, plus pointer and egress checks with the switch on.

**Phase 4: listen-only keyboard tap.**
- Blocked on open question 2.
- Contents:
  - an Input Monitoring step, adding a third pane URL that stays byte-identical in `website/electron/external-scheme.js` and `website/src/pages/settings/computerUseSetup.ts`;
  - a listen-only `CGEventTapCreate` tap that never records key contents;
  - hold-to-talk.
- Exit: the tap reads event types and timestamps only, the permission is asked only from the step's click, and a denied grant leaves the Phase 1 behavior intact.

## Backward compatibility

- The 11 tools, their arguments and their results are unchanged for every session that is not a desktop session.
- `computer_use.json` gains one optional leaf, and absent means off. The sandbox disposition of the file is unchanged.
- Decisions consent gains one strict scope, and absent means no. The point registry gains `computer.task`.
- Config gains two keys with defaults. electron-store gains two keys. No shortcut is registered until setup.
- Slots gain one origin value, `desktop_agent`, set only by the desktop-agent route. No slot name is reserved and no existing slot changes meaning, so nothing is taken away.
- The tray template gains an optional input. Callers that do not pass it get the same menu as before.

## Security considerations

**Who can start what.**
- Only the owner's own dashboard session can call the desktop-agent routes. App tokens, teammates and the Computer Use shim credential are refused.
- Realtime starts only from such a send.
- The agent cannot start Realtime and cannot change the screenshot leaf (it is READONLY in the sandbox).

**Where refusals happen.**
- Every move from either mode goes through `_dispatch`, so the keystone, the self denylist, `check_app`, the fingerprint and the input-target checks apply unchanged.
- The new refusals (the hold and the pointer rule) run in band there, never at the fail-open PreToolUse gate.

**Pointer and focus.**
- `click_method` `auto` still never resolves to `global`.
- Realtime uses no pointer-moving method, and Plan uses one only when the model names it.
- Nothing is moved to the foreground silently: a verb that would take focus stops the run.

**Permissions.**
- No prompt except from a setup step's click.
- Nothing reads or writes the TCC database.
- Setup opens a System Settings pane only from the person's click and never operates it.

**Data that leaves the Mac.**
- With the switch off, only accessibility text leaves the Mac, both to the operator's harness and, with `desktop_text` consent, to the decision model.
- Audio and reply text follow the person's existing voice settings.

**Failure behavior.**
- Every new check fails closed: unknown identity during a live desktop run, an unreadable leaf, an unreadable consent and a failed idle read.
- The new modules are lock-guarded and never raise.

**Exposure.**
- No new listener, port or ingress.
- The routes sit on the existing gateway behind owner-only auth.
- The panel's IPC sits behind `assertLocalDashboard`.

### Recorded residuals

- **Injection inside the closed move set.** Window text can steer a Choice toward another element of the same app. This is bounded by:
  - the pinned app;
  - typed text that must come verbatim from the request;
  - the closed key list;
  - the risk stop and the per-move `as_expected` check. **As built:** code checks instead that the window shows what each step should have done. The questions say what a control is called, in quotation marks that no text of a window can end;
  - the budgets;
  - Stop.
- **Plan mode is the operator's normal agent.** If the agent has shell access, it could capture the screen with a system tool. The switch governs the observations that Kiro Crew's `computer_*` tools return, not the agent's shell.
- **Scheduled work escapes the desktop rules.** Work that the desktop agent schedules, such as a cron job, runs as its own session under the operator's normal settings, not under the desktop rules. **As built:** except a routine that works in apps, which runs under the desktop rules as a run in a panel chat of its own, as often as its schedule says, and waits up to four hours for a request that goes on or a locked screen. Only the person's own request in the panel makes one, and no card is shown for it, as the repository owner decided on 2026-12-26. [`computer-use.md`, "Routines"](../system-specs/modules/computer-use.md#the-desktop-agent-macos) owns the behaviour.
- **Content protection.** It hides the panel from the person's own screen shares and recordings.
- **Unrelated unresolved callers.** An `unresolved:` caller from another chat during a live desktop run gets the stricter desktop treatment.
- **Synthetic input and the idle probe.** The per-type idle times ignored the driver's own AXPress and pid-posted key in the 2026-12-15 measurement. A macOS release that changes that would make runs wait for their own moves; the proof re-measures it.

## Alternatives considered

- **Hiding the plan in agent replies.** A fenced plan block in agent replies, parsed and run by the shell, is a 12th tool hidden in text, and it lets an agent turn start a fast loop. Rejected.
- **A fast path that skips the refresh walk.** A dispatch option that skips the walk for in-process callers bypasses the chokepoint. Rejected; speedups go into `_dispatch` for everyone.
- **A System Settings floor, for every session or for desktop sessions only.** Either one reverses the recorded "What no longer refuses" behavior, and no request asked for a new refusal. Rejected.
- **A global Escape that pauses and stops.** It conflicts with the 2026-12-08 decision that a bare Escape never stops a reply, and a registered Escape reaches no other app while a run is live. Rejected; the shortcut is the stop.
- **Using the chat's own turn as the planner, and requiring trust or auto mode.** The first gives an agent turn the power to start Realtime. The second infers authorization from mutable approval state, which is the inference that `api_computer_use_invoke` refuses. Rejected.
- **Running PreToolUse again for desktop moves.** That hook layer fails open and is not relied on. Rejected.
- **A `computer_task` tool**, as the executor RFC sketched for its own surface. Rejected, because the 11-tool contract is frozen.
- **Control+Space, Command+Space or Option+Space as the default.** Rejected by settled point 2.
- **A keystone pointer to the current desktop chat.** Not needed, because the newest desktop slot is the current one.
- **An Input Monitoring tap in the first release.** Rejected by settled point 7, which keeps the first release free of a permission prompt.

## Deferred

- Decision-model images, Box answers, Show, and starting while the person is still speaking (Phase 3).
- The keyboard tap and hold-to-talk (Phase 4).
- Any Escape gesture that stops a run. It needs a maintainer's decision that supersedes the 2026-12-08 record.
- Remote Macs and other operating systems (settled point 5).
- An approval gate or countdown (settled point 1).
- Realtime runs that span more than one app.

## Open questions

1. Does focusing the field of a `type: "panel"` window activate Kiro Crew? If it does, the panel returns focus to the recorded front app when it hides. *As built:* a click on the panel does, the shortcut does not. The focus goes back when the panel hides, and also while it stays, once a run is live and nothing in the panel is to be typed in.
2. How does Phase 4 ask for Input Monitoring from the person's click without a native addon, given that grants follow the responsible process?
3. Are the per-run defaults (20 s, 60 steps, 600 decisions) right for desktop apps?
