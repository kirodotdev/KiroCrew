# A Claude Code chat in auto mode can be moved to default between replies

Summary: A dashboard chat whose Claude Code session runs in `auto` gets a control, usable between replies, that moves the live session to `default`; there is no dashboard switch into `bypassPermissions` or any other Claude Code mode that approves calls on its own.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-12

## Decision

A dashboard chat whose Claude Code session runs in `auto` gets a control, usable
between replies, that moves the live session to `default`; Kiro Crew offers no
dashboard switch into `bypassPermissions`, or into any other Claude Code mode that
approves calls on its own.

## Why

- In `auto` Claude Code's classifier approves a call without asking Kiro Crew, and
  the dashboard had no way out of it mid-session. In `default`, a call Claude Code's
  own settings do not already allow or deny goes to Kiro Crew for approval, so the
  person can approve it once.
- In `bypassPermissions` a call runs without asking Kiro Crew first (#12743), and the
  issue asks to keep Kiro Crew's own checks.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/34768#issuecomment-6822114460 -- the
  maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/34768#issuecomment-6840162747 -- the
  decision kept after the reporter's reply.
- https://github.com/kirodotdev/KiroCrew/issues/34768 -- the issue.
