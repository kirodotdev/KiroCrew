# A chat with no kept mode, and the workers it inherits, keep a clean job-wake mark across a restart

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-22
Supersedes: 2026-12-20-a-workers-job-wake-keeps-trust-when-only-its-creator-wrote.md (in part: the restart clause)

## Decision

A restart the user did not choose keeps a chat's clean job-wake state whether or not it keeps the chat's mode: a chat with no kept mode of its own, such as one the gateway-wide YOLO grant covers, and a worker whose posture its creator handed it come back clean when nobody but the owner and the chat's gateway-verified creator wrote in them before the exit, and such an entry gives no mode back; the clean state still travels only through the signed kept-grant record and never through the session file, a chat someone else wrote in still comes back marked, a stop the user chose still ends it, and everything else `2026-12-20-a-workers-job-wake-keeps-trust-when-only-its-creator-wrote.md` decided, as `2026-12-22-the-owners-own-trust-clears-a-chats-job-wake-mark.md` narrows it, still holds.

## Why

- The 2026-12-20 entry kept the clean state across a restart only "for a chat whose own mode it keeps". A chat on the gateway-wide YOLO grant holds no mode of its own, and a worker's inherited posture is never kept, so both came back marked after every restart, and their job-wake turns asked for approval under a live gateway YOLO. On one gateway, 55 of 59 hand approvals after a restart onto 0.17 were in such turns (#56214).
- The maintainer accepted the wider rule on the pull request that adds this entry: "Accepted: widen the 2026-12-20 clause so a chat with no kept mode (and the workers it inherits) may keep a clean job-wake mark across a gateway restart, as this PR does."
- This entry records only that restart rule. Whether a restored conductor vouches for the workers it mints after the boot, and how a creator's queued send counts, are separate rules, not decided here.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56876#issuecomment-7940579668 -- the maintainer's decision, stated on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/pull/56876#issuecomment-7945131506 -- the maintainer's review of the change and its restart run on that pull request.
- https://github.com/kirodotdev/KiroCrew/issues/56214 -- the reported approval cards on job-wake turns.
- `docs/decisions/2026-12-20-a-workers-job-wake-keeps-trust-when-only-its-creator-wrote.md` -- the entry this supersedes in part.
