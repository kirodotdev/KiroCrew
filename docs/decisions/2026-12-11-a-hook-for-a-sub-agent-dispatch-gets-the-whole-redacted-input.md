# A hook for a KAS sub-agent dispatch gets the call's whole redacted input, where the approval card shows a cut task

Decided by: Swarina Jaiswal (author of the pull request that makes the change)
Date: 2026-12-11

## Decision

A hook's PreToolUse for a KAS sub-agent dispatch carries the whole `rawInput` of the call in `tool_input`, masked at least as much as the approval card's text.

## Why

- The card for a dispatch shows the agent and its task cut to `APPROVAL_TASK_MAX`. The engine's frame for the call has no tool event, so a hook that wants to judge the call, such as a hook that refuses a task naming a protected path, got no `tool_input` at all.
- The cut is for the card's room, not for secrecy. The hook gets the same structured masking as the params of any other call (header values, credential names beside their values, the loaded credential policy), so a credential in the task is masked before the hook reads it.
- The rule that a hook never sees more than the card shows is replaced for this call by "masked at least as much as the card". The masking guarantee is the same; the length is not.
- The reply a hook receives in PostToolUse is scanned whole, always, and then cut, so the owner's redaction setting does not stand that scan down.
- A turn holds the input of at most 256 unclosed dispatches, and none that renders past the tool-call payload bound. A call over either gets no `tool_input` and still gets its PostToolUse.
- The approval card, the grants and every other loop's hook payload are unchanged.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/45222: the issue.
- https://github.com/kirodotdev/KiroCrew/pull/51011: the pull request. The design review there asks for this change to be recorded as a decision; a maintainer restates it on that pull request before it merges.
