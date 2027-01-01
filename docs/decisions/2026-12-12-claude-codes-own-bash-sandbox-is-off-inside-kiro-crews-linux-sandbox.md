# Claude Code's own Bash sandbox is off inside Kiro Crew's Linux sandbox

Summary: On Linux, inside Kiro Crew's own sandbox, a Claude Code session runs with Claude Code's own Bash sandbox off (`sandbox.enabled: false` at the flag tier), so commands run inside Kiro Crew's sandbox; a settings file that sets `sandbox.allowUnsandboxedCommands: false`, or cannot be examined, keeps Claude Code's sandbox as it is.
Decided by: Bolin (maintainer, @bolichen97)
Date: 2026-12-12

## Decision

On Linux, when Kiro Crew's own sandbox wraps a Claude Code session, the session's flag-tier settings turn Claude Code's own Bash sandbox off (`sandbox.enabled: false`), so its commands run inside Kiro Crew's sandbox with its masks and seals kept. Not when a Claude Code settings file the session reads sets `sandbox.allowUnsandboxedCommands: false`, or when that file cannot be examined: the sandbox then stays as the settings say. Nothing changes where Kiro Crew's sandbox does not wrap the session, on macOS or on Windows, and a managed settings file still outranks the switch.

## Why

- Claude Code's sandbox runs each command under bubblewrap, which needs the mount calls Kiro Crew's sandbox always refuses, so with it on every Bash call fails before its command starts.
- Codex takes the same route inside Kiro Crew's sandbox; Kiro Crew's own layer is never dropped, so nothing reaches past what it confines.
- A setting that forbids unsandboxed commands is someone's explicit choice, so it is kept even though Bash then fails.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/51733#issuecomment-7661209657 -- the maintainer's decision, posted from the maintainer's account by their agent on their order.
- https://github.com/kirodotdev/KiroCrew/issues/51733 -- the issue.
- https://github.com/kirodotdev/KiroCrew/issues/29115 -- the same failure for Codex.
