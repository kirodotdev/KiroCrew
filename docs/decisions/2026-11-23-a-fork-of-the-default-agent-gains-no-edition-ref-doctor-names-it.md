# A fork of the default agent gains no edition server ref; `kirocrew doctor` names the missing ref and the fix

Summary: Kiro Crew does not write an edition server's `@<server>` ref into a crew's fork of the default agent; `kirocrew doctor` names each fork that lists such a server without the ref the default agent carries, and says how to add it.
Decided by: Bolin Chen (@bolichen97), maintainer
Date: 2026-11-23

## Decision

Kiro Crew does not write an edition server's `@<server>` ref into a crew's fork of the default agent; `kirocrew doctor` names each fork that lists such a server without the ref the default agent carries, and says how to add it.

## Why

- A fork is the user's own copy of the default agent, and on a fork that follows its parent the tools list changes only through the owner's review, so adding a tool reference automatically would grant something nobody approved.
- Option not chosen: extending the one-time edition grant to forks. It would add a tool reference no owner approved into a file the user owns, and on a fork that follows its parent a direct file write fails the reviewed digest, after which that fork's sessions are refused.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/41096#issuecomment-7097656489 -- the decision, as a maintainer.
- https://github.com/kirodotdev/KiroCrew/issues/41096 -- the report.
