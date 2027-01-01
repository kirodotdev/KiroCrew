# The monitor popover shows a watch's extra pull requests with their state

Summary: The chat composer's monitor popover lists a pull-request watch's `also_wake_on` extras under the watched pull request, each with its state.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

The chat composer's monitor popover shows every extra pull request a pull-request watch carries (`also_wake_on`),
listed under the watched pull request, each with its state.

## Why

- Extras already woke the session and were listed by `monitor_inspect`, but a person looking at the dashboard saw only
  the watched pull request, so nothing there said what the watch was waiting on.
- Watches must not be invisible while they run; this entry records that the extras are part of what the popover shows.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/40070#issuecomment-7239447043 -- the maintainer's ruling.
