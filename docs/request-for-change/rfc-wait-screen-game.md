---
title: A small game on the local dashboard's host-offline cover
status: draft
author: jeeshofone (drafted with an agent session)
created: 2026-11-19
last-audited: 2026-12-13
audited-at: 0a4971c5d9
doc-pr: null
implementation-prs: [52202]
tracking-issues: [39419]
supersedes: []
superseded-by: []
---

# RFC: A wait-screen game on the host-offline cover

Status: draft. Nothing is built on main and this document changes no code. It answers [#39419](https://github.com/kirodotdev/KiroCrew/issues/39419). The game was first proposed in [#39420](https://github.com/kirodotdev/KiroCrew/pull/39420), now closed, where First Principles asked for this decision ([comment](https://github.com/kirodotdev/KiroCrew/pull/39420#issuecomment-7005098912)). The implementation is [#52202](https://github.com/kirodotdev/KiroCrew/pull/52202), which replaces [#41137](https://github.com/kirodotdev/KiroCrew/pull/41137) and covers the host-offline cover only. Acceptance is requested from a maintainer, who records it on this Status line. Code references are to main at `0a4971c5d9` and to #52202's head `64539afb81`. The first draft also covered the update overlay and the update dialog's restart wait; main no longer has either, so this document now covers the host-offline cover only.

## Summary

When the gateway on this machine is not running, the local dashboard shows the host-offline cover: a few lines of status text until the gateway answers. #52202 adds a small laundry-folding game below that text. The game appears on its own after 30 seconds, or at once when the person presses Space while no control has focus. It never appears in a window 480 px tall or less, and it goes away when the gateway comes back.

Showing new content on the cover without anyone opting in changes a default, and `CONTRIBUTING.md` sends a changed default to an RFC first. This document asks a maintainer to decide whether the game is on by default, and proposes a setting to turn it off.

## Motivation

### Current state

The host-offline cover is `RelayReconnectingView` (`website/src/shell/RelayReconnectingView.tsx`) with `cover="host"`. `App.tsx` mounts it while this machine's gateway is down ("The gateway isn't running on this machine."), and it stays up for as long as the gateway stays stopped. The same component, without `cover="host"`, is the relay Crew window's reconnecting view.

The cover shows status text and nothing else. A stopped gateway can keep it up for minutes or until the person acts.

Updates no longer have a wait screen of their own: an update never opens a dialog or overlay by itself (`website/src/test/App.updatesNeverPopUp.test.tsx`).

### Problem

A long wait on a static page looks like a hang. That is when a person is most likely to close the tab or start restarting things by hand. The status text already says what is happening. The page offers nothing to do while it stays true. Browsers handle the same moment on their offline page with a small game.

## Goals

- Give the person something to do during a long wait on this machine's own dashboard.
- Change nothing for a short wait: a gateway that comes back inside 30 seconds leaves the cover exactly as it is today.
- Keep the cover's status text where it is, above the game.
- Add no request, telemetry or new dependency, and no stored game state. The only stored value is the opt-out setting, if accepted.

## Non-goals

- A relay Crew window's reconnecting view, or any dashboard on a non-loopback origin. They get no game, as they get no host-offline cover today.
- Update waits. Main has no update wait screen to put a game on.
- The desktop app's own splash page (`website/electron/loading.html`). It is a separate `file://` page outside the web bundle; it could get the game in a later PR with its own review.
- The first load of a dashboard whose gateway is already down with nothing cached. The browser's own error page shows, as today.
- Any other game, a score that persists, or a game anywhere outside the host-offline cover.

## Design (as #52202 builds it)

- **Component.** `WaitGame` (`website/src/components/laundry/WaitGame.tsx`) renders inside `RelayReconnectingView` when `cover` is `"host"`, below its text. Before it appears it renders nothing and starts no game loop.
- **When it appears.** After `WAIT_GAME_DELAY_MS` (30 000 ms), or at once on Space. Space counts only when focus is on the page body, not on a control or editable field, so it never presses, types into or scrolls something the person is using.
- **Where it appears.** Only where main already shows the host-offline cover: `offlineCover()` in `website/src/utils/offlineReason.ts` returns `"host"` on a loopback hostname. That covers a browser on localhost and the desktop app. It also covers the desktop app's Remote Tunnel Mode, which loads a remote gateway through an SSH forward on `localhost:<port>` (`website/electron/README.md`). The hostname cannot tell that forward from a local gateway, so a dropped tunnel shows the cover, and with it the game. Keeping the game off tunnelled dashboards needs a positive local-gateway signal; see Open questions.
- **What it is.** A canvas game (`engine.ts`, `geometry.ts`, `laundry.css`): drag clothes to the table, tap to fold, stack them on the pile. Now and then the folded sheet at the bottom of the pile turns into the Kiro ghost and floats away. A **Reset game** control (a `<Btn>`, also R) starts over and resets the count. It runs its own frame loop and does not use Framer Motion.
- **Bundling.** The game ships in the main bundle. While the gateway is down a lazily loaded chunk could not be fetched, and a failed chunk load makes the dashboard reload itself.
- **Isolation.** It makes no fetch, XHR or WebSocket call and reads or writes no storage. A test checks both the calls at runtime and the source for their names.
- **Text.** 26 catalog keys (`app.laundry_*`) in every locale under `website/src/i18n/locales/`.
- **Short windows.** In a window 480 px tall or less (`(max-height: 480px)`), neither the timer nor Space shows the game, so a short window keeps today's cover.
- **Change to the cover around it.** The cover scrolls on a short window so the game never pushes its text off screen.
- **Ending.** The game unmounts with the cover. `stop()` cancels the frame loop and removes every window listener.

## The decision asked of a maintainer

Should the game appear on its own after 30 seconds, with no opt-in, in windows taller than 480 px?

This RFC recommends **yes, on by default after 30 seconds, with an opt-out setting added to #52202 before it merges** (option 1 under Opt-out setting below).

The reasons for on by default:

- The people who most need it are the ones who do not know it exists. An opt-in setting would be found only by people who had already sat through a long wait.
- 30 seconds is well past a quick gateway restart, so the common case is unchanged.
- It shows only in a browser or desktop app on the person's own machine, never on a shared dashboard on a non-loopback origin.
- It adds content below the status text and removes nothing, so the screen still says what is wrong.

## Alternatives considered

- **Opt-in only (a setting, default off).** Rejected: almost nobody turns on a setting for a screen they hope never to see, so the game would rarely appear where it helps. The opt-out below gives the people who do not want it the same control.
- **A visible "Play while you wait" button, with no auto-show.** The strongest alternative: nothing appears unasked, and a person sees the offer. Rejected as the default because the button is new chrome on every cover, including short ones, where today there is none, and it still needs a click from someone who may have stepped away. If the maintainer prefers no unasked content, this is the shape to choose, and #52202 can switch to it by replacing the timer with a button; the game itself does not change.
- **Space only, no timer.** Rejected: a hidden key nobody is told about is the same as not shipping it.
- **No game.** Keeps the cover as it is. Rejected because the problem above stays, but it is a reasonable answer if the maintainers want the cover to carry status only.

## Opt-out setting

Proposal: one dashboard setting, **Show a game while this machine's gateway is down**, default on, in Settings (the follow-up card's setting sits in `website/src/pages/settings/ChatPanel.tsx`). When it is off, `WaitGame` renders nothing, the timer does not start and Space does nothing.

