# A turn a background job's end starts takes the chat's Trust and YOLO

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-21
Supersedes: 2026-12-20-a-workers-job-wake-keeps-trust-when-only-its-creator-wrote.md; 2026-12-17-a-bots-job-turn-asks-nobody.md (in part: Trust and YOLO)

## Decision

A turn KAS starts when a background job ends takes the chat's Trust (a Crew Mode card trust included) and a YOLO that reaches the chat, as any other turn of that chat does, in an owner's chat, a conductor's worker, a Bot's thread and a Bot's worker alike, and so do the browser's `js`, `cdp` and `http_get` on it; a wake takes neither only in a chat where a Dashboard card's, an app's or an untrusted channel sender's turn ran, whose own calls take no Trust or YOLO, or that someone other than the owner and its verified creator wrote in while the Shared Crew preview is on; asks that are no Trust or YOLO grant stay as they are (a `person_ask` call, keystone and ceiling refusals, deny rules and their override cards, the browser's password, 2FA, payment and hidden-folder upload asks), a card no grant answered in a Bot's wake is still declined unasked, and Trust reads and Approve for me are unchanged.

## Why

- "Trust and YOLO must not pop these approvals": a worker in YOLO asked on every call in each turn its own background job's end started, after a restart marked its conductor, and "Trust this crew member" did not stop it.
- The owner ruled that the fix includes Bot sessions and Bot workers, and that the browser's script actions run with no card under the chat's Trust or YOLO.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56881#issuecomment-7935821023 -- the owner's ruling, restated on the pull request that adds this entry.
- `docs/decisions/2026-12-20-a-workers-job-wake-keeps-trust-when-only-its-creator-wrote.md` and `docs/decisions/2026-12-17-a-bots-job-turn-asks-nobody.md` -- the wake rules this replaces.
