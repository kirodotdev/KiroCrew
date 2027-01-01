# YOLO lives in Settings > Security and applies to the whole gateway or per chat

Summary: YOLO leaves the picker for the bottom of Settings > Security (off by default, type-YOLO confirm) with a Per chat (preselected) or Whole gateway scope; Whole gateway locks the picker, Per chat adds a red YOLO item per local chat with its own timer that reaches the chat's sub-agents and background turns but never a cron; Slack `/yolo` follows the scope (supersedes the 2026-12-10 YOLO card, 2026-12-13 waiting-card and 2026-11-15 timeout-note entries).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-15
Supersedes: 2026-12-10-the-security-yolo-card-turns-auto-approve-on-and-off.md
Supersedes: 2026-12-13-turning-yolo-on-answers-a-waiting-card-yolo-would-not-have-drawn.md
Supersedes: 2026-11-15-the-approval-timeout-note-advises-yolo-only-when-yolo-would-answer.md

## Decision

YOLO leaves the chat picker: it is turned on at the bottom of Settings > Security (red, off by default, after the type-YOLO confirm) with a scope, Per chat (preselected) or Whole gateway; Whole gateway is the process-wide grant and locks the picker with a link to Settings; Per chat adds a red YOLO item to each local chat's picker that turns on YOLO for that chat only, reaching its sub-agents and background turns and never a cron, a channel or an app; each chat's YOLO has its own timer from `agent.yolo_duration` with the same policy clamp and `until_shutdown`; turning YOLO on in a chat answers only that chat's waiting cards YOLO would not have drawn; Slack `/yolo` and `!yolo` follow the scope (per chat: that channel's chat only); a declared YOLO (`agent.dangerously_skip_permissions`, `gateway --approval yolo`) is the whole-gateway YOLO; and the approval-timeout note, still shown only when YOLO would have answered the prompt, points to Settings > Security.

## Why

- The owner's rulings for the security-modes redesign, restated on the public issue: YOLO in Settings with a scope, Per chat by default, the picker locked under Whole gateway, one timer per chat, Slack following the scope.
- YOLO is now true YOLO (it also approves the deny rules the owner turned on), so turning it on belongs in one deliberate place.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/50546#issuecomment-7758521847 -- the maintainer's ruling.
- Checked and unchanged, since each reads "under YOLO" for the chat YOLO reaches: `2026-12-07-browser-steps-need-no-card-under-yolo-or-trust-all-tools.md`, `2026-11-25-browser-js-runs-with-no-card-under-yolo-trust-or-site-trust.md`, `2026-12-09-yolo-and-trust-all-tools-chats-do-not-ask-for-confirmation-in-prose.md`.
