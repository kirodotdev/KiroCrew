# A turn a background job's end starts takes the chat's Trust and YOLO

Summary: A turn a background job's end starts takes the chat's Trust and YOLO as any other turn does (owner chats, conductor workers, Bot threads and Bot workers, the browser's script actions included); only a wake in a chat someone else wrote in under the Shared Crew preview takes neither, and asks that are no Trust or YOLO grant stay (supersedes the 2026-12-20 worker-wake entry, and the 2026-12-17 Bot job-turn and 2026-12-22 wake-mark entries in part).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-21
Supersedes: 2026-12-20-a-workers-job-wake-keeps-trust-when-only-its-creator-wrote.md; 2026-12-17-a-bots-job-turn-asks-nobody.md (in part: Trust and YOLO); 2026-12-22-the-owners-own-trust-clears-a-chats-job-wake-mark.md (in part: the mark is read only while the Shared Crew preview is on, and a Bot's wake follows its chat's mode; the presses and picks that clear it stand)

## Decision

A turn KAS starts when a background job ends takes the chat's Trust (a Crew Mode card trust included) and a YOLO that reaches the chat, as any other turn of that chat does, in an owner's chat, a conductor's worker, a Bot's thread and a Bot's worker alike, and so do the browser's `js`, `cdp` and `http_get` on it; a wake takes neither only while a job may be left from a turn a Dashboard card, an app or an untrusted channel sender opened, whose own calls take no Trust or YOLO, or in a chat that someone other than the owner and its verified creator wrote in while the Shared Crew preview is on; what each of the two asks is `2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md`, a card no grant answered in a Bot's wake is still declined unasked, and Trust reads and Approve for me are unchanged.

## Why

- "Trust and YOLO must not pop these approvals": a worker in YOLO asked on every call in each turn its own background job's end started, after a restart marked its conductor, and "Trust this crew member" did not stop it.
- The owner ruled that the fix includes Bot sessions and Bot workers, and that the browser's script actions run with no card under the chat's Trust or YOLO.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56881#issuecomment-7935821023 -- the owner's ruling, restated on the pull request that adds this entry.
- `docs/decisions/2026-12-20-a-workers-job-wake-keeps-trust-when-only-its-creator-wrote.md` and `docs/decisions/2026-12-17-a-bots-job-turn-asks-nobody.md` -- the wake rules this replaces.
