---
title: Bot recommendations - up to 3 high-confidence recommendations per Bot, three times a day, kept in one list the owner reviews
status: draft
author: zejiangg
created: 2026-12-30
last-audited: 2026-12-30
audited-at: 75e4cf58821
doc-pr: null
implementation-prs: []
tracking-issues: [62748]
supersedes: []
superseded-by: []
---

# RFC: Bot recommendations

**Status:** draft. Answers [#62748](https://github.com/kirodotdev/KiroCrew/issues/62748). The owner
set five rules on 2026-12-30 (section 3). Acceptance is requested from a maintainer: a maintainer's
approval of this pull request is the sign-off, and its merge records it. Nothing is built; this
document changes no code. Code claims were read at `75e4cf58821`.

## In short

Three times a day, Crew looks at one Bot's own work and records at most 3 recommendations for its
owner: a next step worth doing, each with the evidence behind it. Only recommendations that pass a
fixed confidence check are kept. When none pass, nothing is shown. When nothing changed since the
last run, the run does not call a model and costs nothing.

Every recommendation is saved in one list on the Bot's page. The owner can **Accept**, **Later**
or **Dismiss** (with a reason) at any time. Accept sends the recommendation's prompt to the Bot as a
normal message from the owner, so the work runs like any other Bot work.

The whole feature sits behind the `bot_recommendations` Feature Preview, off by default.

## 1. Marks and words

- **Recommendation**: one stored record: a title, why, evidence pointers, a prompt, a kind. It is
  the only name this feature uses, in prose, UI strings, tool names, stored keys and metric names.
  The UI speaks about what Crew found ("2 new recommendations for Rex"), not as if the Bot had
  thoughts or wishes of its own.
- **Run**: one scheduled pass for one Bot that may produce recommendations.
- **Slot**: one of the three run times of a day.
- **Evidence pointer**: an id of a record the Bot already owns and the gateway holds locally (a
  session, a ledger item, a lesson, a goal or key result reading). Never copied text.
- **Open**: a recommendation the owner has not answered and that has not expired.
- **Owner**: the Crew's owner and, on a Shared Crew, each admitted teammate. Under
  `docs/decisions/2026-12-26-a-teammate-has-the-owners-rights-except-security-settings-and-destroying-work-for-good.md`
  a teammate has the owner's rights, and this feature is neither a security setting nor a
  destructive action, so it adds no row to `teammate_rules.py`. On a single-user install the owner
  is one person.

## 2. Today

Crew already has the parts; nothing joins them into a stored, reviewable list per Bot.

| Part | Anchor | What it gives | Why it is not this |
|---|---|---|---|
| Welcome-page suggestions | `src/kiro_crew/suggestions.py` (`_REFRESH_INTERVAL_SECS` 30 min, `_redact_suggestions`) | 4-6 prompt cards from recent chats | Install-wide, not per Bot, no evidence, kept in memory only, no dismiss record |
| `suggest_followup` | `src/kiro_crew/validation_parts/core_turn_schemas.py` (`MAX_FOLLOWUP_ITEMS = 3`) | Up to 3 follow-up cards under the composer | Only inside a live turn, never stored |
| Pending skills | `src/kiro_crew/skills_review.py` (`list_pending_skills`) | A stored queue the owner approves | Proposes how to do a thing, not what to do |
| Bot check-ins | `src/kiro_crew/member_goals.py` (`CADENCES`, `HEARTBEAT_INTERVALS`); `src/kiro_crew/dashboard/goal_reminder.py` (`cron_expr_for`, `fire`) | One owned cron per check-in per Bot (`managed_by` `goal-<cadence>:<slug>`) | The heartbeat acts on its own; it hands the owner no list to pick from |
| Read-only tool list | `src/kiro_crew/heartbeat_core_reads.py` (`HEARTBEAT_SAFE_CORE_MCP_TOOLS`) | A vetted read-only tool set | Not tied to a Bot; `local_knowledge_search` and the artifact reads can return install-wide records |
| Turn budget | `src/kiro_crew/apps/agent_turn_limits.py` (`max_turns`, `max_credits`) | Stops a pooled turn at a step or credit cap | Not used by Bot schedules |
| Feature Previews | `src/kiro_crew/config/sections_dashboard.py` (`FEATURE_PREVIEW_FLAGS`); `src/kiro_crew/edition_locks.py` (`preview_on`) | Named, default-off switches with a dashboard copy in `website/src/utils/previewFlags.ts` | Has no `bot_recommendations` name |
| Owner gate | `src/kiro_crew/dashboard/crew_api_owner.py` (`owner_route`); `src/kiro_crew/shared_crew/teammate_rules.py` | Admits the machine owner and, on a Shared Crew, a teammate on routes that neither the owner-only table nor the remote-route limits keep for the owner; the new routes here are in neither | n/a |

No per-Bot daily credit cap exists today for any scheduled Bot work.

## 3. The owner's rules

Set by the owner on 2026-12-30. The design below keeps each one; a review that would weaken one is
a question for the owner, not a change.

1. **Name.** It is a recommendation, never a human-like word. One name everywhere.
2. **Preview.** Behind a Feature Preview, off by default.
3. **Three runs a day** per Bot, not one.
4. **At most 3 per run, high confidence only.** When none qualify, nothing is shown.
5. **A dedicated place** stores them so the owner can review them later.

## 4. Design

### 4.1 Switches

| Switch | Where | Default | Effect |
|---|---|---|---|
| `dashboard.feature_previews.bot_recommendations` | Settings > Developer > Feature Previews | off | Off: no run is scheduled, the tool is not mounted, the routes answer 404, the section is hidden. Turning it off keeps stored records. |
| Per-Bot **Recommendations** switch | The Bot's page, Recommendations section | off | On: the Bot's three slots are scheduled. Only the owner can turn it on; the Bot cannot. |

A new name `bot_recommendations` joins `FEATURE_PREVIEW_FLAGS` and `previewFlags.ts`
(`mc-preview-bot-recommendations`), gated server-side through `edition_locks.preview_on`. It is not
in `FEATURE_PREVIEW_DEFAULT_ON`. An LTS build reads it as off like every preview.

### 4.2 Three runs a day

- One managed cron job per Bot, keyed `managed_by` `bot-recommendations:<slug>`. It is **not** a
  check-in cadence: `member_goals.CADENCES` and `goal_reminder.MANAGED_PREFIXES` stay as they are,
  because `goal_reminder` reconciles every name in `CADENCES` on each schedule save and would
  remove a job whose check-in switch is absent. A new module owns this key alone and reconciles it
  from three inputs only: the `bot_recommendations` preview, the per-Bot switch and the slot
  times. The job exists only while both switches are on; turning the preview off removes every job
  and keeps each Bot's saved switch, so turning it back on restores them. Deleting a Bot removes the job: the build adds that
  key next to `crew_removal._remove_goal_check_ins`.
- Three slots in the owner's time zone. Default **09:00, 13:00, 17:00**. The owner may move them;
  they must be at least 2 hours apart. A slot outside the Bot's active hours moves to the next
  active minute or is skipped that day.
- A slot that finds the Bot in a running turn waits up to 30 minutes, then is skipped. A run never
  interrupts a turn.

### 4.3 Skip when nothing changed (no cost)

Before any model call, a plain script builds a fingerprint of the run's inputs: the newest id and
time of each signal in 4.4, plus the open recommendation ids. If it equals the fingerprint of the
last finished run, the run ends with result `skipped_no_change` and spends **0 credits**. No model
is called, nothing is shown.

A run is also skipped, at 0 credits, when:

- the Bot already has 9 open recommendations (`skipped_full`);
- today's credit cap is spent (`skipped_capped`, see 4.8);
- the account is on a usage hold (`usage_limit_pause`), as cron jobs already are.

### 4.4 What a run reads

Only records that already belong to this Bot. Nothing new is fetched from outside.

| Signal | Source |
|---|---|
| Goals and key results, with recent readings | `member_goals.py` store |
| Failed or stale work-ledger items of this Bot | `work_ledger.py` |
| Lessons added in the last 7 days to this Bot's store | `learn.py` |
| This Bot's session titles and activity of the last 7 days | the Bot's member space |
| Open, later and recently answered recommendations, with dismiss reasons (30 days) | `recommendations.json` (4.6) |

The gateway reads these records itself, filtered to this Bot, and passes them into the run's
prompt. The run is a fresh, small-context session (no pinned thread, no full memory) with **one
tool only**, `recommendation_propose`. It has no search, file, artifact or shell tool, so it cannot
read anything the gateway did not hand it. (`HEARTBEAT_SAFE_CORE_MCP_TOOLS` is not reused: it holds
`local_knowledge_search`, which can return install-wide documents.) It runs with a turn budget like
`agent_turn_limits`: at most 8 steps, with the credits left today as its stopping threshold (4.8).

### 4.5 High confidence, and how it is checked

The model cannot make a recommendation pass by saying it is sure. A candidate is kept only when the
**gateway** finds every rule below true at save time:

| # | Rule | Checked by |
|---|---|---|
| C1 | At least 2 evidence pointers, and every pointer resolves to a record this Bot owns | gateway lookup per pointer |
| C2 | At least one pointer is from the last 7 days | record timestamps |
| C3 | It is anchored to something the owner set or corrected: a goal or key result, a lesson, or a failed item of the Bot's own work | pointer kinds |
| C4 | Each pointer still holds now (the ledger item is still failed or stale, the key result still behind, the lesson still present) | a local re-read at save time; nothing is fetched from outside, and a pointer that cannot be read drops the candidate |
| C5 | It is not a duplicate (4.7) and its kind is not muted | the store |
| C6 | It has a concrete prompt (1-2,000 characters) and a "done looks like" line | schema |
| C7 | The model marked it `confidence: high` | schema; needed, never enough alone |

A candidate that fails any rule is dropped and counted (`dropped_reason`), never shown. Of the
candidates that pass, the gateway keeps the top 3 by a plain score: anchored to a goal (+2), one
point per extra pointer (max +2), newest pointer in 48 hours (+1), effort `small` (+1), minus 1 for
each dismissal of the same kind in 30 days.

**When none qualify**, the run ends with result `none_qualified`: no record, no bell, no card. Its
credits are recorded on the run (4.8). The next run with an unchanged fingerprint is then skipped
at no cost.

### 4.6 The dedicated place: storage and review

**Storage.** `members/<slug>/recommendations.json`, written only by the gateway (through
`open_member_folder`), by `recommendation_propose` and by the owner's actions. The Bot cannot edit
or delete a record. Each record holds: `id`, `created_at`, `run_id`, `kind` (`task`, `automate`,
`tidy`), `title`, `why`, `evidence[]`, `prompt`, `done_when`, `effort`, `goal_ref`, `score`,
`dedupe_key`, `status`, `status_at`, `dismiss_reason`, `linked_session`. Each run also appends one
line to `recommendation_runs.jsonl`: `run_id`, slot, result, credits, counts kept and dropped.

**Review.** The Bot's page gets a **Recommendations** section with two views:

- **Open**: the open cards. Each shows title, why, evidence links, effort, and three buttons.
- **All**: every stored record, newest first, with a filter by status. This is where the owner
  reviews past ones and their outcomes.

A bell, grouped per Bot (`send_notification` group key), at most once per run that kept at least
one: "Rex: 2 new recommendations". No Slack or other channel in the first version.

**States.**

| From | Owner action or event | To |
|---|---|---|
| `open` | Accept | `accepted` |
| `open` | Later | `later` (back to `open` after 7 days) |
| `open` | Dismiss + reason | `dismissed` |
| `open` | 14 days unanswered | `expired` |
| `accepted` | the linked turn ends | `ran` |
| `ran` | owner marks **Helped** or **Did not help** (optional) | `helped` or `not_helped` |

`ran` only means the turn finished; it says nothing about whether the work was useful. The card then
asks once, "Did this help?", and the answer is the only input to the useful rate (section 5).
Only owner actions move a record out of `open`. Dismiss reasons are a fixed set: `not useful`,
`already done`, `wrong`, `not this kind`, plus an optional note of at most 200 characters.

**Retention.** Open records expire after 14 days. Answered and expired records are kept 90 days,
then removed. At most 500 records per Bot; past that the oldest answered ones go first. The runs
file keeps 90 days. Turning the preview or the Bot's switch off keeps the files; deleting the Bot
deletes them with its member space.

### 4.7 Dedupe

- `dedupe_key` = the kind, plus the title lowercased with numbers and stop words removed, plus the
  sorted ids of the evidence targets.
- A match with an `open` or `later` record adds the new evidence to that record and does not count
  as new.
- A match with a `dismissed` record of the last 90 days, or an `accepted`, `ran`, `helped` or `not_helped` one of the last
  30 days, is dropped.
- Three `not this kind` dismissals in 30 days mute that kind for 30 days. The gateway enforces it,
  not the model.

### 4.8 Credit cap

- A cap per Bot per day on recommendation runs. Proposed default **5 credits**. The owner can change
  it on the Bot's page, within 1-50.
- The cap is checked before each run and after each prompt. A run starts only while today's spend
  is below the cap. Its turn budget is the credits left today, enforced the way `agent_turn_limits`
  stops a pooled turn.
- **The cap is a threshold, not a hard ceiling.** Kiro and KAS report a prompt's credits only when
  the prompt closes, so the last prompt of a run can pass the cap by its own cost. That overage is
  recorded on the run and shown, the run records `capped`, and every later slot that day is
  skipped at 0 credits. The size of that overage is not bounded in advance; the trial measures it
  (section 5).
- Spend counts the credits the backend bills for the run's turn, as read today from each prompt.
- Skipped runs record 0. The section shows today's spend and the cap.

### 4.9 Privacy

- A run reads only this Bot's records (4.4). It never reads another Bot's memory, sessions, goals or
  ledger, nor the owner's other chats.
- Records are stored per Bot and never shared across Bots.
- Who sees them: the owner as defined in section 1, which on a Shared Crew includes its admitted
  teammates. Every new route goes through `owner_route`, which admits exactly those people. Other
  Bots, channel users (Slack and other channels) and App credentials cannot read them: no
  recommendation is posted to any channel in the first version, the run tool is mounted only on the
  run session, and no App permission or Crew API route returns them.
- Each Accept, Later and Dismiss records who pressed it.
- Evidence is pointers, not copied text. Title and why go through the same redaction as
  `_redact_suggestions`.
- Text inside the Bot's own records (a session title, a lesson) is data. A recommendation's prompt
  is shown to the owner before it can run, so text placed in a record cannot run unseen.

### 4.10 Accept becomes normal Bot work

1. Accept posts the record's `prompt` into the Bot's pinned chat as a normal, visible message from
   the person who pressed Accept (the owner or a teammate), with a small source mark ("from recommendation `r…`").
2. The record becomes `accepted` and stores the session it went to.
3. The Bot works as usual under its Profile and the chat's existing approval settings. Accept adds
   no new approval step and removes none: an outward step (push, merge, send) that those settings
   would ask about is still asked about, and one they already allow (for example a push to a
   feature branch with Trust on) runs without another prompt. The card says so beside Accept.
4. When that turn ends, the record becomes `ran`, and the card asks once whether it helped.

Accept starts nothing else: no cron, hook or ledger item is created by Accept itself.

### 4.11 What stays as it is

The heartbeat, check-ins, `suggest_followup`, welcome-page suggestions and pending skills keep their
behavior. No existing tool, route or stored key changes.

## 5. How to judge it works

Logged per record and per run, read from the two files in 4.6.

| Measure | Target after 2 weeks |
|---|---|
| Accept rate (accepted / answered) | at least 30% |
| Useful rate (owner marked **Helped**) | at least 20% of all kept |
| `ran` with no Helped answer | report, no target |
| `not useful` dismissals | at most 30% of answered |
| Expired unanswered | at most 50% of kept |
| `already done` dismissals (dedupe check) | at most 10% of answered |
| Runs skipped at no cost | report, no target |
| Runs `none_qualified` | report, no target |
| Credits per accepted recommendation | report, no target |
| Largest cap overage of one run | report, no target |
| Bots whose owner turned the switch off | report |

**Trial.** The preview on for 2-3 of the maintainer's own Bots for 2 weeks. Then the maintainer
decides from the numbers: widen, change the rules, or remove.

## 6. Rollout and compatibility

- New preview name, new tool, new routes, new files. Nothing old is renamed or removed.
- An older dashboard does not know the preview name and shows nothing.
- Removal is safe: turning the preview off stops every run and hides every surface.

## 7. Tests

- The preview off: no cron, no tool, routes 404, section hidden.
- Turning the preview off with a Bot's switch on removes that Bot's job and keeps the switch; turning
  it on again restores the job.
- Three slots scheduled per Bot, at least 2 hours apart, inside active hours.
- Saving the Bot's check-in schedules leaves the recommendations job alone; deleting the Bot removes it.
- An unchanged fingerprint: no model call, 0 credits, `skipped_no_change`.
- Each rule C1-C6 failing alone drops the candidate; C7 alone never keeps one.
- At most 3 kept per run, at most 9 open.
- None qualify: no record, no bell.
- Dedupe and kind muting as 4.7.
- Cap reached: the turn stops, later runs that day skip at 0.
- Another Bot's ids as evidence fail C1.
- The run session has exactly one tool, `recommendation_propose`.
- The cap overage of a run's last prompt is recorded, and later slots that day skip at 0.
- Every new route admits the machine owner and a Shared Crew teammate, and refuses an App
  credential and any request the owner gate refuses.
- Accept posts one visible owner message and links the record.
- One name: a test pins the preview name, tool name, stored keys and UI strings of this feature to
  the `recommendation` family.

## 8. Build plan

One pull request, after acceptance: the preview name, the store module and its two files, the
`recommendation_propose` tool, the cron cadence, the confidence check, the cap, the routes, the
Recommendations section and its locale strings, and the tests above.

## 9. Open questions for the owner

1. **Default credit cap**: 5 credits per Bot per day, or another number?
2. **Slot times**: fixed 09:00, 13:00, 17:00, or spread over the Bot's active hours?
3. **Per-Bot switch**: should turning the preview on also need a per-Bot switch (proposed), or
   turn it on for every Bot?
4. **A second check**: add a cheap model pass that re-judges each kept candidate, at extra cost, or
   keep the gateway rules only (proposed)?
5. **Open cap**: 9 open per Bot (three runs' worth), or another number?
6. **Bigger work**: should Accept later offer "make it a work-ledger item" for large work, or stay a
   message only?
7. **Slack**: later, show titles in the owner's DM with the Bot, or keep it dashboard-only?
8. **Who sees them on a Shared Crew**: this RFC follows the 2026-12-26 decision, so teammates see
   and answer a Bot's recommendations like the owner. Should a later version keep them to the
   machine owner alone? That would need a new decision, since the table admits only security and
   destructive rows.

## 10. Not checked

- Whether the sandbox already hides `members/<slug>/` from a Bot's own shell; the build must make
  the two new files unreadable and unwritable to the Bot.
- The real credit cost of one small-context run; the 5-credit default is an estimate.
- How the Bot's page lays out a new section (`src/kiro_crew/dashboard/handlers/member_dashboard.py`).
