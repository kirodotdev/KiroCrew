# Pull request monitors run a user-owned gh, glab or az by default

Summary: The pull request and workflow-run monitors run a `gh`, `glab` or `az` the gateway user owns by default; `monitoring.require_system_cli` or `KIROCREW_PROVIDER_BIN_STRICT=1` keeps them strict (root-owned, no symbolic links); remote git login lending stays strict.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-03 (`gh` and `glab`); 2026-12-05 (`az` follows them)

## Decision

The pull request and workflow-run monitors run a `gh`, `glab` or `az` the gateway user owns by default, as Issue Radar and the GitHub monitor do, while `monitoring.require_system_cli` or `KIROCREW_PROVIDER_BIN_STRICT=1` keeps them on the strict rule (root-owned, no symbolic links, unwritable by this account) and the remote session's git login lending (`remote_session/git_gateway.py`) stays strict.

## Why

- The risk, in plain words: anything that can write the user's home, the agent included, can replace that binary, and the next monitor probe then runs it with the owner's token and provider login. The maintainer accepted it.
- It is the same class as a rewritten `~/.bashrc` or launcher, which `docs/architecture/security-deep-dive.md` already lists as accepted.
- The GitHub monitor already resolved `gh` this way on main, so the two monitors disagreed for one install shape.
- On a machine with no sudo, a `glab` installed into the home could never pass the strict rule, so the GitLab monitor could not run at all (#47002).
- `az` follows `gh` and `glab` under the same key, so one switch decides every monitor CLI; Issue Radar already runs a user-owned `az`.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/47002 -- the issue recording the problem.
- https://github.com/kirodotdev/KiroCrew/pull/47011#issuecomment-7402616922 -- the maintainer's comment stating the decision on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/pull/47011#issuecomment-7430147673 -- the maintainer's comment adding `az` under the same key.
