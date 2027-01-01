---
title: The Memory page shows and manages Kiro Memory as one more source
summary: "Accepted 2026-12-18 by maintainer bolichen97, who approved [#55095](https://github.com/kirodotdev/KiroCrew/pull/55095). Phase 1 (read routes, no UI) is PR #50776, not merged. Verified at `17459a7d5e`: no Crew code sends a `_kiro/memory/*` request (`KAS_UNREAD_SESSION_START_NOTICES` only drops the `_kiro/memory/syncStatus` notice), and the Memory page lists Crew's own stores only (`api_memory_records`). Proposes Kiro Memory as one more source in the Memory page's store switcher: list, open one memory and sync status first, then delete, then edit and add, all by the person's hand through the engine's own `_kiro/memory/*` methods, behind the Kiro Memory preview and the owner-only, not-shared gates. A Crew chat stays `read_only`; the agent never writes Kiro memory. Engine claims are read from the pinned KAS build; §9.1 records the first signed-in run (items 1, 2, 4 and 9 in part)."
status: accepted
author: buluoray, with Kiro Crew
created: 2026-12-09
last-audited: 2026-12-10
audited-at: 17459a7d5e
doc-pr: 50392
implementation-prs: [50776]
tracking-issues: [50387]
supersedes: []
superseded-by: []
---

# RFC: The Memory page shows and manages Kiro Memory as one more source

