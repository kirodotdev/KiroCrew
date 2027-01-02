# Memory & Learning

Kiro Crew has persistent memory that survives across sessions. It remembers your
preferences, project context, daily activity, and corrections you teach it.

## Private member context

A member with Memory V2 receives its identity, permanent rules, current briefing,
manual preference/project anchors, and admitted project guides when a conversation
starts. Unchanged follow-up turns do not resend that complete snapshot. Changes
refresh it once; a replacement also retires guides removed from the current source
list. Resume, compaction and a new provider conversation restore it.

Rules, ownership and required source readability are checked on every turn, even
when no snapshot is resent. Missing declared files or oversized required guides
stop the turn rather than silently dropping instructions. Failed, cancelled or
empty attempts do not count as delivery. Native-loaded persona/resources are not
copied into the initial prompt again when their exact startup content is known.
Manual, auto and file-matched steering are not promoted to always-on guidance.
This does not erase text already retained in a conversation or change Global V1.

## Member database

Memory V2 keeps each member's learned facts, rules, experiences, daily summaries,
source history, revisions, text index and vectors in one SQLite database. A member's
stable identity selects that database; renaming a member or changing its provider
or project does not move learned memory. Manual persona, rules, briefing and project
guides remain documents. Preference/project anchors are owner-managed for V2.

V2 recall does not update access timestamps or repair storage. Missing or damaged
memory is reported without replacing it; manual member essentials remain usable.
Backups include the SQLite database and manual preference/project anchors. Restore
validates the same member identity and waits for live handles to close.

The file layouts and age tiers below describe Global V1 and legacy named V1.
V2 retains full daily summaries and revisions in its database without age pruning
or learned Markdown/JSONL copies. Its summaries, accepted facts, rules and source
receipt publish atomically; retries do not duplicate an acknowledged source span.

## Memory Types

### Preferences (`preferences.md`)

