# A `KIRO_API_KEY` sign-in on the built-in engine shows the balance of the key's account

Summary: While the built-in engine signs in with `KIRO_API_KEY`, the credit counter, the Kiro account window and `/usage` show the balance of the key's account, read with the key; they say Kiro Crew is running on a key and show no balance only when Kiro gives no reading for it (supersedes, in part, 2026-11-29-a-kiro-api-key-sign-in-has-no-sign-out-and-shows-no-balance.md: its Sign out half stands).
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-11-29
Supersedes: 2026-11-29-a-kiro-api-key-sign-in-has-no-sign-out-and-shows-no-balance.md (in part: "say Kiro Crew is running on a `KIRO_API_KEY` and show no balance", which now holds only when Kiro gives no reading for the key; the Sign out half stands as written)

## Decision
While Kiro Agent is the main harness and its built-in engine signs in with `KIRO_API_KEY` (`agent.kas_api_key_sign_in`), the credit counter, the Kiro account window and the chat's `/usage` show the balance of the key's account, read with the key; when Kiro gives no reading for the key they say Kiro Crew is running on a `KIRO_API_KEY` and show no balance, as the replaced entry has them say, and never ask for a sign-in.

## Why
- The replaced entry showed no balance because the built-in engine had no reader for a key's balance. The pull request that adds this entry adds that reader, so the reason no longer holds.
- A Shared Crew that ran on a key showed no credits while its chats were billed to the key's account, and the issue asks for that account's number.
- The Sign out half of the replaced entry is not changed.

## Evidence
- https://github.com/kirodotdev/KiroCrew/pull/44772#issuecomment-7269301488 -- the maintainer's decision, restated on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/pull/44772 -- the pull request that adds this entry and the reader.
- https://github.com/kirodotdev/KiroCrew/issues/44711 -- the issue, filed by the maintainer, that asks for the key account's number.
- https://github.com/kirodotdev/KiroCrew/issues/36506#issuecomment-7258610053 -- the maintainer decision the replaced entry records, which leaves a reader for the key's balance to an issue of its own.
- https://github.com/kirodotdev/KiroCrew/pull/44633 -- the pull request that added the replaced entry.
