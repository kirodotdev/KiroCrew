# An LTS build never asks the user to install kiro-cli or to sign in with it

Summary: In an LTS build every sign-in text names only Kiro Crew's own sign-in and nothing asks the user to install kiro-cli; for KAS on Kiro Crew's own engine first-run setup shows the real reason KAS cannot start instead of the Get Kiro CLI card (supersedes, in part and only in LTS, the 2026-11-14 Get Kiro CLI card entry).
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-17
Supersedes: 2026-11-14-the-kiro-cli-setup-card-does-not-name-a-default-agent.md, in part: only in an LTS build, for KAS on Kiro Crew's own engine

## Decision

In an LTS build every user-facing sign-in text names only Kiro Crew's own sign-in and nothing asks the user to install kiro-cli: the no-sign-in message names only `kirocrew kas login`, `kirocrew setup` prints no kiro-cli line, the non-owner setup screen asks the owner to finish setup, and for KAS on Kiro Crew's own engine first-run setup shows no Get Kiro CLI card but the real reason KAS cannot start (the engine download or its error with Retry, the sandbox, the agent specs); the `oss` edition is unchanged, an existing kiro-cli sign-in is still accepted silently, and a host that cannot run the engine (`lts_boot.KAS_FIX_ENGINE_UNAVAILABLE`) still names kiro-cli.

## Why

- Kiro Crew's own sign-in and engine bundle need no kiro-cli in an LTS build (RFC crew-lts-edition D4 and D6), yet the setup card told users "Kiro CLI isn't installed on this host yet" for any reason KAS could not start, such as a Linux host with no user-namespace sandbox, where installing kiro-cli fixes nothing.
- The 2026-11-14 entry kept the card because the screen offered Kiro CLI as a way to finish setup; an LTS build allows only KAS, so that way does not exist there.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/54930#issuecomment-7823893437 -- the maintainer's statement of this decision.
- https://github.com/kirodotdev/KiroCrew/pull/54930 -- the D4 amendment.
- `docs/request-for-change/rfc-crew-lts-edition.md` -- D4, amended 2026-12-17.
