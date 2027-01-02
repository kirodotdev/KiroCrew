# Trust asks once a session, and YOLO asks only for the class held for a person, in every kind of session

Summary: In every kind of session, Trust shows one card per kind, remembered for the session, for a dangerous cloud command, a command a turned-on deny rule refuses and a held Bot limit; YOLO shows none for these; the class held for a person (a disk or home wipe, a protected push, a reverse shell) asks on every call under both; supersedes the earlier entries it lists, most in part.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-21
Supersedes: 2026-11-14-a-bots-upgrade-move-carries-its-limits-or-holds-them-for-a-person.md (in part: a held limit asks once a session under Trust and not at all under YOLO)
Supersedes: 2026-12-07-browser-steps-need-no-card-under-yolo-or-trust-all-tools.md (in part: its rule reaches every session below, not only a person's dashboard chat)
Supersedes: 2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md (in part: which turns and calls a mode answers, and its confirm-only ask, which a mode now answers for a sub-agent too)
Supersedes: 2026-12-12-irreversible-cloud-commands-ask-once-under-normal-and-trust-not-yolo.md (in part: under Trust one yes lasts for the session)
Supersedes: 2026-12-12-yolo-also-answers-the-held-override-rules.md
Supersedes: 2026-12-13-a-deny-rule-refusal-follows-the-mode-of-the-chat-it-came-from.md (in part: every turn of the owner's crew follows its chat's mode, a `session_send` and a cron delivery included)
Supersedes: 2026-12-13-a-refused-cron-run-tells-the-owner-who-can-allow-the-rule-for-that-job.md (in part: under a live gateway YOLO the run is not refused)
Supersedes: 2026-12-15-every-permission-state-survives-a-restart-and-an-old-yolo-becomes-trust-on-all-chats.md (in part: what its one-time notice says Trust and YOLO ask)
Supersedes: 2026-12-17-a-bots-job-turn-asks-nobody.md (in part: YOLO also passes a deny rule there)

## Decision

In every kind of session (the owner's dashboard chat, a conductor, its workers and their `session_send` turns, a Bot's thread, a Bot's worker, a background job's wake, loop and nudge turns, sub-agents, a workflow's steps, cron runs, a job an app made included) neither Trust nor YOLO shows a card for an ordinary tool, a browser operation or an AWS access tool's first use; Trust shows one card, whose yes lasts for that session, for a dangerous cloud command (the yes covers that CLI and service, such as all of `aws ec2`), for a command a deny rule the owner turned on refuses (the yes covers that rule's family) and for a held Bot limit, and YOLO shows none for these; the class held for a person (`deny_scope.HELD_FOR_A_PERSON_*`: a disk or home wipe, a push the protected-branch rules refuse, a reverse shell) shows a card on every call under both and is never remembered; a surface with nobody to answer does not refuse a call this says needs no card, and still refuses a denied command under Trust and tells the owner. A sub-agent and a workflow's step follow the session that started them. A yes for the session is kept in memory only, on purpose: after a gateway restart the card shows once more.

Unchanged: the hard refusals (the keystone ceiling files, the OS sandbox, the self-protection floors), governance-pinned rules, a Shared Crew teammate's turn (what it takes in a session is the [2026-12-22 entry](2026-12-22-shared-crew-teammates-get-the-owners-permission-settings.md)'s to say), the person-only steps (a password, a 2FA code, a payment), a browser upload from a folder the strict sandbox hides, a turn a Dashboard card's reply, an app or an untrusted channel sender opened, and an irreversible cloud command on a surface with nobody to ask, which runs and writes a security log entry.

## Why

- The owner's words, 2026-12-21: "我们的原则是YOLO除非是rm -rf *那种否则不弹任何东西 这个范围包括所有chat, cron, background, subagents, workflow, worker, conductor等等" (our principle: YOLO shows nothing unless it is an `rm -rf *` kind of command, and that covers every chat, cron, background turn, sub-agent, workflow, worker and conductor).
- "Trust弹的卡应该要运行在那个session内不再弹相同的卡 而且细粒度要大" (a card Trust shows should not show again in that session, and what a yes covers should be wide). Asked what a denied command does under Trust, the owner chose "弹一次，本会话记住" (one card, remembered for the session); asked how wide a cloud yes is, "整个 aws ec2" (all of `aws ec2`).
- An audit of every session kind found the same call carded in one kind and not in another, because each kind had its own exceptions.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56881#issuecomment-7940974561 -- two clarifications the owner gave the same day: "App 创建的定时任务 Trust 时也放行" (a scheduled job an app made passes under Trust too) and "子代理跟随启动它的会话 在 Trust 和 YOLO 下也不弹卡" (a sub-agent follows the session that started it, with no card under Trust or YOLO).
- https://github.com/kirodotdev/KiroCrew/pull/56881#issuecomment-7938790210 -- the owner's ruling, restated on the pull request that adds this entry.
- `docs/decisions/2026-12-21-a-job-wake-takes-the-chats-trust-and-yolo.md` -- the same rule for a background job's wake, which this keeps.