Your personal preferences — coding style, tools you prefer, communication
style. Until memory is migrated, the consolidator rewrites this file after ~30
messages. Memory is migrated on the first start that sets up vector memory, which
every install does (`memory.migrated`). From then on the consolidator keeps what
it learns about you as `pref.*` and `user.*` facts, and this file changes only
when someone edits it. Those facts reach a session as reference data, not as
rules (see [How instructions rank](#how-instructions-rank)).

The migration also copies bullets of the default workspace's `preferences.md`
into memory. Each copy is a `pref.*` fact or an episode holding the bullet's
text, and a bullet can end up with no copy. The migration leaves the file in
place, and nothing keeps the copies in step with it: a later edit of the file
does not change them. To change a preference, edit the file, then delete any
copy that is now out of date. On the Memory page (**Settings → Memory**),
**Forget** removes a copy of either kind; an episode is listed there under
**Experiences**.

### Projects (`projects.md`)

Active project context — what you're working on, key decisions, blockers.
Until memory is migrated, the consolidator rewrites it alongside preferences.
From then on it keeps project context as `project.*` facts, and this file
changes only when someone edits it.

### Daily History (`history/{date}.md`)

Conversation summaries organized by date. What a READ returns decays with age:
- Last 14 days: full detail (days 0–13)
- 14–60 days: first entry per day + count
- 61–180 days: date + entry count only
- 181–365 days: retained on disk, not returned by a read
- 365+ days: pruned automatically

The tiers above govern a dated READ (`read_recent_history`), not search: the
full-text index holds each history file's complete content, so `memory_recall`
can still surface a line from a day the dated read would have collapsed to a
count.

A new session carries none of these bodies either way. It carries a bounded index
of excerpts from the last three days (headings, bullets and each paragraph's
first line), and the body arrives only when `memory_recall`
asks for it.

### Narrowing a recall by kind and time

`memory_recall` also takes four optional arguments. Leave them out and the answer
is the one it always gave.

| Argument | Meaning |
|---|---|
| `kind` | `fact`, `episode` or `lesson`: return only that part of the answer. |
| `since`, `until` | Keep what was written in the half-open range `[since, until)`: an episode by when it was recorded, a fact by when its current value was set (rewriting a fact moves that time). An ISO date means midnight UTC, so "October" is `since=2026-10-01`, `until=2026-11-01`. |
| `as_of` | Keep what was valid at that moment, judged by the same validity check recall applies now. A fact with a validity window counts only inside it (`valid_from` up to, not including, `valid_until`), so a fact whose window has since closed is found by a date inside it. A fact with no window counts from when its current value was set, so one rewritten after that moment is not returned for it. |

Time filters apply to facts and episodes. Lessons are standing rules, so time
filters beside `kind=lesson` are dropped, and a timed query without a `kind` leaves
the lessons block out. A malformed or conflicting filter (an unknown `kind`, a date
that does not parse, `since` not earlier than `until`) is never a refusal: it is
dropped, the recall runs without it, and the answer carries a warning saying what
was ignored (a `Warning:` line from the tool, a `warning` field from the dashboard
route). Valid filters beside a dropped one still apply. A fact that was replaced or forgotten is removed from the store,
so `as_of` cannot find it; its history stays in the revision log. Pages from the
Markdown notebook carry no dates, so a timed query does not search them. The
filters narrow the ranked candidates: a date range asks for the best matches inside
it, not for every record in it.

### Choosing how to search

`memory_recall` takes an optional `mode`. Leave it out (or pass `auto`) and the
answer is the ranked one above. The other modes list up to 8 whole rows, each
with the date it was recorded, and take no filters:

| Mode | Lists |
|---|---|
| `words` | Rows holding every word of the query, in the order the Memory page's word search lists them. When no row holds every word, the rows holding the most of its words, most first, with a line naming the words no row holds. A word that redacting the query changed is not quoted; the reply says one was left out. When the query names an identifier (a PR or issue number, a bare number of five or six digits, a SHA, a version), the rows that mention it come first in either list, newest first; a bare four-digit number, often a year or a port, does not change the order. |
| `meaning` | Rows closest in meaning to the query, in the order the Memory page's meaning search lists them. |
| `exact` | Rows naming an identifier in the query (a PR or issue number, a bare number of 4 to 6 digits, a session key, a SHA, a version, or a memory's id as a reply prints it, such as `[memory:key:<key>]`), newest first. A fact named by its id comes before the rows that only mention its key. For a PR or issue number, rows that write it as one come before rows that only hold the number. An identifier no row names gets the line "No stored memory mentions …". |
| `latest` | Rows holding every word of the query, newest first by the date each was last written or confirmed (an experience's creation; a fact or lesson's last write, which a write of the same value also moves). The newest row is not proof that a value is still current. |
| `browse` | Fact and lesson rows whose key starts with the query, by key. |

These modes list only rows ordinary recall could show the session: retired,
superseded and blocked rows, and lessons scoped to another project, are left out.
Each mode reads every such row before it answers, so "none" means none of them.
When a list is cut, its last line says, where the order makes it true, whether the rows not shown are older or newer than the ones shown.
On a very large memory, or a busy computer, that read can run out of time. Any
`memory_recall` that runs out of time is asked once more after a pause of up to
2 seconds; the reply to that second ask, an error included, ends with the line "Asked twice: the
first search ran out of time." (an `auto` reply carries `asked_twice`). When the second
ask runs out of time too, the call fails with "Memory recall timed out twice:
memory search is busy or slow", says nothing about the rows, and tells the agent
that this does not mean there is no memory and to call again in a minute. Such a
call takes about 20 seconds instead of 9. When the tool's own wait for the
gateway runs out first, it is not asked again and says the same, once.

Every `memory_recall` result that came back from the search says how many
seconds the call took: a mode's reply ends with a line such as "Took 0.4 s.",
and the default answer carries it as `took_seconds`. A call refused before the
search runs, such as a filter passed with a mode, has no time to report.

After an agent uses a recalled memory, it can rate that memory with `memory_rate`: `helped` or `wrong`. With `wrong`, it can also name the memory that replaced it. A rating does not change the order of recall results yet.

The modes work on a Bot's memory. A session with no Bot also keeps a notebook,
which these modes do not read, so there they are refused and `auto` is the way
to search. The same holds while a memory provider is on: its rows are not in
the read.

### Opening one memory

Every listed row starts with `[memory:<id>]`. `mode: "open"` with that `id` (and
no query) returns the one memory and, for a Bot's own memory, the quote stored
with it and the conversation turns it was recorded from: two turns before and after, at most 20 turns, each
cut to 600 characters. Use it to see why something was decided or what exactly
was said.

Turns are shown only for a Bot's own memory, and only while the conversation
they came from can still be read by that Bot. Otherwise the reply is the memory
with one line saying why there are no turns: the conversation is
no longer available, the turns were rewritten later, the fact, lesson or experience
was edited after it was recorded, or the memory has no recorded position (older
memories have none).

If a provider replaces or adds to your session's Crew memory, use `mode: "auto"`;
`open` is unavailable. For a notebook page (`markdown:` id), `open` returns only a
notice. Read the page snippet in the recall reply that listed it.

### Lessons

Corrections and rules you teach Kiro Crew. Two ways to create:
1. **Explicit**: say "remember to always use pytest" → saved immediately
2. **Implicit**: correct Kiro Crew during conversation → extracted during consolidation

Member lessons live in the member's SQLite database. Global V1 also supports the
legacy `lessons.jsonl` fallback when vector memory is unavailable.

Lessons have two scopes inside the memory store that holds them:
- **Global** (default): applies in every workspace of the sessions that use that store
- **Repository-scoped**: an optional `repo_scope` path fragment restricts a lesson to sessions whose active project is inside that repository tree

Each lesson records its `source`, the writer that saved it: `user_explicit` for a
lesson saved on purpose through `learn_add`, the dashboard or `kirocrew learn add`,
`consolidation` for one extracted from a conversation. `learn_list` and the
Lessons table on the Memory page show it.

### Bracketed names in saved text

A saved lesson, fact or experience can hold a bracketed name from the table
below. When Kiro Crew builds the blocks in that row, it writes `[marker-removed]`
in place of the name. The stored lesson, fact or experience keeps its text.

| Saved | Blocks | Names |
|---|---|---|
| A lesson | `[Learned corrections` and `[Learned experience` at the start of a session, the same blocks sent again after a compaction, and the lessons added per message (`memory.inject_lessons_per_turn`) | `[PERMANENT RULES]`, `[Skill:`, `[Learned corrections`, `[Learned experience` |
| A fact | `[Semantic Memory` and `[Task facts` | `[Semantic Memory`, `[Task facts`, `[Episodic Memory`, `[Memory tools]` |
| An experience | `[Episodic Memory` | `[Semantic Memory`, `[Task facts`, `[Episodic Memory`, `[Memory tools]` |

For example, the lesson `Rules in the [PERMANENT RULES] block come first` is
placed as `Rules in the [marker-removed] block come first`. A fact whose value
is `the [Task facts] block is built first` has it placed as
`the [marker-removed]] block is built first`: the name `[Task facts` ends
before the closing bracket, so that bracket stays. Letter case makes no
difference to these names. More names are replaced than the table lists:
`[MEMBER IDENTITY]` in a lesson is one.

To have the agent read one of the table's names in these blocks, write it
without the square brackets: `PERMANENT RULES`, `(Task facts)` or
`` `Task facts` ``.

## How instructions rank

Steering, preferences, lessons and memory reach a session as separate blocks, and
each block states how much weight it carries. When two of them disagree, the
order is as follows, except that nothing ranks preferences (3) against lessons (4):

1. **The current user message.** Every stored block says that stored inferences
   do not override the current user.
2. **Steering files and the agent's own prompt.** The harness loads them as
   standing instructions; see [Steering files](steering-and-hooks.md).
3. **Preferences** (`preferences.md`). Injected as rules: "Preferences in the user
   preference document remain rules."
4. **Lessons.** Injected as retained rules, filtered to the session's repository
   and capped by the context budget. Lessons tagged with `applies` rank ahead of
   untagged ones; within that, ranking is by relevance, whatever the `source`.
5. **Semantic memory, experience, the activity index and recent-session
   snippets.** Reference data, not instructions. This tier holds the `pref.*`
   and `user.*` facts that consolidation learns about you, and the copies the
   migration made of `preferences.md` (see Preferences above).

Switches that change what is written or injected:

| Key | Writes | Injection |
|-----|--------|-----------|
| `memory.persistence_enabled: false` | No automatic writes | Stored memory and lessons withheld |
| `memory.writes_enabled: false` | No automatic writes | Unchanged |
| `memory.lesson_extraction_enabled: false` | No extracted lessons; other writes and `learn_add` unchanged | Unchanged |
| `memory.kind_routing: "enforce"` (default) | Consolidation skips a `state` fact; facts and events are written as before (`"off"` writes every fact) | Unchanged |
| `memory.pref_kind_routing: "enforce"` | Consolidation is told `pref.*` and `user.*` are only for your own preferences and who you are, and skips a `pref.*` or `user.*` item that is the status of tracked work (`"shadow"` only counts; default `"off"` does neither) | Unchanged |
| `memory.extraction_instructions: "<text>"` | Consolidation is asked to follow your text about what to keep and what never to store; an empty value (default) changes nothing | Unchanged |
| `memory.lesson_origin_gate: "enforce"` (default) | A lesson from turns no person sent is saved as an `on_topic` finding, never a standing rule, and without its NOT clause: re-saving a rule that is already stored attaches the new clause to the stored row and keeps that row's tier, so the clause would reach a standing rule; a span with a message from you keeps its tiers, and judging each lesson by your own words is `memory.lesson_tier_policy` (`"off"` lets such a lesson keep the tier it was given) | Unchanged |
| `memory.fact_origin_gate: "enforce"` (default) | Consolidation of turns no person sent writes no `pref.*` or `user.*` fact and, on an install whose memory is not yet migrated, leaves the preferences file alone; `project.*` facts and episodes are written as before (`"off"` writes them as before) | Unchanged |
| `memory.defer_unattended_consolidation: true` | An automatic consolidation pass over turns no person sent waits, with no model call, for a pass that includes a message from you, and runs anyway at 120 waiting rows or once the oldest is 24 hours old; a manual consolidate and messaging-channel sessions never wait, and nothing waits while `memory.fact_origin_gate` or `memory.lesson_origin_gate` is `"enforce"`, the default of both (default `false` consolidates as before) | Unchanged |
| `memory.lesson_tier_policy: "enforce"` | A new consolidation lesson is a standing rule only when your own words in a message say what the rule says; otherwise it is saved as an `on_topic` finding (`"shadow"` only counts, with one extra small model call per pass that has an `always` lesson; default `"off"` does neither) | Unchanged |
| `memory.lesson_fold: "enforce"` (default) | Unchanged | A rule that repeats another one takes no room in the rule block; the block says how many were folded, `learn_list` shows all, and rules you taught are never folded (`"off"` keeps every copy) |
| `memory.rule_authority_order: "enforce"` (default) | Unchanged | Rules saved as yours (`learn_add`, dashboard, CLI) come first in the rule block, then inferred rules (`"off"` keeps the old order; `"newest_first"` also puts your 5 most recently saved or changed standing rules at the head of the block, newest first) |
| `memory.member_lesson_dedup: "enforce"` (default) | A private store skips a lesson that copies a stored one, and retires a new near-copy of a rule you taught, or of a newer one, before a dashboard turn sees it (turning it off restores them); a near-copy of an older inferred rule is kept and the rule block shows the newer one; lessons you taught are never folded (`"off"` keeps every copy) | Unchanged |
| `memory.relevance_rule: "enforce"` (default) | Unchanged | Past findings, task facts and project and history sections join a new session only when they share a word of 3 or more letters, or a two-character Chinese, Japanese or Korean pair, with your first message; a fact also needs the private store's evidence check. The rule block is unchanged (`"off"` lets any shared word in, even a short one) |
| `memory.dream: "propose"` | While no chat runs, an offline pass lists copies, near-copies, work status, old untagged rules, experiences no chat used for 30 days, and groups of three or more rules that say one topic in different words that it would clean up; read the list with `kirocrew memory dream list`, and mark a sample agree or disagree with `kirocrew memory dream label`. Nothing is applied, and lessons you taught are never proposed for change | Unchanged |
| `memory.inject_memory: false` | Unchanged | Stored memory block withheld |
| `memory.inject_lessons: false` | Unchanged | Lessons and user-profile blocks withheld |

Incognito sessions still read stored memory but write none, and Temporary
sessions neither read nor write it, whatever these keys say. The keys apply to
every surface (dashboard, channels, cron, sub-agents) at once, where a memory
mode is chosen per session.

To withhold stored memory and lessons from one agent only, set
`"includeCrossSessionContext": false` in that agent's spec: its sessions are
built as if `memory.inject_memory` and `memory.inject_lessons` were both off.
Nothing is written differently, and `memory_recall` still answers an agent
whose tools include it
([Agent Spec Field Reference](agent-spec-fields.md#session-context)).

To see what the `"shadow"` (and `"propose"`) stages above have recorded, run
`kirocrew memory shadow report`. Per stage it prints the flag, when its window
started, the days and session starts seen against the bar (14 days and 200
session starts), and how many items the new policy would change. It shows
counts only, never memory text, and writes nothing. `--stage <name>` adds counts
by day, `--since 7d` or `--since YYYY-MM-DD` moves the start, `--store <name>`
reads another store, and `--json` prints the same data as JSON. Only `shadow`
counters and sampled fields count; Dreaming keeps `propose`.

Each stage also gets a miss rate and a verdict. A row a stage would drop counts
as missed when something later shows it was needed: a `memory_recall` that
returned it, or a `learn_add` close to it (cosine above 0.85). A render stage
counts only that session's later events; a write stage counts any later one. A
small hashed sample of rows the stage keeps is scored the same way, as a control.
The verdict is `wait` until 14 days, 200 session starts, a control sample and at
least one outcome line exist,
then `pass` when the miss rate is at most 1 in 100 and no higher than the
control's, else `fail`. While any stage flag is on, recalls and `learn_add`s write
small outcome lines with memory keys and a session hash only, never the query or
the rule; incognito and temporary sessions write none. If a window starts
partway through a UTC day, the report excludes that day from counters, samples
and session starts and reports the next UTC midnight as `window_start`. This
conservatively undercounts readiness by at most one day, avoiding counters that
mix policy versions. A start exactly at UTC midnight keeps that day.

`memory.inject_lessons_per_turn` adds lessons rather than dropping them, so its
row reads the other way round. Seen is the turns it checked, a session's first
message included, and changed
is the lessons `enforce` would have added. Its miss is a would-add lesson that
the same session later recalled or re-taught: a lesson `off` held back that the
session needed. Its control is a hashed sample of the session-start lessons,
scored the same way. It passes when at least one would-add lesson was needed and
its rate is no lower than the control's. A line under the table counts the
would-add lessons by tier and source, including `legacy` rows labelled
`user_explicit`.

`memory.lesson_topic_index` is read the same way round. Seen is the sampled
session starts whose rule block left rules out, and changed is the rules the
index would name. Its miss is a rule in an indexed topic that the same session
later recalled or re-taught; its control is a hashed sample of the session-start
lessons. Under `shadow` the model sees no index, so these recalls are the
baseline `enforce` should beat. A line under the table gives the sampled topics,
rules and characters, and splits the misses into recalls and re-teaches.

To try the index locally: `kirocrew config set memory.lesson_topic_index shadow`,
then `kirocrew memory shadow report --stage lesson_topic_index` after some
sessions. `enforce` shows it; `off` turns it off again.

To see which stored lessons no recorded prompt has carried, run
`kirocrew memory shown`: per group it counts them stored, shown and never
shown, and lists up to `--limit N` (default 20) of the never-shown ones.
It also counts, per stored lesson, how often a newly taught lesson came
close to it (in any scope), and lists up to `--limit N` of them.
`--since`, `--store` and `--json` work as above. Prompt receipts: dashboard
turns only; a re-teach is also recorded for a lesson saved outside a chat turn.

## Memory Modes

Each session can operate in one of three memory modes:

| Mode | Reads Memory | Writes Memory | Consolidates | Use Case |
|------|-------------|---------------|-------------|----------|
| **Persistent** (factory default) | ✅ | ✅ | ✅ | Normal work |
| **Incognito** | ✅ | ❌ | ❌ | Sensitive tasks — reads context but blocks learn_add and consolidation |
| **Temporary** | ❌ | ❌ | ❌ | Isolated experiments — no memory interaction at all |

A fork can be more private than the chat it comes from: a reply's **More** menu
offers **Fork as incognito** and **Fork as temporary**, listing only the modes
stricter than the chat's own. The new chat keeps the conversation up to that
reply, and nothing done in it reaches memory or lessons. A fork is never less
private than its chat.

For new dashboard chats, choose the default under **Settings → Chat → Sessions →
Default Memory Mode**. The choice is stored as
`dashboard.default_memory_mode`. An explicit Incognito or Temporary choice still
wins for that chat. App-owned chats, messaging channels, cron jobs, and direct API
callers keep their own mode selection and do not inherit this dashboard preference.
If `config.json` or its `dashboard` section cannot be read, new chats fail closed
to Temporary until the file is fixed and the gateway restarts.

Set via the dashboard Welcome view (ghost button), the mode icon in the chat
header, Slack (`!incognito` / `!temporary` prefix), Telegram (`/incognito` /
`/temporary`), or Discord (`!incognito` / `!temporary`, or the same names in its
`/` menu). Telegram spells them as commands because it has a command grammar;
the modes, the guarantees and the durability are the same on all three channels,
and each accepts a question after the modifier to mark the conversation and answer
in one message. On a chat channel the mode is Kiro Crew's alone: the agent process
is not told about it, so ACP frame recording, when it is on, still records the
conversation, and a Claude Code agent still uses its own automatic memory. The gateway keeps one small record per private conversation and
retains at most 10,000 of them; if that limit is ever reached, a modifier on a
conversation that is not yet private is refused with a message saying so, and the
message it was attached to is NOT processed -- it is never run with the mode
silently dropped, and no existing private conversation is forgotten to make room.
Conversations already private keep their mode and can still be tightened.

Every dashboard mode keeps its chat history. An Incognito or Temporary dashboard
chat is saved under Older Sessions (the footer at the bottom of the Sessions
list) exactly like a Persistent one, so you can reopen it -- before or after a
gateway restart -- to look up a question you asked or a command you ran.
Channel-origin Incognito and Temporary chats are still not written to session
history. What the two restricted modes withhold is learning FROM the chat: nothing
in it is consolidated
into memory, no lesson is written (including lesson deletion), no session summary
is generated, and it is never written into a workflow or task snapshot. Incognito
still reads your existing memory into the chat; Temporary additionally blocks
memory reads, including learned lessons and memory preference/history injection,
so it starts from a blank slate. Manual member persona, rules and project context
remain available without opening memory. The agent's own chat-history tools
(`search_chat_history`, `get_chat_session`, `list_sessions`) never return an
Incognito or Temporary chat, so what you said there does not reach another
session.

## Teaching Kiro Crew

Just tell it naturally:
- "Always use dark mode"
- "Never use `rm -rf` without confirmation"
- "Remember that our team uses pytest-asyncio strict mode"
- "Prefer ruff over flake8 for linting"

Kiro Crew saves these via the `learn_add` MCP tool. View them with `learn_list`
or in the Lessons table of the Memory page (**Settings → Memory**).

To change whether a saved lesson applies in every session that uses its memory
store (`always`) or only when the task is about it (`on_topic`), ask Kiro Crew: the `learn_update` tool
changes that one setting in place and keeps the lesson's wording and history.

### Pinned memory

Pinned memory is on by default; the switch in **Settings → Memory**, which carries
a Preview badge, turns it off.
While it is on, a chat can pin memories it already has: a fact, a lesson or a past
event from the chat's own memory (Global memory for an ordinary chat, the bot's own
memory in a bot's chat). Tell the agent what must not be forgotten for the rest of the
chat; it pins that memory, or saves it first and then pins it. Every time the chat is
compacted, each pinned memory is sent to the agent again as it reads now, so an edit
on the Memory page shows up there. A pinned memory that is deleted is no longer pinned,
and the chat says so once; the chat also says once when a pinned lesson was replaced by
a newer one (the newer one stays pinned), or when a pinned memory has expired (it is
still sent). A line in the chat shows each memory pinned or unpinned. Press the line of
a memory that is still pinned to read it whole in the chat's side panel, under
**Pinned memory**, which lists every memory the chat pins now, newest first. A chat forked from
this one keeps its pins when it uses the same memory. A chat can pin as many memories
as it needs; when all of them together are too much to send, the most recently pinned are sent, and the agent is told which were left
out so it can unpin the ones the chat no longer needs.
The agent is told the feature is on, and is reminded to pin what matters as the
chat nears compaction and to tidy once its pins near the size that can be sent.
When you correct the agent and it saves a standing rule as a lesson in that turn,
the lesson is pinned to the chat at once, and the chat shows one **Pinned** line.
A chat that starts a worker chat can pin its own memories onto that worker when
both use the same memory; the worker cannot unpin those.
Pinned memory works in ordinary chats and bot chats. It is not available in
scheduled (cron) chats, in a chat connected to Slack or another channel, or in a
chat saved in an old format; use an ordinary chat. In an incognito chat the agent can
pin and unpin memories you already have but saves no new one; a temporary chat
keeps no pins.
Turning the switch off again stops it and keeps the pins;
[Configuration](configuration.md) names the setting.

## Workspaces

Markdown memory is workspace-scoped: each workspace stores `memory/preferences.md`, `memory/projects.md`, and `memory/history/{date}.md` beneath its workspace directory. Legacy JSONL lessons are also workspace-local; vector memory defaults to `memory.db` under the Kiro Crew data directory. Lessons are global unless their optional `repo_scope` restricts them to a project tree.

## Vector Memory

The vector-memory subsystem is always enabled:

- **Semantic memory**: structured key-value store with confidence scoring
- **Episodic memory**: conversation fragments searchable by meaning
- **Embeddings**: Qwen3-Embedding-0.6B running in-process by default (no Ollama
  or any other server to install — the runtime is bundled; no data leaves your
  machine). An Ollama server can serve them instead; see
  [Using an Ollama server](#using-an-ollama-server).

The embedding model (~610MB) downloads automatically in the background the
first time the gateway starts, over HTTPS from the Kiro Crew CDN — failed
downloads retry automatically with backoff, and again on the next gateway
start; the Memory tab shows download progress. Once downloaded, the model
loads in the background too, so nothing ever waits on it. While the model is
downloading or loading, memory falls back to keyword search and switches to
semantic search as soon as the model is ready — no restart needed. Requires
~610MB disk for the model and ~700MB RAM once the model is loaded. The model
loads when something first needs a vector and unloads after 60 minutes without
one, or after 10 minutes on a machine with 16 GiB of memory or less
(`memory.embedding_idle_evict_secs`, `"auto"` by default, `0` keeps it loaded, a
number you set is always kept). On such a machine, opening, typing in or sending
to a chat, and any channel message, load it again before your message needs it;
elsewhere the first search after an unload waits a few seconds for it. Background work (filling in
missing vectors, consolidation) never holds up your message: your search runs
first and the background text starts over.

The bundled model is `qwen3-embedding:0.6b` (1024 dimensions). `KIROCREW_EMBED_MODEL_URL` overrides `memory.embed_model_url` for the download URL; `KIROCREW_EMBED_MODEL_PATH` or `memory.embed_model_path` selects a local GGUF instead of the bundled model.

### Using an Ollama server

A machine short on RAM, or one that already runs Ollama on a GPU, can embed
through an Ollama server instead of the bundled model:

```bash
kirocrew config set memory.embedding_provider ollama_http
kirocrew config set memory.ollama_model nomic-embed-text
kirocrew config set memory.embedding_dim 768   # the model's output width
kirocrew restart
```

`memory.ollama_url` defaults to `http://127.0.0.1:11434`. The server must list
the model in `/api/tags` (`ollama pull nomic-embed-text`). Kiro Crew calls
`/api/embed` with `truncate` on, so the server cuts an input longer than the
model's context instead of failing it.

- **Your text goes to the server.** A loopback URL keeps it on this machine. To
  use another host, set `memory.ollama_allow_remote` to `true` and give an
  `https://` URL; a plain `http://` remote host is refused. An SSH tunnel to a
  loopback port is the simplest way to reach a server elsewhere. A WSL gateway
  on the default NAT network cannot use a plain `http://` host address for the
  Windows host; set `networkingMode=mirrored` in the Windows `.wslconfig`, so
  Windows Ollama answers on the distro's `127.0.0.1`.
- **Switching re-embeds everything.** The vector space is `ollama:<model>` at
  `memory.embedding_dim`, so switching provider or model regenerates every
  stored embedding in the background, the same as a model change in Settings.
  Moving the server to another URL does not.
- **A server behind IAM.** For Ollama behind API Gateway (or another endpoint
  that wants AWS Signature Version 4), set `memory.ollama_auth` to
  `aws_sigv4` and `memory.ollama_aws_region`. Every request, the readiness
  check included, is then signed. Credentials come from the AWS default chain,
  or from the profile named in `memory.ollama_aws_profile`; config stores only
  names. `memory.ollama_aws_service` defaults to `execute-api` (API Gateway).
  A request that cannot be signed is not sent. Signing needs botocore
  (`pip install "boto3>=1.34,<2"` in a source install).
- **When the server is down, memory falls back to keyword search**, and picks
  vectors up again once the server answers. The log warns once per outage.
- **The width must match.** If the model returns vectors of another width,
  embedding stops and the log names the `memory.embedding_dim` to set; set it
  and restart.
- With `ollama_http` the bundled model is not downloaded at startup, and
  `memory.embed_model_path` is ignored.

## Rebuilding vectors after a model change

In Memory settings, use the warning's link to Embedding Model, then apply the
model again. Applying the same file is supported. This rebuilds vectors even
when an earlier apply missed a closed member store. Saved memories are retained;
keyword search remains available while vectors are rebuilt.

The request survives a gateway restart. Open stores are repaired first. Closed
or unavailable stores are reported as deferred and handled by explicit maintenance. A loaded
model does not mean every store has finished rebuilding. An unknown repair scope
means some stores could not be checked, not that they are empty or repaired.

Known setup warnings and errors follow the dashboard language. Paths and system
error details remain exact. Older servers and unknown status codes retain their
original diagnostic text.

## Consolidation

Kiro Crew automatically consolidates conversations into memory:
- **Preferences/projects**: every 30 messages per session. The pass writes
  `pref.*`, `user.*` and `project.*` facts; only an install whose memory is not
  yet migrated also rewrites `preferences.md` and `projects.md`
- **Daily history + lessons**: after 3 hours idle per session (`memory.history_idle_hours`).
  A chat that never goes idle, such as a Bot with a heartbeat, gets it once its oldest
  message not read yet is that old. The next pass goes on from where the last one
  that finished stopped

No manual action needed — it happens in the background. The manual trigger
(**Summarize now** on the Memory page, **Settings → Memory**, or `POST /api/memory/consolidate`) refuses
an Incognito or Temporary session with a 403 no matter which session triggers it,
and the background paths skip those sessions — including a Slack, Telegram or
Discord conversation marked incognito or temporary, whose mode is recorded in the
conversation's own transcript header so it holds across restarts — so the mode table above holds
for every route. Summarize now reports those sessions as skipped, not failed.
A real failure shows as an error notice with the server's reply and a link to
the affected session; press Summarize now again to retry. The button writes
summaries into memory and leaves your conversations untouched.

## Reading Memory Programmatically

The markdown layer is readable through the CLI, so consumers depend on an
interface rather than the on-disk layout:

- `kirocrew memory show [preferences|projects|history]` — print the markdown
  layer (all three when no target is given). `--format json` returns structured
  entries with `path`, `updated_at`, and `content`; `--since YYYY-MM-DD` limits
  history to days on or after that date.
- `kirocrew memory export --include-markdown` — add a `markdown` collection to
  the JSON export. Without the flag the export shape is unchanged.

Both run non-interactively (no TTY or editor needed), so they work from
scheduled jobs.

## Checking and Moving Memory from the CLI

- `kirocrew memory stats` — counts for the default store: active and deleted
  facts and episodes, how many episodes have embeddings, and the search index.
  Rows that wait for embeddings are still found by keyword search.
  `--store <name>` reads a named store instead; `memory list` and
  `memory search` take it too (a named store's search covers its episodes,
  not the default store's markdown history).
- `kirocrew memory audit` — scan every memory store for suspicious content,
  such as text that tries to give the agent instructions. It lists each finding
  with its store, or says memory is clean.
- `kirocrew memory import <file> [--store <name>]` — load a file written by
  `kirocrew memory export` into the default store, or into the named one. The
  file is checked before anything is written; a bad file imports nothing and
  exits 1. A skipped row is explained on stderr (a fact's key must start with
  an allowed prefix such as `pref.` or `project.`), and an import that landed
  none of the file's rows exits 1. The `markdown` collection is never imported, and a private Bot (V2)
  store refuses the import: use the dashboard copy, which keeps provenance.
  Embeddings are built later by the gateway; `memory stats` shows the progress.
- `kirocrew memory import-text <file> [--store <name>] [--yes | --dry-run]` — save what
  another assistant wrote about you: one fact per line or bullet (200 per run, file up to
  256 KiB). It lists facts the default store, or the named one, does not hold and you have
  not forgotten, and saves the numbers you confirm (`--yes`: all; no terminal: none). It
  never replaces a stored fact and makes no network or model call. `--store` is checked
  like `memory import --store`: a private Bot (V2) store is refused.

## Comparing Memory Providers

You can compare memory providers, Crew's own memory included, on public benchmarks or
on questions drawn from your own memory, through the owner's
`/api/memory/provider/bench` routes. A plan shows which providers run, whether each
keeps data on this machine, how the test data is cleaned up, and how many model calls
answering and grading may take. Nothing runs until you start the planned run.

- A run writes only to throwaway test stores, never to the memory you use.
- Benchmark data is downloaded when first needed, from a fixed upstream version.
- "Your own memory" works on a read-only copy. Anything that looks like a secret is
  dropped from the copy, not masked. A provider that keeps data elsewhere gets the copy
  only after you tick the box for that run.
- Results keep ids and scores, not your memory's text.
- An agent cannot start a run: there is no tool or CLI command for it.

## Editing Memory

- **Dashboard**: **Settings → Memory**, then edit preferences.md or projects.md
- **Chat**: ask Kiro Crew to remember or correct a fact through its memory tools
