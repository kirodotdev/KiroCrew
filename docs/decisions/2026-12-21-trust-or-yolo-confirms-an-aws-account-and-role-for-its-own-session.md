# Trust or YOLO confirms an AWS account and role for its own session, with no card

Summary: A session whose Trust or YOLO answers its calls shows no card for the first use of an AWS account and role; that confirm covers the session alone and each hand-out it serves is logged with the mode, while a person's yes still covers every chat until Kiro Crew restarts; supersedes two AWS entries in part.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-21
Supersedes: 2026-11-27-kiro-crew-hands-a-chat-aws-credentials-only-after-a-person-confirms-the-account-and-role.md (in part: Trust and YOLO now confirm)
Supersedes: 2026-11-29-one-yes-for-an-aws-account-and-role-covers-every-chat-until-kiro-crew-restarts.md (in part: the first use under Trust or YOLO)

## Decision

The first use of an AWS account and role through the AWS access tool shows no card in a session whose Trust or YOLO answers its calls; the mode's confirm covers that account and role for that session only, a person's yes still covers every chat until Kiro Crew restarts, and each hand-out a mode confirmed is logged with the mode that confirmed it.

## Why

- The owner's rule lists the AWS access tool's first use among the calls neither Trust nor YOLO asks about, in every kind of session.
- A mode is one session's setting, so what it confirms does not reach a chat whose owner left it asking.
- The other limits of the two earlier entries stand: a credential with no end time is not handed out, and a host with a governance policy is not served.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56881#issuecomment-7938790210 -- the owner's ruling, restated on the pull request that adds this entry.
