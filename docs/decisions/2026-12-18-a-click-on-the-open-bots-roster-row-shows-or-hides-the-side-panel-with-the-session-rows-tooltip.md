# A plain click on the open Bot's roster row shows or hides the side panel, with the session row's tooltip

Summary: On desktop a plain click on the open Bot's row in the Bots roster shows or hides the side panel through the open chat's session-row gesture (the same delay, no toggle from a keyboard press or from a double-click within the delay, and none over the New crewmate card or a failed open), and while that click would toggle the row carries the session row's tooltip.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18

## Decision

On desktop, a plain click on the Bot already open in the Bots roster shows or
hides the side panel through the open chat's session-row gesture (the same
delay, no toggle from a keyboard press or from a double-click within the delay,
and none over the New crewmate card or a failed open), and while that click would toggle the row
carries the session row's tooltip ("Click again to show or hide the side
panel", with the shortcut when one is set).

## Why

- The issue asks for the session row's behaviour under the same conditions.
- The session row's gesture shipped with this tooltip (#39549).
- A maintainer reviewing the change asked for a hint, so that the panel closing
  on a click meant to return to the chat does not feel like a glitch. The side
  panel button's tooltip and the shortcut help do not name the session row's
  click, so the row tooltip is the one placement both rows share.
- A click on the open Bot while the "gone" notice shows still toggles, since the
  session row has no such exception.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/54999#issuecomment-7830760619 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/pull/54999#issuecomment-7829757080 --
  the review that asked for a hint.
- https://github.com/kirodotdev/KiroCrew/issues/54923 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/39549 -- the session row's gesture
  and its tooltip.