The setting must be readable while the gateway is down, so it lives in the browser's `localStorage`, the way the follow-up card's setting does (`FOLLOWUP_START_SENDS_KEY` in `website/src/pages/chat/followupStartSends.ts`). That is a read of one key by the wait component, not by the game, so the game's own no-storage rule still holds.

#52202 has no such setting yet. The maintainer is asked to pick one of these, and this RFC recommends the first:

1. **Accept, with the setting.** The setting is added to #52202 before it merges, and #52202 does not merge without it. Recommended: the First Principles finding names the missing off switch, and an on-by-default feature should arrive with its off switch.
2. **Accept without an off switch.** The maintainer records on the Status line that the game ships on by default with no setting, and #52202 merges as it is.
3. **Choose the button alternative.** #52202 replaces the timer with a "Play while you wait" button before it merges.

Whichever is picked, the maintainer records it on the Status line, and the front matter `status` and the README row move from `draft` to `accepted` when this document merges, so the First Principles lane can read the decision off the base branch.

## Accessibility

- **Keyboard.** Invisible buttons that the game loop keeps over each drawn item let a keyboard user reach each item with Tab and pick it up with Space. The arrow keys then choose the basket, table or pile, Enter folds and Escape cancels. R starts over. A keyboard-only game can fold, stack and reach the ghost (tested).
- **Screen readers.** The canvas is `aria-hidden`. The game is a labelled group with a help line, each item button has a spoken name from the catalog, and results go to one polite live region. The host-offline cover itself stays a non-live region, so the game does not make the cover announce.
- **Reduced motion.** Under `prefers-reduced-motion: reduce` an idle scene requests no frames and the message toast does not animate.
- **Focus.** Space does not start the game from a focused control, so it never takes a key press meant for something else.

## Tests

From #52202:

- `components/laundry/WaitGame.test.tsx`: nothing renders and the engine does not start before 30 s; it starts at 30 s or on Space; Space on a focused control is ignored; no game in a window 480 px tall or less; no game on a non-loopback host; unmount stops the engine; labels come from the catalog.
- `components/laundry/engine.test.ts`: reduced motion requests no idle frames; `stop()` removes every listener; a keyboard game folds, stacks, counts and reaches the ghost; a screen reader's plain click works; no network or storage call, at runtime or named in the source.
- `shell/RelayReconnectingView.test.tsx` and `test/App.offlinePill.test.tsx`: the game on the host-offline cover, below its text, gone on reconnect; no game on the relay reconnecting view.

The opt-out setting, if accepted, adds one test that the game stays absent on the cover with the setting off.

## Rollout and reversibility

The game ships in the next release once #52202 merges. The game persists no state. The opt-out setting, if accepted, stores one `localStorage` key, and it changes no API, config file or data format. A `git revert` of #52202 removes the game and the setting. Any key already stored stays in the browser, unread and harmless, so this is still a two-way door. Changing the 30-second delay, or switching to the button alternative, is a one-line or one-component change.

## Security considerations

None new. The game runs only in the page, makes no request, reads no user data and is shown only on loopback origins.

## Open questions

- On by default after 30 s, the button alternative, or neither?
- Which of the options under Opt-out setting: with the setting (recommended), without one, or the button?
- Should the desktop app's splash page get the game later, under this decision or a new one?
- Should the game also show on a dropped Remote Tunnel Mode connection, where main already shows the host-offline cover? If not, #52202 needs a positive signal that the gateway is on this machine before it merges, because the loopback hostname cannot provide one.
