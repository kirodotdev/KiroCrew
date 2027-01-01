# A Bot's Heartbeat and goal check-ins sit in one Proactive section on its Schedules tab

Summary: On a Bot's Profile card, one **Proactive** section on the Schedules tab holds the Heartbeat, the three goal check-ins (with their switches and pickers) and the patrol row; the Goals tab has no Check-ins card or page; same storage and route, a check-in still needs a goal (supersedes the Goals-tab check-ins of the 2026-10-22 entry and the "On its own" header of the 2026-10-23 entry).
Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2026-12-02
Supersedes: 2026-10-22-heartbeat-is-a-schedules-tab-row-not-a-goals-check-in.md
Supersedes: 2026-10-23-crewmate-watch-is-a-schedules-row-not-a-profile-readout.md

## Decision

On a Bot's Profile card, the Schedules tab carries one section titled **Proactive**, above the user's own schedules, holding the Heartbeat row, the three goal check-ins (Daily Goal Reminder, Weekly report, Monthly review) with their switches and pickers, and the patrol row; the Goals tab has no Check-ins card and no Check-ins page. The switches keep their storage and route (`PUT /api/members/{slug}/goals/schedules`), a check-in still needs a goal, and the patrol row keeps everything else the 2026-10-23 entry says: only its header changes from "On its own" to "Proactive".

## Why

- The maintainer: "我在考虑把check in 和heart beat 合并进schedule 里面 变成proactive 的一部分" (merge check-ins and Heartbeat into Schedules, as part of "proactive").
- The Heartbeat and the check-ins are both the Bot acting on its own. The Schedules tab answers "when does this Bot act without me", and keeping half of those wakes on another tab, behind one more page, made the user look in two places.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46206 -- the issue the maintainer filed carrying the decision, with his words.
