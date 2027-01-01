# In the desktop app, Pop out in a crew opened through the relay opens a desktop window on that crew's own session

Summary: In the desktop app, Pop out in a crew opened through the relay opens a desktop window on that crew's own address and session, with the same protections as its tab; the relay access is added only to that crew's own requests, and the window closes when the crew's tab or window closes or the crew is unloaded.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-30

## Decision

In the desktop app, Pop out in a crew opened through the relay opens a desktop window on that crew's own address, in the crew's own session with the same protections as its tab, and the window closes when the crew's tab or window closes or the crew is unloaded.

## Why

- Each window still opens only pages from its own gateway: for this window, the crew's own address.
- The crew's relay access stays where it is: the desktop app adds it only to that crew's own requests, the page can never read it, and it is never added outside the crew's own session.
- The 2026-11-22 decision on Remote Crew pop-outs left crews opened through the relay to their own follow-up issue; this is that issue's decision.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/44723#issuecomment-7266532312 -- the maintainer's decision comment.
- https://github.com/kirodotdev/KiroCrew/issues/44723 -- the request this decision answers.
- [2026-11-22-a-remote-crew-pane-pops-out-into-a-framed-desktop-window.md](2026-11-22-a-remote-crew-pane-pops-out-into-a-framed-desktop-window.md) -- the related decision for crews reached over SSH.
