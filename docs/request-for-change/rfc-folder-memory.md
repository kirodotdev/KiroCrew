---
title: Folder memory -- a sidebar folder can have its own memory store
summary: "A sidebar folder sets the memory of its new chats: Global memory (as today), this folder plus Global, or this folder only, to keep one project's memory apart from another's. It covers dashboard chats the host owner creates without a Bot, and their subagents unless a call names a Bot; both folder choices are only proposed, as an off-by-default preview that starts with the folder-only one."
status: draft
author: alijahnas (drafted with an agent session)
created: 2026-12-28
last-audited: 2026-12-29
audited-at: cf079fae
doc-pr: 62192
implementation-prs: []
tracking-issues: [20914]
supersedes: []
superseded-by: []
---

# RFC: Folder memory

**Status:** draft. Nothing in this document is in the product. A local prototype, not meant for
merging, tested the basic path of "This folder only". In its tests, a fact saved in one folder's
store was not found in another's, and a template switch kept the folder's store. A run in the
dashboard with a real model gave the same results: another chat in the folder recalled the fact, a
chat in a second folder and an unfiled chat did not. The prototype also found cases where a chat
still reached Global, and this document was changed to close them. Not built, among others: the
copy of Global rules, the Memory page, the fix for schedule cards, the switch for Claude Code's
own memory, the question about subfolders on deletion, and the wider command-line rule. Not
tested: a worker chat opened from a folder chat, a gateway restart in the dashboard run, a full
restart with an incognito chat, a shared Crew. "This folder, plus Global" was only measured, with
invented data and without the real embedder. The record in 5.2 comes from what the prototype
showed and was not built. Claims about today's code were checked at `cf079fae`.

## 1. Summary

A person can give a sidebar folder its own memory. New chats in that folder,
and the subagents they start, read and write the folder's memory instead of
writing to Global memory. The folder has three choices:

| Choice | A new chat reads | A new chat writes |
|---|---|---|
| **Global memory** (today) | Global | Global |
| **This folder, plus Global** (`layered`) | the folder's memory, then Global | the folder's memory |
| **This folder only** (`folder`) | the folder's memory | the folder's memory |

A subfolder uses its parent's choice until it makes its own. A chat that runs a
Bot keeps the Bot's memory. The feature is off by default, behind a preview.

It reuses named memory stores and the store binding ordinary chats already have. Three
assumptions in today's code must change first, above all that a store other than Global belongs
to a Bot (5.2). "This folder only" then ships first, because it needs no new recall logic.

Words used below:

- **Store:** one separate memory, with its own database. *Version 2* stores each belong to one
  Bot. *Version 1* stores do not record an owner.
- **Execution record:** what a chat saves about itself, its store included.
- **Consolidation:** the background step that turns a chat's messages into saved memories.
- **Worker chat:** a chat that another chat's agent opened.
- **Change card:** a change an agent proposes and the person applies with a click.

## 2. Motivation

### Today

Memory follows who is working, not what the work is:

- Ordinary dashboard chats opened on a template share Global memory, with facts about
  every project.
- A chat that runs a Bot uses that Bot's own store
  (`execution_context.resolve_member_execution`).
- A folder already carries a project directory, a default agent, a default
  prompt and steering directories (`chat_folders_records.create_folder_record`).
  It carries no memory setting.

### Problems

1. **Projects bleed into each other.** Preferences and facts from one project
   reach chats about another, and use up part of their context budget.
2. **The workaround has a cost.** Making a Bot the folder's default agent does
   separate the memory. But the memory then follows the Bot: picking another
   agent in the same folder loses it. The person must also create and maintain
   a Bot for every project, when all they wanted was separate memory.
