# One yes for an AWS account and role covers every chat until Kiro Crew restarts

Summary: A person's yes for an AWS account and role covers every chat, worker chat, sub-agent and workflow step until Kiro Crew restarts, in memory only; the first use of an account and role still asks a person, and another account or role asks again. Supersedes the "in that chat" part of the 2026-11-27 AWS hand-out entry.
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-11-29
Supersedes: 2026-11-27-kiro-crew-hands-a-chat-aws-credentials-only-after-a-person-confirms-the-account-and-role.md (in part: a person's yes for an account and role is kept for every chat until Kiro Crew restarts, in place of "for that chat" and "another chat never does")

## Decision

Once a person has said yes on the AWS confirm card for an account and a role or
user, every chat, worker chat, sub-agent and workflow step of this Kiro Crew can
use that same account and role with no further card, until Kiro Crew restarts.
The yes is kept in the gateway's memory only. Nothing about it is written to
disk, and a restart forgets it.

The first use of an account and role since Kiro Crew started is unchanged: only
a person answers its card. Trust, YOLO, an `auto` job, a hook grant, a trusted
pattern and channel trust do not, and a surface with nobody to ask refuses it.
The yes covers the account and role the person was shown, not the profile name:
a profile that resolves to another account or role shows a card again. A no, a
timeout and a request that does not resolve remember nothing. The card says,
before the person answers, that a yes covers every chat until Kiro Crew
restarts.

After the yes, a call of the access tool for that account and role is an
ordinary tool call, answered as the asking chat's approval mode answers any
other. A list of confirmed identities, a way to take one back, and "always"
(kept on disk) are still not built. Everything else in the 2026-11-27 entry
applies unchanged.

## Why

- The maintainer asked: "why we always ask permission to use AWS credentials even
  under yolo? Should it be just asked for one time to get user's permission then
  it is fine as normal". Offered three choices, he picked "Remember my AWS yes
  across all chats": memory only, a restart forgets. He did not pick "for good".
- In personal use one owner runs every chat. The card guards the first use of an
  account and role. A second card for the same one, in a new chat or a worker
  chat, asked the same person the same question.
- The cost was named and taken: text a chat read that the owner did not write can
  use an account and role a person confirmed in another chat. It still cannot get
  another one confirmed.
- With the yes in memory only, a restart is the undo, so no list and no remove are
  needed for it.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/44445#issuecomment-7253029397 -- the
  maintainer's decision, restated on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/pull/44445 -- the pull request that adds this
  entry and makes the change.
- https://github.com/kirodotdev/KiroCrew/issues/44401 -- the issue that states the
  ask, with the maintainer's words.
