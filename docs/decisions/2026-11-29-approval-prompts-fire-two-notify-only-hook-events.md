# Approval prompts fire two notify-only hook events

Summary: A dashboard chat turn's own approval card fires two notify-only Hooks-page events: `ApprovalRequested` when the card starts waiting and `ApprovalDecided` (`approved`, `rejected` or `expired`) when it ends, always in that order; neither can allow, deny or delay the call, and spec hooks still may not use the engine's permission trigger.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

A dashboard chat turn's approval prompt fires two Hooks-page events.
`ApprovalRequested` fires once when the approval card for the turn's own tool
call starts waiting for an answer. `ApprovalDecided` fires once when that card
is answered or ends, with `decision` set to `approved`, `rejected` or `expired`,
and always after that prompt's `ApprovalRequested` run has finished.

Both ignore exit code and stdout, run off the prompt's path, match on the tool
name like `PreToolUse`, and get `hook_event_name`, `cwd`, `session_key`,
`request_id` and `tool_name` on stdin. `tool_name` is the tool's own name, not
the call's title or command line, and there is no tool input and no sub-agent
key. A prompt is identified by `session_key` and `request_id` together, because
`request_id` alone repeats across sessions. `approved` means the prompt was
approved; the call can still be refused after that.

Neither event can allow or deny anything, so the decision in #41937 (a hook on
the engine's `PermissionRequest` trigger stays unsupported) stands, and an
agent spec or a `~/.kiro/hooks` file cannot use these names.

Out of scope, and the docs say these fire nothing: approval cards raised outside
the chat's own turn (a spawned sub-agent's, a scheduled run's or a task run's),
an MCP server's request for input, and approvals asked in a messaging-channel
turn.

## Why

- No hook event fired while an approval card was open: on the usual path
  `PreToolUse` fires before the card opens and does not fire again after the
  answer, so a script watching hooks could not tell "waiting for you" from
  "running a tool". The only outside signal was the OS notification, which is
  platform-specific and only sent while the dashboard is not focused.
- The second event is needed because nothing else marks the end of the wait
  until the tool finishes, and a rejected or expired card never gets there.
- Notify-only keeps the approval flow in Kiro Crew's hands, which is what
  #41937 protects.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/44088#issuecomment-7246684346 --
  the maintainer's decision (comment of 2026-11-28 on the issue).
- https://github.com/kirodotdev/KiroCrew/issues/44088 -- the issue.
- https://github.com/kirodotdev/KiroCrew/issues/41937 -- the `PermissionRequest`
  decision this leaves unchanged.
