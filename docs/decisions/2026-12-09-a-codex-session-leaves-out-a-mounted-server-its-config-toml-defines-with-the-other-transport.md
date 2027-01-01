# A Codex session leaves out a mounted MCP server that its config.toml defines with the other transport

Summary: On the Codex harness a server Kiro Crew mounts for a session is left out of it, with a gateway log warning naming it and both transports, when the user's own codex `config.toml` defines the same name with the other transport; Kiro Crew's own servers are never left out and a project's `.codex/config.toml` is not read.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-09

## Decision

On the Codex harness, a server Kiro Crew mounts for a session is left out of that session, with a gateway log warning naming it and both transports, when the user's own codex `config.toml` defines the same name with the other transport (`command` against `url`). Kiro Crew's own servers are never left out, and a project's `.codex/config.toml` is not read for this, so a clash with either still fails the start. Renaming either entry keeps both.

## Why

- codex merges a session's server into the same-named `config.toml` entry key by key, so one entry ends up with both `command` and `url`, and codex refuses the whole session start: every chat and subagent on that runtime failed.
- Leaving the clashing mount out is the smallest change that lets those sessions start.
- Kiro Crew's own servers stay mounted so no file entry takes their place or the trust Kiro Crew gives their names; the user's own file is read and a project's is not, so a cloned repository cannot change what a session mounts.
- Not chosen: a private codex home without the clashing names (it moves codex's sign-in, sessions and state), and renaming Kiro Crew's mount (it changes the tool names the model sees and runs both servers side by side).
- Not part of it: a helper session's disable placeholder, built when its runtime starts, still clashes with a `config.toml` server that switches transport later, until that runtime restarts.

## Evidence

- Maintainer decision: https://github.com/kirodotdev/KiroCrew/issues/49162#issuecomment-7564652258
- Issue: https://github.com/kirodotdev/KiroCrew/issues/49162
