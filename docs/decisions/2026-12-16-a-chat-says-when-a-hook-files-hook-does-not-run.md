# A chat says when a hook file's hook does not run

Summary: On the Kiro Agent backend a dashboard chat names, in one notice, up to three `~/.kiro/hooks` or turned-on `.kiro/hooks` hooks dropped because Kiro Crew cannot read their matcher (and counts the rest), the first time those files load in that chat, and says once per hook when a regex tool matcher could not be evaluated for a call; what loads, runs and blocks is unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-16

## Decision

On the Kiro Agent backend, for hooks in `~/.kiro/hooks/*.json` or in a turned-on folder's `.kiro/hooks/*.json`, a dashboard chat shows one notice naming the file, the event and the matcher of the hooks dropped because Kiro Crew cannot read their matcher (up to three, then how many more), the first time those files load in that chat (a new chat, or the next turn after **Turn on** or an edit), and says once per hook when a regex tool matcher could not be evaluated for a call, so that hook did not run for it; what loads, runs and blocks is not changed, and other places keep the log entries.

## Why

- Such a hook was skipped with only a log entry, so a guard the author relied on could stop running and nobody in the chat could tell.
- A notice, not a refusal: the hook was never going to run, and blocking every tool call for a matcher the person can fix in the file would stop work the hook did not ask to stop.
- Once per chat for each such hook: the turn after the files change says it, and later turns do not repeat it.
- Agent files' own `hooks` and the kiro-cli agent file keep their matcher rules, as recorded for the change this builds on.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46900#issuecomment-7783193667 -- the decision, as a maintainer listed in `MAINTAINERS.md`.
- https://github.com/kirodotdev/KiroCrew/issues/46900 -- the question.
- https://github.com/kirodotdev/KiroCrew/pull/52020 -- the change this builds on.
