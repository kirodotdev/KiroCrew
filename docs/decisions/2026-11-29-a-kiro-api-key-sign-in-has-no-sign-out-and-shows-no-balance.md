# A `KIRO_API_KEY` sign-in on the built-in engine has no Sign out and shows no balance

Summary: While the built-in engine signs in with `KIRO_API_KEY`, Sign out does not apply to the key (Settings and `kirocrew kas logout` say to turn `agent.kas_api_key_sign_in` off and restart), and the credit counter, the Kiro account window and `/usage` show no balance instead of asking for a sign-in.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision
While Kiro Agent is the main harness and its built-in engine signs in with `KIRO_API_KEY` (`agent.kas_api_key_sign_in`), Sign out does not apply to the key: nothing offers to sign it out, and Settings and `kirocrew kas logout` say to set `agent.kas_api_key_sign_in` to false and restart to stop using it; and the credit counter, the Kiro account window and the chat's `/usage` say Kiro Crew is running on a `KIRO_API_KEY` and show no balance, instead of asking for a sign-in.

## Why
- The key is not a stored sign-in, so a Sign out has nothing to remove, and turning the key off for running sessions from Sign out would need a new way to stop running engine processes. The issue itself offered refusing with a clear message as one answer.
- The built-in engine has no reader for a key's balance, and "sign in to see your credits" was untrue while Settings said the key is the sign-in.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/36506#issuecomment-7258610053 -- the maintainer decision.
- https://github.com/kirodotdev/KiroCrew/issues/36506 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/44154 -- the pull request that left both items.
