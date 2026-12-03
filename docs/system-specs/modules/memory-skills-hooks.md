# Memory, Skills & Hooks Modules

<!-- docs-lint: defines SessionTagsChanged -->
<!-- docs-lint: wrong-on-purpose has_email -->

## Overview

Memory V2 is a development-stage replacement with one stable `member_id` mapped
to one stable `store_id` and one managed SQLite database. Facts, learned rules,
episodes, learned history, source spans, revisions, full-text search, embeddings
and vector validity belong to that database. Manual persona, rules, briefing,
preference/project anchors and project guides remain owner-managed documents.
Global V1 and legacy named V1 retain their existing files, algorithms and
retention policy; startup admission is bounded as described below.

See also: [context management](../../architecture/context-management.md), which
restates what memory, lessons and skills contribute to the model's context.

The frozen `ExecutionContext(member_id, store, selection_kind, template_id,
memory_mode, app, selection_name, selection_revision)` in the owning session, run or scheduled-job record is the
routing authority. Admission resolves it once before awaiting preparation.
Display names, provider templates and project paths cannot select a store.
New member IDs exclude both live member IDs and retained store owner IDs, so
deleting and recreating a name cannot reinterpret an earlier execution's identity.
The one way a kept identity gets a live owner again is explicit: a create that
names an ownerless kept V2 store (`adopt_memory_store` on `POST /api/agents`, the
New Bot dialog's Memory choice) binds the new crewmate to that store's recorded
`owner_member_id` (`member_memory_adopt`). Nothing is copied and
the database identity is unchanged; only the record's display `owner_member`
follows the new name. It is refused unless no crewmate holds that id or binds the
store, no legacy crewmate derives that id as its slug, the database identity is
exactly `(owner_member_id, store)`, and no kept chat-thread binding under the slug
is keyed by a former name only. A name match never adopts. Adopting deliberately
reuses that identity, so everything keyed by the member id or its slug (the kept
chat thread, member rules, goals, activity) follows the new crewmate too; this is the
one exception to the rule above, and only an explicit owner action takes it. The
delete removed the goal check-in jobs, so the create turns off any check-in switch
the goal record still has on (`turn_off_kept_check_ins`) instead of re-creating them.
The create's locked write re-checks that no crewmate on disk binds the store,
holds the id, or (with no member id) derives it as its slug. The thread key is
the deleted crewmate's too, so before anything is published the create closes a
DM slot still live on it (`retire_stale_member_slot`), after clearing every
approval grant on that thread's session, open DM or not (a linked workflow slot
outlives a closed DM). It is refused (409 `member_thread_busy`) when the grants
cannot be cleared or the close fails: the next open pins the thread to the new
name and seeds its approval from the new record, never the deleted one's grants.
A refusal from the adopt's own checks of the store (owned, missing, unreadable,
or no longer matching its record) is 409 `adopt_memory_unavailable`, the one
code the New bot dialog answers by dropping the pick and re-reading the list; a
failure after those checks (the workspace, the database writes, the locked
config write) keeps `member_memory_unavailable` and the pick. Only the gateway holds that slot, which is why the CLI
create has no adopt option. Every delete that keeps a V2 store
(`DELETE /api/agents/{name}`, `kirocrew agent delete`, the installed-agent sync
prune) stamps the name the Bot showed on the record (`former_owner`), so the
offer names it as the user knew it rather than by its config key; an adopt
clears it.
Manual context resolves captured member IDs strictly; only explicitly named member
inputs resolve configured aliases, never as a fallback for a missing captured ID.
Cross-member `target_member` dispatch follows existing tool, delegation and app
permissions; omitted targets inherit the parent, and continuations retain their
saved context. A provider conversation requires a new session to change member.

Member memory is not an adversarial same-host confidentiality boundary. Prompt
instructions and filesystem allow/deny policy reduce mistakes; managed database,
WAL and SHM files cannot be edited through agent file tools, and glob omits managed
state. There is no separate memory binding registry, session/run grant, PID proof,
HMAC proof, hidden filesystem view or private-memory platform refusal. Ordinary
transport authentication, owner/app authorization, credentials, SEL integrity,
mandatory enterprise policy and host sandbox controls still apply.

Startup admission keeps stable preferences, the activity index and applicable rules
in the first turn. With `memory.inject_activity` on (the default) that turn also
carries the budgeted `[Memory activity]` block (projects, daily history, task facts,
episodes); with it off, and for anything the budget omits, earlier activity is
retrieved explicitly through `memory_recall`, as specified below.
This applies to Global V1 and named V1 without converting them into member stores.

Built-in named-store writes run gateway-side. The ordinary Linux/macOS sandbox
therefore exposes `memory_stores/` read-only, while allowing cross-member reads.
For Linux's directory mount, an absent root is created empty without provisioning
a database or changing member configuration. Existing named V1 root links remain
supported and Global V1 paths are untouched. This is an integrity rule only where
the ordinary sandbox is active, not a memory confidentiality or universal write
guarantee; sandbox-off code, external host tools and pre-existing writable aliases
remain outside it. No per-member sandbox machinery is introduced.

Manual member essentials resolve directly from canonical member identity without
opening SQLite. Their template path follows `agent.spec_pins` through
`agent.session_agent_spec_path`, with project scope ahead of user and mate scope;
the prompt reader and read-only side-session base use the same selected template.
The optional learned-rule block can report member-memory
unavailable while manual essentials remain usable. Incognito allows reads and
blocks all learned writes; Temporary neither reads nor writes memory, including
lessons. Ordinary V2 recall writes nothing on the read path: it does not touch
access timestamps, reconcile metadata, rebuild indexes or repair model signatures.
The one thing it records is use, off that path (see *V2 recall use* below).
Explicit maintenance owns derived-vector repair. Validity and exact content/model
checks remain necessary before publishing a vector.

`create_member_database(path, member_id=..., store_id=...)` exclusively provisions
a new database. `open_member_database` uses SQLite `mode=rw`, validates the stored
identity, format and required schema, and never creates or migrates a database;
it only adds the search path index once to a store made before it (see *V1 keeps
its existing lineage*). `read_member_database_identity` inspects an existing
database read-only. Missing, corrupt, mismatched and unsupported files produce
an error and retain their bytes.
Its full check (`PRAGMA quick_check`, which reads every page) runs once per file
state: a passed answer is kept per resolved path while the database and its
non-empty `-wal` keep the same device, inode, size, mtime and ctime, so a
replaced, rewritten or damaged file is checked again; a failure, and an identity
string over `_IDENTITY_CACHE_MAX_CHARS` (256), is never kept.
Admission normalizes missing or corrupt database errors from the selected SQLite
driver to member-memory unavailability, without falling back to Global memory.
Admission uses the identity reader's selected driver, including its stdlib fallback
when a bundled `pysqlite3` package is incomplete.
The identity check is an integrity check of canonical admission, not another
authorization system. This format has no old-V2 compatibility, migration or
feature rollback framework. Real existing data is preserved. Routine online
backup, staged restore, startup recovery and live-handle coordination remain.

Opening V1 retains its established additive metadata reconciliation and latest-20
accepted revision retention. V2 retains all fact/rule/episode revisions and learned
daily history, without duplicating the full daily body on each history edit.
Consolidation publishes its accepted records, proposals, history, FTS projection
and durable source-span receipt in one SQLite transaction. A retry after a lost
transcript acknowledgement reads that receipt and acknowledges only the committed
span, even if later messages have arrived. Receipts retain the original total,
message count and canonical-content SHA256 rather than another transcript copy;
an edited or shortened prefix refuses acknowledgement. Receipts are not pruned.

### Canonical routing and storage module map

- `execution_context.py` owns frozen `ExecutionContext` and `MemoryStoreRef`,
  decoding the owning record, member ID lookup, session capture and inherited
  mode tightening. It carries routing data; ordinary auth remains independent.
- `memory_stores.py` resolves configured store paths and explicit member creation.
  `members.py` owns persisted member IDs and manual member documents, through its
  `members_parts/member_space.py` and `members_parts/prompt_layers.py` owners.
- `memory_schema.py` defines the authoritative member tables.
  `vector_memory_member.py` owns exclusive creation and strict open, and
  `VectorMemoryStore` (`vector_memory.py`) the store's one connection and lock.
  Learned reads/writes, FTS and vectors run on that connection, split between the
  store and the `vector_memory_runtime/` modules it delegates to (see
  [Store composition](#store-composition-vector_memorypy-and-vector_memory_runtime));
  `memory_record_metadata.py` maintains revisions, proposals and provenance;
  `memory_reconcile_child.py` runs its full reconcile pass in a child process.
- `memory.py` is the facade for manual documents and learned history. V2 learned
  operations delegate to its admitted SQLite handle; V1 keeps its file layout.
- `history_consolidation_pass.py` (`HistoryConsolidator._consolidate`, bound
  through the `history_consolidation.py` facade) publishes a member span
  atomically and recovers its receipt. `context.py` and `member_essential_context.py` assemble manual context
  from the captured member, with an optional SQLite learned-rule component.
- `member_memory_backup.py` and `memory_startup.py` coordinate ordinary backup,
  staged restoration and connection lifetime without a second identity authority.

### V1 accepted-revision retention

V1 automatically retains the latest 20 accepted snapshots per record, ordered
by monotonic revision-row ID, in the same transaction as each accepted write.
The bound uses per-record ordered `LIMIT` queries rather than window functions,
and metadata reconciliation uses an update followed by a plain insert rather
than the newer UPSERT form. Neither form is newly required to open V1;
other store operations retain their existing SQLite requirements.
Opening an existing V1 journal reconciles its latest accepted snapshot before
applying this bound in that transaction. The cap applies to both Global and
named V1 stores, including named stores with the newer physical schema; it does
not change live memory, retrieval, current metadata, revision counters, CAS or
any pending, rejected or other non-accepted proposal. V2 skips this automatic
removal entirely. No injection audit, memory event or SEL chain is pruned.
This bounds accepted editor history per record, not total storage: record and
proposal counts can grow, deleted SQLite pages are reusable, and no automatic
`VACUUM` shrinks the database file. Historical scans can no longer inspect
automatically removed snapshots; export needed evidence before upgrading.

There is no command that removes accepted snapshots; the cap above is the only
history pruning, and it is automatic. The SEL has its own existing retention and
integrity-chain rules. The V1 accepted-history cap does not bound total storage, and
V2 has no automatic history retention limit.

### The six memory layers

V1 has six distinct storage layers, each with its own store and write path. V2
unifies learned layers in SQLite. Fresh V1 context includes complete stable
preferences, a short activity index and applicable lessons as protected
context; with `memory.inject_activity` on (the default) the first turn also
carries project notebooks, daily history (14 full days, then decayed summaries
and counts to day 180), task facts and past episodes as one budgeted
`[Memory activity]` background block
(`get_activity_context`), and it embeds the request once to rank those facts
and episodes, and the lessons block reuses that vector (three embed calls on
the same text, one shared inference). With the
switch off that material stays behind explicit `memory_recall`, and anything
the block omits or the budget drops is reached the same way. Warm follow-ups
retain native conversation history without repeating startup injection. V2
session context reads essential anchors and query-free scoped lessons; its
semantic and episodic fragments require an explicit `memory_recall` operation.
The nesting below is source-of-truth ordering (a later layer can override an
earlier one), not a storage hierarchy and not everything sent on each turn:

```
Memory storage layers (not a model-input or token budget)

  Preferences            Projects            Recent history
  (preferences.md)       (projects.md)       (history/{date}.md)
  V1: consolidator-      V1: consolidator-   V1: multi-tier decay
      replaced              replaced        V1 daily files only
  V2: manual anchors    V2: manual anchors
        |                     |                     |
        +---------------------+---------------------+
                              |
    Semantic memory (SQLite key-value)
    pref.* / project.* / user.* keys, confidence-gated writes
                              |
    Episodic memory (past conversation fragments)
    FAISS (or stdlib) vector search + MMR (time decay only in V1)
                              |
    Lessons (learned corrections)
    lesson.* keys at confidence 1.0, user-explicit always wins
```

In V1, layers 1 to 3 are Markdown files and layers 4 to 6 are database rows;
its existing JSONL lesson fallback remains. In V2 only manual preference/project
anchors remain files. Learned history, facts, episodes and lessons share one
SQLite authority with no JSONL fallback. Global V1 and each configured named
store are separate destinations selected by the owning execution context.
See [Memory across surfaces and channels](#memory-across-surfaces-and-channels).

### The engine's own memory store (`agent.orchestrator_memory`)

Everything above is Kiro Crew's memory. The KAS engine keeps a SEPARATE local
store of the host's own memories, which Kiro Crew neither writes nor reads: it
is reached only by the engine, inside the session. Crew's bundle launch supplies
a validated stage BFF endpoint, as specified in [ACP client](acp-client.md), so
KAS can resolve the signed-in user's store and cloud synchronization settings.
This does not grant session writes or reflection, and account and organization
consent still apply. Existing native memories may synchronize when the account's
cloud choice is on; Crew does not change that choice or upload its own memory.

`agent.orchestrator_memory` (default off, KAS only) controls whether Crew states
a native memory policy for the sessions it starts. While it is off, Crew
sends no native memory setting on `initialize`, `session/new` or `session/load`,
and checks no memory acknowledgement, so those sessions run on the engine's own
defaults. While it is on, Crew explicitly disables native memory on local KAS
processes and on sessions without a recall grant, and grants read-only recall
to one session shape; it then does not depend on the engine's or the device's
defaults. Changing the setting does not rekey anything already running: a live
session keeps the policy its SID stated, none included, and a reload of it or
a fresh conversation on its provider re-sends exactly that, while a running KAS
process keeps the `initialize` default it started with. Both follow the setting
after their next restart.
`acp/kas_memory.py` owns both halves of it.

**Which sessions ask, and for what.** `memory_plan` returns a `MemoryPlan`
whose `mode` is `read_only` only for a session that meets all of: the key's
namespace is owner-minted (`constants.is_owner_minted_session_key`, so a
channel thread, a sub-agent, a cron run and a task-runner step are refused by
namespace); cold allocation also requires a template execution with no member
identity or app attribution, no selected Crew member, and no registered Bot
worker. Dashboard keys alone grant nothing: Bot workers, member child chats and
member new tabs can use ordinary dashboard keys. The gateway's in-memory and
protected durable member vouches withhold recall even if the transcript is
rewritten to claim an owner execution. Transcript facts can withhold a grant;
they cannot override those gateway facts. Bot DM keys remain excluded. The
session has no channel dispatcher, Slack link (paused links included), outbound
mirror or inbound-resume mirror. No app owns the session; the chat's privacy
mode reads stored memory at all (`persistent` or `incognito`, never `temporary`); and nobody but the local
operator can reach this Crew (`crew_reachable_by_others`, which fails closed —
an unreadable sharing mode counts as shared, because the host's memories are
one person's and a shared Crew answers every admitted person's turns from the
same store). While the setting is on, every other local KAS session states
`disabled` for itself; while it is off, no session states a mode. Other
harnesses carry no native memory setting. Kiro Cloud Sessions are excluded: their relay does not forward this
policy, so the toggle grants nothing and rotates no cloud SID, and the Kiro
Cloud harness (`acp/harness/kas_cloud.py`) removes the memory setting from its
own requests, so the runtime validates no acknowledgement for them. A remote
workspace whose KAS engine still runs locally is distinct and remains eligible.
Crew global memory, consolidation and Bot/V2 store selection are unchanged.

**What reaches the wire.** While the setting is on, local KAS `initialize`
carries
`clientCapabilities._meta.kiro.settings.memory = {"mode": "disabled", "reflection": false}`,
and every local `session/new` states its own pair in
`_meta.kiro.settings.memory`. A session that requests no mode of its own, such
as a worker that bypasses session allocation, is resolved to `disabled` by the
runtime (`kas_memory.runtime_memory_mode`), which reads the setting when the
process spawns and when the session starts (`orchestrator_memory_enabled`;
unreadable config counts as off). This prevents device or native defaults from
filling either field. A live reload, or a fresh conversation on the same
provider, re-sends the mode the SID stated (recorded on its handle, `""` for
none) and does not resolve it again. Other initialization settings are preserved. While the
setting is off none of these requests carries a memory setting.
Reflection is stated rather than omitted so the session's stored engine record
names both halves of the request. `read_only` grants the engine's memory index
in the session's first message and the memory tool's reads; it refuses every
add, update and delete, and all background reflection, in the engine's own
policy. Because a `customAgents` entry's `tools` is an allowlist and the shipped
list does not name the engine's memory tool, a reading session also gets
`memory` appended to each entry's `tools` (`mount_memory_tool`; `"*"` already
covers it, and an entry that declares no `tools` gains none). It is NOT added to
`allowedTools`. KAS's native context and permission policy owns whether an
index or a retrieval asks approval; Crew does not change permission behavior.

Before a recalling session receives any prompts, Crew requires the response's
`_meta.memoryConfig` to confirm `read_only` and literal `reflection: false`, plus
a supported `memoryReflection` select config option reporting `off`. The mode
checked is the one the request carried after the host's last word on it
(`kas_memory.sent_memory_mode`). Missing,
malformed or mismatched acknowledgements refuse the session, including late
startup adoption and reloads. A failed new session is torn down; a refused load
is evicted without deleting its stored conversation. Disabled sessions reject
any returned mismatched policy. An engine without native memory may omit its
acknowledgement for a disabled request; omission never permits recall. A request
that states no mode checks no acknowledgement, whatever policy the engine
reports.

**New chats only, and how the setting is withdrawn.** The engine honours a
session's STORED memory record over whatever a `session/load` names once that
record is explicit, so the setting cannot be applied or withdrawn by a reload.
While the setting is on, Kiro Crew sends the saved SID's policy on
`session/load` (`disabled` when the mapping recorded none) as well as
re-sending its agent definitions and memory tool mount. The policy protects a load whose
record is missing; it does not replace an explicit stored policy. The response
must confirm the expected pair before the session can receive prompts. A chat
that already has an engine session retains its saved mode. While the setting is on,
KAS sessions bypass the warm pool because each pooled engine session was
created before its eventual session key and memory mode were known.

Withdrawal is a session rotation instead. `SessionMap` records the actual mode
beside the SID (`KAS_MEMORY_FIELD`). A mapping write distinguishes an omitted
mode, which preserves the mapped SID's mode in `seed_conversation`, from `""`,
which records no addon policy for a non-KAS or cloud SID or for one created
while the setting was off. Local excluded SIDs created while it was on record
`disabled`. Clearing a SID clears its mode too. If
a compaction restart cannot start its successor, restoring the kept SID also
records the live provider's actual mode. On the next cold start,
`memory_plan` returns a plan with `MemoryPlan.rotate` set when the recorded mode
no longer matches the grant. Recorded `read_only`
against anything else — the setting turned off, the chat switched to
`temporary`, a second person now on the Crew, a member/worker identity or a
channel link — drops the resumable session id
(`clear_sid`) and takes the same fresh-session-plus-Kiro-Crew-replay path a
provider switch takes (`session_allocation_parts/get_or_create.py`). The
comparison is one-directional on purpose: turning the setting ON never rotates
anything, so an existing chat is left alone; its resume states `disabled`, and
a saved session whose engine record contradicts that is refused and replaced
by a fresh session plus replay. With the setting off, a SID recorded
`disabled` resumes without stating a policy and is re-saved with no mode; its
engine record keeps whatever policy it was created with.

A successful load uses and re-saves the recorded mode, because that is the
policy the loaded SID actually has; its re-sent agent definitions mount the
memory tool only for that mode. If load falls back to `session/new`, the new
session uses and saves the current requested mode. A live MCP projection reload
carries the provider's actual SID mode for the same reason. Edit & Resend also
records that mode alongside its replacement SID before another turn can use it.

Eligibility is checked at cold allocation, not on live turns or link actions.
Linking an already-recalling session does not revoke its active policy or scrub
recalled material from its context or transcript. Even a cold rotation replays
Crew history; it prevents further native recall but does not sanitize earlier
answers. Blocking or scrubbing active link actions would require a separate
channel-lifecycle change and is outside this Preview's native-memory scope.

## Memory (`memory.py`)

Global V1 uses structured files under `~/.kiro/crew/workspace/memory/`:
- `preferences.md` — learned user preferences (V1 legacy consolidation may replace the file; V2 is owner-managed)
- `projects.md` — active project context (V1 legacy consolidation may replace the file; V2 is owner-managed). Its `# Active Projects` header contract is owned by `memory.normalize_projects_document(content, *, today=)`, which `MemoryStore.write_projects`, `MemoryStore.write_private_profile_validated` and the dashboard's `_validate_private_profile_update` all call before writing. One shared helper serves all three, because the dashboard one lives in a different package from the two store ones and separate copies could drift apart. `today` is a parameter rather than read inside, so each write keeps its own single clock read. The two branches trim ASYMMETRICALLY, and that is the shipped contract rather than an oversight: an already-headed document is written as `content.strip() + "\n"`, while an unheaded one wraps the RAW content, so surrounding whitespace survives in exactly one of the two branches.
- `history/{date}.md` — V1 daily conversation summaries. V2 stores current daily content in `memory_history` in its database.

V2 `MemoryStore` is a facade over an attached, prepared `VectorMemoryStore` for
learned history and search. Its initialization creates no files. Manual profiles
use the existing guarded filesystem reader and owner write path; they are not
copied into the learned search index. That reader compares the opened
descriptor's real path with the requested path after resolving only the memory
root's own spelling, so a store under a `$HOME` reached through a symlink
(`/home/<user>` linking to `/local/home/<user>`) reads normally, while a link
anywhere below the root, a leaf link and a hard link are still refused. A missing database is an explicit service
failure, never an empty learned store or a JSONL fallback.

### A store's three paths, and where the index actually lives

The separate Markdown/history and `memory_index.db` layout below is the V1 contract. V2 has `memory.db` and optional manual profiles only; `memory_fts` lives in that database.

A memory store's markdown tree, vector file and FTS index are three separate on-disk
paths, and which one a store name resolves to is owned by `memory_stores.py` — see
[config](config.md#named-memory-stores-memory_storespy) for the resolvers, the
store-name shape rule and canonical member/store identity validation.

| Path | Holds | `"default"` |
|---|---|---|
| markdown root (`memory_store_dir_for`) | `memory/preferences.md`, `memory/projects.md`, `memory/history/*.md` | `~/.kiro/crew/workspace/` |
| vector file (`resolve_store_path`) | semantic, episodic and lesson rows | `~/.kiro/crew/memory.db` |
| FTS index (`memory_index_path_for`) | the FTS5 virtual table | `~/.kiro/crew/memory_index.db` |

**Two roots, not one, and conflating them is the sharpest hazard here.** The markdown
root for `"default"` is `memory.workspace_dir()` = `config_dir()/"workspace"`, NOT the
data home: answering with the data home would take every existing install's
`preferences.md` out from under both the consolidator and `kirocrew memory search`.
The vector file for `"default"` is `config_dir()/"memory.db"`, byte-exact with what
`VectorMemoryStore()` already defaults to. Both default answers are the paths already
on disk, which is what makes the default path a rename-free no-op.

**The default store's index does not sit inside the markdown tree it describes**, and
that is deliberate rather than tidy: `~/.kiro/crew/memory_index.db` is the spelling
the off-store consumers hold — the snapshot `memory` component, `portability`'s
export/import zip, `scripts/sync-to-remote.sh` — so relocating it drops the index
from every backup while a restore writes a copy nothing reads. A NAMED store's index
does live beside its own markdown, which is what makes the index per-store and puts
it behind the `memory_stores/` fence. The snapshot `memory` component and
`portability`'s export both carry the whole `memory_stores/` tree (see
[Named stores and backup paths](#named-stores-and-backup-paths)), so a
named store's index rides beside its markdown; `scripts/sync-to-remote.sh` still
names only the root paths.

The index file and its `-wal`/`-shm` sidecars are restricted to the owner once per store open: on POSIX each is opened `O_NOFOLLOW` (a planted link is refused, not followed) and `fchmod`-ed to `0600`, on Windows `restrict_to_owner` applies; the pass runs before SQLite opens them and again for what SQLite just created, and a failure is retried on the next open.

### Named stores and backup paths

Named V1 keeps its existing Markdown, JSONL and separate derived FTS layout.
V2 member recovery uses `member_memory_backup` and the managed database plus
manual preference/project anchors. Derived FAISS files may be rebuilt from
SQLite and are not another learned authority. The database's stable member and
store identity is checked before snapshot creation, staging and activation.

SQLite online backup provides a transaction-consistent snapshot including
committed WAL content. A raw copy of `memory.db` is insufficient while its WAL is
live. Namespace admission and store-lifetime coordination prevent a directory
replacement while a writer retains a handle. Startup recovery runs before memory
consumers open the selected generation. Failures retain the old data and report
unavailability; no read creates a replacement database.

A reader whose view of `memory_stores/` refuses writes (a read-only mount, or a
script cron's sandbox that binds the tree read-only) still takes both locks:
`hold_stores_for_read` opens the existing `.namespace.lock` and each store's
`.store-use.lock` read-only and takes the same `flock`, which contends on the
inode the gateway's writers lock. A lock file absent from such a view is read
without, with a warning; a namespace lock that appears during that read refuses
it, and nested namespace operations on the reading thread share that lockless
hold. A lock file this process's user does not own is refused. On the same view
a closed WAL store database (no `-wal`, no `-journal`) cannot get the `-shm` an
ordinary `mode=ro` open creates. When that open fails with SQLite's read-only,
cannot-open or permission result, the snapshot copies it `immutable=1` while
holding the POSIX read lock an ordinary SQLite reader holds on the file, from
before the copy until after its check: a rollback-journal writer cannot change
the file meanwhile, and a WAL writer's last close cannot remove its `-wal`. A
writer already holding a conflicting lock refuses the copy, and where the lock
cannot be taken (Windows, or a filesystem without record locks) the open's own
refusal stands. The copy is refused if the file's identity (size, mtime or
ctime) moved, a `-wal` or `-journal` appeared beside it, or the staged copy
fails `quick_check`.
A store the gateway holds open keeps its `-wal` and `-shm`, and the ordinary
`mode=ro` open reads it through a read-only `-shm`. A lock file the read
refuses (redirected, not a private regular file, or a namespace lock that
appeared mid-read) ends `kirocrew snapshot` with exit 1 and its reason,
audited as `snapshot_rejected` with `reason=memory_store_refused`.
Allocation, replacement and restore keep the writable open and fail on such a
view.

`MemoryStore` keeps Global V1 index placement unchanged:
`MemoryStore()` uses `<home>/memory_index.db`, while an explicitly supplied
workspace retains its existing workspace-relative path. V1 FTS supports literal
quoted-token search, incremental file indexing and explicit/periodic rebuilds.
Its corrupt derived index can be rebuilt from the source files: when an open
finds it corrupt, the index is recreated empty and the next search queues every
source for re-indexing, so search does not stay empty until a rebuild. V2 FTS belongs
to its authoritative database and has no delete-and-recreate recovery path.

### Knowledge library duplicate ownership

Folder ingestion tracks two identities for each file: `content_hash` is the hash
of the file's raw bytes, while `text_hash` is the hash of the text extracted by
the reader and stored on knowledge items. They are equal for plain text but not
for transformed formats such as PDF, DOCX, and HTML. The pre-ingest duplicate
gate passes its exact extracted-text hash to the caller's in-transaction
`on_duplicate` finalizer. `FolderWatcher` stores that value on the deduped state
row before the gate commits, so a later source deletion can reassign and adopt
the surviving item into the correct file row. Deriving the value only from a
byte-identical sibling is a fallback for older direct state writes, not the
ingestion contract.

### History reads (`read_recent_history`)

V1 history context uses natural decay: recent days in full detail, older days
progressively compressed. `_read_recent_history_uncached` walks the `lookback_days`
window (`range(lookback_days)`, default 181) and picks a rendering per day by age.

| Age | What is kept | Why |
|-----|--------------|-----|
| 0–13 days (`i < days`, `days=14`) | Full entries with timestamps | Recent work needs full context |
| 14–60 days (`i < 61`) | Day header + first entry + `…N more entries` | Enough to jog memory at a fraction of the chars |
| 61–180 days | Date + `#### ` count only | Existence marker: "something happened then" |
| 181–364 days | Not read into context | Still on disk as a backup |
| 365+ days | Deleted from disk by heartbeat prune | Too old to be worth the scan |

V2 history reads select full daily content from `memory_history`, bounded to the
newest 366 stored daily entries and 8 MiB per response, with no age cutoff or
stored-content decay. The facade returns structured entries with logical
`history:YYYY-MM-DD` paths. SQLite serialization and compare-and-swap protect daily
edits; edits replace that day's body rather than retaining duplicate full copies.
SQLite checks each day's byte length before returning its body to Python. A day
larger than 8 MiB is refused without truncating or deleting it; editable-history
GET and PUT retain the existing `store_unavailable` (503) error response.
Ordinary V2 message context does not scan learned history.

Whether a group is in scope is the intersection of the caller-passed
`context_groups` (subagent narrowing) with the operator's config toggles —
`memory.inject_memory` / `memory.inject_lessons`, with
`memory.persistence_enabled` as the global switch — computed inside
`build_session_context()` so every surface (dashboard, channels, cron,
heartbeat, task runner, eval, subagents) obeys the config without passing
anything. `memory.inject_activity` is finer than a group: inside the memory
group it decides whether the budgeted `[Memory activity]` block (projects,
daily history (14 full days, then decayed summaries and counts to day 180),
task facts and relevant episodes) is appended after the protected
preferences and activity index. The member-essentials builder and the post-compaction re-injection in
`build_message()` route through the same intersection, because each restores a
block the session-start build gates: reading the caller scope alone there would
hand back withheld memory for the rest of the session. The `[CONTEXT SCOPE]`
withheld-groups block stays keyed to the caller-passed value only: "your parent
withheld" describes per-spawn narrowing, not the operator's standing config
choice.

The switch also gates automatic app-owned projections into the shared memory
store. Ops Mission Control's daily ledger-hygiene pass skips its vector-index
stage before constructing `VectorMemoryStore`, so disabling persistence neither
writes episodic rows nor creates or migrates `memory.db`. Its deterministic
ledger cleanup and git sync still run because those are app state, not memory.

`MemoryStore.get_context()` retains `history_cap=25_000` as its default for
programmatic readers. V1 `ContextBuilder` calls it with the scaled history cap
when building fresh session context. V2 reads preference/project anchors without
this history scan. Timestamps use local timezone.

V1 session context and explicit readers invoke `read_recent_history`; V2 prompt
construction does not. A V1 read stats and reads up to 181 daily files synchronously;
V2 uses the bounded full-entry snapshot described above. The V1 assembled string is
TTL-cached (`_HISTORY_CACHE_TTL_SECS = 5.0`) on the `MemoryStore` instance,
keyed on `(days, today)` so the decay window shifting at midnight invalidates
naturally; `append_history` and `prune_history` call `_invalidate_history_cache()`
so a new or pruned entry is visible immediately.

A new chat's pre-warm calls `warm_recent_history(days=14)` in the background
(`dashboard/chat_turn/eager_spawn.py`). That read writes no TTL entry. It is kept
with the history directory's `_history_signature()`, and the next
`read_recent_history` for the same window reuses it once, within
`_HISTORY_REUSE_MAX_SECS = 60.0`, only while the signature is unchanged; any
other outcome reads every file again through the hardened reader. Reads nobody
warmed keep the plain TTL. The signature is one `lstat` row per entry (name,
mode, inode, size, mtime, ctime, link count) plus the directory's own inode,
mtime and ctime, capped at `_HISTORY_SIGNATURE_MAX_ENTRIES = 2048` (past it:
no signature, no reuse). The session memory prefetch
(`context_assembly/store_admission._admitted_file_stats`) compares the same
signature, behind the file seam's root guard. The reuse and the warm are
POSIX-only (`HISTORY_REUSE_SUPPORTED`): on Windows `DirEntry.stat` reports no
inode or link count, and the reuse path runs no root guard.

### History Pruning

For V1, `prune_history(keep_days)` deletes daily files older than `keep_days` (default 365). It runs once per day via heartbeat (`_PRUNE_TICKS = 1440`), parses `YYYY-MM-DD.md` filenames and skips non-date files. For V2 it returns zero without deleting anything, regardless of the age setting.

V2 preference/project reads preserve the guarded manual-file reader. A refused
source remains an error, not an empty document. V2 FTS rebuild is an explicit
transaction over current database facts, rules, episodes and history; it reads no
learning sidecars and creates no separate database. Every normal content mutation
updates its FTS projection in the same transaction. Recall checks current record
status and validity before returning matches. A write's metadata is a patch over
the record's current metadata, except that a fact write through `set_semantic`
that sets a different value (compared as `_json_value_equal` does) does not
inherit a validity window that closed before the write (`sync_record`'s
`new_value`): that window bounded the old value, and carrying it would hide the
new value from every recall. A still-open window carries over, and memory editor
corrections, restores and episode writes keep the window as it is. V1 keeps its file reader and
self-healing derived-index behavior.

### Consolidation (`history.py` `HistoryConsolidator`)

One pass runs at a time per gateway process, across every session and every
`HistoryConsolidator` instance: `_consolidate` waits on
`consolidation_gate.consolidation_pass_gate()` (one slot, one per event loop) after its
incognito and persistence checks and before it takes the session's lease. A queued
pass holds no lease and its key stays in `_running`, so a duplicate trigger for it
stays a no-op. The gate is released first in the pass's `finally`. Without it each
idle or ending session would start its own multi-minute pass, and several at once in
the process serving HTTP and the websocket would starve the event loop.

For V2, `VectorMemoryStore.apply_consolidation` is the publication boundary.
The original transcript snapshot determines a stable source span; the caller
revalidates it after extraction. One immediate SQLite transaction publishes facts,
correction proposals, episodes, lessons, history revisions, FTS and its receipt.
Storage failure rolls back the whole pass, but a fact whose model-authored
metadata fails validation affects only that fact
(`memory_record_metadata.normalize_extracted_metadata`).
An unknown field name is dropped and the fact lands with its known fields; a
known field with an invalid value, or metadata that is not an object, skips that
fact the way a bad confidence does. Unknown names never reach stored metadata.
The receipt counts the two as `metadata_fields_dropped` and `metadata_rejected`
(present only when nonzero), and a warning names the fact key with up to three
dropped field names (escaped, truncated, the rest counted) or the rejection
reason, never a metadata value. A known field is checked after normalization,
so an out-of-range date, a subject that casefolding lengthens past 1,024
characters or a lone surrogate SQLite cannot encode is that fact's rejection,
not a later failure of the span. Correction evidence becomes the record's
`source_ref`, so a statement that cannot fit it with its session prefix leaves
the correction pending. Only a verified correction's metadata is merged with the
stored record, in `sync_record`; a merged validity window or identity that
conflicts there still fails the pass.
The other metadata entry points (`set_semantic`, `write_episodic`) keep the
strict `normalize_metadata`, which refuses an unknown field and names it.
Verified corrections compare their pre-extraction record revision in that
transaction. Embeddings are deferred for
maintenance and cannot hold the write lock during provider inference. Before a
retry calls a provider, a committed receipt recovers a lost transcript progress
acknowledgement and leaves later appended messages pending.

Display-only rows (`history_projection.DISPLAY_ONLY_ROLES`, the `notice` and
`card` roles) never reach a consolidation or skill-detection prompt: they are
drawn for the person reading the transcript, the Slack thread-parent notice
carries untrusted text, and a `card` row's state belongs to the card store. They stay in the snapshot, and a span holding nothing else
costs no model call: a history pass marks it consolidated, while a
skill-detection pass leaves the offset alone.

The following file-oriented flow and independent writes describe V1.

How a user message becomes durable memory:

```
user message
    |
    +-- learn_add MCP tool -----> write_lesson()  (immediate; user said
    |                                              "remember X", or corrected
    |                                              the agent)
    |
    +-- 30 messages ------------> consolidation, prefs path
    |                             (_CONSOLIDATION_THRESHOLD = 30)
    |                             - preferences.md  (V1 legacy replace only)
    |                             - projects.md     (V1 legacy replace only)
    |                             - semantic entries (max 20)
    |
    +-- 3h idle ----------------> consolidation, history path
                                  - append history/{date}.md
                                  - episodic entries (max 10)
                                  - implicit lessons  (max 10)
```

Two separate consolidation paths with independent triggers:

| Path | Trigger | What it updates | Offset tracking |
|------|---------|-----------------|-----------------|
| Preferences/projects | 30 messages (per session, `_CONSOLIDATION_THRESHOLD`) | Semantic entries; V1 legacy mode also updates `preferences.md` and `projects.md` | `_prefs_offset` dict, recorded on the metadata line as `prefs_consolidated` and read back after a restart ([history](history.md)) |
| Daily history + lessons | 3h idle (per session, `history_idle_hours` = 3.0) | V1: daily Markdown and vector/JSONL lessons. V2: history, episodes and lessons in one SQLite transaction | Transcript `last_consolidated`; V2 also retains an atomic source-span receipt |

**Waiting for a message from the person** (`memory.defer_unattended_consolidation`,
default `false`). With it on, an AUTOMATIC pass over a span no person sent a row of
makes no model call. The automatic entry points are the per-turn threshold pass
(`maybe_consolidate` -> `_threshold_pass`), the idle sweep (`check_idle_sessions` ->
`_idle_pass`, and the restart-seed task it starts) and the session-end pass
(`consolidate_session` -> `_session_end_pass`); each passes `defer_unattended=True`
to `_consolidate`. There, after the leased snapshot and every existing early return
(persistence off, non-persistent execution, incognito, withheld transcript, empty
span, display-only span, a prefs window with nothing to prompt, the retry backoff)
and before anything that can bill a turn, `defer_unattended_span`
(`consolidation_defer.py`) reads the setting live once per pass (`configured`; it
reads as off while `memory.fact_origin_gate` or `memory.lesson_origin_gate` is
`enforce`, because those gates judge a span by `has_human_turn` and a span that
waited would reach them beside the person's next row and escape them), then the rows
the pass would prompt: the whole durable unconsolidated span for a history pass, the
prefs window (`unconsolidated[prefs_skip:]`) for a prefs-only one, never just the
first budget-sized chunk. The pass waits when no row is a person's
(`memory_origin_gate.has_human_turn`, the allowlist the origin gates read; no second
detector), the span holds fewer than `DEFER_MAX_ROWS` = 120 message rows (counted as
the threshold counts them: every message row, display-only rows included) and its
first row's `ts` (`history_schema.transcript_sort_key`) is under
`DEFER_MAX_AGE_SECS` = 24 h old; a `ts` that does not parse counts as past the age
cap. It returns `_CONSOLIDATION_DEFERRED` (`history_consolidation_span.py`), a refusal sentinel (`_no_pass_ran` is
true), and logs one info line with the key and row count: no prompt, no durable
marker or sub-offset move, no prefs-offset move, no failure or attempt charge, no
backoff. Bookkeeping: `_idle_pass` (and the seed task's `_on_idle_done`) sets the
`_history_consolidated` throttle, so the heartbeat does not snapshot the span every
tick, and never `_idle_clean`, so a span that stops growing is checked again after
`history_idle_hours` and the age cap fires with no new row; `_threshold_pass` sets
the `_CONSOLIDATION_STALE` wait (failure count kept, `_CONSOLIDATION_STALE_RETRY_SECS`);
`_session_end_pass` leaves the throttle unset as for any refusal, since it fires once
per session end, and adds the key to `_last_activity` when it is not there (an expiry
can reach a key no turn or seed tracked), so the idle sweep checks it again. The next automatic pass
whose rows hold a person-sent turn reads the waiting rows with it, through the
existing marker and prefs-offset semantics; a merged span longer than one prompt
budget is still chunked oldest-first, so its first billed chunk may hold only
automation rows. Never deferred: `consolidate_now` (`kirocrew consolidate`),
`api_memory_consolidate` and `eval/runner.py` (both call `_consolidate` directly
without the keyword), and every session whose key `is_channel_session_key` accepts,
because most channel transports write the person's row without `meta.human`. With it
on, a worker chat driven only by other sessions' messages (`session_send` rows count
as agent, not person) is consolidated only at the caps, its project facts included.
Off, nothing new is read and prompts and bookkeeping are byte-for-byte as before;
there is no shadow mode and no counter. Pinned by
`test_history_consolidation_defer_unattended.py`.

The history prompt lets the model answer `"history_entry": ""` when a span holds no
decision, outcome or fact, and tells it never to write a "No substantive
conversation" placeholder; a scheduled or automated run that did real work still
gets an entry. Both writers append only a non-blank string entry (V1 in
`_consolidate`, V2 in `apply_consolidation`), so an empty answer writes no dated
line while the marker still advances.

Per-consolidation extraction caps (`vector_memory_constants.py`, also
interpolated into the LLM prompt so the model is told the same numbers):
`_MAX_SEMANTIC_PER_CONSOLIDATION = 20`, `_MAX_EPISODIC_PER_CONSOLIDATION = 10`,
`_MAX_LESSONS_PER_CONSOLIDATION = 10`. The lessons cap exists because each
`write_lesson()` embeds its own rule (one blocking embed; it embeds no stored
lesson), so an uncapped LLM array could occupy a worker thread for minutes. An entry whose `rule` is not a non-blank
string is skipped before either store sees it: both call string methods on the
rule, so a list or number from the model would raise and drop every later lesson
in the batch.

One consolidation semantic value holds at most
`_MAX_CONSOLIDATION_SEMANTIC_VALUE_CHARS = 2_000` characters
(`vector_memory_constants.py`), inclusive, counted as the per-turn facts block
renders the value (`get_semantic_context`, on both store versions): `len()` of a
string, of the JSON text of a dict or list with every non-ASCII character as
written (`ensure_ascii=False`, as that block renders it), and of `str()` of any
other value, so a Cyrillic letter inside a list counts as the one character the
block shows. It is measured apart from the byte ceiling
in `validate_semantic`. The prompt states the
bound in the `semantic` rules and asks the model to split a long fact into
separate keys itself. `_refuse_oversized_semantic`
(`history_consolidation_memory.py`) enforces it in each write path at the same
point: on the answer kind routing returned (`route_consolidation_by_kind`, which
runs right after the unseen-delete fence) and before the path's first write --
inside `_write_structured_memory`, and in `_consolidate`'s member-store branch
before `apply_consolidation`. Both run after the write-boundary transcript
recheck, so a discarded result refuses nothing. Kind routing therefore reads the
model's answer as it would without the bound, in every `memory.kind_routing`
mode: every item it routes keeps its decision and is counted, and a `state`
item `enforce` keeps out is refused as `work_state`,
never for size, because routing has already taken it out of the list the screen
reads. It screens only the window its writer reads: the first
`_MAX_SEMANTIC_PER_CONSOLIDATION` items of that list, which the fence and routing
have already shaped. An item past the window is never written, so it is not
measured or logged. An item over
the bound is refused whole, never split or shortened: no split point made in
code keeps each piece a true fact under its own key, and a cut value would read
as the fact itself. A refused item keeps its place in the array as `None`, which
the member store skips like any item that is not an object; the V1 writer gives
the refused value its turn at that place, found by the place the screen returns
with it rather than by reading the `None`, so a refusal never moves a later item
into the window. A
value is refused for size only when every check its writer applies to the item
alone would let it through, so the size code takes the place of none of them: not
`validate_semantic`'s refusal, not the writer's confidence or metadata check, not
the writer's skip rules, and not kind routing. An item over the bound that no
skip rule covers meets, in its writer's order, that writer's confidence reader,
then the store's own `validate_semantic` with the writers' `consolidation:<session>`
source and that confidence: `_v1_consolidation_confidence`
(`history_consolidation_memory.py`) for `_write_structured_memory`, and
`_member_consolidation_confidence` (`vector_memory_member.py`) for
`apply_consolidation`; then the writer's metadata check,
`_member_consolidation_metadata` (`vector_memory_member.py`), on which the member
store skips an item and counts it in its receipt's `metadata_rejected`, and
`_v1_consolidation_metadata`, the metadata the V1 writer hands `set_semantic`,
which refuses the item as `conflict_skip` when `normalize_metadata` raises (only a
member store takes metadata on that path). Each writer calls those functions
itself, so the screen and its writer cannot disagree on skipping an item for its
confidence, on the member store's metadata check or on which metadata the V1
writer hands over. Both skip a
confidence `float()` cannot read or that is not finite; only the V1 reader also
skips one outside 0..1. The member reader clamps that number into 0..1 with a
warning through the memory import bound (`bulk_ingest._import_confidence`), so
the fact is kept at 0..1, an integer too large for a float included. That integer
raises `OverflowError` from the V1 reader, which its writer does not catch; the
screen leaves that item to its writer. What is copied rather than shared
must be kept in step by hand: the V1 check itself, `normalize_metadata`, which
`set_semantic` calls rather than a function the screen shares; the screen's skip
rules (an item that is not an object, a key that is not a string, a delete, an
item with no value), which copy the writers' own tests; and its `lesson.*` rule,
which copies the `lesson.*` reroute's. A test drives an item under each skip
rule, its value over the bound where it has one, through both writers in a whole
pass. In a pass the reroute has already moved or dropped every `lesson.*`
create, so a `lesson.*` item reaches the screen only as a delete. An item
those checks refuse or skip -- a malformed or unallowed key, a low confidence, a
value over the byte ceiling or one the injection check flags, metadata that is not
an object or holds an invalid field -- is left untouched, and its writer refuses or
skips it under its own code and counts (`key_format`, `allowlist_reject`,
`low_confidence`, `value_size`, `injection_blocked`, the member receipt's
`metadata_rejected`, the V1 `conflict_skip` line), exactly as without the bound,
so no key that fails `_validate_key` is refused for size. Every one of these
checks only reads, so the screen writes no row and counts nothing for an item it
leaves. The writers' checks that read stored rows are not consulted, so the size
code does take their place, and that is known: an over-bound overwrite of a `user_explicit` row, which the V1
store refuses as `conflict_skip`, is refused as `consolidation_value_size`
instead (no fact is stored either way, but the report differs: the log line,
and the `memory_events` row `conflict_skip` writes; and so does the run's commit:
that write commits nothing, and the refused value's turn commits the run, the
exception stated below), and a value the store would
save as a review proposal rather than write (a member-store update of an
existing key, a V1 write to a deleted key) is refused for size too, so that
proposal (a `memory_revisions` row the owner would review) is never made and no
proposal asks the owner to approve a value over the bound. A refused value is
never written, so a later item in the same pass that names its key (or, on a
member store, the same fact identity) meets the stored row without it, and can
be written where, after the refused write, the store would have refused it as
`conflict_skip` or saved it as a proposal. Nothing else that write would do in
the store happens either: no `create` or `update` row for the value is logged in
`memory_events`, the value is not embedded, so it spends none of the V1
pass's inline embedding budget, and the store retires no episode that asserted
the value it would have replaced. The size code reads no stored row, so a value
over the bound is refused even when the store already holds the same value. A
refused value still takes its write's turn: the V1 writer reaches it where it
would write it, takes the publication hold that write takes and marks the run
committed as a write the store accepts does, writing nothing; the member store
writes the whole answer in one `apply_consolidation` call under one hold, which
commits the run whatever the answer holds. So the pass takes the holds it takes
without the bound, and whether a later write passes the hold, and whether a
restricted or locked transcript later in the pass refuses the pass or marks its
span consolidated, are decided as they are without the bound whenever the store
would accept the refused write. Where a stored row would make the V1 store refuse
that write with a reject code (a `conflict_skip`), the write would have
committed nothing, and the refused value's turn still commits the run.
Unknown metadata field names are judged as each writer judges them: the member
store's `apply_consolidation` drops them and writes the fact, so on that path an
over-bound item whose metadata holds only those is refused for size, and its
receipt counts no `metadata_fields_dropped` for it; the V1 writer hands a member
store's `set_semantic` the metadata whole, and `normalize_metadata` refuses an
unknown name, so there the item keeps `conflict_skip`; a V1 store is handed no
metadata, so on it any metadata is no refusal and the item is refused for size.
Each refused value
logs one WARNING naming its key, the `consolidation_value_size` reject code
(`SemanticRejectCode.CONSOLIDATION_VALUE_SIZE`), the length and the bound, never
the value, and the pass logs one INFO count. A key can lose one value to the
bound and be written with another in the same pass, so the line reports a
refused value, not a refused key. Each refused value is also audited as one
`memory_events` row (`event_type` `consolidation_value_size`, `memory_type`
`semantic`, source `consolidation:<session>`, the refused value cut to 200
characters like every audited reject), which `get_rejection_stats()` counts, so
a pass audits at most `_MAX_SEMANTIC_PER_CONSOLIDATION` rows however long the
model's answer. The rows are written by `_audit_oversized_semantic`, which takes
no publication hold of its own: each row is written inside a hold the pass takes
without the bound too, on the V1 path the hold of the refused value's own turn,
where its write would have been, and on the member path the hold
`apply_consolidation` runs under, before that call opens its transaction. So a
row lands exactly when that hold lets the pass write: writes turned off before
the run's first commit, or a lost lease, write none, and after the run's first
commit (an earlier write, or on the V1 path the history entry a pass appends
with `append_history` before `_write_structured_memory` runs) writes turned off
still let it land, as they let that write land without the bound. Deletes,
`lesson.*` keys and items without a value pass through to the writers. A pass
that completes moves its kind's marker
past the messages it read (the history marker, or the preference-only offset), so
a later pass of the same kind does not re-prompt a refused fact; a pass refused or
failed before it completes leaves that marker where it was, as any such pass does
without the bound, and the pass that retries the span prompts the fact again.
The one exception is the same without the bound: a history pass that fails on
its span's last allowed attempt (`_CONSOLIDATION_MAX_ATTEMPTS`) writes the
history marker anyway and abandons the span, so, unless that marker write itself
fails (it is reported, and new messages or a rotation later release the span for
a new pass), no later pass prompts that fact again.
The number: one value plus the longest key fits the per-turn task-facts
block on its own (`caps.semantic`, from `_SEMANTIC_MEMORY_CAP` in
`context_assembly/budget.py`, the budget for all facts together; a test pins the
bound under it), it matches the episodic `text` maximum the same prompt states,
and it refuses only the long tail of values. Only consolidation is bound: owner
edits, imports, the dashboard and lessons keep the byte ceiling alone
([Semantic Memory](#semantic-memory)).

A refused value is carried to the same session's next pass instead:
`_audit_oversized_semantic` also adds each one, whole, with its key and length, to
the session's refused-value note, the `memory_meta` row
`consolidation_refused_semantic:<session>` (`_update_refused_semantic_note`), under
the same hold, so the note lands exactly when the audit row does; an entry already in
the note is not added twice. The session's next consolidation prompt lists the note
under `## Semantic Values Refused Last Pass`, after the semantic table and outside its
cap, and asks the model to propose a fact that is still true again as separate keys
within the bound. Each value has passed `validate_semantic` (the byte ceiling and the
injection check), as every row the table shows has. Once that pass has written its
answer, the entries it showed are dropped under a publication hold, so a value
refused again unchanged is not listed again, while a shortened value still over the
bound is a new entry; a pass that ends before its writes keeps the note. A note keeps
at most `_MAX_REFUSED_SEMANTIC_NOTES` (5) values, newest kept, which bounds the
section; a write that drops older values says so in one warning naming their count
and keys. Each change deletes, in the same commit, every session's note left
`_REFUSED_SEMANTIC_NOTE_DAYS` (30) days without a write, by the store's clock. That
prune aside, only the session's own passes, which its lease runs one at a time, change
its row, and only that session is shown it, so a refusal on a session's last pass is still never proposed again. A note
that cannot be written is logged and skipped, its statement rolled back under the
store lock so the pass goes on. There is no dashboard view of it.

The prompt's `## Current Semantic Memory` block is bounded too, on BOTH passes
(the preference-only pass builds the same block): the active table is read
whole, in key-ordered pages of 500 (`_semantic_snapshot_in_pages`, keyset
`get_all_semantic(limit=500, after_key=...)` from a `""` cursor, on the key index,
the store lock released between pages), rendered as the JSON array the model updates
against, and the rendering is held under
`_SEMANTIC_PROMPT_CAP_PER_CONSOLIDATION = 65_536` characters
(`_bounded_semantic_table`). A table that fits renders byte-identical to the
uncapped form. Over the cap the most recently updated rows are kept -- the
order the chat path's `semantic_cap` reads with no query
([context-management](../../architecture/context-management.md)) -- and
rendered in the same key order, followed by one `[Context budget: omitted N of
M semantic rows ...]` line telling the model the table is partial and to
update or delete only keys it can see. The cap bounds the prompt copy only:
every active key stays in the `snapshot` the writers read for a correction's
check and the V1 retirement, reduced once the block is built to each row's
`value_json`, `updated_at` and (on the private path) `record_revision` as read
before the model call; the full rows, their stored vectors and the entry list
the block was cut from are released before the turn starts. The keys the
bounded copy showed travel with the model's answer as `visible_keys`: a
`delete` of a key the model never saw is
withheld (logged once per key) on both write paths, the V1 writer and the
member store's `apply_consolidation`, since keys are guessable and the notice
alone cannot stop a blind delete. An update is not withheld: the new value's
authority is the transcript, the store arbitrates it against the old one
(`_write_semantic` skips a consolidation overwrite of a user-stated row; the
member store turns a conflicting update into an owner proposal), and refusing
it would also refuse a user's correction for a key the cap cut from the table
while the span is marked consolidated anyway. Rows are ranked for the cut by
their parsed `updated_at` instant (stamps in mixed formats rank by time, an
unparseable stamp last), and a row is kept whole or not at all -- a single row
wider than the cap renders `[]` with the notice counting it, never a cut value.
The allowance is wider than the per-turn 12,000 because
a pass runs rarely and merges into this table; sending only retrieval-matched
rows was considered and not taken, since it changes which keys the model can
dedupe against rather than how many.

The `preferences_update` / `projects_update` prompt keys and whole-file writes
are enabled only for V1 when `memory.migrated` is false. V2 always treats its
current preference/project documents as read-only extraction context, regardless
of that global migration setting. New facts and proposed corrections use the
structured revision-aware path; background consolidation cannot remove core
material by replacing a manual member document.

Both versions freeze a deep copy of the extraction transcript and revalidate
its generation, original message prefix and new user turns after the model
returns, before any memory write. Every transcript-derived durable publication
then enters `ConversationLog.publication_hold` for that one write: the member V2
atomic consolidation transaction, and each V1 history, semantic, preference,
project, lesson and episodic write. The hold runs on the existing worker and spans
neither extraction nor embedding inference nor an event-loop await. Edited/deleted
source messages or a new user turn refuse that pass and leave it pending without
charging a different span's retry budget. Appended assistant acknowledgments can
remain pending while the unchanged original span is committed. The
persistence switch is checked at the start of the run and before its first
publication. If it turns off before any output commits, the run is refused and
no transcript span is marked consolidated. Once one output commits, the run
finishes its remaining outputs and marks the span normally so a retry cannot
repeat a partial consolidation. The same latch governs a later hold the seam
refuses: before the first commit a restricted line (`TranscriptWithheld`) or a
lock the hold cannot take (`TranscriptBusy`) refuses the run with nothing
marked; after it, the run stops publishing at that output -- a restricted line
must not be learned from and a busy lock cannot be vouched for -- logs at
warning which stage was refused and why, and still marks the span consolidated.
The outputs after the first are best-effort memory, while leaving the span
pending re-runs it on the next idle sweep and `append_history`, which carries no
receipt, appends the same history entry twice; a transcript restricted mid-run
is refused by the derivation seam on every later run, so marking it loses
nothing. The run-level latch counts only a publication
whose writer reports success, or a no-result writer that completes without raising.
This source check and each record's revision
check protect against stale background extraction; they are separate checks,
not a cross-file transcript/database transaction.

The prefs path does NOT advance the persisted `last_consolidated` marker — only the history path does. This ensures history consolidation always covers all messages, even if prefs consolidation fired earlier.

Idle detection: `_last_activity[key]` updated on every `maybe_consolidate()` call. `check_idle_sessions()` called every heartbeat tick (60s), fires history consolidation when `now - last_activity > history_idle_secs` and there are unconsolidated messages.

A key whose idle count found nothing left to consolidate is skipped while its transcript is unchanged: `_idle_clean[key]` holds the stamp `_read_messages` validates a cache hit with (the file's stat identity and the key's invalidation generation), taken on the loop before the off-loop count, and recorded only by a count that found nothing left (a failed count, or one inside the retry deadline, records nothing), so a finished session costs one `stat` per sweep and a row from any writer, including a turn that skips `maybe_consolidate` and another process, changes the stamp and is swept. A key whose transcript no longer exists (the session was deleted) is dropped by `_forget_key` from `_last_activity`, `_seeded_keys`, `_history_consolidated` and `_idle_clean`, once no pass and no off-loop count for it is running; a stat that fails for any other reason leaves the key tracked and counted.

After a restart `_last_activity` starts empty, so the first `check_idle_sessions()` seeds it once, off the event loop, from the transcripts on disk: each persistent transcript with an unconsolidated tail is tracked under its LIVE session key (`dashboard:<slot>` for a dashboard stem, the session map's key for a channel stem; a stem with no exact key is skipped), so a member-memory receipt committed before the restart is found, with the file mtime as last activity. A transcript older than `_SEED_MAX_AGE_SECS` (7 days) is not seeded; older stranded work is left to `kirocrew consolidate`. A seeded pass that finds nothing left to consolidate drops the seed. A transcript is skipped when its header or the session map marks it incognito or temporary, and nothing is seeded when no session map is available. A seed that speaks again stops being a seed; a seed that consolidation refuses (private, or inside its retry backoff) waits one idle window before it is tried again; the sweep never reads a seed's transcript on the event loop, leaving that to `_consolidate`; at most `_SEEDED_PER_SWEEP` seeds are examined per sweep, re-queued in turn. One sweep examines at most `_IDLE_EXAMINED_PER_SWEEP` idle keys, each moved to the back of the queue so the next sweep starts with the ones this one did not reach, and starts nothing more once `_IDLE_MAX_IN_FLIGHT` passes and off-loop counts are in flight; so the loop-thread work of a sweep stays flat however many sessions are tracked. Every in-process entry point treats two keys that can name the same transcript file as one running consolidation (`_busy`), decided from the keys' possible file stems (`transcript_stems`) without touching the disk.

**Both paths write to the session's captured store.** `_consolidate` captures the
canonical execution context before its first await and refuses incognito or
temporary sessions before reading their transcripts. A channel thread's
`!temporary` / `!incognito` mode lives in two durable records for two readers:
the session map's flag (`SessionMap.set_flag`, keyed by the live `slack:<ts>`
key) is what the channel gates hydrate from per message -- the sync gates from
the map alone (`privacy_mode.hydrate`), the async inbound gates from the map and
the transcript header together (`privacy_mode.hydrate_inbound`, the header read
on a worker thread under the session's durable-write lock, the stricter record
standing) -- and the transcript header's `memory_mode` is what every memory reader refuses on -- this
pass's pre-snapshot check, the derivation seam (`TranscriptWithheld`) and the
publication hold around each durable write, above. `privacy_mode._commit_mode`
writes both, the row first and then the header, tighten-only against the
header's mode read NORMALIZED (`history.transcript_privacy_mode`: the shared
predicate's `lower()` and set, returning the mode, so a header spelled
`Temporary` is the stricter mode it is rather than an unknown string an
incognito stamp would overwrite; upserted, so a thread flagged before its first
turn gets a metadata-only header that `ConversationLog.append` then keeps), so a
transcript read never depends on the session map. A privacy flag keeps its map
entry alive through `SessionMap.prune` and the per-read repair, both of which
run under the map lock on the event loop and read no transcript, and through
every other path: no step removes a privacy-flagged row, whatever the header
says, because the sync gates hydrate from the map alone and a transcript can be
deleted or recreated apart from its row, so a removed row can leave a gate
reading the thread as persistent after the next restart. The header of a row
flagged before the stamp existed is ensured by `SessionMap.stamp_privacy_headers`,
which the session pool's `start_pool` runs right after `prune` (awaited in place
by a blocking start; inside the already-scheduled task by a non-blocking one, so
a live-config apply or a background-session restart never waits on it), on
every `start_pool`; a sweep in which any row's stamp failed raises
`PrivacySweepIncomplete`, which the pool logs, and the next `start_pool` retries
the repair. The locked per-row walk lives in
`privacy_mode.stamp_flagged_headers`, beside the lock it holds, so the lock stays
module-private and the invariant "every durable privacy write on a key runs
under its lock" has one owner; `SessionMap` supplies only the two undecorated
data probes `privacy_flagged_entries` and `privacy_flags`. Every
flagged row is named under the map lock (a snapshot of candidates, no file
touched), then each row is re-read and stamped under that session's
durable-write lock (`privacy_mode._serialized`, the lock the modifier's commit
and a reservation's release hold across their own row-and-header sequences): a
row the re-read finds unflagged is skipped, and a row still flagged has its
existing transcript's header probed on a worker thread and the mode copied in
where it is missing or weaker (tighten-only, never creating a transcript).
Serialized because the snapshot goes stale under live traffic: a reservation
released after the snapshot restores the header and clears the row, and a stamp
from the snapshot alone would re-write the released mode into that header over a
row that is gone -- which nothing loosens again (the sweep only tightens, from
rows; a later release of the same mode reads the stale stamp as its own
`header_before`), so the thread's consolidation would stay refused for good. A flag
tightened during the probe is re-stamped by the next pass, and a header that
already records the mode costs no write (`needs_tightening`). The rows are
capped at the module constant `session_map.PRIVACY_ROW_CAP` (the trackers' `PRIVACY_LRU_MAX`), held
by refusing a NEW flag fail-closed -- the modifier tells the user the message
was not processed and does not run it -- never by evicting a retained row.
The inbound gates' header read does not retire rows; it covers a map that
loaded empty because its file could not be read. This pre-snapshot refusal is the memory-mode choke point every entry
point inherits (idle sweep, `maybe_consolidate`, expiry sweep, dashboard
trigger, CLI); the dashboard trigger adds its own target-side 403 in front of it
(see the route table below). V2 uses that context's exact
member store and commits learned records, history and the retry receipt in one
SQLite transaction. V1 retains `context.store_of_session(log, key)` and its
Markdown and lesson fallback behavior. See [Memory across surfaces and channels](#memory-across-surfaces-and-channels).

Neither path owns a timer. The prefs path is checked inline on every
`maybe_consolidate()`; the history path is driven entirely by the heartbeat
calling `check_idle_sessions()`. Every embed-bearing step
(`_write_structured_memory`, `_save_lessons`, `append_history`) is dispatched
through `run_in_memory_background_pool` (the `mc-membg` pool, which admits two
consolidation passes at a time) because
`_consolidate` runs on the gateway event loop, and a slow or hung embed inline
would stall heartbeats, Slack, and the dashboard. It is not `mc-embed`: turn
context (`build_message`) runs there, and a backlog of consolidation passes could
hold most of its eight workers. The gateway's embedding backfill and member
repair loops run on `mc-membg` too, on two threads of their own outside that
admission, so a backfill that runs for hours never takes a consolidation worker
and background memory work waits only for itself. An app's batch embed
(`ctx.embed.embed_batch`) runs on `mc-membg` too, for the same reason (paced bulk
work would hold an `mc-embed` worker for minutes), under an admission of its own:
one slot (`_APP_EMBED_BATCH_WORKERS`) on a thread of its own, so consolidation
never waits behind an app's queue of batches.

Structured `[Monitor wake]` turns never call `maybe_consolidate()`: their prompt
and resulting action are automation evidence, not user-authored memory. Monitor
admission also refuses restricted dashboard sessions, so a persisted loop cannot
outlive the incognito or temporary boundary that prohibits derived memory.

### Lesson Extraction from Chat

The history consolidation prompt includes a `"lessons"` key that extracts only implicit correction patterns — corrections the user made without explicitly saying "remember" (those are already saved immediately via `learn_add`). V1 lesson writes use `write_lesson()` with substring and topic-overlap dedup (shared keywords ≥ 50% of the LARGER of the two keyword sets → newer replaces older, unless the stored row outranks the write), or `LessonStore.save()` when vector memory is inactive. V2 publishes lessons inside the consolidation transaction and never constructs a JSONL fallback.

### Configuration

`~/.kiro/crew/config.json` → `"memory"` section:
```json
{"history_idle_hours": 3.0, "history_max_days": 365}
```

Exposed on dashboard: Settings → Memory → Memory Settings card. Changes apply immediately to running consolidator via `PUT /api/memory/settings`.

The PUT clamps, never refuses, an in-range type: `history_idle_hours` to 0.5–24 and
`history_max_days` to 7–365. The card's inputs carry the same bounds and clamp before
sending, so the box shows the stored value (an emptied box saves the minimum, not 0).
The card sends only the fields edited since load, so a value set above a ceiling in
`config.json` survives a Save that changed the other field. A refused PUT (403, 400)
shows an error on the card instead of "Saved". The client parses every memory save
(settings and the preferences / projects / history documents) with `j`, so a
refused write rejects and its card reports it rather than clearing the draft.

A plain `config.json` write reaches the same instance. `HistoryConsolidator`
subscribes to `skills`, `memory.history_idle_hours` and `memory.migrated`, and
`reconfigure(cfg)` re-copies the idle window, the migrated flag and the ten
`skills.*` auto-skill settings onto the live object — the dashboard route and the
config watcher call the SAME method, so neither path reverts the other. These
values only gate the NEXT consolidation pass or the next auto-skill judgement, so
a pass already running finishes on the values it read and the next one uses the
new ones.

### Memory dashboard surfaces

The shared memory editor keeps the existing global V1 Key/Value/Set action
inside the lazily loaded Overview memory drill-in. The shell shows the shared
`ContentSkeleton` while that chunk loads; the member/store URL remains the
navigation owner throughout loading. This keeps record editing and recovery
tools out of the initial dashboard bundle. The create action remains
beside the paged browser. Its unscoped semantic writer is available only when
the selected store is global and the surface is not private. The narrow form
stacks its inputs and submit button; its draft joins the store-switch guard,
pending submission disables the fields, and an error retains them for retry.

Member-scoped recall presents the returned fact and experience snippets as compact
evidence cards. Exact serialized model context and source diagnostics live in
the collapsed Source and retrieval details disclosure. Rules have their own
indicator and full context there; fact snippets do not represent the rules
included in recall. The disclosure accepts the recall API's structured copy
origin as well as the record browser's serialized origin.

Memory V2 uses member-scoped language (成员记忆 in Chinese), without a lock badge
or a promise of confidentiality between members. Database errors remain distinct
from embedding-model errors; configured and active models, keyword and vector
status, reload/rebuild confirmations, checkpoint failure evidence, and counts
with their actual units remain visible.

Only explicit member creation initializes an empty Memory V2 database. Existing
members retain their current memory; edits offer no provisioning or migration
action. An unavailable member database remains an error and requires restoring
its backup, with one exception: when a member's own store is bound to it alone by
name and immutable id, its directory is a real directory, nothing sits at
`memory.db` (the user deleted the file to wipe the memory), and every leftover
`-wal`/`-shm`/`-journal` file is a regular file, opening that member's chat renames
those side files aside to `<name>.orphaned-<ns>` (never deleting them), creates a
new empty database with the same identity and owner-only permissions, and logs it
once (`chat_persistence_parts/member_store.py:_recreate_missing_member_database`).
Before taking the namespace lock, the pin closes this process's cached handles
(`release_cached_memory_store`), then rechecks repair eligibility and does the
rename and create under the namespace and store's exclusive use locks
(`hold_stores_for_replace`). The new database is built aside as
`memory.db.repair-<hex>`, its WAL checkpointed (`wal_checkpoint(TRUNCATE)`,
`journal_mode=DELETE`) and closed with no side file left, fsynced, and only then
renamed onto `memory.db`; any failure removes only that temp file and its own
side files, so the real path never holds a half-made database; a store another process still holds open is refused
with a "still open in another process" reason and a restart applies the repair.
The new-chat precheck admits that same case so the open can repair it. Any other
failure (identity mismatch, a link or non-file at the database or a side-file
path) keeps refusing, and the refusal names the store check's reason. The Crew Manager notice distinguishes new members from existing
members. A disabled Manage memory
action shows its unsaved-changes reason as visible helper text for keyboard and
touch users. Member status distinguishes an explicitly
different configured owner from an unavailable or unverified binding. Unavailable
memory views retain Retry and offer guarded Crew Manager navigation for inspecting
settings, using an exact catalog owner when available and the manager list
otherwise. This navigation does not grant ownership or promise an automatic repair.

## Vector Memory (`vector_memory.py`)

The semantic and episodic list endpoints accept optional `q` text search, capped
at 2,000 characters. Filtering occurs inside the selected store before
`LIMIT`/`OFFSET`; deleted rows and other members' data remain excluded. Matching
uses literal Unicode NFKC/casefold substring comparison over semantic keys and
decoded JSON values, or episode text and decoded tags. `%` and `_` are literal
characters, not SQL wildcards. Query filtering does not change retrieval ranking,
store provenance, or the existing V1 list behavior when `q` is absent.

Structured memory system backed by SQLite + FAISS + in-process embeddings (vendored llama-cpp-python), or an Ollama server when `memory.embedding_provider` is `"ollama_http"` (see *Ollama server backend* below). Embeddings are ALWAYS-ON: `_coerce_embedding_provider` (config/memory_sections.py) keeps a value in `EMBEDDING_PROVIDERS` (`"llama_cpp"`, `"ollama_http"`) and coerces EVERY other `embedding_provider` value — including legacy `"ollama"` and `"none"` — to `"llama_cpp"`, so there is no config knob to disable them. The legacy `"ollama"` never maps to `"ollama_http"`: configs carried from older releases hold it, and honouring it would send an existing install's text to a server it may not run. While the model is still downloading or absent, memory degrades gracefully to keyword/FTS search and the lazy-rebind machinery in `VectorMemoryStore._try_embed` (`vector_memory_runtime/embedding.py`) picks embeddings up when the model lands — no restart. Per-store overrides (`MemoryStoreConfig.embedding_provider`, enum `["", "llama_cpp"]`) can only inherit or restate the default — per-store disable is not supported, and the value reaches nothing: `context._build_store_vectors` configures a named store's `VectorMemoryStore` from top-level `cfg.memory`, and the embedder beneath it is the process-wide `get_shared_embedder()` singleton, so two stores cannot run two backends without two resident models and two incomparable vector spaces.

### Store composition (`vector_memory.py` and `vector_memory_runtime/`)

`VectorMemoryStore` is the one owner of a store's SQLite connection and its
`_db_lock`. The class keeps:

- the instance state every collaborator reads, built in `__init__`, and the lineage
  binding (`_bind_lineage`);
- `reconfigure`, the locked fetch helpers and read counters, the properties,
  `get_semantic`, `_cosine_sim` and the derived-vector transaction `_vector_commit`.

The other rules live in
collaborator modules, and each member keeps its name and signature. Most delegate in
one line to the runtime function that owns the rule (`set_semantic` to
`semantic.write_value`, for example). The rest are bound: the class attribute IS
the owner module's function, moved verbatim from the class body, which takes the
store as `self` (annotated `self: VectorMemoryStore`) where a delegated rule takes it as
`store`, and no module mixes the two; the class lists the bound members under one
header per owner. A bound member reports its owner module as `__module__` and its bare
function name as `__qualname__` (`write_lesson`, not `VectorMemoryStore.write_lesson`);
nothing reads either. New code for a member goes to the module that owns it. In
`kiro_crew.vector_memory_runtime`:

| Module | Owns |
|---|---|
| `semantic` | Key and value validation and the reject audit, insert-if-absent, delete and review-proposal writes, facet stamping, the publication tail a committed `_write_semantic` runs (V1 audit event, write-time vector, supersession trigger), the V1 and V2 fact and preference readers, and the resident `_SemanticScoringSet` the V1 fact reader ranks from (patched in place by a single-fact write, rebuilt on a pooled reader outside `_db_lock` otherwise) |
| `episodic_search` | The episodic search ladder (V2 population scan, FAISS, stored-vector cosine over the resident `_EpisodicScoringSet`, keyword fallback), the relevance gate and decay, the debounced `last_accessed_at` touch and the episodic context block |
| `memory_usage` (beside the facade) | The V2 `memory_usage` side table: `record` (one batched upsert), `read`, `note_lessons` for the lesson renderers, and the per-caller collection (`collect`, `note`, `replay`, `keep`) that drops a private session's uses |
| `faiss_index` | Building, persisting (stamped in `memory_meta`) and verifying the optional FAISS index, and the content invalidation (`invalidate_episode_content`) that drops resident populations after an episode changes |
| `retirement` | Supersession retirement on both algorithms and the retired-episode listing |
| `lessons` | The lesson value codec, `write_lesson`'s exact-rule pass, scope partition and tier rule, `delete_lesson`'s scope selection, and the lesson readers, ranking and tiered rendering |
| `embedding` | Embedding inference (`_try_embed`), the paced bulk-row embed (`embed_bulk_row`), its provenance types and the stored-vector scorers |
| `embedding_repair` | The recorded vector space, `reconcile_embedding_space` and the three NULL-vector sweeps |
| `recall` | `recall`, its single-inference retry, and the bounded evidence payload |
| `migration` | Legacy `lessons.jsonl` parsing, Markdown parsing through the `MemoryFiles` the store resolves, the episode clustering promotion uses, and promotion's key inference (`infer_semantic_key`) |
| `text_scoring` | Stemming, the row-token memo, keyword and hybrid scores, MMR, the dense-script keyword floor and the list-search predicate |
| `term_index` | The resident set's compact row-term index: every row's key and value terms as ids into one vocabulary, and one query's matched terms per text |
| `semantic_scoring_patch` | Patching the resident `_SemanticScoringSet` (rows, per-width row vectors, term index) for one written key under the new generation, and checking keys patched inside an unfinished transaction against the table so a rollback leaves nothing behind |
| `write_outcomes` | What a write reports: `SemanticRejectCode`, `LessonWriteOutcome`, `EpisodicWriteOutcome` and `LessonWriteResult`, which keep `kiro_crew.vector_memory` as their `__module__` |
| `lesson_candidates` | The resident index a lesson write reads instead of every lesson: per active lesson its lowercased rule text, keyword set and 256-bit vector sketch, and the candidate keys for one write (text containment, the 50% keyword rule, nearest sketches), kept current by `_invalidate_semantic_scoring` and dropped on a bulk change or another process's commit |
| `lesson_write` | `write_lesson` (refusal screens, the scope-local dedup scan over the candidate rows and its authority pre-pass, deferred supersede, the lesson vector), `embed_lesson` and `update_lesson_applies` (one lesson's tier, changed in place) |
| `episodic_write` | `write_episodic` and `write_episodic_outcome` (screens, dedup, capacity, the FAISS add; the facade's `_injection_audit_snippet` redacts the injection-refusal snippet), forget, restore, cap eviction and row reads |
| `bulk_ingest` | The writer loops of `migrate_from_markdown`, `import_memory` and `promote_episodic_patterns` |
| `store_bookkeeping` | Record revisions and eligibility (`_record_mutation`, `with_record_metadata`, `_eligible_rows`), the `memory_events` audit trail (`_log_event`, `get_events`, `rotate_events`, `get_rejection_stats`) and the `memory_meta` helpers |
| `derived_state` | Vector-space currency (the embedding token and the config guard a managed vector is published under) and the invalidation of both resident scoring sets (the semantic one is patched for a keyed write) |
| `count_cache` | The row counts `memory_stats`, `count_lessons` and `embedding_repair_state` report, kept per store under a change token and recounted only when it moves (see *Row counts* below) |

Beside the facade, and bound the same way, live the owners a runtime module may not
be: the code that opens the connection, and the code that names a relation only the
crew lineage has:

| Module | Owns |
|---|---|
| `vector_memory_lifecycle` | `init`, `_init_database`, `close`, owner-only file lockdown, the writer lock (`StoreDbLock`), the pool of read-only connections (`ReaderPool`), and the V1 schema (`_SCHEMA_V1`, `_migrate_v2`, `_MEMORY_META_TABLE`, `_MIGRATIONS`) |
| `vector_memory_member` | Member-database provisioning and admission identity (`create_member_database`, `read_member_database_identity`, `open_member_database`, `declared_store`), the history files and their FTS index, `consolidation_receipt`, `apply_consolidation` and `seed_item_if_absent` |
| `vector_memory_semantic_write` | `_write_semantic` with its consolidation branches |
| `vector_memory_inventory` | `get_episodic_list`, the facet readers (`list_by_facets`, `count_by_facet`) and `memory_stats` |

**Row counts.** `memory_stats`, `count_lessons` and the NULL-vector count of
`embedding_repair_state` each scan the whole row table, so each answer is kept on
the store (`_count_cache`) with the change token it was counted under. The token is
the shared connection's `total_changes`, which every INSERT, UPDATE and DELETE on it
moves (embedding commits and keyed semantic writes included), plus `PRAGMA
data_version`, which moves on any other connection's commit, in this process or
another. The debounced `last_accessed_at` touch is left out of the token
(`_count_cache_ignored`): it changes no count, and every recall would otherwise
recount its lessons. There is no time limit. The token is read under `_db_lock`
only when the lock is free at that moment and the thread runs no event loop, so the
counts keep the plain-read rule above and never wait for a writer. No token is taken
then, nor while the shared connection has a transaction open (its rows are not
committed and may roll back), nor on an sqlite without `data_version`; the store then
counts per call, on the reader pool as before. A new connection's counters start
again, so the token also carries `_connection_generation`, which `close` and a
repeated `init` both move when they replace the connection, and both empty the
cache. No token from one connection can match another's, a reopened or restored file
is counted afresh, and a count that ran across a swap is not stored. The `/api/memory/stores` picker counts open their
own read-only connection per call and are not cached. A recall's `lessons_count` is not
`count_lessons`: it is `lessons.count_session_lessons`, the lessons the session may
be shown (eligible now, decoding to text, in scope for its project), the same
total as the lesson block's `Showing N of M lessons` line. Eligibility is judged at
recall time, so that count is not cached.

A runtime function that works on a store takes it as its first argument. Every
statement it runs, its commits and its `memory_meta` and `memory_events` writes
included, goes through `store.db` under `store._db_lock` or `store._vector_commit`.
None opens a connection or keeps store state (the read-only connections the
fetch helpers use come from the store's `ReaderPool`); the only module-level state is the
per-thread stemmer and the text-keyed stem memos in `text_scoring`. A runtime
function reaches other store behaviour through the store (`store._try_embed(...)`,
never the function that implements it), so a class-level patch of a method reaches
every caller. It reads the facade's patch seams (`np`, `faiss`, `_HAS_NUMPY`,
`_HAS_FAISS`, `datetime`, `time`, `sqlite3`, `_now_iso`, `_contains_injection`,
`bulk_pace_delay` and the patched bounds) through `kiro_crew.vector_memory` at
call time. The seams are the ones the store had when it was split plus every
facade name the tests rebind, found by scanning the tests rather than listed, so the
set never drops below the split's, and a runtime module holds its own binding of one only
when it reads that name back through the facade (`text_scoring` defines the
row-memo width its `lru_cache` takes at import). Any other moved name belongs to
its runtime module, and a patch of it goes there. A moved name two modules read has
one binding, its owner's: a sibling owner and the facade's own retained code read
it through the owner module (`_text_scoring._MMR_MAX_POOL`,
`_semantic._json_value_equal`), never through a by-name copy, so one patch of the
owner reaches every caller. `lessons` keeps one copy on purpose, `_stem_one`, because a test
patches it apart from `text_scoring._stem_one`; a class is imported by name, since
a patch of a class lands on the object every binding shares.
`vector_memory.py` imports every owner module when it loads and still
binds every name it defined or imported from another `kiro_crew` module, and every
owner logs on the `kiro_crew.vector_memory` logger.
`test/test_vector_memory_composition_contract.py` pins that surface, the seams and
the one-binding rule for a name two modules read, the import and logger rules and the through-the-store call
rule, and re-applies the source guards that scan
`vector_memory.py` by name — the lineage relation and kind-guard checks, the
facet-in-view check, the redaction-sink and md5 checks — to every runtime module,
each with a planted violation proving the re-applied check can fail.
`test/test_vector_memory_owners.py` pins the bound members (each is its owner's
function, the inventory is frozen per owner, none needs the class body), applies the
same placement and seam rules to the owners beside the facade, and pins where the
injection-refusal snippet is redacted.

### Live reconfiguration (`VectorMemoryStore.reconfigure`)

The store subscribes to the `memory` section in `__init__`, and `reconfigure(memory_cfg)` pushes the retrieval settings onto the running instance: `semantic_confidence_threshold`, `episodic_dedup_threshold`, `episodic_max_results`, `episodic_max_count`, the `decay_rates` table (re-sanitized, not copied) and the `semantic_keys` prefix list (rebuilt from the built-ins plus the configured extras). Everything the class copies out of config at construction is covered, so none of it waits for a gateway restart. Changing a decay rate also invalidates the resident episodic scoring set, which carries the rates it was built with and would otherwise keep ranking on the old curve with no row having moved.

Embedding width is deliberately NOT touched. Changing `memory.embedding_dim` invalidates every stored vector, which is a re-embed rather than a value swap, so it stays boot-only and its apply path is the dashboard's embedding-model route.

### Vector publication across processes

Managed inference pins the actual shared backend before recording database
provenance. Its signature must match the observed database signature, and a
pending explicit rebuild refuses inference. Cache hits and coalesced requests
use that same pinned backend. Results retain their signature and handled request
through vector normalization; publication rechecks them under SQLite write
admission. The installation config lock covers managed publication too, so a
new explicit request cannot land between the final request check and commit.
Acquire that config lock before the store's process-local database lock, including
primary episodic writes and lazy/explicit backfills, so a config waiter does not
hold up database readers. `_vector_commit` owns both locks through commit or
rollback; callers must not wrap it in an earlier database-lock hold.
Recall checks the same result provenance before publishing its response.

| Caller | Durable content and vector failure contract |
|---|---|
| `set_semantic` | Content commits first; failed vector admission, update or commit is logged and leaves the content saved. |
| `write_lesson` | The rule's primary write must succeed; its vector tail is best effort. |
| Lazy lesson backfill | A failed derived update does not prevent the primary lesson operation. |
| `write_episodic` | Content and optional vector share the primary transaction; obsolete vectors become NULL, but primary transaction failures propagate. |
| Three explicit backfills | Each vector has one transaction; failure propagates for repair reporting, with earlier committed rows retained. |
| `recall` | No vector write; changed provenance discards the partial result and retries lexical retrieval. |

`_vector_commit` owns derived transaction admission, commit and rollback. Its
callers do not commit inside it. Failed admission never rolls back a transaction
it did not start. Rollback failure closes the uncertain connection, retaining
previously committed content and refusing further use of that connection.
Resident vector indexes are discarded after rollback. This is per-record repair,
not a transaction across every database or a guarantee against filesystem failure.

### Thread safety (`_db_lock`, `threading.RLock`)

One `VectorMemoryStore` instance **per `db_path`** is shared by the gateway event
loop (readers) and several worker threads (writers: consolidation via
`run_in_embed_pool`, the dashboard memory handlers via `asyncio.to_thread`). One
per path is an invariant, not an optimization — two instances over one file do not
share `_db_lock`, which voids everything below — and it is why `ensure_store`
closes the loser of a construction race rather than keeping both. It holds ONE
shared `sqlite3` connection for writes and ONE FAISS index, and neither is thread-safe: `sqlite3` caches
prepared statements per connection, so two threads stepping a statement at the
same time corrupt each other's row iteration (observed as
`DatabaseError("another row available")`, and on Windows CI as a `None` value for
a column the `WHERE` clause excluded), while a concurrent FAISS `add` during a
`search` can corrupt the C++ index outright. `self._db_lock` (a reentrant
`StoreDbLock` wrapping a `threading.RLock`, so a locked method may call another
locked method) serializes every statement on that connection.

**Plain reads do not take it.** Once `init()` has the file open, migrated and in
WAL mode, `_fetch_all_locked` and `_fetch_one_locked` called outside any locked
section run their SELECT on a read-only connection from the store's `ReaderPool`
(`?mode=ro`, `query_only`, `isolation_level=None`). WAL lets those readers run
beside each other and beside the one writer, so a full-table read
(`get_all_semantic`, `_ineligible_ids`, `count_lessons`, `get_lessons`) waits
neither for another read nor for a write. A connection serves one thread at a time
and goes back to the pool once its rows are materialized, so it never holds a
read snapshot between calls; at most four idle ones are kept. A read still runs on
the shared connection under the lock when the calling thread already holds the
lock (it must see its own section's uncommitted rows), when the pool is off
(before `init()` finished, after `close()`, a file not in WAL mode), when the
shared connection has a transaction open that no thread is inside, or when the
pooled connection fails. A read that runs while another thread writes sees the
last committed state. `close()` and a repeated `init()` interrupt reads in flight,
wait up to five seconds for their connections, and close every one before the
shared connection and the store-use lock go. Reads the lock already scopes (the
resident scoring-set builds, `_check_recall_query`, the FAISS search) stay under
it.

`StoreDbLock` logs a warning, once per call site, when a blocking acquisition
happens on a thread that is running an event loop; tests set
`vector_memory_lifecycle.LOOP_THREAD_LOCK_RAISES` to make it raise.
`test/test_vector_memory_read_pool.py` pins all of the above on a real file. The structural regression guard
scans `vector_memory.py`, the owners beside it and every `vector_memory_runtime`
module (where the store is `self` in a bound owner function and `store` in a
delegated rule), recognizes explicit lock scopes and `_vector_commit`,
checks the latter's actual `ExitStack.enter_context(_db_lock)` acquisition, and
fails if that acquisition is removed. Its negative fixtures retain checks before acquisition, after scope
exit, on failed admission and in deferred nested functions. Generation rechecks
must be lexically inside a lock-owning scope, not merely later in source order.
The critical sections that matter most:

- **Semantic write** (`_write_semantic`): the whole `SELECT` →
  conflict-resolve → `UPSERT` sequence. Unlocked, a read-modify-write can
  interleave with a concurrent writer and lose an update.
- **Episodic write** (`write_episodic`): the under-lock dedup re-check, the
  `INSERT`, and the FAISS `add` + `_faiss_id_map.append`. The index and the id
  map MUST commit together: a reader that sees `index.ntotal == N+1` while
  `len(id_map) == N` raises `IndexError`. The id is appended first and popped
  back on a failing `add`, so the two structures stay in sync.
- **Episodic search** (`search_episodic`, FAISS path): the FAISS `search`, the
  id-map lookups, and the batched row resolve, so a mid-flight `add` cannot
  desync the lookup. The MMR rerank and `_touch_last_accessed` run after the
  block (the latter re-acquires the lock itself, which is why reentrancy is
  required).
- **Episodic search** (`_sqlite_vector_search`, the no-FAISS fallback): only the
  row fetch — or the scoring-set build that replaces it — is locked; the
  ranking then works on materialized data outside the lock.

An async caller offloads every operation that can reach `_db_lock`, including
`close()`, so contention never stalls the event loop. The source gate derives
the ordinary method set from the store call graph, following each delegate and each
bound member into the owner function that implements it, pins that set, and separately tracks
constructor-bound receivers for the generic lifecycle names `init` and `close`.

**The lock is never held across an embedding call.** An embed on a loaded model
is serialized behind the embedder's own lock and costs tens of ms per short
text; holding a process-wide store lock across that would serialize every reader
behind it and defeat the point of offloading the write to a worker thread in the
first place. So each write embeds FIRST, then takes the lock for local work
only. Two consequences the code handles explicitly: `_write_semantic`'s
publication tail calls `_retire_stale_episodic` AFTER releasing the lock (that
helper embeds, then re-takes the lock itself), and `write_episodic` samples `_space_generation`
before the embed, carries it into the locked region, and re-checks it there,
because an embedding-model swap can land in the gap and a vector from the
previous space must be persisted as NULL rather than committed (the post-swap
backfill re-embeds the row).

This serialization is **per-process only**. It adds no conflict detection or
notification, and it does not coordinate across separate Kiro Crew processes
(gateway plus a one-shot CLI), so two processes writing the same key remain
last-write-wins.

### Two schema lineages

One engine drives two schema lineages, and which one a vector file is on is a property of
that FILE for the life of the file. A **crew silo created from this point forward** is a
`memory_items` file on `schema_version` 1001 — one row table carrying three kinds plus the
carve facets, with v1's relation names re-presented over it as views. **Every other vector
file, above all `config_dir()/"memory.db"`, is the v1 lineage**, frozen at
`schema_version` `{1, 2, 3}` with `semantic_memory` and `episodic_memories` as real
tables. Two lineages, one engine: no cutover, no dual write, no backfill, and no
`CONTRACT_VERSION` bump. `memory_schema.py` owns the crew lineage;
`vector_memory_lifecycle.py` owns v1's `_MIGRATIONS`, which `vector_memory` re-exports.

**`memory_events` and `memory_meta` have ONE definition, and it is not per-lineage.**
They are the only product tables the engine reaches with no relation indirection —
`_log_event`, `get_events`, `rotate_events` and `_read_meta`/`_write_meta` name them
literally on both lineages — so their DDL lives once, as `memory_schema.MEMORY_EVENTS_SQL`
and `MEMORY_META_SQL`, and `vector_memory._SCHEMA_V1` / `_MEMORY_META_TABLE` and
`CREW_SCHEMA_SQL` all compose those constants. A second hand copy is the shape that fails
silently: `MIGRATIONS_CREW` is one frozen entry, so a fourth `_MIGRATIONS` entry adding a
column would reach every v1 file and NO silo, and the shared INSERT would then fail on
silos alone — with v1, the lineage the rest of the suite exercises, still green.

What each `init()` leaves on disk:

| | every v1 file, incl. the default store | a new crew silo |
|---|---|---|
| `schema_version` | `{1, 2, 3}` | `{1001}` |
| tables | `semantic_memory`, `episodic_memories`, `memory_events`, `memory_meta`, `schema_version` | `memory_items`, `memory_events`, `memory_meta`, `schema_version` |
| views | none | `semantic_memory`, `episodic_memories` |
| triggers | the four `memory_reconcile_*` change-noting triggers (installed by the open-time metadata pass, not by the schema) | the same four, on `memory_items` |
| `memory_meta` stamp rows | none | `schema_lineage`, `store_name` |

**Schema setup is one transaction, and a migration step must not commit.**
`_init_database` first reads what the file still needs (`_schema_steps`: missing
`schema_version` rows, the revision-metadata objects, the crew stamps) with no transaction
open, so an up-to-date file's schema step takes no write lock. If anything is pending it
takes `BEGIN IMMEDIATE`, plans again under the lock, runs only what is still missing, and
commits once; any error rolls the whole step back. A fresh file therefore pays one durable
commit instead of one per DDL statement. The contract for every entry in
`_MIGRATIONS` and `MIGRATIONS_CREW`: no `db.commit()` and no `executescript`, which
commits first. SQL migrations go through `memory_schema.execute_script`, which runs each
statement inside the caller's transaction. A step that commits anyway fails the open at
the closing `COMMIT`.

**The open-time metadata pass writes only when it has work.** After the schema step,
`record_meta.reconcile` and (V1 algorithm only) `limit_v1_accepted_history` run in their
own transaction. The incremental check (a trusted marker, see below) runs in the opener's
transaction. A full pass (no trusted marker) runs in a spawned child process instead:
`record_meta.full_pass_needed` decides this by reading only, and the parent holds no
transaction while the child works. `memory_reconcile_child.py` starts the child with the
`spawn` method, so it has its own GIL and does not wait behind busy threads of the
gateway. The child opens its own connection, runs `reconcile(db, full=True)` in one
transaction and writes the same rows and marker an in-process pass writes. The parent
waits for the child's result on a pipe for at most 600 seconds (it reads before it joins,
so a large result cannot block the child), then joins the child with a short grace. A child
that is still running at the deadline, or still alive after it has sent its result, is
terminated and, if it survives the grace, killed, and joined before anything else runs. If
the child cannot start, exits non-zero, exits without a result or times out, the parent
runs the full pass in process and logs one WARNING that names the reason. A busy write lock is not a failure: the child
leaves no marker and exits 0, exactly as the in-process pass does, and the next start
repeats the pass. Warnings the pass itself logs (rows skipped for lack of an id) are sent
back over the pipe, the first 50 plus a count of the rest, and logged by the parent. `limit_v1_accepted_history` always runs in the
parent, after the child has finished. `kirocrew doctor --reconcile-memory` runs its full
pass in the doctor process. Reconcile skips rows whose content hash is unchanged, and the history
bound selects only records over `V1_ACCEPTED_REVISION_LIMIT` before it deletes anything.
Under implicit transactions any DML takes the write lock even when it matches no row, so
a steady-state open issues none and does not wait on another writer.

Reconcile does not re-hash every row on every start. A completed full pass installs four
triggers (`memory_reconcile_<relation>_ins` / `_upd`, on the relation, or on `memory_items`
narrowed by `kind` in the crew lineage) that note the primary key of each row whose hashed
columns may have changed in `memory_reconcile_dirty`, and a per-relation row in
`memory_reconcile_state` (binary version plus a hash of the trigger SQL). A store with no
rows is marked by the schema step in the same one commit that builds it. While the marker
and the exact trigger text match, a start re-checks only the noted rows; a missing or
different marker, version or layout, a missing trigger or notes table, a restore (the
staged copy's marker is deleted) or `kirocrew doctor --reconcile-memory` runs the full
pass. Both passes scan without a write lock. The marker, or the clearing of the notes, is
written only when no other connection committed since the scan began (`data_version`) and
the write lock is free right now: it is taken with `busy_timeout=0`, so a busy store is
left for the next start and an open never waits on a writer. Up to `_DIRTY_KEEP` (500)
noted rows are re-checked on each start without clearing them, so ordinary use leaves the
steady-state open write-free. A hard DELETE is not noted; the full pass never swept
orphan metadata rows either.

**Which lineage a file gets is decided once, structurally, inside `init()` — and the
ordering there is the load-bearing part.** `memory_schema.detect_lineage(db)` reads
SQLite's own schema table FIRST: a file holding `memory_items` as a table is crew, a file holding
either v1 relation as a table is v1, and only a file with no product table at all answers
`None`. A path is consulted only for that third case, through
`memory_stores.named_store_of_db`. Every vector file that exists on any install today
holds `semantic_memory` as a real table, so it answers v1 before the path predicate is
reached — which is what makes "the operator's running memory is untouched" a property of
the code path rather than a claim a test asserts. There is no route from a populated file
to `MIGRATIONS_CREW` at all, so a later edit to the path predicate cannot reach that file
either. `detect_lineage` matches `type='table'` deliberately: on the crew lineage
`semantic_memory` exists as a VIEW, and a check that accepted either kind would answer v1
for a crew file and then run the v1 migrations against views.

**The predicate is POSITIVE membership, not a negation.** `named_store_of_db(path)`
answers the name of the named store whose vector file `path` is, or `""` — the inverse of
`resolve_store_path`, and the only spelling of "this file is a crew silo". Written as
`db_path != config_dir()/"memory.db"` it would be TRUE of four real non-silo paths and
hand the crew schema to each: the eval runner's `ws/"vector_memory.db"`, the bench ingest
path, the onboarding importer's `destination/"memory.db"`, and every `tmp_path` in the
suite. The predicate answers `""` for all of those, for the literal
`memory_stores/default/`, and for a malformed store name. On Windows it also answers
`""`, without resolving, for a UNC folder `hooks.unc_probe_allowed` does not admit,
unless the folder is spelled exactly as the resolved root names it: resolving a UNC path
opens SMB to its host. Its containment test is
IDENTITY (`parent.resolve() == memory_stores_root().resolve() / name`) rather than a
resolved-parent check, for the reason `_named_store_dir` already refuses aliasing: with
`memory_stores/acme` symlinked at `memory_stores/finance`, a parent check still sees the
root and would answer `"acme"` for a file that physically belongs to `finance`.

**The gate lives inside `init()` because no call-site check could cover the call sites.**
`VectorMemoryStore` is constructed from many places, and one of them —
`security.scan_memory` — sits outside the memory subsystem entirely and reaches the
default store as a bare `VectorMemoryStore()`, so a per-construction decision would have
to be re-derived by callers that know nothing about lineages.

**The three kinds are a queryable column, not a dispatch axis.** `memory_items.kind` is
`CHECK`-constrained to `directive` (behavioural preferences plus lessons), `fact`
(projects, semantic and user facts) and `episode` (daily history plus episodic), and is
stamped from the key prefix at write time by `kind_for_key` — `lesson.*` is a directive,
every other semantic key is a fact. Nothing dispatches on it: the engine keeps
discriminating lessons with `key LIKE 'lesson.%'` exactly as it does on v1, so `kind`
never becomes a second, divergent notion of what a lesson is.

**`semantic_memory` and `episodic_memories` survive as READ-ONLY VIEWS presenting v1's
exact columns in v1's exact order.** The read statements naming them in the
engine (`vector_memory.py`, its `vector_memory_*.py` owners and `vector_memory_runtime/`) are therefore unchanged, and `SELECT *` still hands `sqlite3.Row`
the columns the engine expects. Splitting by `kind` is also what keeps the vector scorers
partitioned by RELATION: episodic blobs are L2-normalized at write and semantic and
lesson blobs are not, and three of the four places that score a stored blob take a bare
dot product (the FAISS `IndexFlatIP` search, `_sqlite_vector_search`, and the promotion
clusterer) while only `_stored_similarity_scorer` divides both norms out. One undivided
`embedding` column would put un-normalized rows in front of the three that assume unit
length.

**The views must NEVER be given an `INSTEAD OF` trigger.**
`snapshot_redact._refuse_update_triggers_that_destroy_rows` refuses a database whose
UPDATE trigger writes a relation other than the trigger's own, and its exemption requires
`target == tbl_name` — which an `INSTEAD OF` trigger on a view can never satisfy, because
its `tbl_name` IS the view while its body names the physical table. The refusal keys on
the trigger's name and rejects the whole DATABASE rather than the one relation, so a file
carrying such a trigger can never be proven redacted and any bundle staging it refuses
instead of uploading — permanently, since the trigger is part of the schema.

Writes therefore name the physical table: `semantic_relation(lineage)` /
`episodic_relation(lineage)` resolve it and
`semantic_guard` / `episodic_guard` supply the trailing `AND kind …` clause that keeps a
semantic write off an episode sharing the table; both render EMPTY on v1, so the
interpolated write statements are byte-identical to the literals they replace. The four
that differ in their COLUMN LIST — semantic insert, semantic upsert, and the two episodic
inserts — carry two spellings plus a param builder in `memory_schema`, side by side so a
change to one is visibly a change to the other. The one writer outside the engine that
names a view directly is the bench ingest harness's `created_at` backdate, and it is safe
only because a bench path is never a silo.

**The facet columns are deliberately ABSENT from both views, which is what makes them
carve axes rather than ranking signals.** `scope`, `surface`, `crew`, `session_key` and
`derived_from` exist on `memory_items` and appear in neither view, so no existing ranker
can read one. "A facet partitions, it never scores" is thereby a fact about the relation
instead of a convention someone has to police.

#### Who stamps a facet

`memory_schema.MemoryFacets` is a frozen dataclass whose five fields all default to `""`,
matching the columns' `NOT NULL DEFAULT ''`: for a carve, "absent" and "not applicable"
are the same answer, and a nullable axis would make every future filter spell
`IS NULL OR = ''`. It is a keyword argument on `set_semantic`, `write_episodic` and
`write_lesson` — the additive-with-a-safe-default shape — so a caller threads identity
once and both lineages accept the call. `VectorMemoryStore._stamp_facets` applies it
through `FACET_STAMP_SQL` and returns immediately on v1, where the columns do not exist.

**A stamp is additive, and never fails a write.** Each axis is written through a
`CASE WHEN ? = '' THEN <column> ELSE ? END`, so a second writer that knows only the
surface cannot blank a scope the first established. `_stamp_facets` swallows every
exception and logs, because a raise would land inside `HistoryConsolidator._consolidate`'s
try while `billed` is still `False` — the attempt would be recorded as never having
happened and all four consolidation entry points would re-arm on every idle tick, forever,
with no backoff. A lost facet costs one carve filter; nothing else reads the column.

**Two writers hold real identity, and only those two thread it.** The history
consolidator builds the facets in `_session_facets(meta, key)` and passes them to both
`_write_structured_memory` and `_save_lessons`: `crew` from the session's `agent`
metadata — the **crew alias**, never the kiro-cli agent template, whose namespace is
disjoint and whose use here would resolve `default` for exactly the crew that configured
otherwise — `surface` from `messaging.link.telemetry_channel_of`, which returns a bounded
label and never the raw session key, and `session_key` verbatim. `promote_episodic_patterns`
stamps `derived_from` with the canonical episode's id, which is the only surviving trace
of provenance because that method tombstones the cluster it promoted. `write_lesson`
mirrors its existing `repo_scope` onto `scope` when the caller named none.

`scope` is an INDEX-ONLY PROJECTION: `value_json` stays authoritative and the lesson
reader keeps reading it, because two sources of truth for a scope is how a carve silently
widens. The doc's `repo_url` / `code_path` / `package` trio is deliberately not built —
no deterministic source for it exists here (the git-origin probe answers `None` for every
worktree and spawns a subprocess per call, the branch helper returns an egress-redacted
value that will not compare equal later, and the manifest the doc reads for `package` is
not part of this build), so `scope` carries the one repository axis that has a live
evaluator and a live carve.

Every other writer — the CLI, the dashboard memory routes, the task runner, the channel
gateways — stamps nothing, and its rows carry the `''` defaults. Those callers hold no
crew or surface identity at the point of the write, so a stamp there would be an invented
value rather than a recorded one.

#### Who reads a facet

Two methods on `VectorMemoryStore`, and they are the only readers: `list_by_facets` pages
the rows matching a carve, and `count_by_facet` answers "what is actually in this store's
memory" — how much each crew, surface, scope, session or kind contributed. Both take
`filters` as a **mapping from facet name to exact value**, ANDed together, plus an optional
`kind`.

A mapping and deliberately not a `MemoryFacets`: the dataclass spells absence and "not
applicable" identically (both `""`), which is right for a stamp and would make one carve
unaskable here. **An axis the mapping omits is unconstrained; an axis mapped to `""`
selects the rows no writer attributed** — and "which rows did nothing stamp" is the first
question an operator asks when a carve comes back short. Live rows only, like every other
reader in the engine, which is also what lets the query use the `(column, is_deleted)`
indexes.

**The SQL lives in `memory_schema`, not in the engine, and that placement is load-bearing
twice over.** It names `memory_items`, a relation only the crew lineage has, so the same
literal inside the engine would be a statement that raises on every v1 file — which is
exactly what `test_memory_lineage_drift`'s "every relation the module names exists in both
lineages" refuses for `vector_memory.py` and its owners, and the composition contract
refuses for the `vector_memory_runtime` modules. And it keeps the one place a facet NAME is spliced into SQL beside
the dataclass those names come from.

**Names come from an allowlist derived from the dataclass; values are bound.**
`FACET_NAMES` is `tuple(field.name for field in fields(MemoryFacets))`, and the builders
iterate THAT tuple, consulting the caller's mapping for membership only — so the identifier
reaching a statement is always one of the module's own literals, however a caller spells
its key. An unknown key, an unknown group axis, and an unknown `kind` all raise
`UnknownFacet` rather than being dropped, because a silently ignored filter WIDENS a carve:
a caller asking for one crew would be handed every crew's rows under a heading naming
theirs. `GROUPABLE_COLUMNS` is `FACET_NAMES` plus `kind` — `kind` is the row type rather
than a stamped attribution, so it stays out of the filter allowlist's derivation while
remaining a legitimate group axis.

**A facet query on the v1 lineage REFUSES**, with `memory_schema.FacetsUnsupported`, and
the refusal is the same at every surface. An empty page there would say "this crew has no
memories" about `config_dir()/"memory.db"` holding thousands of unfaceted rows — the one
wrong answer this seam can give, since an operator reads it as a writer bug. The
discrimination is `self._lineage`, resolved once in `init()` from the file's own schema:
never a `hasattr` probe and never a `try`/`except` around `no such column`.

**Three of the five axes are indexed, and the docstring says which.** `scope`, `crew` and
`surface` each have a `(column, is_deleted)` index and seek; `kind` alone rides
`idx_mi_kind_live`; `session_key` and `derived_from` have **no index** and scan. That is
left as it is on purpose: both are high-cardinality identifiers reached from a row the
operator already has in hand, so they are needle lookups rather than store-wide aggregates,
and two more indexes on a write-heavy table are paid for by every consolidation pass.
SQLite may scan the creation-time index to satisfy ordering; that remains a full
scan rather than a facet seek. Pairing an unindexed axis with an indexed one recovers
the seek. The plans are pinned by
test, so the claim cannot rot into a wrong promise.

Both reads are bounded by the builder rather than by each surface: `MAX_FACET_PAGE` rows per
page and `MAX_FACET_GROUPS` distinct values per count, the latter because `session_key`
cardinality is unbounded. The count is ordered by population, so the truncation drops the
least populous tail. Paging orders `created_at DESC, id` — the tie-break on the primary key
is what makes a page stable, since one `created_at` tie is enough to show a row twice and
hide another.

**Two surfaces, and the store they read is answered differently.** `kirocrew memory carve`
takes `--store`, one flag per facet, `--kind`, `--count-by`, `--limit` and `--offset`; it
dispatches BEFORE `_memory_cmd`'s shared store is opened, for the same reason the backup
verbs do — that store is hardwired to the default store's path. It opens the named
store through `declared_store`, the opener the route reaches through
`ContextBuilder.ensure_store`, so a V2 member store is carved rather than refused.
`GET /api/memory/carve`
routes through the shared `?store=` resolver every store-scoped memory route uses (see
[Which store a dashboard route reads](#which-store-a-dashboard-route-reads-store)):
with the parameter ABSENT it reads the global store, preserving the dashboard's default
behavior. An unverified `X-Session-Key` must never select a silo. With it PRESENT the
request takes the owner gate, so naming another crew's silo requires the dashboard owner's own
identity and is unavailable to an agent or an MCP tool, which have none to present. What
must not grow here is a store dimension that skips that resolver — a hand-read `?store=`
in this handler would be exactly the cross-silo read the file boundary exists to prevent.
An absent parameter reads the global v1 store and gets the
refusal, `409` with `code: "facets_unsupported"`. An unknown `count_by` or `kind` is `400`
`unknown_facet`; a silo whose vector tier cannot be stood up is `503` `store_unavailable`,
reported rather than answered from the global store.

An unrecognized *query key* is ignored rather than refused, and that asymmetry with the
store's `UnknownFacet` is intended: a request legitimately carries keys that are not filters
(`?token=` among them), so a route that 400'd on those would break query-token auth. The
route never forwards a caller key as a column name, so the enumerable inputs — `count_by`
and `kind` — are the two it validates.

**Neither read is an MCP tool, and that is a judgement rather than an omission.** No verb
in the `kirocrew memory` group has an MCP twin: the facets are attribution metadata about
who wrote a row, not recallable content, and an agent already receives its memory through
context injection and `learn_list`. There is also nothing for a model to do with the answer,
and the safe shape of the capability — read only the caller's own bound store — is precisely
the shape that makes it useless as a tool, since an agent cannot ask about a store it is not
in.

**There is no `embedding_dim` column, although the design asks for one.** Its stated
purpose — "store the dim, do not assume 1024" — is already met without storing anything:
a vector's width **is** `length(embedding) / 4`, derivable from the blob whenever it is
wanted, and the two comparability checks read the blob's byte length rather than any
column. As stored data the width could only DRIFT from the vector it describes, and it
would: six lazy-backfill and repair statements set `embedding` alone, so a backfilled row
would carry a fresh vector beside a stale or NULL width. A write-only column that can
disagree with its own subject is worse than no column. A `GENERATED ALWAYS` column would
make the drift impossible, and is still rejected: it requires SQLite 3.31+, this build
documents no SQLite floor, and no generated column exists anywhere else here — an
undeclared version floor is a poor price for a column nothing reads. Note the unrelated
config key `memory.embedding_dim`, which is the live embedder's width and IS read.

**The two version series are disjoint on purpose** (`{1, 2, 3}` against `{1001}`) and
`init()` applies migrations by set membership, so neither lineage's DDL is reachable
through the other's loop. That is the third barrier, and it fails LOUD rather than
silently: were detection ever bypassed on a crew file, v1's
`CREATE TABLE IF NOT EXISTS semantic_memory` silently no-ops against the view and then
`_migrate_v2`'s `ALTER TABLE semantic_memory ADD COLUMN embedding` raises
`Cannot add a column to a view`, which `_migrate_v2` re-raises because it swallows only
`duplicate column`. That happens inside `init()`, before any write.

**Timestamps are TEXT ISO-8601, never the `REAL` a numeric schema would reach for.**
Seven sites rank `created_at` / `updated_at` by lexicographic string comparison and two
more parse them with `datetime.fromisoformat`; one of the seven is
`_enforce_episodic_cap`, the episodic CAP EVICTION, where a wrong order tombstones the
wrong memories. SQLite also sorts REAL before TEXT, so a mixed column is worse than
either choice on its own.

**`UNIQUE (key)`, not per-kind uniqueness.** v1 spells this `key TEXT PRIMARY KEY` — one
row per key, period — and per-kind uniqueness is strictly WEAKER: it would let
`pref.color` exist as both a directive and a fact, and the `semantic_memory` view would
then return two rows where every statement in the engine expects at most one. SQLite
treats NULLs as distinct in a unique index, so episodes (`key IS NULL`) stay
unconstrained and are identified by `id` alone. A semantic row's `id` is deterministic
from its key (`semantic_item_id`, the `key:` namespace), which is why no writer needs
`last_insert_rowid()` — the engine has no such call.

**V1 keeps its existing lineage.** New member stores are created explicitly with
the crew row schema, record metadata/revisions, history/revisions, consolidation
receipts and FTS. The `member_database` singleton records `format_version=1`,
`member_id` and `store_id`. The expected stable identity comes from canonical
admission. Ordinary opens validate it and the schema without repair or migration.
The one exception is additive: `memory_fts` declares `path UNINDEXED`, so a write
finds its old search row through the index `memory_fts_path` on FTS5's own content
table (`memory_schema.MEMBER_FTS_PATH_INDEX_SQL`) instead of reading the whole table.
A new store is created with it, and an admitted open adds it once to a store made
before it (a busy store retries at the next open). The format stays 1: an older
build opens, reads and writes a store that has it, and SQLite keeps the index
current through that build's writes too.
Legacy unowned crew-lineage files retain V1 behavior. Unsupported old private V2
files are refused unchanged; no path reinterprets them as V1.

**Whole-install portability includes named stores.** Snapshot and export/import
carry member SQLite databases and manual profiles, using SQLite backup to include
committed WAL contents without shipping WAL or SHM files. Merge keeps an existing
store whole; replace coordinates namespace and active-handle locks. Host-local
execution logs and backup directories remain outside the bundle. Dedicated member
recovery is described under [Automatic backups](#automatic-backups-memory_backuppy).
The injection audit `scan_memory` opens declared stores, including learned history,
revisions and consolidation evidence, and labels each finding with its store.

### Semantic Memory

The scoring descriptions in this section and Episodic Memory describe Global
**V1**. Newly created member stores use the separate
[Member V2 retrieval policy](#member-v2-retrieval-policy). A nondefault filename
alone does not enable V2; canonical admission must supply the stable member/store identity to the explicit database open.

SQLite table `semantic_memory` — structured key-value store with:
- **Allowed keys**: `_BUILTIN_PREFIXES` is `pref.*`, `project.*`, `user.*`, `lesson.*` (+ user-configurable `extra_prefixes`). The first three are the fact prefixes the consolidation prompt offers the LLM; `lesson.*` is the lessons tier writing into the same table.
- **Key format**: `^[a-z][a-z0-9_.]*[a-z0-9]$`, max 100 chars; value JSON max 4,096 bytes. The lower bound is a decoded one: a value that is null, empty, or only whitespace is refused as `VALUE_EMPTY`, so no row can hold a value that reads as absent. An automated consolidation write is also held to 2,000 characters per value as the facts block renders it (`_MAX_CONSOLIDATION_SEMANTIC_VALUE_CHARS`; a dict or list counts as its JSON text, non-ASCII as written), refused as `consolidation_value_size` in each write path, after kind routing, only when `validate_semantic` and the writer's metadata check would accept it, so a value the checks here refuse keeps their code and the conflict resolution below is not consulted; owner edits, imports, the dashboard and lessons keep the 4,096-byte ceiling alone.
- **Confidence gating**: writes whose source is not `user_explicit` require confidence ≥ `_DEFAULT_CONFIDENCE_THRESHOLD` (0.8); `user_explicit` bypasses the threshold
- **V1 conflict resolution**: `user_explicit` replaces an existing value; an automated source cannot replace an active user-explicit fact, unless the stored value is itself degenerate (null, empty, or only whitespace) — that row holds nothing for precedence to protect, and only an automated writer would ever repair it, so such a write is allowed and logged. Otherwise higher confidence wins, or the newer value wins when the confidence difference is less than 0.1. A tombstone (deleted row) is not recreated by an automated source: the write is routed to the review queue as a conflict proposal and the row stays hidden; only a `user_explicit` write revives it. V1 consolidation retains direct stale-key deletion and its semantic prompt, while extracted lessons keep their automatic consolidation source. An LLM confidence claim is not user evidence. Reaffirmation still refreshes confidence/source and reaches the original embedding and retirement paths. Owner edits retain shared revision checks. A rejected write logs a best-effort `conflict_skip` event; an unavailable event log does not prevent a V1 data write.
- **Injection detection**: the `_INJECTION_PATTERNS` regex set (`vector_memory_constants.py`) is scanned on every value write. A run of invisible characters (Unicode `Default_Ignorable_Code_Point`, such as a zero-width space or a soft hyphen; `_DEFAULT_IGNORABLE_RE`) cannot hide a directive: `_contains_injection` turns each run into one word joiner and scans `_INJECTION_PATTERNS_INVISIBLE`, the same patterns rewritten to let that mark sit inside a word or stand for whitespace. Words fused with no invisible character between them still do not match
- **Write-time embedding**: `_write_semantic()`'s publication tail embeds `"<key> <value_json>"` after the upsert (outside `_db_lock`, at `PRIORITY_BULK` — nothing blocks on it and the tail is reached from consolidation/import loops; same space-generation contract as `write_lesson`) and persists the struct-packed, un-normalized vector into the row's `embedding` column. The upsert's conflict clause keeps the stored vector when the value is unchanged (a re-affirmation — the tail then skips the redundant embed) and clears it when the value changed, so a row never ranks by a vector for text it no longer holds. `lesson.*` keys are excluded (`write_lesson` owns their vector — raw rule text). `set_semantic_if_absent()` (bulk import) defers embedding to the backfill sweep, like `write_episodic(defer_embedding=True)`. Rows missed while the model was absent — plus rows cleared by `reconcile_embedding_space()` — are repaired by `_backfill_semantic_kv_embeddings()` inside `backfill_missing_embeddings()`.
- **Audit trail**: `memory_events` table logs every create/update/delete with old+new values, bounded at `_MAX_EVENTS = 10_000`. The dashboard events API recursively redacts credentials and unsafe URLs on response for Global V1, named V1 and private V2. Stored events and their identities remain unchanged.

Retrieval formats `key: value` pairs in a `[Semantic Memory]` block and excludes `lesson.*` keys. With a query it uses `_SEMANTIC_VECTOR_WEIGHT` 0.6 × vector_score + `_SEMANTIC_KEYWORD_WEIGHT` 0.4 × keyword_score; `_stored_similarity_scorer` embeds the query once and reads stored vectors. When the query vector is available, a row without a vector contributes zero on that term; without embeddings, retrieval uses keyword scoring. Explicit identity terms supplement keys and values. V1 startup reads eligible `pref.*` rows through `get_preferences_context`, with the DATA-only wrapper and no query embedding, as protected context bounded by the `prefs_startup` allowance: below the cap the block is complete; past it whole rows are kept in request-relevance order up to the cap, and an omission notice naming the count and pointing at `memory_recall` is always emitted; with `memory.inject_activity` on, the other semantic facts arrive query-ranked in the budgeted `[Memory activity]` block through `get_semantic_context(facts_only=True)`, which embeds the request. On both V1 and V2, `get_semantic_context` skips a fact line that does not fit the remaining `cap` and keeps trying the lower-ranked lines, so one oversized row never empties the rest of the block. With the switch off they are retrieved explicitly through `memory_recall` or the activity-enabled Python reader. V2 also leaves fragment retrieval to `memory_recall`, which has its own total response cap.

The keyword half's ROW side — the regex scan, set build, and Snowball expansion over a row's key and value — depends only on that row's own text, so it is memoized by `_row_stem_tokens`, bounded at `_ROW_STEM_CACHE_SIZE` entries. The memo is keyed on the TEXT rather than on a row key or rowid: an updated value hashes to a different entry, so no write path has an invalidation step to forget and a stale token set can never be served for text the row no longer holds. Only the row side goes through it — query text has one distinct value per user message, so memoizing it would evict the bounded row population the memo exists to keep. This is a separate memo from the per-word `_stem_one` cache (`_STEM_CACHE_SIZE`), which the row memo populates on a miss. A memo entry is a `_RowTokens` — the frozenset itself, carrying the text's distinct `\w+` word count from the same `re.findall` — so lesson ranking's length factor (`_shared_lesson_stems`, through `_row_distinct_words`) reads it instead of re-scanning every lesson on every query; an unmemoized (wide) scan still counts per call. Because the entry is keyed on the text, an edited lesson gets its own count.

**A scan wider than the cache bypasses the memo, by design.** Both row-side callers (`get_semantic_context` and `_rank_lessons`) ask `_row_stem_tokens_for_scan()` for the form to use, passing the number of entries the pass will touch — two per row for the semantic scan, one per lesson — and get `_row_stem_tokens_uncached` when that exceeds `_ROW_STEM_CACHE_SIZE`. A repeated full-table scan is LRU's worst case: past the bound every lookup evicts the entry the next one needs, so the hit rate is not degraded but exactly zero, and the memo costs the wrapper plus the retained frozensets while returning nothing. Nothing caps `semantic_memory` — only `_MAX_SEMANTIC_PER_CONSOLIDATION` per run, and `promote`/`import`/`migrate` bulk-write — so a store crosses that width on its own, which is why the width is checked per scan rather than assumed. Note also that the bound is in ENTRIES and therefore does not bound bytes: an entry retains its text plus a frozenset of words and stems, so a filled cache spans roughly 9 MiB for ordinary values to ~296 MiB for `_MAX_VALUE_BYTES` values of short words, held for the process's life. Size the constant against that ceiling.

For repeated query-aware context builds, `_SemanticScoringSet` holds exactly the active non-lesson columns used for ranking and rendering (`key`, `value_json`, `updated_at`, `embedding`) rather than scanning `semantic_memory` each time. Its `(in-process generation, PRAGMA data_version)` token refreshes after this store's semantic upserts, deletes, embedding writes/backfills, and embedding-space reconciliation, or after another process commits to the same database. Each local writer advances the generation before it releases `_db_lock`, so a reader cannot observe a committed semantic change while still accepting the prior resident set. The snapshot's size budget is `_semantic_scoring_max_bytes()`: `clamp(_SEMANTIC_SCORING_MAX_BYTES floor = 64 MiB, _SEMANTIC_SCORING_AVAIL_FRACTION = 1/16 of available memory, _SEMANTIC_SCORING_CEILING_MULTIPLE × floor = 16 × 64 MiB = 1 GiB)`. Available memory is the cgroup-clamped probe the dynamic sub-agent cap uses, so a container's limit binds; when it cannot be read the floor is kept, so a small or unmeasurable host never retains a resident set larger than the fixed 64 MiB it retained before. A store whose scoring columns exceed this budget, or SQLite without `data_version`, keeps the established per-call scan, preserving freshness without unbounded gateway-process retention. The budget is computed per store at each build and reads available memory at that moment, so several stores in one gateway can each hold a resident set up to their own cap (each bounded by the 1 GiB ceiling), and a later build sees the memory earlier builds and other work have already taken.

**Work derived from the resident set lives on the set.** `_SemanticScoringSet.derived` holds, for the set's lifetime, the row token sets (a memo keyed on the text, so the LRU-width bypass above does not apply to it, capped at `_SCORING_TOKEN_MEMO_MAX_BYTES` (64 MiB) of estimated retention; past the cap rows are tokenized per call). With numpy the V1 fact scan reads row terms from `term_index.RowTermIndex` instead (`_scoring_term_index`): built once per set under a per-set lock, it holds each row's key and value terms as `uint32` ids into one vocabulary (~11 MiB for 19,056 texts where the per-text memo needed ~110 MiB and so covered only ~60% of them), and one `numpy.isin` gives each text's matched terms, which is all the scoring reads of them. A key text that changed since the build (an identity edit) is tokenized through the memo; past `MAX_TERM_IDS` the index declines and the memo serves the set and, per query width, references to the rows' own embedding blobs with their float64 norms (no second copy of the embeddings). When another connection's commit makes the set rebuild from the table, `_install_scoring_set` hands the replaced set's term index and its texts to the new set (`term_index_seed`), and the first build copies the term ids of every text the old index held instead of stemming it again; only new or changed texts are stemmed. Terms are a pure function of the text, so the index equals a build from scratch (`test_semantic_scoring_patch.py` pins this). The build copies the old vocabulary, and past the growth bound `RowTermIndex.patched` uses it starts over without the seed. Measured on a synthetic store of 8,787 facts: the rebuild's term index 690 → 44-68 ms, the facts read after the commit about 1,050 → 380-420 ms. A warm V1 fact scan then widens 128 rows at a time to float64 and takes the same 1-D float64 dot and per-row norm the per-row scorer takes, so every cosine is bit-identical to it (`test_memory_recall_resident_paths.py` pins this); a batched mat-vec is deliberately not used because it sums in a different order and moves the last bits of every score. It also copies only the rows it returns, and runs one set intersection per row. The per-call scan stays the fallback and runs the same scoring loop: the two rungs differ only in where row tokens and cosines come from. On either rung the scan looks up eligibility by record id for only the rows it scored, so it never scans `memory_record_meta`. Both derived parts are pure functions of the immutable rows, so replacing the set is the only invalidation. The lesson renderer memoizes each row's `(text, scope)` on `(key, value_json)` (`_lesson_render_fields`, 16,384 entries, bypassed for a wider population), and `memory_record_metadata.ineligible_record_ids` settles a non-`active` status without parsing a timestamp, taking one `now` per pass for the windowed rows.

**The first sessions after a restart find this state built.** None of it depends on the message, so the post-bind knowledge maintenance task (`_kick_knowledge_orphan_reclaim`), once its own pass has finished, waits for memory preparation (`_prebuild_memory_after_preparation`, shielding `state.memory_startup_task`, at most 900 s; skipped when preparation failed, because every store read refuses until it is ready), then runs `_prebuild_memory_in_thread` on a worker thread: for the default memory store's vector store it calls `memory_startup_prebuild.prebuild_startup_reads`, which builds the scoring set, its term index and the lesson ranking tokens (one background lessons render with a fixed query and no vector), in that order, and logs each step's time. It only reads: no row is written, nothing is embedded, the embed lock is never taken. A group the config withholds (`memory.inject_memory`, `memory.inject_lessons`, `memory.persistence_enabled`) is not built, a failed step is logged and left to the first session, and `shutdown_event` ends it between steps. It builds the structures the first session-start build would build and no copy of them, so memory after the first session is the same with or without it; a gateway that has served no session holds them earlier. Measured offline on a 19,056-text store: the first session's semantic read 1,676 → 113 ms and lessons render 404 → 115 ms; the prebuild itself 68 ms (scoring set) + 1,244 ms (term index) + 393 ms (lessons); traced retention 51 + 12 + 25 MiB, and process RSS after two session reads 194 MiB with it against 194 MiB without. `test/test_memory_startup_prebuild.py` pins the read-only, no-embed, same-result and group gates.

### Episodic Memory

SQLite table `episodic_memories` — conversation fragments with optional embeddings:
- **Write**: text validation (10-2000 chars), **prompt-injection screening** (`_contains_injection`, same pattern set as the semantic-KV path), tag sanitization, importance clamping (0-1), FAISS dedup (cosine > `_DEFAULT_DEDUP_THRESHOLD` = 0.88, configurable via `memory.episodic_dedup_threshold` — every store built from the install's config passes the loaded config to the constructor as `config=`, which applies it through `reconfigure(cfg)` before the store subscribes to the live watcher (so a reload landing during construction is not overwritten by the older snapshot), and the new subscription is then replayed (`ConfigWatch.replay`, only for a store built with `config=`; so a reload dispatched between the caller's load and the registration reaches the store; see the config spec), setting it together with `memory.episodic_max_count` and the other retrieval settings: `slack/gateway.py`, `cli_server.py`, `cli_commands_learn.py` (lesson store), `cli_commands_memory.py` (carve and import/migrate stores), the dashboard's standalone fallback in `dashboard/handlers/memory_services.py`, the ops-mission-control ledger indexer (`routes.py`) and lesson recall (`dispatch.py`), and named stores via `context._build_store_vectors`. A deferred write skips this similarity check, so the threshold is inert on a deferred-only store, but the cap is not. `onboarding_import.py` (a foreign `data_home`), `eval/` harnesses and the read-only injection audit keep constructor defaults at construction (no config applied, no replay; like every store they still follow later live `memory.*` reloads through the subscription); `test_every_construction_site_is_plumbed_or_exempted` fails on a new construction site that is in neither list). The dedup scan **skips tombstoned ("ghost") matches**: tombstone paths (merge, dashboard delete, cap eviction, stale retirement) set `is_deleted=1` but leave the vector in `_faiss_index`/`_faiss_id_map`, so a high-similarity hit may map to a deleted row. `_get_episodic()` filters `is_deleted=0` and returns `None` for those; the write loop `continue`s past a `None` match (mirroring `search_episodic`'s `if not mem or mem["is_deleted"]: continue`) instead of treating it as a conflict — otherwise a new memory matching a deleted one was silently rejected (data loss).
- **Injection screening (XPIA defense-in-depth)**: episodic text is derived from conversation transcripts, so a poisoned turn could persist steering instructions that get re-injected into future contexts. `write_episodic()` runs `_contains_injection()` (before the embed call) and, on match, drops the entry and emits an auditable `injection_blocked` event with `memory_type='episodic'`. The stored audit snippet is scrubbed with `redact_exfiltration_urls()` + `redact_credentials()` first as defense in depth; `/api/memory/events` also redacts all returned events. This mirrors the semantic-KV screen at `validate_semantic()`. **Residual (accepted risk)**: this is a best-effort regex screen: a determined owner can still steer their own long-term memory with phrasing that evades the patterns; long-term memory poisoning is an accepted residual. The screen raises the bar against accidental/opportunistic XPIA persistence, not against a motivated self-owner.
- **Search**: FAISS vector similarity with decay scoring: `cosine_sim × (0.7 + 0.3×importance) × exp(-rate×days_old)`, then MMR diversity reranking (Jaccard-based, `_MMR_LAMBDA` = 0.6). The decay rate is `_DEFAULT_DECAY_RATE` = 0.03/day, configurable per tag via `memory.decay_rates` (`_decay_rate_for`): keys are tags (case-insensitive, matching `_matches_tags`), the reserved `default` key replaces the built-in fallback, a multi-tag row uses the SLOWEST matching rate (smallest = maximum retention, so a broad tag can never age out a long-retention one), values are clamped to [0, 10] and non-numeric entries are dropped with a warning by `_sanitize_decay_rates`, which runs on every config apply as well as at construction, so a hand-edited rate is clamped and a garbage entry dropped identically either way. Both vector rungs (FAISS and the stdlib fallback) resolve the rate through the same helper; the keyword rung does no decay scoring at all.
- **MMR reranking**: Maximal Marginal Relevance balances relevance with diversity. Greedy iterative selection penalizes candidates similar to already-selected results. Prevents redundant episodic fragments from consuming the context budget. Configurable via `mmr=False` parameter to disable. The candidate pool is deliberately NOT truncated toward `limit` (that tail pick is the point of MMR); the only bound is the recall-safe `_MMR_MAX_POOL` = 1000 ceiling for pathological inputs.
- **Relevance threshold**: `_EPISODIC_RELEVANCE_THRESHOLD` = 0.55 cosine required for context injection, relaxed to `_EPISODIC_LONG_TEXT_THRESHOLD` = 0.42 for entries longer than `_EPISODIC_LONG_TEXT_CHARS` = 300 chars, on the reasoning that long texts dilute cosine scores. **Neither value is tuned, and the two classes it separates overlap** — measured, both are looser than the best achievable cut and the long-text relaxation is about twice the dilution it compensates for. Do not read 0.55 as a discovered boundary: [The admission gate is a loose cut, not a tuned one](#the-admission-gate-is-a-loose-cut-not-a-tuned-one) carries the measurement and the harness that produced it. The threshold reads the RAW `cosine_sim`, not the decay-adjusted score, so age and importance affect ordering but never admission. Admission runs BEFORE the decay ranking, MMR, and the `limit` cut: `get_episodic_context()` calls `search_episodic(relevance_filter=True)`, which drops sub-threshold candidates first, so a highly relevant but old memory cannot be ordered past `limit` by a cluster of recent-but-irrelevant rows that the gate would then remove — a case that otherwise returned empty context while an exact match sat in the store. `search_episodic()` defaults to `relevance_filter=False` and returns the full ranked set for dashboard/API/CLI use. The keyword fallback is unaffected because those rows carry no `cosine_sim` key at all. A query embedded with the model's query instruction is gated at 0.515 short and 0.375 long instead ([Recall queries take the model's query instruction](#recall-queries-take-the-models-query-instruction)).
- **Fallback ladder**: FAISS (needs faiss + numpy) → `_sqlite_vector_search`, cosine over the stored blobs → FTS5/LIKE keyword search (OR logic on text + tags) when there is no query embedding at all. The middle rung matters: faiss is an optional accelerator, not a declared dependency, so a stock install still gets vector recall from the stored vectors. Inside that rung the per-row dot product itself has two rungs, guarded by `_HAS_NUMPY` exactly as `_stored_similarity_scorer` is: the query vector is converted once outside the row loop, then numpy does the products where it is installed and `struct.unpack` + `sum` does them where it is not. The numpy resident and per-call rungs dot in float32, matching the stored dtype. The FAISS path takes the index's inner product over normalized vectors as `cosine_sim` and resolves the candidate rows by id through `_get_episodic_batch`, with no re-read of the stored vectors; index staleness is handled by the `data_version` drop and the load-time digest check rather than per candidate. These paths share the admission policy but do not promise bit-identical floating-point results.
- **Tag filter in SQL**: the keyword fallback and `get_episodic_list` filter tags through one helper, `episodic_search.tag_filter_sql`. It matches each tag against the stored `json.dumps` form (so `café` matches its `\u00e9` spelling on disk), quotes included so only a whole tag matches, with `%` and `_` escaped through `ESCAPE '\'`. The in-Python `matches_tags` and the scoring-set mask decode the JSON instead, and all of them answer the same.
- **Resident scoring set (the middle rung, with numpy)**: scoring reads only the embedding, `tags`, `importance`, `created_at` and the text LENGTH, and none of that changes between two searches with no write in between — so `_EpisodicScoringSet` holds those columns as numpy arrays and the search resolves row BODIES (`text`, `conversation_id`, `last_accessed_at`) for the ranked pool only, through the same `_get_episodic_batch` the FAISS path uses. Decay is a vectorized expression over the cached arrays, not a per-row Python dict build. Filtering still runs across the FULL population before `limit` — `tag_filter` and the relevance gate are masks over the cached arrays, never a top-k window, because a tag matching few rows would otherwise miss the pool entirely and return nothing where it returns hits today. The pool handed to MMR stays `_MMR_MAX_POOL`-bounded rather than `limit`, since the rerank reads each candidate's text. Eligibility is looked up by record id for only the rows that survive the tag and relevance masks, never by a scan of `memory_record_meta`, which grows with every revision and forget.
- **Scoring-set invalidation**: the validity token is `(in-process generation, PRAGMA data_version)`. `_invalidate_episodic_scoring()` bumps the generation and is called by **every** writer that changes which rows are scored or what they score as — `write_episodic`, `delete_episodic`, `_delete_episodic_row`, `_enforce_episodic_cap`, `_retire_stale_episodic`, `reconcile_embedding_space`, and `backfill_missing_embeddings`. Two of those are traps a naive append-only cache falls into: the backfill rebuilds the FAISS index only `if _HAS_FAISS`, which is False on exactly the install this rung serves, and a body lookup can never repair it (it drops ids that vanished but cannot surface ids that appeared, so recall degrades with no error); and `PRAGMA data_version` is the only in-band signal that a SECOND PROCESS committed to the same file, and both the scoring cache and FAISS search check it. Persisted FAISS loading additionally verifies database and index-file digests. `_touch_last_accessed` is deliberately NOT a writer here — `last_accessed_at` is never scored and is re-read per search with the bodies. A ratchet test (`test_every_episodic_writer_invalidates_the_scoring_set`) fails on a new `episodic_memories` writer that skips the hook. The set is bounded by `_EPISODIC_SCORING_MAX_BYTES` (64 MiB, ~10 MiB for 2,600 rows at dim 1024) and is disabled outright on an sqlite with no `data_version` pragma; either way the rung falls back to reading the population per call.
- **V1 cap**: `_DEFAULT_EPISODIC_MAX` = 10,000 active entries, overridden by `memory.episodic_max_count`. For V1, `_enforce_episodic_cap()` tombstones `ORDER BY importance ASC, created_at ASC` (lowest-importance oldest first) on write once the count reaches the cap. Every config-built store listed under **Write** gets the configured value through that `config=` argument, the loader floors it at 1 (a cap of 0 refuses every merge-only write even on an empty store; for a normal write 0 and 1 behave the same, keeping only the new row), and the live reload calls the same `reconfigure` again, so raising the cap stops evicting on the next write and lowering it trims on the next one — the key was parsed and dropped before, which silently pinned every install to the built-in 10,000. A merge-only (`preserve_existing`) write is refused rather than evicting when the store is full. `write_episodic` returns a bare `bool`; `write_episodic_outcome` (which it wraps) returns an `EpisodicWriteOutcome` (`WRITTEN`/`REFUSED`/`AT_CAPACITY`; `REFUSED` covers duplicates, similarity conflicts and unacceptable text, and is cursored as final; only the text refusals are final in fact, since a duplicate or similarity refusal can change once the colliding row is tombstoned, and the indexer accepts losing that later retry) whose capacity verdict is taken inside the transaction that refused the row, so a caller that cursors refused rows tells a capacity refusal from a duplicate without a second count that a concurrent `reconfigure` or eviction could change. The ops-mission-control ledger indexer uses it to leave capacity-refused entries pending for the next import. V2 bypasses capacity eviction and retains the stored episodes.

Episodic context retains `_DEFAULT_EPISODIC_LIMIT` = 8 results for explicit readers. On both V1 and V2, `get_episodic_context` skips an episode line that does not fit the remaining `cap` and keeps trying the lower-ranked lines; each kept line keeps its rank number, so a skipped episode leaves a gap in the numbering rather than a renumbered list. Fresh V1 session construction carries a query-ranked episodic slice inside the budgeted `[Memory activity]` block (`MemoryStore.get_activity_context`, capped at `_EPISODIC_INJECT_CAP`) while `memory.inject_activity` is on; warm turns and V2 construction do not query episodic fragments. Agent retrieval uses `memory_recall`, whose response includes only rows fitting the tool's total cap, including wrappers. Explicit Python callers may still request episodic context through `MemoryStore.get_context(include_activity=True, query=...)`.

### Read-volume counters (`_ReadCounters`, `read_counters()`)

Six monotonic per-store-instance integer totals recording how much the store READ. They exist because a whole-population scan is otherwise **unobservable from outside the process**: a SELECT moves neither `PRAGMA data_version` nor the WAL, so a second process cannot tell one materialized row from a thousand, and wall-clock timing is not admissible evidence of a read-volume claim. Counting is unconditional (a method call and a few integer adds per SELECT) — only the EXPOSURE is a surface decision.

| Counter | Counts |
|---|---|
| `statements_executed` | SELECTs routed through `_fetch_all_locked` / `_fetch_one_locked`, all tables |
| `rows_read` | rows those SELECTs materialized, all tables |
| `semantic_rows_read` | rows materialized by whole-population **semantic retrieval** scans |
| `semantic_full_scans` | how many such semantic scans ran |
| `episodic_rows_read` | rows materialized by whole-population **episodic retrieval** scans |
| `episodic_full_scans` | how many such episodic scans ran |

The marked scan sites (`_fetch_all_locked(..., scan=...)`, plus one direct `record()` inside `_build_episodic_scoring_set`'s own locked block) are exactly the whole-population reads: the V1 and V2 semantic candidate helpers used by `get_semantic_context`, `get_lessons()` unbounded (what the `_stored_similarity_scorer` callers score over), `_sqlite_vector_search`'s per-call read, the resident scoring-set build, and the V2 episodic candidate scan. A bounded read — V1 `get_semantic_context` with no query, `get_lessons(limit=N)`, any keyed lookup — contributes to the all-tables totals only, so a rising `*_full_scans` always means a population was re-read. On the episodic side both rungs land on the same counter, so `episodic_full_scans` rising with WRITES rather than with searches is what the resident set looks like from outside; the semantic surface carries the same resident set (`_SemanticScoringSet`, above), so `semantic_full_scans` likewise rises with a semantic write rather than with a repeated query — an oversized store or a library without `data_version` is the exception that keeps a per-call scan.

Semantics that matter to a caller: per instance and per process (two processes over one file report their own reads independently, never a shared total), never persisted, never reset, and no timing metric is recorded or derived. Every increment and `read_counters()` take the counters' own lock (pooled reads run outside `_db_lock`), so a snapshot is untorn and no count is lost to a concurrent reader. Two identical `GET /api/memory/observability?q=…` calls with no write in between, compared field by field, are the intended probe.

#### The admission gate is a loose cut, not a tuned one

`_EPISODIC_RELEVANCE_THRESHOLD` is a binary classifier over (query, fragment)
pairs, so the only honest description of it carries both error rates and the two
cosine distributions it has to separate. Measured over the real
Qwen3-Embedding-0.6B GGUF and a real `VectorMemoryStore`, against the committed
50-topic corpus in `src/kiro_crew/eval/bench/admission_corpus.py` — each topic
stating one fact twice, once under the 300-char cutoff and once above it, so both
branches of the gate are scored on the same facts:

| | relevant cosine (n=50) | irrelevant cosine (n=2,450) | at the shipped gate |
|---|---|---|---|
| short, ≤300 ch, gate 0.55 | min 0.555 · p50 0.750 · p90 0.826 · p99 0.875 · max 0.875 | min 0.136 · p50 0.367 · p90 0.475 · p99 0.550 · max 0.617 | P 0.649 · R 1.000 · **F1 0.787** |
| long, >300 ch, gate 0.42 | min 0.452 · p50 0.671 · p90 0.755 · p99 0.840 · max 0.840 | min 0.143 · p50 0.337 · p90 0.434 · p99 0.512 · max 0.570 | P 0.132 · R 1.000 · **F1 0.234** |

Pooled, that is P 0.220 · R 1.000 · F1 0.360, over all 5,000 pairs. Recall is
1.000 in every view — the gate drops nothing relevant — while it admits 27 of
2,450 irrelevant short fragments (1.1%) and 328 of 2,450 irrelevant long ones
(13.4%). It is loose, not selective.

**The two distributions overlap, so no threshold value separates them.** Irrelevant
short cosines reach 0.617 while relevant ones start at 0.555; irrelevant long reach
0.570 while relevant start at 0.452. Every cut therefore either admits irrelevant
fragments or drops relevant ones, and the constant is choosing a point on that
trade-off rather than applying a boundary someone located. The best single value on
a 0.01 grid is 0.62 short and 0.57 long, both F1 0.958 at P 1.000 · R 0.920 —
perfect precision bought by dropping 4 of 50 relevant fragments. **That is a
finding, not a pending change**: moving the constant changes what is admitted on
every existing install, which is a behaviour change and is deliberately out of
scope for the measurement.

**An F1 near 0.98 is reproducible here and is not evidence of tuning.** Give each
query exactly one distractor — the 1:1 shape a "50 relevant + 50 irrelevant"
protocol describes — and the shipped gate scores F1 0.976 pooled (0.990 short,
0.962 long). But under that same balance *every* threshold from 0.51 to 0.58 scores
F1 ≥ 0.98 on short fragments, so such a number is consistent with any value in an
eight-step band and cannot have selected 0.55. A 1:1 benchmark is the wrong
instrument for this constant: it asks the gate to beat one distractor, while
`search_episodic` scores the query against every embedded row in the store. Report
the distributions, or the headline hides the overlap.

**The long-text relaxation over-corrects, and is the larger of the two errors.**
Dilution is real but small — the same fact stated long scores 0.079 lower at the
median (0.671 vs 0.750). The 0.13 relaxation is roughly twice that, and it ignores
the irrelevant class shifting down by a similar amount (median 0.337 vs 0.367, max
0.570 vs 0.617). The per-branch optima differ by 0.05, not 0.13, which is why long
fragments' precision is a fifth of short fragments'.

**The overlap is only a real finding if the labels are**, so the highest
wrongly-admitted pairs were reviewed by hand. The top short ones are a password-reset
window matched by a credential-rotation period (0.617) and a page-escalation timing
matched by an app-store review time (0.615): same shape, "how long until X",
different fact. That is the confusion a cosine gate cannot resolve, and the reason
a high cosine must not be read as relevance.

Every number above moves with the embedding model, so they are printed by the
harness rather than asserted by a test; a model upgrade is a reason to re-measure,
not a red build. The figures were produced with the `sqlite_cosine` backend, faiss
absent — the two vector rungs agree to float64 epsilon, so the rung does not move
the numbers. The measurement CLI that produced them is not kept in the tree; the
same pair cosines are scored by the `member_v2` harness (`ci.yml`'s member-recall
step, `scripts/ci-member-memory-benchmark.py`), whose report carries the admission
confusion per mode. The corpus itself is pinned in the default suite:
`test/test_episodic_admission_bench.py` runs `validate_corpus` over
`src/kiro_crew/eval/bench/admission_corpus.py`, refusing any fragment
`write_episodic` would drop (length bounds, the 300-char branch cutoff, injection
patterns, the 80-character text-hash dedup). Nothing substitutes the toy embedder
for the real model, which would turn a semantic threshold measurement into a
term-overlap one while still printing a plausible F1.

#### Recall queries take the model's query instruction

Qwen3-Embedding is trained with an instruction on the query side only. Its model
card's `query` prompt is `Instruct: Given a web search query, retrieve relevant
passages that answer the query\nQuery:<text>`, and stored documents stay plain.
`_try_embed(text, query=True)` adds that prompt on the shared embedder when
`embeddings.query_instruction_applies(model_id)` holds, and flags the returned
vector `instructed`. Every recall query passes `query=True`: V1 episodic and
semantic context, lesson ranking and its startup embed, V2 `recall` (the
`memory_recall` tool and the Memory page's Test recall), the Memory page's
episodic search and `kirocrew memory search`. Writes, backfill, dedup,
contradiction and supersession lookups compare memory with memory and stay plain,
so stored vectors never change and nothing is re-embedded.

| Model (`model_id`) | Query instruction | Why |
|---|---|---|
| bundled `qwen3-embedding:0.6b` | yes | query-side only, per the model card |
| `ollama:qwen3-embedding*` | yes | the same model family |
| `ollama:` anything else, e.g. `nomic-embed-text`, `embeddinggemma` | no | these also want a document prefix, and stored memories are never re-embedded |
| `custom:sha256:<digest>` (a custom GGUF) | no | the id names no model family |
| a caller's own `embed_fn` | no | there is no model id to check |

The instructed query lands on a lower cosine scale, so each gate reads its own
floors for it: `memory_v2.INSTRUCTED_*_COSINE_FLOOR` and
`_EPISODIC_INSTRUCTED_*_THRESHOLD`, picked by the vector's flag. A plain query
keeps the old floors. Each instructed floor is the highest value, on a 0.005 grid,
whose recall on the memory recall dev set (878 labelled turn and memory pairs, 349
relevant; 354 with a memory of up to 300 characters, 524 longer) is at least the
plain floor's. The cosines come from the production path, the bundled Q8_0 GGUF
through the vendored llama.cpp:

| Gate | Plain floor: P / R | Instructed floor: P / R |
|---|---|---|
| V2 short (≤300 ch) | 0.62: 0.471 / 0.303 | **0.55**: 0.508 / 0.303 |
| V2 long (>300 ch) | 0.57: 0.589 / 0.263 | **0.57**: 0.739 / 0.271 |
| V1 short (≤300 ch) | 0.55: 0.397 / 0.440 | **0.515**: 0.500 / 0.440 |
| V1 long (>300 ch) | 0.42: 0.533 / 0.800 | **0.375**: 0.513 / 0.800 |

Over all pairs, the instructed query at floor 0.50 has P 0.589 / R 0.481; the
plain query reaches that recall only between floors 0.50 (P 0.484 / R 0.596) and
0.55 (P 0.500 / R 0.387). The V1 long gate is the one that does not gain: at its very loose point the two scales give the same trade-off. An
instruction written for this task ("Given a message to an AI agent, retrieve the
agent's memories that help it respond") was measured too and did worse than the
model's own prompt at every floor. The dev set is exploratory and lesson-heavy,
so these are operating points, not calibration, like the floors above.
Lesson and V1 fact ranking have no cosine floor; their 0.6/0.4 hybrid weight sees
the cosine shift as a slightly smaller vector term. V2 `operating_point` reports
the floors the gate applied. The `Instruct: <task>\nQuery:` text has one formatter, `embeddings.query_instruction_text`, which the app embedding SDK's `instruction` argument also uses.

### Member memory experience and lifecycle

Global Memory is **V1**. Explicit member creation allocates a unique empty **V2**
store before publication. Automatic discovery registers agents on Global V1.
Existing members retain their exact V1 binding. Only explicit new member
creation provisions a member database; member edits never migrate a V1 binding
or create a replacement for missing memory (the one deleted-file case above is
repaired on chat open, not by an edit). Existing V1 data is preserved.
The crew editor describes each member's memory ownership and states that V2 is
available only when creating a new crew member. Existing members retain their
current version and have no migration or provisioning action in the editor.
Canonical configuration records the immutable member/store IDs, and the database
identity validates those exact IDs. Display names, templates and workspaces do
not select the store; a member database cannot be shared or rebound. Ownership validation is specified in
[config](config.md#named-memory-stores-memory_storespy).

Both versions record accepted changes in additive revision metadata. Content
equality ignores the physical `updated_at` refresh, so an otherwise identical
semantic write does not append another revision. Full audit snapshots retain
both raw timestamps, and `created_at` remains part of record identity. Changed
content or metadata, and an explicit proposal resolution, still advance the
revision. V1's physical write and timestamp refresh behavior remain unchanged.

CLI and dashboard updates pass only their requested `changed_fields` to
`persist_member_config`, which merges them over the current member record under
the config lock. Concurrent edits to other fields survive. A newly provisioned
binding must be included and still passes all ownership checks. Creation refuses
every occupied member key, including null or malformed entries, with
`MemberAlreadyExists`; the dashboard preserves its `agent_exists` conflict response.

Member identity controls product routing. It does not provide an OS filesystem
confidentiality boundary. Owner-selected copying leaves the source unchanged;
raw agent file writes cannot modify managed SQLite state.

| User flow | Memory behavior |
|---|---|
| Ordinary assistant without a selected member | Existing Global Memory V1 behavior |
| Member DM, without conductor mode | The owning execution record's member/store IDs; existing V1 bindings stay V1, explicit newly created members use V2 |
| Conductor mode | Each delegate retains its own binding. A target member is explicit and admitted by ordinary delegation/tool/app policy; omitted targets inherit the parent |
| Scheduled work | `member_id` pins the member separately from its provider template. Creation, firing and resumed chat validate the pinned store |
| Restart or continuation | The owning record retains the same frozen execution context |
| Unavailable or corrupt memory | Learned-memory operations report unavailability; manual essentials remain usable. No global fallback or replacement empty database |
| The first Bot (`mate`) | An ordinary member, created with its own private V2 store like any explicit creation; never on Global memory ([crew mode](crew-mode.md)) |

The memory page is its own Settings entry, **Settings > Memory**
(`/settings/memory`; `pages/settings/MemoryPanel.tsx`, routes in
`pages/settings/memoryRoute.ts`): inside Overview it was too hard to find. It has
separate global and member views. Member links address
`/settings/memory?store=<store>`; every member data request carries that explicit
owner-authorized store. An old `/settings/overview?view=memory…` link (or bare
`/settings?view=memory…`) is redirected there with its `store`, `focus` and
`lesson` kept. The global settings and global vector browser do not mount inside
a member view. Settings draws the page's one back row and the Memory title, so a
phone shows "‹ Account & Settings" and "Memory" above the store picker.

The page re-reads its whole view (lessons, rows, every count, backups) on the
dashboard's refresh signal, after a turn that changed the store list, and each
time the user comes back to it: the tab shown again after it was hidden, or the
window focused again after it lost focus (`memoryPage/useReturnCount.ts`). A
memory change made from a terminal (`kirocrew learn remove`, `kirocrew memory
backup`) sends the page no event, so that return brings it up to date. A page
left shown (focused or not; a hidden tab does not tick) also re-reads its whole
view every 30 s (`MEMORY_PAGE_POLL_MS`), whether or not the store list's counts
moved: a removed row and an added one leave the counts as they were. The timer
and the re-read on a tab shown again are `lib/pollWhileVisible.ts`'s. Neither
the return nor the timer re-reads while a draft is open or a document editor
has focus (a pending read disables the editor and drops its focus); closing the
draft, or the next tick after the editor loses focus, catches up.
On the Graph tab that re-read asks only for the overview: its memories are read
again when the overview's `revision` or `layout` differs from the one they were
read under, when the overview has no `revision` (an older gateway), after a
rebuilt layout, on Refresh, and about every 10 minutes while the tab is running,
checked at each poll (`REREAD_AFTER_MS`, on the tab's own clock, which does not
run while the computer sleeps; a hidden tab does not poll, so a window that
ended while it was hidden is caught at the first poll after it is shown again).
Refresh and that periodic re-read ask the overview with `reconcile=1` first, and
the server reconciles the layout whatever the store's stamps say, at most once
every 5 s per store (`StoreGraph.refresh`'s `force`, `FORCED_RECONCILE_SECS`;
any other value of the parameter is the plain poll); the memories are read again
under that answer. A plain poll reconciles only when the store's file stamp or
its revision counter moved, so it shows a change when one of those moved, and
anything else shows at the next Refresh or periodic re-read. At the same
revision a plain poll asks again only for a tile that never arrived (a failed
read). A tile's read-error notice shows only while a tile in view is missing:
it goes when the last missing tile arrives, when a pan leaves only cached tiles
in view, and when the view zooms out to topics (`settleTileNotice`); a search
or box-count notice stays.
The revision (`memory_graph_layout_api._nodes_revision`) joins three parts. The
first is the layout's build time and three counters in its meta
(`LayoutSidecar.nodes_revision`): placements (a new row, or one whose vector
appeared or changed, is placed and moves it), weights (bumped only when a
stored weight changes; weights are computed for the start of the current UTC
day, so on a store that fades they move at the UTC day change, seen by the first
refresh after it, when the decay rates change, or when the row itself changes:
its importance, its tags, or a new row) and
content. Content is bumped when a row leaves the file, and when the store's
`memory_revisions` AUTOINCREMENT counter moved since the last reconcile
(`memory_graph_service._revision_seq`); every accepted add, edit or forget
advances that counter in its own transaction. A reconcile runs when the store's
files change, and also when that counter moved with the files' stamp
unchanged; a failed counter read keeps the last value. The second part is a
token of the gateway process, since label code can change with an upgrade; the
third is a digest of the redaction chain's inputs besides the text
(`memory_graph_redact.exemptions`: its code and the installed context's two
exemption sets), since labels and the salted node ids depend on them. A write
that changes no memory record (a recall's `last_accessed_at`, an audit event, a
`memory_meta` row) leaves the revision as it was, and a vector write leaves the
content counter alone. A change of confidence or source alone, a new conflict
proposal or a gateway restart moves it with no label changed.

The Memories list filters on the lesson fields, the write origin (Source), an
experience's tags and, on a bot's store, the **Channel** (`surface`) and
**Member** (`crew`) that wrote each row (`memory_record_facets.FACET_GROUPS`; a
Global V1 row has neither, so it counts toward no value). These two groups
replace the gear tab's former Explore memory card, which grouped by the same
columns. On a phone the filter sheet has a search box that narrows every group's
values by label and keeps their counts; the wide rail has none. The phone layout
is keyed on `useIsMobile` (below 768 px), not on a width class, so the toolbar
wraps and the search box keeps its own row on a 640–767 px phone too. The wide
filter rail has the same search box and a hide control at its top; hidden, the
toolbar's Filters button (with the active count) shows it again, and the choice
is kept per browser (`kirocrew:memory-filters-collapsed`). The rail is sticky and
as tall as the window, scrolling on its own while the list scrolls; Confidence
sits at its top; each group lists its values most rows first (ticked ones first)
and scrolls inside 16 rows, with a fade and "Scroll to see more" until its last
row shows. Its right edge drags (or arrow keys move) its width between 200 and
420 px, kept per browser (`kirocrew:memory-filters-width`). Layout follows the
content area's own width, not the window's: below the rail plus a 480 px list
the rail gives way to the Filters button and the filter sheet. The detail stacks
below the list when the remaining width cannot hold a 320 px list beside its
384 px detail column; the filters then use the sheet too. A toolbar
narrower than 40rem (a container query) puts the search box on its own row.
Source counts an origin written as `<prefix>:<id>` under its prefix
(`memory_record_facets.source_group`), so the one-per-chat
`consolidation:dashboard:<session>` origins are one Learned from chat value; the
record keeps its full source. The list reads its rows and its counts as two
requests, so the first rows never wait for the counts, and the server keeps the
last few searches' row summaries (`memory_edit._cached_summaries`) until the
store changes, so a filter, sort or page reads only the rows it shows.
The browser never holds the whole store: every filter, sort, search, `ref`
selection and count runs on the server, which sends one page of 50 and exact
counts. The next page loads as the end of the list scrolls within 800 px of the
view, and "1–N of total" shows under the rows. The server also keeps the facet
counts per summary list, kind and filter set (`memory_edit._cached_facets`), so
a repeated filter is not counted twice; a write builds a new summary list, which
misses both caches. An off-screen row is neither laid out nor painted
(`content-visibility: auto`), so a list scrolled deep stays smooth.
A date range (Today, Last 7 days, Last 30 days, or a custom from–to pair of
local days in the platform's date fields) filters on the time the list is
sorted by: `updated`, or `created` under that sort. It is a server filter
(`since` inclusive, `until` exclusive, UTC ISO; `date_field=created`, parsed by
`memory_record_facets.parse_filters`), so every count agrees with the rows, and
it shows as one removable chip that Clear all also removes. A quick range is
kept by name, so "Last 7 days" moves with the calendar.

The Audit tab, on the global page and every bot's, lists the store's
`memory_events` newest first: what a write saved, changed, forgot, merged,
skipped or refused, with Event, Kind and Source in the rail, search over the key
and both values, newest or oldest first, and the same date range on the event
time. `memory_audit.list_events` filters, counts and pages in SQL over the whole
table; kind is derived as the list derives it (`episodic` is an experience, a
`lesson.*` key a lesson, any other a fact) and source counts under its prefix.
The rail folds every refusal code (`SemanticRejectCode`'s audited values but
the unsafe-text block) into one Refused item whose count is their sum; a
row's chip still names the exact refusal. The detail panel shows the key, kind,
source, time, raw `event_type`, the value before and after, and for a refusal
one sentence naming the rule (`memoryAuditLabels`). Nothing prunes the table.
Each Event, Kind and Source value in the rails, and each kind pill, carries a (?)
with one sentence on what the type means (`memoryTypeTips`); on a bot's page a
tip that speaks of the bot names it. The (?) sits outside the checkbox's label
and beside the pill, so opening it never ticks a filter or picks a kind.
Test recall, in the header's ⋯ menu on every width and on the global page too,
shows what a session start on this store admits from it. Both panes read
`session_start` from `GET /api/memory/context-preview`, which runs the
session-start build's own admissions (`session_start_store_preview` in
`context_assembly/store_admission.py`) on the memory route a session start
takes, with the same config gates and caps. `build_session_context` and the
preview call the same route helpers: `routed_memory_parts` (Crew's
`session_memory_parts`, whose V1 reads are `read_session_memory`, or, when a
provider replaces Crew's memory, its `replace_session_parts` blocks), then
`session_lessons_part`, then `augment_memory_part` (a read-only provider's block).
The preview returns one `{family, text}` part per block, in prompt order, and
takes each part's family from the helper that appended it, never from its
text: `memory` (Crew's memory blocks and `[Memory tools]` pointer, or a replacing
provider's memory blocks and the Crew documents it leaves in Crew), `lessons`
(Crew's lessons, or a replacing provider's rules and findings, whose span
`render.session_parts` returns as `SessionParts`), and `provider` (an augmenting
provider's block). The dialog shows each part verbatim under its family label and
parses none of it. At session start is a start with no first message; With this
message, once a task is typed, lists the parts the same start adds or changes
when the task is its first message (its V1 activity block and the lessons ranked
against it). The preview uses the default
window's caps and no project, so a project-scoped lesson is left out, and it
skips the later background admission that can drop `[Memory activity]` from a
large session. A bot's identity, rules and profile documents are not this
store's text and are not shown. The session-start build is bounded at
`_SESSION_START_PREVIEW_TIMEOUT_SECS` (60 s, past the model's 30 s cold-load wait,
so the first preview after an idle unload still answers), and a build that
outlives it answers `504 memory_recall_timeout`, which the dialog shows as its
error. The page mounts the dialog, so it opens on the
global page with vector memory off too. The embedding download's progress, its setup
errors with Retry and the model disclosure live in the Embedding Model card
(`EmbeddingSetupStatus`); whether the global store runs as vector memory is read
from the same status queries (`useVectorMemoryState`). The old Vector Memory card
is gone.

A wheel over the rail moves the innermost scroller under the pointer that can
still move (a value group, then the rail, `MemoryRail.routeWheel`) and never the
page; the rail's height is the part of its scroll area in view, so its end is
always reachable. The rail and the record detail open and shut over 225 ms
(width with the list reflowing beside it, the content clipped; the detail also
slides and fades, and switching records only crossfades); reduced motion snaps.
`ref` filters to exact records by ten hex digits of `sha256("kind:id")`
(`memory_record_facets.record_ref`, at most 500). `box` (`x0,y0,x1,y1` in layout
units, `memory_record_facets.parse_box`) requires `box_layout`, the layout revision the
Graph drew from, and accepts optional `box_kinds`. It filters to the
rows whose stored layout point lies in that box (`resolve_box`, read from the
layout file with no cap). List, selection refresh, preview and apply reject a
missing revision with 400 and a changed revision with 409 `stale_memory_box`,
before resolving any rows; the list shows the error and asks for a new box.
The Graph tab's hand-off carries the box and layout revision. Each node carries its
`record` and `ref`; a tap or click on one, or Enter on a focused one, opens that
memory (the one pressed, even when the shown set changes before the click lands,
because cosmos.gl's click index names the set it picked against) on the Graph tab itself, in the Memories tab's own detail view
(`MemoryRecordDetail`, hosted by `memoryPage/MemoryGraphDetail.tsx`, which reads the
record by `ref` and runs the same edit, forget, restore and history actions through
`useMemoryRecordEdit`): a 360 px side panel over the graph's right edge on a wide
screen, a sheet on a phone. A failed detail read offers the shared error notice's
agent hand-off, including when a failed re-read leaves a cached record visible
beside the edit's success feedback; no editable draft exists before the record loads.
The graph stays mounted behind it, so closing (or
Escape) returns to the same zoom and place. A box drawn on empty canvas offers "N selected" (`/api/memory/graph/select`)
and Show in Memories, which replaces the list's search, kind and filters with
one removable chip. The Graph fills the content width and the window height
below it (at least 420 px) and re-fits on resize. On desktop it follows the
Figma model: wheel or two-finger swipe pans, pinch or Ctrl/Cmd + wheel zooms at
the pointer, drag on empty canvas selects, Space + drag or middle-drag pans
(Space is taken only while focus is on the page body or inside the graph, so a
focused control elsewhere keeps it), and one line at the graph's bottom left says
"Hold Space to pan" (kept clear of labels; not shown on a touch screen, which has
no Space key, `useIsTouchDevice`); touch pans with one finger and pinches with
two (`memoryGraphGestures.ts`). A pinch zooms around the previous finger midpoint,
then pans by the midpoint's movement, keeping the same layout point under it
unless the pan reaches the layout bounds. These gestures are the camera's only
owner: cosmos.gl's own d3-zoom stays on its canvas even with `enableZoom: false`
and would start a pan on a one-finger touch event or a mouse press over a point,
from a transform `setViewTransform` never updates, so the tab gives it a filter
that rejects every event (`memoryGraph/cosmosZoom.ts`). The arrow keys move focus to the nearest node
(or cluster) on screen in that direction, Enter opens the focused memory or
zooms into the focused cluster, and Escape clears it; Escape anywhere on the
page also cancels an active box drag or a pending count and clears the selection,
through the shared Escape stack (`useEscapeLayer`); a cancelled drag selects
nothing on pointer-up, and a cancelled count cannot restore the selection.
Labels and the focus ring are DOM text over the canvas. Tags are filter toggles in rows and in the detail panel, which
shows each score as its bare value, the grouped source label (raw source on
hover), one Created time and plain-text revisions ("Edited · time", "Current").
New memory saves a fact or a lesson, picked at the top of its form; the ⋯ menu
has no create action. A row's filterable
chips (lesson category, applies, scope, tags, source) are toggle buttons that
tick or clear that value in its group without opening the row.

Colour follows the approved mock (S2/S3): the accent marks selection, primary
actions, checkboxes and Every session; an open or picked row is an 8% accent
tint; the row a Lesson saved link lands on gets the saved tint and an `--ok` bar
with "Just saved"; the picked kind pill is filled with the text colour on both
themes; each kind's icon has its own theme colour (fact `--info-text`, lesson
`--accent`, experience `--ok-text`); Global memory's avatar is the `--tile-blue`
tile; only Confidence below 0.5 is red.

The page's Graph tab, after Memories, draws every fact, lesson and experience
of the selected store from a layout the server builds and keeps
(`memory_graph_layout.py`, `memory_graph_sidecar.py`, `memory_graph_service.py`;
routes `/api/memory/graph/{overview,nodes,search,select}?store=`, the same
owner-gated resolver as the profile documents; a bot's lessons come from its own
vector tier, never the Global lessons file). The layout lives in
`graph_layout.sqlite` beside the store's database: a background build projects
the stored vectors to 64 dimensions (PCA), groups them with k-means and places
the cluster centres on a sunflower spiral (`_spiral_centres`): slot *i* at
*i* times the golden angle (137.508°, `GOLDEN_ANGLE`) and radius √*i*, each
cluster, biggest first, taking the free slot nearest its place in a classical
MDS of the centres, so similar topics stay neighbours; the discs are then pushed
apart until none overlaps, with a gap of 0.35 of the median radius. Each
cluster's rows are mapped with that cluster's own 2-axis PCA onto a disc of
radius 2.5 √count (`DISC_UNIT`, about 20 square units a row; `spread_disc`),
then each row, outermost first, takes the free slot of the disc's own sunflower
nearest it (`sunflower_fit`), so the most typical rows sit in the middle, the
disc fills evenly and no two dots sit on top of each other. Measured on the
23,010-memory store against the MDS layout this replaced (layout version 8):
the layout's area holds 50% disc instead of 30%, dots within 1 unit of another
fall from 19.5% to 0, and the links that cross between topics run to a
neighbouring disc more often (a median gap of 4.0 radii instead of 5.1); a
variant of concentric rings growing by φ, one sector per topic group, spread the
same store over 3 times the width with 6% disc and was not taken. A row with no vector joins the topic nearest the rows that share its
tags or key namespace, on that topic's own disc, which grows to hold it; what
is still unplaced goes on one disc labelled "No topic yet" (`NO_TOPIC_LABEL`).
The discs are then packed on the sunflower spiral again, each topic near its side
of the map and the no-topic disc, whose rows have no side, in the middle, and
pushed apart so none overlaps, the smaller disc giving way (`_settle_discs`,
`_pack`), in a fixed order, so a build is deterministic. A store that is still
embedding therefore keeps one round shape: on a copy of a 23,015-memory store
with 30% of its rows embedded, the no-topic disc held 7,739 rows and sat beside
the topics (86% of them farther out than the topics' 98th-percentile radius) on
layout version 14, and sits inside it on version 15. A row placed later that has
neither a vector nor a token goes onto the no-topic disc, or into the topic
nearest the middle when the file has none. A row placed later, or placed again
(a row that gets its vector moves from where its tags put it), then takes the
free slot of its topic's sunflower nearest that place (`LayoutSidecar.place`,
the build's count per topic kept as `slots` in the file's meta), so the slot a
moved row leaves is filled by its topic's next placement and a topic keeps one
filled round between builds; once a topic's slots are all taken, a row keeps
the place its map gave it. The file holds positions, the
per-cluster maps and each node's redacted id and label (`redacted`, below), never
unredacted memory text.
Snapshot staging excludes the layout, unfinished builds and their SQLite sidecars
before opening databases (`memory_graph_files.is_graph_layout_file`,
`snapshot_archive._staging_ignore`), so a hot layout journal cannot fail a backup.
Redaction keeps the same exclusion as defence in depth
(`snapshot_redact._is_derived_index`); the next graph read rebuilds the layout. Each graph read first
reconciles the file with the store (`StoreGraph.refresh`, keyed on the store
file's stat and a 16-byte fingerprint of each row's vector): new rows are
placed through their cluster's stored linear map, gone rows are removed, and
when more rows were placed this way than 20% of the rows the last build laid
out (`REBUILD_DRIFT`; a build of an empty store counts as one row), or the layout
version or vector width changed, a full build runs in the background while the
old file keeps serving. Drift waits while the store is still embedding (its count
of rows with no vector fell within `EMBEDDING_QUIET_SECS`, 120 s): each row that
gets its vector moves into its topic, and one build once embedding stops settles
the layout instead of one per fifth of the store. A build writes `.graph_layout.sqlite.<pid>.<random>.building` (on Windows
`.graph_layout.sqlite.<pid>.building`) until it is adopted; starting a build first tries to remove every such file left beside
the store, so a build that a gateway restart cut short leaves nothing behind
(`memory_graph_service._drop_unadopted_builds`). A memory write never touches the layout, so a graph
failure cannot fail a write. Until the first build finishes every route answers
`{"status": "building"}` and the tab says so. Each node carries
`weight`, recall's weight for it (`episodic_search.recall_weight`, the same age
decay recall ranks by, computed for the start of the current UTC day by
`memory_graph_service._weight_day`, the same day that keys the refresh), refreshed at the UTC day change (seen by the first refresh after it), when the tier's effective
default or per-tag decay rates change, or when the row itself changes (its importance, its tags, or a new row), which sets an experience's fade (never below 45%
opacity); a V2 store does not decay (`memory_decay.applies`), so its
experiences carry weight 1 and none fades. The look follows data-map tools
(DataMapPlot, Embedding Atlas, deepscatter). A memory takes its topic cluster's
colour (`graphColors.topicColors`): a muted OKLCH hue that the cluster centre's
angle around the middle of the layout sets, so neighbouring topics get related
hues. A row with no cluster is grey (`--muted`). Kind is the dot's shape, a
fact ●, a lesson ■ and an experience ▲ (`KIND_SHAPE`), and each kind pill shows
its shape as the key. The square and triangle have slightly rounded corners, on
the canvas and on the pills; cosmos.gl has no corner option, so a build-time
transform rewrites its point shader (`website/scripts/cosmos-rounded-marks.mjs`,
which fails the build if the pinned cosmos.gl shader changes) and also turns its
triangle point-up. The view's levels step by φ² of zoom (about 2.6×, `LEVEL_STEP`, `zoomLevel`;
φ = 1.618, `PHI`), the same golden ratio as the layout's spiral: a dot is 3 px
with the whole store in view and grows φ times a level, to 12 px by about 18×
(`dotPxAt`). The deepest zoom is 16 px a layout unit (`MAX_K`), where
neighbours sit about 70 px apart and a phone's view still holds dozens of
memories; a pan keeps the view's centre over the layout's bounds (`panBy`), so
neither ever leaves the canvas showing empty space, which read as a blank canvas
on a phone. Its opacity follows the screen-saturation rule (`inkAlpha`): a
cluster's dots ink about 60% of its disc on screen, never below 18% opacity,
so a crowded topic reads light at the overview and turns solid as it spreads.
Labels are plain text with a halo, always horizontal. A topic's name sits over
its cluster in a deeper (light theme) or paler (dark theme) shade of its colour,
semibold, one size for every topic (13 px on a canvas under 600 px, 15 wider),
with no count. The build names each topic from the terms its rows share
(`memory_graph_names`): their tags and key namespaces, and two-word phrases that
at least 15% of its rows' text repeats, scored by class-based TF-IDF (how many
of the cluster's rows carry a term, against how many across all clusters), tags
weighted 3 times a phrase. A term with a digit (an id, a hash, a PR number) is
never a name; one that looks like a handle (no vowel, a short all-caps code) or
names a person (a bot that keeps a store beside this one, an `@handle`, a
capitalised word before a reporting verb such as "Ray decided") is pushed down
to a tenth. When even the best term scores under 0.04, the topic takes the
first three meaningful words of the nearest-to-centre row that gives a title.
A term never starts or ends with a function word, an adverb or a verb fragment
(`clean_term`: "Check Runs Per" reads "Check Runs"). The best term names the
topic; the next one that shares no word joins it after an "&" only when at least
half of the rows that carry the rarer of the two carry both (`name_terms`), so
two subjects of different memories never pair up. Names are given biggest topic
first and never twice: a taken name falls to the next term alone, then to the
title of a row near the centre. A name is one to three title-case words
(`topic_name`), a phrase alone ("PR Review"), within 30 characters with an "&",
acronyms in capitals and small words lower case inside it ("Drive to Green").
A name comes from the rows' own text, so forgetting a memory clears the name of
the topic it was in (`LayoutSidecar.remove`) and counts toward `REBUILD_DRIFT`,
and a row that moves to another topic clears the name of the one it left
(`LayoutSidecar.place`);
the topic draws no name until the next build names it from the rows left, and
its hover text is its count. A file built before this (no `forget_clears_names`
in its meta) is rebuilt once, in the background, while it keeps serving with
its topics unnamed (`LayoutSidecar.clusters`).
The build applies the shared credential and unsafe-URL redactor (`security.redact`)
to each full source text, tag and dot-separated fact-key namespace before
extracting terms or changing case. Fallback titles use that same scrubbed text,
and responses retain their memory-field redaction. The text is read for naming
only and never written to the layout file. The
canvas wraps a name over at most 2 lines of 150 px (96 px on a canvas under
600 px, so two or three names fit side by side) and never cuts it or adds "…";
a name that still does not fit drops its last word (`topicLines`). Each name is
centred on its own disc, sliding in just far enough to show whole when the disc
is near an edge. Names are placed in spiral order (`topicOrder`): with the whole
store in view, by distance from the layout's middle; zoomed in, by distance
from the topic nearest the middle of the screen, so the place being looked at
is named first. A name is skipped when its grid cell already has one (cells
about 2 names wide by 3 tall, at least 3 columns, `labelGrid`, so names cover
the left and right of the view, not a column down the middle), when it would
come closer than 8 px to one already placed (`LABEL_GAP`) or cover the zoom
controls' corner, up to 12, and the same text is never shown twice. A disc whose
size on screen holds its name, the whole width and 0.8 of the height
(`holdsName`), is named first and always, outside the grid and the count of 12,
so zoomed in far enough every topic on screen is named; such a name may come
within 2 px of another held one (`ROOMY_GAP`), since the discs keep them apart.
A name wider than its disc wraps narrower to fit it when that keeps every word
on 2 lines (`topicLinesFor`). Memory names
on screen follow the overview's budget of 6 plus one per φ× zoom (half a level),
up to 12 (`labelBudget`). Memory names replace topic
names once few memories are on screen: a fact by its key's last part with `_`
and `-` read as spaces, a lesson or an experience by its first clause (to the
first sentence end, colon, semicolon, dash or comma, skipping a leading date or
time) (`canvasLabel`), wrapped over at most 2 lines of 160 px between words, or
between characters in text with no spaces (`memoryLines`). A title is never cut
and never contains "…": one that does not fit, or whose source already carries
an ellipsis, leaves that memory unnamed. Hover names use the same measured
placement and two-line rule, up to 320 px wide, and stay inside all four canvas
edges and outside the zoom-control and pan-hint corners. They have no CSS
truncation; text that cannot fit is available in the detail view opened by a tap.
A memory's name sits beside its mark, vertically centred, 6 px from its
edge: on the right, or on the left when that side covers fewer other marks; a
name that would still cover more than 2 other marks is not drawn
(`placeLabels`). The marks of the three kinds cover about the same area
(`KIND_SIZE`: a square 1.14 and a triangle 1.55 times a circle's point size),
so kind never reads as size. Related memories are joined by thin links: the
build gives each vector row its 3 nearest rows by embedding cosine (`LINK_K`),
searched in its own cluster and the 2 whose centres sit nearest, kept at or
above recall's admission floor of 0.55 (`LINK_FLOOR`), as undirected pairs
stored in the layout's `links` table (`memory_graph_layout.memory_links`); a row
with no vector gets none, a row placed after the build gets none until the next
build, and forgetting a memory drops its links. Each node reply names its links
(`[other id, cosine]`, both ways). The canvas draws a link only between two
memories it shows, 1 CSS px wide in the colour of the first one's cluster, with a
slight bow (`curvedLinks`, control point at 0.15 of its length), its opacity
rising from 0.05 with the whole store in view to 0.35 by 16× zoom and higher for
a closer pair (`linkAlpha`); a link longer than 60 px on screen fades by
220 px to 0.6 of its opacity (`LINK_TRACE`), never to nothing. What links join changes at the same φ² levels (`linkLevel`): below the
first level no memory's own link is drawn, only one link between each two topics
whose discs sit side by side (a gap under the larger radius) and share links,
each topic keeping its 2 busiest, drawn between the memories nearest the two
centres with opacity 0.12 to 0.4 by how many links they share (`topicLinks`,
`topicLinkAlpha`); to the second level, links inside a topic only; past it, also
links to another topic shorter than 220 px on screen. The links between topics
stay drawn at both memory levels, 1 px wide like every link, at 0.6 of the
faintest memory link's opacity so they sit under the memories' own
(`withTopicLinks`, `hubLinkAlpha`): a link seen at the overview does not vanish
on the way in. At either memory level a
memory keeps at most its 2 closest links (`LINKS_PER_NODE`, `linkRule`). Hovering or focusing a memory lights its own links and
dims the rest. Once the view settles it draws at most 6,000 links, the closest
pairs with both ends in view (`linksInView`, `LINK_BUDGET`): drawing all 54k of
the 23k-memory store stalled frames for 0.5 to 1 s in software WebGL. Links of
one chat are not drawn. The + and − buttons and keys and Fit to view move the
camera over 250 ms, easing out (instant under reduced motion); a pan or zoom by
hand stops a move where it is, and a second press during a move zooms on from
where the first was going. The overlay and the gestures measure the canvas's
content box, inside its 1 px border, which is the box cosmos.gl draws in. A topic is named by its two most
distinctive tags or key namespaces, skipping ids (an `issue-`, `pr` or `#`
reference, any run of 4+ digits, a bare number) and spellings that differ only
by `-`, `_` or `.`. On a phone the kind pills keep one row that scrolls
sideways, its clipped edges faded, so the canvas stays on screen. Up to 50,000
memories of the selected kinds (`NODE_BUDGET`) are drawn as memories at every
zoom: the tab sums those kinds' overview totals (all kinds when none is selected)
and reads them whole, in parallel, on one fixed grid of tiles per layout (`gridStep`, 4 × 4;
a selection of one page is one read), following the cursor over pages of at most
2,000 (`PAGE_CAP`), and shows the clusters with their topic labels only until
the tiles in view are in. Tiles are read nearest the middle of the view first, and
once the view is zoomed in past the whole store, the first tile in view is enough
to draw memories; the rest join as they come, so a slow read never leaves the view
holding one growing, empty cluster disc. A larger selection draws clusters zoomed out and reads
the grid tiles around the view as it opens into nodes. Overview clusters still
include all kinds until cluster replies carry per-kind counts. A tile is read in
the background and joins the drawing when it arrives; cached tiles are not read
again. Above 60,000 cached nodes (`CACHE_CAP`), off-screen tiles are evicted oldest
first. Each arriving tile protects the current view's tile keys and selected kinds,
so a pan during a read changes which tiles are kept. Tiles in view stay even if
they alone exceed the cap; a single oversized tile is also kept whole. Evicted
tiles are read again when needed. When the overview is read again (a write, a
rebuilt layout), the drawn memories stay as they are until every tile in view is
back (at most 15 s, `HOLD_MAX_MS`), so the graph never shows a few tiles of the
whole; then each mark moves from where it was drawn to its new place over 900 ms
(`MORPH_MS`, `morphStart`; at once under reduced motion). Tiles that arrive within 250 ms join
in one redraw, and not while the view moves: each redraw uploads every drawn
mark. A zoom resizes and re-inks the marks together at most every 100 ms, so
their look never jumps when the zoom stops, and repaints once more when it
settles. A settle keeps every name already shown first, a topic's while its
disc stays on screen at least 24 px wide (`KEEP_TOPIC_PX`) even when another
name now shares its grid cell, and adds others only where there is room. Placed names stay visible during
the move until their replacements are ready, and each one rides the live camera
every frame (`followOffset`, the offset from the camera it was placed under,
taken at the name's own point, so a title keeps its screen gap from its mark), so
it stays on its marks while a finger pans or pinches. A name the move carries
past the canvas edge, or one the last placement dropped while its fade-out
runs, is hidden (`filter: opacity(0)`), so no name shows cut. Each name binds
its element after every render, so a kept name rides from its own placement.
During a pan or zoom by
hand nothing is picked again under the finger and the level of detail holds in
both directions: clusters stay clusters and only scale, memories stay memories
(picked again from the cache when the view leaves them), and names are picked
again and the level is decided once, after the view settles. A finger never shows a hover name. New names fade in and departing
names fade out over the camera's same 250 ms cubic ease-out, instantly under
reduced motion. If no memory title fits a sparse view, topic names remain its
fallback. In the memories view, the fallback's and a dense view's topic names
each stand on a memory of their topic drawn on screen, not on the topic's centre:
zoomed in, or for a small topic, its memories lie spread around that centre, and a
name there stood in the space between them (`scanOnScreen`). The name takes the
memory nearest the centre and stays on it while that memory is drawn on screen, is
eligible (while a search is lit, only its hits are) and the name stays placed (a
collision can drop it), so a small pan never moves a name being read. A topic with no memory on screen is not
named. A name that moves to another memory (its memory left the screen, or the
clusters view opened into memories) fades in on the new memory and, when its old
place is still on screen, out there (one already past the edge is hidden there),
instantly under reduced motion. One pass over the drawn memories counts
those on screen, keeps the first 301 for titles and picks each topic's memory. When no
name has an anchor on screen, a camera settle keeps the
previous names until a nonempty replacement fits; a data or filter refresh may
still clear obsolete names. The settle runs as separate small tasks (recolour, labels, links);
labels are cut only for memories on screen,
`drawnLinks` sorts the links once so a view's pick is one pass, and a settle keeps
the drawn links while the view stays inside the box they were picked for. The tab
is memoized and its names live in their own layer, so the page's polls and a new
set of labels re-render neither the canvas host nor the page. Measured on a pod
with a 23,000-memory store at a phone viewport and 4× CPU throttle in software
WebGL: p95 16.8 ms for a 5 s zoom and a 5 s pan, no frame without points. A tile is cached only after its
last cursor is exhausted, even when it holds more rows than the drawing budget.
A cursor names the recall weights it was paged under (a counter `set_weights` bumps
in the sidecar's meta); a cursor from older weights, after a decay-rate change or
the daily refresh, reads the box again from its first page instead of skipping rows.
A graph request never waits on a layout build: the build runs in its own child,
one per store, and a request during it answers `building` at once. The gateway's
paced memory loop also builds layouts before the tab is opened, except on Windows
(below; `memory_graph_service.start_due_build`, from `_repair_member_memory` once the boot's
migration and re-embedding are over). Each pass takes the open stores, the Global
one first, then the bot stores by name: the Global store is open from boot, a bot's
store only once something has opened it since boot, such as that bot's first turn,
and the loop never opens one itself, so a bot store not yet opened is built on its
first graph open, as before. A store must pass the startup gate a cached handle
passes (`require_memory_ready`, so a store whose recovery failed is refused) and the
same `require_memory_store` check the repair pass makes, asked only when the pass is about to act on it (adopt
a finished build, or probe a store not yet asked), or the pass skips it. The pass first finishes every
build of those stores whose child has exited, under the store's lock as a graph read
does: adopts and reconciles it with the open store, logs it, or logs the failure and
leaves the retry to the next graph read (`BUILD_RETRY_SECS`). Then, unless any build
child runs, it starts the build of the first store that has memories and no usable
layout (a missing file, another `LAYOUT_VERSION`, anything `needs_rebuild` reports),
never for a store whose upkeep a memory provider turned off or whose build failed
(that retry stays on the graph read's clock), and at most once per store per process. A build that exits after the last pass and before a stop is
not adopted, and the next start builds that store again. A store with no memories gets no build and no file. A graph read
during such a build waits for it and starts no second child. The one-at-a-time limit
covers only these background builds: a graph read of a store with no usable layout
starts its build at once, even beside a background build of another store, because
a person is waiting for it. A build child's stdin is a pipe only the gateway
writes, as for the embedding child, and a watcher exits it with `OWNER_GONE_EXIT`
once the last holder of the pipe's write end closes it, which the kernel does when
the gateway stops, crashes or is killed, and on an in-place restart, whose exec
closes the gateway's close-on-exec end (`memory_graph_build_child`). A second
watcher, the embedding child's parent test, compares against the gateway pid the
child is given on its command line, so a gateway that died before the child's
first look is seen at the first check. The end-of-file watcher starts before any
import, the parent watcher before numpy is imported and before the store is
opened. The child ends within moments of the gateway going away (a child the OS
has suspended, when it runs again). The worst case: one build child is left behind, finishing the one build it was started for: 10.9 s for 23,015 memories of short text, 19.1 s at 600 characters a memory and 47.7 s at 2,500 (three runs each on one core, synthetic stores; longer for a larger store), with a peak resident size of 287 MB to 394 MB on those stores. Nobody adopts its result, and the next build's start tries to remove its work file. It can happen only while a forked copy of the gateway that has not yet closed its descriptors holds the pipe's write end across an in-place restart, which keeps the pid the child was given, so neither watcher fires. Each build attempt
writes its own work file, `.graph_layout.sqlite.<pid>.<random>.building` (64 random
bits), and only a
live gateway renames its own attempt's file over the served one, after exit 0
(`_finish_build`, `LayoutSidecar.adopt`): its `version` row is committed before its
labels, so the file alone never proves it is complete, and a work file another
attempt left, even one of the same pid before an in-place restart, is never
adopted; the next build's start tries to remove every such file, whatever its
name (Windows can refuse while a handle is open). Every
build child is spawned in one place, `StoreGraph._start_build`, under the store's
lock, and no new child is admitted there after the process-wide stop signal
(`shutdown_event`) is set, whether the background pass or a first graph open asks.
Not every stop sets that signal (the `finally` of `run_gateway` stops memory
without it), and a committed in-place restart does not set it; a child admitted
then ends when the gateway exits or execs, or in the worst case above. On the normal stop, `_stop_memory_startup` also ends each
child at once (`stop_builds`) and removes its output with the output's `-journal`
file (the child's connections use SQLite's default `delete` journal); nothing
depends on that stop. The
child writes its own time into the built file's meta (`build_seconds`) and its output
goes to `DEVNULL`; the gateway logs one INFO line when it adopts the file (`memory
graph layout of store <name> built: <rows> rows in <seconds> s, <bytes> bytes`),
written at the default `agent.log_level` too (`log_gate.info_past_default_gate`), and
one WARNING when the child fails, both naming the
store, never its path.

On Windows the gateway keeps the plain build child and builds no layout before its
first open (#46207); `memory_graph_files.child_tied_to_gateway` is the one place
that decides, and the spawn, the memory loop and the stop ask it. The child there
is the plain one, `python -m kiro_crew.memory_graph_layout build <db> <out>` with
stdin, stdout and stderr `DEVNULL`, with no tie to the gateway. The memory loop
starts no build, so a store's layout is built at its first graph open. If the
gateway stops or dies during a build, the child finishes that one build and exits,
nobody adopts its output, and the next build's start removes its work file. Its
work file is named by the gateway's pid alone, a first graph open spawns it whatever
the stop signal says, `_stop_memory_startup` leaves it running, and the plain child
files no `build_seconds`, so the gateway adopts its file unopened and logs no INFO
line. A failed build and
`StoreGraph.stop` remove only the work file: its `-journal` is left
for the next build's start, and a stop whose wait times out raises before the
removal. The failure warning names the store, never its path, on every platform.

The node
route redacts each id and label on its own, a page at a time
(`memory_graph_redact.redact_many`, keyed on a digest of the text, the cut, the
chain's own source (`chain_identity`, so an upgraded redactor never reads an
older one's answers) and the installed context's two redaction exemption sets),
and the label is redacted whole
before the cut. Each answer is kept in the process and in the layout file's
`redacted` table, filed under its node (`node`, `part`), which the build fills
for every node in its own child (`prefill_redactions`) and `remove` empties for a
forgotten row; a read files an answer only for a node the file still holds. A context whose exemptions differ from the build child's files
under other keys, and the route redacts those once and files them itself.
Measured on a copy of a 23,015-memory store: the first read after a gateway start
ran the chain about 70,000 times, 2.3 s of CPU for one 2,000-node page and about
6 s for the whole store, which held the first full frame back to 8.8 s; reading
the page's answers from the file takes 46 ms. A node page is sent compressed (`enable_compression`): a 2,000-node page
is about 1.3 MB of JSON and 0.3 MB gzipped, so a whole 23,015-memory store is
15 MB uncompressed and about 3.6 MB to a browser that accepts gzip. The store's vector
width is read again only when its files change.
The + and − buttons (and keys) zoom about the centre, and Fit to view
(key `0`) shows the whole store. At the bottom right, Fit to view has its own
group above a vertical +/− group, with a gap between them. A failed node, search or box read shows an error with Retry, never
an empty result, and Refresh reads the overview, the nodes in view and the search
again. The detail panel's shared refresh after an edit, forget, restore or proposal
resolution uses that same reload: it clears cached nodes and pending selections,
drops old replies and refetches the visible tiles even when the layout revision
has not changed. A successful overview refetch after a Memories-tab write also
clears cached nodes and reads the visible tiles again, including when React Query
reuses an identical overview. It keeps the camera; layout changes still invalidate
box selections. Search runs on the server (up to 50,000 matches): it uses the
Memories list's default word search (`memory_edit.matching_scores`), with every
match scored 1. It reads the list's cached light summaries and applies the list's
kind and filters (box included) to them, so no full record is built per match
under the store lock. The graph does not add matches from the list's separate meaning
mode or apply a recall cutoff. The reply says `meaning: false`; an embedding
model is not needed. The canvas lights the
set (`memoryGraph/graphLight.ts`): each hit glows by its score relative to the
set's own range (opacity 0.7 to 1, drawn 1.5 to 2.2 times its size), every other mark dims to
0.1 opacity and turns 80% grey, links between two hits grow 3× stronger and the
rest dim, only the topics holding hits keep their names, each with its hit count
(`topic · 12`), a chip says how many are lit (`12 found`), and the
camera fits the lit set. Lighting, changing and clearing (the search box is a
search field: its clear button and Escape empty it) fade over the same 250 ms
ease-out as a camera move, and jump straight to the end under reduced motion.
The graph also shows memory reads as they happen. `GET /api/memory/recall` (the
agent's `memory_recall`, the page's Test recall) and a session's first prompt send
a `memory_activity` frame (`memory_graph_activity.announce`) to owner sockets only
(`broadcast_ws_owners`, and only while one is open): the store, the kind
(`recall` or `session_start`), at most 64 memory ids through the graph's own id
redaction, and the time, never memory text. A recall names the stored ids of
exactly the rows its bounded reply carries, by the positions
`bound_recall_payload` reports in `kept`, never by matching redacted text, which
two ids can share. A bounded lookup of those ids in the
existing layout runs off the event loop and adds their cluster ids and the layout
revision. It never builds a layout. The tab uses cluster identities only for its
current revision, so reads light the cluster overview even before any node tiles
are cached. If the lookup fails, node-level activity still works. The tab of that store
(`memoryGraph/graphActivityRunner.ts`) lights at most 20 hits a second, coalesced.
A session start lights its own marks without spreading. A recall lights its origin
and up to four nearest marks within 14% of the cluster's radius immediately,
then spreads radially through that cluster in 200 ms. Arrival is linear with
distance; each arriving mark rises with an 80 ms smoothstep. Neighbouring clusters
stay unchanged. Full coverage triggers a 60 ms ease-out-back strike
(`1 + 2.70158*(t-1)^3 + 1.70158*(t-1)^2`), with a roughly 10% overshoot of strike
strength. Point size reaches about 151.6% of its original size, then settles to
148%. Brightness dips and re-strikes at 340 and 440 ms from recall, at 72% and
50% strength; those piecewise-linear brightness flickers never start another
spread or size pulse. At 520 ms the shared 3,000 ms afterglow begins:
`(exp(-2.5*t)-exp(-2.5))/(1-exp(-2.5))`, clamped to the fade interval, a 1,200 ms
time constant. Every mark shrinks and fades together, ending at 3,520 ms.
Light themes preserve HSL hue and lightness while raising saturation to 98%; the
strike boosts opacity toward 1 by at most `0.45*flash`. Dark themes retain hue
with strike lightness 0.73. There are no rings, edge glows, link pulses, fills or
activation overlay canvas. A repeated hit restarts its cluster's animation.
The point shader (`scripts/cosmos-graph-activity.mjs`) receives arrival and packed
hold/strength once per batch; a negative packed hold identifies the instant seed.
Per-frame JavaScript changes only uniforms and requests one draw, never iterates
points. An idle graph has no motion of its own and asks for no animation frame;
activation requests every animation frame until its last light has faded. After
each frame cosmos.gl draws, and after an empty graph clears its canvas, the
`kcAfterDraw` hook moves the names with the marks in that same frame. The same
script adds `setLinkColorsNow(rgba)` to cosmos.gl's Graph: it uploads colours for
the links already drawn and asks for one draw, with no `render()`, so a motion
that is running keeps running. The next draw uses exactly those as the links'
own colours (hover, focus and greying still apply on top): a tween of link
colours in flight uses them from then on, and colours a
`setLinkColors` staged for a later `render()` are replaced. When it cannot
upload (no device yet, links waiting for a `render()`, another link count) it
keeps nothing and returns false. The tab does not call it yet. Lights stop under
reduced motion, while the browser tab is hidden and while the canvas is off
screen (scrolled away, or its tab hidden), and reads received while stopped are
dropped. The canvas holds memories whose own position or whose cluster disc
falls inside the view grown by its own size on each side (`drawnInBox`,
`DRAW_MARGIN`): a view that leaves that box picks them again at once, and a
settle after zooming in by more than 2x picks again. Every pick records its
box and zoom, even when it keeps every memory. Camera picks with unchanged
ordered ids keep the same array and GPU positions. Camera picks and later tile
arrivals within the same layout and kind filter, the one that releases a held
picture and moves the marks included, remap retained lights by memory id
without restarting their clocks and keep queued hits. Layout replacements,
kind-filter changes and switches between clusters and nodes reset activity.
Links and lights index the drawn memories. cosmos.gl's
point occlusion culling is off: it drew every mark twice and changed no pixel
by more than 2 levels on the 23k store. The canvas is
cosmos.gl (WebGL, loaded on first visit in its own bundle chunk); when the chunk
fails to load or WebGL cannot start, an error inside the canvas says so and search
and filters stay usable. Each kind pill carries a dot in the colour its nodes are
drawn in, the graph's colour key. Every string in a node or search reply passes
through the same memory redaction as the Memories list, including node ids,
record ids, link ids and search match ids, so search still highlights the
redacted nodes. A node, link or match id that redaction changed also carries `#`
and a short digest of the stored id keyed with the layout file's own random
salt (`_graph_id`, `id_salt` in the sidecar's meta, never sent), so two keys that redact alike
stay two nodes, each opening its own memory; `record.id` stays the plain redacted id the
Memories list shows. The record
ref stays opaque. A node's label is redacted whole, then cut to
80 characters (`LABEL_CHARS`). A box count and its Retry stay bound to the layout
on which the box was drawn: after that layout changes, Retry clears the selection
without a request, and a count is accepted only for the drawn layout. The hand-off
carries that layout as `box_layout`. With an active word search, the box count
intersects the box and kind filter with the graph search's word matcher. The
hand-off carries those words as `q`, so the Memories list and its bulk selection
keep the same restriction. Changing search words clears a picked or pending box;
a retry for the previous selection cannot restore it. A node, search or box reply that comes back after
the filter changed, or after Refresh, is dropped. Every graph reply names the layout revision it
was read from (`layout`, always `built_at.positions`): the build time plus a
placement counter in the sidecar's meta table. Each nonempty `place()` increments
that counter in the same transaction as its new or moved rows; removals do not
increment it. An adopted full build starts at zero with its new build time.
A reply from another revision makes the tab drop its cached nodes and box count
and read the overview again. The build
child reads both of its passes in one SQLite read transaction, starts with `-P`
and `embeddings_child._child_creationflags()`, and files the vector fingerprint
of every row that has one, whatever its width, so a mixed-width store is not
placed again on every read. Reduced motion
turns off the cluster-to-node transition. It mounts on first visit only.
Settings > Developer has no memory
page any more; `/settings/developer/memory` opens `/settings/memory?focus=graph`.

The embedded line under the header reads "X of Y embedded": X is every fact,
lesson and experience with a stored vector (`memory_stats`'s `embedded_count`,
experiences only, plus `semantic_embedded`), Y every live one. Its info tip says
that the X rows can be found by meaning and the rest by words only until the
gateway's repair pass fills their vectors in (`_repair_member_memory`, in the
background). A gateway without `semantic_embedded` counts experiences only. It uses the app's
theme colors, the owning member's avatar, category
icons, three-line card previews and
reduced-motion-aware transitions. Full content and readable source/copy
provenance open in a detail dialog rather than filling the browsing surface.
The store list returns `owner_member`, `owner_avatar` and `owner_display_name`
from the same config snapshot; `owner_display_name` is the owning bot's
`display_name` (empty when there is no such agent), read on every request and
never stored with the store, so a rename shows on the next read. The UI names a
store only two ways: the shared store is "Global memory", and a bot's store is
the name the product shows for that bot everywhere (`crewDisplayName`: its
display name, else "Bot" for the first bot, else its config key), with the key
after the name in muted text only when another listed store shows the same name.
A store with no owner keeps its declared name. The store picker, closed and
open, shows the store's name only: the closed switcher, every row of the
pointer list and of a touch device's native list alike. A bot's store keeps a
second line saying who uses it ("Used only by <bot>", or "Used only by this
bot" for the first bot with no name of its own) only when its row reads the
same as another row, name and muted key together, with runs of spaces read as
one: a bot whose name is its config key beside a store with no owner declared
under that same name, or a bot named like another bot's name and key. That
line shows on the row in the open list and, when that store is the selected
one, in the switcher. Global memory and a store with no owner never carry one:
a bot named "Global memory" gets its key, and a store with no owner has no
users the listing can count. The switcher names the line as its description
wherever the line is drawn, on touch and pointer alike, and names none when
there is no line. On a phone the line leaves the switcher for its own row
under the header, where it wraps. There the store name wraps instead of being
cut, the muted key is left out of the pill, and New memory shows its icon only.
Header, store picker, copy source and provenance reuse `CrewAvatar`
with the exact member name and validated override used by the roster. Uploaded
pictures keep their versioned member URL; generated avatars use the member name,
never the store UUID. Global V1 retains a separate database icon.

Memories, Profile and Recovery are separate tabs. Users can search and page
through facts, rules and episodes, inspect recall evidence, correct semantic
values, forget individual items, and edit that member's preference and project
documents. Search filters the entire selected store before pagination; the
browser retains the server's Unicode matching results. Rule correction preserves
structured rule metadata; structured facts require valid JSON. Unreadable
content is an error, not an empty editable document. Visited tabs stay mounted
to preserve drafts. Store switching, app navigation and browser unload guard
unsaved member work; a successful save removes that guard. Recovery keeps the
backup browser available even when the active member directory is missing.

Bulk editing pages every changed record in 25-row slices from the same signed
preview. Each page re-collects the signed selection and operation and must match
the original digest and expiry; it creates no server-side cursor or renewed
approval window. Paging failures keep the reviewed page and selection visible
but disable apply until the page succeeds or the selection is refreshed. Apply
always submits the original preview token. Forget actions name the operation and
selected count before the destructive request.
Forget includes Cancel before and after preview. It closes the operation without
applying it or clearing the current selection, and is disabled during a request.

Copy memories explains source preservation inside the dialog before selection,
keeps a visible Search label after the user types in its source filter, and
confirms the result after completion. Forget keeps its recovery explanation
visible before and after preview: there is no direct Undo in the editor, and a
backup containing the records restores the whole store after a gateway restart.
Provenance translates known bare source tags while preserving exact copied-item
keys and concrete conversation references. A bot on a store that no bot owns
names that store, with no word about its kind: the profile tile and the bot
editor show "Global memory" (the editor: "Uses Global memory") for the default
store and the declared name for a hand-declared one. A bot bound to a store
another bot owns shows the ownership diagnostic and names no store.
Explicit new member creation provisions an empty SQLite database and preserves
all existing member and Global V1 bytes. Existing native context does not switch
member identity in place; a new selection requires a new session. Existing
members cannot opt into a replacement store through an update. No old V2
compatibility, migration or downgrade mechanism is provided.

Global and named V1 summary counts retain Semantic and Episodic labels. Member
V2 summaries show Facts and lessons and Experiences. Manage memory gives a
visible reason while unsaved edits disable navigation. The shared record editor
labels directives Lessons; the stored kind and API value remain `directive`.

Missing or mismatched database identity makes learned memory unavailable.
The canonical member still supplies manual persona, rules and project context;
it never selects Global or another member's learned memory as a fallback.

Run `kirocrew doctor` on the gateway host to diagnose an unavailable member
binding. Its Member Memory Bindings section checks every configured member
with the existing runtime binding validator, prints the member, store and
concrete refusal reason, and continues checking other members. Failed bindings
contribute to the command's issue summary and unsuccessful exit. This section
does not initialize, provision or repair memory; valid binding means the binding
checks passed, not a full database health or backend-capability assessment.
The command's existing configuration-loading behavior is unchanged.
SQLite identity reads can create transient WAL coordination files while
preserving the database and any committed WAL content.
The same section covers every V2 store still lacking `owner_member_id` (see
the upgrade below). One that the upgrade will repair is reported as pending
through its one bound member — the binding line reads "no member identity yet;
the next gateway start or CLI command upgrades it automatically" and the runtime
validator, which would refuse it today, is not run on it — so it contributes no
issue and a repairable store alone leaves doctor's exit clean. One the upgrade
refuses is listed as an issue and carries the upgrade's own reason and
`LEGACY_MEMBER_STORE_REMEDY`. Doctor never runs the upgrade itself.

#### Pre-identity member stores are upgraded at start

An earlier member-store layout recorded ownership as the `owner_member` label,
a `member-memory.json` manifest beside `memory.db`, and `owner_member`,
`private_memory_version` and `store_name` rows in `memory_meta`; the database
held the crew tables (`memory_items`, `memory_events`, `memory_meta`, the
revision tables and `schema_version`) but no `member_database` row, no
`memory_history`, `memory_consolidations` or `memory_fts`, and the store had no
`memory/` documents. Today's resolvers require `owner_member_id`, `member_id`
and the `member_database` row, so that shape is refused everywhere and no
runtime action can repair it.

`memory_stores.migrate_legacy_member_stores(config)` is the one repair. It runs
from `repair_legacy_member_stores()` at process start on both surfaces — the CLI
prologue in `cli.main` for every CLI subcommand (except `doctor`, which only
reports, and the `mcp-*` stdio servers, which are children of a gateway that
already ran it) and, for the gateway, its memory preparation worker after the
dashboard socket is accepting requests, before pending restores are activated
and before any consumer resolves a member. The `gateway` subcommand is exempt
from the prologue on purpose: the gateway boot path admits no new work before
readiness (see `AUTOSDE.yaml`, `no-new-work-on-gateway-boot-path`), and a
legacy store's lock and SQLite work would otherwise delay the moment the
dashboard is usable. Both calls are idempotent:
an install with no `memory_version: 2` record lacking `owner_member_id` and no
stripped member declaration (below) takes no lock, and opens a file only to read,
read-only, the `memory.db` of a V1 named store bound to exactly one member with no
`member_id`; a repaired install finds nothing on the next start.
A config whose memory section degraded is left alone.

A stripped member declaration is the shape an older CLI still on `PATH`
leaves when its save rebuilds `config.json` from a schema that predates member
fields: the store's record is back to V1 with no `owner_member_id`, and its
bound member has no `member_id`, while `memory.db` still carries a
`member_database` row naming this store. Every resolver refuses that store (V1
cannot open a member database; the record does not declare V2). It is a candidate
only when the record is a non-default V1 declaration, exactly one member with an
empty `member_id` is bound to it, and the database is a regular single-name file
whose `member_database` row names this store; an ordinary V1 named store has no
such row and is never a candidate. It passes the same checks as below, resumes
with the identity its database records, leaves the database untouched, and
publishes `memory_version: 2` with the identity pair under the config lock.

Under the store namespace lock, for each V2 record with an empty
`owner_member_id`, the upgrade proceeds only when every one of these holds, and
otherwise logs one warning naming the store, the reason and the remedy, and
skips it without guessing:

- exactly one Crew Member has `memory_store` set to the store, and that
  member's `member_id` is empty;
- the record's `owner_member`, when set, equals that member's alias, and
  `member-memory.json` is absent or its `owner_member` equals that alias; a
  malformed manifest (unreadable, not UTF-8, not JSON, nested past the
  recursion limit, or naming no `owner_member`) refuses that store alone, and
  the scan goes on to the next store. Both labels are writer-populated and a rebinding
  can leave them naming another member, so two labels that agree with each
  other but not with the bound member are refused rather than adopted;
- `memory.db` exists, is a regular file with exactly one name (`st_nlink == 1`:
  a hard link would make the same inode another store's database too, and
  writing identity through this name would relabel that one) and holds
  `memory_items`; its own `memory_meta` stamps, when present, name this store
  (`store_name`) and the bound member (the old layout's `owner_member`), so a
  database copied or restored into another store's directory is refused by the
  labels it carried in; it either has
  no `member_database` row or has one whose `store_id` is this store and whose
  `member_id` is held by no other member or store (an interrupted earlier run
  resumes with that id); a row naming another store refuses. The file check is
  repeated immediately before the write, since the read and the write are not
  one open.

For an admitted store it allocates the `member_id` exactly as member creation
does (`_allocate_member_id`: the alias slug, uuid-suffixed on collision with
any `member_id` or `owner_member_id`; for a create, a live legacy agent's name slug,
a retained DM binding's slug and every `constants.WINDOWS_DEVICE_STEMS` stem (a
`members/<id>` directory cannot carry a Windows device name) are reserved too, while
the upgrade may claim a binding that names the migrating member or one it cannot
read, since that binding is the member's own, and keeps a device-stem slug, since
the live member's records are already keyed by it), then in one SQLite transaction creates
each missing `MEMBER_SCHEMA_SQL` table, runs `record_meta.ensure_schema`,
ensures `schema_version` carries the crew version, inserts the
`member_database` row and makes the `schema_lineage` stamp `crew`; existing
`memory_items` rows are untouched, so lessons learned on the old build stay
readable through `open_member_database`. It then reads the identity back,
creates `memory/preferences.md` and `memory/projects.md` when missing, and
publishes `agents.<alias>.member_id` and
`memory_stores.<name>.owner_member_id` through `update_config_locked`,
re-checking the on-disk document (binding unchanged, no other identity
published, the id unclaimed) and keeping `owner_member`. The in-memory config
it was handed receives the same values. `member-memory.json` and the old
`memory_meta` rows are left in place. One store's failure is logged and never
blocks start or another store.

The store migration never touches session records. A member chat written on
0.7.0.5 carries `{agent, memory_store}` and no `execution_context`, and is
backfilled at first read instead: `execution_context.read_session_execution`
derives the carrier from the repaired store's `owner_member_id` when that owner
is unique and the record's `agent` names it, and persists it with a
compare-and-set (see [session](session.md), *Agent selection provenance*). A
record the store migration left unattributed stays refused, with the remedy in
the message. Member schedules of the same era are not backfilled at read: the
gateway's memory worker captures them once, right after this migration and before
the scheduler arms (see [learn-cron-dashboard](learn-cron-dashboard.md)).

V2 labels owner changes as Edit and retained older experiences as Replaced
experiences. Recall explains which context the member would receive; the record
list remains available for browsing and editing. Included rules have a summary
and a details disclosure rather than an empty badge. Recovery attributes removed
older backups to the configured backup limit. The member header shows its member
ownership without repeating the picker's version badge.

The list defines Facts as saved details, Rules as working guidance, and
Experiences as recallable events. Narrow Explore memory results use wrapping
cards that retain memory type, content, member and channel. Restore keeps its
original control visible while a separate warning, Confirm and Cancel appear.

Copy from another memory (a bot page's ⋯ menu on every width, and its empty
list) is an explicit owner operation. The owner picks a source, narrows it with
kind pills (Facts, Lessons, Experiences, all on by default, the last one cannot
be turned off) and a search, then picks individual fact, directive or episode
identities or ticks the one copy-everything box. That box reads Copy all with
no search and Select all matching with one, and copies every source row of the
picked kinds that the search matches, with no cap: the dialog reads the source
page by page while it copies (skipping experience pages when Experiences is
off), so nothing is loaded up front.
`POST /api/memory/seed` takes at most `MAX_SEED_ITEMS` (50) per request, a
request-body bound: each copy is one row write whose vector the backfill sweep
fills later. So the dialog (`pages/overview/memorySeedBatches.ts`) sends 50-item
batches in order, shows running counts (copied, already there, failed) and ends
on one result line. It stops at the first batch that is partial or refused, or a
source page that fails to read. Each batch commits before the next is sent, so a
stopped run keeps what it copied, and running it again skips those rows
(`seed_item_if_absent` reports them `existing`). Per batch the server validates
the complete selection before writing, copies without overwriting target
identities, and reports outcomes with reasons and provenance. No row is
selected automatically. This is selective copying, not V1 migration.

V1 fresh-session context keeps complete preferences and eligible project-scoped
lessons as protected context. With `memory.inject_activity` on (the default) the
first turn also carries project notebooks, daily history (the last 14 days in
full, days 15–60 as one-entry summaries, older days through 180 as counts — the
same decayed read `get_context` uses), task facts and past episodes in the
budgeted `[Memory activity]` block
(`get_activity_context`); the facts and episodes are ranked against the request,
and the lessons block reuses that vector, so a fresh first turn embeds the
request once — three embed calls on the same text through the shared embedder,
one inference. The request is the user's own span of the turn
(`context_assembly.turn.recall_query`, the `user_text_range` slice the
per-message and post-compaction lesson paths also read): a notice or context a
dispatcher put in front of it ranks nothing, and an `@prompt` turn's empty span
ranks the prompt body after the prefix. With the switch off, that material
is on demand through the store-bound `memory_recall` route and startup performs
no query embedding. Warm follow-ups do not repeat startup memory injection. The
prompt-build embedding deadline bounds that first-turn inference; past it the three
readers rank by keyword. A dashboard turn starts the inference early through
`embed_startup_query` on the `mc-recall` pool, beside `session/new` when the turn
starts the session itself. The build then reads the cached vector, or joins the
running inference and waits `memory.startup_recall_timeout_secs` for it; a build
that runs its own inference keeps the five-second deadline. Only the query's vector
is cached. When the turn starts the session itself, it also starts the build's V1
memory reads there (`prefetch_session_memory`, same pool): preferences, the
activity index and the `[Memory activity]` block. The build takes that result
only if every input still matches: the store and its vector store, the message,
the caps, the activity switch, today's date, the `lstat` of the preferences,
projects and history files (taken only behind the local file seam's own root and
leaf link checks; a refused root, a linked source or another file provider turns
the prefetch off), and the vector store's validity token (its scoring generations
and `PRAGMA data_version`). The prefetch keeps its result only if none of these
moved during the reads, and the build checks them again. A prefetch still running
started before the build could, so the build joins it rather than reading again.
It first cuts the prefetch's embedding deadline down to its own, so the prefetch
ranks by keyword exactly when the build's own read would. What the prefetch reads
past that deadline is the read the build would make, so the join waits for it, up
to `_PROMPT_BUILD_EMBED_TIMEOUT_SECS`. A prefetch with no deadline to cut is joined
only to the build's own deadline. A result over 512K characters is not held. The
table keys the default store under one name (the turn says `"default"`, the build
`""`), and keys and compares the message by its SHA-256, never the text. Anything
else (none, not started, failed, moved, too
large, past the bound, or older than 60 s) and the build reads for itself. A
failed session start drops its prefetch. The synchronous
`ContextBuilder.build_message` call remains off the event loop in the bounded
`mc-embed` pool.
V2 context includes essential preference/project anchors and query-free,
project-scoped lessons. V2 prompt construction performs no embedding search or
episodic/semantic retrieval. Its runtime tells the agent to call `memory_recall`
for a changed topic or prior decision and to
use `learn_add` for corrections. The agent prompt (`config/prompt.md`) gives both versions the same order for a question
about the past: the injected block and lessons, then `memory_recall`, then
`search_chat_history` for verbatim transcript text. Anything the V1 activity
block omits, and every V2 fact or episode, is retrieved explicitly rather than
inferred from the first message. Retrieval is reference material and does not
override the current user's instruction. Forgetting removes a row from future
long-term recall; it does not erase text already in an active conversation.
Backup and staged restoration cover the entire member memory bundle, as
specified under [Automatic backups](#automatic-backups-memory_backuppy).

**Member memory editor.** The shared V1/V2 `MemoryRecordsEditor` renders one server page of 50 records.
Text search and memory-type filters cover the entire store; individual selections retain
record revisions across pages, while an all-matching selection freezes its query
and records explicit exclusions. Search controls lock only for all-matching
selection, making the batch scope visible on mobile. The toolbar wraps, card
previews clamp to three lines, and details show full text and revision proposals.
Preview dialogs stack before/after columns on narrow screens and keep application
behind a separate explicit action. A stale preview preserves typed input and
refreshes selected identities; an uncertain apply retries the same signed token.
Selection and draft state participate in the store, shell and browser leave guard.
Refreshing all-matching selections asks the server to count the frozen query with
its exclusions again; removed or nonmatching exclusions never reduce the count
twice. An empty refreshed scope can still be cleared. A missing single record
keeps its correction draft and retry action until that identity becomes available
again, at which point preview uses its new revision.

Pending revision proposals offer both adoption and keeping the current value.
Keeping the current value prepares a versioned review preview directly; its
resolution notice explains why identical before/after content still requires an
explicit apply. Historical proposals whose base revision no longer matches the
server's current revision remain readable without pending-action buttons.
History loads in pages of 25 inside the same details view. A failed later page
keeps earlier revisions visible and retries that page; overlapping revision IDs
are displayed only once if the history changes during review.

### Member V2 essential context

`member_essential_context.py` separates essential material from on-demand
fragment recall. The frozen execution context supplies the canonical member ID
directly; `member_config_for_id()` finds its unique configuration record without
opening the database or deriving identity from a store, template or display name.
The selected member and execution template both contribute their manual context.
V1 and unowned legacy stores retain their existing context path.

The owner persona and execution prompt share one project-first template resolver.
A distinct execution template contributes its admitted prompt, resources and
context settings to the same complete snapshot and digest. Its changes or source
removals refresh that snapshot without changing the canonical member. Sources
shared by both templates occur once; a source changing between their reads refuses
preparation. Conditional guides on a framework without native selectors have
an explicit activation path: a user `#guide` reference or a matching file path
loads the guide's full current text into the snapshot. A supplied user-text span
excludes generated prefixes from selection; a modify hook's replacement is the
effective request. Other conditional guides remain guarded discovery pointers.
Auto relevance and file paths first discovered through tools remain agent-driven:
the pointer tells the agent to read the complete file when its condition holds,
not to apply every conditional body unconditionally.
A project override of a template takes precedence over its global copy. A
global template that no regular spec claims is looked up by declared name in the
global agents directory, following links the way kiro-cli does
(`member_essential_context.linked_global_template_spec`). Each entry is read once
through `agent_discovery._read_agent_spec`, and a target outside the agents
directory that sits inside managed memory or member private state is refused, as
is every such target when a managed root cannot be resolved. Entries with
differing content that declare the same name are ambiguous. The member persona,
the execution prompt, the session MCP spec and the side-turn read-only spec read
templates this way, and the read-only spec reaper counts such a base as present;
spec writers refuse links. On Windows `_read_agent_spec` screens every link on
the spec's path through `hooks._screen_windows_links` before it resolves
anything, so a link whose target names an untrusted UNC share is refused and
audited as `untrusted link target rejected` without the SMB probe. A
relative `file://` prompt uses the project root when its template comes from the
project's agents directory, and the user home when it comes from the global
agents directory, even with a project bound. Both readers share the same path
validator: resolve symlinks and require the result to remain inside that resolved
root. Relative execution prompts retain that root through the no-follow byte
reader, which checks the opened descriptor's path against it. An ancestor swap
between resolution and opening cannot redirect that read outside the root.
UTF-8 decoding normalizes CRLF and CR like the essential reader; unreadable or
over-50-MiB execution prompt files are skipped, never truncated.
A `..` segment that stays inside is valid; an escaping traversal or symlink
is skipped with a debug log (the execution prompt also names it in a WARNING). Sensitive-path checks remain in force, and the
essential reader also retains its managed-memory source refusal. Absolute
`file://` prompts retain each reader's existing rules. The execution prompt
(`context_assembly/agent_spec.py` `_load_agent_prompt`) reads a spec the way KAS
does: `systemPrompt` when `prompt` is absent (`acp/kas_prompt.py` `spec_prompt`),
`$VAR` and `~` expanded in a `file://` ref (`expand_prompt_ref`), and the
resolved path, relative or absolute, refused where KAS refuses it
(`acp/kas_prompt_paths.py` `is_unsafe_prompt_path`). For a project checkout's
spec an expanded or absolute path is held to the project root as a relative one
is: resolved (symlinks followed), read only when it stays inside that root, and
otherwise skipped. A user or global spec keeps the absolute-path rule above. A
file it cannot use
(missing, refused, unreadable or empty) leaves the block empty and is named in one
WARNING and, on a new dashboard chat that is not a resume, on a backend that gets
the prompt from this block alone (`agent_specs.prompt_only_in_context_block`), in
the session-start notice KAS shows (`dashboard/chat_turn/prompt_file_notice.py`). An absolute declared
resource is accepted in either spelling of its declared root: the root is
compared lexically first and then in the resolved spelling the reader already
walks and reads under, so a resource recorded in its real path
(`/local/home/<user>/...`) is admitted under a `$HOME` reached through a symlink
(`/home/<user>`). The declaration itself is never resolved, and containment is
still required against one root. On Windows the essential reader takes the
`file:///C:/...` drive form `Path.as_uri()` writes as the absolute `C:/...`, for
a prompt and a resource alike: only the `/` before the drive is dropped, nothing
is percent-decoded (an escape such as `%20` is read as written), and the
out-of-root refusal is unchanged. The Kiro CLI launch record
(`kiro_launch_documents`) does not count a resource declared in that drive
form: kiro-cli cuts only the scheme off, so on Windows it is left with the
drive-less `/C:/...` and loads nothing, and Crew sends the guide itself
(`file_uri.is_windows_drive_uri`). Neither relative reader depends on the
gateway process's working directory. When the
execution template is the owner's template, its custom persona appears only in
the per-turn essential envelope, not again in the session-start prompt. A
different execution template still supplies its task instructions. An inherited
exact product-prompt URI stays in the product session-start path, not in
essentials. Essential sources are validated on every member turn; their
complete snapshot is submitted only when the conversation needs it.

Between the permanent rules and the briefing the section carries `[YOUR GOALS]`
when the member has any: every goal (user-owned), numbered as the Goals tab
numbers them, and its key results' text, target and the numbers of the goals
each serves, read from the gateway-only
goal record (`member_goals.context_block`, `member-records/member-goals/<slug>.json`,
capped at `member_goals.CONTEXT_MAX_CHARS`). Unlike the rules it is total: an
unreadable record omits the block instead of aborting the turn. It carries no
readings: the essentials ride every turn and are dropped from the wire only
while byte-identical to the last acknowledged snapshot, so a reading in the
block would resend the whole section on every `key_result_progress`. The
Bot reads current values with `goal_read`.

The briefing is the one part of the snapshot acknowledged on its own. The
builder hands its rendered `[CURRENT ASSIGNMENT]` text to the delivery as the
bind's `volatile` span (`build_member_section(briefing_out=...)`), so while the
rest of the snapshot is acknowledged, a `save_notes` edit sends that section
alone; any other change, and every forced bind (a start, a compaction, a
resume), sends the whole snapshot with the briefing in it.

`ContextBuilder` injects the owner's identity, current permanent rules and
bound custom-template persona on fresh, warm, resumed, post-compaction and
minimal turns, including delegated and cron turns with no DM member argument.
An execution-template override supplies task instructions; it does not replace
the memory owner's persona. The member OPERATING protocol (`[HOW YOU WORK]`) and
working briefing (`[CURRENT ASSIGNMENT]`) are the one exception: they are the
member's DESK, and the desk follows the SURFACE, not the store and not the
selection. `context._desk_withheld` is the single predicate, read by every
`_build_member_section` caller, and either of its two reasons withholds both
layers — with no placeholder, no briefing read, and without the identity
sentence that describes the DM thread; the rules header then names no protocol
to outrank:

- **No caller named the turn as the desk.** `build_message` and
  `build_session_context` take the desk from their own `member=` argument, which
  the dashboard passes for a `mode == "member"` slot only (the pinned DM thread
  `POST /api/members/{slug}/thread` births), and they take the OWNER — whose
  identity, rules and memory the turn carries — from the execution record
  (`member_id`, or `selection_name` when `selection_kind == "member"`). The two
  are captured separately, and `build_message` hands its desk argument, not the
  derived owner, down to `build_session_context`. An ordinary dashboard chat
  that resolved to a crew alias, a cron turn, a channel turn and every delegate
  therefore get identity and permanent rules only. This is what keeps the stock
  `default` alias from turning every plain chat into a member desk: the loader
  classifies any crew alias that is not a materialized template as
  `selection_kind == "member"`, which is correct for the store binding (a
  V1-store member IS named by that field and `selection_name` alone, and its
  persisted `agent_kind: "member"` needs no migration), and was wrong only as
  the desk trigger — the agent rewrote its briefing file from an ordinary
  conversation and answered as a named member with a standing assignment.
- **The store runs under a selected template**
  (`_template_selected_on_member_store`): an execution whose record carries the
  owner's `member_id` and store with `selection_kind == "template"` — the shape
  `session_create(agent=…)` and `spawn_run(agent=…)` mint for a member caller
  naming a template — is the owner's delegate. The desk protocol's second item
  hands substantial work to a separate session, so a delegate picked to do the
  work is not told to hand it on again.

A member whose record carries no persisted `member_id` is named by
`selection_kind == "member"` and `selection_name` alone, and no record field can
carry "this member, under that template", so the `session_create` arm keeps its
selection and changes only the template — a record that does not name the member
would lose its rules along with its persona. That child keeps identity and
rules and, because no caller names a delegate as the desk, loses the protocol
and briefing through the surface reason above; the record-shape change once
thought necessary for it is not. The spawn gate's `spawn_run(agent=…)` child of
such a member is a plain template run on the parent's store —
`ExecutionContext.with_template` flips the namespace for every record — and
receives no member section at all. The generic product prompt retains its existing
provider/session-start path, including when a member's fork inherits it. The
loader recognizes the managed prompt through `agent.is_managed_prompt`: the native
prompt stub, the current managed `file://` URI selected by `_prompt_path()`, or an
older managed URI left by a moved install or data home — never a template name or
file basename. Package installs outside the user home,
development prompt overrides and the global user prompt override therefore do
not become project essentials or spend the essential envelope's budget. A
custom persona, including one on a template named `kirocrew`, remains essential
and passes the same file-admission checks as other declared sources. The member's
working briefing keeps its existing bounded reader; it is not
unbounded archival memory.

Admitted project essentials are the active project's root `AGENTS.md` and
`SOUL.md`, default/`always` documents under `.kiro/steering`, and Markdown file
resources explicitly declared by the template. The global `~/.kiro/steering`
always documents, the root `AGENTS.md` and undeclared `.kiro/steering`
documents are kiro-cli default resources: when kiro-cli serves the session and
`chat.disableInheritingDefaultResources` opts the workspace out, the snapshot
omits them and keeps the prompt, explicitly declared resources and `SOUL.md`,
which is Crew's own file rather than a kiro-cli default. The native skill
projection keeps each template's declared resources unchanged. The verdict is
computed once per normal turn, where the harness is known, and handed to the
snapshot and the folder-steering dedup; no consumer reads the setting itself, and
on any other harness the member keeps inheriting because a kiro-cli setting
changes nothing there. The context builder's two entry points,
`build_message` and `build_session_context`, hand the essentials builder a
harness only when the caller or its context provider names one; a caller that
names none reaches the essentials builder as an unknown harness, so the member
keeps inheriting. One rule holds everywhere the value is read: a harness that
is not named is not assumed to be kiro-cli, so a non-member turn's folder dedup
skips nothing as delivered and the folder carries the trees whole. A profile
validation pass does not read the setting and
instead measures the inheriting envelope, which is the largest envelope any
harness can build. The preference comes from the skill projection's decision (see
[ACP client](acp-client.md)), so Crew's overlay on that key never reads as an
opt-out; settings that cannot be read keep inheritance. For a non-member
kiro-cli chat in an opted-out workspace, the runtime records the paths of the
accepted projected view's declared markdown documents at process launch, and
reads no body. kiro-cli re-reads its declared resources for every request, so a
recorded guide reaches the model through kiro-cli as the file reads at that
request, edited or not. Nothing is recorded when the files the view declares
total more than 128,000 bytes on disk, whatever their extension: kiro-cli drops
whole files once its declared resources pass three bytes per token of the
model's context window, and the model can change mid-session. The total is
checked at launch and again each time the session's provider hands out the
record, so a declared file that grows past the bound mid-session, or a new one a
declared glob picks up, hands the folder every guide again from the next render
on. A folder that declares a project or global `.kiro/steering` root skips a
document in that launch record by path, at session start and after compaction,
and collects every other document under the root as usual. The record applies
only while the session activates the view it was taken from; on another view of
the same agent the folder sends every guide. With no accepted view or launch
record, the folder sends the tree whole, allowing a duplicate rather than a
loss. A chat with no folder steering keeps the projected declaration for
kiro-cli to load. Native
`manual`, `auto` and `fileMatch` steering retain their trigger semantics. A custom
template's declared prompt may be inline or a file source. Missing optional root files
are allowed; an unreadable declared source or malformed/shadowed template
fails with its name instead of silently substituting a different persona.
Template resources cannot import Global V1 memory or another member's state;
the owner's preferences/projects use the separately validated manual-document reader.
Declared globs have bounded enumeration and do not follow linked directories.
Wildcard-matched entries classified by the existing managed-source check are
excluded before descent or content reads. A broad `*/AGENTS.md` resource therefore
keeps ordinary project guides without scanning the workspace's managed memory or
lessons. Literal managed prefixes and explicitly named managed files still refuse;
other admission and read failures are not swallowed. The managed-source check
matches a top-level name by prefix (`memory*`, `lessons*`, `.lessons*`), so an
ordinary project entry in a managed workspace can share it; the prefix is kept
fail-safe rather than narrowed, with one exact exception: the directory a member's
own memory pass runs in (`memory-consolidation_<store>_<32 hex>`, the shape
`session_work_dir` mints) is never the store, so a path named under it is admitted
and a wildcard walk still prunes it. Any other near miss of that name stays managed.
The prune is not silent for a collision: each
pruned entry the glob would have descended into or returned whose top-level name
is not one of the store's own (`memory`, `lessons`, `.lessons`, `memory.db*`,
`memory_index.db*`, `lessons.jsonl*`) is logged as a warning and named
in one in-band `essential-context#managed-skipped:<template>` note per template
(part of the member's core, so a size-limited envelope never drops it; never a
host-native source, so a native-only read leaves it out). Pruning the real store
is routine and logged at debug level only. Directory names alone do
not exclude an ordinary project outside the configured managed workspaces.
Containment is judged on resolved paths on both sides: a declared root (the
project root, or the owner's home for a resource outside it) is normalized the
same way an admitted document is, so a root reached through a symlink -- a
symlinked `$HOME` -- admits its documents, while a document that is, or sits
under, a link below the root is still refused (a declared steering glob leaves out
such a link instead, below). The managed-state isolation
(`_refuse_managed_source`) compares its admin and workspace roots in the same
resolved spelling, so it fires for resolved candidates on symlinked-home hosts
exactly as it does elsewhere.

These essentials are read and validated on every member turn. The builder
stages a complete snapshot on the actual serving provider, which suppresses its
wire envelope after successful consumption while its content, source list and
scope remain unchanged. Fresh, resumed and post-compaction conversations receive
a snapshot; changed content or scope receives one complete replacement, explicitly
superseding sources absent from its source list. Ordinary member chats, member
DMs, messaging, cron and delegated runs use the same provider receipt contract
specified in [providers](providers.md#essential-context-delivery-contract).
A provider-parametrized wire test covers both dedicated and shared adapters:
fresh delivery, warm suppression, observable clear/compaction, one complete
retransmission and renewed suppression. Only the model transport is simulated;
this pins the adapter/receipt pairing, not unobservable native history behavior.
Canonical identity and permanent-rule checks are not cached by a
receipt. A declared literal (glob-free) `file://` source that simply does not
exist is skipped, as kiro-cli skips it: the snapshot carries one core
`essential-context#missing-skipped:<template>` note naming it, and the KAS
projection skips it without a note. "Does not exist" means a root-first lstat
walk meets a missing component and no link; a declared link (dangling or not),
an unreadable or non-regular file, a managed-state path and an out-of-root path
still refuse. One exception: a resource the template declares by ABSOLUTE path
whose real path leaves its admitted root (a cloud desktop's `~/workplace` linked
to `/workplace/<user>`) is left out unread; the snapshot names it in one core
`essential-context#outside-skipped:<template>` note and the KAS projection skips
it with a warning, because kiro-cli follows the link and loads it natively. A
project-relative literal declaration through a link still refuses. Missing
optional root guides change the snapshot instead. The
project root's implicit `AGENTS.md` and
`SOUL.md` go through the same reader, but a refusal there -- a link to a file
outside the project, a dangling link, a managed memory file, a hard link -- does
not refuse the turn: the guide is not read, a warning is logged, and an in-band
`#omitted` note names it so the agent does not assume its contents. A template
that declares the same file still refuses, and an oversized guide still raises.
The implicit global and project `.kiro/steering/**/*.md` scan treats a link the
same way: a linked steering file or directory is not followed or read, and one
`essential-context#linked-skipped` note names it, so a member whose steering is
symlinked into a repository still starts. kiro-cli follows the link natively. A
declared steering glob (a `steering` component in the pattern, such as the shipped
`file://.kiro/steering/**/*.md` or the global one a skill projection copies into an
agent definition) does the same for a link whose target the path screen resolves
inside the glob's root: the snapshot and the KAS document reader
(`projected_resource_documents`) leave it out unread, and the snapshot names it in
that note. A relative steering glob does the same for a link whose target the path
screen resolves outside the glob's root, named in that same note. An ABSOLUTE
declaration leaves out a link its walk meets whose target the path screen resolves
outside the root (a cloud desktop's `~/workplace` linked to another volume),
unread and not descended into, and names it in one core
`essential-context#outside-skipped:<template>` note; the KAS document reader skips
both the same way. Nothing outside the root is opened or listed. A target that is
managed memory or member state still refuses (`_refuse_managed_source` runs on the
screened target), and so do a link the screen refuses, a link that stays inside the
root under an absolute non-steering glob, and any link a relative non-steering
declaration meets. The launch-record size
check (`_declared_files_fit`, `projected_launch_paths`) does not opt in: it measures
what kiro-cli loads and cannot measure a link it does not follow, so a link still
withholds that record (the size check reports unfit, the path read refuses) and the
folder sends every guide itself. A steering document (implicit global or project
scan, or a declared match with a `steering` path component) that passes the path
screen, containment and the managed-state check but that the no-follow descriptor
read still refuses -- a hard link an installer placed, a reparse point that is not
a link, a file that changed shape between the walk and the open -- is likewise left
out unread: the snapshot names it in one core
`essential-context#unreadable-skipped:<template>` note, and the KAS document reader and `kiro_launch_documents` skip it with a
warning. The read itself is unchanged, so the file is never opened through the
second name. A steering document on those same paths whose bytes are not UTF-8 text
(for example UTF-16, or an ANSI code page with non-ASCII text, as Windows PowerShell
5.1 writes by default) is left out and named in that same note, and the same two
readers skip it. A steering document on those same paths that is over the per-file
read cap (`_MAX_SOURCE_BYTES`, 260,000 bytes) is left out the same way, whatever its
`inclusion` mode, because the read comes before the frontmatter is parsed: nothing
past the cap is read, the snapshot names the file with its size and the cap in one
core `essential-context#oversized-skipped:<template>` note, and the KAS document
reader and `kiro_launch_documents` skip it with a warning. It is never truncated:
a file that size could not fit the 65,000-character envelope whole, and a prefix
would present partial rules as complete. Steering past the 64-document cap (`_MAX_DOCUMENTS`) is left out unread instead of refusing the turn: steering is admitted in sorted order once its `inclusion` is known, so a conditional file that is not loaded takes no slot and the first steering documents that load fill the cap, a member's own source (persona, `SOUL.md`, declared resource, context settings) takes the last kept non-core steering file's slot, and one core `essential-context#over-cap-skipped:<template>` note counts and names what was left out; the KAS document reader and `kiro_launch_documents` count only the always-included steering they keep. A steering document whose `inclusion` value
is not `always`, `fileMatch`, `manual` or `auto` reads as `always` in the snapshot,
the KAS document reader and `kiro_launch_documents` alike (`_steering_inclusion`),
with a warning naming the file, as `steering-and-hooks.md` documents; it never
refuses the member session. Any other declared source the read refuses
still refuses the turn; an over-cap declared source, `AGENTS.md` or `SOUL.md` still
raises, with the file, its size and the cap in bytes in the message, and a non-UTF-8
declared source that is not steering still raises. There is no mtime-only content
cache or automatic retrieval on the warm path.

Structural-marker scanning copies contiguous ASCII segments without per-character
Unicode normalization. Non-ASCII characters retain the same normalization rules;
matching, original-text coordinates and span-local rewriting are unchanged. This
is a per-call computation optimization, not a cache of content or admission.

The receipt is an observable-event contract, not a native-history guarantee.
Suppression ends only on something the gateway can observe: a changed snapshot
content or scope, an invalidating event the provider yielded (compaction, clear,
agent switch), a history-discarding command the gateway itself dispatched, or a
client/process replacement. A native history loss that the backend performs
without emitting any of those is not detected. Unchanged warm turns then keep
omitting the snapshot, with no bound on how many turns, until one of the
conditions above requires delivery again. The gateway does not claim that such a
silent loss recovers on the next turn, does not periodically resend the snapshot
on a schedule or turn count, and does not assert that every native trim path
emits a notification; which paths do is recorded per backend in
[providers](providers.md#native-harness-notifications-relied-on).

They have a separate 65,000-character envelope, including wrappers and identity.
The envelope is split into a core -- identity, the template persona prompt,
`SOUL.md`, the template context settings, a guide-not-loaded note,
`preferences.md`, `projects.md` and the on-demand memory note -- and guides:
`AGENTS.md`, global and project always-steering, the conditional-guide index and
declared `file://` resources. The context-settings document is descriptive, not
authorization: it carries the template's `name`, `description`, `model` and
`includeCrewContext`, and counts its `resources` by URI scheme (`file`, `skill`,
`object` for object-form declarations, `other` for anything else, so the count
is bounded whatever a spec spells) rather than listing them, so a template
declaring hundreds of `skill://` paths keeps a core that fits; the skills reach
the agent through the skill index and the `file://` guides are documents of
their own. An over-budget envelope drops whole guides from the
tail of declaration order, gives back (in declaration order) each one that still
fits, and names each one left out, with its size, in one in-band
`essential-context#omitted` notice whose cost is reserved (a count-only notice
when the names do not fit), logging a warning; folder steering is then fitted
into what is left. Only a core that alone exceeds the envelope, or a refused
source, aborts context construction with a named reason; nothing is truncated
mid-document. Ordinary session context yields space
first. On a small model window, this envelope can exceed the smaller ordinary
context allocation; it is not a promise that arbitrary-size documents fit any
model. No query embedding or episodic/semantic search runs during construction.
Owner profile saves validate the candidate preferences/projects together with
the member persona and configured workspace guides before replacing a file.
Both profile documents share a save lock, preventing concurrent saves from each
assuming the other's old size. An invalid save keeps the current files intact.
If the store disappears from configuration during validation, the save returns
`503 store_unavailable` and preserves the current document.
Turn-time validation still catches subsequently edited project files and names
the three largest remaining sources when the core alone is too large.
Current member preferences/projects are included when memory context is
allowed. Explicit memory/project context exclusions and temporary-session read
restrictions continue to withhold their respective materials; permanent conduct
and owner identity still apply.

### Member V2 retrieval policy

`VectorMemoryStore.algorithm_version` reports `v1` or `v2`; `policy_revision`
reports `member-v2` for owned member stores. `memory_store_version()` selects
the policy from the canonical member/store configuration. The database integrity
identity must match that admission. Global and unowned legacy files keep V1;
there is no implicit creation, migration or schema reinterpretation.

Only V2 uses the automatic conflict proposal policy. A changed inferred value or
metadata patch becomes a durable proposal; model confidence cannot authorize an
overwrite. A new fact can carry metadata in its initial revision. Consolidation
can accept a correction only when the complete newest user message matches a
supported standalone replacement and the pre-extraction revision still matches.
Negation, hypothetical text, quotations, code and mixed prose cannot be stripped
from the evidence. Accepted English or Chinese replacements retain their actual
consolidation source. V2 deletion requests become proposals, and learned lessons
keep their consolidation source. Owner correction and revision controls remain
available in both versions.

V2 uses `memory_v2.py` for admission, task-term evidence and ranking, which
is age-neutral unless an operator opts in to the recency term below. Its cosine cuts are **0.62 for short fragments and 0.57 above 300
characters**, the precision-first points in the committed real-model experiment
above. A query embedded with the model's query instruction uses **0.55 short and
0.57 long** instead ([Recall queries take the model's query
instruction](#recall-queries-take-the-models-query-instruction)). That experiment measured P 1.000 / R 0.920 at each cut; it does not prove
those figures for other models or real conversations. These are provisional,
model-dependent operating points, not universal calibrated boundaries.

The private episodic scan evaluates the complete active population
before applying the result limit and MMR. This avoids top-k starvation when a
tag filter or relevance gate matches only a few rows. It combines stored-vector
evidence with lexical evidence, including rows whose embedding is still NULL.
Lexical admission requires at least half the meaningful query terms and at
least two distinct matches when the query has two or more terms. NFKC and
casefold normalize terms; English function words are excluded; Chinese,
Japanese and Korean runs produce adjacent pairs so an entire sentence does not
become one indivisible token. Keywords can recover a row below the cosine cut,
so the complete policy must be measured separately from the cosine cut alone.
V2 semantic values are JSON-decoded before lexical matching and rendered with
readable Unicode in bounded recall context, including nested values; storage
escapes do not hide Chinese facts or consume their budget as escape sequences.

Ranking combines cosine and query coverage with weights of 0.7 and 0.3,
and modest importance weighting. A missing vector contributes zero cosine;
its lexical contribution still has weight 0.3. Age never
changes admission, including when the shared V1 decay configuration is
nonzero. Two opt-in terms can change the score of rows that were already
admitted on evidence alone (`episodic_search.py` admits before scoring):
`memory.recency_boost` (default 0, clamped to 0..1) multiplies the score by
`1 + boost / (1 + age_days / 7)`, so a recent row can outrank an older one that
scores up to `1 + boost` times higher; `memory.session_affinity` (default 0,
clamped to 0..0.10) then adds a flat lift to episodes whose `conversation_id`
matches the `memory_recall` caller's session key, so a same-session row can
outrank one that scores up to that much higher. Episodes get their
`conversation_id` from history consolidation, so the lift reaches only
stretches of a session that were already consolidated. With both at 0 the
score is the evidence-and-importance formula above, unchanged. V2 does not automatically evict existing episodes at the V1 capacity
threshold; writes and explicit copies retain their content. Persisted count can
grow, while result limits, MMR pools and recall context remain bounded. These
weights are explicit product policies,
not measured optimal parameters. Each result includes `retrieval` evidence:
policy revision, admission reason, cosine, applied floor, matched terms,
coverage and age; source and copy provenance remain available on the row.

V2 recall also returns `retrieval.operating_point`, including for empty results.
Its status is always `provisional`: the 0.62 short-text and 0.57 long-text floors
are corpus-informed settings, not a calibrated guarantee. It reports the floor
values and 300-character boundary, plus reference, active and stored embedding
signatures. `stored_matches_active` compares declared model ID and dimension
only; it does not establish identical weights or retrieval quality.

Qualification is `reference_identity` only for a bundled factory backend whose
declared identity matches the measured Qwen3 0.6B/1024 reference. Custom models,
registered backends and caller-supplied embedding functions remain
`custom_or_registered`, even if they declare the reference identity. Missing
identity is `unknown`. The owner UI explains that custom or unknown models have
not validated these recall settings. This snapshot reads the existing backend's
identity without constructing a model, reading model files, checking readiness
or running inference. It neither changes admission nor loads an embedding model
for diagnostics. The metadata stays within the existing transport budget, and
V1 keeps its existing response shape.

Semantic V2 context retains private `pref.*` directives and requires relevant
evidence for query-selected facts. Overlong entries are skipped so smaller
useful entries still fit. Lesson exact-rule enrichment remains available, but
V2 does not delete a distinct rule on substring, topic overlap or cosine alone;
corrections to such rules explicitly address their key. Owner-selected seeds
are protected from automated overwrites, as explicit owner facts are.
Episode writes deduplicate complete identical text; sharing a prefix or a high
cosine never rejects or merges a distinct V2 episode. Retrieval MMR handles
redundancy without destroying source information.

Explicit forgetting, validity intervals and evidence-backed correction
supersession remain effective. They represent user intent or a fact's actual
validity, rather than an inference that old information is unimportant.
The V2 lesson writer also skips the background model contradiction sweep:
a model's guessed contradiction cannot delete a distinct existing rule. V1
keeps its existing sweep; exact-identity proposals and explicit V2 correction
and review continue through the revision-aware write path.

`recall(query_text, cap=3000, project_dir=None)` is the on-demand entry point
for both versions, using the selected store's retrieval policy. Each nonempty
recall computes its query embedding at most once and passes success or failure
to fact, episode and lesson retrieval. The result carries the store's
vector-space generation and recorded signature across those reads. Checks run
under the store lock before vector-bearing reads and before publication;
inference never runs while holding that lock. A changed space discards the
complete partial result and performs one keyword-only retry, without another
inference. Failure is retained only for that call, not in a negative cache.

The store and dashboard return bounded semantic, episodic and lesson context
plus selected snippets and retrieval evidence, never unabridged source rows or
vector blobs. Truncated evidence is marked; full content remains available to
the owner editor. The character cap includes wrappers; an empty query or zero
cap yields no context. A separate 16 KiB transport budget counts JSON escaping
and the MCP TextContent envelope, with 1 KiB reserved for ordinary RPC
framing/request IDs. Caller-controlled arbitrarily large JSON-RPC IDs are
outside this memory-data bound. The MCP boundary uses a model-facing projection:
each body appears only once in its trusted reference context, evidence retains
identifiers, scores, provenance and truncation flags without another body, and
previews are omitted. Dashboard/UI payloads retain their existing shape. The
final serializers recheck their actual representation after redaction,
shortening snippets or omitting whole tail records and regenerating matching
contexts and counts when necessary. Omitted records are reported in retrieval
metadata. Episodic references carry their stable memory ids. The MCP transport
derives the store from the caller's trusted binding; it accepts no model-selected
store argument.

HTTP recall has one nine-second server-side monotonic work deadline, shorter
than its ten-second MCP client timeout. Retrieval uses a bounded `mc-recall`
pool and separate admission from prompt preparation's `mc-embed` pool. The work
budget follows the worker into native inference. Expired or cancelled queued
jobs are removed without inference; a claimed native call cannot be interrupted
in-process and retains its executor worker and admission until it completes.
This change does not add process isolation or guarantee prompt progress when a
prompt itself requires the same wedged native model. The registered
`api_memory_recall` handler applies `memory_recall_deadline` before authorization,
cold store opening, admission and retrieval; expiry returns HTTP 504 with
`memory_recall_timeout` without changing caller-authority checks. The deadline's
owner seeds the recall's `EmbeddingWork` with a first step, `authorize`, and the
recall records each step it enters after that (`store_open`, `admission`, `search`,
`embed`, `decision`, `notebook`, `respond`); an acquire of the store lock that has
to wait records `store_lock` for the wait and then resumes the step it interrupted.
On expiry the owner logs one WARNING naming the step the recall was in and the
seconds spent in each. Work no owner seeded records nothing.
The deadline's work also sets `stop_scans`: the V2 fact and episode scans call
`stop_if_abandoned` before they read and every `SCAN_CHECK_ROWS` rows after, and
raise `ScanAbandoned` once that work expired or was cancelled, so a recall nobody
waits for frees its `mc-recall` worker instead of finishing a whole-store scan.
`ScanAbandoned` is not an `OSError` (a handler would read it as an unreadable
store); `run_with_recall_deadline` turns it into its own timeout, so the caller
gets the same 504 and the same WARNING. Other `EmbeddingWork` owners (turn context,
cron lesson reads) do not set it.
With the memory index off, each V2 recall scores every live fact and episode, so
its cost scales with the store and parallel recalls share one interpreter lock.
Two things keep that cost down. `memory_v2.lexical_evidence` reads each row text's
terms from a cache keyed by a digest of the text, bounded to `ROW_TERMS_BUDGET`
terms over the process (least recently used out; a changed text is a new key).
The scans check the recall's embedding space under the store lock and score their
rows outside it, so parallel recalls and the store's writers do not wait for a
scan; the check `recall_once` makes before it answers still retries keyword-only
when the space moved. The episode scan reads its rows and their eligibility under
the lock, so one write (a bulk forget) lands wholly before or after both. The fact
scan reads its rows from the read snapshot, and its eligibility and identities in
separate reads after them, as its eligibility read already was.
`get_context_preview()` uses the same result for V2 and keeps V1's response.
The `member_v2` harness report also carries the V2 classifier's admission confusion
per mode on the same measured pair cosines, separately from its ranking and
context-budget results.

The separate `python -m kiro_crew.eval.bench.member_v2 --model-path <existing.gguf>
--json <report.json>` harness measures the complete shipped candidate scan,
ranking, MMR and bounded recall against all 100 fragments of the 50-topic
committed corpus. It uses an isolated data home and disables downloads. The
archived [historical V2 snapshot](https://github.com/kirodotdev/KiroCrew/blob/7d14fbf73706e3b659be5840c382960553a40425/temp-screenshots/memory-v2/pre-retention/member-v2-hybrid-qwen3.json)
predates the retention-policy change and records the corpus/model SHA-256, policy revision,
per-query selected evidence and limitations. Its product labels are normalized
to `member-v2`; provenance preserves the original artifact SHA-256 and explicitly
states that measured values and original source seals are unchanged. Its exact
source blob `5d41bdd7486b8548cfa01d1d4c93db57488e5689` is preserved in the evidence
branch; it is not duplicated beside the executable benchmark. The rerun after the
retention change is not checked in: the `backend-test-sandbox` job's member-recall
step (`scripts/ci-member-memory-benchmark.py`, `ci.yml`) publishes each run's
`member-v2-hybrid-qwen3.json`, `provenance.json` and `run.log` as the CI artifact
`member-recall-qwen-<sha>` with 30-day retention;
run metadata and source hashes distinguish snapshots without creating product
subversions. The execution metadata was added during publication, separately
from the measured payload. Original Windows CRLF seals and canonical Git LF
hashes describe distinct byte representations. The following figures are
historical: changes to missing-vector ranking or transport budgeting require a
fresh run and cannot inherit these scores. With the
existing 1,024-dimensional Qwen3 model, full vectors gave admission precision
93.94%, fragment recall 93%, context macro precision 93.67%, topic hit 98% and
nDCG@8 0.9274. With all 50 short-fragment vectors absent, topic hit was 96%;
without any embeddings it was 74%. All 900 context-cap checks passed. Separate
Chinese/Japanese/Korean fact and episode fixtures and forgotten-row exclusion
passed. The archived JSON records the earlier oversized-row skipping check; the
live harness requires a bounded snippet with its ID and explicit truncation
flag. CI run 34340819757 on `60fccbad` passed both oversized structural scenarios,
each with all eight predicates, and reported no structural failures. Its complete
payloads and source provenance are retained in the
[evidence archive](https://github.com/kirodotdev/KiroCrew/tree/09968d7f5bcae6080b0f9df7066335ba0be93812/temp-screenshots/memory-v2/ci-60fccbad-benchmark);
the algorithm effectiveness
report's section 14 records the verified current-run counts separately from the
historical figures above. This is corpus-informed retrieval evidence,
not held-out calibration, generated-answer quality or a production guarantee;
partial/no-vector runs quantify degradation, and the CJK cases are structural
checks rather than a multilingual quality benchmark.

`seed_item_if_absent()` copies only the owner-selected row into a private V2
destination. Semantic/directive writes and provenance stamp commit together;
episodes use preserve-existing deferred writes and refuse success without a
saved provenance stamp. Source vectors are not copied. `derived_from` stores
the source store, item id, kind, source classification and copy timestamp; the
new row's source is `user_seed`. Existing and tombstoned target identities are
not overwritten. API authorization precedes this store-local helper. V2 semantic
and episodic list readers return the canonical row's source and provenance
facets, so the dashboard retains copy origins across pagination and restarts;
the V1 list response shape remains unchanged.

Copying validates the complete source selection before its first write. Each
item then commits independently. If storage fails mid-batch, the response keeps
earlier `imported`/`existing` results, marks the failing item `unconfirmed` (its
commit may already have happened), marks remaining selections `not_attempted`,
and returns `partial: true` with per-item reasons. The owner can refresh and
retry without overwriting target memory; a generic failure never hides earlier
completed copies.

Episode copy retries compare persisted source identity even after the owner
corrects or forgets that copy. Retrying the original selection cannot restore
the previous text or resurrect a forgotten row. Owner corrections use
`POST /api/memory/bulk/preview` and `/api/memory/bulk/apply` for both V1 and V2.
A single episode's content edit retains its id, creation time, tags, importance
and provenance. Apply records the before/after event and revision atomically,
sets the V2 source to `user_explicit`, and clears the stale vector when text
changes. Invalid text and stale record revisions refuse without mutation. On
the crew lineage a record's revision hash also covers its `scope`, `surface`,
`crew` and `session_key` facets, which the record does not carry, so a
facet-only stamp makes a revision held before it stale. The
signed preview binds the store and selection; retrying an applied preview
returns its persisted receipt without another edit.

### Supersession retirement, and why it is bounded

`_retire_stale_episodic` dispatches by algorithm version. Global V1 retains its
original similarity/exact-phrase heuristic and its original audit values; the
heuristic decides WHICH episodes a write may retire. Two bounds are shared by
both versions: the per-write ceiling below, and the trigger itself -- an
unchanged semantic value (value-level JSON equality) retires nothing on either
algorithm, because the episodes it would retire restate the still-current
value. On V1 the ceiling is ONE budget across the vector arm and the text
fallback, spent by the vector arm first (its `limit=50` pool is a search width,
not a retirement width), and the fallback's `LIMIT` fetches only what the
remaining budget can retire. The remaining bounds below apply to private V2.

Three bounds make it acceptable, and each is pinned by
[`test/test_episodic_retirement.py`](../../../test/test_episodic_retirement.py)
(V2) and the V1 cases in
[`test/test_member_memory_algorithm.py`](../../../test/test_member_memory_algorithm.py):

- **An assertion linked to the full semantic key.** A candidate clause must
  start with the full key and its value assignment, for example `pref.color:
  red` or `pref.color is red`. A shared attribute alone cannot identify whose
  fact changed: `Bob's color is red`, `project.color: red` and an unqualified
  `color: red` remain active when the owner changes `pref.color`. Normalization
  ignores case and JSON quotes; word boundaries keep `redwood` from matching
  `red`. Negation, historical markers and uncertain paraphrases stay active.
  This conservative rule does not call an embedding model.
- **A per-write ceiling**, `_MAX_EPISODIC_RETIRED_PER_WRITE` = 3, on both versions. A
  candidate beyond the
  cap stays **alive**: a stale episode is outranked by the newer semantic row that
  contradicts it, while a wrongly retired one is invisible to every reader, so the
  overflow direction is "keep" and the cap drops the DELETE rather than deferring it.
- **Reversibility, which is the only reason a heuristic may delete at all.** Nothing in
  the module ever hard-deletes an episode — the sole hard `DELETE` is on `memory_events`
  — so a tombstoned row keeps its id and text. Its vector is cleared by the daily
  disk reclaim (see [Automatic backups](#automatic-backups-memory_backuppy)); a restored
  row comes back with no vector and the embedding repair loop gives it one. `get_retired_episodic()` lists
  them newest-first with the semantic key that superseded each (carried in the
  `conflict_retire` event's `new_value`, since `memory_key` must hold the episode's id
  for the listing to join on it). That `superseded_by` is populated for member V2
  retirements (`retire_one_episodic`); a Global V1 retirement
  (`retire_stale_episodic_v1`) records none, so it reads NULL there, and `restore_episodic()` clears the tombstone in
  place. Restoring rather than re-inserting is deliberate: a new row would look like a
  new memory and would re-enter the similarity dedup that may have removed it.
  Both V1 and V2 invalidate resident NumPy scoring and FAISS populations after
  the restore commits, so the same running store recalls the restored row even
  when its caches were built while the row was retired.
  The dashboard also invalidates the restored store's live record queries.
  Global uses the canonical `default` query key even when its API store argument
  is empty, so its vector browser and statistics refresh after restoration.

The listing keys on the `conflict_retire` / `semantic_update` event pair rather than on
`is_deleted` alone, so a user's own delete is **not** offered for restoration — the two
deletions mean different things and only one of them was a guess.

Reversibility is only worth what its surfaces reach. `GET /api/memory/retired` and
`POST /api/memory/retired/restore` take the shared `?store=` / `"store"` field, so the
operator can undo a retirement in a SILO — the store where a wrong retirement is least
visible, because nothing else reads that file. `kirocrew memory retired` has no
`--store` and runs on the default store alone: it opens `_memory_cmd`'s shared store,
which is hardwired to the default path, so the two surfaces have deliberately different
reach and the CLI is not the recovery path for a silo. `memory export`,
`memory import`, `memory backups`, `memory restore` and `memory carve` take `--store`
(see [cli.md](cli.md)), reach a silo, and resolve their own path rather than reading the
one the shared open composes; `retired` is the verb that lacks it.

### Gateway memory lifecycle (startup, restore, repair, backup, store failure)

This section owns the gateway's memory lifecycle; the gateway spec points here.

Startup wires memory objects behind one gateway-lifetime in-process barrier.
Both dashboard and API-only servers receive the orchestrator's existing context
builder. Post-bind workflow initialization uses that same object for essentials
and store-bound context; it does not construct a second memory stack or add
pre-bind memory reads.
After the dashboard binds, one tracked worker activates pending V1 and V2 restores before opening any memory database or
markdown/FTS store. It clears a previous gateway's cached handles, initializes the
already-wired Global store and rebuilds FTS before releasing memory access.
The gateway publishes that task to dashboard state and emits `KIROCREW_READY`
without yielding to it, then awaits it before arming cron, heartbeat, automatic
memory work or channel transports. Persisted Crew work and restored legacy
channel agents resume after the same wait. Agent-backed dashboard turns shield-wait on
the same task at their central admission seam before identity, provider or
metadata work. A cancelled turn therefore cannot cancel preparation or record
the transient fence as a failed turn. The bound dashboard remains available for
status and recovery while preparation runs; its memory content operations
refuse access until the pass settles. A journal or
activation failure is recorded against that canonical store, and the worker
continues restoring later stores. Once the pass completes, healthy Global,
named V1 and private V2 stores become usable independently. A Global restore or
initialization failure fences only Global and skips its migration; private
repair and automatic backups of healthy member V2 stores still run. Structural configuration or worker
initialization failure can keep the whole preparing fence closed.
Failed-store context, HTTP, direct/cached store handles and backups refuse with
a named reason; HTTP returns `503` and `code: store_unavailable`.
Store status, backup listing and cancellation remain available for owner recovery.
Failure preserves the journal and prior data. Owner backup and cancellation
responses report `activation_failed`, `restore_error` and `restart_required`
for the affected store, even when its journal parses or has been cancelled.
Cancellation does not unlock that store in this gateway; a subsequent restart
retries recovery before access. Once the preparing pass completes, an owner can
stage a known-good backup for a failed store, including when its current database
is unreadable. Staging validates ownership and the backup without opening live
memory, and retains the existing pending-journal lock. It does not clear the
failure fence or activate that copy until the next restart. Preparing, stopped
and structurally failed gateways still refuse new staging.
The failure map is process-local and lasts only
for that gateway. V2 product store users hold a shared POSIX admission lock outside the replaceable directory; restore activation requires the exclusive lock. Windows relies on native open-handle replacement refusal. This does not claim coordination with arbitrary external writers that bypass the product protocol. A stopped worker
closes any late handle before its barrier is released and cannot release a
successor gateway's barrier.

After successful memory readiness, one gateway-owned repair loop visits the
active Global store and cached named V1/V2 stores in round-robin order every 30
seconds on the embedding executor. Each visit revalidates readiness and the
named store's declaration and ownership, uses only an already-ready backend and
repairs at most 16 missing vectors per memory kind using existing bulk pacing.
Bounded cursor pages move past failed rows and wrap for retries. Later seeds,
queued writes and model reconciliation therefore receive repair without a
restart. Successful pages append to the resident native index instead of rebuilding and writing the entire index on every page. Shutdown stops new visits and fences late embedding commits. The loop
waits for Global's boot migration and full repair sweep before visiting that
store, never opens a store and adds no per-member task or model load. V1
retrieval, admission, decay, consolidation and capacity behavior remain
unchanged.

While the host is idle (under half a runnable task per core, no person's turn) and
memory is ample, each visit first runs the model-free row repairs of
`memory_self_repair.repair_visit`, before any model decision. Each pass reads live
rows in pages of 256 (`BATCH_ROWS`) in identity order, at most 16 pages a visit
(`BATCHES_PER_VISIT`), stopping between pages on shutdown or a busy host, and keeps
its cursor in `memory_meta` so a restart resumes it. The wrong-width pass sets to
NULL a live vector whose byte length is not `_embedding_dim * 4`, only while the
recorded vector space is that of an already-ready model
(`peek_ready_shared_embedder`; a visit never builds or loads one) at the store's
width and no rebuild is pending; it runs once per space (`memory_self_repair:vector_width`), and the
NULL-vector backfill recomputes the cleared rows. The empty-row pass forgets, with
source `memory_repair`, a live episode with blank text through `delete_episodic`
(tombstone, `forget` revision and `delete` audit event, never a hard delete); a
forgotten episode comes back through `restore_episodic`
(`POST /api/memory/retired/restore`). Facts and lessons have no restore path, so a
fact whose value the write gate refuses as empty (`_is_degenerate_value_json`) and
a lesson with neither rule nor NOT-clause are only counted, with up to 50 keys each,
and their rows are not changed. The pass runs once per store
(`memory_self_repair:empty_rows`) and not while `memory.writes_enabled` or
`memory.persistence_enabled` is off. The duplicate-lesson record
(`memory_self_repair:duplicate_lessons`, recounted at most once a day) counts the
live lessons that share a canonical scope and a rule, split from its NOT-clause as
the lesson codec splits it (`_lesson_fields_for_row`), equal under
`resolve_exact_rule`'s `strip().lower()`, keeping the `user_explicit` copy, else the
newest; it lists at most 50 keys and changes no row. It pages like the other passes,
keeps its cursor and the copy kept per rule (a digest, no text) in
`memory_self_repair:duplicate_lessons_scan`, and publishes the count only when a
scan reaches the last lesson. `memory_stats` reports all
three under `self_repair` (`vectors_cleared`, `empty_forgotten`, `empty_facts`,
`empty_fact_ids`, `empty_lessons`, `empty_lesson_ids`, `duplicate_lessons`,
`duplicate_lesson_ids`), and each pass logs one INFO line when
it finishes.

The first heartbeat after memory becomes ready schedules a tracked background
backup pass for every active memory store: the default store first, then declared
named V1 stores and active member V2 stores.
Existing per-store backup freshness prevents duplicate copies across
restarts; later checks retain the daily cadence at tick 30 modulo 1440. A large
store does not delay subsequent heartbeat ticks or idle-session checks.
Only one backup pass belongs to a heartbeat service at a time. Shutdown signals
its worker to finish at most the current atomic copy, then skip pruning and all
remaining stores. Stopping the async waiter never resets that worker's stop flag.
Automatic backup enumeration excludes archived, unbound private stores.
Manual all-store backups visit the same set. Archived files
and backup listings remain available for owner inspection; restore requires an
active exclusive binding and there is no archive reattachment UI.

Explicit member deletion and committed package-agent pruning release that store's
SQLite handle, FAISS/scoring arrays and markdown/lesson caches off the event loop.
An in-flight construction cannot republish a handle across the cache's eviction
generation. Existing files and rollback copies remain intact; recreating a member
receives a fresh store identity. Superseded restore trees remain outside automatic
`backup_keep` retention and require explicit owner cleanup. Their UUID names and
file timestamps do not establish completed recovery or safe deletion order.

During operation, member cron jobs, linked DMs, nudges and completion injections validate
their own recorded memory identity before acquiring a provider. Completion
injections use the parent conversation's memory; delegates keep their target's
member-scoped memory for the delegated run and retries.

### Automatic backups (`memory_backup.py`)

**Member V2 backup covers its database and manual anchors.**
A declared member store whose directory was never created has nothing to back up: the backup returns None and the store counts as skipped. A directory present without a usable `memory.db` is still a backup failure.
`member_memory_backup.py` creates an ordinary ZIP snapshot containing an online
SQLite backup of `memory.db` plus present `memory/preferences.md` and
`memory/projects.md`. All learned state, FTS and vectors are transaction-consistent
inside the database. Manual files are individually read and hashed. No learned
Markdown history, JSONL lessons, separate FTS database, old manifest or derived
FAISS files belong to the bundle. Configuration and unrelated files are excluded.

The versioned snapshot manifest records store identity, exclusive owner,
creation time and SHA-256 for each allowed file. Backups live in
`memory_stores/.member-backups/<store>/`, inside managed storage
but outside the member directory that restoration replaces. The ordinary
retention count and interval apply to ZIP snapshots independently per member.
Unique names preserve multiple snapshots taken at the same instant. Listing,
display timestamps and retention also recognize older second-resolution ZIP
and Global V1 database names.

V2 restoration validates the owner, format, file inventory, size bounds,
checksums and SQLite integrity before publishing a pending restore. Unsafe
paths, duplicate ZIP entries, links, undeclared files and foreign-store
databases are refused. Extraction writes allowlisted files into a fresh private
stage rather than using archive path extraction. Limits are 8,192 files and
1 GiB uncompressed; the manifest itself is bounded separately.
The database format and stable member/store identity must match before snapshot
creation, staging or activation. Unsupported old formats are refused.

One older layout is read rather than refused: the pre-identity one
(0.7.0-insider.1 to .5, the same layout the start-of-process store upgrade above,
`migrate_legacy_member_stores`, repairs). Its snapshot manifests and
pending-restore journals name the owner as `owner_member`, the member's alias,
instead of `member_id`. Its bundles also carry
`lessons.jsonl` and `memory/history/<date>.md`, and its `memory.db` has no
`member_database` row. `BUNDLE_VERSION` is the same for both. Such a manifest or
journal belongs to the member only when the store record's `owner_member` is that
alias and the member under that alias is bound to the store and carries the
record's `owner_member_id`. Those legacy file names are accepted only inside a
manifest of that layout. Its database must pass `PRAGMA integrity_check`, carry
this store's `store_name` stamp, and carry no stamp or identity naming another
store or member. So once the start-of-process store upgrade has attributed the
store, a restore the old build staged before the upgrade can still be activated or
cancelled, and an old snapshot can still be restored. That upgrade needs the live
`memory.db` to be present, private and readable; a store whose live directory is
lost, whose activation crashed between its two renames, or whose live database is
corrupt is not attributed, and its legacy restore stays refused with "Memory has
no member identity". A pre-identity copy is always completed in its stage, by
`memory_stores.complete_legacy_member_directory` (the helper the store upgrade
uses), and given a current-layout manifest before live memory is touched: an old
snapshot restored today at staging, so it is staged with a current-layout manifest
and journal; a restore the old build staged itself at activation, before the live
tree is moved aside, on a fresh copy of its stage that an atomic rewrite of the
journal then switches to. The old build's stage is never written, so a completion
that fails or is interrupted before that switch leaves it matching its own
manifest: live memory is untouched, the next start repeats the completion, and the
pending restore can still be cancelled. Only a
tree the old build itself activated, interrupted before it removed the journal, is
completed in place at the next start. Both legacy database helpers
open SQLite through `_sqlite_compat`, the FTS5-capable driver every other memory
path uses. Cancelling while the live database is unreadable is refused as a
`ValueError` and keeps the journal. The legacy `lessons.jsonl` and `memory/history/<date>.md` are restored
into the live tree but nothing reads them: a V2 member reads lessons and history
only from `memory.db`, and `backup_store` bundles only the current file set, so a
later snapshot leaves them out. They are carried, not imported.

**A restore request changes no live memory.** It returns `pending: true` and
`restart_required: true`. Only `apply_pending_member_restores()` at the gateway
startup barrier, before any memory is opened or served, activates it. Ordinary
CLI reads and `VectorMemoryStore.init()` do not activate pending restores.
`kirocrew memory restore --store <member-store>` reports that the restore is
staged and requires a gateway restart; it does not report live restoration.
Activation preserves the entire old member directory under a unique
`superseded-*` name, switches the staged directory into place, and rolls back
a failed switch. Preserved `superseded-*` directories are recovery copies outside
`backup_keep`; they require explicit owner cleanup after recovery is confirmed.
Their UUID names do not establish a safe automatic deletion order. An external
journal allows startup to finish an interrupted
switch or recognize one completed before journal cleanup. Unrecoverable
activation keeps the affected store unavailable with an actionable error; the
worker continues restoring other stores. Once preparation finishes, healthy
Global and member stores remain usable. The dashboard remains available for
owner recovery. It never substitutes global memory or
serves an incomplete restore. A second pending restore is refused so it
cannot silently replace the owner's earlier choice.

The dashboard socket and `KIROCREW_READY` boundary are published before this
potentially data-sized preparation pass runs. The gateway first publishes its
single tracked preparation task onto `DashboardState`, emits READY without an
intervening await, installs shutdown signal handlers, and supervises that task
alongside the owner shutdown event before arming cron, heartbeat,
automatic memory work or channel transports. Persisted Crew work and restored
legacy channel agents resume after that wait. Dashboard status and recovery
routes remain available, while memory content routes return their existing
fail-closed 503 during preparation. Every agent-backed dashboard chat turn waits
on the same task at the central pre-turn admission seam, before expiring controls,
publishing the turn identity, resolving memory ownership, allocating a provider
or writing metadata. That wait has no 30-second grace: it ends when preparation
succeeds (the turn then runs), within about a second of a recorded preparation
failure or stopped startup, or at `MEMORY_PREPARATION_DEADLINE_SECONDS` plus a
margin. The last two return a `memory_unavailable` refusal without recording a
session failure or consuming queued intent. The other callers of the same wait
(new conversation create, inbound webhooks, the crew pause hand-back check and the
gateway boot supervisor) keep the bounded 30-second grace. The wait is shielded:
a deadline or the user's Stop action cannot cancel shared preparation.
While preparation runs, `_start_next_queued_turn` leaves a slot's queue untouched,
posts one `MEMORY_PREPARATION_PARKED_TEXT` notice per slot ("Queued messages will run
when it is ready"), and arms a one-shot done-callback that starts the next turn on
each parked slot still idle once preparation completes. Nothing drains on shutdown or
while memory stays unprepared, and a queue that was never parked (one restored from
disk) waits for the next send.
A later admitted turn retains normal first-turn memory context. Local dashboard commands
that return before turn admission remain available. Preparation keeps restore
activation, store opening and the full Global FTS rebuild in one barrier; a
completed store-scoped failure releases healthy stores and retains the failed
store's permanent refusal rather than recording a transient failed turn.
Completed structural failure is not readiness: memory-dependent consumers stay
dormant and the owner recovery shell remains available. Owner shutdown, including
signals, uses the existing bounded cleanup path without awaiting the restore
thread. The worker's filesystem or SQLite call itself is not interruptible;
its fence and late cleanup remain authoritative until it exits, with process
hard exit as the shutdown backstop. This bounds turn admission, not restore duration.
During this wait, recovery uses the known dashboard address or `kirocrew token`;
automatic browser launch still follows successful preparation.

`GET /api/memory/backups` persists this state across browser remounts via
`pending`, `restart_required` and `pending_restore: {backup_name, staged_at}`
(or null). Owner-only `POST /api/memory/restore/cancel` with `{store}`, or
`kirocrew memory restore --store <member-store> --cancel-pending`, revokes a
not-yet-activated restore without changing live memory or deleting its backup.
The pending surface names Kiro Crew (the gateway), says that a restart finishes
restoring the backup, and distinguishes the whole memory store from its individual
memories. It also says that restarting briefly interrupts active conversations
and scheduled work, and groups the restart link and cancellation action with
visible spacing.
No pending restore is an idempotent success. The shared activation lock excludes
racing startup; cancellation refuses after a tree has been displaced. Removing
the journal is the atomic cancellation point, followed by best-effort cleanup
of the verified stage; a cleanup failure can leave an inert temporary
tree but cannot leave a partially deleted snapshot scheduled for activation.
After ordinary cancellation or completed startup, GET returns false/false/null.
If recovery already failed at startup, cancellation clears the pending intent
but retains `activation_failed`, `restore_error` and `restart_required: true`.
That store stays unavailable until restart. The owner can stage a known-good
backup after preparation completes, including when the retained database is
unreadable. Staging does not activate the backup or clear the failure. Status
and cancellation remain available while content is fenced. A Global failure
also leaves the dashboard status shell available, with an unavailable lesson
count represented as null. Configuration failures that prevent a safe restore
pass retain the installation-wide preparation fence.

**Merging missing rows back (`member_memory_merge.py`).** A restore to an older
backup drops the rows written after it; they survive in the `superseded-*` copy.
`kirocrew memory restore --store <member-store> --merge-from <path>` adds to the live
store only the rows that copy has and the live store lacks, without a restart.
`<path>` is a `memory.db` of the same store, such as the one inside a `superseded-*`
copy, not a backup bundle (a bundle goes through a whole-store restore). It must carry
this store's member identity and pass `PRAGMA integrity_check`; an empty `--merge-from`
is refused, and a pending restore refuses the merge. A source
row is skipped when the live store has a row (live or deleted) with its id or key, so
a row the owner deleted stays deleted; a keyless row (an episode) is also skipped when
a live keyless row has its exact text. A fact's text is its value, so two facts with
different keys and the same value are both kept. An added
row is copied as it was: every `memory_items` column the live table has (id, text,
value, source, `created_at`, `updated_at`, the carve facets), its
`memory_record_meta` row, its revisions (appended under new ids) and its
`memory_fts` row. A source vector is kept only when both databases record the same
`embedding_space_sig` and `embedding_rebuild_generation`; otherwise the row lands with
no vector and is queued for the repair sweep. A row that would break the
active-fact identity index is skipped and named. The merge runs on the live store's
own connection under `_db_lock` in one `BEGIN IMMEDIATE` transaction, so a concurrent
writer waits on SQLite's busy timeout instead of being overwritten. Without `--apply`
it is a dry run that takes the same path and rolls back.

If the entire member directory is missing, explicit owner restore may recover
it using exclusive configuration ownership plus the matching backup manifest.
The journal records whether a prior directory existed when restoration was
staged; only an explicitly missing original permits activation without a
preserved prior tree. An existing directory with a missing or mismatched database identity is refused. This recovery exception never relaxes ordinary memory reads.
Restore refusal responses retain the concrete reason (`restore_refused`), including
an already-pending restore, rather than labeling every refusal as corruption.
A damaged backup is a refusal too, not a failed restore: a V1 file SQLite cannot
read as a database and a member zip whose compressed entry fails to decompress
both raise `ValueError` before anything is displaced, so the dashboard answers 409
`restore_refused`. An I/O or locking error (`sqlite3.OperationalError`) is not
about the backup and still answers 500 `restore_failed`.

**Global V1 keeps its single-DB backup format. Restore activation is staged for
both versions so a live writer never loses its database or WAL.**

Both pending-restore journals use the shared `atomic_write` helper with
`restrict_to_owner=True`: a unique temporary file is restricted before any JSON
is written, then atomically replaces the journal. Permission failure publishes
no new restore intent and leaves any existing journal and live memory intact.

Memory is the only data here that cannot be rebuilt from another source: config can be
retyped and sessions replayed, but a superseded preference nobody remembers stating is
gone. Every active store gets a daily rotating hot copy: the default store first, then
declared named V1 stores and actively owned member V2 stores. The default store is
never left to a manual copy, because it is the one every install has and typically
the largest. The heartbeat schedules its
first pass at the first eligible tick after memory readiness, then uses its
existing daily tick cadence and per-store freshness checks. One tracked task
runs the serial copy pass in `maintenance_executor`; a tick never waits for a
whole archive and cannot start overlapping passes. Shutdown signals the worker
to stop before another store or pruning. An atomic copy already in progress
may finish before the worker exits.

**SQLite's online backup API, never a file copy**, and the difference is the whole
feature. The gateway holds the store open under WAL, so copying `memory.db` alone
captures a file whose committed tail lives in a `-wal` sibling that was not taken — and
the result *parses*, so nothing complains; it is simply missing recent writes. The backup
API walks a consistent snapshot with the writer still running and emits one
self-contained file with no WAL to pair.

- **Placement**: beside the store they came from, in a `backups/` directory, so a silo's
  backups inherit the fence that silo already sits behind and no new sensitive-path entry
  is needed. Files are owner-only.
- **Naming**: `<stem>.<UTC microsecond stamp>-<UUID>.db`; older
  `<stem>.<UTC second stamp>.db` names remain listable and restorable. A copy that is
  no longer the newest is kept as `<same name>.gz` (see **Disk reclaim** below) and
  lists, sorts, counts and restores under the same stamp. Retention
  orders both formats by their parsed stamp rather than mtime. A copied or restored
  file carries a new mtime while its name still says when its contents were taken.
  A file in the directory whose name carries no parseable stamp, such as an
  operator's `memory.pre-upgrade.db`, is not a backup to retention: `prune_backups`,
  the interval guard and `newest_backup` (restore's default choice) read
  `list_backups(..., stamped_only=True)`, so it is never deleted, never counted
  toward `keep` and never restored without `--from`. The store picker's
  `backup_count` and `newest_backup` (`GET /api/memory/stores`) read the same view,
  so such a file neither adds to the count nor hides the newest real backup. The interval guard measures
  from the newest backup stamped at or before the current time and logs a warning
  for any stamped after it (taken under a wrong clock): a future stamp neither keeps
  every pass skipping until the clock catches up, nor turns the guard off so that
  each restart copies and prunes the real history away. `prune_backups` reads the
  same view: a future-stamped copy is kept and takes no `keep` slot, so it can never
  evict the copy the pass just took.
- **Atomicity**: each call writes its own hidden UUID `.partial` and renames it, so an
  interrupted or concurrent run cannot delete another call's stage or leave a
  truncated file that looks like a backup. The stage is switched to
  `journal_mode=DELETE` before it is verified, so the published `.db` is a
  rollback-journal file: opening it creates no `-wal`/`-shm`, and the rename moves the
  whole backup. A call removes its stage's `-wal`/`-shm`/`-journal` siblings before the
  `.partial` itself.
- **Retention**: `memory.backup_keep` (default 7), clamped to at least 1. A retention
  policy that can empty the directory is a scheduled deletion, not retention.
  Before counting published backups, `prune_backups` on a V1 store also removes
  staging leftovers: a `.partial-wal`/`-shm`/`-journal` whose `.partial` is gone, and a
  `.partial` older than `STALE_STAGE_SECONDS` (6 hours) with its siblings, which is what
  a run killed before its cleanup leaves. A live stage is never that old: the age is
  read from the stage's mtime, which moves while the copy writes, and a copy finishes in
  seconds. Manual and pre-update backups skip `MIN_BACKUP_INTERVAL_HOURS`, so runs can
  be seconds apart; the age check does not depend on that spacing.
  Member V2 backup directories are not swept. A pruned backup's own `-wal`/`-shm`,
  which reading a WAL-header backup taken before rollback-journal publishing leaves
  behind, go with it.
  The loader preserves this value and `memory.backup_enabled` (default true)
  across reload/save, so disabling automatic backups or extending recovery
  retention survives a gateway restart. Automatic retention prunes only the
  backup directory of the store it just copied and never touches unreferenced retained stores.
  Manual dashboard backups use the same configured retention in their worker.
- **Enumeration**: the heartbeat and the `kirocrew memory backup` command share one
  helper that visits the default store, declared named V1 stores and actively owned
  V2 stores. The command passes `force=True`, like the dashboard's "back up now" and
  the pre-update copy, so an operator asking for a copy gets one; only the heartbeat
  keeps the interval guard. Its summary line prints all four counters, `skipped`
  included, so a pass that copied nothing says so rather than reading as three zeros.
  Neither uses a glob of `memory_stores/`: a glob
  would adopt an abandoned or restored directory the operator never declared and then
  copy it forever. Each resolved path is confirmed to belong to the store that asked for
  it, independently of strict binding resolution.
  Unreferenced retained files remain untouched. Routine maintenance excludes
  stores without their active canonical member binding. Restore requires the
  configured member/store identity; no retirement marker exists. A kept store is
  reattached only by creating a crewmate on it (see the adopt rule in the
  overview), after which it is an ordinary owned store again.
- **Fail soft per store**: one unreadable store must not prevent another eligible
  store's backup, so the loop counts failures instead of propagating them.
  Inside the agent sandbox `memory_stores` is read-only, so a member backup run there
  (`kirocrew memory backup`, the pre-update copy) is refused on its first write, and
  the seal stays. The loop logs that refusal as one warning line,
  `_sandboxed_backup_hint` (back up from the dashboard or your own terminal) plus the
  errno, decided from the refused write's path like `kirocrew config set`'s hint. The
  store-use lock does not tighten `.member-backups/<store>/` on a Linux read-only
  mount, so no errno traceback comes first there; macOS Seatbelt answers `EPERM`
  without one, and its tightening warning still precedes the hint. A named V1
  store's `backups/` sits in the same read-only leaf and still fails there with a
  traceback.
- **Disk reclaim (`memory_disk.py`)**: after its copies, the same heartbeat task runs
  `reclaim_all_stores` over the same stores, whether or not `memory.backup_enabled`
  is on. It deletes no row, tombstone, `memory_events` row or backup. Two things go:
  1. *Vectors of deleted rows.* `purge_tombstone_vectors` sets `embedding` to NULL on
     `is_deleted = 1` rows, through its own connection (as the CLI writes), in
     transactions of `PURGE_BATCH` (256) rows walked by rowid along the `is_deleted`
     index (`(kind, is_deleted)` on the crew lineage), so a pass reads each tombstone
     once and holds the write lock for milliseconds. The UPDATE re-tests
     `is_deleted = 1`, so a row restored mid-pass keeps its vector. `secure_delete` is
     on for that connection, so the freed pages are zeroed. A member store's use lock
     is held shared for the pass, as an opener holds it. The change-log triggers
     record each row. A store whose memory a provider replaces is skipped, like the
     other upkeep. Nothing reads a deleted row's vector: recall, dedup and the repair
     loop all filter `is_deleted = 0`.
  2. *Old V1 backups.* `compress_old_backups` gzips (level 6) every stamped V1 backup
     except the newest; a copy stamped after now is left alone, as retention leaves
     it. The gzip stream is written to a hidden `.partial`, read back and compared by
     SHA-256 with the original before it is renamed into place and the original is
     removed; the `.partial` is fsynced before the rename and the directory after it,
     so the original goes only once the `.gz` and its name are on disk. A copy that does
     not verify, or whose backup has a `-wal` beside it, is kept as it is. One stamp is
     one recovery point: when a stopped pass left both `<name>.db` and `<name>.db.gz`,
     `list_backups` shows only the `.db`, retention spends one slot on it and removes
     both files when it expires, and the next pass keeps the `.gz` once it verifies.
     Like the purge, compression skips a store whose memory a provider replaces. The
     newest copy stays a plain database for the update path and an operator's `sqlite3`. Member V2 snapshots are DEFLATE ZIPs already.
     `restore_from_backup` decodes a `.gz` source into a hidden `.partial` beside the
     backups, stages from it as from a plain copy, and removes it; a stream that does
     not decode is refused as an unreadable backup. A run killed mid-write leaves a
     `.partial` the stale-stage sweep removes.
  Measured on a synthetic Global V1 store (12,000 episodes and 3,000 facts with
  1024-d float32 vectors, 25% deleted; 71.3 MB file, seven daily backups, 499 MB):
  the first pass cleared 3,757 vectors and saved 74 MB of backups in 20.5 s; vectors
  compress to about 83% and the zeroed pages to nearly nothing, so a copy taken after
  the purge compresses to 63%.

**V1 restore is staged and recoverable.** `restore_from_backup` requires the
source's structural V1 lineage for Global. Named V1 also accepts the established
unowned crew-schema shape. Both refuse a `member_database` identity, empty
databases and unrelated SQLite files without publishing a restore journal or
changing current memory. It uses SQLite's online backup API to stage a
self-contained copy, switches the stage to `journal_mode=DELETE` so verifying it
leaves no `restore-*.db-wal`/`-shm` even from a WAL-header backup, verifies
integrity and the same source admission on that snapshot, and
publishes its checksum in `pending-v1-restore.json` in the store's backup
directory. Live memory stays at its original path and continues accepting writes
until shutdown. The same
startup barrier used by V2 activates V1 before opening memory: it preserves
the current database and any `-wal`/`-shm` together under
`memory.db.superseded.<unique-id>` and matching sidecar names, then installs the
stage. This preserves every acknowledged write before shutdown, including
uncheckpointed WAL commits and writes made after staging. A corrupt current
database is preserved byte-for-byte for recovery too.

The journal records each required original component before any move. Failed
installation rolls the originals back; an interrupted move or completed
installation whose journal remains is recoverable at the next startup.
After a complete rollback, retry refreshes the current main/WAL/SHM inventory
because a normal SQLite open can checkpoint and remove sidecars. It does this
only while the stage is intact and no original components remain displaced;
partial moves retain their recorded inventory and a missing prior main refuses
activation.
Activation failure fences the affected store, retaining the journal, stage and
prior data. The dashboard stays available and healthy stores become usable after
the preparation pass completes.
V1 uses the same pending/restart-required response, persisted status and
owner-only cancel action as V2. Cancellation is allowed before activation
starts and does not change current memory or the source backup. The CLI reports
staging and the required gateway restart for either version.
Cancelling an unreadable V1 journal accepts a canonical home-parent alias while
still refusing redirected database or journal leaves. Current database integrity
and the absence of displaced originals remain required before cancellation.

**Three surfaces, one set of primitives.** The heartbeat's own tick, the
`kirocrew memory backup` / `backups` / `restore` verbs, and the dashboard's
`POST /api/memory/backup`, `GET /api/memory/backups?store=` and
`POST /api/memory/restore` all call `back_up_all_stores` / `list_backups` /
`restore_from_backup` rather than reimplementing the copy, the retention order or the
integrity check. The dashboard surface adds exactly two rules of its own, both because
its caller is a browser: a backup is named, never pathed (a path discloses the
data-home and `memory_stores/` layout), and the name is resolved inside that store's
own `backups/` directory with the resolved path re-checked for containment, so a
caller-supplied filename cannot walk out of it. Which store each surface may address is
[the shared `?store=` rule](#which-store-a-dashboard-route-reads-store) on the
dashboard and `--store` on the CLI.

**Every applier that rewrites this install takes a copy first.**
`platform/wheel_apply.snapshot_memory_before_update`
calls `back_up_all_stores` with `force=True` (the retention interval is bypassed) and
`memory.backup_keep`. On a managed venv it is the shadow engine's last step before
promotion, for the gateway's automatic update, an approved in-app update and
`kirocrew update` alike; `kirocrew update`'s other updaters run it before they start.
The dashboard's Update only arms the update for the next start, and the boot-time
apply (`update_boot_apply.py`) runs it as a `kirocrew update` child, so that copy is
the CLI's. A copy that did not land refuses the update: the CLI exits 1, and the
gateway's unattended managed-venv apply treats `snapshot_failed` as an ordinary
failure, pushes the refusal onto the update progress feed without exiting the
gateway, and retries on its normal cadence. `test/test_update_memory_copy_placement.py`
pins the placement in each applier file.

`kirocrew memory backup` / `backups` / `restore` are dispatched **before** the vector
store is opened, and that ordering is the point: `store.init()` runs
`PRAGMA journal_mode=WAL`, which raises `file is not a database` on exactly the corrupt
file these verbs exist to recover. Opening first would make the recovery path unreachable
in the only situation it is for. `carve` dispatches ahead of it too, for the other reason a
verb can need to: it opens the store NAMED on the command line, and the shared open is
hardwired to the default store's path.

**A named store's path is admitted by `_admitted_store_path`, and every new call site
must take it.** The cause of silent recreation is `VectorMemoryStore.init`, which creates
whatever path it is handed, so a guard at one caller protects that caller alone. Any
component that opens a store by name — a future CLI verb, a route, a worker — is its own
recreation hole until it resolves through `_admitted_store_path(store, cfg, may_create=)`,
whose `may_create=False` is the read contract: a name whose database is absent raises
rather than bringing one into being. The must-exist check sits at the caller, not in the store open or the resolver, so a
caller that forgets it does not get the guarantee.

### V1 fading: three independent decay mechanisms

These mechanisms apply only to V1. V2 retains full history and episodic content
without age-based downranking or automatic capacity eviction.

Three unrelated mechanisms keep stale memory out of the V1 context budget. They do
not coordinate, so reason about them separately:

1. **History decay (time tiers)**: `memory.py` `read_recent_history()`, table
   above. Cheap, deterministic, no scoring.
2. **Episodic decay (exponential, at query time)**: the score formula above.
   At the default rate, `exp(-0.03 × days_old)` halves at ~23 days and reaches
   ~10% at ~77 days; a per-tag rate from `memory.decay_rates` shifts that curve
   per memory (0 = never ages out of retrieval ranking, 1 = out of retrieval
   within about a day — ranking only: cap eviction below still applies);
   `(0.7 + 0.3 × importance)` scales the whole score by importance, so a
   high-importance entry decays from a higher starting point rather than more
   slowly. Ranking and filtering are two separate stages in two separate
   functions, in that order: `search_episodic()` ranks by decay-adjusted score
   and returns everything (the dashboard and API want unfiltered results), then
   `get_episodic_context()` drops anything whose RAW `cosine_sim` is below the
   relevance threshold. A 30-day-old entry with importance 0.8 and cosine 0.9
   scores `0.9 × 0.94 × 0.407 ≈ 0.34`, so it likely loses its top-8 slot to
   newer matches; an entry at cosine 0.4 can hold a slot on score yet still be
   dropped at injection time by the threshold.
3. **Cap eviction**: `_enforce_episodic_cap()`, above. Independent of age
   except as a tiebreak.

#### Strength on the memory page (`memory_decay.py`)

The memory page shows mechanism 2 per experience. A V1 experience's
**strength** is `episodic_search.recall_weight`: `recall_score` at a cosine of
1, so `(0.7 + 0.3 × importance) × exp(-rate × days_old)`. `recall_score` is the
one place the formula lives; the FAISS rung, the vectorised scoring set and
`episodic_candidate` all call it. `test_memory_decay.py` pins the shown strength equal to the
score recall returns for an exact match, on both the vectorised and the stdlib
path.

- **Fade line** `fade_line()` = `recall_score(minimum V1 gate, 0, 0, 0)` = 0.2625:
  the minimum comes from all four admission constants in `episodic_search`
  (short/long text, plain/instructed query). This is the score of a memory
  written today at importance 0 that just clears the lowest gate. Below it,
  even an exact match ranks under every new memory that clears its own gate.
  The row is still stored and still admitted on a close match.
- **Bands** (the `strength` facet, V1 experiences only): `faded` under the line,
  `fading` when it crosses within `SOON_DAYS` = 7, else `strong`. A rate-0 tag
  never crosses. At the default rate an importance-0.5 row crosses on day 40.
- **What moves it**: importance, the tag rate (`decay_rate_for` →
  `decay_rule_for`, which also names the tag that set it) and age. A recall
  stamps `last_accessed_at` and an edit changes the text; neither enters the
  score, and the page says so. Lessons never fade, so the global page's detail
  panel offers **Save as lesson**, which opens New memory on a lesson with the
  text typed in.
- **Wire**: `GET /api/memory/records` adds `decay` (`strength`, `start`, `rate`,
  `rate_tag`, `days_old`, `days_to_line`, `state`) to each V1 experience, after
  its revision hash, so the hash does not move with the day; a `strength` sort
  and facet; and, with `facets=1` on a V1 store, the store's
  `decay` (`fade_line`, `importance`, `start`, and `rates`, each with its
  `days_to_line` from `memory_decay.days_to_line`). The page shows these
  numbers and works none of them out itself. A cached summary keeps the terms
  its strength comes from (`memory_decay.summary_terms`), and every listing
  recomputes strength and band from them (`memory_decay.refresh`), so a row
  that ages past the line moves band with no write; the facet-count cache keys
  on the bands' digest, and the summary cache on the fade rates, so a reloaded
  `memory.decay_rates` is a miss. V2 stores send none of it: they do not decay.

### In-Process Embedder (`embeddings.py`)

`embeddings.py` is a mirror facade (`kiro_crew._facade_mirror`) over sibling owner
modules: every name below still reads and patches as `embeddings.<name>`, and every owner
logs to the `kiro_crew.embeddings` logger. New work goes to the owner of its
responsibility:

| Owner | Owns |
|---|---|
| `embeddings_settings.py` | the model, runtime and download constants, the `PRIORITY_*` classes and `EmbeddingWork`, and the `memory` knobs for idle eviction, thread counts and the bulk duty cycle |
| `embeddings_native.py` | loading the vendored runtime: the platform library directory, the CPU-feature and MSVC-runtime checks, the library-path seam, `verify_vendored_libs` and `_load_llama_class` |
| `embeddings_gguf.py` | the GGUF metadata read and the context policy a model is loaded with |
| `embeddings_model.py` | the bundled model path, the custom model's validation, identity and background verification, and `model_file_present` |
| `embeddings_llama.py` | `EmbeddingBackend` and `LlamaCppEmbedder`, with their native-memory and timing helpers |
| `embeddings_ollama.py` | `OllamaHttpEmbedder`, the `memory.ollama_*` settings it is built from (`resolve_ollama_settings`) and their URL rules |
| `embeddings_child.py` | `ChildLlama`, the loaded model in a child process behind the `Llama` calls the embedder uses, and the child's entry point |
| `consolidation_write_child.py` | the history-consolidation write child: `WriteChild`, the gateway's handle on it, and the child's entry point |
| `consolidation_write_offload.py` | `write_structured_memory` and `save_lessons`, which run a pass's vector writes in the child or in the gateway |
| `recall_pool.py` | the recall pool: `RecallPool`, the gateway's handle on the recall children, `offload`, the hook `VectorMemoryStore`'s three context reads call, and the child's entry point |
| `embeddings_shared.py` | the shared embedder (`get_shared_embedder`, `install_shared_embedder`, `register_embedding_backend`), the embedding-space signature, reconcile and align, and the sync embed cache |
| `embeddings_download.py` | `ModelDownloadManager`, its process singleton and the background download task |

By default embeddings run in-process via the vendored llama-cpp-python 0.3.34 runtime (`kiro_crew/_vendor/llama_cpp`) — no external server, no HTTP hop, no runtime pip install. The one HTTP embedding path is the opt-in Ollama server backend; its URL validation is described under *Ollama server backend*.

- `LlamaCppEmbedder.embed(text)` / `embed_batch(texts)` → returns 1024-dim vectors or `None` on any failure (graceful degradation)
- **The raw `memory` knobs follow the overlay**: the embedder reads its `memory.*` settings raw (`embeddings_settings._read_memory_config`), off the config dataclass graph, and reads `config.local.json` over `config.json` through `read_merged_config_files`, which merges the whole documents with the loader's nested merge, so a knob set only in the overlay is the one the embedder runs with, as Settings reports it. An absent or unreadable file contributes nothing.
- **Background model load, bounded cold-load wait**: the GGUF load runs on a background daemon thread (`_kick_background_load()`, thread name `kc-embed-load`). On an event-loop thread, and for `PRIORITY_BULK` work anywhere, `embed()`/`embed_batch()` NEVER block on the load: when the model isn't in memory the call kicks the load and returns `None` immediately, and the caller degrades to keyword search. A normal or interactive embed off the event loop (`_caller_may_wait_for_load()`) waits for the load it kicked (`_wait_for_cold_load()`), bounded by `_COLD_LOAD_WAIT_SECS` (30 s) and by the caller's own `embedding_work` deadline, then returns `None` if the model is still not there; nothing waits when no load is running (missing file, failed load in cooldown). This covers every default-priority caller off the loop, including sync memory writes through `make_sync_embed_fn()`: such a caller already blocks for the inference itself, and waiting once for the load is what keeps an idle unload from silently storing a row without a vector. The gateway/dashboard event loop is never stalled by embedding work. `wait_ready(timeout)` exists for sync contexts (tests, one-shot CLI flows) that legitimately want to block — never call it from an event-loop thread
- **Weight repacking is an opt-out (`memory.embedding_weight_repack`, default `true`)**: llama.cpp's CPU backend keeps a repacked, anonymous copy of the weights beside the mmap'd file (`CPU_REPACK model buffer size = 446.25 MiB` for the shipped model, against `CPU_Mapped 600.68 MiB`, which is clean and file-backed). `embedding_weight_repack()` reads the raw `memory` section once per load and only an explicit `false` passes `use_extra_bufts=False` to the vendored `Llama` (a `kiro_crew DIVERGENCE FROM UPSTREAM` listed in `_vendor/README.md`, inert at its `None` default), so the default constructor call is unchanged and stored vectors stay byte-identical. Measured on macos_arm64 with the shipped model and four threads, repack on against off: footprint after a long input 1.6 GB against 1.2 GB, a 534-token embed 0.89 s against 1.09 s, a 9-token query 21 ms against 28 ms; cosine against repacked vectors 0.999559 to 0.999853 over inputs of 9 to 561 tokens, on every platform because Linux's `libggml-cpu` repacks too. That vector movement and the slower bulk embed are why turning it off is the operator's choice, never the default. `test/test_embeddings_weight_repack.py` pins the reader, the call site and the vendored parameter.
- **Idle unload**: once loaded, a daemon evictor (`kc-embed-evict`) unloads the model after `memory.embedding_idle_evict_secs` (default `"auto"`: 600 s on a `small_memory_host()`, physical memory of 16 GiB or less, read once per process through `platform_compat.host_total_mib`, and 3600 s elsewhere; any stored number of seconds is the operator's and is kept, 3600 included; `0` never unloads) with no embed and nothing queued or running (`evict_if_idle()`), freeing ~1 GB (GGUF mapping ~600 MB plus context ~400 MB) and trimming the native heap; the next embed reloads it. It also refuses while any call is inside `embed_batch()` (`_inflight`: a build or recall waiting on its vector, or on a load it kicked) and while a background sweep is pausing between two texts (`_bulk_ready_at` ahead of now). A reload must map the same file the backend first published (`_published_stamp`: device, inode, size, mtime, ctime); a file changed in place is refused with one ERROR and the load is marked failed, because `model_id` was fixed when the backend was built. `can_load_on_demand()` reports a not-in-memory model as loadable (file present, not protected, no failed load since the last `close()`), which is what lets the knowledge availability check answer yes without starting a load. `InProcessEmbedder.model_resident_async()` is a pure `is_ready()` check: the knowledge watcher's bulk self-heal asks it every pass and must never bring an unloaded model back. Memory preparation calls `prefetch()` at startup so the first recall does not pay the load on its own path. On a small machine `warm_embedder_for_person()` (`embeddings_shared`) calls the backend's `keep_warm()` (restart a loaded model's idle clock, or start the load; never blocks, never builds an embedder) from the dashboard focus frame (`ws._handle_slot_focused`), the dashboard chat send, and channel admission (`messaging.dispatch_admission`: a person's routed message, `human_input` with a route, never a monitor completion), so a new conversation's session-start build finds the model loaded; elsewhere it calls the backend's `wake()` (below)
- **Idle rest**: the same evictor rests a loaded model after `_IDLE_REST_SECS` (120 s) with no embed, under the same refusals as `evict_if_idle()` and holding the inference lock (`embeddings_rest.rest_if_idle`): the model's read-only GGUF mappings get `madvise(MADV_DONTNEED)` (Linux; `/proc/self/maps` names them), so the ~600 MB of weight pages leave the process while the model, its context and the mapping stay. `wake()` (`wake_embedder`) maps them back on a `kc-wake-embed-pages` daemon thread with `MADV_POPULATE_READ` (`MADV_WILLNEED` on a kernel without it); every `embed_batch()` entry and every `warm_embedder_for_person()` calls it, and it never blocks. A child-process model gets `op: rest` / `op: wake` lines and does the same in the child. Only clean, read-only file pages are advised, which the kernel may drop and re-read at any time, so vectors are unchanged. A model that maps no file pages here (another platform, a test fake) is never rested again (`_rest_unsupported`). The idle unload above is unchanged
- **A person's embed stops a background text inside the model** (`embeddings_preempt.py`): a started native call cannot be stopped from Python, but llama.cpp's CPU backend calls an abort callback between the graph nodes of a decode and ends it with status 2. `install_preempt_flag()` installs one on every in-process vendored model at load (not on a child-process model or a fake): the C runtime's `strlen` (`platform_compat.c_strlen_address()`) over a two-byte buffer, so the callback never takes the interpreter lock. While a `PRIORITY_BULK` text is inside the model, `_infer_bulk_text()` records it as `_preemptible`; `_submit_infer()` arms the flag when it queues a `PRIORITY_INTERACTIVE` job (a prompt build, a recall, a search a person waits on), `promote_pending()` arms it when a person joins a queued bulk text, and so does the start of a bulk text when one is already queued. The decode stops at its next node, the binding raises, the worker runs the waiting jobs (`_serve_waiting()`), and the text starts over. llama.cpp removes the cache cells the stopped decode wrote and `Llama.embed` clears the cache before every input, so the new start returns the vector an uninterrupted call returns, byte for byte (checked on the shipped model over texts of 571 to 6,864 characters). A text that was stopped starts over on the interactive thread count (`_retry_class()`; the thread count does not change the vector); after `_MAX_BULK_PREEMPTS` (3) stops it runs to its end, so a steady stream of people's embeds cannot starve background work. `promote_pending()` disarms a text a person joined, and a `RuntimeError` that nobody asked for still fails the job. Normal-priority work never stops a bulk text. Measured on a 32-core Linux host: a prompt build that met a 500, 2,000 or 6,000-character background text took 1,509 to 1,628 ms, 5,064 to 5,073 ms (the 5 s deadline, vectors lost) and 5,064 to 5,072 ms before, and 141 to 150 ms after; the stop itself takes 0.4 to 12 ms, at most one graph node (182 ms once, a whole output matmul on one thread)
- The underlying `Llama` object is NOT thread-safe — inference on a loaded model is serialized behind a lock (tens of ms per short text)
- **A bulk batch yields between its texts** (`_run_bulk_yielding()`): a `PRIORITY_BULK` job of several texts runs one text at a time on `kc-embed-infer`, and before each later text it runs every queued interactive or normal job first (`_serve_waiting()`). Each text can also be stopped by a person's embed as above. Each text is embedded to completion once, the result keeps input order, and bulk pacing counts the batch's own model time, stopped attempts included. The lock is released between texts and between a stopped text and its new start, so each attempt re-checks the published model: a `close()` or idle unload in that gap fails the batch (`None`; its rows stay pending for the next sweep)
- **The model can run in a child process** (`memory.embedding_child_process`, default `false`, which keeps the in-process model; `true` takes effect at the next load). The default stays off because a `ChildLlama` has no abort callback (`install_preempt_flag` returns None for it), so a person's embed cannot stop a running bulk text. A child that cannot start or load is not a lost model: `_construct_llama` re-runs the protected-path and file-stamp checks, then logs a warning and builds the same model in the gateway; a path or file that fails them is refused, not opened here. The loader builds a `ChildLlama` (`embeddings_child.py`) instead of the vendored `Llama`: `python -m kiro_crew.embeddings_child` loads the same file with the same constructor arguments, applies the same KV-clear and bounded-decode installs, re-checks the file stamp, and answers `create_embedding` over its own stdin/stdout pipes as newline-delimited JSON (no socket, no port; the protocol uses a private copy of stdout and fd 1 is pointed at stderr, so native output cannot corrupt it). Floats cross as JSON `repr`, which round-trips exactly, so vectors are bit-identical to the in-process path. Everything else stays in the gateway: the priority queue, `kc-embed-infer` (which now waits on the pipe), bulk pacing, thread-class programming (forwarded as an `op: threads` line and re-applied on respawn) and idle eviction (which stops the child). The child runs at `_CHILD_NICE` (10) on POSIX and below-normal priority on Windows, for interactive and bulk work alike, and opens no console window. A caller's `EmbeddingWork` deadline ends its wait during inference too (the child's late answer is dropped); the request the child is running that goes unanswered for `_CHILD_CALL_BASE_SECS` (60 s) plus `_CHILD_CALL_SECS_PER_TEXT` (30 s) per text, counted from the child's last answer, kills the child, and every waiting caller checks it, including for a request whose own caller already gave up, so interactive-only traffic still recovers a wedged child. All writes to the child go through one writer thread per child, so neither a caller nor shutdown ever blocks on a full pipe. A dead child fails its waiters (`embed_batch` returns `None`, the keyword-search path) and is respawned in the background after 1, 2, 4 ... up to 300 s; the backoff resets only after a child has stayed up `_CHILD_STABLE_SECS` (60 s) and answered an embed. While it is down embeds fail at once. The child is started with `python -P`, so the gateway's working directory is never on its import path. A respawn must report the same width and see the same file stamp. A stop asks the child to exit and waits `_CHILD_STOP_WAIT_SECS` (5 s) before it kills it: a child still running then logs one WARNING with the budget and the seconds waited, a stop that took over `_CHILD_SLOW_STOP_SECS` (1 s) logs one INFO, and a quicker one logs nothing. The child exits on EOF from stdin, which the parent's death delivers, and when its parent is gone (a changed parent pid on POSIX, `pid_exists` false on Windows). Only the vendored class is moved: an injected class (a test fake, another backend) cannot be re-imported in another interpreter and runs in-process
- **Consolidation's vector writes can run in a child process** (`memory.consolidation_write_child_process`, default `false`, which keeps them in the gateway; `true` takes effect at the next pass). `consolidation_write_offload.py` wraps `HistoryConsolidator._write_structured_memory` and the vector branch of `_save_lessons`: with the switch on and a V1 `VectorMemoryStore` over a database file, the job goes to `python -m kiro_crew.consolidation_write_child` (`consolidation_write_child.py`), a lower-priority interpreter that opens its own `VectorMemoryStore` on the same `memory.db` and its own `ConversationLog`, and runs those same methods. The child takes the same publication hold per write (transcript lock, lease token re-read under it, the persistence switches before the run's first commit) and reports the run's committed latch back. Embeddings stay in the gateway: the child sends each text over its pipe and the gateway answers from the store's own embedder with the embedding-space token. A child that cannot start, crashes, or runs past its 600 s deadline is killed and the gateway runs the job itself (1..300 s exponential backoff before the next spawn), so no write is lost; the child stops after 900 s idle. Only the vector writes move: the Markdown files, history entry, lease, marker, and the member-store `apply_consolidation` path stay in the gateway.
- **Turn-context recall can run in child processes** (`memory.recall_pool_processes`, default `0`, which keeps the reads in the gateway; `1` to `8` takes effect within a second). `VectorMemoryStore.get_semantic_context`, `get_episodic_context` and `get_lessons_context` call `recall_pool.offload` first: with the switch on and a real V1 `VectorMemoryStore` over a database file, the read goes to one of that many `python -P -m kiro_crew.recall_pool` children (`recall_pool.py`), each of which opens its own `VectorMemoryStore` on the same `memory.db`, keeps its own resident scoring sets, and runs the same method on plain data (query text, the optional query vector, the caps), returning the rendered text. Nothing is re-implemented. The query embedding stays in the gateway (the child asks over its pipe and the gateway answers from its own embedder, with the embedding-space token); the `last_accessed_at` touch of an episodic hit is reported back, buffered, and written by the gateway through its debounce at most every 5 minutes (each write is a commit that makes every child rebuild its sets), so a child never commits; a kept child store re-applies `memory.*` only when it changed, since `reconfigure` drops the resident episodic set; the lessons read checks its query vector against the embedding space in the gateway first, so a stale vector is dropped there with the in-process outcome; the child runs each read under its own `context_omissions` and `injection_receipts` collectors and returns what they hold, which the gateway replays into the turn's collectors (a record the read made replaces the earlier one, one it cleared is cleared). A child's resident sets are valid for one in-process generation and one SQLite `data_version`, so a commit by any other connection makes each child rebuild on its next read (reads still see every committed write). A child that cannot start, has less than `memory.recall_pool_worker_max_mb` free on the host, crashes, runs past 120 s or reports an error is killed and the caller runs the same read in the gateway (1..300 s exponential backoff before the next spawn); a child whose resident memory passes `memory.recall_pool_worker_max_mb` after a read exits and the next read starts a fresh one; children stop after 900 s idle and exit with the gateway. A private member store (V2) and anything that is not a real `VectorMemoryStore` keep reading in the gateway. Episodic reads in a child use the numpy scoring tier, not a FAISS view.
- `get_shared_embedder()` — process-wide singleton (~700MB RSS when loaded), shared by vector memory AND the knowledge library; `close()` unloads the model to free RSS
- **Metadata-sized llama.cpp context and bounded scratch memory**: before constructing the native context, a custom GGUF reads `general.architecture`, `<architecture>.attention.causal` and `<architecture>.context_length` from its KV header. The file's `<architecture>.pooling_type` key is read too (`gguf_declared_pooling`), and a custom model records it in its identity when it is first recorded (see *Custom model pooling* below). Pooling is still passed explicitly from the model's id (`model_pooling_type`), and a model whose id names none — the bundled model, and a custom model recorded before the key was read — keeps last-token pooling, the pooling every earlier release produced, so this metadata never changes vectors already stored. Measured with the vendored runtime on two BERT-family f16 GGUFs (`all-MiniLM-L6-v2`, trained for mean pooling, and `bge-small-en-v1.5`, trained for cls pooling): under last-token pooling two paraphrase pairs scored cosine 0.745 and 0.791 against 0.112 for an unrelated pair (MiniLM) and 0.765 and 0.787 against 0.382 (bge), the same ordering mean pooling gave (0.638 and 0.612 against 0.005; 0.752 and 0.793 against 0.328), and over twelve sentences from six paraphrase pairs each sentence's nearest neighbour was its paraphrase 12/12 times under both poolings on both models. A model is non-causal when its GGUF declares `<architecture>.attention.causal = false` (the boolean llama.cpp reads into `hparams.causal_attn` for every architecture, `llama-embed` included; absent, the runtime defaults to causal) or when its architecture is one the vendored llama.cpp runs without a KV cache (`_ENCODER_ARCHITECTURES`, a verbatim mirror of the `res = nullptr` cases of `llama_model::create_memory` plus `t5encoder`). That mirror is checked mechanically: `test/test_encoder_architecture_mirror.py` opens every vendored `libllama` binary and requires each listed name as a NUL-terminated string, so a runtime bump that removes or renames a cache-less architecture fails the test unless the name is the suffix of another listed name (`bert` inside `modern-bert`: GNU ld tail-merges such strings, so only the terminating NUL can be required and the longer name still satisfies the check); an architecture the bump adds is invisible to it, so the bump procedure in `_vendor/README.md` re-reads the `res = nullptr` cases by hand and confirms suffix names there. The accepted context and logical batch remain 2,048 tokens for every decoder model, which under last-token pooling also retains a physical decode micro-batch (`n_ubatch`) of 128; non-causal models use one physical micro-batch the size of their whole context because llama.cpp aborts when their token count exceeds `n_ubatch` — cache-less architectures in `encode()` (`encoder requires n_ubatch >= n_tokens`) and declared-non-causal cached models in `decode()` (`non-causal attention requires n_ubatch >= n_tokens`). So does any model running mean or CLS pooling, whatever its causality: llama.cpp pools each micro-batch on its own and overwrites the sequence's embedding with each result, so a longer input would be stored as its last micro-batch's mean, or that micro-batch's first token, without any error. The token last-token pooling reads is always in the last micro-batch, so that pooling survives the split: with the vendored runtime, four compute threads and a 2,048/2,048 window, the shipped Qwen3-Embedding-0.6B Q8_0 file loaded under each pooling gave one 1,191-token input a cosine of 1.000000 between `n_ubatch` 512 and 2,048 under last-token pooling, 0.983715 under mean and 0.228116 under CLS. The bounded micro-batch (512 when these figures were taken) is kept for custom last-token decoders on measurement, and it is the only reason the cache-less architecture set exists (giving every custom file `n_ubatch = n_batch` would need no list): with the vendored runtime, four compute threads and a 2,048/2,048 window, the shipped Qwen3-Embedding-0.6B Q8_0 file standing in for a custom decoder, one 5,000-character embedding (936 tokens) took the process's peak resident memory (Linux `VmHWM`) from 1,826 MiB at `n_ubatch` 512 to 2,098 MiB at 2,048, 272 MiB more (two runs each, within 0.5 MiB), and an input filling the whole 2,048-token batch took it from 2,493 MiB to 3,502 MiB, 1,009 MiB more; constructing the context alone showed no difference (0.2 MiB) because the reserved compute arena is not resident until the first graph runs. The same comparison on the `gpt2` Q8_0 file cost 37 MiB at 2,048/2,048 (655 tokens) and 98 MiB between `n_ubatch` 512 and 1,024 at its clamped 1,024 window (935 tokens). That cost, paid by every process holding a custom last-token decoder embedder, outweighs maintaining the mirrored list, which the binary pin and the bump procedure keep honest; a custom decoder pays it only when it runs mean or CLS pooling, whose vectors are wrong without the single micro-batch. For every custom GGUF the context and logical batch are additionally clamped to the trained position count the file declares in `<architecture>.context_length` (llama.cpp's `n_ctx_train`): a model with learned absolute positions — encoder families, but causal `gpt2` and `starcoder` as well — indexes a position table of that many rows, and a token past it aborts the process in ggml's `get_rows` (`GGML_ASSERT(i01 >= 0 && i01 < ne01)`) whatever the model's causality, so `n_ctx` and `n_batch` are set to `min(2048, context_length)` (2,048 when the key is absent), the `n_ubatch` of a non-causal model, or of one running mean or CLS pooling, equals that count and a last-token decoder's stays 128 bounded by it, and a longer input is truncated to its first `n_batch` tokens by the vendored binding's `create_embedding()` → `embed(truncate=True)` path, a default `test_vendored_embed_truncates_to_the_logical_batch_by_default` pins. The truncation is stated as one WARNING when the model loads, naming the file and the count, never per embed call; a GGUF whose KV header cannot be read is loaded with the decoder sizes after one WARNING naming the file. Because the header is read before the native constructor opens the same path again, the loader stamps the file (device, inode, size, mtime, ctime) before the header read and re-checks the stamp once the constructor returns: a file replaced in between is closed unpublished after one WARNING and the load is retried after the failure cooldown, so a context sized from a previous header never serves. Measured with the vendored runtime on a 5,000-character input: `bge-small-en-v1.5` (`bert`, `context_length` 512, 895 tokens) aborted with that assertion at a 2,048/2,048/2,048 sizing and returns a 384-dimensional vector at 512/512/512; `gpt2` Q8_0 (causal, `context_length` 1,024) aborted with the same assertion at 2,048/2,048/512 and returns a 768-dimensional vector at 1,024/1,024/512; `nomic-embed-text-v1.5` Q2_K (`nomic-bert`, `context_length` 2,048) keeps 2,048/2,048/2,048 and its 768-dimensional vector. The shipped Qwen model declares 32,768 positions, so it keeps 2,048/2,048/128 and produces byte-identical vectors: a 6,000-character input gave the same 1,024-dimensional vectors at a 512 and a 2,048 micro-batch (`cosine=1.0`, max absolute difference `0.0`) while 512 reduced Linux peak/resident RSS by approximately 419 MiB for that pass. 256 against 512, with the vendored runtime on linux_x86_64 CPU and the production thread count: 23 inputs of 2 to 3,519 tokens (short queries, transcript and spec chunks, Python and TypeScript, Chinese, Japanese and Korean, mixed text, inputs past the 6,000-character clip), each embedded alone and packed eight to a call, gave byte-identical vectors in all three runs per value, and 256 ended at 667 MiB of anonymous memory against 984 MiB after the longest input, at the same latency (short-query median 67 ms against 67 ms, inputs over 512 tokens 9.7 s against 10.1 s on a loaded host). 128 against 256, on the same runtime with four compute threads, the same 23 inputs, alone and packed eight to a call over three runs, gave byte-identical vectors (one sha256 over every vector), and the process held 83 MiB less after the longest input (the compute arena and the output buffer each halve) at no more CPU time. The proof covers that runtime only; a GPU backend picks kernels by micro-batch shape and was not measured. Do not lower `n_ctx` or `n_batch` below the policy-selected window as a memory shortcut: either would reduce the semantic input the model can accept.
- **llama.cpp's output buffer is bounded to one micro-batch (bounded decode)**: in embedding mode the vendored llama.cpp makes every token of a batch an output (`output_all = cparams.embeddings` in `llama_context::decode`) and its `output_reserve` sizes one native buffer to `n_vocab + n_embd` floats per output — `has_logits` is unconditionally true, and the Qwen3 graph builds and extracts the lm_head logits even though last-token pooling never reads them. That buffer grows to the largest batch ever decoded and is never shrunk (upstream `TODO: also consider shrinking the buffer`): 610,772 bytes per token for the shipped model (vocabulary 151,669, width 1,024), 1.19 GB after one 2,048-token input, held until the model unloads. A gateway that ran four days on a 16-core Linux host held a 1,102.6 MiB one (1,893 tokens) in a 2.4 GB anonymous footprint. After the constructor returns, `_install_bounded_decode` sets `kiro_crew_max_decode_tokens = n_ubatch` on the `Llama` (128 for the shipped model), and the vendored `Llama.embed` (a `kiro_crew DIVERGENCE FROM UPSTREAM` listed in `_vendor/README.md`) decodes a packed batch longer than that as consecutive slices of at most that many tokens, reading each sequence's vector right after the slice that holds its last token (llama.cpp clears its pooled outputs at every decode). The bound is `n_ubatch` and nothing smaller because a unified-cache decode (the vendored constructor sets `kv_unified` in embedding mode, so there is one stream) splits a batch into consecutive `n_ubatch` slices in batch order (`split_simple` in `llama_kv_cache::init_batch`): each bounded call is exactly one of the micro-batches the single call runs — the same tokens, positions and cache contents in the same order — so every backend runs the same kernels on the same inputs and the vectors are byte-identical by construction rather than by a measurement on one platform; a smaller bound would leave the 128 rows reserved at load but change the micro-batch shapes, and with them the kernels a GPU backend may pick. The buffer therefore holds at most `n_ubatch` rows (75 MiB for the shipped model) instead of the longest batch. Before any decode, the constructor reserves the buffer for `n_seq_max` outputs, and the vendored binding sets `n_seq_max = min(n_batch, 256)` for an embedding context: 149.11 MiB for the shipped model. The embedder passes `n_seq_max = _MAX_EMBED_BATCH_TEXTS` (8, the most texts one call carries, through a `kiro_crew DIVERGENCE FROM UPSTREAM` keyword), so that first reservation is 4.66 MiB and the buffer grows only when a decode needs more rows; a call of at most 8 texts packs into the same decodes as before. The bound is set only for a context that decodes causally through a KV cache — its `memory` handle exists, its runtime metadata names an architecture outside `_ENCODER_ARCHITECTURES`, and `<architecture>.attention.causal` is absent or `true` — because the cache carries every earlier slice, and `Llama.embed` itself slices only under last-token pooling. A cache-less encoder or a declared-non-causal model needs every token in one micro-batch. For a header `_model_context_policy` can read, that is already settled: such a file gets `n_ubatch == n_batch`, which no batch can exceed. The runtime check is what covers a header the policy's bounded parser refuses while llama.cpp loads it (more than `_GGUF_MAX_METADATA_ITEMS` entries, an array over `_GGUF_MAX_ARRAY_ITEMS`, a captured string over `_GGUF_MAX_DECODED_STRING_BYTES`): the policy sizes that file as a decoder whatever the model is, so a bound taken from its sizes alone would slice a non-causal model's input. Today such a file aborts on a batch over 128 tokens; slicing would turn the abort into wrong vectors. A context whose metadata cannot be read keeps the single decode. A batch within the bound, an unset bound, and MEAN, CLS or NONE pooling all run upstream's single decode. Measured on the shipped model with four threads on linux_x86_64, at the 512 micro-batch of the time: vectors are byte-identical to the single decode (0 of 62 over a fixed corpus of 3 to 1,408 tokens per text including multi-text packs, and 0 of 104 over a randomized corpus of 24 packs holding 1 to 14 texts of 4 to 1,495 tokens, 27 texts and 16 packs longer than the bound); after that corpus anonymous memory ended at 974 MiB against 1,618 MiB and peak resident memory (`VmHWM`) at 1,601 MiB against 2,245 MiB, the output buffer stopping at 298.23 MiB against 943.62 MiB. The logits are still computed per token: llama.cpp offers no switch that drops the lm_head in embedding mode. `test/test_embed_bounded_decode.py` pins which contexts get the bound (including, in `TestGateAgainstThePolicy`, that a readable non-causal header is never sliced and that an unreadable one keeps a non-causal model whole only through the runtime check), runs the shipped `Llama.embed` against a fake causal runtime (including that a bound of `n_ubatch` decodes exactly `split_simple`'s slices), and its `TestRealModel` compares vectors byte for byte and bounds the memory growth when `KIROCREW_TEST_EMBED_MODEL` names a GGUF file. CI has no model, so the real-model proof is pinned to the runtime it ran on: `test_the_byte_identity_proof_covers_the_vendored_runtime` hashes the vendor-manifest digests of every native llama.cpp library and of the three binding files the embed path runs (`llama.py`, `_internals.py`, `llama_cpp.py`) together with `_GGUF_SHA256`, and fails on any vendored bump or model change until `TestRealModel` passes again and `_PROVEN_RUNTIME_DIGEST` is updated (step 3 of the bump procedure in `_vendor/README.md`).
- **The last-token micro-batch stays below ggml's BLAS threshold where that backend exists**: the macOS vendored libs register a `BLAS` device (`libggml-blas`, linked against Accelerate; Linux and Windows ship none). ggml hands it a mat-mul only when every dimension is at least 32, and for a quantized weight it first dequantizes the whole matrix to float32 into a work buffer that grows to the largest matrix seen and is held until the context is freed. Because the lm_head still runs per token (previous item), the first decode of 32 or more tokens leaves an `n_vocab * n_embd * 4`-byte buffer behind: 592.5 MiB for the shipped model. `kiro_crew.embeddings_blas.blas_safe_ubatch` therefore lowers a bounded micro-batch (`n_ubatch < n_batch`) to 31 when `runtime_has_blas_backend` finds a `BLAS` entry in ggml's device registry; a context that needs every token in one micro-batch (`n_ubatch == n_batch`: non-causal files, mean or CLS pooling) keeps it, so does a file whose header the bounded parser refuses (the decoder fallback may hide a non-causal model, which would then abort past 31 tokens instead of 128), and the probe runs only for the vendored `Llama` class, so a fake or another backend sees the policy unchanged. On a runtime without BLAS nothing changes, so the byte-identity proofs above (measured on linux_x86_64) still hold there. On macOS the vectors move from the BLAS float32 kernels to the CPU kernels that inputs under 32 tokens, most search queries, already used: measured on macos_arm64 with the shipped model and four threads, four inputs of 9, 534, 134 and 561 tokens gave cosine 1.0, 0.999835, 0.999816 and 0.999759 against the 128-token micro-batch, the process footprint after them fell from 1.6 GB to 977 MB (MALLOC_LARGE 602 MiB to under 8 MiB), a 534-token embed took 1.23 s against 1.03 s (median of three alternating runs) and a short query 22 ms against 22 ms. `embed_signature` is unchanged on purpose: at those cosines the measured retrieval ranking did not change, so no re-embed is triggered. `test/test_embeddings_blas.py` pins the rule, the probe and the call site.
- Per-platform native libs live in `_vendor/llama_cpp_libs/{linux_x86_64,linux_aarch64,linux_aarch64_dotprod,macos_arm64,macos_x86_64,win_amd64}`, selected at import time via `LLAMA_CPP_LIB_PATH` (upstream-supported override; an operator-set value wins, enabling e.g. a GPU build). `_load_llama_class()` never writes that variable: it hands the bundled directory to the vendored loader through a process-local seam — a module registered in `sys.modules` under `_LIB_PATH_SEAM` (`_kiro_crew_llama_cpp_lib_path`) carrying `LIBS_DIR` (`_publish_lib_path_for_import`), which the vendored loader module consults before the environment variable (its `kiro_crew DIVERGENCE FROM UPSTREAM`, listed in `_vendor/README.md`; without the seam it behaves as upstream). The environment is the wrong channel even for the duration of the import, because the import runs on the embedder's loader thread while the event loop keeps spawning children, and a child spawned in that window snapshots `os.environ` — an MCP server, a session, the gateway an in-app restart execs into; one carrying its own llama-cpp bindings would dlopen this install's native libs against them. `sys.modules` is not inherited. Each entry prelude (`src/kiro_crew/__main__.py`, `src/kiro_crew/cli.py`, and `src/kiro_crew/mcp_gateway/gatewayd.py`) calls `drop_inherited_lib_path()` immediately after `_ensure_ssl_certs()` on the main thread, before any thread or child process exists. That placement matters because a concurrent environment snapshot can enumerate a key and then raise `KeyError` when a removal lands before the read; insertion cannot invalidate an already-enumerated key. A bundled-shaped or empty value is removed and recorded there, SILENTLY: a prelude runs before any logging configuration, where the root logger is at WARNING with no handlers and `logging.lastResort` drops anything below it, so a line emitted at the removal would reach nothing. The one INFO line naming the variable and the removed value is emitted instead by `_log_dropped_inherited_lib_path()` on the loader path — the first point that reads the record with logging in place — through `consume_dropped_inherited_lib_path()`, which hands the record over once per process, so a repeated loader call or a cleared `lru_cache` cannot repeat the line. A CLI command that never reaches the embedding loader therefore prints no line; `dropped_inherited_lib_path()` never consumes the record, so `kirocrew doctor` still names the value afterwards. `_load_llama_class()` never writes the environment at all: a process that bypasses the entry preludes may still carry such a value, so the loader logs and classifies it as non-override while handing this install's bundled directory through the process-local seam with every gate applied. Honouring it as an override loads the previous install's native libs against this install's bindings and, when an upgrade has pruned that install, nothing at all — the upstream loader's bare `Shared library with base name 'llama' not found`, with vector memory silently on keyword search. `operator_lib_path_override()` is the one rule for what counts as an operator's value (set, non-empty, not bundled-shaped); the loader and `kirocrew doctor` both read it, so the two never disagree about which directory the libs came from. Before loading the bundled Linux x86_64 runtime, `_load_llama_class()` intersects the `flags` reported for every visible processor in `/proc/cpuinfo` and requires the baseline compiled into the shipped upstream wheel (AVX, AVX2, BMI2, F16C, FMA, SSE3, SSSE3). A missing or unreadable feature list refuses the native runtime before it can raise an uncatchable SIGILL; memory stays available through keyword search. The bundled macOS x86_64 runtime gets the same baseline gate, read through `sysctl` and fail-closed when it cannot be read. The bundled `win_amd64` runtime gets it too, read through `kernel32.IsProcessorFeaturePresent` (`_windows_x86_64_missing_cpu_flags`) for SSE3, SSSE3, AVX and AVX2, with AVX2 standing in for BMI2, F16C and FMA (the API has no FMA or F16C id, and BMI2 only from Windows 11 24H2); a call that cannot be made refuses as well, and so does Windows 10 before version 2004, which reads the last three ids as absent. Linux arm64 has two builds of the same llama.cpp: `linux_aarch64` (upstream's armv8-a wheel) and `linux_aarch64_dotprod` (rebuilt from the pinned sdist with `-DGGML_CPU_ARM_ARCH=armv8.2-a+dotprod`; recipe in `_vendor/README.md`). `_linux_aarch64_libs_dir()` picks the dotprod build only when `_linux_aarch64_has_dotprod()` finds `asimddp` on every `Features` line of `/proc/cpuinfo` and the dotprod closure is complete; an unreadable file, no `Features` line, one core without it, or a missing file keeps `linux_aarch64`, because the first `sdot` on a core without it is an uncatchable SIGILL. On a 16-core Graviton3 at 8 threads a 2,400-char embed drops from 4.2 s to 1.5 s, and vectors match (cosine >= 0.9997, the same as a compiler change alone). On `win_amd64` the bundled runtime is refused, with a warning naming the download, when the Microsoft Visual C++ 2015-2022 Redistributable (x64) DLLs are missing. None of these gates applies to an operator-set `LLAMA_CPP_LIB_PATH`, because that directory may contain a lower-baseline build. Unsupported platforms, incompatible bundled CPUs, and import failures all degrade to keyword-only memory search. The Linux ggml libraries carry private sonames and file names (`libggml-<hash>.so.0`, the rename step in `_vendor/README.md`), so a source-built whisper.cpp (the GPU route STT points to) and the embedding runtime each load their own ggml in one gateway process, whichever loads first. The Windows ggml DLLs carry private file names for the same reason (`ggml-<hash>.dll`, with the import tables of `llama.dll` and the ggml DLLs naming them; `scripts/rename_vendored_win_dlls.py`), because Windows binds an import to an already-loaded module of the same name before it searches any directory. See `_vendor/README.md`
- **The shipped closure is declared, not inferred.** `_REQUIRED_VENDORED_LIBS` (declared in `_llama_lib_path.py`, re-exported by `embeddings`) names the exact files each platform must carry, and `verify_vendored_libs(root=None)` returns `{platform: [missing…]}` (empty when complete) against a source tree, an unpacked sdist, or an installed wheel. `_load_llama_class()` consults it before importing, so an incomplete install is reported as a **packaging defect naming the absent files** rather than surfacing as ctypes' `Shared library with base name 'llama' not found` — which reads as an unsupported architecture and misdirected the real-world diagnosis of this bug. `kirocrew doctor` prints the same detail. The check is **skipped when an operator set `LLAMA_CPP_LIB_PATH`** (`operator_lib_path_override()`, above — an inherited bundled directory does not exempt it): the libs then load from the operator's directory, so the bundled tree's contents no longer determine whether the runtime works, and refusing on them would disable the documented override for exactly the users an incomplete wheel stranded (the warning names the env var as a remedy for that reason). Each packaging lane selects these files by a different mechanism (MANIFEST.in for the sdist, `package_data` for the wheel — which the desktop bundle inherits, since it pip-installs the project into its bundled interpreter), so each is guarded independently in `test/test_vendored_llama_payload.py`, and both `build.yml` (every PR) and `build-wheel.yml` (release/nightly) re-check the built wheel **and** sdist against the same declaration via the shared `scripts/verify_vendored_payload.py` (one script for both lanes, so they cannot drift into a gate that stops guarding without failing) — the sdist explicitly, because `python -m build --wheel` never evaluates `MANIFEST.in` and so cannot see an sdist regression at all. Linux ships no BLAS backend by design: upstream publishes none in its Linux CPU wheels (macOS gets `libggml-blas` only via the system Accelerate framework), and the Linux `libggml-cpu` carries the optimized GEMM kernels instead
- **The artifact verifier needs only the Python standard library.** `scripts/verify_vendored_payload.py` reads both `_LIBS_DIR_NAME` and `_REQUIRED_VENDORED_LIBS` from their literals in the one stdlib-only leaf `_llama_lib_path.py`, with `ast.parse` and `ast.literal_eval`. It never imports the embedding runtime or its config dependencies, and it opens one file — the declaration lives in the leaf rather than in `embeddings.py` so no import has to be followed to reach it. Both declarations must stay literal top-level assignments in that file; a missing or computed declaration fails the gate. `embeddings` re-exports `_REQUIRED_VENDORED_LIBS` for its own readers, and `_BUNDLED_LIBS_DIR_NAMES` (the platform names `_is_bundled_libs_dir` matches) is `frozenset(_REQUIRED_VENDORED_LIBS)`, so the two cannot drift. Tests run the real script with `python -I -S`, checking complete archives and missing members in the wheel, sdist, or both.
- Failed model loads (corrupt file, bad native libs) are retried only after a 300s cooldown so a broken state can't spawn a loader thread per embed call

**Embedding backend abstraction** (`EmbeddingBackend` ABC): the public swap seam for future runtimes (Ollama again, remote endpoints, ONNX) and user-defined models. Surface: `model_id`, `dim`, `is_ready()`, `prefetch()` (a no-op hint by default), `embed()`, `embed_batch()`, `close()`. Consumers (vector memory, knowledge library) depend only on this interface; everything llama.cpp-specific lives in `LlamaCppEmbedder`. Swap flow: `register_embedding_backend(factory)` + `reset_shared_embedder()` replaces the singleton (pass `None` to restore the default). A backend with a different `model_id`/`dim` produces incomparable vectors — the knowledge library's `embed_signature` is derived from `embedding_space_signature` and so folds BOTH in, meaning a swap (including a width change at a constant model id) automatically triggers the sig-gated knowledge re-embed; vector memory re-embeds via `migrate`.

**Ollama server backend** (`OllamaHttpEmbedder`, `embeddings_ollama.py`). `default_embedding_backend()` builds it when the raw `memory` section's `embedding_provider` is `"ollama_http"`, before it looks at `embed_model_path`: the provider names the runtime and the model path is a setting of the in-process one. It is built from the raw section (`resolve_ollama_settings`), never the config dataclasses, like every other knob the factory reads; the provider value and default URL are `memory_sections` constants. Its contract with the rest of the system:
- **Identity.** `model_id` is `ollama:<memory.ollama_model>` and `dim` is `memory.embedding_dim`. The URL is not part of the space: the same model behind another server produces the same vectors, so moving the server re-embeds nothing, while switching provider or model changes the signature and triggers the usual reconcile and sig-gated rebuild. A pending Settings rebuild request (`embed_rebuild_generation`) is acknowledged by this backend when the configured identity is `ollama:<memory.ollama_model>` at `memory.embedding_dim`, the same check `_align_store_embedding_space` makes for a local model. An unusable config (empty model, refused or unparsable URL) still builds this backend with that identity and never sends a request, the same choice the custom-model path makes for a rejected file: falling back to the bundled model would swap the vector space silently.
- **URL rules.** `http`/`https` only, no credentials, query or fragment. A loopback host (`localhost` or a loopback IP) needs nothing more; any other host needs `memory.ollama_allow_remote` (a real `true`) AND `https`, so text never leaves the machine in the clear or without an opt-in. The opener refuses every redirect (`_RefuseRedirects`) and, for a loopback URL, carries no proxy handler, so `http_proxy` and its kin cannot route loopback-bound text off the host. A remote `https` URL keeps the environment's proxies.
- **LTS sources.** In an LTS build the policy scope `memory.embedding_sources` (term `embedding_model_use`, `embedding_source_governance.py`) decides which of `bundled`, `custom` and `ollama` may serve; the baseline is `bundled`. A refused source is reported as that source's own setup error (`resolve_custom_model` returns code `locked_by_policy` before it reads the file; `resolve_ollama_settings` sets `error`; the factory builds the bundled model at the rejected-path sentinel), so memory falls back to keyword search and never to another source. A non-loopback Ollama host also needs `network.egress`. The factory tags each backend with its source and the policy's answer, and `get_shared_embedder` retires a serving backend whose answer changed, so a rule change applies without a restart; a gated candidate is not re-checked. `POST /api/memory/embedding-model` answers 409 `locked_by_policy` for a refused source. The `oss` edition reads no policy on any of these paths.
- **Requests.** `POST /api/embed` with `{"model", "input": [...], "truncate": true}`, at most `_BATCH_SIZE` (8) texts per request, each clipped to `_MAX_EMBED_CHARS` like the in-process path; `truncate` makes the server cut an input past the model's context instead of failing the batch. Each request waits at most `_REQUEST_TIMEOUT_SECS` (30 s), cut to the caller's `embedding_work` deadline; a spent deadline sends nothing. A response is accepted only with exactly one finite vector of `dim` floats per input and at most `_MAX_RESPONSE_BYTES`. Any failure returns `None` for the whole call. A width mismatch stops the backend (`close()`) and is logged at ERROR naming the `embedding_dim` to set: `embedding_dim` needs a restart, so the backend could never refill what a reconcile cleared. An outage is logged at WARNING once and at DEBUG until a request succeeds again.
- **Readiness never blocks.** `is_ready()` answers from the last `GET /api/tags` probe (ready only when the configured model or `<model>:latest` is listed) and, when that answer is older than 30 s (5 s after a failure), starts one background probe; callers poll it from the event loop. A successful embed marks the backend ready and a failed one marks it not ready at once; while the last answer is a failure, `embed()`/`embed_batch()` send nothing and return `None` until a probe sees the server again, so an outage costs one timeout, not one per call. `wait_ready(timeout)` probes synchronously (at most 5 s) for callers that may block: the CLI, the dashboard and the gateway's boot sweep. `close()` is terminal.
- **Download.** `start_background_model_download()` returns `None` without consulting the download manager when this backend is selected, so a gateway on an Ollama server never fetches the bundled model. The dashboard's Enable/Retry and its model apply are refused with 409 `ollama_provider_active` while this backend is selected. `kirocrew memory search` and the onboarding import's backfill do not wait for a model file when this backend is selected.

**Shared embedding budget.** Native inference has one shared worker and model.
The normal interactive default is four native threads, capped at one core below
the count of CPUs the process may run on, which a CPU-set restriction
(`--cpuset-cpus`, `taskset`) narrows below the host's core count, and never below
one thread, so the event loop keeps a core
wherever there is one to spare. A process that may use 12 or more CPUs defaults
to six threads instead (`_LARGE_HOST_MIN_CORES`, `_LARGE_HOST_EMBED_THREADS`):
inference scales near-linearly from 4 to 8 threads, but with embeds running beside
memory searches on a 32-CPU x86 host, 8 threads raised the p95 of the searches
they overlapped by 61% against 4 while 6 left it unchanged, so the default is 6; background bulk work defaults to one. A normal-thread value equal to that four-thread default reads as
the default policy rather than as operator intent, because a whole-document config
save materializes it. Any other explicit normal or bulk thread setting is honored
within the CPUs the process may run on, inside the existing configuration range
of 1–256; a bulk value
of 0 inherits the ordinary thread setting. At most eight pending native
jobs are retained, with
two slots reserved for interactive queries; overflow returns `None`, leaving
unembedded writes eligible for ordinary backfill. Native batch calls contain
at most eight texts, and bulk cooldown belongs to the shared worker so parallel
stores cannot each consume a separate duty budget.

**Sync embedding cache** (`make_sync_embed_fn()`, no args): all store callables
share one bounded 128-entry cache and coalesce concurrent identical requests.
Backend instance changes invalidate the cache even when the model id is the
same. Failures are not cached. Loading remains asynchronous: callers receive
`None` until the shared model is resident. These are resource ceilings, not a
claim of measured latency or RSS improvement on every supported platform.

Embedding cache stripes protect only short cache and full-key in-flight
bookkeeping. No stripe is held during model inference or another caller's wait.
At most 128 in-flight keys are retained. Same-key callers share one inference;
non-bulk work without an explicit budget expires after 30 seconds. This stops
queued work and coalesced waits, but cannot interrupt an in-flight native call.
Bulk inference and bulk coalescing have no implicit deadline, so shared duty-cycle
cooldowns cannot expire unattended repair work. An explicit caller budget still
applies to every priority, including recall's nine seconds. Expired work leaves
vectors NULL and eligible for the next repair; failures are not cached.
Model loading remains asynchronous and is not charged to this queue-wait budget.
An interactive caller promotes an existing queued bulk job. Promotion cannot
interrupt an already-running job or extend an explicit deadline. A shared
producer whose own budget expires while the native call is running still
publishes and caches the vector that call returned; only its own return value is
the unavailable-vector fallback, and each waiter's own budget decides whether it
receives the vector. A producer that obtained no vector yields the fallback to
every waiter.

A custom model's identity is `<label>:sha256:<digest>` of its weights, even when
the operator supplies a model label. `memory.embed_model_id` contributes only
the label part; it is not an identity override and cannot pin a vector space
across a change of weights. Explicit apply persists `memory.embed_model_id`
and `memory.embed_model_stamp` together; the stamp contains device, inode, byte
size, modification nanoseconds and change nanoseconds. An unchanged file reuses
that digest at startup without reading its weights, even in a fresh process.
A changed or missing stamp starts one deduplicated verification worker. Event-loop
readers report a transient unverified model and never hash weights or cache its
placeholder as the shared backend. The worker and synchronous resolvers verify
the digest and persist its identity/stamp pair through the locked config writer,
only while the configured path, identity and file generation still match.
Subsequent polls construct the real backend without operator action, and the next
process start reuses the persisted stamp. Default backend construction does not
hold the shared-backend lock while hashing, so loop readers remain responsive.
Applying also computes the digest off-loop and persists the new digest/stamp pair.
Model identity and vector width define the vector space.

**Custom model pooling.** A custom file runs with the pooling its GGUF declares
in `<architecture>.pooling_type`, the key every current converter writes (Qwen3
declares last-token, EmbeddingGemma and Nemotron mean, the ModernBERT family
CLS) and the one llama.cpp itself falls back to. A file declaring mean or CLS is
recorded with that pooling after its digest, `custom:sha256:<digest>@mean` or
`custom:sha256:<digest>@cls` (`_custom_model_id`); a last-token file keeps the
plain `custom:sha256:<digest>`. The pooling the model runs with is a pure
function of that id (`model_pooling_type`), so the pooling is part of the
identity that names the vector space. Only those two suffixes, after a 64-hex
digest under the `custom` label, name a pooling: every other id (the bundled
model, the plain custom id, any other suffix, and an operator's own
`memory.embed_model_id` label with or without one) runs last-token. The suffix
follows the digest because that position is provenance. Every id an earlier
release computed is `<label>:sha256:<digest>` with a 64-hex digest, and it kept
a configured id verbatim only when the text after its last `:sha256:` was such
a digest, re-hashing anything else into `<label>:sha256:<digest>`. So no stored
vector sits under an id ending in `@mean` or `@cls`: a pooling other than
last-token always arrives with an identity no stored vector has, a fresh vector
space the store re-embeds. An id an earlier release recorded, including one
under a hand-typed label such as `custom@mean`, keeps last-token pooling with
its vectors until the model is reapplied, which records it again with the
file's pooling and re-embeds. The header is read only when a model is recorded
with no id, or when a file under a `custom` id (plain or suffixed) no longer
matches its recorded digest; it is never read for an operator's label. The
result is cached per file stamp beside the digest (`_new_model_pooling`), and a
caller on the event loop that misses either cache reports the model unverified
(`_ModelIdentityUnverified`) and leaves both to the off-loop verification
worker, so a status poll never walks the header on the loop. A recorded id is
kept whole, suffix included, while its file's digest is unchanged, even when a
touch or copy moves the stamp. A file replaced in place under a `custom` id
takes the new file's declared pooling with its new digest, which re-embeds the
store anyway; an operator's label carries over to the new digest with no
suffix. Only `memory.embed_model_path` is ever recorded, so a model set only by
`KIROCREW_EMBED_MODEL_PATH` keeps last-token pooling on every start: no id, or
a `custom` id recorded for another file, becomes the plain `custom` label
(`resolve_custom_model`), and an operator's label keeps its own; setting
`memory.embed_model_path` to the same file, or applying it in the dashboard,
records it with its declared pooling. A missing or unusable key (none, rank)
keeps last-token. Vectors from before identities were stamped
(`embed_model_legacy_ids`) were made with last-token pooling, so they are
recorded and inherited only while the model still runs it; any other model
rebuilds them.

The embedding-status response reports `server_healthy=false` while a configured
custom model is unverified or has a validation error, even if its file exists or
an older backend is loaded. Successful verification restores normal health
reporting without requiring the operator to apply the model again.

The first verified custom-model stamp and `memory.embed_model_legacy_ids` are
written in one locked config update when the stamp is absent or empty and the
configured identity contains no digest. The stored list names the basename/size
identity and any explicit label superseded by that verified digest. A ready
custom backend may re-stamp a matching V1 or V2 store without clearing vectors,
rebuilding indexes, changing generation or submitting embedding work, including
stores opened lazily in another process. The backend path, digest identity and
file stamp must match the persisted configuration, and the store width must
match the backend. Unrelated signatures do not qualify. An existing stamp alone
cannot grant compatibility; the persisted legacy list is also required. A missing
or unreadable current model stamp is a mismatch, so alignment uses normal
reconciliation rather than aborting the caller or preserving unverified vectors.

A same-name/same-size weight replacement, or reuse of an explicit identity label,
made before the first verified stamp cannot be detected from the old metadata;
this is the pre-upgrade identity limit. Weight changes after that stamp get a new
digest, clear the compatibility list and invalidate vectors normally. Explicit
model apply always removes the compatibility list and commits a fresh
`memory.embed_rebuild_generation` alongside the verified model settings. Every
explicit apply requests a rebuild, including the same file and digest with no
legacy labels left. Untouched upgrades have an empty generation and retain the
compatibility behavior above.

Each store records its handled generation in `memory_meta.embedding_rebuild_generation`.
Alignment checks it before legacy restamping and equal-signature shortcuts.
The store advances its in-process vector generation before invalidation, clears
vectors through the existing physical relations, removes stale FAISS files and
commits the signature and handled generation with the invalidation. SQLite
immediate admission serializes the request check across connections. An index
removal failure may leave cleared vectors but never acknowledges the request;
a transaction failure preserves the previous database state. Existing NULL-only
backfill repairs the cleared rows without resetting completed rows on retry.

The request survives config rollback, partial failure and restart. Conditional
rollback checks both this apply's model settings and request identity, preserves
unrelated edits, and never erases the repair request. A competing model edit
refuses rollback and leaves the candidate gated. Cached and late-opened V1/V2
stores share alignment; non-mutating staleness checks also include the request,
so pending stores use lexical retrieval rather than score stale vectors.

`embedding-status` retains English `setup_warning` and `setup_error` diagnostics
and adds stable `setup_warning_code`, `setup_error_code` and parameter objects.
Known codes render fully localized copy that names a next step and never
interpolates the backend's English exception: `model_verification_failed` keeps
only `{{path}}`, `model_download_failed` takes no parameter, and both keep the raw
text reachable through a collapsed "View details" block beside the notice
(`embeddingSetupDiagnostic`), rendered `translate="no"`. `model_error_runtime_load`
reports a failed in-process llama.cpp runtime load (the model file is present and
no download or custom-path fault owns the error slot, yet the runtime cannot
load, so memory is keyword-only for the life of the process); it takes no
parameter and its English text points at `kirocrew doctor` for the per-platform
remedy, and `setup_step` is deliberately left as the download manager reports it
(`idle`) rather than forced to `error`, so the download-flow "check network" copy
never applies. `GET /api/system` reads the same runtime-load check, so its
`ollama_running` (the Services tab's embedding status) is false in that state
too. Missing and unknown
codes still fall back to their diagnostic prose as the body, so a new backend
code is never swallowed. `model_active` reports the serving loaded backend
separately. A known model is shown as active or configured-but-inactive; the
latter retains a neutral provenance badge. An unknown model identity shows the
localized fallback without a bundled/custom badge, so provenance does not read
as a claim that the model is known. The setup status inside the same card
(`EmbeddingSetupStatus`) shows a progressing or failed `setup_step` with its
localized step label, the download's megabytes and percent, and Retry; it
never guesses "model loading". `repair` names its `open_stores` scope, pending invalidations,
remaining live NULL vectors, deferred closed/unavailable stores and unknown scope.
It does not open closed stores or claim they are repaired. Public re-embed status
is `deferred` rather than `done` while that scope is incomplete. Progress counts
cover open-store work, not a promise of whole-install completion. The dashboard
renders the standing rebuild ONCE, on the Embedding Model card (the card that
owns Apply), in user vocabulary with the three counts kept apart:
`pending_vectors` is memory entries still waiting for a vector,
`pending_invalidation` is open STORES still holding old vectors, and
`deferred_stores` is closed or unavailable stores rebuilt when next opened. They
are never summed, and a state where only the invalidation count is non-zero is
still shown as pending. Only the non-zero units are named: the sentence
(`repair_pending`) takes one `{{items}}` slot filled by the surviving clauses
joined through the `fmtList` seam (`Intl.ListFormat` for the UI language), so an
omitted unit never leaves a `0 …` clause or a dangling separator, and each
clause still selects its own localized plural form. The sentence names its
scope (`across all memory stores`): the counts cover every active store (open
ones inspected, closed ones deferred) while the Memory page's counts cover
only the store shown, so without the scope the two sets of numbers cannot be
reconciled on the page. All three zero renders
nothing; `unknown_scope` wins over any counts. `unknown_scope` copy names what actually happens (the
check retries automatically while the page is open; a closed store is rebuilt
when it next opens; persistent display means read the gateway log) rather than
promising that an unavailable store is repaired by opening it. The unknown-scope
notice links directly to the Logs page in a separate tab, preserving an unsaved
model-path edit while the operator inspects diagnostics. The Vector Memory
card keeps its 30-second refetch while a rebuild is pending but does not repeat
the line. Each count selects its own localized plural form. Deferred repair is
announced as status text, without a progress bar; applying and running retain
their existing progress semantics. Setup and download labels translate known
states, with a localized model-loading fallback for unknown tokens.

Both Memory-tab cards observe the same React Query embedding-status snapshot.
The status tile is labeled `Embedding status` (localized), distinct from the
`Embedded` vector count and the `Embedding Model` configuration card.
The Embedding Model card does not copy a response into local status or
cancel/overwrite the other card's query. Overlapping reads deduplicate, and a
new shared response updates both views without replacing a typed path draft.
That draft counts toward the Memory view's leave guard while it differs from the
configured path, until Apply succeeds, as do a Semantic key or value typed but
not Set and an inline Semantic edit that differs from the stored value.
Polling retains the two-second active / thirty-second deferred cadence; an idle
Embedding Model card requests no automatic focus/reconnect read. Its existing
conditional missing-path focus refresh explicitly fetches fresh shared data.

While `_apply_embedding_model` backfills, each store's
`backfill_missing_embeddings` receives a per-store progress adapter
(`_store_progress_adapter`) that offsets the store's own `(done, total)` stream by
the rows earlier stores completed, folds the lesson-to-episode phase reset into a
running offset instead of moving the bar backward, and never reports a total below
what has been counted. The exact per-store count is still reconciled from the
store's NULL count after it finishes, so final `done`/`total`, failures and the
multi-store total are unchanged; the adapter only keeps the bar moving during a
single store's sweep.

The prior legacy labels are captured by the config writer's locked mutation.
Inheritance requires a non-empty list whose every item is a string. Status
warnings and legacy alignment use the same validator; malformed scalar or
mixed-list values grant no compatibility and show no inheritance warning.
First verification emits one WARNING about inherited vectors;
embedding status keeps the same text in `setup_warning` until explicit apply.
The warning is written for the operator, not in code vocabulary: the vectors
predate the record of which model file produced them, and a changed file needs
the model reapplied. The Embedding Model card's setup status renders it as a
status notice with a link that moves focus to the card's path field, so the fix
is reachable from the notice. When the same status also carries a
`model_path_*` error code (the configured file is missing, unreadable or not a
file), the warning swaps its "reapply" clause for "fix the model path first, then
apply" (`legacy_vectors_warning_path_error`). When the path field is mounted,
this warning owns the only settings link and suppresses the separate path-error
pointer. Without the legacy warning the pointer remains: one sentence naming the
fault and its cost (keyword search meanwhile), with the adjacent
`Open embedding model settings` link as the only statement of where the fix
lives, so the destination is not said twice. Non-path errors remain complete.
The Embedding Model card echoes
the localized path error under its path field and keeps Apply disabled while the
field still shows the configured path: submitting it would fail with the same
error. That gate is DERIVED from the current status plus the field's live-check
state, never stored, and it yields only to a VERDICT, never to a keystroke:
editing the path keeps the notice (and `aria-invalid` / `aria-describedby` on
the field) and keeps Apply disabled, because nothing is known about the new
path yet and an enabled Apply beside an unchecked path is the state a reader
would not trust. Blurring the field runs the live validate call, whose verdict
replaces the status-derived one: a readable file clears the notice and enables
Apply, a failed check shows its own message and keeps Apply off, and an
emptied field still reverts to the bundled model without a request. A field
whose configured path is healthy keeps the ordinary edit semantics (editing
enables Apply; the blur check still runs).
A file restored IN PLACE is re-checked without a blur: while that status-derived
notice is showing for the untouched configured path, the card re-reads
`embedding-status` when the window regains
focus (the endpoint re-validates the configured path on every call through
`resolve_custom_model`, so one read is the whole re-check). A restored file
clears the notice and re-enables Apply; a still-missing file re-reports the same
code and changes nothing; the listener exists only while the notice describes
the untouched configured path, so an
idle card without a path error stays quiet and a field the user has edited or
live-checked is never refetched over (a status read still in flight when typing
starts lands without touching the draft, and a stale error status landing after a
passed live check does not re-disable Apply, because the live verdict owns the
gate). A stale status can therefore never block a
correction or a valid reapply of the same file. The button's LABEL is decided
separately from that gate, by the path it will submit: when the trimmed field
equals the configured `model_path` (including an edit typed and then restored,
and an empty field while the bundled model is configured) it reads
`Rebuild memory vectors`: the configured path is unchanged and its vectors are
rebuilt (the file behind that path may have been replaced, which the explicit
apply supports; the label claims nothing about the weights);
any other path reads `Apply model`; `Applying…` while the request is in flight.
`touched` is not the signal — a restored edit is touched and still a reapply.
A reapply uses the ordinary button treatment, not the primary accent, so an
idle healthy card does not visually urge a full rebuild. A changed path keeps
the primary Apply treatment; both actions retain their confirmation and gates.
The confirm modal follows the same reading: a reapply borrows the card's own
neutral title (`Embedding Model`) and confirms with `Rebuild memory vectors`, a path change
keeps `Change the embedding model?` / `Change model`. The reapply body describes
reloading the configured model and clearing and rebuilding its stored vectors,
without asserting that a new model exists or that the file has changed. A path
change retains the different-model comparison warning. The disabled
guards (no status, busy, applying, checking, failed live check, status path
error) apply identically under either label, so an unchanged-path reapply is enabled
whenever a change would be. While a rebuild is applying, running or deferred,
the card shows the muted `Keyword search still works. Safe to leave this page.`
line once, under the progress block; a failed rebuild shows the failure hint
instead, with the raw backend text in its tooltip only. This compatibility choice preserves unchanged custom installations but
does not prove the provenance of vectors created before any weight digest.
Signatures retain the original SHA-256 encoding of `model_id|dim`, truncated to
16 hex characters, so unchanged bundled vectors need no rebuild. Custom-model
tests derive expected
identities with `_custom_model_id(path, configured)` and spaces with
`embedding_space_signature`, including an independent SHA-256 check of the
weight bytes rather than a basename/size or label-only assertion.

Store opening, model application and standing repair share
`align_store_embedding_space`. It snapshots one ready backend, validates a
positive width no greater than 65,536, then aligns width, generation and
signature under the store lock. Replacing an existing signature advances the
generation even when the width is unchanged, so a write already embedding
against the outgoing model cannot commit that vector after reconciliation.
First attribution of an unstamped store with unchanged width does not advance
the generation. Backend replacement is serialized against this operation.
A loaded candidate waits for its configured identity and width before aligning
stores, and cannot serve vectors until reconciliation completes. Digest and
configuration-write failures occur before vector clearing. The validated,
expanded path is shared by candidate construction and persistence, including
`~/...` input. A later alignment failure restores only the model settings that
apply wrote, preserving unrelated config edits; if those model settings changed
concurrently or rollback fails, the candidate remains gated and reports the
failure. Late-opened stores are collected again after persistence and do not
combine an old configuration width with a candidate signature.
The legacy unready bundled-model attribution path remains non-clearing; strict
alignment requires readiness.

### Model Download Manager (`embeddings.py`)

`ModelDownloadManager` (`embeddings_download.py`; singleton via `model_download_manager()`) downloads the embedding GGUF in the BACKGROUND at gateway startup — boot is never blocked by the 610MB transfer:

**Where the transfer lives.** The streamed-and-verified HTTPS transfer itself is `asset_downloader.download_to` (shared with hosted feature-video media, `feature-videos.md`): it owns connecting, hashing while streaming, the atomic install and the wording of each failure. `ModelDownloadManager` keeps everything that is about the MODEL — which url to resolve, the sha/size pins, the Ollama salvage, the retry ladder, and turning byte counts into the `status` dict. A second private downloader would be a second place for "did we verify this before installing it?" to be answered differently.

**Download flow** (`ensure_model()` / `start_background_model_download()`):
- **Salvage fast-path** (`_salvage_legacy_ollama_blob`): before downloading, checks the legacy Ollama blob store (`~/.ollama/models/blobs/sha256-<digest>`, honoring `$OLLAMA_MODELS`) — Ollama stores layer blobs content-addressed and the Ollama-era GGUF is byte-identical, so migrating users skip the 610MB re-download entirely. The copy is sha256-verified like a real download; any failure falls through to the normal download
- Downloads `qwen3-embedding-0.6b.gguf` (Q8_0 quantized, 610MB) over plain HTTPS from the public Kiro Crew CDN — URL resolution order: `KIROCREW_EMBED_MODEL_URL` env var, then the `memory.embed_model_url` config knob, then the built-in `_DEFAULT_MODEL_URL` CDN constant. No git, no cloud SDK. Streaming sha256 is computed while downloading and byte-level progress (`bytes_downloaded`/`bytes_total`) is written to `status` every ~16MB for the dashboard's determinate progress bar
- sha256-verifies the file (`06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439` — the trust anchor for every source: a tampered CDN object or mirror can only fail verification); files under `_GGUF_MIN_BYTES` (1MB) are rejected as truncated
- Installs persistently to `~/.kiro/crew/models/qwen3-embedding-0.6b.gguf` — atomic install: stages into a per-process unique file in the TARGET directory (same filesystem) then `os.replace`, so two concurrent processes (gateway + one-shot CLI) can never interleave writes into a shared staging file
- **Daemon-thread download** (`_run_download_on_daemon_thread`): the blocking HTTPS transfer runs on a daemon thread (deliberately NOT `run_in_executor` — executor threads are joined at interpreter exit), so Ctrl-C or a finished one-shot CLI is never pinned by an in-flight 610MB transfer
- **Retry ladder**: background startup task = up to 6 attempts with exponential backoff (60s base, 30min cap, may span hours); every gateway restart retries; dashboard Enable/Retry click = `DOWNLOAD_ATTEMPTS_INTERACTIVE` (3) attempts for fast feedback. `kirocrew run` (one-shot CLI) never kicks downloads — only the long-lived gateway does
- Escape hatch: `KIROCREW_SKIP_MODEL_DOWNLOAD=1` skips the download entirely (tests/CI must never trigger a 610MB download; tests additionally pin `OLLAMA_MODELS` to a tmp dir so the salvage path can't fire)
- Concurrent `ensure_model()` calls (startup task + dashboard Enable click) share one in-flight download. A call that finds the bundled model absent and a custom model configured (`memory.embed_model_path` or `KIROCREW_EMBED_MODEL_PATH`) returns `False` and sets `step: custom_model`, except while a download holds the lock: that download keeps `status` until it ends
- `status` dict (`step`: `idle`/`downloading`/`verifying`/`waiting_retry`/`ready`/`failed`, plus `error` and `attempt`) is readable at any time by the dashboard status endpoint

**Dashboard Enable Flow** (non-blocking, retryable):
- `POST /api/memory/enable-embeddings` — owner-only (checked first); never blocks on the download: if the model is absent it kicks (or adopts an already-in-flight) background download with `DOWNLOAD_ATTEMPTS_INTERACTIVE` (3) attempts and returns immediately (`{"ok": true, "status": "downloading"}`); the frontend polls `embedding-status` for progress and keeps the same polling lifecycle across non-terminal `setup_step` transitions. When the model is present it installs faiss-cpu if missing, wires the embed function, and persists config. The dashboard surfaces no proactive "Start Embedding Engine" button (embeddings auto-start at boot) — this endpoint backs only the error-state **Retry** affordance
- A failed faiss-cpu install is non-fatal: setup completes on the stdlib cosine path and the reason surfaces as `setup_warning` (`faiss install failed: <tail>`). Only a timeout resets the status to `idle` with an error, and the frontend shows the error with a Retry button
- Prevents concurrent setup attempts (409 if already in progress)
- The persisted `memory.embedding_dim` is the width of the **live** backend (`get_shared_embedder().dim`), never a literal — a width that cannot be read, or is not positive, is a 500 `embedding_dim_unreadable` that persists nothing, because `_load_model` refuses a model whose `n_embd` disagrees with the stored width and a wrong value leaves that model unloadable on every later restart
- `can_retry` flag in status response for frontend retry button
- `GET /api/memory/embedding-status` — `enabled` is always `true`; `provider` reports the legacy `"ollama"` token for older frontend compatibility; `setup_step` maps the manager's steps to the legacy vocabulary the shipped polling loop terminates on (`ready`→`done`, `failed`→`error`, `downloading`/`verifying`/`waiting_retry`→`downloading`); the raw step and attempt are additionally exposed as `download_step` + `download_attempt` (with `bytes_downloaded` / `bytes_total`) for newer frontends; `server_healthy` requires a present or loaded model, no custom-model validation error, and that the vendored runtime did not fail to load (a failed in-process llama.cpp import on a platform whose libs ship never recovers, so a present model file no longer counts as healthy — `server_healthy` is `false`, matching the `kirocrew doctor` row); `setup_warning` exposes inherited legacy-vector identity until explicit model apply, else the last setup's warning (such as a failed faiss install); `model_id` + `model_dim` disclose the embedding model producing vectors (read live from the shared embedder — e.g. `qwen3-embedding:0.6b` / `1024`) so the Memory tab can show which model runs locally
- `POST /api/memory/embedding-model` — owner-only (checked first); changes the local embedding model at runtime. Two modes, and note which one is the default: `{"path": "...", "validate_only": true}` validates only (returns `size_bytes` without touching the live backend), while **omitting `validate_only` performs the swap** — there is no `apply` flag, so a caller that sends only `path` applies the model. An empty `path` reverts to the bundled model. Refuses with 403 on a restricted session (SEL-audited), 409 while a re-embed is already running (single-flight), and 409 `env_override_active` when `KIROCREW_EMBED_MODEL_PATH` is set, because the env var wins at load and persisting a config path under it would store a path/dim pair the process never uses
- **Apply ordering**: build the gated candidate, install it while retiring the outgoing model, advance the store generation, wait for readiness (600s bound), persist the verified model configuration, retarget and reconcile stores, verify every recorded signature, activate, then backfill. Configuration-write failure preserves stored vectors. Alignment failure conditionally restores the prior model settings before resetting the candidate and restoring widths; rollback failure leaves the candidate gated with an actionable error. Unrelated configuration fields are not rolled back.
- `GET /api/memory/embedding-status` additionally returns a `reembed` snapshot (`step`: `idle`/`applying`/`running`/`done`/`failed`, plus `done`/`total`/`error`) so the dashboard can render background re-embed progress; the card polls only while that step is busy
- `POST /api/memory/disable-embeddings` — **gone**: embeddings are always-on. Kept as a graceful HTTP 410 compatibility stub (not a 404) for older clients; the current frontend does not call it

### Model Security & Policy

| Field | Value |
|-------|-------|
| Model | Qwen/Qwen3-Embedding-0.6B (Q8_0 GGUF) |
| License | Apache-2.0 (on approved list for self-approval) |
| Source | public Kiro Crew CDN (`_DEFAULT_MODEL_URL`; sha256-pinned; `KIROCREW_EMBED_MODEL_URL` / `memory.embed_model_url` for mirrors) |
| Runtime | Vendored llama-cpp-python 0.3.34 (MIT license, `kiro_crew/_vendor/`) |
| Data flow | Text → in-process function call → float vectors (no data leaves machine) |
| Policy | Self-approvable under a public dataset / ML model policy |

Conditions met for self-approval:
1. Local use only — model runs locally, no 3P API calls
2. Apache-2.0 license — on approved list
3. Outputs are float vectors — no excluded categories (health, financial, biometric, PII)
4. Not recreating training data — generating embeddings, not content
5. Model weights downloaded from the public Kiro Crew CDN (`_DEFAULT_MODEL_URL`), sha256-pinned and verified at runtime

### Why llama.cpp (not TEI)

TEI (Text Embeddings Inference) uses the candle Rust framework with a Metal backend that has an [unmerged memory bug](https://github.com/huggingface/candle/pull/3197) causing unbounded GPU buffer allocation on macOS. The process consumes 4+ GB RAM and never becomes healthy. This affects ALL models on TEI/Metal, not just Qwen3. llama.cpp works correctly on all supported platforms (macOS Metal, Linux CPU) — Kiro Crew vendors it directly via llama-cpp-python, which also removes the external Ollama server the previous design depended on.

### Lessons in Vector Memory

When vector memory is active, lessons are stored as semantic entries:
- Key: `lesson.<md5(rule)>` when the lesson is global (dedup via hash). A lesson
  carrying `repo_scope` folds the scope into the hash, so the same rule scoped to two
  repositories is two rows and an unscoped row keeps its historical key byte-for-byte.
- Value: a mapping `{"rule": ..., "category": ..., "negative": ...}` — the NOT-clause
  — plus `"repo_scope": ...` when the lesson is restricted to one repository. A
  `"applies"` key is present only when the writer named a tier (`"always"` or
  `"on_topic"`); absent means unstated and is the byte-identical legacy shape. The key
  is absent for a global lesson, so no migration was needed. A `repo_scope` that is
  present but not a usable string is withheld from injection rather than read as
  global, and is refused at every write surface. The NOT-clause (`negative`)
  is its own field, so a rule containing the separator literal round-trips. Legacy
  rows written as `"rule text"` or `"rule text — NOT: negative text"` stay readable
  (read-time fallback, no migration); they upgrade to the mapping shape only when a
  re-submit rewrites them anyway. Renderers go through `_lesson_display_text()`;
  embeddings use `_lesson_embed_text()` (the bare rule, matching the write path).
- Confidence: 1.0 for `user_explicit`, 0.9 for `migration`
- Methods: `write_lesson()`, `get_lessons()`, `delete_lesson()`, `get_lessons_context()`
- Context: injected as `[Learned corrections]` block, separate from `[Semantic Memory]`
- Allowlist: `lesson.*` prefix in `_BUILTIN_PREFIXES`

A lesson's final embedding commit and deferred lazy backfills match the exact
`value_json` that was embedded, require `is_deleted = 0` and `embedding IS NULL`,
and recheck the embedding-space generation under the store lock. An owner edit,
including a revision-checked edit, a tombstone or a completed newer backfill
cannot be overwritten by an older writer's vector tail. The body remains
committed when its obsolete vector is discarded; ordinary backfill can fill a
remaining NULL vector.

Model: `Qwen/Qwen3-Embedding-0.6B` Q8_0 GGUF (610MB). Apache-2.0 licensed. Served in-process via the vendored llama-cpp-python runtime on all supported platforms.

### Consolidation Integration

`HistoryConsolidator._consolidate()` extracts structured data alongside existing fields:
- A `"semantic"` item whose key is `lesson.*` is moved to the `"lessons"` array first (`_reroute_lesson_semantic_keys`, once on the shared result before it branches to either write path), so a misfiled lesson gets the lessons path's dedup, volatile-fact screen and extraction-enabled gate instead of a plain `set_semantic`/`_write_semantic` write that stores a duplicate under each model-chosen key. Only a create is rerouted (a `delete` of a `lesson.*` key stays in `"semantic"`, where the delete site already tier-protects standing lessons); the rule is the item's `value`, so a non-text or empty value is not a lesson and is dropped rather than written as a plain semantic row.
- **Kind routing** (`memory_kind_routing.py`, setting `memory.kind_routing`, `off` or `enforce`, default `enforce` since 2026-11-20; `off` is the rollback, and a stored `shadow`, a removed mode, reads as `enforce` through `kind_routing_mode_from`). The consolidation prompt asks for no `kind` under either mode, so it is the same, word for word, under both. Under `enforce` a separate label call (below) gives each routed item a kind: `fact` (still true in a month and not looked up elsewhere), `event` (something that happened, worth a dated record) or `state` (the current status of a tracked work item that the system tracking it already holds: a code change under review by any name or number, its revisions, a ticket or task, a CI or build run, a branch or SHA, or which chat or session owns it). The rules name no single tracker, so a team whose reviews are "changes" or whose work is "tickets" gets the same routing as one on GitHub. `memory.extraction_instructions` reaches the consolidation prompt only, so it steers what is extracted and not the label call. `state` also covers a next step, a pending action, what something is blocked on, a count of tests, cycles or budgets, a local worktree or scratch path, and a value marked final or latest that will change again (`WIDER_STATE_RULES`), and an item that mixes a lasting lesson with a status is `state` unless it still reads true with every work-item number removed (`MIXED_ITEM_RULE`), because the item is stored whole and a `fact` tag would keep the status with it. The label call asks `ENFORCE_KIND_RULES` and its answer is read by `labels_by_index`. A missing or unknown `kind` reads as `fact`, so an older answer routes as before. The class comes from the model rather than a key/value pattern because, on a 300-row hand-graded sample, a key-or-value regex that caught 79% of work state also flagged half the durable facts. `route_consolidation_by_kind` runs right after `_withhold_unseen_deletes` on BOTH write paths (`_write_structured_memory`, and the pass's member branch before `apply_consolidation`), on the first 20 items, and reads only `project.*` creates and updates under a well-formed key (`_KEY_PATTERN`, at most `_MAX_KEY_LEN` characters, so every key the log keeps is bounded; a malformed key is not routed and the writer refuses it as before): `pref.*`, `user.*`, `lesson.*`, deletes and `user_explicit` writes (which never come through consolidation) are not routed. `off` asks for no tag and ignores any tag sent. Under `enforce` the pass makes one label call on the fenced routed items before any write and before the write-boundary transcript check (`label_enforce_kinds`): each routed item by its index, with its key and its own value (cut to 200 characters once JSON-encoded, so escapes cannot widen it; no transcript, no other memory), under `ENFORCE_KIND_RULES`, answered as `{"kinds": {index: kind}}` so a key named twice is labelled per value, through the same `_call_llm` and store session as the pass, within `LABEL_INPUT_TOKENS` (3,000, estimated at three characters a token, which CJK text can exceed about threefold; twenty items at the key and value bounds fit, and a prompt over it is not sent) and `LABEL_TIMEOUT_SECS` (120). It stamps each routed item with its label; an item left unlabelled, or every item when the call fails, times out, is throttled or answers no usable JSON, is stamped `fact`, so it writes as `off` would and a tag the model added on its own never decides. `enforce` then drops a `state` item and records it as a `work_state` `memory_events` row (`SemanticRejectCode.WORK_STATE`, in `_AUDITABLE_REJECT_CODES` and `get_rejection_stats`). A `fact` and an `event` are both written as facts, as before; an `event` is still counted as one. Turning an `event` into a dated episode is deferred, because each attempt to convert it hit a store-side refusal (episodic capacity, dedup, the injection screen) that could lose or double the event. No stored row is changed or deleted by either mode. The consolidation value bound (`_refuse_oversized_semantic`) runs after routing on both paths, so routing counts every item as it would without the bound, and an over-bound `state` item `enforce` drops is reported as `work_state`, not as `consolidation_value_size`.
  - **The log is bounded by construction.** It lives in the store's own `memory_meta` table, which every lineage has, so it needs no schema change, no migration on the frozen V1 list or the no-upgrade member format, and no second file per store. One counter row per UTC day (`memory_kind_log:counts:<day>`, counts by mode and kind, plus `sibling_suffix: {mode: n}` on a day where a routed key ending in `_final`, `_latest`, `_new`, `_updated` or `_v2`..`_vN` had its unsuffixed key or another such sibling already active; that is a count only and changes no write), pruned past 400 days. The sibling check is one key-prefix read per sibling-suffix key, taken before the writes: by the V1 writer under the store lock, by the member store inside the span's transaction, both under the key the model named. A failed read counts no siblings; it never fails the pass. The V1 writer logs in its own transaction after its semantic writes, inside `_publication_hold_checked` like every other write of the pass (a switch turned off or a lease lost before the first commit refuses the log too); the member store logs inside the span's transaction under a savepoint, so a replayed span logs nothing twice. A log that cannot be written is a warning, never a failed pass. Sample rows, the reservoir row and the window keys (`memory_kind_log:samples:<day>`, `reservoir`, `shadow_started_at`, `rules_version`, `rules_changed_at`) that the removed `shadow` mode wrote are no longer written or read; rows already stored stay as they are. The sample caps (`SAMPLES_PER_DAY`, `SAMPLES_TOTAL`, `SAMPLE_BYTES_CAP`, `SHADOW_SAMPLE_WINDOW_SECS`) and the `memory_meta` helpers stay in the module because the other stages' shadow logs and the injection receipts bound themselves by them.
- **Lesson origin gate** (`memory_origin_gate.py`, setting `memory.lesson_origin_gate`, default `off`; `shadow` and `enforce` are opt-in). Runs once on the shared result after the stale-result check, before it branches to either write path, over the rows the model read (`_prompt_rows(chunk)`). `classify_turn` reads only gateway-written markers, and human is an allowlist (`history.HUMAN_TURN_META_KEY`): a `user` row stamped `meta.human` is `human` (a person's steer carries it; an app's steer does not); an unmarked `user` row with `meta.relay` or the `session_send` envelope prefix (`_RELAY_PREFIX`) is `agent`; every other input row (`nudge`, `inject`, `subagent`, `system`, or an unmarked `user` row) is `automatic`. A span with no human turn has its standing lessons (`always` or untagged, the first `_MAX_LESSONS_PER_CONSOLIDATION`) stored `on_topic` under `enforce`; none is dropped. A messaging-channel session (`messaging.link.is_channel_session_key`) is not gated or logged, because most channel transports write the person's row without `meta.human`. A span with a human turn keeps every tier (a mixed span is not traced to one turn); judging each standing lesson by the person's own quote is the lesson tier policy (below), under its `enforce` only. The origin gate never reads a quote and never changes the prompt. `off` reads nothing and hands back the answer object; `shadow` hands it back too and logs. The `/api/lessons` route applies `gate_learn_add` to an internal-auth (MCP `learn_add`) write: when the latest input row of any role in the caller's slot is not human (fail-closed, so no turn opener is walked past), `enforce` stores it `on_topic` under source `agent_learn_add`, never `user_explicit`, and without its NOT-clause; every consolidation lesson of a span with no human turn, a finding included, also loses its clause, so an exact-rule re-submit cannot enrich a standing row; a session with no live slot is left as submitted. `kirocrew learn add` (`cli_commands_learn._learn`) has no chat to read: run where `cloud.aws._in_agent_session` sees an agent session, it is gated as a `learn_add` with an automatic trigger and logged under path `cli_learn_add`; run from a person's own terminal (no agent marker) it is never gated or logged, and `off` reads no marker. That reading is best-effort on every platform, not a boundary, and `sandbox.agent_confinement_evidence` has no Windows signal, so on Windows it reads only the environment markers Kiro Crew sets on an agent's processes ([decision](../../decisions/2026-11-28-the-cli-lesson-origin-check-stays-best-effort-on-windows.md)). The log mirrors kind routing in `memory_meta`: `memory_origin_log:counts:<day>` (`{mode: {path: {passes, no_human, lessons, standing, demoted}}}`, pruned past 400 days) and, in shadow only, `memory_origin_log:ids:<day>` (lesson keys, at most 150 a day, the kind-routing total and byte caps, 14-day window, restarted on a `RULES_VERSION` change). Each id entry also carries `at` (UTC time) and, when the pass has a session, `sk` (the first 12 hex characters of SHA-256 over the session key), and `memory_origin_log:control:<day>` keeps a control sample of the lessons the gate keeps (`{key, rules, sk, at}`, `memory_shadow_trace.add_control`: about 1 in 10 kept keys by hash, at most 20 a day, the same total and byte caps, stopped with the shadow window, never writing the window key). Readers accept entries without `sk` and `at`. No text is logged. Each log write is its own transaction under the pass's publication hold; it never fails a pass or a write.
- **Lesson tier policy** (`memory_tier_policy.py`, setting `memory.lesson_tier_policy`, default `off`; `shadow` and `enforce` are opt-in). Runs right after the lesson origin gate, on the answer it returned, over the same rows (`_prompt_rows(chunk)`); the mode is read once per pass so the prompt and the policy agree. Under `enforce` a new consolidation lesson with no tier is stored `on_topic`, and an `always` lesson stays `always` only when its quote is backed: `quote_check` passes (after NFKC normalization, case folding and whitespace collapse the quote is a substring of one row `classify_turn` calls human that carries no relay marker, and it holds at least three tokens of the shared relevance tokenizer), and `support_score`, the cosine between the store embedder's vectors of the quote and the rule (`VectorMemoryStore._cosine_sim`, computed off the event loop), is at least `SUPPORT_COSINE` (0.6). Vectors, not shared tokens, because the person often writes in another language than the rule; 0.6 was set on 16 hand-made pairs with the bundled qwen3-embedding-0.6b (quotes that state the rule 0.61-0.98, unrelated pairs 0.26-0.53) and is re-tuned from the shadow support buckets. With no embedder or no vector the score is `None` and no quote backs its rule. Every other lesson becomes `on_topic`, and every lesson but a backed standing rule, a model-tagged finding included, is written without its NOT-clause (so an exact-rule match cannot enrich a stored standing row); none is dropped. `QUOTE_INSTRUCTION` is added to the lesson schema only when this flag is `enforce`; under `off` and `shadow` the prompt is today's byte for byte, whatever `memory.lesson_origin_gate` is. Under `shadow`, once the pass's writes are done and when the tier policy will log, one quote call (`quote_prompt`, through the pass's own `_call_llm` and store session) is shown only the `always` rules and the person's own unrelayed messages of the span, each cut to 2,000 characters, the oldest messages left out until the prompt fits 6,000 estimated input tokens (`quote_cut`), under a 120 s timeout, and answers `{"quotes": {rule id: quote}}`. Its quotes go through the same check and score, and the tier policy is re-read over the unchanged answer for its log only. No call is sent for a pass with no `always` lesson or no message from the person (every quote is then `absent`); a failed, timed-out or malformed answer leaves those lessons `unmeasured`. The shadow call shows the model only the person's messages, while enforce's model reads the whole span, so shadow's pass rate can run a little above enforce's. A messaging-channel session is not gated or logged. `learn_add`, dashboard and CLI writes are not gated, and no stored row changes. The log mirrors the origin gate's in `memory_meta`: `memory_tier_log:counts:<day>` (`{mode: {consolidation: {passes, lessons, unstated, always, quote_present, quote_pass, quote_fail, backed, unmeasured, demoted, support_<bucket>, quote_calls, quote_call_failed, quote_cut}, reteach: {checked, matched}}}`, buckets `none`, `<0.4`, `0.4` ... `0.9`; pruned past 400 days) and, in shadow only, `memory_tier_log:ids:<day>` (lesson keys tagged `consolidation` or `reteach`; a consolidation entry adds `quote` (`unstated`, `absent`, `fail` or `pass`) and a passing quote's `support` bucket; the same caps and window). `RULES_VERSION` is 2 since the quote call and the support check; the first counter write under it stamps `rules_version` and `rules_changed_at` and clears `shadow_started_at`, so the report starts a new window and the first shadow id write opens the id window, with the same `sk` and `at` fields and a `memory_tier_log:control:<day>` sample of the lessons the policy keeps in their tier. Under shadow the `/api/lessons` route, before `write_lesson`, compares the new rule's vector with the stored vectors of the logged would-be demoted keys (`record_reteach`); a cosine above 0.85 counts as a re-teach. A dashboard or CLI write is checked; an internal-auth (agent) write only when `triggering_turn` of the caller's slot is human. No text is logged; a log write never fails a pass or a write.
- **Fact origin gate** (`memory_fact_origin_gate.py`, setting `memory.fact_origin_gate`, default `off`; `shadow` and `enforce` are opt-in). Runs right after the lesson origin gate, on the answer it returned, over the same rows (`_prompt_rows(chunk)`), and reads the same turn classes (`memory_origin_gate.has_human_turn`); there is no second detector. It reads every semantic item whose key starts `pref.` or `user.` (a write or a delete), not only the first `_MAX_SEMANTIC_PER_CONSOLIDATION`, because the writers drop unseen deletes before they take that window, and the V1 `preferences_update`. Under `enforce`, a span with no human turn has those items dropped from the answer and `preferences_update` removed, so neither write path (V1 writer, member `apply_consolidation`) nor the preferences file sees them; every other item is unchanged. `project.*` facts, `projects_update` and episodic items are not gated: most are written from agent chats and carry findings, and they make no claim about the person. A span with a human turn keeps every item; a messaging-channel session is not gated or logged, for the origin gate's reason; incognito and temporary transcripts never reach consolidation. `off` reads nothing and hands back the answer object; `shadow` hands it back too and logs. The log mirrors the origin gate's in `memory_meta`: `memory_fact_origin_log:counts:<day>` (`{mode: {pref|user|preferences_file: {passes, no_human, facts, gated}}}`, pruned past 400 days) and, in shadow only, `memory_fact_origin_log:ids:<day>` (the held-back keys, at most 150 a day, the kind-routing total and byte caps, 14-day window, restarted on a `RULES_VERSION` change) with the same `sk` and `at` fields, and a `memory_fact_origin_log:control:<day>` sample of the gated-kind keys it keeps. No value text is logged; a log write never fails a pass or a write. The external memory provider path and agent tool writes of `pref.*` are not gated.
- **Private lesson dedup** (`memory_lesson_dedup.py`, setting `memory.member_lesson_dedup`, default `off`; `shadow` and `enforce` are opt-in). Identity is `memory_item_identity.same_item`, the one rule a render fold and maintenance are to reuse: same scope (`repo_scope`) and tier (`on_topic` is findings; `always` and untagged are the rule tier), then equal normalized rule text (NFKC, casefold, whitespace collapsed; the NOT-clause is not part of identity, as in `_lesson_row_text`), else both stored vectors of the store's width, finite and non-zero, from the recorded embedding space (`embedding_space_sig` plus the space generation), at cosine >= `SAME_ITEM_COSINE` (0.95). Anything missing is not a match. `leader_fold` compares each row only with leaders kept so far (never single-link), and a `user_explicit` row is always a leader and never folded. In `apply_consolidation` (passed `lesson_dedup_mode` by the pass), a lesson whose key has no live row is checked against the lessons the rule block would serve (`text_leader_in_transaction`; both leader pools go through `servable_lessons`, which applies exactly the renderer's `_eligible_rows` and `_renderable_lesson_text`, so a forgotten, expired, withheld, volatile or badly scoped row never leads): a textual copy is counted, and under `enforce` not written (receipt `lessons_merged`), unless it carries a NOT-clause the stored row lacks. Each newly created lesson key joins `memory_dedup_log:pending` (at most 200, oldest dropped). After the lesson backfill, `backfill_missing_embeddings` calls `resolve_pending` on a V2 store: older live lessons are leader-folded, then each pending row with a vector is compared with those leaders; a match retires the NEW row under `enforce` through `_record_mutation(..., metadata={"status": "superseded"}, operation="supersede")` with source `member_lesson_dedup`, and the leader is untouched. A row already named in an injection receipt of this store since it was queued is not retired; an unreadable receipt directory, or more than 32 MiB of shards, counts as served. Only dashboard turns write receipts, on a worker thread, so a row a CLI, task-runner or incognito session was given, or one a turn is given during the sweep, can still be retired (its leader stays served; the revision restores it). A row with no vector after two days leaves the queue unchecked. The queue is re-read inside the sweep's transaction, so entries a consolidation added during the receipt scan wait for the next sweep. `has_pending_embeddings` reports the queue row, and the retired marker only while the flag is `off`. With `memory.writes_enabled` or `memory.persistence_enabled` off the sweep changes nothing. With the flag `off` the sweep (or, while no embedding model is ready, the gateway repair visit through `rollback_if_off`) drops the queue and, when `memory_dedup_log:retired_at` is set, calls `restore_retired`, which un-deletes every row whose latest revision is still that retirement and whose value is unchanged, recording a `restore` revision: rollback is the flag off. A textual copy that shadow counted is not queued for the vector step. The log mirrors the origin gate's in `memory_meta`: `memory_dedup_log:counts:<day>` (`{mode: {lessons, text_folds, checked, vector_folds, served, kept_for_clause, expired}}`, pruned past 400 days) and, in shadow only, `memory_dedup_log:ids:<day>` (`{key, leader, step, rules}` plus `at` and, for a consolidation fold, `sk`, at most 150 a day, the kind-routing total and byte caps, 14-day window restarted on a `RULES_VERSION` change), and a `memory_dedup_log:control:<day>` sample of the new lessons a pass wrote unfolded. The consolidation log is written inside the span's transaction under a savepoint. In a V1 store, `write_lesson` counts its cosine merges (the outranking pre-pass and each landed newest-wins supersede) as `default_cosine_merges` and those below 0.95 as `default_below_same_item` when the flag is `shadow` or `enforce`, in its own transaction; no merge changes. No text is logged.
- **Dreaming, propose only** (`memory_dream.py`, setting `memory.dream`, `off` default, `propose` opt-in; unknown values read as `off`). With `off` the gateway's memory repair loop (`_repair_member_memory`) calls `gateway_visit`, which reads the flag and returns; nothing else is read or scheduled. Under `propose`, off the loop, the visit re-reads its gates at most every 300 s (sooner when `kirocrew memory dream run` left `memory-dream.request` under the data home), returns with `memory.writes_enabled` or `memory.persistence_enabled` off, and returns while `person_turn_running` holds: the gateway's turn census `_in_flight_work_counts` (the one a restart waits on) counts a running turn (a provider's `has_active_turn()` on any channel's session, a dashboard slot task or a `_session_tasks` entry), or a message is queued (`quiescence.queued_message_count`, which leaves out an idle chat's saved queue of restored cards nobody chose, since it waits for a person); a failed probe reads as busy, and a background turn (cron, subagent, task runner, workflow or worker chat) also counts as busy. It then takes `memory-dream.lock` under the data home without waiting (`try_acquire_lock`), consumes the request, and visits each already-open store (`open_stores`: the named-store cache plus the gateway's default store, skipped while the boot migration owns it). An automatic run of a store needs `due`: no automatic run today (UTC), at least 24 h since the last completed run, and 20 live `lesson.*` rows past the watermark or 5 distinct `conversation_id`s in `episodic_memories` since that run; a manual run skips only these. `run_store` reads up to 2,500 (`ROWS_PER_RUN`) live `lesson.*` and `project.*` rows past the `(updated_at, key)` watermark in `memory_dream:state` (a backlog walks over several daily runs through the same watermark; a caught-up store reads only the rows written since), plus the lessons `servable_lessons` admits as the comparison pool, in batches of 50, stopping at the next batch boundary when a chat turn starts or after 600 s; the watermark advances over completed batches only, and `last_completed_at` is set only when the slice finished. Row scanning spends no model tokens; the model step's 20,000-token cap is per run whatever the row budget, and after the first batch a pair that does not fit the tokens left stops the run before its batch (`stopped: budget`) so the next run asks about it. Candidates (`find_candidates`), each row in at most one, rows already in an open proposal excluded: `exact_copy` / `near_duplicate` from `leader_fold` over the pool (the leader stays, the folded rows are `changes`); `uncertain_merge` for two leaders of the same scope and tier at stored cosine 0.90 up to 0.95, sent to the consolidation provider through `HistoryConsolidator._call_llm` with `merge_prompt` (rules quoted as JSON data), within 20,000 estimated input tokens a run (`len // 3 + 1`); `work_state` for a `project.*` key naming a PR, issue, CI, branch, round, SHA, status, next step, blocker or worktree, except a key whose only such words are topic words (`_STATE_WORDS` minus `_STATUS_WORDS`) and that ends in a decision, rule, gate, contract, policy, approval or similar word (`_DURABLE_HEADS`) with no status word and no number, which is a lasting fact (an owner spot-check found such keys among the wrong `work_state` proposals); `numbered_family` for two or more `project.*` keys equal once every digit run is `#` (review only, no `changes`); `legacy_tier` for a servable rule-tier lesson that is neither L1 (`user_explicit`) nor L2 (has `user_quote`), proposed as `on_topic`; `mislabeled_l1` (`is_mislabeled_l1`) for a `user_explicit` lesson whose value is a plain string, whose key is not `learn_add`'s `lesson.<12 hex>`, created before 2026-09-10 (`MISLABEL_BEFORE`, when #9778 stopped history consolidation from storing `confidence: 1.0` semantic items as `user_explicit`), with a state marker in the key (`_STATE_KEY_RE`: `pr<N>`, `_status`, `_complete`, `_fix`, `root_cause`, `deployed`, `implemented`, an 8-digit date) or the text (`_STATE_TEXT_RE`: a PR or issue number, a SHA, a PID, a check count, OPEN/MERGED/CLOSED, `rebased`, an age, a month-day date, `fixed in`, `implemented`, `deployed`, `complete`, `root cause`), proposed as a relabel to `source: consolidation`, `applies: on_topic`; unlike the other rules it reads the whole servable pool once a run, first, so rows the watermark passed long ago and a store whose batch fills the list still get it (its list-full mark is the starting watermark). L1 and L2 rows are leaders that are never folded and never reach the model. `persist` re-reads the cited rows inside one `BEGIN IMMEDIATE` transaction and runs the pure `gate`: refused for an id the run did not read (`unread_id`), a row no longer live (`not_live`), a model proposal citing outside its pair (`outside_model_group`), a change to an L1 or L2 row (for `mislabeled_l1`, a row `is_mislabeled_l1` no longer gives) or an `uncertain_merge` citing one (`protected_row`), an empty merge, a merged sentence with a P4 token (`_relevance_tokens`) absent from both rules (`new_content_word`), or a row already in a passed proposal (`row_in_another_proposal`). Before that, `recheck` drops each open proposal whose cited row is gone (`gone`), was updated after the entry's `seen` stamp (stamped under the same store-lock hold as the run's batch read, so an edit made after that read counts and one the batch already holds does not; an older entry without one uses its run's receipt, and counts as changed once that receipt is gone) (`changed`), would change a row now L1 or L2 (`protected_row`), or is a `work_state`, `legacy_tier`, `numbered_family` or `mislabeled_l1` entry `is_work_state_key`, the servable rule tier, `family_of` or `is_mislabeled_l1` no longer gives (`no_longer_qualifies`); the run also rechecks at its start so those rows are not held as claimed. Passing entries `{run, kind, keys, changes, gate: pass, seen, source?, applies?, text?}` join `memory_dream:proposals` (at most 500 and the kind-routing 1 MB byte cap; when a passing proposal does not fit, the oldest entries of earlier runs roll off until it does, counted per kind as `rolled_off` in the receipt and `rolled_off_<kind>` in the day's counters, beside `dropped_<reason>`; a rolled-off entry is a report entry only and no memory row changes; only when this run's own entries fill the list are it and every later candidate counted as `list_full`, the watermark goes back to the start of that candidate's batch and the run is not completed (`stopped: list_full`), so the next run reads that batch again; a full list never stops the scan; one proposal over the byte cap on its own is refused as `too_large`); the run receipt (counts, stop reason, model calls and tokens, refusals by reason with up to 50 id samples, no row text) joins `memory_dream:runs` (last 30), and `memory_dream:counts:<day>` is pruned past 400 days. The transaction writes `memory_meta` only: no `semantic_memory`, episode, event, revision or record-metadata row changes, and nothing in the list is applied. `kirocrew memory dream list` reads the list through a `mode=ro` connection.
- `"semantic"` array → `_write_semantic()` for each (max 20 per consolidation), always under `source="consolidation:<key>"`. An LLM confidence claim never grants `user_explicit` authority, so the conflict rule protects genuine user-stated facts. Extracted lesson writes likewise retain their automatic consolidation source in both versions. A default-store lesson also records its session as the record metadata `source_ref` `consolidation:<key>` (`write_lesson(source_ref=...)`); its `source` column stays the bare `consolidation`, so no reader that compares `source` changes, and a row written without a session keeps the bare form.
- `"episodic"` array → `write_episodic()` for each (max 10 per consolidation)
- V1 alone retains Markdown dual writes while `config.memory.migrated` is false. V2 publishes all learned changes and its source-span receipt in one SQLite transaction.

The store's `algorithm_version` selects the update policy. V1 keeps its existing
confidence and source precedence, direct consolidation deletion, same-value
refresh and automatic lesson source. Semantic consolidation keeps its automatic
source even at confidence 1.0. V1's audit log remains best effort.
Member V2 keeps inferred changes and deletions as review proposals unless a
correction has matching revision and transcript evidence. Its consolidator
retains the actual automatic source and supplies record metadata and correction
evidence fields. Only explicit member database admission selects V2; an existing
legacy named store continues to use V1. Consolidation captures the session
execution context before yielding and refuses incognito or temporary learning
before reading transcript bodies, opening learned memory or billing a model.

### Dashboard Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/memory/preferences` | Read the markdown preferences document |
| PUT | `/api/memory/preferences` | Overwrite it (gated — see below) |
| GET | `/api/memory/projects` | Read the markdown projects document |
| PUT | `/api/memory/projects` | Overwrite it (gated). The file keeps every byte, but session startup injects only its first `_MEMORY_PROJECTS_CAP` characters (`context_assembly/budget.py`) and marks the cut `…[truncated] (N chars omitted)`; a save past that cap still answers 200 with `warning` and `overflow_chars` beside `ok` (`memory.projects_cap_overflow`), and `MemoryStore.write_projects` logs the same overflow |
| GET | `/api/memory/history` | Read today's editable V2 document or V1 recent daily summaries |
| PUT | `/api/memory/history` | Overwrite today's summary file (gated). On V1 a document that still ends with the earlier days exactly as the GET showed them writes only the text before them (`memory_history_edit.today_part_of_aggregate_edit`), so a save never copies earlier days into today; any other document is written whole |
| GET | `/api/memory/semantic` | List all semantic entries |
| PUT | `/api/memory/semantic` | Create/update (validates key, allowlist, injection; gated) |
| DELETE | `/api/memory/semantic/{key}` | Tombstone + log event (gated). Optional JSON body for `kirocrew memory forget`: `expect_value_json` (compare-and-delete, 409 `value_changed`) and `superseded_by` (must be live and differ from the key: 409 `superseded_by_absent` / 400 `superseded_by_self`); other fields 400 `invalid_forget_body`. The dashboard sends no body |
| GET | `/api/memory/events` | The write log, filtered by `event`/`kind`/`source`, `q`, `since`/`until` and `order`, one page with `total`, `has_more` and exact per-value `facets` (`memory_audit.list_events`) |
| GET | `/api/memory/graph` | Memory as nodes and edges for the legacy graph API: preferences, projects, recent history, at most 200 semantic rows (first by key, lessons excluded, read on the key index) and the 200 newest lessons; `partial` (`{"semantic": bool, "lessons": bool}`) says which capped population left rows out. No longer read by the dashboard |
| GET | `/api/memory/graph/overview` | The store's laid-out clusters (centre, radius, count, topic label), the layout's bounds and counts, `layout` and `revision` (`memory_graph_layout_api._nodes_revision`, which moves whenever a node page could differ), or `{"status": "building"}` |
| GET | `/api/memory/graph/nodes` | The nodes whose layout point lies in `bbox` (`x0,y0,x1,y1`), optional repeated `kind`, paged by `cursor` with `limit` up to 2,000; each carries `ref`, `record` and `weight` (recall's weight, `episodic_search.recall_weight`) |
| GET | `/api/memory/graph/search` | Laid-out points matching the Memories list's default word search for `q` (`meaning: false`); optional `kind`; each match carries `x`, `y`, `cluster` and `score: 1`; at most 50,000 matches plus the `total` |
| GET | `/api/memory/graph/select` | How many nodes lie in `bbox` for the optional `kind`s, the count behind "N selected"; with `q`, only the matches `/api/memory/graph/search` returns (its first 50,000) count |
| GET/PUT | `/api/memory/settings` | Consolidation settings; see the memory settings card above |
| GET | `/api/memory/carve` | Filter or count one crew store by carve facet. Query: the five facet names, `kind`, `count_by`, `limit`, `offset`, plus the shared `?store=`. Absent, it reads the global store; present, it is owner-gated like every other store-scoped route. 409 `facets_unsupported` on the v1 lineage, 400 `unknown_facet`, 400 `invalid_pagination`, 503 `store_unavailable`. Every answer echoes the `store` it read. See [Who reads a facet](#who-reads-a-facet) |
| GET | `/api/memory/episodic` | Paginated episodic list |
| GET | `/api/memory/episodic/search?q=` | Search episodic memories |
| DELETE | `/api/memory/episodic/{id}` | Tombstone episodic entry (gated) |
| GET | `/api/memory/stats` | Counts, index size, provider status |
| GET | `/api/memory/embedding-status` | Embedding health, download and re-embed progress; see **Dashboard Enable Flow** above |
| POST | `/api/memory/enable-embeddings` | Owner-only. Start or retry embedding setup; see **Dashboard Enable Flow** above |
| POST | `/api/memory/embedding-model` | Owner-only. Validate or apply a local embedding model; see **Dashboard Enable Flow** above |
| POST | `/api/memory/disable-embeddings` | HTTP 410 compatibility stub for older clients — embeddings are always-on; the current frontend does not call it |
| POST | `/api/memory/migrate` | Migrate markdown → structured memory (gated) |
| POST | `/api/memory/import` | Import from JSON export (gated) |
| POST | `/api/memory/promote` | Promote repeated episodic patterns to semantic facts, tombstoning the rows folded in (gated) |
| POST | `/api/memory/consolidate` | Trigger consolidation for one session. Gated on the caller like every write, and additionally on the TARGET: the body's `key` is resolved through `resolve_session_memory_mode` (live slot first, then the persisted execution record and transcript header) and a temporary or incognito target is 403 `restricted_target_session` (the body carries the target's `mode` as a field, which the Memory tab's tally names) before the running claim or any other work. A channel transcript reaches the route as its filename stem (`slack_<ts>`), so the stem is first unfolded to the thread's live key through the session map (`channel_key_for_stem`) and the thread's flag is read there. When that live resolution does not refuse, the route reads the transcript header under `key` exactly as `_consolidate` does (`get_metadata`, the mode normalized), so a stem the map cannot unfold, or an entry the map no longer holds, is refused from its header here instead of answering 200 for a pass the consolidator refuses. A key no record calls restricted proceeds |
| GET | `/api/memory/context-preview?q=` | Preview injected semantic + episodic context, plus `session_start.parts` (`[{family, text}]`, family `memory`, `lessons` or `provider`): the blocks a session start admits from the store with `q` as its first message, from the session-start build itself |
| GET | `/api/memory/observability?q=` | `stats` + `rejections` + `context_preview`, plus `reads` — the read-volume counters (see above). `reads` is resolved LAST, so it INCLUDES the reads this request itself performed; that is what lets a caller issue the same `q` twice and compare the two objects |
| GET | `/api/memory/recall?q=` | V2 task recall with evidence. Explicit `store` requires the dashboard owner; the authenticated MCP path uses the owning session's canonical execution context and requires memory reads to be allowed. Invalid or unavailable member memory returns an explicit error |
| POST | `/api/memory/seed` | Owner-only selective copy. Body: destination `store`, `source_store`, and 1–50 unique `{kind, id}` items. Destination must be V2; V1 and V2 sources are read-only inputs. Each response item reports imported, existing or rejected with its reason |

**The memory-mutation gate ("gated" above).** Every route that writes durable
memory runs one cascade, `_memory_write_gate` in `dashboard/handlers/memory.py`, in
this order:

1. `require_owner_dashboard_request` — a non-owner is refused on every durable-memory
   write, whatever `?store=` names.
2. `?store=` resolution (`resolve_requested_memory_store`), skipped for
   `memory.consolidate`.
3. `_recognize_session(state, sk, operation, blocks_persisted_mode=is_incognito_transcript)`
   — the shared session-recognition probe documented in
   [learn-cron-dashboard](learn-cron-dashboard.md). 400 `missing_session_key` with no
   header, 400 `unknown_session` for a key that matches no live slot, restricted-key
   entry, channel namespace, or persisted transcript.
4. `_is_restricted_session(state, request)` — 403 `restricted_session` for an
   incognito or temporary slot.

The session halves (3 and 4) are load-bearing and neither substitutes for the other: the
restricted-mode check answers `False` for a key it has never seen, so on its own a
forged or never-established `X-Session-Key` reaches the write. Every refusal emits a
SEL `log_api_access` record (`outcome="denied"`, `source="dashboard"`, `resources`
`missing_session_key` / `unknown_session` / `restricted_session_block`) under the
route's own operation name (`preferences.write`, `projects.write`, `history.write`,
`semantic.write`, `semantic.delete`, `episodic.delete`, `memory.migrate`,
`memory.import`, `memory.promote`), and every non-2xx body carries a machine-readable
`code`.

Gateway-created child context retains privacy mode in the same canonical execution
record as member/store identity. Temporary skips database opening and lesson reads;
Incognito permits reads but refuses durable learned changes. A continuation retains
its recorded mode and member; it never infers them from a provider template.

The matching GET on each markdown route is a **read** path and deliberately skips
the session-mode gate, since gating it would blank the Memory tab for every session the
probe cannot recognise. It still takes the store resolver's owner-or-teammate check
for a dashboard session.

All three document GETs redact credential and unsafe-URL shapes before returning
`content`, with `content_redacted` identifying any transformation. A transformed
document is read-only in the dashboard so a whole-document Save cannot overwrite
hidden source bytes with display placeholders. Existing stored content stays intact.
The server also refuses its replacement with `409 memory_document_redacted`.
Clean documents stay editable. V1 preferences/projects reuse their in-lock baseline
comparison; V2 performs admission inside its existing private-profile validation
lock. V2 history GET returns today's database content, and PUT compares that
exact target under the same cross-process append lock as consolidation. V1 keeps
its recent-history aggregate and uncached aggregate comparison. Both replace
only today's file. Retained V2 aggregate reads remain available through
`read_recent_history` and the structured history reader; daily editing does not
copy earlier files into today or change their bytes. Previously saved duplicate
content is not automatically removed. A changed baseline returns
`409 memory_document_changed` without writing. A V1 preferences or projects file
that is not valid UTF-8 answers GET and PUT with `409 memory_document_undecodable`
naming the `file`, and is never overwritten. The same V1 Markdown files degrade per reader: the read-modify-write readers (`read_preferences`, `read_projects` for an edit) decode strictly and raise; the every-turn context build and the activity index skip an undecodable or refused section with a warning; `rebuild_index` skips a non-UTF-8 file and leaves the existing index intact when the read gate refuses a path; and a history listing or prune on a linked root lists nothing, so it deletes nothing. The editor preserves drafts on a
refusal and disables writes during a failed or pending confirming read. These are
shared dashboard safety changes; V1 context, retention and consolidation policy
remain separate from this document response contract.

V2 owner document writes preserve submitted line endings after existing project
document normalization. Unchanged GET/PUT round trips cannot accumulate carriage
returns on Windows. V1 retains its existing text-write newline behavior.

### Which store a dashboard route reads (`?store=`)

These routes take an optional `?store=<name>`: the three markdown GET/PUT pairs,
semantic GET/PUT/DELETE, episodic list/search/DELETE, `stats`, `events`, `carve`,
`import`, `context-preview` and `observability`. One resolver answers for them,
`resolve_requested_memory_store(request, state, operation)` in `handlers/_shared_memory_stores.py`,
and the two tiers it hands back are `markdown_memory_for_store` (preferences,
projects, daily history, FTS) and `vector_memory_for_store` (semantic, episodic,
lessons). `migrate` validates the selector and refuses named stores because legacy
Markdown migration belongs to Global V1. `promote` selects the requested store
and refuses V2, whose experiences are not automatically promoted or retired.
Because a promotion tombstones every row it folds, `promote` bounds its thresholds
before it runs (`dashboard/memory_request_bounds.py`, each change logged as a warning):
a `min_count` below 2 runs as 2 and a `min_sim` at or below 0 runs at the 0.75
default. Any other number, NaN included, is forwarded as sent. A non-numeric threshold
is a 400.
`PUT /api/memory/semantic` clamps a numeric `confidence` to `0..1` (an integer too
large for a float included), stores `true`/`false` as 1.0/0.0, and stores 1.0 for
NaN or a non-number, as it does for a missing one.
`consolidate` follows the canonical execution record of its target session and verifies
the caller's authority over that session; a store selector cannot retarget it.
Embedding configuration and `settings` remain installation-wide controls.

| Caller sends | Store read | Gate |
|---|---|---|
| no `?store=` | the global store, preserving the existing dashboard default | owner or admitted teammate for a dashboard session; private internal callers cannot borrow Global authority |
| `?store=default` | the global store | owner |
| `?store=<declared silo>` | that silo | owner |
| `?store=<undeclared or malformed>` | nothing — 404 `unknown_memory_store` | owner |

Parameter presence requires the owner gate. An absent parameter selects the
global store, refuses a dashboard session that is neither the owner nor an admitted
teammate (`require_owner_for_dashboard_caller`; an App Kit token keeps its own controls),
and still verifies private internal caller authority; an unverified `X-Session-Key`
cannot select a named store through another session's binding. Agent context injection
and consolidation resolve their own trusted session metadata separately from this HTTP
contract. A present parameter explicitly selects a store and takes
`require_owner_dashboard_request`, which needs the dashboard-user claim
(`request["app"] == ""`, which refuses an App Kit token too) and a non-empty
`request["user"]` that is the configured owner. `token_auth_middleware` publishes that
key on the cookie/query-token path ONLY and
never on its `X-Internal-Secret` branch, so the gate excludes an agent POSITIVELY:
kiro-cli, the MCP servers and subagents authenticate as the installation and carry no
identity to present, so they fail a check for "the caller proved it is the dashboard
owner" rather than being recognised and refused. Gating on presence rather than on
"the name differs from my binding" is deliberate: `?store=default` names the
operator's own global memory, which a mismatch rule would wave through for any unbound
caller. Full argument, with the audit record: [security](security.md).

**An undeclared name is a 404 and never a degrade.** `resolve_store_path` degrades an
unknown name onto the default store, so answering it would render the operator's own
preferences, semantic rows and stats under the label of a store that does not exist,
and the response would look like it worked. A malformed name gets the same 404 as an
unknown one, because telling them apart would report whether a given name is declared
to a caller that has not passed the gate.

`vector_memory_for_store` answers `None` for a silo whose vector tier cannot be stood
up, and every route reports that as 503 `store_unavailable`. Never a fall back to the
global store: serving the operator's own memory under a crew's name is invisible in
the response, which is the one failure the file boundary exists to prevent.

Adding the parameter changes no write authorization. Every PUT/POST still runs
`_memory_write_gate`, so a store-scoped write is gated twice — the session cascade above
decides whether this caller may write durable memory at all, the owner gate decides
whether it may aim that write at a store it is not bound to. On a PUT the store is
resolved FIRST, and that precedence is deliberate: naming another store is the
operator's question, so a caller that may not ask it should not have its body read
either. With no `?store=` the resolver refuses only a dashboard session that is neither
the owner nor a teammate, so for everyone else such a PUT still meets the write gate first. Because a refusal is audited under the route's own
operation, the READ paths carry names too (`preferences.read`, `projects.read`,
`history.read`, `semantic.read`, `episodic.read`, `events.read`, `stats.read`,
`carve.read`), the names an owner-gate denial on a GET is audited under.

The dashboard document editors enable editing and Save only after their own store-scoped
read succeeds. A pending or failed read is not an empty document and must never become
a replacement write. A successfully loaded empty document remains editable. The textarea
stays editable during a save; completing that save clears only the draft actually sent,
so newer keystrokes survive the response. Switching stores remounts the editor.
The carve, retired and backup cards each use a distinct card-and-store React key,
preserving that remount behavior without duplicate sibling keys.

The agent-facing `/api/lessons` routes use a separate, authenticated session-binding
contract: `resolve_lesson_memory_store` permits a named store only for requests carrying
the middleware-established `internal_auth is True` marker or a verified dashboard owner.
Non-owner dashboard and App Kit tokens cannot select another session's silo through
`X-Session-Key`, including for listing, creating and deleting lessons. A raw internal-secret
header is not authentication evidence. Global/workspace lessons keep their existing gates.

### Store administration (`memory_admin.py`)

`memory.py` serves the CONTENTS of one store; this module answers the operator's
questions ABOUT the stores. **Every route here takes the owner gate
UNCONDITIONALLY, not on the parameter's presence**, because each one either
enumerates every silo or mutates a store — and because a route gated on presence
alone would become reachable by a non-owner simply by omitting `?store=`. The
routes that also take a store still run it through
`resolve_requested_memory_store`, so the declared-name rule has one implementation;
the unconditional gate is the stronger check layered in front of it.

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/memory/stores` | Enumerate every store for the picker: `name`, `is_default`, `lineage` (`v1`/`crew`), `exists`, `semantic_count`, `episodic_count`, `lessons_count`, `facets_supported`, `backup_count`, `newest_backup`. Takes no `?store=` — it answers for all of them. One exception: a crew (V2) store whose `owner_member_id` no living member holds — a deleted member's retained store — is omitted, because no content route can read it (every request fails the member lookup) and listing it would give the picker a row whose every click is a 503. The record itself stays in `memory_stores` (its member id is reserved), so `kirocrew memory backups`, which walks every declared store, still lists it. `kirocrew memory backup` does not copy it (it backs up active stores only), and `kirocrew doctor` does not report it (its memory-binding check walks only living members) |
| GET | `/api/memory/ownerless-stores` | The kept V2 stores the picker omits that a new crewmate can start from: `name`, `former_owner` (the name the deleted Bot showed, which the delete stamps on the record as `former_owner`; else its `owner_member`; display only). A store whose directory is gone, or cannot be resolved (one redirected through a link), is left out. Owner-gated; reads config only, never a store's contents |
| GET | `/api/memory/retired?store=&limit=&offset=` | Episodes a semantic write superseded, newest first: `id`, `text`, `superseded_by`, `retired_times`, `ts`. 400 `invalid_pagination` |
| POST | `/api/memory/retired/restore` | Body `{"id", "store"}` — clears the tombstone in place. 400 `invalid_episode_id`, 404 `unknown_retired_episode` for an id that is not a restorable retirement in that store |
| GET | `/api/memory/backups?store=` | That store's hot copies: `name`, `size_bytes`, `taken_at` |
| POST | `/api/memory/backup` | Body `{"store"}` — take one now; `{"backed_up", "skipped", "pruned", "failed"}` |
| POST | `/api/memory/restore` | Body `{"store", "name"}` returns `{"ok": true, "superseded": null, "pending": true, "restart_required": true}` for both versions; startup performs activation. 400 `invalid_backup_name` for a name outside the store's backup directory, 404 `backup_not_found`, 409 `restore_refused` for integrity or pending-restore conflicts. Staging changes no live memory |

- **A POST names its store in the BODY, under the same `store` key the query string
  uses.** One spelling for both transports, read only by `_admin_store`: a second
  spelling is how one route starts answering for a store the seam never resolved. The
  body is consulted first and the query resolver handles the absent case, so a POST that
  names no store still lands on the global store.
- **The store list is best-effort PER STORE.** A store whose file is missing or
  unreadable reports `exists: false` with NULL counts and does not fail the response,
  because one damaged silo would otherwise hide every healthy one from the picker —
  the same fail-soft-per-store rule the injection audit and the backup sweep follow.
  `exists` answers "are the counts beside this real", so it is false both for a store
  nobody has written yet and for a file carrying no product table; nulls rather than
  zeros, because three zeros read as "this crew remembers nothing" and send the
  operator looking for the memory instead of for the file. The backup summary is
  independent of the counts, so an unreadable `backups/` directory costs only that
  half. Order comes from `declared_store_names()` (default first, then sorted) and is
  not re-sorted here: two passes over one install that disagree on order are how the
  picker and a report stop describing the same list.
- **The probe opens each store READ-ONLY, and resolves-then-confirms its path.** A
  read-only URI (built by the shared `sqlite_uri.read_only_uri`, so a `?` or `#` in a data-home
  path cannot truncate it into a different database) because opening a silo read-write
  to count it would CREATE and migrate the very file whose absence the row is
  reporting; and `owned_store_path` rather than a bare `resolve_store_path`, which
  degrades an unknown name onto the default store and would count the operator's own
  memory under a silo's name.
- **`lineage` and `facets_supported` are read from the FILE, never from the name or the
  config.** They come from `detect_lineage` over that store's own schema (see
  [Two schema lineages](#two-schema-lineages)), so the picker cannot offer a carve the
  file cannot serve: a silo whose `memory.db` predates the crew lineage is v1 forever,
  and `facets_supported: false` is what tells the UI to say so instead of rendering an
  empty carve that reads as "this crew remembers nothing".
- **A backup is addressed by NAME, never by path.** The listing returns the stamped
  basename, currently `memory.<stamp>-<UUID>.db` (`.db.gz` once a newer copy exists)
  and also the supported legacy `memory.<second-stamp>.db`; a filesystem path would disclose the
  data-home layout, and for a silo the `memory_stores/<name>/` layout the fence exists
  to keep out of the browser. `POST /api/memory/restore` resolves that name INSIDE the
  store's own `backups/` directory, in the validate-then-re-check-after-composition
  pairing `memory_stores._named_store_dir` uses: the name must be a SINGLE path segment
  (checked on both separators, and refused BEFORE the join, because
  `Path(dir) / "/etc/passwd"` is `/etc/passwd` — an absolute right-hand side overrides
  the base), and the resolved path must then be EXACTLY the composed one. **Identity,
  not containment**, and the difference is the attack that survives a containment test:
  a link planted at the name is refused when it escapes the directory and ACCEPTED when
  it redirects inside it, which is enough to restore another store's file under this
  store's name. The directory itself is resolved first, so a root reached through a
  symlinked ancestor (`/tmp` on macOS) still passes.
- **Stores are declared in config, not created from the dashboard.** The dashboard
  exposes only the read `GET /api/memory/stores`; there is no create route. A declared
  name is validated by `memory_store_name_defect` (one predicate, in the module that
  owns the shape rule) when the config loads.
- **There is deliberately NO delete route either.** Undeclaring a store orphans its markdown
  tree, index and vector file, or destroys them, and a store's contents are the one
  thing here that cannot be rebuilt from another source. That needs explicit operator
  direction on the host, not a dashboard button whose confirmation dialog is the only
  thing between a mis-click and a crew's whole memory.

### CLI

The canonical command and flag inventory is in the [CLI spec](cli.md#member-memory-commands); this section records the memory-side behavior behind those commands:
- `carve --store <name>` — filter or count one store's rows by their carve facets; see [Who reads a facet](#who-reads-a-facet). Dispatched before the shared vector store is opened, because it opens the store NAMED on the command line rather than the default one. For a named store the existence check and the open are one `memory_store_namespace_lock` hold, as for `export --store`, and the hold ends once the store is open
- `show [preferences|projects|history]` — read the markdown layer through `MemoryStore` (all three targets when none given); `--format md|json` (json entries carry `path`, `updated_at` mtime in UTC ISO-8601, `content`), `--since YYYY-MM-DD` filters history days. Missing/empty files print as empty rather than erroring
- `search <query>` — searches BOTH memories and labels each section: the vector store's episodic recall, then keyword hits from the markdown layer's FTS5 index (`MemoryStore.search`, over `preferences.md` / `projects.md` / every `history/*.md`). `--layer vector|history|all` (default `all`); `--layer vector` reproduces the previous vector-only output exactly, and `--layer history` skips constructing the vector store entirely, the same way `show` does. The two indexes answer different questions — "where did I write this word" versus "what does this mean like" — so they are reported separately rather than merged into one ranking. `search_episodic` text-searches whenever `query_embedding` is None and does not auto-embed, so the vector section embeds the query in-process, blocking once on the model load (`_SEARCH_MODEL_LOAD_TIMEOUT_SECS`, 120 s) — a one-shot read cannot lean on the gateway's boot re-embed sweep the way a WRITE can. It degrades to keyword matching, naming the reason on **stderr** (stdout shape is unchanged), when the model is not downloaded (a one-shot CLI never kicks the download), when the store's vectors were produced by a different model, or when the model fails to load; and when the semantic pass returns nothing it retries the keyword leg once before reporting "No episodic memories found.", because the vector legs score only rows with a non-NULL embedding and deferred/imported/re-embed-pending rows are keyword-searchable only until the gateway's sweep reaches them
- `stats` — counts, embedded coverage (when rows lack a vector, a line under `Embedded:` names how many wait for the gateway's background re-embed sweep, so a just-imported store does not read as broken), FAISS accelerator status, audit event count, and a **`Reads (this process)`** block from `read_counters()` (rows + statements, then the semantic/episodic population-scan tallies). Labelled per-process because the CLI constructs its own store, so the totals describe only what this invocation read; the gateway's totals are the `reads` object on `GET /api/memory/observability`
- `export [--store <name>]` — vector-store collections; `--include-markdown` opts in a `markdown` collection (`preferences`/`projects` entries + per-day `history` list from `MemoryStore.markdown_snapshot()`) without changing the default payload shape. `--store` names one store, and as a READ it is admitted only against a database that already exists: a name with no database is refused rather than answered with an empty payload, and nothing is created. For a named store that check and the open are one hold of `memory_store_namespace_lock`, the lock `import` holds, so an export cannot recreate the empty database a running `import` removes; the hold ends once the store is open, so writing the payload never keeps another named-store operation waiting. `--include-markdown` together with a named store is refused. Named V1 stores read their markdown through the descriptor-pinned reader (`MemoryFiles._read_entry_bytes`, `O_NOFOLLOW` under the store's own root), so the refusal is not a fence that would read empty; it is kept as a conservative contract for moving a named store, where the markdown tree is not part of this verb's payload. The rows still export on their own. A V2 member store is opened through `declared_store`'s member admission, and its rows come out of the canonical relation with their facets
- `migrate` — one-time markdown → structured migration (preferences.md → semantic, history/*.md → episodic)
- `import <file> [--store <name>]` — restore from JSON export with full validation. `--store` is the one verb here permitted to CREATE a named store's database, so admission, the destination's version check, the absence check and the removal of a database this run created are one hold of `memory_store_namespace_lock`. When this run creates that file and no row lands, the file is removed and the refusal says the store still has no database; when the run is interrupted, nothing is deleted and the file is named, since rows may have been committed before the abort. The CLI store has no `embed_fn`, so imported episodes land without vectors; when `has_pending_embeddings()` is true after the write the summary says so (`_IMPORT_EMBED_NOTE`) and names `memory stats` for progress, rather than reporting a keyword-only import as complete
- A refusal raised past admission by whichever opener a verb took (a `ValueError` from member admission or the startup barrier, a SQLite error on a corrupt file) prints one `Error:` line on stderr and exits 1, never a traceback. `_memory_cmd` is that boundary; the refusals a verb prints itself are unchanged
- `kirocrew security audit` also scans vector memory for injection patterns

### Keyword search over the markdown layer

**Query escaping.** The query is treated as literal words, not FTS5 expression syntax. Tokens are quoted by `fts5_quote_tokens` in `_sqlite_compat.py`, the single escaping dialect shared with knowledge retrieval. Unquoted, `-` and `.` and a bare `AND` are FTS5 operators, so `PROJ-123` or `hooks.py` raises inside the driver and `MemoryStore.search`'s `except` turns it into `[]`, a silent "never written" for the likeliest queries. The join differs by surface on purpose: memory ANDs every token (a hand-typed query is deliberate), knowledge drops stopwords and ORs (natural-language recall).

**CJK segmentation is a knowledge-only behaviour today.** `_sqlite_compat.py` also exports `fts5_segment_for_index` and `fts5_cjk_match_groups`, the pair that makes a word inside a spaceless CJK run addressable (see `knowledge.md` §4), plus the two primitives both search surfaces share: `is_cjk_char` (the character ranges) and `script_runs` (the same-script split). Those two live there because session search needs them as well, and hand-maintained second copies would drift apart, so `history_search_query.py` re-uses both rather than restating them. Two product FTS5 tables share the root cause and only `items_fts` is fixed. `memory_fts` does **not** use them: it is created `tokenize='porter unicode61'` and still matches through `fts5_quote_tokens`, so a spaceless CJK memory query is one token matched against one token and recalls only an exact whole-run hit. The helpers live in the shared module rather than under `knowledge/` precisely so that surface can adopt them; it needs its own index rebuild and its own decision about AND-vs-OR semantics, which is why it is not done here.

**Empty index is not absence.** `MemoryStore.index_row_count()` returns the FTS row count, or `None` when the index cannot be read, so a caller can separate three states that `search` collapses into one empty list: unreadable, empty, genuinely no match. An unbuilt or unreadable index is reported as such rather than as "no match".

**No agent-facing tool.** The index is reachable from the CLI only. An MCP tool that reads memory on demand would have to enforce the temporary-session read boundary itself, and that boundary is not readable from an out-of-process stdio server: `memory_mode` lives on the dashboard's chat slot (`_ChatSlot`), while Slack and Telegram carry it in `privacy_mode.is_temporary`, and a temporary Slack thread writes no transcript metadata at all. Exposing the index to agents needs a governance capability scope, the way `learn_add` gates durable writes through `capabilities.memory_writes`, and that is left to separate work.

### Migration (`migrate_from_markdown`)

Parses legacy markdown files into structured memory:
- `preferences.md`: bullet points with `key: value` → semantic entries (confidence 0.85, source "migration"). Bare prefix keys get `.default` suffix.
- `projects.md`: project names → `project.name` semantic entries, details → episodic
- A leading UTF-8 byte-order mark on `preferences.md` or `projects.md` (a Windows "UTF-8 with BOM" save) is dropped before the bullets are read, by the migration and by `legacy_memory_present()`, so the first bullet migrates like the rest. Only one leading mark is dropped, and the migration's read stays strict (`MemoryFiles.read_text`).
- A `preferences.md` or `projects.md` that is not UTF-8 text (for example a UTF-16 save with its byte-order mark, Windows PowerShell 5.1's default) is skipped whole: the file is read before any of its rows is written, a warning names it and says to re-save it as UTF-8 and run `kirocrew memory migrate`, it adds 1 to `skipped`, and every other source still migrates. Only a decode failure is skipped this way; any other read error still raises. `legacy_memory_present()` counts such a file as legacy content, so a boot whose only legacy source is one logs that warning.
- `history/*.md`: daily summaries → episodic entries (importance 0.4)
- **Embedding during migration**: when the model file is present, the caller sets `store.embed_fn` before calling migration. Each episodic entry is embedded in-process and stored with its FAISS vector, enabling vector search immediately after migration.
- Idempotent: re-running skips existing semantic entries (conflict resolution), episodic dedup via FAISS when available

**Automatic migration (`GatewayOrchestrator._auto_migrate_memory`)**: migration is fully automatic; there is no dashboard "Migrate" button. After the deferred memory initialization worker completes recovery and opens the readiness barrier, the gateway schedules a task retained in `_background_tasks` and cancelled on shutdown. It runs two idempotent phases with blocking work offloaded to the maintenance executor:
1. **Migrate** (gated on `memory.migrated == False`): detects legacy content via the shared `memory.legacy_memory_present()` helper (also used by `/api/memory/stats`), runs `migrate_from_markdown()`, then flips `memory.migrated=True` for **everyone** — fresh installs with zero legacy entries included, so all users land in vector-only mode. Syncs the live `consolidator._migrated`, and **acknowledges** with a `migration` audit event (`memory_events`, written on the maintenance executor because it takes the store's writer lock, visible in the dashboard Audit tab, `source="auto"`, counts in `new_value`) plus a `logger.info` line. On error: logs and leaves `migrated=False` so the next boot retries. A legacy file skipped as not UTF-8 text is not an error: the flag is set, and the manual `kirocrew memory migrate` imports the file once it is re-saved.
2. **Re-embed sweep** (independent of the migrated flag): awaits the background model download if one is still in flight (safe — we are our own task), then `VectorMemoryStore.backfill_missing_embeddings()` embeds any episodic rows written with a NULL vector and rebuilds the FAISS index. Self-healing across boots and across a download that failed then later succeeded.
   - **The sweep probes before it loads.** `wait_ready()` kicks the GGUF load, so asking the model to be ready is not a free question — it costs ~1GB of RSS for the process's lifetime (measured: `VmRSS` +1069 MiB, of which `RssAnon` +455 MiB is private KV/compute buffers and `RssFile` +614 MiB is the mmap'd weights). A steady-state boot has nothing to embed, so the sweep asks two **non-loading** questions first and returns 0 when both say no: `store.has_pending_embeddings()` (three `SELECT 1 … LIMIT 1` reads over the same predicates the three sub-sweeps use) and `store_embedding_space_is_stale(store)` (a signature comparison over `model_id`/`dim`, which are set when the backend is *constructed*). Only when there IS work does it wait on readiness, reconcile, and sweep — so a stale vector space still reconciles and re-embeds, and rows deferred with `defer_embedding=True` are still picked up on a later boot. The non-mutating probe is used deliberately rather than `reconcile_store_embedding_space()`, which is destructive and refuses to clear against an unready backend. A store that does not implement the probe keeps the old always-load behaviour rather than silently losing its sweep.
   - **The model still loads lazily on the first real embedding need.** `_start_embeddings()` binds `embed_fn`/`embed_fn_factory` without loading anything: `make_sync_embed_fn()` returns a closure, and the load is kicked inside `embed_batch()` the first time it finds `_llm is None` (returning `None` so that caller degrades to keyword search).
   - **Two producers of NULL-vector rows**, not just one: rows migrated before the model landed, and rows written by a bulk writer that passed `write_episodic(defer_embedding=True)` — the foreign-agent importer does this so its apply request is not held for minutes by per-chunk inference (see `docs/system-specs/modules/onboarding-import.md`). Import schedules its own sweep, so this boot sweep is the standing retry, not the only path.
   - The sweep needs **numpy only, not faiss**. Faiss is an optional accelerator and not a declared dependency, so requiring it made the sweep a silent no-op on a stock install. Only the index rebuild is faiss-gated; `search_episodic` falls back to `_sqlite_vector_search` (cosine over the stored blobs, numpy-accelerated when present and stdlib otherwise), so the vectors are useful either way.

The backend `POST /api/memory/migrate` endpoint and the `kirocrew memory migrate` CLI remain as a manual escape hatch; the dashboard does not call them.

The active Global store and cached named V1/V2 stores share one gateway repair
loop for pending vectors. Each 30-second pass takes one ready store, revalidates
named declarations and ownership, and handles at most 16 rows of each kind with
a fair cursor across stores. A V2 `apply_consolidation` writes its facts,
episodes and lessons with no vector and, after its commit, queues their ids in
the store (`embedding_repair.queue_fresh_vectors`, in-process, at most 4,096 per
kind). Stores with queued rows get every other visit, taken in turn by their
own cursor, so a busy store cannot starve the rotation; the rotation's cursor
does not move for them. Their bounded page serves the queued rows before the
paged backlog, so new memories are embedded within about two visits instead of
behind the backlog.
A store the visit turns away (unavailable, provider-owned, no model) has its
queue dropped; those rows keep their NULL vector for the paged sweep. The visit
uses an already loaded model. Queued rows make it load an idle-unloaded one
(`wait_for_cold_shared_embedder`, at most 120 s). The paged backlog alone loads
it only while the host is idle (the test below) and memory is ample
(`resource_status.probe`: decision posture `ample`, no macOS kernel pressure
hold), and at most once per store per hour (`BACKLOG_LOAD_COOLDOWN_SECS`).
The gateway records its monotonic clock once the load returns ready, on the
orchestrator for this process. Rows that never embed therefore cost at most
one load per hour; an interrupted visit or rows written after a store drains
can load again after the cooldown, without needing progress or clearing state.
While the model is resident only
because a store's backlog loaded it, the gateway records which store. A visit
that finds the host busy or memory not ample skips the sweep and offers the
model back (`evict_if_idle(60)`: it unloads only when nothing used it for a
minute and no embed is queued); so does a visit of that same store once nothing
is left, while another store's empty visit leaves it loaded. A fresh-row visit
or any other load ends that state. A
backlog sweep (a visit without queued rows) stops between rows when memory is
tight or critical or the macOS kernel holds pressure, and, on a model the
backlog loaded, when the host stops being idle; a stopped row keeps its NULL
vector and the next visit retries it. On a model loaded for other work a
person's turn does not stop the sweep: their embed preempts the bulk text
inside inference. A sweep row whose
`PRIORITY_BULK` embed found the shared model unloaded (that embed only starts
the load) waits for the load once, up to 120 s, and embeds again instead of
counting the row failed. A visit to a store with at least 500 rows waiting
for a vector (`embedding_repair.pending_rows_at_least`) runs its sweep inside
`embeddings.bulk_backlog_boost`: while the shipped `memory.embedding_bulk_duty`
(0.2) is in effect, bulk pacing uses 0.5 for as long as the host is idle, which
is asked again before every paced row (no chat turn running per
`memory_dream.person_turn_running`, and a one-minute load average under 0.5
per core; no load average, as on Windows, reads as busy). It drops back to 0.2
the moment either stops holding. A duty set to any value other than the shipped 0.2 is never changed (a written 0.2 cannot be told from the shipped one, so it is boosted too).
The visit shares the
normal bounded embedding worker, pauses during model replacement and checks
shutdown before committing. Global joins the rotation only after its boot
migration and full repair sweep finish, and the loop never opens a store. Seeded
or temporarily deferred rows can therefore gain vectors while the gateway is
running, including V1 rows left vectorless by a saturated shared queue. The
repair does not change either memory version's retrieval, admission, decay,
consolidation or capacity rules.

Consolidation failures before a provider call, including invalid member memory
or essential context, record a durable environment backoff. They do not consume
the billed-attempt budget or mark unread transcript spans as processed. Repeated
environment failures widen the retry interval to its existing ceiling instead
of producing a traceback on every idle tick. On a backend in
`ACP_BACKENDS_REPORT_USAGE`, a turn the provider ends with no text and no
billing, as a throttled provider does once its own retries run out, takes the
same backoff and spends no attempt. Any other empty reply, one that billed or
one from a backend outside that set, consumes an attempt as `empty reply`, and
so does a reply that does not parse. A turn that fails with `AcpAuthRequired`
(kiro-cli signed out) takes the same backoff and spends no attempt, on the same
terms: nothing streamed, and a backend in that set shows no billing on any
attempt of the turn. An auth failure after text or billing, or from a backend
outside that set, is charged like any other failed turn, so a login lapse
overnight cannot abandon a span unread. A turn that fails on an error tagged
`connection_failure` (the network path to the provider dropped, as on a Mac in
DarkWake overnight) takes the same backoff on the same terms; a 5xx the
provider answered with is still charged.

The environment backoff lasts only until the host can run turns again. The
first consolidation turn the provider answers after a process start, after the
startup scan adds sessions, or after any environment failure, releases the
environment backoff of every session the idle sweep tracks
(`clear_consolidation_environment_backoff` in `history_marker.py`). A turn that
raised returns no answer and releases nothing. A session with a billed attempt
on its current span keeps its deadline. Each session is released once until it
next consolidates (`consolidation_env_released`), and its failure count is
kept, so a session that fails again on its own resumes widening up to the
ceiling. No span field changes, so nothing is marked consolidated.

A refused start of the shared consolidation session is host-wide, so it also
starts one wait for the whole process, one base backoff window (15 minutes)
long (`_shared_session_wait_until`, set in `_call_llm`). Until it ends no pass,
skill detection or judge tries to acquire that session: each call raises
`_ConsolidationNotDispatched` at once, and a history pass records its own
session's environment backoff exactly as a refused start would. Passes queued
behind the refused start see the wait it began, because acquisition of the
shared session is serialized. A host-wide refusal therefore costs about one
background-session start per window, however many sessions wait. Any failure to
acquire the shared session starts the wait, not only a refused spec: a start
failure, a missing kiro-cli and a refusal while host memory is critical all
mean nothing can run there, and the wait is short enough that a transient one
costs at most one window. A turn the shared session runs to its end (an answer
`_call_llm` parses or finds unusable) and a Summarize now press
(`POST /api/memory/consolidate`) end the wait at once.
A crew member store's pass runs on its own session: it neither starts the wait,
waits on it, nor ends it with an answer.

### Cross-Platform

macOS (Apple Silicon and Intel), Linux (x86_64, arm64/Graviton), and Windows supported. All paths use `pathlib.Path`. GGUF model downloaded over sha256-pinned HTTPS from the Kiro Crew CDN. No runtime install step — native llama.cpp libraries are vendored per platform in `_vendor/llama_cpp_libs/` and selected in-process through the `_LIB_PATH_SEAM` module the loader registers in `sys.modules` (`LLAMA_CPP_LIB_PATH` remains the operator's override, never written by the loader) (the old Docker fallback is gone).

Loading the model never redirects the process's standard streams. Upstream
llama-cpp-python wraps its native load calls in `suppress_stdout_stderr`, which
points `sys.stdout`, `sys.stderr` and descriptors 1 and 2 at the null device
for the whole process. The GGUF loads on `kc-embed-load`, so that discards
whatever any other thread writes in the window (the gateway's `--json-ready`
line, a log record, a traceback) and hands the null device to every child
started in it. Before the vendored runtime becomes usable,
`embeddings._load_llama_class()` therefore replaces that class's enter and exit
(`embeddings_native._quiet_native_log_without_redirect`; the vendored file stays
upstream's). llama.cpp reports through one log callback, so the loader
registers its own: it drops every native line while a block is open and hands
the line to the binding's callback otherwise. The count of open blocks is the
only state, which is why the `set_verbose` call every constructor makes cannot
end the silence of a load still running (a model swapped in from the dashboard
while another loads). `verbose=True` still disables the block.
Both halves are installed once per binding, under one lock, and a registered
callback is never released: `_load_llama_class`'s cache does not serialise two
threads that both call it first, and llama.cpp holds only the callback's
address, so a second registration followed by a release would leave it calling
freed memory.
A native line that bypasses llama.cpp's log callback is not hidden; the bundled
Linux arm64 build writes none through a full load, embed and free.

No code under `src/kiro_crew` may redirect a standard stream or its descriptor
while other threads run. `test/test_embed_load_keeps_stdio.py` holds a load open
and writes from another thread, and its ratchet lists every remaining redirect
with the reason it is safe: the first statements of a child's entry point, a
forked child before it execs, or a re-point that discards nothing. A new row
needs one of those reasons; anything else silences the writer itself.

| Platform | Vendored libs | GPU | Notes |
|----------|--------------|-----|-------|
| macOS (Apple Silicon) | `macos_arm64/` | Metal (shader embedded in dylib) | Fastest |
| macOS Intel (x86_64) | `macos_x86_64/` | CPU (Metal OFF) | Built from the pinned 0.3.34 sdist for the universal desktop app's x64 slice |
| Linux x86_64 | `linux_x86_64/` | CPU | manylinux2014 (glibc ≥ 2.17) — AL2 and AL2023 both work |
| Linux aarch64/Graviton | `linux_aarch64/` | CPU | manylinux2014 (glibc ≥ 2.17) — AL2 and AL2023 both work |
| Windows x86_64 | `win_amd64/` | CPU | DLLs found via `os.add_dll_directory` |

The model download requires only outbound HTTPS (no git/git-lfs) on all platforms.

### Foreign-agent memory import

The full import contract — scope, destination mapping, dry run, conflict
strategies, and per-source assumptions — lives in
`docs/system-specs/modules/onboarding-import.md`. This section covers only the
memory-side invariants the destination writers enforce.

The selectable `memories` category covers durable memories and preferences from
supported foreign agents. It is not a raw file-copy path. Imported values pass
through the same Kiro Crew memory writers, key allowlists, per-entry size/count
limits, injection screening, conflict resolution, deduplication, audit events,
and active-entry caps described above. Existing Kiro Crew memories/preferences
win on conflict; re-applying the same foreign item is idempotent through the
shared import provenance ledger.

Episodic imports use the native writer's preservation mode. A similarity match
or a full active-entry store rejects the foreign item without tombstoning,
merging into, or evicting an existing entry. Import therefore cannot delete or
replace native episodic memory even when a foreign entry is longer, newer, or
more important. The preservation-mode capacity check and insert run in one
SQLite immediate transaction, so separate store instances cannot both claim the
last slot. Exact-text classification goes through the store's lock-safe lookup
instead of reading its shared connection from the importer.

The importer cannot turn a foreign system prompt, tool transcript, credential, or
runtime record into memory. Items that cannot be represented within the
destination writers and limits are reported as unsupported or skipped rather than
copied around those writers.

User-authored **instruction** documents (`CLAUDE.md`, `AGENTS.md`,
`~/.claude/rules/*.md`, a workspace's own `CLAUDE.md`) and the directive body of
a **persona** document (`SOUL.md`) ARE in scope, and are rewritten into
Kiro Crew's own tiers by the `instructions` category: each directive paragraph
becomes a `Lesson(category="preference")` in `lessons.jsonl` — the highest-priority
durable tier — while narrative knowledge continues to go to episodic memory via
the `memories` category. A **foreign memory row the source types as a
`directive`** is also an instruction, not a fact, so it lands in the same lesson
tier (`_add_db_directive`) under the same identity guard and ceiling rather than
being dropped. Import contributes at most 50 lessons
(`_MAX_IMPORTED_LESSONS`) because `LessonStore` prunes at 200 (by tier, findings
first, then unstated rows, then authored rules — each oldest-first); an
unbounded import would silently evict the user's own accumulated corrections. What is excluded
is the persona *role*: a foreign persona document never becomes Kiro Crew's
persona (that surface is theme-pack persona, gated by
`capabilities.theme_persona`), and no foreign text is injected as system-prompt
identity. Import MUST NOT write `preferences.md` or `projects.md` — the
consolidator replaces both wholesale, so an import there is silently destroyed.
See `onboarding-import.md` → "Destination mapping".

Markdown and supported database memory values are injection-screened before they
become selectable, then screened again by the destination writer. When an
import operation needs to create its own `VectorMemoryStore`, it wires
`make_sync_embed_fn()` and its lazy factory exactly as the destination runtime
does. The callable remains non-blocking: until the embedding model is ready,
episodic writes persist normally without vectors and continue to use keyword
retrieval.

Episodic import writes are **deliberately deferred** (`defer_embedding=True`) even
when the model IS ready: per-chunk inference costs ~0.4s for a 2000-char chunk and
an import writes hundreds, so embedding inline held the apply request for minutes.
The row is keyword-searchable at once, and the embedding sweep runs afterwards off
the request (the dashboard handler schedules it; a self-owned store sweeps before
closing). Batching is not an alternative — `embed_batch` is measurably slower than
looping `embed` at import chunk sizes. See `onboarding-import.md` → "Deferred
embedding".

Hermes Markdown import is limited to exact `memories/MEMORY.md` and
`memories/USER.md` files under the main home and each profile; arbitrary memory
Markdown is not scanned. A present Hermes `memory_store.db` is diagnosed as an
unsupported store. An unreadable Hermes `profiles` directory is skipped with a
`profiles/read_failed` diagnostic instead of aborting the source scan. Profile
discovery consumes at most 51 directory entries, scans at most 50, and emits
`profiles/profile_count_limit` when overflow is observed instead of materializing
an unbounded directory. Before any supported foreign SQLite database is opened,
the main file and present `-wal`/`-shm` sidecars must all be regular non-symlink
files, must not have multiple hard links, and their aggregate size must not
exceed 64 MiB. The importer reads a descriptor-pinned private snapshot of the
database and sidecars, so a source-file replacement after validation cannot
change the inode being queried. The lineage scanner's 10,000-row scan limit applies
to the aggregate active rows across its supported semantic and episodic tables and
is checked before either table contributes an item. Episodic text deduplication is
rechecked under the native store write lock before insertion, preventing a
concurrent native write from being duplicated.

## Lessons (`learn.py` → `vector_memory.py`)

User-taught corrections ("always do X", "never do Y"). Single write path through `vector_memory.write_lesson()`:

1. **Vector memory** (primary): stored as `lesson.<md5hash>` semantic entries with `confidence=1.0, source=user_explicit`. The value is a mapping `{"rule", "category", "negative"}`, plus `"repo_scope"` when the lesson is restricted to one repository — the NOT-clause is a separate field; legacy in-band `"rule — NOT: negative"` rows stay readable without migration. Injected via `get_lessons_context()` — separate from `[Semantic Memory]` block. A scoped lesson is gated by `project_scope.project_scope_satisfied` against the session's active project BEFORE the shown/omitted counts are computed, using the same rule as a skill's `repo_scope`. A row whose stored `value_json` does not decode is skipped with one warning naming its key (never its value), so one bad row cannot fail every context build. `delete_lesson` matches such a row on its raw stored text instead, so it never blocks deleting another lesson and stays removable itself; a `repo_scope` delete skips it, since its scope cannot be read, and a `keep_one` delete skips it, so a valid copy of its text is never deleted in its favour.
2. **V1 JSONL fallback** (`~/.kiro/crew/lessons.jsonl`): only used when vector memory is not initialized. Read-only migration source once vector memory is active.

**V1 priority**: vector lessons override JSONL. V2 never constructs a JSONL lesson store or falls back to one; an empty SQLite lesson table is a valid empty result. The fallback is keyed on whether the
vector store holds any renderable lesson at all (`has_any_lesson()`), NOT on whether
the rendered block came back empty. The two are different: no rows means the JSONL
store is still the authority (the first-boot migration window), while rows that exist
but are all out of scope for this project means the vector store already answered, so
falling back would resurrect lessons the user deleted and ignore the scope gate. A row
whose `repo_scope` is present but unusable counts as neither.

**Single write path** — all lesson writes go through `write_lesson()` which provides:
- Substring dedup, and it is ASYMMETRIC. A submitted rule contained in a stored one is
  declined and nothing is mutated (`deduped` / `substring_covered`): "use dark mode"
  won't duplicate "always use dark mode". A submitted rule that CONTAINS a stored one
  deletes the stored row instead — "longer wins" — so teaching "when a release is in
  progress, never force push to a shared branch" retires a stored "never force push to
  a shared branch". Note the direction of that trade: attaching a condition to a rule
  makes its text longer and its guidance NARROWER, so the row that survives can be the
  one that applies in fewer cases.
- Topic-overlap dedup: "use light mode" replaces "use dark mode" (shared keywords ≥ 50% of the LARGER keyword set → newer wins)
- Neither lexical rule deletes a stored row that outranks the write (`user_explicit` over
  another source, or strictly higher stored confidence): the submission is stored beside it.
  The cost is that a consolidation correction of a user rule ("use light mode" over a
  `user_explicit` "use dark mode") leaves both in effect until a `user_explicit` write or a
  delete retires the old one. The authority pre-pass declines a pure semantic
  near-duplicate instead: above 0.85 cosine it carries no new text, while a lexical match
  can carry a new condition the user may want
- Allowlist validation, injection scanning, audit logging

Substring-delete and topic-overlap are not independent: verbatim containment at word
boundaries makes the stored rule's keyword set a subset of the submitted rule's, so
overlap scores 100% and the topic rule would delete the same row the substring rule
did. Suppressing either one alone does not keep both lessons — which is why
`write_lesson` REPORTS its deletions (below) rather than declining to make them, and
why a caller that must never replace an existing lesson routes to
`set_semantic_if_absent` instead (see `onboarding_import`, whose comment records that a
foreign directive could otherwise delete a lesson already in the store).

**What a write compares against.** Not every stored lesson. `lesson_candidates` keeps a
resident index (per lesson: lowercased rule text, keyword set, a 256-bit random-hyperplane
sketch of the stored vector) and nominates the in-scope keys that could trip a branch: rows
whose text contains the rule or is contained in it, rows reaching the 50% keyword rule, and
the 64 rows with the nearest sketch within 72 bits (a row at 0.85 cosine sits near 45 bits,
sd 6), plus every row within that cut that outranks the write, so no row that can veto it
falls outside the cap. `write_lesson` re-reads those rows from the table and runs the branches above on them,
so a stale index entry can cost a missed candidate and never a wrong supersede. A row with no
stored vector is never a cosine candidate: the write embeds only its own rule, and the backfill
sweep embeds the rest. The index is built once (one full read), patched by each lesson write
through `_invalidate_semantic_scoring(key)` and by each stored lesson vector (the write's
vector tail and the backfill sweep), and dropped by the argument-less call or by another
process's commit (`PRAGMA data_version`); without numpy `write_lesson` reads every lesson as
before.

**A call that stores nothing deletes nothing.** Every branch above QUEUES its
supersedes; the queue drains only after the semantic write commits the submission. The
ordering carries the whole guarantee, because the branches read rows newest-first and
each of them can be reached before a later row declines the write: deleting where a
branch decides would let a row retired early in the scan be destroyed by a call that
goes on to return `deduped` / `substring_covered`, leaving one stored lesson gone, the
submission unstored, and a result naming the surviving lesson as still in effect beside
the deletion. Draining after the write extends the same guarantee to a value the
semantic write itself rejects.

**What a write reports.** `write_lesson()` returns a `LessonWriteResult` naming WHICH
outcome occurred: `inserted` / `enriched` / `unchanged` / `deduped` / `refused`, plus a
short reason code (a `SemanticRejectCode` value for a refusal, the dedup rule's name for
a dedup, `kept_stored_clause` for the one `unchanged` case that is not a byte-identical
re-submit), plus `superseded` — the rules this call DELETED. The outcome vocabulary is
shared with `LessonStore.save_or_enrich()`, which already returned the first three
words, so both stores describe the same events the same way — but only the vocabulary is
shared, not the dedup policy: the JSONL store matches on exact rule text plus scope, so it
keeps both a general rule and the narrower rule containing it. Its one supersede rule is
for preferences: an explicit `save_or_enrich()` insert of a `preference` lesson replaces
the stored `preference` lessons in the same scope whose keywords overlap it by at least
half of the larger set (the vector store's topic-overlap rule, `lesson_keywords`), so two
contradicting preferences are never both in effect (newest wins). A finding (`on_topic`)
never replaces a standing or unstated row. The automatic writers (`save()`) never
supersede. The replaced rule texts reach the caller through `superseded_out` and the
route reports them as `superseded`, the same as a vector-store supersede.

The distinction matters because two outcomes mean "your lesson did not land"
(`refused`, `deduped`) while two mean "your lesson is fine, there was nothing to do"
(`unchanged`, and the kept-clause variant) — a caller reading only a bool cannot tell
them apart, and a `learn add` CLI that branched on the bool would write a second
`lessons.jsonl` record on every one of them.

`superseded` exists because every other field describes what happened to the SUBMITTED
lesson, so without it a write that tombstoned a stored rule would report a bare
`inserted` with `reason=None`, naming nothing of the cost. The deletion also leaves a
durable trace: the tombstone's revision carries status `superseded`, an audit event in
the same transaction records the winner (`superseded_by`) and the reason, and a WARNING
log line names both keys. The result is the only channel that carries the removed RULE
TEXT: the deleted row is a tombstone, so by the time the caller looks it is absent from
`get_lessons()`, from `learn_list` and from the injected lessons block. It is empty on every path that deleted nothing —
`enriched` (decided in pass 1, which skips the dedup scan) and every `deduped` or
`refused` outcome, none of which reach the drain — is forwarded by
`/api/lessons` as a JSON array, and is rendered in full — not counted, not truncated —
by the `learn add` CLI and the `learn_add` tool, because that text is the last readable
copy of the removed rule.

A `deduped` result also names the stored lesson that claimed the write: `winner` is
that row's display text (rule plus NOT-clause) and `winner_repo_scope` its stored
scope, `None` when global. Both `deduped` reasons (`substring_covered`,
`semantic_similarity`) fill them; every other outcome leaves them `None`.
`POST /api/lessons` adds `winner` (redacted through `_redact_memory_field`, like
`superseded`) and `winner_repo_scope` only when a winner exists. On the wire the scope
is the `DELETE /api/lessons` selector for the winner's row, from `_lesson_scope_selector`:
`""` for a global row, the fragment for a scoped one, and `null` when the fragment is
unusable or the redaction chain would alter it. The `learn_add` tool prints the winner
verbatim; with a string selector the replace path names `learn_remove` with that
`repo_scope`, so the remove reaches only the winner's scope, and without one it keeps
the `learn_list` wording. The `semantic_similarity` reply still never suggests
removing the protected lesson.

**The result's truth value is `wrote`, deliberately.** `bool(result)` is `wrote`,
the predicate a bare `if` on the result asks, so the three callers
that only branch on success (`history_consolidation_memory.py` consolidation counting, the
`vector_memory` migration loop, the task runner discarding it) and the bare
`assert store.write_lesson(...)` assertions in the tests keep their meaning. That is what
lets one result type carry the detail rather than a second reporting method beside a bool:
without `__bool__`, an ordinary return object is truthy by default, so every positive
bare assertion would keep passing while asserting nothing — a silent hazard mypy cannot
flag, since a bare `if` on any object is legal. `stored` is the separate property for
"is my lesson in the store" (true for a no-op re-submit, which is NOT a write). Surfaces
that report to a human or a model — the `learn add` CLI, the `POST /api/lessons` response
(`ok` / `outcome` / `reason` / `superseded`, plus `winner` / `winner_repo_scope` on a
deduped write and `swept` / `swept_dropped` for the internal caller while a contradiction-sweep notice is pending), the `learn_add` tool result — read `outcome`
and `reason`, and name the `superseded` rules when there are any.
The dashboard Memory tab clears its draft and refreshes the list only for `inserted`
or `enriched`; `unchanged` clears the draft but reports that it was already stored,
while `deduped` and `refused` preserve the draft and surface the reason so it can be
reworded instead of presenting a rejected write as success.

**Who wrote a lesson.** `POST /api/lessons` derives the writer on the server
(`shared_crew.memory_changes.writer_principal`): the verified actor of a person's own
dashboard request, else whoever started the turn running in the calling session (the
turn whose agent called `learn_add`; `decisions.running_turn_initiator`), else no one. A known writer is stored on the row as
`written_by` (`{id, kind, name}`, no issuer, subject or login) by both stores; an
exact-rule enrichment names the person who changed it last. A row with no writer, which
includes every lesson written before this field existed, carries no `written_by` key.
The field is a label; no read path gates on it. The size gate measures it at its
serialized size, so it never shrinks the rule capacity. A write that superseded lessons
is audited and, in a shared Crew, announced (see Shared Crew,
[Memory changes](shared-crew.md#memory-changes)).

**Write sources**:
1. **`learn_add` MCP tool** (immediate): user says "remember X" → LLM calls tool → `POST /api/lessons` → `write_lesson()`
2. **Task runner** (on failure): step fails → LLM extracts lesson → `write_lesson(source="task_runner")`
3. **Consolidation** (background): extracts corrections not already saved via `learn_add`. V1 and V2 call `write_lesson(source="consolidation")` at confidence 0.9.
4. **Dashboard/CLI** (manual): `POST /api/lessons` → `write_lesson()`

**The lesson-create request spends no bulk inference.** `POST /api/lessons` embeds the
submitted rule once and calls `write_lesson()`, which embeds no stored lesson: one that
still lacks a vector is left to the standing repair sweep (`backfill_missing_embeddings`).
An embed inside the request would be `PRIORITY_BULK` work with no deadline, queued behind
every other bulk job, so it could hold the request past the `learn_add` client's read
timeout (the `mcp_core._post` default) while the write still landed. Until the sweep fills such a row, semantic dedup
and the contradiction scan pass it over; the exact-rule, substring and keyword-overlap
rules still apply. When the `learn_add` POST fails after the request may have reached
the gateway (`transport_error`, typically a read timeout), the tool reports the outcome
as unknown and points the caller at `learn_list` before a retry, never at a refusal.

**Durable lesson volatile-fact boundary.** The primary `write_lesson()` writer and the
JSONL `LessonStore` fallback call one shared predicate before persistence. It refuses
exactly two classes in either the `rule` or `negative` field, in every category:
runtime model-identity assertions recognized by `_VOLATILE_MODEL_FACT_RE`, and
concrete-ID model-selection imperatives recognized by `_BEHAVIORAL_MODEL_PIN_RE`.
A `running as` assertion belongs to the identity class only when its object is an
unambiguous model noun (`model`, `model backend`, or `backend model`), a qualified
`backend` that ends its clause, or a concrete model ID. Service-account and process
wording such as `running as the active backend service account` stays durable.
The imperative can start the field or follow `.`, `!`, `?`, or a newline, with optional
`please` / `kindly`, emphatic `do`, and bounded `for ... ,` / `when ... ,` prefixes.
It is refused only when a recognized verb directly selects a concrete model ID, with
optional short determiners, qualifiers, and a `model`, `backend`, or `provider` noun
around that ID. The matcher consumes the complete ID-shaped token. After an optional
`model`, `backend`, or `provider` noun, the selected object must end its clause at the
end of the field, a newline, punctuation (`.`, `,`, `;`, `:`, `!`, `?`, `)`, or `]`),
or before one connector from this closed class: `for`, `when`, `whenever`, `if`,
`unless`, `in`, `on`, `at`, `to`, `over`, `instead`, `rather`, `and`, `or`, `but`,
`as`, `with`, `without`, `because`, `since`, `by`, `until`, `while`, `so`, `only`,
`from`, `during`, `before`, `after`, `except`, `via`, `per`, or `not`. A following
plain noun such as `tokenizer`, `endpoints`, `wrapper`, or `flag` makes the ID a
qualifier of a durable tooling object rather than the selected model.
The concrete-ID scope is deliberately limited to the registry families encoded by
`MODEL_ID_LITERAL_PATTERN`. The trusted review workflow keeps an exact literal copy
pinned by a test, so IDs from other backends are not lesson-refused. This grammar is
best-effort for free-form wording. Future phrasing misses are handled by the
`learn_add` tool-description instruction, never by new regex branches; callers must
not disguise either refused class. A model-version literal by itself is not volatile.
Durable compatibility, tooling, and preference text can name a version in any category or in a NOT-clause.
The vector writer returns `outcome="refused", reason="volatile_session_fact"` before
embedding or deduplication; the JSONL route maps the same refusal to that wire outcome
and reason.
Automatic JSONL callers read the returned outcome before counting, notifying, ledgering,
or reporting an imported lesson. Onboarding applies the same predicate before either its
vector or JSONL instruction branch, so a rejected directive is never reported as
imported. Both context renderers apply the predicate again. Mapping rows expose their
fields directly. Legacy vector strings use the row's MD5-derived key to prove which
in-band separator splits the rule from its NOT-clause; rows keyed by another writer
remain one rule rather than being guessed apart. A legacy volatile row stays
available to listing and manual deletion, never reaches a prompt, and carries
`withheld_reason="volatile_session_fact"` in the lessons API so `learn_list` marks it
`WITHHELD`. Vector population checks use the same renderability predicate, so a store
containing only withheld rows does not suppress the V1 JSONL lesson fallback.
The `learn_add` MCP handler, task runner, consolidation, dashboard POST route, headless
`--slack-only` route, and direct writers therefore enforce the same boundary. The MCP
handler renders the reason as `Error: volatile_session_fact: ...` and asks for a reusable
behavioral rule instead. An imperative concrete model choice belongs in
`agent.role_models.<role>`. Model-family guidance and plain model-version references
remain durable.

**V1 migration**: `migrate_from_markdown()` reads `lessons.jsonl` and writes each entry as `lesson.*` semantic key with `source=migration, confidence=0.9`. User-explicit lessons (confidence 1.0) can't be overwritten by migration. V2 refuses this importer.

Categories: `tool`, `preference`, `knowledge`. Startup injects lessons as TWO blocks with TWO separate, window-INDEPENDENT budgets, split on an authored `applies` field rather than on anything a reader could infer. `applies: "always"` is a standing rule and renders in `[Learned corrections]` under the `lessons` budget (22.6% of the 33,000 base); `applies: "on_topic"` is a past finding and renders in `[Learned experience]` under the separate, smaller `lesson_experience` budget (5%). The startup rule tier is bounded by a window-INDEPENDENT allowance, `caps.lessons_startup` (`_LESSONS_STARTUP_CAP` = 37,000 characters), passed as the four startup renderers' `directive_budget`. That allowance is `min`'d only against the model-safe ceiling each store hands its directive tier — the vector store's `hard_cap` and the JSONL store's `cap`, which the JSONL renderers pass that same ceiling into (about 500,000 characters at the 1M reference window, and smaller on a smaller model) — so 37,000 binds the rule block on both paths whenever the ceiling exceeds it. (The two stores name that outer bound differently: `get_lessons_context`'s `hard_cap` and `get_context`'s `cap` are the same role, the ceiling the authored tier is taken smaller than, not the ordinary `caps.lessons` budget.) The allowance is deliberately NOT a share of the 33,000 base: standing rules are not discretionary background, and the base is pinned to its smallest-window value, which shrinks the derived `lessons` cap about fivefold, so binding the authored tier to it would drop nearly every standing rule from startup. 37,000 restores the allowance a 1M-window session shipped with before that base change (165,000 × 0.226 = 37,290); it does not scale with the model window. The write surfaces that state it today are the `learn_add` MCP tool (whose schema carries the enum and whose description tells the model to decide from what the user said, not from wording), `POST /api/lessons`, the CLI reaching that route, and history consolidation, whose extraction prompt carries the same instruction per extracted item (both read it from `LESSON_APPLIES_INSTRUCTION` in `lesson_validation.py`, so they cannot drift apart) and which forwards the normalized tier on all three of its write paths: `_save_lessons` to `write_lesson(applies=...)` and to `Lesson(applies=...)`, and the member-store path `VectorMemoryStore.apply_consolidation`, which builds the lesson value itself. The task runner's own lesson extraction (`source="task_runner"`) and the CLI's direct `write_lesson` still state none; those rows stay unstated. Consolidation is the highest-volume lesson writer, so it is exactly the surface that must state a tier or the budget split protects nothing. Its value is untrusted model output: an omitted or blank tier lands the row unstated (the supported choice), and a misspelled one is logged at warning and the row is still written UNSTATED rather than dropped -- a real correction should not be lost over a one-word slip, and unstated is the direction whose mistake costs least. A row with NO `applies` value — every lesson written before the field existed, and any unrecognized stored value — reads as **unstated** and is served in the rule block, because demoting a real standing rule is the costlier mistake. Within the rule block, authored `always` rows are ordered AHEAD of unstated rows: ranked together on recency or relevance, a crowd of untagged rows displaces exactly the rules the user was most explicit about. The two budgets are separate rather than one shared allowance so a user with many findings cannot crowd out their own rules and vice versa; they are not added into a larger total, and a wider model window does not enlarge either one. The model-safe protected ceiling, `max(3 * 33,000, floor(window * 4.0 * 0.125))` characters, still bounds the two blocks TOGETHER, with one deliberate exception: a block's MANDATORY frame — its label plus the omission notice — is rendered even when the remaining ceiling is too small to hold it, so the two blocks can exceed the ceiling by those frames. That is the same trade as the preferences exception below: a silently absent block is indistinguishable from "this user has no rules", and the frame is a bounded constant while the entries it announces are not. The rule block is served first so a finding yields to a rule rather than the two sharing a shortfall. V2 keeps its essential-delivery and scope gates. **A findings tier is WITHHELD when the request matches none of it.** Ordering alone left a bare greeting spending the entire findings allowance on the newest rows, which are unrelated to the request by construction; `on_topic` means "worth having when the task touches it", so a request that touches none of them gets none of them. The test covers every token each store's own ranking sorts with: `any_request_overlap` (unstemmed) for JSONL, and `VectorMemoryStore._any_lesson_overlap` (surface plus stem, which covers every token `rank_lessons` matches: the hybrid branch uses the same set and the no-vector branch one stem per word) for the vector store. Admission must not suppress a match its own ranking found; the vector store stems, so it matches strictly more and must not borrow the unstemmed answer. This costs no recall that filler provided: newest-first never rescued a near-miss either, since it surfaces the newest rows rather than the closest. It applies to findings ONLY — a standing rule, and an untagged row served as one, arrives whatever the message is about. Two boundaries: a request is needed for the test to mean anything, so a caller that supplies NO `query_text` keeps the previous behaviour and stays byte-identical, and a tier with no findings at all renders nothing rather than an empty block. `render_withheld_tier` renders the frame with a notice naming the withheld total, stating that this is not a budget limit, and pointing at `memory_recall`/`learn_list` — a silently absent block reads as "this user has no findings", which is the reading that stops anyone from going to look, and the notice is also what lets the NEXT turn act on findings the greeting turn did not carry. Measured on a 10,000-finding store: a greeting's findings tier costs 298 characters with 0 findings injected instead of filling the 1,650-character allowance, while a matching request still receives 6.

**Lesson fold** (`memory_lesson_fold.py`, setting `memory.lesson_fold`, `off` or `enforce`, default `enforce` since 2026-11-20; `off` is the rollback, and a stored `shadow`, a removed mode, reads as `enforce`). `_lessons_renderer` reads the mode once per renderer and passes it as `get_lessons_context(lesson_fold=...)` on both vector paths, through the recall child's job arguments too; explicit recall and the JSONL renderers never fold. Under the read lock that takes the rows, the render also reads the store's recorded embedding space (`recorded_embedding_space()` plus the space generation) and width. `fold_pairs` visits the rule block's rows by authority level (`memory_rule_authority.authority`), then newest first (`get_lessons` order), and compares each only with the leaders kept so far, through `memory_item_identity.same_item` (same scope and rule tier, then equal normalized rule text, else stored vectors of the store's width, finite, non-zero, from a recorded space, at cosine >= 0.95). A matrix product over each scope's stacked leader vectors only picks candidates; `same_item` decides each in leader order. A `user_explicit` row is always a leader; a row with a NOT-clause its leader lacks becomes a leader too. `enforce` records `record_stage(LESSON_FOLD, ...)` with `would_drop` (the folded ids) and `pairs` (`[leader, folded]`), with `POLICY_VERSION`, removes the folded rows before the rule budget is fitted, so the omission line counts only rows that did not fit, and adds `[Folded N near-duplicate rules; learn_list shows all.]` under the block header when N > 0. The render writes no store row.

**Lesson topic index** (`memory_lesson_topic_index.py`, setting `memory.lesson_topic_index`, `off`, `shadow` or `enforce`, default `off`; `off` is the rollback). `_lessons_renderer` reads the mode once per renderer and passes it as `get_lessons_context(lesson_topic_index=...)` on both vector paths, through the recall child's job arguments too; explicit recall and the JSONL renderers never index. Only when the rule tier omitted rows: `render_lesson_tier(kept_out=...)` returns the kept rows, and `_with_topic_index` groups the rest in rule-block order. A row joins the topic whose leader's stored vector (`unit_vector` at the store's width) is is closest, when at cosine >= `TOPIC_COSINE` (0.6), else leads one; a row with no usable vector groups by its stored `category`; one-row topics fall to the "more" line. A label is the topic's `LABEL_WORDS` (3) terms (`memory_v2.terms`, selective, no digits, no rule words) with the highest in-topic count times `log(1 + N / df)` over the whole rule tier. `render` lists topics largest first, `- <words>: <n> rules`, under a header naming `memory_recall`, then `- <rest> more rules in smaller topics`, all within `INDEX_CHARS_CAP` (1,500). No model call, no message embedding; about 90 ms for 860 omitted rules of 1,024 dimensions. `enforce` puts the index after the omission line and before the block's trailing blank line. `shadow` returns the block unchanged and records `record_stage(LESSON_TOPIC_INDEX, ...)` with `POLICY_VERSION`, `chars` (what `enforce` would add) and `topics` (`receipt_topics`: `id`, `count`, `members` as 6-hex `member_tag`s). A grouping error logs a warning and leaves the block unchanged. The kept rule set and order are the same under every mode. The render writes no store row.

**Rule authority order** (`memory_rule_authority.py`, setting `memory.rule_authority_order`, `off` or `enforce`, default `enforce` since 2026-11-20; `off` is the rollback, and a stored `shadow`, a removed mode, reads as `enforce`). `_lessons_renderer` reads the mode once per renderer and passes it as `get_lessons_context(authority_order=...)` on both vector paths (default and private member store), through the recall child's job arguments too; the JSONL renderers are not affected. `authority(row)` is level 1 (user-taught) for `source = user_explicit` and level 3 (agent-inferred) for every other row, untagged legacy rows and an `agent_learn_add` row the lesson origin gate wrote included; level 2 (a consolidation row with a verified `user_quote`) has no rows, because the tier policy (`memory_tier_policy.py`) checks the quote but stores none on the row. `off` keeps the authored-before-untagged order byte for byte. `enforce` sorts the shipped rule order (authored before untagged, each by request relevance) stably by level, so that order holds inside a level; L1 is only as clean as `source`, so with `memory.lesson_origin_gate` below `enforce` an agent-triggered `learn_add` still ranks as L1; the same rows, the same 37,000 allowance and the same omission line, no relevance floor, findings untouched. `enforce` records `injection_receipts.record_stage(RULE_AUTHORITY_ORDER, ...)` with its mode and `POLICY_VERSION` and no ids. The render writes no store row.

**Relevance rule** (`memory_relevance_rule.py`, setting `memory.relevance_rule`, default `enforce`; `off` is the rollback, and a stored `shadow` reads as `enforce`). One token rule for the session-start blocks that test a row against the first message: a Latin or digit token counts at 3 or more characters, a CJK run gives its two-character pairs (`split_cjk_word`, through `lesson_validation.cjk_parts`), and a word counts when it passes the shared `text_scoring._is_selective_keyword` floor (3 or more characters, or a two-character word with a dense-script character, Han, kana and Hangul included), the one the episodic keyword fallback already uses; every gate filters its own store's words by that rule, and activity reuses the findings test's `_lesson_words`, so a row needs one shared token. Known limit of that helper: a pair made only of astral Han (Extensions B and later) does not count. `_lessons_renderer` and `read_session_memory` read the mode once per build and pass it on (`get_lessons_context(relevance_rule=...)`, `get_activity_context(relevance_rule=...)`, and the recall child's job arguments); `off` passes nothing, so every call is today's. Findings: the tier is admitted under `enforce` only when `any_lesson_overlap(..., significant=True)` finds a match, which stems only the request's 3+ character words and CJK parts, a subset of the default test; both vector stores use it, and the JSONL stores already use this token rule (`any_request_overlap`). Task facts: under `enforce` a fact, on either store, also needs `memory_v2.relevance_evidence` measured on the request's significant `memory_v2.terms`, with the row's cosine when a comparable vector exists and the lexical part alone otherwise; `pref.*` rows are never gated. The default store's fact ranker does not split CJK text, so the gate, which only filters its candidates, cannot add a CJK match it never found. Activity: projects and history are cut before each markdown heading, and each section is matched on the same `\w+` words plus `cjk_parts` the vector store's findings test reads; a section is kept when it shares a token with the request or a section under it is kept, so an entry keeps its day or project heading; a document with no kept section is omitted. Without a request nothing is gated. No mode writes an injection receipt field. The rule block has no relevance gate under any mode. No stage writes a store row.

**Startup selection is not re-run per turn, and the withheld notice is what carries the gap.** A session that opens with a greeting and then states its real task on the next turn keeps the greeting turn's lesson selection: the warm path does not reselect. That predates the budgets, and no per-turn retrieval trigger is added here — one would need its own trigger condition, its own budget, and its own coverage across resume, fork and compaction, which is a second mechanism rather than a bound on this one. What the budgets add is that the gap is VISIBLE: the greeting turn renders the withheld notice naming the total and the tool, so the follow-up turn is looking at an explicit pointer instead of at filler that silently displaced the finding it needed. Closing it properly is deliberately left to a change that owns the retrieval trigger.

Crossing a startup budget trims only complete lesson entries, never a partial rule, and an entry too large for the room that remains is SKIPPED rather than ending the selection: the kept set is then a superset of what stopping would give, since an oversized entry is dropped either way and continuing can only add later entries that do fit, never displacing one already accepted. Stopping wasted room a shorter, more relevant entry could have used — five in-budget rows rendered 1,408 of 1,650 characters while omitting a later 76-character line with 242 characters free. Preferences and safety rules are never sliced to make space; a preferences file that alone exceeds the ceiling is the one exception, kept from its head with an in-prompt notice naming the omitted character count and the file to read. Vector lessons keep the relevance order already computed for the request (hybrid when the build supplied the activity block's vector, lexical otherwise). With no query vector — a startup render whose first message was not embedded, and a recall whose embed is unavailable — `rank_lessons` scores a row by rarity-weighted overlap: each stemmed token it shares with the request weighs `log((N + 1) / (df + 0.5))`, where `N` is the number of rows being ranked and `df` the number of them carrying the token, and the sum is divided by the square root of the row's number of distinct words. The capped overlap count the semantic scan uses as its keyword half is not used in lesson ranking at all: it reaches 1.0 at ten shared tokens, which a long first message clears against most rules, so on the no-vector path it would tie them at the top and the stable sort would hand back newest-first, and on the vector path it leaves the keyword half a near-constant offset that ranks them on the cosine alone (measured on an 897-rule store, each rule's own text as the request: the median row with any overlap sat AT the cap of 1.0, and 64% of them did, while a six-word request put none there; the count is `min(overlap / 10, 1.0)` on an integer overlap, so its every value lies on a 0.1 grid). Each request word contributes only its stem, so an exact inflection does not count twice. A distinctive term counts for far more than a common one; a token carried by nearly every row weighs close to nothing (about `0.5 / N`), and the length factor discounts incidental overlap in a long row. Every weight is positive, so any overlap still outranks none and a zero-overlap request keeps the stored order. Document frequency is counted only for the request's tokens, over the row token sets `_row_stem_tokens_for_scan` already memoises, so no row is stemmed again. `_hybrid_score` is unchanged and a query that has a vector still ranks by it; every row takes the same keyword half, that rarity-weighted overlap times `_keyword_half_scale` (`0.1 * sqrt(m) / _rarity_weight(N, 1)`, where `m` is the median number of distinct words over the ranked rows) and capped at 1.0, so one maximally rare shared word in a row of median length adds 0.1 to the half in any store, a shorter row more and a longer one less. Measured against row length alone, one such word would fill `1 / sqrt(size)` of the half, so it would weigh more in a store of short rules, where a function word carried by one or two rules weighs as a rare word; on a real store's rules cut to their first sentence, 40 at a time, the right rule ranked first for 17.8% of requests sharing no word with it under that scale, 29.4% under the median scale, and 22.8% under the capped count. A row sharing several rare words still reaches the cap. The vector term is the cosine clamped at 0, so a row the vector says nothing about (no comparable stored vector, or a cosine at or below 0) scores `0.4 * keyword` and, within one ranking, a row whose cosine rises above 0 scores higher than it did at 0 because its keyword half does not depend on its own cosine (across the two branches only the ORDER is comparable: the no-vector branch ranks on the unscaled overlap, the vector branch on the 0.6/0.4 hybrid of its scaled form); one measure for both regimes also means the rows a vector cannot rank keep exactly the order they hold with no vector, including where two of them reach the cap, since the tie-break is that same score, so the first row an embedding backfill reaches does not reshuffle the rows behind it; when no row has a positive cosine the query vector says nothing about any row, and the ranking is the no-vector order, produced by the same code. The vector store's `rank_lessons` and findings admission (`any_lesson_overlap`) add the non-CJK pieces and two-character pairs of each word holding CJK text (`lesson_validation.cjk_parts`) to the request and to every lesson, and count them in a row's distinct words; the shared `text_scoring._row_stem_tokens` stays as it is, and a row with no CJK text keeps its memoised tokens. The JSONL fallback orders EVERY tier the same way (`order_by_request_relevance`, length>=3 whole-word tokens, with the two-character pairs of each unspaced CJK run added to them, no stemming and no embedding), and orders them PER TIER so authored rules keep their precedence over untagged rows: newest-first alone drops a row the task is actually about while newer irrelevant ones fit, measured on a 199-lesson store for the findings tier and on a 100-row all-untagged store for the RULE tier — every pre-field row lands in the rule tier, so leaving that tier unordered lost an exact-topic match the vector store kept, since the vector path ranks its whole eligible set before partitioning. Ordering is NOT admission: it decides only which rows survive a truncation that is going to happen anyway, so no row is dropped for being irrelevant that the budget would otherwise have kept. The residual is real and is why the omission notice exists — inside an OVERFLOWING rule tier a standing rule unrelated to this message sorts last and can be the omitted one, which the notice names and points at `learn_list` for; ordering cannot both favour the current task and ignore it. An empty query leaves the stored order untouched, and with no overlap anywhere a lexically ranked block renders byte-identically, while a startup vector still orders the vector store's rows by cosine (a zero-overlap row scores `0.6 * max(0.0, similarity(row))` there). Both tiers' findings header reads "relevant ones first", which is what each renders: the sort runs before the block is built and deliberately lets an OLDER relevant finding outrank newer irrelevant ones, so a header reading "newest first" would describe the pre-sort order and be false for exactly the crowded store the budget exists to serve. The sort is stable: with no startup vector, equal-overlap rows read newest-first underneath; under a startup vector, rows whose hybrid score ties exactly are ordered by the keyword rarity score and then newest-first. **An overflow is always reported and never silent**: each block's notice names its own shown/omitted counts, names the budget it hit, states that the limit is a budget rather than a judgement that the rules stopped applying, and points at `learn_list` (rules) or `memory_recall` (findings). A budget too small for even one entry still renders the labelled block with that notice, because an empty block is indistinguishable from "this user has no rules". Startup ranks both tiers of the V1 vector store with the hybrid score when the build has already embedded the first message: with `memory.inject_activity` on and a non-empty request, the activity block embeds it to rank facts and episodes, and the prompt builder, reading the same `MemoryStore.ranks_activity_against` gate the activity block does, then calls `startup_lesson_query` once, which the shared embed cache answers, so the build still runs one inference. The result is handed to every render of the lessons block, including the render that re-runs to fit the protected ceiling. With a vector, every row scores on the same 0.6/0.4 scale (`query_has_vector=True`, a negative cosine clamped to 0), as the semantic scan does, so a row the vector does not favour cannot keep its unweighted keyword score; the keyword half it mixes in is the rarity-weighted overlap, not the semantic scan's overlap count, so explicit recall on a fully embedded store orders rules by how distinctive the words they share with the request are. The vector orders past findings too, but their tier is admitted lexically (`_any_lesson_overlap`): when no finding shares a word with the request the tier stays withheld, since admitting on the vector would need an uncalibrated similarity floor. With `inject_activity` off, with the memory group excluded while lessons stay included (`include_memory=false, include_lessons=true`, whose build skips the activity block that would rank, so neither site asks for a vector), on a member session (which searches nothing at startup), or with no embedder, a missed deadline or a store read failure, ranking stays lexical and startup spends no inference. An embedding-space change between that embed and the lessons read ranks lexically too, because the space check and the read share one lock hold. The JSONL stores have no vectors and stay lexical. Below both budgets every eligible entry is kept, in the order ranked above, and a caller that names no budget (every reader predating them) is unchanged: for it the rule block keeps the two-stage contract — COMPLETE below the model-safe ceiling whatever `caps.lessons` says, which is the pinned retain-every-eligible-in-scope-rule invariant, and only an overflow, where that invariant is already unmet, trims to the ordinary lessons budget (`min(caps.lessons, ceiling)`, and the ceiling alone when no lessons budget is named). Naming a tier budget is what asks for a window-independent bound instead, so the two mechanisms never both decide one block, and the rule tier's overflow notice names `learn_list` and `memory_recall` because both reach the omitted rules. Explicit lesson readers can use hybrid relevance and fill the caller's character budget, reporting shown and omitted counts. The explicit renderer judges each entry against the rendered block, frame included, and skips the top-ranked entry too when it does not fit, so one long best match cannot crowd out the shorter lessons behind it; only when no entry fits does it keep the top one over budget. `memory_recall` gives lessons one third of its cap. When that lone top lesson still exceeds the share, `truncate_explicit_lessons` cuts its text to fit, appends a `… [truncated]` marker, so a long best match is not reported as "no lesson matched". That holds only while the share leaves room for the frame, the marker and at least one character of rule text: the frame is 225 characters (header, `]\n- ` and the closing line) when one lesson is in scope, and the `Showing 1 of N lessons, ...` counts line adds 56 more at two lessons and one per extra digit, so a share of at least 239 characters (a recall `cap` of 717 or more) is needed for a single in-scope lesson and at least 295 (`cap` 885 or more) once others are counted. A query with no recall terms renders the counts line with "most recent" instead of "most relevant", two characters shorter, so that floor is 293 (`cap` 879). Below that the block is omitted. The JSONL store retains `_MAX_LESSONS_TOTAL = 200`, and prunes **by tier**: findings first, then unstated rows, then authored rules, each oldest-first within its class. A tier-blind `[-200:]` deleted the user's oldest authored rules from disk as cheap findings accumulated, which is strictly worse than a prompt omission — an omission is announced and readable through `learn_list`, a pruned row is gone. Authored rules are evicted only when they alone exceed the cap. A submission the prune itself removes is reported as `refused`, never `inserted`: at the cap a new `on_topic` row is the first eviction candidate, and reporting success for a row that is not in the file is a silent false success the caller cannot recover from. That refusal carries its OWN reason, `store_at_capacity`, and not the content refusal's `volatile_session_fact`: the JSONL store answers both of its refusals with the same bare `refused` string, so `POST /api/lessons` re-derives the cause by re-running the volatile-text predicate — exact rather than a guess, since those are the store's only two refusal paths, and the same re-derivation the listing surface already performs for its withheld marker. Telling a user whose store is full to reword a rule is advice that cannot succeed, so `learn_add` renders a distinct message naming the row cap and `learn_remove` as the action that frees a row. Only the JSONL store raises it; the vector store has no row cap and names its own reasons. The vector store's dedup scan carries the matching guard on the other side: its three delete branches decide on text alone, so an `on_topic` write may retire ONLY another `on_topic` row (the reverse is allowed, since promoting guidance to a standing rule is the direction the user is asking for). Unstated rows are protected too, not just `always` ones: an unstated row is served AS a standing rule at injection, and on an install whose lessons predate the field every row is unstated, so a guard keyed on `always` alone would protect nothing on exactly the stores holding the user's real corrections. Read side and write side classify a row the same way. The `POST /api/lessons` route's model-judged contradiction sweep is a SECOND deletion path ending in `delete_semantic`, and it carries a STRICTER guard than the dedup scan: it retires a candidate ONLY when that candidate is itself a finding (`_candidate_applies(candidate) == on_topic`), regardless of the submission's tier. This is deliberately narrower than `tier_permissions`, and the two paths differ because their authority differs. The dedup scan decides on deterministic text (substring and embedding similarity), so it may honour the asymmetric rule and let a standing submission retire a finding. The sweep decides on a single-word LLM verdict, which is a guess, not authority to remove a standing rule the user filed — so the sweep protects EVERY standing and unstated candidate, even from a standing submission. That closes the reported case where a standing (`always`) submission retired a standing rule the model called contradictory. The filter reads the CANDIDATE's persisted tier via `_candidate_applies`, never the submission's tier (`result.applies`): the submission's tier is deliberately not consulted, because a model verdict is not authority to delete a standing rule whatever tier the submission carries. Keying on the submission (its old form, `if result.applies == on_topic`) fired only for a finding submission, so a standing or unstated submission skipped the guard and the sweep could retire a contradictory standing rule, with no recovery, since the sweep's self-heals-next-time note covers a MISSED sweep rather than a wrong deletion. `find_contradiction_candidates` therefore carries each candidate's authored tier on the row it returns: the filter can only apply the guard to a tier it can read, and `_candidate_applies` fails safe to unstated (the protected side) for a row it cannot classify — so a candidate without a stated tier is protected rather than deletable, and a store predating the field, whose every row is unstated, retires nothing on a model verdict at all. It carries each candidate's stored `value_json` too, and the sweep hands it back as `expect_value_json` so its delete is a COMPARE-AND-DELETE. Without it the tier filter is defeatable by timing rather than by tier: the candidates are a write-time snapshot, the delete runs after a per-candidate LLM verdict, and `_lesson_key` keys on rule text plus scope alone — so re-tiering that rule in between (a delete plus a re-add, the documented way to change a tier) puts a DIFFERENT row under the same key, and an unconditional delete tombstones the replacement, including when the replacement is the `always` row the filter exists to protect. A body that changed is reported as kept, not as an error: the row this decided to retire is gone, and a contradiction against whatever replaced it is re-nominated by the next write touching the topic. This is the same guard the inline dedup pass already applies to its own deferred supersedes. The guard gates deletion only, so an `on_topic` rule already contained in an `always` rule is still declined as `substring_covered`. History consolidation's `_write_structured_memory` is a THIRD model-judged deletion path — its extraction prompt renders each `lesson.*` row as rule prose and invites a `{"key": ..., "delete": true}` item — and it carries the SAME invariant as the sweep, enforced at that call site (`_lesson_delete_decision`) rather than inside `delete_semantic`, since an explicit forget must still remove a standing rule and only the inference site knows the delete is a guess. It refuses a delete whose `lesson.*` row is not `on_topic` (an `always`, unstated or non-mapping row is protected), and its three protected causes are counted and logged apart: a tier refusal and an absent row at info, an unreadable row at warning, so a store outage is not hidden among real tier refusals. An allowed delete carries the checked `value_json` into `delete_semantic` as `expect_value_json` — the same COMPARE-AND-DELETE the sweep uses — so a re-tier landing between the read and the delete tombstones nothing, and a lost compare is logged and counted (`stale-skipped`) rather than vanishing into `0 deleted`. An ABSENT `lesson.*` row is refused too, not deleted unconditionally: the absent state is the intermediate state of that same delete-plus-re-add re-tier, so an unconditional delete there would race a concurrent re-add that recreated the key as a standing rule. The DECLINE carries the MIRROR of the same rule, because tiering is what makes "already covered" conditional: a submission is covered only while the covering row arrives at least as often as the submission would, and a covering `on_topic` row arrives only when the request is about it. So a STANDING submission (`always`, or unstated) contained in an `on_topic` row is NOT declined — declining it would drop the rule from every unrelated turn while reporting `substring_covered` for a row that does not cover it there, and a re-submit is declined identically so nothing recovers it. In that one direction the submission is stored instead, which can leave a standing rule beside the longer finding containing it; that duplicate is the price of not silently refusing to create the rule. `migrate_from_markdown` carries the authored tier across for the same reason the adjacent lines carry `repo_scope`, and in the same direction: an omitted `applies` reads as unstated, which every read path serves AS a standing rule, so dropping it would promote a row the user filed as a past finding into one injected in every session. It normalizes READ-safely (`authored_lesson_applies`, not the write path's raising form) because that loop reads `lessons.jsonl` directly, so a hand-edited or future-schema value migrates the row as unstated rather than aborting the migration. The listing surface is bounded too — `GET /api/lessons` returns one `limit`/`offset` window and carries `total` and `truncated` so `learn_list` can say `Showing N of M`; `VectorMemoryStore.get_lessons(limit, offset)` honours the offset only on the bounded read, and the unbounded read the scorers use ignores it. That route also reports each row's tier, and `learn_list` marks a finding as `(applies: on_topic)` beside the rule: every overflow notice sends the reader to these surfaces, so a row filed as a finding has to be legible there or a rule the model misfiled stops arriving with nothing to show why, and re-tiering (a delete plus a re-add) cannot even be diagnosed. Only `on_topic` is marked and only an AUTHORED tier is reported — a standing rule and an unstated row are both injected every session, so marking one and not the other would name a difference the injection path does not make. Contract: [learn-cron-dashboard](learn-cron-dashboard.md).

**Lesson ranking has a labelled recall set.** `kirocrew bench lesson-recall` writes a frozen golden set (`src/kiro_crew/eval/bench/data/lesson_golden_v1.json`: 40 hand-authored rules, 30 requests, each labelled with the rules it needs) into a throwaway `VectorMemoryStore` through `write_lesson`, ranks every rule for each request with `rank_lessons` (the query vector from `startup_lesson_query`, which embeds the request as explicit recall does), and reports recall@k, MRR@k and nDCG@k per query class: `distinctive_term`, `paraphrase` (no word shared with the rule), `common_word_trap` (the request's common words favour other rules), `long_request` (a first message of a few sentences, two gold rules each) and `short_request`. A rule the store's dedup merges or supersedes is refused by name rather than scored as a miss, and a vector run refuses a rule stored without a vector or a request that was not embedded, so a hybrid number never carries keyword-only rows. The default toy embedder and `--no-embeddings` are plumbing checks; `--real-embedder` is the semantic run. Measured with `qwen3-embedding:0.6b`: recall_any@3 is 0.967 with a vector and 0.800 on words alone, and the gap is the paraphrase class (0.833 against 0.167).

**`applies` is AUTHORED, never derived, and that is the whole reason it is stored.** No property of a stored row separates "a rule the user wants enforced in every session" from "something we worked out once". `source` does not: the consolidator can extract a real safety correction, and a human can type a note about last week's outage. `category` does not: its three values describe subject matter. Keyword shape does not: "always" appears in both classes and reliably in neither. A reader that guessed from any of those would re-decide the user's intent on every turn, and would fail silently in the direction that costs most. So `normalize_lesson_applies` accepts only the two literals, RAISES on a misspelling at the write path (there is no safe clamp — one choice injects a note into every session, the other demotes a standing rule, and both are silent), and treats an omitted value as the supported choice to leave the row unstated. The read path never raises: a hand-edited or future-schema value reads as unstated so one bad row cannot abort prompt assembly for every other lesson. The field is additive and absent when unset in BOTH stores -- the vector writer omits the key, and the JSONL writer drops a `None` through `_serializable` rather than emitting `"applies": null`, which would rewrite every legacy line on the next save and make the two stores disagree about what absence means -- so an unstated row is byte-identical to what the writer produced before the field existed; on the enrich path it is WRITE-ONCE like `category` and `repo_scope`, so enrichment cannot silently demote a rule. Re-tiering is its own call, `update_lesson_applies` (`PATCH /api/lessons`, the `learn_update` tool): it rewrites only that field on the one row the exact delete would select, under the row's own key, so its source, confidence, `created_at` and vector stay, and it writes nothing when the caller's `current` tier (`always` also standing for an unstated row) no longer matches or the body changed before the write. Setting `always` on an unstated row writes the authored tier, which `learn_list` renders the same and the rule tier then orders among the authored rules. On the JSONL fallback re-tiering stays a delete + re-add.

**The compatibility limit is real and is not papered over.** A store whose lessons all predate `applies` gets its reduction from the budget alone, not from classification: every row is unstated, so they all compete for the rule budget and the overflow notice is what tells the user which ones did not fit. Classification only starts helping as new lessons are written with a stated value. "Retain an unbounded number of unstated rules" and "a small fixed startup budget" cannot both hold; this is the side that was chosen, and the notice is the mechanism that keeps the trade visible instead of silent. No stored row is rewritten, reclassified or deleted to assign a tier.

Vector scoring builds one scorer per query (`_stored_similarity_scorer`) so the query vector and its norm are derived once instead of once per lesson — the same hoisting `_sqlite_vector_search` does for episodic rows. There is a numpy path and a stdlib fallback, because numpy is guarded by `_HAS_NUMPY`; both produce the same ranking. Stored lesson vectors are un-normalized (unlike episodic vectors, which are L2-normalized for FAISS inner-product scoring), so both norms are divided out per row rather than assuming unit length. A row whose vector has a different dimensionality than the query — a row written under a previous embedding model — is incomparable and scores 0.0, matching `_sqlite_vector_search` and `HybridRetriever._cosine_similarity`, rather than being truncated against the query's leading elements.

### Recurring tool failures (`failure_recurrence.py`)

A source of CANDIDATE lessons, not a writer of them. `scan(log, now=, window=)`
reads `tool_invocation` rows from the security event log with one bounded `recent()`
call covering the current window and the one before it, and `find_recurring()` groups
the failed ones (`denied`, `rejected`, `blocked`, `failed`, `failure`, `error`,
`timeout`, `expired`, and any `denied_*` / `rejected_*` outcome) by signature. It returns `Recurrence` records and
writes nothing: no lesson, no file, no event. Anything that turns a finding into a
lesson must show it to the person and write only on their say-so, through
`write_lesson()` like every other lesson.

- **Signature** = tool kind + MCP tool name (MCP rows only) + `metadata.rule_id` +
  the error text with paths, long hex ids and numbers collapsed (`normalize_error`,
  clipped to 120 characters, as are the tool kind, tool name and rule id).
  `turn_limit` / `child_escalation_limit` key on the error alone, so neither the tool
  that happened to be running nor its kind splits one class.
- **The `operation` of a non-MCP row is never read.** For a shell call it is the
  command line and can hold a secret; a bare MCP tool name is safe. A row is MCP when
  its tool kind is `mcp`, its `source` is `mcp` (the MCP dispatch refusals, which log
  the server name as the tool kind), or it names a `downstream_service`.
- **Recurrence** = two or more sessions, or two or more UTC days. One burst in one
  session on one day is not recurrence. Rows with an empty `caller_identity` (policy
  refusals often carry none) count by day only.
- **Trend** against the window before: `new` (no failures there), `growing` (more
  now), else `steady`.
- Other event types (`governance_decision`, `api_access`) and the `feature disabled`
  error are startup gating, and are skipped.
- The read stops at `DEFAULT_READ_LIMIT` rows of every event type, newest first. On a
  busier log the previous window is cut short and more signatures read as `new`; past
  that many rows in the current window alone, the current window is cut too.

**Where it surfaces.** `GET /api/sel/recurring-failures` (owner only; see sel.md) serves
the last 7 days, at most 50 findings. The global Memory view's **Repeated failures**
card (`website/src/pages/overview/MemoryFailuresCard.tsx`) lists them under every
memory mode, vector or not. "Draft lesson" opens an editable draft built from the
finding's name. A row whose log entries named no tool kind (`unknown`, no MCP tool or
rule) reads "Unnamed tool" with the `source` most of its rows carry under it, since a
non-MCP row's `operation` is its command line and is never read. Only "Save lesson" writes, through `POST /api/lessons` with category
`tool`, so the write takes the same validation, injection scan and dedup as a typed
lesson, and a refusal keeps the draft with its reason. There is no MCP tool or CLI for
the findings: the sandbox withholds the security log from foreign-harness children, and
`/api/lessons` is a mixed internal path an MCP caller reaches with the internal secret.

**The weekly note** (`dashboard/repeated_failures_notice.py`, opt-in). With
`memory.repeated_failures_notice` on (default off; a wrong-typed value reads as off,
with the loader's type-mismatch warning), the bell gets at most one note per 7 days on
the `system.memory` channel, and only when `scan` finds at least one recurring failure.
The note names no tool and quotes no error; its link (`/settings/memory?focus=failures`)
scrolls the Memory view to the card, which is where the findings are read. The
heartbeat calls `RepeatedFailuresNotifier.maybe_check` on every beat, which costs one
clock read: the first check runs 10 minutes after start and then once a day, in a task
of its own whose config read, state file and log scan run in a worker thread.
Restart-safe through `repeated-failures-notice.json` under the data home, the time of
the last note. It is written atomically BEFORE the note goes out, and a write that
fails sends nothing, so a failing write cannot repeat the note on every check. A
missing, unreadable or malformed file, a time without a zone, or a time in the future
reads as "not sent yet" with a warning, and the next send rewrites it. The switch is a
row at the top of the card (`RepeatedFailuresNoticeToggle.tsx`), saved through the
config PATCH (`memory.repeated_failures_notice` is in `_EDITABLE_CONFIG` and classed as
unable to widen what an agent may do). `test_repeated_failures_notice.py` pins
off-by-default, once a week, the restart read and each bad-file case.

### Conflict resolution: which layer wins

Priority, highest first. A lower layer never overrides a higher one:

1. **Lessons** (`lesson.*`, `user_explicit`, confidence 1.0)
2. **Semantic memory, user-explicit writes**
3. **Semantic memory, automated writes** (confidence ≥ 0.8 required)
4. **Preferences / projects** (consolidation-generated Markdown)
5. **Episodic memory** (relevance-scored fragments)
6. **Recent history** (time-decayed summaries)

Lessons top the memory ladder, and rank under the CRITICAL RULES ask policy: the
block header says each lesson binds under CRITICAL RULES but adds no ask case.
Every session-start rule block, from either store, and the block `memory_recall`
returns open with the same `LESSON_RULES_HEADER` (`lesson_validation.py`), which
first says "Follow explicit user rules; stored inferences do not override the
current user.", so a recalled inference never reads as an order the session
start would not give.
The `[Learned corrections]` framing is what makes a lesson beat a contradicting
preference in the same prompt.

| Conflict | Resolution | Code path |
|----------|------------|-----------|
| Lesson contradicts a preference | Lesson wins via the `[Learned corrections]` framing | `context.py` |
| Two semantic writes to one key in V1 | User-explicit writes win; automated writes cannot replace a user-explicit fact, and otherwise use the existing confidence precedence | `vector_memory._write_semantic()` |
| Two semantic writes to one key in V2 | Owner correction or verified transcript correction with matching revision replaces the fact; other changed automated assertions remain reviewable proposals | `vector_memory._write_semantic()` |
| Duplicate lessons in V1 | Substring dedup (contained-in-stored declines; contains-a-stored-one deletes it, longer wins), then topic-overlap dedup (shared keywords cover at least 50% of the LARGER keyword set; newer replaces older), then embedding dedup (cosine > 0.85; newer replaces older unless a stored near-duplicate outranks the write: `user_explicit` over a lower-authority source, or strictly higher stored confidence). No branch deletes a row that outranks the write by that same rule: the two lexical branches store the submission beside it, so a consolidation rewording never retires the user's own lesson. A non-mutating authority pre-pass decides semantic-match refusals before the scan; it skips the rows the earlier substring/topic branches claim. Every branch's deletions are deferred and execute only after the semantic write commits, so a call that stores nothing deletes nothing: a `deduped` verdict from any branch and a `refused` from the semantic write each preserve every live lesson row and report empty `superseded` (a lazy embedding backfill for a row the call read may still have flushed, which changes a vector and no lesson). `delete_semantic` takes an optional `expect_value_json`, carrying the comparison inside its own UPDATE, so a queued row is tombstoned only while its stored body is still the version the scan read and one a competing writer changed is skipped -- the same compare-and-write contract the lazy embedding backfill applies, atomic against another process, and what covers the write's own key once `set_semantic` has committed under it. A drain that stops partway (raised error, killed process) keeps the submission and leaves the rows it had not reached: the residue is a duplicate, never a lost lesson, and the next write matching those rows retires them. Every completed deletion is named in `LessonWriteResult.superseded` | `vector_memory.write_lesson()` |
| Distinct lessons in V2 | Different rule text coexists without substring, topic or embedding deduplication. Exact-rule enrichment remains; key-targeted corrections use the owner/revision machinery | `vector_memory.write_lesson()` |
| Contradicting episodic fragments | No explicit resolution: time decay plus MMR surfaces the newer/more relevant fragment | `VectorMemoryStore.search_episodic()` (`vector_memory_runtime/episodic_search.py`) |
| A semantic value is superseded | `_retire_stale_episodic()` tombstones episodic rows that quote the old value | the publication tail of `vector_memory._write_semantic()` (`vector_memory_runtime/semantic.py`), after the write commits |

### Memory across surfaces and channels

`ExecutionContext` is the immutable value passed across dashboard, channel,
subagent, schedule and workflow dispatch. It carries stable member identity,
`MemoryStoreRef(store_id, member_id)`, selection kind, provider template, privacy
mode and app ownership. The owning session/run/job record persists it. There is
no second memory-only registry to synchronize. A context is resolved before
awaited preparation and passed unchanged through queues and continuations.

Member names and provider template IDs are separate namespaces. A member selects
its exact configured store; changing a display name, template or project cannot
retarget that database. The global value is explicit `store_id="default"` with
no member ID. Invalid or unavailable member selection does not fall back to it.
Cross-member dispatch uses explicit `target_member` and ordinary delegation,
application and tool permissions. Without a target, child work inherits the
parent. A provider session with native context cannot be relabeled as another
member; create a new session.

`ContextBuilder.ensure_store` prepares the database in a worker thread and caches
only a validated handle. It opens it through `vector_memory.declared_store`, which
binds a V2 declaration to its canonical member identity (the admission
`open_member_database` takes) and gives every other declaration the existing V1
initializer. `kirocrew memory carve --store` and `memory export --store` open a
named store through the same function; a bare V1 `init()` refuses every member
database. It configures the embedding callable without reconciling
V2 storage on a read. Initialization, failed construction, cancellation and
cache retirement retain their existing handle ownership and locking rules.

V2 manual essentials resolve directly from canonical member configuration and
use guarded document reads without database preparation. Optional SQLite lessons
are included only when reads are permitted and the database is available. A
missing learned service produces an explicit diagnostic while manual essentials
remain usable. No JSONL/global learned fallback exists. Temporary performs no
learned-memory reads. Incognito permits ordinary read-only recall and denies
writes, corrections, lesson deletion and consolidation.

V2 `MemoryStore` delegates history and search to its attached vector store;
preferences/projects remain manual documents. Consolidation, record edits and
learned-rule operations address the exact prepared SQLite service. V1 retains
workspace Markdown, JSONL fallback and separate FTS; its startup context is the
bounded admission described above, with earlier activity behind `memory_recall`.

## Memory index (`memory_index/`)

A vector and word index beside each memory store, so V2 recall reads the rows worth
scoring instead of every row. Design and phases:
[rfc-memory-index](../../request-for-change/rfc-memory-index.md), tracked in
[#42910](https://github.com/kirodotdev/KiroCrew/issues/42910). `memory.index.mode`
(`off` by default) decides whether any of it runs; with `off` recall reads every row,
as before, and no change log exists. The `local` backend in `on` or `shadow` needs
usearch from the optional `memory-index` extra (`usearch>=2.26.6,<3`); its Linux
wheels require glibc 2.28+, so core installs do not depend on it. Without usearch,
`local.open` raises `MemoryIndexError` with install advice naming the extra's own
distribution. `StoreIndex` records the failure and logs one WARNING per instance;
recall keeps scanning rather than retrying the import on every query, until the
gateway installs a backend dependency (`store_index.note_backend_installed`), after
which each such index opens once more.
The gateway installs the extra itself the first time the index is turned on
(`dashboard/memory_index_install.py`): at start when the config already has
`on` or `shadow` with `local`, and through the `memory.index` live-config applier
when any writer (Settings → Advanced, the CLI, `config.json`) turns it on. It runs
in the background, never in a config apply or a recall: the same sandboxed,
wheels-only, minimal-environment `pip install` as Enable's `faiss-cpu`, with a
300-second bound, and never into the desktop app's bundled interpreter. One attempt
per switch-on; a failure rings the bell on `system.memory` with the reason and the
way back (turn Memory Index Mode off and on in Settings → Advanced), and recall keeps
scanning. usearch is Apache-2.0.
Every installer adds the extra from wheels only and warns instead of failing
when the host has none: `install.sh`, `install.ps1`, both branches of `cli.sh`,
the desktop build on macOS and Windows, and `kirocrew update`
(`platform/wheel_engine_extras.py`, whenever the tree it replaces does not carry
the extra yet).
`kirocrew doctor` prints one note under Vector Memory when `on` or `shadow` uses
the `local` backend and usearch does not import.

| Module | Owns |
|---|---|
| `contract.py` | `MemoryIndex` (a `typing.Protocol`), the `IndexDoc` / `IndexQuery` / `Hit` / `IndexStatus` / `EmbeddingSpace` / `StoreRef` records, the four capabilities (`vector`, `terms`, `substring`, `filters`) and `MemoryIndexError` |
| `exact.py` | `ExactIndex` (`exact`), the reference backend: every search scores every document it holds, in memory, nothing on disk |
| `local.py` | `LocalIndex` (`local`, the default): usearch HNSW (cosine, `i8` scalars, M=16; exact below `memory.index.exact_rows` vectors) plus SQLite FTS5 in `words.db`: `words_terms` (`detail=none`, `columnsize=0`, tokenizer `ascii`, over the `memory_v2.terms` string, with `fts5vocab` document counts). It stores no memory text and does not serve `substring` (no caller asks yet). Recall re-scores every candidate from the store's own float32 vector, so the `i8` scalars only choose candidates. Files are owner-only. One generation directory per build; `current` names the live one and `swap` repoints it with one rename; `adopt(name, build_seq=)` takes a generation another process wrote with `build_generation`. Saved vectors that lag the saved words read `stale` |
| `build_child.py` | `run_build_in_child`: a rebuild in a spawned child (`nice 10`, 2 BLAS threads) that writes a generation and sends back its name and seq; the parent adopts and swaps it. On any failure the parent builds on its own thread |
| `registry.py` | `backend_names()` and `create_index_backend(name)` over the built-ins only (`exact`, `local`). There is no public registration hook yet; it waits for the first real second backend |
| `conformance.py` | `run_conformance(factory)`: the checks every backend must pass, each reported `pass`, `fail` or `skip` (a capability the backend does not declare) |
| `changelog.py` | the store's change log: `memory_index_log` and the triggers that fill it, installed only while the mode is not `off` |
| `store_index.py` | `StoreIndex`, one store's index (owner lock, build, catch-up, candidates) and `index_for(store)`; `settings_from(memory_cfg)` reads `memory.index` |
| `recall_rows.py` | what V2 fact recall (`semantic_candidates_v2`) and episode recall (`search_episodic_v2`) read: candidates from the index in `on`, every row otherwise; `shadow_compare` for `shadow` |

**V2 recall use.** A V2 member store records which memories recall used in a side
table of its own, `memory_usage(ident TEXT PRIMARY KEY, last_used_at TEXT, uses
INTEGER)`, never on `memory_items`. `ident` is `memory_items.id` (an episode's uuid,
`key:<key>` for a fact or lesson). A use is a memory in what the model was given,
noted where that is final, never where a search fetched it: a fact line `get_semantic_context` kept within
its cap, an episode line `get_episodic_context` kept within its cap, a lesson a rendered
lesson block kept (`lessons.get_lessons_context`, both tiers of the background block and
the explicit block), and in `recall` the facts and episodes its bounded payload returns
(after the date filter, `fit`, the `memory.recall` keep hook and the payload bound) plus
its lessons when the payload still carries the lesson block. `search_episodic_v2` notes
nothing, and `recall_once` notes only after its last space check, so a retry after a
space change counts once. Each of these hands the ids to
`VectorMemoryStore._touch_last_accessed`, which on V2 only notes them in the caller's
`memory_usage.collect()` collection. Two callers open one, and each decides with the
session's memory mode, the same `injection_receipts.records_session` rule the receipts
and the recall outcome line use. The dashboard turn build (`prompt_assembly`, around
`build_message`; the early session-start read carries its uses in
`SessionMemoryReads.uses` and replays them) stores its collection on the turn
(`slot_ctx_uses`), and `_turn_dispatch_gates` keeps it with `slot.memory_mode` beside the
receipt write, after every refusal gate: a turn stopped before dispatch, refused for a
paused crew or a closing gateway records nothing, and the resumed turn records its own
build once. An agent's own `memory_recall` (`api_memory_recall`, internal auth with no
`store` query, mode from `resolve_session_memory_mode`) keeps only the ids its final
response still carries, after the provider and notebook merge and the response bound.
`memory_usage.keep` drops an incognito
or temporary session's uses before they reach the shared buffer, and a read outside any
collection (Memory page previews, Test recall, an export) records nothing. Kept uses go
to the gateway's buffer (`recall_pool._queue_touches`, one `Counter` per store); the flush
(`_TOUCH_FLUSH_SECS`, 300 s, and at pool shutdown) writes each store's batch in one
transaction, `INSERT ... ON CONFLICT DO UPDATE` adding to `uses` and setting
`last_used_at` to the flush time. So a recall commits nothing, and a flush writes one
small page per batch instead of rewriting memory rows (a row rewrite copies its vector's
overflow pages and would fire the reconcile and change-log triggers). The table is
derived and read only by `memory_list` (`dashboard/member_memory_records.py`), which
gives a V2 row `last_used` and `uses` when it has an entry; no score, decay or eviction
reads it. Member databases are opened without migration, so the table is not in the
provisioned schema: `memory_usage.record` creates it on its first write and every
reader treats its absence as no readings. It is an ordinary rowid table, so backup,
snapshot, export and the snapshot redactor carry it with the rest of the file;
`member_memory_merge` does not merge it, since it describes the target's own recalls.
Counts are approximate by design: readings buffered when a gateway exits without a
recall pool are dropped, a context build that does not run through the dashboard turn
records none, and inside a dispatched build a block the admission loop later drops whole
(the activity block) or a lesson block the protected-ceiling refit renders again still
counts as rendered. V1's `last_accessed_at` touch is unchanged and has no memory-mode
check, so a V1 read from an incognito session still stamps it.

**Change log.** Triggers on `memory_items` (crew lineage) or `semantic_memory` /
`episodic_memories` (V1), and on `memory_record_meta` identity columns, insert one
`(rel, ident)` row per insert, content update or delete: `("semantic", key)` or
`("episodic", id)`, never a value and never a rowid. An update of `last_accessed_at`
alone does not log. The AUTOINCREMENT counter (`sqlite_sequence`) is the store's
change counter (`changelog.current_seq`). A store built from the install's config with
`memory.index.mode: off` strips the triggers and the table at `init()` (nothing would
trim them); a store opened with no config leaves them. The snapshot redactor strips
them from a staged copy, beside `strip_reconcile_state`.

**Candidates: exactly the rows V2 could admit.** In `on`, with a ready index, recall
reads only the rows the index names, through its own `is_deleted = 0` and lineage
guard, plus every `pref.*` fact (a key range scan), then runs today's admission,
ranking and MMR unchanged. V2 admits a row on its cosine or on its shared terms, so
the index names both sets in full, each searched within its own relation (`rel`
filter):

- every vector whose cosine reaches the lowest floor recall uses for that query
  (`memory_v2.lowest_cosine_floor`: 0.57 plain, 0.55 for a query embedded with the
  model's query instruction) less a 0.02 margin for the `i8` scalars, so 0.55 or 0.53: the search deepens x4 from 256 until its
  last hit is under that, or hands the query back to the scan past 16,384;
- every row holding the keyword rule's `max(min(2, |Q|), ceil(|Q| / 2))` query terms
  (`terms`, `min_match`), or the scan when 4,096 rows match.

So the rows recall admits, ranks and renders are the scan's rows, at any depth:
exactly below `memory.index.exact_rows` vectors (every vector compared); above it the
vector side walks the HNSW graph, which can miss a row near the floor (measured
equal to the scan at 100k rows; `shadow` counts misses before `on` is used). The
change log's random install id (`changelog.log_id`) is part of the build's space
signature, so a log another process stripped and recreated rebuilds the index. A
fact recall with no query text (it keeps every fact) and an episode search without its
relevance filter (it keeps every row with a vector) keep scanning. Each hand-back is
counted in `StoreIndex.fallbacks`. In `shadow` the scan answers and `StoreIndex.shadow`
counts, per kind, the top-64 rows checked and the ones the index did not name.

**Freshness and ownership.** Before each search the index applies the logged changes
past its `applied_seq` (read back from the store, at most 2,000; more rebuilds). A
build reads one snapshot through its own read-only connection (no store lock held)
in a spawned child (`build_child.py`; one build per process), and swaps in when done:
on a thread the build's tokenizing held the interpreter lock, and a recall beside it
took 2.2x to 2.9x as long; beside a child it takes as long as with no build. Recall scans
until then. The embedding signature (`memory_meta` `embedding_space_sig` plus the
dimension) is part of the build; a change rebuilds. The index directory
`<store file>.index/` is owner-only, and one process holds its `owner.lock`; any
other process that opens the store scans. `VectorMemoryStore.close` closes the index
(saving its vectors, releasing the lock). `index_for` holds the same store lock
through lookup, construction and publication, so concurrent callers share one
index. A live change of `backend` or `exact_rows` closes that instance and opens a
replacement with the new backend settings, reusing the on-disk generation. Changing
between `on` and `shadow` reuses the instance. Builds use `StoreIndex.child_timeout`
(default `build_child.CHILD_TIMEOUT_SECS`); the child-build test uses 60 seconds.
An older stored format reads `stale` and rebuilds with format 2's `ascii` term
tokenizer, which keeps each normalized Python term whole, including non-ASCII marks.
The log has a hard bound that every writer enforces as it appends: the
`bound` trigger (named with `changelog._TRIGGER_PREFIX`), once a new row is `changelog.MAX_ROWS` (4,096)
seqs past the oldest one, deletes every row and leaves one `overflow` row. The
counter keeps growing, so an index that had not applied the dropped rows sees a gap
(`oldest_seq > applied_seq + 1`) and rebuilds. Whoever owns the index, and whatever
state it is in, no path grows the log without limit; the strips and the trim above
only keep it smaller and spare each write the trigger.
A change counter below the index's
`applied_seq`, or a log the index had to reinstall (writes made while none existed
reached no index), rebuilds. A catch-up advances `applied_seq` only on its last
write, so a failure part-way (a full disk) leaves those changes pending; the search
then scans and the next one rebuilds. Once `TRIM_EVERY` (256) applied rows pile up,
a catch-up trims them from the log; a reopened index that lags them rebuilds from the
store, never from the log. `off` strips the log at `init()` on both open paths,
member admission included, and `index_for` strips it (`changelog.strip_now`, its own
transaction) when the mode turns `off` while running. A backend that cannot open (no
usearch) strips it too and never reinstalls it, so a store with no working index
keeps no log. Only the process that holds the index's owner lock installs the log;
any other process on the store scans and never touches it. A `local` index opened `stale` never saves its
vectors on `close`, so it stays `stale` until a rebuild swaps. A built generation
whose `vectors.usearch` is gone opens `stale` the same way, and `adopt` refuses it.
The `current` pointer is a file in the data home that the gateway trusts, so only a
name the module itself writes (`gen-` plus 32 hex digits) is ever followed; any other
name starts an empty generation. Every delete goes through `_remove_generation`,
which removes only such a directory directly under the index root, never a link. Closing an index is
best effort (a full disk only leaves it `stale`): it always gives up its owner lock
and never keeps the store's connection open. `StoreIndex` takes the store's own `_db_lock`, never a
second lock, because recall already holds that one when it asks for candidates. A
named store's `memory.db.index/` is host-local state
(`memory_stores.STORE_INDEX_DIR_NAME`), so it never rides in a bundle.

Tested in `test/test_memory_index.py` (contract, registry, kit; the kit fails a
backend that keeps removed documents, shows a build early, or cannot open) and
`test/test_memory_index_store.py` (the log names writes and deletes but not reads and
copies no value; fact and episode recall on the index equal the scan and follow a
delete; `shadow` answers from the scan; recall scans while a build runs; `off`
strips the log at open; a build in a child process is adopted and answers like the
scan; a recreated log rebuilds; a full term window hands back to the scan and facts
are not crowded out by episodes; closing the store frees the owner lock; an `exact`
index opened empty is not ready; the index directory is host-local; `local` passes
the kit on disk and marks lagging vectors stale).

## Memory providers (`memory_provider/`)

Crew's memory has one seam with two implementations: Crew's own memory (everything
above) and a provider an installed App Kit app serves. `memory.provider` picks one of
three modes:

| Mode | Reads | Writes | Crew's own memory |
|---|---|---|---|
| `builtin` (default) | Crew | Crew | in use, byte for byte as without the seam |
| `replace` | the provider | the provider | on disk, untouched; comes back on a switch back |
| `augment` | Crew, then the provider's read-only block and recall hits | Crew | in use |

**One selection point.** `resolver.route_for(store_id, session_key=...)` is the only
place a provider is chosen; no caller branches on a provider id. A caller asks
`route.builtin_answers` (run today's code), `route.replaces` or `route.augments`. With
mode `builtin` and no id, `route_for` answers the shared `BUILTIN_ROUTE` without
reading anything but the loaded config, so an install that never chose a provider
takes exactly the path it took before.

**Frozen per session.** The first `route_for` for a session writes
`memory_provider_snapshot` (mode, id, app version, API version, and the named stores
pinned to `provider_mode: builtin` at that moment) into its metadata
record, and that session keeps it: a switch applies to new chats and never mixes two
providers in one conversation, including a switch that pins a store. A provider choice
is used only once it is saved: if the metadata write fails, nothing is cached, the route
is unavailable for that call (`SnapshotNotRecorded`) and the next call tries again. A session record that exists but cannot be read (`get_metadata_status` answers unreadable) is never frozen from config, since it may hold another provider's pin: the route is unavailable for that call, neither Crew's memory nor a provider answers, and the next call reads it again (`SnapshotUnreadable`). A session created before `memory.provider.switched_at`
freezes to `builtin`. Child work inherits its parent's choice before its first context
build (`resolver.inherit_snapshot`, called from the subagent run; best effort, so an
unreadable parent record leaves the child to freeze from config).
`memory.provider.id` is kept when the owner switches back to `builtin`, so frozen chats
stay on their provider.

**No silent fallback.** A provider whose app is disabled or missing, whose backend the
health watch does not report healthy, that sends memory off the machine without the owner's consent, that cannot isolate a
Bot's store (`multi_store: false` for a store other than `default`), or that is asked
for in a Shared Crew, gives a route with `unavailable` set. Prompts then carry
`[Memory unavailable] <name> did not answer (...)`, recall carries a notice, and
`learn_add` answers `refused` / `provider_unavailable`. Crew's own memory never stands
in. A resolver fault for a configured provider reads the same way
(`chokepoints.session_route`).

**Contract.** `contract.py` (contract v1; it has not shipped, so it changes in place):
`ProviderScope` (built by Crew from the execution record: `store_id`, `member_id`,
`memory_mode` persistent or incognito, `session_id`, `project`, `principal`),
`MemoryItem` / `NewItem`, `WriteResult` (the lesson vocabulary: `inserted`, `enriched`,
`unchanged`, `deduped`, `refused`; `delete` answers `deleted` or `unchanged`),
`Capabilities`, `Changes`, `Revision`, and the errors `ProviderUnavailable`,
`ProviderRefused`, `ProviderReadOnly`, `ProviderNotSupported`, `ProviderConflict`,
`ProviderInvalidResponse` (each may carry `retry_after_secs`). Every answer is
validated; an answer over 200 items or 512 KB is invalid.

- **`connect`** is the first call. Crew sends `crew.api_versions`, `crew.want_mode`
  and the kinds it speaks; the provider answers its name and version, `egress`,
  `read_only`, `ops`, `kinds`, `search` (lexical, semantic, filters), `writes`
  (`verbatim`, `preserves_timestamps`, `keeps_origin`, `idempotent`, `dry_run_put`,
  `max_batch`, `max_text`), `history` (`revisions`, `retired`, `changes`), `ingest`
  (`none` / `raw` / `items`), `isolation` (`multi_store`, `principal_auth`),
  `documents` (`none` / `read` / `readwrite`), `steering` (only `none` in v1) and
  `max_page`. A read-only answer drops its write ops; `changes` and `revisions` count
  only with their `history` flag. `AppMemoryProvider` keeps the answer for ten
  minutes and asks again on a switch and on `GET /?probe=1`.
- **Ops.** Required: `connect`, `health`, `context`. Then `search`, `get`, `list`
  (cursor, kinds, `status` `active`/`draft`/`retired`/`all`, `updated_after`), `put`
  (`idempotency_key`, `item_id`, `expected_revision`, `dry_run`), `delete`; optional
  `put_batch` (per-entry results, at most `max_batch`), `changes` (upserts and deletes
  since a cursor), `revisions`, `ingest`. Deadlines: `context`
  `memory.provider.timeout_secs` (default 3, 0.5 to 10); `connect`, `health`, `search`,
  `get`, `list`, `revisions` 5 s; `put`, `delete`, `changes` 10 s; `put_batch` 30 s;
  `ingest` 60 s. Each deadline bounds the whole exchange: every read gets only the time
  left, and a timer shuts the socket at the deadline, so reads inside `http.client`
  (repeated `100 Continue` heads, chunk framing) cannot outlast it.
- **Envelope.** Kinds `preference`, `fact`, `episode`, `summary`, `rule`, `finding`,
  `index`, `note` and `document` (one whole Markdown document, `meta["crew.doc"]`
  `preferences` or `projects`). Items carry `created_at` / `updated_at` on writes too,
  `origin` (`provider`, `store`, `id` it was first written under), an optional
  `revision`, `status` (`active`, `draft`, `retired`; Crew's superseded, expired and
  forgotten become `retired` plus `meta["crew.retired_reason"]`) and reserved meta keys
  `crew.source`, `crew.confidence`, `crew.importance`, `crew.written_by`,
  `crew.session_key`, `crew.derived_from`, `crew.category`, `crew.retired_reason`,
  `crew.doc`, `crew.value_json` (a fact whose text is its JSON value), `crew.tags` (an
  episode's tags as a JSON list; tags and `crew.importance` are written back on import) and `negative`,
  which a provider returns as written (at most 50 pairs). A fact Crew deleted is refused
  by an import (`deleted_in_crew`), never restored behind the owner.
  Timestamps are Unix seconds up to the end of year 9999 (a millisecond value is an invalid answer). Text caps: 8,000 characters, 64,000 for a `document`; longer text is cut and marked on
  read and refused on write. Embeddings never cross the wire: a provider ranks with its
  own index.
- **Mode gaps.** `Capabilities.mode_gaps(mode)` names what a mode lacks. `augment`
  needs `context` or `search`. `replace` needs a writable provider with `get`, `list`,
  `put`, `delete` and `search`, the kinds `rule`, `finding`, `preference`, `fact`,
  `writes.verbatim` and `writes.idempotent`; `ingest: none` is allowed once the owner
  acknowledges that automatic learning stops. A Bot store needs `isolation.multi_store`;
  a Shared Crew needs `isolation.principal_auth`. Global V1's Markdown documents move
  only to `documents: readwrite`; otherwise they stay in Crew and the plan says so.

**What stays Crew's.** Identity and routing (the provider gets `store_id` and
`member_id` and never picks them), memory modes (`temporary` never reaches a provider:
`scope_for` returns `None`; `incognito` never reaches `put`/`delete`/`ingest`),
governance, the write switches, route auth, budgets and block framing, content screens
(the volatile-fact refusal and injection scan run before `put`; what a model wrote, a
consolidation item or raw transcript span, an agent's or a task's lesson, a recall query and the
user's message sent as the context query or the per-message lesson search, has credentials
and exfiltration URLs redacted from every field (text, title, scopes, meta) before it is sent (`migration.redact_model_written`), while an
owner's own move or import is sent as written; every item's text and the
provider's display name go through `markers._scrub_turn_lesson` and the fence
neutralizer before a block), the sandbox, egress consent, steering, and manual member
documents (persona, rules, briefing, guides).

**Harness memory pin.** `harness_pin.harness_memory_settings` answers
`{"userMemoryOptIn": {"enabled": false}}` while `memory.provider.mode` is `replace`, and
nothing otherwise. The spawn handshake (`runtime_spawn_launch._handshake_client_capabilities`)
merges it into `_meta.kiro.settings` only inside its `client_meta_settings` branch, a
positive capability of the harness, so a harness without that channel is sent nothing,
and in `builtin` and `augment` mode the harness keeps deciding as before. The pin is
judged once per spawn from config, because `initialize` is per process: a process
spawned before a switch keeps what it was sent until it restarts.

**Each path in `replace` mode.**

| Path | Replace |
|---|---|
| Member essentials | Crew (Bot configuration) |
| Preferences, facts, activity index, `[Memory activity]` | provider `context`, rendered by `render.session_parts` into the same budgets. Global V1's `preferences.md` and `projects.md` stay in Crew for a provider without `documents: readwrite` and are still read (`chokepoints._crew_documents_parts`); Crew's facts and lessons never stand in |
| `[Learned corrections]` / `[Learned experience]` | `rule` / `finding` items, the rule and findings allowances |
| `[Memory tools]` | Crew, naming the provider |
| Per-message lessons | provider `search(kinds={rule})`, max 3, 2,000 characters |
| Post-compaction lessons | the session's cached rules block, no new call; one context call when this process has none cached (a chat resumed after a restart, `render.rebuilt_rules_block`) |
| Early reads (`prefetch_session_memory`, `embed_startup_query`) | skipped; the build asks the provider itself |
| `memory_recall` | provider `search`, active items only, narrowed by the call's `kind`, `since`, `until` and `as_of` (an undated item does not answer a timed query); the recall decision point's keep hook still narrows episodes |
| `learn_add` / `learn_list` / `learn_remove` / `learn_update` | `put` / `list` / `delete` / `put(item_id)` (`lesson_routes.py`), same names and answers. Each call sends its own idempotency key, so a lesson removed and added again is stored again; `learn_update` changes only the tier and keeps the rest of the item, written against the item's `revision` (`expected_revision`; a provider that gives no revision answers `unsupported`, a stale one `conflict`). `learn_remove` and `learn_update` change nothing when the lesson scan stops at its bound (`too_many_lessons`) |
| Consolidation | triggers, lease, snapshot, retry gate and marker stay Crew's; publication goes to `consolidation.publish`: `ingest: raw` gets the span, `ingest: items` gets Crew's own extraction (without Crew's stored memory in the prompt) through `put`, each keyed by the session, span and the item's own kind and text, so a retried span extracted in another order replays no item's write for another; `ingest: none` takes nothing. The preference-only pass is done without a call, so its window moves on |
| Dashboard editors, records, bulk, promote, retired restore, seed | 409 `memory_provider_active` (Crew's memory stays readable) |
| Change-card history line, built-in app episode import | skipped with a log line (`resolver.note_skip`) |
| Task-runner lessons, onboarding import | provider `put` |
| CLI `learn` | through the gateway's `/api/lessons`, after the same lesson origin gate the builtin path runs for a call from an agent's shell; gateway down is exit 2. A call the gateway does not answer within 30 s is exit 2 too, reported busy rather than down (`loopback_http.deadline_expired`), and an add or remove names `learn list` before a retry. `memory migrate`/`carve`/`dream`/`import`/`forget`/`restore` and `memory retired --restore` refuse when a provider replaces the store the verb names (`--store`, else the global store) |
| Embedding repair, Dreaming, migration and backfill, V1 history prune | paused (`builtin_background_allowed`); embedding repair and Dreaming ask per store, so a store pinned to `provider_mode: builtin` keeps both |
| Backups, snapshot, portability | Crew's own data only; the UI says the provider backs up its own |

`augment` changes two rows: session start adds `[Memory from <name> (read-only)]` after
Crew's blocks, at most a quarter of the discretionary pool, and `memory_recall` appends
the provider's hits after Crew's. Every writer stays Crew's.

`test_memory_provider_writer_coverage.py` names every chokepoint and secondary writer by
module and function and fails when one stops reaching the resolver.

**Crew's own memory through the contract.** `builtin.BuiltinMemoryProvider` maps the
contract onto today's functions (lessons via `write_lesson` / `delete_lesson`, facts via
`set_semantic` / `delete_semantic`, episodes via `write_episodic` / `delete_episodic`),
with ids `lesson:<key>`, `lesson:jsonl.<n>` (Global V1's lessons file), `fact:<key>`,
`episode:<id>`, `doc:preferences` / `doc:projects` (one `document` item per Global V1
file) and `doc:history.<date>` (one `summary` per history day, `created_at` that day).
`list` returns timestamps and provenance in reserved meta; `revisions` reads
`memory_revisions`. A move writes a document into an empty file and refuses a different
one with `document_differs`; an explicit edit replaces it. A Memory V2 store lists no
documents (its anchors are member documents). It does not keep timestamps or origins on
write (`preserves_timestamps` and `keeps_origin` are false), and it refuses an item that
is not `active` (`status_<status>_not_kept`), since its writers keep no draft or retired
state. Every `inserted` answer names the new id. The prompt builders and the
recall route do not use it; the host item routes, moves and the conformance kit do.

**Moves.** `migration.py` runs a move between any two providers as a persisted job:

| Phase | What happens | Writes |
|---|---|---|
| Plan (`dry_run`) | refused like the run when the target takes no writes or does not replay keys; lists the source page by page; an item read already cut (past its kind's cap) is `refused:too_long`, never moved short; counts per kind and planned outcome (`would_write`, `refused:content_screen`, `refused:too_long`, `skipped:kind`, `skipped:from_target`, `skipped:documents_stay`, `skipped:retired`); keeps 20 samples per kind (300 characters, in memory only); asks a `dry_run_put` target for its dedup answer on them | none |
| Run | only into a target that replays a repeated key (`writes.idempotent`); `put_batch` (or `put`) in the target's `max_batch`, keyed `crew-move:<job>:<hash of origin and source id>` (two source records can share a kept first origin); each batch appends one ledger line per item (`origin_id`, `target_id`, `outcome`, `text_sha256`) as it lands (the wire refuses an `inserted` answer without an id, so the batch stays pending), and each page saves the checkpoint. While a page is in flight the job also saves the counts at the committed cursor (`page_start`), and a resume after a restart restores them before it reads that page again, so the page is counted once. A resume settles a pending batch before it pages again. Only a missing ledger reads as empty; a damaged or unreadable one fails verify and undo. A batch retried after a lost reply, or a page a resumed job sends again, replays its keys; the contract has a replay answer the key's first outcome and id with `replayed: true`, so an item this job inserted stays on the rollback list and one that already existed (`deduped`) never joins it. An item over its kind's text cap is refused by name (`refused:too_long`), never shortened; an import refuses such a line the same way. A provider that asks to wait more than 5 times on one batch pauses the job, and a cancel is honoured between attempts. A page is counted whole: a page that pauses or fails gives back its counts, so a resume counts it once. A finished plan keeps its samples in the gateway's memory (the last 20 plans), never on disk. Plans and moves are kept 20 each, apart, so a plan never evicts a move's ledger | target only |
| Verify | reads back 2% of the inserted ids (20 to 200) and compares text hashes; a mismatch or an id that cannot be read leaves the job `failed` (resume or undo), never `done` | none |
| Rollback | deletes from the target every id the ledger marks `inserted` by this job, nothing else. Each batch's source ids are saved in the checkpoint (`pending_ids`, ids only) before the send and cleared once it is ledgered. A rollback first settles a batch whose reply was lost: it reads those items again (from the source, or for an import from the same file sent with the undo, else 409 `unacknowledged_writes`) and replays their keys, which answer the first application's outcome and id, so a cancelled move is settled too. A pending item no longer in the source keeps the undo open (`rollback_failed`) rather than be dropped. A refused delete leaves the item there and the job `rollback_failed`. A cancel during an undo stops it before the next delete (`rollback_failed`, ledger kept, so undoing again finishes it). A cancel while a resume or undo is still being prepared reaches the runner that starts (`_cancel_requested`), so it never runs over the cancel. A rollback that fails or is interrupted is `rollback_failed` and continues only as a rollback, never as a resume, so undoing a move cannot run it again | target only |

Every written item carries its first `origin`, so a switch back skips what came from the
target, unless it was changed while away (kind, text, scopes, status, title, negative
clause, category, value type, an episode's tags or importance differ from the target's own item): that is `conflict:changed_since_copy`, reported and
never written over the original. A failed read of the original fails the job (it pauses or fails), never reads as "gone". Crew's content screens run on every item before it is written. A provider error
with `retry_after_secs` waits that long (at most 300 s); three `unavailable` answers in a
row pause the job. Job state and ledger file IO runs off the gateway loop. State lives in `memory_provider_migrations/` (`<job>.json`,
`<job>.ledger.jsonl`; counts, ids and hashes, never text), the last 20 jobs kept; a job
found running at start reads as `paused` and resumes from its checkpoint. The directory
is READONLY in the sandbox and withheld from a foreign harness: a writable ledger would
let an agent choose what a rollback deletes. A move never switches memory, and no job
deletes from Crew's own memory; moving into it is refused while a provider replaces it.

**Export, import.** Export is JSONL `kirocrew-memory/1`: a header (`provider`, `store`,
`member_id`, `exported_at`, `crew_version`, `include`), one wire item per line
(`?include=retired,revisions` adds retired items and history), and a trailer with the
item count, the count per kind, the count of `cut` lines and the SHA-256 of the item
lines. A line whose item was read past its kind's cap carries `cut: true`, and an import
refuses it by name rather than restore it short. An import whose trailer does not match
is refused as cut off or changed; one without a trailer imports with a warning. Import (32 MB at most) runs as a move job from `file:<hash>`.
Its job notes name the first 20 refused lines and count the rest; a file with no
importable line is refused (400 `invalid_import`) naming the first 5, counted the same
way. A file of more than `MAX_ITEMS` (100,000) items imports the first `MAX_ITEMS`
with one warning that the read stopped there (its trailer is never read); warnings
are never cut.

**Conformance kit.** `conformance.run(provider, write=...)` checks connect, health,
context, search, list and get, paging to the end and `status=all` for a provider that
keeps retired items; with `write`, put, idempotent put, the verbatim round-trip, kept
timestamps and kept origin (each when the provider claims it) and delete (a read-only
provider must refuse `put`). Write checks run only on a provider that can `delete`, use
a kind it advertises (`Capabilities.kind_for`), and remove every probe they inserted
whichever check fails. `python -m kiro_crew.memory_provider.conformance --app
<app>[/<provider>]` runs the read-only checks through the gateway. The route refuses
Crew's own memory (400 `not_an_app_provider`): the kit's fixed `conformance` store is
not one Crew declares. With `write` and a
`bench` section it also checks that `reset` refuses a live scope, empties a bench store,
that two bench stores do not see each other, that `as_of` hides a later item when
claimed, and that `settle` answers.

**Provider benchmarks (`eval/bench/`).** The contract carries a benchmark through
five additions: a `bench` section in `connect` (`BenchCapabilities`: `scratch`,
`reset`, `settle`, `as_of`, `usage`, `deterministic`, `max_scratch_stores`,
`max_concurrency`; absent means every flag false), `ProviderScope.purpose`
(`bench` only through `bench_scope(run, unit)`, store id `bench/<run>/<unit>`;
`is_bench` needs both), the `reset` and `settle` ops, `as_of` on `search` and `context`
(`search_as_of`, `context_as_of`), `at` and `session_at` on `TranscriptSpan`, and an
optional top-level `usage` block on any answer (`Usage`; absent is unknown, values
capped). `reset` is refused client side for any scope that is not a bench scope, before
a byte is sent. A bench scope never reaches `resolver.route_for`: the runner calls the
provider object directly through `ProviderTarget`, on a client of the run's own
(`AppMemoryProvider.run_copy`), so live chats' `usage` never counts toward a run. A remote
provider is benchmarked without the live-memory egress grant: a public suite sends no Crew
memory, and a copy of own memory needs the run's own acknowledgement at plan and at resume. Crew's own memory is never
benchmarked through `BuiltinMemoryProvider` (it maps a store id to the person's store);
`ScratchBuiltinTarget` opens one temporary `VectorMemoryStore` per unit and reuses the
retrieval ruler's `ingest_instance` and `retrieve_for_query`. Baselines `none` and
`recency` give the floor and the long-context reference.

Suites (`eval/bench/suites/`): LoCoMo and LongMemEval through the existing adapters,
BEAM (100K and 500K), MemoryAgentBench FactConsolidation and EventQA (Parquet, read
only when `pyarrow` is installed; otherwise a refusal naming it), PersonaMem v2 (32K,
multiple choice), PrecisionMemBench (must-include and must-exclude assertions, no LLM),
Crew's forget suite (built at run time; removed, leaked and collateral rates) and
isolation probe (two stores held at once; a hit with the other store's origin or its
marker text is a leak, and the count must be 0), and HaluMem (off by
default; CC BY-NC-ND, converted in memory only). Data is fetched on demand from pinned
revisions (`datasets.SUITE_SPECS`, `beam_spec`, `personamem_history_spec`); nothing is
vendored, and suites whose license is not stated upstream are left out. Each unit is
one store: prepare (reset), write in time order or replay sessions, settle (polled up
to 600 s), query at the largest `k` with `as_of`, optionally read and judge, optionally
forget and probe again, read back for extraction, reset. The ledger records each
scratch store and whether its reset read back empty; `stores_to_reset` ignores any line
outside the run's own `bench/<run>/` prefix. Results (`<run>.results.jsonl`) hold ids
and scores only, and are read once per provider, unit and query, so a unit a restart
ran again is counted once. A unit still indexing when the 600 s settle wait ends is
not scored and the run says so in its warnings. A cleanup reads a store as empty only at the end of its listing (an empty page with a cursor is not empty). A resume refuses (409 `provider_changed`) when a provider's version, app version or capability fingerprint differs from the run's plan, so a report never pools two configurations. One runner per run and per move job: a second resume or rollback of the same id while one runs or is being prepared is refused with 409 (`run_busy`, `job_busy`). A restart resumes at the next unit; `max_llm_calls` stops a run, for good (it does not resume),
`budget_exhausted`. The report (`kirocrew-bench-report/1`) gives each provider M1 to
M12 with a bootstrap 95% interval, `n/a` with a reason where a dimension cannot be
measured (never zero), a text-overlap proxy labelled `proxy` for a provider that keeps
no origin, and paired sign tests on the same per-dimension metric as the provider's own section.
Every hit keeps its rank: an unattributed or repeated hit is a non-gold place, never
dropped. Answer mode renders hits through the provider render
path's own framing and neutralizer and runs a reader and judge on the `background` role
model (`agent.resolve_model("background")`, `"auto"` by default); prompt hashes and the
resolved models go into the report, and `compare` refuses runs that differ in suite,
variant (for own memory, the eval set), seed, instance limit, cut-offs, budget, models or prompts. The newest 20 runs are kept.

The own-memory builder (`own_memory.py`) copies each chosen store through a read-only
SQLite connection into `evalsets/<id>/source/` (a private V2 store through its member
admission), reads it with Crew's own item converters and then deletes the copy (a
build that fails deletes the whole `evalsets/<id>/`), drops (never masks) every item
either redactor would change, and builds
probes: P1 rare key terms, P3 knowledge update from `memory_revisions` (the old value timed by its own snapshot, the current one by its last update), P4 date windows
with `as_of`, P5 lesson triggers from the lesson's session, P6 abstention, P7 forget,
P8 precision, and P2 paraphrases only with `llm_probes`. The set is
`kirocrew-evalset/1`, owner-only. Runs and eval sets live in
`memory_provider_bench/` (READONLY crew-home leaf); routes are in
`dashboard/handlers/memory_provider_bench.py` (see `security.md`).

## Skills (`skills.py`)

Markdown files at `~/.kiro/crew/skills/{name}/SKILL.md` with optional YAML frontmatter (`name`, `description`, `always`).

Builtin skill bodies remain independently usable by custom and lite agents that
may not receive the default base prompt or deferred tool descriptions. Condense
repeated prose within a skill, using local section references for shared steps,
but retain its executable syntax, schemas, consent/refusal rules and resources.
Do not replace these contracts with a pointer to unseen base instructions or
introduce fragment-loading machinery solely to deduplicate prose.

Frontmatter is parsed line-by-line (`_parse_frontmatter`): only a column-0 `key: value` line is a field. A value that is a bare block-scalar indicator (`>`, `|`, optionally chomped with `-`/`+`) is resolved from the indented lines that follow — folded (`>`) folds single breaks to spaces while preserving blank-line counts and more-indented line breaks, literal (`|`) preserves newlines — so a multi-line `description` still routes. Explicit indentation indicators (`>2`) are not supported. The other frontmatter readers stay reconciled with this resolution: the onboarding import gate treats a bare indicator as an activating `always` value (fail-closed), the auto-skill update path's `history._frontmatter_value` resolves block scalars the same way, so a live skill's block-scalar `description`/`triggers` survive the staged-candidate round-trip instead of collapsing to the indicator character, and the skill-provider preview endpoint (`dashboard/handlers/discover.py`) parses SKILL.md with the loader's own grammar, so the previewed name/description match what the installed skill will show.

Supports nested directories (e.g. `skills/utils/tiny-url/SKILL.md`). The skill name is the relative path from the skills root (e.g. `utils/tiny-url`).

Cold discovery overlaps filesystem I/O through a bounded worker pool. Global
directory probes are committed in sorted depth-first order, preserving the same
winner for aliases and pruning cycles before descent. Confined project walks
retain their descriptor-pinned traversal. Metadata reads use bounded batches,
carry the caller's context variables, and join before returning; catalog size
does not determine the number of threads or queued futures. The usage ledger
stays on the calling thread. Prompt construction derives pinned instructions
from the admitted metadata rows instead of scanning the catalog again. It still
discovers every eligible skill and delivers required instructions on the first
turn; a cold catalog is not silently treated as empty. Metadata term replacement
uses a path index, so refreshing one skill does not scan every other skill's
terms. Opening an existing cache adds this index without discarding its rows.
Debug catalog logs separate snapshot loading, directory scanning, metadata
assembly and index persistence. This reduces cold latency without promising a
constant-time scan of an arbitrary filesystem.

**Loader composition (`skills.py`, `skill_runtime/` and the `skills_*` owners).**
`SkillsLoader` keeps its state, its locks and every member it had, each with the same
name, kind and signature. Its behaviour lives in two families of owner modules. A member
that delegates to `kiro_crew.skill_runtime` keeps a one-line body in `skills.py` that
calls the function owning the rule:

| Module | Owns |
|---|---|
| `catalog` | The three `_iter` tiers, the `skill-catalog-refresh` worker and its generation and epoch fences, admission of stored snapshot rows, root enumeration in precedence order (`_iter_uncached`), disabled-app filtering by owning app (`_owning_app`), expansion of an agent's `skill://` mapping (`_scoped_entries`) and enumerated-name lookup |
| `listing` | `list_skills` rows, the `owned` hint and delivery counts, the byte-identical duplicate filter, and the reader-side frontmatter helper (`_readable_frontmatter`) every per-turn reader degrades through |
| `delivery` | `get_context` (bounded directory, required bodies, legacy reader, project bodies) and its ranking, `split_triggered` and `trigger_hint` |
| `search` | `search_skills_report` (the matches plus that call's `incomplete` flag, as `SkillSearchReport`) and its body matching, exact reads while a first walk runs, and `$skillname` resolution |
| `read_credit` | Direct-read attribution (`resolve_tool_read_keys`, `credit_skill_reads`), ledger alias folding and `_record_use` |
| `authoring` | `create_skill`, `update_skill`, `set_pinned` and `set_inject_on_trigger` |
| `auto_skills` | Generated-skill create, refine and similarity, the lifecycle (archive, restore, eviction), the slug allocator and staging, and queue dismissal and pruning |
| `versions` | Live auto-skill versions, `.versions/` snapshots and their pruning, and the frontmatter rewrite an update approval writes |

A member whose body lives in a top-level `kiro_crew.skills_<role>` owner is bound instead:
the owner's module function carries the member's name and takes `self`, left unannotated
so every pinned signature is unchanged, and the class binds it by name
(`load_skill = _body_reads.load_skill`, `staticmethod(...)` for a static member), under one
comment header per owner. The module-level code these owners hold is re-imported by
`skills.py`, so every public name, and every name a test patches through
`kiro_crew.skills`, stays importable from it as the same object:

| Module | Owns |
|---|---|
| `skills_auto_model` | The `auto/` namespace and its on-disk layout, `AutoSkillProvenance` and the generated `SKILL.md` renderer, `ClaimRefusal`, and the pending-queue observer hooks |
| `skills_discovery` | The skills directory, the packaged and trusted provider roots, the installed package's RECORD admission of a hardlinked `SKILL.md` or packaged built-in skill file (`kiro_crew/builtin_skills/`), screening and adoption of the configured extra roots (`reconfigure`), the tree walk `_iter_skill_files` with its no-follow traversal of a trusted project, and the bounds on how long a walk's answer is served |
| `skills_builtin_provenance` | The tree fingerprint, the provenance marker, the ownership check (`_verified_unchanged_fingerprint`), `installed_skill_currency`, the released-former-built-in skip it shares with the sync (`_ships_for_released_app`), the shipped table of the app each packaged copy names, kept after the copy leaves the package (`_recorded_skill_apps`, `data/packaged_skill_apps.json`), and the deployed cron-script source verdicts |
| `skills_builtin_sync` | The packaged-skill sync (`_ensure_builtin_skills`, `sync_builtins`) with its claim, retirement, quarantine and opt-out carry, stale and relocated cleanup (`_RELOCATED_SKILLS`), and `remove_retired_conductor_skill` |
| `skills_body_reads` | The project trust key and its audit, the enumerated-read choke point (`_read_enumerated_skill_bytes`) and the frontmatter cache, `load_skill` and the global body reader, exact-key reads of the scoped catalog with their paging, and the shapes that mark a tool call as a skill-body read |
| `skills_selection` | `get_always_skills`, `get_triggered_skills` with its `trigger_score` call and the live per-message cap, the `repo_scope` gate, `scoped_skills`, and the user-first order of the startup index and the bounds it is rendered under |
| `skills_candidate_tree` | A pending candidate's tree read without following a link: the link screen, the top-level layout guard both the verdict and the approve paths enforce, and the script collection walks with their entry and depth budgets |
| `skills_review` | Operator review of untrusted skill text: the pending list, detail, script verdict, update preview and both approve paths, the consent picker's `catalog_project_skills`, and the redaction of everything they serve; it is the module `security_posture` registers as the pending detail and promotion redaction sink |

`skills.py` keeps `__init__` and `close`, the `skill_runtime` delegates, `delete_skill` and
`_safe_name` (the link-screen baseline names `SkillsLoader.delete_skill`), `search_skills`,
the frontmatter grammar (`_parse_frontmatter`, `_parse_frontmatter_text`,
`strip_frontmatter`), and three constants it defines itself (`_DIR_FD_SUPPORTED`,
`_DOLLAR_SKILL_PATTERN`, `_MAX_DOLLAR_SKILLS`). Every other constant a `skill_runtime` owner
reads through `kiro_crew.skills` is defined in the `skills_*` owner whose row above names
its bound, and re-exported by `skills.py`. Code a repository guard pins by path goes to a
`skills_*` owner; the loader's other rules go to a `skill_runtime` owner. One exception:
`read_auto_skill_body` refuses a link with `os.path.islink` and stays in
`skill_runtime.versions`, so the link-screen baseline keys it by that path. Trust
enforcement and its audit stay beside the choke point they feed, in `skills_body_reads`. A
function a loader member delegates to or binds carries that member's name, which keeps the
link-screen gate's name-keyed resolver set unchanged.

A `skill_runtime` delegate passes the loader first; the function works on the loader's
state under the loader's locks, reaches other loader behaviour through `loader.<method>()`
so a class-level patch reaches every caller, reads the facade's constants and every name
the facade imports from another `kiro_crew` module through `kiro_crew.skills` at call time,
and logs on the `kiro_crew.skills` logger. A patch of one of those names on the facade
therefore still reaches the moved code. A helper that moved is patched on its owner module,
and a sibling owner calls it as an attribute of that module
(`_listing._dedupe_identical_skills(...)`), never through a by-name import, so the patch
reaches every caller.

A bound `skills_*` function reads its names as its own module's globals, and `skills.py`
installs the facade mirror (`kiro_crew._facade_mirror`) over the `skills_*` owners: a write
of a name `skills.py` binds reaches every owner binding the same object, so
`monkeypatch.setattr(skills, "sel", ...)` reaches the moved readers exactly as it reached
one module global. The two pending-queue hook globals live in `skills_auto_model` alone,
because their setters rebind them there, and the mirror serves reads and writes of them
through `skills.py`. The `skills_*` owners never import `kiro_crew.skills`, log on the
`kiro_crew.skills` logger and keep their bodies' `self.<member>()` calls, so a class-level
patch reaches them too. A bound function's `__module__` and `__qualname__` are its owner's
(`kiro_crew.skills_body_reads`, `load_skill`); the generated link-screen baseline keys
sites by that owner file and name. A moved class keeps its owner's `__module__`, except
`PendingApprovalRefused`: a traceback names a raised class by it, so it keeps
`kiro_crew.skills`. `skills.py` imports every owner when it loads and
re-exports every public name that moved and every name a test patches through it; a
private name only its owner reads stays on that owner.
`test/test_skills_composition_contract.py`
pins the surface, the seams and the `skill_runtime` placement rules, and
`test/test_skills_bindings.py` pins the bindings, the owner order and the mirror's reach.

**Source precedence** (project-level wins): `$KIROCREW_PROJECT_DIR/skills/` → `builtin_skills/` (bundled). Auto-copied to `~/.kiro/crew/skills/` on first run. Copies entire skill directories (scripts, assets, etc.).

**The Context-budget switch survives updates.** `inject_on_trigger: false` is the
one user-mutable setting on a built-in skill, written into the installed
`SKILL.md` by `set_inject_on_trigger`. A packaged `SKILL.md` never carries it, so
`_ensure_builtin_skills` reads the opt-out off the destination before it claims the
diverged tree for replacement, then applies it to the PACKAGED `SKILL.md` bytes
through the same frontmatter rewrite the toggle uses
(`skill_runtime.authoring.rewrite_inject_on_trigger`) and has `copytree` publish
those bytes as the installed `SKILL.md`, with the packaged file's mode and
timestamps. The installed file is written once and never read back and
rewritten, so a dashboard save cannot be lost between a read and a write, and
its mode matches the packaged file the fingerprint compares against. The provenance marker
still records the PACKAGED tree's fingerprint, never one taken of the live
destination, so a concurrent write cannot be blessed as sync-owned. The ownership
and currency checks (`_verified_unchanged_fingerprint`, `_skill_currency_state`)
tolerate exactly the carried line: when the straight comparison fails they
fingerprint the tree again with that top-level `SKILL.md` line stripped, so a
carried install is unchanged and in sync for `kirocrew doctor`, while any other
edit still diverges. Without this carry an update turns full-body injection back
on behind the user's back,
the same reversion the auto-skill refine (`skill_runtime.auto_skills`)
and update-approval (`skill_runtime.versions._rewrite_update_frontmatter`) paths
already guard against on their own rewrites. A staging, copy or publish failure that
leaves the name free puts the claimed tree back at its name, so the installed copy and
its opt-out stay and the update is retried on the next sync. A diverged tree is set
aside, and reported, once the packaged copy (or a concurrent sync's) holds the name,
or when putting it back fails. The report is a bell note in the dashboard's language
(`skill_set_aside`, `app-notifications.md` § Localized copy (client)).

**Retired generated skill cleanup.** `skills.remove_retired_conductor_skill()`
removes `skills/conductor/SKILL.md` only when a descriptor-pinned, capped read has
a CRLF-normalized SHA-256 matching one of the static generator outputs. Linked
conductor directories, linked final names, oversized files, and identity changes
return false. Read and unlink errors reach its best-effort callers to log or print;
empty-directory prune errors are ignored. Platforms without descriptor-relative
opens keep the final-name and size checks while the
ancestor and unlink identity checks degrade to by-name checks. Setup and gateway
startup both invoke it; startup runs it on every boot so a package upgrade needs
no separate setup command.

Agent skill-path discovery also scans nested AIM package snapshots under the
per-package snapshot tree. A valid object version manifest with `currentEventId`
selects that snapshot. Malformed JSON or a non-object manifest has no selected
event and follows the existing fallback of scanning nested snapshots; it does not
abort agent configuration.

**Project skills (`<project>/.kiro/skills`) — a different source from the one above.**
`$KIROCREW_PROJECT_DIR/skills/` is a *sync* source: its contents are copied into
`~/.kiro/crew/skills/` and thereafter are ordinary local skills. `<project>/.kiro/skills`
is *discovered in place* for the session whose slot is bound to that project, and is
never copied. A skill found there is reported with source `kiro-workspace`.

The project reaches the loader through its public entry points (`_iter`,
`get_triggered_skills`, `get_context`, `load_skill`, `resolve_dollar_skills`,
`list_skills`), not through `SkillsLoader.__init__`. There are a dozen construction
sites, none of which knows a session's project; threading the constructor would have
required every one of them to learn about a concept only the chat paths have. A caller
that wants project skills passes `project_dir`; every other caller is unchanged and
sees exactly the previous behaviour. The `_iter` cache is keyed per project, so two
chats on different projects cannot serve each other's skills from a shared entry.

**Consent (`skill_trust.py`).** A SKILL.md is prose, but it enters the agent's context
and can instruct the agent to run anything, so loading one out of whatever repository
happens to be open is an execution-adjacent decision. Project skills are therefore
gated on an explicit per-directory grant, recorded at
`<data home>/trust/project-skills.json` (mode `0o600`). That directory is a
whole-directory entry on the keystone deny list, so the agent's own file tools can
neither read the store nor forge a grant; like every other keystone reader, the module
opens the path directly rather than through the agent file gate. Creating the trust
directory is followed by a fail-loud owner-only lockdown; a platform ACL or permission
failure refuses store access rather than leaving a permissive directory usable.

Grants are keyed on the **canonical** directory (`os.path.realpath`), because the
directory *is* the resource. Keying on a softer identity would leave the unkeyed
component forgeable: a second name aliasing one directory would carry its own trust,
and a rename would orphan the record. A symlink therefore resolves to the same grant as
its target, and cannot manufacture a new one.

The grant store is bounded. An idempotent grant for an existing directory still
succeeds at the bound, but a new directory is refused rather than evicting an older
consent silently; the operator must revoke a stored grant first. The API reports this
as HTTP 409 with `code: "skill_trust_store_full"`.

Every unknown resolves toward untrusted: an unreadable store, a malformed store, a
schema version newer than this build, a relative path, a path that does not exist, and a
path naming a file all yield no grant. Refusing to load a skill costs a click; loading
one the operator never consented to cannot be undone. The enforcement memo keys on
content time, metadata-change time, size, inode, and mode, so a permission or ACL change
invalidates cached grants and exercises the unreadable-store path again.

Grant and revoke writes normalize filesystem, atomic-replace, and owner-lockdown failures
to the same unreadable-store error as lock and read failures. The dashboard therefore
returns HTTP 409 with `code: "skill_trust_store_unreadable"` instead of an unstructured
500 when the trust volume is full, read-only, or cannot enforce its owner-only ACL.

`skills.project_skills_enabled` (`SkillsConfig`, default true) is the operator's hard off
switch — independent of any grant, so a directory carrying one still loads nothing when
it is false. Only a missing value or the boolean `true` enables the feature; malformed
truthy values such as the string `"false"`, and a malformed `skills` section itself,
fail closed to disabled. A present `config.json` or `config.local.json` that cannot be
read, parsed, or interpreted as an object also disables project skills: an unreadable
source may contain the operator's hard-off switch and cannot be treated as absent.
Every catalog read asks the switch (through `_catalog_scope_key` → `is_key_trusted`),
several times per turn, so `skill_trust._project_skills_enabled` reads it through
`config.load_memo` (see config.md, "Derived-value memo"): the last answer is reused
while the config files are unchanged rather than rebuilding the whole config each
time. A failed read is never remembered, so it fails closed again on the next ask. In the same spirit `catalog._iter_visible` keeps its app filtering
against the catalog list `_iter` served (the same object until a rebuild) and the
disabled and released sets (`_hidden_by_app`: a disabled app's skills, and a flat
packaged copy whose `app:` line names a former built-in released onto its own
repository, app-kit-platform.md § Former built-in adoption; the copy is recognised by
its key, claimed by `builtin_skills/` while it ships there and by the recorded
`data/packaged_skill_apps.json` after it is deleted, so an installed copy stays
hidden): `_owning_app` resolves real paths per skill, and the memo is dropped by
`_invalidate_iter_cache` with the rest of the catalog state. It keeps only lists `_iter`
still serves (a superseded generation is dropped on the next store), at most 16 of
them and `_VISIBLE_MEMO_MAX_ROWS` (32,768) catalog rows in total; a larger catalog is
filtered per read, uncached and never truncated. An out-of-band edit of a
flat skill's `app:` frontmatter line is therefore seen at the next catalog
revalidation (a new list object), not on the very next read. The owner roots are
resolved once per catalog TTL (`_owner_roots`), and until a walk vets the stored rows a
flat row's saved metadata answers its `app:` line while its stat fingerprint matches,
as `list_skills` already caches it (`_prime_gate_frontmatter`): a restarted process
reads and vets only the files the index holds no current row for.

**Trust verbs.** `GET/POST/DELETE /api/skills/-/trust`, registered before the
`/api/skills/{name}` catch-all. All three require the configured dashboard owner: the
read reveals consented filesystem paths, while grant and revoke are human security
decisions that authenticated non-owners and app tokens cannot make. A successful owner
authorization emits an allowed dashboard API-access event to the SEL. A refusal is HTTP
403 with `code: "dashboard_owner_required"` and emits the corresponding denied event.
The grant derives its directory from the
requesting chat slot, never from a client-supplied path, so no caller can consent on
behalf of a directory the operator never opened. `DELETE` accepts an explicit `path` so
a grant whose directory has since disappeared stays revocable —
`list_trusted_projects` reports stored rows rather than the enforced set for the same
reason, since an invisible grant could not be withdrawn. The consent snapshot returns
both the readable project path and its canonical `project_key`. The dialog displays the
former and must echo the latter as `expected_key`; grant canonicalizes the current slot
project once inside the grant primitive, requires an exact match, and persists that same
resolution without resolving even the canonical name again. Missing keys fail closed.
Client-supplied text is never resolved, so a UNC/device key cannot trigger a Windows
network probe, while a project symlink retargeted between GET and POST — or a canonical
directory name replaced after comparison — cannot redirect consent to an unreviewed
directory. Revoke first matches
the supplied text against stored keys, so a vanished network grant remains removable;
an unmatched UNC/device path is rejected before any filesystem resolution.

**One project-resolution rule, and it is the strict one.** The catalog
(`GET /api/skills`), the trust read and the grant all resolve their directory with
`requesting_slot_project()` — the project bound to *that* chat slot, with no
cross-slot fallback — because that is what `SkillsLoader` resolves from
(`slot.project` verbatim). The neighbouring `active_project_dir()` additionally falls
back to "the single project some open slot has", which is right for a global settings
page and wrong here in two ways: a grant issued from a chat with no project would
record consent against *another* chat's project, and the catalog would advertise a
skill whose `$token` expands to nothing because the loader sees no project. Revoke
keeps the permissive helper, since revoking only ever narrows what loads. The loader
is deliberately the strict side: teaching it the fallback would inject one project's
skills into a chat not bound to it.

**Consent is confined to the consented directory.** A grant names one directory, and
the project walk never resolves a descendant by path. On platforms with POSIX
directory-descriptor support, the canonical project root and every component down
through `.kiro/skills` are opened one at a time with `O_DIRECTORY | O_NOFOLLOW`, each
relative to the prior handle. Descendants are scanned by directory descriptor and
opened relative to that same pinned handle, so a directory swapped for a link between
enumeration and descent fails the open without resolving its target. Linked directories
and linked `SKILL.md` files are excluded even when their targets remain inside the
project — a link target can leave the project or, on Windows, be a UNC path whose
descent would leak credentials, and following a symlinked skills directory is a
maintainer decision this exclusion does not make. The exclusion is not silent: a
linked top-level entry under a real `.kiro/skills` is named in a WARNING (the third
observable case described under *Neither refusal is silent* below). A link deeper
inside a real, loaded skill is that skill's own internal structure, not a lost
top-level skill, so it is not named and the skill still loads.
Traversal stops after 64 directories below `.kiro/skills`; files at that depth
remain eligible, while deeper paths are ignored so hostile nesting cannot exhaust the
Python call stack for a chat turn. Global provider trees retain link traversal for app
registration.

Python does not expose an equivalent handle-relative no-reparse traversal on Windows.
Project skills therefore fail closed as unsupported there: canonicalization returns no
project key before touching the supplied path, so catalog, consent, and loading cannot
initiate SMB authentication through a raced UNC junction. This is intentionally a
capability check, not a best-effort `lstat` sequence; a pre-check followed by a path-based
scan leaves the same swap window. Project skills remain available on macOS and Linux,
where every traversed component stays pinned to a no-follow directory descriptor.

Neither refusal is silent. On an unsupported platform the loader logs one WARNING per
process (unless `skills.project_skills_enabled` is off) naming the platform limit, and
the enforcement audit's reason says the platform lacks the traversal rather than "no
grant"; the warning names no project, because checking whether `.kiro/skills` exists
would be the path lookup the gate refuses to make. The Skills page says the same in one
muted line: `GET /api/skills/-/trust` returns `platform_unsupported: true` when any chat
slot has a project, `skills.project_skills_enabled` is on, and the platform lacks the
traversal. It reads the slots, the config and the platform only, so it looks up no
project path either; grant and revoke snapshots always carry `false`. On POSIX, a component the no-follow
chain refuses is logged as a WARNING naming that component (a symlinked directory and a
file both read as "a symlink or not a directory", since Linux reports both with
the same errno), once per (base, component, errno) per process, saying the component
must be a real, readable directory. A missing component, the
ordinary no-`.kiro/skills` case, stays at DEBUG. A linked entry directly under a real
`.kiro/skills` is the third case: it is skipped by the same no-follow rule but produces
no chain refusal, so the walk names it in a WARNING once per project root. That one line
names EVERY skipped non-dot top-level link (not just the first), so an operator who
replaces one link is not left with the others skipped silently. It fires for any non-dot
TOP-level symlink child from that child's own `lstat`, resolving no link, so a link to
an automount or network path is not reached; the message states the rule (a project
skill loads only from a real directory holding `SKILL.md`) rather than guessing the
entry's type, so a linked plain file is covered without a directory claim, and a
dot-link, never a skill, stays quiet. A symlink deeper inside a loaded skill is that
skill's own structure and is not named, and a nested skill directory whose own
`SKILL.md` is a symlink is skipped silently — only a top-level linked child is named.

**One enforcement point for every enumerated read.** Enumeration is cached and
PERSISTED across processes (see *The catalog snapshot*), so a path vetted while
genuine can be replaced by a link out of the granted directory before anything reads
it — over a longer window than an in-memory TTL alone implied — and the root that made
it acceptable is only known at enumeration
time. So `_iter_uncached` records, per path, the root it was vetted against, and
`SkillsLoader._read_enumerated_skill_bytes` is the only place an enumerated skill file is
read: it re-checks that root on the *descriptor it opened* (`O_NOFOLLOW` + `fstat`), not
on the path string. Both the body read and the frontmatter/metadata read go through it,
and a guard test fails if either stops doing so.

That guard keeps the two together: a hardened body read beside an unchecked metadata
read of the same cached paths is not a cosmetic gap
— frontmatter `description` is rendered verbatim into the injected skills index, and
`triggers` / `always` / `inject_on_trigger` decide what loads on every turn. A path with
no recorded root (the global skills dir, `extra_paths`, edition roots) is read
unconfined, which is what keeps an app's registered symlink into its own tree working;
confinement applies to project paths only. An oversized file is skipped with a warning
rather than raised, because the global path applies no cap at all and a chat turn must
not die on a checked-out file. A confined refusal is never reopened: replacement or
removal after enumeration also degrades to no metadata/body rather than propagating an
open error into a chat turn. Confined read-only metadata uses replacement decoding for
malformed UTF-8 so one project skill cannot abort context assembly. Unconfined metadata
reads remain strict because they also serve writers that must never overwrite metadata
they could not decode. That strictness is the reader's to absorb, not to propagate:
`_cached_frontmatter` raises, and a READER takes its metadata through one helper,
`_readable_frontmatter` (owned by `listing`, reached through the loader so a class-level
patch reaches every caller), which answers a `UnicodeDecodeError` or an `OSError` from
one unconfined SKILL.md by dropping THAT row with one warning naming the file and the
problem, while every other row goes on. Four readers sit on the per-turn path and all
four take it: `list_skills` in `read_entry` — the one function both of its `rows()`
branches run, on the calling thread and on the worker pool, where an uncaught failure
would otherwise surface at `future.result()` — and, once `skills.max_triggered` is above
its shipped 0, the trigger matcher `get_triggered_skills` and the two renderers of its
matches, `split_triggered` and `trigger_hint`, each of which skips the match instead.
Two more readers take it too: the always-on lister `get_always_skills` and the
auto-skill dedupe `find_similar`, each leaving that one skill out.
In the listing a row whose file cannot even be stat'ed (removed after the cached walk)
gets the same answer rather than a phantom row named after its path. A SKILL.md whose
body (after front matter) opens with `<!doctype` or `<html` is a saved web page, not a
skill, and is refused the same way, since its markup would otherwise land in the
prompt; that warning is bounded by an `lru_cache` on the path (`_warn_html_skill`, 256
entries) rather than by a stat fingerprint. Left to propagate,
one UTF-16
file (PowerShell's default `Out-File` encoding, which opens with `0xFF`) would take the whole
index with it: `GET /api/skills` would answer 500 and every chat turn's context build
would fail. The warning is bounded once per (file, stat fingerprint, problem) — because the listing runs on every turn and a failed read
is never cached, so an unchanged bad file does not repeat while a re-saved one earns a
fresh line. The fingerprint is a stat taken when the read fails, in every reader, not
the one the catalog walk cached: between walks that one is stale, and keyed on it the
fresh line would wait for the next re-walk. The dropped skill is not silently degraded
to a mojibake row: its body read
stays strict, and the dashboard budget reader (`skill_budget.py`) already catches the
same failure at its own call site. Every SKILL.md byte read decodes as `utf-8-sig`: a
UTF-8 file saved with a byte-order mark is valid UTF-8 whose leading U+FEFF is not
content, and left in it sits before the `---` fence so the column-0 grammar finds no
block and the mark lands in the injected body; the codec strips one leading mark and
is otherwise plain UTF-8, so a file without one decodes as plain UTF-8 and a file
that is not UTF-8 still raises under the strict read. Stored metadata rows are derived
from that decode, and the index reuses a row while the file's stat fingerprint is
unchanged, so the decoder is part of the index schema version: an index written under
another decoder is dropped and rebuilt once, instead of serving a byte-order-marked
file's frontmatter-less row across restarts.

Confined metadata is byte-limited by `PROJECT_SKILL_BODY_CAP` before decoding or
frontmatter caching. An oversized trusted row stays in `list_skills` under its
path-derived key with empty metadata and `size_bytes` set to one byte above the cap;
that sentinel keeps search and context body paths from calling `load_skill`. The
trust-preview catalog omits the row, and direct project `load_skill` applies the same
cap. Oversize and outside-root refusals have distinct log messages. No confined path
stat is added.

No confined project path is rendered into agent-facing context. Startup lists
project skills with a scoped exact-read pointer, and only required project bodies
are read at startup. Explicit reads and trigger delivery retain the descriptor-pinned
reader and project byte cap. This prevents a checkout from replacing an enumerated
file with an escaping link and persuading the agent to reopen that path directly.

The mutable trust-store reader likewise refuses a non-object grant row instead of
filtering it: grant and revoke must never rewrite a partially unknown store and silently
destroy rows a future or hand-edited schema may understand. Read-only enforcement may
still ignore malformed rows because it never writes them back and fails toward no trust.

The dashboard's skill *browse* endpoints are deliberately **not** trust-gated: reading a
`SKILL.md` is how the operator decides whether to grant trust, so requiring the grant to
view the file would make that decision blind. The boundary that matters — an unconsented
project skill never reaching the agent's context — is enforced in `SkillsLoader`.
This does not widen App Kit visibility: an app caller that asks the catalog (including
`skill_search`) or browses a `kiro-workspace` skill must positively own the slot named by
`X-Session-Key`. Foreign, unscoped, missing, and absent slot identities all return the same
404 and emit a denied `app_isolation` API-access record. An owned slot with no project is
refused the same way on the `kiro-workspace` browse routes (tree, file, detail), because
they resolve through the shared-project fallback used by owner dashboard browsing, which
would lend that slot another slot's project. The catalog admits it: the catalog resolves
the project strictly per slot, so the slot reads the global rows that an owned slot with a
project also reads, and no project skills. `skill_search` narrows that to the agent's own
`skill://` scope as usual. App chat slots are created without a project, so this is how an
app's own chat reaches its skills. A successful ownership decision emits an allowed `app_isolation`
record naming the selected slot. `skill_search` reports the uniform 404 as a refusal of
this chat (`slot_not_found`), not as a missing skill.

**Enforcement is audited, on first use rather than per message.** Granting and revoking
consent are audited `critical=True` where the operator acts. The decision that *uses* that
authority — admitting a project's skills into a session — is audited too, or the log would
show who consented but never that it took effect. It is recorded once per (canonical
directory, outcome) per process, because `_trusted_project_key` runs on every message: one
governance event per message would bury the events that matter and put an SEL write on the
per-message path. A new directory, or the same directory after `project_skills_enabled` is
flipped, is recorded again. Refusals are recorded on the same basis, because "this project's
skills were not loaded" is what an operator debugging a dead `$token` needs. `critical=False`
deliberately: this is a record of an outcome, not an audit-or-deny gate, so an unwritable SEL
must not fail a chat turn — the authority it refers to was already written synchronously when
consent was given. A failed SEL write is not entered into the per-process de-duplication set;
the next enforcement retries it, and only a successful write suppresses later duplicates.

**Untrusted skills are listed, not hidden.** Catalog rows for `kiro-workspace` carry
`trusted: bool`. A silently absent skill is indistinguishable from one that does not
exist, so the picker shows an untrusted project skill with a "needs trust" marker and
choosing it opens the consent dialog instead of inserting a `$token` the loader would
refuse to resolve. The pre-consent catalog asks the loader for a containment-only set
of project-origin names: it does not exercise or audit trust, but it does retain the
normal path validation and first-wins precedence. It also builds the rows and reads
their metadata through the loader's descriptor-pinned confined reader; the legacy
workspace scanner is used only for global Kiro skills, so a linked project target is
never touched merely to construct a row. Genuine untrusted rows therefore remain
visible while escaped paths and project rows shadowed by global skills stay hidden.
Because the description and repository scope are checked-out, untrusted text rendered by
the dashboard, both are passed through the exfiltration-URL and credential redactors before
leaving the backend.
Audit records may retain the canonical path, but a failed audit write never
copies that path into the ordinary application log.
The dialog snapshots the requesting chat slot, current project, and a monotonic request
identity with the selected skill. If the operator switches chats or projects, closes the
dialog, or starts another consent request while a grant is pending, the grant may finish
for its original slot but its stale completion cannot close the newer prompt or insert a
token into the current draft.
The picker and its focus prefetch cache by both slot key and current project, because a
slot may change projects without changing identity; a project switch therefore cannot
serve the prior project's fresh catalog for the cache TTL. Both production composers
provide that project identity. A caller that cannot provide it gets a zero-staleness
fallback, so closing and reopening the picker revalidates the ambiguous cache key.

**Search is session-scoped.** Signed sessions resolve their project and active
agent mapping at the gateway; unsigned MCP fallback remains global-only.

The bundled `session-summaries` skill is on-demand, guidance-only: it explains the
chat session summary panel (see [session-summary](session-summary.md)) — what it
shows, its token cost, and how to make a session summarize well — so the agent can
help a user enable and interpret it. It does not enable the feature or trigger
generation, and holds no runtime-written frontmatter, since a builtin skill is
re-synced by `rmtree` + `copytree` on upgrade.

The bundled `feature-request` skill is the in-session answer when a user asks to
report a problem or send feedback; both phrases are among its triggers, and its
description names them for the skill index. Before it gathers anything it routes
the report, first match wins: a security vulnerability goes to `SECURITY.md`'s
private email and is never drafted or filed in public; something broken on this
install goes to the Report a Problem dialog, or `kirocrew doctor --bundle` without
the dashboard, both of which build the redacted diagnostics bundle and link to
the tracker the edition's `FeedbackTrackerProvider` names; a question or early
idea goes to Discussions; anything else continues to the skill's GitHub filing
workflow. The "Request a Feature" button does not load the skill but seeds
`FEATURE_REQUEST_PROMPT_FALLBACK`, which carries the same three routes ahead of
its own filing workflow. `website/src/test/featureRequestRouting.test.ts` holds
both copies to these checks: each `issues/new?template=` form they name exists
in `.github/ISSUE_TEMPLATE/`; the security and Discussions links are the ones
its `config.yml` lists, cited whole rather than inside a longer link, and
`SECURITY.md` says not to open a public issue and gives a `mailto:` address; the
security route equals the text the test pins for that copy, ignoring only paired
`**` bold outside code and the amount of whitespace; the security route comes
first, which in the skill means that "Route it first", parsed as CommonMark up
to the next heading of the same or a higher level, is the intro paragraph and
then one list whose first item cites the security policy, so nothing but the
intro comes before that item, and in the fallback means that the security route
is the first line after the greeting and the greeting the first after the
opening line; the other routes follow it in the order above; the
Report a Problem labels and the Settings › About › Support › Report a Problem
path are the strings in `en.manual.json`; and the fallback cites the same
`kirocrew` commands as the skill. `test/test_feature_request_skill_routing.py`
checks the description length and the triggers, and parses each `kirocrew`
command the skill cites with the `doctor` registrar in `cli_parser_gateway.py`,
abbreviations off. Wording outside the security route, the other routes' prose,
the repository link and the plain and prefilled new-issue links are not checked.

For a feature request, both copies dig to the real need before drafting: they
tell the agent to reason from first principles and ask "why?" one question at a
time, each question built from the user's last answer, stopping once an answer
names who hits it, what they are trying to get done and what it costs them
(five at most), and finishing the chain before the duplicate search and the
draft. The drafted "Why does this matter? (5 Whys)" section carries that
question-and-answer chain.
`.github/ISSUE_TEMPLATE/feature_request.yml` asks for the same chain in a
required "Why does this matter? (5 Whys)" field, whose description names first
principles so an agent filing through the form questions the request rather than
restating it. Bug reports skip the chain.

Both copies draft the issue body in the shape GitHub gives a form issue: one
`###` heading per field of `feature_request.yml` or `bug_report.yml`, spelt as
the field's label and in the form's order, because `gh issue create --body-file`
skips the form and triage reads the answers by those headings. The same test
file holds the skill's two draft blocks to the forms' field labels, and the
fallback's two field lists to the same labels in order. `kirocrew-prepare-pr`
sends its issue-first step through this skill's draft step.

The skill's commands run in either shell an agent may have, a POSIX shell on
macOS and Linux or PowerShell on Windows: each `gh` command is one line in an
unmarked block, which both shells run as written, and each step they spell
differently (the repository variable, the two temp files, loading the title) is
a `bash` block followed by its `powershell` block. Untrusted text still reaches
`gh` only through those files and variables. `test/test_feature_request_skill_routing.py`
holds the skill to the shape: no line of a command block ends in a backslash
continuation, and every `bash` block is followed by a `powershell` one.

**`GET /api/skills` coalesces concurrent readers onto one scan, and stores nothing.**
The catalog assembly is filesystem-heavy (`os.walk` plus per-file frontmatter reads, package
path globs, per-skill resolve/read, agent annotation), so N simultaneous skill-menu opens
must not each pay for their own scan. `_assemble_skills_catalog` in
`dashboard/handlers/prompts_skill_catalog.py` applies single-flight coalescing: the first reader
assembles, readers queued alongside it take those rows instead of scanning again. Measured
against a counting assembler, eight concurrent opens cost one scan (87.5% of the
scans are eliminated).

**There is no stored result and no TTL, and that is what makes the invariant cheap.** The
leader's rows are offered only while another reader for the same key is still inside
`_assemble_skills_catalog`; when the last one leaves, they are dropped. So a read that is not
part of a concurrent burst always scans current on-disk state, the base's recorded default
("No result cache: the endpoint always reflects current on-disk state, so freshly
created/installed skills appear immediately") is preserved, and **no mutation path anywhere
owes the catalog an invalidation**.

**The mechanism is one assembly lock per key** (`LoopBoundLock` values in a registry) — fast path, lock, re-check under it, where the re-check is the join. Per key
rather than global, so readers of different projects still scan in parallel as the base did; the
registry entry is dropped with the waiter count, and a test pins the parallelism.
`_assemble_skills_catalog`'s docstring is authoritative for the contract — which readers can be
served older rows, and the bound — so it stays next to the code it constrains and is spelled once.

**The `?agent=` filter is deliberately NOT part of the key.** It is applied downstream as a
comprehension over the assembled rows, and an end-to-end test drives two agents through the
real endpoint in both orders to keep that true rather than merely currently-true — a join that
ever shared the FILTERED result would fail whichever agent asked second.

The `kirocrew-dev` family is repository-maintainer guidance, not user-project
advice: isolated implementation, test authoring, PR delivery and monitoring belong
to `kirocrew-worktree-dev`, `writing-tests`, `kirocrew-prepare-pr` and `babysit`
respectively, so each contract stays single-owned. None of them carries
`repo_scope`: they load in every session like any other skill, and each one that
is specific to this repository says so in its description ("Kiro Crew repo
only"), so the model decides from the description whether the task is about this
repository. The dev-fleet app's `pod-e2e` skill follows the same rule.

A builtin skill that moves (`_RELOCATED_SKILLS`) has its old copy quarantined by
the sync, and `agent.migrate_relocated_skill_uris` points every agent spec that
mapped the old path at the new one, so the move needs no manual re-map
([agent-spec-fields](../../../src/kiro_crew/docs/agent-spec-fields.md#resources)). A `$<old-name>` reference (a saved hook's, an AGENTS.md line's) keeps resolving to the new skill through `_RELOCATED_SKILLS`, but only when no installed skill holds that name, so an ambiguous leaf stays unresolved. An old directory reached through a link or junction is never quarantined; the linked copy is left untouched with a warning.
A builtin dropped from the package (`kirocrew-dev/kirocrew-codebase-refactor`) is listed with
the sync's stale builtins, so an unchanged installed copy is parked beside itself
in its family directory; a link anywhere on a nested name's path is left alone.

The bundled `kirocrew-dev/babysit` skill is an on-demand, pointer-on-trigger recipe.
Its explicit trigger vocabulary covers babysit/watch/monitor phrasing for pull
requests, so ordinary requests reach the recipe without placing the whole body in
every prompt. The base prompt points long-lived pull-request readiness requests to
this skill and prefers the structured path whenever typed provider facts fully
determine the objective; `monitoring.prefer_structured_arming` decides whether the
tool descriptions state that as a condition to satisfy or as the default for a
supported pull request.
For a supported GitHub, GitLab, Azure DevOps, or Bitbucket Cloud pull request
with the `review_ready` objective it maps the canonical URL to one exact bounded
`monitor_watch` call and makes retained inspection state authoritative; its
acknowledgement remains pending until the current turn ends, so agent inspection
happens only at the start of a later user/wake turn. It also explains that
reported-token enforcement may be incomplete while the runtime limit remains
the always-applying hard fallback, with the completed-turn limit a fallback only
when a positive value is named for it. It does not reproduce provider polling policy in
the prompt. Its legacy `monitor_start` recipe is limited to unsupported targets
and requires a positive cadence, cycle cap, and runtime bound while naming the
full-turn/token cost and ordinary approval policy. A supported provider's setup
or authentication refusal never falls back to the costly legacy loop.

**Loading:**
1. **Always-on**: skills with `always: true` have full content injected every new session. The steering key `inclusion: always` does not pin a skill: the listing logs one warning per saved file for a row that sets it without `always: true` (`listing._warn_inclusion_ignored`), and the row stays on demand
2. **On-demand**: skill summaries (name + description + dir path) in session context; LLM can `cat` the file when relevant

Skills with auxiliary files (scripts, assets) include `dir` path so the LLM can `cd` and run them.

**Discovery (`skills.lazy_load`, default true):** startup and post-compaction use
one bounded directory. The default is the usage-ranked index with a family hint
for omitted rows; false selects a shorter search pointer. A `false` that 0.6.x
materialized (when it meant the full listing) is removed once on upgrade; see the
legacy `skills.lazy_load` rewrite in [config](config.md). Both variants order
rows through one function, `_user_first`: the user's own skills take up to
`_INDEX_USER_SLOTS` (6) of the first `_INDEX_HEAD_SLOTS` (8) positions, highest
rank first; the rest of those eight go to the highest-ranked remaining rows of
either kind; after the eighth position the remaining user rows precede the
shipped ones, each group in rank order. Reserving most of the head, not all of
it, is deliberate: a new install's empty usage ledger cannot hand every slot to
the ~60 shipped skills, and a large user tree cannot evict a shipped skill the
user actually uses. `_is_user_authored` counts a packaged key, a copy carrying
the builtin sync's provenance marker, an app skill resolving into a provider
root, and an edition root as shipped; everything else — user-created,
`skills.extra_paths`, trusted project, mapped — is the user's. Every build asks
this for every row, so the loader keeps the two path tests (edition root, a
`realpath` into a provider root) per `(path, fingerprint)` in
`_shipped_root_memo`, bounded by `_SHIPPED_ROOT_MEMO_MAX` and emptied by every
catalog invalidation: the fingerprint is a stat of the resolved file, so a
replaced file or a link pointed at another file resolves again, while the
provenance-marker check runs on every call. A directory moved across a link with
its files untouched keeps its fingerprint and so its old index position until
the file changes or the catalog is invalidated. A `skill://` mapping
restricts availability, not eager body delivery. Directory, search, paginated
list, exact reads and `$full/key` expansion resolve the same project-aware mapping.
Unqualified `$leaf` fallback is permitted only when unique. External mapped files
use stable `mapped/<path digest>/<leaf>` keys; a mapping cannot re-admit disabled
apps or bypass the existing project consent boundary.

Ordinary mapped and project skills are activated on demand. `skill_search` always
provides `action="list"` plus `offset` for complete discovery and `action="read"`
plus the exact `key` for activation, even while the body index is incomplete.
The operator's required `always:true` bodies share `PINNED_SKILL_BODIES_CAP`
(99,000 UTF-8 bytes), including rendered framing. Exceeding the capacity or refusing
a required read raises `SkillContextCapacityError`; no final slice may silently
discard required instructions. A trusted project's `always:true` bodies are not
charged there: a checked-out repository must not be able to fail every session in
that project. They ride their own `project_body_budget` (`PROJECT_SKILL_BODY_CAP`
from both `context.py` callers) through `_append_project_skill_bodies`, and one that
does not fit or cannot be read is skipped. The budget bounds the project bodies as a
whole, not each skill, so several large project skills cannot all inject; the
skipped-skills notice below is separate and bounded on its own.
One warning per context build (session start and post-compaction) names the
skipped keys with their reasons, the trusted project, and that project's revocable
project-skill trust grant. The required block carries a notice naming the same keys
with their `skill_search(action='read', ...)` pointers, to be read when their topic
applies (not all at once), so the omission is visible in the prompt; the rows join
the on-demand directory. A repository chooses how many
rows it ships, so the bound applies where a skipped row is retained, not where it is
rendered: `SkippedProjectSkills` counts every skipped row and keeps, for the warning
and for the notice separately, only the leading items that fit
`_SKIPPED_PROJECT_KEYS_MAX_CHARS` (2,000) together. A warning item is the key's `repr` of its first
`_SKIPPED_PROJECT_KEY_LOG_CHARS` (200) characters, capped again after rendering at
that length plus the two quotes (a non-printable code point renders as up to ten
characters), and the first row is always named; a notice
pointer keeps the whole key, since a cut key cannot be read back. Both count the rest,
and a skipped key is discarded from the pinned set as it is skipped. Each read stays
bounded by the room left in that budget, and the delivered bytes are re-checked
against `repo_scope`. Bounded global reads use
`safe_read_file_bytes_nolink`, retaining
sensitive-path, descriptor identity and hardlink checks while allowing validated
provider links. One hardlink is admitted, on content: a hardlinking installer (uv's
default on Linux and Windows) gives every installed package file `st_nlink > 1`, so
without this a built-in app skill symlinked into the tree by `apps.bridges._register_skills`
would list but never load, and an `always: true` one would raise
`SkillContextCapacityError` on every session start. `_read_global_skill_text`
therefore passes `admit_hardlinked=_installed_package_bytes_match`: a hardlinked
file loads only when it is a `SKILL.md` the owning distribution's `RECORD` lists
inside the installed `kiro_crew` tree AND the bytes read from the descriptor hash
to the recorded digest (sha256 or stronger). Any other hardlink — the skills dir,
apps under the data home, `extra_paths`, a project — has no `RECORD` entry and stays
refused. The `RECORD` is found by name (`release_channel._DISTRIBUTION_NAME`) in one
listing of the site dir, so no other distribution's metadata is read; an upgrade
that left the previous `dist-info` behind contributes a second candidate, which can
only vouch for the previous release's bytes. A `RECORD` that does not list the
package's own `__init__.py` vouches for nothing, and an editable install keeps its
`dist-info` in site-packages rather than beside the source tree, so it admits
nothing. Rows are prefiltered by substring before CSV parsing, keeping the one read
per install at a few milliseconds on the synchronous body read that asks for it.
The digests are cached per process under the site dir's stamp and each candidate
`RECORD`'s (inode, mtime, size), taken before and after its parse, so the steady
state costs a few `stat` calls; a `dist-info` added or removed, a `RECORD`
rewritten, or one replaced mid-read is read again on the next call. The same lookup
also keeps the `RECORD` rows for `.json` files under `kiro_crew/apps/builtins/<app>/`,
which `_installed_builtin_app_file_match` checks for a shipped built-in app's
`app.json` and the agent specs its manifest declares, never another `.json` the
`RECORD` lists ([security](security.md)); `_installed_package_bytes_match` admits only
a path named `SKILL.md`. It also keeps the `RECORD` rows for every file under
`kiro_crew/builtin_skills/`. The built-in skill sync reads the packaged tree through
them: `skills_builtin_provenance._skill_tree_fingerprint`, when it hashes the
packaged source (`assume_owner_rwx_dirs`), passes
`admit_hardlinked=_recorded_bytes_match`, so a hardlinked packaged file counts only
when its bytes match the digest `RECORD` lists for that exact path. The update
fingerprint, the provenance marker and the doctor's currency check therefore hold on
a hardlinked install. The installed copy in the skills dir is always hashed with the
plain refusal. `skills_builtin_sync._carried_skill_md` reads the packaged `SKILL.md`
with `admit_hardlinked=_installed_package_bytes_match`, so a carried
`inject_on_trigger: false` survives an update on such an install.
Rewriting `RECORD` takes write access to the tree holding the package code, which
already decides what the gateway runs. Project reads retain descriptor confinement
and their byte cap.
The explicit unbudgeted catalog renderer remains available to non-startup callers.

Native Kiro 2.21.2 progressively loads bodies but places every mapped skill's
metadata into startup context. Native CLI launch views omit those skill resources
and suppress implicit native skill inheritance; Crew supplies the bounded directory.
The authored agent spec remains the mapping authority. On a shared runtime a view
stands on the `kirocrew-core` per-session element that gives `skill_search` this
session's identity, so the projection asks the same predicate the mount asks over
the spec entry as authored at preparation, refusing a view whose spec withholds
the element; the global and project MCP settings are read once per session start
by the mount alone, which hands its verdict on with the array, and the runtime
refuses that one session on it -- stub or no stub in its array -- naming the file
and the restriction while the spawn and the other agents' sessions stand. The
direct client mounts the declaration natively with the identity on its process
environment, so its view keeps a spec restriction on other tools
([native skill startup views](acp-client.md#native-skill-startup-views)).
See
[context management](../../architecture/context-management.md#4-default-agent-vs-other-agents)
for native view and inherited steering behavior.

**KAS skill scope (`acp/kas_skill_scope.py`).** KAS reads no `cli.json`, so the
inheritance switch above does nothing there: KAS offers every skill under
`~/.kiro/skills` and the workspace's `.kiro/skills` on top of the injected
agent's `resources`. Measured on kiro-cli 2.35.1 with a spec that maps 3 skills,
42 of them global: 45 on KAS without this rule, 3 through Crew's kiro-cli path
(`chat.disableInheritingDefaultResources` on), 45 on a bare `kiro-cli acp --agent`
with inheritance left on. The `customAgents` wire has no inheritance field, but
KAS removes a skill its policy denies under the `skill` capability from what its
skill tool offers, and refuses to load it. So `KasHarness.session_extras` resolves
the scope a kiro-cli session of the same agent gets, from the spec this session
is projected with, under `agent_skill_globs`' rules (`skill://` entries, else the
inherited trees for a spec that may inherit them), plus every default-tree skill
the spec's own `permissions` allow by literal name in a plain
`{"capability": "skill", "effect": "allow", "match": [...]}` rule: KAS loads those
trees anyway, and a deny would override the author's allow (a managed agent whose
file lists absolute `skill://` paths and allows a `~/.kiro/skills` skill by name
keeps that skill). A pattern entry, or a rule with any other key, names no
particular skill and adds nothing. It never re-resolves the agent
by name (a checkout spec shadowing a user-level name would set the scope of the
user-level agent KAS runs) and never reads the session key's skill-scope pin
(`skill_scope_pin.py`), which the gateway sets per turn after the session is
built; an app-bound session's projected spec is already its registered file. It reads
each matched skill's name through `hooks.safe_read_prefix` (frontmatter `name`
as KAS reads it, else Crew's own reading of it, else its directory), and appends
one rule to
the agent's `permissions`: `{"capability": "skill", "exclude": [<names>],
"effect": "deny"}`. Measured with that rule: 3 for the 3-skill spec, 35 for a
35-skill spec, and an excluded skill still loads while a global one is refused.
No rule is added for an unmapped `kirocrew` / `kirocrew-worker` (whole catalog)
or for a scope that is exactly the default trees KAS already loads, unless the
session `cwd` holds a workspace tree project trust has not admitted
(`_unadmitted_workspace_skills`: the census below names a skill there, or cannot
tell): KAS loads that tree anyway, so the scope becomes the default trees as Crew
admits them (`~/.kiro/skills` and the replica), written as the rules below. The
check runs once per session start, and the `exclude` form keeps only the names
found then, so a skill added to either tree later is not offered in that session.
Past the exclude bound on a platform that cannot walk the tree (Windows) such a
scope keeps no rule, since only a deny of every skill could hold the tree back
there. Those roots are glob-escaped, so a home path holding `[` keeps its skills.
An empty scope (an agent that may not inherit, or a workspace that turned
inheritance off) denies every skill. KAS compiles `exclude` unsplit, and Crew
bounds every rule at `kas_permissions._MAX_PATTERNS_PER_RULE` (KAS's compiler
overflows near 114), so
past that many names the rule is written as split `match` denies of the
default-tree skills outside the scope. That form cannot see a skill added to
those trees after session start, and a name with glob characters is never
written as a `match` entry (it would deny in-scope skills too), so such a skill
stays offered. The workspace `.kiro/skills`, which KAS loads trusted or not, is
the one under the `cwd` the session is created with (`session_extras`'
`session_cwd`, which for a sub-agent on its parent's runtime is the sub-agent's
own checkout, and which every sub-agent target registered on that session shares),
while the scope itself is still resolved against the runtime's directory. It is
listed as KAS's `scanSkillsDirectory` lists it: `<entry>/SKILL.md` for every
top-level entry that is a directory or a link, whatever its name (dot folders and
`node_modules` included), and every front-matter `name` found is denied, since
denying a name KAS would not load costs nothing. For a deny list a skill the census
cannot name stays offered, so each case raises `WorkspaceSkillCensusIncomplete`
instead of writing a partial list, and takes the failed-scope rule below: a
platform where `skill_trust.project_skill_traversal_supported()` is false
(Windows), unless the session `cwd` lists no `.kiro` entry (matched case-blind),
the one absence it can prove there: a listing opens no child, while a probe under
a real `.kiro` would resolve it by path; a session `cwd` that is not verifiably an absolute directory, taken
exactly as ACP sends it (never through `skill_trust.canonical_key`, which trims and
expands and so can name another checkout); more than
`kas_skill_scope._MAX_SKILL_FILES` top-level folders (the listing keeps only
folders and links and stops at the first one past the bound); a link at `.kiro`,
`.kiro/skills`, a skill folder or its `SKILL.md` (KAS follows it, Crew does not); a
directory Crew cannot open or list; a `SKILL.md` that is not a regular file, or
that the no-link read refuses; front matter still open at the
`_FRONTMATTER_BYTES` read bound (KAS reads the whole file); and front matter Crew's
reader refuses where KAS's may not (a YAML or JSON error, including an alias, a
`name` of another type under YAML 1.1, or a language line KAS trims differently);
a `name` read as a string is denied even when another field fails the schema
(`description: yes`), since only the name is denied by. One KAS session start
takes the census once per session `cwd` for its own agent and every sub-agent
target (`build_reuse.one_build`), a failure included: every agent of that start
gets a `WorkspaceSkillCensusIncomplete` with the same message (only the message
is kept, so it carries no `__cause__`). The census is kept beside the block's
shared budget, not in it, so a start whose skill reads filled that budget still
walks the tree once; it holds only the literal names the deny list can use.
Every projection that adds the rules records one
`kas_skill_scope_denied` security event (source `kas_agent_projection`) naming
the agent and what the rules keep or deny, at most 40 names per line. When the
scope or its rules cannot be worked out, the session still starts, but with one
rule that denies every skill except the copies already made; the error is logged
and, for the session's own agent, the chat shows one notice (a sub-agent target
gets the same rule and the log line). A failure making the copies only drops the
copies.
Pinned by `test/test_kas_skill_scope.py`, which models
KAS's filter over the payload the harness builds and compares it to the kiro-cli
scope.

**Kiro cloud skills (`kiro_cloud_skills.py`).** KAS pulls a signed-in account's
CloudConfig into a replica at `<kiro home>/cloud-cache/resolved/config` and loads
`<layer>/skills/<name>/SKILL.md` from it into every session beside `~/.kiro/skills`.
Measured on KAS 3.3.0 with a hand-built replica: the `organization` layer is read
only while `state.json` lists it under `layers`, the `user` layer always. Crew
reads the same trees, and only `{organization,user}/skills/*/SKILL.md` in them, for
two things. The Skills page lists them read-only as sources `kiro-org` and
`kiro-cloud` (keys `kiro-org/<name>`, `kiro-cloud/<name>`, resolved by
`_resolve_skill_root` and refused by every write as `READONLY_SKILL_KEY_PREFIXES`).
The KAS skill scope counts them among the trees KAS loads by default: a session with
no skill rule (a whole-catalog agent, or one that inherits the default trees) is
offered them, and so is such a session held to the admitted trees (a replica KAS is
still syncing at session start gives none), a spec's own allow by literal name
keeps one in a narrowed scope (a deny would override the author), and the split
`match` form denies the ones outside a wide scope. A mapped scope does not take
them in, including one that adds
`~/.kiro/skills` (the crewmate conductor's temporary inheritance names only the
user and workspace trees). Measured on KAS before this: a mapped agent that allowed
an org skill by name still had it denied by Crew's `exclude`
(`_kiro/permissions/explain` named Crew's rule). A replica skill KAS refuses is
never copied, judged by where the file is. Crew never loads a replica skill's body
itself: `SkillsLoader`, `skill_search` and the kiro-cli inherited trees do not
include the replica, so an organization's `deny skill` rule stays KAS's to
enforce (RFC `rfc-crew-lts-edition` D8), and org skills do not reach kiro-cli
(v2) chats, whose engine has no reader for the replica. A replica whose
`state.json` is missing or unreadable, or whose sync lock KAS holds
(`.sync.lock.lock` younger than 10 s, proper-lockfile's stale bound), gives no
cloud skills and no error. The layout is KAS's undocumented on-disk format, marked
as a shortcut in the module. Org skills cannot be mapped in an agent's Abilities or
a hook yet, and Crew cannot expand their `$token`, so the Abilities editor, the hook
skill picker, the `$` picker and the command palette leave `kiro-org` and
`kiro-cloud` rows out (`isListOnlySkill` in `website/src/lib/skillsPayload.ts`). When a
`skills.extra_paths` entry names the replica, the usable Kiro Crew row for the same
file is the one kept (`_row_rank`), with the cloud key as an alias. Pinned by `test/test_kiro_cloud_skills.py` and `test/test_kas_skill_scope.py`.

**KAS-refused skills (`kas_skill_scope.refused_skill_copies`).** KAS drops, without a word, a SKILL.md that kiro-cli loads: no front matter, no `name` or `description`, front matter its YAML parser rejects (an unquoted `: ` in a value), and, in its default trees only, a name outside `[a-z0-9-]` (1-64, no edge or double hyphen) or a description over 1024 UTF-16 units (in kiro-agent: `validateSkillMd` and `readSkill`). kiro-cli falls back to the path and "No description available". For each in-scope skill (the scope above, or every default-tree skill when there is no rule) that no path KAS reads loads, Crew writes a copy to `<data home>/kas-skills/<sha256 of the path and the copy name, 16 hex>/SKILL.md` (0600 in a 0700 dir, rewritten at every session start) and appends it to the agent's `resources` as `skill://`. The copy's front matter carries a sanitized name not used by any skill KAS loads (`-2`, `-3` on a clash) and a description: the original's, else the body's first line, else "No description available", cut to 1024. The body is the original's after one line naming the original path, so relative paths still resolve. The name and description are written double-quoted, so a value like `1e3` stays a string. A skill whose own name, folder or path a `deny` or `ask` rule of the spec's `permissions` matches under `skill` gets no copy, since the copy's new name would slip that rule. The copy names join the rule's `exclude`. The original is read through `hooks.safe_read_prefix`, which asks `kas_prompt_paths.is_unsafe_prompt_path` about the descriptor's kernel path after the open, so a SKILL.md linked into `/proc` or `~/.config/gh` gets no copy even when the link is swapped mid-read; a file over 1 MiB, unreadable, or not writable gets no copy, and a failure here costs the copies, never the session. One KAS session start reads each skill file once for its own agent and every sub-agent target (`build_reuse.one_build`; `_kept_skill_read`, `_kept_files`), and writes a copy it needs twice under the same name and text once. What each read decided (`_skill_facts`: the size, whether KAS loads the skill, and its name when KAS accepts it, the only kind a copy's name can clash with) is kept across starts under the file's device, inode, size and modification and change times as they were just before that read, so a new chat over an unchanged tree reads only the skills it copies, each through the fence afresh; a refusal is not kept, nor is a file changed in the two seconds before that read.

**Usage ledger (`skill_usage.py`, `SkillUsageLedger`):** in-memory per-skill hit tally with debounced, atomic persistence to `skill-usage.json` (`SKILL_USAGE_FILENAME`, co-located with the Kiro Crew home). Entries older than a 30-day TTL (`_MAX_AGE_SECS`) are dropped on load/flush so a stale skill stops occupying a top-K slot. Hits are recorded wherever a body reaches the model: the **body-delivery loop** in `context_assembly/turn_message.py` (`ContextBuilder.build_message`; `_record_use`, called only after `load_skill` succeeds and the body is appended to the prompt), `resolve_dollar_skills`, an exact `skill_search` read (below), and direct reads of `SKILL.md` (see **Direct reads**). Since `max_triggered` defaults to 0 the body-delivery recorder is inactive in stock config, so the other three supply the hits unless the trigger matcher is re-enabled (`max_triggered > 0`). A trigger match alone does NOT earn a hit — only actual delivery does, so pointer-only skills and false-positive matches do not inflate the ranking. Best-effort: ledger init failure falls back to recency-only / unweighted ranking without breaking skill loading. The load never raises on file content: a row it cannot read (a non-numeric or infinite `hits`) is skipped, and a file that is not UTF-8 or nested past the recursion limit reads as a corrupt file (empty ledger, replaced by the next flush).

**Dollar-load transcript snapshot:** the dashboard chat runner records each
successful `$skillname` selection as one `system` row with
`meta.kind=skill_load`. `meta.skills` keeps the ordered `{name, body}` list that
entered that turn. `resolve_dollar_skills` has already removed frontmatter, and
the runner applies credential redaction, inside URLs too, before it writes either
the model block or the snapshot. The snapshot therefore remains accurate if a
skill changes or disappears later and adds no second filesystem read. Existing
dollar-skill count and file-read caps bound the row. The dashboard renders the
row through the same disclosure shell as a compaction summary, collapsed by
default. The skill card uses a book icon while the legacy notice text keeps its
paperclip for exact parsing. A one-skill card keeps one native outer button and a
keyboard-scrollable capped body. A card with several skills opens to one context
line and one collapsed native button per skill. Each skill button controls only
that skill's keyboard-scrollable capped body, so another skill's header remains
reachable. Each capped body has a measured bottom fade that clears at the scroll
end. Compact headings keep the instructions below assistant answers in the
transcript hierarchy. The expanded body states once per card that these are the
skill instructions the agent followed in that turn. A structured skill whose
saved body is empty stays non-interactive and states that the skill has no
instructions. A pre-snapshot row is still recognized by its exact legacy notice
text and renders as a non-interactive name-only card that says instructions were
not recorded for older turns.

**`skill_search` MCP tool (`kirocrew-core`):** supports `search`, `list` and `read`.
A signed session resolves its active template and project at the gateway. An
unreadable or missing custom template fails scope resolution rather than widening
to the global catalog. A custom template with no mapping has an empty scope; only
the default `kirocrew` template without mappings gets the global catalog. Every
spec Kiro Crew generates for itself counts as a custom template under that rule, so
each generated agent whose prompt names a skill carries a `skill://` entry for it,
written by `agent_materialization/skill_resources.py` from `skills_dir()` at
install time and merged into whatever `resources` already hold. Without it those
agents would search an empty scope and could not find the operating procedure their own
prompt tells them to read. An
unsigned caller searches the global installed catalog, without borrowing a session.
Search combines metadata and body term matches: query coverage first, then inverse
term frequency, metadata coverage, usage and stable full key. This prevents common
metadata words from burying a result carrying multiple query words in its body.
Search/list have stable-key results and offset pagination; search does not record
usage. Exact reads share the resolved mapping and the bounded file reader.
One exact read delivers at most `SKILL_READ_CAPACITY` (99,000 UTF-8 bytes): a tool
response is cut at `MAX_RESPONSE_LEN` characters and the cut takes the tail, so a
body that does not fit under that ceiling with its framing would lose its closing
instructions silently. A call naming neither `offset` nor `limit` delivers a body
whole when it fits and refuses it when it does not, naming the body's size, the
capacity and the paging parameters. A call naming either pages in LINES, the unit
the file and transcript readers already page in: `offset` is the 0-based first
line, `limit` the most lines, and the answer holds as many whole lines as fit the
capacity with the next offset in its header, ahead of the body, where tail
truncation cannot reach it. The tool sizes the page for the WRAPPED response: it
renders its own framing (header, page line, reference-data markers, the key
repeated, the widest description it prints: 300 characters plus an ellipsis,
the same clamp a search row uses) with an empty body and the widest numbers a
page can carry, takes
that length off the ceiling, and passes the remainder as the read's `capacity`;
the gateway accepts a smaller capacity and never a larger one. Without that, a
page sized to the bare ceiling would lose its last lines to the response cut
while the next offset already counted them as delivered. A single line wider
than the capacity is refused by line number, and the refusal names the next
line's offset so a paging loop can continue past it. The pager never materializes a body
line by line: the line count is a scan, the page start a walk of newline
positions, and only the page's lines are copied out, so a newline-dense body at
the file safety cap costs the body and the page, not one object per line. The
capacity bounds one delivery, not the file: a body over it is read again under
the bound the whole file has anyway -- the shared file safety cap for a global
body, `PROJECT_SKILL_BODY_CAP` for a confined one -- so its size can be reported
and its pages served. A confined project body is never read past the project
cap; paging never reads a checkout's file past what one read may, so a body over
that cap is refused naming the project bound, whatever capacity the caller asked
for, and offers no page.
`read_scoped_skill_page` classifies a refused read as one of three reasons and
the tool renders one message per reason, never a sentence naming all three: a
key the scope does not hold (including a body whose `repo_scope` this project
does not satisfy, which the catalog never listed here) is outside the scope; a
key the scope holds whose bytes the fenced reader declined is unreadable; a body
over its bound is over capacity. An outside-scope miss taken while that scope's
catalog is still `building` carries `incomplete`, and the tool hedges -- not
conclusive yet, retry the same key -- instead of asserting no skill has it,
because the building-time resolver withholds the confined project tier until
the walk finishes. A page asked for past the last line is an empty
last page that still names the line count, not a refusal. `read_scoped_skill` keeps its
whole-or-`None` contract for the required-skill and `$key` activation paths.
An external mapping rooted above a catalog prunes that catalog before descent.
Its entries come only from normal discovery, retaining project consent, no-link
confinement, disabled-app filtering and the per-key copy choice below.
The enumeration keeps every extra root's copy of a key in precedence order,
because package installers copy a dependency's skills into every consumer's
tree. The unscoped catalog serves the first copy per key; a mapped scope
matches its mappings against every copy, after the disabled-app filter, and
serves the first matched copy per key. A matched copy another root won is read
by its own path, fenced to the narrowest admitted root (this loader's roots
plus the provider roots) that holds it. Budgeted always-loading reads a pinned
body by path, so it serves that copy; triggers and the unbudgeted legacy
renderer read the winning copy by key, so they leave it out. The body search
index is keyed by path
so scopes serving different copies of one key do not overwrite each other's
entry. A project copy whose key an operator root holds is still dropped.
Each literal external `SKILL.md` mapping scans its own directory, so sibling
skills are not scanned again for every explicit mapping.

**Term index (`skill_search_index.py`, `SkillSearchIndex`):** metadata and body
queries answer from a SQLite term index at `skill_search_index.sqlite3`
(`SKILL_SEARCH_INDEX_FILENAME`, beside the usage ledger), not by reading files. Read
from disk, a search would cost one file read per skill on every call, so the query that
needs the body most — one matching no metadata — would be the one that reads every
`SKILL.md` present, at a cost following total body bytes rather than the number of
matches. Global metadata is persisted beside body terms with the same file identity
fingerprint; a new loader can reuse both without reading unchanged skill files.
Metadata also stores a digest of the complete global skill file. Ranked search
uses that digest to collapse byte-identical mirrors without reopening their bodies;
paginated listing and exact-key reads retain every key. Schema changes rebuild this
disposable index. Each connection sets `journal_size_limit` (`_WAL_SIZE_LIMIT_BYTES`,
4 MiB), so the `-wal` file shrinks back to that cap after SQLite's automatic
checkpoint instead of staying at its largest transaction until the process exits.
Short-lived consumers close their loader's SQLite handle before
returning or removing an owned temporary data home.
Enumeration and stat checks still run, so zero reads does not mean zero filesystem
work. Cold body refresh is incremental (250 ms per query), with a separately bounded
read fallback and an explicit incomplete flag on each call's own result. Repeating a query advances refresh;
listing and exact reads do not wait for the index. Debug timings distinguish catalog
enumeration, metadata reads and body-index refresh/query work. Confined metadata and
bodies are never persisted in this global index. The index stores each skill's distinct body terms, from the same
`recall_terms` tokenizer the query goes through. Indexed bodies are admitted through
`safe_read_file_bytes_nolink`, so a link, hardlink, sensitive target, non-regular file
or file swapped between validation and open cannot place terms in SQLite. Rows use a
`device:inode:ctime_ns:mtime_ns:size` fingerprint: the added inode identity and change
time distinguish a same-path replacement that preserves modification time and byte
size, while keeping the warm path metadata-only. These properties are load-bearing:

- **Confined project bodies are never indexed.** A project skill is read through the
  descriptor-pinned reader under `PROJECT_SKILL_BODY_CAP`, and its text belongs to
  that checkout; a home-level copy of its terms would outlive the grant and be
  visible to a session that never opened the project. Those skills keep the
  read-at-search path, bounded by the project's own skill count.
- **Prefix, not free substring.** A stored term matches a query term that is its
  prefix, so `deploy` still reaches a body saying `deployment`, and the range scan
  replaces the corpus-sized read. The exclusive upper bound is the term with its
  last code point incremented (skipping the surrogate block, `None` above the
  maximum), not a high sentinel: `\uffff` encodes as `EF BF BF` while an astral
  character starts at `F0`, so a sentinel bound would sort BELOW the astral terms it
  is meant to include. A query term strictly INSIDE a body word stops matching:
  the query is tokenized the same way, so that case is a near-miss rather than a
  hit — `rollback` does not match a body whose only occurrence is inside
  `scrollback`.
- **One lock-guarded connection.** The connection is opened with
  `check_same_thread=False` and every public method takes an `RLock`. A skill
  search legitimately arrives on different threads (the dashboard route hands it
  to a thread, the MCP tool runs in its own subprocess), and because a raise
  latches the index unusable, a thread-bound connection would drop every later
  search back to reading files for the life of the process.
- **A search's answer is its own.** The same threads share one loader and one index,
  so nothing about a single search is kept on either. `sync` returns a `SyncOutcome`
  carrying the keys it declined and the subset its budget left pending, and
  `search_skills_report` returns the matches with that call's `incomplete` flag.
  The dashboard route and the MCP tool read the flag from the result. Kept on the
  shared object, the flag would be whatever the search that finished last wrote, so a
  search with bodies still pending could report a complete answer.
- **The tokenizer is part of the key.** Stored terms are `recall_terms` output, so a
  change in how it splits or normalizes leaves rows a new query can no longer match —
  a miss, with nothing raised and nothing logged. `tokenizer_signature()` hashes the
  tokenizer's ANSWER on a fixed probe and sits beside the schema version, so a
  mismatch drops and rebuilds without any future editor having to remember a bump.
  Hashing its source was rejected: a comment or a rename would discard every row for
  no behavioural reason.
- **Both paths score alike.** The direct read tokenizes and prefix-matches through
  `_body_term_hits`, the same rule the index applies, because both can answer inside
  one search. A substring scan on the read side would make a skill's rank depend on
  which side answered for it.
- **A declined body costs only itself.** `sync` answers with the set of keys it
  cannot store (`SyncOutcome.deferred`). The caller retries those through the bounded safe reader with
  the same admitted root; hardlinks and other unsafe files remain refused. One
  pathological file does not send the whole catalog back to reading every body.
  Stale terms for a refused key are deleted and no fingerprint is stored, so the
  refusal is retried rather than cached.
- **Best effort.** A read-only home or a corrupt file makes methods return `None`;
  search falls back to bounded body reads and reports incomplete recall when its
  work budget expires. Discovery does not require a writable database. A BUSY or
  locked database does not latch the index unusable: another process holding the
  write lock past the two-second timeout says nothing about the file's health.
  Deleting the file costs one re-index; a schema bump drops and rebuilds it.

Ranking orders distinct query-term coverage, then term rarity, metadata coverage,
usage, and the stable key. A term found in metadata and body counts once; metadata
coverage breaks a tie rather than outweighing other words found in the procedure.

Explicit entry provenance distinguishes project, global and external mapped rows;
a legitimate `mapped/...` catalog key never changes its admission or body budget.
External mapped rows retain the canonical root admitted during enumeration for
metadata, indexed/fallback body search, exact reads and `$` activation. A later
ancestor swap must not redefine that root. Approved provider targets retain their
own admitted roots; external mappings retain the global body allowance rather
than the smaller project-body allowance.

Installed exact reads also accept POST `/api/skills/-/discover` JSON with
`scope="installed"`, `action="read"` and `key`, plus optional `offset` and
`limit` line-paging fields that the MCP tool forwards exactly when its caller
gave them, and an optional `capacity` the gateway clamps to the ceiling (a
caller shrinks the page to its own framing; it cannot widen it). A page answer
carries a `page` block (`line_offset`, `line_count`,
`total_lines`, `total_bytes`, `next_offset`) beside the content; every read
match, whole or paged, carries the skill's frontmatter `description` (else the
key), parsed from the whole body so a page past the frontmatter still has it --
the value a search row shows for the same key, and the unsigned local read fills
it the same way; a
refused read answers HTTP 200 with an empty match list and a `refusal` block
naming the reason and the bound. MCP uses this transport so URL
escaping and HTTP request-line limits do not truncate nested keys. GET remains
compatible. Both gateway and MCP accept up to 32,768 key characters; the POST
request envelope is bounded at 512 KiB, and existing body-response limits remain.
The same signed session, app-slot guard, mapping and project consent determine
access. An unresolvable bound agent fails closed with HTTP 409 and
`skill_scope_unavailable`, without falling back to the global catalog.

An exact read that returns a body credits the usage ledger once, at the gateway
(`credit_skill_reads`), the same delivery a `$name` token credits. A paged read
is one load, so only the page that starts at line 0 credits it, and a refused
read credits nothing. Only the POST read the MCP tool sends credits: the GET
read stays for compatibility, and its reader may be a script or a person. Search and
list credit nothing, even a confined project row that carries its body: a search
hit is not a load. The MCP tool's unsigned fallback reads through its own loader
in the MCP process and credits nothing: that process's tally and the gateway's
would overwrite each other in the one ledger file.

**Direct reads.** The model reaches most skills by reading `SKILL.md` itself — a
file-read tool, or `cat` in a shell — which bypasses the loader. Left
unrecorded, the ledger would describe one access route only, pushing
search-discovered skills permanently down the ranking and making them harder to
find still: a self-reinforcing bias, not a flat undercount.

Crediting is two-phase, because the ledger's hits mean *a body reached the
model*. `SkillsLoader.resolve_tool_read_keys(tool_name, raw_params, command)`
resolves which served skills a tool call would deliver, recording nothing;
`credit_skill_reads(keys)` records once the read is known to have happened.

**Only content-delivering reads qualify.** A tool call that merely *names* a
skill path earns nothing — `rm`, `mv`, `cp`, `wc`, `chmod`, `stat`, and `grep`
(which emits matching lines, not the body) are all excluded. Crediting a mention
would re-create the very mention-as-use conflation that keeps the searches tally
out of `score()`, and would let a skill-maintenance session push an unread skill
up the ranking. The shell path attributes a verb **per command segment**
(`_shell_segments_reading_content`), so `cat a.txt && rm x/SKILL.md` does not
read as a `cat` of the skill. The segments and their words come from the shared
shell reader (`security.shell_commands.read_commands`), so a quoted or escaped
path holding a space is one word (`cat '/srv/shared files/skills/x/SKILL.md'` is
credited), a quote inside a `#` comment opens nothing, and a here-document body
is data. The target of a stdin redirection (`< file`, `<file`, `<> file`) counts
as a word, because it hands the program the file; the target of a write
(`> file`) or a here-string (`<<< text`) does not. Nor does a path named only
inside a quoted `$(…)`, because the command reads what the substitution prints.
`_SHELL_SKILL_PATH_RE` still matches the raw text of those same words too,
because a shell word drops an unquoted backslash and a Windows path is made of
them. The structured path allowlists
content-returning tools (`_CONTENT_READ_TOOLS`), so an edit or grep tool carrying
a `path` is not mistaken for a delivery. kiro-cli's own `read` batches its targets as
`{"operations": [{"mode": "Line", "path": ...}]}`, and only a `Line` operation
counts: `Directory` lists names and `Image` reads images. The cheap pre-filter
that runs before any filesystem work, `names_skill_file` (`skill_usage.py`, shared
by the ACP client and the loader's rename diagnostic), therefore looks inside the
objects of a sequence as well as at top-level values.

Reads are attributed through `_served_key_by_realpath()`, which applies the same
canonical rule as `resolve_ledger_aliases` (real file beats symlink, then
alphabetical), so a read through a symlinked skill lands on the key the Context
Budget screen displays instead of splitting one file's cost.

Observation sits in the **ACP layer**, registered process-wide via
`set_global_skill_read_observer` — the same module-level-slot pattern as
`get_global_hook_store`. That layer is the only one that sees every surface's
tool calls (dashboard, Slack, subagents, task runner); wiring it per surface
would have left subagent reads uncounted, which is a skewed ledger rather than a
partial one. A session reaches that layer by one of two transports — `AcpClient`
(one process per session) or `AcpSessionHandle` on the shared `AcpRuntime`
process (kiro-cli, KAS, codex) — and both own one `acp/skill_reads.py`
`SkillReadTracker` fed from their dispatch loops, so the credit a backend earns
does not depend on the transport that serves it. Wiring only the client would leave
every shared-runtime read uncounted: the same route-dependent bias, by
transport instead of surface. The per-surface permission gate
(`HookManager.on_tool_call`) is NOT usable here: file reads are auto-approved and
never reach it.

Registration goes through one helper, `register_skill_read_observer` in
`skill_usage.py` — a leaf module, so no runtime imports another surface just to
register. Called from every runtime that owns a `ContextBuilder`:
`start_dashboard`, `start_api_server`, and the CLI in `cli_server.py`. Crediting
must not vary by entry point: route-dependent visibility is precisely the bias
this exists to remove, so a runtime that recorded nothing would ship a smaller
version of the same defect. The helper takes several candidates and installs the
first exposing a loader, because the API-server path builds its state **without**
a `context_builder` and reaches the loader through `task_runner._ctx`; it returns
whether it installed one so that path can log a miss instead of silently
recording nothing.

The read-intent allowlists (`_CONTENT_READ_TOOLS`, `_SHELL_READ_VERBS`) encode
the provider's current tool spellings, so a rename would silently undercount
those reads. A call whose arguments clearly name a `SKILL.md` yet
yields no candidate is therefore logged at debug — the one signal that separates
tool-name drift from a legitimately non-reading call.

`SkillReadTracker.note` resolves at the tool call and **offloads to a thread** —
resolution resolves every served skill, which on the event loop would stall every
session in the gateway. It does not walk the tree after cache expiry (the
snapshot serves the list and expiry only schedules a re-walk), but the resolution
itself is still per-skill filesystem work and stays off the loop. Both the
initial `tool_call` and its `tool_call_update` refinement are observed, since
which one carries `rawInput` is provider-specific, deduped by `tool_call_id`.
`SkillReadTracker.credit` then records only on a `status == "completed"` result
(`tool_final`), so a read that was denied, errored, or never ran leaves no
delivery; that call is in-memory and safe inline. A cheap `SKILL.md` substring
gate runs before the offload, so a tool call touching no skill costs a substring
scan; observer failures in either phase are logged and swallowed.

**Provider registry — two built-ins.** `_build_registry()` registers `skillsh`
(the public catalog) and `github` (a repository *addressed* rather than searched),
each through the same `admits_registry("skill", name, api_base)` policy gate, with
edition-contributed providers appended after. The network layer is one
implementation: `skill_providers/_http.py` owns the internal-address screen, the
per-provider redirect allowlist and the bounded body read, and each provider binds
its own allowlist and SEL audit label onto it. A provider carrying its own copy of
those checks would drift, and the drift would be found as a bypass — so a new
provider inherits the boundary instead of restating it.

The `github` provider is an **import, not a subscription**, and that posture is
what makes it safe without a review step: `owner/repo[@ref][:path]` resolves the
ref to a commit ONCE, every discovered row's id carries that FULL commit (so the
preview and the install fetch what discovery showed rather than re-resolving a
branch that moved; an abbreviated ref would be re-resolved, and a branch whose
name is hex can shadow a 7-character prefix), the bundle is read from
`raw.githubusercontent.com` pinned to the full commit, and
`.skill-import-source.json` records it beside the installed files. Nothing reads
that record back, so upstream cannot change an imported skill; re-importing is the
update path and goes through the same human-only gate.

**A bundle is complete or it is refused**, which is one rule covering every way a
file could be left out: a failed fetch, a body that is not UTF-8, a per-file or
running-total size ceiling, a file count over the ceiling, two names that collide
where case is ignored, a truncated git-tree response, an install key that the
handler's 64-character `_slugify` would truncate onto another skill's key, and a
directory that merely *contains* skills rather than being one. Each refusal logs
its reason. The alternative — writing the subset — reports success for a skill
missing a file its own instructions reference, so it fails later, elsewhere, as a
puzzle. Paths go through ONE allowlist -- a segment matches
`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z`, depth at most 4, no two paths equal under
`casefold` -- which is narrower than any filesystem and narrower than the bundle
writer's own `".." in rel_path` guard. The anchor is `\Z`, not `$`, because `$`
also matches just before a trailing newline;
`test_regex_anchor_contract.py` holds this package to that anchor. An allowlist rather than a refusal list
because a refusal list keeps growing: Windows-illegal characters, control characters, trailing dots and spaces,
byte-versus-character limits, Unicode normalisation, reserved device names and
component length, each a separate clause. Stating what is permitted ends that.
Three rules survive beside it, for the cases the shape permits: `..` anywhere, a
trailing dot, and a reserved device stem. The cost is real and accepted -- a
repository carrying `my file.md` is refused rather than imported -- and it buys the
property that an import lands complete or names the file it cannot take.
`TestWriterCompatibility` pins both directions. A refusal reaches the user: a provider that
cannot answer raises `SkillProviderError(code, message)` (`skill_providers/base.py`), while
`search() -> []` keeps meaning "looked, nothing matched" and `fetch_skill_bundle() -> None`
"nothing to fetch". The codes (`rate_limited`, `not_found`, `refused`, `unavailable`) are for
the audit log and the error-code contract; the user reads `message`, which the discover handler
scrubs with `_redact_external` and caps at 300 characters. Search puts it on the provider's
`provider_outcomes` entry as `message` (beside an optional `display_name`), install answers 502
with `{error, code}`, and preview adds `error` to its empty shape. GitHub's rate limit names a
relative wait from `Retry-After` or `X-RateLimit-Reset`. Branch tracking / re-sync is deliberately out of scope. Requests are unauthenticated (60/hour/IP), so private
repositories are not reachable. An installed skill's key comes from the provider, not from its id:
`_slugify` lowercases and folds `/`, `@` and `:` all onto `-`, so it is not
injective over these ids and `foo-bar` would share a key with `foo/bar`. The
optional `install_slug` hook (documented on the Protocol in `base.py`, probed by
`_install_slug` in the handler) lets a provider supply
`<label>-<12 hex of sha256(owner/repo:path)>` instead. The digest covers the
case-sensitive identity and excludes the ref, so re-importing at a newer commit
lands on the same key and hits the existing 409 -- an update, not a second copy.
The hook is additive: a provider that omits it, including `skillsh`, keeps the
derived-from-id key exactly, and whatever a provider returns is still slugified
and still gated by `_SAFE_SLUG_RE`, so it names a key without widening what a key
may be.

**Registry discovery — `skill_discover` / `skill_fetch` MCP tools (`kirocrew-core`).**
The agent-facing twins of the dashboard's Add Skill dialog, covering the
skills that are *not* on disk. Both are read-only and reach the existing
`skill_providers/` registry through the gateway rather than the network directly,
so provider timeouts, the 1 MiB response cap, the SSRF denylist, and
`_redact_external` all still apply:

| Tool | Endpoint | Returns |
|------|----------|---------|
| `skill_discover(query, limit=10≤50, provider?)` | `GET /api/skills/-/discover` | Candidate list — id, name, description, provider, author, install count, and an `installed` flag resolved against the local catalog. Each entry carries a ready-to-paste `skill_fetch(...)` call so the `owner/repo/skill` id survives verbatim. Publisher-controlled fields are clamped per-entry and labelled untrusted in the **header**. The endpoint also returns one `provider_outcomes` row (`ok`, `timeout`, or `error`) per attempted provider, so the tool reports a total failure as an error and labels partial results incomplete rather than claiming a complete zero-match search. |
| `skill_fetch(id, provider="skillsh")` | `GET /api/skills/-/discover/preview` | The skill's instruction file, usable immediately with **no install step**, capped at `_SKILL_FETCH_MAX_CHARS` (32 KiB) for the context budget, prefixed with an untrusted-content warning. |

Both paths are on `server._MIXED_INTERNAL_API_PATHS` (the Skills page calls the
same two routes with cookie auth, so mixed rather than strict).

**Egress redaction.** `query` and `id` are LLM-supplied and, unlike
`skill_search`'s local grep, the gateway forwards them to a **third-party host**
— so both are passed through `redact_exfiltration_urls` + `redact_credentials`
before the request is built. A credential the model happened to include in a
search term would otherwise be disclosed to skills.sh and logged there. A
legitimate query or `owner/repo/skill` id matches no credential shape, so this is
a no-op on every real call; when it does fire the search returns nothing, which
is the correct fail-safe.

**No install tool, by design.** For a knowledge skill, fetch-and-use is the whole
workflow — the install step exists for humans who want the skill to *persist*
into the catalog (trigger auto-loading, `$token` resolution, usage ranking,
`always: true` pinning) and for bundles whose steps shell out to sibling files.
Because the mixed-path admission is prefix-matched it also reaches
`/discover/install`, so `api_skills_discover_install` refuses an `internal_auth`
caller outright (403 `code: "human_only"`) — that handler guard is the SOLE
enforcement point, not one of two layers, and installation stays a deliberate
dashboard action. The install writes the bundle into a staging directory beside the target and swaps it in only after its SKILL.md verifies, so a failed install leaves the previous one in place and answers 500 `bundle_write_failed`. Registry skills ARE bundles: `skill_fetch` returns only the
instruction file and reports the sibling file list so the agent knows when the
in-context copy is not sufficient rather than trying and failing.

**Both tools label their output untrusted**, because a registry publisher's text
reaches the model verbatim: `skill_fetch` prefixes the body, and `skill_discover`
leads with the label. The gateway's `_redact_external` scrubs credential shapes,
inside URLs too, but cannot tell imperative prose from a description, so the
label is the only signal — and it must **lead**, not trail. `sanitize_response`
drops the TAIL at `MAX_RESPONSE_LEN` (100k) and `SkillSearchResult` puts no bound
on `id` / `name` / `author`, so a trailing label could be padded off the end by
the very publisher it warns about. `skill_discover` additionally clamps those
fields per entry (name 120, id 200, author 80, description 240) so one padded
entry cannot crowd the other candidates out of the response.

**The catalog snapshot — no turn waits for discovery.** `_iter` answers from one of
three tiers, none of which walks the tree on the calling thread:

1. this loader's in-memory list, inside `_ITER_CACHE_TTL_SECS`;
2. the same list past that deadline. Expiry queues a re-walk on the
   `skill-catalog-refresh` worker and returns the stale list. This is the point of
   the tier: a BLOCKING deadline would make the message that happened to arrive
   after expiry pay a full walk on a large tree, seconds slower for no reason a
   user could see;
3. the stored enumeration for this root set (`skill_catalog` / `skill_catalog_scope`
   in `skill_search_index.sqlite3`). A restart lands here, and so does every
   short-lived loader — the unsigned MCP fallback in `mcp_tools/skills.py` builds one
   per call — instead of walking.

**A gateway makes the first read before its first session.** The first skill read of
a process costs more than every later one, whatever the catalog holds. It reads each
packaged skill's `app:` line (`_packaged_app_claims`, asked by
`_get_released_app_names`) and walks the packaged trees (`_packaged_skill_names`, asked
by the startup index), two results kept for the life of the process because the
installed package does not change while it runs; and a scope with no list in memory
answers from tier 3 or the cold path. A session start reads skills inside its prompt
build, after the person's message has arrived, so a gateway's first session paid for
all of that there. `skill_first_read.first_read_after_ready` makes the read instead:
`GatewayOrchestrator.run` starts it as a tracked task past `KIROCREW_READY`
(`no-new-work-on-gateway-boot-path`), it waits for the builtin sync task, because the
sync drops the catalog when it changes a skill, and then calls
`context_assembly.inclusion.skill_parts` on a worker thread with the arguments a
default-agent session start with no project passes. It keeps nothing of its own: the
loader holds what it read under the invalidation it already has, and a session start
reads through the loader as before, so the text a session receives does not change. It
covers the global scope only; a trusted project's scope is first read by the first
session in that project. A failed read is logged at debug, and the first session then
reads for itself. Not started in test mode.

**A due re-walk starts while the person types, not beside the prompt build.** Tier 2
answers at once, but the re-walk it queues then runs beside whatever asked. When the
first read after `_ITER_CACHE_TTL_SECS` is a session start's own, that is the prompt
build, after the person has sent the message, and the two compete for the path gate.
A person opening a chat a minute or more after the last session start is the ordinary
case. The dashboard already announces a slot on composer focus and on a key press (the
`slot_focused` frame, at most one per ten seconds per slot), so on an owner's frame
`dashboard/skill_read_ahead.read_ahead` asks the loader for that slot's scope
(`scoped_skills`, on a worker thread): a list that is still fresh is returned as it is,
and an expired one queues its re-walk then. It reads only for a slot whose next turn
builds a session-start context (no live session, or a started one no turn has claimed),
at most once per scope every `MIN_INTERVAL_SECS` and never twice at once. The floor
matches the frame's own throttle and sits well under the list's lifetime on purpose: a
read of a fresh list refreshes nothing, so a floor as long as the lifetime could make
the one read that matters wait a whole lifetime. The lifetime itself is unchanged, and
it stays the bound on an out-of-band change, which sends no signal. Nothing is kept
outside the loader, and nothing but the skill catalog is read: no memory, agent spec,
steering file or hook.

**A turn that starts its session asks as its claim begins.** A message no frame came
before (an API client, a tab left alone and then a message pasted and sent at once)
would start its re-walk inside its own build. `_turn_admit` therefore calls
`skill_read_ahead.read_beside_claim` for a turn that builds a session-start context
and is not a slash command, just before the session claim, with the project the claim
itself uses. The claim lasts seconds, and tens of seconds when the session starts many
MCP servers, so a due re-walk ends long before the build begins. Nothing in the
build reads a server declaration or grows with their number, but a longer claim puts
more session starts past the list's lifetime, and without this call each of those
would pay the re-walk inside its build. The
call shares the frame's one read in flight but not its floor, because a frame may have
read a list seconds before it expired and the claim is the last moment before the
build; a turn starts a session once, so it cannot repeat fast. It keeps nothing and
leaves the lifetime and the out-of-band bound as they are; the build that follows reads the
re-walked list, so a change made before the send is in that turn's context. A turn
that takes a session already started has a claim too short to hide a re-walk; the
frame is what covers that chat.

The scope key is a digest of the skills root, the resolved `extra_paths` and the
trusted project key (`_catalog_scope_id`), because two loaders can share a project
and still enumerate different trees. Stored rows keep their **ordinal**: enumeration
order IS precedence, so a re-ordered snapshot would hand a caller a different file
for the same skill name than the walk would.

A snapshot records only what EXISTS. It is not an authority on who may read it:
mapping scope, disabled apps, project consent and `repo_scope` are all re-evaluated
live on top of a served list, and every body still goes through
`_read_enumerated_skill_bytes`. A revoked project grant is therefore not merely
unused but unreachable — `_trusted_project_key` turns back into `""`, which selects
a different scope than the one holding that project's rows. It is also not an
authority on CONTENT: the stored stat fingerprints are deliberately never returned
by `_load_catalog_snapshot`, because nothing knows how old they are, and trusting
them would make a restart serve a description for a file edited out of band since. A
row may name a file; it may never vouch for its bytes.

**A stored row is not an admission, and the index is agent-writable.**
`skill_search_index.sqlite3` is a VISIBLE crew-home leaf, so a row is a CLAIM that a
path was once enumerated, never evidence that anything vetted it — and the unconfined
branch of `_read_enumerated_skill_bytes` is a direct `read_bytes()` with no
sensitive-path or UNC screen of its own. Two things therefore stand between a stored
row and a read, split because they cost differently:

* **at adoption, containment AND key/path binding.** An unconfined row must name a
  path under `_snapshot_admitted_roots()`: this loader's skills dir, its resolved
  `extra_paths`, or the same provider roots the mapping walker admits — an app
  symlinks its skills into the tree, so a legitimately admitted target sits outside it
  by construction. The key must also DENOTE that path (`_key_denotes_path`): the two
  fields are consumed by different gates — a mapping is matched against the path while
  the body is delivered by re-resolving the key — so a row pairing one skill's key with
  another's path would pass a mapping admitting the second and serve the first. Both
  checks are lexical, so screening a whole snapshot costs no syscalls. A row that fails
  either refuses the WHOLE snapshot rather than being dropped: a trimmed catalog would
  be served as the complete enumeration, and falling back to the walk loses only speed.
  The same holds for a confined row whose root is not the trusted project key that
  selected the scope, and for a table past `_MAX_CATALOG_ROWS` (100,000 rows) or
  carrying a field wider than `_MAX_CATALOG_FIELD_CHARS` (4,096) — unbounded
  materialization of an adversary-controlled table is an out-of-memory crash on load.
* **at the read, admission, fail-closed.** Lexical containment does not say where the
  file resolves now, so `_read_enumerated_skill_bytes` reads an unconfined path
  unchecked only when this process has VETTED it, and otherwise checks it first
  (`_vet_unconfined_path`). The check is never weaker than the walk:
  `validate_file_path` (a representable path, the Windows UNC and link screens, not
  sensitive), then the walk's containment on what that resolved to, so the target
  must sit inside one of the admitted roots exactly as a walked file must, and a
  stored row naming a link to an ordinary file outside them is refused. The walk's
  inline sensitivity gate is not asked again: `validate_file_path` already decided
  that on the same resolved path, through the gate that suits the calling thread.
  The vetted paths are exactly those the NEWEST published walk returned (`_walk_vetted`,
  one set whatever the scope, since every scope enumerates the same unconfined roots,
  replaced whole by the next walk), plus those a check admitted (`_read_vetted`,
  bounded to `_VETTED_READS_MAX`, the oldest admission evicted first, and emptied by
  every invalidation and every published walk; a check that an invalidation or a walk
  straddled is not remembered). A row from the stored snapshot is never vetted by
  being adopted, so a reader still holding an adopted list across an invalidation, a
  row the newest walk rejected and a skill deleted since are all checked again; a
  missing entry costs one check, never an unchecked read. A forged table cannot grow
  either set past its bound. A path a walk returned and that is swapped afterwards is
  read unchecked until the next walk, the same window the walk's own list has. A
  writer reading frontmatter it will rewrite (`_cached_frontmatter(for_write=True)`)
  hears a refusal as `PermissionError` rather than "no metadata", which would have it
  drop `version`, `pinned`, `inject_on_trigger` and `created_at`; a reader keeps the
  empty answer. `update_auto_skill` answers that refusal with `False` and writes
  nothing, so the consolidation refine path audits it as `rejected`/`update_failed`.
  Its write goes through `update_skill` (an atomic replace through the pinned skill
  directory, mode and ACL carried as for a dashboard edit), so a refine whose write
  fails leaves the live SKILL.md as it was; a target it refuses is the same `False`.
  The admitted roots are resolved once per generation and root set
  (`_admitted_roots_memo`), not once per check.

That placement is what keeps the cost shape: the O(N) work stays on the walk, and
admission is paid once per row actually read, at the one point every enumerated read
already goes through.

**Refresh is a background re-walk, not a per-file incremental index.** There is no
filesystem watcher: an app-side mutation (`_invalidate_iter_cache`) is the immediate
path, and so is an app's skill links changing (the app bridge calls
`skill_live_loaders.invalidate_loaders_of`, which invalidates every open loader
of that skills root; app-kit-platform.md section 5.2). Everything else converges within `_ITER_CACHE_TTL_SECS` /
`_CATALOG_REVALIDATE_AFTER_SECS` through a full re-walk on the worker. A watcher plus
per-file updates would buy a smaller refresh, not a faster turn — the whole walk is
already off the request path — at the cost of a new dependency and a second source of
truth about what the tree holds.

Mutations drop the stored snapshot AND move two counters. Both are needed, for
different races: leaving the snapshot lets the next process serve the pre-mutation
list; leaving the counters alone lets a walk already in flight publish its
pre-mutation answer on top of the clear, an invalidation a background refresh
silently undoes. `_catalog_generation` fences this loader's own worker, and the
index's `skill_catalog_epoch` — read before a walk and re-checked inside
`store_catalog`'s own `IMMEDIATE` transaction, because a deferred one leaves the check
and the insert open to another process's `drop_catalog` landing between them — fences
a walk running in ANOTHER process.

**Adopting a stored snapshot is fenced too.** A read can race a create or delete, and
adopting what it read would cache the pre-mutation list for a whole TTL. The rules,
each pinned by an interleaving test in `test_skill_catalog_snapshot.py`:

- **One read.** `catalog_snapshot` reads the scope row and its rows in ONE
  transaction and returns the epoch `store_catalog` wrote into that scope row. As two
  statements, a drop committed between them would answer a build time with no rows,
  adopted as a complete, empty catalog. `_db()` rolls back a transaction an earlier
  failure left open on the shared connection before handing it out (and `sync` and
  `store_catalog` roll back their own whichever way they fail), since `BEGIN` inside
  it would fail.
- **Publish, then re-read the epoch.** `_adopt_snapshot` publishes the rows and then
  re-reads the index epoch, retracting them when it differs or cannot be read: that
  is how a drop by ANOTHER loader or process shows. Re-read before publishing, a drop
  landing between the two would leave the rows cached for a whole TTL. An epoch that
  is not a SQLite INTEGER is "no usable epoch", so the caller walks: the index is
  agent-writable, and INTEGER affinity still keeps a fractional, out-of-range or
  infinite value as REAL (and a TEXT or BLOB that does not convert as it is), none of
  which is an exact integer epoch. A drop resets such a value, and the largest
  INTEGER, instead of carrying it forward, so `+ 1` never produces a REAL, and the
  reset is always below the largest INTEGER, so it never rewrites the epoch it
  replaces. A schema
  version that is not an INTEGER is a version mismatch, compared by type before any
  `int()` (which raises `OverflowError` on an infinite REAL): the index is dropped and
  rebuilt, as for any other mismatch, rather than disabled for good.
- **Generation and watermark.** Before publishing, the rows are refused when this
  loader closed or moved its generation since `_iter` captured it; `_iter` reads the
  snapshot only while every drop has landed. `_snapshot_clean_generation` is the newest
  generation a committed drop covers, and the snapshot tier is used only while it
  equals `_catalog_generation`. `_invalidate_iter_cache` moves the generation FIRST and
  empties the frontmatter cache, the checked paths, the stat fingerprints and the
  "still building" marks, then drops, then clears the in-memory lists cached before
  the drop (in a `finally`, so a drop that raises cannot leave them served), so the
  tier is off while the drop runs and a turn on this loader keeps its list meanwhile.
  A mark a cold read sets while the drop waits describes the post-mutation tree, so
  it survives the drop, and a list a post-mutation walk published meanwhile is kept.
  The drop waits the index's own busy timeout and no longer: it holds the handle's
  lock, so every reader of that handle waits as long. Only a drop that commits
  advances the watermark (`_advance_clean_locked`), and only to the generation it read
  before dropping, so it never vouches for a later invalidation whose own drop failed.
  A root-set change, which stales no stored row, moves a level watermark along with
  the generation and leaves one that is behind where it is.
- **A failed drop lands with the next store.** `_run_catalog_build` passes
  `drop_first` when the watermark is behind its generation, and `store_catalog` lands
  the drop in the same `IMMEDIATE` transaction, after its epoch check, storing the rows
  under the epoch the drop moved to. As a write of its own the drop would refuse the
  walk's rows before the store or delete them after it, and either would block the
  serial worker. A walk whose generation moved before its store is neither stored nor
  published: with a failed drop the epoch has not moved, so `store_catalog` alone would
  accept those pre-mutation rows under a fresh build time.
- **Drops and stores do not interleave.** `_catalog_drop_lock` is held across an
  invalidation's drop and across a build's generation check and store. A mutation that
  overtakes the check therefore drops AFTER the store and deletes its rows, and an
  invalidation whose generation a drop that landed meanwhile already covers does not
  drop again, so mutations queued behind one store cost one drop.
- **A miss only.** A list already cached when the stored read returns, such as a walk
  that published meanwhile, is served and kept; it is checked before the fence, so a
  fresh list is never refused and walked again.

A refused read does not serve its rows, which name what the mutation removed; it falls
into the post-mutation cold window below, and its own cold path queues the walk. What
the fence does not cover is stated rather than implied. It is per loader: a sibling
loader in this process (the Slack Home tab, the metrics inventory, the dashboard's own
loader) or in another process that already HOLDS a list keeps serving it until its
`_ITER_CACHE_TTL_SECS` expires; a drop that commits after a reader's epoch re-read is
the same case. And a drop that fails is known only to the loader that attempted it:
another loader or process adopts the stored rows (including any a store it overtook
put there) until a drop lands or its own revalidation re-walks. A ROOT-SET change is
not a mutation: no file changed, and the stored rows are filed by root set, so the old
set's stay under its own key and are never read for the new one. `_adopt_extra_paths`
therefore retires only this loader's state (`_retire_root_set`): it moves the
generation, carries the watermark along when
it was level (a drop still pending stays pending), empties the lists, the stat
fingerprints, the "still building" marks and the paths a check admitted, and queues a
re-walk of each scope it emptied, whose walk set replaces the old one, as after a mutation.
It drops nothing, so the new set's stored rows serve at once, a restart's included.
And `_run_catalog_build` captures its scope id BEFORE the walk and refuses to publish
when the root set moved while it ran, so rows enumerated over one configuration never
become another's answer.

**The post-mutation cold window is intended.** An invalidation empties the list rather
than serving the pre-mutation one, so on a tree whose walk outlasts
`_COLD_CATALOG_WAIT_SECS` the next turn re-enters the cold path and carries the
*discovery in progress* notice, with `always: true` bodies not yet injected. Serving
the pre-mutation list instead would contradict the one thing the mutation path
guarantees — that a skill written through the app is visible once the write returns —
and would do it silently. A turn on the same loader that reads while the
invalidation's drop waits is served the list it had, since that read is ordered
before a write that has not returned yet. The invalidation therefore also QUEUES the re-walk of every scope it
had cached rather than waiting for the next turn to demand it, which bounds that window
to the walk's own duration; a scope it did not have cached, such as one whose snapshot
read the fence refused, is queued by that read's own cold path.

A refresh is single-flight per scope, and the worker drains scopes SERIALLY, so
several sessions in different trusted projects cost one walk of the shared global tree
at a time rather than one each. A snapshot read off disk is revalidated only when it is
older than `_CATALOG_REVALIDATE_AFTER_SECS`, so a process that starts, answers one call
and exits does not queue a walk of a tree another process enumerated moments ago.

The worker is a DAEMON thread, started on first need and never joined by `close()`,
which sets `_closed` first so a build already running publishes nothing into a loader
that is going away. `concurrent.futures` was rejected here for one measured reason: it
joins its non-daemon workers at interpreter exit, so a walk this design deliberately
abandoned would delay process exit instead (3.0s vs 0.05s on a 3-second task). A
finished walk still PERSISTS, though: a build in flight keeps the index handle and
closes it on its own way out, because on a host served only by short-lived loaders —
the unsigned MCP fallback closes its loader as soon as one search returns — that store
is the only thing that lets the next call skip the walk, so discarding it makes every
call re-walk forever. `close()` also SETS every outstanding completion event, since a
queued build the worker abandons never reaches the `finally` that would have set it
and a cold caller would otherwise sit out its whole budget.

**The one case that waits, and what it is allowed to withhold.** A scope with no
stored snapshot to serve — a machine's first run, one whose index file was deleted, or
the post-mutation cold window (the rows were dropped, a drop has not landed, or a read
that raced one was refused) — waits on the background build for at most
`_COLD_CATALOG_WAIT_SECS`. After a burst of mutations a scope that would otherwise be
served from the snapshot can therefore go cold briefly, the same intended window. A small tree
finishes inside that budget, and finishing is what makes `always: true` bodies known
and therefore honored. Past the budget the partial answer is served, the scope is
marked in `_catalog_incomplete`, and `catalog_status()` reports `"building"` so a
caller can distinguish "still discovering" from "no skills" — an empty list alone
cannot tell those apart. `search_skills_report` reports the same thing through the
`incomplete` field the MCP tool and the dashboard already surface.

`get_context` consumes that verdict rather than returning `""`: it emits an explicit
*discovery in progress* notice saying the set may be incomplete and an always-loaded
skill may not have been injected yet, charged against the caller's budget like any
other block. This is the deliberate resolution of a real conflict, not an oversight.
Required instructions must never be SILENTLY dropped (which is why
`SkillContextCapacityError` fails loudly rather than trimming a body), and a first run
cannot know which skills are `always: true` without enumerating. The tradeoff taken is
to state the incompleteness rather than either block the turn on a large tree or
present a truncated set as complete.

**An exact key stays readable while that first walk runs.** `read_scoped_skill` falls
back to `_exact_read_while_building`, which composes the candidate from a root this
loader owns and the COMPLETE key, so `team-b/review` can never resolve
`team-a/review` and a bare leaf resolves nothing. `_safe_name` rejects anything that
is not a plain catalog key, so the key is never a path. The mapping must still admit
the candidate, a disabled app's skill and a released former built-in's packaged copy
stay hidden, and `repo_scope` is still checked by the caller. Two limits are deliberate: it is reachable ONLY while
`catalog_status()` is `"building"`, because a complete enumeration is the single
authority and a second resolution path running beside it is how the two drift apart;
and it withholds the confined project tier, whose containment is knowable only from
the enumeration.

**What still costs O(N) per turn, and what does not.** `list_skills` does not stat
every unconfined row on the calling thread to decide whether its persisted metadata
row is still current. The walk records those fingerprints
(`_catalog_fingerprints_for`, on the worker) and `list_skills` reuses them, so a turn
on a process that has walked takes no stat at all. A process still serving the STORED
list holds no fingerprints of its own and stats as before — validation, not discovery:
no walk and no body read — because a fingerprint read off disk records what an earlier
process saw. One cost is knowingly left: `_scoped_entries` expands an EXTERNAL mapping
prefix (one that resolves outside the catalog roots) with its own walk, which no
snapshot covers. That walk is bounded by the operator-declared prefix rather than by
the installed-skill count, so it does not grow with the corpus this section is about.


**Trigger matching (`get_triggered_skills`) — per-message hot path.** Runs on
every non-custom-agent message via the context builder, scoring word-overlap of
the message against each skill's `triggers` (negative `!`-prefixed triggers
exclude). To keep it off the per-message filesystem/config hot path:
- the discovered skill-file list is served from the **catalog snapshot** rather
  than a walk (`_iter`; see *The catalog snapshot* above). Expiry of
  `_ITER_CACHE_TTL_SECS` SCHEDULES a re-walk and keeps serving the previous list,
  so no message is ever the one that pays for discovery; it is invalidated
  immediately by `create_auto_skill`;
- the walk that rebuilds it (`_iter_skill_files`, on a worker thread) asks the
  sensitive-path fence through `is_sensitive_resolved_path` against the
  `realpath` it has already computed for loop detection and containment, with
  the fence's anchors resolved on that same thread, and `_iter_uncached`
  judges each row it keeps (the skills dir's dedupe set and every extra-path
  row) with `validate_file_path(..., canonical_gate=True)`, which answers
  inline off the event loop and keeps the bounded gate on it, so the ~1.4k
  per-scan checks on an install with a few provider packages submit nothing to the
  two-worker `mc-pathres` pool. That pool is FIFO and sized for
  the event loop; a scan flooding it from worker threads queued the loop's own
  resolutions behind the backlog until the loop-stall watchdog fired
  (see [security.md](security.md));
- the `max_triggered` cap is read from the config watcher's snapshot
  (`_max_triggered_now`) — a plain attribute read, so still no
  `KiroCrewConfig.load()` per message, and `kirocrew config set
  skills.max_triggered` applies to the very next message from any writer. With no
  snapshot yet the construction-time value stands, so a loader built from an
  explicitly injected config honours that config rather than resolving a cap the
  injected document never carried (the absent-key default is 0, which would
  suppress every skill);
- that cap is read BEFORE the scan, and a cap of 0 (the shipped default) skips
  the scan entirely: the message is not tokenized, no visible-skill walk,
  frontmatter read, `repo_scope` fence check or trigger score runs, and no
  `skill_trigger` audit row is written -- a `!` veto at cap 0 excludes nothing
  that could have been injected, so it is not a permission DENY. The matcher's
  own per-message cost at cap 0 is the one snapshot read. `select` is still
  called at cap 0, but the selection point owns its own zero-cap refusal and
  answers `None` there (see [decisions.md](decisions.md)), which keeps the empty
  match and writes no row. Only a `select` that returns a pick or `[]` at cap 0
  is injected and audited as a selection;
- Settings → Skills edits `skills.extra_paths` as one multiline field, one path per line.
  On blur the text is split on LF/CRLF, each line trimmed and blank lines dropped (order and
  duplicates kept; the same rule builds the `kirocrew config set` command a Settings reference
  shows), and `PATCH /api/config/kirocrew` writes the list. The UI does not expand `~`,
  resolve, deduplicate, sort or probe a path: the loader below remains the only authority, and
  a path it declines is skipped there rather than rejected at the save;
- `extra_paths` is re-resolved by `reconfigure(cfg)` on a config write, running
  the SAME screening as construction (`_screen_extra_paths`) — expanduser, resolve,
  `is_sensitive_path` reject, existence check — and failing closed per entry, so a
  root added by hand to `config.json` can no more reach a credential directory than
  one present at boot. Each skipped entry logs a warning naming its position
  (`skills.extra_paths[1]`), never its value. An entry that cannot be resolved at
  all (an unknown `~user`, an embedded NUL) is skipped, never raised, so one bad
  entry cannot stop the loader; one that is not a directory (a missing folder, or a
  Windows network share that cannot be reached) is skipped the same way, and so is
  one whose stat fails (`EACCES`, `ESTALE`, `EIO`). A root on
  a slow or network mount blocks the resolve until the mount answers, so `kirocrew
  run` and the eval runner build the loader in a worker thread (it holds no asyncio
  primitives), and gateway start builds it there WITHOUT the configured roots (its
  config with `skills.extra_paths` emptied), then screens and adopts them in a
  tracked background task: neither the event loop nor the dashboard bind waits for
  the mount. A config reload that adopted while that screening ran is kept, not
  overwritten by it; one adopting as the boot adopts waits on the loader's
  `_roots_lock` and lands after it. A session started before the adoption lands
  keeps a startup skill index without those roots, as one started before the
  builtin sync keeps the skills on disk then.
  Edition-contributed roots are preserved and stay LAST (lowest
  precedence): they come from the platform context, not config, so a config write
  must not drop them. The discovery lists are retired, so the next listing reads the
  new roots' stored rows or walks them instead of serving the old set for the rest
  of the TTL;
- exactly **one** SEL audit event is emitted for the matched set (skipped
  entirely when nothing matched, the common case), not one per skill scanned.

A match injects the skill's **full body, by default and unchanged.** What is new
is a per-skill way out: `inject_on_trigger: false` in a skill's frontmatter
reduces its contribution to a single `[Relevant skills for this message]` line —
name, truncated description, `SKILL.md` path, containing dir — rendered by
`trigger_hint()`, and the agent reads the file if the skill applies, the same
affordance `## Available Skills` already directs it to. `split_triggered()`
partitions one match into bodies and pointers, so a mixed match emits both.

That opt-out applies only to unconfined installed and provider skills. A project skill
always goes through full-body injection even if its frontmatter says
`inject_on_trigger: false`, and the catalog reports that effective behavior. Otherwise
the pointer would invite the agent to reopen a mutable checkout path directly after the
descriptor-confined metadata read, letting a link swap bypass the confined reader.
`split_triggered()` therefore forces every row with a confinement root into the body
partition, and `trigger_hint()` independently refuses to render confined paths.

Why the knob is worth having: a body is 8k–34k chars, and word-overlap matching
pulls in large unrelated skills often enough that body price per match makes
`loaded_skill` the largest single block of assembled context — ~48% of it on a
measured instance. Per-session body dedup already removes the verbatim resends:
the first match in a provider session carries the full body, and a later match of
the same body (same sha256) in that session demotes to the pointer line, re-armed on
a new session, after Kiro Crew's own compaction, on an agent switch, and when the
body changes, and rolled back when the turn does not land (see
[context-management.md § Per-session body dedup](../../architecture/context-management.md#per-session-body-dedup)).
Opting a skill out reclaims its full size on every match, the first one included.

Why the default is nevertheless the expensive one: a pointer makes delivery
**voluntary**. A skill authored to be *obeyed* the moment its topic appears — a
mandatory pre-flight check, for instance — would be silently skipped by an agent
that declines to read it, and a silent miss has no signal to catch it. Defaulting
to pointer would make *forgetting* the field fail open, and failing open on a
mandate is worse than spending the bytes. Opting out is therefore an explicit
per-skill statement that the skill is an offer rather than a mandate, which only
its author can make. Absent or malformed, the field means inject.

The `false` value carries no new privilege surface: it can only reduce what a
skill delivers, and foreign-imported skills are refused for declaring `triggers`
at all (`_skill_package` in `onboarding_scan.py`), so an import cannot reach either path.

**Disabled-app skill gating.** When an app is disabled (`_disabled_app_names()`),
its bundled skills are withheld across all user-facing surfaces: trigger matching
(`get_triggered_skills`), per-turn index listing and search (`list_skills`,
`get_context`, `search_skills`), always-injected bodies (`get_always_skills`),
and explicit `$skill` token resolution (`resolve_dollar_skills`). An unreadable
app registry fails open so a transient read error never hides enabled skills.
A skill is the app's when its registration path says so (`skills/<app>/<skill>`,
or a flat link resolving into the app's tree) or, failing that, when its own
frontmatter names the app in `app:`. A builtin app's skill shipped in
`builtin_skills/` relies on the second form, because the builtin sync copies those
skills rather than linking them. A confined project skill's frontmatter is not
read for this.
Internal plumbing helpers (`load_skill`, `_served_key_by_realpath`,
`resolve_ledger_aliases`, `_resolve_path_and_root`) remain ungated so
reconciliation and pinned paths function without modification.

**Setting it from the dashboard.** `POST /api/skills/-/inject-on-trigger` (body
`{name, inject}`) edits that one frontmatter line server-side via
`SkillsLoader.set_inject_on_trigger()`, mirroring `set_pinned()` — atomic write,
caches invalidated so the next match sees the change rather than a stale parse.
`inject: true` REMOVES the key instead of writing `true`, because injecting is the
default and an absent key is the honest way to say "unchanged". It refuses any
skill whose file resolves **outside the loader's own skills dir**: `_resolve_path`
also reaches `skills.extra_paths` and the kiro-cli user/workspace dirs so the
listing can show those skills, but rewriting a `SKILL.md` Kiro Crew does not own —
possibly not even writable — is a side effect nobody asked for. Ownership is
checked before the write rather than left to the UI, which does gate on source but
does not stand between the endpoint and a direct caller. A skill with no
frontmatter block returns False
rather than silently succeeding, so the UI shows a failed toggle instead of a
no-op it reports as applied. The key it strips before rewriting is matched at
column 0 only: an indented `inject_on_trigger:` sits inside a block scalar (a
description that documents the flag, say), and deleting that line would rewrite
the skill's prose while changing a setting. Every outcome is SEL-audited, rejections included —
turning injection off changes what the agent is guaranteed to see, so "who made
this skill advisory, and when" has to be answerable.

`list_skills()` carries `inject_on_trigger`, `size_bytes` and `deliveries` so the
Skills page can show the cost behind the choice (cost = size × deliveries).
`deliveries` counts bodies that **reached a prompt**, not trigger matches: the
ledger records on delivery only, so a false-positive match, a pointer-only skill
and an undelivered match all count zero. Two consequences a surface must not
paper over — a skill already opted out **stops accruing**, so its figure is
historical and frozen (the Skills page says so in the cost line rather than
showing a number that silently stopped moving), and the field measures what was
SPENT, never how often the skill was relevant. `deliveries` is `None` when
untracked, which is NOT zero — an entry can also age out of the 30-day window.
Consumers must also join against live skill keys: the ledger retains keys for
skills that have since moved or been removed, and ranking naively by them puts a
nonexistent skill first.

`last_used_at` rides beside it: the unix time of the latest delivery, or `None`
when `deliveries` is `None`. The ledger drops an entry whose time is not finite
(`NaN`, `Infinity`) when it loads its file, because no TTL can expire it, so no
consumer sees one and the next flush writes the file without it.
The Skills list prints both on each row (`12× · 2d ago`, with the exact time in
the row's tooltip) and can sort by either (Most used, Recently used); its default
keeps the listing's own order. Neither is a rolling window: hits accumulate while
a skill stays in use. The 30-day TTL applies when the ledger loads its file at
gateway start, so a running gateway keeps counting a key that has been idle for
longer.

`created_at` is the unix time parsed from the SKILL.md frontmatter's
`created_at` (auto skills record it when they are written), or `None` when the
field is absent or unparseable. It never falls back to the file's mtime, which
an edit, copy or restore moves. The list's Newest first sort orders by it, and
orders the Pending review queue by each candidate's `.meta.json` `created_at`;
undated rows keep the listing's own order after the dated ones.

It also carries `owned` — whether the `SKILL.md` sits under the directory
Kiro Crew owns. A skill reached through `skills.extra_paths` still reports
`source: kirocrew`, so source alone cannot gate the toggle; the UI hides the
control when `owned` is `false` instead of offering one the writer always
refuses. The listing's check is deliberately syscall-free (a path comparison, no
`resolve()`), because `list_skills()` also feeds the session-start skill index on
the event loop; the authoritative resolved check stays at the write boundary in
`set_inject_on_trigger`. A path differing only by a symlink therefore reads as
owned in the listing and is still refused on write — the failure mode is a toggle
that reports an error, never a foreign file being rewritten. For the same reason
`size_bytes` reuses the stat the frontmatter cache already needed for an unconfined
skill's mtime, so those rows still cost one stat. A confined project row never stats
its cached path: a checkout can replace that name with a Windows UNC link after
enumeration, and a stat would initiate the outbound connection before confinement ran.
Its size and content-digest cache token instead come from bytes admitted by the
descriptor-pinned no-link reader.

The dashboard's structured skill editor owns five frontmatter fields (`name`,
`description`, `always`, `triggers`, `tags`) and must leave every other byte of the
block alone. It does that by parsing the block with a real YAML parser (the `yaml`
package, `parseDocument`), replacing the **source range** of each field it owns, and
copying every other byte through unchanged.

Two properties of that design are load-bearing:

- **The parser decides structure, not a line matcher.** What counts as a key, as a
  continuation of a value, or as a comment comes from the YAML grammar. A line
  matcher cannot be finished: each accepted continuation shape reveals another
  valid one (indented lines → block scalars → indented keys → blank lines →
  indentless `- item` entries), and a top-level line that is not a recognized
  `key:` and follows a modelled key is still left over. A line-based walk can only
  attach such a line to the preceding key, so re-emitting that key from form state
  would destroy it: a `# comment`, a quoted `"my.key"`, or a dotted key would vanish
  during an unrelated edit. Source ranges have no such gap — those lines are not
  inside any modelled key's range, so they are copied where they stand.
- **Untouched bytes are COPIED, never re-serialized.** `Document.toString()`
  normalizes: an indentless list comes back indented, a folded `>` scalar comes
  back re-folded. Both are byte changes to a field the form does not own. Splicing
  ranges is what makes the invariant exact rather than approximate. A field the
  form DOES own is copied too when its value was not edited, so its original
  quoting, block-scalar style and inline comment survive as well.

A block the parser does not fully accept — a duplicate key, a tab used as
indentation, an unclosed quote, a non-mapping or flow-mapping root — is **not
spliced at all**, and neither is a block using **anchors or aliases**: a managed
field can carry the anchor an unmodelled field aliases, so re-rendering it would
drop the anchor and leave the alias dangling in a file that no longer parses. The
same applies to any mapping layout whose **top-level keys are not at column 0** —
an explicit key (`? name` then `: value`) puts a marker before the key that
replacing the key's own range would leave behind, and a root-indented mapping would
receive an appended field at a different indentation from its siblings, which is a
YAML error rather than a cosmetic difference. One column check covers both.

A block is also refused when any **managed field shares its line with a comment**.
Four review rounds each found a different way that weaving a new value into such a
line goes wrong (an inline comment lost on drop, a block-scalar header comment lost
on replace and on drop, a trailing comment absorbed into the value once an edit made
it multi-line), and the last of those fixes emitted `description: |- # note`, a form
the BACKEND reader takes as literal text while discarding the content. Every
arrangement of value and comment on one line is its own case, which is the same
unfinishable enumeration this design exists to replace, so the splice declines and
the block is edited raw. A comment on the line ABOVE a key is `commentBefore`, which
the splice never touches, so it does not trigger the refusal.

One refusal is detected in the SOURCE rather than the AST: a YAML document-end marker
(`...` at column 0). The parser drops it, and anything after it belongs to a second
document `parseDocument` never returns, so no AST rule can see it -- while an append,
the path a MISSING managed field takes, would land after the marker where the reader
never looks. Teaching the splice to insert before it would mean re-deriving a position
from a construct the AST does not carry, which is the line arithmetic this design
removes, so the block is edited raw instead.

One more refusal comes from the FORM's own representation rather than from YAML:
`triggers` and `tags` are a single-line input holding a comma-separated list, and YAML
gives that field two legitimate shapes. The requirement is the same for both -- come back
unchanged from what that input can carry -- but it lands differently on each. As a
SCALAR (the `alpha, beta` form the editor itself writes) only a carriage return or
newline is fatal: the input cannot hold one, so the browser strips it and a block-literal
list merges into a single entry; commas there are the field's own separator and
round-trip by design. As a SEQUENCE, read joins the items with `', '` and save splits on
`,`, trims each piece and drops the empties, so an item must additionally be a non-empty
string scalar, equal to its own trimmed text, and free of commas. Anything else is edited
raw. The rule DEFAULTS TO DENY, which is its substance rather than a detail: five earlier
versions were "allow unless a problem is recognised" and each shipped a hole where an
unrecognised node kind fell through -- non-scalar items, empty items, multiline items,
multiline scalars, then a mapping value. The kinds this field can represent are exactly
three (absent, a single-line scalar, a sequence of single-line scalars), so those are
named and everything else is refused, including node kinds a future YAML version adds.
Note that a FOLDED value is fine either
way: folding turns its breaks into spaces, so it is genuinely single-line.

**The reader has the mirror of that rule.** Reading frontmatter with a real YAML parser
is what lets the frontend and the backend DISAGREE about what a file already means:
`description: "first\nsecond"` is one newline to the parser and the two characters
backslash-n to `SKILL_LOADER`, which never unescapes. Main could not diverge this way,
because it read with the same line dialect it wrote with. So a managed scalar whose
backend reading differs from its YAML decoding is not spliceable at all -- adopting one
reading and saving it would silently redefine the file for the code that loads skills.
The comparison skips fields carrying a comment on their line (the comment rule's case,
and the backend does not strip a trailing comment). Block scalars are NOT skipped, and
the history of that decision is worth keeping: three attempts to decide agreement from
the INDICATOR were each wrong -- the reader's six resolvable indicators, then the four
that survive chomping, then the discovery that its fold ends in `.strip()`, which removes
LEADING whitespace as well, something no YAML chomping mode does. So `always: |-` with a
blank first line reads `true` on the backend and newline-then-true in the parser, and
nothing about `|-` says so. Agreement depends on the CONTENT.

The rule therefore SIMULATES rather than predicts. For a bare LITERAL indicator the
reader's fold is short enough to reproduce faithfully (drop trailing blank lines, dedent
by the first non-blank line's indent, join, strip), so the two readings are compared like
any single-line value and the field stays editable when they match. A FOLDED (`>`) form or
an explicit indicator is refused outright: the folding rules for `>` are intricate, and
reproducing them to compare is the cross-language coupling this design exists to avoid.
That refusal narrows what the structured editor accepts relative to the first version of
this change, which could splice a folded value; the trade is a capability for a guarantee. This is the READ direction only: a boundary-quoted value TYPED into the
form is still written, as a block literal, because there the author's intent is
unambiguous.

**The writer is bound by the reader's dialect, not by YAML.** `SKILL_LOADER` removes
one matched level of wrapping quotes (collapsing a single-quoted scalar's `''`) and
resolves bare `|` / `>` block scalars, and does nothing else -- no backslash
unescaping, no explicit indentation indicators. So a managed value is only ever
emitted in a form that dialect decodes: a plain or quoted scalar with no backslash
escape, or a bare block scalar. A value whose OWN TEXT begins or ends with a quote
character also goes to a block scalar. The reader would survive most of those
inline -- it removes exactly the one wrapping level the YAML writer would add -- but
the block literal is the one representation with no quoting subtleties on either
side, so the route is kept as a guarantee rather than a necessity. That rule tests
the value, not the rendered line -- a correctly wrapper-quoted scalar begins and
ends with a quote by construction, and routing those to a block scalar costs a
value its leading whitespace for nothing. A value whose first line begins with
whitespace would
force YAML to emit `|2-`, which the reader would take as the literal value, so the
leading whitespace is dropped instead -- the same bounded loss the previous
line-based assembler had, preferred over losing the whole value.
`parseSkillContent` returns such a block with `raw` set, which opens the raw editor
with the real file text and surfaces the parser's own message where there is one;
the structured form would otherwise have to guess where its fields live in bytes it
could not parse, and a wrong guess rewrites the file. Reading is deliberately more
tolerant than writing: `parseFrontmatter` renders whatever pairs it can from a
malformed block, because a meta strip cannot corrupt anything.

Two ordering rules inside the splice are load-bearing, and both were review
findings rather than foresight:

- **The unchanged check runs before the drop branch.** A managed field whose value
  is legitimately empty in the file (`tags: []`, a bare `triggers:`,
  `always: false`) renders as "absent", so consulting the writer first deleted a
  line the user never edited. `always` also needs its own comparison, because the
  form models it as a boolean: a file saying `false` and a file omitting the key
  are the same form state, and comparing rendered text would read the former as an
  edit.
- **A block value's source range ends past its terminating newline**, unlike a
  plain scalar's or a flow collection's. The end is normalized before use, or
  rewriting a multiline field concatenates the following key onto the new value and
  dropping one deletes the following line. Appending a field likewise inserts
  before any trailing whitespace, so a blank line before the closing fence
  survives.

The invariant to preserve when touching this code: editing a modelled field leaves
every unmodelled field byte-identical.

The auto-skill (`auto/*`) write paths rebuild frontmatter from the generator's
template rather than editing it, so each lifecycle key they must not lose is
carried forward explicitly from the LIVE skill: `version` (dropping it makes the
next approval overwrite an existing `.versions/` snapshot), `pinned` (dropping it
removes the archival exemption), and `inject_on_trigger` (dropping it restores
full-body injection on a skill the user made pointer-only). This applies to both
`update_auto_skill` (auto-refine) and `approve_pending_update_checked` — a candidate never
declares any of the three, so live is authoritative. A new per-skill frontmatter
setting that the runtime reads must be added to that carry list, or an unrelated
approval will silently undo it.

Unchanged: `always: true` pinned skills (skipped by the matcher entirely) and the
explicit `$skillname` token. `skills.max_triggered` defaults to 0 (disabled): the
trigger matcher does not fire in stock config, so the agent relies only on the
index, `$skillname`, and `skill_search`. Set to a positive integer to re-enable. The
pointer block is attributed as `skill_hint` in the per-turn context breakdown, so
it is never folded into whatever precedes it.

**Why a per-skill opt-out as well as per-session dedup.** Dedup saves only the
repeats within one session; the opt-out also saves the first send, for a skill
whose author declares it an offer rather than a mandate. The two are orthogonal,
and confined project skills take neither (they always get the full body).

**What `_record_use` counts.** Actual body delivery — the call sits in the body-delivery loop of `ContextBuilder.build_message` (`context_assembly/turn_message.py`), after `load_skill` confirms the content and the body is appended to the prompt. Only skills whose body is actually injected earn a hit; pointer-only skills (`inject_on_trigger: false`) and undelivered false positives contribute nothing to the ranking. Three recorders feed it: trigger body delivery (inactive in stock config, where `max_triggered` defaults to 0), `$skillname` resolution in `resolve_dollar_skills` (an intentional user action), and a completed direct read of a skill's `SKILL.md` through a tool (`skill_runtime/read_credit.credit_skill_reads`, credited only after the read completes, so a denied or failed call leaves no delivery). This ensures the lazy-load hotness ledger ranks by actual utility to the agent, not by how often the word-overlap matcher fires on common words.

**Context Budget endpoint.** `GET /api/skills/-/budget` returns the 30-day
per-skill injection cost with alias folding across renamed/aliased ledger keys.
Response shape: `{window_days, total_chars, rows: [{key, name, description,
origin, size_bytes, deliveries, chars, inject_on_trigger, always, owned, source,
idle_days, folded_from?}]}`. `description` is the `SKILL.md` frontmatter
description (`""` when absent), redacted like `name`, so a row says what the skill
is. `origin` is `"user"` when the loader's `_is_user_authored` says so, `"app"`
when the rest resolves into `<data home>/apps` (an installed app registered it),
and `"builtin"` otherwise; the row shows it as a Yours / App / Built-in tag.
`deliveries` is `null` when untracked (no ledger entry),
distinct from `0` (entry exists but zero hits). `chars = size_bytes *
(deliveries ?? 0)`. `folded_from` lists alias ledger keys whose `SKILL.md`
resolves (via symlink) to the same real file as the canonical key; their hits are
summed into `deliveries`. Unresolvable ledger keys (orphaned after relocation)
are dropped, not guessed. `idle_days` is days since last delivery, `null` when
untracked. `total_chars` equals the sum of all row `chars`. The fold logic lives
in a dedicated handler (`skill_budget.py`), NOT in `list_skills()`, because it
requires per-ledger-key path resolution and `list_skills()` must remain O(skills)
on the event loop. The endpoint offloads all blocking work to `discovery_executor`
(same pattern as `GET /api/skills`). The alias map (`resolve_ledger_aliases`, owned
by `skill_runtime/read_credit.py`) is deliberately NOT cached: it depends on what each
served path currently resolves to, so a key-set cache would serve stale folds after an
alias was deleted or a symlink retargeted. Repeat calls avoid a re-walk only through
`_iter()`'s own TTL; each call still resolves every served file and ledger key.

**CRUD operations** (via `SkillsLoader`):
- `create_skill(name, content)` — creates `{name}/SKILL.md`, supports nested paths
- `update_skill(name, content)` — REPLACES the SKILL.md inode via `atomic_write()`
  rather than writing through the existing one, so the document survives a write
  that fails part-way. A hardlink to the old inode, or a handle already open on
  it, therefore keeps seeing the pre-update bytes.
  **What the replacement does NOT reproduce**, stated because an inode-replacing
  write is where these get lost silently and the same limits apply to the steering
  and `/api/file-write` update surfaces that adopted `atomic_write` first:
  - **Ownership.** The fresh inode belongs to the gateway's own uid/gid. An
    unprivileged writer cannot give a file away (`chown` to another user needs
    `CAP_CHOWN`), so a *cross-owned* SKILL.md that the gateway can write changes
    owner on save. Permission bits and the POSIX ACL (on macOS, the extended ACL)
    are carried, so the effective grant does not widen (the previous owner loses
    access rather than a new principal gaining it), but the change is real and
    irreversible by this process.
  - **A Windows DACL is carried, not lost.** The xattr carry is POSIX only
    (`ACCESS_CONTROL_XATTRS_SUPPORTED` is False on Windows) and the extended ACL
    carry (`macos_acl.copy_extended_acl`) is macOS only, so all three surfaces
    also pass `atomic_write(preserve_windows_dacl=True)`. On Windows that reads the
    replaced file's own DACL by name before staging
    (`windows_acl.read_carried_dacl`) and copies it exactly onto the temp before any
    content (`windows_acl.apply_carried_dacl`, `SetFileSecurityW`): every entry,
    inherited ones included, and the protected bit stay as they were. The copy is
    exact rather than recomputed from the folder because a file moved in from a
    narrower folder keeps that folder's inherited entries, and a recompute would
    widen it. A read or apply failure refuses the save and leaves the original
    untouched.
    Directory upload (`/api/directory-upload`) is not one of these surfaces: it is
    create-only, so it never replaces a file. It creates the file through
    `pinned_fs.write_new_file_pinned` (an `O_EXCL` create under the pinned
    directory, with an identity-checked rollback), and an existing name answers
    409 `name_collision`. The bytes are written under the final name, so a reader
    can see a partially written file while the upload runs, and a failed write
    removes it (see [learn-cron-dashboard.md](learn-cron-dashboard.md)).
- `delete_skill(name)` — removes entire skill directory; a directory with no
  `SKILL.md` entry of its own (a folder of nested skills such as `auto`) is not a skill
  and is refused (`False`, so the DELETE route answers 404 as GET does). A delete
  removes exactly the skill it names: a skill with other skills installed under it
  (`utils` holding `utils/tree`: a real folder whose `SKILL.md` is not a folder;
  dot-named and vendored folders do not count, and a link or junction is neither
  counted nor searched, as the rmtree only unlinks it and leaves its target in
  place; the linked child's catalog key can leave the listing, its target listed
  under its own key afterwards and an app link back at the next reconcile) raises `SkillHasNestedSkills` and removes nothing, and the DELETE
  route answers 409 `skill_has_nested_skills` with the `nested` keys, whose message
  the Skills tab's delete banner shows. A folder under it the scan cannot read
  raises its `OSError` before anything is removed. The family goes by deleting the
  nested skills first, each by its own name; a nested skill whose name the route
  refuses (`utils/v1..v2`) still counts, and the message says to remove it on
  disk. The removal is
  `platform_compat.rmtree_force`, so a read-only entry inside the skill (a Windows
  read-only file, a POSIX `0555` directory) does not keep it, and a folder that still
  stays raises `OSError` naming what is left: a delete never returns `True` over a
  folder still on disk. `rmtree_force` goes on past an entry that stays. On the by-name
  floor (Windows) that is a file another process holds open, which a retry gets past
  once the holder lets go, so the other entries (subfolders, then top-level files) go
  before `SKILL.md`: such a delete fails with `SKILL.md` in place, the skill stays
  listed and a retry reaches it. A top-level link that stays, or the folder's own
  removal refused, can still leave the folder without its `SKILL.md`. POSIX unlinks an
  open or read-only file, so the pinned branch keeps the single removal, rooted at the
  skill folder as before; an entry that stays there (a folder this user may not list,
  one another user owns, a file held open on a network filesystem) can leave the folder
  without its `SKILL.md`.
- All three address the leaf relative to a descriptor pinning the parent chain
  (`pinned_fs`) where the platform has the descriptor-relative syscalls, so an
  ancestor swapped for a link after resolution cannot redirect the write. Windows
  keeps the by-name floor. `_DIR_FD_SUPPORTED` names exactly the extra
  descriptor-relative calls these branches issue — `os.mkdir` (create, under the
  parent descriptor `create_skill` already walked), `os.unlink` (update, via
  `atomic_write`'s staging cleanup) and `os.stat` (delete, via `stat_at`) — on top of
  `pinned_fs.supports_pinned_walk()`. `os.rename` and `os.rmdir` are probed for create's
  rollback, not for delete: delete's removal is a by-name `rmtree_force`, so a
  directory renamed onto the skill's name after the pinned checks is removed in its
  place. `update_skill` additionally requires
  `atomic_write.pinned_parent_replace_supported()` (the descriptor-relative
  rename) and takes the by-name floor without it, because `atomic_write` refuses a
  `parent_dir_fd` it cannot publish through rather than quietly writing by name.
- Once the skill directory is pinned, `SKILL.md` is never addressed by name again —
  including the metadata read. `_write_skill_md` passes the descriptor as
  `open_access_control_source(skill_file, dir_fd=…)`, so the mode and the ACL come
  from the inode inside the pinned directory. A by-name open there would let a
  directory replaced at the skill's name supply both while the rename published
  into the pinned original, handing the real skill back with permissions chosen by
  whoever did the replacing.
- `create_skill` resolves the parent chain **once** and addresses everything below it
  through that one descriptor — the leaf directory (`os.mkdir(name, dir_fd=)`), its
  `SKILL.md`, and the rollback that removes both. It deliberately does NOT route the
  leaf through `pinned_fs.create_and_open_dir_pinned`: that helper resolves
  `skill_dir.parent` with its own `realpath` and pins it again, which is a second
  chance for an ancestor swapped since the first resolution to be followed, and which
  would leave the create and the rollback addressing two different directories — the
  skill landing outside the skills root while the rollback reports an identity mismatch
  on an unrelated one. The helper's other two jobs are reproduced at the call site: a
  name that already exists is refused because `os.mkdir` under the pinned parent raises
  `FileExistsError` — the exclusivity is the syscall's, not a flag on a helper — and a
  link or non-directory at the leaf becomes a refusal rather than a raw errno.
- These paths use `open_dir_pinned`, not `pin_parent`, because `self._dir / name` is
  a lexical join nothing canonicalized — so that walk's own `realpath` is the first
  resolution of the chain, not a second one. `pin_parent` is for a caller that
  already holds a `realpath`ed path (the steering and file-write update surfaces);
  used here it would refuse the ordinary symlinks that legitimately sit above the
  skills root, a symlinked `$HOME` being the common one.
- `create_skill` lands `SKILL.md` at the **umask default on both branches**: the
  pinned `O_CREAT` passes `0o666` precisely because that is what the by-name floor's
  `write_text` produces, so the pin changes no permission default and the two
  branches cannot diverge per platform. It is also the mode `handlers/prompts_authoring.py`'s own
  pinned `O_EXCL` create of user content passes, through the same `pinned_fs` walk.
  A tighter default for user-authored skill bodies is a policy change that has to
  cover both branches and both platforms, so it does not ride this migration.
  The skill DIRECTORY does land at `0o700` on the pinned branch against the floor's
  umask default: the mode is passed at the call site, on `create_skill`'s own
  `os.mkdir`, and it is the same `0o700` `pinned_fs.create_and_open_dir_pinned` gives
  every caller, so the two cannot diverge if a later surface does borrow the helper.
  It is strictly tighter than the floor. `update_skill` preserves the target's
  existing bits either way.
- `update_skill` / `delete_skill` return `False` for a REFUSED target as well as a
  missing one — a parent that cannot be pinned, or an access-control source that
  cannot be opened `O_NOFOLLOW` — which the dashboard reports as its existing 404.
  Callers must not read `False` as "the name does not exist".
- `create_skill`'s `exists()` guard is a by-name check with a window after it, and
  **both branches refuse a rival that wins that window** rather than writing through
  it — the pinned branch because `os.mkdir` under the pinned parent raises
  `FileExistsError`, the by-name floor via `mkdir(parents=True, exist_ok=False)`.
  Both refusals are `mkdir(2)`'s own, which cannot succeed on a name that already
  exists; neither depends on a flag a helper happens to offer. Without the second, two
  concurrent creates on a platform without `openat` would both `write_text` the same
  `SKILL.md` and both report success, losing one submitted body and never producing
  the documented 409.
- `create_skill` is **all-or-nothing**: a failure mid-body (a short write, ENOSPC, an
  interrupt) rolls back the `SKILL.md` *and* the directory the call created, both
  through descriptors, and **both halves verify identity** because both address a NAME
  under a descriptor. The leaf is `pinned_fs.write_new_file_pinned(dir_fd, "SKILL.md",
  data, mode=0o666)` — the ONE pinned create-if-absent transaction, shared with the
  steering create and the prompt create's by-name fallback, so the `O_EXCL` open, the
  in-guard identity probe, the write loop, the in-guard close and the rollback below are
  spelled once rather than per surface; `create_skill` keeps only its own taxonomy
  (`FileExistsError` on the directory → `False` → 409) and the directory half. The leaf
  rolls back via `pinned_fs.unlink_verified`, which stats through the
  directory's own fd and unlinks only if the inode is still the one the create made, and
  the directory via `pinned_fs.remove_dir_verified`, which stages it aside under the
  pinned parent and re-checks `(st_dev, st_ino)` before removing it. A rival that
  replaced either name inside the failure window therefore keeps its own object, and the
  rollback removes this object or nothing — a bare `unlink`/`rmdir` would delete whatever
  answers to the name, turning a cleanup arm into a data loss.
  Capturing those identities is itself a syscall that can fail (EIO/ESTALE on a network
  filesystem), so **both `os.fstat` probes sit inside the guarded region**: a failure to
  capture is rolled back like any other rather than escaping with a half-made skill that
  answers every retry with 409. The leaf's identity is then asked for **once more through
  the descriptor the call still holds**, because that descriptor is what the close at the
  end of the guarded region takes away and an EIO on a network filesystem is usually
  transient; the re-probe addresses a descriptor rather than a name, so it can never
  answer with another object. **No unlink runs without an identity.** With both probes
  failed the leaf name STAYS: removing it would be removing whatever answers to that
  name, and that is a file this code has never read. The cost is bounded — the identity
  probe precedes the first `os.write`, so a rollback with no identity is one where nothing
  was written, and what is left is a skill with an EMPTY body rather than a truncated one.
  It is listed, and both `update_skill` and `delete_skill` reach it, so the recovery is a
  save rather than a shell. (`remove_dir_verified`'s `rmdir` refuses the now non-empty
  directory and puts the name back, which is what keeps it findable.) Without the
  rollback a half-made skill is permanent rather than untidy: the leftover directory
  makes the `exists()` guard answer False forever, so every retry is a 409 over a
  truncated body `list_skills()` still serves. A rollback that cannot finish is logged
  (with the staging name when one was left) and never masks the original error.
  One arm is deliberately outside that rule, and it is an `os.rmdir` rather than an
  `unlink`: where the DIRECTORY's own `os.fstat` failed there is no identity to verify
  and the `rmdir` under the pinned parent runs anyway. `rmdir(2)` cannot remove a file
  and refuses a non-empty directory, so the most it can destroy is a rival's EMPTY
  directory, while skipping it would strand this call's own directory behind a
  permanent 409 — the harm the whole arm exists to prevent. That bound is what makes
  it the one place the pinned branch removes a name unverified.
  The by-name branch (no directory descriptors, e.g. Windows) and `create_auto_skill`
  share `authoring._write_new_skill_md`: an exclusive `open("x")` whose failure removes
  `SKILL.md` through `pinned_fs.unlink_verified_by_name` (only while it holds the inode
  the open created) and then `rmdir`s by name the directory the call made, under the same
  `rmdir(2)` bound (only while empty), never a parent, before re-raising the original
  error, so the name can be created again.
- Path traversal protection: `_safe_name()` rejects `..` and `\` (allows `/` for nesting)

**Foreign-agent import:** only user-authored skills are eligible. Imported
skills are isolated under the `imported/<source>/...` namespace so they cannot
replace built-in, project, existing user, or auto-generated skills. Discovery
and copy are symlink-safe: symlinked skill roots/files, path traversal, and any
resolved path outside the declared source skill root are rejected and reported.
On Windows, reparse points (including directory junctions) are link-like for
both source traversal and destination ancestry checks and are rejected by the
same boundary.

Claude includes global skills and `<workspace>/.claude/skills`; a lineage source
uses workspaces resolved from both `workspace_dir` and `project_dir` pointer files
and scans `<workspace>/skills`, while the source root's own `skills` tree remains
excluded because its user-authored provenance is not reliable. Re-import
deduplicates through provenance instead of overwriting the destination. A package with
`always: true` or `triggers` frontmatter is rejected so imported content cannot
gain automatic prompt activation.

OpenClaw scans only documented workspace provenance: explicit
`OPENCLAW_WORKSPACE_DIR`, `agents.entries.<agentId>.workspace`,
`agents.defaults.workspace/<agentId>`, the profile workspace under
`~/.openclaw/workspace-<profile>`, and documented state/agent defaults. From
those roots only `MEMORY.md`, `memory/*.md`, and `skills` are eligible;
instruction, identity, and persona files remain excluded. Hermes subtracts
bundled names from `.bundled_manifest` and hub-installed names/install paths
from `.hub/lock.json`; `.archive`, `.hub`, dependency, and cache trees are
pruned before the file budget, leaving only active local packages selectable.
Accepted packages retain their ordinary assets. Every regular UTF-8 text asset
in a complete, package-bounded traversal is screened in full for credentials,
inside URLs too; clean assets are copied byte-for-byte, including leading
and trailing whitespace. No per-asset preview truncation is used for either the
security decision or the copied content.

**Dashboard endpoints**: GET/POST `/api/skills`, GET/PUT/DELETE `/api/skills/{name:.+}`. POST sanitizes name to lowercase + hyphens + slashes. The mutating verbs (POST, PUT, DELETE) are owner-only and SEL-audited — app tokens and non-owner subjects get a 403 before any write — and the same owner gate fronts pending approve/dismiss/dismiss-all, pin, and inject-on-trigger, so every mutating skill endpoint in `prompts.py` refuses non-owner callers (the discover-module install endpoint carries its own internal-secret refusal instead; see learn-cron-dashboard.md's Skills CRUD entry). The two open-standard territories are read-only through this endpoint (`READONLY_SKILL_KEY_PREFIXES` in `handlers/prompts_skill_edits.py`): PUT or DELETE on a `kiro-user/` or `kiro-workspace/` key answers 405 with `Allow: GET` and `code: readonly_skill_prefix`, and a POST whose *sanitized* name lands in either territory answers 400 with `code: reserved_skill_prefix`. A PUT or POST whose `content` is not a string answers 400 with `code: invalid_field_type` before any write. GET `/api/skills/{name}` returns `hash`, the sha256 of the returned SKILL.md text, and PUT takes it back as `base_hash`, using the prompts PUT's `base_hash` / `content_conflict` names, though here the base is optional and the PUT response carries no hash: a PUT without it writes unconditionally, a malformed one (not 64 lowercase hex) answers 400 `code: base_hash_required`, and when the file on disk differs from the base (an agent rewrote it, which sends the dashboard no push) the write is refused with 409 `code: content_conflict` (SEL-audited as rejected, reason `content_conflict`). A `base_hash` against a file the loader cannot read or refuses is not written and answers the ordinary 404. On all three verbs, a name nobody installed or the loader refuses (a rooted path, `.`, `..`) answers 404 `code: skill_not_found`, and so do the `/-/tree` and `/-/file` browse endpoints when no skill root resolves for the name. The compare and the write run together under one process-wide lock rather than through `verified_replace_file_nolink`: GET hashes the decoded text `load_skill` serves (BOM stripped, CRLF folded) while that primitive hashes raw bytes, and `update_skill` carries the skills root's pinned-directory, cache and hardlink handling; a successful PUT returns `{"ok": true}` with no hash, so the next edit base comes from a GET. On a conflict the Skills tab re-reads the file, shows its current text beside the kept draft and lets the user discard the draft or replace the file; the editor also re-reads SKILL.md when it opens rather than seeding from its page-lifetime cache. POST also bounds the sanitized name's length against `MAX_PROMPT_NAME_BYTES` and answers 400 with `code: name_too_long` before any write, measured on the whole name so that one bound covers a component past the filesystem cap, a joined path past `PATH_MAX`, and a nesting depth that would make `create_skill`'s `mkdir(parents=True)` recurse per level. Those keys resolve per-machine / per-session on read (`_resolve_skill_root`) while `create/update/delete_skill` join the key onto the core skills root, so a write would edit a different file than the reader was shown; GET is unaffected. GET `/api/skills` discovery (kirocrew `list_skills()` os.walk + frontmatter, `list_kiro_skills`, and the skill→agent annotation) is fully offloaded to the dedicated `discovery_executor` pool (`executors.py`) via `collect_skills_blocking`, so it never stalls the event loop past the loop-stall watchdog on large catalogs. The annotation is O(agents) — `annotate_skills_with_agents` parses the agent JSONs and pre-expands each agent's `skill://` globs once, then matches every skill against that in-memory set. Each distinct glob is canonicalised once per request: a prefix already spelled canonically skips the sensitive-path gate (POSIX), and any other prefix, every prefix on Windows, is judged by `validate_file_path(..., canonical_gate=True)`, which off the event loop answers inline with no `mc-pathres` submission, so the annotation does not cost one resolver round trip per glob. It takes the request's `project_dir` and resolves a workspace-relative glob (`skill://.kiro/skills/*`) against it — the cwd kiro-cli is launched in — so a `kiro-workspace` row is credited to a user-dir agent that declares the relative glob, as the runtime's `session_skill_globs` does. The discovery pool is deliberately separate from the reaper-critical `maintenance_executor` so browser-triggered scans can't starve the orphan sweep. When `?agent=<name>` names an agent whose `skill://` globs are non-empty (the filter is actually applied), the response is the envelope `{"skills": [...], "agent_scoped": true, "agent": <name>}` instead of the bare array; every unscoped path keeps the bare-array shape (see the fuller rationale in learn-cron-dashboard.md's Skills CRUD entry).

**Skill browse containment** (`_resolve_skill_root` in `handlers/_shared_skill_roots.py`, `read_skill_file` in `handlers/_shared_skill_catalog.py`): the tree (`/api/skills/{name}/-/tree`) and file (`/api/skills/{name}/-/file`) endpoints serve any directory the resolver returns, so the resolver is the containment boundary. A candidate's *parent* must resolve at or under its own root (that is what rejects a symlinked intermediate directory), and so must the RESOLVED candidate itself — with two exceptions, both in `_leaf_is_contained`: `LEAF_SYMLINK_PREFIX` = `kiro-user/`, where an edition may install `~/.kiro/skills/<name>` as a link into its own tree; and a leaf whose resolved target is a directory an app DECLARES as a skill, because `apps.bridges._register_skills` symlinks each declared skill into the kirocrew skills root (flat AND `skills/<app>/` namespaced) with the target in the app's own tree — without that the browse side would be stricter than the loader and list skills in `GET /api/skills` that 404 when opened. The admissible set is the manifest's own `skills` entries, read through `bridges._registration_source` (the immutable package copy for a shipped builtin), NOT the app's root: an app tree also holds that app's data, tokens and rendered configs, and a link planted at `<root>/x -> <app>/data` must not serve them. The `package/` branch returns before that shared block, so it applies the same containment itself against the resolved `_edition_package_roots()` set — an edition packager can plant an escaping link in its own root like any other, and `package/` carries no allowance. Checking the parent alone for every prefix was a whole-filesystem read primitive: `<project>/.kiro/skills/x -> /etc` resolved to `/etc` and the endpoints enumerated up to `SKILL_TREE_MAX_ENTRIES` names and returned up to `SKILL_FILE_MAX_BYTES` per file from it, and `is_sensitive_path` is no backstop there (it is a `$HOME`-anchored credential denylist, not a containment check). A deliberate cross-checkout leaf link (`<project>/.kiro/skills/x -> ~/dotfiles/skills/x`) is indistinguishable from the exfiltration shape and is refused with it; the sanctioned way to browse a skill tree that lives elsewhere is `skills.extra_paths`, which makes that location a root of its own. `enumerate_skill_catalog`/`_collect_skills_under` carry the same per-prefix policy, because a key enumeration offers must be one the resolver accepts. File bytes then come from `hooks.safe_read_file_bytes_nolink(within_root=…)`, so containment holds on the opened descriptor rather than on a path resolved earlier: re-opening by name left a check-to-use window (an ancestor swapped for a symlink after the check) and no hardlink guard — `resolve()` does not follow a hardlink, so a link to a file outside the root passed the path check and was served. The root is passed as `within_root_is_canonical=True`, because it is already resolved: re-`realpath`ing it at read time would let the skill directory replaced by a link redefine the root it is being contained to. `list_skill_tree` walks by name, so a root replaced after admission is enumerated as whatever its name then denotes — filenames only, and the same exposure the rest of the by-name filesystem surface carries; holding the root across a traversal needs the walk itself to be descriptor-relative, which is a separate change. Every descriptor-level refusal answers one message (`access denied`, 403) rather than naming which guard fired. Refusals are already SEL-audited by the endpoints (`api_skill_tree` / `api_skill_file` outcomes), and the read is NOT trust-gated by design — reading a `SKILL.md` is how an operator decides whether to grant project-skill trust. A name the filesystem refuses for its length (`ENAMETOOLONG` from the resolver's `is_dir()`, or the Windows too-long codes) answers both endpoints with the same coded 400 `name_too_long` as `GET/PUT/DELETE /api/skills/{name}`, through `prompts_paths._is_path_too_long_error`, and is audited as `outcome=rejected`; every other `OSError` is unchanged. From Python 3.14 that `is_dir()` reports such a name absent instead of raising, so both endpoints answer 404 `skill_not_found` there and `GET/PUT/DELETE /api/skills/{name}` answers 404 (`docs/decisions/2026-12-01-a-skill-name-too-long-for-the-filesystem-is-a-404-where-python-reports-it-absent.md`).

**Pending-review endpoints** (`dashboard/routes/skills.py` → `handlers/prompts_skill_pending.py`): GET `/api/skills/-/pending` (list), GET `/api/skills/-/pending/{slug}` (detail), POST `/api/skills/-/pending/{slug}/approve`, POST `/api/skills/-/pending/{slug}/dismiss`, POST `/api/skills/-/pending/-/dismiss-all`. The detail answer carries `content_sha256`, a sha256 over one pinned read of the candidate (`SKILL.md`, its metadata and every script); for an update candidate the preview diff is built from that same read. Approve REQUIRES a JSON body `{"content_sha256": "<that value>"}`. Under the skill write lock, `approve_pending_as_read` takes the slug claim lock, refuses a queued tree whose layout fails `_candidate_layout_ok`, hashes one pinned read of it and compares that with the sent value, then writes a fresh private copy (`mkdtemp`, `.approving-*`) from that same read and promotes the copy, so a write to the queued files after the read never goes live. It routes on that read's `kind` to `approve_pending_skill_checked` / `approve_pending_update_checked` (given the copy as `src`), which raise `PendingApprovalRefused(reason)` on refusal; the queued candidate stays in place until the promotion succeeds, so a refusal or an interrupted process leaves it in the queue, and the handler maps the reason to a coded refusal so the Skills tab can say WHY the click did nothing. `approve_pending_skill_checked` still reads the candidate's `.meta.json` itself and refuses `kind == "update"` with `kind_mismatch` (a 409 through the generic coded fallback) — promoting an update fresh would create `auto/<candidate-slug>` while its live target stays unchanged, and `not_found` would trigger the dashboard's approved-or-dismissed-elsewhere recovery copy for a candidate that is still pending:

| Status | `code` | `PendingApprovalRefused.reason` | Meaning to a client |
|--------|--------|--------------------------------|---------------------|
| 404 | `pending_skill_not_found` | `not_found` | There is genuinely no candidate at that slug — an unsafe slug, or no `SKILL.md`. The row is gone; refetch the list. |
| 404 | `pending_skill_unreadable` | — | The candidate IS still staged, but the pinned detail read refuses its tree as not plain: a link at ANY top-level name (including one nothing reads, since approve refuses a stray entry outright), a link swapped in while the read was running, a present `.meta.json` unreadable through the pin, a `scripts/` tree the pinned walk declines, or a tree over the read's budget (more than `_PENDING_SCRIPT_MAX_ENTRIES` entries at the root or across `scripts/`, a script under `scripts/` over `MAX_SCRIPT_BYTES`, the verdict walk's own constants so the two agree on what is readable, or `SKILL.md` / `.meta.json` over `_PENDING_DOCUMENT_MAX_BYTES`, the document cap described under Auto Skill Creation → Pending review contract). A SEPARATE code because `list_pending_skills` applies none of those refusals, so the row REMAINS: answering `not_found` here would tell the user the candidate was approved or dismissed elsewhere while it sits in front of them, and point them away from the one action that does apply. The panel renders `pages.overview.skillsTab.detail_unreadable` for it. Unparseable `.meta.json` CONTENT is not a refusal at all: metadata comes back empty and the candidate stays reviewable. The staged/absent split is decided by a by-name probe that runs only AFTER the pinned read refused, so losing its race changes the message and can never grant a read. |
| 400 | `content_sha256_required` | — | The body has no non-empty string `content_sha256`. Nothing is read or promoted. |
| 409 | `pending_skill_changed` | `content_changed` | The candidate on disk does not hash to the sent `content_sha256`, or can no longer be read as a plain tree. The panel says so and reads the candidate again; Approve waits for that read. |
| 409 | `live_skill_exists` | `live_exists` | A live `auto/<slug>` already holds the name (new-candidate path only). |
| 422 | `script_validation_failed` | `script_validation_failed` | Body adds `report`: the `validate_scripts` `{filename: [finding, ...]}` map, redaction-scrubbed by `_redact_validation_report` (every filename and finding string through `redact_exfiltration_urls` + `redact_credentials`, redacted BEFORE shortening so a cut cannot leave a credential fragment the scrubber no longer recognises) and BOUNDED at retention: at most `_PENDING_SCRIPT_MAX_ENTRIES` filename entries, `_VALIDATION_REPORT_MAX_FINDINGS` findings each, `_VALIDATION_REPORT_MAX_STRING_CHARS` characters per string. Anything dropped — including entries whose redacted names collide — is counted once under a `<truncated>` key, so a shortened report never reads as a complete one. Raised on the raw scripts, or on the re-validation after in-place redaction. |
| 409 | `pending_approval_refused` | any other | Body adds `reason`: `target_missing` or `stale_base` (update candidates), `invalid_layout`, `redaction_failed`, or `promotion_failed`. |

Success is 200 `{"approved": "<auto/name>"}`; a malformed slug is still an uncoded 400 `invalid slug`, and a non-refusal exception an uncoded 500 `internal error`. Before this contract every refusal collapsed into one uncoded 409 (`not found, a live skill already exists, or script validation failed`). **Dismiss** takes an optional JSON body `{"content_sha256": "<the detail read's value>"}`. With it, `dismiss_pending_skill` takes the slug claim lock, hashes one fresh pinned read of the candidate with the same digest approve uses, and deletes only on a match; a different or unreadable candidate answers 409 `pending_skill_changed` (SEL reason `content_changed`) and stays queued, and an unacquired lock answers 409 `pending_dismiss_refused` with `reason: "lock_unavailable"`. The Skills tab sends the value when the card has read the candidate and, on that 409, says the candidate changed and reads it again. No body, or a body without the field, dismisses the candidate as found. Otherwise: 200 `{"dismissed": slug}`, uncoded 400 `invalid slug`, 404 `pending_skill_not_found` (the same code as approve's not-found, so the dashboard's refetch-and-explain recovery keys on one code), uncoded 500. **Dismiss-all** has no 409: it REQUIRES a JSON object body with a non-empty `slugs` string array — 400 `invalid_body`, `invalid_slugs` or `slugs_required` otherwise — and answers 200 `{"dismissed_count": n}` or 500 `internal_error`. The detail 404 is coded: `pending_skill_unreadable` when the candidate is still staged but `get_pending_skill` refuses to read it (its files are not a plain directory, such as a symlink), `pending_skill_not_found` otherwise. The `script_validation` verdict the list and detail payloads may carry, and the SEL outcomes of a refused approval, are specified under Auto Skill Creation → Pending review contract.

**LLM tool mechanisms:**
- MCP tools (native): kiro-cli calls directly — **preferred for all LLM-facing operations**. The complete managed-server inventory, emission gates and per-agent opt-in sets are canonical in [MCP architecture](../../architecture/mcp.md#managed-servers).
- Skills are for on-demand knowledge only (not for CLI command wrappers — use MCP tools instead)

## MCP Discovery (`mcp_discovery.py`)

Auto-sync runs at startup and on demand from the dashboard. `mcp_discovery.py` is a mirror facade over its `mcp_discovery_*` owners; [MCP architecture](../../architecture/mcp.md#discovery-and-probing) says which owner holds what. The authoritative managed-server inventory and its always-on, gated and opt-in rules are in [MCP architecture](../../architecture/mcp.md#managed-servers).

**Server sources** (merged by `list_servers()`):
1. `agents/defaults.json` → `mcpServers` (default: none beyond the managed servers)
2. `~/.kiro/agents/kirocrew.json` → `mcpServers` (installed config, merged)
3. `~/.kiro/settings/mcp.json` and `~/.kiro/crew/mcp.json` (scanned at startup and on-demand)
4. Edition-contributed provider-global scopes from `extra_mcp_scopes()` (the public edition contributes none)

**Startup behavior**: the config merge runs in `_init_services`, through `rebuild_agent_config()`; `_init_mcp_discovery()` (`slack/gateway_runtime/mcp_broker.py`) then only logs `list_servers()` for visibility, and a listing failure is caught and logged at debug. Additionally, `server.py` fires `_bg_mcp_probe()` as a background task at startup to populate the probe cache (`dashboard/handlers/mcp_probe.py`).

**sync_to_agent_config()**: delegates entirely to `install_agent()` — the single authoritative merge that reads all source files, resolves commands, normalizes each spec's `env` through `env.emit_env()` (a declared `PATH` is expanded to the full effective one), and atomically writes the agent config. There is deliberately no `kiro-cli mcp add` subprocess: it was an unsynchronized second writer of the same file whose output the rebuild overwrote moments later.

**sync_discovered_servers()**: the one serialized discover→write entry point (`discover` + agent-config rebuild + Claude Code sidecar) shared by `POST /api/mcp/sync` and the sessions-restart pre-sync. A module mutex serializes concurrent callers, closing the read-modify-write race between the two handlers.

**On-demand discovery** (dashboard): `sync_discovered_servers()` triggered by "Discover & Sync" button.

**Command divergence** (`_commands_diverged`): an existing server is only re-synced when its `mcp.json` command differs from the one recorded in the agent config. The two legitimately differ in spelling because the agent-config rebuild's `_resolve_command` (nested in `agent_parts/spec_rebuild.py`) stores the `shutil.which` result while `mcp.json` keeps the bare name, so the comparison folds path resolution:

- A basename match is only accepted when one side is a **rooted path** and the other a **bare name** (no separator), since PATH lookup is what produced the rooted form. Two distinct rooted paths sharing a basename (`/opt/a/srv` vs `/opt/b/srv`) and a CWD-relative path (`bin/srv` vs `/usr/bin/srv`) each name a specific different file, so both stay divergent.
- The basename acceptance holds only while the rooted side still names a **runnable file**; a pin that does not resolve is divergence, so a re-sync is proposed instead of leaving the server to fail at spawn time. The probe is `isfile` + `X_OK`, the predicate the rebuild's `_resolve_command` applies to an absolute command, not `shutil.which`, which can report a good file as unresolvable inside a user-namespace sandbox. Only the **agent side** is probed: `mcp.json` holds what the user authored, while the agent entry holds what a past resolution pinned, so only the pin can go stale on its own. A path not rooted in a named volume on this host (the other OS's spelling, a driveless Windows root) is never probed, so a portable `mcp.json` is never called stale.
- On Windows the keys are `normcase`+`normpath` folded (paths are case-insensitive and accept either separator), and a trailing `PATHEXT` suffix is stripped from the **rooted side only** — `shutil.which("npx")` returns `...\npx.CMD`, which would otherwise read as divergent from `npx` on every cycle and re-sync + reset every session at each startup. Stripping both sides would wrongly collapse distinct executables (`foo.bat` vs `foo.cmd`).
- A leading separator with no drive letter (`/usr/bin/srv`) counts as rooted on Windows even though `ntpath.isabs` rejects it, so an `mcp.json` authored on macOS/Linux is read identically on every host.

**Probing**: external servers are spawned and must complete both JSON-RPC `initialize` and `tools/list`; managed servers may instead use their in-process declaration. An initialize that answers without a successful tool list is an error, not a usable server. Each result carries `probedAt` (wall-clock) and `probeMode` (`handshake` or `declared`) so the UI can say when and how the status was established. The handshake timeout defaults to 15 seconds and is configurable through `dashboard.mcp_probe_timeout_secs` from 5 to 120 seconds. A local (stdio) server gets four times that for each reply, at most 120 seconds, because the probe has to start it first; a timed-out probe is not repeated in the same pass (see `docs/architecture/mcp.md`). The stdout buffer is 1 MiB (responses can exceed the default 64 KiB), and subprocess cleanup runs in `finally`. Results are cached in `handlers.py` for 10 minutes; GET `/api/mcp/probe` returns cached results non-blocking, while POST `/api/mcp/probe` forces a fresh probe and updates the cache.

**MCP temp**: the probe and runtime apply one rule through `sandbox.classify_declared_temp_env`. The probe, `gatewayd._spawn`, and `spawn_backend` run that rule off the event loop before honouring a spec-declared `TMPDIR`/`TMP`/`TEMP` (matched case-insensitively). A cleared declaration is re-emitted under canonical uppercase keys with ambient siblings dropped. A refused declaration is dropped as a whole, the managed temp takes over, and one WARNING names each refused key, its path and the cause; the refusals are also carried as `tempRefusals` on the probe row (cached with the probe, so the dashboard panel shows them for the whole TTL) and are cleared on the row and in the cache when a probe is skipped, such as for a disabled or outdated server. `sealed` means the path lies inside `<data home>/run`; the classifier checks the original `realpath`, the lexical spelling, and `(st_dev, st_ino)` identity against the sealed parent. `unclassifiable` means the canonical form cannot be established, or the declaration is relative. Relative values are refused because the daemon would classify them against its cwd while the backend child resolves them against `work_dir`, so one classification cannot describe both paths. A classifier exception refuses every declared key under `check-failed` and names the exception. If managed allocation fails after a refusal, no refused temp value reaches the child. On `win32`, `classify_declared_temp_path` returns `None` without resolving the path because Kiro Crew has no native Windows sandbox backend and nothing seals `run/` there. The probe's managed directory lives under `<data home>/run/t/<id>/t`, is carved out of the sandbox seal, is exported on all three canonical keys, and is the probed server's working directory (`cwd`), so a server that walks its cwd on start does not pay for the gateway's home tree on every probe; without a managed directory the spawn inherits the gateway's cwd. `test_probed_server_starts_in_its_managed_scratch` in `test/test_mcp_discovery_probe_spawn_policy.py` pins the cwd. This rule prevents the known sealed-parent conflict. It does not certify that every arbitrarily declared temp directory exists or is writable.

**Enable/Disable**: `POST /api/mcp/toggle` adds/removes `@name` from `tools` and `allowedTools` arrays in installed config (`~/.kiro/agents/kirocrew.json`). Does NOT modify `agents/defaults.json`. Disabled servers stay in `mcpServers` but kiro-cli won't load their tools.

**Sync**: `POST /api/mcp/sync` runs `sync_discovered_servers()` off the event loop, then applies OAuth hints to the kiro-global file and resets all active sessions so kiro-cli picks up the new config (~30s).

**Dashboard workflow**: ① Probe All → ② Enable/Disable → ③ Apply & Restart Sessions.

**Dashboard endpoints**: GET `/api/mcp` (list with enabled state from installed config), GET `/api/mcp/probe` (cached probe results, non-blocking), POST `/api/mcp/probe` (live probe all, updates cache), POST `/api/mcp/sync` (on-demand discover + add + session reset), POST `/api/mcp/toggle` (enable/disable in installed config).

### Foreign-agent MCP import

Only definitions with exactly one supported transport are selectable: stdio
`command` with an optional string-list `args`, or a remote HTTP(S) `url` with no
arguments. Mixed transports, remote arguments, unknown keys, working-directory,
tool/filter, agent/scope, environment, header, credential, token, and cookie
fields reject the whole server rather than producing a narrowed definition.
Remote URLs with any query or fragment are rejected, even when the parameter
name is not credential-like. Secret values themselves are never returned in
scan/apply output or written to Kiro Crew config. If the destination
`mcpServers` value already exists but is malformed, import reports a conflict
and preserves it byte-for-byte. The MCP phase runs outside the dashboard config
lock because MCP handlers take the MCP file lock before the config lock; this
keeps concurrent import and enable/disable operations in one lock order.

Source `enabled` and `disabled` fields are runtime state, not portable
structure. They are ignored without invalidating an otherwise exact safe
definition, and every accepted destination definition is forced to
`disabled: true` for explicit review.

The same constraint gate applies to Hermes: its current enabled/disabled state
may be ignored, but nested `tools.include` or `tools.exclude` is tool scoping and
rejects the entire server.

MCP import is merge-only. Before writing, collision detection canonicalizes
server aliases and reserves names from every effective source: the Kiro Crew
data-home file, Kiro global settings, bundled/project/installed agent config,
managed servers, and edition-contributed server/scope files. An exact or
alias-equivalent foreign name is rejected, so a disabled import cannot shadow
an enabled global or installed server. Existing server definitions win on
collision, and Kiro Crew-managed servers (including `kirocrew-core` and
`kirocrew-cron`) are protected from replacement, deletion, or shadowing by an
imported definition. Malformed effective-source JSON or non-object
`mcpServers` values contribute no names and cannot abort an import. Repeated
imports deduplicate through the provenance ledger.

## Auto Skill Creation (`skills.py` + `skills_auto_model.py` + `skills_review.py` + `history_consolidation_skills.py` + `skill_runtime/auto_skills.py`)

Hermes-style autonomous skill creation from completed sessions. **Opt-in, and STAGED for approval** — generation is **off by default** (`skills.auto_create_from_sessions` defaults **false**; enable via `kirocrew config set skills.auto_create_from_sessions true` or dashboard Settings → Skills). When on, candidates land in a pending-approval queue (`skills.approval_required` defaults **true**) and nothing goes live unattended. The queue lives in Customize → Skills (`/capabilities?tab=skills`); Settings → Skills links there and forwards a `?review=<slug>` it receives, re-encoded. Pipeline: detect (during consolidation) → generate → metadata dedupe → pending queue → human approval → live → archive-if-unused.

Key v2 elements (all under `skills.*`):
- **Staged approval:** new skills route to `auto/.pending/<slug>/`; approve promotes to `auto/<slug>/` (dashboard: Skills → Pending review; the Agent Capabilities rail's Skills row carries the waiting count from any tab, and each queue row is badged New or Update by whether it adds a skill or changes a live one). Auto-approve for NEW prose-only candidates is opt-in via `approval_required=false`; **a script-bearing candidate never auto-publishes**: with approval enabled it stages (only validator-passed scripts kept), and with approval disabled a candidate whose supplied scripts ALL fail validation is rejected outright (SEL audit, reason `all_scripts_rejected`) rather than staged into a queue the user opted out of or published as disguised prose. **An UPDATE candidate for a live skill always stages, whatever `approval_required` says**: the flag governs NEW candidates only. The separate refine pass (`auto_refine_on_deviation`, default off) rewrites a live auto-skill in place without staging.
- **Scripts:** deterministic procedures may ship a validated **Python** helper (`generate_scripts`, default true); statically validated (regex denylist + AST policy: no dynamic exec/import, destructive fs, process exec, network egress, ≤4 KB) and re-validated at the approve choke point.
- **Cited scripts that did not ship:** a NEW candidate's procedure is reconciled with the scripts that survived validation (`skills_script_refs.reconcile_script_references`). Each line that invokes a script the candidate does not ship — `scripts/<name>` outside a longer path, `python3`/`bash <name>`, `./<name>`, `run|execute|invoke <name>` — gets a `[script <name> not shipped with this skill]` marker (after the closing fence for a fenced line), on the staged and the auto-published path alike; a mere mention of a file name is left alone, since a body may name project files it never asks anyone to run. A staged candidate's `.meta.json` lists those names as `missing_scripts`, and every script the validator refused keeps its redacted findings as `rejected_scripts` (new and update candidates), bounded by `bound_rejected_scripts` (16 entries, 8 findings each, 200 characters per string, and half of `_PENDING_DOCUMENT_MAX_BYTES` serialized, any cut recorded under a `<truncated>` entry) so the report can never push `.meta.json` past the detail read's document cap. A validated script whose name staging refuses to write (nested, or containing `..`) counts as not shipped. An annotation that would push the body past `AUTO_SKILL_MAX_PROCEDURE_CHARS` is dropped and the metadata alone carries the names. An UPDATE candidate's body is not marked: approval keeps the live skill's own scripts, which this path does not see.
- **Bounding:** archive-not-delete lifecycle `active→stale(`stale_after_days`,30)→archived(`archive_after_days`,90)`, `max_auto_skills` (100) backstop, pin + cron-referenced exemptions, never-used grace floor; pending TTL `pending_ttl_days` (30). Approve, archive and restore move the skill directory with `atomic_write.rename_with_retry`, never a copy-then-delete: on Windows a file held open in the tree refuses the rename, and a refused move leaves the skill where it was (approve answers `promotion_failed`, archive `False`, restore `None`; the lifecycle pass goes on).
- **Dedupe:** embedding-free metadata comparison over all generated skills (`judge_model`). `parse_dedupe_verdict` reads the judge's reply in order: the first `NONE`/`DUP`/`UPDATE` word decides (`NEW` is not one, since the prompt itself says "NEW candidate"; a bare `NEW` reply still parses as new) (a capitalised one over lowercase prose), and its key is the first existing skill key named after it, else before it, so a later "nothing new to update" or a second key named in passing cannot change the verdict or the skill it targets.
- **Queue-wide audit (read-only):** `SkillsLoader.audit()` (`skill_runtime/audit.py`) compares pending and live skills pairwise using description and positive-trigger word-set overlap and writes nothing. It caps each untrusted source field before tokenization, admits pending entries first up to the entry limit, retains matching relationships up to the relation limit, and reports both omission counts. Pending entries are admitted during the directory scan: `_pending_slugs_bounded` keeps at most the entry limit of slug names and counts the rest, and only admitted candidates have their `.meta.json` read, through `_read_pending_meta(max_bytes=_AUDIT_MAX_META_BYTES)`, which reads at most one byte past the cap and refuses a larger file. Live `SKILL.md` files are read through `_read_enumerated_skill_bytes(max_bytes=...)`, which on its unconfined branch also bounds the read itself rather than trusting an earlier stat, and parsed without touching the frontmatter cache; a larger one is omitted and counted. Pending members are named from their validated slug; a live name over 256 characters is omitted and counted. Connected clusters are tagged `duplicate`, `subsumed`, or `overlapping`; the default thresholds are 0.85 (`skills.auto_similarity_threshold`, for `duplicate`) and 0.5 (`_AUDIT_OVERLAP_THRESHOLD`, for `overlapping`). The dashboard endpoint is `GET /api/skills/-/audit` (`handlers/skills_audit.py`); `_bound_skill_audit_clusters` keeps pending members ahead of live ones and reports per-cluster `omitted_members` and `omitted_relations`. Live skills are enumerated through `_iter_visible()`, so a disabled app's skills are left out, matching the Skills page. A pending `kind: update` candidate is never paired with the live auto-skill named by its `target`, since it is meant to replace that skill. Approval, dismissal and update proposals are unchanged and stay human dashboard actions. The audit modal ships in the Skills tab chunk and renders inside an `ErrorBoundary`.
- **On-demand:** the `crystallize` builtin skill stages a candidate from the current session.

### Flow

```
session ends → HistoryConsolidator (3h idle path)
            → a separate skill-detection LLM pass (_run_skill_detection, its own
              "skill-extraction agent" prompt) over the last 200 messages of the session
            → result piped through redact_credentials + redact_exfiltration_urls
            → SkillsLoader.find_similar() dedup check
            → default or script-bearing path: stage_skill_candidate() writes auto/.pending/<slug>/
            → owner approval promotes the candidate to auto/<slug>/
            → approval_required=false: NEW prose-only candidates may publish directly
              (an UPDATE candidate always stages)
            → SEL audit event emitted
```

No new timer, no new background task — the detection pass is triggered from the existing idle-fired `HistoryConsolidator._consolidate()` path, after consolidation, as its own LLM call with its own guard (a failure there is logged, never fatal to consolidation). Before every final stage, create, or refine write, the consolidator enters `ConversationLog.publication_hold`, which revalidates the chained transcript privacy lines and retains their locks for only that final filesystem write. A restricted or unreadable line discards the candidate. The hold never spans skill extraction, metadata dedupe, or merge model calls, so privacy validation and publication are atomic without blocking transcript writers for model latency.

### Eligibility gate (`_count_tool_call_messages`, `_session_touched_sensitive`)

Skill detection runs only when ALL hold:

| Condition | Source |
|-----------|--------|
| `skills.auto_create_from_sessions: true` | Config flag, default **off** (opt-in; when on, candidates STAGED, not live) |
| `skills_loader` instance passed | Wired from `cli_knowledge.py`, `cli_server.py`, `dashboard/server_runtime/skill_learning.py` and `slack/gateway_runtime/service_boot.py` |
| `include_history=True` | Idle path only, not prefs-only |
| Not a private member store (`member_memory` false) | Auto-skills are shared install-wide, so private member experience is not published |
| `≥ skills.auto_min_tool_calls` messages with non-empty `tools` | Default 5 |
| No tool in the session referenced `~/.aws`, `~/.ssh`, IMDS, etc. | `_SENSITIVE_TOOL_PATTERNS` |

### Namespace

Auto-generated skills live under `~/.kiro/crew/skills/auto/<slug>/SKILL.md`. Slug validated against `^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$`. The `auto/` prefix:
- Makes provenance visible without parsing frontmatter (`list_auto_skills()`)
- Prevents accidental overwrite of hand-authored skills via the refine path (`update_auto_skill()` explicitly refuses names outside `auto/`)

### One slug space, one allocator

The live tree `auto/<slug>` and the pending queue `auto/.pending/<slug>` are two halves of ONE name space, because a queued NEW candidate's promotion destination IS `auto/<slug>`. A claim that consults only its own half can take a name the other half depends on, and the losing side goes silently: `approve_pending_skill_checked` refuses a candidate whose live name is occupied (`live_exists`) for as long as that directory stands, TTL pruning then deletes it unreviewed, and consolidation advances its message offset whatever one candidate's outcome, so nothing is retried from the same sessions.

**The invariant: the three AUTO-SKILL allocators test availability with `_auto_slug_available` while holding `_auto_slug_claim_lock`.** They are `create_auto_skill` (live publish), `stage_skill_candidate` (queue a candidate), and `restore_auto_skill` (move an archived skill back live). A new allocator in this pipeline MUST route through the same pair rather than checking a directory itself.

Two writers reach `auto/` WITHOUT that coordination, and both are known gaps rather than covered cases:

- The `crystallize` builtin skill stages `auto/.pending/<slug>` with raw file tools instead of calling `stage_skill_candidate`, so it can write a pending directory after a live claim already stands. Approval then refuses that candidate for `live_exists` and TTL pruning deletes it unarchived. Closing this means giving crystallize a host path that calls `stage_skill_candidate`, not adding another direct-write guard.
- `create_skill` accepts any name, including an `auto/`-prefixed one, from the dashboard prompt and discover handlers (`READONLY_SKILL_KEY_PREFIXES` does not exclude `auto/`), so a hand-created `auto/<slug>` can strand a queued candidate through the same `live_exists` refusal. Closing this means refusing or routing `auto/`-prefixed names at those call sites.

`_auto_slug_available(slug, claim=...)` answers for the claim actually being made, because the halves are not symmetric:

| `claim` | Free when |
|---|---|
| `live` | `auto/<slug>` absent AND no pending NEW candidate under that slug |
| `pending-new` | `auto/.pending/<slug>` absent AND `auto/<slug>` unoccupied (a queued candidate whose live name is taken is unapprovable) |
| `pending-update` | `auto/.pending/<slug>` absent; the live tree does not constrain it |

An UPDATE candidate is queued under a fresh `<target-slug>-update-<8 hex>` name (the target truncated to 45 characters, then 8 hex digits from `uuid4`), so a name freed by a replaced or dismissed candidate is never handed to a different one, and `approve_pending_update_checked` promotes it over the live `target` in its metadata, never consulting `auto/<candidate-slug>`, so it reserves nothing in the live tree. The `live` test reads the queued candidate's `kind` to tell the two apart and FAILS CLOSED: metadata that is missing, unreadable, or silent about `kind` keeps the slug reserved. Staging therefore holds the lock until `.meta.json` is committed, since `kind` is the field a concurrent publish reads.

A later UPDATE for a live skill replaces the queued one, and only a queued one nobody changed since staging. When the new candidate supplies a `base_version`, replacement also requires it to match `loader.get_auto_skill_version(target)` under the slug claim lock; a mismatch, unreadable live version, or unreadable new candidate (whose staged digest cannot be computed) keeps every queued update while still staging the new candidate. `_stage_skill_update` always merges from the live body; a queued update is never the merge base, so each pending update holds the live prose merged with its own session's requirement only. When `stage_skill_candidate` writes an update it records `staged_sha256` in `.meta.json`: `_staged_digest`, which reads the candidate back from disk after the write through `_read_candidate_pinned`, the same pinned, byte- and entry-capped reader dismiss and approve use, and hashes it with `_candidate_digest(body, {}, scripts)`. The metadata is left out of that digest because `staged_sha256` itself lives in `.meta.json`. Once the new candidate is fully written, still under the slug claim lock, `_replace_queued_updates` removes every other queued `kind == "update"` candidate for the same `target` whose files still hash to its own recorded `staged_sha256`, and reports each removal through the consumed hook with outcome `superseded` so its bell notification is retired. A candidate is kept, beside the new one, when its `staged_sha256` is missing, not a non-empty string, or different from the digest of its files now (someone edited it, for example during the up-to-90 s merge), and when the pinned read refuses its tree: a link or hardlink anywhere, a non-regular entry such as a FIFO (opened non-blocking, so it never stalls the claim lock), a file over its byte cap, or a tree over the entry or depth budget. A refused tree is never read whole. A failed removal keeps it too. Candidates for other targets and NEW candidates are never touched. In `_process_auto_skills` an UPDATE verdict keeps its target when that target is live, even when it is named like an update candidate; only a target that is not live and names a queued UPDATE candidate is pointed at that candidate's `target`, and only when that target is live. Otherwise the verdict is staged as a NEW candidate.

Updates the replacement keeps stay queued beside the newer one, and approving any of them moves the live skill past every other's base, so the server refuses those afterwards with `stale_base`. The Skills tab's pending panel orders the updates for one `target` by `created_at` (an update with no readable time is never called older or newer). Each update with a later one queued shows `pages.overview.skillsTab.newer_update_exists` beside its Update badge. An approvable update card with older ones queued names them under an unchecked `pages.overview.skillsTab.also_dismiss_older_updates` box; when checked, a successful approval is followed by one POST to `/api/skills/-/pending/-/dismiss-all` with exactly the slugs the card named at the click. A refused approval dismisses nothing, and a failed dismissal shows the panel's dismiss failure notice.

`_auto_slug_claim_lock` is an advisory exclusive lock on `skills/.auto-slug-claim.lock` — a dot-prefixed plain file at the skills root, skipped by discovery, placed outside `auto/` so taking it does not create the auto namespace as a side effect of a refused claim. It yields whether the lock was ACQUIRED, and an unacquired lock is a REFUSAL: opening the file can fail on a read-only home, and the acquire can lose within its seconds-long ceiling. Each namespace's claim is additionally an atomic `mkdir(exist_ok=False)`, so a claim lost to a concurrent writer refuses instead of overwriting, but `mkdir` alone cannot make the cross-namespace pair safe because the two paths create different directories.

**Both claim paths return `None` rather than raising or half-succeeding.** `stage_skill_candidate` returns `None` when nothing is queued: an invalid slug, an oversized procedure, an unacquired lock, or no free name across `<slug>` and siblings `<slug>-2..-50`. A `None` means the candidate is NOT on disk and the caller MUST take its rejection branch, because a name returned from a path that wrote nothing is recorded as a staged candidate that does not exist, and the offset advance makes that loss permanent and invisible. `create_auto_skill` and `restore_auto_skill` likewise answer `None` on refusal, which their callers audit as a rejection. A write failure is not a refusal: `create_auto_skill` removes what it made (see `create_skill`'s by-name branch) and re-raises, as `stage_skill_candidate` does.

**One of those refusals is transient, and only that one is retried.** An invalid slug, an oversized procedure and an exhausted sibling walk are properties of the CANDIDATE: refused once, refused forever. An unacquired claim lock is a property of the MOMENT. A caller reading a bare `None` cannot tell them apart, so a claim path also fills in a `ClaimRefusal` when one is supplied, setting `retryable` for the lock case alone.

Skill detection is what acts on it. It records a `(rotation_generation, message_count)` marker per session BEFORE staging runs and skips a pass whose pair is unchanged, so a stall would otherwise cost the candidate until a further message changed the count or a gateway restart cleared the marker — a session that goes quiet right after the stall loses it. On a `retryable` refusal the pass RETRACTS its own marker, so the next consolidation re-judges the same unchanged session and reaches the claim with the lock free.

**The shared consolidation offset is deliberately left advanced.** History, semantic and lesson extraction all consume it, so rewinding it to re-attempt one skill candidate would re-summarize an already-consolidated tail into duplicate entries — which is why skill detection reads the last `_SKILL_DETECTION_WINDOW` messages of the whole session and was decoupled from that offset in the first place. The marker is the only state the retry rewinds.

### Provenance (`AutoSkillProvenance`)

Serialized into SKILL.md YAML frontmatter on every create/refine:

```yaml
---
name: auto/grep-with-context
description: Search log files with grep then contextualize hits
triggers: grep, log search, context lines
source: auto
session_key: dashboard:chat-1
created_at: 2026-05-05T11:30:00+00:00
refined_at: 2026-05-06T09:15:00+00:00   # omitted until first refinement
reuse_count: 0                          # omitted when zero
---
```

`source: auto` is the canonical marker — hand-authored skills omit it.

### Safety rails (non-negotiable per `security.md`)

1. **Sensitive-session skip** — `_session_touched_sensitive()` scans all tool names across the session; any match in `_SENSITIVE_TOOL_PATTERNS` (AWS/SSH/GPG/netrc/.env/IMDS) skips extraction entirely. Complements the runtime hook-layer block; if the LLM *tried* to read credentials, we still don't synthesize a skill from the session.
2. **Output redaction** — `redact_credentials()` + `redact_exfiltration_urls()` applied to `description`, `triggers`, and `procedure_md` before the SKILL.md is written. AWS secret keys, private-key blocks, Slack tokens and base64-encoded credentials all get scrubbed, inside URLs too. Defense even against a prompt-injected LLM that tries to embed credentials in the procedure.
3. **Size cap** — `AUTO_SKILL_MAX_PROCEDURE_CHARS = 10_240`; oversized outputs are rejected entirely (indicates the aux LLM went off-task).
4. **Similarity dedup** — `find_similar()` rejects near-duplicates above `skills.auto_similarity_threshold` (default 0.85) Jaccard overlap on description words.
5. **Namespace lock** — `update_auto_skill()` refuses to touch any skill whose name doesn't start with `auto/`, preventing the refine path from ever clobbering hand-authored skills.
6. **SEL audit** — every create/refine/dedup-rejection emits `tool_name=auto_skill_create` or `auto_skill_refine` to the security event log with session key + skill name metadata.

### Pending review contract (`list_pending_skills`, `get_pending_skill`, `_pending_scripts_verdict`, `approve_pending_*_checked`)

The client re-reads a candidate's detail every time its review opens (`staleTime: 0`), because an agent can rewrite the staged files and no push follows, and holds Approve disabled while that re-read is in flight or has failed; a failed read shows an error notice.

**Two byte caps on the detail read, one per kind of file.** `get_pending_skill` reads the candidate's two DOCUMENT files, `SKILL.md` and `.meta.json`, under `_PENDING_DOCUMENT_MAX_BYTES`, and every file under `scripts/` under `MAX_SCRIPT_BYTES` (4 KiB, `skills_script_validator.py`), the per-file cap for a bundled EXECUTABLE script that the verdict walk and `validate_scripts` also apply. The document cap is derived from the generator's own limit rather than chosen: the procedure is bounded at `AUTO_SKILL_MAX_PROCEDURE_CHARS` characters and a UTF-8 character is at most four bytes, so the body alone may reach four times that limit, and the frontmatter around it (name, the one-line description and trigger list, the provenance fields, the heading) gets one more limit's worth of headroom, many times what the generator is asked for in those fields (a description of at most 150 characters, three to eight triggers); `.meta.json` repeats the description and triggers beside at most `_PENDING_SCRIPT_MAX_ENTRIES` script names and carries no procedure, so it fits under the same number. Staging bounds only the procedure (`AUTO_SKILL_MAX_PROCEDURE_CHARS`), so a candidate whose frontmatter or metadata runs past the headroom, or a `SKILL.md` or `.meta.json` written directly by the crystallize skill at any size over the cap, is refused by the document cap like any other over-cap document. Read under the script cap instead, every valid generated `SKILL.md` over 4 KiB answers `pending_skill_unreadable` and the panel holds Approve disabled for a candidate approve would promote; the document cap exists so that it does not. Both caps refuse the candidate WHOLE, through the same `pending_skill_unreadable` answer: the read is bounded by the pin, and a document over its cap is never served as a partial view. Approve applies both caps too: `approve_pending_as_read` reads the queued candidate through the same pinned read, so a candidate the detail read refuses is refused as `content_changed`. `list_pending_skills`'s row enumeration applies neither cap, and the list's `script_validation` verdict applies `MAX_SCRIPT_BYTES` to each script as its own section says.

The HTTP statuses and `code` values of the pending endpoints are tabulated under Skills → Dashboard endpoints above; this section fixes what the payloads MEAN.

**`script_validation` is a poll-time PREDICTION, not the verdict on the click.** Every entry of GET `/api/skills/-/pending` and the GET `/api/skills/-/pending/{slug}` detail MAY carry `script_validation: {"ok": bool, "report": {filename: [finding, ...]}}`, computed per candidate by `_pending_scripts_verdict` on every dashboard poll, `report` scrubbed and bounded by `_redact_validation_report` like the approve refusal's (same entry, finding and string caps, same `<truncated>` accounting — `_PENDING_SCRIPT_MAX_ENTRIES` is the ONE named budget the verdict walk and the report both spend, so the two cannot drift apart). It exists so the card can badge a candidate approve is going to refuse WITHOUT the user expanding the row. It fails closed on everything approve refuses: the top-level layout precheck (`_candidate_layout_findings_at`, reading the same `_ALLOWED_CANDIDATE_TOP` set as approve's `_candidate_layout_ok` — a symlinked or non-regular `SKILL.md` / `.meta.json`, a stray top-level entry, more than 16 top-level names) is reported under the `<candidate>` key; a `scripts` entry that is not a real directory, a symlink under it, a script over `MAX_SCRIPT_BYTES` (flagged from its size, its bytes never read), an unreadable or non-UTF-8 script, an entry swapped between stat and open, and an unexpected walk error (`verdict unavailable: unexpected walk error`) are all findings. Small decodable scripts get the real `validate_scripts` run twice — raw, then on in-memory redacted copies — mirroring approve's two-stage check; nothing on disk is touched. The candidate root is resolved exactly ONCE per verdict: a single `pinned_fs.open_dir_pinned` call pins it, the layout scan reads through that retained descriptor, and `scripts` is opened relative to it (`dir_fd`) with an inode identity check against the layout scan's stat — so a candidate root swapped between steps, whether for a symlink or for a different real directory renamed over it, cannot redirect any part of the verdict; everything below `scripts` is likewise stat-ed, opened and read descriptor-relative.

**When the field is OMITTED.** The field is ABSENT, not `ok: false`, whenever `_pending_scripts_verdict` returns `None` — the honest answer is "no verdict". Three paths do that: (1) a platform without descriptor-relative opens (`pinned_fs.supports_pinned_walk()` false), for EVERY candidate, before any by-name layout scan — a link/junction check followed by a by-name scan races with replacement of the candidate root, so even a layout REFUSAL can expose the target's filenames; (2) a platform with pinned opens but without descriptor-relative tree walks (`pinned_fs.supports_pinned_tree_walk()` false), for a candidate whose pinned layout precheck is clean and that has a real `scripts/` directory; (3) a walk-budget breach — more than `_PENDING_SCRIPT_MAX_ENTRIES` entries (files and directories together), a tree deeper than 8 levels, or more than `_PENDING_SCRIPT_MAX_ENTRIES` × `MAX_SCRIPT_BYTES` aggregate bytes — because the walk stops there while approve's `_collect_scripts` is unbudgeted, so `ok: false` would promise a refusal that never comes. **On Windows the pre-click "fails validation" badge disappears entirely, because no trustworthy verdict can be computed without descriptor-relative opens.** **One verdict, two surfaces.** `approve_pending_skill_checked` / `approve_pending_update_checked` CONSULT the same `_pending_scripts_verdict` the badge serves, immediately after their layout guard: a computable `ok: false` verdict refuses the click with `script_validation_failed` carrying that verdict's own scrubbed report, so the badge and the click cannot disagree on any candidate the badge judged — the badge's word is a refusal by construction, not by parallel re-derivation. When the verdict is `None` (either omission platform, or a budget breach), the click path's own machinery — the layout guard, `validate_scripts` on the collected files, redaction and re-validation — decides alone, exactly as before; it also re-runs in full after a passing consult, because the files on disk at click time are what go live. A client MUST treat a missing `script_validation` as unknown — render no badge, let the 422 `report` speak — and never as an all-clear.

**SEL outcome of a refused approval.** `api_skill_pending_approve` writes one `log_tool_invocation` (`agent="api"`, `source="dashboard"`, `tool_kind="skill"`) per request: `ok` with `{slug, name}` on promotion; `not_found` with `{slug, reason: "not_found"}` when the candidate does not exist; `rejected` with `{slug, reason}` for every other `PendingApprovalRefused` (`content_changed`, `live_exists`, `kind_mismatch`, `script_validation_failed`, `target_missing`, `stale_base`, `invalid_layout`, `redaction_failed`, `promotion_failed`), for a malformed slug (`reason: "invalid_slug"`) and for a body without the digest (`reason: "content_sha256_required"`); `error` for an unexpected exception. Previously every refusal was logged as `not_found`, so the audit trail could not tell a missing candidate from a rejected script. Refusals are audited at the handler only; the `*_checked` promotions emit their existing success-side audit.

### Refinement (`skills.auto_refine_on_deviation`)

Opt-in secondary flag, gated by `auto_create_from_sessions`. When on, the consolidation prompt also asks for a `refined_skill` object. LLM judges whether a previously-loaded `auto/...` skill's procedure was improved during the session; if so, returns an updated body. No explicit tool-sequence tracking — the LLM reads both the loaded skill content (from session context) and the actual transcript and makes the call. Same safety rails apply; refine always writes to the same `auto/<slug>/SKILL.md`, never to a new file.

### Config (`config.json` → `skills`)

```json
{
  "skills": {
    "max_triggered": 0,
    "auto_create_from_sessions": false,
    "approval_required": true,
    "auto_refine_on_deviation": false,
    "auto_min_tool_calls": 5,
    "auto_similarity_threshold": 0.85,
    "max_auto_skills": 100,
    "stale_after_days": 30,
    "archive_after_days": 90,
    "pending_ttl_days": 30,
    "generate_scripts": true,
    "judge_model": "auto"
  }
}
```

### CLI

No new command for approval. Users interact via the existing skill management surface:

- Off by default (opt-in). Enable: `kirocrew config set skills.auto_create_from_sessions true` (or dashboard Settings → Skills); auto-approve prose-only: `kirocrew config set skills.approval_required false`
- Review pending candidates: dashboard Skills → Pending review, or `GET /api/skills/-/pending`; read-only from a terminal with `kirocrew skills list` / `kirocrew skills show <slug>`
- `kirocrew skills` (`cli_skills.py`) never approves or dismisses. `list` calls `list_pending_skills` (default) and `list_skills` (`--live`, `--all`) and prints at most 500 rows per section, counting the rest. A cold live-catalog read waits up to 30 seconds in this one-shot process, without changing `list_skills`' shared request-path budget. If discovery is still incomplete, text output says to start or keep the gateway running and retry; JSON reports `live_status: building` and `live_retry: start_or_keep_the_gateway_running_then_retry` rather than an empty catalog. `show` calls `get_pending_skill`, the descriptor-pinned, byte- and entry-bounded read the dashboard detail API uses, and prints the redacted `SKILL.md`, helper scripts, `.meta.json` and the loader's script-validation verdict. Body and script lines start with `| `; a line longer than `_TERMINAL_TEXT_MAX` is split into pieces that continue with `|+ `, never cut. A candidate holding a link, a hard link, a non-regular entry, an oversized file or non-UTF-8 text exits `candidate_unreadable` and prints nothing, so no partial preview can look complete. An unavailable verdict prints `status: unavailable`, never `ok: true`.
- Skill-derived text goes through `external_text.scrub_untrusted_text`, the one body of the pass order; the dashboard's `_shared_scrub._scrub_text` calls it with the default control-character strip, and the terminal passes its escape-sequence strip as the one surface-specific step. A candidate body or script is scrubbed whole before it is split into lines, so a secret spanning lines (a private-key block) is redacted with its header. Each list field is then bounded with `safe_terminal_line`. A pending slug or live key that matches a credential pattern is redacted.
- Pending enumeration and `get_pending_skill` classify a candidate with `_pending_candidate_shape` (`skills_candidate_tree.py`), which never follows a link by name: it opens the directory once with `O_NOFOLLOW`, matches device and inode to the first `lstat`, and stats `SKILL.md` relative to that descriptor, so a Windows UNC-linked candidate cannot trigger outbound SMB authentication. A linked candidate is still listed (for its failing verdict and so it can be dismissed) but its `.meta.json` is not read. `pending_candidate_is_staged` uses the same check.
- A pending list row reads `.meta.json` through `_read_pending_meta`, and a linked candidate directory lists with empty metadata. `has_scripts` is true only for a JSON `true`.
- Remove unwanted auto skill: use the dashboard Skills delete action
- Audit trail: `kirocrew security events -n 20 | grep auto_skill_` (the `auto_skill_create`, `auto_skill_refine` and `auto_skill_update_approve` events)

## Hooks (`hooks.py` and `hook_runtime/`)

Config-driven from `config.json` → `hooks` section:
- **auto_approve_tools** / **auto_deny_tools** — tool patterns (exact, `prefix*`, `*suffix`, `*contains*`), case-insensitive. On Windows an approve pattern keeps `/` and `\` distinct (`_grant_matches`), so a grant for `Running: del /q foo` does not approve `Running: del \q foo`; deny and `confirm_tools` patterns still fold the two (`_tool_matches`), which can only deny or ask more. A shell call's approve and confirm patterns meet the call only through `kiro_crew/shell_grant_match.py`, which every judging reader uses (the gate's `operator-grants` tier and `_operator_confirms`, and the dashboard's `_operator_confirms_call`, which KAS approve-for-me asks); `test/test_operator_shell_grants.py` pins the readers. It matches the command that runs exactly as a chat's per-command trust does (`trust_patterns.matches_trusted_pattern` plus `redirect_outside_grant`), never the title: every segment must match a pattern, a segment that writes through a redirect needs a pattern that spells it, and a command the matcher refuses (a substitution, a heredoc, `$'...'`) asks. A pattern written as a shell title (`Running: npm test*`, prefix in any case) is read without the prefix; a pattern that spells a whole chain matches no single segment; `*` (and `Running: *`) still approves every shell call. A confirm pattern is matched against the whole command and each segment, bare and with the prefix. Any other call's approve pattern is matched against the display title, except for an MCP-served call whose canonical identity is verified (`mcp_server_name`/`mcp_tool_name` from `_meta.kiro` AND the event's `mcp_identity_trusted` provenance flag, which every permission-path caller threads through — non-emptiness alone is not provenance): there it is matched against that identity as `Running: @server/tool` and `@server/tool` (`mcp_identity_ref`), in place of the title — never the lossy wire form `mcp__server__tool`, under which two identities whose server or tool name contains `__` collide — so a model-authored `description` in the title cannot approve a different tool than the one that executes. An identity that is present but unproven falls back to the title match. Deny patterns keep matching the title, the raw command and the wire `mcp__server__tool` name, and also the `@server/tool` / `Running: @server/tool` spelling whenever the server name is present (a deny target can only deny), so both lists can be written in one spelling and deny still beats approve on the identity plane. **Migration note:** for an MCP-served call with a verified identity the approve pattern is no longer compared to the title, so an approve pattern written against a title that does not spell the identity (for example one keyed on a tool's `description` text) stops auto-approving and the call shows an approval card; rewrite it as `@server/tool` (or `Running: @server/tool`, kiro-cli's own title for MCP calls). Deny patterns keep matching the title, the raw command, and the canonical `mcp__server__tool` name together. **A denied tool gets no static grant.** A static grant (`allowedTools`, a server's `autoApprove`, the KAS `permissions` allow rule derived from them) runs a call with no permission request, so the gate never sees it and a deny pattern would never bind; the default spec grants `web_fetch` and `web_search` that way. `may_skip_gate_now` and `may_skip_gate_for_session` therefore withhold every grant a deny pattern names (`governance._operator_denies`, read from the same load as `confirm_tools`): a built-in under its own name or one of its KAS ids (`remote_web_search` names `web_search`); an `@server/tool` grant under `@server/tool`, `Running: @server/tool`, `@server`, `mcp__server__tool` or the bare tool name; a whole-server grant (`@server`, `@server/q*`) by every pattern that can match one of those spellings for some tool of that server (`server_pattern_reach.may_name_server_call`), a bare name or wildcard (`read_private`, `delete_*`) included, since the gate judges the call under its bare tool name too. Kiro Crew's own managed servers (`mcp_cleanup.KIROCREW_BIN_MCP_SERVERS`) are judged against their real tools instead: a pattern withholds such a server's grant only when it matches one of those spellings for a tool the server can expose, switched-off ones included (`mcp_discovery_managed.managed_tool_names_for_policy`, kept per server for the process by `server_pattern_reach._managed_spellings`), and a list that is empty or cannot be read withholds. So `*curl*`, `*sudo*` or `web_fetch` keeps `@kirocrew-core` and withholds a third-party `@ops`, whose tools are not known here, while `delete_*` withholds `@kirocrew-core` too, because it names `delete_message`. Any other wildcard grant (`*`, `@*`, `fs_*`) is withheld while any deny pattern is set. The tool stays mounted and its calls reach the gate, where the deny refuses them (`Blocked by security policy: web_fetch`). A pattern qualified to another server (`@other/*`, `Running: @other/*`, `mcp__other__*`), or one with whitespace that cannot spell `Running: @server/<tool>` (`*rm -rf*`), withdraws no server grant and binds the calls that reach the gate; a pattern naming one tool keeps the exact grant of another (`read_private` keeps `@server/other_tool`). The gate follows a change at once; the KAS projection follows it at the next session start, and a grant already written into a spec on disk is withdrawn when the spec is next rebuilt. When the load could not read the settings, the files decide as they do for `confirm_tools`: while a file does not read as written and some file names `auto_deny_tools` (or a file cannot be read at all), the deny list is unknown and every static grant is withheld, so the calls reach the gate; a torn file that never names the key changes nothing. Pinned by `test_auto_deny_withholds_static_grants.py`.
- **auto_approve_tool_identities** — exact `@server/tool` grants, written only by the approval card's "Always allow this tool" and the MCP tool list's Always allow toggle (`dashboard/always_allow_tool.py`; those surfaces never write `auto_approve_tools`). The `operator-grants` tier matches an entry only against a verified identity (`mcp_identity_ref` of a call whose `identity_trusted` flag is set), with case-insensitive literal equality (no glob matching or path normalization), and never against a title or the normalized name, so a shell call whose model-written description reads `@server/tool` gets nothing from it. `confirm_tools` (and an unknown confirm list) outranks it exactly as it outranks `auto_approve_tools`. Heartbeat-scoped hooks drop it with `auto_approve_tools`; a reload that changes it is SEL-audited by count like `auto_approve_tools`; it never reaches a generated agent spec. Empty by default.
- **confirm_tools** — tool patterns, in the `auto_approve_tools` spelling, that always ask. `may_skip_gate_now` withholds every static grant (`allowedTools`, `autoApprove`) on an MCP server a pattern names, so its calls reach the gate, and a match outranks an `auto_approve_tools` grant in the `operator-grants` tier. It never denies; the read-only classifier does not settle a confirm-listed MCP call, since its kind and title are agent-influenced and an MCP-served frame kiro-cli labels as shell runs outside the agent sandbox, so the bash classifier's read of its command proves nothing. `*` covers every server the agent's spec grants, Crew's own `@kirocrew-*` included, but not a builtin app agent's calls to its own app-scoped server, which the `app-own-server` tier approves first. When the load could not read the settings (an unparseable `config.json`, a degraded or non-object `hooks` section), the files decide: while a file does not read as written and some file names the key (or a file cannot be read at all), the list is unknown, so no static MCP grant is written and the gate, told through `HooksConfig.confirm_tools_unknown`, withholds every `auto_approve_tools` grant whatever list the load kept; a present `confirm_tools` that is not a list, or a non-object `hooks` section (validation keeps both and the loader records the section as degraded), is unknown too; a file that never names the key changes nothing, and a degradation flag left after the files read cleanly again is ignored. The key is declared in the schema with `restart=True`: the gate follows a change at once, but a grant already in the agent spec is withdrawn at the next restart. While any pattern is set, a wildcard grant ref (`*`, `@*`, `@ser*`) is withheld too, since the servers it covers are not known. Empty by default. See `docs/architecture/mcp.md`, "Servers the operator asked to confirm".
- **auto_replies** — pattern → direct reply (skip ACP entirely)
- **transforms** — pattern → prefix prepended to message
- **context_rules** — trigger keywords → context injected into message

Hook evaluation order: deny overrides approve; auto-reply → transform → context rules.

**Live reload (`HookManager.watch_config`).** The gateway's primary interactive
manager subscribes to the `hooks` section, so a `config.json` write re-parses the
flat hook keys onto the running manager. Subscription is opt-in rather than
automatic because a DERIVED manager must not follow config: the heartbeat-scoped
manager (`_build_heartbeat_hooks`) deliberately drops the user's
`auto_approve_tools` so the heartbeat allowlist (`_heartbeat_approval`) is the sole
approval authority, and
re-reading the section would hand that widening straight back. It is re-derived
from the primary each cycle, so it inherits the reload without subscribing.

The deny ceiling and the flat hook keys live in different files — the
agent-unwritable `denied_commands.json` and the operator-editable `config.json` —
so whichever one changed, the other's contribution has to survive. Both reload
paths route through one function, `splice_denied_commands(base, denied_state)`,
which takes only `denied_commands_disabled_ids`, `denied_commands_disable_all` and
`denied_commands_user_added` from the keystone: a Settings → Security write splices
fresh keystone state onto the running config, and a `config.json` hooks reload
splices the CURRENT keystone state onto the freshly parsed flat keys. Without it,
one write silently reverts the other half.

Foreign-agent hooks are never imported. Hook scripts, hook commands, matchers,
and hook runtime state are unsupported items: scan/apply may report their
presence, but must not copy or register them.

Webhook `register_hook` captures the calling session's complete execution record
before writing its existing `hooks.json` entry. That entry owns the member/store,
template, app and privacy snapshot alongside its context summary; there is no
separate protected binding registry. Incognito and Temporary callers cannot
register persistent hooks: the tool refuses before writing the summary, lock or
session record. A persistent delivery captures the registration before queueing,
then passes that immutable context to its worker and prompt. Closing the parent
or editing the member's template does not reinterpret an existing registration.
Malformed identity refuses instead of falling back to Global. Existing ordinary
Global hooks retain their behavior, and webhook token, signature, owner/app and
governance checks remain independent of memory routing.

### Hook runtime owners (`hooks.py` and `hook_runtime/`)

`hooks.py` is the hook subsystem's import path and its patch surface: over a hundred production
modules import it, and the tests rebind its names. The rules live in the modules of
`kiro_crew.hook_runtime`, and `_facade_compose.compose` runs every function they define
on `hooks.py`'s globals, so a patch of `hooks.<name>` reaches the moved code wherever
it sits. Nothing but `hooks.py` imports an owner.
A new owner module is appended to the `compose(...)` tuple and to `_BASE_OWNERS` in
`test/test_hooks_composition_contract.py` (`_LATER_MOVES` when it takes definitions a
later split moved, with the shape each had), which `test_the_owner_set_is_the_package`
enforces. `stall_attribution._GATE_FILES` includes `/kiro_crew/hook_runtime/`, so a
wedged owner frame still reads as a gate stall.

| Owner | Owns |
|---|---|
| `denied_commands` | The keystone opt-out read (`load_denied_commands_state`), the boot parse and both live-reload splices, the governance force-pin lookup, and the effective regex set and operator notes the gate hands `PolicyAuthority.is_denied` |
| `governance_gate` | The ceiling ∩ profile tool decision (`_governance_denial`), the `capabilities.spawn` decision, the `capabilities.script_hooks` gate, and their SEL audit rows |
| `tool_identity` | What a call IS: the gate's typed input (`ToolCall`, whose `from_event` is the one event-field extraction; `hook_gate_kwargs` is its keyword form), the `spawn_run` identity test, the first-party-app and builtin-agent registry readers and writers, the host-known read-only built-in test, the computer-use observation test (`_cu_read_only_auto_approve`) and the short-stamp alias it and the deny tiers resolve through, the first-party read-only MCP tool test the `read-only` row accepts under a surface's Reads mode, the canonical `@server/tool` reference, title normalization and the pattern matchers |
| `gate_tiers` | What each row of the tool gate checks: one tier body per `GATE_TIERS` row (the three per-target rules included), `GateFacts` (the call, the asking surface, and what the tiers derive from them — the one platform-context snapshot and every value built from it derived on first use and kept; the effective deny set is resolved once from that one snapshot, and the enabled rule ids and the deny-rules tier both read that one result), and the table's projection and soundness checks (`shell_rules`, `gate_tier_problems`) |
| `search_targets` | The file-search deny target: the scope-only grammar, its percent encoding, the home-variable substitution and the lexical root normalization |
| `windows_paths` | UNC shape, the extended-length fold, the trusted-root probe gate, OS-layer representability and one link target's normalization |
| `descriptor_identity` | Whether the descriptor a reader holds is still the regular file its validated name admitted: the pinned witness walk, the macOS case alias, the hardlink sibling and kernel-pathname containment |
| `safe_reads` | `screen_file_path` (the path screen, which says whether a decline is lasting, `PathDecline.REFUSED`, or a check that did not complete, `PathDecline.UNCHECKED`), `validate_file_path` (the same screen with every decline as `None`) and the guarded readers — the text and byte reads, the identity samples, the no-hardlink bounded read, the prefix sniff and the private copy |
| `pinned_writes` | The descriptor-pinned replace and its two entry points, including the compare-and-swap hash and the directory-fd-relative staged rename |
| `internal_reads` | The edition registration seam, the fixed-path sensitive read and the two SEL audit entry points |
| `script_validation` | The fail-soft timeout normalization and the raising field validator both store write paths share |
| `stream_caps` | A hook's bounded output drain, the truncation-marking decode and the concurrent stdin/stdout/stderr exchange |
| `hook_dispatch` | The global store accessors, the strict on-disk read a store-less process uses (a snapshot, so its fires never write their status back over a newer save), the informational tool-call fire, the PreToolUse block gate with the names a matcher meets, and `hook_tool_input`, the one builder of the `tool_input` a PreToolUse payload carries |
| `hook_types` | The pipeline's value types: `HookResult`, the tool gate's verdict `ToolHookResult` (its constructors emit the approval-decision counter, which `test/metrics/test_business_counters.py` reads in this file), the rule dataclasses, `UserDeniedPattern`, and `HooksConfig` with its defensive parse of the `hooks` section |
| `script_hooks` | Running script hooks: a hook process's environment (`_hook_subprocess_env`, the one reader of `_HOOK_BASE_ENV_KEYS`), one hook's sandboxed run (`run_script_hook`) and its `ScriptHookResult`, and `ScriptHookStore`, which persists the Hooks page's hooks, validates every edit and fires the hooks an event matches; it parses `hooks.json` from its bytes (as do the strict read in `hook_dispatch`, the import sanitizer and the restore's check of a bundle's copy before it installs it), so UTF-8 with or without a byte-order mark, UTF-16 (Windows PowerShell 5.1's default) and UTF-32 all load, and bytes none of those decode are a failed load; a store whose load could not read or represent `hooks.json` reloads from disk at its next edit and, while the file still cannot be loaded, refuses every save with `WebhookStoreUnreadable` (503 at the hooks routes) rather than writing its empty in-memory list over the file; `fire` sits beside `run_script_hook`, and `test_hook_events_kas_triggers` reads its source through the object |
| `hook_manager` | `HookManager`: the message hooks, the tool gate's two entry points (`judge`, which walks `GATE_TIERS`, and `on_tool_call`, its keyword form) under `_fail_closed_on_gate_crash`, the `hooks` config subscription and its SEL-audited approval-set diff, and the effective deny set for callers outside the gate |

The guarded readers take their bytes through `kiro_crew.bounded_read.bounded_read`,
bound on this module for the `safe_reads` and `internal_reads` owners. Each still
reads one byte past its cap and refuses on the length, but the request is sized by
what the open file holds and then by 64 KB chunks, so the cap decides the refusal
and never the allocation: a 4 KB skill file under the 50 MB `MAX_FILE_BYTES` is
asked for 4 KB. `jsonl_util.open_regular_nofollow`, which `safe_read_file` reads
through, charges its per-read ceiling the same way, and
`agent_discovery._read_spec_bytes` reads a spec the same way. The rule for every
other capped read is in
[code-style](../common/code-style.md#a-capped-read-goes-through-bounded_read).

What stays in `hooks.py`, and why, because a guard or a contract reads it there:

- every module-level value — the constants and event vocabularies, the deny-target
  grammar tables, `_HOOK_BASE_ENV_KEYS`, the two internal-read allowlists, the app and
  builtin-agent registries, the two UNC root memos and the global script-hook store.
  An owner defines none, so a test that rebinds one here is the binding every function
  sees, and a `global` statement inside a rebound owner function writes this module's
  namespace;
- `ScriptHook` and `FileTooLargeError`. `ScriptHook`'s `event` field defaults to
  `HOOK_EVENT_USER_PROMPT_SUBMIT`, and a class body runs in its own module: in an owner it
  would read that constant before this module defines it. The other result and config
  types live in `hook_types`, and a class keeps its owner's `__module__`: `compose`
  selects the classes whose methods it rebinds by it, and nothing else reads it. Their
  shapes are unchanged;
- `uncounted_gate`, `unattended_turn` and their ContextVars: a `contextmanager`'s generator is not a function
  `compose` rebinds, so in an owner it would read the owner's globals (the one owner
  `contextmanager`, `ScriptHookStore._atomic_mutation`, is rebound onto this module's
  globals right after `compose`);
- the tool gate's ORDER: `GATE_TIERS`, its row types (`GateTier`, `GateRule`) and kind
  vocabulary, and the literal `SHELL_DENY_TIERS`. The table is data a security review
  reads in one place, and it is built after `compose` so every row holds the rebound
  tier function (a row built before it would keep the owner's original, which a patch
  of `hooks.<name>` never reaches). `SHELL_DENY_TIERS` is a literal because
  `scripts/deny_diff.py` reads it as text (see the table below);
- the second wrapping of `HookManager.judge` and `HookManager.on_tool_call`. Both are
  wrapped by `_fail_closed_on_gate_crash` when the class body in `hook_manager` runs,
  and `compose` rebinds no function held in a closure, so the wrapped bodies would keep
  reading the owner's globals. Right after `compose`, this module wraps each again
  around its body rebound onto this module's globals, as it rebinds
  `ScriptHookStore._atomic_mutation`; `on_tool_call` keeps its signature, and the tests
  still patch it at class and instance level;
- `ScriptHook.from_dict`, a redaction call site `security_posture.NON_EGRESS_REDACTION_MODULES`
  classifies by this file's name (`run_script_hook`, the other one, has the
  `hook_runtime/script_hooks.py` row);
- `_screen_windows_links`, which `test/link_screen_sites.py` keys by this path;
- the two UNC root memos and their import-time priming: this module's body runs before
  `compose`, so priming an owner function would write its memo into the owner's
  namespace instead.

#### The tool gate's tiers (`hooks.GATE_TIERS`)

`HookManager.judge` returns the first verdict a row hands back, stamped with that
row's name in `ToolHookResult.tier` (a per-target rule's name for the `targets` row;
`""` for the fall-through `allow`, a gate crash, the unsound-table refusal, and any result built elsewhere). Rows
run in this order, and the kinds are monotone — every deny before the policy deny,
every deny before any grant, the classifier last — so a grant can never re-admit what a
deny blocked:

| Row | Kind | Decides |
|---|---|---|
| `unverifiable-shell` | deny | a shell call whose command could not be recovered (deny-by-default) |
| `targets` | deny | per-target rules `sensitive-path`, `sensitive-bash`, `exfil`, run TARGET-MAJOR over the normalized title then the raw command; a sandboxed shell's own command is spared the path rule. With no recovered command and no MCP server, the tool's own `command`/`cmd` argument then meets the shell rules only (`sensitive-bash`, `exfil`), never the path rule |
| `param-paths` | deny | every path spelling in the arguments, and a target walk that hit its work cap |
| `write-protected` | deny | a file edit (the `edit` kind or a diff block) of a write-protected config path, or one naming no or an unanchored target |
| `deny-rules` | deny | the effective deny set through the snapshot's `PolicyAuthority`, over the title forms, the trusted identities, the command and that `command`/`cmd` argument, each distinct string asked once (a title with no display prefix is one form) |
| `mcp-auto-deny` | deny | the operator's `auto_deny_tools` globs against the `_meta.kiro` `@server/tool` identity, verified or not (a deny can only deny) |
| `search-target` | deny | the operator's own rules against a file search's synthesized scope target |
| `governance` | deny_policy | the ceiling ∩ active profile (`_governance_denial`) |
| `spec-shell-allowlist` | deny_policy | a KAS agent spec's `toolsSettings.shell.denyByDefault`: its own shell call whose command no usable `allowedCommands` entry matches whole (`ToolCall.spec_shell_allowlist`) |
| `spec-write-allowlist` | deny_policy | a KAS agent spec's `toolsSettings.fs_write.fallbackAction: "deny"`: its own file write with a target no usable `allowedPaths` entry covers, as written or symlink-resolved (`ToolCall.spec_write_allowlist`) |
| `spec-denies` | deny_policy | a KAS agent spec's `deniedCommands` / write `deniedPaths` that Crew reads itself: its own shell call a deny matches (whole or any leading piece; a chain `allowed_commands.chain_commands` splits, one command at a time, unless it holds `#` or `[[`), or write whose target, as written or symlink-resolved, a deny covers (`ToolCall.spec_denied_grant`) |
| `spec-unjudged-denies` | deny_policy | a Bot worker's structured deny entries (`ToolCall.spec_unjudged_denies`, recorded for `kirocrew-mate-worker` only): non-read-only calls are refused for an unconditional entry, or a conditional entry without a definite no-match from the shared `spec_denied_gate.shell_denies_match` judge; raw rule text carries no flags. The Add-abilities pane names unconditional entries as `unenforced_denies` and conditional ones as `conditional_denies`, and the worker's session-start notice says it refuses such commands unless read-only |
| `spec-parent-limits` | deny_policy | a KAS sub-agent run's call that an agent above it is refused (`ToolCall.spec_parent_limits`, one `SpecParentLimits` per parent agent): the four rows above, run once per record on a copy of the call that carries that record's limits and none of the run's own (`hooks._tier_spec_parent_limits`, `platform/spec_parent_gate.refusal`). The refusal keeps the row's own text and names the parent agent. It has no matcher of its own and never grants. A call no record refuses and one cannot decide (the check the parent's own grant waits on answers anything but a clear no, or the parent's deny list has an entry Kiro Crew cannot read) loses the run's own `spec_granted_*` fields for the rows below (`spec_parent_gate.withhold_undecided`), so it asks as the parent's own call does |
| `app-own-server` | grant | a first-party app agent (a builtin, or a former builtin adopted from its pin, `apps/builtin_adoption_gate.py`) calling its own declared MCP server |
| `app-own-tools` | grant | a first-party app's OWN agent calling a tool that same app's manifest declares (`agentTools`, listed as `@kirocrew-core/<tool>`), by verified identity. Three facts must name one app: the gateway's stamp on the run (`facts.app` for a slot, or for a cron run the job's host-written `created_by` in `ToolCall.app_run`), the agent that actually ran (`_builtin_app_for_agent` on the resolved agent, never the slot's or job's agent name), and the app whose declaration lists the tool, read at the call (`app_agent_tools.declared_tools`, minus a core tool's name). The app must be readably enabled, and a `confirm_tools` pattern still asks. Any other tool, agent, app or an unstamped run keeps its card (`hooks._tier_app_own_tools`, `apps/own_agent_tools.gate_grants`) |
| `app-browser-sites` | grant | an app's OWN dashboard slot (`facts.app` on a `dashboard:` session key; a subagent or channel session keeps its card) calling `@kirocrew-core/browser` by verified identity while the app is enabled, trusted and holds owner-approved `permissions.browserSites`, and, for a call that names a URL (`navigate`, `tabs` `new`), only one of those pages; a `confirm_tools` pattern still asks (`hooks._tier_app_browser_sites`, `apps/browser_sites.gate_grants`). The op route holds the session to the pages ([browser](browser.md#security)) |
| `operator-grants` | grant | the operator's `auto_approve_tools` patterns (for a shell call, against the command's segments, never the title), then the `auto_approve_tool_identities` grants against a verified identity only, unless a `confirm_tools` pattern names the call or the list is unknown |
| `spec-builtin-grant` | grant | a built-in the KAS session's agent spec grants in `allowedTools` (or an unscoped `permissions` allow covers), which the projection kept at `ask` so it reaches this gate ([security](security.md)) |
| `batch-guard-grant` | grant | an MCP tool the KAS agent spec auto-approves that KAS keeps at `ask` (a write the batch write guard holds, or a tool a PreToolUse hook holds) |
| `read-only` | classify | the read-only classifier, except for an MCP call `confirm_tools` names (or any MCP call while the list is unknown) and a shell command that runs `git` at any command position (`readonly_bash.command_invokes_git`), which falls through to the surface's own approval; the only auto-approve under `classifier_only` |

`classifier_only` skips every grant row (each grant body steps aside, after resolving the owner app as before). `gate_tier_problems` checks the table when
the module loads; an unsound table is not raised at import (that would fail every
test at collection, the one naming the problem included) — `judge` refuses every call
with `GATE_TABLE_UNSOUND_REASON` instead. `SHELL_DENY_TIERS` is the table's shell
projection (`sensitive-bash`, `exfil`, `deny-rules`) written out:
`scripts/deny_diff.py` reads it with `ast.literal_eval` from the tree the harness runs
from, never from a tree it classifies, and the security-conductor's `verify_fix.py`
keeps an equal copy because it runs as a synced skill file. `test/test_gate_tiers.py`
pins the order, the soundness check, one scenario per row and every deny under every
grant, and pins `SHELL_DENY_TIERS` to the projection.

New work goes to the owner of its responsibility. A new gate check is a tier body in
`gate_tiers` plus its row in `GATE_TIERS`, placed by kind; a new fact about a call is a
`ToolCall` field filled by `from_event`. A new module-level value goes here; a new
`HookManager` method goes to `hook_manager`, a new store method to `script_hooks`, and
a new result or config type to `hook_types`.

### Script hooks (`ScriptHook`, `run_script_hook`) — the shell per platform

A script hook's `command` is a single shell command line stored in
`~/.kiro/crew/hooks.json`. It runs in that platform's native shell language, and
a hook is therefore **not portable across platforms**. A Hooks-page tool hook's matcher may list plain tool names separated by `|`, each matched on its own beside the whole matcher (`tool_identity._hook_matcher_alternatives`, read by the fire, the KAS hooks list and the KAS projection's coverage), so `fs_write|execute_bash` meets either tool and a call titled with the same text (the shell command `ls|wc`) still meets `ls|wc`. Read whole, `fs_write|execute_bash` is a literal naming no known tool, so the projection covers every gateable capability for it. A matcher holding a glob character (`*`, `?`, `[`) or a space is not split: its parts would meet calls its author never named (`*|sh*` would hold `*`). Spec hooks and `~/.kiro/hooks` files keep kiro-cli's matcher rules, which refuse `|`; the approve, deny and confirm lists keep `_tool_matches`, where a `|` meaning would widen a saved pattern. A stored PreToolUse hook's tool matcher is compared with every name the call is known by (`hook_dispatch.pre_tool_match_names`): its title, its trusted identity and the kiro-cli names the harness's own id for the call stands for, so `execute_bash` meets KAS's `run_command`, goose's `shell`, opencode's `bash` and claude's `Bash` (`acp/harness_tool_names.py`; on claude the id is the name the adapter stamps in `_meta.claudeCode.toolName`). A stored hook whose `matcher` is set and is not text (a hand-edited list, number or object) loads as written, with a warning naming it, and a save keeps it, but `ScriptHookStore.fire` never runs its command, since running it would widen it to every call: on PreToolUse it blocks the call with a reason naming the row (a gate with no verdict blocks), and on every other event it is skipped. A falsy one (`null`, `0`, `[]`) is no matcher at all. `ScriptHookStore.fire` also runs a caller's never-persisted `extra_hooks` (an agent spec's own `hooks` on a backend that cannot run them, `agent_sdk/spec_hooks.py`) after the stored ones, through the same matcher, gate and spawn, in `extra_hooks_cwd` (the session's workspace), and their payload's `cwd` says so. On AgentSpawn and UserPromptSubmit, whose output goes into the prompt, an extra hook whose `command` is the same string as that of a stored hook that already exited 0 with output in the same fire is skipped, so a script that is both a Hooks-page hook and an agent spec hook, such as an autoimported `~/.kiro/hooks` script, is injected once, as the stored hook, with the stored payload. A stored copy that was refused, failed or printed nothing leaves the spec copy running. On PreToolUse, PostToolUse and Stop both copies still run: each gets other input (tool names, payload fields, cwd), and its result can block the call, act on the tool's output or start another turn. The match is literal, and an autoimported script's command is its full path with every symlink resolved, so a stored hook matches it only when its command is exactly that path; the same script named with `~`, through a symlink or as `bash <path>` still runs twice ([decision](../../decisions/2026-11-28-a-script-that-is-a-saved-hook-and-a-spec-hook-is-injected-once.md)). An object-form spec hook's `max_output_size` rides on the in-memory `ScriptHook.max_output_size` (never saved, like `spec_origin`), and `run_script_hook` cuts that hook's stdout to that many UTF-8 bytes after redaction, with the truncation marker; `0`, the value for every other hook, leaves only the 64 KiB stream cap, which also clamps a larger value. Its `cache_ttl_seconds` is not honoured, and the conversion logs that once. Their tool matcher is written in kiro-cli's tool names, so the caller passes `extra_hooks_tool_names`, the names the harness's own id for the call stands for. An agent spec's own hook (`spec_origin` `user` or `project`) reads the stdin names kiro-cli's V2 engine, the one Crew runs on, gives every spec hook (`spec_hooks.kiro_cli_hook_payload`): a camelCase `hook_event_name`, `tool_name` as kiro-cli's full name (`shell`, `read`, `write`, `subagent`, or `@server/tool`), `tool_tags`, and `assistant_response` beside `assistant_text` on Stop. A `~/.kiro/hooks` file hook (`user_file`) was written for KAS and keeps the PascalCase event and the first `extra_hooks_tool_names` name; stored hooks keep their names too. `run_script_hook` asks the `events` governance check about the event in the store's PascalCase either way. A dashboard turn, a subagent run and a channel bot's turn (`messaging/tool_hooks.py`) pass them on PostToolUse as on PreToolUse: the id the call's permission request stated, else, for a call its frame classified as a shell command, KAS's shell tool (`spec_hooks.post_tool_hook_tool_id`), kept beside the call's canonical tool name and trusted MCP server so an `@server/tool` matcher still meets an MCP call (`spec_hooks.PostToolIdentity`, recorded per call in `_ChatTurn._pending_tool_ids` and the run's own map), because KAS's `tool_call` frame names no built-in tool and titles it in prose; a call nothing names keeps title matching. The first request that states an id names the call, and no later request under the same call id renames it (`PostToolIdentity.requested`, in `agent_sdk/spec_hooks_post_tool.py`): KAS raises one request per consent round under the call's id (`_meta.kiro.consentRound`), and a later round states the tool that round asks about, so a shell call that also reads its directory asks as `run_command` and then as `list_directory`; named by the last, the finished command would meet no `execute_bash` hook. A channel turn keeps the harness-written name its Hooks-page matchers meet the same way. claude's `tool_call` frames carry no tool id either, so on claude, where Crew fires every spec hook event but PreToolUse (`ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS`), a call that asked permission is named by the id its request stated (`claude#Edit` meets an `fs_write` matcher), and a call of kind `execute` that did not ask is named by the same shell fallback and meets an `execute_bash` matcher. codex is the other backend in that set alone. Under the `read-only` mode Crew sets, most codex calls ask no permission, so the `tool_call` event names the call itself (`harness_tool_id`, stamped by the session update parser and the direct client on codex only). The name comes from codex's row in `HARNESS_TOOL_TABLES` (`CODEX_TOOL_IDS_BY_KIRO_TOOL`, the model tools codex-acp 2.3.0 offers), read off what codex-acp writes and never off the title, which is a command or prose (`tool_call_identity.codex_tool_name`): a top-level `name` (`exec_command`, `write_stdin`), kind `edit` as `apply_patch` (codex's file change), kind `search` with `rawInput.type` `webSearch` as `web_search`, and kind `read` or `search` with no `rawInput`, or kind `execute`, as `exec_command`, since codex has no read or search tool and those are commands it parsed. So `codex#apply_patch` meets an `fs_write` matcher and `codex#exec_command` an `execute_bash` one (a `cat` included). `view_image` gets no name, because codex-acp reports it as one `tool_call` frame that is already `completed` and sends no update after it, so the turn gets no result to fire a PostToolUse hook on. An MCP call, which codex-acp also sends as kind `execute` but marks `_meta.is_mcp_tool_call`, gets no codex name, is classified as not shell and keeps its `@server/tool` names. A `postToolUse` matcher for a kiro-cli built-in outside the codex row (`fs_read`, `grep`, `glob`, `web_fetch`, `use_subagent`, `code`) meets no built-in codex call, so a new codex chat session gets a notice naming it, and a subagent, task-runner or cron turn names it as `hooks.postToolUse[<matcher>]` in the keys its notice lists (`spec_hooks.post_tool_matchers_no_builtin_meets`). Both notices say the hook still runs after an MCP tool with the same name, because the matcher meets an MCP call's bare tool name (`hook_dispatch.pre_tool_match_names`). Both fire PostToolUse once per call, on its terminal result (`tool_final`, or a status in `TERMINAL_TOOL_STATUSES`): a progress frame that carries partial output, as opencode sends, neither fires it nor retires the call's name. Every event kiro-cli runs a spec hook for (`agentSpawn` on the session's first turn, `userPromptSubmit`, `preToolUse` once per call at its permission request, `postToolUse`, `stop`) is pinned through a real `chat_runner._run_chat` KAS turn by `test_kas_spec_hooks_turn_loop.py`. The approval card adds no PreToolUse fire, for spec hooks and Hooks-page hooks alike: a call the gate (`HookManager.on_tool_call`) passes to the card had its PreToolUse fire at the gate, before the card, and approving the card does not fire it again (`_ChatTurn._pre_tool_hooks_fired`, set by that fire and reset at the start of every permission request's decision). On a backend in `ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS` that leaves one fire per call. On any other backend, kiro-cli among them, a Hooks-page hook also gets the informational fire on the call's `tool_call` frame (`dashboard/chat_turn/tool_rows.py`), so a call there that asks permission meets it twice, at the frame and at the gate. A deny-rules override card is drawn before the gate's fire and a host with no context builder never runs the gate, so those calls fire PreToolUse once, on the approval. The shells:

| | Shell | Env var in a command | Quote grouping |
|---|---|---|---|
| POSIX | `/bin/sh -c <command>` | `$KIROCREW_HOOK_EVENT` | `'…'` and `"…"` |
| Windows | `%ComSpec% /c "<command>"` | `%KIROCREW_HOOK_EVENT%` | `"…"` only (cmd.exe gives `'` no meaning) |

Both platforms receive the same `KIROCREW_HOOK_EVENT` / `KIROCREW_HOOK_CONTEXT`
env vars and the same hook-event JSON on stdin.

**A failed hook is logged once, by `fire()`.** A hook command whose exit is
neither 0 nor 2 logs one WARNING, `Hook <name> (<event>) failed: <failure_detail>`;
exit 0 and exit 2 log the INFO `Hook <name> (<event>): <status> in Nms (exit=N)`.
The SessionLaneChanged runner (`_run_one_lane_hook`), which calls
`run_script_hook` without `fire()`, logs the same WARNING. Callers decide what
the failure blocks, allows or injects and do not log it again: the spec-hook
PreToolUse "tool allowed" lines are INFO records of the gate's decision, and the
dashboard turn logs a blocked Hooks-page PreToolUse call's block, at ERROR. Pinned
by `test/test_script_hook_failure_warning.py`.

**`KIROCREW_SESSION_MODEL`** is the model the firing session runs on, passed to
`fire()` as `session_model` and set on every hook that fire runs, stored and
`extra_hooks` alike; a spec hook kiro-cli runs itself is outside that fire and
does not get it. A dashboard chat turn passes `engine_fallback.hook_session_model`,
read at fire time (`turn_spec_hooks._fire`, and the tool-call frame's
`fire_tool_hooks` in `tool_rows`), so a live pick or a fallback swap reaches the
next hook. It starts from the provider's public `served_model`. Inside a prompt
(PreToolUse, PostToolUse, Stop) the engine's turn-scoped hop wins, since a
pinned `served_model` still names the pin, even on Auto. Before a prompt
(AgentSpawn, UserPromptSubmit) a hop still standing gives way to the model it
moved off, as `begin_prompt` restores it. `auto`, and no model reported yet,
leave the variable unset. Channel
turns, subagent runs and the other `fire_tool_hooks` callers pass none. The name
is Kiro Crew's own: kiro-cli defines no model variable, unlike `KIRO_SESSION_ID`.

**`prompt` is the turn's message, not the prompt built for the model, on a dashboard
turn and on a channel turn that runs the Hooks page's hooks.** The dashboard turn
fires `UserPromptSubmit` on `turn.message`
(`src/kiro_crew/dashboard/chat_turn/turn_dispatch_gates.py`): the user's text plus
any Kiro Crew text `_turn_build_prompt`
(`src/kiro_crew/dashboard/chat_turn/prompt_assembly.py`) put before it, which can
be long, such as `take_turn_context`'s background context, the `[from: ...]` line
of `shared_crew/attribution.sender_line`, `build_cancelled_turn_preamble`'s
cancelled turn or a subagent delivery-failure notice. It reads `turn.message`, not
`full_message`, so the context build's output (the agent prompt, rules, memory and
session context) never reaches it, nor do the `[Hook context]` block and the
prefixes added after the fire. A spec `userPromptSubmit` Kiro Crew fires on a
backend in `ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS` reads the same text. A
channel turn that runs the Hooks page's hooks (the operator's own conversation,
such as a Slack 1:1 DM, `slack/script_hooks.runs_script_hooks`) hands its
`ScriptHookTurn` the sender's message, so there too both read that message, never
the prompt built for the model. A channel turn those hooks do not run for (a Slack
channel or group DM, a room or guest turn under `minimal_context`, an autonudge or
monitor wake) has no `ScriptHookTurn` of its own: `TurnDriver` fires the agent
spec's hooks alone through
`ScriptHookTurn(self.audit_session_key, message, store_hooks=False)`
(`messaging/driver.py`), where `message` is the prompt the backend receives, which
`messaging/script_hooks.py` documents as deliberate. On those turns the spec hook
reads Kiro Crew's context on every backend that fires it.

A spec hook kiro-cli runs itself is outside both fires. On kiro-cli's v2 engine (the
Kiro CLI harness, `ACP_BACKEND_KIRO`, which is in neither spec-hook set) kiro-cli
runs the spec's `userPromptSubmit` on the text block Kiro Crew sends
(`acp.prompt_blocks.build_prompt_blocks`), on every turn, so that hook's `prompt` is
the turn message Kiro Crew built around the typed message, never the typed message
itself. What that message holds depends on the turn. A session's first turn carries
the session-start context: `[AGENT SYSTEM PROMPT]` and `build_session_context`'s
critical rules, memory and session context, which `context_assembly/turn_message.py`
adds only under `is_new_session`. The first turn after a confirmed compaction gets
the agent contract, the critical rules (same opt-out as session start), memory
index, skills and lessons back (`context_assembly/turn.post_compaction_parts`),
never the rest of `build_session_context`. A `minimal_context` turn (a shared or
guest channel turn,
a minimal cron) gets the minimal session start and, after a compaction, only the
contract and the reply-style preferences back, so no rules or memory at either
point. A warm turn carries per-turn lines instead (the runtime refresh, the active
model, folder steering and the like) and the prefixes above.
This is documented, not changed, while v2 remains: kiro-cli runs the field itself,
so it stays out of both sets, and the case ends when kiro-cli removes v2 and the
Kiro CLI harness goes with it
([2026-10-28 decision](../../decisions/2026-10-28-a-kiro-cli-choice-runs-on-kas.md)).
The user-facing statement and its remedies (a Hooks-page hook, or `kiro-cli update`
so a Kiro CLI choice runs on KAS) are in
[steering-and-hooks](../../../src/kiro_crew/docs/steering-and-hooks.md#kiro-cli-hooks-that-survive-an-update).

**`tool_input` is the call's structured params, redacted as the approval card
redacts them.** The invariant: a hook never sees more than the approval card shows.
Every PreToolUse fire -- the dashboard permission arm (`tool_approval.py` and the card's
own approve in `permission_prompt.py`), the informational tool-call fire
(`hook_dispatch.fire_tool_hooks`, the channel turn's `messaging/tool_hooks.py` included)
and the subagent, task-runner, channel, CLI-chat and cron gate (`hook_dispatch.permission_pre_tool_block`)
-- builds it through
`hook_dispatch.hook_tool_input` from the event's `raw_tool_params` dict, the same
source the built-in tool policy judges (`AcpEvent.shell_command`). The params are dumped
and redacted exactly as the tool-call parser (`session_update_parser.py`) builds the
card's input text: `json.dumps(..., indent=2)`, then the tool-row scrub
(`agent_sdk.tool_row_text`, the same `redact_text` the card uses) over the whole text,
once; params that do not serialise give no `tool_input`. One pass over the whole text keeps every pairing a rule
needs: a header name beside its token (`"Authorization": "Bearer …"`), a listed
credential name such as `password` or `api_key` beside its value (a number included),
or an access-key ID beside its secret in a sibling field or list element. The loaded
credential policy's own patterns (`redact_via_context`) then run over that same text;
they only mask more, so the hook can see less than the card, never more. When the
redacted text parses to an object, a last `redact_via_context` pass scans every string
value and key in its nested dicts and lists. It catches credentials inside JSON file
content whose quotes the dump escapes, without breaking the parsed object. The
result is `tool_input`. When the text does not parse to an object (a
mask replaced a number, or an unterminated private-key block's mask ran to the end of
the text), the payload carries no `tool_input` key, and the display text is not parsed
in its place. The caller's dict is not rewritten, and keys stay as they are unless a
key is itself a credential. Hook scripts therefore see redacted input
(`test_acp_client_tool_hooks.py::test_pre_fire_redacts_credential_in_tool_input` pins
it): a credential in a command arrives as `[REDACTED: credential]`, and a URL keeps its
shape with only the secret value inside it masked. This scrub is not one of the owner's
redaction seams, so it runs inside `always_scan()` whatever the redaction setting says,
and it masks every word the display path masks
(`test_nothing_the_display_path_masks_reaches_the_hook` checks each case of
`redaction_structured_cases.secret_cases`). An edit's display text is the approval
card's diff, not the params, so only an event with no `raw_tool_params` falls back to
parsing the already-redacted display text, and text that does not parse is logged at
warning on `kiro_crew.hooks` rather than dropped silently. Pinned by
`TestHookToolInput` (`test_fire_tool_hooks.py`) and `TestHookToolInputFromRawParams`
(`test_dashboard_approval.py`).

**`tool_response` on PostToolUse.** Every site that fires `PostToolUse` (the ACP
client, a dashboard turn, a channel turn, a subagent run) builds `tool_response` with
`hook_output.bounded_hook_output` from the redacted full output: `output` cut to its
first 2,000 characters, `truncated`, and `output_length`, the length it was cut from.
The hooks Crew runs in kiro-cli's place (the `extra_hooks`: an agent spec's own, the
bundled `kirocrew` audit hook and an autoimported `~/.kiro/hooks/*.sh` script among them,
and a `~/.kiro/hooks/*.json` file) are the exception, as kiro-cli hands the hooks it runs
the whole result: the three sites that run them (a dashboard turn, a channel turn, a
subagent run) also pass
`ScriptHookStore.fire(extra_hooks_tool_response=hook_output.spec_hook_output(...))`:
`output` the same redacted text uncut, `output_length` its length, and `truncated` the
event's `hook_tool_output_cut`. The two ACP result builders a terminal tool result comes
from (`_build_tool_result_event`, `AcpClient._extract_tool_call_update`) keep only the
first `session_directive.MAX_TOOL_RESULT_CHARS` of the redacted result in `tool_output`;
when that cut it, they also keep the redacted result up to
`hook_output.SPEC_HOOK_OUTPUT_CHAR_CAP` (30,000) in `hook_tool_output`, and set
`hook_tool_output_cut` when that bound cut it too. `providers.acp_turns._to_llm_event`
and a KAS child's finished call carry both on. Where `hook_tool_output` is set, the three
sites hand the `extra_hooks` that copy, with the site's own redaction, in place of the
held text; the chat's tool row, the stored output and the Hooks-page hooks keep the held
text. On the dashboard's own call the copy also loses the MCP App render marker, as the
tool row's text does (`mcp_apps_render.strip_marker`), and a frame a session directive
consumed or rewrote keeps its processed text, with `truncated` true when the hold cut
the result. Pinned by `test_a_spec_post_tool_use_hook_gets_the_whole_redacted_output`
(`test_kas_spec_hooks_channel_turn.py`),
`test_a_result_past_the_acp_hold_keeps_a_longer_copy_for_spec_hooks`
(`test_acp_client_tool_call_updates.py`) and
`test_a_spec_hook_gets_a_result_the_acp_hold_cut_whole`
(`test_dashboard_post_tool_truncation.py`).

**Attribution keys in the stdin JSON.** Beyond `hook_event_name`, `cwd` and the
event's own fields (`prompt`, `tool_name`, `tool_input`, `tool_response`,
`assistant_text`), `ScriptHookStore.fire()` stamps these only when the caller
supplies them, so a hook reads them with a default:

| key | meaning |
|---|---|
| `session_key` | the firing session's **own** key (`dashboard:<slot>`, a channel key) — the field for per-session attribution and the governance scope on a top-level turn |
| `subagent_id` | present **only** on an event fired by a spawned subagent; its id |
| `parent_session_key` | present only on a subagent's event: the session that spawned it (it is that session's governance scope) |
| `agent_role` | the agent template the firing session runs |
| `session_id` | on an `extra_hooks` (agent spec) hook only: the firing session's ACP session id, under the stdin key kiro-cli's own hook payload uses, on every event Crew fires them on for a dashboard chat turn, a subagent run, the task runner's PreToolUse gate (`tool_permission.SpecHooks`), or the PreToolUse gate an agent-channel member, a native Slack turn, `kirocrew chat`, a sub-agent report turn in its parent's session, a plain Slack auto-nudge, a workflow agent step, a task run's planning, review or lesson turn, a webhook agent turn, an eval scenario turn, an app's agent turn, a read-only Side Chat or reply-thread turn or (where its governance lets script hooks run) a heartbeat task asks before any approval (`channel_spec_hooks.pre_tool_refusal`). A subagent's hooks get the child's own id, read from its client when they fire; a call a harness-native nested child makes carries the id of the session it ran under. Also set as `KIRO_SESSION_ID` in that hook's env, the env name kiro-cli uses. Absent (and the env var unset) before `session/new` and on stored hooks |
| `acp_session_id` | the same value as `session_id`, present exactly when it is; the key the first KAS release of this field used, kept for hooks written against it |
| `replay` | on a dashboard chat's `UserPromptSubmit` only: `true` when Kiro Crew sends the prompt again, unchanged, after the prompt hooks already ran for an earlier attempt of it; absent otherwise. When it is set and when not: [injected-messages](../common/injected-messages.md) |

A human's dashboard turn therefore carries `session_key` and no `subagent_id`.
A hook deciding "did a person type this?" keys on `subagent_id`; it must not
read `parent_session_key` as a subagent marker and equally must not expect it
on a top-level turn. Before `session_key` existed the dashboard runner reused
`parent_session_key` for its own key, which made every composer turn look
spawned to a hook written against this table.

**A hook subprocess inherits only an allowlisted slice of the gateway
environment, not the whole of `os.environ`.** The gateway process holds
credentials (provider API keys, tokens) in its environment; copying that wholesale
into every hook command would hand an untrusted shell line those secrets. The
allowlist (`_HOOK_BASE_ENV_KEYS` in `hooks.py`) preserves only what a hook
legitimately needs — `PATH`/`PATHEXT`/`COMSPEC`/`SYSTEMROOT`, the home/profile and
`KIROCREW_HOME` data-home vars, temp-dir and locale vars, and TLS-trust
(`SSL_CERT_*`, `NO_PROXY`) — plus the hook-metadata vars set last (`KIROCREW_HOOK_*`,
and `KIRO_SESSION_ID` / `KIROCREW_SESSION_MODEL` when known).
`HTTP(S)_PROXY` is deliberately dropped (it commonly embeds userinfo credentials).
The consequence for operators: a hook that relied on an ambient var outside that
set (e.g. `VIRTUAL_ENV`, `PYTHONPATH`, `JAVA_HOME`, `AWS_PROFILE`, nvm/pyenv vars)
runs fine in a terminal but fails once fired as a hook; the fix is to add that key
to `_HOOK_BASE_ENV_KEYS` by name — the allowlist is fail-closed by design.

**Windows spawns through `asyncio.create_subprocess_shell`, not an argv.** cmd.exe
must receive the operator's command line verbatim: an argv spawn of
`["cmd", "/c", command]` routes it through `subprocess.list2cmdline`, which
backslash-escapes every quote the operator wrote, so an ordinary
`"C:\Program Files\Python\python.exe" -c "print(1)"` reaches cmd.exe as
`\"C:\Program Files\…\"` and fails with *"is not recognized as an internal or
external command"*. `create_subprocess_shell` formats `%ComSpec% /c "<command>"`
with no argv escaping — the same parse the operator gets typing the line at a
prompt, and the only form under which both `%VAR%` and a literal `%` behave as
written. The shell spawn is guarded on `wrap_argv` + `cgroup_scope_argv` having
been no-ops; if a wrapper ever prepends anything the code falls back to the argv
path, choosing isolation over quoting fidelity.

**Neither Windows spawn opens a console window.** The shell spawn and the argv
fall-through both pass `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`
(`platform_compat._SUBPROCESS_NO_WINDOW`, `0` on POSIX), so cmd.exe, a console
program, gets a console with no window whatever console the gateway has. Without
the flag the gateway's start decides it. The desktop shell (Node's `windowsHide`
with no inherited stdio) and the detached restart (`_spawn_detached_gateway`)
give the gateway a hidden console, which a hook inherits; a gateway started from
a terminal shares that terminal's console. A gateway with no console (started by
`pythonw`, or by a launcher that passes `DETACHED_PROCESS`) makes Windows allocate
a new console per hook: CPython's `Popen(shell=True)` hides that console's
window with `STARTF_USESHOWWINDOW` + `SW_HIDE`, and the argv fall-through passes
no such hint, so its window would show and could take the focus. With the flag the
hook's own console children share its windowless console; stdin stays the pipe
the event JSON is written to, and `CREATE_NEW_PROCESS_GROUP` keeps the tree
`taskkill /T`-reapable. This holds for every hook `run_script_hook` spawns:
Hooks-page hooks, an agent spec's `extra_hooks` and the dashboard's hook test. A
spec hook kiro-cli runs itself is spawned by kiro-cli, outside Kiro Crew. Pinned
on every platform by `test_a_windows_hook_spawn_opens_no_console_window`.

On Windows both wrappers are pass-throughs whenever they return at all — there is
no sandbox backend and no cgroup v2 — but `wrap_argv` **fail-closes** rather than
passing through where that is what the host resolves to. On Windows an
undeclared key resolves to allow, so a script hook runs unconfined by default
(as script crons and Papyrus do); where the operator declared
`agent.sandbox_allow_unsandboxed_exec=false`, or a governance
`sandbox.min_level` floor is pinned, the hook's `SandboxUnavailableError`
surfaces as the result's `error`, naming the setting.

A slow fire logs one WARNING (`hook_fire_timing.py`). When one hook's fire in
`ScriptHookStore.fire`, from its matcher to its verdict, takes 1 s or more
(`SLOW_FIRE_WARN_MS`), the line `Slow hook fire: <hook> (<event>) took <n>ms: ...`
names every phase in order: `matcher`, `gov_capability`, `gov_event`, `gov_hook`,
`deny_list`, `prepare`, `spawn`, `communicate`. Each thread-pool hop is split into
`wait` (until a pool worker started it), `run` (in the worker) and `resume` (until
the event loop resumed the fire), so a busy pool or a stalled loop shows apart from
slow work. Those hops (`matcher`, the three governance checks, `deny_list` and
the status write's `persist`) run on the hook path's own bounded pool
(`hook_hop_executor`, threads `mc-hookhop`), never on the loop's default
executor, so a burst of unrelated default-executor work is not paid once per hop
per hook before a tool call is approved; every check still runs for each hook.
`prepare` runs in the caller's context on its own small pool
(`hook_prepare_executor`, threads `mc-hookprep`), apart from the hop pool.
`other` is the fire's time outside every phase, and `gc runs` counts the
collector's runs per generation (`0/1/2`) during the fire. A matcher that does not
match ends that hook's fire and logs the same way when it was slow. The `hooks.json`
status write after the fire's hooks is timed the same way and logs its own line,
`hook status write`, when it alone takes 1 s. A faster fire logs nothing, and a
direct `run_script_hook` call (the dashboard's hook test) is not a fire and never
logs one.

An event's whole fire logs one more WARNING, so hooks that are each under 1 s
still show when together they hold a call for longer. When one `ScriptHookStore.fire`
call in which at least one hook ran (every matched hook, then the status write)
takes 1 s or more, `EventFireTiming` logs
`Slow hook event: <event> took <n>ms; hooks=<count>: <hook>=<n>ms, ...; other=<n>ms`.
`other` is the time in no hook that ran: matchers that did not match, the
bookkeeping between hooks, and the status write. A fire cancelled while a hook's
script runs logs it too, as the per-hook line does; a hook cancelled before that
(in its matcher, or in a skills-only hook's governance check) does not count as
one that ran. One hook that is slow alone logs both its own line and this one. An
event in which no hook ran never logs it. The per-event line changes no hook's
behaviour, order or verdict. `test_hook_fire_timing.py` pins both lines on both
sides of the threshold.

### `safe_read_file(path: str, *, canonical_gate: bool = False) -> str`

Central guarded file read. Resolves the path via `expanduser().resolve()`, checks against
`is_sensitive_path()`, and raises `PermissionError` if blocked. All file reads outside of
kiro-cli tool calls must go through this function — never call `is_sensitive_path()` inline.

`canonical_gate=True` judges the path this function resolved with
`security.canonical_path_refusal()` before the open, and the opened descriptor's kernel
path with `security.is_sensitive_canonical_path()` after it. Both pick the gate by the
calling thread: inline off the event loop, with no `mc-pathres` submission, and the bounded
gate on it. The gate list is the same either way. It is for a read on a worker thread
whose pool submissions would queue ahead of the loop's own checks, or whose stall cooldown
would skip a readable file. Its callers are the materialized-agent snapshot scan
(`config/loader_snapshots._scan_materialized_index`) and the MCP config reader
(`mcp_discovery_config._load_mcp_json_by_source`), so a cooldown cannot empty the MCP
scopes and the mutes they hold.

`safe_read_file_bytes_nolink(..., canonical_gate=True)` takes the same keyword. It passes it to
`validate_file_path` / `screen_file_path` for the `realpath` they compute, and judges the opened
descriptor's kernel path (the identity check and the within-root checks) the same way. The
identity comparison itself is unchanged. Its caller is `agent_capabilities._read_spec`, the
spec read behind the member start and the Capabilities pane.

When one of the tests `safe_read_file_bytes_nolink` runs on the opened file refuses it, it logs
which at DEBUG on `kiro_crew.hooks`: `validated read refused: reason=<word> nlink=<link count>`,
with the word one of `not_regular`, `hardlink_not_admitted`, `name_mismatch`, `fd_path_unknown`,
`outside_root` or `sensitive`. Each reason is logged once per process, counted only while DEBUG
is on (`hooks._VALIDATED_READ_REFUSALS_LOGGED`), and no line carries a path, a name or file
content. An I/O error during the read and the size cap are not tests and log nothing here.

### `safe_read_file_internal(read_id: str) -> bytes | None` (audited carve-out)

A narrow, hardcoded allowlist (`_INTERNAL_READ_ALLOWLIST`) lets specific **system-internal**
readers read an otherwise-sensitive path (today only the kiro-cli SSO token, read to call the
CodeWhisperer `GetUsageLimits` API that powers the dashboard credit pill). It re-checks
`is_sensitive_path()` (defense in depth), emits an SEL audit on every outcome, and is
**fail-closed**: a `success` read whose audit cannot be recorded synchronously (`critical=True`)
returns `None` instead of the bytes — a `logger.warning` is not itself an audit. Credential-bearing
paths that are *not* sensitive (e.g. the kiro-cli SQLite auth store under `~/.local/share`) use the
sibling `emit_internal_read_audit(read_id)` — same audit + fail-closed contract, gated by its own
`_AUDIT_ONLY_READ_IDS` registry. Adding an allowlist entry is a security-review event; the bytes
never reach an LLM/agent surface.

### `SessionLaneChanged` — board-lane transitions (`dispatch_session_lane_changed_bulk`)

`SessionLaneChanged` is a fired hook event: it is in `HOOK_EVENTS`, which is the
promise that something calls `fire`, and in `ALLOWED_HOOK_EVENTS`, which is the
authoring vocabulary. It is absent from `_VALID_HOOK_EVENTS`, and stays absent:
that is kiro-cli's own closed enum, and a spec carrying a key outside it does not
load. The sets are therefore not the same size: `_VALID_HOOK_EVENTS` carries the
five turn-lifecycle events, `HOOK_EVENTS` carries those five plus this one, and
`ALLOWED_HOOK_EVENTS` carries twelve -- the six, plus the six Kiro Agent triggers
in `hooks.HOOK_EVENTS_KAS_ONLY`. A test pins all three memberships together with
this rationale, so the divergence cannot be "fixed" by syncing them.

**It is the one member of `HOOK_EVENTS` whose call site is not a turn boundary.**
The other five fire from the session lifecycle; this one fires from the dashboard's
tag writers, which is why its emit sites are inventoried below rather than left to
be inferred.

**The dashboard's event picker offers it.**
`website/src/pages/hookEventWireValues.ts`'s `EVENTS` is `HOOK_EVENTS_ALL` in
order, pinned by
`test_hook_events_kas_triggers.py::test_the_picker_offers_every_authorable_event`.
The authoring surface and the vocabulary are the same set: while nothing fired the
event the picker withheld it, because choosing it bought a label rather than a
trigger, and that withholding was removed with the emitter rather than narrowed.

A hook on it **arms like any other fired event**. It is outside
`hooks.HOOK_EVENTS_KAS_ONLY`, the set the store reads for its activation contract,
so it honours the caller's `enabled` on all three write paths -- `create`, `update`
and `toggle`. It **takes a matcher** too, against the token grammar below. Both
were refused while nothing fired it, so that the change which started firing it
could not inherit a pre-authorised command or a filter written against an
unspecified payload; the emitter lifted both together with the grammar it
implements.

**A row saved against this name is not lost if the name ever changes.** If it
changes, splits or is withdrawn, a hook stored against it stops loading -- it is
outside `HOOK_EVENTS_ALL`, which the loader gates on -- but it is **not erased**:
`_load` keeps the row in `_unparsed_hook_entries` and `_save` writes it back, so the
row stays in `hooks.json` and runs again if the name returns. The warning it logs is
`Skipping unparseable hook entry`, whose traceback carries the raised
`hook entry <id> has an invalid event <event>`, so the operator can find the row to
rename. The upper bound on a rejected name is therefore a hook that does not run and
a row to rename by hand, not lost work. What such a row cannot be is ARMED, which is
what the refusals above buy.

**The emit sites, and the ones that stay silent.** Three writers dispatch, all of
them under a dashboard request, which is what `_lane_dispatch_is_permitted`
checks: `api_chat_slot_tags` and `api_chat_slot_drop` (`dashboard/chat_tags.py`),
and the folder-tag inheritance in `api_chat_slot_create`
(`dashboard/chat_api/slot_create.py`). The third is the site a two-handler design
misses: `validate_folder_tag_ids` screens a folder tag id's shape and vocabulary
but not its `status` field, so a new session filed into a folder whose tags include
a lane enters that lane with neither tag route running. It fires once the create
has passed its last refusal, with the tags the session held before the inheritance
as `before`; an already-open session addressed by name inherits nothing, so it
fires nothing.

Each dispatch runs AFTER its write has CONFIRMED persisted, and two failure shapes
are kept silent rather than one. A refusal without writing (the session was deleted
or rebound) never reaches the dispatch: both tag routes roll `slot.tags` back (the
tags PUT answers 409, the drop its 200 `ok: false` rejection), and the create
answers as it would have. A
lock timeout or I/O error is the shape a return value cannot report:
`save_slot_off_loop`'s default `best_effort=True` catches it, marks the slot dirty
for the periodic flush and returns `True`, a return its own docstring says "does NOT
prove a committed write" -- so the tag handlers, and the create when it inherited a
tag, take the confirming mode through `_persisted_tag_write` and re-arm that flush
themselves. The acknowledged edit is
still retried and the response unchanged; what changes is that the handler can tell
a committed lane move from a lost one, and holds the hook back for the second.

Silent, deliberately: load-time reconstruction (`chat_persistence.py`,
`chat_handlers.py`), which would replay the whole tag history on every restart and
read every existing Done as just-entered; the two `slot.tags.append` sites in
`surface_channel_session` (`channel_slots.py`), which have no dashboard caller and
so no authorization answer yet; and `chat_auto_tag.maybe_auto_tag`, which never
writes a status tag by construction. The RFC's write-surface table in
`docs/request-for-change/rfc-session-tag-change-event.md` carries the full
inventory and the closing order for the two that remain.

Fires when a chat session's **status** tags change through a session-level tag
transition, so an automation can react to a board lane transition as it happens
rather than on a timer.

**What it buys, stated exactly: latency, not the removal of reconciliation.**
Reaction is no longer bounded by a poll interval, and the delta is computed once
here instead of by every consumer. It does NOT retire the polling loop for a
subscriber that needs certainty: the RFC states the v1 delivery bar this event
ships under, and it does not promise every arrival, so such a subscriber still
re-reads the board. A subscriber that can
tolerate a missed transition can drop its timer; one doing irreversible work
cannot, and gains only latency.

**What counts as a status tag, stated once.** `_status_tag_ids`
(`hook_runtime/hook_dispatch.py`) resolves each id in the live vocabulary and keeps it when
`tag.get("status")` is truthy — plain truthiness — the same test the drop path's
mutual-exclusion strip in `dashboard/chat_tags.py` uses. The rule is deliberately the rule the board ALREADY uses:
the tag manager's lightning toggle reads `!!t.status`, and `GET /api/chat/tags` serves the
field as stored. So any value Python calls truthy is a lane, including a hand-edited
`"status": "false"` (a non-empty string), and only an absent field, `false`, `0` or `""` is
not. A stricter predicate would read better in isolation and would RECLASSIFY such a tag from
a lane to an ordinary one — silently un-stripping it on the drop path, where the board still
draws it as a column — so the narrowing is left to whatever change owns board behaviour. This
one adds an event.

**Why the name is LANE-scoped, not tag-general.** The event name is the one part of
this surface that can never be corrected: once a hook subscribes, renaming is a
breaking change for that hook, and unlike a payload key there is no additive way to
migrate it. The firing contract is status-tags-only, so a tag-general name would
promise more than the event delivers — and it would make the obvious future
widening (fire on ALL tag changes) a BREAKING change rather than an additive one:
every no-matcher subscriber would silently begin receiving auto-tag noise from
`maybe_auto_tag`, which writes non-status tags routinely. Under a lane-scoped name
that widening is a NEW event (`SessionTagsChanged`, still unused) beside this one,
and existing subscribers are untouched. The name was deliberately narrowed before
merge for exactly that reason; widening the contract later must add an event rather
than redefine this one.

**This section is the event's compatibility surface.** The payload keys and the matcher token grammar are what a registered hook binds to, so changing either
breaks existing hooks — they are documented here rather than left to be inferred
from the first subscriber.

**It ships with ZERO registered subscribers, and that is the cheapest moment it
will ever have.** The event name, the three payload keys and the token grammar are a
one-way door: every one of them becomes a compatibility obligation the instant a
hook binds to it, and today nothing does, so the surface is still free to change.
That is inherent to adding any hook event rather than a defect of this one — but it
is the reason the contract is written down BEFORE a subscriber exists rather than
after, and the reason the name was narrowed pre-merge. Reviewers judging this
surface should treat now as the last point at which a correction is free; the
status-only scoping is what keeps the expected future widening additive.

**Payload (stdin JSON).** All three keys are stamped unconditionally, so a hook that
always reads one never `KeyError`s on an addition-only or removal-only change:

| key | meaning |
|-----------|--------------------------------------------------|
| `slot` | the session key whose tags changed |
| `added` | **status** tag ids added by this transition |
| `removed` | **status** tag ids removed by this transition |

`added` and `removed` are **status-only**, not the raw set difference. A single tag
edit can bundle a lane change with a plain-label change, and emitting the whole
delta would put `added:<label>` in the matcher context — letting a hook match a
non-status tag, which contradicts the status-only firing contract above. There is no
`tags` key: a subscriber needing the session's full current state re-reads the live
store, because dispatch is off the request path and the board can move again first.

Filtering the delta cannot make it empty. The fire gate compares the status-only
sets, so a dispatch happens only when they differ — the symmetric difference then
holds at least one id. This is load-bearing rather than incidental: `fire` consults
a matcher only when the context is non-empty, so an empty delta would skip matcher
filtering and run EVERY hook registered for the event, the opposite of the intent.

The **delta** is the point: with `tags` alone every consumer would have to persist
its own prior snapshot to answer "was Done just added?", which moves the diffing
into every subscriber instead of doing it once here.

**Matcher grammar** (built by the module-private `_session_lane_matcher_context` in
`hook_runtime/hook_dispatch.py`, beside its only caller, the dispatcher; the
`_TOKEN_ALLOWED` allowlist it checks stays on the `hooks.py` facade with the rest of
the module state). Tokens are **direction-tagged** and carry the tag **id only**:

```
added:<id>;  removed:<id>;
```

Direction is in the grammar because the motivating case is "a session **entered**
Done"; an untagged context cannot express it, since an `<id>` matcher would fire on
leaving the lane too.

**A bare lane id matches NOTHING.** The default matcher mode is `glob` and
matching is **whole-string** `fnmatch`, so a selector must carry wildcards:

| intent            | `glob` selector   | `contains` selector |
|-------------------|-------------------|---------------------|
| entered a lane    | `*added:<id>;*`   | `added:<id>;`       |
| left a lane       | `*removed:<id>;*` | `removed:<id>;`     |
| any movement      | `*:<id>;*`        | `:<id>;`            |

**The Hooks page's form states it.** With this event in `glob` mode,
`website/src/pages/HookLaneMatcherHelp.tsx` renders the two selectors under the
matcher and an **Insert a lane** menu of the status tags (the same truthiness
`_status_tag_ids` reads) by name, which writes `*added:<id>;*` with the tag id. A
lane whose id `_TOKEN_ALLOWED` refuses is left out: the dispatcher skips that id, so
no selector matches it, and a glob id such as `*` would match other lanes. A
failed `/api/chat/tags` read renders an `ErrorNotice` in place of the menu, never an
empty one.

**Both bounds of the id are load-bearing, not decoration.** Matching is `fnmatch`
against the whole context, so a selector must pin the id at each end or it matches a
DIFFERENT lane and the hook that runs belongs to someone else — for a close-out hook,
an irreversible action on the wrong session.

- The trailing `;` stops a selector for a short id also matching every longer id it
  **prefixes**: without it `*added:abc*` fires on `added:abcdef;`.
- The leading `:` stops it matching an id it is a **suffix** of: `*abc;*` fires on
  `added:xabc;`, because that token ends with the same `abc;`. The direction-tagged
  rows get this bound for free from `added:`/`removed:`, which is why only the
  direction-free row has to spell the `:` out.

Neither bound is forgeable: `:` and `;` are both outside the id allowlist
(`_TOKEN_ALLOWED = re.compile(r"\A[a-z0-9_.-]+\Z")`), so no id can contain either. Two
generated ids are the same length `uuid4().hex[:12]` and can neither prefix nor suffix each
other, but `tags.json` is
hand-editable and legacy artifacts exist — the same path the token validator guards.

**Why the validator is an allowlist and not a separator screen.** `:` and `;` are
rejected inside an id so it cannot forge its own bounds, but refusing only the
separators still admits glob metacharacters, and the grammar is consumed by `fnmatch`:
an id of `*` would make the selector written for it match EVERY lane change and run
that tag's hook on sessions it was never registered for. Enumerating the safe
characters refuses that whole class instead of the separators that happened to be
foreseen. `.` IS admitted, because it is none of those things — `fnmatch` treats it as a
literal, so a hand-named `in.review` reaches the grammar rather than vanishing from every
matcher context. The allowlist is lower-case only, because `_context_matches` folds case and
an upper-case id would otherwise admit two spellings of one token; an id the validator
refuses is skipped with a logged warning rather than silently dropped.

**Why ids and not display names.** Emitting `added:<name>` alongside the id read
better — an author could write `*added:In_Review*` for a lane shown as "In Review" —
but it put a user-controlled string into a structural grammar and cost more than it
bought. Whitespace divides tokens and `:` divides a direction from its value, so a
name had to be escaped or one lane could forge another lane's token; a collapsing
sanitizer turned out to be many-to-one (`In Review`, `In:Review` and a literal
`In_Review` all became `In_Review`), which fires a destructive close-out hook for
the **wrong** lane, so the escape had to be injective; and the resulting spelling
(`*added:In_20Review*`) would have been frozen contract from the first subscriber
onward. Ids already select a lane, contain no separator to escape, and are stable
across renames, so a matcher keeps working when a lane is relabelled.

The sequencing is settled by the asymmetry: adding name tokens later is **additive**,
removing them later is **breaking**, and this event ships with zero subscribers — so
leaving that grammar unfrozen costs nothing today. A subscriber wanting the
human-readable label reads `added`/`removed` from the payload and resolves the
ids it finds there; the follow-up event-picker UI can resolve a name to an id when
composing the matcher.

An id is **validated, not escaped**: ids are `uuid4().hex[:12]`, but `tags.json` is
persisted state a human can edit, so an id carrying whitespace or `:` is skipped
rather than tokenized. That degrades matching for that one tag instead of splitting
into two tokens or forging the opposite direction.

**Contract limits, all deliberate:**

- **Status tags only.** `chat_auto_tag.maybe_auto_tag` writes non-status tags
  routinely and never writes status ones, so firing on every tag would make the
  event chatty for the board-lane case that motivates it while adding nothing.
- **Informational — a hook cannot veto.** Exit code 2 blocks a `PreToolUse` call;
  this event ignores it. By the time it fires the write is applied and the drag has
  happened, so a veto would make the board unusable when a hook breaks rather than
  preventing anything. A refused or rolled-back write never fires it.
- **Only ids are tokenized, and an id must match the single `_TOKEN_ALLOWED` allowlist stated above, so nothing user-controlled reaches the grammar.**
  Whitespace separates tokens and `:` separates a direction from its value, so a tag
  NAME reaching a token raw could forge either: a lane named `removed:done` would
  emit `added:removed:done` and fire a `*removed:done*` cleanup hook on a session
  that just ENTERED a lane, and `done x` would split and forge a match for a
  different lane called `done`. Escaping names was tried and dropped as a
  subtraction: the escape had to be *injective* (collapsing separator runs to `_`
  made `In Review`, `In:Review` and a literal `In_Review` share one token, firing a
  destructive hook for the wrong lane), and its spelling would then be frozen
  contract. Dropping name tokens removes that surface instead of guarding it — see
  the matcher-grammar section above for the sequencing argument. Ids are
  `uuid4().hex[:12]` and carry no separator, but are **validated** anyway because
  `tags.json` is persisted state: a malformed id is skipped, never rewritten.
- **Three event allowlists diverge intentionally.** The event is in
  `hooks.HOOK_EVENTS` (dispatchable) and `validation.ALLOWED_HOOK_EVENTS`
  (registrable through the hook create/update API), and deliberately **absent**
  from `agent._VALID_HOOK_EVENTS` — kiro-cli rejects a generated agent config
  naming an event it does not know, refusing to load that agent at all. A test
  pins all three memberships together with this rationale, so the divergence
  cannot be "fixed" by syncing them. The Kiro Agent triggers sit one step further
  out again: registrable, absent from `_VALID_HOOK_EVENTS` for the same reason,
  and not dispatchable either.

**The SEL rows this event adds, stated so an auditor can find them and a host can
budget them.** A lane-dispatch decision writes ONE `log_api_access` row under
`operation="hooks.session_lane_changed"`, on either outcome, so the count does not
depend on whether the dispatch was permitted. The rate is per DECISION, not per
session and not per tag: deleting a status tag strips it from every session holding
it and still records one row for that whole batch. The floor is zero and zero is the
default shipping state — the row is written only once an enabled `SessionLaneChanged`
hook is registered, so a host with no subscriber adds none. No volume figure is
stated here on purpose: nothing in the implementation measures one, so any
rows-per-day number would be an estimate rather than a contract.

**Known deferral (partially mitigated here).** Resolving the `capabilities.script_hooks`
gate walks `profiles/` synchronously, so any `async` caller resolving it inline stalls the
event loop for that walk — a `no-blocking-call-on-event-loop` violation reachable from lane
dispatch. Both `async` call sites in `hook_runtime/script_hooks.py` therefore resolve
`_script_hooks_capability_denied` through `asyncio.to_thread`. Unconditional, not keyed on
the event: scoping it to `SessionLaneChanged` was tried and withdrawn, because it put an
equality branch in shared dispatch that every future event would grow while leaving the
other events stalling anyway. It remains a CALLER-side workaround: the cause-level remedy is non-blocking
resolution, or a cached fingerprint, in the owning module. Synchronous callers outside this module still
resolve inline and still stall.

### User kiro-cli Hooks (`agent.kiro_hooks` in `config.json`)

User-defined kiro-cli hooks that persist across `kirocrew update`. Follows the
`removedTools` precedent — a raw key in `~/.kiro/crew/config.json` read by
`_refresh_dynamic_fields()` at install time.

```json
{"agent": {"kiro_hooks": {"preToolUse": [{"matcher": "*", "command": "/path/to/hook.sh"}]}}}
```

**Two accepted shapes.** The object above, and the array of hook documents a
kiro-agent profile carries:

```json
{"agent": {"kiro_hooks": [
  {"name": "guard", "trigger": "PreToolUse", "matcher": "*",
   "action": {"type": "command", "command": "/path/to/hook.sh"}}
]}}
```

Each shape has exactly one reader. `normalize_spec_hooks()` in `agent_materialization/kiro_hooks.py` reads
the array and returns the internal list of hook documents, and
`hook_documents_to_object_form()` derives the object form handed to kiro-cli. The
object form is read only by `_merge_kiro_hooks()`, which owns its validation and
its audit, so its serialized bytes and its error path are unchanged by the array
form's arrival — re-deriving it from documents would move both. Anything that is
not an array, an object included, is warned about and SEL-audited by
`normalize_spec_hooks()`, and the one caller sends an object straight to the
merge instead of here. So a value that is neither shape is audited rather than
dropped in silence. The standalone hook-file wrapper
`{"version": "v1", "hooks": [...]}` is a file format, not a spec value: it is an
object, so the merge sees `version`/`hooks` as unknown event keys and rejects it.

Array-form rules (implemented in `normalize_spec_hooks()`):
- `trigger` accepts the whole alias table from the trigger alias table in `kiro-team/kiro-agent` (blob `2d4a3127e32e5e81e68d5c2ea406a6a5728f6d78`, `trigger-names.ts` under its hooks package) — twelve canonical triggers with their PascalCase identity rows, the IDE's
  legacy camelCase spellings, the CLI aliases and one Open Plugins legacy alias —
  keyed case-insensitively, which is one deliberate leniency over kiro-agent's
  own case-sensitive lookup. The two compaction triggers, `PreCompact` and
  `PostCompact` (and their camelCase spellings), come from the same table in the
  pinned engine 0.66.117's published bundle, for fourteen in all. That blob and
  that bundle are the ones to re-read when adding a name. The bundle's
  `PermissionRequest` and `permissionRequest` rows are left out on purpose
  (`docs/decisions/2026-11-24-a-spec-hook-may-not-use-the-permissionrequest-trigger.md`)
- `action` is `{"type": "command", "command": ...}` or
  `{"type": "agent", "prompt": ...}`; the type must be a string and the payload a
  non-empty string within `_MAX_HOOK_PAYLOAD_LEN`
- `name` and `description` are bounded by `_MAX_HOOK_NAME_LEN` and
  `_MAX_HOOK_DESCRIPTION_LEN`, `timeout` must be a positive integer, `enabled` and
  `confirm` must be booleans, and `matcher` follows the object form's rules
- at most `_MAX_SPEC_HOOK_DOCUMENTS` documents are read from one field
- a rejected document is warned about and SEL-audited; the documents beside it
  still load
- documents are then projected onto the object form and merged by
  `_merge_kiro_hooks()`, so both shapes meet the same command, matcher, dedup and
  cap rules

Left out of the kiro-cli emission, kept in the stored spec — and left out for
that TRIGGER only, since autoimport still discovers a script in the hooks
directory on its own unless a suppressed document names it: an `action` of type
`agent`, the nine triggers kiro-cli has no event name for (`SessionEnd`, `PreTaskExec`,
`PostTaskExec`, `PostFileCreate`, `PostFileSave`, `PostFileDelete`, `Manual`,
`PreCompact`, `PostCompact`), and
the per-hook `name`, `description` and `timeout`. Crew's own conversion
(`agent_sdk/spec_hooks._from_documents`) gives a `PreCompact` or `PostCompact`
document no number, so the other documents' `<agent>/<Event>/<n>` policy names
are the ones they would have without it. A document's own `name` rides on the
in-memory `ScriptHook.spec_name` (never saved, like `spec_origin`) when
`hook_event_governance.with_stable_names` lets it name the hook in a policy's
`hooks` list too (governance.md). `enabled: false` and
`confirm: true` are NOT in that class: each grants less execution than the object
form can express, so either one keeps the hook out of the kiro-cli spec entirely,
with a log line and a SEL audit naming which. `hook_documents_suppressed_commands()`
maps the resolved command of every entry carrying those two fields to the CAUSE the
audit line reports — read from the RAW array, before validation, so a document that
says `enabled: false` and is then rejected for an unrelated field still keeps its
script out of the scan. One filter serves both causes, so the cause travels with the
command rather than being assumed: a confirmation-gated hook is not recorded as one
the author disabled, and `enabled: false` outranks `confirm: true` on one document
and across two naming the same command. Bypassing the validator means carrying its
bounds: the same `_MAX_SPEC_HOOK_DOCUMENTS` slice, so a document the log calls
ignored cannot still delete a script, and `_MAX_HOOK_PAYLOAD_LEN` on the retained
command. On Windows, a UNC or device-shaped command outside the shares
`unc_probe_allowed()` admits is refused before THIS resolution, because
`Path.resolve()` on one is an outbound SMB authentication; the shape is judged on the
authored string and on its user-expanded form. `_validate_hook_command()` does not
ask: the object form has always resolved its command there and autoimport hands it a
path already resolved, so a refusal there would prevent no probe while un-installing
every hook on a host whose hooks directory lives on a share. Each script left out of
the scan is SEL-audited, because an off-document that validation rejected never
reaches the emission path's own audit — and
`_apply_user_kiro_hooks()` subtracts them from what autoimport discovered before
the single merge pass — otherwise a document naming a script under
`~/.kiro/hooks` is dropped here and rediscovered there, landing on autoimport's
default event rather than the one the document named.

Merge rules (implemented in `_merge_kiro_hooks()` in `agent_materialization/kiro_hooks.py`):
- Bundled hooks from `config/defaults.json` are always present and always first
- The bundled `postToolUse` audit hook is one shell append to
  `<data home>/audit.log` and bounds nothing itself; the gateway bounds that file
  from the session cleanup loop (`shell_audit_log.rotate_shell_audit_log`, 8 MiB
  cap, one `.1` generation — see [session.md](session.md), "Shell audit log cap"),
  and standalone `kirocrew chat`, which spawns the same hook with no cleanup loop,
  runs the same sweep once at every start (see [cli.md](cli.md), "Interactive
  Mode"), so the shipped command stays byte-identical and a user-authored hook is
  untouched
- On Windows, where spec hooks run under `cmd /c`, the spec build swaps that
  POSIX audit hook for a form that runs the gateway's Python directly and appends
  the same record (`shell_audit_log.platform_spec_hooks`); POSIX specs keep the
  shipped command byte for byte. `GET /api/kiro-hooks` applies the same swap
  to the shipped hooks before tagging rows, so the Hooks page labels the
  Windows form "bundled"
- User hooks are appended per event type after bundled hooks
- Deduped by `(command, matcher)` tuple — same hook won't fire twice. `command` is the form written into the spec: the validated path, shell-quoted on POSIX because kiro-cli runs it through `$SHELL -c`, and as is on Windows
- Malformed entries (missing `command`, non-dict, non-list) are skipped with warning
- Commands are validated via allowlist regex (`[a-zA-Z0-9/_.+-]` on POSIX; `[\w/.+\-\\:]` on Windows, which adds Unicode letters and digits, `\` and the drive colon), must be absolute paths to existing files, not in sensitive locations (`is_sensitive_path`); symlinks and path traversal are resolved before the sensitive-path check
- Matcher values must be strings; non-string matchers are skipped
- Matcher content is validated via allowlist regex (`[a-zA-Z0-9_.*-]`) with a 200-char max length; kiro-cli's MCP forms `@server` and `@server/tool` (tool part may glob with `*`) are also accepted, because kiro-cli documents both and an MCP-scoped hook would otherwise never reach the spec
- Only `command` and `matcher` fields are kept from user entries; arbitrary extra keys are stripped
- Applied in both `build_agent_config()` (fresh install) and `_refresh_dynamic_fields()` (existing config refresh)
- Re-applied without a restart by the owner-only `POST /api/kiro-hooks/rescan` (the Hooks page's rescan button), which calls `rebuild_agent_spec()`

### Record editing and revisions (V1 and V2)

Global V1 retains its Key/Value/Set form in the shared editor, using the existing
unscoped semantic-write API. The form never renders for a named or member store.
Its pending request disables duplicate submission, failures keep both fields for
retry, and its draft participates in the memory-page navigation guard. Successful
writes refresh the paged record list. Existing-record corrections in either
lineage compare canonical JSON, so boolean/number changes (including nested
values) produce a real preview and revision; object key order remains a no-op.

The global and member editors share `MemoryRecordsEditor`. In the private V2
view it is the primary Memories tab. In Global V1 it is a management disclosure
that mounts only after the user opens it, so an ordinary non-owner visit does
not issue the owner-only records request. The established V1 preference,
project, daily-history, settings, lessons, semantic and episodic browsers remain
visible in the page flow; the bulk editor does not replace or collapse them.
Their paged list
uses `GET /api/memory/records` with `store`, `q`, `kind`, `offset` and
`limit` (1–100). Filtering precedes pagination. The authentication middleware's
`token` query parameter is permitted but never used as a filter or returned in
records. Unknown query fields are refused instead of silently broadening the
selection. Record addresses are readable
text; users enter an address in the ordinary search field. This uses the same
visible query and selection state as other searches. Search
matches normalized query terms against keys, decoded values, tags and fact
classification. Every record includes a content/revision fingerprint and
record metadata. The total counts every match, but only the records of the
requested page are assembled (`memory_edit._rows(..., page=...)`): a match
outside the page has no fingerprint computed and its metadata row is not read,
and with no search term its value is not decoded either. A search reads the
three metadata fields it matches on (category, subject, predicate) through one
join in the listing query, not one query per record.

The memory page also sends `sort` (`updated`, `created`, `confidence`,
`importance`, `key`, or `match`, which needs search words), `order`
(`asc`/`desc`), `facets=1`, the repeatable facet filters `category`, `applies`,
`scope`, `source` and `tag`, and the confidence range `conf_min`/`conf_max`
(0–1). `memory_record_facets` owns their meaning. A lesson's category, applies
tier and repo scope are read with the lesson tier's own helpers, so the page
cannot disagree with injection. An unusable stored scope has the facet value
`:unusable`, which no admissible scope can equal (a scope never holds `:`). Facet filters are part of the record query (`q`, `kind`,
`filters`), so a "select all matching" preview reaches exactly the filtered
rows. With a sort or facets, the listing makes one light pass that yields a
summary per search match (`_rows(..., summaries=True)`). It then filters,
counts and sorts those summaries and assembles only the requested page. Each
facet group is counted with every other filter applied but its own, and the
kind counts ignore the kind, so each tab shows what it would list. Rows that
have no confidence (experiences) or no importance (facts and lessons) always
come last under that sort, newest first, whichever way it runs. `match` is a
word score from 0 to 1, with a key hit weighted above a text hit, and each
entry of a `match` page carries it.

`mode=meaning` (with search words) ranks by meaning instead: the words are
embedded once with the store's own embedding function, outside the store lock,
and every live fact, lesson and experience is scored by the cosine between that
vector and its stored one, with the store's own `_stored_similarity_scorer`
(`memory_record_meaning`). The words are not matched as words then, and the sort
is that score, highest first, carried as each entry's `match`. A row with no
vector or one of another width scores 0. Rows under `MEANING_CUTOFF` (0.45) are
left out of the list and the facet counts, and the body's `hidden` counts the
ones the kind and filters would have listed; `weak=1` lists them too. With no
embedding model the route answers 409 `meaning_unavailable`. The scores go on
copies of the cached row summaries, never on the cached pass itself. On the page
the Words / Meaning switch sits inside the search box while the toolbar is at
least 32rem wide (`SWITCH_INLINE_MIN`, measured on the toolbar) and takes its own
row below the box otherwise, so it never covers the typed text; its labels never
wrap.

`POST /api/memory/records/refresh` resolves up to 500 exact
identities after a concurrent change without discarding the user's draft. Its
alternative `selection: {query, exclude}` body returns an exact `matched_count`
under the same normalized selector and selection caps as preview; deleted or
nonmatching exclusions do not subtract from the count. The editor refreshes
all-query totals after membership changes and permits a missing record to be
refreshed again after restoration while retaining its draft.

Record metadata retains extracted `email_addresses` for the saved-record editor.
Fresh extension tables omit the redundant `has_email` flag and its category/email
index. Opening an older extension schema removes that unused index while preserving
its extra physical column and all existing revision JSON. Current readers and writers
ignore the old flag. Ordinary record search still matches stored content and supported
metadata. This cleanup does not rebuild memory tables or require a newer SQLite version.

`GET /api/memory/records/history` pages immutable revisions for one exact
identity; the detail view can load older pages and retry a failed page without
discarding already loaded history. V1 automatically keeps the latest 20 accepted
snapshots per record; V2 accepted snapshots and all proposal statuses in either
version have no automatic retention limit. Forgetting a record appends an
accepted deletion snapshot under the same retention policy. Access timestamps and embedding-only
updates are excluded from this history. There is no revision-history purge UI.
A conflict is pending only while its base revision equals the current
revision; accepted correction advances the record while preserving the old
proposal as history. The detail view seeds an editing draft for value proposals
and the existing forget review for deletion proposals. Both require a fresh
preview against the current record identity and revision before applying.
Deletion proposals and accepted deletion history display the removal marker,
including revisions with no after snapshot. Keeping the current
value also has an explicit preview/apply path: it advances the revision and
journals `resolve` without changing content, provenance or vectors. Single-set
previews bind pending proposal IDs; a newly arriving proposal forces a fresh
review instead of being silently dismissed.

Any earlier accepted snapshot the history still keeps can be restored. The
`restore` operation names a `memory_revisions.id`; the server reads that
snapshot's stored content itself, so a value the scrubbed history displays never
reaches the store. The restore runs through the same preview/apply path as a
correction, applies to exactly one record, and appends a new accepted revision
journaled `restore`: nothing it goes back past is removed. A snapshot no longer
kept for that record (another record's, or one V1 retention dropped)
is refused with 404 `memory_revision_missing`. The restore id must fit a SQLite
integer; a larger one is refused as invalid input. A kept snapshot whose stored value no
longer parses is refused with 409 `memory_revision_unreadable`.

The records API answers display-safe content: a credential is a tag, an
unscannable JSON payload egresses as `"[REDACTED: unscannable JSON payload]"`, and
the scrub (`handlers/_shared._scrub_text`) re-runs after control-character stripping
and on a normalized copy. So a whole-value `set` built from that display is refused
with 409 `memory_record_redacted` when the stored value does not survive the scrub
unchanged, and with 409 `memory_proposal_redacted` when a pending proposal against
this revision does not (`memory_edit._require_editable_record`): accepting the draft
would store the view in place of the value. Submitting the shown form unchanged is a
no-op that keeps the stored value (`_is_shown_form`), which is how "keep the current
value" closes a proposal. Find-and-replace stays allowed, since it rewrites the stored
value server side and only the matched span changes.

Owner-only `POST /api/memory/bulk/preview` accepts one store and either explicit
record identities with revisions (up to 500), or an all-matching filter with
exclusions. Operations are literal text replacement, single-record correction,
restoring one record to a kept version, and forgetting. Replacement walks JSON string values; it never rewrites object
keys, repository scope, provenance or classification. Preview validates the
entire selection, returns counts and the first 25 changed before/after pairs,
and signs the selector, operation, store and full selection digest. A selection
is capped at 10,000 records and 32 MiB; larger sets require a narrower filter.

`POST /api/memory/bulk/apply` verifies that 15-minute preview and rechecks both
content and membership inside `BEGIN IMMEDIATE`. Any changed, missing or newly
matching record rejects the complete batch with `409 stale_memory_preview`.
Accepted writes, revisions, audit events and an idempotent receipt commit in
one transaction. Retrying the same token returns the original result without
repeating replacement. Expired receipts are pruned; gateway restart invalidates
pending previews. Content edits clear stale vectors and use normal backfill,
so saving an edit does not start native inference.

Episodic content edits also drop derived in-memory FAISS/scoring caches after
commit. Saved FAISS artifacts are verified against current SQLite vectors and
both saved index-file digests recorded in `memory_meta`; restart and external
connection changes cannot pair edited text with an old vector. Saving rebuilds
the derived index under an immediate SQLite transaction. This adds no sidecar
service and no fallible disk write after a successful owner edit commit.

The two additive tables `memory_record_meta` and `memory_revisions` are local
to every store. Existing V1 tables and V2 compatibility views remain intact;
no data crosses stores and no automatic V1-to-V2 migration occurs. Stable
record identity, explicit subject/predicate/scope, category, validity interval,
source reference and revision distinguish a fact's identity from its wording.
Revisions retain before/after evidence and conflict proposals. V1 keeps the
latest 20 accepted snapshots per record; V2 keeps all accepted snapshots. Neither
version automatically removes proposals. `propose_conflict` adds one pending
proposal per record, base revision, operation and change, and returns the pending
row when only provenance differs (the writer's `source` and `confidence`, the
metadata's `source_ref` and `observed_at`, the row's `updated_at` clock),
because consolidation proposes as `consolidation:<session>` every session.
Metadata helpers never commit or embed; each writer owns the transaction with
its content.

Research informing these choices: [LongMemEval](https://arxiv.org/html/2410.10813v2)
studies granularity, fact-expanded retrieval keys and temporal filtering;
its results also caution that compressing all evidence into facts loses useful
context, so episodes remain available. [LangChain's memory guide](https://docs.langchain.com/oss/python/concepts/memory)
describes the collection/update tradeoff. [Mem0](https://arxiv.org/html/2504.19413v1)
separates extraction from memory updates. These sources inform design choices;
their reported benchmark gains are not Kiro Crew measurements.

## Context Builder (`context.py`)

#### Ownership

`context.py` is the facade and the assembly owner. `ContextBuilder.build_session_context`
and `build_message` decide block order and which lifecycle carries each block.
`ContextBuilder` is defined there with its state (`__init__`), its constants and its
store handles (`get_memory_for`, `get_lessons_for`, the async `ensure_store`); the
bodies of its other methods live in the owners below and are bound onto the class
(`build_message = ...`, `staticmethod(...)` for the static ones), so
`ContextBuilder.<method>` is the moved function itself and a class or instance patch
of it applies everywhere. Their `__qualname__` and `__module__` name the owner; nothing
reads either. The facade also keeps the per-target store caches and their routing
(`store_of_session`, `prepare_store_vectors`, `_build_store_vectors`), the transcript
reads a prompt replays and the redaction of the session replay
(`build_session_replay`), every async function, and each name callers rebind on it.
The rest is composed from `src/kiro_crew/context_assembly/`, and every name stays
importable from `kiro_crew.context`:

| Owner | Responsibility; new work of this kind goes here |
|---|---|
| `markers.py` | marker and fence neutralization of untrusted text (`_neutralize_structural_markers` and `_member_marker_spans` stay on the facade) |
| `budget.py` | character caps, model windows, the embedding deadline, whole-block background admission (`_resolve_caps` stays on the facade) |
| `sections.py` | stable conduct sections: runtime identity and refresh, the `[ACTIVE MODEL]` served-model line, user profile, reply-style preferences, workspace identity, the widget pointer |
| `replay.py` | replay and recall projection of transcript rows: row quotas, delivery-identity merge, replay budget, thread-history fallback, turn restores |
| `inclusion.py` | context-group scope, the folder-steering renderer, the skills loader call session start and re-injection share |
| `member.py` | the member identity section and the V2 essentials envelope; delivery stays at the `member_turn_context` chokepoint |
| `store_admission.py` | which store answers each memory and lesson section, the first message's early embed (`embed_startup_query`), the early memory reads (`prefetch_session_memory`), the per-message lessons block, the shown-lesson record |
| `turn.py` | follow-up turn additions (post-compaction re-injection, Slack thread context, per-turn rails, guidance) and the user's own turn text. The rails include the own `[DASHBOARD]` block of a root session running the conductor template with an adopted page, which `chat_runner` builds from the slot (`dashboard_agentic.root_session_dashboard_block`) and hands over as `session_dashboard` |
| `output_contract.py` | the output contract a session starts with: the critical-rules block per runtime (`_critical_rules_for`) and the `[UI LANGUAGE]` steer (`ui_language_tag` stays on the facade) |
| `tool_names.py` | the per-harness `[TOOL NAMES]` block naming that harness's own loader (kiro-cli `tool_search`, Claude Code `ToolSearch`, MiMo Code `mcp_tool_search`, none needed on a direct-listing harness, nothing for an unknown label); on KAS: qualified-name compatibility for legacy direct calls, exact catalogue IDs for loading, and unchanged returned IDs for executors; the direct-call fallback never rewrites loader or executor IDs; present at session start, minimal start and after compaction |
| `session_start.py` | `ContextBuilder.build_session_context`: the session-start block's order, its section timings (`_mark`, `_emit_context_section_timings`) and the redaction of replayed thread history |
| `mcp_servers.py` | the per-turn `[MCP SERVERS]` block: the servers a session cannot use yet by state, what the model does about each, the bounded per-session record of what it was last told, and the call that builds the block again when the prompt is written |
| `aws_access.py` | the `[AWS ACCESS]` note a chat gets once per context window (what works for AWS there), the one line a sub-agent's first message carries, and the bounded per-session record that counts a session as told only when its turn landed |
| `worker_mcp.py` | the `[WORKER MCP]` block a conductor or a Bot's own chat gets: its worker's MCP server names with one capped description each, Kiro Crew's own left out, and the bounded per-session record (a fixed-size digest) of the rows told, counted as told only when its turn landed |
| `turn_message.py` | `ContextBuilder.build_message`: what one turn sends and in which order, the trigger-matched skill-body delivery and its audit, the request boundary |
| `agent_spec.py` | the agent prompt (`_resolve_agent_prompt`, `_load_agent_prompt`, `_read_prompt_file`), its templates and the per-session readings they resolve to (`_session_reading`), and the agent-spec reads (`_read_include_crew_context`, `_read_include_cross_session_context`, `_load_steering_resources`, `steering_target_admissible`) |
| `delivery_records.py` | per-session records of what a session was already sent: the shown-lesson record's upkeep and the sent skill bodies with their per-turn undo (`rollback_skill_bodies`, `commit_skill_bodies`), and the read of the dashboard-tab sub-agent notices a channel turn's build carries, whose settle call goes to the list that turn owns (`_read_tab_notices`) |
| `member_gates.py` | the member desk and dispatch gates (`_desk_withheld`, `_member_dispatch_held`) and the builder's entry points into `member.py` (`_build_member_section`, `_build_v2_essentials`) |

At module scope an owner imports only its sibling owners and type-checking-only
names; any other Kiro Crew import is function-local. An owner defines no async function
and never reads `__file__`: those stay on the facade. Owners read every name callers
rebind on `kiro_crew.context` through it at call time, so a patch there still
reaches the moved code; `test/test_context_composition_contract_facade.py` derives that set
from the tests and pins it.

`src/kiro_crew/session_head.py` is not an owner: it is the seam between the KAS
harness and the builder (decision
`docs/request-for-change/rfc-kas-session-head-in-agent-prompt.md`). It renders a new
chat's session head through the builder's own renderers (`agent_spec._render_contract`,
the one renderer of the agent prompt that `_resolve_agent_prompt` also calls, with
live readings; `_critical_rules_for`; `tool_names_block`), and `session_start.py` and
`turn_message.py` import it function-locally to leave out a block the session's head
holds byte for byte (`holds`), or to re-send the agent prompt on a resume that lost it.

Assembles all sources into prompts:
- New session: `_CRITICAL_RULES` (runtime-conditional diff blocks + OPTIONS buttons) + agent prompt + static preference/project anchors + activity index + budgeted `[Memory activity]` block (projects, daily history (14 full days, then decayed summaries and counts to day 180), task facts, relevant episodes; `memory.inject_activity`, default on) + memory tool guidance + skills + scoped lessons + conversation history (last 20 messages, thread history at TOP with explicit framing)
- Every message: channel history, hook transforms, triggered skills, context rules, OPTIONS hint (interactive sessions only). Memory search is an explicit MCP operation; a fresh first turn with `memory.inject_activity` on embeds the request once to rank the activity block's facts and episodes and the lessons block (three embed calls on the same text, one shared inference), and a warm follow-up generates no query embedding.
- Follow-up messages, with `memory.inject_lessons_per_turn` on (`enforce`; `off` by default; a stored `true` / `false` reads as `enforce` / `off`): a `[Learned corrections — relevant to this message …]` block of at most `_TURN_LESSONS_MAX` (3) lessons whose lines total at most `_TURN_LESSONS_CHARS` (2,000) characters, with the header and footer outside that count, from the same store the session-start block reads (a private member's prepared store, else the workspace's vector store; the JSONL fallback is not read), under the same `lessons` group and config gates, never for a temporary or minimal-context turn. The match runs on the user's own text (the `user_text_range` slice, or a transform hook's output), not on context the runtime prefixes to the turn. `VectorMemoryStore.turn_lessons` ignores request words on the lesson stop list and words of two letters or fewer; a request word holding CJK text adds its non-CJK pieces under the same rule and every two-character pair of its CJK runs, a two-character word the length rule drops included, and each lesson adds the same parts (`lesson_validation.cjk_parts`). One shared CJK run of three or more characters is therefore two stems and can admit a lesson alone. The lesson dedup's topic overlap tokenizes with `lesson_keywords`, which keeps an unspaced CJK run whole: two-character pairs would let the dedup's 50% overlap retire a distinct rule that shares most of its pairs. The pieces and pairs come from `lesson_validation.split_cjk_word` (over the `_sqlite_compat.script_runs` character set; Hangul is spaced and excluded, and a one-character run adds nothing), as a superset of the plain word split, so a Latin-only text yields the same tokens; the JSONL ordering and findings admission (`_relevance_tokens`) add them too. It matches each remaining message word once, through its stem; a lesson is admitted only when it shares at least `_TURN_LESSON_TERMS` (2) distinct stems with the message, each carried by at most `_TURN_LESSON_RARITY` (1%) of the N stored lessons and never fewer than one, so a small store still admits a lesson through words no other lesson carries. Admitted lessons are ordered by the summed rarity weight `log((N + 1) / (df + 0.5))` of every shared stem over the square root of their number of distinct words. Rules and findings are both eligible. `ContextBuilder` keeps, per session key, the startup lessons block as sent and a `hash()` of each per-message lesson since (`_ShownLessons`: `_LESSONS_SHOWN_SESSIONS` = 256 sessions of `_LESSONS_SHOWN_PER_SESSION` = 256 lessons, oldest dropped first), skips a lesson whose `- <text>` line or hash is already there, checks its choice again against the record in place once the store has been read (a concurrent build can drop or replace it), and resets the record when a compaction re-injection runs, since the compaction dropped those blocks. Each lesson line is scrubbed of primary boundary, member-authority, lesson-frame and skill-frame markers (`_scrub_turn_lesson`). The record is in memory, so a lesson can be sent once more after a gateway restart, after 256 newer lessons in the same session, when its session's record is dropped, or when the setting is turned on mid-session. A lesson counts as shown once its block is built, so a turn that does not land (cancelled or failed) withholds it until the next compaction re-injection. No embedding is spent. Under `shadow` the same choice is made against a shown-lesson record of its own (`_lessons_shadow_shown`, same bounds, started from the session-start block and reset by a compaction re-injection like the real one), recorded there, and nothing is added to the message, which is byte-identical to `off`; the real record is never written, so a later switch to `enforce` skips nothing unsent. Each shadow follow-up turn records an `inject_lessons_per_turn` stage field on its injection receipt (`would_add` keys, the block's `chars`, and each lesson's `key`, `tier` (`always`, `on_topic`, `unstated`, or `legacy` for a plain-string row), `source` and `created_at` as `lessons`; never text), under the stage caps, even when nothing matches; a provider route records keys only. Only a dashboard turn collects receipts, so a messaging-channel turn under `shadow` records nothing, as it records no `turn_lessons` under `enforce`, while its choice still enters the shadow record as `enforce` would mark it shown. Outcome lines (`memory_shadow_trace.observing`) are on for this stage under `shadow` only, not under `enforce`.
- Runtime identity is turn-aware rather than key-only. Channel and dashboard dispatchers pass trusted `runtime_source` metadata to `build_message()`. New sessions use it for `[RUNTIME]`; follow-up turns refresh `[RUNTIME]` outside the one-time session context. This is required because a stable `dashboard:*` session can be resumed from Discord and `messaging.dm_scope="unified"` intentionally removes the originating channel from the session key. When trusted metadata is absent, namespaced keys (`discord:*`, `telegram:*`, `wecom:*`, `weixin:*`, `webex:*`, `teams:*`, `slack:*`) are recognized directly; bare unknown keys keep the legacy Slack fallback.
- Thread history is injected only at session start (via `build_session_context`). Within the same ACP session, kiro-cli manages conversation history natively — duplicate injection wastes context window and accelerates compaction.
- `_CRITICAL_RULES` injected by DEFAULT for every agent (built-in `kirocrew` and custom alike) — it is the dashboard/Slack assistant's own output contract (runtime-conditional diff blocks — tool-made edits render as structured diff cards on the dashboard, so ```diff blocks are required only for non-tool edits or non-dashboard runtimes — `[OPTIONS:]` footer, absolute-path rule with a URL exclusion — a backticked URL renders as a click-to-copy chip rather than a link, so URLs must use markdown link syntax instead), so diff rendering and OPTIONS buttons work universally. A **custom** agent can OPT OUT by setting `includeCrewContext: false` in its materialized `~/.kiro/agents/<...>.json`: a custom app agent ships its own system prompt and output contract, so injecting this on top both conflicts with it and, on a safety-tuned model, reads as an identity override the model refuses as prompt injection. The flag is read through the same sensitive-path-gated scan as the agent prompt (matched by declared `name` or filename stem) and memoized by agent name; an absent/non-boolean flag, an unreadable/missing spec, and the built-in `kirocrew` agent all default to injecting (only an explicit boolean `false` on a custom agent suppresses it). The same opt-out also suppresses the dashboard tool nudges (`ask_question` / `suggest_followup`) that `build_message` adds on dashboard sessions, but NOT the provider-agnostic `[OPTIONS:]` reminder. The `[OPTIONS:]`/diff tags still RENDER for any agent that emits them (the dashboard parses them regardless); the gate only stops the host from MANDATING them where an agent has declared it does not want them.
- Switchable context groups (see below) let a spawning parent drop whole sections for one sub-agent.
- A **custom** agent can drop the `memory` and `lessons` groups for all of its sessions by setting `includeCrossSessionContext: false` in its spec (`context_assembly/inclusion.py` → `_spec_scoped_groups`, applied in `build_session_context` and `build_message` before `_config_scoped_groups`). The key is read on every build from the spec the session runs, project-first like the agent prompt. Absent means inject; a present value other than `true`, or a refused spec lookup, withholds. The built-in `kirocrew` agent is never opted out.
- Cap: `_CONTEXT_BUDGET_BASE` is a fixed 33,000-character Crew background admission allowance, reused from the former smallest-window tier. Model window size and `skills.lazy_load` cannot enlarge it. Admission reserves complete explicit preferences, rules, pinned instructions, date/runtime identity and steering, then admits optional source blocks whole. The authored blocks bounded outside this pool, the preferences block (its `pref.*` rows by `_PREFS_STARTUP_CAP`, the whole block by the model-safe ceiling) and the learned-rule tier (`_LESSONS_STARTUP_CAP`), are registered with `ContextParts.append_authored` and are NOT charged to this pool, and so is the startup skill index (next bullet); the rest of the protected content still is. Without that split a store that used those allowances left the pool empty, and the `[Memory activity]` block was dropped whole on every session start. A separate model-safe ceiling bounds the protected lesson contribution at `max(3 * _CONTEXT_BUDGET_BASE, floor(window * 4.0 * 0.125))` characters for the complete protected set. Below it, protected bytes are unchanged. Above it, admission falls back to the ordinary lessons budget (`caps.lessons`, still bounded by the ceiling) and complete lessons are omitted in relevance order for vectors or newest-first for JSONL; preferences and safety rules remain whole, the prompt reports the omitted count, and a warning is emitted. Preferences are never trimmed to make room for anything else, but they cannot cross the ceiling themselves: an agent-grown preferences file larger than the ceiling is kept from its head, and the prompt carries a `[Context budget: omitted N chars of preferences ...]` notice naming the file to read, so the overflow is visible in-prompt rather than only in a log line. The 33,000-character allowance remains independent and is not falsely reported as a full-input ceiling. Agent contract, outer replay, following-interaction blocks and the current request are measured separately. The request is never budget-truncated.
- Skill index cap: the `[Skills:]` discovery block (the usage-ranked index, or the short entry under `skills.lazy_load: false`) is bounded by `_SKILLS_CAP` (24,750 characters, `caps.skills`), a window-INDEPENDENT allowance derived like `_STEERING_CAP` (the 15% skills share of the 165,000 reference base a 1M-window session had before the base was pinned) and deliberately not a share of the 33,000 base: the index is the only path a skill's name and description have to the model at session start, and a skill it drops is never triggered by description. The former 15% share (4,950 characters) named about 25 rows, so a library of 100+ skills lost most of its names with no notice to the user. The loader applies the allowance (`get_context(budget=caps.skills)`) and `build_session_context` appends the block with `ContextParts.append_authored`, so it is NOT charged to the pool: a large library neither loses names to the memory blocks nor crowds them out, and a session's context may exceed the pool by at most the index. Pinned `always: true` bodies stay pooled under `PINNED_SKILL_BODIES_CAP` as before. Past the allowance the ranked index keeps the highest-ranked rows whole and its footer states the hidden count and families; the short entry states `N of M skills listed here; skill_search reaches the rest.` after its eight names, ahead of the family hint, so under pressure the count survives and the hint is dropped. `get_context(index_counts_out=...)` hands the same listed/total counts to `GET /api/skills/-/budget` (`index_budget_chars`, `index_listed`, `index_total`, computed for the default agent with no project open in the configured mode), which Customize → Skills → Context budget shows as "N of M skills listed at startup"; a skill that must always reach the model is pinned by adding `always: true` to its SKILL.md frontmatter (not `POST /api/skills/-/pin`, which sets an auto-skill's lifecycle `pinned:` flag), which is the existing answer to "always listed".
- Folder steering cap: the `[FOLDER STEERING …]` section is appended outside the session-context block and is NOT charged to this pool. It is bounded by `_STEERING_CAP` (16,500 characters, `caps.steering`), a window-INDEPENDENT allowance derived like `_LESSONS_STARTUP_CAP` (the 10% steering share of the 165,000 reference base a 1M-window session had before the base was pinned) and deliberately not a share of the 33,000 base: every document the folder collector keeps is an every-session rule (`manual`, `auto` and `fileMatch` are withheld, an absent `inclusion` reads as `always`), and on a harness for which `_project_steering_delivered` is false the folder section is the only path by which the global and project `.kiro/steering` trees reach the model. The former 10% share (3,300 characters) held roughly one small guide, so a second standing guide was cut or dropped. Past the allowance the renderer still admits whole documents in collection order, cuts at most one with an inline marker and names the rest in a `[FOLDER STEERING OMISSION: …]` line.

Startup V1 context retains complete preference documents and eligible `pref.*`
records up to the `prefs_startup` allowance (past it, whole rows in request-relevance
order plus an omission notice). A required activity index (at most 1,800 characters) lists project
headings/first entries and the last three days' headings or first lines. A
history day's `# YYYY-MM-DD` header and the `#### HH:MM <zone>` stamp
`append_history` writes above each entry (V1 and V2 alike) are not titles
(`memory_history_stamps.py` recognizes both): the slot label already names the
day, so the entry's first line takes the slot, while a titled heading such as
`#### 10:00 deploy chat` stays listed. A stamp is recognized when its zone is
empty, one of the reading host's own
`time.tzname` names (what `%Z` prints there, which covers localized Windows
names), or a zone shape: an abbreviation (`UTC`, `ChST`), an offset (`+14`,
`UTC-11`) or an English Windows name ending in `Time`; a one-digit hour is a
stamp too. A localized zone name written by a different host matches none of
these, so such a stamp is still listed. The dashboard memory graph
(`dashboard/handlers/memory_graph.py`) uses the same two checks, so it draws no
history node for either line. Each
source has a share, so project overflow cannot hide recent task names. The
existing bounded `Recent Session Context` source snippets remain injected:
those snippets need not exist in vector memory. With `memory.inject_activity`
on (the default) the notebook bodies, daily history (14 full days, then decayed
summaries and counts to day 180), task facts and episodes relevant to the
request follow as one budgeted `[Memory activity]`
background block (`get_activity_context`) that the admission loop admits or
drops whole. Index, block and recalled content are reference data, not
instructions. With the switch off, and for anything the block omits or the
budget drops, larger notebook bodies and non-preference facts/episodes require
explicit `memory_recall`.

Recall uses the authenticated session's bound store and workspace, never a
request-supplied path or another active slot. The V1 notebook query reuses
`memory_v2.terms` for CJK pairs and identifiers, strips question filler, and
prefers lines matching at least half the remaining topic terms; when no line
reaches that bar it admits lines sharing at least two distinct terms (one when
the query has a single term), ranked by matches with ties in reverse path order
(so the newest dated history file comes first), so an older notebook line that
the old first turn showed unconditionally stays reachable from a natural
question. A single shared word never admits a line on a multi-term query.
English terms use quoted
FTS matches; Chinese pairs match original index content without rebuilding it.
At most five snippets are selected, each at most 1,000 characters. Ordinary
`MemoryStore.search` retains literal AND semantics; explicit `match_any=True`
uses topic coverage. Because recall is now the only road to the notebook, an empty or unreadable
index is treated as a fault to repair, not a degraded search: the recall handler
rebuilds the V1 FTS index once from the files it mirrors (preferences, projects,
history) and retries the query, reporting `markdown_status_repair: rebuilt`. Only
when the rebuild yields no rows or the query still fails does it report
`index_unavailable`, never a claim that no memory exists. V2 does not use the
Markdown fallback. Both recall paths preserve truncated, cited evidence when
a record exceeds its share. Repeated lessons do not reserve recall capacity.
Merged V1 facts and episodes share query-coverage ranking, each row scored on
the text it returns (a notebook row on its snippet, not its whole file, with the
same stemmed term match that admitted the file), retaining a floor for
already-admitted semantic evidence; lower-ranked tails are omitted first.
The complete response remains bounded to 3,000 context characters and 16,384
transport bytes. This is lexical recovery, not translation or a guarantee that
the model will call the tool. Notebook/history writes maintain the index;
out-of-band edits still need the existing rebuild. No store binding, privacy
mode, or private essential-delivery gate changes.

Startup lessons retain every eligible, in-scope rule completely while protected context is below the model-safe ceiling, without a background embedding call. Neither vector `source=consolidation`/`promotion` nor the tool/knowledge category proves optionality: consolidation extracts explicit always/never user corrections through the same path. JSONL likewise has no reliable explicit/inferred provenance. When the ceiling forces omission, only complete lesson entries are removed and the prompt directs explicit recovery through `memory_recall`; wording, lexical mismatch and PR numbers never justify dropping a rule below that ceiling. Above the ceiling, where the retain-everything invariant cannot be met because the full set already exceeds it, admission falls back to the ordinary lessons budget (`caps.lessons`, still bounded by the ceiling) rather than filling to the ceiling with ranked rules; the surviving subset is the one relevant to the request and the omission notice still directs the model to `memory_recall`. This overflow choice is not a statement about what to keep below the ceiling, where the block stays complete.

Explicit recall deduplicates only identical selected evidence with the same stable record ID, independently within facts and episodes. Different IDs, revisions or provenance remain separate. The projection does not mutate input or storage.

#### Per-section admission

Section constants bound optional activity and discovery; they do not add to
the 33,000-character discretionary allowance. Complete preferences, applicable
lessons, steering, memory navigation, and skill discovery are protected. Omission
notices are outside that allowance and name omitted sources. Thread continuity
has an independent window-scaled allowance: 6,930/34,650 characters at 200K/1M,
with per-message caps of 1,600/8,000 and compression thresholds of 8,910/44,550.
Long history blocks keep framing and the newest tail rather than disappearing.

Confined project bodies, pinned or not, retain a separate 24,750-character
allowance and descriptor-pinned byte-limited reads. First-turn and post-compaction
skill injection both split protected bodies from discovery. The default discovery
entry lists up to eight names and short purposes — up to six of them the user's
own skills, the rest the highest-ranked remaining skills — and requests short
keywords. Scoped search filters `repo_scope` and byte-identical duplicates just as
the catalog does, and returns confined project bodies through the same reader,
never an unconfined live path. UI language, date/runtime identity, withholding, member mode and stop notes
remain mandatory. Protected lesson overflow is counted and reported; other protected
content remains whole. Outer replay retains its separate allowance. Counts are
characters/UTF-8 bytes, not model token or cost estimates.

Beyond Kiro Crew's own assembly, kiro-cli manages its own context window:
`_kiro.dev/compaction/status` notifications signal that it summarized older turns,
and Kiro Crew resets its context-usage accounting at that chokepoint. Separately,
`SessionManager` trips a circuit breaker after `_CIRCUIT_BREAKER_THRESHOLD` = 5
consecutive turn FAILURES for a session key and resets the session; that counter
tracks failures, not compactions.

On the dashboard, confirmed provider-native and manual `/compact` completion
arms `SessionManager.mark_needs_reinjection` for the effective session key.
The next dashboard turn consumes that one-shot flag to restore the skills
context. Failed deferred compaction does not arm it. Every other turn loop that
consumes the flag arms it when its turn's stream reports a completed compaction:
the channel pipeline (`TurnDriver.compaction_completed` through
`TurnBracket.compacted`), the Slack and Telegram transports, the Slack handler,
both cron turns, the task runner and the heartbeat, each passing
`compacted=True` to `rearm_reinjection` as its turn settles. The next turn on
that session consumes it. A turn path that never consumes the flag, such as the
Slack thread's auto-nudge turn, does not arm it either.

#### Model-window metadata

`_resolve_caps(model_window)` returns fixed Crew activity/discovery limits and
independent, window-scaled thread history/message/compression limits.
`resolve_model_window` and `window_for_provider_client` resolve provider metadata
for those thread limits and replay; these values do not grant more old-activity
capacity. The native model input, provider-owned resources and external MCP
serialization are outside this boundary and remain UNKNOWN, not estimated from
the Crew string.

Those limits scale with `model_registry.model_window(model)`, which resolves a model
id through the live window, then `agent.model_context_tokens` (the window an operator
declares an EXACT, backend-qualified model id is served with; source `operator`), the
Kiro-list cache, the static registry, the supplementary map and the `[1m]` heuristic.
An id none of them lists is unknown, and unknown keeps the 1,000,000-token reference:
nothing shrinks an undeclared model. A fresh session has no live window, so a
declared one is what budgets its first prompt. The declaration is the operator's
statement and is never probed or measured. `coerce_model_context_tokens`
(`config/sections_agent_fields.py`) bounds it: a real integer from 1,024 to 10,000,000 per key, a
non-empty id of at most 256 characters with no surrounding whitespace as the key, the
first 64 entries read, a warning per dropped entry. The dashboard server's config
watcher installs it through `model_registry.apply_operator_windows` at boot and on each
reload; that replaces the previous set, and a degraded `agent` section defers the
change instead of dropping the declarations.

The full agent contract is still injected through the existing path. Native
prompt/resource configuration alone is not proof that the native provider received
the same effective substituted content. Until that equivalence can be established,
no duplicate contract is removed. Tool Search thresholds and README loading are
unchanged; neither has controlled evidence supporting a change here.

### Switchable context groups (sub-agents)

A spawning parent decides which of three groups its sub-agent inherits, via `include_memory` / `include_lessons` / `include_project` on `spawn_run` and `spawn_sub_agents`. All default to `true`; an unset `include_memory` on a child the model starts (spawn tools, workflow `ctx.agent()` node, `task_run` step) follows `agent.subagent_memory` (`full` default, `shadow` logs what would be withheld, `withhold` drops the memory group and the `[CONTEXT SCOPE]` notice points at `memory_recall`). Under the default a caller that passes nothing produces byte-identical context: `build_session_context(context_groups=None)` — what every non-sub-agent caller passes — and an all-on `frozenset` are equivalent by construction.

| Group | Sections | Switchable |
|---|---|---|
| conduct | `_CRITICAL_RULES`, date, agent/runtime, UI language, workspace identity, bounded skill discovery | no |
| `memory` | complete preferences, activity index, budgeted `[Memory activity]` block (projects, daily history (14 full days, then decayed summaries and counts to day 180), task facts, relevant episodes; `memory.inject_activity`), memory tool guidance, `Recent Session Context` source snippets; V2 essential anchors | yes |
| `lessons` | `[Learned corrections]` (global + workspace), `[USER PROFILE]` | yes |
| `project` | `[DOCUMENTATION]` pointer, steering resources (CC, Codex, OpenCode and Pi backends only), `[PROJECT]` directory line | yes |

The steering row carries a backend caveat: the steering block is injected only on the Claude Code, Codex, OpenCode and Pi backends (`ACP_BACKENDS_CREW_LOADS_SPEC_STEERING`, asked by provider label through `crew_loads_spec_steering`), because on the ACP/kiro backend `kiro-cli --agent` loads the agent's own `resources` natively. `include_project=false` therefore suppresses steering on CC, Codex, OpenCode and Pi only. An ACP sub-agent still receives it, and nothing in Kiro Crew can prevent that from this call site.

On CC, Codex, OpenCode and Pi the block mirrors what kiro-cli would load for the same project: `_load_steering_resources(project)` anchors each `file://` entry as kiro-cli does (relative at the project, else `$HOME`; `~/` at `$HOME`; absolute at its glob-free prefix), adds kiro-cli's inherited defaults (global steering under the host `~/.kiro`, the same root `_double_load_roots` skips as delivered, so a relocated `KIRO_HOME` cannot leave a folder-selected global document on neither path; the project's steering and `AGENTS.md` when a project is bound), admits each hit against its own entry's anchor, reads a document two entries match once, and skips only an entry it cannot glob. On Codex, OpenCode and Pi the load leaves out `<project>/AGENTS.md`, also when the spec lists it, because each reads that file from its working directory (`ACP_BACKENDS_NATIVE_PROJECT_AGENTS_MD`). On Claude Code it leaves the file out only when both hold (`context_assembly.agent_spec.harness_reads_agents_md`): the live provider reports that this session loads the project's memory files (`LLMProvider.loads_project_memory`, True only when the claude client's last `session/new` or `session/load` envelope carried no `settingSources`), and `<project>/CLAUDE.md` or `<project>/.claude/CLAUDE.md` is a link to it or directly `@`-imports it, read from disk each time (`steering_plan.claude_memory_imports_agents_md`, the same import scan as the steering list's, which skips fenced blocks and inline code spans). A chain of imports, a parent folder's memory file, `CLAUDE.local.md` and the user's `~/.claude/CLAUDE.md` are not counted, so a miss only keeps Crew's copy. Session start, the post-compaction re-injection and the dashboard steering list all take that one answer. That is what keeps the `crew_loads_spec_steering` disjunct of `_project_steering_delivered` true for the project root the folder dedup skips.

conduct is not switchable because it supplies the output contract and capability
entry points. Default skill discovery is a small name/purpose list plus
`skill_search`, not the full installed directory. V1 project notebook bodies are
not a conduct block: their navigation belongs to `memory` and their bodies are
recalled on demand.

Omitting a group **skips its sections** rather than capping them to zero — `MemoryStore.get_context()`'s `_cap(text, 0)` returns a `…[truncated]` marker, not an empty string, so a zero cap emits headers with no content behind them.

A sub-agent that had a group withheld is told so by name (`[CONTEXT SCOPE]`, built by `_build_context_scope_section`), so it reports the gap instead of inventing what it cannot see. That is what makes an aggressive opt-out recoverable: a wrong `false` surfaces as a question rather than a fabrication.

The flags resolve once at spawn and live on `SubagentInfo`. Every path that re-materializes a run from stored fields carries them — the stagger queue entry and `POST /api/spawn/{agent_id}/retry` — so a queued or retried run sees the scope its caller chose. `spawn_continue` does not accept the flags but **inherits** them (`_inherited_context_groups`): a continuation rebuilds session context, because `get_or_create` returns `is_new=True` even when it restores the session via `session/load` (`resumed` is a separate flag and gates only thread history), so an un-inherited continuation would silently regain a withheld group. The live record wins; the run's persisted `context_groups` is the fallback, and a run predating the field records no scope at all — distinguishable from "all withheld" and defaulting to all-on. `GET /api/spawn` reports `context_withheld` only when something was withheld, and `_run_inner` logs the resolved set with the resulting context length.

### Session Resume (`resumed=True`)

`build_message(resumed=True)` uses slim resume after native `session/load`.
It does not reinject the original full memory, skills or agent prompt. It does
re-send the owner's preferences, the learned-lessons block, the steering resources and the folder
steering, because a compacted restored transcript may have lost them; it uses
the post-compaction helpers (`context_assembly/turn.py` → `lessons_parts`,
`steering_parts`) and their gates, and a minimal turn gets none of them.
A resume whose transcript was compacted since its last re-injection
(`needs_reinjection=True`) sends the whole `post_compaction_parts` set instead,
agent prompt, memory navigation, skills index and reply preferences included. The
mark that says so survives a restart (`session_compaction_mark.py` owns its
copy): `mark_needs_reinjection` copies it to the
session map (`session_map.COMPACTED_FLAG`), `consume_needs_reinjection` reads it
once per session record, a landed turn (`note_turn_landed`) clears it, and a fresh
claim (`note_session_head`) drops it.
A direct `build_session_context(resumed=True)` call only skips thread history;
it is not the public turn's slim-resume path.

| Block | Slim resume |
|---|---|
| Thread history | Native provider history retained; no duplicate block |
| Memory, skills, agent prompt | No full reinjection; re-sent after a compaction |
| Owner preferences, lessons, steering resources, folder steering | Re-sent under the post-compaction gates |
| Date, runtime, UI language | Refreshed minimal header |
| Member essentials/rules | Existing lifecycle delivery retained |
| Critical rules | Existing restored context; no full duplicate |
| Cross-tab history | Not injected |

Post-compaction reinjection separately refreshes bounded skill discovery,
protected skill bodies, memory navigation, the owner's preferences, reply preferences and member identity,
and on the Claude Code, Codex, OpenCode and Pi backends the steering resources, under the session-start gate
(`context_assembly/inclusion.py` → `steering_resources_part`).
A minimal-context turn refreshes only what its minimal session start carried, the
agent contract and reply preferences; memory navigation, skills, steering
resources, folder steering and the member section stay withheld.

The owner copy dialog names its destination member. Recovery distinguishes
**Restore experience** from whole-store **Restore backup**. A dirty store switch
offers **Keep editing** and **Discard changes**; keeping the draft leaves the
original member and document mounted. Old initialization-error metadata is
displayed as historical diagnostic text and does not suppress retry of a valid
V1 conversation.

### Member workflow execution

Dynamic workflows persist their canonical execution context in the run record.
Worker creation and reuse, restart and subtree replay retain that identity.
Provider templates select task roles, not memory owners. Ordinary authenticated
MCP calls use the worker session record; no memory-specific process proof or
hidden run-payload directory is involved. See [workflows](workflows.md) for
workflow ownership and execution permissions.
