# Kiro Crew runs only its own KAS engine and drops kiro-cli

Summary: Every Kiro session runs Kiro Crew's own KAS engine and sign-in, never the kiro-cli relay; nothing installs or spawns kiro-cli, the Kiro CLI harness is removed, and a stored `"kiro"` backend resolves to KAS with a one-time notice. Supersedes the 2026-10-28 and 2026-10-30 kiro-cli entries.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-17
Supersedes: 2026-10-28-a-kiro-cli-choice-runs-on-kas.md; 2026-10-30-choosing-kas-runs-kiro-crews-own-engine-when-kiro-cli-cannot.md

## Decision

Every Kiro session runs Kiro Crew's own KAS engine with Kiro Crew's own sign-in and never the kiro-cli relay; no code path spawns kiro-cli, no image, chart or cloud recipe installs it, the Kiro CLI harness is removed, and a stored `agent.acp_backend: "kiro"` (or a Bot or workflow step naming `"kiro"`) resolves to KAS with a one-time notice instead of being refused; how a governance policy that names `"kiro"` maps is left to the RFC `docs/request-for-change/rfc-kiro-crew-drops-kiro-cli.md`.

## Why

- Two engines meant two sign-ins: `acp/kas_route.py` keeps a host signed in only to kiro-cli on the relay, so the same user could be signed in to one engine and not the other.
- kiro-cli releases changed what Kiro Crew drove without Kiro Crew choosing it; the 2026-10-28 entry exists because kiro-cli switched its default engine and removed v2. The KAS engine is pinned by Kiro Crew (`acp/kas_pin.py`).
- kiro-cli is the largest single desktop payload when bundled (`docs/build/desktop-app.md`) and is still installed in every image and cloud recipe.
- This replaces the 2026-10-28 entry (a Kiro CLI choice keeps kiro-cli and the v2 launch where v3 is not confirmed) and the 2026-10-30 entry (KAS keeps the kiro-cli relay where it can run, and a stored Kiro CLI pick is not moved).
- Accepted cost: Alpine and other musl Linux, Windows on ARM and Linux below glibc 2.26 lose the Kiro harness, and a user who only signed in to kiro-cli signs in to Kiro Crew once.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/21843#issuecomment-7801519760 -- the maintainer decision, stated on the tracking issue.
- https://github.com/kirodotdev/KiroCrew/issues/21843 -- the tracking issue.
- `docs/request-for-change/rfc-kiro-crew-drops-kiro-cli.md` -- the design and rollout order.
