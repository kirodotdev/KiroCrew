# With the Runtime Fabric on, sessions with different governance profiles share an engine

Summary: With the Runtime Fabric preview on, a session's governance profile does not decide which KAS engine it runs on, so sessions with different profiles may share one; the tool gate still evaluates `POLICY ∩ PROFILE` for each session, and a session that takes a neighbour's token can reach a gateway route under the neighbour's profile (accepted gap).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-21

## Decision

With the Runtime Fabric feature preview on, a session's governance profile does not
decide which KAS engine it runs on: sessions with different profiles may share one
engine. Kiro Crew's own tool gate still evaluates `POLICY ∩ PROFILE` for each session
from that session's own profile. With the preview off, main's placement applies.

## Why

- The Runtime Fabric is a performance change. One pool saves the most memory.
- The policy, the profiles and the tool gate do not change.
- Accepted gap: a session that takes another session's token on the same engine can
  call a gateway route as that session, and the route reads that session's profile,
  the computer-use row included. On main one process already holds a parent chat and
  its sub-agents; sharing widens that to unrelated sessions, such as a cron job and a chat.
- Not chosen: the profile as a field of the pool key, which keeps main's reach at an
  estimated 200 MiB for each profile in use.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/51476
