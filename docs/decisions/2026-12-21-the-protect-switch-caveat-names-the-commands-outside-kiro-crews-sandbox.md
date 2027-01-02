# The permission-rules switch's caveat names the commands that run outside Kiro Crew's sandbox

Summary: Under "Stop the agent from editing its own permission rules" in Settings → Security → Safety switches, the caveat reads "Commands that run outside Kiro Crew's sandbox (sandbox off, macOS sessions delegated to kiro-cli's own sandbox, Windows), or in a chat whose agent started before this was turned on, can still change these rules." (supersedes the 2026-11-22 safety-switch copy entry for that one line).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-21
Supersedes: 2026-11-22-the-safety-switch-copy-says-only-what-each-switch-does.md

## Decision

Under "Stop the agent from editing its own permission rules" in Settings →
Security → Safety switches, the caveat line reads, in every shipped language,
"Commands that run outside Kiro Crew's sandbox (sandbox off, macOS sessions
delegated to kiro-cli's own sandbox, Windows), or in a chat whose agent started
before this was turned on, can still change these rules."
This supersedes the 2026-11-22 entry for that one line only: every other
string it names is unchanged.

## Why

- While this switch is on, Kiro Crew's own sandbox on Linux and macOS now also
  makes kiro-cli's permission rule files read-only for the commands the agent
  runs, so the old line ("they can change these rules whether this is on or
  off") became false for a command inside that sandbox.
- The superseded entry's reason still holds and is why the line changes: each
  string says only what the code does. The new line names where the switch
  does not reach: outside that sandbox, and a chat whose agent was already
  running, which keeps the sandbox it started with.
- The security model documentation, not this line, names the Linux cases the
  sandbox does not seal.

## Evidence

- The superseded entry,
  `2026-11-22-the-safety-switch-copy-says-only-what-each-switch-does.md`.
- https://github.com/kirodotdev/KiroCrew/pull/56535#issuecomment-7908364424 --
  the decision restated on the pull request, as an agent sign-off for @bolichen97
  under the grant in `2026-12-18-agents-may-sign-off-for-bolichen97.md`, relaying
  the owner's 2026-12-21 approval of this change and the caveat ruling made under
  the owner's delegation.
