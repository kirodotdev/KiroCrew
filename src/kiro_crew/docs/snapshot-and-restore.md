# Backup & Restore

`kirocrew snapshot` packs everything Kiro Crew has learned about you into a single
portable `.tar.gz`, and `kirocrew restore` unpacks it, on this machine or a
different one. Use it before an upgrade you are unsure about, to move your setup
to a new laptop, or to merge the memory from two machines you have been using in
parallel. Core snapshots are **not** automatic: unless you configure the AWS
Control app's nightly off-host backup, nothing takes one for you. For a routine
local backup, schedule the command yourself.

## Quick Start

```bash
kirocrew snapshot                                     # write to ~/.kiro/crew/snapshots
kirocrew snapshot ~/my-snapshots --keep 3             # custom dir, prune to 3
kirocrew snapshot --components memory                 # just memory, ~20 MB
kirocrew snapshot --list                              # list existing snapshots
kirocrew snapshot --strict                            # exit 3 if the bundle is incomplete
kirocrew restore snapshot.tar.gz --mode merge         # keep what is here, add the rest
kirocrew restore snapshot.tar.gz --mode replace --components memory,crons
kirocrew restore snapshot.tar.gz --mode merge --dry-run   # preview, write nothing
kirocrew restore --list-components                    # show component names
```

Stop the gateway before restoring. `kirocrew restore` refuses to run while a
gateway is listening, because a live gateway holds the memory database open and
would write over what was just restored. The port it checks is the one every
client command talks to: `KIROCREW_PORT` if set, else `KIROCREW_BOUND_PORT`, else
the port written in `dashboard.url`, else, on Linux and macOS, the running
gateway's verified run marker, else 5476; so a gateway on the port your config
names is seen without exporting `KIROCREW_PORT`. When that port is not the
default, the guard also checks the default (5476, or `KIROCREW_PORT` as read when
the command started), so a gateway still on the default port is seen too. Pass
`--force` only if you know the gateway on those ports is not this instance.

Both commands refuse to run on a platform that cannot open a directory relative to a file descriptor, Windows for one, because every component would then be re-opened by name and an ancestor swapped mid-walk could redirect the copy into a credential store. `--allow-unpinned-staging` accepts that by-name traversal instead; a snapshot taken that way records the weaker staging mode in its `MANIFEST.json`.

### Installs larger than 4 GiB

`kirocrew restore` refuses an archive that declares more than 4 GiB of uncompressed
content, because a small compressed file can declare far more than it holds. `kirocrew
snapshot` applies the same limit before it writes anything. Past the limit it exits 1,
writes no bundle, prunes nothing, and names the largest entry. You then have two
choices:

```bash
kirocrew snapshot --components memory,config,crons    # leave the large component out
kirocrew snapshot --max-archive-gib 12                # or raise the limit for this run
kirocrew restore snapshot.tar.gz --max-archive-gib 12 # ...and at least that N to restore
```

`--max-archive-gib` accepts 1 to 1024. With it, restore also refuses an archive that
declares more than the free space where it extracts.

## What a snapshot contains

