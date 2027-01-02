---
title: Bot recommendations - high-confidence next steps a Bot proposes during its Heartbeat, kept in their own tab for the owner to review
summary: "Draft, not built. A Bot with the Heartbeat on may propose up to 3 high-confidence recommendations on a wake, through a new `recommendation_propose` tool on the Bot MCP (`kirocrew-mate`); the gateway checks each one (C1-C7) and keeps it in `members/<slug>/recommendations.json`, shown in a new Recommendations tab of the Bot's profile. No cron of its own, behind the `bot_recommendations` Feature Preview, off by default. Revised 2027-01-01 to the owner's five rules; the old three-runs-a-day rule is superseded."
status: draft
author: zejiangg
created: 2026-12-30
last-audited: 2027-01-01
audited-at: 919d40ed56d
doc-pr: null
implementation-prs: []
tracking-issues: [62748]
supersedes: []
superseded-by: []
---

# RFC: Bot recommendations

- **Status:** draft. Answers [#62748](https://github.com/kirodotdev/KiroCrew/issues/62748).
  Acceptance is requested from a maintainer: a maintainer's approval of this pull request is the
  sign-off, and its merge records it. Nothing is built; this document changes no code. Code claims
  were read at `919d40ed56d`.
- **History:**

  | Date | What happened |
  |---|---|
  | 2026-12-30 | First draft. The owner set five rules (section 3, first list): the name, a default-off Feature Preview, three runs a day, at most 3 high-confidence ones per run, and one place to review them. The draft gave recommendations their own cron (09:00, 13:00, 17:00), their own change fingerprint and a small single-tool session. |
  | 2027-01-01 | The owner set five new rules (section 3, second list): an own tab in the Bot's profile, no trigger of its own (reuse the Heartbeat; only Bots with the Heartbeat on make recommendations), high confidence only, delivery through the Bot MCP, and an algorithm that will change. Old rule 3 ("three runs a day") is **superseded**. This revision removes the own cron, slots and fingerprint, the per-Bot switch and the single-tool session, moves the review list to its own tab, rewrites the privacy section for a tool called inside the Heartbeat turn, and sets a daily cap that fits a 1-hour Heartbeat. |

## In short

When a Bot with the Heartbeat on wakes, Crew may ask it, at most once every 4 hours, whether it has
a next step worth recommending to its owner. The Bot answers through one new tool on its own MCP
server, `recommendation_propose`, in that same Heartbeat turn. The gateway keeps a recommendation
only when its own checks pass (section 4.5); the model saying it is sure is never enough. At most 3
are kept per ask and 6 per day. When none pass, nothing is shown.

Every kept recommendation is saved per Bot and shown in a new **Recommendations** tab of the Bot's
profile. The owner can **Accept**, **Later** or **Dismiss** (with a reason) at any time. Accept
sends the recommendation's prompt to the Bot as a normal message from the owner.

The whole feature sits behind the `bot_recommendations` Feature Preview, off by default. The way
candidates are found and scored is expected to change (section 4.12); the store, the tab and the
tool contract are what stay stable.

## 1. Marks and words

- **Recommendation**: one stored record: a title, why, evidence pointers, a prompt, a kind. It is
  the only name this feature uses, in prose, UI strings, tool names, stored keys and metric names.
  The UI speaks about what Crew found ("2 new recommendations for Rex"), not as if the Bot had
  thoughts or wishes of its own.
- **Ask**: a short window, opened by the Heartbeat's recommendation hook on a wake, in which the
  gateway accepts one `recommendation_propose` call from that Bot's thread (4.2, 4.4).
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
| Heartbeat | `src/kiro_crew/member_goals.py` (`HEARTBEAT_INTERVALS` = 10, 30, 60, 120, 240 minutes); `src/kiro_crew/dashboard/goal_reminder.py` (`fire`, `heartbeat_prompt`); [rfc-crewmate-heartbeat.md](rfc-crewmate-heartbeat.md) | A hidden turn in the Bot's own thread every interval, with the Bot's memory and tools; skipped with no goal, a busy thread or a monitor loop | Acts on its own; hands the owner no list to pick from |
| Bot MCP | `src/kiro_crew/mcp_mate_tool_list.py` (`kirocrew-mate`, `_list_tools`); `src/kiro_crew/mcp_mate.py` (each tool posts to `/api/member/self/...` with the caller's session key) | The Bot's own tools; the gateway resolves which Bot calls. The decision card tools are listed only while their Feature Preview is on (`DECISION_CARDS_PREVIEW`) | Has no recommendation tool |
| Bot profile tabs | `website/src/pages/members/CrewProfilePanel.tsx` (`PROFILE_TABS` = sessions, schedule, goals, profile) | The Bot's profile card | Has no place for recommendations |
| Feature Previews | `src/kiro_crew/config/sections_dashboard.py` (`FEATURE_PREVIEW_FLAGS`); `src/kiro_crew/edition_locks.py` (`preview_on`) | Named, default-off switches with a dashboard copy in `website/src/utils/previewFlags.ts` | Has no `bot_recommendations` name |
| Owner gate | `src/kiro_crew/dashboard/crew_api_owner.py` (`owner_route`); `src/kiro_crew/shared_crew/teammate_rules.py` | Admits the machine owner and, on a Shared Crew, a teammate on routes that neither the owner-only table nor the remote-route limits keep for the owner; the new routes here are in neither | n/a |

## 3. The owner's rules

The design below keeps each rule in force; a review that would weaken one is a question for the
owner, not a change.

Set on 2026-12-30:

1. **Name.** It is a recommendation, never a human-like word. One name everywhere.
2. **Preview.** Behind a Feature Preview, off by default.
3. ~~**Three runs a day** per Bot, not one.~~ **Superseded** on 2027-01-01 by rule 7.
4. **At most 3 per run, high confidence only.** When none qualify, nothing is shown. (A "run" is
   now an ask, 4.4.)
5. **A dedicated place** stores them so the owner can review them later. (Made concrete by rule 6.)

Set on 2027-01-01 (the owner's words, translated):

6. "Recommendations get their own tab in the Bot's profile." (4.6)
7. "No separate trigger: reuse Heartbeat. Only Bots with Heartbeat on make recommendations." (4.1,
   4.2)
8. "Only high-confidence recommendations are shown." (4.5)
9. "Suggestion: recommendations should be part of the Bot MCP, maybe reusing MCP events to deliver
   results." v1 takes the first half, a Bot MCP tool; MCP events are recorded as a later option
   with what they lack (4.13).
10. "The recommendation algorithm will be improved later." (4.12)

## 4. Design

### 4.1 Switches

| Switch | Where | Default | Effect |
|---|---|---|---|
| `dashboard.feature_previews.bot_recommendations` | Settings > Developer > Feature Previews | off | Off: no ask is made, the tool is not listed and the gateway refuses a call, the routes answer 404, the tab is hidden. Turning it off keeps stored records. |
| The Bot's **Heartbeat** | The Bot's Schedules tab (existing) | as the Heartbeat RFC sets it | On: the Bot may be asked for recommendations on its wakes. Off: no asks. There is no separate per-Bot switch. |

A new name `bot_recommendations` joins `FEATURE_PREVIEW_FLAGS` and `previewFlags.ts`
(`mc-preview-bot-recommendations`), gated server-side through `edition_locks.preview_on`. It is not
in `FEATURE_PREVIEW_DEFAULT_ON`. An LTS build reads it as off like every preview.

A Bot whose agent does not mount the Bot MCP (`member_mate_tools.member_has_mate_tools` is false)
cannot call the tool and is never asked.

### 4.2 When an ask happens: the Heartbeat, with no trigger of its own

There is no cron job, slot or schedule for recommendations. An ask rides on a Heartbeat wake that
runs anyway. Which wakes run, and the hook an ask hangs on, come from the Heartbeat wake gate
design (draft v1, 2027-01-01, built in its own pull request); this RFC does not design the gate.
What it relies on from that design:

- The gate runs in `goal_reminder.fire()`, for the Heartbeat cadence only, after the existing
  skips (no goal, paused Bot, busy, queued or closed thread). It compares a fingerprint of the Bot's goals,
  its thread's worker reports, the newest owner message, passed `wake_at` times and owed page work
  with the one from the last started wake. Nothing changed: the fire ends with no model turn.
- Only when the gate passes does `fire()` call the recommendation hook,
  `heartbeat_hooks.after_gate(state, *, slug, member, slot_key, rec, changes)`, before it builds the
  prompt and dispatches the wake. The hook returns nothing, a fault in it is logged and never stops
  the wake, and its output does not go into the Heartbeat prompt text.
- So the hook runs at most once per Heartbeat interval (10-240 minutes, default 60), only on wakes
  where something changed, only inside the Bot's active hours, and never for a Bot whose Heartbeat
  is off. A wake the gate skips makes no ask and costs this feature nothing.

This feature fills the hook. It opens an ask for the Bot's thread only when all of these hold, and
otherwise does nothing:

- the `bot_recommendations` preview is on and the Bot mounts the Bot MCP;
- the last ask for this Bot was at least **4 hours** ago;
- fewer than **6** recommendations were kept for this Bot today (owner's time zone);
- the Bot has fewer than **6** open recommendations.

An ask is a gateway record (ask id, Bot, thread, opened at). It closes at the next Heartbeat fire
for that Bot or after 30 minutes, whichever comes first. Because the hook adds no prompt text, the
wake's message does not say an ask is open: the Bot learns it from the tool (4.4). The gateway
matches a call to an ask by thread and window only, so a turn the owner starts in that thread
inside the window can also make the one call. That is accepted in v1: it is the same Bot, thread
and owner, and the one-call-per-ask and daily caps still hold.

The 4-hour spacing caps asks at **6 a day** for any Heartbeat interval (at a 4-hour interval every
wake that passes the gate may ask). With the default 1-hour Heartbeat, at most 6 of its 24 daily
wakes carry an ask.

### 4.3 What counts as evidence

Only records that already belong to this Bot, of these kinds and ages. The gateway reads them
itself at call time; these are the only records C1 accepts (4.5):

| Signal | Source |
|---|---|
| Goals and key results, with recent readings | `member_goals.py` store |
| Failed or stale work-ledger items of this Bot | `work_ledger.py` |
| Lessons added in the last 7 days to this Bot's store | `learn.py` |
| This Bot's sessions with activity in the last 7 days | the Bot's member space |
| Open, later and recently answered recommendations, with dismiss reasons (30 days) | `recommendations.json` (4.6) |

The Bot finds them with the tools it already has in the Heartbeat turn; this feature adds no read
tool.

### 4.4 The tool: `recommendation_propose` on the Bot MCP

- Listed by `kirocrew-mate` only while the `bot_recommendations` preview is on, the same way the
  decision card tools are listed behind `DECISION_CARDS_PREVIEW`. The gateway refuses a call while
  the preview is off.
- Its description tells the Bot: on a Heartbeat wake, when a next step meets the rules of 4.5, call
  it once; outside an open ask the gateway saves nothing and says so.
- Arguments: 1-5 candidates, each with `kind`, `title`, `why`, `evidence[]`, `prompt`, `done_when`,
  `effort`, `goal_ref` (optional) and `confidence`. No ask id: the gateway finds the ask from the
  caller.
- Like the other Bot MCP tools it posts to the gateway with the caller's session key, to a new
  Bot-self route `/api/member/self/recommendations/propose`, registered beside the existing
  `/api/member/self/*` routes in `src/kiro_crew/dashboard/server_runtime/mcp_routes.py` with its
  row in `src/kiro_crew/dashboard/route_access.py`. It is not an owner route. The gateway accepts
  the call only when the key resolves to the Bot's own thread and that thread has an open ask. One
  call per ask; a second is refused. A call with no open ask, from another thread, or from another
  Bot is answered "no ask is open; nothing was saved", writes nothing and is counted (`no_ask`).
- The answer names each candidate as kept or dropped, with the failed rule. It never claims a
  candidate was shown before the gateway kept it.
- An ask that closes without a call records result `none_proposed`.

### 4.5 High confidence: what it means and where it is enforced

"High confidence" means one thing: the **gateway** found every rule C1-C7 below true (C7 is required but never enough alone) when the tool
was called. The check runs in the gateway's handler for `/api/member/self/recommendations/propose`,
before anything is written to the store, so no candidate reaches the store, the tab or the bell
without passing it. The model cannot make a recommendation pass by saying it is sure.

| # | Rule | Checked by |
|---|---|---|
| C1 | At least 2 evidence pointers, and every pointer resolves to a record this Bot owns, of a kind and age in 4.3 | gateway lookup per pointer |
| C2 | At least one pointer is from the last 7 days | record timestamps |
| C3 | It is anchored to something the owner set or corrected: a goal or key result, a lesson, or a failed item of the Bot's own work | pointer kinds |
| C4 | Each pointer still holds now (the ledger item is still failed or stale, the key result still behind, the lesson still present) | a local re-read at call time; nothing is fetched from outside, and a pointer that cannot be read drops the candidate |
| C5 | It is not a duplicate (4.7) and its kind is not muted | the store |
| C6 | It has a concrete prompt (1-2,000 characters) and a "done looks like" line | schema |
| C7 | The model marked it `confidence: high` | schema; needed, never enough alone |

A candidate that fails any rule is dropped and counted (`dropped_reason`), never shown. Of the
candidates that pass, the gateway keeps the top 3 by a plain score: anchored to a goal (+2), one
point per extra pointer (max +2), newest pointer in 48 hours (+1), effort `small` (+1), minus 1 for
each dismissal of the same kind in 30 days. The daily cap (6 kept) and the open cap (6 open) can
lower that to fewer than 3.

**When none qualify**, the ask ends with result `none_qualified`: no record, no bell, no card.

### 4.6 Storage and the Recommendations tab

**Storage.** `members/<slug>/recommendations.json`, written only by the gateway (through
`open_member_folder`): by the tool's handler after the checks, and by the owner's actions. The build
must make these files unreadable and unwritable to the Bot's own tools (section 10), so the Bot
cannot edit or delete a record. Each record holds: `id`, `created_at`, `ask_id`, `kind` (`task`,
`automate`, `tidy`), `title`, `why`, `evidence[]`, `prompt`, `done_when`, `effort`, `goal_ref`,
`score`, `dedupe_key`, `status`, `status_at`, `dismiss_reason`, `linked_session`. Each ask also
appends one line to `recommendation_asks.jsonl`: `ask_id`, the wake it rode on, result, counts
proposed, kept and dropped, and, when the build can read it, the credits of the turn the call came
in (section 10).

**The tab.** The Bot's profile gets a fifth tab, **Recommendations**, beside Sessions, Schedules,
Goals and Profile (`PROFILE_TABS`), shown only while the preview is on. The Schedules tab and its
proactive section keep their layout. The tab has two views:

- **Open**: the open cards. Each shows title, why, evidence links, effort, and three buttons.
- **All**: every stored record, newest first, with a filter by status. This is where the owner
  reviews past ones and their outcomes.

The tab also shows today's count against the daily cap and when the last ask was. When the Bot's
Heartbeat is off, the tab says recommendations need the Heartbeat and links to the Schedules tab.

A bell, grouped per Bot (`send_notification` group key), at most once per ask that kept at least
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
Only owner actions and the 14-day expiry move a record out of `open`. A `later` record counts as open for the open cap, and its 14 days start again when it returns to `open`. Dismiss reasons are a fixed set: `not useful`,
`already done`, `wrong`, `not this kind`, plus an optional note of at most 200 characters.

**Retention.** Open records expire after 14 days. Answered and expired records are kept 90 days,
then removed. At most 500 records per Bot; past that the oldest answered ones go first. The asks
file keeps 90 days. Turning the preview or the Heartbeat off keeps the files; deleting the Bot
deletes them with its member space.

### 4.7 Dedupe

- `dedupe_key` = the kind, plus the title lowercased with numbers and stop words removed, plus the
  sorted ids of the evidence targets.
- A match with an `open` or `later` record adds the new evidence to that record and does not count
  as new.
- A match with a `dismissed` record of the last 90 days, or an `accepted`, `ran`, `helped` or
  `not_helped` one of the last 30 days, is dropped.
- Three `not this kind` dismissals in 30 days mute that kind for 30 days. The gateway enforces it,
  not the model.

### 4.8 Daily cap and cost

- **Caps, all enforced by the gateway:** at most 1 ask per 4 hours per Bot (so at most 6 asks a
  day), at most 3 kept per ask, at most 6 kept per Bot per day, at most 6 open per Bot. An ask is
  not opened once either daily or open cap is reached.
- **Cost.** This feature starts no turn of its own. It adds the tool's description to every turn
  of a Bot with the preview on, and at most one tool call per ask, in a turn that runs anyway
  (plus any `no_ask` calls, 4.4). Its credits are not metered apart from the turn's: the
  backend reports credits per prompt, and the ask shares the prompt with the Heartbeat. So this RFC
  promises no credit number. What it bounds is the count: at most 6 asks a day, one call each.
  Where the build can read a turn's credits, the ask line records them, so the trial compares turns
  with and without an ask (section 5).
- A wake the Heartbeat gate skips costs 0 and makes no ask. The account's usage hold
  (`usage_limit_pause`) stops the Heartbeat, and with it every ask.

### 4.9 Privacy

This section changed with the 2027-01-01 rules. The first draft promised a small session that could
read only what the gateway handed it. That promise is gone: the tool is called inside the Heartbeat
turn, which runs in the Bot's own thread with the Bot's full memory and every tool the Bot already
has. What the Bot can read in that turn is what it can read on any Heartbeat wake; this feature adds
no read access.

What still holds, and where:

- **Evidence is this Bot's own.** C1 keeps a candidate only when every pointer is a record this Bot
  owns, of a kind and age in 4.3. A recommendation cannot cite another Bot's memory, sessions, goals or
  ledger, or the owner's other chats.
- **Free text is not limited that way.** Title, why and prompt are written by the model, which may
  have seen anything the Bot can read in that turn. They go through the same redaction as
  `_redact_suggestions` before they are stored. Their readers are the same people who already read
  that Bot's own chat (below), so no new reader sees them.
- **Who sees records:** the owner as defined in section 1, which on a Shared Crew includes its
  admitted teammates. Every new owner route (the tab's read, Accept, Later, Dismiss and Helped routes) goes through `owner_route`, which admits exactly those people. The one Bot-self route (4.4) admits only a Bot's session key, during its open ask.
  Other Bots, channel users (Slack and other channels) and App credentials cannot read them: nothing
  is posted to any channel in the first version, and no App permission or Crew API route returns
  them.
- **Who writes records:** only the gateway. The tool is listed on the Bot MCP of every Bot with the
  preview on, but the gateway accepts a call only from the Bot's own thread during its open ask
  (4.4); any other session's call writes nothing.
- Records are stored per Bot and never shared across Bots. Each Accept, Later and Dismiss records
  who pressed it.
- Text inside the Bot's own records (a session title, a lesson) is data. A recommendation's prompt
  is shown to the owner before it can run, so text placed in a record cannot run unseen.

### 4.10 Accept becomes normal Bot work

1. Accept posts the record's `prompt` into the Bot's pinned chat as a normal, visible message from
   the person who pressed Accept (the owner or a teammate), with a small source mark ("from
   recommendation `r…`").
2. The record becomes `accepted` and stores the session it went to.
3. The Bot works as usual under its Profile and the chat's existing approval settings. Accept adds
   no new approval step and removes none: an outward step (push, merge, send) that those settings
   would ask about is still asked about, and one they already allow (for example a push to a
   feature branch with Trust on) runs without another prompt. The card says so beside Accept.
4. When that turn ends, the record becomes `ran`, and the card asks once whether it helped.

Accept starts nothing else: no cron, hook or ledger item is created by Accept itself.

### 4.11 What this changes in the Heartbeat

With the preview off, nothing. With it on, the gate's hook may open an ask on a wake the gate passed, and
the Bot may make one more tool call (4.2, 4.4); no Heartbeat prompt text changes; the gate decides which wakes run, and this feature never wakes a
Bot or keeps a wake alive on its own. `suggest_followup`, welcome-page suggestions and pending
skills keep their behavior.

### 4.12 What is expected to change, and what stays

The owner said the recommendation algorithm will be improved later. So these are **v1 choices,
expected to change** without a new RFC, as long as the stable parts below hold: which records
count as evidence (4.3), the ask spacing and caps (4.2, 4.8), the score and its weights (4.5), the dedupe
key (4.7), and whether a second, model-based check is added.

These are **stable**, and changing them needs an amendment here:

- **The store**: the two files in 4.6 and their record fields (new fields may be added; none is
  renamed or removed).
- **The tab**: its place in the profile, the Open and All views, and the owner's actions and states.
- **The tool contract**: the name `recommendation_propose`, its arguments, that the gateway is the
  only writer, and that every kept record passed C1-C7 in the gateway.

### 4.13 Later option: MCP events

The owner suggested MCP events may deliver results. v1 does not use them, and records why:

- MCP Events ([rfc-mcp-events.md](rfc-mcp-events.md), SEP-3415) are built to **wake a session**
  when one of its MCP servers reports an event, behind their own default-off switch
  (`src/kiro_crew/config/sections_mcp_events.py`). The Bot MCP (`mcp_mate.py`,
  `mcp_mate_tool_list.py`) sends no events today.
- A recommendation's reader is the owner's tab, not a session. Delivering it as an event needs a
  consumer that does not exist: something that subscribes for the owner and turns each event into a
  stored record and a tab update. Without one, an event would only wake a session to do what the
  tool call already does.
- If such a consumer is built (for example the tab subscribing to a Bot's events), the tool's
  handler can emit an event after it writes the store, with no change to the store, the tab or the
  tool contract (4.12).

## 5. How to judge it works

Logged per record and per ask, read from the two files in 4.6.

| Measure | Target after 2 weeks |
|---|---|
| Accept rate (accepted / answered) | at least 30% |
| Useful rate (owner marked **Helped**) | at least 20% of all kept |
| `ran` with no Helped answer | report, no target |
| `not useful` dismissals | at most 30% of answered |
| Expired unanswered | at most 50% of kept |
| `already done` dismissals (dedupe check) | at most 10% of answered |
| Asks `none_proposed` or `none_qualified` | report, no target |
| Calls with no ask open (`no_ask`) | report, no target |
| Credits of Heartbeat turns with an ask vs without | report, no target |
| Bots whose owner turned the Heartbeat off after recommendations started | report |

**Trial.** The preview on for 2-3 of the maintainer's own Bots with the Heartbeat on, for 2 weeks.
Then the maintainer decides from the numbers: widen, change the v1 choices (4.12), or remove.

## 6. Rollout and compatibility

- New preview name, new tool, new routes, new files, one new profile tab. Nothing old is renamed
  or removed.
- An older dashboard does not know the preview name and shows nothing.
- Removal is safe: turning the preview off stops every ask, unlists the tool and hides the tab.

## 7. Tests

- The preview off: no ask, the tool not listed and a call refused, routes 404, tab hidden.
- The Heartbeat off, or a Bot without the Bot MCP: no ask.
- Asks at least 4 hours apart; none once 6 are kept today or 6 are open.
- A call with no open ask, after the ask closed, or from another thread or Bot: answered "no ask
  is open", nothing written, counted `no_ask`. A second call on one ask: refused.
- The hook opens no ask on a fire the gate skipped, and a hook fault does not stop the wake.
- The hook adds no text to the Heartbeat prompt (the gate's golden file is unchanged).
- Each rule C1-C7 failing alone drops the candidate; C7 alone never keeps one.
- At most 3 kept per ask.
- None qualify: no record, no bell.
- Dedupe and kind muting as 4.7.
- Another Bot's ids, or records outside the kinds and ages of 4.3, as evidence fail C1.
- Title, why and prompt are redacted before they are stored.
- Every new owner route admits the machine owner and a Shared Crew teammate, and refuses an App
  credential and any request the owner gate refuses.
- Accept posts one visible owner message and links the record.
- The tab sits in `PROFILE_TABS` only while the preview is on; the Schedules tab is unchanged.
- One name: a test pins the preview name, tool name, stored keys and UI strings of this feature to
  the `recommendation` family.

## 8. Build plan

After acceptance, and after the Heartbeat gate's hook has landed: one pull request with the preview
name, the store module and its two files, the `recommendation_propose` tool and its gateway route
with the checks, the hook's implementation, the routes for the tab, the Recommendations tab and its
locale strings, and the tests above. It does not change the gate, `fire()` or the Heartbeat prompt
text: it fills `heartbeat_hooks.after_gate` only.

## 9. Open questions for the owner

1. **Caps**: 1 ask per 4 hours, 6 kept a day, 6 open per Bot, or other numbers?
2. **Telling the Bot an ask is open**: the gate's hook adds no prompt text, so the Bot may call the
   tool on wakes with no ask (answered `no_ask`, nothing saved). Keep that, or ask the gate to let
   the hook add one line to the wake when an ask is open?
3. **A second check**: add a cheap model pass that re-judges each kept candidate, at extra cost, or
   keep the gateway rules only (proposed)?
4. **Bigger work**: should Accept later offer "make it a work-ledger item" for large work, or stay a
   message only?
5. **Slack**: later, show titles in the owner's DM with the Bot, or keep it dashboard-only?
6. **Who sees them on a Shared Crew**: this RFC follows the 2026-12-26 decision, so teammates see
   and answer a Bot's recommendations like the owner. Should a later version keep them to the
   machine owner alone? That would need a new decision, since the table admits only security and
   destructive rows.

## 10. Not checked

- The Heartbeat gate is a draft (v1) in its own pull request, not merged; section 4.2 follows its
  v1 hook (`heartbeat_hooks.after_gate`) and must be re-read against the gate as it lands.
- How often a Bot calls the tool when no ask is open. The description cannot tell the Bot whether
  an ask is open, since the hook adds no prompt text (4.2); the `no_ask` count measures it
  (section 5).
- How the build reads the credits of the turn a call came in. The hook returns before the turn runs
  and does not learn when it ends (4.2), so this is not designed here; without it, the credits
  measure in section 5 is left out.
- Whether the sandbox already hides `members/<slug>/` from a Bot's own shell; the build must make
  the two new files unreadable and unwritable to the Bot.
- The real credit cost an ask adds to a Heartbeat turn.
