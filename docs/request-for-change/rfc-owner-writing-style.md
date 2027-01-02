---
title: Learn my writing style, an opt-in and owner-only profile that makes a Bot's drafts for its owner sound like the owner
summary: "Phase 1, which reads no message, is accepted by the [2026-12-30 decision](../decisions/2026-12-30-a-bot-may-rewrite-a-draft-in-its-owners-saved-writing-style-with-no-card.md) and built by [#54654](https://github.com/kirodotdev/KiroCrew/pull/54654): the `member-writing-style` record (`member_writing_style.py`), its owner routes, the Writing style section, and `restyle_as_owner` with its turn on the `_writing_style` key (`member_writing_style_turn.py`). Phases 2 (Learn now) and 3 (the draft card button) are not accepted and not built; each starts only after a decision of its own. Privacy review: [#54510](https://github.com/kirodotdev/KiroCrew/issues/54510). Related to [#45301](https://github.com/kirodotdev/KiroCrew/issues/45301) (`tier:T4`, parked) and its draft design [#45376](https://github.com/kirodotdev/KiroCrew/pull/45376), which learn facts from every conversation the owner is part of, on a schedule. Verified at `6bb3124e41`: nothing records how the owner writes; a Bot's Soul is the Bot's own voice (`read_member_soul`); `api_slack_history` keeps text only for rows `is_allowed_user` admits, the owner's; the Gmail connection requests `gmail.readonly`, and only `crew_oauth_proxy` uses a Gmail grant Kiro Crew holds; `!bot` joins a Slack thread to a Bot's own chat (`slack/bot_chat.py`). Proposes a per-Bot switch, off by default and the machine owner's alone; an owner-pressed Learn now in which the gateway reads the owner's own Slack rows and, while Kiro Crew owns the Gmail sign-in, sent mail with quoted replies cut, and a turn with no tools proposes a profile of at most 2,000 characters and 3 examples, stored in `member-records/member-writing-style/` and used only after the owner's Save; and a `restyle_as_owner` tool whose second turn with no tools rewrites a Bot's draft, only in the Bot's own dashboard chat, in a turn the owner sent, with no channel linked, on a Crew one person uses, with an echo check that keeps the profile's text out of the answer."
status: partial
author: jingchaodev, with Kiro Crew
created: 2026-12-11
last-audited: 2027-01-01
audited-at: 474e2f7d3a
doc-pr: 51336
implementation-prs: [54654]
tracking-issues: [54510]
supersedes: []
superseded-by: []
---

# RFC: Learn My Writing Style

