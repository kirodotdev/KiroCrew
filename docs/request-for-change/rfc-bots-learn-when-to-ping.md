---
title: Bots learn when to ping -- Sooner, Later and Not needed on a Bot's notes
summary: "Accepted 2026-12-16 by maintainer bolichen97 in [his review of #51278](https://github.com/kirodotdev/KiroCrew/pull/51278#issuecomment-7786022038), with six conditions: only the machine owner's answers teach (the [2026-12-26 decision](../decisions/2026-12-26-a-teammate-has-the-owners-rights-except-security-settings-and-destroying-work-for-good.md) changed this, so an admitted teammate may answer and Undo too), Slack answers also wait for the `bridge_approvals` preview, phase 1 keys on the channel and leaves job notes out (both future work), the digest keeps one daily time (default 09:00), and rules are listed in Settings only. Amended 2026-12-27: condition 5, a read-only sandbox seal of `notification_bot_rules.json`, is [withdrawn by the maintainer](https://github.com/kirodotdev/KiroCrew/pull/54503#issuecomment-8141876002), so an agent that can write the file could silence its own notes (accepted risk). Phase 1 is built in [#54675](https://github.com/kirodotdev/KiroCrew/pull/54675): the answers on a Bot's note in the bell, the rules they make in `notification_bot_rules.json` (`notifications/bot_rules.py`), applied in `NotificationCoordinator.deliver`, and the rule list with Undo in Settings, behind `dashboard.note_feedback` (default off). Phases 2 to 4 are not built. Re-audited 2026-12-17 against `34b13d2aa4`. No issue was filed. Verified at `36727b558e`: `ChannelSettings` (`notifications/settings.py`) mutes, prioritizes and routes per channel, so every Bot's thread messages share `system.member`; `DoNotDisturb` (`notifications/dnd.py`) silences and holds nothing for later; `BridgeDispatcher.routes` (`notifications/bridge.py`) sends a routed note whether or not the person is at the dashboard; and no surface records an answer about a note. Proposes, behind `dashboard.note_feedback` (default off), Sooner, Later and Not needed on a Bot's notes in the bell and on Slack. Two answers of one kind in a row for one Bot and source make a rule (tell now, hold for a daily digest, or silence), shown with Undo and applied in `NotificationCoordinator.deliver`, never to an approval, a critical note or a `dnd_exempt` note. It adds an \"Only when I'm away\" route field fed by dashboard input recency, and amends two non-goals of `rfc-notification-bridge-actions` in its own document, which the maintainer accepted."
status: partial
author: jingchaodev
created: 2026-12-11
last-audited: 2026-12-17
audited-at: 34b13d2aa4
doc-pr: 51278
implementation-prs: [54675]
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Bots learn when to ping

