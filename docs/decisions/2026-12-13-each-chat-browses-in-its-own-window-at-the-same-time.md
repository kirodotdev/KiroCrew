# Each chat browses in its own browser window, and chats browse at the same time

Summary: Each chat's browser work runs in a window of its own, one op at a time per window and many windows at once, sharing one sign-in profile by default (`browser.isolation: shared`); a sub-agent gets its own window its parent can list but not drive, a takeover holds only that chat's window, and `browser.windows.max_open` and `browser.windows.idle_minutes` bound the open windows.
Decided by: bolichen97 (maintainer)
Date: 2026-12-13

## Decision
Each chat's browser work runs in a window of its own, keyed by the chat's session key, with one op at a time per window and many windows at once, sharing one sign-in profile by default, with a cap on open windows and an idle close.

## Why
Ops from different chats ran one at a time behind one gateway-wide lock, so a slow page in one chat delayed every other chat and a fast op behind it could fail with `browser_busy`. The ruling keeps one window doing one thing at a time, lets different chats run in parallel without seeing or driving each other's windows, keeps `browser.isolation: shared` the default so a site signed in once works in every chat and cron, gives a sub-agent its own window that its parent can list, makes a takeover hold only that chat's window, and bounds memory with a window cap and an idle close. Named profiles are a follow-up.

## Evidence
- Ruling comment: https://github.com/kirodotdev/KiroCrew/issues/43372#issuecomment-7690886742
- Issue: https://github.com/kirodotdev/KiroCrew/issues/43372
