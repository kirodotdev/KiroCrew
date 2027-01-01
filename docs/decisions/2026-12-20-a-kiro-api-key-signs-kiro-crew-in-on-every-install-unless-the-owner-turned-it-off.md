# A `KIRO_API_KEY` signs Kiro Crew's engine in on every install, unless the owner turned it off

Summary: On every install, a `KIRO_API_KEY` the gateway starts with signs Kiro Crew's engine in while `agent.kas_api_key_sign_in` is not set; a `false` that `config.json` still holds from an earlier release (stamped v0.17 or older) is removed once as a superseded default, a value set after that or in `config.local.json` wins, and a stored sign-in still comes first unless `agent.kas_api_key_first` is on (supersedes the 2026-12-19 install-that-used-Kiro-CLI entry).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-20
Supersedes: 2026-12-19-a-kiro-api-key-signs-in-an-install-that-used-kiro-cli.md

## Decision

`agent.kas_api_key_sign_in` is on unless the owner sets it, on every install: a `KIRO_API_KEY` the gateway starts with signs Kiro Crew's own engine in while the setting is not set; a `false` that `config.json` still holds from an earlier release is removed once as a superseded default (the `auto_adopt` path of `config/superseded_defaults.py`), only while its `meta.lastTouchedVersion` names v0.17 or older; a value set after that wins, as does a value in `config.local.json`; **Stop using key** and **Remove key** write `false` into `config.json`, which keeps the key off; a stored Kiro Crew sign-in still comes first unless `agent.kas_api_key_first` is on.

## Why

- The maintainer chose on 2026-12-20, after #56074 merged: "agent.kas_api_key_sign_in应该默认打开" (`agent.kas_api_key_sign_in` should be on by default). Asked what a `false` already on disk means, the maintainer chose that it reads as not set. The maintainer then chose the existing superseded-default adoption for it. It removes the stored key once, as for `agent.kas_persist_mcp_sign_in: false`.
- Every release from v0.14.0 to v0.17.0-rc.3 writes `"kas_api_key_sign_in": false` into `config.json` on a whole-document save, the first start included, so most installs hold a `false` that nobody chose (#56267). The 2026-12-19 entry let a set value win, so the key stayed off on most of the installs it was meant for.
- Settings' **Use a Kiro API key**, **Stop using key** and **Remove key** are in no release yet (not in v0.17.0-rc.3 or `release/0.17.0`). So a `false` in a `config.json` that a release last saved is almost always one that Kiro Crew wrote. A 0.18.0 nightly or insider build has those buttons and wrote their `false` with no record, so a file such a build last saved, or one with no version stamp, keeps its `false`. The adoption records each removal, so a `false` the owner writes afterwards stays. An owner who wrote `false` by hand on an earlier release gets the key sign-in back while a key is in the environment. That owner writes it again to turn it off.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56376#issuecomment-7900029050 --
  the maintainer restates this decision.
- https://github.com/kirodotdev/KiroCrew/issues/56267 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/56074 -- the pull request whose review found the written `false`.
