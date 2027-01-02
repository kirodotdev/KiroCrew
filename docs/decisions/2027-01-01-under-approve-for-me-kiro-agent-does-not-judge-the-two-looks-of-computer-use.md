# Under Approve for me, Kiro Agent does not judge the two looks of Computer Use

Summary: In a chat on Approve for me and in a sub-agent that follows it, Kiro Agent's own safety check no longer judges the two Computer Use tools that only look, `computer_get_state` and `computer_list_apps`: Kiro Crew's own checks decide them as in every other mode, and each look comes about one second sooner; every other call is judged as before, and one that it finds unsafe still shows its card each time (supersedes two entries in part).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2027-01-01
Supersedes: 2026-12-30-under-approve-for-me-a-call-the-engine-finds-unsafe-asks-the-person.md (in part: only for the two looks, which the safety check does not judge any more, so its verdict shows no card for them)
Supersedes: 2026-12-30-sub-agents-follow-their-chats-approve-for-me.md (in part: only that "Kiro Agent judges each of its calls" does not hold for the two looks)

## Decision

In a chat on Approve for me, and in a sub-agent that follows it, Kiro Agent's own safety check does not judge the two looks of Computer Use, `computer_get_state` and `computer_list_apps`. Kiro Crew's own checks decide each look, as they do in every other mode: its deny rules, the lists of apps, an organization's policy and the operator's `hooks.confirm_tools` apply as before, and each look is in the audit log.

Only these two tools are taken out. For every other call both entries above hold as they are, a terminal command, a file edit, every other Computer Use tool and the tools of every other server included:

- Kiro Agent judges each of these calls, of the chat and of a sub-agent that follows it.
- A call it finds unsafe shows an approval card each time and is not refused outright, and no rule of Kiro Crew's approves it in the person's place.
- In such a sub-agent, a call that deletes, uploads, sends or stops something, a command that Kiro Crew cannot read and a call that Kiro Agent is not sure of show their card too.
- Such a sub-agent starts without a card on every harness. On a harness other than Kiro Agent nothing judges a call yet, so a call that asks there shows its card.

This holds from the pull request that builds it; until then the current behaviour stands.

## Why

- The owner's answer, 2027-01-01: "都同意" (I agree to all of them), to a list with this point: "两个只读的查看动作不再逐次做安全判断，每次省约 1 秒。" (The two looks that only read are no longer judged for safety each time, which saves about 1 second each.)
- Told with it: the two are `computer_get_state` and `computer_list_apps`, this changes two recorded decisions of 2026-12-30, and Kiro Agent had flagged 2 of 259 such looks. Such a look shows no card for that any more.
- The list of what stays is there so that nobody reads this entry as taking the rest of the two away. The owner was asked about the two looks and about nothing else in them.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63180#issuecomment-8297318838 -- point 3, the owner's answer and what was told with it. An agent posted this record from the owner's account and says so in it; the owner did not write the comment.