| Component | Files |
|-----------|-------|
| memory | `memory.db`, `memory_index.db`, `workspace/memory/`, `workspace/knowledge/`, `memory_stores/` |
| crons | `cron-store/crons.json` (named `crons.json` inside the bundle) |
| config | `config.json`, `config.local.json`, `session_map.json`, `hooks.json`, `ui-prefs.json` (the dashboard's browser-held settings), `notification_settings.json` (notification mutes and priorities), `mcp.json` (the servers added on the MCP Servers page), `project_dir`, `workspace_dir` |
| skills | `skills/` directory, `skill-usage.json` (when each skill was last used; a replace installs it, and a bundle without one leaves this install's) |
| crew-teams | `crew-teams/teams.json` (the Bot team list) |
| workspace | `workspace/`, `plan_memory/` directories |
| notifications | `notifications.jsonl`, without the notes of Incognito and Temporary chats (notes an earlier version stored still travel) |
| dashboard | `folders.json` (sidebar folders), `tags.json` (the tag list), `tag_boards.json`, `recent_projects.json` — a merge installs each only where this install has none |
| security | `telemetry_salt` |
| artifacts | `artifacts/` directory — `--mode replace` only (folder assignments not captured yet) |
| uploads | `uploads/` directory — `--mode replace` only |
| members | `members/` directory: each Bot's `briefing.md` and Dashboard tab — `--mode replace` only |
| app-data | each installed app's `apps/<name>/data/` folder (its items, settings and records; not the app's code) — an app the target has not installed keeps its folder until it is. A data folder holding files Kiro Crew hides from its agents (AWS Control's, a folder with an app's declared credential files) is not carried and a restore leaves it as it is; copy it by hand |
| named-workspaces | named workspace folders at `workspace-<name>/` in the data home — **opt-in**: only when `--components` names it |
| *(not included)* | the tools, MCP servers and skills each Bot was given, in `~/.kiro/mates/` — set them again for each Bot, see below |
| *(not included)* | a named workspace folder placed anywhere else (an absolute `dir`, or a relative one not named `workspace-<name>`) — copy by hand, see below |
| *(not included)* | chat history and the wake-ups set in chats — set the wake-ups again on the new machine |

**Named workspace folders ride only when you ask.** A workspace made with `kirocrew
workspace create <name>` keeps its files in `workspace-<name>/` under the data home. One
folder can be gigabytes, so a default snapshot (and a nightly backup) leaves them out
rather than risk the 4 GiB limit. Name the component to carry them, together with the
rest of a complete snapshot:

```bash
kirocrew snapshot --components memory,crons,config,skills,crew-teams,workspace,notifications,dashboard,security,artifacts,uploads,members,app-data,named-workspaces
```

It carries each workspace in `config.json` whose folder is `workspace-<name>/` directly
under the data home. A folder there that is a link (kept on another disk) is left out and
recorded in `MANIFEST.json` as skipped, as a linked `members/` is. A workspace placed
anywhere else is not carried: `kirocrew snapshot` names each one it leaves out, with its
path. The component carries every such folder or none, and a Bot's own workspace can be
several GiB, so a run that names it may meet the 4 GiB limit; raise it with
`--max-archive-gib` (see above). A git worktree's `.git` is a file that names an absolute
path on the source machine, so a restored worktree folder does not work as a repository
on the new host until you recreate the worktree there.
The workspace entry itself rides in `config`. To move one, copy the folder to the
same place on the new machine, for example:

```bash
rsync -a ~/my-projects/big-repo/ newhost:my-projects/big-repo/
```

A workspace whose folder sits inside a tree this snapshot carries (the default
`workspace/`, unless `--components` leaves it out) is in the bundle and is not named.

On restore, a bundle that carries `named-workspaces` restores the `workspace-<name>/`
folders it holds, to the same place under this data home and nowhere else. Replace swaps
each carried folder whole (the previous one is kept in the pre-restore backup) and leaves
a live `workspace-<name>/` the bundle does not carry alone; merge adds the files a folder
is missing. A bundle without the component, or one from before it existed, restores no
such folder. The bundle's agent config inside those folders is held back exactly as for
`workspace/` (below). The folders land under this data home whatever `workspace_dir`
said on the source machine, and this install's `workspace_dir` is kept.

No component carries chat history (`sessions/*.jsonl`, the dashboard's chats).
Creating a bundle that carries `config` prints a notice that chat history is not
in it, while the source machine is still there, and restoring `config` prints a
warning that chats from the source machine will not appear.

No component carries what you gave each Bot either: its own tools, MCP servers and skills
are files in `~/.kiro/mates/`, outside the data home. On another machine the restored Bots
come back without them, and without the record of the approvals you took back. Set both
again for each Bot. Do not copy the folder by hand: its files name the data home they were
made for, and a Bot under another data home then refuses to save a change.

Both commands say so when `config`, which carries the Bots themselves, is in the bundle or
the restore.

No component carries webhook connections, their tokens or your watches (`webhooks/`),
and both commands say so too. On a new machine make the connections and watches again,
and give each program that posts to a connection its new token, and its new signing
secret if the connection asks for signatures.

A chat an app's schedule opened belongs to that app and schedule, by name, so the
same schedule reaches it on another machine where the app's install gave it a new id.
Chats from before this release record the schedule's id instead. A restore that
includes `crons` gives each such chat in this machine's `sessions/` back to its app,
using the ids in the bundle's `crons.json`, so unpack a sessions archive there before
you run `kirocrew restore`. A chat whose id names a different schedule on this
machine keeps it.

An app's schedule is known by its name, so renaming one an app owns is refused. A new
name for the job in the app's own `app.json` makes a new schedule, which does not reach
the chats the old one opened.

`kirocrew snapshot` does not carry the crew agent templates in `<kiro home>/agents`
(`~/.kiro/agents`) either. The dashboard export carries the ones your crews use when
its "Include agent templates" box is on. Keys and passwords in their tool settings
(environment values, headers, sign-in secrets) are blanked out, so fill them in after
you import; anything inside a command or web address is copied as is. After an
export the dashboard names the templates your crews use that it left out (all of
them with the box off), and on import it names the ones this machine is missing.
On import, each template you can tick shows, in full, the MCP servers, hooks and
tool approvals it sets, with invisible and text-direction characters shown as visible
escapes: once ticked, its servers and hooks run on this machine when its agent
starts, so read them before you tick one from an archive someone else made.
If they are too large to show, or not plain JSON, the card says so and names the
template's file in the archive to read first. For a template that sets none, it says so.
A memory-only export carries none and names none.

The servers you add on the MCP Servers page are kept in `mcp.json` in the data
home, which rides in `config`. The dashboard export does not carry that file, and
neither tool carries `~/.kiro/settings/mcp.json`, the MCP list Kiro CLI also reads.

`memory` is self-contained: it names the markdown half of memory (preferences,
projects, history) and the knowledge base explicitly, so `--components memory`
restores your recall without also restoring every unrelated working file in
`workspace/`. Selections may overlap — asking for both `memory` and `workspace`
stages the shared paths once.

Restoring `workspace`, `memory` (which installs `workspace/memory/` and
`workspace/knowledge/`) or `named-workspaces` never installs the bundle's agent config
found anywhere in the `workspace/` trees or the `workspace-<name>/` folders it installs,
in Replace or Merge: `.claude/`, `.mcp.json`, `.kiro/`, `.codex/`, `.goose/`,
`.goosehints`, `.opencode/`, `opencode.json(c)`, `.pi/` and `.mimocode/`, `mimocode.json(c)`.
An agent session started in `workspace/` or one of its project folders reads them, and a
bundle can come from someone else. Your own copies are kept, and the result names what was
left out. Notes (`CLAUDE.md`, `AGENTS.md`) restore as usual, and the result names each one
it installed so you can read it. The crewmate skills under `workspace/.kiro/skills` are
held back the same way, so a restore onto a fresh home does not bring them back; copy them
from the archive by hand after reading them.

`artifacts` carries the artifact library — every report, log and generated file
saved from a session. `uploads` carries the files handed to the product from your own
disk. Both are absent on a home that has never made one, and absent is not a failure:
`kirocrew snapshot` writes a bundle without them.

**Folder assignments do not ride.** `artifact_folders.json` — the index naming which
folder each artifact sits in — is not carried, so restored artifacts arrive at the
root of the library rather than in the folders they were in. The files themselves are
all there; only the filing is lost, and the folder store already shows an artifact at
the root when it does not recognise the folder id on it. Carrying the index is
follow-up work: it is a record format whose consumers read fields off each entry, so
it needs its own answer for what a restore does with a record those consumers cannot
use, and shipping it half-answered is worse than leaving the filing behind.

**These two are `--mode replace` only.** A merge copies file by file and never
overwrites, and that granularity does not fit a library: an artifact is a directory whose
files describe each other — `meta.json` names the current version, `current.html` is that
version's body, `versions/` holds the older ones, `comments.json` the discussion — and a
slug comes from the artifact's name, so two machines can easily hold the same slug for
unrelated content. Filling in whichever files your copy happens to lack would attach one
artifact's history to another's body. Replace has no such problem: it swaps the tree whole
and keeps your previous one in the pre-restore backup directory.

So `kirocrew restore --mode merge` says these two were skipped and imports the rest, and
refuses outright if they are all you asked for. Merging a library artifact by artifact
needs a rule for when two artifacts are the same artifact; that is follow-up work.

`members` carries each Bot's own folder, `members/<id>/`: its `briefing.md`, its
Dashboard tab under `dashboard/`, and whatever else the Bot keeps there, such as
`drafts/`. A Bot that works in its own folder can make it large, and all of it counts
toward the bundle's 4 GiB limit. The Bot itself rides in `config`, its memory in
`memory` and its team in `crew-teams`. **Some Bot state does not ride:** its permanent
rules and DM binding (`member-records/`) and its activity history (`crew-log/`) are in
no component, and the folder's legacy `activity.jsonl` files are left out on purpose. A
restored Bot keeps its briefing, dashboard, memory and team, and starts with no rules,
no DM thread and an empty activity history. `members` is `--mode replace` only for the
same reason as the library: a folder is named by the Bot's slug, two machines can give
one slug to different Bots, and the files in a folder describe each other.

Two consequences of a replace that carries `members`:

- It swaps this machine's `members/` for the bundle's, so a legacy `activity.jsonl` this
  machine had not yet folded into its activity history is gone from the live folder. Only
  the pre-restore backup directory still holds it.
- A Bot that still owed its first welcome on the source machine carries
  `welcome_owed.json`, so it greets you on the restored machine as if it were new there.

**A `members/` that is a link is not followed.** Kiro Crew supports keeping the Bot
folders in a folder outside the data home through a link at `members/`; a link that
leads to the data home, a folder above it or a folder inside it is refused. A snapshot records that link as skipped in
its `MANIFEST.json` and still writes the rest of the bundle; copy the folder the link names
by hand. The bundle counts as incomplete: `--strict` exits 3, and `--keep` keeps the last
bundle that still holds the Bot folders. A restore whose bundle carries no `members/` leaves the link alone, and a replace
that does carry one refuses before changing anything, rather than write through the link.

`workspace/hygiene_data/` and `workspace/insert_facts*.py` are excluded: they are
large and regenerable.

`memory_stores/` holds named V1 stores and member-scoped V2 stores. V2 learning
has one SQLite authority, including history, full-text search and vectors;
manual rules and project guidance remain separate files. Snapshot memory capture
uses SQLite backup for consistent committed state, including WAL data.
Local rolling backups and pending restore journals stay on their host. Historical
host credential and runtime-log filenames are excluded from portable bundles.

Archives contain member memory in cleartext. Keep them in storage appropriate
for the data. Owner-only staging and extraction permissions protect against other
OS users, not arbitrary code run as the same user. Member-scoped tools do not
promise confidentiality for exported copies.

The security event log's HMAC key (`sel_hmac.key`) is deliberately **excluded**
from every snapshot, and is regenerated on the restoring host. That keeps each
machine's audit-log signatures bound to the machine that wrote them, so a copied
snapshot cannot be used to forge audit entries elsewhere.

## Purpose: backup vs share

Every bundle records why it exists, and each component declares whether it is safe to
hand to another person.

| Purpose | Meaning | Today |
|---------|---------|-------|
| `backup` (default) | Restoring onto a host you control | Everything selected rides; the LOCAL archive is unredacted — that is the point |
| `share` | Leaving your control | **Refused for every component** |

`--purpose share` refuses whatever you select, and that is deliberate rather than
unfinished. Whether a component is safe to share is a question about its **content**, not
its shape: a workspace file, a skill, a cron's `env` map, a notification body or a lesson
you pasted a token into can each carry a credential, and staging cannot tell. Nothing
claims share-safety until the redaction work behind it exists. The purpose, the
per-component declaration and the refusal are all live, so the first certified component
only has to change its own declaration. A component added without a policy declaration is
refused at staging rather than defaulting to permissive, so a new component cannot inherit
a permissive value by omission.

Use `--purpose backup` — restoring onto a host you control is what this feature is for.
The bundle's manifest records the purpose and each component's declaration, so a reader of
a bundle can tell which they are holding.

## Off-host copies

A snapshot written only to `~/.kiro/crew/snapshots` does not survive losing the machine,
which is the whole point of backing up. Getting it off the host is not this module's job:
the **AWS Control** app owns the destination and everything that protects it. It creates
one private drive bucket per account, re-asserts the whole posture on every write (public
access blocked, default encryption, ACLs disabled, object ownership enforced, versioning
on), routes every call through a single audited `aws` chokepoint, takes consent through the
existing AWS-usage grant, and runs the nightly schedule. Set it up and read its state from
that app's console; there is no destination flag here any more.

What stays here is the one thing a hardened destination does not do: **rewriting the bytes
that leave**. A private bucket still holds whatever was put into it, and a bundle restored
somewhere else carries every secret the original held.

### The redaction switch

Redacting the outbound copy is opt-in, and the switch lives at
`<data home>/backup/redaction.json`:

```json
{"redact_uploads": true}
```

It is **off by default**, deliberately. Substituting a placeholder changes a value's
length, and any payload whose format depends on byte offsets is invalidated by that. So
turning this on trades exact fidelity for a safer copy, which is a call to make rather than
a default to inherit.

No file means off, and that is the common case. If the file IS there, the value must be
exactly `true` or `false`: a `"true"` string or a `1` makes the upload refuse and name the
file rather than guess which way you meant it, because resolving it either way would decide
on your behalf whether your files get rewritten.

When it is on:

- Only the OUTBOUND copy is rewritten. The local archive is never touched: it sits on the
  machine that already holds these secrets, and redacting it would damage the only copy
  that restores complete.
- Some files also lose values by their kind: a credential column of a `.csv` or `.tsv` file,
  a credential member of a `.json` file (`auth` only inside `auths`), and the password of a
  `.pgpass` or `pgpass.conf` line. A file of page texts with `"password": "Password"` loses
  that word in the copy. In a file of `name,value` lines without a header, the names on other
  lines can be masked too, and a header below a comment line is not seen. Redaction is a
  pattern match, so a value in some other shape or file can still ride.
- Databases are rewritten value-by-value through SQL rather than over their bytes, and
  every outbound database is rebuilt afterwards so no old value survives in page slack.
  Two rows are never merged: when redacting makes a unique value equal to another row's,
  the send is refused, even for a column declared `ON CONFLICT REPLACE`.
- The copy's own three-dotted-segment rule counts a value as a token (a JWT or a Discord
  bot token) only when it mixes upper and lower case letters, so a `snake_case` name such
  as the memory key
  `project.my_long_project_name_demo.stage1_fix_round.some_long_descriptive_key_name`
  rides as it is. The general redactor still masks anything in its exact Discord shape: a
  first segment starting with `M`, `N` or `O`, then a middle segment of exactly 6
  characters, as in an `UPPER_CASE` name like `MY_LONG_PROJECT_NAME_01.ROUND1.…`.
- A Python cache file (`.pyc`) is left out when its script stands beside its folder. It
  is not text, and Python writes it again. The report says how many were left out.
- A pass that cannot complete **refuses the send**. "Could not redact" never falls through
  to "send it unredacted", so a redaction failure costs you that upload, not your secrets.
- Content that cannot be proven safe is refused rather than shipped: a file whose bytes are
  opaque, a database that fails its integrity check, a text container that declares its own
  extents, or a database whose triggers keep reintroducing the values the scan just removed.

The agent cannot reach this file. It is fenced at the same level as the command deny list
and the computer-use enable, for reading as well as writing -- flipping it off is the
attack, and reading it tells an attacker whether the store is currently being scrubbed.

Two consequences worth knowing before you turn it on:

- **Restoring a redacted off-host copy gives you working memory and inert credentials.**
  The shape is complete and the databases are valid; the fields that authenticate are not.
  Re-enter them after restoring. The restore prints what was redacted, so you are told
  rather than left to discover it.
- **A backup that an app made can go without some files.** A picture or another file that
  Kiro Crew cannot check for credentials is not in it. The restore names those files. On a
  new computer they are missing. On the same computer a Replace stops while one of them is
  still there, because it would remove it. Close the programs that use them, move all the
  files it names out of the Kiro Crew home, run the Replace, and put them back. `--mode merge`
  removes nothing, but it does not bring uploads, artifacts and Bot folders.
  A file or folder whose name holds a key or another credential stops such a backup. The app
  shows where it is, with the credential hidden. Rename it, then back up again.
- **Redaction is pattern-based, so it can over-reach.** A note holding something that
  merely looks like a key can lose that text in the off-host copy. The local archive is
  unaffected, and the per-path replacement counts are printed at upload and again at
  restore so you can judge whether a count looks wrong.

Search indexes and files whose only purpose is to be secret are left out of the outbound
copy entirely rather than blanked, because an inert key present in the bundle is
indistinguishable from a rotated one. Restore reports an absent index and what to rebuild.

### Restoring a bundle that came from off-host

`kirocrew restore` takes a **local path**. An `s3://` argument is refused, with a message
telling you to fetch the bundle through the AWS Control app first and then restore the file
it hands back. That app deliberately lands a fetched archive in its own restore directory
and returns the path rather than hot-swapping it under a running gateway: restoring into
live state is this module's job, and it needs the gateway stopped (below).

## Restore

### Replace vs merge

| Mode | Behavior |
|------|----------|
| `replace` | Overwrite the target with the snapshot, backing up any existing state first, except `session_map.json` and `workspace_dir`: they name folders on the machine that made the snapshot, so this install's copy stays (see below) |
| `merge` | Import new data without overwriting what is already there |

There is no default mode. Name one with `--mode replace` or `--mode merge`.
Without `--mode`, a restore on a terminal asks which to use and accepts only
`merge` or `replace`; any other answer stops it with nothing changed. Off a
terminal it refuses before it reads the archive.

In `replace` mode the state being overwritten is saved first. Named stores go
into `memory_stores/.member-backups/pre-restore-<timestamp>/` inside the data home,
where agents cannot read them. Other components go into `pre-restore-<timestamp>/`
at the data-home root. The saved paths are printed, so a wrong-snapshot restore
is recoverable. A core database such as `memory.db` moves aside together with its
`-wal`, `-shm` and `-journal` files, so the installed copy is never replayed over by
the old database's log; rollback removes any such file the failed run left and puts
the saved ones back. If rollback cannot finish, the failure report names both locations.
A replace refused while the state is still being saved changes nothing and removes
its partial saved copy; if that copy cannot be removed, its path is printed.
Rollback restores only paths whose mutation actually began. A phase-one copy of a
later, untouched tree is not written back over live data that arrived while an earlier
component was being replaced.

A replace keeps this install's live `config.json`, `config.local.json` and
`hooks.json` unless you pass `--include-config`, because a running gateway applies
them within seconds (`agent.jail` needs a restart). The command prints which of the
three it kept; `--dry-run` prints the same notice. A file that does not exist yet is
still installed from the bundle, and the notice names it, except `config.local.json`
while `config.json` is kept: that overlay outranks `config.json`, so the notice names it
as not installed. With `--include-config` the
three files are overwritten after the old ones are saved. Whenever any of the three is
installed, picked or not, hooks that run commands and command or script cron jobs come
back disabled or paused, and the
command warns that the bundle may not come from this install and that its config can
change sandbox, approval and channel settings. The dashboard import says the same in its
result.

A restored `mcp.json` (a replace, or a merge into an install that has none) comes back
with every server entry that can run a command, connect to a URL or change a server
another file declares switched off. The command
names them; turn each one back on from the MCP Servers page after reading it. A server
you already have with the same settings stays on or off as it is, so on a new computer
every server comes back switched off, and on the same one only what changed. The restore can
also replace a file that such a server runs, for example a script in your workspace, so the
result names each server that is still on: check the ones that run a file of yours. The
dashboard import does the same when a replace installs the file and lists the names in
`disabled_mcp_servers`. If switching a server off would discard comments or trailing
commas, the restore or import refuses the bundle before installing it.

### What merge does per component

- **Memory**: existing entries win, new keys are added
- **Crons**: deduplicated by job name. Existing jobs are kept; new jobs are
  imported with fresh IDs. If either cron file has a JSON shape the merger cannot use, the cron merge is skipped.
  A job in the snapshot that the scheduler cannot load, or that has no name, is left out and reported. A replace,
  or a merge into an install with no cron file, also leaves out and names a job that cannot load, and restores the rest.
- **Notifications**: deduplicated by timestamp. On a platform without
  `O_NOFOLLOW` (native Windows), a merge into an existing `notifications.jsonl`
  is skipped with a message and no `✅ notifications` tick; the dashboard import
  lists it under `refused_merges`.
- **Config and security**: only files that are missing are restored, never
  overwritten. Every running install already has a `config.json`, so a merge
  usually restores none of the bundle's settings; each settings file kept that
  way is named (`↩️  config.json: kept the existing file; the bundle's copy was
  NOT merged into it ...`) and `✅ config` is printed only when no setting was
  left behind. Host state in the same component (`session_map.json`,
  `workspace_dir`) keeps this machine's copy silently in a merge. Neither mode
  installs `session_map.json` or `workspace_dir` from the bundle, even where this
  install has none, so a restore on the same machine does not bring back the
  bundle's session resume bindings; a restore also never installs the archive's
  `project_dir`. A replace says `↩  <file>: not restored` and keeps this install's
  copy of each. A bundle
  `ui-prefs.json` or `notification_settings.json` that its own store would read
  as empty, or refuse, stops the restore before anything is installed. A replace
  always checks it; a merge checks it only where the destination lacks that file,
  because only then would the merge install it. A restored `config.json`, `config.local.json`, `ui-prefs.json` or `mcp.json` is
  installed owner-only, as its own writer creates it. A bundle's `config.local.json` is never installed by a merge, even
  where the receiving install has none: that overlay outranks `config.json`, so
  it is reported (`↩️  config.local.json: not applied ...`) instead. To take the
  bundle's settings, re-run with `--mode replace --components config
  --include-config`, which saves the current files in the pre-restore backup first.
- **Workspace and skills**: only files that do not exist at the destination are
  copied. `skill-usage.json` is merged per skill instead: each keeps its later last
  use and its larger use count, so neither machine's last use of a skill is lost
- **Crew teams**: `teams.json` is installed only where the destination has none.
  A replace from a bundle with no `crew-teams/` tree removes the live team
  document (saved to the pre-restore backup first), unless the bundle's
  `MANIFEST.json` lists `crew-teams` or `crew-teams/teams.json` as skipped, as a
  scheduled snapshot's does (see [Scheduling your own backups](#scheduling-your-own-backups)):
  that bundle never read the team list, so the live one is kept, whichever
  system made the bundle

So a merge never destroys anything on the receiving machine. If you want the
snapshot to win, use `--mode replace`.

**The dashboard's import follows the same rule for settings.** The import on
Settings > General > Back up & restore configuration (a `.zip` from the dashboard's export) defaults to
Merge too, and its Merge never overwrites a settings document: `config.json`,
`ui-prefs.json` (the browser-held settings) and `notification_settings.json` are
installed only where this install has none, and one this install already has is
kept exactly as it is. Like `kirocrew restore`, it never installs the archive's
`config.local.json`, even where this install has none, because that overlay
outranks `config.json`. The result names every settings file it kept, so a Merge
that brought none of your settings back says so. To restore the archive's
settings over this install's, choose Replace in the mode menu, tick the box that also
replaces `config.json` and `hooks.json`, and import again. Replace always restores
`ui-prefs.json` and `notification_settings.json`; `config.json`, `config.local.json`
and `hooks.json` replace this install's files only with the box ticked (the dialog
says so and, when ticked, warns that the archive's config can change your sandbox, approval
and channel settings), and
the files it replaces are saved to `pre-restore-<timestamp>/` first. A file that does
not exist yet is installed either way, except `config.local.json` while `config.json` is
kept: that overlay would outrank the kept file, so it is named as not installed. Replace also leaves `session_map.json` alone,
and installs the archive's `workspace_dir` only when it is a plain folder under
this home (not the home itself, the data home or a folder holding it, or a
protected folder); otherwise this install's copy stays and the result names it.
A settings file in the archive that is not
usable is named in the result and never installed, in either mode.
Memory, crons and workspace files follow the never-overwrite rules above in
both tools. Skills do not: a dashboard Merge installs none of the archive's
skills, even ones this install lacks, and the result names the skills it held
back. Only the dashboard's Replace, or `kirocrew restore`, installs them.

**Restore only a bundle you made.** The settings files a restore installs are the
bundle's own, with its approval, hook and sandbox settings, such as the tools and
sources it approves without asking. Replace installs the bundle's `config.json` and,
if it has one, its `config.local.json`. If the bundle has no `config.local.json`,
this install's own one stays, and its settings still win over the restored ones. A
merge installs the bundle's `config.json` only where this install has no
`config.json` yet, which in practice is a home where
Kiro Crew has never run (`kirocrew setup`, which the installer runs, and the first
start each write one). The restore does not pause scheduled jobs that only send the
agent a message, so one that is on runs at its next time under the settings then in
effect; it pauses a job that runs a command or a script. On a running gateway, the
tools and sources the bundle approves without asking take effect when the gateway
reloads the restored settings, with no restart; a setting that needs a restart, such
as `agent.dangerously_skip_permissions` (approve every tool), applies from the next
start.

The dashboard export also carries your chat folders (`folders.json`). The
import adds every folder this install does not have, matched by its id, and
leaves the ones it has as they are, in Merge and Replace alike, so imported
chats sit in their folders again. A folder's project is not carried: it names
a folder on the old computer, so the folder's chats open in the default
workspace until you set its project again. An imported folder keeps what you
can set when you create one (name, parent, colour, icon, default agent, crew
and prompt). Its tags, steering folders, and any app, crew member or channel
it belonged to stay behind. A folder is not added where its parent already
holds one of the same name, and one that would land inside a crew member's
home goes to the top level. At most 500 folders are kept, and the import warns
with how many folders it did not add. With the sidebar's folder order on
**Custom** (the default), the folders it adds show after this install's own, in
the order you dragged them into on the old computer.

Installed apps and their data are not carried. Once the download starts, the
dashboard export names every app that is on and every app you installed
yourself, so you can install it again or turn it back on on the other machine;
an app's data stays on this one. A built-in app that is off is not named,
because every install starts with it switched off, and its data, if it has
any, is not carried either. A memory-only export names none.

The archive lists the apps the export named. On the other machine, the import
names each one that machine does not have, or has off though it was on where
you exported, and installs none of them. An app that was off there and is
installed here is not named. No app's data is in the archive, so an app that
is already on here keeps only the data this machine has. The list holds at
most 200 apps; the import says how many more the other machine had, which it
could not check. An archive from an older version lists no apps, and its import
names none.

The dashboard export is a backup of this install. It leaves out Kiro Crew's own
credential files (`.env`, `.local_secret`, `sel_hmac.key`, `telemetry_salt`)
wherever they sit, and never reads the secrets vault. The match is by exact
file name, so other credential files in your workspace folder, such as
`.env.local`, `.aws/credentials` or `.ssh/id_rsa`, go into the archive.
Your settings, memory, the files in `workspace/`, `plan_memory/` and
`skills/`, and the cron and hook lists are copied as written: a token typed
into a setting, a cron job's `env` values and anything written into a job's
or a hook's command go into the archive. To
keep a script job's secret out of it, save the secret in
**Settings → Secrets** and approve the job's request for it on the Schedule page
(`secret_env`). The grant holds only the secret's name. Approving it does not
remove a value the job already holds in its `env` map, and the archive still
carries that value, so take it out of the job as well.

It also leaves out these names where Kiro Crew keeps its own runtime state:
`snapshots/` and `uploads/` folders at the top of the data home, pid files at
its top, in `run/` and in `workspace/sim-mirror/`, `session_map.json` and the
two pid lists at its top, and `skills/auto/`. An `outbox/` folder at the top
of the data home is left out too, and so is the outbox Kiro Crew writes in
your workspace folder when you set that folder inside `workspace/`,
`plan_memory/` or `skills/`. A folder or file of yours with one of those
names elsewhere in `workspace/`, `plan_memory/` or `skills/`, such as `workspace/app/tests/snapshots/` or a
skill's own `auto/` folder, goes into the archive. Inside a memory store in
`memory_stores/`, a `snapshots`, `outbox` or `uploads` folder, a pid file and
a file with a left-out name stay out at any depth. Python's `__pycache__`
folders are left out wherever they sit. A bundle `kirocrew snapshot` writes
(`kirocrew-snapshot-<time>.tar.gz` and its temp file) holds this install's
settings and credential files, so one below a folder named `snapshots`,
`uploads` or `outbox`, or in a skill's `auto` folder, is left out too; other
files there go into the archive. A bundle you keep in a folder of any other name
goes into the archive.

The dashboard export leaves out folders that tools rebuild inside your
workspace folder (`node_modules`, `.venv`, `venv` and tool caches such as
`.pytest_cache`), and the import skips them in an older archive. A backup that
unpacks to more than 2 GiB is accepted when no single file is over 2 GiB, the
total stays under 64 GiB and at most 100 times the archive's own size, and the
disk has room for it twice plus 1 GiB. When one is refused, the message names
its biggest folders.

#### Known limitation: the knowledge database is not row-merged

`workspace/knowledge/knowledge.db` follows the file rule above rather than the
row-level rule that `memory.db` gets. If the receiving machine already has a
knowledge database, a merge **keeps that one and does not import the snapshot's
rows**. The restore says so on the spot rather than reporting a silent success.

The reason is that combining two knowledge libraries is not a copy: that database
carries a full-text index plus foreign keys spanning its `sources`, `items`,
`mentions` and `source_locations` tables, so a correct merge has to remap keys,
rebuild the derived index, and first decide what makes two documents the same
document across two machines. `memory.db` gets row-level merging because that
merge is written per table for its own schema.

Until the same is written for the knowledge schema, the two ways to move a
knowledge library are:

- `--mode replace`, which takes the snapshot's knowledge database whole; or
- restore onto a machine that has no knowledge database yet, where nothing is
  being merged and the snapshot's copy lands directly.

Named stores merge as whole directories, in both snapshot restore and dashboard
import. An existing `memory_stores/<name>/` is kept whole: no missing files are
added to it, so a V1 database cannot gain a V2 manifest or index. Each kept store
is named in the result. Only stores the receiving machine lacks are installed,
with their manifest, databases and memory files together. Empty directories and
Markdown-only stores are kept too; missing databases do not mean local notes can
be combined with another store's identity. Use replace to take the archive's store.

#### Replace refuses while a named store is open

A named V1 or V2 store that some process still has open would survive the replacement as
an unlinked file, and that process would keep writing memory nothing will ever
read again. `--mode replace` therefore takes each store's lifetime lock for the
whole replace and refuses, before changing anything, when one is already held:
stop the gateway (`kirocrew stop`) and any other process using the store, then
re-run. A store that something tries to open during the replace waits for it to
finish. The dashboard import answers the same refusal with its reason instead of
applying. On POSIX, named V1 Markdown-only dashboard caches hold admission until
their last user releases the object. Snapshot and ZIP-export readers hold admission
while copying named stores, so replacement cannot mix their files across generations.
Creating and publishing new named stores waits behind the same namespace lock as
replace, merge and backup reads. Replace holds that lock before listing stores and
keeps it through rollback, so a successful concurrent create is not silently erased.
Opening a named vector store also takes namespace admission before its lifetime lock
and SQLite initialization. A cold open with no directory waits until replace finishes;
it cannot create an open database that replace then deletes. Directory creation helpers
and pending member-restore activation follow the same order. Global V1 is unchanged.
Keep the gateway stopped for replace because external writers may bypass these locks.
On every platform, named Markdown and lesson-file reads and writes hold the namespace
lock for the full operation, including index updates. A write that starts during replace
waits until replacement or rollback finishes; it does not disappear between backup and
clear. This also protects Windows stores that have no SQLite database. Global V1 is
unchanged. Windows SQLite handles separately prevent deleting an open database.
Async lesson and memory requests perform locked reads and store construction in
worker threads, so waiting for replace does not freeze the gateway event loop.

Because those locks live under `memory_stores/.member-backups/`, replace clears
`memory_stores/` store by store and leaves its host-local entries
(`.member-backups/`, `.execution-logs/`, `.member-api-key`) in place, the way the
default store's `<home>/backups/` is left in place. If replacement fails, rollback
restores the store directories into that same root without removing the locks or
the saved copy. The default, unnamed store does not take this named-store lock.

#### Replace and snapshots taken before named stores were backed up

Replace makes each memory tree match the archive, so a store directory the
archive does not carry is removed (saved under
`memory_stores/.member-backups/pre-restore-<timestamp>/`).
The one exception is a snapshot whose `MANIFEST.json` predates version 4:
those were written before the tree was part of `memory`, so their silence says
nothing about the source. Replacing from one leaves the live named stores exactly
as they are and prints a line saying so, while the rest of `memory` is replaced.
### Options

| Flag | Description |
|------|-------------|
| `--mode replace\|merge` | The restore mode. Without it a terminal is asked and a non-terminal is refused |
| `--components X,Y` | Restore only these components |
| `--dry-run` | List what would be restored and write nothing |
| `--list-components` | Show the component names and what each covers |
| `--force` | Restore even though a gateway is listening |
| `--allow-unpinned-staging` | Permit path-based restore when descriptor-pinned traversal is unavailable. |

After a restore, run `kirocrew restart` so the gateway picks up the new state.

### Integrity check

In `replace` mode every database the snapshot carries is checked **before any live
state is touched** — `memory.db`, `memory_index.db`,
`workspace/knowledge/knowledge.db`, and every named store's
`memory_stores/<name>/memory.db` and `memory_index.db`. A snapshot whose database is unreadable or
fails its integrity check is refused with a non-zero exit and nothing is
replaced, so a corrupt archive cannot leave the data home sitting on it. This
matters most for a bundle fetched from S3, which is untrusted input regardless of
whose bucket held it.

Other `.db` files inside a restored folder are only checked when they open as a
database at all, so a file that was never SQLite — a Windows `Thumbs.db`, say —
does not block a restore.

On Windows a file that names one of the databases above in another case, such as
`workspace/knowledge/KNOWLEDGE.DB` or `memory_stores/Alpha/memory.db`, is checked
as that database, because Windows opens it under that name. On Linux and macOS
only the lower-case name is checked this way.

`merge` mode validates its own source before importing rows and skips a component
whose incoming database is unsound, rather than failing the whole command: a merge
cannot corrupt the receiving database, because it copies rows out of the incoming
one instead of putting it in place.

If the full-text index (`memory_index.db`) is missing you get a warning: search
keeps working, but the index needs to rebuild first.

## Security

Snapshots are handled as untrusted input on the way in and as sensitive data on
the way out.

- Archives containing symlinks or hardlinks are rejected before extraction, so a
  crafted archive cannot be used to write outside the data home
- Entries with `..` or absolute paths are rejected
- Extraction strips ownership and permissions from the archive
- Both snapshot and restore emit security audit events, including a rejected
  restore and the reason it was rejected
- The tarball itself is created owner-only. It still contains your config,
  memory, and workspace, so treat it as private: store it with restrictive
  permissions and do not send it over a channel you would not send your notes
  over

## Scheduling your own backups

`kirocrew snapshot` runs only when something runs it. OFF-HOST backups are scheduled
by the AWS Control app, which drives a nightly run of its own. For a LOCAL-only
schedule, add a cron job that runs the command -- for example by asking the agent to
schedule `kirocrew snapshot --keep 7` daily. Verify it afterwards with
`kirocrew snapshot --list`: an unverified backup job is the same as no backup.

A cron job runs its command inside Kiro Crew's sandbox, which hides the team
list (`crew-teams/`) from every sandboxed process. A scheduled snapshot therefore
cannot carry your Bot teams: it prints `Not carrying .../crew-teams`, and its
`MANIFEST.json` lists `crew-teams` as skipped (`masked_by_sandbox`). `--keep`
still prunes the scheduled bundles, because none of them holds the team list, but
it keeps an older bundle that does hold it, such as one you made from your own
terminal. To back up your teams, run `kirocrew snapshot` from a terminal now and
then, for example after you change a team. A replace restore of a scheduled
bundle keeps the team list you have instead of removing it.
