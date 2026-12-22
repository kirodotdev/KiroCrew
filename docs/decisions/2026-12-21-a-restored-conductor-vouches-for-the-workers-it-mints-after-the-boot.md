# A restored conductor vouches for the workers it mints after the boot, and a creator's queued send vouches like its live one

Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-21
Supersedes: 2026-12-20-a-workers-job-wake-keeps-trust-when-only-its-creator-wrote.md

## Decision

Everything `2026-12-20-a-workers-job-wake-keeps-trust-when-only-its-creator-wrote.md` decided still holds, as `2026-12-22-the-owners-own-trust-clears-a-chats-job-wake-mark.md` amends it, with two narrow additions. First, a creator a restart brought back still reads as written in by someone else for its own job wakes, but its live send into a worker leaves that worker's wake clean when three things all hold: the worker was minted in this process (`_lineage_minted`, never read from a file), no writer has marked the creator since this boot (`deny_override.foreign_since_boot`, kept per chat in memory only, so a close and resume does not clear it; only the owner's own Trust or YOLO pick on the chat clears it, with the mark), and the creator runs on a mode the owner set (its own owner-set Trust, or the gateway-wide YOLO grant reaching it). Writes from before the restore never count as clean. No creator, clean or restored, vouches while a writer marked its key since the boot, so a chat that later holds a marked creator's key cannot vouch for what that creator sent. This covers the creator's send only: a "Trust this worker" press on its Crew card, which clears a mark the worker already has, still needs a clean creator. Second, a creator's send that queues keeps its gateway-resolved caller beside the queue entry in memory only, and the drain that starts that entry vouches with it as the run arm does. An entry read back from disk, or a merged drain whose entries do not all come from that one caller, still marks the chat. A send from any other chat into the creator still marks it, and so still marks every worker it sends to afterwards. The deny-rule override cards, the self-guard rules and `person_ask` are unchanged, and a worker's own per-chat YOLO is left for a request for change.

## Why

- Under the earlier entry, a conductor that was open before the last restart never vouched, because every restored chat reads as marked. Every worker it dispatched after the restart still asked on each job wake. This was the owner's own case: a conductor opened on 2026-12-06 under gateway-wide YOLO, with the gateway restarted on 2026-12-19. A gateway YOLO is not a kept chat mode, so no restart, graceful ones included, ever cleared that conductor. The restart that installs the earlier entry's code also marks every existing conductor, because the process that exits first writes no clean state.
- The narrow rule keeps the earlier entry's reason. The worker runs its creator's text under the creator's posture, and the only text it lets through is text written in this process, by a creator nobody else has written in since the boot, under a mode the owner set. The wider rule, which ignores the creator's mark altogether, was rejected: it would let text a peer had written into the conductor reach the worker's wake.
- A queued send is the same send as a live one, delayed by a busy worker. Keeping its caller in memory only means that an entry restored from disk, which anyone who can edit the session file could have changed, never vouches.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56243#issuecomment-7897714359 -- the gap analysis on the pull request that adds the earlier entry (G1, G1b, G1c, G3).
- https://github.com/kirodotdev/KiroCrew/pull/56358#issuecomment-7898412595 -- the owner's ruling, relayed by the owner's conductor session, stated on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/pull/56358#issuecomment-7904735956 -- the owner's own restatement of that ruling on this pull request, posted from @iamwhatever's account.
- `docs/decisions/2026-12-20-a-workers-job-wake-keeps-trust-when-only-its-creator-wrote.md` -- the entry this supersedes.
