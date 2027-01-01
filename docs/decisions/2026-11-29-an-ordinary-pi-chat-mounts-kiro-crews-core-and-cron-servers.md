# An ordinary Pi chat mounts Kiro Crew's own core and cron servers directly

Summary: A Pi chat that is not a Bot's own chat or one of its workers mounts Kiro Crew's core and cron servers directly when its spec's `tools` names them or it has no usable spec file, and the Real Adapter probe's Pi tool-bytes ceiling is re-pinned to their measured size until tool specs are deferred.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision

A Pi session that is not a Bot's own chat or one of its workers mounts Kiro Crew's
`kirocrew-core` and `kirocrew-cron` servers directly when its agent spec's `tools` names
them or it has no spec file Kiro Crew can use, as a Bot's chat on Pi already does, and the
Real Adapter probe's Pi tool-bytes ceiling is re-pinned to the measured size of those tool
specs, a ceiling that drops back to the target once they are deferred (#30603).

## Why

- It is the only option that gives a default Pi chat the tools its agent spec names;
  routing the two servers through the MCP gateway relays the same tool list, and a smaller
  or deferred tool surface is the design question parked on #30603.
- The probe's Pi ceiling of 40,000 bytes was recorded while an ordinary Pi chat mounted none
  of these servers; the probe's expectations file says a change that moves a measurement
  updates it.
- The cost was stated with the decision: every request of such a session carries these
  tool specs, which a small-context model does not fit; a chat on the default agent and the
  workers and sub-agents it opens run without them when the refs are removed from that
  agent's `tools`.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/42217#issuecomment-7251872348 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/42217 -- the issue.
