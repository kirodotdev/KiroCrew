# On the claude backend an agent's excludedTools entry @builtin/<Name> turns off that one Claude Code built-in

Summary: On the claude backend an agent's `excludedTools` entry `@builtin/<Name>` that names a Claude Code built-in as Claude Code spells it (a plain name starting with a capital letter, `@builtin/Workflow`) becomes a bare `permissions.deny` rule `<Name>` in the session's settings, so that one built-in is off and the others stay; Bot sessions and other harnesses are unchanged.
Decided by: @bolichen97 (maintainer)
Date: 2026-12-15

## Decision

On `agent.acp_backend: claude`, an `excludedTools` entry `@builtin/<Name>` that names a Claude Code built-in as Claude Code spells it (a plain name starting with a capital letter, `@builtin/Workflow`) rather than a kiro-cli tool becomes a bare `permissions.deny` rule `<Name>` in the session's settings, so that one Claude Code built-in is off and the others stay; the entry sits in the agent's own spec (the default agent's also reaches Kiro Crew's worker), and a Bot's sessions and other harnesses are unchanged.

## Why

- The report: one Claude Code built-in (`Workflow`) could only be turned off for every claude session on the host, outside the agent spec, and the `tools` allowlist also drops the built-ins the agents use.
- `excludedTools` is the spec's restriction field and `@builtin/` its built-in form, so no new field or setting is added; a new top-level key would make kiro-cli fall back to the default agent.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/53208 -- the report.
- https://github.com/kirodotdev/KiroCrew/issues/53208#issuecomment-7738287182 -- the maintainer's statement of this decision.
