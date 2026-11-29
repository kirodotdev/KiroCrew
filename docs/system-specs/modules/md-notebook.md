# Notes Module

## Overview

Notes is a builtin App Store app (`kiro_crew/apps/builtins/md_notebook/`) for keeping a
markdown notebook inside a git repository. It runs as a managed app backend SUBPROCESS: an
aiohttp server on the backend-assigned port, reached only through the gateway proxy. Every
proxied request carries an HMAC signature (`X-KiroCrew-Proxy: <ts>:<hmac>` over
`<ts>:<METHOD>:<path>[?q]:<sha256(body)>`, +/-60s window) verified fail-closed by
`proxy_auth.verify_proxy_request` in the backend's middleware. A failed verification is
SEL-audited before the 401 goes out (`operation=proxy_auth_failed`, `outcome=denied`,
path only — no query string, which can carry note names; emitted off-loop via
`asyncio.to_thread`, following the file-explorer builtin's convention). The bare `/health` path is
the single exemption, because the gateway's own liveness poll hits it unsigned. Gateway
session auth gates the proxy entrance as with all builtin apps.

The app id is `md-notebook`; the display name is "Notes". `defaultEnabled` is false, so it
appears in the Apps library ready to be switched on rather than enabling itself.

**Adopted onto its own repository.** The wheel pins the app (`apps/adoption-pins.json`,
[app-kit-platform.md § 33](app-kit-platform.md#33-former-built-in-adoption)) at
`KiroCrewCaptain/kirocrew-app-md-notebook` with `minAppSdkLevel` 10, the level at which the
agent's file tools fence an installed app's `credentialMasks` (its directory entry `state/`
alone is a level-8 use), so a host whose record is builtin-owned swaps
it in place onto that tree at a restart, keeping `data/` (`data/state/` with the vault
registry, the settings and the GitHub token included), `.app_secret`, the approved grants
and `enabled`; the rail keeps `/md-notebook` and the `NotebookPen` glyph, and the wheel copy's
`version` is the pinned one (D12). A host still on the previous layout is swapped only once
the state move into `data/state/` has sealed, whether or not Notes is enabled (State Layout
below). The repository's `app.json` declares the same `permissions` and the same
`credentialMasks` as the wheel copy, so E9 holds nothing back, and the tool gate keeps
fencing `data/state/` after adoption because it reads the shipped wheel copy's declaration
(once a release deletes that copy, the one its pin row froze from it, app-kit-platform.md
§ 33).
A fix to the app lands in that repository first; a change to the wheel copy needs its
`App repo:` line.

**Where the backend's code lives.** `server.py` is the backend's entry point (`app.json`
`entryPoint`; the gateway runs it as `__main__`, and `syncer.py` imports it) and a mirror
facade (`kiro_crew._facade_mirror`): every name stays reachable as `server.<name>`, and a
patch through it reaches the owner modules beside it. It keeps the per-process state -- the
save, vault-write, vaults and settings locks, the note caches and change watches, the
self-write marks and the gh token memo -- with every function that reaches it, every route
and the app wiring. New work goes to the owner of its responsibility: `server_store.py` (the
data home, the staged state writes, `vaults.json`, `settings.json`, the PAT),
`server_http.py` (`ApiError`, request bodies, the proxy-auth and error middlewares),
`server_paths.py` (vault and note path checks, note staging, listing and reads, the save
guard) and `server_host.py` (gh discovery, the trusted spawn env, the file-manager reveal
and the folder chooser).

## Responsibilities

1. **Vaults** — clone a remote repo into `<home>/vaults/<id>/`, or attach an existing local
   working tree in place (no second copy on disk)
2. **Notes** — list, read, save, create, move and delete markdown files within a vault
3. **Links** — parse `[[wikilinks]]`, resolve them by title then filename, and build the
   reverse map so a note can show what links back to it
4. **Search** — full-text index over titles and bodies, with a title boost
5. **Sync** — commit, fetch, merge and push in one call, reporting conflicts without
   overwriting anything
6. **Knowledge** — persist a per-vault flag recording that the folder is registered as a
   Knowledge source (registration itself happens in the UI, which holds the user session)

## State Layout

Rooted at `MD_NOTEBOOK_HOME`, defaulting to `~/.kiro/crew/workspace/md-notebook/`:

| Path | Contents |
| --- | --- |
| `vaults/<id>/` | Vaults this app cloned itself. Attached vaults stay where the user has them. |

The state files live in `<crew-home>/apps/md-notebook/data/state/`, the directory the
app's manifest declares in `credentialMasks` (`"state/"`, App Kit seam level 8,
[app-kit-platform §37](app-kit-platform.md#37-an-apps-credential-files-are-masked-by-its-own-manifest-seam-level-3)),
and ignore `MD_NOTEBOOK_HOME`:

| Path | Contents |
| --- | --- |
| `vaults.json` | Vault descriptors. No secrets, but `localPath` is what sync runs git against, so the directory is masked and on the tool gate (through the shipped declaration). |
| `pat` | GitHub token, chmod 0600, never echoed back to the UI (only a boolean is). 0600 alone does not isolate another process running as the same user, so the directory is masked and fenced. Cleared by writing an EMPTY file, never by `unlink`: the empty file is the reader's absent-equivalent. |
| `settings.json` | The `autoSync` authorization bit, `autoSyncMins` cadence, and `lastSync` stamps. Written with `fsync`, so a rename from an unflushed page cache cannot discard an acknowledged toggle. |
Every state writer stages its temp INSIDE this directory and renames it onto a name in the
same directory, so the publish never crosses a mount point. (An older layout kept the files
at `workspace/md-notebook/<name>`; under the Linux sandbox each was its own bind mount and
every state write failed with `EXDEV`.) The directory is masked as a whole, so a temp or
crash orphan holding PAT bytes is always covered, and a sandboxed child cannot rename
`apps/md-notebook/data` or any folder above it (the parent pins every hidden leaf gets,
`security.md`).

**The previous layout and its move.** The release before this one kept the same three
files in `<crew-home>/md-notebook-staging/`, a top-level directory core masked and handed
back to the shipped backend by name (`_APP_BACKEND_OWNED_LEAVES`, which is empty). That
directory stays masked and fenced and is handed back to no spawn.
`md_notebook_state.move_state_to_app_data` copies it into `data/state/` once, in the
gateway, after the legacy move below has sealed: each file's bytes there (or its
absent-equivalent) are written over whatever `data/state/` holds, so a file an agent
planted there before the directory was masked is replaced, never trusted; then the
directory is synced and `.moved-to-app-data` written in `md-notebook-staging/`, where no
agent can plant it, and only after that seal is the old PAT emptied in place, so a pass that
stops in between can never copy an emptied PAT over the moved one (a sealed pass empties a
PAT still left there). Every pass that reports the move done, a sealed one included, syncs
`md-notebook-staging/` first, so the backend starts only once the marker's name is durable;
a power loss can then never bring back an unsealed move that copies the old files over what
the backend saved since. The registry and settings copies stay, so an older build still
finds the vaults; what an older build does with the moved token is under **An older build
does not mask the moved token** below.

**This move waits for older sandboxes.** A sandbox's masks are fixed when it starts, and one
started by the previous build masks `md-notebook-staging/` but not `data/state/`, so it would
read the token the moment it landed there. The move therefore runs only in the gateway,
through Notes' row in `apps/legacy_state_moves` (`sealed_default_legacy_state`): at the
start of the shipped backend or of a record adopted from the wheel's pin, before adoption
swaps the record (whether or not Notes is enabled) and at every
boot for a record adopted under pin trust; and only while
`older_sandboxes.sandboxes_masking_only` names no live process that masks the old directory
and not the new one (or cannot read the process table). On Linux that is the kernel's own
record: each same-uid process's `/proc/<pid>/mountinfo` (each live thread's, when its main
thread has exited), which a confined process can neither
change nor hide, at every spelling of the data home. On macOS it is each same-uid process's
Seatbelt policy, asked through `sandbox_check` whether it may read each directory at the data
home's canonical spelling: one denied the old directory and not the new one, or whose answer is
unknown, holds the move. The policy is the kernel's and every child inherits it, so emptying an
environment or detaching does not shed it. On both, a process can exit between being listed and
being judged and leave a child the listing never saw, so each new snapshot is judged too, and a
scan answers "none" only once a snapshot shows nothing new it could not judge and every process the
previous one could not judge still there, unchanged; a table that keeps changing holds the move as
an unreadable one does. Windows
masks nothing in any build, so nothing waits there. While one is alive the token stays in
`md-notebook-staging/`, which every build masks, the gateway logs the pids, and Notes stays
off; every later start of the backend checks again. Spawn prep runs only the first move
(`sandbox_staging._migrate_md_notebook_legacy_state`) and, until the second seals, creates
the empty `data/state/` before each spawn so that every sandbox of this build masks it. It
never makes a `data/` while an install or keep-data uninstall holds the tree at
`apps/.md-notebook-data-tmp/` (the restore's rename would land inside it); the generic
materialiser makes `state/` inside the moved-aside tree then, and the move itself waits.
Adoption waits too: APPLY swaps the record onto its repository only once the move has
sealed, so an adopted backend never opens an empty `data/state/` while the state sits in
`md-notebook-staging/`, which it cannot read
([app-kit-platform §33](app-kit-platform.md#33-former-built-in-adoption), "A legacy state
move holds the swap"). A Notes backend that is neither the shipped one nor a record adopted
under pin trust (a third-party app under the name) gets neither the move nor the wait, so
the token is never written into its data directory.

**Legacy move.** `kiro_crew.md_notebook_state.migrate_legacy_state` moves real state from the
old bare names into this directory, in one pass. Sandbox spawn prep runs it first, the
Notes backend spawn runs it for a host with no sandbox wrap, and adoption runs it before the
second move through Notes' row (above). A failed pass in spawn prep is
logged and the spawn goes on: the stubs planted right after keep every bare name masked, so
no agent can plant state for a later pass to promote. The Notes backend does not start until
the pass is sealed, so no backend write can race it, and passes hold
a lock (`.migrating`) from the marker check to the marker write, so two spawns never run
one at once. The pass reads each source once (regular file, no link followed) and writes
those bytes with `atomic_write` only over an absent or stub destination. It syncs this
directory, and only then empties the legacy `pat` in place (truncated through an
`O_NOFOLLOW` descriptor, never unlinked, so a live namespace's mask stays on its inode); if
the sync fails nothing is emptied. A destination `pat` already holding the legacy bytes (a
pass stopped after copying it and before its seal) is not copied again, and the legacy `pat`
is emptied as after a copy, so the token does not stay at a second name. A legacy directory
reached through a link is sealed with nothing moved, because an agent could swap that link
for a directory of its own; Notes could not write state on that layout before either.
The pass ends by writing `.migrated`, which closes promotion for good. A copy that fails
stops the pass unsealed, so the next spawn copies it again (so does a source it cannot
read for a reason other than being absent), and a PAT with a second hard
link stops it unsealed too, so the hard-link check keeps refusing on it. Every unsealed
case is one where a data-home write is failing, the hard-link check refuses the spawn anyway,
or a concurrent pass is about to seal; until it seals, Notes stays off. The old bare names keep stubs where absent, so their masks always mount, and they
are not carved back.

**Rollback loses the PAT.** The move empties the legacy `pat` after copying it, so a build
from before this layout, which reads only the bare names, has no token; the user enters it
again. The registry and settings hold no secret and stay at their old names, so vaults and
settings survive the rollback. Deleting the PAT is deliberate: a copy left behind would keep
a token the user may later revoke on disk at a second name.

**An older build does not mask the moved token.** Every build before this one masks the bare
names and `md-notebook-staging/`, and none masks `apps/md-notebook/data/state/`: Notes'
manifest in those builds declares no `credentialMasks`, and builds from before that seam have
none to declare. Nothing of this build runs under an older one, so once the move to
`data/state/` has sealed, an older build installed over this one finds no token where it
reads one, and its agents can read `data/state/pat`. Kiro Crew ships no rollback
(`docs/build/release.md`, "Recovery: roll forward"). An operator who installs an older build
by hand deletes `<crew-home>/apps/md-notebook/data/state/pat` first, and revokes the token if
an agent of the older build ran before that.

**Re-upgrading does not move state again.** `.migrated` stays, so after upgrade, rollback
and upgrade again the build reads the state directory as it was at the first upgrade.
Vaults attached, settings changed or a PAT entered on the older build stay at the old bare
names (masked and fenced) and are not picked up; the user attaches them and enters the PAT
again.

A vault descriptor carries `id`, `name`, `repo`, `localPath`, `branch`, `readOnly`, an
optional `subfolder` scope, the trusted `remoteUrl` and `gitDir` sync checks against, on an
attached vault `localOnly`, plus `knowledge` and `knowledgeSourceId`. The `external` field
returned by `GET /api/vaults` is COMPUTED on read (`localPath` is outside `vaults/`) and
never persisted.

## Sandbox

The app's manifest declares `"credentialMasks": ["state/"]`, so the sandbox bind-masks
`apps/md-notebook/data/state` as a directory in every tier, creates it before every Linux
spawn when absent, and refuses a spawn when a link or a file sits at it; an agent's spawned
subprocesses cannot read the GitHub token or repoint a vault. The backend itself is a
sandboxed spawn and that directory's only reader, so exactly that one spawn gets it back:
`apps/backend.py` passes `app_declared_mask_targets()` as `extra_visible_dirs`, read from
the manifest of the code it executes, the generic App Kit seam every app uses. Core keeps
no carve-out for Notes. `sandbox._CREW_HIDDEN_LEAVES` still masks the previous layout's
`md-notebook-staging` directory and the three old bare names under `workspace/md-notebook/`
(stubbed before every spawn), for a host that still holds them. A spelling that sits
beneath an independently masked directory is refused rather than carved, because carving it
would unmask that whole foreign tree.

Four properties keep the mask meaningful while the backend can create these files:

* **The masks are materialised before launch.** `mount(2)` cannot target an absent path and
  the launcher's hiding loops guard on existence, so an absent leaf would get no mask at
  all and a namespace spawned before the first vault attach would read the PAT saved after
  it. The declared `data/state` directory is created before every Linux spawn, with the
  folders above it, by the generic `_materialize_declared_mask_dirs`, which refuses the
  spawn when a link sits in its chain. The previous layout's directory is a direct child
  of the data home, so the shared `_materialize_maskable_dirs` creates it, and
  `_materialize_md_notebook_mask_targets()` puts each file's absent-equivalent document
  inside it (`pat` empty, `vaults.json` `[]`, `settings.json` `{}`), refusing the spawn for
  a non-regular file at a state name. A link at `workspace/md-notebook` (an
  operator who moved `workspace/` to another disk) DEGRADES instead of refusing: the whole
  `workspace/md-notebook` directory is masked (`_md_notebook_degraded_mask_dirs`), and
  `apps/backend.py` does not start the Notes backend (the row's start gate,
  `md_notebook_state.backend_start_refusal`), so nothing clones into the
  namespace-only stand-in and lose notes on restart.
* **The backend spawn starts isolated.** It launches with `-I` and runs the module through
  `runpy` with an explicit import root, so interpreter startup hooks (`sitecustomize`,
  `usercustomize`, user-site `.pth`) from an agent-writable directory do not execute in the
  one namespace where the PAT is unmasked. The other module builtins keep the bare
  `python -m` launch.
* **Pre-upgrade orphans are swept.** Older writers staged beside the target, so a crash in
  that window could leave a PAT-bearing `*.tmp` at a name no mask covers. Every `*.tmp`
  direct child of `workspace/md-notebook` is such an orphan by construction — the writers
  stage in `apps/md-notebook/data/state/`, and note temps live beside their note under
  `vaults/<id>/` — so the sweep removes them. Because it DELETES, its guard is stronger
  than the materialiser's: the descent from the crew data home is ANCHORED and
  per-component, each step `open`ed `O_NOFOLLOW | O_DIRECTORY` relative to the descriptor
  above it, with every `lstat`/`unlink` issued against the pinned final descriptor. Opening
  the joined path would be unsound however carefully the chain was pre-checked, because
  `O_NOFOLLOW` constrains only the FINAL component: an intermediate directory swapped
  between check and open would redirect the whole descent and the sweep would unlink inside
  a tree the agent chose. A root whose descent fails is skipped, not escalated to a spawn
  refusal — skipping removes the hazard, while refusing would break every spawn on a host
  that merely symlinks its legacy home. It removes regular files only, exempts
  another spawn's `_CEILING_TEMP_PREFIX` in-flight temp, and refuses the spawn if an
  eligible orphan cannot be removed.
  Unlike materialisation this runs on BOTH launch paths, Linux and macOS: a Seatbelt deny
  covers the named leaves, never an arbitrary `*.tmp` sibling, so an orphan would otherwise
  stay readable on macOS forever. A removal is logged as a security event — the token in
  that file was readable by anything running as this user, so it should be rotated.
* **A skipped root has its whole `workspace/md-notebook` masked.** Skipping the sweep leaves
  the one thing the three bare-name masks cannot cover: an orphan whose name is neither `pat`
  nor a state file. So a linked chain adds the whole `workspace/md-notebook` DIRECTORY to
  the hidden set, on both launch paths, and a directory mask covers every name inside it.
  This is deliberately conditional rather than always-on: the directory also holds the
  vault clone data agents are MEANT to read, so masking it wholesale on a healthy host
  would hide the user's notes and defeat the app. Where it applies, `apps/backend.py`
  does not start the Notes backend, so the app is non-functional for that root and hiding the
  directory costs nothing that still works. The predicate is
  asked about a LEAF path, the same shape the carve-out filter passes, because it judges a
  path's parent chain: asking about the directory would miss a link at the directory itself,
  which is exactly the case the final-component refusal leaves unswept.

The agent-side file-tool gate (`security.is_sensitive_path`) fences the state directory and
the three bare names independently of the OS mask, so the agent's own reach through tool
calls is unchanged.

### Why the state writers do not go through `atomic_write`

`_write_state_staged_sync` stages its temp inside the state directory and renames onto the
target, rather than calling `atomic_write`. That is a deliberate fork of the
secret-write chokepoint, recorded here so it stays a decision:

* `atomic_write` stages in the TARGET's parent (`mkstemp(dir=path.parent)`), and its
  pinned-parent path opens that temp through a directory descriptor precisely so the
  location cannot be re-resolved. Staging elsewhere is not a parameter it has; adding
  `staging_dir=` would have to either bypass that fence or duplicate it for a second
  directory, on a primitive with many callers and a large contract (ACL preservation,
  retry, fsync, restrict-on-error policy).
* The one guard the fork must not shed is the planted-link refusal that
  `restrict_to_owner=True` implied. It is not reimplemented: `atomic_write.refuse_linked_parent`
  is the same private helper made public for exactly this caller class, and tests fail if
  either call site drops it.
* The cost is real and accepted: a future guard added inside `atomic_write` does not reach
  this writer. The state sits in one masked directory, so the target's parent IS the
  staging directory and `atomic_write(restrict_to_owner=True)` could replace the fork; that
  swap is left to its own change so this fix stays small.

## Routes

The gateway proxy preserves the `/api/` prefix, so the backend sees exactly the paths the
UI calls. All vault-scoped routes accept `?vault=<id>` and fall back to the first vault.

### Read (GET)

| Route | Returns |
| --- | --- |
| `/health`, `/api/health` | `{ok, features[]}` — the capability probe |
| `/api/vaults` | `{vaults[], hasPat, hasGhAuth}` |
| `/api/settings` | `{settings: {autoSync, autoSyncMins, lastSync}}` — the backend-owned sync schedule |
| `/api/notes` | `{notes[]}` with title, `modifiedAt`, `createdAt`, `syncStatus` |
| `/api/note?path=` | `{path, content, mtime, contentHash, meta, backlinks[]}` |
| `/api/search?q=` | `{results[]}`; an empty query returns nothing, not everything |
| `/api/changes?since=` | `{rev, changed[], watching}` — external-edit poll; also where a pull made outside the app is counted as a sync |

### Write (POST/PUT/DELETE)

| Route | Effect |
| --- | --- |
| `POST /api/vaults` | Clone a remote vault |
| `POST /api/vaults/attach` | Adopt an existing checkout, with or without a git remote (no remote → a `localOnly` vault); 409 if already attached; 403 if the folder resolves into a protected location OR contains one (e.g. the home directory — sync's `git add -A` from such a root would stage `~/.ssh`/`~/.aws` wholesale; checked list-based via `security.path_contains_sensitive`, no tree walk) |
| `DELETE /api/vaults` | Forget the descriptor. FILES ARE NEVER DELETED. |
| `PUT /api/vaults/knowledge` | Persist the knowledge flag and source id |
| `PUT /api/settings` | Persist the complete auto-sync choice and interval |
| `PUT /api/pat` | Store or clear the token |
| `PUT /api/note` | Save, guarded by `baseHash` or `baseMtime`; returns `{ok, mtime, contentHash}` |
| `DELETE /api/note?path=` | Move a note into the vault's local `.trash` (never unlinked) |
| `POST /api/note/new` | Create a uniquely named note |
| `POST /api/note/duplicate` | Copy a note beside itself as `<name> copy[.n].md` |
| `POST /api/note/move` | Move or rename; 409 rather than overwrite |
| `POST /api/sync` | Commit, fetch, merge, push |
| `POST /api/commit` | Commit to LOCAL history only — the periodic autosave. Never pushes, so it skips the remote-identity checks (`require_writable` and the trusted-gitdir check still apply) |
| `POST /api/trash/open` | Reveal the selected vault's `.trash`; 501 when no file manager is supported |
| `POST /api/pick-folder` | Native folder chooser; 501 when unsupported |

### Capability probe

Both health routes return a `features` list: `createdAt`, `attach`, `changes`,
`saveGuard`, `forget`, `pat`, `newNote`, `move`, `duplicate`, `trash`, `localOnly`,
`autoCommit`, `trashOpen`, `knowledge`, `pickFolder`, `settings`, `autoSyncLoop`.
The gateway keeps an app's backend alive across UI reloads, so a process running older
code than the page can otherwise surface as confusing "no route" errors. The UI compares
only its `REQUIRED_FEATURES` subset and names missing entries. `settings` and
`autoSyncLoop` are advertised by the backend but are not in that subset, so their
absence does not trigger the stale-backend banner. `trash` is listed even though
it adds no route,
because the delete dialog's copy *promises* the note is recoverable — an older backend would
hard-unlink while the UI said otherwise, so the capability has to be detectable.

Detectable is not sufficient, because the stale-backend banner only *warns*: `trash` is also
**enforced**. The row's `onDelete` is passed only when health positively reports `trash`
(`canTrash`), and `NoteRow` omits the delete button when it is absent — not disabled, absent,
since a disabled control still advertises an action the backend cannot honour. `trash` and
`trashOpen` are in `REQUIRED_FEATURES` too, so the banner names them as the reason the button
is gone.

## Local Trash

`DELETE /api/note` **moves** the note into `<content root>/.trash/` and never unlinks it. A hard
delete is unrecoverable for a note the user never committed — the common case for something
written and deleted the same day — and git can only restore what it already has.

* The folder is dotted, so `_list_note_files_sync`'s dotted-directory prune keeps trashed notes
  out of the listing and out of search for free.
* The destination name is the note's basename, with ` 2`, ` 3`, … on collision, so two
  same-named notes from different folders both survive. The name is reserved with an
  `O_EXCL` create and then `os.replace`d onto — `replace` alone silently overwrites, and a
  bare `exists()` check would be a TOCTOU window.
* **No git ignore rule is written for the trash — per-path staging is the whole mechanism.**
  Nothing touches `.git/info/exclude` or the vault's `.gitignore`; `status()` filters `.trash`
  paths and staging names only what `status()` reported, so the folder cannot enter a commit.
  Two consequences to keep in mind: `git status` in the user's own terminal **does** list
  `.trash/` as untracked, and a hand-run `git add -A` there **would** stage it. A per-clone
  exclude rule would be defence in depth for third-party git use, not part of this app's
  guarantee, and none is written.
  There is deliberately **no pathspec exclusion** (`:(exclude,literal).trash` on `git add`):
  naming the folder in a pathspec makes git treat it as an EXPLICITLY named ignored path and
  fail the whole add (`use -f if you really want to add them`, exit 1) in any vault that
  already ignores it — which is Obsidian's own convention, so it would break sync in the common
  case.
* The cache is rebuilt rather than having one index entry dropped: the deleted note's own
  `[[wikilinks]]` go with it, so its targets would otherwise keep a backlink to a note that no
  longer exists.
* **Nothing empties it.** There is no retention policy, no purge on start, no age limit — a
  trashed note stays until the user removes it (Obsidian behaves the same). Time-based
  retention is deliberately NOT in this module: it is the only behaviour that would delete
  user data unattended. That is also why the delete dialog's copy promises only recoverability, never a
  deadline — copy that states a window a backend does not enforce is worse than no copy.
* **`POST /api/trash/open` reveals it in the OS file manager**, surfaced as an underlined link
  in the delete dialog (whose copy promises the note is restorable from there) and per vault in
  Settings. Without it the promise was unactionable: the folder is dotted, so it is hidden in
  this app's listing AND in Finder's default view.
  The route takes **no path** — the directory comes from the vault descriptor via
  `vault_mutation_path`, so a caller cannot aim it elsewhere — and the binary is an absolute
  platform constant (`/usr/bin/open`, `/usr/bin/xdg-open`, `os.startfile` on Windows),
  existence-checked, never resolved from the agent-writable front of `PATH`. A trusted binary
  is not sufficient on Linux, because **`xdg-open` is a shell script that dispatches to
  whichever helper it finds on `PATH`** (`gio`, `gvfs-open`, `exo-open`, …) — so every POSIX
  spawn in `server.py` and `server_host.py` passes `_trusted_env()`, which replaces `PATH` with
  `git_ops.TRUSTED_PATH` and keeps the rest (the desktop session needs `DISPLAY` /
  `DBUS_SESSION_BUS_ADDRESS` / `XDG_*`). Otherwise a planted `~/.local/bin/gio` would run on a
  click the user has every reason to trust. The same pin covers `gh auth token` and the
  `osascript` folder chooser, and a test asserts the count of `subprocess.run(` calls equals the
  count of `env=_trusted_env(),` so a new spawn cannot silently omit it. An absent trash
  returns `{empty: true}` rather than being created; a host with no file manager returns 501
  `folder_open_unsupported`, which the UI explains. Allowlisted in `test_spawn_audit.py`.

## Saving: three layers

The word "save" means three different things here, and only the last needs a button.

1. **Disk.** A note edit is written to the file after `SAVE_DEBOUNCE_MS` (1s) of quiet,
   and flushed unconditionally before anything that could lose it — opening another note,
   switching vaults, moving/renaming/deleting, syncing, and `beforeunload`. The user never
   saves the file by hand. Disk saves are single-flight: a mutation that reaches its flush
   barrier while the debounced save is active joins that request, so a failed save cannot be
   hidden by a competing write that lets the mutation proceed.
2. **Local git history (autosave).** `POST /api/commit` runs every `AUTO_COMMIT_MINS`
   (5) while `LS.autoCommit` is on — **default ON** (`DEFAULT_AUTO_COMMIT`). It commits and
   stops; it cannot reach a remote. It stages **exactly** the changed `.md` paths it saves,
   named individually, and excludes any path the user has **staged** in git — a staged path is
   a commit they are composing by hand, and an unattended `git add` would overwrite a partial
   `add -p` boundary, while `git commit -- <path>` would lift a fully staged file out of the
   multi-file commit being assembled. A deliberate Sync stages everything, because the user
   chose the moment. Skipped for a read-only vault, while the block editor
   holds an uncommitted draft, and while a save is unreconciled (`dirty` after a failed
   write), and it is silent by design: a tick with nothing pending makes no commit, touches
   no listing, and a failure raises no banner over the user's writing — an explicit sync
   reports errors normally.
3. **The remote (push).** The Sync button, the sync shortcut, and backend auto-sync
   (`settings.json`'s `autoSync`, **default OFF**). `GET`/`PUT /api/settings` owns the
   choice and its interval (10 minutes by default, clamped to 1–1440). `syncer.py`
   re-reads that file every 20 seconds, keeps running with no Notes tab open, and
   re-checks the opt-in before each writable vault. The unattended path stages only
   markdown changes and keeps the same trusted-remote and trusted-gitdir checks as a
   manual Sync. This is the only layer that leaves the machine.

The row's `pending` badge belongs to layer 3, not layer 1: it is `git status`
reporting the file differs from the last commit, so it appears AFTER the disk write
that caused it. `rowBadge()` therefore suppresses it on a local-only vault
(`showSyncBadge` false) — with no remote there is nowhere to be pending to, autosave
clears it within `AUTO_COMMIT_MINS`, and left visible it reads as "not saved", the
opposite of what it means. An in-flight `deleting` still wins the slot either way.

Autosave defaults on and pushing does not, because a local commit is private and
reversible while a push is neither. That asymmetry is the whole design: doing layer 2
unasked costs the user nothing, and doing layer 3 unasked would be a decision made on
their behalf.

## Save Guard

`PUT /api/note` accepts the `baseMtime` the client received from its read. If the file's
current mtime differs by more than 1ms, the write is refused with 409 and
`{code: "ESTALE", mtime, disk, contentHash}` — the response carries what is actually on
disk so the UI can offer a merge. This exists because an attached vault is a folder the
user also edits with Obsidian, an editor, or the git CLI, and a blind write would silently
clobber that work. The 1ms tolerance absorbs filesystem mtime rounding.

An mtime alone misses an external write that keeps it: `os.utime`, `rsync -t`, a
coarse-timestamp filesystem, two writes in one millisecond. So the read also returns
`contentHash`, the SHA-256 of the exact bytes the returned content came from, and a save
may send it back as `baseHash`. When `baseHash` is sent, the hash alone decides: a
different hash is a 409, and a moved mtime over identical bytes is not a conflict. The
check runs wherever the mtime check runs, including before each contended-rename retry.
Without `baseHash` the guard is mtime-only, so an older client is unaffected. A successful
save returns the hash of what it wrote, and a 409 the hash of the disk version, which is
what "Keep my version" retries against. A note deleted on disk is a 409 with `mtime: -1`
on either path, and `baseMtime: -1` confirms the recreate. A save with no token samples
its own mtime and hash before the first attempt and revalidates both before every retry.

The external-change poll (below) still compares mtimes only, so a same-mtime edit to a
clean open note is not refreshed until the next read; a dirty one is caught by the save.

## External Change Detection

`GET /api/changes` compares an mtime snapshot of the vault's markdown files against the
previous snapshot, bumping a monotonic revision when anything differs and accumulating the
changed paths. A write the app made itself is suppressed for
`SELF_WRITE_GRACE_SEC` (1.5s) so saving a note does not report itself as an external edit.
Detecting a change also drops the search/backlink cache, so the next read rebuilds from
disk.

This replaces the Node original's recursive `fs.watch`. Snapshot comparison needs no extra
dependency and no background thread, and since the UI is the only consumer and it polls,
the observable behaviour is the same.

The same poll counts a pull made outside the app as a sync. Auto sync is not available to
every user (an SSH remote the sandbox cannot reach), so some keep a vault current with
`git pull` by hand, and `lastSync` is written only by the backend's own sync paths — the
"Synced N ago" label would otherwise keep reading from the last time the app pulled. The
poll stats `FETCH_HEAD` (every `fetch` and `pull` rewrites it; a push does not, so a
push-only flow is seen at the next fetch) and examines each new fetch once. It earns a stamp
on the same observation the app's own sync does: origin is still the trusted URL (the same
pin sync enforces, `remote_is_trusted`), HEAD is the checked-out branch's remote-tracking ref
(`refs/remotes/origin/<branch>`, which every fetch and pull of that branch moves) and nothing
is pending in the vault's scope. A fetch that left local commits unpushed or edits uncommitted
is not a sync — those notes are still only on this machine. The tracking ref is what the vault
knows of its remote, not proof of what the remote holds: a fetch of some other branch alone,
on a vault already level with its tracking ref, earns a stamp at that fetch time too, and
`.git` is agent-writable. The stamp is a label the user reads, never an authorization.
`FETCH_HEAD` itself is only stat'ed for its mtime, never read. A fetch is examined until it is
decided, then never again — and a fetch that earns a stamp is consumed only once the stamp is
written, so a failed settings write leaves it for the next poll; a HEAD-behind-the-tip reading stays open for `FETCH_SETTLE_MS`
(60 s) because `git pull` writes `FETCH_HEAD` before it merges, and a poll can land between the
two. The stamp is the fetch time clamped to now (an mtime the agent can set must not read
"just now" forever), the `.git` pointer is pinned to the recorded `gitDir` as in sync, and
`record_last_sync` never moves a stamp backwards. The stamp reaches the "Synced N
ago" label through the settings the page already refetches every minute; the poll's own reply
is unchanged.

## Git Behavior

Git runs as the real `git` binary via `asyncio.create_subprocess_exec`, never a shell.

* **Local remotes** need no special handling — real git speaks `file://` and bare paths
  natively. (The TypeScript original carried a hand-written transport module purely
  because isomorphic-git's HTTP client could not.)
* **Clone is FULL, not shallow.** The original defaulted to `depth: 1`, but most servers
  refuse a push from a shallow clone, which would break the app's own sync. Note vaults are
  text, so full history is cheap.
* **Status** compares the working tree directly against HEAD, treating untracked files as
  additions and reporting a rename as a delete plus an add. A repo with no commits reports
  everything as added.
* **Staging is always per-path, never directory-wide.** `auto_commit` names each changed
  path from `status()` as a `:(literal)` pathspec (capped at `MAX_STAGED_PATHS`), for the
  explicit Sync as well as the autosave. `status()` filters `.trash`, and that filter is the
  ONLY thing keeping the trash — including a PRE-EXISTING Obsidian one in a freshly attached
  vault — out of history, since no git ignore rule is written for it. A scope-wide `add -A`
  would sweep it up and push notes the user deleted elsewhere.
  `notes_only` (the local autosave and backend auto-sync) narrows the same list
  further, to `.md` only. The autosave stops after the commit; backend auto-sync
  continues through fetch, merge and push. A manual Sync keeps the full changed-path
  list because the user chose that moment.
* **Unattended notes-only runs truncate at `MAX_STAGED_PATHS` (500); an explicit Sync
  refuses.** The cap keeps a large first sweep from building an argv past the OS limit.
  The local autosave commits one batch without pushing; backend auto-sync commits
  and pushes one batch, and the next cycle picks up the remainder. A user-initiated Sync
  cannot truncate, because `status()` reports a rename as **two** entries (old path deleted,
  new path added) and the sorted cutoff can fall between them. It therefore raises with the
  changed-file count instead of reporting a partial manual sync as complete.
* **Sync** commits pending work, fetches, and merges. On conflict the merge is ABORTED so
  the working tree keeps local content, and the result lists each conflicted path with both
  the local and remote versions. Nothing is overwritten.
* **Orphaned temp packs.** A fetch killed by `GIT_NETWORK_TIMEOUT_SEC` leaves its partial
  `tmp_pack_*` in the vault's `.git/objects/pack`, and git never goes back for it. Because
  auto-sync runs `sync` on a timer, the wheel copy's fetch step reaps through core's
  `kiro_crew.git_tmp_packs` in a `finally`, so the sweep runs on the timed-out cycles too and
  the `GitError` still propagates. Only packs older than the module's age threshold are
  removed: a younger one may belong to a live fetch and is left alone, so the pack a timed-out
  fetch has just orphaned is reclaimed by a later sync, not the same one. A host on the adopted
  tree runs that tree's `sync`, so whether it reaps is set at the commit the adoption pin names.
* **Local-only vaults.** Attaching a repo with no `remote.origin.url` is supported: the
  descriptor records `localOnly: true` with `remoteUrl: null`, and sync stops after the
  commit (`{localOnly: true, pushed: false}`) instead of failing on a remote that does not
  exist. Everything else — listing, search, backlinks, trash, the save guard — needs no
  remote. The UI labels the button "Save locally" and shows "No remote · &lt;branch&gt;"
  in Settings rather than a repo slug.
  `localOnly` is stored EXPLICITLY rather than inferred from a null `remoteUrl`, and sync
  REFUSES a local-only vault that has since gained an origin: `.git/config` is
  agent-writable, so an origin appearing after attach is not a user decision and pushing
  note history to it is the same exfiltration the trusted-remote check prevents.

### Credential handling

A token reaches git through `GIT_CONFIG_COUNT`/`KEY`/`VALUE` carrying an
`http.extraHeader: Authorization: Basic <b64>` for that invocation only. It is deliberately
NOT interpolated into the remote URL, which would persist it in `.git/config` and leak it
into any error that echoes the remote, and NOT passed as a command-line argument, which
would expose it in the process table. Unlike `git -c`, these environment variables are not
copied into a newly cloned repository's config. `GIT_TERMINAL_PROMPT=0` keeps a credential
prompt from hanging the request.

Auth resolution order: the stored PAT, else a token minted on demand from the user's `gh`
CLI login (cached 300s, never written to disk).

## Input Validation

* Note paths resolve through `safe_join`, which rejects anything landing outside the vault
  root after symlink resolution (400).
* **`.trash` is refused when it is a symlink at all** (`reject_linked_trash`), not only when it
  escapes the vault. A clone can carry `.trash -> public`, whose target is *contained*, so the
  escape check passes — then `mkdir(exist_ok=True)` follows the link and the note lands at
  `public/One.md`, a path `status()` does not filter (it filters the `.trash/` prefix), so the
  next sync pushes the deleted note. `is_symlink()` (`lstat`) is the only test that sees this;
  `exists()` and `is_dir()` both follow. The delete route runs `reject_linked_trash` inside the
  vault write lock, in the same worker thread as the move, so a refused delete never even
  creates `.trash`; the reveal route resolves the trash directory through `trash_dir_path`.
* **No note write follows an in-vault symlinked folder, even one a sync's merge swaps in
  mid-request** (400 `folder_is_symlink`). Create, save, move and duplicate walk every
  destination folder component with `lstat` (`reject_linked_folder_component`) and then resolve
  the destination directory — both steps under a per-vault `vault_write_lock`, in the same
  worker thread as the write, so a `git merge` that replaces a real directory with a symlink
  into `.git` (or another tracked folder) cannot land between the check and the write, and the
  write can never aim at a link target resolved before the lock. All three `git_ops.sync`
  callers hold the same lock for their whole run, so a sync's tree-rewriting merge and a note
  write never overlap. Delete and the source of a move take the same walk over the note's own
  folder components (`mutation_path_checked`) under that lock. The lock's guarantee also
  depends on `git_ops.run_git`: a cancelled git call kills and reaps its detached git process
  tree (`platform_compat.kill_and_reap`, run shielded) before the cancellation propagates, so no
  git child outlives the lock it ran under.
* **Containment is not sufficient, so every caller-supplied path also passes
  `require_note_path()`** (`require_folder_path()` for the new-note `folder`): each component
  must be undotted and the file must end in `.md`. A vault holds far more than notes, and
  `.git/config` is *contained* — an unvalidated delete moved it to `.trash/config.md`, breaking
  the vault and its remote binding, and save / move / duplicate reach the same places. The two
  rules are exactly the ones the note walk applies, so **the addressable surface equals the
  listed surface**: `.git/`, `.trash/` and dotfiles are excluded by construction rather than by
  being named, and a future dotted directory needs no further edit. Applied at all six
  entry points — read, save, delete, duplicate, new-note `folder`, and both ends of a move
  (the message names `from` / `to`). Server-derived paths (the `.trash` reveal) do not go
  through it; they were never caller input.
* `readOnly` vaults refuse every mutating note route (403).
* `POST /api/note/new` decides the name server-side and creates the file with `O_EXCL`, so
  two quick clicks cannot collide or overwrite a file the UI's cached listing did not know
  about.
* `POST /api/note/duplicate` follows the same rule for the copy's name, reads the source
  through the central sensitive-path gate (`read_note_text`) rather than `open()`, and
  resolves the destination directory from the *validated* source folder — so a copy can only
  ever land beside its source inside the vault, and a `.md` symlink aimed at a private key
  cannot be laundered into vault content that search would serve and sync would push.
* `POST /api/note/move` refuses to overwrite an existing file (409).
* Request bodies are capped by the Application's `client_max_size`.

## Folder Picker

`POST /api/pick-folder` opens the macOS folder chooser via `osascript` and returns the
POSIX path. The UI cannot produce an absolute path itself — browser file APIs
(`showDirectoryPicker`, `input[webkitdirectory]`) deliberately withhold real filesystem
paths, and the attach flow needs one. `activate` makes the dialog frontmost rather than
leaving it behind the browser; cancelling raises AppleScript error -128 and is reported as
a plain cancellation. Non-macOS hosts get 501 so the UI falls back to a typed path.
`MD_NOTEBOOK_NO_PICKER` suppresses it, which is how the test suite guarantees no GUI dialog
can open during a run.

## Frontend

The UI is a compiled builtin surface at `website/src/apps/md-notebook/`, routed at
`/md-notebook`. It is NOT a dynamic `ui.entry` bundle: the gateway serves app UI bundles
only from `apps_dir()/<name>/ui/`, and builtin registration writes metadata without
copying files there, so a package-resident builtin must compile into the frontend.

The page is `website/src/apps/md-notebook/MdNotebookPage.tsx`, the route's import path,
which renders the panel and the open note. Its state, effects and actions (the note
buffer and its saving, the sync settings, the vault and note commands, the polls and
search) live in `website/src/apps/md-notebook/useMdNotebookPageState.ts`, the page's one
hook. New state or behaviour goes in the hook, or in a sibling
`useMdNotebookPage<Part>.ts` the hook calls, and new markup in the page;
`website/src/apps/md-notebook/MdNotebookPage.owners.test.tsx` pins that shape.

**Images.** A markdown `![alt](src)` image and an Obsidian `![[file]]` embed render side by
side through `NoteImage.tsx`; every local one is served by the dashboard's guarded
`/api/file-raw`. An embed is recognised per occurrence, and only for an image extension that
endpoint serves, so a note or PDF embed keeps the wikilink look. Its target is tried from the
vault root, then beside the note. A target in Obsidian's relative link format (`./a.png`,
`../assets/a.png`) is read from the note's folder alone, and asks for nothing once it climbs
above the vault root; any other target that is absolute or carries a `.` or `..` segment asks
for nothing. A numeric suffix (`|720`, `|720x400`) is a display width the column still
caps, any other suffix the alt text. Obsidian's `attachmentFolderPath` and its vault-wide
lookup by file name are not read.

Knowledge-sync calls go to the HOST API (`/api/knowledge/*`) rather than the app namespace,
because registration needs the user's dashboard session. `/api/knowledge` is therefore
declared in the manifest's `permissions.api`.

### Notes panel affordances

* **New note** lives in the panel header (top right, beside the vault selector) and creates
  the note at the vault's top level — outside every folder. It is there rather than beside
  the document controls because "outside all folders" only reads as a location next to the
  tree it applies to. The file is created **empty**: `note_title` already falls back to the
  basename, so a seeded `# Untitled` heading was a duplicate of the title the user then had to
  delete, and it did not follow a later rename. Preview's trailing click-to-append region
  (80px) is what keeps an empty note clickable.
* **Drag to file.** A note row is draggable; the drop targets are a folder row (files into
  that folder), another note row (files into *that* note's folder, so a drop inside a folder
  does not fall through), and the list background (files at the vault root). All of it goes
  through the same `POST /api/note/move`, which refuses to overwrite.
### Delete flow

Delete is the one destructive row action, and it is staged rather than immediate:

1. **Confirmation is an in-app dialog** (`ConfirmDialog.tsx`), not `window.confirm`. The native
   dialog rendered as an OS sheet in the desktop app — the only surface that left the app's own
   design language, and unthemeable by construction. The dialog scrims the Notes pane (the app
   root is `position: relative`, so the dashboard chrome stays visible), focuses the destructive
   button so Enter confirms, and closes on Escape or a scrim click. The scrim carries
   `role="presentation"` — the `accessible-interactive-elements` AUTOSDE rule matches
   `<div … onClick` only when the tag carries no `role=` (before or after the handler).
2. **The row goes 50% opacity while the request is in flight**, with the sync-badge slot showing
   `deleting` instead of `pending` — the badge slot already means "state of this file", so a
   second indicator would be noise. The row stops responding to clicks and drags, and its action
   bar is hidden, for the duration.
3. **On success the panel lands on the adjacent note** — the next one DOWN in the visible order,
   falling back to the one above when the deleted note was last, and to the empty state when it
   was the only one. "Visible order" is resolved from `visibleNotePaths`, which mirrors whichever
   mode is rendering (search results / flat list / `flattenVisibleNotes` for the tree) and omits
   collapsed folders, because a note the user cannot see is not a place to land.
4. **On failure nothing is lost.** The clear + neighbour hand-off run only after the server
   confirms, so a read-only vault (403) or a network error leaves the note open, in the list, with
   any unsaved text intact. This is why the editor is not cleared optimistically.

* **Hover action bar** — pin/unpin, duplicate, rename, delete — revealed on row hover,
  using the chat session list's recipe (card surface, thin border, only the hovered row's
  bar visible). The keyboard path is `.mdnb-row-actions:has(:focus-visible)` — on the BAR
  and scoped to keyboard focus, and both halves are load-bearing. `.mdnb-row:focus-within`
  also matches the row holding focus itself (`Clickable` is tabbable), so it left the bar lit
  on the note you last **selected**; and plain `:focus-within` on the bar keeps matching after
  a MOUSE click, so it left the bar lit on the note you last **pinned**. Delete is the sole
  destructive action, tinted `--danger` and gated on the confirmation dialog above; it also cancels
  the debounced save first, because a pending flush would write the open note straight back
  and resurrect the deleted file.
* **Rename** is inline on the row, seeded from the displayed title. It reuses the same
  `relocate` path as the inline document title, so the folder is preserved and separators /
  filename-illegal characters are stripped — a rename can never move the note.
* **Pins are local and per-vault** (`mdnb-pinned-<vaultId>` in localStorage). Deliberately
  NOT frontmatter: a pin is a per-device reading aid for this sidebar, and writing it into
  the note would commit a UI preference into the user's git history on the next sync. A
  pinned note sorts first *within its own container* — it is not hoisted out of its folder,
  which would misreport where the file lives. Pins follow a move/rename and are dropped on
  delete.

## Tests

`test/test_md_notebook.py` and its topic siblings drive the aiohttp app through a signed
test client, so the proxy-HMAC middleware is exercised on every call rather than bypassed.
Coverage includes the save guard, path traversal, unique note naming, duplicate-note naming
and containment, move-without-overwrite, external-change detection, self-write suppression,
token file permissions, the knowledge flag round-trip, and a real sync against git fixtures
including the conflict path. The suite is split by topic: `test/test_md_notebook.py`
(request signing, the vault routes, trash reveal and the basic note routes),
`test/test_md_notebook_notes.py` (naming, delete-to-trash, duplicate, move, search and tags),
`test/test_md_notebook_git_trust.py` (the token, sync and the git trust boundary),
`test/test_md_notebook_write_safety.py` (the vault lock and staged saves) and
`test/test_md_notebook_settings_sync.py` (change polling, sync stamps, settings and the
auto-sync loop), with shared fixtures in `test/md_notebook_helpers.py`.
`test/test_md_notebook_git_ops.py` pins Git subprocess lifecycle,
`test/test_core_md_notebook_decoupling.py` pins that no core module imports the app and
lists, with a reason each, the core strings that still name it,
`test/test_sandbox_md_notebook_carveout.py` pins the state-file carve-out and orphan sweep,
`test/test_legacy_state_moves.py` pins that adoption waits for the state move (and runs it
for a disabled app and for a record adopted under pin trust),
`test/test_app_backend_spawn_env.py` pins on which provenance the backend spawn waits for it,
and `src/kiro_crew/apps/builtins/md_notebook/tests/test_md_notebook_windows.py` covers the
native Windows branches. All are collected because `setup.cfg` includes both `test` and
`src/kiro_crew/apps/builtins` in `testpaths`.

Frontend coverage lives in `website/src/test/Frontend5MdNotebook.cov80.test.tsx`,
`MdNotebookApiCoverage.test.tsx`, `MdNotebookPage.coverage.test.tsx`, and
`MdNotebookPageCoverage.test.tsx`.
