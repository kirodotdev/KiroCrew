# The security policy can turn MCP registry mode on, and a machine cannot turn it off

Summary: A top-level `mcp_registry_mode: true` in the security policy puts every machine that reads it in MCP registry mode whatever its own `agent.mcp_registry_mode` says; `kirocrew config get` says the policy sets it, the machine's own value is kept, and a policy without the field changes nothing.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-03

## Decision

A top-level `mcp_registry_mode: true` in the security policy is a ceiling: every
machine that reads the policy runs in MCP registry mode whatever its own
`agent.mcp_registry_mode` says, `kirocrew config get` says the policy sets it, and a
policy without the field changes nothing.

## Why

- The issue asks for a value the machine cannot turn off while the policy says so; a
  fleet default the machine could override would not give that.
- The security policy is the ceiling a host is governed by, and it has no
  overridable defaults.
- The machine's own value is kept, so taking the field out of the policy gives it
  back.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46787#issuecomment-7392975730 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/46787 -- the issue.
