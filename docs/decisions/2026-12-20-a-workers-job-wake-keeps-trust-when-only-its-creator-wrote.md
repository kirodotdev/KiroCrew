# A worker's job wake keeps its Trust when only its verified creator wrote in it

Summary: With the `kas_background_jobs` preview on, a turn a background job starts takes the chat's Trust where, besides the owner, only the chat's gateway-verified creator wrote by a live send, seed, broadcast or steer; any other writer, a queued or restored entry, a tainted creator, a Bot's chat and the Shared Crew preview still make it ask, a restart keeps that state with a kept mode through the signed kept-grant record only, and deny-rule override cards on it are unchanged (narrows the background-jobs RFC's wake rule).
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-20

## Decision

With the `kas_background_jobs` Feature Preview on, a turn KAS starts when a background job ends takes the chat's Trust (and a live gateway-wide YOLO) in a chat where, besides the owner, only that chat's gateway-verified creator wrote, by a live `session_send`, `session_create` seed, broadcast or steer; a send from any other chat, a queued or restored entry, a workflow script, a cron, an app, a channel or a teammate still makes the wake ask, as does a creator that is itself not clean, a Bot's chat and the Shared Crew preview; a restart the user did not choose keeps that clean state for a chat whose own mode it keeps, through the signed kept-grant record and never through the session file, and a stop the user chose ends it with the mode; the deny-rule rule of `2026-12-13-a-deny-rule-refusal-follows-the-mode-of-the-chat-it-came-from.md` is unchanged, so a deny-rule override card on such a wake still shows, and a chat's own per-chat YOLO, which follows that rule, does not reach the wake either.

## Why

- `docs/request-for-change/rfc-crew-background-jobs.md` (#54370) made a wake ignore Trust and YOLO whenever "someone else wrote" in the chat. `2026-12-17-kas-background-jobs-reach-worker-and-conductor-chats.md` then gave jobs to workers, and every conductor-dispatched worker counts as "someone else wrote" from its first turn, because its turns are the conductor's sends. So a worker on Trust asked on every wake, and the card expired unanswered.
- The worker already runs its creator's text under Trust on the turns that text opens. Letting the later wake take the same Trust adds no new kind of input. A send from anyone else, or from a creator someone else wrote in, still counts as someone else.
- Every chat restored after a restart read as "someone else wrote", so even the owner's own Trust chat asked on every wake after any restart. The clean state is kept beside the kept Trust, in the signed record, because the session file is one the agent can edit.
- The owner ruled to fix both because background jobs matter.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56243#issuecomment-7895204754 -- the owner's ruling, stated on the pull request that adds this entry.
- `docs/request-for-change/rfc-crew-background-jobs.md` -- the wake rule this narrows.
- `docs/decisions/2026-12-17-kas-background-jobs-reach-worker-and-conductor-chats.md` -- the decision that brought jobs to workers.
