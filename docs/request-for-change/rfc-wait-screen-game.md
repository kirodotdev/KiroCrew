---
title: A small game on the local dashboard's host-offline cover
status: draft
author: jeeshofone (drafted with an agent session)
created: 2026-11-19
last-audited: 2026-12-15
audited-at: 68855636fe
doc-pr: null
implementation-prs: [41137]
tracking-issues: [39419]
supersedes: []
superseded-by: []
---

# RFC: A game on the host-offline cover

**Status: fresh draft.** This revision of [#41136](https://github.com/kirodotdev/KiroCrew/pull/41136) proposes a game only on the host-offline cover. It changes no code. The [maintainer's ruling](https://github.com/kirodotdev/KiroCrew/pull/41136#issuecomment-7396367302) was to merge the RFC as a draft naming [#41137](https://github.com/kirodotdev/KiroCrew/pull/41137), with [fresh review after rebasing](https://github.com/kirodotdev/KiroCrew/pull/41136#issuecomment-7434381519). The [product review](https://github.com/kirodotdev/KiroCrew/pull/41136#pullrequestreview-6295778284) asks a PM to decide whether a game fits the product, particularly for enterprise users. Neither the game nor a default has been approved.

## Problem and current behavior

When a loopback dashboard loses its gateway, the host-offline cover can stay on screen until the gateway returns. It tells people what happened but offers nothing to do while they wait. A laundry-folding game might make a long wait easier. It might also distract from an outage or feel out of place at work. [#39419](https://github.com/kirodotdev/KiroCrew/issues/39419) raised the idea; the [original implementation review](https://github.com/kirodotdev/KiroCrew/pull/39420#issuecomment-7005098912) called for a decision before changing the default.

**Main at `68855636fe`:** `App.tsx` passes the cover kind to `website/src/shell/RelayReconnectingView.tsx`. For `cover="host"`, it displays a spinner and three lines of text. There is no game. `offlineCover()` in `website/src/utils/offlineReason.ts` rules out sign-in, connected or connecting states, relay windows and panes, relay causes, and non-loopback hosts before returning `host`. A lost connection to a forwarded port on localhost can still qualify. The update flow does not open a progress overlay or dialog on its own (`website/src/test/App.updatesNeverPopUp.test.tsx`).

**Implementation PR at `d8721d0109`:** #41137 still mounts `WaitGame` in three places: the host cover in `shell/RelayReconnectingView.tsx`, the update overlay in `App.tsx`, and the restart wait in `components/UpdateFoundModal.tsx` (all under `website/src/`). This draft covers only the first. If the proposal is accepted, #41137 must be narrowed and rebased before it can merge. Its [First Principles hold](https://github.com/kirodotdev/KiroCrew/pull/41137#issuecomment-7685175602) requires an accepted RFC on main. A draft merge does not clear it.

## Decision requested

First, should this outage screen offer a game at all? If so, how should someone start it? The author's original recommendation is the timer with an off switch. The choices remain open:

| Choice | Effect |
|---|---|
| Timer with an off switch | Show the game after 30 seconds, or sooner on Space when the page body has focus. A local setting disables both triggers. |
| Timer without an off switch | Use the same triggers. A person cannot turn off the offer. |
| Button only | Show **Play while you wait**. Waiting does not start the game. |
| No game | Keep the existing spinner and status text. |

A timer leaves a short wait unchanged without requiring someone to find a setting first. A button keeps play opt-in, but adds a control even on short waits. A hidden keyboard shortcut alone would be hard to discover. If a PM chooses a game, record the decision and the chosen behavior separately from merging this draft.

## Proposed scope

- Place the game below the host cover's status text. Keep that text readable and reachable. Do not show the game in windows 480 px tall or less. Remove it when the connection returns.
- Limit the change to the host cover. Exclude relay reconnecting views, non-loopback dashboards, update flows and the desktop splash page. Do not promise a game when the gateway is already down on the first page load.
- Decide whether a dropped Remote Tunnel Mode connection should get the game. The desktop app can forward a remote gateway to localhost (`website/electron/README.md`). If that case must be excluded, the implementation needs more than the hostname to identify a local gateway.
- A person could drag clothes to a table, fold and stack them, then reset the game. Keep play in the already loaded dashboard bundle: a missing gateway cannot serve a new chunk. Run no game loop before play; stop frames and release listeners on unmount.
- Keep the engine local to the page. Add no network calls, user-data reads, telemetry, dependency or persisted score. If the off switch is chosen, the wait component would read one browser preference, as the follow-up card does with `FOLLOWUP_START_SENDS_KEY`. The engine itself would not access storage.

## Accessibility and verification if accepted

Keep all actions usable by keyboard, including selecting, folding, stacking, cancelling and resetting. Use translated labels and accessible buttons alongside the canvas. Announce play results in a polite live region without changing how the cover announces connection status. Respect reduced motion and do not intercept Space from a focused control.

The narrowed implementation would need tests for the chosen trigger, the short-window rule, host versus relay covers, teardown on reconnect, and visible status text. Check keyboard-only play, screen-reader activation, reduced motion and absence of network or storage access in the engine. If an off switch is chosen, verify both the timer and Space stay inactive when it is off. For the button option, verify waiting alone never starts play.

## Rollback

Merging the draft changes no dashboard behavior. If the game is later approved and shipped, reverting the narrowed implementation would restore the original cover. Any opt-out key left in browser storage would be unread; there is no saved game state to migrate.
