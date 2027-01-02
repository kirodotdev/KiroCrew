---
title: Cron script job offer -- offer once to make a repeating agent job a script job
summary: "Nothing on main. Acceptance requested from a maintainer; the status flips to `accepted` when one records it in that document. Its implementation is open as [#53082](https://github.com/kirodotdev/KiroCrew/pull/53082). Verified at `b23dc28128`: no code offers a script job, and the `cron-cost-optimize` skill scans only when asked."
status: draft
author: jingchaodev
created: 2026-12-14
last-audited: 2026-12-14
audited-at: b23dc28128
doc-pr: null
implementation-prs: [53082]
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Cron script job offer

- Status: draft. Nothing on main. Acceptance requested from a maintainer.
- Implementation: [#53082](https://github.com/kirodotdev/KiroCrew/pull/53082), which
  waits on this decision. Its First Principles review asks for a recorded decision,
  because the offer is on for everyone and has no setting (section 4).
- Code read at `b23dc28128`.

## Summary

When a scheduled agent job keeps giving the same answer, Kiro Crew posts one bell
note that offers to turn it into a script job. The note has two buttons. **Convert**
opens the chat that owns the job with a prompt for that chat's agent to draft the
script job. **Not for this job** closes the note. The offer never changes the job,
comes at most once per job, and has no setting. The decision this RFC asks for is
that last part: the offer is on by default.

## 1. Problem

An agent job starts a model turn on every run. A polling job, ex. "check my inbox",
often answers "No new mail" run after run. Each of those runs costs credits, while a
script job could make the same check with no model turn and wake the chat only when
something changed.

Today nothing tells the person. The `cron-cost-optimize` skill
(`src/kiro_crew/builtin_skills/cron-cost-optimize/SKILL.md`) finds a cheaper mode,
but only when the person asks it for an audit. The Schedule page and the result notes
show each run, not the pattern across runs.

## 2. Goals and non-goals

Goals:

- Tell the person once, at the moment the job's own history shows the repeat.
- Use the rule the skill already applies, with no model call.
- Leave every change to the person, in the chat that owns the job.

Non-goals:

- Changing, pausing or replacing a job without the person's approval.
- A gate script in front of an agent turn (#51334), a "Tune this cron" chat (#33992),
  or interval backoff for loops (#42013).
- An offer for a script, command, reminder-only, one-shot, paused or app-owned job,
  or for a job that no dashboard chat owns.

## 3. Design

As built in #53082:

| Part | Behaviour |
|---|---|
| Rule | `cron_service/repeat_runs.py`: among the job's last 40 history rows, at least 5 succeeded, and either all of them gave the same answer (digits, case and spaces folded) or at least 80% found nothing to do. The skill's scan reads the same rule. |
| When | Right after a successful agent run writes its history row. |
| Which jobs | An agent job that runs again, is enabled and not auto-paused, is not app-owned, and is owned by a `dashboard:` chat. |
| Once | `cron-history/<job id>.script-offer`, created with `O_EXCL` before the note. A restart, an edit or more repeating runs do not offer again. Removing the job removes the record. |
| Note | One `cron` note on `system.cron`. It says how many runs repeated and what a script job saves. |
| Convert | Puts a prompt in the owning chat's composer and sends nothing: use `$cron-cost-optimize`, draft and preview the script job, and show the plan before any job changes. |
| Not for this job | Deletes the note. The record keeps the offer from coming back. |

## 4. The default this changes

The offer is on for every installation, and there is no setting for it. This is the
product-shape decision that the First Principles review asks a maintainer to record.

Why on by default:

- The person who gains from the offer is the one who does not know that a script job
  could make the check. An opt-in setting reaches only people who already know, and
  those people can already ask the skill.
- The cost has a fixed bound: one note per job, ever. The offer changes no job and
  starts no turn.
- The person keeps control through what exists today: the `system.cron` channel's
  priority and mute in Settings -> Notifications, Do Not Disturb, and **Not for this
  job**.

## 5. Alternatives

- **An opt-in setting, off by default.** Not chosen as the default, for the reason in
  section 4. It is a small follow-up if a maintainer prefers it, and the record format
  stays the same.
- **A line in the job's result note.** Not chosen: result notes stack per job and get
  acknowledged, so the offer would be buried or acknowledged away with them.
- **A model that judges whether the job reasons.** Not chosen: the rule costs nothing
  and gives the same answer every time. The agent in the chat reasons about the job
  once the person presses Convert.
- **A message in the owning chat.** Not chosen: it would start a turn and spend the
  credits that the offer is about.

## 6. Plan

One implementation PR, #53082. It lands once a maintainer accepts this RFC, or records
an owner decision on it.

## 7. Backward compatibility

Additive. Nothing but the offer reads the record files, so a revert leaves them inert.
`cron_list` with `json=true` returns the same counts. No job, route, tool or setting
changes.

## 8. Security

The offer runs in the gateway, reads only the job's own history, and writes one record
file in `cron-history`, which agent sandboxes already cannot see. Convert puts text in
the person's own composer and sends nothing, so nothing runs with the person's
authority until they send it. The prompt quotes the job's name as a literal string.

## 9. Open questions

1. Should a setting exist anyway, on by default, for an installation that wants no
   suggestions? Today the way to stop them is the `system.cron` mute, which also
   silences the job result notes.
2. Should the floor differ for a job that runs less often than daily? Today every job
   follows the skill's rule: 5 successful runs.
