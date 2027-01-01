# A Codex model list replaces the saved model list on its first read

Summary: When a Codex chat reads a model list that drops models the saved list holds, the saved list takes it at once, so the picker with no chat open and after a restart offers only what Codex listed last; every other harness still waits for a second chat to report the same smaller list.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-30

## Decision

When a Codex chat reads a model list that drops models Kiro Crew's saved cross-chat
list holds, the saved list takes that list at once, so the picker with no chat open
and after a restart offers only what Codex listed last; every other harness still
waits for a second chat to report the same smaller list.

## Why

- The wait kept the Codex picker offering, with no chat open and after a restart,
  models the account's list had dropped: a reproduction with the real Codex adapter
  needed three chats under the new account, across one restart, before the saved list
  narrowed.
- Accepted cost (from reading Codex's source, not measured): when Codex cannot read
  the account's model list in a chat, it lists its built-in models, which can lack
  some the account has; those drop out of the saved list until the next chat that
  reads the account's list, which puts them back.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/44386#issuecomment-7267488206 -- the
  maintainer's decision on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/44386#issuecomment-7253544494 -- the
  reproduction.