**Status:** `partial`. Phase 1, which reads no message, is accepted by the
[2026-12-30 decision](../decisions/2026-12-30-a-bot-may-rewrite-a-draft-in-its-owners-saved-writing-style-with-no-card.md)
and built by [#54654](https://github.com/kirodotdev/KiroCrew/pull/54654).
Phases 2 and 3 are not accepted. Each starts only after a decision of its own,
which section 12 records with the date. The design's claims about the code were
read at main `6bb3124e41`; this status was last checked at main `474e2f7d3a`, the
`audited-at` above. This
document lands before any code because the change reads a person's own sent
messages into a stored profile, adds a record format on users' machines and a
new use of a Gmail grant, and the First Principles lane reads that decision from
the base branch. Its privacy review is
[#54510](https://github.com/kirodotdev/KiroCrew/issues/54510). The nearest open work is
[#45301](https://github.com/kirodotdev/KiroCrew/issues/45301) (Memory Sources,
`tier:T4`, parked) and its draft design,
[#45376](https://github.com/kirodotdev/KiroCrew/pull/45376). Section 6 says how
this differs.

## 1. Summary

Each Bot gets a **Learn my writing style** switch in the Bot editor. It is off
by default, and only the machine owner turns it on. When the owner presses
**Learn now**, the gateway reads only messages the owner sent, from the sources
the owner picked:

- the owner's rows in up to 3 tracked Slack channels, by the owner-only rule
  that `read_slack_history` already applies;
- the owner's sent mail, through the read-only Gmail connection, when Kiro Crew
  holds that connection's sign-in.

A model turn with no tools turns those messages into a short profile of how the
owner writes: at most 2,000 characters, with at most 3 examples of 40 to 280
characters each. The owner reads the proposal in the Bot editor, then saves,
edits or discards it. Nothing is used until the owner saves it.

When the Bot drafts text the owner will send under their own name, it passes the
draft to a new tool, `restyle_as_owner`. The gateway rewrites the draft with the
saved profile, in another turn with no tools, and returns only the rewritten
text. The profile is never placed in a Bot's conversation, transcript, change
card or memory, and the gateway refuses an answer that copies its text. The
tool answers only in the Bot's own dashboard chat with its owner, in a turn the
owner sent, while no channel is linked to the chat, on a Crew one person uses. If the draft card that
[RFC #39060](https://github.com/kirodotdev/KiroCrew/pull/39060) proposes is
accepted, the card also gets a **Rewrite in my style** button that runs the same
rewrite.

## 2. Motivation

### 2.1 What main does today

| Part | What it does | Why it does not cover this |
|---|---|---|
| A Bot's Soul (`read_member_soul` in `members_parts/prompt_layers.py`; the Bot editor's Soul section, `CrewSoulCard.tsx`) | Who the Bot is and how it talks, in the owner's words, at most 4,000 characters (`MEMBER_SOUL_MAX_CHARS`). With **This Soul sets how it talks** on, the Bot's turns leave out the reply style from Settings ([decision of 2026-12-06](../decisions/2026-12-06-a-bots-own-soul-sets-how-it-talks-over-the-reply-style.md)) | It is the Bot's own voice, not the owner's. `build_member_section` (`context_assembly/member.py`) adds it outside the desk layers, so the Bot's delegates and ordinary chats on its store carry it too |
| `read_slack_history` (`mcp_tools/messaging.py`; route `api_slack_history` in `dashboard/messaging_api/slack_workspace.py`) | Reads up to 100 recent messages of a tracked channel or one of its threads per call, through `fetch_history` on the gateway's own Slack client (`slack/client.py`: "The newest *limit* messages no bot posted"). A row has text only when `is_allowed_user` admits its sender, and `is_allowed_user` is `is_owner` | It reads only channels the owner tracked, never another person's DMs: "The gateway uses no user token" (`slack-manifest.yaml`) |
| The Gmail connection (`connections/registry.json`, slug `gmail`) | Requests `gmail.readonly` only. Its server offers `search_threads`, `get_thread` and `get_message` ([Gmail MCP reference](https://developers.google.com/workspace/gmail/api/reference/mcp)) | By default the agent harness holds the grant, and Kiro Crew never does ([connections](../system-specs/modules/connections.md)). With the `crew_oauth` Feature Preview on and a chat backend whose sessions reach Crew's sign-in through a bridge, Kiro Crew holds it in its vault (`owns` and `holds_grant` in `connections/crew_oauth.py`). Today only the proxy that serves a bridged session's approved calls uses it (`crew_oauth_proxy.py`) |
| A Bot's desk (`_desk_withheld` in `context_assembly/member_gates.py`) | The Bot's own dashboard chat, where its desk layers ride | `!bot` joins a Slack thread to that chat (`slack/bot_chat.py`): each Slack message runs there with `_directive_channel_origin=True`, and the chat's replies are mirrored into the thread. Text placed in that conversation can therefore reach a channel |
| Background turns (`background_turn` in `llm_helpers_parts/background_turns.py`) | A turn on the background agent, `kirocrew-lite`, whose spec is checked to declare no tools before it reads text Kiro Crew did not write (`_lite_spec_unconfirmed`), on a backend that mounts what the spec names. A backend outside `ACP_BACKENDS_HONOR_ZERO_TOOL_BAN` (`agent_sdk/backends_mcp.py`), such as Codex, can still use tools from its own configuration. Consolidation runs on the stateless key `CONSOLIDATE_KEY` with `fresh_conversation`, so each job starts on an empty conversation. An in-place swap keeps a persistent provider's record of the retired conversation, so a member pass deletes that record itself (`_fresh_member_conversation`). `cleanup_session` (`providers/acp_lifecycle.py`) deletes a record by id for Kiro CLI, KAS, Claude Code, Codex and OpenCode, and reports no outcome. KAS puts the delete in `released_sessions`, whose sweep retries until it succeeds. A writing-style session on Claude Code sets `persistSession: false`, so it writes no transcript, sets `disableAllHooks`, so no settings or plugin hook is handed its prompt, and turns Claude Code's telemetry off, so none exports it. Kiro CLI and OpenCode can fail a delete with nothing to retry it | Nothing asks it about how the owner writes |
| A Bot's manual anchors (`memory/preferences.md` and `memory/projects.md` in its store) and memory recall (`memory_recall`) | Owner-edited text in the Bot's essentials, and facts on request | Both reach every turn on the Bot's store, and sandboxed code can read the store (`memory_stores` is in `_CREW_READONLY_LEAVES`, `sandbox_leaves.py`) |

A search of `src/kiro_crew`, `website/src` and `docs` for `writing style`,
`writing_style`, `in my voice` and `style profile` finds nothing that records
how the owner writes.

### 2.2 The problem

When an owner asks a Bot for a draft, such as a reply to a customer or a note to
a team, the draft reads like the Bot. The owner rewrites it before sending.
Owners who care write their style into the Bot by hand today, in its Soul, its
permanent rules or a skill, and each place has a cost. A Soul with its voice
switch on makes the Bot itself talk like the owner. The rules and the Soul ride
the Bot's delegates and ordinary chats too. A hand-written note also goes
stale, and nothing refreshes it from what the owner sent since.

The owner's sent messages are the best source of how they write, but they are
private. Reading them needs the owner's choice, a place to keep the result that
only the owner can read, and a rule that keeps the result out of every other
person's chat. A conversation is the wrong place for that result: whatever a
conversation holds, a later turn in it can repeat, a Bot's own chat can be
joined from Slack, and a chat transcript is a file sandboxed code can read.

## 3. Goals

- Each Bot has its own switch, off by default. Only the machine owner turns it
  on, in the Bot editor.
- Learning runs only when the owner presses Learn now. It reads only messages
  the owner sent, only from the sources the owner picked. Its proposal waits,
  unused, until the owner saves or discards it.
- The profile is short: one text of at most 2,000 characters and at most 3
  examples of 40 to 280 characters. No other text from the messages is kept.
- The owner reads, edits and deletes the profile in the Bot editor.
- The gateway never places the profile in a Bot's conversation, transcript,
  change card or memory. A Bot gets only a rewritten draft, only in its own
  dashboard chat with its owner, in a turn the owner sent, while no channel is
  linked to the chat, on a Crew one person uses.
- Sampled text and the profile reach only turns that hold no tools, framed as
  data, on a conversation that ends with the turn, on a harness whose record of
  it Kiro Crew deletes.

## 4. Non-goals

- Any code in this PR. Phase 1 in section 7 is accepted on 2026-12-30
  (section 12). Phases 2 and 3 start only after a decision of their own.
- Reading on a schedule or unattended: from a cron job, a Heartbeat wake, a
  worker or a Bot's own turn.
- Reading anyone else's messages, or the owner's Slack DMs (section 11,
  question 4).
- Gmail when Kiro Crew does not hold its sign-in (section 11, question 1).
- KAS and Claude Code are the only background harnesses in scope. Every other
  backend is refused (section 11, question 10).
- Learning facts about the owner's work into memory. That is Memory Sources
  (section 6).
- Changing how a Bot talks to its owner. Its Soul and the reply style decide
  that, as the 2026-12-06 decision records, and this RFC leaves that decision as
  it is.
- Sending. The rewrite returns text. It sends nothing and changes no approval.
  RFC #39060 proposes the card before a send.
- Shared Crews, channel turns (Slack, Discord and the others), and app or API
  turns.
- Learning from the owner's edits on a draft card, and one profile shared by
  several Bots (section 11, questions 2 and 5).
- Training or tuning a model on the owner's messages, or keeping embeddings of
  them.

## 5. Design

```mermaid
sequenceDiagram
    participant O as Owner
    participant G as Gateway
    participant M as Turn with no tools
    participant B as Bot, in its own chat
    O->>G: Learn now (Bot editor)
    G->>G: read the owner's Slack rows and sent mail, cut quotes
    G->>M: samples, framed as data
    M-->>G: proposed profile and examples
    G->>O: the proposal in the editor
    O->>G: Save
    O->>B: "Draft a reply to Sam" (a turn the owner sends)
    B->>G: restyle_as_owner(draft)
    G->>M: saved profile and the draft, framed as data
    M-->>G: the draft in the owner's style
    G-->>B: the rewritten text only, after the echo check
    B-->>O: the draft
```

### 5.1 The switch and the record

One new record per Bot, `member-records/member-writing-style/<slug>.json`,
beside the Soul's `member-soul/<slug>.json`. Every value below is synthetic:

```json
{
  "member": "release-helper",
  "member_id": "release-helper",
  "slug": "release-helper",
  "enabled": true,
  "sources": {"slack_channels": ["C0123ABC456"], "gmail": true},
  "profile": "Short, friendly emails. Opens with \"Hi <first name>,\" and puts the ask in the first sentence. ...",
  "examples": ["Hi <name>, can we move the review to Thursday? The draft needs one more pass."],
  "learned": {"at": "2026-12-11T19:00:00Z", "slack_messages": 42, "gmail_messages": 18},
  "pending": null
}
```

- `member-records` is in `_CREW_HIDDEN_LEAVES` (`sandbox_leaves.py`), so no
  sandboxed process can read or write it. No agent can turn a switch on, pick a
  source, start learning, read a profile or write one. The new kind joins
  `RECORD_KINDS` (`member_records.py`), whose test pins the list.
- A record that carries a `member_id` is read by that ID alone, and only by the Bot
  that holds it, so a renamed Bot keeps its style. When more than one row of the Bot list
  holds that ID, such as a copied row, no row reads it, because the record has one
  owner, as for its writers. A legacy Bot whose name resolves
  to another Bot's ID reads none, even when the record holds its name: a key edit can
  rename the Bot that saved it and give its old name to the legacy one. A record with
  no `member_id`, saved while its Bot had none, is read by name, as the Soul is
  (`read_member_soul`). After that Bot gets an ID and its key is edited, the record
  reads as none until the next save stamps the ID. A file that cannot be read or
  parsed is logged and reads as none. The owner's `GET` is the one exception. It reads
  none only for a record that is absent, or that one readable load of the Bot list
  shows to be another Bot's. Anything else it cannot tell, such as a file a lock holds
  past the retry, a file over the 64 KiB a read takes, a record it cannot parse, a
  record missing a field the save stores or holding one of another type, or a Bot list
  it cannot read, answers 503 `writing_style_unreadable`, so the editor shows no blank
  form that a save would write over the record. A delete reports no record only when
  the file is absent. A record it cannot reach stays, and the delete fails: the owner's
  `DELETE` answers 503 `writing_style_unreadable`, because the check right before its
  change cannot read the record (below), and a Bot delete reports that step failed.
- Caps: `profile` at most 2,000 characters, at most 3 `examples` of 40 to 280
  characters each, and at most 3 `sources.slack_channels`. A value outside a cap
  is refused with 400, never cut. An example of at least 40 characters is one
  the echo check of 5.5 can always see. A rewrite needs a profile, so the switch
  saves on only with one: a `PUT` that turns it on with an empty profile is refused
  with 400 `profile_required`, and the section keeps Save off and says why. With
  the switch off, a record saves without one.
- `pending` holds a proposal until the owner saves or discards it, for at most
  7 days (5.3). Only a saved profile is used. `learned` holds the time and the two counts of the
  last run. No message id, sender, subject or other text is stored.

The owner routes are `GET`, `PUT` and `DELETE /api/members/{slug}/writing-style`.
They refuse an app token as the Soul's routes do (`members_soul.py`), the request
names the exact Bot, and a slug two Bots share is refused. That check, and the one
right before a change, count every roster row on the slug, as crew removal does, so a
hand-edited name the roster grammar rejects still holds its record. They admit only the
machine owner: one `OWNER_RULES` row, `members.writing_style`
(`shared_crew/teammate_rules.py`), holds every method of these routes, so the teammate
gate and the owner gate refuse a Shared Crew teammate with 403 `owner_only`, and the Bot
editor lists no Writing style section for a teammate (`useOwnerOnlyAction`). That is
stricter than the Soul routes, which have no row and admit a teammate. `PUT` and
`DELETE` make each change in one hold of the record's write lock: the check right
before the change that the
same Bot still owns the slug, the read of the record they replace, the change, and for
`PUT` a config read after it that removes the record only when a clean read shows no
Bot holds the slug. The `member_id` a `PUT` stores is the one that check compares, never
a second roster read. No other save or delete in the gateway lands inside that hold. So a
request that resolved the Bot before a rename changes nothing and answers
`member_changed`, a `PUT`'s removal takes only the record that `PUT` wrote, and
whether the Bot's desk line is refreshed follows the change that committed. When
another Bot, or a changed one, holds the slug after the write, the record stays and the
`PUT` answers `member_changed`. The `GET` also hands out the record's revision, the
SHA-256 of its stored bytes (`""` with none). A `PUT` sends it back in its body and a
`DELETE` in its query, and the check in that hold compares it with the stored record. So
a change made from an older read, such as a second tab's after the first one saved,
changes nothing and answers 409 `stale_revision` with the current revision. It moves no
in-process revision either, so a rewrite running meanwhile stays valid (5.4). That
read takes the record as the `GET` does, so a record the `GET` refuses, such as one
damaged after the page read it, fails the change with 503 `writing_style_unreadable` and
stays, and no refusal names its revision. A degraded or unreadable re-check keeps the
saved record. A read is clean when that load could read the Bot rows
(`slot_ownership.bot_rows_unreadable`). The marker an earlier unreadable file leaves
for the life of the process does not count, so a repaired file needs no restart.
`DELETE` removes the record. Each write is a SEL row with the
Bot's slug and the counts, never the text.

### 5.2 The Writing style section

The Bot editor gets a **Writing style** section after the Soul section, with its
own Save, as the Soul section has:

- **Learn my writing style**: a switch, off by default. Its help says in one
  sentence what Learn now reads, and that nothing is read until the owner
  presses it.
- **Sources**: each tracked Slack channel as a checkbox, all off at first and at
  most 3 on, and **Gmail sent mail**, which can be turned on only while Kiro
  Crew owns the Gmail sign-in. Otherwise the row says that Gmail needs the
  Crew-owned sign-in, and links its Feature Previews row.
- **Profile**: the saved text and examples, editable, with their limits shown.
  An owner may also write a profile by hand with every source off.
- **Learn now**: opens the confirm step of 9.3.3, and starts one run (5.3) only
  when the owner confirms it. The section then shows the proposal, its
  examples as ticked rows and the two counts, with **Save** and **Discard**.
  The owner may edit the text before Save.
- **Delete**: removes the record (switch, sources, profile, examples and any
  proposal) after one confirm. It shows only while no draft is open, so it removes
  only the saved record on screen.
- **Discard changes**: shown while a draft is open. It sends nothing, so it is off
  only while a read or a write is out: it stays on after a Save that failed or was
  refused, and after a read that failed, which turns every other control off. It drops
  the draft and the last write's notice with no request, so the section shows the
  record it last read, or nothing after a failed read, and the editor's other sections
  keep their edits.

A Save sends the revision of the record its draft was copied from, and a Delete the
revision of the record the section read (5.1). When the gateway refuses either as stale,
the section says the style changed in another tab or window and reads again. A refused
Save keeps the draft, so the next Save replaces only the record that refusal named, and
Delete stays hidden until that draft is saved or discarded.

The section is shown only to the machine owner. On a Shared Crew it says that
writing style works only on a Crew one person uses, and the switch cannot be
turned on (5.4). A relayed remote pane does not list the section, because the pane
relay refuses its routes. The form belongs to one Bot identity, its name and the slug
the Bot list gives it: a Bot deleted and made again under the same name gets a new
slug and a new form, with no draft from the old one.

### 5.3 Learning

`POST /api/members/{slug}/writing-style/learn` starts a run. It is gated as the
`PUT` is, and it also refuses when the switch is off, the Crew is shared (5.4,
condition 4), memory writes are off (`memory_writes_off_key`, or
`capabilities.memory_writes` denies them), no source is on, or a run for that
Bot is already going. A learned profile is learned data, so the switches that
stop every automatic memory write stop it too. The owner's own edit is a
person's write and stays allowed, as a Soul save does.

A run has four steps, all in the gateway:

1. **Slack.** For each channel the owner picked, the gateway reads the newest
   100 messages no bot posted in the last 180 days, from the channel timeline,
   with its own Slack client (`fetch_history` with `oldest`), after
   the checks `api_slack_history` makes: the channel is tracked, the channels
   policy admits it, and its workspace is allowed. It keeps only the rows whose
   sender `is_allowed_user` admits, which is the owner, and drops a row under 20
   characters or one that opens with a mention of the Kiro Crew bot. Slack's
   escapes (`&gt;`, `&lt;`, `&amp;`) are decoded before step 3, so a quoted line
   is seen as one.
2. **Gmail**, only while Kiro Crew owns the Gmail sign-in and holds its grant
   (`owns("gmail")` and `holds_grant("gmail")`). The gateway calls the Gmail
   server with `access_token("gmail")`: `search_threads` with the query
   `in:sent newer_than:180d` and `view` `THREAD_VIEW_METADATA_ONLY`, which
   returns message ids, senders and labels with no subject or snippet, then
   `get_message` with `messageFormat` `PLAIN_TEXT` on at most 20 messages
   labeled `SENT`. Only the `plaintextBody` field reaches step 3; the subject
   and the recipients do not. Each call is audited as the proxy audits its
   calls: the tool name and the outcome, never the arguments.
3. **Cleaning, in code.** One fixed table of reply markers, each with a test
   fixture, cuts other people's words out of a sample before any model sees it:
   a line that starts with `>`; everything from the first reply header on,
   where a header is an "On ... wrote:" line in English or in a language of the
   dashboard's own catalogs, `-----Original Message-----`, a `From:` line
   followed within 3 lines by a `Sent:` or `Date:` line, a line of 20 or more
   underscores, or a forwarding header; and everything after a `-- ` signature
   line. A sample left under 20 characters is dropped. Every sample then passes
   `redact_via_context` (`platform/context.py`), and a sample that trips
   `security.contains_injection()` is dropped.
4. **Extraction.** One `background_turn` on the background agent, which mounts
   no tools, on a new stateless key added to `_STATELESS_KEYS`
   (`session_parts/policy.py`) beside `CONSOLIDATE_KEY`, with
   `fresh_conversation`. It runs only while the background backend is KAS or
   Claude Code. Both are in `ACP_BACKENDS_HONOR_ZERO_TOOL_BAN`; KAS keeps a
   failed delete in `released_sessions` until its sweep succeeds, and Claude
   Code writes no transcript for the session (`persistSession: false`), runs no
   settings or plugin hook on it (`disableAllHooks`) and exports none of it as
   telemetry. On any
   other backend the route refuses the run with `writing_style_backend`. The
   samples go in framed as data, with fence markers neutralized. The turn
   returns a profile and at most 3 examples, each a line
   the owner wrote, with names, numbers and links replaced by placeholders. The
   gateway checks the caps, refuses a profile or an example that trips
   `security.contains_injection()`, redacts both, and stores them as `pending`
   with the two counts.

The gateway enforces the caps itself: at most 3 channels of 100 messages and 20
emails per run. The samples live in the gateway's memory, and in the one
background conversation, for the length of the run. When the turn ends, the
gateway retires that conversation. On KAS the delete is scheduled in the engine's
record-retirement sweep (`kas_record_retirement`), which retries it until it
succeeds. On Claude Code the session writes no native record.
`_fresh_member_conversation`
answers False when it cannot empty the conversation. The gateway then refuses
every run and rewrite on the key with `writing_style_unavailable`, and each
later call tries the fresh conversation again before it runs, so no turn runs
on an old conversation. No Bot chat row, change card or memory item is written
from the samples.

**Save** moves `pending` into the saved profile, without the examples the owner
unticked. **Discard** deletes `pending`. The next Learn now replaces it, and the
gateway deletes a proposal still pending 7 days after its run.

### 5.4 Who may use the profile

A rewrite (5.5) runs only when all of these hold at the time of the call. The route
captures the Bot's in-process writing-style revision before its first record read. A
save or delete moves that revision when its write starts and when it ends, after its
checks passed, so one refused before it writes moves none. While one is in flight the
record has no revision, so every check refuses. The route holds the revision
from before it captures it until it answers. The gateway drops a Bot's revision once no
change is in flight and no rewrite holds it, so a deleted Bot leaves none behind. The
owner routes and the Bot delete step mark the change in flight on the event loop around
their thread hop; that mark moves no revision. Each
asynchronous admission reads the record off the event loop and refuses when the record
or revision changed, and each one
ends with the prompt gate's own synchronous checks after its last await. The route
starts the audit log off the event loop before its post-answer checks, so between
those checks and its response it awaits nothing. A
synchronous check under the ACP write lock compares only that
in-memory revision and checks the mutable turn, sharing, audience and memory-mode state
from process memory immediately before the prompt frame is written. For sharing it
compares the owner's principal and ids that each admission reads off the event loop,
because building the owner's label can wait on a lock that another thread holds across
a disk write (`access_set`). For the audience it
takes the session map's lock only when no other thread holds it, and refuses otherwise,
because a mutation moves the map's counter only after it lands, inside one hold of that
lock. Under the lock it compares that counter, read before the channel probe; any chat's
change moves it, so a moved one reads this chat's own link again. Earlier admission checks only
refuse sooner, and the route runs both checks again after the rewrite before returning
any text:

1. The Bot's switch is on and a profile is saved.
2. The caller is the Bot in its own chat. The route refuses any other caller
   with `not_a_crewmate`, as `api_member_self_propose`
   (`dashboard/handlers/member_self.py`) refuses one today. It also refuses a chat whose
   memory store is not the one its Bot's row names now, with the check self-update makes
   (`members_parts/self_edit.py`), so a Bot deleted and created again under the same
   name, by the CLI too, does not lend its style to the old chat. The admission repeats it after
   its last record read.
3. The gateway's `_turn_owner_sent` mark must say the owner sent the turn.
   The route reads it from the resolved slot before its next await. The route
   refuses a user-sent turn without the mark with `writing_style_shared`. It refuses
   the same way a turn into which the end of a workflow run that a channel or someone
   outside started was folded (`_turn_run_from_channel`, `_turn_foreign_steered`):
   that turn keeps the mark (`dashboard/handlers/kas_workflows.py`). The route's
   operation also joins `_USER_TURN_OPERATIONS`, so `_resolve_agent_caller`
   (`dashboard/handlers/guide.py`) refuses a turn that came from a messaging
   channel, a `!bot` thread included, and refuses a turn the person did not
   send with `not_user_turn`: a wake, a cron or app message, a `session_send`, a
   sub-agent result, or a non-user steer. Unlike `api_member_self_propose`, the
   route does not pass `own_goal`, so the Bot's own wakes get no exception.
4. The Crew is one person's. `crew_is_shared_strict`
   (`shared_crew/memory_changes.py`) reads sharing for the owner's principal
   (`owner_principal()`), compared through its operator ids
   (`crew_mode.operator_ids`), and raises while the team identity configuration is
   unreadable, so either kind of mode read error refuses the call.
5. No other person wrote in the session: every author the server stamped on the
   rows the gateway holds (`shared_crew/attribution.py`) is one of the owner's
   principal ids (`owner_principal_ids`), and the chat's saved participants list
   names no one else. After a restart, or once an idle chat releases its older rows,
   the gateway holds the newest 500, so each check also reads that list. It survives
   a restart and counts the people its cap dropped, and the rewrite is refused when it
   names anyone besides the owner or cannot be read. One owner test reads the rows and
   the list: only the owner's principal ids are the owner, so a Tailscale login
   `dashboard.tailscale.allowed_logins` names is someone else unless it is one of them,
   also with the Shared Crew preview off, where `turn_sender.may_hold_teammates` lets
   it in as the owner. A row a channel server delivered
   carries no person's stamp and puts no one on that list, so this condition does not
   judge it: condition 6 refuses while a channel server delivers to the chat now, and
   earlier rows a colleague sent through a server that no longer delivers to it can
   stay (table 9.1).
6. No channel is linked to the chat, so nothing it answers is mirrored
   anywhere. When the route returns a rewrite, it records the unlinked audience
   its final admission judged, with no await since, so a channel linked before the
   reply publishes withholds that reply. A refused rewrite records none, so the
   Bot's own reply, which holds no rewrite, publishes as any reply does. The probe
   uses the channel-neutral accessors that `bot_chat_target` makes
   (`slack/bot_chat.py`), and it covers a Slack thread or a Discord
   conversation joined with `!bot` and a mirror to any other channel. A link made
   after that reply publishes can still seed the new thread with recent turns,
   the rewritten draft among them. No channel host delivers to the chat either.
   A channel server granted to the Bot, such as its own Slack app from the Bots
   page, or an entry bound by hand to the chat's session key, starts a turn in this
   chat for each message from a person its `allow_senders` lists
   (`channel_host/bot_grant.py`), and Bot Messaging starts one for each post in the
   Bot's home channel, the owner's with the owner's provenance
   (`bot_messaging_boot._deliver_home`). Neither writes a link the probe reads. So
   the route also refuses while a bot of any running channel host delivers to the
   chat, and one check answers that for every host (`delivered_chats.delivers_to`):
   the channel servers' host and Bot Messaging's host each answer from the specs
   their servers run, which name a bot before its shim starts and until the shim
   stops, so a grant an update has not recorded yet counts too. Bot Messaging's host
   answers by Bot: a Bot whose slug its spec holds is refused in every chat, as the
   home channel's posts follow the Bot's binding (`bot_messaging.open_home_session`),
   such as to the chat a memory upgrade moved it to, while the spec keeps the chat it
   read when it added the Bot. A channel server's keys fold as delivery folds them
   (`slot_key_for`, then the slot-key fold `_normalize_slot_key`), so a key that
   reaches the chat under another spelling, such as a typographic dash, counts too.
   The prompt gate checks it, so the admission, the check before the prompt frame
   and the check after the answer all refuse.
7. The turn is not temporary (`blocks_reads`), as a temporary turn already
   withholds the briefing layer. A live chat can turn temporary mid-turn, so the
   prompt gate checks this with the other conditions.

On a Shared Crew a teammate can open a Bot's chat (`api_member_thread` in
`dashboard/handlers/members_thread.py` admits one through `_teammate_admitted`),
and Shared Crew has no per-session write rules. Condition 4 is why the profile
stays off there.

### 5.5 Drafting under the owner's name

`restyle_as_owner` is a new tool on `kirocrew-mate`. It takes the draft (`text`,
at most 10,000 characters) and what it is (`kind`: `email`, `slack` or
`other`), and posts them to a new route,
`POST /api/member/self/writing-style/restyle`, which checks 5.4 first. These
refusals carry no profile text:

| Code | When |
|---|---|
| `writing_style_off` | the switch is off, or no profile is saved |
| `writing_style_shared` | the owner mark is absent, the Crew is shared, the mode cannot be read, or another person wrote in the session |
| `writing_style_linked` | a channel is linked to the chat, or a channel host delivers to it: a channel server, or Bot Messaging for the Bot's home channel |
| `writing_style_backend` | KAS and Claude Code are allowed; every other background backend is refused (5.3) |
| `writing_style_unavailable` | the key's last fresh conversation could not be started (5.3), or a KAS rewrite's record cleanup cannot run: its entry could not be written, or KAS is not the main backend whose sweep would delete it |
| `writing_style_private_turn` | a temporary turn |
| `writing_style_unsafe` | the draft trips `security.contains_injection()` |
| `writing_style_echo` | the answer repeats the profile or an example (below) |
| `writing_style_failed` | the rewrite turn failed or gave no usable answer |
| the route's existing codes | conditions 2 and 3 |

The rewrite is one `background_turn` on the background agent, which mounts no
tools, on the same stateless key with `fresh_conversation`, on KAS or Claude
Code only. The prompt is sent once, and a temporary backend error answers
`writing_style_failed` with a message that tells the owner to keep the draft and try
again. A turn that ends early (`max_tokens`, a refusal, a cancel, or a completion the
client synthesized after a stall) answers `writing_style_failed` too, so a partial
rewrite is never handed back as the draft.
On KAS, the released-session sweep retries the retired conversation's
delete until it succeeds. Each tick of that sweep acts only on the entries of the
main backend the live config names, so a KAS rewrite is refused with
`writing_style_unavailable` before the prompt unless that same config starts
background turns on KAS as the main backend: a policy that moved background turns
onto KAS from another one, a config naming another backend (a KAS session kept from
before a switch included) and an unreadable config all refuse. On Claude Code, the
session writes no transcript, runs no settings or plugin hook and exports no
telemetry. The
profile and the
examples go in as data, and so does the draft. The turn is asked to rewrite the
draft in the owner's style, to keep every fact, name, number, link and
recipient in it, to add none, and to return only the message.

Before the answer goes back, the gateway folds Unicode form, case and spaces in
the answer, the draft, the profile and each example, and refuses an answer that
holds any run of 40 characters from the profile or an example that the draft did
not already hold. Every example has at least 40 characters, so a full copy of one
that the draft did not hold is caught. The check stops a copy, not a paraphrase: a turn told to
disguise the text can still carry the gist of the owner's reviewed lines into
the owner's own chat. It can also refuse a correct rewrite that reuses a stock
phrase of 40 or more characters from an example. On any refusal the Bot keeps
its own draft.

The tool then returns only the rewritten text. The route applies
`platform.redact_via_context` to the draft and to the saved profile and example lines
before the rewrite turn, so the background provider gets no credential they held, and
to the answer after the post-answer admission check. The saved record keeps the
owner's own text. When platform redaction cannot run, or falls back to its baseline
because the active adapter failed, the route answers `writing_style_failed` and returns
no text, and nothing it could not redact is sent. The Bot's transcript holds the draft and the
answer, and the echo check keeps the profile's own text out of both. While the switch
is on, a profile is saved and the Crew is one person's, the Bot's desk carries one line
that names the tool and says to use it only for text the owner sends under their own
name. The line holds no profile text. A `writing_style_shared` refusal flags the Bot's
chat to read its member section again, so a Crew that became shared since costs one
refused call, and the next turn has no line. The Bot's own words around the draft keep its Soul and the reply style.

The draft leaves Kiro Crew as it does today: the owner copies it, or the Bot
calls a send tool the owner connected. The Gmail connection cannot send, or even
save a draft, under its read-only grant (the entry's `gotcha_copy`).

### 5.6 The draft card

RFC [#39060](https://github.com/kirodotdev/KiroCrew/pull/39060) proposes a draft
card before a listed send tool runs: the text is editable, with Send and Cancel.
The two fit without changing each other. A draft the Bot rewrote reaches the
card in the owner's style, and the card is where the owner reads and fixes it
before it goes. Nothing here changes who may press Send, the Send token or any
refusal.

If #39060 is accepted, Phase 3 adds **Rewrite in my style** under the card's
text box while the switch is on and a profile is saved. It runs the rewrite of
5.5 on the box's text through a route only the machine owner may call, with the
same checks on the answer, and puts the answer in the box for the owner to
edit. No agent takes part, so the card offers it even when the Bot did not call
the tool. An edit the owner makes on the card is not learned (section 11,
question 5).

### 5.7 Delete, Bot delete and export

- **Delete** in the section removes the record. Switching off keeps the
  profile, unused, until the owner deletes it or turns the switch on again.
- **Deleting a Bot** removes its record. A Bot's rules and goals records stay
  after a delete today ("The goal record itself stays, like the rules file
  beside it", `_remove_goal_check_ins` in
  `dashboard/agent_admin/crew_removal.py`), but this record holds text from the
  owner's private messages, so it does not outlive the Bot. As with the goal
  check-ins, a slug another live Bot still uses keeps its record
  (`_member_slug_is_claimed`), and so does a Bot list that load could not read
  whole (`slot_ownership.bot_rows_unreadable`: a config file it could not parse, or
  rows it discarded), which cannot show the slug unclaimed. The delete reports a
  record it keeps as kept, since the owner's routes cannot show it once the Bot is
  gone. A Save for the Bot left on the slug replaces it. That check and
  the delete share one hold of the record's write lock, so a save for a Bot that takes
  the slug meanwhile is never the record removed. The lock is per process: `kirocrew
  agent delete` holds its own, so a save the gateway makes between that command's check
  and its delete, for a Bot that took the slug meanwhile, is removed. Closing that needs
  a lock across processes, which Phase 1 leaves out, as for the cross-process row of 9.1.
- **A `.crewmate` export** never reads the record, as it never reads memory
  (`crewmate_bundle_export.py`: "Nothing private leaves").

## 6. How this differs from Memory Sources

Issue [#45301](https://github.com/kirodotdev/KiroCrew/issues/45301) asks for
memory to learn from the owner's Slack DMs and sent email on a schedule. Its
draft design, [#45376](https://github.com/kirodotdev/KiroCrew/pull/45376),
reads connector windows into the consolidation extractor. The two may read some
of the same mail, for different ends:

| | Memory Sources (#45301, #45376) | This RFC |
|---|---|---|
| What it learns | facts, lessons and episodes about the owner's work | how the owner writes, as one short profile |
| Whose words it reads | every conversation the owner is part of, other people's words included | only messages the owner sent, with quoted replies cut out |
| When it reads | on a schedule, from the gateway | only when the owner presses Learn now, from the gateway |
| Where the result lives | the memory store, as items with their source | one record per Bot that only the gateway reads, beside its Soul |
| Where it is used | memory recall and injection, in any turn | only to rewrite a draft the Bot hands over in its own chat with its owner |
| Consent | a record per source, confirmed after a dry run | a switch per Bot, and the owner's Save after each run |

Neither depends on the other, and they can land in either order. A style
profile is not kept as memory, because recall returns memory in any turn and
would carry the owner's words into the chats this RFC keeps them out of. If
Memory Sources lands, a later revision may read sent mail through a source's
dry-run contract.

## 7. Migration plan

Each phase is one pull request and can be dropped on its own. Each updates the
specs it touches in the same pull request: `context-management.md` (the desk
line), `memory-skills-hooks.md`, `connections.md` (the new use of the Gmail
grant) and the user guide `crew-members.md`.

**Phase 1: the record, the section and the rewrite.** The `member-writing-style`
kind, its owner routes, the Writing style section without Learn now, the
stateless background key, the `restyle_as_owner` tool, its route and its turn,
the desk line, the Bot delete step and the export exclusion. The new key joins
each place that names `CONSOLIDATE_KEY` or `_consolidate` by value: the reset
after a spec repair (`repair_lite_spec`), `platform/governance_profiles.py`,
`sel.py` and `messaging/link.py`. A hand-written profile works with every
source off. Phase 1 reads no message: its record holds `member`, `member_id`,
`slug`, `enabled`, `profile` and `examples`, and `sources`, `learned` and
`pending` arrive with Learn now. With nothing to learn yet, its switch reads
**Use my writing style**. A rewrite turn that fails, or answers nothing usable,
is refused with `writing_style_failed`. Exit criteria:

- A Bot with no record reads as off, and the tool answers `writing_style_off`.
- The owner routes refuse an app token as the Soul routes do, a Shared Crew
  teammate through the `members.writing_style` row, and a value outside a cap
  with 400.
- With a profile saved, the tool returns a rewritten draft in a dashboard turn
  the owner sent in the Bot's own chat.
- It runs no rewrite, each with its code, from a wake, a cron job's run, a
  `session_send`, a sub-agent result, a turn from a `!bot` Slack thread, a
  dashboard turn in a chat linked to a Slack thread and in one mirrored to
  another channel, a worker, a delegate, a temporary turn, a Shared Crew, a
  mode read that raises inside the check, a session where `others_wrote` is
  true. KAS and Claude Code run; every other background backend is refused,
  including Kiro CLI, OpenCode, Codex and Goose.
- A draft that trips `security.contains_injection()` is refused before the
  turn, and an answer that repeats 40 characters of the profile or of an
  example that the draft did not hold is refused.
- No built prompt of the Bot holds profile or example text, in any of those
  turns (asserted on the built prompts).
- After a rewrite on KAS (once its sweep has run) or Claude Code, no native
  record of the retired conversation remains, and the next turn on the key
  starts with no profile or draft text. When the fresh conversation
  cannot be started, the next call answers `writing_style_unavailable`.
- Deleting the Bot removes the record, and a new Bot of the same name reads
  none. The `.crewmate` export plan of a Bot with a profile holds none of its
  text, no snapshot component or data-home export carries
  `member-writing-style/`, and no profile or draft text reaches the gateway
  log.

**Phase 2: learning.** Learn now, its route, the Slack and Gmail reads, the
cleaning table, the extraction turn and the proposal in the section. Exit
criteria:

- The route refuses each case in 5.3 and starts nothing.
- With a fixture channel that holds the owner's rows and another person's, the
  other person's text never reaches the extraction prompt (asserted on the
  prompt).
- Gmail is read only while `owns("gmail")` and `holds_grant("gmail")` both
  hold. With one fixture per row of the cleaning table, Gmail's and Outlook's
  reply headers and a non-English one included, no quoted text reaches the
  prompt (asserted on the prompt).
- The extraction turn's agent mounts no tools (asserted on its spec). KAS and
  Claude Code run; every other backend is refused. After a run on either allowed
  backend, no native record of the retired conversation remains.
- Save stores the ticked examples only, Discard removes the proposal, a
  proposal still pending 7 days after its run is gone, and the record holds no
  sample text.
- Learn now fetches nothing until the owner confirms its step (asserted with a
  fake Slack client and a fake Gmail server that record each call), no Slack
  message older than 180 days reaches the prompt, and no sample text reaches
  the gateway log.
- On a real machine, with a test Slack channel tracked and a test Gmail account
  that holds synthetic sent mail, the proposal shows a profile and examples
  taken only from the owner's own lines.

**Phase 3: the draft card button.** Blocked on the acceptance of #39060 and its
Phase 1. Exit criteria: with a profile saved, the card shows **Rewrite in my
style** and puts the rewritten text in the box; with none, the card shows
nothing new.

## 8. Backward compatibility

Additive. While the switch is off, as it is on every Bot until its owner turns
it on, no prompt line, route answer, record or setting changes. Each Bot's
`kirocrew-mate` tool list gains `restyle_as_owner`, which answers
`writing_style_off` until then; another chat that lists it is refused
(`not_a_crewmate`), and a Bot's worker never mounts it. The list does not follow
the switch, because a pooled `kirocrew-mate` backend keeps each session's tool
policy for its life, so a mount changed mid-session would leave the tool hidden.
The one new desk line appears only while a Bot's switch is on, a profile is
saved and the Crew is one person's, and it rides on top of the 65,000-character essentials cap, so turning the
switch on never stops a Bot whose own text sits near the cap. The record is a
new file format on users' machines, which is one reason this goes RFC-first.
Taking the feature out later means deleting `member-records/member-writing-style/`,
which no other code reads.

## 9. Security considerations

### 9.1 One class: a copy of the owner's private text

The security findings of the design review were all one class: a copy of the
owner's private text (a sample, the profile or an example) reaching a reader
other than the owner. These are its sites, each with its control or its stated residual:

| Site | Control | Residual |
|---|---|---|
| The record, `member-records/member-writing-style/` | Hidden from every sandboxed process, behind routes only the machine owner may call (5.1) | None |
| A change card's parameters in `change_cards.json`, which agents can read | No card carries the text: the proposal waits in the record and shows in the editor (5.3) | None |
| The editor's Writing style section, in a browser where another person can sign in | The section shows the record and a draft only after a read that the machine owner's session answered. A sign-in in the same tab, or a caller-change announcement from another dashboard tab, restarts that read and hides both until it answers (the dashboard client's `CALLER_CHANGED_EVENT`, which a pane with no cross-tab channel gets too), a refusal drops the draft and the last write's outcome, and neither the read nor the last write keeps a copy once the section closes: closing it cancels a read still out, so a reopened section reads again (5.2). This site cannot be narrowed out, because the owner must see the record to edit it | A `?token=` sign-in on a page that loads no dashboard announces nothing, so an open section keeps the owner's text on screen until it reads again |
| The Bot's conversation and chat transcript | The gateway places no sample or profile there, and the Bot gets only the rewritten draft (5.5) | What the rewrite's answer carries, next row |
| The rewrite's answer | The draft is screened first, and an answer that copies 40 characters of the profile or an example the draft did not hold is refused (5.5) | A paraphrase can carry the gist into the owner's own chat. A correct rewrite that reuses a stock phrase is refused too |
| A writing-style record changed by another process after admission | The post-answer record read sees the changed record and withholds the answer | The in-process revision does not move. The prompt gate can send the admitted profile before the post-answer read catches the change, and that send cannot be undone |
| The background conversation | A stateless key of its own and a fresh conversation for each turn. On KAS, the gateway writes a delayed retirement entry, synced to disk with its folder and the data home every time, plus the parent of each folder it creates, before the prompt and puts the retired record in `released_sessions`, whose sweep retries deletion until it succeeds; unless the live config starts background turns on KAS as the main backend, whose sweep alone acts on KAS entries, a KAS rewrite is refused before the prompt. On Claude Code the session keeps no record (`persistSession: false`), because Crew's docs tell agents to read past sessions in `~/.claude/projects/`. A conversation that cannot be emptied refuses further turns (5.3) | On KAS the record exists for the turn and until its sweep succeeds. After a crash, a gateway restarted on another background backend keeps the KAS entry until KAS is selected again, because `released_sessions` sweeps only the selected backend's entries. A main backend switched live after that check and before the next tick (60 to 300 seconds) does the same with no crash: the next ticks serve the new backend. Claude Code writes none |
| An in-place swap on a persistent provider | KAS uses the same retried retirement; Claude Code writes no transcript | None beyond the row above |
| A hook or a telemetry export the background harness runs on the prompt | On Claude Code the session's settings set `disableAllHooks`, as a Side Chat's do, so no hook from the user, project or local settings or from a plugin is handed the prompt, and `CLAUDE_CODE_ENABLE_TELEMETRY=0` and `ENABLE_BETA_TRACING_DETAILED=0` ride both env tiers, as the auto-memory switch does, so no telemetry exports its text. On KAS the gateway does not announce the hook channel, so an `executeHook` request is answered `-32601`, and the background agent's spec carries no hook | The managed tier, which the machine's administrator sets: its hooks still run and its `env` can turn telemetry back on, because only managed settings outrank the session's own settings |
| The allowed set is KAS and Claude Code. Every other harness lacks retried record deletion or transcript suppression, runs tools whatever the spec says, or both (Kiro CLI, OpenCode, Goose, DeepSeek, Pi, Strands, Codex) | Both turns check `ACP_BACKENDS_WRITING_STYLE` before they start (5.3) | None; section 11, question 10 |
| A channel mirror of the Bot's chat: `!bot` on Slack or Discord, or a mirror to another channel | No rewrite while `get_mirror_link` names a link (5.4, condition 6) | A link made later can seed the thread with recent turns, the rewritten draft among them. The prompt gate releases the session map's lock before the prompt frame is written, so a link that the dashboard's mirror writer commits from its worker thread in between (`chat_mirror._claim_binding`) does not stop that prompt. The checks after the answer withhold the text, and the prompt reaches only the background provider, as on an unlinked chat |
| A channel host that delivers to the Bot's own chat: a channel server, such as its own Slack app from the Bots page or an entry bound by hand to the chat's session key, starts a turn there for a message from a person its `allow_senders` lists, and Bot Messaging starts one for each post in the Bot's home channel, with no link the mirror probe reads | No rewrite while a bot of any running channel host delivers to the chat (`delivered_chats.delivers_to`, one check for both hosts, from the specs their servers run, so a grant an update has not recorded yet counts too, with both keys folded as delivery folds them), at admission, before the prompt frame and after the answer (5.4, condition 6) | A bot a host starts delivering to the chat after the last check finds the rewritten draft there, as a link made later does |
| A colleague's earlier rows in the Bot's chat, sent through a channel server that no longer delivers to it | Condition 5 judges the authors the server stamped, and those rows carry none; while no server delivers to the chat, only the owner reaches it (5.4, conditions 5 and 6) | A server that delivers to the chat again refuses every rewrite again, and the drafts rewritten meanwhile are the residual the row above names |
| A wake, a cron turn, a channel turn or a steered turn in the Bot's chat | No rewrite outside a dashboard turn the owner sent (5.4, condition 3) | None |
| A Shared Crew teammate | Off on a Shared Crew, with the mode read fail-closed, and in a session another person wrote in (5.4, conditions 4 and 5) | Condition 5 judges the newest 500 rows the gateway holds and the chat's saved participants list, which still names a teammate whose rows are older, with one owner test: a list that names anyone besides the owner's principal ids, a Tailscale login the config allows included, or cannot be read refuses. The list is a display record an agent can edit, so it only withholds: a name an agent erased from it is not seen. Condition 4 keeps every teammate out while a rewrite runs, and a teammate let in later reads the Bot's thread either way |
| Other people's words quoted in sent mail | The cleaning table cuts them in code before any model sees the text (5.3) | A header form the table does not know lets quoted text through. The owner sees each example before Save |
| Text an HTML-only body hid | Only `plaintextBody` is read, and the injection screen and a turn with no tools hold (5.3) | `PLAIN_TEXT` can turn hidden HTML text into plain text |
| The model provider | The route redacts credentials from the draft and the saved profile and example lines before the rewrite turn (5.5); nothing beyond the provider's own terms otherwise | The samples, and the redacted profile, example lines and draft, go to it in background turns, as consolidation sends chat transcripts today |
| A `.crewmate` export, a Bot delete | The export never reads the record, and a Bot delete removes it (5.7) | A slug another live Bot uses, or a Bot list read in part, keeps the record, and the delete reports it kept |

A new site of this class is narrowed out of the first phases, as the row for
other harnesses is, rather than met with a new mechanism.

### 9.2 Consent, input and audit

- **Consent.** The switch, the sources, the profile and any proposal live in a
  record no sandboxed process can read or write, behind routes only the machine
  owner may call. Learning starts only from the owner's press. No agent tool,
  change card kind or CLI command can start a run or write a profile.
- **Untrusted input.** Samples reach only a turn that mounts no tools, framed as
  data, so a planted instruction can at most shape the proposal, which the owner
  reads before Save, and a sample that trips `security.contains_injection()` is
  dropped. The profile and the example lines are the owner's own text: no screen
  reads them, and the rewrite turn gets them fenced as data. The rewrite turn
  mounts no tools either, its draft is screened first (`writing_style_unsafe`),
  and its answer passes the echo check.
- **The Gmail grant.** With the `crew_oauth` Feature Preview on, the gateway
  uses the owner's Gmail grant for this read only after the owner's press,
  under `gmail.readonly`, and audits each call. Without it, Gmail is not
  offered.
- **What stays.** The record keeps one text of at most 2,000 characters, at
  most 3 examples, any proposal, a time and two counts.
- **Audit.** Each run, save, edit, delete and rewrite is a SEL row with the
  Bot's slug, the outcome and the counts, never the text.

### 9.3 Privacy review

This section answers the three questions a privacy review asks of this design.
Where the design did not settle an answer, it takes the narrowest one and marks
it "for the privacy review". Sections 5.1 to 5.3 and the exit criteria in
section 7 follow those answers.

What leaves the machine: at Learn now, the cleaned samples of one run go to the
model provider of the background agent, in one turn with no tools. At each
rewrite, the profile, the examples and the draft go the same way. That is the
provider consolidation already sends chat transcripts to. Kiro Crew keeps no
copy beyond what 9.3.2 lists, and the provider keeps what its own terms say.
The confirm step of 9.3.3 says this before each read.

#### 9.3.1 What is read, and how far back

| | Slack | Gmail, only while Kiro Crew owns its sign-in |
|---|---|---|
| Fetched | the timeline of up to 3 tracked channels the owner picked, through the gateway's own Slack client | messages labeled `SENT` (`in:sent`) |
| How far back, per run | the newest 100 messages no bot posted in each channel, from the last 180 days (for the privacy review) | at most 20 messages, from the last 180 days |
| Kept for the run | the owner's own rows | each message's `plaintextBody`, after code cuts quoted replies, forwarded parts and signatures (5.3, step 3) |
| Dropped in memory, before any model sees it | every other person's rows, as `api_slack_history` drops them | the subject, the recipients and every other field |
| Never fetched | DMs (the gateway holds no user token), replies inside threads, untracked channels | the inbox, drafts and every other label, and attachment content |

A run starts only from the owner's confirm in 9.3.3, never on a schedule.

#### 9.3.2 What is kept on disk, where, and for how long

| What | Where | How long |
|---|---|---|
| Raw messages and cleaned samples | nowhere on disk that Kiro Crew writes: the gateway's memory | the run |
| The background conversation that holds the samples, or the profile and a draft | KAS's session store; none on Claude Code, whose session runs with `persistSession: false` | the turn, then until KAS's record sweep succeeds; a rewrite's entry is synced to disk before its prompt, so a crash or a power loss leaves its record in that sweep, while a crash before a learning run's retirement leaves that record to the harness's own cleanup (5.3) |
| The saved profile and its examples | `<data home>/member-records/member-writing-style/<slug>.json` | until the owner edits or deletes it, deletes the Bot, or saves a later run's proposal; switching the feature off keeps it, unused |
| A proposal not saved yet | the same record | until Save, Discard or the next Learn now, and at most 7 days after its run (for the privacy review) |
| The time of the last run and two counts | the same record | as long as the record |
| Audit rows | the SEL | the SEL's own retention; each row holds the Bot's slug, the outcome and the counts, never text |

The profile is derived style notes of at most 2,000 characters. The examples
are the only verbatim text kept: at most 3 lines the owner wrote, 40 to 280
characters each, with names, numbers and links replaced by placeholders, and
the owner sees each one before Save. No message id, sender, subject or
recipient is kept. The record's folders are restricted to the owner's OS
account (`restrict_dir_to_owner`, in the member-record writer of
`members_parts/prompt_layers.py`) and hidden from every sandboxed process
(`_CREW_HIDDEN_LEAVES`). `member-records/` is in no snapshot component
(`COMPONENTS` in `snapshot_components.py`), so a backup does not copy the
record, and a test keeps it out of backups and data-home exports (for the
privacy review). The gateway log gets counts and outcomes only, never sample,
profile or draft text (for the privacy review).

#### 9.3.3 The consent step before the first read

Settled in 5.1 and 5.2:

- The switch is per Bot and off by default.
- Only the machine owner can turn it on, pick a source or start a run (an
  `OWNER_RULES` row, as `members.writing_style` holds the owner routes). A Shared
  Crew teammate cannot, and on a Shared Crew the switch cannot be turned on.
- Every source starts unticked. Gmail can be ticked only while Kiro Crew owns
  its sign-in.
- No agent tool, change card or CLI command can start a run, and a proposal is
  used only after the owner's Save.

For the privacy review: Learn now opens a confirm step first, on every run, not
only the first. The step reads nothing. It lists each picked channel with "your
own messages, the newest 100, from the last 180 days", and, when Gmail is
ticked, "your sent mail, at most 20 messages from the last 180 days, message
text only". It says that this text goes to the model provider of the background
agent, in one turn with no tools, and that only a profile and at most 3 example
lines are kept, after Save. The run starts only when the owner presses **Read
and propose**. The step lists limits rather than counts, because a count would
need a read before consent.

## 10. Alternatives considered

- **A profile block at the Bot's desk.** A desk conversation can be joined from
  Slack with `!bot`, and a copy in a conversation's history outlives a
  switch-off, a Delete or the Crew becoming shared. The rewrite keeps the
  profile out of every conversation instead.
- **A tool that returns the profile to the Bot.** It has the same history
  problem.
- **Learning in the Bot's own chat**, with the Bot reading through its own
  tools. Each tool result lands in the chat's transcript, which sandboxed code
  can read; a card's parameters land in `change_cards.json`, which is visible to
  the agent too (`dashboard/change_cards.py`); and planted text in a quoted
  reply would reach a turn that holds all the Bot's tools.
- **The extraction and the rewrite on the shared `_bg` key.** There
  `fresh_conversation` applies only on a backend that swaps conversations in
  place, so samples could stay in a conversation that later jobs reuse.
- **A Memory Sources output kind.** Memory Sources reads other people's words
  by design, runs unattended, and writes items that recall returns in any turn.
- **A third manual anchor in the Bot's memory store**
  (`memory/writing-style.md`), or a `pref.*` fact. Both reach every turn on the
  Bot's store.
- **The Soul.** It is the Bot's own voice. With its switch on the Bot itself
  would talk like the owner, and the Soul rides delegates and ordinary chats.
- **The owner's own Slack connection** (slug `slack` in
  `connections/registry.json`, whose user scopes reach DMs). It returns other
  people's messages. Section 11, question 4.
- **Learning on a schedule.** An unattended read of private mail needs a
  consent model of its own, as #45376 designs.

## 11. Open questions

Each names the default this document takes if a maintainer does not rule
otherwise.

1. **Gmail without the Crew-owned sign-in.** By default the harness holds the
   Gmail grant, and the gateway cannot call the server. Options: wait for the
   Crew-owned sign-in to leave preview; a background turn on a service agent
   that mounts only `search_threads` and `get_message`, if a probe shows such an
   agent can use the owner's grant; or a read in the Bot's own chat, with the
   costs section 10 names. Default: Gmail is offered only while Kiro Crew owns
   the sign-in.
2. **One profile per Bot or per owner.** One per Bot lets a Bot that writes
   email keep an email profile. One per owner saves learning twice. Default: per
   Bot.
3. **Shared Crews.** Default: off on a Shared Crew, until Shared Crew has
   per-session write rules.
4. **Slack DMs.** They are reachable only through the owner's own Slack
   connection, whose results carry other people's messages. Default: not in
   this design.
5. **Learning from draft-card edits.** An edit the owner makes on a #39060 card
   shows what the profile missed. Default: not learned. The owner refreshes the
   profile with Learn now.
6. **A Feature Preview.** Default: none, because each Bot's switch is off by
   default.
7. **A governance scope**, such as `capabilities.writing_style`. Default: none.
   Each read keeps its own gates, and `capabilities.memory_writes` stops a run.
8. **Rewrites outside the owner's dashboard turns**, such as a Slack DM the
   owner sends the Bot, or a Heartbeat wake that prepares a draft for the owner
   to read later. Default: refused (5.4).
9. **Examples in the rewrite.** They help the rewrite match the owner's voice,
   and the echo check keeps their text out of its answer. Leaving them out of
   the rewrite would remove even a paraphrase of them. Default: they go in.
10. **Other background harnesses.** KAS and Claude Code are the allowed set.
    Kiro CLI and OpenCode honor a spec with no tools, but their retired-record
    deletion can fail with nothing to retry it. Goose, DeepSeek, Pi and Strands
    honor the ban but have no record deletion by id, and Codex runs tools from
    its own configuration. Default: every other backend is refused
    (`writing_style_backend`) until another harness has retried record deletion
    or transcript suppression and honors the ban.

## 12. Acceptance

Phase 1 is accepted. Bolin Chen (bolichen97, maintainer) recorded it on
2026-12-30 in [the decision](../decisions/2026-12-30-a-bot-may-rewrite-a-draft-in-its-owners-saved-writing-style-with-no-card.md).
Phases 2 and 3 are not accepted. A maintainer records the decision for each
here, with the date and a link, before that phase starts.
