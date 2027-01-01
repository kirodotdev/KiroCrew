# A planned restart keeps a session's yeses

Summary: A planned restart (a restart card's press, the overnight update) keeps a session's in-memory yeses (Trust's once-a-session answers, a mode's AWS confirm for its session) in the gateway's signed record, while a person's AWS account and role yes still ends at every restart as its card says; a crash, `kill -9`, reboot or a user's stop still drops them (supersedes two entries in part).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-28
Supersedes: 2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md (in part: "after a gateway restart the card shows once more" no longer holds for a planned restart)
Supersedes: 2026-12-21-trust-or-yolo-confirms-an-aws-account-and-role-for-its-own-session.md (in part: a planned restart keeps the mode's confirm for its session)

## Decision

A planned restart (the press of a restart card, and the overnight update) keeps the yeses a session holds in memory: Trust's once-a-session answers and a mode's AWS confirm for that session. A person's AWS account and role yes is not kept: its card tells the person it lasts until Kiro Crew restarts, so it still ends at every restart. They are carried across the restart in the gateway's signed record, which the sandbox masks, and used again after it. A crash, a `kill -9`, a host reboot and a stop the user chose still drop them, so the card shows once more after those. This holds from the pull request that builds it (tracked in #61005); until then the current behaviour stands.

## Why

- The owner's words: "重启不能 reset 用户的 permission model 如果是 trust/yolo 回来也得是" (a restart must not reset the user's permission mode; if it was Trust or YOLO, it must come back as that).
- Every permission state already survives a restart (the 2026-12-15 entry).
- A person's AWS yes stays as the 2026-11-29 entry records it, because the person answered a card that promised it ends at a restart; keeping it would hand credentials past that promise. A restart the person pressed that then asked the same questions again would undo the yes they gave minutes before.

## Evidence

- The owner's ruling, restated on the pull request that adds this entry: https://github.com/kirodotdev/KiroCrew/pull/61009#issuecomment-8137384658
- The design: `docs/request-for-change/rfc-agent-self-change.md` (The restart card).
