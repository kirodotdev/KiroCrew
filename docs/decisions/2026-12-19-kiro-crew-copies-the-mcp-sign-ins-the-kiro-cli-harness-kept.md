# Kiro Crew copies the MCP sign-ins the Kiro CLI harness kept, once per install that used Kiro CLI

Summary: Once per install that used Kiro CLI, Kiro Crew copies the MCP OAuth sign-ins the Kiro CLI harness kept (kiro-cli v2's `~/.aws/sso/cache` token and registration pair) into its own vault for configured remote servers it has no sign-in for; read only, never overwrites, logs no value; kiro-cli 3.x's terminal `~/.kiro/secrets.json` is not copied.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-19

## Decision

Once per install that used Kiro CLI before the upgrade, Kiro Crew copies the MCP OAuth sign-ins the Kiro CLI harness kept (kiro-cli's v2 engine: `~/.aws/sso/cache/<sha256>.token.json` with its `.registration.json`) into its own MCP sign-in vault for the remote MCP servers it is configured with and holds no sign-in for; it only reads those files, never changes or deletes them, never overwrites a sign-in it holds and logs no value, and the sign-ins kiro-cli 3.x keeps for its own terminal chat (`~/.kiro/secrets.json`) are not copied.

## Why

- The maintainer chose on 2026-12-19 to bring the sign-ins over rather than ask for each one again, and then to take them from `~/.aws/sso/cache`: "v2 的 sso/cache".
- The Kiro CLI harness started `kiro-cli acp --agent-engine v2`, and that engine keeps each MCP sign-in in that token and registration pair and reuses it after a restart. Since PR #55007 a saved Kiro CLI choice runs on Kiro Crew's own engine, which reads only Kiro Crew's vault, so every such server asked for a new sign-in.
- kiro-cli 3.x's `acp` engine keeps no sign-in across a restart when its host offers no secret storage, so `~/.kiro/secrets.json` holds only sign-ins made in a terminal `kiro-cli chat`, which Kiro Crew never used.
- This replaces, for these installs, the line in `docs/request-for-change/rfc-kiro-crew-drops-kiro-cli.md` that nothing reads kiro-cli's store.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56031#issuecomment-7881255964 --
  the maintainer restates this decision (item 4).
- https://github.com/kirodotdev/KiroCrew/issues/56028 -- the issue, item 3.