- Status: partial. Accepted 2026-12-16 by maintainer bolichen97 in
  [his review of #51278](https://github.com/kirodotdev/KiroCrew/pull/51278#issuecomment-7786022038),
  with six conditions, all written in below: only the machine owner's answers
  teach, which the 2026-12-26 decision changed so that an admitted teammate may
  answer and Undo too (sections 3.4, 3.5 and 9), Slack answers also wait for the
  `bridge_approvals` preview (3.8), phase 1 keys on the channel and leaves job
  notes out (6), the digest keeps one daily time and rules are listed in
  Settings only (3.5 and 3.6), the new rule file is to be sealed (withdrawn, see the
  amendment below), and `doc-pr` names #51278. Section 9 records his answers.
  Phase 1 of section 6, "Answers and rules in the bell", is built in [#54675](https://github.com/kirodotdev/KiroCrew/pull/54675), verified against
  `34b13d2aa4`. Phases 2 to 4 (the digest, Only when I'm away, answers from Slack)
  are not built.
- Amended 2026-12-27 (maintainer decision,
  [on #54503](https://github.com/kirodotdev/KiroCrew/pull/54503#issuecomment-8141876002)):
  condition 5 of the acceptance is withdrawn. `notification_bot_rules.json` is
  not sealed. Section 8 states the accepted risk.
- It amends two non-goals of
  [rfc-notification-bridge-actions.md](rfc-notification-bridge-actions.md) in
  its own document (section 4), so that document is not edited. The maintainer
  accepted that amendment, for the feedback action only.
- The [2026-12-07 decision](../decisions/2026-12-07-do-not-disturb-pauses-alerts-for-the-whole-install.md)
  left "holding deliveries for later" to a separate request. This RFC is that
  request, for a Bot's notes only. Do Not Disturb does not change.
- Code read at `4b2330ef6c` and checked again at `36727b558e` (main): the cited
  symbols are all there.

## Summary

Each note a Bot sends, or that reports a Bot's work, gets three buttons in the
bell: Sooner, Later and Not needed. When the owner or an admitted teammate gives
one answer to two notes in a row from one Bot and one source, Kiro Crew makes a rule for that Bot
and source. The note says so and offers Undo, and Settings lists the rule. Each
new note from that Bot and source then follows the rule:

| Rule | Taught by | A new note from that Bot and source |
|---|---|---|
| Tell me now | Sooner | rings: its priority is raised to `default` when it was `passive` |
| Hold for my digest | Later | lands quietly (`passive`), marked held, and is listed in one daily digest note |
| Don't tell me | Not needed | lands silenced, behind Show muted, like a muted channel's note |

Learning is counting answers. No model is called, and nothing is added to a
Bot's context. A rule never touches an approval, a critical note, a note that
asks the person to choose, or a failed-chat note. A second switch, "Only when
I'm away", on each chat-app route, keeps a note's chat-app copy back while the
person uses the dashboard. Everything here is off by default.

## 1. Problem

What main does today:

- A note has one channel. Settings > Notifications > Sources sets mute, priority
  and a chat-app route per channel (`ChannelSettings` in
  `notifications/settings.py`). Every Bot's thread messages share one channel,
  `system.member` ("Bot messages", `dashboard/member_message_notes.py`), which is
  `passive` by default (`SYSTEM_CHANNELS` in `notifications/bus.py`). So the person
  can make every Bot's messages ring, or none of them.
- Do Not Disturb is one switch for the whole install (`DoNotDisturb` in
  `notifications/dnd.py`). It silences notes. Nothing is held for later, and
  nothing is replayed when it ends.
- A bell row offers Acknowledge, the note's links, and Approve or Reject on an
  approval. The person has no way to say "this kind of note came too early" or
  "I did not need this".
- The bridge sends each routed note to the chat app whether or not the person is
  at the dashboard (`BridgeDispatcher.routes` in `notifications/bridge.py`). The
  only away check is in the browser, for OS toasts (`isWindowAway` in
  `website/src/hooks/windowAway.ts`). The gateway learns when a chat tab is
  visible or typing (`PresenceRegistry` in `shared_crew/presence.py`, fed by
  `website/src/hooks/sharedCrew/usePresenceReporter.ts`), not when the person
  last used the dashboard.

Measured on the author's install, from the bell's stored notes (the bell keeps
its newest 200), from 2026-12-10 20:03 to 2026-12-11 19:24 UTC:

| Notes in the bell | Count |
|---|---|
| All notes | 201 |
| Published by a Bot's own chat (`member` set), from 13 Bots | 126 |
| Of those, `system.member` thread notes, all `passive` | 125 |
| `system.monitor` notes (loop and watch notices) | 41 |
| Of those, naming a Bot's own thread in `slot` | 39 |
| `system.cron` notes, all `default` | 23 |
| Notes at `default`, which ring | 60 |
| Marked read | 0 |

Nothing was marked read. Of the 60 notes that ring, 26 are loop notices (25 of
them about a Bot's own thread) and 23 are job notices. The 125 Bot messages never
ring. Per-channel settings cannot tell one Bot's notes from another's, so the
person needs an answer per Bot, given where the note is read.

## 2. Goals and non-goals

Goals:

- A person can answer a Bot's note with Sooner, Later or Not needed, in the bell
  and in the chat app the note was bridged to.
- Two answers of one kind in a row, for one Bot and one source, make a rule the
  person can see and undo. One answer makes no rule.
- A held note reaches the person once a day in one digest note.
- A chat-app route can wait while the person uses the dashboard.
- Off by default, and byte-identical delivery while off.

Non-goals:

- Any model call, or any change to what a Bot's model reads. The Bot's model is
  not told about answers or rules.
- Any change to approvals (`system.approval` stays protected), to a note a
  producer sent as `critical`, to a note marked `dnd_exempt` (a Bot asking the
  person to choose, a failed chat), or to the reminder Done button.
- Quiet hours or time-of-day learning ([#37174](https://github.com/kirodotdev/KiroCrew/issues/37174)),
  a snooze of a reminder or a chat ([#35208](https://github.com/kirodotdev/KiroCrew/issues/35208),
  [#21448](https://github.com/kirodotdev/KiroCrew/issues/21448)), and any change
  to Do Not Disturb.
- Deleting notes. Not needed keeps a note behind Show muted.
- Presence from the operating system (screen lock or idle time,
  [#42393](https://github.com/kirodotdev/KiroCrew/issues/42393)), and any change
  to the browser's own away check for OS toasts.
- Notes with no Bot: app notes, system notes, and a scheduled job's notes. The
  notes of a job a Bot made are future work (section 6).
- Answers from WeCom, weixin or a reply-keyword transport.

## 3. Design

### 3.1 Which notes are a Bot's notes

The gateway ties a note to one Bot at delivery, from fields only the gateway
sets, never from text a model wrote. The first rule that matches wins:

| # | The note | Its Bot |
|---|---|---|
| 1 | carries `member` (a Bot's own chat published it; `member_identity_for_session`) | `member.slug` |
| 2 | names in `slot` or `session_key` a Bot's own thread | that thread's Bot (`eventlog_hooks.member_slug_for_slot`) |
| 3 | names a session whose live `_created_by` chain reaches a Bot's own thread | that thread's Bot: the walk `session_is_muted` does, stopping at the first slot `crew_mode.slot_is_mate_thread` names |
| 4 | anything else, every note whose `source` is `app:<name>`, and every job note (`system.cron`) | none: not a Bot note |

Row 2 covers a loop notice about a Bot's own thread: 39 of the 41 loop notices
above. Row 3 covers a worker or a chat a Bot opened. A worker whose creating chat
has closed is not tied to a Bot, the way a closed creator ends the session-mute
walk.

The rule key is the pair (Bot, source). The source is the note's channel, the
row Settings > Notifications > Sources already shows, for example "Bot messages"
or `system.monitor`.

### 3.2 Which notes can teach

A Bot note can teach only when all of these hold at delivery:

- the switch is on (section 3.9);
- the producer did not ask for `critical`, and the channel is not protected
  (the `urgent` reading `NotificationCoordinator.deliver` already makes before the
  user's settings);
- the note is not `dnd_exempt`;
- the note is not the gateway's report that a tool approval expired. That report
  names a Bot's session on `system.agent`, beside the Bot's own notes, and a note
  about an approval takes no rule, as one on `system.approval` takes none.

`deliver` stamps such a note `learn_bot: <slug>`. The bell shows the buttons only
on a note that carries it, and the answer route refuses any other note. Like
`member`, the key is set only by the gateway: it joins `_RESERVED_NOTE_KEYS` in
`notifications/bus.py`, so neither `meta` nor an app push can set it. This stamp
is needed because `dnd_exempt` is a delivery-only flag that the sink drops before
the note is stored.

### 3.3 Answers and rules

An answer is one of `sooner`, `later` or `not_needed`, given to one stored note.
The route stores it on the note as `feedback` and records it in the rule store.

- Each note counts once. A second press of the same answer changes nothing.
  Another answer on the same note replaces that note's earlier one.
- For each (Bot, source), the store keeps the last two notes answered, with
  their answers. When both carry the same answer, the rule for that pair becomes
  that answer's rule, replacing any earlier rule.
- One answer against a rule does not remove it. Two in a row replace it, and
  Undo removes it.
- A rule shapes only notes delivered after it was made. Notes already in the bell
  stay as they are.

`NotificationCoordinator.deliver` applies the rule after `ChannelSettings.apply`
and the tag, and before Do Not Disturb and the session mute:

| Rule | What `deliver` does | Stamped |
|---|---|---|
| Tell me now | a `passive` note becomes `default`; a higher priority stays | `learned_rule: now`, `learned_rule_id: <id>` |
| Hold for my digest | priority becomes `passive` | `learned_rule: digest`, `learned_rule_id: <id>`, `held: true` |
| Don't tell me | `silenced: true`, priority `passive` | `learned_rule: silent`, `learned_rule_id: <id>` |

So:

- A note a channel mute already silenced gets no rule: a mute stays a mute.
- Do Not Disturb and a session mute still apply after the rule, so Tell me now
  never breaks through either.
- A rule is per Bot, so it applies after the channel's priority override, which
  is per channel.
- `BridgeDispatcher.routes` treats a `held` note as it treats a `silenced` one,
  so no chat-app copy goes out. Web Push, the unread count and the banner already
  skip a `passive` note.

### 3.4 Where the rule store lives

A new `notifications/bot_rules.py` holds `BotNoteRules`. The gateway state owns
it, as it owns `ChannelSettings` and `DoNotDisturb`, and
`NotificationCoordinator.deliver` reads it on the delivery path. It keeps
`notification_bot_rules.json` under the data home, beside
`notification_settings.json` and `notification_dnd.json`. Only the gateway
writes it by design. The file is not sealed (section 8):

```json
{
  "rules": [
    {"bot": "<slug>", "source": "system.monitor", "rule": "digest",
     "since": "<ISO time>", "from": ["<note ts>", "<note ts>"],
     "id": "<32 lower-case hex>"}
  ],
  "answers": [
    {"bot": "<slug>", "source": "system.member", "ts": "<note ts>", "answer": "sooner"}
  ]
}
```

It holds slugs, channel ids, answers and times, never note text. It keeps at most
two answers per pair. The store writes the file with `atomic_write`, a temp file
renamed over it, so a write that fails leaves the previous record whole. A write
whose record would pass 16 MiB fails like any other failed write, before anything
is written, so the store never writes a record its own read refuses. A damaged
file is renamed aside before the next write. A damaged or torn file reads as empty
with a warning, and `{}` reads as no rules and no answers. So a bad file means no
rules, never a lost note. A file the gateway cannot read, one that is not a
regular file, or one over 16 MiB also reads as no rules, and is left as it is: the next
answer or Undo answers 409 `store_unreadable` until a read succeeds, as
`chat_steering_off.json` does, so no write replaces rules the store never read.

Routes, beside the channel settings routes in
`dashboard/messaging_api/notifications.py`. The shared owner gate
(`require_owner_dashboard_request`) admits the owner or an admitted teammate and
refuses an app token, an internal caller or another dashboard subject with 403
`owner_only`. The two writes then refuse a relayed pane; the read has no relayed-pane
check.

| Route | Who | Body | Answers |
|---|---|---|---|
| `POST /api/notifications/feedback` | the owner or an admitted teammate; app tokens, internal callers, other dashboard subjects and relayed panes get 403 `owner_only` | `{"ts", "answer"}` | the stored answer, and the rule when one was made; 404 for an unknown note, 400 `not_learnable`, 400 `invalid_answer`, 409 `feedback_off` |
| `GET /api/notifications/bot-rules` | the owner or an admitted teammate; app tokens, internal callers and other dashboard subjects get 403 `owner_only` | none | each rule, with the Bot's name read from the roster |
| `DELETE /api/notifications/bot-rules` | the owner or an admitted teammate; app tokens, internal callers, other dashboard subjects and relayed panes get 403 `owner_only` | `{"bot", "source", "id"}` | removes the named current rule instance and that pair's answers; a stale id removes nothing |

The answer is written to the note through the coordinator's rewrite, as an
acknowledgement is. Each change broadcasts one frame (`notification_feedback`,
`notification_bot_rules`), and writes one SEL record (`log_api_access`, operation
`notification_feedback` or `notification_bot_rule`) naming the Bot, the source and
the answer, never the note's text.

### 3.5 Seeing and undoing a rule

- On a note that can teach, the feed row and the detail panel show Sooner, Later
  and Not needed to the owner or an admitted teammate on their own dashboard. The
  chosen answer shows as pressed.
- A relayed pane shows no answer button and no Undo.
- The answer that makes a rule shows one line under the note, for example "From
  now on, monitor notes about <Bot> wait for your digest", with Undo.
- A note a rule shaped carries a small tag in its detail panel ("Held by your
  rule", "Silenced by your rule", "Raised by your rule") with Undo.
- Settings > Notifications gets a "Learned rules" list, grouped by Bot, one row per
  rule, each with Undo. A rule whose Bot is gone stays listed until it is undone.
  This is the only list of rules: the Bot's own page does not list them (section
  9, question 6).
- Every string goes through the i18n catalog.

### 3.6 How a held note reaches the digest

The bell keeps only its newest 200 notes, which on the author's install is about
23 hours. So the digest cannot read held notes from the bell. When `deliver` leaves
a note held and not silenced (after Do Not Disturb and the session mute), it adds
`{ts, bot, source, title}` to a held list. The title is the stored, already
redacted title. The append goes through the single-worker executor the bell's own
appends use, so it keeps their order.

A new `notifications/held_digest.py` (`HeldNotesDigest`) owns the held list and the
time of the last digest, in `held-notes.json` under the data home. It works like
`RepeatedFailuresNotifier` in `dashboard/repeated_failures_notice.py`:

- The gateway's heartbeat asks it whether a digest is due. That costs one clock
  read between due times, and a due check runs in a worker thread.
- A digest is due at the first heartbeat after the digest time:
  `dashboard.held_notes_digest_at`, `"HH:MM"`, default `"09:00"`, in the configured
  time zone, else the computer's, as the overnight update reads it. A gateway that
  was off at that time sends the digest at its first heartbeat after start. At
  most one digest goes out per day, and none when nothing was held. The time is
  fixed (section 9, question 5): a digest "when you come back" is future work
  (section 6).
- Persist before publish: the file is updated first, and a write that fails sends
  nothing.
- The digest is one note on a new system channel, `system.digest` ("Held notes"),
  `default` priority, not protected. So the person can mute it, set its priority,
  or route it to a chat app. Its title says how many notes waited. Its body lists
  them by Bot, newest first, each by title, within the body cap, with the count of
  the rest. It links to `/notifications`.
- The list keeps at most 100 entries. An older entry is dropped and counted, and
  the digest says how many were dropped.
- The digest note has no Bot, so it never shows the buttons and never teaches.

### 3.7 Only when I'm away

The presence signal is dashboard input recency, not an open tab. On the author's
machine the dashboard tab is always open, so "a tab is visible" would read as
present all day.

- Browser: a shell-level hook listens to `keydown`, `pointerdown`, `wheel` and
  `touchstart` on `window` (passive listeners). While the page is visible, it
  sends `{"type": "dashboard.input"}` on the dashboard socket at most once per 60
  s. The frame carries nothing else.
- Gateway: `dashboard.ws` hands the frame to `PresenceRegistry`, which records
  the time of the last input for the connection's verified principal. It admits
  dashboard-user sockets only, never an app's. It spaces frames per connection
  (at most one per 30 s), keeps the time in memory only, never persists or logs
  it, and never broadcasts it.
- Away means no input from the machine owner's principal for
  `AWAY_AFTER_SECS` (300 s) on any connection, or no connection at all. On a
  Shared Crew a teammate's input does not count, because the route goes to the
  owner's DM.

The route gains one optional field on the channel's settings entry:
`deliver_when`, either absent (send at once, as today) or `"away"`.
`ChannelSettings.update` refuses any other value, and refuses `"away"` with no
`deliver_to`, the way it refuses a floor with no route. `parse_imported_settings`
drops a bad value and counts it. An empty `deliver_to` clears it with the route.
Settings > Notifications > Sources shows it as an "Only when I'm away" checkbox
under the route's transports.

When a note matches a route with `deliver_when: "away"` while the owner is
present, the dispatcher parks that transport's delivery instead of starting it:

- It checks again at the moment the owner would become away (the last input plus
  300 s). If the note is still in the bell, still unread and the owner is away, it
  delivers through `_deliver_one`, so governance, the budget, redaction and the
  SEL record run as for any delivery. If the owner was active again, it waits for
  the new away moment.
- A note acknowledged or deleted first is never sent.
- A parked delivery older than 8 hours, one past the 100 parked per transport, or
  one a restart drops is not sent, and the note stays in the bell. A drop on age
  or on the cap writes one `skipped` record that names why.

The browser's OS toast keeps its own away check. Web Push does not change.

### 3.8 Answers from a chat app

A bridged note that can teach carries the three answers on Slack, as buttons
(`bridge_action_sooner`, `bridge_action_later`, `bridge_action_not_needed`). It
reuses the B4 seams of
[rfc-notification-bridge-actions.md](rfc-notification-bridge-actions.md), with no
new token, owner rule or store:

- `BridgeActionRegistry` (`notifications/bridge_actions.py`) gets a third kind,
  `feedback`, whose choices are the three answers. Its `settle` callback is the
  same writer the bell's route calls, so an answer from Slack and one from the bell
  write the same note field and the same rule store. The binding lives for 24
  hours, and a restart ends it. The person can still answer in the bell. At most
  500 live feedback bindings are kept, and the oldest reads as expired.
- The press is handled where the bridged approval press is
  (`slack/interactions_approvals.py`), and only the owner may answer
  (`slack.handler_runtime.access.is_owner`). A stranger's press changes nothing
  and is recorded.
- Each press writes the SEL record of section 3.4, with the transport. A feedback
  answer never writes an approval entry to the crew log.
- Slack answers ship under the same feature preview as B4 (section 9, question
  2). A note carries the three buttons, and a press resolves, only while
  `dashboard.note_feedback` is on and `actions_enabled()` in
  `notifications/bridge_actions.py` is true (the `bridge_approvals` preview,
  `dashboard.feature_previews.bridge_approvals`). When B4 leaves the preview,
  `dashboard.note_feedback` alone decides.
- Other transports stay read-only for answers in this RFC.

### 3.9 Off by default

One switch, `dashboard.note_feedback`, boolean, default `false`, in `config.json`,
shown in Settings > Notifications as "Learn when to ping from my answers". The
agent sandbox mounts `config.json` read-only, so a Bot cannot turn it on. While
it is off, no note is stamped `learn_bot`, no rule applies, no list grows, no
digest goes out, and the answer route answers 409 `feedback_off`. The files stay,
so turning the switch on again brings the rules back. Slack answers also need the
`bridge_approvals` preview while B4 is in preview (section 3.8).

`deliver_when` is set per route and needs no switch: absent is today's
behavior.

## 4. Recorded rulings this touches

1. **Do Not Disturb, 2026-12-07.** "Holding deliveries for later is a separate
   request." The digest holds only notes a person's Later rule names, and only
   while the switch is on. Do Not Disturb keeps every rule of its decision: it
   still silences, nothing it silenced is replayed, and a note it silenced is not
   added to the held list.
2. **Bridge actions (B4), non-goals.** That RFC rules out "new actions beyond the
   three named" and "acting on a note that carries no pending decision". This RFC
   amends both, in its own document, for one action only: a feedback answer on a
   note that can teach. The answer decides nothing pending. It changes only how
   that Bot's later notes from that source are delivered, and it never reaches an
   approval, a question card or a mute. B4's owner rule, token and expiry seams
   carry it unchanged. Maintainer bolichen97 accepted this amendment as written,
   for the feedback action only, in
   [his review of #51278](https://github.com/kirodotdev/KiroCrew/pull/51278#issuecomment-7786022038).
   The B4 document stays as it is.
3. **A fired one-shot reminder offers Done, 2026-11-13.** That decision leaves
   Snooze to its own design. Later is not a snooze: it reschedules nothing, and it
   shapes later notes from one Bot and one source.
4. **A channel names its owner from one configured DM, 2026-11-08.** Chat-app
   answers use Slack's `is_owner`, and no transport joins
   `constants.CHANNEL_OWNER_DM_NAMESPACES` for this feature.

## 5. Alternatives

- **Tell the Bot's model.** Put the answers in the Bot's context and let it decide
  what to send. Rejected for this RFC: a rule the model keeps cannot be shown or
  undone exactly, it costs tokens on every turn, and a note the gateway writes
  about a Bot (a loop notice) never passes through the Bot's model.
- **Per-channel settings only.** They exist today, but every Bot shares one
  channel per source, and the person must find the row in Settings. An answer on
  the note is one click where the note is read.
- **A rule after one answer.** One misclick would silence a Bot's source. Two in a
  row is the smallest number that shows a pattern.
- **A finer rule key**, such as the note's dashboard copy id (`i18n.id`), to tell
  a merged-PR notice from a budget notice. Phase 1 keeps the channel key (section
  9, question 4), and a finer key is future work (section 6). Agent-written notes
  carry no such id, so the channel is the one key every Bot note has.
- **Presence from an open, visible tab**, or the Shared Crew `viewing` activity.
  Rejected: a background tab is not attention.
- **Delete a Not needed note.** Rejected: it cannot be undone, and the 2026-12-07
  decision keeps a silenced note in the bell.

## 6. Plan

Each phase is one PR, after acceptance, with the module specs
([app-notifications](../system-specs/modules/app-notifications.md),
[messaging](../system-specs/modules/messaging.md) where a phase touches channels)
and user docs updated in the same PR.

1. **Answers and rules in the bell.** `BotNoteRules`, the attribution of section
   3.1, the `learn_bot` stamp, the rules in `deliver`, the three routes, the bell
   buttons, the rule line and tag, the Settings switch and list. Later lands a note
   quietly and marks it held. A rule is keyed on the Bot and the channel only, and
   a job's note (`system.cron`) is not a Bot note (section 9, questions 3 and 4).
   Exit criteria:
   - With the switch off, `deliver` writes the same note as main for every
     producer, and the bell shows no button.
   - The owner and an admitted teammate can answer, Undo and list rules. An app
     token, an internal caller and another dashboard subject get 403 `owner_only`;
     a relayed pane is also refused for answer and Undo.
   - Two `later` answers on two notes from one (Bot, source) make the rule, and
     the next note from that pair is stored `passive` and `held`, and is not
     bridged. One answer makes no rule.
   - A `critical` note, a `system.approval` note, a `dnd_exempt` note and a
     `system.cron` note never carry `learn_bot`, and the route answers 400
     `not_learnable` for them.
   - A note in a muted channel stays silenced under a Tell me now rule, and Do Not
     Disturb silences a Tell me now note.
   - Undo removes the rule, and the next note is delivered as on main.
2. **The digest.** `HeldNotesDigest`, `held-notes.json`, `system.digest`,
   `dashboard.held_notes_digest_at`. Exit criteria: one digest per day after the
   digest time, none with nothing held; a write that fails sends none; a gateway off
   at the digest time sends it at its first heartbeat; a note Do Not Disturb
   silenced is not listed.
3. **Only when I'm away.** The input frame, `PresenceRegistry`'s last-input time,
   `deliver_when`, parking in the dispatcher, the checkbox. Exit criteria, with an
   injected clock: a note routed while the owner gave input 60 s before is
   delivered at the away moment if unread, and never if acknowledged first; a
   teammate's input does not delay the owner's route; a frame from an app socket is
   refused; absent `deliver_when` delivers at once.
4. **Answers from Slack.** The `feedback` kind in `BridgeActionRegistry`, the three
   buttons in `bridge_slack.py`, the press in `slack/interactions_approvals.py`.
   Exit criteria: the owner's press writes the same note field and rule as a bell
   answer; a non-owner press, a second press and a press after 24 hours change
   nothing and are recorded; with `dashboard.note_feedback` or the
   `bridge_approvals` preview off, no button is posted and a press resolves
   nothing.

Phases 2 to 4 each need phase 1, and none needs another.

Future work, in no phase above (section 9). Each is a small follow-up once phase 1
shows how people answer, and each needs its own review:

- A finer rule key, such as a gateway note's copy id (`i18n.id`), to split a
  source.
- The notes of a scheduled job a Bot made. The job's producer would pass the Bot
  that `CronJob.owner_member_id` names, so `deliver` does no file read.
- A digest "when you come back" (the first input after being away), after phase
  3, if people ask for it.
- A list of a Bot's rules on the Bot's own page, if people ask for it.

## 7. Backward compatibility

Compatible. The switch is new and off, and while off `deliver` changes no note.
The new note keys (`learn_bot`, `feedback`, `learned_rule`, `learned_rule_id`, `held`) are ignored by
a build that does not know them. The two new files are new, so no existing
reader or writer changes. `deliver_when`
is new and optional, and a build without it rewrites a channel's settings entry
as it is, so the field survives a downgrade. A downgraded gateway delivers a
routed note at once, as main does.

## 8. Security and privacy

- **Authority.** An answer changes only how later notes from one Bot and one
  source are delivered. It runs nothing, approves nothing and changes no route.
  The exemptions of section 3.2 are code in `deliver`, not data in the rule file,
  so no rule in the file can quiet an approval or a critical note.
- **The rule file is not sealed. This risk is accepted.** An agent that can
  write `notification_bot_rules.json` could silence its own notes: it writes a
  Don't tell me rule for itself, or a digest rule. The same write can change
  another Bot's rules. This is a quieter failure than a channel mute, which the
  person can see on the Sources page. The rule is still listed in Settings with
  Undo, and a silenced note stays in the bell. The exemptions of section 3.2
  still hold. Condition 5 of
  [the acceptance review](https://github.com/kirodotdev/KiroCrew/pull/51278#issuecomment-7786022038)
  asked for a read-only seal. The maintainer
  [withdrew it](https://github.com/kirodotdev/KiroCrew/pull/54503#issuecomment-8141876002) on
  2026-12-27. So this RFC changes no sandbox or sensitive-path list.
- **What a Bot can already do.** A Bot can send its own note as `critical`
  through `send_notification`, as on main, and no rule changes that. The switch
  lives in `config.json`, which a Bot cannot write.
- **Forgery.** `member` and `learn_bot` are set only by the gateway. Through the
  routes, an answer and an Undo need the owner's or an admitted teammate's own
  dashboard session; app tokens, internal callers, other dashboard subjects and
  relayed panes are refused (section 3.4). A chat-app answer needs B4's owner
  check, a live, single-use binding and the `bridge_approvals` preview. A direct
  file write passes none of these checks (the accepted risk above).
- **Presence.** The input frame carries no content and no key, and it is accepted
  only from a dashboard-user socket. The time is kept in memory, per principal, is
  never persisted or logged, and is never sent to another socket. It decides only
  when a chat-app copy goes out.
- **Privacy.** The rule file holds no note text. The held list holds titles the bell
  already stores, after redaction. The SEL records name the Bot, the source and the
  answer only.

## 9. Open questions, answered

Maintainer bolichen97 answered all six in
[his review of #51278](https://github.com/kirodotdev/KiroCrew/pull/51278#issuecomment-7786022038),
on `da4602538d`. The sections named below carry each answer.

1. **Who may teach on a Shared Crew.** Bolin's 2026-12-16 answer was that only the
   machine owner's answers teach, because a rule changes what the owner is told and
   the away route goes to the owner's DM. The
   [2026-12-26 decision](../decisions/2026-12-26-a-teammate-has-the-owners-rights-except-security-settings-and-destroying-work-for-good.md)
   changes phase 1: the owner or an admitted teammate answers and undoes. An app
   token, an internal caller, another dashboard subject and a relayed pane stay
   refused; the rule list uses the same owner gate without the relayed-pane check
   (sections 3.4 and 3.5).
2. **The `bridge_approvals` preview.** Slack answers reuse B4's binding, token and
   owner seams, so phase 4 ships under the same preview as B4 until B4 leaves it,
   plus `dashboard.note_feedback` (section 3.8).
3. **Jobs a Bot made.** Not in phase 1. They are future work (section 6): the
   job's producer would pass the Bot that `CronJob.owner_member_id` names. On the
   author's install, 23 of the 201 notes were job notices.
4. **The rule key.** The channel, in phase 1. A finer key, such as a gateway
   note's copy id (`i18n.id`), is future work (section 6).
5. **The digest time.** One fixed time a day, default 09:00, for now (section
   3.6). "When you come back" needs phase 3's signal, so it can follow phase 3 if
   people ask for it.
6. **The Bot's page.** Settings only, for now (section 3.5).