3. **An ordinary chat cannot keep a project's facts out of Global.** A
   [comment on #20914](https://github.com/kirodotdev/KiroCrew/issues/20914#issuecomment-8096959702)
   asks for this, with an acceptance test. Section 6 adopts its isolation, failure and
   move checks. Section 5.2 says where this RFC differs from that comment.

## 3. Goals

- One setting on a folder decides which memory its new chats use.
- The memory stays the same when the person changes the model or picks another
  custom agent.
- A person can always see which memory a chat uses.
- A folder's memory that cannot be opened is reported. It never silently
  becomes Global.

## 4. Non-goals

- **A confidentiality boundary.** This separates what is recalled and learned.
  It does not restrict files, or searches of past transcripts.
- **The log of dashboard changes.** Applying a change card or saving a setting can still
  add a line to Global history, and `diagnose_settings` can still read those lines from a
  folder chat. Both keep today's policy, Temporary mode included. Automatic learning
  writes go to the folder's store.
- **Changing what a Bot remembers.** A Bot working in a folder does not read the
  folder's memory. #20914 asks for memory that applies whichever agent works, Bots
  included, so this RFC answers it for chats without a Bot only. Giving a Bot a
  second memory to read is a separate decision, better made once people have used
  this one.
- **Moving or copying existing facts** into a folder's memory automatically.
- **Syncing a folder's memory** between computers.
- **Reference documents and instructions.** This RFC covers what Kiro Crew
  learns from chats, not files a person attaches to a folder. See section 9. The
  knowledge library is unchanged: a folder chat searches the Global library, and a
  document its agent adds (off by default) goes there.
- **Projects.** See section 9.

## 5. Design

### 5.1 The setting

A folder record gains one optional field:

```json
"memory": { "mode": "folder", "store": "folder-3f9c…" }
```

- `mode` is `global`, `layered` or `folder`. No field means "use the parent's
  choice"; at the top level that is `global`.
- The nearest folder that sets a mode wins, the same walk
  `default_session_folder.nearest_default_agent` does for the default agent. A
  subfolder that inherits uses its parent's store. It does not get a new one.
- The gateway creates the store and picks its name when the person first
  chooses `layered` or `folder`. A request can never name a store, so a folder
  cannot be pointed at a Bot's private memory.
- Going back to `global`, or to "Same as parent", keeps the store, and the folder's record (5.2)
  still names it. Choosing `folder` again reuses the store the folder owns.
- A setting can also name a store another folder owns, after a deletion (5.7). It then reads "Uses
  *Website* memory (shared)", with an action **Start a separate memory**.
- When the folder tree cannot be read, a new chat in a folder is refused. It does not
  start on Global. Rows left in the cache from an earlier read do not count as read.
- Two existing lists must learn about the field: `_KEEP_FIELDS` in
  `dashboard/chat_folder_cleanup.py`, or an empty folder whose only setting is its memory
  is cleaned up; and `RELAYED_FOLDER_FIELDS_REFUSED` in `dashboard/instance_pane_marker.py`,
  or a dashboard relayed from a connected computer could set it.

### 5.2 The store

The folder's store is a named store of memory version 1, declared in
`memory_stores`. Named V1 stores have no owner, and
`memory_stores.require_memory_store` already accepts them for a chat with no Bot.

A version 2 store does not fit today: `require_memory_store` demands exactly one
owning Bot. Allowing a folder as an owner would change a persisted identity
contract, so this RFC leaves it to open question 1.

**Telling a folder's store from a Bot's.** Several checks take any store other than
Global to be a Bot's own, because until now only Bots had one. The known ones:

| Where | What it would do to a folder chat today |
|---|---|
| `execution_context.is_bot_own_execution`, used by `slot_ownership`, `messaging_api/spawn.py`, `cron_service/identity.py` and `cron_fire.py` | treat it as a Bot's chat, which an app may not act on, start runs from or schedule into |
| `execution_context.is_same_bot` | treat two chats of one folder as the same Bot |
| `_emit_member_slot_transitions` in `state_parts/slots_frame.py` | queue Bot events for the chats it opens, with no Bot to log them under, and try them again on every sidebar update |
| `_private_caller_refusal`, `private_chat_route_refusal` and `WorkflowSessionPort._scope_fence` | refuse its session, folder and tag tools with `member_scope_denied`, so it could not open a worker chat |
| `private_owner_surface_refusal` and `_member_own_job_guard` | refuse it past-chat search and other owner pages, and limit it to scheduled jobs it created |
| the caller check in `handlers/mediated_secrets.py` | the reverse: let it pass a step meant for Bots, because it has a store of its own |
| `open_after_goal` in `dashboard/ready_worker.py` and the fallback-folder check in `handlers/workflows.py` | prepare no worker for it, and refuse a folder for its saved workflows |
| `memory_binding_refusal` in `slack/channel_crew.py` | rightly keep the store, but say that it "belongs to Bot …" |

**One record per folder store.** The gateway writes a small file inside the store's own directory
under `memory_stores/`, where agent file tools cannot write. It holds the folder that owns the
store, that folder's last name, and whether setup is complete. It stays when the folder changes
its choice or is deleted, and travels with every export and snapshot that carries
`memory_stores/`. One helper reads it to answer "whose store is this: nobody's, a Bot's or a
folder's", and the checks above ask the helper. A named store without a record keeps today's
meaning, because older Bots use such stores.

The prototype kept the owner in the store's `memory_stores` entry in the configuration instead.
From reading the code, an older version that saves the configuration drops fields it does not
know. In a test with the owner removed, one agent switch put the chat on Global for good. The
prototype did not test an older version itself.

The name is the second sign: `folder-` and 32 hexadecimal digits. A store with such a name and no
readable record is refused wherever it is used, and is never replaced by Global. The Memory page
lists it, also when a restored backup brought its directory without its declaration, and the
host's owner can attach it to a folder again or say that it is not a folder's. A hand-named
`folder-notes` is not affected. Today's rules also accept a hand-made name with 32 hexadecimal
digits, so the first start of the version that adds this check gives each store already declared
under such a name, and that has no record, one that says it is not a folder's. This covers only
stores declared before the upgrade: a declaration that a restore brings in, without its record, is
refused as above. An existing record is never changed. A Bot cannot be configured to use a
folder's store.

Some agent harnesses hide `memory_stores/` from the processes they start. The gateway therefore
answers questions about the record. A process that cannot ask it goes by the store's name in the
configuration, and never takes a hidden directory to mean "no folder store".

**Creating it.** The record comes first, then the declaration in `memory_stores`, the database,
"setup complete", and the folder's setting last. Until setup is complete, nothing can use the
store, so an interrupted creation can always be finished safely.

**The opposite assumption: only version 2 is private.** Automatic skills are shared by
every chat, so `history_consolidation_pass.py` does not derive any from a V2 store. A
folder's V1 store would pass that check, and a skill drawn from its chats could reach
every other chat. That feature is off by default, but the check must cover folder
stores too, through the same helper.

**A third assumption: no Bot means Global.** Some code uses a chat's store only when the
chat has a `member_id`. For a folder chat, `_extract_lesson` in
`taskrunner_parts/run_reporting.py` would write the lesson of a failed task to Global,
and `start_definition` in `workflows/service.py` would refuse a saved task plan. In
`taskrunner_parts/run_scope.py`, `_bound_history_key` would share one history between
runs of the same plan from Global and from the folder, and the second would be refused.
`register_hook` in `mcp_tools/control.py` adds the store to a webhook's id only for a Bot, so
a folder chat and a Global chat that pick the same id would collide.
For a folder's store, all must use the store on the execution record. An older Bot on a
named V1 store keeps today's routing.

**What a folder chat may do.** It is the person's own chat, with no Bot identity to
confine. It therefore keeps the session, folder, tag, search and schedule tools of a
chat on Global. It still cannot send memories to a Bot (`memory_send_params`). Those
tools can carry text into another chat when asked to; what is separated is memory. This
is a change to an authorization check, so open question 4 puts it to maintainers.

**Failing when the store is broken.** A missing store, or one whose database cannot
be opened by the check in `require_memory_store`, already raises an error, and the turn
fails. But when the vector store of a V1 store
cannot be prepared later, `ContextBuilder.ensure_store` logs a warning and returns nothing, and
its callers go on. A chat answers from the Markdown files alone, lesson tools do the same, and
consolidation marks its messages as learned although part of the result was not saved. Global is
still not used, but the loss is silent. For a folder's store `ensure_store` must raise.

The rule is the same wherever a folder's store is used: chat turns, subagents,
scheduled jobs, workflow workers and the memory and lesson tools all stop with an
error that names the memory. Callers that swallow that error need their own change:
`context.prepare_store_vectors`, `WorkflowScope.prompt` and the preparation of subagents. So do
scheduled turns, which may never prepare the store. Consolidation leaves the messages pending
and tries again.

**A call that loses its chat.** Today a call that carries no chat, or a chat with no
execution record, is mostly answered from Global (`member_request_scope`). `memory_recall` asks
for the chat's key, but `learn_list` and `register_hook` do not. A binding the gateway can verify
always comes first: the chat's record, or what the scheduler or a channel's Bot setting says.
Without one, nothing changes while no folder store has ever existed. Once one has, even if its
folder or its memory was deleted since, or when that cannot be determined:

| Caller without a verified binding | Rule |
|---|---|
| A dashboard chat, a subagent, a task or workflow run, a webhook | refused, because it should have one |
| A channel thread, verified as one with no Bot | Global, as today |
| A job the scheduler can show to be older than recorded stores | Global, as today |
| The fixed `dashboard:ui` key, which the person's own terminal uses with an external provider | Global, as today, only when the gateway confirms that the call comes from the person's dashboard or from a process outside the agent sandbox (`token_auth_sessionless.py` checks this on Linux and macOS). The key alone proves nothing: otherwise refused. Without an active agent sandbox, always so on Windows, the check cannot tell an agent's process from the person's terminal: see open question 5 |
| No chat key at all | refused. Some installs give their tools no key, so on those the lesson tools stop working once a folder has had its own memory. The setting's dialog says so |

A folder chat's record must therefore exist before its first tool call.

**The command line.** From an agent's shell, `kirocrew learn` and most `kirocrew memory` actions
open Global today. Some accept another store by name, and the backup actions can cover all of
them. Once a folder store has existed, an agent's shell stays within the memory of the chat it
belongs to, and the chat is resolved before an external provider is chosen. A shell that cannot
name its chat is refused. From a person's own terminal nothing changes, except possibly with an
external provider on a computer without an active agent sandbox: see open question 5.

**A missing database.** A V1 store whose directory exists but whose `memory.db` is gone passes
today's check, and a new, empty database is made. For a folder's store the record decides:

| The record says | `memory.db` is missing |
|---|---|
| setup not complete | creation was interrupted: finish it |
| setup complete | the memory is lost: refuse, and tell the person. Starting an empty one is a separate, explicit action |

The check sits in `require_memory_store`. Paths that skip it need it too: the route that serves
the Markdown files (`_shared_memory_stores.py`) and the capture of a webhook's or a job's store,
which reads the execution record without opening the memory.

This differs from the comment on #20914 described in section 2, which asks to bind a folder to an
*existing* Memory V2 store. A V2 store needs exactly one live Bot owner to be used in a chat, so
that would let a folder's chats write into a Bot's private memory. Here the folder always gets a
new store of its own.

### 5.3 Which memory a chat uses

This is decided when a person creates the chat, and written to its execution record
(`ExecutionContext.store`). It changes later only while the chat is still empty, in the cases
named below and in 5.4:

1. The chat runs a Bot: the Bot's store. The folder's setting does not apply.
2. Otherwise, the folder's effective mode decides.
3. An unfiled chat uses Global.

On a shared Crew the setting applies to the host owner's chats only. A teammate's chat in the
folder keeps the memory it uses today, and its header says so. A teammate cannot continue a chat on
a folder's store.

Incognito and temporary chats keep their current rules on top of this. An incognito chat's record
lives in memory only, and its saved tab leaves the store's name out on purpose. The tab gains one
flag, "used a folder's memory", without the name. After a restart, only chats with that flag are
refused. The others reopen as today.

**Switching agent.** Today a switch in the dashboard takes the store from the newly
selected agent (`dashboard/chat_api/agent_switch.py`), and a custom agent resolves to
Global (`config/loader_agents.py`). A folder chat would silently fall back to
Global. The switch must keep the folder's store instead. The place for that rule is
`session_agent_selection.record_agent_selection`, which also covers opening an existing named
chat again. Opening by name writes a binding earlier too (`chat_persistence_parts/member_store.py`),
so the rule must be judged before either write. The open chat's own copy of the store must be
taken from the record, or the next turn stops because the two disagree.

Switching to a Bot with private memory once the chat has messages is already refused, and stays
so. A chat on a folder's store with saved messages also refuses a Bot that uses Global or an older
named store. An empty one accepts it only if it may follow its folder (5.4). When the person goes
back to a template, the same test is made again, under the same lock: if the chat may still follow
its folder, the folder's setting is read again. Otherwise it keeps the memory it has.

**A dashboard relayed from a connected computer.** A chat a person creates in a folder that way
binds like any other, or is refused. It never starts on Global in silence.

**Subagents and worker chats** take the store of the chat that started them, as
Bot chats do today (`resolve_spawn_execution`, `session_create`), once the checks in 5.2
let a folder chat open one. This holds even when
an agent files the worker in a folder with other memory, so an agent cannot pick a
memory by picking a folder. The exception is a call that names a Bot: that work runs
on the Bot's store, as today. From a chat on a folder's store, naming a Bot that uses
Global is refused, because it would carry the folder's work into Global.

**Apps** that create a chat in a folder keep the memory they use today, for the
same reason.

**Scheduled jobs** keep the store of the chat that created them (`cron_capture_execution`). Filing
a job's chat in a folder does not change it. A job that names a Bot follows the rule for
subagents. A schedule card (`schedule.create`) that a person approves creates its job without
naming the chat that proposed it, so the job gets Global today. The card must keep the store of
the chat that proposed it, taken when it is proposed, and the job uses that store. If it is no
longer available, the approval is refused. An approved update to a schedule runs in the job's
existing store, which may be Global. A job can also deliver its result into an open chat. Today
that is allowed when both have the same `member_id` (`handlers/cron_jobs.py`, `cron_inject.py`),
and a folder chat has none, so a result from folder A could enter a chat on Global or on folder B.
Both checks, when the job is saved and when it delivers, must also compare the stores. One
difference is allowed: a Global job that a person points at a folder chat, because the person
chose that.

**Chats from Slack, Telegram and other channels** keep the memory they use today, even
when they are filed in a folder. The setting covers chats a person creates in the
dashboard. Extending it to channels is a later step.

**Forks** keep their source's store, as today (`chat_fork.py`). **Task runs and saved
workflows** started from a folder chat use its store, once 5.2 is fixed.

**External memory providers.** A folder's store uses the built-in memory in phase 1, and is
declared with the existing `provider_mode: "builtin"`. A provider that replaces or adds to it is
not consulted for these chats.

**Claude Code's auto-memory** belongs to the project directory, not to the chat, so two
folders that share a directory would share it. It is turned off for a chat on a folder's
store, resumed chats and processes started in advance included.

**Welcome suggestions** are built from Global preferences, projects and history on
purpose (`suggestions.py`), and an empty chat asks for them when it opens
(`WelcomeView.tsx`). An empty chat on a folder's store neither requests nor shows them, and the
tips shown inside a chat (`tips.py`) do not use Global memory there.
Elsewhere they still draw on recent chats, folder
chats included.

**Kiro's own memory**, which an opt-in setting lets a personal chat recall, is not used
in "This folder only". Bots are already kept from it (`_personal_execution` in
`session_allocation_parts/memory_policy.py`).

### 5.4 Moving a chat

A chat that has messages keeps its memory when it moves. Its history was already learned into one
store, and changing store halfway would split it. An empty chat without a Bot, created directly by
a person with New chat in the dashboard, takes the new folder's memory when a person moves it, as
long as no work was started from it. Bot chats, forks, worker chats and chats opened by jobs, apps
or channels keep their memory even when empty. Nothing on the chat records today that it started
work, so it gains a mark as soon as something takes over its memory: a subagent, a job or a
proposed schedule card, a task run, a workflow, a webhook or a worker chat.

The move, the new binding and the "started work" mark share one lock, so work cannot start between
them. The target store is checked first, and a broken one refuses the whole move. If the gateway
stops between the two writes, the empty chat is in the new folder with its old memory. Nothing has
been learned from it yet, and its header shows the difference. Filing a chat where it already is,
or moving it while the preview is off, changes no memory.

Once an unfiled chat has a title, Kiro Crew may suggest a folder for it
(`dashboard/chat_folder_suggest.py`, on by default). The card's list lets the person pick another
folder before the move. The chat has messages, so it keeps its memory, while the suggestion lets
the person expect the folder's. When the chat has no Bot and the memory of the *selected* folder
differs from its own, the card carries the text of the confirmation below, updated with the
selection, and its **Move it** button is the confirmation. With
`dashboard.folder_suggestions_auto_apply`, off by default, the chat is filed first and the card
says the same afterwards. Its **Undo** changes no memory and asks nothing. Whenever a chat without
a Bot uses another memory than new chats in its folder would, Global included, the header says so
(5.6).

When a chat with messages and no Bot moves to a folder whose memory differs from the chat's own,
the person confirms first: "This chat keeps using *Website* memory. New chats in *Invoices* use
*Invoices* memory. Nothing is copied." The first name is the memory the chat really uses. Moving
several chats at once asks once. Other moves ask nothing. A move made by an agent cannot show a
dialog, so its result carries the same text.

**Moving a folder** can change what its new chats use, and those of every folder below that
inherits. The person sees the affected folders and confirms. An agent needs the person's approval.

### 5.5 "This folder, plus Global"

This choice reads two stores, which nothing does today: `get_memory_for` returns
one store and deliberately never attaches the Global one to a named store.

- **Which reads.** Session start and explicit recall (`memory_recall`), for facts, lessons, past
  episodes and preferences. The sections on recent projects and activity stay on the folder's
  store.
- **Limits.** Those below are for session start. Explicit recall keeps its own, smaller limit and
  applies the same order and shares inside it.
- **Facts.** Folder results come first, inside today's limit. Letting Global fill only what is left
  does not work: in the measurement, a folder with a few dozen facts left no room for any Global
  fact, and nothing said so. Global therefore keeps a reserved share, and what one side does not
  use goes to the other. The share is not measured yet. One third is the value to start from.
- **Rules.** The tier decides before the store: always-applying rules of the folder, then of
  Global, then rules with no marking in the same order. A Global safety rule is never dropped to
  make room for an unmarked folder rule.
- **Past episodes.** Today's limits apply to both stores together: `memory.episodic_max_results`,
  8 by default, and 3,000 characters at session start. Folder episodes come first, and Global
  keeps the same share as for facts.
- **Preferences.** Saved preferences (`pref.*`) have a limit of 12,700 characters today, and what
  does not fit is left to recall. Both stores share it, folder first, with the same share for
  Global. `preferences.md` is sent whole today, so both files are sent whole, and share the room
  that today's session-start ceiling leaves for them. If they do not fit, Global's file is cut
  first. This is the one part of the context that grows.
- **What was cut.** When Global results do not fit, the block ends with their number, and the
  memory label shows it to the person.
- **Labels.** Today both blocks would carry the same title. Each gets its own: the folder's name,
  and "Global".
- **Conflicts.** The current message wins, then the folder, then Global. When both stores hold
  the same key, only the folder's value is sent. The same fact saved under two different keys
  cannot be detected and stays visible twice, so the labels state which one wins.
- **Staying the same.** Both folder modes use the same store, so a chat's binding is the store
  **and** whether it reads Global. Agent switches, forks, subagents, worker chats, jobs, task runs,
  workflows and webhooks carry both. Checks that compare two bindings, such as those for a
  workflow's callers and for replacing a webhook, compare both, and the header names the mode. A
  binding that does not say means "This folder only".
  Changing the folder's choice affects new chats only.
- **Writes.** Everything learned goes to the folder. No model decides whether a
  fact is "personal enough" for Global, because a wrong guess would leak a
  project's facts. The person can still save a rule to Global explicitly.
- **Failure.** If Global cannot be read, the chat continues on the folder's
  memory and says so. If the folder's memory cannot be read, the turn stops.

### 5.6 What the person sees

- **Folder settings** get a **Memory** row with the three choices. A subfolder
  also has "Same as *parent*", which is its default.
- **The chat header** names the memory in use when it is not Global, and also when it is Global
  in a folder whose new chats would use another memory.
- **The Memory page** lists folder stores under the folder's name.

**"This folder only" also drops the person's standing rules.** Lessons saved in
Global can be safety or publishing rules, such as "get two reviews before every
push". A chat in this mode does not receive them, and nothing in the chat would
show that a rule is missing. Phase 1B ships this mode alone, so it carries the risk
from the start. Before the choice is saved, the dialog therefore:

- lists the Global lessons that load as rules today: those marked as always applying
  **and** those with no marking, which `get_lessons_context` places in the same block.
  A lesson limited to one repository shows which one;
- offers **Copy to this folder** on each. Nothing is preselected. A copy keeps the
  lesson's marking and repository, and does not follow later edits of the original;
- says that steering files configured for these chats still apply, and are the place
  for a rule that must hold in every chat.

The dialog also says that Global preferences and facts are not loaded, and links to
them. A person may keep standing rules there too.

Folder settings show the same list, read live, so a rule added to Global later appears there. The
list and the folder stores on the Memory page are for the host's owner only. The server enforces
it on the memory routes, on the notices about saved lessons and on the security log, which can
show lesson text to teammates today. It never enters a chat's context, and agents and apps cannot
request it through the folder.

These rules are not loaded automatically, because their marking does not show that they are free
of another project's details: background consolidation can set it
(`history_consolidation_memory._lesson_tier`), and a lesson with no marking loads as a rule too.
So that the gap stays visible in the chat itself, the memory label in the header shows how many of
the rules that would load for this chat are not used, such as "*Website* memory · 4 Global rules
not used". It opens the list in the settings of the folder that owns the store, or in the store's
Memory page entry once that folder is deleted. A copied rule is not counted. The copy remembers
its original. When that one changes in Global, the list says so and the rule counts again. The
count, like the list, is for the person only. Open question 3 asks whether this is enough.

### 5.7 Deleting a folder

Deleting a folder ungroups its chats today. Its memory is kept, and those chats
keep using it. The delete dialog says so. The record in 5.2 keeps the folder's last name, so
the Memory page can list the store as belonging to that deleted folder. Deleting the memory
itself is a separate action. It first lists the folders, chats, jobs, webhooks and saved workflows
that still use it. After confirmation, the gateway stops new uses, waits for running ones to end,
closes the open copies and removes the data. The record stays, marked as deleted, with the last
name. What still used the memory stops with an error that says it was deleted, and never continues
on Global.

Deleting a folder also moves its subfolders to the top level, so one that inherited its memory
would fall back to Global without a word. The dialog lists these subfolders and asks once: keep
the memory they use now (preselected), or go back to Global. Keeping it writes the current choice
and store on each of them, shown as shared (5.1), and **Start a separate memory** gives a subfolder
its own. The store keeps its owner, which can be a folder higher up. A store the subfolder already
owned, but did not use, stays listed on the Memory page.

## 6. Migration plan

Phase 1A can ship on its own, and is worth merging even if the rest is not. If the answer to
open question 4 is "no", its second pull request is dropped and the two criteria on worker chats
become "is fenced like a Bot's chat". Phase 1B needs 1A, and phase 2 needs 1B.

### Phase 1A -- a named store can belong to something other than a Bot

Three pull requests, with no user-visible change:

1. **Identity:** the record of folder stores, the "whose store is this" helper, and the checks in
   5.2 moved onto it, except those of the next two pull requests.
2. **Access:** the session, folder, tag, search and schedule tools. **Blocked on open
   question 4.** It changes authorization checks, so it gets its own review.
3. **Routing:** task runs, saved workflows and webhook ids.

*Exit criteria:*

- With a folder store in a test home, each check in the table answers "not
  a Bot's". A chat on it can open a worker chat, and a Bot's chat is fenced as before.
- A failed task started from a chat on a folder-owned store writes its lesson there, and
  nothing to Global.
- No automatic skill is created or refined from a chat on a folder-owned store.
- A folder chat does not get the access to secrets meant for Bots, and its webhook can share an id
  with one from Global.
- An older Bot on a hand-named `folder-…` store works as before, also when that name has 32
  hexadecimal digits.
- Every existing case answers as before, including an older Bot on a named V1
  store.
- A guard test fails when code outside a reviewed list compares a store to Global, or
  picks a store by whether there is a `member_id`.

### Phase 1B -- "This folder only"

Needs 1A. **Blocked on open questions 1 and 4.** Five pull requests, behind a
`folder_memory` entry in `dashboard.feature_previews`, off by default:

1. **Store and binding:** the folder field, creating the store together with the
   folder's setting (with recovery when only one of the two was written), and binding
   when a person creates a chat. A chat created by its first message carries no folder today,
   so it is unfiled and uses Global. This pull request also carries the check for a missing
   `memory.db`, because creating the store and refusing one without a database are the same code.
2. **Staying on it:** the agent-switch, move and named-Bot rules, and no use of the other
   memories named in 5.3. Moving an empty chat also drops any session prepared for it.
3. **Failing closed:** the other failure rules and the lost-chat rules in 5.2. Its rule for
   `dashboard:ui` without an active agent sandbox waits for open question 5.
4. **Global rules (blocked on open question 3):** the list and the copy action. Existing
   copy jobs accept only V2 targets (`memory_copy_scheduler.py`), so this is a new write
   path.
5. **Dashboard:** the folder settings row, the two dialogs, the chat header label with
   its count of unused Global rules, and the Memory page: the folder's name, attaching a store
   again, **Start a separate memory** and deleting a folder's memory.

*Exit criteria:*

In these tests, "a chat on A" is a chat bound to folder A's store, wherever it is filed.

- A new chat without a Bot that a person creates in folder A from the dashboard is on A.
- A preference saved from a chat on A is recalled
  by another chat on A, including after a model change and after switching to another
  custom agent.
- A chat on B, and a chat on Global, cannot recall it. The reverse holds.
- A chat on A does not recall an unrelated Global fact.
- Background consolidation, subagents, worker chats, task runs, saved workflows and
  scheduled jobs started from a chat on A, approved `schedule.create` cards included, write only
  to A's store, unless the call names a Bot with its own store. Naming a Bot that uses
  Global is refused. Dashboard logging keeps today's policy (section 4).
- With A's store missing, without its `memory.db`, unreadable, or with a vector store
  that cannot be prepared, a turn on A fails with a message naming the memory. Recall and
  learning do not use Global instead.
- Once A has its own memory, each row of the caller table in 5.2 behaves as written, also after A is
  deleted. While the gateway can tell that no folder store has ever
  existed, every caller is answered as today.
- The result of a job on A enters no chat on Global or on B, also when the target chat changed
  memory after the job was saved. A call that only presents `dashboard:ui` from inside the agent
  sandbox is refused.
- `kirocrew learn` and every `kirocrew memory` action, run from an agent's shell, answer from that
  chat's memory or fail, also when another store is named.
- An incognito chat on A is refused after a restart. An incognito chat on Global reopens.
- A chat on A uses neither Kiro's own memory nor Claude Code's, resumed chats included, and shows
  no tip built from Global memory.
- A chat created in A through a relayed dashboard is on A or is refused.
- On a shared Crew, a teammate's chat in A stays on the memory it uses today. The teammate cannot
  see A's memory, its lessons in the security log or the list of Global rules, and cannot send a
  message to a chat on A.
- After A's memory is deleted, chats and jobs on A stop with an error that says so, also when it was
  the last folder memory. A call from one of them without its key is refused.
- **Start a separate memory** gives a folder that shares a store its own, and leaves the shared one
  unchanged.
- An empty chat on A neither requests nor shows suggestions built from Global memory.
- With the folder tree unreadable, no new chat opens in A. Chats already on A still open.
- After an older version has saved the configuration, chats on A are still on A, a switch of agent
  included. With A's record removed, they are refused until the store is attached again, and none
  moves to Global.
- Work started during a move never uses another memory than its chat. After an interrupted move, the
  header shows the difference.
- With setup complete and `memory.db` gone, no empty database appears.
- An empty chat on A that goes to a Bot on Global and back to a template is on A, unless it started
  work in between. An empty worker
  chat on A refuses that Bot.
- Deleting A asks about a subfolder that inherited its memory, and both answers do what they say.
  The same holds when A itself inherited it. An agent cannot, without the person's approval,
  move a folder when that changes the memory of any folder below it.
- An import that brings a chat without its store's declaration refuses that chat and reports it.
- A Bot's chat filed in A still uses the Bot's store. A fork or worker chat moved while
  empty keeps its store. An empty chat without a Bot, created directly by a person
  with New chat and with no work started, takes the new folder's memory.
- Moving a chat that has messages and no Bot to a folder with different memory asks first,
  except automatic filing and an agent's move, which say it afterwards.
  Cancelling moves nothing. Confirming leaves its execution record unchanged.
- A folder suggestion for a chat on Global names both memories when the folder selected in its list
  has its own. After the move, automatic or not, the chat is still on Global and its header says so.
- An unfiled chat on A gets a suggestion for a folder on Global. When the person selects B in the
  list instead, the card names A and B. After the move, the header names A without a page reload.
- When an empty chat moves from A to B and takes B's memory, the label in its header changes to B
  without a page reload.
- Before "This folder only" is saved, the dialog lists the always-applying and the
  unmarked Global lessons, and says that Global preferences and facts are not loaded.
  Only the lessons the person picks are copied; cancelling copies nothing.
- A rule added to Global later appears in the folder's settings and in the count on the
  chat header's memory label, and enters no chat on that folder's store unless the
  person copies it.
- With the preview off, neither a folder's setting nor a move changes a chat's store, and no store
  is created.

### Phase 2 -- "This folder, plus Global"

Two-store recall and its labels. **Before it starts:** measure recall and time to first token with
the real embedder, then agree with the maintainers on the reserved share and on the accepted delay.

*Exit criteria:*

- A key present in both stores appears once, with the folder's value.
- With 200 facts in the folder, the first Global facts by rank are present, as many as the agreed
  share holds. All always-applying Global rules come before any unmarked rule.
- Facts, rules and episodes stay within today's limits, and a cut is shown.
- No automatic learning write reaches Global.
- Time to first token stays within the agreed delay of a single-store chat.
- A chat keeps the mode it was created with after its folder's choice changes and after an agent
  switch, and its jobs and worker chats have the same mode.

## 7. Backward compatibility

- No existing folder has the field, so nothing changes until a person sets it.
- An older version ignores the folder's setting and the records. New chats in that folder would
  use Global. Chats already bound have their store on their record, but that version would
  treat them as a Bot's (5.2), and switching one to a custom agent can bind it to Global,
  because its guard only checks `member_id`.
- **Work on folder chats is not supported on an older version.** Beyond an agent switch, a failed
  task there can write its lesson to Global, and automatic skills can be drawn from the folder's
  chats. Upgrading again does not take these back. The owner's record survives an older version,
  so chats it did not touch are separate again after the upgrade. A binding it rewrote can lose
  "also reads Global", and then reads the folder only.
- On such a version the folder's separation no longer holds for new chats, nor for an
  existing chat whose agent is switched. The release notes must say so.
- If the preview is turned off, chats already bound keep their store. New chats
  use Global, and the folder's setting shows as inactive.
- A folder import rebuilds each row from a fixed set of fields
  (`dashboard/folder_portability.py`). The memory field is left out, so an
  imported folder starts on its parent's choice and the import report says so. Importing a whole
  installation can bring a folder chat whose store is not declared on the new one. That chat is
  refused, and the report names it.

## 8. Security considerations

- **Only the person can change the setting.** On a shared Crew that means the host's owner
  (`is_host_owner_dashboard_request`); the usual owner check also lets teammates through. An agent
  that could change it could redirect what later chats learn. Agent and app requests are refused,
  as they are for steering directories (`_refuse_principal_steering_dirs`). An agent may still
  move a folder, or change its default agent, only when that does not change which memory new
  chats use. Otherwise it needs the person's approval.
- **The store name is never caller input** (5.1).
- **Failure is closed** (5.2, 5.5), as the missing-store error is today.
- **Stores stay fenced.** Folder stores live under `memory_stores/`, which agent
  file tools already cannot read or write.
- **It stops mistakes, not tampering.** The turn paths checked accept a chat record edited to name
  another store. The same is true of a Bot's store today.
- **Not Global does not mean Bot.** Some checks grant access because a chat has a store of its own
  (5.2). They must ask whose store it is, or a folder chat gains a Bot's rights.
- **Cloud sync.** Open pull request
  [#62967](https://github.com/kirodotdev/KiroCrew/pull/62967) sends Global and Bots' version 2
  stores to the person's Kiro account. As written it leaves folder stores out without saying so.
- **The label must not overpromise.** The setting's help text says that files and
  past chats remain reachable.

## 9. Relation to other proposals

- **[Projects](rfc-crew-projects.md)** (draft) plans a store for each synced Git
  Project. Its implementation,
  [#11678](https://github.com/kirodotdev/KiroCrew/pull/11678), was closed on
  2026-11-01 until that RFC is accepted, with a request for smaller pull
  requests. Folder memory needs no manifest, repository or sync. If Projects
  land, a chat bound to a Project uses the Project's store, and its folder's
  setting does not apply.
- **[Folder conductor](rfc-folder-conductor.md)** (draft) would later rename
  folders to projects. The setting stays on the same record.
- **[#29849](https://github.com/kirodotdev/KiroCrew/issues/29849)** asks for
  Projects as a container. Its author later suggested extending folders instead,
  with instructions, shared memory and attached files. This RFC covers only the
  memory part.
- **[#22528](https://github.com/kirodotdev/KiroCrew/issues/22528)**, with its open
  RFC [#22529](https://github.com/kirodotdev/KiroCrew/pull/22529), adds excerpts
  from a folder's documents to each message. Those are documents a person
  attached. This RFC covers facts learned from chats. A folder can have both.
- **[#58077](https://github.com/kirodotdev/KiroCrew/issues/58077)** asks for a Bot
  to use an existing folder as its home. It is independent of this RFC.

## 10. Alternatives considered

1. **One Bot per folder.** Works today, at the cost described in section 2.
2. **Tag Global facts with a folder and filter on recall.** No new store, but
   every reader must apply the filter. One that forgets leaks silently, while a
   separate store fails visibly.
3. **Follow the folder live**, so moving a chat changes its memory. Simple to
   explain, but it splits one conversation across two stores.
4. **Key memory to the project directory.** Several folders can share a
   directory, and many folders have none.
5. **Ship "plus Global" first.** Probably the more useful choice, but it carries
   all of the new recall work.

## 11. Open questions

1. **Is a new version 1 store acceptable?** Proposed: yes, to avoid changing the ownership
   contract. The cost is that checks which take only V2 to be private must learn about folder
   stores (5.2), that a store with a lost owner must refuse, and that the places where version 1
   falls back in silence must stop doing so. If maintainers want no new V1 stores, phase 1B is
   blocked on letting a V2 store be owned by a folder.
2. **Which choice should the dialog suggest once phase 2 ships?** Proposed:
   "This folder, plus Global", so that people keep their general preferences.
3. **Should "This folder only" still receive the Global lessons that load as rules?**
   Proposed: no. Loading them would be safer for standing rules, but their marking
   does not show that a rule is free of another project's details (5.6). The person
   copies the rules they want, and the chat header counts the others. If that proves
   insufficient, the fallback is a flag that only a person can set on a lesson, "every
   chat, including folder-only", and only flagged lessons are loaded.
4. **Does a chat on a folder's store keep the session, folder, tag, search and schedule
   tools of an ordinary chat?** Proposed: yes, because it is the person's own chat (5.2). The other
   choice is to fence it like a Bot's chat, limited to the chats it opened.
5. **Without an active agent sandbox, may a call that only presents `dashboard:ui` still reach
   Global once a folder has had its own memory?** Windows never has one, and elsewhere it can be
   turned off (`agent.sandbox`). The gateway then cannot tell an agent's process from the person's
   own terminal (5.2). Proposed: no, it is refused. The cost is that `kirocrew learn` in the
   person's terminal stops working there when an external memory provider replaces Global. The
   other choice keeps it working, and accepts that an agent's call without its chat can reach
   Global.