**Status:** accepted. Accepted 2026-12-18 by maintainer bolichen97, who approved #55095.
Phase 1 (read routes, no UI) is on main from #50776.
Crew code was read on main at `17459a7d5e`.
The Kiro agent engine (KAS) was read in the build Crew pins, `@kiro/agent`
0.66.157 (`KAS_PIN_VERSION` in `src/kiro_crew/acp/kas_pin.py`). Its manifest
digest matches `KAS_PIN_MANIFEST_SHA256`. Every engine claim below comes from
reading that code, except the answers in [§9.1](#91-results-of-the-first-signed-in-run),
which come from a signed-in run. Claims that still need such a call are listed in
[Verify before the code PR](#9-verify-before-the-code-pr), each with the phase
that answers it.
The Kiro quotes come from [kiro.dev/docs/memory](https://kiro.dev/docs/memory/), read on
2026-12-09.

## 1. Summary

Kiro IDE, Kiro CLI, Kiro Web and the Kiro phone apps keep one set of memories
per Kiro account. Kiro calls this feature Memory. With memory sync on, the
memories follow the person across devices. Crew can already let a personal
chat read them, through the **Kiro Memory** switch
(`agent.orchestrator_memory`). But the person cannot see them anywhere in Crew.

This RFC adds **Kiro Memory** as one more source in the Memory page's store
switcher. Picking it shows the person's Kiro memories as a list. One memory
opens to its full text. The page shows the sync status. The person can also,
by hand on the page, delete a memory, edit one, and add one.

Two writers are kept apart:

- **The person** writes Kiro memories, and only on the page, by a click.
- **The agent** never writes them. A Crew chat keeps the policy it states
  today: `read_only`, reflection off. The engine's memory tool in such a chat
  offers `list` and `get` only.

The page shows the source only when every gate in §5 holds. When the switch
is off, the page shows nothing from the engine and sends the engine nothing.

## 2. Motivation

### 2.1 Current state on main

- Crew asks the engine for read-only recall in one kind of session: the local
  owner's own personal chat. `memory_plan` and `crew_reachable_by_others` in
  `src/kiro_crew/acp/kas_memory.py` decide this. Every other session states
  `disabled`. See "The engine's own memory store" in
  `docs/system-specs/modules/memory-skills-hooks.md`.
- The Memory page lists Crew's own stores only. The list comes from
  `api_memory_records` in `src/kiro_crew/dashboard/handlers/memory_edit.py`,
  which reads Crew's SQLite store through `memory_edit.list_records`.
- No Crew code sends `_kiro/memory/list` or any other `_kiro/memory/*` request.
  Crew sees only the `_kiro/memory/syncStatus` notice, and drops it unread
  (`KAS_UNREAD_SESSION_START_NOTICES` in `src/kiro_crew/acp/runtime_frame_accounting.py`).
- Kiro's public docs ([kiro.dev/docs/memory](https://kiro.dev/docs/memory/))
  tell people that Crew can read these memories. Today they also say: "Crew
  reads these memories only. It never adds, changes, or deletes them." That
  sentence describes the agent's policy, which this RFC keeps. The page's
  writes by the person need the sentence changed (§10).

### 2.2 The problem

A person turns on Kiro Memory. A chat then answers from a memory the person
cannot find in Crew. The person cannot tell what Crew knows from Kiro, or
whether the memory is old. To fix a wrong memory, or remove one, they have to
open Kiro IDE or Kiro CLI.

## 3. Goals

1. The person can see, in Crew, the Kiro memories Crew may read: title, one-line
   summary, type, where it applies, and when it was made.
2. The person can open one memory and read all of it.
3. The person can see whether those memories are in sync with their Kiro
   account.
4. The person can, by hand on the page, delete a memory, edit its title,
   summary, text and type, and add a memory. The agent still never writes a
   Kiro memory.
5. The page leaks nothing the chat gates withhold. On a Crew that others can
   reach, the page shows none of the owner's Kiro memories and accepts no write.

## 4. Non-goals

| Not in this RFC | Why |
|---|---|
| The agent writing Kiro memories (a `read_write` chat, reflection) | The person decides what goes into their Kiro account. A chat keeps `read_only`, reflection off. |
| Writing through the Kiro cloud memory service directly | The engine owns the local store, the sync and the write checks (title rules, secret scan, store limit). Every write goes through `_kiro/memory/create`, `update` or `delete`. |
| Undo a delete | The engine has no restore method, and the cloud service does not let a deleted memory's id be used again. The confirm says so. |
| Change where a memory applies (its scopes) | `_kiro/memory/update` does not take scopes. A person deletes and adds instead. |
| Import or export | Kiro IDE and Kiro CLI already do this. |
| Copy a Kiro memory to a bot | It writes Kiro data into a Crew store with its own rules for who reads it. It needs its own decision. |
| Show Kiro memories in the memory graph | The graph lays rows out by their embeddings. The engine keeps no embedding for a memory. |
| Search by meaning | Same reason. The engine's own `query` matches words in the title and summary, and the page uses that. |
| Sort by strength, confidence or importance | The engine has none of these. It has use counts, which the page does not show yet. |
| Show Kiro memories to a bot, a channel thread, a cron run or a shared Crew | The chat gates withhold recall there, and the page follows them (§5). |
| Kiro memories on the kiro-cli harness (`agent.acp_backend = "kiro"`) | The Kiro Memory switch covers the Kiro agent engine only. |
| Merge Kiro memories into Crew's own lists or counts | Kiro Memory is a separate source with its own type and scope fields. Mixed in, Crew's filter counts would be wrong. |

## 5. When the source shows, and who may write

The source shows only when **all** of these hold. The server checks every gate
on every request, reads and writes alike. The page draws nothing for a
refused request.

| Gate | What it protects |
|---|---|
| The Kiro Memory switch (`agent.orchestrator_memory`) is on | The owner chose to let Crew use Kiro memories. Off means Crew uses none of them. Crew then makes no engine call at all. |
| Crew uses the local Kiro agent engine (KAS) | Only the local engine holds this person's Kiro memories. A cloud session or another harness has none. |
| The owner is signed in to Kiro, checked by Crew (`kas_route.crew_sign_in_lapsed` is false) | The memories belong to a Kiro account. The engine does not hold this gate by itself: with no cloud endpoint it answers from the device's shared store whatever the sign-in (`sessionlessCall` → `unsyncedPlacement` in the engine). |
| The borrowed engine process is the owner's own: the gateway started it, under the owner's home, with Crew's own sign-in | A process with another home or account would show, or change, that account's memories. |
| `kas_memory.crew_reachable_by_others()` is false. An unreadable sharing state counts as shared. | The memories are one person's. On a Shared Crew, or once another person has been seen, the page would show them to whoever can reach it. This is the same gate the chats use. |
| The request is the host owner's (`is_host_owner_dashboard_request` in `dashboard/handlers/source_providers.py`), and the routes are listed in `is_owner_only_for_teammates` (`shared_crew/teammate_access.py`) | `require_owner_dashboard_request`, used by `api_memory_records`, also lets a Shared Crew teammate through. These routes must not. |
| The request is not relayed: a request stamped `Provenance.KIRO_RELAY`, or one that comes through an instance pane, is refused. The routes are not added to `dashboard/instance_pane_allow_data.py`. | Someone who reaches this Crew through a relay or a pane is not at the owner's machine. |

A write route (§6.6) also passes the rules every state-changing memory route
on the dashboard follows:

| Rule | Where it lives | What it protects |
|---|---|---|
| The memory write cascade: owner, a recognized session key, and no write from an incognito or temporary chat | `_memory_write_gate` in `dashboard/handlers/memory.py` | A forged or unknown session key, and private chat modes, cannot write durable memory. |
| The Origin and Referer check on non-safe methods | the CSRF middleware in `dashboard/server_runtime/security_middleware.py`, with `origin.py` | Another web page cannot make the owner's browser send the write. |
| A bounded JSON body | `read_bounded_json` | A huge body cannot tie up the gateway. |
| A row in the route registry | `dashboard/route_access.py` | Every route has a stated access class. |
| One audit row per write, naming the operation, the memory id and the outcome, never the text | the SEL audit the write cascade already writes | The owner can see later what the page changed. |

## 6. Design

### 6.1 Where the person finds it

The Memory page header has a store switcher (`MemoryStoreSwitcher` in
`website/src/pages/overview/MemoryStoreCard.tsx`). It is the same control on a
phone and on a desktop. When the gates hold, the switcher's list gains one more
row at its end: **Kiro Memory**, with the Kiro mark as its face. Picking it
shows the source. There is no hidden gesture and no new page.

The switcher lists server stores today (`useStorePicker`). Kiro Memory is not a
store. It gets a reserved value that no store name can take, its own
avatar in place of `MemoryStoreAvatar`, and no words-or-meaning search toggle.

With Kiro Memory picked:

- The tab row shows **Memories** only. Graph, Profile, Recovery, Failures, Audit
  and Settings have nothing to show for this source. They are hidden. Today
  `MemoryPageShell` hides only Profile when its panel is `null`; Phase 2
  makes it hide any tab whose panel is `null`, and lets the frame hide Audit.
- New lesson, Select, Copy from (`memoryPage.copy_from`) and Test recall are
  hidden. They work on Crew's own store. **New memory** stays, from Phase 4, and
  opens the add form in §6.6.
- One line under the header says **Changes here reach every device signed in to
  your Kiro account.** With sync off it says **Changes here stay on this
  device.** The person cannot see this anywhere else on the page.
- The sync status sits on the same row as the count. Kiro's docs describe the IDE showing it the same way:
  "Up to date, 3 min ago", "Syncing", "Sync off", "Sync failed". The page reads it
  with `_kiro/memory/getSyncStatus`.

### 6.2 What a row shows

Each row shows the title, the one-line summary, the type, where it applies, and
how long ago it was made. Kiro's docs list the same fields for the IDE's Memories view.
Opening a row shows the full text in the existing detail panel
(`MemoryDetailSlide`), with the same fields and the update time. From Phase 3
the panel has **Delete**; from Phase 4 it has **Edit**.

Types, with the names and tips Kiro's docs use:

| Engine value | Shown as | Tip |
|---|---|---|
| `USER_PREFERENCE` | Preference | How you like Kiro to work. |
| `SEMANTIC` | Fact | Something true about this repository. |
| `UNKNOWN` | Other | Not a preference or a fact. |

Where a memory applies (its first scope; the engine calls it the primary scope):

| Engine value | Shown as | Tip |
|---|---|---|
| `Global` | Global | Used in every workspace. |
| `repo:<provider>/<owner>/<name>` | `<owner>/<name>` | Used only in `<owner>/<name>`. |
| `workspace:<name>` | `<name>` | Used only in the workspace `<name>`. |
| `UNKNOWN` | Other | |

The list keeps the page's existing search box, type filter, scope filter and
sort. Each passes straight to the engine: `query`, `memoryTypes`, `scopes`,
`sort` (`createdAt`, `updatedAt`) and `sortDirection`. Paging uses the engine's
`limit` (100 a page) and `nextCursor`.

### 6.3 Field map

| Engine field (`_kiro/memory/list` entry) | Page field | Note |
|---|---|---|
| `id` | row id | Read only through the Kiro Memory routes. It never meets a Crew id. |
| `memoryType` | type pill | See the table above. Editable. |
| `title` | title | A dash-slug, shown as it is. Editable. |
| `summary` | subline | Crew rows have no such field. Editable. |
| `content` (from `_kiro/memory/get` only) | detail text | The list does not carry it. Editable. |
| `scopes` | where it applies | First scope is shown. Others are listed in the detail. Set on add only. |
| `createdAt`, `updatedAt` | age, detail dates | ISO strings in the local store. `updatedAt` also guards an edit (§6.6). |
| `usage` (`accessCount`, `useCount`, `lastUseAt`) | not shown | Kept for a later sort. |
| `_meta.kiro.cloudState` | not shown | The page-level sync status covers it. |
| `unresolvedConflict` | not shown | |

Fields the page has for Crew records and the engine does not give: confidence,
importance, strength and decay, the category, applies, surface, crew, tag and
source facets, the edit revision hash, and the embedding. Episodes
(experiences) and lessons (rules) have no engine kind. So those facets, sorts and
kind pills do not appear for this source.

### 6.4 Which process answers

The engine answers `_kiro/memory/list`, `get`, `getSyncStatus`, `create`,
`update` and `delete` with no session (`withMemoryController`,
`readMemorySyncStatus` in the engine). The server route borrows a signed-in
local KAS runtime that is already up. One idle process is enough. A page load
never starts an engine process: a cold Node start costs seconds and memory.

If no such process is up, the page shows this line, plain text, not a red error:

> Start a chat to see your Kiro memories here.

The words "Start a chat" are a link that opens a new chat. Once a process is up, the page
loads the list by itself.

The code PR picks the helper that hands a route a live runtime. The dashboard
already sends a `_kiro/*` request to a live runtime in
`src/kiro_crew/dashboard/handlers/kas_app_calls.py`. That handler gets its
runtime from the chat's own channel, and this route has no chat. So the helper
is an open question (§13).

### 6.5 Read routes

| Route | Sends | Answers |
|---|---|---|
| `GET /api/memory/kiro` | `_kiro/memory/list` with the filters above | `{memories, nextCursor, total, counts}` |
| `GET /api/memory/kiro/items/{id}` | `_kiro/memory/get` with `{id}` | `{memory}` |
| `GET /api/memory/kiro/sync` | `_kiro/memory/getSyncStatus` | the engine's status object |

Each route checks the gates in §5 first. It then checks its input: `query` at
most 200 characters (the engine's own limit), `id` and `cursor` as plain
strings of a bounded length. A refused gate answers `{available: false}` with
no engine call.

### 6.6 Write routes and the person's actions

| Route | Sends | Phase |
|---|---|---|
| `DELETE /api/memory/kiro/items/{id}` | `_kiro/memory/delete` with `{id}` | 3 |
| `PATCH /api/memory/kiro/items/{id}` | `_kiro/memory/get`, then `_kiro/memory/update` with `{id}` and the changed fields among `newTitle`, `summary`, `content`, `memoryType` | 4 |
| `POST /api/memory/kiro/items` | `_kiro/memory/create` with `memoryType`, `scopes`, `title`, `summary`, `content` | 4 |

The server never sends `import`, `previewImport`, `export` or `sync`, and never
sends a write by id or title it did not get from the person's click. A test pins
the set of methods each route may send (§10).

**Delete.** The detail panel's **Delete** opens a confirm. Its text depends on
the sync status the page last read:

- Sync on: **Delete "`<title>`"? It is removed from your Kiro account and from
  every device at its next sync. You can't undo this.**
- Sync off: **Delete "`<title>`"? It is removed from this device only. Your
  other devices and Kiro Web keep their copy. You can't undo this.**

These two sentences follow Kiro's docs: with sync on, a delete removes the cloud
copy and each other device's copy at its next sync; with sync off, it affects
that device only. There is no undo: the engine has no restore method, and the
cloud service refuses to reuse a deleted memory's id (`cloudConflict` in the
engine's write refusals).

**Edit.** **Edit** turns the detail into a form with title, summary, text and
type. The page sends only the fields the person changed, with the `updatedAt`
it showed. An edit of a memory that changed since the page read it is refused,
not written over:

- `_kiro/memory/update` takes no expected revision. The engine keeps one
  (`revNumber`, with a conditional write, `writeConditionalUpdate`, that answers
  `stale-edit`), but uses it only for the agent's own content edit. The client
  method neither returns `revNumber` nor accepts it.
- So the route reads the memory with `get` right before `update`, and refuses
  with 409 when `updatedAt`, `title`, `summary`, `content` or `memoryType`
  differ from what the page sent as shown. This narrows the race to the time
  between the two calls. It does not close it: a write by another Kiro client
  in that gap is lost. That gap is a stated limit until the engine's
  `_kiro/memory/update` accepts an expected revision (§13).
- The 409 line on the form: **Reopen this memory to see its latest text, then
  edit again.**

**Add.** **New memory** opens a form: type, where it applies, title, summary,
text. Where it applies is **Global** or one of the repositories the list's
scope counts already name. The engine's own rules decide what is accepted, and
the form says them before the person types:

| Field | Rule in the pinned engine |
|---|---|
| Title | letters, digits and hyphens only; at most 64 characters (`title-shape`, `title-too-long`) |
| Summary | at most 250 characters (`summary-too-long`) |
| Text | at most 20,000 characters (`content-too-long`) |
| Store | at most 1,000 memories (`storeFull`) |
| Secrets | a credential-shaped string is refused (`secret-blocked`) |
| Fact and Global | the engine's tool text says a Fact cannot be Global; whether `create` refuses it is §9 item 10 |

A refused write keeps the person's form as typed and shows the engine's reason
in one line, the action first. The exact lines come from §9 item 10.

**The agent does not write.** None of this changes what a chat states. A
recalling chat stays `read_only` with reflection off, and its memory tool
offers `list` and `get` only (`readOnlySchema` in the engine). A chat that
starts after an edit reads the edited memory. A chat already open keeps the
memory index its first message carried.

## 7. Measurements

The owner's rule for this feature: it is not merged without this RFC and
measured numbers that show it helps and what it costs. Each code PR reports the
numbers for its phase, with the machine and the commit.

| What | How | Pass line | Needs the signed-in pod |
|---|---|---|---|
| List time at 100 memories | 20 calls, `limit=100`, warm process; report p50 and p95 | p95 at most 300 ms | yes |
| List time at 1,000 memories | same | p95 at most 500 ms | yes |
| List time at 1,200 memories | same, on an account where Kiro's own learning took the store past 1,000 | p95 at most 600 ms | yes; see the note below |
| First call with sync on | first `list` on a new process for a synced account; it waits for a cloud pull | the page shows its loading state in under 100 ms and the list within the engine's own timeout; report the real time | yes |
| Open one memory | 20 `get` calls; p50 and p95 | p95 at most 200 ms | yes |
| Delete round trip | from the click on Confirm to the row gone, 10 deletes of made-up memories; sync off and on | p95 at most 500 ms with sync off; with sync on, report the time | yes |
| Edit round trip | from Save to the detail showing the new text, 10 edits; sync off and on | p95 at most 500 ms with sync off; with sync on, report the time | yes |
| Add round trip | from Save to the new row in the list, 10 adds | p95 at most 500 ms with sync off; with sync on, report the time | yes |
| Time until another device shows a change | edit or delete on the page; on a second machine signed in to the same account, start a Kiro CLI session and look | the change shows by the second device's next sync (Kiro's docs: at session start and about every five minutes); report the time | yes, plus a second signed-in machine |
| Page cost with no KAS process up | count engine calls and new processes during a page load | 0 engine calls, 0 new processes; the route answers in under 50 ms | no (a plain local pod) |
| Page cost with the switch off | count engine calls during a page load and during each write route | 0 | no |

The engine reads its whole store on each list, then filters
(`readRecencyPage` in the engine). The list cost grows with the store, and the
rows above measure it.

Note on 1,200: the pinned engine refuses a write past 1,000 memories
(`remainingWriteCapacity` in the engine; `create` answers `storeFull` and
import skips the line). Kiro's docs say Kiro IDE 1.7.2 and later lets Kiro's own
learning keep the store up to 1,200. So a test account cannot be filled to
1,200 by hand. If the pod's engine stops at 1,000, the 1,200 row is recorded
as not measurable, with that reason.

**How we show it helps.** On a signed-in test account with made-up memories:

1. Before: with Kiro Memory on, a chat answers from a Kiro memory. Record that the
   Memory page has no way to find that memory, and no way to fix it.
2. After, reading: open Kiro Memory in the store switcher, find the same memory
   by a word from its title, open it, read its text, and read the sync status.
   Do it on a desktop and a phone width. Record screenshots and the clicks needed.
3. After, managing: edit that memory's text on the page. Start a new chat and
   record that it answers from the new text. Delete another made-up memory and
   record that the next chat no longer has it. With sync on, record the
   second device showing both changes.

## 8. Security and privacy

**What this adds.** The owner can read and change, in the dashboard, data that
already sits in a SQLite file in their own home: `~/.kiro/memories/memories.db`,
or `~/.kiro/identities/<sha256 of the user id>/memories/memories.db` with sync on
(paths from Kiro's docs and the engine's `sharedMemoryDatabase` and
`userMemoryDatabase`). A local actor who can run code as the owner can already
read and change that file, and can already drive the engine. The page gives
that actor nothing new. The new exposure is to people who can reach the
dashboard but not the file: other people on a Shared Crew, on a relay, or on an
instance pane. The gates in §5 close that, for reads and writes alike.

**A write reaches every device.** With sync on, a write from the page goes to
the person's Kiro account and from there to every device. That is the reason
for the confirm text in §6.6, and for the owner-only, not-shared and not-relayed
gates on every write route.

**The agent cannot use the write routes.** The routes are dashboard routes
behind the owner's session and the Origin check. An agent in a chat reaches
Kiro memory only through the engine's memory tool, which a `read_only` chat
offers for reading only. Nothing in this RFC adds a Crew tool that writes Kiro
memory.

**UNVERIFIED, by code reading only.** The engine's session-less memory requests
check one thing: whether `initialize` carried `userMemoryOptIn: {enabled: false}`
(`requireMemoryEnabled` → `resolveMemoryEnabled("legacy")` in the engine).
Crew sends that only while a memory provider replaces Crew's memory
(`harness_memory_settings` in `src/kiro_crew/memory_provider/harness_pin.py`).
Crew's `initialize` otherwise carries `memory: {mode: "disabled"}`, which the
engine reads for sessions, not for session-less calls. So, by this reading, a
signed-in Crew KAS process answers a session-less `_kiro/memory/list`, and
accepts a session-less `create`, `update` or `delete`, even with the Kiro Memory
switch off. No Crew code sends any of them today. The same local actor can
change the SQLite file anyway. This is not a hole. It means the page cannot
rely on the engine to refuse. **The page must hold every gate in §5 itself**,
before it sends anything. §9 items 1 and 9 verify the reading.

**What the page sends out.** The page itself sends nothing off the machine.
The first list on a process may make the engine do one cloud pull and one
account refresh (`runMemoryController` in the engine). The engine does both
anyway at the next session start. With sync on, a write is sent to the Kiro
cloud by the engine; §9 item 11 measures whether the write waits for it.

**The opt-out does not cover every request.** `userMemoryOptIn: false` stops
`list`, `get`, `create`, `update` and `delete`. It does not stop
`getSyncStatus`, `import`, `previewImport` or `export`: those skip
`requireMemoryEnabled` (`readMemorySyncStatus`, `withMemoryImportController`).
The page sends none of the last three.

**Redaction.** The routes pass the engine's text through the same response
redaction the Memory page uses today (`_redact_memory_field`). An engine memory
can hold a secret someone typed. That redaction changes values, not keys. The
list answer has keys taken from data (`counts.byScope`, `scopeLabel`). The
route drops any key the redaction would change, as `_redacted_facets` does. An
edit form shows the redacted text. Saving it would write the redaction marks
into the memory. The form therefore opens a memory whose text the redaction changed
as read-only, with the line **Edit this memory in Kiro IDE or Kiro CLI.**

## 9. Verify before the code PR

Each item is checked on a signed-in test pod with made-up memories only. Items
1 (on kiro-cli's v3 engine), 2, 4, 5, 7, 9 (on kiro-cli's v3 engine), 10 and 11
use the kit in [assets/kiro-memory-source/README.md](assets/kiro-memory-source/README.md).
Item 3 uses Kiro CLI's own export. Items 6 and 8, and items 1 and 9 on Crew's
own process, need the Phase 1 route and run in Phase 1's real-machine check.
Item 12 needs a second signed-in machine. Each needs a signed-in call.
§9.1 records the first such run: it answers items 1, 2, 4 and 9 in part, and
shows the Phase 1 routes answer on a real engine. The items it leaves open are
listed there with the phase whose exit must answer each.
One run of the kit's `run_section9.sh` makes the kit's calls in order; the
kit's README maps each item to the result field that answers it.

1. A session-less `_kiro/memory/list` on kiro-cli's v3 engine, sent the
   `initialize` Crew sends: does it return memories (§8)? The same question on
   Crew's own bundle process, with the switch off, goes with item 8 into Phase 1's
   real-machine run.
2. The real shape of a list entry: the `createdAt` format, whether `usage`
   appears, and the real values of `_meta.kiro.cloudState`.
3. Which keys `metadata` really holds. It appears only in `export`.
4. What `getSyncStatus` answers on a synced test account: the state, and the
   `pending` count.
5. How long the first call waits for the cloud pull when sync is on.
6. Whether a `_kiro/memory/changed` notice reaches Crew's reader, and whether
   the reader counts it as a dropped frame.
7. Which engine version the kiro-cli relay route runs, and whether it has the
   same methods.
8. Whether Crew's bundle launch, with its BFF endpoint
   (`--cloud-config-endpoint`), lets the engine name the user and open the
   per-user store, not the shared one.
9. Do `create`, `update` and `delete` answer session-less, on kiro-cli's v3
   engine and on Crew's own process?
10. What each write refusal answers, code and text: `storeFull`, `title-shape`,
    `title-too-long`, `summary-too-long`, `content-too-long`, `secret-blocked`,
    `missingField`, `unknownId`, and a Fact with scope `Global`.
11. With sync on, does a write wait for the cloud, and how long? What does it
    answer when the cloud does not answer (`cloudUnavailable`)?
12. How long until a second device signed in to the same account shows an edit
    and a delete made on the page.

### 9.1 Results of the first signed-in run

Run on 2026-12-18 for the Phase 1 head `7a52fe673e47`, on a throwaway Amazon
Linux 2023 x86_64 machine, Kiro Crew installed as a system service, KAS through
`kiro-cli acp --agent-engine v3` (kiro-cli 3.12.0), one signed-in account and one
made-up memory (`kc-test-50776-color`). Bodies and steps:
[#50776 comment](https://github.com/kirodotdev/KiroCrew/pull/50776#issuecomment-7829805971).

| Item | Answer from this run |
|---|---|
| 1 (kiro-cli's v3 engine) | Yes. A session-less `_kiro/memory/list` on the engine of a running Crew chat returned the made-up memory (`total: 1`, counts by type and scope). Crew's own bundle process is not answered: this run used the kiro-cli route. |
| 2 | `createdAt` and `updatedAt` are ISO 8601 UTC with milliseconds (`2026-12-18T03:44:51.735Z`). `usage` appears (`accessCount`, `useCount`). The entry also carries `unresolvedConflict`. No `_meta.kiro.cloudState` appeared on this account. |
| 4 | `getSyncStatus` answered `{"state": "off"}` on an account without sync; no `pending` count. A synced account is not answered. |
| 9 (kiro-cli's v3 engine) | Yes for `create` and `delete`: both answered session-less on a fresh `kiro-cli acp --agent-engine v3` process sent only `initialize`; a `get` of the deleted id then failed. `update` and Crew's own process are not answered. |
| Phase 1 routes | Switch off: all three routes answer `{"available": false, "reason": "switch_off"}`. Switch on: list, get by id and sync answer 200 with the made-up memory. Main answers 404 on every route. |

The items this run leaves open, and the phase whose exit answers each:

| Item | Phase | Why that phase |
|---|---|---|
| 1 and 9 on Crew's own process, 6, 8 | 1 | They need the Phase 1 route; they go into a real-machine run of it, tracked in #55109. |
| 5, 7, and the §7 read numbers | 1 | The read routes are what they time and route; tracked in #55109. |
| 3 | 2 | The list and detail are the first UI to show `metadata`. |
| 4 on a synced account | 2 | The sync line is the first UI to show `pending`. |
| 12 | 3 | Delete is the first write a second device must see. |
| 9 `update`, 10, 11 | 4 | Edit and add are the first to send `update` and `create` and to show a refusal. |

## 10. Migration plan

One small PR each, each on main before the next opens. None stacks on an
unmerged PR.

| Phase | PR | Exit criteria |
|---|---|---|
| 0 | This RFC, as its own docs PR | Accepted by a maintainer. The §9 answers are written into it. |
| 1 (blocked on §13 Q1) | Read routes (§6.5) and the gates (§5), no UI. Updates "The engine's own memory store" in `docs/system-specs/modules/memory-skills-hooks.md`, which today says Crew never reads that store. | A test per gate (a teammate and a relayed request among them) shows a refused gate sends no engine call. A test pins that only `list`, `get` and `getSyncStatus` are ever sent. With no live runtime the route answers `{available: false, reason: "no_engine"}` and starts no process. Before Phase 2 opens, in the PR or in #55109: the §7 read numbers; §9 items 5 and 7; §9 items 1 and 9 on Crew's own process, 6 and 8, from a real-machine run; and a check that runs on a `KAS_PIN_VERSION` bump, confirms the three read methods and the §9 item 10 refusal codes still exist, and shows the routes answer `{available: false}` when they do not. |
| 2 | The switcher row, the list, the detail and the sync line; the shell hides tabs whose panel is `null` | Every gate refused: no row in the switcher. Desktop and phone screenshots. The §7 "helps" check, steps 1 and 2, and §9 items 3 and 4 (on a synced account) are in the PR. |
| 3 | Delete: the route, the write rules in §5, and the confirm | A test per gate and per write rule shows a refused write sends nothing. A test pins that the route sends only `delete`, and only for an id it was given. Both confirm texts in screenshots. The §7 delete numbers and §9 item 12 are in the PR. The Kiro docs change below (#55144) is ready to publish. |
| 4 | Edit and add: the routes, the stale-edit check, the forms | A test shows an edit of a memory changed since it was read is refused with 409 and sends no `update`. A test per engine refusal in §9 item 10 shows the form keeps what was typed. The §7 edit and add numbers, the "helps" step 3, and §9 items 9 (`update`), 10 and 11 are in the PR. The spec updated in Phase 1 says the person, not the agent, writes. |
| 5 (optional) | Live refresh on `_kiro/memory/changed` | Only if §9 item 6 says the notice reaches Crew. |

The feature ships inside the existing Kiro Memory preview: it appears only
while that switch is on. It needs no new switch.

**Kiro's docs change with Phase 3.** The sentence on
[kiro.dev/docs/memory](https://kiro.dev/docs/memory/), "Crew reads these
memories only. It never adds, changes, or deletes them.", must say instead that
a Crew chat reads them only, and the person can manage them on Crew's Memory
page. Phase 3 does not ship before that change is ready to publish. No Kiro
docs owner has agreed to it yet; #55144 tracks finding one, owned by buluoray.

The kit is in [assets/kiro-memory-source/](assets/kiro-memory-source/README.md).

## 11. Backward compatibility

Nothing changes for anyone with the Kiro Memory switch off: no new row, no
engine call. With it on, the switcher gains one row. Crew's own stores, routes
and recall are unchanged. Chats keep the memory policy they state today:
`read_only` or `disabled`, reflection off.

## 12. Alternatives considered

**B: the engine's memory as a memory provider** (`src/kiro_crew/memory_provider/`,
`augment` or `replace`). Rejected. `replace` needs the `rule`, `finding`,
`preference` and `fact` kinds (`REPLACE_KINDS` in `contract.py`). The engine
has no rules or experiences. `augment` would add the engine's memories to Crew's
recall. The engine already does that in the one session the gates allow. A provider
would repeat it. Worse, provider recall runs for every session the provider
route serves: bots, channel threads and cron runs. The chat gates exist to keep
the owner's memories out of those. The page does not show provider items either:
`/api/memory/provider/items` has no caller in `website/src`.

**C: a count and a link only.** Rejected. It tells the person the memories exist
but not what they say, and it gives no way to fix one.

**Let the agent write Kiro memories** (a `read_write` chat, or reflection on).
Rejected. With sync on, an agent's write reaches every device on the person's
account, including writes from a chat the person did not watch. The person
writes; the agent reads.

**Write through the Kiro cloud memory service** (`PutMemory`, `DeleteMemory`).
Rejected. It would skip the engine's local store, its secret scan and its
store limit, and the device would see the change only at its next pull. The
engine's own `create`, `update` and `delete` do all of that.

**Read the SQLite file directly.** Rejected. The table layout is the engine's
own and it migrates (`ensureCloudSyncSchema` in the engine). The per-user path
needs the Kiro user id. A direct read would also skip the engine's sync and use
counting. A direct write would skip everything above.

## 13. Open questions

1. Which existing helper gives a dashboard route an idle signed-in KAS runtime
   with no chat, and can prove it is the owner's own process (§5)? If none fits,
   Phase 1 adds the smallest one.
2. While the switch is on, KAS sessions skip the warm pool (memory-skills-hooks
   spec). Is an idle KAS process usually up when the person opens the page, or
   do most people see the "Start a chat" line first? The §7 numbers answer this.
3. Can the engine's `_kiro/memory/update` return `revNumber` and accept an
   expected revision? Then the stale-edit check in §6.6 closes its gap. This is
   an engine change; engine-team issue to be filed.
4. Kiro's docs links: is there a stable anchor for the Memories view section?
