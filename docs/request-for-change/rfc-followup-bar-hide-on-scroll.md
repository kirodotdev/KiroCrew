---
title: The follow-up options bar hides while the reader scrolls up the transcript
summary: "Nothing built; it changes no code. Answers [#21634](https://github.com/kirodotdev/KiroCrew/issues/21634) (`tier:T3`, parked); acceptance requested from a maintainer. Proposes hiding the `FollowUpBar` while the reader scrolls up the transcript, on every chat surface, by giving `useCollapseOnScroll` (`hooks/useCollapseOnScroll.ts`) an up direction and a real-input gate."
status: draft
author: smeyffret, with kirocrew
created: 2026-12-08
last-audited: 2026-12-21
audited-at: e27648fbeb
doc-pr: null
implementation-prs: []
tracking-issues: [21634]
supersedes: []
superseded-by: []
---

# RFC: The follow-up options bar hides while the reader scrolls up the transcript

Status: draft. Answers [#21634](https://github.com/kirodotdev/KiroCrew/issues/21634)
(`tier:T3`, parked). It changes a default, so under CONTRIBUTING.md it is a large
change: this document goes up as its own pull request, and a maintainer accepts it there
before the code PR opens. A prototype exists on the
[`feat/followup-hide-on-scroll`](https://github.com/smeyffret/KiroCrew/tree/feat/followup-hide-on-scroll)
branch of a fork; it is not a pull request.

## Problem

The options bar sits in the composer, so it stays on screen at every scroll position. In
the `multiline` layout a chip is capped at about half the row (18rem to 26rem), so on a
phone each long option takes a row of its own. Even the one-row `scroll` layout keeps a
row of chips over the text. A reader who scrolls up to read a long answer has less room
to read it. The bar also offers answers to a question they have not finished reading.

## Current state on main (`e27648fbeb`)

- Four hosts show the bar. On the main chat page (`ComposerDockView`) and the split-view
  pane (`ChatPane`), `ChatInput` renders `FollowUpBar` inside the composer's
  `input-area`. The side panel (`SideChat`) and the app chat embed (`ChatEmbed`) render
  `FollowUpBar` themselves, outside `ChatInput`.
- Nothing hides or collapses the bar. Its only switch is the layout, Settings -> Chat ->
  Follow-up bar layout.
- The transcript already tells real reader input apart from programmatic scroll
  (`attachUserScrollIntent`: wheel, touch, scrollbar drag, scrolling keys), and each
  host already knows whether the transcript is at the bottom (the jump-to-bottom button
  uses it).
- `useCollapseOnScroll` (`website/src/hooks/useCollapseOnScroll.ts`) already collapses a
  region on scroll, with a travel threshold and a settle window. Its one caller is the
  Artifacts page chrome on phones. It hides on the way DOWN and reopens at the top, and
  it counts every scroll event, because that list never scrolls by itself.

## Proposal

On every surface, the bar hides while the reader scrolls up, and comes back when they
scroll down or a new answer arrives. Desktop and mobile behave the same.

| Event | Bar |
|---|---|
| Reader scrolls up more than 48 px, farther from the bottom than the bar's height plus 96 px (the first scroll event after the bar appears counts) | hides |
| Reader scrolls down by any amount, including right after a hide | shows |
| Transcript reaches the bottom, by any means | shows |
| A new set of options arrives (new turn) | shows |
| Programmatic scroll: streaming auto-scroll, keyboard open or close, composer resize, content growth | no change |
| Focus is inside the bar | does not hide |
| The bar shows an error (a failed send or note action) | shows, and stays shown |

- The rule reuses `useCollapseOnScroll` rather than adding a second hook: it gains a
  direction (collapse on the way up, reopen at the bottom) and an optional gate that
  drops scroll with no recent reader input. The chat transcript needs the gate because
  it scrolls itself while an answer streams. With no options the hook behaves as it does
  today, so the Artifacts page is unchanged.
- The gate counts a scroll only when real reader input happened in the last 800 ms, or
  while a pointer pressed on the transcript is still held, so a slow scrollbar drag
  counts. The hook already ignores scroll for its settle window after a toggle
  (`COLLAPSE_MS` plus 80 ms, 589 ms), so the reflow from its own collapse cannot flip it
  back. Inside that window the reader's own scroll down still brings the bar back, since
  the reflow moves the other way. The bar's transition uses the same `COLLAPSE_MS`, as
  the hook requires.
- Hidden means collapsed to zero height and faded, but still mounted: picked chips and a
  pending send survive a hide and show. While collapsed the bar is `inert` and
  `aria-hidden`, so keyboard and screen-reader users never land on an invisible chip.
- Reduced motion: no transition, the bar goes and comes back.
- The up direction finds the bottom from the scroller's own geometry. Within 4 px of the
  bottom the bar always shows. It hides only farther from the bottom than its own height
  plus 96 px: closer than that, its own collapse would land the reader at the bottom and
  reopen it, which reads as flicker.

Screenshots (fake session, 1440x900 and 390x844, Before and After, at bottom, scrolled
up, scrolled back down) are on this document's pull request. In the After build the
scrolled-up shot shows the transcript running down to the composer. In the Before build
the chips cover the last lines.

## Decisions for the reviewer

1. Change the default for everyone, or put it behind a setting? The proposal changes the
   default and adds no setting. Two-way door: a setting under Settings -> Chat ("Hide
   options while scrolling up", default on) is a small follow-up if users ask to keep the
   bar pinned.
2. All surfaces at once? The proposal covers all four hosts in one PR. Each host passes
   its own transcript scroller to the shared hook and its result to the bar, so the two
   hosts that render `FollowUpBar` outside `ChatInput` get the same wiring. The issue
   asked for every surface.

## Alternatives

- A second, chat-only hook (the first prototype). It works, but it duplicates the
  threshold and settle-window logic `useCollapseOnScroll` already owns, and the two
  would drift.
- Show the options inline after the last assistant message, scrolling with the text. It
  fixes the cause, but it moves the bar out of the composer on every surface and needs a
  rule for which message owns live options. Reopen if the team wants options shown with
  the message they answer, for other reasons too.
- A collapse toggle on the bar, mobile only. Changes no default, but the reader taps it
  on every turn.

## Risks

- iOS momentum: the coast after the finger lifts counts only for 800 ms after the last
  touch move. A long flick can stop adding travel, but cannot hide the bar by itself.
  Not tested on a real iPhone; headless touch drags work.
- A reader who scrolls up to find an option and expects it there. Any downward scroll
  brings it back, and the jump-to-bottom button does too.

## Prototype

Commit `d488b0f3ff` on the fork branch above, based on `253372f7f4`: 14 files,
+670 / -31. The shared hook gains 18 tests for the up direction and 6 that pin the
default down direction, and the bar has 7 render tests; the existing `useCollapseOnScroll`
and Artifacts page tests pass unchanged. The related frontend suites pass (329 files,
4,020 tests), and `tsc` and `eslint --max-warnings=0` are clean on the changed files.
Each rule has a mutation check: reverting it fails at least one test.
