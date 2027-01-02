# A `KIRO_API_KEY` signs Kiro Crew's engine in on an install that used Kiro CLI, unless the owner turned it off

Summary: On an install that used Kiro CLI, a `KIRO_API_KEY` the gateway starts with signs Kiro Crew's engine in while `agent.kas_api_key_sign_in` is unset; a set value wins, a stored sign-in still comes first unless `agent.kas_api_key_first` is on, other installs keep the opt-in, and nothing is written to `config.json`.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-19

## Decision

On an install that used Kiro CLI before the upgrade (a saved `"kiro"` harness or Bot pin, remembered once in the data home), a `KIRO_API_KEY` the gateway starts with signs Kiro Crew's own engine in as it signed kiro-cli in while `agent.kas_api_key_sign_in` is not set in `config.json`; a set value wins (`false`, which **Stop using key** writes, keeps the key off), a stored Kiro Crew sign-in still comes first unless `agent.kas_api_key_first` is on, any other install keeps the opt-in, and Kiro Crew writes nothing to `config.json` for this.

## Why

- The maintainer chose on 2026-12-19 that a former Kiro CLI user's key keeps working: "老 kiro 用户自动启用" (turn it on automatically for former Kiro CLI users).
- kiro-cli used the key with no opt-in. Since PR #55007 runs a saved Kiro CLI choice on Kiro Crew's own engine, those users saw "Not signed in" until they found `agent.kas_api_key_sign_in`.
- Reading an unset value, instead of writing `true`, keeps the owner's file as they left it, the same rule as `2026-12-19-a-macos-sandbox-off-stays-off-on-kas.md`.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56031#issuecomment-7881255964 --
  the maintainer restates this decision (item 3).
- https://github.com/kirodotdev/KiroCrew/issues/56028 -- the issue, item 4.
